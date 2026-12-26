from __future__ import annotations

from pathlib import Path
from string import Template
import re
from typing import Any, Callable

from PIL import Image

from edl_model import EDLDocument, EDLSegment, ReframeKeyframe
from llm_service import LLMService
from osv_renderer import discover_osvpy_dll
from osvpy import OsvClip


STAB_MODE = "smooth-horizon"
SAMPLE_INTERVAL_SEC = 0.5  # 2 fps
YAW_ANGLES = (0, 90, 180, 270)
TILE_FOV = 115.0

TILE_W = 320
TILE_H = 180
COL_GAP = 8
ROW_GAP = 10
OUTER_PAD = 8
BG_COLOR = (18, 18, 22)
MAX_ROWS_PER_PAGE = 12  # 6 seconds per page/chunk keeps peak VLLM GPU VRAM bounded

REF_DURATION_SEC = 2.0
REF_FRAME_COUNT = 4  # last 2 seconds at 2 fps

MAX_YAW_SPEED_DEG_PER_SEC = 60.0  # 90° turn >= 1.5s; 180° turn >= 3.0s
MIN_YAW_SWING_CHECK_DEG = 10.0  # ignore tiny sub-10° jitter for speed checks
MIN_YAW_CHANGE_INTERVAL_SEC = 2.0  # hold each viewing direction >= 2.0s before another yaw shift
MIN_SIGNIFICANT_YAW_CHANGE_DEG = 15.0
MAX_YAW_REFRAME_ATTEMPTS = 2  # initial attempt + 1 retry with rejection reason

PROMPT_PATH = Path(__file__).resolve().parent / "prompts" / "group_reframe_section.md"

GROUP_REFRAME_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "reasoning": {"type": "STRING"},
        "keyframes": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "t_sec": {"type": "NUMBER"},
                    "yaw": {"type": "NUMBER"},
                    "pitch": {"type": "NUMBER"},
                    "fov": {"type": "NUMBER"},
                    "roll": {"type": "NUMBER"},
                },
                "required": ["t_sec", "yaw", "pitch", "fov"],
            },
        },
    },
    "required": ["reasoning", "keyframes"],
}


def _safe_name(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "").strip())
    return cleaned.strip("._") or "item"


def _wrap_yaw(deg: float) -> float:
    return ((float(deg) + 180.0) % 360.0) - 180.0


def _shortest_yaw_delta_deg(yaw_from: float, yaw_to: float) -> float:
    return ((float(yaw_to) - float(yaw_from)) + 180.0) % 360.0 - 180.0


def validate_yaw_transitions(
    keyframes: list[ReframeKeyframe],
    *,
    max_speed_deg_per_sec: float = MAX_YAW_SPEED_DEG_PER_SEC,
    min_swing_check_deg: float = MIN_YAW_SWING_CHECK_DEG,
    min_change_interval_sec: float = MIN_YAW_CHANGE_INTERVAL_SEC,
    min_significant_change_deg: float = MIN_SIGNIFICANT_YAW_CHANGE_DEG,
) -> tuple[list[str], dict[int, list[str]]]:
    """Validate keyframes against fast yaw swings and too-frequent yaw changes.

    Returns ``(reasons, warnings_by_kf_index)``. Empty ``reasons`` means all transitions pass.
    """
    reasons: list[str] = []
    per_kf: dict[int, list[str]] = {}
    last_sig_change_t: float | None = None

    for i in range(1, len(keyframes)):
        k0 = keyframes[i - 1]
        k1 = keyframes[i]
        dt = max(0.0, float(k1.t_sec) - float(k0.t_sec))
        delta = _shortest_yaw_delta_deg(k0.yaw, k1.yaw)
        abs_delta = abs(delta)

        # 1. Fast yaw swing check
        if abs_delta >= min_swing_check_deg:
            if dt <= 1e-6:
                reason = (
                    f"Instant yaw jump of {abs_delta:.1f}° ({k0.yaw:.1f}° -> {k1.yaw:.1f}°) "
                    f"at t={k1.t_sec:.2f}s (max {max_speed_deg_per_sec:.0f} deg/s)."
                )
                reasons.append(reason)
                per_kf.setdefault(i, []).append(reason)
            else:
                speed = abs_delta / dt
                if speed > max_speed_deg_per_sec:
                    reason = (
                        f"Fast yaw swing of {abs_delta:.1f}° in {dt:.2f}s ({speed:.1f} deg/s > "
                        f"{max_speed_deg_per_sec:.0f} deg/s) between t={k0.t_sec:.2f}s ({k0.yaw:.1f}°) "
                        f"and t={k1.t_sec:.2f}s ({k1.yaw:.1f}°)."
                    )
                    reasons.append(reason)
                    per_kf.setdefault(i, []).append(reason)

        # 2. Too-frequent yaw change check
        if abs_delta >= min_significant_change_deg:
            if last_sig_change_t is not None:
                gap = float(k1.t_sec) - last_sig_change_t
                if gap < min_change_interval_sec:
                    reason = (
                        f"Yaw changed too frequently: {gap:.2f}s since previous yaw change "
                        f"(min {min_change_interval_sec:.1f}s) at t={k1.t_sec:.2f}s "
                        f"({k0.yaw:.1f}° -> {k1.yaw:.1f}°, Δ={abs_delta:.1f}°)."
                    )
                    reasons.append(reason)
                    per_kf.setdefault(i, []).append(reason)
            last_sig_change_t = float(k1.t_sec)

    return reasons, per_kf


