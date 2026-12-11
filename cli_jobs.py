"""Registry of jobs started from the command line.

A CLI job is a separate process, possibly started over ssh, so the desktop
application cannot hold it in memory the way it holds its own jobs. Instead
each CLI job keeps one small record under ``~/.prism/cli-jobs/`` and the
desktop reads those records:

    <id>.json   the job's state; written only by the process running the job
    <id>.log    its transcript, so ``prism logs`` and a later session can read it
    <id>.stop   created by anyone who wants the job stopped (desktop or CLI)

Nobody has to be signalled: the running job notices ``<id>.stop`` within a
second and cancels itself through the same RunControl the desktop uses, which
kills the reviewer and git children it started.

Liveness is a heartbeat, not a pid. A pid says nothing across machines sharing
a home directory and means something different on every OS; a record whose
heartbeat has stopped is simply reported as "interrupted", whatever happened to
the process.

Stdlib only and free of Tkinter, like jobs.py, so it is testable headlessly.
"""
import json
import os
import socket
import subprocess
import sys
import time
from dataclasses import asdict
from pathlib import Path

import bundle
import config
import docreview
import jobs as J
import gdocs as GDOCS
import jiraread as JIRA
import jobid

INTERRUPTED = "interrupted"

# How often a running job proves it is alive, and how long silence is tolerated
# before the record is called interrupted. Several beats must be missed, so a
# machine that is merely busy is not mistaken for a dead job.
HEARTBEAT_EVERY = 3
STALE_AFTER = 20

# Finished records kept for `prism jobs` and the desktop list. Older ones are
# deleted when a new job starts, so the directory cannot grow forever.
KEEP_FINISHED = 40

# Fields of a JobSpec that survive a round trip through a record. Anything else
# in a record's "spec" is ignored, so an older or newer PRISM can read it.
_SPEC_FIELDS = ("project_dir", "repo_name", "pr_id", "local_repo", "region", "model",
                "do_review", "do_update_desc", "do_merge", "do_sync", "dry_run",
                "custom_instructions", "reviewer", "host", "host_url")


def jobs_dir(create=False):
    path = config.CONFIG_DIR / "cli-jobs"
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def _file(job_id, ext):
    return jobs_dir() / f"{job_id}.{ext}"


def log_path(job_id):
    return _file(job_id, "log")


def new_id():
    """A new job's id: its job ID too (see jobid.py), the one on its chat cards."""
    return jobid.new()


def valid_id(job_id):
    """Ids end up in file names, so only the ones we mint are accepted."""
    return (isinstance(job_id, str) and 1 <= len(job_id) <= 32
            and all(c in "0123456789abcdef" for c in job_id))


# ---------------------------------------------------------------- specs --
def spec_to_dict(spec):
    if getattr(spec, "kind", "pr") == "docs":
        return {"kind": "docs", "project_dir": spec.project_dir,
                "targets": [{"role": t.role, "repo_name": t.repo_name,
                             "local_repo": t.local_repo, "branch": t.branch,
                             "files": list(t.files),
                             "uploads": [{"path": u.path, "dest": u.dest}
                                         for u in t.uploads]} for t in spec.targets],
                "requirements_path": spec.requirements_path, "persona": spec.persona,
                "scrutiny": spec.scrutiny,
                "jira_ids": list(spec.jira_ids),
                "gdoc_ids": list(spec.gdoc_ids),
                "model": spec.model,
                "do_commit": spec.do_commit, "do_push": spec.do_push,
                "dry_run": spec.dry_run, "custom_instructions": spec.custom_instructions,
                # Not the webhook: its URL is a secret, and a detached run reads the saved
                # one itself (prism_cli.with_identity) rather than receiving it on a command line.
                "reviewer": spec.reviewer, "owner": spec.owner}
    data = asdict(spec)
    return {k: data.get(k) for k in _SPEC_FIELDS}


