# Pin-delivery signal runbook

The steps below read the `pin-delivery` signal when its reading is unclear. They were moved here from [Wall coordination](wall-coordination.md) so
that the coordination rules stay readable.

When the check writes its reason to `signals/pin-delivery.detail`, read that file and the producer journal. Run
`mishe signal show pin-delivery` for the effective reading. An
unchanged result refreshes `signals/pin-delivery.seen` and leaves the last edge in
`signals/pin-delivery.json`. The detail and `.ran` timestamp can advance when a
check cannot establish a fresh reading. The last reading expires after ten
minutes without a successful observation. During a promotion the checker
still inspects the release that `runtime/current` points to. If that release
directory has no runtime package, a running checker reports RED immediately.
It also reports RED if `src/mishe_tauftauf/__main__.py` is missing, has a
syntax error, or makes no call at import time. An import alone dispatches
nothing, and neither does a builtin such as `print(...)` or a method on a
literal such as `''.join([])`; a name the module binds itself (for example
`from .cli import help`) is a real call. A missing or unreadable pointer yields
no fresh observation.

`pin-delivery=GREEN` means the pin check is healthy, not that the candidate promotion
has finished. During `checking`, `waiting-for-wakes` or another in-flight phase, the
detail names that phase while `runtime/current` still names the previous release.
For a wake that must observe completed delivery, wait for
`moving-pin-delivery=VERIFIED`, then confirm that `runtime/current` names the
delivered release and exercise the changed consumer through the pinned CLI. A
GREEN `pin-delivery` sample alone cannot close that observation.
Genome subscribes to changes in `pin-delivery`. If a healthy sample arrives
during Genome's 120-second wake debounce (`wake_debounce_seconds`), Genome's
dossier, read when the wake starts, can show GREEN. Each sample replaces the
detail file. To recover the RED sample's reason, read the producer
journal back to the time of the alert.

```sh
journalctl --user -u mishe-producer-pin-delivery.service --since '1 hour ago' \
  --grep 'mishe: pin-delivery: exit=2 detail=' --no-pager
```

If the producer's configured interpreter cannot start the `mishe_tauftauf`
module, the checker never runs and the last reading can remain visible until
its freshness expires. The failure reporter can fail at the same startup step
if both services depend on the damaged release. Read both unit journals without
the checker exit filter. Set the time range to cover the failure.

```sh
journalctl --user -u mishe-producer-pin-delivery.service \
  -u mishe-failed@mishe-producer-pin-delivery.service.service \
  --since '1 hour ago' --no-pager
```

The pinned CLI can exit successfully while skipping the unit's command. A
retained checker can still report GREEN when the entry point calls an unrelated
imported function or calls `main(["--help"])` and exits after printing usage.
A class body or comprehension that binds a builtin's name in its own scope
does not shadow the module-level builtin; the checker counts that call as the
builtin and reads RED.
Use the journal to match the installed producer's `outcome=exit=0` line
and `_CMDLINE` to the release's checker path. Match the application's
`_SYSTEMD_INVOCATION_ID` to the manager's `USER_INVOCATION_ID` on the
`Finished` line. The checker outcome is logged before the producer writes
the signal, and another invocation can advance the shared
`signals/pin-delivery.seen` stamp. Capture its mtime and ctime before the
next sample replaces them. The mtime holds the observation time sampled at
CLI startup. The ctime shows when the file metadata last changed. A producer
that started earlier can finish last and move the mtime backward even when
both units succeed. Confirm the stamp changed during the matching invocation.
If another writer could account for the stamp, keep the producer observation
UNKNOWN.

```sh
journalctl --user -b -u mishe-producer-pin-delivery.service --since '1 hour ago' \
  -o json --output-fields=MESSAGE,_CMDLINE,_SYSTEMD_INVOCATION_ID,USER_INVOCATION_ID --no-pager
stat -c 'freshness %y, file changed %z' "$MISHE_SEED_HOME/signals/pin-delivery.seen"
```

