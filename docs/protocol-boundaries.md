# Protocol boundaries

Textual protocol interpretation belongs to the literal boundary files named in
`parsing-policy.json`. Internal consumers operate on decoded values. Human prose
in walls, chat and documents is opaque content, not a protocol to mine for state
or authority. An adapter reads only the forms it names: a feed entry's first line,
a marker it looks for in a body, or a wall document. Everything else stays opaque.
Append chat through the canonical CLI, for example
`mishe wall dm --source ROLE --to OTHER --text TEXT`. Give exactly one of `--text`
or `--file FILE`.

## Terms

Terms used below:

- **Tape**: the shared, append-only message log every mind reads. See
  [How a mind chooses](how-a-mind-chooses.md).
- **Feed entry**: one tape record as `feed.py` hands it to a reader: a `source`
  (who wrote it, such as `seed` or `operator/permissions`) and a body.
- **Adapter**: a module that decodes one named text form at the boundary. The
  policy file `parsing-policy.json` lists the approved ones.
- **Boundary binary**: a Rust helper that does byte-level decoding for one
  adapter. Its input and output rules live in a `CONTRACT.md` next to its
  source. See [POSIX binaries](posix-binaries.md).
- **GOLDEN**: a recorded answer set that a test compares against, so a
  replacement decoder must reproduce the old answers.
- **Fails closed**: on a malformed or missing input the reader raises or reports
  UNKNOWN, and does not substitute a default.

## Chat and wall adapters

The chat and wall adapters are `src/mishe_tauftauf/chat_protocol.py`, which decodes
the machine records a feed entry carries, and
`src/mishe_tauftauf/wall_text.py`, which owns the forms a wall document and an
addressed message are written in. Both are named in the policy.

`chat_protocol.py` reads those records. Each reader takes the form it names and
nothing else:

- `decode_lifecycle` reads the first line of an entry from the `seed` source only:
  `seed wake`, `seed yield` or `seed clear`. Later lines are prose, with one
  exception: a `seed yield` body may carry a line that begins `Turn settled (STATE);`.
  The first such line sets the yield's `result`. `seed_board.py` reads it into
  `Work.result`, but that path has no production caller. Nothing in the current
  `src/` writes that line: `mishe yield` (`yielding.settle`) records the result in
  the yield receipt `wakes/<key>.yield.json` and the wall, not in the chat tape, so
  the reader only sees it in tapes written by an older build or in test fixtures.
  The `sense.seed.settle-result-mix` reading in `discovery.py` does not read the
  tape at all: it counts the settlements in those receipts (`result`, `settled_at`). Other
  later lines stay prose. A malformed reserved control sentence from that source
  raises `ProtocolError` instead of being read as ordinary chat.
- `decode_site_sync` reads the coordinator's `[site-sync]` marker from the `sync`
  source. Its JSON payload must have exactly `target` and `core_sha`: `target` is a
  non-empty string of at most 255 characters with no CR, LF or NUL, and `core_sha` is
  40 lowercase hex digits. A malformed marker or payload raises `ProtocolError`. `decode_kernel_sync_target` reads the target
  suffix of a kernel-sync task identity.
- `decode_market` reads the reserved market records. The legacy single-line forms
  `announce:ID:requires=QUAL`, `bid:ID:qual=QUAL:available=N` and `award:ID:winner=ROLE:bids=N`
  are matched whole against the first line. The `[task-announce]`, `[task-bid]` and
  `[task-award]` forms read the JSON line that follows the header and must carry the
  same identity. A malformed market record raises `ProtocolError`; it is not dropped.
- `has_task_opportunity` looks for one named marker line, `receipt_line` returns a
  receipt's own first line (`feed.py` matches the `seed observation` form against
  it), and `grounding_ack` looks for a `grounded:<digest>` acknowledgement anywhere
  in a body, where the digest is 7 to 40 lowercase hex characters on a word
  boundary, so a SHA prefix matches and free prose does not.
  `grounding_ack` has no production caller: only
  `tests/test_chat_protocol.py` calls it, so nothing in `src/`, `tools/` or
  `checks/` consumes the value it decodes.
- The AutoGen-style and PARADISE vocabularies (`CONVERSATION_PATTERNS`,
  `AGENT_CAPABILITIES`, `CONVERSABLE_ROLES`, `CHAT_TERMINATION_TOKENS`,
  `AUTO_REPLY_LIMIT_DEFAULT` and the `PARADISE_*` constants) and their predicates
  and computations (`is_conversation_annotation_required`,
  `conversation_pattern_is_valid`, `agent_capability_is_valid`,
  `conversable_role_is_valid`, `auto_reply_limit_is_valid`,
  `next_speaker_is_valid`, `is_termination_token`, `paradise_kappa` and the
  other `paradise_*` functions) have no caller outside `chat_protocol.py`, tests
  included. `CHAT_VOCABULARY_POLICY`, the constant that says the vocabulary is
  advisory, has no caller either. They gate nothing and emit no bytes. They are
  not machine records a feed entry carries.

## Wall text

