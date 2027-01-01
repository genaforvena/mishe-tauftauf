# An interrupted promotion left an `activating` record that says the pin moved

Field-review finding, 2026-12-10 05:53Z wake. Not yet registered as an incident.

Status checked 2027-01-01: the record `2a85a8d1…-1796876035284959196.json` still reads
`phase: activating`, `activated: false`, `delivered_at: null`. The runbook section below
is the current procedure for such a record; the "suggested next bounded action" at the end
of this note is still open.

## What was observed

`SITE_HOME/work/releases/2a85a8d1a9a2a2f6d25622d898ef6674ff157f10-1796876035284959196.json`
still reads `phase: activating`, `activated: false`, `observe: null`, `events: []`,
`delivered_at: null` -- even though:

- `activation_started_at` is 04:57:31, and the units, `bin/mishe` wrapper,
  `units-installed` and `coordination-mode.json` on disk are all from 05:53:17,
  written by the later promotion of 81cd7551d;
- the pin has since moved past it: `runtime/current` -> 81cd7551d, whose record
  `81cd7551d...-1796880550480415226.json` says `previous: 2a85a8d1a` and
  `phase: delivered` at 05:53:30.

So the 2a85a8d1 record is an orphan: the process that owned it is gone, its
activation effects were superseded, and nothing rewrote its phase. It is one of
15 `activating`, 8 `waiting-for-wakes`, 3 `checking` non-terminal records in the
same directory (the oldest from 11-14).

## Why it is not harmless

At the time of this observation, `checks/pin-delivery.py` selected the newest
orderable promotion by `created_at`, and treated a record with no usable
creation time as unreadable. The orphan was
written at 04:57:31, after the 04:13-creation record for the same sha, so it is
the newest until the next promotion writes. Through 04:57-05:29 the pin-delivery
signal read `GREEN promotion of 2a85a8d1 is waiting-for-wakes/activating` while
the tree it names was already being replaced. A record's phase is the only thing
read: the record's own `activation_started_at` was already older than the file it
was read from, and the pin it was about was about to be superseded. Since
`b8c563c` (2026-12-10 18:28Z), the checker selects the newest orderable promotion
by `created_at`, skips records declaring a non-promotion `kind`, and keeps
malformed or unorderable promotion evidence UNKNOWN. The historical observations
above remain evidence of the earlier behavior.

Neither `activating` nor `waiting-for-wakes` is ever reconciled against the pin:
`grep activating src/mishe_tauftauf/release_promotion.py` finds only the write of
the phase (line 1300 when this record was written; 1944 on 2026-12-20). The
pin-revision refusal at the top of activation only runs for a process that is
still alive.

## The pin move happened, but the record never says so

The pin DID move to 2a85a8d1 -- an earlier field-review wake (05:32Z) read
`runtime/current -> releases/2a85a8d1...` -- but the record kept
`activated: false`, because `activate()` moves the pin with `point()` before
the caller can set `record["activated"]=True` (release_promotion.py:1306 then,
1950 on 2026-12-20), and the process that did it never got to the later lines.

At 04:57:30 the host containment wrote `tripped-1796880130169847079.json`
(`reason: sustained resource pressure`, `oom_kill: 1`, `memory_pressure: 19.83`).
A latch keeps new producer units from starting: pin-delivery journal from
04:57:58 through 05:16 reads `skipped because of an unmet condition check
(ConditionPathExists=!/var/lib/mishe-containment/tripped)`. The activation
window 04:57-05:29 therefore ran under a latch; which process owned it and why
it died before closing the record is UNKNOWN.

## Suggested next bounded action

Read the 2a85a8d1 promotion's activation journal (the unit that owned it) and the
host containment's rearm/restore records for 04:57-05:53; then either repair the
record (write a terminal phase with the observed outcome) or register it as an
interrupted promotion. What would change this reading: a delivery record or
journal line showing 2a85a8d1 completed activation and recorded it elsewhere.

## Related

- The 04:57 trip was one of many `sustained resource pressure` trips; the count
  of trips keeps the oom_kill counter of the plants slice at 1 and is not itself
  evidence of a fault in this promotion.
- `docs/pin-delivery-runbook.md` now has a section for an orphaned `activating`
  record ("When a release record is orphaned `activating`", added 2026-12-10
  11:59Z, after this finding): what the check reports for one, how to confirm
  the pin separately, and how to replay the guard on a past record without
  touching the site.
