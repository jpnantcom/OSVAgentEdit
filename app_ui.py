from __future__ import annotations

from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageTk

try:
    from tkinterdnd2 import DND_FILES
except ImportError:
    DND_FILES = None  # type: ignore[assignment]

from contact_card import build_contact_card
from contact_sheet_view import ContactSheetView
from edl_model import EDLDocument, EDLSegment, load_edl
from osv_renderer import OpenOSVRenderer, RenderRequest, RenderResult
from project_store import ProjectDocument, SourceMediaItem, load_project, save_project

SUPPORTED_MEDIA_EXTS = {".osv", ".mp4", ".mov", ".mkv", ".avi", ".m4v", ".lrf"}


BG = "#12141a"
PANEL = "#1b1f29"
CARD = "#232836"
BORDER = "#2e3546"
TEXT = "#eaeef5"
MUTED = "#9aa8bc"
ACCENT = "#5ea1ff"
PLAYHEAD = "#ff5c5c"

# Distinct color palettes grouped by EDL index on the timeline
EDL_PALETTES = [
    ("#2f5d8a", "#3c72a6"),
    ("#356e62", "#428576"),
    ("#6b4f82", "#81619c"),
    ("#82643a", "#997748"),
    ("#476b4c", "#58825d"),
    ("#7a4559", "#94566d"),
]