A newcomer note: `wall_text.py` is the boundary that decides what counts as a wall document,
an addressed message or a near-miss DM. Anything else in a wall or chat body is opaque content.
`wall_text.py` reads three kinds of text:

- A message's first line. `dm_recipient` reads the canonical `[dm] to=ROLE` line:
  the slug must be valid and the recipient must not be the sender. It also reads the
  natural prose form, as in `health to genome: ...`, which addresses a recipient only
  when the named role is one of the roles the caller passes and is not the sender.
  `mishe append` passes the declared roles; `addressed` passes only the role whose
  inbox is being tested.
  `near_miss_dm` catches any first line that opens a DM in no address form:
  `[dm] to=TOKEN` whether words follow the token, it ends in a separator
  (`[dm] to=ROLE:`) or it stands alone; `[dm] ROLE:`; and the bracketless
  `dm to=ROLE` / `DM to=ROLE` in any case. In `mishe append`, when `dm_recipient`
  gives no recipient, the entry is recorded as plain chat and wakes nobody. A
  warning is printed when `near_miss_dm` finds such a first line; an ordinary
  plain-chat entry is silent. It warns rather than
  addresses because the token is not exactly a valid role slug, so the recipient
  it names is not woken. A canonical `[dm] to=ROLE` that parses but names no role
  the site declares is recorded too, without touching an inbox; `mishe append` and
  `mishe wall dm` warn through `undeclared_recipient_warning` that no wake here
  serves that recipient. `mishe wall dm` is the canonical writer.
  `first_line` returns that line alone and `sender_role` strips a `mind/` prefix
  from a feed source. The System 0 `dm_triage` classifier and the
  `record_tag`/`message_subject`/`failure_notice` readers it used were retired on
  2026-12-11 (no consumer, no outcome); `sender_role` has no caller outside
  `wall_text.py` and its tests.
- A feed entry's first line. `addressed` reads it. The permission header
  `[permission] id=... decision=granted|revoked owner=...` counts only when the
  entry's source is `operator/permissions`. `addressed` is defined in
  `wall_text.py`; the waking and mail readers import it from there by one
  route or another: `wall.py` re-exports it for `wake.py` and `plant_view.py`
  (`from .wall import addressed`), while `feed.py`, `engine_omp_rpc.py` (the
  RPC engine's unread-mail scan) and `tools/check_session_watch_routing.py`
  (through `wall.addressed`) reach the same definition.
- A wall document or a body as a whole. `is_peer_copy` decides whether a note is a
  peer's wall document, so a write that would reproduce one is refused; trailing
  newline bytes at the end do not count (a trailing space or carriage return does).
 `is_placeholder_only` decides whether a note is only the wake dossier's
 `<(see SITE_HOME/walls/ROLE.md)>` pointer (optionally with the runner's
 `Wall time` line), so a yield that echoes that pointer instead of the wall is
 refused and audited as `placeholder-notes` rather than clobbering the real
 wall; prose quoting the pointer is not caught.
 `document_digest` gives that same document identity as
 a digest, so notes that exist only in the write audit log still have one. The
 audit log is decoded by `decode_audit_entries`. Two readers look at less than
 the whole log: `recent_audit_entries` reads its tail, backward from the end in
 growing chunks, for the history guard on a wall write, and `latest_audit_entry`
 scans backward in growing chunks to the newest entry matching a predicate,
 which is how a wall's provenance line finds the newest write of that exact
 document. A long-lived log is therefore not faulted into every wall write or
 render.
 `heading_present` and
  `ends_with_newline` read a document's headings and its last character.
  `names_sender` looks for a role as a whole token in a body, and
  `strip_render_volatile` blanks the growing age and cache stamp in a body so a
  digest does not change with the clock. `strip_render_volatile` has no caller
  in the tree: no code path in `src/`, `tools/` or `checks/` calls it.

`checked_reviewer_model` is the one function here that reads configuration rather
than wall text. It accepts a reviewer model id only when the id starts with
`claude-haiku-`, and `wall_review.py` calls it on the configured id.
Everything the adapters do not name stays opaque.

## Reader pages and patch review

`page_paths_text.py` reads one form of the reader book: the repository paths a
Markdown page spells. `SUFFIX` is `.md` and `REFERENCE` matches a token that
starts with a word character and ends in a file suffix (`py`, `md`, `json`, `sh`,
`rs`, `toml`), in first-appearance order; a token that begins `./` cannot match,
so none needs trimming. Whether a token names an existing file, and whether it
joins a delivery review, is the caller's decision, not the adapter's.
`referenced_modules` resolves both fully-dotted package names
(`mishe_tauftauf.wall_patch.review`) and bare module names used with an
attribute (`engine_router.has_free_route`, as `docs/claude-quota.md` spells it):
the latter is tried as `<root>/<name>.py` and `<root>/<name>/__init__.py` under
`src/mishe_tauftauf`, `checks`, `tools` and `src`, in that order, with the
caller keeping the first candidate that exists. A path suffix such as
`engine/routes.json` is not a bare module because the name is preceded by `/`.
`release_promotion._described_paths` composes it: a review supplies the changed
paths' bytes and bounded caller/import excerpts from the reviewed tree; on its
own a changed file describing a rule implemented elsewhere lacks that
implementation, leaving the reviewer unable to trace it. Every changed file is a
source, not only a Markdown page (release a5504a5f: `tools/wake_view.py` names
`checks/wake-waste.py`); a non-page source must itself be UTF-8 text. The
composer adds described files as unchanged review entries, module code first
(`.py`), then other code and data, then prose (`.md`, `.txt`), each at most
256 000 bytes, with no count cap and 320 000 bytes in total. Under
byte pressure those added entries are pruned first, in reverse order, before
symbol excerpts; each omission is named in `omitted_over_limit` and makes
`context_complete` false, so the review stays inconclusive rather than claiming
complete evidence. The
`wall_patch.recovery_context` adds a third source to the same request: the
modules named by a release's retained recovery commands (`-m NAME`, or the
`mishe_tauftauf` imports of `-c CODE`), whole rather than windowed, at most
four of them. It reads both the nested `recovery.observation_argv` and
`recovery.revert_argv` shape and the older top-level `observe_argv` and
`revert_argv` shape. The recovery evidence names those commands, and a reviewer
cannot check a recovery claim about code it is never shown: of 178 retained
`unknown` verdicts, 81 said the recovery path could not be verified. A module
the reviewed tree lacks is named `recovery:<module>` in `unresolved`, never
dropped silently; a module the patch itself changes is already supplied.
The reviewer is an external model, so an added file must stay inside the release
tree: a token that resolves outside it (a
spelled `..` segment, which the adapter permits) or that does not resolve to a
regular file in it is dropped, never read or handed over, never guessed. A file
whose bytes are not UTF-8 is
dropped too — `patch_text.is_utf8` gates it — because the reviewer receives
described files as readable text. The changed manifest is different:
`wall_patch.review` reads each entry through `patch_text.reviewable_text`, so a
binary entry (an image in a release) reaches the reviewer as a size-and-sha256
marker instead of failing the whole review as a `review_error` (bc2e7941,
cf64f762).

