from __future__ import annotations

from pathlib import Path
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
TOP_EDGE_BTN_W = 20
TOP_REMOVE_BTN_SIZE = 20
TOP_THUMB_SIZE = (76, 44)
EDL_PIXELS_PER_SECOND = 48.0


class DualTrackTimeline(tk.Frame):
    """Two-track Material 3 timeline:
    Top track    - Storyline Groups (1 card per group; shows clips & analysis; click to inspect, drag to reorder).
    Bottom track - Group EDL Sections (slices + keyframes + Include/Exclude pill for selected group).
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
        show_edl_view: bool = False,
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
        self._show_edl_view = show_edl_view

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

        # Bottom track geometry & Include/Exclude pill hitboxes
        self._bot_boxes: list[tuple[float, float, int, float, float]] = []  # (x0, x1, sec_idx, start_in_edl, end_in_edl)
        self._toggle_btns: list[tuple[float, float, float, float, int]] = []  # (bx0, by0, bx1, by1, sec_idx)
        self._bot_px_per_sec = EDL_PIXELS_PER_SECOND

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
        self._top_hint_var = tk.StringVar(value="Click group to view EDL sections  ·  Drag to reorder")
        tk.Label(
            top_hdr,
            textvariable=self._top_hint_var,
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7),
        ).pack(side=tk.RIGHT)

        self._top_canvas = tk.Canvas(self, height=TOP_CARD_HEIGHT + 10, bg=M3["surface"], highlightthickness=0, bd=0)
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
            self._bot_hint_var = tk.StringVar(value="Click a group above to view its EDL sections")
            tk.Label(
                bot_hdr,
                textvariable=self._bot_hint_var,
                bg=M3["surface_low"],
                fg=M3["on_surface_dim"],
                font=("Segoe UI", 7),
            ).pack(side=tk.RIGHT)

            self._bot_canvas = tk.Canvas(self, height=96, bg=M3["surface"], highlightthickness=0, bd=0)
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
    # TOP TRACK — Clip Overview
    # ==================================================================
    def _draw_top(self) -> None:
        c = self._top_canvas
        c.delete("all")
        self._top_boxes.clear()
        self._top_remove_btns.clear()
        self._top_move_left_btns.clear()
        self._top_move_right_btns.clear()
        w, h = max(1, c.winfo_width()), max(1, c.winfo_height())

        proj = self._get_project()
        if not proj.edls:
            c.configure(scrollregion=(0, 0, w, h))
            c.create_text(
                w // 2,
                h // 2,
                text="Timeline locked while analysis runs…" if self._blocked else "No groups on timeline yet.",
                fill=M3["on_surface_muted"] if self._blocked else M3["on_surface_dim"],
                font=FONTS["caption"],
            )
            return

        content_w = max(
            w,
            PAD_X * 2 + len(proj.edls) * TOP_CARD_WIDTH + max(0, len(proj.edls) - 1) * TOP_CARD_GAP,
        )
        c.configure(scrollregion=(0, 0, content_w, h))
        y0 = (h - TOP_CARD_HEIGHT) // 2
        y1 = y0 + TOP_CARD_HEIGHT
        total_edls = len(proj.edls)

        for edl_idx, doc in enumerate(proj.edls):
            x0 = PAD_X + edl_idx * (TOP_CARD_WIDTH + TOP_CARD_GAP)
            x1 = x0 + TOP_CARD_WIDTH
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
            c.create_rectangle(
                x0, y0, x1, y1,
                fill=fill,
                outline=outline,
                width=2 if is_sel else 1,
            )
            c.create_rectangle(x0 + 1, y0 + 1, x1 - 1, y0 + 3, fill=color, outline=color)

            # Edge reorder buttons (left & right) and top-right remove button using Bootstrap 5 icons
            inner_x0 = x0 + TOP_EDGE_BTN_W + 6
            inner_x1 = x1 - TOP_EDGE_BTN_W - 6
            arrow_y0 = y0 + TOP_REMOVE_BTN_SIZE + 9
            arrow_y1 = y1 - 3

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
            rx0, rx1 = x1 - TOP_EDGE_BTN_W - 1, x1 - 2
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

            # Top-right corner: remove group from timeline
            can_remove = (not self._blocked) and (self._on_remove_edl is not None)
            rm_x0 = x1 - TOP_REMOVE_BTN_SIZE - 3
            rm_y0 = y0 + 5
            rm_x1 = x1 - 3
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

            label = doc.name or (doc.path.stem if doc.path else f"Group {edl_idx + 1}")
            if len(label) > 30:
                label = f"{label[:27]}…"
            text_x = inner_x0 + TOP_THUMB_SIZE[0] + 8
            first_source = next((seg.source_path for seg in doc.segments if seg.source_path), "")
            if not first_source:
                first_source = str(raw_doc.get("source_path") or "")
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
                if tot_n == 0:
                    subtitle = "Judging sections…"
                else:
                    subtitle = f"{doc.total_duration_sec:.1f}s · {inc_n}/{tot_n} kept…"
            elif is_group_error:
                subtitle = f"{doc.total_duration_sec:.1f}s · {inc_n}/{tot_n} kept · Error"
            elif doc.schema_kind == "storyline_group_edl":
                subtitle = f"{doc.total_duration_sec:.1f}s · {inc_n}/{tot_n} kept"
            else:
                subtitle = f"{doc.total_duration_sec:.1f}s · {tot_n} section(s)"

            c.create_text(
                text_x, y0 + 18,
                text=label,
                anchor=tk.W,
                fill=M3["on_surface"],
                font=FONTS["label"],
            )
            c.create_text(
                text_x, y0 + 38,
                text=subtitle,
                anchor=tk.W,
                fill=M3["warning"] if is_group_judging else (M3["error"] if is_group_error else M3["on_surface_muted"]),
                font=FONTS["mono_sm"],
            )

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
            if len(clips_text) > 50:
                clips_text = clips_text[:47] + "…"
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
            if len(analysis_text) > 100:
                analysis_text = analysis_text[:97] + "…"
            c.create_text(
                inner_x0, y0 + 73,
                text=analysis_text,
                anchor=tk.NW,
                fill=M3["on_surface_muted"],
                font=("Segoe UI", 7),
                width=max(80, inner_x1 - inner_x0),
                justify=tk.LEFT,
            )

        # Drop indicator bar while dragging to reorder
        if self._drag_edl_moved and self._drop_insert_idx is not None:
            proj_len = len(proj.edls)
            if self._drop_insert_idx >= proj_len:
                ix = self._top_boxes[-1][1] + 2
            else:
                ix = self._top_boxes[self._drop_insert_idx][0]
            c.create_line(ix, 4, ix, h - 4, fill=M3["primary_hover"], width=3)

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

    def _on_top_hover(self, event: tk.Event) -> None:
        if self._blocked or self._drag_edl_moved:
            return
        px = self._top_canvas.canvasx(event.x)
        py = self._top_canvas.canvasy(event.y)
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
            if not self._drag_edl_moved:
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
        if self._blocked or self._drag_edl_idx is None:
            return
        pointer_x = self._top_canvas.canvasx(event.x)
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

        content_w = max(w, PAD_X * 2 + total * EDL_PIXELS_PER_SECOND)
        usable_w = content_w - PAD_X * 2
        self._bot_px_per_sec = usable_w / total
        c.configure(scrollregion=(0, 0, content_w, h))
        ruler_y = 20
        y0, y1 = 28, h - 14

        # Ruler
        c.create_line(PAD_X, ruler_y, content_w - PAD_X, ruler_y, fill=M3["outline_variant"])
        step = 1.0 if total <= 20 else (2.0 if total <= 50 else (5.0 if total <= 120 else 10.0))
        t = 0.0
        while t <= total + 0.001:
            x = PAD_X + (t / total) * usable_w
            c.create_line(x, ruler_y - 4, x, ruler_y, fill=M3["outline"])
            c.create_text(x, ruler_y - 10, text=f"{t:.0f}s", fill=M3["on_surface_dim"], font=FONTS["mono_sm"])
            t += step

        c.create_rectangle(PAD_X, y0, content_w - PAD_X, y1, fill=M3["surface_low"], outline=M3["outline_variant"])

        palette = TIMELINE_PALETTES[self._selected_edl_idx % len(TIMELINE_PALETTES)]
        cursor = 0.0
        for sec_idx, seg in enumerate(doc.segments):
            dur = seg.duration_sec
            start_in_edl = cursor
            end_in_edl = cursor + dur
            cursor = end_in_edl

            x0 = PAD_X + (start_in_edl / total) * usable_w
            x1 = PAD_X + (end_in_edl / total) * usable_w
            draw_x1 = max(x0 + 6, x1 - 1)
            self._bot_boxes.append((x0, draw_x1, sec_idx, start_in_edl, end_in_edl))

            color = palette[sec_idx % len(palette)]
            doc_gid = str(raw_doc.get("group_id") or doc.edl_id or doc.title or "").strip()
            is_reframing = (
                self._reframing_segment_id is not None
                and seg.id == self._reframing_segment_id
                and (self._reframing_group_id is None or doc_gid == self._reframing_group_id or not doc_gid)
            )
            is_excluded = isinstance(seg.raw, dict) and seg.raw.get("included") is False
            is_sel = sec_idx == self._selected_sec_idx
            fill_color = M3["surface_high"] if is_reframing else (M3["surface_container"] if is_excluded else color)
            outline_color = M3["primary"] if (is_sel or is_reframing) else (M3["outline_variant"] if is_excluded else M3["surface"])
            rect_kwargs: dict = {
                "fill": fill_color,
                "outline": outline_color,
                "width": 2 if (is_sel or is_reframing) else 1,
            }
            if is_excluded and not is_sel and not is_reframing:
                rect_kwargs["dash"] = (3, 2)
            c.create_rectangle(x0 + 1, y0 + 2, draw_x1, y1 - 2, **rect_kwargs)

            if is_reframing:
                card_w = max(8.0, draw_x1 - (x0 + 2))
                band_w = max(18.0, card_w * 0.28)
                center = (x0 + 2) + (card_w + band_w) * self._shimmer_phase - band_w * 0.5
                for mult, shade in ((1.0, M3["surface_highest"]), (0.55, M3["outline_variant"]), (0.25, M3["primary_container"])):
                    bw = band_w * mult
                    sx0 = max(x0 + 2, center - bw * 0.5)
                    sx1 = min(draw_x1 - 1, center + bw * 0.5)
                    if sx1 > sx0:
                        c.create_rectangle(sx0, y0 + 3, sx1, y1 - 3, fill=shade, outline="")
                c.create_rectangle(x0 + 1, y0 + 2, draw_x1, y1 - 2, fill="", outline=M3["primary"], width=2)

            text_color = M3["on_surface_dim"] if is_excluded else M3["on_surface"]
            sub_color = M3["on_surface_dim"] if is_excluded else M3["on_surface_muted"]

            if draw_x1 - x0 > 64:
                sec_title = seg.beat or seg.label
                if len(sec_title) > 22 and draw_x1 - x0 < 180:
                    sec_title = sec_title[:19] + "…"
                c.create_text(
                    x0 + 8, y0 + 15,
                    text=sec_title,
                    anchor=tk.W,
                    fill=text_color,
                    font=FONTS["label"],
                )
                c.create_text(
                    x0 + 8, y0 + 31,
                    text="Reframing…" if is_reframing else f"{seg.clip_id} · {seg.in_sec:.1f}–{seg.out_sec:.1f}s",
                    anchor=tk.W,
                    fill=M3["primary"] if is_reframing else sub_color,
                    font=FONTS["mono_sm"],
                )
                if is_excluded and not is_reframing and draw_x1 - x0 > 120:
                    drop_reason = str((seg.raw or {}).get("judge_reason") or seg.note or "").strip().replace("\n", " ")
                    drop_lbl = f"DROPPED: {drop_reason}" if drop_reason else "DROPPED"
                    if len(drop_lbl) > 40:
                        drop_lbl = drop_lbl[:37] + "…"
                    c.create_text(
                        x0 + 8, y0 + 45,
                        text=drop_lbl,
                        anchor=tk.W,
                        fill=M3["warning"],
                        font=("Segoe UI", 7),
                    )

            # Clickable Include / Exclude pill (hidden while section is being reframed)
            if not is_reframing:
                pill_w = 50
                pill_h = 16
                if draw_x1 - x0 >= pill_w + 8:
                    bx1 = draw_x1 - 5
                    bx0 = bx1 - pill_w
                    by0 = y0 + 5
                    by1 = by0 + pill_h
                    pill_text = "Include" if is_excluded else "Exclude"
                    pill_bg = M3["primary"] if is_excluded else M3["surface_high"]
                    pill_fg = M3["on_primary"] if is_excluded else M3["on_surface_muted"]
                    c.create_rectangle(bx0, by0, bx1, by1, fill=pill_bg, outline=M3["outline_variant"], width=1)
                    c.create_text((bx0 + bx1) / 2.0, (by0 + by1) / 2.0, text=pill_text, fill=pill_fg, font=("Segoe UI", 7, "bold"))
                    self._toggle_btns.append((bx0, by0, bx1, by1, sec_idx))

            if not is_reframing and seg.keyframes and dur > 0:
                ky = y1 - 12
                for kf in seg.keyframes:
                    kx = x0 + max(0.0, min(1.0, kf.t_sec / dur)) * (draw_x1 - x0)
                    c.create_polygon(kx, ky - 5, kx + 5, ky, kx, ky + 5, kx - 5, ky, fill=M3["warning"], outline=M3["scrim"])

        # Playhead indicator inside selected EDL
        edl_offset = self._edl_global_offset(self._selected_edl_idx)
        local_ph = self._playhead_sec - edl_offset
        if 0.0 <= local_ph <= total:
            px = PAD_X + (local_ph / total) * usable_w
            c.create_line(px, 4, px, h - 4, fill=M3["playhead"], width=2)
            c.create_polygon(px - 6, 3, px + 6, 3, px, 11, fill=M3["playhead"], outline=M3["playhead"])

    def _hit_toggle_btn(self, x: float, y: float) -> int | None:
        for bx0, by0, bx1, by1, sec_idx in self._toggle_btns:
            if bx0 <= x <= bx1 and by0 <= y <= by1:
                return sec_idx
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
        if self._hit_toggle_btn(px, py) is not None:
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
        doc = proj.edls[self._selected_edl_idx]
        total = doc.total_duration_sec
        if total <= 0:
            return
        local_sec = max(0.0, min(total, (x - PAD_X) / max(1.0, self._bot_px_per_sec)))
        global_sec = self._edl_global_offset(self._selected_edl_idx) + local_sec
        self._on_seek(global_sec)
