"""Post a brief outcome summary to a Google Chat webhook, if one is
configured: one for pull-request reviews, and a separate one for document
reviews.

Stdlib only, and PRISM composes and sends this itself - no agent involved.
The content (verdict, impact, merged status) is already fully known by the
time the pipeline finishes, so an agent call here would only be one more
chance to hit a free-tier rate limit for zero benefit, the same reasoning
behind the PR-description write in orchestrator.py being direct too.

Deliberately free of Tkinter, in the same spirit as updater.py, so
orchestrator.py can use it without pulling in the UI.
"""
import html
import json
import re
import urllib.error
import urllib.request

from updater import _ssl_context

POST_TIMEOUT = 10


class _TryLater:
    """A post that failed and may safely be sent again: Chat turned it away (rate limit,
    server error) or it never left this machine. Counts as False, like any failed post."""

    def __bool__(self):
        return False


TRY_LATER = _TryLater()
_RETRY_STATUS = (429, 500, 502, 503, 504)

# Flat Material Symbols, not emoji: the same 2D style as the rest of Google Chat, and
# each shape distinct on its own (a tick, a speech-bubble note, a cross, a bar).
_VERDICT_ICON = {
    "approve": "check_circle", "approve-with-comments": "rate_review",
    "request-changes": "cancel", "block": "block",
}


def _icon(name):
    return {"materialIcon": {"name": name}}


def _row(label, text, icon=None):
    """One labelled fact, with a Material icon in front when there is one."""
    row = {"decoratedText": {"topLabel": label, "text": text}}
    if icon:
        row["decoratedText"]["startIcon"] = _icon(icon)
    return row

# The reviewer's own report already opens the verdict line with an emoji
# (see agents/pr-reviewer.md's "**Verdict:** ✅ Approve | ..." template), so
# verdict_raw arrives pre-glyphed. Strip it before prepending our own
# canonical glyph, or the card doubles up ("✅ ✅ Approve").
_LEADING_SYMBOL_RE = re.compile(r"^[^\w(]+\s*")


def _display_author(author_arn):
    """CodeCommit only gives us the author's IAM ARN - show the trailing
    user/role name rather than the full `arn:aws:iam::...` noise.
    """
    return author_arn.rsplit("/", 1)[-1] if author_arn else author_arn


# ---- what the review found, for the chat ----------------------------------------------
# The card carries a short read of the findings, so a developer sees what kind of
# problems there are without opening PRISM: how many of each severity, what kinds (the
# reviewer's own labels: Security, Gap, ...), and the few worst ones in a line each.
_SEVERITY_ORDER = ("critical", "high", "medium", "low", "nit",
                   "blocker", "major", "minor", "suggestion")
_SERIOUS = ("critical", "high", "blocker", "major")
TOP_ISSUES = 3
ISSUE_MAX = 110
TYPES_SHOWN = 5


def findings_counts(findings):
    """{category: count} from structured findings (findings.py), most severe first."""
    seen = {}
    for f in findings or ():
        cat = str((f or {}).get("category") or "").lower()
        if cat:
            seen[cat] = seen.get(cat, 0) + 1
    return {c: seen[c] for c in _SEVERITY_ORDER if c in seen}


def counts_line(counts):
    """"1 critical, 2 high, 3 medium" - or "No findings"."""
    plural = {"nit": "nits", "suggestion": "suggestions", "blocker": "blockers"}
    bits = [f"{n} {plural.get(c, c) if n != 1 else c}" for c, n in (counts or {}).items()]
    return ", ".join(bits) or "No findings"


def types_line(findings, limit=TYPES_SHOWN):
    """"Security 2, Performance 1" - the reviewer's labels by how often they occur."""
    seen = {}
    for f in findings or ():
        label = " ".join(str((f or {}).get("type") or "").split()).title()
        if label:
            seen[label] = seen.get(label, 0) + 1
    ranked = sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
    shown = ", ".join(f"{k} {n}" for k, n in ranked[:limit])
    return shown + (f" and {len(ranked) - limit} more" if len(ranked) > limit else "")


