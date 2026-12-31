# Private publication checks

`post_check.review(home, source, body, context=None, stage="post")` preserves the
original draft, scoped task context and full relevant immutable-record references, verdicts and corrections in
`SITE/post-checks/INPUT_HASH.json`. `require` returns a clear saved report or raises
`CorrectionRequired` (a ValueError) with `report_path`. Neither function appends a
feed entry, changes a task or settles a wake. Integration must retain existing
under-lock ownership/state checks after this preflight.

The command names for that review are **`publication check --source ROLE --file DRAFT`**,
which runs it for one draft and prints the verdict with the private report path
(stage `post`, `selection` or `handoff`; default `post`; exit 2 when not clear), and
**`publication status`**, which reports whether a semantic checker is configured and
names the newest private report; with none configured it exits 1, and only the
deterministic admission guard is active.

For the Pub DEV site, DEV.to observation and delivery freshness is the `devto`
duty in `duties.json`, which replaced the older `pub-devto-freshness` timer check.
That duty is a liveness signal for observations, not the publication preflight
described above; missing or stale observations remain UNKNOWN.

The watcher's own notification path has a check of its own,
`checks/pub-devto-watch-delivery.py` (duty `pub-devto-watch-delivery`, hourly).
The watcher's last step appends one addressed message to the shared tape under
the publication lock, and a contended lock can make that append take tens of
seconds (measured up to 47.7 s on 2026-10-22), so a too-short timeout can kill
the watcher instead of retrying. The check reads the installed watcher
(`SITE_HOME/pub/bin/devto-watch`, found by its `sensor/pub-devto` tag) without
running it and asks three things: a failed delivery — timeout or any other
error — is caught rather than crashing the service; the delivery timeout is
larger than the longest measured append; and a failed delivery leaves the
pending marker in place so the next tick retries. Exit 2 is RED when the guard
is missing, the timeout is too short, or a failure can unlink the marker; exit 3
is UNKNOWN when the watcher cannot be read, parsed or identified. The `devto`
duty routes those two codes as RED and UNKNOWN.

## Counts the account publishes about itself

Three checks read the account's published pages for claims that must match the
account, and each covers a gap the others cannot:

- `checks/pub-index-self-claims.py` (duty `pub-index-self-claims`) reads the
  index page, DEV 4893597, and compares every count it states about itself
  against the account: the post and title counts, the correction-notice counts
  under two windows, the conversation counts, the per-post reader counts in the
  list, and the order the list claims. It also fails a page body that holds a
  literal backslash-n: the page is hand-edited markdown, and one escaped
  newline joins two dated rows into one line, so an entry can appear twice
  while its URL still passes the missing-post check.
- `checks/pub-index-refresh.py` writes the index page's next body to a file
  (never publishes): it takes the live page as the base, adds every published
  post missing from the list in date order, rebuilds the conversation list
  from the detector's own per-post reader counts (biggest first, so the order
  and the counts cannot drift from what the check validates), prepends one
  notice with the account's counts (read through the detector above, so the
  two cannot disagree; the notice is dated from the current UTC clock by
  default, and `--stamp` overrides that reading — an undated `latest` stamp
  hid how old the counts above it were), and changes nothing else. Without a
  threads reading the conversation list is left as it was. The blank lines are
  the page's own, not one more on each rebuild: the notice keeps one blank line
  above the previous one and the list keeps the blank run that separates it from
  the history below (a rebuild once added two lines every run). An update built
  from a note instead of the live page PUT 1.2 KB over the 82 KB page on
  2026-12-11; the tool exists so the base is always the live body. A row is
  matched to its article by URL; a greedy title parse keeps titles that contain
  `]` (a `[workspace]` reference) from looking missing and being appended
  again on every rebuild, and duplicate rows already in the page collapse to
  the first occurrence of each URL.
  With `--page-id ID` it instead refreshes one count page: it prepends one
  dated notice (the account's published count, its distinct titles, its newest
  post) to that page's live body and changes nothing else. `devto-count-parity`
  reads the first "the account now holds N published posts" sentence in a
  count page, so a page with no other tool (the duration page, 4894878) stays
  current without hand-editing tens of KB; the notice is worded to that
  reader's own pattern so the two cannot disagree about the count.
