# StorylineAgent Implementation Plan (LLM-Oriented Spec)

> **Status (checked against commit 83ece9e): partially implemented. The body below is the original plan, not a description of the code.**
> - Implemented: `storyline_agent.py` (CLI, single-pass and map-reduce, validator, draft EDLs), `storyline_plan` persistence in `project_store.py`, draft-card rendering in `timeline_view.py`, worker/batch/in-place-upgrade handlers in `app_ui.py`, `test_storyline_agent.py`.
> - Not wired: no **Build Storyline**, **Generate EDL** or **Generate All Drafts** buttons exist (`_build_storyline_btn` is referenced but never created), so the UI flow cannot run.
> - Diverges: prompts are in `prompts/storyline_*.md` (not `Storyline_Prompt.md`); calls go through `llm_service.py` (Gemini or Ollama).
> - Not covered by tests: in-place draft upgrade.
> - The UI's **Storyline** button is a different feature (`storyline_builder.py`, see [pipelines](pipelines.md)).

## 1. Objective & Scope

Add a **StorylineAgent** stage before the existing per-clip EDL/reframe pipeline (`llm_edl.generate_edl_2pass()`).

Goal:
1. Vision LLM inspects **all analyzed source clips** in the current `ProjectDocument` (compact visual contact strips + metadata/transcript manifest).
2. Selects **only meaningful clips** that contribute to a coherent story (explicitly dropping redundant, shaky/dead, duplicate, or off-story clips).
3. Orders those selected clips into the **top timeline track** (`DualTrackTimeline` / `CLIP OVERVIEW` backed by `ProjectDocument.edls`).
4. Leaves each selected clip ready to be handed off (individually or in batch) to the existing per-clip EDL + 360° reframe pipeline (`generate_edl_2pass()`), updating that top-track entry **in place** while preserving order and `edl_id`.

Out of scope for v1:
- Do **not** alter `contact_card.py` ASR/VAD extraction or `EDL_Prompt.md` Passes 1–3.
- Do **not** break `SCHEMA_VERSION = "2"` DuckDB compatibility.
- Do **not** add mandatory dependencies to `requirements.txt` (reuse `Pillow`, `duckdb`, stdlib `urllib.request`).
- Do **not** remove manual **Add To Timeline** from Contact Sheet view.

---

## 2. Current Codebase Touchpoints (Verified)

| File | Current Role | Relevant Symbols / Behavior |
|---|---|---|
| `project_store.py` | Data model & DuckDB persistence (`SCHEMA_VERSION = "2"`) | `ProjectDocument`, `SourceMediaItem`, `edls` table (`edl_id, name, source_json_path, schema_kind, default_fps, order_index, raw_json`), `edl_sections`, `source_media`, `project_meta` (KV), `save_project()`, `load_project()` |
| `edl_model.py` | EDL structures | `EDLDocument(path, segments, raw, media_root, default_fps, schema_kind, edl_id, name)`, `EDLSegment`, `ReframeKeyframe` |
| `llm_edl.py` | Shared Gemini 2/3-pass EDL pipeline & CLI | `DEFAULT_GEMINI_MODEL`, `DEFAULT_ENV_PATH`, `load_gemini_key()`, `_call_gemini_json()`, `_fetch_yaw_tiles()`, `_draw_strip()`, `_save_pages()`, `_load_font()`, `compact_contact_card_json()`, `generate_edl_2pass()`, `PageArtifact` |
| `EDL_Prompt.md` | Prompt templates for Passes 1–3 | Loaded via `_load_prompt_template(pass_name)` parsing `## <Section>` headers with `string.Template` (`$var`) |
| `timeline_view.py` | Bottom dual-track canvas | `DualTrackTimeline`; `_draw_top()` draws 1 fixed-width card (`224x70`) per `project.edls` item, gets thumb via `first_source = next((seg.source_path for seg in doc.segments if seg.source_path), "")`; `_draw_bottom()` already handles empty `doc.segments` |
| `app_ui.py` | Main Tk controller | `OSVAgentEditApp`, `_analyzing_sources`, `_llm_edl_running`, `_llm_edl_draft_id`, `_upsert_llm_draft()`, `_rebuild_storyboard_tree()`, `_on_timeline_select_edl()`, `_on_timeline_reorder_edl()`, `_add_contact_sheet_to_timeline()`, `_save_project()`, `_analysis_stop` |

