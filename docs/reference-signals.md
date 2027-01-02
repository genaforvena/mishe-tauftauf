# The built-in signals

The exact rule, for when you need it. The plain picture is in [Mesh](mesh.md#signals-and-recovery).

The built-in signals are easy to misread from their names alone:

- `dispatch` (a wake's recorded start, defined under [minds and wakes](mesh.md#minds-and-wakes)) is RED when a wake stays open beyond the greater of the
  configured *hard cap* (the absolute ceiling on a run's length) and *soft deadline* (the time the engine is asked to finish by), plus five minutes of
  grace. `engine/routes.json` is the site's per-role table of the engines and models a wake may run on. Each route may carry its own `hard_timeout_s`;
  a wake's candidate cap is the smaller of that and the table's top-level
  `hard_timeout_s`, but it only extends a run past the soft deadline when it is
  itself above that deadline — at or below it there is no hard cap and the run
  is cut at the soft deadline (see [reference turns](reference-turns.md)). The
  detector reads only the top-level value, because it
  bounds every route; an open wake inside the bound is GREEN.
- `blocked-starts` measures what an open dispatch costs when a start is barred by its
  key (since 2026-12-12 an open record bars only its own role's next dispatch and any
  start reusing its key, not every other role — see [reference turns](reference-turns.md)): RED names the role whose
  stale open record (open, and the role not
  running) refused the most peer wake starts in the last two hours. Those starts are recorded as `blocked` rows in `decision-log/wake-gate.jsonl`,
  written by the wake before it does anything else, so repeated key clashes show as wasted slots rather than only as an
  aged record. The record's own age is the `dispatch` signal's finding; this one counts the peers' lost starts. UNKNOWN when the log cannot be read.
- `ci` is the GitHub Actions result for the remote commit: fail is RED
  with its cause, a direct pass is GREEN with none. While the newest run
  is still pending, the newest finished run decides and carries its cause
  either way — a fallback pass reads GREEN with `run N pass for
  <older-sha> …` naming the finished run and the newer pending commit
  behind it, so a bare GREEN never looks like a verdict on HEAD
  (2026-12-15: `ci` read GREEN for `2031b14b3` while nine newer commits
  had no verdict, and nothing recorded that the pass was old); a fallback
  failure is RED with the same cause. If no run has finished yet, the
  standing result stays. The workflow now runs one
  run per ref at a time and queues a newer push behind it instead of cancelling it (2026-12-13), so a
  finished verdict lands near HEAD; older never-started runs are dropped, not cancelled. A run that was
  cancelled anyway (a manual cancel, or a run queued before the change) carries no verdict, so `cancelled`
  reads as pending, never as a failure or a pass: a commit whose runs are all cancelled reads pending, a
  cancelled row beside a real pass does not block it, and beside a real failure it still fails.
- `tape-lock` is RED only when the plant-wide tape lock (`.seed.lock`) cannot be taken across every attempt in one check. A lock held briefly by a
  writer is GREEN.
- `delivery-requests` is RED while a delivery admission (the record that lets one exact delivery request run, held by the process doing it, and
  distinct from a human hold) outlives its owner or a request is UNKNOWN. Otherwise it is GREEN.
- `memory-samples` appends one store row per reading it can take, every three minutes: memory pressure (the kernel's Pressure Stall Information (PSI),
  avg10), anonymous memory (the memory programs hold themselves, not file or kernel memory), charged memory (page cache plus kernel slab, the kernel's
  own memory, from `/proc/meminfo`), the largest-resident process (its RSS in KiB, with `pid:<pid>:<name>` as the record's source, so a pressure spike
  can be attributed to who holds the memory) and the current and peak memory of the plant's tmux scope (the systemd group that holds the inner tmux
  server, a terminal multiplexer described under [roles and live views](mesh.md#roles-and-live-views); its hard `MemoryMax` bounds that group). A reading that
  cannot be taken writes no row, and when none can be taken the signal is UNKNOWN. Nothing is carried forward from an older sample.
- `footprint` shows the latest anonymous memory, charged memory and pressure samples from the last 15 minutes side by side. If any one of the three is
  missing it is UNKNOWN, not the value of an older sample.
- `repo-change` reports the newest commit and the docs that may describe its changed paths; it wakes Docs. Separate readings wake Pub (the publication
  role, listed in [Roles](roles.md)) for changes outside docs, tests and checks, and System 1 (the `system1` role, which judges the residual that
  deterministic System 0 rules cannot settle) for changes to source, tools or duties. While fresh budget
  evidence shows the RouterAI decision rung unfunded (balance below 0.1), the System 1 reading is held: it
  is not refreshed, ages out to UNKNOWN, and the first funded run wakes System 1 once with the newest code
  commit; missing or stale budget evidence publishes normally. `signal-coverage` does not call that aged
  held reading a missed cadence: with fresh budget evidence below the minimum it counts the reading OK with a
  note; missing or non-fresh budget keeps it RED. The exact routing rules, and what each System level is, are in
  [Decision rungs](decision-rungs.md). A failed read is UNKNOWN with its cause, never GREEN.
- `silent-sources` names every declared source that went quiet: a registered signal or generated
  `mishe-*` unit whose last observation or journal activity is older than its bound (a signal's
  `max_age`, a unit's timer cadence or 24 h) is listed with its age, owner and, when the producer
  still runs, the fact that the input is missing, not the producer. A source's last observation is
  the newer of its freshness stamp (`signals/NAME.seen`) and its reading's own `observed_at`: a
  producer that declares its input UNKNOWN on purpose leaves the stamp alone (a failure is not
  fresh evidence), so judging by the stamp alone would overstate the silence, and when the two
  disagree the cause says so. A RED or UNKNOWN reading unanswered for three days with no
  unexpired disposition becomes a cause of its own, and past seven days it names the operator
  escalation. It is UNKNOWN, never GREEN, when the registry is unreadable.
  While its silent rows each carry a known disposition, health also records a known disposition on
  `silent-sources` itself and renews it before the earliest row deadline: `signal-coverage` reads
  that answer for an unchanged RED past its ignored bound, so a lapse (2026-12-20 14:46:53Z, during
  an active wake and a promotion hold) turned `signal-coverage` RED until health renewed it at 15:09Z.
- `disk-budget` is GREEN while the disks Mishe needs have room and what it owns is within its limits. Every *producer* run (a timer-run command that
  writes its file) reclaims unreferenced release worktrees beyond the newest eight, well before the tree reaches 2 GiB; that ceiling is a RED alarm,
  not the reclaim trigger. A pending review normally protects its tree, but a dead lane
  does not: an exhausted ladder, a `blocked: payment` record, or a
  `blocked: oversize` record (or an oversize error not yet marked) frees its tree for the reclaim,
  because the blocked lane arms no rung until a delivered request-builder change re-probes it;
  the review re-materialises it from Git when a probe or a smaller release runs it
  (2026-12-15: 87 trees held
  3.50 GiB, two of them oversize). When releases alone breach the ceiling, the RED reason gives the
  count of dirty spares beyond keep=8, the oldest spare's SHA prefix and age, and where to land
  or discard its preserved patch before pruning, and names the releases still held for a
  scheduled review rung. Only a clean spare set with no review hold reads "pruned beyond
  keep=8".
  An unreadable disk or size makes it UNKNOWN, never GREEN.
- `sense.repo.release-retention` is the discovery scan's own view of the same store, and its
  byte ceiling is read differently: the 2 GiB limit is summed over the *reclaimable*
  worktrees alone — unreferenced trees, not live ones and not trees held for a pending
  review (the prune protects those, so counting them would report drift it can never act
  on; since 2026-12-15). Legacy non-worktree entries are named separately and never
  counted. So a store can read GREEN here while `disk-budget` above is RED on the
  whole-tree total: on 2026-12-15 the store was 3.61 GiB with 3.34 GiB held-or-live,
  0.23 GiB reclaimable and 0.04 GiB legacy. Either reading is UNKNOWN when a tree it
  must count cannot be read, never GREEN.
  A drift notice is keyed on the condition counts (`worktrees`, `live`, `reclaimable`,
  `held`, `legacy`, `kept`, `over`) and the `reasons`, not the humanized `oldest` age, the
  rolling `created7d` count or the raw byte total, which stay in the stored sample; so an
  aging reading does not re-list the same drift on every scan, while a move in the over
  set or reasons still notifies (2026-12-27).
- `sense.disk.trend` estimates the change in free space from retained disk samples. `drain` is
  the net rate: positive means free space was consumed, negative means it grew. The `consume`
  and `reclaim` rates expose the two sides that can cancel in that net; they use the same
  seven-day anchor when that window is available, and `consume - reclaim` equals `drain`.
  When no configured slope window fits the retained history, both use the whole retained
  span. If neither case has two samples over time, the gross rates stay unknown rather than
  treating an absent leg as zero.
- `sense.runtime.stale-resident-code` names resident processes still running code from a
  superseded release: moving the pin does not restart a long-lived consumer, so on
  2026-12-14 the audio listener kept a pre-normalization worker for hours after the pin
  passed the fix. The listener now re-execs onto the pinned copy itself within one
  status tick (30 s) of a byte change ([audio listener](reference-audio-listener.md)),
  so a listener resident is expected to read current; any other long-lived consumer still
  keeps the code it started from. The reading walks process cmdlines (and, where argv names no release,
  working directories) for `releases/<sha>/<path>` references to a sha other than the
  pin and compares each file's bytes with the pin's copy (the same content test the
  outer-pane check uses), so an unchanged promotion never reads as drift.
  A resident whose cmdline names no release is read through its working directory instead:
  a shell loop sitting in an old release and running `python3 tools/x.py` names the release
  only there, and that gap read `verified` while a stale tmux view held changed bytes
  (2026-12-14 17:59Z). Only refs under this site's own releases root count: another
  site on the same host has its own releases with overlapping shas, and reading its
  resident against this site's files made the reading UNKNOWN on 2026-12-15
  (finest-tunes' `delivery_check.py` under a release sha this site never promoted).
  Processes naming the pin or `runtime/current`, a working directory outside any
  release or in another site's release, and processes running no script are not
  residents of a release of this site. Any stale resident reads `drift`; an unreadable
  pin, release root, process table, cwd of a script-running process or compared file
  reads UNKNOWN, never a clean count.
- `sense.runtime.drift-across-sites` judges that no unit under a Mishe slice
  mixes site homes. It reads each unit's declared homes (from its
  `ExecStart`/`WorkingDirectory`) together with its live processes' homes
  (working directory and argv). A unit naming more than one site home reads
  `drift`, as does a unit whose homes never include this plant's site home —
  a foreign-site service placed in this plant's slice — except for four
  authorized service/immediate-slice pairs:
  `android-body-perception.service`, `android-body-rendezvous.service` and
  `android-body-usb.service` in `mishe-plants-android.slice`, and
  `light-cycle-monitor.service` in
  `mishe-plants.slice`. The same service in any other immediate slice is
  drift again, and the line names both slices (`expected … found …`) so a
  moved unit is not read as a newly foreign one; the exception never covers
  a unit spanning sites. A unit
  naming no site home is not attributable and is left out; when nothing is
  attributable, the mapping is empty, or a unit cannot be read (and no drift
  fact already exists), the reading is UNKNOWN, never verified.

These are *reading* signals: a check measures something and writes what it found. A signal can
also carry a *state* someone sets, such as `budget`, or `failed-UNIT`, which a failed unit's
`OnFailure` report writes. Health clears a failed-unit state only after repairing the cause and
observing the check recover; an enabled unit alone does not establish that its work succeeds. The
failed signal's one subscriber is its unit's current resolver, reconciled on every failure report
and on the recovery sweep (2026-12-15), so re-pointing the duty in `duties.json`/`resolvers.json`
moves the routing — including a record currently GREEN — instead of leaving the signal named for
the old resolver. The
sweep that observes recovery follows the unit, not its name: a RED `failed-UNIT` turns GREEN on a
clean exit after the RED reading, while a unit that stays active clears only when `Type=simple` (a
long-running service that never exits) has been up for ten stable minutes. A oneshot unit is never
cleared for staying active, whatever its name: a wake or a producer run is oneshot and proves
success only by exiting cleanly, so another plant's `tgft-wake@trainer.service` cannot be read as a
healthy service while it keeps failing (2026-12-11).

Systemd reads a nonzero exit as a failure even when it is a bounded service's documented normal
end. `Restart=always` still restarts after a clean exit, but `OnFailure=` fires only on a real
fault. `light-cycle-monitor.service` (bounded `--max-polls 3300`; prints `NO_RESUMPTION` and
returns 1) tripped `failed-light-cycle-monitor-service` RED at 2026-12-24 08:02:38Z after its
first natural exhaustion under the failure report; its drop-in declares `SuccessExitStatus=1`,
so that normal end reads as success while the 30 s restart continues. A bounded service whose
normal end uses a nonzero status needs the same declaration in its unit or drop-in.

The `wake_on` entry in a signal's registration says which changes wake its role: `change`
(the default) wakes on any new revision, while `state` is for a reading whose value drifts
with every sample, so the role is woken only on an actionable reading — a not-OK reading
(stale or unreadable) or a fresh RED/UNKNOWN verdict. A fresh GREEN on a `state` signal
does not wake. `note` wakes only on a not-OK reading (silence, expiry or a failed read) and
never on a GREEN/RED verdict flip, for a watch whose fires are the common state rather than
a fault (`root-fs-band`); its RED is still recorded and shown, and `signal-coverage` counts
it as a note rather than an unattended or ignored fault. Inside a signal's reoffer, a
repeated actionable reading is damped instead
of waking again: for a `state` signal the verdict word is what must repeat, so the large-load
gate's flapping RED is one condition to consult even though each RED carries a new host-I/O
measurement; an UNKNOWN reading stores no value, so it is compared by its state word and
counts as the same unresolved condition as the RED it interrupted, whichever came first (2026-12-14). A `change`
signal keeps the stricter rule, where the same verdict with a new reason is a new fault and
owes, and a GREEN recovery still wakes its resolver. A resolver
can also answer a `state` signal for its whole verdict, not one incident, by recording
`--coverage verdict` on a known disposition: repeats of that word are then damped until the
answer expires, including a same-word RED whose measurement got worse, while a new word, a
recovery edge and an expired answer still owe (see [Wall coordination](wall-coordination.md)).
`signal-coverage` honours that same answer in both its unattended-red and ignored-reading checks:
an active verdict-coverage known disposition counts for a same-word repeated RED even after a
new RED turn, so the coverage signal's own edge cannot wake the owner and defeat the damping.
`gpu-free`
is registered `state` for the same reason (2026-12-12): its reason is a new free-MiB/pid
measurement on each flap of an on-demand holder, and 17 of the last 40 operator wakes were
woken on it alone; the composite gate being damped did not help while its component still
woke on every new reason. A first RED and a stale/unreadable reading still wake; a fresh
GREEN does not.

Other declared duties also publish signals. For example, `next-due-armed` is
RED when the scheduler's single next-due timer is missing, or when
`SITE_HOME/units-installed` is: a `mishe sync` that talked to systemd and enabled
the triggers writes that marker, and an uninstall or a plain `--no-enable` sync
removes it. A sync that does not talk to systemd leaves the marker alone, and a
promotion's internal `--no-enable` sync preserves and restores it, so a delivery
does not make this signal RED. Without it the scheduler only records the due time
in `next-due.json` and arms no timer. It is UNKNOWN when
its check cannot decide: when `next-due.lock` is still held after a 60-second
wait (plus its one 20-second retry), a wedged holder shows as UNKNOWN instead of
blocking arming until the unit start timeout. It is also UNKNOWN for a few seconds after the due time has
passed, until the re-arm becomes visible.

This plant also declares two site-specific readings for load headroom (site-specific
meaning declared here in `duties.json`, not built into the program):

`host-load-headroom` answers whether the host has room for one more large load
(a GPU model or a local engine). `checks/host-load-tripwire.py` reads
`/proc/meminfo` and `/proc/pressure/io` and `/proc/pressure/memory`: RED when
`MemAvailable` (the kernel's estimate of memory available to new work without
swapping) is below 12 GB, IO PSI `some avg10` is above 15 (the percentage of
the last ten seconds when at least one task was stalled waiting for I/O), or memory PSI
`some avg10` is at or above 10 (stalled on memory reclaim; added 2026-12-11 after a
Qwen4 load reached 10.05 with 3.9 GB available). The line prints `avg60`
beside each PSI `avg10` but only `avg10` decides the verdict: `avg10` is a
ten-second half-life average, so it lingers after the load stops and misses a
two-second spike, while `avg60` far below it means a fading burst and `avg60`
near or above it means pressure still holding or rising. A reading it cannot take is
UNKNOWN, never GREEN, and a crossed limit stays RED even when memory PSI is the
unreadable one. A PSI trip with `MemAvailable` still at or above 12 GB is a
reclaim/IO burst (wake fan-out over a cgroup `MemoryHigh`, measured 2026-12-12:
RED samples all had 17 GB or more free). It is debounced: the first consecutive
pressure-only reading prints `GREEN burst (pressure-only, 1/2 runs):` and stays
GREEN; a second consecutive one is RED, printing
`RED pressure-only (headroom intact):`. "Consecutive" is bounded by time: a
retained row more than five minutes before this run — or two retained rows
further apart than that — does not count as the prior run, so after a
producer outage the first fresh reading starts a new run instead of
inheriting the stale tail. A memory-only RED (no headroom or IO trip)
instead reads GREEN `neighbour-memory-only (<leaf>):` when one fresh cgroup
read confirms this plant's own slice present and below the 10 limit while a
slice outside it stalls at or above it, with `MemAvailable` still at or
above 12 GB and IO quiet; any gap (no read, own slice hot or missing, no hot
neighbour) leaves the host verdict unchanged, and the retained row still
records the raw host reading. On 2026-12-14 host PSI ran 30–48 for fourteen
minutes with 20+ GB available while `mishe-plants.slice` read 0 and
`gk-wake@oracle` stalled in `gk.slice`, and both gates stayed RED on a stall
our slice never felt. The retained sample still records the
raw reading, so the interval gate is unaffected. If this run's pressure-only
RED sample cannot be retained, the RED stays immediate: without a recorded
sample there is no history to safely soften against. Measured 2026-12-13
(159 rows, 6 h): 34 pressure-only samples in 21 runs, 13 singletons, and
`MemAvailable` never below the floor — the old rule woke Health for 13 sub-
two-minute bursts every 6 h (one was a peer wake's repo-wide grep, gone within
90 s) while the two-run rule still REDs 12 samples in 8 sustained runs, at most
one 120 s tick later. A low-`MemAvailable` RED and UNKNOWN stay immediate. The
12 GB floor is one
RTX 3060's VRAM: a model that fits in VRAM still places experts and context in
host RAM. Both guard trips of the Qwen trial happened at 8.6 GB available, which
the earlier 6 GB floor passed, and an idle host keeps 17 GB or more.
A low-available RED stays immediate. When the retained sample has them, the
interval line includes anonymous memory and swap used; older rows omit fields
they predate, so the line makes no guess. Unreadable headroom is UNKNOWN, not
RED. When the initial reading is RED and a process sample is
available, it samples per-process block I/O from `/proc/<pid>/io` for a few
seconds, then re-reads pressure to decide whether RED still holds. It names the
top process by read plus write bytes (a writer counts, not only a reader), then
sums those bytes per systemd unit from
`/proc/<pid>/cgroup` and names the top units when more than one moved by 1 MB or
more, because a service's workers together are what a person can stop or move.
When I/O PSI itself is above its limit, the printed line also appends the I/O
holder units (`; io <unit> <MB> MB, ...`, up to three units that each moved at
least 1 MB; a single holder is named too). When a unit's own grep or rg
children moved at least 1 MB scanning a path, its entry carries
`[grep-scan: path]` or, when the scan reads the site home, `[site-home scan:
path]` — a recursive grep or rg with no path token searches the scanner's
current directory and is named as `.`; a path inside the site home, or a
parent directory such as the checkout root
that contains it unless the command excludes the site-home directory name
(`grep --exclude-dir`, or an rg `-g`/`--glob` pattern starting with `!`; a
positive rg glob is an include filter and still walks the site home) — followed
by the searched tree's
file count and size when the breadth measure is available.
Both names are candidates, not proof of cause. `host-load-headroom`'s duty
declaration in `duties.json` sets a two-minute
period and five-minute `max_age`; [the duty reference](operating.md#changing-the-plant)
explains those fields. A stopped producer therefore reads UNKNOWN rather than
passing, and Health is its resolver.

One reading is only a moment, and loading a model is a commitment for tens of
minutes, so a second reading judges a retained interval:
`host-load-interval` (`checks/host-load-interval.py`, every five minutes) reads
the samples `host-load-headroom` appends to `health/host-load-samples.jsonl`
(six hours kept) and is GREEN only when they cover 30 continuous minutes ending
within five minutes of now, the retained series reaches the window start (a file
that begins inside the window never observed its beginning, so it is UNKNOWN
however gap-free it looks; a leading hole in an older file is a gap like any
other), with no gap above five minutes, every sample
`MemAvailable` at or above 12 GB, the window MEDIAN of IO PSI `some avg10` at
or below 15, and the window MEDIAN of memory PSI `some avg10` below 10. Both
PSI readings are judged on the median because one ten-second burst is not a
30-minute stretch: over the six hours kept on 2026-12-12 evening memory PSI was
at or above 10 in a third of the samples (nine bursts) while `MemAvailable`
never fell below 17.5 GB and it is uncorrelated with headroom or IO, and IO
PSI was above 15 in 30 samples in runs of at most five (concurrent wake I/O
across plants) while no window median exceeded 15; replaying that file, the
per-sample IO rule left 26 GREEN windows of 148 where both-medians leaves 97,
the rest RED on the memory median. `MemAvailable` keeps its per-sample limit:
one sample below 12 GB is a host that is actually short. A gap, a torn
line (not valid JSON, or a reading that is not a number, as a half-written or
misquoted sample is), an unreadable reading, a file that begins inside the
window, or a missing or stale file is
UNKNOWN, never GREEN; a gap (or a short leading span) whose span a containment
trip covers names that trip (`; containment trip HH:MM:SSZ (<reason>) covers
the gap`, from the guard's live `tripped` latch or its `tripped-<ns>.json`
archives in `/var/lib/mishe-containment`, judged against the window start for
the leading span), so a guard stop is not rediscovered by hand; a sample below
the `MemAvailable` limit is RED, as is a window whose median IO PSI is above 15 or
whose median memory PSI is at or above 10, or a window with more than five
consecutive samples at a PSI
trip level: IO above 15, memory at or above 10 (the same comparisons as the
moment reading, pinned in `tests/test_host_load_interval.py`), where one
sample below its level breaks the run — five high, one quiet, five high is
not a run of ten. That last guard is there because a median is a
50 % step, not a burst filter: a window holds about 14 samples, and measured on
the retained series the median crossed exactly at half the samples high (the
largest such fraction among GREEN windows was 0.50, the smallest among RED
0.50), so a six-sample run (about 15 minutes) rode under it. So a fresh GREEN
the line names the slice holding the pressure (`; pressure in <slice> (its share
of psystem <n>)`, from the holders recorded in the run's last sample) so the
reader knows whose reclaim to look at, and appends the hottest leaf unit at
the limit (`; hottest unit <unit> memPSI <n>`, from the `units` segment the
tripwire records beside `slices` since 2026-12-14 — on 2026-12-14 09:21Z the
slice alone named only the parent `mishe-plants.slice` while
`mishe-wake@discover` carried PSI 23–85 inside it); an IO run stays
unattributed because wake I/O is spread across plants. Health resolves it too.
When the RED stands because our slice was hot, the line also names its own
reading and sample (`; our slice mishe-plants.slice <n> at <time>`, the highest
own-slice reading in the window): the exit only refuses because of it, so a
line naming just the neighbour would read as "not us" (2026-12-14 20:08Z:
median 21.65, `gk.slice` 89.51 named, our slice 12.48 two minutes later).

`host-absence` (`checks/host-absence.py`, every five minutes) reads the
journal's boot list and reports RED when the host was absent longer than
10 minutes and that absence ended (the next boot began) within the last 24 hours.
It checks every boot transition, not only the latest pair, so a later reboot
does not hide a long absence still inside the 24-hour window; when several
qualify it names the most recent. The gap is the previous boot's last journal
entry to the next boot's first entry; the previous boot's tail says whether it
ended in a clean poweroff, reboot or shutdown or has no clean shutdown record
(crash or power loss). A suspension keeps the same boot id and leaves no boot
transition, so the check also differences `CLOCK_BOOTTIME` (includes suspend)
against `CLOCK_MONOTONIC` (excludes it); the increase since the previous check
is written to `SITE_HOME/recovery/host-absence-suspend.json` with the last long
gap and when its resume was observed, and an increase over 10 minutes is RED
for 24 hours like a boot gap. UNKNOWN when the boot list is unreadable, holds
no earlier boot, or suspend time is not measurable. Added 2027-01-01 after a
171-minute clean power-key poweroff (00:38:16–03:29:37Z) stalled delivery for
3.6 hours with no signal; only a retrospective delivery-time split found it.
Health resolves it.

`host-psi-interval` (`checks/host-psi-interval.py`, every five minutes, health
resolver) reads the last 4096 rows of `recovery/host-samples.jsonl` and computes
the exact memory PSI stall fraction over each tick from the cumulative `total`
counters `host_capacity.observe()` records beside avg60 (`memory_full_total_us`,
`memory_some_total_us`): `(total_now - total_prev) / ((checked_at_now -
checked_at_prev) * 1e6) * 100`. The kernel exports `total` for exactly this —
short stalls the 60-second average dilutes. It is RED when an interval
`memory_full` in the last 24 h reaches `decide()`'s own 5% cut while avg60
`memory_full` stayed below 5 at both the tick before the interval and its ending
row (an interval that starts with avg60 already at the cut is the tail of
pressure `decide()` already flagged, not a miss), naming the tick and the
interval `some` fraction; the `some` fraction is reported for calibration, with no `some`
threshold set. The 24 h window matches the filesystem stall detectors: one
transient stall stays visible for a day and then ages out, instead of holding
the signal RED for the ~6-day 4096-row tail; the tail is read to bound file I/O,
not as the judgement window. UNKNOWN when the newest row is stale (`> 600 s`),
torn, lacks valid totals, or no usable interval exists; a counter reset or a gap
over 600 s is skipped as missing evidence, never GREEN and never RED. Each RED
declares an event identity from the newest hit's sample tick, so a new hit under
an existing 24 h RED moves the revision and wakes subscribers instead of staying
hidden behind the first hit's RED. Added 2026-12-27 after the cumulative totals
landed, so the replay is a continuing observation rather than a one-off check.

A memory RED (median or run) instead reads GREEN `neighbour-memory-only
(<leaf>)` when every hot sample's holders `slices` hint names a non-own
slice at or above the limit while our own slice is present below it; a hot sample
with no usable hint, our slice hot in any hot sample, or our slice absent
from the hint leaves the RED standing. Absence is not quiet: the producer
lists slices hottest-first and caps the list at 64, so a near-zero own slice
can be truncated away (2026-12-15). Headroom REDs never take this exit, and
raw host readings stay in the retained samples either way. Older rows
predate the hint and so never flip.

An IO RED takes the same neighbour exit on its own segment: beside an IO trip
the sample also records each slice's `io.pressure` `some avg10`
(`slices-io <path> <value>, ...`, added 2026-12-14 after host IO PSI read 32
with 22 GB free while the holders were our own wake I/O and gk's renders), and
the interval verdict reads GREEN `neighbour-io-only (<leaf>)` when every
IO-hot sample names our own slice (not hot) and a non-own slice above 15. The
memory `slices` segment is never borrowed for IO, a hot sample without the
segment or without our own slice leaves the RED standing, and our slice hot
in any hot sample keeps it.

An IO median RED also names our own slice's hottest `slices-io` reading with
its sample time (`; our slice mishe-plants.slice 22.14 at HH:MM:SSZ`), as the
memory median RED already does, so a refused neighbour exit shows the reading
that refused it. On 2026-12-14 20:43Z the IO median REDed with our slice at
22.14 in the trip sample and the line named only the host reading.

Each retained sample also carries `swap_used_kb` (from `SwapTotal` minus
`SwapFree`; null when /proc/meminfo lacks either line), so a dip can be read
afterwards as swapped out or not: on 2026-12-13 two readings fell to 8 GB
available and recovered within 90 s, and the rows kept no swap figure to tell
a page-cache drop from a swap-out. It is recorded, never judged there, and the
moment verdict prints it too when `MemAvailable` is what tripped: the
low-available reason ends `; anon N GB, swap used N GB` (omitted when
/proc/meminfo lacks the lines), so 2026-12-14 02:53Z reads as a 6.8 GB dip with
memory PSI 3.4 and an anon figure beside it instead of an unexplained number.

Read the two together in both orders: a GREEN interval does not mean every moment
inside it was quiet, because the median forgives bursts. Replaying the same six
hours, 61 of the 96 GREEN windows contained a sample with memory PSI at or above
10. Under the debounce that sample's moment reading is a `GREEN burst` first and
only a second consecutive pressure-only reading is RED, so such a RED inside a
GREEN interval is a sustained burst, not a contradiction; a sustained stretch is
what turns the interval RED.

Each appended sample records the worst pressure seen while it ran (the reading
before the few-second I/O window and the one after it, per field: the lowest
MemAvailable and the highest IO and memory PSI; the printed verdict describes
the end of the window, the row never under-reports it) and, on an elevated
reading, the holders of the resource
that was under pressure: the top three units by block I/O when I/O PSI is above
its limit (a unit below 1 MB is left out, since a quiet service flushing a log
line is not a holder, and a scanning unit's entry carries the same scan tag as
the printed line) and the top three memory units when memory PSI is at
the trip threshold, joined in that order when both trip. A memory unit row is
one line per unit (`<unit> <MB> MB charged (<n> pid)`, or with the anon split
below `<unit> <MB> MB charged, anon <MB> MB (<n> pid)`) charged by its cgroup
`memory.current`, the figure that counts against its `MemoryHigh`, not by one
process's RSS: on 2026-12-13 12:44Z `mishe-wake@discover.service` read as two
RSS fragments (1030 and 454 MB) while the unit held 1.6 GB against a 1.5 GB
limit, and its own `memory.pressure` read 62 against every other unit's ~0.
Since 2026-12-14 the row says "charged" and splits out the cgroup's anon
charge from `memory.stat` when readable (omitted when not), because
`memory.current` includes page cache the unit holds for its files: that day a
tmux scope read "1863 MB charged, anon 2 MB (1 pid)" on every elevated sample
while its sole pid held 9.6 MB RSS and file cache was 1941 MB, so the old row
read as a 1.9 GB resident leak. Ranking stays by total charge, since cache
counts against `MemoryHigh`.
A memory-only
RED still samples the I/O window, but its I/O holders are not recorded, because
they would hide the memory ones (the 2026-12-12 16:18Z episode: memory avg10
64-90 while IO stayed at 1-7). The aggregate PSI number says a stall happened,
not who held the resource; without the holders a spike can only be seen, not
explained, after the fact, because the journal line rotates away. On a quiet
sample the holder list is empty and no process scan runs.

When a PSI trip happens (memory at or above 10, or IO above 15), the sample
also names up to 64 cgroup slices, hottest first, by their own
`memory.pressure` `some avg10`
(`slices <path> <value>, ...`), read from `/sys/fs/cgroup` (the duty passes
`--cgroup-root`), and on an IO trip every slice's own `io.pressure`
(`slices-io`; the interval note above says how it is used). These segments are
bounded at 64 entries. If that cutoff omits our own slice, the interval gate
cannot prove the stall belongs to a neighbour and leaves the RED standing.
When memory PSI trips, the sample also names, since 2026-12-14, up to three
leaf `.service`/`.scope` cgroups at or
above the same 10 threshold by their own `some avg10` (`units <unit> <value>,
...`), largest first, beside the slices segment. The printed moment verdict line
names the owner at once: when a slice is at or above the 10 threshold it
appends `; slice <leaf> memPSI <value>` for the deepest slice carrying the
top reading (parent and child inherit one stall, so the deepest near-top
slice names it; added 2026-12-14 after the host read 78.69 while
`mishe-plants.slice` read 0 and the line named no owner). The interval
verdict instead appends `; hottest unit <unit> memPSI <n>` from that
`units` segment, as above. The host aggregate
alone cannot say whether our plant or a neighbour caused the stall: on
2026-12-12 the host read 30-90 while `mishe-plants.slice` read 0 and another
plant's `gk-plants.slice`, capped at 3 GB, read 50 under its own `MemoryHigh`.
Only `.slice` cgroups are listed in the `slices` segment; a service inherits its
slices' numbers and would repeat one stall at every level, so services appear
only in the separate leaf-only `units` segment. A slice with no stall ranks
last, so it may be absent from a 64-entry segment when more than 64 slices are
present; absence from the segment is not proof that the slice is quiet. The
interval gate requires our own slice to be present before it can excuse a
neighbour's pressure.

The unit rows start from process RSS, so a unit charged in a cgroup with no
process above that cut would be missing. The sample therefore adds
`charged above <MB> MB: <unit> <MB>, ...` for the three most-charged leaf
cgroups above the largest listed unit's charge. On 2026-12-13 19:05Z
`gk-wake@porter.service` held 1.6 GB resident in a neighbour's slice while
`moving-pin-delivery-193645.service` was charged 1.8 GB without a listed
process, so the neighbour looked like the only cause. Leaf cgroups only: a
slice or `user@1000.service` is the sum of its children and would repeat one
charge at every level.

Every sample also records host CPU PSI (`some` and `full avg10`), and CPU never
changes the verdict. `some` counts any runnable task waiting for a CPU while
`full` counts only moments when every runnable task was stalled; on an
oversubscribed host `some` runs high with `full` near 0 (2026-12-12 04:17Z: host
`some` 41%, `full` 0%, load 14 on 4 visible CPUs), and most of that is other
plants' work: the plant slice is capped at 4.5 CPUs and its own CPU stall shows
in `plant-cpu-throttle`'s slice `cpu.pressure`. So a threshold on the host number
would fire on neighbours rather than on our headroom. Measured on the retained
series 2026-12-14 (159 samples over 6 h, including five samples at `some`
80 or above and 29 `plant-cpu-throttle` FAIL samples under the rule then in force), host `full`
stayed 0.0 in every sample — including the nearest sample to each FAIL — so
no host CPU threshold is grounded: host CPU pressure stays recorded only,
UNKNOWN as a headroom signal, and the slice `cpu.pressure` is the judged number.
Since 2026-12-15 `plant-cpu-throttle` itself needs two consecutive stalled gaps to
FAIL on a below-saturation stall: a lone stall with readable pressure and known
usage reads OK as the first of two (counted in its saved `stall_run`, reset by a
quiet gap, a gap over ten minutes, or a quota change), while a saturated,
unreadable-pressure or unknown-usage stall still FAILs at once. The earlier
flapping — 94 RED samples in 24 h in 42 runs, 28 of them singletons, with no
producer timeout — is what the second sample now settles.
- `sense.cgroup.mishe-plants.throttle` and `sense.cgroup.mishe-lifeline.throttle` read each
  parent slice's own CPU quota directly, because a per-service reading cannot see a limit
  enforced above the service. Each discover scan compares the slice's `cpu.stat` counters
  with the previous sample kept in `discovery/slice-throttle-prev.json`: the delta is
  verified only when no counter went backwards and the gap is 20 seconds to 15 minutes;
  otherwise the sense is UNKNOWN for that slice and the new sample becomes the baseline.
  The verdict is the slice's own limit only; throttling inherited from an ancestor limit is
  reported separately (`inherited`, from `cpu.stat.local`, measured 2026-12-23 as exactly the
  slice's own throttle plus its ancestor's) and is UNKNOWN, never zero, when
  that file is absent. Two CPU-equivalent fields (throttled_usec or PSI stall microseconds
  divided by the periods x period budget of the same window) share one denominator:
  `own_cpus` is the time the slice's own quota enforced, and `stall_cpus` is runnable wait
  from the slice's `cpu.pressure` `some` total (recursive, so it includes waits on limits
  above the slice). Read together they attribute the wait: measured 2026-12-23 in short
  windows, own throttle is most of the stall while the quota binds, so a high `stall_cpus`
  with a low `own_cpus` points at contention outside this slice's quota. Without `cpu.max`
  (or when the period changed between samples) both are UNKNOWN, never zero; a missing or
  unreadable `cpu.pressure` makes only `stall_cpus` UNKNOWN, because `own_cpus` reads
  `cpu.stat` and `cpu.max` alone. A baseline written before `stall_cpus` existed reads it
  UNKNOWN once; `own_cpus` still verifies. Observation only: it never changes a quota or
  trips a guard.
  Since 2026-12-15 the `slice-throttle` duty (`duties.json`, every 300 s, `max_age` 900 s,
  resolver senses) runs the same sampler (`env PYTHONPATH=src python3 -m mishe_tauftauf.slice_throttle --home SITE`)
  between scans, refreshing the baseline so the next scan's delta is verified instead of
  baseline-stale UNKNOWN when scans land 20–32 minutes apart; the scan still owns the
  verdict.
- The `slice-memory-reclaim` duty (`duties.json`, every 300 s, `max_age` 900 s, resolver
  senses) is the one deliberate write in this family: it writes to the
  plants slice's `memory.reclaim` only when `memory.current` is above 85% of
  `memory.high`, never reclaiming below 50% of `memory.high`. When the slice's
  memory PSI is calm (`some` avg10 and avg60 below 1.0) the write is capped at
  2 GiB per run; when PSI is hot it writes a bounded 256 MiB chunk
  (`HOT_PSI_RECLAIM_BYTES`, still capped by the 50% floor) instead of skipping.
  Skipping used to leave the slice pinned at `memory.high` for the ~5.5-min
  duty cadence, where direct reclaim in allocating tasks drove 30-40x signal
  slowdown and producer `EngineTimeout` bursts (2026-12-21). It changes no
  limit; stopping the duty is the undo. Measured 2026-12-16: bounded writes
  reclaimed 2.1-2.7 GiB in ~2 s each
  with no new `max`/OOM event — the slice fills with file cache from long-lived
  panes, not wake working sets. Detector: each run prints the file-cache refault
  rate since the previous run (`workingset_refault_file`, persisted under
  `discovery/`) next to the reclaimed bytes; a `--dry-run` reports that rate but
  leaves the stored baseline where it was. The rate is reported, not gated on,
  because no measured threshold separates useful from churning reclaim.
  `memory.events.local high` keeps growing while the slice sits at its watermark
  (the panes refill what was dropped within ~2 minutes), so it is not a
  reclaim-failure signal by itself; unreadable inputs block the write. The slice's
  own `.local` counter is read, not the hierarchical `memory.events` that child
  cgroups crossing their own `memory.high` inflate; its delta is kept under
  `memory_events_local_high` in the refault baseline (2026-12-22). The `memory.reclaim` write
  itself is synchronous and can outlast the duty's 30 s watchdog under thrash
  (2026-12-16 09:32Z: the run reached the write and was killed after 31.7 s,
  firing OnFailure): it now runs with a 20 s deadline (`WRITE_TIMEOUT_S`) and a
  still-blocked write is reported as a request with unknown `current_after`
  (exit 0, partial reclaim is safe) instead of being killed mid-run.

`gpu-free` answers the other half of the same question: how much GPU memory is
free right now. `checks/gpu-free.py` reads `nvidia-smi` and is RED below the
10 GiB gate a large model load needs, naming the largest compute process on the
card by pid and by its systemd unit (from `/proc/<pid>/cgroup`): the unit is
the stable cause, since an on-demand holder churns pids (2026-12-14: the
socket-activated `mesh-voice-clone.service` exits after 300 s idle and flipped
the gate RED on every synth, 18 voice-sized RED edges in 72 h). The RED also
names the holder's elapsed age (`, age Ns`, from `/proc/<pid>/stat` starttime
and `/proc/stat` btime), so a resolver can tell a fresh on-demand holder still
on its idle-exit path from one stuck past it (2026-12-27: two ~5 min REDs from
a ~252 s-old voice-clone process). A missing or
failing `nvidia-smi` is UNKNOWN, never GREEN. A holder under another
plant's slice (a `*-plants.slice` other than `mishe-plants.slice`, e.g.
`tgft-plants.slice`) is tagged `[neighbour plant]` in the RED line
(2026-12-16) so a resolver classifies it without re-reading dispositions;
a readable holder outside `mishe-plants.slice` that is not under any plant
slice is tagged `[outside mishe-plants.slice]` (2026-12-17: finest-tunes'
private scratch evaluation ran a plain `systemd-run --user` transient in
`app.slice`, which the slice test missed; our own on-demand
`mesh-voice-clone.service` also runs in `app.slice`, so the second tag
states only what was read and never calls it a neighbour plant). The verdict
stays RED either way, because the gate is about free memory,
not about who is using it. It exists so the gate is a signal
instead of a command re-run by hand each wake: on 2026-12-10 the card showed
7,103 MiB free of 12,288 MiB while another plant's training server held
4,800 MiB. Operator resolves it, and its two-minute period with five-minute
`max_age` means a stopped producer reads UNKNOWN rather than passing. Repeat
RED verdicts were damped by a verdict-coverage known disposition during
2026-12-14..17 (operator, last renewed to 2026-12-17 07:00Z): the gate still
reads RED at load time — the disposition only stopped re-waking the resolver
for the same transient holder, and after expiry a repeat RED re-wakes it. A
fresh GREEN sample does not clear an unexpired answer;
it clears only an expired one, so an answer that lapses during a flap cycle
re-wakes the resolver on the next RED.

`large-load-gate` is the whole question in one reading, so a load decision
never ANDs the parts by hand. `checks/large-load-gate.py` (every five
minutes) loads `checks/gpu-free.py` and `checks/host-load-interval.py`
beside itself — the thresholds stay owned by those checks — and is GREEN
only when both are GREEN in the same run and the host guard's trip latch
is absent (read only, never written). A RED part or a tripped guard is
RED, named first; an UNKNOWN part with no RED is UNKNOWN, never GREEN.
On 2026-12-12 the parts disagreed across freshness (interval GREEN at
12:00Z while `gpu-free` was RED at 11:58Z because an on-demand voice
service held the GPU, both GREEN five minutes later): that is the
reassembly this signal removes. GREEN here is the gate, not the load's
other preconditions (the trial's RAM cap and the loading wrapper's own
refusal limits still apply). Health resolves it (2026-12-15, was operator):
health already resolves `host-load-interval` and owns this unit's site
failure mapping; the gate is consulted at load time, not an alarm for the
human's delegate. On 2026-12-16 neighbour-plant holders (`tgft-wake@evaluator`,
`tgft-row37-w50`) put `gpu-free` RED six times between 01:51Z and 06:55Z,
giving `large-load-gate` RED edges at 03:22Z, 04:32Z and 06:55Z; the 05:20Z
known answer lapsed at 06:10Z, the 06:38Z GREEN cleared it as expired residue,
and the 06:55Z holder re-woke health. Health renewed a verdict-coverage known
disposition to 2026-12-17 07:12Z; same-word REDs stayed damped until then
(including a guard-trip RED — accepted because the gate is still read at load
time and `host-load-interval`, `restore-readiness` and `units-after-trip`
remain independently subscribed health). It lapsed and `large-load-gate` then
re-woke health on every repeated RED after its one-hour reoffer (2026-12-20:
wakes at 13:10:51Z and 14:35:50Z for `mesh-voice-clone.service` holding 2.1-2.9
GiB); health renewed a verdict-coverage known disposition on 2026-12-20 14:47Z
to 2026-12-26 11:51Z, alongside `gpu-free`'s own known answer, while the
10 GiB threshold decision (DM 315716) stays open.
