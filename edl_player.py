from __future__ import annotations

from dataclasses import dataclass
import hashlib
import logging
import os
from pathlib import Path
import shutil
import subprocess
import threading
import time
from typing import Callable

from PIL import Image

from contact_card import find_ffmpeg
from edl_model import EDLSegment
from osv_renderer import OpenOSVRenderer, RenderRequest
from project_store import ProjectDocument

logger = logging.getLogger(__name__)


AUDIO_CACHE_DIRNAME = ".audioacache"
AUDIO_SAMPLE_RATE = 22050
AUDIO_BITRATE = "32k"
DEFAULT_TARGET_FPS = 25.0


def find_ffplay() -> str | None:
    env_fp = os.environ.get("FFPLAY_PATH")
    if env_fp and Path(env_fp).is_file():
        return str(Path(env_fp).resolve())
    found = shutil.which("ffplay")
    if found:
        return found
    ffmpeg = find_ffmpeg()
    if ffmpeg:
        sibling = Path(ffmpeg).with_name("ffplay.exe" if os.name == "nt" else "ffplay")
        if sibling.is_file():
            return str(sibling)
    return None


def audio_cache_dir(project_path: Path | str | None, working_folder: str = "") -> Path:
    """Return the project audio cache folder (`<ProjectFolder>/.audioacache`)."""
    if project_path:
        return Path(project_path).resolve().parent / AUDIO_CACHE_DIRNAME
    if working_folder:
        return Path(working_folder).resolve() / AUDIO_CACHE_DIRNAME
    return Path(__file__).resolve().parent / AUDIO_CACHE_DIRNAME


def audio_cache_path(source_path: Path | str, cache_dir: Path) -> Path:
    """Return a collision-free `.m4a` cache file path for `source_path`."""
    src = Path(source_path).resolve()
    try:
        st = src.stat()
        fingerprint = f"{str(src).lower()}|{st.st_size}|{st.st_mtime_ns}"
    except OSError:
        fingerprint = str(src).lower()
    digest = hashlib.sha1(fingerprint.encode("utf-8")).hexdigest()[:12]
    safe_stem = "".join(ch if (ch.isalnum() or ch in ("-", "_")) else "_" for ch in src.stem)[:60] or "clip"
    return cache_dir / f"{safe_stem}_{digest}.m4a"


def extract_audio_aac(
    source_path: Path | str,
    cache_dir: Path,
    ffmpeg: str | None = None,
) -> Path | None:
    """Extract source audio as 22 kHz 32 kbps AAC (.m4a) into `cache_dir`.

    Returns the cached `.m4a` Path, or `None` if the source has no audio track.
    """
    src = Path(source_path).resolve()
    if not src.is_file():
        return None
    cache_dir.mkdir(parents=True, exist_ok=True)
    out_path = audio_cache_path(src, cache_dir)
    if out_path.is_file() and out_path.stat().st_size > 0:
        return out_path
    no_audio_marker = out_path.with_suffix(".noaudio")
    if no_audio_marker.is_file():
        return None

    ff = ffmpeg or find_ffmpeg()
    if not ff:
        return None

    tmp_path = out_path.with_name(f"{out_path.stem}.tmp.m4a")
    if tmp_path.exists():
        try:
            tmp_path.unlink()
        except OSError:
            pass

    cmd = [
        ff,
        "-y",
        "-i",
        str(src),
        "-vn",
        "-ar",
        str(AUDIO_SAMPLE_RATE),
        "-b:a",
        AUDIO_BITRATE,
        "-ac",
        "1",
        "-c:a",
        "aac",
        "-movflags",
        "+faststart",
        str(tmp_path),
    ]
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=creationflags,
        )
    except OSError:
        return None

    if proc.returncode != 0 or not tmp_path.is_file() or tmp_path.stat().st_size == 0:
        stderr_lower = (proc.stderr or "").lower()
        if tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
        if "does not contain any stream" in stderr_lower or "no audio" in stderr_lower or "output file is empty" in stderr_lower:
            try:
                no_audio_marker.write_text("", encoding="utf-8")
            except OSError:
                pass
        return None

    try:
        tmp_path.replace(out_path)
    except OSError:
        return None
    return out_path