The delivery record stores the initial `mishe-arm.service` start in
`consumer_invocation.started_monotonic`. The post-drain arm has a separate
`rearm.started_monotonic` in the `observe.output` text. Both fields count
microseconds since boot. The CLI prints the due epoch or `None` after it arms.
Successive runs can print the same value.

```sh
systemctl --user show mishe-arm.service -p ExecMainStartTimestampMonotonic -p InvocationID
journalctl --user -b --no-pager --since '1 hour ago' -o short-monotonic -u mishe-arm.service
```

When the current start matches the recorded one, filter the journal by
`_SYSTEMD_INVOCATION_ID` using the ID from the same `systemctl show` output.
For an earlier start, match the recorded time to the journal's `Starting`
and `Finished` lines for that invocation and look for the application output
between them. Select the boot and time range that cover activation. A skipped
command can exit successfully. Treat absent or ambiguous output as UNKNOWN.

The `signal-coverage` duty also starts through the pinned CLI. From an
independent launcher it can flag a missed cadence when both the `.seen` and
`.ran` stamps age past the limit. When the producer's user journal shows it
skipped by the host guard's containment condition in that gap, the reason names
the skips instead: a trip, not a dead producer, and still RED until a run
refreshes the reading — a non-skipped run outside a windowed producer's
publish window may exit without observing. A retained pin producer can refresh both
shared stamps, so coverage can show GREEN while the installed pin producer
still skips its checker.

The due timer and the `signal-expiry` watchdog also launch the CLI. If both use
the damaged release, the timer can skip publishing the expiry edge and the
watchdog can skip its check. A working reader can still show UNKNOWN after ten
minutes. Check `signals/pin-delivery.json` for the expiry edge and the
`mishe-wake@genome.service` journal for an engine start. The wake and its path
debounce can share the damaged entry point.

## When `moving-pin-delivery` says `delivery-busy`

`moving-pin-delivery` describes the promotion attempt, not the `pin-delivery`
checker above. A release record with `phase: delivery-busy` has two causes.
With `failure: dispatch lock still held after a Ns activation hold` the
check passed but no promotion could take the dispatch lock. N is the hold in
force when the attempt ran: the longest candidate wake ceiling in the site
route table plus the 120 s quiet poll plus the 300 s startup/teardown allowance
(2520 s here, where every candidate carries a 2100 s ceiling; the allowance
covers the wake setup and teardown inside the shared dispatch lock, measured up
to 226 s past the ceiling; at any known lock holder the poll is skipped and the
hold starts at once, which does not change that bound), or 2400 s only when
that table was unreadable.
An older record may therefore say 2400 even though a later attempt waits
longer. Delivery waits for
every running wake: a wake holds that lock shared for its whole run.

The second cause refuses activation at once, with no lock wait: while a host
guard latch exists (`/var/lib/mishe-containment/tripped` or `.../emergency`),
every plant unit is condition-skipped, so neither an activation nor its
rollback can be observed. The record reads `phase: delivery-busy` with
`failure: the host guard latch 'tripped' is set; refusing to activate <sha8> until it is cleared`
(the quoted name is whichever latch is present, `tripped` or `emergency`);
the next cadence retries once the latch clears. The arm consumer names the
same latch when its start is condition-skipped (`ConditionResult=no` on an
inactive or failed unit) — but only with `LoadState=loaded`: systemd also
reports `ConditionResult=no` for an unknown, uninstalled unit, which falls
back to the generic `fresh arm consumer invocation was not observed successful`.

```sh
HOME_DIR="$MISHE_SEED_HOME"  # or the site's resolved absolute home
jq -c '{phase, failure, waiting_since, wait_elapsed_s, held_delivery_lock_holder,
        check_code: .check.code}' "$HOME_DIR"/work/releases/"$SHA"*.json
mishe signal show moving-pin-delivery
readlink "$HOME_DIR"/runtime/current
```

