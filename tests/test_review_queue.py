"""Reviews from the shared queue - no Tkinter, no AWS.

The SQS side is a fake that records calls; jobs never run (max_parallel=0) and
are finished by hand, the way the UI thread would mark them. What matters:
nothing unsigned or tampered with runs, a request leaves the queue only once
its jobs here are finished, and closing PRISM hands unfinished ones back.
"""
import json
import os
import queue
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config as C  # noqa: E402
import jobs as J  # noqa: E402
import reviewqueue as RQ  # noqa: E402

KEY = "k" * 20 + "-team-signing-key-0123456789"
NOW = 1_800_000_000
ARN = "arn:aws:sqs:us-east-1:123456789012:prism-aws-alerts-review-requests.fifo"
URL = "https://sqs.us-east-1.amazonaws.com/123456789012/prism-aws-alerts-review-requests.fifo"


class Home(unittest.TestCase):
    """A fake ~/.prism and a working folder with a backend and a frontend clone."""

    def setUp(self):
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
        old_env = os.environ.pop(RQ.KEY_ENV, None)
        if old_env is not None:
            self.addCleanup(os.environ.__setitem__, RQ.KEY_ENV, old_env)
        self.proj = self.tmp / "work"
        self.clones = {}
        for t, name in (("BE", "acme-be"), ("FE", "acme-fe")):
            (self.proj / name / ".git").mkdir(parents=True)
            self.clones[t] = str(self.proj / name)
        self.settings = dict(C.QUEUE_DEFAULTS, enabled=True, queue_arn=ARN,
                             project_dir=str(self.proj), clones=dict(self.clones))

    def pr_payload(self, **kw):
        """What a producer sends for "PR review: - BE: 214 - FE: #88"."""
        p = {"request_id": "req-1", "type": "pr-review", "issued_at": NOW,
             "expires_at": NOW + 24 * 3600, "requested_by": "Alex",
             "pull_requests": [{"target": "BE", "pr_id": "214"},
                               {"target": "FE", "pr_id": "88"}]}
        p.update(kw)
        return p

    def doc_payload(self, **kw):
        p = {"request_id": "req-2", "type": "doc-review", "issued_at": NOW,
             "expires_at": NOW + 24 * 3600, "requested_by": "Alex", "owner": "Alex",
             "documents": [{"target": "BE", "branch": "feature/login",
                            "files": ["docs/a.md", "docs/b.md"]},
                           {"target": "FE", "branch": "develop", "files": ["README.md"]}]}
        p.update(kw)
        return p


# ---- signing ----------------------------------------------------------------------
class Signing(Home):
    def test_signed_message_verifies(self):
        body = RQ.make_envelope(KEY, self.pr_payload())
        payload = RQ.open_envelope(body, KEY)
        req = RQ.parse_payload(payload, now=NOW + 10)
        self.assertEqual([(p.target, p.pr_id) for p in req.pull_requests],
                         [("BE", "214"), ("FE", "88")])
        self.assertEqual(req.requested_by, "Alex")

    def test_tampered_payload_is_refused(self):
        env = json.loads(RQ.make_envelope(KEY, self.pr_payload()))
        env["payload"] = env["payload"].replace("214", "215")
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.open_envelope(json.dumps(env), KEY)
        self.assertEqual(cm.exception.code, "bad-signature")
        self.assertFalse(cm.exception.final, "left for the dead-letter queue, not deleted")

    def test_other_key_and_unsigned_are_refused(self):
        body = RQ.make_envelope("x" * 40, self.pr_payload())
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.open_envelope(body, KEY)
        self.assertEqual(cm.exception.code, "other-key")
        unsigned = json.dumps({"kind": RQ.ENVELOPE_KIND, "v": 1, "alg": RQ.ALGORITHM,
                               "payload": json.dumps(self.pr_payload()), "sig": "AAAA"})
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.open_envelope(unsigned, KEY)
        self.assertEqual(cm.exception.code, "bad-signature")
        for junk in ("not json", json.dumps(self.pr_payload()), "", None):
            with self.assertRaises(RQ.Rejected):
                RQ.open_envelope(junk, KEY)

    def test_key_is_saved_private_and_must_be_long(self):
        with self.assertRaises(ValueError):
            RQ.set_key("short")
        RQ.set_key(f"  {KEY}\n")
        self.assertEqual(RQ.get_key(), KEY)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(RQ.KEY_PATH.stat().st_mode), 0o600)
        self.assertNotIn(KEY, C.CONFIG_PATH.read_text() if C.CONFIG_PATH.exists() else "")
        RQ.set_key("")
        self.assertEqual(RQ.get_key(), "")


