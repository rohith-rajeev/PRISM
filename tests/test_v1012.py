"""v10.1.2: Retry asks how to run the job again - the model, the steps (the New-job
form's checkboxes) and, for a document review, the reviewer roles. E.g. a review whose
findings a person accepts, retried with the review and the description update off: it
then only syncs and merges."""
import os
import queue
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import config as C  # noqa: E402
import docreview as D  # noqa: E402
import jobs as J  # noqa: E402
from test_cli import Isolated  # noqa: E402
from test_v70 import _display  # noqa: E402

APP = (ROOT / "app.py").read_text(encoding="utf-8")


def pr_spec(**kw):
    return J.JobSpec(project_dir="/tmp/p", repo_name="acme-be", pr_id="7", **kw)


def doc_spec(**kw):
    return D.DocJobSpec(project_dir="/tmp/p", targets=(
        D.DocTarget("repo", "r", "/tmp/p", "main", ("docs/a.md",)),), persona="ba",
        owner="Priya", **kw)


class Manager(unittest.TestCase):
    def setUp(self):
        self.m = J.JobManager(queue.Queue())
        self.m.pump = lambda: []

    def done(self, spec):
        job = self.m.create(spec)
        job.status = J.DONE
        return job

    def test_accepting_findings_retries_without_review_and_description(self):
        job = self.done(pr_spec())
        first = job.job_id
        self.m.retry(job.id, options={"do_review": False, "do_update_desc": False})
        self.assertFalse(job.spec.do_review)
        self.assertFalse(job.spec.do_update_desc)
        self.assertTrue(job.spec.do_merge and job.spec.do_sync)
        self.assertEqual(job.status, J.QUEUED)
        self.assertEqual(job.job_id, first)                 # same job, same ID
        kw = job.spec.pipeline_kwargs()
        self.assertFalse(kw["do_review"])
        self.assertTrue(kw["do_merge"])

    def test_no_description_without_a_review(self):
        job = self.done(pr_spec())
        self.m.retry(job.id, options={"do_review": False})
        self.assertFalse(job.spec.do_update_desc)

    def test_no_push_without_a_commit(self):
        job = self.done(doc_spec())
        self.m.retry(job.id, options={"do_commit": False})
        self.assertFalse(job.spec.do_commit)
        self.assertFalse(job.spec.do_push)

    def test_steps_can_be_turned_back_on(self):
        job = self.done(pr_spec(do_review=False, do_update_desc=False, do_merge=False))
        self.m.retry(job.id, options={"do_review": True, "do_update_desc": True,
                                      "do_merge": True})
        self.assertTrue(job.spec.do_review and job.spec.do_update_desc and job.spec.do_merge)

    def test_a_step_the_job_does_not_have_is_refused_and_nothing_changes(self):
        job = self.done(pr_spec())
        with self.assertRaises(ValueError):
            self.m.retry(job.id, options={"do_push": False})
        self.assertEqual(job.status, J.DONE)
        self.assertTrue(job.spec.do_review)
        doc = self.done(doc_spec())
        with self.assertRaises(ValueError):
            self.m.retry(doc.id, options={"do_merge": False})

    def test_no_options_keeps_the_spec(self):
        job = self.done(pr_spec(do_sync=False))
        before = job.spec
        self.m.retry(job.id, options={})
        self.assertEqual(job.spec.do_sync, before.do_sync)
        self.assertEqual(J.JobManager.retry_options(before, {"do_sync": False}), before)

    def test_the_choice_is_saved_with_the_job(self):
        import jobstore as JS
        job = self.done(pr_spec())
        self.m.retry(job.id, options={"do_review": False})
        back = JS.spec_from_dict(JS.spec_to_dict(job.spec))
        self.assertFalse(back.do_review)


