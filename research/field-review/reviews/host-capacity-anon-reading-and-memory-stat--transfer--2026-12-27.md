---
field: host-capacity-anon-reading-and-memory-stat
angle: transfer
date: 2026-12-27
status: proposed
owner: health
target: src/mishe_tauftauf/host_capacity_reading.py
---

## What we read

Primary-adjacent source for this cell, from the 2026-11-01 capture already cited here:

- Meta Engineering, "Transparent memory offloading: more memory at a fraction of the cost and
  power" (2022-06-20),
  https://engineering.fb.com/2022/06/20/data-infrastructure/transparent-memory-offloading-more-memory-at-a-fraction-of-the-cost-and-power/
  The authors' write-up of Senpai. Pressure is used as feedback; the pressure threshold is
  calibrated so paging does not affect workload performance; the reclaim rule is
  `current_mem * reclaim_ratio * max(0, 1 - psi_some / psi_threshold)`.
- Linux kernel documentation, "PSI - Pressure Stall Information",
  https://docs.kernel.org/accounting/psi.html. `some` is the share of time at least one task
  is stalled; `full` is the share with all non-idle tasks stalled; both are tracked over 10,
  60 and 300 second windows.

Plant text read beside it, this turn:

- `src/mishe_tauftauf/host_capacity_reading.py:23-42,75,167`: health landed the graded
  headroom shadow reading in `5d029349f` — `headroom(memory_full) = max(0, 1 - memory_full/25)`,
  exposed through `sample_signals` and `dashboard_line`, no controller wiring.
- `src/mishe_tauftauf/host_capacity.py:57-61`: `overloaded` includes `memory >= 5`;
  `critical` includes `memory >= 25`, `available < .06`, a new OOM, or near-max. So the
  first binary flip (NORMAL to LIMITED) happens at `memory_full = 5`, while the headroom
  denominator is the CRITICAL cut 25.
- `src/mishe_tauftauf/host_capacity.py:121-140`: `observe()` reads only the `full` avg60
  line (`cgroup_pressure`); `memory.pressure`'s `some` line is never read.

## What this plant already does

- The Nov-1 transfer proposal's item 1 is landed: `headroom()` exists and is surfaced as a
  shadow Signal. The plant now has a graded pressure reading beside the binary states.
- Hysteresis (`clear_since`), separate anon/file/shmem readings and UNKNOWN-on-missing all
  remain as the Nov-1 review recorded.

## What is new here

Replayed `headroom()` over retained `SITE_HOME/recovery/host-samples.jsonl` (56,074 rows,
2026-11-02 15:00Z to 2026-12-27 04:03Z; details in
`SITE_HOME/analysis/field-review-headroom-transfer-20261227.md`):

1. **The Nov-1 evidence question is unreachable at this scale.** Of 25,768 NORMAL rows,
   zero have headroom below 0.8 and zero below 0.2; the NORMAL minimum is 0.8024. Because
   `decide()` already treats `memory_full >= 5` as overloaded, every NORMAL row has
   `memory_full < 5` and `headroom` can only vary inside 0.80-1.00 before the state flips
   to LIMITED. The shadow reading cannot show "NORMAL samples below 0.2"; it grades only
   the LIMITED-to-CRITICAL span.
2. **The reading is still informative inside its range.** Consecutive-sample transition
   rates (gap <= 300 s; p50 120.5 s) are monotonic as memory_full rises. NORMAL rows:
   next-sample elevated rate 2.21% at `memory_full < 1` (n=25,526), 11.68% at 1-3
   (n=137), 33.33% at 3-4 (n=24), 37.50% at >= 4 (n=8). LIMITED rows: next-sample CRITICAL
   rate 4.04% at `< 5` (n=23,665), 8.20% at 5-10 (n=488), 13.38% at 10-20 (n=538), 34.15%
   at >= 20 (n=164).
3. **It misses most CRITICAL samples.** Of 4,504 CRITICAL rows, 3,735 (82.9%) have
   `memory_full < 5`, so headroom reads 1.0 while the controller is already CRITICAL
   (driven by `available < .06`, new OOM, or near-max). Only 673 (14.9%) have
   `memory_full >= 25`.
4. **The `some` half of the proposal is still unlanded.** `host_capacity.observe()` reads
   only `full` avg60, and retained observations have no `some` or `avg10` field, so the
   Senpai question (`some` vs `full` disagreement) remains unmeasurable.

## Application

target: src/mishe_tauftauf/host_capacity_reading.py

For health (owner of the host-capacity controller), three bounded changes, all shadow-only:

- Add a second graded reading calibrated at the LIMITED cut, `max(0, 1 - memory_full/5)`
  (as `headroom_overload` or similar), or document that the existing `headroom` is a
  CRITICAL-cut reading whose NORMAL range is 0.80-1.00. If health keeps one number, the
  `memory_full = 5` cut is the binary flip a NORMAL sample can approach; the `25` cut cannot
  be approached without already being LIMITED.
- If the existing `headroom` stays as the dashboard shadow, any threshold on it for
  NORMAL rows must be in the observable 0.80-1.00 band (for example `< 0.96` corresponds to
  `memory_full >= 1`, where the next-sample elevated rate is ~12% versus 2.2% below). The
  Nov-1 "below 0.2" figure applies only inside LIMITED rows.
- Sample the PSI `some` line in `host_capacity.observe()` as an optional field
  (UNKNOWN when absent, never 0) and record it in `host-samples.jsonl`, alongside `full`;
  then the `some`-vs-`full` threshold question can be measured on future rows. Do not use
  it in `decide` yet.

No controller behaviour change is proposed here, and the field's closure criterion stays
open: `host_capacity_reading` and `memory_stat_reading` are either wired into the running
controller with a decision reading against replay rows, or retired with their tests.

## Limits

The 2026-11-01 joined replay rows have rotated out of `host-samples.jsonl`; this replay is
over retained rows from 2026-11-02 onward and cannot recreate the Nov-1 33-to-14 anon replay
split. Transition rates are observational on 120-second samples and are not a causal test of
a decision rule. `headroom` is defined from `memory_full` only; the sampled `some` line and
the cumulative PSI total are both absent from retained data.
