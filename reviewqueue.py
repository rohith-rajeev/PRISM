"""Review requests from a shared, guarded SQS queue ("Reviews from the queue").

A Google Chat bot (or any producer holding the signing key) puts review
requests on one FIFO queue; every PRISM with the setting on takes them one at a
time, as it has room, and runs each as an ordinary job. Many PRISMs on many
machines share the work this way, and each request is reviewed once.

    chat bot ──signed request──▶ SQS FIFO queue ──▶ PRISM (any designated user)
                                                     └─ ordinary PR / document job

The request contract (envelope, signature, payload) is in docs/REVIEW_QUEUE.md.
The queue and the producer are provisioned outside this repository.

Design rules, all about not disturbing the rest of PRISM:

* Off by default. No thread calls AWS unless the person turned it on in Settings,
  saved a queue ARN and a signing key, and told PRISM which clones to use.
* Nothing unsigned runs. Each message body is an envelope whose payload is
  signed with HMAC-SHA256 under a key handed out offline. A message that does
  not verify is never acted on - whoever managed to put it on the queue. The
  queue itself should also be locked to designated IAM principals.
* Not a second pipeline. A request becomes jobs.JobSpec / docreview.DocJobSpec
  jobs exactly like the New-job forms make, with every gate intact. This module
  only decides whether to take a request and when to remove it from the queue.
* At-least-once, never silently lost: a request is removed from the queue only
  when its jobs here have finished (or a person stopped them). While they run,
  PRISM keeps the message hidden from other clients (a heartbeat); when PRISM
  closes, it hands unfinished requests straight back to the queue.
* Tk-free and stdlib only (the AWS CLI does the AWS calls), so it is unit-tested
  headlessly - like codegen_bridge.py, whose threading rule it follows: only
  the UI thread creates or reads jobs (QueueConsumer.pump).
"""
import base64
import collections
import functools
import hashlib
import hmac
import html
import json
import os
import queue
import re
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

import socket

import config
import docreview as DR
import gitlab as GL
import gdocs as GDOCS
import jiraread as JIRA
import jobs as J
import notifier
from orchestrator import REGION_DEFAULT, _utf8_env

# ---- the contract -----------------------------------------------------------------
ENVELOPE_KIND = "prism.review-request"
VERSION = 1
ALGORITHM = "HMAC-SHA256"
# Signed together with the payload so a signature made for anything else - another
# protocol, another version - can never verify as a review request.
SIGNING_CONTEXT = b"prism.review-request.v1\n"

TYPE_PR = "pr-review"
TYPE_DOC = "doc-review"
TARGETS = ("BE", "FE")
TARGET_LABELS = {"BE": "Backend", "FE": "Frontend"}

MIN_KEY_CHARS = 32
MAX_BODY_BYTES = 64 * 1024
DEFAULT_TTL = 24 * 3600            # a request with no expires_at lives this long
MAX_TTL = 7 * 24 * 3600            # and none may claim to live longer
CLOCK_SKEW = 300                   # tolerated difference between the bot's clock and ours
MAX_FILES = 40
MAX_NAME = 120
MAX_NOTES = 2000                   # characters of notes and decisions with a request

_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_ARN_RE = re.compile(r"^arn:(aws[a-z-]*):sqs:([a-z]{2}(?:-[a-z]+)+-\d):(\d{12}):"
                     r"([A-Za-z0-9_-]{1,75}(?:\.fifo)?)$")

# ---- how a client takes work ------------------------------------------------------
# At most this many requests from the queue are held by one PRISM at a time, and a new
# one is taken only while a job slot (jobs.MAX_PARALLEL_JOBS, 2) is free. So a client
# runs two single-repository requests side by side, or one Backend + Frontend pull
# request (two jobs) - never more reviews at once than the rate limits allow, and
# never work hoarded here while colleagues' PRISMs sit idle.
MAX_REQUESTS = 2
# A taken request stays hidden from other clients this long, and the hold is renewed
# every HEARTBEAT while this PRISM works on it - from a background thread, so a busy
# window does not let it lapse. Short on purpose: a PRISM that is killed (force-quit, a
# crash, a laptop shut) cannot hand back what it held, and the request then waits out
# the rest of the hold before anyone else can take it - up to 15 minutes before v10.1.
VISIBILITY = 300
HEARTBEAT = 60
RELEASE_DELAY = 120                # a request this client cannot take goes back after this
# A request of a kind this client does not take (Set up → "Take"): handed back sooner,
# so a colleague who takes that kind gets it quickly. Only happens on a queue that
# carries both kinds; with a separate document queue a client never even sees them.
NOT_ACCEPTED_DELAY = 20
POLL_WAIT = 20                     # SQS long poll
POST_RETRY_DELAYS = (3, 10, 30, 90)  # a chat post worth another try: seconds before each one
DELETE_RETRY = 15                  # a finished request whose delete failed is retried this often
ERROR_BACKOFF = 30                 # after a failed receive (no credentials, no access...)
AWS_TIMEOUT = 60
# A request this client cannot take goes back for longer each time it comes round
# (delay x the receive count, up to the cap). Every receive counts toward the queue's
# dead-letter limit, so a request waiting for a colleague who is busy must not be
# bounced every two minutes until it is dropped.
RELEASE_CAP = 900
NOT_ACCEPTED_CAP = 300
# A request this PRISM ran and failed on goes back at once, for another PRISM; should it
# come back here it is not run again but handed on (see QueueConsumer._take).
REQUEUE_DELAY = 30
# Reasons this PRISM can never act on whatever the wait (bad signature, a different key, a
# version it cannot read). Another PRISM may still be able to, so they too are handed back,
# never deleted; they are not announced in the chat either (nothing the requester can do).
POISON = ("bad-signature", "other-key", "bad-envelope", "unsupported")
# From this receive on, a request nobody could take is announced in its chat thread, once:
# it stays queued for a reviewer who is set up for it, but the requester should know.
WARN_RECEIVES = 4
DELETE_GIVE_UP = 3600              # stop retrying a delete after this long
SEEN_PATH = config.CONFIG_DIR / "queue-done.json"
MAX_SEEN = 2000

# The signing key lives in its own file, readable only by this user - never in
# config.json, which is shown in support requests and copied between machines.
KEY_PATH = config.CONFIG_DIR / "queue-signing.key"
KEY_ENV = "PRISM_QUEUE_KEY"


class Rejected(Exception):
    """A message this client will not act on.

    `final` says what to do with it: True removes it from the queue (every client
    would refuse it the same way - expired, malformed after a valid signature);
    False hands it back so another client may take it, or so it reaches the
    dead-letter queue after the queue's receive limit (a bad signature, a request
    for a repository this machine is not set up for).
    """

    def __init__(self, code, message, final=False):
        super().__init__(message)
        self.code, self.message, self.final = code, message, final


