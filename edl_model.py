from __future__ import annotations

from dataclasses import dataclass, field
import json
import math
from pathlib import Path
from typing import Any


def _lerp_angle_deg(a: float, b: float, t: float) -> float:
    """Shortest-arc linear interpolation between two angles in degrees."""
    delta = ((b - a) + 180.0) % 360.0 - 180.0
    val = a + delta * t
    return ((val + 180.0) % 360.0) - 180.0


@dataclass
class ReframeKeyframe:
    t_sec: float  # Seconds relative to segment in_sec
    yaw: float
    pitch: float = 0.0
    fov: float = 115.0
    roll: float = 0.0
    warning: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "t_sec": round(float(self.t_sec), 3),
            "yaw": round(float(self.yaw), 1),
            "pitch": round(float(self.pitch), 1),
            "fov": round(float(self.fov), 1),
            "roll": round(float(self.roll), 1),
        }
        if self.warning:
            out["warning"] = str(self.warning)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any], seg_in_sec: float = 0.0, fallback: tuple[float, float, float, float] = (0.0, 0.0, 115.0, 0.0)) -> "ReframeKeyframe":
        if "t_sec" in data:
            t_sec = float(data["t_sec"])
        elif "t" in data:
            t_sec = float(data["t"])
        elif "sec" in data:
            t_sec = float(data["sec"])
        elif "time" in data:
            t_sec = float(data["time"])
        elif "src_sec" in data:
            t_sec = float(data["src_sec"]) - seg_in_sec
        else:
            t_sec = 0.0
        fb_yaw, fb_pitch, fb_fov, fb_roll = fallback
        return cls(
            t_sec=max(0.0, t_sec),
            yaw=float(data.get("yaw", data.get("yaw_deg", fb_yaw))),
            pitch=float(data.get("pitch", data.get("pitch_deg", fb_pitch))),
            fov=float(data.get("fov", data.get("fov_deg", fb_fov))),
            roll=float(data.get("roll", data.get("roll_deg", fb_roll))),
            warning=str(data.get("warning") or ""),
        )


def parse_keyframes(raw_list: Any, seg_in_sec: float = 0.0, fallback: tuple[float, float, float, float] = (0.0, 0.0, 115.0, 0.0)) -> list[ReframeKeyframe]:
    if not isinstance(raw_list, list):
        return []
    kfs = [ReframeKeyframe.from_dict(item, seg_in_sec=seg_in_sec, fallback=fallback) for item in raw_list if isinstance(item, dict)]
    kfs.sort(key=lambda k: k.t_sec)
    return kfs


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
    keyframes: list[ReframeKeyframe] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def duration_sec(self) -> float:
        return max(0.0, self.out_sec - self.in_sec)

    @property
    def label(self) -> str:
        return self.beat or self.id or self.clip_id

    def sample_reframe(self, local_sec: float) -> tuple[float, float, float, float]:
        """Return interpolated (yaw, pitch, roll, fov) at segment-relative `local_sec`."""
        if not self.keyframes:
            return self.yaw, self.pitch, self.roll, self.fov
        kfs = sorted(self.keyframes, key=lambda k: k.t_sec)
        t = max(0.0, min(local_sec, self.duration_sec))
        if t <= kfs[0].t_sec:
            k = kfs[0]
            return k.yaw, k.pitch, k.roll, k.fov
        if t >= kfs[-1].t_sec:
            k = kfs[-1]
            return k.yaw, k.pitch, k.roll, k.fov
        for k0, k1 in zip(kfs, kfs[1:]):
            if k0.t_sec <= t <= k1.t_sec:
                span = k1.t_sec - k0.t_sec
                if span <= 1e-6:
                    return k1.yaw, k1.pitch, k1.roll, k1.fov
                alpha = (t - k0.t_sec) / span
                return (
                    _lerp_angle_deg(k0.yaw, k1.yaw, alpha),
                    k0.pitch + (k1.pitch - k0.pitch) * alpha,
                    k0.roll + (k1.roll - k0.roll) * alpha,
                    k0.fov + (k1.fov - k0.fov) * alpha,
                )
        k = kfs[-1]
        return k.yaw, k.pitch, k.roll, k.fov

    def sync_keyframes_to_raw(self) -> None:
        if self.keyframes:
            self.keyframes.sort(key=lambda k: k.t_sec)
            self.raw["keyframes"] = [k.to_dict() for k in self.keyframes]
        else:
            self.raw.pop("keyframes", None)

    def set_keyframe(
        self,
        local_sec: float,
        yaw: float,
        pitch: float,
        fov: float,
        roll: float | None = None,
        tol: float = 0.05,
    ) -> ReframeKeyframe:
        t = max(0.0, min(float(local_sec), self.duration_sec))
        r = self.roll if roll is None else float(roll)
        for kf in self.keyframes:
            if abs(kf.t_sec - t) <= tol:
                kf.yaw = float(yaw)
                kf.pitch = float(pitch)
                kf.fov = float(fov)
                kf.roll = r
                self.sync_keyframes_to_raw()
                return kf
        kf = ReframeKeyframe(t_sec=t, yaw=float(yaw), pitch=float(pitch), fov=float(fov), roll=r)
        self.keyframes.append(kf)
        self.sync_keyframes_to_raw()
        return kf

    def remove_keyframe_near(self, local_sec: float, tol: float = 0.15) -> bool:
        if not self.keyframes:
            return False
        t = max(0.0, min(float(local_sec), self.duration_sec))
        best_idx = min(range(len(self.keyframes)), key=lambda i: abs(self.keyframes[i].t_sec - t))
        if abs(self.keyframes[best_idx].t_sec - t) <= tol:
            del self.keyframes[best_idx]
            self.sync_keyframes_to_raw()
            return True
        return False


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


