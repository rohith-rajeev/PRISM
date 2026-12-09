"""Multi-agent contracts, conflict handling, and the safety gates.

The design rests on one claim: an agent can *decide*, but only PRISM can act,
and PRISM's gates are code that no prompt can reach. The SafetyGates tests are
the ones that prove it - they feed a "go" verdict from the reviewer into
situations where merging is forbidden and assert nothing merges. Merge
mechanics themselves (mergeability, the final pre-merge re-check) are no
longer agent decisions at all - they're direct, deterministic checks in
`orchestrator.py` - so these tests exercise those checks directly rather than
an agent's "no-go".
"""
import importlib
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
# The review memory goes to a temp directory; keep these tests out of the real one.
if "PRISM_HISTORY_DIR" not in os.environ:
    os.environ["PRISM_HISTORY_DIR"] = tempfile.mkdtemp(prefix="prism-test-history-")
    __import__("atexit").register(__import__("shutil").rmtree,
                                  os.environ["PRISM_HISTORY_DIR"], True)
import orchestrator as o  # noqa: E402

REPORT = ("## PR #7\n**Verdict:** OK Approve\n"
          "**Impact score:** 2/10 - isolated\n"
          "**Scale:** normal - one isolated file\n"
          "**Standards:** ASVS: met · Top 10: met · AWS: n/a - no infrastructure · SSDF: met\n"
          "- **[Low] style - `x.py:1`** nit\n")


def block(decision, **kw):
    lines = "\n".join(f"{k}: {v}" for k, v in (("decision", decision), *kw.items()))
    return f"Some prose from the agent.\n\n```prism\n{lines}\n```\n"


class DecisionContract(unittest.TestCase):
    def test_parses_keys(self):
        d = o.parse_decision(block("sync-then-merge", reason="behind", behind="3"))
        self.assertEqual(d["decision"], "sync-then-merge")
        self.assertEqual(d["behind"], "3")

    def test_missing_block_returns_empty_not_a_guess(self):
        self.assertEqual(o.parse_decision("I think you should merge it."), {})

    def test_last_block_wins(self):
        """An agent file shows an example block; only the real answer counts."""
        text = block("manual", reason="example") + block("merge", reason="real")
        self.assertEqual(o.parse_decision(text)["decision"], "merge")

    def test_survives_ansi_and_junk_lines(self):
        d = o.parse_decision("\x1b[32m" + block("go", reason="fine") + "\x1b[0m")
        self.assertEqual(d["decision"], "go")


class AgentBundle(unittest.TestCase):
    def test_every_agent_declares_mode_and_denies_writes(self):
        for path in sorted((ROOT / "agents").glob("*.md")):
            if path.name.startswith("_"):
                continue
            head = path.read_text(encoding="utf-8").split("---")[1]
            with self.subTest(agent=path.stem):
                self.assertIn("mode:", head)
                self.assertIn("edit: deny", head, "agents must never edit files")
                self.assertIn("task: deny", head, "agents must not spawn subagents")

    def test_no_agent_may_merge_or_push(self):
        """The permission layer backs up PRISM's gates."""
        for path in sorted((ROOT / "agents").glob("*.md")):
            if path.name.startswith("_"):
                continue
            head = path.read_text(encoding="utf-8").split("---")[1]
            if "bash: deny" in head:
                continue          # no shell at all
            with self.subTest(agent=path.stem):
                for forbidden in ('"git push*": deny', '"aws codecommit merge*": deny'):
                    self.assertIn(forbidden, head)

    def test_installs_every_agent(self):
        with tempfile.TemporaryDirectory() as d:
            names = o.ensure_bundled_agents(d, emit=lambda *a, **k: None)
            installed = {p.stem for p in Path(d, ".opencode", "agents").glob("*.md")}
            self.assertIn("pr-reviewer", installed)
            self.assertIn("conflict-analyst", installed)
            self.assertIn("doc-reviewer", installed)
            self.assertNotIn("_shared-contract", installed,
                             "reference docs must not install as agents")
            self.assertEqual(set(names), installed)


