"""Reads a review request written in the person's own words (Google Chat).

People rarely keep to the template ("@PRISM PR review: - BE: 214"). They write
"pls review PR 214 for backend and 88 in the frontend", paste a pull-request link, or list
a document and a branch in a sentence. This module finds the entities a request is made of
- the kind of review, the repository (BE / FE), pull-request numbers, branches, document
paths, Jira keys and Google Docs links - and says plainly what it could not tell.

It is a small purpose-built tagger, not a language model and not a generic NER library:
every entity here has a fixed shape (a number after "PR", a path ending in .md, a Jira key),
so patterns plus a little context decide faster (well under a millisecond) and more
accurately than a trained model would, with no dependency, no download, no cost and no
network. Python standard library only, so the chat bot (an AWS Lambda) and PRISM share the
same file. Keep the copy under prism-gchat-integration/function identical to this one
(a test there checks it).

Contract: `interpret(text)` never raises and returns a `Reading`:

    kind            "pr", "doc" or "" (could not tell)
    notes           what follows "Notes:" / "Decisions:" / "Instructions:" - steers the review
    pull_requests   [{"target": "BE", "pr_id": "214"}]            (kind "pr")
    documents       [{"target": "BE", "branch": "x", "files": []}]   (kind "doc")
    jira, google_docs
    problems        what is missing or ambiguous, each one a sentence a person can act on
    assumed         what was inferred rather than stated (for logs, never shown as an error)
    ok              a complete request: nothing in `problems`

What it will not do is guess a repository, branch or pull-request number that the text
does not contain: a request that cannot be completed from the words is answered with what
is missing, never queued half-understood. Whatever it returns is checked again, strictly,
by the same code that checks template requests, and by every PRISM.
"""
import difflib
import re
import urllib.parse
from dataclasses import dataclass, field

TARGETS = ("BE", "FE")
MAX_JIRA = 10
MAX_GDOCS = 10
MAX_FILES = 40

DOC_EXTENSIONS = ("md", "markdown", "docx", "doc", "pdf", "txt", "rst", "adoc", "xlsx", "xls",
                  "pptx", "ppt", "html", "htm", "csv", "json", "yaml", "yml")
_EXT = "|".join(DOC_EXTENSIONS)

# Words that are not a branch or a file however they are shaped.
_STOP = {"the", "a", "an", "this", "that", "my", "our", "it", "please", "pls", "plz", "both",
         "branch", "repo", "repository", "pr", "mr", "review", "docs", "doc", "document",
         "documents", "and", "or", "for", "on", "in", "of", "to", "from", "with", "is", "are",
         "be", "fe", "backend", "frontend"}
_KNOWN_BRANCHES = {"develop", "development", "main", "master", "dev", "staging", "stage", "uat",
                   "qa", "prod", "production", "trunk", "release", "hotfix", "integration"}
_NOT_JIRA = {"UTF", "ISO", "SHA", "MD", "PR", "MR", "HTTP", "HTTPS", "TLS", "SSL", "AES", "RFC",
             "CVE", "WCAG", "OWASP", "ASVS", "IPV", "X", "V", "TLS", "UTC", "GMT", "COVID",
             "EC", "S"}
_PUNCT = ".,;:)]}>\"'!?"


@dataclass
class Reading:
    kind: str = ""
    pull_requests: list = field(default_factory=list)
    documents: list = field(default_factory=list)
    jira: list = field(default_factory=list)
    google_docs: list = field(default_factory=list)
    problems: list = field(default_factory=list)
    assumed: list = field(default_factory=list)
    notes: str = ""

    @property
    def ok(self):
        return bool(self.kind) and not self.problems and bool(
            self.pull_requests if self.kind == "pr" else self.documents)


# ---- cleaning ---------------------------------------------------------------------------
_CHAT_LINK = re.compile(r"<(https?://[^|>\s]+)\|[^>]*>")
_MENTION = re.compile(r"<(?:users|@)[^>]*>|(?<![\w.])@[\w.-]+")
_URL = re.compile(r"https?://[^\s<>\"')\]]+", re.I)


def _clean(text):
    text = str(text or "")
    text = _CHAT_LINK.sub(r"\1", text)
    text = _MENTION.sub(" ", text)
    for a, b in (("–", "-"), ("—", "-"), ("−", "-"), ("：", ":"),
                 ("‘", "'"), ("’", "'"), ("“", '"'), ("”", '"'),
                 (" ", " "), ("`", " "), ("*", " ")):
        text = text.replace(a, b)
    text = re.sub(r"(?m)^\s*(?:[-•>]|\d+[.)])\s+", " ", text)       # list markers
    return text


