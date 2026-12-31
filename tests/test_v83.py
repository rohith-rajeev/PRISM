"""v8.3: default models per surface, queue kinds and the picked-up notice, Jira as a
requirement source, jobs kept on disk, and PR reviews that must cover every change."""
import io
import json
import os
import queue
import stat
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import cli_jobs as CJ  # noqa: E402
import config as C  # noqa: E402
import docreview as DR  # noqa: E402
import jiraread as JIRA  # noqa: E402
import jobs as J  # noqa: E402
import jobstore as JS  # noqa: E402
import notifier  # noqa: E402
import orchestrator as O  # noqa: E402
import config as CFG_  # noqa: E402
import reviewqueue as RQ  # noqa: E402
from test_review_queue import ARN, KEY, NOW, URL, Consumer, FakeSqs, Home  # noqa: E402,F401


# ---- 1. default models ---------------------------------------------------------------
class DefaultModels(Home):
    def test_gui_and_queue_models_are_their_own_settings(self):
        self.assertEqual(C.get_gui()["model"], "")
        self.assertEqual(C.get_queue()["model"], "")
        C.set_gui(model="anthropic/claude-sonnet-5-5")
        C.set_queue(model="openai/x")
        C.set_cli(model="cli/model")
        self.assertEqual(C.get_gui()["model"], "anthropic/claude-sonnet-5-5")
        self.assertEqual(C.get_queue()["model"], "openai/x")
        self.assertEqual(C.get_cli()["model"], "cli/model")

    def test_queue_jobs_run_on_the_queue_model(self):
        remote = lambda clone: "codecommit::us-east-1://" + Path(clone).name  # noqa: E731
        req = RQ.parse_payload(self.pr_payload(), now=NOW)
        specs = RQ.build_specs(req, dict(self.settings, model="m/queue"), remote=remote)
        self.assertEqual({s.model for s in specs}, {"m/queue"})
        doc = RQ.parse_payload(self.doc_payload(), now=NOW)
        (spec,) = RQ.build_specs(doc, dict(self.settings, model=""), remote=remote)
        # v10.0: empty follows the desktop's default model, named (config.default_model).
        self.assertEqual(spec.model, CFG_.default_model(), "empty: the desktop default")


# ---- 5. which kinds a client takes ---------------------------------------------------------
class Kinds(Home):
    remote = staticmethod(lambda clone: "codecommit::us-east-1://" + Path(clone).name)

    def test_both_by_default_and_either_can_be_turned_off(self):
        self.assertEqual(RQ.accepted_types(C.get_queue()), (RQ.TYPE_PR, RQ.TYPE_DOC))
        s = dict(self.settings, accept_doc=False)
        req = RQ.parse_payload(self.doc_payload(), now=NOW)
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.build_specs(req, s, remote=self.remote)
        self.assertEqual((cm.exception.code, cm.exception.final), ("not-accepted", False))
        self.assertTrue(RQ.build_specs(RQ.parse_payload(self.pr_payload(), now=NOW), s,
                                       remote=self.remote))

    def test_neither_kind_is_not_ready(self):
        s = dict(self.settings, accept_pr=False, accept_doc=False)
        self.assertTrue(any("Neither" in p for p in RQ.readiness(s, KEY)))

    def test_one_queue_or_a_separate_document_queue(self):
        self.assertEqual(RQ.sources(self.settings), [(URL, "us-east-1", ("pr-review",
                                                                          "doc-review"))])
        doc_arn = ARN.replace("requests.fifo", "docs.fifo")
        both = dict(self.settings, doc_queue_arn=doc_arn)
        self.assertEqual([k for _u, _r, k in RQ.sources(both)],
                         [("pr-review",), ("doc-review",)])
        only_docs = dict(both, accept_pr=False)
        (src,) = RQ.sources(only_docs)
        self.assertTrue(src[0].endswith("docs.fifo"), "a docs-only client never reads PRs")


class NotAcceptedGoesBackSoon(Consumer):
    def test_a_kind_not_taken_is_handed_back_quickly_and_silently(self):
        self.settings["accept_doc"] = False      # what the poll loop hands _take
        self.take(self.message(self.doc_payload()))
        self.assertEqual(self.sqs.calls, [("visibility", "r1", RQ.NOT_ACCEPTED_DELAY)])
        self.assertFalse(any("Skipped" in e for e in self.rq.events))


