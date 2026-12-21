# UI Map and Interaction Contract

## Start Page (`StartView`)

Full-window, non-modal entry view. It supports:

- Continue/open the last project, using the app state file and `read_project_summary()`.
- Browse for an existing DuckDB project.
- Create a named `.duckdb` project at a selected directory.
- Inspect or select the `osvpy.dll` engine.

Project callbacks return control to `OSVAgentEditApp`; the view does not directly orchestrate ingestion or playback.

## Workspace Geometry (`OSVAgentEditApp._build_workspace_ui`)

Top region is a horizontally divided pane with three zones; the bottom region is a vertically divided timeline.

### Sources — left

- Recursive source-folder selector and Re-analyze action.
- Two-column scrollable `SourceCard` grid with thumbnail, file/capture label, duration, and status badge.
- Supported extensions are `.osv`, `.mp4`, `.mov`, `.m4v`, `.mkv`, and `.avi`; `.lrf` files are proxies, not source cards.
- Selecting a source selects its card, returns the center to Preview, and opens that source’s Contact Sheet in the right Storyboard panel.
- The UI blocks source selection and timeline/storyboard editing during queued analysis.

### Preview — center

- Shows the current image/render and status under a single Preview heading. Selecting a source card opens its Contact Sheet in the right Storyboard panel; the middle panel remains on Preview.
- Controls: yaw, pitch, FOV, stabilization, output size, proxy preference, and segment keyframe add/remove.
- During source analysis, the current clip thumbnail is dimmed and progress text is overlaid.

### Storyboard — right

Two mutually exclusive views:

- **Project EDL overview:** Tree of EDL documents and their segments, selection/details, and Remove action.
- **Source Contact Sheet:** Heading `Contact Sheet for <clip>`, scrollable event sections with a colored title combining capture time, clip offset, and dialog/silence label, thumbnails, an **↑ Storyboard** return action, and a full-width **Add To Timeline** action. No thumbnail reload control or ready-count status is displayed; each event's frame-group card is the outer visual block.
- **Add To Timeline execution:** Runs the Gemini EDL pipeline on a worker thread and shows its status/progress below the Contact Sheet, beside the bottom action. The Pass 1 draft appears immediately in the main timeline, which remains visible but locked. After each Pass 2 reframe, the preview moves to the section midpoint with that exact reframe. During Pass 3, the preview follows each sample and overlays the model's issue description. Failures remain inline and change the action to **Retry** without a popup.

The Contact Sheet renderer shows four yaw views for 360 media. Flat-media speech events show representative frames; flat silence uses one-second samples grouped in four-second blocks. The lower Add action is disabled when the source has no events.

### Timeline — bottom

`DualTrackTimeline` has:

- **Clip Overview:** Fixed-width thumbnail card per EDL, click to select/inspect, drag to reorder. A horizontal scrollbar below the card row navigates projects with many EDLs.
- **EDL View:** Selected EDL slices, time ruler, keyframe markers, click/scrub, and drag-edge trim/extend. A separate horizontal scrollbar below the track navigates long EDLs; trimming is constrained by known source duration, or a bounded extension when duration is unavailable.
- Transport controls step/jump the playhead in seconds or frames.

## UI State / Callback Rules

- Global source and EDL indices are owned by `OSVAgentEditApp`; view components report user actions rather than mutating the project directly.
- Storyboard source detail is tracked separately from selected EDL/segment state. The back button restores the global project EDL view.
- When analysis is active, callback handlers must respect `_analyzing_sources`; the Storyboard displays its analysis lock and timeline canvases display locked state.
- Background work communicates with Tk through `root.after(...)`. `ContactSheetView` uses a generation counter to discard stale asynchronous thumbnail completions when the selected source changes.