class AudioPlayer:
    """Lightweight separate-process audio playback using `ffplay`."""

    def __init__(self) -> None:
        self._proc: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self._ffplay = find_ffplay()

    def available(self) -> bool:
        return self._ffplay is not None

    def start(self, audio_path: Path, start_sec: float = 0.0, duration_sec: float | None = None) -> bool:
        self.stop()
        if not self._ffplay or not audio_path.is_file():
            return False
        cmd = [
            self._ffplay,
            "-nodisp",
            "-autoexit",
            "-loglevel",
            "quiet",
            "-ss",
            f"{max(0.0, start_sec):.3f}",
        ]
        if duration_sec is not None and duration_sec > 0:
            cmd += ["-t", f"{duration_sec:.3f}"]
        cmd.append(str(audio_path))
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creationflags,
            )
        except OSError:
            return False
        with self._lock:
            self._proc = proc
        return True

    def stop(self) -> None:
        with self._lock:
            proc = self._proc
            self._proc = None
        if proc is None:
            return
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    proc.kill()
                except OSError:
                    pass
            except OSError:
                pass


@dataclass
class PlaybackFrame:
    timeline_sec: float
    edl_idx: int
    sec_idx: int
    image: Image.Image
    render_ms: float
    fps: float
    dropped: int
    backend: str
    yaw: float
    pitch: float
    fov: float


def _is_segment_excluded(seg: EDLSegment) -> bool:
    return isinstance(seg.raw, dict) and seg.raw.get("included") is False


def _is_segment_playable(seg: EDLSegment) -> bool:
    return not _is_segment_excluded(seg) and seg.duration_sec > 0.001


def prev_segment_start(project: ProjectDocument, current_sec: float) -> float:
    """Return the start timeline second of the previous included EDL segment (or 0.0)."""
    positions = project.timeline_positions()
    if not positions:
        return 0.0
    t = max(0.0, current_sec)
    cur_idx = 0
    for idx, (start, end, _edl_idx, _sec_idx, _doc, _seg) in enumerate(positions):
        if t <= end or idx == len(positions) - 1:
            cur_idx = idx
            break
    for idx in range(cur_idx - 1, -1, -1):
        if _is_segment_playable(positions[idx][5]):
            return positions[idx][0]
    for start, _end, _edl_idx, _sec_idx, _doc, seg in positions:
        if _is_segment_playable(seg):
            return start
    return 0.0


def next_segment_start(project: ProjectDocument, current_sec: float) -> float | None:
    """Return the start timeline second of the next included EDL segment, or None if none remain."""
    positions = project.timeline_positions()
    if not positions:
        return None
    t = max(0.0, current_sec)
    for idx, (start, end, _edl_idx, _sec_idx, _doc, _seg) in enumerate(positions):
        if t <= end or idx == len(positions) - 1:
            for next_idx in range(idx + 1, len(positions)):
                if _is_segment_playable(positions[next_idx][5]):
                    return positions[next_idx][0]
            return None
    return None