def _is_segment_360(seg: EDLSegment) -> bool:
    if seg.is_360:
        return True
    src = str(seg.source_path or "").strip()
    return bool(src and Path(src).suffix.lower() == ".osv")


def _is_segment_included(seg: EDLSegment) -> bool:
    raw = seg.raw if isinstance(seg.raw, dict) else {}
    return raw.get("included", True) is not False


def reframe_sheets_dir(
    project_path: Path | str | None,
    working_folder: Path | str | None,
    group_id: str,
) -> Path:
    if project_path:
        base = Path(project_path).resolve().parent
    elif working_folder:
        base = Path(working_folder).resolve()
    else:
        base = Path(__file__).resolve().parent
    out = base / ".reframe_sheets" / _safe_name(group_id)
    out.mkdir(parents=True, exist_ok=True)
    return out


def _resolve_media_input(source_path: str | Path) -> str:
    src = Path(source_path)
    lrf = src.with_suffix(".LRF")
    if lrf.is_file():
        return str(lrf)
    return str(src)


def _open_osv_clip(
    source_path: str | Path,
    clip_cache: dict[str, tuple[OsvClip, float, int]],
    *,
    stab: str = STAB_MODE,
    dll_path: str | None = None,
) -> tuple[OsvClip, float, int]:
    media_in = _resolve_media_input(source_path)
    cache_key = f"{media_in}|{stab}"
    if cache_key in clip_cache:
        return clip_cache[cache_key]
    resolved_dll = dll_path or discover_osvpy_dll()
    if not resolved_dll:
        raise RuntimeError("osvpy.dll not found for 360° contact sheet rendering.")
    clip = OsvClip(media_in, color="709", stab=stab, device="auto", dll_path=Path(resolved_dll))
    fps = float(getattr(clip.info, "fps", 50.0) or 50.0)
    frame_count = int(getattr(clip.info, "frame_count", 0) or 0)
    clip_cache[cache_key] = (clip, fps, frame_count)
    return clip, fps, frame_count


def _close_clip_cache(clip_cache: dict[str, tuple[OsvClip, float, int]]) -> None:
    for clip, _fps, _cnt in clip_cache.values():
        try:
            clip.close()
        except Exception:
            pass
    clip_cache.clear()


def _sample_timestamps(in_sec: float, out_sec: float, interval_sec: float = SAMPLE_INTERVAL_SEC) -> list[float]:
    dur = max(0.0, float(out_sec) - float(in_sec))
    if dur <= 1e-3:
        return [float(in_sec)]
    times: list[float] = []
    idx = 0
    while True:
        offset = idx * interval_sec
        if offset >= dur - 1e-6:
            break
        times.append(float(in_sec) + offset)
        idx += 1
    if not times:
        times.append(float(in_sec))
    return times


def _last_ref_local_timestamps(dur_sec: float, ref_duration: float = REF_DURATION_SEC, count: int = REF_FRAME_COUNT) -> list[float]:
    dur = max(0.0, float(dur_sec))
    if count <= 1 or dur <= 1e-3:
        return [max(0.0, dur * 0.5)] * max(1, count)
    if dur >= ref_duration:
        start = dur - ref_duration
        step = ref_duration / float(count)
        return [min(dur, max(0.0, start + i * step)) for i in range(count)]
    step = dur / float(count)
    return [min(dur, max(0.0, i * step)) for i in range(count)]


