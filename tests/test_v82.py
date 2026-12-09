"""v8.2: a person approves every merge into main, master or a protected branch, and the
queue can be switched off and on again without setting it up again.

No AWS, no model: the pipeline runs with CodeCommit stubbed out (test_v70.PrBase).
"""
import json
import queue
import sys
import unittest
from unittest import mock
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import config as C  # noqa: E402
import jobs as J  # noqa: E402
import notifier as N  # noqa: E402
import orchestrator as o  # noqa: E402
import reviewqueue as RQ  # noqa: E402
from test_review_queue import ARN, KEY, FakeSqs, Home  # noqa: E402
from test_v70 import PR_REPORT, PrBase  # noqa: E402

LOW = PR_REPORT.format(impact=2, why="typo", scale="**Scale:** normal - one line\n")
HIGH = PR_REPORT.format(impact=8, why="auth", scale="**Scale:** normal - one line\n")


class WhichBranches(Home):
    def test_main_and_master_are_always_protected(self):
        for ref in ("main", "master", "MAIN", "refs/heads/main", "origin/master"):
            self.assertEqual(o.protected_branch(ref),
                             f"{ref.split('/')[-1]} is a protected branch", ref)

    def test_nothing_else_is_until_the_team_adds_it(self):
        for ref in ("staging", "develop", "release/2.4", "main-v2", "feature/main", "", None):
            self.assertEqual(o.protected_branch(ref), "", ref)

    def test_added_branches_and_globs_are_protected_too(self):
        saved = C.set_protected_branches("staging, release/*  UAT,,")
        self.assertEqual(saved, ["staging", "release/*", "UAT"])
        for ref in ("staging", "STAGING", "release/2.4", "uat"):
            self.assertEqual(o.protected_branch(ref), f"{ref} is a protected branch", ref)
        self.assertEqual(o.protected_branch("develop"), "")

    def test_main_and_master_cannot_be_removed(self):
        self.assertEqual(C.set_protected_branches(["main", "Master", "staging"]), ["staging"])
        C.set_protected_branches("")
        self.assertEqual(C.get_protected_branches(), [])
        self.assertTrue(o.protected_branch("main"))
        self.assertTrue(o.protected_branch("master"))
        with mock.patch.object(C, "load", return_value={"protected_branches": 3}):
            self.assertEqual(C.get_protected_branches(), [])
            self.assertTrue(o.protected_branch("main"))


class MergeIntoProduction(PrBase):
    def target(self, dest):
        pr = o.get_pr()
        o.get_pr = lambda *a, **k: dict(pr, destinationReference=dest)

    def test_a_clean_low_impact_approval_into_main_still_waits_for_a_person(self):
        self.target("main")
        res = self.run_pr(LOW, ask=self.ask("abort"))
        self.assertEqual(len(self.asked), 1)
        self.assertIn("PROTECTED BRANCH: main is a protected branch", self.asked[0])
        self.assertIn("feat → main", self.asked[0])
        self.assertEqual(self.merged, [])
        self.assertEqual(res["stopped"], "protected-branch-not-confirmed")
        self.assertFalse(res["review"].person_approved)

    def test_it_merges_once_the_person_approves(self):
        self.target("staging")
        with mock.patch.object(C, "get_protected_branches", return_value=["staging"]):
            res = self.run_pr(LOW, ask=self.ask("proceed"))
        self.assertEqual(len(self.asked), 1)
        self.assertIn("staging is a protected branch", self.asked[0])
        self.assertTrue(res["merged"])
        self.assertTrue(res["review"].person_approved)

    def test_with_nobody_to_ask_it_is_never_merged(self):
        # A codegen request or a detached run: auto-merge on, nobody to approve.
        self.target("master")
        res = self.run_pr(LOW, ask=None, do_merge=True)
        self.assertEqual(self.merged, [])
        self.assertEqual(res["stopped"], "protected-branch-not-confirmed")
        self.assertTrue(res["review"].approval_unasked)
        self.assertEqual(o._approval_state(res["review"], res["stopped"]), "unasked")

    def test_one_question_covers_a_high_impact_change_into_production(self):
        self.target("main")
        res = self.run_pr(HIGH, ask=self.ask("abort"))
        self.assertEqual(len(self.asked), 1)
        self.assertIn("PROTECTED BRANCH", self.asked[0])
        self.assertIn("8/10", self.asked[0])
        self.assertEqual(res["stopped"], "high-impact-not-confirmed")

    def test_an_unreviewed_merge_into_production_says_so_in_its_question(self):
        self.target("main")
        res = self.run_pr(LOW, ask=self.ask("abort"), do_review=False)
        self.assertEqual(len(self.asked), 1)
        self.assertIn("PROTECTED BRANCH", self.asked[0])
        self.assertIn("NOT been reviewed", self.asked[0])
        self.assertEqual(self.merged, [])

    def test_a_destination_it_cannot_read_is_treated_as_protected(self):
        self.target("")
        res = self.run_pr(LOW, ask=self.ask("abort"))
        self.assertEqual(len(self.asked), 1)
        self.assertIn("could not be read", self.asked[0])
        self.assertEqual(self.merged, [])

    def test_a_working_branch_merges_as_before_without_a_question(self):
        self.target("develop")
        res = self.run_pr(LOW, ask=self.ask("abort"))
        self.assertEqual(self.asked, [])
        self.assertTrue(res["merged"])
        self.assertEqual(res["review"].protected_reason, "")

    def test_a_review_only_run_into_main_says_a_person_approves_the_merge(self):
        self.target("main")
        res = self.run_pr(LOW, ask=self.ask("proceed"), do_merge=False)
        self.assertEqual(self.asked, [])
        self.assertFalse(res["merged"])
        res["review"].dest_ref = "main"
        self.assertEqual(o._approval_state(res["review"], res["stopped"]), "needed")
        res["review"].dest_ref = "develop"
        self.assertIsNone(o._approval_state(res["review"], res["stopped"]))


