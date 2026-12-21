from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import sys
import threading
import time
from typing import Callable

from PIL import Image

from osvpy import OsvClip, OsvVideoClip, find_osvpy_dll


CONFIG_PATH = Path.home() / ".osv_agent_edit.json"


def load_config() -> dict:
    if CONFIG_PATH.is_file():
        try:
            return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        except Exception:
            return {}
    return {}


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass


def discover_osvpy_dll() -> str | None:
    cfg = load_config()
    saved = cfg.get("osvpy_dll_path")
    if saved and Path(saved).is_file():
        return str(Path(saved).resolve())
    try:
        return str(find_osvpy_dll())
    except FileNotFoundError:
        return None


def _parse_size(size: str) -> tuple[int, int]:
    try:
        w_s, h_s = size.lower().split("x", 1)
        w, h = int(w_s), int(h_s)
        if w > 0 and h > 0:
            return w, h
    except Exception:
        pass
    return 640, 360


@dataclass(frozen=True)
class RenderRequest:
    request_id: int
    source_path: str
    frame_index: int
    yaw: float
    pitch: float
    roll: float
    fov: float
    stab: str
    size: str = "640x360"
    color: str = "709"
    device: str = "auto"
    purpose: str = "interactive"
    use_proxy: bool = False

    def cache_key(self) -> str:
        raw = (
            f"{self.source_path}|{self.frame_index}|{self.yaw:.1f}|{self.pitch:.1f}|"
            f"{self.roll:.1f}|{self.fov:.1f}|{self.stab}|{self.size}|{self.color}|"
            f"{self.device}|{int(self.use_proxy)}"
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class RenderResult:
    request_id: int
    image: Image.Image | None
    elapsed_ms: float
    cache_hit: bool
    error: str | None = None
    backend: str = ""


class OpenOSVRenderer:
    """Latest-wins in-process OpenOSV renderer via osvpy.dll (no CLI fallback)."""

    def __init__(
        self,
        dll_path: str | None = None,
        on_result: Callable[[RenderResult], None] | None = None,
        max_cache_items: int = 120,
    ) -> None:
        self.dll_path = dll_path or discover_osvpy_dll()
        self.on_result = on_result
        self.max_cache_items = max_cache_items
        self._cache: OrderedDict[str, Image.Image] = OrderedDict()

        self._lock = threading.Lock()
        self._render_lock = threading.Lock()
        self._event = threading.Event()
        self._pending: RenderRequest | None = None
        self._clip: OsvClip | None = None
        self._clip_key: tuple[str, str, str, str] | None = None
        self._video_clip: OsvVideoClip | None = None
        self._video_clip_key: str | None = None
        self._stop = False
        self._worker = threading.Thread(target=self._run_loop, daemon=True)
        self._worker.start()

    def set_dll_path(self, path: str) -> None:
        with self._render_lock:
            with self._lock:
                self._close_clip_locked()
                self.dll_path = path
        cfg = load_config()
        cfg["osvpy_dll_path"] = path
        save_config(cfg)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()

    def submit(self, req: RenderRequest) -> RenderResult | None:
        t0 = time.perf_counter()
        key = req.cache_key()
        with self._lock:
            cached = self._cache.get(key)
            if cached is not None:
                self._cache.move_to_end(key)
                elapsed = (time.perf_counter() - t0) * 1000.0
                return RenderResult(req.request_id, cached, elapsed, True, backend="cache")
            self._pending = req
            self._event.set()
        return None

    def cancel_pending(self) -> None:
        with self._lock:
            self._pending = None

    def prewarm(self, req: RenderRequest) -> RenderResult:
        """Open the native clip handle and render one warmup frame synchronously."""
        return self.render_sync(req, use_cache=True)

    def render_sync(self, req: RenderRequest, *, use_cache: bool = False) -> RenderResult:
        """Render a single frame synchronously on the caller's thread sharing the active clip handle."""
        t0 = time.perf_counter()
        key = req.cache_key()
        if use_cache:
            with self._lock:
                cached = self._cache.get(key)
                if cached is not None:
                    self._cache.move_to_end(key)
                    elapsed = (time.perf_counter() - t0) * 1000.0
                    return RenderResult(req.request_id, cached, elapsed, True, backend="cache")

        if not self.dll_path or not Path(self.dll_path).is_file():
            return RenderResult(
                req.request_id,
                None,
                0.0,
                False,
                error="osvpy.dll not found. Click 'Set osvpy.dll…' in the toolbar.",
            )

        media_input = self._resolve_input(req)
        if not Path(media_input).is_file():
            return RenderResult(req.request_id, None, 0.0, False, error=f"Source not found:\n{media_input}")

        w, h = _parse_size(req.size)
        with self._render_lock:
            try:
                if Path(media_input).suffix.lower() == ".osv":
                    clip = self._get_or_open_clip(media_input, req)
                    img = clip.render_image(
                        max(0, req.frame_index),
                        w,
                        h,
                        yaw=req.yaw,
                        pitch=req.pitch,
                        roll=req.roll,
                        fov=req.fov,
                    )
                    backend = clip.info.backend
                else:
                    video_clip = self._get_or_open_video_clip(media_input)
                    img = video_clip.read_image(max(0, req.frame_index), w, h)
                    backend = video_clip.info.hw_accel
                elapsed = (time.perf_counter() - t0) * 1000.0
                if use_cache:
                    with self._lock:
                        self._remember(key, img)
                return RenderResult(req.request_id, img, elapsed, False, backend=backend)
            except Exception as exc:
                elapsed = (time.perf_counter() - t0) * 1000.0
                return RenderResult(req.request_id, None, elapsed, False, error=str(exc))

    def shutdown(self) -> None:
        self._stop = True
        self._event.set()
        with self._render_lock:
            with self._lock:
                self._close_clip_locked()

    def _close_clip_locked(self) -> None:
        if self._clip is not None:
            try:
                self._clip.close()
            except Exception:
                pass
            self._clip = None
            self._clip_key = None
        if self._video_clip is not None:
            try:
                self._video_clip.close()
            except Exception:
                pass
            self._video_clip = None
            self._video_clip_key = None

    def _remember(self, key: str, img: Image.Image) -> None:
        self._cache[key] = img
        self._cache.move_to_end(key)
        while len(self._cache) > self.max_cache_items:
            self._cache.popitem(last=False)

    def _resolve_input(self, req: RenderRequest) -> str:
        src = Path(req.source_path)
        if req.use_proxy:
            lrf = src.with_suffix(".LRF")
            if lrf.is_file():
                return str(lrf)
        return str(src)

    def _get_or_open_clip(self, media_input: str, req: RenderRequest) -> OsvClip:
        clip_key = (media_input, req.color, req.stab, req.device)
        if self._clip is not None and self._clip_key == clip_key:
            return self._clip
        self._close_clip_locked()
        dll = Path(self.dll_path) if self.dll_path else None
        clip = OsvClip(
            media_input,
            color=req.color,
            stab=req.stab,
            device=req.device,
            dll_path=dll,
        )
        self._clip = clip
        self._clip_key = clip_key
        return clip

    def _get_or_open_video_clip(self, media_input: str) -> OsvVideoClip:
        if self._video_clip is not None and self._video_clip_key == media_input:
            return self._video_clip
        self._close_clip_locked()
        dll = Path(self.dll_path) if self.dll_path else None
        clip = OsvVideoClip(media_input, dll_path=dll)
        self._video_clip = clip
        self._video_clip_key = media_input
        return clip

    def _run_loop(self) -> None:
        while not self._stop:
            self._event.wait(timeout=0.2)
            self._event.clear()
            with self._lock:
                req = self._pending
                self._pending = None
            if req is None or self._stop:
                continue

            res = self.render_sync(req, use_cache=True)
            with self._lock:
                superseded = self._pending is not None
            if superseded and res.error is None:
                continue
            if self.on_result:
                self.on_result(res)
