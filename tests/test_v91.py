"""v9.1: a desktop notification when a pull request waits for a person's approval or input.

Nothing is shown: the notification command is built and handed to a fake runner.
"""
import os
os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")   # no real desktop notifications
import sys
import types
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import desktopnotify as DN  # noqa: E402

APPROVAL = {"text": ("PROTECTED BRANCH: main is a protected branch - PRISM merges into it "
                     "only with your approval.\nPR #42 (feature/x → main) scored 9/10 impact."
                     "\nVerdict: Approve\n\nProceed with merging this PR?"),
            "choices": [("proceed", "Proceed with merge"),
                        ("abort", "Abort - I'll handle this manually")]}
EVIL = 'repo"; rm -rf ~; echo "$(whoami)'


def which(found):
    return lambda name: f"/usr/bin/{name}" if name in found else None


class WhatItSays(unittest.TestCase):
    def test_an_approval_names_the_pr_and_what_to_do(self):
        title, body = DN.waiting_message("billing #42", APPROVAL)
        self.assertEqual(title, "PR billing #42 needs your approval")
        self.assertIn("PROTECTED BRANCH", body)
        self.assertIn("open PRISM to approve or abort", body)

    def test_a_question_is_input_and_reminders_say_still_waiting(self):
        title, body = DN.waiting_message("billing #42", "Which side of the conflict in a.py?",
                                         reminder=2)
        self.assertEqual(title, "Still waiting: PR billing #42 needs your input")
        self.assertTrue(body.startswith("Which side of the conflict in a.py?"))
        self.assertEqual(DN.waiting_message("Spec review", "Go on?", kind="docs")[0],
                         "Review Spec review needs your input")


class HowItIsShown(unittest.TestCase):
    def test_each_system_gets_text_as_data_never_as_script(self):
        argv, env = DN.command(EVIL, EVIL, platform="linux", which=which({"notify-send"}))
        self.assertEqual(argv[:2], ["/usr/bin/notify-send", "--app-name"])
        self.assertEqual(argv[-3:], ["--", EVIL, EVIL], "after --, as plain arguments")
        argv, _ = DN.command(EVIL, EVIL, platform="darwin", which=which({"osascript"}))
        self.assertEqual(argv[-2:], [EVIL, EVIL])
        self.assertFalse(any(EVIL in a for a in argv[:-2]), "not inside the AppleScript")
        argv, env = DN.command(EVIL, EVIL, platform="win32", which=which({"powershell"}))
        self.assertFalse(any(EVIL in a for a in argv), "only in the environment")
        # v9.8.2: a fixed "0"/"1" says whether PRISM plays its own tone - never text.
        self.assertEqual(env, {"PRISM_TOAST_TITLE": EVIL, "PRISM_TOAST_BODY": EVIL,
                               "PRISM_TOAST_SILENT": "0"})
        argv, _ = DN.command("t", "b", platform="linux", which=which({"gdbus"}))
        self.assertIn("org.freedesktop.Notifications.Notify", argv)
        self.assertIsNone(DN.command("t", "b", platform="linux", which=which(set())))

    def test_long_text_is_cut_and_failure_never_raises(self):
        argv, _ = DN.command("t" * 500, "b\n" * 900, platform="linux",
                             which=which({"notify-send"}))
        self.assertLessEqual(len(argv[-2]), DN.MAX_TITLE)
        self.assertLessEqual(len(argv[-1]), DN.MAX_BODY)
        with mock.patch.dict(os.environ, {DN.ENV_SWITCH: "1"}), \
                mock.patch.object(DN, "command", return_value=(["x"], {})):
            self.assertFalse(DN.notify("t", "b", runner=mock.Mock(side_effect=OSError)))
            runner = mock.Mock()
            self.assertTrue(DN.notify("t", "b", runner=runner))
            runner.assert_called_once()
        with mock.patch.dict(os.environ, {DN.ENV_SWITCH: "0"}):
            runner = mock.Mock()
            self.assertFalse(DN.notify("t", "b", runner=runner))
            runner.assert_not_called()


class TheAppRemindsUntilAnswered(unittest.TestCase):
    """app.App._alert_waiting, run on a stand-in for the window."""

    def setUp(self):
        import app  # noqa: PLC0415
        self.App = app.App
        self.shown = []
        # v9.8.2: the app alerts through DN.alert (tone, then the notification).
        self.events = []
        patcher = mock.patch.object(
            app.DN, "alert",
            side_effect=lambda event, t, b: (self.events.append(event), self.shown.append(t)))
        patcher.start()
        self.addCleanup(patcher.stop)

    def window(self):
        win = mock.Mock(WAIT_REMIND_MS=1, WAIT_REMINDERS=2)
        win.later = []
        win.after.side_effect = lambda ms, fn: win.later.append(fn)
        win._alert_waiting = lambda *a, **k: self.App._alert_waiting(win, *a, **k)
        return win

    def job(self):
        return types.SimpleNamespace(label="billing #42", pending_question=APPROVAL,
                                     is_terminal=False, spec=types.SimpleNamespace(kind="pr"))

    def test_reminders_repeat_a_bounded_number_of_times(self):
        win, job = self.window(), self.job()
        win._alert_waiting(job, APPROVAL)
        while win.later:
            win.later.pop(0)()
        self.assertEqual(self.shown, ["PR billing #42 needs your approval",
                                      "Still waiting: PR billing #42 needs your approval",
                                      "Still waiting: PR billing #42 needs your approval"])
        self.assertEqual(set(self.events), {"needs_input"})

    def test_an_answered_or_finished_job_stops_reminding(self):
        win, job = self.window(), self.job()
        win._alert_waiting(job, APPROVAL)
        job.pending_question = None              # answered
        win.later.pop(0)()
        self.assertEqual(len(self.shown), 1)
        self.assertEqual(win.later, [])


if __name__ == "__main__":
    unittest.main()
