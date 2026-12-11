"""v9.0: Google Docs as a requirement source - read-only, signed in as a verified email.

Offline: Google's sign-in and Docs endpoints are fakes injected as `opener`; the browser
is a function that answers the loopback redirect the way Google would.
"""
import base64
import io
import json
import os
import stat
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import chatsources as CS  # noqa: E402
import cli_jobs as CJ  # noqa: E402
import config as C  # noqa: E402
import docreview as DR  # noqa: E402
import gdocs as G  # noqa: E402
import reviewqueue as RQ  # noqa: E402
import test_docreview as TD  # noqa: E402
from test_review_queue import NOW, Home  # noqa: E402

DOC = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"
DOC2 = "1ZyXwVuTsRqPoNmLkJiHgFeDcBa9876543210"
CLIENT_ID = "123-abc.apps.googleusercontent.com"
CLIENT_FILE = json.dumps({"installed": {"client_id": CLIENT_ID, "client_secret": "shh",
                                        "redirect_uris": ["http://localhost"]}})


def id_token(**claims):
    body = dict(iss="https://accounts.google.com", aud=CLIENT_ID, email="al@team.example",
                email_verified=True)
    body.update(claims)
    part = base64.urlsafe_b64encode(json.dumps(body).encode()).decode().rstrip("=")
    return f"e30.{part}.sig"


def granted(**kw):
    out = {"access_token": "at-1", "expires_in": 3599, "refresh_token": "rt-1",
           "scope": f"openid {G.SCOPE_DOCS} https://www.googleapis.com/auth/userinfo.email",
           "id_token": id_token()}
    out.update(kw)
    return out


DOCUMENT = {
    "documentId": DOC, "title": "Checkout PRD", "revisionId": "rev-42",
    "tabs": [{"tabProperties": {"title": "Tab 1"}, "documentTab": {"body": {"content": [
        {"paragraph": {"paragraphStyle": {"namedStyleType": "HEADING_1"},
                       "elements": [{"textRun": {"content": "Payments\n"}}]}},
        {"paragraph": {"elements": [{"textRun": {"content": "Retry a failed card "}},
                                    {"textRun": {"content": "3 times",
                                                 "textStyle": {"link": {
                                                     "url": "https://x.example/r"}}}},
                                    {"textRun": {"content": ".\n"}}]}},
        {"paragraph": {"bullet": {"listId": "l"},
                       "elements": [{"textRun": {"content": "Visa\n"}}]}},
        {"paragraph": {"bullet": {"listId": "l", "nestingLevel": 1},
                       "elements": [{"textRun": {"content": "Debit only\n"}}]}},
        {"table": {"tableRows": [
            {"tableCells": [{"content": [{"paragraph": {"elements": [
                {"textRun": {"content": "Field\n"}}]}}]},
                {"content": [{"paragraph": {"elements": [
                    {"textRun": {"content": "Rule\n"}}]}}]}]},
            {"tableCells": [{"content": [{"paragraph": {"elements": [
                {"textRun": {"content": "amount\n"}}]}}]},
                {"content": [{"paragraph": {"elements": [
                    {"textRun": {"content": "> 0\n"}}]}}]}]}]}},
    ]}}}]}


