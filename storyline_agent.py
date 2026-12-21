from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from string import Template
from typing import Any, Callable
import uuid

from PIL import Image

from edl_model import EDLDocument
from llm_edl import (
    PageArtifact,
    _draw_strip,
    _fetch_yaw_tiles,
    _save_pages,
)
from llm_service import (
    DEFAULT_ENV_PATH,
    DEFAULT_GEMINI_MODEL,
    DEFAULT_LLM_PROVIDER,
    DEFAULT_OLLAMA_BASE_URL,
    LLMService,
    create_llm_service,
    default_model_for_provider,
)
from project_store import ProjectDocument, SourceMediaItem, load_project, save_project


PROMPTS_DIR = Path(__file__).resolve().with_name("prompts")
PROMPT_FILES: dict[str, str] = {
    "Storyline Single": "storyline_single.md",
    "Storyline Triage": "storyline_triage.md",
    "Storyline Assemble": "storyline_assemble.md",
}
ALLOWED_STORY_ROLES = frozenset(
    {"hook", "establishing", "action", "dialogue", "transition", "b_roll", "closing"}
)
DEFAULT_SINGLE_PASS_MAX_CLIPS = 24
DEFAULT_TRIAGE_BATCH_SIZE = 12


def _load_prompt_template(section_name: str, prompt_path: Path | None = None) -> Template:
    if prompt_path is not None:
        if not prompt_path.is_file():
            raise FileNotFoundError(f"Prompt file not found for '{section_name}': {prompt_path}")
        content = prompt_path.read_text(encoding="utf-8").strip()
        if not content:
            raise ValueError(f"Prompt file for '{section_name}' is empty: {prompt_path}")
        return Template(content)

    filename = PROMPT_FILES.get(section_name)
    if filename is None:
        raise ValueError(f"Unknown prompt name '{section_name}'. Expected one of: {', '.join(PROMPT_FILES)}")
    target = PROMPTS_DIR / filename
    if not target.is_file():
        raise FileNotFoundError(f"Prompt file not found for '{section_name}': {target}")
    content = target.read_text(encoding="utf-8").strip()
    if not content:
        raise ValueError(f"Prompt file for '{section_name}' is empty: {target}")
    return Template(content)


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
                "required": [
                    "clip_ref",
                    "keep_candidate",
                    "story_score",
                    "suggested_role",
                    "visual_summary",
                    "reason",
                ],
            },
        }
    },
    "required": ["clips"],
}


def _is_clip_360(src: SourceMediaItem) -> bool:
    card = src.contact_card or {}
    fmt = str(src.media_format or card.get("format") or "").upper()
    return fmt == "360" or Path(src.file_path).suffix.lower() == ".osv"


def _source_duration(src: SourceMediaItem) -> float:
    card = src.contact_card or {}
    raw = src.duration_sec if src.duration_sec is not None else card.get("duration_sec")
    try:
        return max(0.0, float(raw or 0.0))
    except (TypeError, ValueError):
        return 0.0


def _source_sort_key(src: SourceMediaItem) -> tuple[int, str, str, str]:
    card = src.contact_card or {}
    date_s = str(card.get("capture_date") or "").strip()
    time_s = str(card.get("capture_time") or "").strip()
    has_date = 0 if (date_s or time_s) else 1
    return (has_date, date_s, time_s, src.filename.lower())


def select_eligible_sources(sources: list[SourceMediaItem]) -> list[tuple[str, SourceMediaItem]]:
    """Return chronologically sorted (clip_ref, SourceMediaItem) pairs for analyzed clips."""
    eligible = [
        src
        for src in sources
        if src.status in ("ready", "ready_warn")
        and (bool(src.contact_card) or Path(src.file_path).is_file())
    ]
    eligible.sort(key=_source_sort_key)
    return [(f"C{idx:02d}", src) for idx, src in enumerate(eligible, start=1)]


def compact_clip_manifest_entry(clip_ref: str, src: SourceMediaItem) -> dict[str, Any]:
    """Build a compact JSON summary for one clip to send to the Vision LLM."""
    card = src.contact_card or {}
    events = card.get("events") or []
    speech_texts = [
        str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
        for ev in events
        if isinstance(ev, dict) and str(ev.get("kind") or "").lower() == "speech"
    ]
    joined = " | ".join(t for t in speech_texts if t)
    return {
        "clip_ref": clip_ref,
        "clip_id": src.clip_id or Path(src.file_path).stem,
        "filename": src.filename,
        "capture_date": str(card.get("capture_date") or ""),
        "capture_time": str(card.get("capture_time") or ""),
        "duration_sec": round(_source_duration(src), 2),
        "speech_duration_sec": round(float(src.speech_duration_sec or 0.0), 2),
        "silence_duration_sec": round(float(src.silence_duration_sec or 0.0), 2),
        "format": src.media_format or str(card.get("format") or ""),
        "has_audio": bool(src.has_audio),
        "event_count": len(events),
        "transcript_excerpt": joined[:220],
    }