# ---- 2. who picked it up --------------------------------------------------------------------
class PickedUpHome(Consumer):
    def setUp(self):
        super().setUp()
        self.posted = []
        self.rq._post = lambda hook, message, thread="", what="": self.posted.append(
            (hook, message, thread)) or True
        C.set_username("Sam")
        # Never this machine's own git email or host name in a test.
        real = RQ.reviewer_identity
        patch = mock.patch.object(RQ, "reviewer_identity", lambda settings, **k: real(
            settings, **(k or {"git_email": lambda: "", "hostname": lambda: "box-1"})))
        patch.start()
        self.addCleanup(patch.stop)
        C.set_webhook_url("https://chat.example/pr?key=k")
        C.set_docs_webhook_url("https://chat.example/docs?key=k")


class PickedUp(PickedUpHome):
    def test_payload_carries_the_thread_and_requester(self):
        req = RQ.parse_payload(self.pr_payload(chat_thread="spaces/S/threads/T",
                                               requested_by_id="users/42"), now=NOW)
        self.assertEqual((req.chat_thread, req.requested_by_id),
                         ("spaces/S/threads/T", "users/42"))
        odd = RQ.parse_payload(self.pr_payload(chat_thread="../x", requested_by_id="me"),
                               now=NOW)
        self.assertEqual((odd.chat_thread, odd.requested_by_id), ("", ""),
                         "an odd shape is ignored, not trusted")

    def test_taking_a_request_tells_its_thread_who_and_which_job(self):
        self.rq.settings["contact"] = "sam@example.com"
        self.take(self.message(self.pr_payload(chat_thread="spaces/S/threads/T",
                                               requested_by_id="users/42")))
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        (hook, message, thread) = self.posted[0]
        self.assertEqual((hook, thread), ("https://chat.example/pr?key=k",
                                          "spaces/S/threads/T"))
        self.assertIn("<users/42>", message["text"])
        self.assertIn("picked up by *Sam*", message["text"])
        self.assertNotIn("sam@example.com", json.dumps(message),
                         "the contact (an email) is never shown in the chat")
        card = json.dumps(message["cardsV2"])
        for needle in ("Review request picked up", "Backend #214", "Frontend #88",
                       "Requested by", "Alex", "Reviewer", "Reference", "req-1"):
            self.assertIn(needle, card)
        for job in self.manager.jobs.values():
            self.assertIn(job.job_id, card)
            self.assertEqual(job.spec.chat_thread, "spaces/S/threads/T",
                             "the finished card answers in the same thread")

    def test_documents_use_the_document_webhook_and_no_webhook_is_just_a_note(self):
        self.take(self.message(self.doc_payload()))
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(self.posted[0][0], "https://chat.example/docs?key=k")
        card = json.dumps(self.posted[0][1]["cardsV2"], ensure_ascii=False)
        self.assertIn("Sam · box-1", card)
        for needle in ("Document review", "Backend · feature/login",
                       "docs/a.md, docs/b.md", "Frontend · develop", "README.md"):
            self.assertIn(needle, card)
        C.set_webhook_url("")
        self.take(self.message(self.pr_payload(request_id="req-7"), receipt="r7"))
        self.rq.pump(self.manager)
        self.rq._drain_ops()
        self.assertEqual(len(self.posted), 1)
        self.assertTrue(any("No Google Chat webhook" in e for e in self.rq.events))

    def test_identity_falls_back_to_git_email_and_names_the_machine(self):
        name, contact, machine = RQ.reviewer_identity(
            {"contact": ""}, git_email=lambda: "me@git.example", hostname=lambda: "LAPTOP-7")
        self.assertEqual((name, contact, machine), ("Sam", "me@git.example", "LAPTOP-7"))