class Card(unittest.TestCase):
    def test_the_card_names_the_protected_branch(self):
        for approval, words in (("approved", "a person approved the merge"),
                                ("not-approved", "did not approve"),
                                ("unasked", "nobody was there"),
                                ("needed", "merged only after a person approves it")):
            note = N.approval_note("normal", approval, "2", "main is a protected branch")
            self.assertTrue(note.startswith("Protected branch (main is a protected branch)"))
            self.assertIn(words, note)
        card = json.dumps(N.build_card("repo", "7", True, verdict_raw="Approve",
                                       verdict_key="approve", impact_score="2", merged=False,
                                       approval="not-approved",
                                       protected="main is a protected branch"))
        self.assertIn("Protected branch", card)
        self.assertEqual(N.approval_note("normal", None, "2", ""), "")


class SwitchingTheQueueOff(Home):
    def test_switching_off_keeps_the_setup_for_next_time(self):
        C.set_queue(enabled=True, queue_arn=ARN, project_dir=self.settings["project_dir"],
                    clones=self.settings["clones"], auto_merge=True)
        C.set_queue(enabled=False)
        q = C.get_queue()
        self.assertFalse(q["enabled"])
        self.assertEqual((q["queue_arn"], q["clones"], q["auto_merge"]),
                         (ARN, self.settings["clones"], True))
        C.set_queue(enabled=True)
        self.assertTrue(C.get_queue()["enabled"])

    def test_off_takes_nothing_new_and_running_requests_still_finish(self):
        manager = J.JobManager(queue.Queue(), max_parallel=1)
        rq = RQ.QueueConsumer(settings=self.settings, key=KEY, sqs=FakeSqs())
        rq.pump(manager)
        self.assertTrue(rq.capacity.is_set())
        rq.reconfigure(dict(self.settings, enabled=False), KEY)
        self.assertFalse(rq.ready)
        rq.pump(manager)
        self.assertFalse(rq.capacity.is_set(), "no room offered while off")

    def test_messages_that_arrive_as_it_is_switched_off_go_back_to_the_queue(self):
        sqs = FakeSqs()
        rq = RQ.QueueConsumer(settings=self.settings, key=KEY, sqs=sqs,
                              sleep=lambda _s: rq._stop.set())

        def receive(url, region):
            # The long poll was waiting when the person unticked the box.
            rq.reconfigure(dict(self.settings, enabled=False), KEY)
            return [{"MessageId": "m1", "ReceiptHandle": "r1", "Body": "{}"}]
        sqs.receive = receive
        rq.capacity.set()
        rq._poll_loop()
        rq._drain_ops()
        self.assertIn(("visibility", "r1", 0), sqs.calls)
        self.assertTrue(rq.inbox.empty())
        self.assertEqual(len(rq._held), 0)


if __name__ == "__main__":
    unittest.main()