def _representative_360_timestamp(src: SourceMediaItem) -> float:
    dur = _source_duration(src)
    card = src.contact_card or {}
    events = [
        ev
        for ev in (card.get("events") or [])
        if isinstance(ev, dict) and str(ev.get("kind") or "").lower() == "speech"
    ]
    if events:
        def _ev_dur(ev: dict[str, Any]) -> float:
            try:
                if ev.get("duration_sec") is not None:
                    return float(ev["duration_sec"])
                return max(0.0, float(ev.get("end_sec") or 0.0) - float(ev.get("start_sec") or 0.0))
            except (TypeError, ValueError):
                return 0.0

        best = max(events, key=_ev_dur)
        try:
            s = float(best.get("start_sec") or 0.0)
            e = float(best.get("end_sec") or s)
            mid = (s + e) / 2.0
            return max(0.0, min(mid, dur)) if dur > 0 else max(0.0, mid)
        except (TypeError, ValueError):
            pass
    return dur * 0.5 if dur > 0 else 0.0


def _close_clip_holder(clip_holder: dict[str, Any]) -> None:
    clip = clip_holder.get("clip")
    if clip is not None:
        try:
            clip.close()
        except Exception:
            pass
    vclip = clip_holder.get("video_clip")
    if vclip is not None:
        try:
            vclip.close()
        except Exception:
            pass


def build_storyline_pages(
    indexed_sources: list[tuple[str, SourceMediaItem]],
    out_dir: str | Path,
    *,
    prefix: str = "storyline",
    rows_per_page: int = 5,
    tile_w: int = 240,
    tile_h: int = 135,
    quality: int = 74,
    on_progress: Callable[[str], None] | None = None,
) -> list[PageArtifact]:
    """Render compact per-clip visual strips packed into multi-clip JPEG pages."""
    strips: list[tuple[str, Image.Image]] = []
    total = len(indexed_sources)

    for idx, (clip_ref, src) in enumerate(indexed_sources, start=1):
        if on_progress:
            on_progress(f"Storyline: preparing thumbnail strip {idx}/{total} ({clip_ref})…")
        card = src.contact_card or {}
        src_path = Path(src.file_path)
        clip_id = src.clip_id or src_path.stem
        is_360 = _is_clip_360(src)
        dur = _source_duration(src)
        date_s = str(card.get("capture_date") or "").strip()
        time_s = str(card.get("capture_time") or "").strip()
        dt_part = " ".join(p for p in (date_s, time_s) if p) or "no-time"
        fmt_label = "360" if is_360 else (src.media_format or "FLAT")

        events = card.get("events") or []
        first_speech = next(
            (
                str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
                for ev in events
                if isinstance(ev, dict) and str(ev.get("kind") or "").lower() == "speech"
                and str(ev.get("transcript_clean") or ev.get("transcript_raw") or "").strip()
            ),
            "",
        )
        snippet = f" | {first_speech[:42]}" if first_speech else ""
        header = f"{clip_ref} | {clip_id} | {dt_part} | {dur:.1f}s | {fmt_label} | sp={src.speech_duration_sec:.1f}s{snippet}"

        clip_holder: dict[str, Any] = {}
        try:
            if is_360:
                t_sample = _representative_360_timestamp(src)
                try:
                    tiles = _fetch_yaw_tiles(src_path, clip_id, t_sample, True, clip_holder, tile_w, tile_h)
                except Exception:
                    tiles = [(yaw, Image.new("RGB", (tile_w, tile_h), (20, 24, 34))) for yaw in (0, 90, 180, 270)]
            else:
                sample_fracs = (0.15, 0.50, 0.85) if dur >= 1.5 else (0.50,)
                tiles = []
                for frac in sample_fracs:
                    t_sample = dur * frac if dur > 0 else 0.0
                    try:
                        fetched = _fetch_yaw_tiles(src_path, clip_id, t_sample, False, clip_holder, tile_w, tile_h)
                        tiles.append(fetched[0])
                    except Exception:
                        tiles.append((None, Image.new("RGB", (tile_w, tile_h), (20, 24, 34))))
        finally:
            _close_clip_holder(clip_holder)

        strips.append((header, _draw_strip(tiles, header, tile_w, tile_h)))

    if not strips:
        return []
    return _save_pages(strips, Path(out_dir), prefix, rows_per_page=rows_per_page, quality=quality)


