"""v10.0: findings get their own ID (P-AC2D5) and a click in the findings panel lands on
the right line; the jobs list stops flashing and the wheel scrolls anywhere on it (Linux);
desktop jobs with no model run on the named default model (the queue's included); the
instruction files reviews honour are a setting (AGENTS.md by default), and an invasive
operation the project's own files allow is followed rather than blocked; settings live
under Settings and Help is the manual."""
import json
import os
import queue
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config as C  # noqa: E402
import findings as F  # noqa: E402
import glance as G  # noqa: E402
import hazards as H  # noqa: E402
import jobs as J  # noqa: E402
import projectrules as PR  # noqa: E402

APP = (ROOT / "app.py").read_text(encoding="utf-8")


class Isolated(unittest.TestCase):
    """Every test here reads and writes a config.json of its own, never ~/.prism's."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        patch = mock.patch.object(C, "CONFIG_PATH", Path(self.dir.name) / "config.json")
        patch.start()
        self.addCleanup(patch.stop)


# ---- finding IDs ------------------------------------------------------------------------
PR_LINES = [
    "- **[Medium] Compliance - `a.js:14`** Non-compliance with CODING_GUIDELINES.md: never "
    "import from a sibling module.",
    "- **[Medium] Compliance - `a.js:400`** Non-compliance with CODING_GUIDELINES.md: no "
    "inline styles.",
    "- **[Low] Scalability - `b.py:9`** Unbounded   loop   over every tenant.",
]


class FindingIds(unittest.TestCase):
    def test_form_and_presence(self):
        out = F.parse_pr_findings(PR_LINES, repo="r", pull_request="7")
        self.assertEqual(len(out), 3)
        for f in out:
            self.assertRegex(f["uid"], r"^P-[A-Z][A-Z0-9]{4}$")
            self.assertTrue(F.valid_uid(f["uid"]))
            self.assertEqual(tuple(f), F.FINDING_KEYS)
        self.assertEqual(len({f["uid"] for f in out}), 3)

    def test_stable_across_reviews_of_the_same_change(self):
        a = F.parse_pr_findings(PR_LINES, repo="r", pull_request="7")
        # A later review adds a finding on top: the others keep their IDs.
        b = F.parse_pr_findings(["- **[High] Bug - `c.py:1`** New one."] + PR_LINES,
                                repo="r", pull_request="7")
        self.assertEqual([f["uid"] for f in a], [f["uid"] for f in b[1:]])
        other = F.parse_pr_findings(PR_LINES, repo="r", pull_request="8")
        self.assertNotEqual(a[0]["uid"], other[0]["uid"])

    def test_duplicates_are_made_unique(self):
        same = PR_LINES[:1] * 3
        uids = [f["uid"] for f in F.parse_pr_findings(same, repo="r", pull_request="7")]
        self.assertEqual(len(set(uids)), 3)
        one = F.parse_pr_findings(same[:1])[0]
        merged = F.assign_uids([dict(one), dict(one)])
        self.assertEqual(len({f["uid"] for f in merged}), 2)

    def test_document_comments_differ_by_role(self):
        body = "- **[Major] DR-1** · Gap · 2.1 - Login has no lockout."
        ba = F.parse_doc_findings(body, path="d.md", persona="ba")
        qa = F.parse_doc_findings(body, path="d.md", persona="qa")
        self.assertNotEqual(ba[0]["uid"], qa[0]["uid"])

    def test_docreview_makes_them_unique_across_roles(self):
        src = (ROOT / "docreview.py").read_text(encoding="utf-8")
        self.assertIn('"findings": findings_mod.assign_uids(all_findings)', src)


# ---- the panel: label and jump --------------------------------------------------------
class Panel(unittest.TestCase):
    def data(self):
        return {"findings": F.parse_pr_findings(PR_LINES, repo="r", pull_request="7")}

    def test_label_is_id_then_kind(self):
        it = G.items(self.data())[-1]
        self.assertEqual(G.label(it), f"[{it['uid']}] Scalability")
        self.assertEqual(G.label({"uid": "P-AAAAA", "type": "Compliance - commit `ab1`"}),
                         "[P-AAAAA] Compliance")

    def test_old_jobs_get_ids_too(self):
        data = self.data()
        for f in data["findings"]:
            del f["uid"]
        self.assertTrue(all(F.valid_uid(i["uid"]) for i in G.items(data)))
        self.assertEqual({i["uid"] for i in G.items(data)},
                         {i["uid"] for i in G.items(self.data())})

    def test_each_finding_lands_on_its_own_line(self):
        # The output keeps the reviewer's spacing; two findings start alike; the review
        # is quoted again later (a status line), which must not win.
        log = "\n".join(["▸ start", "**Verdict:** 🔴", *PR_LINES,
                         "- ✅ Non-compliance with CODING_GUIDELINES.md: never import from "
                         "a sibling module."])
        items = G.items(self.data())
        where = G.locate(log, items)
        by_desc = {i["description"][:30]: where[i["uid"]] for i in items}
        self.assertEqual(sorted(where.values()), [3, 4, 5])
        self.assertEqual(by_desc["Non-compliance with CODING_GUI"[:30]] in (3, 4), True)
        lines = log.split("\n")
        for it in items:
            self.assertIn(f"[{it['category']}]", lines[where[it["uid"]] - 1].lower())

    def test_tag_goes_after_the_bullet(self):
        self.assertEqual(G.tag_position("- **[High] x"), 2)
        self.assertEqual(G.tag_position("plain"), 0)

    def test_app_marks_the_output_and_jumps_by_id(self):
        self.assertIn("def _mark_findings(self, job):", APP)
        self.assertIn('log.insert(f"{line}.{col}", f"[{uid}] ", "fid")', APP)
        self.assertIn('self._finding_lines', APP)
        self.assertIn("GL_.label(it)", APP)


# ---- flashing and scrolling -------------------------------------------------------------
class Smoothness(unittest.TestCase):
    def test_settle_pass_is_mac_only_and_only_when_the_list_changed(self):
        self.assertIn('IS_MAC = sys.platform == "darwin"', APP)
        settle = APP[APP.index("def _settle_jobs_list(self):"):]
        settle = settle[:settle.index("def _go():")]
        self.assertIn("if not IS_MAC:\n            return", settle)
        self.assertIn("and (created or reordered):\n            self._settle_jobs_list()", APP)

    def test_rows_and_pill_skip_unchanged_repaints(self):
        self.assertIn('if state == getattr(self, "_state", None):\n            return', APP)
        self.assertIn("if text == self._text:\n            return", APP)

    def test_wheel_is_routed_to_the_list_under_the_pointer(self):
        self.assertIn("self.bind_all(seq, self._route_wheel", APP)
        self.assertIn("self._wheel_target = self._wheel", APP)
        import app as A
        ev = mock.Mock(num=4, delta=0)
        self.assertEqual(A.wheel_step(ev), -1)
        self.assertEqual(A.wheel_step(mock.Mock(num=5, delta=0)), 1)
        self.assertEqual(A.wheel_step(mock.Mock(num=None, delta=120)), -1)
        self.assertEqual(A.wheel_step(mock.Mock(num=None, delta=-3)), 1)

    def test_job_row_refresh_is_a_no_op_when_nothing_changed(self):
        try:
            import tkinter as tk
            root = tk.Tk()
        except Exception:  # noqa: BLE001
            self.skipTest("no display")
        try:
            import app as A
            m = J.JobManager(queue.Queue(), runner=lambda **k: {})
            job = m.create(J.JobSpec(project_dir="/tmp", repo_name="r", pr_id="1"))
            row = A.JobRow(root, job, on_open=print, on_stop=print, on_remove=print,
                           on_retry=print)
            with mock.patch.object(row.sub, "config") as cfg, \
                    mock.patch.object(row.dot, "delete") as dele:
                row.refresh()
                cfg.assert_not_called()
                dele.assert_not_called()
            job.status = J.RUNNING
            with mock.patch.object(row.dot, "delete") as dele:
                row.refresh()
                dele.assert_called()
        finally:
            root.destroy()


# ---- the default model ----------------------------------------------------------------
class DefaultModel(Isolated):
    def test_named_default(self):
        self.assertEqual(C.default_model(), C.DEFAULT_MODEL)
        C.set_gui(model="anthropic/claude-x")
        self.assertEqual(C.default_model(), "anthropic/claude-x")

    def test_manager_fills_in_a_missing_model(self):
        m = J.JobManager(queue.Queue(), runner=lambda **k: {})
        m.default_model = C.default_model
        job = m.create(J.JobSpec(project_dir="/tmp", repo_name="r", pr_id="1"))
        self.assertEqual(job.spec.model, C.DEFAULT_MODEL)
        kept = m.create(J.JobSpec(project_dir="/tmp", repo_name="r", pr_id="2", model="a/b"))
        self.assertEqual(kept.spec.model, "a/b")
        # Without the hook (the CLI, older callers) nothing changes.
        plain = J.JobManager(queue.Queue(), runner=lambda **k: {})
        self.assertIsNone(plain.create(J.JobSpec(project_dir="/tmp", repo_name="r",
                                                 pr_id="3")).spec.model)

    def test_retry_on_default_names_it(self):
        m = J.JobManager(queue.Queue(), runner=lambda **k: {})
        m.default_model = C.default_model
        job = m.create(J.JobSpec(project_dir="/tmp", repo_name="r", pr_id="1", model="a/b"))
        job.status = J.DONE
        again = m.retry(job.id, model="")
        self.assertEqual(again.spec.model, C.DEFAULT_MODEL)

    def test_queue_and_app_use_it(self):
        src = (ROOT / "reviewqueue.py").read_text(encoding="utf-8")
        self.assertIn('or config.default_model()', src)
        self.assertIn("self.manager.default_model = CFG.default_model", APP)
        self.assertIn('return f"Default model ({gui_default_model()})"', APP)
        self.assertNotIn('empty_label="Default model"', APP)


# ---- instruction files ------------------------------------------------------------------
class InstructionFiles(Isolated):
    def test_default_is_agents_md(self):
        self.assertEqual(C.get_instruction_files(), ["AGENTS.md"])
        self.assertEqual(PR.selected_files(), ["AGENTS.md"])

    def test_saved_cleaned_and_reset(self):
        saved = C.set_instruction_files("AGENTS.md, ./CLAUDE.md\n/docs/x.md, ../up.md, agents.md")
        self.assertEqual(saved, ["AGENTS.md", "CLAUDE.md", "docs/x.md"])
        self.assertEqual(json.loads(C.CONFIG_PATH.read_text())["instruction_files"], saved)
        self.assertEqual(C.set_instruction_files([]), [])
        self.assertEqual(C.get_instruction_files(), [], "an empty choice is kept")
        self.assertEqual(C.set_instruction_files(None), ["AGENTS.md"])
        C.CONFIG_PATH.write_text(json.dumps({"instruction_files": "junk"}))
        self.assertEqual(C.get_instruction_files(), ["AGENTS.md"])

    def test_matching(self):
        cases = [("AGENTS.md", "AGENTS.md", True), ("api/agents.md", "AGENTS.md", True),
                 ("CLAUDE.md", "AGENTS.md", False),
                 ("docs/std/a.md", "docs/std/", True), ("docs/std/a.py", "docs/std/", False),
                 ("docs/x.md", "docs/x.md", True), ("other/docs/x.md", "docs/x.md", False),
                 ("be/BE_CODING_GUIDELINES.md", "*guidelines*.md", True),
                 (".cursor/rules/db.mdc", ".cursor/rules/*.mdc", True),
                 ("node_modules/x/AGENTS.md", "AGENTS.md", False),
                 ("AGENTS.local.md", "*.md", False)]
        for rel, entry, want in cases:
            self.assertEqual(PR.is_selected(rel, [entry]), want, (rel, entry))

    def test_only_chosen_files_are_found(self):
        with tempfile.TemporaryDirectory() as d:
            for rel in ("AGENTS.md", "CLAUDE.md", "docs/guidelines.md"):
                p = Path(d) / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("x")
            self.assertEqual(PR.find_in_dir(d), ["AGENTS.md"])
            C.set_instruction_files(["AGENTS.md", "CLAUDE.md"])
            self.assertEqual(PR.find_in_dir(d), ["AGENTS.md", "CLAUDE.md"])
            # What Settings suggests: everything that looks like instructions.
            self.assertEqual(PR.find_in_dir(d, test=PR.is_instruction_file),
                             ["AGENTS.md", "CLAUDE.md", "docs/guidelines.md"])

    def test_cli_key(self):
        import prism_cli as PC
        self.assertIn("instruction_files", PC.CONFIG_KEYS_HELP)
        man = (ROOT / "man" / "prism.1").read_text(encoding="utf-8")
        self.assertIn(".B instruction_files", man)


class ProjectWord(unittest.TestCase):
    """GSIs and other invasive operations: the project's own files decide, not a blind
    block - and never another project's."""

    def block(self):
        return PR.pr_block("/c", "main", "f", dest_files=["AGENTS.md"], source_files=[])

    def test_pr_block_carries_the_exception(self):
        text = self.block()
        self.assertIn("INVASIVE OPERATIONS THE PROJECT'S FILES ALLOW", text)
        self.assertIn("follow the file instead of blocking blindly", text)
        self.assertIn("never carry a permission over from another project", text)
        self.assertIn("Security hazards are never allowed this way", text)
        self.assertIn("read that one too", text)
        critical = text[text.index("CRITICAL:"):]
        self.assertIn("unless these files allow or require it", critical)

    def test_doc_block_speaks_of_blockers(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "AGENTS.md").write_text("x")
            text = PR.doc_block([("Backend", d)], selected=["AGENTS.md"])
        self.assertIn("is not a Blocker for being", text)

    def test_hazards_point_at_the_exception(self):
        self.assertIn("is CRITICAL wherever it is", H.PR_TEXT)
        self.assertIn("unless this repository's own instruction files", H.PR_TEXT)
        self.assertIn("The one exception", H.DOC_TEXT)

    def test_agents_agree(self):
        pr = (ROOT / "agents" / "pr-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("never a permission from another project", pr)
        self.assertLess(len(pr), 19000)
        doc = (ROOT / "agents" / "doc-reviewer.md").read_text(encoding="utf-8")
        self.assertIn("never carries over to another", doc)


# ---- Settings and Help ------------------------------------------------------------------
class Screens(unittest.TestCase):
    def test_settings_screen_holds_the_settings(self):
        help_src = APP[APP.index("def _build_help_screen(self, parent):"):
                       APP.index("def _build_settings_screen(self, parent):")]
        for gone in ("webhook_var", "codegen", "queue", "Notifications", "jira"):
            self.assertNotIn(gone, help_src, gone)
        self.assertIn("self.manual = tk.Text(", help_src)
        self.assertIn("Check for updates", help_src)
        settings_src = APP[APP.index("def _build_settings_screen(self, parent):"):]
        settings_src = settings_src[:settings_src.index("    def _manual_wheel")]
        for there in ("webhook_var", "_build_queue_card", "_build_instructions_card",
                      "NotificationsPanel(", "ScrollFrame("):
            self.assertIn(there, settings_src, there)
        self.assertNotIn("Notifications…", APP)
        # Notifications are a card on the page, not a pop-up.
        self.assertNotIn("NotificationsDialog", APP)
        self.assertNotIn("_open_notifications", APP)
        self.assertIn('text="Settings"', APP)

    def test_settings_screen_renders(self):
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception:  # noqa: BLE001
            self.skipTest("no display")
        import app as A
        with tempfile.TemporaryDirectory() as d, \
                mock.patch.object(C, "CONFIG_PATH", Path(d) / "config.json"):
            C.set_username("Test")
            app = A.App()
            try:
                app.withdraw()
                app.show_settings()
                app.update()
                self.assertIs(app.screen, app.settings_screen)
                # Instruction files are a project's now: Settings only points there.
                self.assertFalse(hasattr(app, "instr_chips"))
                # Default models: picked in Settings, saved to the config.json keys.
                self.assertEqual(set(app.default_model_pickers), {"gui", "queue", "cli"})
                self.assertIn("Same as desktop (opencode/big-pickle)",
                              app.default_model_pickers["queue"].field._text)
                app.default_model_pickers["gui"].select("anthropic/claude-x")
                self.assertEqual(C.get_gui()["model"], "anthropic/claude-x")
                self.assertIn("Same as desktop (anthropic/claude-x)",
                              app.default_model_pickers["queue"].field._text)
                app.default_model_pickers["queue"].select("openai/gpt-y")
                app.default_model_pickers["cli"].select("google/z")
                self.assertEqual(C.get_queue()["model"], "openai/gpt-y")
                self.assertEqual(C.get_cli()["model"], "google/z")
                app._save_default_model("cli", "")
                self.assertEqual(C.get_cli()["model"], "")
                app._apply_models(["a/b"])        # a list without the saved one keeps it
                self.assertEqual(app.default_model_pickers["queue"].get(), "openai/gpt-y")
                panel = app.notifications_panel
                # On the page: it appears once the window is on screen (nothing in a
                # withdrawn window is mapped - see ScrollFrame).
                self.assertEqual(panel.winfo_manager(), "pack")
                app.deiconify()
                app.update()
                self.assertTrue(panel.winfo_ismapped())
                app.withdraw()
                panel.enabled_var.set(False)
                panel._toggle()
                self.assertFalse(C.get_notifications()["enabled"])
                app.show_help()
                app.update()
                self.assertIs(app.screen, app.help_screen)
            finally:
                app._on_close = lambda: None
                app.destroy()


if __name__ == "__main__":
    unittest.main()
