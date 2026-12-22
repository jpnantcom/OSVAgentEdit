# UI Map and Interaction Contract

## Start Page (`StartView`)

Full-window, non-modal entry view. It supports:

- Continue/open the last project, using the app state file and `read_project_summary()`.
- Browse for an existing DuckDB project.
- Create a named `.duckdb` project from a required **Footage folder** (checked recursively on-screen for `.OSV`/`.MP4` files) and a **Save location (.duckdb folder)** that defaults to the same folder. Saving `.duckdb` on removable drives (`DRIVE_REMOVABLE`), optical drives (`DRIVE_CDROM`), or connected-camera/virtual shell paths is blocked in both the picker and creation handler; **Create New Project** stays disabled until both are valid.
- Inspect or select the `osvpy.dll` engine.

Project callbacks return control to `OSVAgentEditApp`; the view does not directly orchestrate ingestion or playback. Creating a project automatically scans and loads its `working_folder` via `load_working_folder()`.

## Workspace Geometry (`OSVAgentEditApp._build_workspace_ui`)

The top appbar holds **← Home**, project title/meta, status, and **Save** (**Open Folder…** has been removed; footage folder is chosen on the Start Page when creating a project). Below the header, `_main_hpane` divides the workspace horizontally into two columns:
- **Left (30% initial width):** **Storyline** (`sb_panel`, sized via `sash_place(0, int(width * 0.30), 0)` on first `<Configure>`).
- **Right (70%):** `right_vpane` divides vertically into **Preview** (`center_panel`, top) and **Timeline** (`tl_panel`, bottom).

The former left-side Sources grid panel has been removed from the UI (`_src_canvas`, `_src_inner`, `_analysis_progress`, and `_reanalyze_btn` are `None`; status/count `StringVar`s remain headless and all callers guard widget access).

### Preview — center

- Shows the current image/render and status under a single Preview heading. Selecting a source card opens its Contact Sheet in the right Storyboard panel; the middle panel remains on Preview.
- Controls: yaw, pitch, FOV, stabilization, output size, proxy preference, and segment keyframe add/remove.
- Playback bar directly below the reframe controls: **⏮ Prev**, **▶ Play / ⏸ Pause**, **Next ⏭**, and live `fps · render ms` readout. `<space>` toggles playback when focus is not in an entry/text/combobox widget. Manual seeks stop active playback; Prev/Next continue playing when active. Playback and Prev/Next skip excluded EDL sections (`raw["included"] is False`).
- During source analysis, the current clip thumbnail is dimmed and progress text is overlaid.

### Storyline — right

