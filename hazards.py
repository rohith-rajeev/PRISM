"""Critical security and scalability hazards every review flags, whether or not the
project's own instruction files (projectrules.py) mention them.

Some code is dangerous whatever a project writes down: a DynamoDB Scan on a request
path reads (and bills) the whole table on every call, a query built by string
concatenation is an injection, a wildcard IAM policy hands out the account. Every
review - pull request or document - is given this catalogue and told to report any
instance of it, and anything of the same kind it is not listed, at the top severities:
`Critical` (or at least `High`) on a pull request, `Blocker` on a document.

The catalogue is examples, not a whitelist: the reviewer is told to flag anything
that would fail the same test.

A Scan or an invasive data or infrastructure change (a new GSI, a key change, a large
migration) is Critical by default - but some projects add GSIs as a matter of course.
When the repository's own instruction files (projectrules.py) allow or require such a
change, the reviewer follows them instead of blocking blindly; what one project's files
allow is never carried over to another. Security hazards have no such exception. Stdlib only and free of Tkinter, so it is testable
headlessly.
"""

# (area, examples). Kept short per line: the reviewer knows each one by name.
SCALABILITY = (
    ("DynamoDB",
     "Scan (paginated or not, with or without a FilterExpression) anywhere on a request, "
     "API, event or scheduled runtime path - it reads and bills every item in the table; "
     "a FilterExpression used where a key condition or index belongs; a Query that ignores "
     "LastEvaluatedKey (silently drops data) or loops over every page into memory; a "
     "low-cardinality or monotonically increasing partition key (hot partition); "
     "BatchGet/BatchWrite that drop UnprocessedItems; Get or Query inside a loop instead "
     "of a batch or a single Query"),
    ("SQL and ORMs",
     "SELECT without a WHERE or LIMIT on a table that grows; N+1 queries (a query per "
     "row in a loop, lazy loading in a list); a new filter, join or sort column with no "
     "index; leading-wildcard LIKE; large OFFSET pagination; UPDATE or DELETE without a "
     "WHERE; long transactions or locks held across network calls; a migration that "
     "rewrites or locks a large table online"),
    ("Other data stores",
     "MongoDB find({}) or aggregate without a limit or index, $where; Redis KEYS *, "
     "FLUSHALL, SMEMBERS/HGETALL/LRANGE 0 -1 on unbounded keys; Elasticsearch/OpenSearch "
     "deep from+size paging or leading wildcards; S3 ListObjects over a whole bucket or "
     "whole-object reads into memory on a request path; Athena or Logs Insights queries "
     "with no partition or time bound"),
    ("Unbounded work",
     "loading a whole table, file, stream or result set into memory; API responses with "
     "no pagination or size cap; loops whose size grows with data or users making a "
     "network or database call each time; unbounded concurrency, threads, goroutines or "
     "promises; caches or maps with no eviction or TTL; regexes open to catastrophic "
     "backtracking on user input; busy polling"),
    ("Invasive data and infrastructure changes",
     "adding, removing or changing a DynamoDB GSI or LSI (an index backfill reads the "
     "whole table, adds write cost to every item and can throttle the table), changing a "
     "table's partition or sort key, recreating or replacing a table, bucket, queue or "
     "database, changing billing mode or provisioned capacity, turning streams or TTL on "
     "or off on a live table, schema migrations that rewrite, backfill or lock large "
     "tables, dropping or renaming columns, attributes or indexes still in use, bulk "
     "updates or deletes, and IaC changes that delete or replace stateful resources"),
    ("Resilience and cost",
     "external calls with no timeout; retries with no limit, backoff or jitter; Lambda "
     "or event loops that re-trigger themselves (a function writing to the bucket, "
     "table stream or queue that invokes it); queues with no dead-letter queue; heavy "
     "synchronous work on a request path that belongs in a job; per-request creation of "
     "clients, connections or pools"),
)

