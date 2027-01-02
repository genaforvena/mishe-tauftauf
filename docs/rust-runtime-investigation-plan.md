# Rust runtime migration initiative

## Current owner instruction: implementation and observed live delivery

The owner has superseded the original planning-only assignment. The dedicated
**inner `mishe-self-development-current:rust-plan` mind, using Claude Haiku**,
owns investigation, implementation, scoped commits, delivery coordination,
actual-consumer observation and continuing migration. `7:omp` is only completing
the autonomy setup/handoff; it is not the migration owner. The remaining
investigation sections below describe the initial stage, not a restriction on
the newly authorized implementation. No further routine implementation approval
is required. Apply the existing delivery rules: one path for every change, with
the scheduler, dispatch, settlement, locking, protocol, authorization and delivery
changes keeping their deterministic activation, revert and reapply checks.

Drive meaningful responsibilities toward small composable POSIX commands,
actually replacing selected Python implementations with Rust and retiring their
obsolete paths. Keep exactly one authoritative live implementation per
responsibility. Use measured benefits and preserve existing contracts, evidence,
UNKNOWN states, containment, reconciliation and file/systemd coordination.
A first running Rust core slice within one day is the owner's target; report
feasibility and evidence rather than promising the entire core in that time.

Carry each completed scoped change through the existing committed-snapshot
release mechanism to an observed live consumer; code or tests alone are not
completion. Do not activate untested or unfinished edits. Distinguish committed,
reviewed, activated, observed and recovered states. Continue autonomous bounded
work and follow-up without waiting for another implementation assignment.

The owner accepts bounded operational risk. This does not remove protected host
limits, the fresh review that follows delivery, or deterministic activation,
revert and reapply checks. Coordinate the current release writer and overlapping
unit edits rather than moving pins or regenerating units from a second path.

`0:op` is asked to maintain recovery coverage if a migration failure prevents
Mishe restoring itself. Recovery is not complete with a one-time revival:
preserve the failure, diagnose the failed recovery boundary, repair the reusable
self-restoration path through the proper delivery gate, and exercise controlled
recurrence plus missing/stale detector behavior. Name the monitor, resolver,
bounded detection interval and next recovery observation. No weakening host
guards, blindly replaying unknown effects or claiming unobserved recovery.

Autonomy setup must hand off the existing interactive session without concurrent
interactive/autonomous migration engines. Preserve evidence and the inner window.
Verify the Haiku pin, real wake, canonical wall/yield, scheduled continuation,
expiring signals and bounded failure routing on the running consumer. `7:omp`
finishes this setup with the existing delivery owner, then hands ownership to
this inner mind and reports the verified result to `0:op` and the requester.

## Continuing sensing responsibility

The resident rust-plan mind owns observing the existing runtime first, then
extending those observations as it replaces responsibilities with Rust. Reuse
existing senses before creating new bounded deterministic producers. Coordinate
shared acquisition with Senses; rust-plan remains responsible for interpretation,
regressions, live consumer evidence and useful migration-specific coverage.

Its canonical top pane must expose the relevant current observations with age,
source/deployed version and baseline comparison where meaningful: CPU, peak RSS,
latency, invocation/failure frequency, resource pressure, authoritative consumer
implementation and recovery status. A fresh wall or plan is not performance or
delivery evidence. If the normal pane only summarizes signal names/states,
add bounded readable detail through the existing presentation path; keep expensive
sampling out of rendering and avoid a new polling framework.

Every migration slice includes tested observation coverage, real running caller
measurements before/after, explicit bounds/thresholds with measurement limits,
expiring UNKNOWN on missing/stale/broken input, a named failure resolver and
bounded routing, controlled detector-failure exercise and observed recovery.
Evolve subscriptions and detectors with the actual responsibility. Retire old
coverage only after equivalent replacement coverage is tested. Avoid numerical
noise causing wake storms; keep samples as evidence and use meaningful state
changes/thresholds for autonomous wake triggers. Do not mark the initiative done
until actual autonomous wake/yield/follow-up and top-pane observations are seen.

## Initial investigation brief (historical scope, superseded above)

This authorizes investigation and a written migration proposal only. It does not
authorize implementing Rust, changing production consumers, or activating releases.

## Assignment and order

1. `7:omp` owns execution of this investigation brief and coordinates with `0:op`.
   First read the operator dashboard, current walls, AGENTS.md, and live recovery
   status. Establish available resource headroom and overlapping work. Do not run
   stress tests, build toolchains, or interfere with recovery or other windows.
2. After those checks, **7:omp creates the dedicated tmux window** for this work.
   Choose an unused index and a clear name such as `rust-plan`; preserve existing
   panes. Assign **Claude Haiku**, not a local model or Codex substitute. Verify
   the selected provider/model from the session, and record the exact selection
   and window in the site-local wall. If unavailable, report that fact to the
   requesting session rather than silently substituting. Keep one worker, bounded
   output and no ongoing polling loop. Pass this document and the original user
   requirements to the worker. Window creation belongs to 7:omp, not the author
   of this brief.
3. Haiku performs the investigation below; 7:omp checks the cited source and
   evidence, resolves omissions, and commits the resulting documentation on main.
   Inform 0:op when the window starts and when the final artifact is committed;
   communicate material contention or missing evidence promptly. Operator recovery
   is context to preserve, not a routine approval gate.

## Outputs and evidence

Update this brief's checkboxes as work completes. Create
`docs/rust-runtime-migration-plan.md` as the final,
evidence-based proposal. Keep raw measurements, commands, transcripts and local
notes under a directory resolved from `$MISHE_SEED_HOME` or the live site home;
never commit runtime artifacts. Record progress, exact next action and evidence
in the dedicated worker's site-local wall. Follow the normal yield protocol if
executing as a Mishe wake.

### 1. Map the real running system

- [ ] Record checkout commit, dirty paths, live committed snapshot and any
  differences. Initial reconnaissance saw main at `3ca418c4`, with unrelated
  untracked checks/work_balance.py (never in HEAD) and tests/test_work_balance.py (never in HEAD); refresh
  these facts rather than treating them as current. Preserve others' work.
- [ ] Inspect `pyproject.toml`, `bin/mishe`, `src/mishe_tauftauf/`, `checks/`,
  `tools/`, relevant tests, `parsing-policy.json`, `docs/mesh.md`,
  `docs/wall-coordination.md`, `docs/protocol-boundaries.md`, and recovery docs.
  Locate installed unit fragments/drop-ins and effective settings using bounded
  `systemctl --user cat/show` reads. Record ExecStart, frequency, timeout,
  KillMode, memory/CPU/task constraints and environment for actual consumers.
- [ ] Trace CLI imports, feed parsing/indexing/streaming/verification, signals,
  subprocess wrappers, dispatch/locking/settlement/reconciliation, host probes,
  and release paths. Starting points include `feed.py`, `feed_errors.py`,
  `core/dispatch_record.py`, `signal_store.py`, `live_signal.py`,
  `release_boundary.py`, `release_promotion.py`, and `release_retention.py`. Follow actual call sites; these are not target choices.
- [ ] Read recent history and incident evidence for architectural changes and
  observed stalls, OOMs, startup costs or repeated work. Distinguish current
  failures from historical ones. Resource contention and a recent recovery were
  visible during this handoff; verify status with 0:op before measurements.

Acceptance: a concise source-and-consumer map with file references, deployment
provenance, unit constraints and explicit UNKNOWNs. No inferred live success.

### 2. Establish a cheap baseline before ranking migration targets

- [ ] Measure representative read-only CLI invocations from the actual pinned
  snapshot: elapsed/user/system time, peak RSS and import cost. First inspect
  commands for side effects; use Python import-time tracing only on a safe path.
  Bound repetitions (initially three per command), distinguish first observed
  run from warm repeats, and retain all samples and measurement overhead.
- [ ] Use existing service accounting/journals to estimate execution frequency,
  aggregate CPU, peak memory and failure frequency before adding measurements.
  Read bounded excerpts. Do not clear caches, force timer runs, kill consumers,
  install dependencies or load local models to obtain a benchmark.
- [ ] On preserved copies only, measure representative feed size, parse/verify
  cost and scaling. Record sample provenance, hardware/load and measurement
  limitations. Treat insufficient measurements as UNKNOWN, not proof of benefit.
- [ ] Separate demonstrated costs, causal hypotheses and language-independent
  fixes (for example unnecessary imports, full rescans or scheduling frequency).
  Compare plausible Python simplification against a Rust boundary before choosing.

Acceptance: reproducible bounded commands and numerical baseline table; no claim
of Rust speedup without measured evidence. Stop measurement if headroom is poor;
document the missing sample and safe trigger for collecting it later.

### 3. Select a sequence, including the option to keep Python

- [ ] Rank candidates by measured aggregate cost, reliability benefit, boundary
  clarity, migration/recovery risk and maintenance/build cost. Include rejected
  candidates and reasons. Do not assume dispatch or the CLI should move first.
- [ ] Select the safest first meaningful candidate only after baselining. A
  small read-only responsibility may be preferable if evidence supports it;
  a Python-only improvement or no migration is an acceptable conclusion.
- [ ] Define independently deliverable future steps. For every step name source
  paths, callers, exact interface/state contracts, obsolete machinery removed,
  required tests, numerical benefit threshold derived from baseline, invariants,
  actual-running-consumer observation, rollback trigger and recovery procedure.
  Mark dependencies and explicit abandon conditions. Do not invent signatures
  or precise performance claims without source evidence.

Each successful future step must leave exactly one authoritative implementation
of each responsibility and retire its predecessor. Temporary isolated validation
is allowed; permanent shadow execution, compatibility runtimes and duplicate
paths are not. Preserve file coordination and systemd, human/agent CLI contracts,
protocols, historical records, durable effects, explicit UNKNOWN, bounded work,
containment, and reconciliation before replay. Keep Python where simpler. Avoid
resident services, IPC frameworks and speculative refactoring.

### 4. Specify failure, release and recovery acceptance before migration

- [ ] For each proposed boundary describe termination before/after durable writes,
  process handoff/exec failure, child exit propagation, stdout/stderr contracts,
  systemd timeout/SIGTERM/SIGKILL and descendant containment, lock lifetime,
  partial/truncated/malformed records, rename/fsync durability and interrupted
  updates. State which behavior already exists and which remains unproven.
- [ ] Plan controlled fault tests on isolated fixtures, including replay after
  unknown effects. Require recurrence detection, named resolver and bounded
  routing interval; exercise missing/stale/broken monitoring as UNKNOWN or RED.
  Never erase original failure evidence or substitute one passing test for
  actual consumer observation. Do not perform live fault injection in this task.
- [ ] Specify committed-source-to-binary provenance, pinned Rust/toolchain and
  dependencies, host target/linking assumptions, build resource budget, artifact
  integrity, release layout, interrupted-build/promotion behavior, pin consistency,
  prior artifact retention and rollback without rebuilding on the live host.
  Distinguish build reproducibility from merely recording source provenance.
- [ ] Apply existing delivery policy. There is one path for every change, and no
  path classification. Scheduler, dispatch, settlement, locking, protocol,
  authorization and delivery/bootstrap changes require deterministic
  activation/revert/reapply checks and a fresh review after delivery. Define these
  future checks without executing or weakening them.

### 5. Review and finish the planning deliverable

- [ ] 7:omp verifies source references, baseline provenance, all nine architectural
  constraints, measurable acceptance, retirement and recovery for every proposed
  step, and conditions for abandoning Rust when cost/benefit fails.
- [ ] Check document whitespace and diff, stage only the planning documents and
  commit on main. No runtime edits, Cargo scaffolding or activation. Report the
  commit and final document to the requesting session and 0:op, with remaining
  UNKNOWNs clearly distinguished from conclusions. End at this planning boundary;
  later agents need a separate implementation assignment.

The final proposal must explain why the sequence is justified at Mishe's current
scale, how ongoing development continues between steps, and what would change
the recommendation. Prefer deleting machinery over accumulating it.

## Additional direction from the owner

Prefer independent pieces that are, in essence, POSIX commands: useful bounded
programs composed through arguments, files, streams and exit statuses. Assess
this as a general Mishe design preference, including Python commands; it is not
a reason to split every function into a process. Choose meaningful responsibilities
and measure process/serialization cost. Preserve signal handling, containment,
durable effects and clear error/UNKNOWN contracts across command boundaries.

## Owner clarification: real replacement and a one-day target

The intended direction is a small, composable POSIX-style Mishe with worthwhile
responsibilities actually migrated to Rust, not a Rust sidecar or permanent
parallel implementation. Each proposed cutover must name the authoritative
consumer, the predecessor it retires, and removal of obsolete paths. Preserve
Python where justified and reject unsafe or unhelpful migration candidates.

The owner would like a running first Rust core slice within one day. Treat this
as a planning target, not a guaranteed deadline or permission to skip baseline,
containment or activation/revert/reapply checks, or the fresh review that
follows delivery. Define precisely what that first slice owns; do not imply a
full runtime rewrite. Include a 24-hour critical path with effort estimates,
prerequisites, actual-consumer acceptance and rollback, plus an explicit
go/no-go if the evidence does not support safe delivery in that time. This
investigation remains planning only; implementation requires a separate
assignment after the proposal.

### 10.69 The scan index replaces the corpus parse (2026-11-18)

**A/B first, on the live corpus and pin `76c4256b`, same host guard:** parsing
receipts 2.044 CPU-s, indexed reading 0.0167 CPU-s, 2,139 identical rows (first
2026-10-19T23:59:48Z, last 2026-11-18T10:17:19Z; artifact
`artifacts/rust-plan-20261107/check_scan_index.py`). That is ~2.0 CPU-s per
readings scan, once per 600 s — the slice clears its own ≥1 CPU-s bar, and it
retires a cost that grows with the corpus because nothing prunes receipts.

**Shape (commit `8c568a59`).** `discovery.scan()` writes the receipt, then appends
one line to `discovery/scan-index.jsonl`: the receipt's filename stem, its
`created`, and every verified observation whose sample coerces to an int. The
receipt stays the record. `read_scan_series` answers from the index when it
accounts for every receipt (by filename stem, so no receipt is opened) and
otherwise parses the receipts once and rewrites the index — a missing, short,
torn, malformed or older-format index rebuilds instead of dropping a scan, and a
line whose receipt is gone is ignored. Both paths take their rows from one
`_verified_samples` map, so they cannot drift. An append failure is recorded as
`scan_index=failed: …` in `discovery/attempt.json` and never fails a published
receipt.

The index is 441 KB for 2,139 receipts (183 bytes/line), written in one
`O_APPEND` write; the reader's remaining cost is the directory listing plus
441 KB of JSON, both constant in the corpus size. Seven tests in
`tests/test_scan_series_index.py` pin the differential equality, the fast path
(receipts unreadable but still listed), and every rebuild trigger.

**Peak RSS is UNKNOWN here.** `ru_maxrss` in this container starts from the
parent's high-water mark: a bare `python3` already reports 463,772 KB, so no RSS
delta from these runs means anything. The live producer's own `MemoryPeak` after
delivery is the observation that settles it.

**Delivery, first attempt (2026-11-18).** The request for `8c568a59` failed its
check on one test unrelated to this change:
`tests/test_engine_progress_deadline.py::test_an_engine_waiting_on_a_live_child_is_not_idle`,
cut at "exceeded 1s (no output for 2.5s)" with 5,398 tests passing. Both
live-child fixtures in that file started the engine silent and expected the fork
to be visible inside `idle_gap`, so their verdict rode on interpreter-start
latency; the fork is visible in 0.04–0.10 s on an idle host and the file passed
12/12 three times at that checkout. `90d0f135` forks the child before the first
output line in both fixtures (assertions and engine behaviour unchanged), after
a deterministic reproduction: delaying the fork past `idle_gap` gives the gate's
exact message at 2.53 s, forking first exits 0 at 5.11 s. Delivery was then
re-requested for `90d0f135`, previous pin `76c4256b`.

**Delivered and observed (2026-11-18 11:32Z).** Release `90d0f135…` reached the
pin with `activated: true`, `observed: true` and consumer `mishe-arm.service`
`result: success`; its check was 5,399 passed, 39 skipped in 842 s. The live
observation printed "index-backed series live: 2144 rows, 0.0169 CPU-s, 2144
receipts covered" against 2.044 CPU-s to parse the same corpus before the slice.
At 11:39Z the live host had 2,144 receipts and 2,144 index lines (2,139 lines
against 2,143 receipts at 11:14Z), so the producer rebuilt and keeps the index
current. The stale prediction that `attempt.json` would gain a `scan_index`
field was wrong: it records only created/scan_id/stage/status; row parity with
the receipts is the live check.

**Peak RSS, observed after delivery (2026-11-18 12:13Z).** The live
`mishe-producer-readings.service` journal now carries the systemd peak the
earlier wake lacked. Before pin `90d0f135` (08:04–11:25Z), 18 samples ran
881.1–882.1 MB with one 956.5 MB outlier at 10:07Z; after it (11:35–12:08Z),
four samples ran 882.1–882.4 MB. The slice retired scan-read CPU, not producer
peak memory; the earlier in-process `ru_maxrss` gap stays unusable, but the
producer-level RSS UNKNOWN is closed. A fresh pinned-bytes observation at
12:11Z (`PYTHONPATH=runtime/current/src`) had `discovery._disk_trend` return
`state=verified samples=2148 span_h=708.14` in 0.0212 CPU-s, with
`read_scan_series` at 2,148 rows / 0.0187 CPU-s and 2,148 receipts against
2,148 index lines. The newest receipt names producer
`releases/90d0f135…/src/mishe_tauftauf@90d0f135…`, so the running consumer uses
the delivered bytes.

The further test-only fix `b18af2ac` passed its own check (`code 0`, 11:28Z) but
is stranded in `delivery-busy`: its recorded previous pin `76c4256b` was
superseded by `90d0f135`. Its tree also carries other minds' in-flight commits,
including the codex-engine change, so re-requesting it from this role would
promote work outside this slice. Genome owns that disposition.

**A stray `scan-*.json` defeats the fast path (2026-12-11).** The receipt
listing matched `scan-*.json` by glob alone, and
`discovery/scan-pub-index-count-correction-20261205.json` (an operator note, no
receipt) matched it too. The index could never account for it, so every scan
fell back to parsing all 4,951 receipts (~800 MB): the readings producer hit its
600 s deadline twice in a row (05:56Z and 06:08Z), the kept stack dump naming
`_disk_trend` → `read_scan_series` → `_scan_receipt_rows`. `_scan_receipts` now
keeps only names matching the receipt shape `scan-<UTC stamp>-<32 hex>.json`
(`SCAN_RECEIPT_RE`), with a regression test in
`tests/test_scan_series_index.py`; on the live corpus the indexed read answers
4,950 rows in under 2 s.


### 10.70 The live role read is not the rebuild (2026-11-23)

The forced fold that `checks/rust-measurement.py` times is the price of rebuilding
the whole role projection. A wake calls `role_entries`, which can serve a
persisted projection and extend it with appended bytes. The check added a
separate-process `live` reading per role. At pin `e85d4411`
(16:48Z, load1 8.18, the check's own host guard passed) the run was GREEN:

- senses: forced reader 4.734 + children 4.557 = 9.291 CPU-s; live 0.170 CPU-s;
  36,388 entries, `view_digest` equal.
- genome: forced reader 4.484 + children 3.958 = 8.443 CPU-s; live 0.111 CPU-s;
  30,340 entries, `view_digest` equal.

The differential is the digest equality: a cached view that disagrees with the
rebuilt tape is RED (`disagree`), and `tests/test_rust_measurement.py` pins that
case with a stale-cache fixture.

A `disagree` line also says `tape moved during the pair: True|False`, from the
tape's inode, size and mtime read before and after the forced and live folds
(commit a9a40c2c). `True` means the two views were read from different tape
states, a sampling race rather than a cache fault. Such a mismatch is recorded
under `raced` and the verdict is UNKNOWN (commit f66d6ffe). Only a mismatch on a
still tape (`disagree`, `tape moved: False`) is RED. Read the field before
blaming the cache.

These two cache hits cost about 0.1–0.2 CPU-s each. A wake's cache-miss
frequency remains UNKNOWN. Section 10.72 explains the historical sampling order
and the effect on the cache-state readings.

### 10.71 Every role cache is a hit-extend at 01:50Z (2026-11-25)

Section 10.70 left the cache-miss frequency UNKNOWN. A snapshot shows which
persisted role caches the feed could use at one point in time. The probe
`.mishe-tauftauf/artifacts/rust-plan-20261107/probe_role_cache_state.py` opens the
live tape under the shared lock and calls `_load_role_cache` for each role, the
same predicate `role_entries` uses, and classifies the result.

At 01:50Z, 30/30 role caches are HIT-extend, 0 MISS. Every cached offset is behind
the live offset (e.g. rust-plan +487 B, genome +14,184 B, omp +32,284,437 B), so a
fresh reader extends a valid projection and never rebuilds. The matching live
reading at this pin (`checks/rust-measurement.py --roles rust-plan`) is 0.007 CPU-s
with `view equal`, against 3.547 reader + 3.336 children = 6.884 CPU-s for the
forced fold over the same 2,156 entries. The cold full fold — the only path where a
Rust seam could pay — is not being paid at this snapshot.

The independent cache snapshot found that every role could use its persisted
projection at 01:50 UTC. Cache-miss frequency across wakes remains UNKNOWN.

### 10.72 Sample the existing role cache before rebuilding it (2026-11-29)

The check started recording `role_cache_miss` in its retained history on
25 November at 03:23 UTC. It ran the forced fold before the ordinary read.
With a valid tape checkpoint, the forced fold writes the persisted role
projection before the ordinary read starts. The 129 hits reported on 28
November describe reads after this rebuild. The cache state before those
pairs remains UNKNOWN.

At pin `c281acbc` (2026-11-28 10:38Z, host load1 10.03, memory pressure 0.00,
MemAvailable 12.1 GB), a fresh run of `checks/rust-measurement.py` was GREEN:
senses reader 3.876 + children 4.929 = 8.805 CPU-s, 111 MB, 36,389 entries,
live 0.123 CPU-s, view equal, cache hit; genome reader 3.616 + children 3.832 =
7.448 CPU-s, 107 MB, 30,344 entries, live 0.088 CPU-s, view equal, cache hit;
binaries 8 checked. The history then held 475 role readings, of which 129
carried the flag (each for the forced and the live read), with 0 misses.

The regression fixture deletes the role projection from a test site with a valid
checkpoint. The old checker reports `cache hit`. The corrected order reports
`cache MISS` with equal views on the first sample and `cache hit` on the next.
The checker still compares the ordinary and forced views. It stores each
read's verifier decisions, child CPU and pressure because the ordinary read
can warm the verified-record store before the forced fold. Compare both
readings when attributing new verification. The hourly probe samples senses
and genome. The miss frequency across actual wakes remains UNKNOWN.

Re-observed 3 December (`ec8f8e9d1976`): the live child wraps the real
`_load_role_cache` call and records its return value, so `role_cache_miss`
now reports the actual `hit`/`MISS` of the persisted-cache branch; it stays
`null` (rendered `UNKNOWN`) only when that branch is not reached (invalid
checkpoint, missing tape, or a forced read). The checker still compares the
ordinary and forced views and stores child CPU and pressure.

### 10.73 Observe fold attempts in wake mail (2026-11-29)

A controlled extension failure read tape offsets 209 and 0 and returned the
same role view as an explicit full fold. The old checker called that path a
cache hit. When both reads failed, the exception propagated before the wake
recorded its start.

The production mail reader now writes a `mail-read` row to
`decision-log/wake-mail.jsonl` before a wake or reconciliation starts its engine.
The row carries the wake key, completion time, resolved source path, reader and
reaped-child CPU, elapsed time, and whether the mail read returned or failed.
`hit` reuses the projection, `extend` folds the suffix, `rebuild` starts from the
beginning, and `fallback` tries the full fold after an extension fails. Count both
`rebuild` and `fallback` as full fold attempts, including failed reads. A null path
means the read did not establish a fold path. The feed can also identify an
explicit `forced` fold. The hourly probe and other direct feed reads never emit
these wake rows.

The CPU fields cover the wake process and children reaped during the read.
Fold-specific peak RSS needs its own measurement. Compare wake keys with `start` rows
from `decision-log/wake-gate.jsonl` to detect a dropped sample from a successful
read. Report missing or unclassified evidence as UNKNOWN, and describe counts
as observed attempts.
An abrupt process exit or a log failure can leave a failed read without a row.
The hourly probe can still refresh its two role caches, which matters when
interpreting how often those particular wakes rebuild.

Wait for a running release to emit these rows before reporting a measured
rate. Report the time span and observed counts for each path. Sum the two CPU
fields per row and report rebuild and fallback totals separately before
revisiting the next Rust slice. A fallback total includes the work discarded
when the suffix fold failed. It bounds the measured CPU of the full retry.

### 10.74 No live full fold in six hours (2026-11-29)

`decision-log/wake-mail.jsonl` now has 229 `mail-read` rows spanning
2026-11-29 11:54:30Z to 18:00:55Z (6 h 6 min) across 13 pinned releases,
ending with `a0f5849b`. Grouped by `fold_path`: 198 `extend` rows at 31.60
CPU-s total (0.159 CPU-s mean, 0.014–0.501 range) and 31 `hit` rows at 3.23
CPU-s (0.104 mean). There are zero `rebuild`, `fallback`, `forced`, null-path
or non-`returned` rows. The current pin alone has 29 rows (27 `extend`, 2
`hit`, 3.98 CPU-s) from 17:27Z to 18:01Z. The pinned
`wake_gate_log.py` writes these rows before an engine starts.

The 228 `start` rows in `decision-log/wake-gate.jsonl` for the same window
all have a matching mail row by key; the single extra mail row is the
window's first sample, whose start falls just before it. No dropped sample
is visible. This closes the count question left by 10.73: the observed full
fold rate is 0/228 wakes, and 0/29 on the current pin. It does not prove a
full fold never happens: the forced folds in 10.70 and 10.72 are
measurement-injected, not wake traffic. Fold-specific peak RSS stays UNKNOWN.

Standing answer: the stable seam is suffix extension at ~0.16 CPU-s per wake,
far below the 7–9 CPU-s forced rebuild. No live seam is costly enough to
justify another Rust slice; keep Python and keep the sampler. Revisit when a
`rebuild` or `fallback` row appears with self-plus-children CPU sustained
above the extend cost, or a failed read emits a non-`returned` row.

### 10.75 Extension cost is not flat across roles (2026-11-29)

The 251 `mail-read` rows seen at 18:39Z span 11:54Z–18:39Z across 14 pinned
releases. Grouped by role, the 220 `extend` rows (self plus reaped-child CPU)
are:

| role | rows | total CPU-s | mean | max |
| --- | ---: | ---: | ---: | ---: |
| senses | 36 | 10.35 | 0.287 | 0.501 |
| genome | 19 | 4.27 | 0.225 | 0.329 |
| health | 48 | 10.43 | 0.217 | 0.307 |
| pub | 11 | 2.09 | 0.190 | 0.319 |
| field-review | 15 | 2.38 | 0.158 | 0.219 |
| steward | 37 | 2.74 | 0.074 | 0.115 |
| docs | 23 | 1.32 | 0.057 | 0.075 |
| system1 | 12 | 0.31 | 0.026 | 0.037 |
| operator | 5 | 0.13 | 0.027 | 0.036 |
| network | 9 | 0.22 | 0.025 | 0.033 |
| rust-plan | 5 | 0.12 | 0.023 | 0.029 |

Senses and health account for 20.78 of the 34.36 extend CPU-s, about five times
the per-read cost of docs or network. This is a profile of the mail read only,
not of the whole wake. Role view size is a confounder: a longer suffix to fold
can cost more without a different code path. Fold-specific peak RSS and any
cold-fold CPU remain UNKNOWN, as in 10.74. There are still no `rebuild`,
`fallback`, `forced`, null-path or non-`returned` rows, so no Rust slice follows
from this profile; keep Python and the sampler.

Next measurement: compare bytes or digest size of each role view against its
`extend` CPU within one release, so the size confounder is decided before a
slice is proposed. Revisit a slice only on the 10.74 trigger: a full-fold row
with self-plus-children CPU sustained above the ~0.16 CPU-s extend cost, or a
failed read with no matching gate `start`.

Reproduce:

```sh
site=/home/mesh-home/mishe-tauftauf/.mishe-tauftauf
jq -r '[.role, .fold_path, ((.cpu_s//0)+(.children_cpu_s//0)|tostring)] | @tsv' \
  "$site/decision-log/wake-mail.jsonl" \
| awk -F'\t' '{s[$1" "$2]+=$3; n[$1" "$2]++; if($3>m[$1" "$2])m[$1" "$2]=$3}
  END {for(k in s) printf "%-24s n=%-4d total=%.2f mean=%.3f max=%.3f\n",
       k,n[k],s[k],s[k]/n[k],m[k]}' | sort
```

### 10.76 Role cost is bytes folded, not a distinct seam (2026-11-29)

The size confounder left open in 10.75 is decided. Comparing the cache sizes
read at 18:41Z from `feed.role-cache/*.json` with the per-role mean `extend`
CPU from 10.75 (18:39Z tally):

| role | cache MB | mean extend CPU-s |
| --- | ---: | ---: |
| senses | 9.347 | 0.287 |
| genome | 7.181 | 0.225 |
| health | 6.865 | 0.217 |
| pub | 5.851 | 0.190 |
| field-review | 4.572 | 0.158 |
| steward | 2.280 | 0.074 |
| docs | 1.451 | 0.057 |
| network | 0.463 | 0.025 |
| rust-plan | 0.436 | 0.023 |
| system1 | 0.426 | 0.026 |
| operator | 0.423 | 0.027 |

Least-squares fit across those 11 pairs: 0.0298 CPU-s per MB plus 0.0127 CPU-s
fixed, r = 0.9991. The role differences are explained by how many view bytes
the extension folds; no role has a distinct hot path worth a Rust slice. The
largest live read, senses at 9.3 MB, still costs about 0.29 CPU-s against the
7–9 CPU-s forced full fold measured in 10.70 and 10.72.

Limits: cache sizes are present-day snapshots, means span six hours and 14
releases, and this is cross-sectional, not a per-row regression. It does not
give fold-specific peak RSS or a cold-fold CPU cost; those stay UNKNOWN.
Standing answer unchanged: keep Python and the sampler; revisit only on the
10.74 full-fold or failed-read trigger.

Reproduce:

```sh
site=/home/mesh-home/mishe-tauftauf/.mishe-tauftauf
ls -l "$site/feed.role-cache"/*.json \
| awk '{printf "%-28s %.6f\n", $9, $5/1000000}'
# Fit the MB column against the mean CPU-s column from 10.75 with awk:
# slope=(n*sxy-sx*sy)/(n*sxx-sx*sx), intercept=(sy-slope*sx)/n
```

### 10.77 The cold fold's variable child cost is kernel time (2026-11-29)

The 10.74 fold trigger is still absent: at 19:27Z `wake-mail.jsonl` held 273
rows, 242 `extend` and 31 `hit`, all `state=returned`, no rebuild, fallback,
forced or failed read. The live pin had moved to `15a8b159`. The hourly
measurement on the old pin (`438df28b`, 18:29Z) had a senses child at 4.312
CPU-s, apparently above the 3.5 trend bar, so the child was measured again
with `ru_utime` and `ru_stime` recorded separately per executable. Two forced
senses folds from the pinned source, same corpus, 197,396/197,397 record
decisions, memory pressure 0.00, CPU pressure `some` 26–37%, IO `some avg10`
0.91:

| run | Python reader | `mishe-records` user / system | `mishe-tape` user / system | elapsed |
| --- | ---: | ---: | ---: | ---: |
| A | 4.417 CPU-s | 1.680 / 2.092 CPU-s | 1.044 / 0.239 CPU-s | 18.825 s |
| B | 4.355 CPU-s | 1.575 / 1.540 CPU-s | 1.031 / 0.258 CPU-s | 13.702 s |

The Rust child's user time is stable within 0.105 CPU-s (6%); its system time
moves 0.552 CPU-s (36%). Retained history has the *same* pin `f70255ba` at
06:19 (records 2.909 CPU-s) and 11:22 (4.088) with comparable calm CPU pressure
(2.27 and 2.48) but load1 5.21 vs 9.63. The large swings are therefore mostly
kernel time and host contention, not a Rust code regression; the earlier
calm-host re-measurement in `rust-records-child-trend-20261126.md` reaches the
same conclusion on older samples.

The forced view digests differ (`ba1d6b176be5e0e0` vs `cd5b6b52c50ba781`)
because one chat row arrived between samples (36,386 → 36,387 entries), not a
cache fault: the live read after B had digest `cd5b6b52c50ba781`, 0.210 CPU-s
and one record decision. Limits: two samples on a busy host, so the ~1.6 CPU-s
user portion is measured but its exact floor on a calm host is UNKNOWN; as in
10.76, fold-specific peak RSS stays UNKNOWN.

The scheduled producer then measured the same new pin at 19:30:37Z: senses
forced 4.070 + 4.165 = 8.235 CPU-s (`mishe-records` 2.893, `mishe-tape` 1.272)
and genome 3.853 + 4.005 = 7.858 (records 2.788, tape 1.217); both live reads
0.179/0.322 CPU-s with equal view digests, `over: []`, memory pressure 0 and
16.4 GB available. Its senses digest `cd5b6b52c50ba781` and 197,397 decisions
match probe B exactly — independent same-pin agreement — while its child total
is lower than probe B's 3.115 CPU-s, consistent with the system-time variance
above. The producer's scheduled sample, not this wake's probe, is the detector
observation for the new pin.

Decision: no code slice from this variance. The next candidate is the
`mishe-records` user-time portion only. Its golden differential contract is
an identical forced-fold view digest and identical `V`/`N`/`S` record decisions
against the retired Python verifier on a frozen tape fixture, an unchanged
live-read digest with near-zero child CPU on an unchanged tape, and a separate
user/system report so a kernel-time saving is never claimed as Rust work.
Abandon if a calm pair puts user time under 1.0 CPU-s, or if cached wakes stay
this rare. Falsifier: on a calm host (CPU and IO `some avg10` < 10) two
same-pin folds with equal decisions move user time by more than 20%, or a
full-fold or failed-read row appears in `wake-mail.jsonl`.
The published verdict now carries fold elapsed, load1, CPU and IO `some avg10`
before/after the forced fold and `V/N/S` decisions, so a RED can be checked
against the calm-host bar directly from the signal.

Reproduce (throwaway script stays in the site home):

```sh
site=/home/mesh-home/mishe-tauftauf/.mishe-tauftauf
pin=$(readlink -f "$site/runtime/current")
tmp=$(mktemp -d)
for v in forced live; do
  PYTHONDONTWRITEBYTECODE=1 PYTHONPATH="$pin/src" PYTHONPYCACHEPREFIX="$tmp" \
    "$site/.venv/bin/python" "$site/artifacts/rust-plan-20261107/child-usertime-20261129.py" \
    "$site" senses "$v"
done
```

### 10.78 The published IO pressure was memory pressure (2026-11-29)

The 21:35:29Z scheduled sample was GREEN on `a56bbc42` (the pin then live):
senses 4.723 + 6.747 = 11.469 CPU-s / 112 MB, genome 4.167 + 8.230 =
12.397 CPU-s / 107 MB, `over: []`, all 8 binaries checked, live views equal at
0.232 and 0.176 CPU-s. `wake-mail.jsonl` holds 337 rows, all `returned`, so
neither 10.77 falsifier fired. The records child reported 2.219u/3.103s for
senses and 4.019u/3.014s for genome, but those folds are not a calm pair:
decisions were 197435 V against 181648 V + 15787 N, and CPU `some avg10` moved
3.87->16.11 and 15.91->3.96. No records user-time regression is established.

Reviewing that sample exposed a detector defect: the summary's `io psi` field
printed *memory* PSI, and no IO PSI was sampled at all. The 10.77 calm-host bar
requires CPU and IO `some avg10 < 10`, so the signal could not show whether a
fold met it. `checks/rust-measurement.py` now samples `/proc/pressure/io`
before and after each fold, publishes `io_pressure_some_avg10_before/after`,
and labels memory PSI as `mem psi`; unreadable PSI stays UNKNOWN. The detector
test drives the formatter with distinct values so a swapped label fails.

The 22:32Z scheduled sample is the first one expected to carry real IO PSI.
Two calm same-pin folds with equal record decisions and >20% records user-time
gap, or a full-fold/failed-read row in `wake-mail.jsonl`, still open the slice;
the 21:48Z host (load1 12.12) was not calm enough to force folds inside the
wake, so the calm pair remains UNKNOWN here.

### 10.79 The records reopen rule is now deterministic (2026-11-30)

The retained history at this wake had 329 samples across 201 release pins, with
22 samples carrying IO PSI. Only one same-pin pair had equal record decisions
and calm CPU and IO pressure: genome on `f37dd8f4e` at 09:03Z and 10:04Z. Its
`mishe-records` user time moved from 1.089 to 1.135 CPU-s, a 4.1% gap, below
the 20% reopen bar. The latest sample (21:16:13Z on `9d2c4961`) had CPU PSI
20.55–34.66 and was not calm. No retained measurement opens the records slice.

`checks/rust-measurement.py` now derives `calm_pair.state` from retained
samples and publishes it with each latest result. `open` requires a same-pin
pair with equal record decisions, both CPU and IO `some avg10` values below 10
on both sides, valid positive records-child user times, and a gap strictly over
20%. A comparable history with no gap over the bar is `closed`; missing or
malformed history, or no qualifying pair yet, is `unknown`. The state is
diagnostic and does not change the duty's GREEN/RED/UNKNOWN verdict. Focused
tests cover the threshold, same-pin/equal-decision requirement, calm-host bar,
and missing or malformed history.

This is committed-source logic only until the ordinary release cadence
promotes it and the scheduled measurement producer writes a fresh result with
`calm_pair`. The next observation is that result and the signal's freshness;
do not infer delivery from this test or commit.

### 10.80 The calm-pair rule is blind while pins churn (2026-12-01)

The detector is now live: `f83998e17` is an ancestor of the running pin, and
the scheduled producer wrote `artifacts/rust-plan-20261107/rust-measurement-latest.json`
at 03:21:51Z with `calm_pair.state = "closed"` ("largest comparable records
user-time gap is 4.1%"), `over: []`, 8 binaries checked, no drift. The rule
works as written; the question is what it can see.

The retained history holds 335 samples over 204 distinct pins, and only 38 pins
carry two or more samples: the plant ships a new pin every 10–20 minutes while
the producer samples hourly, so a *same-pin* pair is rare by construction.
Exactly one qualifying same-pin pair exists (genome on `f37dd8f4`, 4.1% gap).

The bytes under measurement are not that churny. The installed `mishe-records`
binary has kept one sha256 (`f446a233…`) across 178 consecutive samples from
2026-11-22 05:18Z to 2026-12-01 03:21Z, spanning 10 days and dozens of pins.
Grouping the history by that digest instead of by pin yields three calm,
equal-decision pairs, and the largest is **23.0%**: senses on 2026-11-30 at
04:58:22Z and 06:00:20Z, records user time 1.017 → 1.321 CPU-s, CPU PSI
0.0→0.0 and 0.09→3.51, IO PSI 0.42→0.52 and 0.28→3.14, equal `V=197496 N=0 S=0`
decisions, same installed bytes, different pins.

So the same-pin rule measures release cadence, not the Rust child: the child is
the same binary in both samples and its user time still moves 23% on a calm
host. The verdict stays `closed` — the published rule is unchanged, and one
cross-pin pair is not enough to reopen a slice. The measurement to add is a
second pairing key (installed-binary digest) reported alongside the pin pairing,
with its own pair count, so the slice can be judged by the code that actually
ran rather than by how often the plant ships. No Rust slice follows from this
observation alone: the records child user time (1.0–1.4 CPU-s) is 4–8% of a
7–9 CPU-s forced fold that only happens in measurement-injected folds, and
live wake reads are cached suffix extensions at 0.16–0.29 CPU-s.

Limit: the 23% pair spans two pins, so a caller change between them is not
excluded by the digest key alone. That is why the digest pairing is reported,
not promoted to the verdict, until the same-pin sample count is enough to
compare the two keys on the same data.

### 10.81 The two pairing keys now compare on the same history (2026-12-01)

`checks/rust-measurement.py` groups the retained samples a second way, by the
sha256 of the installed `mishe-records` bytes the sample measured
(`binaries.digests["mishe-records"]`), and publishes `digest_pair` beside the
existing `calm_pair` in the latest artifact, in each history row and in the
summary line. The published same-pin verdict is untouched: `calm_pair` still
opens only on a same-pin pair, and `digest_pair` is diagnostic.

The two keys were then run over the same 336 retained samples:

- by pin: `closed`, 1 pair, largest gap 4.1% (`f37dd8f4`, genome);
- by installed digest: `open`, 3 pairs, largest gap 23.0% (senses,
  2026-11-30 04:58:22Z and 06:00:20Z).

The digest key sees three times as many comparable pairs because the installed
binary changes far less often than the pin. The comparison is now a fact
about the same data rather than a projection: the pin key has almost nothing
to look at, and the key that matches the bytes that actually ran says the
records child moves 23% on a calm host while the verdict stays closed.

What this does not settle: the digest key cannot exclude a caller change
between two pins, and 79 of the 336 retained samples predate digest
provenance and are invisible to it. The verdict therefore stays `closed`
until a same-pin sample count is enough to compare the keys on the same
samples, or the caller between two same-digest samples is shown identical.
The next observation is a scheduled producer run that writes `digest_pair`
into `rust-measurement-latest.json`; until that file carries the field, the
source change is committed but not live.

### 10.82 The digest verdict rests on samples the host was not quiet through (2026-12-01)

The detector is live and observed: the running pin `8eef04535` descends from
`76107b97`, and the scheduled producer wrote
`artifacts/rust-plan-20261107/rust-measurement-latest.json` in the site home at 07:26:10Z with
`digest_pair.state = "open"` (3 pairs, largest gap 23.0%), `calm_pair.state =
"closed"` (1 pair, 4.1%) and `over: []`.

Two facts about the open pair change what it means.

The caller is now excluded for that pair, which was the limit left by 10.81.
Its two pins `02551721` and `2840ac6b` have byte-identical
`src/mishe_tauftauf/feed.py` (sha256 `1638b3bd…`) and an identical `rust/`
tree; the only source difference between them is in `engine_omp.py`, docs and
unrelated tools. The 23% records user-time gap therefore is not explained by a
change in the code that launches the child.

The host was not quiet through it. `CALM_PSI_BAR` is 10.0, so a sample counts
as calm even when the fold ran under rising pressure. The open pair's second
sample (`2840ac6b`, 06:00:20Z) rose from CPU PSI 0.09 to 3.51 and IO PSI 0.28
to 3.14 during the senses fold, and its records system time rose with it
(1.162 → 1.604 CPU-s). The same-pair run has the same shape: all three
digest pairs have a maximum PSI of 3.51 or more. Re-running the retained
history with the calm bar at 3.0 leaves **zero** comparable digest pairs; at
1.0 and 0.5 it is also zero.

So the published `digest_pair` open verdict is real but thin: it is one pair,
the caller is now shown identical across it, and it only exists because a 10.0
PSI bar admits folds that ran under visible pressure. The published
same-pin verdict stays `closed` and unchanged.

Next measurement: the calm bar itself, not another Rust slice. Two candidates
are visible now — keep 10.0 and say the verdict means "under the plant's own
noise floor", or tighten the bar so a fold that sees PSI rise past 3.0 is
excluded and report UNKNOWN until the plant produces genuinely quiet pairs.
The tie-breaker is the count of comparable pairs each choice leaves over the
retained history; today that count is 3 at 10.0 and 0 at 3.0, so the honest
choice is the bar that keeps the comparison possible and a verdict that names
the pressure it was measured under.

### 10.83 Post-observer ordinary reads are hits, but misses remain UNKNOWN (2026-12-03)

The cache observer is now present in two consecutive pinned measurements.
At 18:01:06Z, pin `510c769909005846c9d533909050142d286731f3` reported
`role_cache_miss: false` for ordinary senses and genome reads costing
0.199 and 0.160 CPU-s. At 19:02:22Z, pin
`c5b9d7a63bb7a47fade054f96b1b2db124c5948f` (a descendant of observer commit
`ec8f8e9d1`) again reported `role_cache_miss: false`, with ordinary reads at
0.315 and 0.221 CPU-s. Forced reads remained below the 5.0 CPU-s trigger
(4.408 and 3.812 CPU-s), `over` stayed empty, and each forced view digest
equalled its ordinary view digest.

The 19:02Z sample is not a quiet comparison with 18:01Z: CPU PSI was
37.62–42.60 throughout, above the 10 PSI calm bar. Across the retained
24-hour window there are 46 ordinary readings on 19 pins, but only four
non-null cache observations and all four are hits. The observer therefore
establishes the hit path, not miss frequency or miss cost; both remain
UNKNOWN.

The measured Rust boundary does not move. Repeated ordinary hits cost
0.160–0.315 CPU-s, while the 3.2–4.4 CPU-s forced folds are measurement-only
paths. No cache seam is costly enough on the common live path to justify a
Rust replacement yet. The next useful observation is an ordinary miss under
comparable low pressure, not another forced-fold comparison.

### 10.84 The next pinned sample is still a hit under pressure (2026-12-03)

The 20:04Z sample on pin `722cb39b6b2b419935c3cd77436dcc48ac1fb26b`
again reports `role_cache_miss: false` for both ordinary reads: senses at
0.261 CPU-s and genome at 0.223 CPU-s, with matching forced/live view digests.
CPU PSI ranged from 16.43 to 33.94 during the readings, above the 10 PSI calm
bar. Measurement-injected forced folds cost 8.495 and 8.172 CPU-s and do not
represent wake traffic. The retained artifact is
`artifacts/rust-plan-20261107/rust-measurement-latest.json`.

This sample confirms another hit, not the frequency or cost of actual misses;
those remain UNKNOWN. The live cache path stays unranked for Rust, and the next
useful evidence remains an ordinary miss under comparable low pressure. The
forced-fold threshold crossing under pressure does not change that decision.

### 10.85 The threshold RED is still a forced-fold result (2026-12-03)

At 21:06:18Z, the pinned sample on release
`12918ba48b480a6f623ceb9f11cc6cd4a84cee40` reported ordinary cache hits for
senses and genome at 0.214 and 0.178 CPU-s. Their live view digests matched
the corresponding forced views. The senses forced reader crossed the 5.0
CPU-s trigger at 5.061 CPU-s; its fold, including children, cost 10.476
CPU-s. CPU PSI was already 18.2–45.22 across the measured reads, and the
ordinary reads themselves stayed below 0.22 CPU-s. This explains the current
measurement RED without attributing the forced-fold cost to wake traffic.

The sample adds another ordinary hit, not a miss or comparable calm miss, so
miss frequency and cost remain UNKNOWN and no Rust seam is ranked. Keep the
cache path unranked. A repeated ordinary miss under CPU PSI below 10, with
caller cost materially above the observed 0.160–0.315 CPU-s hit range, would
change this decision. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` (measured at
21:06:18Z); its `over` field is the forced-reader threshold crossing.


### 10.86 The next pinned sample is another ordinary hit under pressure (2026-12-03)

At 22:06:58Z, release `7d0a32a02ef468de9db3686b1f51573e45b7d4ad` produced
matching live and forced view digests for both roles. The ordinary reader was
a cache hit for senses at 0.201 CPU-s and genome at 0.172 CPU-s. Forced readers
cost 4.027 and 4.363 CPU-s; their folds, including children, cost 8.500 and
8.750 CPU-s. CPU PSI ranged from 21.81 to 48.30 across the live reads, and the
guard began at 25.96. No trigger was crossed, but this was not a calm-host
sample. The history's `calm_pair` remains closed and `digest_pair` open.

This replaces the 21:06 sample as the latest observation, not its disposition:
ordinary reads remain cheap hits under pressure, while ordinary miss frequency
and cost remain UNKNOWN. The cache path stays unranked; the forced-fold CPU is
not evidence of a costly wake seam. A repeated ordinary miss below 10 CPU PSI
whose caller cost materially exceeds the observed 0.160–0.315 CPU-s hit range
would change this conclusion. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` and the last line of
`rust-measurement-history.jsonl`.

### 10.87 The 23:06:52Z sample repeats the hit pattern on a new pin (2026-12-03)

At 23:06:52Z, release `70befc36264f76fa26d4662834ebdc3409779338` produced
matching live and forced view digests for both roles. The ordinary reader was
again a cache hit for senses at 0.229 CPU-s and genome at 0.160 CPU-s. Forced
readers cost 3.495 and 3.535 CPU-s; their folds, including children, cost 7.326
and 7.021 CPU-s. CPU PSI ranged from 4.99 to 17.04, with the guard at 4.99. No
trigger was crossed (`over: []`), all 8 binaries matched their digests, and
the digest pair is open only because the comparable-record user-time gap is
23.0% under churn, not because of a digest mismatch.

This is the third consecutive GREEN sample with ordinary hits, the first on a
calmer host than 10.84–10.86. Ordinary miss frequency and cost remain UNKNOWN;
the cache path stays unranked. A repeated ordinary miss below 10 CPU PSI whose
caller cost materially exceeds the observed 0.160–0.315 CPU-s hit range would
change this conclusion. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` and the last line
of `rust-measurement-history.jsonl`.

### 10.88 The 00:08Z sample repeats ordinary cache hits under high CPU pressure (2026-12-04)

At 00:08:58Z, release `73f7a351869652be266ff8af35f44c433e33d4d6` produced matching
live and forced view digests for senses and genome. Both ordinary reads were
cache hits: 0.321 and 0.258 CPU-s, with CPU PSI of 54.13–55.56 and 43.43,
respectively. Forced readers cost 4.395 and 4.745 CPU-s, below the 5.0 CPU-s
reader trigger; their folds including children cost 8.754 and 9.331 CPU-s.
Peak RSS was 115,724 and 103,176 KB, below the 204,800 KB bound. The fold
pressure and cost do not represent ordinary wake traffic. All 8 binary digests
matched, `over` and `disagree` were empty, and the sample verdict was GREEN.

This adds an ordinary hit, not a miss under calm conditions. Miss frequency
and cost remain UNKNOWN, so no Rust seam is ranked. Keep the cache path
unranked until an ordinary miss repeats below 10 CPU PSI with caller cost
materially above the observed 0.160–0.321 CPU-s hit range. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` (measured at
00:08:58Z) and the last line of `rust-measurement-history.jsonl`.

### 10.89 Three newer samples retain the cache-hit result (2026-12-04)

The 01:09:06Z and 02:09:35Z samples again recorded ordinary cache hits for both
roles, with matching live and forced view digests. Ordinary caller CPU was
0.191/0.174 seconds at 01:09Z and 0.245/0.167 seconds at 02:09Z for
senses/genome. The 02:09Z sample was not calm: CPU PSI reached 40.48. At
03:10:20Z, release `871a7c8a2c75e89d723bbd82434bccad71e63c69` again had matching
view digests and cache hits, at 0.134/0.173 ordinary CPU seconds. Its CPU PSI
was below 10 for both forced reads, the guard read 14,687 MB available, all
eight binary digests matched, and `over`/`disagree` were empty.

Forced reader CPU at 03:10Z was 4.256/3.849 seconds, below the 5-second reader
trigger; folds including child CPU were 10.160/7.856 seconds. Those forced
costs do not establish recurring wake cost. The digest pair remains open for a
23.0% records user-time gap under churn, while view digests match; this is not
a semantic output mismatch. The ordinary cache path remains unranked, and
ordinary miss frequency and cost remain UNKNOWN. A repeated ordinary miss
below 10 CPU PSI whose caller cost materially exceeds the observed
0.134–0.321 CPU-second hit range would change this conclusion. Source:
site-local `artifacts/rust-plan-20261107/rust-measurement-history.jsonl` last
three lines and `rust-measurement-latest.json` (03:10:20Z).

### 10.90 The 04:11Z profile remains an ordinary cache-hit result (2026-12-04)

At 04:11:02Z, the pinned sample on release `1940a8ab806f9a280211d11051b5f7a488c0b615` again recorded ordinary cache hits for senses and genome, at
0.237 and 0.172 CPU-s. Live CPU PSI was 2.75 and 4.88, respectively; the guard began at 2.75 with 15,191 MB available. Both forced and live view
digests matched. Forced reader CPU was 3.798/3.521 seconds, below the 5-second reader trigger; folds including child CPU cost 8.389/7.204 seconds.
`over` and binary drift were empty.

This is another calm ordinary hit, not a miss. Miss frequency and cost remain UNKNOWN, so no Rust seam is ranked. The open digest pair reflects a
23.0% records user-time gap under churn; matching live/forced view digests show no semantic output mismatch. Keep the candidate unranked unless an
ordinary miss repeats below 10 CPU PSI with caller cost materially above the observed 0.134–0.321 CPU-s hit range. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` and the final rows of `rust-measurement-history.jsonl`.

### 10.91 The 05:11Z profile remains an ordinary cache-hit result (2026-12-04)

At 05:11:54Z, the pinned sample on release `0de8074059830766d123bb4a55eb91950e2f346f` again recorded ordinary cache hits for senses and genome, at
0.340 and 0.180 CPU-s. Live CPU PSI was 5.94 and 9.26, respectively; the guard began at 2.61 with 15,172 MB available. Both forced and live view
digests matched, no cache rebuild occurred, and `over`, `disagree`, provenance errors and binary drift were empty. Forced folds including child CPU
cost 6.930/6.479 seconds, which does not establish recurring ordinary cost.

This remains a calm ordinary hit, not a miss. Miss frequency and cost remain UNKNOWN, so no new Rust seam is ranked. The open records digest pair has
a 23.0% user-time gap under churn at pair PSI no higher than 5.03/3.65; matching live/forced view digests show no semantic output mismatch. Keep the
candidate unranked unless an ordinary miss repeats below 10 CPU PSI with caller cost materially above the observed 0.134–0.321 CPU-s hit range.
Source: site-local `artifacts/rust-plan-20261107/rust-measurement-latest.json` measured 05:11:54Z and its corresponding row in
`rust-measurement-history.jsonl`.

### 10.92 The 06:13Z profile is another cache-hit result under pressure (2026-12-04)

At 06:13:46Z, the pinned sample on release `50aa9495278a6412a67cd6ea2beb314a3e84040c` recorded ordinary cache hits for senses and genome, at 0.213 and
0.174 CPU-s. Their live view digests matched the forced reads. Live CPU PSI was 4.71 for senses and 20.06 for genome; the guard began with 12,938 MB
available and zero memory pressure. The forced reads used 3.735/3.819 reader CPU-s and folds including children cost 7.723/7.710 CPU-s, while pressure
rose to 20.06/26.43. `over`, `disagree`, provenance errors and binary drift were empty.

No ordinary miss repeated under low CPU pressure, and forced-fold cost is not recurring caller cost. Miss frequency and cost remain UNKNOWN, so no new
Rust seam is ranked. The records digest pair remains open at a 23.0% user-time gap under churn; matching digests show no semantic output mismatch.
Keep the candidate unranked unless an ordinary miss repeats below 10 CPU PSI with caller cost materially above the observed 0.134–0.321 CPU-s hit
range, or separately measured recurring caller cost exceeds it. Source: site-local `artifacts/rust-plan-20261107/rust-measurement-latest.json`
measured 06:13:46Z and its corresponding row in `rust-measurement-history.jsonl`.

### 10.93 The 07:14Z profile remains an ordinary cache-hit result (2026-12-04)

At 07:14:14Z, the pinned sample on release `ddd861f26b4ac06876be79843fd4438ba83d67f4` recorded ordinary cache hits for senses and genome, at 0.207 and
0.156 CPU-s. Their live view digests matched the forced reads. Live CPU PSI was 2.23 for senses and 2.49 for genome; the guard began with 16,335 MB
available and zero memory pressure. The forced reads used 3.468/3.114 reader CPU-s and folds including children cost 7.296/6.501 CPU-s, while pressure
stayed low at 2.23/2.49. `over`, `disagree`, provenance errors and binary drift were empty.

No ordinary miss repeated under low CPU pressure, and forced-fold cost is not recurring caller cost. Miss frequency and cost remain UNKNOWN, so no new
Rust seam is ranked. The records digest pair remains open at a 23.0% user-time gap under churn; matching digests show no semantic output mismatch.
Keep the candidate unranked unless an ordinary miss repeats below 10 CPU PSI with caller cost materially above the observed 0.134–0.321 CPU-s hit
range, or separately measured recurring caller cost exceeds it. Source: site-local `artifacts/rust-plan-20261107/rust-measurement-latest.json`
measured 07:14:14Z and its corresponding row in `rust-measurement-history.jsonl`.

### 10.94 The 08:15Z profile is a cache-hit result with pressured forced folds (2026-12-04)

At 08:15:31Z, the pinned sample on release `ed5991ad4e815d5b4a3cceacfbe8e6a3caf49fc4` recorded ordinary cache hits for senses and genome, at 0.240 and
0.211 CPU-s. Their live view digests matched the forced reads. The guard began with 14,858 MB available and zero memory pressure. Forced folds
including child CPU cost 8.695/8.246 CPU-s; CPU PSI rose to 31.49 for senses and was already 36.75 before genome. `over`, `disagree`, provenance
errors and binary drift were empty. The records digest pair remains open at a 23.0% user-time gap under churn.


The pressured forced-fold cost does not establish recurring ordinary caller cost. Miss frequency and cost remain UNKNOWN, so no Rust seam is ranked.
Keep the candidate unranked unless an ordinary miss repeats below 10 CPU PSI with caller cost materially above the observed 0.134–0.321 CPU-s hit
range, or separately measured recurring caller cost exceeds it. Matching live/forced digests show no semantic output mismatch. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` measured 08:15:31Z and its corresponding row in `rust-measurement-history.jsonl`.

### 10.95 The 09:16Z profile keeps the ordinary cache path unranked (2026-12-04)

At 09:16:46Z, release `a3f1618ef3097e03e4e3e5b3633fccea64a697e9` recorded
ordinary cache hits for senses and genome at 0.202 and 0.160 CPU-s, with live
view digests matching the forced views. The senses forced fold cost 13.624
CPU-s including children, of which `mishe-records` used 8.844 CPU-s; it read
173,201 V, 24,736 N and 0 S decision lines while the tape advanced. CPU PSI
was 6.55 before and 3.65 after, while I/O PSI rose from 0.24 to 10.5. Genome's
forced fold cost 6.643 CPU-s including children, and the tape did not advance.
The guard reported 14,163 MB available, all eight binary digests matched, and
`over`, `disagree` and provenance errors were empty.

The expensive forced senses fold is not evidence of recurring ordinary caller
cost: both ordinary calls were cache hits, and their digests agree with the
forced views. Miss frequency and cost remain UNKNOWN, so no Rust seam is
ranked. The `calm_pair` and `digest_pair` summaries are retained-history
comparisons, not a mismatch in this sample. Keep the candidate unranked unless
an ordinary miss repeats below 10 CPU PSI with caller cost materially above
the observed 0.134–0.321 CPU-s hit range, or separately measured recurring
caller cost exceeds it. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` measured
09:16:46Z and the corresponding final row in `rust-measurement-history.jsonl`.

### 10.96 The 10:16Z profile remains an ordinary cache-hit result (2026-12-04)

At 10:16:26Z, release `4f3fcf0eb5cf47ca56e7b538a13e1019fdf539fa` recorded
ordinary cache hits for senses and genome at 0.256 and 0.164 CPU-s, with
live view digests matching the forced views (`a16f6df3abaf9e84` and
`98bb2262c11fb27d`). Senses live reads used 2 V lines with no cache rebuild;
genome live reads used 6 V lines. Live CPU PSI stayed flat (5.3→5.3 for
senses, 8.94→8.94 for genome) and I/O PSI stayed flat (0.48→0.48 and
0.93→0.93). The tape did not advance in either role. The guard began at
3.15 CPU PSI with 14,178 MB available and 0.01 memory PSI; load1 was 5.38
against 16 online CPUs.

Forced reader CPU was 3.457/3.119 seconds, below the 5-second reader trigger;
folds including children cost 7.311/6.238 CPU-s, of which `mishe-records`
used 2.704/2.126 CPU-s. Forced CPU PSI rose to 8.94 for senses and fell to
6.88 for genome while I/O PSI rose to 0.93 and 2.4. `over`, `disagree`,
provenance errors and binary drift were empty; all eight binary digests
matched. The `calm_pair` remains closed (largest comparable records user-time
gap 4.1%, 1 pair, max pair cpu/io psi 5.03/2.73) and the `digest_pair` remains
open (23.0% gap, 3 pairs, max pair cpu/io psi 5.03/3.65).

Mining the retained history (461 live readings across 418 rows, 2026-11-17
through 2026-12-04) shows zero ordinary misses, live CPU of 0.084–0.406
seconds (mean 0.168), and live view digests matching forced view digests in
every row. The 0.134–0.321 CPU-s hit range cited in earlier entries is a
subset of the full retained range. This is another ordinary hit, not a miss:
miss frequency and cost remain UNKNOWN, so no Rust seam is ranked. The open
digest pair is a retained-history comparison, not a semantic mismatch in this
sample. Keep the candidate unranked unless an ordinary miss repeats below
10 CPU PSI with caller cost materially above the observed hit range, or
separately measured recurring caller cost exceeds it. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` measured
10:16:26Z and the final rows of `rust-measurement-history.jsonl`.

### 10.97 The 11:18Z profile remains ordinary cache hits under high CPU pressure (2026-12-04)

At 11:18:23Z, release `462ce2cc5b778df62b0bf70165ec7d66b541e09b` recorded
ordinary cache hits for senses and genome at 0.167 and 0.169 CPU-s. Their live
view digests matched their forced reads (`d0aa93a791455748` and
`efe25798781cc142`), and the tape stayed unchanged during each forced read.
CPU PSI was already 47.28 for the senses caller and 30.11 for genome; the
guard reported 44.9 CPU PSI and 13,128 MB available. Both forced folds cost
about 8.8 CPU-s including children, with peak RSS at 114,864 and 110,452 KB.
The forced costs occurred under pressure and do not establish recurring
ordinary caller cost. `over`, `disagree`, provenance errors and binary drift
were empty; all eight binary digests matched.

This is another ordinary hit, not a miss under calm conditions. Miss frequency
and cost remain UNKNOWN, so no Rust seam is ranked. The retained `calm_pair`
is closed at a 4.1% comparable-record user-time gap; `digest_pair` is open at
23.0% under churn, while this sample's view digests match. Keep the candidate
unranked unless an ordinary miss repeats below 10 CPU PSI with caller cost
materially above the observed 0.084–0.406 CPU-s history range, or separately
measured recurring caller cost exceeds it. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` measured
11:18:23Z and the final rows of `rust-measurement-history.jsonl`.

### 10.98 The 05:40Z profile remains a pressured forced-read, not a Rust seam (2026-12-05)

At 05:40:41Z, release `da83cdd6117e7c9d4f7479ed3fd3953198f1abb0` recorded
ordinary cache hits for senses and genome at 0.210 and 0.198 CPU-s. Their live
view digests matched the forced reads. The guard began with 25,460 MB available
and zero memory pressure, but CPU PSI was already 35.97 and reached 41.71
during the forced reads. Forced reader CPU was 3.457/3.639 seconds and peak
RSS was 114,936/103,516 KB, below the 5-second and 204,800 KB bounds.
`over`, `disagree`, provenance errors and binary drift were empty.

A bounded scan of the retained 430-row history found 135 actual-caller
readings below 10 CPU PSI from 2026-11-29 through 2026-12-05 01:37Z. None
recorded an ordinary cache miss, and none crossed the forced-reader CPU or RSS
bounds; the calm samples span 66 pinned `feed.py` paths and 67 release commits.
The forced costs in this newest sample are pressure-confounded and do not
establish recurring caller cost. Miss frequency and cost remain UNKNOWN, so no
Rust seam is ranked. Keep the candidate unranked unless a calm ordinary miss
repeats, a reader trigger is crossed, or calm recurring cost materially exceeds
the retained range. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` measured
05:40:41Z and the corresponding row and bounded history query in
`rust-measurement-history.jsonl`.

### 10.99 The 06:40Z profile remains cache hits with pressure-confounded forced reads (2026-12-05)

At 06:40:53Z, release `a7d5f16b02c8aa22899ea2801f17934a289ef702` recorded
ordinary senses and genome calls at 0.211 and 0.287 CPU-s. Both were cache
hits, and each live view digest matched its forced read (`7ecb7f54a47ef896`
and `ce8af93007cbedac`). The recorded `feed.py` bytes match the checkout
(SHA-256 `93effe32…`). The forced reads used 115,164 and 103,384 KB peak RSS,
below the 204,800 KB trigger, and reader CPU was 2.875 and 3.558 seconds,
below the 5-second trigger. No tape movement, provenance error, binary drift,
over-bound or disagreement was recorded.

This is not a calm forced-read comparison: CPU PSI began at 11.67 for senses
and 21.59 for genome, reaching 38.51 for genome. The forced fold costs of
5.745 and 7.372 CPU-s including children therefore do not establish recurring
ordinary caller cost. This sample adds no repeated ordinary cache miss or
reader-trigger breach, so no Rust seam is ranked; miss frequency and cost
remain UNKNOWN. Keep the candidate unranked unless a calm ordinary miss repeats,
a reader trigger is crossed, or calm recurring cost materially exceeds the
retained range. Source: site-local
`artifacts/rust-plan-20261107/rust-measurement-latest.json` measured
06:40:53Z.

### 10.100 The open digest verdict is one old outlier across 8 pairs (2026-12-08)

The `digest_pair` summary has been quoted as "open, 23.0%" since 10.81 as if it
described the current `mishe-records` child. Mining the 505 retained rows
(`artifacts/rust-plan-20261107/rust-measurement-history.jsonl`, never
committed) shows it does not. There are eight calm, equal-decision pairs under
one installed digest, and their gaps are:

- genome, digest `49104857`: 16.0%, 10.0%, 8.1%;
- senses, digest `49104857`: 20.4%, 1.9%;
- genome, digest `f446a233`: 8.5%, 4.1%;
- senses, digest `f446a233`: **23.0%**.

The maximum is the only sample under `f446a233`, a digest last measured
2026-12-01T17:35Z; every pair under the current `49104857` is at or below
20.4%, and the median over all eight pairs is 9.2% (genome alone 8.1%). So the
open verdict is carried by one old pair, and "max" alone hides that: a wake
only reads the summary cannot tell one outlier from a systematic gap.

Two changes follow in `checks/rust-measurement.py`: the pair state now
publishes `median_user_gap` beside `max_user_gap`, and `digest_pair` lists the
installed digests it compared (`digests`, 8 characters each), so a reader can
see both the spread and whether two samples ran the same bytes. The two
digests are not interleaved in time (one switch at 2026-11-22T05:18Z and one
at 2026-12-01T17:40Z), so a pair never straddles a binary swap; but a digest
can recur (both groups contain pins from weeks apart), so a pair may still
straddle a caller change, which is why this stays diagnostic.

### 10.101 The fold profile puts Python self-time in framing and DM parsing; two micro-candidates did not measure (2026-12-08)

One forced full fold of the senses tape (`Feed.role_entries(role,
_force_full=True)` in a fresh process, 36,396 entries) under `cProfile`
cost 8.68 CPU-s and 353 MB peak RSS, so no host guard was crossed. The
largest Python self-times were:

| function | self CPU-s |
| --- | ---: |
| `BufferedWriter.write` into `mishe-records` ((594,472 calls)) | 2.88 |
| `_iter_streamed_feed` (framer output parsing) | 1.36 |
| `str.splitlines` | 0.83 |
| `_verified_stream` | 0.64 |
| the `[record]` line generator | 0.56 |
| `_role_fold`'s `addressed` -> `dm_recipient`/`_natural_dm_pattern` | 0.37 + 0.36 |

The first row is the call that hands framed entries to the Rust verifier
child, so most of the fold is either that pipe or the Python framing loop over
it, not the role projection. Two bounded candidates were tested on an
interleaved A/B of identical forced folds (same entries and view digest):

- one concatenated write (`header + body + b"\n"`) instead of three: base
  2.923/3.417/2.924 against patched 2.994/3.200/3.102 CPU-s, inside the
  ~0.5 CPU-s run-to-run spread. Not committed.
- a `"[record]" in body` substring test before the per-line `lstrip` scan in
  `_VerificationPass.verify`: the predicate itself is 0.364 -> 0.188 CPU-s
  over the 310,571 live bodies, but whole-fold A/B showed no effect (base
  3.622/4.455/3.454 against patched 3.610/4.005/4.005). Reverted, uncommitted.

So the profile does not yet name a Rust seam that would beat the spread of
one A/B pair. Next measurement: a larger fold sample (several pairs per
variant) or a per-entry counter split of `mishe-records` versus `mishe-tape`
time, before any further slice is proposed. The ordinary read stays cheap
(0.084-0.400 CPU-s, no cache miss in 517 readings), so nothing here changes
the unranked state of the next-rust-slice candidate.

### 10.102 The per-child split names record verification, not framing (2026-12-08)

One guarded forced senses fold per run, with `os.wait4` CPU per child, on pin
`f56700b2` (site home, 273 MB tape, 36,394 view rows). The persisted
same-revision role view digest equalled the forced fold's digest in every run,
so the workload is the ordinary read's.

| run | records child | tape child | Python reader self |
| --- | ---: | ---: | ---: |
| a | 2.140 | 1.175 | 3.025 |
| b | 2.605 | 1.208 | 3.626 |
| c | 2.389 | 1.221 | 3.199 |

The records child dominates child CPU in every run and the framing child is
stable at ~1.2 CPU-s, so framing is not the seam. A direct count on the
records child's `write` (run c) saw **198,157 entries** carrying record
references while the view keeps 36,394 rows: most of the fold's work is
per-entry piping and verification of entries the projection later prunes.

Two structural costs follow, both with the same golden contract (identical
view digest and identical `V`/`N`/`S` decisions): the body is decoded to text
in `_iter_streamed_feed` and encoded again in `_RecordsChild.write` for every
entry sent, and the Python loop re-parses the framer's text header per entry.
The next measurement is the first of these, because it is the smallest: carry
the framer's body bytes on the entry and write them to the child unchanged,
A/B on identical folds. The harness is
`SITE_HOME/artifacts/rust-plan-20261107/fold-child-split-20261208.py`.

Runs after these were refused by the host guard (`cpu pressure some avg10`
5.35 then 22.56 against the 5 bar), so the A/B is UNKNOWN until a quiet host.

### 10.103 The encode/decode seam is real but tiny; verification, not writing, is the cost (2026-12-08)

Measured on pin `a0962200` (site home, 273 MB `chat.log`, 310,592 framed entries)
without the fold A/B the guard kept refusing: a direct measurement of each
suspected cost on the live tape.

- Decode in `_iter_streamed_feed` and re-encode in `_RecordsChild.write`:
  198,189 record-bearing bodies, 55,121,027 bytes. Decoding all of them costs
  0.020 CPU-s and encoding them 0.019 CPU-s (three trials each, same result), so
  the whole seam is ~0.04 CPU-s of a ~3 CPU-s fold. Not worth a slice: it is
  two orders below the ~0.5 CPU-s run-to-run spread.
- Per-entry write calls into the child: the same stream written as three
  `write`s against one concatenated `write` measured 0.85-1.23 against
  0.32-0.37 writer-thread CPU-s in a bare pipe microbenchmark, but through the
  real `_RecordsChild` with its drain thread the difference disappeared
  (three: 0.251/0.244, one: 0.210/0.232 CPU-s, 198,157 identical `V` kinds both
  ways). The pipe microbenchmark overstates it because it has no reader
  buffering; the real path already does. Not committed.
- The phase split of one forced fold (`fold-phases-20261208.py`): framing parse
  alone 0.93/0.73 CPU-s over 310,592 entries, framing + record verification
  2.07/1.58 CPU-s, whole fold 3.29/3.09 CPU-s (36,393 rows). So the records
  pass is about 0.8-0.9 CPU-s and the role projection about 1.0-1.5 CPU-s of
  Python work.

Where the records child's own CPU goes, measured directly on this host: the
same 198,189-entry stream through `mishe-records verify` costs 0.9-1.0 user +
1.0-1.1 sys CPU-s, and 198,157 of the decisions are `V` (the store answered)
against 32 `S`. The 12.3% of references that repeat (173,819 distinct digests
for 198,157 references) are already served from the store, so the remaining
cost is per-entry SQLite lookup plus the stdin/stdout pipe traffic, not envelope
verification. A per-entry cost that is mostly sys time and already V is not a
promising Rust seam: it is already Rust.

Conclusion for the standing question: no seam measured this wake clears the
spread. The next candidate should target the Python side the phase split names
(the ~1.0-1.5 CPU-s role projection), and its golden contract is the same
identical view digest over rows. The A/B harness
`ab_bytes_passthrough-20261208.py` is kept for when the guard passes, with the
prediction above as its refutation criterion.

### 10.104 The role projection's real cost is per-body text splitting, not DM parsing (2026-12-08)

The projection profile the last wake queued, run on pin `6c8e32626` with the
verified stream collected once outside the profiler (`fold-projection-profile-20261208.py`,
310,605 verified entries): `_role_fold` itself costs 1.83/2.00 CPU-s over two
trials (the 1.0-1.5 estimate from the phase split held). cProfile top of the
2.56 s run:

- `str.splitlines` 0.891 s over 894,286 calls — three per entry, one per
  body line, inside `wall_text.addressed`/`dm_recipient`.
- `_role_fold` self 0.399 s; `addressed` 0.268 self / 1.574 cum;
  `dm_recipient` 0.310 self / 0.955 cum (310,348 calls);
  `re.Pattern.fullmatch` 0.197 s over 684,616 calls.

So the DM/addressed regex layer the older profile named (0.37+0.36 s at
§10) is real but the dominant term is splitting every chat body into lines
three times before any pattern runs — 894k `splitlines` for 310k entries.
A Rust slice would win by parsing bodies once (or not splitting at all when
no `addressed` marker is present), with the golden contract unchanged:
identical view digest over rows. Candidate, not yet scheduled; the seam is
~1.8 CPU-s of a ~3.3 CPU-s forced fold, the largest named Python cost left.

### 10.105 The splitlines cost was mostly avoidable in Python (2026-12-08, commit 47e951ae0)

Before scheduling a Rust slice for §10.104, the seam was retried in Python:
every caller kept only ``splitlines()[0]``, so ``wall_text.first_line`` now cuts
at the first break and falls back to the exact slow path only when the first line
holds another ``str.splitlines`` break character. ``dm_recipient``,
``near_miss_dm`` and ``addressed`` all use it, and ``addressed``
no longer splits a body that ``dm_recipient`` splits again. (``record_tag``
was also a caller then; it was retired with the DM-triage pass on 2026-12-11.)

Measured on the 310,613-entry verified stream, role ``genome``, two trials:
0.79/0.81 CPU-s against 0.92/1.06 for the old code, identical view digest
(``250c5886e5338fd5``). Equivalence: 200,010 fuzzed strings over every break
character and the whole stream, zero mismatches; a regression test pins the
break-character cases. This is a Python-only cut of the same seam; it does not
retire the Rust candidate, but the remaining projection cost is now smaller, so
a Rust slice must be measured against the new baseline (plan 10.104 numbers are
pre-change).

### 10.106 Re-profile after 10.105: no new seam clears the spread (2026-12-08)

The re-profile 10.105 asked for, run on the checkout source with
``PYTHONPATH=src`` (the pin predates ``47e951ae0``, and an uncommitted peer
edit to ``wall_text.py`` was present in the working tree during the run) and
the stream collected once outside
the profiler (310,622 verified entries, ``fold-projection-reprofile-20261208b.py``
in the site artifacts): ``_role_fold`` plain trials 0.779/0.749 CPU-s (the
1.979 s cProfile trial is profiler overhead; its relative split is the evidence).
Top of the profile, tottime:

- ``_role_fold`` self 0.314;
- ``first_line`` 0.220 over 617,014 calls (two per entry);
- ``addressed`` 0.189 self, ``_dm_recipient_of`` 0.186,
  ``re.Pattern.fullmatch`` 0.176 over 677,836 calls;
- ``re.Pattern.search`` 0.146 (the break-character scan in ``first_line``).

So the remaining projection is spread thin over per-entry dispatch, two
``first_line`` calls and one DM fullmatch each; no single term is the ~1 CPU-s
kind of target a slice needs. Micro-candidates measured and refuted on the same
stream, no code changed:

- ``entry_timestamp`` (0.074-0.118 CPU-s profiled): replacing ``removesuffix``
  with an ``endswith`` branch or slicing is not faster; interleaved trials put
  the shipped form at or below every variant (shipped 0.162/0.183/0.174 against
  0.090-0.220 for the variants, three trials).
- ``_dm_recipient_of`` (0.121 CPU-s isolated): dropping the per-call ``set(roles)``
  and the duplicate ``first.lower()`` measured 0.098 CPU-s, a ~0.02 CPU-s gain
  inside a ~0.25 CPU-s noise band. Not worth a commit.

Conclusion for the standing question: the Python cuts of 10.105 have taken the
projection's easy cost; what is left is per-entry call overhead across several
small functions, which is exactly where a Rust slice of the whole projection
(not one helper) would have to be measured, and a build is still gated by host
load (9.0 against the guard's 4.0 bar). Next: compare a single-pass Rust
projection design against the 0.75 CPU-s baseline when the guard allows a
cgroup-capped build outside the checkout.

Later guard decisions supersede that bar: §10.44/§10.45 moved it to host
saturation with PSI bars, and plan 10.180 (2026-12-14) stopped judging host
loadavg by default entirely, because `/proc/loadavg` counts tasks outside the
4.5-CPU plant slice (`checks/rust-measurement.py`, `host_guard`). A build is
gated by the slice's own `cpu.pressure full`, not by the 4.0 load bar quoted
above.

### 10.107 `mishe-tape-facts` retired: built, never consumed (2026-12-08, commit 1593187fc)

The standing rule is that every path either goes ahead wired to a consumer or
is retired. `mishe-tape-facts` was the second case: built, installed,
differential-tested, and with no production caller. `docs/protocol-boundaries.md`
said so in its own words ("No production module imports `tape_facts`; only
tests/test_tape_facts_reader.py (removed by 1593187fc) calls it"), and 10.104's consumer profile
already put byte-level extraction under 5% of the disposition duty. Keeping the
crate, its Python reader and two test files alive only kept a second
implementation of a responsibility nothing uses.

The commit deletes `rust/mishe-tape-facts/`, src/mishe_tauftauf/tape_facts.py (removed by 1593187fc),
tests/test_mishe_tape_facts.py (removed by 1593187fc), tests/test_tape_facts_reader.py (removed by 1593187fc), its install
entry in `tools/install-rust-binaries.sh`, its `parsing-policy.json` boundary
registration, its cache stub and measurement crate entry, and every doc
reference (posix-binaries, protocol-boundaries, component-deploy's step 3 no
longer names it). `tests/test_install_rust_binaries.py` now expects six
binaries; 20 affected tests pass and `tools/check_parsing.py` PASSes (no new
legacy sites).

What is left on the site and who owns it: `$SITE/bin/mishe-tape-facts` and its
install record, and the promoted component with its ledger. They are the
site's data, not the repository's; the components detector reports all
promoted components GREEN. If the site copy is removed, the detector's
install-digest comparison simply has nothing to compare, and the component
ledger keeps the promotion history. Rebuilding the crate from history is the
route back if a consumer ever wants the one-pass facts.

### 10.108 The live role read splits 0.74 / 1.9 / 1.1 CPU-s; both Python micro-cuts measured flat (2026-12-09)

Same-wheel split of one genome role read on the live pin (310,760 framed
entries, script `reader-split-20261209.py` in the site artifacts): framing
parse 0.742 CPU-s, parse plus verification 2.730 CPU-s, `_role_fold` 1.101
CPU-s. So the verification glue around the `mishe-records` child is ~2.0
CPU-s and the fold ~1.1 CPU-s; the child itself is measured in the
`rust-measurement` detail (mishe-records 2.423 + mishe-tape 1.282 CPU-s for
genome there, the remainder being the child processes).

Two candidates were A/B'd on the same stream and both measured flat, no code
changed:

- `_dm_recipient_of` (`dm-recipient-ab-20261209.py`): building the role set
  once and lowering the first line once, digest-identical, 0.659-0.726
  CPU-s shipped against 0.707-0.809 variant over three trials. Refuted.
- Batched `verify` (`verify-batched-20261209.py`): one call per 64 entries
  instead of per entry, same 310,760 verified sequences, 1.860 / 1.586 /
  1.753 CPU-s for batch 1 / 64 / 512. The batch-64 lead is inside the run
  spread; not a commit.
- The routing-ledger decode (`ledger-decode-20261209.py`) now measures
  0.097-0.121 CPU-s for the whole 8.5 MB ledger, not the ~1.4 s that
  5c8db109f's message quotes: that figure was measured under the loaded
  host, so a Rust line filter would save at most ~0.1 CPU-s per change.
  Not a seam.

The remaining parse loop is per-entry `readline`/`read`/`decode`/`FeedEntry`
construction (profile tottime: `_iter_streamed_feed` self 1.036 s, bytes
decode 0.348, FeedEntry init 0.293). That is the shape a single-pass Rust
reader would remove, and it needs a build: still gated by host load. Next:
compare a Rust one-pass reader design (frame parse + verify dispatch +
projection) against this 2.73 CPU-s baseline when the guard allows a
cgroup-capped build outside the checkout.

Later guard decisions supersede "still gated by host load" above: plan
10.180 (2026-12-14) stopped judging host loadavg by default, because
`/proc/loadavg` counts tasks outside the 4.5-CPU plant slice
(`checks/rust-measurement.py`, `host_guard`); the judged facts are the
slice's own `cpu.pressure full` and host CPU some-PSI; §10.185
(2026-12-14) later made memory slice-judged too when the slice is
present (host memory PSI recorded, never judged; absent slice keeps
the host bar); §10.186 made IO slice-judged the same way. §10.109 built the prototype anyway.


### 10.109 The Rust one-pass reader prototype matches Python's view digest at ~2.3x less CPU (2026-12-09)

The previous wake was cut at the hard cap after writing
`artifacts/rust-plan-20261107/reader-scratch/` (186-line `main.rs`, built
binary) but before recording any number. Reconcile first: no commit was made
(HEAD carried only peers' commits), the checkout was clean apart from the
pre-existing untracked `uv.lock`, and its `sed -i ... /dev/null` calls edited
nothing. The prototype was re-run from scratch on a frozen copy of the live
tape (274,166,838 bytes, `/tmp/snap-home/chat.log`) so both readers saw the
same bytes.

- Python, `feed.Feed(home).entries(verify_records=False)`: 310,777 entries,
  **1.453 CPU-s** (repeats measured 1.31-1.62 across the loaded host).
- Rust prototype `direct` mode (read the tape, frame it, parse the header,
  build the entry structs, no `mishe-tape` child): 310,777 entries,
  body_bytes 242,940,377, **0.36-0.39 s parse** plus 0.19-0.29 s file read,
  0.59-0.65 s total, on three repeats.

The digest is the contract: an FNV-1a 64 fold of `sequence` (LE u64) and
then `timestamp`, `source`, `body` each UTF-8 bytes plus a NUL separator is
`3970f07d597418bb` from both readers over all 310,777 entries. Independent
byte check: `mishe-tape frames` reports total body bytes 242,940,377, equal
to the Rust prototype's count and to Python's UTF-8 byte sum (the Python
body *character* sum is 242,633,949; 18,996 entries carry non-ASCII).

Two prototype defects were found and fixed only in the scratch crate, which
is evidence, not committed code: it counted the frame newline as body on
`.-`-terminated entries (299,799 of 310,777 bodies do not end in LF), giving
243,240,176 instead of 242,940,377; and it had no digest at all. Both were
caught by the cross-reader comparison, which is why the digest, not the entry
count, is the acceptance criterion.

Scope: this measures framing plus entry construction only. Verification
dispatch (`mishe-records`) and `_role_fold` are still Python and are the
larger part of the 2.73 CPU-s role read. Next: add the verify dispatch and the
role projection to the prototype and diff the full role view digest against
Python before proposing any tracked crate.

### 10.110 The full role-view baseline: 2.26 CPU-s warm, and verification is store-bound not dispatch-bound (2026-12-09)

Continuing 10.109 toward the full-view contract. The frozen tape copy
(274,166,838 bytes) was paired with a snapshot home whose `records/` is a
hardlink farm of the live store, so the `mishe-records` child resolves.

- Python fold-only on the frozen tape (`entries(verify_records=False)` ->
  `_role_fold` -> `_role_view`): 310,777 entries, view 2,166 entries
  (control 2,081, inbox 12, recent 12, sources 65, yield yes), entries digest
  `3970f07d597418bb`, **view digest `2a884084be2b0aa5`**, parse 1.707 +
  fold 0.656 = **2.363 CPU-s**, 756 MB peak RSS.
- Python full verified role read on the live tape with the warm verified
  store (`role_entries('rust-plan', _force_full=True)`): view 2,166,
  view digest `16e6b219a23518e1` (the tape grew past the 04:17Z frozen copy),
  **2.256 CPU-s**, 66 MB peak RSS.
- A cold verification pass over the frozen tape with an empty verified store
  did not finish in 900 s and was killed (`(no output)`, load ~8). Record
  verification reads whole record files; its cost is dominated by the
  verified-store state, not by per-entry dispatch.

Conclusion: the differential contract for a Rust slice is the fold-only view
digest on a frozen tape plus the live verified view digest as the consumer
observation; verification stays in `mishe-records` and is not a Rust target.
The warm live read is already 2.26 CPU-s, so a slice must beat the framing +
entry construction + fold share (2.36 CPU-s measured here, on a loaded host)
without owning verification. Next: role fold in the prototype, diff against
`2a884084be2b0aa5`.

Fold profile (cProfile, inflated totals, shares are what matter): of the
0.65 CPU-s fold, `addressed` is the largest share (cum 0.808/1.641: first-line
extraction 0.238, canonical `[dm]` fullmatch 0.175, `_dm_recipient_of` 0.384
including the natural-prose path), then `_role_fold` itself 0.291,
`chat_protocol._decode` 0.186, `receipt_line` 0.106 and `entry_timestamp` 0.098.
A fold slice must reproduce these regex semantics byte-exactly or not move.


### 10.111 The framed-stream glue is 0.67 CPU-s of a 2.31 CPU-s warm read; a framing crate would not pay (2026-12-09)

Reconciled first: the wake before this one (attempt 835) ended with no yield
and only read-only commands (`sed`, `grep`, `cat` on `feed.py`). The checkout
was clean apart from the peer's untracked `uv.lock`, and no pin or wall
changed, so nothing there needs undoing.

The framing itself is already Rust: `mishe-tape frames` writes the `E`/`F`
records and the child's CPU is not in the Python figure. The Python-side glue
is `_iter_streamed_feed` (header split, body read, UTF-8 decode, fact parse
and `FeedEntry` construction).

- Unprofiled warm read, two runs on the live tape, same process:
  2.346 and 2.305 CPU-s, 66-71 MB peak RSS (`warm_read_unprofiled_20261209.py`).
  cProfile inflated the same read to 6.06 s, about 2.6x.
- Bare framed pass with no verification, five runs over 310,820 entries
  (`stream_only_20261209.py`, load 2.3): 0.685, 0.738, 0.661, 0.668 and
  0.643 CPU-s. The median is 0.67 CPU-s, about 29% of the warm read.

Disposition: no crate for framing. A Rust framer that hands Python typed
entries still pays `FeedEntry` construction in Python. The header parse and
UTF-8 check are only part of the 0.67 CPU-s, so a faster reader would save a
fraction of it. The 0.8 CPU-s stop line in the wall was defined for the
combined glue (`_iter_streamed_feed` + `_verified_stream` + `write`). Only the
first term is measured here. `_verified_stream` is generator overhead around
`verify`, which is already Rust-backed. `write` (records-child dispatch) was
not isolated, and it is the one open candidate: its profiled share was 0.54
of 6.06 s (`feed.py:671`, `_child_for` at `feed.py:761`).

Next measurement: isolate `write` plus `_child_for` on a forced fold, unprofiled,
against the 0.67 CPU-s stream baseline above. If their combined cost is under
0.8 CPU-s, stop the framing line. Otherwise rank `write` as the next seam and
use the same differential digests (entries `3970f07d597418bb`, view
`16e6b219a23518e1` live).

Follow-up, same wake: `write` was measured unprofiled on the live tape
(`write_only_20261209.py`, 198,190 record-carrying entries, encode + `E`
header + three writes to `/dev/null`): 0.162, 0.147 and 0.152 CPU-s, median
about 0.15. This is a floor, since a real pipe costs more. `_child_for` and
`_same_home` add a further share that was not isolated. Its profiled cost,
0.28 and 0.22 of 6.06 s, suggests roughly 0.1 CPU-s unprofiled. That puts the
combined glue (stream 0.67 + write ~0.15 + `_child_for` ~0.1 + the unmeasured
`_verified_stream` wrapper) near 1.0 CPU-s, above the wall's 0.8 line. The
wall's line was the decision rule, so the framing line is not closed by
the figures alone. The largest share, 0.67 CPU-s, is `FeedEntry` construction
and UTF-8 decode, which the fold needs in Python, so a framing crate would not
remove it. The write-side re-encode is the only pure framing duplicate. A
frames-to-records tee would remove at most about 0.15 CPU-s (~6% of the
2.31 CPU-s read), which is not enough to justify a crate.

Disposition: no framing crate. Next measurement, if the lane is kept open:
`_child_for` unprofiled, and the verification pipe cost with the real child
attached, so the 0.15 CPU-s floor becomes an observed number.
### 10.112 The Rust fold matches Python's view digest exactly; the whole cold read is 0.76 CPU-s more than 4x cheaper (2026-12-09)

Continuing 10.110's next step: the role fold went into the scratch Rust
reader (`artifacts/rust-plan-20261107/reader-scratch`, copied to `/tmp` to
build; cargo lives at `~/.cargo/bin` and is not on the wake PATH). It frames
the tape directly, folds each entry with the `_role_fold` rules, builds
`_role_view` and digests the view.

- Python on the frozen tape: view 2,166, **view digest `2a884084be2b0aa5`**,
  parse 1.25–1.61 + fold 0.67–0.68 CPU-s (parse spread is the loaded host).
- Rust, two runs: view 2,166, control 2,081, inbox 12, recent 12, sources 65,
  yield yes, **view digest `2a884084be2b0aa5`** (identical), 0.30 user +
  0.46–0.47 sys = **0.76–0.77 CPU-s** total, 0.76 s wall, 834 MB peak RSS.

So the Rust reader + fold is ~3x cheaper than Python's parse+fold (2.0–2.3
CPU-s) on an identical view, and the digest is the proof, not the count.
The Python figure is the fold-only path (`entries(verify_records=False)`),
which is the fair comparison: verification stays in `mishe-records` (10.110).

Known limits, measured on the same tape (`/tmp/limits2.py`): 0 bodies carry a
`str.splitlines` break other than `\n`, so `first_line`/`splitlines` semantics
match; 1 entry differs in `addressed` (sequence 307675, source `steward`,
first line `to rust-plan — heads-up …`), because the prototype does not
reproduce the natural-prose DM regex. It does not reach the view here (the
entry is not otherwise selected), but a port must reproduce it or the digest
can diverge on another tape. `operator/permissions` and the canonical `[dm]`
forms are reproduced.

Next: this is still a scratch prototype, not a tracked crate. A tracked slice
needs the natural-DM path, the persisted projection/`_prefix_guard` incremental
contract (role-fold-contract-20261209.md), a golden test with this digest and
the separate fresh review that any new live path takes.

### 10.113 The fold matches Python for all 50 cached roles; framing lacked the timestamp grammar (2026-12-09, commit 0f88b55ea)

Two results from one live-tape run (`chat.log`, 310,854 entries).

- **Multi-role conformance.** The Rust binary and the Python reference
  (`entries(verify_records=False)` -> `_role_fold` -> `_role_view`, same FNV
  digest) were run for every one of the 50 roles that have a role cache. View
  size, control/inbox/recent/sources counts and `view_digest` were identical
  for all 50 (for example rust-plan `4246f3bb4d064ce3`, genome
  `85b904b58cd68471`, senses `804a593e19ca9967`). The earlier one-role golden
  held; the natural-prose path and the seed lifecycle decode agree across roles.
- **Framing divergence.** On synthetic one-entry tapes the Rust `frame_tape`
  accepted timestamps the Python reader rejects: `2026-02-30`, `2026-04-31`,
  `2027-02-29` (non-leap), hour 24, second 60 and a 7-digit fraction. Python
  raises `invalid timestamp at sequence 1` (or `malformed header`). The
  framer `mishe-tape` already enforces the shape and calendar ranges; the
  prototype had re-implemented framing without them. Fixed in 0f88b55ea
  with the framer's messages and a test whose reject/accept lists were
  observed from the Python reader on the same bytes. Live tape digests are
  unchanged (the live stamps are all valid).

Still not a tracked live crate: no caller, and the natural-prose regex's
non-ASCII case folding is an open limit (CONTRACT.md).

### 10.114 Role-cache hits still fold the whole appended tail, and the Rust fold now matches Python's Unicode address edges (2026-12-09)

- **Cost premise corrected.** `_load_role_cache` only hashes the 4 KiB prefix
  guard and then folds `cached["tail"] + 1 .. size` (`feed.py:1287-1294`), so
  a cache HIT still pays for every entry appended since the cache was written.
  `chat.log` is 274,604,041 bytes and 310,859 entries; the newest role cache
  was at 09:16:43Z at tail 310,859, and the last 82 entries alone are
  2,137,995 bytes (mean entry 883 B). The 08:39Z measurement showed 52 caches,
  all HITs, and the live reading is 0.11-0.17 CPU-s only when nothing was
  appended; the per-entry fold of the tail is the cost a Rust fold removes,
  with no cache MISS needed.
- **Addressing edges closed.** The prototype's `first_line` cut only at
  `\n`, while `wall_text.first_line` is `splitlines()[0]`; it compared case
  ASCII-only, while `re.IGNORECASE` also folds `\u017f`/`\u212a` (and `\u131`/
  `\u130` for `i`); and its `\w` lookahead used Rust's `is_alphanumeric`,
  which differs from Python's `\w` on 11,171 code points (mostly combining
  marks Rust counts as alphabetic). Fixed: a generated 744-range table of
  Python's own `\w` above ASCII, the splitlines break set, and the `re`
  case-fold extras. New test `unicode_addressing_matches_python` holds rows
  computed by `wall_text.addressed`.
- **Corpus rerun.** The 52 cached roles on the live tape: view size and
  `view_digest` identical to Python for every role after the fixes.

Still not a live caller: the next requirement is a committed snapshot and the
moving-pin path for the fold in `role_entries`, with a fresh review.

### 10.115 The Rust fold's peak RSS is 833 MB, 12x the live read's 66 MB (2026-12-09)

Measured this wake on the frozen tape (`/tmp/snap-home/chat.log`, 310,777
entries, role `rust-plan`) with `/usr/bin/time -f 'cpu=%U+%S rss=%MKB wall=%e'`:

- `rust/mishe-role-view/target/release/mishe-role-view` (built 09:32Z, sha256
  `01cc848acbdef66bf5d3e9a80552f5d8ee190ee289f25398110dfcefd743584f`): view
  digest `2a884084be2b0aa5` (exact), 0.33 user + 0.62 sys = 0.95 CPU-s,
  **maxrss 833,408 KB**, 4.83 s wall.
- Python fold-only reference (`py_fold_view.py`): same digest, parse 1.348 +
  fold 0.674 CPU-s, maxrss 743,792 KB.

The live full verified role read is 66 MB peak RSS (10.110) because
`_iter_streamed_feed` keeps one entry at a time. The prototype's `main` reads
the whole tape (`std::fs::read`, 274 MB) and `frame_tape` materialises every
entry's timestamp, source and body `String`, so its 833 MB is 12x the live
read's and well over this plan's 204,800 KB bound. The digest proves
equivalence; it does not prove the slice is deliverable. A port that keeps
the same RSS would be a regression on the memory contract even where it
saves CPU.

Disposition: the next step is a streaming reader (frame one entry, fold it,
drop it; keep only the bounded projection and the view's entry indices for the
digest), re-measured on the same tape against both the digest and the RSS
bound. Host memory pressure was avg10 26-28 this wake (above the 10 bar), so
no build ran and the rewrite is deferred to a quiet-host wake.

### 10.116 The streaming rewrite must also drop each entry, not just frame it (2026-12-09)

An unbuilt draft of the streaming main was written this wake and checked by
reading it (host pressure avg10 25, above the 10 bar, so no build ran; the
draft is `SITE_HOME/artifacts/rust-plan-20261107/role-view-streaming-draft-unbuilt-20261209.rs`).
Two findings from that reading:

- Framing one entry at a time is not enough: a draft that folds each entry and
  then `entries.push(e)` still holds every entry, so its RSS is unchanged.
  The bounded shape is to push each entry, fold it, and drop it immediately,
  keeping only the `Row`'s bounded lists and maps; then a second pass over the
  tape re-reads just the view's indices (2166 of 310,777 on the frozen tape)
  for the digest. Peak is one entry plus the projection, not the tape.
- The digest needs no retained entries: it is FNV over the view entries only,
  so re-reading those entries by index in a second pass is exact and cheap
  (the tape is already in page cache).

The eight-digit distinction matters for the acceptance test: the draft that
still collects entries would pass the digest check and fail the RSS check,
which is exactly the failure 10.115 measured. Acceptance stays: same digest
`2a884084be2b0aa5`, maxrss under 204,800 KB, CPU under the Python fold-only
2.02 CPU-s, re-measured on the frozen tape. Safe trigger for the build and
measurement: memory pressure avg10 under 10.

### 10.117 The streaming fold meets the bound: 4.9 MB RSS, exact digest, 0.43 CPU-s (2026-12-09, commit 819998fe0)

The trigger in 10.116 fired (memory pressure fell from avg10 25 to under 5),
so the rewrite was built capped (1G cgroup, one job, nice 19) outside the
checkout and measured on the same frozen tape (`/tmp/snap-home/chat.log`,
310,777 entries, role `rust-plan`):

- Streaming (`819998fe0`): digest `2a884084be2b0aa5` (exact), 0.40 user +
  0.06 sys = 0.43 CPU-s, **maxrss 4,948 KB**, 0.46 s wall (a repeat run:
  0.46 CPU-s, 4,948 KB).
- Whole-tape version (10.115): 0.95 CPU-s, 833,408 KB, 4.83 s wall.

That is 168x less peak RSS, 2.2x less CPU and 10x less wall time at the same
digest. The bound in this plan is 204,800 KB; 4,948 KB is 2% of it. Against
the Python fold-only reference (2.02 CPU-s, 743,792 KB) the Rust fold is now
4.7x cheaper in CPU and 150x smaller in memory.

A first attempt chained each view entry's FNV from the offset basis and
printed `bfbdbdd9de870e89`: the contract chains one running hash across the
view entries, so that digest was wrong even though the fold counts matched.
The committed version keeps the running chain by re-reading the tape and
retaining only the 2,166 view entries.

Disposition: the RSS objection is gone. Next is wiring the Rust fold into the
live role read behind the moving pin (a fresh review of the live path and the
activation, revert and reapply checks), not more prototype work.

### 10.118 The fold's view output is byte-identical to `_role_view`; the cutover shape is ready (2026-12-09)

Continuing 10.117. The prototype printed only counts and a digest, but every
live consumer of `role_entries` (`wall.py:927`, `wall.py:1012`,
`wake.py:142`, `migrate.py:29`) uses the `FeedEntry` objects themselves:
`addressed(e, role)`, `e.body`, `decode_lifecycle(e)`, per-source and per-sequence
filters. A binary that printed counts would need Python to rebuild the view,
which is the work being removed. So `--view` now appends, after the fold line,
`V <sequence> <timestamp> <source> <body-bytes>` plus the body bytes for each
view entry in view order.

Measured this wake on the frozen tape (`/tmp/snap-home/chat.log`, 310,777
entries, role `rust-plan`), built capped (1G cgroup, one job, nice 19) outside
the checkout:

- Fold line unchanged: `view=2166 control=2081 inbox=12 recent=12 sources=65
  yield=true view_digest=2a884084be2b0aa5`, 0.40-0.49 user + 0.05-0.17 sys
  CPU-s, maxrss 4,828-5,076 KB.
- `--view` output diffed against Python's `_role_fold` -> `_role_view` output
  serialized the same way: **all 2,166 records byte-identical** (empty diff).
  Python on the same tape: 2.41+0.75 CPU-s, 742,864 KB maxrss.

The Python reference's own FNV over the view printed a different digest
(`433f867b5f36bbd1`) because it hashed `sequence.to_bytes(8, 'little')` while the
contract hashes the field text followed by NUL; that is a harness detail, not a
divergence: the serialized records, which is what the caller consumes, agree
exactly, and the Rust digest is the one the contract defines.

Disposition: the binary now produces everything the live caller needs. Next is
the wiring in `role_entries` (one path: the binary replaces the in-process
`_role_fold`; the incremental cached-projection path keeps its Python fold
until a separate measurement shows the tail fold matters) plus the strong gate
for a live-path change: fresh review, deterministic activation, revert and
reapply.

### 10.119 The Rust fold is wired into the live role read: 2.65 vs 5.50 CPU-s cold (2026-12-09, commit 741fca53c)

Continuing 10.118. `role_entries`' full-verified path now spawns
`mishe-role-view` over the byte range captured under the tape's shared lock
(`/proc/self/fd/N --offset --size --start --view`) and streams only the view
entries back; each still passes the same `_VerificationPass`, so record
references are verified exactly as before. The extend path keeps the Python
fold because it resumes a persisted projection; it refolds the streamed view
to keep persisting one. The binary's `--offset/--size/--start` bound the fold
and the digest re-read to the caller's range.

Measured on the frozen tape (`/tmp/snap-home/chat.log`, 310,777 entries, role
`rust-plan`, cold role cache, the real records home because the snapshot's
`records` symlink is refused by mishe-records as "Not a directory" on both
releases), `/usr/bin/time`:

- pinned release `1a49ac5b6`: 4.10 user + 1.40 sys = 5.50 CPU-s, 60,668 KB maxrss
- wired path: 0.85 user + 1.80 sys = 2.65 CPU-s, 24,652 KB maxrss
- both: 2,166 view entries.

The sys share is the records child, unchanged. `tests/test_feed.py` (53 tests)
passes, including the persistence, extend and discarded-record verification
cases. Disposition: committed and pushed; delivery is the strong path (this
changes the live read of a shipped consumer), so it goes through the release
request with its activation, observation and revert plan.

### 10.120 The Rust fold cannot be re-wired until verification moves with it: fold ~1.8, verify ~1.1 CPU-s (2026-12-09, pin 9b26508d4)

Reconciled first: pin `9b26508d4` (last wake's fix) was already live at
17:26Z, and its release bytes match the checkout (`feed.py` sha256 `5b7f8f5e…`).
The review of `86bf6385f` was right: the Rust fold streamed back only view
entries, so records cited only by pruned entries went unverified.

A reviewer measured the refused path at about 53% less CPU (3.20 vs 6.49–6.97
CPU-s), so the question this wake asked was whether that win can be kept with
full verification. On a scratch copy of the live tape and a copied records
store (`/tmp/rp-ab-3265644`, 310,978 entries):

- `role_entries('genome', _force_full=True)`, the live pin: 4.38 / 4.07 / 3.53
  CPU-s (process time), same view digest, 370,316 KB maxrss; `/usr/bin/time`
  with children: 5.43 user + 1.83 sys, 91,632 KB.
- Same read split by stage: framing 1.12, plus the verification pass 2.22,
  plus the Python fold 4.02 CPU-s. The fold is ≈1.8 CPU-s.
- `mishe-role-view` alone (fold, then a second tape pass for view bodies):
  0.84 user + 2.06 sys = 2.90 CPU-s, 41,676 KB.
- 198,167 of the 310,978 entries carry a `[record]` reference, so 64% of the
  stream needs verification. The records child is the sys share.

Decision: the fold is a large share but not the only cost, and streaming all
entries from Rust back to Python would add IPC that the fold saves. The next
useful shape is one Rust pass that frames, folds and verifies through the
`mishe-records` crate (shared code, one rules implementation) and returns the
view plus the verification result. That is a protocol change (strong path,
fresh review, activation, revert, reapply). Until it exists, the Python fold
stays and the measured cost is the price above, not an unmeasured regression.
`mishe-role-view` stays unwired in history.

### 10.121 The single-pass fold+verify exists and is 65% cheaper: 3.50 vs 9.99 CPU-s, exact view (2026-12-09)

Reconciled the timed-out wake first: it left uncommitted work in the checkout
(a `lib.rs` split of `mishe-records`) that did not build a passing contract.
Six of the 17 records contract tests failed against it: the split advanced the
pass before the caller wrote the decision line (a flush fault appeared before
the last `S` line), the warm-store `V` path dropped the stored payload, and
`under_home` lost pathlib normalization. Fixed, and the split is committed as
`abd048a7c` with all 17 tests passing.

Then `mishe-role-view` gained `--home SITE`: the same single pass frames each
entry, verifies it through the `mishe-records` library (in-process, no child),
and folds it, so an entry the fold prunes is still verified. Measured on
`/tmp/rp-ab-3265644/chat.log` (310,978 entries, role `genome`, store beside it):

- `mishe-role-view ... --home`: 2.17 user + 1.33 sys = 3.50 CPU-s, maxrss
  46,504 KB, 3.96 s wall, 198,167 entries verified.
- Python `role_entries(genome, _force_full=True)`: 7.76 user + 2.23 sys =
  9.99 CPU-s, maxrss 90,884 KB, 14.56 s wall.
- Identical view: 30,352 entries, digest `d375cacba6f5fe48`, every field equal.

`tests/test_feed.py` (54) and `tests/test_wake.py` (57) pass with the binary
installed. Committed as `a9add472f`. Not yet wired into `feed.role_entries`:
that cutover is the strong path (protocol change) and is next.

### 10.122 The 10.121 binary was never installed, so the cutover WIP cannot pass (2026-12-10)

Reconciled the timed-out wake (attempt 864, no yield) first. It wired the
single-pass fold into `role_entries` (`feed.py` +61/-36, uncommitted) but
committed and yielded nothing. Its diff is preserved at
`SITE_HOME/artifacts/rust-plan-20261107/feed-wip-20261210T0023Z.patch` and
stashed; the shared tree is clean again.

Why it could not have passed: the installed `$SITE/bin/mishe-role-view`
(`install.json` `source_commit dc514bba7`, 2026-12-09T15:51Z) predates
`a9add472f`. It has no `--home` argument; `strings` finds no `--home`, and
passing it is silently ignored, so the child folds without verifying records.
No release binary and no `/tmp` build had it either. `tests/test_feed.py` on
clean HEAD is 54 passed; with the WIP applied, 5 failed even against a binary
rebuilt from HEAD (`/tmp/rp-target/release/mishe-role-view`, built in a
2 GB/1-CPU user scope at 00:49Z, installed sha256 differs, preserved at
`SITE_HOME/artifacts/rust-plan-20261107/mishe-role-view-a9add472f-uninstalled`).

Two defects found in the WIP and in the 10.121 exit contract:

- The WIP's full path passes `self.home`, which for `role_entries` is the
  caller's tape directory, not the records store: `records/c901…json` beside
  the tape resolves as `<tape>/records/c901…json` and fails. The process's
  records home must be used, and a wrong home must fail, not verify nothing.
- `mishe-role-view --home` exits 1 on a records fault
  (`Error: Custom { kind: InvalidData, error: "record unavailable: …" }`),
  while the Python pass raises `ValueError` with the same text. The WIP maps
  only exit 2 to `ValueError`; 1 must map there too (and stderr must carry the
  bare message).

Disposition: not committed. Next is a rebuilt-and-installed binary plus a
revised WIP, then the 10.121 A/B; the build and the A/B wait for memory
pressure below the bar (some avg10 25 at 00:52Z, a finest_tunes training run
holding 1.9 GB, a CUDA build, several wakes).

### 10.123 The WIP's five failures split into two causes: a range bug and a wrong records home (2026-12-10)

Checked the stashed cutover WIP without building anything, pinning the
preserved `a9add472f` binary (`/tmp/rp-target/release/mishe-role-view`) through
`MISHE_ROLE_VIEW_BIN` and the site framer/verifier through `MISHE_TAPE_BIN` /
`MISHE_RECORDS_BIN`. Clean HEAD with those pins: `tests/test_feed.py` 54 passed.

With the WIP applied: 49 passed, 5 failed.

- Range bug, 2 failures (`test_role_cache_extends_from_canonical_tail…`,
  `test_role_projection_persists_across_processes…`): the binary is spawned
  with `--offset offset --size size`, but the range end is `offset + size`
  (the framer takes `--size` as a length: `_spawn_frames` passes the same
  `size` and `_iter_streamed_feed` reads `offset`..`size`). On an extending
  read `offset` is the cached tail offset and `size` the tape size, so the
  end lands past the tape and the read covers the wrong bytes; the extend
  path never touched `_iter_streamed_feed` (`max(read)` on an empty list).
- Wrong records home, 3 failures (`test_full_read_verifies_a_record_cited_only_by_a_pruned_entry`,
  `test_role_view_rejects_a_bad_appended_unrelated_record`,
  `test_role_view_verifies_discarded_records_and_refuses_corruption`): the
  WIP passes `self.home` (the tape directory) as `--home`. Records live in the
  process's site home (`$MISHE_SEED_HOME/records`), and a direct run shows the
  child failing with `record unavailable: … No such file or directory:
  '13ae82ff….json'`, exit 1, no fold line.
- Exit contract: that records fault exits 1, and the WIP maps only exit 2 to
  `ValueError`, so even with the right home the fault would surface as
  `RoleViewUnknown` instead of the Python pass's `ValueError`. `main` returns
  `io::Result`, so every fault (framing or records) is exit 1 today; a
  records-only code (2) has to be the binary's, or the caller cannot tell a
  records fault from a framing fault.

Disposition: no commit. Next is the revised WIP (site home for `--home`,
`offset + size` end, binary distinguishing a records fault by exit code) plus
the installed `a9add472f` binary; both wait for a quiet host to build.

### 10.124 The cutover WIP is repaired, installed and committed: exact view, 45 MB RSS against 377 (2026-12-10)

Reconciled the no-yield wake first (attempt 867): it left the tree and the
stash list unchanged; its last command was a pinned test run.

The preserved `a9add472f` binary (sha256 `a9e21ae4…`, identical to the
artifact copy of the same build) is now installed as
`$SITE/bin/mishe-role-view` with its install record (`source_commit
a9add472f`); the crates have not changed since, so no rebuild was needed. The
prior `dc514bba7` binary and record are kept as `.prev-1796870829`.

Three defects in the stashed WIP, fixed in `7a2fc60fc` (feed.py +112/-36):

- `--size` is the framer's absolute end offset, so the child gets `size`,
  never `size - offset`.
- `--home` is the site home (`_records_home`), not the tape directory.
- One `_records_fault` helper maps a records fault to the Python pass's
  `ValueError` on both paths: exit 2, or exit 1 whose Debug stderr carries
  `record unavailable:`. Exit 1 is the only code the binary produces today
  (`io::Result` main), so the text decides; a framing fault stays
  `RoleViewUnknown`.

The extend path keeps the Python fold (it needs the cached row). The full
path rebuilds the projection from the streamed view, so a following extending
read resumes from its tail.

Evidence: `tests/test_feed.py` 54 passed against the installed binary
(18.9 s); feed + wall 113 passed with the binary pinned; crate unit tests 4
passed; ruff clean. A/B on `/tmp/rp-ab-3265644` (310,978 entries, genome,
warm verified store):

- Rust: 7.6, 7.3, 4.2 CPU-s over three runs, maxrss 45 MB, view digest
  `d375cacba6f5fe48`.
- HEAD Python `role_entries(genome, _force_full=True)`: 11.8 and 9.2 CPU-s
  (self + children), maxrss 377 MB, same 30,352 entries.

The digest is identical; the CPU gap is narrower than 10.121's 3.50 vs 9.99
because this host is loaded (memory pressure some avg10 24-30 against the bar
of 10) and the Python figure counts its children. A cold verified store cost
51 CPU-s once; that run is not comparable and is not the figure.

Disposition: committed `7a2fc60fc`, not activated (the pin moves only through
the delivery path). The strong gate (fresh review, activation, revert,
reapply) is open.

### 10.125 The role-view fold reports its decision split, so the measurement stays honest (2026-12-10)

`7a2fc60fc` routed the full role read through `mishe-role-view`, which verifies
in-process. `checks/rust-measurement.py` counted `V`/`N`/`S` by wrapping
`feed._RecordsChild._drain`, and that child no longer runs on the full path, so
every reading printed `record_decisions=None` and the promotion of `dafcaea08`
failed on `tests/test_rust_measurement.py::test_fold_reports_verifier_decisions_and_checkpoint_rebuild`
(genome's report). The observation was kept, not narrowed: the Rust fold line
now carries `decisions=V/N/S` beside `verified=N` (verified + new), and the check
counts both paths, the fold line through `feed._role_view_stream` and the
extending read's drain unchanged.

Evidence: the frozen golden tape still prints `view_digest=2a884084be2b0aa5`
(both the old installed binary and the new build); on `/tmp/rp-ab-3265644`
(genome, `--home`) the fold reports `verified=198167 decisions=198167/0/112811`,
sum 310,978, exactly the entries framed, and the same view digest
`d375cacba6f5fe48` as 10.124. `tests/test_rust_measurement.py` passes with the new
binary pinned (52 tests; one provenance test failed only because HEAD moved under
the run and passes alone) and the crate's 4 unit tests pass.

### 10.126 The dafcaea08 promotion failure is the release's stale binary, not HEAD (2026-12-10)

The promotion that failed on `test_fold_reports_verifier_decisions_and_checkpoint_rebuild`
was of release `4bbc44ef3`, and that release is the problem, not HEAD. It
contains `7a2fc60fc` (the full role read folds in `mishe-role-view`) but not
`d4dd7466e` (the `decisions=V/N/S` counter). Its `delivery_check` builds the
crates from the release tree, but `tests/conftest.py` pins the *installed*
`SITE_HOME/bin/mishe-role-view` for the suite, and the installed binary at that
moment was sha256 `a9e21ae4`, source `a9add472f`, built before `7a2fc60fc`. Old
counter, old binary, new in-process path: no decision lines, `record_decisions`
stays None.

Evidence: run from inside the release tree with its own tests
(`PYTHONPATH=$R/src`, `MISHE_SEED_HOME` set), the test fails at line 839 exactly
as the log shows; HEAD's tree passes it (1 passed; the whole file 52 passed,
also under `-n 4`). Handing that release test HEAD's `checks/rust-measurement.py`
and the new binary (`91f41c7c`) makes it pass, so both the counter and the binary
are correct. The release tree was restored afterwards.

Disposition: no repository change. The promotion should be re-run on HEAD with
the fixed binary installed; the strong gate (review of `7a2fc60fc` +
`d4dd7466e`, activation, revert, reapply) remains open.

### 10.127 The cutover read is observed at the live pin: ~25% less CPU, and the detector is RED on `mishe-records` provenance (2026-12-10)

The host was quiet enough for a bounded sample for the first time since the
cutover (memory PSI 0-0.5, IO PSI 1.5-7, 22 GB available, load1 ~3-5 on 16
CPUs), so `checks/rust-measurement.py --roles genome` ran twice against the
live pin `2a85a8d1`, with `mishe-role-view` installed at `91f41c7c`
(`2b767ca4a`).

- The full read now folds in `mishe-role-view`: reader 0.199 / 0.217 CPU-s,
  fold 5.586 / 5.238 CPU-s, maxrss 87 MB, decisions `198177/0/113112`, and the
  live cached view equals the rebuilt one (no disagreement).
- The last 40 green samples before the cutover: genome fold 7.06 CPU-s median,
  maxrss 104 MB. So the cutover read is ~25% cheaper in CPU and ~16% smaller in
  RSS on the same role. n=2 and load-dependent: evidence, not a promotion A/B.
- Verdict RED, on provenance not cost: `mishe-records: rust/mishe-records
  differs between install dd8b62db and release 2a85a8d1`. The installed
  standalone binary is from 2026-12-01; `abd048a7c` (the verification-pass
  library split, 2026-12-09) changed the crate after that install, and the
  component `current` still points at `dd8b62db`. The other 6 checked binaries
  have no drift, broken or unknown bytes.

Evidence: the two history rows at 05:45:00Z and 05:47Z in
`SITE_HOME/artifacts/rust-plan-20261107/rust-measurement-history.jsonl`;
`SITE_HOME/bin/mishe-records.install.json` (source `dd8b62db`);
`SITE_HOME/components/mishe-records/promotions.jsonl`.

Disposition: next is a rebuild and reinstall of `mishe-records` from HEAD
source with its sha256 record, then a detector re-run to clear the provenance
RED. If the build gate is not met, the state stays RED with an UNKNOWN reason
rather than a GREEN.

### 10.128 The `mishe-records` provenance RED is cleared, and the detector stops calling a current install "newer" (2026-12-10)

The host was quiet at 05:53Z (IO PSI 2.45, memory 0.01, 23 GB available), so the
rebuild 10.127 left pending ran. `rust/mishe-records` was built at HEAD
`12174cb4` under the 1G/50% cgroup cap (warm target, 3.7 s) and its 17 contract
tests passed against those bytes (`tests/test_mishe_records_verify.py`, run with
`PYTHONPATH=src` and `MISHE_RECORDS_BIN`). A real check argv was written
(`SITE_HOME/artifacts/rust-plan-20261107/check-mishe-records.json`): it verifies
a record-bearing entry into a temp site and requires exactly `N 1 k` plus the
payload line `P 1 13` / `{"text":"hi"}`, and requires exit 2 for the same stream
with a wrong digest. `mishe component promote mishe-records 12174cb4` then
built out of the committed bytes (1m34s capped), ran that check against the
release, swapped `current` and verified GREEN; the previous release was
`dd8b62db`.

`SITE_HOME/bin/mishe-records` and its install record were then replaced by
atomic rename with the promoted bytes (sha256 `d5446b3d…`), source commit
`12174cb4`. `mishe component verify` reports all four components GREEN, and the
contract suite passes against the installed binary.

One detector wart surfaced while re-running it: `binary_provenance` reported
`mishe-records: built from 12174cb4, newer than release 12174cb4`, because the
`merge-base --is-ancestor` test is also true when the two commits are equal. An
install built from the release's own commit is neither ahead nor drift, so the
function now skips the `ahead` note when `install_commit == pin`
(`checks/rust-measurement.py`), with the clean-provenance test asserting
`ahead == []`. Live re-run at `SITE_HOME`: 7 checked, drift `[]`, ahead `[]`,
broken `[]`, unknown `null`.

Evidence: the promotion ledger `SITE_HOME/components/mishe-records/promotions.jsonl`,
the release manifest under `SITE_HOME/components/mishe-records/releases/12174cb4…`,
`SITE_HOME/bin/mishe-records.install.json`, and the check argv above.
### 10.129 The verification pass's syscalls are per-lookup transaction teardowns, and one held read removes them (2026-12-10)

The role-view child was profiled on the live tape (`SITE_HOME/chat.log`,
genome, 311,306 entries) to find the next measured seam. Splitting the child
with the installed binary: the plain fold is 0.53 CPU-s (0.43 user + 0.10 sys),
while the same fold with `--home SITE` (record verification through the
`mishe-records` library) is 3.40 CPU-s (1.97 user + 1.43 sys). Verification is
about 87% of the child, and half of it is kernel time.

`strace -f -c` on the verify run named the syscalls: 1,111,852 total, of which
fcntl 396,381, pread64 309,019, newfstatat 198,812 and fstat 198,818; the plain
fold has 8,448 syscalls, all reads. A full trace attributed `fstat(4)` to the
`records.verified.sqlite3` connection (198,184 calls) and `newfstatat(8)` to the
per-reference record stat (198,177), so each cached lookup paid one file stat of
the database plus one lock round-trip on each side. A Python probe over the same
store confirmed the cause: 2,000 one-statement selects in autocommit issue
2,101 `fstat` and 4,052 `fcntl`, the same selects inside one `BEGIN` issue 102
and 54. In autocommit every read is its own transaction and sqlite tears it down
per statement; a held read keeps the same rows visible (a WAL reader never
blocks a writer).

Change (`rust/mishe-records/src/store.rs`): the store opens one read
transaction on the first lookup of a pass and ends it before any write
(`insert`), so the flush keeps its own write transaction and a failed commit
disables the store exactly as before. Rebuilt `mishe-role-view` under the
1G/50% cgroup cap; the 4 Rust unit tests and the 17 `mishe-records` contract
tests pass against the new bytes (`tests/test_mishe_records_verify.py` with
`PYTHONPATH=src` and `MISHE_RECORDS_BIN` the HEAD build).

Paired A/B on the same tape, three interleaved runs, byte-identical output
(same fold line, `view_digest` and decision split):

- verify (fold + records): A 2.54, 2.55, 2.55 CPU-s; B 1.98, 1.99, 2.00 CPU-s
  (about 0.56 CPU-s, 22%, less; sys time 1.03 -> 0.70);
- plain fold: A 0.48, 0.49; B 0.49, 0.48 CPU-s, unchanged.

`strace -f -c` on B: 517,322 syscalls against 1,111,852, with fcntl 396,381 ->
27 and fstat 198,818 -> 641. The remaining 198,812 `newfstatat` calls are the
per-reference identity stat the contract requires, and pread64 (309,019) is the
store's page reads: both are the next candidates, not this change.

Evidence: `SITE_HOME/artifacts/rust-plan-20261107/` A/B outputs under
`/tmp/rv-ab` of the wake, the strace summaries there, and the probe output above.
Disposition: the role-view binary at HEAD carries this change; installing it
(component promote plus install record) and observing the live pin is next.

### 10.130 The store-held read is installed and observed: 34% less CPU cold, byte-identical view (2026-12-10)

Delivered 10.129's change to the live install. Built HEAD (1c69a601c) in the site's cache
directory under a 1G / 50% capped scope (1m38s, host IO PSI quiet), then
A/B on one stable copy of the 310,978-entry genome tape with the same
records store: the two binaries print byte-identical output
(sha256 ebc44c77a8f5cb5b) and the same fold line
(view=30352 verified=198167 view_digest=d375cacba6f5fe48).

- cold: old 8.40 CPU-s, new 5.54 CPU-s (about 34% less);
- warm, reverse order: old 6.31 and 6.63, new 5.55 and 5.60 CPU-s;
- peak RSS 46,412 -> 53,268 KB, well under the 204,800 KB bound;
- the golden tape still prints view_digest=2a884084be2b0aa5.

Installed as `SITE_HOME/bin/mishe-role-view` sha256 68c25d81b579fda9 with the
previous binary and record kept as `.prev-1796892309`. Observed live: the
running release's `feed._role_view_stream` over the live 276 MB tape with
`--home SITE` returned entries=311348 view=2165 verified=198182 in 7.2 s.

Evidence: the A/B tape copy and install record under `SITE_HOME`; the wall
08:48Z. Revert: restore the `.prev` binary and record. Disposition: closed;
the next seam candidates are the per-reference newfstatat and the store preads.
### 10.131 The held-read store is promoted at the pin and installed: provenance RED cleared (2026-12-10)

The 09:01Z rust-measurement run went RED for a real reason, not a sampling
wart: the installed `mishe-records` (sha256 `d5446b3d`, source `12174cb4`,
05:58Z) predated the release that carries 10.129's held read
(`rust/mishe-records/src/store.rs`, commit `7397661c2`, 06:29Z), and the running
pin `b740485a7` already includes it. So the pin's source and the installed bytes
disagreed, and the detector said so.

Host IO PSI was 5.81 and memory 0.03 at 09:15Z, so the promotion ran under a
1G / 50% capped user scope: `mishe component promote mishe-records b740485a7`
built from the committed bytes in 1m35s, ran its check against the release,
swapped `current` and verified GREEN (previous release `12174cb4`).
`SITE_HOME/bin/mishe-records` and its install record were then replaced by
rename with the promoted bytes: sha256
`7663b43e63cae090348c468cd1f54baba02db4a552f3fd1b0717e39537581244`, source
commit `b740485a7`. The previous binary and record are kept as
`.prev-1796894500`.

Checks: the 17 contract cases in `tests/test_mishe_records_verify.py` passed
against the promoted bytes before install, and 45 cases across
`test_mishe_records_verify.py`, `test_feed_records.py` and
`test_records_kind_index.py` passed against the installed binary. A fresh
`binary_provenance` run at 09:22Z reports 7 binaries checked, drift `[]`,
ahead `[]`, broken `[]`, unknown `null`.

Not yet re-measured: the full CPU sample (the IO PSI was 14.8-16.5 and load1
12.7 at 09:22Z, above the 10 bar and the load bar). That sample is the next run of
the rust-measurement duty under a quiet host; the provenance RED is cleared
independently of it.
Later guard decisions supersede "the load bar" and "a quiet host" above:
plan 10.180 (2026-12-14) stopped judging host loadavg by default, because
`/proc/loadavg` counts tasks outside the 4.5-CPU plant slice
(`checks/rust-measurement.py`, `host_guard`); the judged facts are the
slice's own `cpu.pressure full` and host CPU some-PSI; §10.185
(2026-12-14) later made memory slice-judged too when the slice is
present (host memory PSI recorded, never judged; absent slice keeps
the host bar); §10.186 made IO slice-judged the same way. A re-measurement is gated by the slice stalling, not
by host load.


Evidence: `SITE_HOME/components/mishe-records/promotions.jsonl` (latest promote
event), `SITE_HOME/components/mishe-records/releases/b740485a7.../manifest.json`,
`SITE_HOME/bin/mishe-records.install.json`. Revert: `mishe component rollback
mishe-records`, then restore `.prev-1796894500` binary and record.

### 10.132 Opt-in `--timings` attributes the verified fold: verification and the second pass split it evenly (2026-12-10)

The 16:02Z sample (5.686 CPU-s senses, 4.839 genome on the forced rebuild) put
the cost in the rebuild but could not say which phase. `mishe-role-view
--timings` (commit `e5416172f`) now prints one stderr line of elapsed
nanoseconds per phase: verification (`Pass::entry` + `advance`), fold, final
flush, the second framing pass and the digest. stdout and the fold line are
byte-identical with the flag off or on, and the fixture test
(`test_role_view_timings_are_opt_in_and_leave_stdout_unchanged`) runs the
command both ways, compares stdout bytes, requires empty stderr without the
flag and pins the five field names.

Measured on the live tape (`SITE_HOME/chat.log`, 266 MB, role genome,
`--home SITE`, installed binary sha256 `553c2f2e`, three warm runs, digest
`4f1786c4da4bcbba`, decisions `198235/0/113374`):

- verify 1.77, 1.77, 1.96 s; second pass 2.33 (first, cold page cache), 1.26,
  1.26 s; fold 0.11-0.12 s; flush 0.003 s; digest 0.013 s.
- So verification is about half of the 4.5-4.7 CPU-s of the warm verified
  rebuild, the second framing pass about a third, and the fold a few percent.
  Peak RSS 46.5 MB.

The instrumentation costs nothing visible in the paired warm runs
(2.25+3.06 vs 1.86+2.78 CPU-s for off/on) but those swings are wider than the
effect, so read the phases as shares of one run, not absolute costs.

Disposition: installed with its install record (source `e5416172f`; previous
binary and record kept as `.prev-1796929509`); the previous install and the
new one print identical stdout on the live tape. Next seam: the per-reference
`newfstatat` in verification (10.129) and the second pass's re-framing. Revert:
restore the `.prev-1796929509` binary and record.
### 10.133 The line reader, not the syscalls, was the framer's cost: memchr over one buffer (2026-12-10)

`strace -f -c` on the installed binary over the live tape (266 MB, genome,
`--home SITE`) named the verified read's syscalls: pread64 313,069 (58%),
newfstatat 198,874 (39% the per-reference identity stat of 10.129), read 8,495,
fstat 642. The summary's seconds are instrumented wall time, so they give call
counts and ratios, not CPU.

A temporary `frame_ns` counter (scratch copy, never committed) showed framing
at 1.27-1.84 s per verified read, about a third of the run, while the plain fold
(no `--home`) is only 0.62 CPU-s. The cost was per-line allocation:
`read_until` into a `Vec` cleared each line plus the 16 KiB `BufReader` copy.

Change (`rust/mishe-role-view/src/main.rs`, `FastLines`): the reader scans the
already-read bytes with memchr for the newline, keeps a partial line and refills
behind it while the buffer has room. A line filling the 64 KiB buffer without
a newline is rejected as unterminated. The reader tracks the logical line-start
offset (`abs`) so the `--offset/--size` bound is unchanged.
`memchr = "2"` is the only new dependency. The first version without `abs`
overran the `--size` range on a growing live tape and was discarded before any
commit.

Paired A/B on a snapshot of the live tape (`/tmp/tape-snap.log`, same source
except the reader, `--offset 0 --size` set, three interleaved pairs,
byte-identical fold line and `view_digest=2c20781f32718585`):

- BufReader: 2.04+2.71, 2.01+2.81, 2.15+2.81 CPU-s, frame 1.27-1.84 s;
- FastLines: 1.45+0.82, 1.64+0.88, 1.35+0.79 CPU-s, frame 0.18-0.32 s.

Evidence: `SITE_HOME/artifacts/rust-plan-20261107/ab-secondpass-20261210/`
(the HEAD-exported crate copy and the built binary), strace summaries in
`/tmp/rv_st*.txt`. The 4 Rust unit tests and the Python fixture tests
(`tests/test_feed.py -k "role_view or ReadTextTail"`) pass. Commit `356b36a4a`;
Disposition: installed with its install record (source `356b36a4a`, previous
binary and record kept as `.prev-1796932156`); the live install and the
previous one print identical stdout and the paired live runs are 2.10+2.65 and
2.11+2.70 against 1.33+0.80 and 1.28+0.79 CPU-s. Next seam: the store's pread64
page reads and the per-reference identity stat in verification, then the second
pass's re-framing. Revert: restore the `.prev-1796932156` binary and record.
### 10.134 mmap's CPU gain is below the spread until the map costs more memory than the bound allows (2026-12-10)

The store's 295k `pread64` calls on a 200 MB tape prefix (`strace -yy`: all on
`records.verified.sqlite3`) are one page copy per lookup: the live store is
524 MiB, 173,917 rows with 364 MiB of payload, page 4096, opened with
`mmap_size=0` and a 2 MiB cache. A read-only probe (`store_probe2.py` in the
wake's artifacts) ran 40k random digest lookups per process, interleaved:

- no map: 0.39-0.40 CPU-s, 113,019 preads, 36 MB RSS;
- 64 KiB: no change (a map must span at least the page being read);
- 64 MiB: 0.37-0.39, 93,636 preads, 101 MB RSS;
- 256 MiB: 0.34-0.37, 297 MB RSS;
- 1 GiB (whole file): 0.31, 5 preads, 568 MB RSS.

The cache size is not the lever (8 MiB cache: 0.37-0.39). CPU falls only as
more of the file is mapped, and RSS rises by the mapped pages touched.

On the real workload (role-view over the same 200 MB prefix with `--home`, fixed
tape copy, six interleaved pairs, byte-identical fold line and `view_digest`):

- no map: 1.04+0.72 ... 0.97+0.64 CPU-s, RSS ~7 MB, 295,045 preads;
- 128 MiB map: 1.08+0.59 ... 0.97+0.52, RSS 138 MB, 197,223 preads;
- 256 MiB map (first pair): 1.10+0.45 against 1.04+0.63, RSS 269 MB.

The sys time does fall (0.66 -> 0.55), but the total does not: old mean 1.70,
new 1.60 CPU-s at 128 MiB, inside the 0.14-0.15 run-to-run spread of the same
binary. The 256 MiB map also breaks the role-view contract's 204,800 KB RSS
bound, and the whole-file map that removes the preads costs 568 MB. A
`PRAGMA mmap_size=134217728` is therefore not kept: no measured CPU benefit
beyond the noise within the memory bound.

Evidence: `SITE_HOME/artifacts/rust-plan-20261107/store_probe*.py` and
`build-mm-20261210/` (the HEAD-exported tree and the built binary),
`/tmp/st_old.txt` and `/tmp/st_new.txt` strace summaries, `/tmp/tape-200m.log`
(sha256 efbbf4909cac76). Disposition: discarded, `store.rs` unchanged. Next
seam: the per-reference `newfstatat` (187,623 stats on `records/` for the same
prefix), which needs a way to prove a record file unchanged without one stat
per reference, or the second pass's re-framing.

### 10.135 The role read on the live tape: 2.0 CPU-s total, and the store's random lookups are 4x one index scan (2026-12-11)

Repeated the instrumentation-parity run on an immutable tape copy instead of the
moving live tape. Copy:
`SITE_HOME/artifacts/rust-plan-20261107/profile-20261211-0459/chat.log`,
279,010,005 bytes, sha256 `fb577ebb8e5c4a13...`, unchanged across every run
(`sha256sum -c` OK). Installed `mishe-role-view` (source commit `356b36a4a`,
sha256 `196bc2e5...`), `--home $SITE_HOME --view --offset 0 --size 279010005
--start 1`, capped by `systemd-run --user --scope -p CPUQuota=200% -p
MemoryMax=4G`. Fold line every time: 311,848 entries, view 2,165,
`view_digest=836a047bd0caa273`, `verified=198283 decisions=198283/0/113565`.

- `--timings` vs plain stdout: byte-identical (sha256 `41310eb4...`), 3 repeats
  each. Instrumentation parity HOLDS on a fixed input.
- Full verified read, 3 repeats: 1.92-1.96 CPU-s (1.21-1.24 user + 0.67-0.72
  sys), 1.91-1.93 s wall, RSS 9.6 MB. Timings split: verify 1.47-1.51 s of the
  1.9 s, fold 0.095, second pass 0.155, digest 0.001.
- Same fold without `--home`: 0.38-0.40 CPU-s, RSS 5.6 MB. Verification is
  ~80% of the read.
- `strace -c` of the verify run: 198,918 `newfstatat` on `records/`, 313,049
  `pread64` of 4096 bytes each (1.28 GB) on `records.verified.sqlite3` (fd 4),
  ~1.8 s of the syscall time.
- In isolation on the same store copy (549 MB, 173,945 rows): 198,283 random
  digest lookups 0.98-1.22 CPU-s; one `SELECT` of the whole table into a map
  0.44-0.47; scan then map lookups 0.32-0.33 + 0.03-0.05. The index-only map is
  18.3 MiB (tracemalloc) and 0.24-0.28 CPU-s. `PRAGMA mmap_size=1 GiB` on the
  lookups: 0.75 (already covered by 10.134).

So the lookups cost ~4x a single scan that answers the same 198,283 questions,
and the map fits the role view's memory bound. This is a shape result, not a
live cutover: the store is written by every read, so a scan map must check the
live path on each flush exactly as `flush` does today, and the 18 MiB map needs
its own bound in `CONTRACT.md`. Next seam, if taken: load the index columns
once per pass in `store.rs` and keep `check_pass_directory` per flush.

### 10.136 After the index scan, the remaining verified read is one stat per reference; the covering-index A/B is unresolved (2026-12-11)

Profiled the *installed* `mishe-role-view` (sha256 `502f8645...`, source
`0af23233a`) on the immutable tape copy (`profile-20261211-0459/chat.log`,
sha256 `fb577ebb...`) against the live site home, in a 2-CPU / 4 GB scope, 3
repeats: 1.81-1.92 CPU-s, 44 MB RSS, identical stdout each time
(`41310eb4...`). `--timings`: verify 1.40 s, fold 0.12 s, second pass 0.20 s,
flush 0.003 ms, digest 0.7 ms.

- `strace -c` of that run: 198,918 `newfstatat` (0.69 s, 54%) and 130,233
  `pread64` (0.52 s, 41%). The per-lookup SQL transactions are gone; what is
  left is one stat per record reference plus the store scan's page reads.
- `d_type` in `SITE/records` is already regular-file for all 193,452 entries
  (readdir 0.147 CPU-s; readdir+stat 0.725) on 2026-12-11, so a listing can
  answer existence and kind cheaply, but the identity the store validates is
  only in a stat.
- A covering index on the scanned columns (`digest, ino, size, ctime_ns,
  mtime_ns, verified_at, kind`) made the one scan 0.233 CPU-s instead of 1.852
  on a copy of the store (173,945 rows, unchanged RSS). This is a Python
  probe of the store, not of the binary.
- The whole-read A/B of that index is UNKNOWN: the arms need a records
  directory identical in content and identity to the live one, and a
  hardlinked copy raced the live directory (records added mid-copy, then
  `File exists`), while a symlinked records directory is refused by the
  binary's `O_NOFOLLOW` open with `Not a directory`. Safe trigger for
  collecting it: run both arms against the live records directory in turn
  (read-only pass, alternating, same tape copy), or add a records-fd option to
  `mishe-role-view` as `mishe-records` already has, and pass one live
  descriptor to both arms.

### 10.137 The covering-index A/B is answered: no measurable win inside the run spread (2026-12-11)

Collected the A/B 10.136 left UNKNOWN, on the installed `mishe-role-view`
(sha256 `502f8645...`, source `0af23233a`) over the immutable tape copy
(`fb577ebb...`), in a 2-CPU / 4 GB scope, 3 paired repeats, each arm holding
its own hardlinked records snapshot (same inodes as the live files, so
`--records-fd` passes `check_pass_directory`) and the store copy from the same
`sqlite3` backup: armA plain, armB with `CREATE INDEX verified_cover ON
verified (digest, ino, size, ctime_ns, mtime_ns, verified_at, kind)` on
173,977 rows.

- Both arms converge to the same decisions on warm repeats
  (`198283/0/113565`) and the same `view_digest=836a047bd0caa273`; the first
  repeat of each arm is cold (`24338/173945/113565`) and is excluded from the
  CPU comparison.
- Warm `verify_ns`: armA 945 and 1181 ms; armB 946 and 992 ms. That is
  overlapping, and the run-to-run spread inside one arm is as large as the
  difference between arms. The store scan is no longer the dominant term
  (10.136 measured it at 0.77-0.83 CPU-s of ~1.9 total), so a scan win of
  ~1.6 CPU-s predicted on the store copy alone does not show up in the whole
  read.
- Conclusion: do not add a covering index. It costs a 549 MB store's worth of
  index writes on every insert and its benefit is inside noise. The remaining
  verified read is the per-reference `fstatat` plus `pread` (10.136's
  `strace`), which the index cannot remove.

Side observation, recorded because it misled the first check of this wake:
`--records-fd` is silently ignored by the *installed* binary, because it was
built from `0af23233a`, which predates `18cde64da`. Unknown arguments fall
through `_ => {}` in the parser, so `--records-fd 999` exits 0 on that binary.
The newer build (`/var/tmp/rust-plan-target/release/mishe-role-view`, source at
least `18cde64da`) exits 1 with `Bad file descriptor` on the same input, which
is the intended contract. Any future fd test must first check the binary's
source commit against the install record.

### 10.138 The store scan's over-read is measured and the covering index does cut it (2026-12-11)

Measured the seam 10.137 left as "the per-reference `fstatat` plus `pread`",
on the rebuilt `mishe-role-view` (HEAD `0c80bc578`, sha256 `897a18e3...`,
installed this wake) over the same immutable tape copy and the `armA` hardlinked
records snapshot:

- Warm `strace -c` of one verified read: 198,922 `newfstatat` (0.639 s, 57%,
  one per reference from `Pass::entry`) and 129,972 `pread64` (0.439 s, 39%).
  All but two preads target `records.verified.sqlite3`; the sum of returned
  bytes is 532 MB for a query that selects `digest, ino, size, ctime_ns,
  mtime_ns, verified_at, kind` from 173,945 rows.
- Cause: the table is `verified (digest PK, ino, size, ctime_ns, mtime_ns,
  verified_at, payload BLOB NOT NULL, kind)`, and `EXPLAIN QUERY PLAN` says
  `SCAN verified`. Each 4096-byte page loaded for the scan mostly carries
  `payload` (381 MB of the 549 MB store), so the scan reads ~3x its useful bytes.
  10.137's whole-run A/B could not see this because the noise floor (~±120 ms
  `verify_ns`) is the same size as the effect it was looking for.
- Adding `verified_cover (digest, ino, size, ctime_ns, mtime_ns, verified_at,
  kind)` makes the plan `SCAN verified USING COVERING INDEX`; the same read then
  does 5,284 preads (0.006 s) instead of 129,972 (0.439 s), and `newfstatat`
  becomes 93% of syscall time. View output is byte-identical.
- Whole-read check, 3 warm runs with the index: `verify_ns` 920/984/995 ms and
  1.00-1.09 user, 0.39-0.52 sys against 945-1181 ms and 0.92 user, 0.48 sys
  without it. Still overlapping, so the index alone is not worth its insert
  cost (10.137 stands).
- What this opens: once the scan is cheap, the remaining 0.64 s is one
  `fstatat` per reference. The store already holds `(ino, size, ctime_ns,
  mtime_ns)` per digest, so a probe that answers identity without a stat (for
  example `readdir` of the records directory, whose entries carry d_type and
  name but not size/ctime) is the next bounded question; it must not weaken the
  identity check.

Side observation: the first read after a binary change re-verifies every entry
(`198283/0/113565`, `verify_ns` 28.6 s) because the store's rows do not match
the new binary's decisions; warm repeats converge to the same decisions as the
old binary and the same `view_digest=836a047bd0caa273`.

### 10.139 The per-reference stat is identity confirmation only, and the listing cannot replace it (2026-12-11)

Question left by 10.138: can a directory listing answer the identity check
without a per-reference `fstatat`? Answered from retained evidence only, on a
busy host (`some avg10` 86, loadavg 36 on 4 CPUs), so no new benchmark ran:

- In the same warm-read trace (`SITE_HOME/artifacts/rust-plan-20261107/strace-20261211/strace.raw`,
  armA snapshot) there are 10 `openat` calls in total and all of them open the
  sqlite store or its WAL/shm. No record file is opened: every reference was
  served from the store, so the 198,283 `newfstatat` (173,945 distinct names)
  are pure identity checks, not read setup.
- Every one of the 173,945 store rows matched a directory entry by identity
  `(ino, size, ctime_ns, mtime_ns)`, none was stale (`verified_at` all within
  6 h) and no name disagreed with its digest. A stat cache keyed by digest
  therefore saves at most ~12% (1.14 references per distinct digest).
- `readdir` gives name, `d_type` and `d_ino` only: no size, ctime or mtime. A
  listing alone cannot answer the identity check, and dropping size/ctime/mtime
  from it would weaken the check (a rewritten record with a reused inode would
  pass), which 10.137/10.138's premise rules out.

Next bounded question, pending a quiet host: A/B a per-digest stat cache
(predicted ~0.08 CPU-s, inside the run spread, so probably a no) against a
directory-level guard (stat the records directory once, trust its unchanged
identity for the pass; that is a contract change and needs the owner's
decision, not a unilateral edit).

### 10.140 The directory-level guard is refuted by the same counterexample; the stat stays (2026-12-11)

Measured on a quiet host (memory `some avg10` 0.00-2.77, 21 GiB available), on
the `armA` snapshot and the live records directory:

- cost split: `readdir` of 193,475 entries is 0.099 CPU-s; one `stat` per entry
  is 0.564 CPU-s (warm cache). The trace's 198,922 `newfstatat` are 0.639 s of
  1.12 s syscall time, and 24,965 of them are repeats of a name already stat'ed
  (12.5%).
- counterexample: rewriting a record in place (chmod 0600, then write) keeps
  its inode and does not move the *directory's* identity either
  (`dir identity same: True`, `file identity same: False`). So neither a
  `readdir` listing (`d_ino` only) nor a directory-level guard detects it; only
  the per-reference stat changes identity and forces the re-verification that
  `test_rewritten_record_is_verified_again_not_served` pins.
- the remaining cheap option is a per-pass memo of digest -> identity: it saves
  the 12.5% of repeated stats (~0.08 CPU-s) but delays rewrite detection by up
  to one flush interval (500 entries), which is a deliberate weakening of that
  contract case for a gain inside the run spread.

Conclusion: keep the per-reference stat. The seam is not a missing
optimisation but the detector of in-place rewrite; the memo and the
directory-level guard both trade that detection for noise-sized CPU. No owner
decision is needed to reject the directory guard: the counterexample refutes
it on contract grounds, not on preference.
### 10.141 The second pass frames only the view's entries: ~20% off it, measured (2026-12-11)

Where the verified role read's CPU sits, measured on the live tape (312,264
entries, installed `mishe-role-view` `897a18e3`, HEAD `0c80bc578`) at CPU PSI
4-7: 1.49-1.74 CPU-s with `--home`, 0.33-0.44 user + 0.08-0.10 sys without
it, so verification is ~70% of the read. Inside the verified read
`--timings` split verify 1.03-1.21 s, second pass 0.15-0.21 s, fold
0.08-0.15 s; `strace -c` attributed 0.69 s to 198,991 `newfstatat` (53%) and
0.56 s to 130,391 `pread64` (43%). The stat and the store pages are the
verified read's own seam, already answered by 10.136-10.140.

The second pass was the next cheap one: it re-frames the whole tape and
decodes every body as UTF-8 into a throwaway `Entry` to keep 2,167 of
312,264 entries. `frame_one_with(want_body)` now skips the decode and copy
for entries the view does not keep while still consuming and validating
every body line (a malformed tape fails with the same error), commit
`335f341`.

Measured on the immutable tape copy (`profile-20261211-0459/chat.log`,
sha256 `fb577ebb...`), paired repeats in one session: `second_pass_ns`
151/167/158 ms before, 127/138/130 ms after (~20% lower); whole-read CPU
0.92+0.57, 0.96+0.50, 0.94+0.52 before against 0.94+0.51, 0.99+0.53,
0.98+0.48 after, i.e. inside the run spread. Stdout is byte-identical
(`41310eb4...`), fold line `view_digest=836a047bd0caa273 verified=198283
decisions=198283/0/113565`. Crate tests 5 passed, including a new test that
pins the header fields, the empty body, and the same error text for two
malformed bodies.

Limits and what is next: the saving is ~0.03 s of a ~1.5 CPU-s read, so this
is a shape result, not a slice. The committed binary is not installed yet;
after the ordinary promotion it needs an install and a live observation. The
one open anomaly is a verified run whose `verify_ns` read 3.69 s against
~1.1 s neighbours at unchanged 44 MB RSS and ~1.2 CPU-s wall CPU: wall CPU
did not grow with it, so it is page-fault/IO wait inside verify, not compute.
It needs a repeat with `perf` fault counters before it can rank anything.

### 10.142 The 10.141 cut is live in the installed binary; the verify anomaly is IO wait (2026-12-11)

The installed `mishe-role-view` (`193960db`, built from `335f341`, record
`$SITE/bin/mishe-role-view.install.json`) was run three times on the immutable
tape copy (`profile-20261211-0459/chat.log`, sha256 `fb577ebb...`) against the
live site home, each in a 2-CPU/4 GB scope with `/usr/bin/time -v`
(`postfix-20261211-2115/`). Host PSI at start: CPU some 27, memory 0, IO some
23, so this is a bounded sample, not a baseline.

- Stdout is byte-identical in all three runs: `41310eb4...`, fold line
  `view_digest=836a047bd0caa273 verified=198283 decisions=198283/0/113565`.
- `second_pass_ns` 147/136/131 ms against 155/157/158 ms before the cut in the
  same directory's `rep*.stderr`: the ~20% crate-level result survives in the
  installed bytes.
- `verify_ns` 1.17/1.13/1.24 s, whole run 1.78/1.56/1.70 s wall and
  1.72/1.55/1.70 CPU-s, 44.2 MB RSS, zero major page faults, ~14,180 minor.

The 3.69 s verify anomaly stays UNKNOWN, and its strongest candidates are IO,
not compute. The retained outliers are `verify_only` (verify 2.72 s, 3.19 s
wall against 2.14 CPU-s) and `profile-20261211-0227/timed` (verify 10.57 s with
`digest_ns` 13 ms against ~0.7 ms in healthy runs): in each, wall time far
exceeds CPU, which is the shape of a cold page or IO wait. A cold verified store
is the cause to test: the next step is a repeat at calm PSI (CPU < 5, memory < 1)
with `perf stat -e page-faults,major-faults`, and a warmed-store run for
contrast. If verify latency stays high with zero major faults at calm pressure,
the hypothesis is refuted and it is compute.


### 10.143 The verify-latency anomaly is CFS quota descheduling, not IO or compute (2026-12-11)

The 10.142 "cold page or IO wait" candidate is refuted by a bounded repeat that
needs no `perf` (still denied by `perf_event_paranoid=4`). Three runs of the same
installed `mishe-role-view` (`193960db`) on the immutable tape copy, each with
`/usr/bin/time -v`, stdout digest `41310eb4...` identical in all three
(`artifacts/rust-plan-20261107/throttle-20261211-2305/`):

- zero major faults in every run (14,181-14,193 minor), 44 MB RSS;
- verify_ns 4.77 / 4.54 / 7.86 s against 1.13-1.24 s in the retained set;
- but only 26-34% of a CPU, with 869 / 1,693 / 1,863 *involuntary* context
  switches, against 96% and 20 switches in the retained run.

Involuntary switches with a flat CPU share is the signature of being
descheduled, not of waiting on a page: an IO wait would not preempt a runnable
task, and compute would raise user time, which stays ~1.6-1.8 s. The
`mishe-plants.slice` cgroup carries a 4.5-CPU quota (`cpu.max 450000 100000`) and
127,497 s of cumulative `throttled_usec`; `nr_throttled` rose by ~86, ~68 and
~103 periods across the three runs. So verify_ns measures wall time the process
was not scheduled, and no verify optimisation can be ranked from such a run.

Consequence: the anomaly is an environment artefact, not a code seam. Any
latency A/B must run inside a scope with its own headroom (or on a calm host
with low plant load) and report CPU% and involuntary switches beside wall time;
the retained 96%-CPU set stays the valid baseline. The `verify_only` 2.72 s and
2.14 CPU-s outlier fits the same explanation (2.72 s verify against ~2.1 CPU-s
total). The `throttled_usec` deltas (~57-84 s per run) exceed the runs' own wall
time because the counter is slice-wide: peer processes in the same slice were
throttled too, so it is corroboration of pressure, not an attribution to this
process.
### 10.144 The lazy splitlines is refuted by paired CPU on a warm tape (2026-12-12)

Hypothesis: `Pass::entry` materialises every line of every entry body with
`pytxt::splitlines` although it only needs the first two lines and the count,
so a lazy iterator should save allocations on entries that carry no record
reference. I wrote the lazy iterator (plus a differential test against
`python3`'s `str.splitlines()`, 13 cases: CRLF, CR, trailing separators,
`\x0b`, `\x0c`, `\x1c`-`\x1d`, `\x85`, U+2028/9, empty input; crate tests 4 and
role-view 5 passed).

Measured on the immutable tape copy (`profile-20261211-0459/chat.log`) against
the live home, installed binary `193960db` (before) against the new build
(after), alternating the arm order each repeat, `/usr/bin/time -v`, all
outputs digest-identical (`41310eb4...`, `view_digest=836a047bd0caa273`):

- warm CPU-s (user+sys) repeats with invol < 40: before 1.53, 1.52, 1.46, 1.56
  against after 1.53, 1.53, 1.46, 1.49; mean 1.52 against 1.50, inside the
  spread.
- The one visible `verify_ns` gap (before 1.07-1.22 s against after
  1.03-1.11 s on quiet repeats) is within 10.143's run-to-run spread: repeats
  with 130-319 involuntary switches read 2.3-3.2 s on both arms, so the
  descheduling dominates any real difference.

Conclusion: refuted, reverted (`git checkout` of both files, no commit). Most
entries' bodies are short (a few lines), so the eager vector is a handful of
small allocations, not the cost this seam looked like. The buffer-zeroing
probe beside it (a 64 KiB zeroed buffer per record read is ~3-4 us warm, i.e.
~0.1 CPU-s over ~30k reads) is likewise inside the run spread and was not
pursued. Both remain documented negatives; the next ranked seam still needs a
profile at low involuntary switches. Superseded 2026-12-13 by 10.161: on an
exact-input snapshot callgrind priced `pytxt::splitlines` at 58.4% of the
warm pass, and the byte-wise lazy iterator shipped with byte-identical
decisions at ~18–20% less user CPU.
### 10.145 The view is built in one pass; the second read of the tape is gone (2026-12-12, commit d67980a3a)

Hypothesis: the fold already knows which indices the view selects, so the
second pass over the whole tape (to recover ~2,165 view entries' bodies for
the digest and `--view`) is avoidable by retaining them as the fold goes.
`Row` now reference-counts each selected index (control, inbox and recent
rings, sources map, yield) and keeps the entry; ring eviction and a
source/yield replacement release their last reference. The view is the held
keys in sorted (tape) order, and `frame_one_with`'s body-skipping path, its
test and `--timings`' `second_pass_ns` field are retired.

Verified on the immutable tape copy (`profile-20261211-0459/chat.log`, sha256
`fb577ebb...`) against the live home in a 2-CPU/4 GB scope: stdout is
byte-identical to the installed `193960db` (`41310eb4...`, fold line
`view_digest=836a047bd0caa273 verified=198283 decisions=198283/0/113565`),
crate tests 5 passed, `tests/test_feed.py` 57 passed against the new binary.
`--timings`: second pass 155 ms -> 0, fold 100 -> 128 ms (retention
bookkeeping), digest 0.76 -> 0.76 ms.

Limits: whole-read CPU-s stayed inside the run spread (host CPU PSI 29 this
wake; paired repeats OLD 1.63/1.79/1.68 against NEW 1.63/1.93/1.57), so this
is a structural saving of ~0.03 s of a ~1.5 CPU-s read, not a measured slice:
the one repeat with the phase timings shows where it went, not how much it is
worth. RSS is unchanged (44.1 MB both arms) because the retained entries are
the few thousand the second pass kept anyway. The committed binary is not
installed yet; after the ordinary promotion it needs an install and a live
observation, which is the next step.

### 10.146 The control view must retain replaced yields (2026-12-12, commit 703c5d37e)

A three-entry counterexample found a contract defect in the one-pass fold:
health's yield remained in the selected control list, but when docs yielded
later, replacing the `yield` slot released health's entry from the view. The
live `migrate` reader then interpreted a settled health wake as an open
dispatch; CI had failed `tests/test_migrate.py:50` on the preceding commit.
The cause was an ownership mismatch: the whole control list is selected, while
the new reference counter held only the newest-yield slot. Control insertions
now take their own reference for the duration of the fold, and the crate has a
regression test asserting all three tape entries remain in the role view.

At this writing, commit `703c5d37e47db74042e0f5650af3bef3c40877da` is HEAD and
origin/main. Its author reports the three-entry view matches the installed
pre-one-pass binary and `tests/test_migrate.py` passes (5 tests). Exact-SHA CI
has built the Rust crates on Python 3.10 and 3.12 and is still running tests;
this is not yet a completed independent check. `runtime/current` remains at
`df0f3e501a37e70236d6603bf09b0ea2e158f57e`; the release planner names
`703c5d37e` with no reason but does not activate or verify it. At 01:35Z the
host had 953 MiB free (21 GiB available), so the 8 GiB-free local build gate
was not met. No local build or promotion was attempted. The next step is to
reconcile exact-SHA CI, wait for the bounded resource gate before any local
build, then complete the high-impact review and activation/revert/reapply path
before observing the live caller.

The role-view performance conclusion is unchanged: the removed pass costs
about 0.03 s inside a ~1.5 CPU-s read, while paired whole-read CPU remains
within run spread. This is a structural improvement, not a measured speedup;
the next ranked seam still needs a quiet-host profile.

### 10.147 Record verification is the live cost: the store load, not the fold (2026-12-12)

Question: which seam is the most costly in the live role read, measured on the
pin? Method: the installed `mishe-role-view` (`f0007eda`, source `1f4457d1`) on
the live tape and live records home, `--timings` and `/usr/bin/time` beside it,
repeated; the decision counters cross-checked against `entries=`.

- Fold alone (no `--home`): user 0.22-0.32 s. With `--home`: user 0.89-1.30 s,
  sys 0.49-0.75 s. The verify phase is 1.15-3.01 s of phase time in the split
  runs, against 0.12-0.16 s fold and 0.7-1.4 ms digest. Verification, not
  framing or folding, is what the live read spends its CPU on.
- Every reference hits: 174,079 distinct cited digests, 174,079 store rows, all
  within `VERIFIED_MAX_AGE`, 200 sampled identities all matching the live files.
  The split is stable at `decisions=198417/0/114079` (V/N/S) once the store is
  warm; an early read showed `198414/3/114078` while rows sealed a moment before
  were still being inserted by the flush, so the counters are store state, not
  a nondeterminism in the fold.
- The store load dominates the verify phase. `store::Store::load` scans the
  whole `verified` table into a `HashMap<[u8;32], Raw>` on first miss-less use;
  at 174,079 rows the 549 MB store takes seconds in Rust and ~6.5 s through
  Python's sqlite on a copy. Column selection changes the cost by several times
  (`digest` alone 0.30 s, `digest`+`kind` 2.0 s, full identity row 6.5 s on the
  same copy), so the load pays for the wide identity columns of every row even
  though only the cited digests are looked up.

Limits: the host is under the plant's 4.5-CPU quota with involuntary switches
20-305 per run, so wall and even phase times vary; the CPU-s figures above are
the stable part. The Python sqlite numbers are a proxy for the Rust load's
query shape, not the Rust load itself. RSS is 44.1 MB in every run, unchanged.

Next measurement, not yet done: an A/B of `load()` against a lazy
per-digest lookup (or a narrower covering index) on the same tape, with the
view digest and decision split as the differential contract. The host gate for
any local build is still 8 GiB free with pressure near zero; at 02:47Z it had
861 MiB free and 22 GiB available.

### 10.148 The lazy per-digest store lookup is refuted by a paired A/B (2026-12-12)

Question 10.147 left open: is `store::Store::load`'s whole-table scan beaten by
a lazy per-digest query on the live tape? Method: exact-input snapshot under
`/mnt/mishe-scratch/rust-plan-ab-20261212/` (tape sha256 `425fcced…`, store
sha256 `605b52b9…`, records dir copied complete), the installed
`mishe-role-view` `f0007eda` (scan arm) against a lazy-arm build of the same
source with `lookup` doing one indexed `digest=?1` query per reference, both
run in their own 2-CPU/2 GB scope, five paired warm repeats with arm order
alternated.

- Differential contract held: `view_digest=51e0d985c806ea12` identical in all
  ten runs; decisions settled to `198433/0/114145` once the store warmed (the
  first snapshot run read `24338/174095/114145` while the flush was still
  inserting rows, the same store-state artifact 10.147 saw live).
- Scan arm CPU-s (user+sys): 1.64, 1.47, 1.41, 1.47, 1.37; RSS 44.2 MB.
- Lazy arm CPU-s: 2.42, 2.41, 2.49, 2.28, 2.33; RSS 10.3 MB.
- Lazy is ~0.9 CPU-s (about 60%) slower, matching CONTRACT.md's 2026-12-11
  query-shape numbers (198,283 random lookups 1.0-1.2 CPU-s versus one scan
  0.77-0.83). The whole-table scan is the correct shape; the lazy arm is
  refuted, no commit. RSS drops 34 MB but CPU is the live cost (10.147), so
  the scan stays.

Next seam: the per-reference `fstatat`/`pread` cost (10.138) under a
quiet-host profile, or another measured seam from a low-involuntary-switch run.

### 10.149 The covering index ships: paired warm A/B is outside the earlier overlap (2026-12-12)

Question: does `verified_cover (digest, ino, size, ctime_ns, mtime_ns,
verified_at, kind)` created in `Store::open` pay, superseding 10.137's
"do not add" (n=2 warm, overlapping) and 10.138's "index alone is not worth
its insert cost" (n=3, still overlapping)? Method: snapshot
`/mnt/mishe-scratch/rust-plan-ab-20261212/` (tape 281,910,852 B, store
549,445,632 B, 174,095 rows), installed `mishe-role-view` `c5a6143b`, two
hardlinked homes differing only by the index (`EXPLAIN`: `SCAN verified`
vs `SCAN verified USING COVERING INDEX verified_cover`), absolute paths,
2-CPU/2 GB systemd scope, warm-up then 5 paired runs with arm order
alternated, memory PSI ~0, involuntary switches 5-74.

- Differential contract held every run: `view_digest=51e0d985c806ea12`,
  `decisions=198433/0/114145`, RSS ~44.2 MB both arms.
- Plain CPU-s (user+sys): 1.45, 1.46, 1.66, 1.81, 1.64 (mean 1.60;
  verify_ns 1117/1117/1268/1403/1282 ms). Cover: 1.20, 1.20, 1.41, 1.68,
  1.60 (mean 1.42; verify_ns 886/892/1033/1228/1187 ms). Cover is lower in
  all 5 pairs, mean -0.18 CPU-s (~11%) and -.23 s verify. The cut wake's
  first A/B files were invalid (relative `--home`, exit 1, 0.00 CPU-s);
  this wake discarded them and re-ran absolute.
- Costs: one-time build on a 174k-row copy measured 14.8 s wall / 0.49
  CPU-s; the new binary's first run on the plain home took 20.5 s wall
  (verify 19.7 s, IO-bound) then 1.44 CPU-s warm with the plan flipped.
  A 2,000-row insert probe was IO-dominated and inverted (plain 15.1 s vs
  cover 8.3 s), so no steady-state insert penalty is established; warm
  flushes insert ~0 rows. Creation failure is tolerated (`.ok()`), so a
  locked/read-only store keeps the plain scan.
- Ship: `CREATE INDEX IF NOT EXISTS verified_cover ...` in `Store::open`
  after the `kind` migration. Crate rebuilt offline in a capped scope;
  `cargo test` for `mishe-records` 3 passed. Committed, not yet installed
  or live-observed: delivery + a live consumer run with `COVERING INDEX`
  plan and the same digest close it.

### 10.150 The covering index is live: records component promoted, live plan flips (2026-12-12)

Closing 10.149's open step. The pin `d208cbd4f656` contains the index commit
`325a739a8`, but `mishe-records` is a component: its `current` still pointed at
`0af23233`, which predates the index, so nothing live could have used it.
Method: promoted the records component at the pin SHA
(`mishe component promote mishe-records d208cbd4f6567a32724d68e2d49e26c40f871ebe`
with the release's own check argv, built in a 3 GB / nice 19 scope) ->
`phase: promoted`, verify GREEN, previous `0af23233`. Then rebuilt
`mishe-role-view` from the pin source (covering `mishe-records` library), crate
tests 6 passed, and ran it on the live tape and live records home beside the
installed pre-index binary.

- Live differential: byte-identical stdout, `view_digest=a52e4d6af75f6abe`,
  `decisions=198438/0/114209`, 312,647 entries, 2,166 view entries. CPU-s
  (user+sys) cover 1.50 vs plain 1.28 on this single pair with 7/4 involuntary
  switches, so the live CPU is not evidence either way: the store had just
  gained the index, and the 10.149 paired A/B (mean -0.18 CPU-s, 5/5 pairs) is
  the measured claim.
- The live store `.mishe-tauftauf/records.verified.sqlite3` now lists
  `verified_cover` and its load query plans `SCAN verified USING COVERING INDEX
  verified_cover`; before the promotion run it was `SCAN verified` with only
  the primary-key autoindex.
- Installed `$SITE/bin/mishe-role-view` atomically (sha256 `0e4595e2`,
  source_commit = pin) with its install record; previous bytes kept as
  `.prev-cover-*`. The first live run after install created the index on the
  live store (about 20 s, IO-bound), which is the one-time cost 10.149 named.

Limits: one live pair, not a repeated A/B; the CPU claim stays on the 10.149
snapshot A/B. The component promotion is the mechanism change here, and its own
check plus `mishe component verify` GREEN is the deterministic evidence; the
detector (`components` duty) sees the new pointer on its next 900 s run.

Next seam: the per-reference `fstatat` cost (10.138-10.140 refuted its
cheap replacements) under a quiet-host profile.

### 10.151 The covering index is live and the per-reference stat is the whole syscall cost (2026-12-12)

Re-profiled after 10.150 made the covering index live, to see what the next seam
actually is in the bytes that run. Installed `mishe-role-view` `0e4595e2`
(source = pin `d208cbd4`), the immutable snapshot
(`/mnt/mishe-scratch/rust-plan-ab-20261212/tape-chat.log`) against the live
site home, one warm run then `strace -c -f`:

- Warm: `verify_ns` 2.07 s, fold 0.28 s, digest 0.84 ms.
- `strace -c` (times inflated by the tracer; counts exact): 209,586 syscalls,
  0.781 s total syscall time, `newfstatat` 199,070 calls = 93.85% (0.733 s),
  `pread64` 5,290 (0.009 s), `read` 4,386 (the tape in 64 KiB chunks), `fstat`
  639, `openat` 10.

Against 10.138's pre-index trace (198,922 stats 0.639 s, 129,972 preads
0.439 s) the store over-read is gone: preads fell ~25x and the stat is now
essentially all of the syscall cost. This confirms the index in the live path
and places the seam where 10.140 left it: the per-reference stat is the
in-place-rewrite detector, and verifying every entry (pruned ones included) is
pinned by `tests/test_feed.py:288,297`.

Side finding from the retained history (600 samples, no new run): the
`digest_pair` diagnostic's 15 pairs are all same-bytes pairs under two older
records digests (`49104857`, `f446a233`), and the largest gap is 23.0% on the
same bytes an hour apart (senses 04:58Z 1.017 -> 06:00Z 1.321 user-s at cpu/io
PSI 0.5); the median is 8.1%. The 20% bar is therefore below the same-bytes
run-to-run noise, so an "open" digest pair is not by itself a regression
signal, and the current digest (`fbbd110c`) has no pair yet. Evidence:
`SITE_HOME/artifacts/rust-plan-20261107/profile-20261212b/`.

### 10.152 The pair diagnostics follow the fold child that actually ran (2026-12-12)

10.151 left "the current digest (`fbbd110c`) has no pair yet" as a sampling
gap. Mining the retained history (602 samples) showed it is structural:
`_records_user`/`_records_digest_of` in `checks/rust-measurement.py` still
read `mishe-records`, but the forced fold has run `mishe-role-view` since
2026-12-09/10 (last forced `mishe-records` sample 2026-12-09T19:46Z;
`mishe-records` now appears only in the tiny live cache-hit sub-reading,
user 0.08-0.10 s). No pair could ever form under the shipped bytes.

Fix: `_fold_child_of` names the exe in the forced readings (both children,
or neither, never pairs); `_calm_pair_gaps` refuses to pair rows whose fold
children differ and reads that child's user time; `digest_pair_state` groups
by `child:digest` of the fold child, still publishing the bare digest list.
Replay over the 602 retained samples reproduces both published verdicts
exactly (calm closed 16.0%, digest open 23.0%, 15 pairs, median 8.1%), and
the two `fbbd110c`/`0e4595e2` samples (11:12Z, 12:14Z) now group under one
role-view key — they still do not pair: decisions differ (N 0->3, S
114218->114242) and the second sample ran at cpu/io PSI 10.4/10.48, at the
calm bar. The first qualifying role-view pair is now a matter of calm
sampling, not of the detector reading the wrong child.

Checks: `tests/test_rust_measurement.py` 59 passed (two new: role-view pair
forms under one digest; records-era and role-view-era rows never compare),
parsing check PASS. The quiet-host `--timings` verify split from 10.151 did
not run this wake: at 13:33Z memory PSI full avg10 was 8.6-21.4, so the
sample would have been noise; it stays UNKNOWN, trigger: a window with cpu
and memory PSI near zero.

Next seam: unchanged from 10.151 — the fold/verify split under a quiet host,
or the first calm same-decision pair under role-view `0e4595e2`.

### 10.153 Comparable means near-identical tape state, not exact V/N/S (2026-12-12)

10.152 left "the first calm same-decision pair under role-view `0e4595e2`" as
a sampling gap. Mining the retained history (606 samples) showed it is
structural, in the pairing rule itself: `_calm_pair_gaps` required exact
`record_decisions` equality, but the role-view fold counts one decision per
framed tape entry (`rust/mishe-role-view/src/main.rs:898-929`), so V/N/S move
on every hourly sample as the tape appends and the store flushes. In the
retained role-view rows (33 since 2026-12-10) senses produced 30 distinct
decision tuples and genome 32, with one duplicate pair on 2026-12-10 whose
rows carry no fold-child digest and so never grouped. No pair could ever
form under the shipped bytes, exactly as 10.152 found for the wrong child.
The records era paired only because that child summed the records drain over
a still-open store (S pinned at 0 in 179 of 200 retained rows) while the tape
was comparatively still.

Fix: `_decisions_comparable` replaces exact equality in `checks/rust-measurement.py`.
A pair is comparable when both readings carry finite V/N/S, the tape grew by
at most 0.1% of the earlier total, V moved by at most 0.05% of that total, N
moved by at most 2, and S did not shrink by more than 2. The bounds come from
the retained data, not convenience: hourly role-view growth is 16-220
decisions on ~312k (0.005-0.07%) with |dV| <= 6 typically, while the excluded
counterexample is a store rebuild (2026-12-03 senses, N 17 -> 10916 with V
falling in compensation, user 1.183 -> 2.413 s): total growth alone would
admit it, so N is bounded itself. Three new tests pin the rule: a role-view
pair across small growth forms and opens, a store-rebuild jump never pairs,
and growth past the bar never pairs.

Replay over the 606 retained samples (site-local
`artifacts/rust-plan-20261107/profile-20261212d/replay-10153.json`): calm pair
still closed, largest gap 16.0% (unchanged verdict, now over 7 pairs instead
of 2, median 9.7%); digest pair still open, largest gap 29.4% over 36 pairs
instead of 23.0% over 15, median 9.7% instead of 8.1%. The wider net found
more records-era noise above the bar, not a new regression under current
bytes: every qualifying pair is still records-era, and role-view pairs under
`0e4595e2` remain zero because the three retained samples (11:12Z calm,
12:14Z and 15:17Z at cpu PSI 10.4-11.85) fail the calm bar — the pair rule was
the binding constraint, the calm bar is the remaining one. Checks:
`tests/test_rust_measurement.py` 62 passed (three new), parsing check PASS.

The quiet-host `--timings` verify split from 10.151 still did not run this
wake: at 17:33-17:36Z cpu PSI some avg10 read 3.0-10.3 and io PSI 14.7-30.3,
so the sample stays UNKNOWN; trigger unchanged — a window with cpu, memory
and io PSI near zero. The first role-view pair is now a matter of that same
quiet window producing two adjacent calm samples under one digest, not of
the detector reading the wrong child or demanding a frozen tape.

Next seam: unchanged — the fold/verify split under a quiet host, with the
pair diagnostic now able to see the role-view era when it arrives.

### 10.154 The quiet-window split ran: verify is ~0.86 s, not 2.07 s (2026-12-12)

The window 10.153 waited for arrived at 18:21-18:22Z (cpu PSI some
avg10 0.54-2.78, io 0.01-0.48, memory 0.00). Installed
`mishe-role-view` `0e4595e2` — the same bytes 10.151 measured —
against the live tape: `verify_ns` 891/894/866/845 ms, `fold_ns`
116/112/113/107 ms, digest under 1 ms, view digest
`de3aa2e3680df0ca` (312,836 entries). Against the frozen 10.151 tape
itself (281,910,852 bytes, 312,578 entries): verify 871/858 ms,
fold 117/113 ms. So 10.151's warm baseline (verify 2.07 s, fold
0.28 s) was itself load-inflated by ~2.4x on a near-identical tape;
the seam's identity is unchanged — verify is ~7-8x fold, and the
per-reference stat remains its cost — but its quiet-host size is
0.86 s, not 2.07 s. Evidence:
`SITE_HOME/artifacts/rust-plan-20261107/profile-20261212e/timings-quiet-20261212.md`.

The 18:19Z producer run (release `702ce3996`) was GREEN: senses
1.546 CPU-s, genome 1.426 CPU-s, view equal, cache hit, 8 binaries
checked, no drift. Its published pair summary (calm closed 16.0%
over 2 pairs; digest open 23.0% over 15) still ran the
pre-10.153 exact-equality rule — that release's
`checks/rust-measurement.py` has no `_decisions_comparable`, pin
`966e9e17d` and HEAD have it. Independent replay of the retained
607-row history under the current rule: calm closed 16.0% over 7
pairs, digest open 29.4% over 36. The top digest gaps are
records-era (`f446a233`/`49104857`, 2026-11-30 and 12-07), seven of
the top ten cross-pin; no same-pin pair exceeds the 20% bar, so the
slice stays closed. Role-view `0e4595e2` now has 4 retained rows
(11:12Z, 12:14Z, 15:17Z, 18:19Z); the first calm adjacent pair under
it forms once 10.153 is in the pin and two calm hourly samples land
adjacently — a sampling wait, not a detector gap.

Next seam: unchanged in identity, repriced — the verify stat path
at a quiet 0.86 s per fold. What would reopen it: a calm same-pin
pair over 20% under current bytes, or a quiet verify_ns materially
above the 0.85-0.89 s band just measured.

### 10.155 The pin-keyed pair is starved by churn; the digest pair is the reachable trigger (2026-12-12)

10.154 left "two calm hourly samples adjacently under pin `966e9e17d`"
as the trigger. Replay at 21:23Z (610 retained rows, current
`checks/rust-measurement.py` imported and run over the history;
`artifacts/rust-plan-20261107/profile-20261212f/replay-20261212T2130Z.json`)
shows that trigger is now structurally near-impossible, for two
reasons 10.154 did not name:

- Pin churn. Since 2026-12-09 the 43 green rows carry 42 distinct
  pins (adjacent same-pin 1/42, against 113/409 before Dec 9).
  Hourly delivery replaces the pin between samples, so a same-pin
  adjacent pair needs a two-hour pin tenure that current cadence
  never grants. The pin has already moved `966e9e17d` -> `836c0fe52`
  (the 20:21Z producer sample) -> `1c0811d07` (current at 21:23Z).
- Binary churn under the digest key is slower but real: role-view
  digests `193960db` (1 row), `f0007eda` (6 rows, 04:03-10:10Z),
  `0e4595e2` (5 rows, 11:12-20:21Z). `0e4595e2` survived nine hours
  and four adjacencies; none qualified: 12:14Z and 15:17Z and 20:21Z
  fail the calm bar (cpu PSI 10.4-19.05), and senses 11:12->12:14Z
  and 18:19->20:21Z also fail comparability (N 0->3, 3->0). Only 2
  of 12 role-view-with-digest rows are fully calm (11:12Z, 18:19Z).

The published verdicts are unchanged under the replay: calm (pin)
closed at 16.0% over 7 pairs — every one records-era, latest
2026-12-07 — and digest open at 29.4% over 36, top gaps all
`mishe-records` `f446a233`/`49104857` (2026-11-30/12-07). As a
diagnostic only (not published, not adjacent): the two calm
`0e4595e2` rows differ by 1.6% (senses, incomparable) and 11.8%
(genome, comparable) — both under the 20% bar. The N tolerance is
not the binding constraint: adjacent role-view |dN| is {0:21, 1:2,
2:2, 3:2} for senses and {0:28} for genome, and the excluded
senses pair (18:19->20:21Z) differs by only 0.7%.

So the reachable trigger is the digest pair
(`tests/test_rust_measurement.py:85-96` already defines it as the
cross-pin diagnostic), not the pin pair: two adjacent calm hourly
greens under one role-view digest. At the observed fully-calm rate
(2/12) and digest tenure (~5-6 rows), that pair is a matter of a
few more hourly samples, not a detector change. No code changed
this wake.

The quiet-host `--timings` re-run did not happen: at 21:24Z load
was 19.88/38.18/30.50, io full avg10 6.10, io some 6.78 — outside
the 18:21Z quiet window, so the verify band 0.845-0.894 s from
10.154 stands unrepriced. The 21:23Z producer sample itself was
skipped (loadavg 37.34 over the 16 bar).

Next seam: unchanged in identity, repriced — the verify stat path
at a quiet 0.86 s per fold. What would reopen it: a calm
same-digest pair over 20% under current bytes, or a quiet
verify_ns materially above the 0.85-0.89 s band.

### 10.156 The pooled digest verdict masked every era after records (2026-12-12)

10.155 named the digest pair as the reachable trigger: two adjacent
calm hourly greens under one role-view digest. The published
`digest_pair` could not have reported that pair's arrival even if it
landed under the bar. `_calm_pair_gaps` pooled every group's gaps
into one list and took the maximum, and the records-era `49104857`
gap (29.4%, 2026-12-07) sits above the 20% bar in the retained
history until the 2,000-line bound ages it out — so the headline
stayed `open` regardless of what the current bytes did. A role-view
pair at 1% would have changed nothing a reader of
`rust-measurement-latest.json` could see.

`checks/rust-measurement.py` now keeps `_calm_pair_gaps`' pooled
return unchanged and adds a per-key return; `digest_pair_state`
publishes `by_digest`, each `child:digest` group's own state, pair
count, largest and median gap and max PSI, computed through the
same `_pair_state` (a group with no qualifying pair is `unknown`
with null gap/PSI, not omitted). The summary line appends the
current row's digest entry when it exists. The pooled headline,
`digests` list and every existing field are unchanged, so no
consumer breaks; `digest_pair` remains diagnostic-only and feeds
no RED gate.

Replay at 21:59Z over the 610 retained rows
(`SITE_HOME/artifacts/rust-plan-20261107/profile-20261212g/replay-20261212T2205Z.json`):
pooled `open` 29.4%/36 pairs, unchanged; per digest,
`mishe-records:49104857` open 20.4%/26, `mishe-records:f446a233`
open 29.4%/10, and all three role-view digests
(`0e4595e2`, `f0007eda`, `193960db`) `unknown`/0 pairs — the current
bytes now read as "not yet paired" instead of borrowing the
records era's verdict. `tests/test_rust_measurement.py` 63 passed
(one new: an open records era and a closed role-view pair in one
history, pooled open, per-digest closed); parsing check PASS.

Next seam: unchanged in identity, repriced — the verify stat path
at a quiet 0.86 s per fold. What would reopen it: a calm
same-digest adjacent pair over 20% under current bytes (now visible
in `by_digest` the hour it lands, not pooled away), or a quiet
`verify_ns` materially above the 0.85-0.89 s band. The `--timings`
re-run still did not happen this wake: at 21:57-21:59Z cpu PSI some
avg10 read 7.53-20.03 and io 13.78 — outside the 18:21Z quiet
window, so the band stands unrepriced.


### 10.157 The unknown era now names its binding constraint (2026-12-12)

10.156 made the current digest readable, but an `unknown`/0 entry still
gave a reader no reason: the same bare text covers calm starvation, an
incomparable tape move and missing data, which want different waits.
`_calm_pair_gaps` now counts, per group key, `adjacent_considered` (one
per adjacent row pair x role) and `blocked` by the first refusal in the
existing check order (`missing_reading`, `not_calm`, `no_decisions`,
`incomparable`, `child_mismatch`, `missing_user_time`); `digest_pair_state`
publishes both on each `by_digest` entry. Pooled headline, gaps, pairs
and PSI are unchanged; still diagnostic-only, no RED gate touched.

Replay at 22:29Z over the 611 retained rows
(SITE_HOME/artifacts/rust-plan-20261107/profile-20261212h/replay-20261212T2235Z.json):
pooled open 29.4%/36 and calm closed 16.0%/7 unchanged; records
`49104857` adj 306 blocked {not_calm 271, incomparable 9},
 `f446a233` adj 90 {not_calm 76, missing_reading 4}; all three
role-view digests unknown/0 with every refusal not_calm
(`0e4595e2` adj 8/8, `f0007eda` adj 10/10, `193960db` adj 0) — so
comparability (10.153) is not the binding constraint in the role-view
era; calm is.  `tests/test_rust_measurement.py` 64 passed (1 new
blocker-count regression); `tools/check_parsing.py` PASS. The
published `rust-measurement-latest.json` (20:21Z, pin `836c0fe52`)
predates both 10.156 and this change and still has no `by_digest`;
the live pin `301f5ba4` also predates `1301fde6f`, so the field
appears only once delivery carries it.

The `--timings` re-run again did not happen: at 22:26-22:29Z cpu PSI
some avg10 read 7.35-28.16 and io 1.30-5.26, load1 6.24-11.66 falling
from 31 — outside the 18:21Z quiet window, so the verify band
0.845-0.894 s (10.154) stands unrepriced. The 22:24Z producer sample
was skipped (loadavg 45.54); since Dec 9 the producer is 43 green /
47 skipped / 6 red of 96.

Next seam: unchanged in identity, repriced — the verify stat path at
a quiet 0.86 s per fold. What would reopen it: a calm same-digest
adjacent pair over 20% under current bytes (now visible with its
blocker counts the hour it lands), or a quiet `verify_ns` materially
above the 0.85-0.89 s band. If a quiet window opens first, re-run
the `--timings` split.

### 10.158 The calm bar is the noise source, not the 20% gap bar (2026-12-12)

10.157 left the standing question "what would reopen the verify seam" as a
calm same-digest pair over 20%. This wake asked whether the 20% bar is above
the run-to-run noise at all, on retained history only (no host load: io PSI
read 9.8-14.7 all wake, outside the 10.154 quiet window, so no `--timings`
re-run; that band stays unrepriced).

Replaying the 611-row history through the current
`checks/rust-measurement.py` in-process, 301 adjacent pairs are admitted by
`_decisions_comparable` (same fold child, both user times finite), 36 of
them calm. The calm gaps are median 9.7%, p90 18.4%, max 29.4%, and 4 of 36
are over 20% -- two with the later sample slower and two faster (e.g.
`f446a233` senses 1.441 -> 1.017 s, 29.4%, at CPU/io PSI 3.3/0.5). Above the
calm bar the distribution is worse, not the same: PSI 25+ has median 17.3%
and p90 34.2%. So PSI does not predict the gap below 25, and a single calm
pair over the bar is roughly a 1-in-9 noise event that also fires in the
faster direction: it is not a regression signal on its own, and the reopen
trigger's "a calm pair" wording is weaker than it read.

Trying the obvious alternative -- raising `CALM_PSI_BAR` to buy pairs --
is refuted by the same replay: role-view `0e4595e2` gets its first 5 pairs
at a 12 bar (max 13.6%), but pooled pairs grow 36 -> 52 and over-bar pairs
stay 4, while a 25 bar adds 2 `f0007eda` pairs and raises over-bar pairs to
16. A higher bar adds noise pairs faster than signal. The bar stays at 10.

What this changes: nothing in code this wake (the attempt to tighten
`_decisions_comparable` against an asymmetric N settle was withdrawn after
the replay showed the growth bar already refuses that pair; no commit). The
next candidate change is the verdict rule itself: hold `open` until two
consecutive over-bar pairs in one group, or compare a group's median to the
band's p90. Neither is committed until the role-view era has more than 0
calm pairs to test against -- with `0e4595e2` at 0/8 and `f0007eda` at 0/10,
any rule change would be calibrated on the records era alone. The detector
for this is the delivered `by_digest` (pin `0f3bf373` carries 10.156/10.157;
the published artifact is still 20:21Z, pre-change).

Next seam: unchanged in identity, repriced -- the verify stat path at a quiet
0.86 s per fold. What would reopen it: a quiet `verify_ns` materially above
the 0.85-0.89 s band, or two consecutive calm over-bar pairs under one
digest once the role-view era has any calm pair.

### 10.159 The two candidate verdict rules do not separate signal from noise (2026-12-12)

10.158 left two uncommitted candidates for the verdict rule -- hold `open`
until two consecutive over-bar pairs in one group, or compare a group's
median to the band's p90 -- held back until the role-view era had a calm
pair. This wake replayed both, plus the directional split 10.158 did not
name, against the retained 612-row history in-process (no host load: at
23:42Z load1 13.01, memory PSI some avg10 32.94, io 8.75, so
`rust-measurement` stays UNKNOWN/skipped and the 0.85-0.89 s verify band
stays unrepriced). History grew by one row since 10.158 -- the 23:25Z
skipped sample, which carries no readings, so every pair count below is
unchanged.

Digest era (36 calm pairs, pooled p90 19.4%): the one consecutive over-bar
run, per-role senses under `f446a233`, is -22.2% then (after a +18.4%
pair) -29.4% then +23.0% -- a faster sample at 04:58Z bracketed by slower
ones, i.e. one fast outlier seen from both sides, read as two over-bar
pairs. A consecutive-absolute rule therefore fires on oscillation, not on
two slowdowns; a consecutive-slower rule fires zero times. Group medians
are 9.1% (`49104857`, n=26) and 9.7% (`f446a233`, n=10) against that 19.4%
p90: a median-vs-p90 rule would need a group's median to double before it
opened, and on the only groups that exist it never would -- it discards
the tail information the current max-gap rule keeps. Neither candidate
separates signal from noise on the data that exists, so neither is
committed; 10.158's caution about calibrating on the records era alone
was, if anything, understated.

What the replay adds is direction. Pooled by digest the four over-bar
pairs split 2 slower / 2 faster, and by role all four are senses: genome
is 18/18 calm pairs under the bar (mean signed gap -3.4%), senses 18 pairs
with 2 over in each direction (mean -1.0%). The pooled `open` is driven
by max-absolute-gap, which treats a speedup as the same event as a
regression. A directional rule -- open only on a later-slower over-bar
pair -- would still open twice on this history (both senses), so it does
not rescue the current verdicts either; but it is the only one of the
three candidates whose false positives on retained history are all in the
direction a regression would take, and it costs nothing to publish: the
signed gaps are already in the rows, only `_pair_state`'s absolute value
discards the sign. That is the next code candidate, still held until the
role-view era has a calm pair to test it against (`0e4595e2` 0/8,
`f0007eda` 0/10, `193960db` 0/0 unchanged; published artifact still
20:21Z, pre-`by_digest`).

Next seam: unchanged -- verify stat path, quiet 0.85-0.89 s band
unrepriced while the host is busy. What would change my mind: a calm
role-view pair (any sign), which would let the directional rule be tested
on the era that actually runs; or two consecutive later-slower calm
pairs under one digest, which would reopen on any of the three rules.

### 10.160 The current bytes still price the stat path first; the store-scan cut is unpriced (2026-12-13)

The host was quiet at the start of this wake (memory PSI 0.14, io 3.04,
load1 6.92), unlike every wake since 10.154, so the verify seam was
priced again -- on the bytes that actually run. The installed
`mishe-role-view` is now `d484a247` (source `58130e09`, built
2026-12-12T20:36Z), newer than the `0e4595e2` bytes 10.154 measured.

- Seven warm `--timings` runs, live tape, genome: verify_ns 876-1193 ms
  (median ~915), fold_ns 133-224 ms, digest 12-15 ms. The 0.845-0.894 s
  band stands; verify is still ~6-7x fold.
- `/usr/bin/time` beside the same runs: user 0.93-1.02 s, sys
  0.37-0.44 s -- system time is ~30% of the read.
- `strace -c -f` twice on `d484a247`: 199,108 `newfstatat` (93.6% of
  syscall time) and 5,574 `pread64` (1.2%). The live store plan is
  `SCAN verified USING COVERING INDEX verified_cover` (174,133 rows), so
  10.151's conclusion still holds on these bytes: one stat per cited
  reference is essentially the whole syscall cost.
- A fresh sample at 00:19:58Z was GREEN and written to history: senses
  reader 0.285 + children 1.474 = 1.759 CPU-s, genome 1.59, view equal,
  cache hit, V/N/S 198471/0/114477. The role-view era in history is now
  13 rows and still 0 calm pairs -- every refused adjacent pair is
  `not_calm`, and the new row is alone under `d484a2` (adj 0).

The obvious next cut -- have `Store::load` keep only the digests the
caller has asked for, since the store has 174,133 rows and 174,168
distinct cited digests but one role read still asks for each digest once
-- is left unpriced, not refuted. Pricing it needs a capped Rust build (8
GiB free and near-zero pressure; 18 GB available, ~1 GB free at 00:28Z)
and a paired A/B on an exact-input snapshot. The snapshot
`/mnt/mishe-scratch/rust-plan-ab-20261212/home-cover` is no longer an
exact input: its store was rewritten at 00:28Z (inode changed, size
571,465,728, sha256 `0b548e60...` against `605b52b9...` in
`inputs.sha256`) because the earlier snapshot's store was still live
(WAL) and my cold baseline run made the binary create/refresh the
covering index -- a 186 s, 34.5 user + 14.4 sys run whose first output
read `decisions=24338/174095/114145`, the flush-in-progress artifact
10.147 saw. No code change is committed for this cut.

Next seam: unchanged -- the per-reference stat at a quiet 0.86 s
verify. What would reopen it: a quiet `verify_ns` materially above the
0.845-0.894 s band on current bytes, or a capped-build A/B that shows
the wanted-set load is cheaper with the same view digest and decision
split.

### 10.161 The line split, not the stat, is the largest warm-pass cost; 30% CPU cut (2026-12-13)

An exact-input snapshot finally made the verify pass priceable:
`/mnt/mishe-scratch/rust-plan-verify-20261213` holds a copied records
directory (193,631 files) and a store copied with the SQLite backup API
(174,134 rows), fed with `mishe-tape frames chat.log` -- 312,955
entries, 198,472 record references, 174,134 distinct digests, 256 MiB.
Every warm run of the installed `d484a247` made identical decisions
(`114481 S  198472 V`): wall 1.07-1.30 s, user 0.70-0.83 s, sys
0.34-0.40 s, RSS ~44 MB. The first run on the fresh copy was cold
(152.9 s wall, 29.4 user + 13.4 sys); nothing below uses it.

- `strace`: 199,108 `newfstatat` (87.75% of syscall time), of which
  198,472 are the per-reference record stat -- one per reference, and
  the records directory holds every cited digest, so each is a warm hit.
  A Python micro-check of the same stat on the same directory costs
  1.49 us sys / 2.27 us wall per call, so the stat path is ~0.3 sys-s.
- `perf` is unavailable (`perf_event_paranoid=4`), so the CPU split came
  from callgrind in a capped scope. Contrary to the stat-first reading,
  `pytxt::splitlines` is 58.4% of the pass's instructions (4.93 G of
  8.44 G), `Pass::entry` 80.23% inclusive; the store map lookup is
  12.15%, formatting ~11%, and `read_entry`'s per-entry `Vec<&[u8]>`
  field split 3.25%.
- Real bodies contain no exotic Python line boundary: zero `\r`,
  `\x0b`, `\x0c`, `\x85`, `\u2028` or `\u2029` across 340,599 body lines.

The cut: `pytxt::Lines`, a lazy byte-wise iterator over exactly
`str.splitlines()`'s boundaries (`\r\n` as one, the three multi-byte
boundaries by UTF-8 lookahead), so `entry` reads only the first line,
the second and the `[record]`-selected lines instead of materialising
every line of every body. `read_entry` also parses its five header
fields in place and reuses one body buffer. A unit test pins the
iterator to actual CPython `splitlines()` outputs for 16 boundary
shapes, and `rust/mishe-records/examples/lines.rs` (`7a84844a2`)
lets that set be fuzzed against CPython on generated boundary
combinations — 60,648 cases, 0 mismatches at landing; the fuzz
driver stays in the rust-plan artifacts, not the repo.

- Paired A/B, same snapshot and input, interleaved, 5 runs each on the
  same binary pair: decisions byte-identical (one output sha256 for all
  10 runs). OLD user 0.69-0.83 s / wall 1.06-1.32 s; NEW user
  0.55-0.63 s / wall 0.90-1.03 s. User CPU drops ~18-20% and wall
  ~10-15%; sys is unchanged (~0.37 s), as expected from a CPU-only cut.
- `tests/test_mishe_records_verify.py` against the new binary: 17
  passed.

Next seam: the per-reference stat still dominates system time; the
wanted-set store load remains unpriced. What would reopen the line cut:
a body set with exotic boundaries, where the lazy scan must still
match CPython exactly (the unit test covers it, no live body exercises it).

Live delivery of the line cut, same wake: the `mishe-records` component was
promoted at `6b27a01a5` with the current release's own check argv
(`phase: promoted`, verify GREEN) and installed (`7e2206ff...` in
bin/mishe-records.install.json (generated; never in HEAD)), and `tools/install-rust-binaries.sh`
rebuilt and installed `mishe-role-view` from the same commit
(`66af00aa...`, which links the records library in-process). Consumer
observation on a frozen tape copy (283,696,297 bytes) with the previous
`mishe-role-view` (`193960db...`) as the pair: all six outputs byte-identical
(one sha256), user CPU 0.80-0.92 s against 1.03-1.18 s, wall 1.20-1.37 s
against 1.45-1.65 s, RSS unchanged (~44 MB). The live role read through the
installed binaries then returned 2,171 entries in 0.015-0.023 CPU-s.

### 10.162 The wanted-set scan costs 0.09 s of a 1.0 s warm pass; the stat cannot be skipped (2026-12-13)

Priced on the 10.161 exact-input snapshot
(`/mnt/mishe-scratch/rust-plan-verify-20261213`), verify-only (the shape
`mishe-role-view` runs, `Pass::open(home, false)`; no live `--payloads`
caller exists outside tests):

- Warm verify-only, 3 runs: wall 1.01-1.06 s, user 0.62-0.63 s, sys
  0.38-0.40 s, RSS 44 MB; output sha256 identical to the 10.161 A/B
  (`30e95e01...`). First run after the reflink copy was cold (1.68 s /
  sys 0.62), excluded.
- Store scan isolated: a tiny prefix input (first record-bearing entry)
  against the real store costs wall 0.12-0.14 s, user 0.09 s, sys
  0.02-0.04 s, RSS 44 MB — the scan runs on the first lookup regardless
  of input size, so the wanted-set load is ~0.09 s fixed, not the
  0.77-0.83 s the pre-covering-index measurement (CONTRACT.md) recorded.
- Per-reference remainder: user ~0.53 s, sys ~0.34 s scales with input
  (200k-line prefix: user 0.11-0.13, sys 0.06, same fixed 0.09 inside).
  The sys share is the 198,472 `newfstatat` calls (strace 10.161:
  87.75% of syscall time). Duplicate digests are 28,870 extra references
  over 169,602 distinct (198,472 refs, longest chain 1,398), so a
  per-pass identity cache could at most remove ~15% of the stats.

Decision: no cut this wake. The stat cannot be skipped or cached across
references without weakening the contract (CONTRACT.md:154-156: a repeat
reference is checked against the file's current identity so a mid-pass
rewrite is re-verified, not served). A within-pass identity cache keyed
on `(digest, identity)` would still need the stat to know the identity
did not change. The wanted-set scan (0.09 s) is not worth reworking
against 0.53 s processing + 0.34 s stat sys.

Also priced incidentally: `--payloads` on the full snapshot is a
different regime — first run wall 44.24 s, user 10.69 s, sys 6.62 s
(per-hit blob read + zlib decode; output ~1.5 GB). It has no live caller
outside tests (`feed.py` payloads sinks are test-only), so it is not the
hot path; if a payloads consumer appears, that cost needs its own seam.

What would change my mind: a warm verify-only wall outside the
1.0-1.1 s band, or a payloads sink wired to a live consumer at full-tape
scale. Next seam candidate if a bounded change is wanted: none in this
pass — the remaining costs are the stat (contract-pinned) and flat
per-entry processing; look elsewhere (role-view fold, tape framing)
with a fresh profile.

### 10.163 `lstrip` matches CPython on every code point; the `Lines` proof now has a sibling (2026-12-13)

`pytxt::lstrip` (the `[record]`/`{` prefix test in the record pass) is written
as `trim_start_matches(is_python_space)`, and `is_python_space` is Rust's
`char::is_whitespace` (Unicode White_Space plus the `\x1c`-`\x1f` separators).
That is a claim about *Python's* definition of whitespace, which is
`str.isspace` over the current Unicode tables, not White_Space, and the two
have historically disagreed at points such as U+180E and U+200B. A wrong
answer here would silently drop a `[record]` line from the pass.

Differential against CPython `str.lstrip()` over a full code-point sweep
(every scalar value followed by a marker) plus boundary shapes: 1,112,228
cases, 0 mismatches (driver
`artifacts/rust-plan-20261107/lstrip-fuzz/fuzz.py`; harness committed as
`rust/mishe-records/examples/lstrip.rs`). So on this toolchain the Rust
whitespace set equals Python's for every code point, and the hand-written
`\x1c`-`\x1f` addition is exactly the difference that remains.

The limit: this pins the *result*, not the mechanism. If either side's tables
move (a Rust or CPython upgrade), the differential is the check to rerun, and
it is cheap (<1 s).

### 10.164 Cargo builds no longer write to the root LV by default (2026-12-13)

Witness measured this hour's example builds (07:29/07:30/07:41Z) writing
201 MB onto the root LV: `cargo build` run from a crate dir with no
`--target-dir` lands in the in-tree `rust/<crate>/target` (603 MB across
crates). `root-fs-stall` was RED (11.8 s fsync stall) with this service named
top writer. The sanctioned build paths already keep output off root
(`tools/install-rust-binaries.sh` and `tools/delivery_check.py` pass an
explicit `--target-dir` under `MISHE_BUILD_CACHE`, the scratch mount, or
the site cache); only ad-hoc example/test builds in a wake defaulted in-tree.

Fix: a committed `.cargo/config.toml` at the repo root sets
`[build] target-dir = /mnt/mishe-scratch/mishe-cargo-target/default`, so a
bare `cargo build`/`cargo test` from any crate in this checkout writes to
scratch. Explicit `--target-dir` in the sanctioned paths still overrides it.
The in-tree `rust/*/target` dirs and the 96 MB
`artifacts/rust-plan-20261107/lstrip-fuzz/target` were deleted (regenerable;
nothing in the checkout referenced them).

Check: bare `cargo build --release` and `cargo test --release` for
`mishe-unit-paths` land in the scratch default; the `lstrip` example built
with `--target-dir /mnt/mishe-scratch/mishe-cargo-target/mishe-records`
re-ran the differential clean (`cases=1112228 mismatches=0`);
`find rust -name target -newermt <wake start>` is empty and no in-tree
`target` dir exists. Portability limit: the absolute scratch path is a
this-host default; on a host without that mount a bare build there would
fail loudly rather than silently recreate the in-tree dir — the sanctioned
scripts' own fallback chain is unaffected.

### 10.165 Review fix: `final_answer` no longer truncates assistant prose at an `UNKNOWN` line (2026-12-13)

The release review of dc356d209 (verdict `suspicious`, state `action-needed`)
named a defect in `plant_view_boundary.final_answer`: genome commit 97a77cbbb
(bundled into that release) made it break on any line starting `UNKNOWN`, so a
multiline assistant answer containing `UNKNOWN: probe unavailable` lost the
failure line's continuation and the next action (`Retry tomorrow`). Reproduced
before the fix: `final_answer` returned only `Summary:`.

Fix: the three UNKNOWN checks in `final_answer` (no-assistant fault scan, tail
break, prior-block break) now match only the renderer's two generated fault
shapes via `_is_unknown_fault` — `UNKNOWN event …` and `UNKNOWN stream
record: …`. The mind's own `UNKNOWN:` prose is kept; a generated fault line
still ends the answer, so the corrupt-record case that motivated 97a77cbbb
(257 KB agent_end line flooding the pane) stays excluded. No revert of
dc356d209: that commit is the cargo target-dir fix (10.164) and shares no
files with the defect.

Check: new `test_final_answer_keeps_assistant_prose_after_an_unknown_line`
(reviewer counterexample end-to-end through `stream_text`, plus generated-fault
exclusion); `tests/test_plant_view.py` 82 passed on HEAD `PYTHONPATH=src`;
`tools/check_parsing.py` PASS (no new parsing outside boundaries). The
reviewer's remaining sites (`RENDERER_LINES`/`machine_syntax` bare `UNKNOWN`)
classify rendered pane lines, not assistant blocks, and already exempt
UNKNOWN lines as deliberate evidence — unchanged.

### 10.166 The 08:33Z rust-measurement RED was a false positive on `examples/` (2026-12-13)

The wake signal at 08:34Z read `RED installed Rust bytes do not match the
release source: mishe-role-view: … source differs between install 5014c639
and release dc356d20`. It was not drift.

Cause: the pinned release's `_crate_pathspec` globbed every `.rs` file in a
crate (`rust/<crate>/**/*.rs`), so the differential harnesses under
`rust/mishe-records/examples/` (411adc0ff `lstrip`, 7a84844a2 `Lines`, both
between install 5014c639 and pin dc356d209) counted as source the installed
bytes lacked. Cargo compiles examples, benches and tests as separate targets
never linked into the installed binary, so no compiled input had changed.
Verified: `git diff 5014c639..dc356d209` over both crates' `src/`, manifests
and `build.rs` is empty; only the two `examples/*.rs` files changed.
`binary_provenance` with the fixed code returns `drift=[]` over all 8 crates
against both the pin worktree and HEAD, digests unchanged.

Fix already at HEAD: field-review 416da65d2 (08:35Z) narrows `_crate_pathspec`
to `src/**/*.rs` + `src/*.rs` + manifests, with
`test_binary_provenance_examples_change_is_not_drift` (passes on HEAD here;
full file 66 passed). The live pin is still dc356d209, whose bundled checker
uses the old broad glob — hence the 08:33:59Z hourly RED row (exit 2,
`over=[]`, `disagree=[]`) while HEAD is clean. 06:31Z/07:32Z were
`skipped`→UNKNOWN (IO pressure 11.74/30.35 over the 10 bar); 04:29Z/05:30Z
were GREEN. So the false RED is one hourly sample; it clears when the pin
passes 416da65d2 and the next run reads the narrowed code. No reinstall is
needed or correct: the bytes were always built from current compiled inputs.

Residual gap closed here: the narrowed pathspec dropped `rust-toolchain.toml`,
which every crate carries pinning `channel = "1.97.0"` — a compiler bump
alters the compiled bytes as surely as a `src/` edit. Added it to
`SOURCE_NAMES` with `test_binary_provenance_toolchain_change_is_drift`; all
per-crate files are byte-identical today (md5-verified), and `.cargo/config.toml`
is root-level, so per-crate granularity remains right.

Standing question: the role read stays the cheapest stable seam and stays
closed — last GREEN samples (04:29Z/05:30Z) put the forced fold at
~1.45/1.57 CPU-s (reader ~0.24 + `mishe-role-view` child ~1.2) vs the 5.0
trigger, pair diagnostics closed. The 08:33Z fold numbers were not published
(provenance RED short-circuits the summary); load 5.4–6.3, IO pressure the
binding guard earlier. No seam reopens. Missing evidence: a post-416da65d2
hourly sample on a quiet host — owned by the producer timer (~09:35Z next).

What would change my mind: the pin passing 416da65d2 and the next sample still
RED on drift, or a compiled-input diff the pathspec now misses (e.g. a bin/lib
path or `include!`/`#[path]` file outside `src/` — none exist today; all 8
crates use default src/main.rs (crate-relative; never in HEAD), and role-view's only path dependency,
`../mishe-records`, is already followed transitively).

### 10.167 The `Lines` scan already beats memchr; the pathspec closure is verified (2026-12-13)

Standing question: which seam is the most stable and costly by measured
profile? A callgrind profile of the full verified role read (installed
`mishe-role-view` 66af00aa, live tape 285 MB, genome, snapshot store and
records from `/mnt/mishe-scratch/rust-plan-verify-20261213`) answered which:
`Pass::entry` is 61.0% inclusive of the read and `pytxt::Lines::next` is
40.5% of that total (3.61 G of 8.90 G instructions), the largest single
cost. The store lookup is 11.5%, `addressed` 6.1%, framing 3.3%.

The obvious cut -- scan the line with `memchr` instead of the byte loop --
is refuted by measurement. `Lines::next` was rewritten to find candidate
bytes with `memchr` passes (a `\n` search first, the rarer separators only
when needed), keeping the exact boundary rules:

- Unit test `lines_matches_python_splitlines` (16 boundary shapes) passes,
  and all 10 A/B runs printed one identical output sha256, so the view is
  byte-identical.
- Callgrind inclusive: `Lines::next` 3.61 G -> 5.78 G instructions (+60%),
  `Pass::entry` 61.0% -> 68.8% of the read. memchr itself is 5.56 G inside
  Lines: on short lines the per-call AVX2 setup costs more than the byte
  loop it replaces.
- Interleaved wall-clock A/B on the same snapshot (6 pairs): OLD user
  0.73-0.78 s, NEW 0.87-1.12 s; sys unchanged. The rewrite is slower, not
  just instruction-heavier.

Decision: reverted, no commit. The remaining Lines cost is the sequential
boundary scan itself, which is already branch-predictable on `\n`-only
bodies; no cheaper exact formulation was found. What would reopen it: a
body set with long lines, where the vector scan could amortise, measured
against this same snapshot.

Also verified this wake (the pathspec question 10.166 left open): no
`include_str!`/`include_bytes!`/`include!` exists anywhere under `rust/`,
no non-`.rs` file lives under any `rust/*/src/`, and all 8 crates use the
default src/main.rs (crate-relative; never in HEAD), so the narrowed pathspec covers every compiled
input today.

### 10.168 The post-416da65d2 sample is GREEN: 09:34Z, pin `f9f4cb187` (2026-12-13)

The false RED of 10.166 cleared on the next hourly sample after the pin
passed 416da65d2. Checked directly this wake: `runtime/current` ->
`f9f4cb1872e3...`, and 416da65d2 is an ancestor of that pin.

Sample (site-local `artifacts/rust-plan-20261107/rust-measurement-latest.json`,
measured 2026-12-13T09:34:41Z, verdict `green` in history alongside
04:29Z/05:30Z green, 06:31Z/07:32Z `skipped` on IO pressure, 08:33Z `red`
provenance false positive):

- Provenance: `provenance_error=null`, 8 binaries checked, `drift=[]`,
  `ahead=[]`, `broken=[]`, `unknown=null`. Installed `mishe-role-view`
  digest `66af00aa...` is unchanged, as 10.166 predicted: no reinstall was
  needed or done, the narrowed pathspec simply stopped counting
  `examples/` files that never link into the binary.
- Forced folds, well under the 5.0 CPU-s / 204,800 KB triggers (`over=[]`,
  `disagree=[]`, guard at sample: load1 5.41 of 16, CPU PSI 1.92, IO PSI
  1.82, memory PSI 0.0, 23.8 GB available): senses fold 1.535 CPU-s
  (reader 0.254 + `mishe-role-view` child 1.281, user 0.869) over 36,397
  entries, RSS 103,956 KB; genome fold 1.366 CPU-s (reader 0.201 + child
  1.165, user 0.767) over 30,350 entries, RSS 87,228 KB. Both record
  decisions V=198,494, N=0, S=114,698.
- Live readings are ordinary cache hits against the same views
  (`role_cache_miss=false`, view digests equal to the forced folds):
  senses 0.224 CPU-s, genome 0.160 CPU-s. The cold fold this wake priced
  in 10.167 is a measured background cost, not a seam above trigger.
- Pairs: `calm_pair` closed (7 pairs, largest gap 16.0%, median 9.7%);
  `digest_pair` still `open` overall (42 pairs, largest 29.4%), driven by
  superseded `mishe-records` digests in retained history. `by_digest` for
  the current `mishe-role-view:66af00aa` bytes is `closed` (6 pairs,
  largest gap 7.1%, median 3.5%) -- the live bytes' own repeatability is
  closed, the historical aggregate is not, and that state is preserved.

Standing question: no seam reopens. The forced fold sits at ~1.4-1.5 CPU-s
against a 5.0 trigger, the child user times (0.869/0.767 s) are inside the
0.845-0.894 s verify band 10.167 measured (genome reads fewer entries), and
the largest single cost inside verification (`Lines::next`, 10.167) has no
cheaper exact formulation found. What would change my mind: a forced fold
over 5.0 CPU-s or RSS over 204,800 KB, drift reappearing post-416da65d2, or
a long-line body set where a vector scan beats the byte loop against the
same snapshot. Next observation is the producer's ordinary hourly run;
this wake arms `signal:rust-measurement=RED` as the recurrence trigger.

### 10.169 The reference early stop saves no scanned byte on the live tape (2026-12-13)

Hypothesis: `Pass::entry` stops at the second `[record]` line, but the lazy
scan still walks the rest of the body looking for it. A stopping iterator
(`ReferenceLines`, yielding at most two reference lines) would skip that tail,
and a third reference only turns a decision into a fault that the same bytes
reproduce, so no decision could change.

Refuted by counting the live tape before any build: on the 10.161 snapshot
(`/mnt/mishe-scratch/rust-plan-verify-20261213/input.frames`, 312,953
entries) only 17 bodies carry two or more references, so the full scan and
the stopped scan consume the same 252,175,610 body bytes -- 0.00% saved.
A build with the change still matched the installed binary's decisions
exactly (one output sha256 `30e95e01...` across six runs) and moved user CPU
only inside the run spread (OLD 0.53-0.66 s, NEW 0.53-0.63 s), so it was
reverted, no commit.

What would reopen it: a tape where many bodies carry several references
(the largest chain today is 1,398 references in one body, but it is one body).

### 10.170 The measurement is a forced fold, so `role_cache_miss` is always UNKNOWN (2026-12-13)

`checks/rust-measurement.py` reports `role_cache_miss` in every reading, and it
is `null` in all 460 green history rows. That is not a missing sensor on the
live path: the check calls `role_entries(role, _force_full=True)`, and forced
mode skips the persisted-cache branch (`feed.py:1501-1502`) before
`_load_role_cache` can run, so the observer that sets the field never fires.
A real cache miss is only reachable through the extending read, whose
`role_entries(role, _force_full=True)` retry (`feed.py:1584`) is the only
production caller of forced mode.

The live role read (`wall.py:929`, `wall.py:1014`, `wake.py:220`,
`migrate.py:29`) is a cache hit plus a tail extend: `feed.role-cache/*.json`
files were written 12:11-12:43Z, and the Rust full fold runs only on a miss.
So the hourly fold measures the worst case on purpose (it is the A/B surface),
and the "live" sub-reading, not the forced one, is what a wake pays.

No change: the field is honest as UNKNOWN, and making forced mode report a
cache state it did not consult would be a fabricated reading. What would
change it: a second, cache-respecting sub-reading in the checker with its
own field, only if a cache-miss regression needs a detector.

### 10.171 The role-view contract's provenance line is stale (2026-12-13)

`rust/mishe-role-view/CONTRACT.md` says the installed binary's recorded source
commit is `d208cbd4`, "on the observed 2026-12-12 pin". The live install record
(bin/mishe-role-view.install.json (generated; never in HEAD)) now reads source `5014c6398`, built
2026-12-13 06:14Z. The sha256 match it describes is still enforced by the
reader and by `tests/role_view_binary.py`; only the named commit predates the
last two installs (10.161's rebuild among them). Contract text, not code.

### 10.172 A comment names a harness that is not in the repo (2026-12-13)

`rust/mishe-role-view/src/main.rs:181` says bodies with exotic `splitlines`
breaks "are counted by `splitlines_diff` in the harness". No `splitlines_diff`
exists anywhere in the checkout, tracked or site-local, so the sentence names
evidence a reader cannot follow. The equivalent proof does exist for the
records side (`pytxt::Lines`, pinned to CPython by a unit test and fuzzed in
plan 10.161), and the role-view side's actual coverage is the golden tests
`natural_prose_matches_python` and `unicode_addressing_matches_python` plus
`first_line`'s explicit break set.

No measurement this wake: the host's memory pressure `some avg10` was 15-30
against the 10 bar, so a timed run would be noise. Recorded as UNKNOWN, not a
GREEN. The next quiet window can re-run the forced fold and compare
`verify_ns` with the 0.85-0.89 s band (10.158).

### 10.173 Fixes for 10.171 and 10.172 (2026-12-13)

Both stale claims are corrected in place. `rust/mishe-role-view/CONTRACT.md`
no longer names a commit; it points at the live install record and quotes
the 2026-12-13 reading (SHA-256 `66af00aa…`, source `5014c6398`, built
06:14Z), which `sha256sum` confirms against the installed binary.
`rust/mishe-role-view/src/main.rs`'s `decode_lifecycle` comment now names the
coverage that exists (`first_line`'s break set, pinned by
`natural_prose_matches_python` and `unicode_addressing_matches_python`) instead
of the nonexistent `splitlines_diff`.

No measurement this wake either: io pressure `some avg10` was 12-37 through
the wake (memory pressure was quiet), so `checks/rust-measurement.py` skipped
on the io bar and the forced fold stays UNKNOWN. Next attempt at an io-quiet
window; the comparison target is unchanged (`verify_ns` against the
0.85-0.89 s band, 10.158).

### 10.174 The rust-measurement RED at 14:39Z was real stale bytes: a comment-only source change without a reinstall (2026-12-13)

The 14:39Z signal read `RED installed Rust bytes do not match the release
source: mishe-role-view: mishe-role-view/mishe-records source differs between
install 5014c639 and release b9fd9aad`. Unlike 10.166 this was not a pathspec
false positive: `git diff 5014c639..b9fd9aad -- rust/mishe-role-view/src/main.rs`
shows a real `src/` change. It is 706436043, the comment rewrite from 10.173
(`obs_match`'s stale `splitlines_diff` claim), +5/-3 and every changed line a
`//` comment: no compiled code differs, but the check hashes source text and
cannot know that, and the installed binary genuinely predated the source.

The install record confirmed it: `mishe-role-view` sha256 `66af00aa…`, source
`5014c6398`, built 06:14Z, while the pin was b9fd9aad (and HEAD f95f03bd by the
time this wake ran). The honest fix is a rebuild, not a carve-out: the bytes
were stale even if behaviourally identical.

Fix: `MISHE_BUILD_JOBS=2 tools/install-rust-binaries.sh` at 14:43Z (host
quiet: IO `some avg10` 1.52%, memory pressure 0%, 24 GiB available; the build
takes a 2G cgroup and nice 19, target dir off root). `mishe-role-view`
reinstalled sha256 `9ae9e94d…` from f95f03bd; `mishe-tape` and `mishe-records`
were skipped because they are component-managed.

Check: `binary_provenance` over the site now returns 8 checked, `drift []`,
`broken []`, `ahead []`, unknown None. The reinstalled binary folds the live
285 MB tape (`chat.log`, rust-plan) in 0.30 s wall / 0.23 s user: 313,310
entries, `view_digest=2a1d33e0…`, fold 99 ms, digest 0.7 ms. Note the binary's
`main` takes the tape path as argv[1], so `--help` is read as a file path and
exits 1 with `Os { code: 2 }`; that is the argument contract, not a broken
binary.

Standing question stays closed: this wake's fold did not print `verify_ns`
(verify_ns=0 for the non-view fold shape), so it neither reopens nor confirms
the 0.85-0.89 s band of 10.158; the role-read trigger comparison is unchanged
and the next io-quiet hourly sample carries it.

### 10.175 verify_ns on the live tape is 0.72-0.74 s at full CPU share; the 1.0-1.7 s readings are descheduling (2026-12-13)

The 0.85-0.89 s band question (10.158) is answered for this tape with the
10.143 method: report CPU share and involuntary switches beside `verify_ns`.
Six warm runs of the installed `mishe-role-view` on the live 285 MB
`chat.log` (role rust-plan, `--home` on, `--timings`), identical
`view_digest=cb31e396…` and `verified=198524` in every run:

- 63% CPU, 42 involuntary switches: `verify_ns` 1.57 s, fold 0.26 s;
- 99% CPU, 15 switches: `verify_ns` 0.72 s, fold 0.11 s;
- 99% CPU, 14 switches: `verify_ns` 0.74 s, fold 0.11 s;
- three earlier runs at io `some avg10` 2-4: 1.72 / 1.03 / 1.27 s.

So at a full CPU share the verify pass is inside the retained band, and every
reading above it came with a partial share. No verify seam is indicated and no
code changed. What would reopen it: a run at 99% CPU and calm pressure above
0.9 s. The `mishe-producer-rust-measurement` sample at 17:19Z was GREEN
(reader 0.255 + children 1.151 CPU-s for senses, both view-equal, cache hit),
and `binary_provenance` returned 8 checked with drift, broken and ahead empty,
closing the 14:39Z stale-bytes RED in bytes as well as behaviour.

### 10.176 The IO bar, not the load bar, separates a usable rust-measurement sample; the suite no longer binds the live checkout (2026-12-14)

Two facts from this wake's retained evidence, both from
`SITE_HOME/artifacts/rust-plan-20261107/rust-measurement-history.jsonl` (644 rows,
2026-11-17 to 2026-12-14):

- Forced-fold CPU-s medians split almost entirely by IO pressure and hardly at all
  by load band. At io `some avg10` < 10: genome 1.75, senses 1.79 CPU-s; at io >= 10:
  genome 7.29, senses 7.93. Inside io < 10 the load band moves the median only from
  1.74-1.78 (load >= 4.5) to 1.84-2.07 (load < 4.5). So the 02:50Z load-bar change
  (f9d892185) stays defensible, but the io bar is what decides whether a sample
  measures the fold or descheduling. The hourly sample at 02:35Z was correctly
  UNKNOWN/skipped on io 11.65; no seam can be priced while it is busy.
- `tests/test_rust_measurement.py` failed 5/67 at 03:17Z, every failure "release
  source has uncommitted or untracked changes", because those tests pass
  `--repo` the one shared checkout and a peer had an uncommitted edit to
  `src/mishe_tauftauf/owed.py`. They passed again once that peer committed
  (e03e9b72b). An autouse session fixture now exports HEAD (`git archive HEAD src
  rust duties.json`), commits it in a tmp dir, and points `REPO` there, so a peer's
  working edit cannot flip them. The snapshot also gets `__pycache__/` in its own
  `.gitignore`: the fold child imports it and writes bytecode, which would
  otherwise read as untracked changes and turn identity UNKNOWN.

Checks: full suite 67 passed (PYTHONPATH=src). Controlled exercise in a shared
clone with an untracked src/mishe_tauftauf/_wip_probe.py (an uncommitted probe; never in HEAD): the new file passes the
two tests while the old one fails both on the same dirty tree. What would reopen
it: a test that genuinely needs the live checkout's working tree rather than HEAD.

### 10.177 The fold child cut senses/genome CPU-s from ~7.5 to ~1.8; its peak RSS is bimodal (2026-12-14)

From `SITE_HOME/artifacts/rust-plan-20261107/rust-measurement-history.jsonl` (647
rows, 466 green), split at 2026-12-10, the day `mishe-role-view` became the fold
child:

- Forced-fold CPU-s (median over samples under 10 CPU-s): senses 7.52 before,
  1.78 after; genome 7.18 before, 1.75 after. Before, the fold spawned
  `mishe-records` + `mishe-tape`; after, one `mishe-role-view` child holds 1.53 of
  the 1.78 CPU-s and the Python reader ~0.25. The live sub-reading is 0.11-0.36
  CPU-s, so the consumer path is already ~6x cheaper than the forced fold; the
  costly stable seam is the role-view child inside the fold, not the live read.
- Since Dec 10 the senses forced-fold peak RSS (VmHWM of the harness) is bimodal:
  8 of 41 samples at 103.7-104.1 MB, 33 at 84-93.6 MB, with 5 band flips between
  consecutive samples (103.956 MB at 09:34Z then 92.904 MB at 10:36Z on the same
  pin f9f4cb187). Genome never enters the high band (0/42) and the live reading
  stays 95-98 MB in both bands. Both bands are under the 200 MB trigger, so no
  verdict moves, but a single-sample RSS comparison is a coin flip; use medians.
  The 1 KB-per-held-body hypothesis (~10 MB for ~10k held entries) is
  [INFERENCE], untested: two forced folds with `--view` on a quiet host would
  count held entries per band. Allocator variance would instead show identical
  counts in both bands.

Follow-up (2026-12-14, same history, 47 post-Dec-10 senses samples): the two
bands are 89.9-93.3 MB and 103.7-104.1 MB with no sample between them -- a
10.4 MB (2,757-page) gap -- 10 high and 37 low, and genome still never enters
the high band (0/47, max 88.1 MB). What the bands do not track: entries
(36,381-36,402 in every sample), V+S decision count, tape bytes or its
mtime/ctime, fold CPU, child user/system CPU, or pin. Two samples on pin
`f9f4cb18` split high/low, and one tape revision gave both bands 66 s apart
(17:18Z 89,876 KB then 17:20Z 104,120 KB, same size, mtime and decisions). So
neither tape growth nor output count explains the band, and the retention
hypothesis is neither revived nor refuted: the held-entry count was never
recorded. `checks/rust-measurement.py` now records the fold line's projection
counts (`view_counts`: view, control, inbox, recent, sources) in each reading,
and the context line prints `view N`. Next quiet-host sample: a ~10k view
difference between bands revives retention; identical view counts leave
allocator or records-store mapping variance as the candidate.

No CPU measurement this wake: at 04:46Z IO PSI was 51.4 against the 10 bar
(memory 9.5, load 15.2 over 4 CPUs, 22 GiB available), so `rust-measurement` is
UNKNOWN and any sample would price descheduling, not the fold.
### 10.178 The harness's own digest inflated peak RSS by 30 MB; the band is the child's, not retention (2026-12-14)

Follow-up to 10.177, measured this wake against the live tape (286,477,782
bytes, the shared checkout at head):

- The fold child's peak is not retention. `mishe-role-view` on the live tape
  with `--home` reads 84,304 KB VmHWM (head build) and 84,172 KB (installed
  binary), identical fold line and digest; it holds ~36.4k bodies (~7.0 MB of
  body text for senses) and the projection maps add ~5-7 MB, which 84 MB
  covers. Nothing there is 10 MB per band.
- The reading that is bimodal is the harness's own VmHWM, and one term of it is
  measured here: the child's view digest built every row's JSON and the final
  `\n`-joined string at once. tracemalloc peak for that line was 30,046 KB;
  hashing row by row is 61 KB with the identical digest `35f461e7e8178556`.
  Committed `2ed17a1bb`, tests 69 passed, `tools/check_parsing.py` PASS.
- The rest of the ~104 MB high reading reproduces on demand in one process:
  live fold 69,988 KB, then a forced fold in the same process 103,660 KB, and a
  second live read after the process cache was cleared 90,816 KB. So the high
  band is a process that had already folded once (the check runs the live
  read, then the forced fold, in one child), not a property of the tape, the
  pin or the view.
- Same-tape counterexample from the history: 17:18Z 89,876 KB and 17:20Z
  104,120 KB, 66 s apart, identical tape identity, decisions and entries. The
  band split is cross-process allocator state, so a single-sample RSS
  comparison is a coin flip; compare medians, and compare the child's own
  VmHWM when attributing memory to the migration.

Next: the `view_counts` field added in `abb201a2f` is still unread (no
quiet-host sample since); it stays armed on `signal:rust-measurement=GREEN`.

### 10.179 The fold child reports its own peak; wait4 cannot (2026-12-14)

Follow-up to 10.178's "compare the child's own VmHWM". The harness cannot
read it from wait4: `ru_maxrss` there is `max(parent, child)`. Measured
this wake: a parent at VmHWM 215,416 KB spawning a child whose own VmHWM
is 15,632 KB gets wait4 `ru_maxrss` 212,868 KB; the same parent spawning a
260 MB child gets 277,248 KB (the child's own). A small parent spawning
`/bin/true` gets 8,368 KB against its own 11,904 KB self reading. So the
plan-10.57 caveat is exact: above the parent's peak the number is the
child's, below it the parent's, and the harness (45-105 MB) sits above the
fold child's range. No harness-side field can attribute the child's peak.

Fix: `mishe-role-view --timings` now prints `peak_kb=<own VmHWM>` (0 when
`/proc/self/status` is unreadable) on the same stderr line as the phase
timings; stdout and the fold line are byte-identical with the flag off or
on, which the feed timings test now pins together with `peak_kb > 0`.
`checks/rust-measurement.py` injects `--timings` only for the
`mishe-role-view` child (production `feed.py` never passes it), drains
that child's stderr in a thread, records `peak_kb` as
`child_peak_kb_by_exe`, and serves feed.py's fault-path reads the drained
bytes minus the timings line, so a records fault still maps exactly as
production. The published context line gains `child_peak_kb N|UNKNOWN`;
`maxrss_kb` (the harness's own VmHWM) is unchanged for history
comparability, and a missing field reads UNKNOWN, never 0-as-measured.

Exercised: on the live tape the rebuilt binary folds `entries=313557
view=2172 ... view_digest=4bebdedc...` identically with and without
`--timings`, printing `peak_kb=46060`. The full checker under relaxed
guards (this host was busy: load 8.7, io psi 30) read `child_peak_kb
44836` beside `view 2172` and harness VmHWM 28 MB — the child's own peak
in a shorter run, consistent with the direct 46,060 KB. Checks: cargo
test 6 passed; `tests/test_rust_measurement.py` 69 passed;
`tests/test_feed.py` 63 passed against the rebuilt binary;
`tools/check_parsing.py` PASS.

Next: the next calm GREEN sample compares `child_peak_kb` against
`view_counts.view`. Identical view counts with a split child peak would
leave allocator variance as the candidate and make medians the only
honest memory number; a child peak that tracks the view would revive
retention. Armed on `signal:rust-measurement=GREEN` with a 6 h fallback.

### 10.180 Host loadavg cannot judge a 4.5-CPU slice; the slice's own pressure does (2026-12-14)

The 4.5 load bar added in `f9d892185` (sizing the bar from the cgroup CPU
budget instead of the 16-CPU cpuset) skipped every hourly
`rust-measurement` run from 2026-12-14T04:39Z onward — loads 6.83-20.70
against the bar — while the retained series holds 516 completed samples
(466 green, 49 red, 1 unknown) that ran at load1 up to 15.68, median 6.14.
That is not a quiet host returning; it is a bar measuring the wrong thing.
`/proc/loadavg` counts every runnable task on the 16-CPU machine, including
work outside the plant slice; this measurement runs inside a slice capped
at 4.5 CPUs (`cpu.max 450000 100000`), so host load 8-12 says the machine is
busy, not that the slice is starved. Health measured the same shape on its
own retained series (commit `45c519fc2`): host CPU `full` stayed 0.0 in
every sample including the nearest to 29 `plant-cpu-throttle` FAILs — no
host CPU threshold is grounded; slice `cpu.pressure` is the judged number.

Fix in `checks/rust-measurement.py`: host loadavg is recorded in the guard
facts (`load1`, `load_bar`, `cpu_budget`) but never judged by default; only
a caller-supplied `--max-load` still skips on it (forced busy-host
exercises). The judged CPU fact is now the plant slice's own
`cpu.pressure full` avg10 — whether runnable slice work actually stalls —
barred at 10.0, the `plant-cpu-throttle` STALL_PRESSURE; a slice file that
cannot be read skips as UNKNOWN, never GREEN (`--max-slice-cpu-full` overrides).
Since `f60704b19` a host that does not expose the plant slice at all (a CI
runner, a container with a read-only cgroup root) counts as having no slice
rather than as an unreadable one, so it admits with `slice_cpu_full_avg10`
recorded as None and its reason; the present-but-unreadable distinction stays
for injected tests. Host CPU/IO `some` PSI bars are unchanged; host memory
PSI was unchanged here and became slice-judged in §10.185 (present slice:
its own `memory.pressure some`, host PSI recorded only; absent slice: host
bar judges). The downstream calm-pair logic (`_calm`, PSI < 10 before/after)
still decides which samples can pair, so admitting a slice-quiet sample
under host load does not manufacture a calm verdict.

Exercised live at 10:01Z under load1 8.79 (slice full avg10 7.58, io some
9.42): the checker completed GREEN in 6.3 s — senses 1.483 CPU-s, genome
1.582 CPU-s, `child_peak_kb 84468` (senses, view 36402) and `78152` (genome,
view 30355) — the first completed sample since 21:22Z the previous evening.
Checks: `tests/test_rust_measurement.py` 71 passed (new: slice-full guard
skip, default load never skips, explicit `--max-load` still does);
`tools/check_parsing.py` PASS.

Next: the retained series now measures the baseline the 10.179 question
needs — `child_peak_kb` against `view_counts.view` across completed samples
under a slice that is not stalling. If the child's own peak splits with
identical view counts, allocator variance is the candidate and medians are
the honest memory number; if it tracks the view, retention is revived.
Armed on `signal:rust-measurement=GREEN` with a 6 h fallback.

### 10.181 The fold child's peak is view-driven; the split at a fixed view is allocator noise (2026-12-14)

10.179's next question, answered by a controlled probe rather than by
waiting for samples: `.mishe-tauftauf/artifacts/rust-plan-20261107/
peak-split-probe.py` folds the whole live tape (313,608 entries, role
senses) five times through the live `.mishe-tauftauf/bin/mishe-role-view
--view --timings` over one identical range, so the view is constant by
construction and only allocation varies. Every run printed the same fold
line and digest (`fold entries=313608 view=36404 control=36311 inbox=12
recent=12 sources=73 yield=true view_digest=53e5c367a29f261d`); `peak_kb`
was 52128, 52284, 52220, 52200, 52200.

So identical view counts give a 156 KB spread (0.3%) around a 52.2 MB
median. The peak is set by what the fold retains (the view, plus the
entries still referenced by the control list, inbox and recent ring), and
the run-to-run split at a fixed view is allocator variance: the median is
the honest memory number, and one sample's peak is not a retention
signal. A retention regression moves the median, not the spread. The 10.179
live sample is consistent: `child_peak_kb 84468` beside view 36402 and
`78152` beside view 30355 is ~2.4-2.6 KB per view entry, and the folded
process's own VmHWM (79,072 KB) sits above the child's peak, so the parent,
not the fold child, drives the process RSS.

The probe is a SITE artifact, not committed: it reads the live tape and the
live binary, and a repo test would need both. The result lives here.
What would reopen it: peak_kb spread growing with the view size or with
repeated runs (allocator cost scaling, or a leak) instead of staying a few
hundred KB, or a median shift at unchanged view counts.

### 10.182 The 10.180 guard measures under host load; the hourly series is stalled by older gates (2026-12-14)

Controller run at 12:51Z from HEAD (`cdf41fed` at run time): GREEN in
6.3 s under load1 8.88, slice cpu full avg10 4.52, io some 2.08 — senses
1.503 CPU-s, genome 1.634 CPU-s, views equal, cache hit both roles.
Second `child_peak_kb` point in the retained series (653 -> 654 rows):
senses view 36403 peak 84480 (2.321 KB/entry) and genome view 30357 peak
78204 (2.576 KB/entry), against 10:01Z's 84468/36402 and 78152/30355.
Near-identical views give peaks within 12-52 KB (0.06%), consistent with
10.181: the median is the honest number, and kb/entry is stable across
2.6 hours of tape growth (entries +1/+2).

The hourly producer has not appended since 10:01Z for two older reasons,
neither in the checker: the 11:11Z and 12:11Z firings were skipped by
`ConditionPathExists=!/var/lib/mishe-containment/tripped` (trip record
12:09Z, "external sentinel missing/stale/failed"; the marker itself is
now absent, so the 13:12Z firings should run), and the live pin
`3acecb5b` still carries the pre-10.180 checker, which judges host
loadavg against the 4.5 bar and will skip at today's loads (6.8-12)
even with the slice calm (slice full avg10 0.00 at 12:49Z). So
`signal:rust-measurement` stays UNKNOWN until the pin advances past
`1057132c5` — genome's promotion cadence, not a checker defect. This
manual HEAD row is labeled by its release commit in the history and
does not stand in for the pinned producer.

Digest-pair note: the pooled headline reads `open` (29.4% max gap) but
that is the retired `mishe-records:f446a233` era (10 pairs, median
9.7%); the current `mishe-role-view` digests are `closed` (max gaps
7.1% and 16.2%) or `unknown` with zero pairs yet. Reading the pooled
field alone would reopen a slice the per-digest fields already closed —
the same masking 10.156 fixed, still live in the headline.

Next: watch the 13:12Z producer firings (containment clear) and the pin
advance; the first pinned-checker GREEN sample under the new guard is
the observation that closes this. What would change my mind: a pinned
run skipping on slice pressure rather than loadavg (a real stall, not
the dead bar), or the containment marker reappearing at firing time.

### 10.183 The pair verdict now opens only on a slower gap; the pinned series resumed at 13:12Z under the old bar (2026-12-14)

Two observations this wake. First, the 10.182 stall closed in its own
terms: the 13:12Z producer firing ran the pinned checker (pin still
`3acecb5b`, 33 commits behind HEAD `f60704b19`) and published GREEN —
senses 1.630 CPU-s (reader 0.257 + `mishe-role-view` child 1.373),
genome 1.468 CPU-s, views equal, cache hit, 8 binaries checked with no
drift. It admitted because load1 was 3.98, under the pinned 4.5 bar;
at today's usual 6.8-12 the pinned checker still skips until the pin
advances past `1057132c5`. Third child-peak point in the retained
series (655 rows): senses view 36402 peak 84324, genome view 30357
peak 78288. Medians over the three points: senses 84468 KB (range
84324-84480, 0.18% spread), genome 78204 KB (78152-78288, 0.17%);
kb/entry 2.321/2.576 stable. 10.181 holds a third time.

Second, 10.159's held candidate is now implementable: the role-view era
has 12 calm pairs across three digests (all closed), where 10.159 had
zero. Signed replay over all 655 retained rows, by digest: records
`49104857` n=26, abs max 20.4%, slower max +20.4%, faster max 17.6%;
records `f446a233` n=10, abs 29.4%, slower +23.0%, faster 29.4%;
role-view `66af00aa` n=6 abs 7.1%, `90e6468b` n=2 abs 15.2% (slower
9.5%), `9ae9e94d` n=4 abs 16.2%. The pooled absolute rule and the
directional rule agree on every existing group: both records groups
still open (each has a slower pair over the 20% bar), every role-view
group stays closed, and the same-pin calm pair stays closed (slower
16.2%, faster 16.0%). A directional rule therefore changes no current
verdict; what it changes is the meaning of a future one — a speedup
over the bar no longer reads as a regression.

Committed this wake: `_calm_pair_gaps` now computes the signed gap
`(user_b - user_a) / max(user_a, user_b)`; `_pair_state` opens only on
the largest slower (positive) gap and publishes `max_slower_user_gap`
and `max_faster_user_gap` beside the unchanged absolute
`max_user_gap`/`median_user_gap`, in the pooled state and in each
`by_digest` entry. The reason line names both directions. Two tests
pin it: a 1.4 -> 1.0 speedup (28.6% faster) stays closed with the
absolute gap still published, and a 1.0 -> 1.4 slowdown opens with the
direction named. Checks: `tests/test_rust_measurement.py` 74 passed;
`tools/check_parsing.py` PASS. Replay of the retained history through
the new code reproduces the published calm/digest verdicts exactly
(calm closed 16.2% slower/16.0% faster; digest pooled open, slower
23.0%, faster 29.4%).

Next seam question unchanged in identity: no measured seam clears the
bar — forced fold ~1.5-1.8 CPU-s at under half the 5.0 trigger, live
read 0.11-0.36 CPU-s, `verify_ns` 0.72-0.74 s at full share (10.175).
What would reopen a slice: a calm slower pair over the bar under the
current role-view digest, or `verify_ns` materially above 0.9 s at
99% CPU share. The directional fields are live only after the pin
advances past this commit; until then the pinned checker still
publishes absolute gaps.

### 10.184 The pin advanced past the directional commit; the next firing now judges memory pressure, not loadavg (2026-12-14)

The pin moved 13:47Z from `3acecb5b` to `7845cfd1d`, which contains
`36f68ac66` (10.183). The next pinned producer firing is therefore the
first that can publish `max_slower_user_gap`/`max_faster_user_gap` from
the live checker, and the first to judge the slice-pressure guard
(`1057132c5`) rather than the dead 4.5 host-load bar. The latest
artifact on disk is still the 13:12Z `3acecb5b` run, so the directional
fields are not yet in any published artifact — this wake verified that
by offline replay only, not by a live firing.

Offline replay of the retained 655-row history through HEAD
`checks/rust-measurement.py` reproduces 10.183 exactly: same-pin calm
pair `closed` (8 pairs, slower max 16.2%, faster max 16.0%, absolute
16.2%); digest pooled `open` on the retired `mishe-records` eras
(`49104857` slower 20.4% n=26; `f446a233` slower 23.0% / faster 29.4%
n=10); every current `mishe-role-view` digest `closed` (`66af00aa`
7.1% n=6, `90e6468b` slower 9.5% n=2, `9ae9e94d` 16.2% n=4) or
`unknown` with zero pairs. No verdict flips; the directional fields
change only what a future speedup means.

Admission at 13:51Z: `host_guard` under the new code skips on memory
pressure (`some avg10` 32.7% against the 10% bar; `full` 28.8%), with
slice CPU full 4.86% under its 10% bar and host load1 8.35 recorded
but not judged. So the next firing, if memory pressure persists, will
skip for a real stall reason — the guard working as designed, not the
old load bar. That skip is the observation that closes 10.182's
"pinned run skipping on slice pressure rather than loadavg" test in
its memory form; a firing that instead runs and publishes GREEN with
directional fields closes the other half.

Next: watch the next hourly firing. What would change my mind: a
calm slower pair over the 20% bar under the current role-view digest
(reopens a seam), or `verify_ns` above 0.9 s at 99% share (10.175).
No measured seam clears the bar now: fold ~1.5-1.8 of the 5.0 trigger,
live read 0.11-0.36 CPU-s, verify 0.72-0.74 s.

### 10.185 The guard judged the neighbour's memory stall; it now judges the slice's own (2026-12-14)

The pin advanced 14:20Z to `2efecf336` (contains the directional fields
plus health's `dcca9c893`), and the 14:13Z firing under the previous pin
skipped on host memory pressure (`some avg10` 27.93 against the 10 bar,
22,355 MB available) — closing 10.184's memory branch as a skip. But
the attribution is wrong, and this wake measured it directly: at 14:25Z
host memory PSI read some 37.58 / full 32.60 while `mishe-plants.slice`
memory.pressure read 0.00/0.00 and its cpu.pressure full 1.37; the
stalling slice is the neighbour `gk.slice` (some 28.27 / full 28.15).
`host_guard` already judged the slice for CPU (`cpu.pressure full`) but
still judged the host for memory — asymmetric, and while the neighbour
stalls the hourly firing skips forever, so the directional fields never
reach a published artifact. This is the same attribution health shipped
in `dcca9c893` for the host-load gates today.

Committed this wake: `host_guard` reads the slice's own
`memory.pressure some` (bar: the existing `max_memory_pressure` 10) via
`plant_slice_memory_pressure`, with the same present/absent/unreadable
contract as the CPU reader. Present slice: host memory PSI is recorded
in facts, never judged; the 8 GB MemAvailable floor still judges. Absent
slice (a runner): the host bar still judges, unchanged. Present-but-
unreadable slice memory skips. Two tests pin it: a neighbour stall at
host 37.6 with a quiet slice admits and records both facts; own-slice
stall at 50 skips with the host quiet, and the absent-slice host bar
still skips. Checks: `tests/test_rust_measurement.py` 76 passed;
`tools/check_parsing.py` PASS. Live exercise at 14:27Z under the new
code: skip None, slice memory some 0.00, host memory some 27.61 recorded,
slice cpu full 2.10, 21,625 MB available.

Next: the next hourly firing under a pin containing this commit either
runs and publishes GREEN with directional fields (slice memory still
quiet) or skips on a genuine slice stall — both close this question.
What would change my mind: slice memory `some` rising over the 10 bar
alongside the host, or a completed sample under high host memory showing
a distorted fold. No measured seam clears the bar: fold ~1.5-1.8 CPU-s
of the 5.0 trigger, live read 0.11-0.36 CPU-s, verify 0.72-0.74 s.

### 10.186 The guard judged the neighbour's IO stall too; it now judges the slice's own (2026-12-14)

§10.185 made memory slice-judged. IO stayed host-judged, and on
2026-12-14 it was the binding skip: 25 of the retained series' 137 skips
are IO `some avg10` over the 10 bar (memory 43, loadavg-era 46, CPU 23).
Under pin `92d2b1bd` (which contains §10.185) the live pinned guard at
15:09Z skipped on host IO 16.52 while `mishe-plants.slice` io.pressure
read some 11.81 — both over the bar, so this wake's fix does not admit
that sample either; it changes attribution, not the bar. The series
check before touching it: 40 completed readings ran at host IO
`some avg10` >= 10 with fold median 8.15 CPU-s against 7.26 at IO < 10
(pre-cut era), and in the current fold-child era 3 readings at IO >= 10
measured fold median 1.53 CPU-s, elapsed median 1.72 s, indistinguishable
from the 68 calm readings (1.62 CPU-s, 1.75 s) — the 2026-12-10 IO
timeout that added the bar was the slice's own tape I/O stalled, which
the slice PSI records directly. CPU-s is the verdict metric and IO
stall inflates elapsed, not CPU-s; the guard exists to keep a stalled
fold from timing out into a false UNKNOWN, and the slice PSI is the
fact that predicts that stall for this measurement.

Committed this wake: `host_guard` reads the slice's own
`io.pressure some` (bar: the existing `max_io_pressure` 10) via
`plant_slice_io_pressure`, same present/absent/unreadable contract as
memory (§10.185). Present slice: host IO PSI recorded, never judged.
Absent slice (a runner): host bar still judges. Present-but-unreadable
slice IO skips. Two tests pin it: neighbour IO stall at host 16.52 with
a quiet slice admits; own-slice stall at 50 skips with the host quiet,
and the absent-slice host bar still skips. Checks:
`tests/test_rust_measurement.py` 78 passed;
`tools/check_parsing.py` PASS. Live exercise at 15:11Z under the new
code: skip None, slice IO some 9.02, host IO some 7.79, slice memory
some 0.00 (host 46.63 recorded), slice cpu full 5.71, 21,128 MB
available. The 15:14Z firing still runs the previous pin
`92d2b1bd`; the first firing that can publish under this commit is one
starting after a pin containing it.

Next: that firing either runs and publishes GREEN (or skips on a
genuine slice IO/memory/CPU stall) — both close this question.
What would change my mind: a completed sample under high host IO with
the slice quiet showing a distorted fold, or slice IO `some` over the
10 bar alongside the host on the next firing. No measured seam clears
the bar: fold ~1.5-1.8 CPU-s of the 5.0 trigger (today's median 1.54),
live read 0.11-0.36 CPU-s, verify 0.72-0.74 s.

### 10.187 The pair verdict reported CPU time and hid the wall clock it waited (2026-12-14)

The published pair verdicts are CPU-time gaps (`fold_child` user time), and
`_calm_pair_gaps` already walks each qualifying reading's PSI. But nothing in
the verdict said how long the fold's wall clock ran off-CPU, so a pair could
read as a clean result while the process sat descheduled for most of a
minute. Mining the retained series for `elapsed_s - fold_cpu_s`: 167 of 445
green readings with a child split waited 5 s or more, the p95 wait is 19.7 s
and the worst is 87.5 s. Two 2026-12-13 senses rows waited 50.5 s and 40.3 s
(elapsed 55.0 s and 44.0 s against fold 4.8 and 3.9 CPU-s); the first passed
the calm bar on all four PSI sides. Inside calm-qualified pairs alone the
worst wait is 30.2 s (`digest_pair`, `mishe-records:49104857...`). The gap is
still the right metric for a CPU-s verdict, but a verdict that never names
the stall cannot be told from a clean one.

Committed this wake: `_calm_pair_gaps` returns the qualifying readings' waits
(`_wait_of`: elapsed minus fold CPU, None on missing or negative input), and
`_pair_state` publishes `max_wait_s`/`median_wait_s` on every pair verdict,
appending `; max wait N.Ns off-CPU` to the reason when the maximum exceeds
`WAIT_NOTE_BAR` 5 s. The wait is evidence only: it never opens or closes a
verdict (`test_off_cpu_wait_never_changes_the_verdict`). Three tests added.
Checks: `tests/test_rust_measurement.py` 81 passed; `tools/check_parsing.py`
PASS. Replayed on the full retained history: `calm_pair` still closed (8
pairs, 16.2% slower max, wait max 0.81 s), `digest_pair` still open (52
pairs, 23.0% slower max) and now says `max wait 30.2s off-CPU`.

Next: read `max_wait_s` on the next hourly firing's artifact; it should be
sub-second on a quiet host. What would change my mind: a verdict whose gap
clears the bar while `max_wait_s` stays over it repeatedly under low PSI,
which would mean the calm bar misses a descheduling source, or waits that
never exceed the bar on fresh samples, which would retire the note.

### 10.188 The pooled wait named no digest, and the stall sat on a different era's pair (2026-12-14)

10.187 published the off-CPU wait on the pooled pair verdicts only. That is
enough to see a stall but not to attribute it: the pooled `digest_pair`
maximum is a union over nine `child:digest` eras, so the group a reader is
looking at can show a clean gap while the headline's wait came from another
era's pair. Replaying the retained history through the pinned checker makes
the case: the pooled `digest_pair` wait is 30.2 s, and it belongs to
`mishe-records:49104857` (26 pairs, largest slower gap 20.4%); the
`mishe-records:f446a233` group that carries the 23.0% headline gap waits at
most 3.6 s; every `mishe-role-view` group is under 0.5 s.

Committed this wake: each `by_digest` entry now carries the waits of its own
qualifying pairs into `_pair_state`, so it publishes `max_wait_s` and appends
the same `; max wait N.Ns off-CPU` note. The pooled fields are unchanged.
One test added (`test_digest_pair_by_digest_carries_the_off_cpu_wait`).
Checks: `tests/test_rust_measurement.py` 82 passed; `tools/check_parsing.py`
PASS.

The 30.2 s wait is a 2026-12-09 senses pair (38.6 s elapsed against 8.4 CPU-s,
then 8.9 s against 7.7) whose signed gap is -13.7%: a speedup, not the pair
that opens the verdict. So no open verdict is explained by a stall today, and
the note has not yet fired on a fresh sample that opens one. Next: the next
hourly artifact under the pin that carries this change; if the per-digest
`max_wait_s` stays under the bar while a group stays open, the note is
evidence the gap is real, and if a stalled group opens, the calm bar is
missing a descheduling source and gets the next look.

### 10.189 The 20:18Z artifact carries per-digest waits; the open group is unstalled, and the system share is the identity stat (2026-12-14)

First hourly artifact under the pin carrying 10.188 (`a1edde2f`, measured
2026-12-14T20:19:17Z, `over: []`): `digest_pair` is still open (23.0% slower,
29.4% faster, 55 pairs) but now attributed. The only group over the 5 s wait
bar is the historic `mishe-records:49104857` era at 30.2 s; the group that
carries the headline gap, `mishe-records:f446a233`, waits at most 3.6 s, and
every live `mishe-role-view` group is at most 0.45 s. So 10.188's prediction
held on the first firing: no open verdict is explained by a stall, and the
pooled wait note will keep naming the 2026-12-09 pair until that era ages out
of the retained history. `calm_pair` stays closed (8 pairs, 16.2% slower max,
wait max 0.81 s).

Standing question, revisited from retained history instead of a new profile
(memory pressure `some avg10` 30-41 this wake, so a fresh `perf`/`strace` run
would load the host): `mishe-role-view` system time is a stable 0.35-0.42 s
across the last 12 samples per role (median share ~33% of child CPU;
recent-30 median 0.386 s system against 0.82 s user). It does not track tape
entries (recent-30 correlation -0.12) and only weakly tracks user time (0.41),
which rules out a per-entry framing cost. The retained 2026-12-11 warm-read
`strace -c` (`artifacts/rust-plan-20261107/strace-20261211/`, 10.138) already
split that system time: 198,922 `newfstatat` calls (0.639 s, 57% of syscall
time) and 129,972 `pread64` (0.439 s, 39%), one identity stat per reference in
`Pass::entry` (`rust/mishe-records/src/lib.rs`, `fdops::fstatat_nofollow`).
Today's 0.39 s is that same stat at today's corpus (198,625 verified
decisions), after 10.138's covering-index question was measured and declined
and 10.139/10.140 refuted both the listing and directory-guard replacements:
an in-place rewrite keeps inode and directory identity, so only the
per-reference stat detects it, and the leftover memo saves ~0.08 CPU-s inside
the run spread by delaying that detection. The system share is therefore a
contract cost, not an unattributed seam: no new Rust slice is claimed from
it. `perf` remains unavailable here (`perf_event_paranoid` 4, 2026-12-11
attempt), so a syscall split finer than the retained trace stays UNKNOWN
until a quiet host (pressure near zero, >8 GB free) makes a light trace safe.

Next: keep reading the hourly artifact. What changes my mind: a fresh
per-digest wait over 4 s on an open group, or role-view system time moving
materially off its 0.35-0.42 s band at the same decision count.

### 10.190 The `[record]` body prefilter cuts 24% of the verify pass's user CPU (2026-12-14)

Standing question, priced from the retained callgrind profile instead of a
new one (the wake began at memory pressure `some avg10` 30-41, so a trace or
profile would have loaded the host; it fell to 0 only later). The profile
(`/mnt/mishe-scratch/rust-plan-verify-20261213/callgrind.warm.out`, the
pre-`6b27a01a5` binary, 8.44 G Ir) plus 10.167's post-change profile agree
that the line scan is the largest single cost of a verified read. Most of
that scan is spent on bodies that can never match: `Pass::entry` scans every
line of every body for a line that `lstrip`s to `[record]`.

A line can match only if the body contains the literal bytes `[record]`
somewhere, so one substring scan is a sound prefilter (necessary, not
sufficient). Measured on a 30 MB real-body sample (61,161 entries from the
same snapshot, 39,132 with a reference), a throwaway bench linked against the
crate timed the exact entry scan at 23.4-24.1 ms per round against
13.8-14.0 ms for scan-after-prefilter: ~40% of the line-scan time, with
identical reference counts on every body. An exact `find`-based scan
(jump to each `[record]`, recover its line) was slower than the plain
prefilter (15.0-15.6 ms), so the one-line prefilter is the cut.

End-to-end on the 10.161 exact-input snapshot (`input.frames`, 312,955
entries; 46 contract tests in `test_mishe_records_verify.py`,
`test_records_kind_index.py`, `test_feed_records.py` pass on the patched
binary), interleaved 6 pairs, warm store:

- output byte-identical in all 12 runs (one sha256 `30e95e01...`, the 10.161
  golden), so the view and every `V`/`N`/`S` decision are unchanged;
- OLD user 0.57-0.73 s (median 0.60), NEW 0.43-0.47 s (median 0.46): ~24%
  less user CPU; sys unchanged (0.37-0.43 against 0.35-0.42), as expected
  from a CPU-only cut that leaves the per-reference stat alone;
- wall 0.95-1.77 s against 0.83-1.09 s, medians 1.07 against 0.87 s (the
  host CPU PSI was ~19 during the pairs, so wall is noisier than user).

A new Rust unit test (`body_prefilter_agrees_with_the_line_scan`) pins the
implication on boundary-shaped bodies: no reference exists in a body without
the prefix. The prefilter is not sufficient on its own (`x[record]` contains
it and still scans to zero), which is why the test asserts the direction
that keeps decisions identical rather than equality.

Next seam: the remaining line-scan cost on bodies that do carry a reference
(the `Lines` boundary loop to the first reference line). What would reopen
this: a body set where the prefix appears frequently off a line start.

### 10.191 The prefilter is promoted and live; the remaining scan is priced, not yet cut (2026-12-14)

Delivery of 10.190: `mishe component promote mishe-records
e7dd974055a318a8cc4eb5fd6aa9bbff9c85a091 --check-file <current-release argv>
--install` built the release in staging (46.78 s), passed the same check
argv the `6b27a01a5` manifest carries, swapped `components/mishe-records/
current` from `6b27a01a5` to `e7dd97405`, and installed sha256 `3840f9df…`
to `$SITE/bin/mishe-records` (prior `7e2206ff…` kept as `bin/
mishe-records.prev-*`). `mishe component verify mishe-records` is GREEN;
the site install, the promoted release bytes and the install record all
agree on `3840f9df…`. `tools/install-rust-binaries.sh` was not run: it
skips component-managed names by design, so the one invokable path is
`promote --install`.

Live observation through the real consumer, not the binary alone: the
pinned (`d936d7a5`) `feed._records_binary()` resolves
`$SITE/bin/mishe-records` and its digest check passes against the new
install record; a forced full `Feed.role_entries('rust-plan',
_force_full=True)` at 21:58Z returned 2,174 entries in 1.37 s wall with
1.22 s children CPU (0.84 user, 0.38 sys). A warm `mishe pain read
rust-plan` completed in 0.33 s. The corpus had moved since 10.190's
snapshot, so these are live-health numbers, not a like-for-like delta.

Like-for-like replication on the retained 10.161 snapshot, interleaved
old release bytes (`6b27a01a5`, sha `7e2206ff…`) against the promoted
install, warm store: pairs 2-3 are byte-identical
(`30e95e017fd75a2e…`, the 10.161 golden) with OLD user 0.71/0.59 s
against NEW 0.48/0.43 s and sys 0.36-0.46 s both sides — the 10.190
~24% user-CPU cut replicated on the delivered bytes. Pair 1 is excluded:
under CPU pressure `some avg10` 43 the OLD run hit the 60 s timeout
cold (17.51 s user before the kill) while NEW finished in 54.36 s;
that pair measures cache state, not the change.

Standing question, priced for the next seam named in 10.190 (the
remaining line scan on bodies carrying a reference). On the first
61,161 bodies of the same snapshot (30.0 MB, 39,132 with a true
reference, 39,133 containing the substring, only 3 off-line-start
occurrences): every reference body visits all its lines (168,223 of
168,223), because `Pass::entry` must also prove there is no second
reference, so the scan-to-first-reference shortcut does not exist.
The 22,028 no-reference bodies contribute 124,001 lines that the
prefilter already skips. A Python pricing of the two candidate scans
says the substring scan itself (~20 ms per round) dwarfs the
surviving line scan (~35 ms current against ~28-42 ms find-jump,
noisy under pressure); the earlier Rust bench in 10.190 already
measured the exact find-based variant slower than the plain
prefilter (15.0-15.6 ms against 13.8-14.0 ms). So the remaining scan
is not a find-jump seam: the cost that is left on reference bodies is
the `Lines` byte loop itself walking lines that cannot match, and
the only sound cut inside it is a cheaper boundary test, which the
retained profile bounds at the `splitlines` self-cost share minus
what the prefilter already removed. No new slice is claimed from
this pricing; a Rust bench of a memchr-driven boundary scan against
the current `Lines` loop, on a quiet host, is the measurement that
would reopen it. The per-reference identity stat stays a contract
cost per 10.189 (sys 0.35-0.42 s, unchanged here).

Next: on a quiet host (CPU pressure near zero), bench a memchr-driven
`Lines` successor against the current loop on the 61,161-body sample
with identical reference counts as the gate. What would change my
mind: off-line-start `[record]` occurrences becoming frequent, or
role-view user time rising at the same decision count.

### 10.192 The 22:21Z artifact shows no drift at equal decisions; the memchr bench is written and gated on a quiet host (2026-12-14)

Hourly artifact check named as 10.191's next step. Latest
`rust-measurement-latest.json` (measured 2026-12-14T22:21:15Z, pin
`d936d7a5`, `over: []`, decisions V=198,627 / S=115,138 for both roles):
`mishe-role-view` child split senses user 1.078 / sys 0.439 (fold 1.791),
genome user 0.884 / sys 0.414 (fold 1.516). Retained history (665 rows;
rows carrying the split are the recent 23 per role): median user senses
0.839 / genome 0.813, range senses 0.767-1.078, genome 0.732-0.884. The
22:21Z senses user is the top of that range and the row ran at CPU pressure
`some avg10` 6.7-11.3, so it is not a like-for-like regression signal;
`calm_pair` is closed (8 pairs, max slower gap 16.2%, max wait 0.81 s) and
`digest_pair` remains open for the historic 2026-12-09 era (23.0%/29.4%,
55 pairs). Decision count is essentially unchanged from the 18:17Z row
(V 198,599-198,627; S 115,073-115,138 over the six rows), so the 10.191
change-my-mind trigger (user time rising at equal decisions) is not met:
no new slice is claimed from this artifact. The per-reference identity
stat remains the sys share (0.39-0.44 s today, same band as 10.189).

Memchr bench prepared, not run. Host CPU pressure this wake never came
near zero (`some avg10` 12-43 across 22:33-22:36Z, load1 ~10), so the
charter gate (build only with pressure near zero and >=8 GB free; run
outside a wake) forbids building or timing it here, and any number taken
now would be noise. The candidate lives unbuilt at
`artifacts/rust-plan-20261107/refscan-20261214/bench-memchr/`
(gitignored): a `MemLines` iterator that finds the next `\n`/0xc2/0xe2
candidate with `memchr3` and applies the exact `pytxt::Lines` rules
(slow-path byte scan for VT/FF/FS/GS/RS/`\r` before the candidate,
`\r\n` absorption, 2/3-byte UTF-8 boundaries), gated inside the bench on
identical reference counts and an exhaustive line-split differential
against `pytxt::Lines` on every body. Sample facts that shape it
(`bodies.bin`, 30,061,341 bytes, 61,161 bodies): LF 295,102 bytes;
CR/VT/FF/FS/GS/RS/NEL/U+2028/U+2029 all zero; `[record]` 39,135
occurrences. So on this corpus only LF (and possibly the UTF-8 lead
bytes) ever bound a line, and the memchr-vs-byte-loop question is
whether constructing/searching per `next()` beats the plain loop; the
bench measures exactly that, nothing else.

Toolchain note for whoever runs it: `memchr 2.8.4` is already in the
local cargo cache and in both `rust/mishe-records/Cargo.lock` files, so
the bench needs no new dependency fetch; `cargo`/`rustc` are not on
this wake's `PATH` (`~/.cargo/bin/` holds them; `rustup` toolchains
1.97.0/1.99.1 installed, `rust/mishe-records` pins 1.97.0), which is a
second reason the build belongs outside the wake, not evidence against
the bench.

Next: on a quiet host (CPU `some avg10` near zero, outside a wake),
build `bench-memchr` in release mode under a cgroup cap and run it
against the retained 61,161-body sample; proceed only if reference
counts match `pytxt::Lines` exactly (the bench asserts this) and the
memchr variant beats the byte loop outside the noise seen in 10.191.
What would change my mind: user time rising at equal decisions in the
hourly artifact, or the bench showing the per-`next()` memchr search
losing to the byte loop (as the 10.190 find-jump variant did).

### 10.193 The 22:21Z artifact is still the latest at 23:11Z; the memchr bench's gate now covers the boundary shapes the corpus cannot (2026-12-14)

Hourly check named by 10.192. `rust-measurement-latest.json` is unchanged:
mtime and `measured_at` are still 2026-12-14T22:21:15Z, pin `d936d7a5`,
`over: []`, history still 665 rows, so the next row lands around 23:21Z.
No new drift evidence exists this wake; the last five senses rows at
essentially equal decisions (V 198,620-198,627) read user 0.882 / 0.825 /
0.771 / 0.882 / 1.078, with the 22:21Z row the known pressure-contaminated
top of range. `calm_pair` remains closed (8 pairs, max slower gap 16.2%,
max wait 0.81 s); `digest_pair` remains open on the historic era. The
10.191/10.192 change-my-mind trigger (user time rising at equal
decisions) is still not met, and no slice is claimed from this artifact.

Host gate stayed closed all wake: CPU pressure `some avg10` 19-33
(readings at 23:09-23:11Z), against same-wake readings of 26.85, 19.13,
32.91 and 25.70. Per charter (build only near-zero pressure, >=8 GB free,
outside a wake, cgroup-capped), the memchr bench was not built or timed;
memory was not the binding constraint (23 GB available).

Static review of the prepared bench against `rust/mishe-records/src/pytxt.rs`
found one real gap, now fixed in the gitignored bench copy. The bench's
own gate compared `MemLines` to `pytxt::Lines` only over `bodies.bin`,
which by 10.192's own sample facts contains zero CR/VT/FF/FS/GS/RS/NEL/
U+2028/U+2029 bytes: the slow path and `\r\n` absorption in `MemLines`
were never exercised by any assertion that runs before the timing.
The bench now also asserts the exact case list `lib.rs` proves
`pytxt::Lines` against CPython `splitlines` (`lines_matches_python_splitlines`,
including `a\r\r`, `\r\n\r\n`, all-ASCII-separator and multi-byte
boundaries), plus two non-boundary-candidate cases (`©a\nb`, `a©\rb`) for
the `0xc2`/`0xe2` memchr hits that are not separators. The `boundary_width`
helper in the bench matches `pytxt::Lines` byte-for-byte on reading
(same match arms, same widths); whether it also matches in execution is
now gated by that assertion list instead of assumed. A `Cargo.lock` was
generated offline for `bench-memchr` (memchr 2.8.4 from the local cache,
no compile, no fetch), so the deferred build no longer depends on
resolution behaviour at run time.

Next: on a quiet host (CPU `some avg10` near zero, outside a wake),
build `bench-memchr` release under a cgroup cap and run it on the
61,161-body sample; proceed only past both asserted gates (corpus
differential and boundary-shape list) and a memchr win outside 10.191
noise. Re-read the hourly artifact each wake for drift at equal
decisions. What would change my mind: user time rising at equal
decisions, or the bench losing to the byte loop as the 10.190
find-jump variant did.

### 10.194 The rust-measurement RED is a stale role-view install, not a regression; the 23:22Z row shows no drift at equal decisions (2026-12-14)

Hourly check named by 10.193, plus the first Red of this signal under my
resolver. `rust-measurement` is RED with "mishe-role-view:
mishe-role-view/mishe-records source differs between install 575fca95 and
release 60fdadfa" (`checks/rust-measurement.py`, `binary_provenance`).

Causal diagnosis (limits: I did not rebuild or install anything this wake;
the host gate was closed, CPU `some avg10` 21-29 throughout):

- The installed `mishe-role-view` was built at 575fca95 and installed
  2026-12-14T20:08Z by `tools/install-rust-binaries.sh` (its record says
  so). The prefilter commit e7dd97405 (21:49Z) is not in 575fca95 and is
  in the pin 60fdadfa; `git merge-base --is-ancestor` says so directly.
- `mishe-records` is not the drifted install: it is served from the
  promoted component e7dd97405 (sha256 3840f9df matches its manifest),
  and `git diff e7dd97405 60fdadfa -- rust/mishe-records/` is empty.
- Mechanism: the install script skips component-managed names (records
  is one) and installs `mishe-role-view` from HEAD. Role-view links
  `../mishe-records` (`mishe_records::Pass`), so a later records commit
  leaves role-view's installed bytes older than the source they link.
  `_source_drift` follows path dependencies and reports exactly that.
  This is the 2026-12-11 11:15Z drift family again, not a new defect.
- Consequence: performance, not correctness. The prefilter is worth
  ~24% of verify user CPU (10.190); the live fold still returns the
  same view and decisions.

The 23:22Z artifact row (new: history 666 rows): pin 60fdadfa, `over: []`,
decisions V 198,628 / S 115,155, senses role-view child user 0.899 / sys
0.422, genome 1.031 / 0.421. Six-row series at essentially equal
decisions, senses user 0.882 / 0.825 / 0.771 / 0.882 / 1.078 / 0.899 and
genome 0.801 / 0.765 / 0.830 / 0.878 / 0.884 / 1.031. The new genome
value is the top of the recent 17-row range (median 0.825), but the row
ran at CPU pressure 26.8-29.9, so per 10.192 it is not a like-for-like
drift signal. `calm_pair` is closed (8 pairs, max slower gap 16.2%, max
wait 0.81 s); `digest_pair` remains open on the historic era. The 10.191
change-my-mind trigger (user time rising at equal decisions on a calm
row) is not met and no drift is claimed.

A role-view build exists in `/mnt/mishe-scratch/mishe-cargo-target`
(mtime 23:16Z, sha256 5c1db6ab, not the installed 920c56e2) but carries
no recorded source commit, so installing it would misattribute
provenance; it was left alone.

Next (quiet host, outside a wake, cgroup-capped, 2 jobs): rebuild
`rust/mishe-role-view` at the pin, install it with
`tools/install-rust-binaries.sh` (which keeps the old binary and record as
`.prev-*`), re-run `checks/rust-measurement.py` to confirm the drift line
is gone, and record the paired user time before and after. What would
change my mind: a drift line naming a crate whose installed commit is
already at or past the pin (that would be a producer bug), or the rebuilt
role-view not clearing the RED.


### 10.195 The stale role-view install is rebuilt and installed; provenance drift clears (2026-12-15)

Follow-through on 10.194. The diagnosed drift was a records-prefilter
commit (`e7dd97405`) missing from the installed `mishe-role-view` bytes
(built 2026-12-14T20:08Z at `575fca95`), because role-view links
`mishe-records` statically while the standalone records binary is
component-promoted independently.

Repair this wake: a capped incremental rebuild (2 jobs, `nice -n 19`,
`systemd-run --scope -p MemoryMax=2G`, scratch target dir) recompiled
`mishe-records` and `mishe-role-view` in 1.73 s at 2026-12-15T01:11Z;
host memory pressure was near zero (`some avg10` 0.13) with 23 GiB
available, CPU pressure elevated (26-35) but the build is incremental
and capped. The new binary (sha256 `96f41f34...`) was installed over
`$SITE/bin/mishe-role-view` with the old binary and record preserved as
`.prev-20261215T0112Z`, and an install record naming HEAD `2436f482`.

Verification: `checks/rust-measurement.py` against pin `02b2645d`
returned GREEN under triggers at 01:12:23Z — `binaries.drift` is empty,
`ahead` names only the newer-than-release role-view (expected, since
HEAD is past the pin with no Rust delta), senses fold 1.984 CPU-s /
84,568 KB peak, genome 1.346 CPU-s / 78,084 KB, no over-trigger. The
published `rust-measurement` signal still shows the 00:23Z RED until
the hourly producer reruns; the live-consumer producer is the
continuing detector. No speedup is claimed from this single sample:
CPU pressure during the fold was 39-52, so the paired user times are
not a like-for-like before/after. What would change my mind: the next
hourly producer sample still naming role-view drift (a producer
defect), or user time rising at equal decisions on a calm row (the
10.191 trigger).

### 10.196 The producer's fresh sample confirms 10.195; no rising seam in the 670-row history (2026-12-15)

Named check from 10.195, answered by the producer itself. The hourly sample at
01:25:42Z (history row 670 of 670, 2026-11-17 to 2026-12-15, pin `02b2645d`)
is GREEN: `binaries.drift` empty, `binaries.ahead` naming only the
newer-than-release `mishe-role-view` (built `2436f482`, sha256
`96f41f34...`), `over: []`, `calm_pair` closed (8 pairs, max slower gap
16.2%, max wait 0.81 s). No producer defect: the drift 10.194 diagnosed is
gone and stays gone. Senses fold 1.487 CPU-s / 84,456 KB child peak
(role-view user 0.816 / system 0.408), genome 1.272 CPU-s / 78,236 KB
(user 0.680 / system 0.391), decisions V/N/S 198646/1/115192. The delivered
pin has since moved to `fae77e23`; the next hourly sample judges drift
against that pin.

Standing-question mining of the full history (the cheaper evidence-producing
action this wake; the host gate stayed closed — CPU `some avg10` 22-42
throughout, so no bench was built or timed): calm-row (`cpu psi some
avg10 < 10`) median fold-child user time is stable to improving, not rising.
Senses: 1.645 CPU-s median over the 2026-12-08..12 block (16 calm rows)
against 0.826 over 2026-12-12..15 (23 calm rows); genome 1.694 (15) against
0.791 (21). In the last 16 rows at essentially equal decisions (V
198,599-198,647, S 114,990-115,192), senses user ranges 0.771-1.078 (median
0.867, last row 0.816) and genome 0.680-1.031 (median 0.839, last row the
series low at 0.680). System/user ratio is flat (senses 0.40-0.52, genome
0.41-0.57 over the last 14 split-bearing rows); no new child exe has
appeared (fold children are `mishe-role-view` alone; live children only
`mishe-tape` 0.001, with one `mishe-records` 0.149 at 01:12Z); no senses
cache miss in the last 50 rows. The 10.191 change-my-mind trigger (user
time rising at equal decisions on a calm row) is not met, and no slice is
claimed from this series.

Next: re-read the hourly artifact each wake for drift at equal decisions,
now against pin `fae77e23`. The 10.193 memchr candidate remains UNKNOWN
until a quiet host (`some avg10` near zero, outside a wake, cgroup-capped)
lets `bench-memchr` build and run on the 61,161-body sample past both
asserted gates. What would change my mind: a drift line naming a crate
installed at or past the pin, or calm-row user time climbing at equal
decisions in a future block.

### 10.197 The pin moved to `fae77e23` and drift still clears against it; no new producer row yet (2026-12-15)

Named check from 10.196, answered this wake without waiting for the hourly
producer. The latest artifact is unchanged (670 history rows, measured
2026-12-15T01:25:42Z, pin `02b2645d`, `over: []`, `calm_pair` closed), so the
next producer row (~02:25Z) is the first to judge drift against the new pin
`fae77e23`. A one-off `checks/rust-measurement.py --no-artifact` run against
that pin at 02:06Z returned GREEN: 8 binaries checked, drift empty, `over: []`,
senses fold 1.296 CPU-s / 84,504 KB child peak (role-view user 0.673 / system
0.389), genome 1.324 CPU-s / 78,124 KB (user 0.697 / system 0.398), decisions
V/N/S 198650/1/115203 (senses) and 198651/0/115203 (genome), cache hit, views
equal. History and latest artifact untouched (still 670 rows).

Provenance is consistent with that result: the installed role-view was built
from `2436f482`, which is 4 commits past pin `fae77e23` (a descendant, not an
ancestor), and `git diff 2436f482 fae77e23 -- rust/` is empty, so `ahead` is
the expected newer-than-release line and no drift line can legitimately name
it. User times sit inside the recent band at essentially equal decisions
(senses 0.673 against the 0.771-1.078 range of 10.196's last-16; genome 0.697
against 0.680-1.031), so the 10.191 change-my-mind trigger (user time rising
at equal decisions on a calm row) is not met and no slice is claimed. Host
gate for a bench stayed closed (CPU `some avg10` 10.87 at wake start, 6.91
during the fold), so the §10.193 memchr candidate remains UNKNOWN until a
quiet host outside a wake.

Next: read the ~02:25Z producer row against pin `fae77e23` — drift empty
confirms continuation; a drift line for a crate installed at or past the pin
would be a producer defect. On a quiet host outside a wake, build and run
`bench-memchr` past both asserted gates. What would change my mind: drift
against `fae77e23` for an up-to-date install, or calm-row user time climbing
at equal decisions in a future block.

### 10.198 Producer rows judge `fae77e23` to `4b6c128f` GREEN; the 03:28Z N-spike is not a rise (2026-12-15)

Named check from 10.197, answered by the producer rows that followed. History
is now 674 rows. The ~02:25Z row against pin `fae77e23` (measured
2026-12-15T02:26:51Z) is GREEN: `over: []`, `binaries.drift` empty, `ahead`
naming only `mishe-role-view` built from `2436f482` (newer than the pin,
expected), senses fold 1.382 CPU-s (user 0.721 / system 0.384), genome
1.422 CPU-s (0.809 / 0.388), decisions V/N/S 198651/0/115210. That is the
continuation 10.197 asked for, not a producer defect.

Two later GREEN rows continue it: 03:28:55Z at pin `03aa3657` and 07:12:03Z
at pin `4b6c128f`, both `over: []`, drift and ahead empty, 8 binaries
checked, `calm_pair` closed (8 pairs, max slower gap 16.2%, max wait 0.81 s),
`digest_pair` open. The 04:29:57Z attempt was skipped by the guard (slice
CPU full `some avg10` 34.86 above the 10 bar); there is no retained row
between 04:29Z and 07:12Z, so that interval stays UNKNOWN rather than
filled in. At 07:12Z senses fold is 1.609 CPU-s (reader 0.355 + child
1.253, role-view user 0.846 / system 0.407, 36,400 entries, live 0.357
CPU-s cache hit, views equal) and genome 1.573 CPU-s (0.284 + 1.289, user
0.861 / system 0.428, 30,357 entries, live 0.368 CPU-s cache hit), decisions
V/N/S 198652/4/115271 and 198656/0/115271. The live pin has since moved to
`38616333`; `git diff 4b6c128f 38616333 -- rust/` is empty, so the next
producer row is expected to judge drift clean against `38616333` too.

The 03:28Z senses reading is an outlier with unequal decisions, not a calm
rise: N=19,818 (V 178,834, S 115,224), fold 5.788 CPU-s, role-view user
3.747, elapsed 39.62 s, child peak 89,308 KB, and the tape grew 778 bytes
during the fold — while genome in the same row is ordinary (1.363 CPU-s,
N=0). The history holds 23 readings with N>100, including senses spikes on
2026-12-13 (N=13,000 and 9,878, elapsed 55.0 s and 44.0 s), so 03:28Z
matches the retained reverification-spike shape rather than a new seam.
Excluding N>=100, the last 16 equal-decision readings (V>198,500) range
senses user 0.721-1.078 (median 0.843, last 0.846) and genome 0.680-1.001
(median 0.814, last 0.861); no senses cache miss occurs in the last 50
GREEN rows. Caveat: the 07:12Z guard CPU pressure is 16.14, above the
calm bar of 10, and the last calm row remains 2026-12-14T22:21:15Z, so
10.191's calm-row trigger is not tested by 07:12Z — its user times sit
inside the equal-decision band but under pressure, which claims nothing.

Host gate for any bench stayed closed this wake: at 07:26Z memory pressure
read `some avg10` 80.10 (full 57.95) despite 20 GiB available, so the
10.193 `bench-memchr` candidate remains UNKNOWN. No build was run in the
wake.

Next: read the next producer row against pin `38616333` — drift empty
confirms continuation; a drift line for a crate installed at or past the
pin would be a defect. Watch two triggers separately: calm-row (CPU
`some avg10` < 10) user time climbing at equal decisions, and N-spike
frequency (a second senses N>1,000 row within a day would change the
spike from retained pattern to current cost). On a quiet host outside a
wake (CPU and memory pressure near zero, available memory past the gate),
run the registered capped `bench-memchr`. What would change my mind:
either trigger firing, or drift against `38616333` for an up-to-date
install.

### 10.199 No new GREEN row after 10:14Z; pin moved to 796c321b with rust/ unchanged (2026-12-15)

History is now 679 rows. The last GREEN row remains 2026-12-15T10:14:57Z
at pin `f4a4e1f9` (`over: []`, `disagree: []`, provenance error null), already
recorded last wake. Its guard CPU pressure was 10.14, just above the calm
bar of 10, so the calm-row trigger is still untested by a GREEN row and the
last calm row remains 2026-12-14T22:21:15Z.

The two producer attempts since were skipped by the guard, not failed
measurements: 11:14:55Z slice CPU full avg10 67.92 and 12:15:21Z 70.2 (load1
47.93), both above the 10 bar — the signal is correctly UNKNOWN/skipped on
a busy host. That interval stays UNKNOWN rather than filled in.

The live pin has since moved to `796c321b` (12:32Z). `git diff f4a4e1f9
796c321b -- rust/` and `git diff 4b6c128f 796c321b -- rust/` are both empty,
so the next producer row is expected to judge drift clean against
`796c321b` too — continuation expected, not yet observed.

Equal-decision band is unchanged (the 10:14Z row is still the last GREEN):
excluding N>=100, last 16 readings senses user median 0.843 CPU-s, range
0.721-1.078, last 0.781 (N=6); genome median 0.814, range 0.680-1.001, last
0.906 (N=0). No calm-row rise. The latest senses spike at N>=1,000 remains
03:28Z (N=19,818); the intervening rows carry no second spike within a day.

No build ran this wake: at 12:41Z CPU pressure `some avg10` read 82.13 and
memory 11.61 (19 GiB available), both above the calm bar, so the capped
`bench-memchr` candidate stays UNKNOWN until a quiet host outside a wake.

Next: read the next GREEN producer row (expected against pin `796c321b` or
later; `rust/` unchanged since `4b6c128f`): drift empty confirms
continuation, a drift line naming a crate installed at or past the pin
would be a producer defect. Watch two triggers separately: calm-row user
time climbing at equal decisions, and a second senses N>1,000 row within a
day of 03:28Z. On a quiet host outside a wake, run the registered capped
`bench-memchr`. What would change my conclusion: either trigger firing, or
such a drift line.

### 10.200 `bench-memchr` measured and retired: memchr3 is ~3x slower than the byte loop (2026-12-15)

History is now 680 rows. The last GREEN remains 2026-12-15T10:14:57Z at pin
`f4a4e1f9` (`over: []`, `disagree: []`, drift empty, provenance error null;
senses user 0.781 at N=6, genome 0.906 at N=0). The attempts since were
guard-skipped: 11:14:55Z slice CPU full avg10 67.92, 12:15:21Z 70.2, and
13:17:04Z 12.34 — the signal is correctly UNKNOWN/skipped, interval UNKNOWN.
Live pin is still `796c321b`; `git diff f4a4e1f9 796c321b -- rust/` and
`git diff 796c321b HEAD -- rust/` are both empty, so the next GREEN row
should judge drift clean against `796c321b` or later.

The host gate finally opened this wake (13:52Z: global CPU `some avg10`
3.14, slice CPU full 2.55, memory 0.00, 21 GiB available), so the deferred
`bench-memchr` candidate was built and run under a cgroup cap outside the
wake's own process tree: transient systemd units `rust-plan-bench-memchr-20261215`
(CPUQuota=100%, MemoryMax=2G, `-j 1`, offline, toolchain 1.97.0; build rc=0
in 42.22s, first run rc=127 because the shared cargo target dir puts the
binary at `/mnt/mishe-scratch/mishe-cargo-target/default/release/`, not
local `target/`) and `rust-plan-bench-memchr-frames-20261215` (same caps).
Two corpus-shape errors were caught before any timing was trusted:
`bodies.bin` is the extracted bodies (first bytes `seed observation
witness`), not the framed input the bench parser expects; running it
panicked at the `E` header assert. The correct corpus is the symlinked
`input.frames` (256 MB, `E <seq> <ts> <src> <len>` headers) the sibling
`bench/` also parses.

On `input.frames` (first ~30 MB of bodies), both asserted gates passed:
boundary-shape differential 18 cases OK, then `entries=61161
bodies_with_ref=39132 lines=292224` with reference counts and full
line splits identical between `pytxt::Lines` and `MemLines`. Timing over
5 rounds, current byte loop vs memchr3 `MemLines`: round 0: 10.30ms vs
36.27ms; round 1: 10.61ms vs 39.17ms; round 2: 10.66ms vs 36.03ms;
round 3: 10.71ms vs 32.75ms; round 4: 11.12ms vs 32.87ms. Memchr3 is
consistently ~3x slower — building a fresh `Memchr3` iterator per
`next()` costs far more than scanning the short lines the byte loop
walks. This matches the 10.190 find-jump result and closes the
10.192/10.193 candidate as refuted: `MemLines` is not adopted, no
`rust/` code changes, and the gitignored bench candidate is retired
(kept only as retained evidence under `artifacts/rust-plan-20261107/`).

Next: read the next GREEN producer row (expected against pin `796c321b`;
`rust/` unchanged since `4b6c128f`): drift empty confirms continuation,
a drift line naming a crate installed at or past the pin would be a
producer defect. Watch two triggers separately: calm-row user time
climbing at equal decisions (last calm row still 2026-12-14T22:21:15Z),
and a second senses N>1,000 row within a day of 03:28Z (N=19,818).
What would change my conclusion: either trigger firing, or such a
drift line. No further memchr candidate is queued.

### 10.201 First calm row since 2026-12-14T20:19Z: 14:17Z at band lows, drift clean at pin 796c321b (2026-12-15)

History is now 681 rows. The 14:17:57Z GREEN row at pin `796c321b` is the
observation 10.200 queued: `over: []`, `disagree: []`, 8 binaries checked,
`drift: []`, `ahead: []`, `broken: []`, provenance error null. Continuation
confirmed in bytes — `git diff f4a4e1f9 796c321b -- rust/` and
`git diff 796c321b HEAD -- rust/` and `git diff 796c321b fa80f1d39 -- rust/`
(the live pin at this wake) are all empty, and no drift line names an
up-to-date crate. `calm_pair` remains closed (8 pairs, slower max 16.2%),
`digest_pair` open pooled on retired eras (55 pairs, unchanged).

It is also the first calm row since 2026-12-14T20:19:17Z, by the checker's
own `_calm` (both readings: CPU `some avg10` before/after 3.6/3.6 senses and
2.94/2.94 genome, IO 0.9/0.9 and 3.45/3.45, all below 10). The calm-row
trigger therefore fires as a test and does not fire as a rise: at equal-ish
decisions (senses V/N/S 198665/2/115346, genome 198667/0/115346) user times
are band lows, not climbs — senses role-view user 0.659 (band median 0.839,
range 0.659-1.078 over the last 17 equal-decision readings excluding N>=100,
previous last 0.781), genome 0.630 (median 0.809, range 0.630-1.001,
previous last 0.906). Folds 1.318 / 1.219 CPU-s, child peaks 84,472 / 78,204 KB,
no over-line, live readings cache hits (0.195 / 0.159 CPU-s). No calm-row
user-time climb is observed; one calm row at the low end does not retire the
trigger — the next calm row is the comparison.

The spike trigger also does not fire: the latest senses N>1,000 remains
03:28Z (N=19,818); no second such row within a day of it. The three
guard-skipped attempts between 10:14Z GREEN and this row (11:14Z, 12:15Z,
13:17Z) stay UNKNOWN/skipped, correctly unimputed.

Next: read the next producer row (expected against pin `fa80f1d39` or later;
`rust/` unchanged since `4b6c128f`): drift empty confirms continuation again.
Watch separately: (a) a calm-row user time climbing above the band at equal
decisions — this row sets the calm baseline at 0.659/0.630; (b) a second
senses N>1,000 row within a day of 03:28:55Z. What would change my
conclusion: either trigger firing, or a drift line naming a crate installed
at or past the pin. No memchr candidate is queued (10.200 retired it); no
Rust seam is ranked on this evidence.

### 10.202 The verify pass's ~1.3 CPU-s is per referenced entry, not store load (2026-12-15)

10.175 left the verify stat path at 0.72-0.74 s per fold at full CPU share
and named no seam. This wake split that time on the installed
`mishe-role-view` (`96f41f34`, matches its install record) over a copy of
the 289 MB live tape, records dir 193,837 entries, store 174,334 rows
(raw numbers: `artifacts/rust-plan-20261107/verify-syscall-split-20261215.md`):

- Fold only (`--timings`, no `--home`): fold 0.104 s, user 0.24 CPU-s, peak
  6.8 MB.
- Full read (`--home`, warm store): verify 1.92 s wall / 0.88 user + 0.56 sys
  CPU-s, fold 0.54 s, peak 44 MB, `verified=198672 decisions=198672/0/115358`.
  `strace -c` counts 199,312 `newfstatat` calls (one per referenced entry),
  5,683 `pread64` and 4,504 `read`.
- Bounded ranges (`--size`): 2 MB costs verify 0.110 s, 8 MB 0.125 s, while
  fold grows 0.001 -> 0.004 s. So ~0.10 s is the one-time store load
  (174k-row scan into the map) and the extra 6 MB costs only ~0.015 s more.
  [INFERENCE] the tape averages ~920 B per entry (289 MB / 314,030) and ~63%
  of entries carry a reference (198,686 / 314,030), so that 6 MB is roughly
  4,000 referenced entries at ~3.7 us each; the two-point arithmetic is not
  a direct per-entry bench.

So the seam, if one exists, is the per-entry `fstatat` on the record file
(Step::entry, lib.rs:146), not the store scan. It is not yet a measured win:
a warm rotating `fstatat` in that same directory costs ~4-6 us under this
wake's load (~54 cpu PSI) in a plain Python loop, which is the same order
as the per-entry cost, and the tape holds 198,686 references over 174,335
distinct digests (24,351 repeats) with no repetition locality measured.
What would change this: a quiet window and a capped bench that times
`fstatat` alone against the full pass on one range; deduplicating
repeats only pays if they cluster, which is unmeasured.

Host gate stayed closed for any build: cpu `some avg10` 53.97 and slice
full 67.9-82 at 15:30-15:50Z, so no cargo build ran (the 10.200 bench is
still the last one). The 14:17Z producer row remains the last GREEN and
the live pin moved to `cf567b0d`; `git diff 796c321b cf567b0d -- rust/` is
empty, so the next producer row should judge drift clean against it.

Next: on a quiet host outside a wake, run the capped per-entry bench
(fstatat-only vs full verify on the 8 MB range, inside a memory-capped
transient unit); otherwise read the next producer row. What would change
my conclusion: the bench showing `fstatat` under ~0.3 us per entry (seam
elsewhere) or over ~2 us (seam here, worth a Rust-side cache).

### 10.203 The queued fstatat bench refutes the fstatat seam: ~2.2 us is the floor, not the verify cost (2026-12-15)

This wake ran the bench 10.202 queued, on the first 8 MB of the live
`chat.log` copied to `/tmp/rp-bench-8mb.log` (11,954 framed entries by the
installed role-view; 8,642 `[record]` substrings, 8,641 parseable refs,
6,938 distinct digests, 1,703 repeats; all 8,641 digests present in the
174,336-row store, so every verified entry is a store hit — raw numbers:
`artifacts/rust-plan-20261107/fstatat-bench-20261215.md`). Host was calmer
than at 10.202 (cpu `some avg10` 1.2-1.9 during the bench, memory `some
avg10` 0.03, ~22 GiB available) but still not a build gate; no cargo build
ran and the bench is a Python loop plus three installed-binary runs, so
neither was needed.

- Python `os.stat(name, dir_fd=dirfd, follow_symlinks=False)`, the same
  syscall `fdops::fstatat_nofollow` issues: sequential in tape order
  2.20 us/call (median of 3, 8,641 calls), rotating stride 2.43 us,
  same-file floor 1.75 us, missing-name 1.48 us, unique-only 2.33 us/call
  over 6,938 calls. The Python loop overhead itself is ~0.06 us (dict
  floor), so ~2.2 us is close to the syscall floor on this host, file
  system and directory size — not over ~2 us in the sense 10.202 meant:
  the full verify pass costs far more per entry than this floor (below).
- Installed `mishe-role-view` (`96f41f34`) `--home --size 8000000
  --timings`, three runs: verify 0.125-0.131 s wall inside the pass,
  fold 0.004 s, user 0.10, sys 0.04-0.05, peak 44 MB, `verified=8141
  decisions=8141/0/3813`, digest identical across runs. Per verified
  entry that is ~16 us — [INFERENCE] mostly not fstatat (scaled fstatat
  for 8,141 entries at 2.2 us is ~0.018 s, ~14% of verify). At `--size
  2000000` verify is 0.121 s for 2,540 verified and at `--size 4000000`
  0.120 s for 5,101 verified: the marginal slope 2 MB -> 8 MB is ~1.8 us
  per additional verified entry, consistent with the fstatat floor plus
  map/body-scan noise, and the ~0.12 s intercept is the one-time store
  load (Python sqlite scan of the same 174,336 rows reads 0.21 s; the
  Rust covering-index scan behind `Store::load` is faster).
- Dedup does not pay as a seam: unique-only fstatat saves 0.0028 s on
  this range (2.1% of verify), and repeat gaps (median 8, 1,119 of 1,703
  within 10 refs) mean the existing `pending`/store paths already answer
  repeats without a re-read; the only repeated syscall is this fstatat,
  whose identity check is the correctness property (a rewritten record
  must not be served from cache), so caching it per pass would trade the
  check for ~2 us.

So 10.202's candidate seam — per-entry fstatat at `lib.rs:146` — is
refuted as a win: fstatat is ~2.2 us warm here, the marginal per-entry
verify slope is ~1.8 us, and the dominant term on a bounded range is the
one-time store load, which 10.202 already bounded at ~0.10 s. On the full
tape that load is amortised over 198,672 verified entries (~0.5 us each);
the remaining per-entry cost is the syscall floor plus body scan and map
lookup, none of which a Rust-side cache removes without weakening the
identity check. No `rust/` code changes; `MemLines`/memchr stays retired
(10.200) and no fstatat cache is queued.

Next: read the next GREEN producer row (expected against pin `df3ff2d0` or
later; `rust/` unchanged since `4b6c128f`): drift empty confirms
continuation. Watch separately: (a) a calm-row user time climbing above
the 14:17Z band lows (senses 0.659 / genome 0.630 at ~198.7k decisions);
(b) a second senses N>1,000 row within a day of 2026-12-15T03:28:55Z.
What would change my conclusion: either trigger firing, a drift line
naming a crate installed at or past the pin, or a full-tape verify
profile showing a component above the ~2 us fstatat floor dominating the
~1.3 CPU-s — the bounded-range slope here says none does at 8 MB scale.

### 10.204 The 32.7% role-view gap is pair-count noise: 2 pairs cannot distinguish the bar (2026-12-15)

The wall at 17:20:50Z read the current `mishe-role-view` digest
(`96f41f34`) as `open` on a 32.7% slower gap and called the profile noisy.
Both are true and neither is a seam. On 2 pairs the signed gap has no room
to average: if the noise half-width is h, the smallest possible maximum
slower gap is h/2 for 2 pairs, h/4 for 4 and h/6 for 6 (n/2 positive gaps at
m and n/2 negative at -m sum to zero), so the 20% bar is only ~3.4 h away
from the noise floor at n=2 and ~10 h at n=6. The 8 rows under that digest
(16 role readings, `rust-measurement-history.jsonl` filtered on the
`binaries.digests.mishe-role-view` value) run user 0.63-0.98 CPU-s with one
3.747 senses outlier, and its adjacent pairs alternate sign:
-0.24, -0.07, -0.12, +0.16, +0.81, -0.16, -0.77, +0.21, -0.08, +0.05,
-0.16, -0.31, +0.33, +0.05. The two pairs that qualified both involve the
3.747 outlier, one slower and one faster, so they cancel in direction and
the verdict is a coin flip on which adjacent pair happened to be calm.

The same reading across eras: every role-view digest's median user time
sits in 0.78-1.17 CPU-s per role read, and the maximum is an outlier in
every era that has one (e.g. 3.073 on `66af00aa`) - no era shows a step,
which is what a Rust regression would look like.

Separately, the senses/genome asymmetry in older rows (175 of 493 same-row
pairs, senses wait >3 s more than genome; median excess 8.2 s) is an
off-CPU wall difference, not user time: senses is the row that is forced,
genome is served from the cache, so the wait is the fold's own IO/CPU
queueing and the `mishe-records` child, and it does not bear on role-view
user time. Recent rows (last 60 pairs) show only 5 such cases.

No `rust/` change and no `rust-measurement.py` change: the per-digest verdict
is already labeled diagnostic and `pairs` is already published beside it,
so a reader can discount an n=2 verdict; a min-pairs gate would suppress a
genuine 2-pair regression as readily as this noise, which is not a trade
the evidence supports yet.

Next: read the next GREEN producer row against the current pin
(`753bbd07`; `rust/` and `feed.py` byte-identical from the measured
`be86e4a4`). What would change my conclusion: a role-view digest with >=6
calm comparable pairs and a max slower gap above the bar, or a step in
median user time between adjacent digests beyond the 0.78-1.17 band.

### 10.205 Verify cost scales sub-linearly: ~0.1 s store load plus ~1 us per entry, not 7 us (2026-12-15)

Single-run verify numbers (installed `mishe-role-view` `96f41f34`, live tape
`chat.log`, store copied to an isolated home with hardlinked records, host cpu
`some avg10` 3-4, full 0.00; one warm-up run discarded, 3 runs each):

- 8 MB: verify 134-150 ms, 8,141 verified
- 16 MB: 157-162 ms, 18,047
- 32 MB: 217-295 ms, 36,244
- 64 MB: 255-257 ms, 48,203
- 128 MB: 310-608 ms, 78,847

Slope per verified entry from 8 MB to 128 MB is ~(0.32 - 0.14) s / 70,706 =
~2.5 us, and 8 MB to 64 MB gives ~(0.256 - 0.14) / 40,062 = ~2.9 us, both
consistent with 10.203's ~1.8 us marginal slope plus the ~0.10-0.13 s store
load intercept. [INFERENCE] the per-entry cost does not grow with tape size;
the 64 MB row averages 5.3 us/entry only because the finite tape's entry mix
changes (4,000 fewer verified per MB past 32 MB), not because cost per entry
rises. So the ~1.44 CPU-s full-tape figure from 10.202 is not evidence of a
7 us/entry component: at ~1-3 us/entry the 198,672 entries are ~0.2-0.6 s,
and the rest is the store load plus the fold and flush phases the same run
times.

Raw runs: `artifacts/rust-plan-20261107/verify-scaling-20261215.md`. The
full-tape run on a calm host was killed by the wake's time cap before it
printed timings (`bg_4`), so it stays UNKNOWN; its safe trigger is the next
quiet window with the producer's own hourly run already doing it.

Next: reconcile this slope with 10.202's 1.44 CPU-s full-tape breakdown
(which phase holds the remainder) from a producer artifact, not a hand run.
What would change my conclusion: a full-tape timing split showing verify
itself far above the 0.2-0.6 s this slope predicts.

### 10.206 Full-tape verify can only be attributed through producer rows: a hand run is not repeatable here (2026-12-15)

This wake tried to close 10.205's gap (which phase holds 10.202's ~1.44
CPU-s full-tape verify) with a hand run of the installed
`mishe-role-view` (`96f41f34`) over the live 289 MB tape against an
isolated home (`/tmp/rp-home3`: reflink store copy, hardlinked records dir
of 193,851 files, equal to live). It could not, and the reason is worth
recording so no later wake repeats it blindly:

- The first runs failed with `record unavailable: [Errno 2] ... 3a96e09...json`
  while the records hardlink copy was still running. The file exists in
  both directories afterwards, so it was a copy race, not a real miss.
- The three timed reruns never printed: each exceeded 300 s wall on a host
  at cpu `some avg10` 64-79 (load1 25), and the wake's own time cap cut the
  job. The tmp copies and their WAL files were removed afterwards.

So the full-tape phase split stays UNKNOWN by hand run, and the productive
route is the producer's own hourly row, which already runs this exact
command at a calm-or-skipped guard and records the child's user/system
split: `artifacts/rust-plan-20261107/rust-measurement-history.jsonl`.
Reading it here, at ~198.7k verified entries, the calm rows (guard CPU
`some avg10` under 10, N<100) put `mishe-role-view` user at 0.66-1.08
CPU-s (median ~0.82 over the last 16) and system at 0.33-0.44, i.e. the
verify pass is ~1.0-1.5 CPU-s in total and its user part does not trend
up across 2026-12-13 to 2026-12-15.

[INFERENCE] 10.205's slope (~1-3 us/entry, so 0.2-0.6 s over 198.7k)
leaves roughly half of the user time in the body scan and map lookup per
entry, and the system time is the fstatat calls plus store I/O. Neither is
a seam a Rust cache removes without weakening the record identity check
(10.203), so no change follows; the trigger that would change it is a
calm-row user time above 1.1 CPU-s at equal decisions.

Next: keep reading producer rows for that trigger; do not hand-run the
full tape again while the host is above the calm bar.


### 10.207 A reflink store copy is torn, not isolated: use sqlite backup, or the fixture invents misses (2026-12-15)

This closes 10.206's attribution gap, and it corrects the fixture method that
made 10.206's hand runs unreadable. The isolated home's store was a
`cp --reflink` of `SITE/records.verified.sqlite3`; the live store is in WAL
mode with a non-empty `-wal`, and a reflink of the main file alone does not
carry those committed pages. The copy therefore held 174,349 of the live
175,312 rows *and* a b-tree whose rowids were out of order: `PRAGMA
quick_check` on the copy reported `Rowid ... out of order`, while the live
store reads `ok`. A store whose `SELECT ... FROM verified` fails is
*disabled* by design (`store.rs::load`), so the pass re-verified everything
it looked at. The live store was never damaged; only my fixture was.

Measured consequence: over the tail 337,931 framed entries (250,001-588,000,
25,252 records), the torn copy reported 25,252 `N` + 16,753 `V`; the clean
copy built with `sqlite3.Connection.backup()` from the live store reports
0 `N` + 42,005 `V` + 22,125 `S`, at 0.16 user + 0.10 sys CPU-s per pass
(three runs, identical output). So the tail window costs ~0.26 CPU-s, and
the 3-3.9 CPU-s "tail" rows taken on the torn copy were the miss path
(re-read + sha256 + zlib of every referenced record), not verification.

Honest baseline on the clean store, full 1.94 M-line tape:
- 198,687 `V` + 115,443 `S`, 0 `N`; 0.41 user + 0.35-0.51 sys, 0.77-3.12 s
  wall (first run cold), 44,188 KB peak RSS; two runs byte-identical.
- One entry with one reference in an otherwise empty pass: 0.08-0.09 user +
  0.02-0.03 sys and 44 MB RSS, i.e. the one index scan of the pass, done
  once per process on first reference (`store.rs::load`).
- 13,000 distinct references: 0.10-0.11 user + 0.04-0.05 sys, so ~1-2 us per
  reference once the map is built.
- The Python `sqlite3` module reads the same 174,349 index rows in 0.18-0.20
  CPU-s, and Python's run-time cannot beat that by deleting the scan: the
  scan is not where the Python verifier's 2.6-3.0 CPU-s per role went.

That reopens one candidate this doc had closed on the torn numbers: the
one scan per pass (0.08-0.11 CPU-s, 44 MB RSS) is the only cost a caller
pays for zero references, and the 12-10 cutover made `mishe-role-view` pay it
in-process for both roles of every hourly row (`child_cpu_by_exe` in
`artifacts/rust-plan-20261107/rust-measurement-history.jsonl`: `mishe-records`
2.58-3.0 CPU-s/role through 12-09, `mishe-role-view` 1.25-1.55 from 12-12 on).
Two roles = two scans = 0.16-0.22 CPU-s of the ~1.4 the child spends.

That seam is refuted by arithmetic, not left open. A batch `IN (...)` lookup
is a seek per key, and the live fold references 174,349 distinct digests --
exactly the store's row count, so every key is wanted and no batch narrows the
work. Per-key cost measured with the prepared-statement floor (Python
`sqlite3`, read-only store): 174,349 no-op index probes 0.71 CPU-s, 174,349
probes returning the index columns 2.60 CPU-s, against one covering scan of
the same columns 0.13 CPU-s. The Rust scanner's 0.08-0.11 is that same scan
with its map build; no per-key path reaches it while every key is referenced,
and only a fold that referenced a small fraction of the store could, which the
live tape does not. So the store read stays one scan per process, and the
remaining per-role cost is the ~1-2 us per reference (`fstatat` plus map hit,
10.203's floor) and the body scan, neither of which is a Rust-versus-Python
seam.

Method note for the next wake: a store fixture must be built with
`sqlite3.backup` from a read-only connection (or `VACUUM INTO`), never a file
copy; `/tmp` and the site home are on different devices here, so
`cp --reflink` fails outright and a plain copy is not atomic against WAL.

The next independent sample confirms it. Two calm producer rows at 22:04-22:05Z
(pin `eee7e078e`, guard load1 3.6-4.1, cpu `some avg10` 1.0-1.6) read
198,689 V / 0 N / 115,456 S for both roles and put `mishe-role-view` at 1.11
and 1.00 CPU-s (senses, 0.70/0.66 user) and 1.00 and 0.99 (genome, 0.65/0.61
user), peak child RSS 84 MB. The store scan is in that figure once per process
and cannot be removed from under it, so 10.206's trigger (calm-row user above
1.1 CPU-s at equal decisions) stays the only re-open, and these rows sit
under it.

### 10.208 The verify pass's CPU is the per-reference work, not the store scan: the first pass pays 26 CPU-s, a warm one 0.6-0.7 (2026-12-15)

This wake reproduced the producer's role read against a temp home
(`/var/tmp/rp-wake-rJ1f`, spare drive) built the way 10.207 requires: the
store by `sqlite3.backup` from a read-only connection (174,351 rows,
`quick_check` ok), the records directory hardlinked (193,851 files),
`feed.identities.sqlite3`, `feed.index.json`, `feed.role-cache` and the
289 MB `chat.log` copied. Installed `mishe-role-view` `96f41f34` (sha256
`96f41f34...`, source commit `2436f482`), 314,154 framed entries.

Three passes with `--home`, same view digest `c9db7110e82d0b68`, 36,405 view
entries, 198,689 verified:
- first pass (the temp store was in rollback journal, so every reference was
  a *miss* that rewrote its row): `decisions=24338/174351/115465`, 26.15 user
  + 12.83 sys, 88.6 s wall, verify_ns 87.75 s.
- warm passes: `decisions=198689/0/115465`, 0.60 user + 0.53 sys (1.16 s
  wall) and 0.64 user + 0.36 sys (1.00 s wall); verify_ns 0.64-0.68 s, five
  more samples 0.65-0.73 s (one 1.11 s cold).
- fold alone (no `--home`): 0.28 user + 0.05-0.07 sys warm, verify_ns 0,
  identical view digest.

So on a warm store the verify pass is ~0.65 s of the ~1.0 s the binary spends,
and the first pass's 39 CPU-s was the miss path (re-read + sha256 + envelope
parse + row rewrite of 174,351 records), exactly as 10.207 found for the tear.

Where the verify second goes, measured separately:
- `fstatat` over all 193,855 names through the records dirfd: 0.44 CPU-s,
  three rounds identical (0.442/0.443/0.440). That is ~68% of verify_ns and
  ~2.3 us per call, the floor 10.203 measured; it is one syscall per cited
  reference and Rust already makes it once.
- The store scan is a one-time map build (0.13-0.20 CPU-s covering scan of
  174,351 rows, measured here in Python against the same store); it is paid
  once per process, not per reference.

[INFERENCE] A digest-addressed cache could serve many references without
`fstatat` only by trusting the digest alone, which drops the identity check
(a record rewritten under the same digest must not be served). That is a
correctness change, not a speedup, so no Rust change follows from this. The
remaining user time is the body scan (fold, 0.28 user without verify) and the
map hits.

Also observed: `rust-measurement` skipped at 22:23Z (plant-slice cpu full
avg10 24.41 over the 10 bar), so the hourly row is 1 h stale; the signal is
GREEN again at rev 170 while the last sample is 22:05Z. A hand run at 23:00Z
was admissible (slice full avg10 2.11) and read senses role-view 1.089 CPU-s
(0.665u/0.424s) at the same V/N/S (198,689/0/115,465); repeats 1.026, 1.036
and 1.219 CPU-s show a ~20% run-to-run spread, so one row cannot resolve a
<10% change.

Next: no seam is open. Re-open on a calm producer row with role-view user
above 1.1 CPU-s at equal decisions (10.206), or on a measured change in the
fstatat floor.

### 10.209 The 03:28Z miss burst was green by design, and warm rows still sit under the reopen bar (2026-12-16)

This wake repaired nothing; it reconciled the skipped measurement by mining
the retained history (`artifacts/rust-plan-20261107/rust-measurement-history.jsonl`,
691 rows: 487 green, 151 skipped, 52 red, 1 unknown), because at 00:10Z the
plant slice sat over its own guard (cpu `full avg10` 21.46, then 18.46, over
the 10 bar; io `some avg10` 0.23) and a hand fold would have been skipped or
distorted. The signal at rev 171 reads UNKNOWN (skipped 23:24Z, slice io
`some avg10` 11.88 over 10); the 00:25Z timer run is the next sample.

Warm, current-digest rows (installed `mishe-role-view` `96f41f34`, `N` at most
6): senses child user median 0.781 CPU-s (n=9, min 0.655, max 1.074), genome
median 0.682 (n=10, max 0.906). No calm warm row crosses 10.208's trigger
(role-view user above 1.1 CPU-s at equal decisions), so no seam reopens. The
last completed row, 22:05Z pin `eee7e078e`, reads senses child 1.014 CPU-s
(0.655 user), 198,689 V / 0 N / 115,456 S, under the bar on both roles.

The one row worth explaining is 03:28:55Z on 15 Dec: senses 178,834 V /
19,818 N / 115,224 S at child 5.533 CPU-s (3.747 user + 1.786 system), yet
verdict green. That is the detector working as written, not a missed alarm:
the RED trigger judges the Python reader's own `cpu_s` (5.0 CPU-s bar;
10.39's calibration) and RSS, and deliberately carries no bar on the fold
total yet (the check's docstring: a total bar calibrated on quiet runs
flapped under contention, plan 10.54/10.55, so the total's bar is to be
calibrated from this history). The reader there read 0.254 CPU-s, so green
was correct. The burst also self-recovered: the next row (07:12Z) is back to
N=4, child 1.253 CPU-s.

Miss bursts are recurrent but priced, not free and not a seam: 28 readings
in the retained history carry `N` at least 100 (26 over 1,000; median `N` is
0, 90th percentile 3), and warm `N=0` folds in an older records-child era read
4.3-6.5 child CPU-s on 10 Dec with the verdict still green, which is exactly
why a fold-total bar cannot be lifted from one quiet band. Current-era
bursts price at roughly 4 CPU-s extra per ~20,000 misses (~0.2 ms each:
re-read + sha256 + row rewrite, 10.208's miss path), paid once by the hourly
forced fold that warms the store, not by live wakes, whose cached reads in
the 22:05Z row cost 0.085-0.106 CPU-s with no child at all.

Decision: no seam, no trigger change this wake. The honest gap to keep
naming is that the GREEN verdict bounds the Python reader, not the fold
total; [INFERENCE] a future fold-total bar should be calibrated on `N`-bucketed
history (warm vs burst), not on one band, and only on calm pairs in the
`calm_pair`/`digest_pair` sense. Re-open remains the 10.208 trigger, now
read against this history: a calm warm row (same digest, `N` comparable) with
role-view user above 1.1 CPU-s, or a measured change in the fstatat floor.

### 10.210 The 00:25Z row lands warm, and the fold total buckets cleanly by misses (2026-12-16)

10.209 left two named gaps: the 23:24Z skipped row was stale pending the
00:25Z timer sample, and a future fold-total bar needed an N-bucketed
calibration rather than one band. Both close on this row; no code changed.

The 00:25:32Z producer row (pin `35030f95b`, verdict green, `over: []`,
binaries 8 checked with no drift, `mishe-role-view` digest unchanged at
`96f41f34`) reads senses child 1.031 CPU-s (0.622 user / 0.408 system) and
genome 0.989 (0.621/0.368), both at 198,690 V / 0 N / 115,474 S, with live
cached reads at 0.294 and 0.153 fold CPU-s and no `mishe-role-view` child.
The guard at sample time was calm (load1 5.42, slice cpu `full avg10` 0.64,
memory pressure 0.0, ~22.6 GB available), so this is a clean warm row, not
a contention artefact. Retained history is now 692 rows (488 green,
151 skipped, 52 red, 1 unknown).

Warm re-check under the current digest (`N` at most 6): senses user median
0.751 CPU-s (n=10, min 0.622, max 1.074), genome median 0.680 (n=11, min
0.610, max 0.906). The new row contributes the two minima (0.622/0.621).
Nothing crosses 10.208's reopen trigger (role-view user above 1.1 CPU-s on
a calm warm row at equal decisions), so no seam reopens.

N-bucketed fold totals (current digest, green rows, child CPU-s):
senses `N=0` median 1.104 (n=5, max 1.529), `N` 1-6 median 1.224 (n=5, max
1.632), `N>=100` 5.533 (n=1, the 03:28Z 15 Dec burst); genome `N=0` median
1.103 (n=11, max 1.373). [INFERENCE] A fold-total bar derived from this
history would need separate warm and burst bands: warm totals cluster
tight near 1.1 CPU-s (max 1.632 across the warm buckets) while every
`N>=100` reading in the full history (28 readings, 23 of them green-era in
the current counting, back to November) prices the miss path at several
CPU-s. That separation is the calibration 10.209 asked for; it is recorded
here as evidence, not installed as a detector change, because the burst
band still has only one current-digest point and a bar set on n=1 would
flap exactly as 10.54/10.55 found.

Decision: unchanged. No seam, no trigger change, no detector change this
wake. Re-open remains a calm warm row (same digest, comparable `N`) with
role-view user above 1.1 CPU-s, or a measured change in the fstatat floor;
a fold-total detector becomes actionable only when the burst band holds
more than one current-digest calm pair.

### 10.211 The 32.7% digest gap at six pairs is still one reversed pair, and every RED is single-cause (2026-12-16)

10.204 left a named test: a role-view digest with at least 6 calm comparable
pairs and a max slower gap above the 20% bar would change its conclusion.
The current digest (`96f41f34`, unchanged since 2026-12-15T01:12Z, 11 rows)
now meets the pair count exactly, so this wake ran that test on the retained
history (`artifacts/rust-plan-20261107/rust-measurement-history.jsonl`, still
692 rows; the 00:25Z row is the latest, no producer row landed since 10.210).

Replaying `checks/rust-measurement.py`'s `_calm_pair_gaps` under
`_fold_child_digest_of` gives the current digest 6 qualifying pairs, signed
gaps `+32.7%, +5.3%, -28.3%, -6.7%, -5.0%, +1.8%` (median 6.0%, published
`digest_pair` still `open`). The maximum is one pair only: senses user
0.659 CPU-s at 14:17:57Z -> 0.979 at 17:20:50Z (both calm, N 2->0,
comparable). The very next senses pair reverses it, 0.979 -> 0.702
(-28.3% in the check's `(b-a)/max(a,b)` convention), and every later
current-digest reading is at or below 0.702. No warm current-digest reading
exceeds 1.074 CPU-s user, under the 1.1 reopen bar (10.208/10.210), and the
same-pin `calm_pair` is `closed` (9 pairs, max gap 16.2%). [INFERENCE] At
exactly six pairs the 32.7% is still the noise floor of one reversed
adjacent pair, not a step: a regression would hold the later readings up,
and they fell to the band minima (0.622/0.621 at 00:25Z). 10.204's
conclusion stands at its own threshold; a *second*, independent pair above
the bar, or a median step between digests, is what would reopen it.

Second finding, from the same replay: all 52 red rows are single-cause.
Decomposing by the checker's own verdict rule (line 1591: `over` or
`disagree` or binary `drift`/`broken`): 30 drift-only (every one a
`mishe-records` or `mishe-role-view` source differing between the install
commit and the release pin, e.g. the last three reds 2026-12-14T23:22Z to
2026-12-15T00:23Z, all `mishe-role-view/mishe-records` drift with `over: []`),
18 over-only (reader CPU/RSS trigger), 4 disagree-only (cached view !=
rebuilt on a still tape), 0 mixed, 0 broken. So no red row in the retained
history hides a performance trigger behind a drift verdict, and none
combines causes: the last performance red is older than the drift reds and
the detector's causes stay separable without a code change.

Decision: unchanged. No seam, no trigger change, no detector change this
wake; no code changed. Re-open remains a calm warm row (same digest,
comparable `N`) with role-view user above 1.1 CPU-s, a second independent
calm pair above the 20% bar under the current digest, or a measured change
in the fstatat floor. The fold-total detector stays not-actionable: the
burst band still holds one current-digest point (10.210).

### 10.212 The 01:27Z row adds two >20% gaps on one transition, and PSI explains the jump (2026-12-16)

10.211 left a named test: a second independent calm pair above the 20% bar
under the current digest (`96f41f34`) would reopen its conclusion. The next
producer row landed at 01:27:25Z (pin `7ded3692`, green, `over: []`, no
drift, 198,692 V / 0 N / 115,488 S both roles; retained history now 693
rows, 489 green). Replaying `checks/rust-measurement.py`'s `_calm_pair_gaps`
under `_fold_child_digest_of` gives the current digest 8 qualifying pairs:
the six from 10.211 plus +24.1% (senses 0.622 -> 0.820) and +25.9% (genome
0.621 -> 0.838) from 00:25:32Z -> 01:27:25Z. By the letter of 10.211 that
is a second pair over the bar; by its reasoning it is not independent
evidence, and this wake does not reopen on it.

Both new gaps share one row transition and one second row, so they are one
event counted twice, not two independent pairs. The baseline was the band
minimum (00:25Z, the 10.210 minima 0.622/0.621, CPU PSI some avg10 at most
1.3/1.07 before/after), and the new row ran under CPU PSI 6.19-7.78 and IO
PSI 6.91-7.12 (guard load1 8.93, slice cpu full 6.11). Across all 23 warm
current-digest readings (`N` at most 6), user time tracks CPU PSI: readings
at PSI at most 3 have median user 0.626 CPU-s (n=6, max 0.702); readings at
PSI at least 6 have median 0.816 (n=15, max 1.074). Correlation user~CPU-PSI
is 0.58, user~IO-PSI 0.01. [INFERENCE] The 10-bar `_calm` gate admits the
whole 6-8% band, so a min-to-mid-PSI adjacent pair manufactures a >20% gap
on an unchanged binary exactly as observed; a regression would hold later
readings up across distinct transitions at low PSI, and no warm
current-digest reading exceeds 1.074 user, still under the 1.1 reopen bar
(10.208). Published state agrees: `calm_pair` closed (9 pairs, max 16.2%);
`digest_pair` by-digest for `96f41f34` open on the historical 32.7% (8
pairs, median absolute gap 15.4%, max wait 0.679 s).

RED anatomy is unchanged on the longer history: 52 reds, still 30
drift-only, 18 over-only, 4 disagree-only, 0 mixed, 0 broken.

Decision: unchanged. No seam, no trigger change, no detector change, no
code changed. The 01:27Z jump is pressure-band placement, not a step.
Re-open remains a calm warm row (same digest, comparable `N`) with
role-view user above 1.1 CPU-s, a pair above the bar whose later reading
ran at CPU PSI at most 3 across a distinct transition, or a measured
change in the fstatat floor. The fold-total detector stays
not-actionable: the burst band still holds one current-digest point
(10.210).

### 10.213 The 10-bar calm gate manufactures both >20% gaps; a tighter bar starves the digest (2026-12-16)

10.212 inferred that the 10-bar `_calm` gate admits the whole 6-8% CPU-PSI
band, so a min-to-mid-PSI adjacent pair manufactures a >20% gap on an
unchanged binary. No producer row landed since 01:27:25Z (retained history
still 693 rows; latest `measured_at 2026-12-16T01:27:25Z`, pin `7ded3692`,
green, `over: []`), so this wake ran the counterfactual on the retained
history instead of re-reading the same row: replay
`checks/rust-measurement.py`'s `_calm_pair_gaps` under
`_fold_child_digest_of` at `CALM_PSI_BAR` 3 / 5 / 7 / 10.

At bar 10 the current digest (`96f41f34…`) has 8 pairs, gaps
`+32.7, +5.3, -28.3, -6.7, -5.0, +1.8, +24.1, +25.9%` (median absolute
15.4%). At bar 7 and bar 5 it has exactly 1 pair, `-5.0%` (the
22:05:05Z -> 00:25:32Z senses pair, max PSI 1.30/3.25); at bar 3 it has
0 pairs (22 adjacent considered, all 22 blocked `not_calm` — one of the
22:05 pair's later readings ran at IO PSI 3.25). Both >20% slower gaps
vanish below bar 10 because each is a second-reading PSI excursion: the
32.7% pair's later reading (17:20:50Z senses) ran at CPU PSI 8.84 after
3.60, and the 01:27Z pair's later readings ran at 6.67/7.78 after
1.30/1.07. The pooled verdict also collapses (63 pairs at bar 10, 26 at
7, 14 at 5, 2 at 3), so tightening the bar does not sharpen the
diagnostic — it starves it: the current digest would sit at `unknown`
(1 pair, -5.0%) or 0 pairs, and no future regression under that digest
could be seen at all. Tightening is therefore not installed.

The sharper statement 10.212 asked for, from the same replay: across the
8 current-digest pairs, every pair whose later reading ran at CPU PSI
at most 3 is at most +1.8% slower (`-28.3, -6.7, -5.0, +1.8%`), and both
pairs over the bar have later-reading CPU PSI 6.67 or higher. The
warm-reading PSI split behind 10.212 reproduces exactly on the 23 warm
readings (`N` at most 6): CPU PSI at most 3, median user 0.626 CPU-s
(n=6, max 0.702); 3-6, median 0.652 (n=2); at least 6, median 0.816
(n=15; calm subset max-PSI <10: n=5, median 0.820). Correlation
user~CPU-PSI is 0.58 (slope 0.0048 CPU-s per PSI point, intercept
0.682 at PSI 0), user~IO-PSI 0.01. [INFERENCE] User time carries a
~0.005 CPU-s-per-PSI-point pressure term on top of a ~0.62-0.68 CPU-s
base; a 20% gap on a 0.65 CPU-s base is ~0.13 CPU-s, reachable by a
~25-point PSI swing alone — well inside the 10-bar gate's admission
window. The published verdict already names the pressure it ran under
(`max_psi` in every `calm_pair`/`digest_pair` reason), so no detector
change earns its place today.

Decision: unchanged. No seam, no trigger change, no detector change, no
code changed. Re-open remains a calm warm row (same digest, comparable
`N`) with role-view user above 1.1 CPU-s, a pair above the bar whose
later reading ran at CPU PSI at most 3 across a distinct transition
(currently none: the largest such slower gap is +1.8%), or a measured
change in the fstatat floor. The next producer row (~02:27Z onward)
remains the named sample: a fall back toward the 0.62-0.70 band confirms
noise; a distinct-transition pair above the bar at later-reading CPU
PSI at most 3 reopens the digest conclusion. The fold-total detector
stays not-actionable: the burst band still holds one current-digest
point (10.210).

### 10.214 Pressure does not explain the pair gaps, and a max-based verdict cannot separate noise from a step (2026-12-16)

10.213 inferred from the warm-reading correlation (user~CPU PSI 0.58) that
the >20% gaps are PSI band placement. At pair level that inference does not
hold, and this wake checked the pairs themselves instead of the readings.
The producer row that had been the named sample landed mid-wake at
03:30:08Z (pin `06f75766`, green, `over: []`, V 198,694 / N 0 / S 115,514
both roles): senses ran 0.729 user CPU-s at CPU PSI 9.25, genome 0.687 at
11.2/14.24.

Replaying `_calm_pair_gaps` over the whole retained history under both keys
(`_pin_of` and `_fold_child_digest_of`) gives 73 calm, comparable pairs. The
signed gap correlates -0.05 with the pair's peak CPU PSI and 0.24 with the
later reading's PSI; the least-squares slope is -0.0024 per PSI point
(intercept +0.7%). A pressure term would be positive and steep, as it was
per reading in 10.213 (+0.0048 CPU-s per point on a ~0.65 CPU-s base); at
pair level there is none, because a gap is a difference of two noisy
readings and its variance (~2 sigma^2) is dominated by per-reading noise
rather than by a shared pressure offset. [INFERENCE]

Two counterexamples carry the same point:

- The newest pair, 01:27:25Z -> 03:30:08Z senses, is -11.1% (0.820 ->
  0.729) with the later reading at CPU PSI 9.25, higher than the 6.19-6.67
  under which the +24.1% pair ran. More pressure, fewer CPU-s.
- Low-pressure slower pairs already exist in history: 2026-12-07
  02:38:48Z -> 03:39:49Z senses 0.954 -> 1.198 (+20.4%, CPU PSI 2.08/2.06)
  and 2026-11-30 02:55:43Z -> 03:56:53Z (+18.4%, 0.87/2.20).

So 10.212/10.213's reopen criterion "a pair above the bar whose later
reading ran at CPU PSI at most 3" is not regression-specific: it is
already satisfied on the historical record. It stays as evidence of what a
pair ran under, not as a trigger.

Median beside max, per fold-child digest: three groups are `open` by max
(+23.0, +20.4, +32.7%); their median signed gaps are +3.4, -6.5 and +1.8%
and their median absolute gaps 9.7, 9.1 and 11.1%. The max/median-abs
ratios are 2.4, 2.2 and 2.9, inside the 1.4-3.0 of the three closed eras
with more than two pairs, so the 32.7% does not single out the current
digest either. With n at most 26 pairs and a noise half-width near 9-11%,
a 20% bar on the maximum cannot distinguish a step from noise in any era.

Decision: no detector change this wake. The evidence supports requiring a
run (a median over consecutive pairs, as network did for COLLAPSE in
544755037) rather than one maximum, but the open/closed semantics are
pinned by existing tests and the bar needs a design: the named next test
is to compare max against a median of the last 3 pairs on every era of the
retained history plus a synthetic 10% step, and require the chosen rule to
catch the step in every era while keeping the eras closed today closed.
Re-open: a group whose median gap, not just its maximum, exceeds the bar;
or a low-PSI slower run with a rising median across distinct transitions.

### 10.215 The pair statistic cannot see an era step, and no pairing rule fixes it (2026-12-16)

10.214 named the test: compare max against a median of the last 3 pairs on
every era of the retained history plus a synthetic 10% step, and install only
a rule that catches the step in every era while keeping today's closed eras
closed. This wake ran that test and the wider calibration behind it on the
retained history (695 rows, latest 03:30:08Z) by importing
`checks/rust-measurement.py`'s own helpers read-only. No code changed.

The named rule fails. Scaling a whole era by 1.10 leaves every within-era gap
bit-identical in all seven eras with pairs (10->10, 26->26, 6, 4, 7, 2, 9
pairs): a pair gap is a ratio of two readings inside one era, so a step at
an era boundary cannot appear in it by construction. Stepping the second
half of an era instead, the last-3 median exceeds the 20% bar in only 1 of
7 eras (the current digest `96f41f34`, +24.1%), while the max does in 4 of
7. Resampling each era's own gap magnitudes 4000 times, `P(max opens)` is
0.40-0.89 under the null in the two largest eras and never moves by more
than 0.05 when a 10% step is injected: the max is almost entirely noise.

Levels do carry the signal. Per-era median calm user CPU-s, in history
order: records 1.155, 1.139, then role-view 0.909, 0.784, 0.780, 0.849,
0.798 and the current digest 0.662 (n=12, bootstrap 95% CI [0.626,
0.774]). The current era is the fastest on record, ~17% below its
predecessor, so the open 32.7% max is within-era noise rather than a
regression. A two-sample bootstrap on era medians (later era vs the
pooled, era-normalised history) has a 3-10% false-positive rate on random
splits and catches a 10% step in 16-65% of draws per era depending on n:
honest, but underpowered at the 4-12 readings an era holds.

Decision: no detector change. The published pair verdict stays max-based
and keeps its documented limit (it can only see within-era movement), and
no alternative rule is installed because none passed the power test.
Re-open: a level step between eras that survives a two-sample test at
n>=20 readings per era, or a pair rule shown to catch a 10% step in every
era at a false-positive rate under 10%. Until then the 1.1 CPU-s warm
reading bar (10.208) stays the only regression trigger.

### 10.216 The n>=20 re-open bar was for the wrong design; the installable detector is powered at n=12 (2026-12-16)

10.215 left the re-open condition as "a level step surviving a two-sample
test at n>=20 per era". That n was a guess, and for the wrong design:
the two-sample equal-n form is indeed underpowered (this wake's
replay on the 171 era-normalised calm levels: null-calibrated median
difference, power for a +10% step 0.53 at n=12, 0.75 at n=20, 0.81 at
n=24, 0.89 at n=30; scripts in
SITE/artifacts/rust-plan-20261107/plan-10.216/). The detector that
would actually be installed is not equal-n: it compares the current
era's median against the pooled normalised baseline built from all
prior eras (n=171 here), a one-sample test. That form is powered far
earlier: power for +10% is 0.83 at n=12, 0.87 at n=14, 0.97 at n=20
(false positive ~0.05 by construction at the 95% null threshold), and
0.99 for +15% at n=14. The current era already sits at n=14 calm
readings (median 0.662 CPU-s, unchanged since 10.215; one new producer
row landed at 04:31:05Z, 696 rows total).

Decision: no detector change — the current era is 17% *faster* than
its predecessor, so there is no step to detect, and installing a
detector whose only present output would be "green" adds machinery
ahead of its first positive. What changes is the criterion: the
re-open bar is now n>=12 current-era calm readings against the pooled
prior baseline (one-sample, 95% null threshold), not n>=20 per era.
At that n a +10% era-over-era step is detected with ~83% probability
at a ~5% false-positive rate. Until that test flags on real data, the
1.1 CPU-s warm-reading bar (10.208) remains the only regression
trigger, and the pair verdict keeps its documented within-era limit.

### 10.217 The pooled baseline in 10.216 is not a reference level; the installable form is predecessor-referenced and one-sided (2026-12-16)

10.216 left the re-open bar as "n>=12 current-era calm readings
against the pooled prior baseline (one-sample, 95% null threshold)".
That wording conflates two things this wake separates by replaying
the test sequentially over every era on the retained history
(696 rows, latest 04:31:05Z, unchanged since 10.216; scripts in
SITE/artifacts/rust-plan-20261107/plan-10.217/). The era-normalised
pool (each prior era divided by its own median) has median 1 by
construction: it calibrates the null threshold, but it is not a
level a current median can be compared against in CPU-s. A
reference level in CPU-s must come from prior medians, and the
choice matters:

- Median of prior era medians: current era dev -22.0% (0.662 vs
  0.849), one-sided 95% threshold at n=14 is +5.2% (`rp217b.py`).
  No era flags positive. This reference is stable but stale: it
  still contains the two ~1.14 CPU-s records-era medians, so it
  understates a step arriving after several faster eras.
- Pooled raw prior levels: median 1.079 CPU-s, current dev -38.6%.
  Worse: the two large slow eras dominate by count (28+92 of 157
  prior readings), so the "baseline" is mostly the oldest code.
- Immediate predecessor median: current dev -17.0% (0.662 vs
  0.798), threshold +5.2% at n=14. This is the level a step is
  actually measured from, and the only reference under which a
  future +10% step is the event 10.216 priced at power 0.83-0.99.
  Its cost is visible in the same replay: era 5 (n=11, median
  0.849 vs predecessor 0.780, +8.8% against a +5.7% threshold)
  flags positive on real history. That era closed on the pair
  verdict and the 1.1 CPU-s warm bar, so a predecessor-referenced
  detector installed alone would have reopened the slice there —
  a false positive at the sequential level the replay exhibits,
  not merely the ~5% per-test rate. Eras 1-4 and 6-7 do not flag
  under either reference; the pooled-normalised pool (n=171)
  remains the null calibration, as in 10.216.

Per-role, the current era is uniform: senses n=8 median 0.680,
genome n=6 median 0.647, both ~21% under their prior-median
references, max 0.979 CPU-s, nothing over the 1.1 CPU-s warm bar.
No role-specific step is hiding inside the pooled n=14.

Decision: no detector change, and the 10.216 criterion is
restated precisely. The installable one-sample test is:
current-era median vs immediate predecessor-era median, n>=12
current-era calm readings, one-sided + against the pooled
era-normalised 95% threshold (+5.7% at n=12, +5.2% at n=14,
+4.6% at n=20); a flag additionally requires the current median
to exceed its predecessor's by that threshold *and* a calm reading
over the 1.1 CPU-s warm bar within two producer rows, so
the era-5 replay false positive would be held, not acted on.
(10.219 later narrowed this pair-or-warm wording: the warm leg is
the corroboration floor and a `digest_pair` open state counts only
when its largest slower gap is at/after the flag row with its later
reading over the warm bar or within 5% of the flagged median.)
Until that test flags on real data, the 1.1 CPU-s warm-reading
bar (10.208) remains the only regression trigger. Evidence:
`rp217.py` (sequential two-sided replay, per-role), `rp217b.py`
(one-sided, both references), `rp217c.py` (pooled-raw reference,
thresholds by n). What would change this: a current-era median
over its predecessor by the threshold at n>=12 with warm
corroboration (see 10.219), or a new era whose first 12 calm readings already
median above the predecessor — then install the test in
`checks/rust-measurement.py` with the era-5 case as its named
false-positive regression test.

### 10.218 No new row, no trigger: the 10.217 restated test replays
clean on unchanged history, and the current era shows no within-era
drift (2026-12-16)

This wake was woken on the idle initiative with the same retained history
10.217 replayed: 696 rows, latest 2026-12-16T04:31:05Z, verdict green
(scripts in SITE/artifacts/rust-plan-20261107/plan-10.218/). Re-running
10.217's predecessor-referenced one-sided test (`rp218b.py`, reproducing
`rp217b.py` byte-for-byte on the same rows) gives the same verdicts:
current era n=14, median 0.662 CPU-s vs predecessor 0.798 CPU-s (-17.0%,
threshold +5.2% at n=14), no flag; sequentially the first 12, 13 and 14
calm readings of the current era all sit at -17.0% to -17.4% against the
predecessor, so the n>=12 gate is already satisfied and still does not
fire. Era 5 remains the sole sequential flag on real history (+8.8% vs
+5.7% at n=11), the named false positive the warm corroboration
requirement exists to hold (10.219).

Two checks 10.217 did not make, on the same rows:

- Within-era drift: the current era's 14 calm readings run 0.659, 0.630,
  0.979, 0.665, 0.702, 0.655, 0.610, 0.622, 0.621, 0.820, 0.838, 0.729,
  0.649, 0.666 CPU-s (`rp218d.py`). First-half median 0.659 vs second-half
  0.666; index/value correlation -0.021. There is no upward drift inside
  the era for a level test to miss — the era is flat at the lower level,
  not climbing toward its predecessor. Per-role it stays uniform
  (senses n=8 median 0.680 max 0.979; genome n=6 median 0.647 max 0.838),
  and no calm reading exceeds the 1.1 CPU-s warm bar (0/14).
- Component medians across eras (`rp218c.py`): the retired
  mishe-records/mishe-tape pipeline (eras 0-1, fold_user medians 1.155 /
  1.139 CPU-s) against the single Rust role-view child (eras 2-10) shows
  no component rising behind the falling total: `fold_cpu_s` median
  falls 1.54 -> 1.40 -> 1.47 -> 1.42 -> 1.30 CPU-s across eras 4, 6, 8, 9,
  10, `children_cpu_s` 1.30 -> 1.15 -> 1.23 -> 1.19 -> 1.06, and peak RSS
  is flat-to-falling (90,334 -> 78,764 KB). The only series moving the
  other way is corpus size (`entries` 33,374 -> 36,403 between eras 7 and
  10), which the lower CPU absorbs: cost per entry is down, not up.

Decision: no detector change and no code change. The 10.217 restated
criterion stands as narrowed by 10.219 — install the test in
`checks/rust-measurement.py` only when a current-era median exceeds its
predecessor by the pooled threshold at n>=12 AND a calm reading crosses
the 1.1 CPU-s warm bar within two producer rows (the warm leg is the
corroboration floor; a `digest_pair` open state corroborates only
when its largest slower gap is at/after the flag row with its later
reading over the warm bar or within 5% of the flagged median,
per 10.219), or a calm reading crosses the 1.1 CPU-s warm bar
(10.208). Until then the warm bar remains the only
regression trigger. What would change this: either trigger firing on a
new producer row; a within-era upward drift in the current era (the
second-half median over the first by more than the n=7 threshold) would
also reopen the detector question on its own. Evidence: `rp218.py`
(era map), `rp218b.py` (10.217 replay + sequential n=12/13/14),
`rp218c.py` (component medians by era), `rp218d.py` (within-era drift).

### 10.219 Two new rows, no trigger; the corroboration leg needs a
### direction and a warm anchor (2026-12-16)

This wake (07:20Z) re-ran 10.218's replay on a moved history: 698 rows
(was 696), latest 2026-12-16T06:32:33Z, verdict green (scripts in
SITE/artifacts/rust-plan-20261107/plan-10.219/). The current usable era
is now n=16 calm readings, median 0.665 CPU-s vs predecessor 0.798
(-16.6%, pooled one-sided 95% threshold +4.8% at n=16, +5.3% at n=15;
`rp219.py`). Sequentially n=12/13/14/15/16 sit at -17.0/-17.4/-17.0/
-16.7/-16.6%, no flag at any n. Era 5 remains the sole sequential flag
(+8.8% vs +5.7% at n=11). No calm reading crosses the 1.1 CPU-s warm bar
in any role-view era (0/16 current; eras 2-7 also 0 over 1.1, max 1.001;
`rp219b.py`). Per-role halves stay flat (senses first-half median 0.680
vs second 0.692; genome 0.630 vs 0.681) and the within-row paired diffs
are centred on zero (7 pairs, median +0.001 CPU-s, median |diff| 0.018),
so no role-specific step hides in the pooled median. Cost per tape entry
keeps falling across eras (median 36.4 ns/entry in era 0 to 20.3 in the
current era), absorbing the corpus growth 10.218 already priced.

The one new fact is about 10.217's corroboration leg, which no earlier
replay exercised on data. Read as "the pair verdict is open somewhere
in the era", the leg is already satisfied in the current era by noise:
`digest_pair_state` on current-era rows is open (max comparable slower
gap 32.7%, 12 pairs), and it opened at 2026-12-15T17:20:50Z on a single
senses reading (0.659 -> 0.979 CPU-s, +48.6% over the previous comparable
reading) that fully reversed at the next row (0.979 -> 0.702, -28.3%).
The era median never moved. In era 5 the same leg reads closed (max
slower gap 9.5%, 7 pairs) and the warm scan is clean (0/11 over 1.1,
max 1.001), so era 5 would be held under either reading — but a future
step colliding with one such spike pair would be "corroborated" by an
outlier that the level test itself correctly ignores. A pair gap is
pairwise noise dressed as corroboration unless its direction and level
agree with the step.

Decision: no detector change and no code change. The 10.217 criterion
is restated once more, precisely: install the test in
`checks/rust-measurement.py` only when the current-era median exceeds
its predecessor by the pooled threshold at n>=12 AND a calm reading
crosses the 1.1 CPU-s warm bar within two producer rows (the warm leg
is the corroboration floor); a `digest_pair` open state corroborates
only if its largest slower gap is between readings at or after the
flag row and its later reading is itself over the warm bar or within
5% of the flagged median — a reversed spike like 17:20Z does not count.
Era 5 remains the named false-positive regression case under this
reading (level flag, pair closed, warm clean). Until a flag fires on
real producer rows, the warm bar remains the only regression trigger.
What would change this: a flag with warm corroboration, a calm reading
over 1.1 CPU-s, or a within-era upward drift beyond the half-median
threshold 10.218 named. Evidence: `rp219.py` (sequential n=12..16,
paired diffs, per-role halves, cost/entry, producer cadence),
`rp219b.py` (per-era pair states, consecutive comparable gaps,
sequential digest_pair timing in the current era and era 5, warm scan).

### 10.220 Two new rows, no trigger; residual CPU PSI inside the calm
### band correlates with fold-user cost (2026-12-16)

This wake (08:34Z) replayed 10.219 on a moved history: 700 rows (was
698), latest 2026-12-16T08:34:44Z, verdict green (scripts in
SITE/artifacts/rust-plan-20261107/plan-10.220/). Of the two new rows,
2026-12-16T07:34:10Z is green but carries no calm readings — its host
CPU PSI was 17.0-17.5% against the 10% calm bar and load1 47.77 — so it
is excluded as designed. 2026-12-16T08:34:44Z is calm on release
18c29b689: fold-user senses 0.746, genome 0.715 CPU-s.

The current usable era is now n=18 calm readings, median 0.679 CPU-s vs
predecessor 0.798 (-14.9%, pooled one-sided 95% threshold +4.7% at
n=18, +4.8% at n=17; `rp220.py`). Sequentially n=12..18 sit at
-17.0/-17.4/-17.0/-16.7/-16.6/-16.5/-14.9%, no flag at any n. Era 5
remains the sole sequential flag (+8.8% vs +5.7% at n=11). No calm
reading crosses the 1.1 CPU-s warm bar in any role-view era (0/18
current, max 0.979; era 5 max 1.001). Paired senses-genome diffs stay
centred on zero (8 pairs, median +0.015, median |diff| 0.024).

Two checks 10.219 did not make:

- Within-era drift: current-era halves (n=9 each) read first median
  0.655 vs second 0.715 CPU-s, +0.060. 10.218 named this comparison
  without a numeric null; this replay defines one as two independent
  half-size medians drawn from the era-normalised prior pool (20,000
  resamples, 95th percentile): +0.097 CPU-s at n=9. The observed
  +0.060 is below it, so no trigger — but this is the first upward
  half-median direction since the era opened, and it coincides with a
  pressure shift (below).
- Host CPU PSI inside the calm band (`guard.cpu_pressure_some_avg10`,
  the row's average at measurement time) correlates with fold-user
  cost in the current era: Pearson 0.70, Spearman 0.81, n=18; first-half
  median PSI 1.75 vs second-half 3.74. High-PSI calm rows sit at the
  top of the era (01:27Z PSI 7.7: senses 0.820, genome 0.838; 17:20Z
  PSI 3.9: senses 0.979), low-PSI rows at the bottom (<1.5%: 0.61-0.66).
  Across all role-view eras the pooled era-normalised correlation is
  +0.45 (n=55), but per-era signs are mixed: era 5 +0.63 (its highest
  reading, genome 1.001, is its highest-PSI row at 7.13; n=11), era 3
  -0.14, era 4 -0.24, era 2 -0.60 (n=4). So this is a confound inside
  the 10% calm gate, not a proven cause; a plausible mechanism is host
  CPU/SMT contention inflating user time even before the calm gate
  trips.

Decision: no detector change and no code change; no trigger fired.
Record the calm-band pressure confound as a constraint on the future
10.217 test: when the predecessor-referenced test is eventually
installed, a residual pressure rise (like the current era's PSI median
1.75 -> 3.74) must not be read as a code step, and the within-era
drift check must not fire on a pressure-driven half-median rise alone.
The 1.1 CPU-s warm bar remains the only regression trigger. What would
change this: a calm reading over 1.1 CPU-s, a predecessor flag at
n>=12 with 10.219 warm corroboration, a within-era upward half-median
beyond the null threshold, or a controlled same-release measurement at
low vs moderate host CPU PSI that confirms or refutes the pressure
slope. Evidence: `rp220.py` (sequential n=12..18, half-drift null,
pressure correlations, paired diffs, eras, warm scan).

### 10.221 The 10:36Z row: no trigger, and the calm-band pressure correlation is not stable (2026-12-16)

This wake (11:09Z) replayed 10.220 on a moved history: 701 rows (was
700), latest 2026-12-16T10:36:31Z, verdict green, no error
(`rp220.py`). The new row is calm: host CPU PSI 3.57, IO 0.21; the
worst per-reading PSI across the senses and genome folds is 8.44, under
the 10 calm bar. Fold-user senses 0.691, genome 0.676 CPU-s on the
current era.

The current usable era is now n=20 calm readings, median 0.6835 CPU-s
vs predecessor 0.798 (-14.3%; sequential 95% threshold +4.7% at n=18
and no flag at n=12..18: -17.0/-17.4/-17.0/-16.7/-16.6/-16.5/-14.9%).
Era 5 remains the only sequential flag. No calm reading crosses the
1.1 CPU-s warm bar (max 0.979). Paired senses-genome diffs stay centred
on zero (9 pairs, median +0.015). Within-era halves +0.037 vs the
half-size null 95th percentile +0.090: no trigger.

The one new check is 10.220's pressure confound. 10.220 reported
Pearson 0.70 (Spearman 0.81) between fold-user cost and
`guard.cpu_pressure_some_avg10`, the row's host CPU PSI average. That
statistic uses one pressure number per row and ignores IO PSI, while
the calm gate admits a reading on the max of CPU and IO PSI before and
after each fold. Recomputed on that per-reading max, the same current
era reads Pearson **0.397** (n=20), a permutation two-sided p of
**0.078** (20,000 draws), and 0.456 after dropping the two highest-PSI
readings. Host CPU PSI alone gives 0.549. So the positive association
is real in sign but its size is not stable at this n; 0.70 is one draw,
not a measured slope.

The slope itself is mixed across eras: per-era least squares gives a
median +0.012 CPU-s per PSI point, positive in 5 of 8 eras (era 0
+0.221 dominates on 28 readings spanning 12.9 CPU-s), and 0.022 in the
current era. A +2 PSI shift therefore predicts roughly +0.04 CPU-s
(+6%), far short of the -14.3% step.

That step is not a pressure artifact in the other direction either:
restricting current and predecessor readings to those under PSI 4 makes
the step **-17.9%** (n=7 vs 4), not smaller. Since pressure associates
with higher cost, a quieter subset should shrink a pressure-driven step;
it grew.

Decision: no detector change, no code change. The 1.1 CPU-s warm bar
stays the only regression trigger, and the pressure confound stays a
constraint on the future 10.217 install: a residual pressure rise must
not be read as a code step. What would change this: a calm reading over
1.1 CPU-s, a predecessor flag at n>=12 with warm corroboration, an
upward half-median beyond the null, or a controlled same-release
low-vs-moderate PSI measurement. That measurement needs a quiet host
(CPU PSI avg10 < 2 and load1 < 8); at 11:10Z load1 was 16 and the 60s CPU
PSI average 33%, so it is UNKNOWN until the host is quiet.
### 10.222 The 11:38Z non-calm row and 12:39Z calm row: no trigger, and the calm-band pressure association weakens beyond the gate (2026-12-16)

This wake (12:37-12:42Z) replayed 10.220 on a moved history: 703 rows
(was 701), latest 2026-12-16T12:39:08Z, verdict green, no error
(`rp220.py`). Two new rows. 2026-12-16T11:38:22Z is not calm (CPU PSI
14.66 -> 12.91 -> 12.02, IO 0.53-1.08, load1 6.14) and is excluded as
designed; its fold-user cost is senses 0.739, genome 0.699 CPU-s.
2026-12-16T12:39:08Z is calm (max CPU/IO PSI 4.83): senses 0.763,
genome 0.665 CPU-s.

The current usable era is now n=22 calm readings, median 0.6835 CPU-s
vs predecessor 0.798 (-14.35%, unchanged). Sequential n=12..18 stay
unflagged (-17.0/-17.4/-17.0/-16.7/-16.6/-16.5/-14.9%); no calm reading
crosses the 1.1 CPU-s warm bar (max 0.979); 10 paired senses-genome
diffs have median +0.022; within-era halves +0.033 vs the half-size
null 95th percentile +0.087 at n=11.

New check (`rp222.py`): does the 10.220/10.221 calm-band pressure
association hold beyond the calm gate? Pooling all current-era readings
(40 points: 22 calm, 18 non-calm) gives Pearson 0.14 (permutation
two-sided p=0.281, 20,000 draws) for fold-user cost against the
per-reading max CPU/IO PSI, against 0.383 (p=0.077) on the calm subset
alone. The non-calm median is 0.734 CPU-s vs calm 0.683 (+7%); the
11:38Z row at max PSI ~13-15 reads 0.739 / 0.699, about +5% over the
calm median, not the +20+% a +2 PSI shift at the +0.022 CPU-s/PSI
current-era slope would imply. Bucket medians by max CPU/IO PSI rise
weakly and monotonically (0-4: 0.655, n=7; 4-10: 0.702, n=15;
10-20: 0.714, n=10; 20+: 0.812, n=8, outlier aside) but stay inside
the era spread and under the 1.1 bar except the known 3.747 outlier.

Decision: no detector change, no code change. The 1.1 CPU-s warm bar
remains the only regression trigger, and the calm-band pressure
association stays a within-band caveat, not an extrapolable slope.
What would change this: a calm reading over 1.1 CPU-s, a predecessor
flag at n>=12 with warm corroboration, an upward half-median beyond
the null, or a controlled same-release low-vs-moderate PSI measurement.
That measurement still waits on a quiet host: at 12:41Z CPU PSI avg10
was 1.74 and load1 7.67, but memory PSI avg10 was 17.07, so no
controlled measurement ran and it stays UNKNOWN. Evidence: `rp220.py`
(replayed) and `rp222.py` under SITE/artifacts/rust-plan-20261107/.

### 10.223 The 14:41Z high-PSI row stays under the bar; four skipped rows and a digest-selector trap in the replay (2026-12-16)

Replayed 10.220/10.222 on the moved 708-row history (latest
17:44:23Z). The 14:41:15Z row is green but not calm (max CPU/IO PSI
22-24): senses 0.847, genome 0.751 CPU-s. In the current era that makes
42 points (22 calm, 20 non-calm); calm median is unchanged at 0.6835
CPU-s, non-calm median 0.745 (+9%), and the calm-band Pearson against
max CPU/IO PSI is unchanged (0.383, p=0.077); pooling all 42 gives 0.137
(p=0.291). Bucket medians stay ordered (0-4: 0.655, n=7; 4-10: 0.702,
n=15; 10-20: 0.714, n=10; 20+: 0.812, n=10). No reading crosses the 1.1
CPU-s warm bar; rp220 still reports n=22 calm, -14.35% vs predecessor,
no sequential flag. Decision: no detector change.

Two operational facts from the same rows. First, 13:39Z, 15:41Z,
16:43Z and 17:44Z are all `skipped` (exit 3, slice cpu pressure full
avg10 above 10), so the rust-measurement signal is UNKNOWN on stale
skips; 01fbee564 adds the re-poll wait and delivery 181133 carries it.

Second, `rp222.py` keyed its era off `rows[-1]`. When the latest row is
a skipped row, its digest is None, so the filter pooled all 446
no-digest rows from earlier eras (median 1.7 CPU-s) instead of the
current 42-point era. `rp223.py` selects the latest digest with a calm
reading instead. Use that selector in future replays; the 10.222
numbers above were recomputed from the era digest and still hold.
Evidence: `rp220.py` and `rp223.py` under
SITE/artifacts/rust-plan-20261107/.

### 10.224 The re-poll change is delivered and observed on the live measurement consumer (2026-12-16)

Delivery 181133 completed at 18:47:12Z and promoted pin 79e71270,
which includes 01fbee564 (re-poll a busy slice before skipping). The
release record is phase `delivered`, `activated=true`, `observed=true`,
and `runtime/current` resolves to `releases/79e71270...`. That release
record's review is still `inconclusive` (asynchronous; not a hold).

The 18:45:14Z hourly run fired before the promotion and therefore ran
the old pin a4be8c26, which is why its history row has no
`quiet_wait_s`. A manual run at 18:55:04Z after the promotion ran the
new release (`commit 79e71270`) and exited 0 with
`quiet_wait_s: 0.0` in the guard: senses 1.372 CPU-s (reader 0.246 +
child 1.126), genome 1.267 CPU-s (reader 0.212 + child 1.056), views
equal, cache hit, under the 5.0 CPU-s trigger. The host was quiet, so
that run did not exercise the re-poll loop; the unit test
`test_busy_host_is_repolled_before_the_skip` covers it, and the next
busy hourly run is the live observation. Evidence: history row
2026-12-16T18:55:11Z in
SITE/artifacts/rust-plan-20261107/rust-measurement-history.jsonl and
`journalctl --user -u mishe-producer-rust-measurement.service`.

### 10.225 The arm-tail owed fix is delivered and observed; no seam is open (2026-12-17)

Observed 16:51-16:53Z. `runtime/current` resolves to `d79f84e4b`, which
contains `dda6db3` (owed: do not cache partial guard spans after a guard
archive read fails); promotion a9efe4126 and the commits after it also
landed. Release `57c5e5008` was created at 16:52Z and
`delivery-cadence.last` has it started, so the pin is still moving
through the ordinary cascade. The three subscribed producers are GREEN:
`rust-plan-progress` ran 16:51:24Z (`exit=0 wall_age=1808s
plan_bytes=306353`), `rust-measurement` GREEN at 16:10Z, and
`initiatives-rust-plan` GREEN (0 open). The `rust-measurement` detail is
the same clean quiet-host row quoted on the wall: senses 1.369 CPU-s and
genome 1.199 CPU-s, view equal, cache hit, under the 5.0 CPU-s /
204,800 KB triggers. The latest history row is 16:10:12Z, green on
release `ea4a69e7`; `git diff ea4a69e7 d79f84e4` touches only four
Python files (`engine_router.py`, `owed.py`, `signal_store.py`,
`wake.py`) and zero `rust/` paths, so the retained sample still
describes the live pin's Rust bytes.

Standing question: no seam is open at the current profile. Nothing
cheaper than the measured slices is proposed; the re-open condition is
unchanged: a calm reading over 5.0 CPU-s or 204,800 KB, a calm
full-share verify over 0.9s, or differential evidence of a cheaper safe
scan. Next live observation is the next hourly `rust-measurement` row
(due ~17:10Z) and confirmation that the `57c5e5008` promotion lands.

### 10.226 Five green hourly rows and the pin move to aa776874; no trigger and no seam open (2026-12-17)

Observed 22:20-22:38Z. The retained history now holds 722 rows with the
latest at 22:17:20Z. Every completed hourly run since the 16:10Z row is
green with `over: []` and equal views: 18:12:31Z (`a1155a9af`),
19:13:00Z (`38802a832`), 20:14:30Z (`6a8681d83`), 21:16:14Z
(`bfb3bc2ad`) and 22:17:20Z (`2beedad84`); the 17:13 row was a host-guard
skip, not a verdict. The latest row measures senses reader 0.349 +
children 1.413 = 1.762 CPU-s at 77 MB and genome reader 0.276 + children
1.442 = 1.718 CPU-s at 67 MB; the role-view child peaks at 84,436 KB,
views agree, the live read is a cache hit, and all 8 installed binaries
match their digests (`drift` and `broken` empty).

Delivery moved the pin to release `aa776874e` (promoted 22:19:24Z;
`pin-delivery` GREEN and `moving-pin-delivery` VERIFIED for that commit).
`HEAD` is three docs/health commits ahead (`4ad1974bf`) and `pin-lag` is
GREEN. The measured release `2beedad84` is the pin's immediate parent;
the only commit between them is the health docs commit, and
`git diff 2beedad84 aa776874e -- rust/ checks/rust-measurement.py`
is empty, so the 22:17 row describes the live Rust bytes. The earlier
16:52Z release `57c5e5008` has been superseded by the ordinary cascade.

Replayed `rp220.py` and `rp223.py` on the moved history. The current
role-view era (`mishe-role-view:96f41f34...0d3bf1da`) has 60 points, 35
calm; calm median is 0.676 CPU-s vs predecessor 0.798 (-15.3%, was
-14.35% at n=22), maximum calm value 0.979 under the 1.1 CPU-s warm bar,
sequential n=12..18 stay unflagged (-17.0% to -14.9%), within-era halves
diff +0.017 against a null 95th percentile of +0.070, and calm-band
Pearson against max CPU/IO PSI is 0.278 (permutation p=0.107). The two
newest calm rows (21:16Z 0.797/0.739 and 22:17Z 0.903/0.941 user CPU-s)
are the highest calm values in the era and sit at CPU PSI up to 4.97;
the 20:14Z row is non-calm (CPU PSI to 10.88) and reads 0.867/0.756.
That is consistent with the retained within-band pressure association,
not a release regression: the fold-child digest is unchanged across the
era and decisions move only from V 198705/S 116447 to V 198706/S 116455
while fold time rises.

Standing question: no seam is open at the current profile and no
detector or code change is warranted. The re-open bars stay unchanged:
a calm reading over 5.0 CPU-s or 204,800 KB, a calm full-share verify
over 0.9s, or differential evidence of a cheaper safe scan. Next live
observation is the next hourly `rust-measurement` row (due ~23:17Z) and
the ordinary promotion of the three pending docs commits.

### 10.227 23:17 row green, pin moved to 8e1e65844; the live read now pays 0.11-0.16 CPU-s for a one-digest mishe-records pass (2026-12-17)

Observed 23:31-23:58Z. History now has 723 rows; the 23:17:57Z row is
green on release `06eb28ed3`, `over: []`, views equal, cache hit, and
all 8 installed binaries match digests (`drift`/`broken` empty). Senses
reads 0.348 + 1.311 = 1.659 CPU-s at 77 MB (child `mishe-role-view`
1.311, peak 84,352 KB); genome 0.239 + 1.074 = 1.313 CPU-s at 67 MB
(child peak 78,088 KB). Delivery moved the pin to `8e1e65844` at
23:30Z (`pin-delivery` GREEN, `moving-pin-delivery` VERIFIED,
`pin-lag` GREEN); `git diff 06eb28ed3 8e1e65844 -- rust/
checks/rust-measurement.py` is empty and the two commits are docs-only.

Replayed `rp223.py` on 723 rows: the current fold-child era has 62
points, 37 calm; calm median 0.676 CPU-s unchanged; calm-band Pearson
against max CPU/IO PSI 0.277 (perm p=0.098). The newest three calm
senses values (0.797, 0.903, 0.860) are three of the five highest calm
senses points in the era (ranks 2, 3, 5 of 19), while genome at the
same rows is 0.739, 0.941, 0.664 and at PSI 9.07 reads its normal
0.664. That is a new watch item, not a trigger: the values stay far
under the 1.1 warm bar and the 5.0 CPU-s re-open bar, and the
fold-child digest is unchanged across the era.

New finding on the live (cache-hit) read: from the 21:16Z row onward
each hourly live read spawns `mishe-records` for a single new
record-bearing entry (V:1) and pays 0.112-0.159 CPU-s for it:
21:16Z 0.128 (fold 0.333), 22:17Z 0.159 (0.456), 23:17Z 0.113
(0.329, reader 0.216). Earlier rows (04:00, 16:10, 18:12, 19:13,
20:14) show only the 0.001 CPU-s `mishe-tape` child; 18:12 and 19:13
were elevated already without mishe-records, so the shift is not a
single release step. The source is `rust/mishe-records/src/store.rs`:
`Store::load` runs one full covering-index scan of the
`records.verified.sqlite3` store (174,369 rows, 575 MB file, 382 MB
payload, 18.3 MiB map) on the first lookup of every pass, including a
pass with one digest (CONTRACT.md "How a pass reads the store").
`mishe-records` itself is ~34% of the live fold CPU on those rows.
A bounded candidate: look up a digest point-wise on the covering index
for the first few lookups and switch to the map scan only past a
measured break-even; predicted saving ~0.08-0.10 CPU-s per incremental
live read, with the contract note updated and a paired A/B on the live
pin to confirm before any cutover. Not implemented in this wake: the
change needs a capped cold build and an A/B, neither safe inside this
wake.

Standing question: the store's one-digest scan is now the cheapest
measured live-read seam; the 5.0 CPU-s re-open bars stay unchanged.
Next action: prepare the adaptive lookup change and paired A/B in a
fresh wake, and read the ~00:17Z hourly row; watch the senses calm
values.

### 10.228 Point lookup on the covering index replaces the one-digest full scan; live and delivered (2026-12-18)

Closed the 10.227 seam. `Store` in `rust/mishe-records/src/store.rs` now
answers the first 2,048 distinct digests of a pass with point queries on
`verified_cover` (`SELECT digest, ino, size, ctime_ns, mtime_ns, verified_at,
kind FROM verified INDEXED BY verified_cover WHERE digest=?1`), caching hits
and misses by the digest's raw key; past 2,048 it runs the existing one table
scan and map. `kind` NULL and any row failing the type rule are per-digest
misses in both paths (the previous scan aborted on the first malformed row,
contradicting the contract's per-row rule); a point or scan SQLite error still
disables the cache for the pass. `Store::insert` refreshes a previously
looked-up digest in the point cache as well as the full map. Contract version
0.6 (`CONTRACT.md` "How a pass reads the store"), crate version 0.6.0,
deleted no paths: the scan remains the long-pass path.

Measurement on a 194,371-row copy of the live store (174,371 live rows plus
20,000 synthetic matching rows, 548 MB store) driven by framed one-record
entries, CPU-s from `getrusage(RUSAGE_CHILDREN)` (`artifacts/rust-plan-20261107/point-lookup-20261218/measurements.txt`):
- old binary, 1 lookup: 0.113-0.116 CPU-s (one full scan);
- new point path, 1 lookup: 0.0011-0.0015; 2,000 lookups: 0.0188-0.0193;
- point lookup costs ~5.4 us more than a map hit, so the pure break-even is
  ~21,000 distinct digests. The 16,384-threshold build measured 0.134-0.136
  at 16,384 lookups (old 0.155-0.161) but 0.255 at 20,000 (old 0.165-0.175)
  because it paid 16,384 point lookups and then a scan; lowering the switch
  to 2,048 gives 8,000 lookups 0.160-0.160 vs old 0.134-0.145 and 20,000
  lookups 0.184-0.189 vs old 0.169-0.183. That ~20-25 ms long-pass regret is
  under 2% of a ~1.7 CPU-s hourly role read, while a one-digest live read
  saves ~0.11 CPU-s.
- `cargo test --release` for the crate: 6 passed (new
  `lookups_switch_from_point_to_scan_at_the_limit_and_still_agree`);
  `tests/test_mishe_records_verify.py` + `tests/test_feed_records.py`:
  40 passed with the new binary (new malformed-row test proves the other
  digest's row still serves).

Delivered live through the component path: commit
`994837ce2c262621f8931b6dd284045a3a89cc48`;
`mishe component promote mishe-records 994837ce2... --check-file <current
check argv> --install` (1 job, nice 19, 2G memory scope) promoted from
`e7dd97405`, verify GREEN, installed sha256 `8238f35e...` over
`3840f9df...`; `mishe component verify mishe-records` GREEN. Live observation
on the installed binary against the live home with one record-bearing entry
already in the store: 0.0013-0.0015 CPU-s and `V 1 observation` against the
previous release's 0.108-0.110 CPU-s and identical output. The next hourly
`rust-measurement` row (~04:17Z) is the authoritative consumer observation
of the installed bytes; it should show no `mishe-records` child scan cost on
a one-new-record read.

Standing question: no other seam is measured open. Re-open bars unchanged:
a calm reading over 5.0 CPU-s or 204,800 KB, a calm full-share verify over
0.9s, or differential evidence of a cheaper safe scan.

### 10.229 The point-lookup seam shipped into `mishe-records` but not into the fold that links it; rebuilt at the pin, digest unchanged (2026-12-18)

Observed 06:02-06:27Z. The `rust-measurement` signal went RED at
05:24Z: `mishe-role-view: mishe-role-view/mishe-records source differs
between install 75eb9f4a and release 328583e9`. That is a true
positive, not a check artifact. `rust/mishe-role-view/Cargo.toml`
depends on `mishe-records` by path, and `_source_drift` follows
`crate_source_roots` (`checks/rust-measurement.py:123-177`), so a
records edit is role-view drift by construction. The installed fold
was `source_commit 75eb9f4aa5e4` (`built 2026-12-16T06:01Z`, sha256
`96f41f34...`), which predates `994837ce2`; the live senses/genome
role read was therefore running the *old* records code (one full
index scan, ~0.11 CPU-s) while 10.228 had already measured the point
path in the `mishe-records` component. `mishe component promote`
rebuilt only `mishe-records`; `mishe-role-view` is script-owned (no
`components/mishe-role-view/current`), so nothing rebuilt it.

Cause of the delay, not of the drift: the installer skips
component-managed names by design and the component path promotes one
crate at a time, so a path-dependency edit leaves every script-owned
dependent on the pin's old bytes until someone runs
`tools/install-rust-binaries.sh`. The hourly check caught it within
~1.7 h, which is the detector working; the gap is that no step
closes it automatically.

Repair, on the pin's own tree (`releases/44adf51e9...`, which carries
`994837ce2`), warm cache, `systemd-run --scope -p MemoryMax=2G nice -n
19 cargo build --release --locked --jobs 2`: 2.04 s, installed sha256
`891e461d208b` with `source_commit 44adf51e98`. Differential on the
live tape (`chat.log`, 315,288 entries, `--home` on the site):
senses `view_digest=b9caf5db63f253ac`, genome
`view_digest=303da67a582a5fea`, identical before and after, both
`verified=198710`. `binary_provenance` now reports 8 checked, `drift`,
`ahead`, `broken` empty, `unknown` None;
`tests/test_feed_records.py` + `tests/test_mishe_records_verify.py`:
40 passed against HEAD with the new bytes.

Measurement caveat found while doing the A/B: `mishe-role-view --home`
*persists* what it verifies, so my first old-binary run reported
`decisions=195918/2792/116578` (2,792 `N`) and wrote those rows into
the live store at 06:13:42Z; every later run of either binary reads
`198710/0`. An A/B of the fold must run against a store copy, never
`$SITE` itself. The rows written are genuine verifies of real
references, so the effect is a warmed cache, not corruption.

Open item, not yet fixed: a release that changes a crate another
script-owned crate links by path does not rebuild the dependent. The
cheap closure is to make the hourly `rust-measurement` RED name the
one command (`tools/install-rust-binaries.sh <site>`) — it already
names the crate — and to run that rebuild inside the component
promotion when `cargo metadata` shows dependents. Not attempted this
wake; the pin is clean and the drift is closed.

Standing question: the dominant seam (the senses/genome fold, ~0.67
calm CPU-s child) now carries the point path it was measured for. No
seam is open. Re-open bars unchanged.

### 10.230 The fold child's kernel time is flat across eras; the next seam is the syscall path (2026-12-18)

Woken on `rust-measurement` GREEN (06:26:09Z) as the confirmation of
10.229's rebuild. That row is the first under the new fold digest
`891e461d`, with provenance drift/ahead/broken empty and 8 binaries
checked, so the rebuild is the bytes the consumer now runs. The
07:2xZ row is still the authoritative repeat; nothing here depends on
it.

The standing question ("which seam is the most stable and costly by
measured profile") answered from the retained history
(`SITE/artifacts/rust-plan-20261107/rust-measurement-history.jsonl`,
205 readings with `child_cpu_split_by_exe`, 2026-12-10..18), kernel
time of the fold child `mishe-role-view`, rows with no store rebuild
(N=0), medians per era:

- 2026-12-12..14 (42 rows): user 0.869, sys 0.417 CPU-s
- 2026-12-14..16 (37 rows): user 0.825, sys 0.391
- 2026-12-16..17 (23 rows): user 0.696, sys 0.402
- 2026-12-17..18 (32 rows): user 0.708, sys 0.414

User time fell 19% across those eras; system time moved by 4% at most
and sits at ~35% of the child's CPU (median sys share 34.8%, q10 30.7%).
So the user-time cuts landed (10.161, 10.190, 10.228) did not touch
what spends kernel time, and the sys time is now the flattest large
cost in the read.

Attribution this wake, on a scratch copy of the tape and a copied site
home (`/var/tmp/rp230`, never `$SITE`: `--home` persists what it
verifies, 10.229; the first run on the fresh copy was cold at 26.7 user
+ 13.2 sys, excluded):

- warm verified fold, genome: 0.87 user + 0.55 sys, `verify_ns` 0.93 s
  and `fold_ns` 0.24 s of a 1.2 s pass, peak 78 MB, decisions
  `198713/0/116587`; a second run: 0.68 user + 0.38 sys, verify 0.68 s;
- `strace -c -f`: 199,355 `newfstatat` (0.731 s, 83.6% of syscall time),
  4,562 `read`, 8,227 `pread64`;
- the same fold without `--home`: 0.30 user + 0.06 sys. Verification is
  essentially all of both the sys time and most of the user time.

The 199k stats are one per referenced entry (198,713 references), each
against the records directory by `fstatat(AT_SYMLINK_NOFOLLOW)`. This is
the seam 10.162 refused to cut: the stat is contract-pinned (a repeat
reference must be checked against the file's current identity so a
mid-pass rewrite is re-verified), and a within-pass cache still needs
the stat to learn the identity did not change. Nothing measured this
wake changes that conclusion, and no cut is proposed on it.

What is left, and the honest state: the remaining sys cost is the
contract-pinned stat plus the store's own reads; `perf_event_paranoid`
is 4 on this host, so instruction-level attribution needs callgrind in
a capped scope (10.161's method) and that is a heavier step than this
wake's budget allowed. Next measurement, when taken: the 10.161
callgrind recipe on the warm fold in a capped scope, since `perf` cannot
count instructions here (`perf_event_paranoid` 4), to see whether the
store read or the stat dominates the *user* side now that it is ~0.7 s.

Standing question: no new seam is measured open. Re-open bars
unchanged: a calm reading over 5.0 CPU-s or 204,800 KB, a calm
full-share verify over 0.9 s, or differential evidence of a cheaper
safe scan.

### 10.231 The per-reference stat is a per-file floor, not a removable cost (2026-12-18)

10.230 left the sys time (~0.41 CPU-s, the flattest large cost of the
fold child) attributed to 199k `fstatat` calls, with callgrind queued for
the user side. This wake priced the stat itself before spending a capped
callgrind scope on it, and the answer closes the sys seam: the stat is a
per-file floor, so nothing inside the pass can make it cheaper without
removing calls, and the contract forbids that. Raw numbers:
`artifacts/rust-plan-20261107/stat-floor-bench-20261218.md`.

Priced read-only against the live `SITE/records` (193,875 files, ext4)
with the live tape's 198,713 references (174,375 distinct digests):

- **Order is not the cost.** Record inodes span 8.52M..26.88M (3,000
  sampled), i.e. allocated in write order, so the random tape-order
  stream walks the directory B-tree out of order. Stating the same names
  sorted by inode: 2.30-2.37 us/call against 2.28-2.29 in tape order.
  No order effect, so no ordering cut is queued.
- **The call shape is not the cost.** Medians of five rounds, 60k calls,
  measured in CPU time (the host was at load 5.1 on 4 cores, so wall is
  noisy and CPU time is the honest figure): `fstatat` 2.25 us,
  `statx` with `ALL|DONT_SYNC` 2.24, `statx` with exactly the four
  identity fields 2.25, `statx` with `STATX_INO` only 2.23. Narrowing
  the mask buys nothing, so the cost is the VFS/ext4 per-file lookup,
  not the 256-byte struct or the field set.
- **Concurrency is not the cost.** The same 198,713 stats split over 2
  threads: 3.35 us/call wall; over 4 threads: 5.27 us/call, CPU 0.85 and
  2.32 s against 0.52 s single-threaded. Statting one directory from
  several threads multiplies CPU time; a parallel stat is refuted as a
  win without needing a build.
- **The arithmetic closes it.** 198,713 x 2.2 us = 0.437 s, and the
  live warm sys time (10.230) is 0.38-0.55 s, 1.91-2.77 us per
  reference. The measured kernel time *is* this floor; there is no
  hidden second term to cut. Deduplicating to the 174,375 distinct
  digests would save 0.054 s (12.2% of the calls) and is forbidden by
  `rust/mishe-records/CONTRACT.md`: "a digest referenced again inside
  one pass is checked against the file's current identity before its
  payload is served, so a record rewritten mid-pass is verified again".
  10.162 reached the same conclusion at 2.2 us without the order, mask
  and concurrency refutations; this wake adds them so the seam is not
  re-opened on the same guess a fourth time.

So the sys seam is closed by construction on this host and filesystem:
the only remaining sys lever is fewer references, which is the
contract's correctness property, not a performance knob. What is left
open is the *user* side (~0.7 CPU-s) that 10.230 queued callgrind for;
that measurement follows in its own section when the warm scratch home
has its store rebuilt.

Standing question: no new seam is measured open. Re-open bars unchanged:
a calm reading over 5.0 CPU-s or 204,800 KB, a calm full-share verify
over 0.9 s, or differential evidence of a cheaper safe scan. What would
reopen this: a host or filesystem where a stat of a records file costs
materially under 1 us (a cache-resident in-memory or tmpfs records tree
is the only shape that would), which the contract's directory-identity
check does not currently contemplate.

### 10.232 The warm verify's user time: profile and attribution limits (2026-12-18)

This is the callgrind measurement 10.230 queued and 10.231 left open, taken
in the same wake on a scratch home built on the same device as the live
records tree: `/home/mesh-home/rp231/site` holds the 193,878 records
hardlinked (so their bytes and inode numbers are the live ones), the live
tape, and the store copied with the SQLite backup API. One cold pass built
the store's identities for the scratch tree (343 s, 28.6 user + 12.3 sys,
peak 86 MB, same decisions as the live read); the live records' ctime and
mtime were the same before and after it. Warm runs on the installed
`891e461d`: 0.68 user + 0.41 sys, verify decisions `198714/0/116608`, view
digest `7fb3d3da2b34caef`, RSS 78 MB. The sys figure is 1.98 us per
reference, inside the floor 10.231 measured on the real binary.

The profile: `valgrind --tool=callgrind` under a 2G/1G cgroup scope on the
same warm verify, 6,434,232,111 instructions. Inclusive shares of the
fold read, with self cost in parentheses:

- `Pass::entry` 44.1% (7.7%), and 12.9% of the whole run is
  `pytxt::Lines::next` — the byte-wise line-boundary scan.
- `Store::lookup` 17.1% (3.0%), which includes the one-time
  `classify` 6.9% (2.6%) over 176,424 rows. `from_utf8` accounts for
  6.5% inclusive cost (refuted below: 10.233 shows it is mostly the tape
  parse, not `classify`). Digest text is
  read as raw bytes and hex-decoded by `key()` (`store.rs:326-331, 371-385).
- `mishe_role_view::addressed` 8.5% (1.9%), `memcpy` 7.4%,
  `format_inner` 7.2% inclusive (1.1% self), `RawVec::reserve` 5.1%,
  `FastLines::next_line` 1.9%.

Two readings from that:

- **The line scan is not reopened.** The obvious cut (memchr for the
  next candidate byte) was benched and refused at 10.167 and again at
  10.192/10.199; the byte loop still wins, so the 12.9% stands as the
  price of exact `splitlines` boundaries and is not queued again.
- **No store-map cut is established by this profile.** The 17.1% inclusive
  `Store::lookup` share includes map construction and lookups, but it does
  not show that the row scan can be removed. The digest key is already
  derived from raw SQLite text bytes by `key()`; a SQL predicate on
  `typeof` and `length` would neither establish the existing ASCII-hex
  rule nor remove the current hex decode. The 6.5% `from_utf8` cost was
  first read as the `kind` conversion; 10.233 refutes that (0.26% is
  `classify`), so no lazy-kind A/B is queued.

The other named costs (`addressed`, `memcpy`, `format_inner`, and
`RawVec::reserve`) remain unattributed to a safe source-level cut by this
profile alone. No implementation candidate is selected from them.

Standing question: the sys seam is closed (10.231). The user profile names
line scanning, kind conversion and map work, but does not yet support a safe
implementation candidate. Keep the re-open bars unchanged; the lazy-kind
A/B is dropped by 10.233.

### 10.233 The 6.5% `from_utf8` is the tape parse's per-line conversion, not the store's kind (2026-12-18)

10.232 attributed the `from_utf8` share to `classify`'s optional `kind`
conversion and queued a lazy-kind A/B. Reading the caller tree of the same
retained profile (`/home/mesh-home/rp231/callgrind.out`) refutes that
attribution before any build: of the 6.48% `from_utf8`, `mishe_role_view::main`
calls it 2,567,249 times for 400.1M instructions (6.22%) while
`store::classify` calls it 176,424 times for 16.6M (0.26%).

The main share is the tape parse and closes by arithmetic: the tape has
315,299 entries and 1,621,125 body lines, and `frame_one` converts each
header's sequence, timestamp and source plus every body line, i.e.
3 x 315,299 + 1,621,125 = 2,567,022 calls, within 227 of the profile's count
(the remainder is the store). Body lines alone are 63% of those calls.

So the lazy-kind A/B is dropped: it could address at most 0.26% of the run,
and the differential proof it needed (identical decisions on malformed kind
rows) would cost more than the ceiling it could win. What the profile does
name is the per-line UTF-8 validation in `frame_one` (line 815): a
`String::from_utf8_unchecked`-style fast path is not admissible (the
contract refuses invalid UTF-8 with InvalidData), but the check is the whole
`from_utf8` scan, so any cut must keep the exact rejection. Not queued
without a measured differential.

Standing question: no safe implementation candidate yet. Re-open bars
unchanged: a calm reading over 5.0 CPU-s or 204,800 KB, a calm full-share
verify over 0.9 s, or differential evidence of a cheaper safe scan.

### 10.234 `Lines::next` scans with memchr: 41.5% fewer instructions in the line splitter (2026-12-18)

The retained profile's largest self cost is `pytxt::Lines::next` (12.87%,
827.9M Ir, called from `Pass::entry` 812,755 times): it split bodies into
lines one byte at a time. `Lines::next` now runs three `memchr3` searches per
candidate region (the six single-byte ASCII separators, `\r`, and the
`0xc2`/`0xe2` lead bytes of `\x85`/`\u2028`/`\u2029`), keeping the exact
boundary table and the `\r\n` absorption. `memchr` was already in the lock
through serde_json; it is now an explicit dependency.

Evidence: the 60,648-case CPython `str.splitlines()` differential fuzz
(`artifacts/rust-plan-20261107/lines-fuzz/fuzz.py`) reports 0 mismatches; the
library tests pass; a whole-tape role view (`--view`, 280 MB) is
byte-identical to the pinned binary. Paired callgrind runs on an identical
19,999,539-byte tape prefix show 1,492.1M to 1,435.5M Ir (3.8% of the whole
run) with `Lines::next` itself 136.1M to 79.6M (41.5% fewer), identical view
output. User time (0.57-0.64 s) is within noise at the shell clock's
resolution; the instruction count is the measurement.

Standing question: the next measured candidate is `Pass::entry`'s own 7.73%
self cost (per-reference `format!("{digest}.json")` at `lib.rs:144` plus
`first_line`/`lstrip` work), which needs a differential of identical
decisions and error text before any change.

### 10.235 The source pin has the memchr scan; the installed role-view binary does not (2026-12-18)

The current source pin resolves to release `a6900e24`, whose snapshot contains
`e295169a` and the three `memchr3` searches in `rust/mishe-records/src/pytxt.rs`.
That is not yet evidence that the actual reader runs the change. `feed.py`
resolves role-view through `$SITE/bin/mishe-role-view`, checks it against the
adjacent install record, and invokes that binary for the role fold. The live
binary's SHA matches its record, but the record names source commit
`44adf51e`, built at 06:18Z; `e295169a` was committed at 10:08Z and is not an
ancestor of that build. The 11:08Z read-only rust-plan dashboard returned
success, but did not report the role-view binary version, so it is not counted
as a live performance observation. The source change is committed and pinned;
its consumer delivery remains unobserved, and the previous 3.8% prefix
instruction reduction is still only a pre-delivery measurement.

Next: perform a capped, low-priority build from the committed `e295169a`
source outside a wake and outside the checkout, then install it through the
normal Rust-binary path. Verify the resulting install record and executable
hash, and run the paired whole-consumer comparison on those delivered bytes
before advancing to the `Pass::entry` candidate. Do not select another seam
from the old binary's profile. This changes if the controlled install proves
the role-view caller is already supplied by another current binary path.

### 10.236 The rebuilt role-view is installed and observed: digest-identical, no measured CPU win (2026-12-18)

10.235's next step is done. The RED was real positive drift: the site's
`mishe-role-view` (source `44adf51e`, 06:18Z) links `mishe-records`, while the
`mishe-records` install is the promoted component release `994837ce` whose
point-lookup change landed after that build. The measurement's 11:31Z history
row recorded exactly that: `mishe-role-view: mishe-role-view/mishe-records
source differs between install 44adf51e and release 5433265a`.

Rebuilt from the shared checkout at HEAD `7be2456d` with
`tools/install-rust-binaries.sh`'s own caps (`systemd-run --user --scope
-p MemoryMax=2G nice -n 19`, `--jobs 2`, target dir
`/mnt/mishe-scratch/mishe-cargo-target`, 2.2 s, host quiet at the time:
memory `some avg10` 0.00, 22 GB available). Installed to
`$SITE/bin/mishe-role-view` with the old binary and record kept as
`.prev-20261218T1142Z`; the new record names sha256 `1d22c2da`, source
`7be2456d`, built 11:42Z.

Differential: a paired harness (`/var/tmp/rust-plan-verify/run_pair.py`,
scratch, not committed) spawns each binary exactly as `feed._spawn_role_view`
does (`/proc/self/fd/N` of the locked tape, `--view --start 1 --offset 0
--size`, `--home`) over the live 293 MB tape. Old and new produce
byte-identical output for senses and genome: same fold line
(`view_digest=72d57d8dbc48fa3e`, `decisions=198730/0/116656`) and the same
119,203 / 94,625 streamed-entry digest.

Performance: no win is measurable at this resolution. Pair CPU (user+sys),
mean of repeats: genome old 1.172 s vs new 1.098 s, senses old 1.032 s vs
new 1.066 s; repeat spreads overlap (genome pairs 1.261/1.686, 1.205/1.099,
1.109/1.081, 1.049/1.115). Peak RSS is unchanged within 1 MB. The 10.234
callgrind instruction reduction is real at the instruction level but does not
show as a CPU-time difference on this host. The live `rust-measurement` check
then ran GREEN on the delivered bytes (senses 0.273 + 1.175 children, genome
0.207 + 1.159, view equal, cache hit, 8 binaries checked, no drift), which is
the observation that the authoritative reader now runs this build.

Standing question: unchanged. The next measured candidate is still
`Pass::entry`'s 7.73% self cost (10.234), and it needs a differential of
identical decisions and error text first. Re-open bars unchanged.

### 10.237 The `format!` in `Pass::entry` is refuted statically; the 10.234 profile is stale for the seam (2026-12-18)

The candidate 10.236 left open was `Pass::entry`'s 7.73% self cost, with the
per-reference `format!("{digest}.json")` (`lib.rs:144`) as the obvious suspect.
Reading the code refutes that suspect before any measurement is spent on it:
`pytxt::parse_reference` returns the digest as a `&str` slice of the reference
line (`pytxt.rs:103`, `split_at_checked(64)`), and `String::push_str` into an
exact-capacity buffer is one `copy_from_slice` of 69 bytes. Over the 812,755
calls that is well under callgrind noise, and removing the `format!` would only
move the file name into `fdops::fstatat_nofollow` while `store.lookup` keeps
the digest key, so the string survives either way.

The static read does name one unmeasured cost: a verified store hit clones the
payload twice, `held.payload.clone()` at `lib.rs:152` and the miss path's
`payload.clone()` at `lib.rs:180`, before `main.rs:67` passes `last_payload` to
`write_payload`, which adds no further copy. That path runs only for
`--payload` reads; the role fold uses `--view`, so it is not the fold's hot
path and needs a profile of its own before any edit.

Also recorded: the 10.234 percentages are from the pre-memchr binary.
`Lines::next` changed by 41.5% after that profile, so its shares cannot be used
to rank the remaining seams. The next ranking must come from a callgrind
profile of the binary installed at 11:42Z (source `7be2456d`, sha256
`1d22c2da`).

Measurement gap in this wake: two manual `rust-measurement` runs returned
UNKNOWN, correctly. 12:32Z read "slice cpu pressure full avg10 59.99 above the
10 bar" (host `some avg10=83` at the same moment); 12:39Z read "slice memory
pressure some avg10 31.03 above the 10 bar" while the plant slice held 11.0 GB
of `MemoryCurrent` against `MemoryHigh` 16 GiB, with memory `full avg10` 28.7.
That is slice-internal reclaim, not a transient. The 11:31Z RED is stale by one
rebuild rather than disproved: `git merge-base --is-ancestor 5433265a 7be2456d`
holds, so the release source the check named is already inside the installed
source, and the next scheduled producer run (13:33Z) publishes the fresh
verdict.

Standing question: no `Pass::entry` change is justified yet. Next is one
callgrind profile of the installed 11:42Z binary in a quiet window, then the
payload-copy A/B only if that profile still ranks it.

### 10.238 The profile ranks `addressed`'s per-entry allocations; one cut committed, one refuted (2026-12-18)

This is 10.237's named next measurement: one callgrind profile of the warm
verified fold on the installed 11:42Z `mishe-role-view` (`1d22c2da`, source
`7be2456d`), in a capped scope (2G/1G cgroup, `CPUQuota=200%`, nice 19), on an
exact-input snapshot under `/var/tmp` on the spare NVMe: the 193,878 records and
the 292,988,683-byte tape copied from `/home/mesh-home/rp231/site`, the store's
existing backed-up copy. Warm runs of the installed binary: 0.62-0.65 user +
0.37-0.46 sys, verify 0.64-0.69 s, fold 0.11 s, peak 45 MB; the profile:
6,230,419,780 instructions.

Inclusive shares (self in parentheses), folded by summing the call edges:

- `Pass::entry` 45.1% (7.98%), of which `Store::lookup` 17.67% (3.10%,
  `classify` 7.15% under it) and `pytxt::Lines::next` 12.98% --- which is
  11.56% memchr3 inside (`find_raw_avx2` 10.29%).
- `addressed` 8.81% (1.99%), `from_utf8` 6.42%, `FastLines::next_line` 4.78%,
  `format_inner` 1.59% under `main` and 2.95% under `addressed`.
- The allocator/memcpy family is 17.5% of the run (`__memcpy` 7.63%, `_int_free`
  2.91%, malloc family ~6%).

Two candidates were priced in the same profile:

- **Refuted: a memchr rewrite of `first_line`.** `first_line` is 4.98% self
  (549,896 calls), scanning whole bodies for a Python line break. A version
  built on three `memchr3` searches (the same scan `pytxt::Lines` uses) passed
  the six unit tests and produced a byte-identical view, but the profile was
  *worse*: 6,270,037,952 instructions (+0.64%), with `first_line`'s self cost
  moving into `memchr3` (93.5M more) and no CPU change in six paired runs
  (old 0.60-0.64 user, new 0.58-0.66). Reverted; bodies here are short and the
  byte loop's early exit wins, as 10.167 found for `Lines`.
- **Kept: `addressed` compares role and `me` as slices.** `main.rs:288,295`
  built `format!("mind/{role}")` and `format!("mind/{me}")` once per entry
  (~630k alloc/free pairs per fold). `strip_prefix("mind/") == Some(...)` is
  the same predicate with no allocation (`12a9d6aef`). Profile:
  6,021,799,025 instructions, 3.35% fewer than the installed binary; the
  view output is byte-identical (sha256 of the full `--view` text), and six
  paired runs are CPU-neutral to noisy (old 0.59-0.64 user / 0.37-0.44 sys,
  new 0.58-0.66 / 0.34-0.43). The instruction cut is real; a CPU win is not
  claimed because the run spread is larger than the expected share.

Standing question: the largest remaining *stable* single cost is `Lines::next`
inside `Pass::entry` (12.98% inclusive, memchr-bound) --- already at its bench
floor (10.200), and the stat floor (10.231) closes the sys side. The allocator
family (17.5%) is spread over many small owners, not one seam. No further
candidate is justified by this profile alone; the re-open bars are unchanged.
Delivered (14:17Z): `12a9d6aef` rebuilt at HEAD into
`$SITE/bin/mishe-role-view` (sha256 `67114afb…`, install record names commit
`57746a4e`), paired A/B on the live 293 MB tape byte-identical
(sha256 `0e151031…`, 7,107 lines; old 0.59+0.36 CPU-s / 44,820 KB, new
0.56+0.36 / 44,948 KB), and the live caller path observed through the install:
`Feed.role_entries('rust-plan', _force_full=True)` returns 2,180 entries,
digest `a56e4fd0…`, 0.65+0.45 CPU-s, 44,940 KB peak; the warm read gives the
same digest. The pin does not carry the binary (site install, not a release
file), so `rust-measurement`'s next hourly row is the external confirmation.

### 10.239 The tape's per-line UTF-8 validation goes to SIMD: 54% fewer instructions in the scan (2026-12-18)

10.233 closed the `from_utf8` share as the tape parse's per-line validation and
left it unqueued for want of a differential. The cut is a validator swap, not a
skipped check: `simdutf8::compat::from_utf8` returns the identical
`core::str::Utf8Error` on rejection, so the accept/reject contract (and the
`InvalidData` error text) is unchanged, and it is used at the three conversion
sites in `frame_one`: the header sequence, the timestamp/source via `utf8()`,
and every body line. `simdutf8` was already in the local cargo cache
(`0.1.5`), so the lock resolves offline.

Evidence: the six crate unit tests pass (they include the malformed-body and
truncated-header rejections). A paired callgrind profile on the same
exact-input snapshot and argv shape as 10.238 shows 6,021.8M to 5,936.6M
instructions (-1.4% of the run); `core::str::converts::from_utf8` falls
416.8M to 191.8M (-54%), of which 140.7M is now
`simdutf8::implementation::x86::avx2::validate_utf8_compat`. The remaining
191.8M is the store's `classify` (16.6M) plus other `from_utf8` callers, not
the tape parse. `--view` output is byte-identical to the previous binary on
the snapshot (sha256 `a3f8cf68…`) and on the live tape. Paired CPU on the
snapshot, six runs each: old 0.61-0.71 user / 0.39-0.45 sys, new 0.56-0.65 /
0.40-0.45; the spread is larger than the instruction share, so no CPU win is
claimed, only the instruction cut.

Delivered: commit `e61fc422e`, installed to `$SITE/bin/mishe-role-view`
(sha256 `9a45115d…`, record names `e61fc422e`, 15:32Z) by
`tools/install-rust-binaries.sh`. Live caller observed through the install:
`Feed(...).role_entries('rust-plan', _force_full=True)` returns 2,179 entries,
digest `3b5f37fd…`, child 0.56 user + 0.40 sys, 0.99 s wall.

Standing question: `first_line` (5.15% self, 310.1M) is now the largest single
role-view cost that is not memchr-bound; 10.238 refuted a memchr rewrite of
it, so a cut needs a different shape (e.g. a vectorized early-exit scan) and a
differential first.
### 10.240 `first_line` scans ASCII with a break table: 53% less self cost (2026-12-18)

10.239's standing question, and the second shape after 10.238 refuted the
memchr3 rewrite. `first_line` (`main.rs`) is called once per entry from
`addressed` (and from the seed receipt path) and scanned each body with
`str::find(char predicate)`, which decodes every byte as a char. The new scan
indexes a 256-entry `ASCII_BREAK` table per byte and decodes only at non-ASCII
(one scalar, skipped by `len_utf8`). The break set is unchanged: the table holds
exactly the ASCII members of `is_line_break`, and everything else goes through
the same `is_line_break`, still pinned to Python by
`natural_prose_matches_python` and `unicode_addressing_matches_python`.

Evidence: the six crate unit tests pass. Paired callgrind on the same
exact-input snapshot and argv shape as 10.238/10.239: 5,936.6M to 5,768.3M
instructions (-2.8% of the run); `first_line` self 310.1M to 145.7M (-53%), and
the old scan's `CharSearcher::next_match` 134.2M to 56.0M. `--view` output is
byte-identical on the snapshot (sha256 `a3f8cf68…`). Six paired CPU runs:
old 0.56-0.67 user / 0.35-0.40 sys, new 0.55-0.67 / 0.37-0.44; the spread
exceeds the share, so the instruction cut is claimed, not a CPU win.

Delivered: commit `733508153`, installed to `$SITE/bin/mishe-role-view`
(sha256 `75b6c437…`, record names `733508153`, 16:26Z) by
`tools/install-rust-binaries.sh`. Correction (10.241): the claim that the
previous binary is kept at `.prev-20261218T1626Z` is false -- that file holds
`9a45115d…`, the 10.239 build. The install script never rotates `.prev`, so
the 16:26 binary was overwritten and has no retained copy. Live caller
observed through the install: `Feed(...).role_entries('rust-plan',
_force_full=True)` returns 2,178 entries, digest `dc8598bc…`, child 0.62 user
+ 0.40 sys, 1.27 s wall; the same caller with the previous binary returns the
same digest (2,178 entries, 0.60+0.37, 0.99 s wall).

External confirmation arrived: `rust-measurement`'s 16:37Z row, the first
after the install, is `green` with senses child `mishe-role-view` 1.070 CPU-s
(0.657u/0.413s) against 1.09-1.13 in the three earlier rows. No regression.

Standing question: the remaining top self costs are memchr-bound
(`Lines::next`/`memchr3`), the store's lookup, and memcpy/allocator spread over
many owners. The next candidate needs a profile that ranks one stable seam
above the re-open bar.

### 10.241 `Pass::entry` borrows the body: 3.3% of the run, no body clone (2026-12-18)

10.240's standing question, taken from the same profile: allocator plus
memcpy were 10.8% of self cost, and the largest single caller of
`__memcpy_avx_unaligned_erms` was `<alloc::string::String as Clone>::clone`
(144.2M, 2.50%): `role-view`'s main loop cloned every framed body into
`mishe_records::Entry { sequence, body: String }`, roughly 292 MB of copies
per live tape, to hand the pass a type it only ever read as `&str`. The
records binary paid a `String` per entry the same way.

Change: `Pass::entry(&mut self, body: &str)`; the `Entry` struct is deleted
from the library (it had no other user), `read_entry` in the records binary
borrows from its reused body buffer and returns `(u64, &str)`, and the role
view passes `&e.body` straight from the entry it just framed. Commit
`a8dcd8ac`.

Evidence: six tests pass in each crate (`mishe-records`, `mishe-role-view`).
Paired callgrind on the same exact-input snapshot and argv as 10.240:
5,768.3M to 5,577.3M instructions (-3.3%); `__memcpy_avx_unaligned_erms`
463.1M to 327.2M and `String::clone` leaves the top ranks. `--view` output is
byte-identical on the snapshot with `--home` (sha256 `a3f8cf68…`) and without
it (`1434516f…`), and the crates' tests pin the same break and addressing
rules as before.

Delivered: installed to `$SITE/bin/mishe-role-view` (sha256 `3c4eb69a…`,
record names `a8dcd8ac`, 17:10Z) by `tools/install-rust-binaries.sh`. Live
caller observed: `Feed(...).role_entries('rust-plan', _force_full=True)`
returns 2,179 entries, digest `98df4b16…`, child 0.60-0.68 user / 0.40-0.48
sys, 1.02-1.18 s wall over three runs; child peak 44,792 KB, unchanged.
The tape grew by one entry since 10.240, so the digest differs by content,
not by a view change -- the snapshot pair above is the equality proof.

Scope note: `mishe-records` is component-managed, so the install script skips
it (`skip mishe-records: served from components/mishe-records/current`) and
the site's standalone binary still runs the promoted `994837ce2c26` release
(sha256 `8238f35e…`, 03:45Z). That binary carries the pre-change signature
and stays self-consistent; the live caller runs the library change in-process
through `mishe-role-view`, which is the consumer this seam exists for. The
next promotion of `mishe-records` must include `a8dcd8ac` or the CLI will
fall behind the library.

Standing question: with the body copy gone, the top self costs are
`memchr::Three::find_raw_avx2` (11.5%), `main` (9.4%), `Pass::entry` (8.9%,
flat), memcpy (5.9%, still) and the store's lookup (3.5%). The next candidate
needs a profile that names one owner above the re-open bar; the memchr three
is `Lines::next`'s scan and 10.234 already refuted a shape change there.

### 10.242 The 17:37Z row confirms 10.241; the framer's intermediate line copy is the next unmeasured seam (2026-12-18)

The first `rust-measurement` row after 10.241's install (17:37:39Z) is
`green`: senses fold child `mishe-role-view` 1.083 CPU-s (0.68 user / 0.403
sys) against 1.07 at 16:37Z and 1.09-1.13 before that, with no provenance
drift among 8 checked binaries. The 16:37Z row that confirmed 10.240 is the
same band. No regression from `a8dcd8ac`; the ~0.1 CPU-s band cannot resolve
10.241's 3.3% instruction cut, so that cut stays an instruction-level claim.

Standing question, taken by reading rather than profiling this wake (time
budget): `frame_one` copies every body line twice before the fold sees it --
once into the shared `line: Vec<u8>` (`extend_from_slice`) so the `next_line`
borrow can end, then again into `body` (`push_str`). The borrow ends at the
last use in the iteration, so the intermediate copy can go: compare and strip
the prefix on the borrowed slice, and keep `line` only where the header
parse needs it. That is a copy removal, not a scan change, so it is a
different shape from the 10.238 memchr refutation of `first_line`.

Not committed: no profile ranks it yet, and an unmeasured change does not go
in. Next measurement: paired callgrind of the installed `3c4eb69a` binary
against the same edit on the exact-input snapshot, with `--view` byte
equality and the six crate tests as the differential contract; commit only
if the instruction count moves beyond the run's noise.

### 10.243 The framer's body-line copy removed: 4.5% of instructions, delivered (2026-12-18)

10.242's named seam, measured. `frame_one` copied every body line into the
shared `line: Vec<u8>` so the `next_line` borrow could end, then copied it
again into `body`. The borrow ends at the last use in the iteration, so the
comparisons (`    .`/`    .-`) and the `    | ` strip run on the borrowed
slice; `line` stays for the header, which parses across several steps.

Evidence: six crate tests pass. Paired callgrind on the same argv
(`chat.log rust-plan --view`) and tape: 2,697.7M to 2,576.4M instructions
(-4.5%), `__memcpy_avx_unaligned_erms` 296.1M to 200.3M. `--view` output
byte-identical with `--home` (sha256 `d2b77015…`) and without
(`f797611f…`). Commit `1bcf220c7`.

Delivered: installed to `$SITE/bin/mishe-role-view` (sha256 `0aaaa5b6…`,
record names `1bcf220c`, 19:56Z) by `tools/install-rust-binaries.sh`. Live
caller observed: `Feed(...).role_entries('rust-plan', _force_full=True)`
returns 2,176 entries, digest `fd1cfd0c…` stable over three reads, child
0.91-0.94 CPU-s. The tape grew since 10.241's read, so the entry count
differs by content; the snapshot pair is the equality proof.

Standing question: with both copies gone, the remaining top self costs from
the callgrind run are the memchr scan (`Lines::next`), the store lookup and
`Pass::entry`. The next seam needs a profile that ranks one of them above
the re-open bar.

### 10.244 `pytxt::Lines` searches each needle set only up to the first hit: 8.1% of instructions, delivered (2026-12-18)

10.243's standing question, profiled. The steady verified role read (the
2026-12-14 exact-input snapshot, `--view --home`) was 5,301.9M instructions
in callgrind, and the top self cost was the line-boundary scan
(`<memchr::...::Three>::find_raw_avx2` 549.6M, 10.4%, called 1.89M times
from `pytxt::Lines::next`). Each line searched the whole remaining body three
times, once per needle set.

The three needle sets (`\n \x1d \x1e`, `\x0b \x0c \x1c`, `\r \xc2 \xe2`) are
disjoint, so the nearest hit of the first bounds where the other two can
matter. The scan now searches them only up to it.

Evidence: paired callgrind on the same snapshot and argv: 5,301.9M to
4,873.3M instructions (-8.1%); the scan leaves the top rank and `Pass::entry`
(492.3M) is first. `--view` output byte-identical on the snapshot with
`--home` (sha256 `9bd08ffa…`, fold `decisions=198565/0/114878`) and without
(`4c390f55…`). `cargo test` passes in both crates (records 6, role-view 6).
Commit `f7af142df`.

Delivered: `tools/install-rust-binaries.sh` installed `mishe-role-view`
(sha256 `868b7583…`, record source `f7af142df`, 20:54Z). Live caller
observed: `Feed(...).role_entries('rust-plan', _force_full=True)` returns
2,177 entries, child 0.918-0.924 CPU-s over three reads, maxrss 44,916 KB.

Measurement note: the snapshot's `home/records.verified.sqlite3` pointed at
`store.work`, which the first run of the old binary mutated (a 61 MB WAL), so
its fold line showed `decisions=192899/5666/114878` once; rerun against the
untouched `store.sqlite3` copy both sides print `198565/0/114878`. The
instruction counts are from the same pair of runs and are unaffected by the
fold's counter, but a future snapshot should point the store path at a
per-run copy.

Standing question: `Pass::entry`'s 492.3M is now the top self cost; its
largest callee-heavy parts are the store lookup and the `from_utf8` in
`pytxt::lstrip`'s callers. Both need a differential of identical decisions
and error text; the re-open bars are unchanged.

### 10.245 The per-entry record name and hex key: 7.6% of instructions (2026-12-19)

10.244's standing question, profiled. On the same exact-input snapshot and
argv, the store lookup under `Pass::entry` calls `format!` once per entry for
`<digest>.json` (`format_inner` 31.8M self), a `CString` for `fstatat`
(`fstatat_nofollow` 13.5M self, 198,565 calls), and decodes the 64-hex digest
twice per classify with `char::to_digit`.

The pass now keeps one name buffer (`<digest>.json\0`, rebuilt in place), and
`fdops::fstatat_nofollow` takes that `&CStr` directly; the `&str` form it
replaced had no other caller and is gone. The digest key decodes with a nibble
table instead of a per-byte `char`.

Evidence: paired callgrind, fresh store copy per run (the 10.244 note's
per-run copy applied): baseline 4,875.3M and 4,858.4M Ir on two runs
(1.34M apart, the pair's noise), changed 4,505.3M (-7.6% against the lower
baseline). `--view` output byte-identical on all runs (sha256 `9bd08ffa…`,
fold `decisions=198565/0/114878`). `cargo test` passes in both crates
(records 6, role-view 6).

First run on a fresh store copy re-verifies every record once
(`decisions=24338/174227/114878`) and rewrites the copy; later runs on that copy
read from the store. The differential profiles each side on a fresh copy, so
both pay the same one-time scan.

Standing question: the remaining store cost is the one-time full scan
(`classify` 127.1M self over 176,275 rows, `Rows::advance` 238.5M,
`hashbrown insert` 138.3M, SipHash `hash_one` 53.8M): a cheaper hasher for the
`[u8; 32]` keys and a scan that classifies without rusqlite's per-column
`get_ref` are the next seam, each needing the same differential.

### 10.246 The store's digest-key hasher: 3.0% of instructions (2026-12-19)

10.245's standing question, profiled. The two `[u8; 32]`-keyed store maps
(`rows`, the scan's index, and `points`, its point cache) used the std default
SipHash. Their key is a digest that has already been through SHA-256, so it is
uniformly distributed and needs only a cheap mixer. The maps now use
`DigestHasher` (`store.rs`): a rotate-xor-multiply chain over 8-byte words, the
length folded in, and a final multiply-rotate. In the 10.245 baseline profile
the keyed hash cost 163M Ir over 1,221,092 calls (`hash_one::<&[u8;32]>` 58.0M
plus `DefaultHasher::write` 105.0M), 3.3% of the run.

Evidence: paired callgrind, same argv as 10.245, a fresh store copy per run
warmed once so both sides read the store. Baseline 4,500.1M and 4,489.2M Ir
(10.9M apart, this pair's noise), changed 4,362.3M (3.0% below the lower
baseline). `--view` byte-identical on all runs (sha256 `9bd08ffa…`). `cargo
test` passes in both crates (records 7, role-view 6); the new test pins that
every 8-byte word and the length reach the hash and that the top bits move
with the last word.

Standing question: the scan still dominates (`classify` inclusive 445M,
`Rows::advance` 238.5M, `sqlite3VdbeExec` 175.7M). The next seam is
classifying without rusqlite's per-column `get_ref` (`Row::get_ref` 158.6M
inclusive over 881,375 calls), which needs the bundled ffi statement pointer
that rusqlite does not expose publicly; that reach is the open decision.

### 10.247 The role view's index maps: 2.1% of instructions (2026-12-19)

The remaining SipHash in the role read: `Row`'s `held` and `refs` maps key on
the entry's index in the tape, a dense small integer, and used the std
`RandomState`. In the retained paired profile of the live shape
(`/mnt/mishe-scratch/rp-diff-20261219c/cg.base.out`, 4,361.0M Ir)
`hash_one::<&usize>` cost 54.6M and `sip::Hasher::write` 52.1M, 2.4% over
634,517 hashes.

Both maps now use `IndexMap` (`main.rs`): `BuildHasherDefault<IndexHasher>`, a
rotate-xor-multiply chain with `write_usize` overridden for the key type,
finished with an xor-shift multiply. The `sources` map stays on `RandomState`:
its key is a source name, arbitrary text, not an index.

Evidence: paired callgrind, same argv (`--view --home`), a fresh store copy per
side warmed once first so both read the store. Baseline 4,351.2M Ir; changed
4,258.7M (-2.1%). `--view` byte-identical on all runs (7,029 lines, same
digest). Warm wall time is 0.9 s on both sides, so the instruction drop is
below wall-clock resolution here; the profile, not the clock, is the measure.
`cargo test --release` passes (role-view 7); the new test checks 10,000 keys
are separated and found, removals behave, and a zero-length write differs from
a one-byte write.

Standing question: the view's `sources` map (14.7M Ir hashing the source
String) and the framer's per-line work remain; the store scan is still the
largest seam (10.246).

### 10.248 Ranked self-cost of the delivered role read (2026-12-19)

The retained changed-side profile of 10.247
(`/mnt/mishe-scratch/rp-diff-20261219d/cg.n2.out`, `--view --home`, 4,258.7M Ir)
read back through `callgrind_annotate --show=Ir --tree=caller` gives the ranking
the earlier hand-parse of that file could not: per-instruction cost lines plus
an inlined call tree double-count when summed naively, so the numbers below come
from the annotator's own self-cost table.

Self cost, as a share of the 4,258.7M total:

| Ir | share | function |
| --- | --- | --- |
| 494.3M | 11.6% | `<mishe_records::Pass>::entry` (1.96M calls) |
| 490.8M | 11.5% | `mishe_role_view::main` |
| 201.7M | 4.7% | `memcpy_avx_unaligned_erms` |
| 197.7M | 4.6% | `core::str::converts::from_utf8` |
| 175.7M | 4.1% | `sqlite3VdbeExec` |
| 152.4M | 3.6% | `<Store>::lookup` |
| 144.8M | 3.4% | `mishe_role_view::first_line` |
| 138.3M | 3.3% | `simdutf8::…::validate_utf8_compat` |
| 132.7M | 3.1% | `CharSearcher::next_match` |
| 127.1M | 3.0% | `store::classify` |
| 123.0M | 2.9% | `FastLines::next_line` |
| 115.8M | 2.7% | `mishe_role_view::addressed` |

Two facts follow that the 10.246/10.247 entries could not state:

- The two UTF-8 validators together cost 336.0M Ir (7.9%), and they are
  distinct code paths: `from_utf8` is reached from `main` (936,477 calls) and
  from `utf8` (626,886), `validate_utf8_compat` from the body-line path. Both
  validate short slices, so the per-call overhead dominates the scan.
- The live tape is 2,232,031 lines, 285.8M bytes, of which 3.345% carry a
  non-ASCII byte. A validator that tests `is_ascii` first and returns without
  entering the UTF-8 state machine would serve the other 96.7% of lines with a
  word-wise test; that is the next seam and it needs the same paired
  differential as 10.246 and 10.247.

Evidence for the tape shape: one streaming pass over
`/mnt/mishe-scratch/rust-plan-verify-20261214/tape` (the file the retained
home's `chat.log` symlinks to) counting lines with any byte above 0x7f.
No code changed this entry; the profile it reads is the one 10.247 committed
against, so it is a re-reading, not a new measurement.

Standing question: implement the ASCII fast path in both validators, or fold
the two into one per-body validation (a body line is validated once when the
body is assembled rather than once per line), and measure which holds the
byte-identical `--view`.

### 10.249 The UTF-8 validators' ASCII fast path: 87.6M Ir, 2.1% (2026-12-19)

The seam 10.248 ranked: both validators on the tape read now answer an ASCII
slice with an ASCII test before entering the decoder (`main.rs`, `utf8` and the
new `text`). `from_utf8` fell from 197.7M to 18.6M self Ir and
`validate_utf8_compat` from 138.3M to 19.7M; the 297.7M that would be is not
what the program saved (below), because the ASCII test itself costs.

Evidence: paired callgrind on the same argv as 10.247 (`--view --home`, the
same retained home and store copy), new side
`/mnt/mishe-scratch/rp-diff-20261219d/cg.new.out`: 4,171.1M Ir against the
committed 4,258.7M baseline, 87.6M (2.1%) less. Program total fell less than
the validators' own saving because `mishe_role_view::main` absorbed the inlined
ASCII test (490.8M to 686.1M). `--view` is byte-identical (7,029 lines, same
`view_digest=fff141f645499726`, same `verified=198565`, also under valgrind).
`cargo test --release` passes (role-view 7, the golden Python-differential tests
included).

The unsafe is one line per helper, guarded by the `is_ascii` check just made:
ASCII is UTF-8, so the slice is valid by construction. If that reasoning is
wrong the golden tests' non-ASCII cases are the counterexample to look for.

Standing question: what remains is `Pass::entry` (494.3M, unchanged), `main`
(686.1M; the ASCII test is now part of it), `memcpy` (206.0M) and the store
scan (10.246). Next: read `main`'s inlined self cost in the new profile to see
whether the ASCII test itself is cheap or whether the fast path should test
only the body lines, then decide between that and the store scan.
### 10.250 The header timestamp check reads bytes, not str slices: 24.3M Ir, 0.58% (2026-12-19)

10.249's standing question, answered by the retained profile rather than a
guess: in `/mnt/mishe-scratch/rp-diff-20261219d/cg.new.out` the two header
stamp checks were `timestamp_in_range` 85.6M self (2.0%) and
`timestamp_shape`'s index `.all` 56.1M plus `timestamp_shape` 31.3M, 173.0M
together (4.1%), each run once per entry (313,443). `timestamp_in_range`
sliced `main[i..i+2].parse()` six times per entry, and `timestamp_shape`
iterated a 14-index list, testing one byte at a time.

Now `timestamp_shape` tests exactly 19 bytes with the five separator
positions fixed and every other byte a digit, and `timestamp_in_range` reads
each fixed-width field through `digits`, a bounded byte reader that keeps
`u32::from_str`'s verdicts (ASCII digits, one optional leading `+`) and
returns None instead of panicking on a short, non-digit or non-boundary
slice. A field that does not parse still reads as 0, exactly as the old
`parse().unwrap_or(0)` did.

Evidence: paired callgrind on the same argv and retained home, base the
installed 10.249 binary (`8b2985ff…`, `860cf917b`) and candidate the new build,
a fresh reflinked store copy per side warmed once first:
`/mnt/mishe-scratch/rp-diff-20261219e/cg.base2.out` 4,166.6M Ir against
`cg.cand2.out` 4,142.4M (a second candidate run measured 4,142.4M, 50k apart),
24.3M (0.58%) less. `timestamp_in_range` 85.6M to 92.5M (the digits loop
inlined into it), but the shape's 87.4M fell to 47.0M and the total fell.
`--view` byte-identical on the warm pair (sha256 `dd17494f…`; the retained
baseline view is `9bd08ffa…`, which differs only because the store copy is
now warm). `cargo test --release` passes (role-view 8); the new differential
test keeps the old slicing bodies as the oracle and walks every one-byte
substitution and prefix of a stamp over a mixed alphabet, requiring equal
verdicts wherever the old slices did not panic and no panic anywhere. It
caught two defects in the first drafts: a two-byte year read and a missing
`+` sign.

Measurement note: the first pair used `/mnt/mishe-scratch/cargo-target-rp-new`'s
binary, which predates 10.249, so it mixed two changes (the 10.249 ASCII test
was part of that 115.7M difference, `from_utf8` 197.7M there against 18.6M
here); only the same-source pair above is the differential.

Standing question: `Pass::entry` (494.3M) and `main` (686.1M) still dominate;
the store scan is 10.246's open seam.

### 10.251 `first_line` skips all-ASCII words eight bytes at a time: 39.5M Ir, 0.98% (2026-12-19)

`first_line` was 144.8M self (3.6% of the 4,018.1M full-tape profile in
`cg.installed.out`): a per-byte loop over long all-ASCII bodies. It now tests
eight bytes at once with the SWAR `hasless(w, 0x20)` borrow mask and the high
bits: a word is skipped only when every byte is 0x20..=0x7f, so no ASCII break
(< 0x20) and no non-ASCII scalar (high bit) can be crossed. A flagged word
falls through to the unchanged per-byte/char logic, so the Python `splitlines`
break set is not re-implemented.

Evidence: the full-tape paired callgrind in
`artifacts/rust-plan-20261107/run-first-line-swar-full-pair-20261219.sh` gave
`/mnt/mishe-scratch/rp-swar-full-20261219/cg.old.out` 4,010.4M Ir against
`cg.new.out` 3,971.0M Ir, 39.46M (0.98%) less; `first_line` self 144.77M to
105.30M (-39.46M, -27.2%), and the total drop equals the seam drop, so nothing
else regressed. `--view` is byte-identical (sha256 `9bd08ffa…` on both, each
side reflinked from the retained store and warmed once). Earlier bounded pair
(`--size 20000000`): 19.48M to 13.05M, same bytes.

Tests: `cargo test --release --locked` in `rust/mishe-role-view` passes 9
tests, including the new `first_line_matches_splitlines_breaks_at_word_offsets`
(each break at offsets 0..=12, 1..=12 repeated multi-byte scalars, sub-0x20
controls that are not breaks, short tails).

Host note: memory PSI avg10 was 0.00 at start; co-tenant work (a 1.6 GB
`repro.py` and several omp processes) pushed memory PSI to ~45 during the
pair and load1 to 5–18 on 4 CPUs. The measured reader peaked at 39 MB RSS;
the script's own gate was passed with `ALLOW_LOADED=1` after the plant's
`host-load-headroom` signal read GREEN on memory headroom. Test build ran under
`systemd-run --scope MemoryMax=2G nice -n 19` when memory PSI avg10 was 0.05.

Standing question: `Pass::entry` (494.3M), `main` (683.8M), memcpy (201.2M),
sqlite (175.7M) and `store::lookup` (152.4M) are now the top self costs; the
store scan remains 10.246's open seam.

### 10.252 The store's hex digest decode reads a 256-byte table: 36.1M Ir, 3.36% (2026-12-19)

The seam 10.246/10.251 left open: `key()`, the hex-to-`[u8; 32]` decoder the
store runs on every row it classifies and every digest a pass looks up, matched
each byte through two range arms. It is inlined into both `Store::lookup`
(152.4M self in the full-tape profile, ~198k lookups) and `classify` (127.1M
over the store's rows), so both paid the per-byte branch chain. `key()` now
reads a const `HEX` table (0..=15 for `0-9a-fA-F`, 0xff otherwise) and rejects
either half with one `(high | low) & 0xf0` test; `nibble()` is gone.

Evidence: bounded paired callgrind on `--view --home` with `--size 20000000`
(same retained home/tape and store copy, a reflinked store per side warmed once),
`/mnt/mishe-scratch/rp-hex-pair-20261219/`: `cg.old.out` 1,074.4M Ir against
`cg.new.out` 1,038.3M Ir, 36.1M (3.36%) less. `classify` self 127.09M to
95.54M (-31.55M) and `lookup` self 28.44M to 23.89M (-4.56M), the whole drop
accounted for. Both views are byte-identical (sha256 `f78c7e40…`). `cargo test
--release --locked` in `rust/mishe-records` passes 8 tests; the new
`key_decodes_valid_hex_and_rejects_every_other_byte` keeps the old per-byte
match as its oracle over every valid pair, every byte value in one position,
all invalid positions and all short lengths.

Installed via `tools/install-rust-binaries.sh`: `SITE_HOME/bin/mishe-role-view`
sha256 `a3824973…`, install record `source_commit` f5ef2a338. Live check on the
real site home (`--view --home .mishe-tauftauf`) completes in 1.01 s with the
latest entry `V 315782 … health 408`. A full-tape callgrind pair was not run
this wake (the 20 MB range is the differential; extrapolated saving is ~130M Ir
on the full tape, UNKNOWN until measured).

Standing question: the next self costs are `main` (683.8M), `Pass::entry`
(494.3M), sqlite VDBE ~293M and the allocator ~292M; `lookup`'s remaining cost
includes a per-hit `kind.to_string()` plus `Pass::entry`'s clone (two
allocations per verified entry) and the map's hash/lookup.

### 10.253 The canonical tape stamp is read at fixed offsets: 9.2M Ir, 0.89% (2026-12-19)

`parse_stamp` is 157.3M self over only 92,506 calls (~1.7k Ir each) in the
full-tape profile: each call ran `strip_suffix`, `split_once`, three `split`
iterators, `str::parse` per field and a `to_string` for the fraction. The
canonical tape stamp `dddd-dd-ddTdd:dd:dd(.d{1,6})?Z` is now decoded byte-wise
by `parse_canonical_stamp`: the length, separators and each two-digit field are
checked before any slice, so no slice can land off a char boundary or past the
end (the general path can panic on non-ASCII input; the fast path cannot), and
the fraction is padded on the right by multiplication. Any other shape falls
back to the unchanged general path, so `str::parse`'s exact semantics still
decide everything non-canonical.

Evidence: paired callgrind on `--view --home --size 20000000`, both sides'
stores warmed first, `/mnt/mishe-scratch/rp-stamp-pair-20261219/`: 1,038.2M Ir
against 1,028.9M Ir, 9.2M (0.89%) less. `main -> parse_stamp` 12.05M to 2.81M;
`CharSearcher::next_match` -4.74M, `u32::from_ascii_radix` -1.25M,
`SplitInternal::next` -0.79M and the allocator's `try_allocate_in` -0.29M
account for it. Both views are byte-identical (sha256 `f78c7e40…`). `cargo test
--release --locked` in `rust/mishe-role-view` passes 10 tests; the new
`canonical_stamp_fast_path_agrees_with_the_general_path` keeps the general path
as the oracle over every one-byte substitution of a base stamp, every prefix,
range edge cases and non-canonical shapes.

Installed via `tools/install-rust-binaries.sh`: `SITE_HOME/bin/mishe-role-view`
sha256 `8826ce94…`, install record `source_commit` d962ba57. Live check on the
real site home (`--view --home .mishe-tauftauf`) completes in 0.93 s
(`fold entries=315810 … verified=198777`).

Standing question: the remaining top self costs are `main` (683.8M),
`Pass::entry` (494.3M), memcpy (193.8M, spread over many callers), sqlite VDBE
(175.7M) plus its column accessors, and `store::lookup` (152.4M) with
`classify` (127.1M).

### 10.254 Sharing the record kind by `Arc<str>` is refuted: +15.0M Ir (2026-12-19)

10.253's standing question, the `String` clone per verified entry. In the
4,258.7M full-tape profile `Pass::entry` clones the kind once per verified
entry (198,565 calls) after `lookup` has already built a `String` from the
stored `Box<str>`, and `Held` clones it again on a repeat reference. The
hypothesis: hold the kind as `Arc<str>` from `classify` through `Raw`, `Hit`,
`Held` and the decision, so every repeat is a refcount bump.

Two shapes were built and both were measured on the 10.253 pair layout
(`--view --home --size 20000000`, reflinked store copies warmed once each,
`/mnt/mishe-scratch/rp-kind-pair-20261219/`; the baseline is the installed
10.253 binary, 1,029.0M Ir):

- `lookup` rebuilding a `String` from the shared kind (the minimal diff):
  candidate 1,044.0M Ir, **+15.0M (1.46%)** more.
- `entry` returning `Option<Arc<str>>` and `lookup` cloning the `Arc` from
  the row: candidate 1,044.0M Ir, the same +15.0M.

`--view` is byte-identical in both (sha256 `f78c7e40…`), and both crates'
tests pass (role-view 10, records 8), so the refutation is cost, not
correctness. The reason is visible in the per-function table: `Arc<str>` is a
fat pointer whose clone has to be re-checked and whose refcount bump and drop
are atomic ops on a path that runs 176k times (`Arc<[u8]>::copy_from_slice`
6.0M, `Arc<str>::drop_slow` 2.4M appear in the store scan), `classify` stayed
at 95.0M against its 95.5M baseline and `lookup` rose from 23.9M to 24.6M. The short kind strings fit the allocator's fast bins, so the `String`
copy the change removed was cheaper than the atomics it added.

Reverted: no commit; the tree is clean (`git status` empty). The kind stays a
`String` at the decision boundary.

Standing question: what remains of the per-entry cost is the store path
(`lookup` 152.4M + `classify` 127.1M + sqlite VDBE 175.7M plus accessors). The
next design to test is not sharing the kind but never materialising it on the
role view's path at all: the `struct Entry`/`pass.entry` caller discards the
kind (`let (decision, _) = pass.entry(...)`), so a pass configured without
kind could skip `classify`'s `from_utf8`+`Arc`/`Box` for the kind column
entirely. Measure it the same way; what would change the verdict is a paired
run where the drop exceeds the spread.

### 10.255 The view pass skips the stored kind it discards: 68.7M Ir, 6.7% (2026-12-19)

10.254's refutation left the next design: the role view discards the decision kind
(`let (decision, _) = pass.entry(...)` on every entry), so never materialise it on
that path. `Store::open` now takes `want_kind`; `classify` still applies the exact
type rule (a `kind` column that is not valid UTF-8 TEXT is still a miss, so the
row is re-verified) but stores `Kind::Present` without allocating a `Box<str>` per
store row, and `lookup` returns `Hit.kind: None` without the per-hit `String`
clone. `Pass::open` takes the same flag; `mishe-records` (the binary) passes
`true`, preserving its `V`/`N` kind output, and `mishe-role-view` passes `false`.
`Held` still keeps the verified kind because `flush` writes it to the shared
store.

Evidence: paired callgrind on `--view --home --size 20000000` over the same
reflinked store layout as 10.254 (`/mnt/mishe-scratch/rp-kindview-pair-20261219/`,
both homes warmed once): the old installed 10.253 binary is 1,028,974,649 Ir
against the installed 10.255 binary's 960,294,167 Ir, **68.7M Ir (6.67%) less**
(the commit build measured 960,294,467). The views are byte-identical in all
three (sha256 `f78c7e40…`). `cargo test --release --locked` passes 9 tests in
`mishe-records` (the new `kindless_store_matches_kind_store_and_keeps_the_type_rule`
covers hit/None, a NULL-kind row as a miss on both point and scan paths, and the
typed store over the same file) and 10 in `mishe-role-view`. Installed via
`tools/install-rust-binaries.sh`: `SITE_HOME/bin/mishe-role-view` sha256
`9683f16b…`, install record `source_commit` 84bfd691f. Live check on the real
site home completes in 0.86 s (`fold entries=315831 view=2180 verified=198778
decisions=198778/0/117053`), and `mishe pain read rust-plan --launcher dashboard`
exits 0 through the installed binary.

Standing question: the remaining top self costs are `sqlite3VdbeExec` (175.7M),
`classify` (97.1M), `main` (73.0M), `Pass::entry` (52.9M), the sqlite column
accessors (`sqlite3_column_type` 48.1M + `rusqlite Statement::value_ref` 42.3M +
`sqlite3_column_int64` 27.5M), `lookup` (24.8M), the map insert (20.0M) and
`from_utf8` in `classify` (17.1M). The next seam to test is the per-column
accessor and type dispatch in `classify` on the store scan (~193k rows).

### 10.256 The store scan reads each column's storage class once through sqlite3_stmt: 79.6M Ir, 8.3% (2026-12-19)

10.255 left the sqlite column accessors as the largest avoidable store cost:
each `Row::get_ref` calls `sqlite3_column_type` and then a typed getter, so the
scan paid `sqlite3_column_type` 48.1M, `rusqlite` value_ref 42.3M and
`sqlite3_column_int64` 27.5M Ir. `Store` now prepares the same SELECT with
`sqlite3_prepare_v2` through `Connection::handle()` and reads each column's
storage class once, calling only the matching getter (`classify_raw`), in the
same order and with the same type rule as `classify`: a wrong-class row is a
miss, not a store fault; invalid UTF-8 in `kind` is still a miss; `want_kind`
still skips the `Box<str>`.

Evidence: paired callgrind on `--view --home --size 20000000` over the same
reflinked store layout as 10.254 (`/mnt/mishe-scratch/rp-ffi-scan-pair-20261219/`,
both homes warmed once): the installed 10.255 binary is 960,292,947 Ir against
the commit build's 880,646,090 Ir, **79.6M Ir (8.29%) less**, well above the
~2% run spread. The `--view` output is byte-identical (`view_digest=8c557df5460b1b92`,
`fold entries=36827 view=251 verified=25462 decisions=25462/0/11365`).
`cargo test --release --locked --offline -j1` passes 10 tests in `mishe-records`
(the new `raw_scan_matches_safe_reader_on_the_type_rule` covers REAL/TEXT/NULL
identity columns, INTEGER/REAL verified_at, NULL/empty/invalid-UTF-8-TEXT/BLOB
kind, wrong-length and non-hex digest, BLOB/NULL digest, and both `want_kind`
values on point and scan paths) and 10 in `mishe-role-view`. Installed via
`tools/install-rust-binaries.sh` from commit 921aaf0: `SITE_HOME/bin/mishe-role-view`
sha256 `09b6f75a…`, install record `source_commit` 921aaf0; the live read on the
real site home completes in 0.72 s (`fold entries=36827 view=251 verified=25462
decisions=25462/0/11365`, `view_digest=8c557df5460b1b92`) and
`mishe pain read rust-plan --launcher dashboard` exits 0. `mishe-records` is
component-managed and skipped by that script; promoting its component is
follow-up.

Standing question: the remaining store pass still pays `sqlite3VdbeExec` and
the map insert; `classify`'s `from_utf8` (17.1M Ir) and the point-path
`rusqlite` accessors are the next candidates.

### 10.257 The records component is promoted to the scan commit, with a check that crosses the scan limit (2026-12-19)

10.256's binary was already live in `mishe-role-view` (bootstrap install), but
`mishe-records` is component-managed and stayed at its 2026-12-16 release
`994837ce`. Promoted it at `921aaf0` (includes the raw sqlite3_stmt scan
`976bdb7`; `rust/mishe-records` did not change after that commit). The old
promotion check (`records-check.json`) exercised only a one-row store, which
never crosses `POINT_LOOKUP_LIMIT` (2048) and so never entered the raw scan. The
new check (`SITE_HOME/artifacts/rust-plan-20261107/records-check-scan-20261219.json`)
keeps the old single-record N/P/V, bad-digest and warm assertions and adds a
2050-entry warm store, so the second verify pass crosses the limit into the scan
and serves the last lookups from the raw-accessor map; tested against the old
installed binary: exit 0 in 0.65 s.

Delivered: the promotion ran the new check against the new release bytes and
passed; `components/mishe-records/current` moved `994837ce` ->
`921aaf0`; `mishe component install` updated `SITE_HOME/bin/mishe-records` from
sha256 `8238f35e…` to `ec31d039…` (install record `source_commit` 921aaf0);
`mishe component verify mishe-records` is GREEN. `mishe pain read rust-plan
--launcher dashboard` through the live site exits 0 in 0.44 s. The build ran
through a capped cargo wrapper (`systemd-run --user --scope -p MemoryMax=2G nice
-n 19`, `CARGO_BUILD_JOBS=1`) given the 23:12Z host restore.

Standing question: unchanged; the next profile (paired callgrind on the same
reflinked store) is the `sqlite3VdbeExec` / map-insert cost, then the point-path
`rusqlite` accessors and `from_utf8`. Skipped this wake because host CPU
pressure sat near 9 avg10 after the restore; safe trigger is a quiet host
(memory and CPU pressure near zero) with the same bounded `--size 20000000`
pair.

### 10.258 The digest decode's pair table: 3.1% fewer instructions, about 6% wall, delivered (2026-12-20)

The 10.257 profile on the live binary (`921aaf0`, reflinked pair under
`/mnt/mishe-scratch/rp-ffi-scan-pair-20261219/`, `--view --home --size 20000000`)
ranks `mishe_records::store::key` at 73.0M Ir (8.29%). Three candidates were
measured on that same pair, each against the live binary's 880,629,861 Ir:

- **Refuted, reverted:** a single error accumulator with a fixed-length array
  in `key`: 874,636,691 Ir (-0.68%), under the plan's run-spread bar.
- **Refuted, reverted:** the point path through a cached raw `sqlite3_stmt`
  instead of rusqlite's `get_ref`: 880,457,197 Ir (-0.02%). The `--view` run
  passes the 2,048-lookup limit and reads the scan, so the point path is not hot
  here, and `sqlite3_column_type` stayed at 48,123,114 Ir.
- **Kept:** a compile-time `PAIR: [u16; 65536]` table (128 KiB) mapping each byte
  pair to its digest byte, or `0x100` for any non-hex pair, so `key` does one
  load per pair and one accumulator test: **853,598,931 Ir (-3.07%)**, output
  digest unchanged (`view_digest=8c557df5460b1b92`, `fold entries=36827 view=251
  verified=25462 decisions=25462/0/11365`).

Callgrind does not model the table's cache misses, so wall time was measured
directly: three batches of 30 runs each, live then candidate, same argv:
live 5.22 / 5.27 / 5.53 s, candidate 5.04 / 5.08 / 4.94 s (about 6% less).
Peak RSS is unchanged in the 8-run check (44,392 vs 44,688 KB).

Tests: `cargo test --release --locked --offline -j1` passes 10 in `mishe-records`
(the `key` oracle covers every byte value) and 10 in `mishe-role-view`.

Delivered: commit `65dafc526` (`rust/mishe-records/src/store.rs` only).
`mishe component promote mishe-records 65dafc5263170a6b734f68ade9f6599f5db57f38
--check-file SITE/artifacts/rust-plan-20261107/records-check-scan-20261219.json`
returned `phase promoted`, `previous 921aaf0`, verify GREEN. Then
`tools/install-rust-binaries.sh` (under `systemd-run ... MemoryMax=3G`) installed
`SITE/bin/mishe-role-view` at sha256 `6f985ea0…`, install record
`source_commit 65dafc52`. The live read on the real site returns exit 0 and the
same `view_digest`, and `mishe component verify mishe-records` is GREEN.
Note: the installer also rebuilt and reinstalled `mishe-cgroup-counters` from
HEAD (sha256 `31e7f82b…`, no source change in that crate).

Standing question: the scan now pays. After the change, `sqlite3VdbeExec` is
175,677,947 Ir (20.6%), `Store::lookup` (with the raw row classifier inlined)
83,426,496 (9.8%), `sqlite3_column_type` 48,123,114 (5.6%),
`sqlite3_column_int64` 27,498,900 (3.2%), the scan map's `insert` 20,007,543
(2.3%) and `reserve_rehash` 15,501,145 (1.8%). The next cheap measurement is
pre-sizing the scan map from the store's row count, which removes the rehash
cost without changing the map's contents; it has to be paired against the
current live binary on the same pair before any claim.

### 10.259 The store scan reads each column's sqlite3_value once: 68.1M Ir (8.0%) less, delivered (2026-12-20)

10.256's `classify_raw` called `sqlite3_column_type` and then the matching
`sqlite3_column_*` getter per column, so SQLite's `columnMem` (connection mutex
plus bounds check) ran on every call, about 16 times per row. It now calls
`sqlite3_column_value` once per column and reads type, text, bytes, int64 and
double through the returned `sqlite3_value`; the order and type rule are
unchanged (a wrong-class row is still a miss, invalid UTF-8 kind is still a
miss, only the matching getter is called). The statement is not stepped or
otherwise used between the value reads, so the pointers stay valid until the
next step. `classify` (the rusqlite point path) is unchanged.

Evidence: paired callgrind on `--view --home --size 20000000` over the same
reflinked pair (`/mnt/mishe-scratch/rp-ffi-scan-pair-20261219/`, candidate and
live binary both on `home.new` after a warm run): live `65dafc526` binary
853,614,009 Ir vs new 785,538,627 Ir, **68,075,382 Ir (7.97%) less**, well
above the ~2% spread. The `--view` output is byte-identical on the first line
(`fold entries=36827 view=251 control=217 inbox=0 recent=12 sources=26
yield=true view_digest=8c557df5460b1b92 verified=25462
decisions=25462/0/11365`). Tests: `cargo test --release --locked --offline -j1`
passes 10 in `mishe-records` and 10 in `mishe-role-view`.

Refuted and reverted in the same wake: pre-sizing the scan map from
`SELECT count(*) FROM verified` (a 3.8 ms index count on the pair store) did
remove `reserve_rehash` (15.5M Ir), but measured 839,163,186 Ir against the live
binary on the same pair, only 14,450,823 Ir (1.69%) less, under the ~2% spread
bar. It is not in this change.

Delivered: commit `8d1d1e2` (`rust/mishe-records/src/store.rs`).
`mishe component promote mishe-records 8d1d1e2 --check-file
SITE/artifacts/rust-plan-20261107/records-check-scan-20261219.json` returned
`phase promoted`, `previous 65dafc526`, verify GREEN. Then
`tools/install-rust-binaries.sh` (under `systemd-run ... MemoryMax=3G`) installed
`SITE/bin/mishe-role-view` at sha256 `a6203b41…`, install record `source_commit
8d1d1e2`. Live read on the real site exits 0 in 0.21 s with the same
`view_digest=8c557df5460b1b92`; `mishe pain read rust-plan --launcher dashboard`
exits 0.

Standing question: the scan's remaining top self costs are `sqlite3VdbeExec`
175,677,947 Ir (22.4%), `Store::lookup` (with the classifier inlined)
87,829,089 (11.2%), `main` 73,003,879 (9.3%), `Pass::entry` 52,926,698 (6.7%),
`sqlite3_column_value` 48,783,560 (6.2%), the scan map's `insert` 20,007,543 and
`reserve_rehash` 15,501,145 (2.6% together), and `from_utf8` in `classify_raw`
17,137,762 (2.2%). `sqlite3_column_value` is now the one call per column that
replaces the getter/lock overhead; the next candidate is the map
insert/rehash pair or the per-row `from_utf8` on `kind`.

### 10.260 The scan's hex decode is ~299 instructions per row; SIMD candidate awaits a quiet host (2026-12-20)

The delivered `8d1d1e2` profile (785,538,627 Ir) lists `Store::lookup` at
87,829,089 Ir (11.2%) with `classify_raw` and `key()` inlined (no symbols of
their own). Disassembling that binary's `Store::lookup`
(`SITE_HOME/artifacts/rust-plan-20261107/rp-lookup-8d1d1e2.asm`, from the
scratch pair's source copy) shows
the scalar `PAIR` decode unrolled over all 32 pairs at `a1481-a185d`: 233
instructions, followed by a 66-instruction byte copy from the stack pair slots
into the returned `[u8; 32]` at `a1a01-a1be3`. That is ~299 instructions per
store row, and the 174,227-row store (plan 10.259's pair) gives **~52.1M Ir
(6.6% of the run)** — the largest in-scope seam left above the ~2% bar, and not
covered by the already-skipped `from_utf8` or pre-sizing items.

Candidate (prepared, not committed): in `rust/mishe-records/src/store.rs`, keep
`key_scalar` (the `PAIR` table) as fallback and dispatch `key` to an SSSE3
`key_ssse3` when `is_x86_feature_detected!("ssse3")`; it loads 16 hex chars per
vector, validates high/low nibbles with two `pshufb` permission tables, adds 9
to letter nibbles, and packs adjacent pairs with `maddubs` (high*16+low). The
type rule, mixed-case acceptance and rejection of every non-hex byte are
unchanged. A test compares `key`, `key_scalar` and `key_ssse3` against the
existing per-byte oracle at all 64 positions x 256 byte values.

Evidence available: the exact functions compiled standalone with `rustc -O`
under a 512M scope (`nice -n 19`, outside the checkout) and passed all 16,384
oracle probes plus mixed-case samples; `key_ssse3` is 93 disassembly lines
(~70 executed instructions per call) against ~299 scalar instructions per row.
That supports a predicted ~4-5% Ir drop, not a live-crate measurement.

**UNKNOWN / deferred:** the crate build, `cargo test`, and paired callgrind were
not run. From 04:44Z to 04:54Z `/proc/pressure/memory` was `some avg10` 9-51%
(`avg60` 5-40%, `full avg10` 8-42%), far above the near-zero rule for a build,
so no heavy step was taken. The repository was restored to HEAD (no partial
edit left in the shared checkout); the candidate patch is at
`SITE_HOME/artifacts/rust-plan-20261107/simd-hex-key-candidate-20261220.patch`.

Safe trigger and next action: when memory pressure is near zero with >= 8 GB
available, apply the candidate diff, copy/point the build outside the checkout,
run `cargo test --release --locked --offline -j1` in `rust/mishe-records` and
`rust/mishe-role-view` under `systemd-run --user --scope -p MemoryMax=2G nice
-n 19` with `CARGO_BUILD_JOBS=1`, then paired callgrind on the existing
`/mnt/mishe-scratch/rp-ffi-scan-pair-20261219/` `home.new` pair against the
installed `8d1d1e2` binary (785,538,627 Ir). Keep only if `view_digest` stays
`8c557df5460b1b92` (same first line) and the drop is above ~2%.

**Candidate artifact corrected (2026-12-20 05:05Z):** the earlier `.patch`
under `SITE_HOME/artifacts/rust-plan-20261107/` was rtk's rendered diff summary,
not an applyable patch, and its new test called `try_into` on a `str`. The
candidate is now stored as a raw `git diff` at
`SITE_HOME/artifacts/rust-plan-20261107/simd-hex-key-candidate-20261220.diff`
(test uses `mixed.as_bytes()[..64]`), verified with `git apply --check` against
clean HEAD (`073a62ba9`). Use `rtk proxy git diff` for any stored diff; plain
`rtk git diff` compresses context away. Memory pressure was still `some avg10`
13-23% at 05:03-05:05Z and `free` was 0.5-1.8 GB (available ~19 GB), so the
crate build/test/callgrind remain UNKNOWN and are deferred again.

**MEASURED AND REFUTED (2026-12-20 05:51Z):** memory pressure fell to `some
avg10` 0-4% at 05:41Z, so the deferred build was run capped (`MemoryMax=2G`,
`nice -n 19`, `CARGO_BUILD_JOBS=1`) in a scratch copy under `/var/tmp`, outside
the checkout. `cargo test --release --locked --offline -j1` passed with SSSE3
active: mishe-records 11/11 (including
`key_backends_agree_with_the_oracle_at_every_position`) and mishe-role-view
10/10. Paired callgrind on a copy of `rp-ffi-scan-pair-20261219/home.new`,
installed `8d1d1e2` binary against the patched build: **3,448,045,949 Ir old vs
3,386,913,938 Ir new, a 61,132,011 Ir (1.77%) drop**, with the same
`view_digest=fff141f645499726` on the first line. `key_ssse3` itself costs
32,985,920 Ir (0.97%) over ~336k calls, so the scalar path it replaced was
~94.1M Ir at ~281 Ir/call, consistent with the 299/row disassembly. The drop is
below the ~2% keep bar, so the candidate is **not delivered**; the earlier
~4-5% prediction was too optimistic (the scalar decode was already tighter
than the unrolled disassembly suggested). Evidence:
`SITE_HOME/artifacts/rust-plan-20261107/simd-hex-ir-20261220.md`. A durability
note for future pairs: `decisions=` counters reflect the mutable verified store
(a warmed store reports all `Verified`), so only `view_digest` is a stable
cross-run comparison.

### 10.261 The profile attributed by line; a two-table hex decode is refuted (2026-12-20)

10.260's standing question, answered by a line-attributed profile instead of a
guess. The pin `eda0614f6` has no Rust commits since `8d1d1e20c`, so the
retained pair still profiles the live code: `--view --home --size 20000000`
on `/mnt/mishe-scratch/rp-ffi-scan-pair-20261219/` is 880,646,090 Ir with no
debug info and 793,117,978 Ir rebuilt with `line-tables-only`. The store is
**75% of the run**: the same tape without `--home` is 202,377,817 Ir, so the
verify pass is ~590.7M Ir. By line, `Store::lookup` self is 84,516,462 (10.66%),
`sqlite3VdbeExec` 173,784,635 (21.9%), `sqlite3_column_value` 54,881,505 (6.9%)
over 1,219,589 calls, and inside `key` the single `PAIR[...]` line is
34,812,437 Ir plus 11,339,906 for the `bad |=` line: ~46.2M Ir for the table
loads, against ~7.6M for the whole `DigestHasher` path.

So the 128 KiB `PAIR` table load (~1,800 Ir per 64-byte digest) dwarfs the
hash. Candidate: read two 256-byte `HEX` nibbles and combine them, keeping the
same type rule. Measured paired on one store snapshot (each arm started from
an identical copy, both restored to the same decision split
`25462/0/11365` and `view_digest=8c557df5460b1b92`): `Store::lookup`
84,516,462 Ir (one table) vs 86,083,963 Ir (two tables), **+1,567,501 Ir
(1.9%) worse**; total 793,171,476 vs 804,425,562. Refuted, not delivered; the
repository is back at HEAD. An earlier run of the variant had a real defect
(`bad & 0x80` rejected valid `ff` nibble pairs, 19,290 re-verifications) that
`view_digest` did not show but the `decisions=` split did: compare the split,
not just the digest.

Standing question: with the store at 75%, the remaining costs are SQLite's own
VDBE (`sqlite3VdbeExec` 21.9%) and per-column value reads, not Rust decode
arithmetic. The next candidate is reducing the columns the scan reads (the
role view discards `kind` and never reads `payload`), measured against the
174,227-row `verified_cover` index width.

### 10.262 The verified store splits metadata from payload; expiry refreshes write 31x less (2026-12-20)

The 6 h re-verification wave rewrites every stale row through
`records.verified.sqlite3`. On a 4,000-row sample of the live store (8,620,346 B
of compressed payload, SQLite 3.45.1, page 4096, `secure_delete=1`,
`verified_cover` present), `UPDATE` of the six non-payload columns wrote
16,014,472 B to the WAL (1.86x payload) and `INSERT OR REPLACE` wrote
19,145,672 B (2.22x): the payload BLOB is inline in the same row record, so even
a non-payload `UPDATE` rewrites it.

`rust/mishe-records` now keeps `verified (digest PRIMARY KEY, ino, size,
ctime_ns, mtime_ns, verified_at, kind)` and `verified_payload (digest PRIMARY
KEY, payload BLOB NOT NULL)`. A digest already in `verified` is refreshed with an
`UPDATE` that leaves its payload row alone; a new digest inserts both rows in the
same transaction. A legacy single-table store migrates on open without copying
payloads: the old table is renamed to `verified_payload`, `verified_cover` is
dropped, and only the metadata columns are copied into the new `verified` table.
On the same 4,000-row sample the refresh wave wrote **515,032 B** (0.06x payload,
31x less), and the migration wrote 824,032 B WAL with the DB file size unchanged
(13,074,432 B), extrapolating to ~36 MB one-time on the 174,445-row live store.
Contract version 0.7, crate version 0.7.0. Capped `cargo test --release --locked
--offline -j1` with SSSE3 passed 11/11, including a new migration/refresh test
and a binary smoke run on a legacy-schema home.

Next: deliver this pin through the ordinary strong gate (fresh review, activation,
revert and reapply), then read the next 6 h refresh wave with `snapshot_cost` and
`records.verified.sqlite3` WAL/scan snapshot writes against the DM #316065
acceptance (<100 MB writes, no scan snapshot >30 s).

### 10.263 Kind ASCII fast path and SQLite threading config refuted (2026-12-20)

Follow-up on the 0.7.0 role view with the migrated split store (174,227 rows,
golden `view_digest=8c557df5460b1b92`, `decisions=25462/0/11365` identical):
a kind ASCII fast path (`is_ascii()` before `from_utf8`) cuts 794,011,765 to
785,884,767 Ir (-1.02%), below the ~2% keep bar; and
`sqlite3_config(SQLITE_CONFIG_SINGLETHREAD)` breaks `Store::open` (store stays
disabled/unmigrated), while `SQLITE_CONFIG_MULTITHREAD` is safe but saves
nothing (785,885,282 Ir, same -1.02%). No code delivered; the remaining store
cost is SQLite VDBE plus per-column `sqlite3_column_value` (~30%). Evidence:
`SITE_HOME/artifacts/rust-plan-20261107/kind-ascii-mutex-20261220.md`.

### 10.264 `Pass::entry` occurrence scan refuted; expiry wave observed (2026-12-20)

The `[record]` occurrence-scan candidate in `mishe-records::Pass::entry` is
**worse**: paired callgrind on the warmed split store
(`--view --home --size 20000000`) is 794,067,882 Ir old vs 852,113,689 Ir new
(**+7.31%**), despite byte-identical output (`view_digest=8c557df5460b1b92`,
`decisions=25462/0/11365`). The scalar UTF-8 line-bounds walk around each hit
costs 70.6M more Ir than the SIMD `Lines` scan it replaced; the earlier SWAR
`Lines::next` variant was -1.70%, also below the 2% bar. Both scratch-only,
not delivered. Evidence:
`SITE_HOME/artifacts/rust-plan-20261107/occ-scan-refuted-20261220.md`.

The 15:21Z 6 h expiry wave wrote `snapshot_cost.wbytes=17,063,936` (~17 MB,
under the 100 MB acceptance) but `snapshot_s=45.878` exceeded 30 s; the last
~22 s overlapped this wake's callgrind pair, so the reading is slow with a
contention caveat. Next clean reading: the ~21:17Z wave.

### 10.265 The slow scan snapshot is its own verify child re-verifying an expiring cohort, not a SQLite writer lock (2026-12-20)

**The DM #316223 hypothesis (a concurrent writer serialization/checkpoint
blocking the scan's verify child) is refuted by the scan's own write
accounting.** `host_stage_text.py` reads `write_bytes` from `/proc/self/io`,
which includes reaped children (scratch check: a child writing 10 MiB raised the
parent's `write_bytes` by 10,485,760). In trace `d9365c7f` the snapshot stage's
`wbytes` moved 8,192 → 17,072,128, exactly `snapshot_cost.wbytes=17,063,936`,
while the scan's own feed index (`feed.index.json`) is 50 KB. So the ~17 MB of
SQLite writes inside the snapshot were made by the scan's own
`mishe-records verify` child, not by another process the snapshot waited on.

**The store confirms the same mechanism and explains the wave.** A read-only
query of `records.verified.sqlite3` at 15:49Z shows 174,449 rows, with
`verified_at` concentrated in the three scan waves: 15:00 = 22,025, 15:10 =
50,197, 15:20 = 102,161, and only ~100 rows elsewhere (one row > 6 h old).
The earlier reading observed 44,631 rows still stamped 09:21–09:23Z and 57,529
refreshed during the 15:21 scan: 57,529 + 44,631 = 102,160, the 15:20 bucket.
Every scan 19dd1d1f (19.403 s, 5.9 MB), 35993e66 (18.692 s, 9.4 MB) and
d9365c7f (45.878 s, 17.1 MB) re-verified its own expiring cohort inline.

**Why a cohort expires at once:** `Pass::entry` (lib.rs:178–193) treats a store
hit younger than `VERIFIED_MAX_AGE` (6 h) as verified and does **not** refresh
`verified_at`; only misses update it (`store.insert`). Every record verified in
one window therefore comes due together 6 h later. With all 174,449 rows now
stamped 15:00–15:20Z, the next full expiry wave is ~21:00–21:20Z, not a single
~21:17Z scan. Cost per refreshed row ≈ 0.7 ms (envelope read + sha256 +
`serde_json` parse/serialize + flush) on top of the 3–6 s tape read.

**Consequences for the acceptance (<100 MB, no snapshot >30 s):** the
read-only/`query_only` reader cannot fix this (the miss path must write the
refresh). A bounded refresh budget cannot either: an expired entry still needs
`envelope::verify` to produce its decision. Viable options are (a) make the
per-miss path cheaper, or (b) stagger expiry without ever claiming freshness
older than 6 h — e.g. a digest-derived shorter max age in `[4h, 6h]`, since
`CONTRACT.md:178` pins the exact `< VERIFIED_MAX_AGE` rule today and a contract
change needs review. Next bounded measurement: replay one verify pass over the
scratch `home.new` store with its rows aged past 6 h to measure per-miss cost
and the spread under a staggered threshold, then confirm on the 21:00Z live
wave.

### 10.266 Digest-spread expiry cutoff in `mishe-records` (2026-12-20)

Direct scratch measurement on the full 313,443-entry tape
(`/mnt/mishe-scratch/rp-ffi-scan-pair-20261219/home.new`, `Feed.entries(facts=True)`):
an all-hit pass took **6.249 s with no store writes**; after all 174,227 rows
were due, the same pass took **78.196 s** and stamped the store (~0.41 ms per
refreshed row). That reproduces the live 15:21Z slowdown without any concurrent
writer.

Fix: `lib.rs` now computes a digest-derived cutoff
`hit_max_age(digest) = VERIFIED_MAX_AGE * (0.5 + 0.5 * first_byte/255)` in
`[3 h, 6 h]`; a row is still a hit only while `age < hit_max_age(digest)`. The
6 h bound is unchanged, an unreadable digest falls back to 3 h, and decisions,
kinds and payloads are unchanged — only when a row comes due. At steady state
a 10-min scan pays at most ~1/18 of the store (~9.7k rows, ~4 s + 6.2 s
baseline) instead of 45.9–78 s; total verifications rise ~33% (average lifetime
4.5 h). Contract 0.8 (`CONTRACT.md`). Checks: `cargo test` 12/12; full
`tests/test_mishe_records_verify.py` 19/19 against the candidate release binary
including the new spread/bound test. Not yet delivered or observed live.

### 10.267 `af00a80b4` installed live; post-install scans normal, first spread wave predicted 18:00–21:25Z (2026-12-20)

The pin alone did not carry the verifier: `feed.py` resolves `$SITE/bin/mishe-records`,
whose install record still named `ab2494d0b`. The component was promoted and
installed at 16:22:22Z (`bin/mishe-records` sha256 `fcd4142365…`,
`source_commit af00a80b4`); a digest-byte-54 row is a miss at 4.5 h and a
byte-236 row is still a hit, matching `hit_max_age` in `[3 h, 6 h]`.

Four scans since the install (16:29:34, 16:39:39, 16:51:17, 17:02:01Z) are
normal: `snapshot_s` 7.128 / 3.217 / 12.716 / 5.792, `snapshot_cost.wbytes`
90,112 / 57,344 / 32,768 / 90,112 B (the 12.7 s scan had 25 s of psi_io wait
and a 33 KB snapshot — no verify child wave). The 174,449-row store has 174,384
rows stamped 15:00–15:30Z; applying `hit_max_age(digest)` to the stored digests
puts their due times in 18:00–21:25Z, peak 9,895 rows per 10-min bucket (ramp
18:00–18:30, ~9.5–9.9k per bucket 18:30–20:50). Acceptance to read on the
18:10–21:30Z scans: `snapshot_s < 30` and `snapshot_cost.wbytes < 100 MB`,
with no decision/payload digest change. Next: read the 18:00–18:30Z scans on
the installed binary; longer wave until 21:30Z.

### 10.268 `mishe-role-view` rebuilt after `af00a80b4` records change (2026-12-20)

`rust-measurement` went RED at 17:32Z: `mishe-role-view` installed bytes came
from `ab2494d0b` (09:53Z) while the release source carried `af00a80b4`
(`mishe-records` `hit_max_age` spread expiry). `mishe-role-view` statically
links `../mishe-records` and calls `mishe_records::Pass`, so the installed
role-view verifier still used the old 6 h cohort cutoff until rebuilt; the
peer's 16:22Z `mishe-records` component install did not reach it.

Rebuilt `rust/mishe-role-view` at HEAD `bd1487028` with the installer's caps
(MemoryMax=2G, nice 19, 2 jobs, scratch target), paired over the live tape
with `--home`: byte-identical output and fold line (`view_digest=4b14fe12ba3294a5`,
198787 entries), and the new binary showed the first spread-cutoff misses
(2810 N vs 0 N old at 18:17Z, rows just over 3 h). Installed to
`$SITE/bin/mishe-role-view` sha256 `d479079953b4…` with `source_commit bd1487028`
(old binary/record kept as `.prev-20261220T1817Z`).

`checks/rust-measurement.py` afterward: GREEN, 8 binaries checked, 0 drift,
both roles' live view equal and cache hit (senses 1.331 CPU-s, genome 1.324
CPU-s). The 18:09Z scan already shows the spread wave on the old binary path
as well: `snapshot_s` 13.466 s, `wbytes` 2,473,984 B — within the <30 s /
<100 MB acceptance. Continue reading scans through 21:30Z.

### 10.269 Spread-expiry wave observed live 18:19–21:28Z within acceptance (2026-12-20)

The rebuilt `mishe-role-view` (`bd1487028`, sha256 `d479079953b4…`) ran the
16 scans from 18:19:51Z through 21:27:59Z. Every one is inside the DM #316065
acceptance (<100 MB writes, no snapshot >30 s):

- `snapshot_s` 3.596–27.974 s. The maximum is the 19:38:20Z scan at 27.974 s;
  it ran while root `psi_mem` was 88.57/0.69 under shared neighbor pressure,
  which `docs/readings-scan-trace.md` records as context, not attribution (the
  19:48:05Z scan took 6.245 s at 96.86/75.71 during the same pressure).
- `snapshot_cost.wbytes` 3,067,904–42,688,512 B. The maximum is the 21:06:08Z
  scan at 42.7 MB, well under 100 MB.
- The two scans after `84b5d9437` record the new sub-stage split:
  21:17:49Z tape read 2.409 s / verify child 5.813 s / snapshot 8.232 s at
  33.45 MB; 21:27:59Z tape 3.818 s / verify 2.863 s / snapshot 6.692 s at
  18.24 MB.
- No digest regression: `checks/rust-measurement.py` at 21:21:04Z is GREEN,
  8 binaries checked, 0 drift; senses reader 0.264 + children 1.814 = 2.078
  CPU-s, 79 MB, 36,410 entries, live 0.189 CPU-s, `view_digest=26673a545e2d5560`;
  genome 0.205 + 0.879 = 1.084 CPU-s, 69 MB, 30,363 entries, live 0.162 CPU-s,
  `view_digest=b94775ef80f163cc`; both live views equal the rebuilt view and
  the target came from cache. The golden old-vs-new byte comparison on an
  identical tape remains the 18:17Z pair (`view_digest=4b14fe12ba3294a5`,
  198,787 entries, identical output and fold line).

The live spread-expiry wave is therefore observed within acceptance; continue
watching the timing rows for any scan crossing 30 s or 100 MB.

### 10.270 The snapshot's write total is rework, not tape size: 3 scans of 69 wrote 85% of the bytes (2026-12-20)

Reading the whole timing series instead of the newest rows corrects 10.269's
"every one is inside acceptance": the 16 scans through 21:28Z were, but the
series holds scans that were not. The 09:09:35Z snapshot (scan
`a1cad7c9…`) took 82.203 s and wrote 912,928,768 B, and the 09:20:48Z one
(`6b67427b…`) took 144.808 s and wrote 2,020,691,968 B, both over the 30 s /
100 MB bounds and both over a 297,073,325 B tape (their retained traces:
`stage:snapshot:tape-bytes=297073325`). The third, `b28b8528…`, took 29.186 s
at 583 MB.

The 69 rows that carry `snapshot_cost` (all since 22:36Z, when the field was
added) sum to 3,516.7 MB in those 3 scans against 641.1 MB in the other 66,
whose median is 57.3 KB: 85% of the recorded snapshot writes come from three
scans, each writing about 4x the tape. A larger tape cannot explain it, so the
cost is rework inside the snapshot, on the verified-store path the 21:21Z
profile already named (`sqlite3VdbeExec` ~22%, `Store::lookup` ~10.7%). The
wave median stays 4.589 s, so this is a tail, not the typical scan.

Change: the timing row now records `snapshot_tape_bytes` (the tape size the
scan reported), so `wbytes` stays readable against the tape after the trace is
deleted. docs/readings-scan-trace.md says how to read the fields and this
signature. Next: profile one snapshot whose `wbytes` exceeds the tape several
times and attribute the writes by stage (`snapshot_tape_read_s` against
`snapshot_verify_child_s` on the row are the first split), before any Rust
candidate: a store-path change must show a paired gain of at least 2%.

### 10.271 The snapshot split accounts for the whole snapshot; the tape read is CPU, the tail is contention (2026-12-21)

The 13 timing rows that carry the sub-stage split (fields exist since 22:36Z) sum
to `snapshot_s` 128.58 s: tape read 69.37 s (54.0%), verify child 59.05 s
(45.9%). The remainder is under 0.05 s on every row, so the two markers bound
the snapshot; medians are 2.39 s tape, 3.12 s verify, 6.09 s snapshot.

A standalone full read of the live tape (298,483,076 B) measures where that
tape-read time goes: a raw read through the page cache is 0.172 s
(1,739 MB/s), `mishe-tape frames` alone over the same fd 0.822 s (1.125 s with
`--facts`), and the Python consumer of its output (header split, body decode,
fact parse) 0.947 s (1.408 s with facts), best of three each. So the framing and
parse are CPU-dominated (~1.3 s against 0.17 s of I/O), and the scan's 2.39 s
median tape read is that work plus its lock and overlap.

The slowest split row, `25efc58b` (snapshot 63.35 s), spent 36.9 s in the tape
read at only 27.5 MB of writes: about 15x the median tape read, while its verify
child (26.4 s) wrote no more than `af05cbab` (4.1 s, 28.6 MB). That scan ran
under heavy shared pressure (`psi_mem` 54-62), so its tape read is waiting, not
CPU, and `wbytes` does not rank these rows.

The multi-GB `wbytes` rows (913 MB and 2020 MB) are from 09:09/09:20Z, before the
split store was delivered; the split store's refresh writes 31x less (10.262),
and every split row is under 43 MB. So that tail is plausibly already fixed and
is not a new seam.

Next: if the tape read is the seam, the measured 0.55 s Python share of it
(facts parse included) is what a Rust consumer could remove; a change must show
a paired gain of at least 2%. The full `entries(facts=True)` A/B was UNKNOWN this
wake: the runs exceeded 300 s under contention with the live scans, so it is not
evidence either way.

### 10.272 The 17-row split: the verify child is now the larger share; a 23 s child at the same writes is pressure (2026-12-21)

Reconciliation of the cut wake (`wake-rust-plan-1797810031869991064`): its commit
`f84b99623` (10.271) is on main and pushed (`push-hook.log` 00:10:46Z), and its
wall landed at 00:26:51Z. Only its chained wall-write and yield stalled under
host pressure; the engine cut it at the hard cap before the yield. Nothing in
10.271 needed repeating.

The timing series has grown from the 13 split rows 10.271 read to 17. Summed
over the 17, `snapshot_s` 175.15 s = tape read 82.48 s (47.1%) + verify child
92.47 s (52.8%), with the remainder under 0.055 s on every row; medians are
5.056 s snapshot, 2.173 s tape, 2.887 s verify. So the verify child, not the
tape read, is the larger share of the current series; the 54/46 split in 10.271
was its 13-row sample.

The newest split row, `70e54579` (appended 01:01Z, tape 298,534,092 B), is the
closest to the 30 s acceptance bound: `snapshot_s` 28.04 s, tape read 5.075 s,
verify child 22.955 s at `snapshot_cost.wbytes` 35,401,728 B, scan total 60.76 s.
Its host stage lines carry `psi_mem=88.45/53.29 psi_io=10.01/9.06` at snapshot
start and `psi_mem=87.06/59.23 psi_io=19.52/17.94` at snapshot done; the recorded
`snapshot_cost` is `psi_io_some=9.51`, `psi_io_full=8.88`, `psi_mem_full=5.94`.
`98e25918` wrote the same-sized 33.6 MB verify child in 3.133 s: same writes,
7x the time, under host pressure. So the 23 s child is waiting, not redoing
writes. The <30 s / <100 MB acceptance holds on this row, but the 30 s margin is
thin while neighbour pressure is high.

The paired `entries(facts=True)` A/B remains UNKNOWN and was not rerun this wake.
`/proc/pressure/memory` stayed at some avg10 85-90 (full 25-54) through the wake
and a readings scan was running (`mishe-tape frames` over 298,549,834 B at
01:04Z); the host-load-headroom tripwire attributed the pressure to the
neighbour slice (`tgft-plants.slice` memPSI 95) with this plant's headroom intact
(MemAvailable ~18 GB). The previous wake's same runs took 180-300 s under it,
and the wake unit's own `memory.high` is 1.5 GiB. Safe trigger unchanged: rerun
when `some avg10 <= 2` and no scan is running, outside the wake on a scratch
copy in a capped cgroup. What a clean pair must show is a removable share of at
least 2% of the snapshot; the standalone numbers put the Python `--facts` parse
increment at ~0.46 s (consumer 0.947 -> 1.408 s), so only replacing that
consumption could meet the bar, not the already-Rust framer.

### 10.273 Clean snapshot baseline: Python consumer is 1.62 s of a 3.16 s clean snapshot (2026-12-21)

The pressure cleared at 02:17Z (`/proc/pressure/memory` some avg10 0.00, full
0.00, no scan running), so the blocked baseline arm ran in a sibling capped
scope (`systemd-run --user --scope -p MemoryMax=3G -p MemoryHigh=2G
-p CPUQuota=200%`, nice 10) against the live home and `runtime/current/src`,
tape 298,669,594 B, 316,421 entries, best of three each:

- `mishe-tape frames` 0.708 s, with `--facts` 1.076 s.
- Python `_iter_streamed_feed` consumer (the loop also hashed each entry to
  check equality, ~0.2 s): 0.979 s wall / 0.830 ucpu without facts; 1.619 s
  wall / 1.275 ucpu with facts. The facts increment is 0.640 s wall /
  0.445 uCPU, confirming the ~0.46 s standalone number from 10.271.
- Full snapshot read `Feed.entries(facts=True)` (framer + Python consumer +
  `mishe-records` verify child + kind attach): 3.159 s wall, 2.586 s parent
  CPU, 2.260 s child CPU, digest `f7e325f4db575e1d` over the 316,421
  entries/facts.

So on a clean host the Python tape consumption is 1.62 s of the 3.16 s
snapshot wall (44%; 1.4 s without the probe's hashing) and the already-Rust
framer is 1.08 s child CPU. The candidate Rust consumer arm still has to be
built; its golden contract is this baseline: same 316,421-entry digest and
identical outputs of the three snapshot consumers (artifact recurrence,
DM disposition, evidence binding), paired on the same home, bar 2% of
`snapshot_s`. The baseline arm is no longer UNKNOWN; the candidate arm is.

### 10.274 Clean snapshot profile: the Python parent is two glue loops, the record feeder and the frame consumer (2026-12-21)

With pressure again at `some avg10=0.00-0.02` and no scan running, one
`cProfile` run of `Feed(home).entries(facts=True)` through
`runtime/current/src` on the live home (tape 316,430 entries; capped scope
`MemoryMax=3G -p MemoryHigh=2G -p CPUQuota=200%`, nice 10; harness
`/var/tmp/rp-snap-prof-20261221.py`, output
`/var/tmp/rp-snap-prof-20261221.out`) took 6.212 s wall, 4.80 s parent CPU,
3.02 s child CPU, 614 MB peak RSS. cProfile inflates the 3.159 s baseline in
10.273 about 2x, so read shares, not totals:

- **Frame consumer `_iter_streamed_feed`**: 3.367 s cumulative over 316,430
  entries (self 1.202). Inside it: `_read_facts` 0.907 s cumulative (self
  0.562), `bytes.decode` 0.391, `stdout.read` 0.347, `FeedEntry.__init__`
  0.330, `readline` 0.235, `split` 0.148, `endswith` 0.129.
- **Records-child feeder**: `_RecordsChild.write` 4.361 s cumulative over
  198,790 reference-bearing entries (self 0.561; the cumulative includes
  blocking on the child whose own CPU is 3.02 s). Its own Python cost is
  `BufferedWriter.write` 596,370 calls (three per entry) 1.407 s self,
  `_child_for` 0.255 s cumulative with `_same_home` Path comparison 0.204 s,
  `encode` 0.069, `translate` 0.069, `partition` 0.055.
- **Kind attach** `_attach_kinds`: 0.207 s cumulative.

So the snapshot's Python parent is dominated by two per-entry loops that exist
only to bridge the two Rust children: parse the framer's text into entries and
facts, then re-encode 198,790 of those bodies and pipe them back into
`mishe-records`, one child lookup per entry. The 10.101-10.111 conclusion that
"a Rust framer handing Python entries would still pay FeedEntry construction"
now misses the larger half: a one-pass Rust snapshot reader that frames, emits
facts and dispatches verification directly (linking the `mishe-records`
library or owning the child) removes both loops, the re-encode and the
parent→child→parent body round trip. The 10.109 prototype already built
entries in Rust at 0.59-0.65 CPU-s for 310k entries against Python's 1.45
CPU-s, so the candidate arm is a single Rust pass producing the snapshot
(entries with facts and kinds) rather than a different wire format for the
existing two-child pipeline. The three snapshot consumers still need the
entries; whether their projection also moves is the following question, not a
prerequisite for this arm. Next: build that one-pass reader against the 10.273
golden contract (identical 316,421-entry digest and identical outputs of the
three consumers on the same home, paired, bar 2% of `snapshot_s`).

Bound for that reader from the existing 10.109 prototype, rebuilt in a scratch
copy (`/var/tmp/rp-reader-20261221`, release build 0.54 s) and run directly on
the live tape (316,430 entries): 0.85 s wall, 0.33 s user + 0.51 s system CPU,
890 MB peak RSS, three runs (two repeats identical; host memory PSI was 41
during the run, but the pass is short and CPU-bound). It frames, parses and
folds every entry in one Rust pass, without the 1.076 s `mishe-tape --facts`
child or the 1.275 s Python consumer, and it does not yet compute facts or
dispatch verification. Its 890 MB RSS reads the whole tape and builds every
entry in memory, which would cross a 1 GiB unit's memory-high limit; the
committed crate must stream entries and hand only what consumers need, the way
`rust/mishe-tape` does. That the direct Rust parse is about half the Python
parse-and-frame CPU is evidence for the candidate, not its measurement: the
candidate arm still has to include facts and `mishe-records` verification and
pass the 10.273 golden contract.

### 10.275 One-pass snapshot reader built; golden measurement blocked by a store-identity accident (2026-12-21)

New crate `rust/mishe-snapshot` (commit `e7fb21fba`) implements the candidate
from 10.274: `mishe-snapshot read PATH --home SITE --start N --offset N --size N`
frames through the new `mishe-tape` library (src/lib.rs (crate-relative; never in HEAD)), computes each
entry's facts with `mishe-tape::facts`, verifies record references in-process
through the `mishe-records` `Pass` library (the same `entry`/`advance`/`flush`
semantics as the `verify` binary), and streams one `E` line per entry carrying
sequence, timestamp, source, length, four fact fields, digest and cited kind
(`rust/mishe-snapshot/CONTRACT.md`). `Feed.entries(facts=True)` uses this single
pass for the full classifying read when verification is on and no payload sink
is requested; every other shape keeps the composed framer + records path. The
crate is in the install list, the measurement/stub crate registries, and the
test resolver pins `MISHE_SNAPSHOT_BIN` from the site install.

The paired golden measurement on the live home did **not** complete in this
wake. Preparing isolated temp homes by hard-linking the live `records` tree
changed each record inode's ctime, so every verified-store row (identity
includes ctime) missed on both arms; a full all-due pass took ~60 s under
rising host memory pressure (PSI some avg10 53-75, other plant scans and
llama-server), and the new arm was interrupted at 120 s without a digest. The
live store rows are still stale after cleanup (unlinking a hard link updates
ctime again), so a detached, capped re-warm pass
(`rp-snap-rewarm-20261221` running `mishe-snapshot read` over the live tape)
was started to rewrite the verified rows; until it finishes, live verifications
pay the all-due 60-80 s path. No digest or timing claim is made for the new
reader yet: the 10.273 golden contract (identical entry/facts/kind digest and
three-consumer outputs, paired, bar 2% of `snapshot_s`) remains UNKNOWN and is
the next step once pressure is low and the store is warm. Lesson recorded for
future arms: never hard-link live records for an isolated home; use the live
home with store snapshots or a bind-mounted/copied records tree, and verify
store-hit identity before timing.

### 10.276 Golden contract passes; rebuild checkpoint uses snapshot offsets (2026-12-21)

The 10.273 golden contract is **met** on the live home with the verified store
warm. The rewarm finished at 04:56:38Z (174,452 rows in
`records.verified.sqlite3`; a direct `mishe-snapshot read` of the 299 MB tape
ran rc=0 in 2.36 s wall, 1.55 u + 0.47 s), and the live site now pins release
`823a26362` (containing `e7fb21fba`) with `bin/mishe-snapshot` installed
(sha256 `2172c546`, peer fix `5d8fe8fd8`, tests pass).

Paired arms on the live home via `runtime/current/src`
(`/var/tmp/rp-snap-golden2.py`, full outputs
`/var/tmp/rp-snap-golden2.json`), old path (`_iter_streamed_feed` +
`_verify_records` + `_attach_kinds`) vs `Feed(home).entries(facts=True)`, same
299,015,166 B tape and 316,465 entries:

- Identical entry/facts/kind digest `6ed773baa47b7208`; 198,790 entries carry
  both a digest and a cited kind on both arms.
- `_mind_artifact_recurrence` and `_coord_dm_disposition_age` outputs are
  byte-identical; `_ledger_evidence_binding` differs only in its wall-clock
  `read_at` / `measured_at` stamps (same counts and samples).
- First pair: old 6.685 s, new 5.309 s. Alternating pairs in a capped scope
  (`CPUQuota=200%`, `MemoryMax=3G`, nice 10) while host CPU PSI was ~41 from
  other minds and a training job: old wall 4.785/4.784 s, total CPU
  5.544/5.560 s; new wall 3.487/4.182 s, total CPU 4.261/4.917 s. New is
  12-28% cheaper, well past the 2% bar, digest-identical (a clean-host absolute
  wall against the 3.159 s baseline is not claimed while CPU PSI is high).

Component timing exposed a remaining duplicate pass: in `mode == "rebuild"`
`Feed.entries` called `_frame_offsets` after `_snapshot_stream` had already
framed the whole tape, paying a second `mishe-tape frames` pass (1.275 child
CPU-s, 0.700 s wall in the clean smoke below) on every live scan because the
growing tape forces a rebuild. `mishe-snapshot` now emits each entry's header
offset as a trailing field (contract 0.2; `mishe-tape`'s `frames::Entry.offset`
already existed), and `Feed.entries` records those offsets while parsing the
snapshot stream and skips `_frame_offsets` when present. A 0.1 snapshot binary
that omits the field is still parsed and falls back to `_frame_offsets`, so the
new Python works against the old installed binary; a 0.2 binary must only be
installed after the pin carries this Python (or the live scan briefly falls
back to its own reads).

Verified against a fresh release build of the crate on the live tape: streamed
offsets equal the framer's `--offsets` list element-for-element (316,465 of
316,465), entry digest equals the old composed path, `_snapshot_stream` took
2.182 s wall and the duplicate `_frame_offsets` pass (0.700 s) is gone, full
`Feed.entries(facts=True)` 2.660 s wall in a capped scope. Tests:
`tests/test_discovery_shared_snapshot.py` 5 passed (one fallback test updated
to fault `MISHE_SNAPSHOT_BIN` because the snapshot path no longer touches
`mishe-tape`), 8 targeted `tests/test_feed.py` checkpoint/offset tests passed,
`tools/check_parsing.py` PASS.

Next: after `runtime/current` includes this commit, install the rebuilt
`mishe-snapshot` with `tools/install-rust-binaries.sh` and observe a live scan
using the offset field (no `mishe-tape --offsets` call).

### 10.277 Snapshot 0.2 installed on the moved pin and observed live (2026-12-21)

`runtime/current` moved to release `326878cc280ab752d8b085e9c76ff975f9d27b8d`
(07:5xZ), which contains `ae1e943de`; `rust/` has no diff between that pin and
HEAD. `tools/install-rust-binaries.sh` was run under
`systemd-run --user --scope -p MemoryMax=4G -p CPUQuota=200% nice -n 10`
(host free ~18 GB, memory PSI avg10 0.00). It rebuilt the crates (all
"Finished" from cache except `mishe-snapshot` recompiled in 0.5 s; the
component-managed `mishe-tape`/`mishe-records` skipped) and installed
`bin/mishe-snapshot` sha256 `233baed4a06664a21c874399c96f4d863b935800ba5cacd921de29c6f9955467`
from source `0f11e729d`, built 07:58Z. Direct read of the live tape emitted the
12-field header (trailing frame offset `0` for entry 1).

Live consumer observation: `mishe-producer-readings.service` runs
`PYTHONPATH=runtime/current/src` with `site/bin` on PATH. Its 08:00:58–08:01:38Z
scan (after the install) exited 0 in 39.5 s, 20.7 s CPU, 800.2 MB peak
(`journalctl --user -u mishe-producer-readings.service`), producing
`discovery/scan-20261221T080137Z-137c004429a641e2bfb759d34e8150c2.json`; the
07:49:03Z pre-install scan took 22.6 s, 15.8 s CPU (not a clean timing pair:
a release cargo build of `0f11e729d`'s `mishe-snapshot` ran concurrently at
08:01:35 and host PSI was nonzero). A capped smoke on the same pin and binary
(`/var/tmp/rp-snapshot-live-smoke.py`) ran `Feed.entries(facts=True,
verify_records=True)` with `feed._frame_offsets` replaced by a raising stub:
316,476 entries in 6.143 s wall / 2.733 s parent CPU, spawning exactly one
child, `mishe-snapshot` — no `mishe-tape` and no second framing pass. The
published `feed.index.json` payload held 2,473 checkpoints with
`tail_offset=299111564`.

No new measurement claim beyond the 10.276 golden contract; the next step is
the next measured seam on the live pin.

### 10.278 The live snapshot splits evenly: the Rust pass and the Python parse are each ~2 CPU-s (2026-12-21)

After the 0.2 install in 10.277, the readings timing rows
(`SITE/signals/readings-scan-timing.jsonl`) show the snapshot stage is now
entirely tape read: `snapshot_verify_child_s` is ~0 in every row and
`snapshot_tape_read_s` equals `snapshot_s`. Over 61 rows `snapshot_tape_read_s`
ranges 2.2 s (median when IO `some` PSI is under 50 ms) to 15.2 s, and the
rows' IO-pressure fields track the swing (41 ms PSI at a 2.9 s read, 1.8 s PSI
at 15.2 s): the spread is contention, not a change in the pass.

Two capped runs on the live home through the pin
(`releases/50f0cca1b`, harness `/var/tmp/rp-snap-split-20261221.py`;
`systemd-run --user --scope -p MemoryMax=3G -p MemoryHigh=2G
-p CPUQuota=200% nice -n 10`; host memory PSI avg10 0.01-0.02, 16-18 GB
available; tape 299,253,540 B, 316,496 entries):

- `Feed.entries(facts=True)`: 4.907 / 2.843 s wall, parent 2.398 / 2.179,
  child 3.126 / 2.134 CPU-s (first run cold, second warm).
- `_snapshot_stream` alone (the Python header/body parse; the Rust child still
  produced the stream): 2.382 / 2.092 s wall, parent 1.512 / 1.308, child
  2.305 / 2.029 CPU-s.

A `cProfile` of the parse attributes it: `_snapshot_stream` self 1.244 s,
`BufferedReader.read` 0.612 (316k bodies + 316k separator bytes),
`FeedEntry.__init__` 0.299, `bytes.decode` 0.242, `readline` 0.190, `split`
0.090. So the remaining Python cost is the per-entry text protocol loop in
`feed.py`: parse the header, read the body, decode UTF-8, build the entry. It
is the same shape 10.274 found on the old path, now without the records feeder.

The memory side is the sharper risk: the entries read peaks at 1,141,420 KB on
the warm run, above `mishe-producer-readings.service`'s `MemoryHigh=1 GiB`
(and the pinned `Feed.entries` materializes the whole 316k-entry list), so the
live scan is throttled into the contention the timing rows show. Next seam:
stream the snapshot's entries to consumers instead of materializing them, or
emit them from Rust already projected; either needs the same golden contract
(digest and the three consumers' outputs). The parse loop itself is the stable
### 10.279 A streamed snapshot cuts peak RSS ~3.4x: the materialized list is the memory risk (2026-12-21)

Pre-gate measurement on the live home (pin `50f0cca1b`, tape 299,253,540 B,
316,518 entries; harness
`.mishe-tauftauf/artifacts/rust-plan-20261107/rss-stream-20261221.md`):

- `Feed.entries(facts=True)` (the scan's current shape): 316,518 entries,
  wall 71.7-76.6 s, child 3.83-5.25 CPU-s, parent RSS 579,120-1,138,352 KB.
- The same `_snapshot_stream` iterated once and discarded per entry: n=316,519,
  wall 1.94-3.05 s, child 1.87-1.98 CPU-s, parent RSS 330,216 KB.

The 316k-entry list costs ~800 MB of resident RSS above the stream, above
`mishe-producer-readings.service`'s `MemoryHigh=1 GiB` (1,141,420 KB warm),
which is the throttle the scan rows show. The three consumers
(`_mind_artifact_recurrence`, `_ledger_evidence_binding`,
`_coord_dm_disposition_age`) iterate the entries exactly once and hold no whole
list once handed a stream, so the candidate is a bounded projection handed to
the three readings instead of the materialized list. Its golden contract is
the existing one (digest and the three readings' outputs byte-identical), per
the 10.273/10.277 notes. Not implemented this wake; recorded as the next seam.

### 10.280 The streamed scan is live-shaped: 101 MB vs 692 MB, 8.0 s vs 21.9 s, readings equal (2026-12-21)

Post-commit measurement of `b3b4906` on the live home (not yet the pin;
harness `.mishe-tauftauf/artifacts/rust-plan-20261107/measure-20261221/`).
Each run was one process in a `systemd-run --user --scope` with
`MemoryHigh=1500M`, `MemoryMax=1900M`, `CPUQuota=100%`, on a host at
memory pressure ~0:

- The three readings each on their own tape read: 21.87 s, parent peak RSS
  692 MB.
- `_scan_tape_readings` (one streamed pass, then the three finalizers on its
  accumulators): 8.03 s, parent peak RSS 101 MB, 11,542 recurrence entries,
  174,457 named records.

The golden contract holds on the same tape: the recurrence reading is
byte-identical; the evidence reading differs only in its wall-clock
`read_at`/`measured_at` stamps (population size 4490, records without a tape
entry 19501, store records 193958, tape-named records 174457 all identical);
the disposition reading differs only in `oldest_open` by one minute
(`senses:5h53m` vs `5h54m`, a clock edge between the two runs), every count
identical (`dms=13 open=11 stall=9 p50=49m p90=78m`).

So the streamed pass is ~6.8x lower peak RSS and ~2.7x less wall time than the
three separate reads, and it stays far under the 1 GiB `MemoryHigh` that the
materialized list exceeded. Remaining step: carry it through the strong gate as
the pin.

### 10.281 The live scan's cost after the streamed pin; containment needs one resolve (2026-12-21)

`b3b4906` is already delivered: the pin `818f7213` is its descendant and
`mishe-producer-readings.service` peaks at 330.0 MB (journal, 21:30Z) where the
materialized read hit 800 MB. The strong-gate step 10.280 named was carried out
by automatic delivery.

One capped full `discovery.sample` on that pin (26.97 s, 75 observations;
`MemoryHigh=1500M`, `MemoryMax=1900M`, `CPUQuota=100%`, host memory PSI 0.00)
splits: snapshot 6.88 s, evidence census 0.71 s, evidence hash 3.78 s,
tape-readings finalizers 1.04 s, and ~13.4 s of the other readings (largest
seed-settle-result-mix 2.90 s, host 2.35, local 1.89, repo 1.58,
release-retention 1.42). The snapshot is IO waiting, not CPU: over 200 timing
rows `snapshot_s` correlates 0.835 with `psi_io_some_us`, median 5.1 s below
0.5 s of IO pressure; a Rust change cannot remove a wait.

Inside the hash stage, `outcome_publication._contained_location` was 1.9 s
cumulative over 7,339 calls (cProfile): it resolved the candidate and then
walked every component again with `is_symlink`. `resolve()` already walks
them, so `8e24d4c67` compares the resolved path with the lexical one instead.
7,184 live ledger paths and 11 fixtures (symlinked dir and file, inner and
relative symlinks, dot-dot, outside, missing) classify identically; paired
A/B over the live paths, five alternating runs: median 0.746 -> 0.623 s (16%).
The hash stage fell 3.78 -> 1.51 s in one scan run, but the snapshot stage
swings with IO pressure, so that run is not a clean pair and only the A/B is
claimed.

### 10.282 The release ledger's 745 MB parse moves to Rust: 1.17 s -> 0.22 s (2026-12-21)

Warm profile of the live scan (`nice -n 10`, memory PSI 0.00, source `ed3b2e449`):
`_repo_release_retention` 1.55 s, of which `disk_budget._pending_review_release_names`
takes 1.37 s reading 1,482 `work/releases/*.json` files (745 MB, median 600 KB) and
spending 1.07 s in Python's `json.decoder.raw_decode`. The hold decision reads six
top-level scalars; the bulk is `check`, `config_before`/`config_after` base64 blobs.

New command `rust/mishe-release-records` (contract next to it) streams each record
through serde_json, decodes only those six keys and discards every other value
unallocated while still validating the document. On the live ledger: exact golden
differential against Python `json.loads` over all 1,482 records, 0 mismatches; the
protected set the caller computes is identical (97 names). Paired A/B, three runs over
the live directory: Python reader 1.184/1.170/1.157 s, Rust 0.223/0.214/0.221 s
(5.3x). `disk_budget._pending_review_release_names` now invokes the binary through
`release_records.py` (fail-closed resolver, sha256-pinned site install; no Python
fallback). Build/install wired in `tools/install-rust-binaries.sh` and CI;
`tests/test_rust_release_records.py` (4 tests) plus `test_disk_budget.py` pass
(27 passed); `tools/check_parsing.py` PASS with the adapter registered.

Bounds: strict RFC 8259 rejects NaN/Infinity and nesting past 128 levels that
Python accepted; both turn a record into a visible unreadable ledger, never an
absent hold.

### 10.283 The work-poll rearm scan and work-metrics recovery read use the Rust ledger reader (2026-12-22)

Both remaining ledger scans now call `release_records.records` instead of
`json.loads` on every `work/releases/*.json`.
`release_promotion._rearm_scan` takes each record's non-blob fields from the
binary for the initial candidate gate; a row the binary marks `unreadable`/
`invalid`/`not-object` is skipped exactly like a malformed Python read, and the
write path under the delivery lock still re-reads the full record with
`read_json` so the skipped blobs survive a rewrite. `work_metrics.report`
turns any error row into the same `ValueError` a malformed read raised, so the
outer catch still records `fault/recovery coverage unreadable` and leaves
`reverts_rework` None; none of the fields it aggregates are among the skipped
blobs. A missing or failing binary propagates `ReleaseRecordsUnknown` (visible
failure), with no quiet Python fallback.

Live smoke on the 1,488-record ledger (2026-12-22, CPU-s, same process):
binary reader 0.239 vs Python 1.183 (4.9x), 0 error rows, and the rearm
candidate set is identical (395 records `review_pending` with an identity).
`tests/test_rust_release_records.py`, `tests/test_work_metrics.py` and
`tests/test_release_promotion.py` pass (222 passed); `tools/check_parsing.py`
PASS. The systemd-capturing test fakes now delegate non-systemd argv to the
real `subprocess.run` so the binary call is not swallowed.
### 10.284 633ba51f4 delivered and observed; the scan's largest CPU seam is the snapshot's Python parse (2026-12-22)

**Delivery observed.** Release record
`work/releases/633ba51f4...-1797904816546283576.json` is `phase: delivered`,
`activated: true`, `observed: true`, `delivered_at` 02:17:29Z, previous pin
`af9ed94ce`. `runtime/current` points at `releases/633ba51f4...`; the
`pin_observation` run exited 0 and its `consumer_invocation` is
`mishe-arm.service` `result: success`. A fresh `rust-measurement` row at
02:19Z checked 9 binaries with no drift or breakage. The fresh review is still
`review_pending: true`: `wall_review` failed on the codex weekly limit and the
retry is scheduled (independent review is asynchronous and does not hold
delivery).

**Stage profile on the delivered pin** (02:29Z, one capped `discovery.sample`,
`MemoryMax=2G MemoryHigh=1500M CPUQuota=100% nice -n 10`, host memory PSI 0.00,
~20 GB available; 75 observations, 19.83 s wall, 8.67 parent CPU-s):

- snapshot 3.59 parent CPU-s (6.72 s wall)
- evidence:hash 1.39 CPU-s; evidence:census 0.61
- tape-readings finalizers ~0.66; seed-settle-result-mix 0.47
- local-readings 0.41; session-readings 0.41; import-roots 0.39;
  release-retention 0.36; host-readings 0.11 CPU / 2.43 wall (probes wait)
- repo-readings 0.00 CPU / 1.37 wall; coord-readings 0.01 CPU / 0.83 wall

**The snapshot split.** Two warm capped runs of `_scan_tape_readings` on the
same tape (300.7 MB): parent Python 3.51/3.38 CPU-s against the
`mishe-snapshot` child 2.65/2.28 CPU-s (child peak RSS 109 MB). With the
finalizers at ~1.04 CPU-s (10.281), the per-entry Python protocol parse in
`feed.py::_snapshot_stream` is ~2.4 CPU-s — the single largest Python cost in
the scan and still above the ~1 CPU-s bar.

**Refuted candidate: seed-settle-result-mix.** It took 15-23 s *wall* in the
retained slow traces (`readings-scan-trace-*`), but a warm probe on the live
home (9,968 `wakes/*.yield.json`, 1.5 MB) is 0.49-0.69 CPU-s; the wall is I/O
wait under host pressure like the other slow stages, not a CPU seam.

**Next seam.** Move the scan's per-entry parse/projection out of the Python
loop (either the `_snapshot_stream` protocol decode or the three reading folds
that consume each entry), keeping 10.273's golden contract: identical
316k-entry digest and byte-identical outputs of the three readings on the same
home, paired, bar 2% of `snapshot_s`.

### 10.285 The scan profile splits: snapshot parse ~2.2 CPU-s, folds ~1.9; lifecycle guard refuted (2026-12-22)

Profile of `discovery._scan_tape_readings` on the live pin `3f3498dfd`
(`.mishe-tauftauf/artifacts/rust-plan-20261107/` scratch under
`/var/tmp/rp-scan-prof-20261222/`), one capped scope per run
(`MemoryHigh=1500M MemoryMax=2G CPUQuota=100% nice -n 10`, host memory PSI
0.01, 20 GB available), tape 316,855 entries. Plain warm run: 8.91 s wall,
parent 4.28 CPU-s, `mishe-snapshot` child 3.80 CPU-s, 413 MB peak RSS. A
cProfile run (parent 7.92 s profiled vs 4.28 plain) splits the parent CPU,
scaling each share to the plain total:

- `_snapshot_stream` loop (body `read` 2.30 prof, self 2.07, utf-8 decode,
  `split`, `FeedEntry`): ~2.2 CPU-s (50%).
- `classify_outcomes` (~0.6): 198,803 reference-bearing entries decode a
  timestamp and discard, 7,190 outcome envelopes, 1 incomplete.
- `_disposition_observe` (~0.49): 316,855 timestamp parses + three regex
  searches.
- `_recurrence_observe` / `decode_lifecycle` (~0.46): 234,574 `source=seed`
  entries, 206,053 `_decode` cache misses, each `splitlines()` + fullmatch.
- `_add_named` (~0.30): record-marker scan of every body.

Candidate refuted: a cheap `_RESERVED.match(body)` guard before
`splitlines()` in `chat_protocol._decode`. Over 51,971 live bodies its CPU
was 0.043/0.067 s guarded vs 0.057/0.058 s unguarded — ~0.085 CPU-s across
the tape, below the noise and the bar. Reverted, no commit.

Next Rust slice, specified from this split: one Rust projection pass over the
snapshot entries that emits (1) the named record digests,
(2) seed wake-history events (role, observation, timestamp),
(3) disposition matches (`ref_time`, windowed `all_dms`, windowed wall-outcome
entries — or the seq/role tokens the reading needs instead of whole bodies),
and (4) keeps bodies only for entries whose facts need body-level
classification (reserved, or unresolved/wall-outcome kind). Python's scan then
reads structured facts instead of decoding 316k bodies. Golden differential
contract: identical 316,855-entry digest; equal `classify_outcomes` events
(7,190) and incomplete (1); equal `named_records` set (174,465), wake history,
disposition state, and byte-identical three readings outputs (modulo
`read_at`/`measured_at` stamps and clock-edge minute); paired on the same
tape, bar 2% of `snapshot_s` with parent CPU below half.

Implemented later the same day in `4a5f51ce9` and measured against the
pre-projection scan in 10.286 (28% less parent CPU, same readings).

### 10.286 The projected scan fold is live and 28% cheaper in parent CPU (2026-12-22)

10.285's specified slice is already implemented: `4a5f51ce9` (07:46Z) folds the
scan through `mishe-snapshot --project` (`feed.iter_projection`,
`discovery._scan_tape_readings`), and it is in the pin
`5ca549494` (`runtime/current/src`) as well as HEAD. What 10.285 lacked was the
measured A/B of the delivered path against the pre-projection scan, which this
entry records.

Harness `/var/tmp/rp-ab-scan-20261222.py`: one `_scan_tape_readings(site)` per
process, `RUSAGE_SELF`/`RUSAGE_CHILDREN` CPU, in a capped scope
(`MemoryMax=2G MemoryHigh=1500M CPUQuota=200%`, nice 10) against the live home.
OLD is the parent of `4a5f51ce9` unpacked from git (`git archive`), NEW is the
checkout `src`; three alternating pairs (NEW, OLD, NEW, OLD, NEW, OLD), warm
after the first:

- parent CPU: NEW 2.618/2.533/2.434 (median 2.533), OLD 3.489/3.532/3.568
  (median 3.532) -> 28% less parent CPU.
- wall: NEW 4.09/2.95/2.81, OLD 3.72/3.80/3.85; the child (`mishe-snapshot`)
  is 2.39-2.53 CPU-s in every run, so the wall is dominated by it and by
  host IO pressure, not by the fold.

Golden differential: on all runs `named_records` 174,468, `classify_outcomes`
events 7,193 and incomplete 1, wake history identical per role, 27 windowed
DMs, and `unavailable` None. `outcome_entries` read 2,2,2,2,2,1: that is the
six-hour window edge (the last OLD run crossed it), not a fold difference, and
it also puts the entry count under the wall-outcome minute.

Limits: the NEW leg uses the installed `mishe-snapshot` (install record certifies
clean `2d908416b`), so a later crate change needs a rebuild before re-measuring;
the tape grows between runs, and the DMs/outcomes are window-dependent.

### 10.287 The 28% parent-CPU claim for the projected fold did not reproduce; the seam is the P-line parse (2026-12-22)

Re-measured 10.286's A/B with the same harness (`/var/tmp/rp-ab-scan-20261222.py`)
and scope (`MemoryMax=2G MemoryHigh=1500M CPUQuota=200%`, nice 10), but with the
true pre-projection parent: the first run used `git archive 4a5f51ce9` itself,
which already contains the projection, so both legs were NEW. The correct OLD is
`4a5f51ce9^` = `9201db56e` (`iter_projection` absent from its discovery.py and
feed.py).

Three alternating pairs (NEW, OLD, NEW, OLD, NEW, OLD), live home:

- parent CPU: NEW 2.155/2.270/2.330 (median 2.270), OLD 2.463/2.261/2.433
  (median 2.433) -> ~7% less, inside the spread; 10.286's 2.533 vs 3.532 (28%)
  did not reproduce on today's tape.
- child (`mishe-snapshot`) CPU: 2.10-2.23 NEW vs 2.19-2.40 OLD; wall 2.60-2.70
  both. The child dominates the scan.
- readings equal on every run: named 174,468, events 7,193, incomplete 1,
  identical wake history per role, 23 windowed DMs, `unavailable` None.

The projection is still live and correct; what is refuted is its size, not it.
cProfile of the NEW leg (5.17 s inflated): `_snapshot_projection_stream`
1.320 s self over 316,961 P lines, `projected_entries` 0.373 s self over
198,808 classifier entries, `observe` 0.297 s, `classify_outcomes` 0.244 s self.
The P-line parse is the largest single seam; the classifier forwards 198,807 of
316,960 entries (191,613 reference-bearing, 7,194 reserved), so "only the rest
need an entry" is most of the tape.

Conclusion: don't wire the classifier through the projection only. Either make
the projection line cheaper (fewer fields / binary-free parse), or have the Rust
pass do the fold itself and hand Python aggregates. The fold-in-Rust option
needs `facts.single_line` and the window-relative timestamp to decide which
bodies the classifier needs, plus the DM window start. UNKNOWN: whether the
real 10.286 effect was tape/window variance; a paired re-run on a quieter host
would settle it.

### 10.288 The P-line loop is already tight; named cannot become a count without moving the fold (2026-12-23)

10.287 named the P-line parse as the largest seam. A first bounded check before
touching it, on the live projection captured from the installed
`mishe-snapshot` (`read chat.log --project`, 302,841,593 B tape, rc 0 in a
capped scope): 85 MB, 317,119 P lines, 7,202 entries with a kept body
(harness and artifact
`SITE_HOME/artifacts/rust-plan-20261107/pline-bench-20261223.py`, findings in
`pline-parse-20261223.md`).

Replaying the `feed._snapshot_projection_stream` loop body over that stream
offline (`io.BytesIO`, parent CPU-s, alternating runs):

- the current formulation: 0.581 / 0.621 / 0.669
- an unpack-all-fields variant that assigns every field at once: 0.871 / 0.778 / 0.830

So restructuring the loop is refuted: it is already the tight form. The
cProfile split (inflated 1.449 s) is loop self 0.923, `bytes.decode` 1,520,041
calls 0.208, `bytes.split` 515,933 calls 0.143, `translate` 198,814 calls 0.057.

The obvious contract win, folding `named` to a count, is not available on its
own: `named_records` is a set the reading accumulates across the whole tape
(`named_records.update(entry.named)`), so the digests must still cross the
boundary per entry unless the set fold itself moves into the Rust pass. That
leaves 10.287's second option as the real next slice: the Rust pass keeps the
fold state (named set, wake history per role, windowed DMs, record times,
outcome entries) and hands Python aggregates, with the DM window start and the
tracked roles passed in, while the classifier still receives the 7,202 kept
bodies. Its golden contract stays 10.273's (identical readings byte for byte
modulo stamps), and it is a bigger change than this wake's remaining time, so
it is recorded, not started. UNKNOWN: whether the fold's Rust share falls below
the 2% bar of `snapshot_s`; the A/B above is the only measurement yet.

### 10.289 The observe's decode and lazy variant are both under the bar; the fold count is the evidence (2026-12-23)

10.288 left the fold-in-Rust slice unmeasured. Its cheapest half was measured
first: the observe loop
(`discovery._scan_tape_readings.observe`, `discovery.py:8093`) builds a
`datetime` for every entry and compares datetimes against `window_start`, and
`project.rs` already has an unused `stamp()` (fixed-width
`YYYYMMDDhhmmssffffff`, tested) that would let the same window test run as a
byte compare.

Offline replay of the loop body over the captured projection (81 MB, 317,119
entries; harness `SITE_HOME/artifacts/rust-plan-20261107/observe-split-20261223.py`),
parent CPU-s, alternating runs:

- `datetime.fromisoformat` + datetime compare: 1.151 / 1.213 / 1.206
- the same loop comparing the padded stamp as bytes: 0.525 / 0.573 / 0.650

The decode alone is 0.359 / 0.376 / 0.418 of the first figure. Most of that is
the harness, not the decode, and a later measurement corrects it: an isolated
`fromisoformat` + compare loop costs 0.09-0.10 CPU-s per 317,119 stamps, and
634,238 `time.process_time()` calls cost 0.465 CPU-s, so the in-loop clock
dominates both loops and the stamp loop spends less of it because it does less
between the two calls. Same fold without the clock, alternating: datetime
0.507 / 0.521, stamp 0.465 / 0.480 -> the stamp is ~0.04-0.06 CPU-s (8-11%)
cheaper on this tape. Counting what actually needs a datetime shows the
structural waste: of 317,119 entries only 13,651 need one,
13,647 of them wake headers (for `wake_history`), plus 1 record first cited
inside the 6 h window, 2 DMs and 1 outcome; the window itself holds 15
entries. `ref_time` sees 198,814 citations of 174,476 distinct digests and
keeps the first, and every one of those datetimes but one is then dropped at
`discovery.py:5397` (`ots < window_start`).

Differential: byte-stamp and datetime window decisions agree on all 317,119
entries, and the pad rule `(frac + "000000")[:6]` matches
`datetime.strftime("%Y%m%d%H%M%S%f")` on 21 shapes (0-6 fraction digits). A
plain `translate` is not a valid stamp: at equal value it disagrees with `>=`
(`entry ...19.5` vs `window_start ...19.500000`: plain says False, the datetime
says True; it agrees on order over all 49 fraction-length pairs, and all
317,119 live stamps carry 6 digits, so the tape hides this). The framer accepts
0-6 digits, so the pad rule is required, not cosmetic.

The 52% above is therefore a harness artifact, not a seam. The lazy variant
(decode only the 13,651 needed entries) is also refuted in Python: same fold,
alternating, eager 0.635 / 0.618 / 0.604 vs lazy 0.752 / 0.712 / 0.718, because
the extra branch and the stamp-to-datetime reconstruction cost more than the
decodes saved. Its first differential showed a `ref_time` mismatch that was a
naive-vs-aware datetime in the harness, not a fold difference; with the
reconstruction aware, all five readings are equal.

Conclusion: no slice here. The window test as a byte stamp is worth 8-11% of
this fold (~0.05 CPU-s) and the lazy decode is negative, both far under the 2%
bar of `snapshot_s`. What the count does support is 10.287's second option in
Rust rather than Python: `ref_time` needs a datetime only for a digest whose
first citation is inside the window (1 of 174,476 here), and that first-citation
fold is exactly what a Rust pass keeping the fold state would do without
decoding. Whether that clears the bar is UNKNOWN until a paired run on the
delivered pin. Golden contract stays 10.273's (identical readings byte for byte
modulo stamps).

### 10.290 The scan's per-entry split, clock-free: parse 0.29 and observe 0.30 of ~0.90 CPU-s (2026-12-23)

10.289 measured the observe's window test in isolation. This measures every
per-entry Python stage of `_scan_tape_readings` on the same captured projection
(`mishe-snapshot read chat.log --project`, 81 MB, 317,119 P lines, 7,202 kept
bodies), whole pass per stage, no in-loop clock. Because every stage replays the
same line generator, a `base` stage that only consumes it (split, body skip) is
timed too at 0.227 CPU-s, and each figure below is the stage's delta over base
(median of three runs; harnesses `/var/tmp/rp-seam-delta-20261223.py`,
`/var/tmp/rp-parse-split-20261223.py`, `/var/tmp/rp-observe-sub-20261223.py`):

- projection-line parse (`_snapshot_projection_stream` body: int fields,
  timestamp/source decode, digest validation, kind, named list, wake/ref/outcome):
  0.292.
- observe fold (`_disposition_observe`'s fields plus the recurrence wake): 0.295,
  of which the named set fold is 0.136 (174,476 distinct digests), the
  first-citation `ref_time` dict 0.048, `fromisoformat` plus the window test
  0.024, and the DM/outcome appends the rest. The byte-stamp window test is not
  cheaper here (0.271 vs 0.315 absolute, i.e. ~0.044 over base vs ~0.088): with
  no clock to dominate both loops, the stamp loop still saves about half the
  window cost, matching 10.289's 8-11% of the fold rather than the 52%.
- recurrence forward (234,574 seed entries through the wake regex): 0.040.
- classifier forward (198,815 entries with a reserved header or reference lines
  handed on as `FeedEntry`): 0.034.

The field-group split of the parse (`rp-parse-split-20261223.py`, nested
variants): base split plus int/flag fields 0.209, seq/offset/flags +0.092,
timestamp/source +0.048, digest validation + kind +0.140, named +0.028,
wake/dm/ref/outcome +0.033.

So the fold-in-Rust slice (10.287's second option, recorded in 10.288) has a
measured Python half of ~0.6 CPU-s per scan in the parse and the observe fold,
which is above the 2% bar of `snapshot_s` (~5.1 s) in principle. This is an
offline replay of a captured stream, not the delivered pin: the bar is a
paired A/B of the actual Rust fold against the current scan, and that stays
UNKNOWN until built. Golden contract unchanged (10.273).

Golden differential of the proposed fold, offline on the same capture
(`/var/tmp/rp-fold-golden-20261223.py`): a Python simulation of the Rust fold
compared against the current `observe` + `_disposition_observe` run: `named`
(174,476), `wake_history` per role, windowed `all_dms`, `outcome_entries` and the
fault all equal, and `ref_time` differs only by size (174,476 simulated vs 7,201
current) with no key whose time differs. That difference is a real contract
question, not a fold bug: the current fold matches `RECORD_REF_RE` over the
body text, and the projection keeps a body only where classification needs it,
so it sees 7,201 citations. The P line's ref-digest field sees all 174,476
(`rp-ref-diff-20261223.py`: 167,275 field-only, 0 text-only, 0 time mismatches
on the shared 7,201), and every field-only digest is first cited before the
window start, so the consumer's `ots < window_start` skip drops all of them and
the reading is unchanged (0 of them are in the window). So the Rust slice must
either fold `ref_time` from the field and rely on that skip, or keep the
body-text match; the golden contract for byte-identical readings is satisfied
either way, and the field version is the cheaper one (0.048 CPU-s of dict
inserts already measured, versus reading 7,202 bodies).

### 10.291 The fold prototyped in Rust is differential-equal; its marginal cost is +0.3 CPU-s (2026-12-23)

10.290 named the fold-in-Rust slice and its Python half. This builds it out of
tree and proves the contract before any production wiring.

`fold.rs` in `mishe-snapshot` (not committed: it was reverted out of
`main.rs` and parked at
`SITE_HOME/artifacts/rust-plan-20261107/rp-fold-20261223.rs`) folds each entry
while the projection is written: the named set, first-citation `ref_time` from
the P line's ref-digest field, per-role wake history, windowed DMs and
wall-outcome entries, the omitted-outcome-body fault, the entry count and the
tape start. It emits `N`/`R`/`W`/`D`/`O`/`X`/`S` lines with timestamps verbatim,
so Python still builds the same datetimes. The window test is
`project::stamp()` against a padded window stamp (10.289's pad rule). Ten crate
unit tests pass; it builds in a capped scope (`MemoryMax=3G`, 2 jobs).

Differential on a frozen copy of the live tape (317,188 entries; harness
`/var/tmp/rp-fold-check-20261223.py`, both sides over the same bytes): entry
count, tape start `2026-10-10T15:51:56.625536Z`, named 174,478, wake history for
all ten active roles, 20 windowed DMs, 2 wall-outcome entries, `ref_time`
174,478 keys with identical first-citation times, and the fault state all equal
to the scan's own observe body. This also corrects 10.290's ref_time sizes: its
older capture kept bodies for fewer entries, and on the frozen tape the Python
observe reads 174,478 references too (it reads the ref-digest field, not the
body text - only `_disposition_observe`'s whole-entry path does the regex).

Measured cost: the fold binary alone is 2.687 child CPU-s and 109 MB peak RSS on
the live tape; the projection-only child is ~2.4 CPU-s, so the fold's marginal
cost is the body parse it already did for `named`/`wake`/DM/ref/outcome (~+0.3
CPU-s) against ~0.6 CPU-s of Python folding removed. The bar is a paired A/B of
the whole scan at 2% of `snapshot_s`; that A/B is UNKNOWN until the wiring exists.

### 10.292 The fold wired into `--fold`: same projection bytes, aggregates equal to Python's (2026-12-23)

10.291's prototype is now the `--fold` flag of `mishe-snapshot read` (commit
`6ec0801c7`), folding in the same pass that writes the `P` lines through the
shared `project::write_projected`, so the body is parsed once. The aggregates
(`N`/`R`/`W`/`D`/`O`/`X`/`S`) go to stderr only after a clean pass; the window
test is `project::stamp` against a padded window stamp.

Checked on the same frozen tape copy (317,188 entries): stdout is
byte-identical to `--project` (`cmp`, 522,596 lines), and the aggregates equal
the Python observe fold under the same window - seen, tape start
`2026-10-10T15:51:56.625536Z`, named 174,478, wake history for every tracked
role, 10 windowed DMs, 1 outcome entry, the 174,478 first-citation times equal
and every field-only digest first cited before the window, and no fault.
Harness `/var/tmp/rp-fold-check-wired-20261223.py`.

Cost on that tape (three runs each, child CPU-s and peak RSS): `--project`
1.82 / 48 MB, `--fold` 2.20 / 109 MB - the marginal +0.38 CPU-s is the fold and
the +61 MB is the aggregate buffers (the named set and 174k ref times). The
Python half it can retire is ~0.6 CPU-s (10.290), so the arithmetic is in
favour, but the bar is the paired scan A/B at 2% of `snapshot_s` and that is
UNKNOWN until `_scan_tape_readings` consumes the aggregates.

### 10.293 The wiring seam: the consumer drops pre-window references, so `R` need not cross whole (2026-12-23)

10.292 left the wiring of `_scan_tape_readings` as the next step. Reading the
two consumers before editing fixes the shape of the seam and shows the committed
`--fold` contract can be narrowed before it is wired:

- `_coord_dm_disposition_age` skips every `ref_time` entry first cited before
  the window start (`discovery.py:5438-5446`, `if ots < window_start: continue`,
  because no DM in the window can be credited by an earlier citation). On the
  live tape (10.291/10.292) 174,478 first citations are folded and 10.290 found
  1 inside the window. The full `R` stream is ~17 MB of stderr that Python would
  parse and turn back into datetimes only to discard; emitting `R` for in-window
  first citations only leaves the reading byte-identical and shrinks the
  aggregate stream to a handful of lines. `N` (named records) is still read
  whole by the census, and `W`/`D`/`O`/`X`/`S` stay as committed.
- `outcome_events.classify_outcomes` only reads `FeedEntry` for entries with
  `facts.reserved` or `facts.reference_lines > 0` (198,815 of 317,119), and
  `FeedEntry` carries sequence, timestamp, source, body and facts - not
  `named`, `wake`, `dm_target`, `ref_digest` or `outcome_role`
  (`feed.py:178`, `outcome_events.py:113-135`). In `--fold` mode the P-line
  parser can decode fields 1-11 plus whether a body follows and skip fields
  12-15, while `observe()` in `discovery.py:8093` is deleted rather than
  duplicated.

So the slice is two changes: narrow `fold.rs`'s `R` output to in-window first
citations and re-verify aggregate equality on the frozen tape, then add a
`--fold` branch to `_spawn_snapshot`/`_snapshot_projection_stream` that exposes
the parsed stderr block and have `_scan_tape_readings` consume it. The paired
scan A/B at 2% of `snapshot_s` stays UNKNOWN until both are wired; the
arithmetic now excludes ~17 MB of aggregate traffic Python no longer parses.

### 10.294 `R` narrowed to in-window citations, the binary reinstalled from HEAD, and rust-measurement GREEN again (2026-12-23)

10.293's first change is committed (`411228101`): `fold.rs` keeps the dedup set
over every record digest but emits `R` only when the first citation is at or
after the window start, and the contract (`rust/mishe-snapshot/CONTRACT.md`)
says so. A unit test covers it (`ref_time_emits_only_in_window_first_citations`,
12 tests pass).

The `rust-measurement` signal was RED this wake, and the reason was real, not a
broken record: the installed `mishe-snapshot` was built from `2d908416` (install
record in `SITE/bin/mishe-snapshot.install.json`), which predates the `--fold`
commit `6ec0801c7`, so `checks/rust-measurement.py`'s source comparison against
the release commit correctly reported drift. Rebuilt the crate from HEAD
(`cargo build --release --locked -j 2`, nice 19, target under
`SITE/cache/cargo-target`, 19 GB available and memory pressure 0.00 before the
build) and reinstalled the binary with a fresh install record
(sha256 `1c4df134`, source `411228101`, `source_dirty: false`). The check then
printed GREEN: senses 1.835 CPU-s / 76 MB, genome 1.178 CPU-s / 67 MB, both
views equal to the live one, 9 binaries checked, no drift.

Frozen-tape differential on the rebuilt binary (`/var/tmp/rp-fold-diff-20261223`,
317,188 entries, the window the run started with): stdout byte-identical to
`--project`; `N`/`W`/`D`/`O`/`X`/`S` equal to the Python fold, and the `R` set
equals exactly the Python first citations inside the window (0 lines here,
because this copy's in-window citation set is empty; aggregate stderr 11.85 MB
instead of 28.43 MB). Harness `/var/tmp/rp-fold-check-narrow-20261223.py`.

Still open: `_scan_tape_readings` does not consume the aggregates yet, so the
paired scan A/B at 2% of `snapshot_s` is still UNKNOWN.

### 10.295 `_scan_tape_readings` consumes the fold's aggregates: one window, golden-equal on the frozen tape (2026-12-23)

10.293's second change is wired. `mishe-snapshot read` takes `--window-start
ISO` and `--roles a,b` with `--fold`, so the child folds the scan's own window
and role set rather than re-deriving them after the spawn (the scan takes
`now` and `loop_stall_roles` before it starts the child, and a re-derivation
could differ by the spawn's duration or a role's charter edit). `feed.
_spawn_snapshot` passes `fold=(window_start, roles)`, `_snapshot_projection
_stream` parses the stderr block (`feed.parse_fold_aggregates`, contract
shapes only, `TapeUnknown` on a short or malformed block) into a caller dict,
and `_scan_tape_readings` deletes its `observe()` closure and rebuilds the
readings from the aggregates: named set, tape start, wake history, in-window
first citations, window DMs and outcome entries. A missing aggregate field is
a failed shared read (`None`), so each reading falls back to its own read
exactly as before.

Evidence. Crate tests 12 pass; `tests/test_discovery_shared_snapshot.py` and
`tests/test_scan_stage_trace.py` pass against the new binary (the counting
wrapper now forwards `fold`). Frozen-tape differential (`/var/tmp/
rp-fold-diff-20261223`, 317,188 entries, window `2026-12-23T07:58:24Z`, the 16
seated roles): stdout byte-identical to the existing `--project` output, and
all nine aggregate checks equal the Python observe fold - seen, tape start,
named (174,478), wake history, `R` keys and times, 7 window DMs, 0 outcome
entries, no fault. Harness `/var/tmp/rp-fold-check-wired4-20261223.py`.

Still open: the capped paired scan A/B at 2% of `snapshot_s` (the keep/retire
decision), and the install of the new binary through the ordinary path.

### 10.296 The wired fold's paired A/B: the Python parent loses 0.21 CPU-s and the Rust child gains 0.2, so the scan total is flat (2026-12-23)

10.295 wired `_scan_tape_readings` to the `--fold` aggregates and left the
keep/retire A/B open. This measures it: the pre-wiring source is a `git archive`
of `411228101` (the commit before `5b148fece`) unpacked at
`/var/tmp/rp-old-src-20261223`, the new side is the checkout's `src`, and both
run the same harness (`/var/tmp/rp-ab-scan-20261222.py`, one call to
`discovery._scan_tape_readings` on the live site, parent and child CPU-s from
`getrusage`), alternating old/new, nice 10, host quiet before starting.

Ten paired rounds (parent CPU-s, child CPU-s):

- old: 2.247/2.326, 2.042/1.835, 2.074/1.866, 2.129/1.907, 2.114/1.971,
  2.141/1.925, 2.032/1.834, 2.088/1.863, 2.195/1.905, 2.110/1.859 - means
  2.12 parent, 1.93 child.
- new: 1.943/2.172, 1.848/2.103, 1.951/2.118, 1.915/2.118, 1.887/2.129,
  1.907/2.179, 1.905/2.153, 1.870/2.079, 1.885/2.104, 1.931/2.149 - means
  1.90 parent, 2.13 child.

Every pair has the same readings (named 174,481, 7,206 events, 1 incomplete, the
same wake history, 32 DMs, 3 outcome entries), so this is a cost question only.
The parent saving is real and consistent (-0.22, about -10%), but the child
grows by +0.20: the Rust fold pays for what Python stopped doing, and the scan's
total CPU (parent + child) is 4.05 old versus 4.03 new - inside the noise of
these ten rounds. Wall time is equally flat (medians about 2.39 s both sides).
The `snapshot_s` bar (2% of the recent median 6.28 s, i.e. 0.126 CPU-s) is not
cleared by a total that does not move.

So the keep decision is not supported by this measurement, whatever the
arithmetic of 10.292 predicted: moving the fold into the projection pass saves
parent work but adds the same work to the Rust child. Next: either a scan A/B
that isolates the snapshot stage's own timing (the trace's per-stage seconds,
not the whole call) to see whether the parent saving lands inside
`snapshot_s`, or revert `5b148fece` and keep `--fold` only if another consumer
needs it. UNKNOWN until that is measured; the binary and wiring stay as they are
until then, and rust-measurement is GREEN on them.

### 10.297 The paired A/B with the per-entry path hoisted on both sides: the fold's trade is 1:1 (2026-12-23)

10.296 left the keep/retire decision UNKNOWN on a flat total. A profile of the
scan (`python3 -m cProfile` on the harness, live site) showed the parent's own
time in `_snapshot_projection_stream` (1.47 s of 4.6 s parent CPU over 317,282
calls) and `Path(home)` built 198,820 times inside the yield.

Hoisting it (`entry_home = Path(home)` before the generator, commit
`6111f20a7`) was measured first against the checkout: six alternating paired
scans, parent CPU mean 2.292 -> 2.097, every pair lower; readings unchanged.

The fold decision was then re-measured with the hoist applied to both sides
(the old side is `/var/tmp/rp-old-src-20261223`, the pre-wiring `411228101`
archive, patched the same way; the new side is the checkout), eight alternating
rounds, identical readings every round (named 174,481, 7,206 events, 1
incomplete):

- old: parent 1.93, 1.87, 1.94, 2.12, 1.98, 1.97, 1.93, 1.91 - mean 1.958;
  child 2.07, 1.82, 1.93, 1.99, 1.95, 1.93, 1.94, 1.95 - mean 1.946.
- new: parent 1.74, 1.75, 1.73, 1.89, 1.80, 1.72, 1.71, 1.72 - mean 1.757;
  child 2.15, 2.10, 2.13, 2.29, 2.23, 2.09, 2.09, 2.15 - mean 2.153.

Parent -0.20, child +0.21, total 3.904 vs 3.910, wall flat. The parent saving
is real and consistent, but the fold does the same work in the child: the trade
is 1:1, so the `snapshot_s` bar (2% of 6.28 s, 0.126 CPU-s) is not cleared by a
total that does not move. This confirms 10.296 on a second, cleaner pair and
does not support keeping the wiring on performance grounds.

### 10.298 The wiring retired: `5b148fece` reverted, the Rust `--fold` left with no consumer (2026-12-23)

10.296 and 10.297 agree that the wired fold trades parent CPU for the same
child CPU, a 1:1 exchange that clears no `snapshot_s` bar. This wake reverted
`5b148fece` (the scan consuming the aggregates): `_scan_tape_readings` gets its
`observe()` fold back and no longer passes `fold`/`aggregates`, so the
`Path(home)` hoist in `6111f20a7` is kept, the stderr drain from `cf5965404`
stays (it is only used with a fold), and the plan keeps 10.295-10.297 as the
record of what was measured.

`mishe-snapshot read --fold` still exists in the Rust binary and its
CONTRACT.md section, but nothing in the Python tree passes it now: it is an
unconsumed capability, kept only because the binary's own contract documents
it. A later slice either finds it a consumer or removes it from the crate.

The fold-only tests went with the wiring (`test_projection_fold_drains_stderr
_larger_than_a_pipe_buffer`); `test_shared_readings_fold_a_dm_inside_the_window`
stays because it exercises the restored Python observe fold's `D`-line path
through the scan's readings. Suites: `tests/test_discovery_shared_snapshot.py`
and `tests/test_scan_stage_trace.py` pass against HEAD source, and the crate
`cargo check` passes.

### 10.299 The unconsumed `--fold` removed from the crate (2026-12-23)

10.298 left `mishe-snapshot read --fold` in the binary with no Python caller and
no measured bar cleared. Nothing else in the tree referenced `--fold`, `fold.rs`
or `parse_fold_aggregates`, so the capability is retired rather than accumulated:
`fold.rs` and its unit tests are deleted, `main.rs` no longer parses `--fold` or
constructs a `Fold`, `project::write_projected` and `project::stamp` (fold-only)
are removed, and `CONTRACT.md` drops the flag and its Fold section. `--project`
is unchanged: `project::write` now computes the projection inline.

Checks: crate `cargo test` 7 pass (the 5 fold tests went with `fold.rs`), a
debug `mishe-snapshot read x --home /nonexistent --fold` exits 1 with the usage
line. No Python changed. The installed binary still carries the old `--fold`
(no caller passes it); when the release pin includes this commit the
rust-measurement source comparison will flag it until the binary is rebuilt and
reinstalled from the new source, the same action 10.294 took.

### 10.300 The installed `mishe-snapshot` is rebuilt from HEAD; `--project` and `E` output are byte-identical (2026-12-23)

10.299 left the installed binary carrying the retired `--fold`. Before
changing it, the drift was computed the way `checks/rust-measurement.py` does:
the install record named source `3be08cabf`, which is an ancestor of the
release pin `dbfcfe63c`, and the pin does not contain `4cd7dee16` (19:19Z,
after the pin's 18:56Z), so the release source has no `--fold` removal either
and the drift paths (`rust/mishe-snapshot/src/**`, manifests) are clean between
the install source and the pin. The signal was GREEN (`rust-measurement.json`
state OK, `binaries 9 checked`) for that reason, but the binary would have gone
RED once a pin included `4cd7dee16`, as 10.299 predicted.

Bounded action taken now, before the RED: a capped release build from HEAD
(`cargo build --release --locked -j 2`, `nice -n 19`, `MemoryMax=3G` scope,
target under `SITE/cache/cargo-target`; memory pressure 0.00, 20 GB available
before it started; 37 s), then a differential on a frozen copy of the live tape
(304 MB, `/var/tmp/rp-reinstall-20261223/`) before installing:

- `--project` stdout: old and new binaries both 84,989,056 B, `cmp` identical
  (522,888 lines);
- the default `E` stream: `cmp` identical;
- `read ... --fold`: the new binary exits 1 with the usage line.

Installed to `SITE/bin/mishe-snapshot` (old binary and record kept as
`.prev-20261223T2040Z` / `.install.json.prev-1798058400`; sha256
`0bc9ba21ea05def7ca2314b5e5fff196ce514b4ab4a22b88ae27f1d53dfeaba4`, source
`45fe7bc50`, `source_dirty: false`). Then the check itself was run against
HEAD: GREEN, 9 binaries checked, no drift, no over-trigger, both live views
equal to the rebuilt ones; senses reader 0.258 + children 0.996 CPU-s at 77 MB,
genome 0.205 + 0.995 at 67 MB. `_scan_tape_readings` keeps the same projection
bytes, so the readings are unchanged by this install.

Next: 10.287's second option (fold state in Rust) stays the open slice, its
paired scan A/B UNKNOWN until built; 10.289/10.290 put its Python half at ~0.6
CPU-s of the parse and observe, above the 2% bar in principle.

### 10.301 The read buffer did not move the scan; the P-line parse is the parent's largest seam and is already tight (2026-12-23)

10.300 left 10.287's second option as the open slice and closed the install
question. This wake measured two cheap candidates before starting anything
bigger, and both are refuted or unpromising on the numbers.

Baseline first, capped and paired on the live site (`/var/tmp/rp-ab-scan-20261222.py`,
`MemoryMax=2G CPUQuota=200%`, nice 10): parent 2.33-3.02 CPU-s, child
2.49-3.55, scan total ~5.1-6.5, readings identical every run (named 174,486,
7,211 events, 1 incomplete, 42 DMs, 5 outcomes). The spread is the host's, not
the code's.

cProfile of the parent (`/var/tmp/rp-prof-20261223.py`, 4.6 s inflated) puts
`_snapshot_projection_stream` at 1.36 s self over 317,336 P lines, `readline`
0.31, `observe` 0.30, `projected_entries` 0.27, `classify_outcomes` 0.24 self.
The P-line parse is still the largest single seam, as 10.287 said.

Candidate 1, a larger read buffer for the projection stream
(`bufsize=1<<18` on the `--project` spawn only, journaled, committed never):
offline on a frozen projection (317,324 entries) the loop is 0.32-0.39 parent
CPU-s at the default against 0.33-0.39 at 64 KiB-1 MiB, i.e. no repeatable gain;
paired live scans gave parent 1.96/1.97, 2.06/2.06, 1.97/2.03 - inside the
spread. Reverted uncommitted (`git checkout`); no code changed.

Candidate 2, restructuring the loop itself: 10.288 already measured the
unpack-all-fields variant as slower (0.78-0.87 against 0.58-0.67 offline). A
re-check splits the same frozen capture: iterating the lines alone is 0.02,
`split(b" ")` per line 0.20, the field decodes/ints plus the body reads 0.45
total - so the parse is dominated by per-field work, and a chunked line
iterator prototype was no faster than `for line in handle` (0.19 both) after
fixing the tail carry. Nothing here clears the 2% bar (`snapshot_s` ~6.3 s, so
0.126 CPU-s) with margin.

What would change this: a Rust-side change to the projection (fewer fields or a
compact form) would have to be justified by the consumer, and 10.293 already
narrowed `R`; the classifier still needs `reserved`/`references`/body for
198,826 entries. The fold-state-in-Rust option (10.287/10.288) remains the only
sized slice, and 10.296/10.297 showed the fold's own trade is 1:1, so its value
is the parent's parse+observe (~0.6 CPU-s) only if the Rust side does not pay it
back - the open question the earlier A/B answered "no" for the wired version.
UNKNOWN: whether a Rust aggregate stream smaller than the fold's stderr would
flip that trade; not measured.

### 10.302 A store refresh no longer pays for a payload BLOB it will not write: 24.2 -> 11.7 CPU-s on 174,490 due rows (2026-12-24)

10.301 closed the Python scan seams; the largest measured live consumer cost is
now the Rust child `mishe-role-view` itself (senses 1.65-3.03 CPU-s, 85 MB in
`rust-measurement-history`; genome 0.92 CPU-s with N=0). `--timings` on the
live tape with the installed binary (`d4790799`) splits an all-hit pass as
verify 0.51-0.89 s, fold 0.09-0.13 s, digest 0.016 s, 0.81-0.97 CPU-s total;
the per-N slope from the history is (2.417-1.65)/(9964-3047) ~ 0.11 ms per
full-verification row.

A temp store copy whose hardlinked record files changed `ctime` forced every
one of its 174,490 rows through the miss path (`decisions=24338/174490/118573`,
`due_remaining 0`, `payload_rows` unchanged 174,490, i.e. every row was an
UPDATE). The installed binary took 22.10 user + 2.08 sys = 24.18 CPU-s in
38.06 s wall (verify_ns 37.56 s). Per-record micro-measure of 2,000 real record
files: read 0.016 ms, JSON parse + canonical dump 0.067 ms, zlib level 6
0.103 ms.

The miss path always serialised and zlib-compressed the payload for every
pending row, although `mishe-role-view` opens `Pass::open(home, false, false)`
and never reads `last_payload`, and `Store::insert` ignores the payload
whenever the metadata UPDATE matched (the stored BLOB is left untouched). Only
a `--payloads` reader, or a digest with no `verified` row (INSERT), needs those
bytes.

Change: `Store::has_row` reports metadata presence; `Pass::entry` materialises
the payload only when `payloads` is set or the digest has no metadata row;
`Held.payload` and `InsertRow.payload` are `Option<Vec<u8>>`; `flush` compresses
only materialised payloads; `Store::insert` writes the payload BLOB only when
UPDATE matched 0, and skips the metadata/cache update for a payload-less row
with no existing row (a concurrent delete; the next pass re-verifies it).

Golden differential on a 40-record fixture (30 refreshes + 10 new digests),
old installed binary vs the rebuilt one: decision stdout identical (`cmp`),
metadata rows equal, every `verified_payload` blob sha256 equal, and
`--payloads` stdout byte-identical on both the miss path and the hit path
(280,315 B). On the 174,490-due-row temp store the new binary took 8.40 user +
3.28 sys = 11.68 CPU-s (33.17 s wall, verify_ns 32.68 s), 52% less CPU; the
all-hit pass is unchanged (0.44 + 0.37 = 0.81 CPU-s). Crate tests 13 pass
(including the new `refresh_without_payload_keeps_the_stored_blob_and_never_inserts_an_orphan`),
pytest `test_mishe_records_verify.py`, `test_feed_records.py`,
`test_records_kind_index.py` 48 pass, and `test_feed.py` passes against the new
binaries. The temp fixture lives under `SITE/artifacts/rust-plan-20261107/tmp-store-20261224`
(ignored, not committed).

The change alters store-write code in `rust/mishe-records` (the same store
layout and bytes, verified above); it is committed for the ordinary release
path, with the installed binaries rebuilt from HEAD as 10.300 did. The
`mishe-records` install is component-managed, so its promotion follows the
component ledger; the plan records the installed sha and source next.

Installed from committed `dd5563e11`: `mishe-records` was promoted through the
component ledger (`mishe component promote mishe-records dd5563e11` with the
previous release's check; component verify GREEN, `current` -> `dd5563e1`,
bin sha256 `dc883673...`, previous `fcd41423...`). `mishe-role-view` was rebuilt
from HEAD and installed (`fd07696e...`, source `dd5563e1`); `mishe-snapshot`
was rebuilt and installed too because it path-depends on `mishe-records`
(`77ed22d5...`, source `dd5563e1`); its `--project` stdout on the frozen
291 MB tape is sha256 `5380a090...` for both the old and new binaries
(1.41 vs 1.55 user s). A fresh `checks/rust-measurement.py` run then reported
GREEN, 9 binaries checked, no drift/dirty/broken/unknown, with live readings:
senses reader 0.258 + child 0.873 = 1.13 CPU-s, 81,360 KB, view equal and cache
hit; genome 0.219 + 0.884 = 1.103 CPU-s, 75,284 KB. The reader child cost is
now under 0.9 CPU-s for an all-hit pass; a due-row pass no longer pays for the
payload work of refreshed rows.

### 10.303 The live due-cohort check after the payload fix is still UNKNOWN; pre-fix slope is 0.224 ms/row (2026-12-24)

10.302's payload fix (`dd5563e11`, promoted ~02:1xZ) was confirmed GREEN at
02:45Z, but both post-delivery `rust-measurement` samples so far (02:45:13Z,
03:45:20Z) are all-hit passes: `record_decisions N=0`, `V=198829`. The live
due-cohort saving is therefore UNKNOWN; the temp-store A/B (24.18 -> 11.68
CPU-s on 174,490 due rows, 0.072 ms/row) is the only measured evidence.

Pre-fix live baseline from `rust-measurement-history.jsonl` (60 readings,
2026-12-23T00:15Z through 2026-12-24T01:43Z, before the promotion): 27 `N=0`
readings median child user 0.494 s / system 0.419 s; 20 readings with `N>=1000`
give median slopes per due row user 0.174 ms, system 0.057 ms, child total
0.224 ms (`du/N` 0.14-0.21 ms, `dt/N` 0.20-0.30 ms, largest senses N=11187 at
user 2.234 / sys 0.796 / total 3.030). The payload fix removes serialise+zlib
the temp store priced at 0.079 ms/row user (sys +0.007), so the prediction is
a live slope near 0.14-0.15 ms/row total (user near 0.10), a drop of ~0.07 ms
per due row.

Where it becomes readable: at `N>=3,000` the expected drop is ~0.2 CPU-s and
at `N>=5,000` ~0.35 CPU-s, against an all-hit child spread of ~0.1-0.2 s.
Resolver: the next `rust-measurement` sample with `N>0` (the hourly producer
records the split by exe, so the slope is `(user - 0.494)/(N)` on that row).
Until one lands, the status stays UNKNOWN, not assumed from the fixture.

### 10.304 Live due-cohort sample confirms the payload fix: 0.090 ms/row total vs 0.224 pre-fix (~0.92 CPU-s on N=6836) (2026-12-24)

The 05:46:55Z `rust-measurement` sample is the first post-fix pass with
`N>0`: senses (release `8521fae08`, 9 binaries checked, no drift; installed
`mishe-records` sha256 `dc883673...` is the `dd5563e11` build) read
`V=191994 N=6836 S=118622`, entries 36411, view digest `af872eda11827352`,
with child `mishe-role-view` 0.848 user + 0.669 system = 1.517 CPU-s and peak
81,456 KB. The sample is GREEN; load1 5.14 and io pressure 11.6->14.5 were
elevated, but CPU time is the measured quantity.

Post-fix all-hit baseline across the three earlier post-delivery samples
(02:45:13Z, 03:45:20Z, 04:46:31Z; 6 readings, both roles, `N=0`): median
child user 0.472 s, system 0.433 s, total 0.905 s. Against that baseline the
due-cohort slope is user 0.055 ms/row, system 0.035 ms/row, total 0.090
ms/row, down from the pre-fix 0.224 ms/row of 10.303 (0.134 ms/row saved).
At `N=6836` the pre-fix model predicts 0.905 + 0.224*6.836 = 2.44 CPU-s; the
observed 1.517 CPU-s is 0.92 CPU-s (38%) lower, and the observed slope is
below 10.303's 0.14-0.15 ms/row prediction. RSS is flat (81,456 KB vs
81,208-81,352 KB on senses all-hit), so the saving costs no memory. The
genome reading at this sample had only `N=131` (0.471 user + 0.413 system
= 0.884 CPU-s, within noise) and cannot verify the slope on its own.

Confirmed live: the payload serialise/compress skip saves about 0.13 ms per
due row in the authoritative consumer. Limits: one due-cohort sample; the
due-record mix of this wave may differ from the pre-fix `N>=1000` samples
that set the slope. Next confirmation is the next `rust-measurement` sample
with `N>=1000`; a slope back at >=0.17 ms/row total would reopen this.

### 10.305 Two more live due-cohort samples confirm the payload fix: 0.082 and 0.098 ms/row across N=11156 and N=4743 (2026-12-24)

Two more post-fix `rust-measurement` samples landed with a due cohort and
the same installed binaries (9 checked, no drift, no unknown; installed
`mishe-records` still the `dd5563e11` build):

- 06:47:20Z, release `792e7b3b1` (verdict `unknown` only because the pin
  moved to `d6d02daa8` during sampling; the commits between them are
  checks/duties/docs/tests and touch neither `src/` nor the Rust crates,
  and both folds imported `feed.py` from that release): senses
  `V=187675 N=11156 S=118631`, entries 36414, digest `91554a66482c09a5`,
  child `mishe-role-view` 1.104 user + 0.721 system = 1.825 CPU-s, peak
  81,672 KB. Slope against the 10.304 all-hit baseline (0.472 user +
  0.433 system): user 0.057, system 0.026, total 0.082 ms/row.
- 07:00:32Z, `green`, measured against the shared checkout at `cb7c48938`
  (parent pin `d6d02daa8`; the one commit between them is a docs line in
  this plan): senses `V=194088 N=4743 S=118633`, entries 36413, digest
  `bbf32172afb84e10`, child 0.778 user + 0.593 system = 1.371 CPU-s,
  peak 81,544 KB. Slope: user 0.065, system 0.034, total 0.098 ms/row.

Against the pre-fix 0.224 ms/row model (0.905 + 0.224*N/1000 CPU-s) these
two samples are 1.58 CPU-s (46%, N=11156) and 0.60 CPU-s (30%, N=4743)
lower; the 05:46:55Z sample of 10.304 was 0.92 CPU-s (38%) lower. Three
due waves now land between 0.082 and 0.098 ms/row total (median 0.090),
under the 0.17 ms/row reopen bar and below 10.303's 0.14-0.15 prediction.
Genome's tip counts stay small (N=73 and N=44; child 0.856 and 0.882
CPU-s, within all-hit noise) and still cannot confirm the slope alone.
Senses RSS stays flat (81,544 and 81,672 KB vs 81,208-81,352 all-hit) and
reader CPU is flat (0.243 and 0.253 s vs 0.255 at 05:46), so the
`discovery.py` change carried into `792e7b3b1` (coord `wall_live` sensor)
does not move this measurement.

Limits: the 06:47 sample's verdict is `unknown` by pin-move provenance,
though the code bytes and binaries it measured match the next pin; the
07:00 sample ran ad hoc against the checkout rather than a release pin
(identical `src/` to `d6d02daa8`) and does not refresh
`signals/rust-measurement.*`. The attributable producer last declared
unknown at 06:47:20Z; its last GREEN `.seen` (05:46:47Z) expires 07:51Z
unless the next hourly run (~07:47Z) lands GREEN. Due-record mix can
still differ wave to wave, so the slope is a bounded fit, not a per-row
constant. Next confirmation: the next hourly producer sample with N>=1000;
a wave back at >=0.17 ms/row total would reopen this.

### 10.306 Fourth due wave with a contemporaneous all-hit control: 0.123 ms/row control-adjusted, no reopen (2026-12-24)

The 08:50:29Z `rust-measurement` sample is GREEN on release `7a04c470d`
(9 binaries checked, no drift/dirty/broken/unknown; guard load1 6.7 against
bar 16, cpu psi 2.2-4.0, mem psi 0.00, mem_available 20,176 MB). Senses
`V=196141 N=2691 S=118655`, entries 36412, digest `47f8cd72ab7925af`;
child `mishe-role-view` 0.807 user + 0.546 system = 1.353 CPU-s, peak
81,464 KB; reader 0.267. Genome `V=198832 N=0 S=118655`, entries 30367,
digest `edf1fbfc6a63bf76`; child 0.546 user + 0.477 system = 1.023 CPU-s,
peak 75,264 KB; reader 0.211.

Against the static 10.304 all-hit baseline (0.472 user + 0.433 system =
0.905 CPU-s) the due-wave slope is user 0.125, system 0.042, total 0.167
ms/row - right at the 0.17 reopen bar. The same run's own N=0 control
(genome) reads 1.023 CPU-s, 0.118 above that baseline; the all-hit readings
seen so far span 0.856-1.014, so this run's host baseline is on the slow
side. Measured against the contemporaneous control the slope is user
(0.807-0.546)/2691 = 0.097, system (0.546-0.477)/2691 = 0.026, total 0.123
ms/row - under the bar and inside the post-fix 0.082-0.098 spread plus this
wave's noise (N=2691; an 0.1-0.2 CPU-s child spread is 0.04-0.07 ms/row).
Per-entry total is unchanged: senses 1.353/36412 = 0.037 ms/row, genome
1.023/30367 = 0.034. RSS stays flat (81,464 KB vs 81,208-81,672 all-hit on
senses).

Reading: no reopen. The static-baseline edge is host baseline movement, not
a regression in the payload fix. What would change this: a wave at >=0.17
ms/row control-adjusted, or two consecutive control-adjusted waves at
>=0.15 ms/row with N>=5000. Until then the seam stays closed.

### 10.307 The tape is now mostly all-hit: 13:58 and 15:58 waves stay under the bar; the 14:59 run skipped on memory pressure (2026-12-24)

Two post-fix hourly samples landed GREEN (9 binaries checked, no
drift/broken/dirty/unknown; calm pair closed, digest pair open on both):

- 13:58:06Z, release `31ace4621`. Senses `V=197637 N=1197 S=118706`,
  entries 36412, digest `09b9d4ab0c093721` (live equals rebuild). Child
  `mishe-role-view` 0.607 user + 0.469 system = 1.076 CPU-s,
  peak 79,044 KB; reader 0.245; live cached fold 0.194. Genome `V=198784
  N=50 S=118706`, entries 30367, digest `3e4a45bbb82555b9`, child 0.498
  user + 0.460 system = 0.958 CPU-s, peak 68,796 KB; reader 0.213;
  live 0.155. Control-adjusted
  slope vs the N=50 genome control: user 0.095, system 0.008, total 0.103
  ms/row (N=1147). Against the static 0.905 baseline: 0.143 ms/row, also
  under 0.17.
- 15:58:32Z, release `9423949b2` (the pin at measure time). Senses
  `V=198574 N=260 S=118716`, entries 36413, digest `e92df6ff7fb2e6f0`
  (live equals rebuild); child 0.549 user + 0.464
  system = 1.012 CPU-s, peak 79,296 KB; reader 0.265; live 0.212. Genome
  `V=198832 N=2 S=118716`, entries 30368, digest `87343e03818104cd`; child
  0.521 user + 0.467 system = 0.988 CPU-s, peak 68,948 KB; reader 0.210;
  live 0.155. Control-adjusted
  slope vs the N=2 genome control: user 0.109, system -0.012, total 0.093
  ms/row, but N=260 is small enough that the 0.02 CPU-s delta is inside the
  all-hit noise (0.1 CPU-s would read 0.39 ms/row here).
- 14:59:31Z run was `skipped` before any fold: slice memory pressure some
  avg10 37.25 against the 10 bar after the 90 s quiet poll. Declared-unknown
  exit 3; the 13:58 GREEN `.seen` stood until the 15:58 run refreshed it, so
  the signal never went UNKNOWN on expiry.

Composition moved: after the payload fix the tape sat at N=2691 (08:50),
N=3104 (12:55), then N=1197 (13:58) and N=260 (15:58) while V rose to
~198,600 — most entries now hit the cache. Genome is effectively all-hit
(N=50, then N=2). Two consequences: the static 0.905 baseline is no longer
a safe reference — at 15:58 the all-hit genome reads 0.988, so the
static-baseline "slope" is 0.412 ms/row from baseline drift alone — and the
control-adjusted slope's noise floor rises as N falls. The 15:58 sample
therefore confirms no regression but cannot by itself confirm the
magnitude; the N>=5000 rule still governs.

Trend of control-adjusted total slopes: 05:46 0.090, 06:47 0.082, 07:00
0.098, 08:50 0.123, 11:54 0.130, 12:55 0.115, 13:58 0.103, 15:58 0.093
(N=260, noise-limited). Seam stays closed; a wave at >=0.17 ms/row
control-adjusted, or two consecutive >=0.15 with N>=5000, reopens it.

### 10.308 Warm-row fold-child user bar installed; the 16:59 run skipped on slice memory pressure (2026-12-24)

No completed wave arrived this hour. The 16:59:38Z-17:01:08Z run was `skipped`
before any fold: slice memory pressure some avg10 26.3 against the 10 bar
after the 90 s quiet poll (exit 3, no fold performed). The 15:58 GREEN `.seen`
stood, so the signal stayed GREEN; the next timer firing is 18:00:13Z.
Slice-memory skips are now the binding cadence gap: the history holds 11,
and three of the last four landed today (10:54 46.7, 14:59 37.25, 17:01
26.3). If 18:00 also skips repeatedly, the signal ages to UNKNOWN on expiry;
resolver rust-plan, bounded action: inspect what drives slice memory pressure
during the top-of-hour quiet poll (concurrent producer burst vs. slice
`MemoryCurrent`), and consider a timer offset if it is the hourly burst;
disposition 2026-12-25.

The dominant live seam is still the Rust fold child `mishe-role-view`
(~1.0 CPU-s in the warm band, plan 10.307), but the producer's published
verdict only bounded the Python reader (5 CPU-s) and RSS, and the 10.208
manual reopen rule (calm warm row role-view user > 1.1 CPU-s) is now >2x the
post-payload-fix warm band: post-fix green rows with `N` < 300 read
`mishe-role-view` user senses 0.466-0.549 CPU-s (4 readings, median 0.506)
and genome 0.451-0.546 (12 readings, median 0.470) across 12 samples, child
totals 0.868-1.023 CPU-s. A 2x regression of the Rust child would still
read GREEN.

Committed: a deterministic warm-row trigger in `checks/rust-measurement.py`.
A reading is warm when `record_decisions.N` is finite and <= `WARM_N_MAX`
(300); a warm reading whose fold child (`mishe-role-view` or `mishe-records`)
user CPU exceeds `--warm-child-user-trigger` (default 0.80 CPU-s, ~1.45x the
observed maximum) goes into `over` and makes the verdict RED, naming role,
child, user CPU and N in the message and artifact. Cold/burst rows stay under
the control-adjusted slope rule (no total bar; plan 10.210). The artifact's
`triggers` now records `warm_child_user_s`. Checks: new
`test_warm_fold_child_user_trigger_bounds_the_rust_child` covers the warm
band, a warm hit, a cold burst ignored, and missing decisions/child time
silent; `tests/test_rust_measurement.py` 88 passed; `tools/check_parsing.py`
PASS. The producer runs `runtime/current/checks/rust-measurement.py`, so the
trigger goes live only when the pin advances to a release containing this
commit; the next completed hourly wave is the observation point (warm child
user within band and `over: []`), and if the 18:00 run lands it also closes
the cadence question above.

### 10.309 The 18:00 wave landed GREEN and the 19:00 wave ran the live warm-child trigger (2026-12-24)

The 18:00:22Z-18:01:02Z run completed in 38.3 s, exit 0 GREEN on release
`1ff6fa257` (before the trigger commit), `over: []`. The 17:01 slice-memory
skip did not repeat at the top of the hour (memory pressure some avg10 fell
from 26.3 to below the 10 bar after the quiet poll), so the 10.308 cadence
question is answered for now: the skips are sporadic, no timer offset is
justified. Readings: senses `V=192616 N=6219 S=118733`, child
`mishe-role-view` 0.874 user + 0.620 system = 1.494 CPU-s; genome
`V=198820 N=15 S=118733`, child 0.477 user + 0.467 system = 0.943 CPU-s;
both views equal to live and cache hit. Senses was cold (`N=6219`), so the
warm-only trigger does not judge it; its 0.874 user fits the ~0.09 ms/row
payload slope (0.56) plus the ~0.3 CPU-s base, confirming the warm scope
does not false-RED on burst rows.

The pin moved at 18:47Z to release `55ece9c77`, which carries the trigger
commit `3aa895581` (`git merge-base --is-ancestor` ok); the pinned
`checks/rust-measurement.py` matched the tree byte for byte (sha256
`f9196172c2707ce88e3d31f4b8494e0a6a45c2672c07c8de9e6479e80af89d50`). The
19:00:56Z-19:01:34Z timer run (37.9 s, exit 0) then ran that release:
`rust-measurement-latest.json` records
`triggers: {cpu_s: 5.0, rss_kb: 204800, warm_child_user_s: 0.8}` and
`over: []`. Readings: senses `V=196023 N=2813 S=118743` (cold, child 0.724
user + 0.639 system = 1.363 CPU-s), genome `V=198836 N=0 S=118743` (warm,
child 0.477 user + 0.451 system = 0.927 CPU-s, inside the 0.80 bar); both
views equal, calm pair closed, digest pair open. The warm-trigger path is
now live and observed in-band on the genome row; a RED exercise stays with
the unit test (the producer itself has not seen a >0.80 warm row, which
would mean a regression).

Verified across the whole post-fix history (2026-12-24T05:46Z onward): warm
rows (`N<=300`) read 0.436-0.549 child user for genome and 0.523-0.549 for
the one warm senses row, so the 0.80 bar keeps ~1.45x headroom and the cold
senses rows (0.72-1.12) stay under the slope rule by design.
### 10.310 The 20:01 wave lands GREEN on the warm trigger; the total slope edge is system time, user slope flat (2026-12-24)

The 20:01:29Z `rust-measurement` run is GREEN (exit 0) on release
`9dbb767887` (9 binaries checked, no drift/ahead/broken/dirty/unknown;
calm pair closed, digest pair open; `triggers: {cpu_s: 5.0, rss_kb:
204800, warm_child_user_s: 0.8}` and `over: []`). This is the second
consecutive completed hourly wave (18:01, 19:01, 20:01), so the 10.308
slice-memory skip cadence stays closed.

Readings: senses `V=197635 N=1201 S=118753`, entries 36414, digest
`8554bacfb65a82d1` (live equals rebuild); child `mishe-role-view` 0.564
user + 0.518 system = 1.082 CPU-s, peak 81,508 KB; reader 0.236; live
cached fold 0.188. Genome `V=198836 N=0 S=118753`, entries 30368, digest
`bb2b35400174d6fe`; child 0.478 user + 0.400 system = 0.878 CPU-s, peak
75,268 KB; reader 0.199. Genome is warm (`N=0`) and reads 0.478 child
user, inside the 0.80 warm bar with 1.67x headroom; senses is cold
(`N=1201`) and judged by the slope rule.

Control-adjusted slopes across the whole post-fix history (`N` deltas
1201-8077, same `mishe-role-view` child):

| wave | N_s | N_g | user | system | total |
| --- | --- | --- | --- | --- | --- |
| 05:46 | 6836 | 131 | 0.056 | 0.038 | 0.094 |
| 07:49 | 8152 | 75 | 0.073 | 0.045 | 0.117 |
| 08:50 | 2691 | 0 | 0.097 | 0.026 | 0.123 |
| 09:51 | 654 | 0 | 0.101 | 0.058 | 0.159 |
| 11:54 | 2876 | 0 | 0.092 | 0.039 | 0.130 |
| 12:55 | 3104 | 50 | 0.069 | 0.047 | 0.117 |
| 13:58 | 1197 | 50 | 0.095 | 0.008 | 0.103 |
| 15:58 | 260 | 2 | 0.109 | -0.012 | 0.097 |
| 18:01 | 6219 | 15 | 0.064 | 0.025 | 0.089 |
| 19:01 | 2813 | 0 | 0.088 | 0.067 | 0.155 |
| 20:01 | 1201 | 0 | 0.072 | 0.098 | 0.170 |

The user slope (the due-row CPU the payload fix targets) is flat at
0.056-0.109 ms/row, 0.072 at 20:01. The total reaches 0.170 at 20:01 only
through the system delta (senses 0.518 vs genome 0.400), and the same
system swing already appeared at 09:51 (0.159 on N=654). Rules as written:
N is below 5000 for the two-wave >=0.15 clause, and the single-wave bar is
met on N=1201 whose noise band is ~0.09-0.17 ms/row from a 0.1-0.2 CPU-s
child spread; against the static 10.304 all-hit baseline the same row is
total 0.147 (user 0.077, system 0.071). No reopen: the system seam (file
stats and page-cache reads) is host-pressure-sensitive, not due-row work.
What would change it: a control-adjusted total >=0.17 with N>=5000, two
consecutive >=0.15 with N>=5000, or the user slope leaving 0.15.

Standing question: no new A/B candidate. The largest measured live item is
still the Rust fold child (1.08 CPU-s senses, 0.88 genome all-hit); its
split is the contract-pinned per-reference `fstatat` on the system side and
the store lookup plus line scan on the user side, and every priced
candidate since 10.238 is cut, refuted (10.254, 10.261, 10.263, 10.264) or
below the ~2% keep bar (10.264). The surviving candidate remains the
all-hit pass itself, which 10.302 split as verify 0.51-0.89 s, fold
0.09-0.13 s, digest 0.016 s of 0.81-0.97 CPU-s; no bounded change has
moved it since the payload fix. Next measurement: the 21:00 wave with an
N>=1000 due cohort.

### 10.311 The 21:02 wave lands GREEN and the 20:01 system edge did not repeat: control-adjusted total 0.143 (user 0.089) on N=4263 (2026-12-24)

The 21:02:49Z `rust-measurement` run is GREEN (exit 0) on release
`7913e8dad` (9 binaries checked, no drift/ahead/broken/dirty/unknown;
`triggers: {cpu_s: 5.0, rss_kb: 204800, warm_child_user_s: 0.8}`,
`over: []`; calm pair closed with max pair CPU/IO PSI 9.92/9.32, digest
pair open with max pair CPU/IO PSI 9.92/9.86 and 30.2 s off-CPU wait).
Third consecutive completed hourly wave after 18:01, 19:01, 20:01; the
timer fired at 21:02:41Z (about 2.5 min after the top of the hour).

Readings: senses `V=194573 N=4263 S=118768`, entries 36413, digest
`884466af6f8c05db` (live equals rebuild); child `mishe-role-view` 0.891
user + 0.665 system = 1.555 CPU-s, peak 81,788 KB; reader 0.292;
`fold_cpu_s` 1.847. Genome `V=198836 N=0 S=118768`, entries 30366, digest
`3ffe0ffcc1cfabfd`; child 0.511 user + 0.435 system = 0.946 CPU-s, peak
75,380 KB; reader 0.257; `fold_cpu_s` 1.203. Genome is warm (`N=0`) and
reads 0.511 child user, inside the 0.80 warm bar with 1.57x headroom;
senses is cold (`N=4263`) and judged by the slope rule.

Control-adjusted slope against the warm genome row: user
`(0.891-0.511)/4.263 = 0.089`, system `(0.665-0.435)/4.263 = 0.054`, total
`0.143 ms/row`. Against the static 10.304 all-hit baseline
(0.472 user + 0.433 system): user 0.098, system 0.054, total 0.153.
The 20:01 total edge (0.170, system 0.098 on N=1201) did not repeat; the
system delta fell to 0.230 CPU-s over N=4263, matching the flat system
slope at 18:01 (0.025) and 07:49 (0.045), so 10.310's noise read is
confirmed. Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130,
12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155,
20:01 0.170, 21:02 0.143 (user 0.056-0.109 throughout). No reopen:
total 0.143 is under the 0.15 two-wave clause and the 0.17 single-wave
bar, and N=4263 is below 5000.

Standing question: no new A/B candidate. The largest measured live item
remains the Rust fold child (1.555 CPU-s cold senses on N=4263, 0.946
warm genome all-hit); its split is the contract-pinned per-reference
`fstatat` on the system side and the store lookup plus line scan on the
user side, and every priced candidate since 10.238 is cut, refuted
(10.254, 10.261, 10.263, 10.264) or below the ~2% keep bar (10.264).
The surviving candidate is the all-hit pass itself (10.302: verify
0.51-0.89 s, fold 0.09-0.13 s, digest 0.016 s of 0.81-0.97 CPU-s); no
bounded change has moved it since the payload fix. Next measurement: the
22:00 wave; the due-cohort rule stays closed unless a wave reads >=0.17
total with N>=5000, two consecutive >=0.15 with N>=5000, or user slope
>=0.15.

### 10.312 The 22:03 wave lands GREEN on release `6d94653bd`: control-adjusted total 0.095 (user 0.064) on N=6052 (2026-12-24)

The 22:03:34Z `rust-measurement` run is GREEN (exit 0) on release
`6d94653bd` (the pin moved to my 21:02 plan commit; 9 binaries checked, no
drift/ahead/broken/dirty/unknown; `triggers: {cpu_s: 5.0, rss_kb: 204800,
warm_child_user_s: 0.8}`, `over: []`; calm pair closed with 19 pairs, max
pair CPU/IO PSI 9.92/9.32, digest pair open with 165 pairs, max pair
CPU/IO PSI 9.92/9.86 and 30.2 s off-CPU wait). The wave guard read load1
6.18 (bar 16), mem_available 20,841 MB, CPU/IO/memory PSI some avg10
1.72/0.85/0.0 and `quiet_wait_s` 0.0, so the run started on the first
poll. Fourth consecutive completed hourly wave after 18:01, 19:01, 20:01
and 21:02.

Readings: senses `V=192637 N=6199 S=118779`, entries 36413, digest
`e5735ab854772b7e` (live equals rebuild); child `mishe-role-view` 0.872
user + 0.619 system = 1.492 CPU-s, peak 81,928 KB; reader 0.261;
`fold_cpu_s` 1.752. Genome `V=198689 N=147 S=118779`, entries 30366,
digest `16b608db1196add2` (live equals rebuild); child 0.485 user + 0.434
system = 0.919 CPU-s, peak 75,364 KB; reader 0.199; `fold_cpu_s` 1.118.
Genome is one row-cohort from warm (`N=147`) and reads 0.485 child user,
inside the 0.80 warm bar with 1.65x headroom; senses is cold (`N=6199`)
and judged by the slope rule.

Control-adjusted slope against the genome row: `N` delta 6052; user
`(0.872-0.485)/6.052 = 0.064`, system `(0.619-0.434)/6.052 = 0.031`, total
`0.095 ms/row`. That is the lowest control-adjusted total in the post-fix
series, with user at the bottom of the 0.056-0.109 band and the system
delta at 0.185 CPU-s (vs 0.230 at 21:02 and 0.098 system slope at 20:01).
Against the static 10.304 all-hit baseline (0.472 user + 0.433 system):
user 0.066, system 0.031, total 0.097. `N=6052` satisfies the N>=5000
clause, but total 0.095 is far below both the 0.15 two-wave and 0.17
single-wave bars. Trend of control-adjusted totals: 09:51 0.159, 11:54
0.130, 12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155,
20:01 0.170, 21:02 0.143, 22:03 0.095. No reopen; the due-row seam stays
closed.

Standing question: no new A/B candidate. The largest measured live item
remains the Rust fold child (1.492 CPU-s cold senses on N=6199, 0.919
genome nearly all-hit); its split is the contract-pinned per-reference
`fstatat` on the system side and the store lookup plus line scan on the
user side, and every priced candidate since 10.238 is cut, refuted
(10.254, 10.261, 10.263, 10.264) or below the ~2% keep bar (10.264). The
golden differential contract for the Rust fold is unchanged:
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
recomputes `view_digest` from the `--view` stream using only
`rust/mishe-role-view/CONTRACT.md` and requires the binary's fold line to
match, and the live measurement requires the role cache digest to equal
the rebuild digest (met on both roles here). The surviving candidate is
the all-hit pass itself (10.302: verify 0.51-0.89 s, fold 0.09-0.13 s,
digest 0.016 s of 0.81-0.97 CPU-s); no bounded change has moved it since
the payload fix. Next measurement: the 23:00 wave; the due-cohort rule
stays closed unless a wave reads >=0.17 total with N>=5000, two
consecutive >=0.15 with N>=5000, or user slope >=0.15.

### 10.313 The 23:04 wave lands GREEN on release `8a315090c`: control-adjusted total 0.104 (user 0.068) on N=5636 (2026-12-24)

The 23:04:01Z `rust-measurement` run is GREEN (exit 0) on release
`8a315090c` (the pin moved to the 22:00 review-backlog commit; 9 binaries
checked, all digests identical to the 22:03 row, no drift/ahead/broken/
dirty/unknown; `triggers: {cpu_s: 5.0, rss_kb: 204800,
warm_child_user_s: 0.8}`, `over: []`; calm pair closed with 19 pairs, max
pair CPU/IO PSI 9.92/9.32; digest pair open with 165 pairs, max pair
CPU/IO PSI 9.92/9.86 and 30.2 s off-CPU wait). The wave guard read load1
5.83 (bar 16), mem_available 21,249 MB, CPU/IO/memory PSI some avg10
1.02/6.07/0.0 and `quiet_wait_s` 0.0, so the run started on the first
poll. Fifth consecutive completed hourly wave after 18:01, 19:01, 20:01,
21:02 and 22:03.

Readings: senses `V=193201 N=5636 S=118791`, entries 36411, digest
`544d152560bd0995` (live equals rebuild); child `mishe-role-view` 0.869
user + 0.649 system = 1.518 CPU-s, peak 81,464 KB; reader 0.250;
`fold_cpu_s` 1.768. Genome `V=198837 N=0 S=118791`, entries 30364, digest
`55459e4aa1551c2c` (live equals rebuild); child 0.487 user + 0.442 system
= 0.929 CPU-s, peak 75,312 KB; reader 0.221; `fold_cpu_s` 1.150. Genome
is fully warm (`N=0`) and reads 0.487 child user, inside the 0.80 warm bar
with 1.64x headroom; senses is cold (`N=5636`) and judged by the slope
rule.

Control-adjusted slope against the all-hit genome row: `N` delta 5636;
user `(0.869-0.487)/5.636 = 0.068`, system `(0.649-0.442)/5.636 = 0.037`,
total `0.104 ms/row`. Against the static 10.304 all-hit baseline (0.472
user + 0.433 system): user 0.070, system 0.038, total 0.109. `N=5636`
satisfies the N>=5000 clause, but total 0.104 is far below both the 0.15
two-wave and 0.17 single-wave bars; user slope 0.068 is at the band floor.
Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117,
13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02
0.143, 22:03 0.095, 23:04 0.104. No reopen; the due-row seam stays
closed.

Standing question: no new A/B candidate. The largest measured live item
remains the Rust fold child (1.518 CPU-s cold senses on N=5636, 0.929
genome all-hit); its split is the contract-pinned per-reference `fstatat`
on the system side and the store lookup plus line scan on the user side,
and every priced candidate since 10.238 is cut, refuted (10.254, 10.261,
10.263, 10.264) or below the ~2% keep bar (10.264). The golden
differential contract for the Rust fold is unchanged:
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
recomputes `view_digest` from the `--view` stream using only
`rust/mishe-role-view/CONTRACT.md` and requires the binary's fold line to
match, and the live measurement requires the role cache digest to equal
the rebuild digest (met on both roles here). The surviving candidate is
the all-hit pass itself (10.302: verify 0.51-0.89 s, fold 0.09-0.13 s,
digest 0.016 s of 0.81-0.97 CPU-s); no bounded change has moved it since
the payload fix. Next measurement: the 00:00 wave; the due-cohort rule
stays closed unless a wave reads >=0.17 total with N>=5000, two
consecutive >=0.15 with N>=5000, or user slope >=0.15.

### 10.314 The 00:05 wave lands GREEN on release `02d9f2f5d`: control-adjusted total 0.096 (user 0.066) on N=5879 (2026-12-25)

The 00:05:33Z `rust-measurement` run is GREEN (exit 0) on release
`02d9f2f5d` (9 binaries checked, all digests identical to the 23:04 row, no
drift/ahead/broken/dirty/unknown; `over: []`; calm pair closed with 19
pairs, max pair CPU/IO PSI 9.92/9.32; digest pair open with 165 pairs, max
pair CPU/IO PSI 9.92/9.86 and 30.2 s off-CPU wait). The wave guard read
load1 8.04 (bar 16), mem_available 20,178 MB, CPU/IO/memory PSI some avg10
3.01/0.30/0.02 and `quiet_wait_s` 0.0, so the run started on the first
poll. Sixth consecutive completed hourly wave after 18:01, 19:01, 20:01,
21:02, 22:03 and 23:04.

Readings: senses `V=192960 N=5879 S=118805`, entries 36411, digest
`5e6b56a7bdc1a8f0` (live equals rebuild); child `mishe-role-view` 0.862
user + 0.635 system = 1.498 CPU-s, peak 81,492 KB; reader 0.274;
`fold_cpu_s` 1.772. Genome `V=198508 N=331 S=118805`, entries 30363, digest
`edbdf9ac60eb8de1` (live equals rebuild); child 0.498 user + 0.464 system
= 0.962 CPU-s, peak 75,416 KB; reader 0.235; `fold_cpu_s` 1.197. Genome is
near-warm (`N=331`) and reads 0.498 child user, inside the 0.80 warm bar
with 1.61x headroom; senses is cold (`N=5879`) and judged by the slope
rule.

Control-adjusted slope against the genome row: `N` delta 5548; user
`(0.862-0.498)/5.548 = 0.066`, system `(0.635-0.464)/5.548 = 0.031`, total
`0.096 ms/row`. Against the static 10.304 all-hit baseline (0.472 user +
0.433 system): user 0.066, system 0.034, total 0.101. `N=5879` satisfies
the N>=5000 clause, but total 0.096 is far below both the 0.15 two-wave and
0.17 single-wave bars; user slope 0.066 is at the band floor. Trend of
control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117, 13:58
0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02 0.143,
22:03 0.095, 23:04 0.104, 00:05 0.096. No reopen; the due-row seam stays
closed. The pin moved again at 00:14Z to the docs commit `9611e6b93`,
after this measurement, so the next wave reads the new pin, which also
carries the `fleet-budget` code from `a6fd24b20` (`a6fd24b20` was committed
after `02d9f2f5d` and is not in the release measured here).

Standing question: no new A/B candidate. The largest measured live item
remains the Rust fold child (1.498 CPU-s cold senses on N=5879, 0.962
genome near-all-hit); its split is the contract-pinned per-reference
`fstatat` on the system side and the store lookup plus line scan on the
user side, and every priced candidate since 10.238 is cut, refuted
(10.254, 10.260, 10.261, 10.263, 10.264), or below the ~2% keep bar
(10.263 kind fast path -1.02%, 10.260 SIMD hex -1.77%), and the map
pre-sizing/rehash candidates were measured worse in 10.258/10.259. The
golden differential contract for the Rust fold is unchanged:
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
recomputes `view_digest` from the `--view` stream using only
`rust/mishe-role-view/CONTRACT.md` and requires the binary's fold line to
match, and the live measurement requires the role cache digest to equal
the rebuild digest (met on both roles here). The surviving candidate is
the all-hit pass itself (10.302: verify 0.51-0.89 s, fold 0.09-0.13 s,
digest 0.016 s of 0.81-0.97 CPU-s); no bounded change has moved it since
the payload fix. Next measurement: the 01:00 wave; the due-cohort rule
stays closed unless a wave reads >=0.17 total with N>=5000, two
consecutive >=0.15 with N>=5000, or user slope >=0.15.

### 10.315 The 01:06 wave lands GREEN on release `3524e313d`: control-adjusted total 0.107 (user 0.071) on N=5410 (2026-12-25)

The 01:06:20Z `rust-measurement` run is GREEN (exit 0) on release
`3524e313d` (9 binaries checked, all digests identical to the 00:05 row, no
drift/ahead/broken/dirty/unknown; `over: []`; calm pair closed with 19
pairs, max pair CPU/IO PSI 9.92/9.32; digest pair open with 165 pairs, max
pair CPU/IO PSI 9.92/9.86 and 30.2 s off-CPU wait). The wave guard read
load1 6.63 (bar 16), mem_available 21,140 MB, CPU/IO/memory PSI some avg10
4.57/0.68/0.05 and `quiet_wait_s` 0.0, so the run started on the first
poll. Seventh consecutive completed hourly wave after 18:01, 19:01, 20:01,
21:02, 22:03, 23:04 and 00:05.

Readings: senses `V=193429 N=5410 S=118819`, entries 36412, digest
`6898f35c83a21412` (live equals rebuild); child `mishe-role-view` 0.847
user + 0.606 system = 1.453 CPU-s, peak 81,524 KB; reader 0.266;
`fold_cpu_s` 1.719. Genome `V=198839 N=0 S=118819`, entries 30365, digest
`c720f690fd103dd8` (live equals rebuild); child 0.461 user + 0.413 system
= 0.874 CPU-s, peak 75,244 KB; reader 0.248; `fold_cpu_s` 1.122. Genome is
fully warm (`N=0`) and reads 0.461 child user, inside the 0.80 warm bar
with 1.74x headroom; senses is cold (`N=5410`) and judged by the slope
rule.

Control-adjusted slope against the genome row: `N` delta 5410; user
`(0.847-0.461)/5.410 = 0.071`, system `(0.606-0.413)/5.410 = 0.036`,
total `0.107 ms/row`. Against the static 10.304 all-hit baseline (0.472
user + 0.433 system): user 0.069, system 0.032, total 0.101. `N=5410`
satisfies the N>=5000 clause, but total 0.107 is far below both the 0.15
two-wave and 0.17 single-wave bars; user slope 0.071 is at the band floor.
Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117,
13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02
0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107. No reopen; the
due-row seam stays closed. This section was appended by the 02:39 wake: the
01:25 wake recorded this wave on its wall but did not commit it to this
document.

Standing question: no new A/B candidate. The largest measured live item
remains the Rust fold child (1.453 CPU-s cold senses on N=5410, 0.874
genome all-hit); its split is the contract-pinned per-reference `fstatat`
on the system side and the store lookup plus line scan on the user side,
and every priced candidate since 10.238 is cut, refuted (10.254, 10.260,
10.261, 10.263, 10.264), or below the ~2% keep bar (10.263 kind fast path
-1.02%, 10.260 SIMD hex -1.77%), and the map pre-sizing/rehash candidates
were measured worse in 10.258/10.259. The golden differential contract for
the Rust fold is unchanged:
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
recomputes `view_digest` from the `--view` stream using only
`rust/mishe-role-view/CONTRACT.md` and requires the binary's fold line to
match, and the live measurement requires the role cache digest to equal
the rebuild digest (met on both roles here). The surviving candidate is
the all-hit pass itself (10.302: verify 0.51-0.89 s, fold 0.09-0.13 s,
digest 0.016 s of 0.81-0.97 CPU-s); no bounded change has moved it since
the payload fix. Next measurement: the 02:00 wave; the due-cohort rule
stays closed unless a wave reads >=0.17 total with N>=5000, two
consecutive >=0.15 with N>=5000, or user slope >=0.15.

### 10.316 The 02:08 wave lands GREEN on release `f55d5886d`: control-adjusted total 0.126 (user 0.070) on N delta 3756 (2026-12-25)

The 02:08:06Z `rust-measurement` run is GREEN (exit 0) on release
`f55d5886d` (9 binaries checked, all digests identical to the 01:06 row, no
drift/ahead/broken/dirty/unknown; `over: []`; calm pair closed with 19
pairs, max pair CPU/IO PSI 9.92/9.32; digest pair open with 165 pairs, max
pair CPU/IO PSI 9.92/9.86 and 30.2 s off-CPU wait). The wave guard read
load1 6.82 (bar 16), mem_available 20,042 MB, CPU/IO/memory PSI some avg10
15.28/0.40/0.0, slice CPU full avg10 1.30 and `quiet_wait_s` 0.0, so the
run started on the first poll. Eighth consecutive completed hourly wave
after 18:01, 19:01, 20:01, 21:02, 22:03, 23:04, 00:05 and 01:06. The host
CPU PSI some avg10 was 15.28 during this wave, against 4.57 in the 01:06
wave, which is why the system-time gap is treated as noisy below.

Readings: senses `V=194746 N=4093 S=118828`, entries 36412, digest
`1e9d917a9fef10b8` (live equals rebuild); child `mishe-role-view` 0.796
user + 0.671 system = 1.467 CPU-s, peak 81,428 KB; reader 0.269;
`fold_cpu_s` 1.736. Genome `V=198502 N=337 S=118828`, entries 30363, digest
`be5e92c8da03578a` (live equals rebuild); child 0.532 user + 0.462 system
= 0.994 CPU-s, peak 75,344 KB; reader 0.215; `fold_cpu_s` 1.210. Genome is
near-warm (`N=337`) and reads 0.532 child user, inside the 0.80 warm bar
with 1.50x headroom; senses is cold (`N=4093`) and judged by the slope
rule.

Control-adjusted slope against the genome row: `N` delta `4093-337=3756`;
user `(0.796-0.532)/3.756 = 0.070`, system `(0.671-0.462)/3.756 = 0.056`,
total `0.126 ms/row`. Against the static 10.304 all-hit baseline (0.472
user + 0.433 system): user `0.324/3.756 = 0.086`, system `0.238/3.756 =
0.063`, total `0.150`, at the 0.15 edge on the static baseline but not on
the contemporaneous control; both are under the 0.17 single-wave bar, and
`N=4093` does not satisfy the N>=5000 clause for the two-wave or single-
wave due-cohort rules. Trend of control-adjusted totals: 09:51 0.159, 11:54
0.130, 12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155,
20:01 0.170, 21:02 0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06
0.107, 02:08 0.126. No reopen; the due-row seam stays closed.

Standing question: no new A/B candidate. The largest measured live item
remains the Rust fold child (1.467 CPU-s cold senses on N=4093, 0.994
genome near-all-hit); its split is the contract-pinned per-reference
`fstatat` on the system side and the store lookup plus line scan on the
user side, and every priced candidate since 10.238 is cut, refuted (10.254,
10.260, 10.261, 10.263, 10.264), or below the ~2% keep bar (10.263 kind
fast path -1.02%, 10.260 SIMD hex -1.77%), and the map pre-sizing/rehash
candidates were measured worse in 10.258/10.259. The golden differential
contract for the Rust fold is unchanged:
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
recomputes `view_digest` from the `--view` stream using only
`rust/mishe-role-view/CONTRACT.md` and requires the binary's fold line to
match, and the live measurement requires the role cache digest to equal
the rebuild digest (met on both roles here). The surviving candidate is
the all-hit pass itself (10.302: verify 0.51-0.89 s, fold 0.09-0.13 s,
digest 0.016 s of 0.81-0.97 CPU-s); no bounded change has moved it since
the payload fix. Next measurement: the 03:00 wave; the due-cohort rule
stays closed unless a wave reads >=0.17 total with N>=5000, two
consecutive >=0.15 with N>=5000, or user slope >=0.15.
### 10.317 The 03:09 wave lands GREEN on release `2b99c0222`: control-adjusted total 0.162 (user 0.091) on N delta 1917 (2026-12-25)

The 03:09:10Z `rust-measurement` run is GREEN (exit 0) on release
`2b99c0222` (the pin moved to my 02:39 plan commit; 9 binaries checked, all
digests identical to the 02:08 row, no drift/ahead/broken/dirty/unknown;
`over: []`; calm pair closed, digest pair open). The wave guard read
load1 4.66 (bar 16), mem_available 19,561 MB, CPU/IO/memory PSI some avg10
2.83/0.83/0.0, slice CPU full avg10 0.82 and `quiet_wait_s` 0.0, so the
run started on the first poll. Ninth consecutive completed hourly wave
after 18:01, 19:01, 20:01, 21:02, 22:03, 23:04, 00:05, 01:06 and 02:08.

Readings: senses `V=196922 N=1917 S=118840`, entries 36411, digest
`c9308f3d34ac1a50` (live equals rebuild); child `mishe-role-view` 0.632
user + 0.578 system = 1.210 CPU-s; reader 0.257. Genome `V=198839 N=0
S=118840`, entries 30364, digest `83dbec840417bf46` (live equals
rebuild); child 0.458 user + 0.443 system = 0.901 CPU-s; reader 0.207.
Genome reads 0.458 child user, inside the 0.80 warm bar; senses is cold
(`N=1917`) and judged by the slope rule.

Control-adjusted slope against the genome row: `N` delta `1917-0=1917`;
user `(0.632-0.458)/1.917 = 0.091`, system `(0.578-0.443)/1.917 = 0.070`,
total `0.162 ms/row`. Both are under the 0.17 single-wave bar, and
`N=1917` does not satisfy the N>=5000 clause. Trend of control-adjusted
totals: 09:51 0.159, 11:54 0.130, 12:55 0.117, 13:58 0.103, 15:58 0.097,
18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02 0.143, 22:03 0.095, 23:04
0.104, 00:05 0.096, 01:06 0.107, 02:08 0.126, 03:09 0.162. No reopen; the
due-row seam stays closed.

Standing question: unchanged from 10.316. Next measurement: the 04:00
wave; the due-cohort rule stays closed unless a wave reads >=0.17 total
with N>=5000, two consecutive >=0.15 with N>=5000, or user slope >=0.15.
### 10.318 The 04:10 wave lands GREEN on release `aef4af047`: control-adjusted total 0.108 (user 0.056) on N delta 3775 (2026-12-25)

The 04:10:24Z `rust-measurement` run is GREEN (exit 0) on release
`aef4af047` (the pin at run time; the pin has since moved to
`d5d14aa96`, a review-reminder commit unrelated to runtime bytes). All 9
binaries checked, all digests identical to the 03:09 row, no
drift/ahead/broken/dirty/unknown; `over: []`; calm pair closed (largest
comparable fold-child user-time slower gap 16.2%, faster 19.7%, max pair
CPU/IO PSI 9.92/9.32), digest pair open (largest slower gap 32.7%, faster
29.4%, 165 pairs, current `mishe-role-view` closed/13 pairs max 16.3%).
The wave guard read load1 4.16 (bar 16), mem_available 20,476 MB,
CPU/IO/memory PSI some avg10 1.07/3.72/0.0, slice CPU full avg10 1.01
and `quiet_wait_s` 0.0, so the run started on the first poll. Tenth
consecutive completed hourly wave after 18:01, 19:01, 20:01, 21:02, 22:03,
23:04, 00:05, 01:06, 02:08 and 03:09.

Readings: senses `V=195064 N=3775 S=118860`, entries 36408, digest
`a8ab7ced5182e5a8` (live equals rebuild); child `mishe-role-view` 0.701
user + 0.605 system = 1.305 CPU-s; reader 0.236; fold 1.541 CPU-s,
elapsed 3.774 s. Genome `V=198839 N=0 S=118860`, entries 30360, digest
`f0c72910e4893893` (live equals rebuild); child 0.488 user + 0.410
system = 0.898 CPU-s; reader 0.203; fold 1.101 CPU-s, elapsed 1.088 s.
Genome reads 0.488 child user, inside the 0.80 warm bar; senses is cold
(`N=3775`) and judged by the slope rule.

Control-adjusted slope against the genome row: `N` delta `3775-0=3775`;
user `(0.701-0.488)/3.775 = 0.056`, system `(0.605-0.410)/3.775 = 0.052`,
total `(1.305-0.898)/3.775 = 0.108 ms/row`. Both are under the 0.17
single-wave bar and the user slope is under 0.15; `N=3775` does not
satisfy the N>=5000 clause. Trend of control-adjusted totals: 09:51
0.159, 11:54 0.130, 12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089,
19:01 0.155, 20:01 0.170, 21:02 0.143, 22:03 0.095, 23:04 0.104, 00:05
0.096, 01:06 0.107, 02:08 0.126, 03:09 0.162, 04:10 0.108. No reopen; the
due-row seam stays closed.

Standing question: unchanged from 10.316. Next measurement: the 05:00
wave; the due-cohort rule stays closed unless a wave reads >=0.17 total
with N>=5000, two consecutive >=0.15 with N>=5000, or user slope >=0.15.

### 10.319 The 05:12 wave lands GREEN on release `d5d14aa96`: control-adjusted total 0.112 (user 0.080) on N delta 2689 (2026-12-25)

The 05:12:13Z `rust-measurement` run is GREEN (exit 0) on release
`d5d14aa96` (the pin at run time; the pin has since moved to `06bf34a11`,
a steward demote commit unrelated to runtime bytes). All 9 binaries
checked, all digests identical to the 04:10 row, no
drift/ahead/broken/dirty/unknown; `over: []`, no disagree or raced
readings; calm pair closed (19 pairs, max pair CPU/IO PSI 9.92/9.32),
digest pair open (165 pairs). The wave guard read load1 6.39 (bar 16),
mem_available 18,892 MB, CPU/IO/memory PSI some avg10 1.59/4.02/0.0,
slice CPU full avg10 1.58 and `quiet_wait_s` 0.0, so the run started on
the first poll. Eleventh consecutive completed hourly wave after 18:01,
19:01, 20:01, 21:02, 22:03, 23:04, 00:05, 01:06, 02:08, 03:09 and 04:10.

Readings: senses `V=196150 N=2689 S=118877`, entries 36410, digest
`46e017805ed95f89` (live equals rebuild); child `mishe-role-view` 0.781
user + 0.585 system = 1.366 CPU-s, peak 81,500 KB; reader 0.249; fold
1.614 CPU-s, elapsed 3.182 s. Genome `V=198839 N=0 S=118877`, entries
30364, digest `70aba51431db23a5` (live equals rebuild); child 0.565 user
+ 0.501 system = 1.066 CPU-s, peak 75,284 KB; reader 0.356; fold 1.422
CPU-s, elapsed 1.535 s. Genome is fully warm (`N=0`) and reads 0.565
child user, inside the 0.80 warm bar with 1.42x headroom; senses is cold
(`N=2689`) and judged by the slope rule.

Control-adjusted slope against the genome row: `N` delta `2689-0=2689`;
user `(0.781-0.565)/2.689 = 0.080`, system `(0.585-0.501)/2.689 = 0.031`,
total `(1.366-1.066)/2.689 = 0.112 ms/row`. Both are under the 0.17
single-wave bar and the user slope is under 0.15; `N=2689` does not
satisfy the N>=5000 clause. Against the static 10.304 all-hit baseline
(0.472 user + 0.433 system): user 0.115, system 0.057, total 0.171 — the
low N makes that static comparison noisier and it is not the reopen bar.
Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117,
13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02
0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107, 02:08 0.126,
03:09 0.162, 04:10 0.108, 05:12 0.112. No reopen; the due-row seam stays
closed.

Standing question: unchanged from 10.316. Next measurement: the 06:00
wave; the due-cohort rule stays closed unless a wave reads >=0.17 total
with N>=5000, two consecutive >=0.15 with N>=5000, or user slope >=0.15.

### 10.320 The 06:14 wave lands GREEN on release `bc93ba0b5`: control-adjusted total 0.171 (user 0.087) on N delta 3031 (2026-12-25)

The 06:14:13Z `rust-measurement` run is GREEN (exit 0) on release
`bc93ba0b5` (the pin at run time). All 9 binaries checked, all digests
identical to the 05:12 row, no drift/ahead/broken/dirty/unknown;
`over: []`, no disagree or raced readings; calm pair closed (19 pairs,
max pair CPU/IO PSI 9.92/9.32), digest pair open (165 pairs). The wave
guard read load1 30.8 (bar 16, recorded fact only), mem_available
18,641 MB, CPU/IO/memory PSI some avg10 2.32/0.13/85.15, slice CPU full
avg10 0.19, slice memory/IO PSI avg10 0.0, and `quiet_wait_s` 0.0, so the
run started on the first poll. Host memory PSI 85.15 was external to this
plant slice (slice memory avg10 0.0) and both readings came in faster
than the previous wave; no guard distortion is visible. Twelfth
consecutive completed hourly wave after 18:01, 19:01, 20:01, 21:02,
22:03, 23:04, 00:05, 01:06, 02:08, 03:09, 04:10 and 05:12.

Readings: senses `V=195808 N=3031 S=118887`, entries 36412, digest
`47c7edd06184a173` (live equals rebuild); child `mishe-role-view` 0.756
user + 0.658 system = 1.414 CPU-s, peak 81,524 KB; reader 0.265; fold
1.680 CPU-s, elapsed 4.160 s. Genome `V=198839 N=0 S=118887`, entries
30365, digest `c533cc5d9fcf6361` (live equals rebuild); child 0.493 user
+ 0.402 system = 0.895 CPU-s, peak 75,260 KB; reader 0.208; fold 1.104
CPU-s, elapsed 1.091 s. Genome is fully warm (`N=0`) and reads 0.493
child user, inside the 0.80 warm bar with 1.62x headroom; senses is cold
(`N=3031`) and judged by the slope rule.

Control-adjusted slope against the genome row: `N` delta `3031-0=3031`;
user `(0.756-0.493)/3.031 = 0.087`, system `(0.658-0.402)/3.031 = 0.084`,
total `(1.414-0.895)/3.031 = 0.171 ms/row`. Total crosses the 0.17
single-wave bar, but `N=3031` does not satisfy the N>=5000 clause, so the
reopen rule stays closed; user slope 0.087 is under 0.15 and the
two-consecutive rule also needs N>=5000. Against the static 10.304
all-hit baseline (0.472 user + 0.433 system): user 0.094, system 0.074,
total 0.168. Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130,
12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01
0.170, 21:02 0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107,
02:08 0.126, 03:09 0.162, 04:10 0.108, 05:12 0.112, 06:14 0.171. No
reopen; the due-row seam stays closed, but the next N>=5000 wave should
be watched against the two-consecutive >=0.15 rule.

Standing question: unchanged from 10.316. Next measurement: the 07:00
wave; the due-cohort rule stays closed unless a wave reads >=0.17 total
with N>=5000, two consecutive >=0.15 with N>=5000, or user slope >=0.15.

### 10.321 The 07:14 wave lands GREEN on release `08329c4c4`: control-adjusted total 0.102 (user 0.072) on N delta 3298 (2026-12-25)

The 07:14:52Z `rust-measurement` run is GREEN (exit 0) on release
`08329c4c4` (the pin at run time). All 9 binaries checked, all digests
identical to the 06:14 row, no drift/ahead/broken/dirty/unknown;
`over: []`, no disagree or raced readings; calm pair closed (19 pairs,
max pair CPU/IO PSI 9.92/9.32), digest pair open (165 pairs). The wave
guard read load1 7.36 (bar 16), mem_available 17,644 MB, CPU/IO/memory
PSI some avg10 4.11/0.0/0.0, slice CPU full avg10 5.35, slice memory/IO
PSI avg10 0.0, and `quiet_wait_s` 0.0, so the run started on the first
poll. Thirteenth consecutive completed hourly wave after 18:01, 19:01,
20:01, 21:02, 22:03, 23:04, 00:05, 01:06, 02:08, 03:09, 04:10, 05:12
and 06:14.

Readings: senses `V=195541 N=3298 S=118897`, entries 36412, digest
`7ca278fc0ee88805`; child `mishe-role-view` 0.745 user + 0.547 system =
1.292 CPU-s, peak 81,496 KB; reader 0.253; fold 1.545 CPU-s, elapsed
2.900 s. Genome `V=198839 N=0 S=118897`, entries 30366, digest
`6b1993d2b6b24027`; child 0.507 user + 0.447 system = 0.854 CPU-s,
peak 75,292 KB; reader 0.207; fold 1.160 CPU-s, elapsed 1.148 s. Genome
is fully warm (`N=0`) and reads 0.507 child user, inside the 0.80 warm
bar with 1.58x headroom; senses is cold (`N=3298`) and judged by the
slope rule.

Control-adjusted slope against the genome row: `N` delta `3298-0=3298`;
user `(0.745-0.507)/3.298 = 0.072`, system `(0.547-0.447)/3.298 = 0.030`,
total `(1.292-0.854)/3.298 = 0.102 ms/row`. Both are under the 0.17
single-wave bar and the user slope is under 0.15; `N=3298` does not
satisfy the N>=5000 clause. Against the static 10.304 all-hit baseline
(0.472 user + 0.433 system): user 0.083, system 0.035, total 0.117.
Genome warm child user 0.507 is well below the 0.80 reopen bar (1.58x
headroom). Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117, 13:58
0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02 0.143,
22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107, 02:08 0.126, 03:09
0.162, 04:10 0.108, 05:12 0.112, 06:14 0.171, 07:14 0.102. No reopen;
the due-row seam stays closed.

Standing question: unchanged from 10.316. Next measurement: the 08:00
wave; the due-cohort rule stays closed unless a wave reads >=0.17 total
with N>=5000, two consecutive >=0.15 with N>=5000, user slope >=0.15, or
warm child user > 0.80.

### 10.322 The 08:15 wave lands GREEN on release `aae0d303e`: control-adjusted total 0.104 (user 0.054) on N delta 4309 (2026-12-25)

The 08:15:33Z `rust-measurement` run is GREEN (exit 0) on release
`aae0d303e` (the pin at run time). All 9 binaries checked, all digests
identical to the 07:14 row, no drift/ahead/broken/dirty/unknown;
`over: []`, no disagree or raced readings; calm pair closed (19 pairs,
max pair CPU/IO PSI 9.92/9.32), digest pair open (165 pairs). The wave
guard read load1 3.64 (bar 16), mem_available 21,104 MB, CPU/IO/memory
PSI some avg10 0.69/10.73/0.0, slice CPU full avg10 0.38, slice
memory/IO PSI avg10 0.0/3.31, and `quiet_wait_s` 0.0, so the run started
on the first poll. Fifteenth consecutive completed hourly wave since
18:01; the previous fourteen are 18:01, 19:01, 20:01, 21:02, 22:03,
23:04, 00:05, 01:06, 02:08, 03:09, 04:10, 05:12, 06:14 and 07:14.

Readings: senses `V=194531 N=4309 S=118912`, entries 36409, digest
`cddfca4aa2cc73bd`; child `mishe-role-view` 0.708 user + 0.608 system =
1.316 CPU-s, peak 81,540 KB; reader 0.253; fold 1.569 CPU-s, elapsed
5.147 s. Genome `V=198840 N=0 S=118912`, entries 30365, digest
`d47378608a78ff7b`; child 0.474 user + 0.392 system = 0.866 CPU-s,
peak 75,352 KB; reader 0.197; fold 1.063 CPU-s, elapsed 1.051 s. Genome
is fully warm (`N=0`) and reads 0.474 child user, inside the 0.80 warm
bar with 1.69x headroom; senses is cold (`N=4309`) and judged by the
slope rule.

Control-adjusted slope against the genome row: `N` delta `4309-0=4309`;
user `(0.708-0.474)/4.309 = 0.054`, system `(0.608-0.392)/4.309 = 0.050`,
total `(1.316-0.866)/4.309 = 0.104 ms/row`. Both are under the 0.17
single-wave bar and the user slope is under 0.15; `N=4309` does not
satisfy the N>=5000 clause, so the two-consecutive rule cannot fire.
Against the static 10.304 all-hit baseline (0.472 user + 0.433 system):
user 0.055, system 0.041, total 0.095. Genome warm child user 0.474 is
well below the 0.80 reopen bar (1.69x headroom). Trend of
control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117, 13:58
0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02 0.143,
22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107, 02:08 0.126, 03:09
0.162, 04:10 0.108, 05:12 0.112, 06:14 0.171, 07:14 0.102, 08:15 0.104.
No reopen; the due-row seam stays closed.

Standing question: unchanged from 10.316. Next measurement: the 09:00
wave; the due-cohort rule stays closed unless a wave reads >=0.17 total
with N>=5000, two consecutive >=0.15 with N>=5000, user slope >=0.15, or
warm child user > 0.80.

### 10.323 The 09:15 wave lands GREEN on release `542fdff94`: control-adjusted total 0.106 (user 0.078) on N delta 4207 (2026-12-25)

The 09:15:55Z `rust-measurement` run is GREEN (exit 0) on release
`542fdff94` (the pin at run time, the 08:18 plan commit). All 9 binaries
checked, all digests identical to the 08:15 row, no drift/ahead/broken/
dirty/unknown; `over: []`, no disagree or raced readings; calm pair closed
(19 pairs, max pair CPU/IO PSI 9.92/9.32), digest pair open (165 pairs,
max wait 30.2 s off-CPU). The wave guard read load1 5.96 (bar 16),
mem_available 17,610 MB, CPU/IO/memory PSI some avg10 4.59/0.0/0.0,
slice CPU full avg10 5.1, slice memory/IO PSI avg10 0.0/0.0, and
`quiet_wait_s` 0.0, so the run started on the first poll. Sixteenth
consecutive completed hourly wave since 18:01; the previous fifteen are
18:01, 19:01, 20:01, 21:02, 22:03, 23:04, 00:05, 01:06, 02:08, 03:09,
04:10, 05:12, 06:14, 07:14 and 08:15.

Readings: senses `V=194633 N=4207 S=118920`, entries 36409, digest
`435e618c6db7b79d` (live equals rebuild); child `mishe-role-view` 0.819
user + 0.556 system = 1.375 CPU-s, peak 81,492 KB; reader 0.277; fold
1.652 CPU-s, elapsed 3.417 s. Genome `V=198840 N=0 S=118920`, entries
30365, digest `7ca9d253a7c974fd` (live equals rebuild); child 0.492 user
+ 0.438 system = 0.930 CPU-s, peak 75,396 KB; reader 0.211; fold 1.142
CPU-s, elapsed 1.128 s. Genome is fully warm (`N=0`) and reads 0.492
child user, inside the 0.80 warm bar with 1.63x headroom; senses is cold
(`N=4207`) and judged by the slope rule.

Control-adjusted slope against the genome row: `N` delta `4207-0=4207`;
user `(0.819-0.492)/4.207 = 0.078`, system `(0.556-0.438)/4.207 = 0.028`,
total `(1.375-0.930)/4.207 = 0.106 ms/row`. Both are under the 0.17
single-wave bar and the user slope is under 0.15; `N=4207` does not
satisfy the N>=5000 clause, so the two-consecutive rule cannot fire.
Against the static 10.304 all-hit baseline (0.472 user + 0.433 system):
user 0.082, system 0.029, total 0.112. Genome warm child user 0.492 is
well below the 0.80 reopen bar (1.63x headroom). Trend of
control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117, 13:58
0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02 0.143,
22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107, 02:08 0.126, 03:09
0.162, 04:10 0.108, 05:12 0.112, 06:14 0.171, 07:14 0.102, 08:15 0.104,
09:15 0.106. No reopen; the due-row seam stays closed.

Standing question: unchanged from 10.316. The first wave on release
`542fdff94` rebuilt no binary (all 9 digests identical to 08:15): the pin
move was the plan-only commit and changed no runtime bytes. Across the 26
control-adjusted waves on record since the payload fix, the 8 waves with
`N>=5000` read 0.087-0.117 total (mean 0.099), while the 18 with `N<5000`
read 0.089-0.171 (mean 0.127); the only two readings at or above the 0.17
single-wave bar were both low-N system-time noise (20:01 0.170 at N=1201,
user 0.072; 06:14 0.171 at N=3031, user 0.087) and were suppressed by the
`N>=5000` clause, so the bar needs no change. The surviving candidate
remains the all-hit pass itself (10.302); the golden differential
contract for the Rust fold is unchanged
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the 10:15 wave; the due-cohort rule stays closed unless a
wave reads >=0.17 total with N>=5000, two consecutive >=0.15 with N>=5000,
user slope >=0.15, or warm child user > 0.80.

### 10.324 The 10:16 wave lands GREEN on release `b5648cebf`: control-adjusted total 0.175 (user 0.088) on N delta 1228 (2026-12-25)

The 10:16:34Z `rust-measurement` run is GREEN (exit 0) on release
`b5648cebf` (the pin at run time, the 09:24 plan commit). All 9 binaries
checked, all digests identical to the 09:15 and 08:15 rows, no
drift/ahead/broken/dirty/unknown; `over: []`, no disagree or raced
readings. The wave guard read load1 7.2 (bar 16), mem_available 19,740 MB,
CPU/IO/memory PSI some avg10 7.6/6.8/0.0, slice CPU full avg10 8.78,
slice memory/IO PSI avg10 0.0/6.25, and `quiet_wait_s` 15.0 (first wave
in the recent series that waited for a quiet window rather than starting
on the first poll). Seventeenth consecutive completed hourly wave since
18:01; the previous sixteen are 18:01, 19:01, 20:01, 21:02, 22:03, 23:04,
00:05, 01:06, 02:08, 03:09, 04:10, 05:12, 06:14, 07:14, 08:15 and 09:15.

Readings: senses `V=197613 N=1228 S=118929`, entries 36411, digest
`6a59f4358a13be95`; child `mishe-role-view` 0.614 user + 0.516 system =
1.130 CPU-s, peak 79,056 KB; reader 0.284; fold 1.414 CPU-s, elapsed
2.323 s. Genome `V=198841 N=0 S=118929`, entries 30366, digest
`e4033c319fb96098`; child 0.506 user + 0.409 system = 0.915 CPU-s, peak
68,772 KB; reader 0.216; fold 1.131 CPU-s, elapsed 1.119 s. Genome is
fully warm (`N=0`) and reads 0.506 child user, inside the 0.80 warm bar
with 1.58x headroom; senses is cold (`N=1228`) and judged by the slope
rule.

Control-adjusted slope against the genome row: `N` delta `1228-0=1228`;
user `(0.614-0.506)/1.228 = 0.088`, system `(0.516-0.409)/1.228 = 0.087`,
total `(1.130-0.915)/1.228 = 0.175 ms/row`. Total is above the 0.17
single-wave bar, but `N=1228` does not satisfy the `N>=5000` clause and
the user slope (0.088) is far under 0.15, so the rule stays closed: this
is low-N system-time noise, the same signature as the 20:01 reading
(0.170 at N=1201, user 0.072) and the 06:14 reading (0.171 at N=3031,
user 0.087). Against the static 10.304 all-hit baseline (0.472 user +
0.433 system): user 0.116, system 0.068, total 0.183 — again the low-N
band, not a change in per-row user cost. Genome warm child user 0.506 is
well below the 0.80 reopen bar. Trend of control-adjusted totals: 09:51
0.159, 11:54 0.130, 12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089,
19:01 0.155, 20:01 0.170, 21:02 0.143, 22:03 0.095, 23:04 0.104, 00:05
0.096, 01:06 0.107, 02:08 0.126, 03:09 0.162, 04:10 0.108, 05:12 0.112,
06:14 0.171, 07:14 0.102, 08:15 0.104, 09:15 0.106, 10:16 0.175. No
reopen; the due-row seam stays closed.

Standing question: unchanged from 10.316. The first wave on release
`b5648cebf` rebuilt no binary (all 9 digests identical to 08:15): the pin
move was the plan-only commit and changed no runtime bytes. Across the 27
control-adjusted waves on record since the payload fix, the 8 waves with
`N>=5000` read 0.087-0.117 total (mean 0.099), while the 19 with `N<5000`
read 0.089-0.175 (mean 0.130); the only three readings at or above the
0.17 single-wave bar were all low-N system-time noise (20:01 0.170 at
N=1201, user 0.072; 06:14 0.171 at N=3031, user 0.087; 10:16 0.175 at
N=1228, user 0.088) and were suppressed by the `N>=5000` clause, so the
bar needs no change. The surviving candidate remains the all-hit pass
itself (10.302); the golden differential contract for the Rust fold is
unchanged (`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the 12:15 wave (10.325 below landed 11:18 on `da45eac65`); the due-cohort rule stays closed unless a
wave reads >=0.17 total with N>=5000, two consecutive >=0.15 with N>=5000,
user slope >=0.15, or warm child user > 0.80.

### 10.325 The 11:18 wave lands GREEN on release `da45eac65`: control-adjusted total 0.079 (user 0.054) on N delta 13081 (2026-12-25)

The 11:18:18Z `rust-measurement` run is GREEN (exit 0) on release
`da45eac65` (the pin at run time, the 10:42 plan commit). All 9 binaries
checked, all digests identical to 10:16 (the plan-only commit changed no
runtime bytes), no drift/ahead/broken/dirty/unknown; `over: []`, no
disagree or raced readings. The wave guard read load1 5.55 (bar 16),
mem_available 20,064 MB, CPU/IO/memory PSI some avg10 2.47/0.08/0.0,
slice CPU full avg10 3.44, slice memory/IO PSI avg10 0.0/0.01, and
`quiet_wait_s` 0.0. Eighteenth consecutive completed hourly wave since
18:01; the previous seventeen are 18:01, 19:01, 20:01, 21:02, 22:03,
23:04, 00:05, 01:06, 02:08, 03:09, 04:10, 05:12, 06:14, 07:14, 08:15,
09:15 and 10:16.

Readings: senses `V=185761 N=13081 S=118934`, entries 36411, digest
`b7addcd101e4c181`; child `mishe-role-view` 1.187 user + 0.757 system =
1.944 CPU-s, peak 81,716 KB; reader 0.327; fold 2.271 CPU-s, elapsed
6.102 s. Genome `V=198842 N=0 S=118934`, entries 30367, digest
`d366372a65ac6124`; child 0.477 user + 0.430 system = 0.906 CPU-s, peak
75,372 KB; reader 0.197; fold 1.104 CPU-s, elapsed 1.177 s. Genome is
fully warm (`N=0`) and reads 0.477 child user, inside the 0.80 warm
bar with 1.68x headroom; senses is cold (`N=13081`) and judged by the
slope rule.

Control-adjusted slope against the genome row: `N` delta `13081-0=13081`;
user `(1.187-0.477)/13.081 = 0.054`, system `(0.757-0.430)/13.081 =
0.025`, total `(1.944-0.906)/13.081 = 0.079 ms/row`. This is a
`N>=5000` wave and all three slopes sit far under the rule's bars
(total 0.17, user 0.15), so the rule stays closed; it is the lowest
high-N total on record (previous high-N range 0.087-0.117). Against the
static 10.304 all-hit baseline (0.472 user + 0.433 system): user 0.055,
system 0.025, total 0.079. Genome warm child user 0.477 is well below
the 0.80 reopen bar. Trend of control-adjusted totals: 09:51 0.159,
11:54 0.130, 12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01
0.155, 20:01 0.170, 21:02 0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096,
01:06 0.107, 02:08 0.126, 03:09 0.162, 04:10 0.108, 05:12 0.112, 06:14
0.171, 07:14 0.102, 08:15 0.104, 09:15 0.106, 10:16 0.175, 11:18 0.079.
No reopen; the due-row seam stays closed.

Standing question: unchanged from 10.316. The first wave on release
`da45eac65` rebuilt no binary (all 9 digests identical to 10:16): the pin
move was the plan-only commit and changed no runtime bytes. Across the
28 control-adjusted waves on record since the payload fix, the 9 waves
with `N>=5000` read 0.079-0.117 total (mean 0.097), while the 19 with
`N<5000` read 0.089-0.175 (mean 0.130); the only three readings at or
above the 0.17 single-wave bar were all low-N system-time noise (20:01
0.170 at N=1201, user 0.072; 06:14 0.171 at N=3031, user 0.087; 10:16
0.175 at N=1228, user 0.088) and were suppressed by the `N>=5000`
clause, so the bar needs no change. The surviving candidate remains the
all-hit pass itself (10.302); the golden differential contract for the
Rust fold is unchanged
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the 12:15 wave; the due-cohort rule stays closed unless a
wave reads >=0.17 total with N>=5000, two consecutive >=0.15 with N>=5000,
user slope >=0.15, or warm child user > 0.80.

### 10.326 The 12:18 wave lands GREEN on release `044757b1b`: control-adjusted total 0.090 (user 0.060) on N delta 10264 (2026-12-25)

The 12:18:24Z `rust-measurement` run is GREEN (exit 0) on release
`044757b1b` (the pin at run time). All 9 binaries checked, all digests
identical to 11:18 (no runtime bytes changed), no
drift/ahead/broken/dirty/unknown; `over: []`, no disagree or raced
readings. The wave guard read load1 5.69 (bar 16), mem_available 19,904 MB,
CPU/IO/memory PSI some avg10 0.93/0.77/0.0, slice CPU full avg10 0.62,
slice memory/IO PSI avg10 0.0/0.82, and `quiet_wait_s` 0.0. Nineteenth
consecutive completed hourly wave since 18:01.

Readings: senses `V=188578 N=10264 S=118943`, entries 36412, digest
`38f4870aafd31609`; child `mishe-role-view` 1.067 user + 0.733 system =
1.800 CPU-s, peak 81,508 KB; reader 0.316; fold 2.116 CPU-s, elapsed
5.751 s. Genome `V=198842 N=0 S=118943`, entries 30368, digest
`3c474b2138a351f1`; child 0.456 user + 0.419 system = 0.875 CPU-s, peak
75,280 KB; reader 0.221; fold 1.096 CPU-s, elapsed 1.080 s. Genome is
fully warm (`N=0`) and reads 0.456 child user, inside the 0.80 warm
bar with 1.75x headroom; senses is cold (`N=10264`) and judged by the
slope rule.

Control-adjusted slope against the genome row: `N` delta `10264-0=10264`;
user `(1.067-0.456)/10.264 = 0.060`, system `(0.733-0.419)/10.264 =
0.031`, total `(1.800-0.875)/10.264 = 0.090 ms/row`. This is a
`N>=5000` wave and all three slopes sit far under the rule's bars
(total 0.17, user 0.15), so the rule stays closed. Against the static
10.304 all-hit baseline (0.472 user + 0.433 system): user 0.058,
system 0.029, total 0.087. Genome warm child user 0.456 is well below
the 0.80 reopen bar. Trend of control-adjusted totals: 09:51 0.159,
11:54 0.130, 12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01
0.155, 20:01 0.170, 21:02 0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096,
01:06 0.107, 02:08 0.126, 03:09 0.162, 04:10 0.108, 05:12 0.112, 06:14
0.171, 07:14 0.102, 08:15 0.104, 09:15 0.106, 10:16 0.175, 11:18 0.079,
12:18 0.090. No reopen; the due-row seam stays closed.

Standing question: unchanged from 10.316. The release `044757b1b` rebuilt
no binary (all 9 digests identical to 11:18): the pin move changed no
runtime bytes. The golden differential contract for the Rust fold is
unchanged
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the 13:20 wave (10.327 below); the due-cohort rule stays
closed unless a wave reads >=0.17 total with N>=5000, two consecutive
>=0.15 with N>=5000, user slope >=0.15, or warm child user > 0.80.

### 10.327 The 13:20 wave lands GREEN on release `ed39ebb24`: control-adjusted total 0.099 (user 0.067) on N delta 8871 (2026-12-25)

The 13:20:01Z `rust-measurement` run is GREEN (exit 0) on release
`ed39ebb24` (the pin at run time). All 9 binaries checked, all digests
identical to 12:18 (no runtime bytes changed), no
drift/ahead/broken/dirty/unknown; `over: []`, no disagree or raced
readings. The host was busy on the first guard read: `quiet_wait_s`
45.0, and the recorded final guard (within every bar) read load1 10.74
(bar 16), mem_available 18,376 MB, CPU/IO/memory PSI some avg10
12.68/2.28/0.2, slice CPU full avg10 8.96 (bar 10.0), slice memory/IO
PSI avg10 0.0/0.68. Twentieth consecutive completed hourly wave since
18:01.

Readings: senses `V=189971 N=8871 S=118952`, entries 36411, digest
`53405a888ba78d2c`; child `mishe-role-view` 1.064 user + 0.754 system =
1.818 CPU-s (children total 1.819), peak 81,640 KB; reader 0.318; fold
2.137 CPU-s, elapsed 5.230 s. Genome `V=198842 N=0 S=118952`, entries
30367, digest `efe33c1b8c82652a`; child 0.471 user + 0.473 system = 0.944
CPU-s (children total 0.943), peak 75,184 KB; reader 0.203; fold 1.147
CPU-s, elapsed 1.207 s. Genome is fully warm (`N=0`) and reads 0.471
child user, inside the 0.80 warm bar with 1.70x headroom; senses is cold
(`N=8871`) and judged by the slope rule.

Control-adjusted slope against the genome row: `N` delta `8871-0=8871`;
user `(1.064-0.471)/8.871 = 0.067`, system `(0.754-0.473)/8.871 =
0.032`, total `(1.819-0.943)/8.871 = 0.099 ms/row`. This is a
`N>=5000` wave and all three slopes sit far under the rule's bars
(total 0.17, user 0.15), so the rule stays closed even with the elevated
host CPU pressure noted above. Against the static 10.304 all-hit
baseline (0.472 user + 0.433 system): user 0.067, system 0.036, total
0.103. Genome warm child user 0.471 is well below the 0.80 reopen bar.
Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117,
13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02
0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107, 02:08 0.126,
03:09 0.162, 04:10 0.108, 05:12 0.112, 06:14 0.171, 07:14 0.102, 08:15
0.104, 09:15 0.106, 10:16 0.175, 11:18 0.079, 12:18 0.090, 13:20 0.099.
No reopen; the due-row seam stays closed.

Standing question: unchanged from 10.316. The release `ed39ebb24` rebuilt
no binary (all 9 digests identical to 12:18): the pin move changed no
runtime bytes. Across the 30 control-adjusted waves on record since the
payload fix (counting the 06:47 unknown-but-comparable release-race
sample), the 11 waves with `N>=5000` read 0.079-0.117 total (mean 0.096),
while the 19 with `N<5000` read 0.093-0.175 (mean 0.130); the only three
readings at or above the 0.17 single-wave bar were all low-N system-time
noise (20:01 0.170 at N=1201, user 0.072; 06:14 0.171 at N=3031, user
0.087; 10:16 0.175 at N=1228, user 0.088) and were suppressed by the
`N>=5000` clause, so the bar needs no change. The surviving candidate
remains the all-hit pass itself (10.302); the golden differential
contract for the Rust fold is unchanged
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the next hourly wave; the due-cohort rule stays closed
unless a wave reads >=0.17 total with N>=5000, two consecutive >=0.15
with N>=5000, user slope >=0.15, or warm child user > 0.80.

### 10.328 The 14:20 wave lands GREEN on release `fdb96316`: control-adjusted total 0.148 on N delta 1989, low-N noise (2026-12-25)

The 14:20:58Z `rust-measurement` run is GREEN (exit 0) on release
`fdb96316` (the pin at run time). All 9 binaries checked, all digests
identical to 13:20 (no runtime bytes changed), no
drift/ahead/broken/dirty/unknown; `over: []`, no disagree or raced
readings. The host was calm: `quiet_wait_s` 0.0 and the guard read load1
6.36 (bar 16), mem_available 18,422 MB, CPU/IO/memory PSI some avg10
1.87/0.5/0.0, slice CPU full avg10 0.74, slice memory/IO PSI avg10
0.0/0.04. Twenty-first consecutive completed hourly wave since 18:01.

Readings: senses `V=196853 N=1989 S=118970`, entries 36412, digest
`9c385da3845f53d1`; child `mishe-role-view` 0.692 user + 0.573 system =
1.265 CPU-s (children total 1.265), peak 81,364 KB; reader 0.313; fold
1.578 CPU-s, elapsed 2.776 s. Genome `V=198842 N=0 S=118970`, entries
30367, digest `4343a096d70144c9`; child 0.532 user + 0.439 system = 0.971
CPU-s (children total 0.971), peak 75,200 KB; reader 0.224; fold 1.195
CPU-s, elapsed 1.180 s. Genome is fully warm (`N=0`) and reads 0.532
child user, inside the 0.80 warm bar with 1.50x headroom; senses
carried only 1,989 new rows and is judged by the low-N reading.

Control-adjusted slope against the genome row: `N` delta `1989-0=1989`;
user `(0.692-0.532)/1.989 = 0.080`, system `(0.573-0.439)/1.989 =
0.067`, total `(1.265-0.971)/1.989 = 0.148 ms/row`. This is a `N<5000`
wave: total 0.148 sits inside the existing 0.093-0.175 low-N range and
both user (0.080) and warm child user (0.532) are far under their bars,
so the `N>=5000` gate keeps the rule closed. Against the static 10.304
all-hit baseline (0.472 user + 0.433 system): user 0.111, system 0.070,
total 0.181, again low-N system-time inflation. Trend of
control-adjusted totals: 09:51 0.159, 11:54 0.130, 12:55 0.117, 13:58
0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01 0.170, 21:02 0.143,
22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107, 02:08 0.126, 03:09
0.162, 04:10 0.108, 05:12 0.112, 06:14 0.171, 07:14 0.102, 08:15 0.104,
09:15 0.106, 10:16 0.175, 11:18 0.079, 12:18 0.090, 13:20 0.099, 14:20
0.148. No reopen; the due-row seam stays closed.

Standing question: unchanged from 10.316. The release `fdb96316` rebuilt
no binary (all 9 digests identical to 13:20): the pin move changed no
runtime bytes. The golden differential contract for the Rust fold is
unchanged
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the next hourly wave; the due-cohort rule stays closed
unless a wave reads >=0.17 total with N>=5000, two consecutive >=0.15
with N>=5000, user slope >=0.15, or warm child user > 0.80.

### 10.329 The 15:22 wave lands GREEN on release `9939ea923`: control-adjusted total 0.139 on N delta 904, low-N noise (2026-12-25)

The 15:22:18Z `rust-measurement` run is GREEN (exit 0) on release
`9939ea923` (the pin at run time). All 9 binaries checked, all digests
identical to 14:20 (no runtime bytes changed), no
drift/ahead/broken/dirty/unknown; `over: []`, no disagree or raced
readings. The host was calm: `quiet_wait_s` 0.0 and the guard read load1
6.89 (bar 16), mem_available 19,367 MB, CPU/IO/memory PSI some avg10
0.68/0.41/0.0, slice CPU full avg10 0.41, slice memory/IO PSI avg10
0.0/0.05. Twenty-second consecutive completed hourly wave since 18:01.

Readings: senses `V=197939 N=904 S=118994`, entries 36409, digest
`591527de72a89da6`; child `mishe-role-view` 0.536 user + 0.479 system =
1.015 CPU-s (children total 1.015), peak 81,288 KB; reader 0.241; fold
1.256 CPU-s, elapsed 2.025 s. Genome `V=198843 N=0 S=118994`, entries
30365, digest `b582b2ab788c0cd5`; child 0.492 user + 0.397 system = 0.889
CPU-s (children total 0.889), peak 75,352 KB; reader 0.201; fold 1.091
CPU-s, elapsed 1.080 s. Genome is fully warm (`N=0`) and reads 0.492
child user, inside the 0.80 warm bar with 1.63x headroom; senses carried
only 904 new rows and is judged by the low-N reading.

Control-adjusted slope against the genome row: `N` delta `904-0=904`;
user `(0.536-0.492)/0.904 = 0.049`, system `(0.479-0.397)/0.904 =
0.091`, total `(1.015-0.889)/0.904 = 0.139 ms/row`. This is a `N<5000`
wave: total 0.139 sits inside the existing 0.093-0.175 low-N range and
both user (0.049) and warm child user (0.492) are far under their bars,
so the `N>=5000` gate keeps the rule closed. Against the static 10.304
all-hit baseline (0.472 user + 0.433 system): user 0.071, system 0.051,
total 0.122. Trend of control-adjusted totals: 09:51 0.159, 11:54 0.130,
12:55 0.117, 13:58 0.103, 15:58 0.097, 18:01 0.089, 19:01 0.155, 20:01
0.170, 21:02 0.143, 22:03 0.095, 23:04 0.104, 00:05 0.096, 01:06 0.107,
02:08 0.126, 03:09 0.162, 04:10 0.108, 05:12 0.112, 06:14 0.171, 07:14
0.102, 08:15 0.104, 09:15 0.106, 10:16 0.175, 11:18 0.079, 12:18 0.090,
13:20 0.099, 14:20 0.148, 15:22 0.139. No reopen; the due-row seam stays
closed.

Standing question: unchanged from 10.316. The release `9939ea923` rebuilt
no binary (all 9 digests identical to 14:20): the pin move changed no
runtime bytes. The golden differential contract for the Rust fold is
unchanged
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the next hourly wave; the due-cohort rule stays closed
unless a wave reads >=0.17 total with N>=5000, two consecutive >=0.15
with N>=5000, user slope >=0.15, or warm child user > 0.80.

### 10.330 The 16:23 wave lands GREEN on release `2430d66ff`: control-adjusted total 0.107 on N delta 9342, no trigger (2026-12-25)

The 16:23:08Z `rust-measurement` run is GREEN (exit 0) on release
`2430d66ff` (the pin at run time). All 9 binaries checked, all digests
identical to 14:20 (no runtime bytes changed), no drift/ahead/broken/dirty/unknown; `over: []`, no disagree or raced readings.

Readings: senses `V=188597 N=10246 S=119006`, entries 36409, digest
`cad8f5c58d0d4d1c`; child `mishe-role-view` 1.088 user + 0.806 system =
1.893 CPU-s (children total 1.893), peak 81,760 KB; reader 0.270; fold
2.163 CPU-s, elapsed 5.589 s. Genome `N=0` warm; senses carried 10,246 new
rows so the wave reads at N>=5000 and the gate is open.

Control-adjusted slope against the genome row: `N` delta `10246-0=10246`;
user `(1.088-0.492)/10.246 = 0.058`, system `(0.806-0.397)/10.246 =
0.040`, total `(1.893-0.889)/10.246 = 0.098 ms/row`. Against the static
10.304 all-hit baseline (0.472 user + 0.433 system): user 0.060, system
0.037, total 0.097 ms/row. Trend of control-adjusted totals continues
down (0.139 -> 0.097). None of the reopen triggers fire: total 0.097 is
below 0.17 with N>=5000, not two consecutive >=0.15, user slope 0.058 is
below 0.15, and warm genome child user is 0.492 below 0.80. The due-row
seam stays closed.

Standing question: unchanged from 10.316. The release `2430d66ff` rebuilt
no binary (all 9 digests identical to 14:20): the pin move changed no
runtime bytes. The golden differential contract for the Rust fold is
unchanged (`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus the live role-cache digest equality, met on both roles here). Next
measurement: the next hourly wave (~17:20Z); the due-cohort rule stays
closed unless a wave reads >=0.17 total with N>=5000, two consecutive
>=0.15 with N>=5000, user slope >=0.15, or warm child user > 0.80.

### 10.331 A calm-host profile of the installed all-hit role-view, and the empty-pending guard refuted (2026-12-25)

Host gate opened at 23:05Z (memory PSI some/full avg10 0.00, 19-20 GB
available, load 6.9 on 16 CPUs), so this wake took the all-hit-pass
measurement earlier wakes deferred. A scratch snapshot of the live home
(`/var/tmp/rp-ab-20261225/`: tape 308 MB, records copied, split store
559 MB) was warmed for the first 20 MB slice: one old-binary pass refreshed
the copied records' identities (19,042 N on the first pass, decisions
`25462/0/11365` and `view_digest=3b95bc3776f2247e` on the second), matching
the `--size 20000000` profile shape of 10.246-10.264. All arms restored the
same warmed store before running; the first-line output was identical.

- Installed `fd07696e` (source `dd5563e11`), 20 MB all-hit slice: verify
  489 ms, fold 14 ms, digest 4.5 ms, wall 0.6 s; paired callgrind
  **829,950,571 Ir**. Profile self cost: `sqlite3VdbeExec` 176.8M (21.3%),
  `role_view::main` 84.4M (10.2%), `Store::row` 80.1M (9.7%), `Pass::entry`
  53.4M (6.4%), `sqlite3_column_value` 48.9M (5.9%), scan map `insert` 20.1M
  (2.4%), `from_utf8` 17.2M (2.1%), `Lines::next` 15.8M (1.9%), map
  `reserve_rehash` 15.5M (1.9%), `addressed` 14.6M, `FastLines::next_line`
  13.5M, `first_line` 13.1M, `stamp_verdict` 11.7M. The store scan remains
  roughly half of the run; the fold side is split across small items now.
- Candidate: guard `self.pending.get(digest)` behind
  `!self.pending.is_empty()` so an all-hit pass does not probe the pending
  map per reference (it currently hashes the 64-byte digest key through
  SipHash even when the map is empty). Paired callgrind on the same warmed
  store: 829,950,571 vs **829,745,181 Ir, only 205,390 Ir (0.025%) less** —
  hashbrown's empty-table lookup is already near-free here, so the
  per-reference SipHash cost is not paid on an empty map. Below the ~2% bar;
  not delivered, scratch tree left outside the checkout. `view_digest` and
  decisions unchanged.
- Also noted: the retained hourly history has 17:20-22:30Z rows but the
  plan's wave record stops at 10.330 (16:23Z); the wall recorded the 22:30
  reading.

Standing question: unchanged. The golden differential contract is the same
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus identical first-line `view_digest` and `decisions=` split on the same
warmed store). Next candidates, in the profile's order: reduce the store
scan's VDBE + per-column cost (the `verified` metadata table is small now
that payloads are split out; narrowing columns when `want_kind` is false
was not yet paired after the split), or the `Store::row` map lookup share;
the fold's remaining items are each below the 2% bar. Re-run paired
callgrind on a quiet host with `/var/tmp/rp-ab-20261225/` (store.slice is
the warmed all-hit store for the 20 MB slice).

### 10.332 The kind-decode skip is refuted: UTF-8 validity is part of the row type rule (2026-12-26)

A prior wake left an uncommitted edit to `rust/mishe-records/src/store.rs`
that skipped `std::str::from_utf8` on the `kind` column (and the
`sqlite3_value_text`/bytes read) whenever `want_kind` is false, keeping a
NULL or non-TEXT kind a miss. That edit is refuted by the crate's existing
contract test `store::tests::raw_scan_matches_safe_reader_on_the_type_rule`:
it inserts `CAST(x'80' AS TEXT)` as `kind` and asserts `Kind::Missing` and
`rows.len()==5` for **both** `want_kind=true` and `false`, and asserts the
point path and the scan path return the same outcome per digest. A TEXT
kind with invalid UTF-8 is a miss in the type rule (it would fail Python
`sqlite3`'s UTF-8 decode of that column), so validation cannot be skipped
just because the role view discards the value. The audit checked every
column cost: `from_utf8` self cost is 17.2M Ir / 2.1% in 10.331, so the
edit could only have saved at most that while breaking the contract.
- Running `cargo test --manifest-path rust/mishe-records/Cargo.toml` with
  the edit showed 12 passed / 1 failed, the failure at
  `raw_scan_matches_safe_reader_on_the_type_rule` (panicked on the
  `invalid_kind` `Kind::Missing` assertion with `want_kind=false`).
- Reverted the working tree (`git checkout -- rust/mishe-records/src/store.rs`);
  `mishe-records` (13/13) and `mishe-role-view` (10/10) tests pass on the
  clean tree. No runtime bytes changed, no commit beyond this note.

Standing question: unchanged. The store scan remains the main seam
(10.331); the remaining ~48.9M Ir `sqlite3_column_value` and 35.6M Ir
scan-map insert/rehash are the next measurable candidates, but narrowing
columns when `want_kind` is false cannot skip the `kind` column's type
and UTF-8 rule. Golden differential contract unchanged
(`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
plus identical first-line `view_digest` and `decisions=` split on the same
warmed store).
### 10.333 The fold's per-entry candidate string is gone: stack SeqKey saves 1.8% Ir / 11% warm CPU (2026-12-26)

The 01:41Z callgrind of the full live fold (3.689B Ir) put
`alloc::fmt::format_inner` at 108.6M Ir (2.9%) plus 79M realloc/free churn
from 103,266 `format!("chat.log {seq} {source}")` candidate keys built in
`fold_entry` (one per non-seed entry, one per seed yield) and dropped on the
next comparison. Within `row.sources` the source is the bucket key and
`row.yield_` only ever holds `source == "seed"`, so Python's
`f"chat.log {seq} {source}"` comparison reduces inside each bucket to the
decimal digits of `seq` compared as bytes: the shorter digit string is
smaller (its next byte is the space in the formatted string, below `'0'`),
which is exactly `&[u8]::cmp`. `SeqKey` holds the digits in a stack
`[u8; 20]` (u64 max) with a slice `Ord`; no allocation per entry.

Measured on the warmed full 308 MB scratch store
(`/var/tmp/rp-ab-20261225/home`), baseline = HEAD source built to
`/var/tmp/rp-ab-20261225/role-view-base`, new = same tree + this edit
(`role-view-seqkey`):

- Paired callgrind (`senses --home home`, same `view_digest=836412e4e9b21970`,
  `verified=198851`, entries=317957): baseline 3,647,481,459 Ir ->
  3,582,428,427 Ir, -65.05M Ir (-1.78%), and the new run carried 66 extra
  `New` cache decisions (more work, not less), so the saving at equal state
  is at least this.
- Warm wall/CPU (`/usr/bin/time -f "%U %S %e %M"`, repeated after the
  store's replay records settled): baseline 0.47 user + 0.42 system =
  0.89 CPU-s at 80,980 KB RSS; new 0.41 + 0.38 = 0.79 CPU-s at 81,364 KB RSS
  (~11% CPU on the same digest).
- `cargo test --release --locked --offline --manifest-path
  rust/mishe-role-view/Cargo.toml`: 11/11 pass, including the new
  `seq_key_orders_like_the_formatted_candidate_string` cross-check against
  the formatted string on prefix and boundary sequences (0, 9, 10, 99, 100,
  999, 1000, 1234, 9999, 10000, 123456, u64::MAX). Golden differential
  `tests/test_feed.py` passes against the new binary with the same
  `view_digest` and stream.

Standing question: the fold's formatting allocation seam is now retired.
Remaining candidates on the warm child: `role_view::main`'s own 733.7M Ir
(19.9%, mostly the inline fold loop/`Pass::entry` call frame),
`Pass::entry` 511M (13.9%), the store scan (`sqlite3VdbeExec` 177M, 4.8%)
and the `newfstatat` floor (199,498 syscalls, mandated by the per-reference
identity check). Next wake: get a clean callgrind_annotate breakdown of the
new binary's top self lines and pick the next >=2% seam; no seam below 2%
is worth a patch. Commit: this section plus the `SeqKey` edit; the ordinary
delivery path will carry the binary to the pin.

### 10.334 The role fold allocates only for the entries it keeps: -153M Ir (4.2%) and -30 MB RSS (2026-12-26)

The callgrind_annotate breakdown of the delivered SeqKey binary
(`cg2.seqkey2`, 3,582,428,427 Ir) put the allocator at ~15-20% of the run:
`__rdl_alloc` 1,089,926 calls / 1,090,738 frees (`malloc` 48.0M Ir,
`_int_malloc` 42.3M, `free` 30.5M, `_int_free` 62.9M self), and 66,841
`__rdl_realloc` calls (132.9M inclusive, of which 48,159 realloc copies in
`memcpy` = 95.9M). Cause: `frame_one` built owned `timestamp`, `source` and
`body` Strings (body starting at 1 KB and growing) for all 317,957 tape
entries, while the fold keeps only the 36,412 view entries (`view=36412`,
`control=36311`); `row.sources.insert(e.source.clone(), ..)` also cloned the
key String on every better entry (83,383 inserts over 82 unique keys).

Change (`rust/mishe-role-view/src/main.rs`):
- `frame_one` now fills a borrowed `Frame<'a>` over the reusable header
  `line` buffer and one reusable `body` String; the allocating `utf8` helper
  is deleted in favour of the borrowing `text` validator.
- `fold_entry` takes `&Frame`, and only when an entry is kept copies it into
  the owned `Entry` inserted in `row.held`. `addressed` takes `&Frame`.
- `row.sources` updates an existing bucket in place through `get_mut`; the key
  String is cloned only on a first insertion (`None`).
- Unit tests updated for the borrowed `Frame`; 11/11 pass. The new `Entry`
  copy-on-keep path is the only allocation per kept entry.

Paired callgrind on the same warmed all-hit store
(`/var/tmp/rp-ab-20261225/home`, a fresh `store.warm3` restored before each
arm; both commands `./role-view-<arm> home/chat.log senses --home home`):
- baseline (`6c2f82ed5` source) 3,647,483,395 Ir, `view_digest=836412e4e9b21970`,
  `verified=198851`, decisions `198851/0/119106`;
- new (`role-view-reuse`) **3,494,063,716 Ir, -153.42M Ir (-4.21%)**, same
  `view_digest`, same `verified=198851`, same view counts, decisions
  `198785/66/119106` (66 extra New cache decisions, i.e. extra work, so the
  saving at equal state is at least this).
- Warm `/usr/bin/time` (store restored each rep): peak RSS 80,556-80,768 KB ->
  50,588-50,684 KB (-30 MB); CPU-s 0.90-1.20 -> 0.95-0.99 on a noisy host
  (other wakes active), so the Ir delta is the measurement; RSS is the stable
  side effect of no longer allocating a 1 KB body for the 88% dropped entries.
- Golden differential contract:
  `tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
  passes against the new binary (`MISHE_ROLE_VIEW_BIN=.../role-view-reuse
  PYTHONPATH=src`), 1 passed.

Standing question: the per-entry allocation/realloc seam is now retired; the
fold's remaining big self items (`role_view::main` / `Pass::entry` / `addressed`
/ `first_line`) need a fresh annotate on this binary. Next candidates in the
profile order: `addressed` 116.5M + `first_line` 106.4M (first_line scans every
body's first line 551k times, ~3% each), and the `Store::row` 94.2M +
`sqlite3_column_value` 48.9M scan cost. Commit: this section plus the
`Frame`/reuse edit; the ordinary delivery path carries the binary to the pin.

### 10.335 The role-view binary is installed again: pin delivery does not build bootstrap crates; rust-measurement GREEN (2026-12-26)

`rust-measurement` turned RED on the pin move past `6c2f82ed5`: the check
reported `mishe-role-view/mishe-records source differs between install
dd5563e1 and release 6c2f82ed`. The installed `SITE_HOME/bin/mishe-role-view`
was still the `dd5563e1` binary (sha256 `fd07696e`, 2026-12-24T01:57Z), while
the release already carried the `SeqKey` change (`6c2f82ed5`, 10.333) and the
borrowed-`Frame`/reused-body change (`85d3cfec0`, 10.334). The previous wall's
claim that "the ordinary delivery timer carries the binary to the pin" was
wrong: the delivery timer moves `runtime/current` and the release tree, but
the bootstrap Rust binaries are built and installed by
`tools/install-rust-binaries.sh` (or an equivalent scoped build + install);
`mishe-role-view` is not component-managed, so `rust-measurement` compares its
install commit with the release's `rust/mishe-role-view` and `rust/mishe-records`
sources.

Repair, in order:
- Confirmed `rust/mishe-role-view` and `rust/mishe-records` source at clean HEAD
  `a9e43deca` is identical to `85d3cfec0` (`git diff 85d3cfec0..HEAD` empty).
- Built `mishe-role-view` release locked offline under a 2G/200% cgroup + nice 19
  into `/var/tmp/rp-base-target-20261226`: sha256 `cea577ef348f...`, identical
  to the prior wake's A/B `role-view-reuse` binary. Crate tests 11/11 pass.
- Backed up the old binary and install record as `.prev-<epoch>` and installed
  the new bytes with install record `source_commit=a9e43deca`, `source_dirty=false`.
  Golden differential
  `tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
  passed against the installed binary; `binary_provenance` reported 9 checked,
  drift/broken/dirty/ahead empty and unknown null.
- Ran the canonical producer unit (`systemctl --user start --wait
  mishe-producer-rust-measurement.service`): **GREEN** at 04:50Z, views equal,
  cache hit. Senses 0.261 reader + 1.175 children = 1.436 CPU-s, child peak
  **51,016 KB** (was 81,288 KB before 10.334, confirming the -30 MB RSS
  reduction on the delivered binary); genome 0.270 + 0.966 = 1.236 CPU-s,
  child peak 50,004 KB.

Process correction for future Rust commits: build and install the affected
bootstrap crate in the same wake as the edit (or before yielding), because the
pin delivery alone leaves installed bytes at the old source and turns
`rust-measurement` RED. The hourly detector catches a missed install within its
next run; the resolver is rust-plan.

Also this wake: recorded fix-or-revert dispositions on all 11 rust-plan-owner
review findings that the `review-backlog` duty named (`review-04beee4c0401`
through `review-f81d6f23abc6`); every named defect is fixed downstream at HEAD
and the targeted tests passed (273 tests across rust-measurement/route-burn/
network-guard/fleet-budget/fleet-view, plus map_render prior, plant_view
final_answer and wake_waste prose selections). The review-backlog reader now
reports zero unresolved findings for owner rust-plan.

Standing question: the delivery catch-up is closed; next wake starts from the
delivered `85d3cfec0` bytes (4.2% Ir / 30 MB RSS better) and annotates the fresh
binary for the next seam: `role_view::main` / `Pass::entry` / `addressed` +
`first_line`, then the `Store::row` + `sqlite3_column_value` scan. Golden
differential contract unchanged.

### 10.336 Refuted: a single-occurrence byte fast path in `Pass::entry` costs +0.5G Ir (2026-12-26)

Hypothesis: since the `[record]` prefilter only skips bodies with no literal
prefix, the ~60% of bodies containing it still run `Lines::next` + `lstrip` +
`starts_with` over every remaining line; a byte-level backward scan when the
prefix occurs exactly once should remove that scan.

Change tried and reverted: `pytxt::single_reference_scan` classified a body with
one literal `[record]` by scanning back over ASCII whitespace/Python line breaks
and checking a fixed 158-byte reference line; `Pass::entry` called it and fell
back to the line loop on any ambiguity. The differential unit test
(`single_reference_scan_agrees_with_the_line_scan`, 23 fixtures) passed, as did
`tests/test_mishe_records_verify.py`, `tests/test_feed_records.py` and the
role-view golden digest (54 passed).

Paired callgrind on the warmed `/var/tmp/rp-ab-20261225` store (restored from
`store.warm4` before each arm; both arms `view_digest=836412e4e9b21970`, same
view/verified counts; stored rows sat on the digest-spread expiry boundary, so
the second arm saw 260 extra New rows, which by itself is ~0.18G Ir):

- old (`cea577ef`): 3.800G Ir; `<Pass>::entry` 511.0M (13.45%), `pytxt::Lines
  next` 91.6M, `memchr::Three::find_raw_avx2` 95.2M.
- new: 4.626G Ir; `<Pass>::entry` **924.9M (19.99%)** plus non-inlined
  `pytxt::classify_reference_line` **278.2M (6.01%)** — about +0.5G Ir in the
  seam alone even after crediting the removed line-scan symbols (~187M).

Cause: the fast path adds a second full `contains("[record]")` scan of the
remainder for every reference body, and the extra classification overhead was
not offset on real bodies. Reverted (`git checkout -- rust/mishe-records/src/
{lib,pytxt}.rs`); HEAD source matches the installed binary again, so no
reinstall was needed. Evidence: `/var/tmp/rp-ab-20261225/cg5.{old,new}`.

Standing question: `Pass::entry`'s per-line scan appears cheap in practice; do
not retry a byte-level replacement. Next candidate from the cg3 profile is
`role_view::main` (14.5%) or `Store::row` + `sqlite3_column_value` (4.1%), each
needing a clean paired A/B against an identical warm store with no expiry drift
(e.g. run both arms from one process-freeze or compare per-call Ir from
callgrind_annotate).

### 10.337 Fused header-stamp parse in `mishe-role-view` saves 1.81% total Ir (2026-12-26)

Profile cg5.old showed `stamp_verdict` 101.1M (2.66%) plus `parse_stamp` 38.5M
(1.01%) called back to back: `frame_one` validated the canonical header stamp
and `fold_entry` re-parsed the same string. `parse_framed_stamp` fuses shape,
range and `Stamp` construction in one fixed-width pass (length-dispatch on
20 or 22..=27 bytes, dot pinned at index 19, no position scan, branch-light
digit decode) and returns `Option<Result<Stamp, ()>>`, preserving the
`malformed header` (None) vs `invalid timestamp` (Some(Err)) split. `Frame`
carries `stamp: Option<Stamp>`; `fold_entry` reads it instead of re-parsing.
`stamp_verdict` stays as a wrapper and the exhaustive
`timestamp_in_range_matches_the_slicing_version` test now also asserts the
parsed fields equal `parse_stamp`.

Paired warm-store callgrind (store.warm6: all rows' `verified_at` reset to the
run time, so both arms hit `decisions=198851/0/119106` and
`view_digest=836412e4e9b21970`; files `/var/tmp/rp-ab-20261225/cg8.{old,new}`):
- old `cea577ef`: 3,465,421,218 Ir; `stamp_verdict` 101.1M + `parse_stamp`
  38.5M.
- new: 3,402,761,784 Ir; `parse_framed_stamp` 72.5M, `main` +4.0M.
- Net **-62.66M Ir (-1.81%)** with identical view digest and decision split;
  crate tests 11/11.

Caution for future A/B: `store.warm4` had aged past the 3-6h digest-spread
`hit_max_age` by 07:32Z, so an unrestored-store pair drifts by tens of
thousands of New rows (sha256 re-verify, ~55G Ir); refresh `verified_at` in a
copy before both arms. The first attempt without the fixed-width dispatch was
*slower* (133.9M in `parse_framed_stamp`, only -1.2M total), so the fast
length dispatch is the part that pays.

Standing question: next candidate from the fresh profile is `role_view::text`
(261M, 7.5%) or `addressed`+`first_line` (223M, 6.4%); `text` scans 295 MB of
body text per fold through `bytes.is_ascii()`.

### 10.338 The ASCII tail loop was 55% of `role_view::text`; an overlapping last block saves 159.6M Ir (8.03%) (2026-12-26)

Two candidates were tested against the delivered `cbe01998` binary on the full
308 MB tape (same argv `home/chat.log senses --view`, no `--home` so the pair
has no store-age drift; files `/var/tmp/rp-ab-20261226/cg.{old,tail}.out`):

1. **Refuted: validate the assembled body once per entry.** Collecting body
   lines raw in a `Vec<u8>` and calling `text()` after the terminator cut calls
   from 2.28M to 1.26M but was **+17.4M Ir slower** (1,988.2M -> 2,005.6M):
   `text` self fell only 13.4M (261.4M -> 248.0M) while
   `simdutf8::validate_utf8_compat` rose 22.9M -> 58.4M (+35.4M). Per-line
   dispatch only decodes the 5.05% non-ASCII lines; per-body decoding sends all
   of the 6.82% entries that contain one through the decoder. The tape's
   1,641,854 body lines average ~168 bytes, 317,957 entries average ~868 bytes;
   error precedence on doubly-malformed entries also changes. Reverted, not
   committed.

2. **Kept: replace std's scalar tail with one overlapping SSE2 block.**
   `valgrind --dump-instr=yes` on a 20 MB slice (`cgi.new.out`) showed the
   64-byte SSE2 block loop of `text()` was only 21% of its self Ir while the
   scalar remainder loop (`len % 64` bytes at ~5 Ir/byte) was **55%**. On
   x86_64 `is_ascii_bytes` now scans full 64-byte blocks and re-checks the
   last partial block with one unaligned 64-byte load (slices < 64 bytes still
   use std's `is_ascii`). New side `/var/tmp/rp-ab-20261226/cg.tail.out`:
   1,828,544,466 Ir against 1,988,187,965 (**-159.64M, -8.03%**); `text` self
   261.4M -> 27.6M and `main` self 504.5M -> 578.6M because the helper inlines
   into the caller (net = the difference). `--view` is byte-identical
   (sha256 `a266e2e54...`), `view_digest=836412e4e9b21970` unchanged (the same
   digest the warm-store `--home` pair prints). `cargo test --release --locked`:
   12 passed, including `ascii_bytes_matches_std_at_every_length_and_offset`
   (all lengths 0..=200, high byte at start/middle/end, multibyte at every pad
   0..130). Commit `30187697f`.

Host: MemAvailable 20-21 GB, memory PSI avg10 0.00, slice cpu.pressure full
avg10 1.57-6.72 against the 10.0 bar (10.180); `host-load-headroom` GREEN.
Builds ran under `systemd-run --user --scope -p MemoryMax=1G -p CPUQuota=80%`
with `nice -n 19`, `--jobs 1`, target dir `/var/tmp/rp-base-target-20261226`
outside the checkout; each rebuild took ~2 s.

Standing question: next candidate from the fresh profile is `main` (578.6M,
inlined header/body checks), `addressed`+`first_line` (223M, 6.4%) and
`Pass::entry` (511M, 15%); `text` itself is now 27.6M. The 2.28M `text` calls
remain mostly header fields (seq 20B, ts ~20-27B, src) on std's short-slice
word loop; test whether the header fields can be checked without a general
UTF-8 call (seq is digits, `parse_framed_stamp` could take bytes, `valid_role`
already bounds source bytes) before touching `addressed`/`first_line`.

### 10.339 The 10.338 binary is installed and observed live: rust-measurement GREEN on the delivered bytes (2026-12-26)

The 10.338 commit `30187697f` was committed but not built or installed, so the
installed `SITE_HOME/bin/mishe-role-view` was still `cbe01998` (source
`b9954356`, 07:45Z). This wake closed that gap: built the crate from clean HEAD
`a4df886b2` (source identical to `30187697f`; cached release output,
sha256 `f18a87518102...`, same bytes as the 10.338 A/B new arm), ran
`cargo test --release --locked` (12/12), backed up the old binary and install
record as `.prev-20261226T1144Z`, installed the new bytes with
`source_commit=a4df886b2`, `source_dirty=false`, and confirmed the golden
contract `tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
passes against the installed binary.

Ran the canonical producer unit (`systemctl --user start --wait
mishe-producer-rust-measurement.service`): **GREEN** at 11:46Z, both views
equal, cache hit. Senses 0.262 reader + 0.987 children = **1.249 CPU-s**,
child peak 51,136 KB, 36410 entries; genome 0.215 + 0.873 = **1.089 CPU-s**,
child peak 50,124 KB, 30365 entries. This is one unpaired live sample, so it
does not measure the -8.03% instruction drop on its own; the paired callgrind
result in 10.338 is the measured effect. The previous sample (10.335/10.337
era) read 1.888 and 0.803 CPU-s, confirming live timing noise swamps the
predicted few-percent Ir change on a single pair.

Fresh profile of the delivered bytes (`/var/tmp/rp-ab-20261226/cg.tail.out`,
full 308 MB tape): `main` 578.6M (31.6%), `__memcpy_avx_unaligned_erms` 271.5M
(14.9%), `FastLines::next_line` 125.5M (6.9%), `addressed` 116.5M + `first_line`
106.4M (12.2% together), `parse_framed_stamp` 72.5M (4.0%), `text` 27.6M (1.5%).

Standing question: the next seam is `addressed` + `first_line` (223M, 12.2%)
or the 271M of memcpy; the header-field `text` calls now cap at ~28M total and
are not worth a separate change. Golden differential contract unchanged (view
digest `836412e4e9b21970`, byte-identical `--view`).

### 10.340 SSE2 `first_line`, one call per entry, byte `natural_alt`: -125M Ir (6.83%) (2026-12-26)

Instruction-level profile of the delivered `f18a8751` binary on the 20 MB slice
(`/var/tmp/rp-ab-20261226/cgi2.out`, 188.1M Ir) showed:
- `first_line` (13.05M, 6.9%) spent ~16 Ir per 8-byte SWAR word, with the
  line-break candidate resolved byte by byte after the flagged word.
- `addressed` (14.56M, 7.7%) spent 12.1M self in the inlined `natural_alt`
  char loop (264,210 iterations = 7.17 per entry, ~20 Ir/char).
- Tape slice shape: 32,317/36,826 entries (87.8%) have source `seed`
  (`seed observation` is 75% of entries); seed first lines average 27.5 bytes,
  non-seed 64.3. For source `seed`, `me == source`, so `natural_names` compared
  the same prefix twice; `fold_entry` and `addressed` each called `first_line`
  on the same seed body.

Change (`2a9535822b`, `rust/mishe-role-view/src/main.rs`):
- x86_64 `first_line` scans 16 bytes per `_mm_cmplt_epi8(v, 0x20)` signed
  compare (it catches bytes < 0x20 and 0x80..0xff), finds the first candidate
  with `movemask.trailing_zeros()`, and re-checks the final partial block with
  one overlapping 16-byte load; SWAR remains only on non-x86_64. Candidate
  non-break controls and non-ASCII scalars fall through to the exact scalar
  loop, so the break set is unchanged.
- `fold_entry` computes `first_line(body)` once per entry and passes it into
  `addressed`.
- `natural_alt` matches ASCII literal bytes directly (`match_ignore_case`,
  `skip_py_space`, byte recipient/lookahead scans) and falls back to the char
  path on any high bit; `natural_names` skips the duplicate `Some(me)` prefix
  when `me == source`.

Paired callgrind on the full 308 MB tape (`/var/tmp/rp-ab-20261225/home/chat.log
senses --view`, no `--home` so no store-age drift; `/var/tmp/rp-ab-20261226/
cg.add.{old,new}`):
- old `f18a8751`: 1,828,544,114 Ir; new: 1,703,575,736 Ir = **-124.97M
  (-6.83%)**. `--view` output sha256 `a266e2e5…` identical for both arms (same
  `view_digest`). Crate tests 12/12 pass, including extended break offsets
  0..=40 and non-break controls across the 16-byte block.
- New profile: `main` 591.9M, `match_ignore_case` 45.7M, `addressed` 30.4M,
  `natural_alt` 17.6M; `first_line` is inlined; total `addressed` family
  93.7M vs 116.5M before.

Installed `d5ac975d…` from clean HEAD under 1G/80% cgroup + nice 19, kept old
binary/record as `.prev-20261226T1238Z`; golden contract
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
passes against the installed binary. Live producer
`mishe-producer-rust-measurement.service` **GREEN** at 12:34Z, both views equal,
cache hit: senses 0.253 + 0.82 = 1.073 CPU-s / 50,820 KB / 36,411 entries;
genome 0.239 + 0.874 = 1.112 CPU-s / 50,068 KB / 30,364 entries (one unpaired
live sample; the measured effect is the paired callgrind).

Standing question: next seam is the 271.5M `__memcpy_avx_unaligned_erms`
(15.9%) or the 93.7M remaining `addressed` family (`match_ignore_case` still
45.7M; inlining it or caching the source prefix compare is the next candidate)
and `FastLines::next_line` 125.5M (7.4%) plus its memchr calls (~62M). Golden
differential contract unchanged (view digest `836412e4e9b21970`, byte-identical
`--view`).

### 10.341 Inline AVX2/SSE2 newline scan in `FastLines::next_line`, drop `memchr`: -66.3M Ir (3.89%) (2026-12-26)

Profile `cg.add.new` showed `FastLines::next_line` 125.5M plus memchr layers
186.2M (`One::find_raw_avx2` 106.8M, `find_raw` 32.0M, `memchr_raw::find_avx2`
36.5M, slice `memchr_aligned` 10.9M) = 311.7M (18.3%) over 2.28M lines
(~137 Ir/line on 135-byte average lines); all memchr calls came from
`next_line` (callgrind `--tree=caller`).

Change (`bd7cd8dbb`, `rust/mishe-role-view/src/main.rs`, `Cargo.toml`,
`Cargo.lock`, `CONTRACT.md`):
- Replaced `memchr::memchr` with a hand-written `find_newline`: lines < 32
  bytes (body terminators) use an inline scalar loop; longer lines use AVX2
  (`#[target_feature(enable = "avx2")]`, selected by the cached std
  `is_x86_feature_detected!` check) with an overlapping final block; SSE2 is
  the x86_64 baseline fallback, scalar elsewhere. The last partial block
  re-checks positions `>= i` so bytes already scanned are not re-reported.
- Removed `memchr` from this crate's dependencies (still a dep of
  `mishe-records`); updated the CONTRACT.md memory note.
- New differential test `find_newline_matches_position_at_every_offset`:
  lengths 0..=100 with and without a newline at every offset, boundary
  lengths 16/17/31/32/33/47/48/63/64/65/96/130, and scalar/SSE2/AVX2 all equal
  to `slice::position`. 13/13 crate tests pass `--release --locked --offline`.

Paired callgrind on the full 308 MB tape (`/var/tmp/rp-ab-20261225/home/chat.log
senses --view`; `/var/tmp/rp-ab-20261226/cg.nl.{old,new}`):
- old `d5ac975d`: 1,703,464,436 Ir; new `c37bda27`: 1,637,161,854 Ir =
  **-66.30M (-3.89%)**. `--view` byte-identical (sha256 `a266e2e5…`, same
  `view_digest=836412e4e9b21970`).
- New profile: `next_line` 132.4M + `find_newline_avx2` 102.0M = 234.4M vs
  311.7M; the compiler inlined the SSE2 fallback into `next_line`.

Installed `c37bda27…` from clean HEAD `bd7cd8dbb` under 1G/80% cgroup +
nice 19, old binary/record kept `.prev-20261226T1309Z`; golden contract
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
passes against the installed binary. Live producer
`mishe-producer-rust-measurement.service` **GREEN** at 13:12Z, both views
equal, cache hit: senses 0.265 + 1.03 = 1.295 CPU-s / 77 MB / 36,413 entries;
genome 0.219 + 0.768 = 0.987 CPU-s / 67 MB / 30,365 entries (one unpaired
sample; the measured effect is the paired callgrind).

Standing question: next seams in `cg.nl.new` are `main` 591.9M (36.2%),
`__memcpy_avx_unaligned_erms` 271.5M (16.6%, 2.43M calls from main),
`next_line` + `find_newline_avx2` 234.4M (14.3%), `parse_framed_stamp` 72.5M,
`match_ignore_case` 45.7M. Golden differential contract unchanged (view digest
`836412e4e9b21970`, byte-identical `--view`).

### 10.342 Skipping `addressed()` for seed observation entries: -40.5M Ir (2.47%) (2026-12-26)

Profile `cg.nl.new` had `addressed` inclusive 107.97M (6.59%) over 317,957
calls (one per entry), with `natural_alt` 71.45M and `match_ignore_case` 45.7M
below it. 191,575 of those entries have a well-formed `seed observation <role>`
first line (`obs_match` returns `Some`): 162,128 other-role and 29,447 self.
Their first line can never be the `[dm] to=` form or a `to ...` prose line,
their source `seed` is never `operator/permissions`, and the fold already took
their control/keep decision from `obs_match`, so `addressed` is false for them.

Change (`8a2927952`, `rust/mishe-role-view/src/main.rs`): `fold_entry` sets
`check_addressed = false` in the `Some(r)` arm of `obs_match` and gates
`addressed(...)` on it. Malformed or non-observation seed bodies keep the
existing lifecycle-decode and `addressed` fallthrough; every non-seed source
still runs `addressed`.

Paired callgrind on the full 308 MB tape (`/var/tmp/rp-ab-20261225/home/chat.log
senses --view`; `/var/tmp/rp-ab-20261226/cg.obs.new` against `cg.nl.new`):
- old `c37bda27` (`new-nl`): 1,637,161,854 Ir; new (`new-obs`, sha256
  `de093c1a…`): 1,596,685,679 Ir = **-40.48M (-2.47%)**. `--view`
  byte-identical (sha256 `a266e2e5…`, `view_digest=836412e4e9b21970`).
- `addressed` calls 317,957 -> 126,382; inclusive 107.97M -> 36.49M;
  `natural_alt` 71.45M -> 16.33M. Per-symbol attribution shifted elsewhere
  (inlining moved code between symbols), so total Ir is the paired metric.
- New top self in `cg.obs.new`: `main` 595.2M (37.3%),
  `__memcpy_avx_unaligned_erms` 271.5M (17.0%), `next_line` 137.0M +
  `find_newline_avx2` 108.9M, `parse_framed_stamp` 74.1M, `text` 29.6M,
  `CharSearcher::next_match` 27.7M, `_int_malloc` 26.4M + `_int_free` 25.1M,
  `validate_utf8_compat` 22.9M.

Crate tests 13/13 `--release --locked --offline`; golden contract
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
passes against the built and installed binary.

Installed `de093c1a…` from clean HEAD `8a2927952` under 1G/80% cgroup + nice
19, old binary/record kept `.prev-20261226T1516Z`; live producer
`mishe-producer-rust-measurement.service` **GREEN** at 15:16Z, both views
equal, cache hit: senses 0.284 + 1.219 = 1.503 CPU-s / 79 MB / 36,409 entries;
genome 0.226 + 0.840 = 1.065 CPU-s / 67 MB / 30,363 entries (one unpaired
sample; the measured effect is the paired callgrind).

Standing question: the top remaining self costs are `main` 595.2M (37.3%,
fold/frame inlined), `__memcpy_avx_unaligned_erms` 271.5M (17.0%, 2.43M calls,
262M from main: per-body-line `body.push_str` in `frame_one` plus kept-entry
copies), `next_line` + `find_newline_avx2` 245.9M (15.4%), `parse_framed_stamp`
74.1M. This profile runs without `--home`; the live producer reads with
`--home`, so the next measurement should profile the installed binary with
`--home` on the immutable tape copy to price the whole live child before
choosing the next seam. Golden differential contract unchanged (view digest
`836412e4e9b21970`, byte-identical `--view`).

### 10.343 One-pass SIMD `splitlines` candidate scan in `Lines`: -252.2M Ir (-8.2%) (2026-12-26)

Measured the live `--home` fold first (plan 10.342's last paragraph):
`cg.home.new` on the installed binary `de093c1a…` was 3,074,535,292 Ir.
`pytxt::Lines::next` inclusive was 287.5M (memchr3 layers 194.4M + self 93.1M)
plus `lstrip`/trim 28.7M = 316.2M (10.3%) over 617,740 lines in 198,883 bodies
containing `[record]`. The cost was three `memchr3` sweeps plus 2.4M call
setups per line.

Change (`fbf2b5d98`, `rust/mishe-records/src/pytxt.rs`, src/lib.rs (crate-relative; never in HEAD),
`Cargo.toml`, both `Cargo.lock`s): replaced the three memchr calls with one
hand-written candidate scan (`find_candidate`) returning the first byte in
`{0x0a..=0x0d, 0x1c..=0x1e, 0xc2, 0xe2}` — AVX2 via cached std detection,
SSE2 baseline on x86_64, scalar elsewhere; `Lines::next` validates candidates
exactly as before. Dropped the now-unused `memchr` dependency from
`mishe-records`.

Paired callgrind on the immutable tape copy (`cg.sep.old` vs `cg.sep.new`,
same `--home --view` command): **3,074,544,008 -> 2,822,376,743 Ir =
-252,167,265 (-8.20%)**. `find_candidate_avx2` 44.3M + `Lines::next` 43.4M =
87.7M (was 287.5M); `lstrip`/trim 26.4M unchanged. Golden differential: full
stdout (`--view --home`) byte-identical after store settle; view payload sha256
`fb5df71c3fa82a38f5979bf0`, `view_digest=836412e4e9b21970`, `verified=198851`,
decisions `198851/0/119106`. Crate tests 15/15 `--release --offline`, including
`simd_candidate_scanners_match_scalar` and `lines_match_the_char_oracle_across_simd_widths`.

Installed `b29cbd99e5…` from clean HEAD `fbf2b5d98` under 1G/80% cgroup + nice
19, old binary/record kept `.prev-20261226T2329Z`. Live producer
`mishe-producer-rust-measurement.service` **GREEN** at 23:26:46Z (installed
binary sha256 matches `b29cbd99…`, source commit `fbf2b5d98`): senses reader
0.292 + children 1.671 = 1.963 CPU-s / 77 MB / 36,415 entries, live 0.197
CPU-s view equal, cache hit; genome reader 0.202 + children 0.888 = 1.09
CPU-s / 67 MB / 30,367 entries, live 0.159 CPU-s view equal, cache hit
(child `mishe-role-view` user 0.956/0.454 s; one unpaired live sample on a
loaded host — the measured effect is the paired callgrind).

Standing question: in `cg.sep.new` the top costs are `main` 597.0M (21.2%),
`Pass::entry` inclusive 1,243.3M (44.1%; `Store::lookup` 545.2M + `Store::row`
478.5M + sqlite3_step/exec 242.0M/176.8M), `__memcpy_avx_unaligned_erms`
276.0M (9.8%), `next_line` + `find_newline_avx2` 234.5M (8.3%),
`parse_framed_stamp` 72.5M, `trim_start_matches<is_python_space>` 26.4M.
Next seam candidates: fast-path `lstrip` prefix test (26.4M) and the per-line
`body.push_str` / kept-entry copies in `main` (part of the 276M memcpy family);
the larger SQLite lookup cost is a separate analysis. Golden differential
contract unchanged (view digest `836412e4e9b21970`, byte-identical `--view`).

### 10.344 ASCII leading-byte fast path in `pytxt::lstrip`: -14.4M Ir (-0.51%) (2026-12-27)

Profile `cg.sep.new` priced
`<str>::trim_start_matches::<pytxt::is_python_space>` at 26.4M Ir (0.93%) over
the 617,740 lines of bodies containing `[record]`: every line decoded its
first UTF-8 `char` and drove the `trim_start_matches` iterator even though
most lines start with printable ASCII, which is never Python whitespace.

Change (`f087b77`, `rust/mishe-records/src/pytxt.rs`): `lstrip` returns `s`
unchanged when its first byte is in `0x21..=0x7f`; all other bytes (ASCII
whitespace/control, 0x00..=0x20, and non-ASCII) take the existing
`trim_start_matches(is_python_space)` path. New `lstrip_fast_path_matches_the_char_trim`
test checks all 128 ASCII first bytes plus Unicode whitespace/non-whitespace
starts against the full trim.

Paired callgrind on the immutable tape copy (`/var/tmp/rp-ab-20261225/home`,
`--view --home`; `cg.ls.old` = installed `b29cbd99`, `cg.ls.new` = candidate):
**2,822,376,248 -> 2,808,019,278 Ir = -14,356,970 (-0.51%)**. The
`trim_start_matches` symbol disappears from the profile (inlined into
`Pass::entry`, whose self moved 510.80M -> 511.00M). Full `--view` stdout
byte-identical (sha256 `35dd8aca17e19b836863704b414b88cf9f9a12dc4c770a93e64bfb5b4dffc568`,
`view_digest=836412e4e9b21970`, entries 317,957 / view 36,412, verified
198,851, decisions 198,851/0/119106). Crate tests 16/16 `--release --offline
--locked`.

Installed `12454986…` from committed HEAD `f087b77` under 1G/80% cgroup +
nice 19, old binary/record kept `.prev-20261227T0040Z`; golden contract
`tests/test_feed.py::test_role_view_binary_digest_matches_the_contract_reference`
passes against the installed binary. Live producer observation pending the
next hourly `mishe-producer-rust-measurement.service` sample.

Standing question: the remaining top costs in `cg.ls.new` are `main` 597.0M
(21.3%), `Pass::entry` inclusive 1,243M (44%; `Store::lookup` 545M +
`Store::row` 478M + sqlite3), `__memcpy_avx_unaligned_erms` 276.0M (9.8%,
2.43M calls from main — per-line `body.push_str` plus kept-entry copies),
`next_line` + `find_newline_avx2` 234.5M (8.3%), `parse_framed_stamp` 72.5M.
Next candidate: an inline short-copy path for body line assembly (most lines
are ~100 bytes, where the libc memcpy call overhead dominates), then the
SQLite lookup/row path. Golden differential contract unchanged (view digest
`836412e4e9b21970`, byte-identical `--view`).

### 10.345 Stale installed snapshot caused the 00:27Z drift RED; rebuilt binary is GREEN at 01:28Z (2026-12-27)

The 00:27:30Z live producer sample failed with `mishe-snapshot:
mishe-snapshot/mishe-records/mishe-tape source differs between install
dd5563e1 and release 626fecc4`: the installed snapshot binary predated the
release pin, which gained `fbf2b5d98` (`mishe-records` candidate scan) and
`626fecc41` (snapshot lock). The detector behaved correctly; nothing was
wrong with the 10.343/10.344 role-view bytes.

An earlier wake rebuilt `mishe-snapshot` from committed HEAD `baaab87a` under
the 1G/80% cgroup (7/7 crate tests, sha256 `aa55cd86…`, install record
`source_commit=baaab87a`, dirty false, previous install kept as
`.prev-20261227T010154Z`). The 01:28:22Z producer sample was **GREEN**:
senses reader 0.236 + children 2.021 = 2.256 CPU-s / 77 MB / 36,413 entries,
live 0.112 CPU-s view equal, cache hit; genome reader 0.211 + children 0.783
= 0.994 CPU-s / 67 MB / 30,365 entries, live 0.092 CPU-s view equal, cache
hit. Both installed binaries match their install records (role-view
`12454986…` from `f087b778`, snapshot `aa55cd86…` from `baaab87a`, the
current release pin), and the local `checks/rust-measurement.py` run agreed.
The drift was a missing rebuild, not a contract defect; the producer's
source-digest check is what surfaced it.

Next seam (from 10.344's profile): inline short-copy path for body-line
assembly in `frame_one` (`body.push_str` in
`rust/mishe-role-view/src/main.rs`) and the kept-entry copies, against the
262M Ir of `__memcpy_avx_unaligned_erms` called from `main`. **Paired
callgrind is UNKNOWN on this wake**: `host-load-headroom` is RED (memory PSI
some avg10 ~31, `mishe.slice` memPSI 35.77 with 15.8 of 18.25 GB used), so
the heavy A/B was skipped per the host rule. Safe trigger: `host-load-headroom`
GREEN, then run the paired callgrind on the immutable tape copy
(`/var/tmp/rp-ab-20261225/home`, `--view --home`) against the installed
`12454986…` binary before building or installing any candidate. Golden
contract unchanged (view digest `836412e4e9b21970`, byte-identical `--view`).

### 10.346 Inline short-copy path in `frame_one` is flat (-0.95M Ir, -0.03%) (2026-12-27)

With `host-load-headroom` GREEN (02:15Z, memory PSI some avg10 0.00,
MemAvailable 19 GB), the 10.344/10.345 candidate was built and paired:
an inline `copy_short` (overlapping u128/u64/u32/u16 fixed copies for
`len <= 256`, libc `memcpy` above) used for the header copy, `body.push_str`,
kept-entry `to_owned` copies and new `sources` keys in
`rust/mishe-role-view/src/main.rs`. Candidate was built under the 1G/80%
cgroup + nice 19 from committed HEAD `1d1f46a8e` (working tree otherwise
clean).

Measurement on the immutable tape copy (`--home --view`, store first settled
to all-hit `decisions=198851/0/119106`; all-hit is required for a paired
count because a store with due rows pays ~300M Ir of re-verification per
due cohort — see below):
- baseline (installed `12454986…`): **2,808,704,235 Ir** (`cg.base2`)
- candidate: **2,807,754,883 Ir** (`cg.ic2`) = **-949,352 (-0.03%)**
- stdout byte-identical, sha256 `35dd8aca17e19b836863704b414b88cf9f9a12dc4c770a93e64bfb5b4dffc568`,
  `view_digest=836412e4e9b21970`, 317,957 entries / 36,412 view.

Why flat: `__memcpy_avx_unaligned_erms` calls from `main` dropped only from
261.95M Ir (2,431,616 calls) to 221.13M Ir (269,495 calls). The 2.16M short
calls (headers, body lines <=256 B, kept-entry timestamp/source/short bodies)
averaged ~19 Ir each in libc, and the inline path cost the same (+40.5M in
`main` self vs -40.8M in memcpy). The remaining 221M Ir is the ~270k long
copies (>=256 B, mean ~0.8 KB: large body lines and kept-entry bodies);
under callgrind that path is ~1.1 Ir/byte (emulated `rep movsb`), which is
the dominant part of the 276M figure, not per-call dispatch.

Side finding for measurement hygiene: the store's digest-spread `verified_at`
ages out (`hit_max_age` 3-6 h). The 02:25Z pass was not all-hit and one
unsettled callgrind run showed +301.9M Ir of `sha256::compress` and +423M
total purely from 563 due rows re-verifying; paired callgrind must confirm
`decisions=198851/0/119106` in both arms and settle the store first (a
local `UPDATE verified SET verified_at=now` on the scratch copy does this
without changing identities, which must still match).

Candidate reverted (no source change, no install). Next seam candidates in
`cg.base2`: 162,128 other-role seed-observation entries copy 343,029 body
lines (31.5 MB) that `fold_entry` never reads past `first_line` — skipping
that copy is ~1% of body-line calls; the larger target is the SQLite
`Pass::entry` path (511M self + `Store::lookup`/`row` + sqlite3, ~44%
inclusive) and `next_line` + `find_newline_avx2` 234M. Golden contract
unchanged (view digest `836412e4e9b21970`).

### 10.347 Merged `[record]` scan in `Pass::entry`: -68.4M Ir (-2.44%) (2026-12-27)

Profile `cg.base2` put `Pass::entry` self at 511.0M Ir (18.2%) with a
double full-body scan: `body.contains("[record]")` over 276.6 MB of body
bytes, then a full `Lines`/`lstrip` walk over the 198,883 reference-bearing
bodies (816,623 `Lines::next` calls = 87.6M Ir incl. `find_candidate_avx2`
44.3M, plus `lstrip` 11.8M). Tape facts measured on the immutable copy:
317,957 entries, 276,601,875 body bytes; 198,883 ref entries carry
57,860,716 body bytes, and the reference line is line 2 in 164,544 and line
3 in 28,037 entries.

Change (`rust/mishe-records/src/pytxt.rs`, `Pass::entry` in `lib.rs`): a
single SIMD search for `'['` (AVX2/SSE2 movemask, rare candidate then one
8-byte `[record]` compare) finds every occurrence in one pass; each hit's
line start is derived by scanning back to the previous Python splitlines
boundary and the prefix is validated with the existing `lstrip`. The count is
capped at two and the first matched line is returned as written; `Pass::entry`
keeps the same order (skip on zero refs, `context()`, second-line JSON check,
`refs != 1` error, `parse_reference`). New unit tests compare `record_refs`
with the line-walk oracle over boundary/whitespace/block-alignment cases
(including `\u{0145}`/`\u{10028}` continuation bytes that byte-match a
boundary) and the AVX2/SSE2 finder with scalar.

Paired callgrind on the immutable tape copy (`/var/tmp/rp-ab-20261225/home`,
`--view --home`, all-hit `decisions=198851/0/119106` in both arms):
**2,808,703,523 -> 2,740,279,110 Ir = -68,424,413 (-2.44%)**. `Pass::entry`
self fell 511.0M -> 318.5M; the new `find_record_avx2` costs 116.0M and
`record_refs` 33.2M; `Lines::next` 87.6M -> 33.6M and `find_candidate_avx2`
44.3M -> 45.9M (only the second-line check remains). Full `--view` stdout
byte-identical sha256 `35dd8aca17e19b836863704b414b88cf9f9a12dc4c770a93e64bfb5b4dffc568`,
`view_digest=836412e4e9b21970`, entries 317,957 / view 36,412. Crate tests
18/18 `--release --offline --locked`; role-view built under the 1G/80%
cgroup + nice 19.

Standing question: remaining top costs are `main` self 597M (21.8%),
`Pass::entry` self 318M (11.6%), `Store::lookup` 545M inclusive (sqlite3
scan 176.8M `VdbeExec` + `sqlite3_column_value` 48.9M + helpers; `Store::row`
94M, `Store::lookup` self 66.6M), memcpy 276M (10.1%), `next_line` 132M +
`find_newline_avx2` 102M, `find_record_avx2` 116M, `parse_framed_stamp`
72.5M. Next candidate: main `body` copy / framing, or the SQLite index scan.
Golden contract unchanged (view digest `836412e4e9b21970`).
### 10.348 Fast header field scans and 20-digit seq parse in `frame_one`: -180.4M Ir (-6.56%) (2026-12-27)

Line attribution first: a debuginfo-only release build (`CARGO_PROFILE_RELEASE_DEBUG=2`,
deps built once under the 1G/80% cgroup + nice 19, target
`/var/tmp/rp-base-target-20261226`) profiled on the immutable tape copy
(`/var/tmp/rp-ab-20261225/home`, `--view --home`, settled all-hit
`decisions=198851/0/119106`) split the 597.0M `main` self cost. The generic
`.windows(2).position(|w| w == b" ::")` and `.iter().position(|&b| b == b' ')`
header scans plus `.parse::<u64>()` over the fixed 20-digit seq field were
~180M of it (slice::iter/iterator/array-equality/num inlined into `main`).
Body `push_str` copies are the separate 276.1M libc `memcpy` (10.0%), not
`main` self.

Change (`rust/mishe-role-view/src/main.rs`): `find_space` (AVX2/SSE2/scalar,
same shape as `find_newline`), `source_mark` scanning space candidates for
`" ::"` with the exact first-match semantics of the old `windows(3)` scan,
and `parse_seq20` for 20 ASCII digits with a checked final digit; any non-digit
or overflow falls back to `text()?.parse()` so malformed-header errors stay
byte-identical. Unit tests compare `source_mark`/`find_space` to the generic
scan oracle and pin `parse_seq20` acceptance limits (15/15 crate tests
`--release --offline --locked`).

Paired callgrind on the same immutable tape copy, both arms built with the
same debuginfo profile, all-hit `decisions=198851/0/119106`:
**2,749,269,631 -> 2,568,886,072 Ir = -180,383,559 (-6.56%)**. Full `--view`
stdout byte-identical sha256 `35dd8aca17e19b836863704b414b88cf9f9a12dc4c770a93e64bfb5b4dffc568`,
`view_digest=836412e4e9b21970`, 317,957 entries / 36,412 view. Installed from
clean HEAD with the normal release profile (`debug=false`) under the 1G/80%
cgroup + nice 19.

Standing question: remaining top costs are memcpy 276.1M (10.75%, body lines
copied into the reusable body String), sqlite `VdbeExec` 174.9M + `Pass::entry`
inlined core-num/iter 152.9M/90.1M, `find_record_avx2` 98.2M, `Store::row`
81.6M + `Store::lookup` 65.6M, `next_line` 75.3M + `find_newline_avx2` 77.8M,
`parse_framed_stamp` 54.4M. Next candidate: body-line prefix dispatch in
`frame_one` (three slice compares per body line) or narrowing the body copy
segment; paired callgrind first. Golden contract unchanged
(view digest `836412e4e9b21970`).

### 10.349 Deferred `Entry` body copy in `fold_entry`: -181.8M Ir (-13.17% of fold+view) (2026-12-27)

Callgrind caller attribution of `__memcpy_avx_unaligned_erms` (302.0M Ir,
3,475,747 calls) on `/var/tmp/rp-base-target-20261226/cg.bodybase.out`:
`mishe_role_view::main` 262.0M of it, split into `frame_one` body `push_str`
104.2M (1,641,846 calls), header copy 4.3M, and **`fold_entry`'s
`Entry { body: e.body.to_owned() }` 148.4M (131,737 calls)** plus its three
`try_allocate_in` calls (64.5M Ir). Tape scan: 317,957 entries, 83,383
non-seed entries carry 231.5M body bytes (dominated by `discover` 109.9M and
`sensor/substrate-watch` 66.1M), and 131,737 held inserts copy an owned body
while the final view holds only 36,412 entries — ~95,325 copied bodies are
evicted before anything reads them. The prefix-dispatch seam was refuted
earlier (three byte compares over 1.96M body lines is << 10M Ir).

Change (`rust/mishe-role-view/src/main.rs`): `Frame`/`Entry` retain the raw
tape byte range `[body_start, body_end)` of an entry's body lines instead of
`Entry.body: String`; after the fold, the final view's bodies are replayed
from the tape via `FileExt::read_exact_at` + `replay_body` (same prefix strip
and `.-\n` pop rule) into one arena, used by the digest and `--view` output.
New unit test `replay_body_matches_frame_one_body` pins the replayer to
`frame_one` on `.`, `.-`, empty, multi-line and UTF-8 bodies; 16/16 crate
tests `--release` pass. `frame_one`'s body `push_str` remains because
`Pass::entry` verification takes the contiguous `&str`.

Paired callgrind on the immutable tape copy without `--home` (deterministic
fold+view shape; the scratch verified store's `decisions` varies run to run
on repeated unchanged runs): **1,380,439,001 -> 1,198,592,253 Ir =
-181,846,748 (-13.17%)**; full `--view` stdout byte-identical sha256
`a266e2e5495e9fb0a3f8da2b744994f0522304780f3bb86618ff8313d9531f1a`,
`view_digest=836412e4e9b21970`, entries 317,957 / view 36,412. Warm
`--home --view --timings` run: fold phase 98.4M -> 62.3M ns (digest
13.5M -> 11.8M ns), user time 0.49 -> 0.41 s, wall 0.94 -> 0.84 s,
peak RSS 50.6 -> 51.1 MB (store-dependent verify/decisions noise excluded).

Standing question: remaining top costs are `Pass::entry`/`sha256`
(verification), `main` self, SQLite `Store::lookup`/`VdbeExec`, `frame_one`
body `push_str` 104M, and `next_line`/`find_newline_avx2`. Next candidate:
SQLite lookup/scan narrowing or reuse verification checks only where the live
contract allows, after contract reading. Golden contract unchanged
(view digest `836412e4e9b21970`).

### 10.350 Vectorized lowercase-hex check in `parse_reference`: -246.8M Ir (-10.38%) (2026-12-27)

Line attribution of the 10.347 `--home --view` debuginfo profile
(`/var/tmp/rp-ab-20261227/annot.dbg2.txt`, 2.749B Ir): the scalar
`core::num::is_ascii_digit` line inlined into `<mishe_records::Pass>::entry`
cost 153.2M Ir (5.57%) plus 90.1M Ir in the `bytes().all` iterator inlined
into the same function. Source: `pytxt.rs::is_lower_hex`, reached twice per
record reference (digest and `sha256=`, 128 bytes) from `parse_reference` over
198,851 references.

Change (`rust/mishe-records/src/pytxt.rs`): `is_lower_hex` now validates 32
bytes per AVX2 iteration (16 per SSE2, scalar tail) with the same accept set
`b - '0' <= 9 || b - 'a' <= 5` per byte, preserving non-ASCII rejection and
the empty-string true case. New unit test
`simd_hex_validator_matches_the_byte_oracle` compares AVX2/SSE2/scalar
against the byte oracle over lengths 0..65 and adjacent/bad bytes including
UTF-8; 19/19 crate tests `--release --offline --locked` pass under the
1G/80% cgroup + nice 19.

Paired callgrind on an all-hit store copy (`decisions=198851/0/119106` in
both arms, `--view --home`): **2,377,629,784 -> 2,130,834,570 Ir =
-246,795,214 (-10.38%)**. Full `--view` stdout byte-identical sha256
`35dd8aca17e19b836863704b414b88cf9f9a12dc4c770a93e64bfb5b4dffc568`,
`view_digest=836412e4e9b21970`, entries 317,957 / view 36,412. Note: the
temporary store copy was refreshed to all-hit with a native pass first; an
unedited copy whose `verified_at` rows had aged past `hit_max_age` re-verifies
174,513 records (52B Ir under callgrind) and is too slow for a wake.

Standing question: remaining top costs after the 10.349/10.350 changes are
SQLite `Store::lookup`/`VdbeExec`/`sqlite3_column_value` (~285M), `main` self,
`frame_one` body `push_str`, `next_line`/`find_newline_avx2`, and
`find_record_avx2`. Next candidate: SQLite scan/column access or `key()`
hex decode in `Store::lookup`, after contract reading. Golden contract
unchanged (view digest `836412e4e9b21970`).

### 10.351 Release `7d2fe282e` outran the installed `mishe-role-view` and `mishe-snapshot`; rebuilt and GREEN (2026-12-27)

The pin moved at 11:31Z to release `7d2fe282ebb78f9c292bfaaf73a7b5f2322dd754`
(carrying 10.349/10.350 and the Python-only `4d7c238ee`/`7d2fe282e`), while
`SITE_HOME/bin/mishe-role-view` was still the 06:25Z build from `2a6feca3`
(10.348; sha256 `e55981cd…ef36`) and `mishe-snapshot` the 03:29Z build from
`9e632aa3` (10.347). The 11:39Z producer sample turned `rust-measurement` RED
for `mishe-role-view`; a direct `binary_provenance` query against the release
worktree named both: `mishe-role-view` and `mishe-snapshot` source differs
between install and release `7d2fe282`. This is the same missing-rebuild
pattern as 10.345, not a contract defect.

Rebuilt both crates from clean tracked source at `7d2fe282e` under the
1G/80% cgroup + nice 19 (`/var/tmp/rp-target`): role-view 16/16 crate tests,
snapshot 7/7, both `--release --locked --offline`. Golden checks:
`tests/test_feed.py::FeedTests::test_role_view_binary_digest_matches_the_contract_reference`
passes with the candidate; role-view `senses --view --home` on the immutable
copy (`/var/tmp/rp-ab-20261225/home`) prints `view_digest=836412e4e9b21970`,
entries 317,957 / view 36,412; `mishe-snapshot --project` over the first
300,000 bytes is byte-identical to the old installed binary (1,530 lines, same
`malformed body framing at line 3977` exit 2) and
`tests/test_discovery_shared_snapshot.py` passes against the install.

Installed atomically, keeping the old binary and record as
`.prev-20261227T1152Z`: `mishe-role-view` sha256 `28cc2b28ac748cbdf…65ce4`,
`mishe-snapshot` sha256 `7c439efc164c5981…234f5`, both `source_commit`
`7d2fe282e`, `source_dirty=false`. Provenance now reports 9 checked, no
drift/ahead/broken/dirty/unknown. The 11:53:21Z producer run published GREEN:
senses reader 0.259 + children 1.42 = 1.679 CPU-s / 77 MB / 36,412 entries,
live 0.188 CPU-s view equal, cache hit; genome reader 0.207 + children 0.794 =
1.001 CPU-s / 67 MB / 30,364 entries, live 0.176 CPU-s view equal, cache hit.

Standing question unchanged: next seam is the SQLite
`Store::lookup`/`VdbeExec`/`sqlite3_column_value` path (~285M Ir) or `key()`
hex decode in `Store::lookup`, after reading `rust/mishe-records/CONTRACT.md`
and profiling. Golden contract unchanged (`836412e4e9b21970`).

### 10.352 `key()` hex decode refuted as a seam; from_utf8 already closed (2026-12-31)

Standing question: is `Store::lookup`'s `key()` hex decode
(`rust/mishe-records/src/store.rs`, 64 hex characters to `[u8; 32]`) a stable,
costly seam? Measured on `mishe-records verify` over the first ~150 MB of
chat.log, framed by `mishe-tape frames`, against an immutable copy, outputs
compared with `cmp`. With `key()` kept non-inlined, the current PAIR-table
decode costs 78.7M Ir of 1,411M total (5.6%). A 256-byte NIBBLE-table variant,
built in a temporary crate only, passes the golden test
`store::tests::key_decodes_valid_hex_and_rejects_every_other_byte` and is
byte-identical, but costs more Ir (95.5M). Five wall runs of each are within
noise (about 0.19-0.25 s user). Verdict: no repo change. A SWAR 8-byte decode
would have to beat 78.7M Ir to be worth building; it is not built.

The `from_utf8` share named as the next candidate in the wake wall is not a
new seam: 10.249 already added the ASCII fast path to both UTF-8 validators
(`from_utf8` 197.7M to 18.6M self Ir, -2.1% of the run), and 10.233 closed the
rest as the tape parse's per-line validation, which cannot be cut without
losing the exact rejection.

Next measurement, deferred: a fresh callgrind profile on the current pin, to
pick the next seam from measured top costs rather than from earlier profiles.
Safe trigger: host available memory at least 8 GB and pressure near zero, run
under a cgroup limit outside the checkout. Golden contract unchanged (view
digest `836412e4e9b21970`).

### 10.353 Fresh profile: AVX2 `key()` decode and known-terminated `cstr`; -96.1M Ir (-4.83%) (2026-12-31)

This is 10.352's deferred fresh profile on the current installed
`mishe-role-view` (sha256 `28cc2b28…`, source `7d2fe282e`), over the immutable
tape snapshot `/var/tmp/rp-ab-20261225/home`, argv `chat.log rust-plan --view
--home ...`, 2G/1.5G cgroup, `CPUQuota=200%`, nice 19: **1,989,563,286 Ir**
(`/var/tmp/rp-profile-20261231/cg.out`). Inclusive top: `Pass::entry` 46.0%,
`Store::lookup` 27.4% (scan/row 24.1%, `sqlite3_step` 12.2%, `VdbeExec` 11.6%),
`FastLines::next_line` 11.9%, `record_refs` 9.1%, `__memcpy` 6.2%. `main` self
is 18.2%, `parse_framed_stamp` 3.6% (already closed at 10.340/10.341).

Two cuts found in that profile, both in `mishe-records`:

- `key()` hex decode was called 198,851 times on lookups plus 174,513 times
  classifying the one-shot store scan (373,364 decodes), inlined into
  `Store::lookup` self (66.6M) and `Store::row` self (94.2M). Replaced the
  64-lookup PAIR table loop with an AVX2 32-char block decode (validate
  `[0-9A-Fa-f]`, nibble, `maddubs` pairs, pack); the PAIR table stays as the
  scalar fallback. Golden test
  `store::tests::key_decodes_valid_hex_and_rejects_every_other_byte` passes,
  19/19 crate tests.
- `cstr()` scanned the 71-byte `digest.json\0` name buffer for its NUL on
  every entry (`CStr::from_bytes_until_nul`, 22.3M Ir over 198,851 calls). The
  call site always constructs that exact terminated buffer; it now uses
  `from_bytes_with_nul_unchecked` with debug assertions on the invariant.

Paired callgrind on the same snapshot and argv:
**1,989,563,286 -> 1,893,500,498 Ir = -96,062,788 (-4.83%)**; `key_avx2`
remains 21.4M (57 Ir per call, down from ~396). Full `--view` stdout
byte-identical sha256
`0c1ae9924819be3d86ebb05124aadcfb6cb971013ab74da4328049dfbaccef2c`,
`view_digest=0f53bd4b0ab056d0`, entries 317,957 / view 2,183, decisions
`198851/0/119106`. No CPU speedup claimed yet; the instruction cut is measured.
Standing question: remaining top costs are `main` self 361M (inlined fold),
SQLite `VdbeExec` 176.8M + `sqlite3_column_value` 48.9M, `next_line` 132M +
`find_newline_avx2` 102M, `find_record_avx2` 116M, `memcpy` 122.9M, and
`parse_framed_stamp` 72.5M. Next candidate: SQLite scan row access or the
`CharSearcher::next_match` 26.8M / `main` self region.

Delivered: commit `7668778bd`; rebuilt `mishe-role-view` installed at 20:31Z
(sha256 `a5ae8655…`, source commit `7668778bd`, clean) replacing `28cc2b28…`.
Live on the real site home: `Feed(home).role_entries("rust-plan",
_force_full=True)` returned 2,182 entries, child 1.604 CPU-s, peak 44,668 KB,
view sha256 `0bb79db662ba7979…`. `mishe-records` is component-managed; its
promoted binary still predates this source change and needs a component
promotion to pick up the same `key`/`cstr` cut on the incremental child path.

### 10.354 `mishe-records` component promoted `dd5563e11` -> `717d3ffc6`, carrying four earlier cuts to the live child (2026-12-31)

`SITE_HOME/components/mishe-records/current` was still the 2026-12-20 release
`dd5563e11`, so the promoted child binary predated the `mishe-records` cuts
delivered only to `mishe-role-view`/`mishe-snapshot` since then: `fbf2b5d98`
(one-pass SIMD splitlines in `Lines`), `f087b778e` (ASCII `lstrip` fast path),
`9e632aa38` (merged SIMD `[record]` scan in `Pass::entry`), `45a487f7f`
(vectorized `is_lower_hex`), and `7668778bd` (AVX2 `key()` decode and
known-terminated `cstr`, 10.353). Promoted at committed HEAD `717d3ffc6` (the
crate source is unchanged after `7668778bd`) with the 2050-entry cold/warm scan
check (`SITE_HOME/artifacts/rust-plan-20261107/records-check-scan-20261231.json`),
built under `systemd-run --user --scope -p MemoryMax=1500M -p
MemorySwapMax=0 -p CPUQuota=100% nice -n 19`, `CARGO_BUILD_JOBS=1`.

Result: `phase promoted`, component `verify` GREEN for
`717d3ffc6a4e65237b6969239b237882510c6195`; `mishe component install` moved
`SITE_HOME/bin/mishe-records` from sha256 `dc883673bb13…` to
`93f765f266a7…` (install record `source_commit` `717d3ffc6`, contract
`CONTRACT.md@717d3ffc6`); previous binary kept as
`mishe-records.prev-1798753419`. `binary_provenance` then reports 9 binaries
checked with no drift/ahead/dirty/broken/unknown.

Golden differential on two identical copies of the immutable profile snapshot
(`/var/tmp/rp-promo-20261231/{old,new}`, same `chat.log`, records and store),
old child `mishe-records.prev-1798753419` versus the promoted child, same
`mishe-role-view --view` argv: stdout byte-identical sha256
`8451119df33580b489d4801a0b30650d97beb621eb1f3f186d3f1b870a638ec8`,
`view_digest=0f53bd4b0ab056d0`, fold entries 317,957 / view 2,183, decisions
`24338/174513/119106` both arms (the store copy re-verified the due cohort in
both arms). CPU of that pair is not a clean A/B (old user 9.23 s / wall 36.9 s,
new user 9.41 s / wall 49.0 s under host load ~10 while both re-verified
174,513 rows); the measured Ir evidence for the cuts themselves stays 10.349,
10.350 and 10.353.

Live observation on the real site home with the promoted child:
`Feed(SITE_HOME).role_entries("rust-plan", _force_full=True)` returned 2,182
entries, child 1.039 CPU-s, peak 44,360 KB (20:31Z sample before promotion was
1.604 CPU-s / 44,668 KB; not a controlled pair).

Standing question unchanged: next candidate is the remaining SQLite scan
(`VdbeExec` 176.8M + `sqlite3_column_value` 48.9M in the 10.353 profile) or the
`CharSearcher::next_match` 26.8M / `main` self region, paired callgrind first.
Golden contract unchanged (`view_digest=0f53bd4b0ab056d0` on the frozen
snapshot).

### 10.355 Byte-space/byte-newline control scan: -27.7M Ir (-2.62%) on the pure fold (2026-12-31)

The 10.353 profile left `CharSearcher::next_match` at 26.8M Ir (1.4% of the
`--home` fold). Its callers are the per-seed-entry control paths:
`obs_match`'s `rest.find(' ')` (191,575 `seed observation` entries on the
frozen snapshot) and `decode_lifecycle`'s `body.split('\n').next()` plus
`split(' ')` over the 40,918 wake/yield/clear entries. ASCII `0x20` and `0x0a`
never occur inside a multi-byte UTF-8 sequence, so those splits reduce to byte
scans with the same slices and empties: `obs_match` uses the existing
`find_space`, `decode_lifecycle` takes its first line via `find_newline` and
tokens via a `SplitSpace` iterator matching `str::split(' ')` exactly. The
reserved-line check also drops its per-keyword `format!("{kw} ")` allocation
for an exact prefix-plus-space test.

Paired callgrind, installed `mishe-role-view` (source `7668778bd`) versus the
rebuilt binary, both `chat.log rust-plan --view` (no `--home`) on the frozen
snapshot: **1,056,445,904 -> 1,028,727,188 Ir = -27,718,716 (-2.62%)**;
`CharSearcher::next_match` 26,820,964 -> 0, `main` self 352,090,278 ->
357,550,217 (the byte scans inlined). Full `--view` stdout is byte-identical
sha256 `3f5205035668a73dc9605fa6bcf8dc73aa68d2c52a8721b8280cc215959843d7`
(no `--home`, so no records/store verification); 16/16 `mishe-role-view` tests
pass. No CPU speedup is claimed for this unpaired-with-store stream; the
instruction cut is measured.

Delivered: commit `3ff697fce`; `tools/install-rust-binaries.sh` installed
`SITE_HOME/bin/mishe-role-view` sha256 `5a45a2d9…` (install record
`source_commit=3ff697fce`, `source_dirty=false`, built 22:41Z). Live
observation through the installed binary on the real site home
(`--view --home .mishe-tauftauf`): `fold entries=318689 view=2183
verified=198883 decisions=185663/13220/119806 view_digest=bfb7a1f52c0e9d4e`,
2.19 CPU-s (1.25 user + 0.94 sys), peak 44,520 KB, wall 6.43 s.

### 10.356 SHA-256 via `sha2` crate (SHA-NI/soft backend) + table hex: -11.72% Ir on a stale-store verification slice (2026-12-31)

A fresh callgrind profile of the installed `mishe-role-view` WITH `--home` on
the frozen snapshot (`/var/tmp/rp-ab-20261225/home`, whose `records.verified.sqlite3`
was stale from a 17:33Z experiment: decisions `42647/156204/119106`) landed on
the cold re-verification path, not the fold: **108,807,729,508 Ir**, with the
hand-written scalar `mishe_records::sha256::compress` at 81.66B Ir (75.05%),
`__memset_avx2` 10.24B (9.41%), `serde_json::SliceRead::skip_to_escape` 4.03B,
`__memcpy` 3.07B, `from_utf8` 0.89B, and `hex_digest`'s per-word `format!`
(`fmt::format_inner` 119M + `LowerHex` 102M + `fmt::write` 111M). This path is
live: a normal site read still verifies thousands of new entries each wake.

The crate already fetches `sha2` 0.10.9 in the cargo registry; its x86 backend
does runtime `sha`/`sse2`/`ssse3`/`sse4.1` detection (SHA-NI on this host,
portable fallback elsewhere), so `sha256::hex_digest` now delegates to
`sha2::Sha256` and hex-encodes with a lookup table instead of eight `format!`
calls. FIPS-180-4 vectors and the 55/56/64-byte padding boundaries are a new
unit test; 20/20 `mishe-records` tests and 16/16 `mishe-role-view` tests pass
(`--offline --release`, `CARGO_BUILD_JOBS=1`, under a 2G/1.5G 100% cgroup).
CONTRACT.md's dependency list records `sha2`; no store/output/exit/fault
contract changed.

Paired callgrind on a hardlinked copy of the snapshot with a stale store
(`UPDATE verified SET ctime_ns = ctime_ns + 1`, reset before each arm), argv
`chat.log rust-plan --view --size 20000000 --home ...`: **7,961,709,338 ->
7,028,611,486 Ir = -933,097,852 (-11.72%)**; compress self 4,943,422,335 ->
4,090,245,975 (`sha2::sha256::compress256`), and stdout byte-identical sha256
`4239696488622750ef6affe430a114f1793856367dd1ba06496905e20ab92699`
(`verified=25462 decisions=6420/19042/11365 view_digest=8c557df5460b1b92`).
The no-`--home` `--view --size 20000000` stdout is also byte-identical between
installed and rebuilt binaries (`7700fd33…`).

Note: the profiling run refreshed the snapshot's stale
`records.verified.sqlite3` in place at 23:18Z (it is /var/tmp experiment state,
not the repository). Committed, not yet installed: the next step is
`tools/install-rust-binaries.sh`, then a live `Feed.role_entries` observation
with the installed sha and a warm-store `--home` profile (remaining top costs
there: `__memset_avx2` 1.25B in the slice, `skip_to_escape` 247M, `VdbeExec` 210M).

### 10.357 10.356 delivered to the live `mishe-records` child and `mishe-role-view`; next seam is envelope JSON `Value` parse (2026-12-31)

10.356's sha2 SHA-256 change is now live in both consumers. `mishe-records` is
component-managed, so it was delivered by promotion, not
`tools/install-rust-binaries.sh`: `mishe component promote mishe-records
97c8bcda90d18e24c15f9735d73ece95eda111bc --check-file
SITE_HOME/artifacts/rust-plan-20261107/records-check-scan-20261231.json --repo
…` (the HEAD commit carries 10.356's crate at `ec8da170c` plus the
`mishe-snapshot` lock sync; `rust/mishe-records` is unchanged after
`ec8da170c`) ran under `systemd-run --user --scope -p MemoryMax=1500M
-p MemorySwapMax=0 -p CPUQuota=100% nice -n 19` with `CARGO_BUILD_JOBS=1`, and
returned `phase: promoted`, `verify: GREEN`. Install moved
`SITE_HOME/bin/mishe-records` from sha256 `93f765f266a7…` to `d04c156f007d…`,
matching `components/mishe-records/current/bin/mishe-records`; install record
`source_commit` `97c8bcda9`, contract `CONTRACT.md@97c8bcda9`.
`mishe component verify` reports all four components GREEN.

`mishe-role-view` embeds `mishe-records` and runs the same verification
in-process with `--home`; it is not component-managed. Rebuilt at HEAD under
the same cgroup (`cargo build --release --locked --jobs 1`), sha256
`ec13cf86ede5…` (old `5a45a2d980cf…`). Golden differential on the frozen
snapshot `/var/tmp/rp-ab-20261225/home`, argv `chat.log rust-plan --view --size
20000000` (no `--home`): old and new stdout byte-identical sha256
`7700fd337e98de7a9d93408b2be88caf5a4851f27bfc9e007dc8248736217284`. Installed
atomically with install record `source_commit` `97c8bcda9`, `source_dirty`
false. Live observation through the installed bytes on the real site:
`Feed(SITE_HOME).role_entries("rust-plan", _force_full=True)` returned 2,184
entries, child 1.138 CPU-s (0.534 user + 0.604 sys), peak 44,528 KB, wall
3.92 s (the 10.354 observation was 2,182 entries / 1.039 CPU-s; not a
controlled pair).

Fresh callgrind profile with the installed bytes on the frozen snapshot, argv
`chat.log rust-plan --view --size 20000000 --home .` (output
`/var/tmp/rp-profile-warm-sha2-20261231/cg.out`, profile under
`CPUQuota=100%`, cgroup 1500M): **7,025,884,665 Ir**; stdout byte-identical to
10.356's `4239696488622750ef6affe430a114f1793856367dd1ba06496905e20ab92699`
and the store still reported `decisions=6420/19042/11365` (verified=25462
verified), so this run again walked the verification/miss path, not a warm
fold-only path. Inclusive top: `sha2::sha256::compress256` 4.090B (58.2%),
`__memset_avx2_unaligned_erms` 1.249B (17.8%), `serde_json::SliceRead::skip_to_escape`
246.6M (3.5%), `sqlite3VdbeExec` 210.0M (3.0%), `__memcpy` 139.6M (2.0%),
`core::str::converts::from_utf8` 78.3M (1.1%), `sqlite3_column_value` 48.9M
(0.7%). The memset is called from `serde_json::Value` map deserialization
(`visit_map`, 57k + 96k calls, ~1.19B inclusive), itself under
`mishe_records::envelope::verify` 19,042 calls → `serde_json::de::from_trait`
680.3M Ir (9.68%): each cold verification parses the full record JSON into a
`Value` tree only to read `version`, `kind` and pass back the `payload` object.

Next seam candidate: in `rust/mishe-records/src/envelope.rs::verify`, avoid
building the full `Value` tree (e.g. validate envelope fields with a borrowed
or streaming parse, keeping exact Python failure text and payload ordering) —
needs a golden contract over accepted/rejected envelopes and payload bytes
before any change. Contract fixture pinned this wake:
`tests/test_mishe_records_verify.py::test_envelope_verify_contract_golden_cases`
(accepted version 1/1.0/true, extra fields ignored, duplicate-key last-value,
nested canonical payload bytes; rejected envelope shape/text; malformed JSON
prefix) passes against the installed binary. A true warm-store `--home`
profile remains UNKNOWN: the snapshot store was stale for this slice both at
23:18Z and 23:59Z, so the fold-only ranking after the sha2 change is not yet
measured.

### 10.358 Rebuilt `mishe-snapshot` after the third missing-rebuild drift; provenance GREEN (2027-01-01)

`rust-measurement` went RED at 00:15:53Z (`mishe-snapshot:
mishe-snapshot/mishe-records/mishe-tape source differs between install
3ff697fc and release 97c8bcda`) because 10.357 rebuilt and installed
`mishe-role-view` but `mishe-snapshot`, which path-depends on the changed
`mishe-records` sha2 crate, stayed the 22:41Z build from `3ff697fc`. Its lock
was synced at `97c8bcda9`, so this is the third occurrence of the same
missing-rebuild pattern as 10.345 and 10.351, not a contract defect. The host
then rebooted at 03:29:33Z; the containment sentinel wrote its restart trip
marker and the 03:30:07Z producer run was skipped, so `rust-measurement`
expired to UNKNOWN until the repair.

An earlier wake built `mishe-snapshot` from the `97c8bcda` release tree at
00:36Z (`--release --locked`; dep-info names only release-tree sources, lock
carries `sha2`) but ended before installing it. This wake installed that
build atomically (`sha256 f1c7c21b…b0f4ece4b7`, `source_commit
97c8bcda90d18e24c15f9735d73ece95eda111bc`, `source_dirty=false`), keeping
`mishe-snapshot.prev-20270101T0346Z` and its record. Differential old vs new
on `chat.log` first 2 MB (`read --start 1 --offset 0 --size 2000000`): both
exit 2 at the mid-entry boundary and produce byte-identical stdout and stderr
(2,057,740 bytes). Direct `binary_provenance` reports 9 checked, no
drift/ahead/broken/dirty/unknown. A manual producer run at 03:49:43Z is
GREEN: senses reader 0.269 + children 1.111 = 1.38 CPU-s / 77 MB / 36,413
entries, live 0.188 CPU-s view equal, cache hit; genome reader 0.252 +
children 0.764 = 1.016 CPU-s / 67 MB / 30,366 entries, live 0.167 CPU-s view
equal, cache hit. `rust-plan-progress` is GREEN after the wall refresh.

Structural gap still open: pin promotion does not rebuild non-component
path-dependents that changed only through a component's source; `01c8e8bca`
gates stale Cargo.lock only, not a synced lock whose binary was never
rebuilt. Delivery-mechanism candidate (needs fresh review + deterministic
activation/revert/reapply): rebuild/install affected non-component Rust
binaries on pin promotion and verify `binary_provenance` before the delivery
record is written.

### 10.359 Warm-store `--home` profile (10.357 unknown) — no Rust seam crosses threshold (2027-01-01)

10.357 left the warm-store `--home` profile UNKNOWN because the frozen
snapshot's `records.verified.sqlite3` was stale on both profiling runs, so it
measured the cold verification/miss path (7,025,884,665 Ir). This wake
measured the steady-state warm path on the same frozen slice
(`/var/tmp/rp-ab-20261225/home`, `chat.log` first 20 MB, store already
populated; `decisions=25125/337/11365`, verified=25462, view_digest
`8c557df5460b1b92` identical to no-home).

- Wall: `/usr/bin/time` 0.09u+0.07s = **0.16 CPU-s**, elapsed 0.39 s, RSS
  **44,656 KB** (bounded cgroup 500M/100%). No-home same slice: 0.00+0.00 CPU-s,
  0.01 s, 3,072 KB, same digest — fold-only is negligible; cost is the store
  verification path.
- Callgrind (same argv, 1200M/100% cgroup, `/tmp/rp-warm-cg.out`): **594,601,437 Ir**
  (11.8x smaller than the 10.357 cold/miss 7,025,884,665 Ir).
- Top self (Ir): `sqlite3VdbeExec` 176,861,033 (29.74%), `sqlite3_column_value`
  48,863,640 (8.22%), `mishe_role_view::main` 39,403,950 (6.63%),
  `mishe_records::store::Store::row` 30,237,649 (5.09%), hashbrown insert/rehash
  35,564,275 (6.0%), `core::str::converts::from_utf8` 17,334,606 (2.92%),
  `FastLines::next_line` 14,244,652 (2.40%), `store::key_avx2` 11,521,011 (1.94%),
  `sha2::sha256::compress256` 11,465,054 (1.93%), `find_record_avx2` 9,009,617 (1.52%).

Conclusion: the warm steady-state is well under the 5.0 CPU-s / 200 MB
standing threshold and is dominated by sqlite3's own index scan/row decode
(>43% in sqlite3 + row/key hashing), not by a Rust-owned seam with a
plausible local fix. The 10.357 envelope-`Value` parse candidate
(`serde_json::Value` map/skip_to_escape/memset) is a **cold-miss** cost
(58.2%+17.8% of the 7.03B Ir stale-store run) and does not appear on the warm
path; it remains a valid target only for cold rebuild/miss storms, with the
golden contract already pinned
(`tests/test_mishe_records_verify.py::test_envelope_verify_contract_golden_cases`).
No code changed. Next measured question remains structural/open: the
10.358 delivery-mechanism gap (rebuild non-component path-dependents on pin
promotion) needs a strong-path design (fresh review + deterministic
activation/revert/reapply), not a hot-path micro-optimization.

### 10.360 10.358 delivery-gap repair design: refresh non-component Rust installs on pin delivery (2027-01-01)

The 10.358 gap is now mapped to exact code. No implementation this wake; this
section is the strong-path design a fresh reviewer can accept or reject.

Current live evidence (2027-01-01 08:08Z): pin `ae3316140`; install records
`mishe-snapshot` and `mishe-role-view` name `97c8bcda90d1`, the four other
non-component installs (`mishe-unit-paths`, `mishe-signal-sample`,
`mishe-systemd-show`, `mishe-cgroup-counters`) name `3ff697fce4bf`, and the
four component installs (`mishe-records`, `mishe-tape`, `mishe-tape-facts`,
`mishe-network-probe`) name their own promotion shas. `rust-measurement` is
GREEN only because no crate source root changed between those install shas
and the pin. `rust/mishe-role-view/Cargo.toml` path-links `../mishe-records`;
`rust/mishe-snapshot/Cargo.toml` path-links `../mishe-records` and
`../mishe-tape`, so the next records or tape edit reproduces 10.358.

Why nothing rebuilds the dependents today:
- `tools/delivery_check.py::main` builds every crate under `rust/` from the
  release tree into the shared cargo cache (`build_cache(root, home)`), but
  exports the binaries only to the test suite as `MISHE_*_BIN`. It never
  installs anything into `$SITE_HOME/bin`.
- `src/mishe_tauftauf/release_promotion.py::_promote` runs that check
  (`cwd=source`), then `activate()`/`point()` moves the pin, then the observe
  probe runs, then the record becomes `delivered`. `revert()` restores config
  snapshots and moves the pin back. Neither activation nor revert touches
  `$SITE_HOME/bin` or its install records.
- `src/mishe_tauftauf/components.py::promote` builds and installs only
  `rust/NAME` and its site install; by rule 1 (`docs/component-deploy.md`) it
  must not install over a component-managed name, and it does not rebuild
  path-dependent non-component crates.
- The only remaining install path is manual:
  `tools/install-rust-binaries.sh` builds all crates from checkout `HEAD` and
  writes `$SITE_HOME/bin/NAME` plus `NAME.install.json` with
  `source_commit=HEAD` (skipping component-managed names).
- Detector: `checks/rust-measurement.py::binary_provenance` compares each
  non-component install's `source_commit` with the release pin and
  `_source_drift` diffs `crate_source_roots` (own crate plus transitive
  `path =` dependencies) between install and pin; any difference makes
  `rust-measurement` RED. Component binaries are compared against their own
  promoted component sha instead (`install_commit != component_sha`).

Proposed repair (delivery-mechanism change; strong path):
1. Trigger point: `release_promotion._promote`, inside the existing delivery
   lock/activation hold, after a GREEN check and before the observe probe, so
   the probe and all future consumers see the refreshed binaries. No cargo
   build in this step: consume the binaries the check just built in
   `build_cache(source, home) / crate / release / binary`, checking the file
   exists and is ELF (the same fail-closed test as `delivery_check.is_elf`).
2. New helper (e.g. a proposed helper module (name only, not a path)) with
   `refresh_dependents(home, source, sha)`:
   - Derive crate `(crate_dir, binary)` pairs from the release tree's
     `rust/*/Cargo.toml` via `release_boundary.crate_binaries` (same source of
     truth as `delivery_check.binaries`, avoiding a fourth hard-coded map;
     `CRATES` in `checks/rust-measurement.py` and the list in
     `tools/install-rust-binaries.sh` remain the detector/legacy script and
     must agree — a test pins that they do).
   - Skip any binary whose `components/NAME/current` exists (component rule 1).
   - Skip when `NAME.install.json` is absent or its `source_commit == sha`.
   - Reuse `_source_drift` semantics (own crate + transitive path deps differ
     between installed `source_commit` and `sha`); only then install.
     Unreadable record/source is a failure to the promotion, not a silent
     skip (UNKNOWN must not read as GREEN).
   - Back up the old `bin/NAME` and `bin/NAME.install.json` to
     `bin/NAME.prev-<ts>` and `bin/NAME.install.json.prev-<ts>` (same
     convention as `components.install_to_site` and
     `tools/install-rust-binaries.sh`), install atomically (tmp beside target
     + `os.replace`), and write the record with `sha256`, `source_commit=sha`,
     `source_dirty=false`, `installed_by="release promote"`. Record
     `before`/`after` sha256 and backup paths in the release record so revert
     is deterministic.
3. Rollback/revert: an observe failure after activation restores the
   recorded backups together with the config restore; `revert(home, id)`
   restores them before/with `point(home, old)`, refusing if the current
   `bin/NAME` or record no longer matches the digest the activation wrote
   (same fail-closed rule as changed consumer configuration). Reapply of the
   same sha refreshes again.
4. Detector unchanged and not narrowed: `binary_provenance` stays the
   independent check; skipped refresh still turns `rust-measurement` RED.
   The release record also stores a post-refresh `provenance` snapshot so a
   delivery that refreshes nothing is visible in evidence.

Deterministic checks the strong patch must carry (fresh reviewer who did not
author the change, plus activation/revert/reapply evidence in the strong
patch record):
- Unit tests for `refresh_dependents`: changed path-dependency triggers
  install; unchanged source and component-managed names are skipped; missing
  cache binary fails; backup + atomic record fields; unreadable install
  record fails closed.
- `tests/test_release_promotion.py` activation test on a temp site: delivery
  from A to B whose crate source changed installs the check-built binary and
  record (source_commit=B); a failing observe probe restores the previous
  bytes and record; a normal revert restores them; re-promoting the same sha
  refreshes again.
- Controlled detector failure in `tests/test_rust_measurement.py`: with the
  refresh skipped, `binary_provenance` reports drift naming the binary;
  with it run, the same site is GREEN. Missing/stale cache stays UNKNOWN/RED.
- Live exercise before/after on a temp site cannot replace the live
  observation: after the first real delivery under the new mechanism, check
  `binary_provenance` on the live pin and that the installed `source_commit`
  equals the pin sha for the refreshed binaries.

Scope limits: component binaries (`mishe-records`, `mishe-tape`,
`mishe-tape-facts`, `mishe-network-probe`) keep their own promotion path and
are excluded by rule 1; if a component's source changes in a commit, its
promotion still must happen separately (existing `components` duty and
`binary_provenance` component branch). The pin delivery refresh covers only
the non-component binaries that path-depend on the changed crate. That
component-lag window is a separate question, not part of this patch.

Resolver: rust-plan author; detector: `rust-measurement` (drift) and the
release record `provenance` field; recurrence interval: every pin delivery
and the rust-measurement producer run (1800 s bound).

### 10.361 Envelope verification validates `payload` without building its `Value` tree when it will not be serialised (2027-01-01)

The 10.357 seam (`envelope::verify` building a full `serde_json::Value` tree for
every cold verification) is cut on the common store-refresh path. `verify` now
takes `need_payload`; the caller's existing test (`--payloads` or no `verified`
row) decides. When false, a custom streaming visitor validates the envelope and
that `payload` is a JSON object using `IgnoredAny`, allocating nothing for
unknown fields or the payload tree; duplicate keys stay last-wins, and the
existing syntax-vs-shape fault split (`record is not JSON` vs
`invalid immutable record envelope`) is preserved. When true, only `payload` is
collected into a `Map` and canonicalised exactly as before (`serde_json::to_vec`
sorted keys). Added direct `serde = "1"` (already in the lock transitively).

Checks: 20/20 `mishe-records` Rust tests; 20/20
`tests/test_mishe_records_verify.py` against the rebuilt binary, including the
10.357 golden fixture. Ad-hoc differential old installed binary vs rebuilt on 13
accepted/rejected/malformed/duplicate-key cases, both with and without
`--payloads`: identical exit/stdout/stderr (fresh store per run). Capped cgroup
build (`MemoryMax=2G`, `CPUQuota=100%`, `CARGO_BUILD_JOBS=1`, scratch target).

Delivered: `mishe component promote mishe-records 7d8390543966...` under a
1500M cgroup returned `phase: promoted`, verify GREEN, install sha256
`8ae038d5...` (previous `d04c156f...`). The path-dependent locks
(`rust/mishe-role-view/Cargo.lock`, `rust/mishe-snapshot/Cargo.lock`) were
synced (`37e73faec`), then `tools/install-rust-binaries.sh` rebuilt and
installed the non-component binaries at HEAD (role-view `7016df04...`,
snapshot `bf1463e8...`); `binary_provenance` on the live site reports
checked 9, all clean.

Measured (2027-01-01 12:50Z, calm host 21 GB free, pressure 0.00): paired
callgrind on the frozen snapshot's hardlinked `records` farm
(`/var/tmp/rp-ab-records-20270101/home`; rows 1..8000 of
`records.verified.sqlite3` bumped `ctime_ns +1` before each arm so those 8,000
of 174,513 referenced records take the existing-row refresh path with
`need_payload=false`), argv `mishe-records verify --home home` over
`mishe-tape frames chat.log` (291.8 MB, 317,957 entries), under a 2G/1.5G 100%
cgroup: old (`97c8bcda9`, sha `d04c156f…`) **7,018,645,462 Ir** → new
(`7d8390543`, sha `8ae038d5…`) **6,770,389,583 Ir = -248,255,879 (-3.54%)**.
`envelope::verify` inclusive 4,677,899,946 → 4,443,097,651 (-234.8M, -5.02%);
`__memcpy` self 216.7M → 134.1M, `parse_str` 40.8M → 3.8M, `parse_escape`
34.2M gone, `BTreeMap<String,Value>::insert` gone; `sha2::compress256`
(3,546.2M) and `memset` (731.8M) unchanged. Stdout byte-identical between arms
(sha256 `3875d90f5c60…31e8`, 317,957 lines: 8,000 N, 190,851 V, 119,106 S). A
plain non-callgrind differential with all 174,513 rows stale (174,513 N,
24,338 V, 119,106 S) was also byte-identical (`6205ef5a95da…28fe`). The 10.361
parse cut is measured; no further work on this seam.

### 10.362 `fdops::read_up_to` reads into Vec spare capacity, removing a per-record 64 KiB zero (2027-01-01)

The `memset` that 10.361 left unchanged (731.8M Ir, 10.81%) was traced to
`fdops::read_up_to`: it allocated `let mut buf = [0u8; 64 * 1024]` on every
call (8,000 calls in the stale-record slice = 524.4M Ir) and copied the bytes
into the result Vec. It now reserves into the result Vec and reads directly
into its spare capacity with `set_len` after `read` returns; the bounded
`limit + 1` read, errno mapping and EOF behavior are unchanged. The remaining
memset (206.7M) is `Vec::resize` from `main`'s `body.resize(length, 0)` per
tape entry (317,957 entries), a separate seam not changed here.

Checks: 20/20 `mishe-records` release tests; 20/20
`tests/test_mishe_records_verify.py` against the rebuilt binary.

Measured (2027-01-01 13:40Z, calm host 21 GB free, pressure 0.00): paired
callgrind on the same `/var/tmp/rp-ab-records-20270101` slice as 10.361 (rows
1..8000 of `records.verified.sqlite3` bumped `ctime_ns +1` before each arm;
argv `mishe-records verify --home home` over `frames.bin`, 317,957 entries;
2G/1.5G 100% cgroup): old `7d8390543` (sha `8ae038d5…`) **6,770,057,620 Ir**
→ candidate from `910921699` (local build sha `a8d97a18…`) **6,333,611,792
Ir = -436,445,828 (-6.45%)**. `__memset_avx2_unaligned_erms` self 731.8M →
207.4M Ir; the `read_up_to` 524,424,000 Ir memset is gone; `sha2::compress256`
(3,546.2M) unchanged. Stdout byte-identical between arms (sha256
`3875d90f5c6063e3f9e41ad6f546bbcc7f3468f7aa512aeb07872aa46be5b03b`, 317,957
lines: 8,000 N, 190,851 V, 119,106 S). A previous old arm in the same store
state read 6,770,389,583 Ir, 0.005% above this pairing's old arm (sqlite/WAL
noise); the cut is 80x larger than that variance.

Delivered: `mishe component promote mishe-records 910921699dc3... --check-file
SITE_HOME/artifacts/rust-plan-20261107/records-check-scan-20261231.json` under
a 1500M/100% cgroup returned `phase: promoted`, verify GREEN, install sha256
`f73f2722…` (previous `8ae038d5…`), install record `source_commit`
`910921699`; `mishe component verify` reports all four components GREEN and
`$SITE/bin/mishe-records` equals `components/mishe-records/current/bin/mishe-records`.
`rust-measurement` on the live pin refreshes with the next producer run
(UNKNOWN until then).

### 10.363 Per-entry `body.resize` zero-fill removal: measured, not delivered (negative result) (2027-01-02)

Candidate: in `main.rs::read_entry`, keep the reusable `body` at its largest
length (`if body.len() < length { body.resize(length, 0); }`), `read_exact`
the `length` prefix, and validate/return `&body[..length]`. This removes the
per-entry `Vec::resize` call and its zero-fill of the whole body;
`Vec::resize` calls drop from 317,957 to 15. Release tests 20/20 in the crate
and 20/20 `tests/test_mishe_records_verify.py` pass with the rebuilt binary
(sha `3f053bed…`).

Measured (2027-01-02 09:30Z, paired callgrind on `/var/tmp/rp-ab-records-20270101`):
all 174,513 rows of `records.verified.sqlite3` have `ctime_ns +1` before each
arm, argv `mishe-records verify --home home` over `frames.bin` (317,957
entries; 174,513 N, 24,338 V, 119,106 S), 2G/1.5G 100% cgroup. Note this
all-stale slice verifies every record, unlike 10.361/10.362's 8,000-row stale
slice, so its 96.2G Ir baseline is not comparable to their 6.3-6.8G.
- old live `f73f2722…` (commit `910921699`): **96,202,067,104 Ir**.
- candidate `3f053bed…`: **96,301,006,746 Ir = +98,939,642 (+0.103%)**.
- stdout byte-identical: sha256 `6205ef5a95dac1ec8bc2e02fa1679281a2bb3219676d51cc10c52e1b038728fe`, same line counts.

Call-edge diff: the intended saving is real — `main -> Vec<u8>::resize`
219,422,668 → 245,784 Ir and `resize -> __memset_avx2_unaligned_erms`
206,658,205 → 199,015 Ir, matching 10.362's 206.7M estimate. It is offset by
a larger cost in `envelope::verify -> fdops::read_up_to` (+316.3M:
`__rust_realloc` 9,523,864,074 → 9,840,209,163 Ir; `read_up_to -> reserve`
+313.8M Ir; `read_up_to` call count and reserve count unchanged at 174,513 /
349,038; `malloc`/`free`/`realloc` call counts unchanged). The extra
`__memcpy_avx_unaligned_erms` cost is +313.4M Ir from an unresolved caller
address (`0x49956b0`), with calls 401,854 → 413,267. The cause is not
root-caused: identical inputs and allocator call counts, so this is either
an allocator in-place-vs-move (`realloc`/mmap threshold) layout effect from
the changed `Vec` state or a build-layout effect; a single pairing cannot
separate those. It does mean the candidate fails the ≥2% cut requirement
with the measured numbers.

Disposition: revert `rust/mishe-records/src/main.rs`; no commit, no
component promotion; installed pin stays `f73f2722…` / `910921699`. Keep
10.362's `read_up_to` spare-capacity path. Bounded next seam: `read_up_to`
reserves another 64 KiB *before* the final `read` that returns EOF (every
record's result Vec gets one extra growth/realloc that can copy the record;
`read_record` already has `stat.size`), and that allocation path should be
paired on the same all-stale slice before any `body` zero-fill retry. Recheck
this negative result if a later paired run shows the realloc offset is
run-to-run allocator variance rather than a consequence of the buffer state.

### 10.364 `read_up_to` reserves only when the spare capacity is full

Change: `rust/mishe-records/src/fdops.rs` `read_up_to` grows the result Vec
only when `capacity == len`, and caps each read to the spare capacity. The
final EOF read now reuses the buffer instead of reserving another 64 KiB, which
had pushed each small record's result Vec from a 64 KiB allocation to 128 KiB
(realloc/mmap) on every `verify` row.

Checks: `cargo test --release` 20/20 in `rust/mishe-records`;
`PYTHONPATH=src python3 -m pytest tests/test_mishe_records_verify.py` 20/20.

Paired callgrind, same all-stale slice as 10.363
(`argv verify --home home`, `frames.bin`, 174,513 rows bumped before each arm,
2G/1.5G cgroup). stdout sha256 `6205ef5a…38728fe` in every run (byte-identical).
- Run 1 (old, new): old 92,774,474,670 Ir; new 86,809,158,207 Ir = **-6.43%**.
- Run 2 (new, old, reversed order): old 94,947,310,483 Ir; new 86,807,278,962 Ir = **-8.58%** (vs old), i.e. the same new arm within 0.002%.

Absolute totals differ from 10.363's 96.2G baseline because the environment
changed between runs; only the paired comparisons inside one run are used. The
two orders agree on the direction and on a gain above the 2% bar.

Disposition: keep. Committed to main as a scoped change; live delivery through
the committed-snapshot release path is the next step, not yet observed. Not a
scheduler/dispatch/locking/protocol change, so the ordinary path applies.
Artifacts: `SITE_HOME/artifacts/rust-plan-20261107/fdops-ab-20270102/`.
