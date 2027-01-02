# How a turn is started, bounded and closed

The exact rule, for when you need it. The plain picture is in [Mesh](mesh.md#minds-and-wakes).

A wake's *settlement* is its recorded close: the yield, or the failure that stands in for it when no yield was written.
A wake's *dispatch* is its recorded start, and its *engine* is the model runner that executes the turn. The
*engine router* chooses which candidate engine runs a wake (`mishe engine router choose ROLE` shows the choice). The
*soft deadline* is the time the engine is asked to finish by; the *hard cap* is an absolute ceiling, counted from the
start, that no run passes, even while it is still producing output. A hard cap no higher than the soft deadline adds
no separate ceiling: the soft deadline remains the effective ceiling. The *idle gap* is how long the engine may go without
producing output, past the soft deadline, before it is cut — even below the hard cap. A run that has gone
quiet is not allowed to carry on silently. Not all output counts: the last 60 tool
calls form a window, and a window that is a repeating cycle of at most 3 calls (covering
at least half of it) or holds at most 6 distinct calls reads as a loop, so its output is
not progress. An exact run of 8 identical calls reads as a loop before or after
the window fills (since 2026-12-24, lowered from 20: all 8 loop cuts since
2026-12-17 were degenerate repeated reads and no non-looping stream in the 150
newest showed a consecutive identical run above 3; a run check was first added
on 2026-12-20 after a genome wake ran 27 identical calls after about 70 varied
calls and previously went unflagged once the window was full), so a
single-command loop starts its shorter cut at about an eighth of the window; a
different call breaks the run and counts as progress again. The call key
ignores dates and clock times so timestamp-varying polling
collapses onto one call, and once looping the run stays so until a call outside the
loop's set arrives. Turn and retry control envelopes (`agent_start`, `turn_start`,
`message_start`, `auto_retry_start`, `agent_end`) and a turn end marked error or
aborted do not count as progress either (since 2026-12-20): a provider that fails
a turn and starts a retry cannot reset the silence clock, so the stall or idle cut
still lands on the hung retry.
A run that has written output and then goes quiet for 600 seconds before the deadline is cut as a
`stall` too, when no child or background job is waiting — a hung engine cannot hold the wake slot
until the deadline. A run whose calls were flagged as a loop (above) gets 120 seconds instead: its
output no longer counts as progress, so the silence is not a slow turn to wait out. The same 120-second
loop gap replaces the 300-second idle gap after the soft deadline (since 2026-12-20): a flagged loop
is cut at the loop gap there too, and the cut names "(tool loop)" and records `looping` in its detail.
An in-flight check, `silent-tool-loop`, reads the bounded tail of each live wake's engine stream every
five minutes and reads RED when a wake's trailing silent run repeats one exact tool call at least 20 times,
naming its call count, repeat count and the time span behind the repeated call (a stream untouched for five
minutes is treated as ended, not in flight). Its key is the tool name and arguments from the assistant
message block, which can carry intent the engine's `tool_execution_start` arguments do not show; it is the
backstop for silent runs the engine's own loop rules do not flag, not the lead for flagged exact runs.
A role's *wake slot* is its one running wake: a role never runs two wakes at once.
An interactive role (`speaker`) runs an `omp` engine as one live RPC session for the wake instead of a
one-shot print run; other engines keep their normal one-shot run. The live speaker session
uses the same omp config overlay, system prompt and personality as any normal wake, so the
room talks to an ordinary Mishe mind; only the transport (RPC) and the delivered room-talk
updates differ. The session keeps
the same wake lock, dispatch record, dossier, time bounds and yield rule. While it is awake, room talk (unless a quiet flag
is set) and tape messages addressed to the role are polled into the session as text updates: a message
from the `household-talk` source steers the live turn, and other updates queue as follow-ups. The session
writes its events to the wake's stream as compact JSONL, so the progress rules above count them
unchanged. The session ends on the engine's terminal `agent_end`; a yielded wake settles normally, and
one that ends without a yield leaves its receipt missing for the next wake to reconcile. See
[Engine routing](engine-routing.md) for how the interactive lane is selected.
A cut run records which bound ended it (`cut: {kind, at}` in its work record: `soft_deadline`, `idle_gap`,
`tool_wait_grace`, `stall`, `hard_cap` or `first_output`); a hard-cap cut also records why it was held open (idle seconds,
awaited tools or job, last job states), an `idle_gap` or `tool_wait_grace` cut records the same detail
(since 2026-12-20), a first-output cut records the state at the cut (elapsed seconds,
stream bytes written, whether tools were awaiting), and a clean finish records `none`, so a cut never reads as a finish.
Every cut's `cut.detail` also carries the wake's memory state at the cut (`mem_mib`, `mem_peak_mib`,
`mem_max_mib` from its own cgroup, and `procs`, the engine tree size), so a later reader can tell a wake
squeezed by shared slice pressure from one that was idle; each field is omitted when it could not be read,
never written as a measured zero (since 2026-12-15). `mem_max_mib` is also omitted when the wake's cgroup
has no cap (`memory.max` reads `max`, as in the promotion cadence's `app.slice` group): the absent cap is
not a read failure, and the other fields are still recorded. The routing-ledger outcome row for a timeout
carries the same four numeric fields alongside `cut` and `idle_s` (seconds since the output last grew: near
zero when output was still arriving at the cut, larger for a run that had gone quiet. The 300 s idle gap is
when the watchdog cuts a silent run, not the line between producing and quiet: `wake-waste` treats under
30 s as busy at cutoff, see [Outer windows](outer-windows.md))
for every timeout cut, the soft deadline as well as the hard cap, so ledger mining needs no join to the work record;
the remaining detail (`jobs`, `awaiting_tools`) stays in the work record only.
A live wait (a tool child or a backgrounded job) defers the idle cut only 600 seconds from the
moment the wait was first seen (since 2026-12-20; before that the grace ran from the soft
deadline, so a wait starting late got none and one already running got 600 more);
after that the run is cut as `tool_wait_grace`, so a wait that was still running is not recorded as a
silent provider. The two rows retained before the change were cut at soft + 600 s: one a silent
model turn, one a 1020 s bash job the wait was correctly waiting on.
OMP's persistent infrastructure workers (`omp __omp_worker_*` daemons that host no
tool, e.g. `lsp_mux`, started lazily by an `eval` call and kept under the engine for the run) and their
descendants are not tool waits and are pruned from that check (since 2026-12-19). A worker that hosts
tools is not infrastructure: the daemon broker's other children, such as a bash job it spawned, defer
the cut (since 2026-12-20), as do the children of the `js_eval` worker while an eval call runs
(observed live 2026-12-20).
An `omp` or `codex` run asks for a first-provider-event bound and is cut as
`first_output` after 120 seconds without that event, even when its route hard cap is at or below the
soft deadline. That first-output timer is checked while the soft deadline remains the effective
ceiling; for codex only an `item.*` event counts, since
`thread.started`/`turn.started` are written before the provider answers.