class ThreadedPosts(unittest.TestCase):
    def post(self, codes):
        sent = []

        def urlopen(req, timeout=None, context=None):
            sent.append((req.full_url, json.loads(req.data)))
            code = codes.pop(0)
            if code != 200:
                raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO())
            return io.BytesIO(b"{}")
        with mock.patch.object(notifier.urllib.request, "urlopen", urlopen):
            ok = notifier.post_text("https://chat.example/w?key=k", "hi",
                                    thread="spaces/S/threads/T")
        return ok, sent

    def test_answers_in_the_thread(self):
        ok, sent = self.post([200])
        self.assertTrue(ok)
        self.assertIn("messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD", sent[0][0])
        self.assertEqual(sent[0][1]["thread"], {"name": "spaces/S/threads/T"})

    def test_a_thread_from_another_space_falls_back_to_a_plain_post(self):
        ok, sent = self.post([400, 200])
        self.assertTrue(ok)
        self.assertNotIn("thread", sent[1][1])


class UnsentPosts(unittest.TestCase):
    def post(self, error, fn=notifier.post_message, message=None):
        def urlopen(req, timeout=None, context=None):
            raise error
        with mock.patch.object(notifier.urllib.request, "urlopen", urlopen):
            return fn("https://chat.example/w?key=k", message or {"text": "hi"})

    def status(self, code):
        return urllib.error.HTTPError("u", code, "no", {}, io.BytesIO())

    def test_only_a_post_that_cannot_appear_twice_is_worth_another_try(self):
        for error in (self.status(429), self.status(503), urllib.error.URLError("no network")):
            self.assertIs(self.post(error), notifier.TRY_LATER, error)
        # A refused webhook will not get better; a reply that never came may have posted.
        for error in (self.status(401), TimeoutError("read timed out")):
            self.assertIs(self.post(error), False, error)

    def test_other_posts_still_answer_plain_true_or_false(self):
        self.assertIs(self.post(self.status(429), notifier.post_text, "hi"), False)


class NoticeRetried(PickedUpHome):
    def setUp(self):
        super().setUp()
        self.now = NOW + 5
        self.rq.clock = lambda: self.now
        self.answers = []
        self.rq._post = lambda hook, message, thread="", what="": (
            self.posted.append(message) or (self.answers.pop(0) if self.answers else True))

    def taken(self):
        self.take(self.message(self.pr_payload(chat_thread="spaces/S/threads/T")))
        self.rq.pump(self.manager)
        self.rq._drain_ops()

    def later(self, seconds):
        self.now += seconds
        self.rq._retry_posts()

    def test_a_turned_away_notice_is_sent_again_after_a_pause(self):
        self.answers = [notifier.TRY_LATER, notifier.TRY_LATER]
        self.taken()
        self.later(1)
        self.assertEqual(len(self.posted), 1, "not before its time")
        self.later(5)
        self.later(15)
        self.later(1000)
        self.assertEqual(len(self.posted), 3, "sent once it got through, and not again")

    def test_it_gives_up_and_says_so(self):
        self.answers = [notifier.TRY_LATER] * 10
        self.taken()
        for _ in range(10):
            self.later(100)
        self.assertEqual(len(self.posted), 1 + len(RQ.POST_RETRY_DELAYS))
        self.assertTrue(any("Could not tell the chat" in e for e in self.rq.events))

    def test_a_refused_webhook_is_not_retried(self):
        self.answers = [False]
        self.taken()
        self.later(1000)
        self.assertEqual(len(self.posted), 1)

    def test_no_notice_once_the_review_is_over(self):
        self.answers = [notifier.TRY_LATER]
        self.taken()
        for job in self.manager.jobs.values():
            job.status = J.DONE
        self.rq.pump(self.manager)
        self.later(100)
        self.assertEqual(len(self.posted), 1)

    def test_an_unexpected_error_does_not_lose_the_work_behind_it(self):
        self.rq._post = mock.Mock(side_effect=ValueError("boom"))
        self.take(self.message(self.pr_payload()))
        self.rq.pump(self.manager)
        for job in self.manager.jobs.values():
            job.status = J.DONE
        self.rq.pump(self.manager)          # queued behind the notice: the delete
        self.rq._drain_ops()
        self.assertEqual(self.sqs.calls, [("delete", "r1")])


