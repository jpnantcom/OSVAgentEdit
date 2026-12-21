from __future__ import annotations

import base64
from copy import deepcopy
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
from string import Template
from typing import Any, Callable
import urllib.error
import urllib.request

from PIL import Image, ImageDraw, ImageFont

from contact_sheet_view import YAW_ANGLES, _find_existing_thumb
from edl_model import EDLDocument, EDLSegment, ReframeKeyframe
from llm_service import (
    DEFAULT_ENV_PATH,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_OLLAMA_BASE_URL,
    GeminiLLMService,
    LLMService,
    create_llm_service,
    default_model_for_provider,
    load_gemini_key,
)
from osv_renderer import discover_osvpy_dll
from osvpy import OsvClip, OsvVideoClip


PROMPTS_DIR = Path(__file__).resolve().with_name("prompts")
PROMPT_FILES: dict[str, str] = {
    "Pass 1": "pass1_segments.md",
    "Pass 2": "pass2_reframe.md",
    "Pass 3": "pass3_refine.md",
}


def _load_prompt_template(pass_name: str, prompts_dir: Path | None = None) -> Template:
    filename = PROMPT_FILES.get(pass_name)
    if filename is None:
        raise ValueError(f"Unknown prompt name '{pass_name}'. Expected one of: {', '.join(PROMPT_FILES)}")
    target = (prompts_dir or PROMPTS_DIR) / filename
    if not target.is_file():
        raise FileNotFoundError(f"Prompt file not found for '{pass_name}': {target}")
    content = target.read_text(encoding="utf-8").strip()
    if not content:
        raise ValueError(f"Prompt file for '{pass_name}' is empty: {target}")
    return Template(content)


@dataclass
class PageArtifact:
    page_index: int
    path: Path
    labels: list[str]
    size_bytes: int


@dataclass(frozen=True)
class PreviewSample:
    source_path: str
    segment_id: str
    source_sec: float
    frame_index: int
    yaw: float
    pitch: float
    roll: float
    fov: float
    stab: str
    image: Image.Image
    pass_number: int = 3


def load_gemini_key(env_path: str | Path | None = None) -> str:
    """Read GEMINI_KEY from env or D:\\Personal\\.env without logging or echoing it."""
    for var in ("GEMINI_KEY", "GEMINI_API_KEY"):
        val = os.environ.get(var, "").strip()
        if val:
            return val
    target = Path(env_path) if env_path else DEFAULT_ENV_PATH
    if target.is_file():
        for raw_line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() in ("GEMINI_KEY", "GEMINI_API_KEY"):
                val = v.strip().strip('"').strip("'")
                if val:
                    return val
    raise RuntimeError(f"GEMINI_KEY not found in environment or {target}")


def _wrap_yaw(deg: float) -> float:
    return ((float(deg) + 180.0) % 360.0) - 180.0


def _angular_delta(a: float, b: float) -> float:
    return ((b - a) + 180.0) % 360.0 - 180.0


def _load_font(size: int) -> ImageFont.ImageFont:
    for name in ("segoeui.ttf", "tahoma.ttf", "arial.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except Exception:
            pass
    return ImageFont.load_default()


def _fetch_yaw_tiles(
    source_path: Path,
    clip_id: str,
    t_sec: float,
    is_360: bool,
    clip_holder: dict[str, Any],
    tile_w: int,
    tile_h: int,
) -> list[tuple[int | None, Image.Image]]:
    yaws: list[int | None] = list(YAW_ANGLES) if is_360 else [None]
    out: list[tuple[int | None, Image.Image]] = []
    for yaw in yaws:
        img: Image.Image | None = None
        existing = _find_existing_thumb(source_path, clip_id, t_sec, yaw)
        if existing is not None:
            try:
                img = Image.open(existing).convert("RGB")
            except Exception:
                img = None
        if img is None and source_path.is_file():
            if is_360:
                clip = clip_holder.get("clip")
                if clip is None:
                    dll = discover_osvpy_dll()
                    if not dll:
                        raise RuntimeError("osvpy.dll not found and thumbnail not cached on disk")
                    lrf = source_path.with_suffix(".LRF")
                    media_in = str(lrf if lrf.is_file() else source_path)
                    clip = OsvClip(media_in, color="709", stab="horizon", device="auto", dll_path=Path(dll))
                    clip_holder["clip"] = clip
                    clip_holder["fps"] = float(getattr(clip.info, "fps", 50.0) or 50.0)
                fps = float(clip_holder.get("fps", 50.0))
                fidx = max(0, int(round(t_sec * fps)))
                img = clip.render_image(fidx, tile_w, tile_h, yaw=float(yaw or 0), pitch=0.0, roll=0.0, fov=115.0).convert("RGB")
            else:
                vclip = clip_holder.get("video_clip")
                if vclip is None:
                    dll = discover_osvpy_dll()
                    if not dll:
                        raise RuntimeError("osvpy.dll not found and thumbnail not cached on disk")
                    lrf = source_path.with_suffix(".LRF")
                    media_in = str(lrf if lrf.is_file() else source_path)
                    vclip = OsvVideoClip(media_in, dll_path=Path(dll))
                    clip_holder["video_clip"] = vclip
                    clip_holder["video_fps"] = float(getattr(vclip.info, "fps", 30.0) or 30.0)
                    clip_holder["video_count"] = int(getattr(vclip.info, "frame_count", 0) or 0)
                vfps = float(clip_holder.get("video_fps", 30.0))
                vcount = int(clip_holder.get("video_count", 0))
                fidx = max(0, int(round(t_sec * vfps)))
                if vcount > 0:
                    fidx = min(fidx, vcount - 1)
                img = vclip.read_image(fidx, width=tile_w, height=tile_h).convert("RGB")
        if img is None:
            img = Image.new("RGB", (tile_w, tile_h), (20, 24, 34))
        elif img.size != (tile_w, tile_h):
            img = img.resize((tile_w, tile_h), Image.Resampling.BILINEAR)
        out.append((yaw, img))
    return out


def _draw_strip(
    tiles: list[tuple[int | None, Image.Image]],
    header_text: str,
    tile_w: int,
    tile_h: int,
) -> Image.Image:
    n = max(1, len(tiles))
    pad = 4
    hdr_h = 26
    total_w = n * tile_w + (n + 1) * pad
    total_h = hdr_h + tile_h + pad * 2
    canvas = Image.new("RGB", (total_w, total_h), (18, 20, 26))
    draw = ImageDraw.Draw(canvas)
    font_hdr = _load_font(14)
    font_badge = _load_font(12)

    draw.rectangle([0, 0, total_w, hdr_h], fill=(22, 26, 35))
    draw.text((8, 5), header_text[:130], fill=(138, 180, 248), font=font_hdr)

    for idx, (yaw, im) in enumerate(tiles):
        x0 = pad + idx * (tile_w + pad)
        y0 = hdr_h + pad
        canvas.paste(im, (x0, y0))
        if yaw is not None:
            # Draw subtle ±30° vertical guide ticks and center tick for finer angle estimation
            for frac, tick_color in ((0.25, (180, 180, 180)), (0.5, (255, 220, 90)), (0.75, (180, 180, 180))):
                tx = int(round(x0 + tile_w * frac))
                draw.line([(tx, y0 + tile_h - 8), (tx, y0 + tile_h)], fill=tick_color, width=1)
            badge = f"yaw {yaw}°"
            bw = len(badge) * 7 + 10
            draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 22], fill=(0, 0, 0))
            draw.text((x0 + 9, y0 + 6), badge, fill=(255, 255, 255), font=font_badge)
    return canvas