class Conflicts(unittest.TestCase):
    SAMPLE = ("head\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> origin/main\n"
              "mid\n<<<<<<< HEAD\nours2\n=======\ntheirs2\n>>>>>>> origin/main\ntail\n")

    def test_splits_into_hunks(self):
        segs = o.parse_conflicts(self.SAMPLE)
        hunks = [s for s in segs if isinstance(s, tuple)]
        self.assertEqual(len(hunks), 2)
        self.assertEqual(hunks[0], ("ours\n", "theirs\n"))

    def test_applies_each_choice_verbatim(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "x.py")
            o._write_worktree(f, self.SAMPLE)
            o.apply_conflict_choices(d, {"x.py#0": o.KEEP_CURRENT,
                                         "x.py#1": o.TAKE_INCOMING})
            self.assertEqual(o._read_worktree(f), "head\nours\nmid\ntheirs2\ntail\n")

    def test_refuses_to_guess_a_missing_choice(self):
        with tempfile.TemporaryDirectory() as d:
            o._write_worktree(Path(d, "x.py"), self.SAMPLE)
            with self.assertRaises(RuntimeError):
                o.apply_conflict_choices(d, {"x.py#0": o.KEEP_CURRENT})

    def test_abort_makes_no_choices(self):
        asked = []
        conflict = o.SyncConflict(
            [{"file": "x.py", "binary": False, "hunks": [("a\n", "b\n")]}],
            "main", "feat")
        def ask(q, choices=None):
            asked.append(q)
            return o.ABORT
        o.run_agent = lambda *a, **k: ("", {})
        self.assertIsNone(o.resolve_conflicts_with_user(
            conflict, "/tmp", ask, emit=lambda *a, **k: None))
        self.assertEqual(len(asked), 1)

    def test_binary_conflicts_are_refused_not_guessed(self):
        conflict = o.SyncConflict(
            [{"file": "logo.png", "binary": True, "hunks": []}], "main", "feat")
        self.assertIsNone(o.resolve_conflicts_with_user(
            conflict, "/tmp", lambda *a, **k: o.KEEP_CURRENT,
            emit=lambda *a, **k: None))


def PROCEED(question, choices=None):
    return "proceed"


