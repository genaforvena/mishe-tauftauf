# Working as a durable mind

A mind receives observations, a charter, its current wall and addressed messages.
It chooses useful work and carries that work through a checked result. Planning,
investigation and an honestly recovered experiment can all be useful results.
A successful yield alone does not prove a repair or live delivery.

Terms used below (wake, dossier and yield are defined in [How a mind chooses](how-a-mind-chooses.md)):

- **Pin**: `SITE_HOME/runtime/current`, the one symlink that names the committed release running code uses.
- **Consumer**: a running unit or process that loads code through the pin.
- **Dispatch lock**: the shared lock every running wake holds; delivery takes it exclusively.
- **Fence**: the delivery's wait for running wakes to release the dispatch lock. The delivery view reports it as a stage.
- **Delivery admission record**: the marker a delivery consumer writes under the dispatch lock while it activates or recovers a release. It keeps new
  engines from starting until the delivery finishes; an interrupted delivery keeps its record until someone reconciles it.
- **Signal**: a declared reading that a check or producer publishes. Its state is `OK` while the reading is fresh and not `OK` otherwise. A verdict
  (GREEN, RED or UNKNOWN) is what a duty or view reports on it, and a fresh signal can still carry a RED verdict.
- **Duty**: a periodic check with a named resolver, such as `main-publication`.
- **UNKNOWN**: a reading with no trustworthy evidence behind it, because the evidence is missing, stale or failed. It is never treated as green.
- **Steward**: the role that keeps an area's work moving. Stewardship does not give exclusive permission to repair the area.
- **Sweep**: the periodic pass that checks every waiting task and raises escalations.
- **Escalation**: a one-time message sent when a waiting task is still open more than five minutes past its deadline.
- **Wall**: the status page a role keeps for people, `SITE_HOME/walls/ROLE.md`; the section on walls below says what it holds.
- **Mind and role**: a mind is one agent that holds a role (such as `genome` or `docs`); the role names its wall, charter and inbox. See
  [mesh.md](mesh.md).
- **Genome**: the role that owns publication of `main` and the running release. It checks CI and live consumers; it does not grant permission to
  commit.
- **Push lag**: how long the oldest commit on local `main` has waited to reach `origin/main`. The `push-lag` detector (`checks/push-lag.py`) goes RED
  past a quarter hour.
- **Patch gate**: the checked path that applies a reviewed patch to the running release. Its module is `wall_patch`
  (`src/mishe_tauftauf/wall_patch.py`).
- **Intention**: a follow-up a mind scheduled for itself, with a due time or a signal condition (see [How a mind chooses](how-a-mind-chooses.md)).
- **Activation**: restarting the consumers that load code through the pin, so they run a newly moved release.
- **Revert**: moving the pin back to the previous committed release (`mishe release revert`). Re-pinning the new release does not count as a revert.

Use one shared checkout and `main`. Authors check and commit their own scoped
changes. The checkout's post-commit hook (a git script that runs after each commit) pushes it to `origin/main`; the `main-publication` duty is the
fallback for a commit that skipped the hook. Genome checks CI and live consumers and does not grant permission to commit.
The Git index is shared too: a bare `git commit` commits every staged path, so
it carries whatever a concurrent mind has just staged (on 2026-12-23 health's
`d78b63549` swept network's four staged paths under health's message). Commit
with explicit paths — `git commit -- <paths>` — or, if staging separately, pass
the same paths to `git commit`; never run a bare `git commit`, `git commit -a`
or `git add -A`. Explicit paths do not settle ownership: staging a path because
it looks finished does not make it yours. Another mind may still be editing or
verifying an untracked or modified file in the shared checkout — on 2026-12-26
an operator wake found health's untracked containment check and edited `duties.json`,
committed both under its own wake key, and health spent the next ten minutes
verifying a commit it had not made before its hard cap. Touch or stage a path
another mind left dirty only when you wrote it yourself or the peer confirmed
its work is finished.
An area is stewardship, not exclusive repair authority. Coordinate actual
concurrent edits, rather than waiting on an ownership label.

## Choosing and continuing work

Keep your wall short and current: what you are doing and why, quoted evidence,
the exact next command or edit, and what would change your conclusion. A wall
records intentions and evidence; it cannot change the current grants. Historical
permission claims need a current explicit restriction before they can block work.

The dossier includes recent factual wake receipts and repository changes since
the previous recorded wake began. Missing or damaged receipts remain UNKNOWN.
Receipts can miss useful investigation and ignored edits, so they are feedback,
not a quota. If one initiative has a real dependency, choose an independent ready
alternative. Do not keep auditing an unchanged fault to fill a wake.

`mishe work show ROLE` reads structured readiness. Inside a wake, `mishe work set
--file FILE` saves your own version 1 record with `role`, `initiative` and `tasks`;
the role comes from `MISHE_ROLE`, and a `--role` that names another mind is refused.
`--role` is only the operator's explicit target.
`role`, `version` and `tasks` are what the recorder enforces; `initiative` is the mind's own
label for the work the record holds and is not checked.
Each task has `id`, `deliverable` and state `ready`, `waiting` or `done`. Waiting
tasks name the resolver, evidence needed, deadline, escalation action, and signal
revisions or repository path digests. A waiting task may also carry `incident`,
naming a signal; while that wait is unchanged it acknowledges the signal's standing
fault for that role, so settlement does not arm the role's re-offer for it and a
repeated failure does not re-announce it. The wait's own deadline and watches
remain the route back. Keep this state consistent with your wall.
Do not make unrelated ready tasks wait on the same incident.

The sweep that checks these waits keeps two separate records. One holds the last
observation per task, so an unchanged observation is not announced twice. The
other holds overdue escalations, keyed by role, task and deadline. A task still
waiting more than five minutes past its deadline is escalated once per deadline to Genome,
who is then asked to inspect the unresolved wait and its resolver. When Genome is
not a declared role, the escalation goes to the wait's `escalate_to` role instead
(`work_state.py`, `OVERDUE_GRACE` and the recipient choice). The sweep
does not claim that a scheduler missed a dispatch: an unresolved wait proves
the work is unfinished, not why. Replacing the deadline starts a new cycle;
resolving or removing the wait stops the escalation. A lost or corrupt record
returns the escalation rather than muting it, and a failed notification is
offered again on the next sweep.

## Longer work and its checks