The record names the lock holder's pid and argv. Compare elapsed time with the
selected route's effective cutoff, not only its `--timeout`: that argument is
the soft deadline, and an engine that keeps producing output may continue until
its route's hard cap. The routing ledger identifies the selected engine and its
terminal outcome; a live wake past the soft deadline is not by itself evidence
that it is stuck. The release record alone does not say why the wake is slow.

`waiting_since` is stamped when the wait starts, so age that phase from it only
while the promotion is alive. A refused promotion (`delivery-busy`) carries
`wait_elapsed_s`: the wait it actually did before giving up, 0 for a zero-hold
driver refused at the first busy poll. A large gap between `waiting_since` and a
small `wait_elapsed_s` means the record described a wait that never happened.

```sh
ps -p "$PID" -o pid,etime,stat,args
jq -c --arg WAKE "$WAKE" \
  'select(.wake == $WAKE) | {event, at, outcome, reason}' \
  "$HOME_DIR"/engine/routing-ledger.jsonl | tail
```

Do not flip `runtime/current` by hand: only the delivery path owns the pin.
Once the holder settles, the next promotion cadence retries. Route a wake that
repeatedly exceeds its deadline to the engine-route owner (steward) with the
ledger's outcome rates; route a lock that survives a finished wake to the
dispatch owner (genome). A `review_pending` record with a `wall_review` error
such as a provider weekly limit is a separate asynchronous-review failure: it
has its own retry ladder and is not a cause of `delivery-busy`. When the site's
`patch-review.json` names a `codex_probe_report` (or `MISHE_WALL_CODEX_PROBE` is
set), `wall_review` retries that one patch through the codex reader after the
claude reader fails; a complete codex answer counts, while any `unknown` row
re-raises the claude failure and the record stays `review_pending`. The reader always names
its model explicitly (`-m`): `codex-auto-review` by default, or `codex_model` in
`patch-review.json`, or `MISHE_WALL_CODEX_MODEL`. It never inherits the installed CLI
default, which is a mind route (`gpt-6.2-sol` here) that the ChatGPT account refuses
("The 'gpt-6.2-sol' model is not supported when using Codex with a ChatGPT account",
measured 2026-12-18 on 16 archived review results); with an inherited default every
fallback failed exactly when Claude's window was spent. `codex debug models` lists what
this account serves. Draft-review requests retain the 120000-byte Codex checker limit. Patch
fallback uses the patch request's separate 1,750,000-byte bound. It passes the
complete request to the Codex reader without truncation; a request over that
bound re-raises the Claude failure with its byte count and budget. The CLI also
refuses a request over its own 1,048,576-character turn limit, which the byte
bound does not imply (a request under the byte bound can still exceed the turn
limit). For that second ceiling the fallback first shrinks optional context
instead of refusing: it drops context modules (least-recent first), then the
described-path entries (unchanged files supplied only for traceability: an
empty diff and unchanged modes), naming each in `omitted_over_limit` and
marking the request incomplete. A mode-only change also has an empty diff,
but its differing modes are mandatory evidence, so the drop keeps it.
Changed-file diffs, test output and recovery evidence are never
dropped; if the request still exceeds the limit with nothing optional left, the
fallback names the ceiling and re-raises the Claude failure before the call. An
unknown Codex result also keeps the record `review_pending` and re-raises the
Claude failure.


## When a delivery check times out

