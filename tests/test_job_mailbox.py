"""Job requests (jobmailbox.py): two PRISMs, one mailbox held in memory. No AWS."""
import gc
import json
import os
import queue
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cli_jobs as CJ  # noqa: E402
import config as C  # noqa: E402
import docreview as D  # noqa: E402
import jobmailbox as JM  # noqa: E402
import jobs as J  # noqa: E402
import jobstore as JS  # noqa: E402
import reviewqueue as RQ  # noqa: E402

KEY = "k" * 20 + "-team-signing-key-0123456789"
ARN = "arn:aws:sqs:us-east-1:123456789012:team-reviews.fifo"
SECRET = "glpat-" + "abcdefghij0123456789"


class FakeS3:
    def __init__(self):
        self.objects, self.gets, self.fail, self.wheres = {}, [], None, []
        self._n = 0

    def _check(self, where):
        self.wheres.append(where)
        if self.fail:
            raise RuntimeError(self.fail)

    def list(self, where, prefix):
        self._check(where)
        return [(k, v[1], len(v[0])) for k, v in sorted(self.objects.items())
                if k.startswith(prefix)]

    def get(self, where, key):
        self._check(where)
        self.gets.append(key)
        return self.objects[key][0]

    def put(self, where, key, data):
        self._check(where)
        self._n += 1
        self.objects[key] = (bytes(data), f"e{self._n}")

    def delete(self, where, key):
        self._check(where)
        self.objects.pop(key, None)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        home = self.tmp / ".prism"
        for mod, name, value in ((C, "CONFIG_DIR", home),
                                 (C, "CONFIG_PATH", home / "config.json"),
                                 (RQ, "KEY_PATH", home / "queue-signing.key")):
            old = getattr(mod, name)
            setattr(mod, name, value)
            self.addCleanup(setattr, mod, name, old)
        self.env = mock.patch.dict(os.environ, {JM.ENV_SWITCH: "1"})
        self.env.start()
        self.addCleanup(self.env.stop)
        self.s3 = FakeS3()
        self.now = 1_800_000_000.0
        self.repo = self.tmp / "work" / "acme-be"
        self.repo.mkdir(parents=True)

    def box(self, name, key=KEY, queue_arn=ARN, store=None):
        root = self.tmp / name
        return JM.Mailbox(
            s3=self.s3, root=root, jobs=JM.Jobs(store or JS.JobStore(root / "jobs")),
            settings=lambda: ({"queue_arn": queue_arn}, {"enabled": True, "bucket": ""}),
            key=lambda: key, clock=lambda: self.now,
            identity=lambda _q: (name.title(), "", name + "-pc"))

    def stored_job(self, store):
        """A finished pull-request job on the answering machine."""
        spec = J.JobSpec(project_dir=str(self.repo.parent), repo_name="acme-be",
                         pr_id="214", local_repo=str(self.repo), region="us-east-1")
        job = J.Job(1, spec, queue.Queue())
        job.store = store
        job.status, job.finished = J.DONE, self.now
        job.verdict_raw, job.verdict_key = "REQUEST CHANGES", "reject"
        job.session_id = "session-secret"
        job.chat = [("you", "private question"), ("chat", "private answer")]
        job.data = {"findings": [{"id": "F1", "category": "major",
                                  "description": f"token {SECRET} in {self.repo}/a.py",
                                  "traceability": {"path": "a.py", "line": 3}}]}
        job.append_log(f"Reading {self.repo}/a.py", None)
        job.append_log("git fetch", "tool")
        job.flush_log()
        self.assertTrue(store.save(JS.record_of(job)))
        return job.job_id

    def pair(self):
        owner_store = JS.JobStore(self.tmp / "sam" / "jobs")
        return (self.box("alex"), self.box("sam", store=owner_store),
                self.stored_job(owner_store))

    def round_trip(self, asker, owner):
        asker.tick()
        self.now += JM.ANSWER_EVERY + 1
        owner.tick()
        self.now += JM.COLLECT_SLOW + 1
        asker.tick()

    @staticmethod
    def events(box):
        out = []
        while not box.events.empty():
            out.append(box.events.get_nowait())
        return out