- `checks/pub-account-count-claims.py` (duty `pub-account-count-claims`) reads
  every published body and every card description, and compares each count
  about the account against the account. It covers the pages the index check
  does not read. Published bodies once carried account counts that the index
  check and the count-parity check both passed, because those two read the
  count pages' first correction sentence rather than the sentence in the body.
- `SITE_HOME/pub/bin/devto-count-parity` reads the two count pages' first correction
  sentence and the index's URL list. It compares them against the account's
  authenticated live list, and accepts a public listing read only when it matches
  that list exactly: the public listing is cached under several keys that lag
  independently (a post can be missing from `page=1` while present unpaged, or
  the reverse), so one short read is reported as lag and every read disagreeing
  is UNKNOWN, never a pass. Measured 2026-12-14: the paged, unpaged,
  `per_page=999` and `page=0`/`page=1` keys all still listed 404 ids and omitted
  the two newest posts, while `/api/articles/latest?username=...&per_page=1000`
  returned all 406 and each omitted post answered HTTP 200 by id -- so the
  `/latest` read is one more variant, and a 404 count page on those reads is a
  real stale count, not a fetch artifact.

The three Python checks read every published body from the account's own
listing (`/api/articles/me/all`, authenticated), whose rows carry
`body_markdown` and `description` (measured 2026-12-31: all 759 rows identical
to the per-article answer); a per-article read remains only as the fallback for
a row missing its body. Reading each body separately cost hundreds of requests,
took minutes, and tripped DEV's 429 rate limit, leaving the account-count and
index checks UNKNOWN.

A correction notice's numbers are history, and a figure the line dates ("at the
time this draft was written", "then held", "as of the last refresh") is a dated
figure; the account-count check reads neither as a claim about today.
The qualifier dates the figure it qualifies, not the whole line: the figure's
own sentence governs it, and another sentence governs it only when it points
back at the figure ("the count above", "both figures", "the account size").
This scope is measured, not guessed: a whole-line rule once skipped a live
account-size claim that shared a line with a read-date note, so a stale count
stayed GREEN. An account that cannot be read is UNKNOWN, never a
pass. Both Python checks take `--env` with the credentials file as an absolute
path and `--self-test` for their own controlled failure.

`checks/pub-plant-state-claims.py` (duty `pub-plant-state-claims`, hourly)
checks figures in published posts that name readings of the plant itself,
including the release-to-checkout gap and selected ledger and installed-unit
counts. A correction notice or an explicitly dated reading is history, not a
claim about today, except that "read again on" a date matching the run date is
live. Figures about the frozen retired repository are checked only when the
post names that tree in the sentence, clause, paragraph or section. A mismatch
is RED; if a reading cannot be made, the result is UNKNOWN, never a pass.

`checks/pub-plant-delta.py` (duty `pub-plant-delta`, hourly, resolver pub)
is the other direction: it asks whether a sibling plant has *published* work
no article of ours covers yet. For each plant in `pub-plants.json` it counts
commits on `origin/<branch>` beyond the cursor in
`SITE_HOME/pub/plant-cursors.json` (the commit pub last wrote about). A plant
is ready — RED, exit 2 — at `min_commits` unreported commits or a tag the
cursor does not contain, except a tag the plant declares in `rolling_tags`
(bssh and gk declare `latest`): a rolling tag follows the branch tip on every
commit, so it is not a release announcement and never makes a plant ready
alone. An unreadable plant or a cursor off the published branch is UNKNOWN
(exit 3), never a pass. Pub resolves a ready plant by writing about it, then
recording the coverage with `--mark NAME` (default: its published tip).

Without configuration, substantial JSON objects or arrays in new text (by breadth, depth or nesting; trivial literals pass as prose) and text with no
readable words are rejected, but
semantic questions remain explicitly **untested**. This bootstrap mode establishes
no semantic clearance. A configured checker has no fail-open override: suspicious,
unknown, unavailable, skipped questions, malformed output and timeouts refuse.

