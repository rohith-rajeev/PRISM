# Job requests - the mailbox contract

PRISM can fetch a job that ran on a colleague's machine, by its job ID. The two
PRISMs never talk directly: they leave signed messages in one Amazon S3 bucket.
This page is what whoever provisions that bucket needs (`jobmailbox.py`).

PRISM ships only the client side. The bucket is yours to provision in your own
cloud account; nothing about it is in this repository.

## Setup

For each user there is nothing new to enter: PRISM uses the **queue ARN** and
**signing key** saved for [reviews from the queue](REVIEW_QUEUE.md) (the queue
itself does not have to be switched on), and the machine's AWS CLI credentials.

The bucket's name is worked out from the queue ARN's account:

```
prism-job-request-mailbox-<account id>
```

in the queue's region. To use another name, set it in `~/.prism/config.json`:

```json
{"job_mailbox": {"bucket": "my-mailbox-bucket"}}
```

`"job_mailbox": {"enabled": false}`, or unticking **Request and share jobs by
job ID** in Settings, turns both asking and answering off.

## What the bucket must provide

- `s3:ListBucket`, and `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` on
  `requests/*` and `responses/*`, for the designated PRISM users **only** (an
  explicit deny for everyone else).
- No public access, plain HTTP refused, encryption at rest.
- A lifecycle rule that expires objects after 7 days.
- It must be owned by the same account as the queue: PRISM names that account on
  every call (`--expected-bucket-owner`) and refuses a bucket owned by any other.

## The messages

| Object | Written by | Meaning |
|---|---|---|
| `requests/<job id>/<requester id>.json` | the asker | "who has this job?" |
| `responses/<requester id>/<job id>.json.gz` | the PRISM that has it | its details |

The requester id is 16 random hex characters, one per machine
(`~/.prism/mailbox-id`).

Both are JSON envelopes `{"kind", "v": 1, "payload", "sig"}`: `payload` is JSON
**text**, and `sig` is the hex `HMAC-SHA256(key, "prism.job-mailbox.v1\n" + kind
+ "\n" + payload)`. `kind` is `prism.job-request` or `prism.job-answer`. The
answer is gzip-compressed, and echoes the request's `request_id`.

## What happens

1. The asker writes a request and looks for the answer every 5 seconds for two
   minutes, then every 30.
2. Every PRISM lists `requests/` every 20 seconds. A request for a job it does
   not have is never downloaded.
3. The PRISM that has the job verifies the request, writes the answer and deletes
   the request.
4. The asker saves the answer in `~/.prism/requested/` and deletes it from the
   bucket. A request nobody answers expires after 7 days.

## What is sent, and who can see it

An answer carries the job's details: its label, status, verdict, impact,
findings, per-document results, output transcript and, for a document review,
the text of the documents (bounded, as the live chat reads them). Folders on the
sender's machine are reduced to their last part and recognisable secrets are
removed. Session ids, webhooks and the sender's own chat are never sent.

**Anyone on the bucket's user list who holds the signing key can fetch any job
of anyone else on it, by ID, without being asked.** Job IDs appear on chat
cards, so they are not secrets. The copy received is read-only: it can be read
and chatted about, never retried or merged.
