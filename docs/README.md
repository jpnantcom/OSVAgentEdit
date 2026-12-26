# OSVAgentEdit Repository Context

Audience: coding agents and LLMs modifying this repository. These documents describe implementation boundaries and data flow; they are not end-user tutorials.

## Read Order

1. [Architecture](architecture.md) — component boundaries, ownership, and lifecycle.
2. [UI behavior](ui.md) — screens, panels, and interaction rules.
3. [Data model](data-model.md) — in-memory objects, JSON shapes, and DuckDB persistence.
4. [Processing pipelines](pipelines.md) — ingestion, contact sheets, timeline EDL, LLM EDL, and preview rendering.
5. [Module map](modules.md) — file-by-file responsibilities and entry points.

## Plan documents (not descriptions of current behavior)

- [StorylineAgent plan](StorylineAgent-Plan.md) — backend implemented; UI triggers missing. See its status header.
- [Touch / drag-to-scroll TODO](todo-touch.md) — not implemented.

## Repository Invariants

- The app is a Python/Tkinter desktop application. `osv_agent_edit.py` is the process entry point; `app_ui.py` owns the main workspace and coordinates UI actions.
- Project state is held in a `ProjectDocument` while open and persisted to a DuckDB `.duckdb` file. Contact Sheet event data is also retained in `source_media.contact_card_json`.
- Source-media event times and EDL segment `in_sec`/`out_sec` are absolute seconds in the source clip. A project timeline concatenates EDL segments by duration; it is not a source-file-time ruler.
- Reframe keyframe `t_sec` values are relative to the start of their EDL segment.
- The left panel is the **Storyline** (time groups and story chapters); Preview and Timeline are on the right.
- The only end-to-end AI flow reachable from the UI is Storyline → group **Add to Timeline** → section judging → 360° reframe. See [UI behavior](ui.md#code-present-but-unreachable-from-the-ui).
- `llm_edl.generate_edl_2pass()` (three-pass per-clip pipeline) is used by the `llm_edl.py` CLI; its UI triggers are unreachable. `edl_model.contact_sheet_to_edl()` is a deterministic utility used only by tests.
- OpenOSV integration is the `osvpy` native library wrapped by `osvpy.py` (`ctypes`), not `osvtool` subprocesses. Only Windows DLLs are bundled.
- LLM calls go through `llm_service.py` (Gemini or Ollama); the provider settings are per project.
- Prompts used at runtime are in `prompts/`. Root `EDL_Prompt.md` and `Storyline_Prompt.md` are not read by any code.
- Avoid assumptions about sample footage, drive letters, DLL availability, or optional Whisper/LLM credentials. The code has Windows drive-letter fallbacks (`D:\...`); do not add more.
- Folder scans add newly found paths to the existing project source list; they do not replace the list. `ProjectDocument.add_source()` de-duplicates resolved paths.
- Some editing actions auto-save, but not every in-memory edit does. The explicit Save action persists the full current project; source analysis upserts each completed source when possible.
- `README.md` is a short launch/overview document. If documentation and source disagree, treat current source behavior as authoritative and update the relevant docs.