def _render_frame(
    clip: OsvClip,
    fps: float,
    frame_count: int,
    source_sec: float,
    *,
    yaw: float,
    pitch: float = 0.0,
    roll: float = 0.0,
    fov: float = TILE_FOV,
    width: int = TILE_W,
    height: int = TILE_H,
) -> Image.Image:
    fidx = max(0, int(round(float(source_sec) * fps)))
    if frame_count > 0:
        fidx = min(fidx, frame_count - 1)
    img = clip.render_image(
        fidx,
        width,
        height,
        yaw=float(yaw),
        pitch=float(pitch),
        roll=float(roll),
        fov=float(fov),
    ).convert("RGB")
    if img.size != (width, height):
        img = img.resize((width, height), Image.Resampling.BILINEAR)
    return img


def build_pure_4yaw_contact_sheets(
    clip: OsvClip,
    fps: float,
    frame_count: int,
    in_sec: float,
    out_sec: float,
    out_dir: Path,
    file_prefix: str,
    *,
    interval_sec: float = SAMPLE_INTERVAL_SEC,
    tile_w: int = TILE_W,
    tile_h: int = TILE_H,
    col_gap: int = COL_GAP,
    row_gap: int = ROW_GAP,
    outer_pad: int = OUTER_PAD,
    max_rows_per_page: int = MAX_ROWS_PER_PAGE,
    fov: float = TILE_FOV,
) -> tuple[list[Path], list[float]]:
    """Build pure frame-only contact sheet JPEG(s) with yaw 0, 90, 180, 270 per row and no text."""
    out_dir.mkdir(parents=True, exist_ok=True)
    timestamps = _sample_timestamps(in_sec, out_sec, interval_sec=interval_sec)
    n_cols = len(YAW_ANGLES)
    saved_paths: list[Path] = []
    safe_prefix = _safe_name(file_prefix)

    pages = [timestamps[i : i + max_rows_per_page] for i in range(0, len(timestamps), max_rows_per_page)]
    for page_idx, page_times in enumerate(pages, start=1):
        n_rows = len(page_times)
        canvas_w = outer_pad * 2 + n_cols * tile_w + (n_cols - 1) * col_gap
        canvas_h = outer_pad * 2 + n_rows * tile_h + (n_rows - 1) * row_gap
        canvas = Image.new("RGB", (canvas_w, canvas_h), BG_COLOR)

        for r_idx, src_sec in enumerate(page_times):
            y0 = outer_pad + r_idx * (tile_h + row_gap)
            for c_idx, yaw in enumerate(YAW_ANGLES):
                x0 = outer_pad + c_idx * (tile_w + col_gap)
                tile = _render_frame(
                    clip,
                    fps,
                    frame_count,
                    src_sec,
                    yaw=float(yaw),
                    pitch=0.0,
                    roll=0.0,
                    fov=fov,
                    width=tile_w,
                    height=tile_h,
                )
                canvas.paste(tile, (x0, y0))

        suffix = f"_p{page_idx:02d}" if len(pages) > 1 else ""
        out_path = out_dir / f"{safe_prefix}_sheet{suffix}.jpg"
        canvas.save(out_path, format="JPEG", quality=88)
        saved_paths.append(out_path)

    return saved_paths, timestamps


def build_prev_reframe_reference_sheet(
    clip: OsvClip,
    fps: float,
    frame_count: int,
    seg: EDLSegment,
    out_dir: Path,
    file_prefix: str,
    *,
    ref_duration_sec: float = REF_DURATION_SEC,
    ref_frame_count: int = REF_FRAME_COUNT,
    tile_w: int = TILE_W,
    tile_h: int = TILE_H,
    col_gap: int = COL_GAP,
    outer_pad: int = OUTER_PAD,
) -> Path:
    """Render the last 2 seconds (4 reframed flat frames) as a single pure-frame horizontal row."""
    out_dir.mkdir(parents=True, exist_ok=True)
    local_times = _last_ref_local_timestamps(seg.duration_sec, ref_duration=ref_duration_sec, count=ref_frame_count)
    n_cols = len(local_times)
    canvas_w = outer_pad * 2 + n_cols * tile_w + (n_cols - 1) * col_gap
    canvas_h = outer_pad * 2 + tile_h
    canvas = Image.new("RGB", (canvas_w, canvas_h), BG_COLOR)

    for c_idx, local_t in enumerate(local_times):
        yaw, pitch, roll, fov = seg.sample_reframe(local_t)
        src_sec = float(seg.in_sec) + local_t
        x0 = outer_pad + c_idx * (tile_w + col_gap)
        tile = _render_frame(
            clip,
            fps,
            frame_count,
            src_sec,
            yaw=yaw,
            pitch=pitch,
            roll=roll,
            fov=fov,
            width=tile_w,
            height=tile_h,
        )
        canvas.paste(tile, (x0, outer_pad))

    out_path = out_dir / f"{_safe_name(file_prefix)}_prev_ref.jpg"
    canvas.save(out_path, format="JPEG", quality=88)
    return out_path


