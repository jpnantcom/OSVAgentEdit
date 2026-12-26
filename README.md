# OSVAgentEdit

Python/Tkinter desktop editor that groups DJI Osmo 360 (`.OSV`) and flat video clips into a storyline, lets a Vision LLM (Gemini or local Ollama) choose sections and 360° framing, and previews/plays the result. Projects are stored in DuckDB. Rendering uses [OpenOSV](https://github.com/Kemerd/OpenOSV) through its `osvpy` native library.

Developer/agent documentation: [`docs/README.md`](docs/README.md).

## Platform support
- **Windows:** the only platform with preview/render support. `bin/` ships Windows DLLs only.
- **Linux:** the window opens and the test suite passes, but nothing can be rendered or decoded through `osvpy` because no Linux build of it is included.
- **macOS:** not verified; no native library included.

## Requirements
- Python 3.10+ with `tkinter`
- `Pillow`, `duckdb` (`pip install -r requirements.txt`)
- `ffmpeg` on `PATH` or `FFMPEG_PATH` (needed to analyze clips)
- `ffplay` on `PATH` or `FFPLAY_PATH` (audio during playback)
- An LLM: a Gemini API key, or a running Ollama server with a vision model
- Optional, for transcripts: `numpy torch transformers accelerate huggingface_hub` (Whisper + Silero VAD; models download on first use)

## Run
Windows:
```powershell
.\run.ps1
.\run.ps1 "E:\Trip\project.duckdb"
```
Linux / macOS:
```bash
./run.sh
./run.sh /path/to/project.duckdb
```
The only accepted argument is an existing `.duckdb` project; anything else opens the start page.

## Workflow
1. On the start page choose the LLM provider, then create a project (name, footage folder containing `.OSV`/`.MP4`, save folder on a fixed local drive) or open an existing one.
2. Clips are analyzed automatically (probe, optional transcription, silence detection).
3. Press **Storyline** (left panel) to group clips by capture time, describe them and arrange story chapters.
4. **Add to Timeline** on a clip group (or **Add Chapter**) keeps/drops sections with the LLM, then reframes the kept 360° sections.
5. Adjust framing by dragging/scrolling the preview, include/exclude sections, reorder groups, press **▶ Play**.

The Gemini API key entered on the start page is saved in plain text inside the `.duckdb` file; do not share project files that contain it.

There is no video export. Importing JSON EDL files is not available from the UI.

## Tests
```bash
python -m unittest discover
```
One UI test opens a real Tk window, so a display is required.
