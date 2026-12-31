"""v9.8.2: notification tones, and desktop notifications on or off (Help → Notifications).

Two events have a tone of their own: a review request picked up (review queue or a
command-line job) and a job that needs the person's input."""
import json
import os
import sys
import tempfile
import types
import unittest
import wave
from pathlib import Path
from unittest import mock

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config as C  # noqa: E402
import desktopnotify as DN  # noqa: E402
import tones as T  # noqa: E402


def which(names):
    return lambda n: f"/usr/bin/{n}" if n in names else None


class Tones(unittest.TestCase):
    def test_every_tone_is_short_clean_and_not_loud(self):
        for key in T.ORDER:
            s = T.samples(key)
            self.assertTrue(s, key)
            self.assertLessEqual(len(s) / T.SAMPLE_RATE, T.MAX_S + 0.001, key)
            self.assertGreater(len(s) / T.SAMPLE_RATE, 0.3, key)
            peak = max(abs(v) for v in s)
            self.assertAlmostEqual(peak, T.PEAK, places=3)       # no clipping, never harsh
            self.assertLess(abs(sum(s) / len(s)), 0.001, key)   # no DC offset
            self.assertLess(abs(s[-1]), 1e-3, key)              # ends in silence: no click
            self.assertLess(abs(s[0]), 0.05, key)               # soft onset

    def test_tones_differ_from_each_other(self):
        sigs = {tuple(round(v, 3) for v in T.samples(k)[:4000:40]) for k in T.ORDER}
        self.assertEqual(len(sigs), len(T.ORDER))

    def test_none_and_unknown_are_silent(self):
        self.assertEqual(T.samples(T.NONE), [])
        self.assertEqual(T.samples("nope"), [])
        self.assertIsNone(T.path_for(T.NONE))
        self.assertFalse(T.play(T.NONE))
        self.assertEqual(T.normalise("BEACON", "prism"), "beacon")
        self.assertEqual(T.normalise("x", "prism"), "prism")
        self.assertEqual(T.normalise(None, "none"), "none")

    def test_wav_is_written_once_and_valid(self):
        with tempfile.TemporaryDirectory() as d:
            p = T.path_for("prism", cache_dir=d)
            with wave.open(str(p)) as w:
                self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getframerate()),
                                 (1, 2, T.SAMPLE_RATE))
            mtime = p.stat().st_mtime_ns
            self.assertEqual(T.path_for("prism", cache_dir=d), p)
            self.assertEqual(p.stat().st_mtime_ns, mtime, "cached, not rewritten")
            self.assertEqual([x.name for x in Path(d).iterdir()], [p.name], "no temp left")

    def test_player_per_platform(self):
        self.assertEqual(T.player("win32"), ("winsound", None))
        self.assertEqual(T.player("darwin", which({"afplay"})), ("cmd", ["/usr/bin/afplay"]))
        self.assertEqual(T.player("linux", which({"paplay", "aplay"})),
                         ("cmd", ["/usr/bin/paplay"]))
        self.assertEqual(T.player("linux", which({"pw-play"})), ("cmd", ["/usr/bin/pw-play"]))
        self.assertEqual(T.player("linux", which({"aplay"})),
                         ("cmd", ["/usr/bin/aplay", "-q"]))
        self.assertIsNone(T.player("linux", which(set())))

    def test_a_burst_plays_once_and_failures_never_raise(self):
        clock = iter([100.0, 100.5, 102.0]).__next__
        played = []
        with mock.patch.object(T, "player", return_value=("cmd", ["x"])), \
                mock.patch.object(T, "path_for", return_value=Path("/tmp/x.wav")):
            T._last_played[0] = 0.0
            self.assertTrue(T.play("prism", runner=lambda h, p: played.append(p), clock=clock))
            self.assertFalse(T.play("prism", runner=lambda h, p: played.append(p), clock=clock))
            self.assertTrue(T.play("beacon", runner=lambda h, p: played.append(p), clock=clock))
        self.assertEqual(len(played), 2)
        with mock.patch.object(T, "player", side_effect=OSError("boom")):
            T._last_played[0] = 0.0
            self.assertFalse(T.play("prism"))