def _sanitize_keyframes(raw_kfs: Any, seg_dur: float) -> list[ReframeKeyframe]:
    if not isinstance(raw_kfs, list):
        return []
    out: list[ReframeKeyframe] = []
    for item in raw_kfs:
        if not isinstance(item, dict):
            continue
        try:
            t_rel = max(0.0, min(float(seg_dur), float(item.get("t_sec", 0.0))))
            yaw = _wrap_yaw(float(item.get("yaw", 0.0)))
            pitch = max(-90.0, min(90.0, float(item.get("pitch", 0.0))))
            fov = max(65.0, min(125.0, float(item.get("fov", 105.0))))
            roll = max(-45.0, min(45.0, float(item.get("roll", 0.0))))
        except (TypeError, ValueError):
            continue
        out.append(ReframeKeyframe(t_sec=t_rel, yaw=yaw, pitch=pitch, fov=fov, roll=roll))
    out.sort(key=lambda k: k.t_sec)
    deduped: list[ReframeKeyframe] = []
    for kf in out:
        if deduped and abs(kf.t_sec - deduped[-1].t_sec) < 0.05:
            deduped[-1] = kf
        else:
            deduped.append(kf)
    return deduped


def _load_prompt_template() -> Template:
    return Template(PROMPT_PATH.read_text(encoding="utf-8"))


def _apply_smooth_horizon_all(doc: EDLDocument) -> int:
    count = 0
    for seg in doc.segments:
        seg.stab = STAB_MODE
        if isinstance(seg.raw, dict):
            seg.raw["stab"] = STAB_MODE
        count += 1
    return count


