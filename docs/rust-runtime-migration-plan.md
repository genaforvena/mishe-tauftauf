# Rust runtime migration plan

Status: an executed plan, not a proposal. Written from `docs/rust-runtime-investigation-plan.md` (949feffe, with the owner clarification at 3555dec8)
and now carrying the executed slices in sections 9 and 10. Slice A (Rust tape framing) and the S2.1/S2.2 Python slices are delivered and observed on
the live plant; each cutover's evidence, rollback and reapply checks are in its own section. Raw samples live under
`.mishe-tauftauf/artifacts/rust-plan-20261107/` (gitignored).

## Summary

- The owner's direction is a small POSIX-style Mishe with worthwhile responsibilities really migrated to Rust, each cutover naming its authoritative
  consumer and the predecessor it retires. This plan takes that direction seriously and tests it against the measurements.
- The measured cost is the tape read/verify path, and about two thirds of it is per-record Python overhead inside verification, not the fold (section
  2.3). That makes the tape read/verify path the right first responsibility for a Rust core slice. Rust is justified there because the overhead is
  interpreter cost per record.
- Single-authority rule: the verifier is shared by `Feed.entries()` (44 call sites) and `Feed.role_entries()` (4 call sites). A slice that moves only
  the role path would leave two verifiers live, which the brief forbids. So the first slice must own tape verification for every reader, and that is
  larger than a 24-hour task.
- **Go/no-go: NO-GO for delivering the Rust slice in 24 hours.** Section 6 gives the flip conditions and the measurements that would change this. The
  24-hour path is still written out, so it can be run as soon as those conditions hold.
- Python-only fixes remain worth doing first on their own. They are language-independent, cheap, and reduce the baseline the Rust slice must beat
  (section 3.4).

## 0. Provenance of this snapshot

| Item | Value | Source |
|---|---|---|
| Checkout HEAD | `949feffe` on main; upstream `3555dec8` adds the owner clarification (read with `git show`, not merged) | `git log`, `git show 3555dec8:docs/rust-runtime-investigation-plan.md` |
| Untracked, not ours (at 949feffe) | checks/work_balance.py (never in HEAD), tests/test_work_balance.py (never in HEAD) (left alone). Both are absent from the checkout as of 2026-11-23, so this row is a baseline record, not a current fact. | `git status --short` at 949feffe |
| Live pin | `runtime/current` -> `releases/4a4b94ce09b5cedc76b2a33bf0009f043c2edba7` | symlink |
| Pin vs HEAD | Pin is an ancestor of HEAD, 5 commits behind. `producers.py`, `duties.py`, `runtime_cli.py` differ. The pinned producer lacks `unknown_codes` (added at `7eec5ed0`). | `diff` against the pin; `systemctl --user show mishe-producer-observer-checks.service` shows no `--unknown-codes` |
| Rust toolchain | cargo 1.97.0, rustc 1.97.0 under `/home/mesh-home/.cargo/bin`. Not pinned: no `rust-toolchain.toml` or `.rust-toolchain` in the repo. rustup 1.29.0 also present. | `cargo --version`, `rustc --version`, `ls rust-toolchain*` |
| Crate cache | `~/.cargo/registry` (2.2 GB) holds cached tarballs including `sha2-0.10.9`, `sha2-0.11.0`, `rusqlite-0.31.0`, `libsqlite3-sys-0.28.0`, `serde_json-1.0.150/151`, `hex-0.4.3`. Cache presence is not proof of a complete offline graph; no `Cargo.lock` exists. | `ls ~/.cargo/registry/cache/*/` |

Coordination note: `bin/mishe wall write --owner rust-plan` refuses the role because no charter declares it. The wall is written directly to
`.mishe-tauftauf/walls/rust-plan.md`, as the supervising session directed. No charter was created.

## 1. Source-and-consumer map

### 1.1 Consumers and deployment (pinned snapshot)

Common to all producer units: `Type=oneshot`, `KillMode=control-group`, `MemoryHigh=1 GiB`, `MemoryMax=2 GiB`, `TasksMax=256`, `CPUQuota=infinity`,
`MISHE_WORKLOAD_SLICE=mishe-plants.slice`, `PYTHONPATH=…/runtime/current/src`. Source: `systemctl --user show <unit>`.

| Unit | ExecStart (abridged) | Timer | TimeoutStart / Stop | Duty (`duties.json`) |
|---|---|---|---|---|
| `mishe-producer-dispatch` | `python3 -m mishe_tauftauf produce dispatch` | 60 s | 1 min / 1 min 30 s | `duties.json:18-23` (every 60, timeout 30, max_age 300) |
| `mishe-producer-readings` | `signal run readings --timeout 300 -- … discover scan` | 600 s | 5 min 30 s / 1 min 30 s | `duties.json:863-883` (every 600, timeout 600, max_age 1320; timeout and max_age raised by `f7a678895`, 2026-12-05) |
| `mishe-producer-observer-checks` | `signal run observer-checks --timeout 900 -- /usr/bin/python3 …/checks-runner/observer-checks.py --once` | 900 s | 15 min 30 s / 1 min 30 s | `duties.json:93-108` (every 900, timeout 900, max_age 2700) |
| `mishe-producer-host-capacity` | `signal run host-capacity -- producers/host-capacity.sh` | 120 s | 1 min 30 s / 1 min 30 s | `duties.json:168-173` (every 120, timeout 60) |
| `mishe-producer-budget` | `signal run budget` → `producers/budget.sh` | 600 s | — | `duties.json:154-159` (every 600, timeout 300) |
| `mishe-doctor` | `doctor --unit-dir … --prefix mishe --repo … --pythonpath …` | 300 s | 2 min / 1 min 30 s | not a duty |
| `mishe-wake@<role>` (genome, senses, steward, pub, operator, docs, health, field-review) | `wake <role> --repo … --timeout 1800` | path-triggered (`mishe-wake-<role>.path`) | 1 h 35 min / 20 s | `mishe-wake@.service` |

Exit codes for producers: 0 GREEN, 2 RED, anything else an unobserved run that ages to UNKNOWN
(`producers.py:84`, `run`). A duty may declare `red_codes`, `unknown_codes` and `green_codes` in
`duties.json`; a declared green code (`dispatch-wait`: 1) observes GREEN and the unit succeeds
(`9b67bad3`).

### 1.2 Source call sites (pinned snapshot, `runtime/current/src/mishe_tauftauf/`, line numbers checked against release `897842698` on 2026-12-23)

| Responsibility | Location | Notes |
|---|---|---|
| Producer runner | `producers.py:126` (`run`) | Bounded subprocess, detail file, observe. |
| Dispatch producer | `producers.py:313` (`dispatch`), `:299` (`dispatch_open_bound`) | Reads dispatch records only. |
| Producer table | `producers.py:553` (`produce`), `:577` (`load`) | |
| Signal observation | `runtime_cli.py:358` (`signal` subparsers), `:374` (`signal run` parser), `:413` (`run`), `signal_store.py:344` (`observe`) | |
| Tape framing (header/body validation) | `feed.py:239` (`parse_feed`), `:416` (`_spawn_frames`), `:969` (`_iter_streamed_feed`); `FeedError` raised at `feed.py:137`, `:965` | Framing is done by a helper binary spawned from `_spawn_frames`. Raises at the first fault. |
| Streamed tape reader | `feed.py:969` (`_iter_streamed_feed`), `:1125` (`iter_feed_file`) | Bounded memory. |
| Whole-tape reader | `feed.py:1678` (`read_bytes`), `:2114` (`Feed.entries`) | Reads and parses the whole tape. |
| Record envelope verification | `feed.py:1811` (`_verify_records`), `:1947` (`role_entries`) | Calls `records.py`. |
| Record envelope sha256 and kind index | `records.py:169` (sha256 check in `envelope`), `:214` (`KindIndex`), `:242` (sqlite commit), `:302` (`executemany`) | `VerifiedStore`, `lookup` and `cached_payload` no longer exist under `records.py`. The verified store now lives in Rust: `rust/mishe-records/src/store.rs` (`Store::lookup`, `Store::insert`), reached through `feed.py` `_VerificationPass` (line 1370), which runs the `mishe-records` child and fails closed rather than falling back to Python. `records.KindIndex` (`outcome_events.py:118`) is a separate Python cache of each record's kind, keyed by file identity, and `records.record_head` (`store_census.py`) is an uncached head read. The old sqlite size note (544 MB) is not re-measured. |
| Role projection | `feed.py:1144` (`_role_fold`), `feed.py:51` (`_ROLE_ENTRIES_CACHE`, process-local), `feed.py:1947` (`role_entries`) | Cache is in process; cold CLI processes always rescan. |
| Checkpoint index | `feed.py:26` (`INDEX_STRIDE = 128`), `:1721` (`_read_checkpoint`), `:1785` (`_publish_checkpoint`) | Used to validate cache, not to skip the scan. |
| Identity index | `feed.py:1546` (`_malformed_receipt`, `meta.malformed` count) | sqlite `feed.identities.sqlite3` (23.5 MB, not re-measured). |
| Wall context | `wall.py:948` (`context`), `:927` (`message`), `:1042` (`mind_block`) | Calls `role_entries`. |
| Wake dossier | `wake.py:437` (`default_mail_reader` calls `role_entries`) | One process per wake. |
| Migration | `migrate.py:29` (`role_entries`) | |
| Discovery scan | `discovery.py:8686` (`scan`), `discovery.py:5376` (`iter_feed_file` call; imported at `:62`) | Module is 9,188 lines. |
| CLI | `cli.py:183` (`cmd_wall show`), `:313` (`cmd_feed`, whole tape), `:152` (`_require_site_role`) | |

### 1.3 Tape scale and fan-out

- Tape: `chat.log`, 209,420,968 bytes at 23:34Z (`Feed.__init__` at `feed.py:905-906` selects it). 298,161 entries (profile count of `_verify_records`
  calls).
- `Feed.entries()` callers: 44 across 13 modules. `role_entries()` callers: 4 (`wall.py:927`, `:1012`, `wake.py:136`, `migrate.py:29`).
- `observer-checks` does not read the tape directly (no `chat`, `Feed`, `entries` reference in its site-local program, which the public tree
  excludes). It does run `cli append` (line 314), which writes to the tape, and runs configured check programs (line 256). Whether those child
  programs read the tape is UNKNOWN; the list of them was not traced.

### 1.4 Constraints, history and incidents

- Containment: producer units carry `ConditionPathExists=!/var/lib/mishe-containment/tripped`. In 24 h, `readings` was skipped 2×, `observer-checks`
  2×, `doctor` 5×, `household-activity` 3×, `host-capacity` 12×, `dispatch` 24×. At 23:46Z the tripped file is absent.
- 22:48Z: `mishe-producer-readings.service` was SIGKILLed (`code=killed, status=9/KILL`), 150.3 MiB peak, 28.8 s CPU (`journalctl --user -u
  mishe-producer-readings.service`).
- **OOM 2026-11-03, verified in the journal (user journal, `journalctl --user --since "2026-11-03 13:00" --until "2026-11-03 15:00"`):**
  `tmux-spawn-…` scopes were OOM-killed at 13:09:53Z, 13:53:03Z and 14:08:01Z; `mishe-host-guard.service` was stopped at 13:09:54Z and 13:53:05Z; then
  `-.slice`, `mishe.slice` and `mishe-lifeline.slice` each report "killed by the OOM killer" at 13:57:02Z.
- The comment at `feed.py:1330` says "2026-11-03 13:53Z" and cites "oom_kill 47->48" for supervisors on the 3 GiB lifeline slice. The journal's
  lifeline kill is at 13:57:02Z, and the 13:53:03Z kill is a tmux scope. The comment's time is approximately right and does not match the lifeline
  kill exactly.
- Causal link from the tape read path to that OOM: UNKNOWN. The journal does not name the killed process, and no kernel log for that window survives
  (`journalctl -k` shows nothing for 11-03; boot history starts 11-05).

## 2. Baseline

### 2.1 Method and guard

- Snapshot: `runtime/current/src` (4a4b94ce), interpreter `.venv/bin/python` (Python 3.12.3), environment as the units set it.
- Guard for every measurement: skip and log if 1-min loadavg ≥ 4 or MemAvailable < 4 GiB. Nothing was skipped. Load was 0.78–1.0 and MemAvailable
  about 28 GB throughout.
- Timing: `/usr/bin/time`, three repetitions per command; samples kept in `artifacts/rust-plan-20261107/baseline/`.
- Side effects checked: `--help`, `pain list` (reads `top-pains/`), `delivery show` (reads `deliveries/*.json`, `delivery.py:603`), `publication
  status` (reads), `wall show` (reads). Excluded: `discover scan` (writes), `doctor` (writes), `feed` (whole-tape parse, see 2.4), `task
  coordination-report` (whole-tape parse), `wall write` (writes).
- Warm vs first run: the tape and modules are in page cache (buff/cache ≈ 28 GB). Every repetition is effectively warm. There is no cold-cache sample,
  and cache dropping is forbidden.

### 2.2 Numbers

| Command (pinned snapshot) | Reps | Elapsed (s) | User (s) | Sys (s) | Max RSS (MB) |
|---|---|---|---|---|---|
| `python -I -c pass` (interpreter floor) | 3 | 0.00 | 0.00 | 0.00 | 9.3 |
| `-m mishe_tauftauf --help` | 3 | 0.08–0.09 | 0.06–0.08 | 0.01 | 25.7 |
| `… pain list` | 3 | 0.08–0.09 | 0.06–0.07 | 0.01 | 25.5–25.7 |
| `… delivery show` | 3 | 0.09 | 0.07–0.08 | 0.01–0.02 | 26.2–26.4 |
| `… publication status` | 3 | 0.09 | 0.07 | 0.02 | 27.0–27.1 |
| `… wall show --owner genome` | 3 | 17.68–18.04 | 15.21–15.50 | 2.33–2.53 | 69.5–69.8 |

Import: `python -X importtime -c "import mishe_tauftauf.cli"` gives 53.9 ms cumulative (`baseline/import_cli.importtime.txt`).

### 2.3 Where the 18 s goes (one cProfile run of `wall show --owner genome`)

One run, same guard, pinned snapshot, no writes (`baseline/profile_wall_show.prof`, `profile_wall_show.top.txt`). The `feed.py` and `records.py` line
numbers below are from the profiled snapshot, not from release deac4dd1 (see 1.2 for current lines); the function names are kept as the evidence
record. Under cProfile the run took 35.3 s wall and 32.6 s user, so per-function times are inflated (about 2×). Use the proportions, not the absolute
seconds, and do not add the fractions below; they overlap.

| Component (cumulative in profile) | Share of profiled 35.1 s | Frames |
|---|---|---|
| `_role_fold` (role projection itself) | ~2% (self 0.6 s) | `feed.py:444` |
| Streamed tape parse (`_iter_streamed_feed` → `iter_feed_entries`, `_iter_text_lines`) | ~21% (7.45 s) | `feed.py:149`, `:259`, `:398` |
| `_verify_records` (per-record verification) | ~66% (23.2 s) | `feed.py:742` |
| — of which `cached_payload` → `records.lookup` → sqlite `execute` | ~17% (5.9 s; sqlite execute 2.1 s, lookup 4.6 s) | `records.py:323`, `:268` |
| — of which `check_pass_directory` / `_directory` (reopen directory fd per record) | ~13% (4.7 s; `_directory` 3.7 s) | `records.py:96`, `:91` |
| — of which `pathlib.__eq__` (`Path(entry.home) == home` per record) | ~9% (3.0 s; 196k calls) | `pathlib.py:519` |
| `verified_store` per record | ~7% (2.3 s) | `records.py:314` |

Interpretation:
- Most of the cost is per-record Python work in verification: directory and path bookkeeping (about 13% + 9%, with some overlap), sqlite lookups
  (about 13–17%), and the per-record loop. The fold is negligible.
- Parse is about a fifth. A verifier that is faster but still does per-record path and sqlite work would recover only part of the 66%.
- Measured floor: parse + fold + verification at per-record cost. Only the verification share is a candidate for a Rust boundary. Parse is also a
  candidate, but it is the subject of the 24-hour go/no-go, not of a separate claim.
- This is a demonstrated attribution from one profile run. It is not a speedup claim for any Rust code.

### 2.4 Service journals (24 h, read before any measurement)

Source: `journalctl --user -u <unit> --since "-24h" -o cat`. "Consumed" lines are systemd CPU accounting; "memory peak" appears on some of them.

| Unit | Finished | CPU per run | Memory peak (sampled) | Failures |
|---|---|---|---|---|
| `mishe-producer-readings` | 141 | n=140, mean 42.1 s, sum 5,891 s | max 770 MiB (4 samples) | 2 failed starts; 2 containment skips |
| `mishe-producer-observer-checks` | 93 | n=94, mean 27.0 s, sum 2,542 s | 82 MiB (1 sample) | 1 failed start; 2 skips |
| `mishe-doctor` | 256 | n=283, mean 10.1 s, sum 2,861 s | max 591 MiB (4 samples) | **27 failed starts; 25 exit status 1**; 5 skips |
| `mishe-producer-budget` | 140 | n=140, mean 7.5 s, sum 1,049 s | max 529 MiB (2 samples) | 0 |
| `mishe-producer-host-capacity` | 700 | not logged | — | 1 failed; 12 skips |
| `mishe-producer-dispatch` | 1,390 | not logged | — | 0; 24 skips |
| `mishe-producer-household-activity` | 87 | not logged | — | 4 failed; 3 skips |

Wake units (finished in 24 h; CPU sums from Consumed lines, including model-driver CLI work): genome 76 (1,202 s), senses 125 (2,342 s), steward 43
(1,155 s), operator 26 (551 s), health 61 (1,139 s), docs 5 (104 s), field-review 2 (60 s), pub 1 (0 s).

Reading:
- Largest producer aggregate is `readings` (about 5.9k CPU-s/day), then `doctor` (about 2.9k, including failures), then `observer-checks` (about
  2.5k).
- `readings` peaks at up to 770 MiB against a 1 GiB `MemoryHigh`, so it is the producer closest to containment.
- Doctor's 25 exit-1 runs are a current failure. The journal shows 25 RED lines alongside 281 "PASS local plant out of Git" lines. The cause of the
  RED lines is UNKNOWN.
- Per-run CPU for dispatch and host-capacity is not logged (systemd logs only above its floor).

### 2.5 Existing tests for the read path

`tests/test_feed.py` covers the role-view cache directly (9 tests in the
role-view and cache group, lines 90–225: streaming instead of whole reads, cache
extension from the canonical tail, verification of discarded records, refusal of
corruption, rejection of a bad appended record, rewrite and corrupt index). It
also covers corruption refusal (line 314), corrupt index failing closed (355),
checkpoint rebuild (403), identity index crash rebuild (436) and a reader
failing closed mid-parse (679). At the 949feffe baseline
tests/test_records_verified_store.py (removed by 9cecab647) covered the Python verified store; that
store and its tests were retired in `9cecab64` (slice B), so the file is gone.
Coverage of the role-view cache across processes is absent: no test covers a
cold process reusing state, because the cache is process-local.

### 2.6 Not measured (UNKNOWN, with safe trigger)

- `mishe feed` (`cli.py:276-280`, whole-tape parse and print): not run. Trigger: loadavg < 2, MemAvailable > 8 GB, no containment trip for 24 h, and a
  preserved tape copy rather than live `chat.log`.
- Scaling of parse and verify against tape size: UNKNOWN. Needs a preserved-copy series (25/50/100/200 MB prefixes, one repetition each) under the
  same trigger.
- Cold-page-cache `wall show`: UNKNOWN. Cache dropping is forbidden.
- Number of cold tape scans per wake: UNKNOWN. Hypothesis: each wake process pays one cold scan through `wake.py:136`. Settle it by reading one wake's
  journal or tracing `openat` on a copy.
- `discover scan` profile (tape iteration at `discovery.py:4858` versus scanner logic): UNKNOWN. Writes a snapshot, so it is not a read-only baseline.
- Serialization cost of handing ~300k parsed entries from a Rust process to Python (for `entries()` callers): UNKNOWN. This decides whether the
  single-authority slice is viable (section 6).

## 3. Candidates, ranking and the first Rust core slice

### 3.1 What the measurements say

- The cost is in verification (66% of profiled time), mostly per-record Python overhead. A Rust implementation of the same per-record logic removes
  interpreter cost. It does not, by itself, remove sqlite access costs unless the verified store is also owned by Rust.
- Verification is shared by 44 `entries()` callers and 4 `role_entries()` callers. Moving only the role path would duplicate the verifier, which the
  single-authority rule forbids.
- The verified store (`records.verified.sqlite3`, 544 MB) is already a durable derived cache of verified payloads. A new derived cache (S1) therefore
  overlaps it. S1 can still remove the whole cost for cold readers, but only the role readers.

### 3.2 Ranking (measured aggregate cost first; then reliability, boundary clarity, migration risk, build cost)

| Rank | Candidate | Language | Evidence | Verdict |
|---|---|---|---|---|
| 1 | **T1: tape read/verify core** (framing, envelope verification, verified-store lookup, role fold; malformed-line evidence) | Rust | 66% of profiled `wall show` in verification, plus parse 21% (2.3). Shared by all readers. | **The owner's chosen responsibility and the first Rust core slice** (3.3). Not deliverable in 24 h (section 6). |
| 2 | S0: hoist per-record path and directory work out of `_verify_records` (one directory fd per pass, one `Path` comparison, batched verified-store lookups) | Python | 13% directory + 9% path equality + some sqlite (2.3). Language-independent and not a boundary change. | Candidate for the first Python step, before T1 is decided. Needs semantic check against `records.py` verification rules. |
| 3 | S1: derived role projection for cold readers | Python | 18 s per cold `wall show` (2.2); cache is process-local (`feed.py:53`). | Candidate. Overlaps the verified store (3.1). Benefit threshold in 3.4. |
| 4 | S2: `readings` cadence or window-limited tape work | Python | 5.9k CPU-s/day (2.4). Cause unprofiled. | Deferred until the `discover scan` profile exists. Scheduler change, strong. |
| 5 | S3: diagnose `doctor` exit-1 runs | Python | Current failure, cause UNKNOWN (2.4). | Diagnosis first; no migration. |
| — | R2: Rust rewrite of `discovery.py` | Rust | No measured scanner cost; 8,172 lines. | **Rejected** for now. |
| — | R3: Rust CLI front end | Rust | Startup 0.09 s, import 54 ms; cost is data-dependent. | **Rejected**: no startup problem. |
| — | R4: Rust dispatch or host-capacity | Rust | Dispatch is cheap by design; host-capacity has no CPU sample; containment-adjacent. | **Rejected**: no measured benefit; protected limits. |
| — | R5: resident feed service over IPC | either | Adds a resident process; the 2026-11-03 OOM concerns resident readers. | **Rejected**: speculative, and reintroduces the resident-memory failure. |
| — | Budget producer as a Rust candidate | Rust | `budget.sh` calls operator-side scripts and a provider text module outside `src/`. | **Rejected**: not Mishe core. |

### 3.3 The first Rust core slice (T1), precisely

**What it owns.** One responsibility: turning the chat tape into verified entries and role projections. It owns framing, header and body validation,
record envelope verification (sha256 check against `records.py:180`), the verified-payload lookup and store (names moved at deac4dd1; see 1.2), and
the role fold (`feed.py:508`). It does not own locking or writes to the tape, and it does not own sending or appending. It is a core slice, not a
runtime rewrite.

**Bounded program contract** (a new program, e.g. `mishe-tape`; name is a proposal):

- `mishe-tape entries --tape PATH --home SITE [--start N] [--limit N]`: writes entries as length-prefixed records to stdout (binary, fixed header with
  sequence, timestamp, source, body length, body bytes, plus home reference); diagnostics on stderr.
- `mishe-tape role --tape PATH --home SITE --role ROLE`: writes the role projection as one JSON object to stdout.
- `mishe-tape verify --tape PATH --home SITE`: exit 0 when the whole tape verifies; exit 2 when a fault is found and writes the first fault as a
  single line on stderr, preserving the original text; any other exit code (crash, spawn failure) is unobserved.
- Reads a preserved shared lock: the caller (Python) holds the shared lock during the capture (`feed.py:1273`, `:1388`, `:1484` at deac4dd1), passes
  the captured size with `--size N`, and the program reads only that prefix.
- Writes: none to the tape. The verified-store updates are the only writes, performed with the same batching semantics and directory-identity check as
  the store they replace (the old `records.py:299` and `:96` references moved; see 1.2).

**Authoritative consumers that call it:**
- `Feed.entries()` (`feed.py:1428`), via `entries` subcommand, for all 44 callers (count not re-checked).
- `Feed.role_entries()` (`feed.py:1266`), via `role` subcommand, for `wall.py:927`, `wall.py:1012`, `wake.py:136`, `migrate.py:29` (re-checked at
  deac4dd1).

**Predecessor retired in the same release:**
- In `feed.py`: `_iter_streamed_feed`, `iter_feed_entries`, `_iter_text_lines`, `_verify_records`, `_role_fold`, `_ROLE_ENTRIES_CACHE`, and the
  `role_entries` body (replaced by a subprocess wrapper). In `records.py`: the verified-store logic (`VerifiedStore` and its
  `lookup`/`store`/`cached_payload` methods; `VerifiedStore` no longer exists at HEAD). Also the whole-tape `read_bytes` path used by `entries()`.
  Names are cited instead of line numbers because these are retired and the line numbers rot.
- Kept (not part of the slice): the Python `Feed` class's locking, checkpoint index, identity index, and writers (`Feed.append*`). Retiring any of
  these needs a later slice.

**Obsolete paths that must be deleted, so one authoritative implementation survives:** the Python framing and verification functions above, and the
tests that exercise them only through the deleted functions (rewritten against the Rust contract). No Python verifier may remain callable from
production code after the cutover. Temporary isolated validation (a fixture harness calling both implementations) is allowed under the brief, but not
in the live path.

**Build provenance (prerequisites, section 6):** Rust toolchain pinned by a committed `rust-toolchain.toml` (currently absent); `Cargo.lock` committed
and the dependency graph vendored or verified offline from `~/.cargo/registry` (`sha2`, `rusqlite` with bundled `libsqlite3-sys`, `hex`, plus one JSON
crate only if needed); target triple and glibc assumptions recorded; release binary stored in `releases/<sha>/bin/mishe-tape` with a sha256 manifest;
the previous release directory retained for rollback.

**Interface tests (must exist before cutover):**
- Byte-identical outputs: `entries` and `role` against the Python implementation on the full 209 MB tape copy, all 298,161 entries, plus the existing
  fixture suite.
- Malformed evidence: each malformed case in the framing error path (`_spawn_frames` and its `FeedError(err)` raise, `feed.py:303`, `:329`) produces
  the same `FeedError` text on stderr and exit 2; the `meta.malformed` count written to the identity index (`feed.py:548`) is unchanged.
- Partial and truncated input: a tape cut inside an entry, a missing trailing newline, a bad envelope digest, an unknown verified-store row, a
  directory swap during the pass (`records.py:96` check).
- Concurrency: a writer appending while the reader holds the captured size.
- Exit-code and stream contract: stdout is only the payload; diagnostics only on stderr; killing the process mid-write leaves the verified store
  consistent (sqlite transactions).

**Numerical benefit threshold (derived from 2.2 and 2.3):**
- Cold `wall show --owner genome`: user time ≤ 1.5 s (≥10× below 15.2–15.5 s), elapsed ≤ 2 s, peak RSS ≤ 70 MB, output byte-identical.
- `entries` full tape: user time at least 5× below the Python parse plus verify on the same tape. This number is a target. The measured Python
  baseline for the full `entries` path is not yet taken (2.6).
- No claim of speedup is made here. These are thresholds the first prototype must meet, measured on a preserved copy.

**Invariants:** the tape is never modified by the slice; every record is verified before it is trusted; malformed and unknown input evidence is
preserved (`parsing-policy.json`; `docs/protocol-boundaries.md`); a missing or unknown result stays UNKNOWN; unknown exit codes are unobserved, never
GREEN.

