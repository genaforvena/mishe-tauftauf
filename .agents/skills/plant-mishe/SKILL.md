---
name: plant-mishe
description: Use when someone clones Mishe and asks an agent to set it up, or when planting or repairing Mishe in this checkout or another owned Git worktree.
---

# Plant Mishe from a checkout

Turn "I cloned Mishe; set it up" into a checked first wake, not just a successful install.
The human should not need to learn the internal commands first. Use this workflow for the
observation-driven runtime (signals, short wakes, systemd triggers); do not substitute a
separate one-shot loop or demo.

## 0. No local checkout: get the needed part from GitHub

The person may not have Mishe cloned. Do not stop: the repository is public, so plain
`git` is enough (no `gh`, no login). Fetch only the parts a plant needs, about 8 MB:

```sh
PLANT_SRC="${PLANT_SRC:-$HOME/mishe-src}"        # a new directory outside any site
git clone --depth 1 --branch main --filter=blob:none --sparse \
  https://github.com/genaforvena/mishe-tauftauf.git "$PLANT_SRC"
git -C "$PLANT_SRC" sparse-checkout set bin src checks tools rust .agents/skills/plant-mishe
git -C "$PLANT_SRC" log --oneline -1             # confirm the commit you are planting
```

For a first plant, work from `$PLANT_SRC` for the steps below. For a plant in another
project, use it as the source in step 6. History is shallow, so `git log`-based checks see
one commit until `git fetch --unshallow`. Plant only `main`; `git pull --ff-only` before a
later re-plant. To keep this skill available without a checkout, link or copy
`$PLANT_SRC/.agents/skills/plant-mishe` into your agent's skills directory.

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
- Rust's `cargo` (via rustup). The tape and record helpers are compiled on the machine;
  without them not even the first message can be sent.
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
tools/install-rust-binaries.sh "$MISHE_SEED_HOME"     # builds SITE/bin/mishe-tape and others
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

## 6. A second plant: a new project, or a host that already runs one

Step 1's "stop if units exist" is for the same site. A different plant in another checkout is
allowed, but it is another node: never touch another plant's units, files or slices. Needs no
existing plant to copy from. `PLANT` is a short lowercase prefix, `SITE` is
`CHECKOUT/.mishe-tauftauf`, `SRC` is a Mishe checkout or the clone from step 0.

1. **Agree what "done" is** before planting: a short design and a table of acceptance rows in
   the project, with a check that is RED while rows are open. Name the roles. The one who
   writes a row does not accept it. A `docs` role needs a signal too (code newer than docs).
2. **Own release**, renamed so nothing reaches the default `mishe-*` namespace:
   ```sh
   SHA=$(git -C "$SRC" rev-parse HEAD)
   python3 -I "$SRC/.agents/skills/plant-mishe/fork_release.py" "$SRC" "$SITE/releases/$SHA" \
     --prefix PLANT --resolver ROLE          # ROLE: who a failed unit wakes
   mkdir -p "$SITE/runtime" && ln -s "$SITE/releases/$SHA" "$SITE/runtime/current"
   ```
   If it reports a missing literal, `main` has moved: update the script, do not patch by hand.
3. **Wrapper, init, helpers.** Write `SITE/bin/mishe`: export `PYTHONPATH=SITE/runtime/current/src`
   and `MISHE_SEED_HOME=SITE`, unset `MISHE_TAUFTAUF_HOME`, refuse `sync` without
   `--prefix PLANT`, then `env PYTHONPATH="$PLANT_RELEASE/src" python3 -m mishe_tauftauf "$@"` with
   `PLANT_RELEASE=SITE/runtime/current` (the import path must be on the command line, or a clone
   that has not installed the package cannot run it). Run `SITE/bin/mishe init`
   (without it every command says "not an initialized site"), then
   `SRC/tools/install-rust-binaries.sh SITE`, delete the default charters, write one
   `charters/ROLE.md` per role and one `engines/ROLE.json`:
   `{"engine": "omp", "model": "PROVIDER/MODEL", "env": {"PATH": "SITE/bin:..."}}`.
   Before releasing the hold, make that model complete one call that uses a tool.
4. **Duties.** The project's `duties.json` and `checks/*.py` are copied into the release by a
   `tools/release-sync.sh` that then runs
   `SITE/bin/mishe sync --repo CHECKOUT --pythonpath SITE/runtime/current/src --prefix PLANT --unit-dir ~/.config/systemd/user`.
   A duty's `{repo}` is the release, not the checkout: address project files as `{home}/..`.
   Include a quality gate, `push-lag`, `ci` (builtin) and `signal-coverage`, each resolved by a
   role that exists. Checks copied from another plant may name people: scrub them before they
   enter a public repository.
5. **Checksum first, check last.** `sha256sum` other plants' unit files before and after the
   sync; they must be byte-identical.
6. **Limits.** Give the plant `PLANT-plants.slice` and a `PLANT-.service.d/zzzz-own-slice.conf`
   drop-in (generated units still name `mishe-plants.slice`); where the host guard is installed,
   copy its `host-containment.conf` drop-in too. Add `NoNewPrivileges=yes` so a mind cannot
   `sudo`, and refusing `ssh`/`sudo` stubs in `SITE/bin` if minds must not reach other machines.
   These stop accidents, not intent: membership of the `docker` group is root-equivalent.
   Every path unit holds an inotify instance; if `max_user_instances` is exhausted new ones fail
   with "Too many open files", and raising it needs the human.
7. **Disk probe (known gap).** `doctor` stays RED until `SITE/operator/dual-probe.jsonl` has
   fresh samples. The probe script is not in git: copy `operator/dual_probe.py` from an existing
   plant, give it its own output file (`MISHE_DUAL_PROBE_OUT`) and start `PLANT-dual-probe.service`.
   With no plant to copy from, report that RED as unobserved root-fs health.
8. **Stay alive.** A tmux server started from a wake dies with its cgroup: start it with
   `systemd-run --user --slice=PLANT-plants.slice -p Type=forking`. Add a revival timer, and, if
   work should not stall while a signal merely stays RED (signals wake on change), a keeper timer
   that messages idle roles. Guard "create the window if missing" with `flock`: a timer and a
   manual run can both create it.
9. **Prove the signals.** Read `value`, not `state` (`state: OK` only means observed). Trip one
   detector on purpose, keep it RED long enough to see the subscriber's
   `PLANT-wake-debounce-ROLE.service` start, then restore it; a flip lasting about a second has
   been seen not to trigger. Repeated manual producer starts hit the host's start limit:
   `systemctl --user reset-failed` them.
