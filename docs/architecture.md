# Architecture and State Flow

## Runtime Composition

```text
osv_agent_edit.main()
  -> Tk / optional TkinterDnD root
  -> OSVAgentEditApp (app_ui.py)
       -> StartView (start_view.py)                  project + LLM settings
       -> Storyline panel / Preview / DualTrackTimeline
       -> ProjectDocument (project_store.py + edl_model.py)
       -> storyline_builder.py                       time groups, chapters, section judging
       -> group_reframe.py                           360 keyframes per group section
       -> EDLPlayer (edl_player.py)                  playback + ffplay audio
       -> OpenOSVRenderer worker (osv_renderer.py -> osvpy.py -> osvpy.dll)

llm_service.py   provider abstraction (Gemini REST / Ollama /api/chat), used by every AI stage.
llm_edl.py       per-clip 3-pass pipeline (CLI); also supplies frame/page helpers to other AI modules.
storyline_agent.py  project-wide clip selection (CLI; UI triggers not wired).
```

The Tk main thread owns widgets and interactive project state. Analysis, thumbnail, and preview work runs in background threads. Workers send UI updates with `root.after(...)`; do not update Tk widgets from a worker thread.

## Ownership Boundaries

- `OSVAgentEditApp` owns the current `ProjectDocument`, selection indices, playhead, source-analysis state, LLM progress/lock state, and orchestration between views.
- `StartView` owns start-page controls (project create/open, LLM provider/key/model, native library path) and calls callbacks supplied by the app. It also writes LLM settings into an existing project via `update_project_llm_settings()`.
- `ProjectDocument` owns ordered sources and EDLs, and calculates combined timeline offsets.
- `EDLDocument`/`EDLSegment` own editable cut and reframe state. `project_store.py` serializes these objects.
- `ContactSheetView` renders an already-analyzed source card. It is constructed but currently unreachable from the UI.
- `DualTrackTimeline` draws timeline geometry and reports user actions through callbacks. `OSVAgentEditApp` applies model changes and persists them.
- `OpenOSVRenderer` owns a latest-request-wins worker, render-image cache, and `_render_lock` guarding the shared `OsvClip`/`OsvVideoClip` handle. Its caller supplies frame/reframe parameters and consumes callbacks (or calls `prewarm()` / `render_sync()` synchronously during live playback).
- `EDLPlayer` owns live EDL playback state, background audio extraction into `<project_dir>/.audioacache/`, `ffplay` subprocess lifecycle, and the audio-clock-synced render loop. It reports frames and state transitions to `OSVAgentEditApp` via callbacks marshalled with `root.after(...)`.

## Project Lifecycle

1. `osv_agent_edit.main()` passes an optional first CLI argument to `OSVAgentEditApp`.
2. An existing `.duckdb` argument opens immediately; otherwise `StartView` offers last-project, browse, and create flows.
3. A new project is a `ProjectDocument` with a `.duckdb` path and is initialized by `save_project()`.
4. Loading calls `load_project()`, restores the Storyline panel from `project.storyline_plan`, loads thumbnails asynchronously, and queues any source whose status is not `ready` or `ready_warn`.
5. Explicit Save writes project metadata, source media, EDL headers, and EDL sections in a DuckDB transaction. Some editing actions also auto-save; not all edits do. Source analysis can upsert a single source record immediately through `upsert_source_media()`.

The recent-project state is kept separately in `.osv_agent_edit_state.json` beside the app. The selected native library path is stored by `osv_renderer.py` in `~/.osv_agent_edit.json`.

## Source-Ingest Flow

1. `load_working_folder()` recursively finds supported media via `_scan_working_folder()` (`.osv .mp4 .mov .m4v .mkv .avi`); `.LRF` proxies and ignored directories are excluded. Scans add to the current source list.
2. `ProjectDocument.add_source()` de-duplicates resolved paths and creates pending `SourceMediaItem` records.
3. `_start_analysis_queue()` marks queued work and sets the blocking gate. `_analysis_worker()` processes clips sequentially on a daemon thread.
4. For each clip, the worker extracts a card thumbnail, reuses an existing Contact Sheet JSON when allowed, or calls `build_contact_card()`.
5. The resulting card updates `SourceMediaItem`; when a project path exists it is immediately upserted into DuckDB. A Contact Sheet JSON copy is written beneath the working folder’s `ContactSheets` directory when possible.
6. Main-thread callbacks update progress (shown over Preview). The Storyline panel and timeline are locked until the queue finishes.

Ingestion runs when a project is created, and for pending sources when a project is opened. The UI has no control to rescan the folder, add sources, or re-analyze a ready clip.

Per-file thumbnail, JSON-write, and some database errors are currently caught in the worker; do not assume every sidecar write succeeded merely because analysis UI completed. Errors that produce no usable contact events are represented on the source record.

## Timeline/Edit Flow

- Group **Add to Timeline** inserts a `storyline_group_edl` placeholder into `ProjectDocument.edls`, then a worker runs `build_group_edls_from_storyline()`, streaming sections back with `root.after(...)`. If any kept section is 360°, `_run_group_reframe_worker()` follows. See [pipelines](pipelines.md).
- Only one group EDL/reframe job runs at a time; **Add Chapter** queues group IDs in `_pending_group_edl_queue`.
- Adding a group re-sorts `project.edls` by capture time, overriding any earlier manual card order.
- Edits (reorder, remove, include/exclude, stabilization, preview drag) auto-save. Wheel FOV changes are saved only by a later save.
- Playback maps a global project-timeline second to the matching EDL segment and absolute source second, then samples reframe keyframes.
