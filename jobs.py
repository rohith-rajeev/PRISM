"""Job model and scheduler for PRISM.

One job is one pull request being reviewed. Jobs run concurrently, each with
its own agent conversation, cancellation token and log buffer, so the UI can
show a list of them and open any one for detail.

Deliberately free of Tkinter: everything here is a plain model plus threads,
which keeps the scheduler testable headlessly. The UI layer owns the queue this
module writes to and is the only thing that mutates a Job - see the threading
note on JobManager.
"""

import collections
import dataclasses
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import json

import chat as chat_mod
import chatsources
import docreview
import findings as findings_mod
import jobid
from pathutil import native_path
from orchestrator import (INTERNAL_SUMMARY_KEYS, REGION_DEFAULT, Cancelled, RunControl,
                          followup_declined, full_pipeline, run_followup)

# Each job is a full agent run - model calls, AWS, git. Running an unbounded
# number at once invites provider rate limits and spawns unbounded child
# processes, so extra jobs queue and start as slots free. Three live jobs
# turned out to be enough to make model/API rate limits bite in practice -
# two stays comfortably under them, with the rest queued instead of stalling.
# Two jobs can always be *working*: a job waiting for a person (a question, or a
# merge into a protected branch to approve) is idle - no model calls, no engine
# process - so it does not hold a slot, and the next queued job starts meanwhile.
MAX_PARALLEL_JOBS = 2

# Per-job ring buffer. 5,000 lines renders in ~8 ms when switching jobs and
# costs roughly half a megabyte.
LOG_LINES_PER_JOB = 5000

QUEUED, RUNNING, NEEDS_INPUT = "queued", "running", "needs-input"
STOPPING, STOPPED, DONE, ERROR = "stopping", "stopped", "done", "error"
ACTIVE_STATES = (QUEUED, RUNNING, NEEDS_INPUT, STOPPING)
TERMINAL_STATES = (STOPPED, DONE, ERROR)


@dataclass(frozen=True)
class JobSpec:
    """Immutable snapshot of the form at the moment a job was created.

    Frozen on purpose: editing the form afterwards to set up the next job must
    never reach back into a job already running.
    """

    project_dir: str
    repo_name: str
    pr_id: str
    local_repo: str = None
    region: str = REGION_DEFAULT
    model: str = None
    do_review: bool = True
    do_update_desc: bool = True
    do_merge: bool = True
    do_sync: bool = True
    dry_run: bool = False
    webhook_url: str = None
    custom_instructions: str = ""
    # Where the job came from: "manual" for the New-job form, "codegen" for a PR
    # codegen handed over (see codegen_bridge), "queue" for one taken from the shared
    # review queue (see reviewqueue). Display and routing only - these are
    # deliberately absent from pipeline_kwargs(), so the review/merge pipeline
    # behaves identically whoever asked for it.
    origin: str = "manual"
    origin_ref: str = ""
    # The person who started the review (config.get_username at creation). It is
    # written onto the PR description and the chat card so the review can be
    # traced to someone; "" leaves both exactly as they were before it existed.
    reviewer: str = ""
    # Where the request lives, fixed when the job is created (FR-GL-1, FR-X-1): a
    # CodeCommit pull request, or a GitLab merge request - then `repo_name` is the
    # GitLab project path ("group/sub/project"), `pr_id` the merge request's number
    # and `host_url` the GitLab address. Never the token: that is read when used.
    host: str = "codecommit"
    host_url: str = ""
    # The Google Chat thread a queued request came from: the finished-review card
    # answers there. "" (every other job) posts exactly as before.
    chat_thread: str = ""
    # Who asked in that chat ("users/123"): the finished card @mentions them. "" = nobody.
    chat_user: str = ""
    # The project the job belongs to (projects.py) - "" for one started outside any
    # project, which then counts as the first project's. And that project's instruction
    # files as they were when the job was created (paths from the project folder, see
    # projectrules.entries_for_repo); None: no project, the saved setting applies.
    project_id: str = ""
    instruction_files: tuple = None

    def __post_init__(self):
        if self.instruction_files is not None:
            object.__setattr__(self, "instruction_files", tuple(self.instruction_files))
        # Paths typed with either kind of slash are made valid for this OS.
        object.__setattr__(self, "project_dir", native_path(self.project_dir))
        if self.local_repo:
            object.__setattr__(self, "local_repo", native_path(self.local_repo))

    # Which kind of job this is. A documentation review (docreview.DocJobSpec)
    # says "docs"; everything that reads `kind` treats a missing one as "pr".
    kind = "pr"

    @property
    def is_gitlab(self):
        return self.host == "gitlab"

    @property
    def label(self):
        if self.is_gitlab:
            return f"{self.repo_name} !{self.pr_id}"
        return f"{self.repo_name} #{self.pr_id}"

    @property
    def dup_key(self):
        """Two jobs on the same request would both write its description."""
        # GitLab project paths are case-insensitive; CodeCommit names are not.
        name = self.repo_name.lower() if self.is_gitlab else self.repo_name
        return (self.host or "codecommit", (self.host_url or "").rstrip("/").lower(),
                name, str(self.pr_id))

    @property
    def clone_key(self):
        """Resolved clone path, for spotting two jobs sharing one checkout."""
        target = self.local_repo or self.project_dir
        try:
            return str(Path(native_path(target)).resolve())
        except Exception:  # noqa: BLE001
            return str(target)

    def summary_bits(self):
        """Short descriptor for a jobs-list row."""
        bits = ["GitLab" if self.is_gitlab else self.region]
        if self.origin in ("codegen", "queue"):
            bits.insert(0, f"via {self.origin}")
        if not self.do_review:
            bits.append("no review")
        if self.dry_run:
            bits.append("dry run")
        if not self.do_merge:
            bits.append("no auto-merge")
        return " · ".join(bits)

    def pipeline_kwargs(self):
        return dict(project_dir=self.project_dir, repo_name=self.repo_name,
                    pr_id=self.pr_id, local_repo=self.local_repo,
                    region=self.region, model=self.model,
                    do_review=self.do_review, do_update_desc=self.do_update_desc,
                    do_merge=self.do_merge, do_sync=self.do_sync, dry_run=self.dry_run,
                    webhook_url=self.webhook_url,
                    custom_instructions=self.custom_instructions,
                    reviewer=self.reviewer, host=self.host, host_url=self.host_url,
                    **({"chat_thread": self.chat_thread} if self.chat_thread else {}),
                    **({"chat_user": self.chat_user} if self.chat_user else {}),
                    **({"instruction_files": self.instruction_files}
                       if self.instruction_files is not None else {}))