# ---- payload ----------------------------------------------------------------------
class Payload(Home):
    def test_expired_and_future_requests_leave_the_queue(self):
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.parse_payload(self.pr_payload(), now=NOW + 25 * 3600)
        self.assertEqual((cm.exception.code, cm.exception.final), ("expired", True))
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.parse_payload(self.pr_payload(), now=NOW - 3600)
        self.assertTrue(cm.exception.final)
        with self.assertRaises(RQ.Rejected):
            RQ.parse_payload(self.pr_payload(expires_at=NOW + 30 * 86400), now=NOW)

    def test_paths_cannot_leave_the_repository(self):
        for bad in ("../secret", "/etc/passwd", "C:/x", ".git/config", "-rf"):
            p = self.doc_payload()
            p["documents"][0]["files"] = [bad]
            with self.assertRaises(RQ.Rejected, msg=bad):
                RQ.parse_payload(p, now=NOW)
        for bad in ("-x", "a..b", "has space", "refs/heads/x"):
            p = self.doc_payload()
            p["documents"][0]["branch"] = bad
            with self.assertRaises(RQ.Rejected, msg=bad):
                RQ.parse_payload(p, now=NOW)

    def test_doc_owner_defaults_to_requester_and_persona_is_checked(self):
        req = RQ.parse_payload(self.doc_payload(), now=NOW)
        self.assertEqual(req.owner, "Alex")
        self.assertEqual(req.documents[0].files, ("docs/a.md", "docs/b.md"))
        with self.assertRaises(RQ.Rejected):
            RQ.parse_payload(self.doc_payload(persona="wizard"), now=NOW)
        p = self.doc_payload()
        p.pop("owner"), p.pop("requested_by")
        with self.assertRaises(RQ.Rejected):
            RQ.parse_payload(p, now=NOW)

    def test_queue_url_from_arn(self):
        self.assertEqual(RQ.queue_url(ARN), (URL, "us-east-1"))
        with self.assertRaises(ValueError):
            RQ.queue_url("arn:aws:sns:us-east-1:123456789012:topic")


# ---- specs ------------------------------------------------------------------------
class Specs(Home):
    remote = staticmethod(lambda clone: "codecommit::eu-west-1://" + Path(clone).name)

    def test_pr_request_becomes_one_job_per_repository(self):
        req = RQ.parse_payload(self.pr_payload(), now=NOW)
        specs = RQ.build_specs(req, self.settings, remote=self.remote)
        self.assertEqual([(s.repo_name, s.pr_id, s.local_repo) for s in specs],
                         [("acme-be", "214", self.clones["BE"]),
                          ("acme-fe", "88", self.clones["FE"])])
        s = specs[0]
        self.assertEqual((s.origin, s.origin_ref, s.region), ("queue", "req-1", "eu-west-1"))
        self.assertFalse(s.do_merge, "the queue reviews; merging is opt-in")
        self.assertTrue(s.do_review and s.do_update_desc and not s.dry_run)
        self.assertIn("via queue", s.summary_bits())

    def test_doc_request_becomes_one_doc_job(self):
        req = RQ.parse_payload(self.doc_payload(), now=NOW)
        (spec,) = RQ.build_specs(req, self.settings, remote=self.remote)
        self.assertEqual(spec.kind, "docs")
        self.assertEqual([(t.role, t.branch) for t in spec.targets],
                         [("BE", "feature/login"), ("FE", "develop")])
        self.assertEqual(spec.owner, "Alex")
        self.assertIn("via queue", spec.summary_bits())

    def test_missing_clone_is_left_for_another_client(self):
        req = RQ.parse_payload(self.pr_payload(), now=NOW)
        settings = dict(self.settings, clones={"BE": self.clones["BE"]})
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.build_specs(req, settings, remote=self.remote)
        self.assertEqual((cm.exception.code, cm.exception.final), ("not-set-up", False))


