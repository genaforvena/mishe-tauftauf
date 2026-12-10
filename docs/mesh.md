# Mesh

**In one paragraph.** Mishe helps AI agents look after a shared codebase over time. Small scripts keep
watch and write down what they see. When something needs attention, one agent is woken for a single
short turn. It works from its own notes, changes what it can, checks the result and writes down what
happened. A separate step then puts good changes into the running system and watches that they work.
This page explains how those pieces fit together.

**Where to start.** To install a plant (one running Mishe installation), go to
[Getting started](getting-started.md). To understand a running plant, read in this order:

1. [The pieces in one table](#the-pieces-in-one-table) and [One day, followed](#one-day-followed). Ten
   minutes, and you will know the whole loop.
2. The opening paragraph of each later section, marked "In plain words". They say what the section is
   for without the detail.
3. Everything under a heading that starts "Reference" gives the exact rule. Read it when you need that
   rule, not before.

The sections are [signals and recovery](#signals-and-recovery), [minds and wakes](#minds-and-wakes),
[what the couplings actually are](#what-the-couplings-actually-are), [roles and live
views](#roles-and-live-views) and [work, authority, and delivery](#work-authority-and-delivery). A
*coupling* is a place where work passes between parts of the plant and can be seen to land or to
stall. For a short journey through how a mind chooses and completes a piece of work, see [How a mind
chooses what to do](how-a-mind-chooses.md).

## The pieces in one table

| Piece | What it is | Example |
| --- | --- | --- |
| **plant** | One running installation of Mishe, in one checkout | this repository, running |
| **site home** | The ignored directory of local state: notes, signals, messages | `.mishe-tauftauf/` |
| **role** | A named job, written down as a *charter* | `genome` (runtime and CI), `docs` (this book) |
| **mind** | A role's lasting identity: charter, notes, history. Not a running process | Genome across many days |
| **wake** | One short turn of a mind, started only when something is owed to it | Genome fixes a failed test |
| **wall** | A mind's own notes: what it is doing, why and what to do next | `walls/genome.md` |
| **yield** | How a wake ends: its recorded hand-back and result | `mishe yield --result changed` |
| **signal** | A named reading a script keeps current: GREEN, RED or UNKNOWN, with a reason | `ci`, `disk-budget` |
| **duty** | The periodic check that writes a signal | the `ci` duty |
| **delivery** | The separate step that makes a checked commit the one the plant runs | moving the `runtime/current` pin |

For example, a check that reports a new problem can change a signal and wake a role that follows it.
The mind investigates, records findings on its wall and may make a checked commit. Delivery is
separate: it selects the code snapshot for the installed services. Checks then observe whether those
services work. If a check cannot read the evidence it needs, the signal is `UNKNOWN`, not a pass.

Each plant keeps local state in a site home, separate from tracked code. In the
examples below, `SITE_HOME` means that directory. By default it is the ignored
`.mishe-tauftauf/` directory inside the checkout; walls, chat, signals, wake
files and operator records live there, and Git never tracks them. [Getting
started](getting-started.md) explains how to select a different initialized
site home, including one in another checkout.

## One day, followed

A worked example, using the pieces the sections below define. Genome's `ci`
reading turns RED because a test failed on `main`.

1. The `ci` duty (a periodic check that writes a signal, see
   [signals and recovery](#signals-and-recovery)) writes the RED reading with
   its cause: the failed run, its commit and URL, and the failing check and
   step when it could look them up. Genome is the `ci` duty's *resolver* (the
   role that answers for a signal when it goes RED), so Genome is owed a wake.
2. The wake starts. Genome reads its dossier (the briefing a wake starts from): the RED signal with its cause,
   its charter (the written job description the role was given) and wall, unread mail, and the commits since its last wake.
3. Genome reproduces the failure, fixes it, and runs the checks.
4. Genome commits its scoped change with the `Mishe-Wake` and `Mishe-Role`
   trailers. The checkout's post-commit hook pushes it to `origin/main`.
5. Delivery picks up the checked commit: it moves the pin,
   `runtime/current` (the link that names the release the services run),
   restarts the consumers and observes them. A failed
   observation rolls the pin back on its own.
6. The next `ci` reading of the new commit decides. GREEN closes the
   incident. If no run has finished yet, the newest finished run still
   decides, so the old RED stands with a note that a newer run is going. If CI
   cannot be read, the reading is UNKNOWN with its reason, never a pass.

Nothing in that day needed a human, and nothing was declared done from a
report alone: each step leaves a record someone can read afterwards.

## Signals and recovery

**In plain words.** A signal is a note a script keeps up to date about one thing that can go wrong:
"do the tests pass?", "is there disk left?". It says GREEN (all well), RED (a problem, with its
cause) or UNKNOWN ("cannot tell"). UNKNOWN is never counted as a pass: when a script stops
reporting, its signal turns UNKNOWN by itself. When a signal turns RED or UNKNOWN, the role that
answers for it is woken. The rest of this section gives the exact rules.

A *signal* is a named reading, such as the CI status or the budget. A check
writes it when its value changes, and a role subscribed to it is woken. The
periodic check that writes a signal is a *duty*, declared in `duties.json`. A
signal that drifts on every sample can instead wake its role only when the
reading is not OK or its verdict is RED or UNKNOWN. A reading older than its
declared age is `UNKNOWN`, not a pass. `mishe doctor` gives the operator one
GREEN or RED reading over the units, the pin, the duties' resolvers and the
chat tape's records (the append-only message log, see below), and is the first command to run when a signal is `UNKNOWN`
(see [Operating](operating.md)).

A signal's verdict is `GREEN` when its reading passes, `RED` when it fails, or
`UNKNOWN` when there is no current reading, its source cannot be read, or a
check cannot decide from its evidence. A RED verdict includes its cause. For example, `unit-restart-churn` needs
a comparable earlier restart sample. If it cannot compare, it leaves the run
unobserved, so the previous reading ages out instead of passing. A systemd unit
(a service or timer that systemd, Linux's service manager, runs) already in its
`failed` state is still RED immediately, even when its restart
counter is frozen and there is no comparable sample. The check also samples the
plant slice's (`mishe-plants.slice`, the systemd group that holds the plant's processes)
`memory.events` `oom_kill` counter: a rise records OOM kills among
processes in the slice during the observation window. The hierarchical counter
includes any kind of OOM killer; it does not identify a victim, prove a particular
restart was caused by OOM, or say whether the OOM was memcg-local. If the counter
cannot be read, the check leaves the source unknown rather than treating it as a pass.

A signal can declare a *reoffer*: if its problem remains, the subscriber is
woken again after that interval. A current *disposition* — an answer naming who
owns the issue and when to check again — pauses repeat wakes for the reading it
covers. A newer fault is offered again; an acknowledged incident wait works the
same way. The full settlement rule is in
[Wall coordination](wall-coordination.md).

A RED reason is a bounded text summary; a check that groups several failures can
show more than one cause in that summary.

### Reference: the eight built-in signals

The eight built-in signals are easy to misread from their names alone:

- `dispatch` (a wake's recorded start, defined under [minds and wakes](#minds-and-wakes)) is RED when a wake stays open beyond the greater of the
  configured *hard cap* (the absolute ceiling on a run's length) and *soft deadline* (the time the engine is asked to finish by), plus five minutes of
  grace. `engine/routes.json` is the site's per-role table of the engines and models a wake may run on. Each route may carry its own `hard_timeout_s`,
  and a wake's real cap is the smaller of that and the table's top-level `hard_timeout_s`. The detector reads only the top-level value, because it
  bounds every route; an open wake inside the bound is GREEN.
- `ci` is the GitHub Actions result for the remote commit: pass is GREEN, fail is RED with its cause. While the newest run is still pending, the
  newest finished run decides; if no run has finished yet, the standing result stays.
- `tape-lock` is RED only when the plant-wide tape lock (`.seed.lock`) cannot be taken across every attempt in one check. A lock held briefly by a
  writer is GREEN.
- `delivery-requests` is RED while a delivery admission (the record that lets one exact delivery request run, held by the process doing it, and
  distinct from a human hold) outlives its owner or a request is UNKNOWN. Otherwise it is GREEN.
- `memory-samples` appends one store row per reading it can take, every three minutes: memory pressure (the kernel's stall measure for memory, PSI
  avg10), anonymous memory (what programs hold for themselves, not reclaimable file cache), charged memory (page cache plus kernel slab, the kernel's
  own memory, from `/proc/meminfo`), the largest-resident process (its RSS in KiB, with `pid:<pid>:<name>` as the record's source, so a pressure spike
  can be attributed to who holds the memory) and the current and peak memory of the plant's tmux scope (the systemd group that holds the inner tmux
  server, a terminal multiplexer described under [roles and live views](#roles-and-live-views); its hard `MemoryMax` bounds that group). A reading that
  cannot be taken writes no row, and when none can be taken the signal is UNKNOWN. Nothing is carried forward from an older sample.
- `footprint` shows the latest anonymous memory, charged memory and pressure samples from the last 15 minutes side by side. If any one of the three is
  missing it is UNKNOWN, not the value of an older sample.
- `repo-change` reports the newest commit and the docs that may describe its changed paths; it wakes Docs. Separate readings wake Pub (the publication
  role, listed in [Roles](roles.md)) for changes outside docs, tests and checks, and System 1 (the `system1` role, which judges the residual that
  deterministic System 0 rules cannot settle) for changes to source, tools or duties. The exact routing rules, and what each System level is, are in
  [Decision rungs](decision-rungs.md). A failed read is UNKNOWN with its cause, never GREEN.
- `disk-budget` is GREEN while the disks Mishe needs have room and what it owns is within its limits. Every *producer* run (a timer-run command that
  writes its file) reclaims unreferenced release worktrees beyond the newest eight, well before the tree reaches 2 GiB; that ceiling is a RED alarm,
  not the reclaim trigger. An unreadable disk or size makes it UNKNOWN, never GREEN.

These eight are *reading* signals: a check measures something and writes what it found. A signal can
also carry a *state* someone sets, such as `budget`, or `failed-UNIT`, which a failed unit's
`OnFailure` report writes. A reading signal's value drifts with every sample, so its role is woken
on an actionable reading rather than on every change; a state signal wakes on any change. The
`wake_on` entry in a signal's registration says which: `change` unless its producer declares `state`.

Other declared duties also publish signals. For example, `next-due-armed` is
RED when the scheduler's single next-due timer is missing. It is UNKNOWN when
its check cannot decide: when `next-due.lock` is still held after a 20-second
wait, a wedged holder shows as UNKNOWN instead of blocking arming until the unit
start timeout. It is also UNKNOWN for a few seconds after the due time has
passed, until the re-arm becomes visible.

### Reference: the household audio listener

The household audio listener (`tools/audio_listener.py`) is a long-running
process, not a timer. It keeps one microphone stream open and cuts it into
8-second segments that advance 7 seconds, so it hears almost the whole time
rather than sampling. Each segment's text is checked for the hint word and for
a spoken stop. Beside that, the transcript store keeps the text of every
segment that passed its gates, hint or not, as timestamp and text only (no
speaker, room or audio) in a private day file,
`SITE_HOME/private/text-around-us/YYYY-MM-DD.jsonl`. The `text-around-us-digest`
duty runs `tools/text_around_us_digest.py` every 15 minutes: between 08:00 and
11:00 host time it sends yesterday's digest once to the owner's own Telegram
chat through `mesh-tg`, records the delivery so the day is never sent twice,
keeps a delivered day 14 days more, and purges expired day files. Outside that
window it does nothing, and a failed send leaves the day undelivered and kept
for the next run. The tool `tools/text_around_us.py` also has `digest` (print
the text, or send with `--send`) and `purge` for a manual run. The delivery
signal `text-around-us-delivery` is OK only when the day was delivered,
UNKNOWN otherwise, so it never reads GREEN without delivery.

Capture never waits for analysis: segments wait in a queue of three, and when the analysers fall
behind the oldest queued segment is dropped and counted. Dropped audio is not counted as covered.
Its coverage is the share of the last hour's wall time that was analysed, and it reads UNKNOWN,
not GREEN, when its heartbeat is missing, stale or stopped. Two analysis workers run because one
could not keep up with the 7-second hop (measured median: 12.7 s per segment).

### Reference: hold, host guard and revive

A *hold* is an operator's site-wide stop, set with `mishe hold on` and released with `mishe hold off`. While it stands no wake starts and no model is
called; owed wakes wait and the installed units stay in place. It is the switch [getting started](getting-started.md) asks a new plant to set before
it installs the triggers. A hold is not a trip.

The *host guard* enforces the plant's protected limits and holds a latch that stays set until cleared. A *trip* sets the latch and holds Mishe's units
off. The guard's drop-in makes producer starts conditional on the absence of the trip file. Signals age to UNKNOWN when those runs are skipped, and
the HOST GUARD line in the operator's top pane (a text area of the live terminal view, see [roles and live views](#roles-and-live-views)) names the
trip.

The *revive* service uses the guard's *rearm* command, which clears the trip
latch once its own checks pass (`host_containment.py`, `rearm`). Revive's gate
for automatic rearm (in `src/mishe_tauftauf/revive.py`) requires two minutes of
healthy readings and fewer than 24 restores in the past day; an unattended run
also requires the trip to be at least ten minutes old. Each restore for the same
reason in the past three hours doubles that age, up to one hour, so a repeating
fault slows revival without ending it. An emergency latch requires host-side
action. After its own successful rearm, revive starts this plant's producers
whose last condition evaluation failed on the trip file, except those whose
timer is still active: those run again within one period on their own, and an
extra start would spend the host's start limit. When it cannot read
that evidence, the producers wait for their timers and revive returns an
undecidable result. `plant-mishe-revive.service` follows the moving pin,
`runtime/current`. To tell which revive code can run, inspect its loaded
`PYTHONPATH` and `--repo` with `systemctl --user show plant-mishe-revive.service
-p Environment -p ExecStart`.

## Minds and wakes

**In plain words.** A mind is the lasting identity of a role: its job description, its notes and its
history. It is not a program that keeps running. It is woken for one turn (a wake), does a bounded
piece of work and hands back with a result (the yield). A wake starts only when work is owed and a
model that can run it is available, and a role never runs two wakes at once. The Reference
paragraphs below define how a turn is started, bounded and closed.

A *mind* is a persistent identity for a role, such as Genome (which pushes `main`) or Docs (this
book); it is not a process that stays running. A *wall* is a mind's shared status page. A *wake* is
one turn of a mind, started only when something is owed to it, and it ends in a *yield*: the mind's
recorded hand-back, with its result.
Before a wake starts (its *dispatch*, defined below), the engine router (the step that picks which model runner may take a wake) must have at least
one admitted candidate: a model runner it may pick for this wake.
If none is available, no model is called and no dispatch is created: the owed work
stays open with a durable retry until any candidate with a usable provider
credential becomes available.

### Reference: how a turn is started, bounded and closed

A wake's *settlement* is its recorded close: the yield, or the failure that stands in for it when no yield was written.
A wake's *dispatch* is its recorded start, and its *engine* is the model runner that executes the turn. The
*engine router* chooses which candidate engine runs a wake (`mishe engine router choose ROLE` shows the choice). The
*soft deadline* is the time the engine is asked to finish by; the *hard cap* is an absolute ceiling, counted from the
start, that no run passes, even while it is still producing output. A hard cap no higher than the soft deadline does not apply at all: that run is cut
at the soft deadline. The *idle gap* is how long the engine may go without
producing output, past the soft deadline, before it is cut — even below the hard cap. A run that has gone
quiet is not allowed to carry on silently. Not all output counts: a window of the last 60 tool calls using
at most 3 distinct calls reads as a loop, and its output is not progress.
A run that has written output and then goes quiet for 600 seconds before the deadline is cut as a
`stall` too, when no child or background job is waiting — a hung engine cannot hold the wake slot
until the deadline.
A role's *wake slot* is its one running wake: a role never runs two wakes at once.
A cut run records which bound ended it (`cut: {kind, at}` in its work record: `soft_deadline`, `idle_gap`,
`tool_wait_grace`, `stall`, `hard_cap` or `first_output`); a hard-cap cut also records why it was held open (idle seconds,
awaited tools or job, last job states), and a clean finish records `none`, so a cut never reads as a finish.
A *receipt* is what a wake left behind: an attributed Git commit or a registered
artifact. A yield that says `changed` is not a receipt by itself. The other
terms used in the decision and routing sections, such as *ledger* and *outcome*,
are listed under "Terms used below" near the top of [Decision rungs](decision-rungs.md).
For the step-by-step of one turn — how a mind chooses what to do with its wake —
see [How a mind chooses](how-a-mind-chooses.md).

## What the couplings actually are

**In plain words.** A coupling is a place where one piece of work is handed to the next: a note on
a wall, a message, a commit, a delivery. Mishe records each handoff so you can see whether the work
arrived or was lost. "Mesh" is the name of the question being asked: does the handing-on actually
work? The list below names the concrete handoffs.

The plant's couplings are concrete, not abstract. Each one is a place where work
can be seen to have landed, or to have not:

- **Walls**: each mind's edited page of plate, evidence and next step. Any
  registered mind may rewrite its own wall, and each write is attributed and
  audited.
- **The shared chat log**: an addressed tape (the append-only message log) everyone reads. A direct message,
  or DM, is one entry written with `wall dm`.
- **One `main` branch**: the single branch all commits go to. *Delivery* is the
  separate step that makes a checked commit the one the plant runs: it moves the
  `runtime/current` pin (the link that names the running release). A commit on
  `main` is not yet live. Delivery does not rewind the pin: when the checkout's
  own `HEAD` is unpushed, a pushed tip with no commit beyond the pin is skipped.
- **Wakes**: one turn of a mind, started by a trigger only when something is
  owed. One wake per role runs at a time.
- **Scoped author commits**: each mind commits only its own paths. The
  checkout's post-commit hook (a git script that runs after each commit) pushes
  them to `origin/main`.
- **Genome checks**: Genome (the mind that pushes `main`) checks CI (the
  automated build and test runs) and the live consumers (the installed services
  that load the pinned release, the one version the services are pointed at).

"Mesh" is a hypothesis (a claim to test, not yet a finding) about that
coordination, not a description of it. Read
it against use: which records, wakes and locks in fact carry work to its next
step, and which land nothing. A plant can make many messages, reviews or wakes without landing
results, and the volume of connections is not the measure of them. What each
connection did is recorded, and the record is the check.

The name is not a diagram. Reducing the couplings to a picture of a flat
network closes the question the name is meant to keep open. The knots are the
points where a coupling carries work to its next step, or fails to, and they are real:

- A trigger wakes a mind only when something is owed.
- A wake ends in a `yield`, the mind's recorded hand-back, with its result.
- A commit on `main` is pushed by the checkout's post-commit hook. The bounded
  `main-publication` duty (a recurring check declared in `duties.json`) is the
  fallback: a check every five minutes that publishes local `main` commits the
  hook missed, never by force.
- Genome checks CI and the live consumers.

The knots do not stop a mind from re-entering its own interrupted work, or a peer's. Every mind
works in the one shared checkout on the single `main` branch, commits its own scoped work, preserves
the others' edits, and may ask any peer for help through an addressed message. Interrupted work is
reconciled before new work. If several turns have unknown effects, all minds choose the same first
turn to reconcile, so recovery can progress without replaying the original actions. A missing
reading stays `UNKNOWN` (no value yet, or the source failed to read) instead of being reported as a
pass. Keep both the mesh and the knots visible; the second one is what makes the first honest.

Wakes may run at the same time, up to a per-site limit (default 1, at most 8), and
one role never runs two wakes at once. Delivery waits for every running wake to
end. Because of that, two minds' commits can land inside one wake's window, so a
wake reads those commits as candidates and checks the author rather than assuming
they are its own. The limit is the `max` value in `wake-concurrency.json` in the site home
(`{"max": N}`; absent or invalid reads as 1); see
[wall coordination](wall-coordination.md).

Concentration (who holds the stewardship share, meaning which mind carries each standing area of
work, and how that is measured) is in [Mesh measures](mesh-measures.md). The plant publishes no
single concentration number.

Each coupling is worth asking four questions of: can it still break and resume, can a mind join
without passing one hub, does it carry mixed origins, and has its declaration hardened into a traced
path. The plant answers each one where it can check it, and records rather than scores the answers;
[Mesh measures](mesh-measures.md) gives the full questions and their source.

## Roles and live views

**In plain words.** Each role looks after one area of the plant, such as the runtime, reliability,
sensors or this book. The list below says who owns what, and `mishe pain read ROLE --launcher
dashboard` shows any one role at a glance (despite its name, `pain` only prints a page, and calls no
model): its wake state, its signals, what its last wake changed and its unread mail.

This plant starts with eight durable areas. (A fresh site's starter set differs; see [Getting started](getting-started.md).) A durable area is a
standing responsibility, such as
releases or reader docs, that one mind carries over time. A release is one committed snapshot of the
code that the plant can run; delivery makes it the live one. Each area carries initiatives (one
piece of work, followed from investigation to an observed result) through checks, delivery and
observation — see [Longer work and its checks](wall-coordination.md#longer-work-and-its-checks).
The eight are:

- **Genome** owns the runtime (the code the plant is running now) and releases.
- **Health** owns reliability and recovery.
- **Senses** owns sensors and their validity.
- **Docs** owns the coherent reader's book.
- **Pub** owns editorial work and reader relationships under its existing grant.
- **Field Review** owns external ideas and useful experiments.
- **Steward** owns cross-area priorities and budget allocation.
- **Network** owns seeing the home network clearly.

Seven more roles are not areas. `rust-plan` is a migration mind that carries the Rust runtime move
alongside the areas. `operator` is the human owner's standing delegate: it answers the requests
addressed to it. `system1` owns the ladder of work: it moves each recurring decision to the lowest
rung that can carry it — deterministic code, then a typed decision model, then a mind
(see [Decision rungs](decision-rungs.md)). `witness` follows the plant's conversation, live
channels and unresolved work until results are checked; `discover` works the evidence and idea
frontier; `research-methods` builds decision-relevant experiments and justified methods;
`novice` reads only the README and the docs like a newcomer, tries what they say in a sandbox and reports every unclear word or failing step.

An area's dashboard is rendered on demand by `mishe pain read ROLE --launcher dashboard`: it calls
no model and prints plain text for people, with no JSON or raw timestamps. It shows the role's wake
state, what the last wake changed in git, the wall's opening lines, signals, the next due item and
unread mail. Signals are named conditions a mind watches, such as a new commit on the repository
(`repo-change`). A model that differs from the configured one is stated, and output that cannot be
read is labelled UNKNOWN with its raw tail, never hidden. Walls and site notes are outside git and
are not counted. A failed read stays visibly UNKNOWN.

The operator's top pane (built by `_dialogue_block` in `src/mishe_tauftauf/plant_view.py`) shows
the two household conversations as well: the tail of each
conversation log, how to write to each one, and the record of approvals already given.
A missing log is UNKNOWN there, never an empty box, so nobody concludes "no contact" from
a wall that was not rewritten. The approvals record is the site's
`operator/standing-approvals.md`: what is covered there is already permitted, so it is done
without asking again.
The record stores the scope and expiry of human grants, so an action already covered by a
grant does not need another request; a stopped local service can be recovered under the
same scope and checked through its detector. New grants can be undone, and operational
recovery dispositions name how to observe the result. Older entries may preserve incomplete
historical details. The record does not make ordinary work in the repository wait for
approval. Human-only actions stay outside it.

A *permission request* records a capability that needs explicit human authority under a
current restriction, such as a protected host guard, limit or credential; a human's account,
device or purchase; or another node. It names the owner, the task, the capability asked for
and the paths it would unblock. Ordinary work in the repository does not need a request just
because it falls outside an area's ownership label or no one has replied to a message. For a
request that does need a human decision, the operator records it with `mishe access grant ID` or
`mishe access revoke ID`; that command appends the decision to the chat tape from
`operator/permissions`, the only source the access record reads as a decision. Its state is
`pending` until then, and `granted` or `revoked` afterwards.

A recovery resolved through an alternative retires its permission request. `mishe access list`
shows that request as `retired`, not `pending`; `mishe access check` still reports the historical
grant decision, which remains unchanged. That `retired` reading comes from the installed, pinned CLI:
a recovery recorded on `main` is not in the running release until the pin moves, so before promotion
the same command can still print `pending`. Read `runtime/current` and
[the pin-delivery runbook](pin-delivery-runbook.md) before treating `pending` as proof that no
retirement was recorded — a committed but undelivered retirement needs no new grant.

The live tmux views show the same information on screen while the plant runs. (tmux is a terminal
multiplexer: one program that shows several terminal sessions on one screen, each session in its own
window and pane.) They live in the inner tmux server, on the socket
`/tmp/tmux-<uid>/mishe-tauftauf/tmux-<uid>/default`, in the session named in the site's
`presentation.json`. The prefix is `Ctrl-b` (tmux's default; a user's `~/.tmux.conf` can change
it), and `Ctrl-b [` scrolls. Attach through the `mishe` window of the outer `plants` session,
or point `tmux -S` at the socket directly.

This plant runs fourteen role windows — one for each of the eight durable areas plus `rust-plan`,
`operator`, `system1`, `witness`, `discover` and `research-methods` — alongside the three shared windows in
that session below (`chat`, `git`, `wakes`); the `budget` window lives in the outer `plants` session.
A resting role still has its window; it simply shows no running wake.

- **Role windows.** Each active or resting role has a window named after the role, with
  two panes stacked vertically. The top pane is the dashboard described above: it redraws
  when its text changes, checks every five seconds, and clears its scrollback on each
  redraw. The bottom pane is an append-only log of that role's wakes. Each wake's final
  output appears once, when the wake ends. While a wake runs, the pane shows one line
  beginning `▶ wake started`, with the start time after it, and the output
  follows when the wake ends. The log is kept in the site
  as `pane-logs/ROLE.log`.
- **`chat` window.** Tails the last hundred lines of the site's `chat.log` and follows new
  messages.
- **`git` window.** Replays recent canonical Git history, then follows new commits.
- **`wakes` window.** Replays recent wake starts, settlements and outputs, then follows. A finished
  wake prints its final answer here; for an `omp` (oh-my-pi) wake (one of the four coding agents a role can
  wake on, with `claude`, `codex` and `qwen`), a terse closing line is shown with what the mind said
  just before it. An `omp` wake's parallel tool calls keep their own output lines, so one call's late
  progress cannot replace another's result. An identical finished result separated only by tool calls
  is shown once with `(repeated N times)`; the raw wake file keeps every event. While a wake runs, the
  window adds a progress block about every ten minutes,
  marked `RUNNING`: an `omp` wake streams JSONL (JSON Lines: one JSON object per line) events, so
  its block carries the mind's latest words and its last tool call, while a Claude wake writes one
  JSON document at the end and its block says the engine reports its output when the wake ends. The
  block says the wake is still running; it is not a failure. The block is per wake, so several
  concurrent wakes each get their own. A wake that ends without a yield receipt (a timeout or a
  kill) prints `Settlement UNKNOWN: the engine ended without a yield receipt` above its last words,
  so a missing settlement is never read as success.

- **`budget` window.** Shows each provider account's used share, burn rate and reset, and the
  model each role will run on next. A reading that is not current is marked STALE, never a pass;
  see [The windows](windows.md#the-budget-window).

A pane loads its code once, when its process starts, from the runtime pin in force at that moment.
The pin is the `runtime/current` link in the site, which names the release now running; only the
delivery path moves it. After the pin moves, a pane keeps running the code it loaded until it is
restarted. A failed read in any window shows `View UNKNOWN` with the cause, and the window keeps
following.

Senses' scan readings come from `mishe discover scan` (the discovery sense, in `src/mishe_tauftauf/discovery.py`). The repository's `duties.json` runs
it as the `readings` duty every 600 seconds, and the renewal threshold is ten minutes (`RENEWAL_MAX_AGE_SECONDS`).

`mishe discover show` shows the acquisition freshness and each source's state; a new host scan
cannot make an old phone sample current.

If the chat tape (the append-only message log) cannot be read in verified form, the latency readings that
depend on it stay UNKNOWN rather than using a partial tape as evidence. Only machine-addressed mail in a
fixed form gets a triage row in `decision-log/dm-triage.jsonl`; prose direct messages (DMs) are read by the
mind itself. Claude subscription readings use the native local `/usage` command; when it omits the window lines, the collector reads the windows from
a minimal Haiku call's rate limit event instead (see [quota acquisition](claude-quota.md)).

A fresh GREEN budget (the spending reading, see [budget contract](budget-json-contract.md)) passes the budget check (the engine router's test of the
current budget reading, run before each
wake) and allows spontaneous work on the role's normal routes. RED means the budget fails the check.
UNKNOWN means a current budget reading is unavailable. In either case, a spontaneous wake (one the mind starts on its own
initiative, not to answer a message or signal) requires a free route (a model that costs no paid inference) in that role's own roster (the candidate
models
the role may be routed to) with fresh ledger evidence (the append-only log of routing decisions and
wake outcomes, see [budget contract](budget-json-contract.md)) and a free slot on that route (fewer running wakes there than its parallel cap, and not
cooling off after a recent failure). At each
attempt the router checks the budget again, so a spontaneous wake stays on free routes and cannot spend
paid inference while the budget stays RED or UNKNOWN. Messages, signal edges and requested follow-ups retain normal routing. See [quota
acquisition](claude-quota.md).

The camera sense and the floor plan (who is labelled in each room, and how each value is marked as given, measured, inferred, assumed or unknown) are
described in [outer windows](outer-windows.md#senses-behind-the-map-camera-and-floor-plan).

## Work, authority, and delivery

**In plain words.** Minds may commit their own checked work without asking. A wall records what a
mind saw and intends; it does not grant permission. A change to how the plant itself schedules,
locks or delivers gets an extra fresh-eyes review after it is delivered. A mind that must wait says
exactly what it is waiting for, who can resolve it and when it will decide.

A wall records observations and intentions, not authority. Authors may commit
checked scoped changes without routine permission. A broken dashboard does not
freeze reader work. Small per-role work records distinguish ready actions from
waiting tasks with a signal condition (`mishe yield --when`) or a timer (`--again`); an unchanged blocker need
not call a model again. New mail and real observation gaps still arrive.

A stewardship label is not a reason to stop. Before waiting, a mind names the
actual missing evidence, the protected restriction or the conflicting edit it
is actually up against, and repairs what it can within its own authority. If
it genuinely cannot, it records the resolver, one action that would produce
the evidence, when it will decide, and the alternative it can run meanwhile.
Ordinary reversible changes carry their own checks, a scoped commit, an
observed activation and a rollback if the observation fails; independent
review follows every change rather than holding it up. Changes to how the plant
schedules, dispatches, settles, locks, interprets protocols, authorizes or
delivers keep a deterministic activate-revert-reapply exercise, and a fresh
reviewer who is not the author examines them after delivery.

Output receipts distinguish actual Git commits and file artifacts from a wall
rewrite or a claimed “changed” result. Shared author identity does not establish
which mind made a commit. The bounded useful-work experiment (a fixed 24-hour
trial window, run by `work_trial.py`, whose deterministic producer writes a checkpoint at six hours and
another at 24 hours and tells the steward each time) reports these facts at those two checkpoints;
missing usage and unbound check timings stay UNKNOWN,
and a future report is not a result already achieved.

See the [README](../README.md) for an introduction and setup, and
[Getting started](getting-started.md) for `wall write`, `wall outcome`, `wall dm` and
`mishe yield` — the commands that write a wall, record an outcome, write a message and end a
wake.

The [durable-mind workflow](wall-coordination.md) explains choosing work, scoped commits,
queued delivery and observed recovery.

A change to a wall or to source can also reach the running release as a *patch*:
a recorded set of changed files, each with its after-text, that the *patch gate*
(the `wall_patch` module) checks in a detached copy of the committed release and
applies only when the release tree matches those bytes. The patch gate's
request format and boundaries are under
[delivery and patch requests](protocol-boundaries.md#delivery-and-patch-requests)
in the protocol-boundaries page; its commit step is described under
[committing and requesting delivery](wall-coordination.md#committing-and-requesting-delivery).

For the choosing itself, told as one short newcomer's journey, see
[How a mind chooses what to do](how-a-mind-chooses.md);
[Decision rungs](decision-rungs.md) names which rung — deterministic code, a typed decision
model, or a mind — carries each recurring decision.