class AskBridge:
    """Blocking ask() for a worker thread, answered on the UI thread.

    The pipeline runs off-thread and Tk is not thread-safe, so a question goes
    through the same queue as log lines and the worker parks on an Event until
    the UI resolves it. The wait is polled rather than indefinite so stopping a
    job while its question is on screen releases the worker instead of leaking
    a parked thread.
    """

    def __init__(self, job):
        self.job = job
        self._event = threading.Event()
        self._answer = None

    def ask(self, question, choices=None):
        """Ask the user. `choices` turns the panel into buttons.

        Used for merge conflicts, where a free-text answer would be ambiguous
        and the user must pick one side per hunk.
        """
        self._event.clear()
        self._answer = None
        payload = {"text": question, "choices": choices} if choices else question
        self.job.emit_event("ask", payload)
        while not self._event.wait(0.2):
            if self.job.control.cancelled():
                return None
        return self._answer

    def resolve(self, answer):
        self._answer = answer
        self._event.set()


class Job:
    """One pull request under review."""

    def __init__(self, job_id, spec, out_q):
        self.id = job_id
        self.spec = spec
        self._out_q = out_q
        self.status = QUEUED
        self.stages = {}
        self.verdict_raw = ""
        self.verdict_key = ""
        self.impact = ""
        self.source = ""
        self.dest = ""
        self.author = ""
        self.tokens = {}
        self.pending_question = None
        self.result = None
        self.error = None
        # The transcript. With a store (jobstore.py) it is also written to disk as it
        # grows, and a finished job's copy in memory is dropped when it is off screen
        # (unload) - read back from disk the next time anything reads `log`.
        self._log = collections.deque(maxlen=LOG_LINES_PER_JOB)
        self.store = None
        self._unwritten = []            # transcript lines not yet on disk (flush_log)
        self._saved = None              # what the store last saved (see JobManager.flush)
        self.created = time.time()
        # When it last started running: the creation time, then again on every retry.
        self.last_run = self.created
        self.finished = None
        self.control = RunControl()
        self.ask = AskBridge(self)
        self.thread = None
        self._note_lock = threading.Lock()
        self._pending_note = None
        # The reviewer's conversation, once it has one - lets the person keep
        # asking about this PR after the job has finished (see
        # JobManager.start_followup). followup_control is that turn's own
        # token: the job's control is already spent by the time it is used.
        self.session_id = ""
        self.followup_busy = False
        self.followup_control = None
        # The live chat (FR-CHAT): its thread lives as long as the job does - kept across
        # a retry, dropped with the job - and is never part of the OUTPUT log.
        self.chat = []                  # [(role, text)]: role is "you" or "chat"
        self.chat_open = False
        self.chat_busy = False
        self.chat_control = None
        # What the finished run reported, as data (findings, per-document results,
        # scale...): what the chat answers from, next to the status and the log.
        self.data = {}
        # The job's ID (see jobid.py), on every chat card it posts and on its row. Fixed
        # for life: a retry is the same job and keeps it. (`id` is the list's own
        # number for the job; this is the one people see and search for.)
        self.job_id = jobid.new()

    def matches(self, query):
        """Whether a job-list search for `query` finds this job (see jobid.matches)."""
        return jobid.matches(query, [self.job_id], self.label)

    # ----- plumbing -----
    def emit_event(self, kind, payload):
        """Post to the UI queue. Called from the worker thread only."""
        self._out_q.put((self.id, kind, payload))

    def queue_note(self, text):
        """UI thread: leave a steering note for the worker to pick up.

        There is no live channel into an agent turn already in flight (see
        pop_note), so the note waits here until the pipeline next checks for
        one - between agent turns, not mid-turn.
        """
        text = (text or "").strip()
        if not text:
            return
        with self._note_lock:
            self._pending_note = text

    def pop_note(self):
        """Worker thread: take and clear the pending note, if any."""
        with self._note_lock:
            note, self._pending_note = self._pending_note, None
            return note

    @property
    def log(self):
        """The transcript (the last LOG_LINES_PER_JOB lines), from disk when unloaded."""
        if self._log is None:
            lines = self.store.read_log(self.job_id, LOG_LINES_PER_JOB) if self.store else []
            self._log = collections.deque(lines, maxlen=LOG_LINES_PER_JOB)
        return self._log

    def append_log(self, text, tag=None):
        """The single place log lines are recorded.

        Both the live tail and the replay-on-switch read this buffer, so the
        cap applies to both; capping only the buffer would let a displayed
        job's widget grow unbounded while the model behind it stayed bounded.
        With a store the line is also appended to the job's transcript on disk.
        """
        self.log.append((text, tag))
        if self.store is not None:
            try:
                self._unwritten.append(json.dumps([text, tag], ensure_ascii=False) + "\n")
            except (ValueError, TypeError):
                return
            if len(self._unwritten) > LOG_LINES_PER_JOB:
                # Disk unwritable for a long while: keep only what the log keeps.
                del self._unwritten[:-LOG_LINES_PER_JOB]

    def flush_log(self, fresh=False):
        """Put the lines written since the last flush on disk, in one append (the file
        is not held open). `fresh` starts the transcript over (a new run)."""
        if self.store is None or not (self._unwritten or fresh):
            return
        lines, self._unwritten = self._unwritten, []
        if not self.store.append_log(self.job_id, lines, fresh=fresh):
            self._unwritten = lines + self._unwritten

    close_log = flush_log

    def unload(self):
        """Drop a finished job's transcript from memory; it is on disk. Off screen only."""
        if self.store is not None and self.is_terminal and not self.chat_busy \
                and not self.followup_busy:
            self.flush_log()
            if not self._unwritten:          # only once it is all on disk
                self._log = None

    # ----- state -----
    @property
    def is_active(self):
        return self.status in ACTIVE_STATES

    @property
    def is_terminal(self):
        return self.status in TERMINAL_STATES

    @property
    def label(self):
        return self.spec.label

    def chat_details(self):
        """The job's details right now, as chat.snapshot() reads them. UI thread only."""
        spec, data = self.spec, self.data or {}
        docs = getattr(spec, "kind", "pr") == "docs"
        result = self.result if isinstance(self.result, dict) else {}
        if docs:
            settings = spec.summary_bits()
            target = "; ".join(
                (f"{t.label}: {t.repo_name} @ {t.branch}" if t.has_repo else t.label)
                + " - " + ", ".join(list(t.files) + [f"{u.name} (uploaded"
                                                     + (f", to {u.dest}" if u.dest else "")
                                                     + ")" for u in t.uploads])
                for t in spec.targets)
            host = None
        else:
            settings = spec.summary_bits()
            target = spec.label
            host = "GitLab " + spec.host_url if getattr(spec, "is_gitlab", False) \
                else f"CodeCommit ({spec.region})"
        return {
            "label": spec.label, "kind": "docs" if docs else "pr", "job_id": self.job_id,
            "status": self.status + (f" (waiting for the person: {self.pending_question}"
                                     f")" if self.pending_question and
                                     isinstance(self.pending_question, str) else ""),
            "stages": dict(self.stages), "settings": settings, "host": host,
            "target": target, "branches": self.branches,
            "owner": getattr(spec, "owner", "") or None,
            "reviewer": getattr(spec, "reviewer", "") or None,
            "verdict": data.get("verdict") or self.verdict_raw,
            "impact": self.impact or data.get("impact"),
            "impact_reason": data.get("impact_reason"),
            "scale": data.get("scale"), "scale_reason": data.get("scale_reason"),
            "standards": data.get("standards"),
            "merged": result.get("merged") if "merged" in result else None,
            "stopped": result.get("stopped") or None, "error": self.error,
            # Each with its ID (P-AC2D5), also for a job saved before findings had one.
            "findings": (findings_mod.assign_uids(
                [dict(f) for f in data.get("findings") or [] if isinstance(f, dict)])
                if data else None),
            "documents": data.get("documents"),
            "output": [t for t, tag in self.log if tag not in ("tool",)],
        }

    @property
    def branches(self):
        """"source → dest", or "" until the pipeline has looked the PR up."""
        if getattr(self.spec, "kind", "pr") == "docs":
            return self.spec.branches_text
        return f"{self.source} → {self.dest}" if self.source and self.dest else ""

    @property
    def last_executed(self):
        """When this job last ran: its end if it has finished, else when it started."""
        return (self.finished if self.is_terminal and self.finished else None) \
            or self.last_run

    def executed_ago(self, now=None):
        """"27 mins ago", "2 days ago"; "started 3 mins ago" while it is still running."""
        words = time_ago(self.last_executed, now)
        return words if self.is_terminal else f"started {words}"

    def detail_facts(self):
        """What a job page lists under its title, as [(icon, label, value)].

        `icon` is a Material icon name (see materialicons.py). One fact per line, so a
        pull-request review and a document review each read as a short list instead of one
        run-on line; empty values are left out. Read on the UI thread, like the rest."""
        spec = self.spec
        docs = getattr(spec, "kind", "pr") == "docs"
        facts = [("tag", "Job ID", self.job_id)]
        via = ([("inbox", "Requested via",
                 "Review queue" if spec.origin == "queue" else "Codegen")]
               if spec.origin in ("codegen", "queue") else [])
        if docs:
            level = (docreview.scrutiny_label(spec.scrutiny, spec.persona)
                     if spec.scrutiny else "")
            facts.append(("rate_review", "Review",
                          f"{docreview.persona_label(spec.persona)} review"
                          + (f" · {level} scrutiny" if level else "")))
            for t in spec.targets:
                if t.has_repo:
                    facts.append(("call_split", f"{t.label} branch", t.branch))
                else:
                    facts.append(("folder_off", t.label, "no repository"))
            if spec.owner:
                facts.append(("person", "Owner", spec.owner))
            facts += via
            if spec.jira_ids:
                facts.append(("assignment", "Jira", ", ".join(spec.jira_ids)))
            if spec.gdoc_ids:
                n = len(spec.gdoc_ids)
                facts.append(("description", "Google Docs", f"{n} Google Doc{'' if n == 1 else 's'}"))
            if not spec.has_requirements:
                facts.append(("warning", "Requirements", "none attached"))
            options = (["no commit"] if not spec.do_commit else
                       ["no push"] if not spec.do_push else [])
            options += ["dry run"] if spec.dry_run else []
        else:
            facts.append(("dns", "Host", "GitLab" if spec.is_gitlab else spec.region))
            if self.branches:
                facts.append(("call_split", "Branches", self.branches))
            if self.author:
                facts.append(("person", "Author", self.author))
            facts += via
            options = [text for text, on in (("no review", not spec.do_review),
                                             ("dry run", spec.dry_run),
                                             ("no auto-merge", not spec.do_merge)) if on]
        if options:
            facts.append(("tune", "Options", " · ".join(o.capitalize() if i == 0 else o
                                                          for i, o in enumerate(options))))
        notes = " ".join((getattr(spec, "custom_instructions", "") or "").split())
        if notes:
            facts.append(("sticky_note_2", "Notes",
                          notes if len(notes) <= 240 else notes[:239].rstrip() + "…"))
        return facts

    def summary_line(self):
        """One-line description for the detail screen header."""
        if getattr(self.spec, "kind", "pr") == "docs":
            return "  ·  ".join([self.spec.label, f"job ID {self.job_id}",
                                 self.spec.branches_text, self.spec.summary_bits()])
        bits = [self.spec.label, f"job ID {self.job_id}",
                "GitLab" if self.spec.is_gitlab else self.spec.region]
        if self.spec.origin in ("codegen", "queue"):
            bits.append(f"via {self.spec.origin}")
        if self.branches:
            bits.append(self.branches)
        if self.author:
            bits.append(f"by {self.author}")
        if not self.spec.do_review:
            bits.append("no review")
        if self.spec.dry_run:
            bits.append("dry run")
        if not self.spec.do_merge:
            bits.append("no auto-merge")
        return "  ·  ".join(bits)