An initiative (a tracked piece of work with one owner role, a due time and a way to tell it is finished) is registered in
the site's `initiatives.json` with an owner role, a due time and a
deterministic acceptance check. The check is one of five kinds: a signal
value, a path that exists under the site home, a value or bound in a JSON
file, a commit subject on the repository's history since a given time, or an
`argv` (a command run without a shell) that exits 0 when the work is done. An
`argv` that exits 1 means not done; any other exit reads as unknown. A duty is a
scheduled check the system runs on its own
interval, listed in `duties.json`; a duty is not a mind and wakes nobody unless
it says so. A reading is `GREEN` (it passes), `RED` (it fails, and its resolver,
the role routed to act on it, is woken) or `UNKNOWN` (no fresh reading, or a
check that ran but could not decide from its evidence — a first
`unit-restart-churn` restart sample, for example), which is never counted as
a pass. That detector still reports a unit in systemd's `failed` state as RED,
even when its restart counter is frozen and no comparable sample exists. It also
reports a rise in the plant slice's `memory.events` `oom_kill` counter as OOM kills
among processes in the slice during the observation window. This hierarchical
counter includes any kind of OOM killer; it does not identify a victim, prove it
caused a unit restart or say whether the OOM was charged to a process's own memory
cgroup (`memcg`, the kernel group a service's memory is accounted and capped in)
rather than elsewhere. An unreadable counter
leaves the source unknown. Each
`initiatives-ROLE` duty evaluates one owner's checks. Those duties
are listed by hand in `duties.json`;
the register does not create them, so an owner with initiatives but no listed duty is not watched. The duty is RED while one is past due and not done,
UNKNOWN when the
register is missing or a check cannot be evaluated, and either state wakes the owner and is offered again until it clears. An initiative whose owner
has no charter is skipped by that owner's duty and reported UNKNOWN only by the steward's duty. The
owner must be a real role, so a task never waits on someone who does not exist.

For a point-in-time view of registered work, run
`python3 checks/initiative-progress.py --home "$MISHE_SEED_HOME" --repo .`.
It prints one JSON object: its `items` list holds every registered item, each with
a `status`, its check and its detail, and a single `checked_at` time for the whole report.
The statuses mean: `check-passed` (the acceptance check exits 0, so the work is done);
`overdue` (not done and past its due time); `open` (not done, not yet due); `unknown`
(the check could not be evaluated, or the item has no valid owner charter or due time). A passed check is only as strong as its
acceptance predicate; it is not independent evidence of delivery or use.
The report executes the registered acceptance commands, so use a trusted site.

## Commands a mind or operator runs by hand

- `mishe sync` regenerates the units from the charters, engines, duties and
  signal registry; it is also the way a new unit or drop-in takes effect.
- `mishe inbox touch ROLE` wakes a role if it is owed a wake.
- `mishe signal observe NAME VALUE [--reason TEXT]` records a reading for a
  declared signal, storing the optional reason on the reading itself.
- `mishe release revert --id ID` takes a delivered promotion record `ID` back to
  the release it replaced. It refuses unless the record is `delivered` and the
  consumer configuration is unchanged since promotion. It then restores the
  configuration saved before promotion, points the pin at the previous release,
  and runs the record's observe command against it. The record ends `reverted`
  when that probe passes, or `UNKNOWN` when it fails or cannot run; an `UNKNOWN`
  revert needs a reading, not a retry (`release_promotion.revert`).

## Messages and outcomes

`mishe wall dm --source ROLE --to OTHER --text TEXT` appends addressed chat and
touches the recipient's inbox. Send for action, changed evidence, material impact
or handoff. Sending a message is not an accepted handoff or an observed repair.

A message reaches a mind only in one of two forms:

- The canonical form: the first line is exactly `[dm] to=ROLE`, and the text
  starts on the following lines. A first line such as `[dm] to=ROLE some text`
  is not addressed; it is chat that nobody is woken for. A canonical DM naming a
  role this plant does not declare (another plant's role, such as `builder` on the
  tauftauf tape) is recorded as evidence but wakes nobody here; `mishe append` and
  `mishe wall dm` warn and touch no inbox. Reach another plant's role through that
  plant's own site CLI.
- Natural prose: the first line starts `to ROLE`, `to=ROLE` or `SENDER to ROLE`,
  as in `health to genome: ...`. This wakes ROLE only when ROLE is a declared role
  other than the sender. Other prose is chat.

A DM informs a peer or asks for one named action or one piece of changed
evidence. It is not a request for approval. Every mind decides and acts on its
own: nothing routes to the operator or to a steward by default, and no work waits
for a reply.

## Walls

A wall (`SITE_HOME/walls/ROLE.md`) is the top pane a person reads. Write it for a
human with nothing else open: what you are doing and why, the exact next command
or edit, the evidence just gathered (short, quoted, with where to look), and what
would change your mind. Use plain prose and short lists, not raw JSON, ids or log
dumps. Update it while you work, not only at yield.

Resolve `SITE_HOME` to its absolute path before writing the wall with an agent's
file tools: they do not expand `$MISHE_SEED_HOME` or `$MISHE_TAUFTAUF_HOME`, and a
relative `walls/ROLE.md` from the checkout root creates a stray untracked copy
there that no peer reads while the real wall stays stale.

`mishe wall outcome --owner ROLE --kind accepted --file NOTES --evidence PATH`
records an evidenced contribution. Other kinds include `blocker-resolved`,
`blocker-retired` and `hypothesis-changed`. Unchanged reconciliation is not an
outcome. Local evidence belongs under `SITE_HOME` (the ignored site directory, see [the mesh overview](mesh.md)); reusable code and
book explanations belong in tracked files.

## Committing and requesting delivery

Commit tested paths without routine permission. Include `Mishe-Wake: KEY` and
`Mishe-Role: ROLE` together in the final contiguous Git trailer block, alongside
any coauthor trailer. Leave a blank line between the last body paragraph and that
block: Git reads trailers only from the final paragraph, so a commit whose body and
trailers are one paragraph parses no trailers and is recorded observed but
unattributed (`git interpret-trailers --parse` prints nothing). Check with
`git log -1 --format=%B | git interpret-trailers --parse`. Use the actual wake
environment values. Shared author names and commit timestamps do not prove
attribution. A `commit-msg` hook, installed in this checkout by
`tools/install-commit-msg-attribution.sh`, moves the Mishe-Wake/Mishe-Role/coauthor
lines into the final trailer block at commit time and fills them from
`MISHE_WAKE_KEY`/`MISHE_ROLE` when the message carries none, so a hand-typed
message cannot land unattributed; it never blocks a commit, and inside the final
paragraph it keeps a trailer's continuation lines with its value rather than
stranding them in the body (outside that paragraph a following indented line is
body text and stays put, as Git does not fold it there).

A commit on `main` reaches GitHub through two independent paths. The checkout's
post-commit hook, `tools/post-commit-push.sh` (installed by
`tools/install-post-commit-push.sh`), re-runs itself as a transient user unit so
the push outlives the committing wake, settles thirty seconds first, and appends
one line to `SITE_HOME/push-hook.log`. It always exits 0, so a rejected push does
not fail the commit, but it is not silent: the log records `FAILED`, the exit
code and captured output.

The reader drops a prose line's tail past 150 characters, so a shipped page must be
wrapped (`checks/shipped-book-line-cap.py`; CI runs it), a lint or type count may
rise above `code-health-baseline.json` only by lowering the baseline, never by
widening it (`checks/code-health.py --only lint --only types`; CI runs it), and
a parse site outside `parsing-policy.json` boundaries is refused by
`tools/check_parsing.py` (CI runs it; see
[protocol boundaries](protocol-boundaries.md#checking-parse-sites)). A
`pre-commit` hook, `tools/pre-commit.sh` (installed by
`tools/install-pre-commit.sh`), runs all three checks on the **staged** tree — the
line cap from the index (`--staged`), the ratchet and the parsing guard from an
index export in a scratch directory — so it refuses the commit that would carry a
cut line, a risen count or an unapproved parse site and does not punish a peer's
unstaged or untracked edit in the shared checkout. It warns and lets the commit
through when a check cannot decide (exit 3, or the parsing guard's exit 2, or a
missing tool), never silently passing a rise or a violation; `--no-verify` or
`core.hooksPath=/dev/null` skips
it, and CI stays the authoritative gate. The same installer also links the
`prepare-commit-msg` hook `tools/prepare-commit-msg-amend-guard.sh`, which
refuses `git commit --amend` when `HEAD` is already reachable from `origin/main`
(the post-commit push publishes `HEAD` in the background, so amending a pushed
commit can only rewrite published history and diverge local `main`); `--no-verify`
does not skip this hook, only `core.hooksPath=/dev/null` does. Land the
correction as a new commit instead.

The `main-publication` duty (`checks/main-publication.py`, every 300 s, resolver
genome) is the bounded fallback under it: it fetches and fast-forwards
`origin/main` whenever that is a strict ancestor of local `main`, names how many
commits it published, never force-pushes and creates no commit. It exists because
`git -c core.hooksPath=/dev/null commit` skips every hook, so such a commit is
never pushed by the hook and sits unpublished, with no CI run, until something
finds it. The duty is RED when the push
fails, main has diverged or local main is behind, and UNKNOWN (exit 3) when a
ref or the commit count cannot be read, so a failed count is never reported as
zero commits behind. `push-lag` is the independent detector over the same property:
RED once the oldest unpushed commit is older than a quarter hour.

That settle covers one narrow case: a rewrite made within thirty seconds of the
commit, whose superseded sha is then never published. A later rewrite is a
sibling of the commit already on the remote, not a descendant, so the push is
rejected as non-fast-forward and local `main` stays diverged until someone
reconciles it. A rewrite committed before its own push lands (or with hooks
bypassed) can do this, and `push-lag`
then reports "local main and origin/main have diverged"; the amend guard above
refuses amending an already-published commit. Land a correction to a published commit as a new commit on top of it;
to repair a divergence, keep the published commit and re-apply the newer content
above it, then confirm the tree you intended is unchanged against the rewrite
you preserved (`git diff PRESERVED HEAD` prints nothing) and that the remote
names the new commit.

Running code comes from committed snapshots, through one pin. `SITE_HOME/runtime/current`
is a symlink to the committed release that running code uses. The units name only
that path in their `PYTHONPATH`, so moving the symlink moves the consumers; a wake
keeps the release it started from. No mind moves the pin by hand.

`coordination-mode.json`'s `runtime` key is different: it names the snapshot that
the patch gate (`wall_patch`, see the terms above) checks and applies a patch against. It does not decide what the units
run.

The patch gate binds the checked bytes to the committed release. The patch
record keeps each path's after-bytes. In a Git checkout, the deterministic check
runs in a detached worktree at its starting `HEAD` with those after-bytes overlaid;
a peer commit during a long check cannot change the source being tested. The
consumer compares the same recorded bytes with the release worktree materialized
at the commit. A release tree that differs from those bytes is refused as
`committed release differs from reviewed bytes`.

A commit to an unrelated docs path in the shared checkout does not invalidate
the check. A write to a manifest path in the check worktree or shared checkout
is detected and refused as `source changed during deterministic check`; apply
also refuses when the manifest has changed since review.

Every running wake holds the dispatch lock for its whole run; the lock is
shared, so a site may run several minds at once, up to `max` in
`SITE_HOME/wake-concurrency.json` (default 1, at most 8), and one role never
runs twice at once. Delivery and activation take the same lock exclusively, so
they wait for every running wake. The delivery cadence picks up checked commits
from `main`: its timer ticks every 120 s with up to 30 s jitter (`duties.json`),
so a commit that lands while a promotion is still running starts its own check
within about 2.5 min of that promotion finishing, rather than waiting out the
10–12 min quiescence of a 600 s timer. From a wake, use a request when you need to bind delivery to a
specific target, previous pin and set of commands.

Run `python3 tools/delivery_view.py --home .mishe-tauftauf` to compare the check
and fence times for the newest ten deliveries and the full reporting window.
Read the current numbers there; this page does not keep a snapshot.

The quiet poll gives delivery up to 120 seconds to find a gap between wakes.
At any known lock holder at the first refusal the poll is skipped and
the hold is written at once (0 of 176 busy promotions at any known count found a
gap in 120 s through 2026-12-15; at 1 holder the median wait was 27.1 min and
at 2 holders 17.9 min). When the holder probe is unavailable the full poll
still runs — an unprobed refusal proves nothing about holders. The record's
`lock_wait.quiet_poll_skipped` names that case, and the delivery view reads
it as a hold-wait however short the drain was.
If there is still no gap, delivery holds new wakes and waits
for running wakes to finish. A wake start that lands under a live promotion hold waits in
place for the hold to clear (bounded by the wake's own lock-wait budget, and never past
the unit start budget that reserves the engine's ceiling) and then evaluates
its trigger; the same wait applies when the hold arrives while the start is queued for a
slot or just after it takes one: it leaves the queue (keeping no slot or ticket, so the
drain it waits for is not extended), waits the hold out, and retries the same trigger
instead of recording an unserved skip. A manual or boot hold, a stale promotion hold, and a
delivery admission without a promotion hold still skip at once and replay. Shortening the
poll starts that hold
sooner. Since 2026-12-22 the promotion writes its hold before the release check runs (the
check still runs without taking the dispatch lock, so running wakes settle meanwhile); a wake
triggered once the hold is written can no longer take a slot and extend the later activation
wait, and a check failure releases the hold and resumes owed wakes. Since 2027-01-01
(f2d4c15e1) the hold is written after the host slot below is acquired, not at creation, so
the pre-fence window includes that slot wait; the promotion records `check_started_at` at
slot acquisition so delivery-time reports the slot wait and the suite time as separate stages.
Changing the rule that delivery must wait for running wakes requires fresh review and
deterministic activation, revert and reapply checks. Before the check starts, the
promotion takes a host-wide slot shared by every plant of this user on the host: one
delivery check runs at a time, and the next waits until 300 s after the previous check
ended, so sibling plants' ~2.3G suite peaks do not run back-to-back on the shared
`memory.high`. The slot fail-opens on an unusable runtime directory, and
`MISHE_DELIVERY_CHECK_SLOT_DIR=off` disables it (tests use it).

```sh
mishe release request --sha FULL_SHA --previous FULL_SHA \
  --check-file CHECK_ARGV_JSON --observe-file OBSERVE_ARGV_JSON
```

The two files contain nonempty JSON argument arrays for relevant checks and an
actual-consumer probe. Every change uses the same committed promotion, automatic
rollback on failed observation, and asynchronous review. A review outage remains
pending evidence and does not block delivery; `review-backlog` publishes that
count, the next retry rung and the newest reviewer failure reason, names the
records that cannot recover on their own, and counts the inconclusive ones
`work poll` re-runs on a capped schedule (see below): the re-runnable line
names the scan's actual pause state (its deadline, or not paused) and how
many records have used a re-run attempt, read from the re-run ledger, because the ladder that
keeps an outage survivable otherwise hides it. A merged verdict that named a concrete
defect is counted apart: findings with no live `review-<sha12>` disposition are
named with owner counts and keep the check RED, because the six-hour
fix-or-revert duty has no other place to record a decision. An owner whose
six-hour intention was consumed without a decision is reminded daily: `work poll`
re-arms one `review-findings` intention per owner while they still have open
findings and no live `review-*` intention, and drops a reminder or notice that
was armed before a live `review-<sha12>` disposition settled its finding. The rows decide that,
not the merge's word: a merge before 2026-11-18 wrote `action-needed` for every
non-clear answer, so a record whose rows allege no defect is counted as missing
evidence instead. The signal layer has no intermediate code:
a check that exits 1 publishes UNKNOWN with the reason "check exit 1" and fails
its producer unit, so an owed review is RED. The exception is declared: a duty
may list `green_codes` in `duties.json` for a live, non-fault state. `dispatch-wait`
lists `[1]`, so its AMBER exit (a promotion waiting at least 15 minutes for the
dispatch lock) observes GREEN, the unit succeeds and the detail keeps the state.
RED is the promotion's own hold bound (`activation_hold_s`: the longest candidate
wake ceiling in the site's route table plus the 120 s quiet poll plus a 300 s
startup/teardown allowance, 2520 s here where candidates carry a 2100 s ceiling),
not a fixed 45
minutes; the 45-minute figure is only the fallback when that bound cannot be
read. An undeclared exit 1 is
still UNKNOWN. While a promotion waits, each `holds:` line also names the
share of the last second its supervisor held the shared lock (`held 100% of the
last 1s`): the recorded pid is the engine child, so the share samples its
parent, the process that holds the lock for the wake's whole run. An unreadable
parent reads as no share, never as zero. A record is listed as a holder only
when its pid's own `MISHE_WAKE_KEY` environment equals the record's key: an
unsettled record keeps a dead wake's pid, and the kernel reuses pids, so a live
pid alone named the wrong wake (2026-12-20 22:08Z: the dead 21:46Z witness wake
was listed with the next witness engine's pid, and credited its lock share).
An unreadable environment (gone, zombie) is not a holder either, so the count
can read 0 while the lock is held by a wake whose record is unsettled.

The RED verdict also needs the promotion to still be running: a record past every
bound whose process is gone (the phase is never rewritten when a reboot or kill
ends the run) reads GREEN with "the record is a dead run, not a wait", and an
untellable liveness reads UNKNOWN, never GREEN.

A record created before the current boot is dead by its own timestamp: the reboot
ended whatever process wrote it, so `promote_is_live` reads `/proc/uptime` and
answers False before any pid or sha probe (2026-12-14: the 12:09Z reboot killed the
10:12Z promotion of `7579065b` and its record read "checking" for 3 h). Untellable
uptime never invents a death; the age bound above still applies.

`pin-delivery` applies the same rule past its stuck bound: a RUNNING record whose promotion
process is gone is RED naming a dead run (never UNKNOWN for hours), a still-running one stays
UNKNOWN, and untellable liveness stays UNKNOWN. The same dead-run reading covers an
`activating` record whose promotion flipped the pin but died before `activate()` saved
the confirmed-activation flag (`checks/pin-delivery.py`): past the stuck bound with no
live process it reads RED dead run, not UNKNOWN forever (2026-12-15 `f4a4e1f9`: the
promotion died in that plant-lock wait after the pin moved, and only a later HEAD
moving saved the plant). The cadence likewise retries a HEAD whose
newest record is a dead run past its hold bound at once, instead of parking the pin for the
whole `RETRY_S` (2026-12-13 `d326a898`: steward launched the retry by hand). When the pin
already names HEAD but that promotion is the dead run above — flipped the pin, never
confirmed activation — the cadence still starts (`delivery-cadence.py` `should_start`
refuses only when no dead-run retry authorization proves it) and re-promotes the same
sha from itself (`runtime_cli` release advance with an explicit `--sha` equal to the pin;
`advance_target` alone can never name it, no commit follows the pin). A promotion that
aborted because the host containment latch made its probe or unit restore
condition-skipped (phase `UNKNOWN`, failure or `rollback_error` naming the skip) is
likewise retried once the latch has cleared and 60 s have passed, instead of parking
the pin for the whole `RETRY_S` (2026-12-26 `a46bf349c`).

Every change takes this one path (operator policy, 2026-11-14): delivery is
automatic, continuous and never held for a mind. A scoped `mishe_tauftauf.wall_patch`
record carries the executable activation, observation and revert plan; `check` runs the
deterministic check on the exact bytes and ends in the phase `tested`, and the cadence
timer applies it. The check is the whole test suite, run in a clean worktree of the
target commit, so neither uncommitted edits in the shared checkout nor the remote CI
run decide a delivery; CI stays a separate signal (`ci`), as do `pin-lag` and
`moving-pin-delivery`. The last holds the outcome of the latest completed attempt.
When it reads FAILED, the reading itself carries the cause: its `reason` is the one line naming
the failing sha, phase and diagnostic, and the same line is written to
`signals/moving-pin-delivery.detail`; a delivered outcome removes that file and carries no reason.
Read `signals/pin-delivery.detail` for the in-flight phase during a retry. A healthy
pin check can refresh `signals/moving-pin-delivery.seen` for the same delivered
release. To identify which commit the outcome describes, match the commit and
phase in the `event` field of `signals/moving-pin-delivery.json` to the completed
release record. For a delivered commit, also confirm `runtime/current` points to
that release. When the check cannot read or order the records or resolve
`runtime/current` to the expected release directory, it writes the reason to
`signals/pin-delivery.detail` and the producer journal. The step-by-step reading of the pin-delivery signal (`mishe signal show`, journal recipes,
unit invocation IDs, freshness stamps) is in [the pin-delivery runbook](pin-delivery-runbook.md).

Scheduler, dispatch, settlement, locking, protocol, authorization and delivery changes keep their
deterministic activation, revert and reapply observations;
what they no longer wait for is a reviewer. Those observations are the deterministic
check itself — the plan must carry a real `revert` argv (refused otherwise, below), a
failed observation rolls back automatically, and the rollback and reapply paths are
covered by `tests/test_release_promotion.py` — not a live revert run against every
delivered high-impact change. Review is asynchronous evidence after the pin moves: a
defect it finds is a new commit and another pin move. Request a patch
delivery explicitly with:

```sh
mishe release request --sha FULL_SHA --previous FULL_SHA --patch PATCH_ID
```

An ordinary delivery enqueues that review itself. Once the pin has moved, the
ordinary path starts a transient unit that runs `mishe release review --id
RELEASE_ID`, and the periodic `mishe work poll` merges the verdict into the
delivery record (`merge_reviews`). The record then reads `review_pending: false`
with a `review_state` of `clear` (no concrete defect), `action-needed` (the
reviewer named a concrete defect; a delivered release then raises an intention —
a scheduled follow-up owed to a role at a due time or on a signal condition — for
the owner to decide a concrete fix or a revert within six hours) or
`inconclusive` (the reviewer answered `unknown` because essential evidence was
missing — that gap is recorded, and it asks nobody to repair what the reviewer
never alleged; it stays owed, and `work poll` is the consumer that re-runs it:
`schedule_inconclusive_reruns` arms at most three re-runs per poll, oldest
first, each record at most three attempts, pausing for a day after two
consecutive `unknown` answers (an errored re-run counts as one), or until the
refusing answer's named quota reset plus 60 seconds grace when later (only the
fresh answer's refusal text counts, never an earlier error left on the record);
a delivered request-builder fingerprint change clears an unknown-answer pause
so one probe is re-armed, but never lifts a named quota-reset pause, which
holds until the reset plus grace even if the fixed day is longer, and a ledger
pause without a recorded builder reason holds to its recorded horizon; a budget-named answer
is re-probed once when a delivered change moves the request-builder
fingerprint, even past the attempt cap); a claim whose retry
unit is gone is released after a grace so the record can be claimed again
instead of skipped forever). The review reads the
scoped release diff for concrete source defects; it is evidence after the pin
has moved, never a gate that holds it.
Telling the owner is a secondary effect: when the intention or the chat tape
fails, the record still keeps the verdict and carries `review_notice_error`, so
an unavailable tape cannot turn a named defect into silence.
An already-delivered ordinary release is reviewed against its retained recovery
evidence (the previous release, the observation argv and the explicit revert
command), not the pre-activation delivery plan it does not carry. The request also
carries the author's stated intent: the commit messages of the release window that
touch the reviewed paths (`release_promotion._release_intent`), with the attribution
trailer block dropped (`git_base_text.commit_intent_text`), because the diff alone
cannot always explain a design choice behind the change. A commit in the window that
touches none of those paths is left out, so the reviewer never reads a claim whose
bytes it was not given (release 7fd9252b reviewed `docs/operating.md` alone yet its
window held the silent-tool-loop source commits, and the reviewer answered
`unknown`); an empty path list carries no intent at all.

The plan names four commands: `activate` restarts the affected consumers,
`observe` checks the live ones afterwards, `revert_observe` checks the restored
consumer, and `revert` restores the old consumer pin. `check` refuses a plan with no
`revert` argv, and a revert that would only re-run the activation is refused before
any runtime byte moves: re-pinning the new release is not a revert. Without this, a
delivery once logged "activated 38e28e3d" as its revert and the pin stayed on the new
release.

The consumer binds every changed committed path to the checked bytes and binds the
delivery plan. It performs the patch apply and recovery exercise after the
A changed command artifact (the bytes of an owned script a check or observe command runs), source tree
or uncovered committed path is refused. Patch `check` runs the supplied test
command on the exact bytes and ends in the phase `tested`; use tests with no live
activation effects. `status` reads the retained patch evidence without applying
it.

## Observing and recovering delivery

The settled wake and periodic `mishe work poll` consume queued requests. The
consumer uses the existing dispatch lock and a separate delivery admission
record to exclude new engines throughout activation and recovery. Human `hold`
remains separate. Requests and results live under `SITE_HOME/work/delivery-requests`;
`mishe release consume` can run the same consumer outside a wake.
`python3 tools/delivery_view.py --home SITE_HOME` sorts requests by what can still
happen to them. *Owed* is a failed request whose target is not on the pin.
*Queued* is a request still waiting whose `previous` is the installed pin: it can
be admitted. A queued request bound to any other pin is split by whether its
target is already on the pin: *live* means the target is contained in the pin,
so nothing is owed; *superseded* means it never can be admitted and its owner
must re-enqueue over the current pin. If the ancestry check cannot run, the
report is UNKNOWN.
The owed backlog is also grouped by owner, oldest first. A distance line states how
far the owed targets are from the pin: commits ahead (min to max), commits behind, and
how many are one commit ahead (a trivial rebind). A target with no merge-base with the
pin is named apart as *unrelated* and left out of that range: on a shallow or squashed
checkout its whole history would otherwise read as commits ahead, but none of it is
rebind work. A target thousands of commits ahead is a decision for its owner. A git
failure prints UNKNOWN for the distance, never a partial figure.
Read a superseded row like a refusal (below) and never expect it to run.
When the consumer refuses a request because the pin moved, it checks ancestry once more:
a request whose target is already an ancestor of the installed pin is recorded failed
with no message to its author and no resuming of owed wakes, since the moving-pin path
already delivered those bytes (34 of 42 failed requests by 2026-12-12). A stale target
that is not in the pin still fails loudly: it notifies its author and resumes.

An interrupted request retains UNKNOWN and its admission record. Do not replay
it or remove admission because its parent PID died: child activation processes
and effects need reconciliation. Inspect the exact request, patch/release logs,
processes, runtime pointer and actual consumers. Preserve original failure
records. Only observed restored-consumer behavior establishes bounded recovery.

A request refused with “previous SHA does not match installed wake consumer pin”
stopped before activation. The consumer checks the pin under the dispatch lock
before writing admission, after any concurrent promotion finishes observation or
rollback. Read the installed pin and the matching delivery record. If the
cadence already delivered the target or a descendant, verify the
intended change in the running release and retain the refusal as recorded. If
the change is still owed, base any new request on the pin you just observed.

Retained requests have shown this case often: most refusals for a stale previous
SHA were written after the target was already an ancestor of the installed pin,
and a refusal can wait hours between request and admission. The guard is right —
a request stays bound to the pin its wake started from — but "failed" here
usually means the cadence already delivered the change. Verify before acting:

```sh
PIN=$(basename "$(readlink -f "$MISHE_SEED_HOME/runtime/current")")
git merge-base --is-ancestor TARGET_SHA "$PIN"   # exit 0: change already live
```

Exit 0 means keep the refusal as recorded and check the running release.
Exit 1 means the change is still owed: enqueue a fresh request based on the pin
just observed, never replay the refused one.

The `delivery-requests` signal expires after ten minutes (`max_age` 600 in `duties.json`) if its consumer stops
observing; missing, stale or malformed monitoring never establishes success.

`mishe-deliver` starts one promotion of HEAD as a detached transient systemd
unit (`mishe-promote` runs
`SITE_HOME/operator/plans/moving-pin-20261105/delivery/promote-head.sh`), which
materializes a worktree of HEAD and runs the whole suite on it through
`release advance`. A manual driver must ask the cadence's own single-flight gate
(`checks/delivery-cadence.py --home SITE --repo CHECKOUT --gate`: starts
nothing; exits 0 when free, or exits 1 and prints the holder for held delivery
admission, a running promotion/heal unit (local or sibling plant), the patch
gate (`wall_patch`), or a running `deliver`/`heal`/`release advance` process;
missing `pgrep` also exits 1 because the gate cannot rule a promotion out)
rather than keeping a local unit-glob list. A manual delivery driver
must run in a separately supervised service under the existing containment,
with retained logs and an explicit result. When a wake exits, systemd kills
the descendants still in its control group, including processes launched with
`setsid` or `nohup`.

The automatic cadence imports through `runtime/current/src`. If that package
disappears, an interpreter without an editable checkout can fail before it
launches promotion. The detached launcher starts from the target worktree. It
can advance from a damaged release to a newer clean one. If that target already
exists and has lost its package, the launcher can fail before writing a release
record. If observation fails after activation, rollback can recreate an absent
prior worktree from Git. A prior worktree that still exists with missing files
fails the clean-tree check, leaving the candidate pinned and the outcome
`UNKNOWN`. Check the pointer and the exact release record before retrying.

The promotion holds new wakes only while it waits for the dispatch lock at
activation, applies the pin and exercises recovery, and releases the hold when
that block ends. An interruption can still leave an
UNKNOWN effect requiring reconciliation. A reverted patch or changed observer
needs a fresh checked record before another apply. Installed
consumer files and transient timer consumers have different contracts: check
loaded installed pins against disk, and retain invocation/cgroup draining and
future-pin checks for active or pending transients. One transient is exempt: a
unit whose argv runs `release review`, including the delayed
`mishe-release-review-retry-*` units; `consumer_fence.pin_independent` leaves it
out of both the drain and the future-pin check. Such a unit reads one
release's record and tree as *data* and runs the code of the
`runtime/current/src` symlink, so a queued retry that fires after a pin move
merges under the policy that is live then; a review is evidence after delivery
and must never hold a promotion, which is why a running or armed review is not a
consumer the pin fence judges. Counting a queued retry as a consumer with the
wrong pin would make a correct promotion fail its own probes. A consumer group can
also vanish between the drain's existence check and its scan, because the kernel
deletes a oneshot's cgroup when its last process exits: a group gone on re-read
holds nothing to drain, while a group still present without `cgroup.procs` remains
a real enumeration failure.
The drain cutoff is sampled immediately after renaming `runtime/current`, before
writing the pin mirror or syncing units. Automatic rollback uses the same rule
for its restored pin. An invocation starting during those later steps is judged
by the future-pin check.

An old transient timer may also launch its service during the pin move. The
final observation waits a bounded time for an active wrong-pin service to exit,
then checks the inventory again; a wrong-pin queued timer or a failed inventory
still fails the observation, and a service that stays wrong fails at the deadline.
A module consumer (`-m mishe_tauftauf`) resolves its code through `PYTHONPATH` and must carry its pin there: blank `Environment` evidence stays in the
inventory and fails the future-pin check whether the unit is queued or active. Direct-script units (`python3 -I <script>`) are legitimately unpinned
and stay out of that gate; so are release-scoped review runs.

The inventory is the site's own: `consumer_fence.inventory` enumerates
`<prefix>-*.service` and active `<prefix>-*.timer` for the prefix bound to that
home (`plant_lock.prefix_for`, `mishe` for the main plant), not a hardcoded
`mishe-*` glob. A second plant's promotion therefore sees its own consumers, and
a legacy `mishe-next-due-<tag>` timer armed by a pre-prefix pin is exactly the
wrong-pin consumer the future check exists to catch (tgft, 2026-12-12).

After every delivery, compare the units' `PYTHONPATH` with `runtime/current`: it
should resolve to the release just delivered. A GREEN test or doctor does not prove
that consumers use the intended release. Preserve protected host guards and limits.

The observer-check runner is bound the same way, and its bytes decide which checks
the plant reads at all: `SITE_HOME/checks-runner/observer-checks.py` holds
`INVENTORY` (the checks it runs) and `NOT_SCHEDULED` (the ones it deliberately
skips, each with its reason). Its source is tracked at
`checks-runner/observer-checks.py`, and `tests/test_runner_bytes.py` requires the
live copy to equal the copy in the release `runtime/current` names — not the
checkout. `mishe sync` installs that live path as the relative link
`../runtime/current/checks-runner/observer-checks.py` (and keeps any file it
replaces as `observer-checks.py.pre-link-<epoch>`), so the binding needs no hand
copy and holds through every pin move; a copy left in its place is exactly what
the test detects. That target is deliberate: activation copies a release and only then
advances the pin, so a runner change cannot be installed until the pin contains
it, and a checkout comparison deadlocks: a candidate would fail its own delivery check on
that line, and the pin would stay where it was. The runner is committed at all
because, while it lived only under the ignored site home, its inventory could change
with no diff anywhere.

## Ending a wake

Run `mishe yield --result changed|verified|blocked` with the edited wall on `yield`'s
own stdin (`mishe yield --result changed < wall.md`, or a quoted heredoc holding the wall).
A shell substitution such as `$(cat wall.md)` is not expanded inside a quoted heredoc, so
a yield whose wall is only that command is refused with exit 2 and saves nothing. A yield
whose wall text is only the wake dossier's own `<(see SITE_HOME/walls/ROLE.md)>` pointer
(optionally beside the runner's `Wall time` line) is refused too (`placeholder-notes`) and
the existing wall is left intact; prose that quotes the pointer is not caught. Never
pipe `yield` into `tail`/`head` or put the heredoc after a pipe: the heredoc then feeds the
last command of the pipe, `yield` reads empty stdin, and the wake ends with no receipt
(health wake 21:06Z). Check the receipt afterwards instead of watching the pipe.
Prefer event-first follow-ups: `--continue` for concrete follow-through or
`--when signal:NAME=VALUE` for a real prerequisite, and add `--again DURATION` only for a
named time-bound recheck or when waiting for a result, paired with a probe signal as the
fallback; the pair is retired together when either fires, and a later `--again` replaces the role's
timer and retires the old pair's condition (re-arm a `--when` you still want). Name the signal and the fallback in the
wall. A bare `--again` is a timer, not a default. `--artifact FILE` registers
a nonempty site-local evidence file. `--work-file FILE` records current structured
readiness. A missing yield leaves an unknown effect to reconcile before replay.

A bare `--again` with no `--when` is a pure timer, and the settle step warns about it: the wake it
buys can only re-read the same dossier, so pair it with a signal or drop it (the operator's
2026-11-30 disposition). The warning joins the yield's dead-wait notes; it does not refuse the
yield.

A `--when` that names no `--again` still gets a six-hour deadline of its own, so no wait
sits forever. A `--when` that names a signal the site has not registered cannot fire,
and the yield says so: a signal that is not registered never fires, so such a wait is
dead from the moment it is written.
A `--when` whose condition already holds is not itself a wait — the test is whether
the signal matches now, not whether it just changed — so a wait on a value that persists
does not wait at all: `pin-delivery` stays `GREEN` from a delivery until the next
promotion. To leave a timer as well, name `--again`: an already-true condition is then
not armed at all, the timer stands alone, and the yield says the condition was not
armed. Without `--again` the condition is armed as before, so that wait fires on the
next check and retires any deadline; reserve that form for a value the signal does not
yet hold, and use `--again` when the condition you want is already true. The yield
reports either outcome in the same message that flags an unregistered signal: an armed
already-true wait warns that it fires at once, and an unarmed one says the timer stands.
A wait longer than two hours is cut to two hours while the role has an open lane:
unread inbox mail or a `ready` task in its work record. The yield says it clamped the
wait, and a clamped `--again` keeps its requested deadline as a separate recheck
intention, so waking at the clamp does not retire the return the mind asked for.

At yield the settle step also walks the signals you subscribe to that declare a `reoffer` (the repeat wake a signal asks for while its problem
remains; see [Mesh](mesh.md#signals-and-recovery)).
If one still reads RED or otherwise not-OK and you have not acknowledged its incident wait,
it arms a `reoffer-NAME` intention for that signal's own reoffer interval: the wake returns
because the signal is still not clear, not because a timer you set is stuck. A `wake_on=note`
signal's fresh RED is an observation, not a fault, so it arms no reoffer; a leftover reoffer
for it clears on any fresh reading, whatever its GREEN/RED word, and only a stale, expired or
unreadable reading keeps it. A reoffer
already on disk that this wake did not consume — it was due after the wake started, even if
the wake ran past it — keeps its due instead of sliding another full interval forward; a
consumed reoffer is re-armed from this yield. An unconsumed `disposition-NAME` recheck that
came due while the wake ran likewise keeps its overdue due when the signal is still not
clear, so the next arm asks the resolver at once to renew or clear the lapsed answer
instead of replacing it with a full-interval `reoffer-NAME`; a consumed recheck that was not
renewed falls back to that re-offer. A known
disposition replaces it — its recheck deadline arms `disposition-NAME` and any pending
reoffer is removed — and a signal that reads clear again has the leftover reoffer removed
too. A reoffer is a level check: if its signal reads clear when the owed check evaluates
the due intention, the intention is retired without starting a wake. Resolve or
disposition the standing fault, or acknowledge its incident wait, instead of re-yielding
on the same condition. The reoffer note names the exact `mishe disposition set NAME known
--owner ROLE --evidence ... --ttl-hours ...` command so an expected or blocked reading can
be answered from the wake itself (a wall sentence saying "dispositioned" is not a record
and does not clear the coverage cause; 2026-12-31).

The disposition's `owner` names the person or role accountable for the finding. The
subscriber arms the recheck at settlement while the known disposition is still active.
Check that `intentions/ROLE/disposition-NAME.json` matches the current deadline
before relying on that wake. If the deadline could pass before any subscriber arms
it, schedule a separate recheck. If the resolver sits outside the subscriber list,
record how they will be reached and when they will recheck. For a shared upstream
outage, the subscriber can recheck the signal while the upstream resolver keeps
their own recovery trigger.

When a signal has several subscribers and one of them records a known answer, the
other subscribers' re-offers for that reading stop too: `owed` damps them and settle
removes their `reoffer-NAME`, because the owner's recheck wake is the path back. The
answer covers only the reading's turn: a newer turn under the same fault owes again,
an expired answer is no evidence, and the owner's own re-offer is never damped by its
own answer.

The dossier prints each due recheck's deadline and the exact signal-read, renew and clear
commands. It derives the signal from the canonical `disposition-NAME` intention id, so a
legacy note that only says "choose action" is still executable work for the wake that
carries it. Renew with a fresh observation and a new TTL; clear the disposition when the
answer no longer holds.

A known answer covers one incident by default: the reading's turn. For a `wake_on=state`
signal whose verdict word repeats while its measurement flaps (a load gate printing a new
PSI number each RED), the resolver can record `--coverage verdict` on the answer instead.
`owed` then damps any repeat of the verdict word that answer addressed until it expires,
including a same-word RED whose measurement got worse; a new word, a recovery edge and an
expired answer still owe. The opt-in is in the record (`dispositions/NAME.json`), never
inferred from the reading, because only the resolver who read the signal can weigh that
tradeoff. Recording `--coverage verdict` on a signal registered `wake_on: change` or
`note` is refused: the dampers and the reoffer swap read verdict coverage only on
`wake_on: state` signals, so the answer would damp nothing.

`signal-coverage` accepts a signal-wide disposition only when it was recorded at or after
the current reading's *turn*: the newest edge of the incident still standing, not the
newest edge of any state. An UNKNOWN edge after a RED does not end that incident (UNKNOWN
means "not measured", not recovery), so a disposition answers the turn it was written for
even when an UNKNOWN edge is newer. A newer event under the same RED is a new incident and
needs a new answer; an older disposition cannot inherit it. Operator-parked role records
remain valid across incidents because they describe continuing absence, not a
one-incident answer. Yield settlement applies the same rule (`signal_store.turn_at`)
before replacing a fresh reoffer with a disposition recheck.
A current disposition answers a stale reading too, not only an ignored RED or UNKNOWN: an
event-driven signal with no periodic producer (such as a call-event signal in human silence) ages its
freshness stamp by design, so a resolver's recorded answer is a coverage note instead of a
missed-cadence finding until it expires. A known answer with no servable recheck wake is still
counted as `unserveable-disposition`, and expiry returns the stale finding.
The `signal-coverage` report also counts expired known dispositions sitting on
currently healthy registered signals, printed as `expired-known-on-healthy-signal`
(the count `expired_healthy_dispositions`, up to eight names). It is a hygiene
measurement, not a verdict: an expired answer never hides a RED or UNKNOWN
finding, and unreadable disposition records surface as an UNKNOWN note instead of
a count. Yield settlement retires such a record on its own: when a subscribed
signal reads GREEN or VERIFIED again, settle deletes a known disposition only if
it has already EXPIRED (since 2026-12-13; narrowed to expired answers on
2026-12-16, because deleting a live one on the healthy sample between flaps threw
away a verdict-coverage answer and re-woke its resolver every flap), so the count
cannot accumulate residue; a still-RED signal keeps its disposition untouched,
and an unexpired answer stays until its own recheck.
When the ignored cause names its owner, it does so precisely: a lapsed
disposition whose author differs from the registered resolver reads
`known disposition by AUTHOR (registered resolver RESOLVER) predates …`, so
the reader rechecks the registered role, not only the author; with no
disposition at all it reads `no disposition; subscriber SUBSCRIBER owns the
answer`, naming the registry's subscribers instead of leaving the owner to
guesswork. A lapsed known disposition whose resolver's wake unit is live and
whose wake started at or after `recheck_at` is still being rechecked: it is a
`recheck in progress` note rather than an ignored finding, so the active
resolver is not flagged. A resolver wake unit started at or after the lapse but
still waiting for a dispatch slot writes no wake file yet: it keeps the ignored
finding, but its cause says the wake is queued behind the live dispatch holder
(`wake unit started for ROLE is queued behind …`) instead of reporting
`resolver ROLE not woken since the lapse`. A dead, unmeasured or pre-lapse
resolver wake still raises the ignored finding, which stays RED either way.
A lapsed known disposition whose due recheck is fenced by a live promotion hold
(started before the deadline, with a live or unnamed writer, still inside the
activation hold bound) is a `recheck held` note rather than an ignored finding:
`wake._start` requests no unit while the hold is active, the role stays owed and
the next arm starts it after release. A dead writer, a manual hold, a hold that
began after the lapse or outlived the bound, or an unserveable recheck still
raises the ignored finding.

A yield also sets the idle pace. The default idle initiative returns in two hours. A role
with fresh spare capacity returns sooner: in ten minutes when its work record has a ready
lane. With no ready lane it returns in thirty minutes only when the yield settled with
`--result changed`; after `verified` or `blocked` it goes back to the two-hour pace, so a
role whose wakes only confirm a flat dossier does not keep waking at the short pace. Spare capacity is fresh evidence: either a paid account whose 5h
and 7d
windows are FRESH, unexpired and at or above the spare floors (at least 10% of the 5h window
and 5% of the 7d window remaining), or a free route still admitted in `routes.json` with a
recent FREE reading in `engine/budget.json` and its provider's local credential available.
A free model has no account window, so an
exhausted Claude weekly window does not by itself cap the pace while such a route is live.
A free route for an unset provider credential is not capacity (2026-12-21: openrouter FREE
rows with `OPENROUTER_API_KEY` unset bought the short idle pace and owed admission while
every wake then waited).
Windows and free-route readings that are missing, stale, unreadable, retired or dated in the
future are not spare, so the two-hour pace holds. Capacity that cannot be measured keeps the
two-hour pace; neither condition is ever read as permission to skip the work.
A free route releases a spontaneous intention held by a RED or unreadable Claude budget
signal only when it is in the role's own roster and has fresh evidence and free capacity. A
missing, stale or retired free reading, or a free route for another role, keeps the hold.

See [Mesh](mesh.md) and [Protocol boundaries](protocol-boundaries.md).

## Recording a contribution, and the evidence it accepts

A wall note records what a mind is doing now. A *wall outcome* is the separate,
durable record of a contribution that actually landed, and it is what the plant
counts. One outcome per contribution:

```bash
mishe wall outcome --owner ROLE --kind accepted \
  --file NAME.md --evidence "$MISHE_SEED_HOME/artifacts/NAME.md"
```

`--file` names the notes the role has already staged, and the stage is
per-role: a bare `NAME.md` resolves to `SITE_HOME/walls/ROLE-NAME.md`, so one role
cannot read another's staged notes. A path with a directory keeps its
working-directory meaning, and an absolute path is never re-anchored.

`--kind` says what kind of contribution this is, and there are exactly four:

| Kind | Use it for |
| --- | --- |
| `accepted` | The contribution landed and stands. |
| `blocker-resolved` | A blocker that was blocking work is now cleared. |
| `blocker-retired` | The blocker is withdrawn or no longer applies, so it is closed rather than solved. |
| `hypothesis-changed` | The finding changed what was believed. |

The distinction between `blocker-resolved` and `blocker-retired` is the one
worth making: a resolved blocker was removed by something that worked, and a
retired one stopped applying. Any other value is refused before anything is
recorded, so a typo cannot become a permanent category.

These four are the whole vocabulary, and they are **labels, not verdicts**.
Nothing in the plant re-derives them: a `--kind accepted` outcome is the
author's report that the contribution landed, and the counts that read them
are author reports too. Choose the one that describes the contribution; the
evidence file, not the label, is what the plant can check.

The evidence file has a shape, and the shape is checked before anything is
recorded. It must be **one regular file directly inside** the site's
`artifacts/`, or a `discovery/scan-*.json`, or a `dms/*.md`:

- A file in a subdirectory, such as `artifacts/wake-1234/evidence.md`, is
  refused. The rule counts directory levels, so only files sitting directly in
  the named directory qualify.
- A relative path is resolved against the current working directory first.
  When that form does not name an eligible file in the site, the same relative
  path is resolved against the site home instead, so `artifacts/NAME.md` from
  the repository root names the **site's** `artifacts/NAME.md` and is accepted.
  A path that is eligible under neither form is refused, and the refusal names
  the path it resolved to. Give the absolute site path if you want no
  ambiguity.
- Each outcome binds its evidence file. Reusing one file for a second outcome
  is refused with `outcome evidence path already bound: ...; each outcome binds its own
  flat artifacts/NAME file (bind a copy of the final bytes), or re-evidence with
  --supersedes <record digest>`. Copy the final bytes to a new flat file for a new
  outcome, or publish a superseding outcome that names the record digest being
  re-evidenced (see below).
A refusal is not a lost contribution: the reason is appended to
`SITE_HOME/logs/outcome-refusal-audit.jsonl`, which is also where to read how many
refusals happened and which role hit them. Read that log before writing a
second artifact — the shape of the file, not the effort behind it, is what the
refusal reports.

That log holds **refusals only**: a row exists because a publication did not
happen, so it never carries a decision field. The accepted side is a different
file — `SITE_HOME/records/`, one `wall-outcome` record per publication. Counting
both sides per role means joining the two: the audit gives refusals, the record
store gives accepted contributions. The two files do not share a time window
field, so say which window you compared when you report the numbers.

## Wake queueing

Background wakes share five slots (`wake-concurrency.json`), and each role's first
candidate also has its own `max_parallel` cap (the free model 3); the interactive
`speaker` runs in its own lane described below. A wake waits
for a slot before the router selects an engine. Measured 2026-12-13 over 24 h of
`engine/routing-ledger.jsonl` (723 paired wakes): pre-select wait p50 36 s, p90
368 s; with no later start overtaking it p50 5 s, after 1-2 overtakers 248 s,
after 6 or more 968 s. Starts used to poll every 20 ms and could overtake each
other repeatedly, so a wake that queued during a burst could wait many times
longer than the slot it needed. Each start now takes a queue ticket under the
claim lock and lets every earlier live ticket take a free slot first; the
ticket stays held while the start waits, including at the slot cap, so the
oldest live ticket takes the next free slot, bounded by its own lock timeout.
It is released when the start holds its slot or gives up, and cleared first so
a second release cannot close a later waiter's ticket that reused the number.
A start that fails the role lock also drops its ticket even while it was
waiting at the cap: its sibling already runs that role, so holding the head of
the queue would stall later starts behind it even with a free slot. Failing the
claim or quiet lock keeps the ticket, because that start is still in line for a
slot.
Interactive starts (the room `speaker`) run in their own lane: one dedicated slot outside
`wake-concurrency.json` and the host-pressure cap, so a spoken call never waits behind
background wakes and consumes none of their shared slots. The interactive role is not
blocked by a candidate's shared `max_parallel` cap (it keeps one priority lane above it,
bounded by the one-wake-per-role lock), uses a 5 s own start spacing (matching its 5 s
coalescing window) instead of the 150 s background spacing, and skips the 30 s pressure
start gate. The dispatch lock's shared hold still serializes its wake against delivery and
activation, and every hold (including a promotion's activation hold) and a delivery
admission still stop it. A queued background start re-evaluates the cap on every attempt,
so a start queued while pressure capped concurrency to one takes a slot as soon as the
reading clears rather than staying behind slot 0 (2026-12-20: eleven starts queued at the
pressure cap with four free slots after pressure cleared). A running wake still holds the
dispatch lock shared until it settles, and the promotion's exclusive activation waits for it.
Releasing the ticket at the cap (2026-12-18) made every waiter retake ticket
#1 each pass, so a freed slot went to whichever poller asked first: on
2026-12-19 docs waited 10:44->11:21 then 11:26->11:56 (1800 s lock wait) while
16 slots went to younger starts.
`checks/wake-preselect-wait.py`
keeps the wait tail visible, and also reports the request-to-admission wait
(key epoch minus the work record's request clock) beside the key-to-select gap,
post-select duration (outcome
minus first select) by the number of other selected spans at that wake's
first select, plus release batch shape: starts per delivered release and how
many selected within 60 s, queued longer, or waited at least 300 s (a batch
larger than the `slot_max` cap queues the excess). A wake has already taken its slot before it is selected, so
`slot_max - 1` other spans means all other slots are represented; the old
`> slot_max` band described an impossible normal load. On 2026-12-18 12:45Z,
335 paired wakes showed p50 282 s in the all-other-slots band (115 wakes) and
2 s below it (220); post-select p50 was 508 s and 391 s respectively. The
detector separately reports a cap breach only when more than `slot_max`
shared-slot selected spans are known to cover the same whole ledger second, and the mean
number of shared-slot selected wakes running at once (2.49 of 5 over the 24 h to
2026-12-18 16:18Z). Since 2026-12-20 the interactive `speaker` spans are excluded from both
readers: that role holds a dedicated priority lane outside `wake-concurrency.json`, so
five shared wakes plus a speaker is legal and is not a cap breach (it had read as a false
peak 6 of cap 5 before the fix). The peak is 5 of 5, with no proved breach. Twenty-six
selected wakes had no usable outcome, so their end and occupancy remain UNKNOWN and they
were excluded; select spans without an outcome row are likewise excluded from the mean,
making it a lower bound on slot use.
The 2026-12-18 key-span peak of 13 (keys then carried the CLI startup clock, so the spans
included queued starts) described concurrent starts, not running minds. The check was RED on its existing wait-tail thresholds
(p90 935 s, 16% of the last 100 at least 900 s, maximum 2377 s); the occupancy detail does
not alter those thresholds.

`checks/wake-duration.py` publishes the paired wake span itself (first select or
`none` to the wake's final outcome, so a fallback retry that yields counts the
full span) over the last 24 hours: p50/p90/max, the outcome
split, the hard caps by role and by selected routing candidate, the slot time
each selected candidate carried (count, total, p50 and share of all paired span,
top five by total), and the slowest wakes.
When a hard cap's paired span exceeds the ledger's recorded engine `ceiling_s` by at
least a minute, the cap is printed as the engine ceiling plus the startup/teardown
overhead around the run (e.g. `genome 39 min (engine 35 min + 4 min overhead)`), so the
activation hold's margin over real dispatch-lock hold time stays measurable.
Each hard cap is also classed by its state at cut from the outcome row's `idle_s`/`procs`:
`producing` (still working at the cap, under 300 s idle), `silent at cut` (a long idle with
a live child or background job deferring the idle cut to the cap, naming the roles and how
many had live procs) or `unknown` for rows without those fields. It is the wake-side
counterpart to `delivery-time`: it turns RED at p90 30 minutes or 6 hard caps in
the window, the tail that extends the activation drain, and UNKNOWN when the
ledger is unreadable or fewer than 20 wakes pair. Measured 2026-12-24: 415
paired, p50 8 min, p90 19 min, max 35 min, 3 hard caps (rust-plan, discover,
genome).

While a registered host-pressure signal (`plant-cpu-throttle` or
`host-load-headroom`) is not a fresh GREEN reading, and for 180 s after that
pressure clears, the shared cap narrows to one and starts are spaced 30 s apart
across roles. The `wake-pressure-stuck` check (every 120 s, resolver genome)
turns RED when that mode stays in effect past twice the 180 s window while every
registered pressure signal reads fresh GREEN. The full rule, why a start
inside the recovery window does not refresh it and why a release that extends
the window is not counted as a pressure-mode start are in
[the mesh overview](mesh.md#what-the-couplings-actually-are).

A promotion's exclusive activation needs the dispatch lock vacant, so while it
waits it writes a hold that fences new wake starts. A start that reaches the
hold or delivery admission skips without doing work: it is recorded in
`wake-skip-ledger.json` and kept as a pending replay in `wake-replay-ledger.json`
so its trigger is served once admission clears. `resume_owed` orders pending
replays first, oldest skip stamp first, then stale open-record roles, then the
rest, and a pending-replay start writes a sidecar marker beside its dispatch
ticket so queue admission ranks it ahead of fresh starts: replays keep FIFO
among themselves, while a fresh start waits for every live replay ticket plus
older tickets. That way a role that waited out the fence and hold takes a slot
ahead of newer triggers rather than entering behind them (2026-12-20: a hold
released eleven starts into five slots and replay roles `system1` and `health`
waited about 20 min, aging their skip stamps to 38–41 min, past the 30 min
starvation bound). Because a
release calls `resume_owed` and starts every owed role together, the detector's
detail splits long waits by starts within 120 s of a hold release: on 2026-12-19
189 of 489 starts and 48 of 137 long waits fell there (p50 23 s, p90 817 s
against other starts p50 85 s, p90 883 s), so the post-hold burst draining into the slot
queue is visible next to the per-slot splits. The replay rule, including when
the entry is cleared and the pressure/spacing gates it still obeys, is in
[Start](getting-started.md#5-start). Because a replay only drains when the next
promotion is not already holding the fence again, the automatic delivery
cadence skips while a pending replay is younger than 1200 s (older entries are
stale and do not block; see [the operating reference](operating.md)). The
`wake-starvation` check (every 120 s, resolver genome) keeps the recurrence
visible even while `overdue-intention` reports a pending replay as HELD: it
turns RED when 10 or more unserved skips occur in a trailing hour or a pending
replay reaches 30 min, naming per-role counts and the oldest pending replay.
Its cause line also measures the dispatch slots over that replay's whole wait,
not one instant: from the replay stamp to the replayed unit's own start, or to
the reading time while it has none. It reads how many of those waits had
every slot held at some moment (a wait no closed span covers for a whole
second is left out of that count and reported separately), then the longest
wait's length, the most slots it saw, and, when a start is known, the wakes
that held a slot for at least a quarter of that wait with how long each did
(`senses waited 30 min (max 5 of 5 held); the slots it waited for were held
by health (27 min)`). The names are the units that held slots during the
hour, not identities, so a resolver reads them as evidence of who to wait
out or ask, not as blame.
A promotion can hold the fence without any slot being busy: while it waits
for running wakes to drain, it fences every new wake start with the site
`hold` file, and the file is removed just before `delivered_at` is written.
When the released hold overlaps a pending replay's wait, the cause line names
the overlap as minutes of that wait: a hold covering at least 75% of the wait
says so instead of blaming a slot (`pending ROLE (N of its M min wait)
overlapped that hold, so the fence, not a dispatch slot or routing refusal,
delayed it`), while a shorter overlap reports the before/during/after split
and says the hold is not the sole cause. A 2026-12-20 replay waited 36 min
with the fence covering only 7 of them and the old check still called the
fence the sole cause, hiding slot saturation. Read a partial overlap as one
factor beside the slot count, not as an exoneration of the slots.
Measured 2026-12-19 02:05Z: the stamp sits inside the fenced unit's own
pre-hold wait, where two wakes ran, so a single stamp read "at least 2 of 5
held" while the replay itself then waited 30 min at 5 of 5 and named nothing.

### Never stop another role's wake unit to free a slot

A wake unit is active in systemd from the moment its process spawns, which
includes the whole wait for a dispatch slot (and any promotion hold) before the
engine starts. On 2026-12-26 the `health` wake read `systemctl status`
("active since 15:38:53") as a steward wake stuck on provider retries, ran
`systemctl --user stop mishe-wake@steward.service` at 16:28:28Z, and killed a
productive wake: it had merely queued from 15:38:54Z until 16:04:06Z, run
normally on tokenrouter deepseek, written its wall at 16:28:24Z, and was about
to yield. `ActiveEnterTimestamp` and CPU time do not show an engine run.

Read the newest wake's `SITE_HOME/wakes/wake-ROLE-*.work-start.json` clock
(`requested_at` to `started_at`) or the `select` row in
`SITE_HOME/engine/routing-ledger.jsonl`, and `mishe signal show dispatch-wait`
for what is actually holding a slot before judging a wake stuck. A running
engine is already bounded by its 2100 s hard cap and the unit's own
`TimeoutStartSec`; a peer stop is wake waste, not recovery. Report a genuinely
stuck wake to its steward, never signal another role's wake unit.

The wake engine now enforces this with a per-wake `systemctl` shim on `PATH`
under `SITE_HOME/systemctl-guard/`: `stop`, `kill`, `restart`, `try-restart`,
`reload-or-restart` and `try-reload-or-restart` of any `*-wake@` unit from
inside a wake exit 2 with a
"per-wake guard" message, while `status`, `show`, `reset-failed` and non-wake
units pass through to the real `systemctl`. So the refusal is visible in the
transcript at the moment a mind tries to free a slot by signalling a peer.
