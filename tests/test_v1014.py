"""v10.1.4: an incremental review checks the earlier comments against the Jira
tickets and Google Docs as they are now, not as the last review read them."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import docreview as D  # noqa: E402
import jiraread as JIRA  # noqa: E402
import gdocs as GDOCS  # noqa: E402
import test_docreview as TD  # noqa: E402

TICKET_V1 = "# ABC-1: Login\n\n## Description\n\nSessions last 30 minutes.\n"
TICKET_V2 = "# ABC-1: Login\n\n## Description\n\nSessions last 8 hours.\n"


class Snapshots(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        p = mock.patch.object(D, "snapshot_dir", lambda: self.dir / "snaps")
        p.start()
        self.addCleanup(p.stop)

    def write(self, name, text):
        path = self.dir / name
        path.write_text(text, encoding="utf-8")
        return path

    def test_the_time_it_was_read_is_not_a_change(self):
        a = "# Google Doc: R\n\n- **Revision:** 7\n- **Read:** 2026-12-01 10:00 UTC\n\nText\n"
        b = a.replace("2026-12-01 10:00", "2026-12-15 09:30")
        self.assertEqual(D.fingerprint(a), D.fingerprint(b))
        self.assertNotEqual(D.fingerprint(a), D.fingerprint(a.replace("Text", "Other")))

    def test_each_read_is_kept_by_fingerprint(self):
        got = D.remember_sources([self.write("jira-ABC-1.md", TICKET_V1)])
        self.assertEqual(list(got), ["jira-ABC-1.md"])
        self.assertEqual(D.recall_source(got["jira-ABC-1.md"]), TICKET_V1)
        self.assertIsNone(D.recall_source("../../etc/passwd"))
        self.assertEqual(D.remember_sources([]), {})

    def test_old_copies_are_pruned(self):
        with mock.patch.object(D, "MAX_SNAPSHOTS", 2):
            for i in range(4):
                D.remember_sources([self.write("jira-ABC-1.md", f"v{i}\n")])
        self.assertEqual(len(list((self.dir / "snaps").glob("*.md"))), 2)

    def test_a_changed_ticket_is_shown_with_its_diff(self):
        old = D.remember_sources([self.write("jira-ABC-1.md", TICKET_V1)])
        path = self.write("jira-ABC-1.md", TICKET_V2)
        new = D.remember_sources([path])
        text = D.sources_delta(old, new, {"jira-ABC-1.md": str(path)})
        self.assertIn("Jira ABC-1 CHANGED", text)
        self.assertIn("-Sessions last 30 minutes.", text)
        self.assertIn("+Sessions last 8 hours.", text)
        self.assertIn(str(path), text)
        self.assertIn("Resolved", text)
        self.assertTrue(D._requirements_moved(text))

    def test_an_unchanged_ticket_says_so(self):
        fp = D.remember_sources([self.write("jira-ABC-1.md", TICKET_V1)])
        text = D.sources_delta(fp, fp)
        self.assertIn("unchanged", text)
        self.assertFalse(D._requirements_moved(text))

    def test_an_older_review_that_recorded_nothing_rechecks_everything(self):
        fp = D.remember_sources([self.write("gdoc-abc.md", "x\n")])
        text = D.sources_delta(None, fp)
        self.assertIn("may have changed", text)
        self.assertIn("Google Doc abc", text)
        self.assertTrue(D._requirements_moved(text))

    def test_added_and_dropped_requirements(self):
        text = D.sources_delta({"jira-ABC-1.md": "0" * 16}, {"jira-XY-2.md": "1" * 16})
        self.assertIn("added since the last review", text)
        self.assertIn("No longer given as requirements: Jira ABC-1", text)

    def test_no_live_requirements_add_nothing(self):
        self.assertEqual(D.sources_delta({"jira-A-1.md": "x"}, {}), "")


class Brief(unittest.TestCase):
    def runs(self):
        return [D.Run({"v": 1, "id": "r1", "verdict": "x"},
                      "- **[Major] DR-3** · Gap · s - contradicts ABC-1")]

    def test_the_change_goes_into_the_incremental_brief(self):
        block = D.build_previous_block(self.runs(), "", D.open_findings(self.runs()),
                                       sources="LIVE REQUIREMENTS CHANGED ...")
        self.assertIn("LIVE REQUIREMENTS CHANGED", block)
        self.assertIn("against the changed requirements", block)
        plain = D.build_previous_block(self.runs(), "", D.open_findings(self.runs()))
        self.assertIn("Review ONLY the changed text above for new problems", plain)

    def test_fresh_tickets_are_listed_even_beside_a_requirements_folder(self):
        tgt = D.DocTarget("repo", "r", "/r", "b", ("a.md",))
        files = [Path("/wt/docs/req.md"), Path("/tmp/s/jira/jira-ABC-1.md"),
                 Path("/tmp/s/gdocs/gdoc-x.md")]
        p = D.build_prompt(tgt, "a.md", "/wt/a.md", "/wt/docs", files, False, [], "/wt",
                           [], "", "PREVIOUS REVIEW ...", 4)
        self.assertIn(str(files[1]), p)
        self.assertIn(str(files[2]), p)
        self.assertNotIn("/wt/docs/req.md", p)       # the folder is still not re-listed
        self.assertIn("never rely on an earlier copy", p)


class NoCache(unittest.TestCase):
    def test_jira_asks_for_the_ticket_as_it_is_now(self):
        seen = {}

        def opener(req, timeout=None, context=None):
            seen.update({k.lower(): v for k, v in req.header_items()})
            raise OSError("offline")
        c = JIRA.JiraClient("https://x.atlassian.net", "t", "e@x", opener=opener)
        with self.assertRaises(JIRA.JiraError):
            c.issue("ABC-1")
        self.assertEqual(seen.get("cache-control"), "no-cache")

    def test_google_docs_too(self):
        src = Path(GDOCS.__file__).read_text(encoding="utf-8")
        self.assertIn('"Cache-Control": "no-cache"', src)


class Incremental(unittest.TestCase):
    """Real git, canned agent: the BA fixes the ticket, the retry sees the fix. Borrows
    the pipeline harness, not its tests."""

    restore = TD.Pipeline.restore
    fake_agent = TD.Pipeline.fake_agent
    target = TD.Pipeline.target
    run_job = TD.Pipeline.run_job
    remote_text = TD.Pipeline.remote_text

    def setUp(self):
        TD.Pipeline.setUp(self)
        p = mock.patch.object(D, "snapshot_dir", lambda: Path(self.tmp.name) / "snaps")
        p.start()
        self.addCleanup(p.stop)
        self.ticket = TICKET_V1

        def fetch(keys, dest, client=None, emit=None):
            dest = Path(dest)
            dest.mkdir(parents=True, exist_ok=True)
            path = dest / "jira-ABC-1.md"
            path.write_text(self.ticket, encoding="utf-8")
            return [path]
        p = mock.patch.object(JIRA, "fetch", fetch)
        p.start()
        self.addCleanup(p.stop)

    def test_the_ticket_fixed_after_the_review_is_checked_fresh(self):
        self.run_job(jira_ids=("ABC-1",))
        _b, runs, _a = D.split_document(self.remote_text())
        self.assertIn("jira-ABC-1.md", runs[0].meta["sources"])
        self.ticket = TICKET_V2                     # the BA updates the ticket
        self.run_job(jira_ids=("ABC-1",))           # the document itself did not change
        brief = self.calls[1]
        self.assertIn("Jira ABC-1 CHANGED", brief)
        self.assertIn("+Sessions last 8 hours.", brief)
        self.assertIn("jira-ABC-1.md", brief)
        self.assertTrue(any("changed since v1" in m for m in self.log if isinstance(m, str)))

    def test_an_unchanged_ticket_is_reported_unchanged(self):
        self.run_job(jira_ids=("ABC-1",))
        self.run_job(jira_ids=("ABC-1",))
        self.assertIn("unchanged since the last review", self.calls[1])
        self.assertNotIn("CHANGED", self.calls[1])


if __name__ == "__main__":
    unittest.main()
