# Operating a plant

This page is the day-to-day reference for a running plant: how to see if it is healthy, pause it,
change it, and read what went wrong. The words used here (`signal`, `wake`, `wall`, `duty`, `pin`,
`SITE_HOME`) are defined in the [README's word table](../README.md#the-few-words-you-need) and in
[Mesh](mesh.md). For the first install, use [Getting started](getting-started.md) instead.

The short `mishe` command resolves the site from `$MISHE_SEED_HOME` or
`$MISHE_TAUFTAUF_HOME`; `--home SITE_HOME` overrides both. `SITE_HOME` below
means that resolved directory, the ignored site home where local state lives
(see [Mesh](mesh.md)). The option is global, so it goes before the
subcommand: `mishe --home SITE_HOME doctor`.
After the subcommand the command rejects it as an unrecognized argument.
Examples below assume one is exported.

## Is it healthy?

Start with `mishe doctor`; the rest of the list drills into what it reports.

```sh
mishe doctor                                  # installed units vs generated, tape, git hygiene
systemctl --user list-units 'mishe*'          # wake paths, producer timers, failures
mishe signal show NAME                        # one signal: value, state, source, event, reason
mishe signal show NAME --edges 10             # the reading plus its newest stored transitions
mishe stats --window 24h                      # model tokens and cost per provider/model, from OMP's stats.db
cat SITE_HOME/dispatch/ROLE.json              # the role's last dispatch
mishe pain read ROLE --launcher dashboard     # the read-only evidence view for a role
mishe view ROLE [--follow]                    # the same plant view in a terminal; --follow repaints it
```

`mishe signal show NAME` shows one reading; add `--edges N` to print its newest stored transitions
(the trigger for a wake whose reading already recovered) followed by a run summary: unhealthy run
count, total time, the longest closed run (start, length and reason) and the open run (an
`UNKNOWN` edge does not end a `RED` run). To see which
signals a role subscribes to, run
`mishe view ROLE` and read its `Signals` section, which groups them by reading and names at
most two per group (`+N more` hides the rest). For the complete list, read the registry
directly (with `SITE_HOME` set, as in [Mesh](mesh.md)):

```sh
jq -r --arg role genome 'to_entries[] | select(.value.subscribers | index($role)) | .key' \
  "$SITE_HOME/signals/registry.json"
```

`mishe signal show NAME` prints the reading, not the roles it wakes. To find who answers a RED
signal, read its subscribers from the registry; a duty's `resolver` in the checkout's
`duties.json` is the role that repairs it, since a duty may also subscribe watchers beside it:

```sh
jq -r '.["NAME"].subscribers | join(", ")' "$SITE_HOME/signals/registry.json"   # who is woken
jq -r '.duties[] | select(.name == "NAME") | .resolver' duties.json         # the duty's resolver
```

For a `failed-UNIT` signal the one subscriber is the unit's current resolver (`resolvers.json`
in the site home overrides which role resolves which unit; see [When a unit fails](#when-a-unit-fails)).

`mishe view` starts no work and writes nothing. An unknown role exits 2.

`mishe doctor` prints `GREEN`, `RED` or `UNKNOWN` and exits 0, 1 or 3 respectively.
It is GREEN only when every expected unit is present and unchanged, the Mishe pin
(`runtime/current`, the release the units load) and wrapper (the launcher `mishe`
runs through) match, release promotion probes pass, every duty (a periodic check
that writes a signal; see [Mesh](mesh.md))
has a resolver role (the role that repairs its failures) with a charter, the tape (the shared message log) parses, and the site is out of Git.
"Pin and wrapper match" means the Mishe pin and the operator wrapper import every
module they name. Any failed check after the unit read is RED; a unit that cannot be
read at all is UNKNOWN. When expected units differ while a promotion holds the
dispatch lock exclusively, doctor releases the shared plant lock and waits up to
60 s for that promotion's unit sync, then reacquires the plant lock and compares
once more before reporting drift. Releasing the plant lock matters: the
promotion holds the exclusive dispatch lock before its sync asks for the plant
lock exclusively, so holding it through the wait would block the very sync being
waited for (2026-12-27 08:06Z, a promotion overlapping doctor's start). The
window between the pin flip and its sync
(`release_promotion.activate()` -> `run_units(sync)`) therefore does not turn a
healthy delivery into a RED doctor run; a diff that remains after the wait, or
appears with no exclusive holder, is reported as drift. Missing or unreadable
evidence is never GREEN. Each problem
is printed on its own indented line. When a `doctor` signal is registered, the run
also refreshes it with its GREEN or RED state, unless the run is diagnostic:
`--no-observe`, or any run inside a wake (the harness sets `MISHE_WAKE_KEY`, so a
wake's own doctor never flaps the liveness reading `health` subscribes to). If the
doctor stops running, that signal ages to UNKNOWN.

Doctor also verifies feed record payloads. Each run scans the whole tape for the
tape-level checks (framing and UTF-8, one entry at a time, so its memory does not
grow with the tape), then verifies one bounded window of record payloads from a cursor
stamped in `SITE_HOME/doctor-feed-verified.json`, advancing the cursor and wrapping to
the head at the tape end. A full cycle therefore covers every record, while no single
run pays for a full pass (a cold full-tape pass is longer than the unit's timeout). The
stamp's `cursor` is where the next window starts; `verified_at` is when the last cycle
wrapped to the head. The stamp also records the current cycle's run count and the tape
length it began with. A cycle whose run count exceeds three times the runs needed to
cover that length is stalled — the tape is outgrowing verification, so records stop
being covered while every run still succeeds — and doctor turns RED with a
`feed-verify-stalled` problem naming the last completed cycle's age.

Signal states are `OK` (a fresh value), `STALE` and `UNKNOWN`. A value is `GREEN` or
`RED` for the duty signals. Some duties also print `AMBER`, a middle colour for a
reading that is not yet a fault: pin lag from 60 min to 3 h, and a code-health
improvement over the baseline (a count below it, or coverage more than a point
above it; see below). `AMBER` is the check's own word in its output, not a
stored value. The signal stores only `GREEN` or `RED`: a check that exits 0 reads `GREEN`
whatever it printed, and one that exits nonzero reads `RED` (or UNKNOWN for a declared
unknown code), with its printed text kept as the reason and in `signals/NAME.detail`.
So a code-health `AMBER` (exit 0) shows as `GREEN`, while pin-lag's `AMBER` (exit 1,
listed in its RED codes) shows as `RED` carrying the `AMBER` words. A source that has
stopped reporting becomes UNKNOWN on its own after its `max_age`.

`mishe stats` reads OMP's own usage database (by default `~/.omp/stats.db`) and prints
tokens and cost per provider and model for a window (`--window`, default 24h) with
`--provider`, `--model` and `--folder` filters; `--json` gives the same rows as JSON.
It is read-only and local: it measures what the agents spent, not what Mishe owed. A
row with unpriced requests and no priced cost prints `UNKNOWN` rather than `$0`.
The omp one-shot engine runs with `--no-session`, so a wake's omp run writes no session
file of its own, the stats ingest has nothing new to record from it, and the database's
newest row stops advancing while wakes keep running (newest row 2026-12-12 14:46Z, read
2026-12-13 21:29Z; the adapter has run this way since 2026-11-04). A zero window is
therefore UNKNOWN rather than proof a plant was idle (the fleet usage line says
`stats writer STALE`). Its `FRESH`/`STALE` state is judged by the newest row in the
database, not the file mtime: a manual `omp stats` refresh rewrites the file even when it
ingests nothing, so a young file with frozen content reads `STALE` and an empty
database reads `UNKNOWN`, never `FRESH`. (The `stats-refresh` duty that once ran that
refresh every 15 min was retired 2026-12-14: with `--no-session` it could only rewrite
mtime over frozen content, and `fleet-budget`'s `stats_writer_stale` already names the
dead writer at a 24 h threshold. The replacements are `stats_writer_stale` for the
writer and the wake streams below for usage.) The wake streams under `SITE_HOME/wakes/` do carry per-turn
`usage` records: `tools/wake_cost_rows.py --hours N` sums them per wake and model
(turns, tokens, cost, seconds) without the database, and the fleet view's own
`wake usage 1h:` and `wake usage 24h:` lines (via `fleet_budget.wake_usage`) name each
plant that burned a shared subscription over the last hour and the last day; either row
shows a paid plant's provider-reported dollars in parentheses when that window spent money, so the 24 h row is the one that
still shows spend for a plant idle this hour — and list a scanned
plant that spent nothing as `idle: tgft 0 tok` when it ran no wake, or `no tokens: gbt 0 tok (7 wakes)`
when its wakes ran with zero usage (quota wait or 429 refusal), instead of dropping it. The budget view
does not read them.

### Reading RED lines on a fresh site

Lines that name a host's own units or probes (for example the `wrapper`, the launcher the
`mishe` command runs through, or the `root-fs probe`, a check of how long the root
filesystem takes to flush writes) depend on the machine, not on the install. On a fresh
site you can read on past them: `wrapper mishe-tauftauf: unreadable` means the site's own
launcher (`SITE_HOME/bin/mishe-tauftauf`) has not been written yet (a delivery writes it,
and `./bin/mishe` from the checkout works meanwhile), and the `root-fs probe` lines stay
RED until a `SITE_HOME/operator/dual_probe.py` exists and its unit samples
`SITE_HOME/operator/dual-probe.jsonl`. Nothing in this repository installs that probe
file, so on a new machine it reads UNKNOWN/RED rather than GREEN. Each such line names one
reason to act on in its own way: `installed unit ... missing` means the probe unit file
does not exist in the unit directory yet; `ActiveState=...` means systemd reports the
probe not running; `skipped by its condition and never restarted` means containment held
the probe's start at boot and nothing restarted it after the latch cleared. While the host
containment latch is present (a readable `tripped`/`emergency` latch under
`/var/lib/mishe-containment`), the doctor instead names that latch, its reason and latched
time — `held by the host containment latch 'tripped' (reason '...', latched HH:MM:SSZ);
the plant is stopped on purpose and revive rearms it, so the probe is down and writes no
sample by design` — and an unreadable or malformed latch is named rather than swallowed.
That latch line is the guard working, not a dead probe to hunt, and it replaces the
`skipped by its condition ...` line whenever the latch is present (that line now appears
only once the latch is gone). `newest sample ... old` and `no readable sample` mean the
probe file in `operator/dual-probe.jsonl` is stale or absent; and `loaded fragment '...'
is not the installed unit` means the unit file exists on disk but systemd reports a
different path as loaded (`release_promotion.py` fires on any mismatch, whatever the
quoted path is). Which path that is depends on what systemd last loaded: empty when
nothing was ever loaded, the live plant's unit path after a scratch sync that does not
touch systemd (`--no-systemctl` writes the scratch files but loads none of them, so
systemd still reports the live unit it loaded earlier), or a transient unit of the same
name. In a scratch render or a fresh install that line needs no action beyond reading on,
whichever path it quotes: it is the same not-yet-installed state the other probe lines
name, listed beside them. On a live plant it does need action — reload the user units
(`systemctl --user daemon-reload`) or start the installed probe — because the loaded
fragment naming a different path means the running probe is not the installed bytes.

## Holding and releasing

```sh
mishe hold on --reason "maintenance"   # every wake exits without a model call
mishe hold status                       # prints "held" or "running"
mishe hold off                          # removes the hold, prints "running", resumes owed wakes
```

Units stay installed and triggers keep firing while held; wakes just do nothing, and
what is owed stays owed. `hold off` also resumes the owed wakes that arrived while held.
The file belongs to whoever wrote it: a promotion (a delivery that installs a new release
and moves the pin, see [Changing the plant](#changing-the-plant)) or root-migration run that writes its
own hold removes only a hold still carrying its own text (a promotion hold carries
`promotion: short activation hold; wakes resume automatically` plus its pid; the
migration flip writes `root migration flip <pid>`), so a manual hold and plant_boot's
boot-guard hold survive both and resume only through `hold off`. The one exception is a
promotion hold whose writer is dead: the periodic doctor run clears it once that process is
gone and the dispatch lock is free (it prints `stale promotion hold removed; wakes
resume`), and the next promotion either clears it too while the dispatch
lock is free, or adopts those exact bytes at its fence and removes them when its block ends
(the hold's pid must prove the writer is gone; a live writer's hold and a legacy pid-less
hold are never adopted, and neither is a hold written after the busy poll that led to the
fence — adoption claims only the exact bytes that poll already saw). Until it is cleared, the
`overdue-intention` check reports a promotion or root-migration hold whose named writer pid is
gone as RED rather than an intentional HELD, so an overdue intention is not hidden behind a
hold no live owner will release. Here the dispatch lock is the plant-wide lock every running
wake holds, and a delivery's fence is its wait for running wakes to release it (see
[Wall coordination](wall-coordination.md)).

## How starts are spaced

`mishe hold off` prints `running` once the hold is gone (`held` if the hold file is still there). A role
that was already started less than 150 s earlier (5 s for the interactive speaker) is not
started again by this call.
That spacing delays a start rather than dropping the owed work: the next scheduler arm —
a producer finishing, or the due timer re-arming — retries it through `resume_owed` while
the role remains owed; `mishe-arm.service` runs the same arm once at boot to re-arm the
next-due timer.
Starts are recorded under a shared lock in `wake-start-ledger.json` (site home): one
entry per role, the last start time the spacing reads, and a reservation written ahead
of a request when a start is pending. It is spacing state, not a wake history:
`mishe due` and every start path rewrite it, and `dispatch/` plus `wakes/` are where what a
wake did is recorded. A start that ends without running work (a hold or delivery admission was
present, or arrived while it waited for a slot) is also recorded at its start time in
`wake-skip-ledger.json`: it still spaces the next start, but the overdue-intention check does not
count it as serving an intention due before it. The skipped start is also kept as a pending
replay in `wake-replay-ledger.json` (keyed by role, latest skip time): the next scheduler
pass after the hold or delivery admission clears starts that role once even when `owed.check`
now finds nothing owed, so an inbox or signal trigger that arrived during the skip is not
dropped.
The entry is cleared when the wake starts engine work, when the wake or its start defers
because routing has no admitted candidate (the engine-wait intention retries it), or when it
deterministically finds nothing owed; a newer skip survives an older wake's clear, and replays
obey the same spacing and host-pressure gates as any other start.
A start still queued behind the dispatch lock
writes no wake prompt either, so it does not serve an intention due before it: service requires a
wake prompt file under `wakes/` written at or after the due time.
The overdue-intention check reports three situations as HELD rather than a routing fault, because a
live owner is still coming: a queued start while a live wake or delivery holds the dispatch lock
(naming the holder), a skipped start whose trigger is still pending in
`wake-replay-ledger.json` as replay pending (naming the pressure-recovery or start-spacing gate
when visible), and a due intention checked within 150 s (`RELEASE_RESUME_S`) of the newest
delivery record under `work/releases/` — the promotion hold was just released and the owed wakes
it resumed are still writing their prompts; the reason reads
`promotion hold released Ns ago; owed wakes resuming` (2026-12-27 00:17:24Z: a tick landed in
that gap and named network's due disposition RED `no wake and no hold`). A skipped start with no
matching pending replay, or a queued start with no live dispatch holder, stays RED. A promotion or
root-migration hold whose named writer pid is gone is
also RED, not an intentional HELD: no live owner will release it, though the doctor clears it once
the dispatch lock is free (see [Holding and releasing](#holding-and-releasing)). When an overdue
intention and an unreadable ledger or wake history occur together, the check still exits 2
(RED) and prints both the RED and UNKNOWN lines, so the overdue signal is not hidden behind
UNKNOWN. A producer that cannot get the ledger lock within
30 s does not stop with an error: the contended step is reported and deferred — a start that could
not be reserved is not requested, the role stays owed, and the next scheduler pass
retries it; a start already requested keeps its write-ahead record for peers
to space against, and a wake whose own start record is deferred still runs.
One producer starting several owed roles shares a single 30 s wait across them
(the whole `resume_owed` loop, not 30 s per role), so the loop fits inside the
producer unit's own timeout; a role later in that loop that cannot take the
lock with the budget left is deferred to the next scheduler pass the same way.
Requested wakes may wait behind the site's concurrency limit (one running wake by
default); they start as earlier wakes finish. A queued start re-evaluates the pressure
cap on every attempt, so slots freed when host pressure clears are used immediately;
the interactive `speaker` role runs in its own lane: a dedicated slot outside the
shared concurrency limit and pressure cap, one priority lane above the shared route
`max_parallel` cap, a 5 s own start spacing, and no pressure start gate; it skips the
first-in, first-out (FIFO) queue. Every hold and delivery admission stops it.
A burst of triggers does not become a burst of wakes. Each role's path unit starts a
debounce unit instead: it waits a coalescing window (120 s by default,
`WAKE_DEBOUNCE_DEFAULT_SECONDS` in `units.py`, with per-role overrides in
`WAKE_DEBOUNCE_SECONDS`; the conversational `speaker` uses 5 s), then the role's
start spacing (150 s; 5 s for the interactive speaker), and starts one wake for
everything that arrived in that window. A failed debounce starts nothing; the role
stays owed and the next scheduler pass retries it. A trigger that lands while the
role's wake unit is still running cannot start a second activation of that oneshot
(systemd merges the request into the running one), so when such a wake ends with an
inbox touch or subscribed-signal edge newer than what it read, it arms a short
follow-up timer that runs the same debounce path for the role after the unit exits.
For the interactive speaker, the debounce stays active a little longer (160 s, so
path triggers coalesce inside the host start budget) and skips the start entirely when
its wake unit is already running, because the live session delivers mail itself.

`mishe due` is the scheduler's timer pass: it expires silent signals and starts an owed
role, then prints only the names of the signals it expired that pass. It does not list
owed roles or unread mail. A role counts as owed when its inbox marker, a subscribed
signal revision, or a due follow-up is newer than its cursor (the last point it read).

## Changing the plant

- **A role:** add `SITE_HOME/charters/ROLE.md`, then `mishe sync` (path unit, drop-in) and
  `mishe doctor`. Removing the charter and syncing removes its units.
- **An engine or model:** edit `SITE_HOME/engines/ROLE.json`. For example, a Claude config can be:

  ```json
  {"engine": "claude", "model": "claude-haiku-5-5", "tools": ["Bash", "Read"]}
  ```

  An OMP config can set its agent directory in `env`:

  ```json
  {"engine": "omp", "model": "opencode-go/iceman-contributor-free", "env": {"PI_CODING_AGENT_DIR": "..."}}
  ```

  The choice applies from the next wake. Four engines exist: `claude`, `omp`, `codex` and `qwen`. `codex`
  runs the `codex` CLI with the login it already holds, and only where the site's engine
  routes file (`SITE_HOME/engine/routes.json`; see [Engine routing](engine-routing.md))
  names it; codex minds run with `-s danger-full-access` (no codex sandbox,
  like claude and omp minds), and the host guard is the boundary. A claude role defaults to
  `claude-haiku-5-5` with the tools Bash, Read, Edit, Write, NotebookEdit, Glob,
  Grep, WebFetch, WebSearch and Agent. An omp wake's own subagents are capped too:
  omp would allow 32 at once by default (`task.maxConcurrency`), each a full omp
  process, and a genome wake with 35 of them spent the unit's 2G cap and was
  OOM-killed as a group (2026-12-15 09:36Z). The omp engine passes a per-run
  overlay (`wake_omp_overlay.yml`) at launch instead of editing the shared
  `~/.omp/agent/config.yml` your interactive omp also reads. The overlay sets
  `task.maxConcurrency` to 4 (the `SUBAGENT_CAP`) and a few per-model settings:
  `tools.intentTracing`; `edit.modelVariants`, which picks replace-mode edits for a
  model whose anchored edits fail; and `compaction.thresholdTokens` 60000. omp's
  default compaction point is the 1M window of the routed models, so no wake stream
  had ever compacted (checked 2027-01-02).
- **A duty:** add it to `duties.json` (producer command, `every`, `max_age`, a
  resolver role, what it replaces), add its controlled-failure coverage by running
  `pytest tests/test_duties.py`, then `mishe sync`. A site-only producer can go in
  `SITE_HOME/producers.json` instead. A check script from the committed release
  runs through the site's `runtime/current` pin link when that pin is a release of
  the plant's own repository (the main plant), so a pin move takes effect on the
  next timer tick without rewriting every producer unit; with no pin yet it falls
  back to the source release the manifest was read from. A sibling plant pins
  main's code while its duties and checks live in its own checkout, so its
  duties manifest and `{repo}/...` scripts are read from that checkout, never
  from main's pinned tree. An exact `{repo}` argument still names the shared
  checkout whose state is being observed.
  A producer runs with `SITE_HOME` as its working
  directory, so use absolute paths for the check script and for files it reads: a
  relative path to a file resolves inside `SITE_HOME`, not inside your checkout,
  and a test like `[ -e weeds.txt ]` then reads GREEN for a file that is absent
  there — while the weeds.txt in your checkout sits unwatched. For
  example, register a signal and run a local check whose exit 1 means RED (the
  check script itself tests the absolute path of the file it watches, here
  `/absolute/path/to/weeds.txt`):

  ```sh
  # /absolute/path/weeds-check.sh
  #!/bin/sh
  if [ -e /absolute/path/to/weeds.txt ]; then echo "weeds.txt exists"; exit 1; fi
  echo "no weeds.txt"
  ```

  ```sh
  mishe signal register gardener-weeds --max-age 900 --subscribers health
  mishe signal run gardener-weeds --red-codes 1 -- /absolute/path/weeds-check.sh
  ```

  `--subscribers` lists the roles woken by the signal, comma-separated; re-registering
  replaces the list rather than adding to it. When the list changes the command
  regenerates the generated units, so a new subscriber's wake `.path` unit watches the
  signal without a manual `mishe sync`; a subscriber with no charter yet gets no wake
  until you create the charter and run `mishe sync`. A re-register that does not pass a
  reoffer or ack keeps the stored `reoffer` and `ack` instead of dropping them, so a
  check that refreshes its own registration does not erase a duty's reoffer. To check who subscribes, run
  `mishe view ROLE` and read its `Signals` section, which names at most two per group, or
  read one signal's full list:

  ```sh
  jq -r '.["gardener-weeds"].subscribers | join(", ")' "$SITE_HOME/signals/registry.json"
  ```

  `mishe signal show NAME` prints only the reading, not the subscribers.

  A subscriber is woken on an edge according to the signal's `wake_on` rule, which
  `mishe signal register` does not set from the command line (it writes the default,
  `change`): `change` wakes on any new value, which suits a signal whose value is a
  state word like GREEN/RED; `state` wakes only on an actionable reading (not OK, or a
  fresh RED/UNKNOWN verdict) and is for a reading that drifts every sample, so it never
  wakes its resolver in a storm; `note` wakes only when the reading is not OK (silence,
  expiry or a failed read) and never on a GREEN/RED flip, for a watch whose fires are
  the common state rather than a fault (`root-fs-band`). A duty in `duties.json`
  declares its own `wake_on` under `signal`; the stored registration is the record, and
  [Signal reference](reference-signals.md) explains the rules in full. For a check
  that only flips between GREEN and RED and whose RED is a fault, the default `change`
  is right: the RED edge wakes. Choose `state` when the value drifts every sample and
  only a bad reading should wake, and `note` when even the RED verdict is just an
  observation.

  By default, a producer exit of 0 means GREEN and 2 means RED; `--red-codes` can
  declare a different RED exit, as in the example. An exit not listed under RED,
  GREEN or `unknown_codes` (a crash, an undeclared code, a missing binary, a timeout)
  sets the signal UNKNOWN at once, never GREEN or RED, and fails the run, which routes
  it to the resolver. A duty may declare `unknown_codes` for "input stale or missing":
  that exit leaves the signal to age to UNKNOWN and the run still succeeds.
  An UNKNOWN signal then carries the check's own reason (its brief detail) rather than
  the stale "expired after ..." text, and an unchanged cause does not rewrite it or wake
  subscribers again; only a change in the cause itself does. When the last GREEN then ages out,
  the expiry carries that same detail only while the producer's cadence beat is still fresh and
  the run that wrote it was a declared-unknown exit (it writes `signals/NAME.declared-unknown`
  beside the detail). A later ordinary GREEN or RED run, or a skipped producer, leaves a fresh
  beat without that marker, so the expiry keeps the plain "expired after ..." text rather than
  quoting a stale GREEN detail as the cause. An already-UNKNOWN reading likewise quotes the
  fresh detail at read time only under that same marker, without rewriting the stored edge, so
  its numbers stay current while subscribers are not woken again.
  Numbers are ignored, sign included: an age, a count,
  or a reading flipping from `-0.4` to `0.4` is the same cause,
  while a different word or a sign that is not in front of a number (`x - y` vs `x - z`)
  is a new one.
  `mishe signal run` exits 0 whenever the check was observed — GREEN, a declared RED, a
  declared unknown or green code — and 2 only when it could not observe: an undeclared
  exit, a missing binary or a timeout, which sets the signal UNKNOWN and routes it to
  the resolver. A declared RED is therefore a successful run, not a failed command: read
  the verdict in `mishe signal show NAME` or the `Verdict:` line of `mishe view ROLE`,
  and expect subscribers to wake on the change. A RED check that prints nothing records
  `check exited N with no output` as its reason; print a short cause line to say more.
  When a reason is the producer's whole structured detail (a JSON document, as
  `household-phones` writes), the `Verdict:` line quotes that document's own `status`,
  `reason` and `note` strings, a body that is not ok before an ok one, instead of
  dropping the cause as machine text; a document with none of those fields still
  reads `(see the signal for machine detail)`.
- **The Ilya Telegram bot:** an external host service (`ilya-telegram-bot.service`,
  working directory `~/finest-tunes`), not a Mishe unit. The `ilya-telegram-bot` duty
  reads its systemd state and poll-loop heartbeat, wakes health when either fails,
  and restarts the service at most twice in 30 minutes. The bot token stays outside
  the repository in the bot's own directory. `@lzhezalia_bot` is the same shape in
  `~/lzhezalia` (model trained on Rozalia's own export), with its own heartbeat and
  `lzhezalia-bot` duty.
  Both bots answer @mentions and replies to their own messages; in groups they also
  answer an occasional untagged message (`BOT_AMBIENT_CHANCE`, default 8%, with a
  per-chat `BOT_AMBIENT_COOLDOWN` of 600 s). The heartbeat records ambient replies.
  `@lzhedarinci_bot` is the third of the same shape in `~/darinci` (Daria's export,
  `darinci-bot` duty).
- **A delivery:** `mishe-deliver` (or `mishe-deliver status`) starts one promotion of HEAD as a detached transient user unit and returns at once.
  `status` prints the running unit, the newest log tail and pin vs HEAD. The path is single:
  - the byte source is a fresh detached worktree of HEAD under `SITE_HOME/releases/<SHA>`;
  - the repository-wide gates run first on it — the parsing-boundary, shipped-book
    path/link/program-path, and shipped-command tests, serially with `-x` before the Rust build —
    then the Rust build and the whole suite run; a gate failure fails the delivery in
    seconds instead of after the build and the suite,
  - the promotion writes its hold once it has the host-wide delivery-check slot (since 2027-01-01
    the slot wait comes before the hold, and `delivery-time` reports it as `slot_wait`), before
    the check stage runs, so a wake triggered during the check cannot extend the later activation wait; the check
    runs without the dispatch lock, and a check failure releases the hold and resumes owed
    wakes,
  - activation takes the dispatch lock and waits for running wakes: up to the longest
    candidate wake ceiling in the site route table plus the 120 s quiet poll plus a 300 s
    startup/teardown allowance (here every candidate carries a 2100 s ceiling, so
    2100 s + 120 s + 300 s = 2520 s; the allowance covers the wake setup and teardown
    spent inside the shared dispatch lock, measured up to 226 s past the ceiling; the
    poll is skipped at any known lock holder, so the activation hold starts at once), so
    a wake running to its legal hard cap is waited out; 2400 s only when that table is
    unreadable;
  - the live consumers are observed; a failed observation rolls the pin back automatically.
  - Read the record `SITE_HOME/work/releases/<sha>-<ns>.json`. The delivery is done when `phase` is `delivered`. The failure phases are
    `check-failed`, `check-mutated-source`, `check-mutated-command`, `rolled-back` and `UNKNOWN`; `reverted` follows a `release revert`.
  - The promotion path mints no `delivery_verified` flag; the legacy wall-patch `verify` still writes one ([Wall coordination](wall-coordination.md)).
- **Pin-delivery check:** `checks/pin-delivery.py` (duty `pin-delivery`) reads the newest orderable promotion by `created_at`
  and the live pointer. Records with a declared non-promotion `kind` are skipped; malformed or unorderable promotion records
    keep the reading UNKNOWN. When the newest record is a superseded orphan but the pin names a
  delivered record, that delivered record is judged instead (concurrent promotions created seconds
  apart can leave a waiting retry newest); an orphan with no delivered record naming the pin stays
  UNKNOWN.
  - GREEN when `runtime/current` has its runtime package and either names the delivered release, or a promotion is still running and younger than
    `--stuck-min`. While a promotion runs, the previous release or the candidate may be the live one, so a mismatch is not a fault.
  - RED when the current release has no runtime package, or no `__main__.py` entry point that calls something under the `__main__` guard. A bare
    import, comment, docstring, builtin call such as `print("hi")` or `len([])`, or a call under an inverted guard dispatches nothing. That is package
    or entry-point loss, during any promotion phase. RED also when the newest promotion failed or rolled back,
    or when an `activating` promotion flipped the pin but died before confirming activation
    and, past `--stuck-min`, its process is gone — the record is a dead run, not UNKNOWN
    forever (2026-12-15 `f4a4e1f9`; see [Wall coordination](wall-coordination.md)).
  - UNKNOWN when there is no promotion record, unreadable or unorderable promotion evidence, or when the pointer is unusable
    (missing, not a directory, or a loop) in any phase, or names a release other than the delivered one once delivered.
  - From a wake, queue `mishe release request` instead (see [Wall coordination](wall-coordination.md)).
    `release advance` and `release promote` refuse to run inside a wake: the wake holds the shared
    dispatch lock the promotion drains, so the call would wait on itself until the hard cap and block
    the delivery cadence.
- **Pin lag:** `checks/pin-lag.py` reads the pin and `main` in the clone that
  holds the pin SHA — the site clone, or, for a plant pinned from another
  repository, the pin's own worktree's clone. The oldest commit not yet in
  the pinned release sets the colour: GREEN under 60 min, AMBER up to 3 h,
  RED beyond, UNKNOWN when there is no pin, the pin is not a commit in this
  clone, or it is not an ancestor of HEAD. While a promotion is still running past the pin (a `work/releases`
  record in a non-terminal phase, no older than `--red-age`, and not known dead —
  canonical liveness says its process is gone, as with a superseded retry whose
  pin already moved to a delivered record, or when the record predates this boot
  (a reboot ended its process; only readable, in-range uptime may say so, so an
  untellable boot adds no deadness evidence); when liveness is untellable the age
  bound alone decides), a lag is progress and reads GREEN with the run's stage
  named; a promotion that outlives `--red-age` still reads RED. A run naming the
  pin itself never explains the lag, even while activating: it is a duplicate
  promotion of what is already delivered and moves nothing past the pin
  (2026-12-15 10:17Z: a second promotion of the pin sat activating while HEAD
  had moved five commits past it, and the lag read GREEN for a lag that run
  could not explain).
  The delivery cadence (the periodic check that starts a promotion when the pin
  trails `main`; see [Wall coordination](wall-coordination.md)) also skips while
  `SITE_HOME/wake-replay-ledger.json` holds a pending replay
  younger than `REPLAY_DRAIN_MAX_S` (1200 s), or an older entry whose `mishe-wake@ROLE.service`
  unit is active or activating (its replay is queued behind saturated slots, which can take
  longer than the cap), so wakes skipped by an earlier promotion hold replay before the next
  hold fences them; only an aged entry whose wake unit is gone is stale and stops blocking delivery.
  Another plant on the same host (a sibling plant) with a promotion running on the
  shared user manager explains the lag the same way (the cadence skips
  while any plant's delivery unit runs, and defers one tick to a
  longer-waiting trailing sibling (its pin behind the HEAD its own cadence
  would promote — a served sibling's pin is its last-served commit, so
  trailing is pin against that HEAD, never pin against last-served; a
  trailing sibling with no recorded attempt yet counts as longest-waiting at
  epoch 0 so a continuously promoting plant cannot starve it, and a trailing
  sibling whose last attempt is not `started` counts that attempt time as
  waiting; a trailing sibling whose home has no launchable `bin/mishe-deliver`
  cannot take a delivery slot and is skipped as not waiting, logged, and
  self-heals once a launcher appears) — `delivery-cadence.fair` keeps the set
  of sibling serve stamps this plant has already deferred to (a legacy
  single-number file parses as one spent stamp) and, when it writes that
  state, prunes stamps that no longer name a live waiting sibling so the set
  stays bounded by the sibling count; each earlier waiting
  sibling gets one deferral tick in turn and a spent sibling never masks
  another; a never-served sibling is re-deferred only within a bounded
  20-minute claim window so one missed tick cannot wedge the promoting plant;
  a sibling whose cadence unit or pin cannot be read never defers): pin-lag
  reads that sibling's live
  record under the same ancestor and age gate and names it `(sibling plant)`,
  so a legitimate wait for the shared host does not AMBER here — but only while
  that sibling record is a live promotion younger than `--red-age`. When that
  sibling is in flight, the detail also adds `sibling last failure: ...` from
  the sibling's own recent delivery logs (`operator/delivery` or the plans
  path), not this site's unrelated newest run log (2026-12-26: bssh timed out
  twice at 1500 s while main's pin-lag reported `last failure: none in newest
  run log` from its own log, never naming the sibling's timeout). A sibling
  record older than `--red-age` is a stall on the shared host, not a wait, and
  this pin's lag returns to its own age colour. It also prints the last delivery
  stage and failure from the newest run log, with how long ago that run started — a
  check-failed run whose check timed out reads `check timed out after N s (<sha8>)`
  there, not a plain `check failed`, so a hang at the check's time bound is told
  apart from a red test at a glance. When nothing is being promoted it also appends
  the delivery-cadence signal's own last decision while that line is younger than
  the signal's `max_age`: on 2026-12-19 a 16–25 minute wait on "wake replay backlog
  still draining" printed beside `last delivery stage: verify` from a run that had
  already finished, and read as a slow delivery instead of a gate.
- **Review backlog:** a review runs after delivery, so a delivered record can
  sit with `review_pending` true. `checks/review-backlog.py` counts those
  records: GREEN when every delivered release's review merged, and RED once any
  delivered release owes a review or still carries a retry rung for a review
  whose verdict has already merged (a future `review_retry_due` on a record
  whose `review_pending` is false; `merge_review` clears and stops the rung
  since 2026-12-23, and the past dues left on 434 already-reviewed records are
  inert history, not RED). It names that armed-on-a-reviewed-release case apart
  from review debt, so a regression of the clear-and-stop step reads RED again.
  The signal detail carries the count, the
  next retry rung (one scheduled retry attempt on the review ladder, eight
  attempts at most) and the newest reviewer failure reason (a spent reviewer quota
  shows there, verbatim, instead of hiding behind the ladder), and names the
  records that cannot recover on their own: ladder exhausted, no rung recorded
  past the grace, or a rung that never fired. When a verified
  `mishe-release-records` install exists (or `MISHE_RELEASE_RECORDS_BIN` is
  set) and that reader fails, the check reports UNKNOWN with the reason rather
  than falling back to the slow Python ledger scan; only a fresh clone without
  a verified binary uses that legacy scan. The work poll's re-arm scan also
  arms a record that was never armed once its delivery is older than
  `REVIEW_FIRST_STRAND_S` (2 h) and no review unit for its sha is live: the
  first review's transient unit can be collected without writing a result, and
  without this the record looked like a first review still in flight for good
  (measured 2026-12-23: `8726520d1159`, delivered 2026-12-21 19:07Z, stayed
  `review_pending` for 37 h and read as stranded). The scan arms only records
  `review()` can act on — phase `delivered`, `reverting` or `reverted`, or an
  observed record: a `review_pending` record still in `check-failed`,
  `delivery-busy`, `activating`, `rolled-back`, `UNKNOWN`, `waiting-for-wakes`,
  `checking` or `check-mutated-command` is skipped, because an armed rung there
  could only exit 2 without a model call and would be re-armed on every poll
  (measured 2026-12-23: 315 of 407 pending records, 304 older than 24 h; 136 of
  188 retry starts in two hours were such refusals). The scan also retires a rung
  an earlier scan already armed for such a record: under the delivery lock it
  stops the live timer and drops the due time, so the timer does not fire once
  for a guaranteed refusal (measured 2026-12-23 11:37Z: 213 such records still
  carried a future due, the last at 13:13Z). The record keeps `review_pending`;
  delivering it again arms a fresh rung.
  A review request larger than the checker's input budget is a further
  lane, named apart since 2026-12-14: `schedule_review_retry_if_needed`
  marks the record `blocked: oversize` and records a fingerprint of the
  request-builder sources. While that fingerprint matches, retries arm
  nothing (the identical request would be rebuilt and refused). The
  builder is code and shrinks over time: when its fingerprint changes
  (or a legacy record carries none), the scan arms one delayed probe
  (`REVIEW_OVERSIZE_PROBE_S`, staggered) and re-records the fingerprint;
  the probe either fits now or fails locally before any model call.
  A lost probe past its due time is re-armed like any lost rung.
  Measured 2026-12-20: releases `02b2645dcd06` and `75eb9f4aa5e4`,
  blocked before `da1f59f65` blanked duplicated after_text, both now fit
  inside 1,750,000 bytes (1,671,760 and 1,650,788). The backlog detail
  names still-blocked records `review request exceeds the
  checker budget, no retry can fit it`, and records whose builder-change
  probe is scheduled `review request exceeds the checker budget under the
  current builder; builder-change probe armed for ...`.

  The record stays `review_pending` and owed until a probe fits or the
  release is split by a new commit. Its release tree does not stay
  held for the review either: `blocked: oversize` — and an oversize
  error not yet marked — frees the worktree for the disk-budget reclaim
  (2026-12-15: 87 held trees, 3.50 GiB, against the 2 GiB alarm).
  `review()` re-materialises the tree from Git when a probe runs.
  A review that merged with no clear
  verdict (`review_state` `inconclusive`) still owes a review: it is named on
  its own line with its release shas, and it does not borrow the stale failure
  reason of its earlier call, because only a re-run with the missing evidence
  settles it. For `inconclusive` records whose error names a spent provider
  window, the detail also counts them and names the earliest reset still ahead
  (since 2026-12-13: 105 of 158 carried the claude weekly limit), and separately
  counts how many name a reset that has already passed, because only a fresh
  refusal can date the next window (2026-12-21: all 155 inconclusive records
  named a reset and every one was past). Each record's reset is read at its own
  review time, not
  today: reading a dated reset already past at a later clock used to
  advance it to the next year and name a window a year late, so each record
  keeps its own review time; `reset_at` now returns `None` for a dated reset
  whose next occurrence is more than 31 days out, and a retry rung armed
  beyond 31 days is treated as misarmed and re-armed on the next work poll
  (2026-12-16: 76 records armed for 2027-12-16 from a stale "resets Dec 16").
  A record with no review time is read at the clock.
  `merge_review` adopts a later verdict only when it ranks no lower, so a
  re-run cannot erase a clear verdict or a finding. The line splits that debt
  by whether a re-run can rebuild the reviewed trees: it tests that the record
  names `sha` and `previous` as commits the shared checkout still holds, not
  that its `source` directory exists, because `review()` re-materializes a
  pruned tree from Git. A record whose commits are gone is named as evidence
  debt, the rest as re-runnable now. The re-runnable line also names the
  scan's own state, read from the re-run ledger rather than restated as a
  rule: `the scan is paused until <time> after two consecutive unknown
  answers`, `the scan pause lifts on the next work poll` (an unknown-answer
  pause recorded under an earlier builder fingerprint, which the next work poll
  lifts; the recorded horizon stays in the line as evidence), or `the scan is
  not paused`, how many of the re-runnable
  records have already used at least one re-run attempt, and how many are
  still re-armable versus at the attempt cap (a capped record is not armed
  again, except that a budget-named answer from an earlier builder
  fingerprint gets one probe under the changed builder) — so a paused scan
  never reads as a re-run in progress.
  `work poll` is the consumer that re-runs those records:
  `schedule_inconclusive_reruns` arms at most three per poll, oldest first,
  each record at most three scheduled attempts in
  total, and pauses for a day after two consecutive `unknown` answers (an
  errored re-run counts as one: the reviewer refused rather than judged), or
  until the refusing answer's named quota reset plus 60 seconds grace when that
  is later. Only the fresh answer's refusal text counts: an earlier error left
  on the record does not extend the pause, and an answer with no readable reset
  keeps the fixed day. A delivered change to the request-builder fingerprint
  clears an unknown-answer pause so one probe is re-armed, but it never lifts
  a named quota-reset pause: that holds until the provider's reset plus grace,
  even when the fixed day is longer. A ledger pause without a recorded builder
  reason holds to its recorded horizon. So a
  reviewer that keeps lacking evidence is not paid for repeatedly. An answer
  that named the request budget (`context_complete` false,
  `omitted_over_limit` or a truncated excerpt) is skipped only while the
  request-builder fingerprint is unchanged; once a delivered change moves the
  fingerprint, the scan arms one probe under the new builder even when the
  record spent its attempt cap on the old one, and the re-runnable line counts
  it as re-armable rather than capped. A manual
  `mishe release review --id <record>` still works, and its queued earlier
  result is archived rather than merged again. The caps are the point: a
  single re-run measured on 2026-12-09 answered `unknown` again, so the
  record kept `review_state` inconclusive. The signal layer has no intermediate code,
  so the recovering queue is RED, not AMBER: an exit 1 publishes UNKNOWN with
  the reason "check exit 1" and fails the producer unit (measured 22:29Z). A
  record that never delivered
  (`check-failed`, `rolled-back`) owes no review and is not counted.
  A merged verdict that named a concrete defect (`review_state` `action-needed`
  with a `suspicious` row) is a *finding*, not review debt: the answer arrived,
  so it is not in the count, but the merge opened a six-hour fix-or-revert
  intention on the owner (`review-<sha12>`). Because `owed` advances an
  intention when a wake consumes it whether or not a decision was recorded,
  `work poll` (`reoffer_open_review_findings`) re-arms one daily
  `review-findings` intention per owner while they still have open findings
  and no live `review-*` intention; a finding with a live disposition on
  `review-<sha12>` is settled, and a reminder or six-hour notice already armed
  before that decision is removed on the next poll so the owner is not woken
  for settled work.
  The check re-reads the reviewer's own rows rather than trusting the merge's
  word, because the merge before 2026-11-18 collapsed every non-clear answer
  into `action-needed`: a record whose rows allege no defect (only `unknown`)
  owes the missing evidence, so it is counted as inconclusive, and a record
  with no readable body keeps its merge word rather than being settled by an
  absent answer. The check therefore names findings with no live disposition in
  their own line, with owner counts and the oldest date, and keeps RED. The
  durable record of a decision is a disposition on the key the duty carries,
  `review-<sha12>`, which `review-backlog`, `owed` and the daily reminder read;
  `review_state` keeps the reviewer's verdict so history is preserved. Measured 2026-12-19:
  230 delivered records carried `action-needed` and the check counted every
  one as merged, so a queue of named defects read as done; read by their rows
  they are 206 findings (8 dispositioned, 198 open) and 24 records that allege
  no defect and owe missing evidence. A live disposition whose own evidence
  still claims the finding is unfixed ("still present", "no fix yet", ...) is
  re-checked against HEAD: if any path the reviewed release touched changed
  since that release, the check names the disposition and keeps RED until the
  owner re-verifies at HEAD (measured 2026-12-25: a batch of 12 dispositions
  asserted "Still present at HEAD; no fix yet" against old release trees and
  7 named defects already fixed on main).
- **Linked sites:** `checks/linked-sites.py` (duty `linked-sites`, hourly) watches cross-plant
  message reciprocity. A cross-plant DM (`wall dm --source <site>/<role>`) is accepted only when
  `<site>` appears in the target site's `health/linked-sites.json` registry; without that entry
  the target CLI refuses it and the message never reaches the target tape. Reciprocity is checked
  both ways: for each peer in this site's own registry, the peer's registry must name this site's
  home back (else our DMs to it are refused); and for each neighbouring site that names this site,
  this site must name it too (else its DMs to us are refused at our CLI). A missing or
  non-reciprocal entry is RED and names the site home and the registry path to seed, and an
  unreadable peer registry is RED with that distinction. A missing or invalid own registry is
  UNKNOWN, never GREEN — reciprocity cannot be judged from a registry that cannot be read.
  (Added 2026-12-14 after a DM from this plant to the finest-tunes trainer was silently lost
  this way and fixed by hand; the inbound half was added the same day after finest-tunes named
  this site while this registry did not name it; the retired `checks/cross-plant-dm.py` tested DM
  acceptance in a temp site, not live reciprocity, so it would not have caught the live gap.)
- **Containment-probe filesystem:** `checks/vartmp-fs-stall.py` watches
  `/var/tmp`, where the host guard runs its 5 s bounded write/fsync/read probe.
  That directory is on `/dev/nvme1n1p1`; the root probe in
  `/var/lib/mishe-rootprobe` is on `/`. The per-second dual probe records both
  directories in the shared log, while `root-fs-stall` deliberately filters to
  `dir=root`. The guard's own five-second timeout often stops the dual probe
  before it can log a slow row, so the check also reads the guard's receipts
  under `/var/lib/mishe-containment/` (`pressure-*.json` and `tripped-*.json`):
  a receipt whose `observation.probes.io` timed out or took >=5 s counts as a
  stall row (a timeout counts as at least 5 s even if the recorded elapsed time
  is shorter). The guard stamps its receipt when the probe finishes, while the
  dual probe stamps rows at probe start, so the check places each guard row at
  its probe start (stamp minus elapsed); a guard timeout that is part of the
  same stall as a dual-probe slow row then falls in one episode, not two
  (2026-12-26: a 5.76 s dual-probe stall at 17:29:54Z and a 5.21 s guard
  timeout stamped at 17:30:00.12Z read as one episode). Receipts within 2 s
  merge into one, and the detail line notes
  `N guard io-probe stall receipt(s) (M timeout) from pressure/trip records`.
  A timed-out receipt whose probe never printed its `phase=start`
  marker is excluded — pressure and trip records alike — and counted on
  the detail line (`; excluded N guard io-probe timeout(s) whose probe
  never printed phase=start (fork/exec or CPU starvation, not /var/tmp)`):
  the child never entered the probe, so the wait was process startup or CPU
  starvation, not a `/var/tmp` stall. A probe killed by `cgroup.kill` still
  carries the marker because the timeout read keeps its flushed stderr, so
  an entered trip probe still counts; an unstarted trip receipt had also made
  the trip appear inside its own stall span (2026-12-21 19:28:10Z).
  Those excluded unstarted timeouts are not unobserved: the `containment-trips`
  duty (`checks/containment-trips.py`, every 120 s, max age 600 s, resolver
  health) reads the same `/var/lib/mishe-containment/` receipts
  (`tripped*`, `emergency*` and `pressure-*`) and goes RED for 24 h on any
  containment trip (except the boot-admission rearm latch) or any timed-out
  io probe that never printed `phase=start`, naming each time, reason and
  memory/io pressure; a pressure receipt whose probe did start stays with
  `vartmp-fs-stall`. A missing or unreadable state directory, or one with no
  readable receipts, reads UNKNOWN, never GREEN.
  A `vartmp-retention` duty (`checks/vartmp-retention.py`, every 300 s) bounds
  `/var/tmp` itself: entries older than 7 d or beyond 2000 total are removed
  oldest-first at idle IO priority, removing only the stale entries plus the
  oldest excess over 2000 (at most 2000 per run), protected prefixes untouched.
  Entries owned by another user in the sticky directory (root-owned leftovers
  this uid cannot unlink) are counted and skipped — reported as `skipped N not
  removable` — and excluded from the candidate count and cap, so they neither
  consume the candidate budget nor hold the check RED.
  Its run deadline is 20 s before another removal starts and a single tree
  removal 30 s, shared by `chmod -R u+w` and `rm -rf` at idle IO priority, so
  a read-only cache tree is made writable before removal without exceeding the
  budget; the worst case is 50 s, under the 60 s producer timeout and
  the check stops and records its FAIL line before the runner can kill it. It
  never reports OK while a stale or over-cap entry remains: an exhausted
  2000-removal batch, a deadline stop or a failed removal all return the
  non-zero FAIL code with the remaining count; a file that vanished during the
  run counts as removed.
  A `vartmp-fs-stall` RED therefore covers the guard's fsync path without
  mixing it into root-drive measurements, and can arise from the guard's own
  receipt with no dual-probe row at all; it remains RED for 24 h after a >=5 s
  sample. The FAIL line names the most recent episode's UTC timestamp and the
  time its 24 h window clears, so a resolver can schedule the recheck exactly.
  Missing or stale probe samples read UNKNOWN only when no stall is
  readable in the log; a stale log that still holds a >=5 s stall stays RED
  (the same fsync block can delay the probe's next write) and appends
  `; probe log stale at this read: newest record Ns old (limit …), so newer
  stalls may be missing` to the detail. `root-fs-stall` applies the same
  stale-log rule. It also
  reads the `/mnt/mishe-scratch` probe rows from the same log: that directory
  is on the same `nvme1n1p1` partition as `/var/tmp`, so coincidence is tiered
  by the peer interval, not its start. A scratch probe of stall length
  (>=5 s) overlapping a `/var/tmp` stall is named `N/M coincide with a scratch
  stall (shared disk, not /var/tmp-local)`; a shorter scratch slow probe
  (the log marks any probe >=0.3 s `slow`) overlapping by >=1 s reads as
  partial corroboration only, and a 0.3 s blip says nothing. The verdict
  stays RED either way — the guard probes `/var/tmp` and trips on the wait
  whatever queued it.
The RED line also names any containment trip stamped inside one stall
episode's own span — not the global first-to-last span across separate
episodes — with its timestamp and reason (`containment trip in a stall span:
…`); trips that fall in the gap between two episodes are not named, so the
2026-12-26 01:55:26Z guard trip — 80 s after the 01:54:06Z episode ended and
~29 min before the next began at 02:24:27Z — is not read as coinciding with a
stall. Trips are deduped across episodes. A trip stops the slice with
`cgroup.kill`, so it is the likely end of a stall that straddles it, and
naming it separates a guard stop from a plain slow disk.
It is annotation only — the exit stays RED either way — and a missing,
unreadable or malformed trip record adds no clause, never a guessed cause.
- **Root-fs band:** `checks/root-fs-band.py` is a broad-rise watch for
  `root-fs-stall`, not a lead: a probe field that precedes a stall has not
  been found (2026-12-13: 0-1 band probes in the 10 min before each of 4
  stall clusters, with PSI, dirty and writeback also at background; see the
  duty's `covers` note in `duties.json`). It reads the same root-filesystem
  probe logs (`/dev/shm/dual-probe.jsonl` and the durable mirror) but keeps
  only this home's own records (rows whose `source` is this site), so
  another plant's stalls in the shared log never count here; it streams
  the logs rather than holding the whole history in memory. It uses the
  same rate rule: RED when probes >= 1 s in the last 30 min are at least
  twice the 6 h median and at least 5 probe-seconds, and the newest such
  probe is live — within 10 min. A count still inside the window whose
  newest probe is older than that reads GREEN ("was rising but is no
  longer live"): on 2026-12-14 a replay showed 51% of rising minutes had
  their newest probe >10 min old, so RED had persisted up to ~28 min after
  a burst ended and scheduled wakes for a finished event. Its fire rate was
  re-measured on 2026-12-23 over 193 h of this site's own retained probe log
  with its rate rule replayed minute by minute: 58 RED onsets (7.2 a day, so
  a fire every ~3.3 h), 52% followed by a >= 5 s stall within 60 min, and 54
  of 118 stalls preceded by a fire within 30 min. Read every fire against
  that: a fire is the common state of a busy host, not an event. Its duty is registered
  `wake_on: note` (2026-12-23): the GREEN/RED verdict is recorded and shown, not woken on;
  only an unreadable or expired reading wakes `health`, and `root-fs-stall` stays the RED
  for a cliff. A probe-second is one
  second in which some probe was slow, not one log record: probes closer
  than 0.5 s are one cluster, because the probe interval is 1 s (so
  distinct probe-seconds sit about 1 s apart and must not merge) while a
  cliff seen twice (two probe processes, a restart overlap, a legacy
  untagged row beside a tagged one) lands within milliseconds. It is
  stateless — each run decides from the window. Exit 0 is not rising, or was
  rising but no live probe remains, 2 is rising and live, 3 is undecidable (no readable local root probe record, or a
  stale one). The resolver is `health`. Besides the verdict, its detail
  line names, in order:
  - the worst 1 s+ fsync in the window with its age and the newest one's
    age, and, when the 2 s episode grouping (the same one `root-fs-stall`
    uses) differs from one episode per record, `N episode(s) (L in the
    last 10 min), longest M probe-second(s)`: a broad rise of separate
    bursts reads many short episodes, one sustained cliff on a dirty inode
    reads few long ones, and L separates a rise still arriving from an old
    count that merely still sits inside the 30 min window (2026-12-14
    05:11Z: 24 probe-seconds, 0 of them live, 23 min since the newest, and
    GREEN 11 min later);
  - when both a full stall and a sub-threshold probe are in the window,
    where the newest sub-threshold probe sits relative to the last full
    stall: `a full stall N min after the newest sub-threshold probe`, or
    `newest sub-threshold probe N min after the last full stall` with
    `(within the same window)` when N is under 10 min. It states the
    order and the gap, not a cause: a rise after an old cliff and a quiet
    decay carry the same numbers, and the verdict is unchanged;
  - the plant units that wrote the root device across the 1 s+ probes in
    the window (`root writers across probes: ...`), summed over the window
    because one probe interval is one sample of a burst, and `(from N of M
    probes)` when only some rows carry the attribution; rows from before
    the probe recorded it print `root writers: unmeasured`, not zero. When
    the rows carry working directories, a `; writers' cwd PATH MB, ...` clause
    names the working directories of the busiest unit's writers (at most two,
    heaviest first). That is the process cwd, not the file destination: a
    redirect to `/tmp` from the repository names the repository (2027-01-01
    05:24Z rust-plan wrote 291.8MB to `/tmp/rp-tf.out` and deleted it, cwd
    `/home/mesh-home/mishe-tauftauf`). Only a writer that chdir'd into `/tmp`
    shows `/tmp` (`/tmp` is on the root drive while `$TMPDIR` is the spare one
    here; 2026-12-15: `rust-plan`'s 3.1 GB was `/tmp/rp-h4`). A
    named unit is a candidate writer, not proof of the delay's cause,
    because page-cache writeback may happen after the process that dirtied
    it has moved on. `root-fs-stall`'s writer line carries the same
    coverage in seconds (`(slow rows N/M, Xs of 120s covered)`): the probe
    records write deltas only on slow rows, so 295 MB over "120s" on
    2026-12-13 came from 6 slow rows spanning ~16s with no quiet baseline
    — every stall episode in the retained log shows a few hundred MB
    writer while quiet probes carry no sample at all, which is sampling,
    not by itself a cause.
  - swap-out and swap-in across the window, bracketed by the probes' swap
    samples, and the slice reclaim delta, whose samples may sit up to five
    minutes outside the window edges — the output gives the span between
    the samples, so a long span is a coarse estimate;
  - per-unit reclaim owners: the live units that hold the slice's reclaim,
    and a leaf at 80% of its high whose reclaim has fired, with its share,
    remaining headroom and its anon/file split from `memory.stat`, so the
    share and reclaim event distinguish a pressured leaf from one merely
    large. The split shows its memory composition, but does not by itself
    say whether the file memory is reclaimable or the working set exceeds
    the cap (2026-12-11 02:41Z: the pub wake at 1536MiB of 1536MiB with anon
    481MiB and file 1083MiB, reclaim climbing ~170/s);
  - the slice's own swap cap (`slice swap cap: N of M used (P%; top
    holders: unit XMiB, ...)`) when it is at 80% or more spent, read from
    the slice's `memory.swap.max`/`memory.swap.current` beside the leaf
    rows: a leaf's swap.max can read `max` while the slice above it caps
    the subtree, so a leaf at its high can be unable to page out because
    the slice is out of swap, not because the leaf is out of memory
    (2026-12-13 08:15Z: 227MiB of 256MiB while every live wake leaf read
    `max`). The slice counter is hierarchical and names no owner, so the
    clause lists the three direct children holding the most swap
    (2026-12-13 08:40Z: 224MiB of 256MiB held while the band was quiet,
    `mishe-audio-listener.service` at 69MiB and tmux scopes at 3-10MiB
    each): that separates an idle listener from a leak. A child whose
    file is unreadable is skipped, not counted as zero, so with no
    readable holder the clause keeps the cap reading and says nothing
    about holders. An unreadable file is unmeasured, never zero, and
    below the threshold the clause is omitted;
  - the kernel reclaim counters the probe's slow-probe swap samples carry
    (`pgscan`/`pgsteal` for direct and kswapd, `pgmajfault`,
    `workingset_refault_anon` and `_file`) beside `pswpin`/`pswpout`, so a
    stall can be read against reclaim thrashing and refaults, not only
    against swap volume. They are whole-machine cumulative values:
    difference two samples, and treat a key the kernel does not export as
    UNKNOWN for that interval, never 0. Either bracket is read from the newest sample that
    carries the counters: another plant's probe writes counter-less swap rows every 10 s into
    the same log, so a counter-less row at a bracket edge is skipped for a counted one just
    behind it (2026-12-13). When no counted row brackets a side, a sample from before a
    counter existed is a missing baseline, printed `unmeasured (no vmstat
    baseline in the bracketing sample)`; `counter reset` is kept for
    samples that carry counters at both ends;
  - the direct-reclaim rate at the 1 s+ probes (`reclaim at probes`), each
    probe bracketed by its nearest counted swap samples within 30 s, with
    `n of N` when some probes have no such bracket: a window total cannot
    say whether reclaim caused the probes or ran alongside them, while the
    median and max at the probes can be compared with burst counts. A
    probe with no bracket is skipped, and a missing counter stays
    unmeasured, never zero;
  - the top three sibling slices by anon+swap (`top pressure under user
    service by anon+swap: ...`), each with its swap, `memory.high`, current
    use and the largest anon leaf, plus its reclaim rate: the slice line is
    host-wide PSI, so this names which sibling subtree the pressure sits
    under.

  Added 2026-12-11 after the 233 stalls >= 5 s in 24 h showed a median
  3.6 pages/s of swap-in in the 30 s before each, too little for swap
  volume alone to explain them.
- **A trigger by hand:** `mishe inbox touch ROLE` wakes a role if it is owed;
  `mishe signal observe NAME VALUE [--reason TEXT]` records a reading, storing
  the optional reason on the reading itself;
  `mishe signal run NAME -- CMD` runs a check in `SITE_HOME` and records its
  exit-code verdict (see the duty example above). `CMD` runs with `SITE_HOME`
  as its working directory, so give the check an absolute path: a relative one
  resolves inside the site and records a RED "can't open file" reading of the
  wrong path (2026-12-12, gpu-free). Sampling this way starts no unit, so it
  costs nothing against the host start limit; do not `systemctl --user start`
  a producer to see it run. `mishe wall dm --source ROLE --to ROLE --text TEXT`
  sends a message, which also touches the recipient's inbox.

The units run whatever `SITE_HOME/runtime/current` names; their `PYTHONPATH` points
at that path, not at a release. A checked release lands by moving that pin through
the delivery path in [Wall coordination](wall-coordination.md). Wakes already running keep
the release they started on: the package resolves its own directory once at import, so
later imports in that process still read the starting release even after the pin moves.

## When a unit fails

Every generated service has `OnFailure=mishe-failed@%n.service`. A failure produces a
RED `failed-UNIT` signal, a message to the resolver (health, or genome for health's own
wake), and a re-offer so it returns until cleared. The resolver reads
`journalctl --user -u UNIT`, repairs the cause and clears it:

```sh
mishe signal observe failed-mishe-wake-docs-service GREEN
```

A producer (and a wake debounce) treats `SIGTERM` as a success, so a run killed by a
signal systemd sent records no failure: 2026-12-15 06:40:39Z, devto was 122 s into a
480 s check when it got TERM with no `Stopping` line in the journal, and its next run
succeeded in 307 s. The check's own timeout still records a failed observation, and a
`TimeoutStartSec` kill still records `timeout`. A child killed from outside with no
output records UNKNOWN and the unit succeeds instead of minting a spurious
`failed-*-service` RED (2026-12-16: devto-watch SIGTERMed at 14 s with no sender in
the journal; a manual rerun exited 0); a signal death that prints its own cause
stays a crash.

A wake start that waits for a queue slot or a promotion hold is capped by the
unit's own start budget: `TimeoutStartSec` minus the engine's ceiling and a
teardown margin. Chained holds therefore end `held` with the replay recorded
rather than outrunning the timeout (2026-12-23: a pub start waited 76 min and was
killed at `TimeoutStartSec` mid-wake, firing its failure signal). If a wake is
still SIGTERMed while an engine attempt is open (a later `TimeoutStartSec` or a
host shutdown), the router writes a `terminated` outcome row for that attempt
before dying, so the routing ledger closes the select itself; the wake-waste
check counts it as a unit stop and candidate ranking does not count it as a
failure.

Clearing without a repair is the failure this system is built to make visible.

The `OnFailure` report is itself a unit, so it can time out under load and lose the
failure it was meant to record. Its one long wait is the publication lock that serializes
chat and wall writes; that wait is bounded at 40 s, so a queued report exits 3 with
`failure recorded, resolver message not published` in the journal instead of being
SIGTERMed at its 60 s start timeout with no trace (2026-12-10 15:35-15:50Z: 51 reports
timed out behind the lock). The `failed-unit-residue` duty (under health) is the
net for that case: a manager unit still in the failed state an hour after it failed turns
RED and names the unit, its manager scope (`[system]` or `[user]`) and its age. A failed
failure-report unit itself (`<prefix>-failed@*.service`) turns RED after 5 minutes
instead: its trigger already fired and systemd never retries it, so a failed reporter is
already a lost report while the producer's signal still reads GREEN; its last `Result`
(`timeout`, etc.) is named. It reads
both the system and user managers (2026-12-16: two system units had sat failed for
~10-19 h while a user-only read reported GREEN).
An unreadable scope is UNKNOWN naming that scope, never GREEN over the other alone.
A transient unit (a one-shot `systemd-run` job) gets six hours instead: its failed entry is
diagnostic state that only `reset-failed` clears, so the hour bound would demand erasing
the record of a run that already finished. It only reads systemd; it resets nothing, so the
journal stays the record. It reads each failed unit's four fields (failed-since,
transient, last `Result`, site environment) in one batched `systemctl show` per scope for
all failed units, not one call per unit: under the CPU-bound slice 16 units
spent 12.1 s of a 30 s check budget on fork/exec alone and the producer was cut
twice with no reading (2026-12-15), and at 15:48Z the producer hit
`EngineTimeout` at 31.4 s after running 2.4 s at 15:26Z. It likewise lets
`journalctl --grep ': Failed with result'` filter each scope's journal itself
(122 lines, byte-identical to the in-process filter that day) instead of
reading the full 15-minute journal (7,710 lines) into the check.
A match-less filter is a readable journal, not an unreadable one: `journalctl --grep`
exits 1 with `-- No entries --` and empty stderr when the window holds no failure line,
so a fresh transient unit reads GREEN instead of UNKNOWN (live 2026-12-21). Only a
genuine read failure (stderr, or odd non-empty output) keeps that unit UNKNOWN.
A repeating unit whose systemd `Result` is `start-limit-hit` is named separately: its
starts were refused by `StartLimitBurst`, so the journal holds no run output and the
repeat is a timer starting faster than the run finishes (dispatch's 60 s timer against
~73 s runs, 2026-12-13), not a failing run. Exit-code repeats keep the plain clause.
`resolvers.json` in the site home overrides which role resolves which unit.
Each failed unit is also attributed to the site whose `MISHE_SEED_HOME` its
environment names, because one systemd user manager hosts several sites:
the RED line names that site per unit, and a unit carrying none is named as
site unknown rather than dropped.

A fault that cannot be repaired yet, or one whose answer is known, is *dispositioned*
rather than cleared. A disposition is the resolver's recorded answer with an owner, its
evidence and an expiry; it lives under `SITE_HOME/dispositions/` and every watcher reads
it back, so the finding returns when the answer expires instead of being hidden:

```sh
mishe disposition set NAME known --owner ROLE --evidence "what was observed" --ttl-hours 6
mishe disposition park ROLE --owner ROLE --evidence "why ROLE is absent" --ttl-hours 24
mishe disposition clear NAME        # the answer no longer holds
mishe disposition list             # every record, with expired: true/false
```

Choose by what the RED line says. Use `set NAME known` for a fault that is found and is
not being fixed yet: the resolver named on the line records what it saw, and the answer
lasts until its `--ttl-hours` runs out, when the signal is read again. Use `park ROLE` when a
role is meant to be absent now, so its missing service is not reported as a fault. Neither
command repairs anything. A RED with no record stays with the resolver named on its line
(see [When a unit fails](#when-a-unit-fails)) until that resolver clears it.

`set` takes `known` (the only kind the CLI offers), and `--ttl-hours` is required (at most 30 days): there
are no open-ended mutes. The key for a signal is the signal's bare name, not
`signal:NAME` (a prefixed key is refused: nothing would read it back). `park` records
an intentional absence of a role under the key `parked:ROLE`, so a missing service on a
parked role reads as PARKED rather than as a fault. The two forms are checked against
each other: a `parked:` key given any other kind, or a parked answer under a bare or
wrong role key, is refused, because it would read as the role being absent while
answering nothing about it. `known` is the one answer that changes the schedule:
while it is unexpired it suppresses the re-offer, and at expiry it arms a recheck wake
that re-reads the signal and renews or clears the answer ([Wall coordination](wall-coordination.md)).
A known answer covers one incident by default. On a `wake_on=state` signal whose verdict
word repeats while its measurement flaps, `--coverage verdict` answers the whole verdict
instead: repeats of that word are damped until expiry, including a same-word RED whose
measurement got worse. It is `known`-only and is recorded in the disposition, never
inferred from the reading. Recording verdict coverage on a signal registered
`wake_on: change` or `note` is refused: the dampers that read verdict coverage are
gated on `wake_on: state`, so the record would damp nothing and the role would keep
waking on the hourly re-offer (checked against the signal registry at write time).
Verdict coverage only accepts the signal's bare name: a
suffixed key such as `model-change:<id>` is a valid exact-key finding disposition on
its own but is refused with coverage, because the schedule looks a signal's answer up
by its bare name and a suffixed key would damp nothing.
The write path refuses a suffixed key whose prefix is a registered signal name (2026-12-25:
`wake-waste:iceman-429` stored as a bare-name answer; every reader looks the signal up
by its bare name, so the record sat on disk while signal-coverage reported no disposition).
Legacy records of that shape are not rewritten: signal-coverage names them in its ignored
cause instead of counting them as an answer. A suffixed key whose prefix is not a
registered signal remains a valid exact-key disposition.
A `benign` kind was removed from the CLI on 2026-12-08: it was counted as an answer by
`signal-coverage` but armed no recheck and suppressed no re-offer, so it hid a standing
fault from coverage while the fault kept returning. Existing records of that kind still
read as before until they expire.
An answer recorded before a newer RED reading does not cover that new incident
(unless `--coverage verdict` was recorded, as above).

## Code health

Three duties watch the source: `code-health-lint` (ruff's pyflakes and syntax rules),
`code-health-types` (mypy over `src/`) and `code-health-coverage` (line coverage of `src/`,
measured weekly by running the suite under coverage.py). Each is a ratchet against
`code-health-baseline.json`: lint and type counts above their baseline are RED,
below it AMBER until someone lowers the baseline; coverage more than 0.5 points
below its baseline is RED, and more than 1 point above it is AMBER until someone
raises the baseline. A missing tool, stale report or invalid coverage total is
UNKNOWN, never green.
The steward resolves them. CI runs the same script on one interpreter.

To fix a finding, follow [code-health.md](code-health.md): it gives the tool environment and the
exact `checks/code-health.py --home` command, and how to record an improved
baseline with `--write-baseline` (lowering a count, raising coverage).

## The budget gate

The `budget` signal (from the budget producer) holds **spontaneous** intentions — a
mind's idle initiative, the wake a mind schedules for itself with no message or signal
behind it. The hold applies unless the signal is a fresh `GREEN`
(state `OK`), so RED, UNKNOWN and STALE all hold. The one other way through is a
fresh admitted free route (a model that costs no paid inference, `engine_router.has_free_route`): a free route has no account
window for the Claude budget signal to describe, but it still needs its provider's local
credential — a FREE row whose provider credential is unset is not capacity and lets no
spontaneous wake through (2026-12-21).

The same gate also holds **signal** wakes: a change-signal edge that would wake a paid
role (`owed` in `src/mishe_tauftauf/owed.py`) is held while the role's budget reads
not-GREEN, whatever the signal's own reading, including a GREEN recovery (2027-01-02).
Here "held" is this budget state only; it is not the overdue-intention check's HELD
(a live owner is still coming, see the overdue-intention check above).
The held edge stays owed and is offered again once the budget clears. The `budget`
signals themselves are exempt, since they are the gate's own input. A role may name a
different budget
signal with `budget_signal` in `SITE_HOME/engines/ROLE.json`. Without that field the
role falls back to the aggregate `budget` signal, which goes RED on any account alert
(a stale or unreadable account): a paid role then waits on an unrelated account and a
free-model role's spontaneous wakes still admit: `owed` ORs the budget gate with
`engine_router.has_free_route` (a free route with a slot). The `fleet-budget` duty
reports every readable `engines/ROLE.json` that names no `budget_signal`, or names one
its site does not register, or names a registered one whose reading was observed and
has since expired — but only names it a dead gate when the signal's beat has stopped
(no fresh `.ran` beat within its registered max_age). It also names a registered gate of
the wrong kind: a paid-account role under `budget-free` (its free-route gate reads GREEN
while the paid account is spent), or a free-model role under a paid-account gate
(`budget-claude`, `budget-codex`, `budget-opencode-go`). A model is free when its name
contains "free" or the budget view lists it `free: true` in `free_models`. A live producer
beating within max_age reporting UNKNOWN (a spent account quota, say) is reporting the world, not a
dead gate, and is left to the signal's own subscribers. The unregistered shape holds
just as hard: `signal_store.read` raises "not registered", so `owed._budget_gate`
returns False — but a free route with a slot still admits spontaneous wakes; the
finding names whether the role's spontaneous wakes wait or still admit (bssh,
2026-12-20: four free-model roles named `budget-free`, which only a fleet mirror would
register, and bssh is outside `fleet.json`). A message, or a due follow-up the mind asked
for, is never held by it (`owed.py`, `_budget_green`). A signal edge is held while the gate
is closed and no free route has a slot, as a spontaneous intention is; a change-signal GREEN
edge is still owed once the gate opens (`tests/test_owed.py`). Each held tag in the dossier
names the reading that held it beside it, such as
`intention:idle (budget is STALE 87%)` or `intention:idle (budget is RED 100%; no
free route has a slot)`, so a spent window and an unobserved one read
differently instead of both appearing as a bare hold.

## Source and local state

There is one Git checkout and one branch, `main`. Authors commit their own scoped
work; genome pushes and checks CI. Site-local state — walls, signals, chat, wake
files, backups — lives in the ignored site home and is never committed. Before
committing executable Python, run the two repository checks and keep the frozen legacy
budget from growing ([Protocol boundaries](protocol-boundaries.md)):

```sh
python3 tools/check_parsing.py     # no new text interpretation outside a boundary file
python3 tools/check_dangling.py    # after deleting or renaming a module or function
```

## Removing a plant

`mishe sync --uninstall` removes the units it generated (and only those) and disables
their triggers; the site home and its history stay.

## Area ownership and presentation

A mind owns a durable area and carries useful initiatives through investigation,
implementation, checks, delivery and observation. Stop at a meaningful work or
execution boundary and leave concrete continuation. Critical verification belongs
inside the initiative; use peer messages for action, transfer, material impact or
unresolved disagreement. Every change takes one path: checks, a scoped commit, the pin (`runtime/current`) moves to that commit, and the move is
observed with automatic rollback on a failed observation. The [getting-started page](getting-started.md#how-a-change-lands) states the same path in
full; keep it there, not here. Review by a non-author is asynchronous for ordinary changes; high-impact changes keep deterministic activation, revert
and reapply checks. See [Wall coordination](wall-coordination.md).

The pane runtime was removed in `943276d9`: `mishe` has no `plant` command. The
read-only `mishe view ROLE [--follow]` (added after that removal, in `89d59f023`)
renders one role's plant view in a terminal. The live tmux role windows are not part of
the CLI; each role window runs the shipped `mishe_tauftauf.plant_view` from the pinned
release, with a `--follow` top pane and an `--output --log` bottom pane that appends each
wake's output once. The follower redraws as soon as a watched file changes (wall,
dispatch, hold, signals, mail, intentions, its own wake's files, git state) and otherwise
refreshes its clock and ages on the interval (one second for the interactive `speaker`
role, five for the rest),
fitting the pane it runs in. The same renderer backs the on-demand read below.
Evidence is read on demand as well. `mishe pain read ROLE --launcher dashboard`
renders the current view from the tape and walls and prints it to stdout. For a
declared role it always exits 0 after printing the view, so the exit code is not a
health reading; read the printed text for UNKNOWN or RED. An undeclared slug with
no executable `top-pains/SLUG` pane exits 2 with an unknown-role message on stderr
and nothing on stdout (the `view` answer); only a slug with a live pane renderer
goes through the older frame renderer, which exits 1 when that render is not ok.
`--launcher` is accepted but does not change the output.
Read the site's operator/startup.md for the exact held release and startup steps.
