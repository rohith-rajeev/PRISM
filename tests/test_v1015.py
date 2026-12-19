"""v10.1.5: a cut-short review asks a person; the working folder is remembered; the chat
card summarises the findings and @mentions the requester; chat notes steer the review; the
job page lists its facts with icons."""
import json
import queue
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import config as C  # noqa: E402
import jobs as J  # noqa: E402
import materialicons as MI  # noqa: E402
import notifier as N  # noqa: E402
import requestparse as RP  # noqa: E402
import reviewqueue as RQ  # noqa: E402
import docreview as DR  # noqa: E402

# Taken at import: other test files replace these on the module and may not restore them.
REAL = {n: getattr(N, n) for n in ("post_summary", "post_doc_summary", "post_failure")}
USER = "users/123456789"
THREAD = "spaces/S/threads/T"


def finding(cat, kind, path="src/a.py", text="Something is wrong here."):
    return {"category": cat, "type": kind, "description": text,
            "traceability": {"path": path}}


FINDINGS = [finding("critical", "Security", "src/auth.py", "Token is never checked."),
            finding("high", "Security"), finding("medium", "Performance"),
            finding("medium", "Performance"), finding("low", ""), finding("nit", "Style")]


class FindingsInTheChat(unittest.TestCase):
    def test_counts_are_by_severity_most_severe_first(self):
        self.assertEqual(N.counts_line(N.findings_counts(FINDINGS)),
                         "1 critical, 1 high, 2 medium, 1 low, 1 nit")
        self.assertEqual(N.counts_line({}), "No findings")

    def test_types_are_the_reviewers_own_labels_by_how_often(self):
        self.assertEqual(N.types_line(FINDINGS), "Performance 2, Security 2, Style 1")
        self.assertEqual(N.types_line([finding("low", "")]), "")

    def test_only_the_serious_findings_are_listed_and_briefly(self):
        top = N.top_issues(FINDINGS)
        self.assertEqual([t[0] for t in top], ["Critical", "High"])
        self.assertEqual(top[0][1], "Security · auth.py")
        long = N.top_issues([finding("high", "Gap", text="word " * 80)])
        self.assertLessEqual(len(long[0][2]), N.ISSUE_MAX + 2)

    def test_the_pull_request_card_carries_the_summary(self):
        card = N.build_card("repo", "7", True, verdict_raw="Request changes",
                            verdict_key="request-changes", impact_score="6", merged=False,
                            findings=FINDINGS)
        text = json.dumps(card)
        self.assertIn("What the review found", text)
        self.assertIn("1 critical, 1 high, 2 medium", text)
        self.assertIn("Performance 2", text)
        self.assertIn("Token is never checked.", text)

    def test_a_card_with_no_findings_is_as_before(self):
        card = N.build_card("repo", "7", True, verdict_raw="Approve", verdict_key="approve",
                            merged=True)
        self.assertNotIn("What the review found", json.dumps(card))

    def test_the_document_card_carries_types_and_the_worst_comments(self):
        docs = [finding("blocker", "Gap", "docs/a.md", "No error case."),
                finding("minor", "Ambiguity", "docs/a.md")]
        card = N.build_doc_card("BA", owner="Jane", decision="request-changes",
                                counts={"Blocker": 1, "Minor": 1}, findings=docs)
        text = json.dumps(card)
        self.assertIn("Types of issue", text)
        self.assertIn("Most serious comments", text)
        self.assertIn("No error case.", text)
        self.assertNotIn("Most serious comments",
                         json.dumps(N.build_doc_card("BA", findings=[docs[1]])))

    def test_a_cut_short_review_is_named_in_the_note(self):
        note = N.approval_note(approval="not-approved", partial=True)
        self.assertIn("cut short", note)
        self.assertIn("did not approve", note)


