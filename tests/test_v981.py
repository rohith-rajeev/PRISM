"""v9.8.1: clicking a finding in the panel no longer crashes PRISM.

Tk 8.6's Text.search (backwards, case-insensitive) segfaults the process on text that
holds emoji, which every review's output does. The finding is now located in Python."""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import glance as G  # noqa: E402

LOG = "\n".join([
    "▸ Target: repo 'r' | PR #1",
    "**Verdict:** 🔴 Request changes",
    "- **[High] Bug - `a.py:3`** Refund amount computed from client input ✅.",
    "- **[Blocker] DR-4** · Scalability · 3.2 - Refund lookup uses a Scan.",
    "- ✅ Addressed - [High] Refund amount computed from client input",
])


class FindLine(unittest.TestCase):
    # v10.0: a finding is found on its own bullet (severity and text), not on the last
    # line that happens to quote it - here the "Addressed" status line.
    def test_the_bullet_wins_over_a_later_quote_with_emoji_around(self):
        item = {"uid": "P-AAAAA", "id": "F1", "category": "high",
                "description": "Refund amount computed from client input ✅."}
        self.assertEqual(G.find_line(LOG, item), 3)

    def test_document_comment_is_found_by_its_dr_id(self):
        item = {"uid": "P-BBBBB", "id": "DR-4", "category": "blocker",
                "description": "Refund lookup uses a Scan."}
        self.assertEqual(G.find_line(LOG, item), 4)

    def test_case_is_ignored_and_misses_are_none(self):
        item = {"uid": "P-CCCCC", "id": "F9", "category": "low",
                "description": "REFUND LOOKUP uses"}
        self.assertEqual(G.find_line(LOG, item), 4)     # no bullet of its own: any line
        self.assertIsNone(G.find_line(LOG, {"uid": "P-D", "description": "not there"}))
        self.assertIsNone(G.find_line("", {"uid": "P-E", "description": "x"}))
        self.assertIsNone(G.find_line(LOG, {}))

    def test_the_app_never_uses_tks_text_search(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("log.search(", src)
        self.assertNotIn("nocase=True", src)


if __name__ == "__main__":
    unittest.main()
