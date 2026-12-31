"""Small persistent app-level settings - the person's name and the Google Chat
webhook URLs. One JSON file, stdlib only.

Deliberately separate from a Job: a Job snapshots its settings once, at
creation, and never changes again once running, but this is the opposite -
a machine-wide setting the user configures once and expects every future
job to just pick up, including ones from a session that hasn't started yet.
"""
import getpass
import json
import re
from pathlib import Path

CONFIG_DIR = Path.home() / ".prism"
CONFIG_PATH = CONFIG_DIR / "config.json"


def load():
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save(cfg):
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def get_webhook_url():
    return (load().get("google_chat_webhook_url") or "").strip()


def set_webhook_url(url):
    cfg = load()
    cfg["google_chat_webhook_url"] = (url or "").strip()
    save(cfg)


# The webhook for document-review alerts is separate from the one above: a team
# usually wants pull-request outcomes and document reviews in different spaces.
# Empty means "no alerts" - nothing else changes.
def get_docs_webhook_url():
    return (load().get("google_chat_docs_webhook_url") or "").strip()


def set_docs_webhook_url(url):
    cfg = load()
    cfg["google_chat_docs_webhook_url"] = (url or "").strip()
    save(cfg)


# ---- who is reviewing ----------------------------------------------------------
# One machine-wide name, asked for the first time PRISM starts and kept in this
# file from then on - an upgrade never touches ~/.prism, so it survives every
# release. It labels the window and is written onto what a review produces (the
# PR description, the Chat cards, the comments in a reviewed document), so a
# review can always be traced to the person who ran it.
MAX_USERNAME = 60
# Anything that could break out of the places the name is written: markup (it ends
# up inside an HTML comment in a document and Markdown in a PR description) and
# control characters (a newline would start a new line of the description).
_USERNAME_STRIP = re.compile(r"[<>`\x00-\x1f\x7f]")


def clean_username(text):
    """The name as it will be stored and shown: one line, no markup, bounded."""
    text = _USERNAME_STRIP.sub(" ", text if isinstance(text, str) else "")
    return " ".join(text.split())[:MAX_USERNAME].strip()


def get_username():
    """The saved name, or "" when the person has not given one yet."""
    value = load().get("username")
    return clean_username(value) if isinstance(value, str) else ""


def set_username(name):
    cfg = load()
    cfg["username"] = clean_username(name)
    save(cfg)


def system_username():
    """The operating-system login, as a suggestion. "" when it cannot be read."""
    try:
        return clean_username(getpass.getuser())
    except Exception:  # noqa: BLE001 - no login name is a normal state in a container
        return ""


def effective_username():
    """The name to put on a review: the saved one, else the machine login.

    A run that starts before anyone has answered the first-start question (a
    command-line job over ssh, say) is still attributed to somebody rather than
    to no one. The desktop app asks on first start, so there it is always saved.
    """
    return get_username() or system_username()


# ---- the owner of a document review request -------------------------------------
# The person who answers a document review (not the person who ran it) is typed on
# every request and never remembered: a name carried over from the last review is how
# a review ends up under the wrong owner. A "last_doc_owner" left in the file by
# v7.0 or v7.1 is simply never read.


# ---- protected branches ----------------------------------------------------------
# PRISM never merges into main or master without a person approving it (see
# orchestrator.protected_branch). These are the team's other branches that get the same
# rule - staging, release/*, ... - set in Settings. Adding only: main and master always stay.
ALWAYS_PROTECTED = ("main", "master")


def get_protected_branches():
    """Branch names or globs (case-insensitive) protected on top of main and master."""
    raw = load().get("protected_branches")
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for p in raw:
        p = p.strip() if isinstance(p, str) else ""
        if p and p.lower() not in ALWAYS_PROTECTED and p.lower() not in (o.lower() for o in out):
            out.append(p)
    return out


def parse_branch_list(text):
    """"staging, release/*  uat" -> ["staging", "release/*", "uat"]."""
    return [p for p in re.split(r"[,\s]+", text or "") if p]


