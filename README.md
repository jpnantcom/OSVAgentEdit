# OSVAgentEdit

Cross-platform desktop multi-EDL project editor and live 360° reframe previewer powered by **OpenOSV** (`osvtool`) and **DuckDB**.

## Layout
- **Left panel (Project Tree):** Displays multiple EDL scripts in a hierarchy (`EDL1` -> sections, `EDL2` -> sections, ...). Add/remove EDLs and click any section to jump to it on the combined timeline.
- **Right panel (Preview):** Live OpenOSV frame preview with real-time render latency readout, cache status, and interactive `yaw` / `pitch` / `fov` / `stab` controls.
- **Bottom panel (EDL Timeline):** Proportional section blocks across all EDLs on a shared time ruler with per-EDL color grouping, click-and-drag playhead scrubbing, and frame-step buttons.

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
