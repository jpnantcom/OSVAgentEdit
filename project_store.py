from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import uuid

import duckdb

from edl_model import EDLDocument, EDLSegment, parse_keyframes


SCHEMA_VERSION = "2"


@dataclass
class SourceMediaItem:
    source_uid: str
    file_path: str
    clip_id: str = ""
    media_format: str = ""
    duration_sec: float | None = None
    speech_duration_sec: float = 0.0
    silence_duration_sec: float = 0.0
    has_audio: bool = False
    status: str = "pending"
    error_text: str = ""
    contact_card: dict[str, Any] = field(default_factory=dict)
    updated_at: str = ""

    @property
    def filename(self) -> str:
        return Path(self.file_path).name

    def apply_contact_card(self, card: dict[str, Any]) -> None:
        self.contact_card = card
        self.clip_id = str(card.get("clip_id") or Path(self.file_path).stem)
        self.media_format = str(card.get("format") or Path(self.file_path).suffix.upper().lstrip("."))
        dur = card.get("duration_sec")
        self.duration_sec = float(dur) if dur is not None else None
        self.speech_duration_sec = float(card.get("speech_duration_sec") or 0.0)
        self.silence_duration_sec = float(card.get("silence_duration_sec") or 0.0)
        self.has_audio = bool(card.get("has_audio"))
        err = card.get("asr_error") or card.get("audio_error") or ""
        self.error_text = str(err)
        self.status = "error" if (err and not card.get("events")) else ("ready_warn" if err else "ready")
        self.updated_at = datetime.now(timezone.utc).isoformat()


@dataclass
class ProjectDocument:
    name: str = "Untitled Project"
    path: Path | None = None
    working_folder: str = ""
    edls: list[EDLDocument] = field(default_factory=list)
    sources: list[SourceMediaItem] = field(default_factory=list)
    storyline_plan: dict[str, Any] = field(default_factory=dict)
    llm_provider: str = "gemini"
    llm_gemini_key: str = ""
    llm_ollama_model: str = ""
    llm_ollama_url: str = ""

    @property
    def total_duration_sec(self) -> float:
        return sum(doc.total_duration_sec for doc in self.edls)

    @property
    def total_sections(self) -> int:
        return sum(len(doc.segments) for doc in self.edls)

    def timeline_positions(self) -> list[tuple[float, float, int, int, EDLDocument, EDLSegment]]:
        cursor = 0.0
        out: list[tuple[float, float, int, int, EDLDocument, EDLSegment]] = []
        for edl_idx, doc in enumerate(self.edls):
            for sec_idx, seg in enumerate(doc.segments):
                end = cursor + seg.duration_sec
                out.append((cursor, end, edl_idx, sec_idx, doc, seg))
                cursor = end
        return out

    def edl_ranges(self) -> list[tuple[float, float, int, EDLDocument]]:
        cursor = 0.0
        ranges: list[tuple[float, float, int, EDLDocument]] = []
        for edl_idx, doc in enumerate(self.edls):
            end = cursor + doc.total_duration_sec
            ranges.append((cursor, end, edl_idx, doc))
            cursor = end
        return ranges

    def segment_at(self, timeline_sec: float) -> tuple[int, int, int, float, EDLDocument, EDLSegment] | None:
        positions = self.timeline_positions()
        if not positions:
            return None
        t = max(0.0, min(timeline_sec, self.total_duration_sec))
        for global_idx, (start, end, edl_idx, sec_idx, doc, seg) in enumerate(positions):
            if t <= end or global_idx == len(positions) - 1:
                local = max(0.0, min(t - start, seg.duration_sec))
                return global_idx, edl_idx, sec_idx, seg.in_sec + local, doc, seg
        return None

    def start_time_for(self, target_edl_idx: int, target_sec_idx: int) -> float:
        for start, _end, edl_idx, sec_idx, _doc, _seg in self.timeline_positions():
            if edl_idx == target_edl_idx and sec_idx == target_sec_idx:
                return start
        return 0.0

    def add_edl(self, doc: EDLDocument) -> None:
        if not doc.edl_id:
            doc.edl_id = f"edl_{uuid.uuid4().hex[:8]}"
        if not doc.name:
            doc.name = doc.path.stem if doc.path else f"EDL{len(self.edls) + 1}"
        self.edls.append(doc)

    def remove_edl(self, edl_idx: int) -> None:
        if 0 <= edl_idx < len(self.edls):
            del self.edls[edl_idx]

    def add_source(self, file_path: str | Path) -> tuple[SourceMediaItem, bool]:
        resolved = str(Path(file_path).resolve())
        norm = resolved.lower()
        for existing in self.sources:
            if str(Path(existing.file_path).resolve()).lower() == norm:
                return existing, False
        p = Path(resolved)
        item = SourceMediaItem(
            source_uid=f"src_{uuid.uuid4().hex[:10]}",
            file_path=resolved,
            clip_id=p.stem,
            media_format="360" if p.suffix.lower() == ".osv" else p.suffix.upper().lstrip("."),
            status="pending",
            updated_at=datetime.now(timezone.utc).isoformat(),
        )
        self.sources.append(item)
        return item, True

    def remove_source(self, idx: int) -> None:
        if 0 <= idx < len(self.sources):
            del self.sources[idx]


