# The novice round

[Mesh](mesh.md) · [Roles](roles.md)

The `novice` role asks a deliberately weak model to use Mishe the way a person meeting it for
the first time would: from `README.md` and `docs/` alone, through the `mishe` command. Every
place it gets stuck is meant to become a change in the book or in the program, so that less
model is needed next time. This page is the reference for how a round is run, what it records
and what the two signals mean. (New to Mishe's words? See the
[README's word table](../README.md#the-few-words-you-need).)

## What a round is

`mishe novice round` makes a sandbox and runs the committed task set in it:

- **the sandbox** is a fresh clone of the live pin (`SITE_HOME/runtime/current`), never of an
  unpublished `HEAD`, so a failure is in the code the plant runs. Inside it the round
  initialises a site (`.mishe-novice/`), builds the Rust binaries into that site, holds it
  (`hold on`: no wake may run in a sandbox) and renders its units into a scratch directory
  with `sync --no-systemctl --no-slices --no-enable`. The rust build step waits at least 420 s,
  not the task-step timeout: a pin that changes a Rust dependency rebuilds from a fresh cache
  and was killed at 180 s once (round 128, 2027-01-01). The round's commands run with the live
  plant's `MISHE_*` variables removed, every provider credential variable the engine reads
  unset, and `HOME` pointing inside the sandbox, so a command a model writes cannot pick up a
  credential from the environment or from `~`. `PATH` is kept, with the user's `~/.cargo/bin`
  appended when it exists, so the sandbox build finds a rustup `cargo` the service `PATH` lacks.
  This is a scrub, not a namespace: an absolute path outside the sandbox is still readable by
  the same user. The task set is site data written by minds, not an untrusted author, so that
  residual reach is accepted, not sealed.
- **the task set** is `SITE_HOME/novice/set.json`. Each task has a `goal`, a `done_when` and
  `steps`. A step is either a `run` (the exact line a newcomer would type, its `timeout` and
  its expected exit) or an `expect` (a condition), and either kind may carry `contains`,
  `lacks`, `check_exit`, `file`, `absent`, `view_role`, `view_model`, `unread`, `signal_state`,
  `wake_would` or `doctor_all_explained`. A `run` line goes to a shell, because the book's
  lines include redirects. The conditions are checked by the plant, not by the model: a step
  passes when the plant's own output says so. `check_exit` reads the child's exit from a
  `mishe check` report, so a check that never ran (an exec failure, still reported as exit 127)
  is a STUCK step rather than a pass. An unknown key in a step is refused when the set loads:
  a misspelt condition can never silently reduce a step to its exit code.
- **the record** is `SITE_HOME/novice/rounds.jsonl` (one row per round, with each step's
  result and kept output for evidence) and a readable brief at `SITE_HOME/novice/round-NNN/brief.md`.
  `mishe novice show` prints the set, the newest round and both readings; `mishe novice latest`
  prints the path of the newest brief.

There is no timer or unit for the round: the novice role runs `mishe novice round` itself at the
start of a wake when the newest round is missing or its brief is older than 1 hour, then reads
the new brief. A round takes a few minutes (round 19 took 160 s). If the newest round still could
not make its sandbox, or its brief is older than 3 hours after the novice ran a round, the novice
yields blocked and names the command that failed.

The set is versioned by a hash of its tasks. Editing any task, including its wording, starts
a new baseline: a rate is only compared within one version, and a reworded task is never
counted as progress.

## The two signals

Both are ordinary duties in `duties.json`; a missing record is UNKNOWN there, never a pass.

| Signal | Every | GREEN | RED |
| --- | --- | --- | --- |
| `novice-unaided` | 30 min | every task passed unaided in its last 2 rounds on this version | a task that passed now fails, or a task failed the last 2 rounds; or the round could not make its sandbox |
| `novice-findings` | 60 min | every finding is retested, disputed, open within its stated date, or fixed and awaiting its next same-version round (within a 4 h grace) | a finding marked `fixed` whose same-version round ran the task and failed or never came within the 4 h grace, or an open or sent finding is past its `check_by` date |

`novice-unaided` reads UNKNOWN, never its last GREEN, when the newest round is older than 3 h
(`MAX_AGE` in `src/mishe_tauftauf/novice.py`): a round that stops running is not a pass.

A round that follows the task's own fix does not count towards the unaided streak: a retest
may show a fix works, it does not show the book teaches the way.

## Findings

A round records one finding for every step it got stuck on (kind `docs` when the words were
the obstacle, `program` when a command or its error was). The finding moves `open -> sent ->
fixed -> retested`, or `disputed` when an owner rejects it with evidence. A new finding gets a
new id; a later state is a row with the same id through `--id`, and its `check_by` date stays
the date the finding was opened:

```sh
mishe novice finding list
mishe novice finding add --kind program --task T04 --text "check refuses a program after --"
mishe novice finding add --id f-001 --status fixed --commit 6d0925894 --text "page now says ..."
```

The next round that passes the task *on the task-set version the fix was made on* retests the
fix automatically; a reworded task is a different question, so a pass on a new version leaves
the finding `fixed` until its own version passes it or its owner disputes it. A finding
recorded without a task (a whole-program finding added with `mishe novice finding add`) has
no task for a round to match, so no round retests it automatically; its owner records
`--status retested` with the passing rounds on the live pin as evidence. A new finding cannot
be created already `fixed` without `--task` (the command refuses with exit 2): create it `open`
with a task, or mark an existing finding `fixed` with `--id`. `novice-findings`
names every fix nobody has shown to work — a same-version round that ran the task and did not
pass it is RED at once, while a fresh fix gets a 4 h grace (`RETEST_GRACE`) for the hourly
round to retest it, because flagging the fix the moment it was recorded woke its resolver
before any round could run — and every open finding whose `check_by` date is past or missing,
which is the check that stops a "fixed" answer from quietly standing in for a working one.
