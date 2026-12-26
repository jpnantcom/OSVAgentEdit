# Processing and Rendering Pipelines

## Source Discovery and Contact Card Analysis

Implemented by `app_ui.py`, `contact_card.py`, `ui_theme.py`, and `project_store.py`:

1. `_scan_working_folder()` recursively searches for supported video extensions and skips `.LRF` plus configured generated/system directories.
2. `extract_clip_thumbnail()` generates/reuses a thumbnail. Saved projects store source-card images under `<project folder>/.storyline_thumbs/source_thumbnails`; only unsaved projects use the code-folder `.thumb_cache` fallback. Missing files are regenerated. `contact_sheet_view.py` has a separate bounded in-memory image cache for event thumbnails.
3. `build_contact_card()` probes media with FFmpeg, preferring a same-stem `.LRF` proxy when available. It extracts 16 kHz audio when possible and optionally runs timestamped Whisper transcription (`biodatlab/whisper-th-medium-timestamp`, language `th`, by default) with Silero VAD.
4. `compute_silence_spans()` complements merged speech ranges. Speech and silence are sorted into chronological events. Repeated ASR loops may be compressed in `transcript_clean`; the raw transcript remains available.
5. UI analysis is sequential per queue. Contact-card results are attached to `SourceMediaItem`, sidecar JSON is attempted, and each source is upserted into DuckDB when the project has a path.

Whisper/VAD dependencies (`numpy`, `torch`, `transformers`, `accelerate`, `huggingface_hub`) are optional and not in `requirements.txt`; without them the card records `asr_error` and has no speech events. FFmpeg is required (`FFMPEG_PATH`, a hard-coded `D:\Programs\ffmpeg` path, or `PATH`). Source media is only read.

## Contact Sheet Rendering

`ContactSheetView` is currently unreachable from the UI (no source cards); this describes the code.

`ContactSheetView` consumes only a `SourceMediaItem.contact_card`; it does not run transcription. For each event it creates a timestamp separator and event block.

- 360 status is determined from card format or `.OSV` extension. Uses yaw angles `(0, 90, 180, 270)`.
- Speech events show representative start/middle/end sample times. Flat video displays one wide view per sample; 360 displays four views per sample.
- Silence is grouped in four-second blocks with one-second samples. Flat samples share a row; 360 samples are shown as four-angle rows.
- Thumbnail lookup order prefers existing ContactSheets thumbnail files, then in-process OpenOSV decode for `.OSV`, or in-process flat decode / FFmpeg extraction for flat video.
- Loader threads carry a generation ID. A source change invalidates old results before they are painted.

## Storyline Build Pipeline (`storyline_builder.py`)

Triggered by **Storyline** / **Regenerate**.

1. `group_sources_by_time()` chains chronological clips while the gap from the previous clip is at most 10 minutes.
2. `build_storyline_groups()`: per clip, a contact sheet sampled every 2 s (max 24 samples; 360 as 4-yaw quads) → LLM `event`, `landmarks`, `city_country` (`clip_event` / `clip_event_cont` prompts). Then one middle-frame sheet per group → `location` (`group_location`).
3. `build_overall_story_groups()`: text-only → `overall_narrative` + chapters and excluded groups (`overall_narrative` prompt). **Group Stories** / **Regroup Stories** reruns only this step.

## Group Section Judging

Triggered by group **Add to Timeline**. `build_group_edls_from_storyline()` drafts the group storyline (`group_draft`), then judges every contact-card event of every clip (`judge_section`), text only. A clip without events becomes one whole-clip section. Excluded sections stay in the EDL with `included=False`, `keep_audio="mute"`.

## Per-Clip 3-Pass EDL (`llm_edl.py`, CLI)

`generate_edl_2pass()` takes a source path and Contact Sheet JSON. Its UI caller (`_generate_contact_sheet_edl`) is unreachable; the description of UI behavior below applies to that code path only. Pass 1's segment cap is the number of Contact Sheet events minus silence events (a CLI `--max-segments` value can impose a lower cap). Once Pass 1 validates, its draft EDL is inserted into the main timeline immediately; subsequent pass callbacks update that same EDL. The worker writes intermediate composite pages to a temporary directory and streams UI updates to Tk with `root.after(...)`.

1. **Pass 1:** the LLM selects/combines story events into a bounded set of narrative segments.
2. **Pass 2:** For 360° clips, the LLM chooses framing and keyframes from four-yaw samples. After each segment result, the app selects that segment's midpoint and displays a preview rendered with the returned reframe. Flat clips explicitly report that this pass is skipped.
3. **Pass 3:** A bounded review loop renders actual reframed previews for 360° segments, then asks the LLM to accept or adjust them. Flat clips explicitly report that this pass is skipped because there are no 360° reframe keyframes to refine.