def set_protected_branches(branches):
    """Save the extra protected branches (a list, or text separated by commas/spaces)."""
    if isinstance(branches, str):
        branches = parse_branch_list(branches)
    cfg = load()
    cfg["protected_branches"] = [b.strip() for b in branches if isinstance(b, str) and b.strip()]
    save(cfg)
    return get_protected_branches()


# ---- codegen integration -------------------------------------------------------
# Optional and OFF by default: PRISM opens no port and touches nothing unless
# the person turns this on. Stored under one "codegen" key so the file stays
# readable by older PRISM versions, which ignore keys they don't know.
CODEGEN_DEFAULTS = {
    "enabled": False,
    # 0 = let the OS pick a free port; it is published in the discovery file,
    # so nothing needs to know it in advance.
    "port": 0,
    # Ceiling on review rounds for one PR, so a PRISM <-> codegen disagreement can
    # never loop forever (and burn tokens) without a human looking at it.
    "max_iterations": 5,
    # Whether PRISM may merge an approved PR it was handed by codegen. Off means
    # "review only": codegen is told the PR is approved and a human merges.
    "auto_merge": True,
}


def get_codegen():
    """The codegen settings with defaults filled in and values coerced to safe types."""
    raw = load().get("codegen")
    raw = raw if isinstance(raw, dict) else {}
    out = dict(CODEGEN_DEFAULTS)
    out["enabled"] = raw.get("enabled") is True
    out["auto_merge"] = raw.get("auto_merge") is not False
    for key in ("port", "max_iterations"):
        try:
            out[key] = int(raw.get(key, CODEGEN_DEFAULTS[key]))
        except (TypeError, ValueError):
            out[key] = CODEGEN_DEFAULTS[key]
    if not 0 <= out["port"] <= 65535:
        out["port"] = CODEGEN_DEFAULTS["port"]
    out["max_iterations"] = max(1, min(out["max_iterations"], 50))
    return out


def set_codegen(**changes):
    """Merge `changes` into the saved codegen settings (unknown keys are ignored)."""
    cfg = load()
    current = cfg.get("codegen") if isinstance(cfg.get("codegen"), dict) else {}
    current = dict(current)
    current.update({k: v for k, v in changes.items() if k in CODEGEN_DEFAULTS})
    cfg["codegen"] = current
    save(cfg)


# ---- job requests (jobmailbox.py) ---------------------------------------------------
# Fetching a teammate's job by its ID, and answering such requests. On by default, but
# nothing happens without a review-queue ARN and signing key. "bucket" overrides the
# name worked out from that ARN.
def get_job_mailbox():
    raw = load().get("job_mailbox")
    raw = raw if isinstance(raw, dict) else {}
    bucket = raw.get("bucket")
    return {"enabled": raw.get("enabled") is not False,
            "bucket": bucket.strip() if isinstance(bucket, str) else ""}


def set_job_mailbox(**changes):
    """Merge `changes` into the saved job-request settings (unknown keys are ignored)."""
    cfg = load()
    current = cfg.get("job_mailbox") if isinstance(cfg.get("job_mailbox"), dict) else {}
    current = dict(current)
    current.update({k: v for k, v in changes.items() if k in ("enabled", "bucket")})
    cfg["job_mailbox"] = current
    save(cfg)


# ---- desktop notifications and their tones (Settings → Notifications) -----------------
# Two events have a tone of their own (tones.py): a review request picked up (from the
# review queue or a command-line job) and a job that needs the person's input. "enabled"
# off silences PRISM on the desktop altogether: no notification and no tone.
NOTIFY_DEFAULTS = {"enabled": True, "picked_up_tone": "prism", "input_tone": "beacon",
                   "received_tone": "lumen"}