# The key of the "done" payload that carries run_data(): data for the job, not text.
RUN_DATA_KEY = "_data"


def run_data(summary):
    """What a finished run reported, as plain JSON-safe data for the job (the live chat
    reads it): findings, per-document results, and the review's verdict, impact and
    scale. Never raises."""
    try:
        review = summary.get("review")
        out = {"findings": list(summary.get("findings") or []),
               "statuses": list(summary.get("statuses") or [])}
        if review is not None:
            out.update(verdict=getattr(review, "verdict_raw", "") or "",
                       impact=getattr(review, "impact_score", "") or "",
                       impact_reason=getattr(review, "impact_reason", "") or "",
                       scale=getattr(review, "scale", "") or "",
                       scale_reason=getattr(review, "scale_reason", "") or "",
                       standards=getattr(review, "standards", "") or "")
        results = summary.get("results")
        if isinstance(results, list):
            out["documents"] = [{
                "file": r.get("path") or r.get("file"), "decision":
                docreview.decision_words(r.get("verdict_key")),
                "counts": docreview.counts_text(r.get("counts") or {}),
                "impact": r.get("impact"), "scale": r.get("scale"), "copy": r.get("copy"),
                "standards": r.get("standards"),
            } for r in results if isinstance(r, dict)]
            if summary.get("decision"):
                out["verdict"] = docreview.verdict_label(summary["decision"])
            out["scale"] = summary.get("scale") or ""
        return out
    except Exception:  # noqa: BLE001
        return {}


