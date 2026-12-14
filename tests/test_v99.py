"""v9.9: a non-compliance is graded by its impact on the change; invasive operations
(a DynamoDB Scan, a new GSI, schema and infrastructure changes) are always Critical."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import hazards as H  # noqa: E402
import projectrules as PR  # noqa: E402


class Tiers(unittest.TestCase):
    def pr(self):
        return PR.pr_block("/c", "main", "f", dest_files=["BE_CODING_GUIDELINES.md"],
                           source_files=[])

    def test_process_rules_are_medium_and_never_block(self):
        text = self.pr()
        medium = text[text.index("MEDIUM:"):text.index("HIGH:")]
        for needle in ("commit message", "branch naming", "formatting",
                       "never block approval"):
            self.assertIn(needle, medium)
        self.assertIn("if not, it is Medium", text)
        self.assertNotIn("At least High", text)
        self.assertNotIn("severity High and category", text)

    def test_invasive_operations_are_critical(self):
        text = self.pr()
        critical = text[text.index("CRITICAL:"):]
        for needle in ("DynamoDB Scan", "GSI", "keys", "large table", "infrastructure"):
            self.assertIn(needle, critical)

    def test_documents_use_their_own_names(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "CLAUDE.md").write_text("x")
            text = PR.doc_block([("Backend", d)], selected=["CLAUDE.md"])
        for needle in ("MINOR:", "MAJOR:", "BLOCKER:", "IMPACT"):
            self.assertIn(needle, text)
        self.assertNotIn("severity Major", text)


class Hazards(unittest.TestCase):
    def test_new_gsi_and_invasive_changes_are_listed_and_always_critical(self):
        for needle in ("GSI or LSI", "partition or sort key", "backfill",
                       "delete or replace stateful resources"):
            self.assertIn(needle, H.PR_TEXT)
        self.assertIn("is CRITICAL wherever it is", H.PR_TEXT)
        self.assertIn("new or changed GSI", H.DOC_TEXT)
        self.assertIn("Blocker", H.DOC_TEXT)


class Agents(unittest.TestCase):
    def test_reviewers_grade_by_impact(self):
        pr = (ROOT / "agents" / "pr-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("Medium for\n  process rules", pr)
        self.assertNotIn("`[High] Compliance` finding, never lower", pr)
        self.assertLess(len(pr), 19000)
        doc = (ROOT / "agents" / "doc-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("is not a non-negotiable: it is reported, as Minor", doc)
        self.assertIn("**Blocker** for an invasive operation", doc)


if __name__ == "__main__":
    unittest.main()