def get_notifications():
    """The notification settings, defaults filled in; an unknown tone is the default."""
    import tones
    raw = load().get("notifications")
    raw = raw if isinstance(raw, dict) else {}
    return {"enabled": raw.get("enabled") is not False,
            "picked_up_tone": tones.normalise(raw.get("picked_up_tone"),
                                              NOTIFY_DEFAULTS["picked_up_tone"]),
            "input_tone": tones.normalise(raw.get("input_tone"),
                                          NOTIFY_DEFAULTS["input_tone"]),
            "received_tone": tones.normalise(raw.get("received_tone"),
                                             NOTIFY_DEFAULTS["received_tone"])}


def set_notifications(**changes):
    """Merge `changes` into the saved notification settings (unknown keys are ignored)."""
    cfg = load()
    current = cfg.get("notifications") if isinstance(cfg.get("notifications"), dict) else {}
    current = dict(current)
    current.update({k: v for k, v in changes.items() if k in NOTIFY_DEFAULTS})
    cfg["notifications"] = current
    save(cfg)


# ---- command-line defaults -----------------------------------------------------
# What `prism run <pr>` assumes when a flag is not given, so the same few
# choices are not retyped on every run (or on every machine reached over ssh).
# Stored under one "cli" key in this same file - the desktop app reads the file
# too and ignores keys it does not use. Empty text means "not set": the CLI then
# works it out from the current folder (see prism_cli.resolve_target).
# `requirements`, `persona`, `commit` and `push` are for `prism docs` (document review);
# the rest are shared by both commands (`model`, `instructions`, `dry_run`) or for `prism run`.
CLI_TEXT_KEYS = ("project_dir", "repo", "region", "model", "instructions", "requirements",
                 "persona", "scrutiny")
CLI_FLAG_KEYS = ("review", "describe", "merge", "sync", "dry_run", "commit", "push")
CLI_DEFAULTS = dict({k: "" for k in CLI_TEXT_KEYS},
                    review=True, describe=True, merge=True, sync=True, dry_run=False,
                    commit=True, push=True)


def get_cli():
    """The CLI defaults with every key present and coerced to a safe type."""
    raw = load().get("cli")
    raw = raw if isinstance(raw, dict) else {}
    out = dict(CLI_DEFAULTS)
    for key in CLI_TEXT_KEYS:
        value = raw.get(key)
        out[key] = value.strip() if isinstance(value, str) else ""
    for key in CLI_FLAG_KEYS:
        value = raw.get(key)
        out[key] = value if isinstance(value, bool) else CLI_DEFAULTS[key]
    return out


def set_cli(**changes):
    """Merge `changes` into the saved CLI defaults; unknown keys are ignored."""
    cfg = load()
    current = cfg.get("cli") if isinstance(cfg.get("cli"), dict) else {}
    current = dict(current)
    current.update({k: v for k, v in changes.items() if k in CLI_DEFAULTS})
    cfg["cli"] = current
    save(cfg)


def unset_cli(*keys):
    cfg = load()
    current = cfg.get("cli") if isinstance(cfg.get("cli"), dict) else {}
    cfg["cli"] = {k: v for k, v in current.items() if k not in keys}
    save(cfg)


# ---- desktop defaults ------------------------------------------------------------
# What the desktop's New-job forms start with, under one "gui" key (the CLI has its
# own under "cli", queue jobs under "queue"). `model` is "provider/model"; "" leaves
# the built-in default (DEFAULT_MODEL). Edit ~/.prism/config.json, or
# `prism config set gui.model <model>`.
GUI_DEFAULTS = {"model": ""}

# PRISM's built-in default model: pre-selected so a first-time user gets a working run
# without having to know which of the listed models to pick.
DEFAULT_MODEL = "opencode/big-pickle"


def default_model():
    """The desktop's default model, by name: `gui.model`, else DEFAULT_MODEL. Every
    desktop job with no model of its own runs on it - queue and codegen ones included -
    and the job page names it."""
    try:
        return get_gui()["model"] or DEFAULT_MODEL
    except Exception:  # noqa: BLE001 - an unreadable file must not stop a job
        return DEFAULT_MODEL


