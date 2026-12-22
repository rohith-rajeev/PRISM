"""v10.1.8: the job page's cards open and close, so a small screen can give the output
and the findings the room; the model and steering-note cards start closed."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import config as C  # noqa: E402
import docreview as D  # noqa: E402
from test_cli import Isolated  # noqa: E402
from test_v70 import _display  # noqa: E402


class SavedSections(Isolated):
    def test_nothing_chosen_means_nothing_saved(self):
        self.assertEqual(C.get_sections(), {})

    def test_a_choice_is_remembered_and_changes_nothing_else(self):
        C.set_gui(model="x/y")
        C.set_section("model", True)
        C.set_section("role", False)
        self.assertEqual(C.get_sections(), {"model": True, "role": False})
        self.assertEqual(C.get_gui()["model"], "x/y")
        C.set_section("model", False)
        self.assertEqual(C.get_sections()["model"], False)

    def test_a_damaged_value_is_ignored(self):
        C.save({"gui": {"sections": {"model": "yes", "role": False}}})
        self.assertEqual(C.get_sections(), {"role": False})
        C.save({"gui": {"sections": ["x"]}})
        self.assertEqual(C.get_sections(), {})


@unittest.skipUnless(_display(), "needs a display")
class JobPageCards(Isolated):
    def setUp(self):
        super().setUp()
        C.set_username("Tester")
        import app as A
        self.A = A
        p = mock.patch.object(A, "list_available_models", lambda *a, **k: [])
        p.start()
        self.addCleanup(p.stop)
        self.app = A.App()
        self.app.geometry("1200x700")
        self.addCleanup(self.close)
        self.app.update()
        target = D.DocTarget("BE", "be", "/p", "main", ("a.md",))
        self.job = self.app.manager.create(D.DocJobSpec(
            project_dir="/p", targets=(target,), owner="Priya", persona="comprehensive"))
        self.show()

    def close(self):
        try:
            self.app.destroy()
        except Exception:  # noqa: BLE001 - a test that already closed it
            pass

    def show(self):
        self.app.show_detail(self.job.id)
        self.app.update()

    def open_of(self):
        return {k: s["open"] for k, s in self.app._sections.items()}

    def test_everything_is_open_but_the_model_and_the_steering_note(self):
        self.assertEqual(self.open_of(), {"facts": True, "role": True, "verdict": True,
                                          "model": False, "note": False})
        self.assertFalse(self.app._sections["model"]["body"].winfo_manager())
        self.assertTrue(self.app._sections["role"]["body"].winfo_manager())
        self.assertTrue(self.app.detail_facts.winfo_ismapped())

    def test_closing_a_card_gives_its_room_to_the_output(self):
        # The cards' own heights, not the window's: how a window manager sizes a window
        # differs by platform, what a card asks for does not.
        keys = ("facts", "role", "verdict")
        before = {k: self.app._sections[k]["card"].winfo_reqheight() for k in keys}
        for key in keys:
            self.app._toggle_section(key)
            self.app.update()
        for key in keys:
            self.assertLess(self.app._sections[key]["card"].winfo_reqheight(), before[key], key)
        self.assertTrue(self.app.out_split.winfo_ismapped())
        self.assertFalse(self.app.detail_facts.winfo_ismapped())
        # The title and the buttons stay: the job can still be stopped or retried.
        self.assertTrue(self.app.detail_title.winfo_ismapped())
        self.assertTrue(self.app.stop_btn.winfo_ismapped())

    def test_opening_the_model_card_shows_the_picker_and_closing_it_a_summary(self):
        self.app._toggle_section("model")
        self.app.update()
        self.assertTrue(self.app.detail_model_picker.winfo_ismapped())
        self.app._toggle_section("model")
        self.app.update()
        self.assertFalse(self.app.detail_model_picker.winfo_ismapped())
        self.assertEqual(self.app._sections["model"]["header"].summary.cget("text"),
                         self.app.detail_model_picker.get())

    def test_a_closed_verdict_card_still_says_the_verdict(self):
        self.job.verdict_raw, self.job.impact = "✅ Approve", "3/10"
        self.app._render_job(self.job)
        self.app._toggle_section("verdict")
        self.app.update()
        self.assertIn("Approve", self.app._sections["verdict"]["header"].summary.cget("text"))
        self.app._toggle_section("verdict")
        self.assertEqual(self.app._sections["verdict"]["header"].summary.cget("text"), "")

    def test_a_click_on_the_header_toggles(self):
        header = self.app._sections["role"]["header"]
        header.title.event_generate("<Button-1>")
        self.app.update()
        self.assertFalse(self.app._sections["role"]["open"])
        header.chevron.event_generate("<Button-1>")
        self.app.update()
        self.assertTrue(self.app._sections["role"]["open"])

    def test_the_choice_is_kept_between_jobs_and_restarts(self):
        self.app._toggle_section("role")
        self.app._toggle_section("model")
        self.assertEqual(C.get_sections(), {"role": False, "model": True})
        self.app.show_jobs()
        self.show()
        self.assertEqual(self.open_of()["role"], False)
        self.assertEqual(self.open_of()["model"], True)
        self.close()
        self.app = self.A.App()
        self.app.update()
        self.assertEqual(self.open_of(), {"facts": True, "role": False, "verdict": True,
                                          "model": True, "note": False})

    def test_nothing_overlaps_with_any_card_open_or_closed(self):
        import render_scene as R
        for closed in ((), ("facts", "role", "verdict"), ("model", "note")):
            for key in closed:
                self.app._toggle_section(key)
            self.app.update()
            self.assertEqual(R.overlaps(self.app.detail_screen), [], closed)
            for key in closed:
                self.app._toggle_section(key)

    def test_a_pull_request_has_no_role_card_and_still_works(self):
        pr = self.app.manager.create(self.A.J.JobSpec(project_dir="/p", repo_name="r",
                                                      pr_id="1"))
        self.app.show_detail(pr.id)
        self.app.update()
        self.assertFalse(self.app.detail_role_card.winfo_manager())
        self.app._toggle_section("verdict")
        self.app.update()
        self.assertTrue(self.app.out_split.winfo_ismapped())


if __name__ == "__main__":
    unittest.main()
