"""Requirements from Google Docs: read a document, read-only, and hand it to the reviewer.

A document review can be checked against requirements written in Google Docs. Give the
document's link (next to Requirements, `--gdoc` on the command line, or a "Google Docs:"
line in a queued request) and PRISM reads it before the review starts, as a requirement
file - like a Jira ticket - so the brief, the comments and the job chat all use it.

Read-only by construction:

* PRISM asks Google only for `documents.readonly` (plus `openid email`, to learn which
  account signed in). A sign-in that comes back with any other scope is refused and
  revoked, so the saved token cannot change a document even if it were stolen.
* The documents client issues HTTP GET and nothing else - there is no code path that
  writes to Google Docs or Drive. The reviewer agent never gets Google access: PRISM
  fetches the text and the agent only reads it.
* Only https://docs.google.com/document/… links (or bare document ids) are accepted, so
  a queued request cannot make this machine fetch any other address.

What is read depends on the link, which PRISM keeps exactly as it was pasted (v9.1):
a link naming a tab (…/edit?tab=t.abc12) is that tab and the tabs nested under it; a
link without one, or a bare id, is the whole document, every tab.

Signing in (Settings → Google Docs, or `prism gdocs …`):

* The sign-in app is a "Desktop app" OAuth client in a Google Cloud project of the
  team's own (no billing needed - the Docs API is free). Its downloaded client file is
  loaded once and kept in ~/.prism/google-client.json (0600). Nothing about that
  project is in PRISM itself.
* The person enters their Google email and signs in in the browser (OAuth with PKCE,
  answered on a one-off 127.0.0.1 port). The account Google signed in must be that
  email, and verified by Google, or the sign-in is discarded.
* The lasting sign-in (refresh token) is in ~/.prism/google-token.json (0600), never in
  config.json. Signing out revokes it at Google and deletes the file.

Stdlib only, Tk-free.
"""
import base64
import hashlib
import http.server
import json
import os
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

import config

CLIENT_PATH = config.CONFIG_DIR / "google-client.json"
TOKEN_PATH = config.CONFIG_DIR / "google-token.json"
# The last copy of every document PRISM read, so the job chat can answer from the
# document as the reviewer saw it without asking Google again.
CACHE_DIR = config.CONFIG_DIR / "gdocs-cache"

SCOPE_DOCS = "https://www.googleapis.com/auth/documents.readonly"
SCOPES = ("openid", "email", SCOPE_DOCS)
# Everything a sign-in may come back with. Anything else (a write scope, Drive) and the
# sign-in is refused: PRISM must never hold a token that can change a document.
ALLOWED_SCOPES = frozenset(SCOPES + ("https://www.googleapis.com/auth/userinfo.email",))
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
DOCS_API = "https://docs.googleapis.com/v1/documents/"
ISSUERS = ("https://accounts.google.com", "accounts.google.com")

MAX_DOCS = 10
TIMEOUT = 30
SIGN_IN_TIMEOUT = 300        # seconds the browser sign-in may take
MAX_TEXT = 120_000           # characters of one document given to the reviewer

_ID = r"[A-Za-z0-9_-]{25,100}"
# A tab's id as Google writes it in a link: "t.0", "t.k2j4h5g6f7".
_TAB_RE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")
MAX_LINK = 2000
_DOC_PATH_RE = re.compile(r"^/document/(?:u/\d+/)?d/(" + _ID + r")(?:/.*)?$")
_BARE_ID_RE = re.compile(r"^" + _ID + r"$")
# Google Chat sends a labelled link as <url|label>; the label may hold spaces.
_CHAT_LINK_RE = re.compile(r"<(https?://[^|>\s]+)\|[^>]*>")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class GDocsError(RuntimeError):
    """A document could not be read or the sign-in failed; safe to show (no token)."""


