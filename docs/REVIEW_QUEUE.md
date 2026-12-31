# Reviews from the queue - the request contract

PRISM can take review requests from a shared Amazon SQS queue, so the pull
requests and documents your team asks for (for example by tagging a Google Chat
bot) are spread across every designated colleague's PRISM instead of waiting for
one person. This page is the contract between whatever **produces** requests and
the **consumers** (PRISM, `reviewqueue.py`).

PRISM ships only the consumer side. The queue, and the bot or service that puts
requests on it, are yours to provision in your own cloud account; nothing about
them is in this repository. A typical setup:

```
 Google Chat         your cloud account
 @PRISM Bot ──▶ chat bot ──HTTPS POST──▶ ingest endpoint ──▶ SQS FIFO queue
 (template)    (parses the template,    (verifies the key,        │
               signs with the key)       refuses replays)         │
                                  designated PRISMs, 2 requests each ◀┘
                                  (Alex, Sam, Priya…; verify again)
```

Each request is taken by exactly one PRISM that has room. It runs there as an
ordinary job, the same as one started from the New job screen, with every gate
in place. The finished-review cards go to the PR-review and document-review
webhooks that machine has set in Settings.

## What the queue must provide

- An **SQS FIFO queue**. PRISM keeps a message hidden while it works on it and
  renews the hold every 5 minutes, so a visibility timeout of at least 15
  minutes (900 s) is right. A dead-letter queue is the last resort, not a way of
  handling requests nobody can take now: set its receive limit (`maxReceiveCount`) to
  **1000**, SQS's maximum (see *When a request reaches the dead-letter queue* below).
- **Reading locked to the designated PRISM users.** Only their IAM identities
  should be allowed `ReceiveMessage`, `DeleteMessage` and
  `ChangeMessageVisibility` (an explicit deny for everyone else in the queue
  policy does this).
- **Writing locked to the producer.** Only the identity that verifies requests
  should be allowed `SendMessage`. The recommended pattern is an HTTPS ingest
  endpoint that checks the signature (below) and refuses a `request_id` it has
  already accepted, so the chat bot needs only the key and no cloud credentials.
- Plain-HTTP access refused, and encryption at rest.

Each message body is one signed **envelope** (below), sent with
`MessageGroupId` and `MessageDeduplicationId` set to the payload's `request_id`.

## Security

1. **Only signed requests run.** Every PRISM verifies the HMAC-SHA256 signature
   itself and runs nothing that does not verify against the key saved on that
   machine. Without a saved key it does not even read the queue.
2. **Expiry and replays.** Each request carries an expiry; an expired one is
   removed unrun. Each PRISM remembers the requests it has finished and never
   reviews one twice.
3. **No paths from outside.** A request names only `BE` / `FE`, a PR number, a
   branch and paths inside the repository. Which clone that means is the PRISM
   user's own setting, so a request cannot point PRISM at an arbitrary folder.

### The key

- A shared secret of at least 32 characters, for example
  `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`.
- The producer holds it (keep it in a secret store, never in source code or in
  Chat). Give it to each PRISM user offline. In PRISM: **Settings → Reviews from the
  queue → Set up… → Signing key → Save**. It is stored in
  `~/.prism/queue-signing.key` (mode 0600), never in `config.json`, and is never
  shown again; the dialog shows only its fingerprint, the *key id*.
  `PRISM_QUEUE_KEY` in the environment overrides the file.
- **Rotating:** generate a new key and update it at the producer and on every
  PRISM. Requests signed with the old key are then refused.

## The request

### Envelope (version 1)

```json
{
  "kind": "prism.review-request",
  "v": 1,
  "alg": "HMAC-SHA256",
  "kid": "3f9a0c1b2d4e",
  "payload": "{\"issued_at\":1765270000,...}",
  "sig": "q8Zk…"
}
```

- `payload` is the request as **JSON text** - the exact bytes that were signed.
  PRISM verifies those bytes and parses them afterwards, so there is no
  canonical-JSON step to get wrong.
- `sig` = base64url (no padding) of
  `HMAC-SHA256(key, "prism.review-request.v1\n" + payload)`. The key and the
  payload are both UTF-8. The prefix ties the signature to this protocol and
  version.
