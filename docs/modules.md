# Source Module Map

## Application

- [`osv_agent_edit.py`](../osv_agent_edit.py) — CLI entry point; creates Tk/TkinterDnD root and starts `OSVAgentEditApp`.
- [`app_ui.py`](../app_ui.py) — Main app controller and workspace: source scan/analysis queue, Storyline panel, group EDL and reframe workers, preview interaction, timeline callbacks, save flow, worker-to-Tk dispatch.
- [`start_view.py`](../start_view.py) — Last/open/create project start page, LLM provider settings, native library selector.
- [`timeline_view.py`](../timeline_view.py) — Canvas-based two-track timeline rendering, pointer hit-testing, drag-reorder, seek, and trim callbacks. Does not own project persistence.
- [`ui_theme.py`](../ui_theme.py) — Material 3 dark tokens, ttk styles, button/progress/segmented-bar widgets, timestamp parsing, source-card thumbnail lookup/extraction.
- [`contact_sheet_view.py`](../contact_sheet_view.py) — Scrollable native Tk Contact Sheet event renderer and async image loading. Reuses thumbnail files or renders/extracts frames.

## Domain and Persistence

- [`project_store.py`](../project_store.py) — `SourceMediaItem` and `ProjectDocument`; DuckDB schema, transactional save/load, source upsert, project summary, LLM-settings update.
- [`edl_model.py`](../edl_model.py) — `EDLDocument`, `EDLSegment`, `ReframeKeyframe`; keyframe interpolation, Contact Sheet event conversion, EDL JSON load/save.
- [`contact_card.py`](../contact_card.py) — FFmpeg media probing/audio extraction, optional Whisper/VAD transcription, repetition cleanup, silence detection, Contact Sheet JSON construction.

## Media and AI

- [`osvpy.py`](../osvpy.py) — `ctypes` wrapper for native `osvpy.dll`; `OsvClip` renders 360 views and `OsvVideoClip` decodes flat video frames.
- [`osv_renderer.py`](../osv_renderer.py) — Asynchronous latest-wins preview renderer, in-memory render cache, DLL discovery/configuration, clip reuse. Protects native clip handles with `_render_lock` so async scrubbing and synchronous playback (`prewarm()`, `render_sync(use_cache=False)`, `cancel_pending()`) share one loaded clip handle safely.
- [`edl_player.py`](../edl_player.py) — Live EDL playback controller (`EDLPlayer`), `AudioPlayer` (`ffplay -nodisp -autoexit`), and AAC cache helpers (`audio_cache_dir`, `audio_cache_path`, `extract_audio_aac`). Extracts mono 22,050 Hz / 32 kbps AAC `.m4a` into `<project_dir>/.audioacache/` (with `.noaudio` markers), pre-warms OSV before starting the wall/audio timer, skips excluded EDL sections (`raw["included"] is False`) during playback, audio pre-extraction, and `prev_segment_start()` / `next_segment_start()` navigation, and drops frames when render time exceeds the 25 fps budget.
- [`llm_service.py`](../llm_service.py) — `LLMService` protocol, `GeminiLLMService`, `OllamaLLMService`, `list_ollama_models()`, `create_llm_service()`, JSON parsing/schema normalization, model/URL environment defaults.
- [`llm_edl.py`](../llm_edl.py) — Per-clip 3-pass EDL pipeline and CLI (`generate_edl_2pass()`, `refine_edl_pass3()`); also provides `_fetch_yaw_tiles`, `_draw_strip`, `_save_pages`, `PageArtifact` to the storyline modules.
- [`storyline_agent.py`](../storyline_agent.py) — Project-wide clip selection (single pass up to 24 clips, else triage batches of 12 + assemble), plan validation, draft `EDLDocument`s, CLI. UI handlers exist but have no buttons.
- [`storyline_builder.py`](../storyline_builder.py) — Time-group storyline builder and `build_group_edls_from_storyline()`, which accepts optional `on_section_analyzing(group_id, seg)` (fired before each vLLM call with `raw["analyzing"]=True`) and `on_section_judged(group_id, seg, judged_entry)` callbacks to stream sections immediately with shimmer and replace them in place with LLM keep/skip decisions. Defaults new group EDL segments to `stab="smooth-horizon"`. Inclusion judging is text-only (`image_paths=[]`) and splits transcripts longer than `MAX_JUDGE_TRANSCRIPT_CHARS` (1,800 chars) via `_split_transcript_chunks()`, combining results with logical OR (`include = any(...)`).
- [`group_reframe.py`](../group_reframe.py) — Automatic post-analysis 360° reframing for included group EDL sections: sets `stab="smooth-horizon"` across all segments (`_apply_smooth_horizon_all()`), builds text-free 4-yaw (`0/90/180/270`) `0.5 s` (`2 fps`) contact sheets (`build_pure_4yaw_contact_sheets()`, `MAX_ROWS_PER_PAGE=12` / `6.0 s` per page), renders `2.0 s` (`4` flat reframed frames) continuity strips (`build_prev_reframe_reference_sheet()`) across both sections and intra-section chunks, saves sheets under `<project_dir>/.reframe_sheets/<group_id>/`, and calls the VLLM with **at most one contact-sheet page + optional continuity strip per request** (`reframe_group_edl()`), merging and yaw-validating keyframes across chunks.
- [`prompts/group_reframe_section.md`](../prompts/group_reframe_section.md) — Editable VLLM prompt template for per-section group 360° reframing (4-yaw column mapping, story/dialog context, continuity reference note, and explicit non-speaker-locked framing rule).
- [`prompts/`](../prompts) — Runtime `string.Template` prompts: `pass1_segments`, `pass2_reframe`, `pass3_refine` (`llm_edl`); `clip_event`, `clip_event_cont`, `group_location`, `group_draft`, `judge_section` as `storyline_*.md`, plus `storyline_overall_narrative.md` (`storyline_builder`); `storyline_single`, `storyline_triage`, `storyline_assemble` (`storyline_agent`); `group_reframe_section` (`group_reframe`).
- [`bootstrap_icons.py`](../bootstrap_icons.py) — Pillow rasterizer for the Bootstrap icons used by the timeline.
- [`assets/icons/`](../assets/icons) — Bootstrap SVG sources (`chevron-left`, `chevron-right`, `x-lg`).
- [`bin/`](../bin) — Windows DLLs: `osvpy.dll` and its runtime dependencies.
- [`EDL_Prompt.md`](../EDL_Prompt.md), [`Storyline_Prompt.md`](../Storyline_Prompt.md) — Superseded by `prompts/`; not read by code.

