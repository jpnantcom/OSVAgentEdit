from __future__ import annotations

from pathlib import Path
import tkinter as tk
from tkinter import filedialog, messagebox
from typing import Callable

from project_store import ProjectDocument, read_project_summary, save_project
from ui_theme import FONTS, M3, MaterialButton


class StartView(tk.Frame):
    """Full-screen Material 3 Dark start page (no modal)."""

    def __init__(
        self,
        parent: tk.Widget,
        get_state: Callable[[], dict],
        save_state: Callable[[dict], None],
        on_open_project: Callable[[str], None],
        on_project_created: Callable[[ProjectDocument], None],
        get_dll_path: Callable[[], str | None] | None = None,
        on_pick_dll: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent, bg=M3["bg"])
        self._get_state = get_state
        self._save_state = save_state
        self._on_open_project = on_open_project
        self._on_project_created = on_project_created
        self._get_dll_path = get_dll_path
        self._on_pick_dll = on_pick_dll
        self._last_project_path = ""
        self._build_ui()

    def _build_ui(self) -> None:
        center = tk.Frame(self, bg=M3["bg"])
        center.place(relx=0.5, rely=0.5, anchor=tk.CENTER, width=680)

        tk.Label(
            center,
            text="OSVAgentEdit",
            bg=M3["bg"],
            fg=M3["on_surface"],
            font=FONTS["display"],
            anchor=tk.W,
        ).pack(anchor=tk.W)
        tk.Label(
            center,
            text="Flat 360° & multi-camera project studio backed by DuckDB and OpenOSV.",
            bg=M3["bg"],
            fg=M3["on_surface_muted"],
            font=FONTS["body"],
            anchor=tk.W,
        ).pack(anchor=tk.W, pady=(4, 24))

        # Card A: Continue Last Project
        last_card = tk.Frame(
            center,
            bg=M3["surface_container"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=24,
            pady=20,
        )
        last_card.pack(fill=tk.X, pady=(0, 16))

        top_row = tk.Frame(last_card, bg=M3["surface_container"])
        top_row.pack(fill=tk.X)
        tk.Label(
            top_row,
            text="CONTINUE LAST PROJECT",
            bg=M3["surface_container"],
            fg=M3["primary"],
            font=FONTS["label"],
        ).pack(side=tk.LEFT)
        self._last_meta_lbl = tk.Label(
            top_row,
            text="",
            bg=M3["surface_container"],
            fg=M3["on_surface_dim"],
            font=FONTS["caption"],
        )
        self._last_meta_lbl.pack(side=tk.RIGHT)

        self._last_name_lbl = tk.Label(
            last_card,
            text="No recent project yet",
            bg=M3["surface_container"],
            fg=M3["on_surface"],
            font=FONTS["headline"],
            anchor=tk.W,
        )
        self._last_name_lbl.pack(anchor=tk.W, pady=(8, 2))

        self._last_path_lbl = tk.Label(
            last_card,
            text="Create a new project below or open an existing .duckdb file.",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["mono_sm"],
            anchor=tk.W,
            wraplength=610,
            justify=tk.LEFT,
        )
        self._last_path_lbl.pack(anchor=tk.W, pady=(0, 14))

        last_btns = tk.Frame(last_card, bg=M3["surface_container"])
        last_btns.pack(fill=tk.X)
        self._open_last_btn = MaterialButton(
            last_btns,
            text="Open Last Project",
            variant="filled",
            height=38,
            padx=22,
            bg=M3["surface_container"],
            command=self._open_last_clicked,
        )
        self._open_last_btn.pack(side=tk.LEFT, padx=(0, 10))
        MaterialButton(
            last_btns,
            text="Browse Existing Project…",
            variant="outlined",
            height=38,
            padx=20,
            bg=M3["surface_container"],
            command=self._browse_existing_clicked,
        ).pack(side=tk.LEFT)

        # Card B: Create New Project (Inline)
        create_card = tk.Frame(
            center,
            bg=M3["surface_container"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=24,
            pady=20,
        )
        create_card.pack(fill=tk.X)

        tk.Label(
            create_card,
            text="CREATE NEW PROJECT",
            bg=M3["surface_container"],
            fg=M3["primary"],
            font=FONTS["label"],
        ).pack(anchor=tk.W, pady=(0, 12))

        tk.Label(
            create_card,
            text="Project name",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 4))

        state = self._get_state()
        default_dir = state.get("last_save_dir") or str(Path("D:\\") if Path("D:\\").exists() else Path.home())

        self._new_name_var = tk.StringVar(value="")
        self._new_dir_var = tk.StringVar(value=default_dir)
        self._new_preview_var = tk.StringVar(value="")

        name_wrap = tk.Frame(
            create_card,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=12,
            pady=8,
        )
        name_wrap.pack(fill=tk.X, pady=(0, 12))
        tk.Entry(
            name_wrap,
            textvariable=self._new_name_var,
            bg=M3["surface_high"],
            fg=M3["on_surface"],
            insertbackground=M3["primary"],
            relief=tk.FLAT,
            bd=0,
            font=FONTS["body"],
        ).pack(fill=tk.X)

        tk.Label(
            create_card,
            text="Save location (.duckdb folder)",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 4))

        dir_row = tk.Frame(create_card, bg=M3["surface_container"])
        dir_row.pack(fill=tk.X, pady=(0, 6))

        dir_wrap = tk.Frame(
            dir_row,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=12,
            pady=8,
        )
        dir_wrap.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        tk.Entry(
            dir_wrap,
            textvariable=self._new_dir_var,
            bg=M3["surface_high"],
            fg=M3["on_surface"],
            insertbackground=M3["primary"],
            relief=tk.FLAT,
            bd=0,
            font=FONTS["mono_sm"],
        ).pack(fill=tk.X)

        MaterialButton(
            dir_row,
            text="Browse…",
            variant="tonal",
            height=36,
            padx=16,
            bg=M3["surface_container"],
            command=self._browse_dir_clicked,
        ).pack(side=tk.RIGHT)

        tk.Label(
            create_card,
            textvariable=self._new_preview_var,
            bg=M3["surface_container"],
            fg=M3["on_surface_dim"],
            font=FONTS["mono_sm"],
            anchor=tk.W,
        ).pack(anchor=tk.W, pady=(0, 14))

        self._new_name_var.trace_add("write", lambda *_: self._update_preview())
        self._new_dir_var.trace_add("write", lambda *_: self._update_preview())
        self._update_preview()

        act_row = tk.Frame(create_card, bg=M3["surface_container"])
        act_row.pack(fill=tk.X)
        MaterialButton(
            act_row,
            text="Create New Project",
            variant="filled",
            height=38,
            padx=24,
            bg=M3["surface_container"],
            command=self._create_clicked,
        ).pack(side=tk.LEFT)
        self._error_lbl = tk.Label(
            act_row,
            text="",
            bg=M3["surface_container"],
            fg=M3["error"],
            font=FONTS["caption"],
            anchor=tk.W,
        )
        self._error_lbl.pack(side=tk.LEFT, padx=(14, 0))

        # Card C: Engine / osvpy.dll setting
        eng_card = tk.Frame(
            center,
            bg=M3["surface_container"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=20,
            pady=12,
        )
        eng_card.pack(fill=tk.X, pady=(16, 0))
        eng_left = tk.Frame(eng_card, bg=M3["surface_container"])
        eng_left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        tk.Label(
            eng_left,
            text="OSVPY.DLL ENGINE",
            bg=M3["surface_container"],
            fg=M3["on_surface_dim"],
            font=("Segoe UI", 7, "bold"),
            anchor=tk.W,
        ).pack(anchor=tk.W)
        self._dll_status_lbl = tk.Label(
            eng_left,
            text="Checking…",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["mono_sm"],
            anchor=tk.W,
        )
        self._dll_status_lbl.pack(anchor=tk.W, pady=(2, 0))
        self._dll_pick_btn = MaterialButton(
            eng_card,
            text="Set osvpy.dll…",
            variant="outlined",
            height=30,
            padx=14,
            bg=M3["surface_container"],
            command=self._pick_dll_clicked,
        )
        self._dll_pick_btn.pack(side=tk.RIGHT)
        self.refresh_dll_status()

    def _pick_dll_clicked(self) -> None:
        if self._on_pick_dll:
            self._on_pick_dll()
        self.refresh_dll_status()

    def refresh_dll_status(self) -> None:
        if not hasattr(self, "_dll_status_lbl"):
            return
        dll = self._get_dll_path() if self._get_dll_path else None
        if dll and Path(dll).is_file():
            self._dll_status_lbl.configure(text=str(dll), fg=M3["success"])
            self._dll_pick_btn.set_text("Change…")
            self._dll_pick_btn.set_variant("outlined")
        else:
            self._dll_status_lbl.configure(text="osvpy.dll not found — click to select", fg=M3["error"])
            self._dll_pick_btn.set_text("Set osvpy.dll…")
            self._dll_pick_btn.set_variant("danger")

    def refresh_last_project(self) -> None:
        self.refresh_dll_status()
        state = self._get_state()
        last_path = state.get("last_project_path") or ""
        summary = read_project_summary(last_path) if last_path else None
        if summary:
            self._last_project_path = summary["path"]
            self._last_name_lbl.configure(text=summary["name"])
            self._last_path_lbl.configure(text=summary["path"])
            self._last_meta_lbl.configure(
                text=f"{summary['ready_count']}/{summary['sources_count']} analyzed  ·  {summary['edls_count']} EDL(s)"
            )
            self._open_last_btn.set_enabled(True)
        else:
            self._last_project_path = ""
            self._last_name_lbl.configure(text="No recent project found")
            self._last_path_lbl.configure(text="Create a new project below or browse for an existing .duckdb file.")
            self._last_meta_lbl.configure(text="")
            self._open_last_btn.set_enabled(False)

    def _open_last_clicked(self) -> None:
        if self._last_project_path and Path(self._last_project_path).is_file():
            self._on_open_project(self._last_project_path)

    def _browse_existing_clicked(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Open DuckDB Project",
            filetypes=[("DuckDB project", "*.duckdb"), ("All files", "*.*")],
        )
        if chosen:
            self._on_open_project(chosen)

    def _browse_dir_clicked(self) -> None:
        initial = self._new_dir_var.get().strip() or "D:\\"
        if not Path(initial).is_dir():
            initial = "D:\\" if Path("D:\\").exists() else str(Path.home())
        chosen = filedialog.askdirectory(title="Select Project Save Location", initialdir=initial)
        if chosen:
            self._new_dir_var.set(chosen)

    def _update_preview(self) -> None:
        name = self._new_name_var.get().strip()
        folder = self._new_dir_var.get().strip()
        if not name:
            self._new_preview_var.set("Project file: <folder>\\<project_name>.duckdb")
            return
        safe_name = name[:-7] if name.lower().endswith(".duckdb") else name
        safe_name = "".join(c for c in safe_name if c not in r'<>:"/\|?*').strip()
        if folder and safe_name:
            self._new_preview_var.set(f"Will create: {Path(folder) / (safe_name + '.duckdb')}")
        else:
            self._new_preview_var.set("")

    def _create_clicked(self) -> None:
        raw_name = self._new_name_var.get().strip()
        folder = self._new_dir_var.get().strip()
        if not raw_name:
            self._error_lbl.configure(text="Enter a project name.")
            return
        if not folder:
            self._error_lbl.configure(text="Choose a save location.")
            return
        safe_name = raw_name[:-7] if raw_name.lower().endswith(".duckdb") else raw_name
        safe_name = "".join(c for c in safe_name if c not in r'<>:"/\|?*').strip()
        if not safe_name:
            self._error_lbl.configure(text="Project name contains only invalid characters.")
            return
        target = Path(folder) / f"{safe_name}.duckdb"
        if target.exists():
            if not messagebox.askyesno("Project Exists", f"{target}\nalready exists. Open it instead?"):
                return
            self._on_open_project(str(target))
            return

        self._error_lbl.configure(text="")
        proj = ProjectDocument(name=safe_name, path=target)
        try:
            save_project(proj, target)
        except Exception as exc:
            self._error_lbl.configure(text=f"Could not save: {exc}")
            return

        state = self._get_state()
        state["last_project_path"] = str(target.resolve())
        state["last_save_dir"] = str(target.parent.resolve())
        self._save_state(state)
        self._on_project_created(proj)