class SafetyGates(unittest.TestCase):
    """A reviewer 'go' verdict must never be sufficient on its own - PRISM's
    own deterministic checks (status, verdict, fast-forward, PR-unchanged)
    are what actually gate the merge."""

    def setUp(self):
        importlib.reload(o)
        # These monkeypatches must not survive this test: reload() only
        # resets *before* each SafetyGates test runs, so without this any
        # later test file in the same `unittest discover` process would
        # inherit whichever lambda the last SafetyGates test here installed.
        self.addCleanup(importlib.reload, o)
        self.merged = []
        # A directory that exists on every platform: the pipeline checks the
        # clone path before anything else, and Windows has no /tmp.
        self._tmp = tempfile.TemporaryDirectory()
        self.clone = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        # Isolate the local review-provenance store (_run_pipeline calls the
        # real _record_reviewed_commit) from ~/.prism/reviewed_commits.json.
        o._REVIEWED_STORE_PATH = Path(self._tmp.name) / "reviewed_commits.json"
        o.ensure_bundled_agents = lambda *a, **k: ["pr-reviewer"]
        o.resolve_repo = lambda r, p, l: (r, self.clone)
        o.run_opencode_review = lambda *a, **k: (REPORT, "ses_x")
        o.run_agent = lambda *a, **k: ("", {"decision": "go", "reason": "looks fine"})
        o.check_ff_mergeable = lambda *a, **k: (True, "ok")
        o.try_fast_forward_merge = lambda *a, **k: self.merged.append(1) or {}
        o.update_description_direct = lambda *a, **k: ""

    def _run(self, report=REPORT, status="OPEN", get_pr=None, **kw):
        o.run_opencode_review = lambda *a, **k: (report, "ses_x")
        o.get_pr = get_pr or (lambda *a, **k: {
            "status": status, "repositoryName": "repo",
            "destinationReference": "develop", "sourceReference": "feat",
            "description": ""})
        return o.full_pipeline(self.clone, "repo", "7", local_repo=self.clone,
                               emit=lambda *a, **k: None, **kw)

    def test_go_does_not_merge_a_request_changes_verdict(self):
        res = self._run(report="**Verdict:** NO Request changes\n")
        self.assertEqual(self.merged, [], "agent 'go' merged a rejected PR")
        self.assertEqual(res["stopped"], "verdict-blocks-merge")

    def test_go_does_not_merge_a_closed_pr(self):
        res = self._run(status="CLOSED")
        self.assertEqual(self.merged, [], "agent 'go' merged a closed PR")
        self.assertTrue(res["stopped"].startswith("status-"))

    def test_go_does_not_merge_in_dry_run(self):
        res = self._run(dry_run=True)
        self.assertEqual(self.merged, [], "agent 'go' merged during a dry run")
        self.assertEqual(res["stopped"], "dry-run")

    def test_go_does_not_merge_when_auto_merge_is_off(self):
        res = self._run(do_merge=False)
        self.assertEqual(self.merged, [])
        self.assertEqual(res["stopped"], "merge-disabled")

    def test_final_check_holds_when_the_source_moved_since_review(self):
        """The final pre-merge check is PRISM's own re-fetch, not an agent's
        opinion - this proves it still catches a PR whose source branch
        moved between the review and the merge landing."""
        calls = {"n": 0}
        def get_pr(*a, **k):
            calls["n"] += 1
            # Call 1 is the early PR-metadata lookup, call 2 the merge-time
            # snapshot; only the later pre-merge re-fetch sees the move.
            commit = "aaa111" if calls["n"] <= 2 else "bbb222"
            return {"status": "OPEN", "repositoryName": "repo",
                    "destinationReference": "develop", "sourceReference": "feat",
                    "description": "", "sourceCommit": commit}
        res = self._run(get_pr=get_pr)
        self.assertEqual(self.merged, [])
        self.assertEqual(res["stopped"], "pr-changed-since-review")

    def test_clean_fast_forward_still_merges(self):
        res = self._run()
        self.assertEqual(len(self.merged), 1)
        self.assertTrue(res["merged"])

    def test_skipping_review_still_merges_a_clean_fast_forward(self):
        """The whole point of do_review=False: sync-and-merge with no
        reviewer call, treated as an approval rather than a missing verdict."""
        res = self._run(do_review=False, ask=PROCEED)
        self.assertEqual(len(self.merged), 1)
        self.assertTrue(res["merged"])
        self.assertEqual(res["review"].verdict_key, "skipped")

    def test_unreviewed_merge_asks_first_and_stops_unless_confirmed(self):
        asked = []
        def ask(q, choices=None):
            asked.append((q, choices))
            return "abort"
        res = self._run(do_review=False, ask=ask)
        self.assertEqual(len(asked), 1)
        self.assertIn("NOT been reviewed", asked[0][0])
        self.assertEqual(self.merged, [])
        self.assertFalse(res["merged"])
        self.assertEqual(res["stopped"], "unreviewed-not-confirmed")

    def test_unreviewed_merge_with_nobody_to_ask_does_not_merge(self):
        res = self._run(do_review=False)
        self.assertEqual(self.merged, [])
        self.assertEqual(res["stopped"], "unreviewed-not-confirmed")

    def test_unreviewed_gate_is_not_raised_when_nothing_would_merge(self):
        def ask(*a, **k):
            raise AssertionError("no merge is planned, so nothing to confirm")
        for kw in ({"do_merge": False}, {"dry_run": True}):
            res = self._run(do_review=False, ask=ask, **kw)
            self.assertFalse(res["merged"])

    def test_reviewed_merge_never_raises_the_unreviewed_gate(self):
        def ask(*a, **k):
            raise AssertionError("a reviewed PR must not be asked about review")
        self.assertTrue(self._run(ask=ask)["merged"])

    def test_skipping_review_forces_the_description_update_off_too(self):
        """There is nothing to describe without a review having run."""
        calls = []
        o.update_description_direct = lambda *a, **k: calls.append(1) or ""
        self._run(do_review=False, do_update_desc=True)
        self.assertEqual(calls, [], "description update ran with no review to draw from")

    def test_source_moved_check_is_skipped_with_no_review_to_compare_against(self):
        """do_review=False means there was never a reviewed commit to compare
        against, so the final check has nothing to hold against - the PR
        still merges rather than blocking on a comparison that can't be made."""
        calls = {"n": 0}
        def get_pr(*a, **k):
            calls["n"] += 1
            commit = "aaa111" if calls["n"] == 1 else "bbb222"
            return {"status": "OPEN", "repositoryName": "repo",
                    "destinationReference": "develop", "sourceReference": "feat",
                    "description": "", "sourceCommit": commit}
        res = self._run(get_pr=get_pr, do_review=False, ask=PROCEED)
        self.assertEqual(len(self.merged), 1)
        self.assertTrue(res["merged"])