def _docs_spec_from_dict(data):
    targets = []
    for t in data.get("targets") or []:
        if not isinstance(t, dict):
            continue
        files = tuple(str(f) for f in (t.get("files") or []) if str(f).strip())
        uploads = tuple(
            docreview.Upload(str(u.get("path") or ""), str(u.get("dest") or ""))
            for u in (t.get("uploads") or []) if isinstance(u, dict)
            and str(u.get("path") or "").strip())
        repo = str(t.get("local_repo") or "").strip()
        if repo and not str(t.get("branch") or "").strip():
            raise ValueError("saved document job has an incomplete target")
        if not (files or uploads) or (files and not repo):
            raise ValueError("saved document job has an incomplete target")
        targets.append(docreview.DocTarget(
            role=str(t.get("role") or ("repo" if repo else docreview.ROLE_NONE)),
            repo_name=str(t.get("repo_name") or ""), local_repo=repo,
            branch=str(t.get("branch") or ""), files=files, uploads=uploads))
    # A review with no repository may also have no working folder (FR-DOC-IN-7).
    if not targets or (not str(data.get("project_dir") or "").strip()
                       and any(t.has_repo for t in targets)):
        raise ValueError("saved document job has no targets")
    try:
        # A record from before personas has none: it ran as the Business Analyst.
        persona = docreview.normalise_persona(data.get("persona") or "ba")
    except ValueError:
        persona = docreview.DEFAULT_PERSONA        # a record from a newer or hand-edited build
    return docreview.DocJobSpec(
        project_dir=str(data.get("project_dir") or ""), targets=tuple(targets),
        requirements_path=str(data.get("requirements_path") or ""), persona=persona,
        scrutiny=docreview.normalise_scrutiny(data.get("scrutiny")),
        jira_ids=JIRA.valid_ids(data.get("jira_ids") or ()),
        gdoc_ids=GDOCS.valid_ids(data.get("gdoc_ids") or ()),
        model=data.get("model") or None,
        do_commit=data.get("do_commit") is not False,
        do_push=data.get("do_push") is not False,
        dry_run=data.get("dry_run") is True,
        custom_instructions=str(data.get("custom_instructions") or ""), origin="cli",
        reviewer=config.clean_username(data.get("reviewer")),
        owner=config.clean_username(data.get("owner")))


def spec_from_dict(data):
    """A JobSpec from a record, or ValueError if it cannot describe a job.

    A document job (`"kind": "docs"`) comes back as a docreview.DocJobSpec;
    records without a kind are pull-request jobs, exactly as before.
    """
    data = data if isinstance(data, dict) else {}
    if data.get("kind") == "docs":
        return _docs_spec_from_dict(data)
    kwargs = {k: data[k] for k in _SPEC_FIELDS if k in data}
    kwargs["reviewer"] = config.clean_username(kwargs.get("reviewer"))
    for required in ("project_dir", "repo_name", "pr_id"):
        if not str(kwargs.get(required) or "").strip():
            raise ValueError(f"saved job has no {required}")
    kwargs["pr_id"] = str(kwargs["pr_id"])
    return J.JobSpec(origin="cli", **kwargs)


