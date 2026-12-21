# Architecture and State Flow

## Runtime Composition

```text
osv_agent_edit.main()
  -> Tk / optional TkinterDnD root
  -> OSVAgentEditApp (app_ui.py)
       -> StartView (start_view.py)
       -> Sources / Preview / Storyboard / DualTrackTimeline
       -> ProjectDocument (project_store.py + edl_model.py)
       -> ContactSheetView (contact_sheet_view.py)
       -> OpenOSVRenderer worker (osv_renderer.py -> osvpy.py -> osvpy.dll)

llm_edl.py provides the shared Gemini EDL pipeline used by the UI and its command-line entry point.
```

The Tk main thread owns widgets and interactive project state. Analysis, thumbnail, and preview work runs in background threads. Workers send UI updates with `root.after(...)`; do not update Tk widgets from a worker thread.

## Ownership Boundaries

- `OSVAgentEditApp` owns the current `ProjectDocument`, selection indices, playhead, source-analysis state, LLM progress/lock state, and orchestration between views.
- `StartView` owns start-page controls but calls callbacks supplied by the app for project creation/opening and DLL selection.
- `ProjectDocument` owns ordered sources and EDLs, and calculates combined timeline offsets.
- `EDLDocument`/`EDLSegment` own editable cut and reframe state. `project_store.py` serializes these objects.
- `ContactSheetView` renders an already-analyzed source card and asynchronously loads visual thumbnails. It does not own the project or create EDLs.
- `DualTrackTimeline` draws timeline geometry and reports user actions through callbacks. `OSVAgentEditApp` applies model changes and persists them.
- `OpenOSVRenderer` owns a latest-request-wins worker, render-image cache, and `_render_lock` guarding the shared `OsvClip`/`OsvVideoClip` handle. Its caller supplies frame/reframe parameters and consumes callbacks (or calls `prewarm()` / `render_sync()` synchronously during live playback).
- `EDLPlayer` owns live EDL playback state, background audio extraction into `<project_dir>/.audioacache/`, `ffplay` subprocess lifecycle, and the audio-clock-synced render loop. It reports frames and state transitions to `OSVAgentEditApp` via callbacks marshalled with `root.after(...)`.

## Project Lifecycle

1. `osv_agent_edit.main()` passes an optional first CLI argument to `OSVAgentEditApp`.
2. An existing `.duckdb` argument opens immediately; otherwise `StartView` offers last-project, browse, and create flows.
3. A new project is a `ProjectDocument` with a `.duckdb` path and is initialized by `save_project()`.
4. Loading calls `load_project()`, rebuilds source/EDL UI, loads thumbnails asynchronously, and queues any source whose status is not `ready` or `ready_warn`.
5. Explicit Save writes project metadata, source media, EDL headers, and EDL sections in a DuckDB transaction. Some editing actions also auto-save; not all edits do. Source analysis can upsert a single source record immediately through `upsert_source_media()`.

The app’s small recent-project/UI state is separate from project data (`.osv_agent_edit_state.json` beside the app). The selected native library path is separately stored by `osv_renderer.py` under the user home directory.

## Source-Ingest Flow

1. `load_working_folder()` recursively finds supported media via `_scan_working_folder()`; `.LRF` proxies and configured output/system folders are excluded. Scans add to the current project source list rather than replacing it.
2. `ProjectDocument.add_source()` de-duplicates resolved paths and creates pending `SourceMediaItem` records.
3. `_start_analysis_queue()` marks queued work and sets the blocking gate. `_analysis_worker()` processes clips sequentially on a daemon thread.
4. For each clip, the worker extracts a card thumbnail, reuses an existing Contact Sheet JSON when allowed, or calls `build_contact_card()`.
5. The resulting card updates `SourceMediaItem`; when a project path exists it is immediately upserted into DuckDB. A Contact Sheet JSON copy is written beneath the working folder’s `ContactSheets` directory when possible.
6. Main-thread callbacks update badges/progress. The Storyboard and timeline are locked until the queue finishes; afterward the source card can open its Contact Sheet detail.

Per-file thumbnail, JSON-write, and some database errors are currently caught in the worker; do not assume every sidecar write succeeded merely because analysis UI completed. Errors that produce no usable contact events are represented on the source record.

## Timeline/Edit Flow

- External EDL JSON is parsed by `edl_model.load_edl()` and added to `ProjectDocument.edls`.
- Contact Sheet **Add To Timeline** runs `llm_edl.generate_edl_2pass()` on a worker thread. A Pass 1 draft is inserted into the visible-but-locked timeline immediately, then the same EDL is refreshed as Pass 2/3 results arrive. Progress, preview samples, and issues are marshalled to Tk with `root.after(...)`; the final EDL is saved when a project path exists.
- The shared pipeline runs Pass 1 event selection, Pass 2 360° reframing, and Pass 3 rendered-preview refinement. Flat sources report Passes 2/3 as skipped because they have no 360° framing to refine.
- EDL order and section edits live in the in-memory `ProjectDocument`; some UI handlers save automatically, but explicit Save is required to persist edits that do not auto-save.
- Playback maps a global project-timeline second to the matching EDL segment and then to an absolute source second. Preview rendering requests use that source second, segment FPS, and sampled reframe values.