class GHome(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        for mod, name, value in ((C, "CONFIG_DIR", home), (C, "CONFIG_PATH", home / "c.json"),
                                 (G, "CLIENT_PATH", home / "google-client.json"),
                                 (G, "TOKEN_PATH", home / "google-token.json"),
                                 (G, "CACHE_DIR", home / "gdocs-cache")):
            old = getattr(mod, name)
            setattr(mod, name, value)
            self.addCleanup(setattr, mod, name, old)
        self.home = home
        self.requests = []

    def opener(self, answers):
        """Google, scripted: each request takes the next answer (dict = JSON 200,
        int = that HTTP error, (int, dict) = error with a JSON body)."""
        def urlopen(req, timeout=None, context=None):
            self.requests.append(req)
            a = answers.pop(0)
            if isinstance(a, tuple):
                raise urllib.error.HTTPError(req.full_url, a[0], "x", {},
                                             io.BytesIO(json.dumps(a[1]).encode()))
            if isinstance(a, int):
                raise urllib.error.HTTPError(req.full_url, a, "x", {}, io.BytesIO(b"{}"))
            return io.BytesIO(json.dumps(a).encode())
        return urlopen

    def signed_in(self, email="al@team.example", expires=None):
        G.set_client(CLIENT_FILE)
        G.set_email(email)
        G._write_secret(G.TOKEN_PATH, {
            "email": email, "refresh_token": "rt-1", "scope": G.SCOPE_DOCS,
            "access_token": "at-1",
            "expires_at": time.time() + 3600 if expires is None else expires})


# ---- 1. which links are documents -----------------------------------------------------------
class Links(unittest.TestCase):
    def test_document_links_and_ids_in_any_form(self):
        text = (f"https://docs.google.com/document/d/{DOC}/edit?tab=t.0#heading=h.1, "
                f"<https://docs.google.com/document/u/0/d/{DOC2}/view|PRD v2 (final)> "
                f"{DOC} docs.google.com/document/d/{DOC2}")
        # v9.1: every link is kept exactly as given; what it names decides what is read.
        self.assertEqual(G.parse_ids(text), (
            f"https://docs.google.com/document/d/{DOC}/edit?tab=t.0#heading=h.1",
            f"https://docs.google.com/document/u/0/d/{DOC2}/view", DOC))
        self.assertEqual([G.split_ref(r) for r in G.parse_ids(text)],
                         [(DOC, "t.0"), (DOC2, ""), (DOC, "")])
        self.assertEqual(G.parse_ids([f"https://docs.google.com/document/d/{DOC}/"]),
                         (f"https://docs.google.com/document/d/{DOC}/",))
        self.assertEqual(G.link(DOC), f"https://docs.google.com/document/d/{DOC}/edit")
        self.assertEqual(G.link("docs.google.com/document/d/" + DOC + "/edit?tab=t.9"),
                         "docs.google.com/document/d/" + DOC + "/edit?tab=t.9")

    def test_anything_else_is_refused_not_fetched(self):
        for bad, why in ((f"https://docs.google.com/spreadsheets/d/{DOC}/edit", "not Sheets"),
                         (f"https://drive.google.com/file/d/{DOC}/view", "not Sheets"),
                         (f"https://evil.example/document/d/{DOC}", "not a Google Docs link"),
                         (f"https://docs.google.com.evil.example/document/d/{DOC}",
                          "not a Google Docs link"),
                         ("short-id", "not a Google Docs link")):
            with self.assertRaises(ValueError) as cm:
                G.parse_ids(bad)
            self.assertIn(why, str(cm.exception), bad)
        self.assertEqual(G.valid_ids(["nope"]), ())
        with self.assertRaises(ValueError):
            G.parse_ids([DOC[:-2] + f"{n:02d}" for n in range(11)])


# ---- 2. the sign-in app and the sign-in ------------------------------------------------------
class SignInApp(GHome):
    def test_the_desktop_client_file_is_kept_owner_only(self):
        self.assertIn("not set up", G.problem())
        client = G.set_client(CLIENT_FILE)
        self.assertEqual(client, {"client_id": CLIENT_ID, "client_secret": "shh"})
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(G.CLIENT_PATH.stat().st_mode), 0o600)
        self.assertIn("Not signed in", G.problem())
        self.assertNotIn("shh", json.dumps(C.load()), "nothing secret in config.json")

    def test_wrong_files_say_why(self):
        for text, why in (("{", "not JSON"), (json.dumps({"web": {"client_id": CLIENT_ID}}),
                                               "Desktop app"),
                          (json.dumps({"installed": {"client_id": "x"}}), "no Google OAuth")):
            with self.assertRaises(ValueError) as cm:
                G.set_client(text)
            self.assertIn(why, str(cm.exception))

    def test_another_app_or_another_email_signs_out(self):
        self.signed_in()
        self.assertIsNone(G.problem())
        G.set_email("al@team.example")
        self.assertTrue(G.TOKEN_PATH.exists(), "the same email keeps the sign-in")
        with mock.patch.object(G, "_revoke") as revoke:
            G.set_email("bo@team.example")
            time.sleep(0.05)
        self.assertFalse(G.TOKEN_PATH.exists())
        self.assertIn("Not signed in", G.problem())
        revoke.assert_called_once()
        self.signed_in()
        with mock.patch.object(G, "_revoke"):
            G.set_client(CLIENT_FILE.replace("123-abc", "999-new"))
        self.assertFalse(G.TOKEN_PATH.exists())
        with self.assertRaises(ValueError):
            G.set_email("not an email")