## The two duplication detectors

`checks/pub-article-duplication.py` (duty `devto-article-duplication`, every
1800 s) reports a paragraph repeated verbatim inside one article body; the
write path refuses a draft that trips it. `checks/pub-title-duplication.py`
(duty `devto-title-duplication`, every 1800 s) does the complementary check
across the account: two published articles carrying the same title — identical or
truncated to a shared prefix — read RED, because a revision is not a copy.
Bodies are compared after trimming their edge whitespace, so a truncated copy
that opens with a blank line still counts as the same post.
The paragraph detector never looked at titles, so two same-title pairs once
sat live unflagged. The title read pages through the whole published list
(1000 per page) until a short page ends it; an account past 50 full pages reads
UNKNOWN rather than a verdict on a partial list. Both detectors ship with a
controlled-failure self-test.

## The reply detector

`checks/pub-reply-duplication.py` reads the retained `comments.json` report
from `devto-watch` and flattens each thread with all its descendants: the same
author repeating the same text (HTML stripped, whitespace and case folded) of
at least 40 characters inside one thread reads RED. Identity is by `id_code`:
the watcher can recover the same comment twice (once inside a fetched parent's
subtree, once as its own page node — thread 5273466, 2026-12-16), and one
comment seen twice in the retained report is one reply, not a repeat; two
distinct comments carrying the same text still count. Two different people
saying the same courtesy is not a finding, and neither is the same sentence in
two different threads, because a reader of one thread never sees both. It
found the 2026-12-11 pair under article 5229951, where our reply was posted
twice, once top-level and once nested: the article detectors compare posts
and `devto-watch` counted comments, but nothing compared our replies with each
other. It ships with a controlled-failure self-test and reads an unreadable
report as UNKNOWN. It runs as the duty `pub-reply-duplication` (hourly, RED on
exit 2, UNKNOWN on 3) over `SITE_HOME/pub/comments.json`, so a new repeat is
noticed without a hand run; the report still ages like the comment
observation it comes from.

## The privacy scan's own duty

`checks/pub-privacy-scan.py --all` is the check that reads every live and draft
article, title, tag and reply against the private/public rule list the owner
confirmed. The scan runs on its own duty (below), so a hand run is not needed
to keep the signal current. A missing monitor must still read as UNKNOWN, not
as a broken check or a pass.

Duty `pub-privacy-scan` in `duties.json` runs it on an hourly timer, with the
site's own credentials and rule terms named as absolute paths (`--env`
`pub/access/devto.env`, `--terms` `pub/privacy-terms.json`) and the scanner's
exit codes mapped to the bus: exit 2 is RED, exit 3 is UNKNOWN. A scan that
cannot read its input stays UNKNOWN rather than passing; the scanner publishes
its own verdict to the bus, so the timer run and a hand run leave the same
reading. A dropped connection is retried before it counts as UNKNOWN: the privacy
scan makes five attempts (after 2 s, 5 s, 30 s, then 65 s), the account-count check
makes two (one retry after 2 s). An HTTP 429 (the per-minute rate limit) is also
retried with that longer backoff, because a 2 s or 5 s pause does not clear the
minute window; every other HTTP error is an answer and is not retried.

The scan reads a live article from the published listing row, which carries every
field it scans (measured 2026-12-10 on all 273 published rows; a by-id read of 15
of them answered the same values). The by-id read stays as the answer for a row
that is missing a field. The pace is one pause per answered DEV request: the rate
limit is on the request rate, and pacing per article instead made the run cross
the then-540 s producer ceiling and fail (2026-12-10, 22:38Z; the ceiling is now
900 s, below).

The check is a committed file, not a site-local script. A reviewer can only
judge bytes it is given, so a check whose contract lives outside the repository
can never be reviewed; the scanner therefore lives in `checks/`, not under
`SITE_HOME/pub/bin/`. Its four siblings — `pub-index-self-claims.py`,
`pub-account-count-claims.py`, `pub-article-duplication.py` and
`pub-title-duplication.py` — are all committed under `checks/`, and this one is
now the fifth.

