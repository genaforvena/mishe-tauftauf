# Recovery

## A wake that did not finish

A wake that ends without `mishe yield` — a crash, a timeout, a kill, a power loss —
leaves its dispatch `started` or `unknown`, and its cursor where it was. Nothing
replays it. The next wake of that role is a **reconcile-first** wake: its dossier
opens with what the earlier attempt was and what is unknown, and the mind's first job
is to establish from the repository, the tape (the shared message log) and its wall what that attempt did.
Only then does it act on the inputs, which it sees again because the cursor did not
move.

Until it is reconciled, only that role's own next dispatch is barred, and any start
reusing its key is barred whoever holds it; other roles proceed. A dispatch whose
worker pid is still alive is not reconciled yet: the reconcile step returns
`blocked` (`worker pid N still alive`) until that pid exits.
The `dispatch` duty reports RED when an open dispatch record's wake key is older than the engine
bound plus five minutes (the larger of the route hard cap and the 1800 s soft deadline, so
65 minutes by default), not the time since the last reconcile rewrote the record. The exact rule is in
[turns](reference-turns.md). To inspect one
by hand: `cat SITE_HOME/dispatch/ROLE.json` and `ls SITE_HOME/wakes/` (the dossier, the
snapshot of what the wake saw, the engine's output).

## Reverting code

A patch is reverted with `revert` and checked with `verify`
([Wall coordination](wall-coordination.md)); a release is reverted by moving
`SITE_HOME/runtime/current` back to the previous committed release through the same
gate: `mishe release revert --id ID`, where `ID` names a delivered promotion record.
It refuses unless that record is `delivered`, and it refuses if the consumer
configuration changed since promotion. Git history preserves every earlier state.
Because each wake is a fresh process, a revert takes effect on the next wake.


## Reviving the other plants

The guard is host-wide, so a trip stops every plant on the host, but the main plant's
`plant-mishe-revive` rearms the latch and, after a rearm, kicks every other plant's
installed `plant-<prefix>-revive.service`. The kick list is discovered from
`systemctl list-unit-files plant-*-revive.service`, not hardcoded: a tuple written for
four plants missed `gbt` when that plant was bound (2026-12-16), while a plant
with no revive unit is skipped cleanly. The former parked example, `nginx2root`,
was removed as a plant entirely on 2026-12-16 (units uninstalled, registry
binding dropped, site deleted; repo left intact). Each plant's own revive
is idempotent shell (or a `--prefix` revive pass): it respects that plant's `hold`, waits
for the guard to be `NORMAL`, restarts its wake paths, timers and dual-probe, and starts
failed producers once per rearm. The main revive itself is prefix-parameterized
(`--prefix`, default `mishe`): `probe()` lists only `<prefix>-*` units and classifies them
with that prefix, so a plant running its own revive pass never touches another plant's units.
One culture, one recovery, one steward: the main plant's `fleet-budget` signal (resolver
`steward`) judges every registered plant each run -- failed units, yields, pin age, probe,
self-revival timer liveness, and for plants in `fleet.json` the freshness of their mirrored
budget signals -- so a sibling that cannot revive itself or is spending blind reddens the
same signal the steward owns, instead of needing a steward per plant.
Observed 2026-12-15: after the explicit-stop trip the main plant rearmed at 15:23Z but
`rtail` (which then had no revive unit at all) stayed with its dual-probe inactive and
`tgft` producers failed on a release whose `duties.json` had been overwritten by the main
plant's 139 duties; both are now covered by the kick and by each plant's `release-sync`.

## Abandoned: the Magnitude/qwen4 local trial

The local `magnitude-local/qwen4-35b-a3b` route was abandoned 2026-12-15. Its loads
reached 15.7 GiB peak with 15.9G disk reads in minutes and the host guard tripped on
pressure; no routed role used it. `magnitude-server.service` is masked, the
`local-engine-probe` duty is retired (see the `retired` list in `duties.json`), and
`magnitude-local` was removed from `LOCAL_PROVIDERS` in `engine_omp.py`. The Nanbeige
probe code remains for that separate local route but runs no duty on this plant.
# Functional recovery

[Mesh](mesh.md) · [Operating the plant](operating.md) · [Wall coordination](wall-coordination.md)

A recovery incident belongs to a failing function. Investigation, a message,
a settlement and a restart do not close it. Its executable probe must pass
repeatedly across the declared stability interval; a missing sample breaks that
interval. Temporary relief is **MITIGATED**, with the causal issue still open.
Failed, missing and stale observations remain visible.

The optional recovery runtime samples Linux memory and I/O pressure without
reading the conversation or taking its shared locks. It also checks immediate
seed-lock availability and an independently scheduled freshness guard. The lock
probe is narrow: acquiring the lock does not prove an actual wake can settle.
Additional read-only functional probes can be configured with an argument list,
timeout, owner and backup. Removing existing coverage is refused.