# ---- documents named in a request ---------------------------------------------------
def parse_ids(text):
    """The Google Docs links (or bare document ids) in `text`, each exactly as given, in
    order, duplicates dropped. Accepts a list/tuple too.

    A link is never rewritten: what it names - a whole document, or one tab - is what is
    read (see split_ref), and it is the link shown wherever the document is named. Two
    links naming the same document and tab count as one (the first is kept).

    Raises ValueError naming the first entry that is not a Google Docs document: a Sheets,
    Slides or Drive link, or any other address, is refused rather than fetched.
    """
    if isinstance(text, (list, tuple)):
        parts = [str(p or "") for p in text]
    else:
        parts = re.split(r"[\s,;]+", _CHAT_LINK_RE.sub(r"\1", text or ""))
    out = []
    for raw in parts:
        raw = _CHAT_LINK_RE.sub(r"\1", raw).strip().strip("`'\"<>()[]")
        if not raw:
            continue
        target = split_ref(raw)
        if all(split_ref(r) != target for r in out):
            out.append(raw)
    if len(out) > MAX_DOCS:
        raise ValueError(f"At most {MAX_DOCS} Google Docs per review.")
    return tuple(out)


def split_ref(raw):
    """(document id, tab id or "") for a link or bare id, as parse_ids accepts them.

    The tab is the link's `tab=` query parameter, the one Google Docs puts in a tab's
    link; without one the link means the whole document. Raises ValueError otherwise.
    """
    raw = str(raw or "").strip()
    if _BARE_ID_RE.match(raw):
        return raw, ""
    if len(raw) > MAX_LINK:
        raise ValueError(f"'{raw[:80]}…' is too long for a Google Docs link.")
    try:
        parts = urllib.parse.urlsplit(raw if "://" in raw else "https://" + raw)
        host = (parts.hostname or "").lower()
    except ValueError:
        raise ValueError(f"'{raw}' is not a Google Docs link (like "
                         f"https://docs.google.com/document/d/…).") from None
    m = _DOC_PATH_RE.match(parts.path or "")
    if parts.scheme in ("https", "http") and host == "docs.google.com" and m:
        tabs = urllib.parse.parse_qs(parts.query).get("tab") or [""]
        tab = tabs[0].strip()
        if len(set(tabs)) > 1 or (tab and not _TAB_RE.match(tab)):
            raise ValueError(f"'{raw}' names a tab PRISM cannot read (tab={tab!r}).")
        return m.group(1), tab
    if host in ("docs.google.com", "drive.google.com"):
        raise ValueError(f"'{raw}' is not a Google Docs document - PRISM reads Google Docs "
                         f"(docs.google.com/document/…), not Sheets, Slides or Drive files.")
    raise ValueError(f"'{raw}' is not a Google Docs link (like "
                     f"https://docs.google.com/document/d/…).")


def valid_ids(value):
    """parse_ids, but () instead of raising - for records read back from disk."""
    try:
        return parse_ids(value)
    except ValueError:
        return ()


def link(ref):
    """The link to show for `ref`: a link exactly as it was given; a bare id as the
    document's own link."""
    ref = str(ref or "").strip()
    if _BARE_ID_RE.match(ref):
        return f"https://docs.google.com/document/d/{ref}/edit"
    return ref


# ---- files kept for this machine --------------------------------------------------
def _write_secret(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh)
    os.replace(str(tmp), str(path))