def _save_pages(
    strips: list[tuple[str, Image.Image]],
    out_dir: Path,
    prefix: str,
    rows_per_page: int,
    quality: int = 78,
) -> list[PageArtifact]:
    out_dir.mkdir(parents=True, exist_ok=True)
    pages: list[PageArtifact] = []
    for p_idx in range(0, len(strips), rows_per_page):
        chunk = strips[p_idx : p_idx + rows_per_page]
        page_no = p_idx // rows_per_page + 1
        max_w = max(im.width for _lbl, im in chunk)
        gap = 6
        total_h = sum(im.height for _lbl, im in chunk) + gap * (len(chunk) + 1)
        page_img = Image.new("RGB", (max_w, total_h), (12, 14, 20))
        y = gap
        labels: list[str] = []
        for lbl, im in chunk:
            page_img.paste(im, (0, y))
            y += im.height + gap
            labels.append(lbl)
        out_path = out_dir / f"{prefix}_p{page_no:02d}.jpg"
        page_img.save(out_path, format="JPEG", quality=quality, optimize=True)
        pages.append(
            PageArtifact(
                page_index=page_no,
                path=out_path,
                labels=labels,
                size_bytes=out_path.stat().st_size,
            )
        )
    return pages


def build_pass1_pages(
    source_path: str | Path,
    contact_card: dict[str, Any],
    out_dir: str | Path,
    *,
    rows_per_page: int = 5,
    tile_w: int = 320,
    tile_h: int = 180,
) -> list[PageArtifact]:
    """Render 1 labeled midpoint pano strip per event, packed into compact JPEG pages for Pass 1."""
    src = Path(source_path)
    clip_id = str(contact_card.get("clip_id") or src.stem)
    is_360 = str(contact_card.get("format") or "").upper() == "360" or src.suffix.lower() == ".osv"
    events = contact_card.get("events") or []
    clip_holder: dict[str, Any] = {}
    strips: list[tuple[str, Image.Image]] = []
    try:
        for ev in events:
            ev_no = int(ev.get("event_number") or 0)
            txt = str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
            kind = str(ev.get("kind") or ("speech" if txt else "silence")).upper()
            s = float(ev.get("start_sec") or 0.0)
            e = float(ev.get("end_sec") or s)
            mid = (s + e) / 2.0
            snippet = f" | {txt[:48]}" if txt else ""
            header = f"E{ev_no:02d} {kind} {s:.2f}-{e:.2f}s (mid {mid:.2f}s){snippet}"
            tiles = _fetch_yaw_tiles(src, clip_id, mid, is_360, clip_holder, tile_w, tile_h)
            strips.append((header, _draw_strip(tiles, header, tile_w, tile_h)))
    finally:
        clip = clip_holder.get("clip")
        if clip is not None:
            clip.close()
        vclip = clip_holder.get("video_clip")
        if vclip is not None:
            vclip.close()
    return _save_pages(strips, Path(out_dir), f"{clip_id}_pass1", rows_per_page=rows_per_page)


