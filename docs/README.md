# OSVAgentEdit Repository Context

Audience: coding agents and LLMs modifying this repository. These documents describe implementation boundaries and data flow; they are not end-user tutorials.

## Read Order

1. [Architecture](architecture.md) — component boundaries, ownership, and lifecycle.
2. [UI behavior](ui.md) — screens, panels, and interaction rules.
3. [Data model](data-model.md) — in-memory objects, JSON shapes, and DuckDB persistence.
4. [Processing pipelines](pipelines.md) — ingestion, contact sheets, timeline EDL, LLM EDL, and preview rendering.
5. [Module map](modules.md) — file-by-file responsibilities and entry points.

## Repository Invariants

- The app is a Python/Tkinter desktop application. `osv_agent_edit.py` is the process entry point; `app_ui.py` owns the main workspace and coordinates UI actions.
- Project state is held in a `ProjectDocument` while open and persisted to a DuckDB `.duckdb` file. Contact Sheet event data is also retained in `source_media.contact_card_json`.
- Source-media event times and EDL segment `in_sec`/`out_sec` are absolute seconds in the source clip. A project timeline concatenates EDL segments by duration; it is not a source-file-time ruler.
- Reframe keyframe `t_sec` values are relative to the start of their EDL segment.
- The right Storyboard panel has a project-wide EDL overview and a selected-source Contact Sheet detail view. Source-card selection changes the right panel; the center remains the preview.
- `contact_sheet_to_edl()` remains a deterministic Contact Sheet-to-EDL utility, but the UI **Add To Timeline** action uses `llm_edl.generate_edl_2pass()` and its Gemini Pass 1/2/3 pipeline. Passes 2/3 skip 360° reframing when the source is flat.
- The app’s OpenOSV integration is the `osvpy.dll` native library wrapped by `osvpy.py` (`ctypes`). It is not an `osvtool.exe`-per-frame renderer.
- Avoid assumptions about sample footage, drive letters, DLL availability, or optional Whisper/Gemini credentials. Resolve paths from project/source metadata and existing configuration.
- Folder scans add newly found paths to the existing project source list; they do not replace the list. `ProjectDocument.add_source()` de-duplicates resolved paths.
- Some editing actions auto-save, but not every in-memory edit does. The explicit Save action persists the full current project; source analysis upserts each completed source when possible.
- `README.md` is a short launch/overview document. If documentation and source disagree, treat current source behavior as authoritative and update the relevant docs.