class MentionTheRequester(unittest.TestCase):
    def setUp(self):
        self.sent = []
        p = mock.patch.object(N, "_send", lambda url, msg, emit, what, thread="":
                              self.sent.append((msg, thread)) or True)
        p.start()
        self.addCleanup(p.stop)

    def test_mention_text_only_for_a_real_chat_user(self):
        self.assertEqual(N.mention_text(USER, "done."), f"<{USER}> done.")
        self.assertEqual(N.mention_text("", "done."), "")
        self.assertEqual(N.mention_text("users/<script>", "done."), "")

    def test_the_finished_pr_card_mentions_who_asked(self):
        REAL["post_summary"]("https://hook", repo_name="r", pr_id="7", do_review=True,
                       verdict_raw="Approve", verdict_key="approve", merged=True,
                       mention=USER, thread=THREAD)
        msg, thread = self.sent[0]
        self.assertTrue(msg["text"].startswith(f"<{USER}> "))
        self.assertIn("PR #7", msg["text"])
        self.assertEqual(thread, THREAD)

    def test_no_mention_means_no_text_for_a_job_started_in_prism(self):
        REAL["post_summary"]("https://hook", repo_name="r", pr_id="7", do_review=True,
                       verdict_raw="Approve", verdict_key="approve", merged=True)
        self.assertNotIn("text", self.sent[0][0])

    def test_the_document_card_and_the_failure_card_mention_too(self):
        REAL["post_doc_summary"]("https://hook", persona="BA", mention=USER)
        self.assertTrue(self.sent[-1][0]["text"].startswith(f"<{USER}>"))
        REAL["post_failure"]("https://hook", RuntimeError("PullRequestDoesNotExistException"),
                       mention=USER, title="PR #1", subtitle="r")
        self.assertTrue(self.sent[-1][0]["text"].startswith(f"<{USER}>"))


class NotesWithTheRequest(unittest.TestCase):
    def test_a_notes_line_is_cut_out_of_the_request(self):
        body, notes = RP.split_notes(
            "PR review:\nBE: 214\nNotes: focus on auth. We decided to keep the v1 API.\n"
            "second line\nFE: 88")
        self.assertEqual(notes, "focus on auth. We decided to keep the v1 API.\nsecond line")
        self.assertNotIn("focus", body)
        self.assertIn("FE: 88", body)

    def test_the_request_is_read_without_the_notes(self):
        r = RP.interpret("Doc review:\nBE:\nBranch: f/x\nDocs: docs/a.md\n"
                         "Notes and decisions: branch feature/other is out of scope\n")
        self.assertTrue(r.ok)
        self.assertEqual(r.documents[0]["branch"], "f/x")
        self.assertEqual(r.notes, "branch feature/other is out of scope")

    def test_a_sentence_with_a_note_in_it(self):
        r = RP.interpret("pls review PR 214 for backend. Note: skip the tests folder")
        self.assertEqual(r.pull_requests, [{"target": "BE", "pr_id": "214"}])
        self.assertEqual(r.notes, "skip the tests folder")

    def test_no_notes_is_no_notes(self):
        self.assertEqual(RP.split_notes("review PR 5 in BE"), ("review PR 5 in BE", ""))

    def test_the_bot_copy_is_the_same_file(self):
        copy = Path(__file__).resolve().parents[1] / "prism-gchat-integration" / "function" \
            / "requestparse.py"
        if copy.is_file():
            self.assertEqual(copy.read_text(encoding="utf-8"),
                             (Path(RP.__file__)).read_text(encoding="utf-8"))

    def payload(self, **extra):
        return dict({"request_id": "r1", "type": "pr-review", "issued_at": 1000,
                     "expires_at": 2000, "pull_requests": [{"target": "BE", "pr_id": "4"}],
                     "requested_by": "Jane", "requested_by_id": USER,
                     "chat_thread": THREAD}, **extra)

    def test_notes_travel_in_the_signed_payload(self):
        req = RQ.parse_payload(self.payload(notes="  Focus on the\r\nmigration.\x00 "), now=1500)
        self.assertEqual(req.notes, "Focus on the\nmigration.")

    def test_notes_are_capped_and_a_wrong_type_is_ignored(self):
        self.assertEqual(len(RQ.parse_payload(self.payload(notes="x" * 9000),
                                              now=1500).notes), RQ.MAX_NOTES)
        self.assertEqual(RQ.parse_payload(self.payload(notes=["a"]), now=1500).notes, "")

    def test_notes_become_the_jobs_custom_instructions(self):
        req = RQ.parse_payload(self.payload(notes="Ignore generated code."), now=1500)
        text = RQ.notes_instructions(req.notes)
        self.assertIn("Ignore generated code.", text)
        self.assertIn("requested this review", text)
        self.assertEqual(RQ.notes_instructions(""), "")

    def test_the_picked_up_notice_shows_the_notes(self):
        req = RQ.parse_payload(self.payload(notes="Ignore generated code."), now=1500)
        msg = RQ.picked_up_message(req, [("Backend #4", "0123456789")],
                                   ("Rohith", "", "box"))
        self.assertIn("Ignore generated code.", json.dumps(msg))