SECURITY = (
    ("Injection and execution",
     "SQL, NoSQL, command, LDAP, XPath or template injection from string-built queries "
     "or commands; eval/exec or dynamic imports of input; unsafe deserialization "
     "(pickle, yaml.load, Java/.NET native serialization, node-serialize); server-side "
     "request forgery from user-supplied URLs; path traversal from user-supplied paths"),
    ("Access control",
     "a route, handler or resolver with no authentication or authorization check; an "
     "object fetched by id with no ownership or tenant check (IDOR, cross-tenant read); "
     "mass assignment of request bodies onto models; privilege decided by the client"),
    ("Secrets and crypto",
     "hard-coded secrets, keys or tokens; secrets or personal data written to logs, "
     "errors or responses; TLS verification disabled; MD5/SHA-1 or unsalted hashes for "
     "passwords; ECB mode, static IVs, home-grown crypto; JWTs accepted unsigned, with "
     "alg none, or without checking expiry and audience"),
    ("Web",
     "XSS through innerHTML, dangerouslySetInnerHTML, v-html or unescaped templates; "
     "open redirects; CORS allowing any origin with credentials; missing CSRF "
     "protection on cookie-authenticated state changes; debug mode or stack traces "
     "exposed in production"),
    ("Infrastructure",
     "IAM policies with Action or Resource \"*\" beyond what is needed; public S3 "
     "buckets or objects; security groups open to 0.0.0.0/0 on admin or database "
     "ports; storage or traffic unencrypted; logging, CloudTrail or audit turned off"),
)

_CATALOGUE = (
    "Scalability and cost:\n"
    + "\n".join(f"- {area}: {what}." for area, what in SCALABILITY)
    + "\nSecurity:\n"
    + "\n".join(f"- {area}: {what}." for area, what in SECURITY))

_INTRO = (
    "CRITICAL SECURITY AND SCALABILITY HAZARDS - mandatory for every review, whether or "
    "not the project's own instruction files mention them. The catalogue below is "
    "examples, not a complete list: flag anything that would equally open a security "
    "hole, or fail, slow down or run up cost as data, users or traffic grow. Check every "
    "changed line against it, including code that only calls a helper doing one of "
    "these. Never excuse a hazard because the data is small today, a comment promises "
    "to fix it later, or tests pass.\n")

PR_TEXT = (
    _INTRO + _CATALOGUE + "\n"
    "Report each one as its own finding naming the hazard (for example "
    "'DynamoDB Scan on a request path'). A DynamoDB Scan, and every invasive data or "
    "infrastructure change above (a new or changed GSI or LSI, a key change, a table "
    "replaced, a large-table migration, stateful resources deleted), is CRITICAL wherever "
    "it is - it changes functionality, performance, cost or scalability for everyone "
    "using that data - unless this repository's own instruction files (the PROJECT "
    "INSTRUCTION FILES block) expressly allow or require that change: then follow them "
    "(see INVASIVE OPERATIONS THE PROJECT'S FILES ALLOW) rather than block it. Any other "
    "hazard is Critical when it is on a request, API, event or "
    "scheduled path, exposes or corrupts data, or grows with the data, and at least High "
    "anywhere else (a one-off script included, unless it is bounded and says why). "
    "Either one asks for changes. Give the concrete fix (for a Scan: a Query on the key "
    "or an existing index, a paginated and bounded read, or an export; for a new GSI: "
    "whether an existing key or index already serves the access pattern, and if not, how "
    "the backfill and its write cost are planned).")

DOC_TEXT = (
    _INTRO.replace("Check every changed line", "Check everything the document asks to "
                   "build, and every access pattern, query and flow it specifies,")
    + _CATALOGUE + "\n"
    "A design that would build any of these - a DynamoDB Scan, a new or changed GSI or "
    "LSI, a key change, a table replaced, a large-table migration included - is a "
    "Blocker under the non-negotiables (category Security or Scalability) at every "
    "scrutiny level, naming the hazard and the design that avoids it (for a Scan: the "
    "key or existing index the access pattern needs; for a new GSI: why no existing key "
    "or index serves it, and the backfill and write-cost plan). The one exception: a Scan "
    "or an invasive data or infrastructure change that this repository's own instruction "
    "files expressly allow or require - then follow them (see INVASIVE OPERATIONS THE "
    "PROJECT'S FILES ALLOW) rather than block it. A document that leaves an "
    "access pattern open where the obvious implementation is one of these is at least "
    "Major.")