- `kid` = the first 12 hex characters of `SHA-256(key)`. It is optional, but
  when present a mismatch is reported as "different key" rather than "forged".
  It reveals nothing usable.

### Payload: pull-request review

```json
{
  "request_id": "chat-6a1f0e…",
  "type": "pr-review",
  "issued_at": 1765270000,
  "expires_at": 1765356400,
  "requested_by": "Alex",
  "pull_requests": [
    {"target": "BE", "pr_id": "214"},
    {"target": "FE", "pr_id": "88"}
  ]
}
```

### Payload: document review

```json
{
  "request_id": "chat-91b2c7…",
  "type": "doc-review",
  "issued_at": 1765270000,
  "expires_at": 1765356400,
  "requested_by": "Alex",
  "owner": "Alex",
  "persona": "ba+qa",
  "documents": [
    {"target": "BE", "branch": "feature/login", "files": ["docs/login.md", "docs/api.md"]},
    {"target": "FE", "branch": "develop", "files": ["docs/screens.md"]}
  ]
}
```

| Field | Rules |
|---|---|
| `request_id` | required; `A-Z a-z 0-9 . _ : -`, at most 128 characters; unique per request |
| `type` | `pr-review` or `doc-review` |
| `issued_at` | Unix seconds; at most 5 minutes in the future (clock skew) |
| `expires_at` | optional (default `issued_at` + 24 h); after `issued_at`, at most 7 days later. An expired request is removed unrun. |
| `requested_by` | optional; who asked in the chat. Shown in PRISM's queue status. |
| `pull_requests` | `pr-review`: 1-2 entries, one per `target` (`BE` / `FE`); `pr_id` is the number (a leading `#` or `!` is allowed). One job per entry. |
| `documents` | `doc-review`: 1-2 entries, one per `target`; `branch` is a valid git branch name; `files` lists 1-40 paths **inside the repository** (no absolute paths, `..` or `.git`). One job covers all of them. |
| `owner` | `doc-review`: the person responsible for the document; defaults to `requested_by`. One of the two is required. |
| `persona` | `doc-review`, optional: the reviewer roles, as in `prism docs --persona` (`ba`, `architect`, `qa`, combined with `+`). Default: all three. |
| `jira_ids` | `doc-review`, optional: up to 10 Jira keys (`ABC-123`) read as the requirements. The taking PRISM reads them with its own read-only Jira token; a client without Jira set up hands the request back for one that has it. An invalid key deletes the request. |
| `google_docs` | `doc-review`, optional: up to 10 Google Docs links (`https://docs.google.com/document/d/<id>/…`) or bare document ids, read as requirements next to any Jira tickets. Only Google Docs documents are accepted (no Sheets, Slides, Drive files or other addresses), and PRISM sends only the document id to the Google Docs API, never the link itself. Each link is kept exactly as given: one naming a tab (`?tab=t.…`) is read as that tab and the tabs under it, one without a tab as the whole document. The taking PRISM reads them read-only with its own Google sign-in (Settings → Google Docs); a client that is not signed in hands the request back for one that is. A document it cannot open (not shared with that reviewer) fails the review with the reason. An invalid link deletes the request. |
| `chat_thread` | optional: the Chat thread the request came from (`spaces/<id>/threads/<id>`). The taking PRISM replies there with who picked it up, and posts the finished cards there. Anything else is ignored. |
| `requested_by_id` | optional: the requester's Chat user (`users/<id>`), mentioned in that reply and above the finished cards (the review result, or the "could not be reviewed" card), so Chat notifies them. Anything else is ignored. |
| `notes` | optional: notes and decisions the requester wrote with the request, up to 2,000 characters of text (control characters removed; any other type is ignored). The job runs with them as its custom instructions, labelled as the requester's: they steer what the reviewer looks at, and cannot change the report format, the verdict rules or the merge gates. The "picked up" message repeats them. |

`target` is `BE` or `FE` (`Backend` and `Frontend` are also accepted). It means
whichever clone that PRISM user mapped as Backend or Frontend. Repository names
and paths are never sent, so a request cannot point PRISM at an arbitrary folder.

## The chat templates

A suggested format for what members write in the chat (the bot ignores anything
else, such as the @mention):

**Pull-request review**: either line may be left out, but not both.

```
@PRISM PR review:
- BE: <PR_ID>
- FE: <PR_ID>
```