# ---- URLs -------------------------------------------------------------------------------
# A pull-request link says the number, and its repository name usually says BE or FE.
_PR_URLS = (
    re.compile(r"/pull-requests/(\d+)", re.I),             # CodeCommit console
    re.compile(r"/-/merge_requests/(\d+)", re.I),          # GitLab
    re.compile(r"/merge_requests/(\d+)", re.I),
    re.compile(r"/pull/(\d+)", re.I),                      # GitHub
)
_GDOC_PATH = re.compile(r"^/document/(?:u/\d+/)?d/[A-Za-z0-9_-]{25,100}(?:/.*)?$")
_JIRA_URL = re.compile(r"/browse/([A-Za-z][A-Za-z0-9_]*-\d+)")


def _split_urls(text):
    """(text with every URL blanked out, [(url)]) - positions stay where they were."""
    urls = []

    def blank(m):
        urls.append(m.group(0).rstrip(_PUNCT))
        return " " * len(m.group(0))
    return _URL.sub(blank, text), urls


def _target_in(name):
    """BE / FE from a repository name such as Acme-LPMS-BE or web-frontend, else ''."""
    parts = [p for p in re.split(r"[^A-Za-z0-9]+", name or "") if p]
    for p in reversed(parts):
        t = _target_word(p)
        if t:
            return t
    return ""


def _target_word(word):
    low = (word or "").lower()
    if low in ("be", "backend", "api", "server"):
        return "BE"
    if low in ("fe", "frontend", "ui", "web", "client"):
        return "FE"
    return ""


# ---- targets (BE / FE) ------------------------------------------------------------------
_WORD_TARGET = re.compile(r"(?<![A-Za-z0-9_/.\-])(back[\s-]?end|front[\s-]?end|BE|FE|Be|Fe|be|fe|"
                          r"B/E|F/E)(?![A-Za-z0-9_])")
_FUZZY_WORD = re.compile(r"(?<![A-Za-z0-9_/.\-])([A-Za-z]{6,9})(?![A-Za-z0-9_])")


def _targets(text):
    """[(start, end, 'BE'|'FE')] for every mention of a repository, in order."""
    found = []
    for m in _WORD_TARGET.finditer(text):
        word = m.group(1)
        flat = re.sub(r"[\s\-/]", "", word).lower()
        t = "BE" if flat in ("be", "backend") else "FE"
        if len(flat) == 2 and word not in ("BE", "FE", "B/E", "F/E"):
            # "be" and "fe" are ordinary words ("should be fixed"): only when the context
            # makes them a repository - followed by a colon, "#", or "PR" / "pull" / "merge".
            # (Upper case "BE 214" is always a repository; lower case "be 5" is a sentence.)
            tail = text[m.end():m.end() + 14]
            if not re.match(r"\s*(?::|#|!|pr\b|mr\b|pull|merge|repo\b|branch|docs?\b)",
                            tail, re.I):
                continue
        found.append((m.start(1), m.end(1), t))
    taken = [(a, b) for a, b, _ in found]
    for m in _FUZZY_WORD.finditer(text):                  # "bakend", "frontnd", "fronted"
        if any(a <= m.start() < b for a, b in taken):
            continue
        word = m.group(1).lower()
        for want, t in (("backend", "BE"), ("frontend", "FE")):
            if word != want and difflib.SequenceMatcher(None, word, want).ratio() >= 0.82:
                found.append((m.start(1), m.end(1), t))
                break
    return sorted(found)


# ---- pull requests ----------------------------------------------------------------------
_T = r"(?P<t>back[\s-]?end|front[\s-]?end|BE|FE|Be|Fe|be|fe|B/E|F/E)"
_PRWORD = r"(?:pull[\s-]*requests?|merge[\s-]*requests?|prs?|mrs?)"
_FILLER = r"(?:\s+(?:" + _PRWORD + r"|id|no\.?|number|is|are|was|one|the|=|for|:))*"
_NUM = r"[#!]?\s*(?P<n>\d{1,12})(?!\d|\.\d)"
_T_THEN_N = re.compile(_T + r"(?![A-Za-z0-9_])" + _FILLER + r"\s*[:=#!-]*\s*" + _NUM, re.I)
_N_THEN_T = re.compile(_NUM + r"\s*[(\[]?\s*(?:(?:for|in|on|of|to|at|from)\s+)?(?:the\s+)?"
                       r"(?:" + _PRWORD + r"\s+)?" + _T + r"(?![A-Za-z0-9_])", re.I)