# -------------------------------------------------------------- records --
def _write(job_id, record):
    """Replace a record atomically, so a reader never sees half a file."""
    jobs_dir(create=True)
    target = _file(job_id, "json")
    tmp = target.with_name(f".{job_id}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, indent=1), encoding="utf-8")
    os.replace(str(tmp), str(target))


def load(job_id):
    """The record for `job_id`, or None when absent or unreadable."""
    if not valid_id(job_id):
        return None
    try:
        record = json.loads(_file(job_id, "json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def job_id_of(record):
    """The job ID on a record's chat cards: its own id since v7.2. A record from before
    (a six-character id) is given a job ID when it is first run again, and keeps it."""
    rid = record.get("id")
    if jobid.valid(rid):
        return rid
    jid = record.get("job_id")
    return jid if jobid.valid(jid) else ""


def create(spec, job_id=None, cwd=None):
    """Write a fresh record for a job this process is about to run. A retry rewrites
    the same record and keeps its job ID."""
    job_id = job_id or new_id()
    before = load(job_id)
    card_id = (job_id if jobid.valid(job_id)
               else (job_id_of(before) if before else "") or jobid.new())
    now = time.time()
    record = {
        "id": job_id, "pid": os.getpid(), "host": socket.gethostname(),
        "cwd": str(cwd or os.getcwd()), "status": J.RUNNING, "stage": "",
        "started": now, "heartbeat": now, "finished": None,
        "spec": spec_to_dict(spec), "verdict": "", "impact": "",
        "branches": getattr(spec, "branches_text", "") or "", "author": "",
        "tokens": None, "merged": None,
        "stopped": "", "error": "", "session_id": "",
        # Who ran it, and what the review found as data (see findings.py). "findings" is
        # always present - an empty list until the run delivers a review - so a script
        # reading `prism jobs --json` never has to test for the key.
        "reviewer": getattr(spec, "reviewer", "") or "", "findings": [],
        "job_id": card_id,
    }
    for ext in ("stop", "log", "chat"):  # a reused id must not inherit any of them
        try:
            _file(job_id, ext).unlink()
        except OSError:
            pass
    _write(job_id, record)
    return record


def update(job_id, **fields):
    """Merge `fields` into a record. Only the owning process should call this."""
    record = load(job_id)
    if record is None:
        return None
    record.update(fields)
    record["heartbeat"] = time.time()
    _write(job_id, record)
    return record


def finish(job_id, status, **fields):
    return update(job_id, status=status, finished=time.time(), **fields)


# ------------------------------------------------------------- liveness --
def status_of(record, now=None):
    """The record's status, with a silent running job reported as interrupted."""
    status = record.get("status") or J.ERROR
    if status in J.ACTIVE_STATES:
        now = time.time() if now is None else now
        if now - float(record.get("heartbeat") or 0) > STALE_AFTER:
            return INTERRUPTED
        # The stop request is a file, not a write to the record: only the
        # owning process writes the record, so two writers can never clobber
        # each other and a stop can never fake a heartbeat.
        if stop_requested(record.get("id")):
            return J.STOPPING
    return status


def is_active(record, now=None):
    return status_of(record, now) in J.ACTIVE_STATES


def is_finished(record, now=None):
    return not is_active(record, now)


def list_jobs():
    """Every readable record, newest first."""
    out = []
    try:
        names = sorted(jobs_dir().glob("*.json"))
    except OSError:
        return out
    for path in names:
        record = load(path.stem)
        if record is not None:
            out.append(record)
    out.sort(key=lambda r: r.get("started") or 0, reverse=True)
    return out


def active_jobs():
    return [r for r in list_jobs() if is_active(r)]


def matches(record, query):
    """Whether a search for `query` finds this record: by its job ID or id (or a part of
    either), or its label. See jobid.matches."""
    return jobid.matches(query, [job_id_of(record), record.get("id")], label(record))


def find_by_job_id(job_id):
    """The record with this exact job ID, or None."""
    job_id = jobid.normalise_query(job_id)
    if not jobid.valid(job_id):
        return None
    return next((r for r in list_jobs() if job_id_of(r) == job_id), None)


def find_active(repo_name, pr_id, host="codecommit", host_url=""):
    """A live CLI job for the same pull request, if there is one.

    Two jobs on one PR would both rewrite its description (see
    JobManager.duplicate_of), and that holds across processes too.
    """
    for record in active_jobs():
        spec = record.get("spec") or {}
        same = (str(spec.get("repo_name") or "").lower() == str(repo_name or "").lower()
                if (host or "codecommit") == "gitlab" else spec.get("repo_name") == repo_name)
        if (same and str(spec.get("pr_id")) == str(pr_id)
                and (spec.get("host") or "codecommit") == (host or "codecommit")
                and (spec.get("host_url") or "").rstrip("/").lower()
                == (host_url or "").rstrip("/").lower()):
            return record
    return None


def find_duplicate(spec):
    """A live CLI job covering the same thing as `spec`, whichever kind it is.

    A pull request is the same job when repository and PR id match; a document
    review when it covers the same documents on the same branches.
    """
    if getattr(spec, "kind", "pr") != "docs":
        return find_active(spec.repo_name, spec.pr_id, getattr(spec, "host", "codecommit"),
                           getattr(spec, "host_url", ""))
    for record in active_jobs():
        data = record.get("spec") or {}
        if data.get("kind") != "docs":
            continue
        try:
            other = _docs_spec_from_dict(data)
        except ValueError:
            continue
        if other.dup_key == spec.dup_key:
            return record
    return None


def label(record):
    spec = record.get("spec") or {}
    if spec.get("kind") == "docs":
        targets = [t for t in spec.get("targets") or [] if isinstance(t, dict)]
        names = " + ".join(
            ({"BE": "Backend", "FE": "Frontend"}.get(t.get("role"), t.get("repo_name") or "?")
             if t.get("local_repo") else "Uploaded documents") for t in targets) or "?"
        count = sum(len(t.get("files") or []) + len(t.get("uploads") or []) for t in targets)
        try:
            who = docreview.persona_label(docreview.normalise_persona(spec.get("persona") or "ba"))
        except ValueError:
            who = docreview.persona_label(docreview.DEFAULT_PERSONA)
        return f"Docs · {who} · {names} · {count} file{'' if count == 1 else 's'}"
    if spec.get("host") == "gitlab":
        return f"{spec.get('repo_name', '?')} !{spec.get('pr_id', '?')}"
    return f"{spec.get('repo_name', '?')} #{spec.get('pr_id', '?')}"


# ------------------------------------------------------------- control --
def request_stop(job_id):
    """Ask a running job to stop. False when there is nothing to stop."""
    record = load(job_id)
    if record is None or not is_active(record):
        return False
    _file(job_id, "stop").write_text(str(time.time()), encoding="utf-8")
    return True


def clear_stop(job_id):
    try:
        _file(job_id, "stop").unlink()
    except OSError:
        pass


def stop_requested(job_id):
    return valid_id(job_id) and _file(job_id, "stop").exists()


def remove(job_id):
    """Delete a finished job's files. Refuses a live one."""
    record = load(job_id)
    if record is None:
        return False
    if is_active(record):
        return False
    for ext in ("json", "log", "stop", "chat"):
        try:
            _file(job_id, ext).unlink()
        except OSError:
            pass
    return True


def prune(keep=KEEP_FINISHED):
    """Delete the oldest finished jobs beyond `keep`."""
    finished = [r for r in list_jobs() if is_finished(r)]
    for record in finished[keep:]:
        remove(record["id"])


# The live chat's conversation about a job: one JSON line per turn, ["you"|"chat", text].
# A file of its own, not the record: only the owning process writes the record, while
# `prism chat` may be asked from any terminal while the job runs.
CHAT_KEEP = 40


def read_chat(job_id):
    """The conversation so far about a job, oldest first: [(role, text)]."""
    try:
        lines = _file(job_id, "chat").read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    turns = []
    for line in lines:
        try:
            role, text = json.loads(line)
        except (ValueError, TypeError):
            continue
        if role in ("you", "chat") and isinstance(text, str):
            turns.append((role, text))
    return turns[-CHAT_KEEP:]


def append_chat(job_id, *turns):
    """Add turns ((role, text), ...) to a job's conversation. Never raises."""
    try:
        jobs_dir(create=True)
        with open(_file(job_id, "chat"), "a", encoding="utf-8", newline="\n") as fh:
            for role, text in turns:
                fh.write(json.dumps([role, text], ensure_ascii=False) + "\n")
    except OSError:
        pass


def clear_chat(job_id):
    try:
        _file(job_id, "chat").unlink()
    except OSError:
        pass


def read_log(job_id, tail=None):
    try:
        text = log_path(job_id).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    if tail:
        text = "\n".join(text.splitlines()[-tail:])
    return text


# -------------------------------------------------------------- summary --
def counts():
    """(running, needs_input) over live CLI jobs, for the desktop's status bar."""
    running = asking = 0
    for record in active_jobs():
        if record.get("status") == J.NEEDS_INPUT:
            asking += 1
        else:
            running += 1
    return running, asking


# ------------------------------------------------------------- spawning --
def cli_command():
    """The command that runs the CLI: the packaged binary, or this checkout."""
    if getattr(sys, "frozen", False):
        return [sys.executable]
    return [sys.executable, str(Path(__file__).with_name("prism_cli.py"))]


def child_env():
    """The environment for a child that must outlive this process.

    A PyInstaller one-file build unpacks itself into /tmp/_MEIxxxx and deletes
    that folder when it exits. A child started with the inherited environment
    is told to reuse the parent's folder, so once the parent returned (every
    `prism run --detach`) the worker found its bundled agents gone:
    "Bundled agents missing: /tmp/_MEI…". Asking the bootloader to start from
    a clean slate makes the child unpack its own copy. Older bootloaders
    ignore the reset flag and key off these variables instead, so they go too.
    """
    return bundle.clean_env()


def spawn_detached(args):
    """Start `prism <args>` in its own session, so it outlives whoever started it.

    That is what lets a job survive an ssh logout, and what lets the desktop
    retry a CLI job without owning its process.
    """
    kwargs = dict(stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                  stderr=subprocess.DEVNULL, close_fds=True, env=child_env())
    if os.name == "nt":
        kwargs["creationflags"] = 0x00000008 | 0x00000200   # DETACHED | NEW_GROUP
    else:
        kwargs["start_new_session"] = True
    return subprocess.Popen(cli_command() + list(args), **kwargs)
