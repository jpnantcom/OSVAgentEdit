from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from llm_edl import PageArtifact
from project_store import ProjectDocument, SourceMediaItem, load_project, save_project
import storyline_agent


def _make_source(
    uid: str,
    clip_id: str,
    *,
    date: str = "2026-12-01",
    time_s: str = "09:00:00",
    duration: float = 12.0,
    fmt: str = "360",
    status: str = "ready",
    transcript: str = "Hello world",
) -> SourceMediaItem:
    ext = ".OSV" if fmt == "360" else ".MP4"
    return SourceMediaItem(
        source_uid=uid,
        file_path=f"D:/footage/{clip_id}{ext}",
        clip_id=clip_id,
        media_format=fmt,
        duration_sec=duration,
        speech_duration_sec=3.0 if transcript else 0.0,
        silence_duration_sec=max(0.0, duration - (3.0 if transcript else 0.0)),
        has_audio=bool(transcript),
        status=status,
        contact_card={
            "clip_id": clip_id,
            "capture_date": date,
            "capture_time": time_s,
            "duration_sec": duration,
            "format": fmt,
            "fps": 50.0 if fmt == "360" else 30.0,
            "events": (
                [
                    {
                        "event_number": 1,
                        "kind": "speech",
                        "start_sec": 1.0,
                        "end_sec": 4.0,
                        "duration_sec": 3.0,
                        "transcript_clean": transcript,
                    }
                ]
                if transcript
                else []
            ),
        },
    )