class SignIn(GHome):
    def setUp(self):
        super().setUp()
        G.set_client(CLIENT_FILE)
        self.auth_url = ""

    def browser(self, answer=None, state=None):
        """Plays Google: reads the sign-in address, then answers on its redirect."""
        def open_browser(url):
            self.auth_url = url
            q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
            params = answer or {"code": "auth-code"}
            params = dict(params, state=state if state is not None else q["state"])
            back = q["redirect_uri"] + "?" + urllib.parse.urlencode(params)

            def hit():
                urllib.request.urlopen(back, timeout=5).read()
            threading.Thread(target=hit, daemon=True).start()
        return open_browser

    def sign_in(self, answers, email="al@team.example", **browser):
        return G.SignIn(email, opener=self.opener(answers), open_browser=self.browser(**browser),
                        timeout=10).run()

    def test_a_verified_matching_email_signs_in_read_only(self):
        self.assertEqual(self.sign_in([granted()], email="Al@Team.example"), "al@team.example")
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(self.auth_url).query))
        self.assertEqual(q["scope"], f"openid email {G.SCOPE_DOCS}")
        self.assertEqual((q["code_challenge_method"], q["login_hint"], q["access_type"]),
                         ("S256", "Al@Team.example", "offline"))
        self.assertTrue(q["redirect_uri"].startswith("http://127.0.0.1:"))
        (req,) = self.requests
        form = dict(urllib.parse.parse_qsl(req.data.decode()))
        self.assertEqual((req.full_url, form["grant_type"], form["code"]),
                         (G.TOKEN_URL, "authorization_code", "auth-code"))
        self.assertTrue(form["code_verifier"])
        saved = json.loads(G.TOKEN_PATH.read_text())
        self.assertEqual((saved["email"], saved["refresh_token"]), ("al@team.example", "rt-1"))
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(G.TOKEN_PATH.stat().st_mode), 0o600)
        self.assertIsNone(G.problem())
        self.assertEqual(G.get_settings()["signed_in_as"], "al@team.example")

    def refused(self, answers, why, revoked=True, **kw):
        with self.assertRaises(G.GDocsError) as cm:
            self.sign_in(answers + [{}], **kw)
        self.assertIn(why, str(cm.exception))
        self.assertFalse(G.TOKEN_PATH.exists(), "nothing kept")
        self.assertEqual(self.requests[-1].full_url == G.REVOKE_URL, revoked)

    def test_another_account_is_refused_and_its_access_withdrawn(self):
        self.refused([granted(id_token=id_token(email="eve@else.example"))], "not al@")

    def test_an_unverified_email_is_refused(self):
        self.refused([granted(id_token=id_token(email_verified=False))], "not verified")

    def test_a_token_for_another_app_is_refused(self):
        self.refused([granted(id_token=id_token(aud="other.apps.googleusercontent.com"))],
                     "not meant for this sign-in app")

    def test_more_than_read_only_is_refused(self):
        self.refused([granted(scope=f"openid email {G.SCOPE_DOCS} "
                                    "https://www.googleapis.com/auth/documents")],
                     "more than read-only")
        self.refused([granted(scope="openid email")], "did not give PRISM permission")

    def test_a_forged_answer_or_a_refusal_never_reaches_google(self):
        with self.assertRaises(G.GDocsError) as cm:
            self.sign_in([], state="forged")
        self.assertIn("did not match", str(cm.exception))
        with self.assertRaises(G.GDocsError) as cm:
            self.sign_in([], answer={"error": "access_denied"})
        self.assertIn("access_denied", str(cm.exception))
        self.assertEqual(self.requests, [])

    def test_cancel_and_a_missing_email(self):
        flow = G.SignIn("al@team.example", open_browser=lambda url: None, timeout=10)
        threading.Timer(0.3, flow.cancel).start()
        with self.assertRaises(G.GDocsError) as cm:
            flow.run()
        self.assertIn("cancelled", str(cm.exception))
        with self.assertRaises(G.GDocsError):
            G.SignIn("")


