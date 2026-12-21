from __future__ import annotations

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PIL import Image

from project_store import SourceMediaItem
from storyline_builder import (
    PROMPT_FILES,
    _load_prompt_template,
    build_clip_2s_contact_sheet,
    build_group_location_sheet,
    build_storyline_groups,
    compute_sample_timestamps,
    format_group_header_time,
    group_sources_by_time,
    parse_capture_datetime,
)


def _fake_fetcher(
    _src_path: Path,
    _clip_id: str,
    _t_sec: float,
    is_360: bool,
    _clip_holder: dict,
    tile_w: int,
    tile_h: int,
) -> list[tuple[int | None, Image.Image]]:
    if is_360:
        return [
            (0, Image.new("RGB", (tile_w, tile_h), (200, 40, 40))),
            (90, Image.new("RGB", (tile_w, tile_h), (40, 200, 40))),
            (180, Image.new("RGB", (tile_w, tile_h), (40, 40, 200))),
            (270, Image.new("RGB", (tile_w, tile_h), (200, 200, 40))),
        ]
    return [(None, Image.new("RGB", (tile_w, tile_h), (120, 140, 180)))]


class _FakeLLMService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, dict]] = []

    def generate_json(self, prompt_text: str, image_paths: list[Path], response_schema: dict, timeout_sec: int = 120) -> dict:
        self.calls.append((prompt_text, len(image_paths), response_schema))
        props = response_schema.get("properties") or {}
        if "event" in props:
            return {
                "event": f"In a Canal Street - Action seen in {len(image_paths)} page(s).",
                "landmarks": ["Glico Sign"],
                "city_country": "Osaka, Japan",
            }
        if "location" in props:
            return {"location": "Dotonbori Canal Street"}
        raise AssertionError(f"Unexpected schema: {response_schema}")