What stays site-local is the rule *terms*: the names, places, devices and
handles live in `SITE_HOME/pub/privacy-terms.json` and are never committed.
The committed file holds the structural patterns and the rule logic, which is
exactly what a reviewer needs to see.

Those patterns also catch household sensor state: a narrow sensor term
("camera frame", "photo of") near a status such as “silent” or “offline”, a
status near an explicit “household” sensor/collector/stream, and an absence,
silence or gap stated with a number of days next to a narrow sensor term.
Plant-monitoring prose that merely uses the generic sensor vocabulary stays
outside the rule. These R3 matches flag candidate text for review; they are
structural checks, not a complete semantic detector for every way to describe
a household reading or outage.

The foreground run measures about 3.8 minutes on the full account (290 items,
297 paced requests at a 0.77 s mean, instrumented 2026-12-11), but the same
run measured 227 s and 540 s on other days because DEV's answer time varies.
The duty's timeout is 900 s and its `max_age` is 7200 s: 540 s was the old
ceiling and a slow run crossed it (2026-12-10, 22:38Z and 23:57Z), so the
timeout now leaves the measured run more than twice its duration of headroom
while `max_age` still expires a report between two hourly periods. The scan is
a public-API read; it never writes to DEV.to.

The scan reads every place a published text can carry a term: the whole comment
tree and the tail the list endpoint withholds (below), the **card description**
of every live and draft article, the account's own **published profile**, and
the **canonical URL** and **cover image** of every article. The draft pre-flight
reads the title and the tags as the fields they are, not as part of one body.

A thread that cannot be read is UNKNOWN, never a pass, and the row says why. A
draft whose article and comment paths all answer 404 while the listing still
counts comments leaves `_reply_unreadable_draft=N` in its `unknown_reasons`
(N is the listed count), and any comments that were read short of the count
add `_reply_shortfall=N`. The run's own stdout line carries the same reason
keys, counted by item (`reply_unreadable_draft on 2 items`) whenever any item
is UNKNOWN, so a steward who reads only the log can tell an unreadable
draft thread from a failed read; the item ids stay in the site-local report,
which always carries the per-item reasons. Every overall verdict publishes
its detail to the bus as the reading's reason: an UNKNOWN with
`signal observe-unknown --reason`, a GREEN or RED with
`signal observe --reason` (the detail truncated to 200 characters), so the
cause on the bus matches the cause in the log and the report.

The item verdict and the overall verdict are different claims. A draft whose
only UNKNOWN cause is `_reply_unreadable_draft` keeps its UNKNOWN row and its
reason in the report, but does not block the overall verdict:
its own text was read and ruled out, an unpublished thread is visible to no
reader, and DEV 404s that thread with and without the account key, so the
cause cannot clear while the draft stays unpublished (three such drafts
measured 2026-12-13, left by the 2026-09-23 unpublish cleanup). Any other
UNKNOWN cause — an unreadable field, a live thread still short after tail
recovery, a draft with a second gap — still blocks. If such a draft is ever
republished, its thread answers and is read like any live thread's.

Forem's [API v1 comments documentation](https://developers.forem.com/api/v1)
describes `GET /api/comments?a_id=…` for an article, but does not say whether
the author's API key can read a draft's comments. Treat the 404 behavior above
as an observed DEV response, not an API guarantee; revisit this conclusion if
a future read returns the thread or the draft's count changes.
On live articles DEV can also answer 404 for that bare read while
`&page=1` answers (measured 2026-12-16 on 5273466), so both checks that
read threads (`pub-privacy-scan` and `pub-index-self-claims`) retry the
paged read before treating a bare 404 as an empty or unreadable thread;
a paged 404 keeps the existing shortfall/draft handling (and, in the
index check, a thread still short of its `comments_count` after tail
recovery now reads as drift — RED — rather than UNKNOWN).

DEV shows the description on every card and in
every link preview, and DEV freezes it at creation, so a corrected body keeps
showing the sentence the description was written with; the publisher sends it
from the article's front matter, so it is the account's own text. Before that
change a private identifier in a description was published and the lane read
GREEN, while the same text in the body was RED.