def _read_json(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - no file (or a broken one) is "not set"
        return {}
    return data if isinstance(data, dict) else {}


def _remove(path):
    try:
        path.unlink()
    except FileNotFoundError:
        pass


def parse_client(text):
    """{"client_id", "client_secret"} from the client file Google Cloud downloads for a
    Desktop app OAuth client. Raises ValueError with what is wrong."""
    try:
        data = json.loads(text or "")
    except ValueError:
        raise ValueError("That is not a Google OAuth client file (it is not JSON).") from None
    if not isinstance(data, dict):
        raise ValueError("That is not a Google OAuth client file.")
    if "installed" not in data and "web" in data:
        raise ValueError("That client is a Web application. Create an OAuth client of type "
                         "\"Desktop app\" and load its file instead.")
    block = data.get("installed") if isinstance(data.get("installed"), dict) else data
    client_id = str(block.get("client_id") or "").strip()
    secret = str(block.get("client_secret") or "").strip()
    if not client_id.endswith(".apps.googleusercontent.com"):
        raise ValueError("That file has no Google OAuth client id "
                         "(…apps.googleusercontent.com).")
    return {"client_id": client_id, "client_secret": secret}


def set_client(text):
    """Save the sign-in app from its client file's text. A different app signs out."""
    client = parse_client(text)
    if client["client_id"] != get_client().get("client_id"):
        sign_out(background=True)      # a sign-in belongs to the app that made it
    _write_secret(CLIENT_PATH, client)
    return client


def get_client():
    data = _read_json(CLIENT_PATH)
    return data if data.get("client_id") else {}


def clear_client():
    sign_out()
    _remove(CLIENT_PATH)


def _token():
    return _read_json(TOKEN_PATH)


def clean_email(email):
    email = (email or "").strip()
    if email and not _EMAIL_RE.match(email):
        raise ValueError(f"'{email}' is not an email address.")
    return email


def get_settings():
    raw = config.load().get("gdocs")
    raw = raw if isinstance(raw, dict) else {}
    email = raw.get("email") if isinstance(raw.get("email"), str) else ""
    token = _token()
    return {"email": email.strip(), "client_id": get_client().get("client_id", ""),
            "signed_in_as": token.get("email", "") if token.get("refresh_token") else ""}


def set_email(email):
    email = clean_email(email)
    cfg = config.load()
    current = dict(cfg.get("gdocs") if isinstance(cfg.get("gdocs"), dict) else {})
    current["email"] = email
    cfg["gdocs"] = current
    config.save(cfg)
    signed = _token().get("email", "")
    if signed and signed.lower() != email.lower():
        sign_out(background=True)      # the sign-in belongs to someone else now
    return email


def problem(settings=None):
    """Why Google Docs cannot be read from this machine, or None."""
    s = settings or get_settings()
    if not s.get("client_id"):
        return ("Google Docs is not set up - load the sign-in app's client file in "
                "Settings → Google Docs (or `prism gdocs client <file>`).")
    if not s.get("signed_in_as"):
        return ("Not signed in to Google - sign in from Settings → Google Docs "
                "(or `prism gdocs sign-in <email>`).")
    if s.get("email") and s["signed_in_as"].lower() != s["email"].lower():
        return (f"Signed in to Google as {s['signed_in_as']}, not {s['email']} - "
                f"sign in again from Settings → Google Docs.")
    return None


# ---- talking to Google ----------------------------------------------------------------
def _ctx():
    from updater import _ssl_context  # noqa: PLC0415 - the same CA bundle as updates
    return _ssl_context()


def _error_text(err):
    try:
        body = json.loads(err.read().decode("utf-8", "replace") or "{}")
    except Exception:  # noqa: BLE001
        return "", ""
    finally:
        err.close()
    e = body.get("error")
    if isinstance(e, dict):          # Google APIs: {"error": {"message", "status"}}
        return str(e.get("status") or ""), str(e.get("message") or "")
    return str(e or ""), str(body.get("error_description") or "")


def _post_form(url, form, opener=None, timeout=TIMEOUT):
    """POST to Google's sign-in endpoints (token, revoke) - never to a document."""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(form).encode("ascii"),
                                 method="POST", headers={
                                     "Content-Type": "application/x-www-form-urlencoded",
                                     "Accept": "application/json", "User-Agent": "PRISM"})
    try:
        resp = (opener or urllib.request.urlopen)(req, timeout=timeout, context=_ctx())
    except urllib.error.HTTPError as e:
        code, text = _error_text(e)
        if code == "invalid_grant":
            raise GDocsError("The Google sign-in has expired or was withdrawn - sign in "
                             "again from Settings → Google Docs.") from None
        raise GDocsError(f"Google refused the sign-in ({code or e.code}"
                         + (f": {text}" if text else "") + ").") from None
    except (urllib.error.URLError, OSError) as e:
        raise GDocsError(f"could not reach Google ({getattr(e, 'reason', e)})") from None
    with resp:
        raw = resp.read().decode("utf-8", "replace")
    try:
        return json.loads(raw or "{}")
    except ValueError:
        return {}


