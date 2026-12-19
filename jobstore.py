"""The desktop's jobs, on disk (~/.prism/jobs/<job ID>/), so they outlive the session.

Every job the desktop runs - from the New-job screen, from codegen or from the shared
queue - keeps a folder named by its job ID (the one on its chat cards):

    job.json      what the job is and how it ended: the spec, status, stages, verdict,
                  impact, tokens, result, the run's data and the live-chat thread
    output.jsonl  the OUTPUT transcript, one JSON [text, tag] per line, appended as it
                  is written

Two things follow. A job ID posted to the chat months ago can still be looked up on the
reviewer's machine (search the jobs list for it), and memory stays flat however long
PRISM runs: a finished job's transcript lives on disk and is read back only while that
job is on screen (jobs.Job.log).

Only the desktop writes here, on its UI thread; command-line jobs keep their own records
(cli_jobs.py). Stdlib only and Tk-free, so it is tested headlessly.
"""
import json
import os
import shutil
import time

import cli_jobs
import config
import jobid

RECORD = "job.json"
OUTPUT = "output.jsonl"
# Finished jobs shown in the list when PRISM starts; older ones stay on disk and come
# back when the list is searched for their job ID.
RESTORE_LIMIT = 60
# Housekeeping when PRISM starts: finished jobs older than this many days, or beyond
# this many in all, are deleted. Both can be changed under "jobs" in config.json.
KEEP_DAYS = 180
KEEP_MAX = 2000

INTERRUPTED_NOTE = "■ PRISM was closed while this job ran, so it did not finish. Retry it."


def settings():
    raw = config.load().get("jobs")
    raw = raw if isinstance(raw, dict) else {}

    def num(key, default, low, high):
        try:
            return max(low, min(int(raw.get(key, default)), high))
        except (TypeError, ValueError):
            return default
    return {"keep_days": num("keep_days", KEEP_DAYS, 1, 3650),
            "keep_max": num("keep_max", KEEP_MAX, 10, 100000),
            "restore": num("restore", RESTORE_LIMIT, 0, 1000)}