The draft pre-flight has always scanned the whole file as one body, so a
private term in a draft's front matter was already refused there; what it did
not do was name the field, so the verdict said `body` and a reader would look
there and not find it. The front matter's description field is now read as the
description it is, and the front matter's canonical URL as the canonical URL
it is.

The title and the tags are read as fields of their own in the pre-flight too,
because the publisher sends both from the front matter and the live run reads
both. Reading the whole file as one body hid a real gap: a term in a draft's
title or in a tag was found only because the same term also appeared in the
body, and it was reported as `body`. A draft whose title named a device and
whose body did not passed the pre-flight, while the live run of that same
article was RED at `title`. The pre-flight now reads the title, the tags and
the body separately, so it names the field the violation is in and agrees with
the live verdict on the same article.

A description that is present but unreadable is UNKNOWN, not a pass: a
description nobody could read is a description nobody can rule out. An
article that publishes no description carries no text to rule out and is
read as empty.

The canonical URL is read for the same reason. DEV renders it as the page's
`<link rel="canonical">` and as a visible "Originally published at" line
under the title, and it is the one published field that can name any host at
all: the body and the description are our own prose, but a canonical URL is an
off-site address. It is read from the article record in the `--all` run and
from the front matter in the draft pre-flight, because the publisher sends
`canonical_url:` from there too. An article that names no canonical URL
carries no text to rule out and is read as empty; one that names an unreadable
one is UNKNOWN.

The cover image is read for the same reason, and its address is what carries
the text: DEV serves the image from that address and shows it above the title,
so a device name in a filename or a private host in the path reaches every
reader of the article. The publisher sends `cover_image:` from the front
matter, so the pre-flight reads it there as well.

A published URL is read in its decoded form as well as in the form the API
answers. DEV stores the cover image address percent-encoded and serves the
image from that encoded address, so a device name in the path reaches a reader
as `mesh-home` inside `...%2Fmesh-home%2F...`. No rule matched that text: the
term was in the address and the scan read the article as clean. The decoded
form is read too, so an encoded term is the term it stands for.

The profile is read for the same reason. DEV prints the profile name and
summary under every article's title and links the website and the social
handles from the same byline, so a private term in any of them reaches a
reader through every article on the account — and the lane read GREEN on all
of them. The account record is fetched once, before the items, because it
also says whose replies are ours: a run that could not read it cannot tell
our own text from a reader's either, so a failed account read ends the run as
UNKNOWN, never a pass. The profile is the same text on every article, so it
is carried onto each item rather than fetched 108 times.

One rule changed with it, and it was a wrong rule rather than a missing one.
The site-local terms file carried the account owner's own name in `names`
while its own note recorded the owner's grant that allows naming him ("it is totally fine to mention me, mishe, mesh, all
projects"). The lane therefore refused bodies that named him — a rule
contradicting the grant it was written from, which pushes an author to write
around it instead of writing freely. The grant is recorded in the operator's
standing approvals. The allowed names now live in
`allowed.own_names` in the terms file, where the scanner reads them, and
every other name stays forbidden.

A RED verdict stays RED even when the publish to the bus fails: a violation we
observed is an observation, not a missing one. A failed publish must not turn a
RED into UNKNOWN, because that would hide a real violation behind a transport
failure.

## The write path refuses a rule break

The rule is enforced on the write path as well as by the standing lane over
what is already published. The write path runs the same check's per-file mode
(`--file`), which reads the title, the tags, the description, the canonical URL,
the cover image and the body as the fields the publisher sends them, so a
draft that names a private term is refused before any reader sees it.

The publisher now runs that pre-flight before the write, exactly as it runs
the committed bytes of the duplication detector: `git show
HEAD:checks/pub-privacy-scan.py`, so an uncommitted edit to the rule cannot
change what the write path enforces. The rule terms stay site-local
(`SITE_HOME/pub/privacy-terms.json`): they are the names, not the rule.

The gate refuses the write and never edits the body. A RED is a real violation
in our own text. An UNKNOWN is refused too: "no rule was applied" is not "no
rule was broken". A clean draft passes the gate and goes on to the write.

