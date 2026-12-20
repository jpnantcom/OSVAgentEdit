from __future__ import annotations

from collections import OrderedDict
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
import subprocess
import sys
import threading
import tkinter as tk
from tkinter import ttk
from typing import Any, Callable

from PIL import Image, ImageTk

from contact_card import find_ffmpeg
from osvpy import OsvClip, OsvVideoClip
from project_store import SourceMediaItem


# Exact palette matched to E:\Osaka2026\ContactSheets\contact_sheet.css
CS_BG = "#12141a"
CS_SEPARATOR_BG = "#293244"
CS_BORDER = "#2b3140"
CS_CAPTION_BG = "#161a23"
CS_TEXT = "#f0f4fa"
CS_MUTED = "#9aa8bc"
CS_ACCENT = "#8ab4f8"
CS_BADGE_BG = "#000000"
CS_TILE_BG = "#0b0d12"

YAW_ANGLES = (0, 90, 180, 270)
TILE_ASPECT = 16 / 9
SILENCE_BLOCK_INTERVAL_SEC = 4.0
SILENCE_SAMPLE_INTERVAL_SEC = 1.0


def _find_existing_thumb(source_path: Path, clip_id: str, t_sec: float, yaw: int | None) -> Path | None:
    ms = max(0, int(round(t_sec * 1000.0)))
    suffix = f"_yaw{yaw}.jpg" if yaw is not None else ".jpg"
    fname = f"{clip_id}_{ms:010d}{suffix}"
    roots = [
        source_path.parent.parent / "ContactSheets" / "thumbnail",
        source_path.parent / "ContactSheets" / "thumbnail",
        source_path.parent / "thumbnail",
        Path(r"E:\Osaka2026\ContactSheets\thumbnail"),
    ]
    for r in roots:
        cand = r / fname
        if cand.is_file():
            return cand
    return None


def _frame_groups_for_event(ev: dict[str, Any]) -> list[tuple[str, list[float]]]:
    kind = str(ev.get("kind") or "speech").lower()
    s = float(ev.get("start_sec") or 0.0)
    e = float(ev.get("end_sec") or s)
    mid = (s + e) / 2.0
    if kind == "silence":
        if e <= s:
            return [("Frame", [mid])]
        groups: list[tuple[str, list[float]]] = []
        block_start = s
        while block_start < e:
            block_end = min(block_start + SILENCE_BLOCK_INTERVAL_SEC, e)
            sample_times: list[float] = []
            sample_start = block_start
            while sample_start < block_end:
                sample_end = min(sample_start + SILENCE_SAMPLE_INTERVAL_SEC, block_end)
                sample_times.append((sample_start + sample_end) / 2.0)
                sample_start = sample_end
            groups.append((f"Silence block · {block_start:.3f} – {block_end:.3f}", sample_times))
            block_start = block_end
        return groups
    if e - s < 0.05:
        return [("Frame", [mid])]
    return [("Start", [s]), ("Middle", [mid]), ("End", [e])]


def _visual_rows_for_group(kind: str, is_360: bool, sample_times: list[float]) -> list[list[float]]:
    if kind == "silence" and not is_360:
        return [sample_times]
    return [[t_sec] for t_sec in sample_times]


def _format_event_timestamp(card: dict[str, Any], start_sec: float) -> str:
    date_text = str(card.get("capture_date") or "")
    time_text = str(card.get("capture_time") or "")
    offset = f"+{start_sec:.3f}".rstrip("0").rstrip(".")
    if date_text and time_text:
        try:
            stamp = datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H:%M:%S")
            stamp += timedelta(seconds=start_sec)
            return f"{stamp:%b} {stamp.day}, {stamp:%H:%M} ({offset}s)"
        except ValueError:
            pass
    if time_text:
        try:
            stamp = datetime.strptime(time_text, "%H:%M:%S") + timedelta(seconds=start_sec)
            return f"{stamp:%H:%M} ({offset}s)"
        except ValueError:
            pass
    return f"({offset}s)"