def build_segment_page(
    source_path: str | Path,
    clip_id: str,
    is_360: bool,
    seg_id: str,
    in_sec: float,
    out_sec: float,
    beat: str,
    out_dir: str | Path,
    *,
    num_samples: int = 3,
    tile_w: int = 320,
    tile_h: int = 180,
) -> PageArtifact:
    """Render 3-5 labeled pano strips inside [in_sec, out_sec] into 1 JPEG page for Pass 2."""
    src = Path(source_path)
    dur = max(0.0, out_sec - in_sec)
    if num_samples <= 1 or dur < 0.2:
        ts_list = [("Mid", (in_sec + out_sec) / 2.0)]
    else:
        names = ["Start", "25%", "Mid", "75%", "End"] if num_samples == 5 else ["Start", "Mid", "End"]
        ts_list = [
            (names[i] if i < len(names) else f"S{i}", in_sec + (dur * i) / (num_samples - 1))
            for i in range(num_samples)
        ]

    clip_holder: dict[str, Any] = {}
    strips: list[tuple[str, Image.Image]] = []
    try:
        for lbl, t_abs in ts_list:
            t_rel = max(0.0, t_abs - in_sec)
            header = f"{seg_id} ({beat}) | {lbl} @ abs {t_abs:.2f}s (t_sec={t_rel:.2f}s)"
            tiles = _fetch_yaw_tiles(src, clip_id, t_abs, is_360, clip_holder, tile_w, tile_h)
            strips.append((header, _draw_strip(tiles, header, tile_w, tile_h)))
    finally:
        clip = clip_holder.get("clip")
        if clip is not None:
            clip.close()
        vclip = clip_holder.get("video_clip")
        if vclip is not None:
            vclip.close()
    pages = _save_pages(strips, Path(out_dir), f"{clip_id}_{seg_id}_pass2", rows_per_page=len(strips))
    return pages[0]


def compact_contact_card_json(contact_card: dict[str, Any]) -> dict[str, Any]:
    """Strip bulky/redundant fields before sending contact sheet JSON to Vision LLM."""
    events_out = []
    for ev in contact_card.get("events") or []:
        txt = str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
        kind = str(ev.get("kind") or ("speech" if txt else "silence"))
        s = float(ev.get("start_sec") or 0.0)
        e = float(ev.get("end_sec") or s)
        events_out.append(
            {
                "event_number": ev.get("event_number"),
                "kind": kind,
                "start_sec": round(s, 3),
                "end_sec": round(e, 3),
                "duration_sec": round(float(ev.get("duration_sec") or max(0.0, e - s)), 3),
                "transcript": txt,
            }
        )
    return {
        "clip_id": contact_card.get("clip_id"),
        "format": contact_card.get("format"),
        "duration_sec": contact_card.get("duration_sec"),
        "speech_duration_sec": contact_card.get("speech_duration_sec"),
        "silence_duration_sec": contact_card.get("silence_duration_sec"),
        "events": events_out,
    }


def _call_gemini_json(
    api_key: str,
    model: str,
    prompt_text: str,
    image_paths: list[Path],
    response_schema: dict[str, Any],
    timeout_sec: int = 120,
) -> dict[str, Any]:
    return GeminiLLMService(api_key=api_key, model=model).generate_json(
        prompt_text, image_paths, response_schema, timeout_sec=timeout_sec
    )


def _unused_legacy_call_gemini_json(
    api_key: str,
    model: str,
    prompt_text: str,
    image_paths: list[Path],
    response_schema: dict[str, Any],
    timeout_sec: int = 120,
) -> dict[str, Any]:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    parts: list[dict[str, Any]] = [{"text": prompt_text}]
    for p in image_paths:
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        parts.append({"inline_data": {"mime_type": "image/jpeg", "data": b64}})

    payload = {
        "contents": [{"role": "user", "parts": parts}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
            "responseSchema": response_schema,
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        err_body = exc.read().decode("utf-8", "replace")
        raise RuntimeError(f"Gemini API HTTP {exc.code}: {err_body[:600]}") from exc

    candidates = body.get("candidates") or []
    if not candidates:
        raise RuntimeError(f"Gemini returned no candidates: {json.dumps(body)[:400]}")
    text = candidates[0]["content"]["parts"][0]["text"]
    return json.loads(text)


PASS1_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "summary": {"type": "STRING"},
        "segments": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "id": {"type": "STRING"},
                    "event_numbers": {"type": "ARRAY", "items": {"type": "INTEGER"}},
                    "in_sec": {"type": "NUMBER"},
                    "out_sec": {"type": "NUMBER"},
                    "beat": {"type": "STRING"},
                    "keep_audio": {"type": "STRING"},
                    "subject_note": {"type": "STRING"},
                },
                "required": ["id", "event_numbers", "in_sec", "out_sec", "beat", "keep_audio", "subject_note"],
            },
        },
    },
    "required": ["summary", "segments"],
}

PASS2_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "segment_id": {"type": "STRING"},
        "yaw": {"type": "NUMBER"},
        "pitch": {"type": "NUMBER"},
        "fov": {"type": "NUMBER"},
        "stab": {"type": "STRING"},
        "note": {"type": "STRING"},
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
                "required": ["t_sec", "yaw", "pitch", "fov", "roll"],
            },
        },
    },
    "required": ["segment_id", "yaw", "pitch", "fov", "stab", "keyframes"],
}

PASS3_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "segment_id": {"type": "STRING"},
        "status": {"type": "STRING"},
        "issue": {"type": "STRING"},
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
                "required": ["t_sec", "yaw", "pitch", "fov", "roll"],
            },
        },
    },
    "required": ["segment_id", "status", "issue", "keyframes"],
}


def run_pass1_segments(
    api_key: str,
    model: str,
    contact_card: dict[str, Any],
    pages: list[PageArtifact],
    *,
    max_segments: int = 5,
    on_progress: Callable[[str], None] | None = None,
    llm_service: LLMService | None = None,
) -> dict[str, Any]:
    if on_progress:
        on_progress(f"Pass 1: selecting up to {max_segments} segments from {len(pages)} page(s)…")
    compact = compact_contact_card_json(contact_card)
    prompt = _load_prompt_template("Pass 1").substitute(
        max_segments=max_segments,
        duration_sec=compact.get("duration_sec"),
        contact_sheet_json=json.dumps(compact, ensure_ascii=False),
    )
    if llm_service is not None:
        return llm_service.generate_json(prompt, [p.path for p in pages], PASS1_SCHEMA)
    return _call_gemini_json(api_key, model, prompt, [p.path for p in pages], PASS1_SCHEMA)