Important existing nuances to handle:
- `llm_edl.generate_edl_2pass()` currently returns `EDLDocument(path=None, ...)` (safe in `project_store.save_project()` because line 273 checks `str(doc.path) if doc.path else ""`, and `app_ui._rebuild_storyboard_tree()` line 1339 checks `doc.path.stem if doc.path else doc.name`).
- `llm_edl._fetch_yaw_tiles()` caches an open `OsvClip`/`OsvVideoClip` inside `clip_holder`; **always create a fresh `clip_holder` per source clip and close it in a `finally:` block**.
- Existing `contact_card` schema (`schema_version: 2`) provides: `clip_id`, `capture_date`, `capture_time`, `duration_sec`, `format`, `source_file`, `proxy_file`, `has_audio`, `video_size`, `speech_duration_sec`, `silence_duration_sec`, `events[]` (`event_number`, `kind`, `start_sec`, `end_sec`, `duration_sec`, `transcript_clean`, `transcript_raw`).
- Worker-thread contract: **never touch Tk widgets from daemon threads**; always marshal via `self.root.after(0, ...)`. Check `self._analysis_stop` and `self.project is not target_project` before mutating UI/model state.
- Secret hygiene: never print, log, or persist `GEMINI_KEY` / `GEMINI_API_KEY`.

---

## 3. Architecture & New Files

Add two new files and make minimal targeted edits to existing files:

### New files
1. `storyline_agent.py` — Pure pipeline + CLI module (no Tkinter imports).
   - Visual page builder (project-wide compact contact strips).
   - Manifest compaction.
   - Single-pass and chunked Map-Reduce Gemini orchestration.
   - Deterministic validator & converter to draft `EDLDocument` objects.
   - Optional standalone CLI (`python storyline_agent.py <project.duckdb> ...`) for headless testing and prompt iteration.
2. `Storyline_Prompt.md` — Editable `string.Template` prompt sections parallel to `EDL_Prompt.md`:
   - `## Storyline Single`
   - `## Storyline Triage` (Map stage when clip count exceeds single-pass threshold)
   - `## Storyline Assemble` (Reduce stage combining triage results across all batches)
3. `test_storyline_agent.py` — Focused `unittest` suite (offline, mocked LLM responses).

### Modified files (minimal diffs)
1. `llm_edl.py` — Optionally add `prompt_path: Path | None = None` to `_load_prompt_template()` (or keep a small helper in `storyline_agent.py` and import `_call_gemini_json`, `_fetch_yaw_tiles`, `_draw_strip`, `_save_pages`, `load_gemini_key`, `DEFAULT_GEMINI_MODEL`, `DEFAULT_ENV_PATH`, `PageArtifact`). Prefer reusing `llm_edl` helpers without changing existing Pass 1–3 behavior.
2. `timeline_view.py` — Render draft `storyline_clip` cards cleanly on the top track (thumbnail fallback to `doc.raw["source_path"]`, draft badge, role/estimated duration label) and show storyline rationale in the bottom track when `doc.segments` is empty.
3. `app_ui.py` — Wire **Build Storyline** action, progress/lock state (`_storyline_running`), in-place draft-to-EDL upgrade, and optional **Generate All Draft EDLs** sequential runner.
4. `project_store.py` — Optional: add read/write helpers for `project_meta["storyline_plan_json"]` (no table changes required).
5. `docs/` — After implementation, update `docs/architecture.md`, `docs/data-model.md`, `docs/modules.md`, `docs/pipelines.md`, and `docs/ui.md`.

---

## 4. Data Model & Persistence (Zero Breaking Schema Changes)

### 4.1 Representing Selected Clips on the Top Track
Store each StorylineAgent-selected clip in `ProjectDocument.edls` as an `EDLDocument`:

```python
EDLDocument(
    path=Path(src.file_path),          # Resolved source media path
    segments=[],                       # Empty until per-clip EDL/reframe runs
    raw={
        "pipeline": "storyline_agent_v1",
        "source_uid": src.source_uid,
        "source_path": src.file_path,
        "clip_id": src.clip_id,
        "estimated_duration_sec": float(src.duration_sec or 0.0),
        "storyline": {
            "status": "pending_edl",   # "pending_edl" | "generating_edl" | "edl_ready" | "error"
            "clip_ref": "C03",
            "order_index": 0,
            "story_role": "establishing",  # hook|establishing|action|dialogue|transition|b_roll|closing
            "story_score": 8,              # 0..10 integer
            "story_reason": "...",
            "visual_summary": "...",
            "target_duration_hint_sec": 8.0,
            "error_text": "",
        },
    },
    default_fps=float(contact_card.get("fps") or 50.0),
    schema_kind="storyline_clip",
    edl_id=f"edl_{uuid.uuid4().hex[:8]}",
    name=src.clip_id or Path(src.file_path).stem,
)
```