def _format_event_title(card: dict[str, Any], ev: dict[str, Any]) -> str:
    start_sec = float(ev.get("start_sec") or 0.0)
    kind = str(ev.get("kind") or "speech").lower()
    if kind == "speech":
        transcript = str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
        event_text = f'Dialog "{transcript}"' if transcript else "Dialog"
        if "possible_asr_repetition_loop" in (ev.get("transcript_flags") or []):
            event_text += " (ASR loop removed)"
    else:
        end_sec = float(ev.get("end_sec") or start_sec)
        event_text = f"Silence · {start_sec:.3f} – {end_sec:.3f} ({max(0.0, end_sec - start_sec):.1f}s)"
    return f"{_format_event_timestamp(card, start_sec)} | {event_text}"


def _extract_ffmpeg_frame(ffmpeg: str, media_path: Path, t_sec: float, w: int, h: int) -> Image.Image | None:
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-nostdin",
        "-ss",
        f"{max(0.0, t_sec):.3f}",
        "-i",
        str(media_path),
        "-frames:v",
        "1",
        "-vf",
        f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2",
        "-f",
        "image2pipe",
        "-vcodec",
        "mjpeg",
        "-q:v",
        "4",
        "pipe:1",
    ]
    res = subprocess.run(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if res.returncode == 0 and res.stdout:
        return Image.open(BytesIO(res.stdout)).convert("RGB")
    return None


class ContactSheetView(ttk.Frame):
    """Native Tkinter scrollable renderer for contact sheet JSON (no WebView)."""

    def __init__(
        self,
        parent: tk.Widget,
        get_dll_path: Callable[[], str | None],
        max_cache_items: int = 400,
    ) -> None:
        super().__init__(parent)
        self._get_dll_path = get_dll_path
        self._max_cache_items = max_cache_items
        self._thumb_cache: OrderedDict[tuple[str, int, int | None], Image.Image] = OrderedDict()
        self._photo_refs: list[ImageTk.PhotoImage] = []
        self._tile_widgets: dict[tuple[float, int | None], tuple[tk.Canvas, int, int]] = {}
        self._current_source: SourceMediaItem | None = None
        self._gen = 0
        self._lock = threading.Lock()
        self._stop = False
        self._tile_w = 180
        self._tile_h = int(round(self._tile_w / TILE_ASPECT))
        self._hovering = False

        self._build_ui()

    def _build_ui(self) -> None:
        container = tk.Frame(self, bg=CS_BG)
        container.pack(fill=tk.BOTH, expand=True)

        self._canvas = tk.Canvas(container, bg=CS_BG, highlightthickness=0, bd=0)
        self._vsb = ttk.Scrollbar(container, orient=tk.VERTICAL, command=self._canvas.yview)
        self._canvas.configure(yscrollcommand=self._vsb.set)

        self._canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._vsb.pack(side=tk.RIGHT, fill=tk.Y)

        self._inner = tk.Frame(self._canvas, bg=CS_BG, padx=14, pady=12)
        self._win_id = self._canvas.create_window((0, 0), window=self._inner, anchor=tk.NW)

        self._inner.bind("<Configure>", self._on_inner_configure)
        self._canvas.bind("<Configure>", self._on_canvas_configure)

        self._canvas.bind("<Enter>", lambda _e: self._set_hover(True))
        self._canvas.bind("<Leave>", lambda _e: self._set_hover(False))
        self._inner.bind("<Enter>", lambda _e: self._set_hover(True))
        self._inner.bind("<Leave>", lambda _e: self._set_hover(False))
        self._canvas.bind_all("<MouseWheel>", self._on_mousewheel, add="+")

        self._show_empty_state("Select a source clip to preview its contact sheet.")

    def _set_hover(self, active: bool) -> None:
        self._hovering = active

    def _on_mousewheel(self, event: tk.Event) -> None:
        if not self._hovering or not self.winfo_ismapped():
            return
        delta = getattr(event, "delta", 0)
        if delta:
            self._canvas.yview_scroll(int(-1 * (delta / 120)), "units")

    def _on_inner_configure(self, _event: tk.Event | None = None) -> None:
        self._canvas.configure(scrollregion=self._canvas.bbox("all"))

    def _on_canvas_configure(self, event: tk.Event) -> None:
        w = max(200, int(event.width))
        self._canvas.itemconfigure(self._win_id, width=w)
        # Compute 4-column pano tile width accounting for outer padding + card borders + gaps
        usable = max(192, w - 28 - 24 - 16 - 24)
        new_tw = max(48, min(260, usable // 4))
        if abs(new_tw - self._tile_w) >= 12:
            self._tile_w = new_tw
            self._tile_h = max(54, int(round(new_tw / TILE_ASPECT)))
            if self._current_source is not None:
                self._render_source_widgets(self._current_source, start_loader=False)
                self._apply_cached_thumbnails(self._current_source)

    def clear(self) -> None:
        with self._lock:
            self._gen += 1
        self._current_source = None
        self._show_empty_state("Select a source clip to preview its contact sheet.")

    def shutdown(self) -> None:
        self._stop = True
        with self._lock:
            self._gen += 1

    def _show_empty_state(self, message: str) -> None:
        self._clear_inner()
        tk.Label(
            self._inner,
            text=message,
            bg=CS_BG,
            fg=CS_MUTED,
            font=("Segoe UI", 10),
            pady=36,
            justify=tk.CENTER,
        ).pack(fill=tk.X)
        self._canvas.yview_moveto(0.0)

    def _clear_inner(self) -> None:
        for child in self._inner.winfo_children():
            child.destroy()
        self._photo_refs.clear()
        self._tile_widgets.clear()

    def show_source(self, src: SourceMediaItem) -> None:
        self._current_source = src
        with self._lock:
            self._gen += 1
            gen = self._gen

        if not src.contact_card:
            self._show_empty_state(
                f"{src.filename}\n\nNot analyzed yet.\nClick 'Analyze (Whisper)' in the Sources tab to generate its contact sheet JSON."
            )
            return

        self._render_source_widgets(src, start_loader=True, gen=gen)

    def _render_source_widgets(
        self,
        src: SourceMediaItem,
        start_loader: bool = True,
        gen: int | None = None,
    ) -> None:
        self._clear_inner()
        card = src.contact_card
        clip_id = str(card.get("clip_id") or src.clip_id or Path(src.file_path).stem)
        fmt = str(card.get("format") or src.media_format or "").upper()
        is_360 = fmt == "360" or Path(src.file_path).suffix.lower() == ".osv"
        dur = card.get("duration_sec")
        dur_txt = f"{float(dur):.3f}s" if dur is not None else "?"
        sp_txt = f"{float(card.get('speech_duration_sec') or 0.0):.1f}s"
        si_txt = f"{float(card.get('silence_duration_sec') or 0.0):.1f}s"
        folder_name = Path(src.file_path).parent.name

        # <h1>
        title_txt = f"Contact Sheet for {clip_id}"
        wraplength = max(180, self._tile_w * 4 + 20)
        tk.Label(
            self._inner,
            text=title_txt,
            bg=CS_BG,
            fg=CS_TEXT,
            font=("Segoe UI", 14, "bold"),
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=wraplength,
        ).pack(fill=tk.X, pady=(0, 3))

        # .muted subtitle
        meta_parts = [folder_name, dur_txt, f"speech {sp_txt}", f"silence {si_txt}"]
        if is_360:
            meta_parts.append("yaw 0° / 90° / 180° / 270°")
            meta_parts.append("FOV 115°×85°")
        tk.Label(
            self._inner,
            text=" · ".join(p for p in meta_parts if p),
            bg=CS_BG,
            fg=CS_MUTED,
            font=("Segoe UI", 9),
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=wraplength,
        ).pack(fill=tk.X, pady=(0, 8))

        if src.error_text:
            tk.Label(
                self._inner,
                text=src.error_text,
                bg="#2b191d",
                fg="#fca5a5",
                font=("Consolas", 8),
                anchor=tk.W,
                justify=tk.LEFT,
                padx=8,
                pady=6,
                wraplength=max(300, self._tile_w * 4 + 24),
            ).pack(fill=tk.X, pady=(0, 10))

        # <h2> Timeline
        tk.Label(
            self._inner,
            text="Timeline",
            bg=CS_BG,
            fg=CS_ACCENT,
            font=("Segoe UI", 10, "bold"),
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(4, 8))

        events = card.get("events") or []
        if not events:
            tk.Label(
                self._inner,
                text="No speech or silence events recorded in this contact sheet.",
                bg=CS_BG,
                fg=CS_MUTED,
                font=("Segoe UI", 9),
                anchor=tk.W,
            ).pack(fill=tk.X, pady=8)
            return

        jobs: list[tuple[float, list[int | None]]] = []
        seen_ts: set[int] = set()

        for ev in events:
            kind = str(ev.get("kind") or "speech").lower()
            separator = tk.Frame(self._inner, bg=CS_SEPARATOR_BG, padx=9, pady=5)
            separator.pack(fill=tk.X, pady=(3, 2))
            tk.Label(
                separator,
                text=_format_event_title(card, ev),
                bg=CS_SEPARATOR_BG,
                fg=CS_ACCENT,
                font=("Segoe UI", 8, "bold"),
                anchor=tk.W,
                justify=tk.LEFT,
                wraplength=max(300, self._tile_w * 4),
            ).pack(fill=tk.X)

            for label, sample_times in _frame_groups_for_event(ev):
                pano_card = tk.Frame(
                    self._inner,
                    bg=CS_BG,
                    highlightthickness=1,
                    highlightbackground=CS_BORDER,
                )
                pano_card.pack(fill=tk.X, pady=(0, 8))

                tk.Label(
                    pano_card,
                    text=label if kind == "silence" else f"{label} · {sample_times[0]:.3f}",
                    bg=CS_CAPTION_BG,
                    fg=CS_ACCENT,
                    font=("Segoe UI", 9, "bold"),
                    anchor=tk.W,
                    padx=8,
                    pady=4,
                ).pack(fill=tk.X)

                yaws: list[int | None] = list(YAW_ANGLES) if is_360 else [None]
                visual_rows = _visual_rows_for_group(kind, is_360, sample_times)
                for time_row in visual_rows:
                    views_row = tk.Frame(pano_card, bg=CS_BG, padx=6, pady=6)
                    views_row.pack(fill=tk.X)
                    tw = self._tile_w if is_360 or kind == "silence" else min(520, self._tile_w * 3)
                    th = max(54, int(round(tw / TILE_ASPECT)))

                    if kind == "silence":
                        for time_idx, t_sec in enumerate(time_row):
                            col_idx = time_idx * len(yaws)
                            tk.Label(
                                views_row,
                                text=f"{t_sec:.3f}s",
                                bg=CS_BG,
                                fg=CS_MUTED,
                                font=("Segoe UI", 8),
                                anchor=tk.W,
                            ).grid(row=0, column=col_idx, columnspan=len(yaws), sticky=tk.W)

                    for time_idx, t_sec in enumerate(time_row):
                        for yaw_idx, yaw in enumerate(yaws):
                            col_idx = time_idx * len(yaws) + yaw_idx
                            tile = tk.Canvas(
                                views_row,
                                width=tw,
                                height=th,
                                bg=CS_TILE_BG,
                                highlightthickness=0,
                                bd=0,
                            )
                            tile.grid(
                                row=1 if kind == "silence" else 0,
                                column=col_idx,
                                padx=(0 if col_idx == 0 else 6, 0),
                                sticky="nsew",
                            )
                            views_row.columnconfigure(col_idx, weight=1)
                            if yaw is not None:
                                badge = f"yaw {yaw}°"
                                tile.create_rectangle(5, 5, 5 + len(badge) * 7 + 8, 22, fill=CS_BADGE_BG, outline="", tags="badge")
                                tile.create_text(9, 13, text=badge, anchor=tk.W, fill="#ffffff", font=("Segoe UI", 7, "bold"), tags="badge")
                            tile.create_text(tw // 2, th // 2, text="…", fill="#475569", font=("Segoe UI", 9), tags="placeholder")
                            self._tile_widgets[(round(t_sec, 3), yaw)] = (tile, tw, th)

                            ms_key = int(round(t_sec * 1000.0))
                            if ms_key not in seen_ts:
                                seen_ts.add(ms_key)
                                jobs.append((t_sec, yaws))

        self._canvas.yview_moveto(0.0)
        self._apply_cached_thumbnails(src)

        if start_loader and jobs:
            cur_gen = self._gen if gen is None else gen
            t = threading.Thread(
                target=self._load_thumbnails_worker,
                args=(cur_gen, src.file_path, clip_id, is_360, jobs),
                daemon=True,
            )
            t.start()

    def _apply_cached_thumbnails(self, src: SourceMediaItem) -> None:
        for (t_rounded, yaw), (canvas, tw, th) in list(self._tile_widgets.items()):
            ms = int(round(t_rounded * 1000.0))
            cached = self._thumb_cache.get((src.file_path, ms, yaw))
            if cached is not None:
                self._paint_tile(canvas, tw, th, cached, yaw)

    def _remember_thumb(self, key: tuple[str, int, int | None], img: Image.Image) -> None:
        self._thumb_cache[key] = img
        self._thumb_cache.move_to_end(key)
        while len(self._thumb_cache) > self._max_cache_items:
            self._thumb_cache.popitem(last=False)

    def _paint_tile(self, canvas: tk.Canvas, tw: int, th: int, img: Image.Image, yaw: int | None) -> None:
        if not canvas.winfo_exists():
            return
        resized = img.resize((tw, th), Image.Resampling.BILINEAR)
        photo = ImageTk.PhotoImage(resized)
        self._photo_refs.append(photo)
        canvas.delete("placeholder")
        canvas.delete("img")
        canvas.create_image(0, 0, image=photo, anchor=tk.NW, tags="img")
        canvas.tag_lower("img")
        if yaw is not None:
            canvas.tag_raise("badge")

    def _load_thumbnails_worker(
        self,
        gen: int,
        file_path: str,
        clip_id: str,
        is_360: bool,
        jobs: list[tuple[float, list[int | None]]],
    ) -> None:
        src_path = Path(file_path)
        clip: OsvClip | None = None
        video_clip: OsvVideoClip | None = None
        video_open_failed = False
        ffmpeg = find_ffmpeg() if not is_360 else None
        dll_path = self._get_dll_path()
        fps = 50.0

        try:
            for t_sec, yaws in jobs:
                if self._stop or gen != self._gen:
                    return
                ms = int(round(t_sec * 1000.0))
                t_rounded = round(t_sec, 3)

                for yaw in yaws:
                    if self._stop or gen != self._gen:
                        return
                    key = (file_path, ms, yaw)
                    if key in self._thumb_cache:
                        continue

                    img: Image.Image | None = None
                    # 1. Prefer pre-rendered ContactSheets/thumbnail/*.jpg if present on disk
                    existing = _find_existing_thumb(src_path, clip_id, t_sec, yaw)
                    if existing is not None:
                        try:
                            img = Image.open(existing).convert("RGB")
                        except Exception:
                            img = None

                    # 2. Otherwise render in-process with osvpy.dll (360 or flat MP4/MOV via HwAccel::Auto)
                    if img is None and is_360 and dll_path and Path(dll_path).is_file() and src_path.is_file():
                        try:
                            if clip is None:
                                lrf = src_path.with_suffix(".LRF")
                                media_in = str(lrf if lrf.is_file() else src_path)
                                clip = OsvClip(media_in, color="709", stab="horizon", device="auto", dll_path=Path(dll_path))
                                fps = float(getattr(clip.info, "fps", 50.0) or 50.0)
                            frame_idx = max(0, int(round(t_sec * fps)))
                            img = clip.render_image(frame_idx, 320, 180, yaw=float(yaw or 0), pitch=0.0, roll=0.0, fov=115.0)
                        except Exception:
                            img = None
                    elif img is None and not is_360 and src_path.is_file():
                        if not video_open_failed and dll_path and Path(dll_path).is_file():
                            try:
                                if video_clip is None:
                                    lrf = src_path.with_suffix(".LRF")
                                    media_in = str(lrf if lrf.is_file() else src_path)
                                    video_clip = OsvVideoClip(media_in, dll_path=Path(dll_path))
                                    fps = float(video_clip.info.fps or 30.0)
                                frame_idx = max(0, int(round(t_sec * fps)))
                                img = video_clip.read_image(frame_idx, 480, 270)
                            except Exception:
                                if video_clip is None:
                                    video_open_failed = True
                                img = None
                        if img is None and ffmpeg:
                            try:
                                img = _extract_ffmpeg_frame(ffmpeg, src_path, t_sec, 480, 270)
                            except Exception:
                                img = None

                    if img is not None:
                        self._remember_thumb(key, img)
                        self.after(
                            0,
                            lambda g=gen, tr=t_rounded, y=yaw, im=img: self._on_tile_ready(g, tr, y, im),
                        )

        finally:
            if clip is not None:
                try:
                    clip.close()
                except Exception:
                    pass
            if video_clip is not None:
                try:
                    video_clip.close()
                except Exception:
                    pass

    def _on_tile_ready(self, gen: int, t_rounded: float, yaw: int | None, img: Image.Image) -> None:
        if gen != self._gen:
            return
        entry = self._tile_widgets.get((t_rounded, yaw))
        if not entry:
            return
        canvas, tw, th = entry
        self._paint_tile(canvas, tw, th, img, yaw)
