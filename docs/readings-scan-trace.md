# Reading a readings scan's stage trace

The readings scan writes one timestamped line per stage while it runs. When a scan is
slow or cut, these lines say where it got to. Set `site` to the absolute path of your
site home.

## Where the files are

Each scan has its own id, and its files are keyed by that id under `$site/signals/`:

- `readings-scan-trace-<scan_id>.txt`: the stage trace, described below.
- `readings-scan-stack-<scan_id>.txt`: the thread stacks, written only if the scan
  is still running 570 s in. A scan killed earlier can leave an empty file.
  The readings producer cuts a scan at 600 s (`duties.json`). Python's `faulthandler` labels its
  570 s diagnostic dump `Timeout` even when the scan later succeeds; a completed
  scan appends an explicit success note to the retained dump. Use that note, the
  stage trace and the producer journal together to distinguish a slow success
  from a cut or failed scan.

A scan that finishes cleanly removes its trace, unless one of its measured stages
(snapshot, local-readings) took more than 30 s (`SLOW_STAGE_TRACE_S`), the whole scan
took more than 90 s (`SLOW_SCAN_TRACE_S`, so a scan whose cost is spread between
stages is still kept), or its snapshot time is unknown. A trace is also kept when the
producer kills the scan, or when the stack dump fired, because that trace is the only
stage evidence of the slow run.

A completed scan appends one JSON line to
`signals/readings-scan-timing.jsonl`, with `scan_id`, `snapshot_s` (seconds the
snapshot stage took), `local_readings_s` (seconds the local-readings stage took),
`total_s`, the host lines at the snapshot's start and end, and `snapshot_cost`: what
the snapshot stage consumed, as `wbytes` (write bytes charged to it) and the
`psi_mem_some_us`, `psi_mem_full_us`, `psi_io_some_us`, `psi_io_full_us` stall-time
changes (host PSI `total`, in microseconds) and `cg_psi_mem_some_us`,
`cg_psi_mem_full_us`, `cg_psi_cpu_some_us`, `cg_psi_cpu_full_us` (the calling
cgroup's own `memory.pressure`/`cpu.pressure` `total` changes, same markers). The stage line carries each pressure as
`avg10/total` for `some` and then for `full`; the cost uses `total` because `avg10` is a
decaying ten-second average that falls whenever the host quiets down, so subtracting two
samples gave a negative number and the cost read `null` on 42 of 90 rows as if pressure
had never been measured. A cost field is `null` when either host line lacked it or a
counter went backwards, never 0; rows written before the totals were recorded have only
`avg10` and read every `*_us` field `null`.
`snapshot_started_at` and `snapshot_finished_at` are the epoch seconds on the
snapshot's `:start`/`:done` trace lines (both `null` without those markers), so a row
joins to host logs without looking up the discovery receipt. `snapshot_memory_events`
carries `high` and `max`, the delta of the readings-service cgroup's `memory.events`
counts across the snapshot, measured at the same two markers; an unreadable count or a
counter reset is `null` with the cause in `reason`, never 0, and an older trace without
the fields reads both `null` with its reason. The same line adds
`snapshot_tape_read_s` (snapshot start to `tape-read:done`) and
`snapshot_verify_child_s` (`tape-read:done` to `verify-child:done`). Both are `null`
when the trace has no such markers (an old trace, or a snapshot served from cache);
they split the snapshot even when a scan under the 30 s threshold deletes its trace.
On the one-pass snapshot path framing, facts and record verification share one Rust
stream and the trace carries `stage:snapshot:combined-pass:done` instead: both fields
are `null` and the split is unknown, never 0, while `snapshot_s` is the whole pass.
`snapshot_tape_bytes` is the tape's size before the read (`null` when the stat
failed), so `snapshot_cost.wbytes` can be read against the tape even after the
trace is gone. `pre_snapshot_s` and `post_snapshot_s` are the scan's seconds outside
the snapshot, and `largest_gap` is the widest window between two events; a tie
keeps trace order, so when a stage's `:done` and the next `:start` share a rounded
millisecond, the gap is named from the recorded `:done`, not by sorting event names.
On a scan with no inner markers it repeats the snapshot span, which means "no finer
evidence", not an extra cost. Rows with the cost fields exist only since 2026-12-20 22:36Z, so
an older row's missing `snapshot_cost` says when the field was added, not that the
scan wrote nothing: read an older row's snapshot against its retained trace.
This includes scans that finish after a stack dump. Match the row to the scan ID
in the producer journal. A missing row or timing value leaves the timing unknown.
Use the retained trace for stage details on slow or cut scans. On the retained
traces to 2026-12-20 the snapshot's seconds tracked its write total (Spearman rho
0.55) far more than host memory pressure (rho 0.18), so read a slow snapshot with
its `snapshot_cost.wbytes` first. The `psi_mem`/`psi_io` fields are the host's PSI, which is
shared with other plants and is context, not attribution; the `cg_psi_mem`/`cg_psi_cpu`
fields are the calling cgroup's own pressure (the readings-service cgroup, inside the
plants slice), so a slow scan can be read against its own memory/CPU stall time.
On 2026-12-20 the 19:38Z
scan took 27.974 s with `psi_mem` 88.57/0.69, while the 19:48Z scan took 6.245 s
at 96.86/75.71 during the same neighbor memory-throttled cgroup. Treat root PSI as
host background; use `snapshot_cost.wbytes`, and the tape-read/verify-child split
when the trace has it (a `combined-pass` trace has no split), for what this scan did.
Writes are the usual explanation, not the only one: a slow `combined-pass` snapshot
can be CPU starvation with ordinary writes. On 2026-12-21 the 16:07:44Z scan took
86.756 s for a 25,096,192-byte pass over a 299.8 MB tape, with
`cg_psi_cpu_some_us` 37.2 s and `cg_psi_cpu_full_us` 35.6 s (cgroup `cg_psi_cpu`
avg10 rose 11.44 -> 58.13), while host `psi_mem_some_us` was 0.79 s,
`psi_io_some_us` 4.1 s and `cg_psi_mem` 0; the preceding scan took 9.4 s and the
following scans 5.5 s and 7.1 s, with cgroup CPU stall under 0.2 s. Read `cg_psi_cpu_*` against
`wbytes` before attributing a slow snapshot to writes; the combined pass keeps no
sub-split, so how much of a CPU-starved pass was tape read and how much verify
stays unknown.

