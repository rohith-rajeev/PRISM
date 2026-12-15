"""Requirements from Jira: read a ticket, read-only, and hand it to the reviewer.

A document review can be checked against requirements. Instead of (or as well as)
a requirements folder, the person can give one or more Jira IDs; PRISM reads each
ticket before the review starts and gives it to the reviewer as a requirement file,
so everything downstream - the brief, the comments, the job chat - works exactly
as it does for a folder.

Read-only by construction:

* This module issues HTTP GET and nothing else - there is no code path that writes
  to Jira, so no document under review, however it is worded, can make PRISM change
  a ticket. The reviewer agent never gets Jira access at all: PRISM fetches the
  ticket itself and the agent only reads the text.
* Use a token of an account that can only *browse* the project, and PRISM cannot
  do more than read even with someone else's code.

Settings (Settings → Jira, or `prism config set jira_url|jira_email|jira_token`):

* `jira.url` in config.json - the site, e.g. https://your-team.atlassian.net
* `jira.email` - Jira Cloud signs in with email + API token. Leave it empty for
  Jira Server / Data Center, where the token is a personal access token (Bearer).
* the token - in its own file, ~/.prism/jira-token (0600), never in config.json.
  PRISM_JIRA_TOKEN in the environment overrides it.

Stdlib only, Tk-free.
"""
import base64
import json
import os
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import config

TOKEN_PATH = config.CONFIG_DIR / "jira-token"
TOKEN_ENV = "PRISM_JIRA_TOKEN"
# The last copy of every ticket PRISM read, so the job chat can answer from the
# ticket as the reviewer saw it without asking Jira again.
CACHE_DIR = config.CONFIG_DIR / "jira-cache"

MAX_IDS = 10
TIMEOUT = 30
MAX_TEXT = 60_000          # characters of one ticket given to the reviewer
MAX_COMMENTS = 20

_KEY_RE = re.compile(r"^[A-Z][A-Z0-9_]{0,30}-[1-9]\d{0,8}$")
_IN_URL_RE = re.compile(r"/browse/([A-Za-z][A-Za-z0-9_]{0,30}-\d{1,9})(?:[/?#]|$)")
# Custom fields worth giving the reviewer, by name (their ids differ per site).
_USEFUL_CUSTOM = re.compile(r"acceptance|criteria|requirement|definition of done|scope|"
                            r"business rule|user story", re.IGNORECASE)


class JiraError(RuntimeError):
    """A ticket could not be read; the message is safe to show (no token in it)."""


# ---- ids --------------------------------------------------------------------------
def parse_ids(text):
    """("ABC-12", "XY-3") from "abc-12, XY-3" or a pasted .../browse/ABC-12 link.

    Raises ValueError naming the first entry that is not a Jira ID. Duplicates are
    dropped; order is kept. Accepts a list/tuple too.
    """
    parts = text if isinstance(text, (list, tuple)) else re.split(r"[\s,;]+", text or "")
    out = []
    for raw in parts:
        raw = str(raw or "").strip()
        if not raw:
            continue
        m = _IN_URL_RE.search(raw)
        key = (m.group(1) if m else raw).upper()
        if not _KEY_RE.match(key):
            raise ValueError(f"'{raw}' is not a Jira ID (like ABC-123).")
        if key not in out:
            out.append(key)
    if len(out) > MAX_IDS:
        raise ValueError(f"At most {MAX_IDS} Jira IDs per review.")
    return tuple(out)


def valid_ids(value):
    """parse_ids, but () instead of raising - for records read back from disk."""
    try:
        return parse_ids(value)
    except ValueError:
        return ()


# ---- settings -----------------------------------------------------------------------
def clean_url(url):
    url = (url or "").strip().rstrip("/")
    if not url:
        return ""
    if "://" not in url:
        url = "https://" + url
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError("The Jira address must be an https:// URL, like "
                         "https://your-team.atlassian.net")
    return f"https://{parts.netloc}{parts.path.rstrip('/')}"


def get_token():
    env = (os.environ.get(TOKEN_ENV) or "").strip()
    if env:
        return env
    try:
        return TOKEN_PATH.read_text(encoding="utf-8").strip()
    except Exception:  # noqa: BLE001 - no file is the normal "not set" state
        return ""


def set_token(token):
    """Save the token (0600), or remove it when empty."""
    token = (token or "").strip()
    if not token:
        try:
            TOKEN_PATH.unlink()
        except FileNotFoundError:
            pass
        return ""
    TOKEN_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = TOKEN_PATH.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(token)
    os.replace(str(tmp), str(TOKEN_PATH))
    return token


