---
name: plant-mishe
description: Use when someone clones Mishe and asks an agent to set it up, or when planting or repairing Mishe in this checkout or another owned Git worktree.
---

# Plant Mishe from a checkout

Turn "I cloned Mishe; set it up" into a checked first wake, not just a successful install.
The human should not need to learn the internal commands first. Use this workflow for the
observation-driven runtime (signals, short wakes, systemd triggers); do not substitute a
separate one-shot loop or demo.

## 0. No local checkout: get the code from GitHub

The person may not have Mishe cloned. If they ask to plant it and there is no checkout
of `genaforvena/mishe-tauftauf` here, do not stop: fetch `main` and plant from that copy.
Use `gh` (it needs repository access; without it, say so and stop):

```sh
PLANT_SRC="${PLANT_SRC:-$HOME/mishe-src}"        # any empty directory outside the site
gh repo clone genaforvena/mishe-tauftauf "$PLANT_SRC" -- --depth 1 --branch main
cd "$PLANT_SRC" && git log --oneline -1           # confirm the commit you are planting
```

A shallow clone of `main` is about 25 MB and contains `bin/mishe` and `src/`, which is
everything the install and first wake need. Work from that directory for every step below
(`$PWD` is its root). Keep the site inside it at `./.mishe-tauftauf`, as the rest of this
skill assumes. Limits, stated honestly: `git` history is shallow, so the patch gate and
`git log`-based checks see only the newest commit until you run
`git fetch --unshallow`. `gh` only fetches the code: the doctor, signal and unit checks in
steps 1–3 still run on this machine, and their results are the plant's evidence. Re-run `git pull --ff-only` before a later re-plant, and never
plant a branch other than `main`.

## 1. Check what exists before changing anything

Resolve the intended site from local evidence or the person, never from a remembered
path. Then read, without changing:

```sh
export MISHE_SEED_HOME="$PWD/.mishe-tauftauf"
./bin/mishe doctor
systemctl --user list-units 'mishe*'
```

Reuse an existing plant rather than starting a duplicate. If units from an older plant
exist, say so and stop; replacing them is the owner's decision.

## 2. Prerequisites, stated honestly

- Linux with a working user systemd manager (`systemctl --user status`), Python 3.10+, Git.
- At least one authenticated coding agent: `claude` and/or `omp`. Mishe supplies neither
  the model nor credentials, and agent usage counts against the person's limits. The code also
  knows a third engine, `codex`; no route names it.
- Optional: `gh` with repository access for the CI reading; without it CI stays UNKNOWN.

Missing tools or model access are reported, not treated as a successful setup. Explain
before installing that waking agents run with the account's access and can change this
checkout: this is not an OS sandbox.

## 3. Install, held

```sh
./bin/mishe init
./bin/mishe hold on --reason "first install"
./bin/mishe sync --repo "$PWD" --pythonpath "$PWD/src"
./bin/mishe doctor
```

Nothing calls a model while the hold is on. `doctor` must exit 0; if it does not, read
what it says and repair that rather than continuing.

## 3b. Signals wired and observed

Signals are how the plant sees itself: each producer writes a reading, and each reading
has a subscriber. Before the first wake, check the signal layer, read-only:

```sh
export MISHE_SEED_HOME="$PWD/.mishe-tauftauf"
./bin/mishe signal show ci                                    # a reading, or UNKNOWN, never silent
env PYTHONPATH=src python3 checks/signal-coverage.py --home "$MISHE_SEED_HOME"   # exit 0 GREEN, 2 RED, 3 UNKNOWN
systemctl --user list-timers 'mishe-producer-*' --no-pager   # producer timers are scheduled
```

Read the coverage result, not only its exit code. `unheard` (a signal file with no
registry entry) and `unmeasured` (registered, never observed) name a producer or
subscriber that is not wired. `failing-producer` names a failed `mishe-producer-*` unit:
read `journalctl --user -u <unit>` and repair it. A missing unit or an unreadable
`systemctl` is UNKNOWN, never GREEN. A RED that stays unattended is routed to the
signal's subscriber by the duty, so confirm that duty exists before handing back.