# ---- 3. reading, GET only ---------------------------------------------------------------------
class Reading(GHome):
    def test_an_expired_token_is_renewed_and_only_get_reaches_the_document(self):
        self.signed_in(expires=0)
        client = G.GDocsClient(opener=self.opener([{"access_token": "at-2", "expires_in": 3600},
                                                   DOCUMENT]))
        (path,) = G.fetch([G.link(DOC)], self.home / "out", client=client)
        renew, read = self.requests
        self.assertEqual(dict(urllib.parse.parse_qsl(renew.data.decode()))["grant_type"],
                         "refresh_token")
        self.assertEqual(read.get_method(), "GET")
        self.assertIsNone(read.data)
        self.assertEqual(read.full_url, G.DOCS_API + DOC + "?includeTabsContent=true")
        self.assertEqual(read.headers["Authorization"], "Bearer at-2")
        text = path.read_text()
        for needle in ("# Google Doc: Checkout PRD", f"document/d/{DOC}/edit",
                       "**Revision:** rev-42", "## Payments",
                       "Retry a failed card 3 times (https://x.example/r).",
                       "- Visa\n  - Debit only", "| Field | Rule |", "| amount | > 0 |"):
            self.assertIn(needle, text)
        self.assertEqual(G.cached(DOC), text, "kept for the job chat")
        self.assertEqual(G.title_of(DOC), "Checkout PRD")
        public = [m for m in dir(client) if not m.startswith("_")]
        self.assertEqual(sorted(public), ["document", "opener", "timeout", "token_source"])

    def test_a_401_renews_once(self):
        self.signed_in()
        client = G.GDocsClient(opener=self.opener([401, {"access_token": "at-2"}, DOCUMENT]))
        self.assertEqual(client.document(DOC)["title"], "Checkout PRD")
        self.assertEqual([r.get_method() for r in self.requests], ["GET", "POST", "GET"])

    def test_unreadable_documents_stop_the_review_and_say_why(self):
        self.signed_in()
        client = G.GDocsClient(opener=self.opener([
            (403, {"error": {"status": "PERMISSION_DENIED", "message": "nope"}}),
            (403, {"error": {"status": "PERMISSION_DENIED",
                             "message": "Google Docs API has not been used in project 1"}})]))
        with self.assertRaises(G.GDocsError) as cm:
            G.fetch([DOC, DOC2], self.home / "o", client=client)
        text = str(cm.exception)
        self.assertIn("nothing was reviewed", text)
        self.assertIn("ask its owner to share it", text)
        self.assertIn("not turned on", text)
        self.assertNotIn("at-1", text)

    def test_an_expired_sign_in_says_sign_in_again(self):
        self.signed_in(expires=0)
        with self.assertRaises(G.GDocsError) as cm:
            G.access_token(opener=self.opener([(400, {"error": "invalid_grant"})]))
        self.assertIn("sign in again", str(cm.exception))

    def test_sign_out_forgets_and_withdraws(self):
        self.signed_in()
        G.sign_out(opener=self.opener([{}]))
        self.assertFalse(G.TOKEN_PATH.exists())
        (req,) = self.requests
        self.assertEqual(req.full_url, G.REVOKE_URL)
        self.assertEqual(dict(urllib.parse.parse_qsl(req.data.decode())), {"token": "rt-1"})

    def test_a_long_document_is_cut_and_tabs_are_kept_apart(self):
        doc = {"title": "Big", "tabs": [
            {"tabProperties": {"title": "Scope"}, "documentTab": {"body": {"content": [
                {"paragraph": {"elements": [{"textRun": {"content": "A\n"}}]}}]}},
             "childTabs": [{"tabProperties": {"title": "Out of scope"},
                            "documentTab": {"body": {"content": [{"paragraph": {
                                "elements": [{"textRun": {"content": "B\n"}}]}}]}}}]}]}
        text = G.render(doc, DOC)
        self.assertIn("## Tab: Scope", text)
        self.assertIn("## Tab:   Out of scope", text)
        with mock.patch.object(G, "MAX_TEXT", 50):
            self.assertIn("document cut at 50", G.render(doc, DOC))