Which files count as callers of a changed name is decided by
`wall_patch._reference_index`. A file counts when it `from`-imports the name, reaches
it as an attribute of a package submodule (`early_floor._own_cgroup` after
`from mishe_tauftauf import early_floor`), or names it in an exact string constant
(`monkeypatch.setattr(mod, "name", ...)`). A bare `import <module>` of a repo-root
corpus module counts the same way: a `tools/` script's `import frame_label as fl`
(after its `sys.path` insert) binds `fl` to that module, so `fl.decide(...)` is a
caller (added in 5ae9f12bf; 6695463cc keeps the full-name comparison). A dotted `import <module>.sub` of a repo-root
module does not bind an alias. A file that uses the bare name without importing it
does not count.
A whole submodule the patch imports but does not change (`from . import sub`) is included as an
excerpt, not whole: `_reduce_definition` keeps its imports and the statements that define a name the
patch changes or imports, and replaces each other run with a one-line `# omitted lines N-M (bytes)`
note. What the patch reads through the submodule (`sub.CONFIG.MAX_PAD`) counts as a wanted name, so
the attribute chain is followed to its root, the name the import binds, and a nested read keeps the
definition it needs (d706c9b03; before it only `sub.name` did, and the module was reduced to its
imports and docstring). Within a reduced whole module, a kept top-level
definition also keeps one level of same-module callee definitions it names, so
a kept entry point's direct path is visible without pulling the whole module.

One excerpt is capped at `CONTEXT_EXCERPT_BYTES` (256 000, raised from 64 000):
an oversized entry is reduced to its imports, header and the statements that
define or name a wanted name, and only a reduction still above the cap is
hard-cut and named in `truncated`. At 64 000 a 415 KB submodule the patch
imported was cut to 64 KB and its review came back `unknown` naming the
definitions it could not see (716afa9d, 2026-12-11), while the request used
877 737 of 1 750 000 bytes; at 256 000 the same request is 1 076 388 bytes, with
the reduced excerpt at 255 250 bytes and nothing truncated. `context_total_bytes()`
keeps symbol context up to the transport headroom (`MAX_REVIEW_REQUEST_BYTES`
minus `CONTEXT_REQUEST_HEADROOM_BYTES`, 200 000), with a floor of
`_CONTEXT_TOTAL_FLOOR` (640 000 bytes); a non-default `CONTEXT_TOTAL_BYTES`
override wins. The floor is the backstop when many entries are large or the
transport cap is tightened.

Each changed name's call sites are sent as bounded windows (two lines either
side) up to `CALLER_SITES` (200, raised from 60 by f40b8add9). Across all
changed names at most `CALLER_TOTAL_SITES` (600) windows are kept: the total is
what the symbol-context budget actually pays for, and with only the per-symbol cap
three broad names filled it while every later imported definition was omitted
(measured on the 5130e26a review: 17 modules omitted, 6 caller labels
truncated). A name that keeps fewer windows than its sites is named in
`truncated`, which makes `context_complete` false; at 60 the changed `main` of
7fd9252b had 109 sites and its review came back `unknown`, while 200 sites fit
the same request budget. The caps count windows, not bytes, so the request-size
pruning above still applies after them.