def run_pass2_reframe(
    api_key: str,
    model: str,
    seg_spec: dict[str, Any],
    page: PageArtifact,
    *,
    on_progress: Callable[[str], None] | None = None,
    llm_service: LLMService | None = None,
) -> dict[str, Any]:
    seg_id = str(seg_spec.get("id") or "seg")
    in_sec = float(seg_spec.get("in_sec") or 0.0)
    out_sec = float(seg_spec.get("out_sec") or in_sec)
    dur = max(0.0, out_sec - in_sec)
    if on_progress:
        on_progress(f"Pass 2: reframing {seg_id} ({dur:.2f}s)…")
    prompt = _load_prompt_template("Pass 2").substitute(
        segment_id=seg_id,
        duration_text=f"{dur:.2f}s",
        in_time=f"{in_sec:.2f}",
        out_time=f"{out_sec:.2f}s",
        beat=seg_spec.get("beat"),
        subject_note=seg_spec.get("subject_note"),
    )
    if llm_service is not None:
        return llm_service.generate_json(prompt, [page.path], PASS2_SCHEMA)
    return _call_gemini_json(api_key, model, prompt, [page.path], PASS2_SCHEMA)


def _sanitize_keyframes(
    raw_keyframes: list[dict[str, Any]],
    seg_dur: float,
    default_yaw: float,
    default_pitch: float,
    default_fov: float,
) -> tuple[list[ReframeKeyframe], list[str]]:
    kfs: list[ReframeKeyframe] = []
    for rk in sorted(raw_keyframes or [], key=lambda x: float(x.get("t_sec", 0.0))):
        t_rel = max(0.0, min(seg_dur, float(rk.get("t_sec", 0.0))))
        ky = _wrap_yaw(float(rk.get("yaw", default_yaw)))
        kp = max(-90.0, min(90.0, float(rk.get("pitch", default_pitch))))
        kf = max(50.0, min(140.0, float(rk.get("fov", default_fov))))
        kr = max(-45.0, min(45.0, float(rk.get("roll", 0.0))))
        if kfs and abs(t_rel - kfs[-1].t_sec) < 0.05:
            kfs[-1] = ReframeKeyframe(t_sec=t_rel, yaw=ky, pitch=kp, fov=kf, roll=kr)
        else:
            kfs.append(ReframeKeyframe(t_sec=t_rel, yaw=ky, pitch=kp, fov=kf, roll=kr))

    warnings: list[str] = []
    for k0, k1 in zip(kfs, kfs[1:]):
        dt = k1.t_sec - k0.t_sec
        if dt > 1e-3:
            speed = abs(_angular_delta(k0.yaw, k1.yaw)) / dt
            if speed > 90.0:
                warnings.append(f"whip_pan:{speed:.0f}deg/s")
    return kfs, warnings


def _ensure_osv_clip(source_path: Path, clip_holder: dict[str, Any]) -> tuple[OsvClip, float]:
    clip = clip_holder.get("clip")
    if clip is None:
        dll = discover_osvpy_dll()
        if not dll:
            raise RuntimeError("osvpy.dll not found for Pass 3 preview_reframe rendering")
        lrf = source_path.with_suffix(".LRF")
        media_in = str(lrf if lrf.is_file() else source_path)
        clip = OsvClip(media_in, color="709", stab="horizon", device="auto", dll_path=Path(dll))
        clip_holder["clip"] = clip
        clip_holder["fps"] = float(getattr(clip.info, "fps", 50.0) or 50.0)
    return clip, float(clip_holder.get("fps", 50.0))


def render_pass2_midpoint_preview(
    source_path: str | Path,
    seg: EDLSegment,
    clip_holder: dict[str, Any],
) -> PreviewSample:
    src = Path(source_path)
    local_sec = seg.duration_sec / 2.0
    source_sec = float(seg.in_sec) + local_sec
    yaw, pitch, roll, fov = seg.sample_reframe(local_sec)
    clip, fps = _ensure_osv_clip(src, clip_holder)
    frame_index = max(0, int(round(source_sec * fps)))
    image = clip.render_image(
        frame_index,
        640,
        360,
        yaw=yaw,
        pitch=pitch,
        roll=roll,
        fov=fov,
    ).convert("RGB")
    return PreviewSample(
        str(src),
        seg.id,
        source_sec,
        frame_index,
        yaw,
        pitch,
        roll,
        fov,
        seg.stab,
        image,
        pass_number=2,
    )