class Location(Base):
    def test_the_bucket_is_named_after_the_queue_account(self):
        self.assertEqual(JM.location({"queue_arn": ARN}, {}),
                         ("prism-job-request-mailbox-123456789012", "us-east-1",
                          "123456789012"))
        self.assertEqual(JM.location({"queue_arn": ARN}, {"bucket": "mine"})[0], "mine")
        self.assertIsNone(JM.location({"queue_arn": ""}, {}))

    def test_nothing_happens_without_a_queue_key_or_the_switch(self):
        for box in (self.box("a", key=""), self.box("b", queue_arn="")):
            self.assertFalse(box.ready)
            self.assertIsNone(box.request("0123456789"))
            box.tick()
        with mock.patch.dict(os.environ, {JM.ENV_SWITCH: "0"}):
            self.assertFalse(self.box("c").ready)
        self.assertEqual(self.s3.wheres, [])

    def test_the_setting_is_on_unless_turned_off(self):
        self.assertTrue(C.get_job_mailbox()["enabled"])
        C.set_job_mailbox(enabled=False, bogus=1)
        self.assertEqual(C.get_job_mailbox(), {"enabled": False, "bucket": ""})


class RoundTrip(Base):
    def test_the_owner_answers_and_the_asker_keeps_the_copy(self):
        asker, owner, job_id = self.pair()
        self.assertEqual(asker.request(job_id)["status"], JM.WAITING)
        self.round_trip(asker, owner)

        record = asker.store.get(job_id)
        self.assertEqual(record["status"], JM.RECEIVED)
        self.assertEqual((record["sender"], record["machine"]), ("Sam", "sam-pc"))
        bundle = record["bundle"]
        self.assertEqual(bundle["verdict"], "REQUEST CHANGES")
        self.assertIn("214", bundle["label"])
        self.assertEqual(bundle["info"]["findings"][0]["id"], "F1")
        self.assertEqual(self.events(asker), [("received", job_id)])
        self.assertEqual(self.events(owner), [("shared", job_id, "Alex")])
        self.assertEqual(self.s3.objects, {}, "the mailbox is left empty")
        # It survives a restart.
        again = JM.RequestedStore(self.tmp / "alex" / "requested")
        self.assertEqual(again.get(job_id)["status"], JM.RECEIVED)

    def test_paths_secrets_sessions_and_chats_are_not_sent(self):
        asker, owner, job_id = self.pair()
        asker.request(job_id)
        self.round_trip(asker, owner)
        sent = json.dumps(asker.store.get(job_id)["bundle"])
        for private in (str(self.tmp), SECRET, "session-secret", "private question"):
            self.assertNotIn(private, sent)
        self.assertIn("acme-be/a.py", sent)

    def test_a_job_nobody_has_is_never_downloaded(self):
        asker, owner, _job = self.pair()
        asker.request("abcdefabcd")
        self.round_trip(asker, owner)
        self.assertEqual(self.s3.gets, [])
        self.assertEqual(asker.store.get("abcdefabcd")["status"], JM.WAITING)

    def test_an_owner_who_comes_online_later_still_answers(self):
        asker, owner, job_id = self.pair()
        asker.request(job_id)
        asker.tick()
        self.now += 2 * 24 * 3600
        owner.tick()
        asker.tick()
        self.assertEqual(asker.store.get(job_id)["status"], JM.RECEIVED)

    def test_unanswered_requests_expire_and_are_withdrawn(self):
        asker, _owner, _job = self.pair()
        asker.request("abcdefabcd")
        asker.tick()
        self.now += JM.TTL + 1
        asker.tick()
        self.assertEqual(asker.store.get("abcdefabcd")["status"], JM.EXPIRED)
        self.assertEqual(self.s3.objects, {})

    def test_removing_a_waiting_request_withdraws_it(self):
        asker, _owner, _job = self.pair()
        asker.request("abcdefabcd")
        asker.tick()
        asker.remove("abcdefabcd")
        asker.tick()
        self.assertEqual(self.s3.objects, {})
        self.assertIsNone(asker.store.get("abcdefabcd"))

    def test_asking_again_keeps_the_chat_and_the_old_copy_until_answered(self):
        asker, owner, job_id = self.pair()
        asker.request(job_id)
        self.round_trip(asker, owner)
        asker.store.update(job_id, chat=[["you", "why?"]])
        record = asker.request(job_id)
        self.assertEqual(record["status"], JM.WAITING)
        self.assertTrue(record["bundle"])
        self.round_trip(asker, owner)
        self.assertEqual(asker.store.get(job_id)["chat"], [["you", "why?"]])
        self.assertEqual(asker.store.get(job_id)["status"], JM.RECEIVED)

    def test_a_document_review_is_sent_with_the_documents_text(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.repo), *args], check=True,
                           capture_output=True)
        git("init", "-q", "-b", "feature/login")
        (self.repo / "login.md").write_text("Sessions last 30 minutes.\n", encoding="utf-8")
        git("add", "login.md")
        git("-c", "user.name=Sam", "-c", "user.email=sam@example.com", "commit", "-qm", "doc")
        asker, owner = self.box("alex"), self.box("sam", store=JS.JobStore(
            self.tmp / "sam" / "jobs"))
        spec = D.DocJobSpec(project_dir=str(self.repo.parent), targets=(
            D.DocTarget("repo", "acme-be", str(self.repo), "feature/login",
                        ("login.md",)),), owner="Priya")
        job = J.Job(1, spec, queue.Queue())
        job.status, job.finished = J.DONE, self.now
        self.assertTrue(owner.jobs.store.save(JS.record_of(job)))
        asker.request(job.job_id)
        self.round_trip(asker, owner)
        bundle = asker.store.get(job.job_id)["bundle"]
        self.assertEqual(bundle["kind"], "docs")
        self.assertIn("Sessions last 30 minutes.", bundle["sources"])
        self.assertEqual(bundle["info"]["owner"], "Priya")
        self.assertNotIn(str(self.tmp), bundle["sources"])

    def test_a_command_line_job_is_answered_too(self):
        asker = self.box("alex")
        owner = self.box("sam")
        spec = J.JobSpec(project_dir=str(self.repo.parent), repo_name="acme-be",
                         pr_id="88", local_repo=str(self.repo), region="us-east-1")
        record = CJ.create(spec)
        CJ.log_path(record["id"]).write_text("reviewing\n", encoding="utf-8")
        asker.request(record["job_id"])
        self.round_trip(asker, owner)
        got = asker.store.get(record["job_id"])
        self.assertEqual(got["status"], JM.RECEIVED)
        self.assertEqual(got["bundle"]["log"], [["reviewing", None]])


