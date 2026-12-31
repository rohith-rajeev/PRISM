"""Settings → Reviews from the queue → Set up…: choosing the repositories there, and the
dialog's layout measured on a real Tk window (skipped when there is no display).

Exists because the dialog once shipped with its status text drawn over its fields
and buttons - which no logic test shows, only geometry.
"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def _display():
    if sys.platform.startswith("linux") and not os.environ.get("DISPLAY"):
        return False
    try:
        import tkinter
        tkinter.Tk().destroy()
        return True
    except Exception:  # noqa: BLE001
        return False


def _clone(path):
    path.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True, capture_output=True)


class _Home(unittest.TestCase):
    """A private ~/.prism and a folder of clones."""

    def setUp(self):
        import app as A
        import config as C
        import reviewqueue as RQ
        self.A, self.C, self.RQ = A, C, RQ
        quiet = mock.patch.dict(os.environ, {"PRISM_JOB_MAILBOX": "0"})   # never call AWS
        quiet.start()
        self.addCleanup(quiet.stop)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        home = self.tmp / ".prism"
        for mod, name, value in ((C, "CONFIG_DIR", home), (C, "CONFIG_PATH", home / "config.json"),
                                 (RQ, "KEY_PATH", home / "queue-signing.key"),
                                 (RQ, "SEEN_PATH", home / "queue-done.json")):
            old = getattr(mod, name)
            setattr(mod, name, value)
            self.addCleanup(setattr, mod, name, old)
        self.work = self.tmp / "work"
        _clone(self.work / "shop-backend")
        _clone(self.work / "shop-frontend")


class ClonePlan(_Home):
    def test_two_clones_are_suggested_by_their_names(self):
        detected, chosen, _hint, tone = self.A.queue_clone_plan(str(self.work))
        self.assertEqual(sorted(n for n, _ in detected), ["shop-backend", "shop-frontend"])
        self.assertEqual(chosen, {"BE": "shop-backend", "FE": "shop-frontend"})
        self.assertEqual(tone, "muted")

    def test_a_folder_that_is_itself_a_clone_is_one_repository(self):
        detected, chosen, _hint, _tone = self.A.queue_clone_plan(str(self.work / "shop-frontend"))
        self.assertEqual([n for n, _ in detected], ["shop-frontend"])
        self.assertEqual(chosen["FE"], "shop-frontend")

    def test_empty_missing_and_cloneless_folders_say_so(self):
        (self.tmp / "empty").mkdir()
        self.assertEqual(self.A.queue_clone_plan("")[3], "muted")
        self.assertEqual(self.A.queue_clone_plan(str(self.tmp / "nope"))[3], "bad")
        self.assertEqual(self.A.queue_clone_plan(str(self.tmp / "empty"))[3], "warn")

    def test_choices_become_paths_and_bad_choices_are_refused(self):
        detected, _c, _h, _t = self.A.queue_clone_plan(str(self.work))
        clones, error = self.A.queue_clones(detected, "shop-backend", self.A.NO_CLONE)
        self.assertEqual((set(clones), error), ({"BE"}, ""))
        self.assertTrue(clones["BE"].endswith("shop-backend"))
        self.assertTrue(self.A.queue_clones(detected, self.A.NO_CLONE, "")[1])
        self.assertIn("same clone", self.A.queue_clones(detected, "shop-backend",
                                                        "shop-backend")[1])


@unittest.skipUnless(_display(), "needs a display")
class DialogLayout(_Home):
    def setUp(self):
        super().setUp()
        import tkinter as tk
        self.A._resolve_fonts()
        self.tk = tk.Tk()
        self.tk.geometry("900x620+20+20")
        self.addCleanup(self.tk.destroy)

        class Stub:
            applied = 0

            def _apply_queue_settings(self):
                Stub.applied += 1
        self.app = Stub()

    def open(self):
        dialog = self.A.QueueSetupDialog(self.tk, self.app)
        self.addCleanup(lambda: dialog.winfo_exists() and dialog.destroy())
        self.pump()
        return dialog

    def pump(self, seconds=0.6):
        end = time.time() + seconds
        while time.time() < end:
            self.tk.update()
            time.sleep(0.02)

    @staticmethod
    def overlaps(window):
        boxes, found = [], []

        def walk(w):
            for c in w.winfo_children():
                if c.winfo_ismapped() and not c.winfo_children() and c.winfo_width() > 2:
                    boxes.append((str(c), c.winfo_rootx(), c.winfo_rooty(),
                                  c.winfo_width(), c.winfo_height()))
                walk(c)
        walk(window)
        right = window.winfo_rootx() + window.winfo_width()
        bottom = window.winfo_rooty() + window.winfo_height()
        for i, (n1, x1, y1, w1, h1) in enumerate(boxes):
            if x1 + w1 > right + 1 or y1 + h1 > bottom + 1:
                found.append(f"{n1} past the edge")
            for n2, x2, y2, w2, h2 in boxes[i + 1:]:
                if x1 < x2 + w2 and x2 < x1 + w1 and y1 < y2 + h2 and y2 < y1 + h1:
                    found.append(f"{n1} overlaps {n2}")
        return found

    def test_nothing_overlaps_in_any_state_and_it_fits_a_small_screen(self):
        dialog = self.open()                                   # nothing set yet
        self.assertEqual(self.overlaps(dialog), [])
        self.RQ.set_key("k" * 64)
        self.C.set_queue(queue_arn="arn:aws:sqs:us-east-1:123456789012:team-reviews.fifo")
        dialog.folder_var.set(str(self.work))
        self.pump(0.8)                                         # scan runs after a pause
        dialog._save_repos()
        dialog.refresh()
        self.pump()
        self.assertEqual(self.overlaps(dialog), [], "everything saved, long statuses")
        self.assertIn("key id", dialog.status["Signing key"].cget("text"))
        self.assertLessEqual(dialog.winfo_reqwidth(), 720)
        self.assertLessEqual(dialog.winfo_reqheight(), 640)

    def test_repositories_are_chosen_and_saved_in_the_dialog(self):
        dialog = self.open()
        dialog.folder_var.set(str(self.work))
        self.pump(0.8)
        self.assertEqual(dialog.pickers["BE"].get(), "shop-backend")
        self.assertEqual(dialog.pickers["FE"].get(), "shop-frontend")
        dialog._save_repos()
        saved = self.C.get_queue()
        self.assertEqual(saved["project_dir"], str(self.work))
        self.assertEqual({r: Path(p).name for r, p in saved["clones"].items()},
                         {"BE": "shop-backend", "FE": "shop-frontend"})
        self.assertGreater(self.app.applied, 0, "the running consumer is told")
        self.assertIn("Backend: shop-backend", dialog.repo_status.cget("text"))

    def test_reopening_shows_the_saved_choice_not_a_fresh_guess(self):
        # Deliberately the "wrong way round" by name: what was saved must win.
        self.C.set_queue(project_dir=str(self.work),
                         clones={"BE": str(self.work / "shop-frontend")})
        dialog = self.open()
        self.assertEqual(dialog.pickers["BE"].get(), "shop-frontend")
        self.assertEqual(dialog.pickers["FE"].get(), self.A.NO_CLONE)
        self.assertEqual(dialog.folder_var.get(), str(self.work))


@unittest.skipUnless(_display(), "needs a display")
class RegionFromTheRemote(_Home):
    """New job → Pull request asks for the AWS region only when the clone's remote
    does not say it."""

    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(self.A.App, "_ask_username_first_time",
                                    lambda _self: None)   # no modal name prompt
        patcher.start()
        self.addCleanup(patcher.stop)
        self.app = self.A.App()
        self.addCleanup(self.app.destroy)
        self.addCleanup(self.app.review_queue.stop, 0.5)

    def open(self, folder):
        self.app.show_new()
        self.app.proj_var.set(str(folder))
        self.app._refresh_detection()
        for _ in range(20):
            self.app.update()
            time.sleep(0.02)

    def remote(self, clone, url):
        subprocess.run(["git", "remote", "add", "origin", url], cwd=clone, check=True,
                       capture_output=True)

    def test_a_remote_that_names_its_region_fills_and_hides_the_field(self):
        clone = self.work / "shop-backend"
        self.remote(clone, "codecommit::eu-west-1://shop-backend")
        self.open(clone)
        self.assertEqual(self.app.region_var.get(), "eu-west-1")
        self.assertFalse(self.app.region_box.winfo_manager(), "nothing to ask")
        self.assertIn("region eu-west-1", self.app.host_lab.cget("text"))

    def test_a_remote_without_a_region_still_asks_for_it(self):
        clone = self.work / "shop-backend"
        self.remote(clone, "codecommit://shop-backend")
        self.open(clone)
        self.assertTrue(self.app.region_box.winfo_manager())

    def test_no_remote_asks_for_it(self):
        self.open(self.work / "shop-frontend")
        self.assertTrue(self.app.region_box.winfo_manager())


if __name__ == "__main__":
    unittest.main()