def _claims(id_token):
    """The claims of the ID token Google's token endpoint just gave us over TLS (so its
    signature need not be checked again - OpenID Connect Core 3.1.3.7)."""
    try:
        part = id_token.split(".")[1]
        part += "=" * (-len(part) % 4)
        data = json.loads(base64.urlsafe_b64decode(part.encode("ascii")))
    except Exception:  # noqa: BLE001
        raise GDocsError("Google's answer had no readable identity - try again.") from None
    return data if isinstance(data, dict) else {}


def _check_scopes(granted):
    granted = set((granted or "").split())
    if SCOPE_DOCS not in granted:
        raise GDocsError("Google did not give PRISM permission to read Google Docs - sign "
                         "in again and tick \"See all your Google Docs documents\".")
    extra = granted - ALLOWED_SCOPES
    if extra:
        raise GDocsError("Google granted more than read-only access ("
                         + ", ".join(sorted(extra)) + "); PRISM refused the sign-in.")


def _revoke(token, opener=None):
    try:
        _post_form(REVOKE_URL, {"token": token}, opener=opener)
    except GDocsError:
        pass                         # best effort: the file is removed regardless


def sign_out(opener=None, background=False):
    """Forget the sign-in on this machine and withdraw PRISM's access at Google (with
    `background`, the withdrawal - a network call - runs on its own thread)."""
    token = _token()
    _remove(TOKEN_PATH)
    if token.get("refresh_token"):
        if background:
            threading.Thread(target=_revoke, args=(token["refresh_token"], opener),
                             daemon=True).start()
        else:
            _revoke(token["refresh_token"], opener)


class SignIn:
    """The browser sign-in (OAuth 2.0 for desktop apps: loopback redirect + PKCE).

    run() blocks until Google answers, the person gives up (cancel()) or the time runs
    out, and returns the signed-in email. Run it off the UI thread.
    """

    def __init__(self, email, opener=None, open_browser=None, timeout=SIGN_IN_TIMEOUT):
        self.email = clean_email(email)
        if not self.email:
            raise GDocsError("Enter the Google email to sign in with.")
        self.client = get_client()
        if not self.client:
            raise GDocsError(problem({"client_id": ""}))
        self.opener = opener
        self.open_browser = open_browser or webbrowser.open
        self.timeout = timeout
        self.url = ""
        self._cancel = threading.Event()

    def cancel(self):
        self._cancel.set()

    def run(self):
        verifier = secrets.token_urlsafe(64)
        challenge = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode("ascii")).digest()).decode("ascii").rstrip("=")
        state = secrets.token_urlsafe(24)
        answer = {}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):  # noqa: N802 - the stdlib's name
                parts = urllib.parse.urlsplit(self.path)
                query = dict(urllib.parse.parse_qsl(parts.query))
                if parts.path != "/" or not ({"code", "error"} & set(query)):
                    self.send_response(404)
                    self.end_headers()
                    return
                answer.update(query)
                ok = "code" in query and query.get("state") == state
                body = ("<h3>PRISM is signed in to Google Docs (read-only).</h3>"
                        "<p>You can close this tab.</p>" if ok else
                        "<h3>PRISM was not signed in.</h3><p>Go back to PRISM for the "
                        "reason.</p>").encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_a):  # quiet
                pass

        server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        server.timeout = 0.25
        redirect = f"http://127.0.0.1:{server.server_address[1]}/"
        self.url = AUTH_URL + "?" + urllib.parse.urlencode({
            "client_id": self.client["client_id"], "redirect_uri": redirect,
            "response_type": "code", "scope": " ".join(SCOPES), "state": state,
            "code_challenge": challenge, "code_challenge_method": "S256",
            "access_type": "offline", "prompt": "consent", "login_hint": self.email})
        try:
            self.open_browser(self.url)
            deadline = time.monotonic() + self.timeout
            while not answer:
                if self._cancel.is_set():
                    raise GDocsError("Sign-in cancelled.")
                if time.monotonic() > deadline:
                    raise GDocsError("Google sign-in timed out - try again.")
                server.handle_request()
        finally:
            server.server_close()
        if answer.get("state") != state:
            raise GDocsError("The sign-in answer did not match this request - try again.")
        if "error" in answer:
            raise GDocsError("Google sign-in was not completed (" + answer["error"] + ").")
        return self._finish(answer["code"], verifier, redirect)

    def _finish(self, code, verifier, redirect):
        got = _post_form(TOKEN_URL, {
            "code": code, "client_id": self.client["client_id"],
            "client_secret": self.client.get("client_secret", ""),
            "redirect_uri": redirect, "grant_type": "authorization_code",
            "code_verifier": verifier}, opener=self.opener)
        refresh = got.get("refresh_token") or ""
        try:
            _check_scopes(got.get("scope"))
            claims = _claims(got.get("id_token") or "")
            if claims.get("iss") not in ISSUERS or claims.get("aud") != self.client["client_id"]:
                raise GDocsError("Google's answer was not meant for this sign-in app.")
            who = str(claims.get("email") or "")
            if claims.get("email_verified") not in (True, "true"):
                raise GDocsError(f"Google has not verified the email {who or '(none)'}.")
            if who.lower() != self.email.lower():
                raise GDocsError(f"You signed in as {who}, not {self.email}. Sign in with "
                                 f"{self.email}, or change the email first.")
            if not refresh:
                raise GDocsError("Google gave no lasting sign-in. Remove PRISM at "
                                 "myaccount.google.com/permissions and sign in again.")
        except GDocsError:
            if refresh or got.get("access_token"):
                _revoke(refresh or got["access_token"], self.opener)
            raise
        _write_secret(TOKEN_PATH, {
            "email": who, "refresh_token": refresh, "scope": got.get("scope", ""),
            "access_token": got.get("access_token", ""),
            "expires_at": time.time() + float(got.get("expires_in") or 0)})
        set_email(who)
        return who


