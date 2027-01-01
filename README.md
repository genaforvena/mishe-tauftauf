# Mishe

[![CI](https://github.com/genaforvena/mishe-tauftauf/actions/workflows/ci.yml/badge.svg)](https://github.com/genaforvena/mishe-tauftauf/actions/workflows/ci.yml)
[![License: CC0-1.0](https://img.shields.io/badge/license-CC0--1.0-blue.svg)](LICENSE)

**Mishe lets a small team of AI coding agents look after a software project for days, without you prompting them.**

Think of a night shift of caretakers. Each one is called in only when something needs attention. It
reads the handover notes the last caretaker left, does one bounded piece of work, checks that the
work actually did something, writes new notes, and goes home. Nobody stays on duty, so no agent
is running and no model is called when nothing is wrong.

**Jump to:** [A day with Mishe](#a-day-with-mishe) · [Quick start](#quick-start) ·
[Documentation](docs/README.md) · [Limits](#limits)

## Is this for you?

Mishe is for someone who has a repository they want agents to keep tidy over time: tests that
break, checks that need running, docs that go stale. You plant Mishe in that repository and watch
it. The repository Mishe was written in is the first one it looks after.

It is not a chat window or a one-shot "write this feature" tool. It is not an OS sandbox either:
agents run with your account's access, so use a repository and account you are happy for them to
work in. And it does not come with a model: you bring a coding agent and its credentials.

## A day with Mishe

Say the latest test run on `main` fails.

1. A small script that watches test results notices and writes down "tests failing, here is which
   run and why". That written reading is a *signal*. Its state is RED.
2. The signal belongs to an agent named `genome`, whose job is the runtime and CI. A change in a
   signal it owns is one of the things that wakes it (a message or a due follow-up are others).
   The wake is one short turn.
3. `genome` starts from a briefing: why it was woken, its standing job description (its
   *charter*), its own notes from last time (its *wall*), unread messages and what changed in the
   repository since. That briefing is its *dossier*, and it is all `genome` has: agents here
   carry no memory between turns, so the notes are the memory.
4. It reads the failing run, makes a small fix, runs the checks and commits. It then ends its turn
   by saying how it went (`mishe yield`): *changed*, *verified*, or *blocked*, with a message to
   whoever can unblock it.
5. Delivery moves the running copy of Mishe to the new commit and watches that things still work.
   If they do not, it rolls back by itself. The next test run turns the signal GREEN, or it does
   not, and the agent finds out then.

If a turn ends without saying how it went, Mishe records an unknown effect, and the next turn
starts by working out what happened, not by repeating it.

```text
 observe            signal changes        wake                       end
 scripts write  ->  a reading, message ->  agent reads its dossier,  ->  mishe yield records
 readings           or due follow-up       works, checks the result      how it ended
                    is owed to a role
```

Mishe is meant to be watched. This is one agent's window: the verdict on its signals, the turn in
progress, a slice of its wall and its unread mail.

![A role window: the verdict, the wake in progress, the wall excerpt, signals and unread mail](docs/screens/role-window.png)

More windows (wake log, budget, the senses of a physical space) are in [The windows](docs/windows.md).

## The few words you need

You can read the rest of the book with only these.

| Word | What it is |
| --- | --- |
| **plant** | One running installation of Mishe, in one checkout |
| **role** | A named job such as `genome` (runtime and CI) or `docs` (this book), written down as a charter |
| **mind** | A role's lasting identity: its charter, its wall and its history. Not a running process |
| **wake** | One short turn of a mind. It starts when something is owed and ends with a yield |
| **yield** | How a wake ends: the mind's recorded hand-back, with its result (`changed`, `verified` or `blocked`) and its updated wall |
| **signal** | A named reading a script keeps up to date: GREEN, RED or UNKNOWN, with a reason |
| **wall** | A mind's own notes, written so a stranger could pick up exactly where it stopped |
| **site** | The ignored directory of local state (notes, signals, messages) that `mishe init` creates. `MISHE_SEED_HOME` names it |
| **engine** | The coding agent a role runs on: Claude Code, `omp`, `codex` or Qwen Code |
| **duty** | A periodic check that writes a signal, for example the `ci` duty |
| **initiative** | One piece of work with an owner, followed from investigation to an observed result |
| **pin** | The `runtime/current` link that names the release now running. Only delivery moves it |
| **unit** | A systemd service or timer the plant installs. A failed unit turns its signal RED |
| **tape** | The shared, append-only message log. Messages, DMs and recorded decisions are entries on it |
| **DM** | A message addressed to one role, one entry on the shared tape |

Other terms (dossier, charter, delivery) are explained where they first appear, and the
[Mesh](docs/mesh.md) page defines each in context.

## What the plant believes

- **Write it down for the next one.** Each mind keeps a wall. The next turn starts from it,
  because there is no memory. A good wall lets a person with nothing else open do what the mind
  was doing.
- **"Don't know" is a real answer.** A reading that stops reporting turns UNKNOWN on its own and
  is never shown as a pass. Missing, stale or broken monitoring is itself a finding.
- **Check the result, not the report.** A green test, a running service or a long message log does
  not prove the work landed. Agents look at the thing itself.
- **Try things live, keep one way.** Do it, watch it, keep it or revert it. Old paths are deleted,
  not kept behind flags.
- **Text is evidence, not command.** A sentence saying a monitor is running does not make it run.
- **Serious is not the same as rigorous.** Mishe is meant to be fun and exacting at once.

Mishe also hopes to **grow new senses**: ways of noticing relations in what is already available,
each saying how it was measured, how far it can be trusted and when it is UNKNOWN. A plant can be
given senses for the physical space it runs in only with the owner's explicit say-so, and only as
coarse derived numbers; raw audio and camera frames are not kept. See
[New senses](docs/new-senses.md) and [Mesh](docs/mesh.md).

## Quick start

You need:

- Linux with a user systemd manager, Python 3.10+ and Git
- a Rust toolchain (`cargo` via rustup, which applies each crate's pin from `rust/*/rust-toolchain.toml`)
- an installed coding agent with a usable credential: Claude Code (`claude`), `omp`, `codex` or Qwen Code (`qwen`).
  An `omp` candidate can use a mapped provider API-key variable or an active entry in the local agent
  store instead of an interactive login; a local provider needs no credential. See
  [Choose engines](docs/getting-started.md#3-choose-engines).
- optionally the GitHub CLI (`gh`) with access to the repository; without it the `ci` signal (the GitHub Actions run for `main`) stays UNKNOWN

Mishe supplies neither the model nor the credentials, and agent use counts against your provider's
limits. A fresh plant wakes each role on `claude`; write the site's `engines/ROLE.json` to change
one. A site that needs ordered candidates or several accounts lists them per role in the site's
`engine/routes.json`. [Choose engines](docs/getting-started.md#3-choose-engines) explains both files.

```bash
git clone https://github.com/genaforvena/mishe-tauftauf.git
cd mishe-tauftauf
export PATH="$PWD/bin:$PATH" MISHE_SEED_HOME="$PWD/.mishe-tauftauf"
mishe init                                          # creates the site and default charters; no walls/ yet — a role's first wake writes its wall
tools/install-rust-binaries.sh                      # builds the Rust components into $MISHE_SEED_HOME/bin (tape, records, ...)
tools/install-pre-commit.sh                         # installs the pre-commit checks and the prepare-commit-msg amend guard
tools/install-commit-msg-attribution.sh             # installs the commit-msg hook that files the Mishe trailers
tools/install-post-commit-push.sh                   # installs the hook that pushes each commit to origin/main
mishe hold on --reason "first install"              # no model is called while the hold is on
mishe sync --repo "$PWD" --pythonpath "$PWD/src" \
  --unit-dir "$MISHE_SEED_HOME/units" --no-systemctl --no-slices  # render units without changing the host systemd manager
mishe doctor --repo "$PWD" --pythonpath "$PWD/src" \
  --unit-dir "$MISHE_SEED_HOME/units" --no-slices
```

Keep the default `--prefix` (`mishe`) here so the generated unit names match the
`mishe` commands below: once a site records its prefix in `plant.json`, a `sync` with
another prefix refuses (`site ... belongs to prefix ...`) and writes nothing. The
generated-unit marker follows `--prefix` itself (`# mishe-generated:`, `# gk-generated:`
on a sibling). `--claim-prefix` belongs to a new plant's first sync into the live unit
directory, not to this scratch render; a site you create a second time needs the same
flags as the first, or `sync` refuses because the site belongs to a different prefix.

This quick start keeps generated units under the site and does not install or activate them in
your user systemd manager. For a live install, including the separate prefix and unit directory
needed when another plant already uses that manager, follow
[Getting started](docs/getting-started.md#4-install-the-triggers--held). Waking agents run with
your account's access and can change the checkout, so use a repository and account you intend them
to work in.
[Getting started](docs/getting-started.md) covers releasing the hold with `mishe hold off` and
watching the first wake. To stop model calls again, run `mishe hold on --reason "stopping"`.

### How to tell it works

A "pain" is one role's current attention view: the evidence about what that role is watching right
now, shown as a page. The commands below read that view and the signals behind it.

```bash
mishe doctor                                # installed units match what was generated
systemctl --user list-units 'mishe*' 'moving-pin-delivery-*'  # wake paths, timers, failures, a delivery in flight
mishe signal show NAME                      # one signal: its value, source, state and reason
mishe pain read ROLE --launcher dashboard   # a read-only evidence view for one role
mishe view ROLE [--follow]                  # the same plant view in a terminal, without tmux (a terminal multiplexer, the program that draws the panes)
mishe history ROLE                          # what that role did in earlier wakes: start, settlement, yield result, trigger
```

A running plant prints one line per wake, newest first. A real excerpt from this plant's
`docs` role:

```
history: docs, 1877 recorded wake(s), newest first
2026-12-16 05:18  yielded  changed  trigger signal:repo-change  -- engine exit 0
2026-12-16 04:23  yielded  verified  trigger signal:repo-change  -- engine exit 0
```

A site that has not woken that role yet says `no wakes recorded yet`: the ledger is empty,
not the command broken. A role with no charter file is not a site that has not woken yet:
`mishe history` answers `unknown role 'ROLE'` (exit 2) with the charter path to create, the
same refusal as `mishe view`, so a removed role's old rows cannot read like a live one.

A failed unit turns its signal RED and wakes the role that resolves it; it does not write that
role a DM. A signal's `observed_at` moves only when its value changes: a signal checked again and
still GREEN keeps its old `observed_at`. To tell whether a monitor is alive, read `state`: a
reading older than its `max_age` is read back as UNKNOWN.

## The minds

A role is a charter in the site's `charters/` directory plus a wall the role keeps edited. For
example, `genome` owns the runtime and checks CI, `health` recovers from failures, `senses` owns
sensors and their validity, and `docs` keeps this book. Roles divide attention, not file
ownership: any role may fix a small problem it finds in any file. Sites differ: a role exists when its
charter file does. The full list is in [Roles](docs/roles.md). **The operator is you**, the human
owner; the `operator` shell is a convenience, never a place an agent waits. `mishe --help` lists
every command.

## Limits

- Agents act with your account's access inside the checkout you give them. Nothing here isolates them.
- Model usage counts against your provider's limits. Mishe supplies neither models nor credentials.
- There is one checkout and one branch, `main`. Each author commits its own scoped work. The checkout's post-commit hook (a git script that runs after
  each commit) pushes it to `origin/main`. If `origin/main` is behind local `main`, the recurring `main-publication` duty retries the push. `genome`
  checks CI and the live consumers.
- Local state (walls, signals, messages, wake records) stays in the ignored site and is never committed.
- Senses of a physical space need the owner's explicit agreement, keep only derived readings, and cover only what the owner granted.
- A green test, an active unit or a busy message log is not proof that work landed or was useful. Check the result itself.

## Documentation

| You want to… | Read |
| --- | --- |
| Set up a site and watch the first wake | [Getting started](docs/getting-started.md) |
| Understand the culture and its couplings | [Mesh](docs/mesh.md) |
| See how a wake, a signal and a yield fit together | [Working as a durable mind](docs/wall-coordination.md) |
| Read the runtime design | [Core runtime](src/mishe_tauftauf/core/README.md) |
| Read the agents' rules | [Seed doctrine](src/mishe_tauftauf/seed_doctrine.md) |
| Find anything else | [Documentation index](docs/README.md) |

Layout: `src/` is the runtime, `checks/` the independent checks, `tools/` the guard and activation
tooling, `tests/` the tests, `research/` recorded reviews and `docs/` this book.

[`LICENSE`](LICENSE) is CC0-1.0. What it covers and how the project is versioned: [Licensing and releases](docs/licensing.md).
