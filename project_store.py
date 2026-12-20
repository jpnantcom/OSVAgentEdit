from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any
import uuid

import duckdb

from edl_model import EDLDocument, EDLSegment, parse_keyframes


SCHEMA_VERSION = "1"


@dataclass
class ProjectDocument:
    name: str = "Untitled Project"
    path: Path | None = None
    edls: list[EDLDocument] = field(default_factory=list)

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
            con.execute("DELETE FROM project_meta")

            meta_rows = [
                ("name", project.name or target.stem),
                ("schema_version", SCHEMA_VERSION),
                ("updated_at", datetime.now(timezone.utc).isoformat()),
            ]
            con.executemany("INSERT INTO project_meta (key, value) VALUES (?, ?)", meta_rows)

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
    finally:
        con.close()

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

    return ProjectDocument(
        name=meta.get("name") or target.stem,
        path=target,
        edls=edls,
    )