Each changed entry also carries its full after-text beside the diff
when the file is at most `MAX_CHANGED_AFTER_TEXT_BYTES` (131 072 bytes, raised from
65 536 by cf61c3faf); a larger file keeps only the diff, because the diff already holds
its new bytes and both together overflowed the request budget (1d2f45b9). At 65 536 a
large file's rest was cut out of review (6ba7e300's `tools/map_tiles.py`, 75,871 bytes). A hunk that calls a same-file
helper needs the after-text to see it (01764e6c was judged `unknown` for missing
`PACE_MIN_WINDOW_MS` and `_is_num`); an unchanged entry, which has an empty diff,
always carries its after-text.

Every patch review request must also fit
`MAX_REVIEW_REQUEST_BYTES` (1 750 000 bytes) once encoded. `_bounded_review_request`
then removes only optional context, in this order: the added described files,
last first; then context modules, last first. Each removal is named in
`omitted_over_limit` and makes `context_complete` false, so the reviewer knows
evidence is missing. Changed entries are never removed by this step. If the
mandatory evidence alone still exceeds the budget, no review is sent: the call
raises `complete review request exceeds ... split the release`, and the release
must be split. Pinned by `tests/test_wall_patch.py::test_review_prunes_low_priority_context_to_transport_budget`
and `::test_review_refuses_oversized_mandatory_evidence_before_worker`.
Measured cause: the docs releases
19fb7646 and c87cd884 reviewed "unknown" because `docs/network-view.md` describes
`checks/network-care.py`'s RED/UNKNOWN arms, which the reviewer never received.
`tests/test_release_promotion.py::test_ordinary_review_supplies_a_file_the_changed_document_describes`
pins the supply behaviour,
`::test_ordinary_review_can_omit_large_unchanged_document_reference` pins the
over-budget pruning and inconclusive verdict,
`::test_described_paths_cannot_escape_the_release_tree` pins the containment rule
and `::test_ordinary_review_drops_a_described_file_that_is_not_utf8` pins the
UTF-8 rule.
Nothing else a page contains is read.

## Repo-change signal

`repo_change_docs.py` reads two forms for the `repo-change` docs listener: a changed
repo-relative path and the reader corpus already owned by `docs_tools`. It normalizes the
path (POSIX spelling, no absolute path, empty or parent segment), derives at most three
identifiers (full path, dotted `src/` module name, file stem without generic names), and
keeps a doc line only when an identifier appears there as a whole token. Doc text is data,
never instruction or authority. A malformed path or identifier raises rather than being
guessed; an unreadable corpus raises rather than returning a false no-hit. A no-hit is a
complete negative for those identifiers, not proof that a behaviour change is absent;
deciding whether to wake anyone belongs to the caller and, for the residual, to System 1
(a typed decision model; [decision rungs](decision-rungs.md) defines System 0, 1 and 2).

`repo_change_signal.py` reads two forms from git: the `git log` header that ends at a group
separator (sha, subject, body), followed by the `--name-only` path list; and the subscriber cursor file
`signals/repo-change-cursors.json`. It splits trailers from the last body paragraph only, drops a record without a
40-hex sha or without paths, and treats a missing cursor as a bounded tail. Changed paths are matched by prefix to
area names only; an unknown path is area `other`, never guessed into a behaviour area.

## Engine-account adapters

The engine-account text adapters decode the five external provider text formats the
router consumes:

- `omp_usage_text.py` — one OMP wake's per-message usage records from
  `wake-<key>.prompt.out.jsonl`; decides whether a `message_end` record is countable
  and with what token values.
