from __future__ import annotations

from pathlib import Path
import tkinter as tk
from typing import Callable

from edl_model import EDLDocument, EDLSegment
from project_store import ProjectDocument
from ui_theme import FONTS, M3, TIMELINE_PALETTES, make_hairline

EDGE_HIT_PX = 7
MIN_SEG_DUR = 0.2
PAD_X = 18


class DualTrackTimeline(tk.Frame):
    """Two-track Material 3 timeline:
    Top track    - Clip Overview (1 block per EDL; click to inspect, drag to reorder).
    Bottom track - EDL View (slices + keyframes + drag-edge trim/extend for selected clip).
    """

    def __init__(
        self,
        parent: tk.Widget,
        get_project: Callable[[], ProjectDocument],
        on_select_edl: Callable[[int], None],
        on_reorder_edl: Callable[[int, int], None],
        on_select_section: Callable[[int, int, float | None], None],
        on_seek: Callable[[float], None],
        on_segment_trimmed: Callable[[int, int], None],
    ) -> None:
        super().__init__(parent, bg=M3["surface"])
        self._get_project = get_project
        self._on_select_edl = on_select_edl
        self._on_reorder_edl = on_reorder_edl
        self._on_select_section = on_select_section
        self._on_seek = on_seek
        self._on_segment_trimmed = on_segment_trimmed

        self._blocked = False
        self._selected_edl_idx = -1
        self._selected_sec_idx = -1
        self._playhead_sec = 0.0

        # Top track geometry & drag-reorder state
        self._top_boxes: list[tuple[float, float, int]] = []  # (x0, x1, edl_idx)
        self._drag_edl_idx: int | None = None
        self._drag_edl_start_x = 0.0
        self._drag_edl_moved = False
        self._drop_insert_idx: int | None = None

        # Bottom track geometry & drag-trim/extend state
        self._bot_boxes: list[tuple[float, float, int, float, float]] = []  # (x0, x1, sec_idx, start_in_edl, end_in_edl)
        self._bot_scale_total = 0.0
        self._trim_mode: str | None = None  # "left" | "right" | None
        self._trim_sec_idx: int | None = None
        self._trim_start_x = 0.0
        self._trim_orig_in = 0.0
        self._trim_orig_out = 0.0
        self._trim_max_dur: float | None = None
        self._trim_changed = False

        self._build_ui()

    def _build_ui(self) -> None:
        # Top track header
        top_hdr = tk.Frame(self, bg=M3["surface_low"], padx=14, pady=3)
        top_hdr.pack(fill=tk.X)
        tk.Label(
            top_hdr,
            text="CLIP OVERVIEW",
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7, "bold"),
        ).pack(side=tk.LEFT)
        tk.Label(
            top_hdr,
            text="Click to open EDL  ·  Drag to reorder",
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7),
        ).pack(side=tk.RIGHT)

        self._top_canvas = tk.Canvas(self, height=62, bg=M3["surface"], highlightthickness=0, bd=0)
        self._top_canvas.pack(fill=tk.X, expand=False)
        self._top_canvas.bind("<Configure>", lambda _e: self.redraw())
        self._top_canvas.bind("<ButtonPress-1>", self._on_top_press)
        self._top_canvas.bind("<B1-Motion>", self._on_top_drag)
        self._top_canvas.bind("<ButtonRelease-1>", self._on_top_release)

        make_hairline(self, "h").pack(fill=tk.X)

        # Bottom track header
        bot_hdr = tk.Frame(self, bg=M3["surface_low"], padx=14, pady=3)
        bot_hdr.pack(fill=tk.X)
        self._bot_title_var = tk.StringVar(value="EDL VIEW")
        tk.Label(
            bot_hdr,
            textvariable=self._bot_title_var,
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7, "bold"),
        ).pack(side=tk.LEFT)
        self._bot_hint_var = tk.StringVar(value="Select a clip above to view slices & keyframes")
        tk.Label(
            bot_hdr,
            textvariable=self._bot_hint_var,
            bg=M3["surface_low"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7),
        ).pack(side=tk.RIGHT)

        self._bot_canvas = tk.Canvas(self, height=96, bg=M3["surface"], highlightthickness=0, bd=0)
        self._bot_canvas.pack(fill=tk.BOTH, expand=True)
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
    ) -> None:
        self._blocked = blocked
        self._selected_edl_idx = selected_edl_idx
        self._selected_sec_idx = selected_sec_idx
        self._playhead_sec = playhead_sec
        self.redraw()

    def redraw(self) -> None:
        self._draw_top()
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
        w, h = max(1, c.winfo_width()), max(1, c.winfo_height())

        if self._blocked:
            c.create_text(
                w // 2,
                h // 2,
                text="Timeline locked while analyzing sources…",
                fill=M3["on_surface_muted"],
                font=FONTS["body"],
            )
            return

        proj = self._get_project()
        total = proj.total_duration_sec
        if not proj.edls or total <= 0:
            c.create_text(
                w // 2,
                h // 2,
                text="No clips on timeline yet.",
                fill=M3["on_surface_dim"],
                font=FONTS["caption"],
            )
            return

        usable_w = max(1, w - PAD_X * 2)
        y0, y1 = 8, h - 10

        for start, end, edl_idx, doc in proj.edl_ranges():
            x0 = PAD_X + (start / total) * usable_w
            x1 = PAD_X + (end / total) * usable_w
            draw_x1 = max(x0 + 6, x1 - 2)
            self._top_boxes.append((x0, draw_x1, edl_idx))

            color = TIMELINE_PALETTES[edl_idx % len(TIMELINE_PALETTES)][0]
            is_sel = edl_idx == self._selected_edl_idx
            is_dragging = self._drag_edl_moved and edl_idx == self._drag_edl_idx
            fill = M3["surface_highest"] if is_dragging else color
            outline = M3["primary"] if is_sel else M3["surface"]
            c.create_rectangle(
                x0 + 1, y0, draw_x1, y1,
                fill=fill,
                outline=outline,
                width=2 if is_sel else 1,
            )
            label = doc.name or (doc.path.stem if doc.path else f"Clip {edl_idx + 1}")
            if draw_x1 - x0 > 58:
                c.create_text(
                    x0 + 10, (y0 + y1) / 2 - 7,
                    text=label,
                    anchor=tk.W,
                    fill=M3["on_surface"],
                    font=FONTS["label"],
                )
                c.create_text(
                    x0 + 10, (y0 + y1) / 2 + 9,
                    text=f"{doc.total_duration_sec:.1f}s · {len(doc.segments)} slice(s)",
                    anchor=tk.W,
                    fill=M3["on_surface_muted"],
                    font=FONTS["mono_sm"],
                )

        # Drop indicator bar while dragging to reorder
        if self._drag_edl_moved and self._drop_insert_idx is not None:
            proj_len = len(proj.edls)
            if self._drop_insert_idx >= proj_len:
                ix = self._top_boxes[-1][1] + 2
            else:
                ix = self._top_boxes[self._drop_insert_idx][0]
            c.create_line(ix, 4, ix, h - 4, fill=M3["primary_hover"], width=3)

        # Playhead line on overview
        px = PAD_X + (max(0.0, min(self._playhead_sec, total)) / total) * usable_w
        c.create_line(px, 2, px, h - 2, fill=M3["playhead"], width=2)

    def _hit_top_edl(self, x: float) -> int | None:
        for x0, x1, edl_idx in self._top_boxes:
            if x0 <= x <= x1:
                return edl_idx
        return None

    def _on_top_press(self, event: tk.Event) -> None:
        if self._blocked:
            return
        idx = self._hit_top_edl(event.x)
        if idx is None:
            return
        self._drag_edl_idx = idx
        self._drag_edl_start_x = float(event.x)
        self._drag_edl_moved = False
        self._drop_insert_idx = None

    def _on_top_drag(self, event: tk.Event) -> None:
        if self._blocked or self._drag_edl_idx is None:
            return
        if abs(event.x - self._drag_edl_start_x) > 8:
            self._drag_edl_moved = True
            self._top_canvas.configure(cursor="fleur")
        if not self._drag_edl_moved:
            return
        # Find nearest slot by comparing pointer x to clip midpoints
        insert_idx = len(self._top_boxes)
        for slot, (x0, x1, _edl_idx) in enumerate(self._top_boxes):
            if event.x < (x0 + x1) / 2.0:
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

        # Plain click: select clip to show Bottom EDL View
        self._on_select_edl(from_idx)

    # ==================================================================
    # BOTTOM TRACK — EDL View (slices + keyframes + drag-edge trim/extend)
    # ==================================================================
    def _draw_bottom(self) -> None:
        c = self._bot_canvas
        c.delete("all")
        self._bot_boxes.clear()
        w, h = max(1, c.winfo_width()), max(1, c.winfo_height())

        if self._blocked:
            self._bot_title_var.set("EDL VIEW")
            self._bot_hint_var.set("Locked during analysis")
            return

        proj = self._get_project()
        if not (0 <= self._selected_edl_idx < len(proj.edls)):
            self._bot_title_var.set("EDL VIEW")
            self._bot_hint_var.set("Select a clip above to view slices & keyframes")
            c.create_text(
                w // 2,
                h // 2,
                text="Click a clip on Clip Overview above to edit its EDL slices & keyframes",
                fill=M3["on_surface_dim"],
                font=FONTS["caption"],
            )
            return

        doc: EDLDocument = proj.edls[self._selected_edl_idx]
        total = doc.total_duration_sec
        self._bot_scale_total = total
        name = doc.name or (doc.path.stem if doc.path else f"Clip {self._selected_edl_idx + 1}")
        self._bot_title_var.set(f"EDL VIEW · {name}  ({total:.1f}s)")
        self._bot_hint_var.set("Drag slice edges to extend/trim  ·  Click slice to set keyframes")

        if total <= 0 or not doc.segments:
            c.create_text(
                w // 2,
                h // 2,
                text="This clip has no EDL slices.",
                fill=M3["on_surface_dim"],
                font=FONTS["caption"],
            )
            return

        usable_w = max(1, w - PAD_X * 2)
        ruler_y = 20
        y0, y1 = 28, h - 14

        # Ruler
        c.create_line(PAD_X, ruler_y, w - PAD_X, ruler_y, fill=M3["outline_variant"])
        step = 1.0 if total <= 20 else (2.0 if total <= 50 else (5.0 if total <= 120 else 10.0))
        t = 0.0
        while t <= total + 0.001:
            x = PAD_X + (t / total) * usable_w
            c.create_line(x, ruler_y - 4, x, ruler_y, fill=M3["outline"])
            c.create_text(x, ruler_y - 10, text=f"{t:.0f}s", fill=M3["on_surface_dim"], font=FONTS["mono_sm"])
            t += step

        c.create_rectangle(PAD_X, y0, w - PAD_X, y1, fill=M3["surface_low"], outline=M3["outline_variant"])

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
            is_sel = sec_idx == self._selected_sec_idx
            c.create_rectangle(
                x0 + 1, y0 + 2, draw_x1, y1 - 2,
                fill=color,
                outline=M3["primary"] if is_sel else M3["surface"],
                width=2 if is_sel else 1,
            )

            # Subtle resize grip lines on left/right edges when wide enough
            if draw_x1 - x0 > 24:
                c.create_line(x0 + 4, y0 + 12, x0 + 4, y1 - 12, fill=M3["on_surface_muted"], width=1)
                c.create_line(draw_x1 - 3, y0 + 12, draw_x1 - 3, y1 - 12, fill=M3["on_surface_muted"], width=1)

            if draw_x1 - x0 > 64:
                c.create_text(
                    x0 + 10, y0 + 16,
                    text=seg.label,
                    anchor=tk.W,
                    fill=M3["on_surface"],
                    font=FONTS["label"],
                )
                c.create_text(
                    x0 + 10, y0 + 32,
                    text=f"{seg.in_sec:.1f}–{seg.out_sec:.1f}s · y{seg.yaw:.0f}°",
                    anchor=tk.W,
                    fill=M3["on_surface_muted"],
                    font=FONTS["mono_sm"],
                )

            if seg.keyframes and dur > 0:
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

    def _hit_bot(self, x: float) -> tuple[int, str] | None:
        for x0, x1, sec_idx, _s, _e in self._bot_boxes:
            if abs(x - x0) <= EDGE_HIT_PX:
                return sec_idx, "left"
            if abs(x - x1) <= EDGE_HIT_PX:
                return sec_idx, "right"
            if x0 <= x <= x1:
                return sec_idx, "body"
        return None

    def _on_bot_hover(self, event: tk.Event) -> None:
        if self._blocked or self._trim_mode is not None:
            return
        hit = self._hit_bot(event.x)
        if hit and hit[1] in ("left", "right"):
            self._bot_canvas.configure(cursor="sb_h_double_arrow")
        else:
            self._bot_canvas.configure(cursor="arrow")

    def _on_bot_press(self, event: tk.Event) -> None:
        if self._blocked:
            return
        proj = self._get_project()
        if not (0 <= self._selected_edl_idx < len(proj.edls)):
            return
        doc = proj.edls[self._selected_edl_idx]
        hit = self._hit_bot(event.x)
        if hit and hit[1] in ("left", "right"):
            sec_idx, mode = hit
            seg = doc.segments[sec_idx]
            self._trim_mode = mode
            self._trim_sec_idx = sec_idx
            self._trim_start_x = float(event.x)
            self._trim_orig_in = float(seg.in_sec)
            self._trim_orig_out = float(seg.out_sec)
            self._trim_max_dur = self._source_duration_for(seg)
            self._trim_changed = False
            self._on_select_section(self._selected_edl_idx, sec_idx, None)
            return

        # Click or scrub inside the selected EDL
        self._seek_bot(event.x)

    def _on_bot_drag(self, event: tk.Event) -> None:
        if self._blocked:
            return
        if self._trim_mode is not None and self._trim_sec_idx is not None:
            proj = self._get_project()
            if not (0 <= self._selected_edl_idx < len(proj.edls)):
                return
            doc = proj.edls[self._selected_edl_idx]
            if not (0 <= self._trim_sec_idx < len(doc.segments)):
                return
            seg = doc.segments[self._trim_sec_idx]
            w = max(1, self._bot_canvas.winfo_width())
            usable_w = max(1, w - PAD_X * 2)
            total = max(0.5, self._bot_scale_total)
            dt = ((float(event.x) - self._trim_start_x) / usable_w) * total

            if self._trim_mode == "left":
                new_in = max(0.0, min(self._trim_orig_in + dt, self._trim_orig_out - MIN_SEG_DUR))
                if abs(new_in - seg.in_sec) > 0.005:
                    seg.in_sec = round(new_in, 2)
                    self._trim_changed = True
            else:
                upper = self._trim_max_dur if self._trim_max_dur is not None else (self._trim_orig_out + 60.0)
                new_out = max(self._trim_orig_in + MIN_SEG_DUR, min(self._trim_orig_out + dt, upper))
                if abs(new_out - seg.out_sec) > 0.005:
                    seg.out_sec = round(new_out, 2)
                    self._trim_changed = True

            self.redraw()
            return

        self._seek_bot(event.x)

    def _on_bot_release(self, _event: tk.Event) -> None:
        if self._trim_mode is not None:
            edl_idx = self._selected_edl_idx
            sec_idx = self._trim_sec_idx
            changed = self._trim_changed
            self._trim_mode = None
            self._trim_sec_idx = None
            self._trim_changed = False
            self._bot_canvas.configure(cursor="arrow")
            if changed and sec_idx is not None:
                self._on_segment_trimmed(edl_idx, sec_idx)

    def _seek_bot(self, x: float) -> None:
        proj = self._get_project()
        if not (0 <= self._selected_edl_idx < len(proj.edls)):
            return
        doc = proj.edls[self._selected_edl_idx]
        total = doc.total_duration_sec
        if total <= 0:
            return
        w = max(1, self._bot_canvas.winfo_width())
        usable_w = max(1, w - PAD_X * 2)
        ratio = max(0.0, min(1.0, (x - PAD_X) / usable_w))
        global_sec = self._edl_global_offset(self._selected_edl_idx) + ratio * total
        self._on_seek(global_sec)
