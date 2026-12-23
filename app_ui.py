from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import threading
import time
import tkinter as tk
from tkinter import font as tkfont
from tkinter import filedialog, messagebox, simpledialog, ttk
from typing import TYPE_CHECKING, Any

from PIL import Image, ImageTk

from contact_card import build_contact_card
from contact_sheet_view import ContactSheetView
from edl_model import EDLDocument, EDLSegment, load_edl
from edl_player import EDLPlayer, PlaybackFrame, next_segment_start, prev_segment_start
from osv_renderer import OpenOSVRenderer, RenderRequest, RenderResult
from project_store import (
    ProjectDocument,
    SourceMediaItem,
    load_project,
    save_project,
    upsert_source_media,
)
from start_view import StartView
from timeline_view import DualTrackTimeline
from ui_theme import (
    FONTS,
    M3,
    TIMELINE_PALETTES,
    MaterialButton,
    MaterialProgressBar,
    apply_ttk_styles,
    extract_clip_thumbnail,
    make_hairline,
    make_placeholder_thumb,
    parse_clip_datetime,
)

if TYPE_CHECKING:
    from llm_edl import PreviewSample

SUPPORTED_MEDIA_EXTS = {".osv", ".mp4", ".mov", ".m4v", ".mkv", ".avi"}
IGNORED_DIR_NAMES = {
    "finalclip",
    "storyboard",
    "contactsheets",
    "thumbnail",
    ".git",
    "__pycache__",
    "$recycle.bin",
    "system volume information",
}

STATE_FILE = Path(__file__).resolve().parent / ".osv_agent_edit_state.json"
THUMB_CACHE_DIR = Path(__file__).resolve().parent / ".thumb_cache"
DEBUG_LOG_FILE = Path(__file__).resolve().parent / "osv_debug.log"

CARD_THUMB_W = 168
CARD_THUMB_H = 94


def _debug_log(msg: str) -> None:
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    try:
        with DEBUG_LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception:
        pass