class Settings(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        for name, value in (("CONFIG_DIR", Path(self.dir.name)),
                            ("CONFIG_PATH", Path(self.dir.name) / "config.json")):
            p = mock.patch.object(C, name, value)
            p.start()
            self.addCleanup(p.stop)

    def test_defaults_and_saving(self):
        self.assertEqual(C.get_notifications(), {"enabled": True, "picked_up_tone": "prism",
                                                 "input_tone": "beacon",
                                                 "received_tone": "lumen"})
        C.set_notifications(enabled=False, input_tone="none", bogus=1)
        self.assertEqual(C.get_notifications(), {"enabled": False, "picked_up_tone": "prism",
                                                 "input_tone": "none",
                                                 "received_tone": "lumen"})
        self.assertNotIn("bogus", json.loads(C.CONFIG_PATH.read_text())["notifications"])

    def test_bad_values_fall_back(self):
        C.CONFIG_PATH.write_text(json.dumps({"notifications": {
            "enabled": "no", "picked_up_tone": "../../etc", "input_tone": 7}}))
        self.assertEqual(C.get_notifications(), {"enabled": True, "picked_up_tone": "prism",
                                                 "input_tone": "beacon",
                                                 "received_tone": "lumen"})
        C.CONFIG_PATH.write_text(json.dumps({"notifications": "junk"}))
        self.assertTrue(C.get_notifications()["enabled"])

    def test_alert_obeys_the_switch_and_the_tone(self):
        played, shown = [], []

        def runner(argv, env):
            shown.append((argv, env))
        cmd = (["notify-send", "x"], {})
        with mock.patch.dict(os.environ, {DN.ENV_SWITCH: "1"}), \
                mock.patch.object(DN, "command", side_effect=lambda *a, **k: (cmd, k)[0]
                                  if not k else (["n", str(k)], {})):
            self.assertTrue(DN.alert(DN.EVENT_PICKED_UP, "t", "b", runner=runner,
                                     play=played.append))
            self.assertEqual(played, ["prism"])
            self.assertIn("'silent': True", shown[-1][0][1])
            self.assertIn("'urgent': False", shown[-1][0][1])
            DN.alert(DN.EVENT_NEEDS_INPUT, "t", "b", runner=runner, play=played.append)
            self.assertEqual(played[-1], "beacon")
            self.assertIn("'urgent': True", shown[-1][0][1])
            C.set_notifications(input_tone="none")
            DN.alert(DN.EVENT_NEEDS_INPUT, "t", "b", runner=runner, play=played.append)
            self.assertEqual(len(played), 2, "silent tone: nothing played")
            self.assertIn("'silent': False", shown[-1][0][1], "the system's own sound stays")
            C.set_notifications(enabled=False)
            n = len(shown)
            self.assertFalse(DN.alert(DN.EVENT_PICKED_UP, "t", "b", runner=runner,
                                      play=played.append))
            self.assertEqual((len(shown), len(played)), (n, 2), "off: no banner, no tone")


class Commands(unittest.TestCase):
    def test_silent_and_urgency_per_platform(self):
        argv, _ = DN.command("t", "b", platform="linux", which=which({"notify-send"}),
                             urgent=False, silent=True)
        self.assertIn("normal", argv)
        self.assertIn("--hint=boolean:suppress-sound:true", argv)
        self.assertEqual(argv[-3:], ["--", "t", "b"])
        argv, _ = DN.command("t", "b", platform="linux", which=which({"notify-send"}))
        self.assertIn("critical", argv)
        self.assertNotIn("--hint=boolean:suppress-sound:true", argv)
        argv, _ = DN.command("t", "b", platform="linux", which=which({"gdbus"}), urgent=False,
                             silent=True)
        self.assertIn("{'urgency': <byte 1>, 'suppress-sound': <true>}", argv)
        argv, _ = DN.command("t", "b", platform="darwin", which=which({"osascript"}),
                             silent=True)
        self.assertNotIn("Glass", " ".join(argv))
        argv, _ = DN.command("t", "b", platform="darwin", which=which({"osascript"}))
        self.assertIn("Glass", " ".join(argv))
        _argv, env = DN.command("t", "b", platform="win32", which=which({"powershell"}),
                                silent=True)
        self.assertEqual(env["PRISM_TOAST_SILENT"], "1")
        self.assertIn("PRISM_TOAST_SILENT", DN._PS_TOAST)

    def test_picked_up_messages(self):
        self.assertEqual(DN.picked_up_message("queue", ["orders #412"]),
                         ("Review request picked up", "orders #412 - reviewing now."))
        self.assertEqual(DN.picked_up_message("queue", ["a", "b"])[0],
                         "2 review requests picked up")
        self.assertEqual(DN.picked_up_message("cli", ["x"])[0], "New command-line job")
        self.assertEqual(DN.picked_up_message("cli", [])[1], "a review - reviewing now.")


class AppAnnouncesNewCliJobs(unittest.TestCase):
    """app.App._announce_new_cli_jobs on a stand-in for the window."""

    def setUp(self):
        import app  # noqa: PLC0415
        self.app = app
        self.alerts = []
        p = mock.patch.object(app.DN, "alert",
                              side_effect=lambda e, t, b: self.alerts.append((e, t, b)))
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch.object(app.CJ, "is_active", side_effect=lambda r, now: r.get("live"))
        p2.start()
        self.addCleanup(p2.stop)
        p3 = mock.patch.object(app.CJ, "label", side_effect=lambda r: f"job {r['id']}")
        p3.start()
        self.addCleanup(p3.stop)

    def test_only_jobs_started_after_opening_and_not_by_prism(self):
        win = types.SimpleNamespace(_cli_seen=None, cli_pending={})
        run = lambda recs: self.app.App._announce_new_cli_jobs(win, recs, 0)  # noqa: E731
        run([{"id": "a", "live": True}])                        # there when PRISM opened
        self.assertEqual(self.alerts, [])
        win.cli_pending["c"] = 1                                 # a Retry from this window
        run([{"id": "a", "live": True}, {"id": "b", "live": True},
             {"id": "c", "live": True}, {"id": "d", "live": False}])
        self.assertEqual(self.alerts, [("picked_up", "New command-line job",
                                        "job b - reviewing now.")])
        run([{"id": "b", "live": True}])
        self.assertEqual(len(self.alerts), 1, "announced once")
        self.assertEqual(win._cli_seen, {"b"}, "only what the registry holds is kept")


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform in ("darwin", "win32"),
                     "needs a display")
