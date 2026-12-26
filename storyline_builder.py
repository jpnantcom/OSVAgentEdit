from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import re
from string import Template
from typing import Any, Callable
import uuid

from PIL import Image, ImageDraw

from edl_model import EDLDocument, EDLSegment
from llm_edl import PageArtifact, _fetch_yaw_tiles, _load_font
from llm_service import LLMService, create_llm_service
from project_store import SourceMediaItem


PROMPTS_DIR = Path(__file__).resolve().with_name("prompts")
PROMPT_FILES: dict[str, str] = {
    "clip_event": "storyline_clip_event.md",
    "clip_event_cont": "storyline_clip_event_cont.md",
    "group_location": "storyline_group_location.md",
    "group_draft": "storyline_group_draft.md",
    "judge_section": "storyline_judge_section.md",
    "overall_narrative": "storyline_overall_narrative.md",
}

DEFAULT_TIME_GAP_MINUTES = 10.0
DEFAULT_SAMPLE_INTERVAL_SEC = 2.0
DEFAULT_MAX_SAMPLES_PER_CLIP = 24
MAX_JUDGE_TRANSCRIPT_CHARS = 1800
STORYLINE_THUMBNAIL_FRACTIONS: tuple[float, float, float, float] = (0.0, 0.3, 0.6, 0.9)
STORYLINE_THUMBNAIL_VERSION = 1
QUAD_YAWS: tuple[int, int, int, int] = (0, 90, 180, 270)

CLIP_EVENT_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "event": {"type": "STRING"},
        "landmarks": {"type": "ARRAY", "items": {"type": "STRING"}},
        "city_country": {"type": "STRING"},
    },
    "required": ["event", "landmarks", "city_country"],
}

GROUP_LOCATION_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "location": {"type": "STRING"},
    },
    "required": ["location"],
}

GROUP_DRAFT_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "storyline": {"type": "STRING"},
    },
    "required": ["storyline"],
}

JUDGE_SECTION_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "include": {"type": "BOOLEAN"},
        "reason": {"type": "STRING"},
        "beat": {"type": "STRING"},
    },
    "required": ["include", "reason", "beat"],
}

OVERALL_NARRATIVE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "overall_narrative": {"type": "STRING"},
        "story_groups": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "title": {"type": "STRING"},
                    "date_range": {"type": "STRING"},
                    "narrative": {"type": "STRING"},
                    "group_ids": {"type": "ARRAY", "items": {"type": "STRING"}},
                },
                "required": ["title", "date_range", "narrative", "group_ids"],
            },
        },
        "excluded_groups": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "group_id": {"type": "STRING"},
                    "reason": {"type": "STRING"},
                },
                "required": ["group_id", "reason"],
            },
        },
    },
    "required": ["overall_narrative", "story_groups", "excluded_groups"],
}

_FILENAME_TS_RE = re.compile(r"(\d{4})(\d{2})(\d{2})[_-]?(\d{2})(\d{2})(\d{2})")


def _load_prompt_template(name: str, prompts_dir: Path | None = None) -> Template:
    filename = PROMPT_FILES.get(name)
    if filename is None:
        raise ValueError(f"Unknown storyline builder prompt '{name}'. Expected one of: {', '.join(PROMPT_FILES)}")
    target = (prompts_dir or PROMPTS_DIR) / filename
    if not target.is_file():
        raise FileNotFoundError(f"Prompt file not found for '{name}': {target}")
    content = target.read_text(encoding="utf-8").replace(r"\_", "_").strip()
    if not content:
        raise ValueError(f"Prompt file for '{name}' is empty: {target}")
    return Template(content)


def _is_clip_360(src: SourceMediaItem) -> bool:
    card = src.contact_card or {}
    fmt = str(src.media_format or card.get("format") or "").upper()
    return fmt == "360" or Path(src.file_path).suffix.lower() == ".osv"