def access_token(force=False, opener=None):
    """A current access token, renewed from the saved sign-in when needed."""
    why = problem()
    if why:
        raise GDocsError(why)
    token = _token()
    if not force and token.get("access_token") and \
            float(token.get("expires_at") or 0) > time.time() + 60:
        return token["access_token"]
    client = get_client()
    got = _post_form(TOKEN_URL, {
        "client_id": client["client_id"], "client_secret": client.get("client_secret", ""),
        "refresh_token": token["refresh_token"], "grant_type": "refresh_token"},
        opener=opener)
    if got.get("scope"):
        _check_scopes(got["scope"])
    token.update(access_token=got.get("access_token", ""),
                 expires_at=time.time() + float(got.get("expires_in") or 0))
    _write_secret(TOKEN_PATH, token)
    return token["access_token"]


def check(opener=None):
    """Renew the sign-in now: proves the client, the sign-in and the network work."""
    access_token(force=True, opener=opener)
    return _token().get("email", "?")


class GDocsClient:
    """GET-only Google Docs client. There is deliberately no method that writes."""

    def __init__(self, token_source=None, opener=None, timeout=TIMEOUT):
        self.opener = opener or urllib.request.urlopen
        self.token_source = token_source or (
            lambda force=False: access_token(force=force, opener=opener))
        self.timeout = timeout

    def _get(self, url, token=None, retry=True):
        token = token or self.token_source()
        req = urllib.request.Request(url, method="GET", headers={
            "Authorization": "Bearer " + token, "Accept": "application/json",
            # Always the document as it is now, never a copy a proxy kept.
            "Cache-Control": "no-cache", "Pragma": "no-cache", "User-Agent": "PRISM"})
        try:
            resp = self.opener(req, timeout=self.timeout, context=_ctx())
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry:      # revoked early, or the clock is off: renew once
                e.close()
                return self._get(url, token=self.token_source(force=True), retry=False)
            status, text = _error_text(e)
            raise GDocsError(_http_reason(e.code, status, text)) from None
        except (urllib.error.URLError, OSError) as e:
            raise GDocsError(f"could not reach Google Docs ({getattr(e, 'reason', e)})") \
                from None
        try:
            with resp:
                return json.loads(resp.read().decode("utf-8", "replace") or "{}")
        except ValueError:
            raise GDocsError("Google Docs answered with something that is not JSON.") \
                from None

    def document(self, ref):
        """The whole document (every tab) that `ref` is in; render() narrows it to the
        tab the link names."""
        doc_id = split_ref(ref)[0] if ref else ""
        if not doc_id:
            raise GDocsError("No Google Doc given.")
        return self._get(DOCS_API + urllib.parse.quote(doc_id)
                         + "?includeTabsContent=true")