def _load_app_state() -> dict[str, Any]:
    if not STATE_FILE.is_file():
        return {}
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _save_app_state(state: dict[str, Any]) -> None:
    try:
        STATE_FILE.write_text(json.dumps(state, indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


def _fmt_duration(sec: float | None) -> str:
    if sec is None:
        return "—"
    total = max(0, int(round(sec)))
    m, s = divmod(total, 60)
    h, m = divmod(m, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


def _scan_working_folder(folder: Path) -> list[Path]:
    found: list[Path] = []
    try:
        for entry in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if entry.is_dir():
                if entry.name.lower() in IGNORED_DIR_NAMES:
                    continue
                found.extend(_scan_working_folder(entry))
            elif entry.is_file():
                ext = entry.suffix.lower()
                if ext == ".lrf":
                    continue
                if ext in SUPPORTED_MEDIA_EXTS:
                    found.append(entry)
    except PermissionError:
        pass
    return found


def _status_badge_style(status: str) -> tuple[str, str, str]:
    s = (status or "pending").lower()
    if s == "analyzing":
        return ("Analyzing…", M3["primary_container"], M3["primary"])
    if s == "ready":
        return ("Ready", M3["success_container"], M3["success"])
    if s == "ready_warn":
        return ("Warn", M3["warning_container"], M3["warning"])
    if s == "error":
        return ("Error", M3["error_container"], M3["error"])
    return ("Queued", M3["surface_highest"], M3["on_surface_muted"])


class SourceCard(tk.Frame):
    """Flat Material 3 card: 16:9 thumbnail, compact date/time, inline status badge."""

    def __init__(
        self,
        parent: tk.Widget,
        index: int,
        src: SourceMediaItem,
        on_select: Any,
        thumb_photo: ImageTk.PhotoImage | None = None,
    ) -> None:
        self.index = index
        self.src = src
        self._on_select = on_select
        self._thumb_photo = thumb_photo

        super().__init__(
            parent,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            cursor="hand2",
        )
        self._build()

    def _build(self) -> None:
        self._thumb_lbl = tk.Label(
            self,
            bg=M3["scrim"],
            bd=0,
            highlightthickness=0,
            width=CARD_THUMB_W,
            height=CARD_THUMB_H,
            cursor="hand2",
        )
        if self._thumb_photo is not None:
            self._thumb_lbl.configure(image=self._thumb_photo)
        self._thumb_lbl.pack(fill=tk.X)

        meta = tk.Frame(self, bg=M3["surface_high"], padx=8, pady=6)
        meta.pack(fill=tk.X)

        date_str, time_str = parse_clip_datetime(self.src.file_path)

        row1 = tk.Frame(meta, bg=M3["surface_high"])
        row1.pack(fill=tk.X)
        date_lbl = tk.Label(row1, text=date_str, bg=M3["surface_high"], fg=M3["on_surface"], font=FONTS["body_bold"], anchor=tk.W, cursor="hand2")
        date_lbl.pack(side=tk.LEFT)

        b_txt, b_bg, b_fg = _status_badge_style(self.src.status)
        self._badge = tk.Label(row1, text=b_txt, bg=b_bg, fg=b_fg, font=("Segoe UI", 7, "bold"), padx=6, pady=1, cursor="hand2")
        self._badge.pack(side=tk.RIGHT)

        row2 = tk.Frame(meta, bg=M3["surface_high"])
        row2.pack(fill=tk.X, pady=(2, 0))
        time_lbl = tk.Label(row2, text=time_str, bg=M3["surface_high"], fg=M3["on_surface_muted"], font=FONTS["caption"], anchor=tk.W, cursor="hand2")
        time_lbl.pack(side=tk.LEFT)
        self._dur_lbl = tk.Label(row2, text=_fmt_duration(self.src.duration_sec), bg=M3["surface_high"], fg=M3["on_surface_dim"], font=FONTS["mono_sm"], anchor=tk.E, cursor="hand2")
        self._dur_lbl.pack(side=tk.RIGHT)

        for w in (self, self._thumb_lbl, meta, row1, row2, date_lbl, time_lbl, self._dur_lbl, self._badge):
            w.bind("<Button-1>", lambda _e: self._on_select(self.index))

    def update_state(self, src: SourceMediaItem, selected: bool) -> None:
        self.src = src
        b_txt, b_bg, b_fg = _status_badge_style(src.status)
        self._badge.configure(text=b_txt, bg=b_bg, fg=b_fg)
        self._dur_lbl.configure(text=_fmt_duration(src.duration_sec))
        if src.status == "analyzing":
            self.configure(highlightbackground=M3["primary"], highlightthickness=2)
        elif selected:
            self.configure(highlightbackground=M3["primary_hover"], highlightthickness=2)
        else:
            self.configure(highlightbackground=M3["outline_variant"], highlightthickness=1)

    def set_thumbnail(self, photo: ImageTk.PhotoImage) -> None:
        self._thumb_photo = photo
        self._thumb_lbl.configure(image=photo)


class OSVAgentEditApp:
    def __init__(self, root: tk.Tk, initial_path: str | None = None) -> None:
        self.root = root
        self.root.title("OSVAgentEdit")
        self.root.geometry("1380x840")
        self.root.minsize(1024, 680)
        apply_ttk_styles(self.root)

        self.project = ProjectDocument()
        self.selected_edl_idx = -1
        self.selected_sec_idx = -1
        self.selected_src_idx = -1
        self.playhead_sec = 0.0
        self._req_id = 0
        self._photo: ImageTk.PhotoImage | None = None
        self._current_image: Image.Image | None = None
        self._scrub_after_id: str | None = None
        self._updating_controls = False

        self._tree_item_map: dict[str, tuple[int, int]] = {}
        self._sec_to_iid: dict[tuple[int, int], str] = {}
        self._source_cards: dict[int, SourceCard] = {}
        self._thumb_images: dict[str, Image.Image] = {}
        self._thumb_photos: dict[str, ImageTk.PhotoImage] = {}

        self._analyzing_sources = False
        self._llm_edl_running = False
        self._storyline_running = False
        self._storyline_groups_running = False
        self._storyline_samples_running = False
        self._build_group_edls_running = False
        self._reframe_running = False
        self._reframing_group_id: str | None = None
        self._reframing_segment_id: str | None = None
        self._reframe_shimmer_after_id: str | None = None
        self._reframe_shimmer_phase: float = 0.0
        self._active_group_edl_id: str | None = None
        self._storyline_groups_visible = False
        self._storyline_groups_data: list[dict[str, Any]] = []
        self._storyline_story_groups: list[dict[str, Any]] = []
        self._storyline_overall_narrative: str = ""
        self._collapsed_story_groups: set[str] = set()
        self._collapsed_clip_groups: set[str] = set()
        self._storyline_display_items: list[dict[str, Any]] = []
        self._storyline_overall_running = False
        self._pending_group_edl_queue: list[str] = []
        self._storyline_group_widgets: dict[int, tuple[tk.Frame, int]] = {}
        self._storyline_group_layout: list[tuple[float, float]] = []
        self._storyline_group_heights: list[float] = []
        self._storyline_group_canvas_width = 0
        self._storyline_group_render_pending = False
        self._storyline_header_font = tkfont.Font(root=root, font=FONTS["body_bold"])
        self._storyline_body_font = tkfont.Font(root=root, font=FONTS["caption"])
        self._llm_edl_project: ProjectDocument | None = None
        self._llm_edl_source_path: str | None = None
        self._llm_edl_draft_id: str | None = None
        self._llm_preview_issue = ""
        self._analysis_total = 0
        self._analysis_done = 0
        self._analysis_current_path = ""
        self._analysis_step_msg = ""
        self._analysis_stop = False
        self._sources_hovering = False
        self._active_storyboard_source_idx: int | None = None
        self._last_saved_at: float | None = None
        self._saved_tick_id: str | None = None

        self.renderer = OpenOSVRenderer(on_result=self._on_render_result_bg)
        self._playback_frame_lock = threading.Lock()
        self._latest_playback_frame: PlaybackFrame | None = None
        self._playback_paint_pending = False
        self.player = EDLPlayer(
            renderer=self.renderer,
            get_project=lambda: self.project,
            get_render_options=lambda: (self.size_var.get(), self.use_proxy_var.get()),
            on_frame=self._on_playback_frame_bg,
            on_state=self._on_playback_state_bg,
            on_error=self._on_playback_error_bg,
        )

        self._root_container = tk.Frame(self.root, bg=M3["bg"])
        self._root_container.pack(fill=tk.BOTH, expand=True)

        self._start_view = StartView(
            self._root_container,
            get_state=_load_app_state,
            save_state=_save_app_state,
            on_open_project=self.load_project_file,
            on_project_created=self._on_project_created,
            get_dll_path=lambda: self.renderer.dll_path,
            on_pick_dll=self._pick_osvpy_dll,
        )
        self._workspace_view = tk.Frame(self._root_container, bg=M3["bg"])
        self._build_workspace_ui()

        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.bind("<Left>", lambda _e: self._on_key_step(-1.0))
        self.root.bind("<Right>", lambda _e: self._on_key_step(1.0))
        self.root.bind("<space>", self._on_space_toggle_playback)
        self.root.bind("<Control-o>", lambda _e: self._open_project_dialog())
        self.root.bind("<Control-s>", lambda _e: self._save_project())

        if initial_path and Path(initial_path).is_file() and Path(initial_path).suffix.lower() == ".duckdb":
            self.load_project_file(str(Path(initial_path).resolve()))
        else:
            self._show_start_view()

    def _show_start_view(self) -> None:
        self._workspace_view.pack_forget()
        self._start_view.refresh_last_project()
        self._start_view.pack(fill=tk.BOTH, expand=True)

    def _show_workspace_view(self) -> None:
        self._start_view.pack_forget()
        self._workspace_view.pack(fill=tk.BOTH, expand=True)
        self._update_project_header()
        self._refresh_saved_label()

    def _on_project_created(self, proj: ProjectDocument) -> None:
        self.project = proj
        self._reset_workspace_state()
        self._mark_saved()
        self._show_workspace_view()
        if proj.working_folder:
            self.load_working_folder(proj.working_folder)

    # ==================================================================
    # Main 3-Zone Workspace: Storyline (30%) | (Preview / Timeline)
    # ==================================================================
    def _build_workspace_ui(self) -> None:
        view = self._workspace_view

        appbar = tk.Frame(view, bg=M3["surface_container"], height=52, padx=14)
        appbar.pack(side=tk.TOP, fill=tk.X)
        appbar.pack_propagate(False)

        MaterialButton(appbar, text="← Home", variant="text", height=30, padx=10, bg=M3["surface_container"], command=self._on_home_clicked).pack(side=tk.LEFT, padx=(0, 8))
        tk.Label(appbar, text="OSVAgentEdit", bg=M3["surface_container"], fg=M3["on_surface"], font=FONTS["title"]).pack(side=tk.LEFT)
        tk.Label(appbar, text=" / ", bg=M3["surface_container"], fg=M3["on_surface_dim"], font=FONTS["body"]).pack(side=tk.LEFT)

        self._proj_title_var = tk.StringVar(value="Untitled Project")
        tk.Label(appbar, textvariable=self._proj_title_var, bg=M3["surface_container"], fg=M3["primary"], font=FONTS["title_sm"]).pack(side=tk.LEFT)

        self._proj_meta_var = tk.StringVar(value="")
        tk.Label(appbar, textvariable=self._proj_meta_var, bg=M3["surface_container"], fg=M3["on_surface_muted"], font=FONTS["caption"]).pack(side=tk.LEFT, padx=(12, 0))

        MaterialButton(appbar, text="Save", variant="filled", height=30, padx=16, bg=M3["surface_container"], command=self._save_project).pack(side=tk.RIGHT, padx=(8, 0))
        self._select_folder_btn = None

        self._global_status_var = tk.StringVar(value="")
        tk.Label(appbar, textvariable=self._global_status_var, bg=M3["surface_container"], fg=M3["on_surface_muted"], font=FONTS["caption"]).pack(side=tk.RIGHT, padx=(0, 10))

        make_hairline(view, "h").pack(side=tk.TOP, fill=tk.X)

        # Headless state vars (Sources panel removed from UI)
        self._src_count_var = tk.StringVar(value="0 clips")
        self._working_folder_var = tk.StringVar(value="No folder selected")
        self._analysis_summary_var = tk.StringVar(value="")
        self._reanalyze_btn = None
        self._analysis_progress = None
        self._src_canvas = None
        self._src_inner = None

        self._main_hpane = tk.PanedWindow(view, orient=tk.HORIZONTAL, bg=M3["bg"], sashwidth=5, sashrelief=tk.FLAT, bd=0)
        self._main_hpane.pack(fill=tk.BOTH, expand=True, padx=6, pady=6)
        self._main_hpane_sized = False

        # --- LEFT (30%): STORYLINE ---
        init_storyline_w = max(320, int(self.root.winfo_screenwidth() * 0.30))
        sb_panel = tk.Frame(self._main_hpane, bg=M3["surface_container"], highlightthickness=1, highlightbackground=M3["outline_variant"])
        self._main_hpane.add(sb_panel, minsize=280, width=init_storyline_w)

        sb_hdr = tk.Frame(sb_panel, bg=M3["surface_container"], padx=14, pady=10)
        sb_hdr.pack(fill=tk.X)
        self._sb_title_var = tk.StringVar(value="STORYLINE")
        tk.Label(sb_hdr, textvariable=self._sb_title_var, bg=M3["surface_container"], fg=M3["primary"], font=FONTS["label"]).pack(side=tk.LEFT)
        self._rm_edl_btn = MaterialButton(sb_hdr, text="Remove", variant="text", height=24, padx=8, bg=M3["surface_container"], command=self._remove_selected_edl)
        self._rm_edl_btn.pack(side=tk.RIGHT)
        self._build_groups_btn = MaterialButton(sb_hdr, text="Storyline", variant="tonal", height=24, padx=8, bg=M3["surface_container"], command=self._build_storyline_groups_clicked)
        self._build_groups_btn.pack(side=tk.RIGHT, padx=(0, 4))
        self._group_stories_btn = MaterialButton(sb_hdr, text="Group Stories", variant="text", height=24, padx=8, bg=M3["surface_container"], command=self._group_stories_clicked)
        self._sb_back_btn = MaterialButton(sb_hdr, text="↑ Storyboard", variant="text", height=24, padx=8, bg=M3["surface_container"], command=self._show_global_storyboard)
        make_hairline(sb_panel, "h").pack(fill=tk.X)

        self._sb_body = tk.Frame(sb_panel, bg=M3["surface"])
        self._sb_body.pack(fill=tk.BOTH, expand=True)

        self._sb_content = tk.Frame(self._sb_body, bg=M3["surface"], padx=8, pady=8)
        self._sb_content.pack(fill=tk.BOTH, expand=True)

        tree_host = tk.Frame(self._sb_content, bg=M3["surface_low"])
        tree_host.pack(fill=tk.BOTH, expand=True)
        self.tree = ttk.Treeview(tree_host, style="Dark.Treeview", columns=("meta",), show="tree headings", selectmode="browse")
        self.tree.heading("#0", text="EDL / Beat", anchor=tk.W)
        self.tree.heading("meta", text="Dur / Reframe", anchor=tk.E)
        self.tree.column("#0", width=185, stretch=True)
        self.tree.column("meta", width=105, anchor=tk.E, stretch=False)
        self.tree.tag_configure("edl_node", foreground=M3["primary"], font=FONTS["body_bold"])
        self.tree.tag_configure("sec_node", foreground=M3["on_surface"], font=FONTS["mono_sm"])
        sb_scroll = ttk.Scrollbar(tree_host, orient=tk.VERTICAL, style="M3.Vertical.TScrollbar", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb_scroll.set)
        self.tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        sb_scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        tk.Label(self._sb_content, text="SEGMENT DETAILS", bg=M3["surface"], fg=M3["on_surface_dim"], font=("Segoe UI", 7, "bold")).pack(anchor=tk.W, pady=(10, 4))
        self.details_text = tk.Text(self._sb_content, height=7, wrap=tk.WORD, bg=M3["surface_low"], fg=M3["on_surface"], borderwidth=0, highlightthickness=1, highlightbackground=M3["outline_variant"], font=FONTS["caption"], padx=10, pady=8, state=tk.DISABLED)
        self.details_text.pack(fill=tk.X)

        self._storyline_progress_var = tk.StringVar(value="")
        self._storyline_progress_label = tk.Label(
            self._sb_content,
            textvariable=self._storyline_progress_var,
            bg=M3["surface"],
            fg=M3["primary"],
            font=FONTS["caption"],
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=290,
        )
        self._storyline_progress_bar = MaterialProgressBar(self._sb_content, height=3, bg=M3["surface"])

        self._sb_lock = tk.Frame(self._sb_body, bg=M3["surface"], padx=24, pady=24)
        tk.Label(self._sb_lock, text="Analyzing Sources", bg=M3["surface"], fg=M3["on_surface"], font=FONTS["title"]).pack(pady=(60, 6))
        self._sb_lock_msg = tk.Label(self._sb_lock, text="Storyboard unlocks once every clip finishes analysis.", bg=M3["surface"], fg=M3["on_surface_muted"], font=FONTS["caption"], wraplength=240, justify=tk.CENTER)
        self._sb_lock_msg.pack()

        self._sb_groups = tk.Frame(self._sb_body, bg=M3["surface"], padx=8, pady=8)
        self._groups_progress_var = tk.StringVar(value="")
        self._groups_progress_label = tk.Label(
            self._sb_groups,
            textvariable=self._groups_progress_var,
            bg=M3["surface"],
            fg=M3["primary"],
            font=FONTS["caption"],
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=290,
        )
        self._groups_progress_label.pack(fill=tk.X, pady=(0, 6))
        groups_host = tk.Frame(self._sb_groups, bg=M3["surface_low"])
        groups_host.pack(fill=tk.BOTH, expand=True)
        self._groups_host = groups_host
        self._groups_busy_frame = tk.Frame(self._sb_groups, bg=M3["surface_low"], padx=20, pady=24)
        busy_inner = tk.Frame(self._groups_busy_frame, bg=M3["surface_low"])
        busy_inner.place(relx=0.5, rely=0.45, anchor=tk.CENTER)
        tk.Label(
            busy_inner,
            text="Regrouping Stories…",
            bg=M3["surface_low"],
            fg=M3["primary"],
            font=FONTS["title_sm"],
            anchor=tk.CENTER,
        ).pack(pady=(0, 8))
        self._groups_busy_label = tk.Label(
            busy_inner,
            textvariable=self._groups_progress_var,
            bg=M3["surface_low"],
            fg=M3["on_surface_muted"],
            font=FONTS["body"],
            justify=tk.CENTER,
            wraplength=280,
        )
        self._groups_busy_label.pack()
        self._groups_canvas = tk.Canvas(groups_host, bg=M3["surface_low"], highlightthickness=0, bd=0)
        self._groups_scrollbar = ttk.Scrollbar(
            groups_host,
            orient=tk.VERTICAL,
            style="M3.Vertical.TScrollbar",
            command=self._scroll_storyline_groups,
        )
        self._groups_canvas.configure(yscrollcommand=self._on_storyline_groups_scroll)
        self._groups_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._groups_scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self._groups_canvas.bind("<Configure>", self._on_storyline_groups_canvas_configure)
        self._groups_canvas.bind_all("<MouseWheel>", self._on_storyline_groups_mousewheel, add="+")
        self._sb_contact = tk.Frame(self._sb_body, bg=M3["surface"])
        self._llm_progress_var = tk.StringVar(value="")
        self._llm_progress_label = tk.Label(
            self._sb_contact,
            textvariable=self._llm_progress_var,
            bg=M3["surface"],
            fg=M3["primary"],
            font=FONTS["caption"],
            anchor=tk.W,
            justify=tk.LEFT,
            wraplength=280,
        )
        self._llm_progress_bar = MaterialProgressBar(self._sb_contact, height=3, bg=M3["surface"])
        self._storyboard_contact_sheet = ContactSheetView(self._sb_contact, get_dll_path=lambda: self.renderer.dll_path)
        self._storyboard_contact_sheet.pack(fill=tk.BOTH, expand=True)
        # Kept as dead code per user request; removed from UI in favor of Storyline Group EDL workflow.
        self._add_contact_sheet_btn = MaterialButton(
            self._sb_contact,
            text="Add To Timeline",
            variant="filled",
            height=40,
            padx=12,
            bg=M3["surface"],
            command=self._add_contact_sheet_to_timeline,
        )
        self._add_contact_sheet_btn.set_enabled(False)

        # --- RIGHT (70%): PREVIEW over TIMELINE ---
        right_vpane = tk.PanedWindow(self._main_hpane, orient=tk.VERTICAL, bg=M3["bg"], sashwidth=5, sashrelief=tk.FLAT, bd=0)
        self._main_hpane.add(right_vpane, minsize=520, stretch="always")

        def _apply_initial_storyline_width(event: tk.Event) -> None:
            if self._main_hpane_sized or event.width < 400:
                return
            self._main_hpane_sized = True
            target_w = max(280, int(event.width * 0.30))
            try:
                self._main_hpane.sash_place(0, target_w, 0)
            except tk.TclError:
                pass

        self._main_hpane.bind("<Configure>", _apply_initial_storyline_width, add="+")

        # --- RIGHT TOP: PREVIEW ---
        center_panel = tk.Frame(right_vpane, bg=M3["surface_container"], highlightthickness=1, highlightbackground=M3["outline_variant"])
        right_vpane.add(center_panel, minsize=320, stretch="always")

        center_hdr = tk.Frame(center_panel, bg=M3["surface_container"], padx=12)
        center_hdr.pack(fill=tk.X)
        tk.Label(center_hdr, text="PREVIEW", bg=M3["surface_container"], fg=M3["primary"], font=FONTS["label"]).pack(side=tk.LEFT)
        self.render_status_var = tk.StringVar(value="Idle")
        tk.Label(center_hdr, textvariable=self.render_status_var, bg=M3["surface_container"], fg=M3["on_surface_muted"], font=FONTS["caption"]).pack(side=tk.RIGHT, pady=8)

        make_hairline(center_panel, "h").pack(fill=tk.X)

        self._center_stack = tk.Frame(center_panel, bg=M3["surface"])
        self._center_stack.pack(fill=tk.BOTH, expand=True)

        self._preview_pane = tk.Frame(self._center_stack, bg=M3["surface"], padx=12, pady=12)
        self._preview_pane.pack(fill=tk.BOTH, expand=True)

        self.preview_canvas = tk.Canvas(self._preview_pane, bg=M3["scrim"], highlightthickness=1, highlightbackground=M3["outline_variant"], cursor="crosshair")
        self.preview_canvas.pack(fill=tk.BOTH, expand=True)
        self._preview_dragging = False
        self._preview_drag_start: tuple[float, float, float, float] | None = None
        self.preview_canvas.bind("<Configure>", lambda _e: self._redraw_preview_canvas())
        self.preview_canvas.bind("<ButtonPress-1>", self._on_preview_drag_start)
        self.preview_canvas.bind("<B1-Motion>", self._on_preview_drag_move)
        self.preview_canvas.bind("<ButtonRelease-1>", self._on_preview_drag_end)
        self.preview_canvas.bind("<MouseWheel>", self._on_preview_wheel)
        self.preview_canvas.bind("<Button-4>", self._on_preview_wheel)
        self.preview_canvas.bind("<Button-5>", self._on_preview_wheel)

        ctrl = tk.Frame(self._preview_pane, bg=M3["surface"], pady=8)
        ctrl.pack(fill=tk.X)
        self._reframe_ctrl_frame = ctrl
        self._reframe_scales: list[tk.Scale] = []
        self.yaw_var = tk.DoubleVar(value=180.0)
        self.pitch_var = tk.DoubleVar(value=0.0)
        self.fov_var = tk.DoubleVar(value=115.0)
        self.stab_var = tk.StringVar(value="horizon")
        self.size_var = tk.StringVar(value="640x360")
        self.use_proxy_var = tk.BooleanVar(value=False)

        self._reframe_readout_var = tk.StringVar(value="Yaw 180°  ·  Pitch 0°  ·  FOV 115°")
        self.kf_status_var = tk.StringVar(value="KF: Static")
        readout_box = tk.Frame(ctrl, bg=M3["surface"])
        readout_box.pack(side=tk.LEFT)
        tk.Label(readout_box, textvariable=self._reframe_readout_var, bg=M3["surface"], fg=M3["on_surface"], font=FONTS["mono_sm"]).pack(anchor=tk.W)
        tk.Label(readout_box, text="Drag preview to pan Yaw/Pitch  ·  Scroll to zoom FOV  ·  Auto-keyframes on change", bg=M3["surface"], fg=M3["on_surface_dim"], font=("Segoe UI", 7)).pack(anchor=tk.W)

        kf_nav = tk.Frame(ctrl, bg=M3["surface"])
        kf_nav.pack(side=tk.RIGHT)
        tk.Label(kf_nav, textvariable=self.kf_status_var, bg=M3["surface"], fg=M3["on_surface_dim"], font=("Segoe UI", 7, "bold")).pack(side=tk.LEFT, padx=(0, 8))
        self._prev_reframe_btn = MaterialButton(kf_nav, text="⏮ Prev Reframe", variant="tonal", height=26, padx=10, radius=8, bg=M3["surface"], command=self._snap_prev_reframe)
        self._prev_reframe_btn.pack(side=tk.LEFT, padx=(0, 4))
        self._next_reframe_btn = MaterialButton(kf_nav, text="Next Reframe ⏭", variant="tonal", height=26, padx=10, radius=8, bg=M3["surface"], command=self._snap_next_reframe)
        self._next_reframe_btn.pack(side=tk.LEFT)

        self._reframe_busy_overlay = tk.Frame(
            ctrl,
            bg=M3["surface_container"],
            highlightthickness=1,
            highlightbackground=M3["primary"],
        )
        tk.Label(
            self._reframe_busy_overlay,
            text="AI is Reframing...",
            bg=M3["surface_container"],
            fg=M3["primary"],
            font=FONTS["label"],
        ).pack(expand=True)

        playback_bar = tk.Frame(self._preview_pane, bg=M3["surface"], pady=4)
        playback_bar.pack(fill=tk.X)
        self._playback_bar = playback_bar
        playback_bar.columnconfigure(0, weight=1, uniform="playback_bar_sides")
        playback_bar.columnconfigure(1, weight=0)
        playback_bar.columnconfigure(2, weight=1, uniform="playback_bar_sides")
        reframe_btns = tk.Frame(playback_bar, bg=M3["surface"])
        reframe_btns.grid(row=0, column=0, sticky="w")
        self._rerun_reframe_btn = MaterialButton(reframe_btns, text="⟳ Reframe", variant="tonal", height=30, padx=12, radius=8, bg=M3["surface"], command=self._rerun_group_reframe_clicked)
        self._rerun_reframe_selected_btn = MaterialButton(reframe_btns, text="⟳ Reframe Selected", variant="tonal", height=30, padx=12, radius=8, bg=M3["surface"], command=self._rerun_reframe_selected_clicked)
        playback_btns = tk.Frame(playback_bar, bg=M3["surface"])
        playback_btns.grid(row=0, column=1)
        self._prev_btn = MaterialButton(playback_btns, text="⏮ Prev", variant="tonal", height=30, padx=12, radius=8, bg=M3["surface"], command=self._playback_prev)
        self._prev_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._play_pause_btn = MaterialButton(playback_btns, text="▶ Play", variant="filled", height=30, padx=16, radius=8, bg=M3["surface"], command=self._toggle_playback)
        self._play_pause_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._next_btn = MaterialButton(playback_btns, text="Next ⏭", variant="tonal", height=30, padx=12, radius=8, bg=M3["surface"], command=self._playback_next)
        self._next_btn.pack(side=tk.LEFT)
        self._playback_status_var = tk.StringVar(value="")
        tk.Label(playback_bar, textvariable=self._playback_status_var, bg=M3["surface"], fg=M3["on_surface_muted"], font=FONTS["mono_sm"]).grid(row=0, column=2, sticky="e")

        # --- RIGHT BOTTOM: STORYLINE TIMELINE ---
        tl_panel = tk.Frame(right_vpane, bg=M3["surface_container"], highlightthickness=1, highlightbackground=M3["outline_variant"])
        right_vpane.add(tl_panel, minsize=280, height=320)

        transport = tk.Frame(tl_panel, bg=M3["surface_container"], padx=14, pady=8)
        transport.pack(fill=tk.X)
        tk.Label(transport, text="TIMELINE", bg=M3["surface_container"], fg=M3["primary"], font=FONTS["label"]).pack(side=tk.LEFT, padx=(0, 14))
        self._timeline_transport_buttons: list[MaterialButton] = []
        for label, fn in (("|<", lambda: self._set_playhead(0.0)), ("-1s", lambda: self._step_sec(-1.0)), ("-1f", lambda: self._step_frames(-1)), ("+1f", lambda: self._step_frames(1)), ("+1s", lambda: self._step_sec(1.0)), (">|", self._jump_end)):
            button = MaterialButton(transport, text=label, variant="tonal", height=26, padx=9, radius=8, bg=M3["surface_container"], command=fn)
            button.pack(side=tk.LEFT, padx=2)
            self._timeline_transport_buttons.append(button)
        self.timecode_var = tk.StringVar(value="00:00.000 / 00:00.000")
        tk.Label(transport, textvariable=self.timecode_var, bg=M3["surface_container"], fg=M3["on_surface"], font=FONTS["mono"]).pack(side=tk.RIGHT)

        make_hairline(tl_panel, "h").pack(fill=tk.X)
        self.timeline_view = DualTrackTimeline(
            tl_panel,
            get_project=lambda: self.project,
            get_thumbnail=lambda source_path: self._thumb_images.get(source_path.lower()),
            on_select_edl=self._on_timeline_select_edl,
            on_reorder_edl=self._on_timeline_reorder_edl,
            on_select_section=self._on_timeline_select_section,
            on_seek=self._set_playhead,
            on_segment_trimmed=self._on_timeline_segment_trimmed,
            on_toggle_section_included=self._toggle_section_included,
            on_remove_edl=self._on_timeline_remove_edl,
            get_dll_path=lambda: self.renderer.dll_path,
            show_edl_view=True,
            stab_var=self.stab_var,
            on_stab_changed=self._on_group_stab_changed,
        )
        self._reframe_stab_cb = self.timeline_view._stab_cb
        self.timeline_view.pack(fill=tk.BOTH, expand=True, padx=1, pady=1)

    def _add_slider(self, parent: tk.Frame, label: str, var: tk.DoubleVar, lo: float, hi: float, col: int) -> None:
        box = tk.Frame(parent, bg=M3["surface"])
        box.grid(row=0, column=col, sticky="ew", padx=(0, 12))
        top = tk.Frame(box, bg=M3["surface"])
        top.pack(fill=tk.X)
        tk.Label(top, text=label.upper(), bg=M3["surface"], fg=M3["on_surface_dim"], font=("Segoe UI", 7, "bold")).pack(side=tk.LEFT)
        val_lbl = tk.Label(top, text=f"{var.get():.0f}°", bg=M3["surface"], fg=M3["on_surface"], font=FONTS["mono_sm"])
        val_lbl.pack(side=tk.RIGHT)

        def on_slide(_v: str) -> None:
            val_lbl.configure(text=f"{var.get():.0f}°")
            if not self._updating_controls:
                self._on_reframe_changed()

        scale = tk.Scale(box, from_=lo, to=hi, orient=tk.HORIZONTAL, variable=var, showvalue=False, resolution=1, bg=M3["surface"], fg=M3["primary"], troughcolor=M3["surface_highest"], activebackground=M3["primary_hover"], highlightthickness=0, bd=0, sliderrelief=tk.FLAT, sliderlength=14, width=6, command=on_slide)
        scale.pack(fill=tk.X)
        if hasattr(self, "_reframe_scales"):
            self._reframe_scales.append(scale)
        var.trace_add("write", lambda *_: val_lbl.configure(text=f"{var.get():.0f}°"))

    def _set_sources_hover(self, active: bool) -> None:
        self._sources_hovering = active

    def _on_sources_mousewheel(self, event: tk.Event) -> None:
        if self._src_canvas is not None and self._sources_hovering and self._src_canvas.winfo_ismapped() and getattr(event, "delta", 0):
            self._src_canvas.yview_scroll(int(-1 * (event.delta / 120)), "units")

    # ==================================================================
    # Project Load / Save / Blocking Gate
    # ==================================================================
    def _reset_workspace_state(self) -> None:
        self.selected_edl_idx = -1
        self.selected_sec_idx = -1
        self.selected_src_idx = -1
        self.playhead_sec = 0.0
        self._current_image = None
        self._llm_preview_issue = ""
        self._analysis_total = 0
        self._analysis_done = 0
        self._analysis_current_path = ""
        self._analysis_step_msg = ""
        self._active_storyboard_source_idx = None
        saved_groups = (self.project.storyline_plan or {}).get("time_groups") or []
        self._storyline_groups_data = list(saved_groups) if isinstance(saved_groups, list) else []
        saved_stories = (self.project.storyline_plan or {}).get("story_groups") or []
        self._storyline_story_groups = list(saved_stories) if isinstance(saved_stories, list) else []
        self._storyline_overall_narrative = str((self.project.storyline_plan or {}).get("overall_narrative") or "")
        self._collapsed_story_groups = {
            str(sg.get("story_id") or "")
            for sg in self._storyline_story_groups
            if isinstance(sg, dict) and sg.get("excluded") and sg.get("story_id")
        }
        self._collapsed_clip_groups = {
            str(g.get("group_id") or "")
            for g in self._storyline_groups_data
            if isinstance(g, dict) and g.get("excluded") and g.get("group_id")
        }
        self._pending_group_edl_queue.clear()
        self._set_blocked(False)
        self._working_folder_var.set(self.project.working_folder or "No folder selected")
        self._rebuild_sources_grid()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        self._redraw_preview_canvas()
        self._update_project_header()
        self._storyboard_contact_sheet.clear()

    def _update_project_header(self) -> None:
        self._proj_title_var.set(self.project.name or (self.project.path.stem if self.project.path else "Untitled Project"))
        n_src = len(self.project.sources)
        n_ready = sum(1 for s in self.project.sources if s.status in ("ready", "ready_warn"))
        self._proj_meta_var.set(f"{n_ready}/{n_src} sources ready  ·  {len(self.project.edls)} EDL(s)")

    def _mark_saved(self) -> None:
        self._last_saved_at = time.monotonic()
        self._refresh_saved_label()

    def _refresh_saved_label(self) -> None:
        if self._saved_tick_id is not None:
            try:
                self.root.after_cancel(self._saved_tick_id)
            except Exception:
                pass
            self._saved_tick_id = None
        if self._last_saved_at is None:
            self._global_status_var.set("")
            return
        elapsed = max(0.0, time.monotonic() - self._last_saved_at)
        if elapsed < 60:
            text = "Saved Few Seconds Ago"
        else:
            mins = int(elapsed // 60)
            if mins < 60:
                text = f"Saved {mins} Minute ago" if mins == 1 else f"Saved {mins} Minutes ago"
            else:
                hrs = mins // 60
                text = f"Saved {hrs} Hour ago" if hrs == 1 else f"Saved {hrs} Hours ago"
        self._global_status_var.set(text)
        self._saved_tick_id = self.root.after(15000, self._refresh_saved_label)

    def _on_home_clicked(self) -> None:
        if self._analyzing_sources:
            messagebox.showinfo("Analysis Running", "Wait for all source clips to finish analyzing before leaving the project.")
            return
        self._show_start_view()

    def _pick_osvpy_dll(self) -> None:
        ftypes = [("osvpy native library", "*.dll")] if sys.platform == "win32" else [("Shared library", "*.so *.dylib"), ("All files", "*")]
        chosen = filedialog.askopenfilename(title="Select OpenOSV osvpy native library", filetypes=ftypes)
        if chosen:
            self.renderer.set_dll_path(chosen)
            self._start_view.refresh_dll_status()
            self._schedule_render(immediate=True)

    def _open_project_dialog(self) -> None:
        if self._analyzing_sources:
            return
        chosen = filedialog.askopenfilename(title="Open DuckDB Project", filetypes=[("DuckDB project", "*.duckdb"), ("All files", "*.*")])
        if chosen:
            self.load_project_file(chosen)

    def load_project_file(self, path: str) -> None:
        try:
            proj = load_project(path)
        except Exception as exc:
            messagebox.showerror("Failed to open project", str(exc))
            return
        state = _load_app_state()
        state["last_project_path"] = str(Path(path).resolve())
        state["last_save_dir"] = str(Path(path).resolve().parent)
        _save_app_state(state)

        self.project = proj
        self._reset_workspace_state()
        self._mark_saved()
        self._show_workspace_view()

        self._load_existing_thumbnails_async()
        pending = [i for i, s in enumerate(self.project.sources) if s.status not in ("ready", "ready_warn")]
        if pending:
            self._start_analysis_queue(pending)
        elif self.project.sources:
            self._analysis_summary_var.set("All sources analyzed & saved to DuckDB.")
            if self._analysis_progress is not None:
                self._analysis_progress.set_progress(1.0, M3["success"])

    def _save_project(self) -> None:
        target = self.project.path
        if target is None:
            chosen = filedialog.asksaveasfilename(title="Save Project as DuckDB", defaultextension=".duckdb", filetypes=[("DuckDB project", "*.duckdb"), ("All files", "*.*")])
            if not chosen:
                return
            target = Path(chosen)
            self.project.name = target.stem
        try:
            out = save_project(self.project, target)
            state = _load_app_state()
            state["last_project_path"] = str(out.resolve())
            state["last_save_dir"] = str(out.parent.resolve())
            _save_app_state(state)
            self._update_project_header()
            self._mark_saved()
        except Exception as exc:
            messagebox.showerror("Save failed", str(exc))

    def _save_project_quietly(self) -> None:
        if self.project.path is None:
            return
        try:
            save_project(self.project, self.project.path)
            self._update_project_header()
            self._mark_saved()
        except Exception as exc:
            _debug_log(f"[SaveProjectQuietly] FAILED path={self.project.path!s} error={exc}")

    def _set_blocked(self, blocked: bool) -> None:
        self._analyzing_sources = blocked
        if self._select_folder_btn is not None:
            self._select_folder_btn.set_enabled(not blocked)
        if self._reanalyze_btn is not None:
            self._reanalyze_btn.set_enabled(not blocked)
        self._rm_edl_btn.set_enabled(not blocked and not self._llm_edl_running and not self._storyline_running)
        if blocked:
            self._sb_content.pack_forget()
            self._sb_contact.pack_forget()
            self._sb_groups.pack_forget()
            self._sb_lock.pack(fill=tk.BOTH, expand=True)
        else:
            self._sb_lock.pack_forget()
            if self._active_storyboard_source_idx is not None and 0 <= self._active_storyboard_source_idx < len(self.project.sources):
                self._show_storyboard_contact_sheet(self._active_storyboard_source_idx)
            else:
                self._show_global_storyboard()
        self._update_storyline_buttons()
        self._draw_timeline()
        self._redraw_preview_canvas()

    # ==================================================================
    # Sources Recursive Scan + Card Grid + Auto Whisper Analysis
    # ==================================================================
    def _select_working_folder_dialog(self) -> None:
        if self._analyzing_sources:
            return
        initial = self.project.working_folder or ("E:\\" if Path("E:\\").exists() else "D:\\")
        folder = filedialog.askdirectory(title="Select Working Footage Folder (recursive)", initialdir=initial)
        if folder:
            self.load_working_folder(folder)

    def load_working_folder(self, folder_path: str) -> None:
        folder = Path(folder_path).resolve()
        if not folder.is_dir():
            return
        self.project.working_folder = str(folder)
        self._working_folder_var.set(str(folder))
        self._global_status_var.set("Scanning folder…")
        self.root.update_idletasks()

        discovered = _scan_working_folder(folder)
        for p in discovered:
            self.project.add_source(p)

        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
            except Exception as exc:
                self._global_status_var.set(f"DuckDB save error: {exc}")

        self._rebuild_sources_grid()
        self._update_project_header()

        if not discovered:
            self._analysis_summary_var.set("No supported video clips (.OSV/.MP4/.MOV) found.")
            return

        queue_indices = [i for i, s in enumerate(self.project.sources) if s.status not in ("ready", "ready_warn")]
        if queue_indices:
            self._global_status_var.set(f"Found {len(discovered)} clip(s) · analyzing {len(queue_indices)}…")
            self._start_analysis_queue(queue_indices)
        else:
            self._global_status_var.set(f"All {len(discovered)} clip(s) already analyzed.")
            self._analysis_summary_var.set("All sources ready.")
            if self._analysis_progress is not None:
                self._analysis_progress.set_progress(1.0, M3["success"])
            self._load_existing_thumbnails_async()

    def _rebuild_sources_grid(self) -> None:
        if self._src_inner is None:
            n = len(self.project.sources)
            self._src_count_var.set(f"{n} clip" if n == 1 else f"{n} clips")
            return
        for child in self._src_inner.winfo_children():
            child.destroy()
        self._source_cards.clear()
        self._src_inner.columnconfigure(0, weight=1)
        self._src_inner.columnconfigure(1, weight=1)

        if not self.project.sources:
            tk.Label(self._src_inner, text="Select a working folder\n(e.g. E:\\Osaka2026)\n\nClips load recursively and analyze\nautomatically into DuckDB.", bg=M3["surface"], fg=M3["on_surface_dim"], font=FONTS["caption"], justify=tk.CENTER, pady=40).grid(row=0, column=0, columnspan=2, sticky="ew")
            self._src_count_var.set("0 clips")
            return

        for idx, src in enumerate(self.project.sources):
            key = src.file_path.lower()
            photo = self._thumb_photos.get(key)
            if photo is None:
                im = self._thumb_images.get(key) or make_placeholder_thumb(CARD_THUMB_W, CARD_THUMB_H, "360" if src.file_path.lower().endswith(".osv") else "VID")
                photo = ImageTk.PhotoImage(im.resize((CARD_THUMB_W, CARD_THUMB_H), Image.Resampling.BILINEAR))
                self._thumb_photos[key] = photo
            card = SourceCard(self._src_inner, idx, src, self._on_source_card_clicked, thumb_photo=photo)
            r, c = divmod(idx, 2)
            card.grid(row=r, column=c, padx=4, pady=4, sticky="nsew")
            card.update_state(src, selected=(idx == self.selected_src_idx))
            self._source_cards[idx] = card

        n = len(self.project.sources)
        self._src_count_var.set(f"{n} clip" if n == 1 else f"{n} clips")

    def _on_source_card_clicked(self, idx: int) -> None:
        if self._analyzing_sources or not (0 <= idx < len(self.project.sources)):
            return
        if self.selected_src_idx == idx and self._active_storyboard_source_idx == idx:
            self.selected_src_idx = -1
            for i, card in self._source_cards.items():
                card.update_state(self.project.sources[i], selected=False)
            self._show_storyline_groups_panel()
            return
        self.selected_src_idx = idx
        for i, card in self._source_cards.items():
            card.update_state(self.project.sources[i], selected=(i == idx))
        self._show_storyboard_contact_sheet(idx)

    def _show_storyboard_contact_sheet(self, idx: int) -> None:
        if not (0 <= idx < len(self.project.sources)):
            self._show_global_storyboard()
            return
        src = self.project.sources[idx]
        self._active_storyboard_source_idx = idx
        self._sb_content.pack_forget()
        self._sb_groups.pack_forget()
        self._sb_lock.pack_forget()
        self._storyline_groups_visible = False
        self._sb_title_var.set(f"Contact Sheet for {src.clip_id or src.filename}")
        self._rm_edl_btn.pack_forget()
        self._build_groups_btn.pack_forget()
        self._group_stories_btn.pack_forget()
        self._sb_back_btn.pack(side=tk.RIGHT)
        self._sb_contact.pack(fill=tk.BOTH, expand=True)
        if not self._llm_edl_running:
            self._llm_progress_var.set("")
            self._llm_progress_label.pack_forget()
            self._llm_progress_bar.pack_forget()
            self._add_contact_sheet_btn.set_text("Add To Timeline")
            self._llm_preview_issue = ""
            self._redraw_preview_canvas()
        self._storyboard_contact_sheet.show_source(src)
        events = (src.contact_card or {}).get("events") or []
        self._add_contact_sheet_btn.set_enabled(bool(events) and not self._analyzing_sources and not self._llm_edl_running)

    def _show_global_storyboard(self) -> None:
        self._show_storyline_groups_panel()

    def _reanalyze_selected_source(self) -> None:
        if self._analyzing_sources:
            return
        if not (0 <= self.selected_src_idx < len(self.project.sources)):
            messagebox.showinfo("Select a Clip", "Click a source card to select it for re-analysis.")
            return
        self._start_analysis_queue([self.selected_src_idx], force_reanalyze=True)

    def _thumbnail_cache_dir(self, project_path: Path | None) -> Path:
        if project_path is not None:
            return project_path.parent / ".storyline_thumbs" / "source_thumbnails"
        return THUMB_CACHE_DIR

    def _load_existing_thumbnails_async(self) -> None:
        work = [(i, s.file_path) for i, s in enumerate(self.project.sources)]
        if not work:
            return
        wf = Path(self.project.working_folder) if self.project.working_folder else None
        cache_dir = self._thumbnail_cache_dir(self.project.path)
        dll = self.renderer.dll_path

        def worker() -> None:
            for idx, fp in work:
                if self._analysis_stop:
                    return
                cached_file = cache_dir / f"{Path(fp).stem}.jpg"
                if fp.lower() in self._thumb_images and cached_file.is_file():
                    continue
                im = extract_clip_thumbnail(fp, CARD_THUMB_W * 2, CARD_THUMB_H * 2, working_folder=wf, cache_dir=cache_dir, dll_path=dll)
                self._thumb_images[fp.lower()] = im
                self.root.after(0, lambda i=idx, p=fp, img=im: self._apply_card_thumbnail(i, p, img))

        threading.Thread(target=worker, daemon=True).start()

    def _apply_card_thumbnail(self, idx: int, file_path: str, im: Image.Image) -> None:
        key = file_path.lower()
        photo = ImageTk.PhotoImage(im.resize((CARD_THUMB_W, CARD_THUMB_H), Image.Resampling.BILINEAR))
        self._thumb_photos[key] = photo
        card = self._source_cards.get(idx)
        if card is not None and card.winfo_exists():
            card.set_thumbnail(photo)
        if hasattr(self, "timeline_view"):
            self.timeline_view.redraw()
        if self._analyzing_sources and self._analysis_current_path.lower() == key:
            self._redraw_preview_canvas()

    def _start_analysis_queue(self, indices: list[int], force_reanalyze: bool = False) -> None:
        if self._analyzing_sources or not indices:
            return
        self._analysis_total = len(indices)
        self._analysis_done = 0
        self._analysis_step_msg = "Starting…"
        if self._analysis_progress is not None:
            self._analysis_progress.set_progress(0.0, M3["primary"])
        self._analysis_summary_var.set(f"Analyzing 0 / {self._analysis_total} clips…")
        for i in indices:
            if 0 <= i < len(self.project.sources):
                self.project.sources[i].status = "pending"
                if i in self._source_cards:
                    self._source_cards[i].update_state(self.project.sources[i], selected=(i == self.selected_src_idx))
        self._set_blocked(True)
        work = [(i, self.project.sources[i].file_path) for i in indices if 0 <= i < len(self.project.sources)]
        threading.Thread(target=self._analysis_worker, args=(work, force_reanalyze), daemon=True).start()

    def _analysis_worker(self, work: list[tuple[int, str]], force_reanalyze: bool) -> None:
        wf = Path(self.project.working_folder) if self.project.working_folder else None
        dll = self.renderer.dll_path
        db_path = self.project.path
        cache_dir = self._thumbnail_cache_dir(db_path)

        for pos, (idx, file_path) in enumerate(work, start=1):
            if self._analysis_stop:
                return
            src_path = Path(file_path)
            self.root.after(0, lambda i=idx, fp=file_path, p=pos: self._on_clip_analysis_started(i, fp, p))

            try:
                im = extract_clip_thumbnail(src_path, 640, 360, working_folder=wf, cache_dir=cache_dir, dll_path=dll)
                self._thumb_images[file_path.lower()] = im
                self.root.after(0, lambda i=idx, fp=file_path, img=im: self._apply_card_thumbnail(i, fp, img))
            except Exception:
                pass

            card: dict[str, Any] | None = None
            cs_json_path: Path | None = (wf / "ContactSheets" / f"{src_path.stem}.json") if wf else None
            if cs_json_path and not force_reanalyze and cs_json_path.is_file():
                try:
                    loaded = json.loads(cs_json_path.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict) and loaded.get("events"):
                        card = loaded
                        self.root.after(0, lambda: self._on_clip_progress("Loaded existing Contact Sheet JSON…"))
                except Exception:
                    card = None

            err_msg: str | None = None
            if card is None:
                try:
                    card = build_contact_card(src_path, run_whisper=True, on_progress=lambda m: self.root.after(0, lambda msg=m: self._on_clip_progress(msg)))
                    if cs_json_path is not None:
                        try:
                            cs_json_path.parent.mkdir(parents=True, exist_ok=True)
                            cs_json_path.write_text(json.dumps(card, indent=2, ensure_ascii=False), encoding="utf-8")
                        except Exception:
                            pass
                except Exception as exc:
                    err_msg = str(exc)

            if 0 <= idx < len(self.project.sources):
                src_obj = self.project.sources[idx]
                if card is not None:
                    src_obj.apply_contact_card(card)
                else:
                    src_obj.status = "error"
                    src_obj.error_text = err_msg or "Unknown error"
                if db_path is not None:
                    try:
                        upsert_source_media(db_path, src_obj, idx)
                    except Exception:
                        pass

            self.root.after(0, lambda i=idx, p=pos: self._on_clip_analysis_finished(i, p))

        self.root.after(0, self._on_analysis_all_complete)

    def _on_clip_analysis_started(self, idx: int, file_path: str, pos: int) -> None:
        self._analysis_current_path = file_path
        self._analysis_step_msg = f"Analyzing clip {pos} of {self._analysis_total}…"
        if 0 <= idx < len(self.project.sources):
            self.project.sources[idx].status = "analyzing"
            if idx in self._source_cards:
                self._source_cards[idx].update_state(self.project.sources[idx], selected=(idx == self.selected_src_idx))
        self._analysis_summary_var.set(f"[{pos}/{self._analysis_total}] {Path(file_path).name}")
        self._sb_lock_msg.configure(text=f"Processing clip {pos} of {self._analysis_total}\n{Path(file_path).name}")
        self.render_status_var.set(f"Analyzing {pos}/{self._analysis_total}…")
        self._redraw_preview_canvas()

    def _on_clip_progress(self, msg: str) -> None:
        self._analysis_step_msg = msg
        self._redraw_preview_canvas()

    def _on_clip_analysis_finished(self, idx: int, pos: int) -> None:
        self._analysis_done = pos
        if self._analysis_progress is not None:
            self._analysis_progress.set_progress(pos / max(1, self._analysis_total), M3["primary"])
        if 0 <= idx < len(self.project.sources) and idx in self._source_cards:
            self._source_cards[idx].update_state(self.project.sources[idx], selected=(idx == self.selected_src_idx))
        self._update_project_header()
        if self.project.path is not None:
            self._mark_saved()

    def _on_analysis_all_complete(self) -> None:
        self._analysis_current_path = ""
        self._analysis_step_msg = ""
        if self._analysis_progress is not None:
            self._analysis_progress.set_progress(1.0, M3["success"])
        n_err = sum(1 for s in self.project.sources if s.status == "error")
        self._analysis_summary_var.set(f"Done · {self._analysis_done} processed ({n_err} error(s))." if n_err else f"All {len(self.project.sources)} clip(s) analyzed & saved to DuckDB.")
        self.render_status_var.set("Ready")
        self._set_blocked(False)
        self._update_project_header()
        if self.project.path is not None:
            self._mark_saved()

    # ==================================================================
    # Preview Canvas & Timeline
    # ==================================================================
    def _redraw_preview_canvas(self) -> None:
        c = self.preview_canvas
        c.delete("all")
        cw, ch = max(10, c.winfo_width()), max(10, c.winfo_height())

        if self._analyzing_sources:
            im = self._thumb_images.get(self._analysis_current_path.lower())
            if im is not None:
                iw, ih = im.size
                scale = min(cw / iw, ch / ih)
                nw, nh = max(1, int(iw * scale)), max(1, int(ih * scale))
                resized = im.resize((nw, nh), Image.Resampling.BILINEAR).convert("RGBA")
                overlay = Image.new("RGBA", (nw, nh), (11, 13, 18, 165))
                self._photo = ImageTk.PhotoImage(Image.alpha_composite(resized, overlay).convert("RGB"))
                c.create_image(cw // 2, ch // 2, image=self._photo, anchor=tk.CENTER)
            c.create_text(cw // 2, ch // 2 - 14, text="Analyzing…", fill=M3["on_surface"], font=("Segoe UI", 22, "bold"))
            if self._analysis_current_path:
                c.create_text(cw // 2, ch // 2 + 18, text=Path(self._analysis_current_path).name, fill=M3["primary"], font=FONTS["mono_sm"])
            if self._analysis_step_msg:
                c.create_text(cw // 2, ch // 2 + 40, text=self._analysis_step_msg, fill=M3["on_surface_muted"], font=FONTS["caption"], width=max(160, cw - 60), justify=tk.CENTER)
            return

        if self._current_image is None:
            c.create_text(cw // 2, ch // 2, text="Select a source clip or EDL segment to preview", fill=M3["on_surface_dim"], font=FONTS["body"])
            return

        iw, ih = self._current_image.size
        scale = min(cw / iw, ch / ih)
        self._photo = ImageTk.PhotoImage(self._current_image.resize((max(1, int(iw * scale)), max(1, int(ih * scale))), Image.Resampling.BILINEAR))
        c.create_image(cw // 2, ch // 2, image=self._photo, anchor=tk.CENTER)
        cur = self._current_segment()
        is_360 = self._is_seg_360(cur[1]) if cur else False
        if hasattr(self, "_reframe_readout_var"):
            if is_360:
                self._reframe_readout_var.set(f"Yaw {self.yaw_var.get():.0f}°  ·  Pitch {self.pitch_var.get():.0f}°  ·  FOV {self.fov_var.get():.0f}°")
            else:
                self._reframe_readout_var.set("")
        if is_360 and getattr(self, "_preview_dragging", False):
            self._draw_3d_orientation_sphere(c, cw, ch)
        self._draw_llm_preview_issue(c, cw, ch)

    def _is_seg_360(self, seg: EDLSegment | None) -> bool:
        if seg is None:
            return False
        return bool(seg.is_360 or (seg.source_path and Path(seg.source_path).suffix.lower() == ".osv"))

    def _on_preview_drag_start(self, event: tk.Event) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or self._reframe_running:
            return
        cur = self._current_segment()
        if not cur or not self._is_seg_360(cur[1]):
            return
        self._preview_dragging = True
        self._preview_drag_start = (float(event.x), float(event.y), float(self.yaw_var.get()), float(self.pitch_var.get()))
        self.preview_canvas.configure(cursor="fleur")
        self._redraw_preview_canvas()

    def _on_preview_drag_move(self, event: tk.Event) -> None:
        if not getattr(self, "_preview_dragging", False) or getattr(self, "_preview_drag_start", None) is None:
            return
        sx, sy, s_yaw, s_pitch = self._preview_drag_start
        cw = max(120, self.preview_canvas.winfo_width())
        fov = float(self.fov_var.get())
        deg_per_px = max(0.08, fov / float(cw))
        dx = float(event.x) - sx
        dy = float(event.y) - sy
        new_yaw = ((s_yaw - dx * deg_per_px) + 180.0) % 360.0 - 180.0
        new_pitch = max(-90.0, min(90.0, s_pitch + dy * deg_per_px))
        self._updating_controls = True
        self.yaw_var.set(new_yaw)
        self.pitch_var.set(new_pitch)
        self._updating_controls = False
        self._on_reframe_changed()
        self._redraw_preview_canvas()

    def _on_preview_drag_end(self, _event: tk.Event) -> None:
        if not getattr(self, "_preview_dragging", False):
            return
        self._preview_dragging = False
        self._preview_drag_start = None
        self.preview_canvas.configure(cursor="crosshair")
        self._redraw_preview_canvas()
        self._schedule_render(immediate=True)
        self._save_project_quietly()

    def _on_preview_wheel(self, event: tk.Event) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or self._reframe_running:
            return
        cur = self._current_segment()
        if not cur or not self._is_seg_360(cur[1]):
            return
        if hasattr(event, "num") and event.num == 4:
            step = -5.0
        elif hasattr(event, "num") and event.num == 5:
            step = 5.0
        else:
            delta = float(getattr(event, "delta", 0))
            if delta == 0:
                return
            step = -5.0 if delta > 0 else 5.0
        new_fov = max(50.0, min(140.0, float(self.fov_var.get()) + step))
        self._updating_controls = True
        self.fov_var.set(new_fov)
        self._updating_controls = False
        self._on_reframe_changed()
        self._redraw_preview_canvas()

    def _draw_3d_orientation_sphere(self, canvas: tk.Canvas, cw: int, ch: int) -> None:
        import math

        radius = max(36.0, min(72.0, min(cw, ch) * 0.16))
        margin = 16.0
        cx = cw - radius - margin
        cy = radius + margin
        yaw_deg = float(self.yaw_var.get())
        pitch_deg = float(self.pitch_var.get())
        fov_deg = float(self.fov_var.get())
        # Reverse both rotation directions relative to camera drag viewpoint
        yaw_r = math.radians(-yaw_deg)
        pitch_r = math.radians(-pitch_deg)
        cos_y, sin_y = math.cos(yaw_r), math.sin(yaw_r)
        cos_p, sin_p = math.cos(pitch_r), math.sin(pitch_r)
        line_color = "#ffffff"
        line_width = 3

        def project(lat_deg: float, lon_deg: float) -> tuple[float, float, float]:
            lat = math.radians(lat_deg)
            lon = math.radians(lon_deg)
            x = math.cos(lat) * math.sin(lon)
            y = math.sin(lat)
            z = math.cos(lat) * math.cos(lon)
            xr = x * cos_y - z * sin_y
            zr = x * sin_y + z * cos_y
            yr = y * cos_p + zr * sin_p
            zf = -y * sin_p + zr * cos_p
            return cx + xr * radius, cy - yr * radius, zf

        # Outer sphere boundary (white, thicker)
        canvas.create_oval(
            cx - radius, cy - radius, cx + radius, cy + radius,
            outline=line_color, width=line_width, fill="",
        )

        # Single horizontal line (equator, lat=0)
        pts: list[float] = []
        for lon in range(-180, 181, 6):
            px, py, zf = project(0.0, lon)
            if zf >= -0.05:
                pts.extend((px, py))
            else:
                if len(pts) >= 4:
                    canvas.create_line(*pts, fill=line_color, width=line_width, smooth=True)
                pts = []
        if len(pts) >= 4:
            canvas.create_line(*pts, fill=line_color, width=line_width, smooth=True)

        # Single vertical line (prime meridian, lon=0)
        pts = []
        for lat in range(-90, 91, 6):
            px, py, zf = project(lat, 0.0)
            if zf >= -0.05:
                pts.extend((px, py))
            else:
                if len(pts) >= 4:
                    canvas.create_line(*pts, fill=line_color, width=line_width, smooth=True)
                pts = []
        if len(pts) >= 4:
            canvas.create_line(*pts, fill=line_color, width=line_width, smooth=True)

        # Orientation badge below the sphere
        badge_y = min(ch - 14, cy + radius + 14)
        canvas.create_text(
            cx, badge_y,
            text=f"Yaw {yaw_deg:.0f}°  ·  Pitch {pitch_deg:.0f}°  ·  FOV {fov_deg:.0f}°",
            fill=line_color,
            font=FONTS["mono_sm"],
            anchor=tk.CENTER,
        )

    def _draw_llm_preview_issue(self, canvas: tk.Canvas, width: int, height: int) -> None:
        issue = self._llm_preview_issue.strip()
        if not issue or width < 100 or height < 80:
            return
        if len(issue) > 420:
            issue = issue[:417] + "..."
        box_top = max(8, height - 88)
        if "DROPPED" in issue or "needs_adjust" in issue:
            outline = M3["warning"]
        elif issue.startswith("KEPT"):
            outline = M3["success"]
        else:
            outline = M3["outline_variant"]
        canvas.create_rectangle(10, box_top, width - 10, height - 10, fill=M3["surface_container"], outline=outline, width=2 if outline != M3["outline_variant"] else 1)
        canvas.create_text(
            18,
            box_top + 8,
            text=issue,
            anchor=tk.NW,
            fill=M3["on_surface"],
            font=FONTS["caption"],
            width=max(80, width - 38),
            justify=tk.LEFT,
        )

    def _add_edl_dialog(self) -> None:
        if self._analyzing_sources or self._llm_edl_running:
            return
        paths = filedialog.askopenfilenames(title="Add EDL JSON Script(s)", filetypes=[("JSON files", "*.json"), ("All files", "*.*")])
        if paths:
            self.add_edl_files(list(paths))

    def add_edl_files(self, paths: list[str]) -> None:
        if self._llm_edl_running:
            return
        added = False
        first_new_idx = len(self.project.edls)
        for p in paths:
            try:
                doc = load_edl(p)
                if not doc.name:
                    doc.name = f"EDL{len(self.project.edls) + 1} · {doc.path.stem}"
                self.project.add_edl(doc)
                added = True
            except Exception as exc:
                messagebox.showerror("Failed to load EDL", f"{p}\n\n{exc}")
        if not added:
            return
        self._rebuild_storyboard_tree()
        self._update_project_header()
        if first_new_idx < len(self.project.edls) and self.project.edls[first_new_idx].segments:
            self._select_section(first_new_idx, 0, jump_playhead=True)
        self._draw_timeline()
        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
            except Exception:
                pass

    def _add_contact_sheet_to_timeline(self) -> None:
        idx = self._active_storyboard_source_idx
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or idx is None or not (0 <= idx < len(self.project.sources)):
            return
        src = self.project.sources[idx]
        if not (src.contact_card or {}).get("events"):
            messagebox.showerror("Cannot Add To Timeline", "The selected Contact Sheet has no events to analyze.")
            return

        self._llm_edl_running = True
        project = self.project
        if self._llm_edl_project is not project or self._llm_edl_source_path != src.file_path:
            self._llm_edl_draft_id = None
        self._llm_edl_project = project
        self._llm_edl_source_path = src.file_path
        self._llm_preview_issue = ""
        self._redraw_preview_canvas()
        if self._scrub_after_id:
            self.root.after_cancel(self._scrub_after_id)
            self._scrub_after_id = None
        self._req_id += 1
        self._add_contact_sheet_btn.set_text("Analyzing…")
        self._add_contact_sheet_btn.set_enabled(False)
        self._rm_edl_btn.set_enabled(False)
        for button in self._timeline_transport_buttons:
            button.set_enabled(False)
        self._set_llm_progress("Pass 1: starting EDL analysis…")
        self._draw_timeline()
        threading.Thread(
            target=self._generate_contact_sheet_edl,
            args=(project, src.file_path, dict(src.contact_card)),
            daemon=True,
        ).start()

    def _queue_llm_progress(self, message: str) -> None:
        if self._analysis_stop:
            return
        self.root.after(0, lambda text=message: self._set_llm_progress(text))

    def _queue_llm_draft_update(
        self,
        project: ProjectDocument,
        doc: EDLDocument,
        pass1_complete: bool = False,
    ) -> None:
        if self._analysis_stop:
            return
        self.root.after(
            0,
            lambda target=project, draft=doc, is_pass1=pass1_complete:
                self._apply_llm_draft_update(target, draft, is_pass1),
        )

    def _apply_llm_draft_update(self, project: ProjectDocument, doc: EDLDocument, pass1_complete: bool) -> None:
        if self.project is not project or not self._llm_edl_running:
            return
        if not doc.segments:
            if pass1_complete:
                self._set_llm_progress("Pass 1 completed without any valid EDL segments.")
            return
        self._upsert_llm_draft(project, doc)
        if pass1_complete:
            self._set_llm_progress("Pass 1 complete — draft shown in the timeline.")

    def _find_storyline_draft_idx(self, project: ProjectDocument, source_path: str | None) -> int | None:
        if not source_path:
            return None
        try:
            target = str(Path(source_path).resolve()).lower()
        except Exception:
            target = source_path.lower()
        for idx, existing in enumerate(project.edls):
            if existing.schema_kind != "storyline_clip":
                continue
            raw_src = str((existing.raw or {}).get("source_path") or (existing.path or ""))
            if not raw_src:
                continue
            try:
                cand = str(Path(raw_src).resolve()).lower()
            except Exception:
                cand = raw_src.lower()
            if cand == target:
                return idx
        return None

    def _upsert_llm_draft(self, project: ProjectDocument, doc: EDLDocument, *, finalize: bool = False) -> int | None:
        if self.project is not project or not doc.segments:
            return None

        draft_idx = next(
            (idx for idx, existing in enumerate(project.edls) if existing.edl_id == self._llm_edl_draft_id),
            None,
        ) if self._llm_edl_draft_id else None
        if draft_idx is None:
            src_hint = self._llm_edl_source_path or next((s.source_path for s in doc.segments if s.source_path), "")
            draft_idx = self._find_storyline_draft_idx(project, src_hint)

        old_doc = project.edls[draft_idx] if draft_idx is not None else None
        old_segment_id: str | None = None
        old_local_sec = 0.0
        if (
            old_doc is not None
            and self.selected_edl_idx == draft_idx
            and 0 <= self.selected_sec_idx < len(old_doc.segments)
        ):
            old_seg = old_doc.segments[self.selected_sec_idx]
            old_segment_id = old_seg.id
            edl_start = project.start_time_for(draft_idx, self.selected_sec_idx)
            old_local_sec = max(0.0, min(self.playhead_sec - edl_start, old_seg.duration_sec))

        if draft_idx is None:
            project.add_edl(doc)
            self._llm_edl_draft_id = doc.edl_id
            self._sort_project_edls_by_time(project)
            draft_idx = next(
                (idx for idx, existing in enumerate(project.edls) if existing.edl_id == doc.edl_id),
                len(project.edls) - 1,
            )
        else:
            prev_doc = project.edls[draft_idx]
            doc.edl_id = prev_doc.edl_id
            if isinstance(prev_doc.raw, dict) and isinstance(prev_doc.raw.get("storyline"), dict):
                sl_copy = dict(prev_doc.raw["storyline"])
                sl_copy["status"] = "edl_ready" if finalize else "generating_edl"
                sl_copy["error_text"] = ""
                doc.raw = dict(doc.raw or {})
                doc.raw["storyline"] = sl_copy
                for k in ("source_uid", "source_path", "estimated_duration_sec"):
                    if prev_doc.raw.get(k) is not None and k not in doc.raw:
                        doc.raw[k] = prev_doc.raw[k]
                doc.schema_kind = "edl" if finalize else prev_doc.schema_kind
                if not doc.path and prev_doc.path:
                    doc.path = prev_doc.path
            project.edls[draft_idx] = doc
            self._llm_edl_draft_id = doc.edl_id

        new_sec_idx = next(
            (idx for idx, seg in enumerate(doc.segments) if seg.id == old_segment_id),
            0,
        )
        self.selected_edl_idx = draft_idx
        self.selected_sec_idx = new_sec_idx
        self.playhead_sec = project.start_time_for(draft_idx, new_sec_idx) + min(
            old_local_sec,
            doc.segments[new_sec_idx].duration_sec,
        )
        self._rebuild_storyboard_tree()
        self._select_section(draft_idx, new_sec_idx, jump_playhead=False)
        self._draw_timeline()
        self._update_project_header()
        return draft_idx

    def _queue_llm_preview_frame(self, project: ProjectDocument, sample: PreviewSample) -> None:
        if self._analysis_stop:
            return
        self.root.after(0, lambda target=project, frame=sample: self._show_llm_preview_frame(target, frame))

    def _show_llm_preview_frame(self, project: ProjectDocument, sample: PreviewSample) -> None:
        if self.project is not project or not self._llm_edl_running or not self._llm_edl_draft_id:
            return
        draft_idx = next(
            (idx for idx, doc in enumerate(project.edls) if doc.edl_id == self._llm_edl_draft_id),
            None,
        )
        if draft_idx is None:
            return
        doc = project.edls[draft_idx]
        sec_idx = next(
            (idx for idx, seg in enumerate(doc.segments) if seg.id == sample.segment_id),
            None,
        )
        if sec_idx is None:
            return

        seg = doc.segments[sec_idx]
        local_sec = max(0.0, min(sample.source_sec - seg.in_sec, seg.duration_sec))
        self.selected_edl_idx = draft_idx
        self.selected_sec_idx = sec_idx
        self.playhead_sec = project.start_time_for(draft_idx, sec_idx) + local_sec
        self._updating_controls = True
        self.yaw_var.set(sample.yaw)
        self.pitch_var.set(sample.pitch)
        self.fov_var.set(sample.fov)
        self.stab_var.set(sample.stab)
        self._updating_controls = False
        self._refresh_kf_ui(doc, seg)
        self._current_image = sample.image
        self._req_id += 1
        if self._scrub_after_id:
            self.root.after_cancel(self._scrub_after_id)
            self._scrub_after_id = None
        self.timecode_var.set(f"{self._fmt_tc(self.playhead_sec)} / {self._fmt_tc(project.total_duration_sec)}")
        self.render_status_var.set(
            f"Pass {sample.pass_number} · {sample.segment_id} · f{sample.frame_index} · yaw {sample.yaw:.0f}° / pitch {sample.pitch:.0f}° / fov {sample.fov:.0f}°"
        )
        self._draw_timeline()
        self._redraw_preview_canvas()
        self._set_llm_progress(f"Pass {sample.pass_number}: viewing {sample.segment_id} at {sample.source_sec:.2f}s")

    def _queue_llm_preview_issue(self, project: ProjectDocument, segment_id: str, status: str, issue: str) -> None:
        if self._analysis_stop:
            return
        self.root.after(
            0,
            lambda target=project, sid=segment_id, result=status, details=issue:
                self._show_llm_preview_issue(target, sid, result, details),
        )

    def _show_llm_preview_issue(self, project: ProjectDocument, segment_id: str, status: str, issue: str) -> None:
        if self.project is not project or not self._llm_edl_running:
            return
        description = issue or ("No issue identified; the framing was accepted." if status == "ok" else "No issue description returned.")
        self._llm_preview_issue = f"Pass 3 · {segment_id} ({status}): {description}"
        self._redraw_preview_canvas()
        self._set_llm_progress(f"Pass 3: {segment_id} {status} — {description}")

    def _set_llm_progress(self, message: str) -> None:
        self._llm_progress_var.set(message)
        if not self._llm_progress_label.winfo_manager():
            self._llm_progress_label.pack(fill=tk.X, padx=10, pady=(4, 0))
        if not self._llm_progress_bar.winfo_manager():
            self._llm_progress_bar.pack(fill=tk.X, padx=10, pady=(3, 0))
        if message.startswith("Pass 3: rendering preview"):
            self._llm_preview_issue = ""
            self._redraw_preview_canvas()
        self._llm_progress_label.configure(fg=M3["primary"])
        if message.startswith("Pass 1"):
            self._llm_progress_bar.set_progress(0.12, M3["primary"])
        elif message.startswith("Pass 2"):
            self._llm_progress_bar.set_progress(0.42, M3["primary"])
        elif message.startswith("Pass 3"):
            self._llm_progress_bar.set_progress(0.76, M3["primary"])
        elif "complete" in message.lower():
            self._llm_progress_bar.set_progress(1.0, M3["success"])
            self._llm_progress_label.configure(fg=M3["success"])
        elif "failed" in message.lower():
            self._llm_progress_bar.set_progress(1.0, M3["error"])
            self._llm_progress_label.configure(fg=M3["error"])
        self._global_status_var.set(message)

    def _project_llm_kwargs(self, project: ProjectDocument) -> dict[str, Any]:
        provider = (getattr(project, "llm_provider", "") or "gemini").strip().lower()
        if provider == "ollama":
            return {
                "provider": "ollama",
                "model": (getattr(project, "llm_ollama_model", "") or None),
                "ollama_base_url": (getattr(project, "llm_ollama_url", "") or None),
            }
        return {
            "provider": "gemini",
            "api_key": (getattr(project, "llm_gemini_key", "") or None),
        }

    def _generate_contact_sheet_edl(
        self,
        project: ProjectDocument,
        source_path: str,
        contact_card: dict[str, Any],
    ) -> None:
        doc: EDLDocument | None = None
        error: str | None = None
        try:
            from llm_edl import generate_edl_2pass

            with TemporaryDirectory(prefix="osv_agent_edit_llm_") as work_dir:
                doc, _meta = generate_edl_2pass(
                    source_path,
                    contact_card,
                    work_dir,
                    refine_iters=1,
                    **self._project_llm_kwargs(project),
                    on_progress=self._queue_llm_progress,
                    on_pass1_complete=lambda draft: self._queue_llm_draft_update(project, draft, pass1_complete=True),
                    on_edl_update=lambda draft: self._queue_llm_draft_update(project, draft),
                    on_pass2_preview=lambda sample: self._queue_llm_preview_frame(project, sample),
                    on_preview_frame=lambda sample: self._queue_llm_preview_frame(project, sample),
                    on_pass3_result=lambda segment_id, status, issue: self._queue_llm_preview_issue(
                        project, segment_id, status, issue
                    ),
                )
            if not doc.segments:
                raise RuntimeError("The LLM did not return any valid EDL segments.")
        except Exception as exc:
            error = str(exc)
        if self._analysis_stop:
            return
        self.root.after(
            0,
            lambda target=project, result=doc, failure=error: self._finish_contact_sheet_edl(target, result, failure),
        )

    def _finish_contact_sheet_edl(
        self,
        project: ProjectDocument,
        doc: EDLDocument | None,
        error: str | None,
    ) -> None:
        self._llm_edl_running = False
        active_idx = self._active_storyboard_source_idx
        active_events = (
            (self.project.sources[active_idx].contact_card or {}).get("events") or []
            if active_idx is not None and 0 <= active_idx < len(self.project.sources)
            else []
        )
        self._add_contact_sheet_btn.set_enabled(bool(active_events) and not self._analyzing_sources)
        self._rm_edl_btn.set_enabled(not self._analyzing_sources and not self._storyline_running)
        for button in self._timeline_transport_buttons:
            button.set_enabled(not self._analyzing_sources and not self._storyline_running)
        self._update_storyline_buttons()
        self._draw_timeline()
        if self.project is not project:
            self._llm_edl_project = None
            self._llm_edl_source_path = None
            self._llm_edl_draft_id = None
            self._llm_preview_issue = ""
            self._redraw_preview_canvas()
            self._set_llm_progress("LLM result discarded because the project changed.")
            messagebox.showwarning("Project Changed", "The project changed during LLM analysis. The generated EDL was not added.")
            return

        if error or doc is None:
            self._add_contact_sheet_btn.set_text("Retry")
            self._set_llm_progress(f"LLM analysis failed: {error or 'The LLM returned no EDL.'}")
            return

        edl_idx = self._upsert_llm_draft(project, doc, finalize=True)
        if edl_idx is None:
            self._add_contact_sheet_btn.set_text("Retry")
            self._set_llm_progress("LLM analysis returned an empty EDL.")
            return
        self._show_global_storyboard()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        self._update_project_header()
        self._add_contact_sheet_btn.set_text("Add To Timeline")
        self._set_llm_progress("LLM analysis complete — EDL added to timeline.")
        self._schedule_render(immediate=True)

        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
                self._mark_saved()
            except Exception as exc:
                messagebox.showerror("Save failed", str(exc))
        self._llm_edl_project = None
        self._llm_edl_source_path = None
        self._llm_edl_draft_id = None

    def _set_details_text(self, text: str) -> None:
        self.details_text.configure(state=tk.NORMAL)
        self.details_text.delete("1.0", tk.END)
        self.details_text.insert("1.0", text)
        self.details_text.configure(state=tk.DISABLED)

    def _show_storyline_draft_details(self, doc: EDLDocument) -> None:
        raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
        sl_meta = raw_doc.get("storyline") if isinstance(raw_doc.get("storyline"), dict) else {}
        lines = [
            f"Clip: {doc.name}",
            f"Role: {str(sl_meta.get('story_role') or 'clip').upper()}  |  Score: {sl_meta.get('story_score', '?')}/10",
            f"Status: {sl_meta.get('status') or 'pending_edl'}",
        ]
        est = raw_doc.get("estimated_duration_sec")
        if est is not None:
            lines.append(f"Source duration: {float(est):.1f}s")
        if sl_meta.get("visual_summary"):
            lines.append(f"Visual: {sl_meta['visual_summary']}")
        if sl_meta.get("story_reason"):
            lines.append(f"Reason: {sl_meta['story_reason']}")
        if sl_meta.get("error_text"):
            lines.append(f"Error: {sl_meta['error_text']}")
        self._set_details_text("\n".join(lines))

    def _find_source_for_edl(self, project: ProjectDocument, doc: EDLDocument) -> SourceMediaItem | None:
        raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
        uid = str(raw_doc.get("source_uid") or "")
        if uid:
            for src in project.sources:
                if src.source_uid == uid:
                    return src
        raw_path = str(raw_doc.get("source_path") or (doc.path or ""))
        if not raw_path:
            return None
        try:
            target = str(Path(raw_path).resolve()).lower()
        except Exception:
            target = raw_path.lower()
        for src in project.sources:
            try:
                cand = str(Path(src.file_path).resolve()).lower()
            except Exception:
                cand = src.file_path.lower()
            if cand == target:
                return src
        return None

    def _update_storyline_buttons(self) -> None:
        if not hasattr(self, "_build_groups_btn"):
            return
        busy = (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._storyline_overall_running
            or self._build_group_edls_running
        )
        has_sources = bool(self.project.sources)
        self._build_groups_btn.set_enabled(has_sources and not busy)
        if hasattr(self, "_group_stories_btn"):
            has_groups = bool(self._storyline_groups_data or (self.project.storyline_plan or {}).get("time_groups"))
            self._group_stories_btn.set_enabled(has_groups and not busy)
        self._update_reframe_buttons()

    def _update_reframe_buttons(self) -> None:
        if not hasattr(self, "_rerun_reframe_btn") or not hasattr(self, "_rerun_reframe_selected_btn"):
            return
        busy = (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._storyline_overall_running
            or self._build_group_edls_running
            or self._reframe_running
        )
        has_edl = 0 <= self.selected_edl_idx < len(self.project.edls)
        edl_doc = self.project.edls[self.selected_edl_idx] if has_edl else None
        has_sec = (
            edl_doc is not None
            and 0 <= self.selected_sec_idx < len(edl_doc.segments)
        )
        sel_seg = edl_doc.segments[self.selected_sec_idx] if (has_sec and edl_doc is not None) else None
        sel_is_360 = self._is_seg_360(sel_seg) if has_sec else False
        edl_has_360 = bool(edl_doc and any(self._is_seg_360(s) for s in edl_doc.segments))

        if has_edl and not has_sec and edl_has_360:
            if not self._rerun_reframe_btn.winfo_manager():
                self._rerun_reframe_btn.pack(side=tk.LEFT)
            self._rerun_reframe_btn.set_enabled(not busy)
        elif self._rerun_reframe_btn.winfo_manager():
            self._rerun_reframe_btn.pack_forget()

        if has_sec and sel_is_360:
            if not self._rerun_reframe_selected_btn.winfo_manager():
                self._rerun_reframe_selected_btn.pack(side=tk.LEFT)
            self._rerun_reframe_selected_btn.set_enabled(not busy)
        elif self._rerun_reframe_selected_btn.winfo_manager():
            self._rerun_reframe_selected_btn.pack_forget()

        if hasattr(self, "_reframe_ctrl_frame"):
            show_reframe_bar = sel_is_360 if has_sec else (edl_has_360 if has_edl else False)
            if show_reframe_bar:
                if not self._reframe_ctrl_frame.winfo_manager():
                    if hasattr(self, "_playback_bar"):
                        self._reframe_ctrl_frame.pack(fill=tk.X, before=self._playback_bar)
                    else:
                        self._reframe_ctrl_frame.pack(fill=tk.X)
            elif self._reframe_ctrl_frame.winfo_manager():
                self._reframe_ctrl_frame.pack_forget()

        if hasattr(self, "_reframe_stab_cb") and self._reframe_stab_cb is not None:
            stab_enabled = (not busy) and (sel_is_360 if has_sec else edl_has_360)
            self._reframe_stab_cb.configure(state="readonly" if stab_enabled else "disabled")

        if hasattr(self, "preview_canvas") and not getattr(self, "_preview_dragging", False):
            self.preview_canvas.configure(cursor="crosshair" if sel_is_360 else "arrow")

    def _set_reframe_controls_busy(self, busy: bool) -> None:
        if hasattr(self, "_reframe_scales"):
            for sc in self._reframe_scales:
                sc.configure(state=tk.DISABLED if busy else tk.NORMAL)
        if hasattr(self, "_reframe_stab_cb") and self._reframe_stab_cb is not None:
            self._reframe_stab_cb.configure(state="disabled" if busy else "readonly")
        if hasattr(self, "_prev_reframe_btn"):
            self._prev_reframe_btn.set_enabled(not busy)
        if hasattr(self, "_next_reframe_btn"):
            self._next_reframe_btn.set_enabled(not busy)
        if hasattr(self, "_reframe_busy_overlay"):
            if busy:
                self._reframe_busy_overlay.place(relx=0.0, rely=0.0, relwidth=1.0, relheight=1.0)
                self._reframe_busy_overlay.lift()
            else:
                self._reframe_busy_overlay.place_forget()

    def _start_reframe_shimmer(self) -> None:
        self._stop_reframe_shimmer()
        self._reframe_shimmer_phase = 0.0
        self._tick_reframe_shimmer()

    def _tick_reframe_shimmer(self) -> None:
        if not (self._reframe_running or self._build_group_edls_running):
            self._reframe_shimmer_after_id = None
            return
        self._reframe_shimmer_phase = (self._reframe_shimmer_phase + 0.06) % 1.0
        if hasattr(self, "timeline_view"):
            self.timeline_view.set_shimmer_phase(self._reframe_shimmer_phase)
        self._reframe_shimmer_after_id = self.root.after(70, self._tick_reframe_shimmer)

    def _stop_reframe_shimmer(self) -> None:
        if self._reframe_shimmer_after_id is not None:
            try:
                self.root.after_cancel(self._reframe_shimmer_after_id)
            except Exception:
                pass
            self._reframe_shimmer_after_id = None

    def _set_storyline_progress(self, message: str, fraction: float | None = None, color: str | None = None) -> None:
        self._storyline_progress_var.set(message)
        if message:
            if not self._storyline_progress_label.winfo_manager():
                self._storyline_progress_label.pack(fill=tk.X, pady=(6, 0))
            if not self._storyline_progress_bar.winfo_manager():
                self._storyline_progress_bar.pack(fill=tk.X, pady=(3, 0))
            bar_color = color or (
                M3["success"] if "complete" in message.lower()
                else (M3["error"] if "failed" in message.lower() else M3["primary"])
            )
            self._storyline_progress_label.configure(fg=bar_color)
            if fraction is not None:
                self._storyline_progress_bar.set_progress(max(0.0, min(1.0, fraction)), bar_color)
        else:
            self._storyline_progress_label.pack_forget()
            self._storyline_progress_bar.pack_forget()
        self._global_status_var.set(message)

    def _queue_storyline_progress(self, message: str) -> None:
        if self._analysis_stop:
            return
        lower = message.lower()
        frac = 0.25 if "thumbnail" in lower else (0.65 if ("analyz" in lower or "triage" in lower or "assemble" in lower) else None)
        self.root.after(0, lambda msg=message, f=frac: self._set_storyline_progress(msg, fraction=f))

    def _show_storyline_groups_panel(self) -> None:
        self._active_storyboard_source_idx = None
        self._sb_content.pack_forget()
        self._sb_contact.pack_forget()
        self._sb_lock.pack_forget()
        self._storyline_groups_visible = True
        self._sb_title_var.set("STORYLINE")
        self._rm_edl_btn.pack_forget()
        self._sb_back_btn.pack_forget()
        self._build_groups_btn.pack_forget()
        self._group_stories_btn.pack_forget()
        groups = self._storyline_groups_data or self.project.storyline_plan.get("time_groups") or []
        self._storyline_groups_data = list(groups) if isinstance(groups, list) else []
        if not self._storyline_story_groups:
            saved_stories = (self.project.storyline_plan or {}).get("story_groups") or []
            self._storyline_story_groups = list(saved_stories) if isinstance(saved_stories, list) else []
        if not self._storyline_overall_narrative:
            self._storyline_overall_narrative = str((self.project.storyline_plan or {}).get("overall_narrative") or "")
        self._build_groups_btn.set_text("Regenerate" if groups else "Storyline")
        self._build_groups_btn.pack(side=tk.RIGHT, padx=(0, 4))
        if groups:
            self._group_stories_btn.set_text("Regroup Stories" if self._storyline_story_groups else "Group Stories")
            self._group_stories_btn.pack(side=tk.RIGHT, padx=(0, 2))
        self._sb_groups.pack(fill=tk.BOTH, expand=True)
        busy = (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._storyline_overall_running
            or self._build_group_edls_running
        )
        self._build_groups_btn.set_enabled(bool(self.project.sources) and not busy)
        self._group_stories_btn.set_enabled(bool(groups) and not busy)
        self._render_storyline_groups(groups)
        self._ensure_storyline_samples(groups)

    def _wrap_storyline_text(self, text: str, font: tkfont.Font, width: int, max_lines: int) -> list[str]:
        lines: list[str] = []
        current = ""
        for word in text.split():
            candidate = f"{current} {word}".strip()
            if current and font.measure(candidate) > width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        if not lines:
            return [""]
        if len(lines) > max_lines:
            lines = lines[:max_lines]
            last = lines[-1]
            while last and font.measure(f"{last}…") > width:
                last = last[:-1]
            lines[-1] = f"{last.rstrip()}…"
        return lines

    def _build_storyline_display_items(
        self,
        groups: list[dict[str, Any]],
        story_groups: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if not groups:
            return []
        if not story_groups:
            return [
                {"kind": "time_group", "group": grp, "story_id": "", "indented": False}
                for grp in groups
            ]
        group_by_id = {str(g.get("group_id") or ""): g for g in groups if str(g.get("group_id") or "")}
        items: list[dict[str, Any]] = []
        used_ids: set[str] = set()
        for sg in story_groups:
            if not isinstance(sg, dict):
                continue
            story_id = str(sg.get("story_id") or "").strip()
            member_ids = [str(gid).strip() for gid in (sg.get("group_ids") or []) if str(gid).strip() in group_by_id and str(gid).strip() not in used_ids]
            if not member_ids:
                continue
            used_ids.update(member_ids)
            members = [group_by_id[gid] for gid in member_ids]
            items.append({"kind": "story_header", "story": sg, "group_ids": member_ids, "members": members})
            if story_id not in self._collapsed_story_groups:
                for m_idx, grp in enumerate(members):
                    if m_idx > 0 and not sg.get("excluded"):
                        items.append(
                            {
                                "kind": "split_bar",
                                "story_id": story_id,
                                "before_group_id": str(grp.get("group_id") or ""),
                                "indented": True,
                            }
                        )
                    items.append({"kind": "time_group", "group": grp, "story_id": story_id, "indented": True})
        for grp in groups:
            gid = str(grp.get("group_id") or "")
            if gid not in used_ids:
                items.append({"kind": "time_group", "group": grp, "story_id": "", "indented": False})
        return items

    def _storyline_display_item_height_estimate(self, item: dict[str, Any], width: int) -> float:
        if item.get("kind") == "split_bar":
            return 24.0
        if item.get("kind") == "story_header":
            sg = item["story"]
            story_id = str(sg.get("story_id") or "")
            collapsed = story_id in self._collapsed_story_groups
            is_excluded = bool(sg.get("excluded"))
            height = 42
            text_width = max(120, width - 36)
            if is_excluded:
                exclude_reason = str(sg.get("exclude_reason") or "").strip()
                if exclude_reason:
                    reason_text = f"Removed: {exclude_reason}"
                    height += len(self._wrap_storyline_text(reason_text, self._storyline_body_font, text_width, 4)) * 14 + 8
            if not collapsed:
                narrative = str(sg.get("narrative") or "").strip()
                if narrative:
                    height += len(self._wrap_storyline_text(narrative, self._storyline_body_font, text_width, 6)) * 15 + 10
            return float(height)
        indented = bool(item.get("indented"))
        eff_width = max(240, width - (16 if indented else 0))
        return self._storyline_group_height_estimate(item["group"], eff_width)

    def _storyline_group_height_estimate(self, group: dict[str, Any], width: int) -> float:
        card_width = max(240, width - 20)
        text_width = max(120, card_width - 16)
        gid = str(group.get("group_id") or "")
        is_excluded = bool(group.get("excluded"))
        if gid in self._collapsed_clip_groups:
            h = 40.0
            if is_excluded and str(group.get("exclude_reason") or "").strip():
                reason_text = f"Removed: {str(group.get('exclude_reason')).strip()}"
                h += len(self._wrap_storyline_text(reason_text, self._storyline_body_font, text_width, 3)) * 14 + 6
            return h
        height = 12 + 32 + 22
        story = str(group.get("storyline") or "").strip()
        if story:
            height += len(self._wrap_storyline_text(story, self._storyline_body_font, card_width - 12, 3)) * 14 + 6
        for clip in group.get("clips") or []:
            height += 18
            if clip.get("is_360"):
                sample_width = max(52, min(240, (card_width - 72) // 4))
                sample_height = round(sample_width * 9 / 16)
                sample_strip_height = 4 * (sample_height + 4)
            else:
                sample_width = max(52, min(240, (card_width - 40) // 4))
                sample_strip_height = round(sample_width * 9 / 16) + 4
            height += 12 + sample_strip_height + 6
            event = str(clip.get("event") or "…").strip()
            height += len(self._wrap_storyline_text(event, self._storyline_body_font, text_width, 5)) * 14 + 4
            meta_parts = [str(x).strip() for x in (clip.get("landmarks") or []) if str(x).strip()]
            if str(clip.get("city_country") or "").strip():
                meta_parts.append(str(clip["city_country"]).strip())
            if meta_parts:
                height += len(self._wrap_storyline_text(" | ".join(meta_parts), self._storyline_body_font, text_width, 2)) * 13 + 4
            height += 8
        return height + 10

    def _rebuild_storyline_group_layout(self) -> None:
        y = 6.0
        self._storyline_group_layout.clear()
        for idx, height in enumerate(self._storyline_group_heights):
            self._storyline_group_layout.append((y, y + height))
            gap = 6.0
            if idx + 1 < len(self._storyline_display_items):
                next_item = self._storyline_display_items[idx + 1]
                cur_item = self._storyline_display_items[idx]
                if cur_item.get("kind") == "story_header" and next_item.get("indented"):
                    gap = 4.0
                elif next_item.get("kind") == "story_header":
                    gap = 12.0
            y += height + gap
        width = max(1, self._groups_canvas.winfo_width())
        self._groups_canvas.configure(scrollregion=(0, 0, width, max(y, self._groups_canvas.winfo_height())))

    def _destroy_storyline_group_widget(self, index: int) -> None:
        mounted = self._storyline_group_widgets.pop(index, None)
        if mounted is not None:
            frame, window_id = mounted
            self._groups_canvas.delete(window_id)
            frame.destroy()

    def _on_storyline_groups_scroll(self, first: str, last: str) -> None:
        self._groups_scrollbar.set(first, last)
        self._schedule_storyline_group_render()

    def _scroll_storyline_groups(self, *args: Any) -> None:
        self._groups_canvas.yview(*args)
        self._render_visible_storyline_groups()

    def _on_storyline_groups_mousewheel(self, event: tk.Event) -> str | None:
        x = self._groups_canvas.winfo_rootx()
        y = self._groups_canvas.winfo_rooty()
        if not (x <= event.x_root < x + self._groups_canvas.winfo_width() and y <= event.y_root < y + self._groups_canvas.winfo_height()):
            return None
        self._groups_canvas.yview_scroll(int(-event.delta / 120), "units")
        self._render_visible_storyline_groups()
        return "break"

    def _on_storyline_groups_canvas_configure(self, event: tk.Event) -> None:
        if getattr(self, "_storyline_group_rendering", False):
            self._schedule_storyline_group_render()
            return
        if abs(event.width - self._storyline_group_canvas_width) < 8:
            self._render_visible_storyline_groups()
            return
        top = self._groups_canvas.canvasy(0)
        self._storyline_group_canvas_width = event.width
        self._storyline_group_heights = [
            self._storyline_display_item_height_estimate(item, max(280, event.width - 16))
            for item in self._storyline_display_items
        ]
        for index in list(self._storyline_group_widgets):
            self._destroy_storyline_group_widget(index)
        self._rebuild_storyline_group_layout()
        total = max(1.0, self._storyline_group_layout[-1][1] if self._storyline_group_layout else 1.0)
        self._groups_canvas.yview_moveto(min(1.0, top / total))
        self._render_visible_storyline_groups()

    def _schedule_storyline_group_render(self) -> None:
        if self._storyline_group_render_pending:
            return
        self._storyline_group_render_pending = True
        self.root.after_idle(self._render_visible_storyline_groups)

    def _render_visible_storyline_groups(self) -> None:
        self._storyline_group_render_pending = False
        if not self._storyline_groups_visible or not self._groups_canvas.winfo_exists():
            return
        if not self._storyline_display_items:
            return

        view_top = self._groups_canvas.canvasy(0)
        view_bottom = view_top + max(1, self._groups_canvas.winfo_height())
        first_visible = next(
            (index for index, (_top, bottom) in enumerate(self._storyline_group_layout) if bottom >= view_top),
            len(self._storyline_group_layout),
        )
        last_visible = next(
            (index for index, (top, _bottom) in enumerate(self._storyline_group_layout[first_visible:], start=first_visible) if top > view_bottom),
            len(self._storyline_group_layout),
        )
        start = max(0, first_visible - 1)
        end = min(len(self._storyline_display_items), last_visible + 1)
        wanted = set(range(start, end))
        for index in list(self._storyline_group_widgets):
            if index not in wanted:
                self._destroy_storyline_group_widget(index)

        width = max(280, self._groups_canvas.winfo_width() - 16)
        height_changed = False
        if getattr(self, "_storyline_group_rendering", False):
            return
        self._storyline_group_rendering = True
        try:
            for index in range(start, end):
                if index not in self._storyline_group_widgets:
                    item = self._storyline_display_items[index]
                    if item.get("kind") == "story_header":
                        frame = self._build_story_group_header_card(item, width)
                    elif item.get("kind") == "split_bar":
                        frame = self._build_story_split_bar(item, width)
                    else:
                        frame = self._build_storyline_group_card(
                            item["group"],
                            width,
                            indented=bool(item.get("indented")),
                        )
                    window_id = self._groups_canvas.create_window(
                        8,
                        self._storyline_group_layout[index][0],
                        window=frame,
                        anchor=tk.NW,
                        width=width,
                    )
                    self._storyline_group_widgets[index] = (frame, window_id)
                    frame.update_idletasks()
                    if not frame.winfo_exists() or index not in self._storyline_group_widgets:
                        self._schedule_storyline_group_render()
                        break
                    actual_height = float(frame.winfo_reqheight())
                    if index < len(self._storyline_group_heights) and abs(actual_height - self._storyline_group_heights[index]) > 2:
                        self._storyline_group_heights[index] = actual_height
                        height_changed = True
        finally:
            self._storyline_group_rendering = False

        if not self._groups_canvas.winfo_exists():
            return
        if height_changed:
            self._rebuild_storyline_group_layout()
        for index, (_frame, window_id) in list(self._storyline_group_widgets.items()):
            if index < len(self._storyline_group_layout):
                self._groups_canvas.coords(window_id, 8, self._storyline_group_layout[index][0])
                self._groups_canvas.itemconfigure(window_id, width=width)
        if height_changed:
            self._schedule_storyline_group_render()

    def _toggle_story_group(self, story_id: str) -> None:
        if not story_id:
            return
        if story_id in self._collapsed_story_groups:
            self._collapsed_story_groups.remove(story_id)
        else:
            self._collapsed_story_groups.add(story_id)
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _toggle_clip_group(self, group_id: str) -> None:
        if not group_id:
            return
        if group_id in self._collapsed_clip_groups:
            self._collapsed_clip_groups.remove(group_id)
        else:
            self._collapsed_clip_groups.add(group_id)
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _build_story_split_bar(self, item: dict[str, Any], width: int) -> tk.Frame:
        story_id = str(item.get("story_id") or "")
        before_gid = str(item.get("before_group_id") or "")
        outer = tk.Frame(self._groups_canvas, bg=M3["surface"])
        gutter = tk.Frame(outer, bg=M3["primary"], width=2)
        gutter.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 6))
        bar = tk.Frame(outer, bg=M3["surface"], cursor="hand2", height=22)
        bar.pack(side=tk.LEFT, fill=tk.X, expand=True, pady=1)
        bar.pack_propagate(False)

        left_line = tk.Frame(bar, bg=M3["outline_variant"], height=1)
        left_line.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(2, 6))
        btn_lbl = tk.Label(
            bar,
            text="\u2702 Split chapter",
            bg=M3["surface"],
            fg=M3["on_surface_muted"],
            font=("Segoe UI", 8),
            cursor="hand2",
            padx=6,
        )
        btn_lbl.pack(side=tk.LEFT)
        right_line = tk.Frame(bar, bg=M3["outline_variant"], height=1)
        right_line.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(6, 2))

        def _on_enter(_e: Any) -> None:
            btn_lbl.configure(fg=M3["primary"], bg=M3["surface_container"])
            bar.configure(bg=M3["surface_container"])
            left_line.configure(bg=M3["primary"])
            right_line.configure(bg=M3["primary"])

        def _on_leave(_e: Any) -> None:
            btn_lbl.configure(fg=M3["on_surface_muted"], bg=M3["surface"])
            bar.configure(bg=M3["surface"])
            left_line.configure(bg=M3["outline_variant"])
            right_line.configure(bg=M3["outline_variant"])

        def _on_click(_e: Any) -> None:
            self._split_story_group_before(story_id, before_gid)

        for widget in (bar, btn_lbl, left_line, right_line):
            widget.bind("<Enter>", _on_enter)
            widget.bind("<Leave>", _on_leave)
            widget.bind("<Button-1>", _on_click)
        return outer

    def _split_story_group_before(self, story_id: str, before_group_id: str) -> None:
        idx = next(
            (i for i, s in enumerate(self._storyline_story_groups) if str(s.get("story_id") or "") == story_id),
            None,
        )
        if idx is None:
            return
        sg = self._storyline_story_groups[idx]
        group_ids = [str(g).strip() for g in (sg.get("group_ids") or []) if str(g).strip()]
        if before_group_id not in group_ids:
            return
        split_at = group_ids.index(before_group_id)
        if split_at <= 0 or split_at >= len(group_ids):
            return
        first_ids = group_ids[:split_at]
        second_ids = group_ids[split_at:]
        group_by_id = {str(g.get("group_id") or ""): g for g in self._storyline_groups_data}

        def _range_for(gids: list[str]) -> str:
            times = [str((group_by_id.get(gid) or {}).get("header_time") or "").strip() for gid in gids]
            dates = [t.split(",", 1)[0].strip() for t in times if t]
            if not dates:
                return ""
            return dates[0] if dates[0] == dates[-1] else f"{dates[0]} - {dates[-1]}"

        sg["group_ids"] = first_ids
        first_range = _range_for(first_ids)
        if first_range:
            sg["date_range"] = first_range

        base_title = str(sg.get("title") or "Story Chapter").strip()
        first_second = group_by_id.get(second_ids[0]) or {}
        second_loc = str(first_second.get("user_location") or first_second.get("location") or "").strip()
        new_title = second_loc if (second_loc and second_loc != base_title) else f"{base_title} (Part 2)"
        existing_ids = {str(s.get("story_id") or "") for s in self._storyline_story_groups}
        new_story_id = f"{story_id}_b"
        suffix = 2
        while new_story_id in existing_ids:
            new_story_id = f"{story_id}_{suffix}"
            suffix += 1
        new_sg = {
            "story_id": new_story_id,
            "date_range": _range_for(second_ids),
            "title": new_title,
            "narrative": "",
            "group_ids": second_ids,
        }
        self._storyline_story_groups.insert(idx + 1, new_sg)
        plan = dict(self.project.storyline_plan or {})
        plan["story_groups"] = self._storyline_story_groups
        self.project.storyline_plan = plan
        self._save_project_quietly()
        _debug_log(
            f"[StoryGroupSplit] story_id={story_id!r} before={before_group_id!r} "
            f"new_story_id={new_story_id!r} first={first_ids} second={second_ids}"
        )
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _add_story_group_to_timeline(self, story_id: str) -> None:
        if (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._storyline_overall_running
            or self._build_group_edls_running
        ):
            return
        sg = next((s for s in self._storyline_story_groups if str(s.get("story_id") or "") == story_id), None)
        if sg is None:
            return
        existing_gids = {
            str(doc.raw.get("group_id") or "")
            for doc in self.project.edls
            if doc.schema_kind == "storyline_group_edl" and isinstance(doc.raw, dict)
        }
        excluded_gids = {
            str(g.get("group_id") or "")
            for g in self._storyline_groups_data
            if isinstance(g, dict) and g.get("excluded")
        }
        unadded = [
            str(gid).strip()
            for gid in (sg.get("group_ids") or [])
            if str(gid).strip() and str(gid).strip() not in existing_gids and str(gid).strip() not in excluded_gids
        ]
        if not unadded:
            return
        self._pending_group_edl_queue = unadded[1:]
        _debug_log(f"[AddStoryGroup] story_id={story_id!r} first={unadded[0]!r} queued={self._pending_group_edl_queue}")
        self._add_storyline_group_to_timeline(unadded[0])

    def _build_story_group_header_card(self, item: dict[str, Any], width: int) -> tk.Frame:
        sg = item["story"]
        story_id = str(sg.get("story_id") or "")
        member_ids: list[str] = list(item.get("group_ids") or [])
        collapsed = story_id in self._collapsed_story_groups
        is_excluded = bool(sg.get("excluded"))
        exclude_reason = str(sg.get("exclude_reason") or "").strip()

        card_bg = M3["surface_container"] if is_excluded else M3["surface_high"]
        accent_color = M3["error"] if is_excluded else M3["primary"]
        border_color = M3["outline_variant"] if (collapsed or is_excluded) else M3["primary"]

        outer = tk.Frame(
            self._groups_canvas,
            bg=card_bg,
            highlightthickness=1,
            highlightbackground=border_color,
        )
        accent = tk.Frame(outer, bg=accent_color, width=4)
        accent.pack(side=tk.LEFT, fill=tk.Y)

        body = tk.Frame(outer, bg=card_bg, padx=8, pady=6)
        body.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        header_row = tk.Frame(body, bg=card_bg)
        header_row.pack(fill=tk.X)

        chevron = "▶" if collapsed else "▼"
        date_range = str(sg.get("date_range") or "").strip()
        title = str(sg.get("title") or ("Excluded Group" if is_excluded else "Story Chapter")).strip()
        label_core = f"{date_range} : {title}" if date_range else title
        if is_excluded:
            full_title = f"{chevron}  Excluded · {label_core}"
            title_fg = M3["error"]
        else:
            count_suffix = f"  ({len(member_ids)})" if member_ids else ""
            full_title = f"{chevron}  {label_core}{count_suffix}"
            title_fg = M3["primary"]

        title_lbl = tk.Label(
            header_row,
            text=full_title,
            bg=card_bg,
            fg=title_fg,
            font=FONTS["body_bold"],
            anchor=tk.W,
            cursor="hand2",
        )
        title_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
        title_lbl.bind("<Button-1>", lambda _e, sid=story_id: self._toggle_story_group(sid))

        if not is_excluded:
            existing_gids = {
                str(doc.raw.get("group_id") or "")
                for doc in self.project.edls
                if doc.schema_kind == "storyline_group_edl" and isinstance(doc.raw, dict)
            }
            all_added = bool(member_ids) and all(gid in existing_gids for gid in member_ids)
            adding = bool(
                self._active_group_edl_id in member_ids
                or any(gid in member_ids for gid in self._pending_group_edl_queue)
            )
            add_btn = MaterialButton(
                header_row,
                text="Adding…" if adding else ("Added" if all_added else "Add Chapter"),
                variant="tonal" if (all_added and not adding) else "filled",
                height=24,
                padx=8,
                bg=card_bg,
                command=lambda sid=story_id: self._add_story_group_to_timeline(sid),
            )
            add_btn.pack(side=tk.RIGHT, padx=(6, 0))
            busy = (
                self._analyzing_sources
                or self._llm_edl_running
                or self._storyline_running
                or self._storyline_groups_running
                or self._storyline_overall_running
                or self._build_group_edls_running
            )
            add_btn.set_enabled(bool(member_ids) and not all_added and not busy)

        text_width = max(120, width - 36)
        if is_excluded and exclude_reason:
            reason_text = f"Removed: {exclude_reason}"
            reason_lines = self._wrap_storyline_text(reason_text, self._storyline_body_font, text_width, 4)
            reason_lbl = tk.Label(
                body,
                text="\n".join(reason_lines),
                bg=card_bg,
                fg=M3["on_surface_muted"],
                font=("Segoe UI", 8, "italic"),
                anchor=tk.W,
                justify=tk.LEFT,
                height=len(reason_lines),
                wraplength=text_width,
                cursor="hand2",
            )
            reason_lbl.pack(fill=tk.X, pady=(4, 0))
            reason_lbl.bind("<Button-1>", lambda _e, sid=story_id: self._toggle_story_group(sid))

        narrative = str(sg.get("narrative") or "").strip()
        if not collapsed and narrative:
            narr_lines = self._wrap_storyline_text(narrative, self._storyline_body_font, text_width, 6)
            tk.Label(
                body,
                text="\n".join(narr_lines),
                bg=card_bg,
                fg=M3["on_surface"],
                font=FONTS["caption"],
                anchor=tk.W,
                justify=tk.LEFT,
                height=len(narr_lines),
                wraplength=text_width,
            ).pack(fill=tk.X, pady=(6, 0))
        return outer

    def _set_group_user_location(self, group_id: str, location: str) -> None:
        cleaned = str(location or "").strip()
        target = next((g for g in self._storyline_groups_data if str(g.get("group_id") or "") == group_id), None)
        if target is None:
            return
        if cleaned:
            target["user_location"] = cleaned
        else:
            target.pop("user_location", None)
        plan = dict(self.project.storyline_plan or {})
        plan["time_groups"] = self._storyline_groups_data
        self.project.storyline_plan = plan
        self._save_project_quietly()
        _debug_log(f"[GroupLocation] group_id={group_id!r} user_location={cleaned!r}")
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _open_specify_location_dialog(self, group_id: str) -> None:
        group = next((g for g in self._storyline_groups_data if str(g.get("group_id") or "") == group_id), None)
        if group is None:
            return
        model_loc = str(group.get("location") or "").strip()
        current_val = str(group.get("user_location") or "").strip() or model_loc

        dlg = tk.Toplevel(self.root)
        dlg.title(f"Specify Location — {group_id}")
        dlg.configure(bg=M3["surface_container"])
        dlg.resizable(False, False)
        dlg.transient(self.root)
        dlg.grab_set()

        body = tk.Frame(dlg, bg=M3["surface_container"], padx=16, pady=14)
        body.pack(fill=tk.BOTH, expand=True)

        tk.Label(
            body,
            text="Location (landmark, city, country)",
            bg=M3["surface_container"],
            fg=M3["on_surface"],
            font=FONTS["body_bold"],
            anchor=tk.W,
        ).pack(fill=tk.X, pady=(0, 4))

        header_time = str(group.get("header_time") or "Unknown Time")
        hint = f"{header_time}  ·  Model detected: {model_loc or 'Unknown'}"
        tk.Label(
            body,
            text=hint,
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
            anchor=tk.W,
            wraplength=360,
            justify=tk.LEFT,
        ).pack(fill=tk.X, pady=(0, 8))

        loc_var = tk.StringVar(value=current_val)
        entry = tk.Entry(
            body,
            textvariable=loc_var,
            width=48,
            bg=M3["surface_low"],
            fg=M3["on_surface"],
            insertbackground=M3["on_surface"],
            relief=tk.FLAT,
            highlightthickness=1,
            highlightbackground=M3["outline"],
            highlightcolor=M3["primary"],
            font=FONTS["body"],
        )
        entry.pack(fill=tk.X, ipady=5, pady=(0, 12))

        def _save(_event: Any = None) -> None:
            self._set_group_user_location(group_id, loc_var.get())
            dlg.destroy()

        def _reset() -> None:
            self._set_group_user_location(group_id, "")
            dlg.destroy()

        btn_row = tk.Frame(body, bg=M3["surface_container"])
        btn_row.pack(fill=tk.X)
        MaterialButton(
            btn_row,
            text="Save",
            variant="filled",
            height=28,
            padx=14,
            bg=M3["surface_container"],
            command=_save,
        ).pack(side=tk.RIGHT, padx=(6, 0))
        MaterialButton(
            btn_row,
            text="Cancel",
            variant="text",
            height=28,
            padx=10,
            bg=M3["surface_container"],
            command=dlg.destroy,
        ).pack(side=tk.RIGHT)
        if group.get("user_location"):
            MaterialButton(
                btn_row,
                text="Reset to model",
                variant="tonal",
                height=28,
                padx=10,
                bg=M3["surface_container"],
                command=_reset,
            ).pack(side=tk.LEFT)

        entry.bind("<Return>", _save)
        dlg.bind("<Escape>", lambda _e: dlg.destroy())
        dlg.update_idletasks()
        rx = self.root.winfo_rootx()
        ry = self.root.winfo_rooty()
        rw = self.root.winfo_width()
        rh = self.root.winfo_height()
        dw = dlg.winfo_reqwidth()
        dh = dlg.winfo_reqheight()
        dlg.geometry(f"+{max(0, rx + (rw - dw) // 2)}+{max(0, ry + (rh - dh) // 2)}")
        entry.focus_set()
        entry.select_range(0, tk.END)

    def _set_clip_group_excluded(self, group_id: str, excluded: bool) -> None:
        gid = str(group_id or "").strip()
        if not gid:
            return
        grp = next((g for g in self._storyline_groups_data if str(g.get("group_id") or "") == gid), None)
        if grp is None:
            return
        existing_excluded_sg = next(
            (
                sg
                for sg in self._storyline_story_groups
                if bool(sg.get("excluded")) and gid in [str(x).strip() for x in (sg.get("group_ids") or [])]
            ),
            None,
        )
        existing_reason = (
            str(grp.get("exclude_reason") or "").strip()
            or str((existing_excluded_sg or {}).get("exclude_reason") or "").strip()
        )
        if excluded:
            reason = existing_reason or "User Removed"
            grp["excluded"] = True
            grp["exclude_reason"] = reason
            self._collapsed_clip_groups.add(gid)
            _debug_log(f"[ClipGroupExclude] group_id={gid!r} excluded=True reason={reason!r} collapsed=True")
        else:
            grp["excluded"] = False
            grp.pop("exclude_reason", None)
            if existing_excluded_sg is not None:
                existing_excluded_sg["excluded"] = False
                existing_excluded_sg.pop("exclude_reason", None)
            self._collapsed_clip_groups.discard(gid)
            _debug_log(f"[ClipGroupExclude] group_id={gid!r} excluded=False")
        plan = dict(self.project.storyline_plan or {})
        plan["time_groups"] = self._storyline_groups_data
        plan["story_groups"] = self._storyline_story_groups
        self.project.storyline_plan = plan
        self._save_project_quietly()
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _build_storyline_group_card(self, group: dict[str, Any], width: int, *, indented: bool = False) -> tk.Frame:
        group_id = str(group.get("group_id") or "")
        collapsed = group_id in self._collapsed_clip_groups
        is_excluded_group = bool(group.get("excluded")) or any(
            bool(sg.get("excluded")) and group_id in [str(x).strip() for x in (sg.get("group_ids") or [])]
            for sg in self._storyline_story_groups
        )
        exclude_reason = str(group.get("exclude_reason") or "").strip()
        accent_color = M3["error"] if is_excluded_group else M3["primary"]

        if indented:
            outer = tk.Frame(self._groups_canvas, bg=M3["surface"])
            gutter = tk.Frame(outer, bg=accent_color, width=2)
            gutter.pack(side=tk.LEFT, fill=tk.Y, padx=(8, 6))
            frame = tk.Frame(
                outer,
                bg=M3["surface_container"],
                highlightthickness=1,
                highlightbackground=M3["outline_variant"],
                padx=8,
                pady=6,
            )
            frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
            card_width = max(224, width - 36)
        else:
            outer = None
            frame = tk.Frame(
                self._groups_canvas,
                bg=M3["surface_container"],
                highlightthickness=1,
                highlightbackground=M3["outline_variant"],
                padx=8,
                pady=6,
            )
            card_width = max(240, width - 20)
        header_row = tk.Frame(frame, bg=M3["surface_container"])
        header_row.pack(fill=tk.X, pady=(0, 0 if collapsed and not (is_excluded_group and exclude_reason) else 4))

        chevron = "▶" if collapsed else "▼"
        model_location = str(group.get("location") or "").strip()
        user_location = str(group.get("user_location") or "").strip()
        display_location = user_location or model_location or "…"
        base_heading = f"{group.get('header_time') or 'Unknown Time'}  ·  {display_location}"
        if is_excluded_group:
            heading = f"{chevron}  Excluded · {base_heading}"
            heading_fg = M3["error"]
        else:
            heading = f"{chevron}  {base_heading}"
            heading_fg = M3["primary"]
        heading_pad = 135 if is_excluded_group else 195
        heading_lines = self._wrap_storyline_text(heading, self._storyline_header_font, max(90, card_width - heading_pad), 1)
        heading_lbl = tk.Label(
            header_row,
            text=heading_lines[0],
            bg=M3["surface_container"],
            fg=heading_fg,
            font=FONTS["body_bold"],
            anchor=tk.W,
            height=1,
            cursor="hand2",
        )
        heading_lbl.pack(side=tk.LEFT, fill=tk.X, expand=True)
        heading_lbl.bind("<Button-1>", lambda _e, gid=group_id: self._toggle_clip_group(gid))

        already_added = any(
            doc.schema_kind == "storyline_group_edl"
            and isinstance(doc.raw, dict)
            and str(doc.raw.get("group_id") or "") == group_id
            for doc in self.project.edls
        )
        adding = self._active_group_edl_id == group_id
        busy = (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._storyline_overall_running
            or self._build_group_edls_running
        )
        if is_excluded_group:
            include_button = MaterialButton(
                header_row,
                text="Include",
                variant="tonal",
                height=26,
                padx=8,
                bg=M3["surface_container"],
                command=lambda gid=group_id: self._set_clip_group_excluded(gid, False),
            )
            include_button.pack(side=tk.RIGHT, padx=(6, 0))
            btn_enabled = bool(group_id) and not busy
            include_button.set_enabled(btn_enabled)
        else:
            add_button = MaterialButton(
                header_row,
                text="Adding…" if adding else ("Added" if already_added else "Add to Timeline"),
                variant="tonal" if (already_added and not adding) else "filled",
                height=26,
                padx=8,
                bg=M3["surface_container"],
                command=lambda gid=group_id: self._add_storyline_group_to_timeline(gid),
            )
            add_button.pack(side=tk.RIGHT, padx=(6, 0))
            btn_enabled = bool(group_id) and not already_added and not busy
            add_button.set_enabled(btn_enabled)
            exclude_button = MaterialButton(
                header_row,
                text="Exclude",
                variant="outlined",
                height=26,
                padx=8,
                bg=M3["surface_container"],
                command=lambda gid=group_id: self._set_clip_group_excluded(gid, True),
            )
            exclude_button.pack(side=tk.RIGHT, padx=(6, 0))
            exclude_button.set_enabled(bool(group_id) and not busy)
        _debug_log(
            f"[GroupCard] group_id={group_id!r} already_added={already_added} adding={adding} "
            f"busy={busy} collapsed={collapsed} excluded={is_excluded_group} enabled={btn_enabled}"
        )

        if is_excluded_group and exclude_reason:
            reason_text = f"Removed: {exclude_reason}"
            reason_lines = self._wrap_storyline_text(reason_text, self._storyline_body_font, max(120, card_width - 16), 3)
            reason_lbl = tk.Label(
                frame,
                text="\n".join(reason_lines),
                bg=M3["surface_container"],
                fg=M3["on_surface_muted"],
                font=("Segoe UI", 8, "italic"),
                anchor=tk.W,
                justify=tk.LEFT,
                height=len(reason_lines),
                wraplength=max(120, card_width - 16),
                cursor="hand2",
            )
            reason_lbl.pack(fill=tk.X, pady=(2, 0 if collapsed else 4))
            reason_lbl.bind("<Button-1>", lambda _e, gid=group_id: self._toggle_clip_group(gid))

        if collapsed:
            return outer if outer is not None else frame

        loc_row = tk.Frame(frame, bg=M3["surface_container"])
        loc_row.pack(fill=tk.X, pady=(0, 4))
        if user_location:
            loc_text = f"Location: {user_location} (user)"
            loc_fg = M3["success"]
        else:
            loc_text = f"Location: {model_location or 'Unknown'}"
            loc_fg = M3["on_surface_dim"]
        loc_lines = self._wrap_storyline_text(loc_text, self._storyline_body_font, max(80, card_width - 110), 1)
        tk.Label(
            loc_row,
            text=loc_lines[0],
            bg=M3["surface_container"],
            fg=loc_fg,
            font=("Segoe UI", 8),
            anchor=tk.W,
            height=1,
        ).pack(side=tk.LEFT, fill=tk.X, expand=True)
        loc_link = tk.Label(
            loc_row,
            text="Edit location" if user_location else "Specify location",
            bg=M3["surface_container"],
            fg=M3["primary"],
            font=("Segoe UI", 8, "underline"),
            cursor="hand2",
        )
        loc_link.pack(side=tk.RIGHT, padx=(6, 0))
        if group_id and not busy:
            loc_link.bind("<Button-1>", lambda _e, gid=group_id: self._open_specify_location_dialog(gid))
        else:
            loc_link.configure(fg=M3["on_surface_dim"], cursor="arrow")

        storyline = str(group.get("storyline") or "").strip()
        if storyline:
            storyline_lines = self._wrap_storyline_text(storyline, self._storyline_body_font, card_width - 12, 3)
            tk.Label(
                frame,
                text="\n".join(storyline_lines),
                bg=M3["surface_container"],
                fg=M3["on_surface_muted"],
                font=("Segoe UI", 8, "italic"),
                anchor=tk.W,
                justify=tk.LEFT,
                height=len(storyline_lines),
                wraplength=card_width - 12,
            ).pack(fill=tk.X, pady=(0, 6))

        for clip in group.get("clips") or []:
            clip_card = tk.Frame(
                frame,
                bg=M3["surface_low"],
                highlightthickness=1,
                highlightbackground=M3["outline_variant"],
                padx=6,
                pady=6,
            )
            clip_card.pack(fill=tk.X, pady=(0, 6))
            clip_heading = str(clip.get("clip_id") or clip.get("filename") or "Clip").strip()
            if clip.get("duration_sec") is not None:
                clip_heading = f"{clip_heading}  ·  {float(clip['duration_sec']):.1f}s"
            tk.Label(
                clip_card,
                text=clip_heading,
                bg=M3["surface_low"],
                fg=M3["on_surface_dim"],
                font=FONTS["label"],
                anchor=tk.W,
            ).pack(fill=tk.X, pady=(0, 4))

            raw_sample_paths = clip.get("sample_thumb_paths")
            sample_paths = list(raw_sample_paths) if isinstance(raw_sample_paths, (list, tuple)) else []
            sample_paths = (sample_paths + [""] * 4)[:4]
            fallback_path = str(clip.get("thumb_path") or "")
            source_path = str(clip.get("file_path") or "").lower()
            is_360 = bool(clip.get("is_360"))
            if is_360:
                sample_width = max(52, min(240, (card_width - 72) // 4))
                for sample_index, fraction in enumerate((0, 30, 60, 90)):
                    sample_row = tk.Frame(clip_card, bg=M3["surface_low"])
                    sample_row.pack(fill=tk.X, pady=(0, 2))
                    tk.Label(
                        sample_row,
                        text=f"{fraction}%",
                        bg=M3["surface_low"],
                        fg=M3["on_surface_muted"],
                        font=FONTS["mono_sm"],
                        width=5,
                        anchor=tk.W,
                    ).pack(side=tk.LEFT, padx=(0, 4))
                    yaw_paths = sample_paths[sample_index]
                    if isinstance(yaw_paths, str):
                        yaw_paths = [yaw_paths] * 4
                    elif not isinstance(yaw_paths, (list, tuple)):
                        yaw_paths = []
                    yaw_paths = (list(yaw_paths) + [fallback_path] * 4)[:4]
                    for yaw_path in yaw_paths:
                        photo = self._load_storyline_group_thumb(
                            str(yaw_path or ""),
                            fallback_path,
                            source_path,
                            (sample_width, round(sample_width * 9 / 16)),
                        )
                        image_label = tk.Label(sample_row, image=photo, bg=M3["scrim"], bd=0)
                        image_label.image = photo
                        image_label.pack(side=tk.LEFT, padx=(0, 4))
            else:
                sample_strip = tk.Frame(clip_card, bg=M3["surface_low"])
                sample_strip.pack(fill=tk.X, pady=(0, 4))
                sample_width = max(52, min(240, (card_width - 40) // 4))
                for sample_index, fraction in enumerate((0, 30, 60, 90)):
                    sample_path = sample_paths[sample_index]
                    if isinstance(sample_path, (list, tuple)):
                        sample_path = sample_path[0] if sample_path else ""
                    photo = self._load_storyline_group_thumb(
                        str(sample_path or ""), fallback_path, source_path, (sample_width, round(sample_width * 9 / 16))
                    )
                    image_label = tk.Label(sample_strip, image=photo, bg=M3["scrim"], bd=0)
                    image_label.image = photo
                    image_label.pack(side=tk.LEFT, padx=(0, 4), anchor=tk.W)
            event_text = str(clip.get("event") or "…").strip()
            event_lines = self._wrap_storyline_text(event_text, self._storyline_body_font, card_width - 16, 5)
            tk.Label(
                clip_card,
                text="\n".join(event_lines),
                bg=M3["surface_low"],
                fg=M3["on_surface"],
                font=FONTS["caption"],
                anchor=tk.W,
                justify=tk.LEFT,
                height=len(event_lines),
                wraplength=card_width - 16,
            ).pack(fill=tk.X, pady=(2, 0))

            meta_parts = [str(item).strip() for item in (clip.get("landmarks") or []) if str(item).strip()]
            city_country = str(clip.get("city_country") or "").strip()
            if city_country:
                meta_parts.append(city_country)
            if meta_parts:
                meta_text = " | ".join(meta_parts)
                meta_lines = self._wrap_storyline_text(meta_text, self._storyline_body_font, card_width - 16, 2)
                tk.Label(
                    clip_card,
                    text="\n".join(meta_lines),
                    bg=M3["surface_low"],
                    fg=M3["on_surface_muted"],
                    font=("Segoe UI", 8),
                    anchor=tk.W,
                    justify=tk.LEFT,
                    height=len(meta_lines),
                    wraplength=card_width - 16,
                ).pack(fill=tk.X, pady=(3, 0))
        return outer if indented else frame

    def _load_storyline_group_thumb(
        self,
        sample_path: str,
        fallback_path: str,
        source_path: str,
        size: tuple[int, int],
    ) -> ImageTk.PhotoImage:
        image: Image.Image | None = None
        for candidate in (sample_path, fallback_path):
            if candidate and Path(candidate).is_file():
                try:
                    with Image.open(candidate) as im:
                        image = im.convert("RGB")
                    break
                except OSError:
                    continue
        if image is None and source_path in self._thumb_images:
            image = self._thumb_images[source_path]
        if image is None:
            image = make_placeholder_thumb(*size, "360" if source_path.endswith(".osv") else "VID")
        return ImageTk.PhotoImage(image.resize(size, Image.Resampling.BILINEAR), master=self._groups_canvas)

    def _render_storyline_groups(self, groups: list[dict[str, Any]]) -> None:
        old_top = self._groups_canvas.canvasy(0) if self._groups_canvas.winfo_exists() else 0.0
        self._storyline_groups_data = groups
        self._storyline_display_items = self._build_storyline_display_items(groups, self._storyline_story_groups)
        for index in list(self._storyline_group_widgets):
            self._destroy_storyline_group_widget(index)
        self._groups_canvas.delete("all")

        width = max(280, self._groups_canvas.winfo_width() - 16)
        self._storyline_group_canvas_width = self._groups_canvas.winfo_width()
        self._storyline_group_heights = [
            self._storyline_display_item_height_estimate(item, width)
            for item in self._storyline_display_items
        ]
        self._rebuild_storyline_group_layout()
        if not self._storyline_display_items:
            self._groups_canvas.create_text(
                12,
                14,
                text="No storyline groups yet.",
                fill=M3["on_surface_muted"],
                font=FONTS["caption"],
                anchor=tk.NW,
            )
            return

        total = max(1.0, self._storyline_group_layout[-1][1])
        self._groups_canvas.yview_moveto(min(1.0, old_top / total))
        self._render_visible_storyline_groups()

    def _ensure_storyline_samples(self, groups: list[dict[str, Any]]) -> None:
        if self._storyline_samples_running or self._storyline_groups_running or not groups:
            return
        expected_version = 1
        expected_root = (
            self.project.path.parent / ".storyline_thumbs" / "samples"
            if self.project.path is not None
            else THUMB_CACHE_DIR / "storyline" / "samples"
        ).resolve()

        def sample_file_is_current(path: Any) -> bool:
            if not path:
                return False
            sample_path = Path(str(path))
            if not sample_path.is_file():
                return False
            try:
                sample_path.resolve().relative_to(expected_root)
            except ValueError:
                return False
            return True

        missing: list[tuple[str, SourceMediaItem]] = []
        seen_uids: set[str] = set()
        for group in groups:
            for clip in group.get("clips") or []:
                uid = str(clip.get("source_uid") or "")
                if not uid or uid in seen_uids:
                    continue
                paths = clip.get("sample_thumb_paths") or []
                expected_count = 4
                if clip.get("is_360"):
                    complete = (
                        isinstance(paths, (list, tuple))
                        and len(paths) == expected_count
                        and all(
                            isinstance(row, (list, tuple))
                            and len(row) == 4
                            and all(sample_file_is_current(path) for path in row)
                            for row in paths
                        )
                    )
                else:
                    complete = (
                        isinstance(paths, (list, tuple))
                        and len(paths) == expected_count
                        and all(sample_file_is_current(path) for path in paths)
                    )
                if clip.get("sample_thumb_version") == expected_version and complete:
                    continue
                source = next((item for item in self.project.sources if item.source_uid == uid), None)
                if source is not None:
                    missing.append((uid, source))
                    seen_uids.add(uid)
        if not missing:
            return

        project = self.project
        self._storyline_samples_running = True
        self._groups_progress_var.set(f"Refreshing timeline thumbnails for {len(missing)} clip(s)…")
        threading.Thread(
            target=self._run_storyline_samples_worker,
            args=(project, missing),
            daemon=True,
        ).start()

    def _run_storyline_samples_worker(
        self,
        project: ProjectDocument,
        sources: list[tuple[str, SourceMediaItem]],
    ) -> None:
        updates: dict[str, list[str] | list[list[str]]] = {}
        errors: list[str] = []
        try:
            from storyline_builder import build_clip_sample_thumbnails

            thumb_root = (
                project.path.parent / ".storyline_thumbs" / "samples"
                if project.path is not None
                else THUMB_CACHE_DIR / "storyline" / "samples"
            )
            for uid, source in sources:
                safe_uid = "".join(char if char.isalnum() or char in "-_" else "_" for char in uid)
                try:
                    updates[uid] = build_clip_sample_thumbnails(source, thumb_root / safe_uid)
                except Exception as exc:
                    errors.append(f"{source.filename}: {exc}")
        except Exception as exc:
            errors.append(str(exc))

        if not self._analysis_stop:
            self.root.after(
                0,
                lambda p=project, u=updates, e=errors: self._finish_storyline_samples_worker(p, u, e),
            )

    def _finish_storyline_samples_worker(
        self,
        project: ProjectDocument,
        updates: dict[str, list[str] | list[list[str]]],
        errors: list[str],
    ) -> None:
        self._storyline_samples_running = False
        if self.project is not project:
            return
        changed = False
        group_sets = [self._storyline_groups_data, (project.storyline_plan or {}).get("time_groups") or []]
        for groups in group_sets:
            for group in groups:
                for clip in group.get("clips") or []:
                    uid = str(clip.get("source_uid") or "")
                    if uid in updates:
                        clip["sample_thumb_paths"] = updates[uid]
                        clip["sample_thumb_version"] = 1
                        changed = True
        if changed:
            plan = dict(project.storyline_plan or {})
            plan["time_groups"] = self._storyline_groups_data
            project.storyline_plan = plan
            if project.path is not None:
                try:
                    save_project(project, project.path)
                    self._mark_saved()
                except Exception as exc:
                    errors.append(f"Could not save refreshed Storyline thumbnails: {exc}")
            if self._storyline_groups_visible:
                self._render_storyline_groups(self._storyline_groups_data)
        if errors:
            message = "Thumbnail refresh failed: " + "; ".join(errors)
            self._groups_progress_var.set(message)
            self._global_status_var.set(message)
        elif changed:
            self._groups_progress_var.set(f"Refreshed Storyline thumbnails for {len(updates)} clip(s).")

    def _build_storyline_groups_clicked(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or self._storyline_groups_running:
            return
        if not self.project.sources:
            messagebox.showinfo("No Clips", "Add source clips to the project first.")
            return

        project = self.project
        sources = list(project.sources)
        self._storyline_groups_running = True
        self._build_groups_btn.set_enabled(False)
        self._rm_edl_btn.set_enabled(False)
        self._groups_progress_var.set(f"Grouping {len(sources)} clip(s) by 10-minute proximity…")
        self._show_storyline_groups_panel()
        self._global_status_var.set("Storyline Building: starting…")

        thumb_dir = (
            (project.path.parent / ".storyline_thumbs")
            if project.path is not None
            else (THUMB_CACHE_DIR / "storyline")
        )
        threading.Thread(
            target=self._run_storyline_groups_worker,
            args=(project, sources, thumb_dir),
            daemon=True,
        ).start()

    def _group_stories_clicked(self) -> None:
        if (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._storyline_overall_running
            or self._build_group_edls_running
        ):
            return
        groups = self._storyline_groups_data or (self.project.storyline_plan or {}).get("time_groups") or []
        if not groups:
            messagebox.showinfo("No Clip Groups", "Build storyline clip groups first.")
            return
        project = self.project
        self._storyline_overall_running = True
        self._update_storyline_buttons()
        self._groups_progress_var.set(f"Grouping {len(groups)} clip group(s) into overall story chapters…")
        self._global_status_var.set("Storyline: building overall story chapters…")
        self._show_groups_busy()
        threading.Thread(
            target=self._run_overall_story_groups_worker,
            args=(project, [dict(g) for g in groups]),
            daemon=True,
        ).start()

    def _show_groups_busy(self) -> None:
        if hasattr(self, "_groups_host") and self._groups_host.winfo_manager():
            self._groups_host.pack_forget()
        if hasattr(self, "_groups_busy_frame") and not self._groups_busy_frame.winfo_manager():
            self._groups_busy_frame.pack(fill=tk.BOTH, expand=True)

    def _hide_groups_busy(self) -> None:
        if hasattr(self, "_groups_busy_frame") and self._groups_busy_frame.winfo_manager():
            self._groups_busy_frame.pack_forget()
        if hasattr(self, "_groups_host") and not self._groups_host.winfo_manager():
            self._groups_host.pack(fill=tk.BOTH, expand=True)

    def _run_overall_story_groups_worker(
        self,
        project: ProjectDocument,
        groups: list[dict[str, Any]],
    ) -> None:
        overall_narrative = ""
        story_groups: list[dict[str, Any]] | None = None
        error: str | None = None
        try:
            from storyline_builder import build_overall_story_groups

            def _on_progress(msg: str) -> None:
                _debug_log(f"[OverallStory:progress] {msg}")
                if not self._analysis_stop:
                    self.root.after(0, lambda m=msg: (self._groups_progress_var.set(m), self._global_status_var.set(m)))

            overall_narrative, story_groups = build_overall_story_groups(
                groups,
                **self._project_llm_kwargs(project),
                on_progress=_on_progress,
            )
        except Exception as exc:
            error = str(exc)
            _debug_log(f"[OverallStory] EXCEPTION: {exc}")

        if self._analysis_stop:
            return
        self.root.after(
            0,
            lambda p=project, ov=overall_narrative, sg=story_groups, err=error: self._finish_overall_story_groups_worker(p, ov, sg, err),
        )

    def _finish_overall_story_groups_worker(
        self,
        project: ProjectDocument,
        overall_narrative: str,
        story_groups: list[dict[str, Any]] | None,
        error: str | None,
    ) -> None:
        self._storyline_overall_running = False
        self._hide_groups_busy()
        self._update_storyline_buttons()
        if self.project is not project:
            return
        if error or story_groups is None:
            msg = f"Story grouping failed: {error or 'Unknown error.'}"
            self._groups_progress_var.set(msg)
            self._global_status_var.set(msg)
            return
        self._storyline_overall_narrative = overall_narrative
        self._storyline_story_groups = story_groups
        self._collapsed_story_groups = {
            str(sg.get("story_id") or "")
            for sg in story_groups
            if isinstance(sg, dict) and sg.get("excluded") and sg.get("story_id")
        }
        plan = dict(project.storyline_plan or {})
        plan["time_groups"] = self._storyline_groups_data
        plan["overall_narrative"] = overall_narrative
        plan["story_groups"] = story_groups
        project.storyline_plan = plan
        self._save_project_quietly()
        if hasattr(self, "_group_stories_btn"):
            self._group_stories_btn.set_text("Regroup Stories" if story_groups else "Group Stories")
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)
        ex_count = sum(1 for sg in story_groups if isinstance(sg, dict) and sg.get("excluded"))
        ch_count = len(story_groups) - ex_count
        ex_suffix = f" ({ex_count} excluded)" if ex_count else ""
        self._groups_progress_var.set(f"Grouped {len(self._storyline_groups_data)} clip group(s) into {ch_count} chapter(s){ex_suffix}.")
        self._global_status_var.set("Story chapters ready.")

    def _run_storyline_groups_worker(
        self,
        project: ProjectDocument,
        sources: list[SourceMediaItem],
        thumb_dir: Path,
    ) -> None:
        groups: list[dict[str, Any]] | None = None
        overall_narrative = ""
        story_groups: list[dict[str, Any]] = []
        error: str | None = None
        try:
            from storyline_builder import build_overall_story_groups, build_storyline_groups

            def _on_progress(msg: str) -> None:
                if not self._analysis_stop:
                    self.root.after(0, lambda m=msg: (self._groups_progress_var.set(m), self._global_status_var.set(m)))

            def _on_groups_ready(initial_groups: list[dict[str, Any]]) -> None:
                snap = [dict(g, clips=[dict(c) for c in g.get("clips") or []]) for g in initial_groups]
                if not self._analysis_stop:
                    self.root.after(0, lambda p=project, s=snap: self._update_storyline_groups_snapshot(p, s))

            def _on_clip_done(group_id: str, source_uid: str, clip_entry: dict[str, Any]) -> None:
                if not self._analysis_stop:
                    self.root.after(0, lambda p=project, gid=group_id, uid=source_uid, ce=clip_entry: self._apply_storyline_group_clip(p, gid, uid, ce))

            def _on_group_location(group_id: str, location: str) -> None:
                if not self._analysis_stop:
                    self.root.after(0, lambda p=project, gid=group_id, loc=location: self._apply_storyline_group_location(p, gid, loc))

            with TemporaryDirectory(prefix="osv_storyline_groups_") as work_dir:
                groups = build_storyline_groups(
                    sources,
                    work_dir,
                    thumb_dir=thumb_dir,
                    gap_minutes=10.0,
                    sample_interval_sec=2.0,
                    **self._project_llm_kwargs(project),
                    on_progress=_on_progress,
                    on_groups_ready=_on_groups_ready,
                    on_clip_done=_on_clip_done,
                    on_group_location=_on_group_location,
                )
            if groups:
                try:
                    overall_narrative, story_groups = build_overall_story_groups(
                        groups,
                        **self._project_llm_kwargs(project),
                        on_progress=_on_progress,
                    )
                except Exception as ov_exc:
                    _debug_log(f"[OverallStory] Non-fatal error after build_storyline_groups: {ov_exc}")
        except Exception as exc:
            error = str(exc)

        if self._analysis_stop:
            return
        self.root.after(
            0,
            lambda p=project, g=groups, ov=overall_narrative, sg=story_groups, err=error: self._finish_storyline_groups_worker(p, g, err, ov, sg),
        )

    def _update_storyline_groups_snapshot(self, project: ProjectDocument, groups: list[dict[str, Any]]) -> None:
        if self.project is not project:
            return
        self._storyline_groups_data = groups
        if self._storyline_groups_visible:
            self._render_storyline_groups(groups)

    def _apply_storyline_group_clip(
        self,
        project: ProjectDocument,
        group_id: str,
        source_uid: str,
        clip_entry: dict[str, Any],
    ) -> None:
        if self.project is not project:
            return
        for grp in self._storyline_groups_data:
            if grp.get("group_id") == group_id:
                for i, existing in enumerate(grp.get("clips") or []):
                    if existing.get("source_uid") == source_uid:
                        grp["clips"][i] = clip_entry
                        break
                break
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _apply_storyline_group_location(
        self,
        project: ProjectDocument,
        group_id: str,
        location: str,
    ) -> None:
        if self.project is not project:
            return
        for grp in self._storyline_groups_data:
            if grp.get("group_id") == group_id:
                grp["location"] = location
                break
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _finish_storyline_groups_worker(
        self,
        project: ProjectDocument,
        groups: list[dict[str, Any]] | None,
        error: str | None,
        overall_narrative: str = "",
        story_groups: list[dict[str, Any]] | None = None,
    ) -> None:
        self._storyline_groups_running = False
        self._build_groups_btn.set_enabled(not self._analyzing_sources and not self._llm_edl_running and not self._storyline_running)
        self._build_groups_btn.set_text("Regenerate" if groups else "Storyline")
        self._rm_edl_btn.set_enabled(not self._analyzing_sources and not self._llm_edl_running and not self._storyline_running)
        if self.project is not project:
            return
        if error or groups is None:
            msg = f"Storyline Building failed: {error or 'Unknown error.'}"
            self._groups_progress_var.set(msg)
            self._global_status_var.set(msg)
            return

        self._storyline_groups_data = groups
        self._storyline_overall_narrative = overall_narrative
        self._storyline_story_groups = list(story_groups or [])
        self._collapsed_story_groups = {
            str(sg.get("story_id") or "")
            for sg in self._storyline_story_groups
            if isinstance(sg, dict) and sg.get("excluded") and sg.get("story_id")
        }
        plan = dict(project.storyline_plan or {})
        plan["time_groups"] = groups
        plan["overall_narrative"] = overall_narrative
        plan["story_groups"] = self._storyline_story_groups
        project.storyline_plan = plan
        self._save_project_quietly()
        if hasattr(self, "_group_stories_btn"):
            self._group_stories_btn.set_text("Regroup Stories" if self._storyline_story_groups else "Group Stories")
            if self._storyline_groups_visible and groups and not self._group_stories_btn.winfo_manager():
                self._group_stories_btn.pack(side=tk.RIGHT, padx=(0, 2))
            self._group_stories_btn.set_enabled(bool(groups))
        if self._storyline_groups_visible:
            self._render_storyline_groups(groups)
        story_suffix = f", {len(self._storyline_story_groups)} story chapter(s)" if self._storyline_story_groups else ""
        self._groups_progress_var.set(
            f"Done: {len(groups)} group(s), {sum(len(g.get('clips') or []) for g in groups)} clip(s){story_suffix}."
        )
        self._global_status_var.set("Storyline Building complete.")

    def _edl_sort_datetime(self, project: ProjectDocument, doc: EDLDocument) -> datetime | None:
        raw = doc.raw if isinstance(doc.raw, dict) else {}

        start_iso = str(raw.get("start_iso") or "").strip()
        if start_iso:
            try:
                return datetime.fromisoformat(start_iso.replace("Z", "")).replace(tzinfo=None)
            except ValueError:
                pass

        group_id = str(raw.get("group_id") or "").strip()
        if group_id:
            groups = self._storyline_groups_data or (project.storyline_plan or {}).get("time_groups") or []
            for grp in groups:
                if str(grp.get("group_id") or "") == group_id:
                    g_iso = str(grp.get("start_iso") or "").strip()
                    if g_iso:
                        try:
                            return datetime.fromisoformat(g_iso.replace("Z", "")).replace(tzinfo=None)
                        except ValueError:
                            pass
                    break

        from storyline_builder import parse_capture_datetime

        candidate_paths: list[str] = []
        raw_src = str(raw.get("source_path") or "").strip()
        if raw_src:
            candidate_paths.append(raw_src)
        for clip in raw.get("clips") or []:
            if isinstance(clip, dict) and clip.get("file_path"):
                candidate_paths.append(str(clip["file_path"]))
        for seg in doc.segments:
            if seg.source_path:
                candidate_paths.append(seg.source_path)

        src_by_norm: dict[str, SourceMediaItem] = {}
        for src in project.sources:
            try:
                key = str(Path(src.file_path).resolve()).lower()
            except Exception:
                key = src.file_path.lower()
            src_by_norm[key] = src

        best_dt: datetime | None = None
        seen_paths: set[str] = set()
        for path_str in candidate_paths:
            try:
                key = str(Path(path_str).resolve()).lower()
            except Exception:
                key = path_str.lower()
            if key in seen_paths:
                continue
            seen_paths.add(key)
            src = src_by_norm.get(key) or SourceMediaItem(source_uid="", file_path=path_str)
            dt = parse_capture_datetime(src)
            if dt is not None:
                dt = dt.replace(tzinfo=None)
                if best_dt is None or dt < best_dt:
                    best_dt = dt
        if best_dt is not None:
            return best_dt

        header_time = str(raw.get("header_time") or "").strip()
        if header_time and header_time.lower() != "unknown time":
            for fmt in ("%b %d, %H:%M", "%b %d, %H:%M:%S", "%H:%M:%S", "%H:%M"):
                try:
                    return datetime.strptime(header_time, fmt)
                except ValueError:
                    continue
        return None

    def _sort_project_edls_by_time(self, project: ProjectDocument) -> None:
        if len(project.edls) <= 1:
            return
        selected_id = (
            project.edls[self.selected_edl_idx].edl_id
            if 0 <= self.selected_edl_idx < len(project.edls)
            else None
        )
        keyed: list[tuple[int, datetime, int, EDLDocument]] = []
        for orig_idx, doc in enumerate(project.edls):
            dt = self._edl_sort_datetime(project, doc)
            rank = 0 if dt is not None else 1
            keyed.append((rank, dt or datetime.max, orig_idx, doc))
        keyed.sort(key=lambda item: (item[0], item[1], item[2]))
        new_order = [item[3] for item in keyed]
        if [d.edl_id for d in new_order] != [d.edl_id for d in project.edls]:
            project.edls[:] = new_order
            if selected_id:
                self.selected_edl_idx = next(
                    (i for i, d in enumerate(project.edls) if d.edl_id == selected_id),
                    -1,
                )
            summary = ", ".join(
                f"{i}:{item[3].name}({item[1].isoformat(timespec='seconds') if item[0] == 0 else 'unknown'})"
                for i, item in enumerate(keyed)
            )
            _debug_log(f"[TimelineSort] Reordered EDLs by time: {summary}")

    def _add_storyline_group_to_timeline(self, group_id: str) -> None:
        _debug_log(
            f"[AddGroupClick] group_id={group_id!r} analyzing={self._analyzing_sources} "
            f"llm_edl={self._llm_edl_running} storyline={self._storyline_running} "
            f"groups={self._storyline_groups_running} build_group_edls={self._build_group_edls_running} "
            f"active_group={self._active_group_edl_id!r}"
        )
        if (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._build_group_edls_running
        ):
            _debug_log(f"[AddGroupClick] IGNORED: busy flag set for group_id={group_id!r}")
            return
        groups = self._storyline_groups_data or self.project.storyline_plan.get("time_groups") or []
        group = next((g for g in groups if str(g.get("group_id") or "") == group_id), None)
        if group is None:
            _debug_log(
                f"[AddGroupClick] IGNORED: group_id={group_id!r} not found in "
                f"{[str(g.get('group_id') or '') for g in groups]}"
            )
            return
        if any(
            doc.schema_kind == "storyline_group_edl"
            and isinstance(doc.raw, dict)
            and str(doc.raw.get("group_id") or "") == group_id
            for doc in self.project.edls
        ):
            _debug_log(f"[AddGroupClick] IGNORED: group_id={group_id!r} already exists in project.edls")
            return

        project = self.project
        sources = list(project.sources)
        self._build_group_edls_running = True
        self._active_group_edl_id = group_id
        self._build_groups_btn.set_enabled(False)

        # Immediately insert a live group EDL placeholder on the timeline
        header_time = str(group.get("header_time") or "Unknown Time")
        location = str(group.get("location") or "").strip() or "Unknown location"
        edl_name = f"{header_time} - {location}" if location and location != "…" else header_time
        compact_clips = [
            {
                "clip_id": str(c.get("clip_id") or c.get("filename") or Path(str(c.get("file_path") or "")).stem),
                "file_path": str(c.get("file_path") or ""),
                "filename": str(c.get("filename") or Path(str(c.get("file_path") or "")).name),
                "duration_sec": float(c.get("duration_sec") or 0.0),
            }
            for c in (group.get("clips") or [])
            if isinstance(c, dict)
        ]
        first_source = next((c["file_path"] for c in compact_clips if c["file_path"]), "")
        live_doc = EDLDocument(
            edl_id=f"edl_grp_{group_id}_{int(time.time() * 1000) % 1_000_000:06d}",
            name=edl_name,
            path=None,
            schema_kind="storyline_group_edl",
            default_fps=50.0,
            segments=[],
            raw={
                "group_id": group_id,
                "header_time": header_time,
                "start_iso": str(group.get("start_iso") or ""),
                "location": location,
                "storyline": str(group.get("storyline") or ""),
                "clips": compact_clips,
                "source_path": first_source,
                "status": "judging",
                "included_count": 0,
                "total_judged": 0,
            },
        )
        project.edls.append(live_doc)
        self.selected_edl_idx = len(project.edls) - 1
        self._sort_project_edls_by_time(project)
        new_idx = self.selected_edl_idx
        self.selected_sec_idx = -1
        _debug_log(
            f"[AddGroupClick] Inserted live EDL doc id={live_doc.edl_id} at idx={new_idx} "
            f"clips={len(group.get('clips') or [])} sources={len(sources)}"
        )
        self._start_reframe_shimmer()
        self._rebuild_storyboard_tree()
        self._draw_timeline()

        self._groups_progress_var.set(f"Drafting storyline & judging sections for {group_id}…")
        self._global_status_var.set("Storyline EDL Judge: starting…")
        if self._storyline_groups_visible:
            self._render_storyline_groups(groups)

        threading.Thread(
            target=self._run_group_edls_worker,
            args=(project, [group], sources, group_id),
            daemon=True,
        ).start()

    def _run_group_edls_worker(
        self,
        project: ProjectDocument,
        groups: list[dict[str, Any]],
        sources: list[SourceMediaItem],
        group_id: str,
    ) -> None:
        import traceback

        _debug_log(f"[GroupWorker] STARTED group_id={group_id!r} groups={len(groups)} sources={len(sources)}")
        updated_groups: list[dict[str, Any]] | None = None
        edl_docs: list[EDLDocument] = []
        error: str | None = None
        try:
            from storyline_builder import build_group_edls_from_storyline

            def _on_progress(msg: str) -> None:
                _debug_log(f"[GroupWorker:progress] {msg}")
                if not self._analysis_stop:
                    self.root.after(0, lambda m=msg: (self._groups_progress_var.set(m), self._global_status_var.set(m)))

            def _on_group_storyline(gid: str, storyline: str) -> None:
                _debug_log(f"[GroupWorker:storyline] group_id={gid!r} len={len(storyline)}")
                if not self._analysis_stop:
                    self.root.after(0, lambda p=project, g=gid, st=storyline: self._apply_group_storyline(p, g, st))

            def _on_section_analyzing(gid: str, seg: EDLSegment) -> None:
                _debug_log(
                    f"[GroupWorker:analyzing] group_id={gid!r} seg={seg.id} clip={seg.clip_id} "
                    f"range={seg.in_sec:.2f}-{seg.out_sec:.2f} beat={seg.beat!r}"
                )
                if not self._analysis_stop:
                    self.root.after(
                        0,
                        lambda p=project, g=gid, s=seg: self._apply_group_section_analyzing(p, g, s),
                    )

            def _on_section_judged(gid: str, seg: EDLSegment, judged_entry: dict[str, Any]) -> None:
                _debug_log(
                    f"[GroupWorker:section] group_id={gid!r} seg={seg.id} clip={seg.clip_id} "
                    f"range={seg.in_sec:.2f}-{seg.out_sec:.2f} include={judged_entry.get('include')} "
                    f"beat={seg.beat!r}"
                )
                if not self._analysis_stop:
                    self.root.after(
                        0,
                        lambda p=project, g=gid, s=seg, je=judged_entry: self._apply_group_section_judged(p, g, s, je),
                    )

            updated_groups, edl_docs = build_group_edls_from_storyline(
                groups,
                sources,
                **self._project_llm_kwargs(project),
                on_progress=_on_progress,
                on_group_storyline=_on_group_storyline,
                on_section_analyzing=_on_section_analyzing,
                on_section_judged=_on_section_judged,
            )
            _debug_log(
                f"[GroupWorker] build_group_edls_from_storyline returned "
                f"updated_groups={len(updated_groups or [])} edl_docs={len(edl_docs)}"
            )
        except Exception as exc:
            error = str(exc)
            _debug_log(f"[GroupWorker] EXCEPTION: {exc}\n{traceback.format_exc()}")

        if self._analysis_stop:
            _debug_log(f"[GroupWorker] ABORTED (_analysis_stop=True) group_id={group_id!r}")
            return
        self.root.after(
            0,
            lambda p=project, gid=group_id, ug=updated_groups, edls=edl_docs, err=error: self._finish_group_edls_worker(p, gid, ug, edls, err),
        )

    def _find_group_edl(self, project: ProjectDocument, group_id: str) -> tuple[int, EDLDocument] | None:
        for idx, doc in enumerate(project.edls):
            if (
                doc.schema_kind == "storyline_group_edl"
                and isinstance(doc.raw, dict)
                and str(doc.raw.get("group_id") or "") == group_id
            ):
                return idx, doc
        return None

    def _apply_group_storyline(self, project: ProjectDocument, group_id: str, storyline: str) -> None:
        if self.project is not project:
            return
        for grp in self._storyline_groups_data:
            if grp.get("group_id") == group_id:
                grp["storyline"] = storyline
                break
        found = self._find_group_edl(project, group_id)
        if found is not None:
            _idx, doc = found
            doc.raw["storyline"] = storyline
        self._draw_timeline()
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

    def _apply_group_section_analyzing(
        self,
        project: ProjectDocument,
        group_id: str,
        seg: EDLSegment,
    ) -> None:
        if self.project is not project:
            return
        found = self._find_group_edl(project, group_id)
        if found is None:
            _debug_log(f"[ApplyAnalyzing] LIVE DOC NOT FOUND for group_id={group_id!r}")
            return
        edl_idx, doc = found
        existing_idx = next((i for i, s in enumerate(doc.segments) if s.id == seg.id), None)
        if existing_idx is not None:
            doc.segments[existing_idx] = seg
            sec_idx = existing_idx
        else:
            doc.segments.append(seg)
            sec_idx = len(doc.segments) - 1
        if not doc.raw.get("source_path") and seg.source_path:
            doc.raw["source_path"] = seg.source_path

        self._llm_preview_issue = (
            f"ANALYZING · {seg.clip_id} ({seg.in_sec:.1f}–{seg.out_sec:.1f}s): "
            "vLLM is evaluating this section…"
        )
        self.selected_edl_idx = edl_idx
        self.selected_sec_idx = sec_idx
        if not self.player.is_playing:
            self.playhead_sec = project.start_time_for(edl_idx, sec_idx) + seg.duration_sec * 0.5
            self._schedule_render(immediate=True)
        self._refresh_kf_ui(doc, seg)
        self._redraw_preview_canvas()

        if self._reframe_shimmer_after_id is None:
            self._start_reframe_shimmer()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        msg = f"EDL Judge {group_id}: analyzing {seg.beat}…"
        _debug_log(f"[ApplyAnalyzing] {msg}")
        self._groups_progress_var.set(msg)
        self._global_status_var.set(msg)

    def _apply_group_section_judged(
        self,
        project: ProjectDocument,
        group_id: str,
        seg: EDLSegment,
        judged_entry: dict[str, Any],
    ) -> None:
        if self.project is not project:
            return
        found = self._find_group_edl(project, group_id)
        if found is None:
            _debug_log(f"[ApplySection] LIVE DOC NOT FOUND for group_id={group_id!r}")
            return
        edl_idx, doc = found
        existing_idx = next((i for i, s in enumerate(doc.segments) if s.id == seg.id), None)
        if existing_idx is not None:
            doc.segments[existing_idx] = seg
            new_sec_idx = existing_idx
        else:
            doc.segments.append(seg)
            new_sec_idx = len(doc.segments) - 1
        completed = [s for s in doc.segments if not (isinstance(s.raw, dict) and s.raw.get("analyzing"))]
        total_judged = len(completed)
        included_count = sum(1 for s in completed if s.raw.get("included", True))
        doc.raw["total_judged"] = total_judged
        doc.raw["included_count"] = included_count
        if not doc.raw.get("source_path") and seg.source_path:
            doc.raw["source_path"] = seg.source_path

        for grp in self._storyline_groups_data:
            if str(grp.get("group_id") or "") == group_id:
                js = grp.setdefault("judged_sections", [])
                if isinstance(js, list):
                    js.append(judged_entry)
                break

        # Show the newly judged section in the preview pane with its keep/drop reason
        include = bool(judged_entry.get("include"))
        reason = str(judged_entry.get("reason") or seg.note or "").strip()
        if include:
            overlay = f"KEPT · {seg.clip_id} ({seg.in_sec:.1f}–{seg.out_sec:.1f}s): {reason or 'Included in group storyline.'}"
        else:
            overlay = f"DROPPED · {seg.clip_id} ({seg.in_sec:.1f}–{seg.out_sec:.1f}s): {reason or 'No reason provided.'}"
        self._llm_preview_issue = overlay

        self.selected_edl_idx = edl_idx
        self.selected_sec_idx = new_sec_idx
        if not self.player.is_playing:
            self.playhead_sec = project.start_time_for(edl_idx, new_sec_idx) + seg.duration_sec * 0.5
            self._schedule_render(immediate=True)
        self._refresh_kf_ui(doc, seg)
        self._redraw_preview_canvas()

        self._rebuild_storyboard_tree()
        self._draw_timeline()
        decision = "KEEP" if include else "DROP"
        msg = f"EDL Judge {group_id}: {decision} {seg.beat} ({included_count}/{total_judged} kept · {doc.total_duration_sec:.1f}s)"
        _debug_log(f"[ApplySection] {msg}")
        self._groups_progress_var.set(msg)
        self._global_status_var.set(msg)

    def _finish_group_edls_worker(
        self,
        project: ProjectDocument,
        group_id: str,
        updated_groups: list[dict[str, Any]] | None,
        edl_docs: list[EDLDocument],
        error: str | None,
    ) -> None:
        _debug_log(
            f"[GroupFinish] group_id={group_id!r} error={error!r} "
            f"updated_groups={None if updated_groups is None else len(updated_groups)} edl_docs={len(edl_docs)}"
        )
        self._build_group_edls_running = False
        self._active_group_edl_id = None
        self._update_storyline_buttons()
        if self.project is not project:
            _debug_log("[GroupFinish] project changed; ignoring")
            return
        found = self._find_group_edl(project, group_id)
        if error or updated_groups is None:
            self._pending_group_edl_queue.clear()
            self._stop_reframe_shimmer()
            if found is not None:
                f_idx, f_doc = found
                f_doc.segments = [
                    s for s in f_doc.segments if not (isinstance(s.raw, dict) and s.raw.get("analyzing"))
                ]
                if not f_doc.segments:
                    del project.edls[f_idx]
                    self.selected_edl_idx = min(self.selected_edl_idx, len(project.edls) - 1)
                    self.selected_sec_idx = 0 if (self.selected_edl_idx >= 0 and project.edls[self.selected_edl_idx].segments) else -1
                else:
                    f_doc.raw["status"] = "error"
            msg = f"EDL Judge failed: {error or 'Unknown error.'}"
            self._groups_progress_var.set(msg)
            self._global_status_var.set(msg)
            self._rebuild_storyboard_tree()
            self._draw_timeline()
            if self._storyline_groups_visible:
                self._render_storyline_groups(self._storyline_groups_data)
            return

        updated_by_id = {str(g.get("group_id") or ""): g for g in updated_groups}
        self._storyline_groups_data = [
            updated_by_id.get(str(group.get("group_id") or ""), group)
            for group in self._storyline_groups_data
        ]
        plan = dict(project.storyline_plan or {})
        plan["time_groups"] = self._storyline_groups_data
        project.storyline_plan = plan

        final_doc = next(
            (doc for doc in edl_docs if isinstance(doc.raw, dict) and str(doc.raw.get("group_id") or "") == group_id),
            None,
        )
        added_any = False
        if found is not None:
            f_idx, live_doc = found
            if final_doc is not None:
                prev_clips = live_doc.raw.get("clips") if isinstance(live_doc.raw, dict) else None
                prev_src = live_doc.raw.get("source_path") if isinstance(live_doc.raw, dict) else None
                prev_iso = live_doc.raw.get("start_iso") if isinstance(live_doc.raw, dict) else None
                live_doc.name = final_doc.name
                live_doc.segments = final_doc.segments
                live_doc.raw = dict(final_doc.raw)
                if not live_doc.raw.get("clips") and prev_clips:
                    live_doc.raw["clips"] = prev_clips
                if not live_doc.raw.get("source_path") and prev_src:
                    live_doc.raw["source_path"] = prev_src
                if not live_doc.raw.get("start_iso") and prev_iso:
                    live_doc.raw["start_iso"] = prev_iso
                live_doc.raw["status"] = "ready"
                self.selected_edl_idx = f_idx
                self._sort_project_edls_by_time(project)
                self.selected_sec_idx = min(max(0, self.selected_sec_idx), len(live_doc.segments) - 1) if live_doc.segments else -1
                added_any = True
            else:
                del project.edls[f_idx]
                self.selected_edl_idx = min(self.selected_edl_idx, len(project.edls) - 1)
                self.selected_sec_idx = 0 if (self.selected_edl_idx >= 0 and project.edls[self.selected_edl_idx].segments) else -1
        elif final_doc is not None:
            final_doc.raw["status"] = "ready"
            project.edls.append(final_doc)
            self.selected_edl_idx = len(project.edls) - 1
            self._sort_project_edls_by_time(project)
            self.selected_sec_idx = 0 if final_doc.segments else -1
            self.playhead_sec = 0.0
            added_any = True

        self._stop_reframe_shimmer()
        self._save_project_quietly()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

        if added_any and final_doc is not None:
            target_doc = live_doc if found is not None else final_doc
            total_segs = len(target_doc.segments)
            inc_count = int(target_doc.raw.get("included_count") or 0)
            # Automatically set Stab to smooth-horizon for all clips/segments before reframing
            for seg in target_doc.segments:
                seg.stab = "smooth-horizon"
                if isinstance(seg.raw, dict):
                    seg.raw["stab"] = "smooth-horizon"
            cur = self._current_segment()
            if cur is not None and cur[0] is target_doc:
                self._updating_controls = True
                self.stab_var.set("smooth-horizon")
                self._updating_controls = False

            has_360_included = any(
                (s.raw.get("included", True) is not False)
                and (s.is_360 or (bool(s.source_path) and Path(s.source_path).suffix.lower() == ".osv"))
                for s in target_doc.segments
            )
            if has_360_included:
                self._build_group_edls_running = True
                self._active_group_edl_id = group_id
                self._reframe_running = True
                self._reframing_group_id = group_id
                self._reframing_segment_id = None
                self._set_reframe_controls_busy(True)
                self._start_reframe_shimmer()
                self._update_storyline_buttons()
                target_doc.raw["status"] = "reframing"
                msg = f"Reframing 360° sections for {group_id} (Stab=smooth-horizon)…"
                self._groups_progress_var.set(msg)
                self._global_status_var.set(msg)
                _debug_log(f"[GroupFinish] Starting 360° reframe worker for group_id={group_id!r}")
                threading.Thread(
                    target=self._run_group_reframe_worker,
                    args=(project, group_id, target_doc),
                    daemon=True,
                ).start()
                return

            self._save_project_quietly()
            self._groups_progress_var.set(f"Added {group_id} to the timeline ({inc_count}/{total_segs} kept, Stab=smooth-horizon).")
            self._global_status_var.set(f"Added {group_id} to the timeline.")
        else:
            self._groups_progress_var.set(f"No EDL sections were produced for {group_id}; nothing was added.")
            self._global_status_var.set(f"No timeline sections produced for {group_id}.")

        if self._pending_group_edl_queue:
            next_gid = self._pending_group_edl_queue.pop(0)
            _debug_log(f"[GroupFinish] Continuing queued story group add: next={next_gid!r} remaining={self._pending_group_edl_queue}")
            self.root.after(0, lambda gid=next_gid: self._add_storyline_group_to_timeline(gid))

    def _rerun_group_reframe_clicked(self) -> None:
        if self._build_group_edls_running:
            self._global_status_var.set("Reframe or group analysis is already running.")
            return
        project = self.project
        if not project.edls:
            self._global_status_var.set("No EDL on the timeline to reframe.")
            return
        edl_idx = self.selected_edl_idx if 0 <= self.selected_edl_idx < len(project.edls) else 0
        target_doc = project.edls[edl_idx]
        raw_doc = target_doc.raw if isinstance(target_doc.raw, dict) else {}
        group_id = str(raw_doc.get("group_id") or target_doc.edl_id or target_doc.title or f"edl_{edl_idx + 1}").strip()
        has_360_included = any(
            (s.raw.get("included", True) is not False)
            and (s.is_360 or (bool(s.source_path) and Path(s.source_path).suffix.lower() == ".osv"))
            for s in target_doc.segments
        )
        if not has_360_included:
            self._global_status_var.set(f"No included 360° sections in {group_id} to reframe.")
            return

        if self.player.is_playing:
            self.player.stop()

        # Clear existing keyframes and reset stabilization before re-running reframe
        cleared_kfs = 0
        for seg in target_doc.segments:
            cleared_kfs += len(seg.keyframes)
            seg.keyframes.clear()
            seg.stab = "smooth-horizon"
            if isinstance(seg.raw, dict):
                seg.raw["stab"] = "smooth-horizon"
                seg.raw.pop("reframe_note", None)

        cur = self._current_segment()
        if cur is not None and cur[0] is target_doc:
            self._updating_controls = True
            self.stab_var.set("smooth-horizon")
            self._updating_controls = False
            self._refresh_kf_ui(target_doc, cur[1])

        self._llm_preview_issue = ""
        self._redraw_preview_canvas()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        self._save_project_quietly()

        self._build_group_edls_running = True
        self._active_group_edl_id = group_id
        self._reframe_running = True
        self._reframing_group_id = group_id
        self._reframing_segment_id = None
        self._set_reframe_controls_busy(True)
        self._start_reframe_shimmer()
        self._update_storyline_buttons()
        if isinstance(target_doc.raw, dict):
            target_doc.raw["status"] = "reframing"
        msg = f"Re-running 360° reframe for {group_id} (cleared {cleared_kfs} KF, Stab=smooth-horizon)…"
        self._groups_progress_var.set(msg)
        self._global_status_var.set(msg)
        _debug_log(f"[ReframeRerun] group_id={group_id!r} edl_idx={edl_idx} cleared_kfs={cleared_kfs}")
        threading.Thread(
            target=self._run_group_reframe_worker,
            args=(project, group_id, target_doc),
            daemon=True,
        ).start()

    def _rerun_reframe_selected_clicked(self) -> None:
        if self._build_group_edls_running:
            self._global_status_var.set("Reframe or group analysis is already running.")
            return
        project = self.project
        if not (0 <= self.selected_edl_idx < len(project.edls)):
            return
        target_doc = project.edls[self.selected_edl_idx]
        if not (0 <= self.selected_sec_idx < len(target_doc.segments)):
            return
        seg = target_doc.segments[self.selected_sec_idx]
        raw_doc = target_doc.raw if isinstance(target_doc.raw, dict) else {}
        group_id = str(raw_doc.get("group_id") or target_doc.edl_id or target_doc.title or f"edl_{self.selected_edl_idx + 1}").strip()
        is_included = seg.raw.get("included", True) is not False
        is_360 = seg.is_360 or (bool(seg.source_path) and Path(seg.source_path).suffix.lower() == ".osv")
        if not (is_included and is_360):
            self._global_status_var.set(f"Section {seg.id} is not an included 360° section.")
            return

        if self.player.is_playing:
            self.player.stop()

        cleared_kfs = len(seg.keyframes)
        seg.keyframes.clear()
        seg.stab = "smooth-horizon"
        if isinstance(seg.raw, dict):
            seg.raw["stab"] = "smooth-horizon"
            seg.raw.pop("reframe_note", None)

        self._updating_controls = True
        self.stab_var.set("smooth-horizon")
        self._updating_controls = False
        self._refresh_kf_ui(target_doc, seg)
        self._llm_preview_issue = ""
        self._redraw_preview_canvas()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        self._save_project_quietly()

        self._build_group_edls_running = True
        self._active_group_edl_id = group_id
        self._reframe_running = True
        self._reframing_group_id = group_id
        self._reframing_segment_id = seg.id
        self._set_reframe_controls_busy(True)
        self._start_reframe_shimmer()
        self._update_storyline_buttons()
        if isinstance(target_doc.raw, dict):
            target_doc.raw["status"] = "reframing"
        msg = f"Re-running 360° reframe for {group_id} · {seg.id} (cleared {cleared_kfs} KF, Stab=smooth-horizon)…"
        self._groups_progress_var.set(msg)
        self._global_status_var.set(msg)
        _debug_log(f"[ReframeSelected] group_id={group_id!r} seg={seg.id!r} cleared_kfs={cleared_kfs}")
        threading.Thread(
            target=self._run_group_reframe_worker,
            args=(project, group_id, target_doc, seg.id),
            daemon=True,
        ).start()

    def _run_group_reframe_worker(
        self,
        project: ProjectDocument,
        group_id: str,
        doc: EDLDocument,
        only_segment_id: str | None = None,
    ) -> None:
        import traceback

        _debug_log(f"[ReframeWorker] STARTED group_id={group_id!r} segs={len(doc.segments)} only={only_segment_id!r}")
        summary: dict[str, Any] | None = None
        error: str | None = None
        try:
            from group_reframe import reframe_group_edl
            from llm_service import create_llm_service

            service = create_llm_service(**self._project_llm_kwargs(project))
            raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
            location = str(raw_doc.get("location") or "").strip()
            storyline = str(raw_doc.get("storyline") or "").strip()

            def _on_progress(msg: str) -> None:
                _debug_log(f"[ReframeWorker:progress] {msg}")
                if not self._analysis_stop:
                    self.root.after(0, lambda m=msg: (self._groups_progress_var.set(m), self._global_status_var.set(m)))

            def _on_section_started(gid: str, seg: EDLSegment) -> None:
                _debug_log(f"[ReframeWorker:start] group_id={gid!r} seg={seg.id}")
                if not self._analysis_stop:
                    self.root.after(
                        0,
                        lambda g=gid, sid=seg.id: (
                            setattr(self, "_reframing_group_id", g),
                            setattr(self, "_reframing_segment_id", sid),
                            self._draw_timeline(),
                        ),
                    )

            def _on_section_reframed(
                gid: str,
                seg: EDLSegment,
                sheet_paths: list[Path],
                prev_ref_path: Path | None,
            ) -> None:
                _debug_log(
                    f"[ReframeWorker:section] group_id={gid!r} seg={seg.id} kfs={len(seg.keyframes)} "
                    f"stab={seg.stab!r} sheets={len(sheet_paths)} prev_ref={prev_ref_path.name if prev_ref_path else None}"
                )
                if not self._analysis_stop:
                    self.root.after(
                        0,
                        lambda p=project, g=gid, s=seg, sp=sheet_paths: self._apply_group_section_reframed(p, g, s, sp),
                    )

            summary = reframe_group_edl(
                doc,
                service,
                group_id=group_id,
                location=location,
                group_storyline=storyline,
                project_path=project.path,
                working_folder=project.working_folder,
                dll_path=self.renderer.dll_path,
                only_segment_id=only_segment_id,
                on_progress=_on_progress,
                on_section_started=_on_section_started,
                on_section_reframed=_on_section_reframed,
                log_fn=_debug_log,
            )
        except Exception as exc:
            error = str(exc)
            _debug_log(f"[ReframeWorker] EXCEPTION: {exc}\n{traceback.format_exc()}")

        if self._analysis_stop:
            _debug_log(f"[ReframeWorker] ABORTED (_analysis_stop=True) group_id={group_id!r}")
            return
        self.root.after(
            0,
            lambda p=project, gid=group_id, d=doc, res=summary, err=error: self._finish_group_reframe_worker(
                p, gid, d, res, err
            ),
        )

    def _apply_group_section_reframed(
        self,
        project: ProjectDocument,
        group_id: str,
        seg: EDLSegment,
        sheet_paths: list[Path],
    ) -> None:
        if self.project is not project:
            return
        found = self._find_group_edl(project, group_id)
        if found is None:
            return
        edl_idx, doc = found
        sec_idx = next((i for i, s in enumerate(doc.segments) if s is seg or s.id == seg.id), -1)
        if sec_idx < 0:
            return
        self.selected_edl_idx = edl_idx
        self.selected_sec_idx = sec_idx
        self._updating_controls = True
        self.yaw_var.set(seg.yaw)
        self.pitch_var.set(seg.pitch)
        self.fov_var.set(seg.fov)
        self.stab_var.set(seg.stab)
        self._updating_controls = False
        self._llm_preview_issue = ""
        if not self.player.is_playing:
            self.playhead_sec = project.start_time_for(edl_idx, sec_idx) + seg.duration_sec * 0.5
            self._schedule_render(immediate=True)
        self._refresh_kf_ui(doc, seg)
        self._redraw_preview_canvas()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        self._save_project_quietly()

    def _finish_group_reframe_worker(
        self,
        project: ProjectDocument,
        group_id: str,
        doc: EDLDocument,
        summary: dict[str, Any] | None,
        error: str | None,
    ) -> None:
        _debug_log(f"[ReframeFinish] group_id={group_id!r} error={error!r} summary={summary}")
        self._build_group_edls_running = False
        self._active_group_edl_id = None
        self._reframe_running = False
        self._reframing_group_id = None
        self._reframing_segment_id = None
        self._stop_reframe_shimmer()
        self._set_reframe_controls_busy(False)
        self._update_storyline_buttons()
        if self.project is not project:
            return
        if isinstance(doc.raw, dict):
            doc.raw["status"] = "ready"
        self._save_project_quietly()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)

        if error:
            msg = f"Added {group_id}; reframe failed: {error}"
        elif summary is not None:
            reframed = int(summary.get("sections_reframed") or 0)
            total = int(summary.get("sections_total") or 0)
            errs = summary.get("errors") or []
            sheets_dir = str(summary.get("out_dir") or "")
            msg = f"Added & reframed {group_id} ({reframed}/{total} 360° sections, Stab=smooth-horizon)."
            if errs:
                msg += f" ({len(errs)} error(s))"
            if sheets_dir:
                _debug_log(f"[ReframeFinish] Saved contact sheets in: {sheets_dir}")
        else:
            msg = f"Added {group_id} to the timeline."
        self._groups_progress_var.set(msg)
        self._global_status_var.set(msg)

        if self._pending_group_edl_queue:
            next_gid = self._pending_group_edl_queue.pop(0)
            _debug_log(f"[ReframeFinish] Continuing queued story group add: next={next_gid!r} remaining={self._pending_group_edl_queue}")
            self.root.after(0, lambda gid=next_gid: self._add_storyline_group_to_timeline(gid))

    def _build_storyline_clicked(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running:
            return
        ready_count = sum(1 for s in self.project.sources if s.status in ("ready", "ready_warn"))
        if ready_count == 0:
            messagebox.showerror("Cannot Build Storyline", "Analyze at least one source clip first.")
            return
        if self.project.edls:
            ok = messagebox.askyesno(
                "Replace Timeline?",
                f"Building a new storyline will replace the {len(self.project.edls)} existing item(s) on the top timeline track.\n\nContinue?",
            )
            if not ok:
                return
        goal = simpledialog.askstring(
            "Storyline Goal (Optional)",
            "Optional editorial goal (leave blank for best natural story):",
            parent=self.root,
        )
        if goal is None:
            return

        project = self.project
        self._storyline_running = True
        self._build_storyline_btn.set_text("Building…")
        self._rm_edl_btn.set_enabled(False)
        self._update_storyline_buttons()
        self._set_storyline_progress(f"Storyline: starting on {ready_count} analyzed clip(s)…", fraction=0.05)
        self._draw_timeline()
        threading.Thread(
            target=self._run_storyline_worker,
            args=(project, list(project.sources), goal.strip()),
            daemon=True,
        ).start()

    def _run_storyline_worker(self, project: ProjectDocument, sources: list[SourceMediaItem], user_goal: str) -> None:
        plan: dict[str, Any] | None = None
        drafts: list[EDLDocument] = []
        error: str | None = None
        try:
            from storyline_agent import build_storyline

            with TemporaryDirectory(prefix="osv_agent_edit_storyline_") as work_dir:
                plan, drafts, _meta = build_storyline(
                    sources,
                    work_dir,
                    user_goal=user_goal,
                    **self._project_llm_kwargs(project),
                    on_progress=self._queue_storyline_progress,
                )
        except Exception as exc:
            error = str(exc)
        if self._analysis_stop:
            return
        self.root.after(
            0,
            lambda target=project, res_plan=plan, res_drafts=drafts, err=error: self._finish_storyline_worker(
                target, res_plan, res_drafts, err
            ),
        )

    def _finish_storyline_worker(
        self,
        project: ProjectDocument,
        plan: dict[str, Any] | None,
        drafts: list[EDLDocument],
        error: str | None,
    ) -> None:
        self._storyline_running = False
        self._build_storyline_btn.set_text("Build Storyline")
        self._rm_edl_btn.set_enabled(not self._analyzing_sources and not self._llm_edl_running)
        if self.project is not project:
            self._update_storyline_buttons()
            self._draw_timeline()
            return
        if error or plan is None:
            self._set_storyline_progress(f"Storyline failed: {error or 'No plan returned.'}", fraction=1.0, color=M3["error"])
            self._update_storyline_buttons()
            self._draw_timeline()
            return

        project.storyline_plan = plan
        n_sel = len(drafts)
        n_exc = len(plan.get("excluded_clips") or [])
        if n_sel == 0:
            self._set_storyline_progress(
                f"Storyline complete: 0 clips selected ({n_exc} excluded). Existing timeline unchanged.",
                fraction=1.0,
                color=M3["warning"],
            )
            self._set_details_text(plan.get("story_arc") or "No clips were selected.")
            self._update_storyline_buttons()
            self._draw_timeline()
            return

        project.edls = drafts
        self.selected_edl_idx = 0
        self.selected_sec_idx = -1
        self.playhead_sec = 0.0
        self._show_global_storyboard()
        self._rebuild_storyboard_tree()
        self._show_storyline_draft_details(drafts[0])
        self._draw_timeline()
        self._update_project_header()
        arc = str(plan.get("story_arc") or "").strip()
        msg = f"Storyline complete — {n_sel} selected, {n_exc} excluded."
        self._set_storyline_progress(msg, fraction=1.0, color=M3["success"])
        if arc:
            self._set_details_text(f"Story Arc:\n{arc}\n\nSelected: {n_sel}  |  Excluded: {n_exc}")
        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
                self._mark_saved()
            except Exception as exc:
                messagebox.showerror("Save failed", str(exc))
        self._update_storyline_buttons()

    def _generate_selected_draft_edl(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running:
            return
        if not (0 <= self.selected_edl_idx < len(self.project.edls)):
            return
        doc = self.project.edls[self.selected_edl_idx]
        if doc.schema_kind != "storyline_clip" or doc.segments:
            return
        src = self._find_source_for_edl(self.project, doc)
        if src is None or not (src.contact_card or {}).get("events"):
            messagebox.showerror("Cannot Generate EDL", "Source Contact Sheet is missing or has no events.")
            return
        self._llm_edl_running = True
        self._llm_edl_project = self.project
        self._llm_edl_source_path = src.file_path
        self._llm_edl_draft_id = doc.edl_id
        doc.raw.setdefault("storyline", {})["status"] = "generating_edl"
        self._rm_edl_btn.set_enabled(False)
        self._update_storyline_buttons()
        self._set_storyline_progress(f"Generating EDL for {doc.name}…", fraction=0.15)
        self._draw_timeline()
        threading.Thread(
            target=self._generate_contact_sheet_edl,
            args=(self.project, src.file_path, dict(src.contact_card)),
            daemon=True,
        ).start()

    def _generate_all_drafts_clicked(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running:
            return
        draft_ids = [
            d.edl_id
            for d in self.project.edls
            if d.schema_kind == "storyline_clip" and not d.segments and d.edl_id
        ]
        if not draft_ids:
            return
        project = self.project
        self._storyline_running = True
        self._rm_edl_btn.set_enabled(False)
        self._update_storyline_buttons()
        self._set_storyline_progress(f"Batch EDL: 0/{len(draft_ids)} complete…", fraction=0.05)
        self._draw_timeline()
        threading.Thread(
            target=self._run_batch_draft_edls,
            args=(project, draft_ids),
            daemon=True,
        ).start()

    def _run_batch_draft_edls(self, project: ProjectDocument, draft_ids: list[str]) -> None:
        from llm_edl import generate_edl_2pass

        completed = 0
        failed = 0
        total = len(draft_ids)
        for idx, edl_id in enumerate(draft_ids, start=1):
            if self._analysis_stop or self.project is not project:
                return
            doc_idx = next((i for i, d in enumerate(project.edls) if d.edl_id == edl_id), None)
            if doc_idx is None:
                continue
            prev_doc = project.edls[doc_idx]
            src = self._find_source_for_edl(project, prev_doc)
            if src is None or not (src.contact_card or {}).get("events"):
                prev_doc.raw.setdefault("storyline", {})["status"] = "error"
                prev_doc.raw["storyline"]["error_text"] = "Missing Contact Sheet events"
                failed += 1
                self.root.after(0, lambda: (self._rebuild_storyboard_tree(), self._draw_timeline()))
                continue

            prev_doc.raw.setdefault("storyline", {})["status"] = "generating_edl"
            prev_doc.raw["storyline"]["error_text"] = ""
            frac = (idx - 0.5) / max(1, total)
            self.root.after(
                0,
                lambda i=idx, t=total, n=prev_doc.name, f=frac: (
                    self._set_storyline_progress(f"Batch EDL ({i}/{t}): {n}…", fraction=f),
                    self._rebuild_storyboard_tree(),
                    self._draw_timeline(),
                ),
            )
            try:
                with TemporaryDirectory(prefix="osv_agent_edit_batch_llm_") as work_dir:
                    new_doc, _meta = generate_edl_2pass(
                        src.file_path,
                        dict(src.contact_card),
                        work_dir,
                        refine_iters=1,
                        **self._project_llm_kwargs(project),
                        on_progress=lambda m, i=idx, t=total: self.root.after(
                            0, lambda msg=m, ii=i, tt=t: self._set_storyline_progress(f"Batch ({ii}/{tt}): {msg}")
                        ),
                    )
                if not new_doc.segments:
                    raise RuntimeError("No valid EDL segments returned.")
                new_doc.edl_id = prev_doc.edl_id
                sl_copy = dict(prev_doc.raw.get("storyline") or {})
                sl_copy["status"] = "edl_ready"
                sl_copy["error_text"] = ""
                new_doc.raw = dict(new_doc.raw or {})
                new_doc.raw["storyline"] = sl_copy
                for k in ("source_uid", "source_path", "estimated_duration_sec"):
                    if prev_doc.raw.get(k) is not None and k not in new_doc.raw:
                        new_doc.raw[k] = prev_doc.raw[k]
                new_doc.schema_kind = "edl"
                if not new_doc.path and prev_doc.path:
                    new_doc.path = prev_doc.path
                project.edls[doc_idx] = new_doc
                completed += 1
                if project.path is not None:
                    try:
                        save_project(project, project.path)
                    except Exception:
                        pass
            except Exception as exc:
                prev_doc.raw.setdefault("storyline", {})["status"] = "error"
                prev_doc.raw["storyline"]["error_text"] = str(exc)
                failed += 1
            self.root.after(0, lambda: (self._rebuild_storyboard_tree(), self._draw_timeline(), self._update_project_header()))

        if not self._analysis_stop:
            self.root.after(
                0,
                lambda target=project, ok=completed, err=failed: self._finish_batch_draft_edls(target, ok, err),
            )

    def _finish_batch_draft_edls(self, project: ProjectDocument, completed: int, failed: int) -> None:
        self._storyline_running = False
        self._rm_edl_btn.set_enabled(not self._analyzing_sources and not self._llm_edl_running)
        if self.project is not project:
            self._update_storyline_buttons()
            self._draw_timeline()
            return
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        self._update_project_header()
        self._update_storyline_buttons()
        if project.path is not None:
            self._mark_saved()
        color = M3["success"] if failed == 0 else M3["warning"]
        self._set_storyline_progress(
            f"Batch EDL complete — {completed} succeeded, {failed} failed.",
            fraction=1.0,
            color=color,
        )

    def _remove_selected_edl(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or not (0 <= self.selected_edl_idx < len(self.project.edls)):
            return
        doc = self.project.edls[self.selected_edl_idx]
        if not messagebox.askyesno("Remove EDL", f"Remove '{doc.name}' from the project?"):
            return
        self.project.remove_edl(self.selected_edl_idx)
        self.selected_edl_idx = -1
        self.selected_sec_idx = -1
        self.playhead_sec = 0.0
        self._rebuild_storyboard_tree()
        self._update_project_header()
        self._draw_timeline()

    def _rebuild_storyboard_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._tree_item_map.clear()
        self._sec_to_iid.clear()
        for edl_idx, doc in enumerate(self.project.edls):
            raw_doc = doc.raw if isinstance(doc.raw, dict) else {}
            sl_meta = raw_doc.get("storyline") if isinstance(raw_doc.get("storyline"), dict) else {}
            is_draft = doc.schema_kind == "storyline_clip" and not doc.segments
            base_label = doc.name or (doc.path.stem if doc.path else f"EDL{edl_idx + 1}")
            if is_draft:
                role = str(sl_meta.get("story_role") or "clip").upper()
                score = sl_meta.get("story_score", "")
                st = str(sl_meta.get("status") or "pending_edl")
                tag = "ERR" if st == "error" else ("RUN" if st == "generating_edl" else "Draft")
                val = f"{role} {score}/10 · {tag}" if score != "" else f"{role} · {tag}"
            else:
                val = f"{doc.total_duration_sec:.1f}s"
            edl_iid = self.tree.insert("", tk.END, text=f"{edl_idx + 1} · {base_label}", values=(val,), open=True, tags=("edl_node",))
            self._tree_item_map[edl_iid] = (edl_idx, -1)
            for sec_idx, seg in enumerate(doc.segments):
                kf_badge = f" ◆{len(seg.keyframes)}" if seg.keyframes else ""
                sec_iid = self.tree.insert(edl_iid, tk.END, text=f"{sec_idx + 1}. {seg.label}", values=(f"{seg.duration_sec:.1f}s y{seg.yaw:.0f}°{kf_badge}",), tags=("sec_node",))
                self._tree_item_map[sec_iid] = (edl_idx, sec_idx)
                self._sec_to_iid[(edl_idx, sec_idx)] = sec_iid
        if hasattr(self, "_build_storyline_btn"):
            self._update_storyline_buttons()

    def _on_tree_select(self, _event: tk.Event) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running:
            return
        sel = self.tree.selection()
        if not sel:
            return
        mapped = self._tree_item_map.get(sel[0])
        if not mapped:
            return
        edl_idx, sec_idx = mapped
        if sec_idx < 0:
            self.selected_edl_idx = edl_idx
            doc = self.project.edls[edl_idx]
            if doc.segments:
                self._select_section(edl_idx, 0, jump_playhead=True)
            else:
                self.selected_sec_idx = -1
                self._show_storyline_draft_details(doc)
                self._update_storyline_buttons()
                self._draw_timeline()
        elif (edl_idx, sec_idx) != (self.selected_edl_idx, self.selected_sec_idx):
            self._select_section(edl_idx, sec_idx, jump_playhead=True)
            self._update_storyline_buttons()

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
        seg_raw = seg.raw if isinstance(seg.raw, dict) else {}
        if seg_raw.get("included") is False:
            drop_reason = str(seg_raw.get("judge_reason") or seg.note or "").strip()
            self._llm_preview_issue = f"DROPPED · {seg.clip_id} ({seg.in_sec:.1f}–{seg.out_sec:.1f}s): {drop_reason or 'No reason provided.'}"
        elif not self._build_group_edls_running and not self._llm_edl_running:
            self._llm_preview_issue = ""
        self._refresh_kf_ui(doc, seg)
        if jump_playhead:
            self.playhead_sec = self.project.start_time_for(edl_idx, sec_idx)
            self._draw_timeline()
            self._schedule_render(immediate=True)
        else:
            self._redraw_preview_canvas()

    def _refresh_kf_ui(self, doc: EDLDocument, seg: EDLSegment) -> None:
        is_360 = self._is_seg_360(seg)
        self.kf_status_var.set((f"KF: {len(seg.keyframes)} ◆" if seg.keyframes else "KF: Static") if is_360 else "")
        iid = self._sec_to_iid.get((self.selected_edl_idx, self.selected_sec_idx))
        if iid:
            if is_360:
                kf_badge = f" ◆{len(seg.keyframes)}" if seg.keyframes else ""
                self.tree.item(iid, values=(f"{seg.duration_sec:.1f}s y{seg.yaw:.0f}°{kf_badge}",))
            else:
                self.tree.item(iid, values=(f"{seg.duration_sec:.1f}s",))
        lines = [f"Clip: {seg.clip_id}", f"Range: {seg.in_sec:.2f}s – {seg.out_sec:.2f}s ({seg.duration_sec:.2f}s)"]
        if is_360:
            lines.append(f"Reframe: yaw {seg.yaw:.0f}° · pitch {seg.pitch:.0f}° · fov {seg.fov:.0f}°")
        if seg.transcript_cue:
            lines.append(f"Cue: {seg.transcript_cue}")
        if seg.note:
            lines.append(f"Note: {seg.note}")
        self.details_text.configure(state=tk.NORMAL)
        self.details_text.delete("1.0", tk.END)
        self.details_text.insert("1.0", "\n".join(lines))
        self.details_text.configure(state=tk.DISABLED)
        self._update_reframe_buttons()

    def _current_local_sec(self) -> float:
        hit = self.project.segment_at(self.playhead_sec)
        if not hit:
            return 0.0
        _gidx, _edl_idx, _sec_idx, src_sec, _doc, seg = hit
        return max(0.0, min(src_sec - seg.in_sec, seg.duration_sec))

    def _add_or_update_keyframe(self) -> None:
        cur = self._current_segment()
        if not cur or self._analyzing_sources or not self._is_seg_360(cur[1]):
            return
        doc, seg = cur
        seg.set_keyframe(self._current_local_sec(), self.yaw_var.get(), self.pitch_var.get(), self.fov_var.get(), roll=seg.roll)
        self._refresh_kf_ui(doc, seg)
        self._draw_timeline()

    def _remove_keyframe(self) -> None:
        cur = self._current_segment()
        if not cur or self._analyzing_sources or not self._is_seg_360(cur[1]):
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

    def _on_group_stab_changed(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or self._reframe_running:
            return
        if not (0 <= self.selected_edl_idx < len(self.project.edls)):
            return
        doc = self.project.edls[self.selected_edl_idx]
        stab = str(self.stab_var.get())
        for seg in doc.segments:
            seg.stab = stab
            if isinstance(seg.raw, dict):
                seg.raw["stab"] = stab
        self._schedule_render(immediate=True)
        self._draw_timeline()
        self._save_project_quietly()

    def _snap_prev_reframe(self) -> None:
        cur = self._current_segment()
        if not cur or self._analyzing_sources or self._reframe_running or not self._is_seg_360(cur[1]):
            return
        _doc, seg = cur
        if not seg.keyframes:
            return
        local_sec = self._current_local_sec()
        eps = 0.05
        candidates = [kf for kf in seg.keyframes if kf.t_sec < local_sec - eps]
        if not candidates:
            return
        target_kf = max(candidates, key=lambda k: k.t_sec)
        hit = self.project.segment_at(self.playhead_sec)
        if not hit:
            return
        _gidx, edl_idx, sec_idx, _src_sec, _d, _s = hit
        self._set_playhead(self.project.start_time_for(edl_idx, sec_idx) + target_kf.t_sec)

    def _snap_next_reframe(self) -> None:
        cur = self._current_segment()
        if not cur or self._analyzing_sources or self._reframe_running or not self._is_seg_360(cur[1]):
            return
        _doc, seg = cur
        if not seg.keyframes:
            return
        local_sec = self._current_local_sec()
        eps = 0.05
        candidates = [kf for kf in seg.keyframes if kf.t_sec > local_sec + eps]
        if not candidates:
            return
        target_kf = min(candidates, key=lambda k: k.t_sec)
        hit = self.project.segment_at(self.playhead_sec)
        if not hit:
            return
        _gidx, edl_idx, sec_idx, _src_sec, _d, _s = hit
        self._set_playhead(self.project.start_time_for(edl_idx, sec_idx) + target_kf.t_sec)

    def _on_reframe_changed(self) -> None:
        cur = self._current_segment()
        if not cur or self._analyzing_sources or self._llm_edl_running or self._storyline_running or self._reframe_running or not self._is_seg_360(cur[1]):
            return
        doc, seg = cur
        yaw, pitch, fov = float(self.yaw_var.get()), float(self.pitch_var.get()), float(self.fov_var.get())
        seg.set_keyframe(self._current_local_sec(), yaw, pitch, fov, roll=seg.roll)
        self._refresh_kf_ui(doc, seg)
        if hasattr(self, "_reframe_readout_var"):
            self._reframe_readout_var.set(f"Yaw {yaw:.0f}°  ·  Pitch {pitch:.0f}°  ·  FOV {fov:.0f}°")
        self._draw_timeline()
        self._schedule_render(immediate=False)

    def _draw_timeline(self) -> None:
        if not hasattr(self, "timeline_view"):
            return
        self.timeline_view.set_state(
            blocked=self._analyzing_sources or self._llm_edl_running or self._storyline_running,
            selected_edl_idx=self.selected_edl_idx,
            selected_sec_idx=self.selected_sec_idx,
            playhead_sec=self.playhead_sec,
            reframing_group_id=self._reframing_group_id,
            reframing_segment_id=self._reframing_segment_id,
        )

    def _on_timeline_select_edl(self, edl_idx: int) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or self._reframe_running or not (0 <= edl_idx < len(self.project.edls)):
            return
        self.selected_edl_idx = edl_idx
        self.selected_sec_idx = -1
        doc = self.project.edls[edl_idx]
        self._show_storyline_draft_details(doc)
        self._draw_timeline()
        self._update_storyline_buttons()

    def _on_timeline_select_section(self, edl_idx: int, sec_idx: int, seek_sec: float | None = None) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running or self._reframe_running:
            return
        if seek_sec is None and (edl_idx, sec_idx) == (self.selected_edl_idx, self.selected_sec_idx):
            self.selected_sec_idx = -1
            self._llm_preview_issue = ""
            self._redraw_preview_canvas()
            self._draw_timeline()
            self._update_reframe_buttons()
            return
        self._select_section(edl_idx, sec_idx, jump_playhead=(seek_sec is None))
        if seek_sec is not None:
            self._set_playhead(seek_sec)
        self._update_reframe_buttons()

    def _on_timeline_reorder_edl(self, from_idx: int, to_idx: int) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running:
            return
        n = len(self.project.edls)
        if not (0 <= from_idx < n and 0 <= to_idx < n) or from_idx == to_idx:
            return
        selected_doc = self.project.edls[self.selected_edl_idx] if 0 <= self.selected_edl_idx < n else None
        moved = self.project.edls.pop(from_idx)
        self.project.edls.insert(to_idx, moved)
        if selected_doc is not None:
            self.selected_edl_idx = self.project.edls.index(selected_doc)
        self._rebuild_storyboard_tree()
        if 0 <= self.selected_edl_idx < n and self.project.edls[self.selected_edl_idx].segments:
            self.selected_sec_idx = min(max(0, self.selected_sec_idx), len(self.project.edls[self.selected_edl_idx].segments) - 1)
            self.playhead_sec = self.project.start_time_for(self.selected_edl_idx, self.selected_sec_idx)
        self._draw_timeline()
        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
                self._mark_saved()
            except Exception:
                pass

    def _on_timeline_remove_edl(self, edl_idx: int) -> None:
        if (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._build_group_edls_running
        ):
            return
        n = len(self.project.edls)
        if not (0 <= edl_idx < n):
            return
        if self.player.is_playing:
            self._stop_playback()
        removed = self.project.edls.pop(edl_idx)
        _debug_log(
            f"[TimelineRemove] Removed EDL idx={edl_idx} id={removed.edl_id} "
            f"name={removed.name!r} remaining={len(self.project.edls)}"
        )
        new_n = len(self.project.edls)
        if new_n == 0:
            self.selected_edl_idx = -1
            self.selected_sec_idx = -1
            self.playhead_sec = 0.0
            self._llm_preview_issue = ""
        else:
            if self.selected_edl_idx == edl_idx:
                self.selected_edl_idx = min(edl_idx, new_n - 1)
                sel_doc = self.project.edls[self.selected_edl_idx]
                self.selected_sec_idx = 0 if sel_doc.segments else -1
                self.playhead_sec = (
                    self.project.start_time_for(self.selected_edl_idx, 0)
                    if sel_doc.segments
                    else 0.0
                )
                self._llm_preview_issue = ""
            elif self.selected_edl_idx > edl_idx:
                self.selected_edl_idx -= 1
                sel_doc = self.project.edls[self.selected_edl_idx]
                if sel_doc.segments and 0 <= self.selected_sec_idx < len(sel_doc.segments):
                    self.playhead_sec = self.project.start_time_for(self.selected_edl_idx, self.selected_sec_idx)
        self._rebuild_storyboard_tree()
        if self._storyline_groups_visible:
            self._render_storyline_groups(self._storyline_groups_data)
        self._update_project_header()
        self._update_storyline_buttons()
        self._draw_timeline()
        self._redraw_preview_canvas()
        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
                self._mark_saved()
            except Exception:
                pass

    def _on_timeline_segment_trimmed(self, edl_idx: int, sec_idx: int) -> None:
        if self._analyzing_sources or self._llm_edl_running or not (0 <= edl_idx < len(self.project.edls)):
            return
        doc = self.project.edls[edl_idx]
        if not (0 <= sec_idx < len(doc.segments)):
            return
        seg = doc.segments[sec_idx]
        self._rebuild_storyboard_tree()
        self._refresh_kf_ui(doc, seg)
        self._draw_timeline()
        self._schedule_render(immediate=True)
        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
                self._mark_saved()
            except Exception:
                pass

    def _toggle_section_included(self, edl_idx: int, sec_idx: int) -> None:
        if (
            self._analyzing_sources
            or self._llm_edl_running
            or self._storyline_running
            or self._storyline_groups_running
            or self._build_group_edls_running
            or self._reframe_running
        ):
            return
        if not (0 <= edl_idx < len(self.project.edls)):
            return
        doc = self.project.edls[edl_idx]
        if not (0 <= sec_idx < len(doc.segments)):
            return
        seg = doc.segments[sec_idx]
        raw = dict(seg.raw) if isinstance(seg.raw, dict) else {}
        currently_included = raw.get("included", True) is not False
        new_included = not currently_included
        raw["included"] = new_included
        seg.raw = raw
        seg.keep_audio = "original" if new_included else "mute"
        if isinstance(doc.raw, dict):
            doc.raw["included_count"] = sum(
                1 for s in doc.segments if not (isinstance(s.raw, dict) and s.raw.get("included") is False)
            )
        if new_included and (edl_idx, sec_idx) == (self.selected_edl_idx, self.selected_sec_idx):
            self._llm_preview_issue = ""
            self._redraw_preview_canvas()
        self._rebuild_storyboard_tree()
        self._draw_timeline()
        if self.project.path is not None:
            try:
                save_project(self.project, self.project.path)
                self._mark_saved()
            except Exception:
                pass

    def _on_space_toggle_playback(self, event: tk.Event) -> None:
        widget = event.widget
        if isinstance(widget, (tk.Entry, tk.Text, ttk.Entry, ttk.Combobox)):
            return
        if self._workspace_view.winfo_ismapped():
            self._toggle_playback()

    def _toggle_playback(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self._storyline_running:
            return
        if self.player.is_playing:
            self.player.stop()
            return
        if self.project.total_duration_sec <= 0 or not self.project.timeline_positions():
            self._playback_status_var.set("No EDL segments")
            return
        if self._scrub_after_id:
            self.root.after_cancel(self._scrub_after_id)
            self._scrub_after_id = None
        self._llm_preview_issue = ""
        self.player.play(self.playhead_sec)

    def _playback_prev(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self.project.total_duration_sec <= 0:
            return
        target = prev_segment_start(self.project, self.playhead_sec)
        if self.player.is_playing:
            self.playhead_sec = target
            self.player.play(target)
        else:
            self._set_playhead(target)

    def _playback_next(self) -> None:
        if self._analyzing_sources or self._llm_edl_running or self.project.total_duration_sec <= 0:
            return
        target = next_segment_start(self.project, self.playhead_sec)
        if target is None:
            return
        if self.player.is_playing:
            self.playhead_sec = target
            self.player.play(target)
        else:
            self._set_playhead(target)

    def _on_playback_frame_bg(self, frame: PlaybackFrame) -> None:
        with self._playback_frame_lock:
            self._latest_playback_frame = frame
            if self._playback_paint_pending:
                return
            self._playback_paint_pending = True
        self.root.after(0, self._paint_latest_playback_frame)

    def _paint_latest_playback_frame(self) -> None:
        with self._playback_frame_lock:
            frame = self._latest_playback_frame
            self._latest_playback_frame = None
            self._playback_paint_pending = False
        if frame is None or self._analyzing_sources:
            return
        self.playhead_sec = frame.timeline_sec
        self._current_image = frame.image
        self._redraw_preview_canvas()
        self.timecode_var.set(f"{self._fmt_tc(self.playhead_sec)} / {self._fmt_tc(self.project.total_duration_sec)}")
        if (frame.edl_idx, frame.sec_idx) != (self.selected_edl_idx, self.selected_sec_idx):
            self._select_section(frame.edl_idx, frame.sec_idx, jump_playhead=False)
        self._updating_controls = True
        self.yaw_var.set(frame.yaw)
        self.pitch_var.set(frame.pitch)
        self.fov_var.set(frame.fov)
        self._updating_controls = False
        self._draw_timeline()
        fps_txt = f"{frame.fps:.1f} fps" if frame.fps > 0 else "-- fps"
        drop_txt = f" · drop {frame.dropped}" if frame.dropped > 0 else ""
        self.render_status_var.set(f"PLAY · {frame.render_ms:.0f} ms{drop_txt}")
        self._playback_status_var.set(f"{fps_txt} · {frame.render_ms:.0f} ms")

    def _on_playback_state_bg(self, is_playing: bool, message: str) -> None:
        self.root.after(0, lambda: self._apply_playback_state(is_playing, message))

    def _apply_playback_state(self, is_playing: bool, message: str) -> None:
        if hasattr(self, "_play_pause_btn"):
            self._play_pause_btn.set_text("⏸ Pause" if is_playing else "▶ Play")
        self._playback_status_var.set(message)
        if not is_playing and message == "Paused":
            self.render_status_var.set("Paused")

    def _on_playback_error_bg(self, err: str) -> None:
        self.root.after(0, lambda: self._apply_playback_error(err))

    def _apply_playback_error(self, err: str) -> None:
        self.render_status_var.set("Playback error")
        self._playback_status_var.set(err[:60])

    def _set_playhead(self, sec: float) -> None:
        if self._analyzing_sources or self._llm_edl_running or self.project.total_duration_sec <= 0:
            return
        if self.player.is_playing:
            self.player.stop()
        self._llm_preview_issue = ""
        self.playhead_sec = max(0.0, min(sec, self.project.total_duration_sec))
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

    def _on_key_step(self, delta: float) -> None:
        if self._workspace_view.winfo_ismapped() and not self._analyzing_sources and not self._llm_edl_running:
            self._step_sec(delta)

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
        if self._analyzing_sources or self._llm_edl_running:
            return
        hit = self.project.segment_at(self.playhead_sec)
        if not hit:
            return
        _gidx, _edl_idx, _sec_idx, src_sec, _doc, seg = hit
        frame_idx = int(round(src_sec * seg.fps))
        self.timecode_var.set(f"{self._fmt_tc(self.playhead_sec)} / {self._fmt_tc(self.project.total_duration_sec)}")
        self._req_id += 1
        local_sec = max(0.0, min(src_sec - seg.in_sec, seg.duration_sec))
        yaw, pitch, roll, fov = seg.sample_reframe(local_sec)
        req = RenderRequest(request_id=self._req_id, source_path=seg.source_path, frame_index=frame_idx, yaw=yaw, pitch=pitch, roll=roll, fov=fov, stab=seg.stab, size=self.size_var.get(), use_proxy=self.use_proxy_var.get())
        cached = self.renderer.submit(req)
        if cached is not None:
            self._apply_render_result(cached)
        else:
            self.render_status_var.set(f"Rendering f{frame_idx}…")

    def _on_render_result_bg(self, res: RenderResult) -> None:
        self.root.after(0, lambda: self._apply_render_result(res))

    def _apply_render_result(self, res: RenderResult) -> None:
        if res.request_id < self._req_id or self._analyzing_sources:
            return
        if res.error:
            self.render_status_var.set(f"Error ({res.elapsed_ms:.0f} ms)")
            self._current_image = None
            self.preview_canvas.delete("all")
            w, h = max(1, self.preview_canvas.winfo_width()), max(1, self.preview_canvas.winfo_height())
            self.preview_canvas.create_text(w // 2, h // 2, text=res.error, fill=M3["error"], width=max(120, w - 40), font=FONTS["mono_sm"])
            return
        if res.image is not None:
            self._current_image = res.image
            self.render_status_var.set(f"{'CACHE' if res.cache_hit else 'OSV'} · {res.elapsed_ms:.0f} ms")
            self._redraw_preview_canvas()

    @staticmethod
    def _fmt_tc(sec: float) -> str:
        m, s = divmod(max(0.0, sec), 60.0)
        return f"{int(m):02d}:{s:06.3f}"

    def _on_close(self) -> None:
        self._analysis_stop = True
        self.player.shutdown()
        self._storyboard_contact_sheet.shutdown()
        self.renderer.shutdown()
        self.root.destroy()
