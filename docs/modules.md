# Source Module Map

## Application

- [`osv_agent_edit.py`](../osv_agent_edit.py) — CLI entry point; creates Tk/TkinterDnD root and starts `OSVAgentEditApp`.
- [`app_ui.py`](../app_ui.py) — Main app controller and workspace. Owns source scan/analysis queue, preview selection, Storyboard navigation, EDL actions, timeline callbacks, save flow, and worker-to-Tk dispatch.
- [`start_view.py`](../start_view.py) — Last/open/create project start page and DLL selector. Calls callbacks provided by the app.
- [`timeline_view.py`](../timeline_view.py) — Canvas-based two-track timeline rendering, pointer hit-testing, drag-reorder, seek, and trim callbacks. Does not own project persistence.
- [`ui_theme.py`](../ui_theme.py) — Material 3 dark tokens, ttk styles, button/progress/segmented-bar widgets, timestamp parsing, source-card thumbnail lookup/extraction.
- [`contact_sheet_view.py`](../contact_sheet_view.py) — Scrollable native Tk Contact Sheet event renderer and async image loading. Reuses thumbnail files or renders/extracts frames.

## Domain and Persistence

- [`project_store.py`](../project_store.py) — `SourceMediaItem` and `ProjectDocument`; DuckDB schema, transactional save/load, source upsert, and lightweight project summary.
- [`edl_model.py`](../edl_model.py) — `EDLDocument`, `EDLSegment`, `ReframeKeyframe`; keyframe interpolation, Contact Sheet event conversion, EDL JSON load/save.
- [`contact_card.py`](../contact_card.py) — FFmpeg media probing/audio extraction, optional Whisper/VAD transcription, repetition cleanup, silence detection, Contact Sheet JSON construction.

## Media and AI

- [`osvpy.py`](../osvpy.py) — `ctypes` wrapper for native `osvpy.dll`; `OsvClip` renders 360 views and `OsvVideoClip` decodes flat video frames.
- [`osv_renderer.py`](../osv_renderer.py) — Asynchronous latest-wins preview renderer, in-memory render cache, DLL discovery/configuration, clip reuse.
- [`llm_edl.py`](../llm_edl.py) — Shared Gemini EDL pipeline and CLI: page preparation, Pass 1 segment selection, Pass 2 360 reframing, Pass 3 preview refinement, validation/export. `app_ui.py` calls `generate_edl_2pass()` for Contact Sheet insertion.
- [`EDL_Prompt.md`](../EDL_Prompt.md) — Editable prompt templates for the three Gemini passes; `llm_edl.py` loads the named section and substitutes runtime values.

## Tests, Launch, Dependencies

- [`test_contact_sheet_view.py`](../test_contact_sheet_view.py) — Tests Contact Sheet frame grouping, flat/360 row layout, and event timestamp formatting.
- [`test_contact_sheet_edl.py`](../test_contact_sheet_edl.py) — Tests direct Contact Sheet event-to-EDL mapping and invalid-event rejection.
- [`run.ps1`](../run.ps1) / [`run.sh`](../run.sh) — Launchers; PowerShell launcher installs required manifest dependencies when absent.
- [`requirements.txt`](../requirements.txt) — Required Pillow and DuckDB; optional drag/drop and Whisper packages are listed as comments.
- [`README.md`](../README.md) — User-facing short overview and launch instructions.

Run the focused suite with `python -m unittest discover`. The package baseline is Python 3.10+ with Tkinter; native media rendering additionally requires a compatible `osvpy.dll` and its runtime DLLs.

## Change Placement Heuristics

- UI interaction/state coordination: `app_ui.py`; reusable start-page UI: `start_view.py`.
- Pure EDL transformations or timeline data semantics: `edl_model.py`.
- DuckDB schema and serialization: `project_store.py`.
- Contact Sheet presentation/loading: `contact_sheet_view.py`; event generation/transcription: `contact_card.py`.
- Native decoding boundary: `osvpy.py`; async render scheduling/cache: `osv_renderer.py`.
- Keep the UI Contact Sheet-to-EDL path independent of Gemini unless a task explicitly changes that requirement.
