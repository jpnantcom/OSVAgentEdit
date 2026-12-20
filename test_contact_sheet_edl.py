import unittest
from pathlib import Path

from edl_model import contact_sheet_to_edl


class ContactSheetToEdlTests(unittest.TestCase):
    def test_copies_dialog_and_silence_events_without_reframe_keyframes(self):
        source = Path("CAM_20261216120000_0001_D.OSV").resolve()
        card = {
            "clip_id": source.stem,
            "format": "360",
            "events": [
                {"kind": "speech", "start_sec": 1.25, "end_sec": 3.5, "transcript_clean": "Hello"},
                {"kind": "silence", "start_sec": 3.5, "end_sec": 5.0},
            ],
        }

        doc = contact_sheet_to_edl(source, card)

        self.assertEqual(doc.schema_kind, "edl")
        self.assertEqual(doc.path, source)
        self.assertEqual([(seg.in_sec, seg.out_sec) for seg in doc.segments], [(1.25, 3.5), (3.5, 5.0)])
        self.assertEqual([seg.beat for seg in doc.segments], ["Hello", "Silence"])
        self.assertTrue(all(seg.is_360 and not seg.keyframes for seg in doc.segments))
        self.assertEqual(doc.segments[0].raw["kind"], "speech")

    def test_rejects_empty_or_invalid_events(self):
        for card in (
            {"events": []},
            {"events": [{"kind": "silence", "start_sec": 4, "end_sec": 3}]},
        ):
            with self.subTest(card=card), self.assertRaises(ValueError):
                contact_sheet_to_edl("clip.mp4", card)


if __name__ == "__main__":
    unittest.main()