**Actual-running-consumer observation:** after promotion, journal `Consumed` lines for `mishe-wake@genome` and `mishe-wake@senses` and for
`mishe-producer-readings`, compared with the pre-cutover window of equal length, plus one timed cold `wall show` on the live tape, plus a counter of
`mishe-tape` exits by code (from the caller's log line).

### 3.4 Python-first steps (language-independent, do before or instead of T1)

- S0: hoist per-record work out of `_verify_records` (one directory fd per pass; compare home paths once; batch verified-store lookups). Benefit
  threshold: wall show user time ≤ 10 s (≥ 35% below 15.2 s), verified before any Rust decision. This is a hypothesis from 2.3, not a measured result.
- S1: derived role projection for cold readers. Benefit threshold: ≥10× as in T1, output byte-identical to `_force_full`. Its rollback is deleting the
  derived file. Overlaps the verified store, so the measured benefit of S0 comes first.
- The two can be combined. If S0 and S1 meet their thresholds, T1 must beat the combined baseline by the threshold in 3.3 or be abandoned (section
  5.2).

## 4. Failure, release and recovery acceptance

### 4.1 Boundary: T1 (`mishe-tape`)

| Case | Expected behaviour | Exists today | Unproven |
|---|---|---|---|
| Termination before a verified-store commit | Store unchanged; retry reads tape again | sqlite transactions and batching (`records.py:299`) | Kill during batch |
| Termination after commit | Stored verifications stay valid; no tape change | Verified-store identity check | Across processes |
| Exec or spawn failure | Python treats exit other than 0/2 as unobserved | Producer convention (`producers.py:26-43`) | For `mishe-tape` |
| Child exit propagation | 0 ok, 2 refused, other unobserved | Producer convention | Fault injection |
| stdout / stderr | Payload only on stdout; diagnostics on stderr | Producer detail file | For the new contract |
| systemd SIGTERM / SIGKILL, descendants | Contained by `KillMode=control-group` | Yes, for producers and wakes | Under `mishe-tape` |
| Lock lifetime | Caller holds shared lock during capture only (`LOCK_SH` at `feed.py:500`, checked at HEAD) | Yes | Across the subprocess call |
| Partial, truncated, malformed input | Same `FeedError` text; exit 2; tape untouched | `_spawn_frames` (`feed.py:303`) | Rust parity |
| Rename / fsync durability | Verified store committed by sqlite; no rename needed | sqlite durability | — |
| Interrupted update of the binary | Old release stays pinned until promotion succeeds | Pin mechanism | Needs a test |

### 4.2 Boundary: S1 derived projection file

| Case | Expected behaviour | Exists today | Unproven |
|---|---|---|---|
| Termination before rename | Temporary file ignored | — | Needs test |
| Termination after rename | Valid file or fallback | Process-local checkpoint validation (`Feed._read_checkpoint`) | Cross-process |
| Partial or foreign file | Fall back to full scan; tape untouched | `FeedError` on corrupt index (`Feed._read_checkpoint`, raises at `feed.py:1080`); fallback path not re-verified at HEAD | Cache-specific cases |
| Fsync and rename | Fsync temp file, then rename | Not present | Needs test |

### 4.3 Release and recovery (any boundary)

- Release: committed-snapshot pin only; no build on the live host; artifact integrity by sha256 manifest.
- Rollback: a single pin revert to the retained prior release (e.g. `releases/4a4b94ce…`). The derived file (S1) is deleted, not migrated. T1's
  rollback is the pin revert, because the Python predecessor lives in the prior release directory. Nothing else changes.
- Acceptance: observation of the real consumers (section 3.3) after promotion, automatic rollback on failed observation (`AGENTS.md`).

## 5. Policy, abandonment and review

### 5.1 Ordinary versus strong change

The delivery code no longer classifies a change by its paths: `release_classification`
returns `ordinary` for every diff, and there is no strong request path. The table
below is therefore this plan's own commitment about which changes get the extra
checks, not a description of a gate that selects them.

| Change | Class | Reason |
|---|---|---|
| S0 hoisting | Ordinary if verification rules are unchanged (proved by the byte-identical test); otherwise strong | Touches `feed.py` and `records.py`, which are in `parsing-policy.json`. |
| S1 derived file | Ordinary if verification and lock are unchanged | Touches the feed reader; a fresh reviewer is still recommended after delivery. |
| S2 `readings` cadence | Strong | Scheduler change (`duties.json` `every`/`max_age`). Needs activation, revert and reapply checks, plus a fresh review after delivery. |
| S3 doctor diagnosis | Ordinary (diagnosis only) | No behaviour change until cause is known. |
| T1 `mishe-tape` | **Strong** | Protocol boundary, verification, durable verified store, delivery of a binary. |

For any strong change, the required checks cannot be compressed or skipped:
1. Deterministic activation check: the new path is the one the real consumer calls, shown by observation, not by a unit test.
2. Deterministic revert check: the pin revert returns the consumer to the predecessor, and the consumer's output is unchanged.
3. Deterministic reapply check: reapplying the same pin reproduces the same observed behaviour.
4. Promotion follows those checks, with automatic rollback on failed observation.
5. A fresh reviewer who did not author the change examines it after delivery. The author cannot review it, and a defect it finds is a new commit and
   another pin move.

These checks are defined here, not executed. The owner's one-day target does not waive them.

### 5.2 Abandonment conditions

- T1 is abandoned if the byte-identical acceptance test cannot pass on the full tape, if the serialization cost in section 6 exceeds the Python parse
  cost, or if S0 plus S1 meet their thresholds and T1 cannot beat the combined baseline by the threshold in 3.3.
- S1 is abandoned if output differs from `_force_full` or if the derived file can be trusted only by bypassing verification.
- Any Rust step is abandoned if it needs a resident process or IPC to be useful.

### 5.3 What would change the recommendation

- A profile of `discover scan` showing the cost is scanner logic, not tape iteration: this raises S2 or R2.
- Evidence that wakes do not call `wall show` cold: S1's benefit falls to producers only.
- Superlinear parse or verify cost in tape size: strengthens T1.
- A cold-cache measurement much larger than the warm one: strengthens S1.
- S0 meeting its threshold: lowers the case for T1.

## 6. 24-hour critical path, go/no-go and build headroom

### 6.1 Go/no-go (decision made before any build)

**Decision: NO-GO for delivering T1 as a running Rust core slice in 24 hours.** The reasons are measured or verified, not estimated:

1. Single-authority: T1 must own verification for both `entries()` (44 callers) and `role_entries()` (4 callers). Moving only one path leaves two live
   verifiers. Owning both means a whole-tape handoff from Rust to Python for `entries()`, and the serialization cost of that is UNKNOWN (2.6).
2. Verified-store coupling: verification uses `records.py` sqlite (`records.py:229-323`) and sha256 envelopes (`records.py:208`). T1 must own that
   store or leave Python doing per-record sqlite calls, which the profile identifies as a large share.
3. Strong change: T1 is a protocol and verification boundary. The required activation, revert and reapply checks and the post-delivery fresh review
   (5.1) cannot be compressed.
4. Toolchain not pinned: no `rust-toolchain.toml`, no `Cargo.lock`. Pinning them and resolving the offline graph is a build step, which is not
   authorized now.
5. Byte-identical acceptance on 298,161 entries has not been exercised by anything.

**The go condition for a later assignment (all must hold):**
- G1 — Serialization: a measured prototype handoff (not authorized now) shows the Rust→Python `entries` handoff costs no more than the Python parse it
  replaces, on a preserved copy.
- G2 — Speed: a measured prototype shows user time ≤ 1/5 of the Python parse plus verify path on the same tape, with byte-identical output (3.3
  thresholds).
- G3 — Headroom: all build triggers in 6.2 pass at build time.
- G4 — Pin: a `rust-toolchain.toml` and `Cargo.lock` committed, with the dependency graph verified offline against `~/.cargo/registry`.
- G5 — Review: a fresh reviewer assigned, and the strong-change checks in 5.1 scheduled.
- G6 — Rollback: the prior release retained and the pin revert rehearsed on a copy.

**What would say no (any one):** G1 or G2 failing on the preserved copy; the byte-identical test failing on the full tape; the malformed-evidence test
changing any `FeedError` text or `meta.malformed` count; a reviewer rejecting the single-authority plan.

**Safe trigger for collecting G1 and G2:** these need a prototype, which is an implementation assignment. Investigation can collect the cheap parts
now: the full-tape `entries` Python baseline (the same guard as 2.1, one repetition, on a preserved copy when the trigger in 2.6 passes).

**What still slips if no-go:** the Python-first steps S0 and S1 are not blocked by T1. They can proceed on their own assignments, and their results
decide whether T1 is still needed.

### 6.2 Build headroom prerequisites (from 0:op, applied to any build)

Measured values at 23:46Z are shown; each trigger is checked again immediately before a build.

| Prerequisite | Trigger | Value at 23:46Z | Result |
|---|---|---|---|
| Memory available | MemAvailable ≥ 8 GiB (MemFree is not a useful signal: page cache holds 28 GB) | 28.2 GB | pass |
| Memory pressure | `/proc/pressure/memory` some avg10 ≈ 0 | avg10 0.00 | pass |
| CPU load | 1-min loadavg < 4 | 0.96 | pass |
| Revival timer | `plant-mishe-revive.timer` active; last service `Result=success`; not recovering from a trip | timer active, last trigger 23:42:16Z, `Result=success` | pass |
| Containment | `/var/lib/mishe-containment/tripped` absent | absent | pass |
| Mind windows | no `mishe-wake@*` running and no wake starting within the build window | not checked in this pass | UNKNOWN; must be checked immediately before build |
| Niceness and caps | build under `nice -n 19`, `--jobs 2` (`CARGO_BUILD_JOBS`/`MISHE_BUILD_JOBS`), and a transient cgroup with `MemoryMax` set below the host limit | not applicable (no build) | enforced by `tools/install-rust-binaries.sh` and `tools/delivery_check.py` since §10.49 |
| Location | build once in a throwaway directory, outside the repo checkout and outside `src/` | not applicable | enforced: both paths set `--target-dir` to `$MISHE_BUILD_CACHE`, else `/mnt/mishe-scratch/mishe-cargo-target`, else the site cache. Since `8cc899867` (2026-12-17) a scratch or spare mount on the same device as the guard's `/var/tmp` probe is skipped (here both are `/dev/nvme1n1p1`), and the site cache is used instead; see §10.81 |

Since the 07:06Z stall was the root device's own throughput and not host load
(§10.49), these triggers bound host contention but cannot make a root-resident
write burst fast. A build that writes to root — a cold cargo registry fetch, for
instance — can coincide with an fsync tail at any load, so when a stall is
diagnosed, record whether the build wrote to root before blaming its jobs.

If any trigger fails: no build. The slice slips. The Python path stays authoritative, and the Python-first steps continue on their own assignments.

### 6.3 Critical path (24 h planning target, conditional on the go conditions)

Effort estimates are rough planning figures for a skilled author, not guaranteed. They are shown so the owner can see where the 24 hours goes. Items
marked **blocked** cannot run inside this investigation.

| # | Step | Effort | Status |
|---|---|---|---|
| 0 | Decision: go/no-go (6.1) | 0.5 h | done here: NO-GO |
| 1 | Pin toolchain (`rust-toolchain.toml`, 1.97.0) and generate `Cargo.lock` offline | 1 h | **blocked** (build/implementation) |
| 2 | Write the byte-identical harness against the Python path on a preserved tape copy (fixture + full tape) | 3 h | **blocked** (implementation) |
| 3 | Prototype `mishe-tape entries` and `role` in a throwaway directory, measure G1 and G2 | 6 h | **blocked** (build) |
| 4 | Malformed-evidence and concurrency tests | 3 h | **blocked** |
| 5 | Cutover patch: delete predecessor paths, wrap `entries()` and `role_entries()` | 4 h | **blocked** |
| 6 | Fresh strong-change review (not the author) | ≥ 2 h, asynchronous | **blocked** (needs a reviewer) |
| 7 | Activation, revert and reapply checks, then promotion, then observation of real consumers | 2 h plus observation window | **blocked** |
| — | Total planning estimate | ≈ 21.5 h of work (steps 0–7), plus review and observation waits | exceeds 24 h once review and observation are counted |

Even if steps 1–7 went smoothly, the observation window and review waits take the path past 24 hours. The owner's one-day target therefore slips.
Nothing in this path can be compressed without skipping a required check (5.1).

## 7. Remaining UNKNOWNs

1. `mishe feed` whole-tape cost and peak RSS (2.6).
2. Parse and verify scaling against tape size (2.6).
3. Cold-cache `wall show` timing (2.6).
4. Cold tape scans per wake and their share of 339 wake runs/day (2.6).
5. `discover scan` profile split: tape iteration versus scanner logic (2.6).
6. Per-run CPU for `dispatch` and `host-capacity` (2.4).
7. Cause of `doctor`'s 25 exit-1 runs and 25 RED lines (2.4).
8. Whether `observer-checks`' child check programs (`checks-runner`, line 256) read the tape. Its own runner does not (1.3).
9. Live behaviour of the 5 commits between the pin and HEAD (0).
10. The OOM: the killed process and whether `role_entries` or the tape path was involved. The journal confirms the events at 13:09:53Z, 13:53:03Z and
    13:57:02Z but not the cause (1.4).
11. Whether the Rust crate graph resolves fully offline from `~/.cargo/registry`; no `Cargo.lock` exists (0).
12. Serialization cost of the Rust→Python handoff for `entries()` (6.1 G1).
13. Full-tape `entries` Python baseline (not yet measured, 6.1).
14. Whether the `mishe-wake` processes are in a mind window during any build (6.2).
15. Malformed-evidence form: `FeedError` text and the `meta.malformed` count are identified (`feed.py:283-310`, `:527-576`), but the full list of
    malformed-evidence artifacts the repo keeps is not inventoried.
16. The 2026-11-03 OOM time mismatch with the `feed.py:1330` comment (1.4).
17. Test coverage of the verified store under concurrency (2.5 covers role views, not `records.py` concurrency).

## 8. Implementation status (owner update: the inner rust-plan mind owns delivery)

This section records what is implemented and what each state means. Terms follow the owner's ladder: **committed**, **reviewed**, **activated**,
**observed**, **recovered**. Each is a separate fact; none implies the next.

### 8.1 First Rust core slice: narrowed to framing

The verifier cannot be the first slice alone. `Feed.entries()` (44 callers) and `Feed.role_entries()` (4 callers) share record verification and the
verified store, so a verification-only slice would either duplicate it or pull in the whole protocol boundary. Framing is a separate responsibility
with one authority. `iter_feed_entries` is the only framing function: both `_iter_streamed_feed` (`feed.py:149`) and `_iter_parsed_feed`
(`feed.py:231`) pass through it (`feed.py:259`). The first slice is therefore framing only: header, body and terminator rules, line splitting, and
sequence/timestamp checks. Verification, the verified store and the role fold stay in Python.

Implemented in `rust/mishe-tape/`, a dependency-free crate pinned to Rust 1.97.0 (`rust-toolchain.toml`, `Cargo.lock` committed):
- `rust/mishe-tape/src/frames.rs`: `split_lines` (the `str.splitlines` break set, CRLF as one terminator), `Framer` (state machine with the same line
  indexes and error texts as `iter_feed_entries`), and `read` (streaming, one segment and one entry in memory at a time).
- `rust/mishe-tape/src/main.rs`: `mishe-tape frames PATH [--size N] [--start N]`. Output per entry: `E <seq> <timestamp> <source> <body-bytes>\n`
  followed by the body bytes and `\n`. Exit 0 when the range frames, 2 on a framing fault (the Python `FeedError` text on stderr, after every entry
  before it), 1 on usage or I/O.
- 8 Rust unit tests (`cargo test --offline`), and `tests/test_mishe_tape_frames.py`, a differential test against the checkout's Python reader. It runs
  when `MISHE_TAPE_BIN` names a built binary and skips otherwise. With the binary it passes 4 tests and 18 subtests.

### 8.2 Verified results

Differential against the pinned Python `_iter_streamed_feed` (site-local harness under `artifacts/rust-plan-20261107/diff/`, not committed):

| Input | Result |
|---|---|
| Live `chat.log` prefix, 209,446,794 bytes, all framed entries | **298,163 entries identical**, no first difference, both streams end together |
| 22 malformed or edge fixtures (bad dates, leap years, bad hour and second, 7-digit fraction, sequence gap, unterminated, empty body, bad body prefix, no trailing newline, `v1 ` prefix, bad source, CR/VT/NEL/LS inside bodies, CRLF, header without newline) | 21 identical, including every `FeedError` text |
| Invalid UTF-8 byte in a body | Both stop with a fault and no entries before it; **only the decoder's own text differs** (documented exception) |

Before the streaming fix the Rust side was correct but held the whole range in memory (485 MB peak). The fix is measured below. The comparison caught
two real divergences during development, both fixed: the timestamp range check ran before the sequence check, and the first UTF-8 fixture was not
really invalid.

Measurements (live tape prefix, same guard as 2.1, three repetitions each; samples under `artifacts/rust-plan-20261107/timing/`):

| Measurement | User (s) | Sys (s) | Max RSS |
|---|---|---|---|
| Python framing only (`_iter_streamed_feed`, no verification) | 1.80–1.84 | 0.17–0.19 | 34 MB |
| Rust `mishe-tape frames`, streaming | 0.46–0.47 | 0.04–0.05 | 2.4 MB |
| Python consuming the Rust stream into `FeedEntry` objects (handoff) | 0.47–0.51 | 0.06–0.08 | 21 MB |
| Rust child during that handoff | 0.48 | 0.08–0.09 | — |

So a framing pass costs about 1.8 s of Python CPU today and about 0.95 s with the Rust framer plus the Python handoff, with less memory. That is about
0.85 s saved per full-tape framing pass. Against the cold `wall show` baseline of 15.2–15.5 s user, the framing slice alone saves about 5%. **The
large cost is verification (about 66% of profiled `wall show`, section 2.3), and this slice does not remove it.** No claim of a larger speedup is
made.

### 8.3 States

| State | Status |
|---|---|
| Implemented | Yes: `rust/mishe-tape/` and `tests/test_mishe_tape_frames.py` are committed, and `feed.py` frames through the binary. |
| Committed | `9f94ede6` (crate, test, plan), `a8590afb` (absolute offsets, resume at byte offset, `--offsets`), `270fec06` (ASCII-only header digits) and `a995031a` (feed cutover; retires the Python framer). |
| Reviewed | **Yes.** The `a995031a` moving-pin gate review was clear (`check-moving-pin-a995031a.out`, phase `reviewed`), and the `e90292ba` delivery that made the cutover stick reviewed the feed/framing path clear (`check-moving-pin-e90292ba.out`). Feed reading is a protocol boundary (`parsing-policy.json`), so the cutover is a strong change; the reviewer was not the author. |
| Activated | **Yes.** The cutover has been carried by every pin since `e90292ba` (2026-11-08 11:14Z). The live pin is `7ce12523` (`runtime/current`), delivered 2026-11-09 18:01:38Z with `delivery_verified` true (`operator/plans/moving-pin-20261105/delivery/deliver-run-173429.log`). |
| Observed | **Yes.** Live consumers after the pin move wrote fresh role projections through `feed.role_entries` -> `_iter_streamed_feed` -> `mishe-tape` (`$SITE/feed.role-cache/{genome,rust-plan,health}.json`, 18:29-18:32Z), and `mishe-producer-readings` completed under the pin at 18:07/18:17/18:27Z. A controlled `parse_feed` under the pin's source framed a fixture through the installed binary. |
| Recovered | Not applicable: no failure of this slice required recovery. The `a995031a` moving-pin was reverted once at 2026-11-08 11:07Z because a consumer fence saw a live `mishe-producer-devto.service`; the same bytes were re-delivered by `e90292ba` at 11:14Z. |

Trailers: the crate commits were authored outside a wake and carry only the Claude coauthor line. The cutover and later slices were delivered through
the plant's `deliver.sh` gate, not by a wake release request.

### 8.4 Cutover steps (done)

1. `feed.py` cutover: `_iter_text_lines` and `iter_feed_entries` are replaced by a subprocess reader of `mishe-tape frames`. Done in `a995031a`; no
   Python fallback remains.
2. Retire the second framing implementation: `_frame_offsets` is replaced by `mishe-tape frames --offset N --offsets`. Done in `a8590afb`; `feed.py`
   passes the captured handle's inode via `/proc/self/fd/N` (`feed.py:200-208`), so the bytes come from the inode the caller locked.
3. Unicode-digit divergence closed: the Rust header parser accepts ASCII digits only, and `feed.py`'s `HEADER_RE` was changed to match (`270fec06`).
4. Build provenance: the binary is built from `rust/mishe-tape` with the pinned toolchain and installed site-locally at `$SITE/bin/mishe-tape`,
   hash-pinned by `$SITE/bin/mishe-tape.install.json` (`12dde4d2…ba710`, source `a8590afb`). It is not inside the release tree; the release carries
   only `bin/mishe`. The site-local install is a deviation from the original release-layout proposal, and it is what the live consumers resolve.
5. Strong-change review and delivery: the moving-pin gate reviewed the cutover clear (`e90292ba`, 2026-11-08 11:14Z) and delivered it again with the
   current pin (`7ce12523`, 2026-11-09 18:01:38Z, `delivery_verified` true), with the activation/revert/reapply verify exercised.
6. Rollback: a pin revert to a pre-cutover release restores the Python framer, which is retained (`releases/e5a3f4e4…`, `releases/4a4b94ce…`). The
   revert was exercised by the delivery's `revert`/`revert-observe` steps.

### 8.5 Go/no-go, updated

- **GO, done:** the framing core was built, tested in a throwaway directory, proved byte-equal on the live tape, committed, reviewed and delivered.
  The cutover is live and observed (8.3).
- **24-hour target:** met for the framing slice. The crate was committed 2026-11-07/08 and the cutover has been live since 2026-11-08 11:14Z. The
  whole core was not migrated in that time, and no claim is made that it was.
- **Next slice (verification, B):** needs the verified-path benchmark (8.6 item 2) and the offline `rusqlite` build cost under the headroom rule.

### 8.6 Remaining UNKNOWNs (updated)

1. Verification's cost split after framing: the per-record share (sqlite lookups, path bookkeeping) is still measured only by the single profile
   (section 2.3), not by a benchmark.
2. Serialization cost on the **verified** path: framing handoff is measured (0.5 s); the verified-entry path is not.
3. Cold-cache timing (not measured; cache dropping is forbidden).
4. The acceptance comparison named in 9.3 A — journal `Consumed` lines for `mishe-wake@genome`/`mishe-wake@senses` against a pre-cutover window, and a
   cold `wall show --owner genome` — has not been taken; the live observation is the role-cache and producer evidence in 8.3.
5. The 2026-11-03 OOM cause (1.4).
6. Whether the site-local `mishe-tape` install (8.4 step 4) is acceptable as the permanent provenance mechanism, or whether the binary should move
   into the release tree.
7. The live pin is `7ce12523`; HEAD has moved past it with other minds' commits (engine router, view readability). Their live behaviour is not this
   slice's evidence.

## 9. Executed plan and progress table (48 h, operator direction 2026-11-08)

Source: the operator's 48-hour direction (`operator/vision-48h-20261108.md`, DM 298202). It asks for an executed plan of what to migrate, with an
inventory, ordered slices, each predecessor, its authoritative consumer, acceptance, rollback and build budget, and as many slices live and observed
as evidence allows, starting with the tape read/verify slice. Rules that stay: no shadow implementations (each cutover retires its predecessor),
strong review and revert/reapply checks through Genome's delivery path, containment and headroom, and inner delivery never depending on outer panes.

Measured numbers are the ones in sections 2 and 8. Nothing here is a new speedup claim.

### 9.1 Progress table (updated 2026-11-08)

| Slice | State now | Evidence | Next step |
|---|---|---|---|
| **A. Tape framing** (`mishe-tape frames`) | **Live and observed.** Cutover committed (`a995031a`), reviewed clear (`e90292ba` gate), delivered (`7ce12523`, delivery_verified 18:01:38Z). Every pin since `e90292ba` (2026-11-08 11:14Z) carries it. Live consumers wrote fresh role projections through the binary (`$SITE/feed.role-cache/{genome,rust-plan,health}.json`, 18:29-18:32Z) and `mishe-producer-readings` completed under the pin. | Differential test 5/5 with the committed artifact (`MISHE_TAPE_BIN`). A fresh build from HEAD in a throwaway dir (1.97.0, `--locked`) has the same SHA-256 as the artifact (`12dde4d2…ba710`). | Take the cold `wall show --owner genome` before/after comparison (9.3 A) if a direct end-to-end observation is wanted; the role-cache evidence already shows the live path. Next migration target is B (verification). |
| **S0. Python hoist in `_verify_records`** | **Delivered and observed** (2026-11-10). Commit `7e87f218`; the plant's moving-pin driver delivered it with `b06ae51b` (delivery record `.mishe-tauftauf/patches/moving-pin-b06ae51b.json`: phase `applied`, `delivery_verified true`, fresh gate review clear, activation/observation/revert activation/revert observation all exit 0). `runtime/current` points at `releases/b06ae51b…`, whose `feed.py` carries the hoist (`_same_home`, one `entry_home` for the pass). **The 3.4 threshold was not met**: the cold `wall show --owner genome` is ~13 s user, not ≤ 10 s. Section 10.10. | Same-tape A/B on the live tape, one open descriptor shared by both sides, three fresh processes each: live 4.20 / 4.19 / 4.25 CPU-s and 556.7–556.9 MB peak RSS vs baseline 6.15 / 6.17 / 5.88 CPU-s and 611.9–612.2 MB, over 299,302 entries with an identical entry digest (`9a8c3c1f…b3e2e`). The hoist is worth about 1.9 CPU-s and 55 MB and changes no entry. | S0b: the cold read's remaining cost is the per-entry verification pass, not `pathlib` (section 10.10). Batch the role read's verification into one pass — **measured prize: 14.55 → 5.52 CPU-s, identical view digest**. |
| **B. Tape verify and verified-store lookup** (`mishe-tape verify`/`entries`) | **Live and observed** (2026-11-11). The cutover streams record-bearing entries into one `mishe-records verify` child per site home; `patches/moving-pin-6114caf4.json` is `phase=applied` with `delivery_verified`, and the delivered pin is `releases/6114caf4…` (`feed.py` sha256 `f5b556a4…`). Paired live A/B: identical view digest at one tape state, 2.03–2.11 CPU-s (25–26%) removed from the cold role read. Sections 10.18–10.20. Original note, now superseded: A is observed live and S0 is measured, so B's remaining prize was known: after S0's pathlib cut, what is left of the verification cost is the sqlite work (196,303 `execute` calls per cold read). | Verification is about two thirds of profiled `wall show` (2.3). The cold read's split, measured live: 5.83 CPU-s with verification, 1.40 without, so 4.43 CPU-s is verification (section 10.9). | Take S0 first: it removes about 1.6 CPU-s of the 4.43 without Rust, so B's baseline is smaller and B's own work is only the sqlite lookup. The build graph was then checked (section 10.13): `cargo build --offline` cannot resolve `rusqlite` at all, but a fetched build costs 39.5 s single-core wall, 378 MB peak RSS and 24 lock packages, and the bundled store interops with Python's `sqlite3` in both directions. |
| **C. Role projection** (`mishe-tape role`, cold-cache derived file) | **Abandoned on measurement** (2026-11-11, §10.21). The derived-file benefit C was to introduce already exists: `367e3775` (2026-11-09, in the live pin) persists the verified projection to `$SITE/feed.role-cache/<role>.json`. Paired A/B at one tape state: the live cache path is 0.218–0.281 CPU-s, the forced rebuild 5.685–5.703, same digest `542b02a0…`. No prize left to win, and a second projection owner would break single authority. | Cold `wall show` 15.2 s user and "the cache is process-local (`feed.py:53`)" were the pre-`367e3775` premise; both are stale (§10.21). | Do not build. §9.2's "Cold role projection 15.2 s user" row is retired by the same measurement. |
| **Senses baseline** (measurement, not migration) | Not started. Needs its own declared duty, not an edit to `rust-plan-progress` (wall, section "Senses baseline"). | Source artifacts already exist under `artifacts/rust-plan-20261107/`. | Declare the duty with its own `max_age`. It reads UNKNOWN when evidence is missing or stale. |
| Producers (`readings`, `doctor`, `observer-checks`) | Not scheduled for migration. Diagnosis first. | 5.9k, 2.9k and 2.5k CPU-s per day (2.4); fresh systemd table at pin `7ce12523`: `readings` 890 CPU-s / 6 h (36 runs, ~24.5 CPU-s each), 870 MB peak. `doctor` has 25 exit-1 runs, cause now named as transient unit-file drift (30 RED in ~576 runs over 48 h, dominated by `mishe-wake-<role>.path`, §10.21). | The `readings` cost is now profiled on the live plant and S2 is decided: see section 10. The slice is a Python slice (unused whole-tape reads, one snapshot per scan, cadence), not a Rust slice. |
| **S2.1. Delete the tape reads that feed nothing** | Implemented (2026-11-10). `_mind_role_coverage` took an `entries` argument it never read; three readings read the whole tape to fill it and discarded the result. | AST-verified: `discovery.py:980` reads `home`, `role`, `now` and not `entries`. Fresh-process A/B of one live scan: 31.56 CPU-s before, 31.58 after, 74 observations both times. **A deletion, not a speedup** — an earlier 37% figure came from running both variants in one process and was wrong. | Committed with 4 regression tests that fail if a tape read returns to these readings. S2.2 (one physical tape read per scan) delivered; S2.3 (cadence) refuted by measurement 2026-11-11 (§10.23). |
| **S2.2. One physical tape read per scan** | **Delivered and observed** (2026-11-10). Commit `d3c0c57c` went through the strong gate (fresh gate review, verdict clear) and the delivery record `.mishe-tauftauf/patches/moving-pin-d3c0c57c.json` reads phase `applied`, `delivery_verified true`, with activation, observation, revert activation and revert observation all exit 0. `runtime/current` now points at `releases/d3c0c57c…`. `sample()` takes the cold verified read once and passes it to the three readers; each reader keeps its own read as the fallback. This is a snapshot change, not a window change. | Measured 2026-11-10 10:05Z–10:24Z on the live plant at pin `323a87fe`, counting framer spawns rather than wrapper calls: **three** physical whole-tape reads per scan, 643,103,475 bytes, 16.98 CPU-s, 858.6 MB peak, 74 observations. Call sites: `_mind_artifact_recurrence` (the cold verified read), `_ledger_evidence_binding` (the census read), `_coord_dm_disposition_age` (the disposition read). See section 10.2a. | Acceptance met on the live consumer: physical whole-tape reads 3 → 1 (643,325,541 → 214,457,060 bytes) on the delivered pin, same 74 observations, the three readings' values unchanged field for field, and the readings producer's own CPU below every pre-delivery run. Section 10.2c. S2.3 (cadence) refuted by measurement 2026-11-11 (§10.23). |

### 9.1a Independent replaceability (operator vision addendum, DM 298227, 2026-11-08)

Target: small POSIX programs behind versioned contracts, each swapped as one
atomic binary rename with its own observation and rollback, with no whole-tree
pin move. Each slice's contract is written next to its code (`rust/mishe-tape/CONTRACT.md`
is the template), with a differential test that runs without the Python runtime.

| Slice | Independently replaceable? | Why |
|---|---|---|
| A. Tape framing | Yes, and live | Input is bytes, output is entries or a fault. Its only Python coupling is the caller in `Feed`, which is the cutover. The contract (`rust/mishe-tape/CONTRACT.md`) and the differential test (`tests/test_mishe_tape_frames.py`) exist; the cutover is delivered and observed (8.3). |
| S0. Python hoist | No | Python code in `feed.py`, not a binary. |
| B. Verify and verified store | No, initially | Reads and writes the verified-store format that Python also reads. It stays coupled to the Python `records` layer until the store contract is written. |
| C. Role projection | Yes, after B | Derived file, can be replaced with a binary that takes the tape and role. Coupled to B's store until B lands. |
| Producers | Not planned for Rust | Systemd units; the replaceable unit is the producer script, not the runtime core. |

### 9.2 Inventory of runtime responsibilities

| Responsibility | Measured cost | Python predecessor | Authoritative consumer | Slice |
|---|---|---|---|---|
| Tape framing | 1.8 s user, 34 MB per full pass. Rust 0.46 s, 2.4 MB. | `feed._iter_streamed_feed`, `_iter_text_lines`, `iter_feed_entries`, `_frame_offsets` | `Feed.entries` (44 callers), `Feed.role_entries` (4 callers) | A |
| Tape verification and verified store | About 66% of profiled `wall show`. Not separately timed in Python. | `feed._verify_records`, `records.VerifiedStore`, `records.lookup` | same as above | S0, then B |
| Role fold | About 2% | `feed._role_fold` | `role_entries` (`wall.py`, `wake.py`, `migrate.py`) | C |
| Cold role projection | 0.218–0.281 CPU-s live (persisted cache), 5.685–5.703 rebuild (§10.21). The 15.2 s user figure was the pre-`367e3775` rebuild. | `feed._ROLE_ENTRIES_CACHE` (process-local) + `feed.role-cache/<role>.json` (cross-process, `367e3775`) | same | C — abandoned (§10.21) |
| Identity index | 23.5 MB sqlite, not timed | `feed.py:527-576` | malformed-count consumers | Kept, not scheduled |
| `readings`, `doctor`, `observer-checks` producers | 5.9k, 2.9k, 2.5k CPU-s per day | `producers.py`, the producer scripts | systemd units | Deferred (S2, S3) |
| `discovery.py` scanner | 890 CPU-s / 6 h, 870 MB peak, every 10 min (consumer-perf, pin `7ce12523`); 24.2 CPU-s and 941 MB peak per run at pin `b3d2cd85` (2026-11-10) | `discovery.py` (8,172 lines) | `mishe-producer-readings` | Candidate again (R2 falsified). Measured 2026-11-09 on a tape copy (298,870 entries, 213 MB, 2 GB cgroup cap): one `sample()` makes five `Feed.entries()` calls, but only the first does the verified read (6.2 CPU-s); the other four hit the process-local `_ENTRIES_CACHE` (about 0.01 s each). Unverified read: 1.5 CPU-s, 604 MB peak. The 43.5 CPU-s "cold verified read" from that copy is **retired**: it was measured without an index checkpoint. Against the live tape with a checkpoint the cold read is 6.08 CPU-s and a bounded indexed read is 0.01 CPU-s (section 10.3). The live per-run cost is now explained: 67.7% of the cold read is record verification, and the scan read the whole tape three times before S2.2 and reads it once now. See section 10 for the S2 decision. |
| Dispatch, host-capacity, budget | Cheap by design; no CPU sample; containment-adjacent | `producers.py`, `budget.sh` | units | Rejected (R4) |

### 9.3 Ordered slices, with acceptance, rollback and build budget

**A. Tape framing.** Retires `_iter_text_lines`, `iter_feed_entries` and `_frame_offsets` in `feed.py`. Consumers: the streamed read path under
`Feed.entries` and `Feed.role_entries`. Acceptance: the live differential stays identical after the `HEADER_RE` change; `feed.py` passes the captured
handle's inode through `/proc/self/fd/N`; a cold `wall show --owner genome` gives byte-identical output; journal `Consumed` lines for
`mishe-wake@genome` and `mishe-wake@senses` are compared with a pre-cutover window of equal length. Rollback: pin revert to `releases/4a4b94ce…`,
which is retained. Build budget: no dependencies, so the build is seconds. Build in a throwaway directory, under `nice`, with at least 8 GB available
and load below 4.

**S0. Python hoist in `_verify_records`.** No predecessor is retired; this is an optimization that lowers the baseline B must beat. Acceptance: `wall
show --owner genome` user time at or below 10 s, with identical output. Rollback: revert the commit. Build budget: none. It is sequenced after A
because both touch `feed.py`.

**B. Tape verify and verified store.** Retires `records.VerifiedStore`,
`lookup`, `store`, `cached_payload`, `verified_store` and
`feed._verify_records`. Consumers: all `entries` and `role_entries` callers,
through A's wrapper. Acceptance: byte-identical output on the full tape; a kill
during a write leaves the store consistent; the threshold in 3.3 (cold `wall
show` at or below 1.5 s user and 70 MB peak RSS); and, measured 2026-11-10
(section 10.14), at least 2 CPU-s of the 2.53 CPU-s store lookup removed with
identical output. The store contract is `rust/mishe-records/CONTRACT.md`.
Rollback: pin revert. The store format is unchanged, so Python reads it again.
Build budget, now measured instead of estimated (section 10.13): six crates
fetched (~5.4 MB), a 24-package lock, a single-core bundled-sqlite C build of
39.5 s wall and 378 MB peak RSS — all inside the headroom rule. The build is not
reproducible offline from a bare checkout, so the release ships a prebuilt
artifact recorded by sha256 (plan 4.3's "no build on the live host" is
unchanged) or vendors the crate set.

**C. Role projection.** Retires `feed._role_fold` and `_ROLE_ENTRIES_CACHE`. Acceptance: output identical to `_force_full`; at least 10× faster cold.
Rollback: delete the derived file. Depends on B. **Abandoned on measurement 2026-11-11 (§10.21):** the derived file already exists (`367e3775`, live)
and a live read is 0.22 CPU-s, 26× below the rebuild this slice would attack, so there is no cold-read prize left to win.

### 9.4 Gates for every apply

- Before any cutover or pin move, tell the operator in one DM, with the slice, the predecessor being retired and the rollback. The vision asks for
  this, and it is not a request for permission.
- Strong change (`feed` reading is a protocol boundary, `parsing-policy.json`): a non-author reviewer, then the activation, revert and reapply checks,
  then a release request from a wake. Genome owns the delivery path.
- Nothing counts as live until a real consumer runs the new path, and the journal and the caller's log line show it.

### 9.5 Would change this plan

- A reviewer rejects the framing boundary. A cutover then stops until the boundary changes.
- S0 meets its threshold. Then B must beat the combined S0 baseline by the 3.3 threshold, or be abandoned (section 5.2).
- Non-ASCII header bytes appear on the live tape. The Unicode-digit fix then becomes a blocking item, not a cleanup.
- The 48-hour target was met for the framing slice: A is live and observed, not waiting. The remaining slices (B, C) are the open work.

## 10. S2 decision: the `readings` duty, measured on the live plant (2026-11-10)

Section 9.1 left S2 as "readings cadence or window-limited tape work", cause
unprofiled. This section settles it with measurements taken against the live
plant at pin `b3d2cd85` on 2026-11-10 07:28Z–07:40Z. Every number below was
produced by a probe in `artifacts/rust-plan-20261107/s2-20261110/`, read-only
against the live tape, run under `systemd-run --user --scope -p MemoryMax=2G
-p CPUWeight=20` at `nice -n 19`.

### 10.1 The duty's measured cost

`mishe-producer-readings.timer` runs `discover scan` every 600 s
(`OnUnitActiveSec=600`). The 07:28:15Z run:

| Quantity | Value |
|---|---|
| `CPUUsageNSec` | 24,194,595,000 (24.2 CPU-s) |
| `MemoryPeak` | 941,236,224 (941 MB) |
| wall | 07:28:15Z → 07:28:41Z (26 s) |
| `Result` | success |

At 144 runs/day this is **~3.5k CPU-s/day** and **~135 GB of peak-RSS
allocation per day** for one duty. Its 941 MB peak sits under the
`MemoryHigh=1G` / `MemoryMax=2G` containment on `mishe-plants.slice`, so this
duty is the plant's largest consumer and the one closest to the guard.

### 10.2 Where the cost goes (one live `discovery.sample()`, cProfile)

| Component | Profiled seconds | Share |
|---|---|---|
| `_ledger_evidence_binding` | 12.60 | 33% |
| — of which the cold `Feed.entries()` read | 11.09 | 29% |
| `_mind_treadmill` | 11.21 | 30% |
| `classify_outcomes` (the `_settle_outcome_join` call) | 7.61 | 20% |
| `_coord_dm_disposition_age` | 2.83 | 7% |
| `_head_rewinds` | 2.21 | 6% |

Total 31.69 CPU-s profiled, 850 MB peak. The five `Feed.entries()` calls cost
**one** cold read (the first: 11.09 s; the other four: about 0.01 s each from
the process-local `_ENTRIES_CACHE`). On top of that the tape is streamed
physically **three** times per scan, 642 MB in total (61 GB/day). The three
rows below are the **wrapper calls** that make those reads; two of them are
one read seen twice, and one names a caller the current tree does not have.
Section 10.2a gives the physical-read count and the real call sites.

| Wrapper call | Bytes | Call site |
|---|---|---|
| `feed.parse_feed` | 214,119,574 | `_mind_treadmill` → `Feed.entries` → the cold read |
| `feed.iter_feed_file` | 214,119,574 | `_ledger_evidence_binding` → `classify_outcomes`, which takes no snapshot |
| `store_census.tape_entries` | 214,119,574 | `_ledger_evidence_binding`, collecting the named record digests |

#### 10.2a Correction: the read table above counted wrappers, not reads

The three rows above are three **wrapper calls**, not three physical reads, and
two of them are one read seen twice. Counting the wrapper calls over-counted
the tape traffic, and one row named a call site that does not exist in the
current tree.

Measured on the live plant at 10:05Z–10:24Z (pin `323a87fe`), counting
`feed._spawn_frames` — the framer is the only thing that reads tape bytes, so
counting its spawns counts physical reads exactly:

| Physical read | Bytes | Call site |
|---|---|---|
| 1 | 214,367,825 | `_mind_artifact_recurrence` → `Feed.entries` → the cold read |
| 2 | 214,367,825 | `_ledger_evidence_binding` → `classify_outcomes` → `store_census.tape_entries` → `iter_feed_file` |
| 3 | 214,367,825 | `_coord_dm_disposition_age` → `iter_feed_file` |

Three physical reads, 643,103,475 bytes, 16.98 CPU-s, 858.6 MB peak,
74 observations. Probe: `artifacts/rust-plan-20261107/s2b-20261110/physical_reads.py`.

Two corrections follow:

- **Rows 2 and 3 of the old table are one read.** `store_census.tape_entries`
  is a generator; `classify_outcomes` consumes it, so the same pass through
  the tape appears under both wrappers. The old table counted it twice.
