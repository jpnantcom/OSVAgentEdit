from __future__ import annotations

from pathlib import Path
import threading
import tkinter as tk
from tkinter import ttk
from typing import Callable

from PIL import Image, ImageTk

from bootstrap_icons import BootstrapIconCache
from edl_model import EDLDocument, EDLSegment
from project_store import ProjectDocument
from ui_theme import FONTS, M3, TIMELINE_PALETTES, make_hairline

EDGE_HIT_PX = 7
MIN_SEG_DUR = 0.2
PAD_X = 18
TOP_CARD_WIDTH = 372
TOP_CARD_HEIGHT = 104
TOP_CARD_GAP = 10
TOP_RULER_HEIGHT = 24
MIN_TOP_CARD_WIDTH = 28
TOP_ZOOM_LEVELS: tuple[tuple[str, float, float], ...] = (
    ("1s", 1.0, 96.0),    # 96.0 px/s
    ("5s", 5.0, 96.0),    # 19.2 px/s
    ("15s", 15.0, 96.0),  # 6.4 px/s (default)
    ("30s", 30.0, 96.0),  # 3.2 px/s
    ("1m", 60.0, 96.0),   # 1.6 px/s
)
TOP_EDGE_BTN_W = 20
TOP_REMOVE_BTN_SIZE = 20
TOP_THUMB_SIZE = (76, 44)
EDL_PIXELS_PER_SECOND = 48.0

BOT_WIDTH_SHORT = 156
BOT_WIDTH_MID = 248
BOT_WIDTH_WIDE = 340
BOT_CARD_GAP = 8
BOT_CARD_HEIGHT = 158
SEC_THUMB_SIZE = (96, 54)
SEC_THUMB_GAP = 6
SEC_ICON_BTN_SIZE = 20
EXCLUDED_COLLAPSE_THRESHOLD = 4
EXCLUDED_COLLAPSED_CARD_WIDTH = 168


def _format_ruler_time(sec: float) -> str:
    total = max(0, int(round(float(sec))))
    if total < 60:
        return f"{total}s"
    if total < 3600:
        m, s = divmod(total, 60)
        return f"{m}:{s:02d}"
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def _compute_section_buckets(segments: list[EDLSegment]) -> list[tuple[int, int, tuple[float, ...]]]:
    """Group section durations into 3 relative buckets inside a clip group:
    0 (short) -> BOT_WIDTH_SHORT, 1 thumb @ 50%
    1 (mid)   -> BOT_WIDTH_MID,   2 thumbs @ 0%, 90%
    2 (wide)  -> BOT_WIDTH_WIDE,  3 thumbs @ 0%, 50%, 90%
    """
    if not segments:
        return []
    durs = [max(0.0, float(s.duration_sec)) for s in segments]
    min_d = min(durs)
    max_d = max(durs)
    span = max_d - min_d
    out: list[tuple[int, int, tuple[float, ...]]] = []
    for d in durs:
        if span < 1e-3:
            bucket = 1
        else:
            ratio = (d - min_d) / span
            if ratio < (1.0 / 3.0):
                bucket = 0
            elif ratio < (2.0 / 3.0):
                bucket = 1
            else:
                bucket = 2
        if bucket == 0:
            out.append((0, BOT_WIDTH_SHORT, (0.50,)))
        elif bucket == 1:
            out.append((1, BOT_WIDTH_MID, (0.00, 0.90)))
        else:
            out.append((2, BOT_WIDTH_WIDE, (0.00, 0.50, 0.90)))
    return out


