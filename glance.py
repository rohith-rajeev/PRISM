"""The findings at a glance: what the side panel beside a job's OUTPUT shows.

A finished review's findings (findings.py) grouped by severity, each with a status:

    open      still to be dealt with (every finding the latest review reported)
    partial   partly resolved (an earlier comment the reviewer says is partly fixed)
    resolved  fixed since an earlier review of the same pull request or document
    withdrawn an earlier document comment that no longer applies

The statuses come from the run's "statuses" list: for a document review, the
reviewer's "Previous comments" verdicts on the earlier comments; for an incremental
pull-request review, its "Previous findings" section. A finding with no status is
open. Pure functions of the job's data, so the panel is testable without a display.
"""
import re

import findings as F

OPEN, PARTIAL, RESOLVED, WITHDRAWN = "open", "partial", "resolved", "withdrawn"
STATUSES = (OPEN, PARTIAL, RESOLVED, WITHDRAWN)
ORDER = F.DOC_CATEGORIES + F.PR_CATEGORIES      # blocker..suggestion, critical..nit
TITLES = {c: c.capitalize() for c in ORDER}

# ---- pull request: the incremental review's "### Previous findings" section --------
_PR_PREV_HEAD_RE = re.compile(r"^#{2,4}\s*Previous findings\s*$", re.IGNORECASE | re.MULTILINE)
_NEXT_HEAD_RE = re.compile(r"^#{1,4}\s+\S", re.MULTILINE)
_PR_PREV_LINE_RE = re.compile(r"^\s*[-*]\s*(?P<rest>.+)$", re.MULTILINE)
_PR_PREV_SEV_RE = re.compile(r"\[(Critical|High|Medium|Low|Nit)\]", re.IGNORECASE)
_PR_PREV_WORDS = (("partly", PARTIAL), ("partially", PARTIAL), ("still", OPEN),
                  ("not addressed", OPEN), ("addressed", RESOLVED), ("fixed", RESOLVED),
                  ("resolved", RESOLVED))


def pr_previous_statuses(report):
    """[{id, category, description, status}] from an incremental PR review's
    "### Previous findings" section (agents/pr-reviewer.md, Step 0.5). [] without one."""
    text = report or ""
    m = _PR_PREV_HEAD_RE.search(text)
    if not m:
        return []
    nxt = _NEXT_HEAD_RE.search(text, m.end())
    section = text[m.end(): nxt.start() if nxt else len(text)]
    out = []
    for lm in _PR_PREV_LINE_RE.finditer(section):
        rest = lm.group("rest").strip()
        head = re.split(r"\s+[-—–]\s+", rest, maxsplit=1)[0].lower()
        status = next((key for word, key in _PR_PREV_WORDS if word in head), None)
        if status is None:
            continue
        sev = _PR_PREV_SEV_RE.search(rest)
        desc = rest[sev.end():] if sev else rest.split(" - ", 1)[-1]
        out.append({"id": f"P{len(out) + 1}",
                    "category": sev.group(1).lower() if sev else "",
                    "description": " ".join(desc.strip(" *-·:").split())[:300],
                    "status": status})
    return out


# ---- documents: statuses of the comments the previous review left open -----------
def doc_statuses(persona, open_list, statuses, repo="", path=""):
    """Status records for one persona's incremental review.

    `open_list` is [(severity, DR-id, line)] the previous review left open and
    `statuses` {DR-id: resolved|partial|open|withdrawn} the reviewer's verdicts.
    Resolved and withdrawn comments are not in the new findings, so they carry their
    severity, text and ID (P-AC2D5, the same the earlier review gave them when `repo`
    and `path` are the document's) from the earlier comment; the rest only mark a
    status."""
    out = []
    by_id = {fid.upper(): (sev, line) for sev, fid, line in open_list or ()}
    for fid, status in (statuses or {}).items():
        sev, line = by_id.get(fid.upper(), ("", ""))
        rec = {"persona": persona, "id": fid.upper(), "status": status,
               "category": (sev or "").lower()}
        if status in (RESOLVED, WITHDRAWN):
            rec["description"] = _doc_line_text(line)
            rec["uid"] = F.make_finding(
                fid.upper(), F.KIND_DOC, rec["category"], rec["description"],
                F._trace(repo=repo or None, path=path or None), persona=persona)["uid"]
        out.append(rec)
    return out


