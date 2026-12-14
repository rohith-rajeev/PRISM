"""v9.8: the findings at a glance - the side panel beside a job's OUTPUT."""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import docreview as DR  # noqa: E402
import findings as F  # noqa: E402
import glance as G  # noqa: E402
import jobs as J  # noqa: E402


def pr(i, sev, kind="Bug"):
    return F.make_finding(f"F{i}", F.KIND_PR, sev, f"finding {i}",
                          F._trace(path="a.py", line=i), type=kind)


def doc(fid, sev, persona, kind="Gap"):
    return F.make_finding(fid, F.KIND_DOC, sev, f"{fid} text", F._trace(section="S"),
                          type=kind, persona=persona)


REPORT = """## PR #1 - r (a → b)
**Verdict:** 🔴 Request changes

### Findings (most severe first)
- **[High] Bug - `a.py:1`** still broken.

### Previous findings
- ✅ Addressed - [High] Refund amount computed from client input
- 🔶 Partly addressed - [Medium] Retry loop with no backoff
- ❌ Still present - [High] Still broken thing

### Summary
Coverage: 1 of 1 changed files reviewed.
"""


class PrStatuses(unittest.TestCase):
    def test_previous_findings_section_is_read(self):
        got = G.pr_previous_statuses(REPORT)
        self.assertEqual([g["status"] for g in got], ["resolved", "partial", "open"])
        self.assertEqual(got[0]["category"], "high")
        self.assertEqual(got[0]["description"], "Refund amount computed from client input")
        self.assertEqual(G.pr_previous_statuses("### Findings\n- x"), [])

    def test_findings_still_parse_with_the_new_section(self):
        import orchestrator as O
        self.assertEqual(len(O.FINDING_RE.findall(REPORT)), 1)


class Panel(unittest.TestCase):
    def test_pr_groups_in_severity_order_with_resolved_earlier_findings(self):
        data = {"findings": [pr(1, "low"), pr(2, "critical"), pr(3, "high")],
                "statuses": [{"id": "P1", "category": "high", "status": "resolved",
                              "description": "old"}]}
        groups = G.groups(data)
        self.assertEqual([c for c, _ in groups], ["critical", "high", "low"])
        high = groups[1][1]
        self.assertEqual([(i["id"], i["status"]) for i in high],
                         [("F3", "open"), ("P1", "resolved")])
        self.assertEqual(G.counts(data), (3, 1))
        self.assertEqual(high[0]["where"], "a.py:3")

    def test_documents_by_persona_with_statuses(self):
        data = {"findings": [doc("DR-4", "blocker", "architect"),
                             doc("DR-2", "major", "architect"),
                             doc("DR-1", "minor", "ba")],
                "statuses": G.doc_statuses(
                    "architect",
                    [("Major", "DR-2", "- **[Major] DR-2** · Gap · S - partly."),
                     ("Blocker", "DR-1", "- **[Blocker] DR-1** · Gap · S - Writes not idempotent.")],
                    {"DR-2": "partial", "DR-1": "resolved"})}
        self.assertEqual(G.personas(data), ["architect", "ba"])
        arch = G.items(data, "architect")
        self.assertEqual([(i["id"], i["category"], i["status"]) for i in arch],
                         [("DR-4", "blocker", "open"), ("DR-1", "blocker", "resolved"),
                          ("DR-2", "major", "partial")])
        self.assertEqual(arch[1]["description"], "Writes not idempotent.")
        self.assertEqual([i["id"] for i in G.items(data, "ba")], ["DR-1"])
        self.assertEqual(G.items(data, "ba")[0]["status"], "open",
                         "one role's statuses never mark another role's findings")

    def test_bad_data_is_empty_not_an_error(self):
        for data in (None, {}, {"findings": None}, {"findings": ["x", 3]},
                     {"statuses": [None, {"status": "weird", "id": "F1"}]}):
            self.assertEqual(G.groups(data), [])


class Wiring(unittest.TestCase):
    def test_run_data_keeps_statuses(self):
        data = J.run_data({"findings": [], "statuses": [{"id": "P1", "status": "resolved"}]})
        self.assertEqual(data["statuses"], [{"id": "P1", "status": "resolved"}])

    def test_statuses_stay_out_of_the_transcript(self):
        import orchestrator as O
        self.assertIn("statuses", O.INTERNAL_SUMMARY_KEYS)

    def test_doc_review_returns_statuses(self):
        src = (ROOT / "docreview.py").read_text(encoding="utf-8")
        self.assertIn('"statuses": all_statuses', src)
        self.assertIn("glance.doc_statuses(\n                        lens, open_list, statuses,", src)

    def test_pr_reviewer_lists_previous_findings(self):
        text = (ROOT / "agents" / "pr-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("### Previous findings", text)

    def test_packaged(self):
        src = (ROOT / "desktop" / "build.py").read_text(encoding="utf-8")
        self.assertIn('"glance.py"', src)
        self.assertIn('"--hidden-import", "glance"', src)


@unittest.skipUnless(os.environ.get("DISPLAY") or sys.platform in ("darwin", "win32"),
                     "needs a display")
class Widget(unittest.TestCase):
    def test_panel_draws_groups_roles_and_hides_when_empty(self):
        import tkinter as tk
        import app as A
        try:
            root = tk.Tk()
        except tk.TclError:
            self.skipTest("no display")
        try:
            panel = A.FindingsGlance(root)
            data = {"findings": [doc("DR-4", "blocker", "architect"),
                                 doc("DR-1", "minor", "ba")]}
            self.assertTrue(panel.show(data))
            text = panel.text.get("1.0", "end")
            self.assertIn("BLOCKER · 1", text)
            # v10.0: "[P-AC2DF] Gap" - the finding's own ID, then its kind.
            self.assertRegex(text, r"\[P-[A-Z][A-Z0-9]{4}\] Gap")
            self.assertEqual(text.count("[P-"), 1, "only the selected role's findings")
            self.assertEqual(len(panel.roles.winfo_children()), 2)
            panel._pick_role("ba")
            self.assertIn("MINOR · 1", panel.text.get("1.0", "end"))
            self.assertFalse(panel.show({}))
            panel.fit(3000)
            self.assertEqual(int(panel.cget("width")), A.FindingsGlance.MAX_W)
            panel.fit(500)
            self.assertEqual(int(panel.cget("width")), A.FindingsGlance.MIN_W)
        finally:
            root.destroy()


if __name__ == "__main__":
    unittest.main()