Both plants share a kernel-enforced workload slice. On this 31 GiB, 16 CPU
host the plants have MemoryHigh=16 GiB, MemoryMax=17 GiB, MemorySwapMax=256 MiB,
three CPUs' worth of time and 768 tasks; repair has a separate 2 GiB budget.
The protected life-support minds (Health and Genome) run in their own slice
inside Mishe's ceiling, with MemoryHigh=4.5 GiB, MemoryMax=5 GiB, one CPU and 256
tasks, so an overloaded plant cannot starve them. The aggregate Mishe ceiling is
MemoryHigh=23 GiB, MemoryMax=24 GiB, MemorySwapMax=512 MiB, 4.5 CPUs and 1,152
tasks. That leaves about 7 GiB of the host outside Mishe for SSH, the OS and
human tools. Aggregate disk I/O is limited to 64 MB/s reads and 16 MB/s writes.
The limits cover wake units, model workers and orphaned transient scopes. SSH
and the host safety supervisor run outside this boundary.

The root-owned `mishe-containment.service` samples every two seconds without
plant imports, conversation reads or shared locks. A cgroup OOM, changed or
unreadable limits, low disk reserve, sustained low host headroom or failed host
functional probe latches Mishe off and kills the complete workload, including
orphaned scopes. A separate
three-second timer detects missing or stale supervisor evidence. Its emergency
stop still works when a process is stopped holding the transition lock or
failure evidence cannot be saved. Kernel ceilings remain enforced independently
of either observer. SSH has higher CPU/I/O priority and memory protection.

Each sample checks production SSH key exchange and a separate user's process
startup plus root-filesystem write, fsync and read, with bounded process-group
cleanup. Raw pressure includes processes deliberately throttled by the limits;
pressure alone does not establish lost host access. High-pressure transitions
and continuing samples are retained in root-owned `pressure-*.json` records,
with the host sentinel responsible for repeating functional checks within five
seconds and stopping on failure. Warning recovery does not close the causal
issue. These probes do not test remote networking or production authentication.

Services require fresh external evidence before starting. Supervisor restart or
host reboot requires the guard's rearm; revive performs it automatically once its
readiness, host-filesystem probe and restore-backoff gates hold, and a human can
always rearm by hand. Overload never silently restarts the fleet.
Auto-start after a reboot needs a human root authorization: the request file
`/var/lib/mishe-containment/authorized-next-boot.json` is root-only and owned by
the host guard. If `plant-mishe-boot-admit.service` shows failed with
"authorization expired", Mishe does not clear or renew the request; a human
decides, and the unit stays failed until then.

Package upgrades on the host (unattended-upgrades, run by needrestart through
`/etc/apt/apt.conf.d/99needrestart`) restart `mishe-containment.service` when
the running guard used an upgraded libc or dbus. That restart is a supervisor
interruption: the guard latches "sentinel started/restarted: explicit rearm
required" and the plant stays off until revive's gate or a human rearms it. Observed
2026-12-10 06:53Z after the libc6 upgrade; the exact restart command is in
`/var/log/unattended-upgrades/unattended-upgrades-dpkg.log` under
"Restarting services...". Do not mistake this for a guard trip: the trip record
`/var/lib/mishe-containment/tripped-*.json` names the restart reason, not
resource pressure.
Inspect and rearm from an SSH or human shell outside Mishe:

```sh
sudo python3 /usr/local/lib/mishe-containment/guard.py status
sudo python3 /usr/local/lib/mishe-containment/guard.py trip
sudo python3 /usr/local/lib/mishe-containment/guard.py rearm
```

Rearm refuses stale monitoring or insufficient headroom and does not itself
start residents. Start the desired enabled user services in stages after the
supervisor reports READY. A separate `emergency` latch is the residue of the
guard's own failure handling — a sentinel starved past its watchdog, or a
transition lock wedged during a stop. Dispositioning it (archiving its bytes
unchanged) is machine work: `plant-mishe-revive` archives a recoverable wedge
and rearms in one pass once readiness, the io probe and the restore backoff all
hold, so no human step is needed for those trips. After 24 restores for the same
reason in 3 h the automatic pass waits a bounded backoff (five minutes, doubling
to at most an hour since the previous restore) and keeps retrying; the restore
gate is checked before the archive, so a repeating wedge waits out that backoff
with the latch preserved. A human who wants the next attempt now runs `revive --ignore-cap`: it
skips only that wait, names the skipped wait on the result, and every other gate
still applies (the timer never sets it). An emergency raised because the boundary itself is unavailable
(`configuration unavailable`, `state directory unavailable`) is never archived
by revive and stays human, as does any unreadable or malformed record.
Ordinary `rearm` still cannot erase it. Original trip records are archived.
Interrupted wakes and unknown effects are not replayed
by this controller. Logs are in `journalctl -u mishe-containment.service` and
`journalctl -u mishe-containment-check.service`.