Mind windows: after the first wake, each tmux window that runs a mind should have a
bottom pane (two panes, top and bottom). Check with
`tmux list-panes -t SESSION:WINDOW`; a single-pane mind window is a broken view, not a
pass.

## 4. First wake

Create one bounded, real piece of work, release the hold, and follow it through:

```sh
./bin/mishe wall dm --source operator --to genome --text "TASK in the person's words"
./bin/mishe hold off
journalctl --user -u mishe-wake@genome.service -f
```

Check, with evidence: the dispatch is `completed`, the wall changed, the message was
answered, and the wake's `*.out.json` records turns and cost. A wake that ended
`unknown` is not a pass; read `SITE_HOME/wakes/` and say what happened.

## 5. Hand back

Show the person how to inspect it (`mishe doctor`, `systemctl --user list-units 'mishe*'`,
`mishe signal show NAME`), how to pause it (`mishe hold on`) and how to remove it
(`mishe sync --uninstall`). Report anything failed, missing or still unverified,
including that the host guard may need its own configuration for a plant with no
tmux session.

## 6. A second plant on a host that already runs one

Step 1's "stop if units exist" is for the same site. A different plant in another checkout is allowed, but
it is another node: never touch the first plant's units, files or slices. Verified recipe (the `gk` plant,
2026-12-06; the older `reproducibility-tail` plant is the template):

1. **Checksum first, check last.** `sha256sum` every other plant's unit files before and after; they must be
   byte-identical. Never run a bare `mishe sync` (it renders the default `mishe-*` namespace); use a
   per-plant `tools/release-sync.sh` that passes `--prefix`, `--unit-dir` and the plant's own release.
2. **Fork the release.** The wake/arm/doctor code hardcodes `mishe-` unit names and the role names `health`
   and `genome`. Copy a working fork's release into `SITE/releases/SHA`, point `runtime/current` at it and
   patch: `MARKER`, `prefix`, `TIMER_UNIT`, `*-wake@`, and the default resolvers (`failure.py`
   `DEFAULT_RESOLVER`/`FALLBACK_RESOLVER`, the `doctor` signal's subscriber in `units.py`) to a role the plant
   really has, or those signals have no listener. Record the patches in `docs/release-fork.md`.
3. **Wrapper and init.** Write `SITE/bin/mishe` exporting `PYTHONPATH` (the release `src`) and `MISHE_SEED_HOME`,
   run `env -u MISHE_TAUFTAUF_HOME SITE/bin/mishe init`, delete the default charters, write your own, and set
   `engines/ROLE.json`. Copy the sha-recorded Rust binaries into `SITE/bin`.
4. **Host limits.** Give the plant its own slice plus the `host-containment.conf` copy and a `zzzz-own-slice.conf`
   drop-in. Every plant's path unit holds one inotify instance: if `max_user_instances` is exhausted new path
   units fail with "Too many open files" (`/etc/sysctl.d/90-*` can silently override a later-intended raise).
   Raising it needs root; send the command to the human, do not work around a classifier denial.
5. **Duties.** A duty's `{repo}` is the pinned release, not the checkout: copy `checks/*.py` into the release
   (`release-sync.sh`) and address anything else as `{home}/..`. Add the plant's own `push-lag`, a quality-gate
   duty, `ci` (builtin) and `signal-coverage`, each resolved by a role that exists.
6. **Run the doctor as the unit runs it** (`PYTHONPATH` = the release `src`); without it the main plant's code
   is imported and every unit reads as foreign-generated. Give the plant its own root-fs probe.
7. **Read `value`, not `state`.** A signal's `state: OK` only means it was observed; `value` is GREEN or RED.
   Exercise each detector with a controlled failure and confirm missing monitoring reads UNKNOWN.
8. **Long-lived helpers run as units.** A tmux server started from a wake dies with its cgroup: start it with
   `systemd-run --user --slice=PLANT-plants.slice -p Type=forking`. Role windows have two panes (live view,
   output log).
9. **Do not repeat manual producer starts**: the host guard's burst of 3 per 300 s turns them into failures.