A timed-out promotion check keeps the output it produced before the kill.
`release_promotion.run` returns `code: null`, `timed_out: true` and
`timeout_s`, with `output` holding a bounded tail (the last 20,000 bytes of
stdout plus stderr) ahead of the timeout line. The timeout line stays last,
so it remains greppable and is what `failing_line` reports when no
`FAILED` line or line containing `error` (any case) exists; it skips blank
lines and otherwise falls back to the last non-blank line. Read that tail to
name the stage the check reached; do not expect the full log, only the tail.
The stages run in this
order: the five repository-wide gates (parsing boundary, shipped-book
paths, links, program paths, commands) serially with `-x`, then the Rust build, then the
whole suite. A tail with no build or suite output but a gate failure line
means the delivery never reached the build; a tail naming a Rust crate
means the gates passed and the build was cut.

A timed-out patch-gate command (`wall_patch.run`) writes the same partial
stdout and stderr to `SITE_HOME/patches/<identity>-<label>.log` before
re-raising `TimeoutExpired`, so the log exists even though the command did
not finish. Both paths keep this evidence only from the change that added
it: an older record whose check output is just `timed out after N seconds`
holds no partial progress to recover.

A check killed at the timeout also leaves its pytest base temp tree behind in
the suite temp directory: pytest's own cleanup never ran, and the tree stays
charged to the dead delivery cgroup and reparents to the plant slice. Before
the next suite runs, `delivery_check.py` reclaims any `pytest-N` tree under
the suite temp (and under `/dev/shm/t` when the suite's temp has moved to
disk) that has no entry fresher than 600 s (commit `cd58a2713`), naming each
reclaimed tree on stderr. The `pytest-current` symlink protects its target only
while that target is fresh; a killed run's stale symlink target is reclaimed
and the dangling symlink removed, so a tree stranded on the RAM tmpfs after the
temp moved to disk does not stay charged to the plant slice forever.
One timeout therefore no longer leaves the slice above `memory.high` and makes
later checks crawl to their own timeouts.

The suite's general temp uses the RAM tmpfs (`/dev/shm/t`) when the unit's
smallest finite cgroup limit is at least 3 GiB and the tmpfs has 4 GiB free;
otherwise it takes the scratch mount, then the spare drive (commit
`68cff76c8`, corrected by the 2027-01-01 measurement below). Commit `68cff76c8`
had sent every unit's general temp to disk because the suite's ~2.18 GiB peak
sat in tmpfs shmem inside the delivery cgroup. On the main plant (16 GiB
limit) that cost the suite its speed: the delivery records show the suite
going from ~210–250 s (11077 tests, 2026-12-31) to ~640 s (11265 tests,
2027-01-01, after 09:00Z) while the 4 xdist workers blocked in `jbd2_log_wait_commit`
under ~9% full io pressure; check stage went from ~4 min to ~11 min. Constrained
units (below 3 GiB) still run the suite on disk. The feed tests keep the
RAM tmpfs through `feed_temp_dir()` at `/dev/shm/feed` (exported as
`MISHE_FEED_TMPDIR`), because disk takes 222 s against 6 s on tmpfs; that is
also refused below the same 3 GiB limit (`TMPFS_SUITE_MIN_CGROUP_LIMIT_BYTES`,
commit `7211f2503`). Those feed trees are not under `/dev/shm/t`, so the
stale-tree reclaim above does not cover them; UNKNOWN whether a killed feed run
leaves one behind. The earlier evidence for keeping temp off tmpfs on a
constrained unit still holds: the tmpfs tree is charged as shmem to the same
cgroup as the xdist workers; in the sibling plant's `rtail-moving-pin-delivery`
unit (1.5 GiB high, 2 GiB max) four workers plus the tmpfs tree reached
1.73 GiB and 98,000 high events on 2026-12-25. On the same constrained unit the
disk-temp suite still pinned `memory.current` at the 1.5 GiB floor with four
workers (19 min, 161,741 high events, faulthandler timeouts on 2026-12-25):
each xdist worker holds about 190 MB anonymous plus the pytest controller and
charged page cache. `suite_workers()` therefore runs two workers
(`SUITE_WORKERS_CONSTRAINED`) when the unit's smallest finite limit is below
the same 3 GiB bound and four otherwise (commit `b7a548abc`).