def get_settings():
    raw = config.load().get("jira")
    raw = raw if isinstance(raw, dict) else {}
    try:
        url = clean_url(raw.get("url") if isinstance(raw.get("url"), str) else "")
    except ValueError:
        url = ""
    email = raw.get("email") if isinstance(raw.get("email"), str) else ""
    return {"url": url, "email": email.strip(), "token": get_token()}


def set_settings(url=None, email=None):
    cfg = config.load()
    current = dict(cfg.get("jira") if isinstance(cfg.get("jira"), dict) else {})
    if url is not None:
        current["url"] = clean_url(url)
    if email is not None:
        current["email"] = (email or "").strip()
    cfg["jira"] = current
    config.save(cfg)


def problem(settings=None):
    """Why Jira cannot be read from this machine, or None."""
    s = settings or get_settings()
    if not s.get("url"):
        return ("No Jira address saved - set it in Settings → Jira "
                "(or `prism config set jira_url https://your-team.atlassian.net`).")
    if not s.get("token"):
        return ("No Jira token saved - set it in Settings → Jira "
                "(or `prism config set jira_token <token>`).")
    return None


# ---- reading ------------------------------------------------------------------------
class JiraClient:
    """GET-only Jira REST client. There is deliberately no method that writes."""

    def __init__(self, url, token, email="", opener=None, timeout=TIMEOUT):
        self.url = clean_url(url)
        self.token = (token or "").strip()
        self.email = (email or "").strip()
        self.opener = opener or urllib.request.urlopen
        self.timeout = timeout

    @classmethod
    def from_settings(cls, settings=None):
        s = settings or get_settings()
        why = problem(s)
        if why:
            raise JiraError(why)
        return cls(s["url"], s["token"], s.get("email", ""))

    def _auth(self):
        if self.email:          # Jira Cloud: email + API token
            raw = f"{self.email}:{self.token}".encode("utf-8")
            return "Basic " + base64.b64encode(raw).decode("ascii")
        return "Bearer " + self.token     # Server / Data Center personal access token

    def _redact(self, text):
        return str(text).replace(self.token, "<token>") if self.token else str(text)

    def _get(self, path, params=None):
        url = self.url + path
        if params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, method="GET", headers={
            "Authorization": self._auth(), "Accept": "application/json",
            # Always the ticket as it is now, never a copy a proxy kept.
            "Cache-Control": "no-cache", "Pragma": "no-cache", "User-Agent": "PRISM"})
        try:
            from updater import _ssl_context  # noqa: PLC0415 - the same CA bundle as updates
            resp = self.opener(req, timeout=self.timeout, context=_ssl_context())
        except urllib.error.HTTPError as e:
            raise JiraError(self._redact(_http_reason(e.code))) from None
        except urllib.error.URLError as e:
            raise JiraError(self._redact(f"could not reach {self.url} "
                                         f"({getattr(e, 'reason', e)})")) from None
        except OSError as e:
            raise JiraError(self._redact(f"could not reach {self.url} ({e})")) from None
        try:
            with resp:
                return json.loads(resp.read().decode("utf-8", "replace") or "{}")
        except ValueError:
            raise JiraError("Jira answered with something that is not JSON - is the "
                            "address right?") from None

    def myself(self):
        """Who the token signs in as - proves the address and token work."""
        me = self._get("/rest/api/2/myself")
        return me.get("displayName") or me.get("emailAddress") or me.get("name") or "?"

    def issue(self, key):
        """The ticket as Jira returns it (fields plus their display names)."""
        key = parse_ids(key)[0] if key else ""
        if not key:
            raise JiraError("No Jira ID given.")
        return self._get(f"/rest/api/2/issue/{urllib.parse.quote(key)}",
                         {"fields": "*all", "expand": "names"})


def _http_reason(code):
    return {
        401: "Jira refused the sign-in (401) - check the email and token.",
        403: "Jira says this account may not see that ticket (403).",
        404: "Jira has no such ticket, or this account cannot see it (404).",
        429: "Jira is rate-limiting requests (429) - try again in a minute.",
    }.get(code, f"Jira answered HTTP {code}.")


# ---- the ticket as text ---------------------------------------------------------------
def _adf_text(node):
    """Plain text of an Atlassian Document Format value (API v3 / some custom fields)."""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(_adf_text(n) for n in node)
    if not isinstance(node, dict):
        return ""
    kind = node.get("type")
    if kind == "text":
        return node.get("text") or ""
    if kind == "hardBreak":
        return "\n"
    inner = _adf_text(node.get("content") or [])
    if kind in ("paragraph", "heading", "codeBlock", "blockquote", "rule"):
        return inner + "\n\n"
    if kind == "listItem":
        return "- " + inner.strip() + "\n"
    return inner