def build_preview_reframe_page(
    source_path: str | Path,
    seg: EDLSegment,
    clip_holder: dict[str, Any],
    out_dir: str | Path,
    tag: str,
    *,
    num_samples: int = 4,
    tile_w: int = 384,
    tile_h: int = 216,
    ref_tile_w: int = 240,
    ref_tile_h: int = 135,
    quality: int = 82,
    on_preview_frame: Callable[[PreviewSample], None] | None = None,
) -> PageArtifact:
    """Render actual reframed perspective crops for a segment plus a 360° reference strip."""
    src = Path(source_path)
    seg_dur = max(0.0, float(seg.out_sec) - float(seg.in_sec))
    clip, fps = _ensure_osv_clip(src, clip_holder)

    if num_samples <= 1 or seg_dur < 0.2:
        rel_times = [seg_dur / 2.0]
    else:
        rel_times = [(seg_dur * i) / (num_samples - 1) for i in range(num_samples)]

    cols = 2 if len(rel_times) > 1 else 1
    rows = (len(rel_times) + cols - 1) // cols
    pad = 6
    hdr_h = 28
    grid_w = cols * tile_w + (cols + 1) * pad
    grid_h = hdr_h + rows * tile_h + (rows + 1) * pad

    mid_abs = float(seg.in_sec) + seg_dur / 2.0
    ref_tiles = _fetch_yaw_tiles(src, seg.clip_id, mid_abs, True, clip_holder, ref_tile_w, ref_tile_h)
    ref_strip = _draw_strip(
        ref_tiles,
        f"360° MIDPOINT REFERENCE @ abs {mid_abs:.2f}s (yaw 0°, 90°, 180°, 270° with ±30° ticks)",
        ref_tile_w,
        ref_tile_h,
    )

    canvas_w = max(grid_w, ref_strip.width)
    canvas_h = grid_h + 8 + ref_strip.height
    canvas = Image.new("RGB", (canvas_w, canvas_h), (12, 14, 20))
    draw = ImageDraw.Draw(canvas)
    font_hdr = _load_font(15)
    font_hud = _load_font(13)

    draw.rectangle([0, 0, canvas_w, hdr_h], fill=(22, 26, 35))
    draw.text(
        (10, 5),
        f"{seg.id} [{tag}] preview_reframe | {seg.in_sec:.2f}-{seg.out_sec:.2f}s ({seg_dur:.2f}s) | {seg.beat[:70]}",
        fill=(138, 180, 248),
        font=font_hdr,
    )

    x_off = (canvas_w - grid_w) // 2
    for idx, t_rel in enumerate(rel_times):
        t_abs = float(seg.in_sec) + t_rel
        y, p, r, f = seg.sample_reframe(t_rel)
        fidx = max(0, int(round(t_abs * fps)))
        tile = clip.render_image(fidx, tile_w, tile_h, yaw=y, pitch=p, roll=r, fov=f).convert("RGB")
        if on_preview_frame:
            on_preview_frame(PreviewSample(str(src), seg.id, t_abs, fidx, y, p, r, f, seg.stab, tile))

        col = idx % cols
        row = idx // cols
        x0 = x_off + pad + col * (tile_w + pad)
        y0 = hdr_h + pad + row * (tile_h + pad)
        canvas.paste(tile, (x0, y0))

        cx, cy = x0 + tile_w // 2, y0 + tile_h // 2
        draw.line([(cx - 8, cy), (cx + 8, cy)], fill=(255, 220, 90), width=1)
        draw.line([(cx, cy - 8), (cx, cy + 8)], fill=(255, 220, 90), width=1)

        hud = f"t={t_rel:.2f}s | yaw={y:.0f}° p={p:.0f}° fov={f:.0f}°"
        bw = len(hud) * 7 + 12
        draw.rectangle([x0 + 4, y0 + 4, x0 + 4 + bw, y0 + 24], fill=(0, 0, 0))
        draw.text((x0 + 9, y0 + 6), hud, fill=(255, 255, 255), font=font_hud)

    ref_x = (canvas_w - ref_strip.width) // 2
    canvas.paste(ref_strip, (ref_x, grid_h + 4))

    out_path = Path(out_dir) / f"{seg.clip_id}_{seg.id}_{tag}.jpg"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out_path, format="JPEG", quality=quality, optimize=True)
    return PageArtifact(
        page_index=1,
        path=out_path,
        labels=[f"{seg.id}:{tag}"],
        size_bytes=out_path.stat().st_size,
    )


def run_pass3_refine(
    api_key: str,
    model: str,
    seg: EDLSegment,
    preview_page: PageArtifact,
    *,
    iter_idx: int = 1,
    on_progress: Callable[[str], None] | None = None,
    llm_service: LLMService | None = None,
) -> dict[str, Any]:
    seg_dur = max(0.0, float(seg.out_sec) - float(seg.in_sec))
    if on_progress:
        on_progress(f"Pass 3 (iter {iter_idx}): reviewing {seg.id} preview_reframe…")
    cur_kfs = [k.to_dict() for k in seg.keyframes]
    prompt = _load_prompt_template("Pass 3").substitute(
        segment_id=seg.id,
        duration_text=f"{seg_dur:.2f}s",
        in_time=f"{seg.in_sec:.2f}",
        out_time=f"{seg.out_sec:.2f}s",
        beat=seg.beat,
        transcript_cue=seg.transcript_cue,
        note=seg.note,
        keyframes_json=json.dumps(cur_kfs),
    )
    if llm_service is not None:
        return llm_service.generate_json(prompt, [preview_page.path], PASS3_SCHEMA)
    return _call_gemini_json(api_key, model, prompt, [preview_page.path], PASS3_SCHEMA)