**Document review**: either block may be left out, but not both; a block needs
both lines. File names are comma-separated.

```
@PRISM Doc review:
BE:
- Branch: <branch_name>
- Docs: <doc names, comma separated>
FE:
- Branch: <branch_name>
- Docs: <doc names, comma separated>
Jira: <Jira ID(s), optional, comma separated>
Google Docs: <Google Docs link(s), optional, comma separated>
```

`Jira:` and `Google Docs:` are optional; both may be given. The documents are
then reviewed against those tickets and Google Docs as requirements.

Any request may also carry a `Notes:` line (`Decisions:` and `Instructions:` work
too): free text, running over following lines up to the next field line (`BE:`,
`FE:`, `Branch:`, `Docs:`, `Jira:`, `Google Docs:`). The bot cuts it out before reading
the rest, and sends it as the payload's `notes`.

For the bot (any language), the essentials are:

1. Parse the template. On a template problem, reply in the thread with what to
   fix.
2. Build the payload, with a fresh `request_id` per chat message (reused for
   retries of that message), `requested_by` set to the sender's display name and
   `owner` set to the same for a document review.
3. Sign it: serialise the payload to JSON text once, compute the HMAC over
   `"prism.review-request.v1\n" + text`, and send that same text as `payload`.
4. Hand it to the queue (through your ingest endpoint). Once it is queued, say
   **nothing**: the request message is already in the chat, and the PRISM that
   takes it replies in its thread (see *Who picked it up*). Reply only when the
   request could not be queued (refused, or the queue unreachable).

## What PRISM does with a message

| Situation | What happens to the message |
|---|---|
| Valid, and this PRISM is set up for every target in it | Taken. One job per pull request (or one document job). The message stays hidden from other clients while the jobs run (renewed every 5 minutes), and is **deleted when every job has finished** (done, failed, or stopped by the person). |
| The same pull request or documents are already being reviewed here | Treated as covered; deleted once that review finishes. |
| Finished, but the delete fails (network blip, expired credentials) | The request is recorded as done on this machine and kept hidden (renewed every 5 minutes) while PRISM retries the delete every 15 seconds. It reaches another PRISM only if this one closes or loses the network until the hold lapses. |
| PRISM closes while the jobs are unfinished | **Handed straight back** to the queue for another client. |
| PRISM crashes or the machine sleeps | Comes back by itself once the hold lapses (the queue's visibility timeout, 15 minutes by default). |
| Signature does not verify, wrong key, or not a PRISM request | Not run. Handed back (2 minutes, doubling up to 15) - another PRISM may hold the right key - and never deleted. It reaches the dead-letter queue only after the queue's maximum receives (see below). |
| This PRISM has no clone for a requested target, or a clone is missing | Not run here; handed back (2 minutes, doubling each time it comes round, up to 15) so a client that is set up can take it, now or when it comes online. From the 4th receive on, PRISM tells the requester in the chat thread that nobody could take it yet - it stays queued. |
| The review **failed here** (the engine, the clone, the network - not a request problem) and nothing was reviewed | **Put back in the queue** at once for another PRISM, and the requester is told in the thread. This PRISM never runs that request again (it hands it on if it comes back). With nobody else online it waits in the queue for the next PRISM that comes up; it is not moved to the dead-letter queue. |
| The review failed because of the request itself (pull request, branch or repository not there, access refused), or one of its jobs finished or was stopped by the person | Settled: deleted. Every PRISM would fail the same way, and the requester has the *Not reviewed* card. |
| Signed but invalid (bad branch or path, unknown persona), or expired | Deleted, and the requester is told why in the chat thread (when the request carries `chat_thread`). Every client would refuse it the same way. (An ingest endpoint can catch most of this before it is queued.) |
| Already finished on this machine (a replay) | Deleted, not reviewed again. |
| This PRISM does not take this kind (Set up → Take) | Not run here; handed back after 20 seconds, silently, for a client that does. |

**Two requests per PRISM, at most.** A PRISM holds at most 2 queue requests at
a time, and takes a new one only while one of its 2 job slots is free and no
job is waiting to start. It runs two single-repository requests side by side,
or one Backend + Frontend pull-request request (two jobs). It never runs more
reviews at once than the model rate limits allow, and never sits on work while
a colleague's PRISM is idle. Jobs a person starts by hand share the same 2
slots. Pull requests from the queue are reviewed and their descriptions
updated, but **not merged** unless the user ticked *Merge approved pull requests
from the queue* in Set up. A request can never ask for more than that.

**Who picked it up.** When a client takes a request that carries `chat_thread`, it
posts one *Review request picked up* card in that thread through its own Google Chat
webhook (the pull-request webhook for `pr-review`, the document one for
`doc-review`), with the requester mentioned above it. The card has everything
about the request - what is being reviewed (pull requests, or each repository's
branch and documents), any Jira tickets, who asked and the `request_id` reference -
and who is reviewing it: the reviewer's name and machine only (for example
`<name> · <machine>`; no email or contact in brackets), and the job IDs. It is the first message the chat
gets after the request itself; the bot does not confirm the queueing. The job ID is
the key to the job on that machine, where jobs are kept on disk. The cards posted
when the review finishes go to the same thread, and so does a *Not reviewed* card
when the run fails for a reason the requester can fix (the pull request or a branch
is not there, access refused, a conflict, an unreadable Jira ticket). Without a webhook the reply is
skipped and noted in PRISM's queue status.