## Tests, Launch, Dependencies

- [`test_contact_sheet_view.py`](../test_contact_sheet_view.py) — Tests Contact Sheet frame grouping, flat/360 row layout, and event timestamp formatting.
- [`test_contact_sheet_edl.py`](../test_contact_sheet_edl.py) — Tests direct Contact Sheet event-to-EDL mapping and invalid-event rejection.
- [`test_llm_service.py`](../test_llm_service.py) — Providers with mocked HTTP and project LLM-settings round trip.
- [`test_storyline_agent.py`](../test_storyline_agent.py) — Eligibility, validation, single-pass vs map-reduce, DuckDB round trip.
- [`test_storyline_builder.py`](../test_storyline_builder.py) — Prompt loading, time grouping, contact sheets, group/EDL building with a fake LLM.
- [`test_edl_player.py`](../test_edl_player.py) — Tests `.audioacache` path resolution, hash collision avoidance, prev/next navigation, and pre-warm/finish playback lifecycle.
- [`test_ui_add_group.py`](../test_ui_add_group.py) — Real Tkinter UI test (`root.mainloop()` + `root.after()`) verifying immediate `storyline_group_edl` placeholder insertion, `"Adding…"` button state, live section streaming, and finalization.
- [`run.ps1`](../run.ps1) / [`run.sh`](../run.sh) — Launchers; PowerShell launcher installs required manifest dependencies when absent.
- [`requirements.txt`](../requirements.txt) — Required Pillow and DuckDB; optional drag/drop and Whisper packages are listed as comments.
- [`README.md`](../README.md) — User-facing short overview and launch instructions.

Run the suite with `python -m unittest discover` (needs a display for the Tk UI test, which also appends to `osv_debug.log`). Baseline is Python 3.10+ with Tkinter; rendering additionally requires a platform-matching `osvpy` library.

## Change Placement Heuristics

- UI interaction/state coordination: `app_ui.py`; reusable start-page UI: `start_view.py`.
- Pure EDL transformations or timeline data semantics: `edl_model.py`.
- DuckDB schema and serialization: `project_store.py`.
- Contact Sheet presentation/loading: `contact_sheet_view.py`; event generation/transcription: `contact_card.py`.
- Native decoding boundary: `osvpy.py`; async render scheduling/cache: `osv_renderer.py`.
- LLM transport: `llm_service.py`; prompt wording: `prompts/`; storyline grouping/judging: `storyline_builder.py`; group reframing: `group_reframe.py`.
