"""v9.7.1: every review enforces the project's own instruction files (CLAUDE.md,
AGENTS.md, project.md, coding guidelines...) and flags critical security and
scalability hazards (a DynamoDB Scan on a request path...) whether documented or not."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import docreview as DR  # noqa: E402
import hazards  # noqa: E402
import projectrules as PR  # noqa: E402
import config as C  # noqa: E402

# v10.0: which files are honoured is a setting; never read the real ~/.prism here.
_CFG = tempfile.TemporaryDirectory()
_PATCH = mock.patch.object(C, "CONFIG_PATH", Path(_CFG.name) / "config.json")


def setUpModule():
    _PATCH.start()


def tearDownModule():
    _PATCH.stop()
    _CFG.cleanup()


def _write(root, rel, text="rule"):
    p = Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


class Discovery(unittest.TestCase):
    def test_names_any_case_and_rule_folders(self):
        for rel in ("CLAUDE.md", "claude.md", "AGENTS.md", "project.md", "Projects.md",
                    "backend/CLAUDE.md", ".github/copilot-instructions.md",
                    ".github/instructions/api.instructions.md", ".cursor/rules/db.mdc",
                    ".cursorrules", ".amazonq/rules/style.md", "CONTRIBUTING.md",
                    "docs/Coding-Guidelines.md", "docs/api_conventions.md",
                    "docs/coding_standards.md"):
            self.assertTrue(PR.is_instruction_file(rel), rel)

    def test_not_instructions(self):
        for rel in ("README.md", "CLAUDE.local.md", "node_modules/pkg/AGENTS.md",
                    "vendor/x/CLAUDE.md", ".opencode/agents/pr-reviewer.md",
                    "docs/install-instructions.md", "src/app.py", "a/b/c/d/e/f/CLAUDE.md"):
            self.assertFalse(PR.is_instruction_file(rel), rel)

    def test_find_in_dir_orders_root_first_and_skips_dependencies(self):
        with tempfile.TemporaryDirectory() as d:
            for rel in ("src/AGENTS.md", "CLAUDE.md", "node_modules/a/CLAUDE.md",
                        "README.md", "docs/guidelines.md"):
                _write(d, rel)
            chosen = ["AGENTS.md", "CLAUDE.md", "*guidelines*.md"]
            self.assertEqual(PR.find_in_dir(d, selected=chosen),
                             ["CLAUDE.md", "docs/guidelines.md", "src/AGENTS.md"])
            # v10.0: by default only AGENTS.md is honoured.
            self.assertEqual(PR.find_in_dir(d), ["src/AGENTS.md"])
        self.assertEqual(PR.find_in_dir("/no/such/dir"), [])

    def test_find_in_git_reads_a_ref(self):
        with tempfile.TemporaryDirectory() as d:
            env = dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t",
                       GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
            subprocess.run(["git", "init", "-q", d], check=True)
            _write(d, "AGENTS.md")
            _write(d, "app.py")
            subprocess.run(["git", "-C", d, "add", "."], check=True)
            subprocess.run(["git", "-C", d, "commit", "-qm", "x"], check=True, env=env)
            self.assertEqual(PR.find_in_git(d, "HEAD"), ["AGENTS.md"])
            self.assertEqual(PR.find_in_git(d, "no-such-ref"), [])


class Blocks(unittest.TestCase):
    def test_pr_block_names_files_and_severity(self):
        text = PR.pr_block("/clone", "main", "feat", dest_files=["CLAUDE.md"],
                           source_files=["CLAUDE.md", "api/AGENTS.md"])
        self.assertIn("PROJECT INSTRUCTION FILES", text)
        self.assertIn("origin/main:<path>", text)
        self.assertIn("  - CLAUDE.md", text)
        self.assertIn("Added by this pull request", text)
        self.assertIn("api/AGENTS.md", text)
        self.assertIn("NON-COMPLIANCE", text)
        self.assertIn("category Compliance", text)          # v9.9: severity by impact
        self.assertIn("Project instructions:", text)
        self.assertEqual(PR.pr_block("/c", "main", "f", dest_files=[], source_files=[]), "")

    def test_doc_block_covers_every_selected_repo(self):
        with tempfile.TemporaryDirectory() as be, tempfile.TemporaryDirectory() as fe:
            _write(be, "CLAUDE.md")
            _write(fe, "projects.md")
            text = PR.doc_block([("Backend", be), ("Frontend", fe)],
                                selected=["CLAUDE.md", "projects.md"])
            self.assertIn(f"{be}/CLAUDE.md", text)
            self.assertIn(f"{fe}/projects.md", text)
            self.assertIn("MAJOR:", text)                   # v9.9: severity by impact
            self.assertIn("`Compliance`", text)
            self.assertEqual(PR.doc_block([("Backend", "/no/such")]), "")

    def test_doc_brief_carries_rules_and_hazards(self):
        with tempfile.TemporaryDirectory() as be, tempfile.TemporaryDirectory() as fe:
            _write(be, "AGENTS.md")
            _write(fe, "api/AGENTS.md")
            _write(fe, "CLAUDE.md")           # not chosen: not honoured
            t = DR.DocTarget(role="BE", repo_name="r", local_repo=be, branch="b",
                             files=("a.md",))
            text = DR.build_prompt(t, "a.md", f"{be}/a.md", None, [], False, [], be,
                                   [("Frontend", fe)], "", "", 1)
            self.assertIn(f"{be}/AGENTS.md", text)
            self.assertIn(f"{fe}/api/AGENTS.md", text)
            self.assertNotIn(f"{fe}/CLAUDE.md", text)
            self.assertIn("CRITICAL SECURITY AND SCALABILITY HAZARDS", text)
            # No codebase: no instruction files, the hazards still apply.
            bare = DR.build_prompt(t, "a.md", "/u/a.md", None, [], False, [], None, [], "",
                                   "", 1, uploaded="a Word file")
            self.assertNotIn("PROJECT INSTRUCTION FILES", bare)
            self.assertIn("CRITICAL SECURITY AND SCALABILITY HAZARDS", bare)


class Hazards(unittest.TestCase):
    def test_dynamodb_scan_is_named_and_severe(self):
        self.assertIn("Scan", hazards.PR_TEXT)
        self.assertIn("DynamoDB", hazards.PR_TEXT)
        self.assertIn("Critical", hazards.PR_TEXT)
        self.assertIn("Blocker", hazards.DOC_TEXT)
        self.assertIn("not a complete list", hazards.PR_TEXT)

    def test_pr_review_prompt_includes_both(self):
        src = (ROOT / "orchestrator.py").read_text(encoding="utf-8")
        self.assertIn("hazards.PR_TEXT", src)
        self.assertIn("projectrules.pr_block", src)

    def test_agents_describe_both(self):
        for name in ("pr-reviewer.md", "doc-reviewer.md"):
            text = (ROOT / "agents" / name).read_text(encoding="utf-8")
            self.assertIn("PROJECT INSTRUCTION FILES", text, name)
            self.assertIn("CRITICAL SECURITY AND SCALABILITY HAZARDS", text, name)

    def test_packaged(self):
        src = (ROOT / "desktop" / "build.py").read_text(encoding="utf-8")
        for mod in ("projectrules", "hazards"):
            self.assertIn(f'"{mod}.py"', src)
            self.assertIn(f'"--hidden-import", "{mod}"', src)


if __name__ == "__main__":
    unittest.main()