Why this fits the existing repo:
- `edls` table already stores `schema_kind` and `raw_json` (`VARCHAR`), so `save_project()` / `load_project()` persist and restore everything with **zero DuckDB migration**.
- `DualTrackTimeline` drag-reorder already mutates `project.edls` order and saves it.
- When `generate_edl_2pass()` later completes for that clip, we **preserve** `edl_id`, `raw["storyline"]` (updating `status="edl_ready"`), and `order_index`, populate `segments`, and switch `schema_kind = "edl"`.

### 4.2 Storing Full Storyline Run Report (Including Excluded Clips)
Persist the latest run output in `project_meta` under key `"storyline_plan_json"` (via a small optional field `storyline_plan: dict[str, Any]` on `ProjectDocument`, serialized in `save_project()` / restored in `load_project()`).

Payload shape:
```json
{
  "version": 1,
  "model": "gemini-3.5-flash-lite",
  "mode": "single_pass",
  "created_at": "2026-12-20T12:00:00+00:00",
  "story_arc": "Brief 1-3 sentence narrative summary of the assembled sequence.",
  "user_goal": "",
  "selected_clips": [
    {
      "clip_ref": "C03",
      "source_uid": "src_...",
      "clip_id": "CAM_20261201_003",
      "story_role": "establishing",
      "story_score": 8,
      "visual_summary": "...",
      "reason": "...",
      "target_duration_hint_sec": 8.0
    }
  ],
  "excluded_clips": [
    {
      "clip_ref": "C02",
      "source_uid": "src_...",
      "clip_id": "CAM_20261201_002",
      "story_score": 2,
      "reason": "Duplicate angle of lobby with no speech or motion."
    }
  ]
}
```

Backward compatibility: older `.duckdb` projects without `"storyline_plan_json"` load with `project.storyline_plan = {}`.

---

## 5. Visual Sampling & Scaling Strategy

### 5.1 Input Clip Eligibility
- Include sources with `src.status in ("ready", "ready_warn")` and a valid `contact_card` (or existing file).
- Sort input clips deterministically by `(capture_date, capture_time, filename)` (missing capture metadata sorts after dated clips by `filename`).
- Assign stable short references `C01`, `C02`, ..., `C{N:02d}` for compact LLM output and reliable mapping back to `source_uid`.

### 5.2 Visual Digest Strip Per Clip
Reuse `llm_edl._fetch_yaw_tiles()`, `_draw_strip()`, and `_save_pages()`.

- **360° clips** (`.osv` or `format == "360"`):
  - Sample **1 panoramic 4-yaw strip** (`0°, 90°, 180°, 270°`) at a representative timestamp:
    - Prefer midpoint of the **longest speech event** if any speech event exists; otherwise clip midpoint `duration_sec * 0.5`.
  - Tile size: `tile_w=240, tile_h=135` (keeps a 4-yaw row at `~980x170` px).
- **Flat clips** (`.mp4`, `.mov`, etc.):
  - Sample **3 timestamps** (`15%`, `50%`, `85%` of `duration_sec`) rendered side-by-side into 1 strip (`tile_w=320, tile_h=180` or `240x135`).
- **Strip header text** (drawn by `_draw_strip()`):
  - `C{idx:02d} | {clip_id} | {date} {time} | {dur:.1f}s | {fmt} | sp={speech_dur:.1f}s | {transcript_excerpt[:45]}`
- **Page packing**:
  - `rows_per_page=5`, JPEG `quality=74`.
  - Each page is saved inside a `TemporaryDirectory` (or caller-provided `work_dir` in CLI mode).
  - Always close `clip_holder["clip"]` / `clip_holder["video_clip"]` inside `finally:` per clip.