HIGH_IMPACT_REPORT = ("## PR #7\n**Verdict:** OK Approve\n"
                      "**Impact score:** 8/10 - touches shared auth\n"
                      # Normal scale: a high score alone is the confirmation gate, not a hold.
                      "**Scale:** normal - one line in the auth module\n"
                      "- **[High] risk - `auth.py:1`** big change\n")


class HighImpactConfirmation(unittest.TestCase):
    """Impact score >= HIGH_IMPACT_THRESHOLD must pause for an explicit
    human 'proceed' before merging, even on an Approve verdict - a
    reviewer being right about the code isn't the same as it being safe to
    merge unattended. Low/medium impact must be completely unaffected."""

    def setUp(self):
        importlib.reload(o)
        self.addCleanup(importlib.reload, o)
        self.merged = []
        self._tmp = tempfile.TemporaryDirectory()
        self.clone = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        o._REVIEWED_STORE_PATH = Path(self._tmp.name) / "reviewed_commits.json"
        o.ensure_bundled_agents = lambda *a, **k: ["pr-reviewer"]
        o.resolve_repo = lambda r, p, l: (r, self.clone)
        o.run_agent = lambda *a, **k: ("", {"decision": "go", "reason": "looks fine"})
        o.check_ff_mergeable = lambda *a, **k: (True, "ok")
        o.try_fast_forward_merge = lambda *a, **k: self.merged.append(1) or {}
        o.update_description_direct = lambda *a, **k: ""
        o.get_pr = lambda *a, **k: {"status": "OPEN", "repositoryName": "repo",
                                    "destinationReference": "develop",
                                    "sourceReference": "feat", "description": ""}

    def _run(self, report=HIGH_IMPACT_REPORT, ask=None, **kw):
        o.run_opencode_review = lambda *a, **k: (report, "ses_x")
        return o.full_pipeline(self.clone, "repo", "7", local_repo=self.clone,
                               emit=lambda *a, **k: None, ask=ask, **kw)

    def test_no_ask_available_refuses_to_merge(self):
        """Never silently proceed past a gate meant to require a human."""
        res = self._run(ask=None)
        self.assertEqual(self.merged, [])
        self.assertEqual(res["stopped"], "high-impact-not-confirmed")

    def test_declining_does_not_merge(self):
        res = self._run(ask=lambda q, choices=None: "abort")
        self.assertEqual(self.merged, [])
        self.assertEqual(res["stopped"], "high-impact-not-confirmed")

    def test_confirming_proceeds_to_merge(self):
        res = self._run(ask=lambda q, choices=None: "proceed")
        self.assertEqual(len(self.merged), 1)
        self.assertTrue(res["merged"])

    def test_the_question_carries_score_verdict_and_findings(self):
        captured = {}
        def ask(question, choices=None):
            captured["question"] = question
            captured["choices"] = choices
            return "proceed"
        self._run(ask=ask)
        self.assertIn("8/10", captured["question"])
        self.assertIn("auth.py", captured["question"])
        self.assertEqual({c[0] for c in captured["choices"]}, {"proceed", "abort"})

    def test_below_threshold_never_asks(self):
        def ask(*a, **k):
            raise AssertionError("must not ask below the high-impact threshold")
        res = self._run(report=REPORT, ask=ask)  # REPORT's impact is 2/10
        self.assertEqual(len(self.merged), 1)
        self.assertTrue(res["merged"])

    def test_skipped_review_asks_only_the_unreviewed_question(self):
        """No review means no impact score to gate on; the only question is
        whether to merge without a review."""
        asked = []
        def ask(q, choices=None):
            asked.append(q)
            return "proceed"
        res = self._run(ask=ask, do_review=False)
        self.assertEqual(len(asked), 1)
        self.assertNotIn("impact", asked[0])
        self.assertTrue(res["merged"])