def _http_reason(code, status="", text=""):
    if code == 403 and ("SERVICE_DISABLED" in status + text or "has not been used" in text
                        or "is disabled" in text):
        return ("The Google Docs API is not turned on for the sign-in app's Google Cloud "
                "project (403) - enable it there (it is free).")
    return {
        401: "Google refused the sign-in (401) - sign in again from Settings → Google Docs.",
        403: "This Google account may not open that document (403) - ask its owner to "
             "share it with you.",
        404: "Google Docs has no such document, or this account cannot see it (404).",
        429: "Google is rate-limiting requests (429) - try again in a minute.",
    }.get(code, f"Google Docs answered HTTP {code}.")


# ---- the document as text -------------------------------------------------------------
_HEADINGS = {"TITLE": 2, "SUBTITLE": 3, "HEADING_1": 2, "HEADING_2": 3, "HEADING_3": 4,
             "HEADING_4": 5, "HEADING_5": 6, "HEADING_6": 6}


def _runs(elements):
    out = []
    for el in elements or []:
        if not isinstance(el, dict):
            continue
        run = el.get("textRun")
        if isinstance(run, dict):
            text = run.get("content") or ""
            url = ((run.get("textStyle") or {}).get("link") or {}).get("url") or ""
            if url and text.strip() and url not in text:
                text = text.rstrip("\n") + f" ({url})" + ("\n" if text.endswith("\n") else "")
            out.append(text)
        elif isinstance(el.get("person"), dict):
            p = el["person"].get("personProperties") or {}
            out.append(p.get("name") or p.get("email") or "")
        elif isinstance(el.get("richLink"), dict):
            p = el["richLink"].get("richLinkProperties") or {}
            out.append(f"{p.get('title') or ''} ({p.get('uri') or ''})".strip())
    return "".join(out).replace("\x0b", "\n").rstrip("\n")


def _cell_text(content):
    lines = []
    _body(content, lines)
    return " ".join(line.strip() for line in lines if line.strip()).replace("|", "\\|")


def _body(content, out):
    for se in content or []:
        if not isinstance(se, dict):
            continue
        para = se.get("paragraph")
        if isinstance(para, dict):
            text = _runs(para.get("elements"))
            if not text.strip():
                continue
            bullet = para.get("bullet")
            level = _HEADINGS.get((para.get("paragraphStyle") or {}).get("namedStyleType"))
            if isinstance(bullet, dict):
                out.append("  " * int(bullet.get("nestingLevel") or 0) + "- " + text.strip())
                continue
            if out and out[-1] != "":
                out.append("")
            out.append(("#" * level + " " + text.strip()) if level else text)
            out.append("")
        elif isinstance(se.get("table"), dict):
            rows = [r for r in se["table"].get("tableRows") or [] if isinstance(r, dict)]
            if out and out[-1] != "":
                out.append("")
            for i, row in enumerate(rows):
                cells = [_cell_text((c or {}).get("content")) for c in row.get("tableCells") or []]
                out.append("| " + " | ".join(cells) + " |")
                if i == 0:
                    out.append("|" + " --- |" * len(cells))
            out.append("")


def _tabs(tabs, out, depth=0):
    for tab in tabs or []:
        if not isinstance(tab, dict):
            continue
        title = (tab.get("tabProperties") or {}).get("title") or "Tab"
        out += ["", f"## Tab: {'  ' * depth}{title}", ""]
        _body(((tab.get("documentTab") or {}).get("body") or {}).get("content"), out)
        _tabs(tab.get("childTabs"), out, depth + 1)


def _find_tab(tabs, tab_id):
    for tab in tabs or []:
        if not isinstance(tab, dict):
            continue
        if (tab.get("tabProperties") or {}).get("tabId") == tab_id:
            return tab
        found = _find_tab(tab.get("childTabs"), tab_id)
        if found is not None:
            return found
    return None