### 5.3 Compact Manifest JSON (Per Clip)
```python
def compact_clip_manifest_entry(clip_ref: str, src: SourceMediaItem) -> dict[str, Any]:
    card = src.contact_card or {}
    events = card.get("events") or []
    speech_texts = [
        str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
        for ev in events
        if str(ev.get("kind") or "").lower() == "speech"
    ]
    joined = " | ".join(t for t in speech_texts if t)
    return {
        "clip_ref": clip_ref,
        "clip_id": src.clip_id or Path(src.file_path).stem,
        "filename": src.filename,
        "capture_date": str(card.get("capture_date") or ""),
        "capture_time": str(card.get("capture_time") or ""),
        "duration_sec": round(float(src.duration_sec or card.get("duration_sec") or 0.0), 2),
        "speech_duration_sec": round(float(src.speech_duration_sec or 0.0), 2),
        "silence_duration_sec": round(float(src.silence_duration_sec or 0.0), 2),
        "format": src.media_format or str(card.get("format") or ""),
        "has_audio": bool(src.has_audio),
        "event_count": len(events),
        "transcript_excerpt": joined[:220],
    }
```

### 5.4 Single-Pass vs Map-Reduce Threshold
- **Single-pass mode** (default when `len(clips) <= single_pass_max_clips`, default `24`):
  - Send **all** JPEG storyline pages + full manifest JSON in one `_call_gemini_json()` call using `## Storyline Single`.
- **Map-Reduce mode** (when `len(clips) > 24`):
  - **Stage A (Triage):** Split clips into chronological batches of `batch_size = 12` clips. For each batch, send that batch's JPEG pages + batch manifest to `## Storyline Triage`. Each clip gets: `clip_ref`, `keep_candidate: bool`, `story_score: 0..10`, `suggested_role`, `visual_summary`, `reason`.
  - **Stage B (Assemble):** Send all Stage A text results (manifest + triage scores/summaries, no heavy images needed) to `## Storyline Assemble` to select the final ordered storyline and populate `story_arc`, `selected_clips`, and `excluded_clips`.

---

## 6. Gemini JSON Schemas

Use `responseMimeType: "application/json"` + `responseSchema` via `llm_edl._call_gemini_json()`.

### `STORYLINE_SINGLE_SCHEMA` & `STORYLINE_ASSEMBLE_SCHEMA`
```python
STORYLINE_PLAN_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "story_arc": {"type": "STRING"},
        "selected_clips": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "clip_ref": {"type": "STRING"},
                    "story_role": {"type": "STRING"},
                    "story_score": {"type": "INTEGER"},
                    "visual_summary": {"type": "STRING"},
                    "reason": {"type": "STRING"},
                    "target_duration_hint_sec": {"type": "NUMBER"},
                },
                "required": ["clip_ref", "story_role", "story_score", "visual_summary", "reason"],
            },
        },
        "excluded_clips": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "clip_ref": {"type": "STRING"},
                    "story_score": {"type": "INTEGER"},
                    "reason": {"type": "STRING"},
                },
                "required": ["clip_ref", "story_score", "reason"],
            },
        },
    },
    "required": ["story_arc", "selected_clips", "excluded_clips"],
}
```

### `STORYLINE_TRIAGE_SCHEMA` (Map Stage)
```python
STORYLINE_TRIAGE_SCHEMA: dict[str, Any] = {
    "type": "OBJECT",
    "properties": {
        "clips": {
            "type": "ARRAY",
            "items": {
                "type": "OBJECT",
                "properties": {
                    "clip_ref": {"type": "STRING"},
                    "keep_candidate": {"type": "BOOLEAN"},
                    "story_score": {"type": "INTEGER"},
                    "suggested_role": {"type": "STRING"},
                    "visual_summary": {"type": "STRING"},
                    "reason": {"type": "STRING"},
                },
                "required": ["clip_ref", "keep_candidate", "story_score", "suggested_role", "visual_summary", "reason"],
            },
        }
    },
    "required": ["clips"],
}
```

---

## 7. Prompt Design (`Storyline_Prompt.md`)

Template placeholders use Python `string.Template` (`$name`). Keep wording focused on editorial curation rather than technical reframing (reframing happens later in Passes 2–3).

Key editorial criteria to instruct in all three sections:
- Select only clips that advance the story, establish place/mood, capture genuine dialogue/reaction, or show key action.
- Exclude: accidental/pocket starts, shaky floor/sky shots, dead-air duplicates of an already-chosen moment, blurry/underexposed clips, and filler with no narrative value.
- Maintain natural chronological progression unless a short, strong cold-open `hook` clearly improves pacing.
- Allowed `story_role` enum: `hook`, `establishing`, `action`, `dialogue`, `transition`, `b_roll`, `closing`.
- Optional `$user_goal` parameter (e.g., `"2-minute Osaka day 1 travel vlog"` or empty string for general best story).
- Require every valid input `clip_ref` to appear in **either** `selected_clips` or `excluded_clips` (never invent new refs, never duplicate a ref).

