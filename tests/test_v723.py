"""v7.2.3: a document with nothing serious open but a large or high-impact change is
"Manual approval needed" - a person decides - instead of Request changes."""
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config as C  # noqa: E402
import docreview as D  # noqa: E402
import notifier as N  # noqa: E402
from test_v65 import Capture  # noqa: E402
from test_v70 import DocBase, doc_report  # noqa: E402

Z = {s: 0 for s in D.SEVERITIES}
MANUAL_LABEL = "🟠 Manual approval needed — a person decides whether work may start"


class Decide(unittest.TestCase):
    def test_only_the_size_in_question_is_manual_approval(self):
        self.assertEqual(D.decide(dict(Z, Minor=2), large=True), "manual-approval")
        self.assertEqual(D.decide(Z, impact="7"), "manual-approval")
        self.assertEqual(D.decide(Z, impact="9/10"), "manual-approval")
        self.assertEqual(D.decide(Z, impact="6"), "approve")
        self.assertEqual(D.decide(Z, impact=None), "approve")

    def test_open_serious_comments_or_a_cut_short_review_still_request_changes(self):
        for counts in (dict(Z, Major=1), dict(Z, Blocker=1)):
            self.assertEqual(D.decide(counts, large=True, impact="9"), "request-changes")
        self.assertEqual(D.decide(Z, partial=True, large=True), "request-changes")

    def test_the_run_takes_the_most_cautious_decision(self):
        self.assertEqual(D._worst(["approve", "manual-approval"]), "manual-approval")
        self.assertEqual(D._worst(["manual-approval", "request-changes"]), "request-changes")
        self.assertEqual(D._worst(["approve", "approve"]), "approve")
        self.assertEqual(D._worst(["manual-approval", "nonsense"]), "request-changes")
        self.assertEqual(D._worst([]), "")

    def test_the_words_are_the_same_everywhere(self):
        self.assertEqual(D.verdict_label("manual-approval"), MANUAL_LABEL)
        self.assertEqual(D.decision_words("manual-approval"), "Manual approval needed")
        self.assertIn("manual-approval", D.DECISIONS)

    def test_the_reason_says_a_person_decides(self):
        self.assertEqual(
            D.decision_reason([{"counts": dict(Z, Minor=1), "scale": "large", "impact": "8"}]),
            "No blocker or major comment open, but large or expensive change: a person "
            "decides whether work may start")
        self.assertIn("high impact (7/10)", D.decision_reason(
            [{"counts": Z, "scale": "normal", "impact": "7"}]))
        self.assertEqual(D.decision_reason(
            [{"counts": dict(Z, Major=1), "scale": "large", "impact": "8"}]),
            "1 major comment open; large or expensive change")


class Pipeline(DocBase):
    def test_a_high_impact_document_with_minor_comments_needs_manual_approval(self):
        C.set_docs_webhook_url("https://chat.googleapis.com/v1/spaces/D/messages?key=k")
        self.reports = [doc_report("✅ Approve", impact=7, comments=[("Minor", 1, "typo")])]
        cap = Capture()
        with mock.patch.object(N.urllib.request, "urlopen", cap):
            out = self.run_job(webhook_url=C.get_docs_webhook_url())
        self.assertEqual(out["decision"], "manual-approval")
        self.assertEqual(out["results"][0]["verdict_key"], "manual-approval")
        doc = self.remote()
        self.assertIn(f"**Decision:** {MANUAL_LABEL}", doc)
        self.assertIn("its impact is 7/10", doc)
        self.assertIn("**[Minor] DR-1**", doc)
        self.assertTrue(any("manual approval needed" in m for m in self.log))
        self.assertTrue(any(MANUAL_LABEL in m for m in self.log if m.startswith("\n◆ Verdict")
                            or "◆ Verdict" in m))
        self.assertFalse(any("does not decide a document review" in m for m in self.log),
                         "an Approve from the reviewer is not contradicted by it")
        body = json.dumps(cap.bodies[0], ensure_ascii=False)
        self.assertIn('"name": "pending"', body)
        self.assertIn("Manual approval needed: a person decides whether work may start", body)

    def test_a_large_document_with_a_major_open_is_request_changes_and_says_so(self):
        self.reports = [doc_report("🔴 Request changes", impact=5, scale="large",
                                   comments=[("Major", 1, "gap")])]
        out = self.run_job()
        self.assertEqual(out["decision"], "request-changes")
        doc = self.remote()
        self.assertIn("The change is also large or expensive", doc)
        self.assertNotIn("Manual approval needed", doc)

    def test_a_run_with_an_unreviewed_document_is_still_request_changes(self):
        f = self.home / "broken.docx"
        f.write_bytes(b"not a zip")
        self.reports = [doc_report(impact=8, comments=[("Minor", 1, "x")])]
        out = self.run_job(targets=[self.target(uploads=[D.Upload(str(f))])])
        self.assertEqual(out["results"][0]["verdict_key"], "manual-approval")
        self.assertEqual(out["decision"], "request-changes")


class Desktop(unittest.TestCase):
    def test_manual_approval_is_amber_never_green(self):
        try:
            import app as A
        except Exception as e:  # noqa: BLE001
            self.skipTest(f"app not importable here: {e}")
        key = A._verdict_key_of(MANUAL_LABEL)
        self.assertEqual(key, "manual-approval")
        self.assertEqual(A._verdict_colour(key), "warn")
        self.assertEqual(A._verdict_key_of("Manual approval needed"), "manual-approval")
        self.assertEqual(A._verdict_key_of("✅ Approve — work may start"), "approve")
        self.assertEqual(A._record_verdict_text(
            {"spec": {"kind": "docs"}, "verdict": "manual-approval"}), "Manual approval needed")


if __name__ == "__main__":
    unittest.main()