# Sentinel for retry(): "leave the job's model as it is" (None means the default model).
KEEP_MODEL = object()


def find_jobs(jobs, query):
    """The jobs a job-list search for `query` finds, in the order given."""
    return [j for j in jobs if j.matches(query)]


def time_ago(when, now=None):
    """A Unix time as words for a list: "just now", "27 mins ago", "3 hrs ago",
    "2 days ago", "1 week ago", "4 months ago", "1 year ago". "" when unknown."""
    try:
        when = float(when)
    except (TypeError, ValueError):
        return ""
    if when <= 0:
        return ""
    seconds = max(0, int((time.time() if now is None else now) - when))
    for limit, size, unit in ((3600, 60, "min"), (86400, 3600, "hr"),
                              (7 * 86400, 86400, "day"), (30 * 86400, 7 * 86400, "week"),
                              (365 * 86400, 30 * 86400, "month")):
        if seconds < limit:
            if seconds < 60:
                return "just now"
            n = seconds // size
            return f"{n} {unit}{'' if n == 1 else 's'} ago"
    n = seconds // (365 * 86400)
    return f"{n} year{'' if n == 1 else 's'} ago"


class DuplicateJob(Exception):
    """Raised when the same pull request is already being worked on."""


class JobManager:
    """Owns the jobs and decides which of them run.

    Threading contract: worker threads only ever put messages on the queue.
    Every mutation of a Job happens on the UI thread, driven by draining that
    queue - so the model can be read for repaint without locking.
    """

    def __init__(self, out_q, runner=full_pipeline, max_parallel=None,
                 followup_runner=run_followup, on_outcome=None,
                 doc_followup_runner=docreview.run_followup, chat_runner=None,
                 store=None):
        self.out_q = out_q
        # Where jobs are kept on disk (jobstore.JobStore), or None to keep them in
        # memory only - as before, and what the tests use unless they say otherwise.
        self.store = store
        # Optional observer, called on the worker thread as
        # on_outcome(job, summary=..., error=..., stopped=...) once a run ends.
        # Observing only: it cannot change the job, and anything it raises is
        # swallowed. None (the default) leaves behaviour exactly as it was.
        self._on_outcome = on_outcome
        self._followup_runner = followup_runner
        self._doc_followup_runner = doc_followup_runner
        self._chat_runner = chat_runner or chat_mod.ask
        self._chat_sources = chatsources.for_job
        self.jobs = {}           # insertion-ordered; doubles as display order
        # The model a job with none chosen runs on, named: a callable returning
        # "provider/model" (the desktop sets config.default_model). None leaves such a
        # job to the engine's own default, as before.
        self.default_model = None
        # The project a job belongs to and its instruction files: a callable
        # (spec, new=) -> (project id, files) or None (the desktop sets
        # projects.binding). None leaves specs as they are.
        self.project_for = None
        self._next_id = 1
        self._runner = runner
        # Explicit None check, not `or`: a limit of 0 is meaningful
        # (start nothing) and `or` would silently turn it into the default.
        self.max_parallel = (MAX_PARALLEL_JOBS if max_parallel is None
                             else max_parallel)

    # ----- admission -----
    def duplicate_of(self, spec):
        """An active job for the same PR, if there is one.

        Two jobs on one PR would both read-modify-write its description, and
        CodeCommit offers no revision token on that call, so one set of
        findings would be silently lost.
        """
        for job in self.jobs.values():
            if getattr(spec, "kind", "pr") == "docs" or \
                    getattr(job.spec, "kind", "pr") == "docs":
                # A documentation review is the same job only when it covers
                # the very same documents on the same branches.
                if job.is_active and getattr(job.spec, "kind", "pr") == \
                        getattr(spec, "kind", "pr") and \
                        job.spec.dup_key == spec.dup_key:
                    return job
                continue
            if job.is_active and job.spec.dup_key == spec.dup_key:
                return job
        return None

    def shares_clone_with(self, spec):
        """An active job using the same checkout - allowed, but worth saying.

        Safe because the git sync serialises on the clone path, but the second
        job may visibly wait, so the UI warns rather than letting it look hung.
        """
        for job in self.jobs.values():
            if job.is_active and job.spec.clone_key == spec.clone_key:
                return job
        return None

    def _with_model(self, spec):
        """`spec` with its model filled in when none was chosen, so every job - from the
        form, the queue, codegen or a Retry - runs on the default model and says which."""
        if getattr(spec, "model", None) or self.default_model is None:
            return spec
        try:
            model = (self.default_model() or "").strip()
        except Exception:  # noqa: BLE001 - an unreadable setting leaves the engine's
            model = ""
        return dataclasses.replace(spec, model=model) if model else spec

    def _with_project(self, spec, refresh=False):
        """`spec` tied to its project: the project's id when it has none, and the
        project's instruction files - at creation, and again on a Retry (`refresh`), so
        a project edited since applies to the next run."""
        if self.project_for is None:
            return spec
        try:
            hit = self.project_for(spec, new=not refresh)
        except Exception:  # noqa: BLE001 - an unreadable projects file leaves the spec
            return spec
        if not hit:
            return spec
        pid, files = hit
        changes = {}
        if pid and pid != (getattr(spec, "project_id", "") or ""):
            changes["project_id"] = pid
        if refresh or getattr(spec, "instruction_files", None) is None:
            changes["instruction_files"] = tuple(files)
        return dataclasses.replace(spec, **changes) if changes else spec

    def create(self, spec):
        spec = self._with_project(self._with_model(spec))
        dup = self.duplicate_of(spec)
        if dup is not None:
            raise DuplicateJob(
                f"{spec.label} is already being reviewed (job #{dup.id}).")
        job = Job(self._next_id, spec, self.out_q)
        self.jobs[job.id] = job
        self._next_id += 1
        if self.store is not None:
            job.store = self.store
            job.flush_log(fresh=True)
            self._save(job)
        return job

    # The steps a Retry may switch on or off, per kind of job (JobManager.retry's
    # `options`): the same checkboxes as the New-job form.
    RETRY_OPTIONS = {"pr": ("do_review", "do_update_desc", "do_sync", "do_merge", "dry_run"),
                     "docs": ("do_commit", "do_push", "dry_run")}

    @classmethod
    def retry_options(cls, spec, options):
        """`spec` with the steps in `options` ({name: bool}) switched as asked.

        Only the kind's own steps (RETRY_OPTIONS); ValueError for any other name. The
        form's rules hold: no PR description without a review, no push without a
        commit. Unchanged values leave the spec as it is.
        """
        kind = getattr(spec, "kind", "pr")
        allowed = cls.RETRY_OPTIONS["docs" if kind == "docs" else "pr"]
        unknown = sorted(set(options) - set(allowed))
        if unknown:
            raise ValueError(f"Not a step of this job: {', '.join(unknown)}.")
        changes = {k: bool(v) for k, v in options.items() if bool(v) != getattr(spec, k)}
        merged = {k: changes.get(k, getattr(spec, k)) for k in allowed}
        if kind == "docs":
            if not merged["do_commit"] and merged["do_push"]:
                changes["do_push"] = False
        elif not merged["do_review"] and merged["do_update_desc"]:
            changes["do_update_desc"] = False
        changes = {k: v for k, v in changes.items() if v != getattr(spec, k)}
        return dataclasses.replace(spec, **changes) if changes else spec

    def retry(self, job_id, model=KEEP_MODEL, persona=None, options=None,
              instructions=None):
        """Rerun a finished job in place - same id, row and spec.

        Same repo, PR id, flags and model - nothing to retype, and nothing
        new added to the jobs list either: the existing row just goes back
        to queued with its log and verdict cleared. The rerun automatically
        scopes itself to what changed since PRISM's last completed review of
        this PR (orchestrator._incremental_context), backed by PRISM's own
        local record of what it actually reviewed, so a retry costs no more
        context-setup than any other job.

        `persona` (a document review only) reruns it as another reviewer role - a key
        of docreview.PERSONAS; None keeps the job's own. ValueError for an unknown
        role, or a role given for a pull request, which has none.

        `options` ({step: bool}, see RETRY_OPTIONS) switches steps on or off for this
        and later runs - e.g. a review whose findings a person accepts, retried with
        the review and the description update off, so it only syncs and merges.
        ValueError for a step the job does not have.

        `instructions` (optional) replaces the job's custom instructions for this and
        later runs; "" clears them, None keeps them.

        None for a job that isn't finished yet (nothing to retry) or doesn't
        exist. Raises DuplicateJob exactly like create() when another active
        job already covers this PR - retry is not a way around that guard.
        The job being retried is itself terminal at this point, so it can
        never be the one duplicate_of() finds.
        """
        job = self.jobs.get(job_id)
        if job is None or not job.is_terminal:
            return None
        spec = job.spec
        if options:
            spec = self.retry_options(spec, options)
        if persona is not None:
            if getattr(spec, "kind", "pr") != "docs":
                raise ValueError("Only a document review has a reviewer role.")
            persona = docreview.normalise_persona(persona)
            if persona != spec.persona:
                spec = dataclasses.replace(spec, persona=persona)
        if instructions is not None:
            # Custom instructions for this and later runs; "" clears them.
            text = str(instructions).strip()
            if text != (getattr(spec, "custom_instructions", "") or ""):
                spec = dataclasses.replace(spec, custom_instructions=text)
        if model is not KEEP_MODEL and (model or None) != spec.model:
            # The next iteration may use a different model; everything else
            # in the spec stays exactly as it was.
            spec = dataclasses.replace(spec, model=model or None)
        spec = self._with_project(self._with_model(spec), refresh=True)
        dup = self.duplicate_of(spec)
        if dup is not None:
            raise DuplicateJob(
                f"{spec.label} is already being reviewed (job #{dup.id}).")
        # Only now: a refused retry leaves the job exactly as it was. It keeps its job ID.
        job.spec = spec
        job.status = QUEUED
        job.stages = {}
        job.verdict_raw = ""
        job.verdict_key = ""
        job.impact = ""
        job.source = job.dest = job.author = ""
        job.session_id = ""
        self._cancel_followup(job)
        job.tokens = {}
        job.pending_question = None
        job.result = None
        job.error = None
        job._unwritten = []
        job._log = collections.deque(maxlen=LOG_LINES_PER_JOB)
        job.flush_log(fresh=True)
        job.finished = None
        job.last_run = time.time()
        job.control = RunControl()
        job.ask = AskBridge(job)
        job.thread = None
        job.pop_note()   # drop any note left over from the previous run
        job.data = {}    # the chat thread itself is kept: it lives as long as the job
        return job

    # ----- scheduling -----
    @property
    def running_count(self):
        """Jobs holding a slot: working, or still winding down. Not one waiting for
        a person - see MAX_PARALLEL_JOBS. Once answered it carries on at once, so for
        a moment more than two may be working; it never waits behind the queue."""
        return sum(1 for j in self.jobs.values()
                   if j.status in (RUNNING, STOPPING))

    def pump(self):
        """Start queued jobs while there is room. Call from the UI thread."""
        started = []
        for job in self.jobs.values():
            if self.running_count >= self.max_parallel:
                break
            if job.status == QUEUED:
                self._launch(job)
                started.append(job)
        return started

    def _launch(self, job):
        job.status = RUNNING
        job.thread = threading.Thread(target=self._work, args=(job,), daemon=True)
        job.thread.start()

    def _work(self, job):
        """Worker body. Posts messages; never touches Job state directly."""
        try:
            # A documentation job brings its own pipeline; a pull request uses
            # the one this manager was built with, exactly as before.
            runner = getattr(job.spec, "runner", None) or self._runner
            summary = runner(
                emit=lambda m, tag=None: job.emit_event("log", (m, tag)),
                progress=lambda stage, state: job.emit_event("progress", (stage, state)),
                control=job.control, ask=job.ask.ask, get_note=job.pop_note,
                job_id=job.job_id, **job.spec.pipeline_kwargs())
            # "tokens" is a small dict for the UI to render directly; every
            # other field is a short display string, same as before. The
            # structured findings are data for `prism jobs --json`, not text.
            payload = {k: v if isinstance(v, bool) else str(v)[:160]
                      for k, v in summary.items() if k not in INTERNAL_SUMMARY_KEYS}
            payload["tokens"] = summary.get("tokens")
            # What the run reported, as data for the live chat - not display text.
            payload[RUN_DATA_KEY] = run_data(summary)
            job.emit_event("done", payload)
            self._notify(job, summary=summary)
        except Exception as e:  # noqa: BLE001
            # Stopping kills the child process, so the failure it provokes is
            # the stop, not a real error - report it as such.
            if job.control.cancelled():
                job.emit_event("stopped", None)
                self._notify(job, stopped=True)
            else:
                job.emit_event("error", str(e)[:3000])
                self._notify(job, error=e)

    def _notify(self, job, **outcome):
        if self._on_outcome is None:
            return
        try:
            self._on_outcome(job, **outcome)
        except Exception:  # noqa: BLE001
            pass

    # ----- follow-up questions after a job has finished -----
    def start_followup(self, job_id, text):
        """Put a question or request to the reviewer about a finished job.

        Returns the job when it was started, None when it can't be (unknown or
        still-active job - an active one takes a steering note instead - empty
        text, or a follow-up already in flight). The reviewer is read-only and
        nothing acts on its answer, so this can never merge or write anything;
        it only adds to the job's log. Call from the UI thread.
        """
        job = self.jobs.get(job_id)
        text = (text or "").strip()
        # A live-chat answer may be continuing the same reviewer session: never run two
        # turns on one session at once.
        if job is None or not job.is_terminal or job.followup_busy or job.chat_busy \
                or not text:
            return None
        job.followup_busy = True
        job.followup_control = RunControl()
        threading.Thread(target=self._followup_work, args=(job, text, job.followup_control),
                         daemon=True).start()
        return job

    def _cancel_followup(self, job):
        ctl, job.followup_control = job.followup_control, None
        job.followup_busy = False
        if ctl is not None:
            ctl.cancel()

    def _followup_work(self, job, text, control):
        """Worker body for one follow-up turn. Posts messages only."""
        def emit(m, tag=None):
            # A follow-up that was cancelled (job retried or removed) must not
            # write into whatever the job is doing now.
            # Token lines are dropped: they would replace the job's total with
            # this one turn's figure (there is no meter carrying the rest).
            if tag != "tokens" and not control.cancelled():
                job.emit_event("log", (m, tag))
        try:
            result = job.result if isinstance(job.result, dict) else {}
            outcome = ("merged" if result.get("merged") is True
                       else f"not merged ({result.get('stopped') or job.status})")
            spec = job.spec
            if getattr(spec, "kind", "pr") == "docs":
                reply, sid = self._doc_followup_runner(
                    text, spec.project_dir, model=spec.model,
                    session_id=job.session_id or None, emit=emit, control=control)
            else:
                reply, sid = self._followup_runner(
                    text, spec.project_dir, spec.repo_name, spec.pr_id,
                    local_repo=spec.local_repo, region=spec.region, model=spec.model,
                    session_id=job.session_id or None, outcome=outcome,
                    emit=emit, control=control,
                    **({"host": spec.host, "host_url": spec.host_url}
                       if spec.is_gitlab else {}))
            if sid:
                emit(sid, "session")
            reason = followup_declined(reply)
            if reason:
                emit(f"⛔ Not actioned - {reason}", "warn")
            else:
                emit("✔ Follow-up answered.", "ok")
        except Cancelled:
            emit("■ Follow-up stopped.", "warn")
        except Exception as e:  # noqa: BLE001
            emit(f"⚠ Follow-up failed: {str(e)[:500]}", "err")
        finally:
            if not control.cancelled():
                job.emit_event("followup_done", None)

    # ----- live chat, in any state -----
    def start_chat(self, job_id, text):
        """Ask the live chat a question about a job, whatever state it is in.

        Returns the job when the question was taken, None when it cannot be (unknown
        job, empty text, or an answer still on its way). It never queues a steering
        note, never counts as a steering round and never touches the running review:
        while the job is active the answer comes from a snapshot of its details in a
        session of its own. Call from the UI thread (the snapshot reads the Job).
        """
        job = self.jobs.get(job_id)
        text = (text or "").strip()
        if job is None or not text or job.chat_busy:
            return None
        # The conversation so far, before this question: what a follow-up refers to.
        history = list(job.chat)
        job.chat.append(("you", text))
        job.chat_busy = True
        job.chat_control = RunControl()
        info = job.chat_details()
        details = chat_mod.snapshot(info)
        # The reviewer's own session only once it is finished with and free.
        session = job.session_id if (job.is_terminal and not job.followup_busy) else None
        threading.Thread(target=self._chat_work,
                         args=(job, text, details, session, job.chat_control, history,
                               list(info.get("findings") or [])),
                         daemon=True).start()
        return job

    def _chat_work(self, job, text, details, session, control, history=(), findings=()):
        spec = job.spec
        try:
            # The documents are read here, off the UI thread: git and Word/PDF reads.
            sources = self._chat_sources(spec, findings, job.job_id)
            reply, _how = self._chat_runner(
                text, details, spec.label, getattr(spec, "kind", "pr"), spec.project_dir,
                model=spec.model, session_id=session or None, control=control,
                history=list(history), sources=sources)
        except Cancelled:
            reply = None
        except Exception as e:  # noqa: BLE001
            reply = f"I couldn't answer that just now ({str(e)[:300]})."
        if not control.cancelled():
            job.emit_event("chat", reply)

    def _cancel_chat(self, job):
        ctl, job.chat_control = job.chat_control, None
        job.chat_busy = False
        if ctl is not None:
            ctl.cancel()

    # ----- control -----
    def stop(self, job_id):
        job = self.jobs.get(job_id)
        if job is None or job.is_terminal:
            return None
        if job.status == QUEUED:
            # Never started: no thread to unwind.
            job.status = STOPPED
            return job
        job.status = STOPPING
        job.control.cancel()      # also releases a parked question
        return job

    def stop_all(self):
        for job_id in list(self.jobs):
            self.stop(job_id)
        for job in self.jobs.values():
            self._cancel_followup(job)
            self._cancel_chat(job)

    def remove(self, job_id):
        """Drop a finished job. Active jobs are stopped first."""
        job = self.jobs.get(job_id)
        if job is None:
            return
        if job.is_active:
            self.stop(job_id)
        self._cancel_followup(job)
        self._cancel_chat(job)
        self.jobs.pop(job_id, None)
        job.close_log()
        if self.store is not None:
            # Removing a job from the list is the person deleting it: its folder goes too.
            self.store.delete(job.job_id)

    def active_jobs(self):
        return [j for j in self.jobs.values() if j.is_active]

    # ----- on disk (jobstore.py) -----
    @staticmethod
    def _state(job):
        """What a saved record depends on, cheaply: a change here means save again."""
        return (job.status, tuple(sorted(job.stages.items())), job.verdict_raw, job.impact,
                job.source, job.dest, job.author, len(job.chat), job.session_id,
                str(job.error)[:200] if job.error else "", id(job.result), id(job.data),
                id(job.spec), json.dumps(job.tokens, sort_keys=True, default=str)
                if job.tokens else "")

    def _save(self, job):
        import jobstore  # noqa: PLC0415 - jobstore imports cli_jobs, which imports us
        if job.is_terminal and job.finished is None:
            job.finished = time.time()
        state = self._state(job)
        if self.store.save(jobstore.record_of(job)):
            job._saved = state

    def flush(self):
        """Save every job whose state changed since it was last saved, and push the
        transcripts written so far to disk. UI thread; cheap when nothing changed."""
        if self.store is None:
            return
        for job in list(self.jobs.values()):
            if job._saved != self._state(job):
                self._save(job)
            job.flush_log()

    def clear_finished(self, kind):
        """Remove every finished job of one kind ("pr" or "docs") - from the list and from
        disk, older ones not in the list included. Running and queued jobs are kept.
        Returns how many were removed."""
        n = 0
        for job in [j for j in self.jobs.values() if j.is_terminal and not j.chat_busy
                    and not j.followup_busy
                    and ("docs" if getattr(j.spec, "kind", "pr") == "docs" else "pr") == kind]:
            self.remove(job.id)
            n += 1
        if self.store is not None:
            live = {j.job_id for j in self.jobs.values()}
            for record in self.store.records():
                rkind = "docs" if record.get("kind") == "docs" else "pr"
                if rkind == kind and record.get("job_id") not in live:
                    self.store.delete(record["job_id"])
                    n += 1
        return n

    def trim(self, keep_finished, keep=None):
        """Forget all but the newest `keep_finished` finished jobs - they stay on disk and
        come back when their job ID is searched for. Only with a store; never `keep` (the
        job on screen) nor a job with a chat or follow-up in flight. Returns how many."""
        if self.store is None:
            return 0
        finished = [j for j in self.jobs.values() if j.is_terminal]
        extra = len(finished) - max(0, keep_finished)
        gone = 0
        for job in finished:              # oldest first (creation order)
            if gone >= extra:
                break
            if job.id == keep or job.chat_busy or job.followup_busy:
                continue
            if job._saved != self._state(job):
                self._save(job)
            job.close_log()
            self.jobs.pop(job.id, None)
            gone += 1
        return gone

    def unload_idle(self, keep=None):
        """Drop the in-memory transcript of every finished job but `keep` (a list id)."""
        for job in self.jobs.values():
            if job.id != keep:
                job.unload()

    def _adopt(self, record):
        """A Job for a stored record, added to the list; None if the record is unusable."""
        import jobstore  # noqa: PLC0415
        try:
            spec = jobstore.spec_from_dict(record.get("spec") or {})
        except (ValueError, TypeError, KeyError):
            return None
        job = Job(self._next_id, spec, self.out_q)
        jobstore.apply_record(job, record)
        job.store = self.store
        job._log = None                   # read from disk when first needed
        status = record.get("status")
        if status in TERMINAL_STATES:
            job.status = status
        else:
            # It was running when PRISM closed (or crashed): it did not finish.
            job.status = STOPPED
            job.result = job.result if isinstance(job.result, dict) else {}
            for sid, state in list(job.stages.items()):
                if state == "active":
                    job.stages[sid] = "error"
            job.append_log("\n" + jobstore.INTERRUPTED_NOTE, "warn")
            job.close_log()
            job._log = None
        self.jobs[job.id] = job
        self._next_id += 1
        job._saved = None if status not in TERMINAL_STATES else self._state(job)
        return job

    def restore(self, limit=None):
        """Put the most recent stored jobs back in the list, oldest first (the list's
        order is creation order). Returns how many. UI thread, at start-up."""
        if self.store is None:
            return 0
        import jobstore  # noqa: PLC0415
        limit = jobstore.settings()["restore"] if limit is None else limit
        known = {j.job_id for j in self.jobs.values()}
        records = [r for r in self.store.records() if r.get("job_id") not in known][:limit]
        n = sum(1 for r in reversed(records) if self._adopt(r) is not None)
        self.flush()                      # interrupted ones are saved as stopped
        return n

    def load_matching(self, query, limit=20):
        """Bring stored jobs whose job ID matches `query` back into the list - a search
        for an old job ID finds it even though it was not restored at start-up.
        Returns the jobs added."""
        query = jobid.normalise_query(query)
        if self.store is None or len(query) < 4:
            return []
        known = {j.job_id for j in self.jobs.values()}
        hits = [i for i in self.store.ids() if i not in known and query in i][:limit]
        added = []
        for record in sorted(filter(None, (self.store.load(i) for i in hits)),
                             key=lambda r: float(r.get("created") or 0)):
            job = self._adopt(record)
            if job is not None:
                added.append(job)
        if added:
            # Keep the list in creation order: re-insert everything sorted by it.
            ordered = sorted(self.jobs.values(), key=lambda j: j.created)
            self.jobs = {j.id: j for j in ordered}
        return added

    def close(self):
        """Save everything and close the transcripts - PRISM is closing."""
        self.flush()
        for job in self.jobs.values():
            job.close_log()
