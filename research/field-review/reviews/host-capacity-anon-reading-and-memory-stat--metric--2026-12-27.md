---
field: host-capacity-anon-reading-and-memory-stat
angle: metric
date: 2026-12-27
status: applied
owner: health
target: src/mishe_tauftauf/host_capacity.py
integration-commit: 1e86df6dd680f0957f16a41ab842fca875ca2193
integration-evidence: tests/test_host_capacity.py
---

## What we read

Primary source, Linux kernel documentation, "PSI - Pressure Stall Information",
https://docs.kernel.org/accounting/psi.html (fetched this turn). Quoted:

- "The ratios (in %) are tracked as recent trends over ten, sixty, and three
  hundred second windows, which gives insight into short term events as well
  as medium and long term trends."
- "The total absolute stall time (in us) is tracked and exported as well, to
  allow detection of latency spikes which wouldn't necessarily make a dent in
  the time averages, or to average trends over custom time frames."
- "The 'some' line indicates the share of time in which at least some tasks
  are stalled on a given resource. The 'full' line indicates the share of time
  in which all non-idle tasks are stalled on a given resource simultaneously."

The Nov-1 metric review for this cell
(`research/field-review/reviews/host-capacity-anon-reading-and-memory-stat--metric--2026-11-01.md`)
proposed a `some` interval fraction from the cumulative `total` delta, not the
EWMA. Health commit `2de93e9f3` landed only the `some` avg60 sample beside
`memory_full`; the cumulative counters were not recorded.

## What this plant already does

- `src/mishe_tauftauf/host_capacity.py` `cgroup_pressure()` reads only `avg60`
  from the slice's `memory.pressure` for `memory_full` and `memory_some`;
  `decide()` uses `memory_full` against cuts 5 and 25, and `memory_some` is
  observation only. The row's `pressure_window` names both as `avg60`.
- The producer tick is ~120 s (`host_capacity.py` header comment and
  `GUARD_MAX_AGE`), so an avg60 average covers only half the decision interval
  and cannot give the exact stall fraction for the tick. The cumulative
  `total` counter is the kernel's documented input for a custom interval.
- The retained tape `recovery/host-samples.jsonl` had 4 rows carrying
  `memory_some` at 05:25–05:31Z (all NORMAL, both readings <= 0.03), because
  health's sampling landed at 04:42Z. There is not yet enough history to
  compare `some` against `full` on real rows.

## What is new here

The kernel's `total` field is the exact metric for an arbitrary interval:
`(total_now - total_prev) / ((checked_at_now - checked_at_prev) * 1e6)` is
the stall fraction over the actual tick, including short spikes the 60 s
window dilutes. The plant previously discarded `total` at read time, so no
retained row could compute it. Sampling the two cumulative counters in the
observation makes the interval fraction replayable from the existing tape
without changing any decision.

## Application

target: src/mishe_tauftauf/host_capacity.py

Landed in `1e86df6dd680f0957f16a41ab842fca875ca2193`:

- `_cgroup_pressure_field()` parses one named field from a PSI line;
  `cgroup_pressure()` keeps its avg60 float contract and
  `cgroup_pressure_total()` returns the `total` microseconds as int.
- `observe()` records `memory_full_total_us` and `memory_some_total_us` in the
  observation (None when missing or unparsable, never 0). `decide()` is
  untouched; the keys pass through into each host-samples row.
- Tests in `tests/test_host_capacity.py`: totals recorded and reached the row;
  unparsable or missing totals are None, not 0. `PYTHONPATH=src .venv/bin/pytest
  -q tests/test_host_capacity.py tests/test_host_capacity_reading.py
  tests/test_memory_stat_reading.py` -> 69 passed; `tools/check_parsing.py`
  PASS. Live smoke on the real slice at 05:51Z: memory_full 0.0, memory_some
  0.0, memory_full_total_us 16778566326, memory_some_total_us 18681820267.

Follow-up for health (owner of the closure): once two retained rows carry the
totals, compute the interval `some` and `full` stall fractions per tick and
compare rows where the interval `full` is below 5 (`NORMAL`) with rows where
the avg60 `full` disagrees; that is the replay count the Nov-1 review asked
for. Revert: remove the two observation keys and `cgroup_pressure_total()`.

Limits: the 4 paired rows so far are all NORMAL at <= 0.03, so whether `some`
or the interval delta separates from `full` is not measured yet. No threshold
is set.
