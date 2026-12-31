"""Job requests: fetch a job that ran on a colleague's machine, by its job ID.

One S3 bucket is the mailbox. A PRISM that wants a job it does not have puts a signed
request there; every other PRISM looks at the pending requests, and the one that has
the job puts a signed, compressed answer back for the requester:

    requests/<job id>/<requester id>.json
    responses/<requester id>/<job id>.json.gz

The contract is in docs/JOB_REQUESTS.md. The bucket is provisioned outside this
repository; its name is worked out from the review-queue ARN the person already
saved, so there is nothing new to set up.

Design rules:

* Nothing is sent or read unless a queue ARN and a signing key are saved.
* Only signed messages are used. An answer must also echo the request it answers.
* What leaves this machine is the job's details, findings, output and documents -
  never local paths, sessions, webhooks, chats or secrets.
* What arrives is data: it is shown and talked about, never run, retried or merged.
* Looking for requests costs one listing; a request for a job this machine does not
  have is never even downloaded.
* One background thread does all the AWS calls; the UI only reads `events` and the
  store. Tk-free and stdlib only (the AWS CLI does the calls), like reviewqueue.py.
"""
import collections
import gzip
import hashlib
import hmac
import io
import json
import os
import queue
import re
import secrets
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import chatsources
import cli_jobs
import config
import diagnostics
import jobid
import jobs as J
import jobstore
import reviewqueue as RQ
from orchestrator import _utf8_env

BUCKET_PREFIX = "prism-job-request-mailbox"
KIND_REQUEST = "prism.job-request"
KIND_ANSWER = "prism.job-answer"
VERSION = 1
# Its own context: a review request's signature can never pass as one of these.
SIGNING_CONTEXT = b"prism.job-mailbox.v1\n"
# Off with PRISM_JOB_MAILBOX=0 (tests).
ENV_SWITCH = "PRISM_JOB_MAILBOX"

TTL = 7 * 24 * 3600
ANSWER_EVERY = 20          # how often pending requests are looked at
COLLECT_FAST = 5           # how often an answer is looked for, just after asking
COLLECT_SLOW = 30          # ... and once the request has waited a while
FAST_FOR = 120
ERROR_BACKOFF = 300        # after a failed call (no access, no bucket, no AWS CLI)
FIRST_DELAY = 5            # the window is up before the first call
AWS_TIMEOUT = 60
MAX_REQUEST_BYTES = 16 * 1024
MAX_PACKED_BYTES = 8 * 1024 * 1024
MAX_PLAIN_BYTES = 32 * 1024 * 1024
MAX_LOG_LINES = 2000

WAITING, RECEIVED, EXPIRED, FAILED = "waiting", "received", "expired", "failed"

_RID_RE = re.compile(r"[0-9a-f]{16}")
_REQUEST_KEY_RE = re.compile(r"requests/([0-9a-f]{10})/([0-9a-f]{16})\.json")
_FULL_TEXT_RE = re.compile(r"The whole text is in .*?: open it when the answer lies past "
                           r"this point\.")


# ---- where the mailbox is ------------------------------------------------------------
def location(queue_settings, mailbox_settings):
    """(bucket, region, account) for this machine, or None without a usable queue ARN."""
    try:
        url, region = RQ.queue_url((queue_settings or {}).get("queue_arn"))
    except ValueError:
        return None
    account = url.rstrip("/").split("/")[-2]
    bucket = ((mailbox_settings or {}).get("bucket") or "").strip()
    return bucket or f"{BUCKET_PREFIX}-{account}", region, account


# ---- signed messages -----------------------------------------------------------------
def _signature(key, kind, text):
    mac = hmac.new(RQ.clean_key(key).encode("utf-8"),
                   SIGNING_CONTEXT + kind.encode("ascii") + b"\n" + text.encode("utf-8"),
                   hashlib.sha256)
    return mac.hexdigest()


def seal(key, kind, payload):
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    return json.dumps({"kind": kind, "v": VERSION, "payload": text,
                       "sig": _signature(key, kind, text)}, ensure_ascii=False)