The UI updates a Storyboard status label and the app status bar for each pass, disables **Add To Timeline**, and locks timeline interaction while keeping the draft visible. During Pass 3, each rendered sample moves the playhead and displays the exact generated frame/reframe values; the model's issue description is overlaid on Preview. On success the app saves the final EDL when the project has a path; failures remain inline and re-enable Retry. The CLI uses the same pipeline, accepts source media and Contact Sheet JSON as positional arguments, and can write composite pages plus EDL JSON.

Prompts are `prompts/pass1_segments.md`, `pass2_reframe.md`, `pass3_refine.md`. `generate_edl_2pass()` defaults to `refine_iters=0`; the CLI and the UI code path use 1. The CLI takes `--provider`, `--model`, `--ollama-url`, `--env`; `--refine-existing` runs only Pass 3 on an existing EDL.

## Interactive Preview Rendering

`OSVAgentEditApp` converts global playhead position into an `EDLSegment`, source second, frame index (`round(source_sec * fps)`), and sampled `(yaw, pitch, roll, fov)`.

- `OpenOSVRenderer.submit()` returns a cached image immediately or replaces its pending request. The worker therefore favors the latest scrubbing request over stale queued frames.
- `.OSV` inputs use `OsvClip` for calibrated reframe rendering; other inputs use `OsvVideoClip` for direct frame decoding.
- The worker reuses its active native clip while input/options match and reports the native backend with each render result.
- Interactive preview renders the original source at 640x360; `use_proxy` has no UI control. Analysis, sheet and thumbnail code prefer a same-stem `.LRF` proxy.
- Results include request ID, timing, cache/backend metadata, and errors; stale results are ignored by the app.
- `osvpy.py` exposes `OsvClip` for 360 rendering and `OsvVideoClip` for flat frame decoding through the native library.
- The interactive renderer uses the same native decoders as Contact Sheet frame extraction, with yaw/pitch/FOV reframing applied only to `.OSV` inputs.

## Live EDL Playback Pipeline

Implemented by `edl_player.py`, `osv_renderer.py`, and `app_ui.py`:

1. **Audio cache (`extract_audio_aac`)**: Extracts each clip's audio once via FFmpeg (`-vn -ar 22050 -b:a 32k -ac 1 -c:a aac -movflags +faststart`) into `<project_dir>/.audioacache/<safe_stem>_<sha1_12>.m4a` (fallback: `<working_folder>/.audioacache`). Hash includes resolved path, file size, and `mtime_ns` to prevent stem collisions. Writes atomically via `.tmp.m4a` rename; sources without audio write a `.noaudio` marker.
2. **Pre-warming**: On `EDLPlayer.play(start_sec)`, the worker cancels pending scrub renders, extracts the starting segment's audio, and calls `OpenOSVRenderer.prewarm()` (which calls `render_sync(use_cache=True)` under `_render_lock`) so the native clip handle is open before audio starts. Remaining unique clip sources pre-extract audio on a background daemon thread.
3. **Audio-synced render loop**: `AudioPlayer` spawns `ffplay -nodisp -autoexit -loglevel quiet -ss <src_sec> -t <remaining>` (`CREATE_NO_WINDOW` on Windows) per segment when `keep_audio != "mute"`. The playback thread reads wall-clock elapsed time per iteration, resolves `(frame_idx, yaw, pitch, roll, fov)`, and calls `renderer.render_sync(use_cache=False)`. Target cadence is 25 fps (`40 ms`); if a render overruns, the next iteration jumps directly to the current clock time, dropping intermediate frames.
4. **Main-thread frame coalescing**: `_on_playback_frame_bg()` writes into a single slot (`_latest_playback_frame`) and schedules one `root.after(0, _paint_latest_playback_frame)` callback at a time so Tk canvas redraws cannot queue-backlog behind rendering.
5. **Debug logging**: `_debug_log()` in `app_ui.py` prints and appends timestamped `[GroupCard]`, `[AddGroupClick]`, `[GroupWorker]`, `[ApplySection]`, `[GroupFinish]`, `[Reframe]`, `[ReframeWorker]`, and `[ReframeFinish]` traces to `osv_debug.log` beside `app_ui.py`.

## LLM Providers (`llm_service.py`)

- `create_llm_service(provider, model, api_key, env_path, ollama_base_url)` returns `GeminiLLMService` or `OllamaLLMService`; both expose `generate_json(prompt, image_paths, response_schema)`.
- The app passes per-project settings (`_project_llm_kwargs`). Empty values fall back to environment variables.
- Schemas are written Gemini-style (`OBJECT`, `STRING`); Ollama gets them lowercased.
- Gemini key lookup: project value, `GEMINI_KEY`/`GEMINI_API_KEY`, then the `.env` path (`D:\Personal\.env` default).

