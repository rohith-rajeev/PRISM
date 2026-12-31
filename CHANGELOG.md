# Changelog

What changed in each release, for people using PRISM - not a commit log.
This file is what the in-app "check for updates" screen shows for a new
release, so keep entries short and about what you'd actually notice.

## v10.2.2

Stability fixes.

- **The "Review request picked up" message no longer goes missing** after a passing
  problem. If Google Chat is busy or the network drops for a moment, PRISM tries
  again for a couple of minutes, and the queue activity now says why a post failed.
- An unexpected error while posting can no longer stop PRISM from keeping the
  requests it has taken reserved.

**Fetch a teammate's job by its job ID**

- Search for a job ID that is not on your machine and press **Request this job
  from the team**. The PRISM that ran it answers, usually within about 30 seconds,
  while you carry on working.
- Answers arrive with their own notification tone on a new **Requested jobs** tab:
  verdict, findings, output and a chat about the job. The copy is read-only.
- While PRISM is open it shares a job you have when a teammate asks for it by ID,
  and tells you who asked. Turn this off under Settings → Reviews from the queue
  (**Request and share jobs by job ID**).
- Uses the queue ARN and signing key you may already have saved, so there is
  nothing new to set up. Everyone involved needs this version, and your team needs
  the job mailbox ([docs/JOB_REQUESTS.md](docs/JOB_REQUESTS.md)).

## v10.2.1

**Fetch a teammate's job by its job ID**

- Search for a job ID that is not on your machine and press **Request this job
  from the team**. The PRISM that ran it answers, usually within about 30 seconds,
  while you carry on working.
- Answers arrive with their own notification tone on a new **Requested jobs** tab:
  verdict, findings, output and a chat about the job. The copy is read-only.
- While PRISM is open it shares a job you have when a teammate asks for it by ID,
  and tells you who asked. Turn this off under Settings → Reviews from the queue
  (**Request and share jobs by job ID**).
- Uses the queue ARN and signing key you may already have saved, so there is
  nothing new to set up. Everyone involved needs this version, and your team needs
  the job mailbox ([docs/JOB_REQUESTS.md](docs/JOB_REQUESTS.md)).

## v10.1.10

Stability updates.

- **Custom instructions when you retry.** The Retry pop-up now has an optional box for
  custom instructions, filled in with the job's current ones. What you write guides the
  next run of that pull request or document review; clear it to run without any.

## v10.1.9

Stability updates.

- **Long findings lists scroll.** The findings panel beside the output now shows a thin
  scrollbar when there are more findings than fit, and scrolls with the wheel or trackpad.

## v10.1.8

Stability updates.

- **The job page fits small screens.** Each card on a job's page - details, reviewer role,
  result, the model and the steering note - has a header you click to close or open, so
  the output and the findings can have the room on a short screen. Everything starts open
  except the model and the steering note. A closed card keeps a one-line summary (the
  model, the role, the verdict and impact), and the title and the Stop / Retry buttons
  always stay. PRISM remembers what you closed.

## v10.1.6

Stability updates.

- **A review that was cut short asks you instead of stopping.** If the model stalled or ran
  out of time, PRISM now asks a person whether to merge on the findings it has, rather than
  only suggesting a retry. Say no, or have nobody to ask, and nothing is merged.
- **PRISM remembers your working folder** across restarts, so you no longer pick it again.
- **Chat results are easier to act on.** The card summarises the findings by severity and
  kind of issue, lists the most serious ones, and @mentions the person who asked.
- **Notes with a review request.** Add `Notes:` to a chat request and the reviewer uses it
  as custom instructions.
- **A tidier job page.** Job details are laid out one fact per line with icons, for pull
  request and document reviews alike.

## v10.1.4

Stability updates.

- **Incremental reviews check the latest Jira tickets and Google Docs.** A retry or a
  later review read the ticket fresh but was told to rely on the earlier review, so a
  contradiction the BA had since fixed in Jira stayed open. Each review now records which
  version of every ticket and Google Doc it read; the next one is shown exactly what
  changed in them and re-checks the earlier comments against the fresh copy. A comment
  the update answers is marked Resolved.
- Jira and Google Docs are always asked for the current version, never a cached copy.

## v10.1.3

The v10.1.2 feature, published: v10.1.2's Windows build stopped in its own test run (a
test left a closed window to be cleaned up on another thread), so v10.1.2 itself was
never released. Everything listed under v10.1.2 below is in this version.

## v10.1.2

- **Retry asks how to run the job again.** `↻ Retry` opens a window that starts on what
  the job used: pick another **model**, switch the **steps** on or off (the New-job
  form's checkboxes: review, update the PR description, sync, merge, dry run; for a
  document review commit, push, dry run) and, for a document review, the **reviewer
  roles**. A line says what the run will do. To merge a pull request whose findings you
  accept, untick **Agentic PR review** and keep **Merge PR**: PRISM syncs if needed and
  merges without reviewing again (a protected branch or a large change still asks a
  person first). The choices stay with the job for later retries.

## v10.1.1

The v10.1 fixes, published: v10.1's Windows build stopped on a test that only applies
on Linux, so v10.1 itself was never released. Nothing else changed. Everything listed
under v10.1 below is in this version.

## v10.1

A stability hotfix for slow starts and memory on Linux.

- **Starts in about a second on Linux.** On X11 and Xwayland, Tk waited on the input
  method (ibus, fcitx) for every part of the window it drew: up to a quarter of a second
  each, so PRISM could take a minute or two to show your jobs, freeze while a review
  request from the queue was being added, and feel laggy throughout. PRISM no longer uses
  the X input method. Typing, shortcuts and pasting are unchanged. If you compose text
  through an input method, start PRISM with `PRISM_INPUT_METHOD=1`.
- **Less memory on Linux.** The Linux build unpacks itself into the temporary folder,
  which most Linux desktops hold in memory, and a PRISM that was force-quit or crashed
  left that copy behind until the next reboot (about 60 MB each). PRISM now removes the
  copies no running PRISM is using, a few seconds after it starts. The Linux build is
  also smaller (debugging symbols are left out), so each start unpacks less.
