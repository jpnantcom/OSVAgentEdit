# Data Model and Persistence

## In-Memory Types

Defined in `project_store.py` unless noted:

- `ProjectDocument`: project name/path, working folder, ordered `sources`, ordered `edls`; computes total duration, global timeline positions, EDL ranges, and segment lookup.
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

`contact_sheet_to_edl(source_path, contact_card)` remains a deterministic conversion utility. The current Storyboard **Add To Timeline** action instead inserts the validated EDL returned by `llm_edl.generate_edl_2pass()`.

## DuckDB Project Schema (`SCHEMA_VERSION = "2"`)

- `project_meta`: key/value metadata (`name`, `schema_version`, `working_folder`, `updated_at`).
- `source_media`: ordered source records and serialized `contact_card_json`.
- `edls`: ordered EDL headers, origin path, schema kind/FPS, and serialized raw document JSON.
- `edl_sections`: ordered segment fields, including source range, reframe values, audio policy, 360 flag, and raw segment JSON.

`save_project()` ensures tables exist and replaces project rows inside a transaction. `upsert_source_media()` commits an individual analyzed source. `load_project()` reconstructs dataclasses and keyframes. `read_project_summary()` reads lightweight counts for the Start page.

## Other Local State / Caches

- `.osv_agent_edit_state.json` beside the app: recent project path and last save directory; not the authoritative project store.
- `.thumb_cache/`: source-card thumbnails, keyed by source filename stem; regenerable cache. Different folders with the same stem can collide.
- `osv_renderer.py` config under `Path.home()`: selected `osvpy.dll` path.
- Contact-sheet JSON sidecars are written under `<working_folder>/ContactSheets/`; their presence allows analysis to reuse prior event data.