def reframe_group_edl(
    doc: EDLDocument,
    llm_service: LLMService,
    *,
    group_id: str,
    location: str = "",
    group_storyline: str = "",
    out_dir: Path | None = None,
    project_path: Path | str | None = None,
    working_folder: Path | str | None = None,
    dll_path: str | None = None,
    only_segment_id: str | None = None,
    on_progress: Callable[[str], None] | None = None,
    on_section_started: Callable[[str, EDLSegment], None] | None = None,
    on_section_reframed: Callable[[str, EDLSegment, list[Path], Path | None], None] | None = None,
    log_fn: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Set Stab='smooth-horizon' for all clips, build pure 2fps 4-yaw contact sheets for included 360° sections,
    call VLLM once per contact-sheet chunk (sending at most one chunk page plus optional 2s continuity strip
    per request to prevent GPU OOM on long sections), merge and validate keyframes, and save contact sheets.

    If ``only_segment_id`` is provided, only that included 360° section is reframed (its stab is set to
    ``smooth-horizon`` and the preceding included 360° section's existing reframed last 2s is used as continuity
    reference when available).
    """
    def _log(msg: str) -> None:
        if log_fn:
            log_fn(msg)

    all_target_segments = [s for s in doc.segments if _is_segment_included(s) and _is_segment_360(s)]
    target_dir = out_dir or reframe_sheets_dir(project_path, working_folder, group_id)

    prev_seed_seg: EDLSegment | None = None
    prev_seed_order: int = 0
    if only_segment_id:
        match_idx = next((i for i, s in enumerate(all_target_segments) if s.id == only_segment_id), -1)
        if match_idx < 0:
            _log(f"[Reframe] Segment {only_segment_id!r} not found among included 360° sections in group {group_id!r}")
            return {
                "group_id": group_id,
                "stab": STAB_MODE,
                "stab_updated": 0,
                "out_dir": str(target_dir),
                "sections_total": 0,
                "sections_reframed": 0,
                "saved_sheets": [],
                "saved_refs": [],
                "errors": [f"Segment {only_segment_id!r} is not an included 360° section."],
            }
        target_seg = all_target_segments[match_idx]
        target_seg.stab = STAB_MODE
        if isinstance(target_seg.raw, dict):
            target_seg.raw["stab"] = STAB_MODE
        stab_updated = 1
        _log(f"[Reframe] Single-section reframe for {only_segment_id!r} in group {group_id!r} (order {match_idx + 1}/{len(all_target_segments)})")
        if match_idx > 0:
            prev_seed_seg = all_target_segments[match_idx - 1]
            prev_seed_order = match_idx
        target_segments = [(match_idx + 1, target_seg)]
    else:
        stab_updated = _apply_smooth_horizon_all(doc)
        _log(f"[Reframe] Set stab={STAB_MODE!r} on {stab_updated} segment(s) in group {group_id!r}")
        target_segments = list(enumerate(all_target_segments, start=1))

    summary: dict[str, Any] = {
        "group_id": group_id,
        "stab": STAB_MODE,
        "stab_updated": stab_updated,
        "out_dir": str(target_dir),
        "sections_total": len(target_segments),
        "sections_reframed": 0,
        "sections_with_yaw_warnings": 0,
        "saved_sheets": [],
        "saved_refs": [],
        "errors": [],
    }
    if not target_segments:
        _log(f"[Reframe] No included 360° sections to reframe in group {group_id!r}")
        if on_progress:
            on_progress(f"Reframe {group_id}: no included 360° sections (Stab set to {STAB_MODE}).")
        return summary

    prompt_tpl = _load_prompt_template()
    clip_cache: dict[str, tuple[OsvClip, float, int]] = {}
    prev_ref_path: Path | None = None
    prev_ref_seg_id: str = ""

    try:
        if prev_seed_seg is not None:
            prev_src = Path(str(prev_seed_seg.source_path or ""))
            if prev_src.is_file():
                try:
                    p_clip, p_fps, p_frames = _open_osv_clip(prev_src, clip_cache, stab=STAB_MODE, dll_path=dll_path)
                    prev_prefix = f"{prev_seed_order:02d}_{prev_seed_seg.id}_{prev_seed_seg.clip_id}"
                    prev_ref_path = build_prev_reframe_reference_sheet(
                        p_clip, p_fps, p_frames, prev_seed_seg, target_dir, prev_prefix
                    )
                    prev_ref_seg_id = prev_seed_seg.id
                    summary["saved_refs"].append(str(prev_ref_path))
                    _log(f"[Reframe] Built continuity reference from previous section {prev_seed_seg.id}: {prev_ref_path.name}")
                except Exception as exc:
                    _log(f"[Reframe] WARN failed to render prev-2s reference strip for {prev_seed_seg.id}: {exc}")

        total_in_group = len(all_target_segments)
        for pos, (idx, seg) in enumerate(target_segments, start=1):
            msg = f"Reframing {group_id} ({pos}/{len(target_segments)}): {seg.id} ({seg.clip_id} {seg.in_sec:.1f}–{seg.out_sec:.1f}s)…"
            _log(f"[Reframe] {msg}")
            if on_section_started:
                on_section_started(group_id, seg)
            if on_progress:
                on_progress(msg)

            src_path = Path(str(seg.source_path or ""))
            if not src_path.is_file():
                err = f"{seg.id}: source file not found ({src_path})"
                summary["errors"].append(err)
                _log(f"[Reframe] SKIP {err}")
                continue

            try:
                clip, fps, frame_count = _open_osv_clip(src_path, clip_cache, stab=STAB_MODE, dll_path=dll_path)
            except Exception as exc:
                err = f"{seg.id}: failed to open clip ({exc})"
                summary["errors"].append(err)
                _log(f"[Reframe] ERROR {err}")
                continue

            file_prefix = f"{idx:02d}_{seg.id}_{seg.clip_id}"
            sheet_paths, sampled_times = build_pure_4yaw_contact_sheets(
                clip,
                fps,
                frame_count,
                seg.in_sec,
                seg.out_sec,
                target_dir,
                file_prefix,
            )
            summary["saved_sheets"].extend(str(p) for p in sheet_paths)
            _log(
                f"[Reframe] Saved {len(sheet_paths)} contact sheet(s) for {seg.id} "
                f"({len(sampled_times)} rows @ {SAMPLE_INTERVAL_SEC}s): {[p.name for p in sheet_paths]}"
            )

            dur = max(0.0, seg.duration_sec)
            used_ref = prev_ref_path if (prev_ref_path is not None and prev_ref_path.is_file()) else None

            chunk_times_list = [
                sampled_times[i : i + MAX_ROWS_PER_PAGE]
                for i in range(0, len(sampled_times), MAX_ROWS_PER_PAGE)
            ] or [sampled_times]
            n_chunks = len(sheet_paths)
            if n_chunks > 1:
                _log(
                    f"[Reframe] Chunking long section {seg.id} ({dur:.2f}s, {len(sampled_times)} rows) "
                    f"into {n_chunks} VLLM call(s) (max {MAX_ROWS_PER_PAGE} rows/chunk)"
                )

            merged_kfs: list[ReframeKeyframe] = []
            reasoning_parts: list[str] = []
            call_failed = False
            chunk_prev_ref: Path | None = used_ref
            chunk_prev_label = prev_ref_seg_id

            for c_idx, (sheet_path, chunk_times) in enumerate(zip(sheet_paths, chunk_times_list), start=1):
                chunk_start_rel = max(0.0, min(dur, float(chunk_times[0]) - float(seg.in_sec)))
                if c_idx < n_chunks:
                    next_start_rel = max(
                        chunk_start_rel,
                        min(dur, float(chunk_times_list[c_idx][0]) - float(seg.in_sec)),
                    )
                    chunk_end_rel = next_start_rel
                else:
                    chunk_end_rel = dur
                chunk_dur = max(0.05, chunk_end_rel - chunk_start_rel)
                chunk_in_sec = float(seg.in_sec) + chunk_start_rel
                chunk_out_sec = float(seg.in_sec) + chunk_end_rel

                image_paths: list[Path] = []
                if chunk_prev_ref is not None and chunk_prev_ref.is_file():
                    image_paths.append(chunk_prev_ref)
                    if c_idx == 1:
                        ref_desc = (
                            f"- Image 1: reference strip from the LAST 2 SECONDS (4 flat reframed frames, 0.5s apart) "
                            f"of the previous section ({chunk_prev_label})."
                        )
                    else:
                        ref_desc = (
                            f"- Image 1: reference strip from the LAST 2 SECONDS (4 flat reframed frames, 0.5s apart) "
                            f"of the preceding chunk ({c_idx - 1}/{n_chunks}) of THIS SAME section ({seg.id})."
                        )
                    sheet_label = f"Image 2"
                else:
                    ref_desc = ""
                    sheet_label = f"Image 1"

                if n_chunks == 1:
                    chunk_note = (
                        f"- {sheet_label}: current section 4-yaw contact sheet "
                        f"({len(chunk_times)} rows, 0.5s apart, 4 columns = yaw 0, 90, 180, 270 left-to-right)."
                    )
                else:
                    chunk_note = (
                        f"- {sheet_label}: chunk {c_idx}/{n_chunks} of section {seg.id} covering "
                        f"{chunk_start_rel:.2f}s–{chunk_end_rel:.2f}s of {dur:.2f}s total "
                        f"({len(chunk_times)} rows, 0.5s apart, 4 columns = yaw 0, 90, 180, 270 left-to-right). "
                        f"Output t_sec relative to the start of THIS chunk (0.0 to {chunk_dur:.2f})."
                    )
                img_desc = f"{ref_desc}\n{chunk_note}" if ref_desc else chunk_note
                image_paths.append(sheet_path)

                if n_chunks == 1:
                    chunk_max_kfs = max(3, min(12, int(round(dur / 2.0)) + 2))
                else:
                    chunk_max_kfs = max(2, min(8, int(round(chunk_dur / 2.0)) + 2))

                prev_kf_context = ""
                if c_idx > 1 and merged_kfs:
                    last_kf = merged_kfs[-1]
                    prev_kf_context = (
                        f"\n\nCONTINUITY NOTE (chunk {c_idx}/{n_chunks} of {seg.id}):\n"
                        f"The previous chunk ended at section t={last_kf.t_sec:.2f}s with "
                        f"yaw={last_kf.yaw:.1f}°, pitch={last_kf.pitch:.1f}°, fov={last_kf.fov:.1f}°, roll={last_kf.roll:.1f}°. "
                        "Keep your first keyframe (local t_sec=0.0) smoothly connected to this framing "
                        "(yaw speed <= 60 deg/s, hold each direction >= 2.0s)."
                    )

                _log(
                    f"[Reframe] Sending {seg.id} chunk {c_idx}/{n_chunks} "
                    f"[{chunk_start_rel:.2f}–{chunk_end_rel:.2f}s] images={[p.name for p in image_paths]}"
                )
                if n_chunks > 1 and on_progress:
                    on_progress(
                        f"Reframing {group_id} ({pos}/{len(target_segments)}): "
                        f"{seg.id} chunk {c_idx}/{n_chunks} ({chunk_start_rel:.1f}–{chunk_end_rel:.1f}s)…"
                    )

                chunk_kfs: list[ReframeKeyframe] = []
                chunk_reasoning = ""
                retry_feedback = ""

                for attempt in range(1, MAX_YAW_REFRAME_ATTEMPTS + 1):
                    prompt = prompt_tpl.substitute(
                        group_id=group_id,
                        location=location or "(unspecified)",
                        group_storyline=group_storyline or "(none)",
                        section_order=str(idx),
                        total_sections=str(total_in_group),
                        segment_id=seg.id if n_chunks == 1 else f"{seg.id} (chunk {c_idx}/{n_chunks})",
                        clip_id=seg.clip_id,
                        duration_sec=f"{(dur if n_chunks == 1 else chunk_dur):.2f}",
                        in_sec=f"{(seg.in_sec if n_chunks == 1 else chunk_in_sec):.2f}",
                        out_sec=f"{(seg.out_sec if n_chunks == 1 else chunk_out_sec):.2f}",
                        beat=seg.beat or "(none)",
                        transcript_cue=seg.transcript_cue or "(no dialog)",
                        image_description=img_desc,
                        max_keyframes=str(chunk_max_kfs),
                        retry_feedback=f"{prev_kf_context}{retry_feedback}",
                    )
                    try:
                        result = llm_service.generate_json(prompt, image_paths, GROUP_REFRAME_SCHEMA)
                    except Exception as exc:
                        err = (
                            f"{seg.id} (chunk {c_idx}/{n_chunks}): VLLM call failed on attempt "
                            f"{attempt}/{MAX_YAW_REFRAME_ATTEMPTS} ({exc})"
                        )
                        summary["errors"].append(err)
                        _log(f"[Reframe] ERROR {err}")
                        call_failed = True
                        break

                    local_kfs = _sanitize_keyframes(result.get("keyframes"), dur if n_chunks == 1 else chunk_dur)
                    chunk_reasoning = str(result.get("reasoning") or "").strip()
                    if not local_kfs:
                        fallback_src = merged_kfs[-1] if merged_kfs else None
                        local_kfs = [
                            ReframeKeyframe(
                                t_sec=0.0,
                                yaw=fallback_src.yaw if fallback_src else seg.yaw,
                                pitch=fallback_src.pitch if fallback_src else seg.pitch,
                                fov=fallback_src.fov if fallback_src else seg.fov,
                                roll=0.0,
                            )
                        ]

                    if n_chunks == 1:
                        chunk_kfs = local_kfs
                        val_kfs = chunk_kfs
                    else:
                        chunk_kfs = [
                            ReframeKeyframe(
                                t_sec=round(max(0.0, min(dur, chunk_start_rel + kf.t_sec)), 3),
                                yaw=kf.yaw,
                                pitch=kf.pitch,
                                fov=kf.fov,
                                roll=kf.roll,
                            )
                            for kf in local_kfs
                        ]
                        val_kfs = ([merged_kfs[-1]] + chunk_kfs) if merged_kfs else chunk_kfs

                    chunk_yaw_reasons, _ = validate_yaw_transitions(val_kfs)
                    if not chunk_yaw_reasons:
                        if attempt > 1:
                            _log(
                                f"[Reframe] {seg.id} chunk {c_idx}/{n_chunks} passed yaw constraints "
                                f"on retry attempt {attempt}/{MAX_YAW_REFRAME_ATTEMPTS}"
                            )
                        break

                    reason_block = "\n".join(f"- {r}" for r in chunk_yaw_reasons)
                    if attempt < MAX_YAW_REFRAME_ATTEMPTS:
                        _log(
                            f"[Reframe] REJECTED {seg.id} chunk {c_idx}/{n_chunks} attempt "
                            f"{attempt}/{MAX_YAW_REFRAME_ATTEMPTS} ({len(chunk_yaw_reasons)} yaw violation(s)): "
                            f"{chunk_yaw_reasons}"
                        )
                        prev_kfs_text = [k.to_dict() for k in local_kfs]
                        retry_feedback = (
                            "\n\nPREVIOUS ATTEMPT REJECTED — please try again and fix ALL of the following issues:\n"
                            f"{reason_block}\n"
                            f"Previous rejected keyframes: {prev_kfs_text}\n"
                            "Use fewer yaw changes, hold angles for at least 2.0 s, and keep yaw speed <= 60 deg/s."
                        )
                        if on_progress:
                            on_progress(
                                f"Retrying reframe for {seg.id} chunk {c_idx}/{n_chunks} "
                                f"(yaw swing rejected, attempt {attempt + 1}/{MAX_YAW_REFRAME_ATTEMPTS})…"
                            )
                    else:
                        _log(
                            f"[Reframe] WARN {seg.id} chunk {c_idx}/{n_chunks} still violates yaw constraints "
                            f"after {MAX_YAW_REFRAME_ATTEMPTS} tries; accepting with warning: {chunk_yaw_reasons}"
                        )

                if call_failed:
                    break

                for kf in chunk_kfs:
                    if merged_kfs and abs(kf.t_sec - merged_kfs[-1].t_sec) < 0.05:
                        merged_kfs[-1] = kf
                    else:
                        merged_kfs.append(kf)

                if chunk_reasoning:
                    if n_chunks == 1:
                        reasoning_parts.append(chunk_reasoning)
                    else:
                        reasoning_parts.append(f"[{chunk_start_rel:.1f}-{chunk_end_rel:.1f}s] {chunk_reasoning}")

                if c_idx < n_chunks:
                    temp_seg = EDLSegment(
                        id=f"{seg.id}_c{c_idx:02d}",
                        clip_id=seg.clip_id,
                        source_path=seg.source_path,
                        beat=seg.beat,
                        in_sec=float(seg.in_sec),
                        out_sec=float(seg.in_sec) + chunk_end_rel,
                        fps=seg.fps,
                        yaw=merged_kfs[0].yaw,
                        pitch=merged_kfs[0].pitch,
                        roll=merged_kfs[0].roll,
                        fov=merged_kfs[0].fov,
                        stab=STAB_MODE,
                        is_360=True,
                        keyframes=list(merged_kfs),
                    )
                    try:
                        chunk_ref_path = build_prev_reframe_reference_sheet(
                            clip,
                            fps,
                            frame_count,
                            temp_seg,
                            target_dir,
                            f"{file_prefix}_c{c_idx:02d}",
                        )
                        chunk_prev_ref = chunk_ref_path
                        chunk_prev_label = f"{seg.id} chunk {c_idx}/{n_chunks}"
                        summary["saved_refs"].append(str(chunk_ref_path))
                        _log(
                            f"[Reframe] Saved intra-section continuity strip for {seg.id} "
                            f"chunk {c_idx}/{n_chunks}: {chunk_ref_path.name}"
                        )
                    except Exception as exc:
                        _log(
                            f"[Reframe] WARN failed to render intra-section continuity strip "
                            f"for {seg.id} chunk {c_idx}/{n_chunks}: {exc}"
                        )
                        chunk_prev_ref = None

            if call_failed:
                continue

            kfs = merged_kfs or [ReframeKeyframe(t_sec=0.0, yaw=seg.yaw, pitch=seg.pitch, fov=seg.fov, roll=0.0)]
            reasoning = " | ".join(reasoning_parts).strip()
            yaw_reasons, yaw_kf_warnings = validate_yaw_transitions(kfs)
            if yaw_reasons:
                for kf_idx, msgs in yaw_kf_warnings.items():
                    if 0 <= kf_idx < len(kfs):
                        kfs[kf_idx].warning = " | ".join(msgs)
                summary["sections_with_yaw_warnings"] += 1

            seg.stab = STAB_MODE
            seg.keyframes = kfs
            seg.yaw = kfs[0].yaw
            seg.pitch = kfs[0].pitch
            seg.roll = kfs[0].roll
            seg.fov = kfs[0].fov
            seg.sync_keyframes_to_raw()
            if isinstance(seg.raw, dict):
                seg.raw["stab"] = STAB_MODE
                seg.raw["reframe_note"] = reasoning
                seg.raw["reframe_sheets"] = [str(p) for p in sheet_paths]
                if yaw_reasons:
                    seg.raw["reframe_yaw_warnings"] = yaw_reasons
                else:
                    seg.raw.pop("reframe_yaw_warnings", None)
                if used_ref is not None:
                    seg.raw["reframe_prev_ref"] = str(used_ref)

            # Build the last-2-seconds (4 frames) reframed flat reference strip for the next section
            try:
                next_ref = build_prev_reframe_reference_sheet(
                    clip,
                    fps,
                    frame_count,
                    seg,
                    target_dir,
                    file_prefix,
                )
                prev_ref_path = next_ref
                prev_ref_seg_id = seg.id
                summary["saved_refs"].append(str(next_ref))
                _log(f"[Reframe] Saved prev-2s flat reference strip for next section: {next_ref.name}")
            except Exception as exc:
                _log(f"[Reframe] WARN failed to render prev-2s reference strip for {seg.id}: {exc}")

            summary["sections_reframed"] += 1
            _log(f"[Reframe] Applied {len(kfs)} keyframe(s) to {seg.id}: {[k.to_dict() for k in kfs]}")
            if on_section_reframed:
                on_section_reframed(group_id, seg, sheet_paths, used_ref)
    finally:
        _close_clip_cache(clip_cache)

    done_msg = (
        f"Reframe complete for {group_id}: {summary['sections_reframed']}/{len(target_segments)} 360° section(s) "
        f"(Stab={STAB_MODE})."
    )
    _log(f"[Reframe] {done_msg} sheets_dir={target_dir}")
    if on_progress:
        on_progress(done_msg)
    return summary
