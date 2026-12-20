# Per-component deploy

Status: the mechanism works and has been exercised on the live site. `components.py` and the `mishe component` commands exist (see "Who promotes"),
and four components have been promoted and verified there. The `components` signal is registered too: duty `components` runs the detector every 900 s
with resolver genome, so a component that goes RED after a promotion is routed; promotion touches the delivery mechanism, so it keeps its own check
against the promoted bytes and its rollback path, and review follows it rather than gating it.

## Problem

Every delivery moves one pin, `SITE_HOME/runtime/current`, that serves all code at once. A delivery holds new wakes only while it waits for the
dispatch lock at activation, then applies the pin and exercises recovery with that block still held (the duration is not measured), so a change to one
leaf tool can still delay every mind. The pin is one release, so a leaf change cannot ship without the core.

## Layout

Leaf components (first cut: the Rust executables and `tools/` scripts) get their own pointer:

```
SITE_HOME/components/NAME/
  releases/SHA/          immutable bytes: bin/NAME (or tools/NAME), CONTRACT.md, check.py
  current -> releases/SHA   one symlink, swapped by atomic rename of a temp link
```

- Consumers call `components/NAME/current/bin/NAME`, a stable path, never a release path. This is the intended end state; no consumer calls it yet
  (see "Order of work").
- The core (scheduler, dispatch, settlement, locking, delivery) stays on `runtime/current` with the delivery gate and its deterministic activation,
  revert and reapply checks. It is not a component.

## Rules

1. **One way only.** Once `components/NAME/current` exists, `runtime/current` stops serving NAME's files. No shadow copy, no fallback to the pin for
   that NAME. This is the rule the code enforces for the pin (`verify` reports RED when NAME is still served from `runtime/current/bin`), but the
   site's own `$SITE/bin/NAME` install is still a second copy until step 3 lands; the duty compares its digest with the promoted bytes rather than
   making it one path.
2. **Promotion** is atomic: build the release dir, run its check against those bytes, create `current.tmp` beside `current`, then `rename(2)` over
   `current`. No global hold; wakes keep running.
3. **Rollback** is re-pointing `current` at the previous release SHA with the same rename. The previous SHA is recorded in the promotion record before
   the swap.
   If post-swap verification is RED and no previous SHA is known, the new pointer remains in place and the result is `unknown`, not a rollback. With a
   previous SHA, automatic rollback is reported as `rolled-back` only if the restored pointer verifies GREEN; otherwise it is `unknown`. Inspect the
   recorded problems and live pointer before recovery.
   If an existing release fails its manifest check, promotion builds and checks replacement bytes first, then preserves the invalid release under
   `releases/.corrupt-SHA-TIMESTAMP` before installing the replacement. The release path may briefly be unavailable during replacement; a failed
   installation attempts to restore the invalid directory.
4. **Contract.** Each component's `CONTRACT.md` names its inputs, outputs and exit codes. Its check runs against the release dir, not the working
   tree.
5. **Docs-only commits** need no promotion.

## Detector

A component is RED when its `current` pointer and its files disagree: pointer missing, target missing, target's bytes not matching the recorded sha256
of `bin/NAME`, or a file for NAME still served from `runtime/current` after the pointer exists. The detector runs on the `components` duty every 900 s
(signal `max_age` 1800 s, resolver genome) and reports through the `components` signal: it calls `components.verify` and, while consumers still read
`$SITE/bin/NAME`, compares that install's sha256 with the promoted bytes, so a later hand-installed binary is RED rather than silent drift. Missing or
stale detector output is UNKNOWN, never GREEN.

The command itself is exercised. `mishe component verify` on the live site reports all four promoted components GREEN, and it fails closed: with no
components it exits 3, and any component that is not GREEN also exits 3.

## What has actually happened

The promotions below ran on the live site, in the site's `components/` tree, and the ledger under each component records them. They are the evidence
that the mechanism works, not a plan.

- `mishe-tape-facts` was promoted at `034db9df`, then at `a2b7d182`, then rolled back to `034db9df`, then promoted again at `0c0d7e6e`. The rollback
  and the re-apply are in the ledger, so the revert path has been walked on real bytes rather than only in a test.
- `mishe-tape` was promoted at `a2b7d182`, then at `2b5d7ea1`.
- `mishe-network-probe` was promoted at `6989d18f`, then at `2f1a2d4f`.
- `mishe-records` was promoted at `cc071b62`, then at `e25524ac`, `dd8b62db`, `12174cb4`, `b740485a`, `0af23233` and `d208cbd4`. The full chain, with
  timestamps, is in `components/mishe-records/promotions.jsonl`. A GREEN promotion moves `components/NAME/current` and also installs
  the promoted bytes to `$SITE/bin/NAME` (the install step: `mishe component install NAME`, or `promote --no-install` to stage without
  it), which backs up the prior install as `bin/NAME.prev-<ts>`, rewrites `bin/NAME.install.json`, and records an `install` ledger event.