# ---- the consumer -----------------------------------------------------------------
class FakeSqs:
    def __init__(self):
        self.calls = []

    def delete(self, url, region, receipt):
        self.calls.append(("delete", receipt))

    def change_visibility(self, url, region, receipt, seconds):
        self.calls.append(("visibility", receipt, seconds))


class Consumer(Home):
    def setUp(self):
        super().setUp()
        self.sqs = FakeSqs()
        # Never a real pipeline (a document job brings its own runner): a job that
        # "starts" only changes status, and is finished by hand.
        self.manager = J.JobManager(queue.Queue(), max_parallel=0)
        self.manager._launch = lambda job: setattr(job, "status", J.RUNNING)
        self.rq = RQ.QueueConsumer(settings=self.settings, key=KEY, sqs=self.sqs,
                                   clock=lambda: NOW + 5)
        old = RQ._remote
        RQ._remote = Specs.remote
        self.addCleanup(setattr, RQ, "_remote", old)
        # build_specs captured _remote as a default; route through the patched one.
        old_build = RQ.build_specs
        RQ.build_specs = lambda req, s, remote=None: old_build(req, s, remote=Specs.remote)
        self.addCleanup(setattr, RQ, "build_specs", old_build)

    def message(self, payload, key=KEY, receipt="r1"):
        return {"MessageId": receipt + "-id", "ReceiptHandle": receipt,
                "Body": RQ.make_envelope(key, payload)}

    def take(self, m):
        self.rq._take(m, URL, "us-east-1", self.settings, KEY)
        self.rq._drain_ops()

    def test_signed_request_runs_and_leaves_the_queue_only_when_finished(self):
        self.take(self.message(self.pr_payload()))
        self.assertTrue(self.rq.pump(self.manager))
        jobs = list(self.manager.jobs.values())
        self.assertEqual([j.label for j in jobs], ["acme-be #214", "acme-fe #88"])
        self.rq._drain_ops()
        self.assertEqual(self.sqs.calls, [], "held while the jobs run")
        jobs[0].status = J.DONE
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(self.sqs.calls, [], "one job still running")
        jobs[1].status = J.ERROR
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(self.sqs.calls, [("delete", "r1")])
        self.assertIn("req-1", self.rq.done)

    def test_a_failed_delete_is_retried_and_the_request_stays_reserved(self):
        now = [NOW + 5]
        self.rq.clock = lambda: now[0]
        failing = [True]
        real_delete = self.sqs.delete

        def delete(url, region, receipt):
            if failing[0]:
                raise RuntimeError("network down")
            real_delete(url, region, receipt)
        self.sqs.delete = delete
        self.take(self.message(self.pr_payload()))
        self.rq.pump(self.manager)
        for j in self.manager.jobs.values():
            j.status = J.DONE
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertIn("req-1", self.rq.done, "recorded even before the delete succeeds")
        now[0] += RQ.HEARTBEAT
        self.rq._heartbeat()
        self.assertIn(("visibility", "r1", RQ.VISIBILITY), self.sqs.calls,
                      "kept hidden from other PRISMs while the delete is retried")
        failing[0] = False
        self.rq._retry_deletes()
        self.assertIn(("delete", "r1"), self.sqs.calls)
        self.assertEqual(self.rq._undeleted, {})

    def test_request_for_a_review_already_running_settles_with_it(self):
        self.take(self.message(self.pr_payload(), receipt="r1"))
        self.rq.pump(self.manager)
        jobs = list(self.manager.jobs.values())
        again = self.pr_payload(request_id="req-9")
        self.take(self.message(again, receipt="r9"))
        self.assertFalse(self.rq.pump(self.manager), "no second job for the same PRs")
        self.assertEqual(len(self.manager.jobs), 2)
        self.rq._drain_ops()
        self.assertEqual(self.sqs.calls, [])
        for j in jobs:
            j.status = J.DONE
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(sorted(self.sqs.calls), [("delete", "r1"), ("delete", "r9")])

    def test_replayed_request_is_not_reviewed_again(self):
        self.rq.done.add("req-1", NOW + 3600)
        self.take(self.message(self.pr_payload()))
        self.assertEqual(self.sqs.calls, [("delete", "r1")])
        self.assertFalse(self.rq.pump(self.manager))
        self.assertEqual(self.manager.jobs, {})

    def test_forged_request_never_becomes_a_job(self):
        self.take(self.message(self.pr_payload(), key="y" * 40))
        self.rq.pump(self.manager)
        self.assertEqual(self.manager.jobs, {})
        self.assertEqual(self.sqs.calls, [("visibility", "r1", RQ.RELEASE_DELAY)])

    def test_expired_request_is_removed(self):
        self.rq.clock = lambda: NOW + 2 * 86400
        self.take(self.message(self.pr_payload()))
        self.assertEqual(self.sqs.calls, [("delete", "r1")])
        self.assertNotIn("req-1", self.rq.done)

    def test_closing_hands_unfinished_requests_back(self):
        self.take(self.message(self.pr_payload()))
        self.rq.pump(self.manager)
        self.rq.stop()
        self.assertEqual(self.sqs.calls, [("visibility", "r1", 0)])
        self.assertNotIn("req-1", self.rq.done)

    def test_a_client_holds_at_most_two_requests(self):
        self.manager.max_parallel = 4          # job slots free: only the request cap bites
        for i in (1, 2):
            p = self.doc_payload(request_id=f"req-d{i}")
            p["documents"] = [dict(p["documents"][0], files=[f"docs/{i}.md"])]
            self.take(self.message(p, receipt=f"r{i}"))
            self.rq.pump(self.manager)
        self.assertEqual(self.rq.held_count, 2)
        self.assertFalse(self.rq.capacity.is_set(), "two requests held: take no third")
        next(iter(self.manager.jobs.values())).status = J.DONE
        self.rq.pump(self.manager)
        self.assertEqual(self.rq.held_count, 1)
        self.assertTrue(self.rq.capacity.is_set(), "one finished: room for one more")

    def test_room_is_offered_only_when_idle_and_ready(self):
        self.manager.max_parallel = 2
        self.rq.pump(self.manager)
        self.assertTrue(self.rq.capacity.is_set())
        self.rq.reconfigure(dict(self.settings, enabled=False), KEY)
        self.rq.pump(self.manager)
        self.assertFalse(self.rq.capacity.is_set())
        self.rq.reconfigure(self.settings, "")
        self.rq.pump(self.manager)
        self.assertFalse(self.rq.capacity.is_set(), "no key, no polling")


# ---- settings -------------------------------------------------------
class Settings(Home):
    def test_queue_settings_default_off_and_coerce(self):
        self.assertFalse(C.get_queue()["enabled"])
        C.set_queue(enabled="yes", clones={"BE": " /x ", "QA": "/y"}, auto_merge=1)
        q = C.get_queue()
        self.assertEqual((q["enabled"], q["auto_merge"], q["clones"]), (False, False, {"BE": "/x"}))


if __name__ == "__main__":
    unittest.main()