def _clamp_score(value: Any) -> int:
    try:
        return max(0, min(10, int(round(float(value)))))
    except (TypeError, ValueError):
        return 0


def _normalize_role(value: Any) -> str:
    role = str(value or "").strip().lower().replace("-", "_").replace(" ", "_")
    return role if role in ALLOWED_STORY_ROLES else "b_roll"


def _clamp_duration_hint(value: Any, max_dur: float) -> float:
    try:
        hint = float(value)
    except (TypeError, ValueError):
        hint = max_dur
    if hint < 0.0:
        hint = 0.0
    if max_dur > 0.0:
        hint = min(hint, max_dur)
    return round(hint, 2)


def validate_storyline_plan(
    raw_result: dict[str, Any],
    ref_to_source: dict[str, SourceMediaItem],
    *,
    provider: str = "gemini",
    model: str = DEFAULT_GEMINI_MODEL,
    mode: str = "single_pass",
    user_goal: str = "",
) -> tuple[dict[str, Any], list[EDLDocument]]:
    """Deterministically validate LLM output and build draft EDLDocument entries."""
    selected_entries: list[dict[str, Any]] = []
    excluded_entries: list[dict[str, Any]] = []
    seen_selected: set[str] = set()
    seen_excluded: set[str] = set()

    for raw_item in raw_result.get("selected_clips") or []:
        if not isinstance(raw_item, dict):
            continue
        clip_ref = str(raw_item.get("clip_ref") or "").strip().upper()
        src = ref_to_source.get(clip_ref)
        if src is None or clip_ref in seen_selected:
            continue
        seen_selected.add(clip_ref)
        dur = _source_duration(src)
        selected_entries.append(
            {
                "clip_ref": clip_ref,
                "source_uid": src.source_uid,
                "clip_id": src.clip_id or Path(src.file_path).stem,
                "story_role": _normalize_role(raw_item.get("story_role")),
                "story_score": _clamp_score(raw_item.get("story_score")),
                "visual_summary": str(raw_item.get("visual_summary") or "").strip(),
                "reason": str(raw_item.get("reason") or "").strip(),
                "target_duration_hint_sec": _clamp_duration_hint(
                    raw_item.get("target_duration_hint_sec", dur), dur
                ),
            }
        )

    for raw_item in raw_result.get("excluded_clips") or []:
        if not isinstance(raw_item, dict):
            continue
        clip_ref = str(raw_item.get("clip_ref") or "").strip().upper()
        src = ref_to_source.get(clip_ref)
        if src is None or clip_ref in seen_selected or clip_ref in seen_excluded:
            continue
        seen_excluded.add(clip_ref)
        excluded_entries.append(
            {
                "clip_ref": clip_ref,
                "source_uid": src.source_uid,
                "clip_id": src.clip_id or Path(src.file_path).stem,
                "story_score": _clamp_score(raw_item.get("story_score")),
                "reason": str(raw_item.get("reason") or "").strip(),
            }
        )

    for clip_ref, src in ref_to_source.items():
        if clip_ref not in seen_selected and clip_ref not in seen_excluded:
            excluded_entries.append(
                {
                    "clip_ref": clip_ref,
                    "source_uid": src.source_uid,
                    "clip_id": src.clip_id or Path(src.file_path).stem,
                    "story_score": 0,
                    "reason": "Not selected by StorylineAgent",
                }
            )

    plan: dict[str, Any] = {
        "version": 1,
        "provider": provider,
        "model": model,
        "mode": mode,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "story_arc": str(raw_result.get("story_arc") or "").strip(),
        "user_goal": user_goal.strip(),
        "selected_clips": selected_entries,
        "excluded_clips": excluded_entries,
    }
    drafts = plan_to_draft_edls(plan, ref_to_source)
    return plan, drafts


