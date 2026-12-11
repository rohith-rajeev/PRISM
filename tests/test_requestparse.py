"""Free-text review requests (requestparse.py): people do not keep to the template.

No network, no AI: a pattern-based reader. What matters is that it finds what the words
carry, never invents a repository / branch / number they do not, says plainly what is
missing, is fast, and that whatever it returns passes PRISM's own strict checks.
"""
import json
import sys
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import requestparse as R  # noqa: E402
import reviewqueue as RQ  # noqa: E402

NOW = 1_800_000_000
GDOC = "https://docs.google.com/document/d/1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789/edit?tab=t.0"


def pr(text):
    r = R.interpret(text)
    return r, {(p["target"], p["pr_id"]) for p in r.pull_requests}


def docs(text):
    r = R.interpret(text)
    return r, {d["target"]: (d["branch"], tuple(d["files"])) for d in r.documents}


class PullRequests(unittest.TestCase):
    def check(self, text, want):
        r, got = pr(text)
        self.assertEqual(r.kind, "pr", text)
        self.assertEqual(got, want, text)
        self.assertEqual(r.problems, [], text)

    def test_the_ways_people_write_it(self):
        for text, want in [
            ("@PRISM hey can you review PR 214 for backend please", {("BE", "214")}),
            ("PR review BE 214, FE 88", {("BE", "214"), ("FE", "88")}),
            ("review 214 in BE and 88 in FE", {("BE", "214"), ("FE", "88")}),
            ("<users/123> pls review the frontend PR #88 and backend one 214",
             {("FE", "88"), ("BE", "214")}),
            ("backend pr is 214", {("BE", "214")}),
            ("PR 12 for BE and PR 13 for FE", {("BE", "12"), ("FE", "13")}),
            ("BE: 12\nFE: 13", {("BE", "12"), ("FE", "13")}),
            ("- BE: #214\n- FE: !88", {("BE", "214"), ("FE", "88")}),
            ("front-end PR 7 please", {("FE", "7")}),
            ("Backend MR !57", {("BE", "57")}),
            ("bakend PR 214", {("BE", "214")}),
            ("PRs 12 and 13 for BE and FE", {("BE", "12"), ("FE", "13")}),
            ("hi team, PR 9 (BE) is ready", {("BE", "9")}),
        ]:
            self.check(text, want)

    def test_links_carry_the_number_and_the_repository(self):
        self.check("check https://us-east-1.console.aws.amazon.com/codesuite/codecommit/"
                   "repositories/Acme-LPMS-BE/pull-requests/321/details?region=us-east-1",
                   {("BE", "321")})
        self.check("review https://gitlab.example.com/acme/web-frontend/-/merge_requests/57",
                   {("FE", "57")})

    def test_a_number_without_a_repository_is_asked_about_not_guessed(self):
        for text in ("pull request 99 please", "pls look at !214", "review PR 5"):
            r, got = pr(text)
            self.assertEqual(got, set(), text)
            self.assertTrue(any("which repository" in p for p in r.problems), text)

    def test_two_different_pull_requests_for_one_repository_are_refused(self):
        r, _ = pr("BE 12 and also BE 13")
        self.assertTrue(r.problems)