def refine_edl_pass3(
    source_path: str | Path,
    edl: EDLDocument,
    work_dir: str | Path,
    *,
    api_key: str = "",
    model: str = DEFAULT_GEMINI_MODEL,
    max_iters: int = 1,
    llm_service: LLMService | None = None,
    num_samples: int = 4,
    on_progress: Callable[[str], None] | None = None,
    on_preview_frame: Callable[[PreviewSample], None] | None = None,
    on_result: Callable[[str, str, str], None] | None = None,
    on_edl_update: Callable[[EDLDocument], None] | None = None,
) -> list[dict[str, Any]]:
    """Run bounded Pass 3 preview_reframe refinement loop on 360° segments."""
    if max_iters <= 0:
        if on_progress:
            on_progress("Pass 3: skipped (refinement is disabled).")
        return []
    src = Path(source_path)
    if not src.is_file():
        if on_progress:
            on_progress("Pass 3: skipped (source file is unavailable).")
        return []

    pass3_dir = Path(work_dir) / "pass3"
    active_segs = [s for s in edl.segments if s.is_360 and (s.out_sec > s.in_sec)]
    if not active_segs:
        if on_progress:
            on_progress("Pass 3: skipped (no 360° segments to refine).")
        return []
    trace: list[dict[str, Any]] = []
    clip_holder: dict[str, Any] = {}
    try:
        for iter_idx in range(1, max_iters + 1):
            if not active_segs:
                break
            next_active: list[EDLSegment] = []
            for seg in active_segs:
                seg_dur = max(0.0, float(seg.out_sec) - float(seg.in_sec))
                if on_progress:
                    on_progress(f"Pass 3: rendering preview for {seg.id}…")
                page = build_preview_reframe_page(
                    src,
                    seg,
                    clip_holder,
                    pass3_dir,
                    f"iter{iter_idx:02d}",
                    num_samples=num_samples,
                    on_preview_frame=on_preview_frame,
                )
                before_kfs = [k.to_dict() for k in seg.keyframes]
                res = run_pass3_refine(api_key, model, seg, page, iter_idx=iter_idx, on_progress=on_progress, llm_service=llm_service)
                status = str(res.get("status") or "ok").strip().lower()
                issue = str(res.get("issue") or "").strip()
                raw_kfs = res.get("keyframes") or []
                if on_result:
                    on_result(seg.id, status, issue)

                entry: dict[str, Any] = {
                    "segment_id": seg.id,
                    "iter": iter_idx,
                    "status": status,
                    "issue": issue,
                    "preview_path": str(page.path),
                    "preview_bytes": page.size_bytes,
                    "before_keyframes": before_kfs,
                }

                if status == "needs_adjust" and raw_kfs:
                    kfs, warnings = _sanitize_keyframes(raw_kfs, seg_dur, seg.yaw, seg.pitch, seg.fov)
                    if kfs:
                        seg.keyframes = kfs
                        seg.yaw = round(kfs[0].yaw, 1)
                        seg.pitch = round(kfs[0].pitch, 1)
                        seg.fov = round(kfs[0].fov, 1)
                        seg.roll = round(kfs[0].roll, 1)
                        seg.sync_keyframes_to_raw()
                        tag_note = f"P3[{iter_idx}]: {issue}" if issue else f"P3[{iter_idx}]: adjusted"
                        if warnings:
                            tag_note += " | WARN " + ", ".join(warnings)
                        seg.note = f"{seg.note} | {tag_note}" if seg.note else tag_note
                        entry["after_keyframes"] = [k.to_dict() for k in kfs]
                        entry["warnings"] = warnings
                        if iter_idx == max_iters:
                            final_page = build_preview_reframe_page(
                                src,
                                seg,
                                clip_holder,
                                pass3_dir,
                                "final",
                                num_samples=num_samples,
                                on_preview_frame=on_preview_frame,
                            )
                            entry["final_preview_path"] = str(final_page.path)
                        next_active.append(seg)
                trace.append(entry)
                if on_edl_update:
                    on_edl_update(deepcopy(edl))
            active_segs = next_active
    finally:
        clip = clip_holder.get("clip")
        if clip is not None:
            clip.close()

    if trace:
        edl.raw["pipeline"] = "gemini_3pass_v1"
    return trace


def validate_and_to_edl(
    source_path: str | Path,
    contact_card: dict[str, Any],
    pass1_result: dict[str, Any],
    pass2_results: dict[str, dict[str, Any]],
    *,
    default_fps: float = 50.0,
) -> EDLDocument:
    """Validate LLM outputs deterministically and convert directly to EDLDocument."""
    src = Path(source_path)
    clip_id = str(contact_card.get("clip_id") or src.stem)
    is_360 = str(contact_card.get("format") or "").upper() == "360" or src.suffix.lower() == ".osv"
    clip_dur = float(contact_card.get("duration_sec") or 0.0)
    ev_map = {int(ev["event_number"]): ev for ev in (contact_card.get("events") or []) if "event_number" in ev}

    segments: list[EDLSegment] = []
    for idx, raw_seg in enumerate(pass1_result.get("segments") or [], start=1):
        seg_id = str(raw_seg.get("id") or f"seg_{idx:02d}")
        in_sec = max(0.0, float(raw_seg.get("in_sec") or 0.0))
        out_sec = float(raw_seg.get("out_sec") or in_sec)
        if clip_dur > 0:
            in_sec = min(in_sec, clip_dur)
            out_sec = min(out_sec, clip_dur)
        if out_sec <= in_sec:
            continue
        seg_dur = out_sec - in_sec

        cues = [
            str(ev_map[int(n)].get("transcript_clean") or ev_map[int(n)].get("transcript_raw") or "").strip()
            for n in (raw_seg.get("event_numbers") or [])
            if int(n) in ev_map
        ]
        cue_txt = " ".join(c for c in cues if c)[:160]

        p2 = pass2_results.get(seg_id) or {}
        yaw = _wrap_yaw(float(p2.get("yaw", 0.0)))
        pitch = max(-90.0, min(90.0, float(p2.get("pitch", 0.0))))
        fov = max(50.0, min(140.0, float(p2.get("fov", 115.0))))
        stab = str(p2.get("stab") or "horizon")
        if stab not in ("off", "horizon", "full", "smooth", "smooth-horizon"):
            stab = "horizon"

        kfs, warnings = _sanitize_keyframes(p2.get("keyframes") or [], seg_dur, yaw, pitch, fov)

        note_parts = [str(raw_seg.get("subject_note") or "").strip(), str(p2.get("note") or "").strip()]
        if warnings:
            note_parts.append("WARN " + ", ".join(warnings))
        seg = EDLSegment(
            id=seg_id,
            clip_id=clip_id,
            source_path=str(src),
            beat=str(raw_seg.get("beat") or seg_id),
            in_sec=round(in_sec, 3),
            out_sec=round(out_sec, 3),
            fps=default_fps,
            yaw=round(yaw, 1),
            pitch=round(pitch, 1),
            roll=0.0,
            fov=round(fov, 1),
            stab=stab,
            keep_audio=str(raw_seg.get("keep_audio") or "original"),
            transcript_cue=cue_txt,
            note=" | ".join(p for p in note_parts if p),
            is_360=is_360,
            keyframes=kfs,
            raw={},
        )
        seg.sync_keyframes_to_raw()
        segments.append(seg)

    return EDLDocument(
        path=None,
        segments=segments,
        raw={"summary": pass1_result.get("summary", ""), "source_clip": clip_id, "pipeline": "gemini_2pass_v1"},
        default_fps=default_fps,
        schema_kind="edl",
        name=f"AI_EDL_{clip_id}",
    )