- `router_text.py` — the engine router's own stream, the wake-concurrency JSON
  files and the route table `engine/routes.json`: retry-after-ms extraction, JSON-lines
  event streams, routing ledger events, cooling-key splitting, and the model-id provider
  prefix (`opencode-go/x` ->
  `opencode-go`) that the engine router uses to cool a provider. The `wake-waste`
  decoder also preserves the optional `first_output_s` from outcome rows as-is; an
  absent or null value decodes as `None`. Its current incident classes do not use
  that latency field. It also reads the last terminal error from a bounded tail of an
  OMP stream or a codex CLI stream, so `wake-waste` can name a terminal provider failure
  on any candidate: for OMP, a missing OpenCode Go API key, a missing OpenCode Go
  subscription, HTTP 429, or an upstream 5xx (named `upstream HTTP NNN`, with its
  `retry-after-ms` hint when the error prints one); for codex, the final `error` or
  `turn.failed` event decoded by `codex_text.error_message` (such as a spent usage
  limit). One `_terminal_error` rule over the same bounded tail now backs both
  `ends_on_provider_error` (the flag, for the fleet budget's `errored@cap` split: a
  failed `auto_retry_end`, a final assistant message with `stopReason: error` carrying
  an error field, or a codex CLI stream's final `error`/`turn.failed` event, is a
  provider ending; a missing or undecodable tail reads as one too, so no tail earns
  `@cap`) and
  `terminal_error_label`/`provider_class` (the label and its short class, for the
  fleet finding's `errored (HTTP 429)` rows), so the flag and the label cannot disagree.
  A stream with no events that holds only omp's `Model "<id>" not found` line is a
  dead start: `unresolved_model_error` names it for `wake-waste`, and
  `unresolved_model_class` gives its one-key form, `model <id> not found`, for the
  fleet finding's no-yield split (`errored (model <id> not found)`). A stream larger
  than 64 KiB, or one that emitted any JSON event, is not read as this class.
  When the tail cannot be read, the wake still counts as a yield-less wake
  without the provider label, and the message names the missing detail; a
  missing terminal event or malformed JSON-shaped row leaves the result UNKNOWN.
  For an OMP no-yield stream with no OpenCode Go terminal error, `wake-waste` asks the
  shared `terminal_error_label` when the stream ended on `agent_end`, so a raw provider
  refusal outside that group (for example tokenrouter HTTP 404) names the cause instead
  of the clean-turn-completion label; an error followed by another turn is not terminal
  and keeps its old label.
  For a remaining generic no-yield wake with a readable stream, it reads at most the last
  2 MiB for the last readable event. An `agent_end` or `turn.completed` marker on a
  stream with no named provider error classifies the cause as `no yield: engine ended
  its turn cleanly, model never yielded`. A missing
  stream or unreadable tail leaves that cause unlabelled and records the missing detail;
  a marker outside the tail cannot be inferred.
  For a Codex no-yield wake, `wake-waste` also reads the stream for a spent quota
  (`engine_codex.py`'s `spent_quota_after_effect`) and names it `codex quota spent`;
  when the quota detail cannot be read, the wake still counts as a yield-less wake and
  the message names the missing detail as unclassified.
  For a wake on a local engine that exceeds the context window, `wake-waste` names the
  cause `context overflow` from the upstream `exceeds the available context size` error.
  `load_json` decodes the route table at every wake start. It retries a torn in-place edit for up
  to 30 seconds (`ROUTE_TORN_READ_RETRY_S`, 250 ms poll), then fails with a `ValueError` naming
  `routes.json`; other JSON readers fail on the first bad decode. A table that stays invalid
  still fails closed. A read that decodes only after a retry prints one stderr warning naming the
  file and the retry count: the recovery is bounded, not evidence that in-place route edits have
  stopped; clean reads stay quiet. The writer-side contract — every edit of
  `engine/routes.json` is atomic (write a temp sibling, `os.replace`), never a
  rewrite of the target in place — is watched by `checks/routes-atomic-edit.py`,
  scheduled by the observer-checks runner: it is RED when the table stays
  undecodable past the reader's own 30 s bound (measured 2026-11-30, when a
  ~4-minute in-place edit outlasted the retry and the savings producer hit its
  TimeoutStartSec mid-`load_routes`) or when an abandoned `.routes.json.*.tmp`
  sibling names an in-place rewrite that a cut wake left behind.
- `codex_text.py` — the codex CLI's session rollouts under `~/.codex/sessions`
  (rate_limits readings) and the JSONL event stream of a `codex exec` run;
  `error_message` reads the refusal text of an `error`/`turn.failed` event
  (top-level `error.message`, or a top-level `message`) so a spent usage
  window is named at the boundary instead of read as a generic CLI failure.
  `raw_auth_error` scans the plain-text output instead, because a codex login
  failure ("Error: Not logged in", `codex login`, `CODEX_API_KEY`) is not a JSONL
  event and `refused_before_effect` never sees it. The scan runs only on a failed
  run (non-zero exit): a completed run that quotes these words in its own text or
  command output does not raise. A match on a failed run raises `EngineAuthDead`
  so the router cools that candidate and falls through.
- `claude_quota_text.py` — Claude Code's native zero-inference `/usage` report
  (five-hour and seven-day windows, percentage used and reset times). The
  optional five-hour elapsed annotation accepts minute, hour, or hour-and-minute
  forms, including `1h of 5h`.
- `claude_error_text.py` — Claude Code's result document for a failed run:
  distinguishes a spent quota window (retriable) from a rate limit (retriable
  after cooling), payment wording that blocks review retries until payment is
  restored (`is_payment_error` matches `payment is past due`, `claude subscription`,
  `insufficient_balance` and `credit balance is too low`), and a dead CLI login
  (`is_dead_login`: "Failed to authenticate", "login reached its time limit",
  "cannot be renewed") that the router blocks host-wide for an hour instead of
  re-selecting. The quota and payment
  checks are independent: the last two balance phrases also match
  `is_quota_error`, which the Claude engine uses for its fallback and cooling path.
  `is_oversize_review_error` (added 2026-12-14) matches the size guards'
  own phrasing — `byte budget`, `exceeds checker input budget`,
  `over the cli turn limit`, `no truncation permitted`, `no optional
  context left to drop` — by mechanism, never a budget number. An
  over-budget review request under the current builder is marked
  `blocked: oversize` with that builder's fingerprint and arms no rung;
  a delivered builder change re-probes it once (see [Operating](operating.md)).
  `reset_at` also reads the provider's UTC reset text, including time-only
  session resets; it uses the next occurrence when that time has passed,
  within a 31-day horizon (`RESET_HORIZON_S`): a dated reset already past
  whose next occurrence would land more than 31 days out is stale refusal
  text and yields `None`, falling back to the ordinary ladder backoff
  (2026-12-16: a past "resets Dec 16, 3am (UTC)" advanced to 2027-12-16
  armed 76 review rungs a year out; a rung due beyond 31 days is now treated
  as misarmed and re-armed on the next work poll). A time-only weekly reset
  has no weekday and remains unknown. The year-dated ChatGPT refusal form
  (`try again at Dec 24th, 2026 6:22 PM`, added 2026-12-23) is read exactly
  in UTC with no year inference or daily roll-over, so a dated reset already
  past is stale text and yields `None`; when one refusal carries both a
  Claude time-only reset and a year-dated Codex reset, `reset_at` returns
  the earliest valid reset within the horizon, because the retry ladder
  tries providers in order (2026-12-24: reading the year-dated line first
  returned 2027-01-17 for two records whose Claude window reopened hours
  later). Codex and omp record the decoded reset from a quota refusal (after
  the effect or before any tool call) so the router cools the account to the
  provider's window. Quota cool-off
  (`quota_cool_off_ms`) uses a decoded reset capped at one day
  (`MAX_QUOTA_COOL_OFF_S`); with no decoded reset it falls back to the site's
  `account_cool_off_s` (default 5400 s), so an unknown weekly reset is retried
  after that interval and cools again if still exhausted. No extra grace is
  added.

Of those five adapters, `claude_quota_text.py` is the only one currently named
in a shipped reader page (`docs/claude-quota.md`). The other four are not yet
named in any shipped page.

## Checking parse sites

The policy lists approved adapters and frozen legacy sites. For executable
Python changes run:

```sh
env PYTHONPATH=src python3 tools/check_parsing.py
```

`--boundary-surface` prints how many parse sites each approved adapter exempts. Those
sites are not debt; the count tells a reviewer where interpretation lives.

The checker exits 0 when every parse site is inside a named adapter or inside
the frozen legacy budget. It exits 1 when it finds a parse site outside both,
and prints each one as `file:line: parsing outside boundary: <call>`. An exit 1
is a real finding for the change that introduced the site: move the parsing
into an adapter the policy names, or decode the value at an existing boundary.
It exits 2 and prints `UNKNOWN — parsing guard unavailable` when it cannot read the tree or
`parsing-policy.json`; that is no verdict, not a pass.
Do not add a site to the legacy budget to make it pass.

The `pre-commit` hook (`tools/pre-commit.sh`) runs the same guard on an export of
the staged index whenever a commit touches `src/`, `coordination/` or `tools/`
Python files or `parsing-policy.json`, and refuses the commit on exit 1; it warns
and lets the commit through on exit 2 (undecided), and a peer's unstaged or
untracked file in the shared checkout is not judged. `--no-verify` skips it; CI
remains the authoritative gate.

`early_floor.py` decodes one machine form at CLI startup: the unified `/proc/self/cgroup` line and the numeric `memory.high`/`memory.max` control
files of the unit it names. It recognizes only a `mishe-wake@` or `mishe-producer-` leaf under `mishe-plants.slice`, and writes only when the current
high sits below that unit's declared floor (`floor_for_unit`: the shared 1536M, or a
role's own declared higher floor when one is set) and the hard ceiling permits it. A
missing, unreadable or malformed line or control file yields no write and
no exception; the later producer/wake guard still owns the durable record and `wake-memory-floor` still observes the unit. `tests/test_early_floor.py`
pins each of those cases.
`cgroup_self_text.py` is the other registered `/proc/self/cgroup` adapter: `parse_own_cgroup` reads
the cgroup v2 path from the `0::` line, `relative_cgroup_path` strips its leading slash for joining
under the cgroup root, and `strip_counter_text` strips a single-value counter file. Its consumer is
`engine_process.py`, which keeps the file reading and `OSError` handling and records no field when a
read fails.
`slice_memory_reclaim.py` is the other cgroup-memory adapter: it decodes the
numeric `memory.current`/`memory.high` files (`max`, missing or garbled all
decode to `None`), the `some avg10`/`avg60` line of `memory.pressure`, the
`high` counter of `memory.events.local` (the slice's own, not the hierarchical
`memory.events`), and the single `workingset_refault_file`
counter of `memory.stat` (absent, unreadable or non-numeric decode to `None`)
for `mishe-plants.slice`. Only the three gate inputs — current, high and
pressure — block the write on an unknown: unreadable is never read as calm.
The refault counter does not gate. An unreadable counter, or a baseline that is
missing, under a minute old, over fifteen minutes old or has gone backwards,
leaves the reported rate UNKNOWN (the line prints `refault_per_min=None` and
why), never zero, and the run still writes; the same holds for a missing
`high` counter, which only leaves the reported delta unmeasured. Only a permitted
`memory.reclaim` write that errors exits 1; a correctly skipped or gate-blocked
run, or a write still blocked after its 20 s deadline (reported with unknown
`current_after`), exits 0 (see [the built-in signals](reference-signals.md) for
the gate and its detector). `tests/test_slice_memory_reclaim.py` pins the blocking cases and the
refault-baseline rules.


The checker is a static detector with a defined scope, not proof that every
semantic interpretation is correct. Read a new adapter's input format, malformed
cases and consumers explicitly. Remove budgets as their consumers migrate.

## Runtime state, CLI and Git

The runtime's small JSON state files — signals, intentions, cursors — are decoded
through `state_files`, which returns `None` for an absent file and raises for a
malformed one so the caller keeps the evidence. The diagnostic holder record a
lock owner writes (`pid=… since=… argv=…`) is decoded by `lock_text`, shared by
the start-ledger lock in `wake` and the next-due lock in `arm`; it is evidence in
a timeout message, never authority over liveness. `dispatch_ticket_text` decodes
the supervisor's `.dispatch.ticket-NNNNNNNN` queue filenames to their number (or
`None` without one); the supervisor consumes the integer to order waiting starts. CLI arguments and external Git,
unit and shell protocols have explicit adapters such as `work_boundary`,
`release_boundary` and `runtime_cli`. `release_boundary` also decodes the Cargo
manifests `tools/delivery_check.py` builds from: `crate_binaries` reads a crate's
`[[bin]]` names or its package name, and `with_workspace_table` parses the
manifest as TOML and appends an empty `[workspace]` table only when none is
declared (a comment or string value mentioning `[workspace]` does not count), so
a crate copied into a scratch directory stops cargo walking up to an ancestor
workspace. Decoding that has not yet moved into an
adapter is listed in the policy's frozen legacy budget: the checker counts it as
existing debt, and the budget must not be widened to let a change through. A
missing or malformed record remains UNKNOWN or RED. Preserve the original bytes;
do not silently replace evidence with a successful default.

