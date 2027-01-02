# Mesh

**In one paragraph.** Mishe helps AI agents look after a shared codebase over time. Small scripts keep
watch and write down what they see. When something needs attention, one agent is woken for a single
short turn. It works from its own notes, changes what it can, checks the result and writes down what
happened. A separate step then puts good changes into the running system and watches that they work.
This page explains how those pieces fit together.

**Where to start.** To install a plant (one running Mishe installation), go to
[Getting started](getting-started.md). To understand a running plant, start with
[the pieces in one table](#the-pieces-in-one-table) and [one day, followed](#one-day-followed),
then follow [How a mind chooses what to do](how-a-mind-chooses.md) for one short journey from
finding work to checking its result. The sections below explain the parts in more detail; begin
with the one you need, using each section's opening paragraph marked "In plain words" as a guide.
Each section links to a reference page for its exact rules.

The sections are [signals and recovery](#signals-and-recovery), [minds and wakes](#minds-and-wakes),
[what the couplings actually are](#what-the-couplings-actually-are), [roles and live
views](#roles-and-live-views) and [work, authority, and delivery](#work-authority-and-delivery). A
*coupling* is a place where work passes between parts of the plant and can be seen to land or to
stall. For system units, wake limits and launcher details, see [Operating](operating.md) and the
[reference for how a turn is started, bounded and closed](reference-turns.md).

## The pieces in one table

| Piece | What it is | Example |
| --- | --- | --- |
| **plant** | One running installation of Mishe, in one checkout | this repository, running |
| **site home** (also called the *site*) | The ignored directory of local state: notes, signals, messages | `.mishe-tauftauf/` |
| **role** | A named job with a written *charter* (job description; see [minds and wakes](#minds-and-wakes)) | `genome`, `docs` |
| **mind** | A role's lasting identity: charter, notes, history. Not a running process | Genome across many days |
| **wake** | One short turn of a mind, started only when something is owed to it (*owed*: work the mind must answer for, such as a RED signal it resolves, or a message addressed to it) | Genome fixes a failed test |
| **wall** | A mind's own notes: what it is doing, why and what to do next | `walls/genome.md` |
| **yield** | How a wake ends: its recorded hand-back and result | `mishe yield --result changed` |
| **signal** | A named reading with a freshness state and a verdict (GREEN, RED or UNKNOWN) | `ci`, `disk-budget` |
| **duty** | The periodic check that writes a signal | the `ci` duty |
| **engine** | The coding agent a role runs on: Claude Code, `omp`, `codex` or Qwen Code | `omp` |
| **delivery** | The step that makes a checked commit the code the plant runs | moving `runtime/current` (the release link) |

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

Do not search this directory recursively: a busy plant keeps tens of GB of releases, wakes,
artifacts and events here. Recursive `grep` (a text-search tool) or `find` (a file-name search
tool) can load large amounts into memory, exhaust the
plant's memory limit and trip the host guard (the check that enforces the plant's protected limits;
observed 2026-11-16; see [hold, host guard and
revive](reference-hold-guard-revive.md)). Measure IO pressure if a search seems stuck: a recursive
search that has read gigabytes and is still in state D is walking the site home, not the checkout.
Search the tracked checkout instead, and open site files by their exact path.

Two traps recur. First, ripgrep (the fast text-search tool whose command is `rg`) is guarded per
wake by `RIPGREP_CONFIG_PATH`, and GNU grep by a per-wake `grep` shim prepended to the wake
engine's `PATH` (both written by `wake.py`). The shim adds `--exclude-dir=<site home basename>`,
which also covers `rtk grep` because it forwards to GNU grep from `PATH`, and refuses a
directory operand that resolves inside the site home with exit 2 (an explicitly named file
stays searchable), because GNU grep ignores `--exclude-dir` for a directory named on its
command line (observed 2026-12-26: four wakes passed the site home as a search root and
walked 1.4-4.6 GiB each); GNU grep itself ignores
`RIPGREP_CONFIG_PATH`, `.gitignore`, and any `.rgignore`, so before the shim a repo-root
`rtk grep -r <pattern> .` walked `.mishe-tauftauf/` too (observed 2026-12-16: a pub wake search
read >6 GB and drove IO pressure (PSI, the kernel's measure of time spent stalled on IO) some
avg10 above 30; on 2026-12-22 01:37Z two wakes repeated it, 59k files and 2.8 GiB, and tripped
`host-load-headroom`). Second, the guards key on the site home's directory name and resolved
path: the ripgrep config excludes the site home even when it is named directly, and the grep
shim refuses a directory operand inside the site home, but name tracked paths (`src/`,
`docs/`, named files), not `.` alone. For a direct GNU grep outside the wake engine's guarded
`PATH`, add `--exclude-dir=.mishe-tauftauf` (or the site home's basename) to any recursive
search from the checkout root, and never pass the site home itself as a search root.

## One day, followed

A worked example, using the pieces the sections below define. Genome's `ci`
reading turns RED because a test failed on `main`.

1. The `ci` duty (a periodic check that writes a signal, see
   [signals and recovery](#signals-and-recovery)) writes the RED reading with
   its cause: the failed run, its commit and URL, and the failing check and
   step when it could look them up. Genome is the `ci` duty's *resolver* (the
   role that answers for a signal when it goes RED), so Genome is owed a wake.
2. The wake starts. Genome reads its dossier (the briefing a wake starts from):
   the RED signal with its cause, its charter (the written job description the
   role was given) and wall, unread mail, and the commits since its last wake.
3. Genome reproduces the failure, fixes it, and runs the checks.
4. Genome commits its scoped change with the `Mishe-Wake` and `Mishe-Role`
   trailers (a *trailer* is a `Key: value` line in the last paragraph of a commit message,
   which git reads as metadata; see [wall-coordination.md](wall-coordination.md)). The
   checkout's post-commit hook pushes `main` to `origin` in the background after each
   commit. If that push fails, the `push-lag` check (which compares local `main`
   with `origin/main`) goes RED once the oldest unpushed commit is more than 15
   minutes old; a short gap reads GREEN. The hook's own log is not what decides
   the reading.
5. Delivery picks up the checked commit: it moves the pin,
   `runtime/current` (the link that names the release the services run),
   and observes the live consumers. New wakes pick up the new release at
   their next start; a long-lived process keeps the code it started from
   unless it follows the pin itself (the audio listener and several outer
   panes do). A failed observation rolls the pin back on its own. A leaf
   tool promoted on its own (see [per-component deploy](component-deploy.md))
   is served from `components/NAME/current` and is not moved by the pin.
6. The next `ci` reading of the new commit decides. GREEN closes the
   incident. If the newest commit's run has not finished, the newest finished
   run on the branch still decides, and carries its cause either way: the old
   RED stands with a note that a newer run is going, and an old pass reads
   GREEN with the finished run named, so neither looks like a verdict on the
   newest commit. If nothing on the branch has finished yet, the standing
   result stays. If CI (the automated build and test runs) cannot be read, the
   reading is UNKNOWN with its reason, never a pass. One exception: when the
   newest commit is pending and the lookup of the newest finished run fails,
   the standing result is kept (not turned into a pass).

Nothing in that day needed a human, and nothing was declared done from a
report alone: each step leaves a record someone can read afterwards.

Commits that do not break anything still have a reader. The `repo-change`
signal wakes the docs role on every commit: it names the docs that mention
each changed path, and the docs role fixes or deletes a passage the commit made
stale, or records that the docs are still right. Authors update the
explanations their own change affects; the docs role is the net under them,
not a gate on their commit.

## Signals and recovery

**In plain words.** A signal is a note a script keeps up to date about one thing that can go wrong:
"do the tests pass?", "is there disk left?". Its freshness state says whether the reading is
current; its verdict says GREEN (all well), RED (a problem, with its cause) or UNKNOWN ("cannot
tell"). A fresh reading can still have a RED verdict. UNKNOWN is never counted as a pass: when a
script stops reporting, its signal becomes stale and its verdict becomes UNKNOWN. A change to a
signal's reading wakes the roles subscribed to it, including its *resolver* (the role that answers
for it), according to one of three rules: the default `wake_on: change` wakes on any new value,
including a GREEN recovery; `wake_on: state` (a condition to consult, such as the large-load gate)
wakes only when the reading is not OK (stale, expired or unreadable) or its verdict is RED or
UNKNOWN, so a fresh GREEN does not wake and a repeated RED with only a new measurement is not
re-woken inside its reoffer; and `wake_on: note` (a watch whose GREEN/RED fires are the common
state, such as `root-fs-band`) wakes only on a stale, expired or unreadable reading, never on a
verdict word. The rest of this section gives the exact rules.

A *signal* is a named reading, such as the CI status or the budget. A check
records a new reading when its value changes; some checks also mark a new incident
or commit as a change even when the value repeats. A subscribed role (named with `--subscribers` when the signal is registered; see
[getting started](getting-started.md#registering-a-signal)) is woken according
to the signal's wake rule. A duty's `resolver` in `duties.json` is the role that answers for its
signal; `mishe signal show NAME` prints only the reading, not the roles it wakes (see
[operating](operating.md#is-it-healthy) for the lookup). The periodic check that writes a signal
is a *duty*, declared
in `duties.json`. That file sits
at the root of the checkout (the repository, not the site home); it is plain JSON (a text
format of keys and values) you can open in any editor. A signal that drifts on every
sample can instead wake its role only when the
reading is not OK or its verdict is RED or UNKNOWN. A reading older than its
declared age is `UNKNOWN`, not a pass. `mishe doctor` gives the operator one
GREEN, RED or UNKNOWN reading over the installed units, the pin and wrapper (the
launcher the `mishe` command runs through), release
promotion, each duty's resolver, the chat tape's records (the append-only message log, see
below) and whether the site is kept out of Git. It is the first command to run when a
signal is `UNKNOWN` (see [Operating](operating.md)).

A signal's verdict is `GREEN` when its reading passes, `RED` when it fails, or
`UNKNOWN` when there is no current reading, its source cannot be read, or a
check cannot decide from its evidence. A RED verdict includes its cause. For example, `unit-restart-churn` needs
a comparable earlier restart sample. If it cannot compare, it leaves the run
unobserved, so the previous reading ages out instead of passing. A systemd unit
(a service or timer that systemd, Linux's service manager, runs) already in its
`failed` state is still RED immediately, even when its restart
counter is frozen and there is no comparable sample. The check also samples the
plant slice's (`mishe-plants.slice`, the systemd group that holds the plant's processes)
`memory.events` `oom_kill` counter: a rise records out-of-memory (OOM) kills among
processes in the slice during the observation window. The hierarchical counter
includes any kind of OOM killer; it does not identify a victim, prove a particular
restart was caused by OOM, or say whether the OOM was charged to a process's own
memory cgroup (`memcg`, the kernel group a service's memory is accounted and capped
in) rather than elsewhere. If the counter
cannot be read, the check leaves the source unknown rather than treating it as a pass.

A signal can declare a *reoffer*: when the interval passes and the problem is
still there, the subscriber is woken again. If the signal reads clear by then,
the re-offer is retired without a wake; a stale, RED or unreadable reading is
still owed a wake, except that a `wake_on: note` signal clears a re-offer on
any fresh reading, RED included, because its verdict word never wakes a
subscriber. A current *disposition* — an answer naming who
owns the issue and when to check again — pauses repeat wakes for the reading it
covers. An *acknowledged incident wait* — a waiting task in the role's work
record that names the signal (see
[Wall coordination](wall-coordination.md#choosing-and-continuing-work)) — also
pauses repeat wakes for that role while the wait is unchanged. A newer fault is
offered again. The full rule for when a reading is settled is in
[Wall coordination](wall-coordination.md).

**In plain words.** `signal-coverage` watches the answers to the other signals. A RED reading
that has stood for more than 15 minutes with no wake of its owning role since it turned RED is
flagged *unattended*. A RED or UNKNOWN reading that nobody has answered within its response
bound is flagged *ignored*. The response bound is twice the signal's maximum age, and at least
30 minutes: no wake, outcome or state change inside that time counts as an answer. Either flag turns `signal-coverage` itself RED, which wakes its
registered subscribers (steward and health). A wake that is only queued behind a running wake (the *pending* state: waiting
its turn, not ignoring the reading) does not count as unattended. The answer a subscriber gives
is a *disposition*: a short record that names an owner and when to check again (set with
`mishe disposition set`, see [operating](operating.md)). While it is current, it pauses repeat
wakes for that reading; when it lapses, or the verdict word changes, the reading can be flagged
again. A lapsed answer whose resolver is already running is a recheck in progress, not an ignored
reading.

The exact counting rule behind the unattended flag: a subscriber's wake counts as attending the
RED if that wake was active at or after the RED's turn. A started owner wake unit queued behind
a live dispatch holder (a running wake or a delivery holding the plant's dispatch lock) is
pending rather than unattended, unless one of these holds:

- a skip was recorded at or after that start;
- the start outlived the wake's 30-minute lock-wait bound;
- the unit is no longer active (unmeasured unit state counts as not active).

An active verdict-coverage known disposition on a `wake_on=state` signal does not make a RED
attended. When the same verdict word repeats, the check records the RED as dispositioned and
does not count it as unattended, so it does not wake the owner again and undo the quieting (the
damping: no repeat wake for the same reading) that answer asked for. A new verdict word still
counts as unattended.

When no subscriber is registered, any role's wake counts for this measurement only;
counting it does not subscribe the role or route the original signal to it.

A RED or UNKNOWN from `signal-coverage` itself wakes its registered subscribers, steward and
health (both listed in the signal registry). An ignored reading is aged from
the turn of its RED/UNKNOWN run, not from the newest re-observation: a live producer
that keeps declaring its input UNKNOWN refreshes its observed time but does not reset
the bound. A lapsed known disposition whose resolver's wake already started and is
still running, or whose started unit is queued behind a live dispatch holder within
the 30-minute lock-wait bound (live unit, no skip), is a recheck in progress rather
than an ignored reading; a dead, unmeasured or over-bound start still reads ignored.

A RED reason is a bounded text summary; a check that groups several failures can
show more than one cause in that summary. The dossier also shows the check's own
raw output from `signals/NAME.detail`, but only when that file was written for the
reading being shown: a leftover detail file from an earlier run (for example from
a duty since renamed or removed, or one older than the producer's latest run) is
reported as absent, not quoted as the current cause.

Every reading that changed a signal is appended to `SITE_HOME/signals/edges.jsonl`, one JSON
object per line (time, name, state, value or reason). Each such line is an *edge*: the record of
one transition, such as a signal going from GREEN to RED. `mishe signal show NAME` prints the current reading, followed
by one `disposition:` line (kind, owner, recheck time and evidence) when an active, unexpired
disposition answers it; expired or malformed dispositions are not printed.
`mishe signal show NAME --edges 10` adds the newest stored transitions (oldest
first, with time, value/state, revision and any reason) and a run summary — how many unhealthy
runs, their total time, and the run still open — so a reading that recovered before the wake ran
still shows what happened. Unhealthy means the state is not OK or the value is `RED` or
`UNKNOWN`; an `UNKNOWN` edge does not end a `RED` run because it means not measured, not recovery.
For a filtered or full history, read the file (`jq` is a JSON filter):

```sh
jq -r 'select(.name == "NAME") | [(.at | todate), .state, ((.value // .reason // "") | tostring)] | @tsv' \
  "$SITE_HOME/signals/edges.jsonl"
```

A fresh site has no such file yet, so `jq` reports `No such file or directory`: that means no
signal has changed a reading, not that the command is wrong. The same file with
`select(.state != "OK")` lists every signal that left its normal state, newest last.

The exact rule for each built-in signal is in [the reference for the built-in signals](reference-signals.md).

### The household audio listener

**In plain words.** The household audio listener is a long-running process that keeps a
microphone open and cuts it into short, overlapping segments. It transcribes each segment
of Russian speech with a local GigaAM model, falling back to the smaller Whisper model
when GigaAM is unavailable, and keeps the passing transcript in a private day file under
`SITE_HOME/private/text-around-us/`. It only hears: a separate call watcher reads that
file, and when a row names Mishe a small intent step decides what the call needs: a
device change or a short spoken reply it does itself, or a wake for the `speaker` mind
(which plays the "Yes" clip first). The listener's coverage signal reports how much of the last hour was
analysed, which can read GREEN while almost nothing was heard, so it also reports what
share of the segments returned text. The exact rules are in [its
reference](reference-audio-listener.md).

### Hold, the host guard and revive

**In plain words.** A *hold* is an operator's site-wide stop: owed wakes wait, no model is
called and the installed units stay in place. A *trip* is different: the host guard sets a
latch when the plant exceeds a protected limit (heavy load, memory pressure, a stuck
sentinel) and holds Mishe's units off, killing long-running residents too. A rearm clears
the latch, and *revive* does that automatically once its checks pass and healthy readings
hold; a trip can also be cleared by an explicit rearm. A rearm does not leave residents dead:
revive restarts the units it recorded as active before the trip, and the `units-after-trip`
duty starts any unit left dead in the stopped slices once per episode after a 120-second
grace. Any unit still dead is reported by the `units-after-trip` reading (RED, resolver
health) and can be started by hand. The exact rules are in [their reference](reference-hold-guard-revive.md).

## Minds and wakes

**In plain words.** A mind is the lasting identity of a role: its job description, its notes and its
history. It is not a program that keeps running. It is woken for one turn (a wake), does a bounded
piece of work and hands back with a result (the yield). A wake starts only when work is owed and a
model that can run it is available, and a role never runs two wakes at once. The linked
reference page defines how a turn is started, bounded and closed.

Each role has its own job: Genome publishes `main`, Docs keeps this book. Each mind's shared status
page is its *wall*. A wake's *dispatch* is its recorded start, and its *settlement* is its recorded close: the yield, or
the failure that stands in for a yield when none was written.
Before a wake starts, the engine router (the step that picks which model runner may take a wake)
must have at least one *admitted* candidate: a runner that is in the route table, not retired,
not cooling off after a failure, under its parallel limit and backed by a fresh account
reading and a usable provider credential.
If none is available, no model is called and no dispatch is created: the owed work
stays open with a durable retry until one becomes available. When every candidate is cooling
for a provider-stated reset farther out than the ordinary rate-limit backoff, the retry is set
to the reset (at most one day) rather than a short recheck; a shorter stated reset still
rechecks. See [engine routing](engine-routing.md).

The exact rules for how a turn is started, bounded and closed are in [its reference](reference-turns.md).

## What the couplings actually are

**In plain words.** A coupling is a place where one piece of work is handed to the next: a note on
a wall, a message, a commit, a delivery. Mishe records each handoff so you can see whether the work
arrived or was lost. "Mesh" is the name of the question being asked: does the handing-on actually
work? The list below names the concrete handoffs.

The plant's couplings are concrete, not abstract. Each one is a place where work
can be seen to have landed, or to have not:

- **Walls**: each mind's edited page of open work, evidence and next step.
  Any registered mind may rewrite its own wall, and each write is attributed
  and audited.
- **The shared chat log**: an append-only message log everyone reads. A direct
  message (DM) is one entry written with `wall dm`.
- **One `main` branch**: the single branch all commits go to. *Delivery* is the
  separate step that makes a checked commit the one the plant runs: it moves the
  `runtime/current` pin (the link that names the running release). A commit on
  `main` is not yet live. Delivery only moves the pin forward: it targets the
  newest commit after the pin in the checkout's history (`release advance`), and
  it does not check whether that commit has been pushed to `origin/main`.
- **Wakes**: one turn of a mind, started by a trigger only when something is
  owed. One wake per role runs at a time.
- **Scoped author commits**: each mind commits only its own paths on `main`.
  The checkout's post-commit hook publishes each commit to `origin/main`; the
  `main-publication` duty is the fallback if the hook misses one.
- **Genome checks**: Genome checks CI and
  the live consumers (the installed services that load the pinned release).
  Authors make commits, the hook and duty publish them, and delivery separately
  makes checked code the version the services run.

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
they are its own. The limit is the `max` value in `SITE_HOME/wake-concurrency.json`
(`{"max": N}`), read from directly inside the site home directory; an absent,
malformed or out-of-range value reads as 1. When a site registers a host-pressure
signal (`plant-cpu-throttle` or `host-load-headroom`) and its latest reading is not a
fresh GREEN, the effective limit narrows to one and wake starts are spaced 30 s apart
across roles, so recovery does not start every owed mind at once. A queued start
re-evaluates that cap as it waits, so slots freed by a cleared reading are used
instead of waiting behind the single pressured slot. The interactive `speaker` role runs in its own lane: a dedicated slot
outside `wake-concurrency.json` and the host-pressure cap, one priority
lane above the shared route `max_parallel` cap, a 5 s own start spacing
with no 30 s pressure start gate, and the first-in, first-out queue skipped
(ordinary starts queue in arrival order and let every earlier ticket take a
free slot first, see [wake queueing](wall-coordination.md#wake-queueing)).
One role still runs at most one wake at once, the dispatch lock serializes
it with delivery and activation, and every hold and delivery admission
stops it. That pressure mode
also stays in effect for 180 s after the latest of the reading's own turn to GREEN, a
start made while the reading was itself non-GREEN, or the release of a wake admitted
under pressure that outlived the window. Admission is the dispatch-slot grant, not the
unit's process entry: a unit that entered while pressure held, queued, and took its slot
after the reading was GREEN does not extend recovery. A wake that merely ran across the pressure
episode does not reopen the window when it releases, and a start made only inside the
recovery window does not refresh the window. A release that extends the window is not
itself treated as a pressure-mode start, so a wake that began on a GREEN host before that
release does not extend the window again; a steady stream of starts or releases therefore
cannot keep pressure mode alive on a healthy host. Thus a single fresh GREEN sample, a long RED
episode with no start, or a wake that held the pressure slot past the window does not
release every owed wake together onto the still-warm CPU slice and drive it RED again.
The `wake-pressure-stuck`
check (every 120 s, resolver genome) samples that state against the signals: it turns RED
only when pressure mode stays in effect across twice the 180 s recovery window while every
registered pressure signal reads fresh GREEN and its stored GREEN edge is older than that
span, naming the signals, edge age and persistence. The `wake-starvation` check
(every 120 s, resolver genome) keeps repeated hold fencing visible even while
`overdue-intention` reads a pending replay as HELD: it turns RED when 10 or more unserved
wake skips occur in a trailing hour or a pending replay reaches 30 min, naming per-role
counts, the oldest pending replay and, when the routing ledger covers it, which wakes
held the slots it waited for and for how long. See
[wake queueing](wall-coordination.md#wake-queueing).

Concentration (who holds the stewardship share, meaning which mind carries each standing area of
work, and how that is measured) is in [Mesh measures](mesh-measures.md). The plant publishes no
single concentration number.

Each coupling is worth asking four questions of: can it still break and resume, can a mind join
without passing one hub (a single point everything must go through), does it carry mixed origins,
and has its declaration hardened into a traced path. The plant answers each one where it can check
it, and records rather than scores the answers;
[Mesh measures](mesh-measures.md) gives the full questions and their source.

## Roles and live views

**In plain words.** Each role looks after one area of the plant, such as the runtime, reliability,
sensors or this book. The list below says who owns what, and `mishe pain read ROLE --launcher
dashboard` shows any one role at a glance (despite its name, `pain` only prints a page, and calls no
model): its wake state, its signals, what its last wake changed and its unread mail. The
`--launcher` flag is accepted for compatibility but does not change the output: both its forms
(`headless`, the default, and `dashboard`) print the same plain-text view (see [Operating](operating.md)).

This plant starts with nine durable areas. (A fresh site's starter set differs; see [Getting started](getting-started.md).) A durable area is a
standing responsibility, such as
releases or reader docs, that one mind carries over time. A release is one committed snapshot of the
code that the plant can run; delivery makes it the live one. Each area carries initiatives (one
piece of work, followed from investigation to an observed result) through checks, delivery and
observation — see [Longer work and its checks](wall-coordination.md#longer-work-and-its-checks).
The nine are:

- **Genome** owns the runtime (the code the plant is running now) and releases.
- **Health** owns reliability and recovery.
- **Senses** owns sensors and their validity.
- **Docs** owns the coherent reader's book.
- **Pub** owns editorial work and reader relationships under its existing grant.
- **Field Review** owns external ideas and useful experiments.
- **Steward** owns cross-area priorities and budget allocation.
- **Network** owns seeing the home network clearly.
- **Speaker** owns Mishe's voice in the room: the spoken call path from its name to an answer, and the mouth.

Seven more roles are not areas. `rust-plan` is a migration mind that carries the Rust runtime move
alongside the areas. `operator` is the human owner's standing delegate: it answers the requests
addressed to it. `system1` owns the ladder of work: it moves each recurring decision to the lowest
rung that can carry it — deterministic code, then a typed decision model, then a mind
(see [Decision rungs](decision-rungs.md)). `witness` follows the plant's conversation, live
channels and unresolved work until results are checked; `discover` works the evidence and idea
frontier; `research-methods` builds decision-relevant experiments and justified methods;
`novice` is a small model that knows only the README and the docs. Its round (`mishe novice round`,
see [the novice round](novice-round.md)) clones the live pin into a sandbox, runs a committed set of newcomer tasks
(`SITE_HOME/novice/set.json`) there, and checks every step with the plant's own commands, so
the score is the plant's, not the model's self-report. The set is versioned by a hash of its
tasks, so a reworded task starts a new baseline instead of looking like progress. The round's
record feeds two signals: `novice-unaided` (RED when a task that passed now fails) and
`novice-findings` (RED when a same-version round failed a fix or none ran it within 4 h). The model reads the round's brief and
says which part of the book made it guess, whether the fix belongs in the words or in the
program; the next round that passes that task retests the finding.

An area's dashboard is rendered on demand by `mishe pain read ROLE --launcher dashboard`: it calls
no model and prints plain text for people, with no JSON or raw timestamps. It shows the role's wake
state, what the last wake changed in git, the wall's opening lines, signals, the next due item and
unread mail. Signals are named conditions a mind watches, such as a new commit on the repository
(`repo-change`). A model that differs from the configured one is stated. A dashboard section that
cannot be read is labelled UNKNOWN with the read error. Walls and site notes are outside git and
are not counted. A failed read stays visibly UNKNOWN.

The operator dashboard also shows the household conversation channels: the tail of
Ilya's and Rozalia's conversation logs, the inbound Telegram stranger log, how to
write to each one, and the record of approvals already given.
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
device or purchase; or another node. A mind records one with `mishe access request ID`
and its `--owner`, `--task`, `--capability`, `--unblocks` and `--reason` flags; it names the
owner, the task, the capability asked for and the paths it would unblock. Ordinary work in
the repository does not need a request just
because it falls outside an area's ownership label or no one has replied to a message. For a
request that does need a human decision, the human owner records it with `mishe access grant ID` or
`mishe access revoke ID`; that command appends the decision to the chat tape from
`operator/permissions`, the only source the access record reads as a decision. Its state is
`pending` until then, and `granted` or `revoked` afterwards.

A *recovery* similarly records one unresolved obligation so the mind can keep working:
`mishe access recover ID` takes `--owner`, `--task`, `--resolver`, `--missing`, `--action`,
one or more `--alternative`, `--cutoff` (an ISO 8601 time with a timezone, for example
`2026-12-21T00:00Z`) and `--evidence` (a
file inside the site). It states the missing prerequisite, the bounded action that would
remove it, the permitted *alternatives* to advance meanwhile, the cutoff and the evidence.
With `--capability`, `--unblocks` and `--reason` it also files a permission request under
the same ID; without them it is a local repair only. `mishe access recoveries` lists open
recoveries with their status and next action. `mishe access resolve ID` closes one with
`--evidence FILE` and the `--checked-action ACTION` that was done, plus `--via-alternative`
when the action was an alternative. When the recovery carries a permission request, its
recorded action needs the request `granted` first; otherwise the recorded action is checked
off directly.

A recovery resolved through an alternative retires its permission request. `mishe access list`
shows that request as `retired`, not `pending`; `mishe access check` still reports the historical
grant decision, which remains unchanged. That `retired` reading comes from the installed,
pinned CLI (command-line interface):
a recovery recorded on `main` is not in the running release until the pin moves, so before promotion
the same command can still print `pending`. Read `runtime/current` and
[the pin-delivery runbook](pin-delivery-runbook.md) before treating `pending` as proof that no
retirement was recorded — a committed but undelivered retirement needs no new grant.

The live tmux views show the same information on screen while the plant runs. (tmux is a terminal
multiplexer: one program that shows several terminal sessions on one screen, each session in its own
window and pane.) They live in the inner tmux server, on the socket
`/tmp/tmux-<uid>/mishe-tauftauf/tmux-<uid>/default`, in the session named in the site's
`presentation.json`. Mishe sets the prefix to `Ctrl-a` for that session (tmux's own default is
`Ctrl-b`, and a user's `~/.tmux.conf` can change the global one), and `Ctrl-a [` scrolls. Attach
through the `mishe` window of the outer `plants` session, or point `tmux -S` at the socket
directly. The outer `plants` session keeps tmux's default `Ctrl-b` unless your own configuration
changes it.

Each role named in `presentation.json` has one window in that session, with the three shared
windows below them (`chat`, `git`, `wakes`); `tmux -S <socket> list-windows` shows the actual set.
The `budget` window lives in the outer `plants` session, and [Outer windows](outer-windows.md)
describes that session's windows. At the time of writing there are sixteen role windows: one for
each of the nine durable areas plus `rust-plan`, `operator`, `system1`, `witness`, `discover`,
`research-methods` and `novice`. That list changes when a site seats or drops a role, so prefer
the session's own window list. A resting role still has its window; it simply shows no running
wake.

- **Role windows.** Each active or resting role has a window named after the role, with
  two panes stacked vertically. A resting role's window is still there; it just shows no
  running wake.
  - The top pane is the dashboard described above: its follower redraws when a watched
    file changes (wall, dispatch, hold, signals, mail, intentions, its own wake's
    files or git state) and otherwise refreshes its clock and ages every five seconds
    (every second for the interactive `speaker` role). It fits the pane it runs in and clears its scrollback (the pane's
    retained history of earlier output) on each redraw.
  - The bottom pane logs that role's wakes. The site log is `pane-logs/ROLE.log`, which
    rotates to `pane-logs/ROLE.log.1` after 5 MB. While a wake runs the pane shows one line
    beginning `▶ wake started` with the start time, and the wake's final output appears
    once, when it ends.

  `mishe pain read ROLE --launcher dashboard` prints the same dashboard; it reports the
  current dispatch, and `Dispatch UNKNOWN` does not say that the role never ran. For a
  history of starts and settlements, run:

  ```sh
  mishe history ROLE          # newest first; add --json for the raw entries
  ```

  Each line gives the start time, settlement state, yield result, trigger and detail. A wake
  with no settlement yet reads `UNKNOWN (no settlement recorded)`; that does not mean success.
  A role with no charter answers `history: unknown role` (exit 2), the same as `mishe view`, so
  a removed role does not read like a live one that never woke.
  On a fresh site with a charter and no wakes yet it says so plainly instead of failing — there is no past
  wake to show until the first dispatch runs, and running one is a model call a sandbox may
  forbid (see [getting started](getting-started.md)). `mishe history` never starts a wake.

  The output looks like this (excerpt of the live `docs` role, newest first): a header
  with the count, then one line per wake — local start time, settlement state, yield
  result, trigger and detail:

  ```
  history: docs, 1877 recorded wake(s), newest first
  2026-12-16 05:18  yielded  changed  trigger signal:repo-change  -- engine exit 0
  2026-12-16 04:23  yielded  verified  trigger signal:repo-change  -- engine exit 0
  ```

  `no yield` in the result column means the wake ended without yielding.
  The entries come from `SITE_HOME/decision-log/wake-gate.jsonl`, joined per wake by key.
  For captured engine output, use the `wakes` window or `pane-logs/ROLE.log` when that
  operator log exists. A read of the role's mail is logged separately in
  `decision-log/wake-mail.jsonl` as a `mail-read` row (state `returned` or `failed`, with
  elapsed and CPU time). A read that fails also leaves a pair of wake-gate rows, a start
  and an `unknown` end naming the raised error, so `mishe history` shows that wake as
  UNKNOWN rather than claiming none ran; it still reads only the wake-gate ledger and
  does not show the `mail-read` rows themselves.
- **`chat` window.** Tails the last hundred lines of the site's `chat.log` and follows new
  messages.
  - To read older chat, open `SITE_HOME/chat.log` in a pager and move back through the
    file.
  - `mishe feed` validates and prints the entire canonical tape; it is useful for a complete
    read, but loads the whole tape at once, so prefer the file for a large site.
- **`git` window.** Replays recent canonical Git history, then follows new commits.
- **`wakes` window.** Replays recent wake starts, settlements and outputs, then follows.
  - A finished wake prints its final answer here. For an `omp` (oh-my-pi) wake — one of the
    four coding agents a role can wake on, with `claude`, `omp`, `codex` and `qwen` — a terse
    closing line is shown with what the mind said just before it. An `omp` wake's
    parallel tool calls keep their own output lines, so one call's late progress cannot
    replace another's result. Repeated finished results for one tool call are shown once with
    `(repeated N times)`, even when other parallel calls finish between them, but only when the
    finished text is the same: a call that finishes first with one text and later with another
    keeps both outcomes. Equal results from
    different calls stay separate. Streams without call identities collapse only adjacent repeated
    results, with tool-call lines allowed between them. The raw wake file keeps every event.
  - While a wake runs, the window adds a progress block at each ten-minute
    mark after it starts (the first at ten minutes, then every ten minutes),
    marked `RUNNING`. A block is drawn only once the wake has retained engine
    output (the `.prompt.out.*` file its engine writes); an unsettled start record older than two hours gets no
    block: that age is a stale record, not a running wake (`PROGRESS_MAX_AGE`
    in `plant_tape.py`). An `omp` wake streams JSONL (JSON Lines: one JSON
    object per line) events, so its block carries the mind's latest words and
    its last tool call; a Claude wake writes one JSON document at the end, so
    its block says the engine reports its output when the wake ends. The block
    says the wake is still running; it is not a failure. The block is per wake,
    so several concurrent wakes each get their own.
  - A wake that ends without a yield receipt — the `wakes/<key>.yield.json`
    file `mishe yield` writes last to record how the wake ended, distinct from
    an *output receipt* (the factual record of an attributed commit or
    artifact; see [Work, authority, and delivery](#work-authority-and-delivery))
    — prints `Settlement UNKNOWN: the engine ended without a yield receipt`
    above its last words. That happens after a timeout or a kill, so a missing
    settlement is never read as success.

- **`budget` window.** Shows each provider account's used share, burn rate (how fast the account's limit is being used up) and reset, and the
  model each role will run on next. A reading that is not current is marked STALE, never a pass;
  see [The windows](windows.md#the-budget-window).

A pane starts with the code named by the runtime pin in force at that moment.
The pin is the `runtime/current` link in the site, which names the release now running; only the
delivery path moves it. Some panes then follow the pin themselves: the senses, senses-map, network,
wake-view, delivery, house and fleet views probe a moved pin and re-exec onto the new copy
(replace themselves with a fresh copy of the new code, in place), refusing one that would not start.
A pane without that rule keeps running the code it loaded until it is restarted.
[Outer windows](outer-windows.md) lists which views follow the pin.

A failed read in any window shows `View UNKNOWN` with the cause, and the window keeps
following.

Senses' scan readings come from `mishe discover scan` (the discovery sense, in `src/mishe_tauftauf/discovery.py`). The repository's `duties.json` runs
it as the `readings` duty every 600 seconds, and the renewal threshold is the same ten
minutes (`RENEWAL_MAX_AGE_SECONDS` = 600 s in `discovery.py`). One exception keeps its
own baseline fresh between scans: the `slice-throttle` duty (every 300 s) runs the
slice-throttle sampler so the two `sense.cgroup.*.throttle` readings are verified
deltas rather than baseline-stale UNKNOWN when scans gap past 15 minutes; the scan
still owns their verdict (see [the built-in signals](reference-signals.md)).
Under CRITICAL (or uncleared LIMITED/UNKNOWN) host capacity — or a stale capacity
reading older than `GUARD_MAX_AGE` (300 s) — `mishe discover scan` holds instead: it
prints the reason and exits 0 without scanning. A hold is bounded by the snapshot's own
expiry: once the retained scan is provably older than the `readings` duty's `max_age`
(1320 s), one renewal runs anyway, because a snapshot past that age reads UNKNOWN to its
subscribers and a silent detector saves nothing. An unreadable or straddling age keeps
the hold, since it is no evidence of expiry. A missing capacity file, or NORMAL with a
sustained clear window, allows the scan.

`mishe discover show` shows the acquisition freshness and each source's state; a new host scan
cannot make an old phone sample current. A verified reading may also carry its own
`expires_epoch_s`: once past it, `discover show` prints `UNKNOWN expired (verified when scanned, validity ended since)` even inside
a recent scan (the Note3 body-app `sense.space.light` reading is valid for 30 s inside the
~10-minute scan cadence; the adb sampler is the separate `sense.space.light.adb-sampler`
reading and reports verified lux only inside its calibrated 0-14 lux band).
An UNKNOWN `sense.space.light` with `light-not-current-or-delayed` still prints the
receipt age and names the producer condition that failed: `producer: status=<value>`
when the sample's status is not `fresh-clock-conditional`, and
`delayed_at_receipt (receipt span N s)` when the producer flagged the receipt as
delayed (usually phone/host clock offset), so a fresh receipt age beside UNKNOWN
does not read as a contradiction. When that node's measured `clock_domain` offset is
current and consistent, the span detail also names the receipt latency left after
subtracting it (`4.0s after subtracting the measured 49.7s host-minus-phone clock
offset (range 3.5-4.5s)`); the producer's delayed verdict still keeps the reading
UNKNOWN.
A published sample without a lux value is a source coverage gap, not corrupt data: `sense.space.light` reads
UNKNOWN with `light-null-gap` whose detail is the last receipt age (`last-receipt=<stamp> age=<...>`). When the
producer's own node-state verdict declares deliberate silence, that declaration names the reason instead of
`light-null-gap` (the same age detail), so a dropout reads as itself rather than "malformed boundary".
The scan notification re-renders that light at send time, so its alert matches `discover show`.
A sustained absence of the body-app light is named, not left as a bare gap: when the light
channel stays absent across reads with the same session and sequence for at least a minute,
`sense.space.light` reads UNKNOWN with `light-stream-frozen`. The first read of each freeze
streak records its onset in `discovery/space-light-freeze.json`, appends it to
`discovery/space-light-freeze-history.jsonl`, and routes one event from `discover` to
`research-methods`; later reads of the same streak advance the record without a second event.
The event's `producer tail` compares the newest light stamp in the phone's queue log with the
delivered sample's phone stamp: a queue more than 10 s ahead names `delivery-stopped`, otherwise
`measurement-stopped`; an absent queue log or missing delivered stamp is named, not guessed.

If the chat tape (the append-only message log) cannot be read in verified form, the latency readings that
depend on it stay UNKNOWN rather than using a partial tape as evidence. Prose direct messages (DMs) and
machine-addressed mail alike are read by the mind itself. Claude subscription readings use the native
local `/usage` command; when it omits the window lines, the collector reads the windows from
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
paid inference while the budget stays RED or UNKNOWN. Messages and requested follow-ups are
never held. A signal edge that would wake a paid role is held while its budget is not GREEN,
unless a free route has a slot; see [the budget gate](operating.md#the-budget-gate) and
[quota acquisition](claude-quota.md).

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
waits: `--continue` for concrete follow-through, a signal condition
(`mishe yield --when`) for a real prerequisite, or `--again` only for a named
time-bound recheck or as the fallback paired with one; an unchanged blocker
need not call a model again. New mail and real observation gaps still arrive.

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
which mind made a commit. The bounded useful-work experiment — a fixed 24-hour
trial window that ran in November 2026 (`work_trial.py`, whose deterministic
producer — the script that writes the reading, here a fixed script making no
model call — wrote a checkpoint report at six hours and another at 24 hours
under `work/experiment/` in the site home, and told the steward each time) —
counted each wake's attributed commits, engine time and dirty paths left at a
cut; reports stop at 24h and are retained as final evidence. Missing usage and
unbound check timings stayed UNKNOWN in them, and the trial keeps no live
reading.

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