def _doc_line_text(line):
    parsed = F.parse_doc_findings(line or "")
    return parsed[0]["description"] if parsed else " ".join((line or "").split())[:300]


# ---- the panel ----------------------------------------------------------------------
def personas(data):
    """The document reviewer roles in a job's data, in the order they reviewed."""
    seen = []
    for f in (data or {}).get("findings") or []:
        p = f.get("persona")
        if p and p not in seen:
            seen.append(p)
    for s in (data or {}).get("statuses") or []:
        p = s.get("persona")
        if p and p not in seen:
            seen.append(p)
    return seen


def items(data, persona=None):
    """[{uid, id, category, type, description, status, where}] for the panel, most
    severe first; only `persona`'s when one is given. Every item has a "uid" (P-AC2D5):
    a job saved before PRISM gave findings one gets the one it would have had."""
    data = data or {}
    marks = {}
    extra = []
    for s in data.get("statuses") or []:
        if not isinstance(s, dict) or (persona and s.get("persona") != persona):
            continue
        status = s.get("status") if s.get("status") in STATUSES else OPEN
        if s.get("description") is not None and status in (RESOLVED, WITHDRAWN):
            extra.append({"uid": s.get("uid") if F.valid_uid(s.get("uid")) else "",
                          "id": str(s.get("id") or ""), "category": s.get("category") or "",
                          "type": "", "description": s.get("description") or "",
                          "status": status, "where": "", "persona": s.get("persona")})
        else:
            marks[str(s.get("id") or "").upper()] = status
    out = []
    found = [dict(f) for f in data.get("findings") or [] if isinstance(f, dict)]
    F.assign_uids(found)          # the whole job's, so IDs match across roles
    for f in found:
        if persona and f.get("persona") != persona:
            continue
        t = f.get("traceability") or {}
        where = t.get("section") or (
            f"{t['path']}:{t['line']}" if t.get("path") and t.get("line") else t.get("path"))
        out.append({"uid": f["uid"], "id": str(f.get("id") or ""),
                    "category": f.get("category") or "",
                    "type": f.get("type") or "", "description": f.get("description") or "",
                    "status": marks.get(str(f.get("id") or "").upper(), OPEN),
                    "where": where or "", "persona": f.get("persona")})
    seen = {i["id"].upper() for i in out}
    taken = {i["uid"] for i in out}
    for e in extra:
        if e["id"].upper() in seen:
            continue
        if not e["uid"] or e["uid"] in taken:
            basis, salt = "\x1f".join((e["id"], e["category"], e["description"])), 0
            e["uid"] = F.make_uid(basis)
            while e["uid"] in taken:
                salt += 1
                e["uid"] = F.make_uid(basis, salt)
        taken.add(e["uid"])
        out.append(e)
    rank = {c: n for n, c in enumerate(ORDER)}
    return sorted(out, key=lambda i: (rank.get(i["category"], len(ORDER)),
                                      STATUSES.index(i["status"])))


def label(item):
    """The panel's line for a finding: "[P-AC2DF] Scalability" - its ID and what kind of
    finding it is (a few of its words when the reviewer gave no kind)."""
    kind = _short_kind((item or {}).get("type")) or _words((item or {}).get("description"))
    uid = (item or {}).get("uid") or (item or {}).get("id") or ""
    return f"[{uid}] {kind}".rstrip() if uid else kind