def unseal(key, kind, body):
    """The payload of a signed message of `kind`; ValueError when it is not one."""
    env = json.loads(body)
    if not isinstance(env, dict) or env.get("kind") != kind or env.get("v") != VERSION:
        raise ValueError("not a PRISM job message of this version")
    text, sig = env.get("payload"), env.get("sig")
    if not isinstance(text, str) or not isinstance(sig, str) or not hmac.compare_digest(
            sig.encode("utf-8", "replace"), _signature(key, kind, text).encode("ascii")):
        raise ValueError("the signature does not verify")
    payload = json.loads(text)
    if not isinstance(payload, dict):
        raise ValueError("the payload is not an object")
    return payload


def pack(text):
    return gzip.compress(text.encode("utf-8"))


def unpack(data, limit=MAX_PLAIN_BYTES):
    """The text of a compressed answer, refusing one that expands past `limit`."""
    with gzip.GzipFile(fileobj=io.BytesIO(data)) as fh:
        out = fh.read(limit + 1)
    if len(out) > limit:
        raise ValueError("the answer is too large")
    return out.decode("utf-8")


# ---- S3, through the AWS CLI -----------------------------------------------------------
class S3Cli:
    """The four S3 calls, signed in as whoever `aws` is - no keys are stored here.
    Every call names the account that must own the bucket."""

    def _run(self, where, verb, *args):
        bucket, region, account = where
        cmd = ["aws", "s3api", verb, "--bucket", bucket, "--expected-bucket-owner", account,
               "--region", region, "--output", "json", *args]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                                  errors="replace", timeout=AWS_TIMEOUT, env=_utf8_env(),
                                  stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            raise RuntimeError("The AWS CLI (`aws`) was not found on PATH.") from None
        except subprocess.TimeoutExpired:
            raise RuntimeError(f"aws s3api {verb} timed out.") from None
        if proc.returncode != 0:
            raise RuntimeError((proc.stderr or proc.stdout).strip()[:400]
                               or f"aws s3api {verb} failed")
        return proc.stdout

    def list(self, where, prefix):
        """[(key, etag, size)] under `prefix`."""
        out = self._run(where, "list-objects-v2", "--prefix", prefix)
        data = json.loads(out) if out.strip() else {}
        return [(o.get("Key") or "", o.get("ETag") or "", int(o.get("Size") or 0))
                for o in data.get("Contents") or []]

    def get(self, where, key):
        with tempfile.TemporaryDirectory(prefix="prism-mail-") as tmp:
            path = os.path.join(tmp, "object")
            self._run(where, "get-object", "--key", key, path)
            return Path(path).read_bytes()

    def put(self, where, key, data):
        with tempfile.TemporaryDirectory(prefix="prism-mail-") as tmp:
            path = os.path.join(tmp, "object")
            Path(path).write_bytes(data)
            self._run(where, "put-object", "--key", key, "--body", path)

    def delete(self, where, key):
        self._run(where, "delete-object", "--key", key)


