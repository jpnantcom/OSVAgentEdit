from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import wave
from typing import Any, Callable


SAMPLE_RATE = 16000
DEFAULT_MODEL_ID = "biodatlab/whisper-th-medium-timestamp"
DEFAULT_LANGUAGE = "th"
DEFAULT_HF_HOME = os.environ.get("HF_HOME") or r"D:\Programs\huggingface_cache"
DEFAULT_TORCH_HUB = os.environ.get("TORCH_HOME") or r"D:\Programs\torch_hub"
EXTRA_SITE_PACKAGES = os.environ.get("OSV_WHISPER_SITE_PACKAGES") or r"D:\Programs\thonburian-python-packages"


def compress_repetition(transcript: str) -> tuple[str, list[str]]:
    """Mark long repeated ASR token loops without changing the preserved raw text."""
    tokens = transcript.split()
    cleaned: list[str] = []
    flags: list[str] = []
    index = 0
    while index < len(tokens):
        best: tuple[int, int] | None = None
        for width in range(min(4, (len(tokens) - index) // 4), 0, -1):
            phrase = tokens[index : index + width]
            repetitions = 1
            cursor = index + width
            while tokens[cursor : cursor + width] == phrase:
                repetitions += 1
                cursor += width
            if (width == 1 and repetitions >= 5) or (
                width > 1 and repetitions >= 4 and width * repetitions >= 10
            ):
                if best is None or width * repetitions > best[0] * best[1]:
                    best = (width, repetitions)
        if best:
            width, repetitions = best
            cleaned.extend(tokens[index : index + width])
            index += width * repetitions
            flags.append("possible_asr_repetition_loop")
        else:
            cleaned.append(tokens[index])
            index += 1
    return " ".join(cleaned), sorted(set(flags))


def find_ffmpeg() -> str | None:
    env_ff = os.environ.get("FFMPEG_PATH")
    if env_ff and Path(env_ff).is_file():
        return str(Path(env_ff).resolve())
    candidates = [
        Path(r"D:\Programs\ffmpeg\node_modules\ffmpeg-static\ffmpeg.exe"),
    ]
    for c in candidates:
        if c.is_file():
            return str(c.resolve())
    return shutil.which("ffmpeg")


@dataclass(frozen=True)
class MediaProbe:
    duration_sec: float | None
    has_audio: bool
    has_video: bool
    unreadable: bool
    video_size: tuple[int, int] | None
    is_360: bool
    dual_fisheye: bool


def probe_media(media_path: Path, source_path: Path | None = None, ffmpeg: str | None = None) -> MediaProbe:
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        raise FileNotFoundError("ffmpeg not found. Set FFMPEG_PATH or install ffmpeg.")
    null_sink = "NUL" if sys.platform == "win32" else "/dev/null"
    result = subprocess.run(
        [ff, "-hide_banner", "-nostdin", "-i", str(media_path), "-t", "0", "-f", "null", null_sink],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    text = result.stderr
    match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", text)
    duration = (int(match.group(1)) * 3600 + int(match.group(2)) * 60 + float(match.group(3))) if match else None
    video_match = re.search(r"\bVideo:.*?\b(\d{2,})x(\d{2,})(?:\s|,|\[)", text, re.S)
    video_size = (int(video_match.group(1)), int(video_match.group(2))) if video_match else None
    unreadable = result.returncode != 0 and duration is None
    orig = source_path or media_path
    is_360 = orig.suffix.lower() == ".osv"
    dual_fisheye = bool(video_size and video_size[0] == video_size[1] * 2)
    return MediaProbe(
        duration_sec=duration,
        has_audio=bool(re.search(r"\bAudio:", text)),
        has_video=bool(re.search(r"\bVideo:", text)),
        unreadable=unreadable,
        video_size=video_size,
        is_360=is_360,
        dual_fisheye=dual_fisheye,
    )


def extract_audio_wav(media_path: Path, wav_path: Path, ffmpeg: str | None = None) -> None:
    ff = ffmpeg or find_ffmpeg()
    if not ff:
        raise FileNotFoundError("ffmpeg not found. Set FFMPEG_PATH or install ffmpeg.")
    wav_path.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            ff, "-hide_banner", "-nostdin", "-y",
            "-i", str(media_path),
            "-map", "0:a:0", "-vn",
            "-ac", "1", "-ar", str(SAMPLE_RATE),
            "-c:a", "pcm_s16le",
            str(wav_path),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode != 0 or not wav_path.is_file() or wav_path.stat().st_size == 0:
        raise RuntimeError(result.stderr[-1500:].strip() or "FFmpeg audio extraction failed")


def _read_wav_f32(path: Path):
    import numpy as np

    with wave.open(str(path), "rb") as src:
        if src.getnchannels() != 1 or src.getframerate() != SAMPLE_RATE or src.getsampwidth() != 2:
            raise ValueError(f"Unexpected WAV format: {path}")
        raw = src.readframes(src.getnframes())
    return np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0


_MODEL_LOCK = threading.Lock()
_CACHED_MODELS: dict[tuple[str, str], tuple[Any, Any, Any, str]] = {}


def _load_whisper_and_vad(model_id: str, language: str):
    key = (model_id, language)
    with _MODEL_LOCK:
        if key in _CACHED_MODELS:
            return _CACHED_MODELS[key]

        if Path(DEFAULT_HF_HOME).is_dir():
            os.environ.setdefault("HF_HOME", DEFAULT_HF_HOME)
        if EXTRA_SITE_PACKAGES and Path(EXTRA_SITE_PACKAGES).is_dir() and EXTRA_SITE_PACKAGES not in sys.path:
            sys.path.insert(0, EXTRA_SITE_PACKAGES)

        import torch
        from transformers import pipeline

        device = 0 if torch.cuda.is_available() else -1
        asr = pipeline(
            "automatic-speech-recognition",
            model=model_id,
            chunk_length_s=30,
            stride_length_s=(5, 5),
            device=device,
            dtype=torch.float16 if device == 0 else torch.float32,
            return_timestamps=True,
        )
        if language:
            asr.model.config.forced_decoder_ids = asr.tokenizer.get_decoder_prompt_ids(
                language=language, task="transcribe"
            )
        if Path(DEFAULT_TORCH_HUB).is_dir():
            torch.hub.set_dir(DEFAULT_TORCH_HUB)
        vad_model, vad_utils = torch.hub.load("snakers4/silero-vad", "silero_vad", trust_repo=True)
        vad_device = "cuda" if device == 0 else "cpu"
        vad_model = vad_model.to(vad_device)
        get_speech_timestamps = vad_utils[0]

        bundle = (asr, vad_model, get_speech_timestamps, vad_device)
        _CACHED_MODELS[key] = bundle
        return bundle


def transcribe_wav(
    wav_path: Path,
    *,
    model_id: str = DEFAULT_MODEL_ID,
    language: str = DEFAULT_LANGUAGE,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[list[dict[str, Any]], str]:
    if on_progress:
        on_progress(f"Loading Whisper ({model_id}) + Silero VAD…")
    asr, vad_model, get_speech_timestamps, vad_device = _load_whisper_and_vad(model_id, language)

    import torch

    audio = _read_wav_f32(wav_path)
    if audio.size == 0:
        return [], "Audio file contains no samples"

    if on_progress:
        on_progress("Detecting speech / silence intervals…")
    intervals = get_speech_timestamps(
        torch.from_numpy(audio).to(vad_device),
        vad_model,
        sampling_rate=SAMPLE_RATE,
        threshold=0.5,
        min_speech_duration_ms=250,
        min_silence_duration_ms=500,
        speech_pad_ms=150,
        return_seconds=True,
    )

    inputs = []
    spans: list[tuple[float, float]] = []
    for iv in intervals:
        start, end = float(iv["start"]), float(iv["end"])
        chunk_audio = audio[round(start * SAMPLE_RATE) : round(end * SAMPLE_RATE)]
        if chunk_audio.size:
            inputs.append({"raw": chunk_audio, "sampling_rate": SAMPLE_RATE})
            spans.append((start, end))

    if not inputs:
        return [], ""

    if on_progress:
        on_progress(f"Transcribing {len(inputs)} speech interval(s)…")
    results = asr(inputs, batch_size=4, return_timestamps=True)
    if isinstance(results, dict):
        results = [results]

    segments: list[dict[str, Any]] = []
    for (start, end), result in zip(spans, results):
        timed_chunks: list[dict[str, Any]] = []
        untimed_chunks: list[str] = []
        for chunk in result.get("chunks", []):
            text = (chunk.get("text") or "").strip()
            if not text:
                continue
            span = chunk.get("timestamp")
            if span and span[0] is not None and span[1] is not None:
                c_start = max(start, start + float(span[0]))
                c_end = min(end, start + float(span[1]))
                if c_end >= c_start:
                    timed_chunks.append({"start": c_start, "end": c_end, "text": text})
                    continue
            untimed_chunks.append(text)
        if timed_chunks:
            segments.extend(timed_chunks)
            if untimed_chunks:
                segments.append({"start": start, "end": end, "text": " ".join(untimed_chunks)})
        elif untimed_chunks:
            segments.append({"start": start, "end": end, "text": " ".join(untimed_chunks)})
        elif result.get("text", "").strip():
            segments.append({"start": start, "end": end, "text": result["text"].strip()})

    return segments, ""


def compute_silence_spans(duration_sec: float | None, speech_segments: list[dict[str, Any]]) -> list[tuple[float, float]]:
    if duration_sec is None or duration_sec <= 0:
        return []
    merged: list[tuple[float, float]] = []
    for s in sorted(speech_segments, key=lambda x: (float(x["start"]), float(x["end"]))):
        start = max(0.0, float(s["start"]))
        end = min(duration_sec, float(s["end"]))
        if end < start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))

    silences: list[tuple[float, float]] = []
    cursor = 0.0
    for start, end in merged:
        if start > cursor + 0.01:
            silences.append((cursor, start))
        cursor = max(cursor, end)
    if duration_sec > cursor + 0.01:
        silences.append((cursor, duration_sec))
    return silences


def build_contact_card(
    source_path: str | Path,
    *,
    run_whisper: bool = True,
    model_id: str = DEFAULT_MODEL_ID,
    language: str = DEFAULT_LANGUAGE,
    on_progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    source = Path(source_path).resolve()
    stem = source.stem
    proxy = source.with_suffix(".LRF")
    media = proxy if proxy.is_file() else source

    if on_progress:
        on_progress(f"Probing {source.name}…")
    info = probe_media(media, source_path=source)

    audio_error = "FFmpeg could not read the incomplete source; no audio could be recovered." if info.unreadable else None
    asr_error: str | None = None
    speech_segments: list[dict[str, Any]] = []
    warnings: list[str] = []

    if info.has_audio and run_whisper:
        try:
            with tempfile.TemporaryDirectory(prefix="osv_whisper_") as td:
                wav_path = Path(td) / f"{stem}.wav"
                if on_progress:
                    on_progress(f"Extracting 16 kHz audio from {media.name}…")
                extract_audio_wav(media, wav_path)
                speech_segments, err = transcribe_wav(
                    wav_path,
                    model_id=model_id,
                    language=language,
                    on_progress=on_progress,
                )
                if err:
                    asr_error = err
        except ImportError as exc:
            asr_error = (
                f"Whisper dependencies missing ({exc}). Install: "
                "pip install numpy transformers accelerate huggingface_hub"
            )
        except Exception as exc:
            asr_error = str(exc)
    elif not info.has_audio and not audio_error:
        audio_error = "No audio stream was found in the clip or its proxy."

    if info.duration_sec is None:
        warnings.append("duration_not_found")
    if audio_error:
        warnings.append(audio_error)
    if asr_error:
        warnings.append(asr_error)

    timeline: list[tuple[float, str, float, float, str]] = []
    for seg in speech_segments:
        s, e = max(0.0, float(seg["start"])), max(0.0, float(seg["end"]))
        if info.duration_sec is not None:
            e = min(info.duration_sec, e)
        timeline.append((s, "speech", s, e, str(seg.get("text") or "")))

    for s, e in compute_silence_spans(info.duration_sec, speech_segments):
        timeline.append((s, "silence", s, e, ""))

    timeline.sort(key=lambda item: (item[0], 0 if item[1] == "speech" else 1))

    events: list[dict[str, Any]] = []
    speech_total = 0.0
    silence_total = 0.0
    for idx, (_sort_t, kind, start, end, raw_text) in enumerate(timeline, start=1):
        dur = max(0.0, end - start)
        if kind == "speech":
            speech_total += dur
            clean_text, flags = compress_repetition(raw_text)
        else:
            silence_total += dur
            clean_text = ""
            flags = ["no_dialogue_detected"]
        events.append(
            {
                "event_number": idx,
                "kind": kind,
                "start_sec": round(start, 3),
                "end_sec": round(end, 3),
                "duration_sec": round(dur, 3),
                "transcript_raw": raw_text,
                "transcript_clean": clean_text,
                "transcript_flags": flags,
                "warnings": [],
            }
        )

    m = re.match(r"CAM_(\d{8})(\d{6})_", stem)
    capture = None
    if m:
        try:
            capture = datetime.strptime("".join(m.groups()), "%Y%m%d%H%M%S")
        except ValueError:
            capture = None

    return {
        "schema_version": 2,
        "clip_id": stem,
        "capture_date": capture.date().isoformat() if capture else None,
        "capture_time": capture.strftime("%H:%M:%S") if capture else None,
        "duration_sec": round(info.duration_sec, 3) if info.duration_sec is not None else None,
        "speech_duration_sec": round(speech_total, 3),
        "silence_duration_sec": round(silence_total, 3),
        "format": "360" if info.is_360 else source.suffix.upper().lstrip("."),
        "source_extension": source.suffix.upper(),
        "source_file": source.as_posix(),
        "proxy_file": proxy.as_posix() if proxy.is_file() else None,
        "has_audio": info.has_audio,
        "has_video": info.has_video,
        "dual_fisheye": info.dual_fisheye,
        "video_size": list(info.video_size) if info.video_size else None,
        "audio_error": audio_error,
        "asr_error": asr_error,
        "whisper_model": model_id if run_whisper else None,
        "transcript_note": "Whisper/ASR text is approximate guidance, not verified dialogue. Raw text is retained; repeated loops are marked in transcript_clean.",
        "warnings": sorted(set(warnings)),
        "events": events,
    }
