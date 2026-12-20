from __future__ import annotations

from dataclasses import dataclass, field
import json
from pathlib import Path
from typing import Any


@dataclass
class EDLSegment:
    id: str
    clip_id: str
    source_path: str
    beat: str
    in_sec: float
    out_sec: float
    fps: float = 50.0
    yaw: float = 0.0
    pitch: float = 0.0
    roll: float = 0.0
    fov: float = 115.0
    stab: str = "horizon"
    keep_audio: str = "original"
    transcript_cue: str = ""
    note: str = ""
    is_360: bool = True
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_sec(self) -> float:
        return max(0.0, self.out_sec - self.in_sec)

    @property
    def label(self) -> str:
        return self.beat or self.id or self.clip_id


@dataclass
class EDLDocument:
    path: Path
    segments: list[EDLSegment]
    raw: dict[str, Any]
    media_root: Path | None = None
    default_fps: float = 50.0
    schema_kind: str = "reframe_plan"  # "reframe_plan" or "edl"
    edl_id: str = ""
    name: str = ""

    @property
    def total_duration_sec(self) -> float:
        return sum(seg.duration_sec for seg in self.segments)

    def timeline_positions(self) -> list[tuple[float, float, EDLSegment]]:
        cursor = 0.0
        out: list[tuple[float, float, EDLSegment]] = []
        for seg in self.segments:
            end = cursor + seg.duration_sec
            out.append((cursor, end, seg))
            cursor = end
        return out

    def segment_at(self, timeline_sec: float) -> tuple[int, float, EDLSegment] | None:
        if not self.segments:
            return None
        t = max(0.0, min(timeline_sec, self.total_duration_sec))
        cursor = 0.0
        for idx, seg in enumerate(self.segments):
            end = cursor + seg.duration_sec
            if t <= end or idx == len(self.segments) - 1:
                local = max(0.0, min(t - cursor, seg.duration_sec))
                return idx, seg.in_sec + local, seg
            cursor = end
        return None


def _resolve_source_path(source_ref: str, edl_path: Path, media_root: Path | None) -> str:
    if not source_ref:
        return ""
    p = Path(source_ref)
    if p.is_absolute() and p.exists():
        return str(p)
    if p.is_absolute():
        return str(p)
    candidates = [edl_path.parent / p]
    if media_root is not None:
        candidates.append(media_root / p)
    # Walk up parent directories looking for relative media path (e.g., E:\Osaka2026\...)
    for parent in list(edl_path.parents)[:4]:
        candidates.append(parent / p)
    for c in candidates:
        if c.exists():
            return str(c.resolve())
    return str(candidates[0])


def load_edl(path: str | Path) -> EDLDocument:
    edl_path = Path(path).resolve()
    raw = json.loads(edl_path.read_text(encoding="utf-8-sig"))
    defaults = raw.get("render_defaults") or {}
    default_fps = float(raw.get("fps") or defaults.get("fps") or 50.0)
    top_clip = raw.get("clip") or ""
    media_root_raw = raw.get("media_root")
    media_root = Path(media_root_raw) if media_root_raw else None
    schema_kind = "reframe_plan" if top_clip or "render_defaults" in raw else "edl"

    segments: list[EDLSegment] = []
    for idx, item in enumerate(raw.get("segments", []), start=1):
        reframe = item.get("reframe") if isinstance(item.get("reframe"), dict) else {}
        src_ref = item.get("source_file") or item.get("clip") or top_clip
        src_path = _resolve_source_path(str(src_ref), edl_path, media_root)
        clip_id = str(item.get("clip_id") or Path(src_path).stem or f"clip_{idx}")
        seg_id = str(item.get("id") or f"seg{idx}_{item.get('beat', clip_id)}")
        fmt = str(item.get("format") or "").upper()
        is_360 = fmt == "360" or Path(src_path).suffix.lower() == ".osv" or "yaw" in item or "yaw_deg" in reframe

        in_sec = float(item.get("in_sec", 0.0))
        out_sec = float(item.get("out_sec", in_sec))
        fps = float(item.get("fps") or default_fps)

        yaw = float(item.get("yaw", reframe.get("yaw_deg", defaults.get("yaw", 0.0))))
        pitch = float(item.get("pitch", reframe.get("pitch_deg", defaults.get("pitch", 0.0))))
        roll = float(item.get("roll", reframe.get("roll_deg", defaults.get("roll", 0.0))))
        fov = float(item.get("fov", reframe.get("fov_deg", defaults.get("fov", 115.0))))
        stab = str(item.get("stab") or reframe.get("stab") or defaults.get("stab") or "horizon")

        segments.append(
            EDLSegment(
                id=seg_id,
                clip_id=clip_id,
                source_path=src_path,
                beat=str(item.get("beat") or ""),
                in_sec=in_sec,
                out_sec=out_sec,
                fps=fps,
                yaw=yaw,
                pitch=pitch,
                roll=roll,
                fov=fov,
                stab=stab,
                keep_audio=str(item.get("keep_audio") or "original"),
                transcript_cue=str(item.get("transcript_cue") or item.get("asr_cue") or ""),
                note=str(item.get("reason") or item.get("note") or ""),
                is_360=is_360,
                raw=item,
            )
        )

    return EDLDocument(
        path=edl_path,
        segments=segments,
        raw=raw,
        media_root=media_root,
        default_fps=default_fps,
        schema_kind=schema_kind,
    )


def save_edl(doc: EDLDocument, target_path: str | Path | None = None) -> Path:
    out_path = Path(target_path).resolve() if target_path else doc.path
    updated_raw = dict(doc.raw)
    new_segments = []
    for seg in doc.segments:
        item = dict(seg.raw)
        item["in_sec"] = round(seg.in_sec, 3)
        item["out_sec"] = round(seg.out_sec, 3)
        if doc.schema_kind == "reframe_plan":
            item["in_frame"] = int(round(seg.in_sec * seg.fps))
            item["out_frame"] = int(round(seg.out_sec * seg.fps))
            item["yaw"] = round(seg.yaw, 1)
            item["pitch"] = round(seg.pitch, 1)
            item["roll"] = round(seg.roll, 1)
            item["fov"] = round(seg.fov, 1)
            item["stab"] = seg.stab
        else:
            ref = dict(item["reframe"]) if isinstance(item.get("reframe"), dict) else {}
            ref["projection"] = ref.get("projection", "360-to-rectilinear")
            ref["yaw_deg"] = round(seg.yaw, 1)
            ref["pitch_deg"] = round(seg.pitch, 1)
            ref["roll_deg"] = round(seg.roll, 1)
            ref["fov_deg"] = round(seg.fov, 1)
            ref["stab"] = seg.stab
            item["reframe"] = ref
        new_segments.append(item)
    updated_raw["segments"] = new_segments
    out_path.write_text(json.dumps(updated_raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    doc.path = out_path
    doc.raw = updated_raw
    return out_path
