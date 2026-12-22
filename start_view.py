from __future__ import annotations

import ctypes
from pathlib import Path
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from typing import Callable

from llm_service import DEFAULT_OLLAMA_BASE_URL, list_ollama_models
from project_store import (
    ProjectDocument,
    read_project_summary,
    save_project,
    update_project_llm_settings,
)
from ui_theme import FONTS, M3, MaterialButton

_DRIVE_REMOVABLE = 2
_DRIVE_CDROM = 5


def _scan_footage_counts(folder_path: str) -> tuple[int, int]:
    """Return (osv_count, mp4_count) recursively inside folder_path."""
    raw = str(folder_path or "").strip()
    if not raw:
        return (0, 0)
    root = Path(raw)
    if not root.is_dir():
        return (0, 0)
    osv_count = 0
    mp4_count = 0
    try:
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            ext = p.suffix.lower()
            if ext == ".osv":
                osv_count += 1
            elif ext == ".mp4":
                mp4_count += 1
    except OSError:
        return (osv_count, mp4_count)
    return (osv_count, mp4_count)


def _check_disallowed_duckdb_path(folder_path: str) -> str | None:
    """Return an error message if folder_path is on a removable drive or connected camera."""
    raw = str(folder_path or "").strip()
    if not raw:
        return "Choose a save location."
    if raw.startswith("::{") or "\\\\?\\usb" in raw.lower():
        return "Cannot save .duckdb on a connected camera or removable device."
    if sys.platform == "win32":
        try:
            resolved = Path(raw).resolve()
        except OSError:
            resolved = Path(raw)
        drive = resolved.drive
        if not drive:
            return "Cannot save .duckdb on a connected camera or virtual shell path."
        if not drive.startswith("\\\\"):
            root_path = drive.rstrip("\\/") + "\\"
            try:
                drive_type = ctypes.windll.kernel32.GetDriveTypeW(root_path)
            except Exception:
                drive_type = 0
            if drive_type == _DRIVE_REMOVABLE:
                return f"Cannot save .duckdb on removable drive ({drive}) or connected camera."
            if drive_type == _DRIVE_CDROM:
                return f"Cannot save .duckdb on optical/read-only drive ({drive})."
    return None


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
        self._ollama_loading = False
        self._show_key = False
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
        ).pack(anchor=tk.W, pady=(2, 16))

        # Card A: Continue Last Project
        last_card = tk.Frame(
            center,
            bg=M3["surface_container"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=22,
            pady=14,
        )
        last_card.pack(fill=tk.X, pady=(0, 12))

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
        self._last_name_lbl.pack(anchor=tk.W, pady=(6, 2))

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
        self._last_path_lbl.pack(anchor=tk.W, pady=(0, 10))

        last_btns = tk.Frame(last_card, bg=M3["surface_container"])
        last_btns.pack(fill=tk.X)
        self._open_last_btn = MaterialButton(
            last_btns,
            text="Open Last Project",
            variant="filled",
            height=36,
            padx=22,
            bg=M3["surface_container"],
            command=self._open_last_clicked,
        )
        self._open_last_btn.pack(side=tk.LEFT, padx=(0, 10))
        MaterialButton(
            last_btns,
            text="Browse Existing Project…",
            variant="outlined",
            height=36,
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
            padx=22,
            pady=14,
        )
        create_card.pack(fill=tk.X)

        tk.Label(
            create_card,
            text="CREATE NEW PROJECT",
            bg=M3["surface_container"],
            fg=M3["primary"],
            font=FONTS["label"],
        ).pack(anchor=tk.W, pady=(0, 8))

        tk.Label(
            create_card,
            text="Project name",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 3))

        state = self._get_state()
        default_dir = state.get("last_save_dir") or str(Path("D:\\") if Path("D:\\").exists() else Path.home())

        self._new_name_var = tk.StringVar(value="")
        self._new_footage_dir_var = tk.StringVar(value="")
        self._new_dir_var = tk.StringVar(value=default_dir)
        self._new_preview_var = tk.StringVar(value="")
        self._save_dir_overridden = False
        self._footage_valid = False
        self._save_dir_valid = False

        name_wrap = tk.Frame(
            create_card,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=12,
            pady=6,
        )
        name_wrap.pack(fill=tk.X, pady=(0, 8))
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
            text="Footage folder (must contain .OSV or .MP4 files)",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 3))

        footage_row = tk.Frame(create_card, bg=M3["surface_container"])
        footage_row.pack(fill=tk.X, pady=(0, 2))
        footage_wrap = tk.Frame(
            footage_row,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=12,
            pady=6,
        )
        footage_wrap.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        tk.Entry(
            footage_wrap,
            textvariable=self._new_footage_dir_var,
            bg=M3["surface_high"],
            fg=M3["on_surface"],
            insertbackground=M3["primary"],
            relief=tk.FLAT,
            bd=0,
            font=FONTS["mono_sm"],
        ).pack(fill=tk.X)
        MaterialButton(
            footage_row,
            text="Browse…",
            variant="tonal",
            height=34,
            padx=16,
            bg=M3["surface_container"],
            command=self._browse_footage_dir_clicked,
        ).pack(side=tk.RIGHT)

        self._footage_status_lbl = tk.Label(
            create_card,
            text="Select a folder containing .OSV or .MP4 footage.",
            bg=M3["surface_container"],
            fg=M3["on_surface_dim"],
            font=FONTS["caption"],
            anchor=tk.W,
        )
        self._footage_status_lbl.pack(anchor=tk.W, pady=(0, 8))

        tk.Label(
            create_card,
            text="Save location (.duckdb folder — local fixed drive only)",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 3))

        dir_row = tk.Frame(create_card, bg=M3["surface_container"])
        dir_row.pack(fill=tk.X, pady=(0, 4))

        dir_wrap = tk.Frame(
            dir_row,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=12,
            pady=6,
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
            height=34,
            padx=16,
            bg=M3["surface_container"],
            command=self._browse_dir_clicked,
        ).pack(side=tk.RIGHT)

        self._new_preview_lbl = tk.Label(
            create_card,
            textvariable=self._new_preview_var,
            bg=M3["surface_container"],
            fg=M3["on_surface_dim"],
            font=FONTS["mono_sm"],
            anchor=tk.W,
        )
        self._new_preview_lbl.pack(anchor=tk.W, pady=(0, 10))

        act_row = tk.Frame(create_card, bg=M3["surface_container"])
        act_row.pack(fill=tk.X)
        self._create_btn = MaterialButton(
            act_row,
            text="Create New Project",
            variant="filled",
            height=36,
            padx=24,
            bg=M3["surface_container"],
            command=self._create_clicked,
        )
        self._create_btn.pack(side=tk.LEFT)
        self._error_lbl = tk.Label(
            act_row,
            text="",
            bg=M3["surface_container"],
            fg=M3["error"],
            font=FONTS["caption"],
            anchor=tk.W,
        )
        self._error_lbl.pack(side=tk.LEFT, padx=(14, 0))

        self._new_name_var.trace_add("write", lambda *_: self._update_preview())
        self._new_footage_dir_var.trace_add("write", lambda *_: self._on_footage_dir_changed())
        self._new_dir_var.trace_add("write", lambda *_: self._update_preview())
        self._on_footage_dir_changed()
        self._update_preview()

        # Card C: Engine / osvpy.dll setting
        eng_card = tk.Frame(
            center,
            bg=M3["surface_container"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=20,
            pady=10,
        )
        eng_card.pack(fill=tk.X, pady=(12, 0))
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
            height=28,
            padx=14,
            bg=M3["surface_container"],
            command=self._pick_dll_clicked,
        )
        self._dll_pick_btn.pack(side=tk.RIGHT)
        self.refresh_dll_status()

        # Card D: LLM Provider (Gemini or Local Ollama — saved with project)
        llm_card = tk.Frame(
            center,
            bg=M3["surface_container"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=20,
            pady=12,
        )
        llm_card.pack(fill=tk.X, pady=(12, 0))

        llm_hdr = tk.Frame(llm_card, bg=M3["surface_container"])
        llm_hdr.pack(fill=tk.X, pady=(0, 8))
        tk.Label(
            llm_hdr,
            text="AI / LLM SERVICE (SAVED WITH PROJECT)",
            bg=M3["surface_container"],
            fg=M3["primary"],
            font=("Segoe UI", 7, "bold"),
            anchor=tk.W,
        ).pack(side=tk.LEFT)

        self._llm_provider_var = tk.StringVar(value="gemini")
        self._gemini_key_var = tk.StringVar(value="")
        self._ollama_url_var = tk.StringVar(value=DEFAULT_OLLAMA_BASE_URL)
        self._ollama_model_var = tk.StringVar(value="")

        mode_row = tk.Frame(llm_hdr, bg=M3["surface_container"])
        mode_row.pack(side=tk.RIGHT)
        self._mode_ollama_btn = MaterialButton(
            mode_row,
            text="Ollama (Local)",
            variant="outlined",
            height=26,
            padx=12,
            bg=M3["surface_container"],
            command=lambda: self._set_llm_provider("ollama", fetch_models=True),
        )
        self._mode_ollama_btn.pack(side=tk.LEFT, padx=(0, 6))
        self._mode_gemini_btn = MaterialButton(
            mode_row,
            text="Gemini",
            variant="filled",
            height=26,
            padx=12,
            bg=M3["surface_container"],
            command=lambda: self._set_llm_provider("gemini", fetch_models=False),
        )
        self._mode_gemini_btn.pack(side=tk.LEFT)

        # Gemini config panel
        self._gemini_frame = tk.Frame(llm_card, bg=M3["surface_container"])
        tk.Label(
            self._gemini_frame,
            text="Gemini API Key",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 3))
        key_row = tk.Frame(self._gemini_frame, bg=M3["surface_container"])
        key_row.pack(fill=tk.X)
        key_wrap = tk.Frame(
            key_row,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=10,
            pady=5,
        )
        key_wrap.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self._gemini_key_entry = tk.Entry(
            key_wrap,
            textvariable=self._gemini_key_var,
            show="*",
            bg=M3["surface_high"],
            fg=M3["on_surface"],
            insertbackground=M3["primary"],
            relief=tk.FLAT,
            bd=0,
            font=FONTS["mono_sm"],
        )
        self._gemini_key_entry.pack(fill=tk.X)
        self._toggle_key_btn = MaterialButton(
            key_row,
            text="Show",
            variant="tonal",
            height=30,
            padx=12,
            bg=M3["surface_container"],
            command=self._toggle_gemini_key_visibility,
        )
        self._toggle_key_btn.pack(side=tk.RIGHT)

        # Ollama config panel
        self._ollama_frame = tk.Frame(llm_card, bg=M3["surface_container"])
        ollama_top = tk.Frame(self._ollama_frame, bg=M3["surface_container"])
        ollama_top.pack(fill=tk.X)

        url_col = tk.Frame(ollama_top, bg=M3["surface_container"])
        url_col.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 10))
        tk.Label(
            url_col,
            text="Ollama URL",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 3))
        url_wrap = tk.Frame(
            url_col,
            bg=M3["surface_high"],
            highlightthickness=1,
            highlightbackground=M3["outline_variant"],
            padx=10,
            pady=5,
        )
        url_wrap.pack(fill=tk.X)
        tk.Entry(
            url_wrap,
            textvariable=self._ollama_url_var,
            bg=M3["surface_high"],
            fg=M3["on_surface"],
            insertbackground=M3["primary"],
            relief=tk.FLAT,
            bd=0,
            font=FONTS["mono_sm"],
        ).pack(fill=tk.X)

        model_col = tk.Frame(ollama_top, bg=M3["surface_container"])
        model_col.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        tk.Label(
            model_col,
            text="Model",
            bg=M3["surface_container"],
            fg=M3["on_surface_muted"],
            font=FONTS["caption"],
        ).pack(anchor=tk.W, pady=(0, 3))
        self._ollama_model_cb = ttk.Combobox(
            model_col,
            textvariable=self._ollama_model_var,
            values=(),
            state="readonly",
            style="M3.TCombobox",
        )
        self._ollama_model_cb.pack(fill=tk.X)

        pull_col = tk.Frame(ollama_top, bg=M3["surface_container"])
        pull_col.pack(side=tk.RIGHT, anchor=tk.S)
        self._ollama_pull_btn = MaterialButton(
            pull_col,
            text="Pull Models",
            variant="tonal",
            height=30,
            padx=12,
            bg=M3["surface_container"],
            command=self._refresh_ollama_models_async,
        )
        self._ollama_pull_btn.pack()

        self._llm_status_lbl = tk.Label(
            llm_card,
            text="",
            bg=M3["surface_container"],
            fg=M3["on_surface_dim"],
            font=FONTS["caption"],
            anchor=tk.W,
            wraplength=630,
            justify=tk.LEFT,
        )
        self._llm_status_lbl.pack(anchor=tk.W, pady=(6, 0))

        self._set_llm_provider("gemini", fetch_models=False)

    def _toggle_gemini_key_visibility(self) -> None:
        self._show_key = not self._show_key
        self._gemini_key_entry.configure(show="" if self._show_key else "*")
        self._toggle_key_btn.set_text("Hide" if self._show_key else "Show")

    def _set_llm_provider(self, provider: str, *, fetch_models: bool = False) -> None:
        prov = "ollama" if (provider or "").strip().lower() == "ollama" else "gemini"
        self._llm_provider_var.set(prov)
        if prov == "ollama":
            self._mode_ollama_btn.set_variant("filled")
            self._mode_gemini_btn.set_variant("outlined")
            self._gemini_frame.pack_forget()
            self._ollama_frame.pack(fill=tk.X, before=self._llm_status_lbl)
            if fetch_models and not self._ollama_loading:
                self._refresh_ollama_models_async()
        else:
            self._mode_gemini_btn.set_variant("filled")
            self._mode_ollama_btn.set_variant("outlined")
            self._ollama_frame.pack_forget()
            self._gemini_frame.pack(fill=tk.X, before=self._llm_status_lbl)
            self._llm_status_lbl.configure(
                text="Gemini key is saved inside the project (.duckdb).",
                fg=M3["on_surface_dim"],
            )

    def _refresh_ollama_models_async(self) -> None:
        if self._ollama_loading:
            return
        url = self._ollama_url_var.get().strip() or DEFAULT_OLLAMA_BASE_URL
        self._ollama_loading = True
        self._ollama_pull_btn.set_text("Loading…")
        self._ollama_pull_btn.set_enabled(False)
        self._llm_status_lbl.configure(text=f"Fetching models from {url}…", fg=M3["primary"])

        def worker() -> None:
            models: list[str] = []
            error: str | None = None
            try:
                models = list_ollama_models(url)
            except Exception as exc:
                error = str(exc)
            self.after(0, lambda m=models, err=error: self._on_ollama_models_loaded(m, err))

        threading.Thread(target=worker, daemon=True).start()

    def _on_ollama_models_loaded(self, models: list[str], error: str | None) -> None:
        self._ollama_loading = False
        self._ollama_pull_btn.set_text("Pull Models")
        self._ollama_pull_btn.set_enabled(True)
        if error:
            self._ollama_model_cb.configure(values=())
            self._llm_status_lbl.configure(text=error, fg=M3["error"])
            return
        self._ollama_model_cb.configure(values=tuple(models))
        if not models:
            self._ollama_model_var.set("")
            self._llm_status_lbl.configure(
                text="Connected to Ollama, but no models are installed yet.",
                fg=M3["warning"],
            )
            return
        cur = self._ollama_model_var.get().strip()
        if cur not in models:
            self._ollama_model_var.set(models[0])
        self._llm_status_lbl.configure(
            text=f"Found {len(models)} Ollama model(s). Selected model is saved with the project.",
            fg=M3["success"],
        )

    def _validate_and_collect_llm_settings(self) -> dict[str, str] | None:
        prov = self._llm_provider_var.get().strip().lower()
        if prov == "gemini":
            key = self._gemini_key_var.get().strip()
            if not key:
                msg = "Enter a Gemini API Key to continue in Gemini mode."
                self._llm_status_lbl.configure(text=msg, fg=M3["error"])
                self._error_lbl.configure(text=msg)
                return None
            self._error_lbl.configure(text="")
            return {
                "provider": "gemini",
                "gemini_key": key,
                "ollama_model": self._ollama_model_var.get().strip(),
                "ollama_url": self._ollama_url_var.get().strip() or DEFAULT_OLLAMA_BASE_URL,
            }

        model = self._ollama_model_var.get().strip()
        url = self._ollama_url_var.get().strip() or DEFAULT_OLLAMA_BASE_URL
        if not model:
            msg = "Pull and select an Ollama model to continue in Ollama mode."
            self._llm_status_lbl.configure(text=msg, fg=M3["error"])
            self._error_lbl.configure(text=msg)
            return None
        self._error_lbl.configure(text="")
        return {
            "provider": "ollama",
            "gemini_key": self._gemini_key_var.get().strip(),
            "ollama_model": model,
            "ollama_url": url,
        }

    def _persist_llm_settings_to_file(self, db_path: str, cfg: dict[str, str]) -> None:
        try:
            update_project_llm_settings(
                db_path,
                provider=cfg["provider"],
                gemini_key=cfg["gemini_key"],
                ollama_model=cfg["ollama_model"],
                ollama_url=cfg["ollama_url"],
            )
        except Exception as exc:
            self._llm_status_lbl.configure(text=f"Could not save LLM settings: {exc}", fg=M3["error"])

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
            # Load saved LLM settings from the last project
            self._gemini_key_var.set(summary.get("llm_gemini_key") or "")
            self._ollama_url_var.set(summary.get("llm_ollama_url") or DEFAULT_OLLAMA_BASE_URL)
            saved_model = summary.get("llm_ollama_model") or ""
            if saved_model:
                self._ollama_model_var.set(saved_model)
                self._ollama_model_cb.configure(values=(saved_model,))
            saved_prov = summary.get("llm_provider") or "gemini"
            self._set_llm_provider(saved_prov, fetch_models=(saved_prov == "ollama"))
        else:
            self._last_project_path = ""
            self._last_name_lbl.configure(text="No recent project found")
            self._last_path_lbl.configure(text="Create a new project below or browse for an existing .duckdb file.")
            self._last_meta_lbl.configure(text="")
            self._open_last_btn.set_enabled(False)

    def _open_last_clicked(self) -> None:
        if not (self._last_project_path and Path(self._last_project_path).is_file()):
            return
        cfg = self._validate_and_collect_llm_settings()
        if cfg is None:
            return
        self._persist_llm_settings_to_file(self._last_project_path, cfg)
        self._on_open_project(self._last_project_path)

    def _browse_existing_clicked(self) -> None:
        chosen = filedialog.askopenfilename(
            title="Open DuckDB Project",
            filetypes=[("DuckDB project", "*.duckdb"), ("All files", "*.*")],
        )
        if not chosen:
            return
        cfg = self._validate_and_collect_llm_settings()
        if cfg is None:
            return
        self._persist_llm_settings_to_file(chosen, cfg)
        self._on_open_project(chosen)

    def _browse_footage_dir_clicked(self) -> None:
        initial = self._new_footage_dir_var.get().strip() or self._new_dir_var.get().strip() or "D:\\"
        if not Path(initial).is_dir():
            initial = "D:\\" if Path("D:\\").exists() else str(Path.home())
        chosen = filedialog.askdirectory(title="Select Footage Folder (.OSV / .MP4)", initialdir=initial)
        if chosen:
            self._new_footage_dir_var.set(chosen)

    def _on_footage_dir_changed(self) -> None:
        footage_dir = self._new_footage_dir_var.get().strip()
        if not footage_dir:
            self._footage_valid = False
            self._footage_status_lbl.configure(text="Select a folder containing .OSV or .MP4 footage.", fg=M3["on_surface_dim"])
            self._update_preview()
            return
        if not Path(footage_dir).is_dir():
            self._footage_valid = False
            self._footage_status_lbl.configure(text="Folder does not exist.", fg=M3["error"])
            self._update_preview()
            return
        osv_count, mp4_count = _scan_footage_counts(footage_dir)
        if osv_count + mp4_count == 0:
            self._footage_valid = False
            self._footage_status_lbl.configure(text="No .OSV or .MP4 files found in this folder.", fg=M3["error"])
        else:
            self._footage_valid = True
            self._footage_status_lbl.configure(
                text=f"Found {osv_count} .OSV and {mp4_count} .MP4 file(s).",
                fg=M3["success"],
            )
            if not self._save_dir_overridden:
                self._new_dir_var.set(footage_dir)
        self._update_preview()

    def _browse_dir_clicked(self) -> None:
        initial = self._new_dir_var.get().strip() or "D:\\"
        if not Path(initial).is_dir():
            initial = "D:\\" if Path("D:\\").exists() else str(Path.home())
        chosen = filedialog.askdirectory(title="Select Project Save Location (Local Fixed Drive)", initialdir=initial)
        if not chosen:
            return
        disallowed = _check_disallowed_duckdb_path(chosen)
        if disallowed:
            messagebox.showwarning("Invalid Save Location", disallowed)
            self._error_lbl.configure(text=disallowed)
            return
        self._save_dir_overridden = True
        self._new_dir_var.set(chosen)
        self._error_lbl.configure(text="")

    def _update_preview(self) -> None:
        name = self._new_name_var.get().strip()
        folder = self._new_dir_var.get().strip()
        disallowed = _check_disallowed_duckdb_path(folder)
        self._save_dir_valid = disallowed is None
        if disallowed:
            self._new_preview_var.set(disallowed)
            self._new_preview_lbl.configure(fg=M3["error"])
        elif not name:
            self._new_preview_var.set("Project file: <folder>\\<project_name>.duckdb")
            self._new_preview_lbl.configure(fg=M3["on_surface_dim"])
        else:
            safe_name = name[:-7] if name.lower().endswith(".duckdb") else name
            safe_name = "".join(c for c in safe_name if c not in r'<>:"/\|?*').strip()
            if folder and safe_name:
                self._new_preview_var.set(f"Will create: {Path(folder) / (safe_name + '.duckdb')}")
            else:
                self._new_preview_var.set("")
            self._new_preview_lbl.configure(fg=M3["on_surface_dim"])
        if hasattr(self, "_create_btn"):
            self._create_btn.set_enabled(self._footage_valid and self._save_dir_valid)

    def _create_clicked(self) -> None:
        raw_name = self._new_name_var.get().strip()
        footage_folder = self._new_footage_dir_var.get().strip()
        folder = self._new_dir_var.get().strip()
        if not raw_name:
            self._error_lbl.configure(text="Enter a project name.")
            return
        if not footage_folder or not Path(footage_folder).is_dir():
            self._error_lbl.configure(text="Select a valid footage folder containing .OSV or .MP4 files.")
            return
        osv_count, mp4_count = _scan_footage_counts(footage_folder)
        if osv_count + mp4_count == 0:
            self._error_lbl.configure(text="Selected footage folder contains no .OSV or .MP4 files.")
            return
        disallowed = _check_disallowed_duckdb_path(folder)
        if disallowed:
            self._error_lbl.configure(text=disallowed)
            return
        safe_name = raw_name[:-7] if raw_name.lower().endswith(".duckdb") else raw_name
        safe_name = "".join(c for c in safe_name if c not in r'<>:"/\|?*').strip()
        if not safe_name:
            self._error_lbl.configure(text="Project name contains only invalid characters.")
            return
        cfg = self._validate_and_collect_llm_settings()
        if cfg is None:
            return
        target = Path(folder) / f"{safe_name}.duckdb"
        if target.exists():
            if not messagebox.askyesno("Project Exists", f"{target}\nalready exists. Open it instead?"):
                return
            self._persist_llm_settings_to_file(str(target), cfg)
            self._on_open_project(str(target))
            return

        self._error_lbl.configure(text="")
        proj = ProjectDocument(
            name=safe_name,
            path=target,
            working_folder=str(Path(footage_folder).resolve()),
            llm_provider=cfg["provider"],
            llm_gemini_key=cfg["gemini_key"],
            llm_ollama_model=cfg["ollama_model"],
            llm_ollama_url=cfg["ollama_url"],
        )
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