def contact_sheet_to_edl(source_path: str | Path, contact_card: dict[str, Any]) -> EDLDocument:
    events = contact_card.get("events")
    if not isinstance(events, list) or not events:
        raise ValueError("The Contact Sheet has no events to add to the timeline.")

    source = Path(source_path).resolve()
    clip_id = str(contact_card.get("clip_id") or source.stem)
    media_format = str(contact_card.get("format") or "").upper()
    is_360 = media_format == "360" or source.suffix.lower() == ".osv"
    try:
        fps = float(contact_card.get("fps") or 50.0)
    except (TypeError, ValueError) as exc:
        raise ValueError("The Contact Sheet has an invalid frame rate.") from exc
    if not math.isfinite(fps) or fps <= 0:
        raise ValueError("The Contact Sheet has an invalid frame rate.")

    segments: list[EDLSegment] = []
    for index, event in enumerate(events, start=1):
        if not isinstance(event, dict):
            raise ValueError(f"Contact Sheet event {index} is not an object.")
        kind = str(event.get("kind") or "speech").lower()
        if kind not in {"speech", "silence"}:
            raise ValueError(f"Contact Sheet event {index} has unsupported kind '{kind}'.")
        try:
            in_sec = float(event.get("start_sec", 0.0))
            out_sec = float(event.get("end_sec", in_sec))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Contact Sheet event {index} has invalid timing.") from exc
        if not math.isfinite(in_sec) or not math.isfinite(out_sec) or in_sec < 0 or out_sec <= in_sec:
            raise ValueError(f"Contact Sheet event {index} has an invalid time range.")

        transcript = str(event.get("transcript_clean") or event.get("transcript_raw") or "").strip()
        segments.append(
            EDLSegment(
                id=f"event_{index}",
                clip_id=clip_id,
                source_path=str(source),
                beat=transcript if kind == "speech" and transcript else ("Dialog" if kind == "speech" else "Silence"),
                in_sec=in_sec,
                out_sec=out_sec,
                fps=fps,
                is_360=is_360,
                transcript_cue=transcript if kind == "speech" else "",
                raw=dict(event),
            )
        )

    return EDLDocument(
        path=source,
        segments=segments,
        raw=dict(contact_card),
        default_fps=fps,
        schema_kind="edl",
        name=f"Contact Sheet · {clip_id}",
    )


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
    default_fps = float(raw.get("fps") or raw.get("default_fps") or defaults.get("fps") or 50.0)
    top_clip = raw.get("clip") or ""
    media_root_raw = raw.get("media_root")
    media_root = Path(media_root_raw) if media_root_raw else None
    schema_kind = "reframe_plan" if top_clip or "render_defaults" in raw else "edl"

    segments: list[EDLSegment] = []
    for idx, item in enumerate(raw.get("segments", []), start=1):
        reframe = item.get("reframe") if isinstance(item.get("reframe"), dict) else {}
        src_ref = item.get("source_file") or item.get("source_path") or item.get("clip") or top_clip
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

        raw_kfs = item.get("keyframes", reframe.get("keyframes"))
        keyframes = parse_keyframes(raw_kfs, seg_in_sec=in_sec, fallback=(yaw, pitch, fov, roll))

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
                keyframes=keyframes,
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
            if seg.keyframes:
                item["keyframes"] = [k.to_dict() for k in sorted(seg.keyframes, key=lambda k: k.t_sec)]
            else:
                item.pop("keyframes", None)
        else:
            ref = dict(item["reframe"]) if isinstance(item.get("reframe"), dict) else {}
            ref["projection"] = ref.get("projection", "360-to-rectilinear")
            ref["yaw_deg"] = round(seg.yaw, 1)
            ref["pitch_deg"] = round(seg.pitch, 1)
            ref["roll_deg"] = round(seg.roll, 1)
            ref["fov_deg"] = round(seg.fov, 1)
            ref["stab"] = seg.stab
            if seg.keyframes:
                ref["keyframes"] = [k.to_dict() for k in sorted(seg.keyframes, key=lambda k: k.t_sec)]
            else:
                ref.pop("keyframes", None)
            item["reframe"] = ref
        new_segments.append(item)
    updated_raw["segments"] = new_segments
    out_path.write_text(json.dumps(updated_raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    doc.path = out_path
    doc.raw = updated_raw
    return out_path