def get_gui():
    raw = load().get("gui")
    raw = raw if isinstance(raw, dict) else {}
    out = dict(GUI_DEFAULTS)
    value = raw.get("model")
    out["model"] = value.strip() if isinstance(value, str) else ""
    return out


def set_gui(**changes):
    cfg = load()
    current = cfg.get("gui") if isinstance(cfg.get("gui"), dict) else {}
    current = dict(current)
    current.update({k: v for k, v in changes.items() if k in GUI_DEFAULTS})
    cfg["gui"] = current
    save(cfg)


# The job page's cards the person has opened or closed (app.py: "model", "role",
# "verdict", "note", "facts"): {name: True (open) | False (closed)}. Only what was
# chosen is stored; a card with no entry starts as the screen's own default says.
def get_sections():
    raw = load().get("gui")
    saved = raw.get("sections") if isinstance(raw, dict) else None
    return {k: v for k, v in saved.items() if isinstance(k, str) and isinstance(v, bool)} \
        if isinstance(saved, dict) else {}


def set_section(name, is_open):
    """Remember that the job page's card `name` is open or closed. Best-effort."""
    try:
        if get_sections().get(name) is is_open:
            return
        cfg = load()
        gui = dict(cfg.get("gui")) if isinstance(cfg.get("gui"), dict) else {}
        sections = dict(gui.get("sections")) if isinstance(gui.get("sections"), dict) else {}
        sections[str(name)] = bool(is_open)
        gui["sections"] = sections
        cfg["gui"] = gui
        save(cfg)
    except Exception:  # noqa: BLE001 - a layout preference is never worth a failure
        pass


def get_last_folder():
    """The working folder last chosen on a New-job form, if it is still a folder, else "".

    Remembered so the forms start where the person was working after a restart. It is
    only ever a folder they picked or reviewed in themselves, never one PRISM found."""
    raw = load().get("gui")
    value = raw.get("project_dir") if isinstance(raw, dict) else ""
    try:
        return value if isinstance(value, str) and value and Path(value).is_dir() else ""
    except OSError:
        return ""


def set_last_folder(folder):
    """Remember `folder` as the working folder to start from next time. Best-effort."""
    folder = (folder or "").strip()
    try:
        if not folder or not Path(folder).is_dir() or folder == get_last_folder():
            return
        cfg = load()
        current = dict(cfg.get("gui")) if isinstance(cfg.get("gui"), dict) else {}
        current["project_dir"] = folder
        cfg["gui"] = current
        save(cfg)
    except Exception:  # noqa: BLE001 - a setting that cannot be saved is not worth a failure
        pass


# ---- project instruction files ------------------------------------------------------
# Which of a repository's instruction files every review honours (projectrules.py), as
# file names ("AGENTS.md" - that name in any folder), repository paths
# ("docs/standards/coding-standards.md"), folders (".cursor/rules/") or patterns
# ("*guidelines*.md"). AGENTS.md unless the person chose otherwise in Settings, or with
# `prism config set instruction_files "AGENTS.md, CLAUDE.md"`. An empty list is a
# choice too: no project instructions are enforced.
DEFAULT_INSTRUCTION_FILES = ("AGENTS.md",)
MAX_INSTRUCTION_FILES = 30


def clean_instruction_files(entries):
    """The entries kept from `entries` (a list, or text split on commas and new lines):
    trimmed, forward slashes, no leading "./" or "/", nothing that climbs out of the
    repository (".."), no duplicates (letter case ignored), at most
    MAX_INSTRUCTION_FILES."""
    if isinstance(entries, str):
        entries = re.split(r"[,\n]+", entries)
    out, seen = [], set()
    for raw in entries if isinstance(entries, (list, tuple)) else ():
        if not isinstance(raw, str):
            continue
        e = raw.strip().replace("\\", "/")
        while e.startswith("./"):
            e = e[2:]
        e = e.lstrip("/")
        if not e or len(e) > 200 or ".." in e.split("/") or any(ord(c) < 32 for c in e):
            continue
        if e.lower() not in seen:
            seen.add(e.lower())
            out.append(e)
    return out[:MAX_INSTRUCTION_FILES]