_PR_N = re.compile(r"(?<![A-Za-z0-9_])" + _PRWORD + r"(?:\s+(?:id|no\.?|number|is|=))*"
                   r"\s*[:#!-]*\s*(?P<n>\d{1,12})(?!\d|\.\d)", re.I)
_HASH_N = re.compile(r"(?<![A-Za-z0-9_&/])[#!](?P<n>\d{1,12})(?!\d)")
_LIST_N = re.compile(r"(?<![A-Za-z0-9_])" + _PRWORD + r"\s*(?:#|!)?\s*(?P<n>\d{1,12})"
                     r"(?P<more>(?:\s*(?:,|and|&|\+)\s*(?:#|!)?\d{1,12})+)", re.I)


def _canon(word):
    flat = re.sub(r"[\s\-/]", "", word).lower()
    return "BE" if flat in ("be", "backend") else "FE"


def _is_target_word(word, text, end):
    """Whether this matched word is really a repository (the two-letter words need context)."""
    flat = re.sub(r"[\s\-/]", "", word)
    if len(flat) == 2 and word not in ("BE", "FE", "B/E", "F/E"):
        return bool(re.match(r"\s*(?::|#|!|pr\b|mr\b|pull|merge)", text[end:end + 12],
                             re.I))
    return True


def _pr_candidates(text, urls):
    """[(position, number, target or '')] - every pull-request number the text carries."""
    out, used = [], []

    def free(a, b):
        return not any(a < y and x < b for x, y in used)

    for m in _LIST_N.finditer(text):                      # "PRs 12, 13 and 14"
        nums = [m.group("n")] + re.findall(r"\d{1,12}", m.group("more"))
        for n in nums:
            out.append((m.start(), n, ""))
        used.append((m.start(), m.end()))
    for m in _T_THEN_N.finditer(text):
        if _is_target_word(m.group("t"), text, m.end("t")) and free(m.start(), m.end()):
            out.append((m.start(), m.group("n"), _canon(m.group("t"))))
            used.append((m.start(), m.end()))
    for m in _N_THEN_T.finditer(text):
        if _is_target_word(m.group("t"), text, m.end("t")) and free(m.start(), m.end()):
            out.append((m.start(), m.group("n"), _canon(m.group("t"))))
            used.append((m.start(), m.end()))
    for rx in (_PR_N, _HASH_N):
        for m in rx.finditer(text):
            if free(m.start(), m.end()):
                out.append((m.start(), m.group("n"), ""))
                used.append((m.start(), m.end()))
    for url in urls:
        for rx in _PR_URLS:
            m = rx.search(urllib.parse.urlsplit(url).path)
            if m:
                host_path = urllib.parse.urlsplit(url)
                name = ""
                seg = re.search(r"/repositories/([^/]+)/", host_path.path, re.I)
                if seg:
                    name = seg.group(1)
                else:
                    # GitLab / GitHub: the project is the path before /-/ or /pull(s)/
                    pre = re.split(r"/-/|/merge_requests|/pull", host_path.path)[0]
                    name = pre.strip("/").split("/")[-1] if pre.strip("/") else ""
                out.append((len(text) + len(out), m.group(1), _target_in(name)))
                break
    return sorted(out)


# ---- jira and google docs ---------------------------------------------------------------
_JIRA_KEY = re.compile(r"(?<![A-Za-z0-9_-])([A-Z][A-Z0-9_]{1,30}-[1-9]\d{0,8})(?![A-Za-z0-9_])")


def _jira(text, urls):
    out = []
    for url in urls:
        m = _JIRA_URL.search(url)
        if m and m.group(1).upper() not in out:
            out.append(m.group(1).upper())
    for m in _JIRA_KEY.finditer(text):
        key = m.group(1)
        if key.split("-")[0] in _NOT_JIRA or key in out:
            continue
        out.append(key)
    return out[:MAX_JIRA]


def _gdocs(urls):
    out = []
    for url in urls:
        try:
            parts = urllib.parse.urlsplit(url)
        except ValueError:
            continue
        if (parts.hostname or "").lower() == "docs.google.com" and _GDOC_PATH.match(parts.path):
            if url not in out:
                out.append(url)
    return out[:MAX_GDOCS]


