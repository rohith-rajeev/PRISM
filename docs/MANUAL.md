# PRISM - User Manual

PRISM reviews AWS CodeCommit pull requests for you. It reads the PR, gives a
verdict and an impact score, optionally writes its findings onto the PR, and -
if you let it - merges it.

You can review several pull requests at the same time. Each one is a **job**.

---

## Before you start

Three tools must be installed and working on your machine:

| Tool | What PRISM uses it for |
|---|---|
| `opencode` | Runs the reviewer |
| `aws` | Reading and merging the pull request |
| `git` | Reading the diff and commit history |

Your AWS credentials must already be valid - PRISM never logs you in. If your
session has expired, run your usual `aws sso login` first.

**Launch it** by clicking PRISM in your applications menu, or run `./run.sh`
from the project folder.

---

## Your first review

**1. Click `+ New job`.**

**2. Choose your working folder** with `Browse`. On Linux this opens your desktop's own folder dialog (it needs `zenity`, `kdialog` or `yad`; without one PRISM falls back to its basic built-in chooser). You can also type or paste the path.

This is the folder holding your code. PRISM looks inside it for git clones and
sets itself up accordingly:

- Finds **one** repository → fills in the repo name for you.
- Finds **several** → shows a *Repository mapping* card. Pick which clone is
  your backend and which is your frontend, then choose which one to review.
- Finds **none** → type the CodeCommit repository name yourself.

> The repository name box is editable on purpose: the name in AWS can differ
> from your local folder name.

