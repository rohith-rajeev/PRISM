# PRISM

Lightweight, project-agnostic desktop UI (Python **stdlib only** - Tkinter,
no pip packages) that reviews AWS CodeCommit pull requests and GitLab merge
requests end-to-end for **any** repository, and reviews requirement and spec documents before work
starts on them (see [Document review](#document-review)).

## Jobs
Each pull request runs as its own **job**, and several run at once. PRISM opens
on a jobs list showing every job's status, verdict and impact; clicking one
opens the detailed view (progress, conversation, agent questions, Stop). Two
jobs run concurrently by default and the rest queue, starting automatically as
slots free.

Jobs are in-memory only - PRISM stays stateless, so closing the window stops
everything. Each job snapshots its settings when created, so setting up the
next one never disturbs a job already running, and the pull-request form is
pre-filled from the last job (usually only the PR id changes); the document-review form
starts each request empty except for the reviewer role, the model and the working folder.

Pull-request reviews and document reviews are listed apart, on a tab each. Every job has a **job ID** (ten hex characters, on its chat cards and its row), kept when
it is retried; type or paste one into **Search by job ID** above the list to find that
job. `prism jobs --find <job id>` does the same in a terminal.

## What it does
1. You pick the project **root folder** - that's the only required input.
   PRISM scans it for `.git` clones:
   - **Single repo** (the folder itself is a repo, or holds exactly one
     clone): the mapping step is skipped entirely; the CodeCommit repo box
     is pre-filled from the folder name (editable, since the AWS-side repo
     name can differ from the local folder name).
   - **Multi repo** (2+ clones): a Repository mapping card appears where you
     confirm which clone is **Backend** vs **Frontend** (pre-guessed from
     generic `-be`/`-fe`/`backend`/`frontend` naming - no project names are
     hardcoded), then pick the review target and PR id (and the region, when the
     clone's remote does not name it).
2. An agent is used only for genuinely specialized judgment: `pr-reviewer`
   reads the diff and commit history and reports a **Verdict** (Approve /
   Approve with comments / Request changes / Block) plus an **impact score**;
   `conflict-analyst` explains a sync conflict's hunks in plain language when
   one comes up. Everything mechanical - resolving PR context, checking
   mergeability, syncing branches, the final pre-merge re-check, the merge
   itself - is a direct CodeCommit/git call PRISM makes on its own, not an
   agent decision. Agents decide (and only where deciding needs reading code);
   PRISM performs every write behind gates in code.
3. PRISM composes the findings block itself from the review's own output -
   no agent call, so nothing here can be bounced by a rate limit or a
   provider outage - and writes it to the **PR description** (markers
   preserved, stale blocks replaced).
4. On ✅ Approve / ⚠️ Approve with comments it merges with
   **fast-forward only** (`merge-pull-request-by-fast-forward`).
5. If the PR is not fast-forward mergeable, it **syncs destination →
   source** (`git fetch + merge origin/<dest> + push`) and retries the merge.
6. 🔴 Request-changes / ⛔ Block verdicts are **never merged**.

Five checkboxes configure what a job actually does, top to bottom:
**Agentic PR review** (turn it off to just sync and merge a PR you've already
reviewed some other way - the merge step then treats that as an explicit
approval rather than a missing verdict, and PRISM's own pre-merge checks
still run), **Update PR description after review** (gated on the first -
there is nothing to describe without a review having run, so it's forced off
and greyed out while review is off), **Sync with base branch when diverged**,
**Merge PR**, and **Dry run** (skips writes and merges entirely).

The conversation pane shows the reviewer's prose in blue and the tools it runs
in grey, so you can watch it work; anything running carries a spinner so a long
step never looks like a hang. A progress bar under the **Start Prisming**
button tracks the run: the fill stops on the stage in flight, with a marker
and caption per stage. The stage set itself is dynamic per job, not just
each stage's state - a job with review off shows only Merge check/Merge, one
with auto-merge off shows only Review/Describe, and so on; a step the job's
own configuration was never going to touch does not appear on the bar at
all. The Merge caption switches to "Syncing…" when a fast-forward needs a
destination→source sync first.

**Stop** cancels at any point - it terminates the running child process and
returns to idle. Source and destination branches are resolved by PRISM
itself from the PR id, so the agent is never left guessing which one is
which; if it asks a question for some other reason, a **Reviewer needs your
input** panel appears with the question and a free-text box, and your reply
goes straight back into the same agent session. A second box lets you hand it a steering instruction of
your own at any point while a job is active - no need to wait for it to ask
first - and, once the job has finished, ask the reviewer follow-up questions
about that PR (read-only; unrelated requests are declined). A
**Custom instructions** field on the new-job screen does the same before a
review even starts.

## Document review
The second tab of the new-job screen reviews **specs and requirement
decomposition documents** before spec-driven development starts. It is an aid to
a human reviewer, never a replacement: the comments are written into the
document for a person to read, challenge and decide on.

You give it the same working folder and clone selectors as a PR review, but
instead of a PR id: the **branch** and the **document file name(s)** for the
backend, the frontend, or both (either is optional), the **reviewer role**, an
optional **requirements folder** (**Browse** to choose it, kept relative to the
repository when it is inside one), the model and optional custom instructions.
Document file names can be typed as paths from the repository root, or picked with
**Browse repository…**, which lets you select several files in the clone at once. Every
document review also names its **owner** - the person who answers it, separate from the
reviewer who ran PRISM - which is required and typed afresh for every request.

**Documents that are not on the branch.** Click **Select Files** - text, Markdown,
Word, PDF or Excel. An
uploaded file is reviewed against the selected branch's code even though it isn't
committed; its comments go into a copy next to it (`spec.prism-review.md`; a PDF gets
a Markdown sidecar and is never changed), and it reaches the branch only at a
destination path you type, with Commit on. With no repository at all, it is reviewed
against itself and the requirements, and says no codebase was available.

**PRISM decides, not the reviewer.** Any open Blocker or Major comment, or a review
cut short, is **Request changes** (work may not start). With none of those, a large
change or an impact of 7/10 or more is **Manual approval needed**: the comments are
settled and only the size of the change is in question, so you decide whether work may
start. Otherwise **Approve** (work may start; Minor comments and suggestions are still
written). Reviews written before v7.0 keep their own wording.

**Who reviews.** Pick one or more personas - all three are selected by default; each reads the document through its own lens:

| Persona | Lens |
|---|---|
| **Business Analyst** (`ba`) | Functional: do the document's functional requirements align with the requirements and with themselves, and match what the codebase actually does? |
| **Architect** (`architect`) | Technical: the codebase's existing patterns against what the document proposes. Is the proposal valid, and does it lead to security loopholes, bugs or inconsistencies with those patterns? |
| **QA** (`qa`) | Quality: will implementing this break anything, how does it affect the quality of the product, and can it be tested? |

The reviewer buttons are a multi-select: any one, two (e.g. Architect + QA) or all three.
The picked roles review side by side and their reviews are written to the document one
after another, each its own section with its own comments and decision, as if run
separately; the job's decision is the worst of them. All three is called
**Comprehensive** on the chat card, which lists each role's outcome. Change the default
with `prism config set persona ba+architect` (the `persona` key in `~/.prism/config.json`).

**Scrutiny level.** Each role has its own level - Shallow, Medium (default) or Deep - set under the role buttons (`prism docs --scrutiny deep` or `ba=deep,qa=shallow`; `prism config set scrutiny ...`). It decides how much detail is pursued, never the bar for security, scalability, stability and documented standards, which are reported at every level. Document reviews only.

**Security, stability and scalability are always checked**, whichever persona is
chosen, and the review states its conclusion on each (PRISM warns if one is
missing). Each persona's reviews are tracked separately in the document, so running
the Architect again follows up the Architect's earlier comments. To rerun a finished
review as another persona, pick it under **Reviewer role** on the job's page and press
Retry (`prism retry <id> --persona architect` in a terminal). **Retry** opens a window that sets how the job runs again: the model, the steps (review, update the PR description, sync, merge, dry run; for documents commit, push, dry run) and, for documents, the reviewer roles. Untick the review and keep Merge to merge a pull request whose findings you accept.

**Security standards, on top of every review.** Every review - pull request or document - also validates the change against **OWASP ASVS** and the **OWASP Top 10** (application code), the **CIS AWS Foundations Benchmark / AWS Foundational Security Best Practices** (infrastructure) and **NIST SSDF** (the SDLC). It is an added layer: the review itself is unchanged. The report gives one conclusion per standard - `met`, the findings that break it, or `n/a` with why - on a *Standards* line, which goes into the PR description, or into the document's Coverage. A pull-request report without it is asked for it once; a standard still left out is named in the log so you can check it yourself.

**Projects.** A project is the folder holding your repository - a mono-repo - or your repositories side by side, such as a backend and a frontend clone. Open **Projects** at the top and click **+ New project**, then pick the folder: PRISM finds the repositories in it, guesses which is the backend and which the frontend (confirm or change it), and lists the instruction files they hold - `AGENTS.md`, `CLAUDE.md`, `PROJECT.md`, coding guidelines, conventions, Cursor or Copilot rules. Untick any that are not rules for the code, or add more: a path from the project folder (`api/docs/standards.md`), a file name that applies in every repository (`CLAUDE.md`) or a pattern (`*guidelines*.md`). The project also holds the defaults its new jobs start with - for pull requests the model, region, stages and custom instructions; for documents the model, reviewer roles, scrutiny, requirements, commit and push. **Edit project** changes any of it. The jobs list shows one project's pull-request and document reviews; click **PROJECTS** above it to see every project and open another. **+ New job** starts already set up for the project showing (its folder, its backend and frontend, its defaults); change anything for that one job. Jobs from before you had projects are listed in the first project you create, and so is a job whose project you delete. A job keeps the instruction files it was created with; **Retry** takes the project's current ones. A command-line job run in one of a project's repositories enforces that project's files too.

**Your project's own instructions are enforced.** Every review reads the instruction files its project chose (above) from the selected repositories - backend, frontend or both - along with any file they point to for their rules. A job outside every project reads `AGENTS.md`, or what `prism config set instruction_files "AGENTS.md, CLAUDE.md"` says: a file name (`CLAUDE.md`) matches that file in any folder, and a path (`docs/standards/coding-standards.md`), a folder (`.cursor/rules/`) or a pattern (`*guidelines*.md`) works too. A pull request is judged against the destination branch's files; a document against the checkouts. Anything that does not follow them is flagged as a **non-compliance**, graded by its impact on the change rather than by the fact that a rule was broken: a process or hygiene rule (commit message, branch name, formatting, documentation conventions) is **Medium** on a pull request (**Minor** on a document) and never blocks approval on its own; a breach that changes behaviour or quality is **High** (**Major**); an invasive operation is **Critical** (**Blocker**). The report says which files were read and whether the change complies.

**Critical security and scalability hazards, documented or not.** Whatever the project's files say, every review also flags code or designs that are dangerous at scale or for security - for example a DynamoDB `Scan` on a request path (it reads and bills the whole table on every call), N+1 or unbounded queries, missing pagination, self-triggering Lambdas, string-built queries, missing authorization checks, disabled TLS verification or wildcard IAM - and anything of the same kind. Invasive data and infrastructure changes are in the same list: adding or changing a DynamoDB GSI or LSI, changing a table's keys, replacing a table, migrations that rewrite or lock large tables, deleting stateful resources. On a pull request a DynamoDB `Scan` or an invasive change is **Critical**, and other hazards are Critical on a runtime path (at least High elsewhere); in a document any of them is a Blocker. The one exception is the project's own word: when the repository's chosen instruction files expressly allow or require a `Scan` or an invasive change (a project that adds a GSI for each new access pattern, say), the review follows them instead of blocking blindly, and checks the change does what they ask. What one project's files allow is never carried over to another. Security hazards have no such exception.

**Requirements are optional.** With them, the review centres on whether the
decomposition satisfies the *entire* requirement and is consistent with the
codebase's patterns. Without them, it centres on whether the document is consistent
with the codebase's patterns and the design is good to implement without breaking
anything.

The requirements folder can hold text/Markdown, **Word (.docx), PDF and Excel (.xlsx)**
files. Every sheet of a workbook is read, each under its own heading. A file that can't
be read (a scanned or password-protected PDF, say) is reported, never silently skipped.

For each document the `doc-reviewer` agent reads the codebase, the document and
(when given) the requirements, then PRISM:

1. adds a **PRISM review comments** section at the end of the same document,
   grouped by severity (Blocker / Major / Minor / Suggestion), each comment
   tagged with a category (Gap, Feasibility, Contradiction, Ambiguity,
   Traceability, Testability, Risk, Consistency, Scope, Compliance) and a stable
   id (`DR-3`);
2. commits it to the branch as `PRISM-<job id>: <brief message>` (the job ID
   is shared by the backend and frontend commits of a job and by its retries, so
   `git log --grep PRISM-<job id>` finds them all);
3. pushes it to the same branch on `origin`, never forced.

Commit, Push and Dry run are switches, like the review/sync/merge stages of a PR
review. Everything happens in a temporary `git worktree` of the branch, so your
own clone's checked-out branch, files and uncommitted work are never changed. (As
for PR reviews, the reviewer's agent files are installed under `.opencode/` in the
project folder - worth a line in your `.gitignore`.)

**Re-reviews are incremental.** Each run is kept in the section as a numbered
version, newest first. A later run is told which comments were still open and
what the author changed since. It is a verification pass, not a fresh review: it
reports each earlier comment as resolved, partly resolved, still open or withdrawn,
and looks for new problems only in the text the author changed. A comment it fails
to report on stays open, under "Not assessed", never silently resolved.

**What the agent can and cannot do.** The agent only reports. PRISM, not the
agent, writes the section, and refuses to write if anything outside the section
would change. If the push is rejected because the branch moved, PRISM replays
its one commit on top and pushes again; if that fails, the commit is kept under
`refs/prism/docs/<job id>-<suffix>-<role>` in your clone and nothing is lost.

## GitLab merge requests
A pull-request job reads the host from the clone's `origin` remote. CodeCommit works as
it always has; a GitLab remote (gitlab.com, or a self-managed server - add one whose
name lacks "gitlab" with `prism config set gitlab_hosts <host>`) is reviewed as a merge
request through the same stages and gates: review, findings written into the MR
description (the author's text kept, a stale PRISM block replaced), merge check, sync
(the target merged into the source with an ordinary merge commit, pushed without
force; conflicts go through the usual per-hunk choices), then a **fast-forward merge
only**, of exactly the commit that was reviewed (or the sync commit on top of it). A
project whose merge method is not fast-forward - or an MR that is a draft, unapproved
or waiting on a pipeline - is reviewed and described, and the job stops before
merging. Access uses a token with the `api` scope from `GITLAB_TOKEN` or `prism config
set gitlab_token` (also under Settings); it is never written to a job record, a log, a card
or a command line. An authentication or permission error stops the job with GitLab's
own message. Merge requests from forks are refused. The AWS CLI is not needed for
GitLab (`prism doctor --repo <clone> --pr <id>` checks the token, project and MR).

## Protected branches need a person's approval
PRISM never merges into `main` or `master` on its own, and neither into any branch
added in **Settings → Protected branches** (comma-separated names or patterns, such as
`staging, release/*`). Whatever the verdict, score or settings - auto-merge, queue and
codegen requests included - the job asks a person to approve the merge and merges only
on *Proceed*; with nobody to ask it is not merged. `main` and `master` are always
protected and cannot be removed.

## Large changes need a person's approval
Every review - pull request or document - classifies the change as `normal` or
`large` (very large or expensive to build, roll back or review safely). PRISM enforces
the rules in code after reading the report: a large change scores at least 8/10. A pull
request with impact 7 or more - every large one included - pauses for a person to
approve the merge, and is merged only on *Proceed*; with nobody to ask (a detached run)
it is not merged. The chat card flags the change and whether a person approved it. A
document review with no Blocker or Major open but a large change or an impact of 7 or
more is **Manual approval needed**: you decide. A report without a Scale line is asked
once; still without one, an impact of 8 or more counts as large.

## Notifications
PRISM shows a desktop notification, with a short tone, when a review request is picked up
(from the review queue or a command-line job) and when a job needs your input. **Settings →
Notifications** turns them on or off and picks each event's tone (Prism, Refract,
Spectrum, Facet, Beacon, Lumen, Halo, Apex or none), with **▶ Play** to hear one first.

## Findings at a glance
A finished review's findings are listed in a narrow **FINDINGS** panel on the left of
**OUTPUT**: grouped by severity, one line each, with a coloured dot for open, partly
resolved, resolved or withdrawn. Hover a line for the finding, click it to find it in
the output. Document reviews pick the reviewer role (BA, Arch, QA) on top of the panel.

## Live chat
Each job's page shows the reviewer's log as **OUTPUT**. **Chat ▸** opens a live chat
beside it (70/30) for questions about that job in any state; answers come from the
job's details and, for a document review, from the reviewed documents and requirement
files themselves, in a colleague's plain words, and it declines anything else. It
remembers the conversation, so follow-up questions stay in context. It is read-only and
never steers the review or uses a steering round. Command line:
`prism chat <job id> <question>` (`--new` starts the conversation over).

## Consistent reviews of the same change
A change is often reviewed more than once - a retry, another PR, another branch,
whatever your branching strategy. PRISM remembers what it concluded about it - a short-lived, per-user
file in the OS temp folder; it never writes to a repository - matched by the code
that changed, so it survives rebases and squashes. It gives the reviewer the
earlier findings as context, so repeat reviews stay consistent and anything missed
earlier is flagged as a **late find** - because a fix made that late is not
covered by the testing in between. The reviewer is also
required, on the very first pass, to check failure handling and edge cases and
what the change breaks - staying within the PR's diff, so reviews stay fast. See [`docs/REVIEW_CONSISTENCY.md`](docs/REVIEW_CONSISTENCY.md).

## Code-generation integration (optional)
PRISM can take over from an external **code-generation tool** (anything that builds a
change and opens the PR and speaks PRISM's small local protocol - called *codegen*
below): when codegen opens a pull request it hands it to PRISM, PRISM reviews it, and on "request
changes" the findings go back to codegen, which fixes the PR and resubmits - round
after round, up to a ceiling - until PRISM approves and merges it. Off by
default; turn it on in **Settings → Code-generation integration**. The review itself is the
ordinary pipeline with every gate intact, local to this machine (loopback +
token). See [`docs/CODEGEN_INTEGRATION.md`](docs/CODEGEN_INTEGRATION.md).

## Fetching a teammate's job (optional)

Search for a job ID you do not have and PRISM can request it from your team: the
PRISM that ran it sends back its details, which appear under **Requested jobs**,
where you can read them and chat about them. It uses the review queue's ARN and
signing key and an S3 mailbox you provision yourself - see
[docs/JOB_REQUESTS.md](docs/JOB_REQUESTS.md).

## Reviews from the queue (optional)
Spread your team's review requests across everyone's PRISM. Members tag a Google Chat
bot with a pull-request or document review request, written in the
team's templates (`PR review:` with `- BE: <PR_ID>` lines, or `Doc review:` with
`BE:` / `FE:` blocks of `- Branch:` and `- Docs:`, plus optional `Jira:` and
`Google Docs:` lines naming the requirements). The bot signs
it with a shared key and posts it to an endpoint that verifies the signature before
putting it on one guarded SQS FIFO queue. Every designated PRISM with the setting on
takes up to two requests at a time, as it has room, and runs each as an ordinary job.
The key is handed out offline, and PRISM runs nothing that does not verify. A request leaves the queue only
when its review has finished; closing PRISM hands unfinished ones back. Off by
default; set it up in **Settings → Reviews from the queue → Set up…**. PRISM ships only
this client side: the queue and the chat bot are provisioned in your own cloud
account, outside this repo. The request contract they must follow, and what the
queue must provide, is in [`docs/REVIEW_QUEUE.md`](docs/REVIEW_QUEUE.md).

## Install

You don't need a source checkout, Python or a build step. Pick your OS, paste
one command, and you get both the desktop app and the `prism` command.

| OS | Run this |
|---|---|
| **Linux** (x86_64) | `curl -fsSL https://raw.githubusercontent.com/rohith-rajeev/PRISM/main/install.sh \| sh` |
| **macOS** (Apple silicon) | `curl -fsSL https://raw.githubusercontent.com/rohith-rajeev/PRISM/main/install.sh \| sh` |
| **Windows** (PowerShell) | `irm https://raw.githubusercontent.com/rohith-rajeev/PRISM/main/install.ps1 \| iex` |

The installer downloads the latest release, checks it against the published
`SHA256SUMS` (and installs nothing if it doesn't match), and puts everything
under your home directory - **no admin rights or `sudo`**:

| | Linux | macOS | Windows |
|---|---|---|---|
| App | `~/.local/opt/prism/PRISM` | `~/Applications/PRISM.app` | `%LOCALAPPDATA%\PRISM\app\PRISM.exe` |
| `prism` command | `~/.local/bin/prism` | `~/.local/bin/prism` | `%LOCALAPPDATA%\PRISM\bin\prism.cmd` |
| Launcher | applications menu entry | Spotlight / Launchpad | Start menu shortcut |

If it says `~/.local/bin` is not on your PATH, run the one line it prints, then
open a new terminal. On Windows the `prism` command works in *new* terminal
windows.

### What PRISM needs on your machine

PRISM drives other tools; the installer checks for them and tells you which are
missing. It cannot install them for you:

1. **`git`** - <https://git-scm.com/downloads>
2. **AWS CLI**, configured with credentials that can read and merge CodeCommit
   pull requests - <https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html>,
   then `aws configure`. The region PRISM pre-fills comes from this.
3. **`opencode`**, the reviewer engine - <https://opencode.ai>. Run `opencode`
   once and connect a model provider, so the reviewer has a model to use.

### Check it works

```bash
prism version               # prints "PRISM 4.x"
cd ~/work/my-service        # a clone of your CodeCommit repository
prism run 214 --dry-run     # review PR 214 without writing or merging anything
```

For the desktop app, open **PRISM** from your applications menu / Start menu.

### Update and uninstall

- **Update:** `Help → Check for updates` in the app, or `prism update`. Or just
  run the installer again - it replaces the old copy.
- **A specific release:** Linux/macOS `… | sh -s -- --version v4.5`;
  Windows `$env:PRISM_VERSION = "v4.5"` before the command.
- **Uninstall:** Linux/macOS `… | sh -s -- --uninstall`; Windows
  `& ([scriptblock]::Create((irm https://raw.githubusercontent.com/rohith-rajeev/PRISM/main/install.ps1))) -Uninstall`.
  Your settings in `~/.prism` are kept; delete that folder to remove them too.

### Installing by hand (no script)

Download the file for your OS from the
[latest release](https://github.com/rohith-rajeev/PRISM/releases/latest).

- **Linux** - `PRISM-linux-x86_64.tar.gz` holds three files: `PRISM`,
  `PRISM.desktop` and `PRISM.png`. The archive does **not** keep the executable
  bit, which is why running the extracted file fails (`Permission denied`, or
  the CLI "doing nothing"). Fix that, then put it on your PATH:
  ```bash
  mkdir -p ~/.local/opt/prism ~/.local/bin
  tar -xzf PRISM-linux-x86_64.tar.gz -C ~/.local/opt/prism
  chmod +x ~/.local/opt/prism/PRISM
  ln -sf ~/.local/opt/prism/PRISM ~/.local/bin/prism
  prism version
  ```
  The `.desktop` file is only for the applications menu: copy it to
  `~/.local/share/applications/` and set its `Exec=` and `Icon=` lines to the
  full paths of `PRISM` and `PRISM.png`.
- **macOS** - unzip `PRISM-macos-arm64.zip` (use `ditto -x -k PRISM-macos-arm64.zip .`
  - plain `unzip` can break the app bundle), move `PRISM.app` to `~/Applications`,
  and run `xattr -dr com.apple.quarantine ~/Applications/PRISM.app` once: the
  app is not signed with an Apple developer certificate, so Gatekeeper
  otherwise refuses to open a browser-downloaded copy. For the command:
  `ln -sf ~/Applications/PRISM.app/Contents/MacOS/PRISM ~/.local/bin/prism`.
- **Windows** - unzip `PRISM-windows-x86_64.zip` and put `PRISM.exe` somewhere
  permanent; double-click it for the app. Windows SmartScreen may warn about an
  unrecognised publisher the first time (*More info → Run anyway*). To use it
  as a command, add its folder to your PATH.

### If something doesn't work

| Symptom | Cause and fix |
|---|---|
| `Permission denied` / nothing happens running `./PRISM` (Linux) | The executable bit is missing: `chmod +x PRISM`. The installer does this for you. |
| `prism: command not found` | `~/.local/bin` isn't on your PATH (Linux/macOS), or the terminal predates the install (Windows). Add it / open a new terminal. |
| macOS: *"PRISM can't be opened because Apple cannot check it"* | `xattr -dr com.apple.quarantine ~/Applications/PRISM.app`, then open it again. |
| Windows: `prism run …` prints nothing | Use the installed `prism` command (it waits for the review to finish), not a double-clicked `PRISM.exe`. |
| *"Review engine is not installed or not on PATH"* | Install `opencode` (above). PRISM also looks in `~/.opencode/bin` and `~/.local/bin`. |
| The model dropdown is empty | `opencode` isn't installed or has no provider connected; run `opencode` once. See [Model selection](#model-selection). |
| Anything with AWS (`Unable to locate credentials`, access denied) | `aws configure`, and check the same credentials work with `aws codecommit list-repositories`. |

## Run

From a source checkout, for development (no install step - stdlib only; end users want [Install](#install) above):

```bash
cd PRISM
./run.sh          # or: python3 app.py
```

Or build a standalone desktop executable for Linux, macOS or Windows:

```bash
python3 -m pip install -r desktop/requirements-build.txt
python3 desktop/build.py          # -> dist/PRISM, dist/PRISM.app or dist/PRISM.exe
```

PyInstaller can't cross-compile, so each OS builds on its own machine - push to
`main`/`develop` and the bundled GitHub Actions workflow builds all three and
uploads them as artifacts. See [`desktop/README.md`](desktop/README.md).

On Linux, PRISM turns off the X input method (ibus, fcitx) in its window: waiting on it
for every widget made it take a minute or more to start under Xwayland. To compose text
through an input method in PRISM's fields, start it with `PRISM_INPUT_METHOD=1`.

## Command line

The same pipeline and safety gates as the desktop app, with no window and no
display - for ssh sessions and scripts. Needs Python 3.8+, the AWS CLI and the
reviewer engine; Tkinter is not required.

### Install

If you installed PRISM with the [installer](#install) you already have the
`prism` command (and the man page); skip this. From a source checkout instead:

```bash
ln -s "$PWD/prism" ~/.local/bin/prism     # from a source checkout; or just ./prism
prism man                                 # installs the man page -> `man prism`
prism version
```

The packaged desktop build answers to the same commands (`PRISM run 214`).
`prism man` copies the page to `~/.local/share/man/man1` (`--dir` picks another
place, `--path` prints where the bundled page is). If `man prism` cannot find it,
add `~/.local/share/man` to `MANPATH`.

### Review a pull request

```bash
cd ~/work/my-service        # a clone of the CodeCommit repository
prism run 214               # review PR 214 here; Ctrl-C stops it cleanly
prism run 214 -d            # same, in the background; survives logout
prism run 214 --dry-run --no-merge -i "check the migration"
cd ~/work/gitlab-app && prism run '!12'   # a GitLab clone: merge request !12
prism chat 7f3a9c "which finding blocks it?"   # ask about a job, in any state
```

`prism run` works out what it needs from where you are: the git repository you
are inside (from any subdirectory), then the CodeCommit repository name and
region from its `origin` remote, then your saved defaults. A folder holding
several clones needs `--repo <name>`; PRISM never guesses between them.
Precedence is always: flag → saved default → inferred from the clone → built-in
(`us-east-1`).

### Review documents

Every `prism docs` run needs `--owner <name>` (who answers the review); it is left out
of the examples below for brevity.

```bash
cd ~/work/my-service                       # a clone, on the branch the documents are on
prism docs docs/spec.md --owner Priya      # review it; Ctrl-C stops it cleanly
prism docs ~/Desktop/new-spec.md --owner Priya          # a file not on the branch
prism docs ~/Desktop/new-spec.md --dest docs/specs/new-spec.md --owner Priya
cd ~ && prism docs ~/Desktop/idea.docx --owner Priya     # no repository: no codebase
prism docs docs/spec.md docs/decomp.md --branch feat/specs
prism docs --be docs/spec.md --fe docs/ui-spec.md      # backend and frontend, one run
prism docs docs/spec.md --persona architect          # as the Architect, no requirements
prism docs docs/spec.md --persona qa --requirements docs/reqs --no-push
prism docs docs/spec.md --dry-run -d       # review only, in the background
prism retry 7f3a9c                         # review again after the author's edits
prism ask 7f3a9c "why is DR-2 a blocker?"
```

The same as the app's **Document review** tab: the review is written into each
document as a *PRISM review comments* section, committed as
`PRISM-<job id>: <message>` and pushed, in a temporary worktree, so your branch, files and
uncommitted work are never changed. It works out what it needs from where you are: the repository you
are inside, the branch you have checked out, files typed the way a shell would
(relative to where you are, absolute, or from the repository root). With
`--be` / `--fe` it finds the two clones under the folder by name
(`…-backend`, `…-frontend`) and asks for `--be-clone` / `--fe-clone` when the
names do not say; it never guesses between clones. Precedence is flag → saved
default → inferred from the clone → built-in (no requirements, all three personas). The jobs show
up in `prism jobs`, `logs`, `stop`, `retry` and `ask` and on the app's CLI jobs
screen. In a terminal a review can stop and ask you a question; a detached one
carries on without an answer.

### `prism docs` flags

| Flag | Meaning |
|---|---|
| `FILE …` | documents to review, in one repository (the one you are in, or `--clone`) |
| `--path DIR` | project folder (default: the git repository you are in) |
| `--clone DIR` | the repository's clone, when it is not the folder itself |
| `--branch NAME` | branch the documents are on (default: the one checked out) |
| `--be FILE …` / `--fe FILE …` | documents in the backend / frontend repository (not together with plain `FILE`s) |
| `--be-clone DIR` / `--fe-clone DIR` | that repository's clone (default: found by folder name) |
| `--be-branch NAME` / `--fe-branch NAME` | that repository's branch (default: the one checked out) |
| `--persona NAME` | who reviews: one or more of `ba`, `architect`, `qa`, joined with `+` (e.g. `ba+qa`); default all three |
| `--requirements DIR` | optional: the folder holding the requirements; without it the documents are reviewed against the codebase alone |
| `--model NAME` | reviewer model |
| `--commit` / `--no-commit` | commit the review comments to the branch, or keep nothing |
| `--push` / `--no-push` | push the commit (needs a commit) |
| `--dry-run` | review, but write, commit and push nothing |
| `-i`, `--instructions TEXT` | extra instructions for the reviewer |
| `--instructions-file FILE` | read the extra instructions from a file |
| `-d`, `--detach` | run in the background and return |
| `-q`, `--quiet` | print nothing (the log is still kept) |

### `prism run` flags

| Flag | Meaning |
|---|---|
| `--path DIR` | project folder (default: the git repository you are in) |
| `--repo NAME` | CodeCommit repository name |
| `--clone DIR` | local clone, when it is not the folder itself |
| `--region R` | AWS region |
| `--model NAME` | reviewer model (`prism models` lists them) |
| `--review` / `--no-review` | run the review, or only sync and merge |
| `--describe` / `--no-describe` | write findings into the PR description |
| `--merge` / `--no-merge` | merge on approval, or review only |
| `--sync` / `--no-sync` | sync the destination branch into the source first |
| `--dry-run` | review, but change nothing in AWS or git |
| `-i`, `--instructions TEXT` | extra instructions for the reviewer |
| `--instructions-file FILE` | read the extra instructions from a file |
| `-d`, `--detach` | run in the background and return |
| `-q`, `--quiet` | print nothing (the log is still kept) |

### Other commands

| Command | Does |
|---|---|
| `prism docs FILE…` | review spec / requirement documents (above) |
| `prism jobs [-a] [--json]` | list running jobs (`-a`: finished too); `--json` includes each job's `reviewer` and its structured `findings` (below) |
| `prism logs ID [-f] [-n N]` | show a job's transcript; `-f` follows until it ends |
| `prism stop ID` / `stop --all` | stop a running job |
| `prism retry ID [-d] [-q]` | run a finished job again with the same settings (a document review again is incremental) |
| `prism ask ID "question"` | read-only follow-up question to the reviewer (pull request or document) |
| `prism rm ID… [--all]` | delete finished jobs' records and logs |
| `prism models [--refresh]` | list reviewer models |
| `prism doctor [--repo DIR] [--pr ID] [-m MODEL] [--quick] [-o FILE]` | check git, `aws` and its sign-in, CodeCommit access, the review engine and models; says how to fix each problem |
| `prism export ID [-o FILE]` | save a job's log + settings + setup check as one `.zip` to send for debugging (secrets removed). On the desktop: **Save log…** on a job's screen |
| `prism repos [PATH]` | show the git clones PRISM finds in a folder |
| `prism config …` | show or change saved defaults (below) |
| `prism man` | install the man page |
| `prism update [--install]` | check for / install a newer release |
| `prism version`, `prism help` | version, command summary |

Exit status: `0` finished (merged or not), `1` the job failed, `2` usage error or
the same PR or documents are already being reviewed, `130` stopped.

### Configuration

Defaults live in `~/.prism/config.json` - the file the desktop app already uses -
under a `cli` key. Edit it by hand, or use `prism config`:

```json
{
  "cli": {
    "project_dir": "/home/me/work",
    "repo": "my-service",
    "region": "eu-west-1",
    "model": "anthropic/claude-sonnet-5-5",
    "instructions": "Flag missing tests",
    "requirements": "docs/requirements",
    "persona": "architect",
    "review": true,
    "describe": true,
    "merge": false,
    "sync": true,
    "dry_run": false,
    "commit": true,
    "push": true
  },
  "google_chat_webhook_url": "https://chat.googleapis.com/…",
  "google_chat_docs_webhook_url": "https://chat.googleapis.com/…",
  "username": "Alex"
}
```

| Key | Type | Meaning |
|---|---|---|
| `project_dir` | text | folder to use instead of the current one |
| `repo` | text | CodeCommit repository name |
| `region` | text | AWS region |
| `model` | text | reviewer model |
| `instructions` | text | extra instructions added to every review (`run` and `docs`) |
| `requirements` | text | requirements folder for `prism docs` (optional; empty means none) |
| `persona` | text | reviewer roles for `prism docs` and the desktop form: `ba`, `architect`, `qa` or a combination such as `ba+qa` (empty: all three) |
| `review`, `describe`, `merge`, `sync` | yes/no | defaults for the matching `prism run` flags |
| `commit`, `push` | yes/no | defaults for the matching `prism docs` flags |
| `dry_run` | yes/no | default for `--dry-run` on both commands |

Empty text means "not set". Every key is optional; a wrong type is ignored.

```bash
prism config                              # show
prism config set region eu-west-1
prism config set merge no                 # review only unless --merge is given
prism config set push no                  # docs: commit, but do not push
prism config set webhook https://chat.googleapis.com/…   # Google Chat webhook (pull requests)
prism config set docs-webhook https://chat.googleapis.com/…   # ... for document reviews
prism config set username "Alex"          # who reviews are signed as
prism config unset model
prism config path                         # where the file is
```

### Background jobs and questions

Run in a terminal, questions (merge conflicts, the high-impact merge
confirmation, merging without a review) are asked right there. Run detached there is nobody to ask, so
PRISM takes the cautious answer: conflicts are not resolved, and a high-impact
or unreviewed merge is not confirmed - run in the foreground if you want to answer.

Each CLI job keeps a record and a log under `~/.prism/cli-jobs/`. That is how the
desktop app's **CLI jobs** screen lists them, stops them (a `<id>.stop` file the
running job notices within a second) and retries them (`prism retry`), and why
the header tally can count both kinds. Nothing is written to your repositories.

## UI
Screens behind one header (badge, live job tally with a desktop/CLI split on hover, CLI jobs, Settings, Help, back to the list):

- **CLI jobs** - jobs started with `prism` (here or over ssh): status, stage, result,
  Stop and Retry. Click a job to read its live conversation in the app (or use
  `prism logs -f` in a terminal).
- **Jobs** - one row per job: status, target, verdict, impact, Stop, dismiss.
- **New job** - two tabs, **PR review** and **Document review** (see
  [Document review](#document-review)). The PR tab is a Project card plus a two-column row pairing Repository mapping
  with Model & behavior (the model card spans the row for single-repo
  projects), then `Start Prisming` (or `Ctrl+Enter`, once every mandatory
  field is filled in).
- **Job detail** - a one-line target header with `+ New job` and `Stop`, a progress bar, a
  compact Verdict + Impact row, the conditional reviewer-question panel, and
  the conversation console with an inline Clear.
- **Settings** - everything this machine's PRISM is set up with, on one scrolling page:
  your name and Google Chat webhooks, the GitLab token, protected branches, Jira and
  Google Docs, the code-generation link, reviews from the queue, Notifications and default
  models.
- **Projects** - every project (folder, repositories, instruction files, job count); a
  click shows its jobs, **Edit** or **+ New project** opens the project page.
- **Help** - only the user manual (PRISM - User Manual), rendered from `docs/MANUAL.md`
  into the app's own palette, plus `Check for updates`.

The version sits quietly in the bottom-right corner and opens Help when
clicked. The shipped theme is dark only - there is no
theme toggle. All custom widgets are hand-drawn stdlib Tkinter canvas - still
zero dependencies.

## Model selection
The Model field is a custom dark-themed picker (no native widget styling
clashes). It lists the same `provider/model` ids the engine offers,
**grouped under provider headers**, with type-to-filter search (debounced and
capped to the first 60 matches, so a long list stays fast to type into),
mouse-wheel scrolling, and Esc / ✕ / click-outside to dismiss. It is
fixed-width (never stretches full-width); the live count sits inline next to
it. It defaults to `opencode/big-pickle`, so a first run works without having
to pick from the list - change it to anything the engine offers. The choice is
passed as `--model …` to every agent run in the pipeline.

## Self-contained agent bundle
The tool ships every agent it uses in `agents/`, one per pipeline step, each
project-agnostic and each with its own `permission:` block. Before every run
PRISM installs the whole folder into `<project>/.opencode/agents/`, so it works
on any machine with the engine + `aws` installed - no dependency on any other
skill, agent, or checkout outside this folder.

No agent's output goes to the pull request directly - PRISM parses the
reviewer's own report and composes the PR description itself (see above).
Every agent denies `edit`, `task`, `webfetch`, and - where it has a shell at
all - the specific `git push` and `aws codecommit merge/update` commands. The
reviewer additionally cannot run a pull request's code: tests, builds, package
installs, virtualenvs and containers are all denied (they were slow, and ran
untrusted code on your machine). A test in the suite asks the real engine to run
those commands as the reviewer and checks that it refuses.
`agents/_shared-contract.md` documents the decision block they all answer
with.

## Google Chat notifications
Optional and off by default. Paste a Google Chat webhook URL into **Settings**
and click **Save** - it's a machine-wide setting stored once in
`~/.prism/config.json`, not a per-job option, and every job created from
then on picks it up automatically. A card is posted only when the run
produced a real, parseable verdict - Approve, Approve with comments, Request
changes, or Block - with the verdict, impact score and whether it was
merged, plus a short reason when it wasn't. A skipped review, a verdict
PRISM couldn't parse, or an internal error never posts - those aren't review
outcomes. Posting is entirely PRISM's own HTTP call, no agent involved, and
it never affects the job it's reporting on: a slow, misconfigured, or
unreachable webhook is swallowed and logged as a warning, not a failure.
Leave the field empty to turn it off - nothing else about PRISM changes.

## Document-review alerts
The same, for document reviews, with a **separate webhook** in the same **Settings** card
(`google_chat_docs_webhook_url`; `prism config set docs-webhook …`). When a document
review finishes PRISM posts one compact card: the **owner** under the title, the
decision as a flat icon (a tick: work may start; a cross: work may not start), the
reviewer **persona** (Business Analyst, Architect or QA), who ran it, the comment counts
by severity and the impact (`6/10`), then per repository its **branch** and each
**document** by file name with its own decision icon (at most five, then "and N more").
A one-sentence note says why (the open comments, a large change…, and the impact's
reason), and a footer gives the job ID and whether the comments were committed and
pushed. Pull-request cards use the same flat icons. A run that fails outright, or a dry
run, posts nothing; a failed post never affects the review.

## Your name
The first time PRISM starts it asks for your name or username, once. It names the window
(`PRISM - Alex`) and signs what you run: the PR description (*Reviewed by: …*), the Google
Chat cards, and the heading of each review in a document (*Review v2 · Architect · by Alex*),
so every review is accountable to someone. It is stored as `username` in
`~/.prism/config.json`, which an upgrade never touches; change it under **Settings** or with
`prism config set username`. Closing the box unanswered asks again next start, and reviews
carry the computer's login name meanwhile.

## Findings as data
`prism jobs --json` returns, per job, the usual state plus `reviewer` and `findings`: one
object per finding, with the same keys for a pull request and a document (a value that does
not apply is `null`). `findings` is `[]` until a review has been delivered.

```json
{
  "id": "F1",
  "kind": "pr",
  "category": "high",
  "type": "Security",
  "description": "token written to the log in clear",
  "late_find": false,
  "persona": null,
  "traceability": {
    "repo": "my-service", "pull_request": "214",
    "branch": "feature/x", "target_branch": "main", "commit": "9f2c…",
    "path": "src/auth.py", "line": 42, "line_end": null,
    "section": null, "role": null
  }
}
```

`category` is the severity, lower case: `critical`, `high`, `medium`, `low`, `nit` for a pull
request; `blocker`, `major`, `minor`, `suggestion` for a document (`id` is then `DR-n`,
`persona` is `ba`, `architect` or `qa`, `path` is the document and `section` the heading in
it, `role` is `BE`, `FE` or `repo`). `type` is the reviewer's own label (`Security`, `Gap`, …).

## Updating
`?  Help` → `Check for updates` asks GitHub for the latest release. If it is
newer, PRISM shows the version and its notes, and can install it: the asset for
the running platform is downloaded, checked against the `SHA256SUMS` published
beside it, unpacked and swapped in, then PRISM offers to restart.

- The previous copy is renamed rather than deleted, so a failed swap rolls back
  and a locked executable on Windows still updates. It is removed at the next
  launch.
- It refuses while any job is running or queued - updating restarts a program
  that keeps nothing on disk.
- From a source checkout there is nothing to replace; it says to `git pull`.
- Checking happens only when asked. There is no background polling.

## Releasing
**A merge into `main` is a release.** The workflow works out the next version,
writes it to `version.py`, commits that, tags it and publishes - no manual
step.

Versions move a tenth at a time and carry into the whole number at `.9`:

    2.0 → 2.1 → … → 2.8 → 2.9 → 3.0 → 3.1 → …

There is deliberately no `2.10`. The rule lives in `version.next_version()`
beside the version it governs, so it is importable and unit-tested rather than
buried in YAML. The highest of the existing tags and `version.py` is the base,
so a tag made by hand is never handed out twice.

Each release attaches `PRISM-linux-x86_64.tar.gz`, `PRISM-macos-arm64.zip`,
`PRISM-windows-x86_64.zip` and `SHA256SUMS`. Workflow artifacts are not used:
they need a token even on a public repository and expire on a retention clock.

Two details that are easy to get wrong and are deliberate here:

- **The build runs from the bumped commit**, not from the merge that triggered
  it. Building the merge would ship a binary whose `version.py` still held the
  previous number, so it would announce itself as out of date the moment it
  started.
- **Tagging and publishing happen in one workflow run.** A push made with
  `GITHUB_TOKEN` does not start a new workflow, so tagging and waiting for the
  tag to trigger the release would publish nothing at all.

Pushing a `v*` tag by hand still works and still publishes; CI refuses it if it
disagrees with `version.py`.

## Prerequisites
- `opencode` on PATH (provides the agent runtime + model list). PRISM also
  looks in `~/.opencode/bin` and `~/.local/bin`, so launching from a desktop
  shortcut (which doesn't source your shell profile) still works.
- `aws` CLI (CodeCommit access) + `git`

## Files
- `app.py` - PRISM UI (four screens, threaded, live log, dry-run toggle)
- `jobs.py` - job model and scheduler (no Tkinter, unit-tested)
- `codegen_bridge.py` - optional local link to codegen (no Tkinter, unit-tested); see `docs/CODEGEN_INTEGRATION.md`
- `reviewqueue.py` - optional review requests from the shared, signed SQS queue (no Tkinter, unit-tested); see `docs/REVIEW_QUEUE.md`
- `orchestrator.py` - backend: reviewer runs, verdict parsing, CodeCommit merge/sync
- `updater.py` - release check, download, checksum and in-place swap (no Tkinter, unit-tested)
- `version.py` - the version, in one place, plus the rule for what comes next
- `tests/` - `python3 -m unittest discover -s tests`
- `agents/` - one agent per pipeline step, plus `_shared-contract.md`
- `desktop/` - packaging into a standalone executable (build-time only)
- `docs/MANUAL.md` - the user manual, also shipped as the in-app Help screen
- `docs/requirements/PRISM.md` - full tool documentation
- No runtime dependencies: `requirements.txt` intentionally empty.

## License

[MIT](LICENSE).

## Safety
- Dry-run toggle previews without any writes/merges.
- Merge only on Approve verdicts + PR status OPEN.
- A run that skips the review (sync + merge only, or merge alone) asks
  "Merge without a review?" before merging, every time. Declining - or having
  nobody to ask - stops without merging.
- Sync conflicts are never resolved by PRISM: they are captured, the clone is
  restored, and each hunk is put to you - keep current, take incoming, or
  abort - before the merge is replayed with your answers.
- No agent can merge, push or write. Agents decide; PRISM acts, behind gates in
  code that a prompt cannot reach. (The reviewer's deny rules are verified against
  the real engine in the test suite.)
- An already-merged pull request is reviewed from the commits CodeCommit recorded
  for it; if PRISM verifies there is genuinely nothing to review it says so and
  stops, without spending a model run, merging or writing anything.
- A review that did not actually read the changes **fails - it never merges**. If
  the fetch fails and the clone lacks the PR's latest commit, the review does not
  start; a report that says it read nothing ("could not read the diff", "no code
  was reviewed", a "placeholder" verdict or score, `Coverage: 0 files`) or that
  declares `Review incomplete` is discarded: no verdict, no description update, no
  merge, nothing recorded as reviewed. The job ends as an error and can be
  retried. This is enforced in code, not left to the reviewer's instructions.
- A review that has to be stopped (the model stalled, or it ran out of time) ends
  as a clearly marked partial report: the findings are written, but it is never
  merged automatically (a person is asked whether to merge on what was reviewed) and never
  recorded as "reviewed".
- Closing the window asks first whenever any job exists - PRISM keeps nothing
  on disk, so that is the only copy of your verdicts - and defaults to *No*.
- A sync refuses to start on a dirty working tree, refuses to push commits that
  exist only in your clone, and returns the clone to the branch you had checked
  out when it finishes.
- The PR description write is verified against the live PR, not the engine's
  exit code; if the reviewer didn't write the marker block, the direct AWS-CLI
  fallback does.
- Each job's agent conversation is pinned to its own engine session, so two
  jobs in one project folder can never continue each other's conversation.
- Git operations on a shared clone are serialised, and two jobs for the same
  pull request are refused outright.