# ---- the signing key ----------------------------------------------------------------
def clean_key(text):
    return "".join((text or "").split())


def key_problem(key):
    """Why a key cannot be used, or None."""
    key = clean_key(key)
    if not key:
        return "No signing key saved."
    if len(key) < MIN_KEY_CHARS:
        return f"The signing key is too short (it needs at least {MIN_KEY_CHARS} characters)."
    return None


def key_id(key):
    """A short public fingerprint of the key, carried on every message.

    Lets a client tell "signed with a different key" (someone rotated it and this
    machine has the old one) from "forged", without revealing anything usable.
    """
    return hashlib.sha256(clean_key(key).encode("utf-8")).hexdigest()[:12]


def get_key():
    """The saved signing key, or ""; PRISM_QUEUE_KEY overrides the file."""
    env = clean_key(os.environ.get(KEY_ENV))
    if env:
        return env
    try:
        return clean_key(KEY_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - no file is the normal "not set" state
        return ""


def set_key(text):
    """Save the key (0600), or remove it when `text` is empty. ValueError if unusable."""
    key = clean_key(text)
    if not key:
        try:
            KEY_PATH.unlink()
        except FileNotFoundError:
            pass
        return ""
    problem = key_problem(key)
    if problem:
        raise ValueError(problem)
    KEY_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = KEY_PATH.with_suffix(".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(key)
    os.replace(str(tmp), str(KEY_PATH))
    return key


# ---- envelope -----------------------------------------------------------------------
def signature(key, payload_text):
    mac = hmac.new(clean_key(key).encode("utf-8"),
                   SIGNING_CONTEXT + payload_text.encode("utf-8"), hashlib.sha256)
    return base64.urlsafe_b64encode(mac.digest()).decode("ascii").rstrip("=")


def make_envelope(key, payload):
    """The message body for `payload` (a dict), signed. What a producer sends."""
    text = json.dumps(payload, separators=(",", ":"), sort_keys=True, ensure_ascii=False)
    return json.dumps({"kind": ENVELOPE_KIND, "v": VERSION, "alg": ALGORITHM,
                       "kid": key_id(key), "payload": text, "sig": signature(key, text)},
                      separators=(",", ":"))


def open_envelope(body, key):
    """The verified payload dict of a message body, or raise Rejected.

    Nothing in the payload is read before its signature is checked: the payload is
    carried as the exact text that was signed, so there is no re-serialising to
    get wrong and nothing to trust early.
    """
    if not isinstance(body, str) or len(body.encode("utf-8")) > MAX_BODY_BYTES:
        raise Rejected("bad-envelope", "The message is not a PRISM review request.")
    try:
        env = json.loads(body)
    except ValueError:
        raise Rejected("bad-envelope", "The message is not JSON.") from None
    if not isinstance(env, dict) or env.get("kind") != ENVELOPE_KIND:
        raise Rejected("bad-envelope", "The message is not a PRISM review request.")
    if env.get("v") != VERSION or env.get("alg") != ALGORITHM:
        raise Rejected("unsupported", f"This PRISM reads version {VERSION} "
                       f"({ALGORITHM}) requests only - update PRISM.")
    payload_text, sig = env.get("payload"), env.get("sig")
    if not isinstance(payload_text, str) or not isinstance(sig, str):
        raise Rejected("bad-envelope", "The request has no payload or no signature.")
    if env.get("kid") not in (None, key_id(key)):
        raise Rejected("other-key", "Signed with a different key than the one saved here "
                       "(was the key changed?). Not run.")
    if not hmac.compare_digest(sig.encode("ascii", "replace"),
                               signature(key, payload_text).encode("ascii")):
        raise Rejected("bad-signature", "The signature does not verify. Not run.")
    try:
        payload = json.loads(payload_text)
    except ValueError:
        raise Rejected("bad-payload", "The signed payload is not JSON.", final=True) from None
    if not isinstance(payload, dict):
        raise Rejected("bad-payload", "The signed payload is not an object.", final=True)
    return payload


# ---- payload ------------------------------------------------------------------------
@dataclass(frozen=True)
class PrItem:
    target: str
    pr_id: str


@dataclass(frozen=True)
class DocItem:
    target: str
    branch: str
    files: tuple


@dataclass(frozen=True)
class Request:
    request_id: str
    type: str
    issued_at: int
    expires_at: int
    requested_by: str = ""
    pull_requests: tuple = ()          # of PrItem
    documents: tuple = ()              # of DocItem
    owner: str = ""
    persona: str = ""
    # Optional, all signed with the rest: the Google Chat thread the request was made in
    # (the "picked up" notice and the finished card answer there), the requester's Chat
    # user (to @mention them), and the Jira tickets and Google Docs a document review is
    # checked against (Google Docs by document id).
    chat_thread: str = ""
    requested_by_id: str = ""
    jira_ids: tuple = ()
    gdoc_ids: tuple = ()
    # Notes and decisions the requester wrote with the request: steer the review as custom
    # instructions (see clean_notes).
    notes: str = ""

    @property
    def summary(self):
        if self.type == TYPE_PR:
            what = ", ".join(f"{i.target} #{i.pr_id}" for i in self.pull_requests)
            return f"PR review {what}"
        n = sum(len(d.files) for d in self.documents)
        return (f"document review ({n} file{'' if n == 1 else 's'}, "
                + ", ".join(d.target for d in self.documents) + ")")


def _bad(message):
    # Signed but wrong: every client would refuse it, so it leaves the queue.
    return Rejected("bad-request", message, final=True)


def _int(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad(f"{name} must be a Unix time in seconds.")
    return int(value)


def _target(value):
    t = str(value or "").strip().upper()
    t = {"BACKEND": "BE", "FRONTEND": "FE"}.get(t, t)
    if t not in TARGETS:
        raise _bad(f"target must be one of {', '.join(TARGETS)}.")
    return t


def _branch(value):
    b = str(value or "").strip() if isinstance(value, str) else ""
    if (not b or len(b) > 200 or b.startswith(("-", "/", "refs/")) or ".." in b
            or any(c.isspace() or c in "~^:?*[\\" or ord(c) < 32 for c in b)):
        raise _bad(f"{b or 'branch'!s} is not a valid branch name.")
    return b


def _file(value):
    f = str(value or "").strip().replace("\\", "/") if isinstance(value, str) else ""
    parts = [p for p in f.split("/") if p not in ("", ".")]
    if (not parts or f.startswith("/") or re.match(r"^[A-Za-z]:", f) or ".." in parts
            or ".git" in parts or parts[0].startswith("-") or len(f) > 500
            or any(ord(c) < 32 for c in f)):
        raise _bad(f"{f or 'file'!s} is not a path inside the repository.")
    return "/".join(parts)


def clean_notes(value):
    """The requester's notes as custom instructions: text only, control characters gone,
    at most MAX_NOTES characters. A wrong type or an empty value is no notes, not an error:
    notes only steer the review, they never decide what is reviewed."""
    if not isinstance(value, str):
        return ""
    text = "".join(c for c in value.replace("\r\n", "\n").replace("\r", "\n")
                   if c == "\n" or c == "\t" or ord(c) >= 32)
    text = "\n".join(line.rstrip() for line in text.strip().split("\n"))
    return text[:MAX_NOTES].rstrip()


def parse_payload(data, now=None):
    """A Request from a verified payload, or raise Rejected (final)."""
    now = time.time() if now is None else now
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or not _ID_RE.match(request_id):
        raise _bad("request_id is required (letters, digits, . _ : - only, up to 128).")
    kind = data.get("type")
    if kind not in (TYPE_PR, TYPE_DOC):
        raise _bad(f"type must be {TYPE_PR} or {TYPE_DOC}.")
    issued = _int(data.get("issued_at"), "issued_at")
    expires = _int(data.get("expires_at", issued + DEFAULT_TTL), "expires_at")
    if issued > now + CLOCK_SKEW:
        raise _bad("issued_at is in the future - check the sender's clock.")
    if expires <= issued or expires - issued > MAX_TTL:
        raise _bad("expires_at must be after issued_at, and at most 7 days after it.")
    if now > expires:
        raise Rejected("expired", "The request expired before anyone took it.", final=True)
    requested_by = config.clean_username(data.get("requested_by") or "")
    # Cosmetic: a thread or user id in an unexpected shape is ignored, not refused - it
    # only decides where a chat message goes, never what is reviewed.
    extra = {"chat_thread": data.get("chat_thread") if notifier.valid_thread(
                 data.get("chat_thread")) else "",
             "requested_by_id": data.get("requested_by_id") if notifier.valid_user(
                 data.get("requested_by_id")) else "",
             "notes": clean_notes(data.get("notes"))}
    if kind == TYPE_PR:
        items = data.get("pull_requests")
        if not isinstance(items, list) or not 1 <= len(items) <= len(TARGETS):
            raise _bad("pull_requests must list one pull request per target (BE, FE).")
        prs = []
        for item in items:
            if not isinstance(item, dict):
                raise _bad("Each pull_requests entry must be an object.")
            pr = str(item.get("pr_id", "")).strip().lstrip("#!")
            if not pr.isdigit() or len(pr) > 12:
                raise _bad("pr_id must be a pull request number.")
            prs.append(PrItem(_target(item.get("target")), pr))
        if len({p.target for p in prs}) != len(prs):
            raise _bad("Each target may appear once in pull_requests.")
        return Request(request_id, kind, issued, expires, requested_by,
                       pull_requests=tuple(prs), **extra)
    items = data.get("documents")
    if not isinstance(items, list) or not 1 <= len(items) <= len(TARGETS):
        raise _bad("documents must list one entry per target (BE, FE).")
    docs = []
    for item in items:
        if not isinstance(item, dict):
            raise _bad("Each documents entry must be an object.")
        files = item.get("files")
        if not isinstance(files, list) or not files or len(files) > MAX_FILES:
            raise _bad(f"Each documents entry needs 1-{MAX_FILES} files.")
        docs.append(DocItem(_target(item.get("target")), _branch(item.get("branch")),
                            tuple(dict.fromkeys(_file(f) for f in files))))
    if len({d.target for d in docs}) != len(docs):
        raise _bad("Each target may appear once in documents.")
    owner = config.clean_username(data.get("owner") or "") or requested_by
    if not owner:
        raise _bad("A document review needs an owner (or requested_by).")
    persona = data.get("persona") or ""
    if persona:
        try:
            persona = DR.normalise_persona(persona)
        except ValueError as e:
            raise _bad(str(e)) from None
    jira = data.get("jira_ids") or ()
    if isinstance(jira, str):
        jira = [jira]
    if not isinstance(jira, (list, tuple)):
        raise _bad("jira_ids must be a list of Jira IDs.")
    try:
        jira = JIRA.parse_ids(list(jira))
    except ValueError as e:
        raise _bad(str(e)) from None
    gdocs = data.get("google_docs") or ()
    if isinstance(gdocs, str):
        gdocs = [gdocs]
    if not isinstance(gdocs, (list, tuple)):
        raise _bad("google_docs must be a list of Google Docs links.")
    try:
        gdocs = GDOCS.parse_ids(list(gdocs))
    except ValueError as e:
        raise _bad(str(e)) from None
    return Request(request_id, kind, issued, expires, requested_by,
                   documents=tuple(docs), owner=owner, persona=persona, jira_ids=jira,
                   gdoc_ids=gdocs, **extra)


# ---- this machine's setup -----------------------------------------------------------
def queue_url(arn):
    """(queue URL, region) for an SQS queue ARN, or raise ValueError."""
    m = _ARN_RE.match((arn or "").strip())
    if not m:
        raise ValueError("Not an SQS queue ARN (arn:aws:sqs:<region>:<account>:<name>).")
    partition, region, account, name = m.groups()
    domain = "amazonaws.com.cn" if partition == "aws-cn" else "amazonaws.com"
    return f"https://sqs.{region}.{domain}/{account}/{name}", region


def accepted_types(settings):
    """The kinds of request this machine takes (Set up → Take)."""
    return tuple(t for t, key in ((TYPE_PR, "accept_pr"), (TYPE_DOC, "accept_doc"))
                 if settings.get(key) is not False)


def sources(settings):
    """[(url, region, kinds)]: the queues this machine reads, and what it takes from each.

    One queue carries both kinds unless a separate document queue is saved; then the
    main queue is read for pull requests only, the document queue for documents only,
    and a client that takes one kind never even receives the other.
    """
    kinds = accepted_types(settings)
    main = queue_url(settings.get("queue_arn"))
    doc_arn = (settings.get("doc_queue_arn") or "").strip()
    if not doc_arn:
        return [(main[0], main[1], kinds)] if kinds else []
    doc = queue_url(doc_arn)
    out = []
    if TYPE_PR in kinds:
        out.append((main[0], main[1], (TYPE_PR,)))
    if TYPE_DOC in kinds:
        out.append((doc[0], doc[1], (TYPE_DOC,)))
    return out


def readiness(settings, key):
    """What still stops this machine taking requests: [] when it is ready."""
    out = []
    try:
        queue_url(settings.get("queue_arn"))
    except ValueError as e:
        out.append("No queue ARN saved." if not settings.get("queue_arn") else str(e))
    if (settings.get("doc_queue_arn") or "").strip():
        try:
            queue_url(settings.get("doc_queue_arn"))
        except ValueError as e:
            out.append(f"Document queue: {e}")
    if not accepted_types(settings):
        out.append("Neither pull-request nor document reviews are ticked under Take.")
    problem = key_problem(key)
    if problem:
        out.append(problem)
    clones = settings.get("clones") or {}
    if not settings.get("project_dir") or not clones:
        out.append("No repositories set - choose them in Set up… → Repositories.")
    return out


def _remote(clone):
    try:
        r = subprocess.run(["git", "-C", str(clone), "config", "--get", "remote.origin.url"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                           timeout=10)
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def _clone(settings, target):
    path = (settings.get("clones") or {}).get(target) or ""
    if not path:
        raise Rejected("not-set-up", f"This PRISM has no {TARGET_LABELS[target]} repository "
                       f"set up for the queue - leaving it for a client that has.")
    if not (Path(path) / ".git").exists():
        raise Rejected("not-set-up", f"The {TARGET_LABELS[target]} clone {path} is missing "
                       f"or not a git clone.")
    return path


def notes_instructions(notes):
    """The notes as the custom instructions of a job, labelled as the requester's. The
    pipeline frames every custom instruction as steering that never changes the report
    format, the read-only rules or the verdict, and the merge gates are code, not prompt."""
    notes = (notes or "").strip()
    if not notes:
        return ""
    return "Notes from the person who requested this review, written in chat:\n" + notes


def build_specs(req, settings, remote=_remote):
    """The job specs for a request, on this machine. Raises Rejected.

    Runs on the consumer's thread (it reads git). Read fresh each time, so a
    webhook or name saved in Settings applies to the next request, as with the forms.
    """
    project = settings.get("project_dir") or ""
    if not Path(project).is_dir():
        raise Rejected("not-set-up", f"The working folder {project or '(none)'} is missing.")
    if req.type not in accepted_types(settings):
        raise Rejected("not-accepted", f"This PRISM does not take "
                       f"{'pull-request' if req.type == TYPE_PR else 'document'} reviews "
                       f"(Set up → Take) - leaving it for a colleague who does.")
    reviewer = config.effective_username()
    # The model queue jobs run on: `queue.model` in config.json, else the desktop's
    # default model (`gui.model`, else PRISM's built-in one) - named, so the job page and
    # the log say which model ran.
    model = (settings.get("model") or "").strip() or config.default_model()
    if req.type == TYPE_PR:
        specs = []
        for item in req.pull_requests:
            clone = _clone(settings, item.target)
            info = GL.classify_remote(remote(clone))
            if info["host"] == GL.HOST_UNSUPPORTED:
                raise Rejected("not-set-up", f"{clone}: its origin is neither CodeCommit "
                               f"nor GitLab.")
            gitlab = info["host"] == GL.HOST_GITLAB
            if gitlab and not GL.get_token(info["base_url"]):
                raise Rejected("not-set-up", "No GitLab token saved on this machine.")
            specs.append(J.JobSpec(
                host=info["host"], host_url=info["base_url"] if gitlab else "",
                project_dir=project,
                repo_name=info.get("project") or Path(clone).name,
                pr_id=item.pr_id, local_repo=clone,
                # The clone's own remote names its region; the saved one is the fallback.
                region=(info.get("region") or settings.get("region") or REGION_DEFAULT),
                do_review=True, do_update_desc=True,
                do_merge=bool(settings.get("auto_merge")), do_sync=True, dry_run=False,
                model=model,
                webhook_url=config.get_webhook_url() or None, reviewer=reviewer,
                origin="queue", origin_ref=req.request_id, chat_thread=req.chat_thread,
                chat_user=req.requested_by_id,
                custom_instructions=notes_instructions(req.notes)))
        return specs
    targets = []
    for item in req.documents:
        clone = _clone(settings, item.target)
        targets.append(DR.DocTarget(role=item.target, repo_name=Path(clone).name,
                                    local_repo=clone, branch=item.branch, files=item.files))
    if req.jira_ids and JIRA.problem():
        raise Rejected("not-set-up", f"The request names Jira {', '.join(req.jira_ids)}, but "
                       f"this PRISM cannot read Jira: {JIRA.problem()}")
    if req.gdoc_ids and GDOCS.problem():
        raise Rejected("not-set-up", f"The request names {len(req.gdoc_ids)} Google Doc(s), "
                       f"but this PRISM cannot read Google Docs: {GDOCS.problem()}")
    spec = DR.DocJobSpec(
        owner=req.owner, project_dir=project, targets=tuple(targets),
        jira_ids=req.jira_ids, gdoc_ids=req.gdoc_ids, chat_thread=req.chat_thread,
        chat_user=req.requested_by_id, custom_instructions=notes_instructions(req.notes),
        persona=req.persona or DR.DEFAULT_PERSONA,
        # Never from the request: this machine's own default (`queue.scrutiny` in
        # config.json, else the `scrutiny` default the New-job form and the CLI use).
        scrutiny=DR.normalise_scrutiny(settings.get("scrutiny")
                                       or config.get_cli().get("scrutiny")),
        do_commit=True, do_push=True,
        dry_run=False, model=model, webhook_url=config.get_docs_webhook_url() or None,
        reviewer=reviewer, origin="queue", origin_ref=req.request_id)
    problem = DR.check_spec(spec)
    if problem:
        raise Rejected("not-set-up", problem)
    return [spec]


# ---- telling the chat who took it ----------------------------------------------------
@functools.lru_cache(maxsize=1)
def _git_email():
    """git's global user.email. Read once: Set up's status asks on every UI pump."""
    try:
        r = subprocess.run(["git", "config", "--global", "--get", "user.email"],
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                           timeout=10)
        return config.clean_username(r.stdout) if r.returncode == 0 else ""
    except (OSError, subprocess.SubprocessError):
        return ""


def reviewer_identity(settings, git_email=_git_email, hostname=socket.gethostname):
    """(name, contact, machine) of whoever runs this PRISM, for the chat.

    The name is the one PRISM signs every review with (Settings → Your name). The contact
    is Set up → Your contact, else git's user.email - how a colleague reaches them.
    The machine is the host name, so two PRISMs of one person can be told apart.
    """
    name = config.effective_username() or "someone"
    contact = (settings.get("contact") or "").strip() or git_email()
    try:
        machine = config.clean_username(hostname())
    except Exception:  # noqa: BLE001
        machine = ""
    return name, contact, machine


def picked_up_text(req, jobs, identity, already=False):
    """One line for the requester, above the card: the @mention and who took it.

    Only the reviewer's name and machine: the contact (an email, usually) is never shown
    in the chat."""
    mention = f"<{req.requested_by_id}> " if req.requested_by_id else ""
    return (f"{mention}Your {'pull-request' if req.type == TYPE_PR else 'document'} review "
            f"was picked up by {reviewer_label(identity, bold=True)}"
            + (" - it was already being reviewed there." if already else "."))


def reviewer_label(identity, bold=False):
    """"<name> · <machine>": the reviewer's name and machine, as the chat shows them."""
    name, _contact, machine = identity
    shown = f"*{name}*" if bold else name
    return shown + (f" · {machine}" if machine else "")


def _target_name(target):
    return {"BE": "Backend", "FE": "Frontend"}.get(target, target)


def picked_up_message(req, jobs, identity, already=False):
    """The one chat message a request gets when a PRISM takes it.

    It replaces the bot's old "Review request queued" card, so it carries everything
    that said - what is to be reviewed, who asked, the reference - and what only the
    taking PRISM knows: who is reviewing it, where, and the job IDs to ask about.
    `jobs` is [(what, job ID)] - one per pull request, or one for the documents.
    """
    name = identity[0]

    def row(icon, label, text):
        return {"decoratedText": {"startIcon": {"materialIcon": {"name": icon}},
                                  "topLabel": label, "text": html.escape(str(text)),
                                  "wrapText": True}}
    if req.type == TYPE_PR:
        items = [f"{_target_name(i.target)} #{i.pr_id}" for i in req.pull_requests]
        subtitle = "Pull request review · " + ", ".join(items)
        rows = [row("merge", "Pull request", item) for item in items]
    else:
        subtitle = "Document review"
        rows = [row("description", f"{_target_name(d.target)} · {d.branch}",
                    ", ".join(d.files)) for d in req.documents]
    if req.jira_ids:
        rows.append(row("assignment", "Requirements (Jira)", ", ".join(req.jira_ids)))
    if req.gdoc_ids:
        rows.append(row("description", "Requirements (Google Docs)",
                        "\n".join(GDOCS.link(d) for d in req.gdoc_ids)))
    if req.notes:
        shown = req.notes if len(req.notes) <= 300 else req.notes[:299].rstrip() + "…"
        rows.append(row("sticky_note_2", "Your notes (steering the review)", shown))
    rows.append(row("person", "Requested by", req.requested_by or "-"))
    rows.append(row("how_to_reg", "Reviewer", reviewer_label(identity)))
    for what, job_id in jobs:
        rows.append(row("work", "Job ID" + ("" if len(jobs) == 1 else f" · {what}"),
                        job_id))
    rows.append(row("schedule", "Next step",
                    ("Already being reviewed on this machine; " if already else "")
                    + f"the result is posted in this thread when the review finishes. "
                      f"Questions: ask {name}, quoting the job ID."))
    rows.append(row("tag", "Reference", req.request_id[:18]))
    card = {"header": {"title": "Review request picked up", "subtitle": subtitle},
            "sections": [{"widgets": rows}]}
    return {"text": picked_up_text(req, jobs, identity, already),
            "cardsV2": [{"cardId": "prism-picked-up", "card": card}]}


def _job_what(spec):
    if getattr(spec, "kind", "pr") == "docs":
        n = sum(t.count for t in spec.targets)
        return (", ".join(t.label for t in spec.targets) + f" - {n} document"
                + ("" if n == 1 else "s"))
    return spec.label


def _stale_handle(text):
    """True when an SQS error says the receipt handle no longer holds the message: the
    hold lapsed (the message may be with another client now), so retrying is pointless."""
    low = (text or "").lower()
    return ("receipthandleisinvalid" in low or "messagenotinflight" in low
            or "receipt handle" in low)


def bounce_delay(code, receives):
    """How long a request this client cannot take stays hidden before it is offered again."""
    # Doubles with every receive, up to a cap: each receive counts toward the queue's
    # dead-letter limit, so a request that waits for a colleague must be touched rarely.
    n = max(1, min(int(receives or 1), 12))
    if code == "not-accepted":
        return min(NOT_ACCEPTED_DELAY * 2 ** (n - 1), NOT_ACCEPTED_CAP)
    return min(RELEASE_DELAY * 2 ** (n - 1), RELEASE_CAP)


def alert_text(req_user, code, message, final):
    """What the requester is told in the chat thread when their request will not run."""
    mention = f"<{req_user}> " if req_user else ""
    if code == "expired":
        return (f"{mention}Your review request expired before any PRISM could take it "
                f"(everyone was busy or not set up for it). Please post it again.")
    if final:
        return (f"{mention}Your review request could not be run: {message} "
                f"Please fix it and post it again.")
    return (f"{mention}No PRISM has been able to take your review request yet: {message} "
            f"It stays in the queue and is picked up as soon as a reviewer who is set up "
            f"for it is online, until it expires.")


# ---- requests finished here ---------------------------------------------------------
class DoneStore:
    """Request ids this machine finished, kept until they expire.

    The signature proves who wrote a request, not that it is new: this refuses a
    replay of one already reviewed here. (FIFO deduplication covers the first five
    minutes across clients; the request's own expiry bounds the rest.)
    """

    def __init__(self, path=None, clock=time.time):
        self.path = Path(path or SEEN_PATH)
        self.clock = clock
        self._lock = threading.Lock()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            return {}
        now = self.clock()
        return {k: v for k, v in data.items() if isinstance(v, (int, float)) and v > now} \
            if isinstance(data, dict) else {}

    def __contains__(self, request_id):
        with self._lock:
            return request_id in self._load()

    def add(self, request_id, expires_at):
        with self._lock:
            data = self._load()
            data[request_id] = int(expires_at)
            if len(data) > MAX_SEEN:
                data = dict(sorted(data.items(), key=lambda kv: kv[1])[-MAX_SEEN:])
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                self.path.write_text(json.dumps(data), encoding="utf-8")
            except OSError:
                pass


# ---- SQS, through the AWS CLI -------------------------------------------------------
class SqsCli:
    """The four SQS calls PRISM makes. The AWS CLI and its signed-in profile do the
    auth, as for every other AWS call PRISM makes - no keys are stored here."""

    def _run(self, region, *args, timeout=AWS_TIMEOUT):
        cmd = ["aws", "sqs", *args, "--region", region, "--output", "json"]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=timeout, env=_utf8_env())
        except FileNotFoundError:
            raise RuntimeError("The AWS CLI (`aws`) was not found on PATH.") from None
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"aws sqs {args[0]} timed out.") from None
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout).strip()[:400]
                               or f"aws sqs {args[0]} failed")
        try:
            return json.loads(proc.stdout or "{}")
        except ValueError:
            return {}

    def receive(self, url, region, wait=POLL_WAIT, visibility=VISIBILITY):
        data = self._run(region, "receive-message", "--queue-url", url,
                         "--max-number-of-messages", "1", "--wait-time-seconds", str(wait),
                         "--visibility-timeout", str(visibility),
                         "--attribute-names", "ApproximateReceiveCount",
                         timeout=wait + AWS_TIMEOUT)
        return data.get("Messages") or []

    def delete(self, url, region, receipt):
        self._run(region, "delete-message", "--queue-url", url, "--receipt-handle", receipt)

    def change_visibility(self, url, region, receipt, seconds):
        self._run(region, "change-message-visibility", "--queue-url", url,
                  "--receipt-handle", receipt, "--visibility-timeout", str(int(seconds)))

    def check(self, url, region):
        """Waiting-message count - proves this machine may read the queue."""
        data = self._run(region, "get-queue-attributes", "--queue-url", url,
                         "--attribute-names", "ApproximateNumberOfMessages")
        return int((data.get("Attributes") or {}).get("ApproximateNumberOfMessages") or 0)


