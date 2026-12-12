"""v9.7.2: the commit list handed to the reviewer keeps the author out of the message.

It used to be "%h %an: %s", so a commit "LLPMS-2927: E-3 ..." by Ajai reached the
reviewer as "120bfc9 Ajai: LLPMS-2927: E-3 ...", and a review flagged a commit-message
rule against a prefix the message never had."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import orchestrator as O  # noqa: E402
import projectrules as PR  # noqa: E402


class CommitList(unittest.TestCase):
    def test_author_is_a_labelled_field_not_a_message_prefix(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, GIT_AUTHOR_NAME="Ajai", GIT_AUTHOR_EMAIL="a@x",
                       GIT_COMMITTER_NAME="Ajai", GIT_COMMITTER_EMAIL="a@x")
            subprocess.run(["git", "init", "-q", d], check=True)
            Path(d, "f").write_text("x")
            subprocess.run(["git", "-C", d, "add", "."], check=True)
            subprocess.run(["git", "-C", d, "commit", "-qm", "LLPMS-2927: E-3 trial text"],
                           check=True, env=env)
            text, _ = O._git_capped(d, ["log", O.COMMIT_LIST_FORMAT, "HEAD"], 4000)
        line = text.strip()
        self.assertNotIn("Ajai: LLPMS", line)
        self.assertIn("| author: Ajai |", line)
        self.assertTrue(line.endswith("| message: LLPMS-2927: E-3 trial text"), line)

    def test_header_says_the_author_is_not_part_of_the_message(self):
        self.assertIn("The author is not part of the message", O.COMMIT_LIST_HEADER)
        self.assertIn("git log -1 --format=%B", O.COMMIT_LIST_HEADER)
        src = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
        self.assertNotIn('"--format=%h %an: %s"', src)

    def test_compliance_rules_judge_exact_commit_text(self):
        text = PR.pr_block("/c", "main", "f", dest_files=["BE_CODING_GUIDELINES.md"],
                           source_files=[])
        self.assertIn("git log -1 --format=%B <sha>", text)
        self.assertIn("never treat an author name", text)


if __name__ == "__main__":
    unittest.main()