- **The `classify_outcomes` row named a dead caller.** The old table
  attributed the read to "the `_settle_outcome_join` call". At the time of
  that measurement `_settle_outcome_join` had **no production caller**: an
  AST walk of `discovery.py` found zero references to the name, and a
  repo-wide grep found only its definition, one test, and an old worktree
  copy (`.claude/worktrees/budget-stale-window/`). The read it was credited
  with is really taken by `_coord_dm_disposition_age`. The function and its
  test were then removed (commit `ba10fd52c`, "discovery: remove dead
  `_settle_outcome_join`"), so the name no longer exists in `src/`.

The cold read's call site also moved with S2.1: it was `_mind_treadmill`
before that commit and is `_mind_artifact_recurrence` after, because S2.1
removed the three reads that fed the dead `_mind_role_coverage` parameter and
the remaining cold read is the one a reading that needs it owns.

The three physical reads are therefore: one cold verified read that a reading
needs, one census read that collects the record digests the entries name, and
one disposition read. S2.2's job is to name which of these can be served from
one snapshot, and to prove it with the physical-read count rather than the
wrapper count.

### 10.2b S2.2 implemented: one snapshot serves all three reads

The three physical reads of section 10.2a are **not three responsibilities**.
Two of them are the same entries read twice, and the third is a window of the
same entries. Measured on the live plant on 2026-11-10 (pin `323a87fe`, tape
214,398,317 bytes, 299,230 entries), one process, counting framer spawns:

| Reader | Served from the snapshot | Its own read | Reading unchanged? |
|---|---|---|---|
| `_mind_artifact_recurrence` | 0 physical reads | 0 (it already reads the whole tape) | **yes** — every field identical |
| `_coord_dm_disposition_age` | 0 physical reads | 1 | **yes** — every field identical, `dms=40 … stall=35` both ways |
| `_ledger_evidence_binding` | 0 physical reads | 1 | the verdict is the same; the named-record set is the same |

The snapshot is the cold verified read (`Feed(home).entries()`), 299,230
entries at 6.36 CPU-s. It already exists; the three readers simply ask for
it instead of making their own.

**The census's named-record set is identical.** This was the one open risk,
because the digests are collected from the entry bodies during the pass. A
separate fresh-process probe compared the two sets entry by entry:

    named_snapshot 171,962   named_live 171,962
    named_only_in_live 0     named_only_in_snapshot 0
    sequences only in one 0  sequences with differing content 0

So the census needs no pass of its own: the digests a body names are a
function of the body, and the snapshot's bodies are the live bodies.

**The three readers' window and verification needs are met.**

| Reader | What it needs | What the snapshot has |
|---|---|---|
| recurrence | the whole tape, verified | the whole tape, verified |
| census | the entries, plus the digests their bodies name | the same entries; the digests are the same set |
| disposition | a 6-hour window of entries, unverified | the same entries; the window is a subset it already selects |

The disposition reading streams the tape to keep only the window, so it never
holds the tape; the snapshot is already held by the cold read, so the
disposition reading's window now costs no extra memory.

**The change is a snapshot change, and each reader keeps its own read as the
fallback.** The snapshot's read verifies records and raises on a damaged
record reference; the census's `classify_outcomes` reports such an entry as a
coverage gap instead of failing. So the shared snapshot must be an
optimisation with a per-reader fallback, not a replacement: a shared read that
fails leaves each reader on the read it makes today, and no state word
changes.

**One revision per scan, and the tape grows during a scan.** The snapshot is
one revision of the tape taken at the scan's start; today each reader sees a
revision from its own moment, so the readers already disagree when the tape
grows between them. One revision makes the scan internally consistent. The
measured delta in this probe was zero entries appended during the scan; the
per-scan growth is bounded by what the plant writes in a scan's runtime
(about 26 s), which the next probe must measure rather than assume.

**Implemented.** `sample()` takes the snapshot once (`_scan_snapshot`) and
passes it to the three readers, each of which takes an optional `entries` and
keeps its own read as the fallback. `store_census.collect_named` collects the
digests from a supplied entry list.

Measured on the live plant, one scan per process, same probe both ways
(2026-11-10 10:52Z–10:53Z, tape 214,411,788 bytes):

| | physical whole-tape reads | bytes read | CPU-s | observations | peak RSS |
|---|---|---|---|---|---|
| before | **3** | 643,235,364 | 16.90 | 74 | 858.2 MB |
| after | **1** | 214,411,788 | 15.06 | 74 | 860.0 MB |

The three readings report the same values either way: the recurrence reading
`verified`, the census `drift` with `owed=75 all_bad=202 permanent_loss=123
bound=4722`, and the disposition reading
`dms=40 reply_edge=2 … stall=35 p50=27m p90=151m`. The census's `read_at`
stamp differs because it stamps its own instant.

Probes: `artifacts/rust-plan-20261107/s2b-20261110/shared_snapshot.py` and
`census_named_diff.py`.

#### 10.2c S2.2 delivered and observed on the live consumer

Commit `d3c0c57c` ("discovery: one tape revision serves the scan's three
readers") went through the strong gate and is live. The delivery record is
`.mishe-tauftauf/patches/moving-pin-d3c0c57c.json`: phase `applied`,
`delivery_verified true`, activation code 0, observation code 0, revert
activation code 0, revert observation code 0. The gate's own review was the
fresh reviewer (not the author): "The scoped patch adds a shared verified tape
snapshot for discovery readings with per-reader fallback … The supplied
deterministic test run passed (905 passed, 13 subtests), and no concrete code
defect is visible in the supplied bytes." — verdict clear.

The delivery ran on the plant's own path, under a short activation hold:
check at 11:14:11Z, apply at 11:23:55Z, verify at 11:27:55Z, hold released.
`runtime/current` now points at `releases/d3c0c57c…`.

**Observed on the live pin.** The same probe, run against the delivered pin's
own `src` first on `PYTHONPATH`, one fresh process:

| | physical whole-tape reads | bytes read | CPU-s | observations | peak RSS |
|---|---|---|---|---|---|
| before (pin `323a87fe`, 11:16Z) | **3** | 643,325,541 | 16.37 | 74 | 861.9 MB |
| after (pin `d3c0c57c`, 11:28Z) | **1** | 214,457,060 | 14.57 | 74 | 863.1 MB |

The single read site is the snapshot (`_scan_snapshot` → `Feed.entries`); the
census read and the disposition read are gone from the tape traffic.

**The readings' values are unchanged on the same tape.** A fresh-process A/B of
the old pin and the delivered pin against the same tape (11:29Z–11:30Z),
field for field: the recurrence reading is byte-identical (0 differences); the
census differs only in its own `read_at`/`measured_at` stamps; the disposition
reading differs only in `oldest_open` (`genome:5h36m` against `genome:5h35m`),
which is the age of the same open DM a minute later. Every count
(`dms=44 reply_edge=2 … dispositioned=3 open=41 stall=38 p50=27m p90=151m`)
and every census figure (`owed=75 all_bad=202 permanent_loss=123 bound=4722`)
is the same. The states are the same: recurrence `verified`, census `drift`,
disposition `verified`.

**The live consumer's own accounting.** `mishe-producer-readings.service` runs
the scan every ten minutes, and the kernel accounts it. Three runs on the new
pin against a pre-delivery baseline of 25 runs from 07:00Z to 11:18Z:

| | runs | CPU-s min | median | max | peak RSS median |
|---|---|---|---|---|---|
| before (pin `323a87fe`) | 25 | 23.14 | 24.01 | 26.99 | 904.2 MB |
| after (pin `d3c0c57c`) | 3 | 20.760 | 21.107 | 21.932 | 901.5 MB |

**Every post-delivery run is below every pre-delivery run.** The three runs
after the delivery are 21.932 (11:28:59Z), 20.760 (11:38:52Z) and 21.107
(11:48:55Z) CPU-s. The closest pre-delivery runs were 24.274 and 24.614
CPU-s, and the tape grew throughout the comparison, so the baseline drifts
upward; the nearest comparison is still favourable by about 3 CPU-s.

That is larger than the 1.43 CPU-s the isolated probe predicted, and the reason
is in the probe's own numbers: the probe measured `discovery.sample()` alone,
while the producer also runs the signal wrapper, and the two removed passes
(the census's and the disposition's) were over a tape that grew between them.
The live unit's own accounting is the authoritative measurement; the probe is
the attribution.

The live scan (`discovery/scan-20261110T112856Z-…json`) has 74 observations
and reports the three readings with the same states and values. Its `read_at`
stamp for the census is `11:28:39Z`; the probe's own was `11:29:20Z`. That is
the scan's own clock, not a difference in the value.

Producer numbers: `artifacts/rust-plan-20261107/s2c-20261110/producer-cpu-after.json`.

Probes: `artifacts/rust-plan-20261107/s2b-20261110/physical_reads.py`,
`artifacts/rust-plan-20261107/s2c-20261110/readings_values.py`.

### 10.3 The cold/warm split, measured live (not on a copy)

The 43.5 CPU-s "cold verified read" recorded in the section 9.2 table was
measured on a tape **copy without an index checkpoint**. Against the live
tape, which has a valid checkpoint, the same read is:

| Read | CPU-s | Peak RSS |
|---|---|---|
| `Feed(home).entries()` cold | 6.08 | 613 MB |
| `Feed(home).entries()` second call in the same process | 0.01 | — |
| `Feed(home).view_entries(start=1, limit=200)` | 0.01 | — |

**The 43.5 CPU-s figure is retired.** The live cold read is 6.08 CPU-s, and a
bounded indexed read of the same tape is 0.01 CPU-s. The difference was the
checkpoint's absence, not the tape's size.

### 10.4 The cold read's own split: parse vs record verification

Two fresh processes, same live tape, one with `verify_records=True` and one
without:

| Mode | Total CPU-s | Peak RSS |
|---|---|---|
| with record verification | 6.53 | 609 MB |
| without record verification | 2.11 | 607 MB |
| **difference** | **4.42** | |

**Record verification is 67.7% of the cold read.** It is 196,318 sqlite
lookups plus per-record directory and path bookkeeping — not byte-level work.
A Rust port of the *byte* layer cannot touch it; only the sqlite and
filesystem layer can.

### 10.5 The Rust byte-level fact extractor, measured against the Python it mirrors

`mishe-tape-facts` is built, contract-tested and installed. Measured against
the live tape, with both sides charged for self **and** child CPU (the
Python side spawns the Rust framer, so `process_time()` alone under-reports
it by 4×):

| Side | Facts | Total CPU-s | Peak RSS |
|---|---|---|---|
| Python (`iter_feed_file` + three regexes) | 254,158 | 1.75 | 368 MB |
| Rust (`mishe-tape frames` → `mishe-tape-facts`) | 254,158 | 0.97 | 73 MB (children) |
| whole consumer `_coord_dm_disposition_age` | — | 1.70 | — |

**1.8× on total CPU, and 5× on peak RSS.** The facts agree: 252,750 identical
facts, 0 disagreements. The 1,408 remaining pairs are exactly the contract's
documented `!` deferral (an ASCII digit run touching a non-ASCII byte, where
Python's `\d` matches Unicode digits and the caller must apply the Python
rule). The crate is correct and fast, and it is **not** where the duty's cost
is.

### 10.6 What the cost scales with

Reading frame-aligned prefixes of the live tape in fresh processes:

| Fraction | Bytes | Entries | Total CPU-s | CPU-s per MB |
|---|---|---|---|---|
| 12.5% | 26.7 MB | 46,464 | 0.23 | 0.0086 |
| 25% | 53.5 MB | 76,160 | 0.38 | 0.0071 |
| 50% | 106.9 MB | 120,576 | 0.62 | 0.0058 |
| 100% | 214.1 MB | 299,179 | 1.39 | 0.0065 |

Framing is linear in tape size at about 0.0065 CPU-s/MB. The duty's cost is
therefore **proportional to a tape that grows every minute**; the tape has
reached 214 MB and grows with every wake, message and record on the plant.

### 10.7 The decision

S2 was framed as "readings cadence or window-limited tape work". The
measurements split it into three separate problems, and only one of them is
Rust's:

1. **One cold whole-tape read, shared.** The scan's five `Feed.entries()`
   calls cost **one** cold read: the first parses and verifies 299,179
   entries, the other four are served from the process-local `_ENTRIES_CACHE`
   at about 0.01 s each (section 10.2). The tape is then read physically
   twice more, by the census read and the disposition read, neither of which
   uses that cache. So the redundancy is three physical reads, not five, and
   two of the three are not the cache's to reuse. The physical-read count and
   the three call sites are in section 10.2a; an earlier count of three that
   was really two is corrected there.
2. **Record verification (67.7% of the cold read).** sqlite lookups and
   per-record path bookkeeping. Not byte-level, not Rust's, and the same cost
   that slice B (section 9.3) exists to attack. It needs its own benchmark
   against S0's Python hoist before any Rust decision.
3. **Byte-level extraction (0.97 CPU-s of a 24 CPU-s duty).** `mishe-tape-facts`
   already does this, correctly, at 1.8× the Python's CPU and 5× less RSS.
   Its share of the duty is under 5%. Migrating more byte-level work into
   Rust cannot pay for itself here.

**Decision: the S2 slice is not a Rust slice.** It is a Python slice with
two parts, in measured cost order:

- **S2.1 — delete the reads that feed nothing.** `_mind_role_coverage`
  (`discovery.py:980`) takes an `entries` argument it never reads. Verified by
  AST inspection of the function body: parameters `home`, `role`, `now` are
  read; `entries` is not. Three readings (`_mind_treadmill`,
  `_mind_loop_stall`, `_mind_watch_wait`) read the whole tape and pass the
  result to it. **Measured effect: none on CPU.** A fresh-process A/B of one
  live scan gives 31.56 CPU-s before the change and 31.58 CPU-s after, and
  the whole-tape read count is 3 before and 3 after: the cold read was
  already shared through `_ENTRIES_CACHE` with `_mind_artifact_recurrence`,
  which needs it. An earlier in-process measurement of a 37% saving was
  **wrong** — it ran both variants in one process, so the second variant
  inherited a warm page cache and a populated entry cache. The change is
  still worth keeping: it removes a dead parameter, three reads whose result
  is discarded, and the `FeedError` that a discarded read can raise into a
  swallowed `except (OSError, ValueError)`. It is a deletion, not a
  speedup.
- **S2.2 — one physical tape read per scan.** A scan reads the tape
  physically three times (section 10.2a): the cold verified read that
  `_mind_artifact_recurrence` needs, the census read that
  `_ledger_evidence_binding` takes to collect the record digests its entries
  name, and the disposition read that `_coord_dm_disposition_age` takes.
  **The target is decided by measurement** (section 10.2b): all three can be
  served from one snapshot, which is the cold verified read the scan already
  makes. The census's named-record set is identical from the snapshot
  (171,962 digests, no difference in either direction) and the disposition
  reading's output is field-for-field identical, so this is a snapshot change,
  not a windowing change. Each reader keeps its own read as the fallback, so
  a shared read that fails changes no state word.
- **S2.3 — schedule. Refuted by measurement 2026-11-11 (§10.23).** The duty
  reads 941 MB every 10 minutes, but the stored receipts show the reading is
  *not* slow-changing: 0 of 143 consecutive 10-minute pairs carry an identical
  observation set, and sampling the same series every 1200 s drops a distinct
  verdict word for 20 of 74 readings, three of them tape-derived. The cadence
  is not a free lever; no change was made.

**Rust's place in the readings duty** is unchanged and still real: it is
slice B, the verified-store lookup, where 4.42 of the 6.53 CPU-s cold read
sits. That is a larger prize than anything S2 offers, and S2.1–S2.3 lower the
baseline B must beat rather than compete with it.

### 10.8 What would change this decision

- `_mind_role_coverage` starts using `entries`: then the whole-tape read is
  load-bearing and S2.1 must be re-scoped to a bounded read instead.
- The `!`-deferred facts turn out to change a reading's verdict: the crate's
  deferral is then a defect, not a contract.
- A window-limited read is shown to change a reading's output: windowing is
  then unsafe for that reading and the whole-tape read stands.
- `classify_outcomes` is shown to need the whole tape for correctness: S2.2
  is then a snapshot change only, not a windowing change.
- The disposition read is shown to need entries the census read cannot
  supply, or the other way round: then the two reads stay separate and S2.2's
  target is the cold read instead.
- A shared snapshot is shown to change a reading's state word when the shared
  read fails: then the fallback is wrong and the readers must not share.
- The dead `_settle_outcome_join` is shown to be reachable by a caller this
  tree does not have: then it is live work, not dead code, and it must be
  measured again before any slice is taken against it. (Moot for this tree:
  the function was deleted in `ba10fd52c`; reopening the question means
  restoring it from history, not measuring it in place.)

### 10.9 S0 measured: the pathlib churn is real, and it is Python's, not Rust's

Section 3.4's S0 ("hoist per-record work out of `_verify_records`") was a
hypothesis. It is now measured on the live tape, on the live pin, in fresh
processes.

**The current split.** One cold verified read, unprofiled, one process each:

| Read | CPU-s | peak RSS | entries |
|---|---|---|---|
| `Feed(home).entries()` with record verification | 5.83 | 610.7 MB | 299,240 |
| the same read with `verify_records=False` | 1.40 | 608.1 MB | 299,240 |
| **difference** | **4.43** | | |

**Where the per-record cost sits.** A profiled run of the verified read
(196,301 records verified) shows the cost is dominated by `pathlib` object
churn, not by sqlite alone:

| function | calls | tottime | cumtime |
|---|---|---|---|
| `sqlite3.Connection.execute` | 196,303 | 1.563 | 1.563 |
| `pathlib.Path.__init__` | 495,559 | 0.794 | 0.905 |
| `pathlib._str_normcase` | 392,602 | 0.308 | 1.815 |
| `pathlib.__eq__` | 196,301 | 0.094 | 1.924 |
| `records.cached_payload` | 196,301 | 0.692 | 5.002 |
| `records.lookup` | 196,301 | 0.602 | 3.743 |

The `pathlib` calls come from two sites, and neither is a verification rule:

1. `feed._iter_streamed_feed` builds `Path(home)` **once per entry** (299,240
   times), although `home` is constant for the whole pass.
2. `feed._verify_records` compares `Path(entry.home) == home`, re-wrapping an
   already-`Path` `entry.home` once per record (196,317 times).
   `PurePath.__eq__` compares a cached `_str_normcase`, so a fresh wrapper
   never reuses the cache — the comparison re-normalizes the string every
   time.

**The hoist, measured.** A probe patches exactly those two sites — one `Path`
for the pass, and a direct `str(entry.home) == str(home)` comparison — and
nothing else. No verification rule is touched. Three repetitions, one fresh
process each, whole tape:

| | CPU-s run 1 | run 2 | run 3 | median |
|---|---|---|---|---|
| baseline | 6.46 | 6.38 | 6.17 | 6.38 |
| hoisted | 4.70 | 4.98 | 4.77 | 4.77 |
| **difference** | **−1.76** | **−1.40** | **−1.40** | **−1.61** |

Peak RSS also falls, 610.8 MB to 555.7 MB, because the 196,317 discarded
`Path` objects are not allocated.

**The hoist changes no value.** Every run, both modes, produced the same
digest of the whole read — every entry's sequence, timestamp, source, body and
home, plus every verified payload the pass resolved:

    entry_digest    8c750f7d0bb38d99b02a951855f9cd00291ec44aa3c9eea44c052cab71d0816d
    payload_digest  028390ec2ae778dde542c7b7528a536219a5a788f5fa40d9e6c1ed6ccbd9974b

The payload digest was taken over a bounded window (20,000 entries, 13,755
verified payloads): the sink decodes every verified record it is given, and
decoding all 196,301 costs far more than the read being measured.

**What this changes.** The plan said the cold read's 4.42 CPU-s of
verification is "sqlite lookups plus per-record directory and path bookkeeping
— not byte-level work", and that slice B is where a Rust prize sits. The
measurement says the pathlib part of that is worth about 1.4–1.8 CPU-s **in
Python, with no Rust and no protocol change**. The sqlite part (196,303
`execute` calls, ~1.56 CPU-s profiled) is what is left, and it is what slice B
would have to own.

So S0 should land before slice B is scoped: it takes a quarter of the
verification cost out with a two-line change and no boundary crossing, which
lowers the baseline B must beat and removes work B would otherwise have
reimplemented in Rust. The plan's ordering was already S0 before B; this
measurement says S0's prize is real and sized.

Probes: `artifacts/rust-plan-20261107/s2d-20261110/verified_clean.py`,
`verified_profile.py`, `s0_probe.py`.

### 10.10 S0 delivered and observed: the prize is real, the threshold is not met, and the next cost is the pass structure

S0 is committed (`7e87f218`) and live. The plant's moving-pin driver delivered
it with `b06ae51b`; the delivery record
`.mishe-tauftauf/patches/moving-pin-b06ae51b.json` reads phase `applied`,
`delivery_verified true`, a fresh gate review with verdict clear, and
activation, observation, revert activation and revert observation all exit 0.
`runtime/current` points at `releases/b06ae51b…`, whose `feed.py` carries the
hoist.

**The same-tape A/B.** Both sides read one open tape descriptor, so an append
between the two reads cannot change what either side measured. Three fresh
processes each, whole tape:

| side | CPU-s | peak RSS | entries |
|---|---|---|---|
| live (`b06ae51b`, hoisted) | 4.20 / 4.19 / 4.25 | 556.7–556.9 MB | 299,302 |
| baseline (`d3c0c57c`, un-hoisted) | 6.15 / 6.17 / 5.88 | 611.9–612.2 MB | 299,302 |

The entry digest is identical on both sides (`9a8c3c1f…b3e2e`), so the hoist
changes no entry. It is worth about **1.9 CPU-s and 55 MB**.

**The threshold is not met.** Section 3.4 set S0's acceptance at "wall show
user time ≤ 10 s". Measured cold — the role cache removed before **every**
run, so no side reads a cache the previous run wrote — the live cold read is:

| side | user-s | peak RSS |
|---|---|---|
| live | 13.32 / 12.98 | 73.2 / 73.5 MB |
| baseline | 15.51 / 15.09 | 78.8 / 78.7 MB |

Both sides produce byte-identical output (`171b4e2e…f56d9e`). So S0 saves
about 2.5 s of a cold read that is still ~13 s: **the 10 s threshold is missed
by about 3 s**, and this section records that rather than the earlier,
incorrect figure.

> The first cold measurement of this wake was wrong and is corrected here. The
> probe moved the role cache aside once, before the live runs; the first live
> run was cold, wrote the cache, and every later run (live run 2, both baseline
> runs) then measured a warm cache. That produced "live 12.84 / baseline 0.22",
> which is a cache hit, not a comparison. The corrected probe removes the cache
> before each side.

**Where the remaining ~13 s goes.** A profile of the cold role read
(`Feed.role_entries("genome", _force_full=True)`, the path `wall show
--owner genome` actually takes) attributes it like this:

| function | calls | tottime | cumtime |
|---|---|---|---|
| `feed._verify_records` | **299,304** | 1.81 | 28.73 |
| `sqlite3.Connection.execute` | 196,305 | 2.84 | 2.84 |
| `records.cached_payload` | 196,303 | 0.92 | 8.33 |
| `records.VerifiedStore.lookup` | 196,303 | 1.20 | 6.61 |
| `records._directory` | 196,303 | 0.18 | 5.63 |
| `records.check_pass_directory` | 196,303 | 0.62 | 6.84 |
| `feed._iter_streamed_feed` | 299,305 | 1.74 | 3.31 |

The number that matters is the first one. `_verify_records` is called **once
per entry** (299,304 times), because `role_entries` verifies with
`self._verify_records((entry,))` — a one-entry tuple (`feed.py:931`). Each of
those calls is a whole verification pass: its own `pending` batch, its own
records-directory fd (`records._directory`, 196,303 opens), its own
`check_pass_directory` re-stat of the live records path (196,303 `lstat`), and
its own store flush. The per-pass bookkeeping S0 removed was the *cheap* part;
the pass *structure* is what remains.

**What this changes.** Two things follow.

1. **S0 did not meet its threshold, and its threshold was the wrong target.**
   The hoist removed the `pathlib` churn, which was real, but the cold read's
   dominant remaining cost was never `pathlib` — it is the per-entry pass.
   A slice that removed 1.9 CPU-s from a 15.5 s cold read could not reach 10 s
   on its own. The threshold was set from a 15.2 s baseline that included both
   effects, and it was attributed to the wrong cause.
2. **The next slice is S0b, not B.** S0b batches the role read's
   verification into one pass: one directory fd for the whole read, one
   `pending` batch, one store flush at the end, the same verification rules and
   the same store. It is a `feed.py` change, so it is a strong change
   (`parsing-policy.json` names `feed.py` and `records.py` as boundaries), and
   it needs the activation, revert and reapply checks plus the post-delivery
   fresh review by a reviewer who did not author it (5.1).

   The expected prize is the per-entry overhead the profile attributes:
   ~5.6 CPU-s of `records._directory`, ~6.8 CPU-s of `check_pass_directory`
   and ~2.8 CPU-s of `execute`, less what one batched pass still owes.

   **That prize is now measured.** The same cold role read
   (`role_entries("genome", _force_full=True)`), same tape, same process, with
   `_verify_records` wrapped so the one-entry calls accumulate and flush as one
   pass every 500 entries:

   | side | CPU-s | verification passes | view entries | view digest |
   |---|---|---|---|---|
   | batch 1 (today) | 14.55 | 299,304 | 30,336 | `ff01c9f2…ce905` |
   | batch 500 | 5.52 / 5.55 | 599 | 30,336 | `ff01c9f2…ce905` |

   The view digest is identical on both sides, so the batching changes no
   output. **S0b is worth about 9 CPU-s**, which would put the cold read under
   the 10 s threshold that S0 missed on its own.

   What the prize is made of: with one pass per entry, every record paid for
   its own records-directory fd, its own `lstat` of the live records path and
   its own sqlite commit — 196,303 commits. Batched, the pass is 599 times,
   so the fds, the lstats and the commits are paid 599 times.

   **What S0b changes, stated plainly**, because it is a strong change:

   - The records-directory swap check (`records.check_pass_directory`) fires at
     each flush and at each pass end. Batched, that check fires once per batch
     instead of once per record, so a directory swap is detected **up to 500
     entries later** than today. The pass still fails closed; the detection
     point moves. This is a bound change to a verification boundary and must
     be reviewed as one.
   - The verified store is written in one transaction per batch instead of one
     per record, so a kill mid-pass loses at most one batch of newly verified
     payloads rather than one record's. Nothing verified is lost; only the
     timing of the write changes.
   - Memory: the batch buffers up to 500 entries and their pending payloads
     before the pass runs. This is bounded and small against the 556 MB peak
     the read already has.

   Slice B (the Rust verified-store port) is **not** abandoned, but its
   baseline is now known: with the pass batched, the remaining per-record cost
   is one sqlite `execute` and one `lstat` per record, and B would have to beat
   *that*, not the 196,303 `execute` calls spread across 299,304 passes.

**The live consumer's own numbers moved with the pin.** `mishe-producer-readings`
is the authoritative consumer of this read path, and it runs every ten minutes.
Across the pin move at 15:16:25Z its own journal numbers changed:

| window | runs | CPU per run | peak memory |
|---|---|---|---|
| before the pin (`d3c0c57c`) | 20.42 / 20.46 / 21.63 / 20.97 / 21.92 / 22.07 / 22.24 | 20.4–22.2 s | 903–910 MB |
| after the pin (`b06ae51b`) | 19.87 / 19.83 / 20.05 / 20.91 / 19.58 | 19.6–20.9 s | 852–854 MB |

The producer's peak memory fell by about 55 MB, which is the RSS prize the
same-tape A/B measured (611.9–612.2 MB → 556.7–556.9 MB) seen in the unit
that does the reading. `mishe-doctor` ran under the same pin
(15:58:16Z, 5.49 s CPU).

Probes: `artifacts/rust-plan-20261107/s2d-20261110/s0_same_tape_ab.py`,
`s0_cold_ab.py`, `s0b_profile.py`, `s0b_batch_prize.py`; profile output
`s0b-profile.txt`.

### 10.11 S0b implemented: one verification pass for the role read, measured

S0b is committed (`00abc003`). The role read no longer runs a verification pass
per entry: `_VerificationPass` is now the single implementation of record
verification, and `entries()`, `view_entries()`, `access` and the role read all
run their entries through a pass. The role read holds **one pass for the whole
stream**.

**Measured on the live tape.** Both sides cold (the role cache is moved aside
before every run), same tape, separate processes, through the real path
(`Feed.role_entries("genome", _force_full=True)`):

| side | CPU-s | view entries | view digest |
|---|---|---|---|
| live (`b06ae51b`, a pass per entry) | 14.64 / 14.79 | 30,334 | `1ab098dc…86c596` |
| new (`00abc003`, one pass) | 7.38 / 7.26 | 30,334 | `1ab098dc…86c596` |

The view digest is identical on both sides, so the batching changes no output.
**S0b is worth about 7.4 CPU-s on the cold role read** — close to the 9 CPU-s
the profile predicted.

**What changed, stated plainly.** This is a `feed.py` and `records.py` change,
so it is a strong change (both are named in `parsing-policy.json`):

- The records-directory swap check fires at each store flush and at every
  `VERIFIED_BATCH_ENTRIES` (500) entries, instead of once per record. A swap is
  therefore noticed up to 500 entries later. The pass still fails closed: it
  raises, and it stores nothing from the replaced inode. The whole-tape reader
  has always verified a whole tape under one pass, so this is the bound that
  read already had — the role read now shares it rather than holding a
  stricter one of its own.
- The verified store is written in one transaction per batch instead of one
  per record. Nothing verified is lost; only the write timing changes.
- **A rule the batched design would otherwise have weakened.** Batching shares
  the pending rows across a batch, so a repeated digest could be served from
  the batch without re-checking the file. `records.cached_payload` now checks
  the file's current identity against the identity recorded in the batch before
  serving a pending row, so a record rewritten mid-batch is verified again,
  not served. This mattered: the live tape has 196,304 references to 171,966
  distinct digests, and 23,515 of the repeats fall inside a 500-entry window.

**Tests.** tests/test_records_verified_store.py (removed by 9cecab647) gains three tests, each red
on the old code and green on the new. (Retired: that file and the Python store
it tested are gone since the slice B cutover, §10.17; the file no longer
exists at HEAD.)

- `test_the_role_read_verifies_the_whole_tape_in_one_pass` — the old code
  opened the records directory once per record (6 opens for 6 records); the new
  code opens it once.
- `test_a_batch_verifies_a_repeated_record_against_its_current_identity` — the
  old code did not raise when a record was rewritten after its first
  reference in the same batch.
- `test_a_replaced_records_directory_is_noticed_within_the_batch_bound` — the
  swap check fires within the batch bound and stores nothing from the old
  inode.

`tests/test_feed.py`, tests/test_records_verified_store.py (removed by 9cecab647),
`tests/test_access.py`, `tests/test_wall.py`, `tests/test_wake.py` and
`tests/core/test_wake_lock_preload.py` pass (154 tests).
`python3 tools/check_parsing.py` reports "PASS — no new parsing outside
boundaries; 561 existing legacy sites remain".

**State: committed, not yet activated.** The plant's moving-pin driver
(`deliver.sh` → `rerun.sh`) is the strong path for this range; it re-runs the
deterministic check itself. At the time of writing it refused because
the shared checkout carried another mind's uncommitted edits to
`src/mishe_tauftauf/engine_omp.py`, `engine_router.py` and `wake.py`. Those
edits are not mine and were left alone. The live status is therefore UNKNOWN
until the driver delivers and the pin moves; `runtime/current` still names
`b06ae51b`.

Probes: `artifacts/rust-plan-20261107/s2d-20261110/s0b_live_ab.py`,
`dup_rate.py`.

### 10.12 Framing-reader slice refuted by direct A/B (2026-11-10)

The wall named the framing reader (the Python side of `_iter_streamed_feed`)
as the next slice because the profile attributed ~10 of 30.1 profiled CPU-s to
it (598,755 `BufferedReader.read` calls). Two probes refute that attribution
as a slice:

- **Call split, from the post-S0b profile** (`s0b-profile-head.txt`):
  `_iter_streamed_feed` tottime 1.71 CPU-s, `read` 0.72 (598,639 calls),
  `readline` 0.15, body `decode` 0.28 — the framing block is ~2.9 CPU-s
  profiled, not 10. The profiled shares were inflated by cProfile's per-call
  overhead. The 2.2 M `startswith` calls belong to `wall_text` and the
  `[record]` scan, not framing.
- **Direct A/B on the live tape** (299,381 entries, same spawned framer, same
  materialized tuples, fresh process per run — site-local
  `$SITE/artifacts/rust-plan-20261107/s0c_reader_ab.py` and result
  `$SITE/artifacts/s0c-reader-ab-20261110T2115Z.txt`, not committed): the live per-entry reader
  (readline / read(nbytes) / read(1)) runs **0.59–0.78 CPU-s**; a chunked
  256 KiB in-memory variant of the same framing runs **0.88–1.02 CPU-s** with
  +180 MB peak RSS. The live reader is already the faster variant; there is no
  seam prize in the reader loop.

A third candidate — fast paths around the per-entry scans (`dm_recipient`'s
whole-body `splitlines()`, `verify`'s per-line `[record]` genexpr) — measured
7.36–7.93 vs 7.41–7.42 baseline CPU-s on the cold role read
(`s0c_fastpath_ab.py`), within noise. The remaining cold-read cost sits in the
per-digest verification work the profile names (sqlite `execute` 3.6,
`cached_payload` 10.9 cumulative), which is slice B's target.

**Decision: the framing-reader slice is closed, no code changed.** The next
slice by measurement remains **B** (verified-store lookup batching/port),
whose measured prize on the live store is ~0.65–0.75 CPU-s per cold read
(slice-B re-measure, wall 2026-11-10 20:40Z), and whose structural prize is
retiring 196k per-record sqlite round-trips into Rust.

### 10.13 Slice B's build graph: offline is impossible, the crates must be fetched (2026-11-10)

Section 9.3 asked for slice B's build cost before starting it. Three facts were
measured rather than assumed.

- **The offline graph does not exist.** `~/.cargo/registry/cache` holds 1,054
  crate files; neither `rusqlite` nor `libsqlite3-sys` is among them. Only their
  sparse-index metadata is cached (versions to 0.40.1). A throwaway probe
  (rusqlite 0.31, feature `bundled`) resolved its lock from that index and then
  failed: `error: failed to download fallible-iterator v0.3.0` /
  `attempting to make an HTTP request, but --offline was specified`. Slice A
  builds offline because it has no dependencies; B cannot.
- **The network is open**, so a fetched build works — `static.crates.io`
  returned HTTP 200 in 0.36 s for a crate file, and the build below succeeded.

| Quantity | Measured |
|---|---|
| crates fetched | 6 (`rusqlite`, `libsqlite3-sys`, `hashlink`, `fallible-iterator`, `fallible-streaming-iterator`, `vcpkg`) |
| fetch size | 5,414,427 bytes |
| resolved lock packages | 24 |
| build wall time | 39.47 s |
| CPU | 97 % of one core |
| peak RSS | 378,656 kB |
| build sandbox | `systemd-run --user --scope -p MemoryMax=2G -p MemoryHigh=1500M -p CPUQuota=100%`, `nice 19`, `-j2`, outside the checkout |

- **The store format is shared, and it interops today.** `records.py:230-302`
  keeps `verified(digest TEXT PRIMARY KEY, ino, size, ctime_ns, mtime_ns,
  verified_at REAL, payload BLOB NOT NULL)` in WAL mode with zlib-compressed
  JSON payloads. A probe created that store with CPython's `sqlite3`, read its
  row from Rust through `rusqlite` (bundled sqlite 3.45.0; the library Python
  links here is 3.45.1), inserted a row from Rust, and read that row back with
  CPython. Both directions agree. The host has `libsqlite3.so.0` but no
  `libsqlite3.so` dev symlink and no `sqlite3.h`, so the `bundled` feature —
  which needs only `cc`, present — is the safer link.

**What this changes.** B's build budget is not "seconds, no dependencies" as
slice A's was: it is a fetched 24-package graph with a C sqlite compile, and it
is not reproducible from a bare checkout offline. A release must therefore
either ship a prebuilt artifact recorded by sha256, which leaves plan 4.3's "no
build on the live host" unchanged, or vendor the crate set. The measured build
is cheap enough (39.5 s, 378 MB) that host headroom is not the constraint; the
provenance of the dependency set is. B's remaining open work is the store
contract and the retrieval interface the 196,303 per-record `execute` calls
belong to.

Evidence: site-local `$SITE/artifacts/rust-plan-20261107/build-probe/`
(`rusqlite-031-bundled.log`, `main.rs`, `interop.txt`), not committed.

### 10.14 Slice B's target, measured part by part (2026-11-10)

Section 9.3 asked what B must beat before the crate is written. The wall's
batching A/B is re-run and split, so the target is a measured number rather
than the earlier one-figure estimate.

Method: fresh process per run, `systemd-run --user --scope -p MemoryMax=2G
-p CPUQuota=100%` at `nice 19`, against the live 544 MB
`records.verified.sqlite3` (171,976 rows, every row younger than the 6 h
`VERIFIED_MAX_AGE`, all hits), one identity `lstat` per digest through the
records-directory fd, `verify_only=True`. Median of three. Probe and raw output
are site-local (`artifacts/rust-plan-20261107/s0b-lookup-target.py`,
`s0b-lookup-target-20261110.txt`), not committed.

| variant | CPU-s / 171,976 digests | scaled to 196,301 references |
|---|---|---|
| A live `VerifiedStore.lookup()` | 2.214 | **2.53** |
| C batched `SELECT … IN (900)` + the same lstats | 1.256 | 1.43 |
| S one `SELECT` per digest, no lstat | 1.519 | 1.73 |
| L the identity `lstat` alone | 0.420 | 0.48 |

The parts: the identity `lstat` is 0.48 CPU-s per cold read and cannot be
avoided by any implementation; the sqlite read is 1.73 CPU-s one digest at a
time and 0.84 batched (C − L), so **batching the SELECT alone is worth 0.68**
and the rest of the Python `lookup()` wrapper (lock, call, `S_ISREG`, row
tuple) is 0.28. A against C is 0.96, the whole per-digest sqlite round-trip
that B exists to retire.

**So B's prize is 2.53 CPU-s of the 4.43 CPU-s cold-read verification
(10.9/10.11), plus the entry scanning, `splitlines`/regex, dict and flush
bookkeeping that go with it; a Rust port can plausibly leave about 0.5.** The
remaining ~1.9 CPU-s of that 4.43 is `cached_payload`'s own body, the
`envelope()` miss path (sha256 and JSON of newly referenced records) and the
pass loop, which B also inherits.

**The contract now exists**: `rust/mishe-records/CONTRACT.md` fixes the
invocation (`mishe-records verify --home SITE [--payloads] [--records-fd N]`,
framed entries on stdin, the `mishe-tape frames` form), the per-entry decision
lines (`V` hit, `N` newly verified, `F` fall back to the Python
`records.payload` path), the exit and fault-text contract, the shared
`verified` table, the identity and freshness rule, the batch bound and the
directory-swap check, and the release rule (prebuilt sha256-recorded artifact,
since the crate is not offline-buildable, 10.13). Scope was checked in the
source: `cached_payload` and `verified_store` have no consumer in `src/`
outside `feed.py:518,528`, so the seam is one call site.

### 10.15 Slice B's crate written and differentially checked (2026-11-10)

B's code now exists: `rust/mishe-records/` (a fetched graph — `rusqlite` with
bundled sqlite, `libc`, `serde_json`, `flate2`; SHA-256 was written out in the
crate rather than fetched at this cutover; since 10.356 of the investigation
plan it delegates to the fetched `sha2` crate). It builds in 1.6 s incremental under
`systemd-run --user --scope -p MemoryMax=2G -p CPUQuota=100%` at `nice 19`,
`-j2`, outside the checkout; the 6 deps plus `libc`/`serde_json`/`flate2` were
downloaded once from `static.crates.io`. `Cargo.lock` is committed.

What implementation changed in the contract, and why:

- **`F` was the wrong decision and is gone.** Every case the committed v0.1
  contract sent to "run the Python `records.payload` path" in fact *raises*:
  `cached_payload` reaches `records.payload`, which reaches `records.envelope`,
  which raises the same `ValueError` the pass propagates. Only an entry with no
  `[record]` line at all is one the pass ignores. So the alphabet is now `V`,
  `N` and `S` (no reference line: ignored, as today), and the structural cases
  are exit-2 faults carrying the Python text. Contract version 0.2.
- **`V` also covers a digest verified earlier in the same pass** (the `pending`
  map), which `cached_payload` serves without re-reading the record. That is
  what the differential test showed for a repeat reference: the binary said `V`
  where the first draft of the test expected `N`.
- The store blob is "canonical JSON, zlib level 6", not byte-identical to C
  zlib's output; interop is checked as dict identity in both directions.

Checked 2026-11-10 by `tests/test_mishe_records_verify.py` (4 cases green
against a fresh build, sha256 `d2b2d519…8d5`): identical decision lines and
payloads cold and warm; a store the binary wrote is served by
`records.VerifiedStore` and by a whole `feed._VerificationPass`; identical fault
text for a missing record; a rewritten record verified again, not served.
Still open before the cutover: the reference-shape fault texts, the records
directory swap at a flush, and a kill between flushes.

### 10.16 Slice B's cutover: the composition shape, fixed from evidence (2026-11-11)

The binary is installed at `$SITE/bin/mishe-records` (sha256 `d2b2d519…38d5`,
source `98dd7b5c`), differentially checked against the live Python path, and has
run over the live tape and the live store. No caller runs it yet: Python
`records.VerifiedStore` / `cached_payload` and the verification half of
`feed._VerificationPass` remain the live path for `wall show`, `view_entries`
and the role read. This section fixes the wiring for the cutover; the edit
itself is the next bounded change.

**The child cannot be driven turn by turn.** `rust/mishe-records/src/main.rs`
writes every decision into one `BufWriter` (`serve`/`write_out`,
main.rs:305-399) and flushes it only when it fills or at exit — there is no
per-entry flush. Demonstrated: with one framed entry written and flushed and
stdin left open, `select()` saw no output within 2 s; `S 1` appeared only after
stdin closed and the child exited (`$SITE/artifacts/rust-plan-20261107/flush_probe_20261111.py`,
`stdout ready within 2s = False` … `stdout = b'S 1\n' rc = 0`). A per-entry
write-then-read loop therefore deadlocks: the caller must stream entries into
the child's stdin while a **drain thread** reads its stdout.

**Design.** (a) `_records_binary()` in `feed.py` mirrors `_tape_binary`
(feed.py:200-223): `MISHE_RECORDS_BIN` override, else `$SITE/bin/mishe-records`
sha256-checked against `mishe-records.install.json`; a mismatch is
`RecordsUnknown`, never a Python fallback. (b) A `_RecordsChild` spawns
`mishe-records verify --home HOME [--payloads]`, keeps stdin open and runs a
daemon thread that drains stdout: it validates the `V`/`N`/`S <sequence>` lines
and, with `--payloads`, reads the following `P <sequence> <n>\n<body>\n` and
fills the caller's sink with `json.loads(body)`. (c)
`_VerificationPass.verify(entries, sink=None)` writes the framed bytes
(`E <sequence> <timestamp> <source> <n>\n<body>\n`, the framer's own form) of
every entry that carries a `[record]` line — the entries the Python pass ignores
are not sent, so the decisions and the payloads are unchanged — to the child for
that entry's home. `commit()` closes stdin, joins the drain thread and maps the
exit status: 0 done, 2 `ValueError(stderr)` (the Python fault text), 1/other
`RecordsUnknown(stderr)`. `close()` reaps an abandoned child.

**Seams and decisions.**
- One child per distinct `entry.home`; in every live read there is exactly one
  home. `--records-fd` is not needed: the child opens `HOME/records` itself at
  its first record and runs `check_pass_directory` at each flush, as the Python
  pass does.
- The flush cadence changes only in *which entries count*: the child counts the
  entries it receives (record-bearing ones), while Python counted every tape
  entry toward `VERIFIED_BATCH_ENTRIES`. A records-directory swap is still
  noticed at a flush and at pass end, so the pass still fails closed; the
  detection bound becomes "record-bearing entries", which the contract must say.
- An entry with a `[record]` line but no `home` is unreachable in every live read
  (`parse_feed`/`_iter_streamed_feed` always set it); the cutover raises
  `RecordsUnknown` there rather than guessing a site.

**Retired in the same change:** `records.VerifiedStore`, `lookup`, `store`,
`cached_payload`, `verified_store`, `VERIFIED_STORE`, `VERIFIED_MAX_AGE`,
`VERIFIED_FLUSH_ROWS`, `_STORE_LOCK`, `_STORES`, `check_pass_directory` (the
child owns that check), and the store import at feed.py:21. `records.envelope`,
`payload`, `_directory`, `_read`, `prepare` and `KindIndex` stay —
`outcome_events.py:157` still calls `records.envelope`. `_verified_stream` and
`Feed._verify_records` stay; only the inside of `_VerificationPass` changes.

**Test churn.** tests/test_records_verified_store.py (removed by 9cecab647) (21 cases) tests the
Python store internals being deleted; its feed-level cases move onto the wrapper
or are already covered by the differential. `tests/test_mishe_records_verify.py`
(7 cases) differentials the binary *against* `feed._VerificationPass`; after the
cutover that authority is the wrapper itself, so the file becomes a contract
test of the wrapper through `Feed.entries(payloads=…)` and `role_entries`, with
the retired-path pins removed.

**Boundary and review.** The record-envelope rules move from the Python boundary
`records.py` into `rust/mishe-records`. `tools/check_parsing.py` must still pass
after the change: it scans Python sites only, and this removes a Python site
rather than adding one (the new parsing is in Rust, which the checker does not
scan) — but the Rust binary is a new boundary path the change must name explicitly in
`docs/protocol-boundaries.md`. Because this retires a live protocol boundary and
its store reader, it takes the strong path: a fresh non-author review, plus
deterministic activation, revert and reapply checks, before the role read runs
it.

### 10.17 Slice B cutover: the Python verifier is gone (2026-11-11)

The change §10.16 fixed is written. `feed._VerificationPass` no longer calls
`records.*`; it holds one `_RecordsChild` per site home and streams into it.
Layout of the edit:

- `feed._records_binary()` mirrors `_tape_binary`: `MISHE_RECORDS_BIN`, else
  `$SITE/bin/mishe-records` sha256-checked against `mishe-records.install.json`;
  a mismatch is `RecordsUnknown`, never a Python fallback.
- `feed._RecordsChild` spawns `mishe-records verify --home HOME [--payloads]`,
  writes `E <sequence> <timestamp> <source> <n>\n<body>\n` for each entry and runs
  a daemon drain thread over stdout. The thread validates `V`/`N`/`S <sequence>`
  and, with `--payloads`, reads `P <sequence> <n>\n<body>\n` into the caller's
  sink. `commit()` closes stdin, joins the drain and maps 0 / 2 (`ValueError`,
  the old fault text) / 1+other (`RecordsUnknown`); `close()` reaps an abandoned
  child. The writer tolerates `EPIPE` (the child stopped on its own fault) and
  reports the exit status at commit.
- The pass sends only entries that carry a `[record]` line. That changes the
  bound on one check and only that: the binary counts *record-bearing* entries,
  so a replaced records directory is noticed up to `VERIFIED_BATCH_ENTRIES`
  record-bearing entries later. `rust/mishe-records/CONTRACT.md` is now version
  0.3 and says so.
- An entry with a `[record]` line but no `home` raises `RecordsUnknown` instead
  of guessing a site (unreachable in a live read).

Retired in the same change: `records.VerifiedStore`, `lookup`, `store`,
`cached_payload`, `verified_store`, `check_pass_directory`, `VERIFIED_STORE`,
`VERIFIED_MAX_AGE`, `VERIFIED_FLUSH_ROWS`, `_STORE_LOCK`, `_STORES`, the
`records` imports at the top of `feed.py`, and `feed.VERIFIED_BATCH_ENTRIES`
(the bound is the child's). `records.envelope`, `payload`, `_directory`, `_read`,
`prepare`, `reference`, `KindIndex`, `record_*` stay — `outcome_events.py` and
`store_census.py` still call them.

Tests: tests/test_records_verified_store.py (removed by 9cecab647) (the Python store's own 21 cases)
is deleted; its wrapper-level cases are re-expressed in
`tests/test_mishe_records_verify.py`, which is now a contract test of the binary
*and* the caller — there is no Python authority left to differential against. New
`tests/records_binary.py::pin_records_binary` pins `MISHE_RECORDS_BIN` for tests
that verify a record, as `pin_tape_binary` does for the framer. `pytest
tests/test_feed_records.py tests/test_mishe_records_verify.py -q` → 36 passed;
`tools/check_parsing.py` → PASS (the retired Python parse site is not replaced).
`docs/protocol-boundaries.md` names both Rust binaries, which the Python checker
cannot scan.

All four were taken the same day — the fresh non-author review (§10.19), then
the deterministic activation, revert and reapply checks and the live cold read
through the delivered pin (§10.20).

### 10.18 Slice B's cutover measured: kept (2026-11-11)

The abandonment test §10.17 left open is now taken, before the strong gate
spends anything on the change. A/B on the live tape, same cold role read through
the real path (`Feed.role_entries("genome", _force_full=True)`, fresh process per
run, role cache moved aside per run, runs interleaved so drift hits both sides):
before is the pinned release `9734f7cc` src (verification in Python through
`records.VerifiedStore`), after is the cutover at `9cecab64` (record-bearing
entries streamed into one `mishe-records verify` child per site home, stdout
drained on a thread). Interpreter `.venv/bin/python` (3.12.3), under
`systemd-run --user --scope -p MemoryMax=2G -p CPUQuota=100%` at `nice 19`,
outside the checkout; CPU-s is `rusage` self + children; loadavg 2.85 and
MemAvailable 23 GB at the run.

| side | total CPU-s (3 runs) | self | child | view entries | view digest |
|---|---|---|---|---|---|
| before `9734f7cc`, Python store | 7.83 / 7.95 / 8.22 | 7.05–7.35 | 0.78–0.87 (framer only) | 30,331 | `04d6559c…` |
| after `9cecab64`, Rust verifier | 5.73 / 5.73 / 6.49 | 3.09–3.40 | 2.64–3.09 (framer + records) | 30,331 | `04d6559c…` |

All six runs produced the **same view digest**, so the cutover changes no output.
**Net 2.2 CPU-s (28%) removed from the cold role read** (median 7.95 → 5.73): the
Python side gives up 4.1 CPU-s and the Rust child — framer plus record
verification — costs 2.3 CPU-s of it. The drain-thread wrapper is inside the
after side's self time, so it is already paid for in this comparison: the §5.2
condition ("the serialization cost exceeds the Python parse cost") is **not met:
B is kept**, and the strong gate is worth running.

Limits: one representative read (one role, the live tape as it stood), ambient
load 2.85 rather than zero, buffers warm; this is a relative A/B, not a baseline
row. Probe and raw output are site-local
(`artifacts/rust-plan-20261107/sliceB_wrapper_ab.py`,
`sliceB-wrapper-ab-20261111T0048Z.txt`), not committed.

### 10.19 The review's one defect: a verifier fault now degrades to UNKNOWN like a framer fault (2026-11-11)

The non-author review of the cutover (genome, DM 299473; evidence
`artifacts/genome-records-diff-20261111/FINDINGS.md`) found the composition
correct on live bytes — 240/240 record-bearing entries byte-identical to the
retired Python verifier, five fault cases with identical `ValueError` texts
(including the errno wording), 240/240 store hits against the live 544 MB
Python-written store, no dangling reference to a retired name — with one
defect: `RecordsUnknown` was caught nowhere, while the `ValueError` it replaced
was, and its sibling `TapeUnknown` is.

Three handlers wrap a record-verifying read and fell back on failure —
`discovery.py:1302` (`sense.seed.settle-result-mix`) and `:1586`
(`sense.mind.artifact-recurrence`) name `(OSError, ValueError)`, `:7151`
(`_scan_snapshot`) adds `TapeUnknown`. An independent AST audit
(`artifacts/rust-plan-20261107/audit_catch_sites.py`, site-local) of every
`try` block that directly calls `entries()`/`role_entries()`/`view_entries()`
names exactly those three sites and no others. `discovery.py:4859/4886` read
through `iter_feed_file`, which does not verify records, so they cannot see it.

Effect and trigger: a missing or sha-mismatched `$SITE/bin/mishe-records` — the
activation-order case where the pin moves before the binary is installed —
propagated out of `_scan_snapshot` and failed the whole scan (`scan()` re-raises
after `status=failed`) instead of one reading reporting UNKNOWN. Fail-closed
RED, so not a soundness bug: a fail-soft regression against the framer fault,
which all three handlers already degrade.

Fix (this commit, four lines): `from .feed import RecordsUnknown` and the name
added to the three tuples. Reproduced before it and confirmed after with
`MISHE_TAPE_BIN` at the live framer and no records binary: `_scan_snapshot`
propagated `RecordsUnknown : mishe-records unavailable` before, returns `None`
after, and the fallback readers report UNKNOWN. The regression test is
`tests/test_discovery_shared_snapshot.py::test_a_missing_verifier_degrades_the_readings_not_the_scan`
(RED on the pre-fix source with `RecordsUnknown: MISHE_RECORDS_BIN names no
executable file`, GREEN after).

Checks: the cutover's set plus that file — 101 passed, 13 subtests passed, the
same four pre-existing environment failures in it as before the commit;
`tests/test_discovery.py` is 48 failed / 351 passed with a byte-identical
failure list on both sides of the fix
(`artifacts/rust-plan-20261107/discovery-{before,after}.txt`); `tools/check_parsing.py`
PASS. Activation still takes the strong path: the fixed bytes confirmed by the
non-author reviewer, then the deterministic activation, revert and reapply
checks, then a live cold `wall show --owner genome` on the new pin.

### 10.20 Slice B delivered and observed live on the pin (2026-11-11)

The strong gate closed: patch record `patches/moving-pin-6114caf4.json` is
`phase=applied` at 02:47:28Z with `delivery_verified`, and activation, functional
observation, revert, revert-observation and reapply are all recorded
(`-activate.log`, `-observe.log`, `-revert.log`, `-revert-observe.log`). The pin
is `releases/6114caf4b0353f94f875898bc320b8d793746d1f`, whose
`src/mishe_tauftauf/feed.py` is sha256 `f5b556a4…` — the slice B bytes, against
`1a8da734…` before it. `bin/mishe` and every observed consumer unit resolve
`runtime/current/src`, so this is the bytes the readers run.

Live check on the delivered pin, cold and light, on a host with 23 GB available
and zero memory pressure, run outside the checkout under
`systemd-run --user --scope -p MemoryMax=2G -p CPUQuota=100% nice -n 19`
(`artifacts/rust-plan-20261107/live_pin_ab.py`, raw output
`live-pin-ab-20261111T0257Z.txt`). Neither side sets `MISHE_RECORDS_BIN` or
`MISHE_TAPE_BIN`, so both resolve `$SITE/bin` through the sha-checked fallback a
live consumer uses, and the runs are interleaved and cold:

| side | total CPU-s | self | child | entries | view digest |
|---|---|---|---|---|---|
| before, release `9734f7cc` (Python store) | 7.889 / 7.999 | 7.115 / 7.192 | 0.774 / 0.807 | 30,335 | `6b0940c2…` |
| after, the delivered pin `6114caf4` | 5.865 / 5.893 | 3.143 / 3.141 | 2.722 / 2.752 | 30,335 | `6b0940c2…` |

Both sides produced the **same digest at the same tape state**, so the delivered
cutover changes no output, and it removes **2.03–2.11 CPU-s (25–26%)** from the
cold role read — consistent with §10.18's 2.2 (28%) taken before the gate. The
digest differs from §10.18's `04d6559c…` only because four entries were appended
to the tape between the two measurements (30,331 → 30,335); digest equality is
only meaningful between sides measured at one instant, which is why the check is
paired rather than compared to a stored value.

The real CLI path agrees: `mishe wall show --owner genome` (the wrapper pins
`runtime/current/src`) exits 0 in 0.33 CPU-s and 86 KB of output with empty
stderr. Probe and outputs are site-local, not committed.

### 10.21 Slice C abandoned on measurement, and the doctor RED cause named (2026-11-11)

Two open rows in section 9 were stale claims, and both are now settled by
measurement on the delivered pin rather than by argument.

**Slice C ("Rust role projection with a cold-cache derived file") is
superseded, not started.** Its premise in 9.1 and 9.2 — "Cold `wall show` 15.2 s
user; the cache is process-local (`feed.py:53`)" — stopped being true on
2026-11-09, when `367e3775` ("feed: persist the verified role projection so each
wake stops re-verifying the whole tape") began persisting the projection to
`$SITE/feed.role-cache/<role>.json` with a metadata/prefix-guard/sha256 wrapper
and an append-extension path. That commit is an ancestor of the live pin, so the
derived file C was meant to introduce already exists and is already read by every
wake.

Paired A/B at one tape state on the delivered pin, fresh process per run,
interleaved, both modes the release bytes and neither setting
`MISHE_RECORDS_BIN`/`MISHE_TAPE_BIN` (so both resolve `$SITE/bin` through the
sha-checked fallback a live consumer uses), outside the checkout under
`systemd-run --user --scope -p MemoryMax=2G -p CPUQuota=100% nice -n 19`:

| side | total CPU-s (3 runs) | self | child | view entries | view digest |
|---|---|---|---|---|---|
| `role_entries` — the live cache path | 0.218 / 0.221 / 0.281 | 0.218–0.281 | 0.000–0.002 | 30,334 | `542b02a0…` |
| `role_entries(_force_full=True)` — rebuild | 5.685 / 5.701 / 5.703 | 3.015–3.060 | 2.643–2.670 | 30,334 | `542b02a0…` |

All six runs produced the **same digest**, so the persisted projection and the
full rebuild agree — the cross-process cache is correct as well as cheap. The
live path is **~26× (5.5 CPU-s) below the rebuild**, and the rebuilt cost
(5.69–5.70) reproduces §10.20's cache-missing sides (5.865/5.893), which is what
those sides were: the A/B moved the cache aside, so it measured the rebuild a
wake pays only when the cache is absent or its guard fails.

**Decision: C is abandoned (§5.2), not deferred.** C's acceptance is "at least
10× faster cold" against a 15.2 s cold read. The live cold read is already 0.22
CPU-s; a Rust `mishe-tape role` would have to beat that while spawning a child
the framer and verifier already cost ~2.7 CPU-s for. There is no prize left for
C to win, and it would introduce a second owner of a projection the persisted
cache already owns — the opposite of the single-authority rule. The remaining
Python cost in this path is the ~3.0 self CPU-s of the *rebuild*, and the rebuild
is precisely the path the cache exists to avoid; the section-10.20/10.21 live
measurement shows live readers do not pay it.

Probe and raw output are site-local
(`artifacts/rust-plan-20261107/role_cache_ab.py`; `role_cache_ab.out` holds a
re-run at a grown tape state, hit 0.215/0.280 vs build 5.664/5.759 CPU-s, both
paths again digest-identical), not committed.

**The `doctor` exit-1 RED cause is named.** Section 2.4 recorded "25 exit status
1" runs and "the cause of the RED lines is UNKNOWN". Reading the journal for the
last 48 h (`journalctl --user -u mishe-doctor.service --since -48h -o short-iso`)
shows 30 RED runs in about 576 scheduled runs (5%), all of the same family — a
unit file differing from what the generator would write, which the next
regeneration repairs:

- 22 of 30: `mishe-wake-<role>.path: drift from generated content` (health ×11,
  network ×5, steward ×3, genome ×2, senses ×1);
- 3: `mishe-wake@network.service.d/10-slice.conf: missing`;
- 1: `mishe-producer-guard-bytes.service: drift from generated content`;
- 4: `root-fs probe: mishe-dual-probe.service` either `ActiveState=inactive` or a
  sample older than its 300 s limit.

The most recent RED (2026-11-11T01:50:30Z) is exactly
`mishe-wake-senses.path: drift from generated content`, and the runs before and
after it are `GREEN` (~4.5 CPU-s), so this is a transient reconciliation, not a
standing fault. It is not a Rust candidate and is not a migration row; §3.2's S3
is therefore a *named, self-clearing* drift rather than an anonymous failure. The
unit generator is not this slice's code and the repair is unit regeneration,
which is scheduler-adjacent and takes the strong path.

**What this changes.** Section 9's remaining Rust rows are exhausted: A is live
and observed (§9.1), B is live and observed (§10.20), and C is now abandoned by
measurement rather than pending. The next Rust candidate must come from a new
measurement, not from 9.2's list — the only measured whole-tape cost left in
Python is the `entries()` cold verified read that the `readings` duty takes once
per scan (§9.2: 6.08 CPU-s of a ~24 CPU-s run), and §10.7 already found that duty
scanner-dominated rather than tape-dominated.

**Would change this.** A live sample in which the cache guard fails on most reads
(not just after `367e3775`-era regeneration), which would make the 5.7 CPU-s
rebuild the common case and restore C's prize. Or a measured `entries()` consumer
whose tape read is a large share of its own run, which would make a Rust
whole-tape verified dump worth pricing.

### 10.22 The tape read path's Rust migration is complete, and the pin still runs it (2026-11-11)

Sections 9 and 10 were checked against the live plant rather than against the
previous wake's notes. Read at 03:15Z on 2026-11-11.

**The pin still carries both cutovers.** `runtime/current` resolves to
`releases/6114caf4…`; its `src/mishe_tauftauf/feed.py` is sha256 `f5b556a4…`, the
B cutover bytes recorded in 10.20. `$SITE/bin/mishe-tape`, `mishe-records` and
`mishe-tape-facts` each match the sha256 in their `.install.json`. `feed.py:198`
(`mishe-tape`) and `:224` (`mishe-records`) resolve those paths and **fail closed:
neither falls back to Python**.

**A live consumer, not a probe, has run that path since activation.** The
activation was applied 02:47:28Z. Role projections were rewritten after it, on
the pin: `feed.role-cache/genome.json` 03:07:10Z, `docs.json` 03:10:26Z,
`health.json` 03:12:49Z. Since the read path has no Python fallback, a successful
role read after 02:47:28Z is the Rust framer and verifier running under a real
consumer; a missing or mismatched binary would have raised `TapeUnknown` instead
of writing a projection.

**The readings duty on the pin, post-S2.2 and post-B.** 03:00Z run: 18.570 CPU-s,
894.4 MB peak. 03:10Z run: 22.449 CPU-s, 898.1 MB peak
(`journalctl --user -u mishe-producer-readings.service`). That is one cold
verified read plus the readings' own computation — the cost 10.7 called
scanner-dominated, now with the read itself cheaper.

**Price of the remaining Python in the read path.** C's rebuild split (10.21) is
the post-B split of a full verified pass: self 3.015–3.060 CPU-s, child
2.643–2.670 CPU-s, and the child is Rust. One consumer takes that read once per
10 minutes, so the whole verified-read path is about 0.3 CPU-s/min of Python. The
remaining Python rows of 9.2 — identity index, role fold — have no measured cost
at all. No bounded Rust command has a prize left here; this is the last named
candidate and it is closed by measurement, as C was.

**What is left is producer logic, not a bounded command.** The plant's dominant
recurring cost is the readings scan: ~20 CPU-s and ~0.9 GB peak every 10 min.
10.7 measured its byte-level share at under 5%, so a Rust slice needs either a
new consumer whose tape work dominates its own run or an R2-class port of a whole
reading, not another small program. The cheaper lever is S2.3 (cadence 600 s →
900 s): it is a scheduler change on a duty whose resolver is `senses`, so it takes
the strong path (deterministic activation, revert and reapply, plus a fresh
review after delivery) and needs one measurement first — how fast the readings'
inputs actually change, so that a longer interval does not age a reading into
UNKNOWN. `readings` is registered `every=600, timeout=600, max_age=1320`; 600+600 leaves
120 s under the bound, so an `every` up to 720 keeps `every + timeout` within `max_age`
(at exactly 720 the slack is zero), and a larger one has to raise `max_age` with
it, which changes what subscribers may treat as fresh.

**The site-local install record.** It said "Not yet consumed by a live caller"
until §10.33 rewrote it at 08:07Z; the binary has been live since the 02:47:28Z
cutover, as above. The record is untracked site state, so the plan states the
live binding itself rather than leaning on it.

### 10.23 S2.3 refuted from the stored receipts: the reading is not slow-changing (2026-11-11)

Read at 03:2xZ on 2026-11-11 from all 144 stored scan receipts in
`$SITE/discovery/scan-*.json` (2026-11-10T02:17Z..2026-11-11T03:20Z, one per
10 minutes; `latest.json` is the 03:20:21Z receipt, 270,680 bytes, 74
observations). **No live scan was run** — this is stored evidence, not a new
sample.

- **25 of 74 readings' raw samples are identical across all 143 consecutive
  pairs, 49 change at least once, and 16 change in every single pair**
  (`sense.disk.free`, `sense.disk.inodes-available`, `sense.proc.loadavg`,
  `sense.proc.cpu-pressure`, `sense.proc.io-pressure`,
  `sense.proc.memory-available`, `sense.proc.unit-cpu`, `sense.proc.top-cpu`,
  `sense.thermal.hwmon`, `sense.host.boot`, `sense.coord.dm-disposition-age`,
  `sense.cgroup.mishe-plants.throttle`, `sense.ledger.evidence-binding`,
  `sense.body.redmi10.peer-delivery`, `sense.mind.treadmill`,
  `sense.mind.loop-stall`). The stable set is the 15 `command.*` declarations
  plus `sense.mind.artifact-recurrence`, `sense.runtime.renderer-coverage`,
  `sense.tmux.windows`, `sense.repo.git-index-lock` and eight more.
- **19 of 74 readings changed state** in the 24 h, with 60 excursions that were
  back at their previous state within one 10-minute step (`A→B→A`).
- **Coarser sampling drops verdict words.** Comparing the normalized verdicts
  seen at 600 s with those seen at 1200 s in the same series — a conservative
  proxy for 900 s, since the stored series was written at 600 s and cannot be
  sampled more finely — 20 of 74 readings lose at least one distinct verdict.
  Three are tape-derived: `sense.mind.loop-stall` (loses
  `genome(watch-loop-stall)`), `sense.mind.treadmill`, and `sense.mind.watch-wait`
  (loses `watch-wait=unknown`, the one `unknown=senses` excursion). The others
  are `sense.body.redmi10`, `sense.body.redmi10.light`,
  `sense.body.redmi10.stream`, `sense.cgroup.mishe-lifeline.throttle`,
  `sense.cgroup.mishe-plants.throttle`, `sense.coord.authorship-fog`,
  `sense.host.boot`, `sense.journal.kernel-error-count`,
  `sense.journal.unit-failure-count`, `sense.ledger.delivery-invariant`,
  `sense.net.tailnet-peer`, `sense.proc.top-cpu`, `sense.proc.unit-cpu`,
  `sense.proc.unit-psi`, `sense.runtime.sensor-coverage`, `sense.site.ghost-homes`
  and `sense.space.light`.

Reproduce all three with `artifacts/rust-plan-20261107/reading-churn.py` (stored
receipts only; it reads no tape and runs no scan).

The 941 MB read exists to serve the tape-derived readings, and those are among
the readings a coarser sample blurs. **S2.3 abandoned; no `duties.json` or unit
change was made.** Limits: 1200 s bounds the loss from above (900 s loses less);
the test counts any word ever seen, so a lost word can be a single
low-consequence 10-minute excursion; the series is 24 h, so how often the
excursions occur is not settled by it. Separately the registration has 120 s of slack,
not none: `every + timeout = 600 + 600` leaves 120 s under `max_age` 1320 (the 300/900
pair this paragraph was first written from had no slack at all; `f7a678895` raised both
on 2026-12-05), so an `every` up to 720 still fits the bound and any larger one must
either raise `max_age`, widening what `readings` subscribers may treat as fresh, or
open a periodic UNKNOWN window one run long.

**The next Rust candidate, and the measurement it needs first.** The scan's
framing and per-record verification are already Rust (§10.20, §10.22). What
remains Python over the tape is the per-reading fold: `sample()`
(`discovery.py:7156-7175`) takes one shared verified snapshot and hands it to
`_mind_artifact_recurrence` and `_ledger_evidence_binding`, while
`_mind_treadmill`, `_mind_docs_treadmill`, `_mind_loop_stall` and
`_mind_watch_wait` read the tape through the same process cache, and
`_coord_dm_disposition_age` reads it separately. That is an R2-class port of one
reading, not a small POSIX command. **Its share of the 18.57–22.45 CPU-s run is
UNKNOWN**: measuring it needs a fresh-process run against the 941 MB tape, which
is a heavy step, so this wake recorded the gap rather than load the host. Safe
trigger for collecting it: free memory ≥ 8 GB and memory pressure near zero
(checked 03:29Z: 23 GB available, PSI some `avg10=0.00 avg60=0.00`), run outside
a wake and outside the checkout under a cgroup cap
(`artifacts/rust-plan-20261107/cargo-capped.sh` is the existing capped-run
helper), one reading per process so a fold's cost is separable from the shared
snapshot's. **Answered by §10.24: the fold does not pay; the ledger lane does.**

### 10.24 §10.23 answered: the per-reading tape folds are negligible, the ledger lane is the real Python share (2026-11-11)

Measured at 03:53Z on the live plant, from the pinned source
(`PYTHONPATH=$SITE/runtime/current/src` → release `6114caf4`), one cold
`discovery.sample($SITE)` run under
`systemd-run --user --scope -q -p MemoryMax=1G nice -n 19` from outside the
checkout. Script and raw output:
`artifacts/rust-plan-20261107/fold-share-20261111.py` and `.out`. Every reading
function was wrapped to charge self CPU (`time.process_time`), child CPU
(`RUSAGE_CHILDREN`) and wall time; the wrapper's overhead is per call and each
reading ran once.

Run total: **15.39 CPU-s** (self 10.30 + child 5.09), 17.4 s wall, 74
observations, peak RSS 861 MiB. The kernel's own accounting for the live duty's
03:50:01Z run was **18.95 CPU-s** and 899 MiB peak (`systemctl --user show
mishe-producer-readings.service -p CPUUsageNSec -p MemoryPeak`); the 3.56 CPU-s
difference is outside `sample()` — CLI import, the receipt write and the
`signal run` wrapper — and is not attributed here.

Where the CPU goes (self+child CPU-s):

| item | CPU-s | note |
| --- | --- | --- |
| `_scan_snapshot` — the shared tape read | 3.88 | Rust child 2.23 + Python glue 1.66; 2 `Feed.entries` calls, the second a cache hit |
| `_ledger_evidence_binding` | 4.50 | includes `classify_outcomes` 1.81 nested → own 2.69 |
| `_head_rewinds` | 2.03 | git child 1.85 |
| `_disk_trend` | 0.97 | |
| `_ledger_delivery_invariant` | 0.66 | |
| `_ledger_dv_binding` | 0.44 | |
| `_coord_dm_disposition_age` | 0.35 | |
| `_repo_release_retention` | 0.33 | |
| `_seed_settle_result_mix` | 0.32 | |
| `_mind_artifact_recurrence` | 0.31 | |
| `_mind_watch_wait` / `_mind_treadmill` / `_mind_docs_treadmill` | 0.16 / 0.12 / 0.11 | each mostly its git child |
| every other reading | < 0.1 each | |

**The per-reading tape folds do not pay.** Every tape-derived reading's own fold
is ≤ 0.35 CPU-s, and the whole lane — treadmill, docs-treadmill, artifact
recurrence, loop stall, watch wait, disposition age — is **1.07 CPU-s of the
15.39** (7.0%; 5.7% of the live 18.95). The largest, `_mind_artifact_recurrence`
at 0.31, folds a warm, already-verified entry list with no read of its own. A
per-reading Rust port (R2-class, not a small POSIX command) would chase about a
second. **Abandoned; no commit, no port.** This settles §10.23's open question
the way its own bound predicted, and supersedes the "half of a reading's own
cost" criterion, which was under-specified: `_mind_artifact_recurrence`'s fold is
100% of its own cost and still worth nothing in absolute terms. Judge a fold
against the run, not against the reading.

**What the run's Python actually costs is the ledger lane.** The folds
over the tape's outcome and ledger records — `_ledger_evidence_binding` (own
2.69), `classify_outcomes` (1.81), `_ledger_delivery_invariant` (0.66) and
`_ledger_dv_binding` (0.44) — are **5.61 CPU-s = 36%** of the sampled run; adding
`_disk_trend` (0.97) makes the outcome/ledger folds 43%. The read the migration
has already made Rust is 3.88.

A bounded probe of the biggest of those (same cap; script
`artifacts/rust-plan-20261107/ledger-hash-probe-20261111.py`) shows what it is
made of: `_ledger_evidence_binding` creates **9,761** sha256 objects, hashes
**240,258,287 bytes** in **783,841 `update` calls**, and spends only **0.754
CPU-s inside `hashlib`** (318 MB/s). The rest of its 4.5 s is Python — about 80
chunked reads per file, then the path policy and the classification. A Rust port
would delete Python per-file and per-chunk work, not C hashing, which is the
shape of a small POSIX command (`mishe-evidence-verify --manifest -`) and the
kind the migration wants. Its payoff and exact seam are **UNKNOWN** until the
lane is split by its own profile.

Limits: one run; warm page cache (the live 03:50Z run had just read the tape), so
the first `_scan_snapshot` charges no I/O wait. Child CPU is `RUSAGE_CHILDREN`
deltas, so grandchildren are counted but a child's own threads only as the time
it reports. The 15.39/18.95 gap is unattributed. The probe's wrapper inflates
per-`update` cost, so its ledger total (6.15 s) and its 0.754 s hashing figure
are both upper bounds.

Next: split the ledger lane with a cProfile of `_ledger_evidence_binding` and
`classify_outcomes` on a primed snapshot, capped and outside the checkout, and
choose the port shape from that.

### 10.25 The ledger lane, split: it is diffuse Python, and the whole-tape outcome scan is the biggest single seam (2026-11-11)

§10.24 left the ledger lane's seam UNKNOWN. Two clean probes on the live plant
now split it. Both run one `_ledger_evidence_binding(HOME, entries=snapshot)`
after priming `_scan_snapshot(HOME)`, each direct child wrapped in
`time.process_time`, under `systemd-run --user --scope -q -p MemoryMax=1G nice
-n 19` from `/tmp` (outside the checkout), now at a heavier tape than §10.2's
(`all_bad=202`, `bound=4763`, `299,582` entries). Raw output:
`artifacts/rust-plan-20261107/ledger-split-clean-{1,2}.out`,
`classify-split-20261111.out`.

**The lane is 4.62–4.67 CPU-s (\(n{=}2\), within 1%) and it is diffuse — no
single function is the prize.**

| child of `_ledger_evidence_binding` | CPU-s | calls | share |
|---|---|---|---|
| `classify_outcomes` (outcome_events) | 1.83 | 1 | 40% |
| residual (band/gate Python) | 0.97 | — | 21% |
| `store_census.store_census` | 0.60 | 1 | 13% |
| `eligible_evidence_path` | 0.58 | 4763 | 13% |
| `store_census.collect_named` | 0.22 | 1 | 5% |
| `_classify_amendment` | 0.22 | 123 | 5% |
| `_file_digest` | 0.20 | 4750 | 4% |

Hashing inside the lane is **0.743 CPU-s total** (§10.24), so about **3.9
CPU-s is Python**, spread across the whole-tape scan, the 4,763-row file loop
and the band classification. The per-file digest work — the "about 80 chunked
reads per file" §10.24 guessed at — is only **0.20 CPU-s** (`_file_digest`,
4,750 calls) and 0.22 more for the 123 amendment searches; `_classify_amendment`
is **not** the prize.

**Measurement lesson, recorded because it nearly misled this pass.** A first
run that also intercepted `hashlib.sha256` charged `_classify_amendment` 1.69
CPU-s — 7.6× its clean cost (0.22). The wrapper adds one Python call per
`update`, and that function does one `update` and one `digest()` per byte, so
its 779,092 update calls paid the wrapper's own overhead. The clean variant
(`WRAP_HASH` unset) is the one to trust; never wrap `hashlib` when timing a
per-byte loop, and re-run without the wrapper before believing a child's cost.

**The biggest single child is the whole-tape outcome scan.** A second probe
wraps `classify_outcomes`'s own stage helpers. The wrapper inflates its child
totals (it makes one Python call per stage call, ~2.6 M of them) so only the
**call counts** are decisive here:

| stage | calls |
|---|---|
| `body_lines` / `first_significant_line` / `has_outcome_prefix` | 299,582 (one per tape entry) |
| `reference_lines` / `sole_final_reference` / `decode_timestamp` | 196,341–495,924 |
| `records.KindIndex.kind` (a record-head peek) | 196,341 |
| `records.envelope` | 4,763 |
| `publication_prose` / `parse_header` / `decode_*` | 4,763 each |

So `classify_outcomes` scans **all 299,582 entries** in Python, peeks **196,341
record heads** (`KindIndex.kind`), and decodes only **4,763** real outcomes. Its
1.83 CPU-s is the scan and the peeks, not the decode: the payload decode
(`parse_header`, `decode_evidence`, `decode_text`, `decode_supersedes`,
`publication_prose`) is ~0.04 CPU-s in total.

**Decision: the next slice is the whole-tape outcome scan**, shaped as a small
POSIX command (working name `mishe-outcome-events`) that reads the tape through
the already-Rust reader and emits the outcome candidates/events the reading
consumes, deleting the Python scan over 299 k entries and the 196 k record-head
peeks. It is **not** the per-file digest loop, and **not** `_classify_amendment`.
Two caveats keep it honest: (a) it moves the outcome-eligibility decode across
the parsing boundary, so it is a protocol change and takes the **strong path** —
deterministic activation, revert and reapply checks, plus a fresh reviewer who
did not author it after delivery — a slice for its own wake, not this one; (b) `eligible_evidence_path`
(0.58 CPU-s over 4,763 calls, ~122 µs each) is mostly filesystem resolve work,
so a Rust path check saves less than its share; it stays a lower-value alternate.
The exact payoff of the scan slice is measured only after it is built (predicted
≈1.5 CPU-s of the 15.39-CPU-s run; unverified).

Limits: `classify_outcomes`'s clean 1.83 CPU-s is the run-to-run-stable figure
from the ledger probe; the stage probe's child totals are inflated by its own
per-call wrapper and are used here for their call counts only. One machine, warm
page cache, so the record-head peeks charge no cold I/O.


### 10.26 The outcome scan is separable but thin: the predicate is proven exact, the framing is 0.48 CPU-s, so §10.25's ≈1.5 CPU-s estimate revises
down to ≈0.6–0.9 (2026-11-11)

§10.25 chose the whole-tape outcome scan as the next slice and left its payoff
"unverified until built". Before writing Rust at a protocol boundary, two live
probes now pin the predicate and the cost split. Scripts and raw output:
`artifacts/rust-plan-20261107/outcome-filter-predicate-20261111.py` and
`.out`, `outcome-filter-nopeek-20261111.out`; the framer probe is
`mishe-tape frames $SITE/chat.log` under
`systemd-run --user --scope -q -p MemoryMax=1G nice -n 19` from `/tmp`.

**1. The conservative predicate reproduces `classify_outcomes` byte-identically.**
The tape was materialised once through the real reader (`iter_feed_file`,
299,586 entries, clause `2026-10-06T16:22:11+00:00`), then
`classify_outcomes(HOME, T, entries=all)` was compared with
`classify_outcomes(HOME, T, entries=<survivors>)`. Both give **4,764 events and
1 incomplete**, same digest `b9dfb7ed…`. The predicate drops an entry only
where Python's own code provably `continue`s past it:

- not reserved-prefixed **and** no `[record]` line → drop (103,243 entries);
- not reserved, exactly one final reference, and the record-head kind is a known
  string other than `wall-outcome` → drop (191,578 entries);
- everything else survives, including damage that must stay a gap.

Survivors were **4,765, all of them reserved-prefixed** (`Wall outcome ` on the
first significant line). The predicate's two damage arms kept **0** entries and
its kind-peek arm kept **0**: on this tape every candidate is reserved, and the
191,578 head peeks never changed the answer. The peek is still required for
exactness (a non-reserved body citing a `wall-outcome` record becomes a gap, and
dropping it would narrow observation), but it earns nothing on the live tape.

**2. The Python cost splits scan 0.68 / peek 0.70 / decode+load 0.40 = 1.777
CPU-s.** Same run: the predicate pass with the peek is 1.376 CPU-s; with the
peek switched off (`SKIP_PEEK=1`) it is 0.678, so the 191,578 `KindIndex.kind`
peeks are ≈0.70 CPU-s and the splitlines/first-significant-line/reference scan
over 299,586 entries is ≈0.68. `classify_outcomes` on all entries is 1.777
(matching §10.25's 1.83) and on the 4,765 survivors 0.519. The residual ~0.40 is
the 4,765-row decode plus `records.KindIndex` loading its whole store table.

**3. Framing the whole tape costs 0.48 CPU-s, not 2.23.** `mishe-tape frames
$SITE/chat.log` alone is `user 0.44 + sys 0.04`, 0.48 s wall, 2.5 MB RSS. So
§10.24's "Rust child 2.23" inside `_scan_snapshot` is dominated by the
`mishe-records` verification pass, **not** by framing. This corrects a model
§10.25 inherited.

**Decision: the slice is separable and exact, but thin — re-shape it before
building.** A standalone `mishe-outcome-events` that frames the tape itself pays
0.48 CPU-s of framing to delete 1.777 of Python, so its measured-shaped payoff
is ≈0.6–0.9 CPU-s (4–6% of the 15.39-CPU-s run), not the ≈1.5 §10.25 guessed.
Two shapes amortise the re-framing instead: the whole ledger lane
(`_ledger_evidence_binding`'s own 2.69 CPU-s beside `classify_outcomes`), or a
candidate/fact line emitted by the read that is *already* paid for — the shared
snapshot or the `mishe-records` child that already touches every record-bearing
entry. A standalone scan command over the outcome reading alone is **not**
justified at 0.48 CPU-s of re-framing for ~0.9 saved.

Limits: one tape (299,586 entries), one machine, warm page cache; `process_time`
on direct children only; the 0.68 scan split is a Python re-implementation of
the predicate, so it is an upper bound on the scan and a lower bound on what
Rust would save by deleting it. Whether the "survivors = exactly the reserved
set" fact still holds on a tape whose store holds a non-reserved `wall-outcome`
publication is UNKNOWN and must be re-checked by the differential test before
any cutover.

### 10.27 §10.26's re-shape decided: the facts must ride reads already paid for; the peek arm is settled by a new differential test (2026-11-11)

§10.26 left the choice between the whole ledger lane and a "candidate/fact line"
from a read already paid for. The composition of the paid read decides it, and
one arm §10.26 called UNKNOWN is now settled by a tracked test.

**1. The peek arm is settled, and the peek is load-bearing for observation.**
New test `tests/test_outcome_coverage_block.py::test_reference_bearing_message_citing_an_outcome_record_still_blocks`
builds a non-reserved multi-line body whose last line is a real `wall-outcome`
record's `[record]` reference and asserts `classify_outcomes` reports it as a
gap (one `incomplete` row, `binding` `unknown`) and not as an event. So a body
that is not reserved *and cites an outcome record* is a gap, not a citation: a
filter that ignored the cited record's kind and dropped such entries would
narrow observation. The single-line variant (no gap, no event) is already
covered by `tests/test_wall.py::test_wall_outcome_does_not_bind_an_inline_historical_citation`.
Both run under `PYTHONPATH=src MISHE_TAPE_BIN=$SITE/bin/mishe-tape
MISHE_RECORDS_BIN=$SITE/bin/mishe-records .venv/bin/pytest -q …` (a bare
`pytest` tests the pinned release, not HEAD; the two binaries must be pinned
because the suite's autouse fixture removes `MISHE_SEED_HOME`).

**2. The two facts the scan and the peek compute are already held by the paid
read.** `_scan_snapshot` is `Feed(home).entries()`, which streams entries
through the `mishe-records` child and *verifies every referenced record*:

- The cited record's kind is parsed and validated inside the child
  (`rust/mishe-records/src/envelope.rs:40` requires a non-empty string kind)
  and then discarded. On a full-verify miss the child holds the whole record;
  on a store hit the row holds the payload. Either way the kind of every cited
  record is in hand, so `classify_outcomes`' 196,341 `KindIndex.kind` peeks
  (0.70 CPU-s, §10.26) plus the whole-table `KindIndex` load duplicate a fact
  the paid read already had.
- The child is fed only entries whose body Python pre-filters for a
  `[record]` line: a body with no `"[record]"` substring is skipped, a marker
  at column 0 (body start or right after a newline) needs no split, and every
  other body takes
  `any(line.lstrip().startswith("[record]") for line in entry.body.splitlines())`
  (`src/mishe_tauftauf/feed.py:918`, `_VerificationPass.verify`) — the
  `splitlines()` of the body over the rest of the tape, charged to
  `_scan_snapshot`'s 1.66 CPU-s Python glue, and the same body scan
  `classify_outcomes` then repeats.
- The snapshot path can only *succeed* when every `[record]`-bearing entry has
  exactly one valid, verifiable reference: the child returns `Fault::Verify`
  otherwise and `entries()` raises, so `_scan_snapshot` returns `None` and
  every reader falls back to its own unverified read. On the snapshot path the
  `kind is None` and envelope-failure arms of `classify_outcomes` are therefore
  unreachable, and the child's kind is sufficient; the unverified fallback (and
  the writer's own `classify_outcomes`, e.g. from `wall.outcome`) keeps
  `KindIndex` unchanged.
- A *second* Rust pass is still not a shape: `mishe-tape frames | mishe-tape-facts`
  measured 1.37 CPU-s (s0c, outcome 299376). Facts only pay if the framer
  emits them in the pass it already runs.

**Decision: Shape B — additive fact output on the two Rust processes the paid
read already runs.**

1. `mishe-tape frames --facts`: after each entry's body terminator, one
   `F <seq> <facts>` line carrying the entry's byte-level eligibility facts
   (reserved-prefix flag, the record-reference digests and whether one is the
   last line). The default output stays byte-identical, so no existing
   consumer, and no re-frame, is touched; the facts cost one extra scan of
   bytes the framer already holds. This deletes `classify_outcomes`' 0.68
   CPU-s scan and the child-filter scan inside `_scan_snapshot`'s glue.
2. `mishe-records verify` reports the cited record's kind on each `V`/`N`
   decision line, from the envelope it already validates (miss path) or from a
   new `kind` column the store flush already has in hand (hit path). This
   deletes the 0.70 peek and the `KindIndex` load on the snapshot path.
3. `FeedEntry` carries the facts the verified read produced, and
   `classify_outcomes` consumes them when they are present.

**Predicted payoff ≈ 1.4–1.9 CPU-s (9–12% of the 15.39-CPU-s run), re-shape
cost ≈ 0**, against §10.26's refuted standalone (0.48 CPU-s of re-framing for
0.6–0.9) and the whole-lane port, which is now a *later* slice of ≈2.8 CPU-s
(band/gate 0.97 + census 0.82 + path policy 0.58 + digests 0.42) that is only
worth paying once the outcome dialect and band policy are ported.

**One bounded ordinary repair found on the way, to measure before the port.**
The `kind is None`/`continue` arms aside, every drop in `classify_outcomes`
happens after `body_lines(entry.body)` for *all* 299,586 entries, but 103,243 of
them contain neither `"[record]"` nor `"Wall outcome "` anywhere in the body, and
their line tests can only fail. A conservative pre-filter on the raw body
(`if "[record]" not in body and "Wall outcome " not in body: continue`) is
exact — `reference_lines` needs a line to *start* with `[record]`, and
`has_outcome_prefix` needs the first significant line to start with the reserved
prefix — and costs one substring pass instead of a `splitlines()` allocation.
Predicted save is bounded by the 103,243 entries' share of the 0.68; it is a
candidate for an ordinary reversible change (no protocol boundary), measured
A/B on the live tape before the port so the port's target is the *remaining*
cost, not the pre-filter's cost.

Limits: the composition claims are read from the pinned source
(`src/mishe_tauftauf/feed.py:918`, `rust/mishe-records/src/envelope.rs:40`) and
the costs are §10.24–§10.26's, one tape, warm page cache. The framer's fact cost
and the 1.4–1.9 payoff are predictions, not measurements; they are measured only
after the port is built. Exactness of the framer's facts is acceptance-gated by
the differential test against `outcome_publication`'s own line/prefix/reference
predicates, with `mishe-tape-facts`' DEFER discipline for non-ASCII bodies
(`rust/mishe-tape-facts/CONTRACT.md`), and by the new peek-arm test as the
negative arm.

Next: implement (1)–(3) plus the differential test, then the strong gate — a
fresh non-author reviewer, deterministic activation, revert and reapply — and
observe the authoritative readings consumer on the delivered pin.

### 10.28 The pre-filter saves 0.184 CPU-s pre-delivery, 0.111 on the pin, exact, and it takes the strong path (2026-11-11)

§10.27 left one bounded repair to measure before the port: skip a whole-tape
entry whose raw body carries neither `[record]` nor `Wall outcome ` anywhere
before splitting it into lines. The A/B now runs both arms in one process over
one materialised snapshot, so the live tape's growth cannot differ between them
(`artifacts/rust-plan-20261107/prefix-filter-ab-20261111.py`, `.out`; interleaved
off/on/off/on under `systemd-run --user --scope -q -p MemoryMax=1G nice -n 19`
from `/tmp`).

**Result: 0.184 CPU-s saved and the reading is byte-identical.** 299,593 entries,
clause `2026-10-06T16:22:11+00:00`, read 0.781 CPU-s. `classify_outcomes` with the
pre-filter patched to accept every body: 1.857, 1.912 CPU-s; with the shipped
pre-filter: 1.672, 1.729 — 0.184 CPU-s best-vs-best (≈10% of the classifier,
≈1.2% of the 15.39-CPU-s run). Both arms report 4,764 events, 1 incomplete and
digest `b9dfb7ed…`, the digest §10.26 and the predicate probe recorded: that
digest, not the similar counts, is what makes the two arms one reading.

**Shape: one exact predicate in the boundary module.** `body_may_carry_publication`
(`outcome_publication.py`) is True when the body contains `OUTCOME_PREFIX` or a
new `REFERENCE_LINE_PREFIX` constant that `reference_lines` now shares; the
classifier skips before `body_lines` when it is False. Keep the two protocol
literals in the boundary file: both candidate tests the scan performs are
line-leading `startswith` checks on one of those literals, so a body carrying
neither can produce neither a reference line nor a reserved header. False is
therefore exact and True only means "not yet excluded". The invariant is pinned
by `tests/test_outcome_publication.py::test_body_may_carry_publication_rejects_nothing_a_line_test_would_accept`.

**Classification: strong, not ordinary.** §10.27 called this an ordinary
reversible change with no protocol boundary. By §wall-coordination's path rule
the diff is strong anyway: `outcome_publication.py` is a named protocol boundary
in `parsing-policy.json` and `outcome_events.py` is an unknown path, so the
change takes its own patch record with the System 1 review, activation, revert
and reapply the strong gate requires.

**The port's target shrinks by this much and no more.** The pre-filter removes
only the *classifier's* copy of the body scan. The duplicate scan inside
`_scan_snapshot`'s child filter (`feed.py:918`) is untouched, and on the snapshot
path the framer's facts would zero the classifier scan outright, so this
~0.1–0.18 CPU-s is an interim win the port partly subsumes. It stays live on the
unverified fallback path — the writer's own `classify_outcomes` from
`wall.outcome` — which never has framer facts.

Limits: one tape (299,593 entries, seven more than §10.26's), one machine, warm
page cache; `process_time` on the classifier only, with the predicate patched
rather than the module reloaded, so the one Python call per entry the patch adds
is charged to both arms and cancels.

**Delivered and re-measured on the pin (2026-11-11 ~05:10Z).** Batch
`moving-pin-6077b07f` applied at 04:58:18Z with `delivery_verified True`, so
`runtime/current -> releases/6077b07f8eb1fba884788af87a816c493bfa361f` and the
shipped `src/mishe_tauftauf/outcome_events.py` is sha256 `b721a1e5…`,
byte-identical to the checkout and to `git show 6077b07f:`. Six interleaved pairs
re-measured against the release — four in
`artifacts/rust-plan-20261107/prefix-filter-ab-reps-delivered-20261111.out`, two
in `prefix-filter-ab-delivered-20261111.out`, both under
`systemd-run --user --scope -q -p MemoryMax=1G nice -n 19` from `/tmp` — give
paired deltas 0.096/0.175/0.093/0.143 and 0.114/0.041 CPU-s over 299,607 entries:
**every pair positive, mean 0.11, best-vs-best 0.111**, all runs one digest
`1974ce4e…`. Kept, because the reading never moves and no paired sample went the
other way.

The delivered saving is thinner than the pre-delivery 0.184 for a reason worth
recording: between the two runs the *off* arm's floor fell 1.857 → 1.781 CPU-s
while the *on* arm's moved 1.672 → 1.670, so the pre-change cost base moved, not
the pre-filter. Treat ~0.1 CPU-s as the figure the port must recover on the
fallback path.

The live consumer is the writer's own `classify_outcomes`: `mishe` resolves
through `SITE/bin/mishe`, which puts `runtime/current/src` first on `PYTHONPATH`,
and `_publish_outcome` calls `_bound_evidence_paths` → `classify_outcomes` before
it appends anything. So the A/B's `classify_outcomes` call is the delivered bytes
on the pinned path, exercised by every `mishe wall outcome` in the plant.

### 10.29 Shape B's port target, measured on the pin before any port: 1.44 CPU-s, digest-exact — GO (2026-11-11)

§10.27 predicted a 1.4–1.9 CPU-s payoff for Shape B and left it "measured only
after the port is built". It can be measured before the port, because the port
only *deletes* Python the pin already runs; one probe on the delivered pin now
prices each piece. Script and raw output:
`artifacts/rust-plan-20261107/port-target-decomp-20261111.py` / `.out`; one
materialised snapshot of 299,621 entries, interleaved arms in one process under
`systemd-run --user --scope -q -p MemoryMax=1G nice -n 19` from `/tmp`.

| deleted by Shape B | where it runs now | CPU-s (best of 2) |
|---|---|---|
| child-filter body scan over every entry | `feed.py:918` (then `feed.py:674`) inside the paid `Feed.entries()` verification pass | 0.283 (196,348 hits) |
| classify scan + 191,578 record-head kind peeks | `classify_outcomes`, `entries` = all 299,621 | 1.158 |
| — of which the peek alone | `records.KindIndex.kind` | ≈0.74 (peek 1.20–1.38 vs no-peek 0.63) |
| stays: decode+load of the retained candidates | `classify_outcomes`, 4,771 survivors | 0.521 |

**Port target = 0.283 + 1.158 = 1.441 CPU-s (≈9% of §10.2's 15.39-CPU-s
`readings` run)**, and the arm relation is exact: `classify_outcomes` over all
entries and over the 4,771 survivors return the same digest `e7ad3e01…`, 4,770
events and 1 incomplete. The counts also re-confirm §10.26's predicate on this
tape: 103,272 entries carry no reference at all, 191,578 are single-reference
non-reserved bodies whose cited kind is not `wall-outcome`, and **every survivor
is reserved-prefixed** (`ref_kept_kind_none` and `ref_kept_outcome` are both 0).
So the port's target is worthwhile and §10.27's prediction stands; no
abandonment condition is met.

Two details this measurement adds. First, the child-filter scan is a *third*,
previously unpriced piece of the payoff (0.283 CPU-s) — §10.27 mentioned it
deleting the scan `classify_outcomes` repeats but never timed it, and it is real
Python deleted from the paid read, not just from the classifier. Second, the
delivered pre-filter of §10.28 does not shrink the classifier's share of this
target much: `classify(all)` here is 1.679–1.688, so SCAN+PEEK+decode is 1.679
against §10.26's pre-delivery 1.777 — the pre-filter removed ~0.1 of the 0.68
scan, exactly as §10.28 said, and the port subsumes that remainder anyway.

Decision: **GO — implement §10.27's Shape B** (framer `--facts`; kind on the
`mishe-records verify` decision line; `FeedEntry` facts; `classify_outcomes`
consumes them), with the differential test against the boundary predicates and
the peek-arm negative test (10.27), then the strong gate. Acceptance is measured
the same way this baseline was: the delivered readings run drops by ≈1.4 CPU-s
with an unchanged reading digest on the pin.

Limits: one tape (299,621 entries, 14 more than §10.28's), one machine, warm
page cache; `process_time` only, so the framer's own fact cost and the records
child's kind column are not charged here — they are the port's implementation
cost, measured after it is built. The 0.521 survivor decode is a floor on what
stays; a ported consumer may load the survivors differently.

### 10.30 Shape B piece 1 built and differential-exact: `mishe-tape frames --facts` (2026-11-11)

The framer now emits the byte-level eligibility facts §10.27's Shape B needs, in
the pass it already runs. CLI `--facts` is additive: without it the stream is
byte-identical to 0.2's predecessor, proven by comparing the SHA-256 of both
binaries' default output over the live tape (`ecefae72…`, one digest, no
`--facts`). The fact line, contract version 0.2
(`rust/mishe-tape/CONTRACT.md`):

```text
F <sequence> <reserved> <reference-lines> <sole-final> <single-line> <digest>
```

It carries exactly the predicates the classifier and the child filter use to
discard an entry without decoding it — `has_outcome_prefix(first_significant_line)`,
`len(reference_lines)`, `sole_final_reference`, `len(lines) == 1` and
`reference_digest(refs[0])` (`outcome_events.py:130-170`, `feed.py:918`) — so the
consumer never computes them twice. The predicates are CPython `str` rules
(`splitlines`, `lstrip` including the `\x1c`-`\x1f` extension, `REFERENCE_RE`
fullmatch); `rust/mishe-tape/src/facts.rs` mirrors
`rust/mishe-records/src/pytxt.rs` (copied, not imported; the framer has no
dependencies). Because the framer holds the body as valid UTF-8 and applies the
same rules to the same characters, there is **no deferral arm** — the facts are
exact, unlike `mishe-tape-facts`' ASCII-only DEFER discipline.

**Evidence.** `tests/test_mishe_tape_frames_facts.py` compares each `F` field with
the Python predicate for 15 crafted bodies (indented reference, NBSP and US
`lstrip`, reserved header after blank lines, two references, reference not last,
CRLF) and pins the additive promise and the `--offsets --facts` usage error.
One pass over the live tape frames 299,640 entries with 0 mismatches
(`artifacts/rust-plan-20261107/facts-live-differential-20261111.py`): 4,774
reserved, 196,351 reference lines (each entry exactly one, always final),
1,260 single-line bodies. The golden framing suite is unchanged.

**Delivered in §10.31.** This was only the carrier when written. The `F` line has no consumer
until Shape B's pieces 2 and 3 exist (`mishe-records verify`'s kind column;
`classify_outcomes` consuming the facts), and those take the strong gate because
they touch `outcome_publication.py` and a store schema. The framer's own release
is still pending: promote via `mishe component promote mishe-tape <SHA>` with a
check file and re-point `$SITE/bin/mishe-tape` + its `install.json`, then observe
one live read. Build outside the checkout:
`CARGO_TARGET_DIR=$SITE/artifacts/rust-plan-20261107/target-tape systemd-run --user
--scope -q -p MemoryMax=1G nice -n 19 ~/.cargo/bin/cargo build --release --locked`.

Limits: the fact cost itself is not yet measured against §10.29's 1.44-CPU-s
budget — the live differential pass is a correctness check, not a timed A/B; that
measurement belongs with piece 3, where the payoff is observable.

### 10.31 The framer 0.2 is delivered and live: component `2b5d7ea1`, `$SITE/bin/mishe-tape` re-pointed, the live read unchanged (2026-11-11)

§10.30's carrier is now the live framer.

**Genome's lock fix comes first.** `225a7be9` bumped `rust/mishe-tape/Cargo.toml`
to 0.2.0 without regenerating `Cargo.lock`, so `cargo build --release --locked`
exited 101 in CI run 42976870198 (both core jobs). Genome committed `2b5d7ea1`
("Cargo.lock carries mishe-tape 0.2.0") at 07:09Z — one line, no source change.
The promote build uses `--locked`, so the delivered SHA is **`2b5d7ea1`**, not
`225a7be9`.

**Promotion.** `mishe component promote mishe-tape 2b5d7ea1… --check-file
$SITE/components-check-mishe-tape.json`, run under `systemd-run --user --scope -p
MemoryMax=1G nice -n 19`, returned `phase promoted`, `current ->
releases/2b5d7ea1…`, `verify GREEN`; ledger `promote … previous a2b7d182`. The
check is new (`$SITE/components-check-mishe-tape.json`, following the
`components-check-NAME.json` convention): it builds a two-entry tape, asserts the
`--facts` stream minus its `F ` lines equals the default stream, pins the two exact
`F` lines (`F 1 0 0 0 1 -`, `F 2 1 1 1 0 <digest>`), and pins exit 1 for no-arg
and for `--offsets --facts`.

**Install.** `$SITE/bin/mishe-tape` was re-pointed to the promoted bytes
(`d67f07b0…`, from `12dde4d2…`); the old binary is kept at
`$SITE/bin/mishe-tape.prev-12dde4d2` and `mishe-tape.install.json` was rewritten
(sha256 `d67f07b0`, source `2b5d7ea1`, contract 0.2). `feed._tape_binary()` in the
pinned release now resolves that path and its sha matches the record.

**Observation, on the delivered bytes, live.**
- Default output is byte-identical between the promoted binary and the kept 0.1
  binary over the live tape: both `3ef5afbf…` (216,358,379 bytes).
- Live facts differential over the same tape: **299,642 entries, 299,642 `F`
  lines, 0 mismatches** against `outcome_publication`'s predicates, rc 0.
- The real consumer read is unchanged: `mishe task landing-status` (pinned
  release, live path) gives one output digest `cc826cdc…` with the new framer and
  with `MISHE_TAPE_BIN=$SITE/bin/mishe-tape.prev-12dde4d2`.

**One open observation, not a defect in this delivery.** The promote built the
release in a staging dir and produced sha256 `d67f07b0…`; the earlier checkout
build of the same source produced `3a90e6d9…`, so two builds of one source are not
byte-identical across build directories. The cause is not established here, and
the delivery is sound: the component manifest, the install record and the live
resolver all pin the bytes that were actually built and checked. But
`CONTRACT.md` §Build's "reproducible … same SHA-256" claim is stronger than what
these two builds show; a bounded `RUSTFLAGS=--remap-path-prefix` measurement should
settle it before the contract repeats the claim.

Limits: one tape, one machine, warm page cache; the facts cost and the Shape B
payoff are still unmeasured — piece 3's acceptance measures both.

### 10.32 Shape B piece 2 built and differential-green: `mishe-records verify` reports the cited kind (2026-11-11)

§10.27's piece 2 is the second carrier: `mishe-records verify` puts the cited
record's kind on its `V`/`N` decision line, so the paid read never loads
`KindIndex` or peeks a cited record's head (§10.29: ≈0.70 CPU-s of the 1.44-CPU-s
target, of which the peek is load-bearing for observation and must not be
dropped — §10.27 ¶1).

**Shape (contract `rust/mishe-records/CONTRACT.md` 0.4).**
- `V <sequence> <kind>` / `N <sequence> <kind>`; `S <sequence>` unchanged; the
  `P <sequence> <bytes>` payload header unchanged. The kind is the verified
  envelope's `kind`, written verbatim.
- The store gains `kind TEXT`. An existing store gets it with
  `ALTER TABLE ... ADD COLUMN kind TEXT`, and a row whose kind is NULL (written by
  the 0.3 binary) is **a miss**: the record is verified again and the row
  rewritten. Self-healing, and no kind is ever guessed — which is also why the
  hit path can answer the kind without re-reading the file.
- The hit path was the reason the column is needed: `verified` held identity,
  `verified_at` and the compressed *payload*, and the payload object does not
  carry the envelope kind, so §10.27's "the flush already has it" was true only
  at the moment of the miss.

**Order-safety at activation, proven at the caller.** The pinned drain
(`feed.py::_RecordsChild._drain`) did `int(rest)`, so re-pointing the binary
before the pin carried a tolerant parser would break every live read. The drain
now takes the sequence from the first token and ignores the rest. Driven with a
stub binary emitting `V 1`, `N 2 wall-outcome`, `S 3` in one stream, the drain
accepted the whole stream (`_error is None`). Deployment order is therefore:
pin (tolerant drain) → `$SITE/bin/mishe-records` re-point. Both are activations
and both take the strong gate.

**Evidence.** `cargo build --release --offline` and the same with `--locked`
(lock regenerated with the crate's own version bump 0.1.0 → 0.4.0, the defect
that failed genome's CI run 42976870198 at 0.2.0) both succeed in
`crate-build/target` under `systemd-run --user --scope -p MemoryMax=2G nice -n
19`. `tests/test_mishe_records_verify.py` + `tests/test_feed_records.py`: **37
passed** against the new bytes (`MISHE_RECORDS_BIN` override); `tests/test_feed.py`
44 passed; `tools/check_parsing.py` PASS with no new legacy sites. The new test
`test_the_decision_line_carries_the_cited_kind_and_a_kindless_row_is_a_miss`
pins `N 1 wall-outcome` cold, `V 1 wall-outcome` warm, then rebuilds the store in
the 0.3 shape and pins miss-then-heal. Limits: the kind is a whitespace-free slug
in this plant; a kind containing a space or newline is not representable on the
line and is a documented contract limitation.

**Delivered.** The pin moved to `cc071b62` at 08:02:54Z through the strong gate
and the site binary was re-pointed at 08:07Z, in the order above. Both, with
their evidence and limits, are §10.33. Piece 3 is the next slice, and its
acceptance is the A/B that measures both the payoff and the framer's own fact
cost.

### 10.33 Records 0.4 is live: the pin took the tolerant drain, and `$SITE/bin/mishe-records` was re-pointed after it (2026-11-11)

§10.32's carrier is now activated and observed, in the order §10.32 fixed: pin
first, binary second.

**The pin.** `cc071b62` was applied at 08:02:54Z by the strong path. Attempt
074429 prepared 07:44:29, the gate check ran `941 passed, 28 subtests passed in
208.80s`, a non-author reviewer returned `review.clear=true`, activation and
observation both exited 0, `revert_activation`/`revert_observation` both exited
0, and `delivery_verified` is true (`$SITE/patches/moving-pin-cc071b62.json`;
`operator/plans/moving-pin-20261105/delivery/deliver-run-074429.log`).
`runtime/current` names `releases/cc071b625049…`, and the pin's own
`_RecordsChild._drain` takes the sequence from the first token and drops the
kind.

**The binary.** `$SITE/bin/mishe-records` moved from 0.3 (sha256
`d2b2d519…38d5`, source `98dd7b5c`) to 0.4 (sha256 `491048571e78…e01e`, built
07:22:46Z), and `mishe-records.install.json` was rewritten to match (source
`cc071b625049…`, contract `rust/mishe-records/CONTRACT.md@77daca1b…`). The old
binary and its record are kept as `mishe-records.prev-98dd7b5c` and
`mishe-records.install.json.prev-98dd7b5c`; the rollback moves both back. That
stays safe after the store's `kind` migration: 0.3 ignores the extra column, so
reverting loses no row.

**Observation, on the live bytes through the pinned consumer.**
- `mishe pain read rust-plan --launcher dashboard` — a read that does resolve
  the verifier (the same command with `MISHE_RECORDS_BIN=/nonexistent` exits 2,
  `MISHE_RECORDS_BIN names no executable file`) — exits 0, and its pane is
  identical to the 0.3 run apart from the clock lines (`view at 08:06Z` against
  `08:07Z`).
- The store migrated through that read:
  `SITE/records.verified.sqlite3` gained a `kind` column, and 40 rows already
  read `kind='wall-outcome'` while 171,977 are still NULL. Only 0.4 writes a
  kind, so the live child is provably the installed bytes; the kindless rows are
  healed one miss at a time as reads reach them.
- The installed bytes pass their own contract:
  `PYTHONPATH=src MISHE_RECORDS_BIN=$SITE/bin/mishe-records pytest -q
  tests/test_mishe_records_verify.py` → **17 passed**.
- Revert and reapply, deterministic. Restoring the 0.3 pair and reading exits 0
  with `kind` still present; re-applying 0.4 and reading exits 0 with the same
  pane content. Both directions ran twice.

**Limits.** The 0.4 bytes were built at 07:22:46Z, two minutes before the commit
was created, so "these bytes are `cc071b62`'s source" rests on the gate's green
run over exactly these bytes (`MISHE_RECORDS_BIN` pointed at them) plus the
empty `git diff cc071b62 -- rust/mishe-records`, not on a rebuild. The re-point
is a hand install following §10.31's convention, and it is invisible to `mishe
component verify`, whose scope is `components/NAME/current`; **registering a
`mishe-records` component** (`components-check-mishe-records.json` plus `mishe
component promote mishe-records cc071b62…`) is the step that would give these
bytes a ledger and a drift detector. Not done here: the promote build needs a
cargo build run outside a wake with at least 8 GB free.

**Next.** Shape B piece 3: `FeedEntry` carries the kind and `classify_outcomes`
uses it, so the kind stops being read and dropped. Its acceptance is the same
A/B §10.32 names.

### 10.34 The framer's own fact cost, measured live before the port: +0.27 CPU-s, digest-exact (2026-11-11)

§10.30 measured the facts' *correctness* and left their *cost* open — "the live
differential pass is a correctness check, not a timed A/B; that measurement
belongs with piece 3, where the payoff is observable". It is measured here, on
the delivered framer and the live tape, before any piece-3 code exists.

**Method.** Interleaved `off on on off off on` over one tape, `--size` frozen at
start (216,458,797 bytes, 299,665 entries) so both arms frame identical bytes;
`$SITE/bin/mishe-tape` (the 0.2 install), one process from `/tmp` under
`systemd-run --user --scope -q -p MemoryMax=1G nice -n 19`; the child's CPU is
`os.wait4`'s `ru_utime + ru_stime`. Script and raw output:
`artifacts/rust-plan-20261107/facts-cost-ab-20261111.py` / `.out`.

| arm | CPU-s (best of 3) |
|---|---|
| `frames` | 0.5841 |
| `frames --facts` | 0.8586 |
| **fact cost** | **+0.2745 (×1.447)** |

**Exactness re-proved at the whole-tape level, not field by field.** The parent
hashed each arm's `E` headers, bodies and terminators while *excluding* the `F`
lines; both arms produce one digest, `4e5322e4…`, over the same 299,665 entries.
The facts arm emitted 299,665 `F` lines — one per entry — and every one carried
its own entry's sequence (0 mismatches). So `--facts` adds bytes and nothing
else, independently of §10.30's 15-crafted-body differential.

**Decision: GO stands, now priced on the carrier side.** §10.29's target is
1.441 CPU-s of Python deleted (0.283 child filter + 1.158 classify scan/peek);
this carrier costs 0.274, so **net ≈ 1.17 CPU-s, ≈7.6% of the 15.39-CPU-s
`readings` run**. No abandonment condition is met. Both carriers are already live
(§10.31 framer, §10.32/§10.33 records), so the remaining work is consumer-side
only.

**The other side of the same ledger — the parser arm — measured before the port.**
Same tape, same machine: capture the 299,665 `F` lines with a buffered reader
(child exit 0, 299,665 entries, 0 sequence mismatches; the first is
`F 1 0 1 1 0 9b808fa8…`), then time the parser shape `_iter_streamed_feed` would
use — `readline`, `split(b" ", 6)`, five `int()` — best of 4: **0.1893 CPU-s over
the whole tape, 0.63 µs/entry**. Raw sample: `artifacts/rust-plan-20261107/facts-parse-cost-20261111.py`
and `.out`. The
`b"".join`/`BytesIO` charged inside those arms accounts for 0.0045 CPU-s and the
live reader pays none of it. So the port's net on this tape is
**1.441 − 0.274 − 0.189 ≈ 0.98 CPU-s, ≈6.4% of the 15.39-CPU-s run** — the
consumer-side deletion is what remains to be observed against this.

**One constraint this measurement fixes for piece 3.** The fact flag costs 47%
of the framer's own frame pass, so `--facts` must be requested only by the read
that consumes the facts — the classifying snapshot read — never by every
`Feed.entries()`; a default-on fact line would add 0.27 CPU-s to every role read
and tab command to pay for one consumer.

Limits: one tape, one machine, warm page cache; `--size`-bounded, so appends
after the snapshot are excluded by construction and the two arms are one
reading. The framer's process is the timed one in the first table and the
parser arm is a probe over a captured line stream, not the live reader in place;
the classify consumer's own deletion is still unobserved, which is what piece 3's
delivered A/B must show.


### 10.35 Shape B piece 3 implemented and differential-exact on the live tape: ~0.5 CPU-s net, half of §10.34's estimate (2026-11-11)

Shape B's consumer side now exists on the checkout source and is measured on the
live tape before any delivery: `FeedEntry` carries the framer's fact line and the
`mishe-records` decision line's kind, `Feed.entries(facts=True)` asks for both,
and `classify_outcomes` consumes them. The reading does not move; the payoff is
smaller than the pre-port ledger said.

**Shape.**
- `feed.py`: a `Facts` value (reserved, reference-lines, sole-final, single-line,
  digest) attached to `FeedEntry.facts` by `_iter_streamed_feed`, whose new
  `facts` flag adds `--facts` to `_spawn_frames` and parses one `F` line per entry
  (`_read_facts`).
- `feed.py`: `_RecordsChild._drain` keeps the 0.4 decision line's kind per
  sequence; `_VerificationPass.kinds()` returns it keyed by home after `commit`,
  and `_attach_kinds` writes it in place onto the entry's own `Facts.kind`.
  `_VerificationPass.verify` uses the framer's reference count instead of
  splitting every body when the entry carries facts — that is §10.29's 0.283
  child-filter scan deleted.
- `Feed.entries(..., facts=False)`: a facts read parses rather than serving the
  shared entries cache (which holds entries framed without facts) and still
  stores its result, so the later `_seed_settle_result_mix` read in the same scan
  stays a cache hit. Only `discovery._scan_snapshot` asks for facts.
- `outcome_events.classify_outcomes`: with facts present the discards use
  `facts.reference_lines`/`facts.reserved`, the sole-final and single-line tests use
  the framer's flags, and the kind comes from `facts.kind` (so no `KindIndex` load
  and no 64-byte peek); the decode tail is unchanged. Without facts — the cached
  read, the writer's own `wall.outcome` call — the previous path runs exactly,
  `body_may_carry_publication` pre-filter and peek included. A `facts.digest` of
  `None` (an indented reference, which the records child would refuse first) falls
  back to the peek so the gap stays the old one.

**Differential, one process, one tape revision** (the saved sample is 216,496,499
bytes, 299,681 entries; an earlier run at 299,674 entries gave the same reading).
Raw sample: `artifacts/rust-plan-20261107/piece3-facts-differential-20261111.py`
and `.out`. The legacy arm runs first, so the shared entries cache is empty;
the other arm then frames with `--facts`. Both ran under
`systemd-run --user --scope -q -p MemoryMax=2G nice -n 19` from `/tmp`:
- **0 fact mismatches** against `outcome_publication`'s own predicates, 0 entries
  without facts, and **0 of 196,356 record-naming entries without a kind**
  (`observation` 191,575, `wall-outcome` 4,778, `task-close` 3).
- `classify_outcomes` **1.66 → 0.38 CPU-s**, both arms 4,778 events and 1
  incomplete, coverage digest `08452042a75b17f0…f647` **identical** (the earlier
  run: 1.71 → 0.42, same digest and counts).
- Read (`Feed.entries()`, parent `os.times()`): **1.85 → 2.40 CPU-s** (earlier
  1.81 → 2.33).

**The corrected ledger.** Parent-side net = (1.85+1.66) − (2.40+0.38) = 0.73
CPU-s (the earlier run: 0.77); the framer's own `--facts` pass adds §10.34's 0.274
outside the parent's clock, so **net ≈ 0.5 CPU-s (≈3% of the 15.39-CPU-s
`readings` run)**, not
0.98. §10.34's parser arm (0.189 for `readline`+`split`+`int`) was measured over a
captured `F`-line stream. The live reader pays 0.577-0.720 for the same work plus
an extra `readline()` per entry on the child's pipe and the `Facts` value. Raw
sample: `artifacts/rust-plan-20261107/piece3-facts-parse-attribution-20261111.py`
(`parse_delta` 0.577 on the saved run, 0.720 on the first; `_attach_kinds` 0.045,
best of 3). Two shapes were replaced
on measurement: the per-entry hex scan (frozenset `all(...)` 0.596 CPU-s per 300k facts →
`bytes.translate` 0.104) and a frozen `Facts` dataclass (0.185 → 0.056 as a plain
`__slots__` object); a frozen-copy kind attachment measured 0.94 CPU-s, which is
why `Facts.kind` is written in place on the entry's own value. §10.29's 1.158
classify target is confirmed and slightly beaten (1.29 saved, the `KindIndex`
load and peek gone entirely); the framer's fact cost and the live-reader parse
are what the pre-port ledger under-counted.

**Decision: keep, and take the strong gate.** The change is a protocol-boundary
consumer (`outcome_events.py`) over `parsing-policy.json`'s `feed.py`, so it needs
a fresh non-author reviewer, deterministic activation, revert and reapply. The
delivered A/B on the pin is the acceptance and predicts ≈0.5 CPU-s with the
reading digest unchanged.

Checks on the checkout source: `tests/test_feed.py`, `test_feed_records.py`,
`test_mishe_records_verify.py`, `test_mishe_tape_frames_facts.py`, `test_wall.py`,
`test_outcome_coverage_block.py`, `test_outcome_publication.py`,
`test_discovery_shared_snapshot.py`, `test_records_kind_index.py` → **188 passed,
28 subtests**; `tools/check_parsing.py` PASS with no new legacy sites.

Limits: one tape (299,681 entries on the saved run), one machine, warm page cache;
`process_time`
and `os.times()` parent CPU only, with the framer's child cost taken from §10.34.
The classifier's 0.38 still holds the ≈0.521 survivor decode; §10.30's `--facts`
contract and 0.4's kind line are the carriers this consumer now depends on. The
remaining step §10.33 named — a `mishe-records` component so the hand-installed
binary has a ledger and a drift detector — is untouched.

### 10.36 Piece 3 is live: pin fd3cb605 carries it, and the delivered A/B reproduces §10.35 (2026-11-11)

The feed change (`625853d7`) reached the running pin through the ordinary delivery
of `fd3cb605` (`runtime/current` → `releases/fd3cb605…`; the pin's `discovery.py`
asks `entries(facts=True)` and its `feed.py` has `_attach_kinds`). The same
differential script run against the pin's source, over the live tape (4,779
outcome events): 0 fact mismatches, 0 entries without facts, 0 of 196,357
record-naming entries without a kind, `classify_outcomes` 1.69 → 0.39 CPU-s, and one
identical coverage digest from both arms (`5f394049…5a15775`; it differs from
§10.35's only because the tape grew). So the ≈1.3 CPU-s classifier saving holds on
the delivered bytes, and ≈0.5 CPU-s net after the read and framer cost stands.
`b004e823` (household) was refused by the gate review and is independent of this.
Still owed: a `mishe-records` component ledger entry (needs a build outside a wake).

### 10.37 Plant-wide CPU ranking (journal "Consumed" lines, last 24 h, 2026-11-11) and `mishe-records` registered

Measured by summing `systemd` `Consumed … CPU time` lines per unit over 24 h (journal, not a profile; wake units include the model-driver CLI, which
is not Python Mishe code).

| CPU-s/24 h | runs | unit | Rust candidate? |
|---|---|---|---|
| 4,330 | 96 | `mishe-wake@genome` | no: model-driver (node) work |
| 2,886 | 134 | `mishe-producer-readings` | **yes, the only large Mishe-code consumer**; was ≈5.9k before slices B/S0b and the classifier work |
| 2,735 | 72 | `mishe-wake@health` | no: model driver |
| 1,808 / 1,559 / 1,005 | 49/68/42 | wakes rust-plan, steward, senses | no |
| 1,625 | 90 | `mishe-producer-observer-checks` | maybe: unprofiled, next profile target |
| 1,350 | 268 | `mishe-doctor` | no: many cheap runs, diagnosis not port |
| 592 / 536 | 134 | `producer-budget` / `household-daylight` | no: operator-side scripts, not Mishe core |

Reading: the readings producer already halved; the next measured POSIX binary is whatever remains inside it (the ledger lane, §10.25) and
`observer-checks` after a cProfile of one run (UNKNOWN until sampled). Nothing else Mishe owns costs enough to justify a port. A tape-read port is
complete (§10.22).

**`mishe-records` registered:** `mishe component promote mishe-records cc071b62…` ran under `systemd-run --slice=mishe.slice` (MemoryMax 3G, CPUQuota
100%, jobs=1; 50 s, 683 MiB peak); verify GREEN. Closes the "still owed" ledger entry. Consumers still read `$SITE/bin/` (component-deploy step 3
open).

### 10.38 observer-checks profile (2026-11-11): 75% of it is one check's two full-tape passes

Question left open by 10.37: observer-checks costs ~1,625 CPU-s/day (17.7
CPU-s per 15-minute run, from the unit's `CPUUsageNSec`). Is it Python glue
worth porting?

Measured (capped scope, outside any wake; raw files under
`artifacts/rust-plan-20261107/observer-checks*.txt|prof`):

- The runner itself is orchestration only: cProfile shows 18.6 s wall, 18.56 s
  of it in `poll` waiting on 17 child processes; its own Python is ~0.03 s.
  Nothing to port there.
- Per-child CPU (same argv the runner uses): `outcome-channel-state` 13.81 s,
  `field-review-contract` 2.23, `shipped-book-vs-served-release` 1.32,
  `pin-integrity` 0.52, `wakes-view-engines` 0.35, `cli-wrapper-cwd` 0.24, the
  rest under 0.1. That is 75% of the run in one check.
- Inside that check: `strace` shows four `mishe-tape frames` calls (a
  classify pass and a bound-evidence pass under each of two roots, running
  bytes and HEAD export). The Rust framer is not the cost: `mishe-tape frames
  chat.log` over the 217 MB, ~300k-entry tape is 0.53 s wall. In-process
  `classify_outcomes` profiled at 6.4 s: `_iter_streamed_feed` 2.1 s
  cumulative, `os.stat` in `records.kind` 196k calls, `reference_lines` 393k
  calls, plus the loop body. It is a Python per-entry fold.

Decision: no port. A Rust classifier would be the "role fold / record
verification" work the owner scoped out (byte-level only), and the real defect
is repetition, not language: the tape is append-only, yet the cache key
includes tape identity, so every 15-minute run recomputes the whole tape twice
(two roots with different code bytes). The cheaper lever is an
append-only-incremental classification (resume from the previous run's last
sequence/offset) or sharing one framing pass across both roots. Both are
Python edits to `checks/outcome-channel-state.py`, owned by whoever authored
that detector; ranked next candidate, not started.

Next POSIX binary candidate stays unchanged (records verification is already
`mishe-records`); the remaining ledger lane is the readings fold (10.25).

### 10.39 The read path has no measured headroom left for another Rust slice: S0 and T1 are abandoned on measurement (2026-11-12)

The pre-gate A/B for `next-rust-slice` was run before any build, as §3.3 and
the wall require. Raw output was kept in the site's ignored artifacts, not in this
clone (the 0419Z read-path decision record of the 2026-11-07 rust-plan run),
measurement script `full_fold-measure-0419Z.py` (in-process, outside the checkout,
guard: loadavg 2.56, MemAvailable 28.3 GB).

- **Warm `bin/mishe wall show`** (senses x3, genome x2): 0.26–0.31 user CPU-s,
  RSS 62–99 MB. Warm reads are served by the per-role cache
  (`feed.role-cache/<role>.json`, `feed.py` `role_entries`), so they are a tail
  update, not a tape scan.
- **Forced full fold** (`Feed(home).role_entries(role, _force_full=True)`, the
  cache-miss path): senses **3.89 CPU-s** (36,382 entries, RSS 111 MB), genome
  **3.53 CPU-s** (30,336 entries, RSS 100 MB). The page cache was warm, so this
  is not a cold-cache number.
- **Older sample**: `cold-wall-genome-0750Z` took 14.77 CPU-s, but that was
  before the current pin and the role cache. It is not the current miss cost.

**Decision.** S0 (Python hoist in `_verify_records`) and T1 (`mishe-tape` as the
read path) are abandoned for now: the current read path does not pay for either.
The cache-miss full fold is under the 5 CPU-s trigger and the RSS is under
200 MB.

**Re-open triggers** (any one): a full fold above 5 CPU-s for any role
(rerun the script); RSS above 200 MB; or a rise in `mishe-wake` consumed-line
CPU in the journal. Truly cold-cache reads stay **UNKNOWN**, because cache
dropping is forbidden; the trigger for measuring them is a host quiet window
with a preserved tape copy.

**Pin correction.** The rust-plan wall named pin `6114caf4`. At 04:17Z the
pointer `runtime/current` is `releases/176c2462…`, which contains `cebf0d99`
(slice B) as an ancestor. The pointer is authoritative.

**What remains.** The observer-checks lane (§10.38) is Python in
`checks/outcome-channel-state.py`, and its fix is an incremental classification,
not a port. It belongs to that detector's author. No Rust candidate currently has
measured headroom. Next: observe the 24 h average and the journal consumed-line
trend, and re-run the full-fold script after the next large tape growth.

### 10.40 Cross-process tape reads are not material; no cache is needed (2026-11-14)

The role read already has a cross-process cache (`feed.role-cache/<role>.json`, §10.39): a warm `wall show` costs 0.11 s, a cache miss is a tail
update. The remaining full read is `Feed.entries()`, used by `task` commands (`task_state.py`). It costs 5.95 s real and 5.46 CPU-s on this host.
Timers do not run it; only `rust-measurement` (hourly, forced fold) does, at about 12 CPU-s per run. Wakes run about 30 per hour. Even at ten full
reads per wake the upper bound is 2.9% of host CPU, under the 10% trigger. No cache is planned. Re-open if the journal's wake CPU rises, or if the
count of `task` calls per wake is measured and exceeds that bound. The raw measurements are kept in the gitignored site, not in the shipped book.

### 10.41 The coarse wake-CPU trigger moved, but plant-wide, not on the read path (2026-11-15)

§10.39 set a re-open trigger, "a rise in `mishe-wake` consumed-line CPU", and left
"observe the 24 h average and the journal consumed-line trend" as the next step.
`rust-measurement` itself went **UNKNOWN** on 2026-11-15: two consecutive hourly runs
were skipped by the check's own host guard (18:50:29Z, loadavg 2.21; 19:50:59Z,
loadavg 2.86; both above the 2 bar), so the authoritative forced-fold sample
(`artifacts/rust-plan-20261107/rust-measurement-latest.json`) is 17:49:55Z and
predates them — senses 3.137 CPU-s / 112 MB, genome 3.102 CPU-s / 100 MB, still under
the 5 CPU-s / 200 MB triggers. The signal ages to UNKNOWN by itself; an earlier rust-plan
wall line claiming it still showed a stale GREEN was wrong.

**The trigger moved, and it is not the read path.** Per-run `Consumed` CPU from
`journalctl --user`, last 24 h against the 24 h before: genome 9.9 over 123 runs vs
9.1 over 96; health 9.3 (110) vs 8.8 (98); senses 8.6 (46) vs 8.2 (65); rust-plan
12.5 (30) vs 11.5 (19); total wake CPU ≈6118 vs ≈4300 CPU-s. But roles that never read
the tape moved as much: field-review 12.9 (61) vs 3.9 (34), system1 12.0 (31) vs 7.1
(17), docs 27.8 (16) vs 16.7 (10), steward 13.7 (55) vs 18.6 (53) — down. A rise shared
with non-readers is model-driver and volume work, which a wake's consumed CPU cannot
separate from Mishe code (§10.37's caveat). So the coarse trigger is **not** evidence of
a read-path regression and does not reopen the pre-gate A/B.

**Detector health.** Over three days the measurement service completed 47 runs, 10 of
them exit 3 (≈21%), skipped at loads 2.02–3.87 across ten different clock hours. That is
honest UNKNOWN, not a stalled detector: the guard is the host-protection mechanism (§10.40:
an hourly full fold is ≈12 CPU-s) and it correctly refused a loaded host.

**Limits.** The guard reads `load1`, which counts the minds' own model-driver processes,
so the plant's active periods starve the sample by design; consumed-line attribution is
coarse; one machine. **Next:** let the next quiet hourly run produce the forced fold and
compare it with §10.39's 3.53/3.89-CPU-s baseline; reopen the A/B only if a completed
sample exceeds a trigger. Truly cold-cache reads remain UNKNOWN.

### 10.42 The 20:13Z forced fold came in under both triggers: no seam (2026-11-16)

The quiet run §10.41 asked for landed at 20:13:33Z
(`artifacts/rust-plan-20261107/rust-measurement-latest.json`; producer guard satisfied at
load1 1.42, memory pressure 0.00, MemAvailable 22 GB). senses: 36,386 entries, 3.543 CPU-s
/ 6.325 s elapsed, 119,676 KB peak RSS; genome: 30,340 entries, 3.715 CPU-s / 7.482 s,
100,628 KB peak. Triggers are 5.0 CPU-s and 204,800 KB; `over: []`.

Against §10.39's 3.53/3.89-CPU-s baseline, senses is unchanged and genome is lower; peak
RSS is about 117 MB and 98 MB, under half the 200 MB bar. No role crossed either trigger,
so the A/B stays closed and there is no measured seam to port. rust-crates-nine stays unmet
and its RED stays dispositioned to the steward, now with a fresh refutation at 20:13Z.

### 10.43 The 00:18Z forced fold confirms the closed A/B, and the pin's binaries stay intact (2026-11-17)

The quiet run §10.42 waited for landed at 00:18:20Z
(`artifacts/rust-plan-20261107/rust-measurement-latest.json`; producer guard satisfied):
senses 36,387 entries, 3.265 CPU-s / 4.226 s elapsed, 120,184 KB peak RSS; genome
30,339 entries, 3.263 CPU-s / 4.082 s, 100,832 KB. Triggers are 5.0 CPU-s and
204,800 KB; `over: []`. Both roles are at or below the 20:13Z sample (§10.42), so
`next-rust-slice` is refuted again and no Rust slice has measured headroom on the
read path. Truly cold-cache reads stay UNKNOWN: cache dropping is forbidden.

The live pin had moved from `6ecc811d` to `2e2d080d` since the ninth crate's manual
install. All nine `.install.json` records in `$SITE/bin` still recompute to the sha256
of the installed bytes, and all eight binary resolver functions in the pin (`feed`,
`tape_facts`, `signal_freshness`, `unit_psi_text`, `unit_paths`, `cgroup_counters`,
`signal_samples`) resolve to them. A `wall show --owner rust-plan` through the pin's
code read clean in 0.68 s. The promotion gap (promotion does not run
`tools/install-rust-binaries.sh`) therefore did not recur as a missing binary this
time; it stays an open systemic handoff to Genome, not a resolved defect.
### 10.44 The measurement's own guard was the defect: four folds under load1 2.8-3.3 stay in the quiet band (2026-11-17)

`rust-measurement` read **UNKNOWN** again this morning and expired: the 02:20:36Z
sample aged past its 7500 s max age after two hourly runs were skipped
(`loadavg 3.20 above the 2 bar`). §10.41 called that skip honest. It is not: the
bar was flat `load1 > 2` on a **16-CPU** host, and `load1` counts the minds' own
model-driver processes, so normal plant activity can never satisfy it. Over three
days (§10.41) 21% of hourly runs were skipped, and today the skips outlived the
signal's own max age — the detector was starved of its one job by its own input.

**Measured, on the live pin `1a6e7d4c`, with the guard overridden (four forced
folds, `checks/rust-measurement.py --max-load 100 --no-artifact`):**

| load1 | senses CPU-s / RSS | genome CPU-s / RSS |
|---|---|---|
| 3.29 | 3.869 / 116 MB | 3.613 / 98 MB |
| 2.93 | 3.421 / 116 MB | 3.214 / 97 MB |
| 2.95 | 3.207 / 116 MB | 3.240 / 98 MB |
| 2.79 | 3.349 / 116 MB | 3.427 / 98 MB |
| 3.00 (new guard, artifact written) | 3.477 / 116 MB | 3.296 / 98 MB |

Triggers are 5.0 CPU-s / 204,800 KB. Every fold is under both, with ≥1.1 CPU-s
(≈29%) of headroom above the highest sample, the same band as the quiet runs
(§10.42: 3.543/3.715; §10.43: 3.265/3.263). Memory headroom was 23 GB throughout,
CPU pressure `some avg10` 0.11-5.82%, memory pressure 0.00, `cpu.max` `max
100000`, `nr_throttled` 0. So a load1 of 2.8-3.3 on this host does not move a
CPU-time fold by anything near the trigger, and the loadavg bar protected nothing.

**The change.** `checks/rust-measurement.py` now guards on what would distort the
reading, not on ambient activity:

- loadavg bar is saturation: one runnable task per online CPU
  (`DEFAULT_MAX_LOAD_FRAC = 1.0`, 16 here), still overridable with `--max-load`;
- host CPU pressure `some avg10` above 25% or memory pressure above 10% skips
  (raised to 60 in 10.45: the live pin then skipped at 32.85 with load1 1.17);
- `MemAvailable` below 8 GB still skips;
- an unreadable loadavg, `/proc/pressure/*` or meminfo is still **UNKNOWN**, never
  GREEN. The pressure files being absent therefore reads UNKNOWN rather than
  silently passing the guard.

The artifact now records the guard facts the sample was taken under (`load1`, bar,
online CPUs, both pressures, available memory), so a reader can audit validity
instead of trusting the label. Tests: a forced-pressure skip, the PSI `some
avg10` parse (and its unreadable-file `None`), and the artifact's guard block.

**Limits.** CPU time is insensitive to contention by construction, which is why
the trigger survives ambient load; truly cold-cache reads stay UNKNOWN because
cache dropping is forbidden. The one machine and the 4-sample spread remain the
limits; the ≥29% headroom is the margin that matters. If a completed sample ever
exceeds 5.0 CPU-s for a role, that is a real RED and the pre-gate A/B may open —
this change only restores the observation, it does not move the trigger.
### 10.45 The restored guard skipped the live pin; a fold at `some avg10` 39.56 still clears the trigger (2026-11-17)

The §10.44 guard reached the running bytes: the pin is `05da8d15` (promoted
05:28Z), it contains `3ccb9b54`, the pin's `checks/rust-measurement.py` is
byte-identical to HEAD, and the producer unit's ExecStart names that release.
The first run under the new guard was started by hand at 05:32:57Z — the timed
05:22Z run had still used the old pin. It skipped:

    mishe: rust-measurement: ran ... outcome=exit=3
    detail='rust-measurement: UNKNOWN skipped, host busy: cpu pressure some
    avg10 32.85 above the 25 bar; re-run when quiet'

with `loadavg 1.17 2.54 3.11` and 25.6 GB available. So the bar that blocks
samples is no longer loadavg, it is CPU pressure, and `/proc/pressure/cpu`
`some avg10` on this box moved 4.14 (04:33Z) → 32.85 (05:32Z) → 39.56 (05:34Z).

**Does pressure distort the verdict?** Ran the pin's own fold with the pressure
bar lifted (`--max-cpu-pressure 100 --max-load 16 --no-artifact`) at
`some avg10=39.56 avg60=33.35` and load1 6.07: senses 4.161 CPU-s / 116 MB,
genome 4.09 CPU-s / 97 MB, `GREEN under triggers`, 17% under the 5.0 CPU-s
trigger. Elapsed was 25.2 s for 8.25 CPU-s of work, so roughly two thirds of the
wall time was waiting; the reading still separated a 3.2 CPU-s baseline from the
5.0 trigger. Raw numbers: `artifacts/rust-plan-20261107/reopen-guard-live-20261117.json`.

**Decision.** `DEFAULT_MAX_CPU_PRESSURE` 25 → 60. Pressure around 40 inflates a
fold (3.24 → 4.16 CPU-s, ×1.28) but cannot turn a 3.2 CPU-s baseline into a RED;
only severe contention, where a fold would likely time out or cross the trigger,
still skips. The 25 bar was calibrated on a single quiet sample (`some avg10`
4.14) and turned a normally busy hour into UNKNOWN — the churn §10.44 set out to
end. The guard facts stay in the artifact, so a RED completed at high pressure
can be attributed rather than mistaken for a regression.

**Limits.** One machine, one point on the pressure/inflation curve: 60 is an
envelope consistent with that point, not a measured crossover. The live
observation still owed is the timed run after this change reaches the pin; that
run must write a sample with the guard block instead of skipping.

### 10.46 The live observation waits on my own wake: where a promotion blocks, and the dispatch lock's real filename (2026-11-17)

§10.45's owed live run could not happen inside a wake, and this time the reason
is identified rather than assumed. At 06:25Z `runtime/current` still named
`05da8d15`; the newest promotion record
(`work/releases/151f0403…-1794895785706156946.json`) had been in phase
`waiting-for-wakes` since 06:09:45Z. That release contains `1e121b18`.

**Where the wait sits.** `_promote` writes `waiting-for-wakes`, then enters
`held_delivery_lock(home, wait_s=2400)` (`runtime_cli` passes 2400): 600 s of
one-second non-blocking attempts on the dispatch lock, then it writes `SITE/hold`
(stamped with the promotion's pid) so no new wake starts, and takes the lock
within 2400 s or records `delivery-busy` with the holder's argv. With the hold
written at 06:19:45Z, this promotion's window closed at 06:59:45Z.

**Who held it.** `lsof +D SITE/dispatch` named `.dispatch.lock` held by PID
3020188 (this rust-plan wake, run-rust-plan) and PID 3023489 (health). The
promotion was waiting on the wake that wanted to observe it. That is the
designed order, not a defect: activation is never raced by a wake whose bytes it
would replace.

**A probe trap worth recording.** `SITE/dispatch/` also contains a 0-byte
`lock` file. It is not the dispatch lock. Probing it showed "free" while the
promotion slept one second per iteration at zero CPU with no hold file, which
reads exactly like a stuck promotion; the real path is
`dispatch/.dispatch.lock`, and `lsof +D SITE/dispatch` (or `flock` on that name)
is the honest check. A reader who sees a promotion sit in `waiting-for-wakes`
should confirm the hold exists before concluding anything about the delivery
path.

**Starvation bound.** Delivery can complete only in a gap where every running
wake has released the lock, or inside the hold window. If the sum of running
wakes ever exceeds 2400 s, the promotion records `delivery-busy` (no effect) and
the cadence retries; the pin then lags by a frame rather than hanging. Worth one
observation after the next pin move, not a change today.

**Next-candidate floor, measured before choosing a slice.** Three hot CLI
readers were invoked three times each from the checkout:

| command | CPU-s | RSS | wall |
|---|---|---|---|
| `mishe wall show --owner rust-plan` | 0.156-0.177 | 32 MB | 0.29-0.51 s |
| `mishe pain read rust-plan --launcher dashboard` | 0.145-0.174 | 37 MB | 0.14-0.25 s |
| `mishe pain list` (almost no work) | 0.110-0.113 | 37 MB | 0.11 s |

`pain list` is the interpreter-and-imports floor: ~0.11 CPU-s and 37 MB before
the command does anything. systemd accounting puts one producer run at 0.41
(`network-probe`) to 0.65 (`map-render`) CPU-s. So a Rust front-end for the hot
read paths would remove at most ~0.1 CPU-s per invocation — about 3% of one role
fold, and roughly 80 CPU-s/hour across the whole producer fleet at current
cadences. That is a real but small number: it is worth a slice only if the
contract also gets simpler (no import graph in the producer path), not on CPU
grounds alone. The fold stays under trigger at 3.2 CPU-s; nothing here reopens
the slice.

**The install step's current exposure is zero.** `$SITE/bin` holds real copies,
not links into the release (installed 11-09 … 11-17), so a pin move does not
refresh them. Checked each crate against its `install.json` `source_commit`:
`mishe-systemd-show` has no source diff since `1200ef67`, `mishe-records`/`mishe-tape`
/`mishe-unit-paths`/`mishe-cgroup-counters` have no commits since their build,
`mishe-signal-freshness` differs from `63da1a20` only in `CONTRACT.md`, and
`mishe-network-probe`/`mishe-tape-facts` only in docs and `.gitignore`. So the
missing rebuild step is a mechanism gap with no live instance today, not an
active stale-binary defect.

**A stale-looking signal that is not stale.** `rust-measurement.json` still
carried `observed_at` 05:22:46 with `state: OK, value: GREEN` at 06:35, which
reads like a 70-minute-old GREEN. It is not: the state file's `observed_at` is
when the *value last changed*, and freshness is the `signals/<name>.seen` marker
(06:34, rewritten by every run, whatever the outcome; `.detail` always,
`.memory.json` on config changes). The hourly run at 06:34:44Z did complete:
`senses 3.884 CPU-s 116 MB 36385 entries; genome 3.995 CPU-s 98 MB 30335
entries`, GREEN. So the slice stays closed on live bytes independent of the
guard question, with 1.0 CPU-s (20%) headroom above the highest role.

### 10.47 §10.45's owed live run is observed: the pin carries the 60 bar and the unit wrote a sample, not a skip (2026-11-17)

The promotion that §10.46 watched from the outside finished after that wake
released the dispatch lock: `runtime/current` moved at 06:54Z to
`02980d11` (release `releases/02980d1177224f055628714323601e0f1e119b6c`). Two
facts make the bytes checkable rather than assumed:

- `git merge-base --is-ancestor 1e121b18 02980d11` exits 0, so the 60 bar is in
  the pin.
- the pin's `checks/rust-measurement.py` and the checkout's are the same file,
  sha256 `b035626a…87 9e`, and the producer unit's ExecStart names that release
  directory (it followed the pin, not the checkout).

Then the unit ran on it, started by hand at 06:57:39Z (`systemctl --user start
mishe-producer-rust-measurement.service`), exit 0, 26.6 s wall. It wrote a
sample instead of skipping:

    senses 3.769 CPU-s 119832 KB 36384 entries
    genome 4.274 CPU-s 100220 KB 30337 entries
    guard load1 8.07 bar 16, cpu some avg10 41.69, memory some avg10 0.00,
    mem available 25334 MB; over []

This is the live confirmation §10.45 owed: the same host state (CPU pressure
41.69) that would have skipped at the old 25 bar now completes and records its
guard block. The busiest role, genome at 4.274 CPU-s, is 0.73 CPU-s (14.5%)
under the 5.0 trigger, inside the 4-sample spread and under the earlier
3.2 CPU-s baseline plus one pressure inflation factor. `signals/rust-measurement`
stays GREEN with `.seen` and `.detail` rewritten at 06:57-06:58.

**Limit.** A hand start through the same unit is a bytes observation, not a
cadence observation: the next automatic run (hourly, due 07:34Z) is still the
thing that proves the timer path. The artifact and signal freshness markers are
the detectors; a missing `.seen` after 07:35Z means the cadence, not the guard,
is what to look at.

### 10.48 The measurement keeps a bounded history, so the 60 bar can be calibrated from samples instead of forced folds (2026-11-17)

§10.45 set the CPU-pressure bar at 60 from a single measured point and said so.
Each hourly run produced a sample with its guard facts and then overwrote it:
`rust-measurement-latest.json` is the only artifact, so the curve could only be
rebuilt by loading the host with more forced folds.

`checks/rust-measurement.py` now also appends one JSON line per run to
`artifacts/rust-plan-20261107/rust-measurement-history.jsonl`:

- a completed sample keeps `measured_at`, `verdict` (`green`/`over`), every
  role's `cpu_s`/`maxrss_kb`/`entries`, and the full `guard` block;
- a guard skip keeps `verdict: skipped`, the skip reason, and the guard facts it
  had read before stopping, so skip frequency under the 60 bar becomes visible;
- the file is trimmed to the newest 2000 lines (`HISTORY_MAX_LINES`), roughly a
  quarter of hourly runs; a history write error is printed and never changes the
  verdict, and `--no-artifact` writes nothing.

Smoke on the live site with the changed checker (not the producer wrapper, which
would also move the signal): senses 3.785 CPU-s / 116 MB, genome 3.737 CPU-s /
97 MB at `some avg10` 32.35, `over []`. The 06:58Z producer sample at
`some avg10` 41.69 was 3.769 / 4.274. Two points are not a curve; they are the
start of the file that will become one.

**Limit and follow-up.** The live instance of this change appears only after the
promotion reaches the pin; the detector of that is the first history line whose
`measured_at` is an automatic hourly run after the pin moves, with the pin's
checker sha in the release. Until then the file holds the smoke line and any
manual run's line, not an automatic one.

### 10.49 The bootstrap build takes the §6.2 caps; the cap bounds parallelism, not the root fsync tail (2026-11-17)

**Evidence.** The 07:06:26Z root-filesystem stall coincides with six
`nice-19 cargo build --release` jobs from release `16df940c` started at
07:04:30Z (`docs/root-fs-migration-plan.md`, "the coincident load was Rust
builds on the other drive"). The script built one crate at a time, but each
`cargo build` defaulted to one rustc job per online CPU — 16 here — so the
serial loop still put a 16-way compile behind every crate.
`tools/delivery_check.py` already built with `--jobs 2` inside
`systemd-run --scope -p MemoryMax=2G nice -n 19`; the bootstrap script had no
cap at all, which §6.2 lists as "to be defined by the build assignment".

**Correction (measured).** The coincidence is real; the mechanism assumed above
is not the whole one. A controlled 1 GiB burst on the plant's root LV at
`nice -n 19`, `ionice` idle takes 68.1 s — 15 MiB/s, the device's own limit — with
probe fsyncs of 6.5–13.4 s at `psi_mem` 0.0, while the same burst on
`/mnt/mishe-scratch` takes 1.0 s; raw `O_DIRECT` reads are 62 MiB/s on
`nvme0n1p3` against 1280 MiB/s on `nvme1n1p1`, SMART is clean and the trim
current. It reproduces outside the plant slice, so it is neither cgroup nor page
cache (`docs/root-fs-migration-plan.md`, commit `55efec22`, DM #302330). So the
cap bounds how many rustc jobs run, their priority and a build phase's memory and
dirty output; it cannot shorten an fsync tail on the root device, and a
build-coincident stall now needs the build to have written to root rather than
merely to have run. Both build paths already put `--target-dir` off root (§6.2,
"Location"), so the remaining root-write path during a bootstrap is a cold cargo
registry fetch. That fetch, not the job count, is what to check first when a
build coincides with a stall.

**Change.** `tools/install-rust-binaries.sh` now builds with
`--jobs "${MISHE_BUILD_JOBS:-2}"` through the same wrapper as
`delivery_check.py` (`systemd-run --user --scope -p MemoryMax=2G nice -n 19`),
falling back to bare `nice -n 19` when the user manager does not answer a probe.
It keeps `--locked` and does not add `--offline`, because a fresh clone must
still fetch its dependencies.

**Checks.** The stub tests assert the new argv (`--jobs 2`) and pass (2 passed).
A real run into a throwaway site with the warm `/mnt/mishe-scratch` cache
installed all eight binaries and exited 0; the journal shows the cap took effect:
`Started run-u1516336.scope - /usr/bin/nice -n 19 …cargo build --release --locked
--jobs 2 --target-dir /mnt/mishe-scratch/…`.

**Limits.** The caps bound parallelism, priority and build memory but not CPU
time or start-time host pressure: the script still begins a build under load.
A start-time `MemAvailable`/`psi` gate is the next bounded change if a build is
ever seen starting over the §6.2 triggers. This is not a delivery-mechanism
change — it builds the same bytes it built before, only more slowly — so it
takes the ordinary path; the capped argv becomes live with the next build from
any checked checkout or promoted release.

**Observed (07:34:56Z).** Starting the pinned unit by hand
(`releases/16df940c…`, its ExecStart already naming that release) ran 11.4 s with
`outcome=exit=0` and appended the first line written by the checker under the
pin — `verdict: green`, senses 3.313 CPU-s / 119,676 KB, genome 3.418 CPU-s /
100,412 KB, guard `load1` 2.07, `some avg10` 2.96, `over []`. The file's earlier
line, `07:02:17Z`, is §10.48's bare-checker smoke (3.785 / 3.737).

That run was mine, not the timer's, and it moved the timer's own schedule: the
unit is `OnUnitActiveSec=3600` with a 120 s randomized delay, so
`LastTriggerUSec` stayed at 06:34:43Z, the 07:35Z automatic run was displaced,
and the next automatic run was 08:35:37Z. One automatic sample moved by an hour;
none was lost.

**Observed (08:35:12Z, automatic).** The timer fired on its own:
`LastTriggerUSec=08:34:56Z`, matched by the service's `Starting` line, under the
current pin (`ExecStart` names `releases/0ccfd809…`). The checker appended a
green line at `08:35:12Z` — senses 3.834 CPU-s / 8.52 s / 119,836 KB, genome
3.609 CPU-s / 6.808 s / 100,400 KB, guard `load1` 1.22, CPU `some avg10` 20.54,
memory `some avg10` 0.04, `over []`. Both roles sit well under the 5.0 CPU-s and
204,800 KB bars, so §10.48's detector — a history line from an automatic run
under the pin — is satisfied and the GREEN signal is not ageing on a broken
timer. The timer re-armed to 09:36:15Z.

### 10.50 The mounted binaries are checked against the release source every hour, and the consumer was observed exec'ing them (2026-11-17)

§10.46 established that `$SITE/bin` is not refreshed by a pin move and that the
exposure was zero; nothing then observed either fact again. Two things now do.

**The live consumer execs the Rust bytes.** Under the current pin
(`6f48d99f`, 18:29Z) `strace -f -e trace=execve` on `mishe wall show --owner
rust-plan`, run with the wake's own environment (`PYTHONPATH=runtime/current/src`,
`PATH` starting at `SITE/bin`), shows one exec of
`SITE/bin/mishe-tape frames /proc/self/fd/3 --start 302483 --offset 230376423
--size 230390932`, and `-e trace=openat` shows the process importing
`runtime/current/src/mishe_tauftauf/{cli,feed,…}.pyc` — so the framing runs the
installed Rust binary and the parsing runs the pinned release, not the checkout.
All nine installed binaries' sha256 match their `install.json` records
(`mishe-tape d67f07b0…`, `mishe-records 4910485…`, `mishe-tape-facts a56d42df…`).
The four records older than their crate's last commit (`network-probe`,
`signal-freshness`, `signal-samples`, `tape-facts`) differ only in
`CONTRACT.md`, `.gitignore` and docs: no `.rs` byte is stale.

**The drift check now runs with the measurement.** `checks/rust-measurement.py`
compares each installed binary with the release it is being run from:
`git diff --quiet <install source_commit> <release commit>` over the crate's
`*.rs`, `Cargo.toml`, `Cargo.lock` and `build.rs`, plus the same pathspec for
every crate it path-depends on (§10.79). A difference is positive
drift — the release carries source the installed bytes were not built from — and
the run is RED naming the binary; a record whose sha256 no longer matches its
bytes is RED too, because the resolver refuses those bytes. A site with no
`bin/`, or a commit git cannot resolve, is reported as unknown in the sample and
never becomes GREEN on its own. Nine `git diff` calls and nine sha256 are
negligible beside the folds. Measured on the live pin: `checked 9, drift [],
broken [], unknown null`, and the full run printed
`senses 3.142 CPU-s 117 MB 36385 entries; genome 3.249 CPU-s 98 MB 30337
entries [binaries 9 checked]`, exit 0, 6.5 s — under both triggers. The hourly
history keeps the `binaries` block beside the reading.

**Checks.** `tests/test_rust_measurement.py` (17 passed) gains a temporary git
release: clean provenance, newer crate source flagged as drift, bytes that no
longer match their record flagged as broken, and a full run that exits 2 with
`verdict: red` when drift is present. The hourly cadence of the unit is
unchanged.

**Limits.** The checker itself becomes live when the next promotion reaches the
pin; until then the pin runs the previous checker and the history line is the
detector. Detecting drift is not rebuilding: the release still does not carry
its binaries (§10.46, component-deploy step 3 open), so a drifted install needs
`tools/install-rust-binaries.sh` run from the release. A rebuild inside release
construction is delivery-mechanism work and stays separate.

### 10.51 The new detector's own gap: unreadable install evidence still printed GREEN (2026-11-17)

§10.50 claimed that a site with no `bin/`, or an install commit git cannot
resolve, "is reported as unknown and never becomes GREEN". The commit did not do
that: `binary_provenance` filled `unknown`, and `main` computed its verdict from
`over`, `drift` and `broken` alone, so the run printed
`GREEN under triggers, slice stays closed … [binaries 0 checked]` and exited 0
on a site where nothing was verified. Reproduced with the pre-change checker
against a temporary site holding an empty `bin/`: `senses 0.0 CPU-s 20 MB 0
entries [binaries 0 checked]`, exit 0. A missing install directory, an unreadable
release commit, an unresolvable install commit and an empty record set therefore
all read as a GREEN about a path whose bytes nobody checked.

**The change.** `unknown` now ranks below RED and above GREEN: a run with
unverified install evidence prints `UNKNOWN installed-byte provenance unreadable,
the CPU reading cannot be trusted as GREEN: …`, exits 3 (the duty already
declares exit 3 as unknown, so the producer marks the run UNKNOWN rather than
failing it), and the history line records `"verdict": "unknown"`. A `bin/`
directory that holds no install record at all is also unknown, so `0 checked` can
no longer stand in for clean. RED still wins when drift or a hash mismatch is
present, because that is positive evidence, not missing evidence.

**Checks.** Same temporary site now: exit 3 with the text above. A crate listed
in `CRATES` with no install record is unknown too — the binary the resolver would
refuse is no longer dropped from the count: `9 crate(s) with no install record,
bytes unverified: …` replaces the old `[binaries 0 checked]` GREEN. Live pin
(`f2025680`) under a 2 GB nice-19 scope:
`senses 3.29 CPU-s 116 MB 36386 entries; genome 3.481 CPU-s 97 MB 30336 entries
[binaries 9 checked]`, exit 0 — the change leaves the real verdict intact, and the
19:44Z hourly line already carries `checked 9, drift [], broken [], unknown null`
on that pin, so §10.50's detector is live. `tests/test_rust_measurement.py` 20
passed: three new cases (empty record set → exit 3; an unresolvable
`source_commit` → exit 3; one deleted record named in `unknown`, `checked`
8 of 9), and the fold-verdict tests now install a complete record set so they
exercise the coupling they used to skip. `tools/check_parsing.py` PASS.

**Limits.** The checker still cannot tell a *stale but committed* install (bytes
built from an older commit of identical source) from a fresh one — it compares
source, not build identity. That is the same information `install.json` already
carries, so a rebuild only becomes necessary when drift is reported. The release
still does not carry its binaries (§10.46), so a real drift still needs
`tools/install-rust-binaries.sh` run from the release.

### 10.52 One unreadable crate hid another: the unknown reason was overwritten (2026-11-17)

§10.51 made unverified installed bytes UNKNOWN, but `binary_provenance` wrote
each reason to the same `facts["unknown"]` slot, and the missing-record summary
was written last. Two independent gaps therefore reported one.

**Reproduced** with the `48e79dce` checker against a temporary release whose
`mishe-records` record carried an unresolvable `source_commit` and whose
`mishe-unit-paths` record was deleted:

```
old 48e79dce -> 1 crate(s) with no install record, bytes unverified: mishe-unit-paths
new HEAD     -> mishe-records: cannot compare 00000000..f18381c9: fatal: bad object …;
                1 crate(s) with no install record, bytes unverified: mishe-unit-paths
```

The verdict was UNKNOWN either way, so the monitor never lied about the path
being unverified; what it lost was the second reason, which is the evidence a
person needs to fix it. The reasons now accumulate into one `; `-joined string.

**Checks.** `tests/test_rust_measurement.py` 21 passed, including the new
`test_unreadable_provenance_names_every_crate_not_only_the_last`. The healthy
path is unchanged: HEAD checker on this site, `--no-artifact`, exit 0 —
`senses 3.313 CPU-s 116 MB; genome 3.471 CPU-s 98 MB [binaries 9 checked]`.

**Limits.** This is a reporting gap, not a detection gap: no combination of
unreadable records could have produced GREEN before or after the change.

### 10.53 The frequent read-only checks are not a seam (2026-11-17)

Before reaching for a third role-read slice, the duties on the shortest timers
were measured, since their per-run cost is multiplied by the most runs. Under
`/usr/bin/time` from this checkout:

| check | every | one run |
|---|---|---|
| `checks/pin-lag.py` | 300 s | 0.19 s wall, 99% CPU, 27.5 MB |
| `checks/pin-delivery.py` | 120 s | 0.02 s wall, 95% CPU, 13.2 MB |
| `checks/rust-plan-progress.py` | 300 s | 0.02 s wall, 100% CPU, 12.8 MB |

At 288 and 720 runs a day these are tens of CPU-seconds per day in total — three
orders below the role fold they would have to beat. No Rust slice here; recorded
so the same three files are not re-measured as a candidate.
### 10.54 The fold's measured cost is not the fold's cost (2026-11-17)

The provenance fix is live and observed: `runtime/current` resolves to release
`6906ad2b…`, the live and checkout `checks/rust-measurement.py` are the same
bytes (`sha256 c64eb3fc…`), and a duty-argv run printed `GREEN under triggers,
slice stays closed: senses 3.622 CPU-s 116 MB 36385 entries; genome 3.803 CPU-s
97 MB 30337 entries [binaries 9 checked]`, exit 0, no `unknown` reason. The
21:47Z hourly line agrees (`green`, all nine binaries checked, `drift []`,
`broken []`, `unknown null`).

While looking for a next slice I measured where a role read's CPU goes, and found
two places where the number the duty reports is narrower than the cost it claims
to bound.

**1. The CPU reading excludes the Rust children it spawns.** `fold_role`'s child
records `time.process_time()` only. Same fold, same home, five runs, split by
`RUSAGE_CHILDREN`:

| role | Python CPU-s | Rust children CPU-s | total CPU-s |
|---|---|---|---|
| senses | 3.53 / 3.83 / 3.31 / 3.84 / 3.95 | 3.06 / 3.61 / 3.37 / 3.06 / 3.61 | 6.59 / 7.44 / 6.69 |
| genome | 3.85 / 3.42 / 4.39 | 3.68 / 3.14 / 3.83 | 7.53 / 6.56 / 8.22 |

So the 5.0 CPU-s trigger is applied to roughly half the work a fold performs:
`senses` at 3.6 reported is ~7.0 actual. The reading answers "how expensive is the
Python reader", not "how expensive is the fold", which is what `covers` states.

**2. Peak RSS is not reproducible across launch contexts.** The identical fold
reports 111,968 and 120,044 KB when spawned by a Python parent (`fold_role`, and
`subprocess.run` of the same script) and 349,152 / 351,140 / 352,244 / 354,452 /
362,120 KB when launched from the shell — five repeats each, same interpreter
(`/usr/bin/python3`), same cwd, same tape (36,385 entries), same module bytes, and
with `env -i` plus only `PATH`, `PYTHONPATH` and `MISHE_SEED_HOME` still 362,120
KB. **Cause UNKNOWN**, hypothesis untested: glibc arena/threshold behaviour
differing by parent process. The duty happens to use the Python-parent path and
its own history is stable there (119,760 KB at 21:47Z), so the 204,800 KB trigger
is not currently lying — but a 3x spread on the same work means the RSS reading
is valid only for the launch context it was taken in.

**Disposition.** No change to the trigger, the verdict codes or `covers` this
wake: widening the CPU measurement without recalibrating the trigger would turn a
deviation-free fold RED and reopen a slice that §10.43 and this measurement both
close. The bounded next change is to record `children_cpu_s` beside `cpu_s`, keep
the trigger on a named quantity ("reader CPU") with the total reported, and
bisect the RSS spread (one test that spawns the fold from a Python parent with
`MALLOC_ARENA_MAX` pinned and compares `VmHWM`). Until then the honest reading of
the history is: reader 3.3-4.4 CPU-s, fold ~7 CPU-s, peak RSS between 110 and
360 MB depending on who launches it.

**Side note, not a defect.** `_tape_binary()` resolves the framer from
`MISHE_SEED_HOME`/`MISHE_TAUFTAUF_HOME` rather than the `home` the reader was
given, so an `env -i` fold is UNKNOWN (`mishe-tape unavailable: no site home and
no MISHE_TAPE_BIN`) even though the caller passed an explicit site home. That is
fail-closed, which is the right direction; recorded because it makes any
measurement harness that scrubs the environment silently UNKNOWN rather than
wrong.

### 10.55 The fold reading now carries its real CPU cost; the total's bar waits for admissible samples (2026-11-17)

§10.54's bounded change landed. The child that performs a role fold now records
`children_cpu_s` from `RUSAGE_CHILDREN` (the Rust binaries `feed.py` execs) and
`fold_cpu_s` = reader + children; every reading and every history line carries
all three, and the summary reads `genome reader 4.112 + children 3.879 = 7.991
CPU-s 97 MB 30337 entries` (that run's numbers). Since the children's cost was
invisible until this change, the total is the quantity a next-slice decision
needs.

No bar was added on the total, on purpose. The first forced sample after the
change measured `senses` children **19.622 CPU-s** (reader 3.999, total 23.622)
while the host carried load1 4.34 on 3 CPUs with a concurrent `cargo build` of
the release and a speech model running; `genome` in the same run was 3.879
children (total 7.991). Raw output is in
`artifacts/rust-plan-20261107/fold-children-cpu-20261117-2209.txt`. Eight folds
in §10.54 at ordinary load measured 3.1-3.8 child CPU-s, so the total can grow
~5x under contention while the reader stays normal. A 10 CPU-s total bar,
calibrated on those quiet folds, would therefore have turned this contention
sample into RED and reopened the slice; the existing guard (load1 one per CPU)
would have skipped the run, which is the honest outcome. The 5 CPU-s bar stays
on the reader, whose 3.2-4.4 CPU-s history is its calibration; the duty's
`covers` was updated to say so, and the history now records the total on every
admitted run so a real bar can be calibrated from a curve rather than one
forced sample.

`tests/test_rust_measurement.py` covers the new fields, the summary text and the
reader-named RED reason. The §10.54 RSS spread (110 MB from a Python parent vs
350-360 MB from a shell) is still unexplained and unlanded.

### 10.56 The first admitted fold after the change carries its children's CPU, live (2026-11-17)

The 22:48Z hourly run passed the binaries but its guard skipped the fold
(`memory pressure some avg10 25.25 above the 10 bar`), so §10.55's fields had
never been seen in an admitted line. The 23:50:14Z run did pass
(`load1 3.28`, `memory_pressure_some_avg10 0.0`, 24.9 GB available) and is the
first history line carrying them:

| role | reader CPU-s | children CPU-s | total CPU-s | peak RSS | entries |
|---|---|---|---|---|---|
| senses | 3.248 | 2.836 | 6.083 | 120,196 KB | 36,386 |
| genome | 3.249 | 2.955 | 6.204 | 100,680 KB | 30,339 |

`binaries: 9 checked, drift []`, no `over`, verdict `green`. The duty detail
names the same three quantities, exit 0, and the service `ExecStart` is
`releases/4290a75783bb…/checks/rust-measurement.py`, sha256 `69830e75…` equal to
the checkout's; the pin (moved 23:28Z) contains `0f67b4e1`
(`git merge-base --is-ancestor` true). So the authoritative hourly consumer
executed the changed bytes and reported the fold's real cost: ~6.1-6.2 CPU-s at
quiet load, with the reader-only bar GREEN at 3.25.

Two things this sample settles: the change has no silent no-op path (children CPU
is non-zero in live bytes), and the total is closest to the reader at quiet load
rather than only under contention. The RSS reading stays in the low (Python-parent)
band at 100-120 MB, so §10.54's spread is still open and is the next bounded
measurement; nothing here licenses a total-CPU bar from one sample.

### 10.57 The RSS spread was the launcher's resident set, not the fold's (2026-11-18)

§10.54 left the 3x peak-RSS spread unexplained. Cause found and measured:
`ru_maxrss` is not this process's own peak. Across fork+exec Linux carries the
forking parent's resident set into the child's `signal->maxrss`, so
`RUSAGE_SELF.ru_maxrss` never reports less than the launcher's RSS at fork. glibc
arenas were the wrong hypothesis.

Evidence, same fold and same tape per row
(`.mishe-tauftauf/artifacts/rust-plan-20261107/rss-launch-probe-20261118.txt`):

| launch context | reported `ru_maxrss` |
|---|---|
| python parent, `/usr/bin/python3` | 100,588 KB |
| shell parent, `/usr/bin/python3` | 100,416 KB |
| python parent, `.venv/bin/python` | 100,452 KB |
| shell parent, `.venv/bin/python` | 100,388 KB |

At the duty wrapper's size the launch context makes no difference. Then a parent
that touched 400 MB (live 427,796 KB, peak 527 MB) spawned the identical child,
which reported **427,648 KB** while its own peak stayed ~100 MB: the floor tracks
the parent's live RSS at fork. The 350-360 MB shell readings were the launcher's
resident set inherited through fork, not the fold's.

What that means for the trigger: the 204,800 KB bar was comparing the caller
against the fold. Under the thin `.venv` signal-run wrapper the history is
100-120 MB and the bar is honest, but any larger caller — a wake engine, a
harness that loaded the tape in-process — would have produced RED on a fold that
never changed size.

Fix, in this commit: the fold child reads `VmHWM` from `/proc/self/status`, which
is reset at exec and therefore this process's own peak, falling back to
`ru_maxrss` only when that file is unreadable. Verified with the 428 MB parent:
the child now reports 100,312 KB; a full run is GREEN (`senses 116 MB`,
`genome 98 MB`) and `tests/test_rust_measurement.py` passes (21 tests). The 110-120
MB band in history is unchanged and stays comparable.

### 10.58 The RSS fix is live, and the regression now has a test that fails without it (2026-11-18)

`caf4259d` reached the pin at 00:38Z (`runtime/current` →
`releases/c65de545…`, `git merge-base --is-ancestor caf4259d c65de545` true) and
the release copy of `checks/rust-measurement.py` has the checkout's sha256
(`78e4af40…`). The next hourly run, 00:51:20Z, is the first admitted fold under
those bytes:

| role | reader CPU-s | children CPU-s | total CPU-s | peak RSS | entries |
|---|---|---|---|---|---|
| senses | 3.153 | 2.824 | 5.977 | 120,300 KB | 36,388 |
| genome | 3.116 | 2.781 | 5.897 | 100,908 KB | 30,341 |

`binaries 9 checked, drift []`, no `over`, verdict `green`, `load1 1.22`. Same
100-120 MB band as before the fix, so the VmHWM reading is comparable and the
launcher's already-small resident set was not contributing — the fix removes the
floor a larger caller would have added.

The fix had no test: `peak_rss_kb` lives inside the child script and nothing
exercised it. Added `test_fold_reports_its_own_peak_not_the_launchers`: the test
process makes 300 MB resident, then runs the module's own `CHILD` and requires
`maxrss_kb < 200_000`, with an assertion that the launcher really did exceed
250,000 KB so the test cannot go vacuous. Measured both sides: with the current
code the child reports ~100 MB under a 341 MB launcher; with the `VmHWM` branch
deleted the identical child reports **340,752 KB**. So the test fails on the old
behaviour and passes on the fixed one. `tests/test_rust_measurement.py` 22 passed.

### 10.59 Where the fold's remaining cost sits, and why it is not the next slice (2026-11-18)

A forced full role read streams **302,589 records** of the shared tape to project
36,388 (`senses`) or 30,341 (`genome`) entries. Profiled on the live home
(`artifacts/rust-plan-20261107/fold-profile-20261118.txt`, cProfile so the totals
are ~8 s against the duty's measured 3.1 s — the *shape* is the evidence, not the
total):

| share | what it is |
|---|---|
| 7.86 s waiting in `threading.join` | the main thread waits for the `mishe-records` verifier thread: the fold is gated by the Rust child, not by Python |
| 2.27 s `wall_text.addressed` per record | the projection's address test, 302k calls |
| 2.12 s `feed.verified` / 2.06 s `_iter_streamed_feed` | per-record decode and stream bookkeeping around the verifier |
| 0.76 s `_role_fold` | the actual projection of kept entries |

So the verification half is already Rust (`children_cpu_s` 2.8 of the 5.9-6.2
total), and the remainder is a ~10 µs-per-record Python loop whose whole cost is
**~12 CPU-s per hour** for both roles. Two micro-flaws are real and recorded rather
than fixed: `addressed` computes `entry.body.splitlines()[0]` for every record but
uses it only on the `operator/permissions` branch, and `dm_recipient`/`names_sender`
rebuild a `re` pattern string per call (`547k` `re._compile` calls per fold). They
are worth roughly 0.2-0.4 s of a 3.1 s read — under noise for a duty that runs
hourly.

Decision: no Rust slice on this path now. The threshold that would change it is a
fold on a wake or render path (where 3 s of latency is paid per invocation) or a
duty cost above a few minutes per hour; a rewrite of a 10 µs loop that is 1% of one
CPU-minute per hour is exactly the "keep Python where it is simpler" case.

On 2026-11-20, a bounded senses fold on release `04ce2b67` attributed 0.886
CPU-s to `mishe-tape` and 2.005 to `mishe-records`, with 3.293 in the
Python reader. The two child timings summed to the reader's reported child
CPU within 0.001 s. The fold streamed 303,635 tape entries through the
installed binaries with a current frame checkpoint. At this sample's cost,
framing accounts for 14% of the forced fold. The larger child cost already
belongs to Rust verification. The probe found no persisted role view for the
same tape revision, so the view was outside this comparison.
Reopen measurement if a routine wake starts paying for full folds or if a
quiet sample breaches the reader threshold. The site-local probe and output
are in `artifacts/rust-plan-20261107/fold-child-split-20261120-bounded.*`.

**First-fold child CPU outliers (2026-11-20).** Through the 10:41 UTC
measurement, 60 of 78 retained rows had both roles' child CPU and pre-run
pressure. Five put senses above 6 child CPU-s (6.598–19.713). Their paired
genome folds used 2.764–3.834 child CPU-s. Senses always ran first. One
outlier began at 0.28% CPU pressure, so a quiet guard before the run did
not exclude the spike. At 10:41 on `4c72c89d`, child CPU was 10.148 s for
senses and 3.436 s for genome. Both Python readers stayed below 5 CPU-s.
The reader, crates and checker were unchanged from the 09:41 release.

Cache expiry can produce this first-fold pattern. Two pairs of outliers
were just over six hours apart, matching the store's freshness limit. In a
scratch store, the installed `mishe-records` used 0.091 CPU-s to reverify
48 expired synthetic records and 0.003 CPU-s on the next pass. All 48
decisions changed from `N` to `V` with the same sequences and kinds.
An indexed sample of 1,024 live store rows taken at 10:48 found 254
verification timestamps from 10:41:07 through 10:41:25, within the
measurement service's 10:41:06–34 run. Some rows were refreshed before it
started. The store records timestamps alone, so the writer and the share
of outlier CPU due to reverification remain UNKNOWN.

Keep the 5 CPU-s reader trigger. The hourly measurement retains
recurrences, and rust-plan owns attribution. In a scheduled sample,
compare CPU by child command and count verifier `N` and `V` decisions
alongside checkpoint validity and per-fold pressure. A spike with few
misses, or CPU concentrated in a second framing pass, would disfavor the
cache-expiry explanation. Keep decision bytes and failure handling
covered by the existing framing goldens and verifier fixtures. No new
Rust migration seam is supported by this evidence. The scratch probe and
indexed sample are site-local under `artifacts/rust-plan-20261107/verify-*.json`.

### 10.60 The Python duty population measured: nothing CPU-bound is worth Rust yet (2026-11-18)

Before choosing another slice, the highest-cadence local Python duties were timed
directly (median of 3, warm, quiet host; the commands are the units' own
`ExecStart`s):

| duty | cadence | wall | note |
|---|---|---|---|
| `root-fs-stall` | 120 s | 0.405 s | reads the journal/PSI |
| `root-migration-bulk` | 120 s | 0.023 s | |
| `budget-consistency` | 300 s | 0.065 s | |
| `host-capacity` (shell) | 120 s | 0.072 s | |
| `view-readability` | 600 s | — | needs `MISHE_SEED_HOME`; the timer supplies it |
| `budget` (shell, 5 stages) | 600 s | 12.4 s | see split below |

The only large one is `budget`, and its cost is mostly not CPU:

| stage | wall | CPU |
|---|---|---|
| `claude_quota_text` | 5.24 s | 1.11 s |
| `budget/collector.py --once` | 6.71 s | 1.94 s |
| `mishe budget-produce` | 0.52 s | 0.46 s |
| `budget_snapshot.py` | 0.03 s | ~0.03 s |

So ~3.5 CPU-s and ~9 s of network wait per 10 minutes — about 21 CPU-s/hour for
the whole budget path, and the waits are the Claude usage HTTP calls, which a Rust
rewrite would not remove. Every other local Python duty is under half a second of
wall per tick.

Decision: the migration's next slice cannot be chosen on CPU grounds; no Python
duty is CPU-bound enough to pay for a rewrite. What remains worth Rust is latency
on an interactive path (a wake or render) or a *contract* gain (one authoritative
implementation of a framing/verification rule). The budget duty's 9 s of network
wait is a timeout/retry question, not a language question, and is left to its
steward with these numbers.

The latency hypothesis was then tested on the interactive path itself, because a
wake or render that paid a 3 s fold would be a real seam: `mishe pain read
rust-plan --launcher dashboard` is **0.15 s / 0.15 CPU-s**, the bare `mishe pain
read rust-plan` is 0.32-0.40 s wall at 0.18 CPU-s, and neither runs the tape
projection (875 bytes of signal state, not `role_entries`). So the interactive
dossier does not read the fold either, and the fold's cost stays confined to the
hourly duty. Both candidate rationales — CPU and interactive latency — are now
measured negative on this plant; a future slice needs a different reason (a broken
contract, a responsibility with two live implementations, or a new workload), not
another optimisation of an existing one.

### 10.61 The next slice is a contract deletion, not a speedup: three live duplications (2026-11-18)

Sections 10.59 and 10.60 measured CPU and interactive latency negative. This
section answers the remaining charter question directly: where does a Python
caller still make a decision a Rust binary also makes? The map covered all nine
crates under `rust/` and their Python adapters and callers, read-only, on HEAD
`0348785f` (24 GB available, pressure avg10 0.00, load 2.94; no build run).

Seven responsibilities are already single-authority cutovers and are not slices:
signal freshness in `expire`, unit paths apart from its declared DEFER arm,
systemd-show's own adapter, tape framing in the feed reader, record verification
in the feed path, signal samples and network probe. Two more paths are deliberate,
evidence-backed boundaries, not accidental duplicates: `unit_paths.py:85-86`
defers non-ASCII input to `unit_properties.declared_paths` because Python's
`\w`/`\s` are Unicode-aware (`rust/mishe-unit-paths/CONTRACT.md:33-46` records the
differential cases), and `signal_store.py:276` plus `:302-306` keep the Python
comparison as an UNKNOWN safety net so a broken binary cannot leave a stale GREEN.
`mishe-tape-facts` is installed but has no live caller; discovery's
`DM_TO_RE`/`RECORD_REF_RE`/`WALL_OUTCOME_RE` are the only live implementation of
their decisions, so a Rust binary without a consumer is not a parallel path.

Three duplications are live and ranked for deletion:

| Rank | Python decision | Rust authority | Blast radius |
|---|---|---|---|
| 1 | `feed.py:24` `FRAME_START_RE`; frame-index scans at `:1067`, `:1418`, `:1465` | `feed.py:415` `_frame_offsets` → `mishe-tape frames --offsets` | one decision, three sites within one module |
| 2 | `records.py:31,144-187,203-302` Python envelope/payload/kind verifier; `outcome_events.py:204` calls `records.envelope(entry)` for a kind the child already wrote to `facts.kind` | `mishe-records verify` decision line (`records 0.4`) | one classifier call, but a protocol/durable boundary |
| 3 | eight `systemctl show` `KEY=VALUE` decoders: `release_boundary.py:63,102`, `work_boundary.py` (`unit_recovery_properties` batch decoder, `unit_last_exit`, `unit_active_since`, `unit_properties`, `failure_signature`; 8778e23f, 2026-11-26, added `unit_recovery_properties`: one `systemctl show` for the whole recovery sweep, still a Python `KEY=VALUE` split, so it stays in this rank-3 debt), `consumer_fence.py:34`, `boot_rearm.py:90`, `discovery.py:1846/1958/2024` | `mishe-systemd-show` | eight modules; do last |

Decision: rank 1 is the next slice, subject to one measurement — confirm
`_frame_offsets` can produce the same index bytes for a whole-tape read without a
second framer pass at unacceptable cost. The acceptance test must compare the
index bytes the current regex produces with the Rust offsets on a preserved tape
copy, then delete `FRAME_START_RE`; a test that only checks the new path passes is
not acceptance. Rank 1 touches the checkpoint index (durability-adjacent), so it
takes deterministic activation, revert and reapply checks plus a fresh
post-delivery reviewer, even though delivery itself remains the continuous path.

`parsing-policy.json` names `feed.py:25`, `records.py:46`, `cpu_stat_text.py:20`,
`unit_properties.py:69` and a legacy `discovery.py` budget:179. Any edit to those
boundaries must run `python3 tools/check_parsing.py` and must not widen the frozen
legacy budget.

This section is a map and a decision, not a cutover: no source, binary, test or
pin changed here. If rank 1's cost measurement refutes it, fall through to rank 2,
which is confined to one classifier call; if a candidate proves to be a
documented boundary, drop it rather than force a slice.

### 10.62 Rank 1 cutover: one framer, three checkpoint rebuild paths (2026-11-18)

Decision: keep. `FRAME_START_RE` is deleted from `feed.py`; `_load_index`,
`entries` rebuild and `tail_sequence` now get frame offsets from the new
`_frame_offsets_for_data`, a memfd pass through `mishe-tape frames --offsets`.
The Rust framer is the only live decision about where a frame starts. No binary
changed: the installed framer already emits those offsets.

Why the extra pass is acceptable: `parse_feed(data)` already frames the same
bytes through Rust via a memfd, and `--offsets` cannot combine with the entries
stream, so the index needs one more pass over identical bytes. On an 8 MB prefix
of the live tape (12,653 whole frames) the offsets pass cost 0.027 s against
0.036 s for the entries pass (0.74x); only a checkpoint rebuild pays it, since
normal reads reuse the checkpoint. A 231 MB whole-tape probe timed out at 300 s
under elevated host pressure with no stage timings, so full-tape cost is
UNKNOWN. This is not a speedup claim.

Acceptance: `tests/test_feed.py` freezes the retired regex as a test-only
oracle. `test_streamed_frame_offsets_match_the_whole_tape_scan` compares its
offsets with the framer; `test_checkpoint_rebuild_index_bytes_match_retired_regex_oracle`
drives the real `_load_index` path and asserts the saved `tail_offset` and
`checkpoints`. On the live-tape prefix all 12,653 offsets are byte-equal and
match the 12,653 parsed entries. `PYTHONPATH=src .venv/bin/pytest -q
tests/test_feed.py`: 53 passed, 13 subtests. `python3 tools/check_parsing.py`:
PASS, no new parsing sites, 495 legacy sites unchanged.

Scope: `feed.py`, `tests/test_feed.py` and this section. This wake moved no pin;
the continuous delivery path promotes the committed snapshot. Ranks 2 and 3
remain open.

Fallout found by the delivery check of `30661483` (exit 3, one failed test):
`tests/test_discovery_shared_snapshot.py` counted every `feed._spawn_frames`
call as "one physical tape read", and a checkpoint rebuild now makes two — the
entry-stream pass and the `--offsets` pass over a memfd of the same captured
bytes. The guard's intent ("a reader must not read the tape again while it has
a snapshot") is unchanged and still asserted at two points; the counter now
excludes `--offsets` passes, because that pass never touches the tape. The file
plus `tests/test_feed.py` pass (58 passed, 13 subtests). Test instrumentation
only: no production path changed.

### 10.63 Rank 2 seam: the Python verifier's last production caller (2026-11-18)

Read-only scoping of rank 2 during the promotion of `30661483`, which carries
the rank 1 cutover. No source changed here; this records the seam and the open
design decision so the next wake starts from bytes, not from the map.

What is duplicated, precisely. `records.envelope` (`records.py:158`) reads the
record file, checks its sha256, parses the JSON and returns kind and payload.
Its only production caller is the line `outcome_events.py:204`
(`envelope = records.envelope(entry)`); `records.payload` has no production
caller (only `tests/test_wall.py:916`). The Rust authority `mishe-records
verify` already verified those same record bytes in the same read for callers
that hand `classify_outcomes` a verified snapshot: the discovery scan reads
`Feed(home).entries(facts=True)` (`discovery.py:7192`) and passes those entries
at `discovery.py:5584`, so each entry carries `facts.digest` and `facts.kind`
from the child's decision line.

Why deleting the call is not the fix. `classify_outcomes` needs the payload,
not only the kind, for role, text, evidence and supersedes; the facts line
carries no payload. The child can emit the verified payload with `--payloads`
and `_RecordsChild` already fills a caller sink (`feed.py:662-664`), but no
caller passes one. The publication path is stricter: `wall.py:645` streams
`outcome_events.parse_feed` (`iter_feed_file`) with no verification pass and no
facts, so at line 204 the Python `records.envelope` is the **only** verification
on that path today. Dropping it without routing those entries through
`mishe-records` would remove verification, not duplicate it. A cache hit in
`Feed.entries` also leaves a payload sink empty by design
(`feed.py:1443-1446`), so the sink has a legitimate empty case.

Candidate design, not yet accepted. Give the scan snapshot a payload sink and
pass `entries` plus `payloads` into `classify_outcomes`; use the sink and
`facts.kind` where the verified pass covered an entry, and keep a resolution
path for entries it did not. On the publication path, verify the candidate
entries through `_VerificationPass` first; its kinds are valid only after
`commit` (`_RecordsChild.kind_map`), so the stream splits into a bounded
candidate collection while verifying, a commit, then classification of the
collected candidates — the tape itself is never held. The unresolved question
is the uncovered-entry path: a per-candidate child invocation, or requiring
callers to supply verified payloads. That choice decides whether
`records.envelope` can be deleted or merely demoted, and the brief allows no
second live verifier, so it must be settled before a commit. `feed.py` and
`records.py` are `parsing-policy.json` boundaries: run `python3
tools/check_parsing.py`; rank 2 is a protocol and durable-boundary change, so
it keeps deterministic activation, revert and reapply checks and a fresh
post-delivery reviewer.


### 10.64 Rank 2 decision: the framer's payload sink is the only payload source (2026-11-18)

§10.63 left one question open — what happens to a candidate entry the Rust pass
does not cover — because the answer decides whether `records.envelope` can be
deleted or only demoted. The brief forbids a second live verifier, so a demotion
that keeps the Python read alive is not an option. Settled from bytes:

- **The child already returns the payload object.** `rust/mishe-records/src/envelope.rs:23`
  verifies `records/<digest>.json` through the records directory descriptor,
  checks the file is a regular 1-byte..1-MiB file, checks its sha256 against the
  reference, parses the JSON and enforces the same envelope schema as
  `records.envelope`, then returns the record's `kind` and its `payload` object.
  `main.rs:290,307` writes that payload after the `V`/`N` decision line when
  `--payloads` is given, and `feed._RecordChild._drain` (`feed.py:643-661`)
  already places it in a caller-supplied sink keyed by sequence. Every failure
  keeps the Python `ValueError` text, so a gap's reason does not change.
- **`classify_outcomes` needs `(kind, payload)` only.** It reads
  `envelope['kind']` at `outcome_events.py:205,210` and `envelope['payload']` at
  `:217`; the kind is also on the child's decision line, so both fields are what
  the pass already produces. Nothing else in the record envelope is used.
- **Nothing else reads it.** `records.payload` has no production caller
  (`tests/test_wall.py:916` only), and `records.envelope`'s caller is
  `outcome_events.py:204` alone. So rank 2 deletes `envelope` and `payload`
  together. `records.KindIndex` (`records.py:203`) is constructed and used only
  by `classify_outcomes` (`outcome_events.py:117,201`, closed at `:241`), but it
  is a cached head-kind index rather than a verifier and it stays — see step 4
  and the census below for the measurement that keeps it.

The decision:

1. **Payloads come only from the framer's `--payloads` sink.** No branch of
   `classify_outcomes` reads a record *to verify it*, so there is exactly one
   live verifier. `entries=` grows a `payloads=` companion; a supplied sink
   without its entries (or the reverse) is a caller error, not a fallback.
2. **Scan path.** The snapshot read asks for the sink in the same
   `Feed.entries(facts=True, ...)` call it already makes. A cache hit currently
   returns before `_verify_records` (`feed.py:1417` returns `list(span[1])`), so
   the pass must run over the selected result when payloads are requested —
   records-only, no tape re-read. That is the same batched pass whose keep/abandon
   measurement closed S0b (14.6 to 7.3 CPU-s); with a sink it also replaces the
   per-entry envelope read that costs the read today.
3. **Publication path (`wall._publish_outcome` → `_bound_evidence_paths`).**
   The tape cannot be held, so the stream splits: collect the candidates that
   actually need a payload, run one child pass with `--payloads` over them, then
   classify from the filled sink. This is only the reserved headers that reach
   the envelope at all — a reserved entry without exactly one standalone final
   reference is refused at `outcome_events.py:181`, before any record read. The
   collected set is bounded by the clause time (`EVIDENCE_BINDING_CLAUSE_TIME`,
   2026-10-06) and, measured below, by the reserved-header count, not by the
   tape length; its bodies, sequences and timestamps are the only tape bytes
   held, and the tape itself is never held.
4. **`KindIndex` stays, as an index, not a verifier.** Head-kind resolution for
   reference-bearing entries is not verification and is already cached; sending
   those citations through the child instead would turn a 64-byte head read into
   a full record read 191,578 times on this plant. The rule that matters is
   narrower and exact: **no record *envelope* is verified outside the child.**
   That is what `records.envelope` does, and that is what rank 2 deletes.
5. **The uncovered entry is a gap, never a Python re-read.** The child answers
   exactly one decision per entry it accepts; a fault therefore names the
   candidate after the last served one (`len(kinds)`), so that candidate becomes
   an `incomplete` row carrying the child's message, and the remainder continues
   in a fresh pass. This keeps today's per-entry gap granularity on a path whose
   damage behaviour is observable in the refusal audit log
   (`logs/outcome-refusal-audit.jsonl`), where the scan snapshot already fails
   whole on a damaged record. A candidate with no decision and no fault cannot
   exist: the sink and the decision line are written together.

The census that fixes step 3 was taken on the live tape on 2026-11-18
(`artifacts/rust-plan-20261107/census_10_64.py`, 2.15 CPU-s): 302,671 entries,
**196,737 candidates since the clause time**, of which **5,159 reserve a header**
and **191,578 are reference-only citations** — 191,575 of kind `observation`,
3 of kind `task-close`, **none unknown and none damaged**. So the payload pass
covers the 5,159 reserved headers (fewer once the one-reference rule drops the
rest), and a kind-only child pass over the other 191,578 would trade a cached
64-byte head lookup for a full verified read: rejected on the numbers, not on
taste.

Checks this change owes: differential tests on the malformed and indented
reference fixtures (the child refuses the whole pass where the Python path
raised per entry), `python3 tools/check_parsing.py` (`feed.py`, `records.py` and
`outcome_events.py` are `parsing-policy.json` boundaries), and the strong gate —
deterministic activation, revert and reapply checks plus a fresh post-delivery
reviewer, because this is protocol and durable-boundary work.

### 10.65 Rank 2 differential and scope correction: the payload resolver has four callers (2026-11-18)

§10.64's design holds, but two of its supporting claims are wrong in bytes, and
the differential it promised is now measured. The raw scripts and output are
site-local artifacts (not committed; the live tape at 2026-11-18T05:10Z):

- artifacts/rust-plan-20261107/diff_payload_10_65.py
- artifacts/rust-plan-20261107/diff_malformed_10_65.py
**Payload equivalence, measured.** 406 record-bearing entries sampled from the
live tape (302,680 entries; 196,770 carry a `[record]` reference) were sent
through one `mishe-records verify --home … --payloads` pass and compared with
`records.envelope` on the same entries: **406 identical kind and payload JSON,
0 mismatches, 0 Python refusals, 0 child-silent entries**. The sink is a
faithful replacement on well-formed input.

**Refusal differential.** Correct reference syntax
(`[record] records/<digest>.json sha256=<digest>`):

| case | `records.envelope` | child |
|---|---|---|
| exact reference | accepts, kind `observation` | `V 1 observation` |
| indented / tab-indented reference | `missing or invalid immutable record reference` | same text, rc 2 |
| two references | `missing or invalid immutable record reference` | same text, rc 2 |
| `sha256=` disagrees with the path | `record digest mismatch or missing site context` | same text |
| referenced file absent | `record unavailable: [Errno 2] …` | same text |
| no reference at all | `missing or invalid immutable record reference` | `S 1` (skip, no payload) |

So the refusal *texts* agree branch for branch; the one behavioural difference is
the no-reference case, where the Python envelope refuses and the child answers
`S`. That is not a verification difference — `S` is the caller's "nothing to
verify, use inline content" branch — but it means the inline half of
`records.payload` must survive rank 2: an entry whose second line is legacy JSON
and carries no reference returns `json.loads(lines[1])` today
(`records.py:146-151`), and under §10.64's decision the child will never supply
it. Rank 2 therefore *splits* the resolver: inline JSON decoding stays in
Python (it verifies nothing), and only the record-reference path moves to the
child's sink.

**Scope correction — `records.payload` is not caller-free.** §10.64 says
"`records.payload` has no production caller (`tests/test_wall.py:916` only)".
Eleven call sites exist (checked with `rg 'payload\(' src/mishe_tauftauf/`):

- `coordination_checks.py:56` (`_data`) — production: `cli.py:376` (publication
  check) and `task_state.py:506` reach it through `_full_payloads`
  (`coordination_checks.py:40`), which resolves the recent-event and
  waiting-task sequences of `episode`/`project`/`anomalies`.
- `landing.py:38` (`registrations`) — production: `cli.py:403`
  (`landing-status`/`production-check`) and `task_state.py:97` (`validate`).
- `trial_metrics.py:443` and `witness_analysis.py:87` — call it, but neither
  module is imported by production code; only `tests/test_trial_metrics.py` and
  `tests/test_witness_analysis.py` reach them (checked across `src`, `bin`,
  `tools`, `checks`, `scripts`).
- `feed.py:1513,1530,1565,1610` (task-control bodies in `_append`; `:1565` is a
  deliberate second read inside the publication lock, the TOCTOU guard),
  `task_state.py:219,321` and `delivery.py:368` — seven more production sites.
  Their bodies are a `[tag] identity` line followed by legacy JSON, so they
  take the inline branch; `:1610` has no home and cannot read a record at all.
  `coordination_checks.py:53-59` selects inline with `line.startswith`, while
  `records.payload` uses `lstrip().startswith`, so an indented reference is a
  real path difference to cover in the differential, not a cosmetic one.

Deleting `records.envelope` and the record branch of `records.payload`
therefore requires moving coordination_checks and landing onto the sink in the
same change; the seven inline-only sites keep the surviving inline half. The two
test-only modules die with the record branch. The cost is
bounded by what those two paths actually resolve: coordination_checks reads the
displays' recent window (bounded recent-events and waiting sets), landing reads
`[landing] ` registrations. Neither is a tape-length scan, so both can share one
`--payloads` pass per run rather than a per-entry child call.

**Step 5 restated with `S` explicit.** §10.64's fault attribution stands — a
fault names the candidate after the last served decision — but a candidate that
receives `S` is not a gap: it is an entry with no record reference, whose
payload comes from inline decoding. Only `N`/`V` fill the sink; only a missing
decision for a candidate that carried a reference is an `incomplete` row.

**Cost of the replacement, measured.** On 5,159 entries carrying one record
reference (the census's reserved-header count, sampled every 38th
record-bearing entry), per-entry `records.envelope` costs 0.267–0.311 CPU-s and
one `--payloads` child pass over the same entries costs 0.174–0.175 CPU-s —
about 0.1–0.14 CPU-s saved per publication-path run. That is a real but small saving; rank 2's
justification is the single authoritative verifier, not throughput, and the
plan should not claim otherwise. The tape read shared by both arms costs
1.92 CPU-s for 302,682 entries.

### 10.66 Rank 2 executed inventory: outcome_events is the holdout, landing is dead (2026-11-18)

§10.65's census is right about the eleven `payload(` sites but wrong about what
the cutover must move, and the difference decides the edit order.

**`records.envelope` has two callers, and §10.65 names only one.** `rg
'envelope\(' src/mishe_tauftauf/` finds `records.py:155` (inside `payload`) and
`outcome_events.py:204`. The scope paragraph of §10.65 says the deletion needs
"coordination_checks and landing" moved onto the sink; it never mentions
`outcome_events`, which is the caller that cannot take a payload sink as it
stands. `classify_outcomes` streams the tape through `iter_feed_file`, not a
`_VerificationPass`, and calls `records.envelope(entry)` for both fields it
needs — `envelope['kind']` to decide whether a citation is a wall outcome at
all, and `envelope['payload']` for the header/role/text/evidence agreement
checks. Its other store access already bypasses the envelope: it opens
`records._directory` and reads the 64-byte head through `KindIndex`. So the
envelope deletion waits on moving those candidates onto one pass: collect the
candidates the stream accepts, feed them to a single `_VerificationPass` with a
sink, then build the events from the sink. `_directory` survives that change
(the head peek and `KindIndex` keep it); `_read` dies with `envelope`.

**`landing` needs no sink move: it has no live input.** `landing.registrations`
calls `payload(entry)` on `[landing] ` bodies, but the live tape at
2026-11-18T06:08Z carries **zero** such entries among 302,682
(`Feed(home).entries(verify_records=False)` filtered on the prefix), and
`landing.register` raises "raw landing registration is retired; authors use
delivery submit with a committed candidate" — no writer produces the tag. The
only parsing `validate` accepts is a first line plus inline JSON
(`json.loads(rest.splitlines()[0])`). Removing the record branch of `payload`
therefore leaves landing correct for every entry that can exist; its historical
tape input is inline by construction.

**The cached read is the pinned blocker.** `Feed.entries` returns cached entries
at `feed.py:1415` before any verification, and two tests pin that as a contract:
`tests/test_feed_records.py:158` ("a read served from the entries cache verifies
nothing") and `tests/test_coordination_checks.py:228` (the projection's
per-entry fallback still resolves a record after a cache hit). Both must change
in the same commit as the split: a cached read that is given a payload sink runs
one `--payloads` pass over its returned entries instead of leaving the sink
empty. That is cheaper than the fallback it replaces on the measured numbers
(§10.65: 0.174–0.175 CPU-s for one pass over 5,159 referencing entries against
0.267–0.311 CPU-s resolving them one by one), and it is required for
correctness once `payload` refuses a reference.

**Test sites that move with the split.** `payload` is called on record-bearing
entries at `tests/test_wall.py:681,716,744,795,1080` and
`records.payload(...)` at `:916`; `tests/test_feed_records.py:15-17` compare a
parsed entry's payload across three readers, and `:49,69,76,78` pin the refusal
texts that move to the child (`tests/test_mishe_records_verify.py:237-241`
already asserts the same texts from `mishe-records`). Each becomes a sink read
(`Feed(...).entries(payloads=sink)`/`sink[sequence]`) or a child refusal, not a
Python envelope call.

**Order that keeps the tree green between commits:**

1. `records.payload` decodes inline JSON only; a reference raises, and the mixed
   line keeps its existing message. `envelope` stays for `outcome_events`.
2. `coordination_checks._data(entry, payloads=None)` reads a referencing entry
   from the sink and raises when the sink lacks it; `_full_payloads` and
   `project` pass the sink; `episode` reads with `payloads=payloads` and the
   `task coordination-report` CLI read passes its own sink to `anomalies`.
3. `Feed.entries` fills the sink on the cached and extend modes with one pass
   over the returned entries; the two cache-hit tests above invert.
4. `outcome_events.classify_outcomes` moves its accepted candidates onto one
   sink pass, then `records.envelope` and `_read` are deleted.
5. `tests/test_wall.py` and `tests/test_feed_records.py` move to sink reads.

Steps 1–3 and 5 are one ordinary verification-path commit with a separate fresh
reviewer before activation; step 4 is a publication-gate change and takes the
strong path on its own.

### 10.67 Where the live Python CPU actually is (2026-11-18)

The slices above were chosen from `checks/rust-measurement.py`, which folds a
role with `role_entries(_force_full=True)`. That is a rebuild of the whole tape,
and it is not what a wake pays. Measured in-process on the current pin, a live
role read answers from `feed.role-cache/<role>.json` plus a tail extend:

| role | view rows | cold reader CPU | warm reader CPU | child CPU |
|---|---|---|---|---|
| rust-plan | 2,156 | 0.008 s | 0.002 s | 0.000 |
| senses | 36,386 | 0.123 s | 0.004 s | 0.000 |
| genome | 30,339 | 0.100 s | 0.002 s | 0.000 |

No child process is spawned on either path. So the two refutations of a fold
slice (§10.43 and the 20:13Z A/B that repeated it) were right for a sharper
reason than the trigger bar: the fold is cold *for a wake*. It is live in exactly
one place — `mishe-producer-readings`, every 600 s, whose `discover scan` calls
`_scan_snapshot(home)` before three whole-tape readings.

**One `discovery.sample()` run, stage timings** (self/child CPU from
`getrusage` deltas around each trace event; artifact
`stage-timing.py` and its output in the rust-plan site artifacts):

| stage | wall | self CPU | child CPU | delta |
|---|---|---|---|---|
| `snapshot` (whole-tape fold) | 6.65 s | 2.48 | 3.05 | 6.65 s |
| `tape-readings` (recurrence, census, hash, disposition) | 7.07 s | 1.69 | 0.00 | 0.43 s |
| `patch-invariant` | 2.19 s | 1.06 | 0.00 | 2.99 s |
| `patch-dv-binding` | 3.79 s | 1.44 | 0.00 | 3.79 s |
| `local-readings` | 12.89 s | 2.66 | 2.51 | 12.89 s |
| `body-network-readings` | 0.09 s | 0.01 | 0.01 | 0.09 s |
| **total** | **47.85 s** | **15.26** | **7.11** | |

The unit's own journal agrees: 100–151 s elapsed and 32–41 CPU-s per run, the
extra time being blocking reads of the phones and peers.

**Live ranking, all `mishe-*` units, `CPUUsageNSec` delta over 45.8 s** (21 units
moved, 94.5 CPU-s total): `mishe-audio-listener` 75.97 (its `whisper.cpp` child
at 184 % CPU; the Python main is 0.2 %), `mishe-producer-readings` 7.84,
`mishe-wake@genome` 6.82, `mishe-wake@docs` 2.61, everything else below 0.3.
The plant's Python coordinate work is a few percent of one core; the audio
listener's cost is inference in a C++ child, where a Rust rewrite of the Python
would save nothing.

**Correction to the framing above: the tape did not shrink.** The 36,386 in the
first table is the role *view* row count; `feed.index.json` reports
`sequence 302755` over a 232 MB tape, so the forced fold still walks ~302 k
entries and its 4.1 reader CPU-s + 3.7 child CPU-s is a *live* ten-minute cost,
paid by `mishe-producer-readings`. That makes the readings scan, not the wake
path, the authoritative live consumer of the fold.

**Decision: the next slice candidate is the readings scan's tape block, and it
needs a fresh A/B before any code.** The stage table puts ~9.7 of 22.4 self+child
CPU-s in the snapshot and the three whole-tape readings; the remaining self CPU
is spread over the patch and local readings. A single Rust census pass that
emits the per-entry facts those three readings want, so Python consumes
aggregates instead of re-walking 302 k entries three times, is the shape that
fits the one-authoritative-implementation rule. It is protocol-adjacent
(record digests, disposition windows), so the pre-gate A/B decides on measured
CPU-s, not on a predicted win, and the delivery path is the ordinary one.

**Measurement trap.** `systemctl --user show` does not print properties in the
requested order — it emits `CPUUsageNSec` before `Id`. Pairing them line by line
shifts every reading by one unit and produced a bogus "`mishe-arm` burned
111 CPU-s in 75 s" ranking; `mishe-arm` is a 0.30 s oneshot. Parse `show` output
per blank-line block.

### 10.68 One `sample()` profiled: the four measurable blocks (2026-11-18)

`cProfile` over one `discovery.sample(home)` run (artifact
`sample-20261118.prof`; 51.2 s, 43.1 M calls):

| block | cum s | where |
|---|---|---|
| `_scan_snapshot` (whole-tape fold, uncached) | 11.90 | `discovery.py:7179`, two `feed.entries()` passes |
| `_ledger_evidence_binding` | 10.07 | whole-tape reading |
| `_disk_trend` → `read_scan_series` | 4.37 | `feed.py:1772`, one `json.loads` per `discovery/scan-*.json` (2,176 files, 792 MB) |
| `_patch_records` | 4.50 | reads the patch records twice |
| `_repo_release_retention` → `_release_tree_bytes` | 4.41 | 417,421 `os.lstat` over the release worktrees |
| `_head_rewinds` | 3.95 | git reflog/stash children, not scan receipts |
| `feed._iter_streamed_feed` | 8.21 | 304,397 entries framed |
| `_RecordsChild.write` | 4.85 | 196,962 entries written to the records child |

All figures include profiler overhead on Python call-heavy code; the blocked
`select.poll` 7.2 s is separators' wait on children, not CPU.

One scan-receipt reader does the re-parsing: `read_scan_series` globs every
`discovery/scan-*.json` — 2,176 receipts, 792 MB — and `json.loads` each one to
keep the verified samples of a single sense. Its cost grows with the corpus, and
the corpus only grows. That is the cheapest real prize: a compact one-line
summary per scan, written by the producer that already emits the receipt, retires
the large parse without changing any decision or boundary. The release-worktree
byte walk is the next: `os.walk`+`lstat` over 323 worktrees is the shape POSIX
`du -sb` already owns.

Neither is a protocol or delivery change; both are ordinary slices with a
measured pre-gate A/B.

**The profiler inflates the JSON block 2.3×; the real cost is 1.9 CPU-s.** Timed
unprofiled in a fresh process, `read_scan_series(home, "sense.disk.free")` costs
1.983 / 1.925 / 1.915 CPU-s (2,138 rows from 2,176 receipts; artifact
`scan-series-baseline-20261118.txt`). So the summary-line slice is worth ~1.9 of
the run's 22.4 CPU-s, ~0.3 % of one core — the cheapest *clean* slice on the
list, not a large one, and it retires a cost that grows with the corpus.

The [deployed scan index](rust-runtime-investigation-plan.md#1069-the-scan-index-replaces-the-corpus-parse-2026-11-18)
replaced that parse. The pinned reader took 0.0187 CPU-s for 2,148 rows.

### 10.69 The one RED was contention, not a regression: same feed bytes, r=0.852 (2026-11-20)

The retained `rust-measurement-history.jsonl` (71 samples, 2026-11-17T07:02Z to
2026-11-20T03:35Z) has one RED: 01:34:50Z, senses 5.086 CPU-s against the 5.0 bar.
Its guard carried `cpu_pressure_some_avg10` 55.6 and its elapsed/fold was 2.60,
against a median 0.68 and p90 1.35 over 106 readings. Its release `b538498e`
carries the same `feed.py` bytes (sha256 prefix `0d18955508`) as 30 other
samples, so the code is held constant across the comparison.

Across those 31 identical-feed samples, demeaned Pearson r between PSI `some
avg10` and max reader CPU is 0.852; load1 reaches only 0.393. A least-squares
fit gives +0.0297 CPU-s per pressure point from a 3.307 CPU-s intercept:
predicted 4.96 at 55.6, measured 5.086. Buckets over all 70 admissible samples
are monotonic — median 3.283 CPU-s (<5%, n=29), 3.819 (5-20%, n=28), 3.950
(20-40%, n=12), 5.086 (>=40%, n=1). Counterexamples remain (9.0 pressure with
3.454 CPU-s, 1.4 pressure with 3.831), so pressure explains much but not all of
the variance; the two low-pressure 4.4-4.6 CPU-s samples predate provenance
recording and carry no release digest, so they cannot be controlled this way.

Decision: the 5.0 CPU-s bar stands and no RED is suppressed. A RED with pressure
above ~40 and elapsed/fold above ~2 is *attributed* to host contention until a
same-pressure A/B says otherwise; the raw readings stay in the history. This
removes the only measurement-based reason to reopen the read-path searches
closed in §§10.39-10.43: no byte-level seam has been measured, and the standing
question stays UNKNOWN with pressure as the next thing to control, not a port
to attempt. Full working is in `$SITE/analysis/rust-pressure-20261120.md`
(site-local, not committed).

### 10.70 A stalled freshness verifier delays next-due re-arming (2026-11-20)

The pinned `arm.due` at `8592c07c` finished in 5 ms with three signals
when the scratch verifier was missing or failed its install digest check.
An executable stall with a matching install digest took 10.014 s for one
signal and 30.157 s for three. The sweep resolves the install once, then
gives every verdict its own ten-second wait. The due handler re-arms only
after the sweep returns. The installed timer service had no start timeout
when checked. These are controlled fixture failures. Live stall frequency
remains UNKNOWN.

Each verifier fault produced one UNKNOWN history row and a filesystem
notification on the file named by the generated subscriber path. A repeat
produced no edge. Restoring the binary left UNKNOWN in place until a new
observation, then ordinary expiry routed again. The display read independently
returned UNKNOWN for missing, corrupt and stale inputs. The corrupt reading
was preserved on disk. The fixture exercised the pinned handler and watched
files, with a stand-in scheduler and no systemd wake launch.

The hourly Rust measurement checks binary integrity. The five-minute
next-due check checks for an armed timer. Neither measures the sweep delay
when a verifier with a valid digest stalls. Compare the existing in-process age
comparison with a shared verifier deadline before retaining this Rust
dependency. Require identical normal state and edge bytes, bounded re-arming
under repeated stalls, and tested routing for missing, stale and broken
observations. The earlier six-pair sweep offered only about 0.11 CPU-s to
recover by batching verdicts.

### 10.71 In-process freshness removes the verifier delay (2026-11-20)

The installed path can sweep twice per due handler. `arm.due` expires readings
before calling `arm`. The scheduler returned by `runtime_cli.scheduler` expires
them again before writing `next-due.json` and calling systemd when units are
installed. The fixture used both callers from release `8592c07c`, the installed
verifier checked against its recorded digest, and a stand-in for systemd.

Three paired runs per path used 142 synthetic registrations, matching the
live registry count. The signal files, freshness stamp timestamps, history
bytes, observed filesystem notifications and timer receipt matched across the
four paths. The fixture covered equality at the age boundary, a reading just
over it, a future stamp, the registration grace period and legacy
registrations. Missing stamps and corrupt readings displayed UNKNOWN, and the
malformed reading bytes were preserved. A repeat at the same time wrote no
edge. A new observation restored an expired reading and ordinary expiry
routed it again.

| Freshness path | Normal wall median | Normal CPU median including children | Child launches per normal handler | Split stall before re-arm |
|---|---:|---:|---:|---:|
| Installed Rust verifier | 0.249 s | 0.256 s | 273 | 20.034 s |
| Ten seconds per sweep | 0.261 s | 0.269 s | 273 | 20.031 s |
| Ten seconds across the handler | 0.243 s | 0.251 s | 273 | 10.017 s |
| Existing in-process comparison | 0.054 s | 0.051 s | 0 | 0.004 s |

For the split stall, one verdict hung in the first sweep and a different
verdict hung in the second. Both deadline prototypes turned a third healthy
reading UNKNOWN because its verdict was skipped after the budget ran out.
The installed path got that verdict and kept the third reading OK. The
in-process comparison kept all three valid readings OK even with an absent,
corrupt or stalled verifier. An outage of the separate executable is a
deliberate behavior difference. A missing, stale or corrupt observation still
reads UNKNOWN. These are fixture timings through the scheduler closure.
Live verifier stall frequency and the live CPU savings remain UNKNOWN.

The 2026-11-20 experiment favors retiring the verifier through strong delivery.
Share the existing comparison between expiry and display and keep the
current observation and edge handling. Remove the crate, caller, bootstrap
and measurement entries and protocol registration together. Retain the
installed binary and digest while the previous release can still be used for
rollback. Require a pinned-consumer check for UNKNOWN edges and re-arming,
with controlled missing, stale and corrupt observations and recovery. The
five-minute next-due check still routes missing arms to Genome. It cannot
establish that an overdue reading emitted its edge. Before rollout, exercise
an independent check that sees an overdue stored OK reading, reports RED after
the grace period and reports UNKNOWN when its inputs are unreadable. Route a
failed check to rust-plan while the freshness change is under observation.
The site-local comparison output is
`artifacts/rust-plan-20261107/freshness-path-comparison-20261120.out`.

### 10.72 The expiry sweep shares the display comparison (2026-11-20)

Both callers compare `now - seen > max_age` in-process. The sweep still emits
the same UNKNOWN edge for expired and never-observed readings. It preserves
unreadable observations, which display as UNKNOWN. The old verifier is removed
from the installer, measurement roster and protocol boundary. Its installed
binary and digest remain available to the previous release for rollback.

A scratch pin switched from `8592c07c` to the candidate, back to `8592c07c`
and forward again. Each step ran the package under the scratch pin, with 142
fixture registrations and the installed scheduler closure. The stand-in
systemd timer checked which source the next invocation would use. All four
steps produced the same fingerprint for readings, history, stamp timestamps
and timer receipts. Old runs used 0.263–0.287 CPU-s. Candidate runs used
0.051–0.054 CPU-s with zero child CPU. Reapplying with a digest-valid executable
that would fail and leave a marker produced no marker. These are isolated
tests.

The `signal-expiry` duty runs every five minutes and routes to rust-plan. It
reports RED for a stored OK reading still present more than five minutes
after its deadline and UNKNOWN for unreadable inputs. Its own reading expires
after 15 minutes without a successful run. An overdue line names both clocks
(`N s past expiry, stored edge M s old`): the freshness stamp (`.seen`)
refreshes on every successful run, while the stored `observed_at` moves only
on an edge, so a signal whose value never changes carries an edge stamp that
ages without bound (125 live signals measured 2026-12-13, the oldest 732 h)
while its producer runs on time. Freshness is still judged by `.seen`; the
edge age is named only so the two clocks are not confused. A controlled
missing expiry produced a RED edge owed to rust-plan. The sweep and another
check recovered GREEN, while a corrupt reading and a silent monitor each
yielded UNKNOWN.
The existing `next-due-armed` duty still routes a missing timer to Genome.

**Live observation at 08:02Z.** Release `4e35283e` delivered the retirement
from `7f0c8de4`. The full check reported 5,788 passed and 23 skipped, the
receipt recorded a successful `mishe-arm.service` invocation from the
release, and the fresh review was clear. The live history recorded a
`work-watch` expiry after 180 seconds without observation and a subsequent
GREEN observation. The expiry monitor published GREEN on its first timer run.
The first check took 21.8 seconds of the 30-second limit, with 0.30 CPU-s
for the service. The 08:07Z timer run finished in 3.5 seconds and refreshed
GREEN. A live before-and-after CPU comparison remains UNKNOWN.

### 10.73 The second RED was the same contention: quiet re-fold 3.48 CPU-s (2026-11-20)

The 07:40:56Z sample repeated the 01:34Z RED on release `e4ad74c3`: senses
5.242 CPU-s and genome 5.055 against the 5.0 bar, with 122/110 MB peak RSS far
under the 204,800 KB bar. Its guard carried CPU pressure `some avg10` 41.96 and
load1 7.79; elapsed/fold was 3.401. Across all 74 completed samples, Pearson r
between reader CPU-s and CPU pressure is 0.758; the only two samples above 40
pressure are also the only two above the trigger, and at pressure <=10 the 41
samples average 3.416 CPU-s with a 4.447 maximum.

Source held constant: `git diff 8592c07c e4ad74c3 -- src/mishe_tauftauf/`
changes only `provider_budget.py`; `feed.py` is byte-identical across the green
06:38Z release, the RED 07:40Z release and HEAD. A controlled re-fold on the RED
release with the same checker and `--no-artifact` under pressure 4.82 returned
GREEN: senses 3.476 + children 3.241 = 6.717 CPU-s / 111 MB / 36,383 entries,
genome 3.432 + children 3.103 = 6.535 CPU-s / 100 MB / 30,333 entries, 9
binaries checked. The ~1.8 CPU-s gap is host contention on identical bytes, not
a reopened seam.

The §10.69 disposition rule therefore covers a second RED: pressure above ~40
with elapsed/fold above ~2 attributes the reading to contention and leaves the
raw sample in the history. The 5.0 bar is not moved and no RED is suppressed.
No read-path A/B opens; the standing question remains UNKNOWN on a measured
3.4-3.5 CPU-s fold with 100-120 MB RSS. A quiet re-fold above 5.0 or a
reader-path source diff would change that. Site-local working:
`$SITE/analysis/rust-pressure-second-red-20261120.md`.

### 10.74 Retire the freshness and crate-count milestones (2026-11-20)

The initiative duty reopened two historical milestones at 08:06Z. The original
register passed both checks against `8592c07c` and failed both against `4e35283e`.
The first check searched the signal store for the verifier removed in §10.72.
The second counted nine crate manifests. Removing that verifier left eight.
A manifest count cannot establish that a Python caller uses a binary.

The site register retired these two milestones and kept all 34 other entries.
The original register and checker output are in the site-local
`artifacts/rust-plan-initiative-retirement-20261120-0810/`. In isolation, restoring
the original register reproduced RED. With the revised register, adding an
overdue fixture produced RED, and an unreadable observation or a missing register
produced UNKNOWN. The installed initiative producer published GREEN at 08:15Z
with zero active Rust milestones.

The 08:32Z initiative sample refreshed GREEN. The 08:41Z installed Rust
measurement exited 0 on `04ce2b67`, checking eight binaries without drift
or a broken install. The senses and genome readers used 3.221 and 3.346
CPU-s, respectively, against the 5.0 reader threshold. The full folds cost
6.047 and 6.359 CPU-s including the children. The scheduled check retained
the earlier 07:40Z RED in its history.

The five-minute expiry duty covers overdue signal readings. The hourly Rust
measurement covers installed source and binary drift and the reader CPU and RSS
thresholds. Raise a new milestone when a measured seam and a differential
contract identify a candidate. Live CPU savings from the expiry change remain
UNKNOWN.

### 10.75 The hourly fold now names the child that costs CPU (2026-11-20)

§10.59 left the first-fold spikes to attribution and asked for CPU by child
command alongside per-fold pressure. The hourly checker now supplies both.
Python's `Popen` reaps with `os.waitpid`, which discards rusage; the fold child
substitutes `wait4`, records each reaped child's `utime+stime` against the
executable captured at spawn, and emits `child_cpu_by_exe` plus `some avg10`
before and after the fold. The executable breakdown also appears in the
published GREEN line and in the retained artifact and history.

The differential contract is arithmetic: the per-executable values must sum
to the independently measured aggregate `children_cpu_s`. A hermetic fold
launching two children asserts exactly that, and a child launching none asserts
an empty breakdown. Both fail without the `wait4` substitution. This is the
accounting check, not a migration: the Rust binaries and the Python caller are
unchanged, so no new Rust slice is claimed.

A scratch run at 15:06Z against the live pin `b68ab35b` under load1 4.79 on
three CPUs (over the default guard, so this is a diagnostic sample, not an
admissible threshold reading) gave senses `mishe-records` 2.712 and
`mishe-tape` 0.968 CPU-s; genome 2.117 and 0.953. Each pair sums to the
reported children total within 0.001 s. Verification is the larger child in
both roles, roughly 2.2-2.8x framing, and the reader stayed under 5 CPU-s.

This is the quiet baseline needed to read the next spike. If a first fold puts
CPU into `mishe-records` while framing stays near 1 CPU-s, that supports the
expiry-reverification hypothesis in §10.59; CPU concentrated in a second
framing pass, or a spike with no child increase, would point elsewhere. The
14:41Z hourly run was skipped by the host containment trip and
`rust-measurement` expired to UNKNOWN.

**Scheduled observation at 15:42Z.** The timer ran the checker from
`a204cc13` and the service exited 0. The published GREEN summary and retained
history both named the two Rust children. The checker reported eight
binaries checked, zero drift and no reader CPU or RSS threshold breaches.

| Role | Python reader CPU-s | `mishe-records` CPU-s | `mishe-tape` CPU-s | Total fold CPU-s |
|---|---:|---:|---:|---:|
| senses | 3.518 | 2.259 | 1.001 | 6.778 |
| genome | 3.313 | 2.029 | 0.929 | 6.271 |

Both executable sums matched the recorded child CPU. Per-fold CPU pressure
stayed below 0.2%. The five earlier first-fold spikes above 6 child CPU-s in
63 comparable role pairs all had GREEN verdicts and lacked executable
attribution. Read the retained hourly samples for another spike even while the
signal stays GREEN. Executable attribution can localize the excess CPU.
Confirming cache expiry still requires verifier decisions and frame checkpoint
evidence as described in §10.59. A migration candidate remains UNKNOWN.

### 10.76 The first-fold CPU spikes sit in the Rust children (2026-11-20)

The 15:42Z baseline (§10.75) established the usual split between the two
Rust children. Of 85 retained rows in
`.mishe-tauftauf/artifacts/rust-plan-20261107/rust-measurement-history.jsonl`
(through 2026-11-20T19:45:33Z), 67 report nonzero child CPU for both roles.
For each fold, total CPU is the Python reader `cpu_s` plus the Rust
children's `children_cpu_s`.

- The senses reader's median is 3.36 CPU-s across the 67 pairs. Its five
  folds above 6 child CPU-s are listed in §10.59. The reader used 3.54–4.13
  CPU-s on those folds, and the genome children used 2.76–3.83 CPU-s in the
  same runs. The two reader-threshold RED rows (20 Nov 01:34Z and 07:40Z)
  reached 5.09 and 5.24 reader CPU-s with 4.41 and 4.70 child CPU-s.
- At 17:44Z, host CPU pressure `some avg10` rose from 3.79% to 25.10% during
  the senses fold, then to 27.31% during genome. Both took over 8 s elapsed,
  with 3.705 and 3.528 child CPU-s, respectively. In the next two hourly runs,
  all before/after pressure readings were below 0.6%. Those folds used
  2.79–2.90 child CPU-s in 3.08–3.25 s elapsed.

The high-pressure run shows longer elapsed folds with modest changes in
charged CPU. All five large CPU spikes predate per-executable and in-fold
pressure readings, and the run at 09:50Z on 19 Nov started at 0.28% host
pressure. Pressure during that fold, the responsible executable and the CPU
share due to cache expiry remain UNKNOWN. §10.59 describes the verification
evidence that makes cache expiry a hypothesis worth checking. The paired
comparison is in `SITE_HOME/analysis/rust-plan-paired-pressure-20261120.txt`.

The reader clock starts after importing `Feed` and surrounds the forced
role fold. Its ~3.2 CPU-s on recent quiet samples measures work inside that
fold. §10.12 measured 0.59–0.78 CPU-s for the framing reader, and §10.59
profiles the remaining record processing. The measurements leave
`next-rust-slice` closed.

At 22:50 UTC on 20 November the first spike with executable timings used
26.24 CPU-s in the senses fold. `mishe-records` used 21.39 CPU-s, compared
with 2.22 and 2.06 in the preceding and following hourly folds on the same
release with identical installed binary digests. Framing stayed near 1 CPU-s,
and the following genome fold spent 2.02 CPU-s in the verifier. The service
journal independently recorded 33.66 CPU-s for the whole invocation. The
reader verdict stayed GREEN.

CPU pressure was below 2% at both ends of the senses fold. The host memory
PSI sample taken during the run read 0.00% and the next read 61.68% about
two and a half minutes after it ended. Per-fold memory pressure was added in
`8696c41a`, after this sample. Pressure across the whole fold and the share
of verifier CPU due to cache misses remain UNKNOWN. On the next fold above
6 child CPU-s, compare the executable timings, both pressure readings,
verifier decisions and framing checkpoint state. A reader above 4.5 CPU-s
during low pressure warrants a fresh Python profile. No new Rust migration
slice is supported by this observation.

### 10.77 The hourly fold reports verifier decisions and checkpoint work (2026-11-21)

The 21 November 16:06 UTC senses fold rose to 8.033 CPU-s from 6.330 at
15:05. The reader added 0.779 CPU-s, records added 0.711, and tape added
0.213. CPU pressure increased during the fold. The hourly history could
place the cost but could not show whether the verifier reread more records
or whether the fold ran the frame-offset pass.

The hourly measurement now records `record_decisions` and
`checkpoint_rebuilt` beside per-executable CPU and pressure in the latest
reading and history. The counts come from the verifier responses decoded
during the same fold. `N` means the verifier reread the record, `V` means it
served a verified record, and `S` means it skipped the entry. An `N` can
also follow a file identity change or a missing store entry. The checkpoint
field records whether the fold computed offsets to rebuild the index. Both
fields are null when there is no tape to fold. A failed verification yields
UNKNOWN through the existing detector.

The hourly duty still applies the reader CPU and RSS thresholds. At the
next child CPU outlier, rust-plan compares the decision counts and checkpoint
work with an ordinary fold. More `N` decisions would quantify the extra
verification work. Identifying expiry as the reason requires cache age
evidence as well.

Retired 1 December (`d9dcefafb`): the feed no longer exposes
`RoleFoldObservation` or `_fold_diagnostics`, so the checker emits `null`
for `checkpoint_rebuilt`, and the cache-state label was `UNKNOWN` instead of
`hit`/`MISS`. Re-observed 3 December (`ec8f8e9d1976`): the live child wraps
the still-present `_load_role_cache` and records its return value, so
`role_cache_miss` again reports the actual `hit`/`MISS` (UNKNOWN only when
the cache branch is not reached); `record_decisions` was unaffected. The
historical counts above remain valid for the samples that carried them.

On 22 November, an isolated comparison confirmed the SQLite write mechanism.
The retained verifier (`49104857`) and the installed verifier with
`synchronous=NORMAL` (`f446a233`) consumed the same 1,001 unique references
from identical empty WAL schemas. Across two 500-row batches and the final
flush, the trace recorded five WAL syncs for the control and two for NORMAL.
Both also synced the database and its directory once. Immediate replay
produced zero sync calls on both versions. Decision and payload frames were
byte-identical between versions in each phase, and both stores contained
the expected identities, kinds and decoded payloads.

Four untraced, alternating write pairs had overlapping CPU and elapsed
ranges. The most recent admitted hourly fold exercised zero `N` decisions
on the installed verifier. The live cost of the sync-mode change and its
effect on root filesystem stalls remain UNKNOWN. Use the hourly detector's
next positive-`N` sample to compare verifier CPU and pressure against a
comparable old-binary fold before attributing a live effect.

### 10.78 Child CPU is now split into user and system time (2026-11-29)

§10.77 attributed the cold fold's variable child cost to the two Rust
executables but summed `ru_utime` and `ru_stime`. A forced-pair probe on pin
`15a8b159` (site-local
`artifacts/rust-plan-20261107/child-usertime-20261129.py`) split the
`mishe-records` child into 1.680 user / 2.092 system and 1.575 user / 1.540
system CPU-s over ~197,400 decisions: user moved 6%, system 36%. That is why
the fold swings were not treated as a migration target. The hourly checker
now records the same split for every child as `child_cpu_split_by_exe`, keeps
`child_cpu_by_exe` as the unchanged total, and prints `user/system` beside each
child in the GREEN summary. Only the checker changed: no Rust source, unit or
pin moved. The `mishe-records` child is already a Rust v0.4 executable with
its own byte-level differential contract in `rust/mishe-records/CONTRACT.md`;
there is no Python records implementation left to migrate. A future slice on
this seam would optimize Rust, not replace it with Rust.

The differential contract extends §10.75: for each executable, rounded user
plus system must equal its rounded total, and both must sum to the
independently measured `children_cpu_s`. A hermetic fold with two children and
a fold with none assert both identities. A missing split stays absent only
where `wait4` is unavailable; it is never silently reported as zero.

This closes the ad-hoc probe's sampling gap: the next calm-host fold can be
read from the hourly history without a separate run. A retained-series test
(site-local `analysis/rust-plan-seam-map-20261129.md`) strengthens the bar:
over 371 equal-decision rows, records CPU correlates with fold elapsed time
(r=0.837) but hardly with CPU `some avg10` (r=0.115); in the 43 rows with
both pressure readings under 10 and `load1` under 6, records CPU spans
1.970-3.133 with mean 2.304. Pressure alone admitted a 4.088 CPU-s row at
load1 9.63, so load1 is part of the bar. Decision: still no `mishe-records`
slice. Falsifier: on two same-pin folds with equal decisions, CPU and IO
`some avg10` under 10 and `load1` under 6, `mishe-records` user time moves
more than 20%, or a full-fold wake-mail row appears. Detector: hourly
`rust-measurement` history; resolver rust-plan; one hourly sample, escalate
after two correlated samples. The calm user-time floor and fold-specific peak
RSS stay UNKNOWN until those samples exist.

### 10.79 Provenance follows a crate's path dependencies (2026-12-12)

`binary_provenance` compared each installed binary against `rust/<crate>/*.rs`,
its `Cargo.toml`, `Cargo.lock` and `build.rs`. `rust/mishe-role-view/Cargo.toml`
links `mishe-records = { path = "../mishe-records" }`, so a records source edit
changes role-view's compiled bytes while role-view's own directory stays
untouched, and the detector reported the install clean. Live counterexample:
records changed at `240cacfef` after role-view was installed from `335f34162`,
with no role-view drift reported. The same pathspec is now expanded over the
crate's transitive path dependencies (`crate_source_roots`, read from each
`Cargo.toml`), and both the plain and the promoted-component branch share one
`_source_drift` comparison. On pin `aa407fa27` the role-view roots are
`['mishe-role-view', 'mishe-records']` and the full run is still clean (8
binaries checked, 0 drift, 0 ahead, 0 broken, unknown null); the new
`test_binary_provenance_follows_a_crate_path_dependency` fails on the old
pathspec (a records `lib.rs` edit after the install went unreported) and passes
now. Promoted components keep the pointer as their authority: a component
release is checked against its own manifest, not against `runtime/current`,
because `docs/component-deploy.md` makes the pointer authoritative once it
exists.

### 10.80 A shallow clone's graft is not "no common ancestor" (2026-12-12)

`_source_drift` treats a successful `merge-base --is-ancestor <pin> <install>` as
"the install is newer, nothing to compare". When that fails it ran
`git diff --quiet <install> <pin>`. The shared checkout is a shallow clone
(`.git/shallow` grafts at `96f3ddf94`, 2026-11-10), and in a shallow clone
`merge-base` reports two tips as unrelated whenever their common ancestor is
below the graft even though it exists in the real history. The diff then
compares two branches that never diverged there and can name drift that is not
there. Live probe on pin `a256ce7b0`: the retired `mishe-tape-facts` install
`0c0d7e6e` has no visible ancestor in either direction, and the diff against
`a256ce7b0` reports `D rust/mishe-tape-facts/...` (the crate was retired at
`1593187fc`), so an install that merely predates the graft would be called
drift. No live RED today: every checked install is after the boundary.

The fix (`_shallow_hides`) reads `.git/shallow` and says the ancestry is
UNKNOWN, not absent, when a grafted commit is reachable from either tip; the
run then reports "cannot tell whether X predates Y: a shallow clone hides their
shared history" instead of a drift verdict. With the full history present the
same comparison still reports a real drift, and
`test_shallow_clone_hides_ancestry_instead_of_inventing_drift` pins both halves
(depth-1 clone: no drift, named UNKNOWN; full clone: drift). A deeper fetch
(`git fetch --unshallow`) removes the limit entirely.

### 10.81 The suite's temp goes on a writable tmpfs first (2026-12-12)

`tools/delivery_check.py` put the test suite's `TMPDIR` at the scratch mount
(`/mnt/mishe-scratch`) or the spare drive, one-character directory `t`. The feed
tests append ~400 1 KB entries and every append fsyncs the tape, the identity
sqlite and the index file plus its directory: 400 appends took 40.4 s on the
spare drive (101 ms each) and 0.68 s on tmpfs (1.7 ms each), and
`tests/test_feed.py` took 222 s against 6 s, both green. `suite_temp()` now
prefers `/dev/shm` when it is a mounted, writable tmpfs with at least 4 GiB free
(`RAM_TMP_MIN_FREE_BYTES`), then the scratch mount or spare drive, then the
environment default; `MISHE_TEST_TMPDIR` still overrides. The floor is there
because `/dev/shm` is RAM shared with live wake engines: on 2026-12-13 it was a
16 GB tmpfs on a 31 GB host with 21 GB available, and a delivery run that filled
it would fail other processes, not only itself (below the floor the fallback
only costs time). The suite's temp is one run's tree (a few hundred MB), and the
short path stays because it is part of every xdist worker's tmux socket name
(§10.49's `check_worker_tmpdir` bound is unchanged).

**Update (2026-12-17, commit `8cc899867`):** on this host the scratch mount and
`/var/tmp` are the same partition (`/dev/nvme1n1p1`), so the cargo target dir on
scratch stalled the guard's `/var/tmp` fsync probe and tripped containment
mid-check. `build_cache()` now skips a scratch or spare mount that shares the
guard probe's device and falls back to the site cache (`$SITE/cache/cargo-target`),
or `target-delivery-check` under the checkout when no site home is set.
`tests/conftest.py` also honours an explicit `TMPDIR` (which the delivery check
points at tmpfs) instead of moving the suite back to `/var/tmp`
(`e86603f94`).

**Update (2026-12-25, commit `cd58a2713`):** a suite killed at the 1500 s cap
never runs pytest's own session cleanup, so its tmpfs tree stayed charged to the
dead delivery cgroup and then reparented to `mishe-plants.slice`, pushing the
slice over `memory.high`: every later process throttled in
`mem_cgroup_handle_over_high` and the next check crawled to another timeout
(measured 2026-12-25: `rtail-plants.slice` 3.33G against a 3G high, PSI ~78%,
five leftover `pytest-N` trees totalling ~2.5G, four consecutive hurting checks).
`reclaim_stale_pytest_temps()` now removes, before the suite starts, any
`pytest-N` base temp tree under the suite temp that is not the `pytest-current`
symlink target and has no entry fresher than 600 s
(`STALE_PYTEST_TEMP_AGE_S`); each reclaimed name is written to stderr.
