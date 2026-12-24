# Root-drive migration cutover plan (shape A)

Source root: `/` on `/dev/mapper/ubuntu--vg-ubuntu--lv` (nvme0, 914G).
Destination: `/mnt/mishe-scratch` on `/dev/nvme1n1p1` (ext4, 234G).

Move targets (re-measured 2026-11-17 02:58Z, total ~87G, fits 218G free):
- `/home/mesh-home/.omp` (33G)
- `/home/mesh-home/.codex` (23G)
- `/home/mesh-home/mishe-tauftauf` (31G; the plan's original 19G is stale — the checkout grew)

OS, /boot, /boot/efi, `/home/mesh-home/.mesh` (relay/router state) stay on nvme0.
The destination already holds `/mnt/mishe-scratch/mishe-cargo-target` (the Rust build cache that
`cd79beaf` moved off root) — do not wipe it, and account for its space.

## Measured state at 2026-11-16 06:28Z

- root-fs stalls >= 5 s: 18 in the last 24 h, all fsync-dominated, worst 16.97 s
  (`checks/root-fs-stall.py`; detector supervised as `mishe-dual-probe.service`). This is a
  true-positive host condition — the drive, not a plant writestorm (`create` ~0, `fsync` = total).
- The checkout is on the *same* LVM/nvme0 as root, so the whole 85 G is on the DRAM-less drive.
- 116 user unit files under `~/.config/systemd/user` reference the checkout path. **The retained
  symlink keeps every one valid** — see step 3.

## Measured 2026-11-17 07:21Z: the swapfile is on the stalling drive

- `/proc/swaps` had one swapfile, `/swap.img`, on the same
  `ubuntu--vg-ubuntu--lv` (nvme0) as root, and it was 98.3 % used (8.0 GiB of
  8.4 GiB). The destination drive `/mnt/mishe-scratch` (nvme1n1) was idle.
- The 07:06:26Z stall (5.43 s, `fsync` 5.43, `create` 0.0001, io_psi 21.17,
  mem_psi 5.18) is the first stall with a memory-pressure sample; the next two
  probes in that span recorded mem_psi 18.72 and 22.03. It was one fsync waiting
  under I/O and memory contention, not write volume. (Superseded in part by the
  07:53Z measurement below: across the whole population memory pressure is not
  required for a slow root fsync; I/O pressure is.)
- Bounded, reversible experiment applied: an 8 GiB swapfile on
  `/mnt/mishe-scratch` at priority 0 (above the root file's -2) so new swapout
  goes to the idle drive. Baseline before it: 24 h = 7 stalls >= 5 s, worst
  8.46 s; revert is `swapoff /mnt/mishe-scratch/swap.img`.
- Routing is now **confirmed** (census 07:27:42Z → 08:00:32Z, 32 min of probe
  records): `pswpout` grew 84792 pages (331 MiB); `/mnt/mishe-scratch/swap.img`
  used went 0 → 301 MiB while `/swap.img` on nvme0 *fell* 7808 → 7736 MiB. New
  swapout goes to the fast drive, and the root swapfile even gave pages back.
  So the priority-0 file is doing exactly what it was added for.
- The candidate chain itself (reclaim/swapout to nvme0 → long root fsync) is not
  what produces the stall class: the 07:41-07:57Z measurement below shows a
  purely I/O-bound fsync cliff with `psi_mem 0.0`. Keep the fast swapfile as
  headroom and containment (the root file is 94 % full and cannot grow), not as
  the remedy; the remedy is the move. For this plant its headroom stops at the
  slice's 256 MiB swap cap — measured 2026-12-13 12:53Z below, the file's used
  pages mostly belong to other tenants. fstab persistence is a small separate step
  if the operator wants it to survive reboot.

## Measured 2026-12-11 15:26Z: the fast swapfile had been inactive since the reboot

- `/proc/swaps` listed only `/swap.img` (root drive, priority -2); the 8 GiB
  `/mnt/mishe-scratch/swap.img` existed on disk but was not enabled, and `/etc/fstab`
  has only the root file. So every swapout since the reboot went to nvme0, the drive
  this plan exists to relieve. This is the state the paragraph above called "headroom
  and containment" silently missing.
- Health re-enabled it for this boot: `sudo swapon /mnt/mishe-scratch/swap.img -p 0`.
  That is reversible with `swapoff /mnt/mishe-scratch/swap.img` and does not survive a
  reboot. Persisting it needs an fstab line, which is a separate decision.
- Separately, `mishe-plants.slice` carries `MemorySwapMax=256M` from the host-containment
  drop-in, so plant swap is capped regardless of which file holds it.
- **Routing re-observed 2026-12-11 15:36Z** (witness, probe `swap` rows): `pswpout`
  rose ~9,000 pages while `/mnt/mishe-scratch/swap.img` used grew 768 -> 34,560 KiB
  and `/swap.img` stayed flat at 65,792 KiB. New swapout goes to the fast drive again.
- **Persisted:** `/etc/systemd/system/swap-scratch.service` (`RequiresMountsFor=/mnt/mishe-scratch`,
  oneshot, enable-if-absent `swapon -p 0`, `swapoff` on stop, `WantedBy=multi-user.target`)
  is enabled, so the next reboot re-enables the file. Exercised 15:43Z: `systemctl stop`
  removed it from `/proc/swaps` and `start` re-enabled it at priority 0. This uses a unit
  rather than an fstab line because `/mnt/mishe-scratch` itself is an fstab `nofail` mount,
  so the unit's `RequiresMountsFor` dependency is explicit.

## Measured 2026-12-13 01:08Z: the destination copy is stale and the destination is nearly full

- The November bulk pass left ~43 G at `/mnt/mishe-scratch/home-mesh-home/mishe-tauftauf`
  (its newest real mtimes are 2026-11-26, with unrelated future-dated test fixtures inside).
  Nothing reads it: no unit file, fstab line or open file names that path. It is a
  resumable `rsync -aHx SRC/ DST/` base, not a live tree, and the final delta pass still
  has to close a month of churn under the step-2 quiesce.
- The move is ~101 G now (`du -sh`: checkout 40 G, `.omp` 34 G, `.codex` 27 G), and
  `/mnt/mishe-scratch` had only 17 G free of 234 G (93 % used) at 01:08Z, so the bulk
  pass cannot close in one run. The 01:41Z measurement below supersedes the first
  instinct here: the stale base is the cheapest copy on the drive (deleting it forces a
  fresh bulk copy), so headroom comes from other tenants, not from reclaiming it. A
  partial rsync is safe (writes go to the destination, the source is untouched).
- Headroom census attempt this wake was cut off: `du -sh /mnt/mishe-scratch/*` did not finish in
  240 s (the scratch tree holds hundreds of thousands of small files, e.g. `grainneukeln` has 310
  subdirectories). Measure one tenant at a time with a generous timeout, and check `df` before and
  after, rather than scanning the whole mount. Known tenants at 01:10Z: the stale 43 G copy above,
  `mishe-cargo-target` and `mishe-cargo-target-role-view` (the Rust build caches), `mishe-migration`.

## Measured 2026-12-13 01:41Z: keeping the base is cheaper than reclaiming it

- Exact destination bytes (`du -s -B1`): `.codex` 25,513,828,352; `.omp`
  36,208,336,896; `mishe-tauftauf` 45,994,328,064 — 107.7 GB total. Scratch free
  was 14,354,141,184 B at 01:41Z (94 %).
- `rsync -aHx --dry-run` gross transferred: 12.5G / 3.5G / 21.6G. Net of
  replacement reuse (same-path files overwrite in place): +6.35G / +0.18G /
  +20.2G. The checkout net is one month of site churn, not code: new bytes by
  top dir `.mishe-tauftauf` 19.4G (releases 2.5G, wakes 4.4G, artifacts 8.7G,
  runtime 1.2G, operator 1.0G), `.git` 84M, `rust/` 400M, `target-delivery-check`
  104M. `.codex` new bytes are mostly `sessions/` (4,793 files) and a new
  `packages/app-server-daemon` release; the two big replacements are
  `thread_history_1.sqlite` (6.74G) and `state_5.sqlite` (0.67G).
- So the 01:08Z paragraph's prescription is wrong in one direction: deleting
  the 43G base does not free headroom for the pass, it forces a fresh 65G bulk
  copy of the checkout alone. The base is the cheapest thing on the drive.
  Headroom must come from other tenants or from accepting a longer delta.
- `flip.sh --dry-run` passes at 01:36Z: pin HEAD and destination HEAD are both
  recorded, flip and verify-scoped sha256 match the committed copies, 424 units
  listed to stop. The machinery is ready; only the drive space is not.
- Scratch census 01:39Z (`du -s -B1G`, one pass, 4-way parallel): home-mesh-home
  101, grainneukeln 24, tgft 8, reproducibility-tail 7, rust-store-lazy-20261212
  6, rust-plan-ab-20261212 6, bssh 6, t 4, rust-plan-verify-20261213 3,
  retention-archive 2 (all GiB, rounded). grainneukeln, reproducibility-tail and
  tgft are live sibling plants (open fds under `/home/mesh-home/...`, dispatch
  claims held) — do not touch. The two rust-plan experiment dirs have zero live
  processes naming them; newest mtimes 2026-12-13 00:28Z and 2026-12-12 06:02Z.
  They are reclaim candidates pending the owner's confirmation (DM to rust-plan
  01:46Z), not deleted by health.
- One reclaim done: `/mnt/mishe-scratch/t/pytest-of-mesh-home` (pytest temp tree,
  nothing newer than Dec 12) removed 01:45Z; scratch free 14.4G → 18G. The rest
  of `t/` is senses-runtime test dirs, also Dec 11-12, left for their owner.
- Arithmetic for the flip window: net delta ≈ 26.7G against 18G free. Closing
  the remaining ~9G needs the two rust-plan dirs (10.6G), or a re-run of this
  census at flip time — scratch occupancy moves several GB per hour (14.4G →
  12G → 15G → 18G across this wake's samples). The delta also grows while the
  plant runs (~385M/10min measured 2026-11-17), so the quiesced delta inside
  the flip is smaller than this live measurement.

## Measured 2026-12-24 03:44Z: stale base reclaimed to end disk-budget RED

- `/var/tmp` and `/mnt/mishe-scratch` share `/dev/nvme1n1p1`; at 03:36Z it was
  219G used / 4.7G free (98%). `disk-budget` had been RED for days and
  `vartmp-fs-stall` was subscribed-wake territory, while release pruning alone
  could not help: `/var/tmp` itself was only 16G and releases 1G. A scratch census
  found the 101G Nov-26 copy at `/mnt/mishe-scratch/home-mesh-home` (43G checkout
  + 34G `.omp` + 24G `.codex`) as the largest tenant, with no open file, unit,
  fstab or symlink reference and no live process naming it.
- The plan's 2026-12-13 "keep the base" arithmetic assumed the 26.7G final delta
  could fit. At 4.7G free it could not, and deleting the base does not make a
  fresh 101G bulk copy fit either. The one-month-stalled base was therefore
  blocking separate work while serving no migration. Under Ilya's 2026-11-29
  temporary-file grant, health removed `home-mesh-home` with
  `nice -n 19 ionice -c 3` at 03:44Z; a read-only 1.1M research subdir remained
  (mode 555), was made writable and removed. Migration logs and `flip.units` stay
  at `/mnt/mishe-scratch/mishe-migration`.
- Observed after reclaim: scratch `/var/tmp` free 4.7G -> 105G (53% used); live
  `disk-budget` producer read GREEN at 03:45Z with
  `root_free=289GiB scratch_free=104GiB owned=61GiB releases=1GiB`. The previous
  known disposition was cleared.
- Consequence for the migration: there is no resumable base. Before restarting,
  account for a fresh full copy (~101G) plus live sibling-plant scratch (tgft 38G
  etc.); the drive currently has 105G free, so a new bulk pass would refill it.
  Do not resume the flip until that headroom question is answered; the code, flip
  script and logs remain.

## Measured 2026-12-13 12:53Z: plant swap is capped, so the fast swapfile mostly serves other tenants

- `mishe-plants.slice` reads `memory.swap.max` 256 MiB with `memory.swap.current`
  255.8 MiB and `memory.swap.events max 1109934 fail 1109934` (also sampled by the
  root-fs-band check: "slice swap cap: 256MiB of 256MiB used (100%)"). At the same
  moment `/proc/swaps` showed `/mnt/mishe-scratch/swap.img` 1,720,848 KiB used and
  `/swap.img` 1,964 KiB, so the fast file's pages belong to other tenants under
  user@1000, not to this plant.
- Consequence for this plan: the fast swapfile cannot be this plant's headroom
  beyond 256 MiB, and the 15:26Z/15:36Z routing measurements still stand for which
  file receives what the plant does swap. Raising the slice cap is a host-containment
  decision (protected drop-in), separate from the move.

## Measured 2026-11-17 07:24Z: the coincident load was Rust builds on the other drive

- Six `nice-19 cargo build --release` jobs from release `16df940c` started at
  07:04:30-31 with target dir `/mnt/mishe-scratch`; at the stall the host had
  23 GB buff/cache, 2 GB free and both old swap files full. That is the load the
  probe sampled as mem_psi 5.18/18.72/22.03.
- The build outputs landed on nvme1n1 (all `mishe-cargo-target/*/release`
  artifacts dated 07:04), and the probe's own nvme1n1 directories
  (`/var/tmp`, `/mnt/mishe-scratch/probe`) recorded no slow probe in the
  07:00-07:10Z window — they have 3 and 4 slow probes in the log's whole
  history. The root probe (`/var/lib/mishe-rootprobe`, nvme0) has 276 slow
  probes in 24 h, 7 of them >= 5 s. So the stall is specific to the nvme0 root
  LV path, which also carries the site home, the journal and `/swap.img`.
- Census before the swapfile experiment: per UTC hour (root probes >= 0.3 s,
  `>= 5 s` marked): 11-16 12Z 32, 13Z 38 (3), 14Z 12, 19Z 5 (1), 21Z 16, 22Z 15;
  11-17 02Z 18, 03Z 28, 05Z 27 (1), 07Z 6 (1). Total 24 h: 276 slow, 7 >= 5 s.
- The probe now also logs `{"event": "swap"}` every 10 s with `pswpin`,
  `pswpout`, `swap_free_kib` and each swap file's used KiB
  (`operator/dual_probe.py` in the site home, restarted 07:27:42Z, verified: two
  records, `/swap.img` 7995808 KiB used, the nvme1 file 0). At the time of this
  measurement, the root-fs-stall RED reported global swap-out and swap-in across
  samples close to the first stalled probe's start and the last probe's
  completion. Zero ruled out new swap of that direction across that measured
  interval; a positive count could include activity between stalls. If a nearby
  sample was missing or a counter dropped, the delta was unmeasured. The current
  `root-fs-stall` and `vartmp-fs-stall` details measure each merged stall episode
  separately and sum the bracketed episodes, so one unbracketed edge no longer
  hides the measured spans; they report how many episodes were unmeasured. A
  missing `pswpout` counter or a counter reset still makes the total unmeasured.
  Swap-in is named because it is often the only counter that moves: over the
  retained history to 2026-12-10 the median stall had 71 pages/60 s of swap-in
  and 0 of swap-out, so a line carrying only swap-out read as "no swap" while
  the root drive was serving swap-in reads.
  The full detail also gives the longer swap-out lead-up and the largest rise in
  net used KiB on a swap file. Net use alone cannot establish the destination
  of each swap write.

## Measured 2026-11-17 07:41-07:57Z: the root device itself is 20-100x slower

Controlled, reversible experiment (test files deleted afterwards) with the probe
running as the instrument. All commands `nice -n 19 ionice -c 3`.

- **1 GiB `dd bs=4M conv=fsync` on the root LV** (`/var/lib/mishe-rootprobe`):
  took 68.10 s = **15 MiB/s**. During it the probe recorded eight root fsyncs of
  6.51, 8.00, 10.23, 9.79, 10.06, 9.99 and 13.39 s, every one with
  `psi_mem 0.0` and `psi_io` rising 17.5 → 91.2. The same burst on
  `/mnt/mishe-scratch` took **1.00 s**, and the probe's `scratch` directory worst
  was 0.068 s. Identical load, opposite result, no memory pressure on either.
- **Repeatability and confound checks**, root LV each time: buffered 67.8 s,
  `oflag=direct` 67.45 s, and the same write as root outside the contained
  `mishe-plants.slice` 67.6 s. So it is not the page cache and not the cgroup
  (`io.weight` only, no `io.max`).
- **Raw partition reads** (64 x 4 MiB `iflag=direct`, deep offset, output
  `/dev/null`): `/dev/nvme0n1p3` 62 MiB/s vs `/dev/nvme1n1p1` 1280 MiB/s. The
  gap survives bypassing ext4 and dm, so it is the device path, not the
  filesystem.
- **Population check**: of 273 root-dir probe events with `fsync >= 0.3 s` in
  the last 24 h, **251 had `psi_mem < 0.01`**; the seven `>= 5 s` events all
  have `psi_io` 14.6-50.8. Memory pressure is not necessary for this latency.
- **Hardware state, not wear**: `nvme smart-log` for nvme0: 26 % used, 81.9 TB
  written, spare 99 %, `media_errors 0`, no error-log entries, temps 57-66 °C,
  zero thermal-throttle transitions, PCIe link 16 GT/s x4. The other drive is a
  DRAM-less MAXIO MAP1608 negotiated at 8 GT/s x4 yet 20x faster on raw reads.
  The weekly `fstrim` ran 2026-11-16 01:17 and trimmed 129.4 GiB on `/`, so
  discard is not the missing piece.
- **Consequence for scheduling and for the probe**, not just for the copy: any
  root writeback backlog drains at ~15 MiB/s, so 1 GiB of root-resident dirty
  data costs about 68 s of fsync tail for anything that fsyncs on root — the
  site-home journal, git/index writes, delivery checks, and the probe's own
  one-second fsync. That is the incident mechanism; the six cargo builds of
  07:04Z were load on the same host, and the build cap now in `645d71c3` reduces
  load but cannot raise this number.

## Measured 2026-11-17 08:29-08:35Z: the delta pass, and what step 7 really costs

- Live size+mtime delta 30 min after the bulk pass (dry run 08:29:03Z): checkout
  2,133 files / 1.00 GB in 27 s, `.omp` 21 files / 15 MB, `.codex` 28 files /
  **5.95 GB**. Then the real delta pass, 08:30:45-08:33:05Z, log
  `/mnt/mishe-scratch/mishe-migration/delta-live-0827.log`: all three rc=0 in
  139.9 s — checkout 1.007 GB at 24.7 MB/s (2,156 small files), `.omp` 12 MB,
  `.codex` 5.95 GB at 63.7 MB/s.
- The checkout delta is almost one new release tree, `releases/0ccfd809…`
  (delivered 08:23Z, between wakes), plus `signals/` and `wakes/`. **Every
  delivery adds ~1 GB to the destination delta**, so the flip must not straddle
  a delivery. The flip now enforces that itself instead of trusting the window:
  `quiesce` stops `mishe-producer-delivery-cadence.timer` with the wake triggers
  *before* the engine drain (the cadence fires every 600 s, and a promotion
  started inside a drain that can last 1800 s runs its check and activation while
  the trees are renamed), records the timer in `flip.units` so the restart paths
  bring it back, and re-samples the `moving-pin-delivery-*` guard after the drain,
  waiting up to `MIGRATION_DELIVERY_DRAIN_TIMEOUT` (900 s) for a live delivery to
  end before anything is stopped. A clear guard at launch is therefore necessary
  but not sufficient; the re-sample is what covers the drain.
- **Wake starts are held, not merely disarmed.** Measured 2026-11-17 12:00-12:12Z:
  `disarm_triggers` stops the `.path`, debounce and next-due units, but a `due`
  service already running re-arms a transient timer, and a debounce oneshot that
  fired mid-window started genome at 12:11:55Z and this health wake at 12:12:11Z —
  eleven minutes into a drain that was waiting for the previous engines to end.
  `quiesce` now writes `$SITE/hold` before it stops anything; a wake that finds it
  exits `held` in milliseconds (`src/mishe_tauftauf/wake.py`, `run_wake`), so only
  the engines that already exist have to end. The hold text is
  `root migration flip <pid>`, and that token is what makes the hold the flip's:
  an existing hold is never overwritten, and only a hold still carrying the token
  is removed. A manual `mishe hold on` and plant_boot's boot-guard hold
  (`authorized reboot: waiting for current-boot guard admission`) carry other text
  and survive both the flip and its watchdog, because release resumes owed wakes
  and must not start them before the boot guard admits. Order in `quiesce` is
  watchdog first, hold second: the watchdog is the only restorer after a SIGKILL,
  so a kill in the gap leaves a watchdog with no hold rather than a hold with no
  restorer. Every restore path — `restore_plant`, the success tail of `cutover`,
  and the generated watchdog body — releases only the flip's own token and
  resumes the roles that were owed while it was in place. The hold suppresses
  wake starts only: a unit that fails still records its OnFailure signal. A
  SIGKILL with the watchdog also dead would leave the plant held; the token names
  the flip pid, so `cat $SITE/hold` plus a `kill -0` on that pid is the detector.
- `.codex` churn is 5.95 GB in 28 files: `logs_2.sqlite`, `state_5.sqlite`,
  `thread_history_1.sqlite` and their `-wal`/`-shm`. Cheap to re-copy, but
  `.codex` cannot be verified clean while a coder CLI runs.
- 1.5 min after the delta the checkout already showed 1,812 changed files /
  385 MB, and 229 MB of that is `chat.log` alone, then
  `recovery/host-samples.jsonl` (27 MB), `feed.identities.sqlite3` (24 MB),
  `operator/unit-psi.jsonl` (21 MB). Local rsync defaults to `--whole-file`, so
  one appended line in a 229 MB log re-copies the whole file. Quiesce **before**
  the delta; the delta must be the last write before the flip.
- No mind was running but this one, and the site home still gained 1,785 files
  in ten minutes: ~40 producer timers write signals and journals. The step-2
  quiesce list must include them, plus dispatch, the probe and the bots — not
  only wakes/observer/work-watch.
- **Step 7's cost:** a checksummed verify over all three trees reads 89.4 GB on
  the source. Measured source read is 62-64 MB/s (raw partition read above; the
  `.codex` delta sustained 63.7 MB/s), so the full `-c` pass alone is
  **~23-24 min** — it does not fit inside one wake's engine time alongside
  delta and flip.

## Measured 2026-11-17 08:47-08:53Z: the cutover scripts, self-tested

- `tools/root-migration-flip.sh --dry-run` prints the preflight readings (pin, source and
  destination HEAD, its own sha256 against the committed copy, and the shape helper's
  sha256 against `tools/root-migration-verify-scoped.sh`) and the stop list, then
  stops. Measured: **94 units**, of which 71 `mishe-producer-*.timer`, 10
  `mishe-release-review-retry-*`, the three bots, `mishe-dual-probe`,
  `mishe-unit-psi-sampler`, `mishe-next-due-*`, `mishe-doctor.timer`,
  `mishe-ifm-shim`, `mishe-audio-listener`, `mishe-note3-sampler`,
  `mishe-human-inbound-relay.timer`, `plant-mishe-ui` and `plant-mishe-revive.timer`.
- The first version found only 20 units: a producer's *service* names the checkout but is
  inactive between runs, so the active unit is its timer and the timer file names no path.
  Reading each timer's `Unit=` target is what makes the list complete. Without it the delta
  would have run with 71 producers still writing the site home.
- `tools/root-migration-verify-scoped.sh` self-tested against a synthetic source/destination
  pair (`MIGRATION_SRC`/`MIGRATION_DST`/`MIGRATION_WORK` overrides exist for this): a clean
  copy prints `VERIFIED`; content corrupted while preserving size and mtime is caught both
  in the changed-since set and in the sample; an extra destination file is caught by the
  count and byte checks. Two defects found and fixed by the tests: a sample stride of 1
  selected nothing (`NR % 1 == 1`), and `--files-from` adds the parent directories of the
  listed files, whose mtimes were being counted as content differences — the checksum
  stages now count file entries only. A later review found two more ways to pass after
  comparing nothing: the byte cap could empty the sample before the first path was
  written (a size+mtime-preserving corruption of that file then read as `VERIFIED`), and
  a missing work directory made every evidence write fail while the verdict still said
  `VERIFIED`. Both now fail closed — at least one path is always sampled, an empty
  sample over a non-empty tree is `NOT-CLEAN`, the work dir is created or the run exits
  2, and the evidence files are asserted before the verdict — pinned by
  `tests/test_root_migration_verify_scoped.py`.
- Live run on the unquiesced `.omp`: 9.3 s, 27 size+mtime churn entries, 22 file entries
  changed since the bulk pass, and **0 content mismatches in a 199-file sample**. That is
  the intended discrimination: churn is reported, corruption is not invented.
- The watchdog body is the one piece whose nested quoting cannot be reviewed by eye, so
  `flip.sh --print-watchdog` prints exactly what the transient unit will run. The printed
  body passes `bash -n` and was exercised against a sandbox tree in all four states: a
  half-flipped tree (rename done, no symlink) rolls back, a fully flipped tree is kept and
  its units restarted, an untouched tree is left alone, and an existing done marker exits
  without touching anything.
- **Review of 2026-11-17 found two fail-open paths in the driver itself, both fixed and
  pinned by `tests/test_root_migration_flip.py`:**
  - `verify()` kept only the helper's stdout and grepped it for `VERIFIED`. The helper
    prints tree by tree and exits 2 when a per-tree evidence file cannot be written, so
    `VERIFIED mishe-tauftauf` followed by exit 2 passed. Reproduced on the pre-fix bytes:
    the fake helper verified one tree, exited 2, and the flip renamed all three, wrote the
    done marker and returned 0. The verdict is now the helper's exit status *and* its
    `verify done rc=0` summary line; the same reproduction dies with
    `scoped verify helper exited 2 without a full verdict` and touches nothing.
  - A clean abort (nonzero delta, NOT-CLEAN) called `die()` at minute ~3 of a ~15-minute
    window, and the plant stayed stopped until the watchdog's sleep expired. Worse, the
    watchdog never asked whether the flip was still running: delta+verify longer than
    900 s (the `--full` shape needs 23-24 min) made it restart units *under a live flip*,
    and writes landing after the verify but before the rename would be hidden in
    `*.pre-migration` while the flipped tree served stale bytes. Now an EXIT trap rolls
    back a half-flip and restarts the recorded units in-process (exercised in the sandbox:
    the NOT-CLEAN run logs `restarted 1 units` within the same second), and the watchdog
    waits for the flip's PID to disappear — identity-checked through `cmdline` — before
    restoring; if the flip is still alive at that bound it logs
    `not restoring under a live flip` and leaves the decision to a human. That
    bound is `WATCHDOG_FLIP_WAIT_TICKS` (900 ticks at the default 10 s poll =
    9000 s; `MIGRATION_POLL_SECONDS` overrides the poll and the counters advance
    by it, so the bounds stay in seconds), the
    sum of the stage bounds below plus restart slack. It was a fixed 600 s and
    expired at 12:25:31Z on 2026-11-17 while the 12:00:40Z run still drained its
    engines: the watchdog then exited and left delta, verify and rename with no
    restorer. Pinned by `test_watchdog_wait_covers_the_flip_stage_bounds`. The watchdog's
    sleep now only bounds how long a SIGKILL can leave the plant down: 900 s scoped,
    3600 s for `--full`. Delta and verify are also bounded (1800 s, 3600 s for `--full`)
    so a hang becomes an abort the trap restores instead of an indefinite quiesce.
  - **Review of `3da71435` (2026-12-17) found the verify helpers discarded rsync's
    exit status.** An unreadable source prints an rsync error line, not an itemize
    entry, so when counts and byte totals still matched `verify-copy.sh` printed
    `VERIFIED` and exited 0; `flip.sh` accepted it and cut over on an unverified tree.
    `verify-scoped.sh`'s three rsync passes had the same gap. Both now keep each
    rsync status and report `NOT-CLEAN` with a nonzero exit when any pass fails;
    reproduced with a fake rsync exiting 23 (old: `VERIFIED` rc=0, new: `NOT-CLEAN`
    rc=1) and pinned by `test_verify_copy_rejects_a_failed_rsync_pass`,
    `test_verify_scoped_rejects_a_failed_rsync_pass` and the clean-tree check.
  - The symlink-failure rollback could move a `.pre-migration` tree *inside* the
    destination when an earlier tree was already linked (`mv dir symlink-to-dir`); it now
    removes the link first, and `restore_plant` compares the link target instead of only
    testing that one exists.
  - Paths are overridable by `MIGRATION_SRC`/`MIGRATION_DST`/`MIGRATION_WORK` (the scoped
    helper already used them) so these paths can be rehearsed on a sandbox tree; every run
    logs the paths it used, and `verify-copy.sh` now honours the same overrides rather
    than silently verifying the default trees.
  - A second review found the done marker's meaning wrong: `flip.done` was written *before*
    `restart_recorded`, while both restorers return early on the marker (the EXIT trap and the
    watchdog's first check). A kill or cut inside the restart loop therefore left every listed
    unit stopped with nothing to restart them — reproduced on the committed bytes, twice: a
    fake `systemctl` that terminates the flip on its second `start` left 2 of 3 units started,
    rc 143 and the marker present with no restore line, and the printed watchdog body run with
    the marker present and a dead pid exited 0 with zero starts. Since preflight refuses a
    re-run while `*.pre-migration` exists, the plant would have stayed down. The marker now
    means "flipped *and* the plant is back" and is written after the restart; without it both
    paths reach `restore_plant`, which keeps a consistent flipped tree, restarts from
    `flip.units` and never deletes `*.pre-migration`. Pinned by
    `test_termination_during_restart_starts_every_listed_unit`.
- Preflight checks the *deployed* helper's sha256, not just that it is executable: on
  2026-11-17 the deployed `verify-scoped.sh` was still the pre-`0e8bafdc` bytes
  (`a852b2ef…`) while the fix (`0955773945…`) was committed, and the old preflight would
  have run the fail-open checker. The work dir is now recopied from `tools/`, and a
  deliberately corrupted deployed copy was exercised: preflight died with
  `differs from committed verify-scoped.sh` before any unit was stopped. The `--full`
  helper existed only in the work dir; it is committed byte-identical as
  `tools/root-migration-verify-copy.sh` (its verdict is now also its exit status, which
  `flip.sh` keeps reading from stdout).
- Not run: the flip itself. It waits on the reviewer's answer about the step-7 shape and a
  wake window that can hold quiesce + delta + verify + cutover.

## Steps

1. Pre-check: ensure no active process using targets beyond shell; record `lsof`/`fuser` for each.
2. Quiesce writers before any copy: stop minds/wakes/observer and any process writing to `.omp`, `.codex`, `mishe-tauftauf`. Named units: mishe wake
   units, observer-checks, work-watch — **and the ~40 `mishe-producer-*.timer` units, `mishe-next-due-*.timer`, dispatch and the bots** (measured
   08:29Z: the site home gained 1,785 files in ten minutes with no mind running). Confirm via `lsof`/`fuser` that targets are idle.
3. Path users of `mishe-tauftauf` (inventoried 2026-11-16): because the cutover renames the source and
   leaves a **symlink at the original path** (steps 8-9), no path reference needs editing. Verified:
   - `~/.config/systemd/user`: 116 unit files name the checkout in `WorkingDirectory`, `ExecStart`
     and `Environment` (`PATH=…/.mishe-tauftauf/bin`, `PYTHONPATH=…/.mishe-tauftauf/runtime/current/src`).
     All resolve through the symlink unchanged.
   - `git`: `rev-parse --show-toplevel` = `/home/mesh-home/mishe-tauftauf`; delivery worktrees'
     `.git/worktrees/<sha>` gitdir points at the same absolute path and stays valid through the
     symlink (`git -C …/.mishe-tauftauf/runtime/current rev-parse HEAD` still works).
   - `/etc/systemd/system/mesh-router-phaedra-relay.service` names `~/.mesh/…` only — not moved.
   - Sandboxing (checked 2026-11-17 07:57Z across all 110 user units naming the
     checkout): no `ProtectHome`, `ProtectSystem`, `ReadOnlyPaths`, `BindPaths` or
     `InaccessiblePaths`; the only sandbox directive is `PrivateTmp=true` in three
     units. So a destination under `/mnt` is reachable from every unit, and nothing
     narrows the view to `/home` in a way a symlink would defeat. Re-run this check
     if units change before the flip.
   The realpath check is still run once after the flip (step 10) as a guard, not as a repointing task.
4. Causal status (2026-11-17 07:57Z): diagnosed to the device path, not to a plant
   writestorm and not to swap. The root LV sustains ~15 MiB/s writes and ~62 MiB/s
   reads against ~1.3 GiB/s reads on nvme1n1, measured raw and through ext4, inside
   and outside the plant slice, with no memory pressure (measurement above). Moving
   the 87 G of writers is therefore a diagnosed remedy for the *stall class*, while
   SMART is clean (26 % used, 0 media errors). Acceptance after the move: root-dir
   probe events with `fsync >= 0.3 s` drop toward the nvme1n1 rate (3-4 ever), and
   the recurrence detector stays armed. If stalls continue after the move, the
   remaining root writers are journal and `.mesh` (left in place by design) and
   any page still swapping from the old `/swap.img`; routing is already fixed
   (see the 07:21Z section), so the next suspect is the journal's `Storage=`
   (currently the default `auto`, i.e. persistent, 3.0 G in `/var/log/journal`).
   The current `checks/root-fs-stall.py` detail also attributes root-device writes:
   it sums each unit's write deltas over the slow probe rows in the 120 s before the
   newest stall, so one burst reads as the writers that span it rather than whichever
   1 s interval the worst probe saw, and it reports host Dirty/Writeback from the
   newest row that carries them. A named unit is a candidate writer, not proof:
   page-cache writeback can happen after the process that dirtied it has moved on.
   The quiet line now carries the same attribution for the 24 h recurrence
   (`root writers over 24 h ...`), because the signal reads GREEN most of the
   time and a count with no owner sent the next reader back to the probe log by
   hand (2026-12-11 07:31Z: 204 stalls in 24 h, field-review 24.9 GB and
   rust-plan 11.6 GB across their slow rows). It uses the same summing rule and
   carries the same caveat.
   This newer context does not change the dated diagnosis above.
   Device-throughput watch (run when stalls recur or monthly; 1 GiB each, safe,
   delete the files):
   `dd if=/dev/zero of=/var/lib/mishe-rootprobe/t.bin bs=4M count=256 oflag=direct`
   and `sudo dd if=/dev/nvme0n1p3 of=/dev/null bs=4M count=64 skip=100000 iflag=direct`
   — a further drop in those numbers is hardware, not load.
5. Create destination dirs: `/mnt/mishe-scratch/home-mesh-home/{.omp,.codex,mishe-tauftauf}`.
6. Copy, in two passes so the quiesced window is short: first `rsync -aHx SRC/ DST/` (bulk, safe while
   live — sources untouched, resumable), then under the step-2 quiesce the final delta
   `rsync -aHx --itemize-changes SRC/ DST/` (add `-c` only in the full-verify shape of step 7). Do not run a heavy pass while a
   moving-pin delivery check is running: it competes for I/O and can push the check past its timeout
   (a wasted delivery window). A wake holds dispatch, and delivery waits for wakes to end, so a
   wake-held slot *is* the safe window for the bulk pass.
   **First pass ran 2026-11-17 07:53:47Z-08:19:46Z** as transient user unit
   `mishe-root-migration-bulk` (`IOWeight=10`, `Nice=19`), script
   `/mnt/mishe-scratch/mishe-migration/bulk-copy.sh`, log
   `/mnt/mishe-scratch/mishe-migration/bulk.log`; order checkout → `.omp` → `.codex`,
   all three rc=0. The live delta pass 08:30:45-08:33:05Z then closed 6.97 GB of
   churn (see the 08:29Z section); the unit is inactive and gone.
   Observed rate 55-63 MB/s: the checkout finished rc=0 at 08:01:58Z with
   30,925,374,169 bytes copied of 30,954,635,352 on the source (the 30 MB gap is
   live churn — sqlite `-shm`/WAL, walls — and the delta pass closes it). Watch a pass with
   `tail -2 …/bulk.log` or `…/delta-live-*.log`.
   The copy itself does not create the stall class: with it running the root probe
   recorded 2 slow events in 10 min, worst 1.11 s (vs 8 events ≥ 5 s during the
   deliberate 1 GiB `dd` bursts), so the extra load is reads, not a root writeback
   backlog.
7. Verification after copy — two shapes; a fresh reviewer who is not the author
   accepts the shape before the flip runs, because the flip moves the delivery
   worktrees and the pinned release (high-impact). Both shapes are implemented;
   the flip script calls the one it is told to use.
   - **Full:** `rsync -aHxc --dry-run --itemize-changes SRC/ DST/` shows zero
     changes, file counts equal, `du -sb` equal
     (`/mnt/mishe-scratch/mishe-migration/verify-copy.sh [tree …]` prints
     `VERIFIED`/`NOT-CLEAN`). Measured cost ~23-24 min of source reads (89.4 GB
     at 62-64 MB/s), so it cannot run inside a wake: it needs a transient unit
     with the plant quiesced across a wake gap. `flip.sh --full` selects it.
   - **Scoped (recommended, fits one wake):** after the step-2 quiesce and a
     final non-checksummed delta, check (i) exhaustive size+mtime equality — the
     dry run reports zero transfers; (ii) content equality with `-c` for every
     file changed since the bulk pass; (iii) a deterministic content sample of the
     rest (evenly spaced by path, at least one file always compared); (iv) file
     counts and `du -sb` equal. Implemented as
     `tools/root-migration-verify-scoped.sh` (deployed to
     `/mnt/mishe-scratch/mishe-migration/verify-scoped.sh`), which is what
     `flip.sh` runs by default. `--since` defaults to `bulk.log`'s mtime, the
     sample is evenly spaced by path and capped at 2 GiB of reads.
     rsync verifies the whole-file checksum of every file it transfers and the
     bulk pass finished rc=0, so what full `-c` adds over this is post-write disk
     corruption on untouched files.
   Either way verification can only pass on a quiesced tree; a nonzero delta
   outside one is live churn, not a copy defect. Measured 2026-11-17 08:49Z on
   the live `.omp`: 27 churn entries and 0 content mismatches in a 199-file
   sample, i.e. the check separates churn from corruption as intended.
8. Rename source dirs to `*.pre-migration` (atomic, reversible): `mv .omp .omp.pre-migration` etc. Keep for rollback window.
9. Create symlinks: `ln -s /mnt/mishe-scratch/.../.omp /home/mesh-home/.omp` etc.
10. Restart affected services/processes; verify reads/writes to new path.
    Steps 8-10, plus the step-2 quiesce, the final delta and the step-7 verify, are one
    script: `tools/root-migration-flip.sh`. It runs from
    `/mnt/mishe-scratch/mishe-migration/flip.sh` (its own path must survive the rename)
    and refuses to start if its own deployed sha256, or that of the helper for the
    selected shape, differs from the committed copy under `tools/`.
    `--dry-run` is the default and prints the stop list and preflight readings without
    changing anything; `--execute` performs the cutover. Before anything is stopped it
    arms a watchdog transient unit (`mishe-root-migration-watchdog`, 900 s sleep for the
    scoped shape / 3600 s for `--full`, then it waits for the flip process to end, up to
    `WATCHDOG_FLIP_WAIT_TICKS` — 9000 s at the default 10 s poll, the sum of the
    stage bounds; `MIGRATION_POLL_SECONDS` overrides the poll). Any
    ordinary failure — nonzero delta, NOT-CLEAN, a helper without a full verdict, a stage
    past its bound — is restored by the script's own EXIT trap within seconds: it rolls
    the rename back when the symlink half-happened and restarts the recorded units
    otherwise. The watchdog covers only a hard kill (SIGKILL, host reset); it never
    restarts units under a live flip and never deletes a `*.pre-migration` tree. The stop
    list is recorded in `flip.units` and restarted from that same file.
11. After 24h stable: removal of `*.pre-migration` is deletion of data. Requires explicit human approval; not run by default. Until approved, keep
    pre-migration dirs.

## Rollback

- Remove symlink, `mv *.pre-migration original`. Re-run rsync back if needed. No data loss as long as pre-migration dirs remain.

## Checks after each step

- `df -h / /mnt/mishe-scratch`
- `readlink -f` targets
- service health signals (work-watch, observer-checks) remain GREEN
- root-stall detector stays armed

## Not doing

- No partition resize, no OS move, no purchase (shape B).
- The reading confirmation this plan asked for is in hand: Ilya's standing approval of 2026-11-11
  13:05Z ("go ahead with proposed root-fs fix/change. mesh-home machine and note3 are in full
  mishe's control. you have explicit approval to go ahead", `SITE_HOME/operator/standing-approvals.md`).
  Movement is Mishe's to schedule as a host operation with the step-2 quiesce — do not run the bulk
  copy inside a moving-pin delivery window (it competes for root I/O and can time the check out).
- No deletion of `*.pre-migration` without explicit human approval.