# ---- the consumer -------------------------------------------------------------------
@dataclass
class Delivery:
    """A message this machine holds: received, verified, and (once the UI thread
    admits it) running as jobs here."""

    message_id: str
    receipt: str
    url: str
    region: str
    request: Request
    specs: list
    job_ids: list = None               # None until admitted
    held_at: float = field(default_factory=time.time)
    retry_at: float = 0.0              # when a failed delete is tried again
    receives: int = 1                  # how often the queue has handed this message out
    first_failed: float = 0.0          # when its delete first failed


class QueueConsumer:
    """Takes requests from the queue while this PRISM has room, and settles them.

    Threads: one polls the queue, one renews holds and removes/returns messages.
    Neither touches a job; `pump()` - called on the UI thread - admits deliveries
    as jobs and notices finished ones, exactly like CodegenBridge.admit.
    """

    def __init__(self, settings=None, key=None, sqs=None, done=None, log=None,
                 clock=time.time, sleep=None, post=None):
        self.settings = dict(settings if settings is not None else config.get_queue())
        self.key = key if key is not None else get_key()
        self.sqs = sqs or SqsCli()
        # Injectable so tests never post to Google Chat.
        self._post = post or (lambda hook, message, thread="", what="":
                              notifier.post_message(hook, message, thread=thread, what=what,
                                                    emit=self._post_warning))
        self.done = done if done is not None else DoneStore(clock=clock)
        # Requests this machine ran and failed on: never run again here, left for another PRISM.
        self.failed = DoneStore(path=Path(SEEN_PATH).with_name("queue-failed.json"),
                                clock=clock)
        self._log = log or (lambda msg: None)
        self.clock = clock
        self._stop = threading.Event()
        self._sleep = sleep or self._stop.wait
        self.capacity = threading.Event()       # set by pump(): "room for one more"
        self.inbox = queue.Queue()              # Delivery, consumer -> UI thread
        self._ops = queue.Queue()               # ("delete"|"release", Delivery, delay)
        self._held = collections.OrderedDict()  # message_id -> Delivery
        self._undeleted = {}                    # message_id -> Delivery: finished, delete failed
        self._alerted = set()                   # (request_id, final) already told to the chat
        self._reposts = []                      # (due, tries, post) waiting for another try
        self._lock = threading.Lock()
        self._threads = []
        self.events = collections.deque(maxlen=20)
        self.state = "off"
        self.error = ""

    # ----- settings -----
    @property
    def ready(self):
        return self.settings.get("enabled") is True and not readiness(self.settings, self.key)

    def reconfigure(self, settings, key):
        """New settings from Settings. Held requests keep the queue they came from."""
        with self._lock:
            self.settings, self.key = dict(settings), key
            self.error = ""
        self.state = "waiting" if self.ready else "off"

    def note(self, msg):
        self.events.append(msg)
        self._log(msg)

    # ----- lifecycle -----
    def start(self):
        for target, name in ((self._poll_loop, "prism-queue-poll"),
                             (self._ops_loop, "prism-queue-ops")):
            t = threading.Thread(target=target, name=name, daemon=True)
            t.start()
            self._threads.append(t)
        self.state = "waiting" if self.ready else "off"

    def stop(self, timeout=8):
        """Stop taking work and hand back every request not finished here.

        Called before PRISM stops its jobs on close, so the stop that follows is
        not mistaken for a person stopping them (which would remove the request).
        Bounded: a slow AWS call cannot hold the window open for long.
        """
        self._stop.set()
        self.capacity.clear()
        finisher = threading.Thread(target=self._flush_and_release, daemon=True)
        finisher.start()
        finisher.join(timeout)
        for t in self._threads:
            t.join(0.5)

    def _flush_and_release(self):
        self._drain_ops()
        with self._lock:
            undeleted = list(self._undeleted.values())
        for d in undeleted:               # one last try; the done list covers the rest
            self._delete(d)
        with self._lock:
            held, self._held = list(self._held.values()), collections.OrderedDict()
        while True:                       # taken but never admitted
            try:
                held.append(self.inbox.get_nowait())
            except queue.Empty:
                break
        for d in {id(d): d for d in held}.values():
            self._release(d, 0)

    # ----- UI thread -----
    def pump(self, manager):
        """Admit what arrived, settle what finished, say whether there is room.

        UI thread only. Returns True when it created jobs (the list needs a redraw).
        """
        admitted = False
        while True:
            try:
                d = self.inbox.get_nowait()
            except queue.Empty:
                break
            admitted |= self._admit(manager, d)
        self._settle(manager)
        busy = any(j.status == J.QUEUED for j in manager.jobs.values())
        with self._lock:
            waiting = any(d.job_ids is None for d in self._held.values())
            held = len(self._held)
        if (self.ready and not self._stop.is_set() and not busy and not waiting
                and held < MAX_REQUESTS
                and manager.running_count < manager.max_parallel):
            self.capacity.set()
        else:
            self.capacity.clear()
        return admitted

    def _admit(self, manager, d):
        made, ids = [], []
        try:
            for spec in d.specs:
                # Already being reviewed here: that review covers it, and the request is
                # settled when that job finishes - not before, so a failure leaves no gap.
                existing = manager.duplicate_of(spec)
                if existing is None:
                    try:
                        existing = manager.create(spec)
                        made.append(existing.id)
                    except J.DuplicateJob:
                        existing = manager.duplicate_of(spec)
                if existing is not None:
                    ids.append(existing.id)
        except Exception as e:  # noqa: BLE001 - e.g. the jobs folder is not writable
            # Must never leave the request half-taken: a delivery that is neither running
            # nor given back would be renewed for ever and stop this PRISM taking any
            # other request.
            self.note(f"Could not start {d.request.summary} "
                      f"({d.request.request_id}): {str(e)[:200]}")
            if not ids:
                with self._lock:
                    self._held.pop(d.message_id, None)
                self._ops.put(("release", d, bounce_delay("admit", d.receives)))
                return False
        with self._lock:
            d.job_ids = ids
        who = f" for {d.request.requested_by}" if d.request.requested_by else ""
        # Tell the chat who took it - posted by the ops thread, never from here (UI).
        jobs = [manager.jobs.get(i) for i in ids]
        listed = [(_job_what(j.spec), j.job_id) for j in jobs if j is not None]
        if listed:
            self._ops.put(("notice", d, (listed, not made)))
        if made:
            manager.pump()
            self.note(f"Took {d.request.summary}{who} ({d.request.request_id}).")
        else:
            self.note(f"{d.request.summary}{who} is already being reviewed here.")
        return bool(made)

    def _settle(self, manager):
        with self._lock:
            held = [d for d in self._held.values() if d.job_ids is not None]
        for d in held:
            jobs = [manager.jobs.get(i) for i in d.job_ids]
            if all(j is None or j.is_terminal for j in jobs):
                with self._lock:
                    self._held.pop(d.message_id, None)
                why = self._failure(jobs)
                if why is None:
                    self._ops.put(("delete", d, 0))
                else:
                    self._requeue(d, why)

    @staticmethod
    def _failure(jobs):
        """Why this machine's attempt failed (text), or None when the request is settled.

        Settled: reviewed, stopped by a person, or failed for a reason that is the
        request's own (a branch or pull request that is not there, access refused: the
        requester has been told, and every PRISM would fail the same way). Otherwise it
        failed here - the engine, the clone, the network - and another PRISM may do better.
        A request with any finished review is settled: one half of it was reviewed.
        """
        real = [j for j in jobs if j is not None]
        if not real or any(j.status in (J.DONE, J.STOPPED) for j in real):
            return None
        errors = [str(j.error or "") for j in real if j.status == J.ERROR]
        if not errors:
            return None
        if any(notifier.request_problem(RuntimeError(e)) is not None for e in errors):
            return None
        return notifier.clean_problem(errors[0], limit=160) or "the review failed"

    def _requeue(self, d, why):
        """Hand a request this machine failed on back to the queue, for another PRISM.

        Never moved to the dead-letter queue by PRISM: with nobody else online it simply
        waits, hidden for a moment each time it comes round here, until a PRISM that can
        run it takes it (or the request expires). This machine will not run it again.
        """
        req = d.request
        self.failed.add(req.request_id, req.expires_at)
        self.note(f"The review of {req.summary} ({req.request_id}) failed here: {why} "
                  f"Put back in the queue for another PRISM.")
        self._ops.put(("release", d, REQUEUE_DELAY))
        if notifier.valid_thread(req.chat_thread):
            name, _contact, _machine = reviewer_identity(self.settings)
            user = req.requested_by_id if notifier.valid_user(req.requested_by_id) else ""
            mention = f"<{user}> " if user else ""
            self._ops.put(("alert", d, (req.type, req.chat_thread,
                f"{mention}The review by {name} could not be completed ({why}). Your request "
                f"is back in the queue for another reviewer.")))

    # ----- consumer threads -----
    def _poll_loop(self):
        while not self._stop.is_set():
            if not (self.ready and self.capacity.is_set()):
                if not self.ready:
                    self.state = "off"
                self._sleep(1)
                continue
            with self._lock:
                settings, key = dict(self.settings), self.key
            try:
                queues = sources(settings)
                if not queues:
                    self._sleep(1)
                    continue
                # Two queues (pull requests, documents) are read in turn, each with
                # half the long poll, so neither waits behind the other.
                self._turn = (getattr(self, "_turn", -1) + 1) % len(queues)
                url, region, _kinds = queues[self._turn]
                self.state = "waiting"
                messages = (self.sqs.receive(url, region) if len(queues) == 1 else
                            self.sqs.receive(url, region, wait=max(1, POLL_WAIT // len(queues))))
                self.error = ""
            except Exception as e:  # noqa: BLE001
                self.state, self.error = "error", str(e)[:300]
                self.note(f"Could not read the queue: {self.error}")
                self._sleep(ERROR_BACKOFF)
                continue
            for m in messages:
                # Switched off (or closing) while the receive was waiting: hand back
                # what arrived, for a colleague whose PRISM is still taking requests.
                if self._stop.is_set() or not self.ready:
                    self._release(self._bare(m, url, region), 0)
                    continue
                self._take(m, url, region, settings, key)

    @staticmethod
    def _bare(m, url, region):
        try:
            receives = int((m.get("Attributes") or {}).get("ApproximateReceiveCount") or 1)
        except (TypeError, ValueError):
            receives = 1
        return Delivery(m.get("MessageId") or "", m.get("ReceiptHandle") or "", url,
                        region, None, [], receives=receives)

    def _take(self, m, url, region, settings, key):
        d = self._bare(m, url, region)
        with self._lock:
            known = self._held.get(d.message_id) or self._undeleted.get(d.message_id)
            if known is not None and known.request is not None:
                # The same message again: this PRISM's hold lapsed (asleep, offline) and
                # the queue handed it out anew. Only the newest receipt handle works, so
                # keep working on the one request and use that - never a second copy.
                known.receipt, known.url, known.region = d.receipt, d.url, d.region
                known.held_at, known.retry_at = self.clock(), 0.0
                return
        payload = None
        try:
            payload = open_envelope(m.get("Body"), key)
            req = parse_payload(payload, now=self.clock())
            if req.request_id in self.done:
                raise Rejected("replay", f"{req.request_id} was already reviewed here.",
                               final=True)
            if req.request_id in self.failed:
                raise Rejected("failed-here", "This PRISM already failed this request - "
                               "leaving it for another reviewer.")
            d.request = req
            d.specs = build_specs(req, settings)
        except Rejected as r:
            if r.code not in ("not-accepted", "failed-here"):   # routine: not worth a line
                self.note(f"Skipped a request ({r.code}): {r.message}")
            self._alert(d, payload, r)
            self._ops.put(("delete" if r.final else "release", d,
                           0 if r.final else bounce_delay(r.code, d.receives)))
            return
        except Exception as e:  # noqa: BLE001 - never lose a request to our own bug
            self.note(f"Could not take a request: {str(e)[:200]}")
            self._ops.put(("release", d, bounce_delay("error", d.receives)))
            return
        d.held_at = self.clock()
        with self._lock:
            self._held[d.message_id] = d
        self.capacity.clear()             # one at a time: the UI re-opens it
        self.inbox.put(d)

    def _alert(self, d, payload, r):
        """Tell the requester, in their thread, that their request will not run.

        Only for a request whose signature verified (so the thread in it is genuine),
        and only when the requester would otherwise hear nothing: it was deleted unrun
        (expired, malformed), or nobody could take it and the queue's dead-letter limit
        is near. Once per request on this machine; best-effort, posted by the ops thread.
        """
        if not isinstance(payload, dict) or r.code == "replay":
            return
        final = r.final
        if final and r.code not in ("expired", "bad-request"):
            return
        if not final and (r.code in POISON or r.code in ("not-accepted", "failed-here")
                          or d.receives < WARN_RECEIVES):
            return
        rid = payload.get("request_id")
        thread = payload.get("chat_thread")
        if not (isinstance(rid, str) and notifier.valid_thread(thread)):
            return
        if (rid, final) in self._alerted:
            return
        self._alerted.add((rid, final))
        user = payload.get("requested_by_id")
        user = user if notifier.valid_user(user) else ""
        kind = TYPE_DOC if payload.get("type") == TYPE_DOC else TYPE_PR
        self._ops.put(("alert", d, (kind, thread, alert_text(user, r.code, r.message, final))))

    def _ops_loop(self):
        while not self._stop.is_set():
            # One failing step must not end this thread: it keeps the held requests
            # reserved, so without it another PRISM would review them a second time.
            for step in (self._drain_ops, self._retry_posts, self._retry_deletes,
                         self._heartbeat):
                try:
                    step()
                except Exception as e:  # noqa: BLE001
                    self.note(f"Queue upkeep failed: {str(e)[:200]}")
            self._sleep(1)

    def _drain_ops(self):
        while True:
            try:
                op, d, delay = self._ops.get_nowait()
            except queue.Empty:
                return
            try:
                if op == "delete":
                    self._delete(d)
                elif op == "notice":
                    self._notice(d, *delay)
                elif op == "alert":
                    self._send_alert(*delay)
                else:
                    self._release(d, delay)
            except Exception as e:  # noqa: BLE001 - the ops behind it still have to run
                self.note(f"Queue {op} failed: {str(e)[:200]}")

    def _delete(self, d):
        finished = d.request is not None and d.job_ids is not None
        if finished and d.request.request_id not in self.done:
            # Recorded first: should the message come back here anyway, it is
            # removed rather than reviewed a second time.
            self.done.add(d.request.request_id, d.request.expires_at)
            self.note(f"Finished {d.request.summary} ({d.request.request_id}).")
        try:
            self.sqs.delete(d.url, d.region, d.receipt)
        except Exception as e:  # noqa: BLE001
            now = self.clock()
            if _stale_handle(str(e)) or (d.first_failed
                                         and now - d.first_failed > DELETE_GIVE_UP):
                # The hold has lapsed (so the message may be with another client, which
                # the done list here cannot stop) or the delete has failed for an hour:
                # retrying for ever helps nobody and burns an AWS call every 15 seconds.
                with self._lock:
                    self._undeleted.pop(d.message_id, None)
                self.note(f"Gave up removing a finished request from the queue "
                          f"({str(e)[:160]}); it is recorded as done on this machine.")
                return
            # Keep it reserved and keep trying, so a network blip after the review
            # does not let the hold lapse and hand the request to another PRISM.
            d.first_failed = d.first_failed or now
            with self._lock:
                first = d.message_id not in self._undeleted
                self._undeleted[d.message_id] = d
            d.retry_at = now + DELETE_RETRY
            if first:
                self.note(f"Could not remove a finished request from the queue yet "
                          f"(will retry): {str(e)[:200]}")
            return
        with self._lock:
            self._undeleted.pop(d.message_id, None)

    def _retry_deletes(self):
        now = self.clock()
        with self._lock:
            due = [d for d in self._undeleted.values() if now >= d.retry_at]
        for d in due:
            self._delete(d)

    def _notice(self, d, listed, already):
        """Post "picked up by …" to the request's chat thread. Best-effort: a webhook that
        is missing or refuses never affects the review."""
        req = d.request
        hook = (config.get_webhook_url() if req.type == TYPE_PR
                else config.get_docs_webhook_url())
        if not hook:
            self.note("No Google Chat webhook saved for this kind of review (Help), so the "
                      "chat was not told who took the request.")
            return
        with self._lock:
            settings = dict(self.settings)
        message = picked_up_message(req, listed, reviewer_identity(settings), already)
        self._say(hook, message, req.chat_thread, "the picked-up notice",
                  "Could not tell the chat who took the request (see the webhook in Settings).",
                  held=d)

    def _send_alert(self, kind, thread, text):
        hook = (config.get_webhook_url() if kind == TYPE_PR else config.get_docs_webhook_url()) \
            or config.get_webhook_url() or config.get_docs_webhook_url()
        if not hook:
            self.note("A request could not be run, but no Google Chat webhook is saved "
                      "(Help), so the requester was not told.")
            return
        self._say(hook, {"text": text}, thread, "a request problem",
                  "Could not tell the chat about a request that did not run.")

    def _post_warning(self, line):
        """Why a chat post failed, kept with the queue's events."""
        if line.startswith("⚠"):
            self.note(line)

    def _say(self, hook, message, thread, what, failed, held=None, tries=0):
        """Post to the chat, and set a passing failure aside for another try.

        `held` is the delivery a "picked up" notice is about: once its review is over
        (or handed back) the notice is out of date and is not sent any more.
        """
        ok = self._post(hook, message, thread=thread, what=what)
        if ok:
            return
        if ok is notifier.TRY_LATER and tries < len(POST_RETRY_DELAYS):
            self._reposts.append((self.clock() + POST_RETRY_DELAYS[tries], tries + 1,
                                  (hook, message, thread, what, failed, held)))
            return
        self.note(failed)

    def _retry_posts(self):
        """Ops thread only. Waits by due time, never by sleeping: holds need renewing."""
        now = self.clock()
        due = [p for p in self._reposts if now >= p[0]]
        self._reposts = [p for p in self._reposts if now < p[0]]
        for _due, tries, (hook, message, thread, what, failed, held) in due:
            if held is not None:
                with self._lock:
                    current = self._held.get(held.message_id) is held
                if not current:
                    continue
            self._say(hook, message, thread, what, failed, held=held, tries=tries)

    def _release(self, d, delay):
        try:
            self.sqs.change_visibility(d.url, d.region, d.receipt, delay)
        except Exception:  # noqa: BLE001 - it comes back by itself when the hold lapses
            pass

    def _heartbeat(self):
        now = self.clock()
        with self._lock:
            due = [d for d in (*self._held.values(), *self._undeleted.values())
                   if now - d.held_at >= HEARTBEAT]
        for d in due:
            try:
                self.sqs.change_visibility(d.url, d.region, d.receipt, VISIBILITY)
                d.held_at = now
            except Exception as e:  # noqa: BLE001
                d.held_at = now           # retry at the next beat, not every second
                if _stale_handle(str(e)):
                    with self._lock:      # the hold is gone; nothing left to keep alive
                        self._undeleted.pop(d.message_id, None)
                self.note(f"Could not keep {d.message_id[:8]} reserved: {str(e)[:160]}")

    # ----- for Help -----
    @property
    def held_count(self):
        with self._lock:
            return len(self._held)