---

## 8. Deterministic Validation & Post-Processing

In `storyline_agent.validate_storyline_plan(raw_result, ref_to_source)`:
1. Build `allowed_roles = {"hook", "establishing", "action", "dialogue", "transition", "b_roll", "closing"}`.
2. Iterate `raw_result.get("selected_clips")`:
   - Normalize `clip_ref = str(item.get("clip_ref") or "").strip().upper()`.
   - Drop if `clip_ref` not in `ref_to_source`.
   - Drop if already seen (strictly 1 top-track card per source clip in v1).
   - Clamp `story_score` to `[0, 10]`.
   - Fallback unknown `story_role` to `"b_roll"`.
   - Clamp `target_duration_hint_sec` to `[0.0, src.duration_sec]` if provided.
3. Iterate `raw_result.get("excluded_clips")`:
   - Keep only known `clip_ref`s not in `selected_set` and not already seen.
4. For any input `clip_ref` omitted by the LLM from both lists:
   - Append to `excluded_clips` with `reason="Not selected by StorylineAgent"` and `story_score=0`.
5. Return `(validated_plan_dict, draft_edl_docs)` where `draft_edl_docs` preserves the exact validated order of `selected_clips`.

---

## 9. UI & Workflow Integration

### 9.1 `timeline_view.py` (`DualTrackTimeline`)
In `_draw_top()`:
- Thumbnail source fallback:
  ```python
  first_source = next((seg.source_path for seg in doc.segments if seg.source_path), "")
  if not first_source:
      first_source = str((doc.raw or {}).get("source_path") or "")
  ```
- Card subtitle & badge:
  - When `doc.schema_kind == "storyline_clip"` and `not doc.segments`:
    - Top accent bar uses a distinct muted/draft color (or status-driven: `warning` while `generating_edl`, `error` on failure, `primary` for `pending_edl`).
    - Second line text: `f"{role.upper()} · Draft (~{est_dur:.0f}s)"` (or `Generating…` / `Error`).
  - When `doc.segments` is populated: keep existing `f"{doc.total_duration_sec:.1f}s · {len(doc.segments)} slice(s)"`.

In `_draw_bottom()`:
- When selected EDL has `doc.schema_kind == "storyline_clip"` and `not doc.segments`:
  - Show centered summary text: role, reason, and `"Draft clip — click 'Generate EDL' in Storyboard to run per-clip EDL & 360° reframe."`

### 9.2 `app_ui.py` (`OSVAgentEditApp`)
1. **State flag**: `self._storyline_running = False` alongside `self._llm_edl_running`.
   - Disable **Build Storyline**, **Add To Timeline**, **Generate EDL**, **Remove**, and timeline editing while any analysis/LLM job runs.
2. **Trigger UI**:
   - In the global **STORYBOARD** panel header or just below `self.details_text` in `self._sb_content`:
     - Add **Build Storyline** button (optional dialog/entry for brief `story_goal` text).
     - Add **Generate EDL** button (enabled when a `storyline_clip` draft is selected) and **Generate All Drafts** button (enabled when `>= 1` `storyline_clip` draft exists).
     - When a `storyline_clip` is selected in the top track or Storyboard tree, show its `story_role`, `story_score`, `visual_summary`, and `story_reason` in `self.details_text`.
3. **Existing timeline conflict handling**:
   - If `self.project.edls` is non-empty when **Build Storyline** is clicked, ask the user (`Replace` / `Cancel`) before starting (or before committing) so manual work is never silently wiped.
4. **In-place hand-off to `generate_edl_2pass()`**:
   - Update `_upsert_llm_draft()` (or add `_find_storyline_draft_idx(project, source_path)`):
     - If the user runs **Add To Timeline** (from Contact Sheet) or **Generate EDL** (from a draft card on the top track) and a `storyline_clip` draft already exists for that `source_path`:
       - Replace that draft **in place** (preserve `edl_id`, `order_index`, and `raw["storyline"]` with `status="edl_ready"`), populate `segments`, set `schema_kind="edl"`.
       - Do **not** append a duplicate clip to the top track.
   - Sequential **Generate All Drafts** runner:
     - Iterates over all `edl` entries where `schema_kind == "storyline_clip"` and `not doc.segments`.
     - For each draft: sets `raw["storyline"]["status"] = "generating_edl"`, runs `generate_edl_2pass()`, updates the entry in place, saves project after each completed clip, and continues (marking failed clips `status = "error"` with `error_text` without aborting the rest unless cancelled/project changed).