# ---- 4. a document review carries them everywhere ---------------------------------------------
class Carried(GHome):
    def spec(self, **kw):
        return DR.DocJobSpec(project_dir="", owner="Al", targets=(DR.DocTarget(
            role=DR.ROLE_NONE, repo_name="", local_repo="", branch="", files=(),
            uploads=(DR.Upload("/tmp/a.md", ""),)),), **kw)

    def test_spec_record_and_chat(self):
        self.assertEqual(self.spec(gdoc_ids=(DOC, "bad")).gdoc_ids, ())
        spec = self.spec(gdoc_ids=(G.link(DOC),))
        self.assertEqual(spec.gdoc_ids, (G.link(DOC),))
        self.assertTrue(spec.has_requirements, "a Google Doc alone is a requirement")
        self.assertIn("1 Google Doc", spec.summary_bits())
        self.assertEqual(spec.pipeline_kwargs()["gdoc_ids"], (G.link(DOC),))
        self.assertEqual(CJ.spec_from_dict(CJ.spec_to_dict(spec)).gdoc_ids, (G.link(DOC),))
        (missing,) = CS._gdocs(spec)
        self.assertIn("not been read", missing.problem)
        G._cache(DOC, "# Google Doc: PRD\n\nbody")
        (src,) = CS._gdocs(spec)
        self.assertEqual((src.name, src.text), ("Google Doc PRD", "# Google Doc: PRD\n\nbody"))


class Queued(Home):
    def setUp(self):
        super().setUp()
        for name, value in (("CLIENT_PATH", self.tmp / "gc.json"),
                            ("TOKEN_PATH", self.tmp / "gt.json")):
            old = getattr(G, name)
            setattr(G, name, value)
            self.addCleanup(setattr, G, name, old)

    remote = staticmethod(lambda clone: "codecommit::us-east-1://" + Path(clone).name)

    def test_a_queued_review_may_name_google_docs(self):
        req = RQ.parse_payload(self.doc_payload(
            google_docs=[G.link(DOC), f"https://docs.google.com/document/d/{DOC}/view"],
            jira_ids=["ABC-1"]), now=NOW)
        self.assertEqual((req.gdoc_ids, req.jira_ids), ((G.link(DOC),), ("ABC-1",)),
                         "the same document twice is read once, under the first link")
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.parse_payload(self.doc_payload(google_docs=["https://evil.example/x"]), now=NOW)
        self.assertTrue(cm.exception.final, "every client would refuse it")

    def test_a_client_not_signed_in_hands_it_back(self):
        req = RQ.parse_payload(self.doc_payload(google_docs=[DOC]), now=NOW)
        with self.assertRaises(RQ.Rejected) as cm:
            RQ.build_specs(req, self.settings, remote=self.remote)
        self.assertEqual((cm.exception.code, cm.exception.final), ("not-set-up", False))
        self.assertIn("Google Docs", str(cm.exception))
        G.set_client(CLIENT_FILE)
        G._write_secret(G.TOKEN_PATH, {"email": "al@x.example", "refresh_token": "rt"})
        (spec,) = RQ.build_specs(req, self.settings, remote=self.remote)
        self.assertEqual(spec.gdoc_ids, (DOC,))
        card = json.dumps(RQ.picked_up_message(req, [("docs", "abc123")], ("Al", "", "")))
        self.assertIn("Requirements (Google Docs)", card)
        self.assertIn(G.link(DOC), card)


# ---- 5. the review reads them first, as requirement files --------------------------------------
class ReviewedAgainst(unittest.TestCase):
    setUp = TD.Pipeline.setUp
    restore = TD.Pipeline.restore
    fake_agent = TD.Pipeline.fake_agent
    target = TD.Pipeline.target
    run_job = TD.Pipeline.run_job

    def test_the_document_is_read_before_the_review_and_named_in_its_brief(self):
        fake = mock.Mock()
        fake.document.return_value = DOCUMENT
        with tempfile.TemporaryDirectory() as cache, \
                mock.patch.object(G, "CACHE_DIR", Path(cache)), \
                mock.patch.object(G, "GDocsClient", return_value=fake):
            self.run_job(gdoc_ids=(DOC,))
        fake.document.assert_called_once_with(DOC)
        brief = self.calls[0]
        self.assertIn(G.file_name(DOC), brief)
        self.assertIn("Google Docs (gdoc-*.md)", brief)
        self.assertIn("ticket's latest comments and description win", brief)
        self.assertTrue(any("Google Doc 'Checkout PRD': whole document read" in m for m in self.log
                            if isinstance(m, str)))

    def test_an_unreadable_document_means_no_review(self):
        fake = mock.Mock()
        fake.document.side_effect = G.GDocsError("This Google account may not open it (403)")
        with mock.patch.object(G, "GDocsClient", return_value=fake):
            with self.assertRaises(RuntimeError) as cm:
                self.run_job(gdoc_ids=(DOC,))
        self.assertIn("nothing was reviewed", str(cm.exception))
        self.assertEqual(self.calls, [], "no model time spent")