If Chat turns that card away (rate limit, server error) or the network is down, the
client tries again after 3, 10, 30 and 90 seconds, and drops it once the review is
over. A reply that times out is not retried, since the card may have been posted.

**A separate document queue (optional).** Clients may take only pull requests or
only documents. On one shared queue a request of the wrong kind is handed back
(20 seconds) and counts toward the dead-letter redrive limit, so with many
single-kind clients use two queues: the ingest sends `doc-review` to the document
queue and everything else to the main one, and each client enters the document
queue's ARN in Set up. A client then polls only the queues for the kinds it takes.

## When a request reaches the dead-letter queue

PRISM never sends anything to the dead-letter queue (DLQ) itself, and the queue policy
forbids anyone sending to it. There is exactly **one** way in: the queue's redrive policy
moves a message when it would be received more than `maxReceiveCount` times without being
deleted. Nothing else does it - not an expired request (a PRISM deletes it and tells the
requester), not the queue's retention period (the message is dropped), not a failed review
(it goes back to the queue, above). With the limit at 1000 a request needs 1000 receives,
so the question is what makes a receive that does not end in a delete:

| What happens | Receives it costs | How PRISM keeps it rare |
|---|---|---|
| A PRISM that does not take this kind (Set up → Take) hands it back | one each time | back for 20 s, doubling to 5 min |
| No clone / working folder / GitLab token / Jira or Google sign-in for it | one each time | back for 2 min, doubling to 15 min |
| Signature, key, version or envelope this PRISM cannot read | one each time | the same doubling; never deleted, as another PRISM may hold the right key |
| An unexpected error while taking it, or a job that could not be started | one each time | the same doubling |
| A review failed here and the request was put back | one, then one for each PRISM that hands it on | requeued after 30 s; this machine then hands it on with the doubling |
| The hold lapsed: PRISM crashed, the machine slept or lost the network for more than 15 minutes, a renewal failed, or the 12-hour SQS limit passed | one each time | the hold is renewed every 5 minutes |
| PRISM was closed or the setting switched off while it held the request | one, then back at once | - |
| Its delete failed and the hold then lapsed | one | the delete is retried every 15 s, and the hold kept |

With every PRISM backing off to 15 minutes, N PRISMs that cannot take a request cost it
about 4 x N receives an hour: 1000 takes more than 10 hours with 25 PRISMs, and about 50
hours with 5. A request is deleted when it expires (24 hours unless the producer asks
for more, at most 7 days), so in practice it reaches the DLQ only if the limit is left low,
or a very large team of PRISMs all cannot take it for days. If you find messages in the
DLQ, the limit was not raised, or the redrive policy was set by something else.

Limits worth knowing:

- SQS allows a message to stay hidden for at most 12 hours in total. A review
  still unfinished after that, for example one waiting on a question nobody
  answers, becomes visible again and could be taken by a second PRISM.
- PRISM uses the AWS CLI with the machine's default credentials, the same as
  every other AWS call it makes. The identity `aws sts get-caller-identity`
  shows must be one the queue allows to read. **Set up… → Check access**
  verifies this.