def plan_to_draft_edls(
    plan: dict[str, Any],
    ref_to_source: dict[str, SourceMediaItem],
) -> list[EDLDocument]:
    """Convert validated selected_clips entries into top-track draft EDLDocuments."""
    drafts: list[EDLDocument] = []
    for order_idx, item in enumerate(plan.get("selected_clips") or []):
        clip_ref = str(item.get("clip_ref") or "").strip().upper()
        src = ref_to_source.get(clip_ref)
        if src is None:
            continue
        card = src.contact_card or {}
        est_dur = _source_duration(src)
        try:
            fps = float(card.get("fps") or 50.0)
        except (TypeError, ValueError):
            fps = 50.0
        if fps <= 0:
            fps = 50.0

        drafts.append(
            EDLDocument(
                path=Path(src.file_path),
                segments=[],
                raw={
                    "pipeline": "storyline_agent_v1",
                    "source_uid": src.source_uid,
                    "source_path": src.file_path,
                    "clip_id": src.clip_id or Path(src.file_path).stem,
                    "estimated_duration_sec": round(est_dur, 2),
                    "storyline": {
                        "status": "pending_edl",
                        "clip_ref": clip_ref,
                        "order_index": order_idx,
                        "story_role": str(item.get("story_role") or "b_roll"),
                        "story_score": int(item.get("story_score") or 0),
                        "story_reason": str(item.get("reason") or ""),
                        "visual_summary": str(item.get("visual_summary") or ""),
                        "target_duration_hint_sec": float(item.get("target_duration_hint_sec") or est_dur),
                        "error_text": "",
                    },
                },
                default_fps=fps,
                schema_kind="storyline_clip",
                edl_id=f"edl_{uuid.uuid4().hex[:8]}",
                name=src.clip_id or Path(src.file_path).stem,
            )
        )
    return drafts


def build_storyline(
    sources: list[SourceMediaItem],
    work_dir: str | Path,
    *,
    user_goal: str = "",
    api_key: str | None = None,
    model: str | None = None,
    provider: str | None = None,
    ollama_base_url: str | None = None,
    llm_service: LLMService | None = None,
    single_pass_max_clips: int = DEFAULT_SINGLE_PASS_MAX_CLIPS,
    triage_batch_size: int = DEFAULT_TRIAGE_BATCH_SIZE,
    rows_per_page: int = 5,
    on_progress: Callable[[str], None] | None = None,
) -> tuple[dict[str, Any], list[EDLDocument], dict[str, Any]]:
    """Run Vision LLM StorylineAgent over analyzed clips (single-pass or map-reduce)."""
    indexed = select_eligible_sources(sources)
    if not indexed:
        raise ValueError("No analyzed source clips are ready for StorylineAgent.")

    service = llm_service or create_llm_service(
        provider,
        model=model,
        api_key=api_key,
        ollama_base_url=ollama_base_url,
    )
    work = Path(work_dir)
    ref_to_source = dict(indexed)
    goal_text = user_goal.strip() or "(none — choose the strongest natural story arc)"
    total_clips = len(indexed)
    all_pages: list[PageArtifact] = []
    triage_raw: list[dict[str, Any]] = []

    if total_clips <= max(1, int(single_pass_max_clips)):
        mode = "single_pass"
        pages = build_storyline_pages(
            indexed,
            work / "storyline_single",
            prefix="storyline_single",
            rows_per_page=rows_per_page,
            on_progress=on_progress,
        )
        all_pages.extend(pages)
        manifest = [compact_clip_manifest_entry(ref, src) for ref, src in indexed]
        if on_progress:
            on_progress(f"Storyline: analyzing {total_clips} clip(s) across {len(pages)} page(s)…")
        prompt = _load_prompt_template("Storyline Single").substitute(
            clip_count=total_clips,
            user_goal=goal_text,
            manifest_json=json.dumps(manifest, ensure_ascii=False),
        )
        raw_plan = service.generate_json(prompt, [p.path for p in pages], STORYLINE_PLAN_SCHEMA)
    else:
        mode = "map_reduce"
        batch_size = max(1, int(triage_batch_size))
        batches = [indexed[i : i + batch_size] for i in range(0, total_clips, batch_size)]
        triage_prompt_tpl = _load_prompt_template("Storyline Triage")
        triage_by_ref: dict[str, dict[str, Any]] = {}

        for b_idx, batch in enumerate(batches, start=1):
            pages = build_storyline_pages(
                batch,
                work / f"storyline_batch_{b_idx:02d}",
                prefix=f"storyline_b{b_idx:02d}",
                rows_per_page=rows_per_page,
                on_progress=on_progress,
            )
            all_pages.extend(pages)
            manifest = [compact_clip_manifest_entry(ref, src) for ref, src in batch]
            if on_progress:
                on_progress(
                    f"Storyline triage: batch {b_idx}/{len(batches)} ({len(batch)} clip(s))…"
                )
            prompt = triage_prompt_tpl.substitute(
                batch_index=b_idx,
                batch_count=len(batches),
                clip_count=len(batch),
                user_goal=goal_text,
                manifest_json=json.dumps(manifest, ensure_ascii=False),
            )
            batch_res = service.generate_json(
                prompt, [p.path for p in pages], STORYLINE_TRIAGE_SCHEMA
            )
            triage_raw.append(batch_res)
            for item in batch_res.get("clips") or []:
                if isinstance(item, dict):
                    ref = str(item.get("clip_ref") or "").strip().upper()
                    if ref:
                        triage_by_ref[ref] = item

        combined: list[dict[str, Any]] = []
        for ref, src in indexed:
            entry = compact_clip_manifest_entry(ref, src)
            tri = triage_by_ref.get(ref) or {}
            entry["triage"] = {
                "keep_candidate": bool(tri.get("keep_candidate", False)),
                "story_score": _clamp_score(tri.get("story_score", 0)),
                "suggested_role": str(tri.get("suggested_role") or "skip"),
                "visual_summary": str(tri.get("visual_summary") or ""),
                "reason": str(tri.get("reason") or ""),
            }
            combined.append(entry)

        if on_progress:
            on_progress(f"Storyline assemble: directing final timeline from {total_clips} clip summaries…")
        assemble_prompt = _load_prompt_template("Storyline Assemble").substitute(
            clip_count=total_clips,
            user_goal=goal_text,
            triage_json=json.dumps(combined, ensure_ascii=False),
        )
        raw_plan = service.generate_json(assemble_prompt, [], STORYLINE_PLAN_SCHEMA)

    plan, drafts = validate_storyline_plan(
        raw_plan,
        ref_to_source,
        provider=service.provider,
        model=service.model,
        mode=mode,
        user_goal=user_goal,
    )
    meta = {
        "mode": mode,
        "provider": service.provider,
        "model": service.model,
        "pages": [{"path": str(p.path), "bytes": p.size_bytes, "rows": len(p.labels)} for p in all_pages],
        "triage_raw": triage_raw,
        "raw_plan": raw_plan,
    }
    return plan, drafts, meta