# ---- documents and branches -------------------------------------------------------------
_FILE = re.compile(r"(?<![\w/@.\-])((?:[\w.\-]+/)*[\w\-]+(?:\.[\w\-]+)*\.(?:" + _EXT + r"))"
                   r"(?![\w/])", re.I)
_BRANCH_AFTER_WORD = re.compile(r"\bbranch(?:\s+name)?\s*(?P<sep>is|=|:|-|named|called)?\s*"
                                r"(?P<b>[A-Za-z0-9][\w./\-]{0,198})", re.I)
_BRANCH_BEFORE_WORD = re.compile(r"(?<![\w/.\-])(?P<b>[A-Za-z0-9][\w./\-]{0,198})\s+branch\b", re.I)
_BRANCH_PREP = re.compile(r"\b(?:on|in|from|of|against|at)\s+(?:the\s+)?(?:branch\s+)?"
                          r"(?P<b>[A-Za-z0-9][\w./\-]{0,198})", re.I)
_BRANCH_SLASH = re.compile(r"(?<![\w/.\-@])(?P<b>(?:origin/)?(?:feature|feat|bugfix|fix|hotfix|"
                           r"release|chore|task|story|epic|bug|issue|ticket|dev|users?)/"
                           r"[\w./\-]+)", re.I)


def _clean_token(tok):
    return tok.strip().rstrip(_PUNCT).lstrip("(<[\"'")


def _branch_ok(tok, strong):
    """Whether a token is a plausible branch name. `strong`: the text said it is a branch."""
    tok = _clean_token(tok)
    if not tok or tok.lower() in _STOP or len(tok) > 200:
        return ""
    if re.search(rf"\.(?:{_EXT})$", tok, re.I):             # a document, not a branch
        return ""
    if tok.startswith(("-", "/")) or ".." in tok or tok.endswith((".lock", "/")):
        return ""
    if tok.lower().startswith("origin/"):
        tok = tok[7:]
    if _JIRA_KEY.fullmatch(tok) and not strong and "/" not in tok:
        return ""
    if re.fullmatch(r"\d+", tok):
        return ""
    if strong or "/" in tok or tok.lower() in _KNOWN_BRANCHES:
        return tok
    return ""


def _find_branches(text, file_spans):
    """[(position, branch)] named in the text. Document paths are never branches."""
    out = []

    def inside_file(pos):
        return any(a <= pos < b for a, b in file_spans)

    seen = set()
    for rx, strong in ((_BRANCH_AFTER_WORD, True), (_BRANCH_BEFORE_WORD, True),
                       (_BRANCH_SLASH, True), (_BRANCH_PREP, False)):
        for m in rx.finditer(text):
            if inside_file(m.start("b")):
                continue
            tok = m.group("b")
            if rx is _BRANCH_AFTER_WORD and not m.group("sep") and not re.search(r"[/_\-\d]", tok) \
                    and tok.lower() not in _KNOWN_BRANCHES:
                continue                       # "branch has ..." is a sentence, not a name
            b = _branch_ok(tok, strong)
            if b and (m.start("b"), b) not in seen and not any(
                    abs(p - m.start("b")) < 2 for p, _ in out):
                seen.add((m.start("b"), b))
                out.append((m.start("b"), b))
    return sorted(out)


def _gap(pos, end, target):
    """Characters between an entity and a mention of a repository, on either side of it."""
    return target[0] - end if target[0] >= end else pos - target[1]


def _owner(pos, targets, text, end=None):
    """The repository an entity at `pos` belongs to: BE / FE, or '' when none is named."""
    end = pos if end is None else end
    if not targets:
        return ""
    names = {t for _, _, t in targets}
    if len(names) == 1:
        return next(iter(names))
    line_start = text.rfind("\n", 0, pos) + 1
    line_end = text.find("\n", pos)
    line_end = len(text) if line_end < 0 else line_end
    same = [x for x in targets if line_start <= x[0] < line_end]
    if same:
        # nearest on the line; on a tie the one before it (a "BE: ..." header style)
        return min(same, key=lambda x: (_gap(pos, end, x), 0 if x[0] < pos else 1))[2]
    before = [x for x in targets if x[1] <= pos]
    if before:
        return before[-1][2]                              # the last "BE:" / "FE:" header above
    return min(targets, key=lambda x: _gap(pos, end, x))[2]


