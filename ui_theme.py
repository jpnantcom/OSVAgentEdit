from __future__ import annotations

from datetime import datetime
from io import BytesIO
from pathlib import Path
import re
import subprocess
import tkinter as tk
from tkinter import ttk
from typing import Callable

from PIL import Image, ImageDraw, ImageTk

from contact_card import find_ffmpeg


# Material 3 Dark Color Tokens (harmonized with contact_sheet_view.py)
M3 = {
    # Surfaces (tonal elevation from darkest to lightest)
    "bg": "#0f1117",
    "surface": "#12141a",
    "surface_low": "#161a23",
    "surface_container": "#1b1f29",
    "surface_high": "#232836",
    "surface_highest": "#2c3344",
    # Hairlines / borders
    "outline": "#384155",
    "outline_variant": "#262d3d",
    # Typography
    "on_surface": "#f0f4fa",
    "on_surface_muted": "#9aa8bc",
    "on_surface_dim": "#6b7890",
    # Primary Accent (Google / Material 3 Blue)
    "primary": "#8ab4f8",
    "primary_hover": "#a8c7fa",
    "on_primary": "#0c1f3d",
    "primary_container": "#1e3a5f",
    "on_primary_container": "#d2e3fc",
    # Semantic states
    "success": "#81c995",
    "success_container": "#183324",
    "warning": "#fdd663",
    "warning_container": "#362b10",
    "error": "#f28b82",
    "error_container": "#3b1b1d",
    "playhead": "#ff5c5c",
    "scrim": "#0b0d12",
}

FONT_FAMILY = "Segoe UI"
MONO_FAMILY = "Consolas"

FONTS = {
    "display": (FONT_FAMILY, 22, "bold"),
    "headline": (FONT_FAMILY, 15, "bold"),
    "title": (FONT_FAMILY, 11, "bold"),
    "title_sm": (FONT_FAMILY, 10, "bold"),
    "body": (FONT_FAMILY, 9),
    "body_bold": (FONT_FAMILY, 9, "bold"),
    "label": (FONT_FAMILY, 8, "bold"),
    "caption": (FONT_FAMILY, 8),
    "mono": (MONO_FAMILY, 9),
    "mono_sm": (MONO_FAMILY, 8),
}

# Distinct muted Material-toned palettes for EDL segments on the single-track timeline
TIMELINE_PALETTES = [
    ("#254b73", "#2f5d8a"),
    ("#1e564c", "#276e61"),
    ("#4f3b66", "#61497d"),
    ("#694d27", "#805e30"),
    ("#2f5438", "#3b6946"),
    ("#633447", "#7a4158"),
]


