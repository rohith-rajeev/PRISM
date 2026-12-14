"""Projects: the level above jobs.

A project is a folder holding a repository (a mono-repo) or several (a backend and a
frontend clone side by side), the project instruction files every review in it
enforces (projectrules.py), and the defaults its New-job forms start with. Jobs belong
to a project: the jobs list shows one project's pull-request and document reviews at a
time.

    ~/.prism/projects.json   {"projects": [{id, name, folder, layout, repos,
                                             instruction_files, defaults, created}],
                              "last": "<id of the project last shown>"}

`instruction_files` are paths relative to the project folder ("api/AGENTS.md",
"web/docs/CODING_GUIDELINES.md"); a name or pattern with no folder ("CLAUDE.md",
"*guidelines*.md") applies in every repository. A job takes a snapshot of them when it
is created (jobs.JobSpec.instruction_files), so editing a project never reaches into a
job already running; a Retry takes the project's current list.

A job with no project - every job from before projects existed, and one started while
there was none - belongs to the FIRST project created. Nothing has to be rewritten for
that: `owner_of` resolves it the same way every time, and a job whose project was
deleted falls back the same way, so no job is ever left without one.

Stdlib only and free of Tkinter, so it is tested headlessly.
"""
import json
import os
import re
import secrets
import time
from pathlib import Path

import config
import projectrules

LAYOUT_SINGLE, LAYOUT_MULTI = "single", "multi"
ROLE_BE, ROLE_FE, ROLE_REPO = "BE", "FE", "repo"

# What a project can set for its jobs; every key optional ("" / None = not set, the
# form's own default applies). Pull request and document review alike.
DEFAULT_KEYS = {
    # pull requests
    "model": str, "region": str, "custom_instructions": str,
    "do_review": bool, "do_update_desc": bool, "do_sync": bool, "do_merge": bool,
    "dry_run": bool,
    # document reviews
    "doc_model": str, "doc_persona": str, "doc_scrutiny": str, "doc_requirements": str,
    "doc_custom_instructions": str, "doc_commit": bool, "doc_push": bool,
    "doc_dry_run": bool,
}
MAX_NAME = 60
MAX_FILES = 60

_BE_RE = re.compile(r"(^|[-_.])be([-_.]|$)|backend", re.IGNORECASE)
_FE_RE = re.compile(r"(^|[-_.])fe([-_.]|$)|frontend", re.IGNORECASE)


def path():
    """Where projects are kept: beside config.json (moved with it in tests)."""
    return Path(config.CONFIG_PATH).parent / "projects.json"


# ---- reading and writing -----------------------------------------------------------
def _clean_repo(r):
    if not isinstance(r, dict) or not str(r.get("path") or "").strip():
        return None
    role = r.get("role") if r.get("role") in (ROLE_BE, ROLE_FE, ROLE_REPO) else ROLE_REPO
    p = str(r["path"]).strip()
    return {"name": str(r.get("name") or Path(p).name), "path": p, "role": role}


def _clean_defaults(d):
    out = {}
    for key, kind in DEFAULT_KEYS.items():
        v = (d or {}).get(key) if isinstance(d, dict) else None
        if kind is bool and isinstance(v, bool):
            out[key] = v
        elif kind is str and isinstance(v, str) and v.strip():
            out[key] = v.strip()
    return out


def clean(p):
    """A project with every key present and of the right type, or None if unusable."""
    if not isinstance(p, dict) or not str(p.get("id") or "").strip():
        return None
    folder = str(p.get("folder") or "").strip()
    name = " ".join(str(p.get("name") or "").split())[:MAX_NAME] or (
        Path(folder).name if folder else "Project")
    files = p.get("instruction_files")
    files = [f for f in (files if isinstance(files, list) else [])
             if isinstance(f, str) and f.strip()]
    return {
        "id": str(p["id"]), "name": name, "folder": folder,
        "layout": p.get("layout") if p.get("layout") in (LAYOUT_SINGLE, LAYOUT_MULTI)
        else LAYOUT_SINGLE,
        "repos": [r for r in (_clean_repo(x) for x in p.get("repos") or []) if r],
        "instruction_files": clean_files(files),
        "defaults": _clean_defaults(p.get("defaults")),
        "created": float(p.get("created") or 0) if isinstance(p.get("created"), (int, float))
        else 0.0,
    }