class Refusals(Base):
    def test_a_request_signed_with_another_key_is_not_answered(self):
        _asker, owner, job_id = self.pair()
        stranger = self.box("mallory", key="x" * 48)
        stranger.request(job_id)
        stranger.tick()
        self.now += JM.ANSWER_EVERY + 1
        owner.tick()
        owner.tick()
        self.assertFalse([k for k in self.s3.objects if k.startswith("responses/")])
        self.assertEqual(self.events(owner), [])

    def test_a_forged_or_stale_answer_is_dropped(self):
        asker = self.box("alex")
        asker.request("abcdefabcd")
        asker.tick()
        name = f"responses/{asker.machine_id}/abcdefabcd.json.gz"
        for body in (b"not gzip",
                     JM.pack(JM.seal("x" * 48, JM.KIND_ANSWER, {"job_id": "abcdefabcd"})),
                     JM.pack(JM.seal(KEY, JM.KIND_ANSWER, {"job_id": "abcdefabcd",
                                                           "request_id": "an-older-one"}))):
            self.s3.put(("b", "r", "a"), name, body)
            self.now += JM.COLLECT_SLOW + 1
            asker.tick()
            self.assertEqual(asker.store.get("abcdefabcd")["status"], JM.WAITING)
            self.assertNotIn(name, self.s3.objects)

    def test_an_answer_that_expands_too_far_is_refused(self):
        with self.assertRaises(ValueError):
            JM.unpack(JM.pack("a" * 2000), limit=1000)

    def test_odd_fields_are_made_safe(self):
        out = JM.clean_bundle({"info": {"stages": "x", "documents": [1, {"file": "a"}],
                                        "findings": [{"traceability": "no"}, 7]},
                               "data": "no", "log": [["a"], ["b", 3]], "label": 9})
        self.assertEqual(out["info"]["stages"], {})
        self.assertEqual(out["info"]["findings"], [{"traceability": {}}])
        self.assertEqual(out["log"], [["b", None]])
        self.assertEqual(out["label"], "")

    def test_a_failed_send_is_shown_and_no_access_backs_off(self):
        asker = self.box("alex")
        self.s3.fail = "An error occurred (AccessDenied)"
        asker.request("abcdefabcd")
        asker.tick()
        record = asker.store.get("abcdefabcd")
        self.assertEqual(record["status"], JM.FAILED)
        self.assertIn("AccessDenied", record["problem"])
        self.now += JM.ANSWER_EVERY + 1
        asker.tick()
        calls = len(self.s3.wheres)
        self.now += JM.ANSWER_EVERY + 1
        asker.tick()
        self.assertEqual(len(self.s3.wheres), calls, "waits before trying again")
        self.assertIn("AccessDenied", asker.error)


class CliCommands(Base):
    def test_every_call_names_the_expected_bucket_owner(self):
        done = mock.Mock(returncode=0, stdout="", stderr="")
        with mock.patch.object(JM.subprocess, "run", return_value=done) as run:
            self.assertEqual(JM.S3Cli().list(("bkt", "us-east-1", "123456789012"), "p/"), [])
        cmd = run.call_args[0][0]
        self.assertEqual(cmd[:3], ["aws", "s3api", "list-objects-v2"])
        self.assertEqual(cmd[cmd.index("--expected-bucket-owner") + 1], "123456789012")