def generate_edl_2pass(
    source_path: str | Path,
    contact_card: dict[str, Any],
    work_dir: str | Path,
    *,
    api_key: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    ollama_base_url: str | None = None,
    llm_service: LLMService | None = None,
    max_segments: int | None = None,
    pass1_rows_per_page: int = 5,
    pass2_samples_per_segment: int = 3,
    refine_iters: int = 0,
    refine_model: str | None = None,
    refine_samples: int = 4,
    on_progress: Callable[[str], None] | None = None,
    on_pass1_complete: Callable[[EDLDocument], None] | None = None,
    on_edl_update: Callable[[EDLDocument], None] | None = None,
    on_pass2_preview: Callable[[PreviewSample], None] | None = None,
    on_preview_frame: Callable[[PreviewSample], None] | None = None,
    on_pass3_result: Callable[[str, str, str], None] | None = None,
) -> tuple[EDLDocument, dict[str, Any]]:
    """Run Pass 1 (story/cuts) + Pass 2 (per-segment keyframe reframe) + optional Pass 3 refinement loop."""
    service = llm_service or create_llm_service(
        provider,
        model=model,
        api_key=api_key,
        ollama_base_url=ollama_base_url,
    )
    refine_service = (
        create_llm_service(
            service.provider,
            model=refine_model,
            api_key=api_key,
            ollama_base_url=ollama_base_url,
        )
        if (refine_model and refine_model != service.model)
        else service
    )
    effective_model = service.model
    key = api_key or ""
    work = Path(work_dir)
    src = Path(source_path)
    clip_id = str(contact_card.get("clip_id") or src.stem)
    is_360 = str(contact_card.get("format") or "").upper() == "360" or src.suffix.lower() == ".osv"

    if on_progress:
        on_progress("Pass 1: preparing Contact Sheet pages…")
    p1_pages = build_pass1_pages(src, contact_card, work / "pass1", rows_per_page=pass1_rows_per_page)
    events = contact_card.get("events") or []
    speech_event_count = max(
        0,
        len(events) - sum(
            1
            for event in events
            if isinstance(event, dict) and str(event.get("kind") or "speech").lower() == "silence"
        ),
    )
    effective_max_segments = speech_event_count
    if max_segments is not None:
        effective_max_segments = min(speech_event_count, max(0, int(max_segments)))
    p1_res = run_pass1_segments(
        key,
        effective_model,
        contact_card,
        p1_pages,
        max_segments=effective_max_segments,
        on_progress=on_progress,
        llm_service=service,
    )
    pass1_edl = validate_and_to_edl(src, contact_card, p1_res, {})
    if on_pass1_complete:
        on_pass1_complete(deepcopy(pass1_edl))

    p2_pages: list[PageArtifact] = []
    p2_results: dict[str, dict[str, Any]] = {}
    if is_360:
        pass1_segments = p1_res.get("segments") or []
        if not pass1_segments and on_progress:
            on_progress("Pass 2: skipped (Pass 1 selected no segments).")
        preview_clip_holder: dict[str, Any] = {}
        try:
            for seg_spec in pass1_segments:
                seg_id = str(seg_spec.get("id") or "seg")
                if on_progress:
                    on_progress(f"Pass 2: preparing reframe samples for {seg_id}…")
                page = build_segment_page(
                    src,
                    clip_id,
                    is_360,
                    seg_id,
                    float(seg_spec.get("in_sec") or 0.0),
                    float(seg_spec.get("out_sec") or 0.0),
                    str(seg_spec.get("beat") or seg_id),
                    work / "pass2",
                    num_samples=pass2_samples_per_segment,
                )
                p2_pages.append(page)
                p2_results[seg_id] = run_pass2_reframe(key, effective_model, seg_spec, page, on_progress=on_progress, llm_service=service)
                updated_edl = validate_and_to_edl(src, contact_card, p1_res, p2_results)
                if on_edl_update:
                    on_edl_update(deepcopy(updated_edl))
                if on_pass2_preview:
                    updated_seg = next((seg for seg in updated_edl.segments if seg.id == seg_id), None)
                    if updated_seg is not None:
                        if on_progress:
                            on_progress(f"Pass 2: previewing {seg_id} midpoint…")
                        on_pass2_preview(render_pass2_midpoint_preview(src, updated_seg, preview_clip_holder))
        finally:
            preview_clip = preview_clip_holder.get("clip")
            if preview_clip is not None:
                preview_clip.close()
    elif on_progress:
        on_progress("Pass 2: skipped (flat video has no 360° reframing).")

    edl = validate_and_to_edl(src, contact_card, p1_res, p2_results)
    if on_edl_update:
        on_edl_update(deepcopy(edl))
    if on_progress:
        on_progress("Pass 3: preparing rendered-preview refinement…")
    p3_trace = refine_edl_pass3(
        src,
        edl,
        work,
        api_key=key,
        model=refine_service.model,
        max_iters=refine_iters,
        llm_service=refine_service,
        num_samples=refine_samples,
        on_progress=on_progress,
        on_preview_frame=on_preview_frame,
        on_result=on_pass3_result,
        on_edl_update=on_edl_update,
    )
    meta = {
        "provider": service.provider,
        "model": effective_model,
        "refine_model": refine_service.model,
        "pass1_pages": [{"path": str(p.path), "bytes": p.size_bytes, "rows": len(p.labels)} for p in p1_pages],
        "pass2_pages": [{"path": str(p.path), "bytes": p.size_bytes, "rows": len(p.labels)} for p in p2_pages],
        "pass3_trace": p3_trace,
        "pass1_raw": p1_res,
        "pass2_raw": p2_results,
    }
    return edl, meta