5. **UI thread safety**:
   - Use `self._queue_llm_progress` (or a dedicated `_queue_storyline_progress`) calling `self.root.after(0, ...)`.
   - Always guard completion callbacks with `if self.project is not target_project: return`.

---

## 10. Recommended Implementation Sequence

1. **Create `Storyline_Prompt.md`** with `## Storyline Single`, `## Storyline Triage`, `## Storyline Assemble`.
2. **Create `storyline_agent.py`**:
   - Prompt loader (reads `Storyline_Prompt.md`).
   - `compact_clip_manifest_entry()` & deterministic chronological sorter.
   - `build_storyline_pages()` reusing `llm_edl._fetch_yaw_tiles`, `_draw_strip`, `_save_pages`.
   - `validate_storyline_plan()` & `plan_to_draft_edls()`.
   - `build_storyline()` orchestrating single-pass vs map-reduce with `on_progress` callback.
   - CLI entry point for headless testing against an existing `.duckdb` project.
3. **Update `project_store.py`**:
   - Add `storyline_plan: dict[str, Any] = field(default_factory=dict)` to `ProjectDocument`.
   - Persist/load `project_meta["storyline_plan_json"]` safely (backward compatible).
4. **Update `timeline_view.py`**:
   - Thumbnail fallback to `doc.raw["source_path"]`.
   - Draft card visuals (`role · Draft (~Xs)`) and empty-draft bottom-track message.
5. **Update `app_ui.py`**:
   - Add `_storyline_running`, **Build Storyline**, **Generate EDL**, **Generate All Drafts** controls.
   - Wire in-place draft upgrade into `_upsert_llm_draft()` / `_generate_contact_sheet_edl()`.
   - Display storyline rationale & excluded-clip count in Storyboard panel.
6. **Add `test_storyline_agent.py`** covering:
   - Manifest compaction and chronological ordering (including missing dates).
   - Single-pass vs Map-Reduce batching boundaries (`24` vs `25` clips).
   - Validator behavior: hallucinated `clip_ref` dropped, duplicate `clip_ref` deduped, omitted clips moved to `excluded_clips`, invalid role normalized, score clamped.
   - Draft `EDLDocument` creation and DuckDB round-trip (`save_project` → `load_project`).
   - In-place upgrade of a `storyline_clip` draft into a populated `EDLDocument` preserving `edl_id` and `raw["storyline"]`.
7. **Verify**:
   - Run `python -m unittest discover` in `D:\Dev\NC\OSVAgentEdit`.
   - Run `storyline_agent.py` CLI dry/live test against a real multi-clip project `.duckdb`.
   - Verify UI flow: Analyze → Build Storyline → inspect selected/excluded → drag-reorder draft → Generate EDL in place → Save → Reopen.
8. **Update existing docs** (`docs/architecture.md`, `docs/data-model.md`, `docs/modules.md`, `docs/pipelines.md`, `docs/ui.md`).

---

## 11. Failure Modes & Mitigations

| Failure / Edge Case | Handling |
|---|---|
| No analyzed sources (`ready` / `ready_warn`) | Disable **Build Storyline**; return clear inline error if invoked via CLI. |
| Large project (50–150+ clips) | Automatic Map-Reduce batching (`batch_size=12`) prevents payload/token limits. |
| `osvpy.dll` unavailable or clip unreadable | Fall back to existing thumbnail cache via `_find_existing_thumb()`; placeholder frame drawn rather than crashing the batch. |
| LLM returns 0 selected clips | Do not clear existing timeline silently; surface `story_arc` and `excluded_clips` reasons inline. |
| LLM returns hallucinated/duplicate `clip_ref` | Deterministically dropped/deduped in `validate_storyline_plan()`. |
| User switches/closes project mid-run | Completion callback checks `self.project is not target_project` and `_analysis_stop`; discards stale result. |
| Existing manual EDLs present when running StorylineAgent | Confirm **Replace / Cancel** before overwriting `project.edls`. |
| Per-clip `generate_edl_2pass()` fails during batch | Mark that card `storyline.status = "error"` with `error_text`, keep it on timeline for manual retry, continue remaining drafts. |
| API key missing or HTTP 4xx/5xx | Surface error cleanly inline without logging or exposing `GEMINI_KEY`. |