def _display():
    try:
        import tkinter
        root = tkinter.Tk()
        root.destroy()
        return True
    except Exception:  # noqa: BLE001
        return False


@unittest.skipUnless(_display(), "needs a display")
class Screens(Base):
    def setUp(self):
        super().setUp()
        import app as A
        self.A = A
        self.now = time.time()          # the app under test runs on the real clock
        C.set_username("Alex")
        C.set_queue(queue_arn=ARN)
        RQ.set_key(KEY)
        quiet = mock.patch.dict(os.environ, {"PRISM_DESKTOP_NOTIFY": "0"})
        quiet.start()
        self.addCleanup(quiet.stop)
        # Registered first, so it runs last: the destroyed window is collected here, on
        # the main thread. Collected later from a worker thread, Tcl aborts Python.
        self.addCleanup(self._collect)
        for target, name, value in (
                (A.App, "_ask_username_first_time", lambda _s: None),
                (A.App, "_load_models_async", lambda _s: None),
                (A.JM.Mailbox, "start", lambda _s: None),
                # No update check: its background thread would outlive the window.
                (A, "UpdateDialog", lambda *_a, **_k: None),
                (A.JM, "S3Cli", lambda: self.s3)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.app = A.App()
        self.addCleanup(self.app.destroy)
        self.addCleanup(self.app.review_queue.stop, 0.5)
        self.pump()

    def _collect(self):
        self.app = None
        gc.collect()

    def pump(self, seconds=0.4):
        end = time.time() + seconds
        while time.time() < end:
            self.app.update()
            time.sleep(0.02)

    def search(self, text):
        self.app.jobs_search.focus_set()
        self.A._set_entry_text(self.app.jobs_search, text)
        self.pump()

    def test_search_request_receive_view_and_chat(self):
        app = self.app
        store = JS.JobStore(self.tmp / "sam" / "jobs")
        owner = self.box("sam", store=store)
        job_id = self.stored_job(store)

        self.search(job_id[:6])
        self.assertFalse(app.request_btn.winfo_manager(), "a part of an ID offers nothing")
        self.search(job_id)
        self.assertTrue(app.request_btn.winfo_manager())

        app._request_searched_job()
        self.pump()
        self.assertEqual(app.jobs_kind, "requested")
        self.assertIn(job_id, app.req_rows)
        self.assertFalse(app.request_btn.winfo_manager())
        self.assertEqual(app.jobs_tabs["requested"]._text, "Requested jobs · 1")

        app.mailbox.tick()
        owner._answer_at = 0
        owner.tick()
        app.mailbox._collect_at = 0
        app.mailbox.tick()
        self.pump()
        self.assertEqual(app.mailbox.store.get(job_id)["status"], JM.RECEIVED)
        self.assertEqual(app.jobs_tabs["requested"]._text, "Requested jobs · 1  ●")

        app.show_requested(job_id)
        self.pump()
        self.assertIs(app.screen, app.requested_screen)
        shown = app.req_log.get("1.0", "end")
        for part in ("FINDINGS (1)", "REQUEST CHANGES", "Reading acme-be/a.py"):
            self.assertIn(part, shown)
        self.assertTrue(app.req_glance.winfo_manager())
        self.assertTrue(app.mailbox.store.get(job_id)["seen"])

        app._toggle_requested_chat()
        with mock.patch.object(self.A.CHAT, "ask", return_value=("Line 3.", "record")) as ask:
            self.assertTrue(app._send_requested_chat("where is it?"))
            self.pump(0.8)
        self.assertIn(job_id, ask.call_args[0][1])
        self.assertEqual(app.mailbox.store.get(job_id)["chat"],
                         [["you", "where is it?"], ["chat", "Line 3."]])

        app.show_jobs()
        self.search(job_id)
        self.assertEqual(app.jobs_kind, "requested")
        app._set_jobs_kind("pr")
        self.pump()
        self.assertFalse(app.request_btn.winfo_manager(), "already requested")
        self.assertEqual(app._jobs_empty_action, "requested")
        app._remove_requested(job_id)
        self.pump()
        self.assertEqual(app.req_rows, {})

    def test_no_offer_when_the_feature_is_off(self):
        C.set_job_mailbox(enabled=False)
        self.search("abcdefabcd")
        self.assertFalse(self.app.request_btn.winfo_manager())


if __name__ == "__main__":
    unittest.main()