def _main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="2/3-pass Vision LLM EDL generator for OSVAgentEdit")
    parser.add_argument("source", help="Path to .OSV or .MP4 clip")
    parser.add_argument("contact_json", help="Path to contact sheet JSON (schema v1 or v2)")
    parser.add_argument("--work-dir", default=r"D:\Programs\osv_llm_edl_tmp", help="Temp folder on D: for composite JPEG pages")
    parser.add_argument("--out", default="", help="Output EDL JSON path")
    parser.add_argument("--provider", choices=("gemini", "ollama"), default=DEFAULT_LLM_PROVIDER, help="LLM backend provider")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_BASE_URL, help="Ollama server base URL")
    parser.add_argument("--model", default="", help="Model name (defaults to GEMINI_MODEL or OLLAMA_MODEL for the selected provider)")
    parser.add_argument("--max-segments", type=int, default=None, help="Optional Pass 1 cap; default is the number of non-silence Contact Sheet events")
    parser.add_argument("--refine-iters", type=int, default=1, help="Max Pass 3 preview_reframe refinement iterations (0 to disable)")
    parser.add_argument("--refine-model", default="", help="Optional override Gemini model for Pass 3 refinement")
    parser.add_argument("--refine-existing", default="", help="Run Pass 3 refinement directly on an existing AI EDL JSON (skips Pass 1 & 2)")
    parser.add_argument("--env", default=str(DEFAULT_ENV_PATH), help="Path to .env containing GEMINI_KEY")
    args = parser.parse_args()

    card = json.loads(Path(args.contact_json).read_text(encoding="utf-8"))
    selected_model = args.model or default_model_for_provider(args.provider)
    service = create_llm_service(
        args.provider,
        model=selected_model,
        env_path=args.env,
        ollama_base_url=args.ollama_url,
    )
    api_key = ""

    if args.refine_existing:
        from edl_model import load_edl

        existing_path = Path(args.refine_existing)
        existing_raw = json.loads(existing_path.read_text(encoding="utf-8"))
        edl = load_edl(existing_path)
        if not edl.name:
            edl.name = str(existing_raw.get("name") or "")
        raw_segs = existing_raw.get("segments") if isinstance(existing_raw.get("segments"), list) else []
        raw_by_id = {str(r.get("id")): r for r in raw_segs if isinstance(r, dict) and r.get("id") is not None}
        for s in edl.segments:
            if not s.source_path:
                raw_src = raw_by_id.get(s.id, {}).get("source_path")
                s.source_path = str(raw_src or Path(args.source))
        refine_svc = (
            create_llm_service(args.provider, model=args.refine_model, env_path=args.env, ollama_base_url=args.ollama_url)
            if args.refine_model
            else service
        )
        p3_trace = refine_edl_pass3(
            args.source,
            edl,
            args.work_dir,
            api_key=api_key,
            model=refine_svc.model,
            max_iters=max(1, args.refine_iters),
            llm_service=refine_svc,
            on_progress=lambda m: print(m, flush=True),
        )
        meta = {
            "pass1_pages": [],
            "pass2_pages": [],
            "pass3_trace": p3_trace,
        }
    else:
        edl, meta = generate_edl_2pass(
            args.source,
            card,
            args.work_dir,
            model=selected_model,
            provider=args.provider,
            ollama_base_url=args.ollama_url,
            llm_service=service,
            max_segments=args.max_segments,
            refine_iters=args.refine_iters,
            refine_model=args.refine_model or None,
            on_progress=lambda m: print(m, flush=True),
        )

    out_path = Path(args.out) if args.out else Path(args.work_dir) / f"{card.get('clip_id', 'clip')}_ai_edl.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    doc_payload: dict[str, Any] = {
        "name": edl.name,
        "default_fps": edl.default_fps,
        "summary": edl.raw.get("summary", ""),
        "pipeline": edl.raw.get("pipeline", "gemini_2pass_v1"),
        "segments": [
            {
                "id": s.id,
                "clip_id": s.clip_id,
                "source_path": s.source_path,
                "beat": s.beat,
                "in_sec": s.in_sec,
                "out_sec": s.out_sec,
                "fps": s.fps,
                "yaw": s.yaw,
                "pitch": s.pitch,
                "roll": s.roll,
                "fov": s.fov,
                "stab": s.stab,
                "keep_audio": s.keep_audio,
                "transcript_cue": s.transcript_cue,
                "note": s.note,
                "is_360": s.is_360,
                "keyframes": [k.to_dict() for k in s.keyframes],
            }
            for s in edl.segments
        ],
    }
    if meta.get("pass3_trace"):
        doc_payload["pass3_trace"] = meta["pass3_trace"]
    out_path.write_text(json.dumps(doc_payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    adjusted = sum(1 for e in meta.get("pass3_trace", []) if e.get("status") == "needs_adjust")
    print(f"Saved AI EDL ({len(edl.segments)} segments) -> {out_path}")
    print(f"Pass 1 pages: {len(meta['pass1_pages'])} | Pass 2 pages: {len(meta['pass2_pages'])} | Pass 3 reviews: {len(meta.get('pass3_trace', []))} (adjusted: {adjusted})")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