def apply_ttk_styles(root: tk.Tk) -> None:
    """Configure flat Material 3 dark styling for any ttk widgets (scrollbars, comboboxes, treeviews)."""
    root.configure(bg=M3["bg"])
    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(
        ".",
        background=M3["surface_container"],
        foreground=M3["on_surface"],
        fieldbackground=M3["surface_high"],
        borderwidth=0,
        focuscolor=M3["primary"],
        font=FONTS["body"],
    )

    style.configure("TFrame", background=M3["surface_container"])
    style.configure("Surface.TFrame", background=M3["surface"])
    style.configure("TLabel", background=M3["surface_container"], foreground=M3["on_surface"], font=FONTS["body"])
    style.configure("Muted.TLabel", background=M3["surface_container"], foreground=M3["on_surface_muted"], font=FONTS["caption"])

    # Flat minimal scrollbar (no 3D bevel)
    style.configure(
        "M3.Vertical.TScrollbar",
        gripcount=0,
        background=M3["surface_highest"],
        darkcolor=M3["surface_highest"],
        lightcolor=M3["surface_highest"],
        troughcolor=M3["surface"],
        bordercolor=M3["surface"],
        arrowcolor=M3["surface"],
        width=8,
        relief="flat",
    )
    style.map(
        "M3.Vertical.TScrollbar",
        background=[("active", M3["outline"]), ("pressed", M3["primary"])],
    )
    style.configure(
        "M3.Horizontal.TScrollbar",
        gripcount=0,
        background=M3["surface_highest"],
        darkcolor=M3["surface_highest"],
        lightcolor=M3["surface_highest"],
        troughcolor=M3["surface"],
        bordercolor=M3["surface"],
        arrowcolor=M3["surface"],
        width=8,
        relief="flat",
    )
    style.map(
        "M3.Horizontal.TScrollbar",
        background=[("active", M3["outline"]), ("pressed", M3["primary"])],
    )
    # Also alias default Vertical.TScrollbar so ContactSheetView gets the sleek flat bar automatically
    style.configure(
        "Vertical.TScrollbar",
        gripcount=0,
        background=M3["surface_highest"],
        darkcolor=M3["surface_highest"],
        lightcolor=M3["surface_highest"],
        troughcolor=M3["surface"],
        bordercolor=M3["surface"],
        arrowcolor=M3["surface"],
        width=8,
        relief="flat",
    )
    style.map(
        "Vertical.TScrollbar",
        background=[("active", M3["outline"]), ("pressed", M3["primary"])],
    )

    # Flat Combobox
    style.configure(
        "M3.TCombobox",
        fieldbackground=M3["surface_high"],
        background=M3["surface_high"],
        foreground=M3["on_surface"],
        arrowcolor=M3["on_surface_muted"],
        bordercolor=M3["outline_variant"],
        lightcolor=M3["surface_high"],
        darkcolor=M3["surface_high"],
        padding=(8, 4),
        relief="flat",
    )
    style.map(
        "M3.TCombobox",
        fieldbackground=[("readonly", M3["surface_high"])],
        foreground=[("readonly", M3["on_surface"])],
        bordercolor=[("focus", M3["primary"])],
    )
    root.option_add("*TCombobox*Listbox.background", M3["surface_high"])
    root.option_add("*TCombobox*Listbox.foreground", M3["on_surface"])
    root.option_add("*TCombobox*Listbox.selectBackground", M3["primary_container"])
    root.option_add("*TCombobox*Listbox.selectForeground", M3["on_primary_container"])
    root.option_add("*TCombobox*Listbox.borderWidth", 0)

    # Flat TButton fallback (for ContactSheetView's Reload Thumbs button)
    style.configure(
        "TButton",
        background=M3["surface_high"],
        foreground=M3["on_surface"],
        borderwidth=0,
        relief="flat",
        padding=(12, 6),
        font=FONTS["label"],
    )
    style.map(
        "TButton",
        background=[("active", M3["surface_highest"]), ("disabled", M3["surface_low"])],
        foreground=[("disabled", M3["on_surface_dim"])],
    )

    # Flat Treeview
    style.configure(
        "Dark.Treeview",
        background=M3["surface_low"],
        foreground=M3["on_surface"],
        fieldbackground=M3["surface_low"],
        borderwidth=0,
        relief="flat",
        rowheight=28,
        font=FONTS["body"],
    )
    style.map(
        "Dark.Treeview",
        background=[("selected", M3["primary_container"])],
        foreground=[("selected", M3["on_primary_container"])],
    )
    style.configure(
        "Dark.Treeview.Heading",
        background=M3["surface_container"],
        foreground=M3["on_surface_muted"],
        relief="flat",
        borderwidth=0,
        font=FONTS["label"],
        padding=(8, 6),
    )


