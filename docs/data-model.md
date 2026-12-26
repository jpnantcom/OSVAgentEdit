# Data Model and Persistence

## In-Memory Types

Defined in `project_store.py` unless noted:

- `ProjectDocument`: project name/path, working folder, ordered `sources`, ordered `edls`, `storyline_plan` dict, `llm_provider`/`llm_gemini_key`/`llm_ollama_model`/`llm_ollama_url`; computes total duration, global timeline positions, EDL ranges, and segment lookup.
- `SourceMediaItem`: source UUID/path, clip ID/format, duration and speech/silence totals, audio flag, analysis status/error, full Contact Sheet JSON (`contact_card`), and update timestamp.
- `EDLDocument` (`edl_model.py`): origin path, ordered segments, raw document JSON, optional media root, default FPS, schema kind, project EDL ID, and display name.
- `EDLSegment` (`edl_model.py`): source identity/range, beat/transcript, FPS, reframe defaults, stabilization/audio policy, 360 flag, keyframes, and raw segment JSON.
- `ReframeKeyframe` (`edl_model.py`): yaw/pitch/roll/FOV at `t_sec` relative to its segment, plus optional `warning: str` (omitted from JSON when empty, persisted via `raw_segment_json` in DuckDB). Angle interpolation uses the shortest yaw arc.

`ProjectDocument.segment_at(global_sec)` returns the selected segment plus an absolute source second (`seg.in_sec + local_segment_sec`). EDL timeline duration is `out_sec - in_sec`; gaps between source ranges do not add timeline time.

## Contact Sheet JSON

`contact_card.build_contact_card()` returns a dictionary (currently `schema_version: 2`) containing clip metadata and an `events` array. Relevant fields:

- Clip metadata: `clip_id`, `capture_date`, `capture_time`, `duration_sec`, `format`, `source_file`, `proxy_file`, `has_audio`, `video_size`, and warning/error fields.
- Duration totals: `speech_duration_sec` and `silence_duration_sec`.
- Event fields: `event_number`, `kind` (`speech` or `silence`), absolute source `start_sec`/`end_sec`, `duration_sec`, raw/clean transcript, transcript flags, warnings.

Speech `transcript_clean` is display guidance; `transcript_raw` is preserved. ASR is approximate and not a verified transcript. Silence events are complementary gaps computed from the clip duration and detected speech intervals.

## EDL JSON Compatibility

`edl_model.load_edl()` accepts two common shapes:

- Per-clip reframe plan: top-level `clip`, `fps`/`default_fps`, and `segments` with direct reframe fields.
- Day-level EDL: segments reference media using `source_file`, `source_path`, or `clip`, with optional nested `reframe` values.

Paths are resolved against the EDL directory and optional media root. Missing reframe values receive model defaults. `save_edl()` serializes EDL/reframe-plan-specific values; normal project saves persist the model into DuckDB rather than rewriting source EDL JSON files.

`contact_sheet_to_edl(source_path, contact_card)` is a deterministic conversion utility (tests only). `load_edl()` is used by the `llm_edl.py --refine-existing` CLI and by `app_ui.add_edl_files()`, which has no UI trigger.

## Storyline Plan and Group EDLs

`ProjectDocument.storyline_plan` (from the Storyline panel):
- `time_groups[]`: `group_id`, `header_time`, `start_iso`, `location`, optional `user_location`, `storyline`, `excluded`/`exclude_reason`, `judged_sections`, `clips[]` (`source_uid`, `clip_id`, `file_path`, `filename`, `is_360`, `duration_sec`, `event`, `landmarks`, `city_country`, thumbnail paths).
- `overall_narrative`, `story_groups[]` (`story_id`, `date_range`, `title`, `narrative`, `group_ids`, optional `excluded`/`exclude_reason`).

`storyline_agent.py` uses the same field for its own plan shape (`story_arc`, `selected_clips`, `excluded_clips`, ...). Its CLI `--apply` replaces both `storyline_plan` and `edls`.

`EDLDocument.schema_kind` values: `storyline_group_edl` (UI), `storyline_clip` (StorylineAgent draft), `edl`, `reframe_plan`.

- Group EDL `raw`: `group_id`, `header_time`, `start_iso`, `location`, `storyline`, `clips`, `source_path`, `included_count`, `total_judged`, `status` (`judging` | `reframing` | `ready` | `error`).
- Group segment `raw`: `group_id`, `section_index`, `included`, `judge_reason`, `stab`; transient `analyzing`; `reframe_yaw_warnings` when validation fails.

## DuckDB Project Schema (`SCHEMA_VERSION = "2"`)

- `project_meta`: key/value rows: `name`, `schema_version`, `working_folder`, `updated_at`, `storyline_plan_json`, `llm_provider`, `llm_gemini_key` (plain text), `llm_ollama_model`, `llm_ollama_url`.
- `source_media`: ordered source records and serialized `contact_card_json`.
- `edls`: ordered EDL headers, origin path, schema kind/FPS, and serialized raw document JSON.
- `edl_sections`: `section_uid` (PK), `edl_id`, `order_index`, `id`, `clip_id`, `source_path`, `beat`, `in_sec`, `out_sec`, `fps`, `yaw`, `pitch`, `roll`, `fov`, `stab`, `keep_audio`, `transcript_cue`, `note`, `is_360`, `raw_json` (holds keyframes).

An EDL saved with `path=None` reloads with `path` set to the `.duckdb` file.

`save_project()` ensures tables exist and replaces project rows inside a transaction. `upsert_source_media()` commits an individual analyzed source. `load_project()` reconstructs dataclasses and keyframes. `read_project_summary()` reads lightweight counts for the Start page.

## Other Local State / Caches

- `.osv_agent_edit_state.json` beside the app: recent project path and last save directory; not the authoritative project store.
- `<project dir>/.storyline_thumbs/`: source-card thumbnails (`source_thumbnails/`, keyed by filename stem, so equal stems collide) and Storyline samples (`samples/`). `.thumb_cache/` beside the app is the unsaved-project fallback.
- `<project dir>/.audioacache/`: extracted AAC audio and `.noaudio` markers.
- `<project dir>/.reframe_sheets/<group_id>/`: contact sheets sent to the reframe LLM.
- `osv_debug.log` beside the app: append-only debug trace.
- `~/.osv_agent_edit.json`: selected native library path (`osvpy_dll_path`).
- Contact-sheet JSON sidecars are written under `<working_folder>/ContactSheets/`; their presence allows analysis to reuse prior event data.