- **Review requests from the queue** are taken as soon as they arrive again: the queue is
  read in the background, but its requests become jobs in the window, so a window stuck
  starting up held them back. And a request held by a PRISM that was force-quit or
  crashed goes to another reviewer after at most 5 minutes, not 15: a running PRISM now
  renews its hold every minute, with a shorter hold each time.

## v10.0

- **Projects.** A project is the level above your jobs: the folder holding your repository
  (a mono-repo) or your repositories side by side (backend and frontend). Create one with
  **Projects → + New project** and pick the folder. PRISM finds the repositories, which one
  is the backend and which the frontend, and the instruction files in them (`AGENTS.md`,
  `CLAUDE.md`, `PROJECT.md`, coding guidelines and the like). Untick any that are not
  rules, or add more. Every pull-request and document review in the project enforces those
  files. A project also holds the defaults its new jobs start with: model, region, stages,
  custom instructions, reviewer roles, scrutiny, requirements. Each job can still change
  them. The jobs list shows one project's jobs (click **PROJECTS** above it to switch), and
  **New job** starts already set up for that project. Jobs you had before are listed in
  your first project. A command-line job in a project's repository uses that project's
  instruction files too.
- **Every finding has its own ID**, like `P-AC2D5`. The findings panel lists each one as
  `[P-AC2D5] Scalability`, the same ID is shown on the finding's line in OUTPUT, and it
  is in `prism jobs --json` (`uid`) and in what the live chat knows about the job. The
  same finding keeps its ID when the same pull request or document is reviewed again.
