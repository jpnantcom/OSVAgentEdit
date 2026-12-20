# Processing and Rendering Pipelines

## Source Discovery and Contact Card Analysis

Implemented by `app_ui.py`, `contact_card.py`, `ui_theme.py`, and `project_store.py`:

1. `_scan_working_folder()` recursively searches for supported video extensions and skips `.LRF` plus configured generated/system directories.
2. `extract_clip_thumbnail()` generates/reuses a thumbnail. The source-card cache is regenerable; `contact_sheet_view.py` has a separate bounded in-memory image cache for event thumbnails.
3. `build_contact_card()` probes media with FFmpeg, preferring a same-stem `.LRF` proxy when available. It extracts 16 kHz audio when possible and optionally runs timestamped Whisper transcription (`biodatlab/whisper-th-medium-timestamp`, language `th`, by default) with Silero VAD.
4. `compute_silence_spans()` complements merged speech ranges. Speech and silence are sorted into chronological events. Repeated ASR loops may be compressed in `transcript_clean`; the raw transcript remains available.
5. UI analysis is sequential per queue. Contact-card results are attached to `SourceMediaItem`, sidecar JSON is attempted, and each source is upserted into DuckDB when the project has a path.

Whisper dependencies are optional and not in the mandatory `requirements.txt` set. FFmpeg must be discoverable through `FFMPEG_PATH`, the configured installation, or `PATH`. The source media is read; contact JSON/thumbnails are sidecar/cache outputs.

## Contact Sheet Rendering

`ContactSheetView` consumes only a `SourceMediaItem.contact_card`; it does not run transcription. For each event it creates a timestamp separator and event block.

- 360 status is determined from card format or `.OSV` extension. Uses yaw angles `(0, 90, 180, 270)`.
- Speech events show representative start/middle/end sample times. Flat video displays one wide view per sample; 360 displays four views per sample.
- Silence is grouped in four-second blocks with one-second samples. Flat samples share a row; 360 samples are shown as four-angle rows.
- Thumbnail lookup order prefers existing ContactSheets thumbnail files, then in-process OpenOSV decode for `.OSV`, or in-process flat decode / FFmpeg extraction for flat video.
- Loader threads carry a generation ID. A source change invalidates old results before they are painted.

## Contact Sheet to Timeline EDL

The Storyboard **Add To Timeline** action calls `edl_model.contact_sheet_to_edl()` directly:

- One ordered EDL segment per Contact Sheet event, with `in_sec = start_sec`, `out_sec = end_sec`, and source path/clip ID copied from source metadata.
- Speech labels use clean transcript, falling back to raw transcript or `Dialog`; silence labels are `Silence`.
- The original event dictionary is retained in `segment.raw`; the Contact Sheet card is retained in `doc.raw`.
- Default reframe values exist in the model, but this conversion creates no keyframes and makes no LLM/API requests.
- The app selects the newly added EDL, updates both timeline tracks, and saves the project when its DuckDB path exists.

## Optional Gemini EDL CLI (`llm_edl.py`)

This is separate from normal UI Contact Sheet insertion. It accepts source media and Contact Sheet JSON as positional arguments and can write generated composite-page artifacts plus EDL JSON.

1. **Pass 1:** Gemini selects/combines story events into a bounded set of narrative segments.
2. **Pass 2:** For 360° clips, Gemini chooses framing and keyframes from four-yaw samples. Flat clips skip this pass.
3. **Pass 3:** Optional bounded review loop renders actual reframed previews for 360° segments, then asks Gemini to accept or adjust them.

The default model is `gemini-3.5-flash-lite` unless `GEMINI_MODEL` or `--model` overrides it. The CLI key loader accepts `GEMINI_KEY`/`GEMINI_API_KEY` from the environment or the configured `--env` file; never log or print credentials. `--refine-existing` runs Pass 3 on an existing EDL and skips Passes 1 and 2.

## Interactive Preview Rendering

`OSVAgentEditApp` converts global playhead position into an `EDLSegment`, source second, frame index (`round(source_sec * fps)`), and sampled `(yaw, pitch, roll, fov)`.

- `OpenOSVRenderer.submit()` returns a cached image immediately or replaces its pending request. The worker therefore favors the latest scrubbing request over stale queued frames.
- `.OSV` inputs use `OsvClip` for calibrated reframe rendering. Flat video and `.LRF` proxy inputs use `OsvVideoClip` for direct frame decoding; do not send these inputs through the calibration-dependent panorama renderer.
- The worker reuses its active native clip while input/options match and reports the native backend with each render result.
- Results include request ID, timing, cache/backend metadata, and errors; stale results are ignored by the app.
- `osvpy.py` exposes `OsvClip` for 360 rendering and `OsvVideoClip` for flat frame decoding through the native library.
- The interactive renderer uses the same native decoders as Contact Sheet frame extraction, with yaw/pitch/FOV reframing applied only to `.OSV` inputs.