def _text(value):
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, dict) and value.get("type") == "doc":
        return _adf_text(value).strip()
    if isinstance(value, dict):
        return str(value.get("value") or value.get("name") or "").strip()
    if isinstance(value, list):
        return ", ".join(t for t in (_text(v) for v in value) if t)
    return str(value)


def _name(value):
    return (value or {}).get("name") or "" if isinstance(value, dict) else ""


def render(issue, site=""):
    """The ticket as Markdown for the reviewer: what it asks for, and its context."""
    key = issue.get("key") or "?"
    f = issue.get("fields") or {}
    names = issue.get("names") or {}
    lines = [f"# {key}: {_text(f.get('summary'))}", ""]
    meta = [("Type", _name(f.get("issuetype"))), ("Status", _name(f.get("status"))),
            ("Priority", _name(f.get("priority"))),
            ("Labels", ", ".join(f.get("labels") or [])),
            ("Components", ", ".join(_name(c) for c in f.get("components") or [])),
            ("Fix versions", ", ".join(_name(v) for v in f.get("fixVersions") or []))]
    parent = f.get("parent")
    if isinstance(parent, dict) and parent.get("key"):
        meta.append(("Parent", f"{parent['key']} {_text((parent.get('fields') or {}).get('summary'))}"))
    for label, value in meta:
        if value:
            lines.append(f"- **{label}:** {value}")
    if site:
        lines.append(f"- **Link:** {site}/browse/{key}")
    lines += ["", "## Description", "", _text(f.get("description")) or "(no description)"]
    for fid, value in f.items():
        if not fid.startswith("customfield_"):
            continue
        label = names.get(fid) or ""
        text = _text(value)
        if label and text and _USEFUL_CUSTOM.search(label):
            lines += ["", f"## {label}", "", text]
    subtasks = [s for s in f.get("subtasks") or [] if isinstance(s, dict)]
    if subtasks:
        lines += ["", "## Sub-tasks", ""]
        lines += [f"- {s.get('key')}: {_text((s.get('fields') or {}).get('summary'))}"
                  for s in subtasks]
    links = []
    for link in f.get("issuelinks") or []:
        if not isinstance(link, dict):
            continue
        for side, verb in (("outwardIssue", "outward"), ("inwardIssue", "inward")):
            other = link.get(side)
            if isinstance(other, dict):
                rel = (link.get("type") or {}).get(verb) or "relates to"
                links.append(f"- {rel} {other.get('key')}: "
                             f"{_text((other.get('fields') or {}).get('summary'))}")
    if links:
        lines += ["", "## Linked tickets", ""] + links
    comments = ((f.get("comment") or {}).get("comments") or [])[-MAX_COMMENTS:]
    if comments:
        lines += ["", "## Comments (latest last)", ""]
        for c in comments:
            who = (c.get("author") or {}).get("displayName") or "someone"
            lines += [f"**{who}** ({(c.get('created') or '')[:10]}):", _text(c.get("body")), ""]
    text = "\n".join(lines).strip() + "\n"
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT] + f"\n\n[... ticket cut at {MAX_TEXT} characters]\n"
    return text


def file_name(key):
    return f"jira-{key}.md"


def fetch(keys, dest, client=None, emit=None):
    """Read every ticket into `dest` as jira-<KEY>.md. Returns the paths written.

    All tickets are tried; if any cannot be read, JiraError lists them all (a review
    asked to check against a ticket must not quietly run without it).
    """
    keys = parse_ids(keys)
    if not keys:
        return []
    client = client or JiraClient.from_settings()
    dest = Path(dest)
    dest.mkdir(parents=True, exist_ok=True)
    out, failed = [], []
    for key in keys:
        try:
            text = render(client.issue(key), client.url)
        except JiraError as e:
            failed.append(f"{key}: {e}")
            continue
        path = dest / file_name(key)
        path.write_text(text, encoding="utf-8")
        out.append(path)
        _cache(key, text)
        if emit:
            emit(f"▸ Jira {key}: read ({len(text):,} characters).")
    if failed:
        raise JiraError("Could not read the Jira ticket(s) - nothing was reviewed:\n  - "
                        + "\n  - ".join(failed))
    return out


def _cache(key, text):
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        (CACHE_DIR / file_name(key)).write_text(text, encoding="utf-8")
    except OSError:
        pass


def cached(key):
    """The text of `key` as PRISM last read it, or None."""
    try:
        return (CACHE_DIR / file_name(parse_ids(key)[0])).read_text(encoding="utf-8")
    except (OSError, ValueError, IndexError):
        return None