- **Clicking a finding goes to the right place.** Findings that start alike ("Non-compliance
  with …") or whose text was spaced differently no longer jump to the wrong line, or
  nowhere.
- **Smoother on Linux.** The jobs list no longer flashes while reviews run, and the mouse
  wheel scrolls lists wherever the pointer is, including over a job's row.
- **Starts faster.** The window opens complete instead of drawing itself piece by piece,
  and pages you have not opened yet (Settings, the new-job form, a project's page) are
  set up when you first open them, not at every start: PRISM puts about a third as many
  windows on screen at start as v9.9 did.
- **Queue requests use the default model**, and the model picker names it:
  *Default model (opencode/big-pickle)* instead of just "Default model".
- **Settings.** Everything you set up now lives under the new **Settings** button: your name,
  webhooks, the GitLab token, protected branches, Jira, Google Docs, the code-generation
  link, the review queue, and **Notifications** (now a section of the page, not a pop-up),
  plus a new **Default models** section, which picks
  the model for desktop jobs, queue requests and the command line (the `config.json` keys
  still work). **Help** now holds only the user manual (and *Check for updates*).
- **You choose the project instruction files**, per project (above). A file they point to
  is read too. A job outside every project honours `AGENTS.md`, or what
  `prism config set instruction_files` says.
- **Invasive operations follow the project's own rules.** A new GSI, a DynamoDB `Scan` or
  another invasive change is still Critical by default. When the repository's chosen
  instruction files allow or require it, the review follows them instead of blocking it
  blindly. What one project allows is never applied to another, and security hazards have
  no such exception.

## v9.9

- **Coding-guideline findings are graded by their impact.** Breaking a process or hygiene
  rule - a commit message or branch name in the wrong form, formatting, documentation
  conventions - is now Medium on a pull request (Minor on a document) and no longer
  blocks approval on its own. A breach that changes behaviour or quality is still High
  (Major on a document).
- **Invasive operations are always Critical.** A DynamoDB `scan()`, adding or changing a
  GSI or LSI, changing a table's keys, replacing a table, migrations that rewrite or lock
  large tables, and deleting stateful infrastructure are flagged Critical wherever they
  appear (a Blocker in a document), whether or not the project's guidelines mention them.

## v9.8.2

- **Notification tones.** PRISM now notifies you when a review request is picked up
  (from the review queue or a command-line job), as well as when a job needs your input,
  and each event has its own short tone. Choose from eight tones made for PRISM (Prism,
  Refract, Spectrum, Facet, Beacon, Lumen, Halo, Apex) or none, and play one before you
  pick it.
- **Help → Notifications…** is the new place for these settings, including a switch to
  turn PRISM's desktop notifications off altogether, and a button to send a test.

## v9.8.1

- **Clicking a finding in the panel no longer closes PRISM.** Jumping to a finding used a
  text search that could crash the app on output containing emoji. Clicking through any
  number of findings is now safe, and memory use stays flat.
- Incremental pull-request reviews are asked more firmly to list the earlier findings,
  so the ones that are fixed turn green in the panel.

## v9.8

- **Findings at a glance.** When a review finishes, a narrow panel on the left of the
  OUTPUT section lists its findings grouped by severity, each with a coloured dot for its
  status: open, partly resolved, resolved or withdrawn. Hover a finding to read it, click
  it to jump to it in the output. Document reviews have a selector on top of the panel to
  pick the reviewer role (BA, Architect, QA) whose findings are shown.
- Incremental pull-request reviews now say which earlier findings were addressed, so the
  panel can show them as resolved.

## v9.7.3

- **No email address in the chat when a review is picked up.** The "picked up by"
  message no longer shows the reviewer's contact email in brackets after their name. It
  still says who picked the review up and on which machine.

## v9.7.2

- **Commit messages are read correctly in compliance checks.** The reviewer could mistake
  a commit's author for part of its message (the author's name was read as a prefix
  before the task id) and wrongly flag it against a commit-message rule. The author is
  now shown separately, and commit-message and branch-name rules are checked against the
  exact text.

## v9.7.1

- **Reviews follow your project's own instructions.** PRISM reads the instruction files in
  the repositories you select (backend, frontend or both): `CLAUDE.md`, `AGENTS.md`,
  `project.md`, `projects.md`, Copilot/Cursor/Amazon Q rules, `CONTRIBUTING.md` and any
  coding guidelines or conventions file. Pull requests and decomposition documents are
  checked against them, and anything that does not follow them is flagged as a
  non-compliance: High on a pull request (changes requested), Major on a document.
- **Critical security and scalability hazards are always flagged**, even when no project
  file mentions them: for example a DynamoDB `Scan` on a request path, N+1 or unbounded
  queries, missing pagination, injection, missing authorization or wildcard IAM.

## v9.7

- Stability updates.

## v9.6

- Stability updates.

## v9.5

- **A review that fails goes back to the queue.** When a queued pull request fails on your
  machine for a reason of its own (the engine, the clone, the network), PRISM puts the
  request back for another colleague's PRISM and tells the requester in the thread. Your
  PRISM does not run it again. If nobody else is online it waits in the queue for the next
  PRISM that comes up. A failure caused by the request itself (a pull request or branch
  that is not there, access refused) still ends it, as before.
- **Far fewer requests reach the dead-letter queue.** Requests this PRISM cannot take are
  handed back for longer each time (up to 15 minutes), and the receive limit is meant to
  be set to the maximum (1000): see *When a request reaches the dead-letter queue* in
  `docs/REVIEW_QUEUE.md`, which lists every case.
- **A chat request no longer chooses the scrutiny.** Queued document reviews use your own
  default: `queue.scrutiny` in `config.json` (`prism config set queue.scrutiny deep`), else
  the `scrutiny` default.

## v9.4

- **Scrutiny level for document reviews.** Each reviewer role (Business Analyst,
  Architect, QA) has its own level, set on the New document review form (click a role's
  button to step **Shallow → Medium → Deep**; Medium is the default). *Shallow* asks "is it
  safe and buildable?", *Medium* "is it correct, complete and consistent for the stated
  scope?", *Deep* "leave nothing unexamined". The level only changes how much detail is
  pursued: security, scalability, stability and the project's documented standards are
  reported as blockers at every level, and timelines, owners and sign-offs are never
  raised. Findings now also say what they fail against. Also `prism docs --scrutiny deep`
  (or `ba=deep,qa=shallow`), `prism retry <id> --scrutiny …`, `prism config set scrutiny …`,
  and an optional `scrutiny` in a queued request. Pull-request reviews are unchanged.
- **The conversation names the model that is running.** A line such as
  `Model running: github-copilot/claude-sonnet-5.5` appears in a job's output and in
  `prism logs`, also when you did not pick a model and the engine's default is used. It is
  not added to the Google Chat cards.
- **When a job last ran.** Every job in the lists (pull-request, document and command-line
  jobs) and on its details page shows, in faint type, when it last ran: "27 mins ago",
  "2 days ago", "1 week ago". A running job says "started 3 mins ago"; a retry starts the
  clock again.

## v9.2

Stability updates for reviews from the queue.

- **You hear back when a request will not run.** A request that expired before anyone
  took it, or is malformed (for example an invalid branch name), used to vanish without a
  word. PRISM now says so in the request's chat thread. So does a request that no
  PRISM could take (nobody set up for that repository, or for Jira / Google Docs) once
  it is close to being dropped, so a "no answer" is no longer silent.
- **Fewer requests lost to the dead-letter queue.** A request this PRISM cannot take now
  goes back for longer each time it comes round, instead of every two minutes, so a
  colleague who is busy with a long review is not skipped by the queue's receive limit.
- **A failed start no longer wedges the queue.** If a request could not be started
  (for example the jobs folder was not writable), it was held and renewed for ever and
  this PRISM stopped taking requests. It is now handed back at once.
- **No endless delete retries.** A finished request whose hold had lapsed was retried
  every 15 seconds for ever; PRISM now stops when the queue says the hold is gone, or
  after an hour. A message that comes round again while still being reviewed here is
  recognised as the same request instead of being counted twice.

## v9.1

- **A Google Docs link to one tab reads that tab.** A link with a tab in it
  (`…/edit?tab=t.…`, what Google Docs gives you for a tab) reads that tab and the tabs
  nested under it - nothing else in the document. A link without a tab reads the whole
  document. PRISM keeps every link exactly as you pasted it. Note that the address bar
  usually shows the first tab (`?tab=t.0`); for the whole document, use
  *Share → Copy link*, or remove the `?tab=…` part yourself.
- **A desktop notification when a pull request needs you.** When a PR waits for your
  approval to merge (a protected branch, a high-impact change, a merge without review)
  or for an answer (a merge conflict, a question from the reviewer), your system shows a
  notification, and again every 10 minutes for the next hour until you answer. It
  works the same from the command line.

## v9.0

- **Requirements from Google Docs.** Paste Google Docs links next to the Jira ID on a
  document review, and PRISM reads each document just before the review and checks
  your documents against it, with Jira tickets and a requirements folder if you give
  them. Read-only: PRISM asks Google only for permission to read, and signs in as the
  Google email you enter. Set it up in **Help → Google Docs…**. Also
  `prism docs --gdoc <link>`, and a `Google Docs:` line in a queued request.

## v8.4

- **One message when a review is picked up, none before.** The chat bot no longer posts
  a "Review request queued" card. The PRISM that takes the request posts a single
  *Review request picked up* card in its thread instead, with everything the old card
  had (what is reviewed, who asked, the reference) plus who is reviewing it, on which
  machine, and the job IDs. Then the verdict, as before.
- **A reminder that PRISM is an AI.** A faint line at the bottom of the window says
  PRISM can make mistakes, so check what it finds.

## v8.3

- **Stronger pull-request reviews.** Every changed file is reviewed - none is skipped
  to save time - and each change is checked against the existing codebase, security,
  performance and scalability. If the reviewer reports a file it did not cover, PRISM
  sends it back for the rest; a review that still doesn't cover every file is marked
  partial and never merged.
- **Jobs are kept.** Jobs - verdict, output and conversation - are saved in
  `~/.prism/jobs` and come back when you reopen PRISM; a job's ID from a chat card
  finds it even when it is no longer in the list. The **×** on a job deletes it from
  disk too, and the new **Clear all** removes every finished job of the tab in one
  click. Closing PRISM only asks when a job is still running.
- **Lighter on memory.** Finished jobs' output stays on disk until you open them, and
  only the latest jobs are loaded at start.
- **Requirements from Jira.** Give a **Jira ID** (or several) next to the requirements
  folder - either one is enough - and the document is reviewed against the ticket.
  Read-only; set it up in **Help → Jira**. Also `prism docs --jira ABC-123`, and in
  document requests from the queue.
- **Failed runs are told to the chat.** When a review can't be done because of the
  request - the pull request or branch isn't there, access is refused, the branches
  conflict, a Jira ticket can't be read - the review webhook gets a **Not reviewed**
  card with the reason and job ID (in the request's thread, for the queue). Failures
  of PRISM itself still stay out of the chat.
- **Who picked it up.** When your PRISM takes a request from the queue it replies in
  the request's chat thread with your name, contact and machine and the job IDs, and
  the finished cards follow in the same thread. Set your contact in Set up.
- **Take only one kind.** Set up → **Take** chooses pull-request reviews, document
  reviews or both; an optional **Document queue** keeps the two apart.
- **Two jobs always working.** A job waiting for you (a question, or a merge into
  a protected branch to approve) no longer holds one of the two running slots, so
  the next job starts instead of sitting queued.
- **Default models.** `gui.model` and `queue.model` in `prism config` (or
  `~/.prism/config.json`) choose the model jobs start with in the window and from the
  queue, as `model` already did for the command line.

## v8.2

- **Merges into main and master always wait for you.** PRISM no longer merges a pull
  request into `main` or `master` on its own, whatever the verdict, score or settings -
  including auto-merge for queue and codegen requests. The job asks you to approve the
  merge, and it is merged only on *Proceed*; with nobody to ask, it is not merged.
- **Protect your own branches.** Add more branches that get the same rule in **Help →
  Protected branches** - comma-separated names or patterns such as `release/*`. `main`
  and `master` are always protected and cannot be removed.
- **Switch the queue off and on.** Unticking **Take reviews from the queue** stops PRISM
  taking new requests (ones already running finish) and keeps your queue, key and
  repositories, so ticking it again needs no setting up.

## v8.1

- **Reviews from the queue.** Your team can ask for pull-request and document reviews
  in Google Chat, and every designated colleague's PRISM takes them from one shared
  queue as it has room - so many reviews run in parallel across the team. Off by
  default: set it up in **Help → Reviews from the queue → Set up…** with the queue ARN
  and the signing key your team lead gives you. Only signed requests ever run; pull
  requests from the queue are not merged unless you allow it. Nothing changes if you
  leave it off.
- **Choose the repositories in Set up.** *Reviews from the queue → Set up…* now has its own
  working folder and Backend / Frontend clone pickers, so the queue knows where to run
  requests without a trip to the New job screen first.
- **Region from the clone.** On New job → Pull request, the AWS region is taken from the
  clone's CodeCommit remote when it names one, and the Region field only appears when
  it is needed.
- **Fixed:** the Set up window no longer draws its status text over the fields and
  buttons; the signing key's full key id is shown.

## v8.0

- **Reviews from the queue.** Your team can ask for pull-request and document reviews
  in Google Chat, and every designated colleague's PRISM takes them from one shared
  queue as it has room - so many reviews run in parallel across the team. Off by
  default: set it up in **Help → Reviews from the queue → Set up…** with the queue ARN
  and the signing key your team lead gives you. Only signed requests ever run; pull
  requests from the queue are not merged unless you allow it. Nothing changes if you
  leave it off.

## v7.2.7

- Stability updates.

## v7.2.6

- Performance fixes and stability updates.

## v7.2.5

- **Reviewer roles are now a multi-select.** The separate *Comprehensive* button is gone:
  Business Analyst, Architect and QA are toggles, all three on by default. Turn any off for
  a combination - BA + Architect, Architect + QA, BA + QA - or keep just one. The picked
  roles review in parallel and each writes its own section, as before. The chat card still
  says *Comprehensive* for all three (or names the combination) and lists each role's
  outcome. Set the starting combination with `prism config set persona ba+architect`;
  `--persona` takes the same form.

## v7.2.4

- **New reviewer role: Comprehensive - now the default.** One job reviews the document as
  the Business Analyst, the Architect and QA, and writes all three reviews to it - each as its own
  section, with its own comments, decision and follow-ups, exactly as three separate jobs
  would. The three reviewers run in parallel; their reviews are then written to the document
  one after another (Business Analyst, Architect, QA), so the sections never clash and the
  comment numbers follow on. A re-review follows up each role's own comments.
  The chat card lists each role's outcome on its own line (decision, comments, impact)
  under *Reviews by role*; the card's overall decision is the worst of the three.
  It is the first choice under Reviewer and the default for `prism docs`; pick Business
  Analyst, Architect or QA for a single review.

## v7.2.3

- **New document decision: 🟠 Manual approval needed.** A document with no Blocker or Major
  comment open is no longer rejected just because the change is large or its impact is 7/10
  or more. It is marked *Manual approval needed - a person decides whether work may start*:
  in the document's review section, on the chat card, in the job list (in amber) and in
  `prism jobs`. Open Blocker or Major comments, or a review cut short, are still
  Request changes; a run is Manual approval needed if any document is and none is
  Request changes.

## v7.2.2

- **The job chat reads the documents themselves.** For a document review, every question is
  answered from the text of the reviewed documents (as they were reviewed, without PRISM's
  comment section) and of the requirement files - Word, PDF and Excel included - next to the
  comments made against them. It names the document and section, and says so when the text
  doesn't contain the answer instead of guessing. A very long document is cut in the
  question, and the chat can open its full text.
- **The chat remembers the conversation.** Follow-up questions ("why is that one a
  blocker?") are read with the earlier questions and answers, so they stay on the same
  thread. Earlier answers are only context: the facts still come from the job and its
  documents. `prism chat` remembers too, and shares the conversation with the desktop for a
  command-line job; `prism chat <id> --new` starts over.

## v7.2.1

- **The document-review form keeps your reviewer role and model.** A new request still
  starts with an empty owner, documents, requirements, instructions and stages, but the
  reviewer role and model you last used stay selected, like the working folder.

## v7.2

- **Every job has a job ID you can search for.** Ten hex characters (like `3f9c2a71be`),
  kept for the life of the job - a retry keeps it. It is at the bottom of every chat card
  (pull request and document review), on the job's row and page, and in its output. Type or
  paste it into **Search by job ID** above the jobs list (Ctrl+F) to find that job. In a
  terminal: `prism jobs --find <job id>`; it works wherever a command takes a job id.
- **Pull-request reviews and document reviews are listed apart**, on a tab each, in the
  jobs list and in CLI jobs.
- **High-impact and large changes ask you again instead of being blocked.** A pull request
  with an impact of 7 or more, including every large change (still raised to at least 8/10),
  keeps the reviewer's verdict and waits for you to approve the merge. The chat card flags it
  in a note: the change, and whether a person approved the merge. With nobody to ask (a
  detached run) it is not merged. A large document review is still Request changes.
- **Security standards, on top of every review.** Pull requests and documents are also
  validated against OWASP ASVS, the OWASP Top 10, the CIS AWS Foundations Benchmark / AWS
  Foundational Security Best Practices and NIST SSDF. The review itself is unchanged; the
  report adds one conclusion per standard, written into the PR description or the
  document's Coverage. A standard left out is named in the output.
- **Rerun a document review as another reviewer role.** On a finished document review's
  page, pick Business Analyst, Architect or QA next to the model, then Retry. In a terminal:
  `prism retry <id> --persona architect`.
- **The document-review form starts empty every time.** Nothing carries over from the last
  request - the owner above all - whether you start a review or open a new job. Only the
  working folder stays.
- **Clearer file buttons.** "Browse repository…" picks documents in the selected clone,
  "Select Files" adds files from anywhere. The file chooser now lists Word, PDF and Excel
  files too (it used to show only text and Markdown, so a folder of .docx specs looked
  empty). Dragging files onto the form is no longer offered.

## v7.1

- **GitLab merge requests.** PRISM reads the host from the clone's remote: a CodeCommit remote
  is reviewed as before, a GitLab one (gitlab.com or your own server) as a merge request - same
  stages, same gates, findings in the description, and a fast-forward merge only (never a squash,
  a merge commit or a force-push; a project that cannot fast-forward stops before merging). Save
  a GitLab token under Help or with `prism config set gitlab_token`; the AWS CLI is not needed for
  GitLab. Merge requests from forks are not reviewed.
- **A very large or expensive change is never approved.** Every review now says whether the
  change is normal or large. A large change scores at least 8/10, is Request changes, and is never
  merged - no confirmation can turn it into one. A normal change with an impact of 7 or more still
  waits for you to confirm, as before.
- **A document review now ends in Approve or Request changes - nothing else.** Any open Blocker
  or Major (or a large change, or a review cut short) is Request changes: work may not start.
  Minor comments and suggestions are still written. Older reviews keep their old wording.
- **Every document review names its owner** - the person who answers it, separate from you, the
  reviewer. Required on the form (remembered for next time) and with `--owner` on the command line.
- **A shorter chat card for document reviews:** the decision and owner up top, a compact summary,
  then one short block per repository with up to five documents.
- **Review documents that aren't on the branch.** Drop files on the document list (where your Tk
  supports drag-and-drop) or use Upload: text, Markdown, Word, PDF or Excel. The review is written
  into a copy next to the file (a PDF gets a Markdown sidecar and is never changed), and the file
  is committed only to a destination path you give. With no repository at all, the document is
  reviewed on its own. On the command line, pass a file outside the repository (and `--dest`).
- **Live chat in the job details.** Expand *Chat* beside the OUTPUT log (it splits 70/30) and ask
  about the job - running, queued, failed or finished. Answers come from that job only, in plain
  words; it never steers or changes the review. On the command line: `prism chat <id> <question>`.
- **prism-aws-alerts** can send the merges and deployments of your integration branch to a
  Google Chat group of their own, apart from the release groups (see its README).
- A dry run now posts no chat card, and `prism jobs --json` no longer shows the webhook URL.

## v7.0

- **GitLab merge requests.** PRISM reads the host from the clone's remote: a CodeCommit remote
  is reviewed as before, a GitLab one (gitlab.com or your own server) as a merge request - same
  stages, same gates, findings in the description, and a fast-forward merge only (never a squash,
  a merge commit or a force-push; a project that cannot fast-forward stops before merging). Save
  a GitLab token under Help or with `prism config set gitlab_token`; the AWS CLI is not needed for
  GitLab. Merge requests from forks are not reviewed.
- **A very large or expensive change is never approved.** Every review now says whether the
  change is normal or large. A large change scores at least 8/10, is Request changes, and is never
  merged - no confirmation can turn it into one. A normal change with an impact of 7 or more still
  waits for you to confirm, as before.
- **A document review now ends in Approve or Request changes - nothing else.** Any open Blocker
  or Major (or a large change, or a review cut short) is Request changes: work may not start.
  Minor comments and suggestions are still written. Older reviews keep their old wording.
- **Every document review names its owner** - the person who answers it, separate from you, the
  reviewer. Required on the form (remembered for next time) and with `--owner` on the command line.
- **A shorter chat card for document reviews:** the decision and owner up top, a compact summary,
  then one short block per repository with up to five documents.
- **Review documents that aren't on the branch.** Drop files on the document list (where your Tk
  supports drag-and-drop) or use Upload: text, Markdown, Word, PDF or Excel. The review is written
  into a copy next to the file (a PDF gets a Markdown sidecar and is never changed), and the file
  is committed only to a destination path you give. With no repository at all, the document is
  reviewed on its own. On the command line, pass a file outside the repository (and `--dest`).
- **Live chat in the job details.** Expand *Chat* beside the OUTPUT log (it splits 70/30) and ask
  about the job - running, queued, failed or finished. Answers come from that job only, in plain
  words; it never steers or changes the review. On the command line: `prism chat <id> <question>`.
- **prism-aws-alerts** can send the merges and deployments of your integration branch to a
  Google Chat group of their own, apart from the release groups (see its README).
- A dry run now posts no chat card, and `prism jobs --json` no longer shows the webhook URL.

## v6.5.1

- **Follow-up document reviews no longer lose the earlier comments' text.** A comment the
  reviewer had wrapped over several lines was shown to the next review as its first line
  only, so the reviewer could not match it, reported "truncated" and every such comment
  stayed open. PRISM now passes (and keeps) each comment whole, and the report template asks
  for one line per comment. Comments already written in the cut-off form are not repaired:
  re-run that review once to write them afresh.
- The Google Chat document card's label reads **Reviewer role** (it was "Reviewer persona").

## v6.5

- **PRISM now knows who is reviewing.** The first time it starts it asks for your name or
  username, once. The window is named after you (*PRISM - Alex*), and every review you run is
  signed with it: the PR description (*Reviewed by: …*), the Google Chat cards, and the heading
  of each review written into a document (*Review v2 · Architect · by Alex*). Change it under
  Help or with `prism config set username`. It lives in your settings, so upgrading never asks
  again.
- **Document reviews can alert Google Chat.** Next to the pull-request webhook, Help has a
  second one for document reviews. When a review finishes the card says which persona
  reviewed (Business Analyst, Architect or QA), who ran it, the verdict and comment counts,
  the branch(es) reviewed, and the path of every document with its own verdict. On the command
  line: `prism config set docs-webhook <url>`.
- **`prism jobs --json` now includes the findings.** Each job has a `findings` array, and a
  `reviewer`. Every finding has the same keys, for pull requests and documents alike: `id`,
  `kind`, `category` (the severity: critical, high, medium, low, nit - or blocker, major, minor,
  suggestion for a document), `type`, `description`, `late_find`, `persona` and a `traceability`
  object (repo, pull request, branch, commit, file path, line, document section). Nothing that
  was in the output before has changed.

## v6.4.2

- **Fixes reviews that returned nothing on older review-engine builds (e.g. 1.15).** Those
  builds don't know the `--auto` option PRISM always passed, so they rejected the whole
  command and printed only their help. PRISM now checks which name the installed engine
  uses for it (`--auto` or `--dangerously-skip-permissions`) and passes that one.
- The reviewer's full instructions still go to the engine untouched: as the normal
  argument whenever the engine is started directly, and as an attached file or standard
  input only where Windows would otherwise cut them. The log shows which was used and
  PRISM moves to the next way by itself if the engine answers with its help screen.

## v6.4.1

- **Slow or large repositories no longer fail the pre-flight.** Preparing the private copy
  of each branch used to be cut off after five minutes with no sign of life. It now gets up
  to twenty minutes, says it is still working every 30 seconds, never waits on a hidden
  password or download prompt, accepts long Windows paths, and is cleared and retried once
  if it overruns. Reviews themselves are unchanged: the reviewer still gets the full,
  structured instructions.
- Fix-up releases can carry a third number (6.4.1); the update check understands them.

## v6.4

- **Windows: reviews that came back empty are fixed.** The engine was starting but
  receiving no instructions on some machines and printing its help instead. PRISM now
  sends the instructions through the engine's standard input, and if the engine still
  reports it got nothing it tries an attached file, then a one-line form, on its own.
  The log says which way was used.

## v6.3

- **Requirements can now be Word, PDF and Excel files**, not only text. A workbook is
  read sheet by sheet - every sheet, hidden ones included, under its own heading. A file
  that can't be read (a scanned or password-protected PDF) is reported in the log and
  to the reviewer instead of being skipped silently.

## v6.2

- **Windows: reviews now receive their instructions reliably.** The engine was getting
  an empty message and printing its help instead of reviewing. PRISM now hands it the
  instructions as an attached file with a one-line message.

## v5.9 (shipped as v6.1)

- **Windows: document and PR reviews no longer fail with "no review report was
  delivered".** The review engine's `.cmd` launcher cut the instructions off at their
  first line break; PRISM now starts the engine directly. Anything the engine prints
  that PRISM can't read is now shown in the log instead of being silently dropped.
- **Windows: no more command-prompt windows flashing open and closed** while PRISM
  starts and works.
- **Paths work whichever slash you type.** `docs/a/b.md` and `docs\a\b.md` both
  become the right form for the machine PRISM runs on (folders, repositories, document
  files and the requirements folder, in the app and on the command line).
- **Mac: the jobs list no longer shows empty boxes** until you scroll or resize.
- **Job screens are roomier.** On a document review's job screen the title wraps and
  Retry / Stop sit on their own line instead of being squeezed. Command-line job screens
  got the same layout, plus a **New job** button.
- Reviews are more robust: engine lookup on Windows also checks npm/bun folders, and a
  failure to start the engine is reported instead of ending the run abruptly.

## v5.8

- **`prism doctor` checks your setup and says how to fix what is wrong** - git, the
  AWS CLI and your sign-in, CodeCommit access, the review engine and its models.
  Add `--repo`, `--pr` and `--model` to test the exact job that failed.
- **Save a job's log to send for debugging.** "Save log…" on any job's screen (or
  `prism export <id>`) writes one `.zip` with the log, the job's settings and a setup
  check. Passwords, tokens and webhook URLs are removed first.
- **Fixed "unknown → unknown" reviews on Macs and Linux when PRISM is started from the
  Dock or a launcher.** Those don't read your shell profile, so `aws` could not be
  found; PRISM now asks your login shell for its PATH. A missing `aws` is now reported
  as such instead of sending the reviewer off without the branches.
- **A failed review run now shows the engine's last output** instead of "See log."

## v5.7

- **Pick the model for the next run from a job's own screen.** Every pull-request
  and document review now shows the model it used, and you can choose another one
  there before pressing Retry. Nothing else about the job changes.
- **A finished document review can be re-run from its screen** to start another
  incremental pass, the same way a pull request can. From the command line,
  `prism retry <id> --model <name>` does the same.

## v5.6

- **Re-reviewing a document now verifies the earlier comments instead of reviewing
  it all again.** The reviewer decides for each open comment whether it is resolved,
  partly resolved, still open or withdrawn, and looks for new problems only in what
  the author changed. A comment it does not report on stays open under "Not
  assessed" instead of silently disappearing, and the review header summarises how
  many earlier comments were resolved.

## v5.5

- **A failed fetch of a pull request's branches now says why.** Instead of
  "check the connection and credentials", PRISM shows git's own message with a
  hint: expired AWS credentials, a deleted branch, or a connection problem.
- **A slow fetch is retried once, with a longer limit.** On a large repository the
  first attempt could time out and stop the review. Git no longer waits for a
  credential prompt that nobody can answer.
- **Fixed: updating failed on a passing "update service returned an error (504)".**
  The updater now retries temporary errors and dropped connections a couple of
  times, and says plainly when the service is temporarily unavailable.

## v5.4

- **Fixed: a document could be skipped as "not reviewed"** (for example the
  frontend document of a two-repo review) when the reviewer's Coverage merely
  mentioned something it hadn't read. A review that carries comments is now kept,
  with a warning, and a document that gets no review is retried once on its own.
- **Checks before the review starts.** Every branch, document and requirements
  file is verified up front and all problems are reported together, with a
  "did you mean" for a mistyped file name.
- **Stop now really stops a run.** It ends the review engine and everything it
  started, so a stopped run no longer lingers or keeps using tokens.
- **Document review comments are formal and consistent.** Bullet lists only, no
  conversational wording ("I reviewed…"), the same fields on every comment, and
  fixed Summary and Coverage lines.

## v5.3

- **Fixed: on Windows, a review could finish but the PR description wasn't
  updated and the PR couldn't be merged** ("'charmap' codec can't encode
  character"). The AWS CLI was writing in the legacy codepage and choked on the
  review's ✅. PRISM now makes it use UTF-8.

## v5.2

- **Choose who reviews a document:** Business Analyst (functional), Architect
  (technical) or QA (quality), each through its own lens. Security, stability and
  scalability are always checked. `--persona` on the command line.
- **Requirements are optional.** With them, the review checks the decomposition
  satisfies all of them; without, it checks the documents against the codebase.
- **Fixed: reviewing an already-merged pull request failed as "review
  incomplete".** The reviewer was blocked from running `git merge-base`. PRISM now
  finds a PR's changes itself, including for merged PRs, and says plainly when
  there is nothing to review.
- **Fixed: "Bundled agents missing" when starting a review**, after an update or
  once `/tmp` was cleared. PRISM now restarts itself cleanly or uses a saved copy
  of its agents.

## v5.1

- **Document review.** A new tab, and `prism docs` on the command line, reviews
  specs and requirement documents against the requirements and the code. The
  findings are written into the document as a *PRISM review comments* section,
  committed and pushed. Running it again checks whether earlier comments were
  resolved. It aids your review; it doesn't replace it.
- **Fixed: a review that couldn't read the pull request could be approved and
  merged.** It now fails instead, with nothing written or merged, and can be
  retried.
- **Fixed: after an in-app update, restarting could fail with "Bundled agents
  missing".** The new copy now starts with a clean environment.
- The tagline under the PRISM name is gone.

## v4.9

- **Fixed: PRISM would not start on Ubuntu 22.04 (including WSL) after
  updating to v4.8.** The Linux build now targets glibc 2.35, so
  it runs on Ubuntu 22.04 and every newer release instead of only the newest.
  No workaround or system upgrade is needed.

## v4.8

- **Open a command-line job to see its conversation.** On the **CLI jobs**
  screen, click any job to see everything the reviewer is doing, live while it
  runs and in full once it has finished, together with its status, stage and
  verdict, and Stop or Retry from the same page. This is the same transcript
  `prism logs -f` prints; the list used to show only status.

## v4.7

- **Fixed: `prism run --detach` failed with "Bundled agents missing".** The
  background worker was started from the packaged binary but shared the
  starter's temporary unpack folder, which was deleted the moment the starter
  returned. The worker now unpacks its own copy.
- **Better behaviour on older opencode versions.** PRISM again passes the
  project folder to engines that support it (`--dir`, as it did before v4.4)
  and no longer lets the engine inherit PRISM's own input stream, which could
  leave a run silent until it timed out. Newer opencode 2.x is unaffected. The
  log now also states which opencode version a run used, which makes a stalled
  run on someone else's machine diagnosable.

## v4.6

- **Fixed: the live conversation showed `shell: shell`** instead of what the
  reviewer was doing. opencode 2.x labels its commands with just the tool name;
  PRISM now shows the actual command, for example `shell: git diff --stat`.

## v4.5

- **Start a new job from any job's page.** Every job's detail view now has a
  `+ New job` button, so you no longer have to go back to the list first. The
  form opens with that job's settings (usually only the PR id changes), and
  Cancel takes you back to the job you were on.
- **Ctrl+Enter starts the review.** Once the PR id, working folder, region and
  repository are filled in, press Ctrl+Enter instead of clicking
  `Start Prisming`. It does nothing while anything required is still missing.
- **Fixed: the model list could stay empty forever.** The engine sometimes
  can't answer for a few seconds after it starts, and PRISM gave up on the
  first failure, leaving "could not list models" and an endless "Loading
  models…". It now retries, remembers the last good list, keeps re-asking in
  the background, and says what it's doing.
- **Fixed: reviews failing with `Agent not found: "pr-reviewer"`** when PRISM
  was started from a different folder than the project, on opencode 2.x.

## v4.4

- Stability fixes

## v4.3

- **A warning before merging a PR that was never reviewed.** If a run skips the
  review (sync + merge only, or merge alone), PRISM now stops and asks before
  it merges: "Merge without a review?", with the option to abort. It asks every
  time, so a setting left over from an earlier run can no longer merge a PR
  unreviewed by accident. A background run, with nobody to ask, does not merge.

## v4.2

- PRISM CLI integration

## v4.1

- **PRISM on the command line.** `prism run 214` reviews PR 214 of the
  repository in the folder you are in, with everything the desktop app does:
  review, description update, sync, merge, dry run, model and region choice,
  custom instructions, and the same safety gates. It needs no display, so you
  can ssh into the machine that runs PRISM and review from anywhere. Add `-d`
  to run in the background and survive logging out; `prism jobs`, `logs -f`,
  `stop`, `retry` and `ask` manage the rest. Defaults live in
  `~/.prism/config.json` - set them once with `prism config set`, and the
  repository and region are read from the clone's CodeCommit remote.
- **A CLI jobs screen in the desktop app.** Jobs started from the command line
  are listed there with Stop and Retry. The header tally now counts desktop and
  CLI jobs together, with the split shown when you hover over it.
- **A modern folder chooser on Linux.** "Browse" now opens your desktop's own
  folder dialog (zenity, kdialog or yad) instead of the old Tk one, falling back
  to it only when none is installed.

## v3.9

- **Faster, steadier reviews.** A review no longer fails after a fixed 20
  minutes when the model is simply slow, and PRISM says it is still working
  while it waits. If a review does have to be stopped, you still get its
  findings, marked as a partial review.
- **The reviewer no longer runs a PR's tests or installs packages.** It reads
  the code only, which is faster and safer.

## v3.8

- **Stability and performance fixes.**

## v3.7

- **Works with any branching setup.** The reviewer's guidance and PRISM's
  messages about repeat reviews no longer assume particular branch names or a
  promotion order - a repeat can be the same PR, another PR or another branch.

## v3.6

- **Repeat reviews stay consistent.** PRISM remembers what it found when it
  reviews a change it has seen before, even after a rebase or squash, so
  reviews agree and anything an earlier review missed is flagged as a
  "late find". Nothing is ever written to your repositories.
- **Deeper first review.** Reviews now check error handling and edge cases and
  what the change breaks.
- **Optional codegen tool integration.** Let a code-generation tool hand PRISM
  the pull requests it opens and get the verdict back. Off by default.

## v3.5

- **Fewer "could not parse a verdict" stops.** The verdict is now found
  however the reviewer formats it, and a follow-up reply that doesn't repeat
  it no longer wipes out the verdict it already gave. If a verdict still
  can't be read, PRISM asks the reviewer once to restate it before stopping.
  "Approve - no blocking issues" is no longer mistaken for a Block.
- **Custom instructions set before you start are now honoured.** They are
  handed to the reviewer up front as a clearly marked block (and logged),
  instead of a trailing sentence it could skim past.
- **Ask about a PR after its job has finished.** The instruction box stays
  enabled on finished and stopped jobs and becomes a read-only follow-up
  question to the reviewer; unrelated requests are declined with a reason.
- **PRISM AWS Alerts: deployment alerts are now cards** like the merge alert,
  with a colour-coded SUCCEEDED (green) / FAILED (red) status. Redeploy
  `prism-aws-alerts` to pick this up.
- **The jobs list is split into Running and Completed sections**, so live
  work is always at the top.

## v3.4

- **Sync + merge-only runs now notify Google Chat.** With review turned
  off, a merge used to post nothing; it now posts the card (outcome,
  branches, author, "Review: Skipped by configuration").
- **Source → destination branches are shown** on each job in the list, in
  the job's header, and on the Chat card.
- **The PR author is shown** in the job list and inside the job.
- **PRISM AWS Alerts: one author, both messages.** The merge alert now
  records the PR author and the deployment alert reuses it, instead of
  showing the git commit author - so the two no longer disagree. Redeploy
  `prism-aws-alerts` to pick this up.

## v3.3

- **The reviewer is now actually handed the source and destination
  branches** it resolves from the PR id, instead of being left to work
  them out on its own - closing the gap that occasionally had it stop and
  ask you which branch was which.
- **Custom instructions.** A new field on the new-job screen lets you steer
  a review before it starts ("focus on the auth changes", "skip the
  generated files"), and a matching box on the detail screen lets you add
  one while a job is running - the reviewer picks it up at its next turn.
- **Retry now reruns the same job** instead of creating a new one - same
  row, same id, log and verdict cleared, nothing extra added to the list.
- **Google Chat notifications now post only on a real, parsed verdict** -
  Approve, Approve with comments, Request changes, or Block. A skipped
  review, an unparsed verdict, or an internal error no longer post.
- **Two jobs run at a time now, not three** - the rest queue and start
  automatically as before, just with a smaller live window to stay clear
  of provider rate limits.

## v3.2

- Added `prism-aws-alerts`, a standalone Terraform sub-project bundled in
  this repo: Lambdas + EventBridge rules that post a Google Chat card when a
  pull request is merged into a watched branch, then reply in that same
  thread once the resulting commit is deployed. Independent of the desktop
  app - nothing here changes how PRISM itself runs.

## v3.1

- **Retry a finished job** with one click - same repo, PR id and settings,
  nothing to retype. A retry automatically picks up where PRISM's last
  review of that PR left off, focusing on what changed since instead of
  starting over.
- **PRISM now checks for a new version on startup**, quietly - it only
  interrupts you if one is actually available. Manual "Check for updates"
  in Help still works the same way.
- Release notes (this file) are now written by hand for each version.

## v3.0

- **Faster re-reviews.** When PRISM reviews a PR it has already reviewed
  before, it now focuses on what changed since - not the whole PR again -
  and calls out whether earlier findings were addressed.
- **Confirmation before high-impact merges.** A PR scoring 7/10 or higher
  on impact now pauses for your explicit go-ahead before PRISM merges it,
  even on an Approve verdict.
- **Faster concurrent reviews.** Different PRs no longer wait on each
  other's git operations - each job now works in its own isolated
  workspace instead of sharing one locked clone.
- **PR descriptions are no longer trimmed.** Every finding PRISM reports
  is written to the PR, not just the first several.
- Fixed the Google Chat notification card showing a doubled verdict emoji,
  and cleaned up its header (PR number as the title, repo as the subtitle).
- Execution errors (a crash, an AWS hiccup) no longer post to the group
  chat - only real review outcomes do.
- Increased font sizes on macOS, where the previous sizing was hard to
  read comfortably.
- Fixed a bug where pasting a PR id could silently fail to register,
  requiring a second attempt.