def _source_duration(src: SourceMediaItem) -> float:
    card = src.contact_card or {}
    raw = src.duration_sec if src.duration_sec is not None else card.get("duration_sec")
    try:
        return max(0.0, float(raw or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _close_clip_holder(clip_holder: dict[str, Any]) -> None:
    for key in ("clip", "video_clip"):
        obj = clip_holder.get(key)
        if obj is not None:
            try:
                obj.close()
            except Exception:
                pass


def parse_capture_datetime(src: SourceMediaItem) -> datetime | None:
    """Parse capture datetime from contact card, filename pattern, or file mtime."""
    card = src.contact_card or {}
    date_s = str(card.get("capture_date") or "").strip()
    time_s = str(card.get("capture_time") or "").strip()

    if date_s and time_s:
        combined = f"{date_s} {time_s}"
        for fmt in (
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%Y/%m/%d %H:%M:%S",
            "%Y/%m/%d %H:%M",
            "%Y:%m:%d %H:%M:%S",
        ):
            try:
                return datetime.strptime(combined, fmt)
            except ValueError:
                continue
        try:
            return datetime.fromisoformat(f"{date_s}T{time_s}".replace("Z", ""))
        except ValueError:
            pass

    if date_s:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y:%m:%d"):
            try:
                return datetime.strptime(date_s, fmt)
            except ValueError:
                continue

    m = _FILENAME_TS_RE.search(Path(src.file_path).stem)
    if m:
        try:
            return datetime(
                int(m.group(1)),
                int(m.group(2)),
                int(m.group(3)),
                int(m.group(4)),
                int(m.group(5)),
                int(m.group(6)),
            )
        except ValueError:
            pass

    p = Path(src.file_path)
    if p.is_file():
        try:
            return datetime.fromtimestamp(p.stat().st_mtime)
        except OSError:
            return None
    return None


def format_group_header_time(dt: datetime | None) -> str:
    """Format timestamp like 'Dec 6, 15:00'."""
    if dt is None:
        return "Unknown Time"
    return f"{dt.strftime('%b')} {dt.day}, {dt.strftime('%H:%M')}"


def group_sources_by_time(
    sources: list[SourceMediaItem],
    *,
    gap_minutes: float = DEFAULT_TIME_GAP_MINUTES,
) -> list[dict[str, Any]]:
    """Group clips chronologically when the gap between consecutive clips is <= gap_minutes."""
    if not sources:
        return []

    gap = timedelta(minutes=max(0.0, float(gap_minutes)))
    parsed: list[tuple[int, datetime | None, SourceMediaItem]] = [
        (0 if dt is not None else 1, dt, src)
        for src in sources
        for dt in (parse_capture_datetime(src),)
    ]
    parsed.sort(key=lambda item: (item[0], item[1] or datetime.max, item[2].filename.lower()))

    groups: list[dict[str, Any]] = []
    current_items: list[tuple[datetime | None, SourceMediaItem]] = []
    prev_end_dt: datetime | None = None
    prev_has_dt = False

    def _flush() -> None:
        if not current_items:
            return
        group_idx = len(groups) + 1
        first_dt = current_items[0][0]
        groups.append(
            {
                "group_id": f"G{group_idx:02d}",
                "header_time": format_group_header_time(first_dt),
                "start_iso": first_dt.isoformat(timespec="seconds") if first_dt else "",
                "location": "",
                "clips": [
                    {
                        "source": src,
                        "capture_dt": dt,
                        "capture_display": dt.strftime("%H:%M:%S") if dt else "",
                    }
                    for dt, src in current_items
                ],
            }
        )

    for _rank, dt, src in parsed:
        dur = _source_duration(src)
        if not current_items:
            current_items.append((dt, src))
            prev_has_dt = dt is not None
            prev_end_dt = (dt + timedelta(seconds=dur)) if dt is not None else None
            continue

        start_new_group = False
        if dt is None and prev_has_dt:
            start_new_group = True
        elif dt is not None and prev_end_dt is not None:
            if (dt - prev_end_dt) > gap:
                start_new_group = True

        if start_new_group:
            _flush()
            current_items = [(dt, src)]
        else:
            current_items.append((dt, src))

        prev_has_dt = dt is not None
        if dt is not None:
            cand_end = dt + timedelta(seconds=dur)
            prev_end_dt = max(prev_end_dt, cand_end) if (prev_end_dt is not None and not start_new_group) else cand_end
        else:
            prev_end_dt = None

    _flush()
    return groups


def compute_sample_timestamps(
    duration_sec: float,
    interval_sec: float = DEFAULT_SAMPLE_INTERVAL_SEC,
    max_samples: int = DEFAULT_MAX_SAMPLES_PER_CLIP,
) -> list[float]:
    """Return timestamps sampled every interval_sec across the clip."""
    dur = max(0.0, float(duration_sec or 0.0))
    step = max(0.5, float(interval_sec or DEFAULT_SAMPLE_INTERVAL_SEC))
    if dur <= 0.0:
        return [0.0]
    if dur < step:
        return [round(dur * 0.5, 2)]

    samples: list[float] = []
    t = 0.0
    while t < dur - 0.05:
        samples.append(round(t, 2))
        t += step
    if not samples:
        samples = [round(dur * 0.5, 2)]

    if max_samples > 0 and len(samples) > max_samples:
        stride = (len(samples) - 1) / float(max_samples - 1) if max_samples > 1 else 1.0
        samples = [samples[int(round(i * stride))] for i in range(max_samples)]
    return samples


def build_clip_sample_thumbnails(
    src: SourceMediaItem,
    output_dir: str | Path,
    *,
    fetcher: Callable[..., list[tuple[int | None, Image.Image]]] = _fetch_yaw_tiles,
) -> list[str] | list[list[str]]:
    """Save thumbnail paths at the standard sample points, including each 360 yaw."""
    output_path = Path(output_dir)
    output_path.mkdir(parents=True, exist_ok=True)
    duration = _source_duration(src)
    clip_id = src.clip_id or Path(src.file_path).stem
    source_path = Path(src.file_path)
    is_360 = _is_clip_360(src)
    clip_holder: dict[str, Any] = {}
    samples: list[str] | list[list[str]] = []
    try:
        for fraction in STORYLINE_THUMBNAIL_FRACTIONS:
            sample_sec = round(duration * fraction, 2)
            prefix = f"sample_{int(fraction * 100):02d}"
            if is_360:
                tiles = fetcher(source_path, clip_id, sample_sec, True, clip_holder, 160, 90)
                tile_by_yaw = {yaw: image for yaw, image in tiles if yaw is not None}
                paths: list[str] = []
                for yaw in QUAD_YAWS:
                    image = tile_by_yaw.get(yaw)
                    if image is None:
                        raise RuntimeError(f"No {yaw}° thumbnail returned for {clip_id} at {sample_sec:.2f}s")
                    target = output_path / f"{prefix}_{yaw:03d}.jpg"
                    image.resize((160, 90), Image.Resampling.BILINEAR).save(
                        target, format="JPEG", quality=82, optimize=True
                    )
                    paths.append(str(target))
                samples.append(paths)
            else:
                tiles = fetcher(source_path, clip_id, sample_sec, False, clip_holder, 160, 90)
                if not tiles:
                    raise RuntimeError(f"No thumbnail returned for {clip_id} at {sample_sec:.2f}s")
                target = output_path / f"{prefix}.jpg"
                tiles[0][1].resize((160, 90), Image.Resampling.BILINEAR).save(
                    target, format="JPEG", quality=82, optimize=True
                )
                samples.append(str(target))
    finally:
        _close_clip_holder(clip_holder)
    return samples


def _render_quad_image(
    tiles: list[tuple[int | None, Image.Image]],
    label: str,
    sub_w: int,
    sub_h: int,
) -> Image.Image:
    """Render 4 yaw tiles (0, 90, 180, 270) into a 2x2 quad cell with labels."""
    pad = 2
    hdr_h = 20
    total_w = sub_w * 2 + pad * 3
    total_h = hdr_h + sub_h * 2 + pad * 3
    canvas = Image.new("RGB", (total_w, total_h), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    font_hdr = _load_font(12)
    font_badge = _load_font(10)

    draw.rectangle([0, 0, total_w, hdr_h], fill=(24, 28, 38))
    draw.text((6, 3), label[:48], fill=(168, 199, 250), font=font_hdr)

    positions = [
        (pad, hdr_h + pad),
        (pad * 2 + sub_w, hdr_h + pad),
        (pad, hdr_h + pad * 2 + sub_h),
        (pad * 2 + sub_w, hdr_h + pad * 2 + sub_h),
    ]
    for idx, (x0, y0) in enumerate(positions):
        if idx < len(tiles):
            yaw, im = tiles[idx]
            if im.size != (sub_w, sub_h):
                im = im.resize((sub_w, sub_h), Image.Resampling.BILINEAR)
            canvas.paste(im, (x0, y0))
            badge = f"{yaw if yaw is not None else QUAD_YAWS[idx]}°"
            bw = len(badge) * 6 + 8
            draw.rectangle([x0 + 3, y0 + 3, x0 + 3 + bw, y0 + 17], fill=(0, 0, 0))
            draw.text((x0 + 6, y0 + 4), badge, fill=(255, 255, 255), font=font_badge)
    return canvas


def _render_single_cell(img: Image.Image, label: str, cell_w: int, cell_h: int) -> Image.Image:
    pad = 2
    hdr_h = 20
    total_w = cell_w + pad * 2
    total_h = hdr_h + cell_h + pad * 2
    canvas = Image.new("RGB", (total_w, total_h), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    font_hdr = _load_font(12)

    draw.rectangle([0, 0, total_w, hdr_h], fill=(24, 28, 38))
    draw.text((6, 3), label[:48], fill=(168, 199, 250), font=font_hdr)
    if img.size != (cell_w, cell_h):
        img = img.resize((cell_w, cell_h), Image.Resampling.BILINEAR)
    canvas.paste(img, (pad, hdr_h + pad))
    return canvas


def _pack_cells_to_pages(
    cells: list[tuple[str, Image.Image]],
    out_dir: Path,
    prefix: str,
    *,
    title: str,
    cols: int = 3,
    rows_per_page: int = 3,
    quality: int = 76,
) -> list[PageArtifact]:
    out_dir.mkdir(parents=True, exist_ok=True)
    if not cells:
        return []

    per_page = max(1, cols * rows_per_page)
    pages: list[PageArtifact] = []
    font_title = _load_font(15)
    gap = 6
    title_h = 28

    for p_idx in range(0, len(cells), per_page):
        chunk = cells[p_idx : p_idx + per_page]
        page_no = p_idx // per_page + 1
        cell_w = max(im.width for _lbl, im in chunk)
        cell_h = max(im.height for _lbl, im in chunk)
        n_cols = min(cols, len(chunk))
        n_rows = (len(chunk) + n_cols - 1) // n_cols

        page_w = n_cols * cell_w + (n_cols + 1) * gap
        page_h = title_h + n_rows * cell_h + (n_rows + 1) * gap
        canvas = Image.new("RGB", (page_w, page_h), (12, 14, 20))
        draw = ImageDraw.Draw(canvas)
        draw.rectangle([0, 0, page_w, title_h], fill=(20, 24, 34))
        draw.text((8, 6), f"{title} (p{page_no})", fill=(224, 232, 250), font=font_title)

        labels: list[str] = []
        for idx, (lbl, im) in enumerate(chunk):
            r = idx // n_cols
            c = idx % n_cols
            x0 = gap + c * (cell_w + gap)
            y0 = title_h + gap + r * (cell_h + gap)
            canvas.paste(im, (x0, y0))
            labels.append(lbl)

        out_path = out_dir / f"{prefix}_p{page_no:02d}.jpg"
        canvas.save(out_path, format="JPEG", quality=quality, optimize=True)
        pages.append(
            PageArtifact(
                page_index=page_no,
                path=out_path,
                labels=labels,
                size_bytes=out_path.stat().st_size,
            )
        )
    return pages


def _fmt_sec(sec: float) -> str:
    total = max(0, int(round(sec)))
    mins, s = divmod(total, 60)
    return f"{mins:02d}:{s:02d}"


def _fetch_clip_cell(
    src: SourceMediaItem,
    t_sec: float,
    label: str,
    clip_holder: dict[str, Any],
    *,
    is_360: bool,
    sub_w: int = 160,
    sub_h: int = 90,
    flat_w: int = 320,
    flat_h: int = 180,
    fetcher: Callable[..., list[tuple[int | None, Image.Image]]] = _fetch_yaw_tiles,
) -> tuple[Image.Image, Image.Image]:
    """Return (contact_cell_image, representative_thumb_image)."""
    src_path = Path(src.file_path)
    clip_id = src.clip_id or src_path.stem
    if is_360:
        try:
            tiles = fetcher(src_path, clip_id, t_sec, True, clip_holder, sub_w, sub_h)
        except Exception:
            tiles = [(yaw, Image.new("RGB", (sub_w, sub_h), (24, 28, 38))) for yaw in QUAD_YAWS]
        cell = _render_quad_image(tiles, label, sub_w, sub_h)
        thumb = tiles[0][1] if tiles else Image.new("RGB", (sub_w, sub_h), (24, 28, 38))
        return cell, thumb

    try:
        tiles = fetcher(src_path, clip_id, t_sec, False, clip_holder, flat_w, flat_h)
        img = tiles[0][1] if tiles else Image.new("RGB", (flat_w, flat_h), (24, 28, 38))
    except Exception:
        img = Image.new("RGB", (flat_w, flat_h), (24, 28, 38))
    cell = _render_single_cell(img, label, flat_w, flat_h)
    return cell, img


def build_clip_2s_contact_sheet(
    src: SourceMediaItem,
    out_dir: str | Path,
    *,
    thumb_path: str | Path | None = None,
    interval_sec: float = DEFAULT_SAMPLE_INTERVAL_SEC,
    max_samples: int = DEFAULT_MAX_SAMPLES_PER_CLIP,
    sample_thumb_dir: str | Path | None = None,
    prefix: str | None = None,
    cols: int = 3,
    rows_per_page: int = 3,
    fetcher: Callable[..., list[tuple[int | None, Image.Image]]] = _fetch_yaw_tiles,
) -> tuple[list[PageArtifact], Path | None]:
    """Sample frames every 2s (360° as yaw 0/90/180/270 quad) and build JPEG contact sheet(s)."""
    is_360 = _is_clip_360(src)
    dur = _source_duration(src)
    clip_id = src.clip_id or Path(src.file_path).stem
    timestamps = compute_sample_timestamps(dur, interval_sec=interval_sec, max_samples=max_samples)
    mid_t = dur * 0.5 if dur > 0 else 0.0

    cells: list[tuple[str, Image.Image]] = []
    mid_thumb: Image.Image | None = None
    best_mid_dist = float("inf")
    clip_holder: dict[str, Any] = {}
    try:
        for t in timestamps:
            lbl = f"{_fmt_sec(t)} ({t:.1f}s)"
            cell, thumb = _fetch_clip_cell(
                src, t, lbl, clip_holder, is_360=is_360, fetcher=fetcher
            )
            cells.append((lbl, cell))
            dist = abs(t - mid_t)
            if dist < best_mid_dist:
                best_mid_dist = dist
                mid_thumb = thumb.copy()

        sample_paths = (
            build_clip_sample_thumbnails(src, sample_thumb_dir, fetcher=fetcher)
            if sample_thumb_dir is not None
            else None
        )
    finally:
        _close_clip_holder(clip_holder)

    saved_thumb: Path | None = None
    if thumb_path is not None and mid_thumb is not None:
        saved_thumb = Path(thumb_path)
        saved_thumb.parent.mkdir(parents=True, exist_ok=True)
        mid_thumb.resize((160, 90), Image.Resampling.BILINEAR).save(
            saved_thumb, format="JPEG", quality=82, optimize=True
        )

    safe_prefix = prefix or f"clip_{re.sub(r'[^A-Za-z0-9_-]+', '_', clip_id)}"
    title = f"{clip_id} | {'360 quad (0/90/180/270)' if is_360 else 'flat'} | every {interval_sec:g}s"
    pages = _pack_cells_to_pages(
        cells,
        Path(out_dir),
        safe_prefix,
        title=title,
        cols=cols,
        rows_per_page=rows_per_page,
    )
    return pages, saved_thumb


def build_group_location_sheet(
    clips: list[SourceMediaItem],
    out_dir: str | Path,
    *,
    group_id: str,
    header_time: str,
    cols: int = 3,
    rows_per_page: int = 3,
    fetcher: Callable[..., list[tuple[int | None, Image.Image]]] = _fetch_yaw_tiles,
) -> list[PageArtifact]:
    """Sample middle frames from all clips in a group to build a location contact sheet."""
    cells: list[tuple[str, Image.Image]] = []
    for idx, src in enumerate(clips, start=1):
        is_360 = _is_clip_360(src)
        dur = _source_duration(src)
        mid_t = dur * 0.5 if dur > 0 else 0.0
        clip_id = src.clip_id or Path(src.file_path).stem
        lbl = f"#{idx} {clip_id} @ {_fmt_sec(mid_t)}"
        clip_holder: dict[str, Any] = {}
        try:
            cell, _thumb = _fetch_clip_cell(
                src, mid_t, lbl, clip_holder, is_360=is_360, fetcher=fetcher
            )
            cells.append((lbl, cell))
        finally:
            _close_clip_holder(clip_holder)

    title = f"Group {group_id} ({header_time}) — middle frames ({len(clips)} clips)"
    return _pack_cells_to_pages(
        cells,
        Path(out_dir),
        f"group_{group_id}_loc",
        title=title,
        cols=cols,
        rows_per_page=rows_per_page,
    )


def _transcript_hint(src: SourceMediaItem) -> str:
    card = src.contact_card or {}
    events = card.get("events") or []
    parts = [
        str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
        for ev in events
        if isinstance(ev, dict) and str(ev.get("kind") or "").lower() == "speech"
    ]
    joined = " | ".join(p for p in parts if p)
    return joined[:240] if joined else "(none)"


def _resolve_llm_service(
    llm_service: LLMService | None = None,
    *,
    provider: str = "gemini",
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    ollama_base_url: str | None = None,
    env_path: str | Path | None = None,
) -> LLMService:
    if llm_service is not None:
        return llm_service
    return create_llm_service(
        provider=provider,
        model=model,
        api_key=api_key,
        ollama_base_url=ollama_base_url or base_url,
        env_path=env_path,
    )


def build_storyline_groups(
    sources: list[SourceMediaItem],
    work_dir: str | Path,
    *,
    thumb_dir: str | Path | None = None,
    gap_minutes: float = DEFAULT_TIME_GAP_MINUTES,
    sample_interval_sec: float = DEFAULT_SAMPLE_INTERVAL_SEC,
    max_samples_per_clip: int = DEFAULT_MAX_SAMPLES_PER_CLIP,
    llm_service: LLMService | None = None,
    provider: str = "gemini",
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    ollama_base_url: str | None = None,
    env_path: str | Path | None = None,
    fetcher: Callable[..., list[tuple[int | None, Image.Image]]] = _fetch_yaw_tiles,
    on_progress: Callable[[str], None] | None = None,
    on_groups_ready: Callable[[list[dict[str, Any]]], None] | None = None,
    on_clip_done: Callable[[str, str, dict[str, Any]], None] | None = None,
    on_group_location: Callable[[str, str], None] | None = None,
) -> list[dict[str, Any]]:
    """Group clips by 10-min time proximity, describe each clip (2s samples), then infer each group's location (middle frames)."""
    raw_groups = group_sources_by_time(sources, gap_minutes=gap_minutes)
    if not raw_groups:
        return []

    service = _resolve_llm_service(
        llm_service,
        provider=provider,
        api_key=api_key,
        model=model,
        base_url=base_url,
        ollama_base_url=ollama_base_url,
        env_path=env_path,
    )
    clip_tpl = _load_prompt_template("clip_event")
    clip_cont_tpl = _load_prompt_template("clip_event_cont")
    loc_tpl = _load_prompt_template("group_location")
    work_path = Path(work_dir)
    thumb_root = Path(thumb_dir) if thumb_dir else (work_path / "thumbs")
    thumb_root.mkdir(parents=True, exist_ok=True)

    result_groups: list[dict[str, Any]] = []
    for grp in raw_groups:
        group_entry: dict[str, Any] = {
            "group_id": grp["group_id"],
            "header_time": grp["header_time"],
            "start_iso": grp["start_iso"],
            "location": "…",
            "clips": [],
        }
        for c_item in grp["clips"]:
            src: SourceMediaItem = c_item["source"]
            clip_id = src.clip_id or Path(src.file_path).stem
            group_entry["clips"].append(
                {
                    "source_uid": src.source_uid,
                    "clip_id": clip_id,
                    "file_path": src.file_path,
                    "filename": src.filename,
                    "is_360": _is_clip_360(src),
                    "duration_sec": round(_source_duration(src), 2),
                    "capture_display": c_item["capture_display"],
                    "event": "Analyzing…",
                    "landmarks": [],
                    "city_country": "",
                    "thumb_path": "",
                    "sample_thumb_paths": [],
                    "sample_thumb_version": STORYLINE_THUMBNAIL_VERSION,
                }
            )
        result_groups.append(group_entry)

    if on_groups_ready:
        on_groups_ready(result_groups)

    total_clips = sum(len(g["clips"]) for g in raw_groups)
    done_clips = 0

    # Pass A: per-clip 2s contact sheet -> VLLM event description
    for g_idx, grp in enumerate(raw_groups):
        out_grp = result_groups[g_idx]
        first_clip_entry: dict[str, Any] | None = None
        prev_clip_entry: dict[str, Any] | None = None
        for c_idx, c_item in enumerate(grp["clips"]):
            src: SourceMediaItem = c_item["source"]
            clip_entry = out_grp["clips"][c_idx]
            clip_id = clip_entry["clip_id"]
            done_clips += 1
            if on_progress:
                on_progress(f"Storyline: analyzing clip {done_clips}/{total_clips} ({clip_id})…")

            safe_uid = re.sub(r"[^A-Za-z0-9_-]+", "_", src.source_uid or clip_id)
            thumb_file = thumb_root / f"{safe_uid}.jpg"
            sample_thumb_dir = thumb_root / "samples" / safe_uid
            pages, saved_thumb = build_clip_2s_contact_sheet(
                src,
                work_path / grp["group_id"] / f"{c_idx:02d}_{safe_uid}",
                thumb_path=thumb_file,
                sample_thumb_dir=sample_thumb_dir,
                interval_sec=sample_interval_sec,
                max_samples=max_samples_per_clip,
                fetcher=fetcher,
            )
            if saved_thumb:
                clip_entry["thumb_path"] = str(saved_thumb)
            clip_entry["sample_thumb_paths"] = (
                [
                    [
                        str(sample_thumb_dir / f"sample_{int(fraction * 100):02d}_{yaw:03d}.jpg")
                        for yaw in QUAD_YAWS
                    ]
                    for fraction in STORYLINE_THUMBNAIL_FRACTIONS
                ]
                if clip_entry["is_360"]
                else [
                    str(sample_thumb_dir / f"sample_{int(fraction * 100):02d}.jpg")
                    for fraction in STORYLINE_THUMBNAIL_FRACTIONS
                ]
            )

            common_vars = {
                "sample_interval_sec": f"{sample_interval_sec:g}",
                "clip_id": clip_id,
                "media_format": "360" if clip_entry["is_360"] else (src.media_format or "flat"),
                "duration_sec": f"{clip_entry['duration_sec']:.1f}",
                "transcript_hint": _transcript_hint(src),
            }
            if c_idx == 0 or first_clip_entry is None or prev_clip_entry is None:
                prompt = clip_tpl.substitute(**common_vars)
            else:
                first_lm = ", ".join(first_clip_entry.get("landmarks") or []) or "(none)"
                prev_lm = ", ".join(prev_clip_entry.get("landmarks") or []) or "(none)"
                prompt = clip_cont_tpl.substitute(
                    **common_vars,
                    clip_index=str(c_idx + 1),
                    header_time=out_grp["header_time"],
                    first_clip_event=first_clip_entry.get("event") or "(none)",
                    first_clip_landmarks=first_lm,
                    first_clip_city_country=first_clip_entry.get("city_country") or "(unknown)",
                    prev_clip_event=prev_clip_entry.get("event") or "(none)",
                    prev_clip_landmarks=prev_lm,
                    prev_clip_city_country=prev_clip_entry.get("city_country") or "(unknown)",
                )
            landmarks: list[str] = []
            city_country = ""
            try:
                raw = service.generate_json(prompt, [p.path for p in pages], CLIP_EVENT_SCHEMA)
                event_text = str(raw.get("event") or "").strip() or "No description returned."
                raw_lm = raw.get("landmarks")
                if isinstance(raw_lm, list):
                    landmarks = [str(x).strip() for x in raw_lm if str(x).strip()]
                city_country = str(raw.get("city_country") or "").strip()
            except Exception as exc:
                event_text = f"(Error: {exc})"
            clip_entry["event"] = event_text
            clip_entry["landmarks"] = landmarks
            clip_entry["city_country"] = city_country
            if first_clip_entry is None:
                first_clip_entry = clip_entry
            prev_clip_entry = clip_entry

            if on_clip_done:
                on_clip_done(out_grp["group_id"], clip_entry["source_uid"], dict(clip_entry))

    # Pass B: per-group middle-frame contact sheet -> VLLM location
    total_groups = len(raw_groups)
    for g_idx, grp in enumerate(raw_groups, start=1):
        out_grp = result_groups[g_idx - 1]
        group_id = out_grp["group_id"]
        if on_progress:
            on_progress(f"Storyline: identifying location for group {g_idx}/{total_groups} ({out_grp['header_time']})…")

        clips_src = [c_item["source"] for c_item in grp["clips"]]
        loc_pages = build_group_location_sheet(
            clips_src,
            work_path / group_id,
            group_id=group_id,
            header_time=out_grp["header_time"],
            fetcher=fetcher,
        )
        summary_lines: list[str] = []
        for ce in out_grp["clips"]:
            extra: list[str] = []
            if ce.get("landmarks"):
                extra.append(f"landmarks: {', '.join(ce['landmarks'])}")
            if ce.get("city_country"):
                extra.append(f"city/country: {ce['city_country']}")
            suffix = f" ({'; '.join(extra)})" if extra else ""
            summary_lines.append(f"- {ce['clip_id']}: {ce['event']}{suffix}")
        summaries = "\n".join(summary_lines)
        prompt = loc_tpl.substitute(
            header_time=out_grp["header_time"],
            clip_count=str(len(out_grp["clips"])),
            clip_summaries=summaries or "(none)",
        )
        try:
            raw = service.generate_json(prompt, [p.path for p in loc_pages], GROUP_LOCATION_SCHEMA)
            location_text = str(raw.get("location") or "").strip() or "Unknown location"
        except Exception as exc:
            location_text = f"Unknown ({exc})"
        out_grp["location"] = location_text

        if on_group_location:
            on_group_location(group_id, location_text)

    if on_progress:
        on_progress(f"Storyline complete: {total_groups} group(s), {total_clips} clip(s).")
    return result_groups


def _compact_section_payload(section: dict[str, Any], section_index: int) -> dict[str, Any]:
    try:
        s = float(section.get("start_sec") or 0.0)
    except (TypeError, ValueError):
        s = 0.0
    try:
        e = float(section.get("end_sec") or s)
    except (TypeError, ValueError):
        e = s
    try:
        dur = float(section.get("duration_sec") if section.get("duration_sec") is not None else max(0.0, e - s))
    except (TypeError, ValueError):
        dur = max(0.0, e - s)
    transcript = str(section.get("transcript_clean") or section.get("transcript_raw") or "").strip()
    return {
        "section_index": section_index,
        "kind": str(section.get("kind") or "unknown").strip(),
        "start_sec": round(s, 3),
        "end_sec": round(e, 3),
        "duration_sec": round(dur, 3),
        "transcript": transcript,
    }


def _split_transcript_chunks(text: str, max_chars: int = MAX_JUDGE_TRANSCRIPT_CHARS) -> list[str]:
    cleaned = (text or "").strip()
    if not cleaned or len(cleaned) <= max_chars:
        return [cleaned]
    chunks: list[str] = []
    remaining = cleaned
    while len(remaining) > max_chars:
        cut = remaining.rfind(" ", 0, max_chars + 1)
        if cut <= max_chars // 2:
            cut = max_chars
        part = remaining[:cut].strip()
        if part:
            chunks.append(part)
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return chunks or [cleaned]


def build_group_edls_from_storyline(
    groups: list[dict[str, Any]],
    sources: list[SourceMediaItem],
    *,
    llm_service: LLMService | None = None,
    provider: str = "gemini",
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    ollama_base_url: str | None = None,
    env_path: str | Path | None = None,
    on_progress: Callable[[str], None] | None = None,
    on_group_storyline: Callable[[str, str], None] | None = None,
    on_section_analyzing: Callable[[str, EDLSegment], None] | None = None,
    on_section_judged: Callable[[str, EDLSegment, dict[str, Any]], None] | None = None,
) -> tuple[list[dict[str, Any]], list[EDLDocument]]:
    """For each storyline group: draft overall storyline, judge each contact-sheet section, and build group EDLs."""
    if not groups:
        return [], []

    service = _resolve_llm_service(
        llm_service,
        provider=provider,
        api_key=api_key,
        model=model,
        base_url=base_url,
        ollama_base_url=ollama_base_url,
        env_path=env_path,
    )
    draft_tpl = _load_prompt_template("group_draft")
    judge_tpl = _load_prompt_template("judge_section")

    src_by_uid = {s.source_uid: s for s in sources if s.source_uid}
    src_by_path = {str(s.file_path).lower(): s for s in sources if s.file_path}

    updated_groups: list[dict[str, Any]] = []
    edl_docs: list[EDLDocument] = []
    total_groups = len(groups)

    for g_idx, grp in enumerate(groups, start=1):
        out_grp = dict(grp)
        out_clips = [dict(c) for c in (grp.get("clips") or [])]
        out_grp["clips"] = out_clips
        group_id = str(out_grp.get("group_id") or f"G{g_idx:02d}")
        header_time = str(out_grp.get("header_time") or "Unknown Time")
        location = str(out_grp.get("location") or "").strip() or "Unknown location"

        # Step 1: Draft overall storyline for this group
        if on_progress:
            on_progress(f"EDL Judge: drafting storyline for group {g_idx}/{total_groups} ({header_time})…")

        summary_lines: list[str] = []
        for ce in out_clips:
            extra: list[str] = []
            if ce.get("landmarks"):
                extra.append(f"landmarks: {', '.join(str(x) for x in ce['landmarks'] if str(x).strip())}")
            if ce.get("city_country"):
                extra.append(f"city/country: {ce['city_country']}")
            suffix = f" ({'; '.join(extra)})" if extra else ""
            summary_lines.append(
                f"- {ce.get('clip_id') or ce.get('filename') or 'clip'} ({float(ce.get('duration_sec') or 0.0):.1f}s): {ce.get('event') or ''}{suffix}"
            )
        draft_prompt = draft_tpl.substitute(
            header_time=header_time,
            location=location,
            clip_count=str(len(out_clips)),
            clip_summaries="\n".join(summary_lines) or "(none)",
        )
        try:
            draft_raw = service.generate_json(draft_prompt, [], GROUP_DRAFT_SCHEMA)
            group_storyline = str(draft_raw.get("storyline") or "").strip()
        except Exception as exc:
            group_storyline = f"(Draft error: {exc})"
        if not group_storyline:
            group_storyline = " ".join(str(ce.get("event") or "").strip() for ce in out_clips if ce.get("event")).strip()
        out_grp["storyline"] = group_storyline

        if on_group_storyline:
            on_group_storyline(group_id, group_storyline)

        # Step 2: For each clip, send each contact sheet section JSON to vLLM to judge inclusion
        included_segments: list[EDLSegment] = []
        judged_sections: list[dict[str, Any]] = []
        total_clips = len(out_clips)

        for c_idx, ce in enumerate(out_clips, start=1):
            uid = str(ce.get("source_uid") or "")
            fp = str(ce.get("file_path") or "")
            src = src_by_uid.get(uid) or src_by_path.get(fp.lower())
            if src is None:
                continue
            clip_id = str(ce.get("clip_id") or src.clip_id or Path(src.file_path).stem)
            is_360 = _is_clip_360(src)
            card = src.contact_card or {}
            raw_events = [ev for ev in (card.get("events") or []) if isinstance(ev, dict)]
            if not raw_events:
                dur = _source_duration(src)
                if dur <= 0.0:
                    continue
                raw_events = [
                    {
                        "kind": "clip",
                        "start_sec": 0.0,
                        "end_sec": dur,
                        "duration_sec": dur,
                        "transcript_clean": "",
                    }
                ]

            clip_lm = ", ".join(str(x) for x in (ce.get("landmarks") or []) if str(x).strip()) or "(none)"
            for s_idx, ev in enumerate(raw_events, start=1):
                if on_progress:
                    on_progress(
                        f"EDL Judge: group {g_idx}/{total_groups}, clip {c_idx}/{total_clips} ({clip_id}), section {s_idx}/{len(raw_events)}…"
                    )
                sec_payload = _compact_section_payload(ev, s_idx)
                if sec_payload["end_sec"] <= sec_payload["start_sec"]:
                    continue

                seg_num = len(included_segments) + 1
                seg_id = f"{group_id}_S{seg_num:02d}"
                initial_beat = (
                    sec_payload["transcript"][:40] if sec_payload["transcript"] else f"{clip_id} #{s_idx}"
                )
                if on_section_analyzing:
                    pending_seg = EDLSegment(
                        id=seg_id,
                        clip_id=clip_id,
                        source_path=src.file_path,
                        beat=initial_beat,
                        in_sec=sec_payload["start_sec"],
                        out_sec=sec_payload["end_sec"],
                        fps=float(card.get("fps") or 50.0),
                        yaw=0.0,
                        pitch=0.0,
                        roll=0.0,
                        fov=115.0,
                        stab="smooth-horizon",
                        keep_audio="original",
                        transcript_cue=sec_payload["transcript"],
                        note="",
                        is_360=is_360,
                        keyframes=[],
                        raw={
                            "group_id": group_id,
                            "section_index": s_idx,
                            "included": True,
                            "judge_reason": "",
                            "stab": "smooth-horizon",
                            "analyzing": True,
                        },
                    )
                    on_section_analyzing(group_id, pending_seg)

                transcript_chunks = _split_transcript_chunks(sec_payload["transcript"])
                include = False
                reason = ""
                beat = ""
                first_inc_reason = ""
                first_inc_beat = ""
                last_reason = ""
                last_beat = ""
                chunk_errors: list[str] = []
                for t_idx, t_chunk in enumerate(transcript_chunks, start=1):
                    chunk_payload = dict(sec_payload)
                    chunk_payload["transcript"] = t_chunk
                    if len(transcript_chunks) > 1:
                        chunk_payload["chunk_index"] = t_idx
                        chunk_payload["total_chunks"] = len(transcript_chunks)
                        if on_progress:
                            on_progress(
                                f"EDL Judge: group {g_idx}/{total_groups}, clip {c_idx}/{total_clips} ({clip_id}), "
                                f"section {s_idx}/{len(raw_events)} (chunk {t_idx}/{len(transcript_chunks)})…"
                            )
                    judge_prompt = judge_tpl.substitute(
                        header_time=header_time,
                        location=location,
                        group_storyline=group_storyline or "(none)",
                        clip_id=clip_id,
                        clip_event=str(ce.get("event") or "(none)"),
                        clip_landmarks=clip_lm,
                        section_json=json.dumps(chunk_payload, ensure_ascii=False, indent=2),
                    )
                    try:
                        j_raw = service.generate_json(judge_prompt, [], JUDGE_SECTION_SCHEMA)
                        c_inc = bool(j_raw.get("include"))
                        c_reason = str(j_raw.get("reason") or "").strip()
                        c_beat = str(j_raw.get("beat") or "").strip()
                        if c_inc:
                            include = True
                            if not first_inc_reason:
                                first_inc_reason = c_reason
                            if not first_inc_beat:
                                first_inc_beat = c_beat
                        last_reason = c_reason or last_reason
                        last_beat = c_beat or last_beat
                    except Exception as exc:
                        chunk_errors.append(str(exc))
                if include:
                    reason = first_inc_reason or last_reason
                    beat = first_inc_beat or last_beat
                elif chunk_errors:
                    reason = f"(Judge error: {'; '.join(chunk_errors)})"
                    beat = last_beat
                else:
                    reason = last_reason
                    beat = last_beat

                judged_entry = {
                    "clip_id": clip_id,
                    "source_uid": src.source_uid,
                    "section_index": s_idx,
                    "start_sec": sec_payload["start_sec"],
                    "end_sec": sec_payload["end_sec"],
                    "include": include,
                    "reason": reason,
                    "beat": beat,
                }
                judged_sections.append(judged_entry)
                seg_beat = beat or initial_beat
                seg = EDLSegment(
                    id=seg_id,
                    clip_id=clip_id,
                    source_path=src.file_path,
                    beat=seg_beat,
                    in_sec=sec_payload["start_sec"],
                    out_sec=sec_payload["end_sec"],
                    fps=float(card.get("fps") or 50.0),
                    yaw=0.0,
                    pitch=0.0,
                    roll=0.0,
                    fov=115.0,
                    stab="smooth-horizon",
                    keep_audio="original" if include else "mute",
                    transcript_cue=sec_payload["transcript"],
                    note=reason,
                    is_360=is_360,
                    keyframes=[],
                    raw={
                        "group_id": group_id,
                        "section_index": s_idx,
                        "included": include,
                        "judge_reason": reason,
                        "stab": "smooth-horizon",
                    },
                )
                included_segments.append(seg)
                if on_section_judged:
                    on_section_judged(group_id, seg, judged_entry)

        out_grp["judged_sections"] = judged_sections
        updated_groups.append(out_grp)

        # Step 3: Build final EDLDocument for this group (includes both kept and LLM-removed sections)
        if included_segments:
            included_count = sum(1 for seg in included_segments if seg.raw.get("included", True))
            edl_name = f"{header_time} - {location}" if location and location != "…" else header_time
            compact_clips = [
                {
                    "clip_id": str(ce.get("clip_id") or ce.get("filename") or Path(str(ce.get("file_path") or "")).stem),
                    "file_path": str(ce.get("file_path") or ""),
                    "filename": str(ce.get("filename") or Path(str(ce.get("file_path") or "")).name),
                    "duration_sec": float(ce.get("duration_sec") or 0.0),
                }
                for ce in out_clips
                if isinstance(ce, dict)
            ]
            first_src = next((c["file_path"] for c in compact_clips if c["file_path"]), "")
            edl_docs.append(
                EDLDocument(
                    edl_id=f"edl_grp_{group_id}_{uuid.uuid4().hex[:6]}",
                    name=edl_name,
                    path=None,
                    schema_kind="storyline_group_edl",
                    default_fps=50.0,
                    segments=included_segments,
                    raw={
                        "group_id": group_id,
                        "header_time": header_time,
                        "start_iso": str(out_grp.get("start_iso") or ""),
                        "location": location,
                        "storyline": group_storyline,
                        "clips": compact_clips,
                        "source_path": first_src,
                        "included_count": included_count,
                        "total_judged": len(judged_sections),
                    },
                )
            )

    if on_progress:
        on_progress(f"EDL Judge complete: built {len(edl_docs)} group EDL(s) from {total_groups} group(s).")
    return updated_groups, edl_docs


def _parse_group_date(group: dict[str, Any]) -> datetime | None:
    start_iso = str(group.get("start_iso") or "").strip()
    if start_iso:
        try:
            return datetime.fromisoformat(start_iso.replace("Z", "")).replace(tzinfo=None)
        except ValueError:
            pass
    header_time = str(group.get("header_time") or "").strip()
    if header_time and header_time.lower() != "unknown time":
        for fmt in ("%b %d, %H:%M", "%b %d, %H:%M:%S"):
            try:
                return datetime.strptime(header_time, fmt)
            except ValueError:
                continue
    return None


def _derive_story_date_range(member_groups: list[dict[str, Any]]) -> str:
    dates = [dt for g in member_groups if (dt := _parse_group_date(g)) is not None]
    if not dates:
        return ""
    first = min(dates)
    last = max(dates)
    if (first.month, first.day) == (last.month, last.day):
        return f"{first.strftime('%b')} {first.day}"
    if first.month == last.month:
        return f"{first.strftime('%b')} {first.day}-{last.day}"
    return f"{first.strftime('%b')} {first.day}-{last.strftime('%b')} {last.day}"


def _format_group_summary_for_overall(group: dict[str, Any]) -> str:
    group_id = str(group.get("group_id") or "").strip()
    header_time = str(group.get("header_time") or "Unknown Time").strip()
    model_location = str(group.get("location") or "").strip() or "Unknown location"
    user_location = str(group.get("user_location") or "").strip()
    storyline = str(group.get("storyline") or "").strip()
    if user_location:
        loc_line = f"{user_location} [USER-SPECIFIED LOCATION — authoritative guideline]"
    else:
        loc_line = model_location
    lines = [f"[{group_id}] {header_time} · {loc_line}"]
    if user_location and model_location and model_location.lower() != user_location.lower():
        lines.append(f"  Model-detected location: {model_location}")
    if storyline:
        lines.append(f"  Storyline: {storyline}")
    else:
        clips = group.get("clips") or []
        clip_notes: list[str] = []
        for ce in clips:
            if not isinstance(ce, dict):
                continue
            ev = str(ce.get("event") or "").strip()
            if not ev or ev == "Analyzing…":
                continue
            extra: list[str] = []
            lms = [str(x).strip() for x in (ce.get("landmarks") or []) if str(x).strip()]
            if lms:
                extra.append(f"landmarks: {', '.join(lms)}")
            cc = str(ce.get("city_country") or "").strip()
            if cc:
                extra.append(cc)
            suffix = f" ({'; '.join(extra)})" if extra else ""
            clip_notes.append(f"  - {ev}{suffix}")
        if clip_notes:
            lines.extend(clip_notes)
        else:
            lines.append("  (no description)")
    return "\n".join(lines)


def build_overall_story_groups(
    groups: list[dict[str, Any]],
    *,
    llm_service: LLMService | None = None,
    provider: str = "gemini",
    api_key: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    ollama_base_url: str | None = None,
    env_path: str | Path | None = None,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Send all group storylines/summaries to the LLM to produce an overall narrative and grouped story chapters."""
    valid_groups = [g for g in groups if isinstance(g, dict) and str(g.get("group_id") or "").strip()]
    if not valid_groups:
        return "", []

    service = _resolve_llm_service(
        llm_service,
        provider=provider,
        api_key=api_key,
        model=model,
        base_url=base_url,
        ollama_base_url=ollama_base_url,
        env_path=env_path,
    )
    tpl = _load_prompt_template("overall_narrative")
    if on_progress:
        on_progress(f"Storyline: grouping {len(valid_groups)} clip group(s) into overall story chapters…")

    summaries = "\n\n".join(_format_group_summary_for_overall(g) for g in valid_groups)
    prompt = tpl.substitute(
        group_count=str(len(valid_groups)),
        group_summaries=summaries,
    )
    raw = service.generate_json(prompt, [], OVERALL_NARRATIVE_SCHEMA, timeout_sec=180)
    overall_narrative = str(raw.get("overall_narrative") or "").strip()
    raw_stories = raw.get("story_groups")
    if not isinstance(raw_stories, list):
        raw_stories = []

    group_by_id = {str(g.get("group_id") or "").strip(): g for g in valid_groups}
    ordered_ids = [str(g.get("group_id") or "").strip() for g in valid_groups]
    order_index = {gid: i for i, gid in enumerate(ordered_ids)}

    used_ids: set[str] = set()
    story_groups: list[dict[str, Any]] = []
    for entry in raw_stories:
        if not isinstance(entry, dict):
            continue
        raw_gids = entry.get("group_ids")
        if not isinstance(raw_gids, list):
            continue
        member_ids: list[str] = []
        for gid_raw in raw_gids:
            gid = str(gid_raw or "").strip()
            if gid in group_by_id and gid not in used_ids:
                used_ids.add(gid)
                member_ids.append(gid)
        if not member_ids:
            continue
        member_ids.sort(key=lambda gid: order_index.get(gid, 999999))
        members = [group_by_id[gid] for gid in member_ids]
        date_range = str(entry.get("date_range") or "").strip() or _derive_story_date_range(members)
        title = str(entry.get("title") or "").strip() or (members[0].get("location") or "Story Chapter")
        narrative = str(entry.get("narrative") or "").strip()
        story_groups.append(
            {
                "story_id": f"S{len(story_groups) + 1:02d}",
                "date_range": date_range,
                "title": title,
                "narrative": narrative,
                "group_ids": member_ids,
            }
        )

    raw_excluded = raw.get("excluded_groups")
    if isinstance(raw_excluded, list):
        for ex in raw_excluded:
            if not isinstance(ex, dict):
                continue
            gid = str(ex.get("group_id") or "").strip()
            if gid not in group_by_id or gid in used_ids:
                continue
            used_ids.add(gid)
            grp = group_by_id[gid]
            reason = str(ex.get("reason") or "").strip() or "Excluded from storyline."
            location = str(grp.get("location") or "").strip() or str(grp.get("header_time") or gid)
            story_groups.append(
                {
                    "story_id": f"S{len(story_groups) + 1:02d}",
                    "date_range": _derive_story_date_range([grp]),
                    "title": location,
                    "narrative": "",
                    "group_ids": [gid],
                    "excluded": True,
                    "exclude_reason": reason,
                }
            )

    leftover_ids = [gid for gid in ordered_ids if gid not in used_ids]
    if leftover_ids:
        members = [group_by_id[gid] for gid in leftover_ids]
        story_groups.append(
            {
                "story_id": f"S{len(story_groups) + 1:02d}",
                "date_range": _derive_story_date_range(members),
                "title": "Other Moments",
                "narrative": "",
                "group_ids": leftover_ids,
            }
        )

    story_groups.sort(key=lambda sg: min((order_index.get(gid, 999999) for gid in sg["group_ids"]), default=999999))
    for idx, sg in enumerate(story_groups, start=1):
        sg["story_id"] = f"S{idx:02d}"

    excluded_count = sum(1 for sg in story_groups if sg.get("excluded"))
    chapter_count = len(story_groups) - excluded_count
    if on_progress:
        suffix = f" ({excluded_count} excluded)" if excluded_count else ""
        on_progress(f"Storyline: created {chapter_count} story chapter(s) from {len(valid_groups)} clip group(s){suffix}.")
    return overall_narrative, story_groups