def _rounded_rect_points(x1: float, y1: float, x2: float, y2: float, r: float) -> list[float]:
    r = max(0.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    return [
        x1 + r, y1,
        x2 - r, y1,
        x2, y1,
        x2, y1 + r,
        x2, y2 - r,
        x2, y2,
        x2 - r, y2,
        x1 + r, y2,
        x1, y2,
        x1, y2 - r,
        x1, y1 + r,
        x1, y1,
    ]


class MaterialButton(tk.Canvas):
    """Flat Material 3 pill button rendered on a Canvas for crisp rounded corners."""

    def __init__(
        self,
        parent: tk.Widget,
        text: str,
        command: Callable[[], None] | None = None,
        variant: str = "tonal",  # filled | tonal | outlined | text | danger
        height: int = 34,
        padx: int = 16,
        radius: int | None = None,
        font: tuple | None = None,
        bg: str | None = None,
        width: int | None = None,
    ) -> None:
        self._text = text
        self._command = command
        self._variant = variant
        self._btn_h = height
        self._padx = padx
        self._radius = radius if radius is not None else height // 2
        self._font = font or FONTS["label"]
        self._enabled = True
        self._hovered = False
        self._pressed = False
        self._fixed_width = width

        parent_bg = bg
        if parent_bg is None:
            try:
                parent_bg = str(parent.cget("bg"))
            except tk.TclError:
                parent_bg = M3["surface_container"]
        self._parent_bg = parent_bg

        super().__init__(
            parent,
            height=height,
            bg=parent_bg,
            highlightthickness=0,
            bd=0,
            cursor="hand2",
        )
        self._measure_and_resize()
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<ButtonRelease-1>", self._on_release)
        self._redraw()

    def _measure_and_resize(self) -> None:
        if self._fixed_width is not None:
            w = self._fixed_width
        else:
            tmp = self.create_text(0, 0, text=self._text, font=self._font)
            bbox = self.bbox(tmp)
            self.delete(tmp)
            tw = (bbox[2] - bbox[0]) if bbox else len(self._text) * 7
            w = max(self._btn_h, tw + self._padx * 2)
        self.configure(width=w, height=self._btn_h)

    def _palette(self) -> tuple[str, str, str]:
        if not self._enabled:
            if self._variant in ("text", "outlined"):
                return ("", M3["outline_variant"] if self._variant == "outlined" else "", M3["on_surface_dim"])
            return (M3["surface_high"], "", M3["on_surface_dim"])

        v = self._variant
        if v == "filled":
            fill = "#6ea0ee" if self._pressed else (M3["primary_hover"] if self._hovered else M3["primary"])
            return (fill, "", M3["on_primary"])
        if v == "danger":
            fill = "#4c2225" if self._pressed else ("#431e21" if self._hovered else M3["error_container"])
            return (fill, "", M3["error"])
        if v == "outlined":
            fill = M3["surface_high"] if self._pressed else (M3["surface_low"] if self._hovered else "")
            border = M3["primary"] if self._hovered else M3["outline"]
            return (fill, border, M3["primary"] if self._hovered else M3["on_surface"])
        if v == "text":
            fill = M3["primary_container"] if self._pressed else (M3["surface_high"] if self._hovered else "")
            return (fill, "", M3["primary"])
        # tonal default
        fill = M3["surface_highest"] if self._pressed else ("#32394c" if self._hovered else M3["surface_high"])
        return (fill, M3["outline_variant"], M3["on_surface"])

    def _redraw(self) -> None:
        self.delete("all")
        w = max(2, int(self.cget("width")))
        h = self._btn_h
        fill, border, fg = self._palette()
        pts = _rounded_rect_points(1, 1, w - 1, h - 1, self._radius)
        if fill or border:
            self.create_polygon(pts, smooth=True, fill=fill, outline=border, width=1 if border else 0)
        self.create_text(w / 2, h / 2, text=self._text, fill=fg, font=self._font)

    def set_text(self, text: str) -> None:
        self._text = text
        self._measure_and_resize()
        self._redraw()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.configure(cursor="hand2" if self._enabled else "arrow")
        self._hovered = False
        self._pressed = False
        self._redraw()

    def set_variant(self, variant: str) -> None:
        self._variant = variant
        self._redraw()

    def _on_enter(self, _e: tk.Event) -> None:
        if self._enabled:
            self._hovered = True
            self._redraw()

    def _on_leave(self, _e: tk.Event) -> None:
        self._hovered = False
        self._pressed = False
        self._redraw()

    def _on_press(self, _e: tk.Event) -> None:
        if self._enabled:
            self._pressed = True
            self._redraw()

    def _on_release(self, event: tk.Event) -> None:
        was_pressed = self._pressed
        self._pressed = False
        if not self._enabled:
            return
        w = int(self.cget("width"))
        inside = 0 <= event.x <= w and 0 <= event.y <= self._btn_h
        self._redraw()
        if was_pressed and inside and self._command:
            self._command()


class MaterialProgressBar(tk.Canvas):
    """Thin flat Material 3 linear progress indicator."""

    def __init__(self, parent: tk.Widget, height: int = 4, bg: str | None = None, fill_color: str | None = None) -> None:
        parent_bg = bg or M3["surface_container"]
        super().__init__(parent, height=height, bg=parent_bg, highlightthickness=0, bd=0)
        self._height = height
        self._fill_color = fill_color or M3["primary"]
        self._value = 0.0  # 0..1
        self.bind("<Configure>", lambda _e: self._redraw())

    def set_progress(self, fraction: float, color: str | None = None) -> None:
        self._value = max(0.0, min(1.0, float(fraction)))
        if color:
            self._fill_color = color
        self._redraw()

    def _redraw(self) -> None:
        self.delete("all")
        w = max(2, self.winfo_width())
        h = self._height
        r = h / 2.0
        self.create_polygon(_rounded_rect_points(0, 0, w, h, r), smooth=True, fill=M3["surface_highest"], outline="")
        if self._value > 0.005:
            fw = max(h, w * self._value)
            self.create_polygon(_rounded_rect_points(0, 0, fw, h, r), smooth=True, fill=self._fill_color, outline="")


class MaterialSegmentedBar(tk.Frame):
    """Material 3 underlined tab switcher (replaces clunky ttk.Notebook tabs)."""

    def __init__(
        self,
        parent: tk.Widget,
        tabs: list[tuple[str, str]],
        on_change: Callable[[str], None],
        bg: str | None = None,
    ) -> None:
        self._bg = bg or M3["surface_container"]
        super().__init__(parent, bg=self._bg)
        self._tabs = tabs
        self._on_change = on_change
        self._active = tabs[0][0] if tabs else ""
        self._items: dict[str, tuple[tk.Label, tk.Frame]] = {}
        self._build()

    def _build(self) -> None:
        for key, label in self._tabs:
            col = tk.Frame(self, bg=self._bg, cursor="hand2")
            col.pack(side=tk.LEFT, padx=(0, 6))
            lbl = tk.Label(
                col,
                text=label,
                bg=self._bg,
                fg=M3["on_surface_muted"],
                font=FONTS["label"],
                padx=12,
                pady=8,
                cursor="hand2",
            )
            lbl.pack(side=tk.TOP)
            ind = tk.Frame(col, bg=self._bg, height=2)
            ind.pack(side=tk.BOTTOM, fill=tk.X, padx=6)
            lbl.bind("<Button-1>", lambda _e, k=key: self.select(k, notify=True))
            col.bind("<Button-1>", lambda _e, k=key: self.select(k, notify=True))
            self._items[key] = (lbl, ind)
        self._refresh()

    def select(self, key: str, notify: bool = False) -> None:
        if key not in self._items:
            return
        changed = key != self._active
        self._active = key
        self._refresh()
        if notify and changed:
            self._on_change(key)

    def _refresh(self) -> None:
        for key, (lbl, ind) in self._items.items():
            if key == self._active:
                lbl.configure(fg=M3["primary"])
                ind.configure(bg=M3["primary"])
            else:
                lbl.configure(fg=M3["on_surface_muted"])
                ind.configure(bg=self._bg)


def make_hairline(parent: tk.Widget, orient: str = "h", bg: str | None = None) -> tk.Frame:
    color = bg or M3["outline_variant"]
    if orient == "h":
        return tk.Frame(parent, bg=color, height=1)
    return tk.Frame(parent, bg=color, width=1)


def parse_clip_datetime(file_path: str | Path) -> tuple[str, str]:
    """Return compact (date_label, time_label) like ('Dec 7', '12.00')."""
    p = Path(file_path)
    m = re.search(r"CAM_(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", p.stem)
    dt: datetime | None = None
    if m:
        try:
            y, mo, d, hh, mm, ss = (int(x) for x in m.groups())
            dt = datetime(y, mo, d, hh, mm, ss)
        except ValueError:
            dt = None
    if dt is None:
        try:
            dt = datetime.fromtimestamp(p.stat().st_mtime)
        except OSError:
            return ("Unknown", p.stem[:12])
    return (f"{dt.strftime('%b')} {dt.day}", f"{dt.hour:02d}.{dt.minute:02d}")


def make_placeholder_thumb(width: int, height: int, label: str = "360") -> Image.Image:
    im = Image.new("RGB", (width, height), (22, 26, 35))
    draw = ImageDraw.Draw(im)
    draw.rectangle((1, 1, width - 2, height - 2), outline=(43, 49, 64), width=1)
    cx, cy = width // 2, height // 2
    draw.ellipse((cx - 16, cy - 16, cx + 16, cy + 16), outline=(107, 120, 144), width=2)
    draw.text((cx, cy), label, fill=(154, 168, 188), anchor="mm")
    return im


def find_existing_clip_thumb(source_path: Path, working_folder: Path | None = None) -> Path | None:
    """Look for any existing contact sheet thumbnail for this clip without modifying footage."""
    stem = source_path.stem
    search_dirs: list[Path] = []
    if working_folder is not None:
        search_dirs.append(working_folder / "ContactSheets" / "thumbnail")
    search_dirs.extend([
        source_path.parent.parent / "ContactSheets" / "thumbnail",
        source_path.parent / "ContactSheets" / "thumbnail",
        source_path.parent / "thumbnail",
    ])
    seen: set[str] = set()
    for d in search_dirs:
        key = str(d).lower()
        if key in seen or not d.is_dir():
            continue
        seen.add(key)
        # Prefer yaw180 or yaw0 first, otherwise any match
        for suffix in ("_yaw180.jpg", "_yaw0.jpg", ".jpg"):
            matches = sorted(d.glob(f"{stem}_*{suffix}"))
            if matches:
                return matches[0]
        any_matches = sorted(d.glob(f"{stem}_*.jpg"))
        if any_matches:
            return any_matches[0]
    return None


def extract_clip_thumbnail(
    source_path: str | Path,
    width: int = 320,
    height: int = 180,
    working_folder: Path | None = None,
    cache_dir: Path | None = None,
    dll_path: str | None = None,
) -> Image.Image:
    """Return a 16:9 PIL Image thumbnail for a source clip (existing thumb -> cache -> osvpy -> ffmpeg)."""
    src = Path(source_path)

    # 1. Existing contact sheet thumbnail
    existing = find_existing_clip_thumb(src, working_folder)
    if existing is not None:
        try:
            with Image.open(existing) as im:
                return _fit_cover(im.convert("RGB"), width, height)
        except Exception:
            pass

    # 2. Project-scoped cache thumbnail, with the app cache as an unsaved-project fallback.
    cached_file = (cache_dir / f"{src.stem}.jpg") if cache_dir else None
    if cached_file and cached_file.is_file():
        try:
            with Image.open(cached_file) as im:
                return _fit_cover(im.convert("RGB"), width, height)
        except Exception:
            pass

    # 3. Try .LRF proxy or source via osvpy (OsvClip for .OSV, OsvVideoClip for flat video)
    proxy = src.with_suffix(".LRF")
    media = proxy if proxy.is_file() else src
    img: Image.Image | None = None
    if dll_path and Path(dll_path).is_file():
        dll_p = Path(dll_path)
        if src.suffix.lower() == ".osv":
            try:
                from osvpy import OsvClip
                with OsvClip(str(media), color="709", stab="horizon", device="auto", dll_path=dll_p) as clip:
                    raw = clip.render_image(0, width=width, height=height, yaw=180.0, pitch=0.0, roll=0.0, fov=105.0)
                    if raw is not None:
                        img = raw.convert("RGB")
            except Exception:
                img = None
        else:
            try:
                from osvpy import OsvVideoClip
                with OsvVideoClip(str(media), dll_path=dll_p) as vclip:
                    fps = float(getattr(vclip.info, "fps", 30.0) or 30.0)
                    frame_count = int(getattr(vclip.info, "frame_count", 1) or 1)
                    fidx = min(max(0, int(round(fps))), max(0, frame_count - 1))
                    raw = vclip.read_image(fidx, width=width, height=height)
                    if raw is not None:
                        img = raw.convert("RGB")
            except Exception:
                img = None

    # 4. Fallback to ffmpeg frame grab
    if img is None:
        ff = find_ffmpeg()
        if ff:
            try:
                res = subprocess.run(
                    [
                        ff,
                        "-hide_banner",
                        "-nostdin",
                        "-ss", "1.0",
                        "-i", str(media),
                        "-frames:v", "1",
                        "-vf", f"scale={width}:{height}:force_original_aspect_ratio=increase,crop={width}:{height}",
                        "-f", "image2pipe",
                        "-vcodec", "mjpeg",
                        "-q:v", "4",
                        "pipe:1",
                    ],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=15,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                if res.returncode == 0 and res.stdout:
                    img = Image.open(BytesIO(res.stdout)).convert("RGB")
            except Exception:
                img = None

    if img is None:
        return make_placeholder_thumb(width, height, "360" if src.suffix.lower() == ".osv" else src.suffix.upper().lstrip("."))

    img = _fit_cover(img, width, height)
    if cached_file is not None:
        try:
            cached_file.parent.mkdir(parents=True, exist_ok=True)
            img.save(cached_file, "JPEG", quality=85)
        except Exception:
            pass
    return img


def _fit_cover(im: Image.Image, target_w: int, target_h: int) -> Image.Image:
    iw, ih = im.size
    if iw <= 0 or ih <= 0:
        return im.resize((target_w, target_h))
    scale = max(target_w / iw, target_h / ih)
    nw = max(target_w, int(round(iw * scale)))
    nh = max(target_h, int(round(ih * scale)))
    resized = im.resize((nw, nh), Image.Resampling.BILINEAR)
    left = (nw - target_w) // 2
    top = (nh - target_h) // 2
    return resized.crop((left, top, left + target_w, top + target_h))