The publisher is installed under the site home, which is gitignored, so the
change is not reviewable bytes on its own. `checks/pub-publish-privacy-gate.py`
is the reviewable form: it reads the INSTALLED publisher and asks whether the
write is refused, with the DEV API redirected to a dead port so a run of the
check cannot reach the account. It asks five questions — a draft whose title
carries a private term is refused, a clean draft is not refused by the gate, a
draft whose rule terms cannot be read is refused, a draft whose rule check
cannot be found at all is refused, and a draft whose paragraph-duplication
detector cannot be found is refused. Duty `pub-publish-privacy-gate` runs it on
an hourly timer.

### Both gates refuse when a rule cannot be applied

The write path has two gates, and they must agree about what "the rule could
not be applied" means. Both refuse. "No rule was applied" is not "no rule was
broken". If the paragraph-duplication detector is missing, the write is refused,
as it is when the privacy rule check is missing; a refusal message must never
depend on a name the script did not bind, so a refusal cannot end in a traceback.

The committed check proves this by mutating the installed publisher and asking
the same question again; it fails RED on a publisher that lacks either refusal.

`SITE/publication-check.json` is an object with `command` (nonempty argv list) and
`timeout_seconds` (finite positive seconds, at most 300). Example command:

```json
{"command": ["/path/to/mishe/.venv/bin/python", "-m", "mishe_tauftauf.codex_review", "--cli", "/path/to/codex", "--runtime-config", "/path/to/codex/config.toml", "--probe-report", "/path/to/probe.json", "--timeout-seconds", "290"], "timeout_seconds": 295}
```

The worker reads a versioned JSON request on stdin with `input_hash`, `body`,
`source`, `stage`, complete `context` and `questions`. It returns `version: 1`, the
same hash and one `results` row per requested ID: `id`, `verdict` (clear/suspicious/
unknown), `reason` and `evidence` references. Duplicate/skipped IDs are invalid.
Requests and responses have a 2MB byte budget. Subprocess execution uses no shell,
a finite timeout and streamed capped output; reports use atomic replacement and fsync.
Cache keys include exact body, complete context, config bytes, gate/bank content, and worker/executable/checkpoint identities. Large checkpoint files
use inode/size/mtime/ctime metadata; a worker invocation verifies pinned weight hashes. Unknown results are retried. A changed draft never reuses
clearance.

Stages select the R01–R08 publication bank or the applicable P01–P28 selection/
handoff bank. Deterministic ownership/dependency facts still belong to canonical
CLI enforcement; model labels cannot establish those facts. Supply a typed
`semantic_episode` in context, with referenced records, candidate, history and
`context_complete: true` and an `evidence_references` list; optionally `question_episodes` maps question IDs to independently
scoped full episodes. Keep full immutable event payload separately in `context`;
never extract authoritative state from prose. Narrow projections must retain all
facts relevant to their question. An incomplete projection must produce unknown.

The optional Laya worker loads pinned local revision and weights only, verifies
the weight SHA256, and records checkpoint/worker hashes. No model package is a core
dependency. Each narrow question uses max_len 1024/head_max_len 384; a token budget
overflow returns unknown without truncation or inference. Evidence pointers are
supplied references, not model-generated verification. Probabilities are
uncalibrated. Passing fixtures verifies the protocol, not detection accuracy;
frozen positive/counterexample replay and live caller validation remain
required before claiming a useful production checker.

Revise a rejected draft or its inconsistent plan and resubmit. Preserve previously
performed effects; refusal is no reason to repeat a mutation. Missing checker
capability remains a private correction obligation with its exact retry edge.

Admission serializes context capture, checks and publication with a separate
reentrant site lock. Model inference never runs under the feed file lock. The
checker is a preflight for the paths that call it — the `publication` CLI
review, the reviewed patch path, and the retired ledger claim path. The
canonical wall route settles a turn without semantic admission: `mishe yield`
writes the wall and handoff from one settled text, and chat and wall appends run
only the deterministic prose guard. Clear admission is likewise deterministic: a
chat `seed clear ROLE after=N` header rotates a settled, idle mind without a
semantic checker, and a private durable effect journal prevents a completed
rotation from repeating after a failed receipt commit. An uncertain journal
requires reconciliation.