class OSVAgentEditApp:
    def __init__(self, root: tk.Tk, initial_path: str | None = None) -> None:
        self.root = root
        self.root.title("OSVAgentEdit — Multi-EDL OpenOSV Project Editor")
        self.root.geometry("1320x800")
        self.root.minsize(980, 640)
        self.root.configure(bg=BG)

        self.project = ProjectDocument()
        self.selected_edl_idx: int = -1
        self.selected_sec_idx: int = -1
        self.playhead_sec: float = 0.0
        self._req_id: int = 0
        self._current_image_path: str | None = None
        self._photo: ImageTk.PhotoImage | None = None
        self._scrub_after_id: str | None = None
        self._updating_controls = False
        self._tree_item_map: dict[str, tuple[int, int]] = {}  # iid -> (edl_idx, sec_idx or -1)
        self._sec_to_iid: dict[tuple[int, int], str] = {}
        self.selected_src_idx: int = -1
        self._src_iid_to_idx: dict[str, int] = {}
        self._analyzing_sources = False

        self.renderer = OpenOSVRenderer(on_result=self._on_render_result_bg)

        self._setup_styles()
        self._build_layout()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Left>", lambda _e: self._step_sec(-1.0))
        self.root.bind("<Right>", lambda _e: self._step_sec(1.0))
        self.root.bind("<Control-o>", lambda _e: self._open_project_dialog())
        self.root.bind("<Control-s>", lambda _e: self._save_project())

        if initial_path and Path(initial_path).is_file():
            p = Path(initial_path)
            if p.suffix.lower() == ".duckdb":
                self.load_project_file(str(p))
            else:
                self.add_edl_files([str(p)])
        else:
            # Load sample EDL(s) if available so user sees the tree immediately
            sample = Path(r"E:\Osaka2026\FinalClip\test_0011\reframe_plan.json")
            if sample.is_file():
                self.add_edl_files([str(sample)])
        self._update_tool_status()

    def _setup_styles(self) -> None:
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", background=PANEL, foreground=TEXT, fieldbackground=CARD)
        style.configure("TFrame", background=PANEL)
        style.configure("TLabel", background=PANEL, foreground=TEXT, font=("Segoe UI", 9))
        style.configure("Muted.TLabel", background=PANEL, foreground=MUTED, font=("Segoe UI", 9))
        style.configure("Header.TLabel", background=PANEL, foreground=ACCENT, font=("Segoe UI", 10, "bold"))
        style.configure("TButton", background=CARD, foreground=TEXT, borderwidth=1, padding=(8, 4))
        style.map("TButton", background=[("active", "#323a4f")])
        style.configure("Accent.TButton", background="#2d5f9a", foreground="#ffffff", padding=(10, 4))
        style.map("Accent.TButton", background=[("active", "#3b76bd")])
        style.configure("TCheckbutton", background=PANEL, foreground=TEXT)
        style.map("TCheckbutton", background=[("active", PANEL)])

        style.configure(
            "Dark.Treeview",
            background=CARD,
            foreground=TEXT,
            fieldbackground=CARD,
            borderwidth=0,
            rowheight=24,
            font=("Consolas", 9),
        )
        style.map(
            "Dark.Treeview",
            background=[("selected", "#2d5f9a")],
            foreground=[("selected", "#ffffff")],
        )
        style.configure(
            "Dark.Treeview.Heading",
            background=PANEL,
            foreground=MUTED,
            relief="flat",
            font=("Segoe UI", 8, "bold"),
        )
        style.configure("Dark.TNotebook", background=PANEL, borderwidth=0)
        style.configure(
            "Dark.TNotebook.Tab",
            background=CARD,
            foreground=MUTED,
            padding=(12, 5),
            font=("Segoe UI", 9, "bold"),
        )
        style.map(
            "Dark.TNotebook.Tab",
            background=[("selected", "#2d5f9a")],
            foreground=[("selected", "#ffffff")],
        )

    def _build_layout(self) -> None:
        # Top toolbar
        toolbar = ttk.Frame(self.root, padding=(10, 8))
        toolbar.pack(side=tk.TOP, fill=tk.X)

        ttk.Button(toolbar, text="Open Project…", command=self._open_project_dialog).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(toolbar, text="Save Project", style="Accent.TButton", command=self._save_project).pack(side=tk.LEFT, padx=(0, 10))
        ttk.Button(toolbar, text="Add EDL…", command=self._add_edl_dialog).pack(side=tk.LEFT, padx=(0, 6))
        ttk.Button(toolbar, text="Remove EDL", command=self._remove_selected_edl).pack(side=tk.LEFT, padx=(0, 12))
        ttk.Button(toolbar, text="Set osvpy.dll…", command=self._pick_osvpy_dll).pack(side=tk.LEFT, padx=(0, 12))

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

        # Main vertical split: (Left+Right) / Timeline
        main_vpane = tk.PanedWindow(self.root, orient=tk.VERTICAL, bg=BG, sashwidth=6, sashrelief=tk.FLAT, bd=0)
        main_vpane.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        top_hpane = tk.PanedWindow(main_vpane, orient=tk.HORIZONTAL, bg=BG, sashwidth=6, sashrelief=tk.FLAT, bd=0)
        main_vpane.add(top_hpane, minsize=340, stretch="always")

        # LEFT PANEL — Tabbed Sources & EDL
        left_host = ttk.Frame(top_hpane, padding=6)
        top_hpane.add(left_host, minsize=340, width=430)

        self.project_status_var = tk.StringVar(value="Untitled Project (unsaved)")
        ttk.Label(left_host, textvariable=self.project_status_var, style="Muted.TLabel").pack(anchor=tk.W, padx=4, pady=(2, 6))

        self.left_notebook = ttk.Notebook(left_host, style="Dark.TNotebook")
        self.left_notebook.pack(fill=tk.BOTH, expand=True)

        # --- TAB 1: SOURCES (File picker + drag/drop + Whisper contact card) ---
        src_frame = ttk.Frame(self.left_notebook, padding=8)
        self.left_notebook.add(src_frame, text="Sources")

        src_btns = ttk.Frame(src_frame)
        src_btns.pack(fill=tk.X, pady=(0, 6))
        ttk.Button(src_btns, text="Add Files…", command=self._add_source_files_dialog).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(src_btns, text="Add Folder…", command=self._add_source_folder_dialog).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(src_btns, text="Remove", command=self._remove_selected_source).pack(side=tk.LEFT, padx=(0, 6))
        self.analyze_btn = ttk.Button(src_btns, text="Analyze (Whisper)", style="Accent.TButton", command=self._analyze_sources_clicked)
        self.analyze_btn.pack(side=tk.RIGHT)

        dnd_hint = (
            "Drop .OSV / .MP4 / .MOV files or folders here\n(or click to browse)"
            if DND_FILES is not None and hasattr(self.root, "drop_target_register")
            else "Click to browse .OSV / .MP4 / .MOV files\n(install tkinterdnd2 to enable drag & drop)"
        )
        self.drop_zone = tk.Label(
            src_frame,
            text=dnd_hint,
            bg=CARD,
            fg=MUTED,
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=ACCENT if DND_FILES is not None else BORDER,
            pady=10,
            cursor="hand2",
            font=("Segoe UI", 8),
        )
        self.drop_zone.pack(fill=tk.X, pady=(0, 6))
        self.drop_zone.bind("<Button-1>", lambda _e: self._add_source_files_dialog())

        src_tree_container = ttk.Frame(src_frame)
        src_tree_container.pack(fill=tk.BOTH, expand=True)

        self.src_tree = ttk.Treeview(
            src_tree_container,
            style="Dark.Treeview",
            columns=("dur", "speech", "silence", "status"),
            show="tree headings",
            selectmode="extended",
        )
        self.src_tree.heading("#0", text="Source File", anchor=tk.W)
        self.src_tree.heading("dur", text="Dur", anchor=tk.E)
        self.src_tree.heading("speech", text="Speech", anchor=tk.E)
        self.src_tree.heading("silence", text="Silence", anchor=tk.E)
        self.src_tree.heading("status", text="Status", anchor=tk.CENTER)
        self.src_tree.column("#0", width=165, stretch=True)
        self.src_tree.column("dur", width=50, anchor=tk.E, stretch=False)
        self.src_tree.column("speech", width=52, anchor=tk.E, stretch=False)
        self.src_tree.column("silence", width=52, anchor=tk.E, stretch=False)
        self.src_tree.column("status", width=66, anchor=tk.CENTER, stretch=False)
        self.src_tree.tag_configure("ready", foreground="#86efac")
        self.src_tree.tag_configure("ready_warn", foreground="#fcd34d")
        self.src_tree.tag_configure("error", foreground="#fca5a5")
        self.src_tree.tag_configure("analyzing", foreground=ACCENT)
        self.src_tree.tag_configure("pending", foreground=TEXT)

        src_sb = ttk.Scrollbar(src_tree_container, orient=tk.VERTICAL, command=self.src_tree.yview)
        self.src_tree.configure(yscrollcommand=src_sb.set)
        self.src_tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        src_sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.src_tree.bind("<<TreeviewSelect>>", self._on_source_select)

        if DND_FILES is not None and hasattr(self.drop_zone, "drop_target_register"):
            for widget in (self.drop_zone, self.src_tree):
                try:
                    widget.drop_target_register(DND_FILES)
                    widget.dnd_bind("<<Drop>>", self._on_drop_files)
                except tk.TclError:
                    pass

        self.source_status_var = tk.StringVar(value="0 source clip(s)")
        ttk.Label(src_frame, textvariable=self.source_status_var, style="Muted.TLabel").pack(anchor=tk.W, pady=(6, 3))

        self.src_details_text = tk.Text(
            src_frame,
            height=9,
            wrap=tk.WORD,
            bg=CARD,
            fg="#d5deec",
            borderwidth=0,
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("Consolas", 8),
            padx=8,
            pady=6,
            state=tk.DISABLED,
        )
        self.src_details_text.pack(fill=tk.X)

        # --- TAB 2: EDL (Existing EDL Tree & Section details) ---
        left_frame = ttk.Frame(self.left_notebook, padding=8)
        self.left_notebook.add(left_frame, text="EDL")

        ttk.Label(left_frame, text="PROJECT / EDL SECTIONS", style="Header.TLabel").pack(anchor=tk.W, pady=(0, 6))

        tree_container = ttk.Frame(left_frame)
        tree_container.pack(fill=tk.BOTH, expand=True)

        self.tree = ttk.Treeview(
            tree_container,
            style="Dark.Treeview",
            columns=("meta",),
            show="tree headings",
            selectmode="browse",
        )
        self.tree.heading("#0", text="EDL / Section", anchor=tk.W)
        self.tree.heading("meta", text="Dur / Reframe", anchor=tk.E)
        self.tree.column("#0", width=220, stretch=True)
        self.tree.column("meta", width=115, anchor=tk.E, stretch=False)

        self.tree.tag_configure("edl_node", foreground=ACCENT, font=("Segoe UI", 9, "bold"))
        self.tree.tag_configure("sec_node", foreground=TEXT, font=("Consolas", 9))

        sb = ttk.Scrollbar(tree_container, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        ttk.Label(left_frame, text="Section details", style="Muted.TLabel").pack(anchor=tk.W, pady=(10, 4))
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

        # RIGHT PANEL — Tabbed Preview & Native Contact Sheet
        right_host = ttk.Frame(top_hpane, padding=6)
        top_hpane.add(right_host, minsize=500)

        self.right_notebook = ttk.Notebook(right_host, style="Dark.TNotebook")
        self.right_notebook.pack(fill=tk.BOTH, expand=True)

        right_frame = ttk.Frame(self.right_notebook, padding=8)
        self.right_notebook.add(right_frame, text="Preview")

        self.contact_sheet_view = ContactSheetView(
            self.right_notebook,
            get_dll_path=lambda: self.renderer.dll_path,
        )
        self.right_notebook.add(self.contact_sheet_view, text="Contact Sheet")

        hdr_row = ttk.Frame(right_frame)
        hdr_row.pack(fill=tk.X, pady=(0, 6))
        ttk.Label(hdr_row, text="PREVIEW", style="Header.TLabel").pack(side=tk.LEFT)
        self.render_status_var = tk.StringVar(value="Idle")
        ttk.Label(hdr_row, textvariable=self.render_status_var, style="Muted.TLabel").pack(side=tk.RIGHT)

        self.preview_canvas = tk.Canvas(right_frame, bg="#0b0d12", highlightthickness=1, highlightbackground=BORDER)
        self.preview_canvas.pack(fill=tk.BOTH, expand=True)
        self.preview_canvas.bind("<Configure>", lambda _e: self._redraw_preview_image())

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

        kf_col = ttk.Frame(ctrl_frame)
        kf_col.grid(row=0, column=4, sticky="ew", padx=(10, 0))
        self.kf_status_var = tk.StringVar(value="KF: Static")
        ttk.Label(kf_col, textvariable=self.kf_status_var, style="Muted.TLabel").pack(anchor=tk.W)
        kf_btns = ttk.Frame(kf_col)
        kf_btns.pack(anchor=tk.W, pady=(3, 0))
        ttk.Button(kf_btns, text="+ KF", width=5, command=self._add_or_update_keyframe).pack(side=tk.LEFT, padx=(0, 4))
        ttk.Button(kf_btns, text="- KF", width=5, command=self._remove_keyframe).pack(side=tk.LEFT)

        for c in range(3):
            ctrl_frame.columnconfigure(c, weight=1)

        # BOTTOM PANEL — Combined Multi-EDL Timeline
        bottom_frame = ttk.Frame(main_vpane, padding=10)
        main_vpane.add(bottom_frame, minsize=195, height=230)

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
            height=138,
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
        var.trace_add("write", lambda *_: val_lbl.configure(text=f"{var.get():.0f}°"))

    def _update_tool_status(self) -> None:
        if self.renderer.dll_path and Path(self.renderer.dll_path).is_file():
            self.tool_status_var.set(f"osvpy: {self.renderer.dll_path}")
        else:
            self.tool_status_var.set("osvpy.dll: NOT FOUND")

    def _update_project_status(self) -> None:
        name = self.project.path.name if self.project.path else f"{self.project.name} (unsaved)"
        self.project_status_var.set(
            f"{name} · {len(self.project.sources)} src · {len(self.project.edls)} EDL(s) · {self.project.total_duration_sec:.1f}s"
        )

    def _pick_osvpy_dll(self) -> None:
        ftypes = [("osvpy native library", "*.dll")] if sys.platform == "win32" else [("Shared library", "*.so *.dylib"), ("All files", "*")]
        chosen = filedialog.askopenfilename(title="Select OpenOSV osvpy native library", filetypes=ftypes)
        if chosen:
            self.renderer.set_dll_path(chosen)
            self._update_tool_status()
            self._schedule_render(immediate=True)

    def _open_project_dialog(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Open DuckDB Project",
            filetypes=[("DuckDB project", "*.duckdb"), ("All files", "*.*")],
        )
        if chosen:
            self.load_project_file(chosen)

    def load_project_file(self, path: str) -> None:
        try:
            self.project = load_project(path)
        except Exception as exc:
            messagebox.showerror("Failed to open project", str(exc))
            return
        self.selected_edl_idx = -1
        self.selected_sec_idx = -1
        self.selected_src_idx = -1
        self.playhead_sec = 0.0
        self._rebuild_sources_tree()
        self._rebuild_tree()
        self._update_project_status()
        if self.project.edls and self.project.edls[0].segments:
            self._select_section(0, 0, jump_playhead=True)
        self._draw_timeline()
        self.render_status_var.set(f"Opened {Path(path).name}")

    def _save_project(self) -> None:
        target = self.project.path
        if target is None:
            chosen = filedialog.asksaveasfilename(
                title="Save Project as DuckDB",
                defaultextension=".duckdb",
                filetypes=[("DuckDB project", "*.duckdb"), ("All files", "*.*")],
            )
            if not chosen:
                return
            target = Path(chosen)
            self.project.name = target.stem
        try:
            out = save_project(self.project, target)
            self._update_project_status()
            self.render_status_var.set(f"Saved {out.name}")
        except Exception as exc:
            messagebox.showerror("Save failed", str(exc))

    def _add_edl_dialog(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Add EDL JSON Script(s)",
            filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
        )
        if paths:
            self.add_edl_files(list(paths))

    def add_edl_files(self, paths: list[str]) -> None:
        added_any = False
        first_new_idx = len(self.project.edls)
        for p in paths:
            try:
                doc = load_edl(p)
                if not doc.name:
                    doc.name = f"EDL{len(self.project.edls) + 1} · {doc.path.stem}"
                self.project.add_edl(doc)
                added_any = True
            except Exception as exc:
                messagebox.showerror("Failed to load EDL", f"{p}\n\n{exc}")
        if not added_any:
            return
        self._rebuild_tree()
        self._update_project_status()
        if first_new_idx < len(self.project.edls) and self.project.edls[first_new_idx].segments:
            self._select_section(first_new_idx, 0, jump_playhead=True)
        self._draw_timeline()

    def _remove_selected_edl(self) -> None:
        if not (0 <= self.selected_edl_idx < len(self.project.edls)):
            return
        doc = self.project.edls[self.selected_edl_idx]
        if not messagebox.askyesno("Remove EDL", f"Remove '{doc.name}' from the project?"):
            return
        self.project.remove_edl(self.selected_edl_idx)
        self.selected_edl_idx = -1
        self.selected_sec_idx = -1
        self.playhead_sec = 0.0
        self._rebuild_tree()
        self._update_project_status()
        if self.project.edls and self.project.edls[0].segments:
            self._select_section(0, 0, jump_playhead=True)
        else:
            self._draw_timeline()
            self.preview_canvas.delete("all")

    def _clear_cache(self) -> None:
        self.renderer.clear_cache()
        self.render_status_var.set("Cache cleared")

    def _rebuild_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._tree_item_map.clear()
        self._sec_to_iid.clear()
        for edl_idx, doc in enumerate(self.project.edls):
            edl_iid = self.tree.insert(
                "",
                tk.END,
                text=f"EDL{edl_idx + 1} · {doc.path.stem if doc.path else doc.name}",
                values=(f"{doc.total_duration_sec:.1f}s ({len(doc.segments)})",),
                open=True,
                tags=("edl_node",),
            )
            self._tree_item_map[edl_iid] = (edl_idx, -1)
            for sec_idx, seg in enumerate(doc.segments):
                sec_iid = self.tree.insert(
                    edl_iid,
                    tk.END,
                    text=f"{sec_idx + 1}. {seg.label}",
                    values=(f"{seg.duration_sec:.1f}s  y{seg.yaw:.0f}°" + (f" ◆{len(seg.keyframes)}" if seg.keyframes else ""),),
                    tags=("sec_node",),
                )
                self._tree_item_map[sec_iid] = (edl_idx, sec_idx)
                self._sec_to_iid[(edl_idx, sec_idx)] = sec_iid

    def _on_tree_select(self, _event: tk.Event) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        mapped = self._tree_item_map.get(sel[0])
        if not mapped:
            return
        edl_idx, sec_idx = mapped
        if sec_idx < 0:
            self.selected_edl_idx = edl_idx
            if self.project.edls[edl_idx].segments:
                self._select_section(edl_idx, 0, jump_playhead=True)
            return
        if (edl_idx, sec_idx) != (self.selected_edl_idx, self.selected_sec_idx):
            self._select_section(edl_idx, sec_idx, jump_playhead=True)

    def _current_segment(self) -> tuple[EDLDocument, EDLSegment] | None:
        if 0 <= self.selected_edl_idx < len(self.project.edls):
            doc = self.project.edls[self.selected_edl_idx]
            if 0 <= self.selected_sec_idx < len(doc.segments):
                return doc, doc.segments[self.selected_sec_idx]
        return None

    def _select_section(self, edl_idx: int, sec_idx: int, jump_playhead: bool = False) -> None:
        if not (0 <= edl_idx < len(self.project.edls)):
            return
        doc = self.project.edls[edl_idx]
        if not (0 <= sec_idx < len(doc.segments)):
            return
        self.selected_edl_idx = edl_idx
        self.selected_sec_idx = sec_idx
        seg = doc.segments[sec_idx]

        iid = self._sec_to_iid.get((edl_idx, sec_idx))
        if iid:
            self.tree.selection_set(iid)
            self.tree.see(iid)

        self._updating_controls = True
        self.yaw_var.set(seg.yaw)
        self.pitch_var.set(seg.pitch)
        self.fov_var.set(seg.fov)
        self.stab_var.set(seg.stab)
        self._updating_controls = False

        self._refresh_kf_ui(doc, seg)

        if jump_playhead:
            self.right_notebook.select(0)
            self.playhead_sec = self.project.start_time_for(edl_idx, sec_idx)
            self._draw_timeline()
            self._schedule_render(immediate=True)

    def _update_details(self, edl_idx: int, doc: EDLDocument, seg: EDLSegment) -> None:
        lines = [
            f"EDL: EDL{edl_idx + 1} · {doc.path.name if doc.path else doc.name}",
            f"Clip: {seg.clip_id}",
            f"Range: {seg.in_sec:.2f}s – {seg.out_sec:.2f}s ({seg.duration_sec:.2f}s, {seg.fps:.0f} fps)",
            f"Audio: {seg.keep_audio} | Source: {Path(seg.source_path).name}",
        ]
        if seg.transcript_cue:
            lines.append(f"Cue: {seg.transcript_cue}")
        if seg.keyframes:
            kf_txt = ", ".join(f"{k.t_sec:.2f}s(y{k.yaw:.0f},p{k.pitch:.0f},f{k.fov:.0f})" for k in sorted(seg.keyframes, key=lambda x: x.t_sec))
            lines.append(f"Keyframes ({len(seg.keyframes)}): {kf_txt}")
        if seg.note:
            lines.append(f"Note: {seg.note}")
        self.details_text.configure(state=tk.NORMAL)
        self.details_text.delete("1.0", tk.END)
        self.details_text.insert("1.0", "\n".join(lines))
        self.details_text.configure(state=tk.DISABLED)

    def _current_local_sec(self) -> float:
        hit = self.project.segment_at(self.playhead_sec)
        if not hit:
            return 0.0
        _gidx, _edl_idx, _sec_idx, src_sec, _doc, seg = hit
        return max(0.0, min(src_sec - seg.in_sec, seg.duration_sec))

    def _refresh_kf_ui(self, doc: EDLDocument, seg: EDLSegment) -> None:
        if seg.keyframes:
            self.kf_status_var.set(f"KF: {len(seg.keyframes)} ◆")
        else:
            self.kf_status_var.set("KF: Static")
        iid = self._sec_to_iid.get((self.selected_edl_idx, self.selected_sec_idx))
        if iid:
            kf_badge = f" ◆{len(seg.keyframes)}" if seg.keyframes else ""
            self.tree.item(iid, values=(f"{seg.duration_sec:.1f}s  y{seg.yaw:.0f}°{kf_badge}",))
        self._update_details(self.selected_edl_idx, doc, seg)

    def _add_or_update_keyframe(self) -> None:
        cur = self._current_segment()
        if not cur:
            return
        doc, seg = cur
        local_sec = self._current_local_sec()
        seg.set_keyframe(local_sec, self.yaw_var.get(), self.pitch_var.get(), self.fov_var.get(), roll=seg.roll)
        self._refresh_kf_ui(doc, seg)
        self._draw_timeline()
        self.render_status_var.set(f"Keyframe saved @ {local_sec:.2f}s")

    def _remove_keyframe(self) -> None:
        cur = self._current_segment()
        if not cur:
            return
        doc, seg = cur
        local_sec = self._current_local_sec()
        if seg.remove_keyframe_near(local_sec):
            yaw, pitch, _roll, fov = seg.sample_reframe(local_sec)
            self._updating_controls = True
            self.yaw_var.set(yaw)
            self.pitch_var.set(pitch)
            self.fov_var.set(fov)
            self._updating_controls = False
            self._refresh_kf_ui(doc, seg)
            self._draw_timeline()
            self._schedule_render(immediate=True)
        else:
            self.render_status_var.set("No keyframe near playhead")

    def _on_reframe_changed(self) -> None:
        cur = self._current_segment()
        if not cur:
            return
        doc, seg = cur
        yaw = float(self.yaw_var.get())
        pitch = float(self.pitch_var.get())
        fov = float(self.fov_var.get())
        seg.stab = str(self.stab_var.get())
        if seg.keyframes:
            seg.set_keyframe(self._current_local_sec(), yaw, pitch, fov, roll=seg.roll)
        else:
            seg.yaw = yaw
            seg.pitch = pitch
            seg.fov = fov
        self._refresh_kf_ui(doc, seg)
        self._draw_timeline()
        self._schedule_render(immediate=False)

    def _draw_timeline(self) -> None:
        c = self.timeline_canvas
        c.delete("all")
        w = max(1, c.winfo_width())
        h = max(1, c.winfo_height())
        pad_x = 16
        edl_band_y = 10
        ruler_y = 34
        track_top = 42
        track_bot = h - 14
        usable_w = max(1, w - pad_x * 2)

        total = self.project.total_duration_sec
        if total <= 0:
            c.create_text(w // 2, h // 2, text="Open a DuckDB project or click 'Add EDL…' to populate the timeline", fill=MUTED, font=("Segoe UI", 10))
            return

        # EDL group header bands
        for start, end, edl_idx, doc in self.project.edl_ranges():
            x0 = pad_x + (start / total) * usable_w
            x1 = pad_x + (end / total) * usable_w
            palette = EDL_PALETTES[edl_idx % len(EDL_PALETTES)]
            c.create_rectangle(x0, edl_band_y, max(x0 + 2, x1 - 1), edl_band_y + 12, fill=palette[0], outline="")
            if x1 - x0 > 46:
                c.create_text(x0 + 4, edl_band_y + 6, text=f"EDL{edl_idx + 1}", anchor=tk.W, fill="#ffffff", font=("Segoe UI", 7, "bold"))
            if edl_idx > 0:
                c.create_line(x0, edl_band_y, x0, h - 4, fill="#4f5b75", width=1, dash=(3, 3))

        # Ruler baseline & ticks
        c.create_line(pad_x, ruler_y, w - pad_x, ruler_y, fill=BORDER)
        step = 1.0 if total <= 25 else (2.0 if total <= 60 else (5.0 if total <= 150 else 10.0))
        t = 0.0
        while t <= total + 0.001:
            x = pad_x + (t / total) * usable_w
            c.create_line(x, ruler_y - 5, x, ruler_y, fill="#56627a")
            c.create_text(x, ruler_y - 10, text=f"{t:.0f}s", fill=MUTED, font=("Consolas", 7))
            t += step

        # Section blocks
        for start, end, edl_idx, sec_idx, _doc, seg in self.project.timeline_positions():
            x0 = pad_x + (start / total) * usable_w
            x1 = pad_x + (end / total) * usable_w
            palette = EDL_PALETTES[edl_idx % len(EDL_PALETTES)]
            color = palette[sec_idx % len(palette)]
            is_sel = (edl_idx == self.selected_edl_idx and sec_idx == self.selected_sec_idx)
            outline = "#ffffff" if is_sel else "#12141a"
            width = 2 if is_sel else 1
            c.create_rectangle(x0 + 1, track_top, max(x0 + 3, x1 - 1), track_bot, fill=color, outline=outline, width=width)
            if x1 - x0 > 58:
                kf_badge = f" ◆{len(seg.keyframes)}" if seg.keyframes else ""
                c.create_text(x0 + 6, track_top + 16, text=seg.label, anchor=tk.W, fill="#ffffff", font=("Segoe UI", 8, "bold"))
                c.create_text(x0 + 6, track_top + 32, text=f"{seg.duration_sec:.1f}s | y{seg.yaw:.0f}°{kf_badge}", anchor=tk.W, fill="#dce6f5", font=("Consolas", 7))
            if seg.keyframes and seg.duration_sec > 0:
                ky = track_bot - 12
                for kf in seg.keyframes:
                    frac = max(0.0, min(1.0, kf.t_sec / seg.duration_sec))
                    kx = x0 + frac * (x1 - x0)
                    c.create_polygon(kx, ky - 5, kx + 5, ky, kx, ky + 5, kx - 5, ky, fill="#facc15", outline="#12141a", width=1)

        # Playhead
        px = pad_x + (max(0.0, min(self.playhead_sec, total)) / total) * usable_w
        c.create_line(px, 4, px, h - 4, fill=PLAYHEAD, width=2)
        c.create_polygon(px - 6, 4, px + 6, 4, px, 13, fill=PLAYHEAD, outline=PLAYHEAD)

    def _on_timeline_pointer(self, event: tk.Event) -> None:
        total = self.project.total_duration_sec
        if total <= 0:
            return
        w = max(1, self.timeline_canvas.winfo_width())
        pad_x = 16
        usable_w = max(1, w - pad_x * 2)
        ratio = max(0.0, min(1.0, (event.x - pad_x) / usable_w))
        self._set_playhead(ratio * total)

    def _set_playhead(self, sec: float) -> None:
        total = self.project.total_duration_sec
        if total <= 0:
            return
        self.playhead_sec = max(0.0, min(sec, total))
        hit = self.project.segment_at(self.playhead_sec)
        if hit:
            _gidx, edl_idx, sec_idx, src_sec, _doc, seg = hit
            if (edl_idx, sec_idx) != (self.selected_edl_idx, self.selected_sec_idx):
                self._select_section(edl_idx, sec_idx, jump_playhead=False)
            if seg.keyframes:
                yaw, pitch, _roll, fov = seg.sample_reframe(src_sec - seg.in_sec)
                self._updating_controls = True
                self.yaw_var.set(yaw)
                self.pitch_var.set(pitch)
                self.fov_var.set(fov)
                self._updating_controls = False
        self._draw_timeline()
        self._schedule_render(immediate=False)

    def _step_sec(self, delta: float) -> None:
        self._set_playhead(self.playhead_sec + delta)

    def _step_frames(self, delta_frames: int) -> None:
        cur = self._current_segment()
        fps = cur[1].fps if cur else 50.0
        self._set_playhead(self.playhead_sec + delta_frames / max(1.0, fps))

    def _jump_end(self) -> None:
        if self.project.total_duration_sec > 0:
            self._set_playhead(max(0.0, self.project.total_duration_sec - 0.02))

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
        hit = self.project.segment_at(self.playhead_sec)
        if not hit:
            return
        _gidx, edl_idx, _sec_idx, src_sec, _doc, seg = hit
        frame_idx = int(round(src_sec * seg.fps))
        total = self.project.total_duration_sec
        self.timecode_var.set(
            f"{self._fmt_tc(self.playhead_sec)} / {self._fmt_tc(total)}  |  EDL{edl_idx + 1} · {src_sec:.2f}s (f{frame_idx})"
        )

        self._req_id += 1
        local_sec = max(0.0, min(src_sec - seg.in_sec, seg.duration_sec))
        yaw, pitch, roll, fov = seg.sample_reframe(local_sec)
        req = RenderRequest(
            request_id=self._req_id,
            source_path=seg.source_path,
            frame_index=frame_idx,
            yaw=yaw,
            pitch=pitch,
            roll=roll,
            fov=fov,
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
            self._current_image = None
            self.preview_canvas.delete("all")
            w = max(1, self.preview_canvas.winfo_width())
            h = max(1, self.preview_canvas.winfo_height())
            self.preview_canvas.create_text(w // 2, h // 2, text=res.error, fill="#fca5a5", width=max(100, w - 40), font=("Consolas", 9))
            return
        if res.image is not None:
            self._current_image = res.image
            tag = "CACHE" if res.cache_hit else "OSV"
            self.render_status_var.set(f"{tag} · {res.elapsed_ms:.0f} ms · {res.backend}")
            self._redraw_preview_image()

    def _redraw_preview_image(self) -> None:
        im = getattr(self, "_current_image", None)
        if im is None:
            return
        cw = max(10, self.preview_canvas.winfo_width())
        ch = max(10, self.preview_canvas.winfo_height())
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

    # ------------------------------------------------------------------
    # Sources Panel (file picker, drag/drop, Whisper contact card -> DuckDB)
    # ------------------------------------------------------------------
    def _add_source_files_dialog(self) -> None:
        paths = filedialog.askopenfilenames(
            title="Add Source Video File(s)",
            filetypes=[
                ("Video files", "*.osv *.OSV *.mp4 *.MP4 *.mov *.MOV *.mkv *.avi *.m4v *.lrf *.LRF"),
                ("All files", "*.*"),
            ],
        )
        if paths:
            self.add_source_paths(list(paths))

    def _add_source_folder_dialog(self) -> None:
        folder = filedialog.askdirectory(title="Add Source Video Folder")
        if folder:
            self.add_source_paths([folder])

    def _on_drop_files(self, event: tk.Event) -> None:
        raw_data = getattr(event, "data", "") or ""
        if not raw_data:
            return
        try:
            items = list(self.root.tk.splitlist(raw_data))
        except tk.TclError:
            items = [raw_data]
        self.add_source_paths(items)

    def add_source_paths(self, raw_paths: list[str]) -> None:
        candidates: list[Path] = []
        for raw in raw_paths:
            p = Path(str(raw).strip().strip('"'))
            if p.is_dir():
                for child in sorted(p.iterdir()):
                    if child.is_file() and child.suffix.lower() in SUPPORTED_MEDIA_EXTS:
                        candidates.append(child)
            elif p.is_file() and p.suffix.lower() in SUPPORTED_MEDIA_EXTS:
                candidates.append(p)

        added = 0
        for p in candidates:
            _item, is_new = self.project.add_source(p)
            if is_new:
                added += 1

        if added:
            self._rebuild_sources_tree()
            self._update_project_status()
            self.left_notebook.select(0)
            self.source_status_var.set(f"Added {added} file(s) · {len(self.project.sources)} total")
            self._auto_save_project_quiet()
        elif not candidates:
            self.source_status_var.set("No supported video files (.OSV/.MP4/.MOV/.LRF) found")

    def _remove_selected_source(self) -> None:
        sel = self.src_tree.selection()
        if not sel:
            return
        indices = sorted(
            {self._src_iid_to_idx[iid] for iid in sel if iid in self._src_iid_to_idx},
            reverse=True,
        )
        if not indices:
            return
        for idx in indices:
            self.project.remove_source(idx)
        self.selected_src_idx = -1
        self._rebuild_sources_tree()
        self._update_project_status()
        self._set_src_details_text("")
        self.contact_sheet_view.clear()
        self._auto_save_project_quiet()

    def _rebuild_sources_tree(self) -> None:
        self.src_tree.delete(*self.src_tree.get_children())
        self._src_iid_to_idx.clear()
        total_speech = 0.0
        total_silence = 0.0
        for idx, src in enumerate(self.project.sources):
            dur_txt = f"{src.duration_sec:.1f}s" if src.duration_sec is not None else "—"
            sp_txt = f"{src.speech_duration_sec:.1f}s" if src.contact_card else "—"
            si_txt = f"{src.silence_duration_sec:.1f}s" if src.contact_card else "—"
            if src.contact_card:
                total_speech += src.speech_duration_sec
                total_silence += src.silence_duration_sec
            tag = src.status if src.status in ("ready", "ready_warn", "error", "analyzing", "pending") else "pending"
            iid = self.src_tree.insert(
                "",
                tk.END,
                text=src.filename,
                values=(dur_txt, sp_txt, si_txt, src.status),
                tags=(tag,),
            )
            self._src_iid_to_idx[iid] = idx
        self.source_status_var.set(
            f"{len(self.project.sources)} clip(s) · speech {total_speech:.1f}s · silence {total_silence:.1f}s"
        )

    def _on_source_select(self, _event: tk.Event) -> None:
        sel = self.src_tree.selection()
        if not sel:
            return
        idx = self._src_iid_to_idx.get(sel[0], -1)
        if 0 <= idx < len(self.project.sources):
            self.selected_src_idx = idx
            src = self.project.sources[idx]
            self._show_source_details(src)
            self.contact_sheet_view.show_source(src)
            self.right_notebook.select(1)

    def _set_src_details_text(self, content: str) -> None:
        self.src_details_text.configure(state=tk.NORMAL)
        self.src_details_text.delete("1.0", tk.END)
        if content:
            self.src_details_text.insert("1.0", content)
        self.src_details_text.configure(state=tk.DISABLED)

    def _show_source_details(self, src: SourceMediaItem) -> None:
        lines = [
            f"File: {src.filename}",
            f"Path: {src.file_path}",
        ]
        if not src.contact_card:
            lines.append("Status: pending — click 'Analyze (Whisper)' to extract contact card JSON.")
            self._set_src_details_text("\n".join(lines))
            return

        card = src.contact_card
        dur = card.get("duration_sec")
        lines.append(
            f"Format: {card.get('format', '?')} | Dur: {dur if dur is not None else '?'}s | "
            f"Speech: {card.get('speech_duration_sec', 0.0):.2f}s | "
            f"Silence: {card.get('silence_duration_sec', 0.0):.2f}s"
        )
        if card.get("whisper_model"):
            lines.append(f"Model: {card.get('whisper_model')}")
        if src.error_text:
            lines.append(f"Note/Err: {src.error_text}")
        events = card.get("events") or []
        if events:
            lines.append(f"--- Events ({len(events)}) ---")
            for ev in events:
                kind = str(ev.get("kind", "")).upper()
                s = float(ev.get("start_sec", 0.0))
                e = float(ev.get("end_sec", 0.0))
                d = float(ev.get("duration_sec", 0.0))
                if kind == "SPEECH":
                    txt = str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
                    lines.append(f"[{s:06.2f}-{e:06.2f} {d:.1f}s] SPEECH  {txt}")
                else:
                    lines.append(f"[{s:06.2f}-{e:06.2f} {d:.1f}s] SILENCE")
        self._set_src_details_text("\n".join(lines))

    def _analyze_sources_clicked(self) -> None:
        if self._analyzing_sources:
            return
        if not self.project.sources:
            self.source_status_var.set("Add source files first")
            return
        sel = self.src_tree.selection()
        if sel:
            targets = sorted({self._src_iid_to_idx[iid] for iid in sel if iid in self._src_iid_to_idx})
        else:
            targets = [i for i, s in enumerate(self.project.sources) if s.status != "ready"]
            if not targets:
                targets = list(range(len(self.project.sources)))
        if not targets:
            return

        self._analyzing_sources = True
        self.analyze_btn.configure(state=tk.DISABLED)
        work = [(i, self.project.sources[i].file_path) for i in targets if 0 <= i < len(self.project.sources)]
        for i, _p in work:
            self.project.sources[i].status = "analyzing"
        self._rebuild_sources_tree()

        thread = threading.Thread(target=self._analyze_worker, args=(work,), daemon=True)
        thread.start()

    def _analyze_worker(self, work: list[tuple[int, str]]) -> None:
        for pos, (idx, file_path) in enumerate(work, start=1):
            name = Path(file_path).name

            def on_prog(msg: str, _pos: int = pos, _n: int = len(work)) -> None:
                self.root.after(0, lambda m=msg, p=_pos, n=_n: self.source_status_var.set(f"[{p}/{n}] {m}"))

            try:
                card = build_contact_card(file_path, run_whisper=True, on_progress=on_prog)
                self.root.after(0, lambda i=idx, c=card: self._on_source_analyzed(i, c, None))
            except Exception as exc:
                self.root.after(0, lambda i=idx, e=str(exc), fn=name: self._on_source_analyzed(i, None, f"{fn}: {e}"))
        self.root.after(0, self._on_analyze_all_done)

    def _on_source_analyzed(self, idx: int, card: dict | None, error: str | None) -> None:
        if not (0 <= idx < len(self.project.sources)):
            return
        src = self.project.sources[idx]
        if card is not None:
            src.apply_contact_card(card)
        else:
            src.status = "error"
            src.error_text = error or "Unknown error"
        self._rebuild_sources_tree()
        if self.selected_src_idx == idx:
            self._show_source_details(src)
            self.contact_sheet_view.show_source(src)

    def _on_analyze_all_done(self) -> None:
        self._analyzing_sources = False
        self.analyze_btn.configure(state=tk.NORMAL)
        self._rebuild_sources_tree()
        self._update_project_status()
        if self.project.path is not None:
            self._auto_save_project_quiet()
            self.render_status_var.set(f"Contact cards saved → {self.project.path.name}")
        else:
            self.render_status_var.set("Contact cards ready (Save Project to persist)")

    def _auto_save_project_quiet(self) -> None:
        if self.project.path is None:
            return
        try:
            save_project(self.project, self.project.path)
        except Exception as exc:
            self.source_status_var.set(f"Auto-save failed: {exc}")

    def _on_close(self) -> None:
        self.contact_sheet_view.shutdown()
        self.renderer.shutdown()
        self.root.destroy()