class StorylineBuilderTests(unittest.TestCase):
    def test_prompt_templates_load(self) -> None:
        for key in PROMPT_FILES:
            tpl = _load_prompt_template(key)
            self.assertTrue(tpl.template.strip())

    def test_group_sources_by_time_respects_10_minute_gap(self) -> None:
        c1 = SourceMediaItem(
            source_uid="s1",
            file_path="E:/trip/CAM_20261206150000_0001_D.OSV",
            clip_id="c1",
            media_format="360",
            duration_sec=10.0,
            contact_card={"capture_date": "2026-12-06", "capture_time": "15:00:00"},
        )
        # 9m50s after c1 ends (15:00:10 -> 15:10:00) => same group
        c2 = SourceMediaItem(
            source_uid="s2",
            file_path="E:/trip/CAM_20261206151000_0002_D.OSV",
            clip_id="c2",
            media_format="360",
            duration_sec=6.0,
            contact_card={"capture_date": "2026-12-06", "capture_time": "15:10:00"},
        )
        # 10m01s after c2 ends (15:10:06 -> 15:20:07) => new group
        c3 = SourceMediaItem(
            source_uid="s3",
            file_path="E:/trip/CAM_20261206152007_0003_D.MP4",
            clip_id="c3",
            media_format="FLAT",
            duration_sec=5.0,
        )
        c4 = SourceMediaItem(
            source_uid="s4",
            file_path="E:/trip/no_timestamp.mp4",
            clip_id="c4",
            media_format="FLAT",
            duration_sec=4.0,
        )

        groups = group_sources_by_time([c3, c1, c4, c2], gap_minutes=10.0)
        self.assertEqual(len(groups), 3)
        self.assertEqual(groups[0]["header_time"], "Dec 6, 15:00")
        self.assertEqual([c["source"].source_uid for c in groups[0]["clips"]], ["s1", "s2"])
        self.assertEqual(groups[1]["header_time"], "Dec 6, 15:20")
        self.assertEqual([c["source"].source_uid for c in groups[1]["clips"]], ["s3"])
        self.assertEqual(groups[2]["header_time"], "Unknown Time")
        self.assertEqual([c["source"].source_uid for c in groups[2]["clips"]], ["s4"])

    def test_parse_capture_datetime_and_header_format(self) -> None:
        src = SourceMediaItem(source_uid="s1", file_path="E:/trip/CAM_20261206090512_0001_D.OSV")
        dt = parse_capture_datetime(src)
        self.assertIsNotNone(dt)
        self.assertEqual(format_group_header_time(dt), "Dec 6, 09:05")

    def test_compute_sample_timestamps_every_2_seconds(self) -> None:
        self.assertEqual(compute_sample_timestamps(10.0, interval_sec=2.0), [0.0, 2.0, 4.0, 6.0, 8.0])
        self.assertEqual(compute_sample_timestamps(1.2, interval_sec=2.0), [0.6])
        self.assertEqual(compute_sample_timestamps(0.0, interval_sec=2.0), [0.0])

    def test_build_clip_2s_contact_sheet_360_quad_and_flat(self) -> None:
        c360 = SourceMediaItem(
            source_uid="s360",
            file_path="E:/trip/a.OSV",
            clip_id="a",
            media_format="360",
            duration_sec=6.0,
        )
        cflat = SourceMediaItem(
            source_uid="sflat",
            file_path="E:/trip/b.MP4",
            clip_id="b",
            media_format="FLAT",
            duration_sec=4.0,
        )
        with TemporaryDirectory() as tmp:
            tmp_p = Path(tmp)
            pages_360, thumb_360 = build_clip_2s_contact_sheet(
                c360, tmp_p / "p360", thumb_path=tmp_p / "t360.jpg", fetcher=_fake_fetcher
            )
            self.assertEqual(len(pages_360), 1)
            self.assertEqual(len(pages_360[0].labels), 3)
            self.assertTrue(thumb_360 is not None and thumb_360.is_file())
            self.assertTrue(pages_360[0].path.is_file())

            pages_flat, thumb_flat = build_clip_2s_contact_sheet(
                cflat, tmp_p / "pflat", thumb_path=tmp_p / "tflat.jpg", fetcher=_fake_fetcher
            )
            self.assertEqual(len(pages_flat), 1)
            self.assertEqual(len(pages_flat[0].labels), 2)
            self.assertTrue(thumb_flat is not None and thumb_flat.is_file())

            loc_pages = build_group_location_sheet(
                [c360, cflat], tmp_p / "loc", group_id="G01", header_time="Dec 6, 15:00", fetcher=_fake_fetcher
            )
            self.assertEqual(len(loc_pages), 1)
            self.assertEqual(len(loc_pages[0].labels), 2)

    def test_build_storyline_groups_end_to_end(self) -> None:
        c1 = SourceMediaItem(
            source_uid="s1",
            file_path="E:/trip/CAM_20261206150000_0001_D.OSV",
            clip_id="clip1",
            media_format="360",
            duration_sec=6.0,
            contact_card={"capture_date": "2026-12-06", "capture_time": "15:00:00"},
        )
        c2 = SourceMediaItem(
            source_uid="s2",
            file_path="E:/trip/CAM_20261206150500_0002_D.MP4",
            clip_id="clip2",
            media_format="FLAT",
            duration_sec=4.0,
            contact_card={"capture_date": "2026-12-06", "capture_time": "15:05:00"},
        )
        fake_llm = _FakeLLMService()
        ready_events: list[int] = []
        clip_events: list[str] = []
        loc_events: list[tuple[str, str]] = []

        with TemporaryDirectory() as tmp:
            groups = build_storyline_groups(
                [c1, c2],
                tmp,
                llm_service=fake_llm,
                fetcher=_fake_fetcher,
                on_groups_ready=lambda g: ready_events.append(len(g)),
                on_clip_done=lambda _gid, uid, _ce: clip_events.append(uid),
                on_group_location=lambda gid, loc: loc_events.append((gid, loc)),
            )

        self.assertEqual(ready_events, [1])
        self.assertEqual(clip_events, ["s1", "s2"])
        self.assertEqual(loc_events, [("G01", "Dotonbori Canal Street")])
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["header_time"], "Dec 6, 15:00")
        self.assertEqual(groups[0]["location"], "Dotonbori Canal Street")
        self.assertEqual(len(groups[0]["clips"]), 2)
        self.assertTrue(groups[0]["clips"][0]["thumb_path"])
        self.assertIn("Action seen", groups[0]["clips"][0]["event"])
        # 2 per-clip calls + 1 group location call
        self.assertEqual(len(fake_llm.calls), 3)
        # First clip uses initial prompt (no continuation context)
        self.assertNotIn("First clip context", fake_llm.calls[0][0])
        # Second clip uses continuation prompt with first & previous clip context + landmarks
        self.assertIn("First clip context", fake_llm.calls[1][0])
        self.assertIn("Previous clip context", fake_llm.calls[1][0])
        self.assertIn("Glico Sign", fake_llm.calls[1][0])
        self.assertIn("Osaka, Japan", fake_llm.calls[1][0])
        self.assertIn("In a Canal Street - Action seen", fake_llm.calls[1][0])

    def test_build_group_edls_from_storyline(self) -> None:
        from storyline_builder import build_group_edls_from_storyline

        class _JudgeLLM:
            def __init__(self) -> None:
                self.calls = 0

            def generate_json(self, prompt_text: str, image_paths: list[Path], response_schema: dict, timeout_sec: int = 120) -> dict:
                self.calls += 1
                props = response_schema.get("properties") or {}
                if "storyline" in props:
                    return {"storyline": "In the airport terminal, a kid tries out a new camera and poses by a statue."}
                if "include" in props:
                    inc = "section_index\": 1" in prompt_text
                    return {
                        "include": inc,
                        "reason": "Key moment" if inc else "Filler pause",
                        "beat": "Trying new camera" if inc else "Skip",
                    }
                raise AssertionError(f"Unexpected schema: {response_schema}")

        src = SourceMediaItem(
            source_uid="s1",
            file_path="E:/trip/CAM_20261206150000_0001_D.OSV",
            clip_id="clip1",
            media_format="360",
            duration_sec=12.0,
            contact_card={
                "fps": 50.0,
                "events": [
                    {"kind": "speech", "start_sec": 0.0, "end_sec": 5.0, "transcript_clean": "Testing the camera!"},
                    {"kind": "silence", "start_sec": 5.0, "end_sec": 10.0, "transcript_clean": ""},
                ],
            },
        )
        groups = [
            {
                "group_id": "G01",
                "header_time": "Dec 6, 15:00",
                "location": "Airport Terminal",
                "clips": [
                    {
                        "source_uid": "s1",
                        "clip_id": "clip1",
                        "file_path": src.file_path,
                        "duration_sec": 12.0,
                        "event": "In an Airport Terminal - Kid tries a new camera.",
                        "landmarks": ["Airport Statue"],
                        "city_country": "Bangkok, Thailand",
                    }
                ],
            }
        ]
        storylines: list[tuple[str, str]] = []
        llm = _JudgeLLM()
        updated, edls = build_group_edls_from_storyline(
            groups,
            [src],
            llm_service=llm,
            on_group_storyline=lambda gid, st: storylines.append((gid, st)),
        )
        self.assertEqual(llm.calls, 3)  # 1 draft + 2 section judgments
        self.assertEqual(len(storylines), 1)
        self.assertIn("airport terminal", updated[0]["storyline"])
        self.assertEqual(len(updated[0]["judged_sections"]), 2)
        self.assertEqual(len(edls), 1)
        self.assertEqual(edls[0].name, "Dec 6, 15:00 - Airport Terminal")
        self.assertEqual(len(edls[0].segments), 2)
        self.assertEqual(edls[0].raw["included_count"], 1)
        self.assertEqual(edls[0].segments[0].beat, "Trying new camera")
        self.assertEqual(edls[0].segments[0].in_sec, 0.0)
        self.assertEqual(edls[0].segments[0].out_sec, 5.0)
        self.assertTrue(edls[0].segments[0].raw["included"])
        self.assertFalse(edls[0].segments[1].raw["included"])
        self.assertEqual(edls[0].segments[1].keep_audio, "mute")


if __name__ == "__main__":
    unittest.main()
