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
def doc_statuses(persona, open_list, statuses):
    """Status records for one persona's incremental review.

    `open_list` is [(severity, DR-id, line)] the previous review left open and
    `statuses` {DR-id: resolved|partial|open|withdrawn} the reviewer's verdicts.
    Resolved and withdrawn comments are not in the new findings, so they carry their
    severity and text from the earlier comment; the rest only mark a status."""
    out = []
    by_id = {fid.upper(): (sev, line) for sev, fid, line in open_list or ()}
    for fid, status in (statuses or {}).items():
        sev, line = by_id.get(fid.upper(), ("", ""))
        rec = {"persona": persona, "id": fid.upper(), "status": status,
               "category": (sev or "").lower()}
        if status in (RESOLVED, WITHDRAWN):
            rec["description"] = _doc_line_text(line)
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
    """[{id, category, type, description, status, where}] for the panel, most severe
    first; only `persona`'s when one is given."""
    data = data or {}
    marks = {}
    extra = []
    for s in data.get("statuses") or []:
        if not isinstance(s, dict) or (persona and s.get("persona") != persona):
            continue
        status = s.get("status") if s.get("status") in STATUSES else OPEN
        if s.get("description") is not None and status in (RESOLVED, WITHDRAWN):
            extra.append({"id": str(s.get("id") or ""), "category": s.get("category") or "",
                          "type": "", "description": s.get("description") or "",
                          "status": status, "where": ""})
        else:
            marks[str(s.get("id") or "").upper()] = status
    out = []
    for f in data.get("findings") or []:
        if not isinstance(f, dict) or (persona and f.get("persona") != persona):
            continue
        t = f.get("traceability") or {}
        where = t.get("section") or (
            f"{t['path']}:{t['line']}" if t.get("path") and t.get("line") else t.get("path"))
        out.append({"id": str(f.get("id") or ""), "category": f.get("category") or "",
                    "type": f.get("type") or "", "description": f.get("description") or "",
                    "status": marks.get(str(f.get("id") or "").upper(), OPEN),
                    "where": where or ""})
    seen = {i["id"].upper() for i in out}
    out += [e for e in extra if e["id"].upper() not in seen]
    rank = {c: n for n, c in enumerate(ORDER)}
    return sorted(out, key=lambda i: (rank.get(i["category"], len(ORDER)),
                                      STATUSES.index(i["status"])))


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
def probes(item):
    """The strings that locate a finding's line in the output, most precise first."""
    out = []
    fid = str((item or {}).get("id") or "")
    if fid.upper().startswith("DR-"):
        out += [f"] {fid}**", f"**{fid}**"]
    desc = " ".join(str((item or {}).get("description") or "").split())
    if desc:
        out.append(desc[:40])
    return [p for p in out if p.strip()]


def find_line(text, wanted):
    """The 1-based number of the LAST line of `text` holding any of `wanted` (case
    ignored, most precise probe first), or None.

    Done in Python on purpose: Tk 8.6's own text search (`Text.search`, backwards and
    case-insensitive) crashes the whole process with a segmentation fault on output
    that holds emoji - every review's verdict line does - which is how clicking a
    finding closed PRISM in v9.8."""
    if not text or not wanted:
        return None
    lines = text.split("\n")
    for probe in wanted:
        low = probe.lower()
        for n in range(len(lines) - 1, -1, -1):
            if low in lines[n].lower():
                return n + 1
    return None