class DualTrackTimeline(tk.Frame):
    """Two-track Material 3 timeline:
    Top track    - Storyline Groups (1 card per group; shows clips & analysis; click to inspect, drag to reorder).
    Bottom track - Group EDL Sections (3 relative width buckets, thumbnails, dialog, wrapped reason, selected-only icon button).
    """

    def __init__(
        self,
        parent: tk.Widget,
        get_project: Callable[[], ProjectDocument],
        get_thumbnail: Callable[[str], Image.Image | None],
        on_select_edl: Callable[[int], None],
        on_reorder_edl: Callable[[int, int], None],
        on_select_section: Callable[[int, int, float | None], None],
        on_seek: Callable[[float], None],
        on_segment_trimmed: Callable[[int, int], None],
        on_toggle_section_included: Callable[[int, int], None] | None = None,
        on_remove_edl: Callable[[int], None] | None = None,
        get_dll_path: Callable[[], str | None] | None = None,
        show_edl_view: bool = False,
        stab_var: tk.StringVar | None = None,
        on_stab_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, bg=M3["surface"])
        self._get_project = get_project
        self._get_thumbnail = get_thumbnail
        self._on_select_edl = on_select_edl
        self._on_reorder_edl = on_reorder_edl
        self._on_select_section = on_select_section
        self._on_seek = on_seek
        self._on_segment_trimmed = on_segment_trimmed
        self._on_toggle_section_included = on_toggle_section_included
        self._on_remove_edl = on_remove_edl
        self._get_dll_path = get_dll_path
        self._show_edl_view = show_edl_view
        self._stab_var = stab_var
        self._on_stab_changed = on_stab_changed
        self._stab_cb: ttk.Combobox | None = None

        self._blocked = False
        self._reframing_group_id: str | None = None
        self._reframing_segment_id: str | None = None
        self._shimmer_phase: float = 0.0
        self._selected_edl_idx = -1
        self._selected_sec_idx = -1
        self._playhead_sec = 0.0

        # Top track geometry, action buttons & drag-reorder state
        self._top_boxes: list[tuple[float, float, int]] = []  # (x0, x1, edl_idx)
        self._top_remove_btns: list[tuple[float, float, float, float, int]] = []
        self._top_move_left_btns: list[tuple[float, float, float, float, int]] = []
        self._top_move_right_btns: list[tuple[float, float, float, float, int]] = []
        self._hovered_top_btn: tuple[str, int] | None = None
        self._top_photo_cache: dict[str, ImageTk.PhotoImage] = {}
        self._drag_edl_idx: int | None = None
        self._drag_edl_start_x = 0.0
        self._drag_edl_moved = False
        self._drop_insert_idx: int | None = None
        self._top_zoom_idx: int = 2  # default: "15s" (15s, 30s, 45s, 1:00...)
        self._zoom_btns: list[tk.Label] = []
        self._scrubbing_top_ruler: bool = False

        # Bottom track geometry, icon toggle hitbox & async section thumbnail cache
        self._bot_boxes: list[tuple[float, float, int, float, float]] = []  # (x0, x1, sec_idx, start_in_edl, end_in_edl)
        self._toggle_btns: list[tuple[float, float, float, float, int]] = []  # (bx0, by0, bx1, by1, sec_idx)
        self._expand_btns: list[tuple[float, float, float, float, tuple[str, tuple[str, ...]]]] = []
        self._expanded_excluded_runs: set[tuple[str, tuple[str, ...]]] = set()
        self._bot_px_per_sec = EDL_PIXELS_PER_SECOND
        self._sec_thumb_cache: dict[tuple, ImageTk.PhotoImage] = {}
        self._sec_thumb_pending: set[tuple] = set()
        self._sec_thumb_gen: int = 0

        self._build_ui()
        self._icon_cache = BootstrapIconCache(self._top_canvas)

    def _build_ui(self) -> None:
        # Top track header
        top_hdr = tk.Frame(self, bg=M3["surface_low"], padx=14, pady=3)
        top_hdr.pack(fill=tk.X)
        tk.Label(
            top_hdr,
            text="STORYLINE GROUPS",
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7, "bold"),
        ).pack(side=tk.LEFT)

        zoom_bar = tk.Frame(top_hdr, bg=M3["surface_low"])
        zoom_bar.pack(side=tk.LEFT, padx=(12, 0))
        tk.Label(
            zoom_bar,
            text="Zoom:",
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7),
        ).pack(side=tk.LEFT, padx=(0, 4))
        self._zoom_btns.clear()
        for z_idx, (z_lbl, _t_sec, _t_px) in enumerate(TOP_ZOOM_LEVELS):
            active = z_idx == self._top_zoom_idx
            btn = tk.Label(
                zoom_bar,
                text=z_lbl,
                bg=M3["primary_container"] if active else M3["surface_container"],
                fg=M3["primary"] if active else M3["on_surface_muted"],
                font=("Segoe UI", 7, "bold"),
                padx=6,
                pady=1,
                cursor="hand2",
            )
            btn.pack(side=tk.LEFT, padx=1)
            btn.bind("<Button-1>", lambda _e, i=z_idx: self._set_top_zoom(i))
            self._zoom_btns.append(btn)

        self._top_hint_var = tk.StringVar(value="Drag time scale to scrub  ·  Click/drag group to select or reorder")
        tk.Label(
            top_hdr,
            textvariable=self._top_hint_var,
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7),
        ).pack(side=tk.RIGHT)

        self._top_canvas = tk.Canvas(
            self,
            height=TOP_RULER_HEIGHT + TOP_CARD_HEIGHT + 14,
            bg=M3["surface"],
            highlightthickness=0,
            bd=0,
        )
        self._top_scroll = ttk.Scrollbar(
            self,
            orient=tk.HORIZONTAL,
            style="M3.Horizontal.TScrollbar",
            command=self._top_canvas.xview,
        )
        self._top_canvas.configure(xscrollcommand=self._top_scroll.set)
        self._top_canvas.pack(fill=tk.BOTH, expand=True)
        self._top_scroll.pack(fill=tk.X)
        self._top_canvas.bind("<Configure>", lambda _e: self.redraw())
        self._top_canvas.bind("<Motion>", self._on_top_hover)
        self._top_canvas.bind("<Leave>", self._on_top_leave)
        self._top_canvas.bind("<ButtonPress-1>", self._on_top_press)
        self._top_canvas.bind("<B1-Motion>", self._on_top_drag)
        self._top_canvas.bind("<ButtonRelease-1>", self._on_top_release)

        if self._show_edl_view:
            make_hairline(self, "h").pack(fill=tk.X)

            bot_hdr = tk.Frame(self, bg=M3["surface_low"], padx=14, pady=3)
            bot_hdr.pack(fill=tk.X)
            self._bot_title_var = tk.StringVar(value="GROUP EDL SECTIONS")
            tk.Label(
                bot_hdr,
                textvariable=self._bot_title_var,
                bg=M3["surface_low"],
                fg=M3["on_surface_dim"],
                font=("Segoe UI", 7, "bold"),
            ).pack(side=tk.LEFT)
            if self._stab_var is not None:
                stab_box = tk.Frame(bot_hdr, bg=M3["surface_low"])
                stab_box.pack(side=tk.LEFT, padx=(14, 0))
                tk.Label(
                    stab_box,
                    text="STAB:",
                    bg=M3["surface_low"],
                    fg=M3["on_surface_dim"],
                    font=("Segoe UI", 7, "bold"),
                ).pack(side=tk.LEFT, padx=(0, 4))
                self._stab_cb = ttk.Combobox(
                    stab_box,
                    textvariable=self._stab_var,
                    values=("off", "horizon", "full", "smooth", "smooth-horizon"),
                    width=13,
                    state="readonly",
                    style="M3.TCombobox",
                )
                self._stab_cb.pack(side=tk.LEFT)
                if self._on_stab_changed is not None:
                    self._stab_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_stab_changed())
            self._bot_hint_var = tk.StringVar(value="Click a group above to view its EDL sections")
            tk.Label(
                bot_hdr,
                textvariable=self._bot_hint_var,
                bg=M3["surface_low"],
                fg=M3["on_surface_dim"],
                font=("Segoe UI", 7),
            ).pack(side=tk.RIGHT)

            self._bot_canvas = tk.Canvas(self, height=BOT_CARD_HEIGHT + 18, bg=M3["surface"], highlightthickness=0, bd=0)
            self._bot_scroll = ttk.Scrollbar(
                self,
                orient=tk.HORIZONTAL,
                style="M3.Horizontal.TScrollbar",
                command=self._bot_canvas.xview,
            )
            self._bot_canvas.configure(xscrollcommand=self._bot_scroll.set)
            self._bot_canvas.pack(fill=tk.BOTH, expand=True)
            self._bot_scroll.pack(fill=tk.X)
            self._bot_canvas.bind("<Configure>", lambda _e: self.redraw())
            self._bot_canvas.bind("<Motion>", self._on_bot_hover)
            self._bot_canvas.bind("<ButtonPress-1>", self._on_bot_press)
            self._bot_canvas.bind("<B1-Motion>", self._on_bot_drag)
            self._bot_canvas.bind("<ButtonRelease-1>", self._on_bot_release)

    def set_state(
        self,
        *,
        blocked: bool,
        selected_edl_idx: int,
        selected_sec_idx: int,
        playhead_sec: float,
        reframing_group_id: str | None = None,
        reframing_segment_id: str | None = None,
    ) -> None:
        if self._show_edl_view and selected_edl_idx != self._selected_edl_idx:
            self._bot_canvas.xview_moveto(0.0)
            self._sec_thumb_gen += 1
            self._sec_thumb_pending.clear()
        self._blocked = blocked
        self._reframing_group_id = reframing_group_id
        self._reframing_segment_id = reframing_segment_id
        self._top_hint_var.set(
            "Locked during analysis" if blocked else ("AI is Reframing…" if reframing_group_id else "Click group to view EDL sections  ·  Drag to reorder")
        )
        self._selected_edl_idx = selected_edl_idx
        self._selected_sec_idx = selected_sec_idx
        self._playhead_sec = playhead_sec
        self.redraw()

    def set_shimmer_phase(self, phase: float) -> None:
        self._shimmer_phase = phase % 1.0
        if self._show_edl_view:
            self._draw_bottom()

    def redraw(self) -> None:
        self._draw_top()
        if self._show_edl_view:
            self._draw_bottom()

    def _source_duration_for(self, seg: EDLSegment) -> float | None:
        proj = self._get_project()
        if not seg.source_path:
            return None
        try:
            target = str(Path(seg.source_path).resolve()).lower()
        except Exception:
            target = seg.source_path.lower()
        for src in proj.sources:
            try:
                cand = str(Path(src.file_path).resolve()).lower()
            except Exception:
                cand = src.file_path.lower()
            if cand == target and src.duration_sec and src.duration_sec > 0:
                return float(src.duration_sec)
        return None

    def _edl_global_offset(self, target_edl_idx: int) -> float:
        offset = 0.0
        for idx, doc in enumerate(self._get_project().edls):
            if idx == target_edl_idx:
                return offset
            offset += doc.total_duration_sec
        return 0.0

    # ==================================================================
    # TOP TRACK — Time-Scaled Storyline Groups + Ruler + Playhead
    # ==================================================================
    def _top_px_per_sec(self) -> float:
        _lbl, tick_sec, tick_px = TOP_ZOOM_LEVELS[self._top_zoom_idx]
        return tick_px / tick_sec

    def _set_top_zoom(self, zoom_idx: int) -> None:
        idx = max(0, min(len(TOP_ZOOM_LEVELS) - 1, int(zoom_idx)))
        if idx == self._top_zoom_idx:
            return
        self._top_zoom_idx = idx
        self._update_zoom_buttons()
        self._draw_top()

    def _update_zoom_buttons(self) -> None:
        for idx, btn in enumerate(self._zoom_btns):
            active = idx == self._top_zoom_idx
            btn.configure(
                bg=M3["primary_container"] if active else M3["surface_container"],
                fg=M3["primary"] if active else M3["on_surface_muted"],
            )

    def _draw_top(self) -> None:
        c = self._top_canvas
        c.delete("all")
        self._top_boxes.clear()
        self._top_remove_btns.clear()
        self._top_move_left_btns.clear()
        self._top_move_right_btns.clear()
        w, h = max(1, c.winfo_width()), max(1, c.winfo_height())

        proj = self._get_project()
        _lbl, tick_sec, tick_px = TOP_ZOOM_LEVELS[self._top_zoom_idx]
        px_per_sec = tick_px / tick_sec

        # Ruler background strip
        total_dur = sum(max(0.0, doc.total_duration_sec) for doc in proj.edls)
        card_spans: list[tuple[float, float, float, int, EDLDocument]] = []
        cursor_x = float(PAD_X)
        cursor_sec = 0.0
        for edl_idx, doc in enumerate(proj.edls):
            dur = max(0.0, doc.total_duration_sec)
            if dur <= 0.0:
                raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
                est = float(raw_doc.get("estimated_duration_sec") or 0.0)
                vis_w = max(MIN_TOP_CARD_WIDTH, est * px_per_sec)
            else:
                vis_w = max(MIN_TOP_CARD_WIDTH, dur * px_per_sec)
            x0 = cursor_x
            x1 = x0 + vis_w
            card_spans.append((x0, x1, dur, edl_idx, doc))
            cursor_x = x1
            cursor_sec += dur

        min_ruler_sec = max(total_dur, (max(w, 1) - PAD_X * 2) / max(1e-6, px_per_sec))
        content_w = max(w, int(cursor_x + PAD_X), int(PAD_X * 2 + min_ruler_sec * px_per_sec))
        c.configure(scrollregion=(0, 0, content_w, h))

        # Draw top time-scale ruler
        c.create_rectangle(0, 0, content_w, TOP_RULER_HEIGHT, fill=M3["surface_low"], outline="")
        c.create_line(0, TOP_RULER_HEIGHT, content_w, TOP_RULER_HEIGHT, fill=M3["outline_variant"], width=1)
        max_tick_sec = (content_w - PAD_X) / max(1e-6, px_per_sec)
        minor_div = 5 if tick_sec in (5.0, 15.0) else (6 if tick_sec == 60.0 else (3 if tick_sec == 30.0 else 2))
        minor_step = tick_sec / minor_div
        tick_idx = 0
        while True:
            t_major = tick_idx * tick_sec
            if t_major > max_tick_sec + 1e-6:
                break
            tx = PAD_X + t_major * px_per_sec
            c.create_line(tx, TOP_RULER_HEIGHT - 8, tx, TOP_RULER_HEIGHT, fill=M3["outline"], width=1)
            c.create_text(
                tx + 3, TOP_RULER_HEIGHT - 10,
                text=_format_ruler_time(t_major),
                anchor=tk.SW,
                fill=M3["on_surface_muted"],
                font=("Segoe UI", 7),
            )
            for m in range(1, minor_div):
                t_min = t_major + m * minor_step
                if t_min > max_tick_sec + 1e-6:
                    break
                mx = PAD_X + t_min * px_per_sec
                c.create_line(mx, TOP_RULER_HEIGHT - 4, mx, TOP_RULER_HEIGHT, fill=M3["outline_variant"], width=1)
            tick_idx += 1

        if not proj.edls:
            c.create_text(
                w // 2,
                TOP_RULER_HEIGHT + (h - TOP_RULER_HEIGHT) // 2,
                text="Timeline locked while analysis runs…" if self._blocked else "No groups on timeline yet.",
                fill=M3["on_surface_muted"] if self._blocked else M3["on_surface_dim"],
                font=FONTS["caption"],
            )
            return

        y0 = TOP_RULER_HEIGHT + 6
        y1 = y0 + TOP_CARD_HEIGHT
        total_edls = len(proj.edls)

        for x0, x1, _dur, edl_idx, doc in card_spans:
            card_w = x1 - x0
            self._top_boxes.append((x0, x1, edl_idx))

            color = TIMELINE_PALETTES[edl_idx % len(TIMELINE_PALETTES)][0]
            raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
            sl_meta = raw_doc.get("storyline") if isinstance(raw_doc.get("storyline"), dict) else {}
            is_draft = doc.schema_kind == "storyline_clip" and not doc.segments
            is_group_judging = doc.schema_kind == "storyline_group_edl" and str(raw_doc.get("status") or "") == "judging"
            is_group_error = doc.schema_kind == "storyline_group_edl" and str(raw_doc.get("status") or "") == "error"
            sl_status = str(sl_meta.get("status") or "pending_edl") if is_draft else ""
            if is_draft:
                if sl_status == "generating_edl":
                    color = M3["warning"]
                elif sl_status == "error":
                    color = M3["error"]
                else:
                    color = M3["primary"]
            elif is_group_judging:
                color = M3["warning"]
            elif is_group_error:
                color = M3["error"]

            is_sel = edl_idx == self._selected_edl_idx
            is_dragging = self._drag_edl_moved and edl_idx == self._drag_edl_idx
            fill = M3["surface_highest"] if is_dragging else M3["surface_low"]
            outline = M3["primary"] if is_sel else M3["outline_variant"]
            draw_x1 = max(x0 + 4, x1 - 1)
            c.create_rectangle(
                x0, y0, draw_x1, y1,
                fill=fill,
                outline=outline,
                width=2 if is_sel else 1,
            )
            c.create_rectangle(x0 + 1, y0 + 1, max(x0 + 2, draw_x1 - 1), y0 + 3, fill=color, outline=color)

            show_arrows = card_w >= 140
            show_remove = card_w >= 52
            inner_x0 = x0 + (TOP_EDGE_BTN_W + 6 if show_arrows else 6)
            inner_x1 = draw_x1 - (TOP_EDGE_BTN_W + 6 if show_arrows else (TOP_REMOVE_BTN_SIZE + 6 if show_remove else 6))
            arrow_y0 = y0 + TOP_REMOVE_BTN_SIZE + 9
            arrow_y1 = y1 - 3

            if show_arrows:
                # Left edge: move before previous group
                can_left = (not self._blocked) and (edl_idx > 0)
                lx0, lx1 = x0 + 2, x0 + TOP_EDGE_BTN_W + 1
                left_hovered = can_left and self._hovered_top_btn == ("left", edl_idx)
                c.create_rectangle(
                    lx0, arrow_y0, lx1, arrow_y1,
                    fill=M3["surface_highest"] if left_hovered else M3["surface_container"],
                    outline=M3["primary"] if left_hovered else M3["outline_variant"],
                    width=1,
                )
                left_color = M3["primary"] if left_hovered else (M3["on_surface"] if can_left else M3["outline_variant"])
                left_icon = self._icon_cache.get("chevron-left", size=12, color=left_color)
                c.create_image((lx0 + lx1) / 2, (arrow_y0 + arrow_y1) / 2, image=left_icon, anchor=tk.CENTER)
                self._top_move_left_btns.append((lx0, arrow_y0, lx1, arrow_y1, edl_idx))

                # Right edge: move after next group
                can_right = (not self._blocked) and (edl_idx < total_edls - 1)
                rx0, rx1 = draw_x1 - TOP_EDGE_BTN_W - 1, draw_x1 - 2
                right_hovered = can_right and self._hovered_top_btn == ("right", edl_idx)
                c.create_rectangle(
                    rx0, arrow_y0, rx1, arrow_y1,
                    fill=M3["surface_highest"] if right_hovered else M3["surface_container"],
                    outline=M3["primary"] if right_hovered else M3["outline_variant"],
                    width=1,
                )
                right_color = M3["primary"] if right_hovered else (M3["on_surface"] if can_right else M3["outline_variant"])
                right_icon = self._icon_cache.get("chevron-right", size=12, color=right_color)
                c.create_image((rx0 + rx1) / 2, (arrow_y0 + arrow_y1) / 2, image=right_icon, anchor=tk.CENTER)
                self._top_move_right_btns.append((rx0, arrow_y0, rx1, arrow_y1, edl_idx))

            if show_remove:
                # Top-right corner: remove group from timeline
                can_remove = (not self._blocked) and (self._on_remove_edl is not None)
                rm_x0 = draw_x1 - TOP_REMOVE_BTN_SIZE - 3
                rm_y0 = y0 + 5
                rm_x1 = draw_x1 - 3
                rm_y1 = rm_y0 + TOP_REMOVE_BTN_SIZE
                rm_hovered = can_remove and self._hovered_top_btn == ("remove", edl_idx)
                c.create_rectangle(
                    rm_x0, rm_y0, rm_x1, rm_y1,
                    fill=M3["error_container"] if rm_hovered else M3["surface_container"],
                    outline=M3["error"] if rm_hovered else M3["outline_variant"],
                    width=1,
                )
                rm_color = M3["error"] if rm_hovered else (M3["on_surface_muted"] if can_remove else M3["outline_variant"])
                rm_icon = self._icon_cache.get("x-lg", size=10, color=rm_color)
                c.create_image((rm_x0 + rm_x1) / 2, (rm_y0 + rm_y1) / 2, image=rm_icon, anchor=tk.CENTER)
                self._top_remove_btns.append((rm_x0, rm_y0, rm_x1, rm_y1, edl_idx))

            avail_w = max(0.0, inner_x1 - inner_x0)
            show_thumb = card_w >= 170
            label = doc.name or (doc.path.stem if doc.path else f"Group {edl_idx + 1}")
            text_x = inner_x0 + (TOP_THUMB_SIZE[0] + 8 if show_thumb else 0)
            first_source = next((seg.source_path for seg in doc.segments if seg.source_path), "")
            if not first_source:
                first_source = str(raw_doc.get("source_path") or "")

            if show_thumb:
                thumbnail = self._get_thumbnail(first_source) if first_source else None
                if thumbnail is None:
                    thumb_x0, thumb_y0 = inner_x0, y0 + 9
                    thumb_x1, thumb_y1 = thumb_x0 + TOP_THUMB_SIZE[0], thumb_y0 + TOP_THUMB_SIZE[1]
                    c.create_rectangle(thumb_x0, thumb_y0, thumb_x1, thumb_y1, fill=M3["surface_highest"], outline=M3["outline_variant"])
                    media_label = "GRP" if doc.schema_kind == "storyline_group_edl" else (Path(first_source).suffix.upper().lstrip(".") if first_source else "EDL")
                    c.create_text((thumb_x0 + thumb_x1) / 2, (thumb_y0 + thumb_y1) / 2, text=media_label or "MEDIA", fill=M3["on_surface_muted"], font=FONTS["caption"])
                else:
                    photo = self._top_photo_cache.get(first_source.lower())
                    if photo is None:
                        fitted = thumbnail.convert("RGB").resize(TOP_THUMB_SIZE, Image.Resampling.BILINEAR)
                        photo = ImageTk.PhotoImage(fitted, master=c)
                        self._top_photo_cache[first_source.lower()] = photo
                    c.create_image(inner_x0, y0 + 9, image=photo, anchor=tk.NW)

            if card_w >= 64:
                inc_n = sum(1 for s in doc.segments if not (isinstance(s.raw, dict) and s.raw.get("included") is False))
                tot_n = len(doc.segments)
                if is_draft:
                    role = str(sl_meta.get("story_role") or "clip").upper()
                    est_dur = float(raw_doc.get("estimated_duration_sec") or 0.0)
                    if sl_status == "generating_edl":
                        subtitle = f"{role} · Generating…"
                    elif sl_status == "error":
                        subtitle = f"{role} · EDL error"
                    else:
                        subtitle = f"{role} · Draft (~{est_dur:.0f}s)"
                elif is_group_judging:
                    subtitle = "Judging sections…" if tot_n == 0 else f"{doc.total_duration_sec:.1f}s · {inc_n}/{tot_n} kept…"
                elif is_group_error:
                    subtitle = f"{doc.total_duration_sec:.1f}s · {inc_n}/{tot_n} kept · Error"
                elif doc.schema_kind == "storyline_group_edl":
                    subtitle = f"{doc.total_duration_sec:.1f}s · {inc_n}/{tot_n} kept"
                else:
                    subtitle = f"{doc.total_duration_sec:.1f}s · {tot_n} section(s)"

                text_avail = max(24.0, (draw_x1 - (TOP_REMOVE_BTN_SIZE + 8 if show_remove else 6)) - text_x)
                max_chars = max(4, int(text_avail / 6.2))
                disp_label = label if len(label) <= max_chars else f"{label[:max(1, max_chars - 1)]}…"
                c.create_text(
                    text_x, y0 + 18,
                    text=disp_label,
                    anchor=tk.W,
                    fill=M3["on_surface"],
                    font=FONTS["label"],
                )
                sub_chars = max(4, int(text_avail / 5.6))
                disp_sub = subtitle if len(subtitle) <= sub_chars else f"{subtitle[:max(1, sub_chars - 1)]}…"
                c.create_text(
                    text_x, y0 + 38,
                    text=disp_sub,
                    anchor=tk.W,
                    fill=M3["warning"] if is_group_judging else (M3["error"] if is_group_error else M3["on_surface_muted"]),
                    font=FONTS["mono_sm"],
                )

            if avail_w >= 110:
                # Group clips list
                raw_clips = raw_doc.get("clips")
                clip_names: list[str] = []
                if isinstance(raw_clips, list):
                    for ce in raw_clips:
                        if isinstance(ce, dict):
                            cname = str(ce.get("clip_id") or ce.get("filename") or "").strip()
                            if cname and cname not in clip_names:
                                clip_names.append(cname)
                        elif isinstance(ce, str) and ce.strip() and ce.strip() not in clip_names:
                            clip_names.append(ce.strip())
                if not clip_names:
                    for seg in doc.segments:
                        cname = str(seg.clip_id or (Path(seg.source_path).stem if seg.source_path else "")).strip()
                        if cname and cname not in clip_names:
                            clip_names.append(cname)
                clips_text = f"Clips ({len(clip_names)}): {', '.join(clip_names)}" if clip_names else "Clips: (none)"
                clip_chars = max(8, int(avail_w / 5.6))
                if len(clips_text) > clip_chars:
                    clips_text = clips_text[:max(1, clip_chars - 1)] + "…"
                c.create_text(
                    inner_x0, y0 + 61,
                    text=clips_text,
                    anchor=tk.W,
                    fill=M3["primary"],
                    font=("Segoe UI", 7, "bold"),
                )

                # Group analysis / storyline text
                analysis_text = str(raw_doc.get("storyline") or "").strip().replace("\n", " ")
                if not analysis_text:
                    analysis_text = "Drafting group analysis…" if is_group_judging else "No group analysis yet."
                an_chars = max(12, int(avail_w / 4.2))
                if len(analysis_text) > an_chars:
                    analysis_text = analysis_text[:max(1, an_chars - 1)] + "…"
                c.create_text(
                    inner_x0, y0 + 73,
                    text=analysis_text,
                    anchor=tk.NW,
                    fill=M3["on_surface_muted"],
                    font=("Segoe UI", 7),
                    width=max(60, int(avail_w)),
                    justify=tk.LEFT,
                )

        # Playhead indicator across top ruler and storyline group cards
        if total_dur > 0:
            clamped_ph = max(0.0, min(total_dur, float(self._playhead_sec)))
            ph_x = PAD_X + clamped_ph * px_per_sec
            c.create_line(ph_x, 2, ph_x, y1 + 4, fill=M3["playhead"], width=2)
            c.create_polygon(ph_x - 6, 2, ph_x + 6, 2, ph_x, 11, fill=M3["playhead"], outline=M3["playhead"])

        # Drop indicator bar while dragging to reorder
        if self._drag_edl_moved and self._drop_insert_idx is not None:
            proj_len = len(proj.edls)
            if self._drop_insert_idx >= proj_len:
                ix = self._top_boxes[-1][1] + 2
            else:
                ix = self._top_boxes[self._drop_insert_idx][0]
            c.create_line(ix, TOP_RULER_HEIGHT + 2, ix, y1 + 2, fill=M3["primary_hover"], width=3)

    def _hit_top_btn(self, x: float, y: float) -> tuple[str, int] | None:
        for bx0, by0, bx1, by1, edl_idx in self._top_remove_btns:
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                return ("remove", edl_idx)
        for bx0, by0, bx1, by1, edl_idx in self._top_move_left_btns:
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                return ("left", edl_idx)
        for bx0, by0, bx1, by1, edl_idx in self._top_move_right_btns:
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                return ("right", edl_idx)
        return None

    def _seek_top_ruler(self, x: float) -> None:
        proj = self._get_project()
        total_dur = sum(max(0.0, doc.total_duration_sec) for doc in proj.edls)
        if total_dur <= 0:
            return
        px_per_sec = self._top_px_per_sec()
        target_sec = max(0.0, min(total_dur, (x - PAD_X) / max(1e-6, px_per_sec)))
        self._on_seek(target_sec)

    def _on_top_hover(self, event: tk.Event) -> None:
        if self._blocked or self._drag_edl_moved or self._scrubbing_top_ruler:
            return
        px = self._top_canvas.canvasx(event.x)
        py = self._top_canvas.canvasy(event.y)
        if py <= TOP_RULER_HEIGHT:
            if self._hovered_top_btn is not None:
                self._hovered_top_btn = None
                self._draw_top()
            self._top_canvas.configure(cursor="sb_h_double_arrow")
            return
        hit = self._hit_top_btn(px, py)
        total = len(self._get_project().edls)
        if hit is not None:
            kind, idx = hit
            enabled = (
                (kind == "remove" and self._on_remove_edl is not None)
                or (kind == "left" and idx > 0)
                or (kind == "right" and idx < total - 1)
            )
            if not enabled:
                hit = None
        if hit != self._hovered_top_btn:
            self._hovered_top_btn = hit
            self._top_canvas.configure(cursor="hand2" if hit is not None else "arrow")
            self._draw_top()

    def _on_top_leave(self, _event: tk.Event) -> None:
        if self._hovered_top_btn is not None:
            self._hovered_top_btn = None
            if not self._drag_edl_moved and not self._scrubbing_top_ruler:
                self._top_canvas.configure(cursor="arrow")
            self._draw_top()

    def _hit_top_edl(self, x: float) -> int | None:
        for x0, x1, edl_idx in self._top_boxes:
            if x0 <= x <= x1:
                return edl_idx
        return None

    def _on_top_press(self, event: tk.Event) -> None:
        if self._blocked:
            return
        pointer_x = self._top_canvas.canvasx(event.x)
        pointer_y = self._top_canvas.canvasy(event.y)

        # Playhead scrubbing is allowed ONLY on the top time-scale ruler
        if pointer_y <= TOP_RULER_HEIGHT:
            self._scrubbing_top_ruler = True
            self._top_canvas.configure(cursor="sb_h_double_arrow")
            self._seek_top_ruler(pointer_x)
            return

        btn_hit = self._hit_top_btn(pointer_x, pointer_y)
        if btn_hit is not None:
            kind, edl_idx = btn_hit
            total = len(self._get_project().edls)
            if kind == "remove":
                if self._on_remove_edl is not None:
                    self._on_remove_edl(edl_idx)
                return
            if kind == "left":
                if edl_idx > 0:
                    self._on_reorder_edl(edl_idx, edl_idx - 1)
                return
            if kind == "right":
                if edl_idx < total - 1:
                    self._on_reorder_edl(edl_idx, edl_idx + 1)
                return

        idx = self._hit_top_edl(pointer_x)
        if idx is None:
            return
        self._drag_edl_idx = idx
        self._drag_edl_start_x = pointer_x
        self._drag_edl_moved = False
        self._drop_insert_idx = None

    def _on_top_drag(self, event: tk.Event) -> None:
        if self._blocked:
            return
        pointer_x = self._top_canvas.canvasx(event.x)
        if self._scrubbing_top_ruler:
            self._seek_top_ruler(pointer_x)
            return
        if self._drag_edl_idx is None:
            return
        if abs(pointer_x - self._drag_edl_start_x) > 8:
            self._drag_edl_moved = True
            self._top_canvas.configure(cursor="fleur")
        if not self._drag_edl_moved:
            return
        # Find nearest slot by comparing pointer x to clip midpoints
        insert_idx = len(self._top_boxes)
        for slot, (x0, x1, _edl_idx) in enumerate(self._top_boxes):
            if pointer_x < (x0 + x1) / 2.0:
                insert_idx = slot
                break
        self._drop_insert_idx = insert_idx
        self._draw_top()

    def _on_top_release(self, _event: tk.Event) -> None:
        self._top_canvas.configure(cursor="arrow")
        if self._scrubbing_top_ruler:
            self._scrubbing_top_ruler = False
            return
        if self._blocked or self._drag_edl_idx is None:
            return
        from_idx = self._drag_edl_idx
        moved = self._drag_edl_moved
        drop_idx = self._drop_insert_idx
        self._drag_edl_idx = None
        self._drag_edl_moved = False
        self._drop_insert_idx = None

        if moved and drop_idx is not None:
            target = drop_idx if drop_idx <= from_idx else drop_idx - 1
            if target != from_idx:
                self._on_reorder_edl(from_idx, target)
                return
            self._draw_top()
            return

        # Plain click selects the timeline item.
        self._on_select_edl(from_idx)

    # ==================================================================
    # BOTTOM TRACK — EDL View (slices + keyframes + Include/Exclude)
    # ==================================================================
    def _draw_bottom(self) -> None:
        c = self._bot_canvas
        c.delete("all")
        self._bot_boxes.clear()
        self._toggle_btns.clear()
        self._expand_btns.clear()
        w, h = max(1, c.winfo_width()), max(1, c.winfo_height())

        proj = self._get_project()
        self._bot_hint_var.set("Locked during analysis" if self._blocked else "Click a group above to view its EDL sections")
        if not (0 <= self._selected_edl_idx < len(proj.edls)):
            self._bot_title_var.set("GROUP EDL SECTIONS")
            c.configure(scrollregion=(0, 0, w, h))
            c.create_text(
                w // 2,
                h // 2,
                text="Timeline locked while analysis runs…" if self._blocked else "Click a group above to view its EDL sections",
                fill=M3["on_surface_muted"] if self._blocked else M3["on_surface_dim"],
                font=FONTS["caption"],
            )
            return

        doc: EDLDocument = proj.edls[self._selected_edl_idx]
        raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
        total = doc.total_duration_sec
        inc_n = sum(1 for s in doc.segments if not (isinstance(s.raw, dict) and s.raw.get("included") is False))
        name = doc.name or (doc.path.stem if doc.path else f"Group {self._selected_edl_idx + 1}")
        self._bot_title_var.set(f"GROUP EDL · {name}  ({total:.1f}s · {inc_n}/{len(doc.segments)} kept)")
        is_reframe_busy = self._reframing_group_id is not None or self._reframing_segment_id is not None
        self._bot_hint_var.set(
            "Locked during analysis" if self._blocked else (
                "AI is Reframing… (scrub other sections)" if is_reframe_busy
                else "Click section to preview  ·  Click Include/Exclude pill  ·  Dimmed = dropped"
            )
        )

        if total <= 0 or not doc.segments:
            sl_meta = raw_doc.get("storyline") if isinstance(raw_doc.get("storyline"), dict) else {}
            grp_status = str(raw_doc.get("status") or "")
            c.configure(scrollregion=(0, 0, w, h))
            if doc.schema_kind == "storyline_group_edl" and grp_status == "judging":
                msg = "Waiting for vLLM to analyze sections in this group…"
            elif doc.schema_kind == "storyline_group_edl" and grp_status == "error":
                msg = "Error judging sections for this group."
            elif doc.schema_kind == "storyline_clip":
                role = str(sl_meta.get("story_role") or "clip").upper()
                score = sl_meta.get("story_score", "")
                reason = str(sl_meta.get("story_reason") or "").strip()
                err = str(sl_meta.get("error_text") or "").strip()
                header = f"{role} (score {score}/10)" if score != "" else role
                if err:
                    msg = f"{header} — EDL error: {err}"
                elif reason:
                    msg = f"{header} — {reason}\nDraft clip: click 'Generate EDL' in Storyboard to run per-clip EDL & 360° reframe."
                else:
                    msg = f"{header}\nDraft clip: click 'Generate EDL' in Storyboard to run per-clip EDL & 360° reframe."
            else:
                msg = "This group has no EDL sections yet."
            c.create_text(
                w // 2,
                h // 2,
                text=msg,
                fill=M3["warning"] if grp_status == "judging" else M3["on_surface_dim"],
                font=FONTS["caption"],
                justify=tk.CENTER,
                width=max(200, w - 40),
            )
            return

        doc_key = str(raw_doc.get("group_id") or doc.edl_id or doc.name or self._selected_edl_idx)
        buckets = _compute_section_buckets(doc.segments)

        # Build display items, collapsing contiguous runs of >= EXCLUDED_COLLAPSE_THRESHOLD excluded sections
        display_items: list[tuple[str, list[int], tuple[str, tuple[str, ...]] | None]] = []
        idx_i = 0
        n_segs = len(doc.segments)
        while idx_i < n_segs:
            if isinstance(doc.segments[idx_i].raw, dict) and doc.segments[idx_i].raw.get("included") is False:
                run_end = idx_i + 1
                while (
                    run_end < n_segs
                    and isinstance(doc.segments[run_end].raw, dict)
                    and doc.segments[run_end].raw.get("included") is False
                ):
                    run_end += 1
                run_len = run_end - idx_i
                if run_len >= EXCLUDED_COLLAPSE_THRESHOLD:
                    run_sig = tuple(doc.segments[k].id for k in range(idx_i, run_end))
                    run_key = (doc_key, run_sig)
                    if run_key not in self._expanded_excluded_runs:
                        display_items.append(("collapsed", list(range(idx_i, run_end)), run_key))
                        idx_i = run_end
                        continue
                for k in range(idx_i, run_end):
                    display_items.append(("section", [k], None))
                idx_i = run_end
            else:
                display_items.append(("section", [idx_i], None))
                idx_i += 1

        total_cards_w = (
            sum(
                EXCLUDED_COLLAPSED_CARD_WIDTH if kind == "collapsed" else buckets[idxs[0]][1]
                for kind, idxs, _rk in display_items
            )
            + max(0, len(display_items) - 1) * BOT_CARD_GAP
        )
        content_w = max(w, PAD_X * 2 + total_cards_w)
        y0 = 8
        y1 = max(y0 + BOT_CARD_HEIGHT, h - 10)
        canvas_h = max(h, y1 + 10)
        c.configure(scrollregion=(0, 0, content_w, canvas_h))

        palette = TIMELINE_PALETTES[self._selected_edl_idx % len(TIMELINE_PALETTES)]
        cursor_sec = 0.0
        cursor_x = float(PAD_X)
        missing_thumbs: list[tuple[tuple, str, float, bool, float, float, float, float, int, int]] = []
        edl_offset = self._edl_global_offset(self._selected_edl_idx)
        local_ph = self._playhead_sec - edl_offset
        playhead_x: float | None = None

        for kind, idxs, run_key in display_items:
            if kind == "collapsed" and run_key is not None:
                run_start_idx = idxs[0]
                run_dur = sum(doc.segments[k].duration_sec for k in idxs)
                start_in_edl = cursor_sec
                end_in_edl = cursor_sec + run_dur
                cursor_sec = end_in_edl

                x0 = cursor_x
                draw_x1 = x0 + EXCLUDED_COLLAPSED_CARD_WIDTH
                cursor_x = draw_x1 + BOT_CARD_GAP
                self._bot_boxes.append((x0, draw_x1, run_start_idx, start_in_edl, end_in_edl))

                if playhead_x is None and (
                    (start_in_edl <= local_ph <= end_in_edl)
                    or (run_start_idx == 0 and 0.0 <= local_ph < start_in_edl)
                ):
                    frac = (local_ph - start_in_edl) / max(1e-6, run_dur) if run_dur > 0 else 0.0
                    playhead_x = x0 + max(0.0, min(1.0, frac)) * (draw_x1 - x0)

                has_sel = self._selected_sec_idx in idxs
                c.create_rectangle(
                    x0 + 1, y0 + 2, draw_x1, y1 - 2,
                    fill=M3["surface_container"],
                    outline=M3["primary"] if has_sel else M3["outline_variant"],
                    width=2 if has_sel else 1,
                    dash=() if has_sel else (3, 2),
                )
                cx = (x0 + draw_x1) / 2.0
                cy = (y0 + y1) / 2.0
                c.create_text(
                    cx, cy - 22,
                    text=f"{len(idxs)} Excluded",
                    anchor=tk.CENTER,
                    fill=M3["on_surface_muted"],
                    font=FONTS["title_sm"],
                )
                c.create_text(
                    cx, cy - 4,
                    text=f"{run_dur:.1f}s skipped",
                    anchor=tk.CENTER,
                    fill=M3["on_surface_dim"],
                    font=FONTS["caption"],
                )
                btn_w = 88
                btn_h = 26
                bx0 = cx - btn_w / 2.0
                bx1 = cx + btn_w / 2.0
                by0 = cy + 12
                by1 = by0 + btn_h
                c.create_rectangle(bx0, by0, bx1, by1, fill=M3["surface_high"], outline=M3["outline"], width=1)
                c.create_text(
                    cx, (by0 + by1) / 2.0,
                    text="Expand",
                    anchor=tk.CENTER,
                    fill=M3["primary"],
                    font=FONTS["label"],
                )
                self._expand_btns.append((bx0, by0, bx1, by1, run_key))
                continue

            sec_idx = idxs[0]
            seg = doc.segments[sec_idx]
            dur = seg.duration_sec
            start_in_edl = cursor_sec
            end_in_edl = cursor_sec + dur
            cursor_sec = end_in_edl

            _bucket, card_w, sample_ratios = buckets[sec_idx]
            x0 = cursor_x
            draw_x1 = x0 + card_w
            cursor_x = draw_x1 + BOT_CARD_GAP
            self._bot_boxes.append((x0, draw_x1, sec_idx, start_in_edl, end_in_edl))

            if playhead_x is None and (
                (start_in_edl <= local_ph <= end_in_edl)
                or (sec_idx == 0 and 0.0 <= local_ph < start_in_edl)
            ):
                frac = (local_ph - start_in_edl) / max(1e-6, dur) if dur > 0 else 0.0
                playhead_x = x0 + max(0.0, min(1.0, frac)) * (draw_x1 - x0)

            color = palette[sec_idx % len(palette)]
            doc_gid = str(raw_doc.get("group_id") or doc.edl_id or doc.title or "").strip()
            is_reframing = (
                self._reframing_segment_id is not None
                and seg.id == self._reframing_segment_id
                and (self._reframing_group_id is None or doc_gid == self._reframing_group_id or not doc_gid)
            )
            is_analyzing = isinstance(seg.raw, dict) and bool(seg.raw.get("analyzing"))
            is_shimmering = is_reframing or is_analyzing
            is_excluded = isinstance(seg.raw, dict) and seg.raw.get("included") is False
            is_sel = sec_idx == self._selected_sec_idx
            fill_color = M3["surface_high"] if is_shimmering else (M3["surface_container"] if is_excluded else color)
            outline_color = M3["primary"] if (is_sel or is_shimmering) else (M3["outline_variant"] if is_excluded else M3["surface"])
            rect_kwargs: dict = {
                "fill": fill_color,
                "outline": outline_color,
                "width": 2 if (is_sel or is_shimmering) else 1,
            }
            if is_excluded and not is_sel and not is_shimmering:
                rect_kwargs["dash"] = (3, 2)
            c.create_rectangle(x0 + 1, y0 + 2, draw_x1, y1 - 2, **rect_kwargs)

            if is_shimmering:
                inner_w = max(8.0, draw_x1 - (x0 + 2))
                band_w = max(18.0, inner_w * 0.28)
                center = (x0 + 2) + (inner_w + band_w) * self._shimmer_phase - band_w * 0.5
                for mult, shade in ((1.0, M3["surface_highest"]), (0.55, M3["outline_variant"]), (0.25, M3["primary_container"])):
                    bw = band_w * mult
                    sx0 = max(x0 + 2, center - bw * 0.5)
                    sx1 = min(draw_x1 - 1, center + bw * 0.5)
                    if sx1 > sx0:
                        c.create_rectangle(sx0, y0 + 3, sx1, y1 - 3, fill=shade, outline="")
                c.create_rectangle(x0 + 1, y0 + 2, draw_x1, y1 - 2, fill="", outline=M3["primary"], width=2)

            text_color = M3["on_surface_dim"] if is_excluded else M3["on_surface"]
            sub_color = M3["on_surface_dim"] if is_excluded else M3["on_surface_muted"]
            card_inner_w = max(40.0, (draw_x1 - x0) - 16.0)

            # Header row: title + optional 360° sphere icon + selected-only toggle button
            is_360 = bool(seg.is_360 or (seg.source_path and Path(seg.source_path).suffix.lower() == ".osv"))
            show_toggle_icon = is_sel and not is_shimmering
            right_reserve = (SEC_ICON_BTN_SIZE + 6 if show_toggle_icon else 0) + (18 if is_360 else 0)
            title_w = card_inner_w - right_reserve
            sec_title = seg.beat or seg.label
            c.create_text(
                x0 + 8, y0 + 14,
                text=sec_title,
                anchor=tk.W,
                fill=text_color,
                font=FONTS["label"],
                width=max(24, int(title_w)),
            )
            if is_360:
                gx = (draw_x1 - 6 - SEC_ICON_BTN_SIZE - 12) if show_toggle_icon else (draw_x1 - 14)
                gy = y0 + 14
                globe_photo = self._icon_cache.get("globe", size=13, color=M3["on_surface"] if not is_excluded else M3["on_surface_dim"])
                c.create_image(gx, gy, image=globe_photo, anchor=tk.CENTER)

            # Include / Exclude icon button (ONLY visible when section is selected and not reframing)
            if show_toggle_icon:
                bx1 = draw_x1 - 6
                bx0 = bx1 - SEC_ICON_BTN_SIZE
                by0 = y0 + 5
                by1 = by0 + SEC_ICON_BTN_SIZE
                icon_name = "plus-lg" if is_excluded else "x-lg"
                btn_bg = M3["primary"] if is_excluded else M3["surface_high"]
                icon_fg = M3["on_primary"] if is_excluded else M3["on_surface_muted"]
                c.create_rectangle(bx0, by0, bx1, by1, fill=btn_bg, outline=M3["outline_variant"], width=1)
                photo = self._icon_cache.get(icon_name, size=12, color=icon_fg)
                c.create_image((bx0 + bx1) / 2.0, (by0 + by1) / 2.0, image=photo)
                self._toggle_btns.append((bx0, by0, bx1, by1, sec_idx))

            # Thumbnail strip: fill full card inner width (all 3 bucket sizes)
            thumb_pad = 6
            thumb_gap = 4
            n_thumbs = max(1, len(sample_ratios))
            strip_w = max(24.0, (draw_x1 - x0) - thumb_pad * 2)
            base_tw = max(24, int((strip_w - max(0, n_thumbs - 1) * thumb_gap) // n_thumbs))
            th = SEC_THUMB_SIZE[1]
            ty0 = y0 + 28
            tx = x0 + thumb_pad
            for t_idx, ratio in enumerate(sample_ratios):
                if t_idx == n_thumbs - 1:
                    tw = max(24, int(round((draw_x1 - thumb_pad) - tx)))
                else:
                    tw = base_tw
                local_t = max(0.0, min(dur, dur * ratio))
                src_sec = float(seg.in_sec) + local_t
                if is_360:
                    yaw, pitch, roll, fov = seg.sample_reframe(local_t)
                else:
                    yaw = pitch = roll = fov = 0.0
                src_path = str(seg.source_path or "")
                key = (src_path, round(src_sec, 1), is_360, round(yaw, 0), round(pitch, 0), round(fov, 0), tw, th)
                cached = self._sec_thumb_cache.get(key)
                if cached is not None:
                    c.create_image(tx, ty0, image=cached, anchor=tk.NW)
                else:
                    c.create_rectangle(tx, ty0, tx + tw, ty0 + th, fill=M3["surface_low"], outline=M3["outline_variant"], width=1)
                    if src_path and key not in self._sec_thumb_pending:
                        self._sec_thumb_pending.add(key)
                        missing_thumbs.append((key, src_path, src_sec, is_360, yaw, pitch, roll, fov, tw, th))
                tx += tw + thumb_gap

            # Text area below thumbnails: full-width dialog; dropped reason ONLY when selected, in a bottom-aligned box
            text_y = ty0 + th + 6
            if is_shimmering:
                c.create_text(
                    x0 + 8, text_y,
                    text="Analyzing…" if is_analyzing else "Reframing…",
                    anchor=tk.NW,
                    fill=M3["primary"],
                    font=FONTS["mono_sm"],
                )
            else:
                dialog_text = str(seg.transcript_cue or "").strip()
                if dialog_text:
                    c.create_text(
                        x0 + 8, text_y,
                        text=dialog_text,
                        anchor=tk.NW,
                        fill=sub_color,
                        font=("Segoe UI", 7),
                        width=max(24, int(card_inner_w)),
                    )
                if is_excluded and is_sel:
                    drop_reason = str((seg.raw or {}).get("judge_reason") or seg.note or "").strip().replace("\n", " ")
                    drop_lbl = f"DROPPED: {drop_reason}" if drop_reason else "DROPPED"
                    has_kfs = bool(seg.keyframes and dur > 0)
                    box_bottom = (y1 - 16) if has_kfs else (y1 - 6)
                    drop_tid = c.create_text(
                        x0 + 10, box_bottom - 3,
                        text=drop_lbl,
                        anchor=tk.SW,
                        fill=M3["warning"],
                        font=("Segoe UI", 7),
                        width=max(24, int(draw_x1 - x0 - 20)),
                    )
                    bb = c.bbox(drop_tid)
                    if bb is not None:
                        box_id = c.create_rectangle(
                            x0 + 6, bb[1] - 3, draw_x1 - 6, bb[3] + 3,
                            fill=M3["warning_container"],
                            outline=M3["warning"],
                            width=1,
                        )
                        c.tag_lower(box_id, drop_tid)

            if is_360 and not is_shimmering and seg.keyframes and dur > 0:
                ky = y1 - 8
                for kf in seg.keyframes:
                    kx = x0 + 6 + max(0.0, min(1.0, kf.t_sec / dur)) * max(1.0, draw_x1 - x0 - 12)
                    if str(getattr(kf, "warning", "") or "").strip():
                        c.create_polygon(
                            kx, ky - 5, kx + 5, ky, kx, ky + 5, kx - 5, ky,
                            fill="#e53935", outline=M3["scrim"],
                        )
                    else:
                        c.create_polygon(
                            kx, ky - 4, kx + 4, ky, kx, ky + 4, kx - 4, ky,
                            fill=M3["warning"], outline=M3["scrim"],
                        )

        # Playhead indicator inside selected EDL (mapped onto matching 3-bucket section box)
        if playhead_x is not None:
            c.create_line(playhead_x, 2, playhead_x, y1, fill=M3["playhead"], width=2)
            c.create_polygon(playhead_x - 6, 2, playhead_x + 6, 2, playhead_x, 10, fill=M3["playhead"], outline=M3["playhead"])

        if missing_thumbs:
            dll_path = self._get_dll_path() if self._get_dll_path else None
            gen = self._sec_thumb_gen
            threading.Thread(
                target=self._load_section_thumbs_bg,
                args=(gen, missing_thumbs, dll_path),
                daemon=True,
            ).start()

    def _hit_toggle_btn(self, x: float, y: float) -> int | None:
        for bx0, by0, bx1, by1, sec_idx in self._toggle_btns:
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                return sec_idx
        return None

    def _hit_expand_btn(self, x: float, y: float) -> tuple[str, tuple[str, ...]] | None:
        for bx0, by0, bx1, by1, run_key in self._expand_btns:
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                return run_key
        return None

    def _is_sec_reframing(self, doc: EDLDocument, sec_idx: int) -> bool:
        if self._reframing_segment_id is None or not (0 <= sec_idx < len(doc.segments)):
            return False
        seg = doc.segments[sec_idx]
        if seg.id != self._reframing_segment_id:
            return False
        if self._reframing_group_id is None:
            return True
        raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
        doc_gid = str(raw_doc.get("group_id") or doc.edl_id or doc.title or "").strip()
        return doc_gid == self._reframing_group_id or not doc_gid

    def _hit_bot(self, x: float) -> tuple[int, str] | None:
        for x0, x1, sec_idx, _s, _e in self._bot_boxes:
            if x0 <= x <= x1:
                return sec_idx, "body"
        return None

    def _on_bot_hover(self, event: tk.Event) -> None:
        if self._blocked or self._reframing_group_id is not None or self._reframing_segment_id is not None:
            self._bot_canvas.configure(cursor="arrow")
            return
        px = self._bot_canvas.canvasx(event.x)
        py = self._bot_canvas.canvasy(event.y)
        if self._hit_toggle_btn(px, py) is not None or self._hit_expand_btn(px, py) is not None:
            self._bot_canvas.configure(cursor="hand2")
        else:
            self._bot_canvas.configure(cursor="arrow")

    def _on_bot_press(self, event: tk.Event) -> None:
        if self._blocked:
            return
        proj = self._get_project()
        if not (0 <= self._selected_edl_idx < len(proj.edls)):
            return
        doc = proj.edls[self._selected_edl_idx]
        is_reframe_busy = self._reframing_group_id is not None or self._reframing_segment_id is not None
        pointer_x = self._bot_canvas.canvasx(event.x)
        pointer_y = self._bot_canvas.canvasy(event.y)
        expand_key = self._hit_expand_btn(pointer_x, pointer_y)
        if expand_key is not None:
            self._expanded_excluded_runs.add(expand_key)
            self._draw_bottom()
            return
        toggle_sec_idx = self._hit_toggle_btn(pointer_x, pointer_y)
        if toggle_sec_idx is not None:
            if not is_reframe_busy and self._on_toggle_section_included is not None:
                self._on_toggle_section_included(self._selected_edl_idx, toggle_sec_idx)
            return

        hit = self._hit_bot(pointer_x)
        if hit is not None and self._is_sec_reframing(doc, hit[0]):
            return

        # Click or scrub inside the selected EDL (drag-to-resize disabled)
        self._seek_bot(pointer_x)

    def _on_bot_drag(self, event: tk.Event) -> None:
        if self._blocked:
            return
        proj = self._get_project()
        if not (0 <= self._selected_edl_idx < len(proj.edls)):
            return
        doc = proj.edls[self._selected_edl_idx]
        pointer_x = self._bot_canvas.canvasx(event.x)
        hit = self._hit_bot(pointer_x)
        if hit is not None and self._is_sec_reframing(doc, hit[0]):
            return
        self._seek_bot(pointer_x)

    def _on_bot_release(self, _event: tk.Event) -> None:
        self._bot_canvas.configure(cursor="arrow")

    def _seek_bot(self, x: float) -> None:
        proj = self._get_project()
        if not (0 <= self._selected_edl_idx < len(proj.edls)):
            return
        if not self._bot_boxes:
            return
        doc = proj.edls[self._selected_edl_idx]
        total = doc.total_duration_sec
        if total <= 0:
            return
        # Map x directly into the matching non-to-scale section card
        target_box = None
        for box in self._bot_boxes:
            bx0, bx1, _sidx, _s, _e = box
            if bx0 <= x <= bx1:
                target_box = box
                break
        if target_box is None:
            if x < self._bot_boxes[0][0]:
                target_box = self._bot_boxes[0]
            elif x > self._bot_boxes[-1][1]:
                target_box = self._bot_boxes[-1]
            else:
                target_box = min(self._bot_boxes, key=lambda b: min(abs(x - b[0]), abs(x - b[1])))
        bx0, bx1, _sidx, start_in_edl, end_in_edl = target_box
        frac = max(0.0, min(1.0, (x - bx0) / max(1.0, bx1 - bx0)))
        local_sec = start_in_edl + frac * max(0.0, end_in_edl - start_in_edl)
        global_sec = self._edl_global_offset(self._selected_edl_idx) + local_sec
        self._on_seek(global_sec)

    def _load_section_thumbs_bg(
        self,
        gen: int,
        requests: list[tuple[tuple, str, float, bool, float, float, float, float, int, int]],
        dll_path: str | None,
    ) -> None:
        from osvpy import OsvClip, OsvVideoClip

        def _cover_crop(img: Image.Image, target_w: int, target_h: int) -> Image.Image:
            rgb = img.convert("RGB")
            src_w, src_h = rgb.size
            if src_w == target_w and src_h == target_h:
                return rgb
            if src_w <= 0 or src_h <= 0:
                return rgb.resize((target_w, target_h), Image.Resampling.BILINEAR)
            scale = max(target_w / src_w, target_h / src_h)
            scaled_w = max(target_w, int(round(src_w * scale)))
            scaled_h = max(target_h, int(round(src_h * scale)))
            if (scaled_w, scaled_h) != (src_w, src_h):
                rgb = rgb.resize((scaled_w, scaled_h), Image.Resampling.BILINEAR)
            left = max(0, (scaled_w - target_w) // 2)
            top = max(0, (scaled_h - target_h) // 2)
            return rgb.crop((left, top, left + target_w, top + target_h))

        by_src: dict[str, list[tuple[tuple, float, bool, float, float, float, float, int, int]]] = {}
        for key, src_path, src_sec, is_360, yaw, pitch, roll, fov, tw, th in requests:
            by_src.setdefault(src_path, []).append((key, src_sec, is_360, yaw, pitch, roll, fov, tw, th))

        for src_path, items in by_src.items():
            if gen != self._sec_thumb_gen:
                return
            p = Path(src_path)
            if not p.is_file():
                continue
            is_osv = p.suffix.lower() == ".osv"
            proxy = p.with_suffix(".LRF") if is_osv else None
            # For 360° OSV files use OsvClip for calibrated reframe; for flat or proxy use OsvVideoClip
            use_osv_360 = is_osv and any(it[2] for it in items)
            clip_obj = None
            try:
                if use_osv_360:
                    clip_obj = OsvClip(str(p), stab="smooth-horizon", dll_path=Path(dll_path) if dll_path else None)
                    fps = float(clip_obj.info.fps or 25.0)
                    frame_count = int(clip_obj.info.frame_count or 1)
                    for key, src_sec, _is360, yaw, pitch, roll, fov, tw, th in items:
                        if gen != self._sec_thumb_gen:
                            return
                        render_h = max(th, int(round(tw * 9 / 16)))
                        fidx = max(0, min(frame_count - 1, int(round(max(0.0, src_sec) * fps))))
                        raw_img = clip_obj.render_image(
                            fidx,
                            width=tw,
                            height=render_h,
                            yaw=yaw,
                            pitch=pitch,
                            roll=roll,
                            fov=fov,
                        )
                        img = _cover_crop(raw_img, tw, th)
                        self.after(0, lambda g=gen, k=key, im=img: self._on_sec_thumb_ready(g, k, im))
                else:
                    media = proxy if (proxy is not None and proxy.is_file()) else p
                    clip_obj = OsvVideoClip(str(media), dll_path=Path(dll_path) if dll_path else None)
                    fps = float(clip_obj.info.fps or 25.0)
                    frame_count = int(clip_obj.info.frame_count or 1)
                    for key, src_sec, _is360, _yaw, _pitch, _roll, _fov, tw, th in items:
                        if gen != self._sec_thumb_gen:
                            return
                        render_h = max(th, int(round(tw * 9 / 16)))
                        fidx = max(0, min(frame_count - 1, int(round(max(0.0, src_sec) * fps))))
                        raw_img = clip_obj.read_image(
                            fidx,
                            width=tw,
                            height=render_h,
                        )
                        img = _cover_crop(raw_img, tw, th)
                        self.after(0, lambda g=gen, k=key, im=img: self._on_sec_thumb_ready(g, k, im))
            except Exception as exc:
                print(f"[TimelineThumb] Failed loading {p.name}: {exc}")
                for key, *_rest in items:
                    self.after(0, lambda k=key: self._sec_thumb_pending.discard(k))
            finally:
                if clip_obj is not None:
                    try:
                        clip_obj.close()
                    except Exception:
                        pass

    def _on_sec_thumb_ready(self, gen: int, key: tuple, img: Image.Image) -> None:
        self._sec_thumb_pending.discard(key)
        if gen != self._sec_thumb_gen:
            return
        try:
            photo = ImageTk.PhotoImage(img, master=self._bot_canvas)
        except Exception:
            return
        # Cap cache size cleanly
        if len(self._sec_thumb_cache) > 240:
            for old_k in list(self._sec_thumb_cache.keys())[:60]:
                self._sec_thumb_cache.pop(old_k, None)
        self._sec_thumb_cache[key] = photo
        if self._show_edl_view:
            self._draw_bottom()