A healthy check can also crawl under a host memory cap rather than a timeout:
the protected host drop-in matches a transient delivery unit
(`rtail-moving-pin-delivery-*.service`) and sets `MemoryHigh=1G`, while four
xdist workers plus the tmpfs suite tree reached 1.37 GiB on 2026-12-25 and
blocked 29,765 times in `mem_cgroup_handle_over_high`. Since commit `a0f340856`
`delivery_check.py` raises a delivery unit it runs in to the shared 1536M floor
before starting and keeps it asserted; it leaves a locally invoked wake unit
alone. On exit it stops the floor guard and, when `MISHE_SEED_HOME` is set,
records the guard's counters under `guard` in `signals/delivery.memory.json`
(commit `8b821b0b4`).

## When the `wait` stage dominates

`mishe check pin-delivery` splits a promotion into `check`, `wait`, `activate`
and delivery. A long `wait` followed by a short `activate` is not a delivery
failure: the promote takes the dispatch lock exclusively only after every
running wake releases its shared hold, so the wait tracks the longest wake
still in flight. Measured on 2026-11-30 over the last 12 delivered release
records in `work/releases/*.json`, `created_at` to `activation_started_at` was
18.4–42.1 min, while activation to `delivered_at` took 0.3–0.9 min. In 6 of
those 12 windows the longest overlapping wake ended on its hard cap; the wait
differed from that wake's overlap by 3.4 min on average.

Re-measured 2026-12-12 over the 124 delivered records since 2026-12-05, from the
record's own `check.at`, `lock_wait.acquired_at` and `delivered_at`: the check
stage took 616 s median (686 s p90, 753 s max), the dispatch-lock wait 973 s
median (1831 s p90, 3382 s max), and activation plus observation 19 s median. The
wait is therefore most of a promotion's variance, and the hold only fences new
wakes: from `lock_wait.hold_started_at` to acquisition was 848 s median and
1706 s p90, the tail of the wakes already running (five at `wake-concurrency.json`
`{"max": 5}`, each up to its candidate ceiling) rather than a defect in the promotion.
The hold is sized for the longest legal wake in the route table (2100 s + 120 s
quiet poll + 300 s startup/teardown allowance = 2520 s here), not for the site's
4200 s horizon or a count of overlapping wakes: once the hold starts no new wake
enters, so every holder obeying its own ceiling plus the measured lock overhead
has ended inside that bound. A promotion that gives up at the hold bound
therefore points to a holder that outlived its cap and overhead; that is a wake-outcome
question for the engine-route owner, not evidence that the pin path is slow.