# ---- kind -------------------------------------------------------------------------------
_PR_WORDS = re.compile(r"\b(?:pull[\s-]*requests?|merge[\s-]*requests?|prs?|mrs?)\b", re.I)
_DOC_WORDS = re.compile(r"\b(?:docs?|documents?|documentation|spec(?:ification)?s?|requirements?|"
                        r"brd|srs|frs|design|rfc|adr|proposal|plan|readme)\b", re.I)
_HEADER = re.compile(r"^\s*(?:(?:pr|pull[\s-]*requests?|mr|merge[\s-]*requests?)\s*reviews?|"
                     r"(?:docs?|documents?|documentation)\s*reviews?)\b", re.I | re.M)


def _kind(text, prs, files, branches):
    for line in text.splitlines():
        m = _HEADER.match(re.sub(r"@\S+", " ", line).strip(" \t:-"))
        if m:
            return "pr" if re.match(r"\s*(?:pr|pull|mr|merge)", m.group(0), re.I) else "doc"
    has_pr_word = bool(_PR_WORDS.search(text))
    has_doc_word = bool(_DOC_WORDS.search(text))
    if files and not (prs and has_pr_word and not has_doc_word):
        return "doc"
    if prs and not files:
        return "pr"
    if prs and files:
        return "pr" if has_pr_word and not has_doc_word else "doc"
    if has_doc_word and branches:
        return "doc"
    if has_pr_word:
        return "pr"
    return ""


# ---- the reading ------------------------------------------------------------------------
# ---- notes and decisions ----------------------------------------------------------------
# "Notes: focus on the auth changes; we decided to keep the old API" - written with the
# request, they steer the review (PRISM hands them to the reviewer as custom instructions).
# They are cut out before anything else is read, so a branch or a path mentioned in them is
# never mistaken for the request's own.
MAX_NOTES = 2000
_NOTE_MARK = re.compile(
    r"(?im)(?:^|(?<=[.!?;])[ \t]+)[ \t]*(?:[-*•>]\s*)?[*_]*"
    r"(?:(?:additional|extra|custom)\s+)?"
    r"(?:notes?(?:\s*(?:and|&|/|,)\s*decisions?)?|decisions?(?:\s*(?:and|&|/|,)\s*notes?)?|"
    r"instructions?|context|steering)"
    r"[*_]*[ \t]*:[*_]*[ \t]*")
# A line that starts another part of the request ends the notes.
_FIELD_LINE = re.compile(
    r"(?im)^[ \t]*(?:[-*•>]\s*)?[*_]*"
    r"(?:be|fe|backend|frontend|branch|docs?|documents?|jira(?:\s*ids?)?|tickets?|"
    r"google\s*docs?|g\s*docs?|persona|owner|(?:pr|pull\s*requests?|docs?|documents?)\s*reviews?)"
    r"[*_]*[ \t]*:")


def split_notes(text):
    """(the request without its notes, the notes). Never raises; notes are "" if none."""
    try:
        text = str(text or "")
        m = _NOTE_MARK.search(text)
        if not m:
            return text, ""
        rest = text[m.end():]
        end = _FIELD_LINE.search(rest)
        notes, after = (rest[:end.start()], rest[end.start():]) if end else (rest, "")
        notes = _CHAT_LINK.sub(r"\1", notes)
        notes = re.sub(r"<users/\d+>", "", notes)
        notes = "\n".join(line.strip() for line in notes.strip().splitlines()).strip()
        return (text[:m.start()].rstrip() + "\n" + after).strip("\n"), notes[:MAX_NOTES].rstrip()
    except Exception:  # noqa: BLE001 - never worse than "no notes"
        return str(text or ""), ""


def interpret(text):
    """A Reading of free-form request text. Never raises."""
    try:
        body, notes = split_notes(text)
        reading = _interpret(body)
        reading.notes = notes
        return reading
    except Exception as e:  # noqa: BLE001 - a parser bug must read as "could not tell"
        return Reading(problems=[f"I could not read that message ({type(e).__name__})."])