Git's own output is read by two adapters. `reflog_boundary` decodes the reset-origin
evidence — `git reflog --date=unix --format=%H|%gd|%gs`, `git fsck --unreachable
--no-reflogs --no-progress --connectivity-only` (only unreachable commit names are
read, so the content check is skipped) and `git log --no-walk=unsorted
--format=%H|%P|%ct|%s` — and returns
None for a malformed line rather than guessing. `git_base_text` owns the tree and
commit text: `committed_snapshot` reads a file's bytes and mode at a base ref from
`git ls-tree` and `git show`, and `commit_intent_text` drops the attribution trailer
block from a `git log` body so a release reviewer reads the author's stated intent
rather than provenance. `wall_patch.base_snapshot` and `committed_or_none` compose
the first; `release_promotion` composes the second. A ref that cannot be read, a
non-blob path or an unsafe ref name raises rather than returning empty bytes.

## Rust binaries

Rust binaries carry several of these protocol pieces, so `tools/check_parsing.py`
does not scan them; each names its own protocol contract and the Python caller
that composes it:

- `rust/mishe-tape` (`mishe-tape`, contract `rust/mishe-tape/CONTRACT.md`) frames
  the chat tape; `feed._iter_streamed_feed`/`parse_feed` parse its output.
- `rust/mishe-records` (`mishe-records`, contract `rust/mishe-records/CONTRACT.md`)
  verifies record envelopes and owns `SITE/records.verified.sqlite3`;
  `feed._VerificationPass`/`feed._RecordsChild` compose it, reading its `V`/`N`/`S`
  decisions and `P` payload bodies. Since contract 0.4 a `V` or `N` decision line
  also names the verified record's kind, which `feed` attaches to the entry's framer
  facts (`Facts.kind`, via `_attach_kinds`) so a classifying caller reads the kind
  instead of re-peeking the cited record; `S` carries no kind, and an entry whose
  kind stays `None` must resolve it itself.