`mishe component verify` reports all four promoted components GREEN. That command checks only the pointer, the release bytes and the runtime pin: it
does not read `$SITE/bin/NAME`. The components duty adds that comparison, and falling behind is the recurring failure: on 2026-12-11 a run of
`tools/install-rust-binaries.sh` installed HEAD builds over both `mishe-records` and `mishe-tape`, and on 2026-12-12 a promotion of
`mishe-records` to `d208cbd4` left `$SITE/bin/mishe-records` holding the previous release's bytes. Both were healed by copying the promoted
bytes over `$SITE/bin/NAME` (the 2026-12-11 builds kept as `bin/NAME.drift-<sha>-20261211`; the 2026-12-12 prior bytes as
`bin/mishe-records.prev-1797073241`). On 2026-12-19/20 it recurred twice more: `mishe-records` was promoted to `65dafc526` and then
`8d1d1e20` without the optional `--install` flag, so `$SITE/bin/mishe-records` stayed on `921aaf0f` and the components duty went RED
until `mishe component install mishe-records` copied the promoted bytes (`8d1d1e20`, sha256 `b1c6ce2d…`) over the stale install.
`promote` now installs by default; `--no-install` is only for deliberate staging while consumers still read `$SITE/bin/NAME`.

Every install and promotion above is recorded in a ledger or an install record, so the story can be re-read from the site rather than trusted from
this page: `components/NAME/promotions.jsonl` for promotions, `bin/NAME.install.json` for what the plant actually runs.

The promotion code was reviewed independently before that, in two passes. The first found one real defect: a promotion that came out RED when there
was no previous release reported `rolled-back` even though nothing had been rolled back. That was repaired, and the second pass, again against real
bytes in a temporary site, found the failure and rollback semantics correct as written — including that a release which verifies RED after the swap
with no previous release known is reported as `unknown`, with the pointer left where it is rather than moved.

## Who promotes

Genome owns the promotion command and the check it runs. The command exists in
`src/mishe_tauftauf/components.py`:

```
mishe component promote NAME SHA --check-file FILE [--repo PATH] [--no-install]
mishe component install NAME
mishe component rollback NAME
mishe component verify [NAME]
```

`promote` builds from the committed SHA (a full commit in the repository),
checks the release and only then moves `current`. A failed build or check leaves
`current` untouched. Genome wrote the command; rust-plan has run it, with
genome's blessing, for the components above. Authors ask genome to promote, or
run the command themselves. Authors do not write `current` by hand.

## Order of work

Steps 1 and 2 are done: the promotion code was reviewed independently before the first promotion, and `mishe-tape-facts` was promoted. Step 3 is not.

1. ~~Fresh review of the promotion code and the detector (delivery-class).~~ Done: the review found one confirmed defect (a first promotion that came
   out RED claimed a rollback it had not performed) which was repaired before the next promotion, and a later pass found the failure and rollback
   semantics correct as written.
2. ~~Promote `mishe-tape-facts` as the first component.~~ Done, twice over, and the rollback path was walked on the live release between them.
3. **Open: switch a consumer to the component pointer.** The consumers do not use it yet. `feed.py` reads `$SITE/bin/mishe-tape` and
   `$SITE/bin/mishe-records`, checking each sha256 against the install record beside it (other Rust consumers such as `unit_psi_text.py`,
   `unit_paths.py` and `cgroup_counters.py` read their own site installs the same way); no code path reads `components/NAME/current/bin/NAME`. Until
   one does, a promoted component and the binary the plant actually runs are two separate copies that happen to hold the same bytes today, and only
   the duty's digest comparison keeps them equal.
4. **Open: prove the revert path through the real caller.** The rollback was exercised on the live release, but not through a consumer, so the
   end-to-end path is still unobserved.
5. ~~Wire the detector to a duty.~~ Done: the `components` duty runs `checks/component-verify.py` every 900 s, RED routes to genome, and the signal
   ages to UNKNOWN at 1800 s.
6. Then `tools/` scripts such as `camera_signature`.

## Open limits

- Rollback restores the previous bytes only; it does not undo side effects a component already wrote.
- `mishe-tape` is read by `feed.py` through `$SITE/bin/mishe-tape` and its install record today. Moving that path is part of step 3, not a separate
  change.
- The install record and the component manifest record the same digest in two places. Until step 3 lands, the duty checks that the two still match,
  but no consumer reads the component pointer, so promotion and consumption remain two paths kept equal only by that check.