def _interpret(text):
    raw = _clean(text)
    body, urls = _split_urls(raw)
    r = Reading()
    r.jira = _jira(body, urls)
    r.google_docs = _gdocs(urls)
    targets = _targets(body)
    candidates = _pr_candidates(body, urls)
    file_matches = [(m.start(1), m.end(1), m.group(1)) for m in _FILE.finditer(body)]
    files = [f for _, _, f in file_matches]
    branches = _find_branches(body, [(a, b) for a, b, _ in file_matches])
    r.kind = _kind(body, candidates, files, branches)
    if not r.kind:
        r.problems.append("I could not tell whether this is a pull-request review (a PR "
                          "number for BE or FE) or a document review (a branch and the "
                          "documents to review).")
        return r
    if r.kind == "pr":
        _read_pull_requests(r, candidates, targets)
    else:
        _read_documents(r, body, targets, file_matches, branches)
    return r


def _read_pull_requests(r, candidates, targets):
    by_target, loose = {}, []
    for _pos, number, target in candidates:
        if target:
            if target in by_target and by_target[target] != number:
                r.problems.append(f"{target} is given two different pull requests "
                                  f"(#{by_target[target]} and #{number}); ask for one at a time.")
            by_target.setdefault(target, number)
        elif number not in loose:
            loose.append(number)
    names = []
    for _, _, t in targets:
        if t not in names:
            names.append(t)
    loose = [n for n in loose if n not in by_target.values()]
    free_targets = [t for t in names if t not in by_target]
    if loose and len(loose) == 1 and len(free_targets) == 1:
        by_target[free_targets[0]] = loose[0]
        r.assumed.append(f"#{loose[0]} read as the {free_targets[0]} pull request")
        loose = []
    elif loose and len(loose) == 2 and len(free_targets) == 2:
        # "PRs 12 and 13 for BE and FE": in the order written
        by_target[free_targets[0]], by_target[free_targets[1]] = loose
        r.assumed.append("two pull requests matched to BE and FE in the order written")
        loose = []
    if loose:
        which = ", ".join(f"#{n}" for n in loose)
        r.problems.append(f"I found pull request {which} but not which repository it is in - "
                          "say BE (backend) or FE (frontend), for example \"PR 214 in BE\".")
    if not by_target and not loose and not r.problems:
        r.problems.append("I could not find a pull-request number. Write it like "
                          "\"PR 214 in BE\" or paste the pull-request link.")
    r.pull_requests = [{"target": t, "pr_id": by_target[t]} for t in TARGETS if t in by_target]


def _read_documents(r, body, targets, file_matches, branches):
    if not file_matches:
        r.problems.append("I could not find the documents to review. Name them with their "
                          "path, for example \"docs/login.md\".")
        return
    per = {}
    for start, end, f in file_matches:
        owner = _owner(start, targets, body, end)
        per.setdefault(owner, {"files": [], "branches": []})["files"].append(f)
    for pos, b in branches:
        owner = _owner(pos, targets, body, pos + len(b))
        per.setdefault(owner, {"files": [], "branches": []})["branches"].append(b)
    names = []
    for _, _, t in targets:
        if t not in names:
            names.append(t)
    if "" in per and len(names) == 1:                       # entities written before the name
        for k in ("files", "branches"):
            per.setdefault(names[0], {"files": [], "branches": []})[k] += per[""][k]
        per.pop("")
    all_branches = list(dict.fromkeys(b for _, b in branches))
    if "" in per and per[""]["files"]:
        r.problems.append("I could not tell which repository the documents are in - say BE "
                          "(backend) or FE (frontend).")
        per.pop("")
    for target in TARGETS:
        info = per.get(target)
        if not info:
            continue
        if not info["files"]:
            r.problems.append(f"{target}: I found a branch but no document names.")
            continue
        branch = (list(dict.fromkeys(info["branches"])) or [None])[0]
        if len(set(info["branches"])) > 1:
            r.problems.append(f"{target} names two branches ({', '.join(dict.fromkeys(info['branches']))}); "
                              "give one branch per repository.")
            continue
        if branch is None and len(all_branches) == 1:
            branch = all_branches[0]
            r.assumed.append(f"{target}: the one branch named ({branch}) applies to both")
        if branch is None:
            r.problems.append(f"{target}: which branch are the documents on? "
                              "Write it like \"branch: feature/login\".")
            continue
        r.documents.append({"target": target, "branch": branch,
                            "files": list(dict.fromkeys(info["files"]))[:MAX_FILES]})
    stray = [t for t in per if t and t not in TARGETS]
    if stray and not r.documents and not r.problems:
        r.problems.append("I could not find the documents to review.")