Neither grace defers the hard cap: a run still waiting on a tool at the cap is cut as `hard_cap`,
and the wake unit's `KillMode=control-group` takes the wait's job down with it (2026-12-19: the
steward's coveraged pass ran to the 2100 s cap while its own wait heartbeat kept the run live).
Work that may outlive the remaining wake time — a full coverage pass, a build — is started
detached instead: a transient user unit outside the wake's cgroup (`systemd-run --user --collect
--unit=NAME ...`, as `tools/post-commit-push.sh` does) writing its log under the site, read on a
later wake. A background job inside the wake can only make the wake wait for it until the cap.
`wake-wait-stall` names a hard-cap wake cut during such a wait.

**Requesting the start.** The scheduler asks systemd to start the role's wake unit with
`systemctl --user start --no-block`, under a 60-second `timeout -s KILL` wrapper. Before
the request it writes a forward reservation in the start ledger. The outcome is one of
three: **accepted** (systemd took the request; the record moves to the acceptance time,
keeping a later peer reservation), **refused** (a non-zero exit such as `start-limit-hit`;
the error is written to stderr and the reservation is restored to the previous record, so
a refused start is not recorded), or **unresolved** (the client was killed at its bound,
including a descendant still holding the output pipes; acceptance is unknown, so the
forward reservation is kept to space the next request conservatively). On a refusal and
an unresolved start the role stays owed and the next scheduler pass retries it.

**No admitted model.** Before a dispatch is opened, the router's admission check runs. If no
routed candidate is admitted, no dispatch is created and the role keeps one durable
`engine-wait` retry. When every candidate is cooling for a provider-stated quota reset that
lies farther out than the maximum rate-limit backoff (`max_rate_limit_cool_off_s`, 30 minutes
by default), that retry is set to the reset (at most one day); otherwise it is a short recheck
150 seconds out (the start spacing). The detail is in [engine routing](engine-routing.md).

**Reconcile first.** A wake that ends without a yield (a crash, a timeout, a kill) leaves its
dispatch record open (`started` or `unknown`) and its cursor where it was, so nothing is
replayed. The next wake of that role is a reconcile-first wake: its dossier opens with a
`RECONCILE FIRST` section naming the earlier attempt and its salvaged output, marked as
content, not instructions, and the mind establishes from the repository, the tape and its wall
what that attempt did before it acts on the inputs it sees again. Until it is reconciled,
only that role's own next dispatch is barred, and any start reusing its key is barred
whoever holds it; other roles proceed with their own work. A waiting wake barred by a key
clash returns `blocked` with `<role> has an open dispatch to reconcile first`. While the
earlier wake's worker process is still alive, the reconcile step
itself returns `blocked` (`worker pid N still alive`) instead of running beside it. A record
left open is also a fault of its own: the `dispatch` duty reads RED once the open record's
wake key is older than the engine bound plus five minutes (the larger of the route hard cap and
the 1800 s soft deadline, so 65 minutes by default and 75 on a site whose route cap is 4200 s).
The key carries the time the wake was minted and survives the record rewrite of each reconcile
attempt, so an episode retried for days still ages; a legacy key with no time falls back to the
file mtime. The RED detail names the role, key and age, and says whether a live wake engine of
the record's role still holds its pid (a reused pid belonging to some other process does not
count): `process still running` is an engine-bound failure to investigate, while
`no live process: dead run, next wake reconciles` means the run's effect stays UNKNOWN until
that role's next reconcile-first wake establishes what the attempt did.
A live reconcile engine that published its own pid while keeping the failed wake's key ages
from its own start once it started after the episode opened (the episode age includes the
queue wait before it ran), so its bound applies to its own runtime; a hung engine, a dead run,
or an unreadable start still ages from the episode key.
A *receipt* is what a wake left behind: an attributed Git commit or a registered
artifact. A yield that says `changed` is not a receipt by itself. The other
terms used in the decision and routing sections, such as *ledger* and *outcome*,
are listed under "Terms used below" near the top of [Decision rungs](decision-rungs.md).
For the step-by-step of one turn — how a mind chooses what to do with its wake —
see [How a mind chooses](how-a-mind-chooses.md).