class ChatNotification(unittest.TestCase):
    """The webhook post is a courtesy layered on top of the pipeline in
    full_pipeline() itself - these prove it never changes what the pipeline
    does, only reports on completed outcomes (never execution errors), and
    stays silent with nothing configured."""

    def setUp(self):
        importlib.reload(o)
        self.addCleanup(importlib.reload, o)
        self.merged = []
        self._tmp = tempfile.TemporaryDirectory()
        self.clone = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        o._REVIEWED_STORE_PATH = Path(self._tmp.name) / "reviewed_commits.json"
        o.ensure_bundled_agents = lambda *a, **k: ["pr-reviewer"]
        o.resolve_repo = lambda r, p, l: (r, self.clone)
        o.run_opencode_review = lambda *a, **k: (REPORT, "ses_x")
        o.run_agent = lambda *a, **k: ("", {"decision": "go", "reason": "looks fine"})
        o.check_ff_mergeable = lambda *a, **k: (True, "ok")
        o.try_fast_forward_merge = lambda *a, **k: self.merged.append(1) or {}
        o.update_description_direct = lambda *a, **k: ""
        o.get_pr = lambda *a, **k: {"status": "OPEN", "repositoryName": "repo",
                                    "destinationReference": "develop",
                                    "sourceReference": "feat", "description": ""}
        # notifier is a *different* module: reloading `o` re-imports it (a
        # no-op against an already-loaded module) but never re-executes it,
        # so this monkeypatch would otherwise leak into every test file that
        # runs after this one in the same `unittest discover` process.
        self._orig_post_summary = o.notifier.post_summary
        self.addCleanup(setattr, o.notifier, "post_summary", self._orig_post_summary)
        self.posted = []
        o.notifier.post_summary = lambda url, **kw: self.posted.append((url, kw)) or True

    def _run(self, **kw):
        return o.full_pipeline(self.clone, "repo", "7", local_repo=self.clone,
                               emit=lambda *a, **k: None, **kw)

    def test_no_webhook_configured_posts_nothing(self):
        self._run()
        self.assertEqual(self.posted, [])

    def test_a_merge_posts_the_verdict_and_merged_true(self):
        self._run(webhook_url="https://example.invalid/hook")
        self.assertEqual(len(self.posted), 1)
        url, kw = self.posted[0]
        self.assertEqual(url, "https://example.invalid/hook")
        self.assertTrue(kw["merged"])
        self.assertIn("Approve", kw["verdict_raw"])

    def test_a_blocked_merge_posts_merged_false_with_a_reason(self):
        o.run_opencode_review = lambda *a, **k: ("**Verdict:** NO Request changes\n", "ses_x")
        self._run(webhook_url="https://example.invalid/hook")
        self.assertEqual(len(self.posted), 1)
        _url, kw = self.posted[0]
        self.assertFalse(kw["merged"])
        self.assertEqual(kw["reason"], "verdict blocks merge")

    def test_skipped_review_still_posts_the_merge(self):
        """Sync + merge only (review skipped) is a real merge the group chat
        should hear about; the card says the review was skipped."""
        self._run(webhook_url="https://example.invalid/hook", do_review=False,
                  ask=PROCEED)
        self.assertEqual(len(self.posted), 1)
        _url, kw = self.posted[0]
        self.assertTrue(kw["merged"])
        self.assertFalse(kw["do_review"])

    def test_unparsed_verdict_posts_nothing(self):
        o.run_opencode_review = lambda *a, **k: ("no verdict line here", "ses_x")
        o._continue_turn = lambda *a, **k: (0, "still nothing", "ses_x")
        self._run(webhook_url="https://example.invalid/hook")
        self.assertEqual(self.posted, [])

    def test_a_block_verdict_still_posts(self):
        o.run_opencode_review = lambda *a, **k: ("**Verdict:** NO Block\n", "ses_x")
        self._run(webhook_url="https://example.invalid/hook")
        self.assertEqual(len(self.posted), 1)
        _url, kw = self.posted[0]
        self.assertFalse(kw["merged"])
        self.assertEqual(kw["verdict_key"], "block")

    def test_a_hard_failure_reraises_and_posts_nothing(self):
        """An execution error (engine crash, AWS API error, ...) is not a
        review outcome - it must not be reported to the group chat next to
        real verdicts. It's still surfaced to the person running PRISM
        through the job's own log/status (jobs.py JobManager._work)."""
        def boom(*a, **k):
            raise RuntimeError("kaboom")
        o.ensure_bundled_agents = boom
        with self.assertRaises(RuntimeError):
            self._run(webhook_url="https://example.invalid/hook")
        self.assertEqual(self.posted, [])

    def test_a_user_initiated_cancel_posts_nothing(self):
        def cancelled(*a, **k):
            raise o.Cancelled("stopped")
        o.ensure_bundled_agents = cancelled
        with self.assertRaises(o.Cancelled):
            self._run(webhook_url="https://example.invalid/hook")
        self.assertEqual(self.posted, [], "the user's own action is not a notable outcome")