- `rust/mishe-network-probe` (`mishe-network-probe`, contract
  `rust/mishe-network-probe/CONTRACT.md`) writes one probe row per run;
  `tools/network_boundary.py` decodes its JSONL rows for `tools/network_view.py`.
- `rust/mishe-systemd-show` (`mishe-systemd-show`, contract
  `rust/mishe-systemd-show/CONTRACT.md`) decodes `systemctl show` text;
  `unit_psi_text.parse_systemd_show` composes it and fails closed with
  `SystemdShowUnknown` when the binary is missing, mismatched or failing. There is
  no Python fallback: the retired Python decoder is deleted, and its recorded
  answers are GOLDEN in `tests/test_rust_systemd_show.py`.
- `rust/mishe-signal-samples` (`mishe-signal-sample`, contract
  `rust/mishe-signal-samples/CONTRACT.md`) owns the append-only signal sample
  store: `SITE/samples/<name>/` holds TSV segments of five fields — timestamp in
  milliseconds, name, state, value, source — and the binary appends a batch or
  reads it back in one pass. `signal_samples.append_samples` and
  `signal_samples.read_samples` compose it. The `memory-samples` producer runs
  every three minutes and appends one row per reading it can take: memory PSI
  avg10, anonymous memory, charged memory (Cached and Slab) and the plants tmux
  scope's current and peak memory, into `SITE/samples/memory/`; a reading that
  cannot be taken writes no row for it. A gap
  is a gap: no record means no sample, never a zero and never a carried-forward
  value. The `footprint` duty, also every three minutes, is the production reader:
  it reads the last 15 minutes of that store and raises `SignalSampleUnknown` when
  any of the three series has no recent `ok` sample, so the signal ages to UNKNOWN
  rather than showing a carried value. There is no Python fallback: a missing
  binary raises `SignalSampleUnknown`, which the caller must report as UNKNOWN.