def _one_line(text, limit=ISSUE_MAX):
    text = " ".join(str(text or "").split())
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return (cut[:cut.rindex(" ")] if " " in cut[limit // 2:] else cut).rstrip(" ,;:-") + " …"


def top_issues(findings, limit=TOP_ISSUES):
    """The most severe findings (critical/high, blocker/major) as short lines."""
    rows = [f for f in findings or () if str((f or {}).get("category") or "").lower()
            in _SERIOUS]
    rows.sort(key=lambda f: _SEVERITY_ORDER.index(str(f["category"]).lower()))
    out = []
    for f in rows[:limit]:
        where = ((f.get("traceability") or {}).get("path") or "")
        where = where.replace("\\", "/").rsplit("/", 1)[-1]
        kind = " ".join(str(f.get("type") or "").split()).title()
        head = " · ".join(x for x in (kind, where) if x)
        out.append((str(f["category"]).title(), head, _one_line(f.get("description"))))
    return out


def issue_widgets(findings):
    """One row per most-serious finding: severity and what is wrong, kind and file beneath."""
    widgets = []
    for sev, head, text in top_issues(findings):
        row = {"startIcon": _icon("priority_high"), "wrapText": True,
               "text": f"<b>{_esc(sev)}</b> - {_esc(text)}"}
        if head:
            row["bottomLabel"] = head      # plain text in Chat: not escaped
        widgets.append({"decoratedText": row})
    return widgets


def findings_widgets(findings):
    """The card rows that summarise `findings` ([] when there are none to summarise)."""
    if not findings:
        return []
    widgets = [_row("Findings", _esc(counts_line(findings_counts(findings))), "bug_report")]
    kinds = types_line(findings)
    if kinds:
        widgets.append(_row("Types of issue", _esc(kinds), "category"))
    return widgets + issue_widgets(findings)


def mention_text(mention, what):
    """The line above a finished card: it @mentions whoever asked, so Chat notifies them.

    `mention` is a Chat user ("users/123", see valid_user); with none (a job started in
    PRISM itself) there is nobody to tell and no line."""
    if not valid_user(mention):
        return ""
    return f"<{mention}> {what}"



def build_card(repo_name, pr_id, do_review, verdict_raw=None, verdict_key=None,
              impact_score=None, merged=None, reason=None, author=None,
              source=None, dest=None, reviewer=None, ref=None, job_id=None, scale=None,
              approval=None, protected=None, partial=False, findings=None):
    """A small Google Chat card: one header line, a few widget rows.

    Kept to this shape deliberately - a card that scrolls off a phone screen
    defeats the point of a *brief* summary. The header identifies the PR
    itself (id, then repo) - outcome is a widget row, not the subtitle, so
    the header stays stable across a run's lifetime.
    """
    if merged:
        outcome, outcome_icon = "Merged", "merge"
    elif merged is False:
        outcome, outcome_icon = ("Not merged" + (f" - {reason}" if reason else "")), "block"
    else:
        outcome, outcome_icon = ("Unknown outcome" + (f" - {reason}" if reason else "")), \
            "help"

    widgets = [_row("Outcome", outcome, outcome_icon)]
    if source and dest:
        widgets.append({"decoratedText": {
            "topLabel": "Branches", "text": f"{source} → {dest}"}})
    if author:
        widgets.append({"decoratedText": {
            "topLabel": "Author", "text": _display_author(author)}})
    if reviewer:
        # Who ran the review, so the verdict below has a name behind it.
        widgets.append({"decoratedText": {"topLabel": "Reviewed by", "text": reviewer}})
    if not do_review:
        widgets.append({"decoratedText": {
            "topLabel": "Review", "text": "Skipped by configuration"}})
    elif verdict_raw:
        clean = _LEADING_SYMBOL_RE.sub("", verdict_raw).strip()
        widgets.append(_row("Verdict", clean, _VERDICT_ICON.get(verdict_key)))
        if impact_score:
            widgets.append({"decoratedText": {
                "topLabel": "Impact", "text": f"{impact_score}/10"}})
    else:
        widgets.append({"decoratedText": {
            "topLabel": "Review", "text": "No verdict parsed"}})

    sections = [{"widgets": widgets}]
    found = findings_widgets(findings) if do_review else []
    if found:
        sections.append({"header": "What the review found", "widgets": found})
    tail = []
    note = approval_note(scale, approval, impact_score, protected, partial)
    if note:
        # A flat Material warning icon, like the card's other icons - not an emoji.
        tail.append({"decoratedText": {"startIcon": _icon("warning"), "text": _esc(note),
                                       "wrapText": True}})
    if job_id:
        # The job's ID, as on a document card: what to search the job list for.
        tail.append({"textParagraph": {
            "text": f'<font color="#5f6368">Job ID {_esc(job_id)}</font>'}})
    if tail:
        sections.append({"widgets": tail})
    return {
        # `ref` names a GitLab merge request ("MR !12"); a pull request is "PR #12".
        "header": {"title": ref or f"PR #{pr_id}", "subtitle": repo_name},
        "sections": sections,
    }


def approval_note(scale=None, approval=None, impact=None, protected=None, partial=False):
    """The card's note on a change that needs a person to approve its merge, or "".

    `approval` is "approved", "not-approved", "unasked", "needed" or None (see
    orchestrator._approval_state). A large change is always flagged. `protected` is
    why the destination branch needs a person's approval ("main is a protected
    branch"), if it does.
    """
    large = scale == "large"
    score = f"{impact}/10" if impact else ""
    if large:
        head = "Large or expensive change" + (f" (impact {score})" if score else "")
    elif protected and approval:
        head = f"Protected branch ({protected})"
    elif partial and approval:
        head = "Review cut short (parts of the pull request were not examined)"
    elif approval in ("approved", "not-approved", "unasked"):
        head = "High impact" + (f" ({score})" if score else "")
    else:
        return ""
    tail = {"approved": "a person approved the merge",
            "not-approved": "a person did not approve the merge, so it was not merged",
            "unasked": "it needs a person's approval and nobody was there to give it, so it "
                       "was not merged",
            "needed": "it is merged only after a person approves it"}.get(approval, "")
    return head + (f": {tail}." if tail else ".")


# A Google Chat thread, as the chat bot hands it over in a queued request.
_THREAD_RE = re.compile(r"^spaces/[A-Za-z0-9_-]{1,128}/threads/[A-Za-z0-9_-]{1,128}$")
# A Chat user, for an @mention: "users/123456789".
_USER_RE = re.compile(r"^users/[0-9]{1,40}$")


def valid_thread(thread):
    return isinstance(thread, str) and bool(_THREAD_RE.match(thread))


def valid_user(user):
    return isinstance(user, str) and bool(_USER_RE.match(user))


def _send(webhook_url, message, emit, what, thread=""):
    """POST one message. Best-effort, never raises; True when Google Chat accepted it,
    else False, or TRY_LATER when sending it again cannot post it twice.

    With `thread` (a queued request's chat thread) the message answers in that thread,
    so whoever asked sees it under their own request. A webhook can only answer in its
    own space: should Chat refuse the thread, the message is posted again without it.
    """
    url = webhook_url
    body = dict(message)
    if valid_thread(thread):
        url += ("&" if "?" in url else "?") + \
            "messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
        body["thread"] = {"name": thread}
    req = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"), method="POST",
        headers={"Content-Type": "application/json; charset=UTF-8"})
    try:
        with urllib.request.urlopen(req, timeout=POST_TIMEOUT, context=_ssl_context()):
            pass
    except urllib.error.HTTPError as exc:
        if "thread" in body and exc.code in (400, 403, 404):
            return _send(webhook_url, message, emit, what)
        if emit:
            emit(f"⚠ Google Chat rejected the notification "
                 f"({exc.code}: {exc.reason}).")
        return TRY_LATER if exc.code in _RETRY_STATUS else False
    except urllib.error.URLError as exc:      # no network, DNS, refused: nothing was sent
        if emit:
            emit(f"⚠ Could not post to Google Chat: {exc}")
        return TRY_LATER
    except Exception as exc:  # noqa: BLE001
        if emit:
            emit(f"⚠ Could not post to Google Chat: {exc}")
        return False
    if emit:
        emit(f"▸ Posted {what} to Google Chat.")
    return True


def _post(webhook_url, card, card_id, emit, what, thread="", text=""):
    message = {"cardsV2": [{"cardId": card_id, "card": card}]}
    if text:
        message["text"] = text
    return bool(_send(webhook_url, message, emit, what, thread))


def post_message(webhook_url, message, emit=None, thread="", what="a message"):
    """Best-effort POST of a ready-made Chat message (text and/or cardsV2). Never raises.
    A failure that is worth another try comes back as TRY_LATER (which is falsy)."""
    if not webhook_url or not message:
        return False
    return _send(webhook_url, dict(message), emit, what, thread)


def post_text(webhook_url, text, emit=None, thread="", what="a message"):
    """Best-effort POST of a plain text message (Chat formatting, @mentions). Never raises."""
    if not webhook_url or not (text or "").strip():
        return False
    return bool(_send(webhook_url, {"text": text}, emit, what, thread))


def post_summary(webhook_url, emit=None, **card_kwargs):
    """Best-effort POST of the summary card. Never raises.

    A notification is a courtesy, not part of the review - a webhook that is
    misconfigured, offline, or rate-limited must never take down a run that
    otherwise completed (or fail one that hadn't), so every failure mode
    here is swallowed and only reported through `emit`.
    """
    if not webhook_url:
        return False
    thread = card_kwargs.pop("thread", "")
    mention = card_kwargs.pop("mention", "")
    ref = card_kwargs.get("ref") or f"PR #{card_kwargs.get('pr_id')}"
    card = build_card(repo_name=card_kwargs.pop("repo_name"),
                      pr_id=card_kwargs.pop("pr_id"),
                      do_review=card_kwargs.pop("do_review"), **card_kwargs)
    return _post(webhook_url, card, "prism-summary", emit, "summary", thread,
                 text=mention_text(mention, f"your review of {ref} has finished."))


# ---- document reviews ----------------------------------------------------------

# The card is three parts (FR-CARD) and stays compact: the decision and its owner, a
# short summary, and the documents - then a one-line note on why, and a footer. Each
# repository shows at most this many document lines, then "and N more"; the job screen
# still lists every document.
DOC_LINES_PER_REPO = 5
REPO_NAME_MAX = 40          # longer names show their last path segment
BRANCH_MAX = 60             # longer branches keep their start and end
NOTE_MAX = 160              # the note is a sentence or two, never cut mid-word

# The decision as a flat Material icon - a tick, a cross, or a pending sign for a
# decision that waits for a person - and what it means.
_DOC_ICON = {"approve": "check_circle", "request-changes": "cancel",
             "manual-approval": "pending"}
_DOC_MEANING = {"approve": "Work may start", "request-changes": "Work may not start",
                "manual-approval": "Manual approval needed"}
_SEVERITIES = ("Blocker", "Major", "Minor", "Suggestion")
_RAISED_PREFIX = "Raised to 8/10 because the change is large or expensive"


def _esc(text):
    """Google Chat reads a small HTML subset in card text; file names, branches and the
    owner must be shown as text, never taken as tags or entities."""
    return html.escape(str(text), quote=False)


def _decision(key):
    return key if key in _DOC_ICON else "request-changes"


def short_repo(name):
    """A repository name of more than REPO_NAME_MAX characters, by its last path segment."""
    name = str(name or "")
    if len(name) > REPO_NAME_MAX:
        return name.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1] or name
    return name