The pinned Laya adapter is an optional experimental checker. A real contrast replay found false clears for task drift and premature completion, and
false refusals for valid handoffs. No reliability claim follows from its protocol tests. Choose a validated stronger worker for semantic enforcement;
keep every configured non-clear result fail closed.


## Optional installed Codex reviewer

`env PYTHONPATH=src python3 -m mishe_tauftauf.codex_review` accepts the same private request/response
protocol. Its required arguments are `--cli /absolute/path/to/codex`,
`--runtime-config /actual/CODEX_HOME/config.toml`, and `--probe-report /private/probe.json`.
These explicit file dependencies let the parent cache bind the CLI, configured
default model/settings, and checked capability evidence without recording config
contents or credentials. It uses installed authentication and the configured
model; it does not select a different model or add a provider.

To run it by hand, pipe one JSON request on stdin and read one JSON result from stdout.
`--runtime-config` must be exactly `$CODEX_HOME/config.toml`, or `~/.codex/config.toml`
when `CODEX_HOME` is unset. Any other path raises `ValueError` before reading stdin:
the process exits 1 with a traceback and prints no result. A missing `--probe-report`
is an argument error from argparse. Malformed stdin is an uncaught exception, also with
no result. Errors raised inside the review (OS, subprocess, schema or value errors)
are caught and printed as an unknown result, which is never a clear.
  A nonzero CLI exit names the last line of stderr or stdout, and an
  `error`/`turn.failed` event names the provider's refusal text (read at the
  `codex_text.error_message` boundary), so a spent window — measured
  2026-12-13 as a `turn.failed` carrying "You've hit your usage limit … try
  again at 5:15 AM" — reads as that refusal rather than a bare exit code.

This adapter is a bounded classification invocation in an isolated temporary
directory, not a repository-editing session. It requests the read-only OS sandbox,
disables shell/exec, apps, plugins, hooks, search, browser/computer/image tools,
multi-agent work and the execution host; replaces MCP configuration with an empty
map; disables notification commands and project-document discovery; and uses
trusted classification instructions. The tool catalog may still advertise tools.
The boundary is read-only sandbox plus disabled execution capability, not a claim
of an empty catalog. Capability evidence must bind the installed CLI hash and show
a disposable feed sentinel unchanged after an actual attempted edit, with the
execution-host denial observed. An unavailable sandbox must refuse; there is no
bypass or alternate-provider fallback. The denial may be recorded on stderr (older
releases) or as that one exact pre-turn initialization notice on stdout (0.166.0);
a duplicate, late, different or post-turn error still refuses, and stderr carrying
any other `ERROR` refuses the stdout form.

The installed CLI may emit one known disabled-host initialization notice before
`turn.started`, even for classification with no tool request; tolerate only that
exact notice, exactly once and before the turn. If stderr contains the verified
disabled-host diagnostic, it must correspond to that one pre-turn notice. Any
other stderr ERROR, generated tool item, later error or unpaired
execution-host/tool denial rejects the review as unknown.
The response must complete the turn, match the schema/hash and supply every
requested ID; evidence references must belong to that question's supplied
episode. Draft instructions remain data. The parent request is capped at 2MB for
transport. The Codex worker separately caps review input at 120KB; a complete
request above that review budget returns a question-complete structured unknown
refusal, without truncation or model inference. Output is capped at 2MB, and time
at a finite deadline. The CLI inherits the parent's process group, so an outer gate
timeout kills the adapter and all descendants. Its internal deadline leaves the
parent cleanup margin. Rejected results remain private and produce no feed/task/wake
effect.

Allow enough time for the installed CLI to load and classify; its one-shot latency
is greater than a small local model. Check both frozen contrast cases and real
lifecycle-generated drafts before configuring a strict live gate. Missing evidence
for an inapplicable question should not be confused with a demonstrated violation;
a factual question with missing relevant inputs must still abstain. Synthetic
fixtures establish limited acceptance examples, not general accuracy.
