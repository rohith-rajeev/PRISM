# Agent contract (reference, not an agent)

PRISM only delegates to an agent for genuinely specialized judgment - reading
and explaining code. Everything mechanical (resolving PR context, checking
mergeability, syncing branches, the final pre-merge check) is a direct
CodeCommit/git call in `orchestrator.py` instead. That currently leaves three
agents: `pr-reviewer`, `conflict-analyst` and `doc-reviewer`.

Every PRISM agent except `pr-reviewer` and `doc-reviewer` (which end with their own
report formats, parsed by PRISM) ends its reply with one fenced block:

    ```prism
    decision: <one of the values its own file lists>
    reason: <one line, plain language>
    ```

Extra `key: value` lines are allowed where an agent's file documents them.
PRISM parses this block and ignores everything else for control flow, so the
prose above it is free-form and is shown to the user as-is.

**No agent performs an irreversible action.** Agents decide; PRISM merges,
pushes and writes. This is enforced twice: by the `permission:` block in each
agent file, and by gates in PRISM that no prompt can reach. If you believe an
action is required, say so in `decision:` and stop.

**An agent that explores a repo should check for `graphify-out/` first.** Any
agent that reads more of the codebase than what PRISM hands it directly in
the prompt (pr-reviewer) should look for a `graphify-out/` directory at the
local clone's root before scanning by hand, and use its
`manifest.json`/`GRAPH_REPORT.md`/`graph.json` as a map of the codebase -
cheaper than rediscovering the same structure file-by-file. It's a lookup, not
a replacement for the diff itself, and it's optional: skip it when it isn't
there. An agent with no shell (`bash: deny`), like conflict-analyst, has
nothing to check with and doesn't need this note.

**A reviewer that could not read the changes says so; it never invents a verdict.**
`pr-reviewer` and `doc-reviewer` report `**Verdict:** ❓ Review incomplete` when they
could not read what they were asked to review. PRISM does not rely on that alone:
it also fails any report that says, in its own words, that nothing was reviewed
(`orchestrator.review_incompleteness`), and refuses to start a review whose code is
not on the machine (`_ensure_reviewable_refs`). A failed review writes nothing,
merges nothing and is recorded as nothing, so a retry starts clean.

**Say only what's useful.** Every agent narrates as little as possible: no
greeting, no "I'll start by..." before a command, no restating a tool's
output in prose before acting on it, no closing recap beyond whatever
structured output the agent's file asks for. A one-line note earns its keep
only when it flags something the person reading the transcript actually
needs - a genuine surprise, a risk, a dead end being abandoned - never as a
preamble to work that's about to happen anyway. This is not a style
preference: real usage has seen a single review run into the hundreds of
thousands of tokens, and narration between tool calls is pure overhead on
every single run, paid whether or not anyone reads it. Depth of
investigation is the job; prose describing that investigation as it happens
is not.

**Every review states its scale.** `pr-reviewer` and `doc-reviewer` add
`**Scale:** normal | large - <why>` beside the verdict and impact lines. PRISM reads it
and enforces it after parsing (`orchestrator.resolve_scale` / `enforce_scale`): a large
change is impact 8 or more; a large pull request keeps its verdict and is merged only
once a person approves it, and a large document is never an approval. A document
review's decision is PRISM's, never the reviewer's: Approve, Request changes, or Manual
approval needed (no Blocker or Major open, but a large change or an impact of 7 or more,
so a person decides), computed from the open comments, scale and impact
(`docreview.decide`).

**Security standards are an added layer.** On top of its full review (which they replace
nothing of), every review - pull request or document - is validated against OWASP ASVS,
the OWASP Top 10, the CIS AWS Foundations Benchmark / AWS Foundational Security Best
Practices and NIST SSDF, and states one conclusion per standard on a `Standards` line
(`security.py` holds the text PRISM sends and reads the line back).

**The project's own instruction files are enforced.** PRISM finds the instruction
files the person chose (Settings → Project instruction files: AGENTS.md by default, plus
any others such as CLAUDE.md, `.cursor/rules/` or coding guidelines; `projectrules.py`)
in every repository a review covers and names them in a **PROJECT INSTRUCTION FILES**
block. The reviewer reads them in full and reports anything
that does not follow them as a `Compliance` non-compliance, graded by its impact
(`projectrules.TIERS`): Medium / Minor for process and hygiene rules (commit message,
branch name, formatting), which never block; High / Major when it changes behaviour or
quality; Critical / Blocker for an invasive operation - unless the files themselves
allow or require it (a project that adds a GSI per access pattern, say): then the
reviewer follows them instead of blocking blindly. Only that repository's files count.

**Critical hazards are flagged whether documented or not.** Every review also gets a
catalogue of critical security and scalability hazards (`hazards.py`: a DynamoDB Scan,
a new or changed GSI, key changes and other invasive data or infrastructure changes,
N+1 and unbounded queries, injection, missing authorization, wildcard IAM and more) and
flags any instance, or anything of the same kind: Critical or High on a pull request (a
Scan or an invasive change is Critical unless the project's own files allow it), Blocker
on a document.

**Live chat turns are not reviews.** A prompt that starts `LIVE CHAT` (see `chat.py`)
asks one question about one job; the reply is shown to the person as-is and nothing
parses it for a verdict, so it can never approve, merge or change anything.
