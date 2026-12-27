---
field: host-capacity-anon-reading-and-memory-stat
angle: critique
date: 2026-12-27
status: proposed
owner: health
target: src/mishe_tauftauf/host_capacity.py
---

## What we read

Primary sources, read 2026-12-27 (fetched pages; body quotes are from the 2026-11-01 capture
already in the cell's review):

- Linux kernel documentation, "PSI - Pressure Stall Information",
  https://docs.kernel.org/accounting/psi.html. Definitions: the "some" line is the share of
  time at which at least some tasks are stalled on a resource; the "full" line is the share
  at which all non-idle tasks are stalled simultaneously; the ratios are tracked over ten,
  sixty and three hundred second windows; the total absolute stall time is also tracked and
  exported, and can show latency spikes that do not dent the time averages.
- Linux kernel documentation, "Control Group v2",
  https://docs.kernel.org/admin-guide/cgroup-v2.html. Memory interface files: `memory.high`
  is a throttle, not an OOM cap; it throttles processes and applies heavy reclaim pressure.

Plant text read beside them:

- `src/mishe_tauftauf/host_capacity.py:57-59`: `critical` requires `memory >= 25`,
  `available < .06`, a new OOM, or near-max (`current >= max * .97` for raw readings,
  `>= .9` for anon) with memory pressure (raw) or standing alone (anon). `overloaded` is
  `critical or current >= high * .9 or available < .12 or memory >= 5 or io >= 40`.
- `src/mishe_tauftauf/host_capacity.py:121-140`: `observe()` supplies raw
  `memory.current`; `memory_full` is the slice `memory.pressure` 60-second `full` average.
  `host_capacity.py:386` calls `decide()` with the default `anon_reading=False`, so the
  running controller still uses the raw-current usage gate.
- `src/mishe_tauftauf/host_capacity_reading.py:110-124`: `decide_anon` and the anon reading
  exist as a shadow path, not as the running controller's input.

## What this plant already does

- PSI is already an input: `memory_full` and `io_full` drive LIMITED/CRITICAL states, and an
  absent reading becomes UNKNOWN rather than zero (`host_capacity_reading.py`).
- Anon, file and current are read separately by `host_capacity_reading`/`memory_stat_reading`.
  The Nov-1 docstring correction and the follow-up wording fixes are landed (`40a296c7a`,
  `e56597bd6`), so the old misread claim about `file` being wholly reclaimable is gone.
- The Nov-1 critique's two measurement proposals were not performed in that review, and the
  60-second window and usage-only gate remain in the live raw-current path.

## What is new here

Measured 2026-12-27 against retained site logs (details in
`SITE_HOME/analysis/field-review-host-psi-20261227.md`):

1. **Usage-only share is large in retained host samples, but it is not the Nov-1 sample.**
   `SITE_HOME/recovery/host-samples.jsonl` now holds 56,063 rows from 2026-11-02 15:00Z to
   2026-12-27 04:03Z; the original 2026-11-01 rows have rotated out. Recomputing the exact
   `host_capacity.decide` overload predicate with the previous row's OOM delta gives 16,983
   overloaded rows (30.3%); 14,932 rows (26.6% of all rows, 87.9% of overloaded rows) are
   usage-only — `current >= .9 * high` with `memory_full < 5`, `io_full < 40`,
   `available_ratio >= .12`, no new OOM and not near-max CRITICAL. They concentrate on
   Nov 2-4 (13,564 rows) and Dec 8-16 (up to 246/day); the 2,582 host rows that join
   lifeline readings on Nov 20-24 have zero usage-gate or anon-gate crossings. The landed
   Nov-1 replay result still records 33 total-current starts versus 14 anon starts, but its
   raw host rows are gone, so that exact split cannot be rerun.
2. **The cumulative-total gap is still unmeasured.**
   Neither `host-samples.jsonl` observations nor `lifeline-memory.jsonl` stores
   `memory.pressure` `total` microseconds, so the proposed total-counter delta cannot be
   checked from retained data. As a surrogate, lifeline keeps `plants.full10` and
   `plants.full60` on 3,446 Nov-1 rows: zero rows have `full10 >= 5` while `full60 < 5`.
   On Oct 31, 7 of 1,633 rows do (for example 22:58:28Z, `full10=18.35`, `full60=4.67`), so
   shorter-window dilution is visible in retained data, but no Nov-1 counterexample was
   found and sub-10s stalls remain invisible.

The first critique point is therefore confirmed as a measured share on retained logs, not
just a possibility: the usage gate alone sets overload on most overloaded samples in the
retained history. That does not prove the gate is wrong; the Nov-1 critique correctly left
the choice to health. The second point cannot be resolved without recording the PSI total.

## Application

target: src/mishe_tauftauf/host_capacity.py

No code change from field-review in this revisit; the application is the measurement handed
to health for its decision:

- Health owns whether the usage ratio stays as a documented pre-stall guard or moves behind a
  stall condition, now with the 14,932 / 56,063 usage-only count (87.9% of overloaded rows
  in retained data) as evidence. Any behavior change needs a named-state test and a tested
  revert in `tests/test_host_capacity.py`.
- To close the second critique point, `host_capacity.observe()` (or `host_capacity_reading`)
  needs to retain the cumulative `memory.pressure` total (or a per-tick delta) alongside
  `memory_full`, and the replay/reader needs to replay those rows. No such field exists in
  the retained inputs today.
- The field's closure criterion is unchanged: `host_capacity_reading` and
  `memory_stat_reading` are either wired into the running controller with a decision reading
  against the replay rows, or retired with their tests (`fields.json:138`).

## Limit

The original 2026-11-01 host rows are no longer retained, so these counts are a later
retained-log measurement, not a recreation of the Nov-1 replay. `full10` is an average, not
the kernel's cumulative total, and neither input can show sub-10-second stalls. No controller
change is proposed or applied here.