def render(doc, ref=""):
    """The document - or the one tab `ref` names, with the tabs under it - as Markdown
    for the reviewer, with where it came from.

    Raises GDocsError when the link names a tab the document does not have (deleted, or
    a link from another document): reading the whole document instead would review
    against requirements nobody pointed at.
    """
    ref = ref or doc.get("documentId") or ""
    doc_id, tab_id = split_ref(ref) if ref else ("", "")
    title = doc.get("title") or doc_id or "?"
    tabs = [t for t in doc.get("tabs") or [] if isinstance(t, dict)]
    tab = None
    if tab_id:
        tab = _find_tab(tabs, tab_id)
        if tab is None:
            raise GDocsError(f"the document has no tab '{tab_id}' (it may have been deleted "
                             f"or renamed into another document) - check the link.")
        title += " › " + ((tab.get("tabProperties") or {}).get("title") or tab_id)
    read_at = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"# Google Doc: {title}", "", f"- **Link:** {link(ref)}"]
    if tab is not None:
        lines.append("- **Scope:** this tab only"
                     + (" (with the tabs under it)" if tab.get("childTabs") else "")
                     + " - the document's other tabs were not read")
    if doc.get("revisionId"):
        lines.append(f"- **Revision:** {doc['revisionId']}")
    lines += [f"- **Read:** {read_at}", ""]
    body = []
    if tab is not None:
        _body(((tab.get("documentTab") or {}).get("body") or {}).get("content"), body)
        _tabs(tab.get("childTabs"), body)
    elif len(tabs) == 1 and not tabs[0].get("childTabs"):
        _body(((tabs[0].get("documentTab") or {}).get("body") or {}).get("content"), body)
    elif tabs:
        _tabs(tabs, body)
    else:
        _body((doc.get("body") or {}).get("content"), body)
    content = "\n".join(body).strip()
    content = re.sub(r"\n{3,}", "\n\n", content)
    text = "\n".join(lines) + "\n" + (content or "(the document is empty)") + "\n"
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n\n[... document cut at {MAX_TEXT} characters]\n"
    return text


def file_name(ref):
    doc_id, tab_id = split_ref(ref)
    return f"gdoc-{doc_id}" + (f".tab-{tab_id}" if tab_id else "") + ".md"


def fetch(ids, dest, client=None, emit=None):
    """Read every document (or tab) into `dest` as gdoc-<id>[.tab-<tab>].md. Returns
    the paths written.

    All documents are tried; if any cannot be read, GDocsError lists them all (a review
    asked to check against a document must not quietly run without it).
    """
    ids = parse_ids(ids)
    if not ids:
        return []
    client = client or GDocsClient()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    out, failed = [], []
    for ref in ids:
        try:
            doc = client.document(ref)
            text = render(doc, ref)
        except GDocsError as e:
            failed.append(f"{link(ref)}: {e}")
            continue
        path = dest / file_name(ref)
        path.write_text(text, encoding="utf-8")
        out.append(path)
        _cache(ref, text)
        if emit:
            what = _title_in(text) or doc.get("title") or ref
            scope = "tab" if split_ref(ref)[1] else "whole document"
            emit(f"▸ Google Doc '{what}': {scope} read ({len(text):,} characters).")
    if failed:
        raise GDocsError("Could not read the Google Doc(s) - nothing was reviewed:\n  - "
                         + "\n  - ".join(failed))
    return out


def _cache(ref, text):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (CACHE_DIR / file_name(ref)).write_text(text, encoding="utf-8")
    except (OSError, ValueError):
        pass


def cached(ref):
    """The text of the document (or tab) `ref` names, as PRISM last read it, or None."""
    try:
        return (CACHE_DIR / file_name(ref)).read_text(encoding="utf-8")
    except (OSError, ValueError):
        return None


def _title_in(text):
    m = re.match(r"# Google Doc: (.+)", text or "")
    return m.group(1).strip() if m else ""


def title_of(ref):
    """The document's title ("Title › Tab" for a tab) as PRISM last read it, else the
    link."""
    return _title_in(cached(ref)) or link(ref)
