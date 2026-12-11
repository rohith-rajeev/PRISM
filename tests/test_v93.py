"""v9.3: scrutiny levels for document reviews, the running model in the conversation, and
"last run" times on jobs."""
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("PRISM_DESKTOP_NOTIFY", "0")
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import cli_jobs as CJ  # noqa: E402
import docreview as DR  # noqa: E402
import jobs as J  # noqa: E402
import orchestrator as O  # noqa: E402
import reviewqueue as RQ  # noqa: E402


def target():
    return DR.DocTarget(role="BE", repo_name="r", local_repo="/x", branch="b", files=("a.md",))


def brief(persona, scrutiny):
    return DR.build_prompt(target(), "a.md", "/x/a.md", None, [], False, [], None, [], "", "",
                           1, persona=persona, scrutiny=scrutiny)


class Scrutiny(unittest.TestCase):
    def test_default_is_medium_for_every_role(self):
        self.assertEqual(DR.normalise_scrutiny(""), "")
        self.assertEqual(DR.normalise_scrutiny(None), "")
        self.assertEqual(DR.normalise_scrutiny("medium"), "")
        for role in DR.COMPREHENSIVE_ORDER:
            self.assertEqual(DR.scrutiny_of("", role), "medium")

    def test_each_role_has_its_own_level(self):
        text = DR.normalise_scrutiny({"ba": "DEEP", "qa": "shallow"})
        self.assertEqual(text, "ba=deep,architect=medium,qa=shallow")
        self.assertEqual([DR.scrutiny_of(text, r) for r in DR.COMPREHENSIVE_ORDER],
                         ["deep", "medium", "shallow"])
        self.assertEqual(DR.normalise_scrutiny("ba=deep, qa=shallow"), text)
        self.assertEqual(DR.normalise_scrutiny("deep"), "ba=deep,architect=deep,qa=deep")
        self.assertEqual(DR.normalise_scrutiny(text), text, "stable")

    def test_unrecognised_level_is_medium_unless_typed_by_a_person(self):
        self.assertEqual(DR.normalise_scrutiny("ba=extreme"), "")
        self.assertEqual(DR.scrutiny_of("ba=bogus", "ba"), "medium")
        with self.assertRaises(ValueError):
            DR.normalise_scrutiny("ba=extreme", strict=True)
        with self.assertRaises(ValueError):
            DR.normalise_scrutiny("pm=deep", strict=True)

    def test_the_brief_carries_only_its_own_level(self):
        text = DR.normalise_scrutiny("ba=deep,architect=shallow")
        ba, arch, qa = (brief(r, text) for r in DR.COMPREHENSIVE_ORDER)
        self.assertIn("SCRUTINY LEVEL: DEEP", ba)
        self.assertNotIn("SHALLOW", ba)
        self.assertIn("SCRUTINY LEVEL: SHALLOW", arch)
        self.assertNotIn("SCRUTINY LEVEL: DEEP", arch)
        self.assertIn("SCRUTINY LEVEL: MEDIUM", qa, "a role left out is Medium")

    def test_levels_never_relax_the_non_negotiables_in_the_agent(self):
        agent = (ROOT / "agents" / "doc-reviewer.md").read_text(encoding="utf-8")
        for needle in ("Non-negotiables are identical at every level", "Never raise, at any level",
                       "Fails against", "DEEP only"):
            self.assertIn(needle, agent)

    def test_spec_label_and_round_trip(self):
        spec = DR.DocJobSpec(project_dir="/x", targets=(target(),), owner="Priya",
                             persona="ba+qa", scrutiny="ba=deep,qa=shallow")
        self.assertIn("Business Analyst Deep", spec.summary_bits())
        self.assertEqual(spec.pipeline_kwargs()["scrutiny"], spec.scrutiny)
        back = CJ.spec_from_dict(json.loads(json.dumps(CJ.spec_to_dict(spec))))
        self.assertEqual(back.scrutiny, spec.scrutiny)
        old = CJ.spec_to_dict(spec)
        old.pop("scrutiny")
        self.assertEqual(CJ.spec_from_dict(old).scrutiny, "", "an older record is Medium")
        plain = DR.DocJobSpec(project_dir="", targets=(target(),), owner="Priya")
        self.assertNotIn("scrutiny", plain.summary_bits())

    def test_queue_request_can_carry_a_scrutiny(self):
        base = {"request_id": "r-1", "type": "doc-review", "issued_at": 1_800_000_000,
                "expires_at": 1_800_086_400, "requested_by": "Alex",
                "documents": [{"target": "BE", "branch": "dev", "files": ["a.md"]}]}
        now = 1_800_000_010
        self.assertEqual(RQ.parse_payload(dict(base), now=now).scrutiny, "")
        req = RQ.parse_payload(dict(base, scrutiny={"architect": "deep"}), now=now)
        self.assertEqual(DR.scrutiny_of(req.scrutiny, "architect"), "deep")
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.parse_payload(dict(base, scrutiny="ba=wild"), now=now)
        self.assertTrue(cm.exception.final)

    def test_pull_request_prompts_have_no_scrutiny(self):
        for path in ("agents/pr-reviewer.md",):
            self.assertNotIn("SCRUTINY", (ROOT / path).read_text(encoding="utf-8").upper())


