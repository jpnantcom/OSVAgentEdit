import time
import tkinter as tk
import unittest
from unittest.mock import patch

from app_ui import OSVAgentEditApp
from edl_model import EDLDocument, EDLSegment
from project_store import ProjectDocument, SourceMediaItem
from ui_theme import MaterialButton


def _find_material_buttons(widget: tk.Widget) -> list[MaterialButton]:
    found: list[MaterialButton] = []
    if isinstance(widget, MaterialButton):
        found.append(widget)
    for child in widget.winfo_children():
        found.extend(_find_material_buttons(child))
    return found


class AddGroupTimelineUITests(unittest.TestCase):
    def test_click_add_to_timeline_updates_immediately_and_streams_sections(self) -> None:
        root = tk.Tk()
        try:
            root.geometry("1280x800")
            app = OSVAgentEditApp(root)

            src = SourceMediaItem(
                source_uid="src_1",
                file_path=r"E:\Osaka2026\dummy.OSV",
                clip_id="dummy",
                media_format="360",
                duration_sec=10.0,
                status="ready",
                contact_card={
                    "clip_id": "dummy",
                    "fps": 25.0,
                    "events": [
                        {"kind": "speech", "start_sec": 0.0, "end_sec": 3.0, "duration_sec": 3.0, "transcript_clean": "Hello"},
                        {"kind": "speech", "start_sec": 4.0, "end_sec": 8.0, "duration_sec": 4.0, "transcript_clean": "World"},
                    ],
                },
            )
            grp = {
                "group_id": "G01",
                "header_time": "10:00",
                "location": "Osaka Castle",
                "storyline": "Walked to the castle.",
                "clips": [
                    {
                        "source_uid": "src_1",
                        "file_path": src.file_path,
                        "clip_id": "dummy",
                        "duration_sec": 10.0,
                        "is_360": True,
                    }
                ],
            }
            app.project = ProjectDocument(name="Test", path=None, sources=[src], edls=[], storyline_plan={"time_groups": [grp]})
            app._storyline_groups_data = [grp]
            app._start_view.pack_forget()
            app._workspace_view.pack(fill=tk.BOTH, expand=True)
            app._storyline_groups_visible = True
            app._sb_groups.pack(fill=tk.BOTH, expand=True)
            app._render_storyline_groups([grp])
            root.update()

            btns = [b for b in _find_material_buttons(app._groups_canvas) if b._text == "Add to Timeline"]
            self.assertEqual(len(btns), 1, "Expected one 'Add to Timeline' button")
            self.assertTrue(btns[0]._enabled, "Expected 'Add to Timeline' button to be enabled")

            def fake_build(groups, sources, on_progress=None, on_group_storyline=None, on_section_judged=None, **kw):
                time.sleep(0.1)
                seg1 = EDLSegment(
                    id="G01_S01",
                    clip_id="dummy",
                    source_path=src.file_path,
                    beat="Hello",
                    in_sec=0.0,
                    out_sec=3.0,
                    fps=25.0,
                    raw={"group_id": "G01", "included": True},
                )
                if on_section_judged:
                    on_section_judged("G01", seg1, {"clip_id": "dummy", "include": True, "beat": "Hello"})
                time.sleep(0.1)
                seg2 = EDLSegment(
                    id="G01_S02",
                    clip_id="dummy",
                    source_path=src.file_path,
                    beat="World",
                    in_sec=4.0,
                    out_sec=8.0,
                    fps=25.0,
                    raw={"group_id": "G01", "included": False},
                )
                if on_section_judged:
                    on_section_judged("G01", seg2, {"clip_id": "dummy", "include": False, "beat": "World"})
                doc = EDLDocument(
                    path=None,
                    segments=[seg1, seg2],
                    raw={"group_id": "G01", "included_count": 1, "total_judged": 2},
                    schema_kind="storyline_group_edl",
                    edl_id="edl_grp_G01",
                    name="10:00 - Osaka Castle",
                )
                return groups, [doc]

            with patch("storyline_builder.build_group_edls_from_storyline", side_effect=fake_build):
                btn = btns[0]
                btn._on_press(type("E", (), {"x": 5, "y": 5})())
                btn._on_release(type("E", (), {"x": 5, "y": 5})())
                root.update()

                # Immediately after click: live EDL card exists & button says "Adding…"
                self.assertEqual(len(app.project.edls), 1)
                self.assertEqual(app.project.edls[0].raw.get("status"), "judging")
                self.assertEqual(app.project.edls[0].segments, [])
                btn_texts = [b._text for b in _find_material_buttons(app._groups_canvas)]
                self.assertIn("Adding…", btn_texts)

                # Run real Tk mainloop so worker thread root.after() callbacks execute safely
                seen_partial = False
                failures: list[BaseException] = []
                deadline = time.time() + 3.0

                def _poll() -> None:
                    nonlocal seen_partial
                    try:
                        if app.project.edls and len(app.project.edls[0].segments) == 1:
                            seen_partial = True
                        if app.project.edls and app.project.edls[0].raw.get("status") == "ready":
                            root.quit()
                            return
                        if time.time() >= deadline:
                            root.quit()
                            return
                        root.after(20, _poll)
                    except BaseException as exc:
                        failures.append(exc)
                        root.quit()

                root.after(20, _poll)
                root.mainloop()
                if failures:
                    raise failures[0]

                self.assertTrue(seen_partial, "Expected to observe live 1-segment update before completion")
                self.assertEqual(app.project.edls[0].raw.get("status"), "ready")
                self.assertEqual(len(app.project.edls[0].segments), 2)
                self.assertEqual(app.project.edls[0].raw.get("included_count"), 1)
                btn_texts_done = [b._text for b in _find_material_buttons(app._groups_canvas)]
                self.assertIn("Added", btn_texts_done)
        finally:
            try:
                app._on_close()
            except Exception:
                try:
                    root.destroy()
                except Exception:
                    pass


if __name__ == "__main__":
    unittest.main()