class EDLPlayer:
    """Live EDL playback controller: pre-warms OSV, caches 22kHz 32kbps AAC audio, and renders on an audio-synced loop."""

    def __init__(
        self,
        renderer: OpenOSVRenderer,
        get_project: Callable[[], ProjectDocument],
        get_render_options: Callable[[], tuple[str, bool]],
        on_frame: Callable[[PlaybackFrame], None],
        on_state: Callable[[bool, str], None],
        on_error: Callable[[str], None] | None = None,
        target_fps: float = DEFAULT_TARGET_FPS,
    ) -> None:
        self._renderer = renderer
        self._get_project = get_project
        self._get_render_options = get_render_options
        self._on_frame = on_frame
        self._on_state = on_state
        self._on_error = on_error
        self._target_fps = max(5.0, float(target_fps))

        self._audio = AudioPlayer()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()
        self._playing = False
        self._generation = 0
        self._req_counter = 0

    @property
    def is_playing(self) -> bool:
        with self._state_lock:
            return self._playing

    def play(self, start_timeline_sec: float = 0.0) -> None:
        project = self._get_project()
        positions = project.timeline_positions()
        if project.total_duration_sec <= 0 or not positions:
            self._on_state(False, "No EDL segments to play")
            return
        if not any(_is_segment_playable(seg) for *_rest, seg in positions):
            logger.debug("Playback aborted: all %d EDL segments are excluded", len(positions))
            self._on_state(False, "All EDL segments are excluded")
            return

        self.stop(notify=False)
        self._renderer.cancel_pending()

        with self._state_lock:
            self._generation += 1
            gen = self._generation
            self._playing = True
            self._stop_event = threading.Event()
            stop_event = self._stop_event

        self._on_state(True, "Pre-warming OSV & audio…")
        thread = threading.Thread(
            target=self._run_playback,
            args=(gen, stop_event, max(0.0, min(start_timeline_sec, project.total_duration_sec))),
            daemon=True,
        )
        self._thread = thread
        thread.start()

    def stop(self, *, notify: bool = True) -> None:
        with self._state_lock:
            was_playing = self._playing
            self._generation += 1
            self._playing = False
            self._stop_event.set()
        self._audio.stop()
        if notify and was_playing:
            self._on_state(False, "Paused")

    def shutdown(self) -> None:
        self.stop(notify=False)

    def _is_cancelled(self, gen: int, stop_event: threading.Event) -> bool:
        if stop_event.is_set():
            return True
        with self._state_lock:
            return gen != self._generation

    def _pre_extract_remaining_audio(
        self,
        sources: list[str],
        cache_dir: Path,
        gen: int,
        stop_event: threading.Event,
    ) -> None:
        seen: set[str] = set()
        for src in sources:
            if self._is_cancelled(gen, stop_event):
                return
            norm = src.lower()
            if norm in seen or not src:
                continue
            seen.add(norm)
            try:
                extract_audio_aac(src, cache_dir)
            except Exception:
                pass

    def _next_req_id(self) -> int:
        self._req_counter += 1
        return 10_000_000 + self._req_counter

    def _run_playback(self, gen: int, stop_event: threading.Event, start_sec: float) -> None:
        project = self._get_project()
        positions = project.timeline_positions()
        if not positions:
            self._finish(gen, "No EDL segments to play")
            return

        cache_dir = audio_cache_dir(project.path, project.working_folder)
        size, use_proxy = self._get_render_options()

        # Locate starting segment, skipping excluded or zero-length segments
        start_gidx = 0
        for idx, (s_start, s_end, _edl_idx, _sec_idx, _doc, _seg) in enumerate(positions):
            if start_sec <= s_end or idx == len(positions) - 1:
                start_gidx = idx
                break
        if start_sec >= project.total_duration_sec - 0.02:
            start_gidx = 0
            start_sec = 0.0

        playable_indices = [idx for idx, (*_rest, seg) in enumerate(positions) if _is_segment_playable(seg)]
        if not playable_indices:
            logger.debug("Playback finished immediately: no playable EDL segments")
            self._finish(gen, "All EDL segments are excluded")
            return

        if not _is_segment_playable(positions[start_gidx][5]):
            next_playable = next((idx for idx in playable_indices if idx > start_gidx), None)
            if next_playable is None:
                next_playable = playable_indices[0]
                logger.debug(
                    "Start at %.3fs is in trailing excluded segment idx=%d; wrapping to idx=%d (%.3fs)",
                    start_sec,
                    start_gidx,
                    next_playable,
                    positions[next_playable][0],
                )
            else:
                logger.debug(
                    "Skipping excluded starting segment idx=%d at %.3fs -> idx=%d (%.3fs)",
                    start_gidx,
                    start_sec,
                    next_playable,
                    positions[next_playable][0],
                )
            start_gidx = next_playable
            start_sec = positions[start_gidx][0]

        # Pre-warm starting segment: extract AAC audio + open/warm OSV handle
        first_start, first_end, first_edl_idx, first_sec_idx, _first_doc, first_seg = positions[start_gidx]
        first_local = max(0.0, min(start_sec - first_start, first_seg.duration_sec))
        first_src_sec = first_seg.in_sec + first_local
        first_yaw, first_pitch, first_roll, first_fov = first_seg.sample_reframe(first_local)

        first_audio: Path | None = None
        if first_seg.keep_audio.lower() != "mute":
            first_audio = extract_audio_aac(first_seg.source_path, cache_dir)
        if self._is_cancelled(gen, stop_event):
            return

        warmup_req = RenderRequest(
            request_id=self._next_req_id(),
            source_path=first_seg.source_path,
            frame_index=int(round(first_src_sec * first_seg.fps)),
            yaw=first_yaw,
            pitch=first_pitch,
            roll=first_roll,
            fov=first_fov,
            stab=first_seg.stab,
            size=size,
            use_proxy=use_proxy,
        )
        warm_res = self._renderer.prewarm(warmup_req)
        if self._is_cancelled(gen, stop_event):
            return
        if warm_res.error:
            if self._on_error:
                self._on_error(warm_res.error)
            self._finish(gen, f"Error: {warm_res.error}")
            return

        # Pre-extract audio for upcoming playable segments in the background so transitions stay smooth
        upcoming_sources = [
            seg.source_path
            for *_rest, seg in positions[start_gidx + 1 :]
            if _is_segment_playable(seg)
        ]
        if upcoming_sources:
            threading.Thread(
                target=self._pre_extract_remaining_audio,
                args=(upcoming_sources, cache_dir, gen, stop_event),
                daemon=True,
            ).start()

        # Paint the warmed frame immediately before starting the loop
        if warm_res.image is not None:
            self._on_frame(
                PlaybackFrame(
                    timeline_sec=start_sec,
                    edl_idx=first_edl_idx,
                    sec_idx=first_sec_idx,
                    image=warm_res.image,
                    render_ms=warm_res.elapsed_ms,
                    fps=0.0,
                    dropped=0,
                    backend=warm_res.backend,
                    yaw=first_yaw,
                    pitch=first_pitch,
                    fov=first_fov,
                )
            )

        self._on_state(True, "Playing")

        # Main segment-by-segment playback loop synced to wall/audio timer
        frame_interval = 1.0 / self._target_fps
        dropped_total = 0
        fps_window_start = time.perf_counter()
        fps_window_frames = 0
        current_fps = 0.0
        last_frame_idx = int(round(first_src_sec * first_seg.fps))

        for gidx in range(start_gidx, len(positions)):
            if self._is_cancelled(gen, stop_event):
                break
            seg_start, seg_end, edl_idx, sec_idx, _doc, seg = positions[gidx]
            if _is_segment_excluded(seg):
                logger.debug(
                    "Skipping excluded EDL segment gidx=%d edl=%d sec=%d id=%s (%.3f-%.3fs)",
                    gidx,
                    edl_idx,
                    sec_idx,
                    seg.id,
                    seg_start,
                    seg_end,
                )
                continue
            seg_dur = seg.duration_sec
            if seg_dur <= 0.001:
                continue

            local_offset = max(0.0, start_sec - seg_start) if gidx == start_gidx else 0.0
            remaining = max(0.0, seg_dur - local_offset)
            if remaining <= 0.001:
                continue

            audio_path: Path | None = None
            if seg.keep_audio.lower() != "mute":
                if gidx == start_gidx:
                    audio_path = first_audio
                else:
                    audio_path = extract_audio_aac(seg.source_path, cache_dir)
            if self._is_cancelled(gen, stop_event):
                break

            if audio_path is not None:
                self._audio.start(audio_path, start_sec=seg.in_sec + local_offset, duration_sec=remaining)

            seg_wall_start = time.perf_counter()
            next_tick = seg_wall_start + frame_interval
            seg_last_frame = last_frame_idx if gidx == start_gidx else -1

            while not self._is_cancelled(gen, stop_event):
                now = time.perf_counter()
                local_sec = local_offset + (now - seg_wall_start)
                if local_sec >= seg_dur:
                    break

                src_sec = seg.in_sec + local_sec
                frame_idx = int(round(src_sec * seg.fps))
                if seg_last_frame >= 0 and frame_idx > seg_last_frame + 1:
                    # Estimate frames skipped between actual displayed frames
                    step_expected = max(1, int(round(seg.fps / self._target_fps)))
                    if (frame_idx - seg_last_frame) > step_expected:
                        dropped_total += max(1, (frame_idx - seg_last_frame) // step_expected - 1)
                seg_last_frame = frame_idx

                size, use_proxy = self._get_render_options()
                yaw, pitch, roll, fov = seg.sample_reframe(local_sec)
                req = RenderRequest(
                    request_id=self._next_req_id(),
                    source_path=seg.source_path,
                    frame_index=frame_idx,
                    yaw=yaw,
                    pitch=pitch,
                    roll=roll,
                    fov=fov,
                    stab=seg.stab,
                    size=size,
                    use_proxy=use_proxy,
                )
                res = self._renderer.render_sync(req, use_cache=False)
                if self._is_cancelled(gen, stop_event):
                    break

                if res.error:
                    if self._on_error:
                        self._on_error(res.error)
                    self._finish(gen, f"Error: {res.error}")
                    return

                fps_window_frames += 1
                win_now = time.perf_counter()
                win_elapsed = win_now - fps_window_start
                if win_elapsed >= 0.5:
                    current_fps = fps_window_frames / win_elapsed
                    fps_window_start = win_now
                    fps_window_frames = 0

                if res.image is not None:
                    self._on_frame(
                        PlaybackFrame(
                            timeline_sec=min(seg_start + local_sec, seg_end),
                            edl_idx=edl_idx,
                            sec_idx=sec_idx,
                            image=res.image,
                            render_ms=res.elapsed_ms,
                            fps=current_fps,
                            dropped=dropped_total,
                            backend=res.backend,
                            yaw=yaw,
                            pitch=pitch,
                            fov=fov,
                        )
                    )

                # Pace to target_fps; if render exceeded budget, loop immediately (dropping frames)
                sleep_for = next_tick - time.perf_counter()
                if sleep_for > 0.001:
                    stop_event.wait(timeout=sleep_for)
                    next_tick += frame_interval
                else:
                    next_tick = time.perf_counter() + frame_interval

        self._audio.stop()
        self._finish(gen, "Finished")

    def _finish(self, gen: int, message: str) -> None:
        with self._state_lock:
            if gen != self._generation:
                return
            self._playing = False
        self._on_state(False, message)