class Documents(unittest.TestCase):
    def test_a_sentence(self):
        r, got = docs("need doc review of docs/login.md and docs/api.md on feature/login in BE")
        self.assertEqual(r.kind, "doc")
        self.assertEqual(got, {"BE": ("feature/login", ("docs/login.md", "docs/api.md"))})
        self.assertEqual(r.problems, [])

    def test_branch_word_and_other_orders(self):
        _, got = docs("Please review login.md in the BE repo, branch feature/login-v2")
        self.assertEqual(got, {"BE": ("feature/login-v2", ("login.md",))})
        _, got = docs("review docs/spec.md on develop for frontend")
        self.assertEqual(got, {"FE": ("develop", ("docs/spec.md",))})
        _, got = docs("the feature/x branch has docs/a.md in backend")
        self.assertEqual(got, {"BE": ("feature/x", ("docs/a.md",))})

    def test_the_template_shape_still_reads(self):
        text = ("doc review\nBE:\n- Branch: feature/login\n- Docs: docs/a.md, docs/b.md\n"
                "FE:\n- Branch: develop\n- Docs: screens.md")
        r, got = docs(text)
        self.assertEqual(got, {"BE": ("feature/login", ("docs/a.md", "docs/b.md")),
                               "FE": ("develop", ("screens.md",))})

    def test_both_repositories_in_one_line(self):
        r, got = docs("review docs/a.md (BE) and docs/b.md (FE) on branch feature/shared")
        self.assertEqual(got, {"BE": ("feature/shared", ("docs/a.md",)),
                               "FE": ("feature/shared", ("docs/b.md",))})

    def test_jira_and_google_docs_are_found_anywhere(self):
        r = R.interpret(f"review docs/design.md on develop in BE against LPMS-123 and {GDOC}")
        self.assertEqual(r.jira, ["LPMS-123"])
        self.assertEqual(r.google_docs, [GDOC])
        self.assertEqual(R.interpret("docs/a.md develop BE UTF-8 SHA-256 ISO-8601").jira, [])

    def test_what_is_missing_is_named(self):
        r = R.interpret("review docs/a.md on develop")
        self.assertTrue(any("which repository" in p for p in r.problems), r.problems)
        r = R.interpret("review docs/a.md in BE")
        self.assertTrue(any("which branch" in p for p in r.problems), r.problems)
        r = R.interpret("doc review of the BE spec on feature/x")
        self.assertTrue(any("could not find the documents" in p for p in r.problems), r.problems)

    def test_a_branch_is_never_made_up(self):
        r, got = docs("review docs/a.md in BE")
        self.assertEqual(got, {})
        self.assertFalse(r.ok)


class Honesty(unittest.TestCase):
    def test_chatter_is_not_a_request(self):
        for text in ("hello", "this should be fixed and fe is broken", "thanks!", "", None,
                     "review my docs please"):
            r = R.interpret(text)
            self.assertFalse(r.ok, text)
            self.assertTrue(r.problems, text)

    def test_ordinary_words_are_not_repositories(self):
        for text in ("it should be 5 days", "fe is slow, be careful with that", "we will be there"):
            self.assertFalse(R.interpret(text).ok, text)

    def test_never_raises(self):
        for junk in ("\x00" * 50, "BE:" * 3000, "#" * 500, "PR " + "9" * 400, "\n" * 100,
                     "<users/1>", "docs/" + "a/" * 400 + "x.md branch"):
            R.interpret(junk)

    def test_it_is_fast(self):
        text = "please review PR 214 for backend and 88 in the frontend " * 20
        start = time.perf_counter()
        for _ in range(50):
            R.interpret(text)
        self.assertLess((time.perf_counter() - start) / 50, 0.05)


class PrismChecksTheResult(unittest.TestCase):
    """Whatever is read from words must pass the same strict validation every PRISM applies."""

    def payload(self, text):
        r = R.interpret(text)
        self.assertTrue(r.ok, (text, r.problems))
        body = {"request_id": "r-1", "issued_at": NOW, "expires_at": NOW + 3600,
                "requested_by": "Alex", "owner": "Alex"}
        if r.kind == "pr":
            body.update(type="pr-review", pull_requests=r.pull_requests)
        else:
            body.update(type="doc-review", documents=r.documents, jira_ids=r.jira,
                        google_docs=r.google_docs)
        return RQ.parse_payload(json.loads(json.dumps(body)), now=NOW + 5)

    def test_corpus(self):
        for text in ("review 214 in BE and 88 in FE",
                     "pls check backend PR #7",
                     "need doc review of docs/login.md and docs/api.md on feature/login in BE",
                     "review docs/a.md (BE) and docs/b.md (FE) on branch feature/shared",
                     f"review docs/design.md on develop in BE against LPMS-123 and {GDOC}"):
            self.payload(text)


if __name__ == "__main__":
    unittest.main()