def get_instruction_files():
    """The instruction files reviews honour: the saved list, or AGENTS.md when none was
    ever saved (or the saved value is unreadable)."""
    raw = load().get("instruction_files")
    if not isinstance(raw, list):
        return list(DEFAULT_INSTRUCTION_FILES)
    return clean_instruction_files(raw)


def set_instruction_files(entries):
    """Save the list (see clean_instruction_files); None goes back to the default.
    Returns what was saved."""
    cfg = load()
    if entries is None:
        cfg.pop("instruction_files", None)
        save(cfg)
        return list(DEFAULT_INSTRUCTION_FILES)
    cfg["instruction_files"] = clean_instruction_files(entries)
    save(cfg)
    return cfg["instruction_files"]


# ---- reviews from the shared queue -----------------------------------------------
# Optional and OFF by default (see reviewqueue.py). Under one "queue" key so older
# PRISM versions, which ignore keys they don't know, read the file unchanged. The
# signing key is NOT kept here: it has its own 0600 file (reviewqueue.KEY_PATH).
QUEUE_DEFAULTS = {
    "enabled": False,
    "queue_arn": "",
    # The working folder and the clone each target ("BE", "FE") is reviewed in -
    # captured from the New-job screen, so the queue runs where the person works.
    "project_dir": "",
    "clones": {},
    # CodeCommit region for pull requests whose clone's remote does not name one.
    "region": "",
    # Whether an approved pull request from the queue may be merged. Off: a request
    # from the chat asks for a review, and a person merges.
    "auto_merge": False,
    # The model queue jobs run on ("provider/model"); "" = the desktop's default model
    # (`gui.model`, else PRISM's built-in one - see default_model).
    "model": "",
    # How deep each reviewer role looks in a queued document review ("ba=deep,qa=shallow",
    # or one level for all); "" = the `scrutiny` default of the New-job form and the CLI.
    # A request cannot choose it.
    "scrutiny": "",
    # Which kinds of request this PRISM takes: some colleagues review only pull
    # requests, some only documents, some both (the default).
    "accept_pr": True,
    "accept_doc": True,
    # Optional second queue that carries only document reviews. Empty: the one
    # queue above carries both kinds (see reviewqueue.sources).
    "doc_queue_arn": "",
    # How the person who took a request is named in the chat (on top of their name):
    # an email or handle colleagues can reach them on. "" = git's user.email.
    "contact": "",
}
QUEUE_TARGETS = ("BE", "FE")


def get_queue():
    """The queue settings with defaults filled in and values coerced to safe types."""
    raw = load().get("queue")
    raw = raw if isinstance(raw, dict) else {}
    out = dict(QUEUE_DEFAULTS)
    out["enabled"] = raw.get("enabled") is True
    out["auto_merge"] = raw.get("auto_merge") is True
    out["accept_pr"] = raw.get("accept_pr") is not False
    out["accept_doc"] = raw.get("accept_doc") is not False
    for key in ("queue_arn", "project_dir", "region", "model", "doc_queue_arn", "scrutiny"):
        value = raw.get(key)
        out[key] = value.strip() if isinstance(value, str) else ""
    out["contact"] = clean_username(raw.get("contact")) if isinstance(raw.get("contact"),
                                                                        str) else ""
    clones = raw.get("clones") if isinstance(raw.get("clones"), dict) else {}
    out["clones"] = {k: v.strip() for k, v in clones.items()
                     if k in QUEUE_TARGETS and isinstance(v, str) and v.strip()}
    return out


def set_queue(**changes):
    """Merge `changes` into the saved queue settings (unknown keys are ignored)."""
    cfg = load()
    current = cfg.get("queue") if isinstance(cfg.get("queue"), dict) else {}
    current = dict(current)
    current.update({k: v for k, v in changes.items() if k in QUEUE_DEFAULTS})
    cfg["queue"] = current
    save(cfg)
