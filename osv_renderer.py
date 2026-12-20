from __future__ import annotations

from collections import OrderedDict
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from typing import Callable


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


def discover_osvtool() -> str | None:
    env_tool = os.environ.get("OPENOSV_TOOL")
    if env_tool and Path(env_tool).is_file():
        return str(Path(env_tool).resolve())

    env_home = os.environ.get("OPENOSV_HOME")
    exe_name = "osvtool.exe" if sys.platform == "win32" else "osvtool"
    if env_home:
        candidate = Path(env_home) / exe_name
        if candidate.is_file():
            return str(candidate.resolve())

    which = shutil.which("osvtool")
    if which:
        return which

    cfg = load_config()
    saved = cfg.get("osvtool_path")
    if saved and Path(saved).is_file():
        return str(Path(saved).resolve())

    common = [
        Path(r"D:\Programs\OpenOSV\osvtool.exe"),
        Path(r"C:\Program Files\OpenOSV\osvtool.exe"),
        Path("/usr/local/bin/osvtool"),
        Path("/opt/OpenOSV/osvtool"),
    ]
    for path in common:
        if path.is_file():
            return str(path.resolve())
    return None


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
            f"{self.purpose}|{int(self.use_proxy)}"
        )
        return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


@dataclass
class RenderResult:
    request_id: int
    image_path: str | None
    elapsed_ms: float
    cache_hit: bool
    error: str | None = None
    backend: str = ""


class OpenOSVRenderer:
    """Latest-wins background frame renderer with LRU memory/disk cache."""

    def __init__(
        self,
        osvtool_path: str | None = None,
        on_result: Callable[[RenderResult], None] | None = None,
        max_cache_items: int = 120,
    ) -> None:
        self.osvtool_path = osvtool_path or discover_osvtool()
        self.on_result = on_result
        self.max_cache_items = max_cache_items
        self.cache_dir = Path(tempfile.gettempdir()) / "osv_agent_edit_cache"
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._cache: OrderedDict[str, str] = OrderedDict()

        self._lock = threading.Lock()
        self._event = threading.Event()
        self._pending: RenderRequest | None = None
        self._active_proc: subprocess.Popen | None = None
        self._stop = False
        self._worker = threading.Thread(target=self._run_loop, daemon=True)
        self._worker.start()

    def set_osvtool(self, path: str) -> None:
        self.osvtool_path = path
        cfg = load_config()
        cfg["osvtool_path"] = path
        save_config(cfg)

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()
        for f in self.cache_dir.glob("*.png"):
            try:
                f.unlink()
            except OSError:
                pass

    def submit(self, req: RenderRequest) -> RenderResult | None:
        t0 = time.perf_counter()
        key = req.cache_key()
        with self._lock:
            cached = self._cache.get(key)
            if cached and Path(cached).is_file():
                self._cache.move_to_end(key)
                elapsed = (time.perf_counter() - t0) * 1000.0
                return RenderResult(req.request_id, cached, elapsed, True, backend="cache")
            disk_file = self.cache_dir / f"{key}.png"
            if disk_file.is_file() and disk_file.stat().st_size > 0:
                self._remember(key, str(disk_file))
                elapsed = (time.perf_counter() - t0) * 1000.0
                return RenderResult(req.request_id, str(disk_file), elapsed, True, backend="disk-cache")

            # Replace pending request (latest-wins while scrubbing)
            self._pending = req
            # Terminate any obsolete in-flight render immediately
            if self._active_proc and self._active_proc.poll() is None:
                try:
                    self._active_proc.terminate()
                except OSError:
                    pass
            self._event.set()
        return None

    def shutdown(self) -> None:
        self._stop = True
        with self._lock:
            if self._active_proc and self._active_proc.poll() is None:
                try:
                    self._active_proc.terminate()
                except OSError:
                    pass
        self._event.set()

    def _remember(self, key: str, path: str) -> None:
        self._cache[key] = path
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

    def _run_loop(self) -> None:
        while not self._stop:
            self._event.wait(timeout=0.2)
            self._event.clear()
            with self._lock:
                req = self._pending
                self._pending = None
            if req is None or self._stop:
                continue

            if not self.osvtool_path or not Path(self.osvtool_path).is_file():
                if self.on_result:
                    self.on_result(
                        RenderResult(
                            req.request_id,
                            None,
                            0.0,
                            False,
                            error="osvtool not found. Click 'Set osvtool…' in the toolbar.",
                        )
                    )
                continue

            media_input = self._resolve_input(req)
            if not Path(media_input).is_file():
                if self.on_result:
                    self.on_result(
                        RenderResult(req.request_id, None, 0.0, False, error=f"Source not found:\n{media_input}")
                    )
                continue

            key = req.cache_key()
            out_png = self.cache_dir / f"{key}.png"
            cmd = [
                self.osvtool_path,
                "render",
                media_input,
                "--mode", "reframe",
                "--frame", str(max(0, req.frame_index)),
                "--yaw", f"{req.yaw:.1f}",
                "--pitch", f"{req.pitch:.1f}",
                "--roll", f"{req.roll:.1f}",
                "--fov", f"{req.fov:.1f}",
                "--stab", req.stab,
                "--color", req.color,
                "--size", req.size,
                "--device", req.device,
                "--purpose", req.purpose,
                "--no-audio",
                "--out", str(out_png),
            ]
            t0 = time.perf_counter()
            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                )
                with self._lock:
                    self._active_proc = proc
                stdout, stderr = proc.communicate()
                with self._lock:
                    self._active_proc = None
                    superseded = self._pending is not None

                elapsed = (time.perf_counter() - t0) * 1000.0
                if superseded:
                    # Drop stale intermediate frame quietly
                    continue
                if proc.returncode != 0 or not out_png.is_file() or out_png.stat().st_size == 0:
                    err_msg = (stderr or stdout or f"osvtool exited {proc.returncode}").strip()
                    if self.on_result:
                        self.on_result(RenderResult(req.request_id, None, elapsed, False, error=err_msg[-500:]))
                    continue

                with self._lock:
                    self._remember(key, str(out_png))
                if self.on_result:
                    self.on_result(RenderResult(req.request_id, str(out_png), elapsed, False, backend=req.purpose))
            except Exception as exc:
                with self._lock:
                    self._active_proc = None
                if self.on_result:
                    self.on_result(RenderResult(req.request_id, None, 0.0, False, error=str(exc)))
