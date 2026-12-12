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
    def test_last_matching_line_with_emoji_around(self):
        item = {"id": "F1", "description": "Refund amount computed from client input ✅."}
        self.assertEqual(G.find_line(LOG, G.probes(item)), 5)

    def test_document_id_is_the_most_precise_probe(self):
        item = {"id": "DR-4", "description": "something else entirely"}
        self.assertEqual(G.find_line(LOG, G.probes(item)), 4)

    def test_case_is_ignored_and_misses_are_none(self):
        self.assertEqual(G.find_line(LOG, ["REFUND LOOKUP"]), 4)
        self.assertIsNone(G.find_line(LOG, ["not there"]))
        self.assertIsNone(G.find_line("", ["x"]))
        self.assertIsNone(G.find_line(LOG, []))
        self.assertEqual(G.probes({}), [])

    def test_the_app_never_uses_tks_text_search(self):
        src = (ROOT / "app.py").read_text(encoding="utf-8")
        self.assertNotIn("log.search(", src)
        self.assertNotIn("nocase=True", src)


if __name__ == "__main__":
    unittest.main()