class RememberedFolder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        for target, value in (("CONFIG_DIR", self.dir), ("CONFIG_PATH", self.dir / "c.json")):
            if hasattr(C, target):
                p = mock.patch.object(C, target, value)
                p.start()
                self.addCleanup(p.stop)

    def test_the_last_chosen_folder_comes_back(self):
        work = self.dir / "work"
        work.mkdir()
        self.assertEqual(C.get_last_folder(), "")
        C.set_last_folder(str(work))
        self.assertEqual(C.get_last_folder(), str(work))
        self.assertEqual(C.get_gui()["model"], "")          # nothing else disturbed

    def test_a_folder_that_is_gone_or_never_was_is_not_remembered(self):
        work = self.dir / "work"
        work.mkdir()
        C.set_last_folder(str(work))
        work.rmdir()
        self.assertEqual(C.get_last_folder(), "")
        C.set_last_folder(str(self.dir / "nope"))
        C.set_last_folder("")
        self.assertEqual(C.get_last_folder(), "")

    def test_choosing_a_model_keeps_the_folder(self):
        work = self.dir / "work"
        work.mkdir()
        C.set_last_folder(str(work))
        C.set_gui(model="x/y")
        self.assertEqual(C.get_last_folder(), str(work))


class JobFacts(unittest.TestCase):
    def pr_job(self):
        job = J.Job(2, J.JobSpec(project_dir="/r", repo_name="r", pr_id="3", local_repo="/r",
                                 do_merge=False, dry_run=True), queue.Queue())
        job.source, job.dest, job.author = "feat", "main", "alice"
        return job

    def doc_job(self, **kw):
        t = DR.DocTarget(role="BE", repo_name="be", local_repo="/r/be", branch="feature/x",
                         files=("a.md", "b.md"))
        f = DR.DocTarget(role="FE", repo_name="fe", local_repo="/r/fe", branch="feature/y",
                         files=("c.md",))
        spec = DR.DocJobSpec(owner="Jane Doe", project_dir="/r", targets=(t, f),
                             persona="comprehensive", jira_ids=("JHSI-289",),
                             gdoc_ids=("a" * 30,), origin="queue",
                             custom_instructions="Mind the PI toggle.", **kw)
        return J.Job(1, spec, queue.Queue())

    def test_a_document_review_reads_as_a_list(self):
        facts = {label: (icon, value) for icon, label, value in self.doc_job().detail_facts()}
        self.assertEqual(facts["Backend branch"], ("call_split", "feature/x"))
        self.assertEqual(facts["Frontend branch"][1], "feature/y")
        self.assertEqual(facts["Owner"], ("person", "Jane Doe"))
        self.assertEqual(facts["Jira"], ("assignment", "JHSI-289"))
        self.assertEqual(facts["Google Docs"][1], "1 Google Doc")
        self.assertEqual(facts["Requested via"], ("inbox", "Review queue"))
        self.assertIn("Comprehensive review", facts["Review"][1])
        self.assertEqual(facts["Notes"][1], "Mind the PI toggle.")
        self.assertNotIn("Requirements", facts)             # some are attached

    def test_every_icon_used_is_drawn(self):
        job = self.doc_job()
        pr = self.pr_job()
        for j in (job, pr):
            for icon, _label, value in j.detail_facts():
                self.assertIn(icon, MI.names(), icon)
                self.assertTrue(value)

    def test_a_pull_request_lists_its_branches_author_and_options(self):
        pr = self.pr_job()
        facts = {label: value for _i, label, value in pr.detail_facts()}
        self.assertEqual(facts["Branches"], "feat → main")
        self.assertEqual(facts["Author"], "alice")
        self.assertEqual(facts["Options"], "Dry run · no auto-merge")
        self.assertEqual(facts["Job ID"], pr.job_id)

    def test_the_icons_are_valid_shapes(self):
        for name in MI.names():
            for kind, pts, _filled in MI.shapes(name):
                self.assertIn(kind, ("line", "poly", "oval", "arc"))
                for x, y in pts:
                    self.assertTrue(0 <= x <= MI.GRID and 0 <= y <= 30, (name, x, y))
        self.assertTrue(MI.shapes("no-such-icon"))


if __name__ == "__main__":
    unittest.main()