def _main() -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Vision LLM StorylineAgent for OSVAgentEdit")
    parser.add_argument("project_db", help="Path to OSVAgentEdit .duckdb project file")
    parser.add_argument("--work-dir", default=r"D:\Programs\osv_storyline_tmp", help="Temp folder for JPEG pages")
    parser.add_argument("--out", default="", help="Optional output JSON path for storyline plan report")
    parser.add_argument("--goal", default="", help="Optional user editorial goal")
    parser.add_argument("--provider", choices=("gemini", "ollama"), default=DEFAULT_LLM_PROVIDER, help="LLM backend provider")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_BASE_URL, help="Ollama server base URL")
    parser.add_argument("--model", default="", help="Model name (defaults to GEMINI_MODEL or OLLAMA_MODEL)")
    parser.add_argument("--single-pass-max", type=int, default=DEFAULT_SINGLE_PASS_MAX_CLIPS)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_TRIAGE_BATCH_SIZE)
    parser.add_argument("--apply", action="store_true", help="Write draft storyline clips back into the project .duckdb")
    parser.add_argument("--env", default=str(DEFAULT_ENV_PATH), help="Path to .env containing GEMINI_KEY")
    args = parser.parse_args()

    project: ProjectDocument = load_project(args.project_db)
    selected_model = args.model or default_model_for_provider(args.provider)
    service = create_llm_service(
        args.provider,
        model=selected_model,
        env_path=args.env,
        ollama_base_url=args.ollama_url,
    )
    plan, drafts, meta = build_storyline(
        project.sources,
        args.work_dir,
        user_goal=args.goal,
        provider=args.provider,
        model=selected_model,
        ollama_base_url=args.ollama_url,
        llm_service=service,
        single_pass_max_clips=args.single_pass_max,
        triage_batch_size=args.batch_size,
        on_progress=lambda m: print(m, flush=True),
    )

    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(plan, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"Saved storyline plan -> {out_path}")

    if args.apply:
        project.edls = drafts
        project.storyline_plan = plan
        save_project(project, args.project_db)
        print(f"Applied {len(drafts)} draft storyline clip(s) -> {args.project_db}")

    print(
        f"Mode: {meta['mode']} | Selected: {len(plan['selected_clips'])} | "
        f"Excluded: {len(plan['excluded_clips'])} | Pages: {len(meta['pages'])}"
    )
    if plan.get("story_arc"):
        print(f"Story arc: {plan['story_arc']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