if __name__ == "__main__":
    unittest.main()


# ---- 6. v9.1: a link to one tab reads that tab, exactly as the link was given ------------------
TABBED = {"title": "Spec", "documentId": DOC, "revisionId": "r9", "tabs": [
    {"tabProperties": {"tabId": "t.0", "title": "Overview"}, "documentTab": {"body": {
        "content": [{"paragraph": {"elements": [{"textRun": {"content": "OVERVIEW TEXT\n"}}]}}]}}},
    {"tabProperties": {"tabId": "t.api", "title": "API"}, "documentTab": {"body": {
        "content": [{"paragraph": {"elements": [{"textRun": {"content": "API TEXT\n"}}]}}]}},
     "childTabs": [{"tabProperties": {"tabId": "t.err", "title": "Errors"},
                    "documentTab": {"body": {"content": [{"paragraph": {"elements": [
                        {"textRun": {"content": "ERROR CODES\n"}}]}}]}}}]},
]}


class TabLinks(GHome):
    TAB = f"https://docs.google.com/document/d/{DOC}/edit?tab=t.api"

    def test_a_tab_link_reads_that_tab_and_its_sub_tabs_only(self):
        text = G.render(TABBED, self.TAB)
        self.assertIn("# Google Doc: Spec › API", text)
        self.assertIn(f"**Link:** {self.TAB}", text, "the link exactly as given")
        self.assertIn("this tab only", text)
        self.assertIn("API TEXT", text)
        self.assertIn("ERROR CODES", text, "a tab nested under it is part of it")
        self.assertNotIn("OVERVIEW TEXT", text)
        nested = G.render(TABBED, f"https://docs.google.com/document/d/{DOC}/edit?tab=t.err")
        self.assertIn("ERROR CODES", nested)
        self.assertNotIn("API TEXT", nested)

    def test_a_link_without_a_tab_reads_the_whole_document(self):
        for ref in (DOC, f"https://docs.google.com/document/d/{DOC}/edit"):
            text = G.render(TABBED, ref)
            self.assertIn("# Google Doc: Spec\n", text)
            for part in ("OVERVIEW TEXT", "API TEXT", "ERROR CODES"):
                self.assertIn(part, text)
            self.assertNotIn("this tab only", text)

    def test_a_missing_tab_fails_rather_than_reading_everything(self):
        fake = mock.Mock()
        fake.document.return_value = TABBED
        gone = f"https://docs.google.com/document/d/{DOC}/edit?tab=t.gone"
        with mock.patch.object(G, "CACHE_DIR", self.home / "cache"):
            with self.assertRaises(G.GDocsError) as cm:
                G.fetch([gone], self.home / "out", client=fake)
        self.assertIn("no tab 't.gone'", str(cm.exception))
        self.assertIn(gone, str(cm.exception))

    def test_tab_and_whole_document_are_separate_files_and_chat_sources(self):
        fake = mock.Mock()
        fake.document.return_value = TABBED
        whole = f"https://docs.google.com/document/d/{DOC}/edit"
        with mock.patch.object(G, "CACHE_DIR", self.home / "cache"):
            paths = G.fetch([self.TAB, whole], self.home / "out", client=fake)
            self.assertEqual([p.name for p in paths],
                             [f"gdoc-{DOC}.tab-t.api.md", f"gdoc-{DOC}.md"])
            fake.document.assert_any_call(self.TAB)
            self.assertEqual(G.title_of(self.TAB), "Spec › API")
            self.assertEqual(G.title_of(whole), "Spec")
