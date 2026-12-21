from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import MagicMock, patch

from PIL import Image

from edl_model import EDLDocument, EDLSegment, ReframeKeyframe
from edl_player import (
    AUDIO_CACHE_DIRNAME,
    EDLPlayer,
    audio_cache_dir,
    audio_cache_path,
    next_segment_start,
    prev_segment_start,
)
from osv_renderer import RenderResult
from project_store import ProjectDocument


def _make_project() -> ProjectDocument:
    seg1 = EDLSegment(
        id="s1",
        clip_id="clip_a",
        source_path=r"E:\Osaka2026\clip_a.OSV",
        beat="Intro",
        in_sec=2.0,
        out_sec=2.3,
        fps=25.0,
        yaw=0.0,
        pitch=0.0,
        fov=110.0,
        keyframes=[ReframeKeyframe(0.0, 0.0, 0.0, 110.0), ReframeKeyframe(0.3, 90.0, 5.0, 100.0)],
    )
    seg2 = EDLSegment(
        id="s2",
        clip_id="clip_b",
        source_path=r"E:\Osaka2026\clip_b.OSV",
        beat="Middle",
        in_sec=10.0,
        out_sec=10.25,
        fps=25.0,
        yaw=180.0,
        pitch=-5.0,
        fov=95.0,
    )
    doc = EDLDocument(path=Path("dummy.json"), segments=[seg1, seg2], raw={}, edl_id="edl_1", name="Test EDL")
    return ProjectDocument(name="Test", path=Path(r"E:\Osaka2026\OSAKA2026.duckdb"), edls=[doc])


class TestEDLPlayer(unittest.TestCase):
    def test_audio_cache_dir_uses_project_folder(self) -> None:
        self.assertEqual(
            audio_cache_dir(Path(r"E:\Osaka2026\OSAKA2026.duckdb"), ""),
            Path(r"E:\Osaka2026\OSAKA2026.duckdb").resolve().parent / AUDIO_CACHE_DIRNAME,
        )
        self.assertEqual(AUDIO_CACHE_DIRNAME, ".audioacache")

    def test_audio_cache_path_avoids_stem_collisions(self) -> None:
        cache = Path(tempfile.gettempdir()) / "osv_audio_test_cache"
        p1 = audio_cache_path(r"E:\Osaka2026\Day1\DJI_0001.OSV", cache)
        p2 = audio_cache_path(r"E:\Osaka2026\Day2\DJI_0001.OSV", cache)
        self.assertNotEqual(p1, p2)
        self.assertEqual(p1.suffix, ".m4a")
        self.assertEqual(p2.suffix, ".m4a")

    def test_prev_and_next_segment_navigation(self) -> None:
        proj = _make_project()
        self.assertAlmostEqual(prev_segment_start(proj, 0.0), 0.0)
        self.assertAlmostEqual(prev_segment_start(proj, 0.1), 0.0)
        self.assertAlmostEqual(prev_segment_start(proj, 0.35), 0.0)
        self.assertAlmostEqual(next_segment_start(proj, 0.0), 0.3, places=3)
        self.assertIsNone(next_segment_start(proj, 0.4))

    def test_playback_prewarms_and_finishes(self) -> None:
        proj = _make_project()
        dummy_img = Image.new("RGBA", (32, 18), (10, 20, 30, 255))
        renderer = MagicMock()
        renderer.prewarm.return_value = RenderResult(1, dummy_img, 12.0, False, backend="opencl")
        renderer.render_sync.return_value = RenderResult(2, dummy_img, 10.0, False, backend="opencl")

        frames = []
        states = []
        player = EDLPlayer(
            renderer=renderer,
            get_project=lambda: proj,
            get_render_options=lambda: ("640x360", False),
            on_frame=frames.append,
            on_state=lambda playing, msg: states.append((playing, msg)),
            target_fps=25.0,
        )
        with patch("edl_player.extract_audio_aac", return_value=None):
            player.play(0.0)
            deadline = time.time() + 3.0
            while player.is_playing and time.time() < deadline:
                time.sleep(0.02)

        self.assertFalse(player.is_playing)
        self.assertGreaterEqual(renderer.prewarm.call_count, 1)
        self.assertGreaterEqual(len(frames), 2)
        self.assertTrue(any(playing for playing, _ in states))
        self.assertEqual(states[-1], (False, "Finished"))


if __name__ == "__main__":
    unittest.main()