def _ensure_schema(con: duckdb.DuckDBPyConnection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS project_meta (
            key VARCHAR PRIMARY KEY,
            value VARCHAR
        );
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS edls (
            edl_id VARCHAR PRIMARY KEY,
            name VARCHAR NOT NULL,
            source_json_path VARCHAR,
            schema_kind VARCHAR,
            default_fps DOUBLE,
            order_index INTEGER NOT NULL,
            raw_json VARCHAR
        );
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS edl_sections (
            section_uid VARCHAR PRIMARY KEY,
            edl_id VARCHAR NOT NULL,
            order_index INTEGER NOT NULL,
            id VARCHAR,
            clip_id VARCHAR,
            source_path VARCHAR,
            beat VARCHAR,
            in_sec DOUBLE,
            out_sec DOUBLE,
            fps DOUBLE,
            yaw DOUBLE,
            pitch DOUBLE,
            roll DOUBLE,
            fov DOUBLE,
            stab VARCHAR,
            keep_audio VARCHAR,
            transcript_cue VARCHAR,
            note VARCHAR,
            is_360 BOOLEAN,
            raw_json VARCHAR
        );
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS source_media (
            source_uid VARCHAR PRIMARY KEY,
            order_index INTEGER NOT NULL,
            file_path VARCHAR NOT NULL,
            clip_id VARCHAR,
            media_format VARCHAR,
            duration_sec DOUBLE,
            speech_duration_sec DOUBLE,
            silence_duration_sec DOUBLE,
            has_audio BOOLEAN,
            status VARCHAR,
            error_text VARCHAR,
            contact_card_json VARCHAR,
            updated_at VARCHAR
        );
        """
    )


def save_project(project: ProjectDocument, db_path: str | Path) -> Path:
    target = Path(db_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(target))
    try:
        _ensure_schema(con)
        con.execute("BEGIN TRANSACTION")
        try:
            con.execute("DELETE FROM edl_sections")
            con.execute("DELETE FROM edls")
            con.execute("DELETE FROM source_media")
            con.execute("DELETE FROM project_meta")

            meta_rows = [
                ("name", project.name or target.stem),
                ("schema_version", SCHEMA_VERSION),
                ("working_folder", project.working_folder or ""),
                ("storyline_plan_json", json.dumps(project.storyline_plan or {}, ensure_ascii=False)),
                ("llm_provider", (project.llm_provider or "gemini").strip().lower()),
                ("llm_gemini_key", (project.llm_gemini_key or "").strip()),
                ("llm_ollama_model", (project.llm_ollama_model or "").strip()),
                ("llm_ollama_url", (project.llm_ollama_url or "").strip()),
                ("updated_at", datetime.now(timezone.utc).isoformat()),
            ]
            con.executemany("INSERT INTO project_meta (key, value) VALUES (?, ?)", meta_rows)

            src_rows: list[tuple[Any, ...]] = []
            for idx, src in enumerate(project.sources):
                if not src.source_uid:
                    src.source_uid = f"src_{uuid.uuid4().hex[:10]}"
                src_rows.append(
                    (
                        src.source_uid,
                        idx,
                        src.file_path,
                        src.clip_id or Path(src.file_path).stem,
                        src.media_format,
                        float(src.duration_sec) if src.duration_sec is not None else None,
                        float(src.speech_duration_sec),
                        float(src.silence_duration_sec),
                        bool(src.has_audio),
                        src.status or "pending",
                        src.error_text or "",
                        json.dumps(src.contact_card or {}, ensure_ascii=False),
                        src.updated_at or datetime.now(timezone.utc).isoformat(),
                    )
                )

            if src_rows:
                con.executemany(
                    """
                    INSERT INTO source_media (
                        source_uid, order_index, file_path, clip_id, media_format,
                        duration_sec, speech_duration_sec, silence_duration_sec,
                        has_audio, status, error_text, contact_card_json, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    src_rows,
                )

            edl_rows: list[tuple[Any, ...]] = []
            sec_rows: list[tuple[Any, ...]] = []
            for edl_idx, doc in enumerate(project.edls):
                if not doc.edl_id:
                    doc.edl_id = f"edl_{uuid.uuid4().hex[:8]}"
                name = doc.name or (doc.path.stem if doc.path else f"EDL{edl_idx + 1}")
                edl_rows.append(
                    (
                        doc.edl_id,
                        name,
                        str(doc.path) if doc.path else "",
                        doc.schema_kind,
                        float(doc.default_fps),
                        edl_idx,
                        json.dumps(doc.raw or {}, ensure_ascii=False),
                    )
                )
                for sec_idx, seg in enumerate(doc.segments):
                    seg.sync_keyframes_to_raw()
                    section_uid = f"{doc.edl_id}::{sec_idx:04d}::{seg.id}"
                    sec_rows.append(
                        (
                            section_uid,
                            doc.edl_id,
                            sec_idx,
                            seg.id,
                            seg.clip_id,
                            seg.source_path,
                            seg.beat,
                            float(seg.in_sec),
                            float(seg.out_sec),
                            float(seg.fps),
                            float(seg.yaw),
                            float(seg.pitch),
                            float(seg.roll),
                            float(seg.fov),
                            seg.stab,
                            seg.keep_audio,
                            seg.transcript_cue,
                            seg.note,
                            bool(seg.is_360),
                            json.dumps(seg.raw or {}, ensure_ascii=False),
                        )
                    )

            if edl_rows:
                con.executemany(
                    """
                    INSERT INTO edls (edl_id, name, source_json_path, schema_kind, default_fps, order_index, raw_json)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    edl_rows,
                )
            if sec_rows:
                con.executemany(
                    """
                    INSERT INTO edl_sections (
                        section_uid, edl_id, order_index, id, clip_id, source_path, beat,
                        in_sec, out_sec, fps, yaw, pitch, roll, fov, stab, keep_audio,
                        transcript_cue, note, is_360, raw_json
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    sec_rows,
                )
            con.execute("COMMIT")
        except Exception:
            con.execute("ROLLBACK")
            raise
    finally:
        con.close()

    project.path = target
    return target


def load_project(db_path: str | Path) -> ProjectDocument:
    target = Path(db_path).resolve()
    con = duckdb.connect(str(target), read_only=True)
    try:
        meta = dict(con.execute("SELECT key, value FROM project_meta").fetchall())
        edl_rows = con.execute(
            """
            SELECT edl_id, name, source_json_path, schema_kind, default_fps, order_index, raw_json
            FROM edls
            ORDER BY order_index ASC
            """
        ).fetchall()
        sec_rows = con.execute(
            """
            SELECT edl_id, order_index, id, clip_id, source_path, beat,
                   in_sec, out_sec, fps, yaw, pitch, roll, fov, stab, keep_audio,
                   transcript_cue, note, is_360, raw_json
            FROM edl_sections
            ORDER BY edl_id ASC, order_index ASC
            """
        ).fetchall()
        tables = {row[0] for row in con.execute("SHOW TABLES").fetchall()}
        if "source_media" in tables:
            src_rows = con.execute(
                """
                SELECT source_uid, file_path, clip_id, media_format,
                       duration_sec, speech_duration_sec, silence_duration_sec,
                       has_audio, status, error_text, contact_card_json, updated_at
                FROM source_media
                ORDER BY order_index ASC
                """
            ).fetchall()
        else:
            src_rows = []
    finally:
        con.close()

    sources: list[SourceMediaItem] = []
    for row in src_rows:
        (
            source_uid, file_path, clip_id, media_format,
            duration_sec, speech_duration_sec, silence_duration_sec,
            has_audio, status, error_text, contact_card_json, updated_at,
        ) = row
        try:
            card = json.loads(contact_card_json) if contact_card_json else {}
        except Exception:
            card = {}
        sources.append(
            SourceMediaItem(
                source_uid=str(source_uid or ""),
                file_path=str(file_path or ""),
                clip_id=str(clip_id or ""),
                media_format=str(media_format or ""),
                duration_sec=float(duration_sec) if duration_sec is not None else None,
                speech_duration_sec=float(speech_duration_sec or 0.0),
                silence_duration_sec=float(silence_duration_sec or 0.0),
                has_audio=bool(has_audio),
                status=str(status or "pending"),
                error_text=str(error_text or ""),
                contact_card=card if isinstance(card, dict) else {},
                updated_at=str(updated_at or ""),
            )
        )

    sections_by_edl: dict[str, list[EDLSegment]] = {}
    for row in sec_rows:
        (
            edl_id, _order_idx, seg_id, clip_id, source_path, beat,
            in_sec, out_sec, fps, yaw, pitch, roll, fov, stab, keep_audio,
            transcript_cue, note, is_360, raw_json,
        ) = row
        try:
            raw_item = json.loads(raw_json) if raw_json else {}
        except Exception:
            raw_item = {}
        sections_by_edl.setdefault(edl_id, []).append(
            EDLSegment(
                id=str(seg_id or ""),
                clip_id=str(clip_id or ""),
                source_path=str(source_path or ""),
                beat=str(beat or ""),
                in_sec=float(in_sec or 0.0),
                out_sec=float(out_sec or 0.0),
                fps=float(fps or 50.0),
                yaw=float(yaw or 0.0),
                pitch=float(pitch or 0.0),
                roll=float(roll or 0.0),
                fov=float(fov or 115.0),
                stab=str(stab or "horizon"),
                keep_audio=str(keep_audio or "original"),
                transcript_cue=str(transcript_cue or ""),
                note=str(note or ""),
                is_360=bool(is_360),
                keyframes=parse_keyframes(
                    raw_item.get("keyframes", (raw_item.get("reframe") or {}).get("keyframes") if isinstance(raw_item.get("reframe"), dict) else None),
                    seg_in_sec=float(in_sec or 0.0),
                    fallback=(float(yaw or 0.0), float(pitch or 0.0), float(fov or 115.0), float(roll or 0.0)),
                ),
                raw=raw_item,
            )
        )

    edls: list[EDLDocument] = []
    for edl_id, name, source_json_path, schema_kind, default_fps, _order_idx, raw_json in edl_rows:
        try:
            raw_doc = json.loads(raw_json) if raw_json else {}
        except Exception:
            raw_doc = {}
        doc_path = Path(source_json_path) if source_json_path else target
        edls.append(
            EDLDocument(
                path=doc_path,
                segments=sections_by_edl.get(edl_id, []),
                raw=raw_doc,
                default_fps=float(default_fps or 50.0),
                schema_kind=str(schema_kind or "edl"),
                edl_id=str(edl_id),
                name=str(name or doc_path.stem),
            )
        )

    try:
        storyline_plan = json.loads(meta.get("storyline_plan_json") or "{}")
    except Exception:
        storyline_plan = {}
    if not isinstance(storyline_plan, dict):
        storyline_plan = {}

    return ProjectDocument(
        name=meta.get("name") or target.stem,
        path=target,
        working_folder=meta.get("working_folder") or "",
        edls=edls,
        sources=sources,
        storyline_plan=storyline_plan,
        llm_provider=(meta.get("llm_provider") or "gemini").strip().lower(),
        llm_gemini_key=(meta.get("llm_gemini_key") or "").strip(),
        llm_ollama_model=(meta.get("llm_ollama_model") or "").strip(),
        llm_ollama_url=(meta.get("llm_ollama_url") or "").strip(),
    )


def upsert_source_media(db_path: str | Path, src: SourceMediaItem, order_index: int) -> None:
    """Immediately persist a single SourceMediaItem into DuckDB."""
    target = Path(db_path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    if not src.source_uid:
        src.source_uid = f"src_{uuid.uuid4().hex[:10]}"
    now = datetime.now(timezone.utc).isoformat()
    con = duckdb.connect(str(target))
    try:
        _ensure_schema(con)
        con.execute(
            """
            INSERT OR REPLACE INTO source_media (
                source_uid, order_index, file_path, clip_id, media_format,
                duration_sec, speech_duration_sec, silence_duration_sec,
                has_audio, status, error_text, contact_card_json, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                src.source_uid,
                int(order_index),
                src.file_path,
                src.clip_id or Path(src.file_path).stem,
                src.media_format,
                float(src.duration_sec) if src.duration_sec is not None else None,
                float(src.speech_duration_sec),
                float(src.silence_duration_sec),
                bool(src.has_audio),
                src.status or "pending",
                src.error_text or "",
                json.dumps(src.contact_card or {}, ensure_ascii=False),
                src.updated_at or now,
            ),
        )
        con.execute(
            "INSERT OR REPLACE INTO project_meta (key, value) VALUES ('updated_at', ?)",
            (now,),
        )
    finally:
        con.close()


def read_project_summary(db_path: str | Path) -> dict[str, Any] | None:
    """Read lightweight metadata for the Start Page without loading full JSON payloads."""
    target = Path(db_path)
    if not target.is_file():
        return None
    try:
        con = duckdb.connect(str(target.resolve()), read_only=True)
        try:
            meta = dict(con.execute("SELECT key, value FROM project_meta").fetchall())
            tables = {row[0] for row in con.execute("SHOW TABLES").fetchall()}
            n_src = con.execute("SELECT COUNT(*) FROM source_media").fetchone()[0] if "source_media" in tables else 0
            n_ready = (
                con.execute("SELECT COUNT(*) FROM source_media WHERE status IN ('ready', 'ready_warn')").fetchone()[0]
                if "source_media" in tables
                else 0
            )
            n_edl = con.execute("SELECT COUNT(*) FROM edls").fetchone()[0] if "edls" in tables else 0
            return {
                "name": meta.get("name") or target.stem,
                "path": str(target.resolve()),
                "working_folder": meta.get("working_folder") or "",
                "sources_count": int(n_src),
                "ready_count": int(n_ready),
                "edls_count": int(n_edl),
                "llm_provider": (meta.get("llm_provider") or "gemini").strip().lower(),
                "llm_gemini_key": (meta.get("llm_gemini_key") or "").strip(),
                "llm_ollama_model": (meta.get("llm_ollama_model") or "").strip(),
                "llm_ollama_url": (meta.get("llm_ollama_url") or "").strip(),
                "updated_at": meta.get("updated_at") or "",
            }
        finally:
            con.close()
    except Exception:
        return None


def update_project_llm_settings(
    db_path: str | Path,
    *,
    provider: str,
    gemini_key: str = "",
    ollama_model: str = "",
    ollama_url: str = "",
) -> None:
    """Update only the LLM settings rows inside project_meta for an existing DuckDB project."""
    target = Path(db_path).resolve()
    now = datetime.now(timezone.utc).isoformat()
    con = duckdb.connect(str(target))
    try:
        _ensure_schema(con)
        rows = [
            ("llm_provider", (provider or "gemini").strip().lower()),
            ("llm_gemini_key", (gemini_key or "").strip()),
            ("llm_ollama_model", (ollama_model or "").strip()),
            ("llm_ollama_url", (ollama_url or "").strip()),
            ("updated_at", now),
        ]
        con.executemany("INSERT OR REPLACE INTO project_meta (key, value) VALUES (?, ?)", rows)
    finally:
        con.close()
