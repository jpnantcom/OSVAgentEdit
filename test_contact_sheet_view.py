import unittest

from contact_sheet_view import _format_event_timestamp, _format_event_title, _frame_groups_for_event, _visual_rows_for_group


class FrameRowsForEventTests(unittest.TestCase):
    def test_event_timestamp_includes_capture_time_and_clip_offset(self):
        self.assertEqual(
            _format_event_timestamp(
                {"capture_date": "2026-12-16", "capture_time": "12:00:00"},
                2.25,
            ),
            "Dec 16, 12:00 (+2.25s)",
        )

    def test_speech_title_combines_timestamp_and_quoted_dialog(self):
        self.assertEqual(
            _format_event_title(
                {"capture_date": "2026-12-07", "capture_time": "10:06:00"},
                {"kind": "speech", "start_sec": 24, "transcript_clean": "โชค"},
            ),
            'Dec 7, 10:06 (+24s) | Dialog "โชค"',
        )

    def test_silence_is_grouped_into_four_second_blocks_with_one_second_samples(self):
        groups = _frame_groups_for_event({"kind": "silence", "start_sec": 0, "end_sec": 10})

        self.assertEqual([label for label, _ in groups], [
            "Silence block · 0.000 – 4.000",
            "Silence block · 4.000 – 8.000",
            "Silence block · 8.000 – 10.000",
        ])
        self.assertEqual(
            [samples for _, samples in groups],
            [[0.5, 1.5, 2.5, 3.5], [4.5, 5.5, 6.5, 7.5], [8.5, 9.5]],
        )

    def test_flat_silence_displays_samples_side_by_side(self):
        samples = [0.5, 1.5, 2.5, 3.5]
        self.assertEqual(_visual_rows_for_group("silence", False, samples), [samples])

    def test_360_silence_displays_one_row_per_sample(self):
        self.assertEqual(
            _visual_rows_for_group("silence", True, [0.5, 1.5, 2.5, 3.5]),
            [[0.5], [1.5], [2.5], [3.5]],
        )

    def test_short_silence_uses_one_block_with_available_samples(self):
        self.assertEqual(
            _frame_groups_for_event({"kind": "silence", "start_sec": 4, "end_sec": 6}),
            [("Silence block · 4.000 – 6.000", [4.5, 5.5])],
        )

    def test_speech_frame_selection_is_unchanged(self):
        self.assertEqual(
            _frame_groups_for_event({"kind": "speech", "start_sec": 4, "end_sec": 10}),
            [("Start", [4.0]), ("Middle", [7.0]), ("End", [10.0])],
        )


if __name__ == "__main__":
    unittest.main()