# ---- the jobs this person asked for ----------------------------------------------------
class RequestedStore:
    """~/.prism/requested/<job id>.json: one file per job asked for. Read once, then
    held in memory; both the UI thread and the mailbox thread go through the lock."""

    def __init__(self, root=None):
        self.root = Path(root or (config.CONFIG_DIR / "requested"))
        self._lock = threading.RLock()
        self._cache = None

    def _all(self):
        if self._cache is None:
            self._cache = {}
            try:
                paths = list(self.root.glob("*.json"))
            except OSError:
                paths = []
            for p in paths:
                try:
                    r = json.loads(p.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if isinstance(r, dict) and jobid.valid(p.stem) and r.get("job_id") == p.stem:
                    self._cache[p.stem] = r
        return self._cache

    def get(self, job_id):
        with self._lock:
            r = self._all().get(job_id)
            return dict(r) if r else None

    def records(self):
        """Every record, the most recently asked for first."""
        with self._lock:
            out = [dict(r) for r in self._all().values()]
        out.sort(key=lambda r: float(r.get("requested_at") or 0), reverse=True)
        return out

    def save(self, record):
        job_id = record.get("job_id")
        if not jobid.valid(job_id):
            return
        with self._lock:
            self._all()[job_id] = dict(record)
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                tmp = self.root / f".{job_id}.{os.getpid()}.tmp"
                tmp.write_text(json.dumps(record), encoding="utf-8")
                os.replace(str(tmp), str(self.root / f"{job_id}.json"))
            except OSError:
                pass                     # still held in memory for this run

    def update(self, job_id, **changes):
        """Merge `changes` into a record; None (nothing written) if it was removed."""
        with self._lock:
            r = self._all().get(job_id)
            if r is None:
                return None
            r = dict(r, **changes)
            self.save(r)
            return r

    def remove(self, job_id):
        with self._lock:
            self._all().pop(job_id, None)
            if jobid.valid(job_id):
                try:
                    (self.root / f"{job_id}.json").unlink()
                except OSError:
                    pass


# ---- what is sent ----------------------------------------------------------------------
def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _strings(v)


def scrub(value, paths=()):
    """`value` with this machine's paths reduced to their last part and secrets removed."""
    known = sorted({p.rstrip("/\\") for p in paths if isinstance(p, str)
                    and (os.path.isabs(p) or re.match(r"[A-Za-z]:[\\/]", p))
                    and len(p.rstrip("/\\")) > 3}, key=len, reverse=True)

    def clean(v):
        if isinstance(v, str):
            for p in known:
                name = p.replace("\\", "/").rsplit("/", 1)[-1]
                v = v.replace(p, name).replace(p.replace("\\", "/"), name)
            return diagnostics.redact(v)
        if isinstance(v, dict):
            return {str(k): clean(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [clean(x) for x in v]
        return v if isinstance(v, (int, float, bool)) or v is None else clean(str(v))

    return clean(value)


def _sources(spec, findings, job_id):
    text = chatsources.for_job(spec, findings, job_id)
    return _FULL_TEXT_RE.sub("The rest was not sent, so say the answer may lie past this "
                             "point.", text)


def bundle_from_desktop(record, store):
    """What is sent for one of the desktop's stored jobs, or None if it cannot be read."""
    try:
        spec = jobstore.spec_from_dict(record.get("spec") or {})
    except (ValueError, TypeError, KeyError):
        return None
    job = J.Job(0, spec, queue.Queue())
    jobstore.apply_record(job, record)
    job.status = record.get("status") or J.STOPPED
    lines = store.read_log(job.job_id, MAX_LOG_LINES)
    job._log = collections.deque(lines)                       # noqa: SLF001
    info = job.chat_details()
    info.pop("output", None)
    return scrub({
        "job_id": job.job_id, "label": spec.label,
        "kind": getattr(spec, "kind", "pr"), "status": job.status,
        "verdict": job.verdict_raw, "verdict_key": job.verdict_key, "impact": job.impact,
        "branches": job.branches, "author": job.author,
        "created": job.created, "finished": job.finished,
        "info": info, "data": job.data, "log": [[t, tag] for t, tag in lines],
        "sources": _sources(spec, info.get("findings"), job.job_id),
    }, list(_strings(record.get("spec"))) + list(_strings(record.get("data"))))


def bundle_from_cli(record):
    """The same for a command-line job's record."""
    import prism_cli  # noqa: PLC0415 - large, and only needed to answer for a CLI job
    try:
        spec = cli_jobs.spec_from_dict(record.get("spec"))
    except ValueError:
        return None
    log = (cli_jobs.read_log(record.get("id"), tail=MAX_LOG_LINES) or "").splitlines()
    info = prism_cli.record_details(record, log_text="")
    info.pop("output", None)
    job_id = cli_jobs.job_id_of(record)
    return scrub({
        "job_id": job_id, "label": cli_jobs.label(record),
        "kind": getattr(spec, "kind", "pr"), "status": cli_jobs.status_of(record),
        "verdict": info.get("verdict") or "", "verdict_key": "",
        "impact": record.get("impact") or "", "branches": record.get("branches") or "",
        "author": record.get("author") or "", "created": record.get("started"),
        "finished": record.get("finished"), "info": info,
        "data": {"findings": record.get("findings") or []},
        "log": [[t, None] for t in log],
        "sources": _sources(spec, info.get("findings"), job_id),
    }, list(_strings(record.get("spec"))) + [record.get("cwd")])


class Jobs:
    """The jobs on this machine, as the mailbox sees them (desktop and command line)."""

    def __init__(self, store=None):
        self.store = store or jobstore.JobStore()

    def finder(self):
        """A function job_id -> builder of its bundle, or None when it is not here."""
        desktop = set(self.store.ids())
        cli = {}
        try:
            for r in cli_jobs.list_jobs():
                cli.setdefault(cli_jobs.job_id_of(r), r)
        except Exception:  # noqa: BLE001 - desktop jobs can still be answered
            pass

        def find(job_id):
            if job_id in desktop:
                record = self.store.load(job_id)
                if record:
                    return lambda: bundle_from_desktop(record, self.store)
            if job_id in cli:
                return lambda: bundle_from_cli(cli[job_id])
            return None
        return find


# ---- what arrives ----------------------------------------------------------------------
def clean_bundle(raw):
    """A received bundle with every field the type the UI and the chat expect."""
    raw = raw if isinstance(raw, dict) else {}

    def text(v, limit=2000):
        return v[:limit] if isinstance(v, str) else ""

    def dicts(v):
        return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []

    def findings(v):
        return [dict(f, traceability=f.get("traceability")
                     if isinstance(f.get("traceability"), dict) else {}) for f in dicts(v)]

    info = raw.get("info") if isinstance(raw.get("info"), dict) else {}
    info = {k: v for k, v in info.items()
            if isinstance(v, (str, int, float, bool, list, dict)) or v is None}
    info["stages"] = info.get("stages") if isinstance(info.get("stages"), dict) else {}
    info["documents"] = dicts(info.get("documents"))
    info["findings"] = (findings(info.get("findings"))
                        if isinstance(info.get("findings"), list) else None)
    data = raw.get("data") if isinstance(raw.get("data"), dict) else {}
    data = dict(data, findings=findings(data.get("findings")),
                statuses=dicts(data.get("statuses")))
    log = [[str(x[0]), x[1] if isinstance(x[1], str) else None]
           for x in raw.get("log") or [] if isinstance(x, list) and len(x) == 2] \
        if isinstance(raw.get("log"), list) else []
    info["output"] = [t for t, tag in log if tag != "tool"]
    out = {k: text(raw.get(k)) for k in ("label", "status", "verdict", "verdict_key",
                                         "impact", "branches", "author")}
    out.update(kind="docs" if raw.get("kind") == "docs" else "pr", info=info, data=data,
               log=log[-MAX_LOG_LINES:], sources=text(raw.get("sources"), 200_000),
               created=raw.get("created") if isinstance(raw.get("created"),
                                                        (int, float)) else None,
               finished=raw.get("finished") if isinstance(raw.get("finished"),
                                                          (int, float)) else None)
    return out


# ---- the mailbox -----------------------------------------------------------------------
class Mailbox:
    """Asks for jobs, collects the answers, and answers other people's requests.

    UI thread: ready, request(), remove(), events, store. Everything that calls AWS
    runs in tick(), on one background thread (tests call tick() themselves).

    events: ("received", job_id), ("failed", job_id), ("expired", job_id),
            ("shared", job_id, who)
    """

    def __init__(self, s3=None, store=None, jobs=None, settings=None, key=None,
                 root=None, clock=time.time, identity=None):
        self.s3 = s3 or S3Cli()
        self.root = Path(root or config.CONFIG_DIR)
        self.store = store or RequestedStore(self.root / "requested")
        self.jobs = jobs or Jobs()
        self.clock = clock
        self._settings = settings or (lambda: (config.get_queue(), config.get_job_mailbox()))
        self._key = key or RQ.get_key
        self._identity = identity or (lambda q: RQ.reviewer_identity(q))
        self.events = queue.Queue()
        self.error = ""
        self._ops = queue.Queue()          # ("send" | "withdraw", job_id)
        self._answer_at = self._collect_at = 0.0
        self._skip = set()                 # (key, etag) of requests already dealt with
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._thread = None
        self._id = None

    # ----- UI thread -----
    def _config(self):
        """(queue settings, key, location) when the feature can be used, else None."""
        if os.environ.get(ENV_SWITCH, "1").strip() == "0":
            return None
        queue_settings, mailbox = self._settings()
        if not mailbox.get("enabled"):
            return None
        where = location(queue_settings, mailbox)
        key = self._key()
        if where is None or RQ.key_problem(key):
            return None
        return queue_settings, key, where

    @property
    def ready(self):
        return self._config() is not None

    @property
    def machine_id(self):
        """This machine's address for answers: random, kept in ~/.prism."""
        if self._id is None:
            path = self.root / "mailbox-id"
            try:
                value = path.read_text(encoding="utf-8").strip()
            except OSError:
                value = ""
            if not _RID_RE.fullmatch(value):
                value = secrets.token_hex(8)
                try:
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(value, encoding="utf-8")
                except OSError:
                    pass
            self._id = value
        return self._id

    def request(self, job_id):
        """Ask the team for a job. Returns its record at once; the sending happens on
        the mailbox thread. An answer already held stays until a newer one arrives."""
        if not jobid.valid(job_id) or not self.ready:
            return None
        now = self.clock()
        record = self.store.get(job_id) or {"job_id": job_id, "chat": []}
        record.update(status=WAITING, requested_at=now, expires_at=now + TTL,
                      request_id=secrets.token_hex(8), problem="")
        self.store.save(record)
        self._ops.put(("send", job_id))
        self._wake.set()
        return record

    def remove(self, job_id):
        record = self.store.get(job_id)
        self.store.remove(job_id)
        if record and record.get("status") == WAITING:
            self._ops.put(("withdraw", job_id))
            self._wake.set()

    # ----- the thread -----
    def start(self):
        now = self.clock()
        self._answer_at = self._collect_at = now + FIRST_DELAY
        self._thread = threading.Thread(target=self._loop, name="prism-job-mailbox",
                                        daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(1)

    def _loop(self):
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception as e:  # noqa: BLE001 - the thread must outlive any one error
                self.error = str(e)[:300]
            self._wake.wait(1)
            self._wake.clear()

    def _due(self):
        """Whether this round has anything to do - so an idle second reads no files."""
        now = self.clock()
        if not self._ops.empty() or now >= self._answer_at:
            return True
        return now >= self._collect_at and any(
            r.get("status") == WAITING for r in self.store.records())

    def tick(self):
        """One round of whatever is due."""
        if not self._due():
            return
        cfg = self._config()
        if cfg is None:
            self._answer_at = self.clock() + ANSWER_EVERY
            return
        queue_settings, key, where = cfg
        while not self._ops.empty():
            op, job_id = self._ops.get_nowait()
            if op == "send":
                self._send(job_id, queue_settings, key, where)
            else:
                self._quietly(self.s3.delete, where, self._request_key(job_id))
        now = self.clock()
        waiting = [r for r in self.store.records() if r.get("status") == WAITING]
        for r in waiting:
            if now >= float(r.get("expires_at") or 0):
                self.store.update(r["job_id"], status=EXPIRED)
                self._quietly(self.s3.delete, where, self._request_key(r["job_id"]))
                self.events.put(("expired", r["job_id"]))
        waiting = [r for r in waiting if now < float(r.get("expires_at") or 0)]
        if waiting and now >= self._collect_at:
            fresh = any(now - float(r.get("requested_at") or 0) < FAST_FOR for r in waiting)
            self._collect_at = now + (COLLECT_FAST if fresh else COLLECT_SLOW)
            try:
                self._collect(key, where)
                self.error = ""
            except Exception as e:  # noqa: BLE001
                self.error = str(e)[:300]
                self._collect_at = now + COLLECT_SLOW
        if now >= self._answer_at:
            self._answer_at = now + ANSWER_EVERY
            try:
                self._answer(queue_settings, key, where)
                self.error = ""
            except Exception as e:  # noqa: BLE001
                self.error = str(e)[:300]
                self._answer_at = now + ERROR_BACKOFF

    def _quietly(self, call, *args):
        """A clean-up call: the bucket's expiry covers one that fails."""
        try:
            call(*args)
        except Exception:  # noqa: BLE001
            pass

    def _request_key(self, job_id):
        return f"requests/{job_id}/{self.machine_id}.json"

    # ----- asking -----
    def _send(self, job_id, queue_settings, key, where):
        r = self.store.get(job_id)
        if r is None or r.get("status") != WAITING:
            return
        name, _contact, machine = self._identity(queue_settings)
        body = seal(key, KIND_REQUEST, {
            "job_id": job_id, "requester": self.machine_id, "request_id": r["request_id"],
            "name": name, "machine": machine, "expires_at": int(r["expires_at"])})
        try:
            self.s3.put(where, self._request_key(job_id), body.encode("utf-8"))
        except Exception as e:  # noqa: BLE001
            self.store.update(job_id, status=FAILED,
                              problem=diagnostics.redact(str(e))[:300])
            self.events.put(("failed", job_id))
            return
        self._collect_at = self.clock() + COLLECT_FAST

    def _collect(self, key, where):
        prefix = f"responses/{self.machine_id}/"
        for name, _etag, size in self.s3.list(where, prefix):
            job_id = name[len(prefix):].split(".", 1)[0]
            record = self.store.get(job_id) if jobid.valid(job_id) else None
            if record is None or record.get("status") != WAITING or size > MAX_PACKED_BYTES:
                self._quietly(self.s3.delete, where, name)     # nobody is waiting for it
                continue
            try:
                payload = unseal(key, KIND_ANSWER, unpack(self.s3.get(where, name)))
                if (payload.get("request_id") != record.get("request_id")
                        or payload.get("job_id") != job_id):
                    raise ValueError("it answers a different request")
            except (ValueError, OSError, EOFError):
                self._quietly(self.s3.delete, where, name)
                continue
            saved = self.store.update(
                job_id, status=RECEIVED, received_at=self.clock(), seen=False,
                sender=str(payload.get("name") or "a teammate")[:80],
                machine=str(payload.get("machine") or "")[:80],
                bundle=clean_bundle(payload.get("bundle")))
            self._quietly(self.s3.delete, where, name)
            self._quietly(self.s3.delete, where, self._request_key(job_id))
            if saved:
                self.events.put(("received", job_id))

    # ----- answering -----
    def _answer(self, queue_settings, key, where):
        listed = self.s3.list(where, "requests/")
        self._skip &= {(name, etag) for name, etag, _size in listed}
        find = None
        for name, etag, size in listed:
            m = _REQUEST_KEY_RE.fullmatch(name)
            if (not m or m.group(2) == self.machine_id or size > MAX_REQUEST_BYTES
                    or (name, etag) in self._skip):
                continue
            job_id, requester = m.group(1), m.group(2)
            find = find or self.jobs.finder()
            build = find(job_id)
            if build is None:
                continue                  # not ours; looked at again in case it appears
            try:
                asked = unseal(key, KIND_REQUEST, self.s3.get(where, name).decode("utf-8"))
                if (asked.get("job_id") != job_id or asked.get("requester") != requester
                        or self.clock() >= float(asked.get("expires_at") or 0)):
                    raise ValueError("stale or mislabelled request")
                bundle = build()
                if bundle is None:
                    raise ValueError("the job could not be read")
            except (ValueError, TypeError, UnicodeError):
                self._skip.add((name, etag))
                continue
            who, _contact, machine = self._identity(queue_settings)
            packed = pack(seal(key, KIND_ANSWER, {
                "job_id": job_id, "request_id": asked.get("request_id"),
                "name": who, "machine": machine, "bundle": bundle}))
            if len(packed) > MAX_PACKED_BYTES:
                self._skip.add((name, etag))
                continue
            self.s3.put(where, f"responses/{requester}/{job_id}.json.gz", packed)
            self._skip.add((name, etag))
            self._quietly(self.s3.delete, where, name)
            self.events.put(("shared", job_id, str(asked.get("name") or "A teammate")[:80]))
