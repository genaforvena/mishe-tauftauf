---
field: host-capacity-anon-reading-and-memory-stat
angle: misread
date: 2026-12-27
status: applied
owner: health
target: src/mishe_tauftauf/host_capacity_reading.py
integration-commit: 40a296c7a82c1dbb9be08fbf20969222bc55e313
integration-evidence: tests/test_host_capacity_reading.py
---

## What we read

Primary source, kernel cgroup v2 documentation: https://docs.kernel.org/admin-guide/cgroup-v2.html
Memory Interface Files section, read 2026-12-27 via the 2026-11-01 capture recorded in
`research/field-review/reviews/host-capacity-anon-reading-and-memory-stat--misread--2026-11-01.md`:

- memory.stat `file`: "Amount of memory used to cache filesystem data, including tmpfs and shared memory."
- memory.stat `shmem`: "Amount of cached filesystem data that is swap-backed, such as tmpfs, shm segments, shared anonymous mmap()s".
- memory.high: "Memory usage throttle limit." ... "the processes of the cgroup are throttled and put under heavy reclaim pressure."
- The page never calls the `file` category wholly reclaimable; only `slab_reclaimable` carries reclaimability wording.

Plant source read beside it, at HEAD after commit 40a296c7a:

- `src/mishe_tauftauf/host_capacity_reading.py:1-15`: the module docstring now says
  "memory.current includes file memory. The kernel's file category is cached filesystem data
  including tmpfs and shared memory; the shmem share is swap-backed, so file is not all
  droppable cache, and memory.high is a throttle that triggers reclaim pressure." It also
  no longer claims the kernel holds the slice near high or that current/high parks near 0.9;
  the 33→14 replay reduction is scoped to joined rows (15,384 of 47,117 host rows); the PSI
  refault attribution is marked unverified because `replay.py`/`result.json` do not emit it.

## What this plant already does

- `src/mishe_tauftauf/memory_stat_reading.py` and `memory_stat_text.py` decode anon, file and
  shmem as three separate keys (`MEMORY_STAT_KEYS = ("anon", "file", "shmem")`) and return
  UNKNOWN on a missing or unparsable key.
- `src/mishe_tauftauf/host_capacity_reading.py` keeps anon, file and current apart; `decide_anon`
  never reads `file`, and `memory_full` UNKNOWN is handled explicitly.
- Commit `40a296c7a` (field-review wake, 2026-12-27 03:11Z) applied the Nov-1 misread review's
  claim-1 docstring replacement; claims 2 and 3 had already landed (`d74440443`, `e7b8189c8`).
  Follow-up commit `e56597bd6` (docs) corrected the remaining "reclaimable file cache" wording
  in `checks/plants-scope-memory-headroom.py`, `duties.json`, `docs/outer-windows.md` and
  `docs/reference-signals.md`.

## What is new here

This revisit closes the cell: the body text now matches the kernel's own wording, and the
unverified claims are marked as such instead of stated as facts. Two things stay open and are
recorded, not papered over:

1. The replay still cannot measure the shmem share of `file`, because the driver records only
   anon, file and current. If the lifeline tape carries `shmem`, that is the measurement that
   would decide how much of `file` is actually swap-backed.
2. Wiring `host_capacity_reading`/`memory_stat_reading` into the running controller, or retiring
   them with their tests, is the field's closure criterion and remains open (the closure text
   is in `research/field-review/fields.json:138`).

## Application

target: src/mishe_tauftauf/host_capacity_reading.py

Already applied in commit `40a296c7a`; verified this revisit:

- `python3 -m py_compile src/mishe_tauftauf/host_capacity_reading.py` passes.
- `PYTHONPATH=src python3 -m pytest -q tests/test_host_capacity_reading.py tests/test_memory_stat_reading.py`
  passes (16 tests) against HEAD.
- `python3 research/field-review/field_review.py --repo . check` passes the review contract.

This file lands the revisited cell so the exhausted-grid rotation advances past
`host-capacity-anon-reading-and-memory-stat--misread` (its newest landed review was the oldest,
2026-11-01). No new behaviour change is proposed here.

## Limit

This review verifies the docstring text against the kernel wording and the existing tests; it
does not rerun the replay driver, and it does not decide whether the anon rule should be wired
into the controller.