- The Storyline groups are the primary panel when a project opens and when returning from a source Contact Sheet. **Storyline** creates time-proximity groups and then calls `build_overall_story_groups()` to produce `overall_narrative` and collapsible `story_groups`; **Regenerate** rebuilds both. **Group Stories** / **Regroup Stories** runs only the text-only overall narrative and story-chapter grouping pass on existing `time_groups`.
- When `project.storyline_plan["story_groups"]` is present, the Storyline panel renders collapsible story-group headers (`▼ Dec 6-7 : Departure (N)`) with right-aligned **Add Chapter** (queues all unadded, non-excluded member `group_id`s sequentially via `_pending_group_edl_queue`), narrative text when expanded, and indented member clip group cards with a left accent bar (`indented=True`) that keep their **Add to Timeline** buttons. Inside an expanded non-excluded chapter, a full-width **✂ Split chapter** bar (`kind: "split_bar"`) appears above each clip group after the first; clicking it calls `_split_story_group_before()` to split the chapter into two consecutive chapters and persist via `_save_project_quietly()`. Clip groups listed in `excluded_groups` by `build_overall_story_groups()` are stored in `story_groups` with `excluded: True` and `exclude_reason`, default to collapsed in the UI with a muted/error accent and visible `Removed: <reason>` text (omitting **Add Chapter**), and reveal their member clip group card with **Add to Timeline** when expanded so the user can override. Clicking a header label/chevron (or an excluded group's reason) toggles collapse via `_collapsed_story_groups`. When `story_groups` is empty, the panel falls back to the flat list of clip group cards.
- Each clip group card is collapsible via its clickable header chevron (`▶`/`▼`, tracked in `_collapsed_clip_groups`; excluded groups default to collapsed on load). Active cards show **Add to Timeline** and **Exclude** on the right; clicking **Exclude** marks the clip group `excluded: True` with `exclude_reason: "User Removed"` (preserving any model-supplied reason), collapses it in place **within its chapter** (with error accent and visible `Removed: <reason>` line), and persists via `_save_project_quietly()`. Excluded clip group cards omit **Add to Timeline** and **Exclude** and show **Include** instead, which clears `excluded`/`exclude_reason` and expands the card back. When expanded, below the header is a compact location row showing the model-detected or user-specified (`user_location`) label with a **Specify location** / **Edit location** link that opens a modal dialog (pre-filled with the current/model value, supporting Save, Reset to model, and Cancel; persisted in `project.storyline_plan["time_groups"]`), followed by the group storyline and one card per clip. When `build_overall_story_groups()` runs, `user_location` is sent as `[USER-SPECIFIED LOCATION — authoritative guideline]`. Flat clips show four sampled frames at 0%, 30%, 60%, and 90% in one horizontal strip. 360 clips show four timestamp rows, each containing yaw 0°, 90°, 180°, and 270° thumbnails; analysis text follows the thumbnails.
- The Storyline list virtualizes `_storyline_display_items` (both `story_header` and `time_group` entries) in a scrollable Canvas: only visible items plus one neighboring item are mounted as Tk widgets. Scroll/resize updates the visible window; thumbnail files are loaded only for mounted clip cards. `_render_visible_storyline_groups()` stores `_storyline_group_widgets[index]` before calling `update_idletasks()`, guards with `_storyline_group_rendering`, and checks `frame.winfo_exists()` afterward; `_on_storyline_groups_canvas_configure()` defers resize rebuilds while `_storyline_group_rendering` is `True` to avoid re-entrant destruction `TclError`.
- Clicking **Add to Timeline** immediately inserts a `storyline_group_edl` placeholder card (`status: "judging"`) onto the top track with its `clips` list and `start_iso`, sorts `project.edls` chronologically by time (`_sort_project_edls_by_time()`), selects the inserted card at its sorted index, and switches the button to **Adding…** (`adding` checked before `already_added`). When the group storyline draft returns, the top track card updates immediately. As each LLM section decision returns via `on_section_judged`, the live card appends the segment, updates `<kept>/<judged>` and duration, redraws both timeline tracks, selects the newly judged section, jumps the preview playhead to its midpoint, and overlays `KEPT` or `DROPPED` with the model's reason until the next section completes. On completion, the card is finalized in place (`status: "ready"`), preserving `clips`, `source_path`, and `start_iso` and re-sorting `project.edls` by time, or removed if empty (`status: "error"` if partial on failure).
- Existing saved groups without current sample thumbnails refresh their frames from source media when the Storyline panel opens.
- Clicking a source card opens its Contact Sheet with the existing full-width **Add To Timeline** per-source action and an **↑ Storyboard** return action. The contact-sheet EDL pipeline continues to show progress inline, sorts newly inserted draft EDLs chronologically by time, and preserves its Pass 1/2/3 preview behavior.

The Contact Sheet renderer shows four yaw views for 360 media. Flat-media speech events show representative frames; flat silence uses one-second samples grouped in four-second blocks. The lower Add action is disabled when the source has no events.

### Timeline — bottom

`DualTrackTimeline` (`show_edl_view=True`) presents a two-track Storyline timeline:
- **Top track (`STORYLINE GROUPS`):** One card per group (`372×104`), showing the thumbnail, group title, status/duration (`<kept>/<total> kept`), listed clips (`Clips (N): ...`), and wrapped group analysis text. Each card includes Bootstrap 5 icon controls (rendered via `bootstrap_icons.py` from `assets/icons/*.svg` with 4× Pillow supersampling): a top-right remove button (`bi-x-lg`) to remove the group from the timeline (and flip its Storyline panel button back to **Add to Timeline**), plus left-edge (`bi-chevron-left`) and right-edge (`bi-chevron-right`) buttons to move the group before the previous or after the next group (disabled at track boundaries or while locked). Click selects a group; drag or edge arrows reorder groups.
- **Bottom track (`GROUP EDL SECTIONS`):** Displays all EDL sections for the selected group, showing each section's beat, `clip_id · in–out`, clickable `Include`/`Exclude` pill, and `DROPPED: <reason>` tag on excluded sections. While a group is in `status: "judging"` with no sections yet, it shows `Waiting for vLLM to analyze sections in this group…`. Clicking a dropped section shows its `DROPPED` reason in the Preview overlay. Transport controls step/jump the playhead in seconds or frames.

## UI State / Callback Rules

- Global source and EDL indices are owned by `OSVAgentEditApp`; view components report user actions rather than mutating the project directly.
- Storyline group state is stored in `project.storyline_plan["time_groups"]`; group EDL additions append to `project.edls`. Source Contact Sheet detail is tracked separately and its back button restores the Storyline panel.
- When analysis is active, callback handlers must respect `_analyzing_sources`; the Storyboard displays its analysis lock and timeline canvases display locked state.
- Background work communicates with Tk through `root.after(...)`. `ContactSheetView` uses a generation counter to discard stale asynchronous thumbnail completions when the selected source changes.
