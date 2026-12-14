"""v10.0: projects - the level above jobs. A project is a folder holding one repository
(a mono-repo) or several (backend and frontend clones); it chooses the instruction files
every review in it enforces and the defaults its new jobs start with. The jobs list shows
one project's jobs; jobs from before projects belong to the first project created."""
import dataclasses
import inspect
import os
import queue
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import config as C  # noqa: E402
import docreview as DR  # noqa: E402
import jobs as J  # noqa: E402
import jobstore as JS  # noqa: E402
import orchestrator as O  # noqa: E402
import projectrules as PR  # noqa: E402
import projects as PJ  # noqa: E402

APP = (ROOT / "app.py").read_text(encoding="utf-8")


def git_init(path):
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(path)], check=True)


class Isolated(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.tmp = Path(self.dir.name)
        for name, value in (("CONFIG_PATH", self.tmp / "cfg" / "config.json"),
                            ("CONFIG_DIR", self.tmp / "cfg")):
            patch = mock.patch.object(C, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def multi(self):
        root = self.tmp / "acme"
        git_init(root / "acme-be")
        git_init(root / "acme-fe")
        (root / "acme-be" / "docs").mkdir()
        (root / "acme-be" / "AGENTS.md").write_text("Use GSIs for lookups.")
        (root / "acme-be" / "docs" / "CODING_GUIDELINES.md").write_text("g")
        (root / "acme-fe" / "CLAUDE.md").write_text("c")
        (root / "acme-fe" / "README.md").write_text("not a rule file")
        return root


class Storage(Isolated):
    def test_kept_beside_config_and_oldest_first(self):
        self.assertEqual(PJ.load_all(), [])
        self.assertIsNone(PJ.first())
        a = PJ.save({"name": "Alpha", "folder": "/x/a", "created": 100})
        b = PJ.save({"name": "Beta", "folder": "/x/b", "created": 50})
        self.assertTrue((self.tmp / "cfg" / "projects.json").is_file())
        self.assertEqual([p["name"] for p in PJ.load_all()], ["Beta", "Alpha"])
        self.assertEqual(PJ.first()["id"], b["id"])
        a2 = PJ.save(dict(a, name="Alpha 2"))
        self.assertEqual(a2["id"], a["id"])
        self.assertEqual(len(PJ.load_all()), 2)
        PJ.delete(b["id"])
        self.assertEqual([p["name"] for p in PJ.load_all()], ["Alpha 2"])

    def test_cleaning(self):
        p = PJ.clean({"id": "x", "folder": "/a/b", "layout": "weird", "repos": [
            {"path": "/a/b/r", "role": "nope"}, {"name": "bad"}],
            "instruction_files": ["./AGENTS.md", "agents.md", "../etc/passwd", "a\\\\b.md", "c//d.md", 3],
            "defaults": {"model": " m ", "do_merge": "yes", "dry_run": True, "junk": 1}})
        self.assertEqual(p["name"], "b")
        self.assertEqual(p["layout"], PJ.LAYOUT_SINGLE)
        self.assertEqual(p["repos"], [{"name": "r", "path": "/a/b/r", "role": "repo"}])
        self.assertEqual(p["instruction_files"], ["AGENTS.md", "a/b.md", "c/d.md"])
        self.assertEqual(p["defaults"], {"model": "m", "dry_run": True})
        self.assertIsNone(PJ.clean({"name": "no id"}))

    def test_unreadable_file_is_no_projects(self):
        (self.tmp / "cfg").mkdir()
        (self.tmp / "cfg" / "projects.json").write_text("{not json")
        self.assertEqual(PJ.load_all(), [])

    def test_last_shown(self):
        a = PJ.save({"name": "A", "folder": "/a", "created": 1})
        b = PJ.save({"name": "B", "folder": "/b", "created": 2})
        self.assertEqual(PJ.last_shown()["id"], a["id"])
        PJ.set_last_shown(b["id"])
        self.assertEqual(PJ.last_shown()["id"], b["id"])
        PJ.delete(b["id"])
        self.assertEqual(PJ.last_shown()["id"], a["id"])


class Detection(Isolated):
    def test_multi_repo(self):
        root = self.multi()
        found = PJ.detect(str(root))
        self.assertEqual(found["problem"], "")
        self.assertEqual(found["layout"], PJ.LAYOUT_MULTI)
        self.assertEqual({r["name"]: r["role"] for r in found["repos"]},
                         {"acme-be": "BE", "acme-fe": "FE"})
        self.assertEqual(found["instruction_files"],
                         ["acme-be/AGENTS.md", "acme-be/docs/CODING_GUIDELINES.md",
                          "acme-fe/CLAUDE.md"])

    def test_mono_repo(self):
        root = self.tmp / "mono"
        git_init(root)
        (root / "PROJECT.md").write_text("p")
        found = PJ.detect(str(root))
        self.assertEqual(found["layout"], PJ.LAYOUT_SINGLE)
        self.assertEqual([r["name"] for r in found["repos"]], ["mono"])
        self.assertEqual(found["instruction_files"], ["PROJECT.md"])
        # A folder holding one clone is a mono-repo too.
        outer = self.tmp / "outer"
        git_init(outer / "only")
        self.assertEqual([r["name"] for r in PJ.detect(str(outer))["repos"]], ["only"])

    def test_problems(self):
        self.assertTrue(PJ.detect("")["problem"])
        empty = self.tmp / "empty"
        empty.mkdir()
        self.assertEqual(PJ.detect(str(empty))["problem"], "No git clone in that folder.")


class Membership(Isolated):
    def setUp(self):
        super().setUp()
        self.root = self.multi()
        found = PJ.detect(str(self.root))
        self.first = PJ.save({"name": "Old", "folder": str(self.tmp / "old"), "created": 1,
                              "instruction_files": ["AGENTS.md"]})
        self.acme = PJ.save({"name": "Acme", "folder": str(self.root), "created": 2,
                             "layout": found["layout"], "repos": found["repos"],
                             "instruction_files": ["acme-be/AGENTS.md"]})

    def spec(self, **kw):
        kw.setdefault("pr_id", "1")
        return J.JobSpec(project_dir=str(self.root), repo_name="acme-be",
                         local_repo=str(self.root / "acme-be"), **kw)

    def test_a_job_with_no_project_is_the_first_projects(self):
        self.assertEqual(PJ.owner_of(self.spec())["id"], self.first["id"])
        self.assertEqual(PJ.owner_of(self.spec(project_id="gone"))["id"], self.first["id"])
        self.assertEqual(PJ.owner_of(self.spec(project_id=self.acme["id"]))["id"],
                         self.acme["id"])

    def test_a_new_job_goes_where_its_repository_is(self):
        self.assertEqual(PJ.for_repo(str(self.root / "acme-fe"))["id"], self.acme["id"])
        self.assertIsNone(PJ.for_repo(str(self.tmp / "elsewhere")))
        self.assertEqual(PJ.binding(self.spec()), (self.acme["id"], ("acme-be/AGENTS.md",)))
        # ...but a Retry of an old job keeps it where the list shows it.
        self.assertEqual(PJ.binding(self.spec(), new=False)[0], self.first["id"])

    def test_manager_binds_on_create_and_refreshes_on_retry(self):
        m = J.JobManager(queue.Queue(), runner=lambda **k: {})
        m.project_for = PJ.binding
        job = m.create(self.spec())
        self.assertEqual(job.spec.project_id, self.acme["id"])
        self.assertEqual(job.spec.instruction_files, ("acme-be/AGENTS.md",))
        self.assertEqual(job.spec.pipeline_kwargs()["instruction_files"],
                         ("acme-be/AGENTS.md",))
        PJ.save(dict(self.acme, instruction_files=["acme-be/AGENTS.md", "CLAUDE.md"]))
        job.status = J.DONE
        m.retry(job.id)
        self.assertEqual(job.spec.instruction_files, ("acme-be/AGENTS.md", "CLAUDE.md"))
        # With no project resolver, a spec is left alone.
        plain = J.JobManager(queue.Queue(), runner=lambda **k: {})
        other = plain.create(self.spec(pr_id="2"))
        self.assertIsNone(other.spec.instruction_files)
        self.assertNotIn("instruction_files", other.spec.pipeline_kwargs())

    def test_saved_with_the_job(self):
        spec = self.spec(project_id="p1", instruction_files=("a/AGENTS.md",))
        back = JS.spec_from_dict(JS.spec_to_dict(spec))
        self.assertEqual((back.project_id, back.instruction_files), ("p1", ("a/AGENTS.md",)))
        old = JS.spec_from_dict(JS.spec_to_dict(self.spec()))
        self.assertEqual((old.project_id, old.instruction_files), ("", None))
        doc = DR.DocJobSpec(project_dir=str(self.root), targets=(DR.DocTarget(
            role="BE", repo_name="acme-be", local_repo=str(self.root / "acme-be"),
            branch="main", files=("a.md",)),), project_id="p2", instruction_files=["X.md"])
        back = JS.spec_from_dict(JS.spec_to_dict(doc))
        self.assertEqual((back.project_id, back.instruction_files), ("p2", ("X.md",)))
        self.assertEqual(doc.pipeline_kwargs()["instruction_files"], ("X.md",))

    def test_command_line_jobs_use_their_repositorys_project(self):
        import prism_cli as CLI
        spec = CLI.with_project(self.spec())
        self.assertEqual(spec.instruction_files, ("acme-be/AGENTS.md",))
        outside = J.JobSpec(project_dir="/nowhere", repo_name="r", pr_id="1",
                            local_repo="/nowhere/r")
        self.assertIsNone(CLI.with_project(outside).instruction_files)


class Rules(Isolated):
    def test_entries_for_each_repository(self):
        files = ["api/AGENTS.md", "web/docs/G.md", "CLAUDE.md", "*guide*.md"]
        root = str(self.tmp)
        self.assertEqual(PR.entries_for_repo(files, root, str(self.tmp / "api")),
                         ["AGENTS.md", "CLAUDE.md", "*guide*.md"])
        self.assertEqual(PR.entries_for_repo(files, root, str(self.tmp / "web")),
                         ["docs/G.md", "CLAUDE.md", "*guide*.md"])
        # A mono-repo: the project folder is the repository.
        self.assertEqual(PR.entries_for_repo(["docs/G.md"], root, root), ["docs/G.md"])
        # A clone outside the project folder gets the file names.
        self.assertEqual(PR.entries_for_repo(["api/AGENTS.md"], root, "/else/r"),
                         ["AGENTS.md"])
        self.assertIsNone(PR.entries_for_repo(None, root, root))

    def test_document_reviews_choose_per_repository(self):
        root = self.multi()
        repos = [("Backend", str(root / "acme-be")), ("Frontend", str(root / "acme-fe"))]
        block = PR.doc_block(repos, selected={"Backend": ["docs/CODING_GUIDELINES.md"],
                                              "Frontend": None})
        self.assertIn("CODING_GUIDELINES.md", block)
        self.assertNotIn("CLAUDE.md", block)
        self.assertNotIn("Use GSIs", block)

    def test_threaded_to_the_prompts(self):
        for fn in (O.full_pipeline, O._run_pipeline, O.run_opencode_review,
                   DR._pipeline, DR._run_docs, DR.build_prompt):
            self.assertIn("instruction_files", inspect.signature(fn).parameters, fn.__name__)
        src = inspect.getsource(O.run_opencode_review)
        self.assertIn("entries_for_repo(instruction_files, project_dir, local_repo)", src)
        self.assertIn("selected=chosen", src)


class Screens(Isolated):
    def test_projects_ui(self):
        try:
            import tkinter as tk
            tk.Tk().destroy()
        except Exception:  # noqa: BLE001
            self.skipTest("no display")
        import app as A
        root = self.multi()
        C.set_username("Test")
        app = A.App()
        try:
            app.withdraw()
            app.update()
            self.assertIsNone(app.current_project)
            # A job from before projects.
            old = app.manager.create(J.JobSpec(project_dir="/old", repo_name="r", pr_id="9",
                                               local_repo=""))
            app.show_projects()
            app.update()
            self.assertIs(app.screen, app.projects_screen)
            app.show_new_project()
            app.pf_folder_var.set(str(root))
            app._detect_project_now()
            deadline = time.time() + 10
            while time.time() < deadline and not (
                    (app._pf_detected or {}).get("repos") and app._pf_detect_job is None):
                app.update()
                time.sleep(0.05)
            self.assertEqual(app.pf_name_var.get(), "acme")
            self.assertEqual((app.pf_be.get(), app.pf_fe.get()), ("acme-be", "acme-fe"))
            self.assertIn("acme-fe/CLAUDE.md", app._pf_file_vars)
            app._pf_file_vars["acme-fe/CLAUDE.md"].set(False)
            app.pf_flags["do_merge"].set(False)
            with mock.patch.object(A, "show_info"):
                app._save_project()
            app.update()
            [project] = PJ.load_all()
            self.assertEqual(project["instruction_files"],
                             ["acme-be/AGENTS.md", "acme-be/docs/CODING_GUIDELINES.md"])
            self.assertIs(app.screen, app.jobs_screen)
            self.assertEqual(app.current_project["id"], project["id"])
            # The job from before projects is listed in the first project.
            self.assertTrue(app._in_current_project(old))
            # A new job starts from the project's set-up.
            app.show_new()
            app.update()
            self.assertEqual(app.proj_var.get(), str(root))
            self.assertEqual(app.mode, "multi")
            self.assertFalse(app.mrg_var.get())
            self.assertIn("acme", app.new_project_lb.cget("text"))
            self.assertEqual(app.doc_form.cards["FE"]["picker"].get(), "acme-fe")
            spec = app.doc_form.build_spec()
            self.assertEqual(spec.project_id, project["id"])
            # A second project: its list holds only its own jobs.
            other = PJ.save({"name": "Other", "folder": str(self.tmp), "created": time.time()})
            app._reload_projects()
            app.open_project(other["id"])
            app.update()
            self.assertFalse(app._in_current_project(old))
            self.assertNotIn(app.rows[old.id], app.jobs_list.inner.pack_slaves())
        finally:
            app._on_close = lambda: None
            app.destroy()

    def test_start_up_puts_little_on_screen(self):
        """The window is built hidden and shown once; Settings and the project page are
        built when first opened; a scrolling list's content is not mapped before its
        list is on screen (Tk maps a canvas's embedded window even when hidden)."""
        init = APP[APP.index("    def __init__(self):\n        super().__init__(className=\"prism\")"):]
        init = init[:init.index("    def _on_window_back")]
        self.assertLess(init.index("self.withdraw()"), init.index("self._build()"))
        self.assertLess(init.index("self._build()"), init.index("self.deiconify()"))
        build = APP[APP.index("    def _build(self):"):APP.index("    def _build_jobs_screen")]
        self.assertNotIn("_build_settings_screen(", build)
        self.assertNotIn("_build_project_form_screen(", build)
        self.assertIn('state="hidden"', APP[APP.index("class ScrollFrame"):
                                           APP.index("class ProjectRow")])

    def test_settings_no_longer_lists_files(self):
        src = APP[APP.index("    def _build_instructions_card"):]
        src = src[:src.index("    def _manual_wheel")]
        self.assertIn("self.show_projects", src)
        self.assertNotIn("set_instruction_files", src)


if __name__ == "__main__":
    unittest.main()