class Dialog(unittest.TestCase):
    def test_dialog_saves_each_change(self):
        import tkinter as tk
        import app as A
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("no display")
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(C, "CONFIG_DIR", Path(d)), \
                mock.patch.object(C, "CONFIG_PATH", Path(d) / "config.json"), \
                mock.patch.object(A.TN, "preview", return_value=True):
            try:
                # v10.0: a card in Settings, no longer a dialog of its own.
                dlg = A.NotificationsPanel(root)
                self.assertEqual(dlg.pickers["picked_up_tone"].get(), "prism")
                dlg.pickers["input_tone"].open()
                self.assertIsNotNone(dlg.pickers["input_tone"]._popup)
                dlg.pickers["input_tone"].select("halo")
                self.assertIsNone(dlg.pickers["input_tone"]._popup)
                self.assertEqual(C.get_notifications()["input_tone"], "halo")
                dlg.enabled_var.set(False)
                dlg._toggle()
                self.assertFalse(C.get_notifications()["enabled"])
                self.assertFalse(dlg.pickers["input_tone"].field._enabled)
                dlg.pickers["picked_up_tone"].open()
                dlg.destroy()
                root.update()
            finally:
                root.destroy()


class Wiring(unittest.TestCase):
    def test_app_and_cli_alert_through_the_tones(self):
        app_src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertIn("DN.alert(DN.EVENT_NEEDS_INPUT, title, body)", app_src)
        self.assertIn('DN.picked_up_message("queue"', app_src)
        self.assertIn("self._announce_new_cli_jobs(records, now)", app_src)
        self.assertIn('text="Notifications"', app_src)
        cli_src = (ROOT / "prism_cli.py").read_text(encoding="utf-8")
        self.assertIn("DN.alert(DN.EVENT_NEEDS_INPUT", cli_src)
        self.assertNotIn("DN.notify(", cli_src)

    def test_packaged(self):
        src = (ROOT / "desktop" / "build.py").read_text(encoding="utf-8")
        self.assertIn('"tones.py"', src)
        self.assertIn('"--hidden-import", "tones"', src)


if __name__ == "__main__":
    unittest.main()