A scan can write several times the tape. On 2026-12-20 the 09:09Z snapshot wrote
913 MB over a 297 MB tape in 82.2 s and the 09:20Z one wrote 2020 MB over the same
tape in 144.8 s, while the median snapshot in that day's wave was 4.6 s. That is
not tape size but rework inside the snapshot (the verified-store path), so a
multi-GB `wbytes` with a small `snapshot_tape_bytes` is the signature to look
for, not a bigger tape.

## One line per stage

```
1747391234.517 +0.004s enter | wbytes=18432 psi_mem=0.00 psi_io=3.21 cg_mem_high=0 cg_mem_max=0
```

(The values above are illustrative.) The fields, in order:

- **Epoch seconds** (three decimals). It lines up with the producer's
  journal `start=` time, so you can split time before the scan started from time
  inside it.
- **`+N.NNNs`**: seconds since the scan began, on a monotonic clock.
- **Event**: the stage name (below).
- **`wbytes`**: cumulative write bytes charged to the scan process and its reaped
  children. A stage can pick up a child's earlier writes when it reaps that child.
  The counter includes some writes that are cancelled before reaching storage.
- **`psi_mem` and `psi_io`**: the host's memory and I/O pressure, the PSI `avg10`
  values at that moment. A value shown as `?` means that file could not be read; the
  scan does not fail for it.
- **`cg_mem_high` and `cg_mem_max`**: the calling cgroup's cumulative
  `memory.events` `high`/`max` counts at that moment, so the timing row can subtract
  the snapshot's two markers. `?` means the membership file or `memory.events` could
  not be read; the scan does not fail for it.
- **`cg_psi_mem` and `cg_psi_cpu`**: the calling cgroup's own `memory.pressure` and
  `cpu.pressure` bodies, encoded like the host `psi_mem`/`psi_io` fields
  (`avg10/total` for `some` then `full`). `?` means that file could not be read; the
  scan does not fail for it.

Each line is opened and closed when written, so a killed scan still keeps every stage
it reached.

## The stages, in order

1. `enter`: the scan started.
2. `sample:start` and `sample:done`: the host sample for the readings. Between them the
   sample writes its own stages, in this order: `stage:snapshot:start`,
   `stage:snapshot:tape-bytes=N` (the tape's byte size before the read, `N` in bytes;
   `None` if it could not be stat'ed), then either `stage:snapshot:tape-read:done`
   (the tape framing finished) and `stage:snapshot:verify-child:done` (the
   `mishe-records` child finished verifying and kinds were attached), or
   `stage:snapshot:combined-pass:done` when framing, facts and verification ran in
   one `mishe-snapshot` pass (no split is observable), and `stage:snapshot:done`
   (the one tape snapshot),
   then `stage:tape-readings` and
   `stage:tape-readings:done` (the whole-tape readings), with the evidence stages —
   `stage:evidence:named-records`, `stage:evidence:census` and `stage:evidence:hash`
   (each `:start` and `:done`) — reported inside the tape-readings window, then
   `stage:mind-treadmill`, `stage:mind-docs-treadmill`, `stage:mind-loop-stall`,
   `stage:mind-watch-wait` and `stage:seed-settle-result-mix` (each `:start` and
   `:done`), then `stage:patch-invariant`, `stage:patch-dv-binding`,
   `stage:local-readings`, `stage:body-network-readings` and `stage:host-readings`
   (each `:start` and `:done`), then the observed groups
   `stage:observed:import-roots`, `stage:observed:release-retention`,
   `stage:observed:repo-readings`, `stage:observed:coord-readings` and
   `stage:observed:session-readings` (each `:start` and `:done`). A cut between
   `sample:start` and `sample:done` is named by the last of these lines.
3. `publication`: the receipt was written.
4. `notification`: the scan's notification was sent. A failure here does not roll back
   the receipt.

If the scan raises, the trace ends with `failed <ErrorType> at <stage>`, naming the
last stage the attempt reached.

## Reading a cut scan

- A trace that stops after `sample:start` with no `sample:done` means the cut landed
  inside the host sample.
- A trace that stops at `enter` means the scan never reached the sample.
- Compare `wbytes` across lines to locate an increase in write accounting. Pair
  it with live child counters and the service cgroup's device counters to
  investigate attribution and writeback.
- If `psi_io` is high on the same lines, the host was under I/O pressure; if
  `psi_mem` is high, memory pressure. Both high at once is not enough to name a cause
  on its own. Check the stack dump for which call was blocked.

If the readings unit reports `status=9/KILL`, check the user journal for other
units killed at the same time. Compare their timestamps with the `at` field in
`/var/lib/mishe-containment/tripped` or the archived `tripped-*.json` records.
Rearm may already have cleared the marker. A matching containment stop explains
how the scan ended. Use the stage trace to locate where it ended and the guard's
probe observations to investigate what prompted the stop.