# ---- 3. Jira ---------------------------------------------------------------------------------
class JiraHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        for mod, name, value in ((C, "CONFIG_DIR", home), (C, "CONFIG_PATH", home / "c.json"),
                                 (JIRA, "TOKEN_PATH", home / "jira-token"),
                                 (JIRA, "CACHE_DIR", home / "jira-cache")):
            old = getattr(mod, name)
            setattr(mod, name, value)
            self.addCleanup(setattr, mod, name, old)
        old = os.environ.pop(JIRA.TOKEN_ENV, None)
        if old is not None:
            self.addCleanup(os.environ.__setitem__, JIRA.TOKEN_ENV, old)
        self.home = home


ISSUE = {"key": "ABC-12", "names": {"customfield_1": "Acceptance Criteria",
                                    "customfield_2": "Story points"},
         "fields": {"summary": "Login with SSO", "description": "Users sign in with SSO.",
                    "issuetype": {"name": "Story"}, "status": {"name": "To Do"},
                    "customfield_1": {"type": "doc", "content": [
                        {"type": "paragraph", "content": [{"type": "text",
                                                           "text": "Lockout after 5 tries"}]}]},
                    "customfield_2": 5,
                    "comment": {"comments": [{"author": {"displayName": "Sam"},
                                              "created": "2026-12-01T10:00", "body": "Also MFA"}]}}}


class Jira(JiraHome):
    def opener(self, answers):
        self.requests = []

        def urlopen(req, timeout=None, context=None):
            self.requests.append(req)
            a = answers.pop(0)
            if isinstance(a, int):
                raise urllib.error.HTTPError(req.full_url, a, "x", {}, io.BytesIO())
            return io.BytesIO(json.dumps(a).encode())
        return urlopen

    def test_ids_are_read_from_text_and_links(self):
        self.assertEqual(JIRA.parse_ids("abc-12, https://x.atlassian.net/browse/XY-3 abc-12"),
                         ("ABC-12", "XY-3"))
        with self.assertRaises(ValueError):
            JIRA.parse_ids("ABC-12, not-a-key!")
        self.assertEqual(JIRA.valid_ids(["bad"]), ())

    def test_settings_and_a_private_token(self):
        self.assertIn("No Jira address", JIRA.problem())
        JIRA.set_settings(url="team.atlassian.net", email="me@x.com")
        JIRA.set_token("tok-123")
        s = JIRA.get_settings()
        self.assertEqual((s["url"], s["email"], s["token"]),
                         ("https://team.atlassian.net", "me@x.com", "tok-123"))
        self.assertNotIn("tok-123", C.CONFIG_PATH.read_text())
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(JIRA.TOKEN_PATH.stat().st_mode), 0o600)
        with self.assertRaises(ValueError):
            JIRA.set_settings(url="http://plain.example")

    def test_only_get_requests_and_the_ticket_becomes_a_requirement_file(self):
        client = JIRA.JiraClient("https://team.atlassian.net", "tok", "me@x.com",
                                 opener=self.opener([ISSUE]))
        (path,) = JIRA.fetch(["ABC-12"], self.home / "out", client=client)
        self.assertEqual([r.get_method() for r in self.requests], ["GET"])
        self.assertTrue(self.requests[0].headers["Authorization"].startswith("Basic "))
        text = path.read_text()
        for needle in ("# ABC-12: Login with SSO", "Users sign in with SSO.",
                       "## Acceptance Criteria", "Lockout after 5 tries", "Also MFA",
                       "https://team.atlassian.net/browse/ABC-12"):
            self.assertIn(needle, text)
        self.assertNotIn("Story points", text)
        self.assertEqual(JIRA.cached("abc-12"), text, "kept for the job chat")
        self.assertFalse(any(hasattr(client, m) for m in ("post", "put", "delete", "update")))

    def test_an_unreadable_ticket_stops_the_review_without_the_token(self):
        client = JIRA.JiraClient("https://j.example", "secret-tok", opener=self.opener([404]))
        with self.assertRaises(JIRA.JiraError) as cm:
            JIRA.fetch(["ABC-1"], self.home / "o", client=client)
        self.assertIn("ABC-1", str(cm.exception))
        self.assertNotIn("secret-tok", str(cm.exception))
        self.assertTrue(self.requests[0].headers["Authorization"].startswith("Bearer "))

    def test_a_document_review_carries_its_jira_ids_everywhere(self):
        spec = DR.DocJobSpec(project_dir="", owner="Al", jira_ids=("abc-1", "bad id"),
                             targets=(DR.DocTarget(role=DR.ROLE_NONE, repo_name="",
                                                   local_repo="", branch="", files=(),
                                                   uploads=(DR.Upload("/tmp/a.md", ""),)),))
        self.assertEqual(spec.jira_ids, (), "a bad id in the list drops the list")
        spec = DR.DocJobSpec(project_dir="", owner="Al", jira_ids=("abc-1",),
                             targets=spec.targets)
        self.assertEqual(spec.jira_ids, ("ABC-1",))
        self.assertTrue(spec.has_requirements)
        self.assertIn("Jira ABC-1", spec.summary_bits())
        self.assertNotIn("no requirements", spec.summary_bits())
        self.assertEqual(spec.pipeline_kwargs()["jira_ids"], ("ABC-1",))
        back = CJ.spec_from_dict(CJ.spec_to_dict(spec))
        self.assertEqual(back.jira_ids, ("ABC-1",))

    def test_a_queued_document_review_may_name_jira(self):
        req = RQ.parse_payload({"request_id": "r", "type": "doc-review", "issued_at": NOW,
                                "requested_by": "Al", "jira_ids": ["abc-9"],
                                "documents": [{"target": "BE", "branch": "b",
                                               "files": ["a.md"]}]}, now=NOW)
        self.assertEqual(req.jira_ids, ("ABC-9",))
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.parse_payload({"request_id": "r", "type": "doc-review", "issued_at": NOW,
                              "requested_by": "Al", "jira_ids": ["nope"],
                              "documents": [{"target": "BE", "branch": "b",
                                             "files": ["a.md"]}]}, now=NOW)
        self.assertTrue(cm.exception.final)