class SteeringNotes(unittest.TestCase):
    """A note left by the user after a job started (Job.queue_note in
    jobs.py) is handed to the reviewer at the next turn boundary - the same
    clarify-round loop in _run_pipeline that already handles the agent's own
    questions, extended to also poll get_note()."""

    def setUp(self):
        importlib.reload(o)
        self.addCleanup(importlib.reload, o)
        self._tmp = tempfile.TemporaryDirectory()
        self.clone = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        o._REVIEWED_STORE_PATH = Path(self._tmp.name) / "reviewed_commits.json"
        o.ensure_bundled_agents = lambda *a, **k: ["pr-reviewer"]
        o.resolve_repo = lambda r, p, l: (r, self.clone)
        o.run_opencode_review = lambda *a, **k: (REPORT, "ses_x")
        o.check_ff_mergeable = lambda *a, **k: (True, "ok")
        o.try_fast_forward_merge = lambda *a, **k: {}
        o.update_description_direct = lambda *a, **k: ""
        o.get_pr = lambda *a, **k: {"status": "OPEN", "repositoryName": "repo",
                                    "destinationReference": "develop",
                                    "sourceReference": "feat", "description": ""}

    def _run(self, **kw):
        return o._run_pipeline(self.clone, "repo", "7", local_repo=self.clone,
                               emit=lambda *a, **k: None, **kw)

    def test_a_pending_note_is_handed_to_the_reviewer_before_moving_on(self):
        notes = ["please double-check the migration"]
        def get_note():
            return notes.pop(0) if notes else None
        captured = []
        def continue_turn(prompt, *a, **k):
            captured.append(prompt)
            return 0, REPORT, "ses_x"
        o._continue_turn = continue_turn
        res = self._run(ask=lambda *a, **k: None, get_note=get_note)
        self.assertEqual(captured, ["please double-check the migration"])
        self.assertTrue(res["merged"])

    def test_no_note_leaves_the_normal_path_untouched(self):
        def must_not_continue(*a, **k):
            raise AssertionError("must not continue the turn with nothing to say")
        o._continue_turn = must_not_continue
        res = self._run(ask=lambda *a, **k: None, get_note=lambda: None)
        self.assertTrue(res["merged"])

    def test_works_with_no_get_note_supplied_at_all(self):
        """Existing callers (tests, or a future runner) that don't pass
        get_note must behave exactly as before - this is purely additive."""
        res = self._run(ask=lambda *a, **k: None)
        self.assertTrue(res["merged"])


