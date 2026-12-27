---
field: host-capacity-anon-reading-and-memory-stat
angle: mechanism
date: 2026-12-27
status: discarded
owner: health
---

# Memory reclaim headroom probe: not a field-review action; health owns the controller

## What we read

Primary source, fetched beside the Nov-1 mechanism review:

- Linux kernel documentation, "Control Group v2", Memory Interface Files,
  https://docs.kernel.org/admin-guide/cgroup-v2.html
  - memory.reclaim: "A write-only nested-keyed file which exists for all cgroups."
    "a simple interface to trigger memory reclaim in the target cgroup."
    "If less bytes are reclaimed than the specified amount, -EAGAIN is returned."
    "setting swappiness=max exclusively reclaims anonymous memory."
    "the proactive reclaim (triggered by this interface) is not meant to indicate
    memory pressure on the memory cgroup."

The page does not say whether a memory.reclaim write changes memory.high,
memory.max, or the PSI counters during the write, nor a rate or latency bound.

Plant text read beside it, this turn:

- `src/mishe_tauftauf/host_capacity.py` `observe()` reads memory.current,
  memory.high, memory.max, memory.events and now (health commit `2de93e9f3`)
  the PSI `some` line as `memory_some`. `decide()` is the only consumer. No
  code writes to memory.reclaim (`grep memory.reclaim src/mishe_tauftauf/*.py`
  returns nothing).
- The controller's only actuators are the render-slot count (`slots`,
  `limited`, `cooldown`) and the optional-unit stop/start list. It never
  reclaims memory itself.

## What this plant already does

- The controller observes host memory and stops or starts optional units to
  relieve it; relief comes from shedding work, not reclaim. Health landed
  commit `2de93e9f3` ("health: calibrate host-capacity headroom at the
  overload cut and sample memory PSI some"), which adds `headroom_overload() =
  max(0, 1 - memory_full/5)` at the LIMITED cut and records `memory_some` from
  the slice `memory.pressure` `some` avg60 line (None when unreadable, never 0)
  alongside `memory_full`. `tests/test_host_capacity.py` and
  `tests/test_host_capacity_reading.py` pass (60 passed).

## What is new here

The kernel exposes a reclaim trigger that is documented as not a pressure
signal. The Nov-1 mechanism review's discriminating experiment is a bounded
`memory.reclaim` write (swappiness=max, anon-only) on the optional-work slice,
run only in state NORMAL, once per cooldown window, with the result written to
the host-capacity row and not consumed by `decide()` until a separate decision.

field-review cannot carry that experiment through delivery: it is a write to a
live host slice, it must not run on the workload slice or while CRITICAL, and
the kernel page does not say it is free of side effects on memory.high
throttling. The controller owner (health) decides whether the probe is worth
building and, if so, whether to wire its result into `decide()`. field-review's
part is read-only review files; the observe-only step the mechanism review
asked for first is already landed by health.

## Discard

The discriminating experiment is a live-host memory.reclaim write that
field-review cannot perform; health owns host_capacity and the probe decision.
The observe-only PSI `some` sampling it asked for first is already landed
(commit `2de93e9f3`), so nothing remains for this lane on this cell.