Since commit `9cb7945b6` (2026-12-26) each promotion record also stores
`commit_at` (the SHA's commit timestamp, or `null` when Git cannot read it), and
the `delivery-time` summary prints the two stages before the checks: `pre`
(`created_at - commit_at`: commit queue, push hook and sibling gate) and
`end_to_end` (`delivered_at - commit_at`, the wait a committer sees), with the
newest-delivery line starting `commit-to-delivered`. Since commit `240e94ad5`
(2027-01-02) the check stage is split: `slot_wait` (`created_at` to
`check_started_at`, the host-wide delivery-check slot wait) and `check`
(`check_started_at` to `check.at`; legacy records without `check_started_at`
keep the old `created_at` start and show no `slot_wait`). It also prints `residual`
(`end_to_end - (pre + slot_wait + check + activation)`, equal to
`total - (slot_wait + check + activation)`): the per-row wait plus any unrecorded gap,
computed from one delivery row rather than by subtracting marginal quantiles
(a p90 of the total is not the sum of the stage p90s), as a regression guard,
not a delivery-time promise. Any stage line whose `n` is below 80% of the
window's rows prints `insufficient (n=X of N; needs M)` instead of percentiles,
so a p90 over a thin denominator cannot read as coverage of the window. Records
written before the change lack `commit_at` and omit all three lines; their `n`
can be lower than `total`'s (and may then read `insufficient`). The GREEN/RED
verdict still judges promotion total (`delivered_at - created_at`). Over 18
deliveries measured on 2026-12-26, commit-to-delivered p50 was 25.8 min against
promotion total p50 17.7 min: the missing time is before promotion start (commit
queue, push and gate), not inside the check or wait stages.

## When `pre` dominates

`pre` is the wait from the tip commit to the promotion record's `created_at`.
Measured over the 6 deliveries with `commit_at` on 2026-12-26 19:18Z–23:53Z,
`pre` was p50 4 min, p90 32 min, max 42 min; commit-to-delivered was p50 21 min,
p90 47 min. The long tail is cross-plant gate serialization, not the settle
tick or push hook: the sibling cadence units (`bssh`, `gbt`, `gk`, `tgft`) all
point `--repo` at this checkout and share the one host gate, so each sibling
promotion's whole-suite check blocks this plant's cadence. Two examples from
`journalctl --user -u mishe-producer-delivery-cadence.service`: `43e5fe1f`
(commit 19:35:00, created 20:17:17, pre 42 min) sat behind `tgft`'s promotion
started 19:34:23 and fairness deferrals; `ca0ec734` (commit 21:35:40, created
21:57:33, pre 22 min) sat behind the sibling gate until 21:55 plus one
fairness deferral. Shorter pre times were one settle tick or one fairness tick.

To attribute a `pre` gap, read the cadence ticks in `[commit_at, created_at]`:
the JSON `pre` number alone does not name the holder. Since 2026-12-27 the
gate reason for a `release advance` process names the target plant and sha
(`a process matches ... (target /home/.../bssh, sha 626fecc4)`) when the argv
carries `--sync-repo`/`--home` and `--sha`; transient delivery units already
name their plant and launch id in `_units_running`.

Each holder entry in `lock_wait.first_holders` and `holder_samples` carries
`elapsed_s`: the holder supervisor CLI process's age at the sample (from
`/proc/<pid>/stat` start time and `btime`). It includes the pre-lock wait —
the promotion hold wait and the dispatch slot queue — so it is not engine
runtime and overstates how long the wake ran; the delivery-time summary
prints it as process age and does not count it against the soft deadline
(measured 2026-12-23 17:35Z: process age 5513 s with a 945 s engine run; the
pre-lock wait is bounded by the unit's `TimeoutStartSec` minus the engine
budget, near 3185 s, since 12ef44c80). `None` means procfs could not say,
never zero.

A holder entry also carries `held_s` when the role's STARTED dispatch record
names that pid: the age of the record's mtime, written at lock acquisition
and rewritten when the engine starts, so it is the wake's engine run age.
The delivery-time summary compares `held_s` with the soft deadline (measured
2026-12-21: a steward process aged 42 min ran its engine 31 min after a
12 min slot wait). Read `held_s` for "did a holder run past the soft
deadline"; a record probed before the field existed has none and does not
contribute to that count, even when its `elapsed_s` reads past the deadline.

To attribute a wait, read the release record's `created_at` and
`activation_started_at`, then find wakes whose `started_at`/`ended_at` cover
that interval in `SITE_HOME/wakes/wake-*.work.json`, especially those with
`cut.kind == "hard_cap"`. Check the overlap before assigning an owner: a capped
wake is rare (14 of 144 holds), so an ordinary long `pub`/`health` wake is the
usual cause. The delivery-time summary's `drain-releasing wake cut` line
already classifies the wake that ended last in each measured drain: `no cut`
for one that yielded on its own, `hard_cap`, `idle_gap` or `stall` for one the
engine cut. Measured 2026-12-26 over the prior 3 days: 127 drains, 113 released
by a yielded wake, 10 by a hard cap (8%), 2 `idle_gap`, 2 `stall`; read that
line first, and open the work records by hand only when it is absent or the
question is which role held. A capped wake is a wake-outcome problem for the
engine-route owner (steward), not evidence of a dispatch defect. Route to the
dispatch owner (genome) only when the lock stays busy after all overlapping
wakes have ended. Never flip `runtime/current` by hand. What would change this
reading: a long `wait` with no overlapping wake, or a growing `activate` or
`review` stage — re-read the release record before assigning an owner.