## Configuration (environment)

| Variable | Default / use |
| --- | --- |
| `LLM_PROVIDER` | `gemini`; CLI default provider |
| `GEMINI_KEY`, `GEMINI_API_KEY` | Gemini key fallback |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` |
| `OLLAMA_BASE_URL` | `http://localhost:11434` |
| `OLLAMA_MODEL` | `gemma3:12b` |
| `OSVPY_DLL` | native library path; precedes `bin/osvpy.dll`, but a saved `~/.osv_agent_edit.json` path wins over both |
| `FFMPEG_PATH`, `FFPLAY_PATH` | tool paths; otherwise `PATH` |
| `HF_HOME`, `TORCH_HOME`, `OSV_WHISPER_SITE_PACKAGES` | Whisper/VAD cache and extra packages (`D:\Programs\...` defaults) |

## Group EDL 360° Reframing Pipeline

Implemented by `group_reframe.py`, `prompts/group_reframe_section.md`, `storyline_builder.py`, and `app_ui.py`:

1. **Stabilization pre-pass**: Both `storyline_builder.build_group_edls_from_storyline()` (default for newly created group segments) and `_finish_group_edls_worker()` / `_apply_smooth_horizon_all()` set `stab = "smooth-horizon"` (and `raw["stab"] = "smooth-horizon"`) on **all** segments of the group EDL before reframing begins. `self.stab_var` is updated if the selected segment belongs to the group.
2. **Automatic handoff**: When group analysis finishes in `_finish_group_edls_worker()`, if any included (`raw["included"] is not False`) 360° segment exists, `app_ui.py` keeps `_build_group_edls_running = True` and starts `_run_group_reframe_worker()` on a daemon thread before draining `_pending_group_edl_queue`.
3. **Pure-frame 4-yaw contact sheets**: For each included 360° section, `build_pure_4yaw_contact_sheets()` samples frames every `0.5 s` (`2 fps`) across `[in_sec, out_sec)` and renders `yaw = (0, 90, 180, 270)` horizontally in each row (`TILE_W=320`, `TILE_H=180`, `TILE_FOV=115.0`, `COL_GAP=8`, `ROW_GAP=10`, `OUTER_PAD=8`, `MAX_ROWS_PER_PAGE=12`, i.e., up to `6.0 s` per page/chunk to keep peak VLLM GPU VRAM bounded). Sheets contain **no title or text overlays**—pure video frames with clean spacing. Saved persistently under `<project_dir>/.reframe_sheets/<group_id>/` (fallback: `<working_folder>/.reframe_sheets/<group_id>/` or app directory).
4. **Continuity reference strip (section 2+ and chunk 2+)**: Starting with the second included 360° section, `build_prev_reframe_reference_sheet()` renders the last `2.0 s` (`4` frames at `0.5 s` intervals) of the previous reframed section as flat images with its applied reframe keyframes, saved in the same `.reframe_sheets/<group_id>/` directory. For multi-page sections (`> 12` rows / `> 6.0 s`), the same helper renders an intra-section `*_cXX_prev_ref.jpg` strip from the preceding chunk's ending `2.0 s`.
5. **Chunked VLLM call per page with yaw-swing retry**: `reframe_group_edl()` sends **at most one contact-sheet page plus an optional 2 s continuity strip** per `llm_service.generate_json()` call using `prompts/group_reframe_section.md` and `GROUP_REFRAME_SCHEMA` (`reasoning`, `keyframes`). Short sections (`<= 12` rows) run in a single call; longer sections run sequentially chunk by chunk with chunk-local `t_sec` shifted back to section-relative time and a `CONTINUITY NOTE` carrying the previous chunk's ending keyframe. The prompt keeps yaw pan speed `<= 60 deg/s` and holds each viewing direction for at least `2.0 s` before another meaningful yaw shift (`>= 15°`). Returned keyframes are sanitized by `_sanitize_keyframes()` and checked by `validate_yaw_transitions()` (including across chunk boundaries by prepending the previous chunk's last keyframe). On violation, each chunk retries up to `MAX_YAW_REFRAME_ATTEMPTS=2` total tries, injecting the rejection reason(s) and previous rejected keyframes via `$retry_feedback`. After merging all chunks, `validate_yaw_transitions()` runs once more on the full section; remaining violations attach `warning` to offending `ReframeKeyframe` items and record `seg.raw["reframe_yaw_warnings"]`.
6. **Live UI streaming**: Accepted keyframes are pushed to Tk via `_apply_group_section_reframed()`, followed by `_finish_group_reframe_worker()` to save the project and dequeue any pending group EDL build.