class StorylineAgentTests(unittest.TestCase):
    def test_select_eligible_sources_sorts_chronologically_and_skips_pending(self) -> None:
        sources = [
            _make_source("s3", "clip_late", date="2026-12-01", time_s="11:00:00"),
            _make_source("s4", "clip_nodate", date="", time_s=""),
            _make_source("s2", "clip_pending", status="pending"),
            _make_source("s1", "clip_early", date="2026-12-01", time_s="08:30:00"),
        ]
        indexed = storyline_agent.select_eligible_sources(sources)
        self.assertEqual([ref for ref, _ in indexed], ["C01", "C02", "C03"])
        self.assertEqual([s.source_uid for _, s in indexed], ["s1", "s3", "s4"])

    def test_validate_storyline_plan_dedupes_drops_hallucinations_and_tracks_omitted(self) -> None:
        s1 = _make_source("s1", "c1", duration=10.0)
        s2 = _make_source("s2", "c2", duration=8.0)
        s3 = _make_source("s3", "c3", duration=6.0)
        ref_map = {"C01": s1, "C02": s2, "C03": s3}

        raw = {
            "story_arc": "Quick morning walk.",
            "selected_clips": [
                {
                    "clip_ref": "c02",
                    "story_role": "establishing",
                    "story_score": 15,
                    "visual_summary": "Wide temple entrance",
                    "reason": "Strong opener",
                    "target_duration_hint_sec": 99.0,
                },
                {
                    "clip_ref": "C02",  # duplicate
                    "story_role": "action",
                    "story_score": 7,
                    "visual_summary": "dup",
                    "reason": "dup",
                },
                {
                    "clip_ref": "C99",  # hallucinated
                    "story_role": "hook",
                    "story_score": 9,
                    "visual_summary": "ghost",
                    "reason": "ghost",
                },
                {
                    "clip_ref": "C01",
                    "story_role": "invalid_role",
                    "story_score": -2,
                    "visual_summary": "Street shot",
                    "reason": "Context",
                },
            ],
            "excluded_clips": [
                {"clip_ref": "C02", "story_score": 1, "reason": "should not override selected"},
                {"clip_ref": "C88", "story_score": 0, "reason": "hallucinated"},
            ],
        }

        plan, drafts = storyline_agent.validate_storyline_plan(raw, ref_map, model="test-model")
        self.assertEqual([d.name for d in drafts], ["c2", "c1"])
        self.assertEqual(drafts[0].schema_kind, "storyline_clip")
        self.assertEqual(drafts[0].segments, [])
        self.assertEqual(drafts[0].raw["storyline"]["story_score"], 10)
        self.assertEqual(drafts[0].raw["storyline"]["target_duration_hint_sec"], 8.0)
        self.assertEqual(drafts[1].raw["storyline"]["story_role"], "b_roll")
        self.assertEqual(drafts[1].raw["storyline"]["story_score"], 0)

        # C03 omitted by LLM must be appended to excluded_clips
        self.assertEqual([e["clip_ref"] for e in plan["excluded_clips"]], ["C03"])

    def test_build_storyline_single_pass_vs_map_reduce_threshold(self) -> None:
        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_jpg = tmp_path / "page.jpg"
            Image.new("RGB", (64, 36), (10, 20, 30)).save(fake_jpg, format="JPEG")
            fake_page = PageArtifact(page_index=1, path=fake_jpg, labels=["C01"], size_bytes=fake_jpg.stat().st_size)

            sources_24 = [_make_source(f"s{i}", f"clip_{i:02d}", time_s=f"09:{i:02d}:00") for i in range(1, 25)]
            sources_25 = [_make_source(f"s{i}", f"clip_{i:02d}", time_s=f"09:{i:02d}:00") for i in range(1, 26)]

            with patch.object(storyline_agent, "build_storyline_pages", return_value=[fake_page]):
                fake_svc = MagicMock()
                fake_svc.provider = "gemini"
                fake_svc.model = "mock-model"
                fake_svc.generate_json.return_value = {
                    "story_arc": "Single arc",
                    "selected_clips": [
                        {
                            "clip_ref": "C01",
                            "story_role": "hook",
                            "story_score": 8,
                            "visual_summary": "Opening",
                            "reason": "Best start",
                        }
                    ],
                    "excluded_clips": [],
                }
                plan, drafts, meta = storyline_agent.build_storyline(
                    sources_24, tmp_path / "w1", llm_service=fake_svc
                )
                self.assertEqual(meta["mode"], "single_pass")
                self.assertEqual(fake_svc.generate_json.call_count, 1)
                self.assertEqual(len(drafts), 1)
                self.assertEqual(len(plan["excluded_clips"]), 23)

            call_responses = [
                {"clips": [{"clip_ref": f"C{i:02d}", "keep_candidate": True, "story_score": 7, "suggested_role": "b_roll", "visual_summary": "ok", "reason": "ok"} for i in range(1, 13)]},
                {"clips": [{"clip_ref": f"C{i:02d}", "keep_candidate": True, "story_score": 7, "suggested_role": "b_roll", "visual_summary": "ok", "reason": "ok"} for i in range(13, 25)]},
                {"clips": [{"clip_ref": "C25", "keep_candidate": False, "story_score": 2, "suggested_role": "skip", "visual_summary": "blurry", "reason": "weak"}]},
                {
                    "story_arc": "Assembled arc",
                    "selected_clips": [
                        {
                            "clip_ref": "C01",
                            "story_role": "establishing",
                            "story_score": 9,
                            "visual_summary": "Great",
                            "reason": "Strong opener",
                        }
                    ],
                    "excluded_clips": [],
                },
            ]
            fake_svc2 = MagicMock()
            fake_svc2.provider = "ollama"
            fake_svc2.model = "gemma3:12b"
            fake_svc2.generate_json.side_effect = call_responses
            with patch.object(storyline_agent, "build_storyline_pages", return_value=[fake_page]):
                plan, drafts, meta = storyline_agent.build_storyline(
                    sources_25, tmp_path / "w2", llm_service=fake_svc2
                )
                self.assertEqual(meta["mode"], "map_reduce")
                self.assertEqual(meta["provider"], "ollama")
                self.assertEqual(fake_svc2.generate_json.call_count, 4)
                self.assertEqual(len(drafts), 1)
                self.assertEqual(len(plan["excluded_clips"]), 24)

    def test_duckdb_round_trip_preserves_storyline_draft_and_plan(self) -> None:
        s1 = _make_source("s1", "CAM_001")
        plan, drafts = storyline_agent.validate_storyline_plan(
            {
                "story_arc": "Osaka arrival",
                "selected_clips": [
                    {
                        "clip_ref": "C01",
                        "story_role": "hook",
                        "story_score": 9,
                        "visual_summary": "Station gate",
                        "reason": "Energetic opening",
                    }
                ],
                "excluded_clips": [],
            },
            {"C01": s1},
            model="test-model",
        )
        proj = ProjectDocument(name="Test", sources=[s1], edls=drafts, storyline_plan=plan)
        with TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "proj.duckdb"
            save_project(proj, db_path)
            loaded = load_project(db_path)

        self.assertEqual(loaded.storyline_plan["story_arc"], "Osaka arrival")
        self.assertEqual(len(loaded.edls), 1)
        self.assertEqual(loaded.edls[0].schema_kind, "storyline_clip")
        self.assertEqual(loaded.edls[0].segments, [])
        self.assertEqual(loaded.edls[0].raw["storyline"]["story_role"], "hook")
        self.assertEqual(loaded.edls[0].raw["storyline"]["status"], "pending_edl")


if __name__ == "__main__":
    unittest.main()