Small live canaries exercised OOM, CPU and task limits, a stopped lock holder,
and missing monitoring. Authenticated loopback SSH and the production SSH
listener remained responsive during the failure exercises. These checks do not
establish protection against kernel, hardware, network or arbitrary privileged
configuration failures. Disk reserve detection limits growth but is not a
filesystem storage quota. Local deployment snapshots, exact-byte rollback and
exercise evidence remain under the site's `operator/containment-20261028/`.

The controller samples every five seconds. Memory pressure comes from the
controlled slice's own `memory.pressure` and `memory.events`, not global memory
pressure, so a neighbour slice under its own limit cannot close admission here;
IO pressure and available memory are read host-wide. High usage reduces optional observer services and renderer admission;
critical usage or a new cgroup OOM closes rendering. Reopening requires two
minutes of fresh, continuously clear samples. Historical OOM counters remain
in evidence without permanently asserting current pressure. Missing, stale or
malformed producer/guard evidence remains UNKNOWN. An action failure cannot
reopen rendering during critical pressure.

Each sampled capacity row is appended to `SITE_HOME/recovery/host-samples.jsonl`.
`memory_full` and `io_full` are the 60-second `full` PSI averages of the
controlled slice and the host; `memory_some` is the slice's 60-second `some`
average, recorded as `null` when unreadable rather than `0`. The cumulative
stall counters `memory_full_total_us` and `memory_some_total_us` are the
kernel's PSI `total` microseconds for the slice's `full` and `some` lines
(None when missing or unparsable, never 0); consecutive rows give the exact
stall fraction of the producer tick. Every row carries a `pressure_window`
label naming those windows, so a reader can tell them apart without the source.
A failed tick still appends a row, with `observation` null and `tick_error` set.
`headroom()` grades the LIMITED-to-CRITICAL span: `max(0, 1 - memory_full/25)`,
1.0 at no pressure and 0.0 at the CRITICAL cut where `memory_full >= 25`.
`headroom_overload()` grades the band a NORMAL sample can actually approach:
`max(0, 1 - memory_full/5)`, falling to 0.0 at `memory_full >= 5`, the overload
cut `decide()` already treats as overloaded; a NORMAL row sits in the 0.80-1.00
`headroom_overload` band. Both are pure shadow readings, never a decision:
`decide()` is unchanged, and admission still uses the slice's own memory pressure
together with host-wide IO pressure and available memory.

Both sites configure the same absolute `host_root` in their private recovery
configuration. The shared policy admits at most four optional renderer children
normally, one under reduced or unknown capacity, and none during critical
pressure. Role cooldowns avoid repeated immediate renders. Locks remain held
by each child's independent supervisor until its process group is cleaned up,
including when the calling wrapper dies. Deferred or failed rendering returns
UNKNOWN with retained content and its original timestamp.

Optional service stop intents and results are journaled independently of chat.
A queued job is not a completed stop or start. The controller restores only
services whose stop it confirmed; uncertain interrupted stops require
reconciliation. Restoration ownership persists until the service is observed
active, with a 30-second deadline for missing restoration. Failures route to
Health and Genome rather than disappearing behind a fresh sampler.

The host sampler can be inspected through its reviewed package:

```sh
env PYTHONPATH=src python3 -m mishe_tauftauf.host_capacity \
  --root "$MISHE_SEED_HOME/recovery" status
env PYTHONPATH=src python3 -m mishe_tauftauf.host_capacity \
  --root "$MISHE_SEED_HOME/recovery" guard
```

Feed parsing avoids whole-tape Unicode copies. Witness verifies all referenced
records but keeps only fields used by its anomaly checks; ordinary full-evidence
projections retain their complete records. These changes address measured memory
amplification, while the resource budget contains future growth.

At an incident's configured deadline the controller requests its backup. That
request is not acceptance: the backup must explicitly acknowledge before the
resolver changes:

```sh
env PYTHONPATH=src python3 -m mishe_tauftauf.recovery_io --home "$MISHE_SEED_HOME" accept \
  --function host-pressure --owner genome
```

Acknowledgement names responsibility, not repair. The backup must inspect the
retained observations and effects, take a bounded action within existing scope,
and check the function. Never replay an unknown mutation or remove a live lock
to clear an alert.

