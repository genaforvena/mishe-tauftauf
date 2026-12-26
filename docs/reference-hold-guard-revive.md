# Hold, host guard and revive

The exact rule, for when you need it. The plain picture is in [Mesh](mesh.md#hold-the-host-guard-and-revive).

A *hold* is an operator's site-wide stop, set with `mishe hold on` and released with `mishe hold off`. While it stands no wake starts and no model is
called; owed wakes wait and the installed units stay in place. It is the switch [getting started](getting-started.md) asks a new plant to set before
it installs the triggers. A hold is not a trip.

The *host guard* enforces the plant's protected limits and holds a latch that stays set until cleared. A *trip* sets the latch and holds Mishe's units
off. The guard's drop-in makes producer starts conditional on the absence of the trip file. Signals age to UNKNOWN when those runs are skipped, and
the HOST GUARD line in the operator's top pane (a text area of the live terminal view, see [roles and live views](mesh.md#roles-and-live-views)) names the
trip. A guard trip's silence does not itself owe a wake: an age-out the trip explains does not wake the role, and neither does the next reading
that recovers to the same OK value after the latch clears. The stored signal still reads UNKNOWN while skipped, and any other edge owes as usual.
A producer refused while the latch is held still records its incident, but it raises
no RED signal and no hourly re-offer: the latch gates every unit including the wake,
so a wake raised now could not run, and its RED would outlive the latch. The signal
keeps its previous reading, so the next real fault is still an edge.

At boot the guard's external check stays quiet for its first 180 seconds: a
status written before this boot, or no status while the user manager and the
sentinel it starts are still coming up, is not evidence the sentinel is
wedged now, so the check does not trip on a sentinel that has not had a
chance to write. The view launch likewise waits, bounded at 600 seconds, for a
latched trip to clear instead of failing at boot; after that bound it defers
the views to revive rather than dying on the latch.

A package upgrade on the host can restart the guard itself. needrestart, run
by unattended-upgrades through `/etc/apt/apt.conf.d/99needrestart`, restarts
every service whose running process used an upgraded library, and
`mishe-containment.service` is in that list when libc or dbus changes. Any
supervisor restart latches "sentinel started/restarted: explicit rearm
required", so the plant stays off until revive's gate or a human rearms. The
exact restart command is in
`/var/log/unattended-upgrades/unattended-upgrades-dpkg.log` under
"Restarting services...", and the trip record
`/var/lib/mishe-containment/tripped-*.json` names the restart reason rather
than resource pressure. Observed 2026-12-10 06:53Z after the libc6 upgrade;
the latch was cleared at 07:07Z.

The *revive* service uses the guard's *rearm* command, which clears the trip
latch once its own checks pass (`host_containment.py`, `rearm`). Revive's gate
for automatic rearm (in `src/mishe_tauftauf/revive.py`) requires two minutes of
healthy readings. Once 24 restores for the same trip reason have occurred in the
past 3 hours, each further automatic attempt for that reason waits a bounded backoff:
five minutes at the threshold, doubling for each extra restore, capped at one
hour since the previous restore.
The timer keeps retrying, so self-revival never stops permanently and never
needs a human; a young trip revives as soon as its backoff and readiness gate
allow, with no trip-age cooldown. Each restore for the same reason in the past
three hours is still reported on the result (`repeating fault: ... its cause is
still open`), and the readiness gate plus this bounded backoff are what slow a
repeating fault, without leaving the fleet down for a fixed age. An explicit
human run with `--ignore-cap` skips only the repeating-restore backoff: the
result names the skipped wait, every other gate still applies, and the timer
never sets it. An *emergency* latch is the guard's own failure
residue — a sentinel starved past its watchdog, or a transition lock wedged
during a stop — and revive dispositions it itself when it can: after the
readiness gate, the host-filesystem io probe and the restore backoff all hold
(the restore gate is checked before any archive, so a repeating wedge waits out
the backoff with the latch preserved), revive archives the emergency record's
bytes unchanged to
`emergency-dispositioned-*.json` in `/var/lib/mishe-containment/`, verifies the
hash, and rearms in the same pass. When the only unmet readiness field is the
120 s continuous-healthy interval, an automatic revive pass waits the remaining
seconds inside the same run (bounded at 130 s) and rechecks instead of refusing
and waiting for the next timer tick; a pressure or probe block still refuses at
once. An emergency still needs explicit host-side
action when the boundary itself is unavailable — reason `configuration
unavailable` or `state directory unavailable` — or the record is malformed or
unreadable: revive refuses before any archive and leaves the latch in place.
After its own successful rearm, revive also clears the failed state of the host-scope
`mishe-containment-trip.service` oneshot: the unit exits 1 on a trip by design, so systemd
keeps it failed until `reset-failed`, and the journal remains the trip record. A failed
reset is reported and revive exits 3. Revive then starts this plant's producers
whose last condition evaluation failed on the trip file, except those whose
timer is still active: those run again within one period on their own, and an
extra start would spend the host's start limit. When it cannot read
that evidence, the producers wait for their timers and revive returns an
undecidable result. `plant-mishe-revive.service` follows the moving pin,
`runtime/current`. To tell which revive code can run, inspect its loaded
`PYTHONPATH` and `--repo` with `systemctl --user show plant-mishe-revive.service
-p Environment -p ExecStart`.

A trip kills the long-running residents too (the listener, the call watcher, the samplers), and a
rearm does not start the ones revive has no record of: revive restarts only the units it recorded as
active before the trip (the containment stop inventory in `/etc/mishe-containment.json` plus what it
started itself), and the trip drop-in's `ConditionPathExists=!/var/lib/mishe-containment/tripped`
skips the `Restart=` attempts while the latch is set. The `units-after-trip` duty (every 120 s, with
`--act`) covers the rest once the latch is clear: it starts each enabled unit in the stopped
subtrees that is dead after a trip once per episode after a 120-second grace, and reports any unit
still dead RED (resolver health). A resident still dead after that one bounded start is started by
hand (2026-12-23 03:17Z: the trip killed the call watcher, its 03:18Z restart was skipped, and the
room had no watcher until it was started at 03:25Z).