class VerdictRecovery(unittest.TestCase):
    """A verdict the reviewer delivered must never be lost to parsing."""

    def setUp(self):
        importlib.reload(o)
        self.addCleanup(importlib.reload, o)
        self._tmp = tempfile.TemporaryDirectory()
        self.clone = self._tmp.name
        self.addCleanup(self._tmp.cleanup)
        o._REVIEWED_STORE_PATH = Path(self._tmp.name) / "reviewed_commits.json"
        o.ensure_bundled_agents = lambda *a, **k: ["pr-reviewer"]
        o.resolve_repo = lambda r, p, l: (r, self.clone)
        o.check_ff_mergeable = lambda *a, **k: (True, "ok")
        o.try_fast_forward_merge = lambda *a, **k: {}
        o.update_description_direct = lambda *a, **k: ""
        o.get_pr = lambda *a, **k: {"status": "OPEN", "repositoryName": "repo",
                                    "destinationReference": "develop",
                                    "sourceReference": "feat", "description": ""}

    def _run(self, **kw):
        return o._run_pipeline(self.clone, "repo", "7", local_repo=self.clone,
                               emit=lambda *a, **k: None, **kw)

    def test_reply_without_a_verdict_keeps_the_earlier_one(self):
        o.run_opencode_review = lambda *a, **k: (REPORT, "ses_x")
        o._continue_turn = lambda *a, **k: (0, "Noted, that migration is fine.", "ses_x")
        res = self._run(ask=lambda *a, **k: None, get_note=iter(["check it", None]).__next__)
        self.assertTrue(res["merged"])
        self.assertNotEqual(res.get("stopped"), "unparsed-verdict")

    def test_unreadable_verdict_is_restated_once_then_used(self):
        o.run_opencode_review = lambda *a, **k: ("Looks good to me, ship it.", "ses_x")
        prompts = []
        def continue_turn(prompt, *a, **k):
            prompts.append(prompt)
            return 0, ("**Verdict:** ✅ Approve\n**Impact score:** 2/10 - tiny\n"
                       "**Scale:** normal - tiny\n**Standards:** ASVS: met · Top 10: met · AWS: n/a - no infrastructure · SSDF: met\n"), "ses_x"
        o._continue_turn = continue_turn
        res = self._run(ask=lambda *a, **k: None)
        self.assertEqual(len(prompts), 1)
        self.assertIn("Restate your final verdict", prompts[0])
        self.assertTrue(res["merged"])

    def test_still_unreadable_after_the_restatement_stops_safely(self):
        o.run_opencode_review = lambda *a, **k: ("no verdict here", "ses_x")
        calls = []
        o._continue_turn = lambda *a, **k: calls.append(1) or (0, "still none", "ses_x")
        res = self._run(ask=lambda *a, **k: None)
        self.assertEqual(len(calls), 1, "asked once, not in a loop")
        self.assertEqual(res["stopped"], "unparsed-verdict")
        self.assertFalse(res["merged"])

    def test_no_session_means_no_restatement_attempt(self):
        o.run_opencode_review = lambda *a, **k: ("no verdict here", None)
        def must_not(*a, **k):
            raise AssertionError("no session to continue")
        o._continue_turn = must_not
        res = self._run(ask=None)
        self.assertEqual(res["stopped"], "unparsed-verdict")


class LocaleIndependence(unittest.TestCase):
    """Windows decodes with cp1252 unless told otherwise.

    Every agent prompt carries the verdict emoji, the engine streams them back,
    and aws returns PR titles in any language - all of which raise
    UnicodeDecodeError under a locale codec. Rewriting a conflicted file would
    be worse than a crash: it would re-encode the user's own source and flip
    its line endings. PYTHONWARNDEFAULTENCODING flags every text I/O that
    forgot to say `encoding=`, so this fails on Linux for a bug only Windows
    hits.
    """

    SCRIPT = r"""
import tempfile, pathlib, sys
sys.path.insert(0, %r)
import orchestrator as o
with tempfile.TemporaryDirectory() as d:
    o.ensure_bundled_agents(d, emit=lambda *a, **k: None)
    o.ensure_bundled_agents(d, emit=lambda *a, **k: None)   # second pass compares
    f = pathlib.Path(d, "x.py")
    o._write_worktree(f, "a\n<<<<<<< HEAD\nours\n=======\ntheirs\n>>>>>>> b\nz\n")
    o.apply_conflict_choices(d, {"x.py#0": o.KEEP_CURRENT})
"""

    @unittest.skipIf(sys.version_info < (3, 10),
                     "EncodingWarning needs 3.10+; CI runs 3.12 everywhere")
    def test_no_text_io_relies_on_the_locale_encoding(self):
        env = dict(os.environ, PYTHONWARNDEFAULTENCODING="1")
        proc = subprocess.run(
            [sys.executable, "-W", "error::EncodingWarning", "-c",
             self.SCRIPT % str(ROOT)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=60, env=env)
        self.assertEqual(proc.returncode, 0,
                         "text I/O without an explicit encoding:\n" + proc.stderr)

    def test_the_agents_really_do_carry_non_ascii(self):
        """Guards the premise: if this ever fails, the test above proves less."""
        blobs = [p.read_bytes() for p in (ROOT / "agents").glob("*.md")]
        self.assertTrue(any(b.decode("utf-8") != b.decode("ascii", "replace")
                            for b in blobs))


if __name__ == "__main__":
    unittest.main(verbosity=2)