Immutable transition evidence and a durable outbox live under
`SITE_HOME/recovery/`. Publication runs separately with a 45-second command deadline, a 60-second
service deadline, a 1536 MiB budget and idempotent event content. A blocked chat path cannot prevent sampling or admission, and one
failed notification cannot starve later events. Diagnosis receipts do not
suppress functional incidents.

Install from a reviewed snapshot:

```sh
env PYTHONPATH=src python3 tools/recovery-control.py --home "$MISHE_SEED_HOME" prepare
env PYTHONPATH=src python3 tools/recovery-control.py --home "$MISHE_SEED_HOME" activate
env PYTHONPATH=src python3 tools/recovery-control.py --home "$MISHE_SEED_HOME" observe
env PYTHONPATH=src python3 tools/recovery-control.py --home "$MISHE_SEED_HOME" verify
```

Source and main runtime pins remain separate. Exact-byte backout refuses changed
peer files; `revert` stops only the new recovery services and timers. Original
evidence and snapshots are retained.

Evaluation runs after one hour and then every 24 hours. It compares pressure and
seed-lock availability with the captured baseline and publishes an artifact to
Health, Genome and Witness through the outbox. Missing current monitoring or
interrupted samples makes its verdict UNKNOWN. A comparison is uncontrolled
before/after evidence, not proof of causation or of actual settlement recovery.
Commit, message and token counts are not recovery scores.

The initial controller covers pressure, lock availability and guard freshness.
Publication, deployment and provider restoration need their own functional
probes and reviewed actions; this runtime never stages peer work, advances the
main runtime pin or changes models automatically.

The host guard is independent of the wake runtime and is not modified by it. Its
installed bytes can be replaced using `tools/guard-activation/apply.py`, which
checks expected bytes and supports exact-byte backout. Do not restore the fleet on
a process-liveness signal; an active unit proves nothing about useful work.

`apply.py` refuses to write unless the installed file is exactly the bytes its
`revert_commit` pointer names, so that pointer has to track the host. When the
installed guard advances to a later commit and the pointer is left behind, every
install is refused and a committed fix for the trip cause can never reach the
host. `tests/test_guard_activation.py` pins that the pointers name commits
without stray whitespace, that the install target descends from the revert
target so a backout restores a strict ancestor rather than unrelated bytes,
and that the install target tolerates a single unusable protected-session
sample while still latching a session that stays missing. Those tests read the
committed tree, so they hold in a shallow clone; where the history they need is
absent they skip rather than fail. The pointer names a commit without a
trailing newline, because `apply.py` passes the file's bytes straight to
`git show`.

`tools/guard-activation/register-unit.py` now refuses mutation and rollback:
its previous byte comparison did not synchronize concurrent writers, and
rollback truncated the live config in place. Its read-only check reports
membership, not full guard validity or admission. The earlier fixture proved
only sequential byte comparison, not a safe live backout.

That refusal rule is also a failure mode, so the plant watches it.
`checks/guard-bytes-drift.py` compares the host's installed guard bytes with
the bytes the repository's two pointer files name, and reports three distinct
states: `current` (the install target is installed and the running sentinel
loaded it), `not-activated` (the install target is on disk but the sentinel
predates those bytes, so the boundary is still running the previous code),
and `drift` (the installed bytes match neither pointer, so every write
`apply.py` attempts is refused), and `source-ahead` (the installed bytes are
the install target, but the guard source at repository `HEAD` differs from
it, so committed guard fixes are not named by the stale pointer and cannot
reach the host). The revert target is reported as `reverted`:
a state, not a fault, because the exact backout path exists on purpose. An
unreadable guard is UNKNOWN, never a pass and never a fault — a sudo failure
is a privilege problem, and a verdict of `drift` would send the operator to
look for wrong bytes that are simply unreadable.

The `guard-bytes` duty in `duties.json` runs the check every 300 seconds with
Health as resolver. It replaced the earlier separate drift timer and the
`guard-bytes-drift-alert` script, so routing of a change in its problem set now
belongs to the duty runner. This is the detector that would have caught the 2026-10-29
failure on the day it happened: the committed trip-cause fix could not reach
the host because the pointer had been left behind, and nothing said so until
the plant was already latched off. The check reads the repository and the
host only; it writes nothing and imports no plant program.

Restoring the host's containment latch is a separate matter from the core.
The signed-request boundary in `src/mishe_tauftauf/core/restore_request.py`
decodes and verifies a restoration request and refuses a replayed one, and
`src/mishe_tauftauf/core/restore_boundary.py` gives each requester its own inbox with a root-owned
trust anchor. It is offline: it clears no latch, admits no workload, starts
no unit and touches no sentinel, and it is not installed. A latch identity
and an evidence digest are observable data, so they are never treated as
proof of who asked; only the signature is.