def _short_kind(text):
    """The kind of a finding without the location the reviewer ran into it:
    "Compliance - commit messages (e.g." reads "Compliance"."""
    text = " ".join(str(text or "").split())
    return re.split(r"\s+[-–—]\s+|\s*[(,:;]", text, maxsplit=1)[0].strip()


def _words(text, limit=14):
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "…"


def groups(data, persona=None):
    """[(category, [item, ...])] in severity order; empty categories left out."""
    out = []
    for it in items(data, persona):
        if not out or out[-1][0] != it["category"]:
            out.append((it["category"], []))
        out[-1][1].append(it)
    return out


def counts(data, persona=None):
    """(open-or-partial, resolved-or-withdrawn) for the panel's heading."""
    its = items(data, persona)
    done = sum(1 for i in its if i["status"] in (RESOLVED, WITHDRAWN))
    return len(its) - done, done


# ---- finding a clicked finding in the output -----------------------------------------
_PR_MARK_RE = re.compile(r"^\s*[-*]\s*(?:\[P-[A-Z0-9]{5}\]\s*)?\*\*\[(critical|high|medium|low|nit)\]",
                         re.IGNORECASE)
_DOC_MARK_RE = re.compile(r"^\s*[-*]\s*(?:\[P-[A-Z0-9]{5}\]\s*)?\*\*\[(blocker|major|minor|suggestion)\]"
                          r"\s*(DR-\d+)\*\*", re.IGNORECASE)
KEY_CHARS = 48


def _norm(text):
    return " ".join(str(text or "").split()).lower()


def _key(item):
    """The start of a finding's text as it reads in the output, spacing evened out."""
    return _norm((item or {}).get("description"))[:KEY_CHARS]


def _is_mark_of(line, item):
    """True when `line` is a finding bullet of `item`'s severity (and DR id, for a
    document comment)."""
    cat = str((item or {}).get("category") or "").lower()
    m = _PR_MARK_RE.match(line)
    if m:
        return m.group(1).lower() == cat
    m = _DOC_MARK_RE.match(line)
    if m:
        fid = str((item or {}).get("id") or "").upper()
        return m.group(1).lower() == cat and (not fid.startswith("DR-")
                                               or m.group(2).upper() == fid)
    return False


def locate(text, items):
    """{uid: 1-based line} - the line of `text` (the job's OUTPUT) where each finding in
    `items` is reported, for the ones that can be found.

    A finding is found on the bullet line the reviewer wrote it on: one of its severity
    (and, for a document comment, its DR id) whose text holds the start of the
    finding's, spacing evened out (the output keeps the reviewer's own spacing, the
    finding has it collapsed). When the review was printed more than once the last
    copy wins - the final report comes last - and no two findings share a line, so two
    findings that begin alike ("Non-compliance with ...") each land on their own.
    Falls back to any line holding the text when no bullet does.

    Done in Python on purpose: Tk 8.6's own text search crashes the whole process with
    a segmentation fault on output that holds emoji (every verdict line does), which is
    how clicking a finding closed PRISM in v9.8."""
    if not text or not items:
        return {}
    lines = text.split("\n")
    norm = [_norm(ln) for ln in lines]
    used, out = set(), {}
    for strict in (True, False):
        for it in items:
            uid = (it or {}).get("uid")
            key = _key(it)
            if not uid or uid in out or not key:
                continue
            for n in range(len(lines) - 1, -1, -1):
                if n in used or key not in norm[n]:
                    continue
                if strict and not _is_mark_of(lines[n], it):
                    continue
                out[uid] = n + 1
                used.add(n)
                break
    return out


def find_line(text, item):
    """The 1-based line of `text` where `item` is reported, or None (see locate)."""
    return locate(text, [item]).get((item or {}).get("uid")) if item else None


def tag_position(line_text):
    """Where on a finding's output line its ID is shown: after the bullet ("- "), so the
    line reads "- [P-AC2D5] **[High] ...". The column, 0 for a line with no bullet."""
    m = re.match(r"^\s*[-*]\s+", line_text or "")
    return m.end() if m else 0