def short_branch(name):
    """A branch of more than BRANCH_MAX characters keeps its start and end."""
    name = str(name or "")
    if len(name) <= BRANCH_MAX:
        return name
    keep = (BRANCH_MAX - 1) // 2
    return name[:keep] + "…" + name[-keep:]


def comment_counts_text(counts):
    """"1 blocker, 2 major, 1 minor" - zero counts left out."""
    counts = counts or {}
    plural = {"Blocker": "blockers", "Suggestion": "suggestions"}
    bits = [f"{counts[s]} {plural.get(s, s.lower()) if counts[s] != 1 else s.lower()}"
            for s in _SEVERITIES if counts.get(s)]
    return ", ".join(bits) or "No comments"


def short_reason(text, limit=NOTE_MAX):
    """The impact reason in a sentence: PRISM's "raised" preamble dropped, the first
    sentence kept, and a long one shortened at a clause or word boundary - never cut
    off with an ellipsis."""
    text = " ".join(str(text or "").split())
    if text.startswith(_RAISED_PREFIX):
        text = text.split(": ", 1)[1] if ": " in text else ""
    text = text.strip(" .;:\u2014-")
    first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0].rstrip(".")
    if len(first) <= limit:
        return first
    cut = first[:limit]
    for sep in ("; ", ", ", " - ", " - "):
        if sep in cut[limit // 2:]:
            return cut[:cut.rindex(sep)].rstrip(" ,;\u2014-")
    return cut[:cut.rindex(" ")] if " " in cut else cut


def _fact(label, value):
    return {"decoratedText": {"topLabel": label, "text": _esc(value), "wrapText": True}}


def _pair(left, right):
    """Two facts side by side - one line of the summary where columns are available."""
    items = [w for w in (left, right) if w]
    if len(items) == 1:
        return items[0]
    return {"columns": {"columnItems": [
        {"horizontalSizeStyle": "FILL_AVAILABLE_SPACE", "horizontalAlignment": "START",
         "verticalAlignment": "TOP", "widgets": [w]} for w in items]}}


def build_doc_card(persona, owner="", reviewer="", decision="", impact=None,
                   impact_reason="", counts=None, targets=(), job_id=None, outcome=None,
                   not_reviewed=0, decision_reason="", reviews=(), findings=None):
    """The card for one document review.

    1. Decision - title, the owner as the subtitle, and the decision as an icon with
       what it means (a tick: work may start; a cross: work may not start; a pending
       sign: manual approval needed, a person decides).
    2. Summary - reviewer role and who ran it, comment counts, impact (N/10).
    3. Documents - per repository a one-line heading (role, short repository name,
       branch), then one line per document: its decision icon and file name, with the
       parent folder beneath only where two documents in the card share a name.
    Then a short note on why (the decision's reason and the impact's), and a footer line
    with the job ID, what happened to the comments, and any document not reviewed.

    `targets` is a list of dicts: {"label", "role", "repo", "branch", "documents": [
    {"file", "folder", "verdict_key"}]}.

    `reviews` (a Comprehensive review) is one dict per reviewer role, in order:
    {"persona", "verdict_key", "decision", "counts", "impact"}. Each gets its own line
    under "Reviews by role", so the three outcomes are seen apart; the decision above is
    the worst of them.
    """
    decision = _decision(decision)
    header = {"title": "Document review"}
    if owner:
        # Header text is plain text in Chat, so it is not escaped.
        header["subtitle"] = f"Owner: {owner}"

    summary = [{"decoratedText": {"startIcon": _icon(_DOC_ICON[decision]),
                                  "text": f"<b>{_DOC_MEANING[decision]}</b>"}},
               _pair(_fact("Reviewer role", persona or "?"),
                     _fact("Reviewed by", reviewer) if reviewer else None),
               _pair(_fact("Comments", comment_counts_text(counts)),
                     _fact("Impact", f"{impact}/10") if impact else None)]

    targets = [t for t in (targets or []) if t.get("documents")]
    names = [d.get("file") or "" for t in targets for d in t["documents"]]
    shared = {n for n in names if names.count(n) > 1}
    docs = []
    for t in targets:
        repo, branch = short_repo(t.get("repo")), short_branch(t.get("branch"))
        place = " · ".join(x for x in (repo, branch) if x) or t.get("label") or ""
        if len(targets) > 1:
            label = {"BE": "Backend", "FE": "Frontend"}.get(t.get("role"), t.get("label") or "")
            place = f"{label} · {place}" if label and label != place else place
        docs.append({"decoratedText": {"text": f"<b>{_esc(place)}</b>", "wrapText": True}})
        listed = list(t["documents"])
        for d in listed[:DOC_LINES_PER_REPO]:
            name = d.get("file") or "?"
            row = {"startIcon": _icon(_DOC_ICON[_decision(d.get("verdict_key"))]),
                   "text": _esc(name), "wrapText": True}
            if name in shared:
                # Plain text in Chat: not escaped.
                row["bottomLabel"] = "in " + (d.get("folder") or "the top folder")
            docs.append({"decoratedText": row})
        if len(listed) > DOC_LINES_PER_REPO:
            docs.append({"decoratedText": {
                "text": f"and {len(listed) - DOC_LINES_PER_REPO} more"}})

    note = ". ".join(x for x in (
        (decision_reason or "").strip().rstrip("."),
        (f"Impact {impact}/10: {short_reason(impact_reason)}"
         if impact and short_reason(impact_reason) else "")) if x)
    foot = []
    if job_id:
        foot.append(f"Job ID {job_id}")
    if outcome:
        foot.append(str(outcome))
    if not_reviewed:
        foot.append(f"{not_reviewed} document{'' if not_reviewed == 1 else 's'} "
                    f"could not be reviewed")
    by_role = []
    for rv in reviews or ():
        bits = [rv.get("decision") or "", comment_counts_text(rv.get("counts")),
                f"impact {rv['impact']}/10" if rv.get("impact") else ""]
        by_role.append({"decoratedText": {
            "startIcon": _icon(_DOC_ICON[_decision(rv.get("verdict_key"))]),
            "text": f"<b>{_esc(rv.get('persona') or '?')}</b>",
            # Plain text in Chat: not escaped.
            "bottomLabel": " · ".join(b for b in bits if b), "wrapText": True}})
    sections = [{"widgets": summary}]
    kinds = types_line(findings)
    if kinds:
        summary.append(_row("Types of issue", _esc(kinds), "category"))
    issues = issue_widgets(findings)
    if issues:
        sections.append({"header": "Most serious comments", "widgets": issues})
    if by_role:
        sections.append({"header": "Reviews by role", "widgets": by_role})
    if docs:
        sections.append({"header": "Documents", "widgets": docs})
    tail = []
    if note:
        tail.append({"textParagraph": {"text": _esc(note + ".")}})
    if foot:
        tail.append({"textParagraph": {
            "text": f'<font color="#5f6368">{_esc(" · ".join(foot))}</font>'}})
    if tail:
        sections.append({"widgets": tail})
    return {"header": header, "sections": sections}


def post_doc_summary(webhook_url, emit=None, **card_kwargs):
    """Best-effort POST of the document-review card. Never raises, like post_summary."""
    if not webhook_url:
        return False
    thread = card_kwargs.pop("thread", "")
    mention = card_kwargs.pop("mention", "")
    try:
        card = build_doc_card(**card_kwargs)
    except Exception as exc:  # noqa: BLE001 - a malformed notice must not fail a finished review
        if emit:
            emit(f"⚠ Could not build the Google Chat notification: {exc}")
        return False
    return _post(webhook_url, card, "prism-doc-summary", emit, "document review summary",
                 thread, text=mention_text(mention, "your document review has finished."))


# ---- a run that could not be done ----------------------------------------------
# A run that fails because of the request or the repository - the pull request or a
# branch is not there, access is refused, the branches conflict, a Jira ticket cannot
# be read - is news for whoever asked: they are the one who can fix it. A failure of
# PRISM itself (the engine, the model, this machine's set-up, a bug) is not: it is
# shown to the person running PRISM in the job, and is no business of the chat.

# Checked first: wording that means the failure is PRISM's own, whatever else it says.
_OWN_FAILURE = re.compile(
    r"review run failed|engine|opencode|bundled agent|\bagent\b|prism doctor|"
    r"aws cli \(`aws`\) was not found|local clone path not found|"
    r"no choice recorded|unsupported host|could not write a review copy|"
    r"too many review copies|refusing to write|did not examine", re.I)

# (what the chat is told, wording that shows it). First match wins.
_REQUEST_FAILURES = (
    ("The pull request was not found",
     re.compile(r"pullrequestdoesnotexist|pull ?request\S* (?:\S+ )?(?:does not exist|"
                r"was not found|not found)|merge request\S* (?:\S+ )?not found", re.I)),
    ("The repository was not found",
     re.compile(r"repositorydoesnotexist|repository\S* (?:\S+ )?(?:does not exist|"
                r"was not found)|404 project not found", re.I)),
    ("A branch was not found",
     re.compile(r"couldn'?t find remote ref|could not find remote ref|no longer exists|"
                r"branch\S* (?:'[^']*' )?(?:was )?not found|unknown revision|"
                r"invalid reference|not a valid ref|not our ref", re.I)),
    ("Access was refused",
     re.compile(r"accessdenied|access denied|not authori[sz]ed|unauthori[sz]ed|"
                r"permission denied|forbidden|\b40[13]\b|credentials|expiredtoken|"
                r"token has expired|security token", re.I)),
    ("The branches conflict",
     re.compile(r"merge conflict|\bconflict", re.I)),
    ("A Jira ticket could not be read",
     re.compile(r"\bjira\b", re.I)),
    ("The documents or requirements could not be read",
     re.compile(r"pre-flight check failed|no document could be|requirement folder", re.I)),
    ("The pull request's code could not be fetched",
     re.compile(r"could not fetch|fetch timed out|could not resolve host", re.I)),
)

_SECRETS = (
    (re.compile(r"(https?://)[^/\s:@]+:[^/\s@]+@"), r"\1"),          # user:pass@ in a URL
    (re.compile(r"\bglpat-[\w-]{10,}"), "<redacted>"),                # GitLab tokens
    (re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"), "<redacted>"),     # AWS key ids
    (re.compile(r"(?i)\b(token|password|secret|authorization)\b(\s*[=:]\s*)\S+"),
     r"\1\2<redacted>"),
    (re.compile(r"(?:/home|/Users)/[^/\s]+|[A-Za-z]:\\Users\\[^\\\s]+"), "~"),
)
PROBLEM_MAX = 500


def request_problem(exc):
    """(headline, detail) for a failure the requester should hear about, else None.

    Only an ordinary RuntimeError - how PRISM reports a failure it understood - counts;
    any other exception is a bug in PRISM, and a stop is not a failure.
    """
    if not isinstance(exc, RuntimeError) or type(exc).__name__ in ("Cancelled",
                                                                    "NothingToReview"):
        return None
    text = str(exc or "")
    if not text.strip() or _OWN_FAILURE.search(text):
        return None
    for headline, pattern in _REQUEST_FAILURES:
        if pattern.search(text):
            return headline, clean_problem(text)
    return None


def clean_problem(text, limit=PROBLEM_MAX):
    """The error as the chat may see it: no credentials, no home folders, short."""
    text = str(text or "")
    for pattern, repl in _SECRETS:
        text = pattern.sub(repl, text)
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    text = " ".join(lines)
    return text if len(text) <= limit else text[:limit - 1].rsplit(" ", 1)[0] + " …"


def build_failure_card(title, subtitle, headline, detail, reviewer=None, job_id=None,
                       source=None, dest=None):
    """A card that cannot be mistaken for a verdict: what was asked, that it could
    not be done, why, and the job to look at."""
    widgets = [_row("Not reviewed", headline, "error")]
    if source and dest:
        widgets.append({"decoratedText": {"topLabel": "Branches",
                                          "text": _esc(f"{source} → {dest}")}})
    if reviewer:
        widgets.append({"decoratedText": {"topLabel": "Run by", "text": _esc(reviewer)}})
    widgets.append({"textParagraph": {"text": _esc(detail)}})
    tail = [{"textParagraph": {"text": "Nothing was reviewed, written or merged. Fix the "
                                       "cause and ask again (or retry the job)."}}]
    if job_id:
        tail.append({"textParagraph": {
            "text": f'<font color="#5f6368">Job ID {_esc(job_id)}</font>'}})
    return {"header": {"title": title, "subtitle": subtitle},
            "sections": [{"widgets": widgets}, {"widgets": tail}]}


def post_failure(webhook_url, exc, emit=None, thread="", mention="", **card_kwargs):
    """Tell the chat a run could not be done, when the cause is the request's.

    Best-effort and never raises, like every post here; True only when a card was
    accepted. A failure of PRISM's own posts nothing (see request_problem).
    """
    if not webhook_url:
        return False
    try:
        found = request_problem(exc)
        if found is None:
            return False
        card = build_failure_card(headline=found[0], detail=found[1], **card_kwargs)
    except Exception as e:  # noqa: BLE001
        if emit:
            emit(f"⚠ Could not build the Google Chat notification: {e}")
        return False
    return _post(webhook_url, card, "prism-failure", emit, "the failure", thread,
                 text=mention_text(mention, "your review could not be done."))
