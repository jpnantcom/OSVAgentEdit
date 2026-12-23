"""Zero-dependency Bootstrap 5 icon renderer for Tkinter using Pillow.

Official Bootstrap 5 SVG assets live under ``assets/icons/`` (MIT License,
https://github.com/twbs/icons). Icons are rasterized from their exact 16x16
geometry at 4x supersampling for crisp anti-aliased Tkinter PhotoImages.
"""
from __future__ import annotations

import tkinter as tk
from typing import Any

from PIL import Image, ImageColor, ImageDraw, ImageTk

_SCALE = 4


def _draw_rounded_stroke(
    draw: ImageDraw.ImageDraw,
    pts: list[tuple[float, float]],
    rgba: tuple[int, int, int, int],
    width: float,
) -> None:
    """Draw a polyline with round caps and round joins (matches Bootstrap 5 SVG look)."""
    r = width / 2.0
    for i in range(len(pts) - 1):
        draw.line([pts[i], pts[i + 1]], fill=rgba, width=max(1, round(width)))
    for x, y in pts:
        draw.ellipse([x - r, y - r, x + r, y + r], fill=rgba)


def render_bootstrap_icon(name: str, size: int = 14, color: str = "#e2e2e6") -> Image.Image:
    """Render a Bootstrap 5 icon to an RGBA Pillow Image of ``size x size``."""
    big = max(16, int(size) * _SCALE)
    s = big / 16.0
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    rgb = ImageColor.getrgb(color)
    rgba = (rgb[0], rgb[1], rgb[2], 255)
    stroke_w = max(1.0, 1.35 * s)

    if name == "chevron-left":
        # Official bi-chevron-left (viewBox 0 0 16 16)
        _draw_rounded_stroke(draw, [(11.0 * s, 2.0 * s), (5.0 * s, 8.0 * s), (11.0 * s, 14.0 * s)], rgba, stroke_w)
    elif name == "chevron-right":
        # Official bi-chevron-right (viewBox 0 0 16 16)
        _draw_rounded_stroke(draw, [(5.0 * s, 2.0 * s), (11.0 * s, 8.0 * s), (5.0 * s, 14.0 * s)], rgba, stroke_w)
    elif name == "x-lg":
        # Official bi-x-lg (viewBox 0 0 16 16)
        _draw_rounded_stroke(draw, [(2.5 * s, 2.5 * s), (13.5 * s, 13.5 * s)], rgba, stroke_w)
        _draw_rounded_stroke(draw, [(13.5 * s, 2.5 * s), (2.5 * s, 13.5 * s)], rgba, stroke_w)
    elif name == "plus-lg":
        # Official bi-plus-lg (viewBox 0 0 16 16)
        _draw_rounded_stroke(draw, [(8.0 * s, 2.0 * s), (8.0 * s, 14.0 * s)], rgba, stroke_w)
        _draw_rounded_stroke(draw, [(2.0 * s, 8.0 * s), (14.0 * s, 8.0 * s)], rgba, stroke_w)
    elif name == "globe":
        # Minimal 360° sphere icon: outer circle + single vertical meridian ellipse + equator
        pad = 1.6 * s
        gw = max(1, round(1.25 * s))
        draw.ellipse([pad, pad, 16.0 * s - pad, 16.0 * s - pad], outline=rgba, width=gw)
        draw.ellipse([5.0 * s, pad, 11.0 * s, 16.0 * s - pad], outline=rgba, width=gw)
        draw.line([(pad, 8.0 * s), (16.0 * s - pad, 8.0 * s)], fill=rgba, width=gw)
    else:
        raise ValueError(f"Unsupported Bootstrap icon: {name!r}")

    return img.resize((size, size), Image.Resampling.LANCZOS)


class BootstrapIconCache:
    """Per-widget PhotoImage cache for rendered Bootstrap 5 icons."""

    def __init__(self, master: tk.Misc) -> None:
        self._master = master
        self._cache: dict[tuple[str, int, str], ImageTk.PhotoImage] = {}

    def get(self, name: str, size: int = 14, color: str = "#e2e2e6") -> ImageTk.PhotoImage:
        key = (name, int(size), str(color).lower())
        photo = self._cache.get(key)
        if photo is None:
            img = render_bootstrap_icon(name, size=key[1], color=key[2])
            photo = ImageTk.PhotoImage(img, master=self._master)
            self._cache[key] = photo
        return photo

    def clear(self) -> None:
        self._cache.clear()