def clean_files(entries):
    """Instruction-file entries as saved: forward slashes, no leading "./" or "/", never
    climbing out of the folder, no duplicates."""
    out, seen = [], set()
    for raw in entries or []:
        if not isinstance(raw, str):
            continue
        e = raw.strip().replace("\\", "/")
        while e.startswith("./"):
            e = e[2:]
        e = re.sub(r"/+", "/", e).lstrip("/")
        if not e or len(e) > 300 or ".." in e.split("/") or any(ord(c) < 32 for c in e):
            continue
        if e.lower() not in seen:
            seen.add(e.lower())
            out.append(e)
    return out[:MAX_FILES]


def _read():
    try:
        data = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write(data):
    target = path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".projects.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(target))


def load_all():
    """Every project, oldest first (the first one is where project-less jobs belong)."""
    out = [p for p in (clean(x) for x in _read().get("projects") or []) if p]
    return sorted(out, key=lambda p: p["created"])


def get(project_id):
    return next((p for p in load_all() if p["id"] == project_id), None) if project_id else None


def first():
    """The first project created, or None."""
    every = load_all()
    return every[0] if every else None


def new_id():
    return secrets.token_hex(5)


def save(project):
    """Add or replace a project (matched by id). Returns the cleaned project saved."""
    p = dict(project)
    p.setdefault("id", new_id())
    if not p.get("created"):
        p["created"] = time.time()
    p = clean(p)
    if p is None:
        raise ValueError("A project needs an id.")
    data = _read()
    rest = [x for x in data.get("projects") or [] if isinstance(x, dict)
            and x.get("id") != p["id"]]
    data["projects"] = rest + [p]
    _write(data)
    return p


def delete(project_id):
    """Remove a project. Its jobs are kept: they fall to the first project left."""
    data = _read()
    data["projects"] = [x for x in data.get("projects") or [] if isinstance(x, dict)
                        and x.get("id") != project_id]
    if data.get("last") == project_id:
        data.pop("last", None)
    _write(data)


def last_shown():
    """The project the jobs list showed last, else the first; None with no projects."""
    every = load_all()
    want = _read().get("last")
    return next((p for p in every if p["id"] == want), every[0] if every else None)


def set_last_shown(project_id):
    data = _read()
    data["last"] = project_id
    _write(data)


# ---- which project a job belongs to -----------------------------------------------
def _resolved(p):
    try:
        return str(Path(p).expanduser().resolve())
    except (OSError, RuntimeError, ValueError):
        return str(p)


def repo_paths(spec):
    """The clones a job works in."""
    targets = getattr(spec, "targets", None)
    if targets:
        return [t.local_repo for t in targets if getattr(t, "local_repo", "")]
    return [x for x in (getattr(spec, "local_repo", None),) if x]


def for_repo(repo_path, projects=None):
    """The project a clone belongs to: one of its repositories, else the one whose folder
    holds it; None when no project knows it."""
    if not repo_path:
        return None
    want = _resolved(repo_path)
    every = load_all() if projects is None else projects
    for p in every:
        if any(_resolved(r["path"]) == want for r in p["repos"]):
            return p
    for p in every:
        folder = _resolved(p["folder"]) if p["folder"] else ""
        if folder and (want == folder or want.startswith(folder.rstrip(os.sep) + os.sep)):
            return p
    return None


def owner_of(spec, projects=None):
    """The project a job belongs to: the one it names, if it still exists; else the
    first project created (jobs from before projects, or of a deleted project)."""
    every = load_all() if projects is None else projects
    if not every:
        return None
    pid = getattr(spec, "project_id", "") or ""
    return next((p for p in every if p["id"] == pid), every[0])


def assign(spec, projects=None):
    """The project a new job with no project of its own goes to: the one whose
    repositories it works in, else the first. None with no projects."""
    every = load_all() if projects is None else projects
    for repo in repo_paths(spec):
        hit = for_repo(repo, every)
        if hit is not None:
            return hit
    return every[0] if every else None