- `rust/mishe-snapshot` (`mishe-snapshot`, contract
  `rust/mishe-snapshot/CONTRACT.md`) is the classifying snapshot read: it frames a
  bounded tape range, computes each entry's facts and verifies record references in
  one pass, writing one `E` header line (sequence, timestamp, source, body bytes,
  fact flags, digest, cited kind and, since contract 0.2, the header's absolute
  offset) then the body. With `--project` it writes the scan's projection
  (`P` lines, one per entry, carrying the derived classification fields and the
  body only where the classifier still needs it), consumed by
  `Feed.iter_projection`. `feed._spawn_snapshot`/`_snapshot_stream` compose the
  classifying read for `Feed.entries(facts=True)` and
  `_snapshot_projection_stream` the projection; `feed._snapshot_binary` fails
  closed with `TapeUnknown` when the binary is missing or does not match its
  recorded sha256, and a caller that shares this read falls back to its own read.
- `rust/mishe-unit-paths` (`mishe-unit-paths`, contract
  `rust/mishe-unit-paths/CONTRACT.md`) decodes the absolute paths a unit's
  `systemctl show` text declares: it writes one ordered, deduplicated path per
  line for ASCII input and a single `DEFER` line for any non-ASCII input, which
  the Python decoder in `unit_paths.py` handles. `unit_paths.py` composes the
  binary and fails closed with `UnitPathsUnknown` when it is missing, mismatched
  or failing; there is no Python fallback. Its recorded answers are GOLDEN in
  `tests/test_rust_unit_paths.py`.

A change to any of these binaries' input, output, exit statuses or fault text is a
change to a protocol boundary: update its `CONTRACT.md` in the same commit and run
its contract test (`tests/test_mishe_tape_frames.py`,
`tests/test_mishe_records_verify.py`,
`tests/test_mishe_network_probe.py`, `tests/test_rust_systemd_show.py`,
`tests/test_signal_samples.py`, `tests/test_rust_unit_paths.py`,
`tests/test_discovery_shared_snapshot.py`).

## Delivery and patch requests

A delivery request's spec holds the repository, the exact commit and its previous
commit. The author role and the originating wake key are not in the spec; they
enter the request's identity digest, which covers the spec, role and wake key, and
the wake key must name an actual wake snapshot for that role.

A patch request names a patch record and carries a `patch_binding` digest. That
digest covers the record's `files`, `runtime`, `test`, `review` and `delivery_plan`,
so the file list, runtime and test arguments, review record and plan live in the
patch record, not in the request. Submission checks that the record's deterministic
check passed — the phase is `tested` or `reviewed` — that its test exited 0, that its
delivery plan has the `activate`, `observe` and `revert_observe` steps, and that
every changed path is in the record's file list. It does not require a review
verdict: the deterministic check is the gate, and review is asynchronous evidence
after the pin moves (an ordinary delivery enqueues that review once the pin has
moved; see [Working as a durable mind](wall-coordination.md)). The plan the gate records also carries `revert`, the separate
argv that restores the old consumer pin. `check` refuses a plan without one, and
`revert` refuses a plan whose only restore path is its own activation, before any
runtime byte moves, because re-running the activation re-pins the new release and is
not a revert. An ordinary request instead carries its `check` and `observe`
commands and a `command_artifacts` map — each command script's bytes and mode —
which the request's own identity digest covers and which is compared byte-for-byte
again when the request is executed.

The source and command artifacts are validated when the request is submitted and
again when it is executed (`validate_source` in `src/mishe_tauftauf/delivery_requests.py`).
There is no path classification any more: `release_classification` (in `src/mishe_tauftauf/work_boundary.py`) returns `ordinary`
for every diff, so a request is refused only for what it carries, not for which
paths it touches. Human wall statements such as "permission required" are not
parsed into a grant or a delivery decision.

## Where state lives

The household self-test (`tools/household_selftest.py`) is a named boundary adapter: it
decodes the listener status, recent listener rows, the calibration window and captured
transcript rows, and the self-test JSON files it writes. The words in a captured row are
compared only against the known calibration phrase; household transcript text stays in
`text_around_us` and is not read here.

Keep reusable explanations tracked in Git. Keep runtime snapshots, experiments,
chat and local notes under the resolved site home. See [Working as a durable
mind](wall-coordination.md) for delivery and recovery behavior.