def _jsonable(value):
    """`value` if json can write it, else its text - a record must never fail to save."""
    try:
        json.dumps(value)
        return value
    except (TypeError, ValueError):
        if isinstance(value, dict):
            return {str(k): _jsonable(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [_jsonable(v) for v in value]
        return str(value)


def spec_to_dict(spec):
    data = cli_jobs.spec_to_dict(spec)
    data.update(origin=getattr(spec, "origin", "manual") or "manual",
                origin_ref=getattr(spec, "origin_ref", "") or "",
                chat_thread=getattr(spec, "chat_thread", "") or "",
                chat_user=getattr(spec, "chat_user", "") or "",
                # The project (projects.py) and its instruction files at creation.
                project_id=getattr(spec, "project_id", "") or "")
    files = getattr(spec, "instruction_files", None)
    if files is not None:
        data["instruction_files"] = list(files)
    if getattr(spec, "kind", "pr") != "docs":
        data["kind"] = "pr"
    return data


def spec_from_dict(data):
    """The spec a record describes, or ValueError. The webhook is the one saved now (it
    is a secret and never written into a record), as for a command-line job."""
    import dataclasses  # noqa: PLC0415
    spec = cli_jobs.spec_from_dict(data)
    docs = getattr(spec, "kind", "pr") == "docs"
    return dataclasses.replace(
        spec, origin=str(data.get("origin") or "manual"),
        origin_ref=str(data.get("origin_ref") or ""),
        chat_thread=str(data.get("chat_thread") or ""),
        chat_user=str(data.get("chat_user") or ""),
        project_id=str(data.get("project_id") or ""),
        instruction_files=(tuple(str(f) for f in data["instruction_files"] if isinstance(f, str))
                           if isinstance(data.get("instruction_files"), list) else None),
        webhook_url=(config.get_docs_webhook_url() if docs else config.get_webhook_url())
        or None)


class JobStore:
    """Reads and writes job folders. All methods are best-effort except where noted:
    a full disk must never take a review down with it."""

    def __init__(self, root=None, clock=time.time):
        # Read when built, not at import: a test (or a run) that moves the settings
        # folder moves the jobs with it.
        self.root = root or (config.CONFIG_DIR / "jobs")
        self.clock = clock

    # ----- paths -----
    def folder(self, job_id):
        if not jobid.valid(job_id):
            raise ValueError(f"not a job ID: {job_id!r}")
        return self.root / job_id

    def ids(self):
        """Every stored job ID (folder names), unordered."""
        try:
            return [p.name for p in self.root.iterdir() if p.is_dir() and jobid.valid(p.name)]
        except OSError:
            return []

    # ----- records -----
    def save(self, record):
        """Replace a job's record atomically."""
        try:
            folder = self.folder(record["job_id"])
            folder.mkdir(parents=True, exist_ok=True)
            tmp = folder / f".{RECORD}.{os.getpid()}.tmp"
            tmp.write_text(json.dumps(_jsonable(record), indent=1), encoding="utf-8")
            os.replace(str(tmp), str(folder / RECORD))
            return True
        except (OSError, ValueError, KeyError):
            return False

    def load(self, job_id):
        try:
            data = json.loads((self.folder(job_id) / RECORD).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and data.get("job_id") == job_id else None

    def records(self):
        """Every readable record, newest first."""
        out = [r for r in (self.load(i) for i in self.ids()) if r]
        out.sort(key=lambda r: float(r.get("created") or 0), reverse=True)
        return out

    def delete(self, job_id):
        try:
            shutil.rmtree(self.folder(job_id), ignore_errors=True)
        except ValueError:
            pass

    # ----- the transcript -----
    # Never held open: each write opens, appends and closes. An open handle would
    # stop Windows deleting the job's folder (the × and Clear all), and a handle per
    # job is a resource the app does not need to hold.
    def append_log(self, job_id, lines, fresh=False):
        """Append encoded transcript lines (truncating first with `fresh`). True when
        written; False leaves them for the caller to try again."""
        try:
            folder = self.folder(job_id)
            folder.mkdir(parents=True, exist_ok=True)
            with open(folder / OUTPUT, "w" if fresh else "a", encoding="utf-8",
                      newline="\n") as fh:
                fh.writelines(lines)
            return True
        except (OSError, ValueError):
            return False

    def read_log(self, job_id, limit=None):
        """[(text, tag)] of a job's transcript; the last `limit` lines when given."""
        try:
            with open(self.folder(job_id) / OUTPUT, encoding="utf-8", errors="replace") as fh:
                lines = fh.readlines()
        except (OSError, ValueError):
            return []
        if limit:
            lines = lines[-limit:]
        out = []
        for line in lines:
            try:
                text, tag = json.loads(line)
            except (ValueError, TypeError):
                continue
            out.append((str(text), tag if isinstance(tag, str) or tag is None else None))
        return out

    # ----- housekeeping -----
    def prune(self, keep_days=KEEP_DAYS, keep_max=KEEP_MAX, active=()):
        """Delete finished jobs older than `keep_days`, then the oldest beyond `keep_max`.
        Jobs in `active` (job IDs) are never touched. Returns how many went."""
        now = self.clock()
        gone = 0
        records = self.records()
        kept = 0
        for r in records:                 # newest first
            jid = r.get("job_id")
            if jid in active:
                continue
            when = float(r.get("finished") or r.get("created") or 0)
            if now - when > keep_days * 86400 or kept >= keep_max:
                self.delete(jid)
                gone += 1
            else:
                kept += 1
        return gone


def record_of(job, now=None):
    """The record for a jobs.Job, as JSON-safe data."""
    spec = job.spec
    return {
        "job_id": job.job_id, "kind": getattr(spec, "kind", "pr"),
        "created": job.created, "last_run": job.last_run, "finished": job.finished,
        "saved": now or time.time(),
        "status": job.status, "label": job.label, "spec": spec_to_dict(spec),
        "stages": dict(job.stages), "verdict_raw": job.verdict_raw,
        "verdict_key": job.verdict_key, "impact": job.impact, "source": job.source,
        "dest": job.dest, "author": job.author, "tokens": job.tokens,
        "result": job.result, "error": job.error, "data": job.data,
        "chat": [list(t) for t in job.chat], "session_id": job.session_id,
        "jira_ids": list(getattr(spec, "jira_ids", ()) or ()),
        "gdoc_ids": list(getattr(spec, "gdoc_ids", ()) or ()),
    }


def apply_record(job, record):
    """Fill a fresh jobs.Job from a record (the spec is already set)."""
    job.job_id = record["job_id"]
    job.created = float(record.get("created") or 0) or job.created
    job.last_run = float(record.get("last_run") or 0) or job.created
    job.finished = record.get("finished")
    job.stages = {str(k): str(v) for k, v in (record.get("stages") or {}).items()}
    for key in ("verdict_raw", "verdict_key", "impact", "source", "dest", "author",
                "session_id"):
        setattr(job, key, str(record.get(key) or ""))
    job.tokens = record.get("tokens") if isinstance(record.get("tokens"), dict) else {}
    job.result = record.get("result")
    job.error = record.get("error")
    job.data = record.get("data") if isinstance(record.get("data"), dict) else {}
    job.chat = [(str(r), str(t)) for r, t in (record.get("chat") or [])
                if r in ("you", "chat")]
    return job

