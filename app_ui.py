from __future__ import annotations

from pathlib import Path
import sys
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

from edl_model import EDLDocument, EDLSegment, load_edl, save_edl
from osv_renderer import OpenOSVRenderer, RenderRequest, RenderResult


BG = "#12141a"
PANEL = "#1b1f29"
CARD = "#232836"
BORDER = "#2e3546"
TEXT = "#eaeef5"
MUTED = "#9aa8bc"
ACCENT = "#5ea1ff"
PLAYHEAD = "#ff5c5c"

CLIP_COLORS = [
    "#2f5d8a",
    "#3a6b68",
    "#6b4f82",
    "#82643a",
    "#476b4c",
    "#7a4559",
]


class OSVAgentEditApp:
    def __init__(self, root: tk.Tk, initial_edl: str | None = None) -> None:
        self.root = root
        self.root.title("OSVAgentEdit — OpenOSV EDL Previewer")
        self.root.geometry("1280x780")
        self.root.minsize(960, 620)
        self.root.configure(bg=BG)

        self.doc: EDLDocument | None = None
        self.selected_index: int = -1
        self.playhead_sec: float = 0.0
        self._req_id: int = 0
        self._current_image_path: str | None = None
        self._photo: ImageTk.PhotoImage | None = None
        self._scrub_after_id: str | None = None
        self._updating_controls = False

        self.renderer = OpenOSVRenderer(on_result=self._on_render_result_bg)

        self._setup_styles()
        self._build_layout()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Left>", lambda _e: self._step_sec(-1.0))
        self.root.bind("<Right>", lambda _e: self._step_sec(1.0))
        self.root.bind("<Control-o>", lambda _e: self._open_edl_dialog())
        self.root.bind("<Control-s>", lambda _e: self._save_edl())

        if initial_edl and Path(initial_edl).is_file():
            self.load_edl_file(initial_edl)
        else:
            default_sample = Path(r"E:\Osaka2026\FinalClip\test_0011\reframe_plan.json")
            if default_sample.is_file():
                self.load_edl_file(str(default_sample))
            self._update_tool_status()

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=PANEL, foreground=TEXT, fieldbackground=CARD)
        style.configure("TFrame", background=PANEL)
        style.configure("BG.TFrame", background=BG)
        style.configure("TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI", 9))
        style.configure("Muted.TLabel", background=PANEL, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Header.TLabel", background=PANEL, foreground=ACCENT, font=("Segoe UI", 10, "bold"))
        style.configure("TButton", background=CARD, foreground=TEXT, borderwidth=1, padding=(8, 4))
        style.map("TButton", background=[("active", "#323a4f")])
        style.configure("Accent.TButton", background="#2d5f9a", foreground="#ffffff", padding=(10, 4))
        style.map("Accent.TButton", background=[("active", "#3b76bd")])
        style.configure("TCheckbutton", background=PANEL, foreground=TEXT)
        style.map("TCheckbutton", background=[("active", PANEL)])

    def _build_layout(self) -> None:
        # Top toolbar
        toolbar = ttk.Frame(self.root, padding=(10, 8))
        toolbar.pack(side=tk.TOP, fill=tk.X)

        ttk.Button(toolbar, text="Open EDL…", style="Accent.TButton", command=self._open_edl_dialog).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(toolbar, text="Save EDL", command=self._save_edl).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(toolbar, text="Set osvtool…", command=self._pick_osvtool).pack(side=tk.LEFT, padx=(0, 14))

        ttk.Label(toolbar, text="Preview:").pack(side=tk.LEFT, padx=(0, 4))
        self.size_var = tk.StringVar(value="640x360")
        size_cb = ttk.Combobox(toolbar, textvariable=self.size_var, values=("480x270", "640x360", "960x540"), width=9, state="readonly")
        size_cb.pack(side=tk.LEFT, padx=(0, 10))
        size_cb.bind("<<ComboboxSelected>>", lambda _e: self._schedule_render(immediate=True))

        self.use_proxy_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(toolbar, text="Prefer .LRF proxy", variable=self.use_proxy_var, command=lambda: self._schedule_render(immediate=True)).pack(side=tk.LEFT, padx=(0, 10))

        ttk.Button(toolbar, text="Clear Cache", command=self._clear_cache).pack(side=tk.LEFT, padx=(0, 10))

        self.tool_status_var = tk.StringVar(value="")
        ttk.Label(toolbar, textvariable=self.tool_status_var, style="Muted.TLabel").pack(side=tk.RIGHT)

        # Vertical PanedWindow: (Left+Right top) / (Bottom timeline)
        main_vpane = tk.PanedWindow(self.root, orient=tk.VERTICAL, bg=BG, sashwidth=6, sashrelief=tk.FLAT, bd=0)
        main_vpane.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        # Horizontal PanedWindow: Left (Sources) | Right (Preview)
        top_hpane = tk.PanedWindow(main_vpane, orient=tk.HORIZONTAL, bg=BG, sashwidth=6, sashrelief=tk.FLAT, bd=0)
        main_vpane.add(top_hpane, minsize=340, stretch="always")

        # LEFT PANEL — Sources
        left_frame = ttk.Frame(top_hpane, padding=10)
        top_hpane.add(left_frame, minsize=280, width=360)

        ttk.Label(left_frame, text="SOURCES / EDL CLIPS", style="Header.TLabel").pack(anchor=tk.W, pady=(0, 6))
        self.edl_name_var = tk.StringVar(value="No EDL loaded")
        ttk.Label(left_frame, textvariable=self.edl_name_var, style="Muted.TLabel").pack(anchor=tk.W, pady=(0, 8))

        list_container = ttk.Frame(left_frame)
        list_container.pack(fill=tk.BOTH, expand=True)

        self.source_list = tk.Listbox(
            list_container,
            bg=CARD,
            fg=TEXT,
            selectbackground="#2d5f9a",
            selectforeground="#ffffff",
            highlightthickness=1,
            highlightbackground=BORDER,
            highlightcolor=ACCENT,
            borderwidth=0,
            activestyle="none",
            font=("Consolas", 9),
        )
        sb = ttk.Scrollbar(list_container, orient=tk.VERTICAL, command=self.source_list.yview)
        self.source_list.configure(yscrollcommand=sb.set)
        self.source_list.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.source_list.bind("<<ListboxSelect>>", self._on_source_select)

        ttk.Label(left_frame, text="Clip details", style="Muted.TLabel").pack(anchor=tk.W, pady=(10, 4))
        self.details_text = tk.Text(
            left_frame,
            height=7,
            wrap=tk.WORD,
            bg=CARD,
            fg="#d5deec",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("Segoe UI", 9),
            padx=8,
            pady=6,
            state=tk.DISABLED,
        )
        self.details_text.pack(fill=tk.X)

        # RIGHT PANEL — Preview + Reframe controls
        right_frame = ttk.Frame(top_hpane, padding=10)
        top_hpane.add(right_frame, minsize=480)

        hdr_row = ttk.Frame(right_frame)
        hdr_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(hdr_row, text="PREVIEW", style="Header.TLabel").pack(side=tk.LEFT)
        self.render_status_var = tk.StringVar(value="Idle")
        ttk.Label(hdr_row, textvariable=self.render_status_var, style="Muted.TLabel").pack(side=tk.RIGHT)

        self.preview_canvas = tk.Canvas(right_frame, bg="#0b0d12", highlightthickness=1, highlightbackground=BORDER)
        self.preview_canvas.pack(fill=tk.BOTH, expand=True)
        self.preview_canvas.bind("<Configure>", lambda _e: self._redraw_preview_image())

        # Reframe controls bar under preview
        ctrl_frame = ttk.Frame(right_frame, padding=(0, 8, 0, 0))
        ctrl_frame.pack(fill=tk.X)

        self.yaw_var = tk.DoubleVar(value=180.0)
        self.pitch_var = tk.DoubleVar(value=0.0)
        self.fov_var = tk.DoubleVar(value=115.0)
        self.stab_var = tk.StringVar(value="horizon")

        self._add_slider(ctrl_frame, "Yaw", self.yaw_var, -180, 180, 0)
        self._add_slider(ctrl_frame, "Pitch", self.pitch_var, -90, 90, 1)
        self._add_slider(ctrl_frame, "FOV", self.fov_var, 50, 140, 2)

        stab_col = ttk.Frame(ctrl_frame)
        stab_col.grid(row=0, column=3, sticky="ew", padx=(8, 0))
        ttk.Label(stab_col, text="Stab", style="Muted.TLabel").pack(anchor=tk.W)
        stab_cb = ttk.Combobox(
            stab_col,
            textvariable=self.stab_var,
            values=("off", "horizon", "full", "smooth", "smooth-horizon"),
            width=12,
            state="readonly",
        )
        stab_cb.pack(anchor=tk.W, pady=(4, 0))
        stab_cb.bind("<<ComboboxSelected>>", lambda _e: self._on_reframe_changed())

        for c in range(3):
            ctrl_frame.columnconfigure(c, weight=1)

        # BOTTOM PANEL — EDL Timeline
        bottom_frame = ttk.Frame(main_vpane, padding=10)
        main_vpane.add(bottom_frame, minsize=185, height=220)

        transport = ttk.Frame(bottom_frame)
        transport.pack(fill=tk.X, pady=(0, 8))

        ttk.Label(transport, text="EDL TIMELINE", style="Header.TLabel").pack(side=tk.LEFT, padx=(0, 14))
        ttk.Button(transport, text="|<", width=3, command=lambda: self._set_playhead(0.0)).pack(side=tk.LEFT, padx=2)
        ttk.Button(transport, text="-1s", width=4, command=lambda: self._step_sec(-1.0)).pack(side=tk.LEFT, padx=2)
        ttk.Button(transport, text="-1f", width=4, command=lambda: self._step_frames(-1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(transport, text="+1f", width=4, command=lambda: self._step_frames(1)).pack(side=tk.LEFT, padx=2)
        ttk.Button(transport, text="+1s", width=4, command=lambda: self._step_sec(1.0)).pack(side=tk.LEFT, padx=2)
        ttk.Button(transport, text=">|", width=3, command=self._jump_end).pack(side=tk.LEFT, padx=2)

        self.timecode_var = tk.StringVar(value="00:00.000 / 00:00.000  |  frame —")
        ttk.Label(transport, textvariable=self.timecode_var, font=("Consolas", 10)).pack(side=tk.RIGHT)

        self.timeline_canvas = tk.Canvas(
            bottom_frame,
            height=130,
            bg="#0e1117",
            highlightthickness=1,
            highlightbackground=BORDER,
        )
        self.timeline_canvas.pack(fill=tk.BOTH, expand=True)
        self.timeline_canvas.bind("<Configure>", lambda _e: self._draw_timeline())
        self.timeline_canvas.bind("<Button-1>", self._on_timeline_pointer)
        self.timeline_canvas.bind("<B1-Motion>", self._on_timeline_pointer)

    def _add_slider(self, parent: ttk.Frame, label: str, var: tk.DoubleVar, lo: float, hi: float, col: int) -> None:
        box = ttk.Frame(parent)
        box.grid(row=0, column=col, sticky="ew", padx=(0, 10))
        top = ttk.Frame(box)
        top.pack(fill=tk.X)
        ttk.Label(top, text=label, style="Muted.TLabel").pack(side=tk.LEFT)
        val_lbl = ttk.Label(top, text=f"{var.get():.0f}°", font=("Consolas", 9))
        val_lbl.pack(side=tk.RIGHT)

        def on_slide(_v: str) -> None:
            val_lbl.configure(text=f"{var.get():.0f}°")
            if not self._updating_controls:
                self._on_reframe_changed()

        scale = tk.Scale(
            box,
            from_=lo,
            to=hi,
            orient=tk.HORIZONTAL,
            variable=var,
            showvalue=False,
            resolution=1,
            bg=PANEL,
            fg=TEXT,
            troughcolor=CARD,
            activebackground=ACCENT,
            highlightthickness=0,
            bd=0,
            command=on_slide,
        )
        scale.pack(fill=tk.X)
        # Keep label updated when programmatic set happens
        var.trace_add("write", lambda *_: val_lbl.configure(text=f"{var.get():.0f}°"))

    def _update_tool_status(self) -> None:
        if self.renderer.osvtool_path and Path(self.renderer.osvtool_path).is_file():
            self.tool_status_var.set(f"osvtool: {self.renderer.osvtool_path}")
        else:
            self.tool_status_var.set("osvtool: NOT FOUND")

    def _pick_osvtool(self) -> None:
        ftypes = [("osvtool executable", "osvtool.exe osvtool *")] if sys.platform == "win32" else [("All files", "*")]
        chosen = filedialog.askopenfilename(title="Select OpenOSV osvtool executable", filetypes=ftypes)
        if chosen:
            self.renderer.set_osvtool(chosen)
            self._update_tool_status()
            self._schedule_render(immediate=True)

    def _open_edl_dialog(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Open EDL / Reframe Plan JSON",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if chosen:
            self.load_edl_file(chosen)

    def load_edl_file(self, path: str) -> None:
        try:
            self.doc = load_edl(path)
        except Exception as exc:
            messagebox.showerror("Failed to load EDL", str(exc))
            return
        self.edl_name_var.set(f"{self.doc.path.name} ({len(self.doc.segments)} clips, {self.doc.total_duration_sec:.2f}s)")
        self._populate_source_list()
        self.playhead_sec = 0.0
        if self.doc.segments:
            self._select_segment(0, jump_playhead=True)
        self._draw_timeline()
        self._update_tool_status()

    def _save_edl(self) -> None:
        if not self.doc:
            return
        try:
            out = save_edl(self.doc)
            self.render_status_var.set(f"Saved {out.name}")
        except Exception as exc:
            messagebox.showerror("Save failed", str(exc))

    def _clear_cache(self) -> None:
        self.renderer.clear_cache()
        self.render_status_var.set("Cache cleared")

    def _populate_source_list(self) -> None:
        self.source_list.delete(0, tk.END)
        if not self.doc:
            return
        for idx, seg in enumerate(self.doc.segments, start=1):
            line = f"{idx:02d}. {seg.label:<14} {seg.duration_sec:>4.1f}s  y{seg.yaw:>3.0f} f{seg.fov:>3.0f}"
            self.source_list.insert(tk.END, line)

    def _on_source_select(self, _event: tk.Event) -> None:
        sel = self.source_list.curselection()
        if not sel or not self.doc:
            return
        idx = sel[0]
        if idx != self.selected_index:
            self._select_segment(idx, jump_playhead=True)

    def _select_segment(self, idx: int, jump_playhead: bool = False) -> None:
        if not self.doc or not (0 <= idx < len(self.doc.segments)):
            return
        self.selected_index = idx
        seg = self.doc.segments[idx]

        self.source_list.selection_clear(0, tk.END)
        self.source_list.selection_set(idx)
        self.source_list.see(idx)

        self._updating_controls = True
        self.yaw_var.set(seg.yaw)
        self.pitch_var.set(seg.pitch)
        self.fov_var.set(seg.fov)
        self.stab_var.set(seg.stab)
        self._updating_controls = False

        self._update_details(seg)

        if jump_playhead:
            positions = self.doc.timeline_positions()
            start, _end, _ = positions[idx]
            self.playhead_sec = start
            self._draw_timeline()
            self._schedule_render(immediate=True)

    def _update_details(self, seg: EDLSegment) -> None:
        lines = [
            f"Clip: {seg.clip_id}",
            f"Range: {seg.in_sec:.2f}s – {seg.out_sec:.2f}s ({seg.duration_sec:.2f}s, {seg.fps:.0f} fps)",
            f"Audio: {seg.keep_audio}",
            f"Source: {Path(seg.source_path).name}",
        ]
        if seg.transcript_cue:
            lines.append(f"Cue: {seg.transcript_cue}")
        if seg.note:
            lines.append(f"Note: {seg.note}")
        self.details_text.configure(state=tk.NORMAL)
        self.details_text.delete("1.0", tk.END)
        self.details_text.insert("1.0", "\n".join(lines))
        self.details_text.configure(state=tk.DISABLED)

    def _on_reframe_changed(self) -> None:
        if not self.doc or not (0 <= self.selected_index < len(self.doc.segments)):
            return
        seg = self.doc.segments[self.selected_index]
        seg.yaw = float(self.yaw_var.get())
        seg.pitch = float(self.pitch_var.get())
        seg.fov = float(self.fov_var.get())
        seg.stab = str(self.stab_var.get())
        # Refresh compact row text in sidebar
        self.source_list.delete(self.selected_index)
        line = f"{self.selected_index + 1:02d}. {seg.label:<14} {seg.duration_sec:>4.1f}s  y{seg.yaw:>3.0f} f{seg.fov:>3.0f}"
        self.source_list.insert(self.selected_index, line)
        self.source_list.selection_set(self.selected_index)
        self._draw_timeline()
        self._schedule_render(immediate=False)

    def _draw_timeline(self) -> None:
        c = self.timeline_canvas
        c.delete("all")
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        pad_x = 16
        ruler_y = 26
        track_top = 34
        track_bot = h - 16
        usable_w = max(1, w - pad_x * 2)

        if not self.doc or self.doc.total_duration_sec <= 0:
            c.create_text(w // 2, h // 2, text="Open an EDL JSON to display timeline clips", fill=MUTED, font=("Segoe UI", 10))
            return

        total = self.doc.total_duration_sec

        # Ruler baseline & ticks
        c.create_line(pad_x, ruler_y, w - pad_x, ruler_y, fill=BORDER)
        step = 1.0 if total <= 25 else (2.0 if total <= 60 else 5.0)
        t = 0.0
        while t <= total + 0.001:
            x = pad_x + (t / total) * usable_w
            c.create_line(x, ruler_y - 6, x, ruler_y, fill="#56627a")
            c.create_text(x, ruler_y - 12, text=f"{t:.0f}s", fill=MUTED, font=("Consolas", 8))
            t += step

        # Clip blocks
        for idx, (start, end, seg) in enumerate(self.doc.timeline_positions()):
            x0 = pad_x + (start / total) * usable_w
            x1 = pad_x + (end / total) * usable_w
            color = CLIP_COLORS[idx % len(CLIP_COLORS)]
            is_sel = idx == self.selected_index
            outline = "#ffffff" if is_sel else "#12141a"
            width = 2 if is_sel else 1
            c.create_rectangle(x0 + 1, track_top, max(x0 + 4, x1 - 1), track_bot, fill=color, outline=outline, width=width)
            if x1 - x0 > 55:
                c.create_text(x0 + 8, track_top + 18, text=seg.label, anchor=tk.W, fill="#ffffff", font=("Segoe UI", 9, "bold"))
                c.create_text(x0 + 8, track_top + 36, text=f"{seg.duration_sec:.1f}s | y{seg.yaw:.0f}°", anchor=tk.W, fill="#dce6f5", font=("Consolas", 8))

        # Playhead
        px = pad_x + (max(0.0, min(self.playhead_sec, total)) / total) * usable_w
        c.create_line(px, 6, px, h - 4, fill=PLAYHEAD, width=2)
        c.create_polygon(px - 6, 4, px + 6, 4, px, 14, fill=PLAYHEAD, outline=PLAYHEAD)

    def _on_timeline_pointer(self, event: tk.Event) -> None:
        if not self.doc or self.doc.total_duration_sec <= 0:
            return
        w = max(1, self.timeline_canvas.winfo_width())
        pad_x = 16
        usable_w = max(1, w - pad_x * 2)
        ratio = max(0.0, min(1.0, (event.x - pad_x) / usable_w))
        self._set_playhead(ratio * self.doc.total_duration_sec)

    def _set_playhead(self, sec: float) -> None:
        if not self.doc:
            return
        self.playhead_sec = max(0.0, min(sec, self.doc.total_duration_sec))
        hit = self.doc.segment_at(self.playhead_sec)
        if hit:
            idx, _src_sec, _seg = hit
            if idx != self.selected_index:
                self._select_segment(idx, jump_playhead=False)
        self._draw_timeline()
        self._schedule_render(immediate=False)

    def _step_sec(self, delta: float) -> None:
        self._set_playhead(self.playhead_sec + delta)

    def _step_frames(self, delta_frames: int) -> None:
        if not self.doc:
            return
        fps = self.doc.segments[self.selected_index].fps if 0 <= self.selected_index < len(self.doc.segments) else self.doc.default_fps
        self._set_playhead(self.playhead_sec + delta_frames / max(1.0, fps))

    def _jump_end(self) -> None:
        if self.doc:
            self._set_playhead(max(0.0, self.doc.total_duration_sec - 0.02))

    def _schedule_render(self, immediate: bool = False) -> None:
        if self._scrub_after_id:
            self.root.after_cancel(self._scrub_after_id)
            self._scrub_after_id = None
        if immediate:
            self._dispatch_render()
        else:
            self._scrub_after_id = self.root.after(45, self._dispatch_render)

    def _dispatch_render(self) -> None:
        self._scrub_after_id = None
        if not self.doc:
            return
        hit = self.doc.segment_at(self.playhead_sec)
        if not hit:
            return
        _idx, src_sec, seg = hit
        frame_idx = int(round(src_sec * seg.fps))
        total = self.doc.total_duration_sec
        self.timecode_var.set(f"{self._fmt_tc(self.playhead_sec)} / {self._fmt_tc(total)}  |  src {src_sec:.2f}s (f{frame_idx})")

        self._req_id += 1
        req = RenderRequest(
            request_id=self._req_id,
            source_path=seg.source_path,
            frame_index=frame_idx,
            yaw=seg.yaw,
            pitch=seg.pitch,
            roll=seg.roll,
            fov=seg.fov,
            stab=seg.stab,
            size=self.size_var.get(),
            use_proxy=self.use_proxy_var.get(),
        )
        cached = self.renderer.submit(req)
        if cached is not None:
            self._apply_render_result(cached)
        else:
            self.render_status_var.set(f"Rendering frame {frame_idx}…")

    def _on_render_result_bg(self, res: RenderResult) -> None:
        self.root.after(0, lambda: self._apply_render_result(res))

    def _apply_render_result(self, res: RenderResult) -> None:
        if res.request_id < self._req_id:
            return
        if res.error:
            self.render_status_var.set(f"Error ({res.elapsed_ms:.0f} ms)")
            self._current_image_path = None
            self.preview_canvas.delete("all")
            w = max(1, self.preview_canvas.winfo_width())
            h = max(1, self.preview_canvas.winfo_height())
            self.preview_canvas.create_text(w // 2, h // 2, text=res.error, fill="#fca5a5", width=max(100, w - 40), font=("Consolas", 9))
            return
        if res.image_path:
            self._current_image_path = res.image_path
            tag = "CACHE" if res.cache_hit else "OSV"
            self.render_status_var.set(f"{tag} · {res.elapsed_ms:.0f} ms · {res.backend}")
            self._redraw_preview_image()

    def _redraw_preview_image(self) -> None:
        if not self._current_image_path or not Path(self._current_image_path).is_file():
            return
        cw = max(10, self.preview_canvas.winfo_width())
        ch = max(10, self.preview_canvas.winfo_height())
        with Image.open(self._current_image_path) as im:
            iw, ih = im.size
            scale = min(cw / iw, ch / ih)
            nw = max(1, int(iw * scale))
            nh = max(1, int(ih * scale))
            resized = im.resize((nw, nh), Image.Resampling.BILINEAR)
            self._photo = ImageTk.PhotoImage(resized)
        self.preview_canvas.delete("all")
        self.preview_canvas.create_image(cw // 2, ch // 2, image=self._photo, anchor=tk.CENTER)

    @staticmethod
    def _fmt_tc(sec: float) -> str:
        m, s = divmod(max(0.0, sec), 60.0)
        return f"{int(m):02d}:{s:06.3f}"

    def _on_close(self) -> None:
        self.renderer.shutdown()
        self.root.destroy()