def binding(spec, projects=None, new=True):
    """(project id, its instruction files) for a job, or None with no projects.

    A `new` job with no project of its own goes to the project its repositories are in,
    else the first (assign). An existing one (a Retry) stays where the jobs list shows it
    (owner_of): a job from before projects is the first project's."""
    every = load_all() if projects is None else projects
    if not every:
        return None
    pid = getattr(spec, "project_id", "") or ""
    p = next((x for x in every if x["id"] == pid), None) or (
        assign(spec, every) if new else owner_of(spec, every))
    return p["id"], tuple(p["instruction_files"])


# ---- detecting a project's layout and instruction files ----------------------------
def _git_clones(folder):
    """[(name, path)] - the folder itself when it is a clone, and the clones directly in
    it, sorted by name. Never raises."""
    out = []
    try:
        base = Path(folder)
        if (base / ".git").exists():
            out.append((base.name, str(base)))
        for child in sorted(base.iterdir(), key=lambda c: c.name.lower()):
            if child.is_dir() and (child / ".git").exists():
                out.append((child.name, str(child)))
    except OSError:
        pass
    return out


def guess_role(name):
    """"BE" / "FE" from a clone's folder name (-be, backend, -fe, frontend), else ""."""
    be, fe = bool(_BE_RE.search(name or "")), bool(_FE_RE.search(name or ""))
    return "BE" if be and not fe else "FE" if fe and not be else ""


def detect(folder):
    """What a project folder holds: {"layout", "repos", "instruction_files", "problem"}.

    A folder that is a clone, or holds only one, is a mono-repo (one repository); two or
    more clones side by side are a multi-repo project, with backend and frontend guessed
    from folder names (-be/-fe, backend/frontend) - the person confirms. Instruction
    files are every file in its repositories that looks like one (AGENTS.md, CLAUDE.md,
    PROJECT.md, coding guidelines, conventions, Cursor or Copilot rules, ...), relative
    to the project folder."""
    out = {"layout": LAYOUT_SINGLE, "repos": [], "instruction_files": [], "problem": ""}
    if not folder or not Path(folder).is_dir():
        out["problem"] = "Pick the folder that holds the repository or repositories."
        return out
    base = Path(folder)
    found = _git_clones(folder)
    subs = [(n, p) for n, p in found if _resolved(p) != _resolved(base)]
    if (base / ".git").exists() or len(subs) <= 1:
        clones = found[:1] if (base / ".git").exists() else subs
        out["repos"] = [{"name": n, "path": p, "role": ROLE_REPO} for n, p in clones]
    else:
        out["layout"] = LAYOUT_MULTI
        names = [n for n, _ in subs]
        be = next((n for n in names if guess_role(n) == "BE"), "")
        fe = next((n for n in names if guess_role(n) == "FE"), "")
        if be and not fe and len(names) == 2:
            fe = next(n for n in names if n != be)
        if fe and not be and len(names) == 2:
            be = next(n for n in names if n != fe)
        for n, p in subs:
            role = ROLE_BE if n == be else ROLE_FE if n == fe else ROLE_REPO
            out["repos"].append({"name": n, "path": p, "role": role})
    if not out["repos"]:
        out["problem"] = "No git clone in that folder."
    out["instruction_files"] = find_instruction_files(folder, out["repos"])
    return out


def find_instruction_files(folder, repos):
    """Instruction-looking files in `repos`, relative to the project folder."""
    files = []
    base = _resolved(folder)
    for r in repos or []:
        for rel in projectrules.find_in_dir(r["path"], test=projectrules.is_instruction_file):
            full = Path(r["path"]) / rel
            try:
                files.append(Path(_resolved(full)).relative_to(base).as_posix())
            except ValueError:
                files.append(rel)
    return clean_files(files)


def role_repo(project, role):
    """The project's repository for "BE" / "FE" (multi-repo) or its one repository."""
    repos = (project or {}).get("repos") or []
    if (project or {}).get("layout") != LAYOUT_MULTI:
        return repos[0] if repos else None
    return next((r for r in repos if r["role"] == role), None)


def summary(project):
    """One line about a project for its row: layout and repositories."""
    repos = project.get("repos") or []
    if project.get("layout") == LAYOUT_MULTI:
        named = [f"{'Backend' if r['role'] == ROLE_BE else 'Frontend' if r['role'] == ROLE_FE else 'Repo'}"
                 f" {r['name']}" for r in repos]
        return "Multi-repo · " + (", ".join(named) or "no clones")
    return "Mono-repo · " + (repos[0]["name"] if repos else "no clone")