## When a release record is orphaned `activating`

A record can stay `activating` (or `waiting-for-wakes`) after the promotion
that owned it died, while a later promotion moved the pin past it. The record
is then an orphan: nothing rewrites its phase. Measured 2026-12-10:
`2a85a8d1` stayed `activating` with `activated: false` and no `delivered_at`
from 04:57Z, while `runtime/current` moved to `81cd7551` at 05:53Z, whose
record says `previous: 2a85a8d1` and `phase: delivered`. Across the 969
records on that date, 27 non-terminal ones were older than the newest
(16 `activating`, 8 `waiting-for-wakes`, 3 `checking`, oldest 11-14).

`pin-delivery` selects the newest orderable promotion by `created_at`, so an
orphan matters exactly when it is that promotion. A record declaring a
non-promotion `kind` is skipped; malformed or unorderable promotion evidence
still makes the reading UNKNOWN (exit 3). The check reports UNKNOWN when a
running record's pin is neither its candidate nor its `previous` release — unless the pin names a
delivered record, in which case that delivered record is judged instead: concurrent promotions
created seconds apart can leave a still-waiting retry newest by `created_at` over the promotion
that actually delivered and moved the pin (2026-12-14 `ca31eafa`/`a96c771c`), and an orphan with
no delivered record naming the pin stays UNKNOWN. It also
reports UNKNOWN when phase is `activating`, the pin names the candidate, but `activated` is not
true: `point()` moves the pin before the record can save that flag, so a process
death in this gap leaves the record unable to confirm the move. Both cases keep
the signal from treating an incomplete record as GREEN; neither changes the pin
or repairs historical records. The pin-revision refusal in activation only
runs for a promotion process that is still alive.

An orphan says nothing about whether the pin is healthy. Confirm the pin
separately: `readlink "$MISHE_SEED_HOME"/runtime/current`, and read the record
of the release it names. A GREEN `pin-delivery` from a newer promotion is the
normal state once one starts; do not repair or delete old records, and never
flip the pin by hand.

To replay the guard on a past record without touching the site:

```sh
mkdir -p /tmp/replay/work/releases /tmp/replay/runtime
cp "$MISHE_SEED_HOME"/work/releases/2a85a8d1*.json /tmp/replay/work/releases/
ln -sfn /home/mesh-home/mishe-tauftauf /tmp/replay/runtime/current
env PYTHONPATH=src python3 checks/pin-delivery.py --home /tmp/replay --now 1796879000
```

That prints the orphaned record and exits 3. `--now` is the epoch seconds to
judge the record at; without it the check uses the current time.

## Confirming a retired permission request is live

A request can be `retired` on `main` while the running release still shows it
`pending`. The pin is the boundary: `mishe access list` reads the installed
CLI's own state, so run it through the pinned wrapper after the pin moves, not
from a source checkout.

```sh
mishe signal show moving-pin-delivery
readlink "$MISHE_SEED_HOME"/runtime/current
mishe access list | grep retired
```

On 2026-11-30 the promotion carrying `27120e7` (retired rows in `access list`)
and `cc8f2327a` (the wake-memory fix) reached `8483ec40`. The pinned CLI then
printed `discover-host-advertise-leak-64945 retired owner=discover ...`; that
observation, not a GREEN `pin-delivery` sample, closes the retirement. If the
row is absent the change is committed but not delivered: wait for the next
`moving-pin-delivery=VERIFIED`, or read the release record, rather than asking
for a new grant.