class Wiring(unittest.TestCase):
    def test_retry_goes_through_the_pop_up(self):
        body = APP[APP.index("    def _retry_job(self, job_id):"):]
        body = body[:body.index("    def _ask_retry(")]
        self.assertIn("self._ask_retry(job, model, persona)", body)
        self.assertIn('options=chosen["options"]', body)
        self.assertIn("if chosen is None:", body)

    def test_both_retry_buttons_use_it(self):
        self.assertIn("on_retry=self._retry_job", APP)
        self.assertIn("self.stop_btn.set_command(self._retry_current_job)", APP)


@unittest.skipUnless(_display(), "needs a display")
class Dialog(Isolated):
    def setUp(self):
        super().setUp()
        C.set_username("Tester")
        import app as A
        self.A = A
        for target, value in ((A, "list_available_models"), ):
            p = mock.patch.object(target, value, lambda *a, **k: [])
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(J.JobManager, "pump", lambda self: [])
        p.start()
        self.addCleanup(p.stop)
        self.app = A.App()
        self.addCleanup(self.app.destroy)
        self.app.update()

    def settle(self):
        for _ in range(3):
            time.sleep(0.1)
            self.app.update()

    def dialog(self, job, **kw):
        d = self.A.RetryDialog(self.app, job, ["opencode/a", "opencode/b"], wait=False, **kw)
        self.addCleanup(d._close)
        self.settle()
        return d

    def test_starts_on_the_job_and_applies_the_form_rules(self):
        job = self.app.manager.create(pr_spec(model="opencode/a"))
        job.status = J.DONE
        d = self.dialog(job, model="opencode/a")
        self.assertEqual(d.model_picker.get(), "opencode/a")
        self.assertEqual([k for k, v in d.vars.items() if v.get()],
                         ["do_review", "do_update_desc", "do_sync", "do_merge"])
        self.assertEqual(d.role_btns, {})               # a pull request has no roles
        d.rows["do_review"].toggle()
        self.assertFalse(d.rows["do_update_desc"]._enabled)
        self.assertIn("merges, as if approved", d.note.cget("text"))
        got = d.choices()
        self.assertFalse(got["options"]["do_review"])
        self.assertFalse(got["options"]["do_update_desc"])
        self.assertTrue(got["options"]["do_merge"])

    def test_document_review_offers_roles_and_its_own_steps(self):
        job = self.app.manager.create(doc_spec())
        job.status = J.DONE
        d = self.dialog(job)
        self.assertEqual(set(d.vars), {"do_commit", "do_push", "dry_run"})
        self.assertEqual(set(d.role_btns), {"ba", "architect", "qa"})
        d._toggle_role("qa")
        d.rows["do_commit"].toggle()
        self.assertFalse(d.rows["do_push"]._enabled)
        got = d.choices()
        self.assertEqual(got["persona"], D.persona_of({"ba", "qa"}))
        self.assertFalse(got["options"]["do_push"])

    def test_retry_from_the_job_page_uses_the_choices(self):
        app = self.app
        job = app.manager.create(pr_spec())
        job.status = J.DONE
        app.show_detail(job.id)
        self.settle()
        seen = {}

        def answer(j, model, persona):
            seen["job"] = j
            return {"model": "", "persona": None,
                    "options": {"do_review": False, "do_update_desc": False}}
        app._ask_retry = answer
        app._retry_current_job()
        self.assertIs(seen["job"], job)
        self.assertFalse(job.spec.do_review)
        self.assertEqual(job.status, J.QUEUED)

    def test_closing_drops_its_variables(self):
        job = self.app.manager.create(pr_spec())
        job.status = J.DONE
        d = self.dialog(job)
        d._cancel()
        self.app.update()
        self.assertIsNone(d.result)
        self.assertFalse(d.winfo_exists())
        self.assertEqual((d.vars, d.rows), ({}, {}))

    def test_cancel_leaves_the_job_alone(self):
        app = self.app
        job = app.manager.create(pr_spec())
        job.status = J.DONE
        app._ask_retry = lambda *a: None
        app._retry_job(job.id)
        self.assertEqual(job.status, J.DONE)
        self.assertTrue(job.spec.do_review)


if __name__ == "__main__":
    unittest.main()