class RunningModel(unittest.TestCase):
    def db(self, rows):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name) / "engine.db"
        conn = sqlite3.connect(path)
        conn.execute("CREATE TABLE message (id TEXT, session_id TEXT, time_created INT, "
                     "time_updated INT, data TEXT)")
        for i, (sid, data) in enumerate(rows):
            conn.execute("INSERT INTO message VALUES (?,?,?,?,?)",
                         (str(i), sid, i, i, json.dumps(data)))
        conn.commit()
        conn.close()
        return str(path)

    def test_names_the_model_actually_running(self):
        db = self.db([("s1", {"role": "user"}),
                      ("s1", {"role": "assistant", "providerID": "github-copilot",
                              "modelID": "claude-sonnet-5.5"}),
                      ("s2", {"role": "assistant", "providerID": "x", "modelID": "other"})])
        self.assertEqual(O._session_model(db, "s1"), "github-copilot/claude-sonnet-5.5")

    def test_none_until_there_is_an_answer(self):
        db = self.db([("s1", {"role": "user"})])
        self.assertIsNone(O._session_model(db, "s1"))
        self.assertIsNone(O._session_model(db, "missing"))
        self.assertIsNone(O._session_model("/nonexistent.db", "s1"))
        self.assertIsNone(O._session_model(None, "s1"))

    def test_it_stays_out_of_the_chat_cards(self):
        import notifier
        self.assertNotIn("Model running", Path(notifier.__file__).read_text(encoding="utf-8"))


class LastRun(unittest.TestCase):
    NOW = 1_800_000_000

    def ago(self, seconds):
        return J.time_ago(self.NOW - seconds, self.NOW)

    def test_words(self):
        self.assertEqual(self.ago(5), "just now")
        self.assertEqual(self.ago(60), "1 min ago")
        self.assertEqual(self.ago(27 * 60), "27 mins ago")
        self.assertEqual(self.ago(3 * 3600), "3 hrs ago")
        self.assertEqual(self.ago(86400), "1 day ago")
        self.assertEqual(self.ago(2 * 86400), "2 days ago")
        self.assertEqual(self.ago(7 * 86400), "1 week ago")
        self.assertEqual(self.ago(15 * 86400), "2 weeks ago")
        self.assertEqual(self.ago(90 * 86400), "3 months ago")
        self.assertEqual(self.ago(800 * 86400), "2 years ago")
        self.assertEqual(J.time_ago(None), "")
        self.assertEqual(J.time_ago(self.NOW + 500, self.NOW), "just now", "clock skew")

    def make(self):
        import queue
        mgr = J.JobManager(queue.Queue(), max_parallel=0)
        spec = DR.DocJobSpec(project_dir="", targets=(target(),), owner="Priya")
        return mgr, mgr.create(spec)

    def test_a_job_shows_when_it_last_ran_and_a_retry_resets_it(self):
        mgr, job = self.make()
        job.last_run = self.NOW - 3 * 60
        self.assertEqual(job.executed_ago(self.NOW), "started 3 mins ago")
        job.status, job.finished = J.DONE, self.NOW - 2 * 86400
        self.assertEqual(job.executed_ago(self.NOW), "2 days ago")
        mgr.retry(job.id)
        self.assertGreater(job.last_run, self.NOW - 100 * 86400)
        self.assertGreaterEqual(job.last_run, job.created)
        self.assertTrue(job.executed_ago().startswith("started "))

    def test_it_survives_a_restart(self):
        import jobstore
        _mgr, job = self.make()
        job.last_run = 1_700_000_000.0
        rec = json.loads(json.dumps(jobstore.record_of(job)))
        fresh = self.make()[1]
        jobstore.apply_record(fresh, rec)
        self.assertEqual(fresh.last_run, 1_700_000_000.0)
        rec.pop("last_run")
        jobstore.apply_record(fresh, rec)
        self.assertEqual(fresh.last_run, fresh.created, "an older record falls back")


if __name__ == "__main__":
    unittest.main()
