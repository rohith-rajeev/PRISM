# Rules for anyone working in this repository (people and agents)

## STRICT RULE: no work identifiers, ever

This repository is public. PRISM is used on private work; nothing about that work may
ever enter this repository or anything published from it.

**Never include:**

- employer, client, project or product names, or abbreviations of them
- ticket keys and tracker numbers from a real tracker
- real repository, branch, folder or file names from another project
- commit hashes, pull-request numbers, job output or review text copied from real work
- names, handles or email addresses of colleagues or clients
- cloud account IDs, ARNs, resource names, URLs, chat space or user IDs, document links
- webhooks, tokens, keys or any other secret

**This applies everywhere:** code, comments, docstrings, tests and fixtures, docs, the
changelog, Terraform and examples, file and branch names, commit and tag messages,
release notes, pull requests and issues.

**Always use invented placeholders**, such as `ABC-123`, `feature/login`, `Acme`,
`Sam`, `sam@example.com` and `123456789012`. When a bug came from a real incident,
rewrite the example from scratch; do not paste the real text and edit it.

**Before every commit and push:** read the whole staged diff and the commit message
looking for the items above. If in doubt, leave it out and ask. Deployment values
belong only in gitignored files.

**If something slips through:** stop and tell the owner at once. A follow-up commit
does not remove it from history.