# ---- 4. jobs on disk --------------------------------------------------------------------------
class OnDisk(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        for name, value in (("CONFIG_DIR", self.tmp / ".prism"),
                            ("CONFIG_PATH", self.tmp / ".prism" / "config.json")):
            old = getattr(C, name)
            setattr(C, name, value)
            self.addCleanup(setattr, C, name, old)
        self.store = JS.JobStore()
        self.assertEqual(self.store.root, self.tmp / ".prism" / "jobs")

    def manager(self):
        return J.JobManager(queue.Queue(), store=self.store, runner=lambda **k: {})

    def spec(self, pr="5", **kw):
        return J.JobSpec(project_dir=str(self.tmp), repo_name="r", pr_id=pr, **kw)

    def doc_spec(self):
        return DR.DocJobSpec(project_dir=str(self.tmp), owner="Al", targets=(DR.DocTarget(
            role="BE", repo_name="x", local_repo=str(self.tmp), branch="b",
            files=("a.md",)),))

    def finish(self, m, job, verdict="Approve"):
        job.status, job.verdict_raw = J.DONE, verdict
        m.flush()

    def test_a_job_survives_a_restart_with_its_output_chat_and_origin(self):
        m = self.manager()
        job = m.create(self.spec(origin="queue", origin_ref="req-1",
                                 chat_thread="spaces/S/threads/T"))
        for i in range(30):
            job.append_log(f"line {i}", "ok" if i % 2 else None)
        job.chat.append(("you", "why?"))
        self.finish(m, job)
        again = self.manager()
        self.assertEqual(again.restore(), 1)
        (back,) = again.jobs.values()
        self.assertEqual((back.job_id, back.status, back.verdict_raw),
                         (job.job_id, J.DONE, "Approve"))
        self.assertEqual((back.spec.origin, back.spec.origin_ref, back.spec.chat_thread),
                         ("queue", "req-1", "spaces/S/threads/T"))
        self.assertEqual(back.chat, [("you", "why?")])
        self.assertEqual(list(back.log)[-1], ("line 29", "ok"))

    def test_a_job_that_was_running_comes_back_stopped(self):
        m = self.manager()
        job = m.create(self.doc_spec())
        job.status = J.RUNNING
        job.stages = {"doc_review": "active"}
        m.flush()
        m2 = self.manager()
        m2.restore()
        (back,) = m2.jobs.values()
        self.assertEqual(back.status, J.STOPPED)
        self.assertEqual(back.stages["doc_review"], "error")
        self.assertIn(JS.INTERRUPTED_NOTE, back.log[-1][0])

    def test_finished_output_leaves_memory_until_it_is_read(self):
        m = self.manager()
        job = m.create(self.spec())
        job.append_log("hello")
        self.finish(m, job)
        m.unload_idle()
        self.assertIsNone(job._log)
        self.assertEqual(job._unwritten, [], "all of it on disk first")
        self.assertEqual(list(job.log), [("hello", None)])
        running = m.create(self.spec(pr="6"))
        running.status = J.RUNNING
        m.unload_idle()
        self.assertIsNotNone(running._log, "a running job keeps its output")

    def test_old_jobs_stay_on_disk_and_a_job_id_search_brings_them_back(self):
        m = self.manager()
        ids = []
        for n in range(5):
            job = m.create(self.spec(pr=str(n)))
            self.finish(m, job)
            ids.append(job.job_id)
        self.assertEqual(m.trim(2), 3)
        self.assertEqual(len(m.jobs), 2)
        self.assertEqual(len(self.store.ids()), 5)
        m2 = self.manager()
        m2.restore(limit=1)
        (found,) = m2.load_matching(ids[0][:6])
        self.assertEqual(found.job_id, ids[0])
        self.assertEqual(m2.load_matching(ids[0][:3]), [], "too short to search the disk")

    def test_the_cross_and_clear_all_delete_from_disk(self):
        m = self.manager()
        a = m.create(self.spec(pr="1"))
        self.finish(m, a)
        m.remove(a.id)
        self.assertNotIn(a.job_id, self.store.ids())
        prs = [m.create(self.spec(pr=str(n))) for n in (2, 3)]
        doc = m.create(self.doc_spec())
        for j in prs + [doc]:
            self.finish(m, j)
        live = m.create(self.spec(pr="9"))
        live.status = J.RUNNING
        m.trim(0)                         # one finished PR job only on disk now
        m.flush()
        self.assertEqual(m.clear_finished("pr"), 2)
        self.assertEqual(sorted(self.store.ids()), sorted([doc.job_id, live.job_id]))
        self.assertIn(live.id, m.jobs, "running jobs are kept")

    def test_housekeeping_drops_old_and_excess_jobs(self):
        now = [1000.0 * 86400]
        store = JS.JobStore(clock=lambda: now[0])
        for n, age_days in enumerate((1, 2, 400)):
            store.save({"job_id": f"{n:010x}", "created": now[0] - age_days * 86400,
                        "finished": now[0] - age_days * 86400, "status": "done"})
        self.assertEqual(store.prune(keep_days=180, keep_max=1), 2)
        self.assertEqual(store.ids(), ["0000000000"])


# ---- PR reviews cover every change ------------------------------------------------------
FILES = ["src/app.py", "src/db.py", "infra/main.tf"]
REPORT = ("**Verdict:** ✅ Approve\n**Impact score:** 3/10 - small\n\n### Findings\n\n"
          "### Summary\nAdds a cache.\n{coverage}\n")


class Coverage(unittest.TestCase):
    def test_a_full_report_has_no_gaps(self):
        report = REPORT.format(coverage="Coverage: 3 of 3 changed files reviewed - all.")
        self.assertEqual(O.coverage_gaps(report, FILES), ([], []))

    def test_short_counts_and_named_files_are_gaps(self):
        report = REPORT.format(coverage="Coverage: 2 of 3 changed files reviewed. I did not "
                                        "reach main.tf due to the budget.")
        missing, reasons = O.coverage_gaps(report, FILES)
        self.assertEqual(missing, ["infra/main.tf"])
        self.assertTrue(any("2 of 3" in r for r in reasons))

    def test_honest_negatives_are_not_gaps(self):
        report = REPORT.format(coverage="Coverage: 3 of 3 changed files reviewed. Files not "
                                        "reviewed: none. Code outside the diff was not "
                                        "reviewed. Tests were not run.")
        self.assertEqual(O.coverage_gaps(report, FILES), ([], []))

    def run_complete(self, first, replies, files=FILES):
        sent = []

        def turn(prompt, *a, **k):
            sent.append(prompt)
            return 0, replies.pop(0), "sid"
        with mock.patch.object(O, "pr_changed_files", lambda repo, spec: list(files)), \
                mock.patch.object(O, "_continue_turn", turn):
            out, _sid = O._complete_coverage(first, "sid", "/repo", "a...b", "/proj",
                                             lambda *a, **k: None, None, None, None,
                                             "pr-reviewer")
        return out, sent

    def test_the_reviewer_is_sent_back_for_what_it_missed(self):
        first = REPORT.format(coverage="Coverage: 2 of 3 changed files reviewed; did not "
                                       "review src/db.py.")
        full = REPORT.format(coverage="Coverage: 3 of 3 changed files reviewed.")
        out, sent = self.run_complete(first, [full])
        self.assertEqual(out, full)
        self.assertIn("src/db.py", sent[0])
        self.assertNotIn(O.CUT_SHORT_MARKER, out)

    def test_still_incomplete_after_the_rounds_is_partial_and_never_merged(self):
        first = REPORT.format(coverage="Coverage: 1 of 3 changed files reviewed.")
        out, sent = self.run_complete(first, [first, first])
        self.assertEqual(len(sent), O.MAX_COVERAGE_ROUNDS)
        self.assertIn(O.CUT_SHORT_MARKER, out)    # the pipeline's mark for "partial"

    def test_a_complete_review_costs_no_extra_turn(self):
        full = REPORT.format(coverage="Coverage: 3 of 3 changed files reviewed.")
        out, sent = self.run_complete(full, [])
        self.assertEqual((out, sent), (full, []))

    def test_a_cut_short_review_must_say_it_covered_everything(self):
        first = REPORT.format(coverage="Covered what I could.") + \
            f"\n{O.CUT_SHORT_MARKER}: stalled]\n"
        silent = REPORT.format(coverage="Looks fine.")
        out, _sent = self.run_complete(first, [silent, silent])
        self.assertIn(O.CUT_SHORT_MARKER, out)
        full = REPORT.format(coverage="Coverage: 3 of 3 changed files reviewed.")
        out, _sent = self.run_complete(first, [full])
        self.assertNotIn(O.CUT_SHORT_MARKER, out)



# ---- a run that could not be done is told to the chat -------------------------------------
class FailureCards(unittest.TestCase):
    def test_failures_of_the_request_are_told_and_prisms_own_are_not(self):
        told = {
            "Branch 'feature/x' was not found in acme-be, locally or on origin.":
                "A branch was not found",
            "Could not read pull request 214: An error occurred "
            "(PullRequestDoesNotExistException)": "The pull request was not found",
            "aws codecommit get-pull-request failed:\nAn error occurred (AccessDeniedException)":
                "Access was refused",
            "PRISM could not fetch the pull request's branches from CodeCommit ... Cause: the "
            "branch no longer exists on CodeCommit": "A branch was not found",
            "Jira ABC-1: not found or no permission (404).": "A Jira ticket could not be read",
            "Merge still failed after syncing main into feat: merge conflict in a.py":
                "The branches conflict",
        }
        for text, headline in told.items():
            self.assertEqual(notifier.request_problem(RuntimeError(text))[0], headline, text)
        for exc in (RuntimeError("Review run failed (exit 1). The engine's last output: 403"),
                    RuntimeError("Local clone path not found: /home/me/x"),
                    RuntimeError("Bundled agent missing: pr-reviewer"),
                    RuntimeError("The review did not examine this pull request (no access)"),
                    O.Cancelled("stopped"), TypeError("branch not found"),
                    RuntimeError("something odd happened")):
            self.assertIsNone(notifier.request_problem(exc), str(exc))

    def test_what_the_chat_sees_has_no_secrets_or_home_folders(self):
        text = notifier.clean_problem(
            "fatal: https://bob:s3cret@git.example/r.git\ntoken=abc123 in /home/bob/work/r "
            "glpat-abcdefghijklmnop AKIAABCDEFGHIJKLMNOP " + "x " * 400)
        for secret in ("s3cret", "abc123", "/home/bob", "glpat-abc", "AKIAABCD"):
            self.assertNotIn(secret, text)
        self.assertLessEqual(len(text), notifier.PROBLEM_MAX)

    def capture(self):
        sent = []
        patch = mock.patch.object(notifier, "_send", lambda url, msg, emit, what, thread="":
                                  sent.append((url, msg, thread)) or True)
        patch.start()
        self.addCleanup(patch.stop)
        return sent

    def test_a_pull_request_whose_branch_is_gone_gets_a_not_reviewed_card(self):
        sent = self.capture()
        gone = RuntimeError("the branch no longer exists on CodeCommit (merged and deleted)")
        with mock.patch.object(O, "_run_pipeline", side_effect=gone):
            with self.assertRaises(RuntimeError):
                O.full_pipeline("/p", "acme-be", "214", webhook_url="https://chat/x",
                                emit=lambda *a, **k: None, reviewer="Sam",
                                job_id="0123456789", chat_thread="spaces/S/threads/T")
        ((url, msg, thread),) = sent
        self.assertEqual((url, thread), ("https://chat/x", "spaces/S/threads/T"))
        card = json.dumps(msg)
        for needle in ("PR #214", "acme-be", "A branch was not found", "Sam",
                       "0123456789", "Nothing was reviewed"):
            self.assertIn(needle, card)

    def test_prisms_own_failure_a_dry_run_and_a_stop_post_nothing(self):
        sent = self.capture()
        for exc, kw in ((RuntimeError("Review run failed (exit 2)."), {}),
                        (RuntimeError("Branch 'x' was not found"), {"dry_run": True})):
            with mock.patch.object(O, "_run_pipeline", side_effect=exc):
                with self.assertRaises(RuntimeError):
                    O.full_pipeline("/p", "r", "1", webhook_url="https://chat/x",
                                    emit=lambda *a, **k: None, **kw)
        control = J.RunControl()
        control.cancel()
        with mock.patch.object(O, "_run_pipeline",
                               side_effect=RuntimeError("Branch 'x' was not found")):
            with self.assertRaises(RuntimeError):
                O.full_pipeline("/p", "r", "1", webhook_url="https://chat/x",
                                emit=lambda *a, **k: None, control=control)
        self.assertEqual(sent, [])

    def test_a_document_review_that_cannot_start_tells_the_document_chat(self):
        sent = self.capture()
        target = DR.DocTarget(role="BE", repo_name="acme-be", local_repo="/r",
                              branch="feature/login", files=("docs/a.md",))
        boom = RuntimeError("Pre-flight check failed - nothing was reviewed.\n  - Backend: "
                            "Branch 'feature/login' was not found in acme-be")
        with mock.patch.object(DR, "_run_docs", side_effect=boom):
            with self.assertRaises(RuntimeError):
                DR._pipeline("/p", (target,), webhook_url="https://chat/docs",
                             emit=lambda *a, **k: None, job_id="abcdef0123",
                             chat_thread="spaces/S/threads/D")
        ((url, msg, thread),) = sent
        self.assertEqual((url, thread), ("https://chat/docs", "spaces/S/threads/D"))
        card = json.dumps(msg)
        for needle in ("Document review", "Backend feature/login", "A branch was not found",
                       "abcdef0123"):
            self.assertIn(needle, card)



# ---- two jobs can always be working ---------------------------------------------------------
class TwoWorking(unittest.TestCase):
    def test_a_job_waiting_for_a_person_does_not_hold_a_slot(self):
        m = J.JobManager(queue.Queue())
        m._launch = lambda job: setattr(job, "status", J.RUNNING)
        a, b, c = (m.create(J.JobSpec(project_dir="/p", repo_name="r", pr_id=str(n)))
                   for n in (1, 2, 3))
        m.pump()
        self.assertEqual([j.status for j in (a, b, c)], [J.RUNNING, J.RUNNING, J.QUEUED])
        a.status = J.NEEDS_INPUT          # e.g. a merge into main waits for approval
        m.pump()
        self.assertEqual(c.status, J.RUNNING, "two jobs are working again")
        self.assertEqual(m.running_count, 2)
        b.status = J.STOPPING             # still winding down: still holds its slot
        d = m.create(J.JobSpec(project_dir="/p", repo_name="r", pr_id="4"))
        m.pump()
        self.assertEqual(d.status, J.QUEUED)


if __name__ == "__main__":
    unittest.main(verbosity=2)
