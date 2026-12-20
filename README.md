# OSVAgentEdit

Cross-platform desktop EDL viewer and live 360° reframe previewer powered by **OpenOSV** (`osvtool`).

## Layout
- **Left panel (Sources):** Load an EDL JSON, inspect unique source clips and ordered EDL segments, filter/click to jump directly to a segment.
- **Right panel (Preview):** Live OpenOSV frame preview with real-time render latency readout, cache status, and interactive `yaw` / `pitch` / `roll` / `fov` / `stab` controls you can tweak and save back to the EDL JSON.
- **Bottom panel (EDL Timeline):** Proportional segment blocks on a scrollable time ruler, click-and-drag playhead scrubbing, step frame buttons, and segment selection.

## Supported EDL Formats
- Per-clip `reframe_plan.json` (`clip`, `fps`, `segments[].yaw/pitch/roll/fov/stab`)
- Day-level `EDL.json` (`segments[].source_file`, `reframe: { yaw_deg, pitch_deg, roll_deg, fov_deg }`, `keep_audio`, `asr_cue`, `note`)

## Requirements
- Python 3.10+ (with standard-library `tkinter`)
- `Pillow` (`pip install -r requirements.txt`)
- [OpenOSV](https://github.com/Kemerd/OpenOSV) CLI (`osvtool` / `osvtool.exe`)

## Run
### Windows
```powershell
.\run.ps1
# or open an EDL directly:
python osv_agent_edit.py "E:\Osaka2026\FinalClip\test_0011\reframe_plan.json"
```

### macOS / Linux
```bash
chmod +x run.sh
./run.sh
# or:
python3 osv_agent_edit.py /path/to/EDL.json
```

## OpenOSV Discovery
`OSVAgentEdit` looks for `osvtool` in:
1. `OPENOSV_TOOL` environment variable (full executable path)
2. `OPENOSV_HOME` environment variable (`$OPENOSV_HOME/osvtool[.exe]`)
3. System `PATH`
4. Saved path in `~/.osv_agent_edit.json`
5. Common local paths (e.g. `D:\Programs\OpenOSV\osvtool.exe`)

You can also click **Set osvtool…** in the toolbar to pick the executable manually.

## Fast Scrubbing Design
- Uses `--purpose interactive --size 640x360 --no-audio` so OpenOSV skips slow clip-wide analysis during scrubbing.
- Uses a latest-wins background render queue so dragging the playhead never piles up stale subprocesses.
- Caches rendered frames in memory and a temp directory keyed by `(source, frame, yaw, pitch, roll, fov, stab, size)` so revisiting frames is near-instant (a few ms).
- Note: Cold-starting `osvtool` takes longer than a cached lookup because each CLI call opens the clip and initializes the GPU backend.