**CodeCommit or GitLab.** Under the folder, *Host* shows what the chosen clone's
remote is. A CodeCommit remote works as described here. A GitLab remote (gitlab.com
or your own server) is reviewed as a **merge request**: *Host* shows the GitLab
project, which you can correct when the server's path differs, and the id is the
merge request number (`!214` works too). It goes through the same review,
description, sync and merge steps, merging by **fast-forward only** - a project set
to merge commits or squashing is reviewed and described, then stops before merging.
GitLab needs an access token with the *api* scope: save it under Settings (*GitLab
token*) or set `GITLAB_TOKEN`. A remote that is neither CodeCommit nor GitLab is
refused. (A self-managed GitLab whose name doesn't contain "gitlab": `prism config
set gitlab_hosts <host>`.)

**3. Enter the PR id** - just the number, e.g. `214`. That's the only thing
PRISM needs to find the PR: it looks up the source and destination branches
itself from the PR id and repository, so you never have to type a branch name.

**4. Check the region.** When the clone's CodeCommit remote names its region, PRISM uses that and hides the field (the region shows next to *Host*). The field appears only when nothing else can tell PRISM - no clone, or a remote without a region - and defaults to `us-east-1`.

**5. (Optional) Add custom instructions.** A free-text box under the model
picker lets you steer the review - "focus on the auth changes", "skip the
generated files", anything relevant. Leave it empty for an ordinary review.
The reviewer is given these instructions up front, before it starts
reading, and notes in its summary how it applied them.

**6. Click `▶ Start Prisming`** - or press `Ctrl+Enter` from anywhere on the form. The shortcut does nothing until the PR id, working folder, region and repository (or clone mapping) are all filled in.

That's it. PRISM opens the job's detail view and starts working.

**Starting another job while one is running:** every job's detail view has its own `+ New job` button, so you don't have to go back to the list first. The form opens with that job's settings, so usually only the PR id changes; `Cancel` takes you back to the job you were looking at.

---

## Watching it work

The **progress bar** fills through up to four stages:

```
Review  →  Describe  →  Merge check  →  Merge
```

Only the stages this job could actually reach are shown - a job with
**Agentic PR review** off shows just `Merge check → Merge`, one with
**Merge PR** off shows just `Review → Describe`, and so on.

The **CONVERSATION** panel shows what the reviewer is doing:

- **Blue text** - the reviewer thinking out loud.
- **Grey `⚙` lines** - commands it is running (reading files, `git diff`, AWS calls).
- **Plain text** - PRISM's own progress messages.
- **Red** - an actual error.

A **spinning icon** means work is genuinely happening. Reviews take a few
minutes, and long quiet stretches are normal - the spinner is how you know it
hasn't hung.

Click `Clear` to empty the panel. `← Jobs` takes you back to the list.

---

## Reading the result

**Verdict** - what the reviewer concluded:

| | Meaning | Will PRISM merge it? |
|---|---|---|
| ✅ Approve | Good to go | Yes |
| ⚠️ Approve with comments | Fine, but read the notes | Yes |
| 🔴 Request changes | Needs work | **No** |
| ⛔ Block | Do not merge | **No** |

**Impact** - how much of the system this PR touches, 1 to 10. It's about blast
radius, not how big the diff is:

| Score | | Meaning |
|---|---|---|
| 1–3 | ✅ | Isolated change |
| 4–6 | ⚠️ | Moderate reach |
| 7–8 | 🔴 | High risk |
| 9–10 | ⛔ | Critical |

A **normal** change with an impact of 7 or more pauses before merging and asks you to
confirm.

**Scale** - every review also says whether the change is **normal** or **large**.
Large means very large or expensive to build, roll back or review safely: it cuts
across many modules, migrates data or schema, changes infrastructure or a pipeline,
or moves a security boundary (line count alone never decides it). A large change is
scored at least 8/10 and keeps the reviewer's verdict. Like any change with an impact
of 7 or more, an approved large change **waits for you to approve the merge**: PRISM
asks *Proceed with merging this PR?*, flagging it as large, and merges only on
*Proceed*. With nobody to ask (a detached command-line run) it is not merged. The chat
card flags the large or high-impact change and whether a person approved the merge.
A large *document* review is always Request changes.

A merge into `main` or `master` - or into a branch you add under **Settings → Protected
branches** - **always waits for you**, even for a small approved change and even with
auto-merge on (queue and codegen requests included): the question starts *PROTECTED
BRANCH*, and the PR is merged only on *Proceed*. Add branch names or patterns there,
comma-separated (`release/*`); `main` and `master` are always protected and can't be
removed.

The reviewer's reasoning is in the **OUTPUT** panel.

**Findings** are one line each, most severe first, and they are written to the PR
description too. A finding is about the lines **this PR** changes. It can also
say where else in the PR the same mistake repeats, so one fix covers them all:

- *Same pattern also at: …* - other places in this PR with the same problem.
- *(late find - missed in PR #n)* - a problem in code an earlier review (for
  example on an earlier PR) had already covered. See **Reviewing the same
  change more than once**, under Settings. When a review has any, the job log
  and the PR description carry a warning, because a fix made now has not been
  through the testing done since that earlier review.

The reviewer's closing summary has a **Coverage** line saying what it checked and
anything it could not verify.

**Who ran it.** The PR description names the person who ran the review
(*Reviewed by: …*), using the name you gave PRISM the first time it started
(see **Your name**, under Settings).

---

## When the reviewer asks you something

Sometimes it needs your input - a genuinely missing detail the PR itself
doesn't make clear. (Source and destination branches are not one of these -
PRISM resolves them itself from the PR id, so you're never asked to pick
between two branches.) A **`💬 Reviewer needs your input`** panel appears with
the question and a text box.

Type a normal sentence and press **Enter** (or click `Send ▸`). The job carries
on with your answer.

Click **`Skip`** if you'd rather not answer - the job finishes with what it has.

So that a waiting PR is not missed while PRISM is behind other windows, your system
shows a **desktop notification** whenever a job needs you - *PR … needs your approval*
for a merge waiting on you (a protected branch, a high-impact change, a merge without
review), *PR … needs your input* for a question or a merge conflict - and repeats it
every 10 minutes for the next hour while nobody has answered. `prism` from a terminal
does the same. (Linux uses `notify-send`; macOS and Windows their own notifications.)

**Notifications and their tones (Settings → Notifications).** PRISM notifies you of two
events, each with a short tone of its own:

- **Request picked up** - a review request taken from the review queue, or a job started
  from the command line (`prism review`, `prism docs`) while PRISM's window is open.
  Default tone: *Prism*, a rising three-note glass chime.
- **Job needs your input** - an approval to merge, a merge conflict or a question from the
  reviewer. Default tone: *Beacon*, two even pings. The reminders play it again.

Pick a tone for each from the list (Prism, Refract, Spectrum, Facet, Beacon, Lumen, Halo,
Apex, or *None* for silence); **▶ Play** lets you hear one first, and **Send a test**
shows a notification the way a picked-up request does. Each tone is under a second long.
Untick **Show desktop notifications from PRISM** to turn notifications and tones off
altogether - a job that needs you still waits in PRISM for your answer. Changes are saved
at once, in `~/.prism/config.json`. When PRISM plays its own tone the notification itself
is shown without the system's sound, so you hear one chime, not two. (Setting
`PRISM_DESKTOP_NOTIFY=0` in the environment also turns them off.)

**Steering a review while it runs.** You don't have to wait for the reviewer
to ask you something - the detail screen always has an **"Add an
instruction…"** box above the conversation panel, enabled for as long as the
job is active. Type a note and click `Send note` (or press Enter); the
reviewer picks it up at its next turn - right after the current step it's on
finishes, not mid-thought. It's handed over the same way a typed answer is,
so anything you'd say to steer the review works here too.

**Asking about a PR after the job has finished.** The same box stays usable
once a job is finished or stopped - it becomes **"Ask about this pull
request…"** and the button reads `Ask`. The reviewer answers from the job's
own context (it still has the whole review in mind). It is read-only: it can
explain a finding, look at another part of the diff or tell you what to do
next, but it cannot merge, edit or change the PR - use **`↻ Retry`** for
that. A request that isn't about this pull request is declined, and the log
says why. The box greys out only while an answer is on its way.

**Merge conflicts appear here too.** If syncing your branch with its base hits a
conflict, PRISM does not resolve it. It undoes the merge, leaves your clone
exactly as it found it, and shows you each conflict in turn with both versions
and three buttons: **`Keep current`** (your branch), **`Take incoming`** (the
base branch), or **`Abort sync`**. Once you have chosen for every conflict,
PRISM replays the merge with your answers.

**High-impact PRs pause for you too.** A PR the reviewer scores 7/10 or
higher on impact stops here even on an Approve verdict - **`Proceed with
merge`** or **`Abort - I'll handle this manually`**. A verdict on its own is
never enough to auto-merge something that risky; PRISM always waits for you
to say go.

If this happens while you're looking at a different job, that job shows
**Needs input** in the list, and the header says so too. Nothing is missed.

---

## Reviewing a document

The new-job screen has two tabs: **PR review** (everything above) and
**Document review**, for specs and requirement decomposition documents. The
reviewer is an aid to your own review of the document, not a replacement for it.

**1. Open the `Document review` tab** on `+ New job`.

**2. Choose the working folder.** PRISM scans it for clones exactly as it does for
a PR. One repository gives a single *Repository* card; several give a *Backend*
and a *Frontend* card, pre-filled from the folder names.

**3. Enter the owner.** *Owner of this review request* is the person responsible
for the document and for answering the review - not you, the reviewer. It is
required and shown on the chat card and in the document. It is never filled in for
you: every request starts with an empty owner (see below), so a review can't end up
under the last request's owner by mistake.

**4. For each repository you want reviewed, enter the branch and the document
file name(s).** Click `Browse repository…` under the file names to pick one or
several documents in the selected clone with your desktop's file chooser - they are
added as paths relative to the repository, next to anything you have already typed.
The chooser lists Markdown, text, Word, PDF and Excel files; switch its filter to
*All files* for anything else. You can also
type paths from the repository root yourself, one per line or comma separated.
Fill in either card or both; an empty card is skipped. (Select the clone first:
picked files must lie inside it.)

**Documents that aren't on the branch.** Click `Select Files` to add files from
anywhere on this machine (dragging files onto the form is not supported). Text,
Markdown, Word, PDF and Excel are accepted; anything else is named on the card and
not added. A file you select that lies inside the selected clone is added as a
document on the branch instead. Each uploaded file is listed by name with an ✕ to remove it. It is
reviewed against the selected branch's code even though it isn't committed, and
the review is written into a **copy next to it** (`spec.prism-review.md`; a PDF gets
`spec.pdf.prism-review.md` and is never changed). It goes onto the branch only if
you fill in its *commit to* path (inside the repository, same extension, not an
existing file) and *Commit* is on - PRISM never picks a path. With no clone or
working folder at all, upload the document on its own: it is reviewed against
itself and any requirements you give, and the review says no codebase was
available.

**5. Choose who reviews.** Under *Reviewer*, pick one of three, each reading the
document through its own lens:

- **Business Analyst** (the default) - the functional side: do the document's
  requirements align with the requirements you gave (if any) and with
  themselves, and match what the codebase actually does?
- **Architect** - the technical side: the codebase's existing patterns against
  what the document proposes. Is the proposal valid, and does it lead to security
  loopholes, bugs or inconsistencies with those patterns?
- **QA** - the quality side: will implementing this break anything, how does it
  affect the quality of the product, and can it be tested?

The roles are a multi-select and **all three are selected by default**: click a role to
turn it off or on (one always stays on), for any combination such as Architect + QA. The
picked roles review side by side; their reviews are written to the document one after
another, each its own section with its own comments and decision. All three is named
**Comprehensive** on the chat card, which shows each role's outcome. To start with another
combination, set `persona` (e.g. `ba+architect`) with `prism config set persona ...`.
While several roles run, the job's page shows a **Progress** line under the role buttons:
each role is waiting, reviewing, writing its comments, or done with its decision.

**Scrutiny level.** Under the role buttons each role has its own level: **Shallow** (is it
safe and buildable?), **Medium** (the default: correct, complete and consistent for the
stated scope) or **Deep** (leave nothing unexamined). A role reads only its own level, so
you can run the Architect deep and the QA shallow in one review. The level decides how
much detail is pursued; it never lowers the bar for security, scalability, stability or
the project's documented standards, which are reported at every level. Timelines, owners,
sign-offs and other project-management points are never raised. Document reviews only; a
pull-request review has no level. From a terminal: `prism docs ... --scrutiny deep` (or
`ba=deep,qa=shallow`), `prism retry <id> --scrutiny shallow`, and `prism config set
scrutiny ...` for the default.

Whichever you pick, **security, stability and scalability are always checked**,
and the review states a conclusion on each. Run the document again with another
persona to see it from another side; each persona's reviews are kept apart, so
an Architect re-review follows up the Architect's comments.

**Security standards, on top of every review.** Every review - pull request or document - also validates the change against **OWASP ASVS** and the **OWASP Top 10** (application code), the **CIS AWS Foundations Benchmark / AWS Foundational Security Best Practices** (infrastructure) and **NIST SSDF** (the SDLC). It is an added layer: the review itself is unchanged. The report gives one conclusion per standard - `met`, the findings that break it, or `n/a` with why - on a *Standards* line, which goes into the PR description, or into the document's Coverage. A pull-request report without it is asked for it once; a standard still left out is named in the log so you can check it yourself.

**Projects.** A project is the folder holding your repository - a mono-repo - or your repositories side by side, such as a backend and a frontend clone. Open **Projects** at the top and click **+ New project**, then pick the folder: PRISM finds the repositories in it, guesses which is the backend and which the frontend (confirm or change it), and lists the instruction files they hold - `AGENTS.md`, `CLAUDE.md`, `PROJECT.md`, coding guidelines, conventions, Cursor or Copilot rules. Untick any that are not rules for the code, or add more: a path from the project folder (`api/docs/standards.md`), a file name that applies in every repository (`CLAUDE.md`) or a pattern (`*guidelines*.md`). The project also holds the defaults its new jobs start with - for pull requests the model, region, stages and custom instructions; for documents the model, reviewer roles, scrutiny, requirements, commit and push. **Edit project** changes any of it. The jobs list shows one project's pull-request and document reviews; click **PROJECTS** above it to see every project and open another. **+ New job** starts already set up for the project showing (its folder, its backend and frontend, its defaults); change anything for that one job. Jobs from before you had projects are listed in the first project you create, and so is a job whose project you delete. A job keeps the instruction files it was created with; **Retry** takes the project's current ones. A command-line job run in one of a project's repositories enforces that project's files too.

**Your project's own instructions are enforced.** Every review reads the instruction files its project chose (above) from the selected repositories - backend, frontend or both - along with any file they point to for their rules. A job outside every project reads `AGENTS.md`, or what `prism config set instruction_files "AGENTS.md, CLAUDE.md"` says: a file name (`CLAUDE.md`) matches that file in any folder, and a path (`docs/standards/coding-standards.md`), a folder (`.cursor/rules/`) or a pattern (`*guidelines*.md`) works too. A pull request is judged against the destination branch's files; a document against the checkouts. Anything that does not follow them is flagged as a **non-compliance**, graded by its impact on the change rather than by the fact that a rule was broken: a process or hygiene rule (commit message, branch name, formatting, documentation conventions) is **Medium** on a pull request (**Minor** on a document) and never blocks approval on its own; a breach that changes behaviour or quality is **High** (**Major**); an invasive operation is **Critical** (**Blocker**). The report says which files were read and whether the change complies.

**Critical security and scalability hazards, documented or not.** Whatever the project's files say, every review also flags code or designs that are dangerous at scale or for security - for example a DynamoDB `Scan` on a request path (it reads and bills the whole table on every call), N+1 or unbounded queries, missing pagination, self-triggering Lambdas, string-built queries, missing authorization checks, disabled TLS verification or wildcard IAM - and anything of the same kind. Invasive data and infrastructure changes are in the same list: adding or changing a DynamoDB GSI or LSI, changing a table's keys, replacing a table, migrations that rewrite or lock large tables, deleting stateful resources. On a pull request a DynamoDB `Scan` or an invasive change is **Critical**, and other hazards are Critical on a runtime path (at least High elsewhere); in a document any of them is a Blocker. The one exception is the project's own word: when the repository's chosen instruction files expressly allow or require a `Scan` or an invasive change (a project that adds a GSI for each new access pattern, say), the review follows them instead of blocking blindly, and checks the change does what they ask. What one project's files allow is never carried over to another. Security hazards have no such exception.

**6. (Optional) Add the requirements.** Click `Browse` to pick the folder holding
the requirements the document was decomposed from, as you did for the working
folder. **With** requirements, the review centres on whether the decomposition
satisfies all of them and is consistent with the codebase's patterns. **Without**
them, it centres on whether the document is consistent with the codebase's patterns
and the design is good to implement without breaking anything. Inside a repository
the folder is stored relative to it and read from the reviewed branch; elsewhere the
full path is used. A path you give that isn't found is an error, not ignored.

Requirements in Jira? Type the ticket into **Jira ID** under the folder - `ABC-123`,
several separated by commas, or a pasted `…/browse/ABC-123` link. PRISM reads each
ticket (summary, description, acceptance criteria, sub-tasks, links and comments)
before the review starts and reviews against it, alongside the folder if you gave
one; either one is enough. It only ever *reads* Jira. Set it up once in **Settings →
Jira → Set up…**: the Jira address, your email (Jira Cloud only) and an API token
(Cloud) or personal access token (Server / Data Center); **Check access** confirms
it. The token is kept in `~/.prism/jira-token`, readable only by you. A ticket that
can't be read stops the review before any model time is spent, and says which.
From a terminal: `prism docs … --jira ABC-123`.

Every review reads the tickets and Google Docs fresh, a retry or a later incremental
review too. An incremental review is told exactly what changed in them since the last
review and re-checks the earlier comments against the current text: when the BA fixes
the ticket instead of the document, the comment it answers is marked Resolved.

Requirements in Google Docs? Paste the document's link into **Google Docs** under the
Jira ID - several separated by commas. What is read follows the link, which PRISM keeps
exactly as pasted: a link to one tab (`…/edit?tab=t.…`) reads that tab and the tabs
nested under it; a link without a tab reads the whole document, every tab. (The address
bar usually shows `?tab=t.0`, the first tab - for the whole document use *Share → Copy
link*.) A tab that no longer exists fails the review rather than reading everything.
PRISM reads each document (headings, lists, tables) just before the review, with its link and revision, and reviews
against it together with any folder and Jira tickets; any one of them is enough. Where
a Google Doc and a Jira ticket disagree, the ticket's latest comments win and the review
reports the conflict. Only Google Docs documents are read - not Sheets, Slides or Drive
files - and PRISM only ever *reads*: it asks Google for read-only access and refuses a
sign-in that comes back with more. Set it up once in **Settings → Google Docs…**:

1. **Load client file…**: the sign-in app, a *Desktop app* OAuth client in your team's
   Google Cloud project with the **Google Docs API** turned on (it is free; no billing
   account is needed). Whoever looks after the project downloads its client file
   (`client_secret_….json`) and shares it with the team.
2. Enter **your Google email** and click **Sign in**. The browser opens Google's sign-in;
   the account you sign in with must be that email and verified by Google, or PRISM
   discards the sign-in. **Check access** confirms it later; **Sign out** withdraws
   PRISM's access at Google.

PRISM can read only the documents your account can open; one that isn't shared with
you, or can't be read, stops the review before any model time is spent, and says which.
The sign-in is kept in `~/.prism/google-token.json`, readable only by you. From a
terminal: `prism gdocs client <file>`, `prism gdocs sign-in <email>`, then
`prism docs … --gdoc <link>`.

**7. Choose the stages.** *Commit* and *Push* are on by default; *Push* needs
*Commit*. *Dry run* reviews but writes, commits, pushes and posts nothing - the
comments are only in the OUTPUT log.

**8. Click `▶ Start Prisming`** (or `Ctrl+Enter`). Custom instructions work as
they do for a PR.

**What you get.** A **PRISM review comments** section is added at the end of each
document: a summary, then comments grouped by severity (Blocker, Major, Minor,
Suggestion), each with a category and an id like `DR-3`, and what the reviewer
read and did not reach. It is committed as `PRISM-<job id>: …` and pushed to the
branch.

**The decision** is one of three, set by PRISM from the open comments, the scale and
the impact - the reviewer's own wording cannot change it:

| Decision | Meaning |
|---|---|
| ✅ Approve | Work may start. Only Minor comments, Suggestions, or none. |
| 🔴 Request changes | Work may not start until the open comments are addressed and the document is reviewed again. Any open Blocker or Major, or a review cut short. |
| 🟠 Manual approval needed | No Blocker or Major is open, but the change is large or its impact is 7/10 or more. PRISM does not approve it on its own: you decide whether work may start. |

Minor comments and suggestions are still written when the decision is Approve.
The decision in the job header covers all documents in the run (Request changes if
any document's is, else Manual approval needed if any document's is), with the highest
impact. Older reviews written before v7.0
keep their own wording (for example *Approve with comments*).

**Reviewing again.** Run it again on the same documents after they change. Each
run is a new numbered version in the section (older ones are folded away), and
the reviewer first reports whether every earlier comment is resolved, partly
resolved, still open or withdrawn. You can also ask the reviewer questions from
the job page once it has finished.

**Who ran it.** Each review's heading in the document says who owns it and who ran
it (*Review v2 · Architect · owner Priya · by Alex · job …*), so the comments can be traced to a
person. **Document-review alerts** (see Settings) post a card to Google Chat when
a review finishes.

**Your work is safe.** PRISM works in a temporary copy of the branch. It never
changes the branch checked out in your clone, your files or your uncommitted
work. The one thing it leaves in the project folder is `.opencode/agents/` - the
reviewer's own agent files, installed there for every review, pull request or
document - which you may want in your `.gitignore`. If the push fails the commit
is kept as `refs/prism/docs/<job id>-<suffix>-<role>` in your clone.

---

## Findings at a glance

When a review finishes with findings, a narrow **FINDINGS** panel appears on the left of
the **OUTPUT** section, inside it. It lists the findings grouped by severity, most
severe first (Critical, High, Medium, Low, Nit for a pull request; Blocker, Major,
Minor, Suggestion for a document), one line each with its ID and kind - for example
`[P-AC2DF] Scalability` - and a coloured dot for its status: red open, amber partly
resolved, green resolved, hollow grey withdrawn. The count at the top says how many are
open and how many are done.

**Finding IDs.** Every finding gets its own short ID, `P-` and five letters or digits
(`P-AC2D5`). The ID is shown on the finding's line in OUTPUT too, is in
`prism jobs --json` (as `uid`), and the live chat knows it, so you can ask "explain
P-AC2D5". The same finding keeps its ID when the same pull request or document is
reviewed again, which makes it easy to trace from one review to the next.

- **Hover** a line to read the whole finding, where it is and its status; **click** it
  to jump to its own line in the output, where its ID is shown.
- **Document reviews** have a selector on top of the panel (BA, Arch, QA): pick a
  reviewer role to see its findings and their statuses.
- Statuses come from re-reviews: a document's earlier comments are marked resolved,
  partly resolved or withdrawn by the next review of the same role, and an incremental
  pull-request review says which earlier findings were addressed. A first review shows
  every finding as open.
- The panel is hidden while a job runs and when a review has no findings, so OUTPUT
  keeps its whole width.

---

## Asking about a job - the live chat

Every job's page has an **OUTPUT** section: the reviewer's own log. Click **Chat ▸**
in its corner to open the live chat beside it (OUTPUT keeps 70% of the width, CHAT
gets 30%); click **◂ Hide chat** to close it again - what you asked is kept until
the job is removed or PRISM closes.

Ask anything about *this* job, in any state - queued, running, waiting for you,
held, failed or finished, pull request or document: *what is it doing now?*, *which
finding blocks it?*, *why is DR-2 a Major?* The answer comes from the job's details
as they are at that moment (status, settings, verdict or decision, impact, scale,
findings, comments and what OUTPUT has shown). If the details don't say, it tells
you so; while a review is still running it won't guess the outcome.

For a document review it also reads the documents themselves: each reviewed document
as it was reviewed (without PRISM's comment section) and each requirement file, Word,
PDF and Excel included. So *what does the spec say about session timeouts?* or *which
requirement does DR-3 conflict with?* is answered from the documents' own words, next
to the comments made against them, naming the document and section. A very long
document is cut in the question and the chat can open its full text, saved under
PRISM's settings folder (`chat-workspace/sources`).

The chat remembers the conversation: each question is read with the earlier ones and
their answers, so *why is that one a blocker?* follows on from what was just said.
Earlier answers are context only; the facts always come from the job and its
documents, and a wrong earlier answer is corrected rather than repeated.

The chat is read-only and stays on topic: it won't approve, merge or edit anything
(use a steering note while the job runs, or Retry), and it declines questions that
aren't about this job. Asking never interrupts the review and never uses up a
steering note. On the command line: `prism chat <job id> <question>`. It remembers
the earlier questions about the job (for a job started from the command line, the
desktop chat shares the same conversation); `prism chat <job id> --new` starts over.

---

## Running several PRs at once

Create as many jobs as you like. **Two run at a time**; the rest wait their
turn and start automatically. A job that is waiting for you (**Needs input** - a
question, or a merge into a protected branch to approve) does not count: the next
job starts meanwhile, so two are always working, and the waiting one carries on as
soon as you answer. Jobs from the queue and from the window share the two; a
command-line job runs on its own.

The jobs list shows every job at a glance. Pull-request reviews and document
reviews are listed apart: pick **Pull requests** or **Document reviews** above the
list (each tab shows how many jobs it holds; opening a job and coming back returns
to its tab). Within a tab, two sections: **Running** (queued jobs included) on top,
and **Completed** below it, newest first. The **CLI jobs** screen has the same two
tabs.
Each row shows the pull request's source → destination branches and its
author.

```
● example-service-be #12948   Running…   ⚠️ Approve with comments   ⚠️ 6/10   [Stop]    [✕]
● example-portal-fe  #884                         Finished   ✅ Approve                 ✅ 2/10   [↻ Retry] [✕]
```

Click a row to open it. `✕` removes it from the list. The other button
changes with the job: **`Stop`** while it's running, **`↻ Retry`** once it's
finished (see **Retrying a job**, below).

What the status word means:

| Status | |
|---|---|
| **Queued** | Waiting for a free slot |
| **Running…** | Working (the icon spins) |
| **Needs input** | Waiting on your answer - open it |
| **Finished** | Done; read the verdict |
| **Merged ✓** | Done, and the PR was merged |
| **Stopped** | You stopped it |
| **Error** | Something failed - the conversation says what |

Two rules keep things safe:

- **The same PR twice is refused.** Both jobs would fight over the PR
  description and one set of findings would be lost.
- **Two jobs on the same clone are allowed, with a warning.** Each works in
  its own isolated copy, so different PRs (almost always different branches)
  run fully in parallel; only two jobs that happen to target the exact same
  branch still take turns.

On a job's page, click the header of a card (Details, Reviewer role, Result,
Model, Steering note) to close or open it - on a short screen, close what you don't need
and the output and findings get the room. The model and the steering note start closed;
a closed card keeps a one-line summary, and PRISM remembers your choice.

The pull-request form remembers your last job's settings, so reviewing five PRs in
one repo usually means changing only the PR id. The working folder you last picked or
reviewed in is remembered across restarts too (if it still exists). The **Document review** form does
not: once a review starts, the request is cleared - owner, documents, requirements,
instructions and stages - and `+ New job` always opens it that way. What stays is
how and where you work: the **reviewer role**, the **model**, and the working folder
with its clones.

### Jobs are kept

Every job - its verdict, output and conversation - is saved under `~/.prism/jobs/`
as it runs, so closing PRISM loses nothing finished: the latest jobs are back in the
list next time. A job that was running when PRISM closed comes back **stopped**,
ready to `↻ Retry`. Older jobs stay on disk without being loaded; searching for their
**job ID** (four characters or more) brings them back into the list.

A job stays until you remove it. The **×** on its row deletes it, from this machine
too. **Clear all**, above the list, deletes every finished job of the tab you are on
(pull requests or documents) in one go, on disk as well; jobs still running are kept.
Jobs untouched for 180 days are cleared on their own.

To stay light, PRISM keeps a finished job's output out of memory until you open it,
and loads only the latest jobs at start.

### Job IDs and searching the list

Every job has a **job ID**: ten hex characters such as `3f9c2a71be`. It is on every
Google Chat card the job posts (at the bottom), on its row in the jobs list, at the
top of its page and in the first line of its output, and a document review's commits
are `PRISM-<job id>: …`. A retry is the same job and **keeps its job ID**, so every
card it ever posted leads back to it.

To find the job a card came from, type or paste its job ID into **Search by job
ID** above the list (`Ctrl+F` jumps there; `Esc` clears it). The first few
characters are enough, and a pasted `Job ID 3f9c2a71be` or `PRISM-3f9c2a71be` works
too. The search also
matches a job's name. When only a command-line job matches, the list says so and a
click opens it under **CLI jobs**, which has the same search box. A job no longer in the list but still on
disk is found too, and brought back. From a terminal:
`prism jobs --find 3f9c2a71be`.

### Fetching a teammate's job

When a job ID is not on this machine, the empty list offers **Request this job from
the team** (type or paste the whole ten-character ID). PRISM sends the request and
you carry on working; an answer usually takes around 30 seconds. It chimes when the
details arrive, with a tone of its own (Settings → Notifications).

Requests and answers are kept on a third tab, **Requested jobs**, for pull-request
and document reviews alike. Open one to read its verdict, findings and output, and
to chat about it: the chat answers from the copy you received. That copy is
read-only, so it cannot be retried or merged. For a pull request the chat knows the
findings and output, not the code the reviewer read. **Ask again** fetches a newer
copy.

The other side is automatic: while your PRISM is open, a teammate who asks for a job
you have gets its details, and a notification tells you who asked. Your own chat
about the job is not sent. Nobody answers if the person with the job does not have
PRISM open; the request then waits up to 7 days. Jobs already tidied away (older
than 180 days) cannot be fetched.

This needs a mailbox your team provides, and the **Queue ARN** and **Signing key**
under Settings → Reviews from the queue → Set up… (you do not have to take reviews
from the queue). Untick **Request and share jobs by job ID** there to turn it off.

### Retrying a job

Once a job is finished, its `Stop` button becomes **`↻ Retry`** - in the jobs
list, and on the job's own detail screen. Click it to rerun that same job -
same row, same repo, PR id and settings; nothing to retype, and nothing new
added to the list. Its previous log and verdict are cleared and it goes
straight back to queued (or running, if a slot is free).

`↻ Retry` opens a small window first: how to run the job again. It starts on what
the job used, and you can change:

- the **model**;
- the **steps** - the same checkboxes as the New-job form. For a pull request: Agentic
  PR review, Update PR description after review, Sync with base branch, Merge PR and
  Dry run. For a document review: Commit the review comments, Push the commit and Dry
  run. As in the form, a PR description needs a review, and a push needs a commit;
- for a document review, the **reviewer roles** (Business Analyst, Architect, QA). Each
  role's reviews are tracked separately, so the rerun follows up that role's own
  earlier comments, if it has any.

A line under the steps says what the run will do. Press `↻ Retry` to run it, or
**Cancel** to leave the job as it is. The choices stay with the job for its later
retries. The model and role picked on the job's own page are where the window starts.

**Merging after a review you accept.** PRISM reported a couple of findings, and you
judge it fine to merge anyway: click `↻ Retry`, untick **Agentic PR review** (Update PR
description goes with it), keep **Merge PR**, and press `↻ Retry`. PRISM does not review
again; it syncs the branch if needed and merges, as an approval of yours. A protected
branch or a large change still asks a person first, as always.

From a terminal: `prism retry <id> --persona architect`.

This is the normal way to handle "Request changes": fix the PR, come back,
click `↻ Retry`. PRISM recognizes it has already reviewed this PR and scopes
the new pass to what changed since - checking whether earlier findings were
addressed, and only skimming the rest for anything newly critical - instead
of reading the whole PR again from scratch. A PR PRISM hasn't reviewed
before (or a retry of a job that never got that far) just gets an ordinary
full review.

---

## Settings

Five checkboxes on the new-job screen, top to bottom:

| Setting | On means | Turn it off when |
|---|---|---|
| **Agentic PR review** | The reviewer agent runs and produces a verdict | You've already reviewed the PR yourself and just want PRISM to sync/merge it - the merge step then treats that as an explicit approval, same as an Approve verdict |
| **Update PR description after review** | Findings are written onto the PR for other reviewers to see | You want the review kept to yourself. Greyed out and forced off automatically when Agentic PR review is off - there's nothing to describe without one |
| **Sync with base branch when diverged** | If a fast-forward isn't possible, PRISM merges the base branch in and retries | You'd rather resolve that yourself |
| **Merge PR** | An approving (or skipped) verdict merges the PR | You want to merge by hand |
| **Dry run - skip writes and merges** | Nothing is written or merged; you just get the verdict | - |

Skipping the review never skips the final independent check before merging -
PRISM always confirms the PR is still open, unchanged, and fast-forwardable
right before it merges, review or no review.

**Use Dry run for your first go.** It gives you the full review with zero risk.

The **Model** picker is optional - leave it alone to use the default.

**Custom instructions**, just below it, is a free-text box - optional, and
empty by default. Anything you write there is handed to the reviewer
alongside its usual workflow, for that job only.

**Your name.** The first time PRISM starts it asks for your name or username,
once. It names the PRISM window (*PRISM - Alex*) and signs every review you run:
the PR description, the Google Chat cards and the document review comments all say
who ran it, so there is a person accountable for what was reviewed. It is a
machine-wide setting kept in `~/.prism/config.json`, so it survives upgrades; change it
any time under **Settings**. If you close the box without answering, PRISM asks again
next time, and reviews run meanwhile carry this computer's login name. On the
command line, `prism config set username "Alex"` does the same, and PRISM asks at a
terminal the first time you run `prism run` / `prism docs` without a saved name
(background jobs are never held up by it).

**Google Chat notifications**, on the Settings screen, are also optional and off
by default. Paste in a webhook URL and click Save once - it applies to
every job from then on, not just the one you're about to run. A verdict card is
posted **only when the reviewer produced a real, parseable verdict** -
Approve, Approve with comments, Request changes, or Block - with the PR
author, verdict, impact, and whether it merged, each marked with a flat icon.
A run that **could not be done because of the request** - the pull request or a
branch isn't there, access to it was refused, the branches conflict, a Jira ticket
or Google Doc can't be read, a document isn't on its branch - posts a **Not reviewed** card instead:
what was asked, why it failed (credentials and home folders taken out) and the job
ID, so whoever asked can fix it. A run whose verdict PRISM couldn't parse, or a
failure of PRISM's own (the engine, the model, this machine's set-up) never posts -
that is for the person running PRISM, and shows in the job. Every card says who ran
the review. Leave the webhook field empty to turn notifications off entirely.

**Document-review alerts** work the same way (a document review that cannot be
done posts a *Not reviewed* card too) and sit in the same Settings card, with
their **own webhook** (so document reviews can go to a different space from pull
requests). When a document review finishes, PRISM posts a compact card: the owner,
the decision as an icon (a tick: work may start; a cross: work may not start), the
reviewer persona (Business Analyst, Architect or QA), who ran it, the comment counts
and the impact (for example `6/10`), the branch (or the backend and frontend branches)
reviewed with each document's own decision icon, a one-sentence note on why, and
whether the comments were committed and pushed. A review that failed outright, or a dry
run, posts nothing. Leave the field empty to turn the alerts off.

**Code-generation integration**, also on the Settings screen, is optional and off by default.
Tick **Accept reviews from a code-generation tool** and PRISM listens (on this machine
only) for pull requests an external code-generation tool (*codegen*) opens. Each one shows up in the
Jobs list marked **via codegen** and is reviewed exactly like one you started
yourself - including the pause that asks you before merging a high-impact
change. If the verdict is *Request changes* or *Block*, PRISM sends the
findings back to codegen, which fixes the PR and resubmits; this repeats up to
five times, then stops for you. When the PR is approved PRISM merges it and
tells codegen. Untick **Merge approved pull requests from it** to
review only and merge by hand. Pressing **Stop** on a codegen job tells codegen it
was stopped. Nothing changes for jobs you start yourself.

**Reviews from the queue**, next to it on the Settings screen, is optional and off by
default. Your team can ask for reviews in Google Chat - *PR review: / - BE: 214 / - FE: 88* for
pull requests, or the *Doc review: / BE: / - Branch: / - Docs:* template for documents, with
optional *Jira:* and *Google Docs:* lines for the requirements - and
a chat bot puts each request on a shared queue. Every colleague whose PRISM has this on
takes requests from it, one at a time and only while their PRISM has room, so the
work spreads across the team. Each request shows up in your Jobs list marked
**via queue** and runs exactly like one you started, with the finished card going to
your webhooks as usual. To set it up:

1. **Settings → Reviews from the queue → Set up…**: paste the **Queue ARN** and the
   **Signing key** your team lead gave you (the key comes offline - never in a chat)
   and Save each. The key is then shown only by its *key id*.
2. Under **Repositories** in the same window, choose your **Working folder** (Browse);
   PRISM lists the git clones in it and suggests which is **Backend** and which is
   **Frontend** - correct them if needed (either may be left as *(none)*), then
   **Save repositories**. Requests from the queue run in these clones. **Check access**
   confirms your AWS sign-in is one of the users allowed on the queue.
3. Tick **Take reviews from the queue**. The status line says when it is waiting,
   running a request, or what is still missing.

Also in Set up:

- **Take**: tick *Pull requests*, *Documents* or both (the default).
  Requests of a kind you don't take are left for colleagues who do. If your team has
  a separate **Document queue**, paste its ARN too: then a client that takes only one
  kind never even receives the other.
- **Your contact**: how colleagues reach you, e.g. your email. It is not shown in the
  chat: when PRISM takes a request it replies in that request's chat thread - *picked
  up by* your name (Settings → Your name) and this machine's name, for example
  `<name> · <machine>`, with the job IDs - so the person who asked knows whom to talk to.
  The finished review cards go to the same thread.
- A document request may name **Jira** tickets and **Google Docs** (a `Google Docs:`
  line with their links); they are read as the requirements, so Jira (Settings → Jira)
  and Google Docs (Settings → Google Docs) must be set up on a PRISM that takes document
  requests. A PRISM that isn't hands such a request back for a colleague's that is.
- Any request (pull-request or document) may carry **notes and decisions**: a
  `Notes:` line (or `Decisions:`, `Instructions:`), which may run over several lines, up
  to the next `BE:`, `FE:`, `Jira:`... line. The reviewer gets them as custom
  instructions - for example `Notes: the PI toggle is out of scope; focus on the
  migration` - and the "picked up" message repeats them. They steer what is looked at;
  they never change the report format, the verdict rules or the merge gates.
- When the review finishes, the card in the thread @mentions the person who asked and
  summarises what was found: the findings by severity, the kinds of issue, and the most
  serious ones.

Untick **Take reviews from the queue** whenever you don't want PRISM to take requests:
it stops taking new ones at once (any already running here finish) and keeps your queue,
key and repositories, so ticking it again is all it takes to start again.

Only requests signed with your team's key are ever run; anything else on the queue is
ignored. Pull requests from the queue are reviewed and described but **not merged**
unless you tick **Merge approved PRs** in Set up, and a merge
into a protected branch still waits for you to approve it. A request
leaves the queue only when its review has finished here (or you stopped it). Closing
PRISM hands any unfinished one back for a colleague's PRISM to take. A request for a
repository you haven't mapped (say, only Frontend is set up and it asks for Backend) is
left for someone who has. Details for whoever builds the bot: `docs/REVIEW_QUEUE.md`.

**Reviewing the same change more than once.** When a PR carries changes PRISM
has already reviewed - a retry, another PR, or the same change on another
branch, even after a rebase or squash - PRISM hands the reviewer its earlier
findings, so the reviews agree. It doesn't matter how your branches are laid out. This memory is a small temporary file on this
machine (PRISM never writes to your repositories); if it has been cleared, or
the earlier review was on another machine, PRISM just reviews afresh.
The reviewer still checks the whole PR; the history is never an approval. If it
finds a problem the earlier reviews missed, it marks it as a **late find**, and
the job log and PR description say so: a fix made now was not covered by the
testing since that review, so test it again. A late Critical or High finding
still blocks the merge; a late Medium or lower one is reported but approves with
comments.

---

## The command line

Everything above also works without the window, which is how you review from
another machine: ssh in and run `prism`.

    cd ~/work/my-service
    prism run 214              review PR 214 of the repository you are in
    prism run 214 -d           the same, in the background (survives logout)
    prism jobs                 what is running      (--all for finished ones)
    prism jobs --find <job id> the job a chat card's job ID belongs to
    prism logs <id> -f         follow a job's output
    prism stop <id>            stop it              (--all stops every one)
    prism retry <id>           run it again with the same settings
    prism ask <id> "…"         ask the reviewer about a finished job
    prism docs docs/spec.md    review a spec in the repository you are in

PRISM reads the repository name and region from the clone's CodeCommit remote,
so the folder you are in is usually all it needs. Options mirror the New job
screen: `--no-review`, `--no-describe`, `--no-merge`, `--no-sync`, `--dry-run`,
`--model`, `--region`, `-i "extra instructions"`. If a folder holds several
clones, say which with `--repo <name>`.

**Reviewing documents from the command line.** `prism docs` is the Document
review tab without the window. It works from where you are: the repository you
are in, on the branch you have checked out.

    prism docs docs/spec.md                          one document, here
    prism docs docs/spec.md docs/decomp.md --branch feat/specs
    prism docs --be docs/spec.md --fe docs/ui.md     backend and frontend
    prism docs docs/spec.md --persona architect      as the Architect (ba, architect, qa, or e.g. ba+qa)
    prism docs docs/spec.md --persona qa --requirements docs/reqs --no-push
    prism docs docs/spec.md --dry-run                review only, write nothing
    prism docs docs/spec.md -d                       in the background

Name documents as you would to a shell (relative to where you are, absolute, or
from the repository root). With `--be` / `--fe`, PRISM finds the two clones under
the folder by their names (`…-backend`, `…-frontend`) and asks you to say which
is which with `--be-clone` / `--fe-clone` when the names do not tell it - it
never guesses. `--commit/--no-commit` and `--push/--no-push` are the stages;
`--persona` picks who reviews and `--requirements DIR` optionally points at the
requirements folder (without it the documents are reviewed against the codebase
alone). The review shows up as a
job like any other: `prism jobs`, `prism logs <id> -f`, `prism stop <id>`, and
`prism retry <id>` for an incremental re-review after the author's edits
(`--persona qa` reruns it as another reviewer role). Wherever a command takes a job
id, the job ID from a chat card works too (for jobs started since v7.2 they are the
same).
`prism ask <id> "why is DR-2 a blocker?"` asks the reviewer about it. The full
list of flags is in `man prism`.

**Saved defaults** live in `~/.prism/config.json`. Set them once:

    prism config set region eu-west-1
    prism config set merge no
    prism config set requirements docs/requirements   (document reviews)
    prism config set push no                          (commit, but do not push)
    prism config                show them

A flag on the command always wins over a saved default.

**The model** each kind of job starts with is a saved default too. Pick them in
**Settings → Default models** (desktop jobs, queue requests, command line), or with `prism config set
model <id>` for the command line, `prism config set gui.model <id>` for jobs you start
in the window, and `prism config set queue.model <id>` for requests from the queue. A queued document
review uses your own scrutiny default (`queue.scrutiny`, else `scrutiny`); a chat request
cannot choose it.
Unset, `gui.model` is PRISM's built-in default (`opencode/big-pickle`) and `queue.model`
follows `gui.model`: every job in the window - from the queue and the code-generation link
included - runs on a named model, and the job page shows *Default model (<name>)* rather
than leaving you to guess. On the command line an unset `model` leaves the engine's own
default. Picking a model on a job still wins.
`prism config set username "Alex"` sets the name reviews are signed with, and
`prism config set docs-webhook <url>` the document-review alert webhook (`webhook` is
the pull-request one).

**Reading results from a script.** `prism jobs --all --json` prints one object per
job. Besides its state it has a `reviewer` (who ran it) and a `findings` array - the
review's findings as data, `[]` until a review has been delivered. Every finding has
the same keys:

    {
      "id": "F1",                      "DR-3" for a document
      "kind": "pr",                    "pr" or "document"
      "category": "high",              critical | high | medium | low | nit  (pull request)
                                       blocker | major | minor | suggestion (document)
      "type": "Security",              the reviewer's own label, "" if none
      "description": "…",
      "late_find": false,              true for a PR finding missed by an earlier review
      "persona": null,                 ba | architect | qa for a document
      "traceability": {
        "repo": "my-service",          "pull_request": "214",
        "branch": "feature/x",         "target_branch": "main",
        "commit": "9f2c…",             "path": "src/auth.py",   relative to the repo root
        "line": 42,                    "line_end": null,
        "section": null,               heading inside a document
        "role": null                   "BE" | "FE" | "repo" for a document
      }
    }

A value that does not apply is `null`, so no key is ever missing.

**Questions.** In a terminal, PRISM asks you where the desktop app would show
its question box. A detached job has nobody to ask, so it takes the cautious
answer: it does not resolve a conflict and does not confirm a high-impact merge.
A document review can also stop to ask you which of two requirement folders is
authoritative, say; in a terminal you answer there, and a detached run carries on
without an answer.

**In the desktop app.** The **CLI jobs** button in the header opens a list of
jobs started from the command line, with **Stop** and **↻ Retry**. Click a job
to open its page: the full conversation, updating live while it runs (the same
text `prism logs -f` prints), with the verdict once it finishes. The status
pill counts desktop and CLI jobs together; hover over it to see the split.

---

## Stopping and closing

**`Stop`** ends a job at any point and returns it to idle. It's safe: PRISM
checks between steps, so it won't interrupt a merge halfway. (An AWS call
already sent may still complete - the conversation panel will show it.)

**Closing the window asks first only while a job is running**, since closing stops
it. Finished jobs are saved and come back next time (see **Jobs are kept**); a
stopped one comes back ready to retry. The prompt defaults to staying open.

---

## Safety

PRISM is deliberately cautious:

- It merges **only** on ✅ or ⚠️ verdicts, and only if the PR is still open.
- **A review that didn't read your code never counts.** If PRISM can't get the
  pull request's code (for instance the fetch from CodeCommit fails), or the
  reviewer reports that it couldn't read the diff, the job fails with an error
  instead of showing a verdict. Nothing is written to the pull request, nothing is
  merged, and it is not recorded as reviewed. Fix the cause and press **Retry**.
- It uses **fast-forward merges only** and never force-pushes.
- If a sync hits conflicts, PRISM never picks a side for you. It backs the
  merge out, shows you each conflict, and asks which version to keep.
- It refuses to sync when your working copy has uncommitted changes, and it puts
  you back on your original branch when it's done.
- AWS errors are shown exactly as AWS reported them. PRISM never tries to fix
  your credentials.
- **The reviewer reads your code; it never runs it.** It can't run a pull
  request's tests, builds or installers, can't create virtualenvs or containers,
  and can't commit, push or merge. (A PR's code is untrusted, and running it was
  what made some reviews very slow.)
- **PRISM only reviews - it never writes to a repository.** Its memory of earlier
  reviews is a small temporary file outside any repo, and the code-generation
  integration never adds a file, branch or commit.
- **The code-generation integration is off by default and local to your
  machine.** It can ask PRISM to merge *less* than you allow, never more; it can't
  skip the review, change the model or bypass a check, and the confirmation
  before merging a high-impact PR still asks **you**. It stops after a fixed
  number of rounds on one PR and hands over to you.

---

## If something goes wrong

| What you see | What it means |
|---|---|
| `Review engine is not installed or not on PATH` | Install `opencode`, or make sure it's on your PATH |
| `AccessDenied` or an expired token | Log in to AWS again, then re-run the job |
| `⏳ Still working - 3m10s since the reviewer last reported` | Normal. Models sometimes pause for minutes between steps. PRISM keeps waiting and only stops a review that has been silent for 10 minutes or has run for 45 |
| `(partial review)` next to a verdict | The review had to be stopped (the model stalled or ran out of time) and reported what it had covered. Its findings are written. PRISM asks a person whether to merge on what was reviewed (you can say no); it never merges one by itself. Retry the job to finish it instead |
| `The review did not finish` | The model gave no usable answer even when asked to wrap up. Nothing was changed on the pull request. Retry - the model's provider may be slow right now |
| `The review did not examine this pull request …` | The reviewer couldn't read the changes (usually a failed `git fetch`, expired credentials, or a blocked shell), so there is no verdict. Nothing was written or merged. Check `git fetch origin <branch>` works in the clone, then press **Retry** |
| `PRISM could not fetch the pull request's branches … nothing to review` | The fetch failed and the clone doesn't have the PR's latest commit. The review never started. Fix the connection or credentials, then **Retry** |
| `ℹ Nothing to review - this pull request is already merged …` | The PR's branch is already part of the destination, and CodeCommit's record no longer shows its changes, so PRISM stopped without spending a review. Nothing was written or merged. (If CodeCommit still records the PR's own commits, PRISM reviews those instead, and says so) |
| `Bundled agents missing: /tmp/_MEI…` | PRISM's temporary unpacked files were removed while it was open. Quit PRISM and start it again. From v5.2 PRISM restarts itself cleanly in that situation and keeps a saved copy of its agents, so this should not recur |
| PRISM is slow to start on Linux, or you can't type through your input method (ibus, fcitx) in its fields | PRISM turns off X11's input method, because waiting on it for every part of the window made PRISM take a minute or more to start. Plain typing, shortcuts and pasting work as usual. If you need to compose text through an input method (Chinese, Japanese, Korean, some Indic layouts), start PRISM with `PRISM_INPUT_METHOD=1` set: it then starts more slowly on some desktops |
| `Could not parse a verdict` | The reviewer didn't produce a clear verdict. Check the conversation, try a different model, run it again |
| `Backend and Frontend point to the same clone` | Pick two different clones in Repository mapping |
| A conflict appears in the question panel | Choose `Keep current` or `Take incoming` for each one, or `Abort sync` to stop and leave your clone untouched |
| `… is already being reviewed` | That PR already has a job. Open it from the list |
| Working clone has uncommitted changes | Commit or stash them, then re-run |
| Model list is empty | PRISM couldn't list models; runs will use the default |
| Settings says the integration **could not start** | A fixed port is already in use or `~/.prism` isn't writable. Untick it and tick it again; the integration stays off, nothing else is affected |
| The code-generation tool never submits a PR | The integration is off, PRISM wasn't running, or the tool isn't set up for it. The tool retries for a while, then tells its own session |
| A job *via codegen* sits at **Needs input** | The reviewer or the high-impact merge confirmation is waiting for **you**, same as any job |
| "Review round limit" / PR handed back to you | The PR used all its automatic rounds without being approved. Review it by hand |
| A *late finding* warning | A problem an earlier review missed. The fix hasn't had the testing that followed that review, so test it again |

---

## Good to know

- **PRISM is an AI and can make mistakes** - the faint line at the bottom of the
  window says so. Its verdicts and findings are a strong second opinion, not the last
  word: check what it finds before you act on it.
- **Jobs survive a restart** until you remove them (see **Jobs are kept**). Also kept
  under `~/.prism/`: your settings (your name, the two Google Chat
  webhooks and the code-generation integration), and a local record of which
  commit PRISM last reviewed on each PR (what makes retrying a job - see
  **Retrying a job**, above - faster instead of starting over). A third, short-lived
  thing lives in your system's temporary folder, not under `~/.prism/`: PRISM's
  memory of what it concluded about earlier reviews, used for **Reviewing the same
  change more than once**. The system may clear it at any time; PRISM then just
  reviews afresh.
- Each job keeps the last 5,000 lines of its conversation.
- Every job takes a snapshot of its settings when it starts, so changing the
  form afterwards never affects a job already running.
- The reviewer itself can't merge, approve or push. Every write goes through
  PRISM, under the settings you chose.

---

## Help and version

This manual is built into the application: click **`?  Help`** in the top
right to read it without leaving PRISM. Help holds only the manual (and *Check for
updates*); everything you set up - your name, webhooks, tokens, Jira, Google Docs, the
code-generation link, the review queue, notifications and default models - is under
**Settings**, next to it. Instruction files and the defaults of new jobs are a project's:
**Projects → Edit**.

The version sits in the **bottom-right corner** of the window. Clicking it
opens this manual too.

---

## Keeping PRISM up to date

**PRISM checks once, quietly, when it starts.** If you're already on the
latest version, nothing happens - no popup, nothing to dismiss. If a newer
version exists, the same "update available" screen described below opens on
its own.

You can also check any time yourself: open **`?  Help`** and click **`Check
for updates`**.

- **You are up to date** - nothing to do.
- **A newer version exists** - you will see the version number and its release
  notes (written by hand for each release, not a raw commit list), and can
  choose **`Download and install`** or ignore it.

If you install, PRISM downloads the build for your operating system, checks it
against the checksum published alongside it, replaces itself, and offers to
restart. The previous version is kept next to the new one until the next
launch, so a failed update can never leave you without a working copy.

Two things to know:

- **Updating needs a restart**, and PRISM keeps nothing on disk. It will
  refuse to update while any job is running or queued - finish or stop them
  first.
- **If you run PRISM from source** (`./run.sh`), there is nothing to replace.
  Use `git pull` instead; the Help screen says so rather than offering a
  download.

Nothing is sent to GitHub except the request for the release list - whether
that check happens on its own at startup or because you asked for it.

---

For the full technical specification, see
[`docs/requirements/PRISM.md`](requirements/PRISM.md).
