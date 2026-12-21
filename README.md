# OSVAgentEdit

Cross-platform desktop multi-EDL project editor and live 360° reframe previewer powered by **OpenOSV** (`osvtool`) and **DuckDB**.

LLM-oriented architecture, UI, data-model, and pipeline documentation is in [`docs/README.md`](docs/README.md).

## Layout
- **Sources:** Browse analyzed clips and select a working folder for recursive ingestion.
- **Preview:** Live OpenOSV frame preview with interactive `yaw` / `pitch` / `fov` / `stab` controls.
- **Storyboard:** The project EDL overview switches to a selected source's Contact Sheet. Use **↑ Storyboard** to return to the project overview. **Add To Timeline** runs the three-pass Gemini EDL workflow with live progress; its Pass 1 draft appears in the visible-but-locked timeline. During Pass 3 the preview follows the exact samples/reframe and shows the model's issue description. Flat clips skip 360° reframing passes.
- **Timeline:** The clip overview and selected EDL slices share a two-track timeline with drag-to-reorder and slice trimming.

## DuckDB Project Format (`.duckdb`)
Projects are saved as a DuckDB database containing three tables:
- `project_meta` — project name, schema version, last updated timestamp
- `edls` — ordered list of EDL scripts (`edl_id`, `name`, `source_json_path`, `schema_kind`, `default_fps`, `order_index`, `raw_json`)
- `edl_sections` — ordered series of sections across all EDLs (`section_uid`, `edl_id`, `order_index`, `clip_id`, `source_path`, `beat`, `in_sec`, `out_sec`, `yaw`, `pitch`, `roll`, `fov`, `stab`, `keep_audio`, `transcript_cue`, `note`, `is_360`, `raw_json`)

## Supported EDL JSON Formats
- Per-clip `reframe_plan.json` (`clip`, `fps`, `segments[].yaw/pitch/roll/fov/stab`)
- Day-level `EDL.json` (`segments[].source_file`, `reframe: { yaw_deg, pitch_deg, roll_deg, fov_deg }`, `keep_audio`, `asr_cue`, `note`)

## Requirements
- Python 3.10+ (with standard-library `tkinter`)
- `Pillow` and `duckdb` (`pip install -r requirements.txt`)
- [OpenOSV](https://github.com/Kemerd/OpenOSV) CLI (`osvtool` / `osvtool.exe`)

## Run
### Windows
```powershell
.\run.ps1
# open a DuckDB project or import a JSON EDL directly:
python osv_agent_edit.py "E:\Osaka2026\FinalClip\osaka_project.duckdb"
```

### macOS / Linux
```bash
chmod +x run.sh
./run.sh
# or:
python3 osv_agent_edit.py /path/to/project.duckdb
```
