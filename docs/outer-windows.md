# Outer windows: registry

Read-only tmux windows in the outer `plants` session. Each is a `tools/*_view.py` renderer,
except `budget`, whose renderer lives in the site (`SITE_HOME/operator/budget/`, gitignored, not in git):
plain words first (state, why it matters, next action), numbers second, UNKNOWN when not measured.
Each must stay dependency-free so Mishe still works with the window closed, and must fit the
pane it draws in. The outer pane size follows the attached tmux client, so it changes with the
terminal and is not fixed: on 2026-12-13 the `plants` session had 192×53 panes for
health, senses, senses-map, network and budget, and 80×24 panes for delivery, wake-view, house and
fleet (measured with `tmux -S /tmp/tmux-1000/default display-message -p -t plants:WINDOW
'#{pane_height}x#{pane_width}'`; an earlier reading was 41 rows). A view therefore reads its
own terminal size and caps what it prints (`_fit_pane`, `MAX_ROWS`) instead of assuming a size,
and the views keep their own narrower text widths, such as the health view's 170 columns,
inside whatever the pane allows.

In the outer `plants` session, use `fleet` to compare registered sites and `budget` for the
shared subscriptions. Run `python3 tools/fleet_view.py --details` from the checkout to
include individual account rows in each plant block. Use the named plant window for its
role panes and commands. Window numbers can change. A tab is a connection to a session,
so its presence alone tells you nothing about budget sharing or recent work.

Terms used below:

- **plants session**: the tmux session named `plants` that holds the outer windows. A **window** is one tab in it; a window can hold several **panes**
  (side-by-side or stacked terminal areas), and each pane runs one command.
- **pin**: the `runtime/current` link naming the release that is running. Only the delivery path moves it; some panes
  follow a moved pin themselves and others keep the code they loaded until restarted, as [the mesh overview](mesh.md) explains.
- **registry**: the file operator/window-registry.json in the site home, the list of windows and the `restore` flag the restorer reads (see "Restoring
  missing windows" below).
- **duty**: a scheduled check listed in `duties.json`, run on its own interval. A duty wakes nobody by itself; [How a mind
  chooses](how-a-mind-chooses.md) explains the difference from a mind.
- **UNKNOWN**: the reading when a check could not look. It is never shown as a pass.
- **sibling plant**: another Mishe plant on the same host (its own services and site home),
  spending the same subscriptions. This plant is shown first in the `fleet` window; every other
  plant bound to a site is a sibling.
- **plant registry**: `mishe-plants.json` in the live unit directory (`~/.config/systemd/user` by
  default), which records which site home each plant prefix owns; `mishe plants` lists those
  bindings (see [Getting started](getting-started.md)).
- **shared budget copy / mirror list**: one host's plants share model subscriptions, so the plant
  that owns the budget producer copies its budget file to each sibling named in `fleet.json`'s
  mirror list (the `fleet-budget` duty). A copy carries a `fleet` block naming where it came from
  (`from`) and when it was copied (`copied_at`). A sibling not on that list receives no copy and
  shows as `NOT MIRRORED`. See [Budget JSON contract](budget-json-contract.md).
- **`budget-free` signal**: the derived reading, copied with the budget file, of whether a plant
  may start spontaneous wakes on free routes only while the shared budget is RED or UNKNOWN.
  For a mirrored sibling the verdict is judged against the free models that sibling's own
  `engine/routes.json` or legacy `engines/<role>.json` names (the shared cooling rows decide
  them); a sibling whose roster names no tracked free model keeps the source-wide verdict
  (see [the mesh overview](mesh.md#work-authority-and-delivery)).

| window | tool | owner | purpose |
| --- | --- | --- | --- |
| health | tools/health_view.py | steward | verdict of the tending pass (guard, units, wakes, signals, delivery); its OBSERVER block shows the tending pass's observer section unfiltered, and prints `UNKNOWN` with no other claim when that pass printed no observer section |
| senses | tools/household_view.py | senses | the apartment map and what Mishe senses, including the Redmi10 clock offset and 24 h drift when at least two recent rows carry a lag sample, and the Redmi10 daily shape (hourly freshness, plus whole down days) described below; the transcript tail is capped with a named omission, long lines wrap instead of clipping, a shrunk SIGNAL VALIDITY section keeps its header and first reading line (verdict-flip history) above the named omission, the named cut note survives the head trim, and when the 41-row pane is over budget the DAYLIGHT/closing tail drops unprotected rows first (with a named cut line) while keeping the DAYLIGHT curve rows, the daylight caveat lines, MAP EVIDENCE, MAP LEARNED PRIORS, the optional hint, RHYTHM (a cut wrapped continuation marks the kept row with ` …`), WHERE IS and PATTERNS; blank separator rows in the head pay for those protected tail rows before any content row is dropped, and a head that still exceeds the pane keeps `TEXT AROUND US` among its core rows (WHERE IS ILYA is derived from the same map evidence — the room test's standing against its majority baseline and the live phone-app RSSI age, i.e. the Redmi10 body-app stream rather than the router's Wi-Fi association shown in PHONES — and stays UNKNOWN rather than reading a static "not validated yet"; the BRUNO clause reads the map's bruno ghost marker and states its label age and room as UNKNOWN instead of "no observation yet" (a ghost label 168 h or older reads `last label N d old (room), too old to place him` and names no label; a younger one keeps its label name), falling back to "no observation yet" only when the map state is fresh with no bruno marker), and the MOUTH line from the household-mouth signal is kept when the sound block is shrunk (and when the head itself still exceeds the pane it drops phone and sound detail rows first, keeping the PHONES heading, signal lines and body count, the SIGNAL VALIDITY header with its first reading, and the SOUND, VOICE, SENSOR FEEDS status rows: LISTENER with its wrapping lines and MOUTH); a copy loaded from a site release follows the pin itself (like senses-map): when the pinned household_view.py or its two models change, the new copy is probed (imports, draws a frame, stays up) and the pane re-execs onto it from the pinned release root, a copy that would not start is refused in the pane while the running copy keeps drawing, and a checkout run follows its own files |
| senses-map | tools/map_view.py | senses | terminal tile map of the apartment (rooms from floorplan.json, best-guess people from map-state.json), read-only; `--once` prints one frame; needs tools/map_render.py run first; the frame fits the 41-row pane (tiles, core status, legend and `map confidence` kept; a middle cut in core status or derived-detail lines is named in place); a copy loaded from a site release follows the pin itself — when the pinned map_view.py/map_tiles.py change, the new copy is probed (imports, draws a frame, stays up) and the pane re-execs onto it from the pinned release root, a copy that would not start is refused in the pane while the running copy keeps drawing, and a checkout run follows its own files instead |
| network | tools/network_view.py | network | home network and connection; the frame is fitted to the actual pane size (`shutil.get_terminal_size`, capped at 192 columns with no row cap — `PANE_ROWS` (41) is only the default for callers that pass no size — floored at 40 columns and 8 rows; the pane size follows the attached client, so read it from tmux rather than assuming 80×24) (HOME INTERNET verdict, WI-FI block with every band's quality rows, OUTAGES span note with the newest outage, and closing note kept — though when no DOWN run is shown the span note and link-rate step continuations yield first on an over-budget pane, before SPEED/UPLOAD, VPN and DEVICE PING; on a pane below 120 columns every row is shortened to one row at a clause boundary with its age tail kept and marked `…` instead of wrapping, on a wide pane long lines wrap, the oldest outages go first, trend rows (including HOST BUSY) go before SPEED/UPLOAD on a narrow pane, while DEVICE PING and both WI-FI QUALITY bands are spared, recorded-clients detail is cut first while the DEVICE PING line is truncated to one row at a whole clause boundary keeping its read age and cut only last, and the cut note is capped at 2 rows narrow / 4 wide with an exact `and N more` count, all with a named omission) |
| delivery | tools/delivery_view.py (redraws every 60 s in place; `--once` prints one report) | genome | checked-to-live time per promotion: check stage, wake fence, drain, review; per-record recovery and per-request rows are capped with a named omission, long lines wrap instead of clipping, and the waiting/owed/in-flight tail is never cut to fit the 41-row pane |
| wake-view | tools/wake_view.py (direct pane command; redraws every 5 min) | steward | where engine wall time goes across retained wakes, how finished wakes split by trigger reason (again timer only, idle-initiative only, both) with yield result, same-dossier count and engine seconds, and how expired no-outcome starts split into gate-end skipped wakes vs no-end-row lost wakes |
| house | tools/house_view.py (redraws every 60 s in place; `--once` prints one frame) | senses | forecasts about the house written before each hour and scored after; see [House predictions](house-predictions.md) |
| budget | operator/budget/budget_view.py (site-local) | budget | provider quota and spend, plus per-plant usage (stats 24h and live wake-stream 1h side by side, never summed), pin age vs HEAD (`STALE` past 3 h), budget-signal subscribers and each plant's engine models; the role forecast table includes declared legacy roles configured through `engines/ROLE.json` beside the routed ones |
| fleet | tools/fleet_view.py (redraws every 60 s in place; `--once` prints one frame) | steward | Shared accounts appear once under the local plant. Each registered plant keeps its own budget age, copy source and free-route reading. Unregistered or expired signals show UNKNOWN. Plants outside the mirror list are marked. The last line names plants whose whole block cannot fit. |
| gk, tgft, bssh, rtail | tmux attach to each sibling plant's inner session | steward | sibling-plant attach windows (not views): the resident plant stays on its own tmux server; these windows attach to it. Registered with their live attach commands so the restorer recreates them; see `operator/window-registry.json` in the site home |

The delivery window summarizes how long commits waited for their promotion to start. The
interval between delivered promotions runs from the previous finish to the next
start and can include time before new commits and time spent on failed attempts. A long
gap alone is not slow dispatch: when no new commit landed in the interval it measures idle
time, and a short gap can follow commits already waiting before the last delivery finished.
The per-commit wait row is split into three shares: a busy queue, a retry after a failed
attempt, and an idle cadence. A commit landing while another promotion held the single path
waits for that run to finish and then for the next cadence tick. A commit landing with no
run in flight whose delivery start comes after a failed or refused attempt waited for
delivery retry, not for the tick — check failures can end every occupancy span and still
hold a commit for hours, so the retry share keeps that out of the idle reading. A commit
that crosses neither waits only for the tick and settle bound. Read the split, not the
combined mean, for dispatch latency — a large mean can be mostly commits waiting on a busy
path or a failing check, so the lever is promotion cycle time or the failing check, not the
cadence tick. For a failed run that acquired the path, the split uses its best recorded end
(a rollback end, or its check stamp as a lower bound), so the run still counts as occupying
the path. `delivery-busy` admission refusals never acquired the path and do not count as
occupancy, but a commit whose wait then crosses one reads as retry, not idle.
Look for an UNKNOWN record inside the gap before blaming a failed attempt.
The `waiting for wakes (fence)` row is broken out below into quiet gaps (under a second),
polled fences where the gap fell inside the quiet poll, and hold-waits that wait for a
running wake to release the shared dispatch lock. A fence whose poll was skipped
because any known wake held the lock at the first refusal counts as a
hold-wait however short its drain was, not as a polled gap. The overlap, wake-start and
holder-attribution lines divide those hold-waits by which wakes held the lock. The `holder end`
line splits the same overlap by how each holder ended: `yielded`, `timeout`, or the recorded
outcome verbatim, with `UNKNOWN` where the ledger has none. A fence the routing ledger cannot
cover reads UNKNOWN and is left out of the mean — it is not zero overlap and not evidence of a
failed attempt. For the measured cost and why the quiet poll
is short, see [Wall coordination](wall-coordination.md).

The `fence-holder wake lengths` line counts a holder under `over cap+5s` when one of its
attempts ran beyond its recorded ceiling plus five seconds of recording slack. Each attempt
is measured from its selection to its own fallback or outcome. That interval can include
launch and teardown overhead. Incomplete attempt evidence, including historical rows without
a recorded ceiling, gives an UNKNOWN cap verdict unless another attempt proves an overrun.
The maximum and the `>=14m00s` fence share still use the whole wake span, including fallbacks.
Fourteen minutes is the measured p90 wake length (2026-12-16: median 109 s, p90 834 s over
19,637 paired spans), not the cap: at 20 min a 15 min wake that sets most fences counted as short.
With no paired wake span the length line is absent and the attribution reads UNKNOWN.
The same line ends with a timeout tally for those long holders: how many ended by an engine
`timeout` (split into no-output, hard-cap, silent-stall and other reasons), how many `yielded`,
and how many are UNKNOWN. Each timeout is split by the `cut` kind recorded on its outcome row,
falling back to the reason text only when that kind is missing or unknown. The verdict comes
from each wake's last `outcome` in the retained routing ledger,
not from how long the wake ran: a long holder that yielded is not a timeout, and a missing or
unrecognised outcome is UNKNOWN, never zero timeouts. Read this to tell an engine timeout from
a wake that simply ran long before yielding.
The same line also names the newest fence's tail holder — the wake in that
fence that ended last, with its span and outcome (`newest fence waited last
for <role> (<span> <outcome>)`). That, not the longest wake, is who set that
fence's length: a long wake that ended mid-fence did not. When the newest
fence carries no role-bearing wake rows, the line reads `newest fence tail
holder UNKNOWN` instead.

The `fence saturation` line (added 2026-12-14) summarizes those hold-waits: how many fences one
wake covers at least half of (its overlap share), the median longest-holder share, and the idle
tail after the last wake releases the lock (median and max). Fences without a measured wake are
excluded, never counted as zero; with none measured the line reads UNKNOWN. Measured over 500
hold-wait fences, the longest single holder covers 99% of its fence at the median, and
acquisition follows the last release by 4 s at the median — so a fence is usually one long wake
plus a short drain tail, not several overlapping wakes summed, and the holder's own wake length
is the lever.

The wrong-pin count includes failed promotions whose cause was an active or queued
consumer on the wrong pin, including cases where the rollback probe failed. A
record that declares a non-promotion `kind` (such as a reviewer's
`review-observation` finding) is skipped, not counted unreadable; a promotion
record with no usable creation time is unreadable and makes the total UNKNOWN.
Any wrong-pin failures confirmed by readable records still appear below it.

The `wake-view` window's `in flight` count names wakes whose first `select` is inside the
seven-day outcome window, whose id has no `outcome` anywhere in the retained 40000-line ledger
tail, and whose last select is still inside its own ceiling (or the 4200 s site horizon when
the row records none) plus 120 s grace — the same bound `engine-unexplained-selects` uses. A
missing outcome past that bound is named separately as `expired with no outcome`, split into
gate-end `skipped` wakes (routing wait, no engine ran), `no end row` wakes (a lost wake — a
containment-guard trip or reboot killed it mid-run; the guard signal names the event), and
`other` starts. It is no longer live concurrency. Both counts stay until the select ages out
of the window, even if the wake wrote a yield receipt. Finished wakes enter the
The `key-span count` line spans a wake from its key epoch to its outcome as concurrent-start
context. The key epoch is the clock the key was minted from: CLI startup for an immediate
admission, refreshed to admission time after a real (at least 1 s) hold or slot wait, so a waited
start's span excludes the wait before admission. Keys minted before that refresh keep the CLI
startup clock and can include the wait for a slot. It is not slot occupancy: the span ends at the
outcome (or the cut when no outcome exists), not at a recorded slot release, and a start with no
first select is absent. Starts with no outcome are included only up to
the cut the attempt can reach: the select row's recorded ceiling, or 30 minutes when it carries
none. It does not bound slot use.
An outcome with no retained select has an UNKNOWN duration. A candidate key suffixed `[not routed]` is no longer selectable by `engine/routes.json`;
its retained wakes still count in the report. When the ledger itself is missing or unreadable, or the window holds no outcomes, the whole window reads
`wake-view: UNKNOWN` with that reason; an empty result set is never shown as a clean zero.

The `wake-seconds by role`, `by outcome class` and `by candidate` lines each show a group's
total seconds as `total/mean/max` with its share of all measured wake time, sorted by total
seconds rather than by wake count: a slow candidate with few wakes outranks a fast one with
many, because that is where the engine time went. The `wake-seconds by outcome class` line uses
the same classes as `wake-waste`: `hard cap`,
`tool wait past grace` (a live tool wait cut after its grace), `no output`, `silent stall` (a
childless engine quiet before its soft deadline), `context overflow` (the prompt exceeded the
available context), `timeout` for the rest, and `no yield`. Each class is decided from the `cut`
kind the routing ledger recorded on the outcome row (the bound that actually ended the run), and
only a row without one, or with an unknown future kind, falls back to its reason text; since
2026-12-14 both `wake_view.py` and `delivery_view.py` follow that rule (the delivery
holder-timeout tally below included), so a cut whose wording mentions another boundary is not
relabelled by it. The seven-day `hard cap` class pools
recorded timeout reasons across cap settings. For a recent comparison, run
`python3 tools/wake_view.py --window 86400`. For a specific outlier,
read the `ceiling_s` on its fallback or outcome in `engine/routing-ledger.jsonl` under the
site home. The router records the hard cap when it applies and the fixed deadline otherwise.
The `past own ceiling` line under the duration summary counts finished attempts that ran more
than five seconds past the `ceiling_s` recorded on their own outcome row, and how many attempts
had no ceiling to judge (UNKNOWN, never counted as clean). The ceiling belongs to one attempt,
while the duration runs from the wake's first select, so a fall-through can legitimately outrun
one attempt's ceiling; treat a non-zero count as overruns to explain, not a verdict by itself.
For older timeout rows, the outcome reason may carry the limit. Compare it with the wake's
paired duration. The monotonic `engine_seconds` in `wakes/<wake>.work.json` covers the whole
router call, including any retries and cleanup.
A `no yield` stream is read further: a turn that ended on a `Backgrounded as job`
notice is named as a backgrounded command lost at engine exit (the one-shot engine
exits on the notice, so even a yield issued that way leaves no receipt), while a
clean end with no such notice is named as a turn-completion gap, not an execution
fault. A clean end whose last calls were three or more consecutive calls the tool
layer rejected for a schema error (its result starts `Validation failed for tool`)
is named as stuck on that tool instead: the model was retrying a call shape it
could not get accepted, not declining to yield (2026-12-15 22:58Z novice, six
rejected bash calls). A tool that ran and failed is not counted.

The `wake-waste` and `wake-wait-stall` signals describe retained incidents (discarded wakes for two hours,
receiptless select-only starts for 24 hours), not live processes or pending reconciliation. A later yield can
reconcile a discarded wake's dispatch while its incident stays counted until it ages out; a receiptless
select-only start is cleared once the next wake reconciles it (guard-stopped starts included, since
`cf84ea927`). A reported running job was
running when the wake was cut.
Read the current dispatch and later yield receipts to establish recovery separately.

`wake-compaction-loop` also flags a recently written active stream on any engine after 20 assistant
turns with no visible prose, no yield command or completion receipt, and either at least 30% of
those turns repeating an earlier tool call or at least 8 copies of one call in the last 20 tool
calls. The concentrated-tail rule catches an interleaved loop that stays below the whole-wake
share: the 2026-12-20 07:20Z discover wake alternated 11 copies of a git-log probe and 14 copies of
a signal poll with varied one-offs, so its 27/86 share crossed 30% only at turn 85 (RED 30 s before
the hard cap), while the trailing-20 rule flags it at call 54. The hit is still gated on no visible
prose: across 650 streams over the prior 36 h, every no-prose stream with 8 or more identical calls
in its last 20 was a stall or hard-cap loop, while the only yielded wake at that concentration had
prose. A separate hit names every active stream that has run 45 minutes with
no yield command or completion receipt and no prose. The gate was 25 minutes, grounded in receipts
to 2026-12-10 (of streams with 20 or more turns, 597 yielded and 594 carried prose, while 50 of 70
hard-cap cuts wrote none), but that separation decayed on current engines: remeasured 2026-12-14 over
360 finished wakes alive at 25 minutes (30 days of retained receipts), silent-at-25 yielded 169
against 65 no-yield outcomes (on `opencode-go/subq-savant-1.4-free`, silent wakes yielded 97 to 12
hard caps — that engine routinely writes no prose until its yield), while silent-at-45 yielded 12
against 34 no-yield (31 hard caps). So the long-silent hit moves to 45 minutes, still ahead of typical
routed caps; the overflow and tool-only hits still fire early.
Threshold handoffs became routine under the 60k omp compaction overlay (`8b3a56bbc`, 2027-01-02):
the senses wake `1798866241325179900` handed off 5 times over 75 assistant turns (about 15 turns
per handoff) and yielded `changed`, while the raw count of 3 handoffs fired RED at 12, 18 and 24
minutes. The handoff hit therefore requires at least 3 handoffs and at least 2 gaps of fewer than 3
assistant turns between consecutive handoffs (a wake compacting again before doing work, not after
a context's worth). The 2026-11-28 docs wake shape (4 threshold handoffs, no length or
context-full overflow) stays RED.
A wake doing distinct work is busy, not looping: on 2026-12-08 the
field-review wake made 67 distinct calls in 68 turns and yielded `changed`, and wakes of 145, 137 and
128 turns with no prose all completed with receipts, so the turn count alone is not the loop shape.
The 30% share is measured, not guessed: over the 72 h of no-prose streams to 2026-12-08 01:12Z, the
two streams that were real loops (a health wake re-running one cgroup probe, a genome wake re-running
`sleep 120 && pin-delivery`) repeated 0.48 and 0.43 of their turns and were both hard-capped, the
worst stream that still yielded (blocked) repeated 0.16, and no yielded wake came higher. A half
share had missed both loops; a sixth would have flagged the yielding one.

The prose gap is still common on hard-cap cuts: in the 24 h of cut streams to 2026-12-02 23:43Z, 17
of 23 hard-cap cuts wrote no prose at all (mistral-large 4 of 8, nemotron 4 of 4, minimax 3 of 3,
inkling 5 of 6, step-5-preview 1 of 2), which is why a repeating tail without a yield stays an early
warning rather than a failure verdict. Its completion receipt clears it from the next signal
reading. A missing or invalid start time on such an active non-overflowing stream is UNKNOWN.

`route-burn` reads the same discards over a 24-hour window instead of two hours and asks which
candidate is burning whole engine slots. `wake-waste` reports its highest-ranked candidate and
wakes on each new arrival, so a candidate cut at the hard cap once every few hours is a run of
unrelated incidents to that window: the twelfth cut reads like the first. RED names every
candidate cut at least three times when cuts make up at least half of its wakes, or at least
half of its measured engine time. The time comparison is used only when every cut and yield has a
matched selection time and outcome time; if any timing is missing, the decision falls back to the
wake-count share. RED reports the cut and yield counts, the wake-count share, roles, newest cut age
(rendered in minutes, then hours, then days, so a stale seven-day cluster does not read as
live minutes) and non-cap no-yield outcomes, plus the measured-time share and seconds spent on cuts and yields
when the complete timing is available. The full-slot rule counts a cut that spent the whole wake
slot without a yield: `hard_cap`, `soft_deadline` when no hard cap sits above the deadline (a
cap at or below the soft deadline is recorded as the deadline cut), or `idle_gap` (the idle
cut fires only past the soft deadline, so it spent the whole slot too: on 2026-12-20 two
1800 s tokenrouter rows were idle_gap and weighed only as generic failures). The detector reads
the `cut` field the routing ledger records on each outcome, and a row written before that field existed
counts only when its reason contains `hard cap`. Soft-deadline cuts are full-slot burns too: on
2026-12-19 sensenova had 7 hard-cap and 8 soft-deadline timeouts of 58 outcomes (27% of wakes,
36% of measured engine time), and dropping the deadline cuts from the tally hid even the
near-threshold note. A quota exit or an aborted request may not have spent the whole slot, and an
early cut (first-output, stall) whose reason text mentions the cap is not a burn under this rule;
`tool_wait_grace` is also left out, since a live wait is not a silent engine. Measured
2026-12-20 from the only two rows in history (both in work records, before the ledger's
`cut` field): a silent model turn and a 1020 s bash job the wait was correctly waiting on,
both cut at soft + 600 s. Neither was a stuck wait, so inclusion in the burn tally would
be wrong for both; the grace now runs from when the wait was seen
([How a turn is started, bounded and closed](reference-turns.md)).
Beside it, a timeout-dominant rule catches a candidate chosen only a few times a day that times
out on most selections and so never reaches the hard-cap thresholds, yet wastes every wake: over
the last seven days, at least ten timeout-or-yield outcomes, at least five timeouts, and timeouts
at least half of timeout-plus-yield. Any `timeout` outcome counts there, whatever bound ended it
(first-output, no-output or hard cap); a candidate already named by the hard-cap rule is not named
twice. `route-burn` may therefore name timeout-dominant candidates with no hard-cap burn, and its
GREEN only claims both rules are quiet. A first-output cut that the router classified as local
startup (its own startup timing used at least half the 120 s bound, so no cool-off was applied) is
still counted in the bounds, and the row names the subset as `N local-startup`; `wake-waste` names
the same rows as `local startup (no cool-off)` rather than leaving them looking like missing
cool-off metadata.
A candidate in `routes.json`'s `retired` list is never selected by the router
(`engine_router.choose` skips it), so its historical rows cannot recur: it is
excluded from both RED rules and named in the GREEN text instead as a retired
candidate with historical burn, not selectable, until its rows age out of the
window. Unreadable or invalid routes are UNKNOWN, never GREEN. (Live
2026-12-14: minimax retired and GREEN-named by `route-burn`.)
A candidate that clears the timeout minimum and the share but not the ten-outcome floor is
named as `near timeout-dominant` with the floor it misses, and the decision stays GREEN: six
timeouts of nine wakes is 67% and worth reading, but nine wakes is a thin sample. Naming it
keeps GREEN honest, since dropping it silently would claim no candidate timed out on half its
wakes while one nearly did (live 2026-12-14: inkling-2-small 6 of 9 near; minimax 10 of 14
cleared the floor before it was retired, after which it is named as retired, above).
A candidate that clears the timeout minimum and the outcome floor but sits at half the share
threshold or more below it is named as `near the timeout-share threshold` and the decision stays
GREEN, matching the cut-share near note. Without it a route timing out nearly a third of its
wakes read exactly like one with no timeouts (live 2026-12-20: inkling-2-mini 5 timeouts of 17
wakes, 29%, silent in route-burn while wake-waste woke on each incident).
The report also breaks a named candidate's timeouts down by the bound that ended each one:
`hard-cap` (cut at the engine ceiling), `first-output` (no output before the first-output bound),
`stall` (output started but stopped growing, including the pre-deadline watchdog's
`silent ... before the ... deadline` cut) or `other` (no recognised bound). A row's recorded `cut`
field is read first when present, then its reason text. The counts separate
a model that never starts from one that starts and then stalls; they do not change the RED decision.
A first-output timeout is often not the named candidate's own failure: a provider or host
outage times out every candidate selected in the same minutes, and then one candidate's share
counts another's failures as its own. The row therefore also counts the timeouts of the same
bound that fall within that bound's grouping window of another such timeout on a different
candidate — 600 s for first-output, 60 s for stall — as
`N in a multi-candidate incident`, and reports the share with exactly those rows removed,
`M of T (P%) of its own`, beside it. Read the first share for a candidate whose timeouts are
mostly shared as an upper bound on its own burn, not as a measured one; the second shows how
much of it is the candidate's own (live 2026-12-14, before minimax was retired:
10 of 14 raw, 6 of 10 own after 4 shared first-output rows in one outage). Both are
context and neither changes the RED decision.
Grouping is per bound class, covers first-output and stall rows, and is clustered by outcome
time (a run's end) with a per-bound window: 600 s for first-output, 60 s for stall. A stall's
duration varies (the retained ledger's 74 stall rows have 61 distinct durations), so stall
ends coinciding within seconds across candidates mark a common cut. The split is measured
from the retained ledger: stall ends from a common cut coincide within 4 s (2026-12-12
14:33Z) and the next cross-candidate stall gap in all history is 1467 s, so 60 s keeps the
observed incident without grouping unrelated stalls 300 s apart; first-output ends spread
over minutes as selects stagger (2026-12-12 14:27-14:35Z chains at 100-123 s gaps across
four candidates), so that bound keeps 600 s (300 s would keep the same observed grouping,
120 s none).
Hard-cap rows are not grouped: their duration tracks the recorded ceiling (2100 s ceiling
ends at 2100-2102 s, 3300 at 3300-3302, 4200 at 4201-4202; whole-second timestamps), so
simultaneous starts make ends coincide by construction.
Both `wake-waste` cause classes and the `wake-compaction-loop` stream counts still carry the cause
of a single burn; this duty makes the repetition visible.
If the retained ledger has malformed rows and no confirmed burn, the reading is UNKNOWN; confirmed
burns stay RED and report the malformed-row count as context.

RED also names evidence from the cut wakes' own streams, because which candidate burned slots and
what its streams show are different questions. In the retained ledger from 2026-11-26 through
2026-12-02, `inkling-2-mini` had 112 outcomes: 29 hard-cap cuts, 56 yields and 27 other outcomes.
All 29 cut streams were readable; 28 wrote no assistant prose (median **0** text characters per
cut wake, with 48 assistant turns per wake at the median). All 56 yielded streams wrote prose
(median 1058 text characters and 46 assistant turns per wake). This shows that most cuts produced no
prose, but zero prose alone does not prove the stream contained only tool calls. The classifier
counts readable streams with no assistant text, including turns containing thinking blocks, in its
`no_prose` total; it does not inspect content-block types closely enough to label these streams
tool-only. When a readable cut stream has handoffs, the cause detail also
reports their total, the largest handoff count on one wake, and how many wakes had at least two
handoffs and no prose turn. These counts describe the stream shape; they do not show whether useful
work happened between handoffs. Stream counts read only the last 4 MB of each cut stream, so a
wake with a prose turn earlier than that tail can be counted as having none. This detail is additive: it never changes the RED, GREEN or UNKNOWN
outcome, and it is absent when no cut stream can be read. Cause of a single burn stays with
`wake-waste` cause classes and `wake-compaction-loop` stream counts.

A 24-hour sample read at 2026-12-04 11:45Z had seven hard-cap cuts and four yields. All seven cut
work records were `commit-observed`, with no attributed commit and no claimed task result. The four
yield records included two commit-attributed results, one bookkeeping result and one
commit-observed result. In this shared checkout, observed commits during a cut cannot establish
that the cut wake made progress; its task outcome remains UNKNOWN. Keep `route-burn` as a full-slot
occupancy signal, not a task-progress classifier, until per-wake outcome evidence can distinguish
the wake's work from concurrent commits.

`route-burn` pairs each cut wake ID with that wake's `.work.json` record. Its cause detail reports
how many records pass its minimum shape check: a JSON object with the required fields, and list
values for `artifacts`, `commits_attributed` and `check_latencies`. This is not full schema
validation: a claim is counted when `claimed_result` is non-null, and a commit-observed record when
`classification` equals `commit-observed`. Missing, unreadable or minimum-shape-invalid records stay
outside the readable count; zero recorded outputs does not establish that the wake made no progress
between checkpoints. `commits_observed` are not counted as attributed work.

`wake-wait-stall` reads a bounded tail of the retained stream, not only `wait` tool events: a hard-cap wake cut during a foreground `bash sleep` that
was still pending or aborted is reported too, naming the sleep command and its stated intent. A sleep that finished, and other foreground commands,
stay GREEN. This is how a wake that spent its slot polling a fence shows up; the named command and intent point to the cause, not just a job list.
When the still-running job itself invokes `mishe yield`, the line also says the wake
backgrounded its own yield and to run it in the foreground as the last action; an
ordinary shell job keeps the plain message.
`wake-preselect-wait` measures the gap between a wake key's epoch (the admission
clock: CLI start for an immediate admission, refreshed to admission time after a
real hold or dispatch-slot wait) and its first routing-ledger `select`. That gap
covers the later slot claim and routing delay, spent before any engine time, but
the ledger has no event that splits the two. The wait before admission, excluded
from the key-to-select gap by that clock refresh, is reported beside it from the
work record's request clock (`requested_at`, or historical `started_at`):
key epoch minus request clock, clamped at zero. Measured 2026-12-23 19:32Z over
375 paired wakes: key-to-select p50 2 s, p90 6 s, while request-to-admission was
p50 0 s, p90 1503 s, max 3100 s, 159 waited at least 300 s (records written before
the clock refresh kept the request clock in `started_at`; records between the
refresh and `requested_at` read 0 there). Over the recent 800
paired wakes at 2026-12-12 the key-to-select gap was p50 59 s and p90 514 s (181 at least 300 s, 13
at least 900 s). In that sample, select-to-outcome minus engine time was
about zero. This point-in-time result does not establish that post-select
delay is generally negligible; the 2026-12-18 sample below shows long
post-select spans too. The detector runs every 600 s over
paired wakes (first `select` with a matching outcome) in the last 24 hours: GREEN
when p90 is under 300 s, under a quarter of the last 100 paired waited at least
300 s and none waited 900 s; AMBER (exit 1, which reads GREEN on the bus) at that
measured baseline tail; RED only on worsening past it — any wait at least 1800 s,
p90 at least 900 s, or a tenth of the last 100 paired waiting at least 900 s;
UNKNOWN when the ledger cannot be read or fewer than 20 paired wakes fall in the
window. Its detail reports post-select duration (outcome minus first select)
by whether at least `slot_max - 1` other paired selected spans were active at
this wake's first select. The supervisor claims a slot before routing selects,
so this means all other configured slots are represented; the former `>
slot_max` band described an impossible normal load. On 2026-12-18 12:45Z, 335
paired wakes showed pre-select p50 282 s in that band (115 wakes) against 2 s
below it (220), and post-select p50 508 s against 391 s. The checker separately
reports a cap breach only when more than `slot_max` shared-slot selected spans are
known to cover the same whole ledger second; the interactive `speaker` spans are excluded
because that role holds a dedicated priority lane outside the shared cap. It also reports
release batch shape: per delivered release, how many wake starts it produced (mean and max) and
how many selected within 60 s, queued longer, or waited at least 300 s, showing when a release's
batch exceeds the `slot_max` cap. The peak was 5
of 5, with no proved breach; 26 selected wakes had no usable outcome, so their end and
occupancy remain UNKNOWN and they were excluded.
The 2026-12-18 key-span peak of 13 (keys then carried the CLI startup clock, so the spans
included queued starts) described concurrent starts, not running minds. The detector was RED on existing
wait-tail thresholds (p90 935 s, 16% of the last 100 waited at least 900 s,
maximum 2377 s). These occupancy details do not change the verdict thresholds
or identify the cause of long waits.
The detail also reports the mean number of selected wakes running at once over the
window (2.49 of the cap 5 at 2026-12-18 16:18Z): the overlap integral of the closed
select spans divided by the window, a lower bound on slot use. That is a clock
average, so a mean below the cap does not by itself show serialization: the line that
answers the tail's question is the one below it, occupancy 30 s before a long wait's
select. At 2026-12-18 20:29Z the clock mean was 2.79 of 5, that band's p50 was 5 of 5
(a short wait's p50 there is 0), and 41 of 106 long waits still had a slot open at
their own band instant. Both lines are reporting only.
The long-wait split goes further: for each wait of 300 s or more it checks whether
every slot was held at some instant between the wake's key epoch and its first select.
At 2026-12-18 16:54Z, 31 of 99 long waits never saw a full slot set (p50 540 s) while
68 did (p50 713 s): a third of the tail waited while a slot was free, so neither slot
saturation nor the pressure cap explains it alone. Both counts are lower bounds over
closed select spans only, and the line is reporting only.
The detail also splits starts by whether the key epoch falls within 120 s of a
delivered promotion's hold release (`work/releases` `delivered_at`). A promotion
writes its hold at promotion start, before the release check runs, fencing new wakes
with the `hold` file; the check runs without the dispatch lock, so a wake triggered
during the check cannot take a slot and extend the later activation wait, and a check
failure releases the hold and resumes owed wakes. On 2026-12-19 (489 paired wakes,
137 long waits) 189 starts and 48 long waits fell in the 120 s after a release; burst
starts read p50 23 s, p90 817 s against other starts p50 85 s, p90 883 s. The
line is reporting only.
The detail also splits long waits by whether the key-epoch-to-select interval
overlaps a delivered promotion's promotion hold (`lock_wait.hold_started_at` to
`delivered_at`). A start skipped by a hold returns before any select row, so its
delay shows in `wake-starvation`'s pending-replay age instead, and the overlap
split is the direct measurement of the fence in this tail.
0 of 107 long waits overlapped a hold, and the 47 never-full waits all ended
within 5 s of a span end: the never-full tail is not the promotion fence, and
hidden holders missing from the paired select spans (the occupancy lower bound)
are the consistent explanation, not a quiet-lock queue stall. Reporting only.
The detail's `promotion hold phase split` line splits each delivered promotion's
fence into the check stage (`created_at` to `waiting_since`; since 2027-01-01 that span
includes the host check-slot wait, which `delivery-time` reports separately as
`slot_wait`), the activation drain-wait for running wakes to release the dispatch lock
(`waiting_since` to `lock_wait.acquired_at`), and activation (`acquired_at` to
`delivered_at`), and counts releases whose fence began at promotion start. On 2026-12-23 23:55Z over
75 delivered releases: check p50 252 s, drain-wait p50 595 s, activation p50
45 s, fence began at promotion start for 75 of 75. Hold coverage was 85% of the
last 24 h (75 windows, p50 906 s). The drain-wait, not the check, is the larger
share; policy on hold frequency stays with delivery. Reporting only.
The same detail's `request-to-admission wait by promotion hold overlap` line
splits the admission wait (request clock to key epoch) by whether it overlaps a
delivered promotion's hold (`lock_wait.hold_started_at` to `delivered_at`), and
`promotion hold coverage` gives the share of the trailing 24 h covered by holds.
Measured 2026-12-23 23:36Z: every request-to-admission wait of 300 s or more in
the last 24 h overlapped a hold (187 of 187; the other 202 waited 0 s), and over
the 3.3 h of explicit `requested_at` records 43 of 45 long waits overlapped a
hold for 80-98% of the wait; holds covered 85% of the wall clock (76 windows,
p50 14.7 min, p50 gap 107 s). A start requested during a hold waits in place
until the release; a queued or hold-waiting start holds no shared dispatch
lock, so the drain is kept alive only by wakes already holding a slot. The
hold, not the pre-select gap, is the standing pre-engine wait. Reporting only.
A second admission line, `request-to-admission long waits (300 s+)`, takes the
same 300 s+ waits and splits them by whether they overlapped a delivered
promotion hold, then splits the outside-hold waits by whether every shared
dispatch slot was held at some instant during the wait (closed select spans
only, a lower bound, so `never full` can overstate free slots; with no
readable delivered hold window the line says `hold overlap unavailable`).
Measured 2026-12-26 09:55Z over the last 24 h: 249 long waits (p50 451 s over
425 paired wakes), 78 inside a hold, 162 outside a hold with all 5 shared
slots held at some instant, and 9 outside a hold never full. The hold overlap
explains the fenced group; the larger outside group is the slot-cap queue, and
the 9 remain a lower bound because missing outcome rows are not counted.
Because "held at some instant" can be brief, the same line also reports the
outside-hold full-set duration fraction across each wait — the share of the
wait during which closed select spans hold every shared slot (same lower
bound): its p50 and the count full for at least 90% of the wait. At
2026-12-27 02:00Z, 92 of 151 outside-hold long waits were full for at least
90% of the wait (p50 0.98), only 7 under 25%, so the instant test alone hid a
continuously binding cap.
The slot-cap reading above compares occupancy only with the configured slot count, so a
wait under host pressure reads as free capacity even when the single effective slot is
held: `wake.py` caps shared concurrency at 1 while `plant-cpu-throttle` or
`host-load-headroom` is not a fresh GREEN reading, and for 180 s after it clears. The
`host-pressure cap overlap` line derives merged pressure windows from
`signals/edges.jsonl` (a non-GREEN edge through the next GREEN edge plus the 180 s
recovery) plus the latest start-ledger recovery marker (wake.py also anchors recovery at
the last pressure-mode start and reopens it for 180 s when a wake admitted to its slot
under pressure finishes after the window lapsed; a unit that entered while pressure held
but waited for its slot until the host cleared is admitted healthy and does not extend
recovery; earlier reopenings are not retained). Edge
rows are a lower bound because a stale or missing reading emits no edge, and an
unreadable edge log reads UNKNOWN. The line reports how many outside-hold long waits
overlap a pressure window and whether a shared slot was held during the overlap, and
splits the never-full-at-`slot_max` waits by side. At 2026-12-27 03:35Z, 34 of 151
outside-hold long waits overlapped a pressure window (p50 663 s), a shared slot was held
during the overlap for 34 of 34, and 5 of the 6 never-full-at-cap-5 waits overlapped
pressure; only 1 was never full outside pressure.
Reporting only; no verdict threshold changes.

Raising the slot count or a per-model cap is a scheduler decision;
this signal only keeps the tail visible until that decision is evidence-based.

When the retained routing ledger has a malformed row, `wake-waste` reports UNKNOWN
unless there is a confirmed discard. A confirmed discard stays RED and the output
also reports how many ledger rows could not be read.

`wake-waste` identifies the set of discarded wakes currently in its two-hour window.
Its declared event names the newest discard: a new arrival creates a new edge while an older
discard aging out leaves the event alone even though the count falls. When the newest discard
ages out, no confirmed incident remains and the reading goes GREEN.
A lower count can still hide an unclassified arrival; compare the ledger and producer journal
before treating a falling count as recovery.

A RED line may end with
`; fleet 24 h: N timeout/no-yield row(s) across all candidates (Nx class, ...; hand-back: N receipted, N not)`,
with `, N retried and settled` appended to the hand-back split when any receiptless row was settled
by its retry.
That suffix is a raw ledger tally: every timeout, `terminated` and every non-yielded outcome
whose text starts with `no yield`, in the last 24 hours across all keys, with no work-evidence
filter. So a row it counts can be a
short no-yield stream the two-hour reading (and the per-key recurrence note) rightly ignores.
The `; no-yield: N known terminal, M other` split separates provider/model/quota stops
(raw provider HTTP errors, a withdrawn model, a spent Codex or rate-limited account) that the
router already cooled from unexplained lost hand-backs; read the total as an upper bound on
losses, not a loss count. Its use is breadth: a
day of timeouts spread over several keys stays visible even when no single key reaches the two-loss line.
The `hand-back` split counts timeout rows whose wake left a yield receipt stamped at or before the row
(the same receipt test as the two-hour reading) against those that did not, so a cap that was cut after
the work was committed reads differently from one that lost its hand-back. `retried and settled` counts
the rest of the receiptless rows whose wake key has a later `yielded` row: the retry settled the wake, and
the receipt, stamped by the retry, is not this row's. A receiptless row can still have committed, but
the work record's commit range is shared with other wakes and is no evidence of it (2026-12-23: the
line read "0 receipted, 6 not"; one of the six, novice at 09:46:13Z, yielded at 09:48:27Z on its
retry, and the other five hard caps had 0 commits attributed to them). It decides nothing either: the
split is output only, and the exit code and the two-hour incident reading do not change.

A guard or cgroup kill suppresses the outcome row as well as the yield receipt, so a killed wake leaves
only its `work-start` file and ledger `select` event. `wake-waste` now also reads those select-only starts:
a selected wake older than 40 minutes and no more than 24 hours old with no outcome row and no yield
receipt is a RED discard, named with its role and wake key, and with the containment-guard trip reason when
its archive covers the wake (otherwise `guard archive absent or unreadable`). It is not counted when the
role's next wake already reconciled it: the unit journal carries `wake <role>: reconciled (reconciled by
<key>)` and that wake's prompt names this lost key under `## RECONCILE FIRST`. A killed start that was
itself a reconcile attempt is the same case from the other side: its prompt names the earlier open-record
key, its own key never entered the dispatch record, and the next wake's prompt names that earlier key rather
than the attempt's, so the check also clears the attempt once that earlier key is reconciled. Either missing
or unreadable evidence leaves it counted (fail closed, not GREEN on a guess). Retention is 24 hours, matching
the recurrence window, because a guard kill leaves no outcome row to resolve the start: before 2026-12-23
the 2 h window let the four wakes killed at 03:17Z age out to GREEN at 05:22Z while still unreconciled
(the same two-hour window and GREEN-on-expiry rule described above still govern ordinary discarded wakes,
not select-only starts). This also covers the 2026-12-17 guard-kill cluster (78 starts with select rows
only). A wake with an outcome row,
a yield receipt, a `work` record (`.work.json` — it reported and exited without yielding, e.g. a wait
for an unavailable model, so it was not killed mid-run), younger than 40 minutes, or whose role still runs
is not reported here: a wake cut at the 4200 s hard cap has no outcome row for up to 70 minutes, so the
check also treats a role whose dispatch record reads `started`/`unknown`, or whose `.dispatch.run-<role>`
lock is held, as still running, and an unreadable record or lock as no evidence of a kill (2026-12-22
15:40Z: a genome wake that settled normally at 15:49Z was named killed while it ran). That skip is
bounded by the wake's own attempt ceiling (the select row's `ceiling_s`, else the 4200 s horizon) plus
120 s settle slack: past it the wake cannot still be running, and the dispatch record or run lock may
belong to a later wake of the same role. A `started` record naming a different wake key likewise does
not hide this start (2026-12-23: pub's 17:19Z select-only start read 4 or 5 depending on whether the
next pub wake was running). The 40 minutes are
counted from the ledger's `select` event, the moment the wake took its dispatch slot, not from the
`work-start` record's clocks: `started_at` is the admission clock the wake key was minted from
(refreshed to admission time after a real hold or queue wait), and `requested_at` is the CLI-start
request clock, which can precede the run by much more than half an hour (historical records kept
that clock in `started_at`: over 10,888 paired starts, median 3 s, p90 394 s, max
54 min; 2026-12-22: started_at 14:56:54Z, select 15:25:15Z) and age a live wake past the bound.

The RED message names a cause for each timeout or discard:

- `timeout after yield receipt` identifies a router timeout row whose retained yield receipt,
  stamped at or before the row, proves the hand-back settled before the engine was cut (a receipt
  stamped after the row belongs to the retry the timeout started under the same key, so such a row
  keeps its real cut class, e.g. `no first output`). A receipt inside the 60-second retry slack is
  also the retry's, not the cut's, when a later `yielded` row for the same wake names that retry in
  `retried_timeouts` (2027-01-01 19:35Z senses: the first-output cut fell through to claude and
  yielded 50 s later).
- `hard cap` (the recorded cap).
- `silent stall` (a childless engine silent for 600 seconds before its soft deadline, or 120 seconds
  once its calls are flagged as a loop, named `silent stall (tool loop)` when the ledger's reason
  carries the `(tool loop)` flag so a model loop is not read as a provider hang, plus the stream's
  call count, dominant repeat count and flag call index).
- `no output` (the idle-gap watchdog past the deadline, after 300 seconds or 120 seconds for a
  flagged loop).
- `context overflow` (a wake on a local engine whose estimated prompt exceeds the context window,
  named from the upstream `exceeds the available context size` error).
- `timeout` (another timeout).
- `unit stopped (SIGTERM)` (a `terminated` row the router wrote when systemd stopped the unit at
  `TimeoutStartSec` or shutdown).
- `no yield` (work evidence but no yield).

A timeout with a yield receipt remains a separate retained incident class so its recurrence can be
counted; it does not mean the work was discarded. These say which boundary ended the engine, not why
it went quiet; read the wake's work record and stream for that.

A `hard cap` cause is refined the same way when the retained stream's newest report
for some background job is still `running`: the cause reads `hard cap over a live job
(<job> still running)`. That is the bound working over live work, not a hung engine,
and names the job without opening the transcript; it names what held the cap, not
that waiting on the job was productive (2026-12-24: a wake backgrounded a job, polled
`wait` 1717 times while output stayed flat, and the cap still lost its hand-back).
"Newest report" is per job, not the
last line that mentioned one: a wait heartbeat reports a job under `details.jobs[].id`,
and a finished job is later cleared by the wait's final `tool_execution_end` snapshot
or by the `async-result` message that delivers its output (`details.jobs[].jobId`, with
no status, so it counts as completed). A job whose last heartbeat said running but
whose notice had already arrived is finished, and keeping its old heartbeat would
defer the cut on a job that ended (2026-12-15 rust-plan bg_2, 172 s after its
completion). An end snapshot that still lists another job running keeps that claim.
With no running job in the stream, the ledger's own `idle_s`
(seconds since the output last grew) refines the cap: `hard cap busy at cutoff
(idle <n>s)` when the output was still growing, or within a normal turn gap —
under 30 s, six 5 s poll samples, against a measured median 20 s gap between
counted progress lines; the idle seconds are always printed
([How a turn is started, bounded and closed](reference-turns.md)) — and
`hard cap after <n>s of silence` when the output had stopped for that long or more.
The 300 s watchdog idle gap is not the boundary: a run that went quiet 84 s before
the cap was no longer producing, even though the watchdog had not yet cut it.
When the idle gap is 30 s or more and the stream's bounded tail still has a tool
call open at the cut — an OMP `tool_execution_start` with no matching
`tool_execution_end` — the cause reads `hard cap over an open <tool> call
(idle <n>s)` instead: the output stopped because the tool had not returned, not
because the model went silent (2026-12-27 01:45Z genome was 70.5 s into a bash
call at its 2100 s cap while host memory pressure made the cap's own `ps` read
time out). When no tool call is open and the retained stream's last structural
event is `turn_start`, the cause reads `hard cap waiting on a model turn
(idle <n>s)` instead: the engine was waiting for the provider's next response,
not stopped long before the ceiling (2027-01-01 09:01Z rust-plan: 42.1 s on a
slow free model right after a `turn_start`, previously worded as `after 42.1s
of silence`). It names the evidence, not whether the provider was slow or
stalled. A call that has returned, a stream ending at `turn_end`, or a missing
or unreadable tail keeps the silence shape.
When the named running job's own command label is a `mishe yield` invocation
(2026-12-21 00:26Z rust-plan, bg_12 running `bin/mishe wall write ... && bin/mishe
yield --result changed`), the cause instead reads `hard cap over a backgrounded
yield (<job> still running; the yield never settled)`: the bash tool moved the
wake's own hand-back into the background and the engine was cut while the model
polled `wait` for it, so the cap is a lost yield, not live work.
A row from before the router recorded `idle_s`, or with no readable value,
keeps the plain `hard cap` class. The same rules cover a `soft deadline` cut:
its live-job and backgrounded-yield causes start with `soft deadline`, and its
idle shapes use `deadline` instead of `hard cap` (for example `deadline busy at
cutoff`, `deadline over an open <tool> call`, or `deadline waiting on a model
turn`).

When a no-yield stream's last readable event in the bounded tail is the engine's normal end marker
and no terminal provider error was named, the cause is `no yield: engine ended its turn cleanly,
model never yielded` (or, when the turn's trailing calls were three or more consecutive
schema-rejected ones, `... after N consecutive schema-rejected tool calls`). This distinguishes a
completed turn that omitted the hand-back from a run cut by timeout, crash or provider error. If the
tail is unavailable or ends before the marker, the detector leaves the cause unlabelled; it does not
infer a clean end from earlier activity.

A `no yield` discard on an OMP candidate is refined further when the retained stream shows the
model writing a tool invocation as prose instead of calling it: the cause reads
`no yield: tool call written as prose (...)` and quotes the offending text. The 2026-12-03 22:46Z
health wake ended with an assistant text block spelling a `read` tool invocation as prose
(`read <word>{"path": ".../walls/health.md", ...}`, the exact word is not recorded here)
after twelve completed tools: the engine saw a finished turn with no yield to run, and the
discard previously read as a bare `no yield` with no cause. Structured tool calls are never read
as prose, so the class names this shape only.

The host containment guard's stop is named too: when it trips it writes `cgroup.kill` into
`mishe-plants.slice`, so every wake in the slice dies at once and none can write a yield or even an
outcome row. A `no yield` discard whose attempt window contains a trip archive
(`/var/lib/mishe-containment/tripped-*.json`, or the `emergency` latch) reads
`no yield: plant stopped by the containment guard (<reason>)`, with the reason the archive recorded
The window runs from the wake's work start minus two minutes of settling slack to the wake's ended
time (the outcome row's timestamp) plus the same slack, so a containment trip after the outcome
cannot have caused it — the 2026-12-26 06:23Z sentinel-restart trip sat 66 min after the docs 05:17Z
no-yield outcome and no longer overwrites that malformed-tool-call cause. For a select-only start
with no outcome row the window runs to work start plus the 4200 s site horizon plus slack; an older
trip is never borrowed. A missing, unreadable or untimestamped archive leaves the cause unclassified
rather than guessed.

For each candidate the message also carries every distinct router cool-off recorded in the
window when the ledger has them, in arrival order: the cool-off scope (`role`, `all` roles,
`account`, or `none` for a locally slow first-output cut that wrote no cool-off), duration in
seconds, repeat count and the UTC end time (`until HH:MMZ`) for each. Read the scopes rather than inferring
one from the cause: a role-only cool leaves that candidate selectable by another role, while an
all-role cool holds it for everyone — and a newest global cool does not hide earlier role-only
cools in the same window (2026-12-15: on subq-savant two role-scoped hard caps were followed by
one global no-yield cool, which read as "cooled all roles" alone until every distinct cool-off
was named).
A first timeout of a wake whose engine stayed alive and produced output is recorded `role`; a first-output cut (no output at
the bound) or a silent stall is recorded `all` from the first occurrence, and a repeat, and an exit
without a yield, also cool the candidate for every role, with the wait doubled on repeats up to
four windows. A first-output cut whose recorded local startup time reached half the 120 s bound
is recorded `scope: "none"` with `local_startup: true` and no cool-off: the provider never got
half the budget, so the cut is not provider-silence evidence.
A no-yield outcome now records `scope: "all"` (the router cools the key globally), along with the
duration and repeat count; the cooled key is in `SITE_HOME/engine/routing-state.json`.
The note describes what the router recorded, not proof that the model is healthy when the wait ends.

Beside that note each candidate also carries its losses over 24 h when there was more than one,
with the breakdown by cause class: `14 loss(es) of 96 outcome(s) in 24 h across 8 role(s);
classes: 8x no first output, 4x hard cap, 2x no yield`. The class breakdown tells a repeating
single cause from a scatter of unrelated cuts; the outcome total tells a burst from a bad
candidate. The router's repeat count is one candidate's failures inside its
window: the no-yield cut count is kept while the cool-off it bought is running or a cut
inside six hours (`CUT_HISTORY_S`) is recorded, and a yield does not clear it (only the
role's rate-limit backoff and cool-offs written before the wake started clear on a yield);
a role-scoped rate-limit count expires with the jittered wait it bought (`rate_limit_expiry` in
`routing-state.json`), so a refusal after its full wait is a new attempt, not a repeat at the
cap, while a shared free route's count is kept under the candidate key across roles for six
hours (`SHARED_RATE_LIMIT_HISTORY_S`), so its refusals escalate even after the wait
(see [engine routing](engine-routing.md)) — so on 2026-12-13 the
muse-ember free candidate showed `repeat 1` on every row while it had lost 8 first-output wakes
across 7 roles in a day, each cooled for that role only then (since 2026-12-13 a first-output cut
cools globally on the first occurrence). The longer count is read from the same
ledger rows with the same loss test as the two-hour window; it adds context and does not change
the RED decision.

Recover the last investigated RED sample and its UTC time from the producer journal.
Each run replaces the detail file, so use the journal for earlier samples.

```sh
journalctl --user -u mishe-producer-wake-waste.service --since '3 hours ago' \
  --grep 'wake-waste: exit=2 detail=' -o short-iso-precise --no-pager
```

Check for newer `outcome` rows in the current two-hour window of
`engine/routing-ledger.jsonl`. A timeout confirms a discard. A wake without a yield
qualifies with at least 1 MB of retained output, or with a completed tool recorded by
OMP or Codex. Recheck any outcome the prior sample listed as unclassified if its
stream is now available.

The `house` window shows the prediction log's scoreboard (`tools/house_view.py`, refreshed each minute). Its
`LIVE` table counts only forecasts written before their hour; the `REPLAY` table is a retrospective walk-forward
over stored history and is never mixed into it. A scoreboard older than 45 minutes prints `STALE`; a missing one
prints `UNKNOWN` (exit 3). The `house-predictions` duty (`duties.json`, every 900 s, resolver senses) writes it.
The renderer reads the terminal height on each refresh and leaves a row for its final newline, which
keeps the header and freshness summary in view at the wide pane's 170-column layout. The cut notice
reports when the visible frame ends before `REPLAY`. Redirected output uses the 41-row cap.

Two words in that window need no machinery to read. `hash chain OK` means every stored forecast line still
carries the hash of the line before it; `hash chain BROKEN at line N` means line N was edited or removed after
it was written. `unobserved` counts forecasts whose hour was not measured; they are never counted as a zero error.
For a motion target, a pre-fix all-dim hour (no `dim_pairs` key, `luma_max` below 20) is also unmeasured:
the house window draws it as `·` / UNKNOWN, never as stillness.

The `budget` window runs `operator/budget/budget_pane.sh` (site-local, under `SITE_HOME`), a loop that calls
`budget_view.py` every 20 s and clears the screen between frames, so the registry's
command and the table's tool name the same view.

The health window's `VERDICT` line is never trimmed by the window fit, and it carries the
signal totals beside the verdict word so a crowded `SIGNALS` block cannot hide a count:
`Why:` names how many signals are GREEN of how many registered (for example `79 of 85
signal(s) GREEN`), plus a count for every other state that appeared — `2 signal(s) RED`,
`N signal(s) UNKNOWN (not measured, not GREEN)`, `N signal(s) STALE (last value too old,
not GREEN)`, `N signal(s) INFO (descriptive, not GREEN)` and `N signal(s) OTHER
(unrecognised state)` — and repeats the `accounted:` line when the pass printed one.
Only a zero count is left out. These counts are the pass's own classification of the
registered signals, not a freshness verdict on its own: an INFO or OTHER signal is not a
RED one, and the GREEN share says nothing about whether any given reading is current.

The `senses` window's `LISTENER` line reports the audio listener process from its own heartbeat,
not from the audio log. A fresh heartbeat names the process state and coverage (live pane,
2026-11-20 17:19Z: `LISTENER: LISTENING, coverage GREEN (heartbeat 7s old)`). When the status carries
`passed_1h`/`text_share_passed`, the line appends the transcriber's yield over the segments that
passed the energy gate and were sent to transcription — `; text in N of M gate-passed segments
(P%)`, or `; nothing passed the energy gate in the last hour` when none did. When the status also
carries `loud_1h`/`text_loud_1h` (gate-passed at RMS>=800), it appends `; text in N of M loud
(RMS>=800) segments`: a 0% share over floor noise alone (300-800 RMS) is a quiet room, not a
judgement on the transcriber. When it also carries `very_loud_1h`/`text_very_loud_1h`
(the RMS>=3400 subset of loud) and that count reaches ten, it appends
`, including N of M very loud (RMS>=3400)` to the loud clause: post-restart
very-loud rows are a separate regime (0 text in 72 on 2026-12-14 19h) whose text
cannot judge the transcriber, so lumping them into the loud denominator would
dilute it. A missing very-loud count, or one below ten, adds nothing — "0 of 1"
at night is noise, not evidence. A status predating
those keys falls back to the analysed denominator — `; text in N of M analysed segments (P%)`, or
`; nothing analysed in the last hour` when the window is empty — and a status predating both adds
nothing. The gate-passed denominator separates a quiet room (nothing passed) from a dead
transcriber (passed segments, no text), which the analysed denominator mixes together, so GREEN
coverage with a silent transcriber does not read healthy. A fresh heartbeat in `SUSPENDED`
state reads `UNKNOWN` when its `suspend_cause` is `household_stop` (“suspended by a household
stop”) or absent in an older snapshot (“suspended”); a speaking-lock pause (`suspend_cause`
`speaking`) still reports the hour's coverage, labelled `SUSPENDED (paused while Mishe spoke)`.
Any other non-listening state reads `UNKNOWN`. A missing, malformed
or more than two minutes old heartbeat reads `UNKNOWN` with the reason. Read that line separately
from the `SOUND` rows below it: a stale sound row can mean a dead microphone or a listener that
never started, and the `LISTENER` line tells the two apart. It carries derived state only, never
audio content.

The `MOUTH` line under `SOUND, VOICE, SENSOR FEEDS` is the `household-mouth` signal's own
reading: GREEN when a line played on the speaker in the last 15 minutes while the speaker path
read GREEN, unless the newest line in the window carries `profile_why` (the wideband profile could
not be set, so the line may have played narrowband and the check reads UNKNOWN, not GREEN);
RED when the newest outcome in the retained log is a failed line
(`spoken-failed`/`ack-failed`, naming its cause), however old until a newer line plays,
when a line played on the speaker while the speaker path read RED, when a line went out only
on the Note3 fallback while the speaker path read RED, or when the fallback fired while the
speaker path read GREEN, and UNKNOWN otherwise. With no line in the
15-minute window the check also reads the day's `text-around-us` transcript by epoch stamp.
Only a row whose text calls Mishe (the call watcher's wake-word rule) counts as talk: the
listener transcribes every sound, so background speech and noise do not. If such a call was
heard in the window, the reason says the room was heard at a UTC time and nothing was spoken
back, and asks for the call path (listener to call watcher to mouth) to be checked. When the
call watcher logged a `wake-speaker` entry for that heard call, the reason instead names that
entry: the call reached the speaker mind. Inside the 660-second reply grace window it says no
line yet, because an answer can take several minutes (observed up to about 10 minutes after a
call), and after the window it says no line followed after the reply window, not a call-path
fault; when the watcher logged a `silent` decision for that heard call, the reason names the
chosen intent and says it was a judged silence, not a call-path fault; the verdict stays
UNKNOWN either way. A quiet room
with no call in the window is UNKNOWN because nothing was spoken for the check to judge; the
check's reason says so (`quiet room, nothing to judge, not a fault`), so quiet is not shown as
a broken speaker. When the last line (now
outside the window) carried a `profile_why`, the reason also names that wideband-profile failure
and says the line may have played narrowband, so a quiet later window does not hide it. A missing
or unreadable transcript reads as no call, not as a call-path fault. The line is kept when the sound
block is shrunk to fit the pane. See [the household audio listener](reference-audio-listener.md)
for the full mouth rule.

When the heartbeat is stale and a recorded guard trip falls inside the gap, a second line names
its time and reason (`listener gap: containment trip 23:29Z (...); guard owner`). It is a validity
clue, not a permission: the guard stays human-only, and the restart of an already-enabled listener
follows the standing approval. A trip outside the gap, or unreadable trip records, produces no line.

The `units-after-trip` duty also recovers this case without a mind waiting for the next wake: while
the guard latch is clear, an enabled unit in the containment's stopped subtrees whose latest start
was skipped by that latch is started once after a 120-second grace, and a unit whose restarts the
kill sweep took down to the start limit is reset-failed, then started once. The start limit is
read from the journal's refusal line ("Start request repeated too quickly" after the kills), not
only from the unit's `Result`: systemd keeps the killed run's `Result=signal` when the next start
is refused (observed 2026-12-23: `light-cycle-monitor` was killed six times by the 03:17Z trip
sweep, the seventh start was refused, `Result` stayed `signal`, and the unit stayed failed 70 min
until a mind reset it). Repeated kills without a refusal (an OOM or crash loop) are not revived.
Its own containment drop-in carries the same `guard.py admit %n` `ExecCondition=` the `mishe-*` units
get from `mishe-.service.d`: systemd 255 does not re-check unit `ConditionPathExists=` on an
automatic `Restart=`, so without the `ExecCondition` the monitor churned six KILLs into the start
limit again on the 2026-12-31 12:57Z trip; with it the auto-restart is skipped cleanly (`Skipped due
to 'exec-condition'`, preceded by the trip-sweep kill) and this check revives it after rearm.
The stopped subtrees are the cgroups the guard kills on a trip (`mishe-plants.slice` and
`mishe-repair.slice`, from the containment's stop list): a unit belongs when its slice is one of
those or sits under one — for example `mishe-note3-sampler` in `mishe-plants-android.slice`, a
descendant of `mishe-plants.slice` even though its name does not contain the stopped name. A
sibling plant's slices (for example `gk-plants.slice`) are not watched. Ilya's standing "enable"
grant covers the listener restart; the guard itself remains untouched. A unit stopped without a
containment skip or sweep is not revived, so an explicit stop still wins.
A one-shot unit with `Restart=no` is never restarted by systemd after a kill: when the sweep
killed it mid-run it stays failed with `Result=signal` and has neither a latch skip nor a start
limit to see. It is revived once as well, but only when its kill timestamp falls in the sweep
window of a recorded trip (60 seconds before to 30 seconds after the archive stamp), so an
unrelated kill such as the OOM killer or a manual stop is left alone.
A `Restart=on-failure` or `always` unit can also settle after the trip kill with `Result=signal`,
inactive and no latch-skip line (the guard's stop transaction stops it). It is revived once as
well, but only when its latest kill timestamp falls inside a recorded trip's sweep window; a clean
stop, a later start or an old kill stays untouched.
The journal rotates (about a week), so an old trip's skip line can be gone while the unit is still
dead: observed 2026-12-22, `light-cycle-monitor.service` died at 15:06Z inside the 15:04-15:23Z
explicit-stop trip, its journal was empty, and the check read it as clean for six days. When the
journal has no entries at all for an enabled `Restart=always` unit in the stopped subtrees, its
`ExecMainExitTimestamp` falling inside a recorded trip's latch-held interval (archive write to
clear) is the corroboration instead; a unit with journal evidence still follows the rules above,
so a clean stop still wins.
Every run also names the most recent containment trip — its age and reason,
read read-only from the live latch and the `tripped-*.json` archives in
`/var/lib/mishe-containment` (malformed records skipped, future stamps
ignored) — so a trip is not invisible once its latch is cleared. For a
generic `external sentinel missing/stale/failed` trip from the last day it
also reads `mishe-containment-check.service` in the system journal from 5
min before to 1 min after the archive stamp and states how many start
timeouts it hit (a host stall starved the check and the 20 s sentinel aged
out), says none occurred when the journal covers the window, or marks the
evidence unavailable when the journal rotated past it (an empty window alone
is not rotation: the check probes the newest entry at or before the window
start, so a quiet host reads as covered and only a window with nothing left
behind it is marked unavailable). It also reads the sentinel's own
`mishe-containment.service` runuser session lines in the same window: a loop
gap at or above the 20 s `MAX_AGE` appends `sentinel loop gap N s across the
trip (status aged past MAX_AGE 20s)`, naming a sentinel loop stall while it
held the transition lock (observed 2026-12-31 12:57Z: 24.9 s gap, no check
start timeout, emergency reason `transition lock wedged`), so the note never
implies the check starved when it did not. That past-trip
attribution does not change the check's exit code: a trip is a fact to read,
not a fault this check judges.

Every run also prints the sentinel's pre-trip margin from the last hour:
the current status age, the longest gap between sentinel loop samples
against the 20 s `MAX_AGE`, and the `mishe-containment-check.service` start
timeout count (`sentinel margin: ...`, read-only; unreadable margin evidence
prints `UNKNOWN` and never alerts). With the latch absent, a check-unit
start timeout or a loop gap of 15 s or more inside the last 10 minutes, and
no containment trip in that same window, exits the check RED
(`sentinel at risk: ...`) naming the margin, so Health sees the shrinking
margin before the next trip kills live wakes (the 2026-12-23 03:17Z trip
followed loop gaps up to 18.4 s).

The `TEXT AROUND US` section below the sound rows is the one place the senses window shows
transcript text: the last 30 lines of today's private transcript, newest last, each wrapped to the
pane rather than cut. When the pane fits fewer rows than the transcript budget, the further trim
keeps the budget's `not shown to fit the pane` omission note together with the newest real
transcript line above it, when one was shown. It reads
`SITE_HOME/private/text-around-us/YYYY-MM-DD.jsonl` read-only and
copies, logs and keeps nothing itself; the listener's own coverage line sits above it, and below it
the `DIGEST` line prints the `text-around-us-delivery` signal's own reading: `delivered` with the
day's value and its age (`45 s ago` under two minutes, then `N min ago`, `N h ago`), or `UNKNOWN`
with the signal's reason when there is no reading,
it is not OK, or it is unreadable. Nothing is inferred from the store, so a quiet store never reads
as a delivered day. `no transcript yet` means the day file is missing or empty, not a silent
house, and an unreadable file reads `transcript UNKNOWN (unreadable: ...)` rather than an empty
list. The store, its retention and the listener and digest that write and deliver it are
explained in [the mesh overview](mesh.md#signals-and-recovery).

The `NOTE3 sampler` line in the `senses` window counts rows from the local sampler, not receipts
from the phone's body app. When the `household-phones` detail says that body-app stream is silent,
the line prints that reason beside the raw sample age; an unreadable detail reads `body app validity
UNKNOWN` instead of implying live sensing. Fresh raw light in this line is not verified lux: the same
detail marks the lux channel unverified and says the raw values come from the sampler only. The
separate discovery reading `sense.space.light.adb-sampler` reports channel 0 as verified lux only
inside the calibrated 0-14 lux band (bound 0.2 lux); outside the band, and when a fresh time-paired
body-app sample disagrees by more than 0.5 lux outside a named transition pair, it stays UNKNOWN with
a named reason (see [Household features](household-features.md)). The line names what was sampled; it
claims no presence or live phone link.

The `phone bodies` line answers the joint question the two separate rows leave open: how many
phones can supply a current body reading. A note3 collector row marked `ok` is a sampler reading,
not a body-app receipt; it counts only when the detail says its body app is live. Redmi10 counts
when its detail says `ok`. The trailing percentage is Redmi10's fresh-row share over 24 hours of
collector rows, the same population as the seven-day stability line. When Redmi10 has a non-ok run
inside the last seven days, the line also names the longest such span (`longest non-ok span at
least … h in 7d`).
so a multi-day phone-vantage outage is visible beside the 24 h base rate instead of looking
like an ordinary hourly dip; the span is a lower bound (first to last row of the run), and when the
run begins at the 7d window's oldest row the line says its onset predates the window. The span is
omitted when the 7d window has no usable rows. This line always prints the span in hours, even past
two days; the map pane's separate `phone outages` line (below) bands a span of 48 h or more to
days instead, so the two lines' units differ. It is a base rate, not a claim about who is home. The line
reads UNKNOWN, with the reason in
parentheses, when the phone detail is missing, malformed or lacks a body entry, when there are no
collector rows, or when none falls in the last 24 hours; it never reads a count from a guess.

The senses window's `redmi10 daily shape` rows draw the Redmi10 freshness rhythm by UTC hour
over all retained rows: each hour is the share of its fresh rows, and the quietest and busiest
hours are named beside it. An hour average spreads a day-long outage thinly, so a down evening
would read as a shallow nightly dip. The shape therefore adds a `whole down days (no fresh row)`
line when past UTC days (today so far is not counted) had rows and none was fresh, giving the
count of such days out of the past days and the latest one as `MM-DD`. The line is absent when
no past day is wholly down, and the shape reads `UNKNOWN (no collector rows)` with no rows.
Unreadable detail or no rows in the window reads `UNKNOWN`, never zero. The second row ends
with `days per hour N-M` — always in range form, even when N=M — over the distinct UTC days
behind each profiled hour, or `days UNKNOWN` when no hour is profiled. When the days differ
it names the first thinnest hour (`HHZ thinnest: D day(s)`), but only when all 24 profiled
hours are counted: an hour with no rows at all could be thinner, so it suppresses the naming
silently (no `(N hour uncounted)` suffix here, unlike the `DAYLIGHT`/`SOUND` clauses below).

The `senses` window's `DAYLIGHT` block can also carry a camera-freshness note beneath the
hourly curves. The hourly curve is a median over all retained days, so a camera that has
delivered no usable frame for hours leaves that history standing and only removes today's
frames; the note says that instead of letting the current hour's retained median read as
today's brightness. When the newest `ok` camera row in at least one room is older than
two hours the block appends `camera: no usable frame for N in at least one room — today's
frames are missing; hourly curve is retained history, not today`, where N is the age of the stalest room.
"No usable frame" covers every cause
(unreachable host, blind lens, near-black frame) and avoids calling an unreachable camera "dark". With no `ok` frame on record at all it
appends `camera: no ok frame on record (curve is UNKNOWN, not dark)`. When some room has a fresh
frame but another room has no `ok` frame at all, it appends `camera: no ok frame on record in at
least one room (that curve is UNKNOWN, not dark)`. The ages come from the newest `ok` frame per
room, and a room with no `ok` row in the retained window is aged from a backwards scan of the
whole log (the same scan the room box uses), so a long outage that pushes every success out of
the window reads as its true age instead of "no ok frame on record"; only a room with no `ok`
row anywhere reads as no frame. The note is omitted only when every room saw a
frame within two hours, so a curve backed by fresh frames in all rooms never carries the warning. The `--once` draw refreshes each camera before it
draws, so the
note reflects the frames on disk at that moment.

A room hour's median counts only frames that carry a usable image: an `ok` row flagged
`dark_flat`, or with mean luma under 4.0, is excluded exactly as a `blind` row is (the same
floor the activity, map and night-prior readers apply). A near-black frame is not a dim room
reading but no image at all, so counting it would let a covered lens or a lights-out night
become an hour's median. The camera-freshness note above still covers the other case: a room
whose frames are usable but old.

Each `DAYLIGHT` room line ends with the depth behind its medians: `days per hour N-M`
(or a single `days per hour N`), the range of distinct UTC days behind the shown hours.
When hours differ it also names the thinnest hour (`HHZ thinnest: D day(s)`, the first
hour at the minimum), because a range alone does not say whether thin hours are one odd
hour or a whole night block: the bedroom's thin hours are 02-05Z (6-11 days at 01:55Z
2026-12-15), not its daytime hours (31-33 days). An
hour is the median of every retained usable `ok` sample for that UTC hour (the
usable-image rule above), so one odd night barely moves it; the count lets a
thin hour read as thin (a bedroom night hour resting on a handful of days is
not as trustworthy as a daytime hour resting on dozens). An hour with no count
rests on no recorded day and is left out of the range, which then ends with
`(N hour uncounted)` instead of a thinnest hour, so the gap stays visible instead of
hiding inside `0-M` and no hour is named thinnest while an unrecorded one could be
thinner. A curve
written before the count existed reads `day depth UNKNOWN (curve has no day count)`, never
an assumed deep curve, and a room with no usable hour reads `days: none`.
Each room line also names the current UTC hour's bin as `this hour HH:00Z median
luma L` (a pooled median over all retained days, not today's reading at that hour),
so a reader can locate "now" on the 00Z..23Z curve and compare it with live readings.
When the current hour has no retained median it says `this hour HH:00Z median luma
UNKNOWN` (a room with no retained hour at all says `no usable hour yet`), rather
than printing another hour's value, and `last hour`/`latest` are not used, so a
pooled bin can never be read as the most recent measurement time.

The `SOUND by UTC hour` row ends with the same depth clause: `days per hour N-M` over
distinct UTC days behind each hour's pooled all-segment median RMS — including the
thinnest-hour naming when hours differ and `(N hour uncounted)` instead when an hour
has no count, exactly as the room lines above — or `day depth UNKNOWN (curve has no day
count)` for a curve written before the count existed.

The silence of the Note3 body app is visible in this pane and in the `household-phones` duty, whose
`covers` states it: the body app has been silent since 2026-10-14 (last receipt 06:13:52Z) and its
receipt-ageing duty was retired 2026-12-22, because the adb sampler supplies
the light, RSSI and link readings instead. The `household-phones`
producer records the silence in its detail; since 1198b6a27 it no longer exits UNKNOWN just
because the body-app stream is silent: the duty is GREEN only when both phones read `ok`, with
the silent body app and the adb sampler reported side by side in the row (the earlier guard,
c665f0a68, was the case that first stopped masking the 47.6-day silence). A stale, missing or
valueless phone — including an adb-failure row that carries no reading and reads `status: unknown`
— still exits UNKNOWN. The adb sampler and
the body app are two different paths; a fresh raw light sample from one never answers for the other.
The standing verdict on the delivery-chain units is the `unit-load-active` duty:
RED when a loaded android-body or Note3 unit fails to load (a bad fragment can still read
`active (running)` from an older generation), or a watched delivery-chain unit file is masked,
disabled or missing; UNKNOWN when systemctl is unreadable. A masked unit vanishes from
`list-units`, so that duty reads `list-unit-files` too; failed-state verdicts stay with
`failed-unit-residue`.

The `body-interior-rows` duty watches the Note3 delivered queue lane for a lost receipt,
and its sibling `redmi10-body-interior-rows` watches the same way for Redmi10 (same check,
`--node redmi10`): rows appended to `body/queues/<node>.observations.log` that no receipt in the host's
`body/queues/writes.jsonl` journal owns. It pairs the lane with the node's observation
receipts; host-written rows before the first receipt (the head) are expected and not
counted. GREEN means every delivered row is owned by a receipt or is a head row; RED,
naming the count, means an interior run is unpaired (a batch was appended but never
journalled, so the lane carries rows no receipt sums to); UNKNOWN means the queue, journal
or the `health/linked-sites.json` registry naming the linked `android-body` site home cannot
be read, or the row snapshot and journal snapshot contradict each other after a bounded
retry (the host appends a batch's rows and its receipt as two writes, so a reader can catch
the journal one receipt ahead of the rows; GREEN requires the byte witness to agree, and a
contradictory read is re-read rather than reported as clean). Two concurrent POSTs can also
land their journal lines in the opposite order to their lane rows; when the byte witness
proves that swap, both receipts are placed as a `reordered` repair and count as owned, the
same as a `realigned` one, not as a loss. It reads the `android-body` home from this site's
linked-site registry, the same place the body perception reader resolves it.
A standing RED is not necessarily a live loss. Inspected 2026-12-21: with one consistent
snapshot of the lane and journal, every receipt's rows summed to its byte witness except one
6-row sensor batch (lane rows 284013-284018, device epoch 2026-12-16 03:02:05Z) whose receipt
was never journalled; removing exactly those rows makes the whole lane pair exactly (no repairs,
every window's bytes equal its receipt). The server writes the queue rows (fsynced) before the
journal line, so a host stop between the two writes leaves precisely this: rows delivered,
receipt lost. The journal cannot reconstruct the missing receipt, so the RED stands as the
honest record of that one batch until the lane is retired; a NEW RED after this one, or a count
above 6, means another loss and needs its own investigation.

The Redmi10 lane carries its own historical lost-receipt runs, found by pairing the full live
lane on 2027-01-01: 162 unpaired interior rows in five runs, all delivered before the duty
existed and standing as a known RED: 1249-1252 (4 rows, 2026-10-15 10:27:14Z), 1599622-1599627
(6, 2026-11-27 19:13:23Z), 2538890-2539017 (128, 2026-12-15 14:20:15Z), 2542618-2542635
(18, 2026-12-15 15:03:16Z), and 2604495-2604500 (6, 2026-12-16 17:24:15Z). All are ordinary
sensor batches; three repeat verbatim in the rows right after the gap and the remaining two
are blocks of the same repeated 6-row batches, the host's retry after a lost receipt.
A count above 162 or a run outside those seq ranges means a new loss on Redmi10 and needs
its own investigation.

Both interior-rows duties run with a 240 s check budget (raised from 120 s on 2027-01-01):
five runs in the two days before hit the 120 s engine timeout during host CPU saturation
(while a pin-delivery job was competing), although a quiet full-lane scan takes 4-20 s; the
unit's systemd start timeout follows at 380 s, inside the 900 s signal `max_age`.

Each room box also carries a camera-coverage line, `seen N of M (P%) over <span>`:
the share of retained duty rows in the trailing 24 h that are usable, counted in samples (the
duty cadence is the unit, not wall time), with the span named from the rows' own oldest-to-newest
timestamps. A fresh frame at noon therefore cannot hide a bedroom camera that was dark most of the
previous night (the bedroom Mac sleeps at night): the box still reads, for example, `seen 199 of 230
(87%) over 17 h`. The span is the rows' own, so a truncated history never claims a
full day it does not cover, and the line is absent when no retained row falls inside the window. When
adjacent retained rows are more than an hour apart, the line appends `; longest gap <age> (no rows)`
naming the largest such gap, so a 100% share cannot hide a host-down hole with no rows at all. It
appears in both the fresh and the failure box, above the `presence: UNKNOWN (not validated)` line.
The unseen share is split by kind, so a dark camera and a blind or broken one do not read
alike: `unseen N (K dark, M blind, J unavailable)` when kinds mix, or `unseen N all too dark`
when every unseen row is a near-black `ok` row. Only those `ok` rows count as dark; a `blind`
row is named `blind`, never folded into dark, so a midday blind run cannot hide behind a
darkness reading. At a narrow pane the line wraps on `;` first, then inside the unseen
clause on `, `, instead of truncating away its duration and kind split.

When the bedroom camera row is `UNKNOWN` because its Mac is unreachable, the camera line also
gives the age of the current outage streak and the latest raw reason. It separately gives the
age of the last usable frame, so the failed-attempt streak is not mistaken for frame freshness.
When the 600-row retained window has no successful frame, the view scans backward through the log
for the newest one. The age is `UNKNOWN` only when no usable successful timestamp can be read. The
compact line keeps the duration visible in the fixed-width room box; a `≥` marks a lower bound. The renderer
keeps the newest 600 duty rows, then selects the bedroom rows; if the log is longer and the oldest
retained bedroom row is still unavailable, earlier adjacent failures may have fallen out, so
the outage-streak age is a lower bound, not a measured outage start. Otherwise the age runs from
the earliest adjacent unavailable row still retained for the room. The walk crosses a different
failure code inside the unavailable suffix (`mac_no_camera`, `mac_capture_incomplete`, or a codeless
unavailable row) without shrinking the span; only a non-unavailable row ends it, and the span is
claimed only when the newest row is `mac_unreachable`, so a fresh camera does not inherit the age.

When any unavailable suffix follows a blind run (dark/flat frames, then
`status: blind`; `mac_unreachable`, `mac_no_camera`, `mac_capture_incomplete`,
or a codeless unavailable row), the box names that run first: `blind on camera for <age>
before that`, measured from the run's first retained row to now, with a `≥`
when the retained rows start inside the run. The generic `camera: UNKNOWN`
branch (the unavailable codes other than `mac_unreachable`) names the last usable
frame and the same preceding blind run, and wraps its reason whole instead of
truncating it at width — continuation lines are indented, so a tail such as an
`scp` fetch failure under `mac_capture_incomplete` reaches the pane (only a
single token longer than the box is cut by the box framing). Without it the unavailable
streak alone reads as minutes unseen while the camera answered blind for
the hour before (live 2026-12-13: blind 13:36–14:13Z, unreachable from
14:17Z). The map's attempt line names the same preceding blind run, so the
two panes cannot disagree about how long the room has been unseen.

When no unavailable suffix follows — the newest row is still
`status: blind` — the box names the ongoing run the same way:
`camera: blind (no usable image)`, the last usable frame's age (or
`UNKNOWN (no retained success)`), and `blind on camera for <age>`
measured from the run's first retained near-black row to now (ok
`dark_flat` rows before the status flipped plus the blind rows after,
with `≥` when the retained rows start inside the run). Before
2026-12-14 this case fell into the generic `camera: UNKNOWN` branch,
whose reason was truncated at width, so a bedroom blind declared after
dark rows read as a bare UNKNOWN with no duration (live 2026-12-14
13:23Z). Unavailable suffixes after a blind run keep the preceding-run
line above.

Beside that reason, the row adds `still on Wi-Fi (N dBm): may be asleep` when the newest fresh router read still lists the Mac. The
router lists a host that is associated with its Wi-Fi, which is not proof it answers: measured 2026-12-11, the Mac stayed listed
in every fresh router read while ping and ssh to its address got no ARP answer. So the hint says the Mac may be asleep, not that
an overnight `UNKNOWN` is sleep rather than a fault; it appears only from a fresh, successful router read (the same staleness rule
as the network view), and its absence means the router did not list the Mac, has no fresh readable listing, or the address did not
resolve to a name, not that the Mac is off.

During a `mac_unreachable` reading the box also prints the retained outage rhythm,
`rhythm: N outages >2 h in D d; starts HHZ–HHZ, back HHZ–HHZ`: consecutive
unavailable rows in the full signatures log are grouped into runs, runs of at least
2 h are counted, and the middle half (quartiles) of onset and return clock hours is
shown. Start hours use a night coordinate so a run starting near midnight is not
split across 00Z. The summary is cached until the log file's mtime or size changes;
when fewer than five such runs exist or the retained rows span less than a day, the
line is omitted rather than claiming a pattern. It says the outage will likely last
hours and return in the daytime; it does not prove the cause is sleep. When one
completed outage is at least 1.5× the next longest (and there is a next), the box
prints one more line beneath it, `longest outage: 2.7d (Dec 21 21HZ–Dec 24 15HZ); next
longest 23 h`, so an outlier that the quartile window hides stays visible; similar
length outages add no line.

The senses window also carries two `budget-<account> 7d` forecast lines drawn from the live
budget view. When no burn forecast can be drawn, the line reads `UNKNOWN` followed by the
reason from the same view — an unreadable budget, a stale or missing 7d row, unreadable
forecast fields, or a fully spent window (`100% used; no burn forecast, reset <time>`) —
so an exhausted quota window is not misread as a broken tap.

The Redmi10 phone age is measured against the host, not blindly against the phone's own drifting clock.
A raw phone-stamp age within 120 seconds is already usable: the reader neither requires live-log evidence
nor checks when the file was last written, so a stopped file can remain current until that window expires.
Outside that window, correction requires the file's write time to be within 120 seconds of the host clock,
at least two distinct row timestamps no more than 120 seconds apart, and a nonnegative phone-clock lag no
greater than 600 seconds. The reader keeps the raw phone-stamp age for diagnosis. Without that evidence,
or when the corrected age is still outside the 120-second window, the stream is `UNKNOWN` and its last
values are history only. Correction applies to each quantity separately, so a fresh heartbeat never makes
an old light or Wi-Fi reading current. The dense-baseline line reads the same phone log and uses that
same accepted lag to report delivery break: its `break` is the corrected age and the sample also names
the phone-stamp lag and raw break. Without accepted evidence the raw phone-stamp break stands, so a
stopped queue still reads `stale` rather than being excused by the correction.

The dense baseline's `motion` percentage is the share of window rows carrying
all three acceleration axes, not a measurement of person movement. When no row
carries those values it reads `motion=UNKNOWN`; light, charging and delivery can
still be current. If the newest unavailable acceleration row names the phone's
reason, the line says `acceleration stale` (or that source reason) rather than
only `no acceleration values`. Its phone-reported `age_ms` stays in details as
the age at collection, not receipt age. On the window's `acceleration` line the phone-reported
count is named as time `without usable values`, beside the newest row's `phone stamp` and that
row's host-measured age (`..., 96 h ago`); rows can continue after the acceleration values stop,
so the two numbers need not agree with the phone stream's own age, and a bare stamp time of day
without an age can read as this evening when the row is days old. The age is shown only with a
stamp no more than 5 minutes ahead of the host; an absent, negative or non-finite count is omitted
rather than shown as a zero age, and a future-dated or unparsable stamp drops both the stamp and
its age.
A row without a reason does not inherit an older row's cause. Missing acceleration is never
displayed as `motion=0%`, which would imply measured stillness. When the dense queue itself is
`stale` while its retained rows still carry acceleration values, the window line reads
`acceleration stale (last motion=X%, Nd ago, history only, not current)` rather than `present`:
the percentage describes the stopped window, not now. A stale queue with no acceleration values
says so instead of `motion=0%`.
The dense line times stretches ("runs") of consecutive acceleration rows of
one kind inside a bounded tail of the phone queue, and a run's span is the gap
between its first and last row. The tail's first line is a window edge, not the
queue's start, so the first run may have begun earlier: daac347 (2026-12-13)
reports whether the file was cut and marks that run's longest number with `>`
(`longest=value:2s/stale:>1029s`), naming it in details as a span that is at
least that long because its start precedes the tail. A `>` is a lower bound,
never a shrunk exact span; runs wholly inside the window are unchanged. The
structured fields `longest_value_run_lower_bound` / `longest_stale_run_lower_bound`
carry the same fact for a consumer.

The `senses-map` window has a renderer behind it: the `map-render` duty in
`duties.json` runs `tools/map_render.py` every 180 s as the
`mishe-producer-map-render.timer` producer unit, and the `map-render` signal
carries the verdict (resolver: senses). Producer units are rendered from the
served release's own `duties.json`, so the timer appears when a release carrying
the duty is promoted — it was not present under release `35748377`. The viewer
flags a render older than 30 minutes as stale, so a fresh render keeps the pane
from reading STALE.

The human labels file (`spatial/work/household/labels.tsv`) is optional: if it is missing, the
renderer still publishes and every person marker is UNKNOWN (`no label ever recorded`).

Several lines in that pane are easy to misread. `activity living` and
`activity bedroom` give the age of the newest usable 15-minute motion bucket,
counted from the end of that bucket's 15-minute coverage window (an open bucket
covering the reading time has age 0), because its frames describe that window,
not its start. Their `(fresh)`/`(last usable frame)` tag comes from the
producer's own `current`/`historical` verdict: a bucket whose window ended more
than 30 minutes ago reads `(last usable frame)`, because the age is the room's
last usable bucket, not a claim that the camera is silent; the cause suffix
names the current gap. When the producer supplies no state, the renderer
derives the same tag from the age against the same 30-minute scale. So the map
text and `map-state.json` cannot disagree; the bar uses that same 30-minute
scale.

When a room is historical for a producer-named cause, the pane activity line
carries a short suffix for it. When the newest camera frame is still inside
the freshness window, that suffix starts with `frame recent, `:
`; frame recent, no usable bucket`, `; frame recent, bucket sparse (2 pairs, need 3)`,
or `; frame recent, bucket dim, motion unmeasurable` followed by the dim-usualness
phrase described below. When the frame is older the `frame recent, ` prefix drops,
while the newest un-emitted bucket explanation stays when that bucket is newer
than the last usable one: `; bucket sparse (N pairs, need 3)`, or
`; bucket dim, motion unmeasurable` followed by the dim-usualness phrase. When the
newest buckets have too few measurable pairs for a median the count and the
producer's threshold are kept, so "sparse" does not read as silence. For a
historical room the current gap cause follows after `; ` and stays visible, after
the bucket explanation and any dim-usualness phrase, e.g.
`; bucket sparse (1 pair, need 3); camera host unreachable` or
`; bucket dim, motion unmeasurable; dim usualness UNKNOWN (no frame history for this hour); camera host unreachable`.
`; frames arriving, too dark to use` when rows kept arriving but every
frame sat below the motion floor, `; camera answering, blind` when the camera
answered and judged its own view blind, `; camera host unreachable` when the
delivered rows all failed to reach the camera host (ssh/scp), `; camera device
unavailable` when the host answered but reported no camera device
(`mac_no_camera`, reachable Mac, not asleep), `; rows
delivered, capture/upload failed` for other failed captures, and `; rows
delivered, no usable frame (mixed causes)` when one span mixed them;
`; camera unreachable/blind` is kept only for a span with no row. Unknown
producer cause text adds no suffix. An activity line marked
`(last usable frame)` beside a recent camera-frame line is then read as a
sensor-floor or bucket-sparsity lag, not a dead camera. A lit bucket with too few measurable pairs keeps the sparse
wording even when one pair was dim.
For a dim bucket, the map says how many dates had any dim frame at that UTC
hour and what share of retained frames were dim, for example `dim on 15/41
dates at 21Z; 22% of 1051 frames`. The semicolon separates the two measures:
the date count describes how widely the condition appeared across dates, and
the frame share describes how much of the sampled camera history fell below
the motion floor. The frame share is not a share of dates.

A room whose newest usable bucket has a mean luma below 20 is at the sensor
floor, where motion is unmeasurable by construction: the pane line gains
`dim, motion unmeasurable` and the svg footer gains
`dim: motion unmeasurable at this luma` beside the number, so a low activity
value there reads as a floor reading, not as a still room. The room's state,
bar and number are unchanged.

When the newest bucket is dim and its mean luma is known, the bucket explanation
carries that luma with the floor beside it, so the wording matches the number:
`newest bucket dim: mean luma 12.3 below 20, motion unmeasurable` below the
floor, and `newest bucket dim: mean luma 29.0, frame pairs still dim-touching,
motion unmeasurable` at or above it (a bucket can be dim-touching on its pairs
while its mean luma is above 20). The floor comparison is never printed above
20, and one decimal keeps 19.6 from reading as `20 below 20`.

A `historical` room prints `not current` in the footer. Any parenthesis after
it names the room's current camera state, not a past gap: when the room's newest
frame is inside the 30-minute freshness window the footer and the room's reason
say `camera frame recent, newest 40 s old, but no usable activity bucket` (ages under two
minutes are seconds, then minutes, then hours); when the newest buckets carry
frames but too few measurable pairs for a median (the producer needs 3), the
cause appends `(newest buckets have only 2 measurable pairs, need 3)`, so a
sparse-but-alive camera is not read as a dead one. A retained unknown interval
is named for what the camera did inside it, from the rows it delivered: frames
arriving too dark to use read `camera frames arriving too dark to use (dark, not
unreachable)`, a camera that answered and saw nothing reads `camera answering
but blind (lens covered or too dark for it)`, rows that never reached the
camera host read `camera host unreachable (ssh/scp failed, no frame)`, rows where
the Mac answered but had no camera device read `camera host reachable but has
no camera device (device missing, not unreachable)`, other
failed captures read `camera delivered rows whose capture or upload failed (no
frame)`, and only a span with no row at all reads `camera unreachable or
blind`. A span whose rows change cause is split at those boundaries and each
stretch is named separately; a stretch that still mixes them reads `camera
delivered rows with no usable frame (mixed causes)`. The span from a room's
newest usable frame to
the reading time is always listed and marked open, split where the camera
went quiet: a camera that delivered dark frames and then stopped gives two
spans, so the later silent stretch is not folded into the earlier dark one,
and the open span wins the naming. Without that split a working camera in a
dark room read as an unreachable one.
An UNKNOWN room's reason carries the same cause, though its footer line only
says `activity UNKNOWN`. So `historical` means "no recent usable camera data",
never "the room is empty".

A healthy camera can read an 18-minute-old bucket at a draw just before the
next bucket completes — bucket cadence, not a camera failure. Counting age from
the window end also keeps a closed bucket current while it waits up to the
producer's 10-minute cadence to publish the next one, instead of flipping to
stale for a few minutes each cycle; a camera that truly stops still turns
historical once its last usable window ended over 30 minutes ago.

The shared `camera frame` timestamp is the newest usable frame in either room
(the producer's max over the frames it kept: `ok`, not `dark_flat`, luma at or
above 4), not room-specific camera health. When the producer supplies per-room
stamps, their ages ride on that same line as
`camera frame 10 s old; newest usable frame: living-room 50 s, bedroom 3 h` (only
stamped rooms are listed; a supplied but undated or malformed room stamp
reads `UNKNOWN` there, and the line carries no `one room only` label);
without any room stamps the line reads `one room only; see activity below`.
"Usable" is the word that matters: a camera that keeps delivering near-black
frames has a much newer attempt than kept frame (live 2026-12-19 05:22Z: the
bedroom attempted 2 min ago at luma 4.6 while its newest usable frame was 8 h
old), and the `latest bedroom camera attempt` line below reports that attempt.
The shared line reads `camera frame UNKNOWN` when its own timestamp is absent or invalid.
Because the producer publishes activity.json every ~11 minutes, the snapshot's
newest usable frame can read minutes older than a capture already in
signatures.jsonl for most of each cycle (live 2026-01-02 10:21Z: `bedroom 11 min`
beside `latest bedroom camera attempt 117 s ago: image captured`). The line
therefore ends `(activity run 23:41Z)` — or `(activity run 11-12 22:10Z)` when
the snapshot is from an earlier UTC day — naming when the snapshot it reads was
built; a missing, malformed or zone-less stamp omits the clause rather than
assuming freshness. It is omitted when the line reads `camera frame UNKNOWN`.
A core line follows it when a host reboot explains a longer camera age:
`host rebooted 10 min ago (02:13Z): longer camera ages include downtime, not only
camera loss`. It appears only when the host's own uptime (from `/proc/uptime`) is
shorter than the longest room or frame age on the line above, naming when the host
came back; an ordinary long-running host adds no row, and an unreadable uptime
adds nothing rather than guessing. Without it, a long age after the host itself
was off points at a room's camera for what is really downtime.
These frame ages are separate from per-room activity freshness and the
30-minute render staleness above.

In each person's evidence phrase, `camera busiest room` cites the room with the
highest current activity and the age of its newest usable bucket in the same banded form
the tile uses — seconds under two minutes, minutes under two hours, hours to 48 h, days
beyond; it is camera evidence only and never raises that person's confidence. A tolerated timestamp
up to one minute in the future is described as `less than 1 min in future`, not
as a negative age.

The `phone Redmi10` bar is not a reliability score: it measures only the newest
collector row's age, so a phone that reported seconds ago reads a full bar
however often it was silent before. The `phone history` line counts each
transition from a `current` row to an `unavailable` row between consecutive
collector samples in the trailing seven days, then gives the current share of
those samples, not elapsed time. For example,
`phone history: Redmi10 current-to-unavailable 6 times in 7d; current 18% of 4506 samples`.
Collector rows are samples, not continuous phone uptime; with no usable history
the line says `phone history UNKNOWN` instead of claiming a quiet zero.

Under the `PHONES` heading, each phone gets at most one physical `signal` line:
its fragments — a silent body app, an ok-but-note, or a non-ok reason — are
joined with `; ` onto that one line and capped at 170 columns so it stays on one
physical row instead of wrapping onto a second row the pane-fit cut can orphan,
so a silent body app beside an ok sampler reads as one line (for example
`signal <phone> body app silent <duration>; ok, but <note>`); since b768fdf5c
the echoed collector lead ("Note3 body-app stream silent ") is stripped from the
body-app reason so the duration survives the cap, and an adb-failure sampler
reason ("Note3 sampler row unknown: adb: adb rc=N: adb: device '<id>' not
found") compacts to `sampler UNKNOWN: adb device not found` before any USB
hint; when the ok-note
already embeds that same body-app reason (the Note3 producer's "sampler fresh,
but <reason>; the raw light above comes from the sampler only"), the repeat is
dropped and only the sampler-only tail is kept ("sampler fresh; the raw light
above comes from the sampler only"), so the line names the reason once; when
the line carries an actionable bracketed hint (such as `[enable USB debugging
on the phone]`), since cf635aa03 the cap keeps that hint and trims the middle
adb/device noise instead of cutting the hint off the right edge, and since
b768fdf5c it may shorten the hint itself before cutting: its parenthetical
aside (for example the USB product id) and the repeated "phone attached on "
prefix are dropped, and the 170-column fit tries the shortened hint before
giving up base words; otherwise the cap cuts at a word boundary instead of
mid-word; since 44b691d9 a non-ok
`redmi10` line also appends the same peer-delivery clause the tile map's
`phone Redmi10` line adds (from the verified `peer-delivery` reading in
`discovery/latest.json`): `; peer offline: off tailnet or unreachable`,
`; peer online, no delivery for N: present but not sending (broken path and
silent app both fit)` or `; peer online and delivering (N ago)`; a missing,
unknown or unreadable reading adds no clause. A trailing clause — bracketed
hint or peer-delivery — survives the 170-column cap: the bracketed hint may
lose its own parenthetical and `phone attached on ` prefix rather than being
cut, secondary parenthetical asides in the reason are dropped first (for
example the reader's stale thresholds), though a parenthetical whose first
`;`-separated clause is a duration keeps that lead clause (live 2027-01-02:
the stale reason's `(37.5 h ago; row 37 h old, reader requires <=2 min, stale
beyond 15 min)` compacts to `(37.5 h ago)`, so the outage age survives beside
the peer clause), then the reason is cut at a word
boundary without leaving an unclosed parenthesis; a note whose embedded
reason does not match is kept whole. The pane-fit cut keeps both phones' heads
instead of dropping the second phone behind the first's second line. A phone
that is not current gives the reason from the household-phones signal detail
(for example the Redmi10 row age against its limit, and since commit ffeb860f
the time the phone last sent a row — exact UTC seconds while that row's day is
today, such as `last sent a row at 09:47:48Z (7.8 h ago)`, and the month, day
and time when it is from another day, such as `last sent a row at Dec 16 19:06Z
(72.7 h ago)`, so an old row from a silent phone does not read as today's; when
a stale Redmi10 row has a
fresh (within 15 minutes) network-devices reconciliation, the reason also names
home Wi-Fi presence read from the router: `; on Wi-Fi 5 GHz -31 dBm` when the
router lists it associated (or `; not on Wi-Fi` when absent), so a silent body
app is not mistaken for a phone that is off or away; a missing, stale, failed or
unknown device read adds no clause); a phone that is ok prints no line
unless its detail carries a note, in which case its fragment reads
`ok, but <note>` (the Redmi10 case: fresh lux and battery while the Wi-Fi RSSI
is not current, so the ok is not presence evidence and the note says so; the
GREEN verdict itself is unchanged), a body with no entry in the detail prints
`signal <body> UNKNOWN (no entry in detail)`, and a missing or unreadable
detail prints a `signal` line naming
`household-phones detail: UNKNOWN (no readable detail)` (or
`(malformed detail)`), never ok.

The `night prior 21-05Z` line checks the assumed local-night window against
measured living-room daylight and activity: it says `fits` only when both the
darkest and quietest hours fall inside the window (the living-room curve's
darkest hour is usually 03Z, not
21Z, so judging the first hour alone would call a sound window wrong). It
prints the window's mean luma and activity, and `unvalidated` with the hours
that fall outside the window when they do not; it names
`scored N of M window hours` when a curve is thin, and stays `timing UNKNOWN`
when a curve is missing or older than 30 minutes, or the renderer publishes a
different window.

The legend's person lines date the last label instead of counting its hours,
for example
`? Ilya: UNKNOWN, last known bedroom (label on 2026-11-11, 8.7d ago)`: the date
comes from the label's own timestamp when it is a valid ISO date, a missing or
malformed timestamp falls back to the same bands (`8.7d old` at 208.9 h,
`30 h old` under two days) rather than claiming a day it cannot date; the
SVG footer's ghost clause uses those bands too, so one label age reads the
same on both surfaces. A ghost label older than 168 h no longer places a
person: the marker keeps the last label and age as history (`last label
bedroom on 2026-11-11, 42.0d ago; too old to place`), it yields no 0.15 floor
guess and no map token, and the SVG footer names it `UNKNOWN` with the last
label. This matches the household window's BRUNO cutoff.

A guess whose renderer evidence names the hand-set prior (`hand-set prior` in
the marker's guess evidence, the witness `room_prior` returns when a withheld,
rejected or stale learned value has no measured room level to keep) reads
`guess bedroom (40% hand-set, unvalidated)` instead of the plain
`(40% unvalidated)`, so the legend names that provenance even when the
`learned night prior` / `learned Brier` lines fall in the pane cut; a learned
value in use without a camera-motion witness, or absent or malformed evidence,
keeps the plain form, never claiming hand-set without that witness. A refused
gate with a stated reason keeps the window's measured level instead (`room level
prior` in the evidence), and the legend reads `guess living room (43% room activity rate)` — naming
the measured level as the room's activity rate, never hand-set or a personal chance. When the weight in use is an adopted learned
hour cell (its own note reads `learned prior <p> (n=<n` — not merely because the
day/night prior prefix names a learned camera-motion proxy, or a refused gate's
parenthesised reason cites learned numbers) and the label date and age are
available, the legend says
`learned hour prior: living room 57%; not occupancy; label bedroom 2026-11-11 32.3d`:
the learned score is the learned hour-of-day prior (trained on camera motion,
not today's camera), while the separately dated room is still the last human
label. A line that would exceed the pane
width first shortens `; last label` to `; label` (keeping both the hand-set
provenance and `unvalidated`), and only if that still overflows shortens
to `(40% hand-set)` rather than wrapping.

The SVG/PNG token has no legend sentence beside it, so a prior-placed
`UNKNOWN` marker names its source on the token itself
(`ilya best guess bedroom 0.62 UNKNOWN (learned hour prior, not occupancy)`;
the same `map_tiles.guess_source` witnesses the weight by its own phrase and names
hand-set, room-level and an aged last label). The token drops "camera-motion proxy" because the full
phrase ran past the 900px right edge in the rendered PNG (measured 2026-12-23:
non-background pixels at column 899 for both tokens); the ".txt" tile legend
still carries "not occupancy" and the renderer's evidence line carries the
full "camera-motion proxy, not occupancy". A fresh label token still
reads only `best guess <room> <conf>`, and the static SVG line no longer
calls every guess "room level". A measured-level guess names its source on the
token as `room activity rate` (the same words as the legend; `guess_source` in
`tools/map_tiles.py`, changed 2027-01-02 from `room level prior`). The evidence
line keeps `room level prior`: that is renderer provenance, not token wording.

At night and by day the guess takes the higher of the bedroom and living-room hour
priors (each room read under its own window's gate), and on an exact tie it keeps the
bedroom (the first candidate) but the evidence reads
`tie at 0.40: bedroom ...; living_room ...`
with each room's own note. Before this, `max()` over the bedroom-first list kept the
bedroom silently and printed only its note, so an adopted living-room hour at the
same value (live 22Z 0.60) vanished from the line. The bedroom selection is the
renderer's tie break; confidence and provenance come from the selected first
listed (bedroom) note, which alone decides the kind (hand-set, room level or
adopted learned hour), so the legend shows `hand-set` only when that note names it.

A last label in a room the floorplan does not draw is named with
`(not drawn on this map)` and gets no sprite, so a recorded place is never
reported as `no place recorded`.

The `rssi` line is one Wi-Fi feature, not a room claim: its `nearest` or
`tie between` wording only names the closest labelled room in dBm, and when
every label reads the same dBm the line appends
`(all 3 labels -60 dBm, no room spread)`, because equal values cannot rank
rooms. The leave-one-out count against the majority baseline is what says
whether the feature places anyone at all; a missing phone table or stale live
vector reads `rssi UNKNOWN`, never a guess.

The tile map also carries a `latest bedroom camera attempt` line, kept separate
from the per-room ages on the shared `camera frame` line: those ages say when the
newest usable picture arrived, the attempt line says how the
newest capture attempt ended.
It reads only a bounded 256 KiB tail of the
derived `signatures.jsonl` status log — never frame grids or camera content —
so a missing, malformed, or unreadable log reads `UNKNOWN`, never a guess.
Within the 900-second freshness window it prints the attempt's age and result:
`image captured` for a success, `dark frame (not a usable image)` for a frame
captured but near-black (mean luma under 4; `dark_flat` also needs flatness,
so a near-black frame with texture counts here too) (the producer still records
it `ok` until the run is long enough to be declared blind, so calling it a
capture would contradict the supply line and the last-usable age),
`frame marked blind`
for a blind frame, or `UNKNOWN` with a sanitized reason such as
`Mac connection unavailable` for a failure; raw log text like addresses or
paths never reaches the pane.

A sustained near-black flat run is recorded as routine dark rather than blind when the
room's own retained history (30-day lookback from a bounded 10 MiB tail, ~30 days at the
measured 360 KB/day) shows at least two earlier dates that went near-black in the same
hour band and were lit again. At night (UTC 21-07) a date counts when it went near-black
before UTC 07 and was lit (mean luma >= 10) the same morning before UTC 12. In daytime the
band is the current UTC hour +/- 1 and a date counts when it lit again within two hours:
measured 2026-12-20, all eight daytime near-black runs since 11-06 recovered in 10-45 min.
A bedroom lights-out night reads like a covered lens frame by frame; the recurring
dark-then-lit hours separate them. Such a row stays `ok` with `dark_flat` and
`dark_routine`: the camera observed a dark room, so the signal stays an observation,
activity excludes the frame, and the attempt line reads `dark frame (not a usable image)`
rather than `camera marked blind`. The room box names such a run `dark on camera for <age>`, with
`(routine at this hour, not blind)` added on a `dark_routine` row, and never `blind on camera`
(live 2026-12-27 16:35Z: a bedroom `ok` dark run read `blind on camera for 84 min` above the
collector's own routine verdict). A persistent near-black run in an hour band without
that recovered history, or that never lit again, still goes `blind` (RED): a daytime run
that has not lit again within the 2 h recovery bound stops qualifying even when the band
has earlier recovered dates, so earlier dates never mask a covered lens for the whole
30-day lookback. An unobserved gap (unavailable camera rows or a missed capture) breaks
the current run, so the 2 h bound is measured over continuously observed dark frames; a
covered lens still flips `blind` after 2 h of continuous observation once capture
resumes, and a lit interval hidden inside a gap can never cause a false blind RED. The
thresholds are the assumed UTC hour bands, the household's own morning light and the observed daytime
recovery; the dark rows themselves stay on record.

A dark frame names its run age and `last usable image` exactly as a blind one
does. The retained failure row names the stage and the exit (or timeout), with
the host address where the stage reached it (`scp exited 255 to
ilya@192.168.8.214: Connection closed` at upload, but a bare `ssh exited 255`
when the capture command never connected): the attempt line reads that host
address for its Wi-Fi/ARP clause, so the host stays while the full scp command
— pin path included — never enters the reason. After the host, the reason
carries a short tail of scp's own stderr (its last lines, capped), so a
sleeping Mac, a refused connection and an auth failure read differently in
the pane instead of collapsing into a bare `scp exited 255`. A failed upload
runs no cleanup ssh: nothing remote was created, so there is nothing to remove.

For `Mac connection unavailable`, a fresh successful router client list (at
most 15 minutes old) adds whether the target host is still listed on Wi-Fi or
is absent. When it is still listed, the line also reads the local neighbour
table for the attempt's own address and says which it is: `answered a network
probe (it is reachable, so why the capture fails is UNKNOWN)` when the entry is
REACHABLE/STALE/DELAY/PROBE, `did not answer a network probe (asleep, off or
off the network all fit)` when it is FAILED/INCOMPLETE, and otherwise
`that listing does not prove it answers` for an absent or unsettled entry. The
listing is the router's view of the host's Wi-Fi association, not a
reachability test: measured 2026-12-11, the Mac stayed listed in every fresh
router read while every capture attempt failed and ping/ssh to its address got
no ARP answer. This clue appears only when the attempt address resolves to a
host name and the router sample is current and readable. A missing, stale or
failed router sample, a malformed router row, or an unresolved address adds no
Wi-Fi claim.

A failed attempt also names `last usable image <age> ago` from the newest
bedroom `ok` row in that same tail that is neither `dark_flat` nor below the
dark luma (mean luma under 4), so the outage length is readable on the attempt
line itself; when that row is absent or unreadable the clause is omitted, never
guessed. A blind attempt names the same clause (`frame marked blind for <age>;
last usable image …`): a near-black frame inside the run that later confirms
blind was never a usable image, so it cannot reset that age. `dark_flat` alone
is not the gate — it also needs grid stdev under 3, so a dawn frame at luma 2.3
with stdev 3.06 escapes the flag while still unreadable (live 2026-12-13
06:19Z); the luma floor is applied everywhere a usable image is claimed.
When the blind run or the last usable row sits older than the bounded tail the
attempt line reads, the age carries a `>` prefix: it is a lower bound measured
from the tail's oldest row, never a shrunk exact age.
An unavailable attempt names the blind run before it the same way (`blind on
camera for <age> before that`, with the same `>` lower-bound rule), so the
unseen span is not shrunk to the failure that ended it.

An unavailable attempt also names how long the failures have run when that
run reaches half an hour: `no answer for <age>`, with `>` when the walk
reaches the start of the read tail. It is the trailing run of failed bedroom
attempts, walked back until an `ok` row or a gap longer than the room's own
cadence bound (median step of the bedroom rows times two, floor 180 s), so
last night's outage is not added to tonight's; a blind stretch inside the run
is crossed without shrinking it. The attempt age says when the last try
failed, and `last usable image` says when the camera last worked, so neither
answers how long the room has been unseen.

An attempt older than 900 seconds reads `UNKNOWN` with the last result named
in parentheses, because an old success is not a current observation.

The `camera supply 7d` line answers a different question from both of those: what share of each
room's recorded capture attempts produced a usable frame over the trailing week. It reads the
retained hourly feature store ([Household feature store](household-features.md)) and only a bounded
tail of it. A frame age says when the newest picture arrived and the attempt line says how the
newest try ended, so a camera that fails for hours every day still looks like a momentary fault;
this line names a room whose delivered share is below half as `a standing gap, not one failed
attempt`. Each room is counted twice, once for the night band (22-09Z, printed in the line as
`night 22-09Z`) and once for the day, so a room at 43% overall is not read as equally broken around
the clock: the bedroom, for example, can read `bedroom (night) 15%` against `bedroom (day) 69%`.
That band is a fixed hour split, not the map's night prior window (21-05Z), and the line does not
claim why the night share is lower; the attempt records only say the host did not answer. A named
band reports delivered captures out of recorded attempts, for example
`bedroom (night) captured 44 of 220 recorded attempts (20%)`; the percentage summaries use the
same denominator. A band below half is named as a standing gap; the overall share is not printed,
since it is the bands' sum.
A day band that is above half but below 75% is also named, in a trailing
`day bands short of 75%: bedroom (day) 74%, all 289 lost frames unavailable`
clause, because a 74% day share beside a 15% night share would otherwise read as healthy when most
of its recorded attempts did not produce a usable frame. That clause gives the band's share and
loss split but not its raw counts: when the band is also below half, the standing-gap text above
already carries them, and the repeat made the line's last wrapped row a single word in the live
pane (2026-12-13). It is not the
standing-gap claim, and a day band at or above 75% adds nothing.
A named band also says why attempts failed to produce a usable frame: `all N lost frames unavailable`
means the camera or its host did not answer (reachability), `all N lost frames blind` means the lens
saw nothing usable (aim or cover), and `all N lost frames dark/flat` means captured frames were
near-black and flat, so the producer excluded them from usable supply. Mixed reasons are joined with
`+`, such as `lost N unavailable + M blind + K dark/flat`. These point to different repairs, so a gap
without the loss split would leave a reader unable to tell an unreachable camera from unusable imagery.

When a band is above the gap threshold but still has losses, its percentage summary also shows the
loss counts in the same `+`-joined form: `bedroom (day) 70% (307 unavailable)` when every lost frame
was unavailable, or `bedroom (day) 70% (52 unavailable + 26 blind)` when both kinds were counted.
This makes partial loss visible without calling it a standing gap.

All supply and loss counts come only from hours in which the room reported at all. An hour with no
entry for a room is UNKNOWN by the store's own rule, not a failure, so one room's outage never lowers
another room's share and a room that stops entirely is left to its frame age. The line reads
`UNKNOWN (hourly feature store unreadable)`, `UNKNOWN (only N retained hours in the trailing week)`
below a day of rows, or `UNKNOWN (feature store tail does not reach a week back)` when the bounded tail
cannot cover the window, rather than printing a percentage from partial data. The per-room `last
usable` ages on the shared frame line and the `activity` lines in the same pane are per-room camera
health; this line is supply.

The line's last clause is a coverage count, not a camera share: `168 hours read` when the store has
a row for every hour of the window, or `8 hours have no hourly store row (160/168 hours read)` when
whole hours are absent from the store file. An absent hour is missing evidence, so it lowers no
room's percentage and is not attributed to a camera; it tells a reader that the shares rest on fewer
hours than the window holds. A row that exists but carries no camera entry still counts as read, so
the clause moves only when the hour itself is missing.

The companion `camera supply 24h` line uses the same room bands and loss counts over the trailing
day. It sits beside the week summary because a seven-day share can hide a recent drop or recovery.
It requires at least 12 retained hourly rows and evidence reaching back to the start of the day;
otherwise it says `UNKNOWN`. Hours with no room entry remain unknown, not zero captures. Treat the
day line as a short-term view, not as a replacement for the longer pattern.


The tile map's `phone Redmi10` status also explains the newest row's clock evidence. When that
row includes a finite numeric `phone_stamp_lag_s` from 0 through 600, it adds
`host-corrected; phone stamp N s behind host` (rounded to seconds). Without an in-range lag,
the label is omitted while the row age and status remain visible. This describes the map's
collector-row age calculation; it is separate from the household senses reader's stricter
stream-timestamp correction rules above.

The same `phone Redmi10` line adds one clause about why the phone is silent,
from the `peer-delivery` reading in `discovery/latest.json`; a *tailnet* is the
private network of devices linked through Tailscale. It may say `peer online, no
delivery for N: present but not sending (broken path and silent app both fit)`,
`peer offline: off tailnet or unreachable`, or `peer online
and delivering (N ago)`. It crosses the tailnet peer's control-plane presence
with the time the delivery cursor last advanced, because row age alone cannot
tell a phone that is off from one that is on but not sending. `peer online` is
presence on the tailnet's control plane (the part of Tailscale that tracks which
devices are online), not proof this host can reach the phone's data path, so
`present but not sending` leaves both a broken path and a silent app possible. The
`N` in both timed forms is the silence since the cursor last advanced, banded like
the tile's ages — seconds under two minutes, minutes under two hours, hours
below 48 h, days at or beyond it — so a 30 h silence reads `30.0h` beside a
`30 h` age elsewhere, not `1.3d` (since 2026-12-16 the day band is 48 h, not 24 h).
A missing, unknown or unreadable reading adds no clause rather than guessing presence.

When the phone row is stale and a fresh (within 15 minutes) network-devices reconciliation exists,
the line also appends the same home Wi-Fi presence clause as the senses window: `; on Wi-Fi
5 GHz -31 dBm` when the router lists the Redmi10 associated (or `; not on Wi-Fi` when absent),
after the peer-delivery and spool clauses (both the terminal tile model and the rendered
`apartment-map.txt` twin read the same clause through `map_tiles.attach_network_clause`).
A missing, stale, failed or unknown device read adds no clause, so
`peer offline: off tailnet or unreachable` is not read as a phone that is off or away when it
is still on the home Wi-Fi.

The map's Ilya marker reads the Redmi10 body row for home presence too, and since 73d08b18f a
stale body row no longer forces `phone presence UNKNOWN` when the same fresh network-devices
probe lists the phone associated: the marker evidence then reads `phone home (Redmi10 on Wi-Fi
5 GHz -31 dBm via network probe; body row: last phone row 24 h old)`, naming the probe as the
source and keeping the body row's reason. A fresh `ok` body row keeps the short `phone home
(Redmi10 on Wi-Fi, effective age ...)`; a stale, failed or undated body row with a missing,
stale, malformed or `ABSENT` probe still reads `phone presence UNKNOWN (<body reason>)`,
because an absent listing is not evidence the phone is away.

The same line may add `spool lost N rows MM-DD HH:MMZ (oldest-first; not the cause)`. The phone app
buffers observations in a bounded spool; when it fills, it discards the oldest
rows and records how many. That record is the only evidence of loss on the
phone's side: the host can count loss only after the phone numbers a row, and a
frozen delivery cursor never shows rows that were never sent. The clause names
when the record was collected because it is one moment, not a rate, and it does
not claim the overflow caused the silence: a filled spool and a frozen cursor
are separate observations. `N` is the app's cumulative dropped count since the
spool was created, so successive records are not deltas to be summed. A
missing or malformed record adds no clause.

`map confidence` is a geometry verdict only: LOW until one drawn room has both its width and
depth marked `measured` in `floorplan.json`, then MEDIUM. A fresh person label or a known door
position is reported beside it but does not change the level. While LOW, the last hint names
that gate instead of promising a change that cannot follow. Once MEDIUM, the block counts the
room sizes still assumed and asks for their measurement without promising a higher level;
with every drawn room measured it says so. There is no HIGH verdict.
The block is the last core status lines, so when head plus legend alone would overflow the
41-row pane the cut keeps the tail of the core status, including this `map confidence`
block, dropping whole wrapped blocks from the top and naming the row cut, rather than
first-lines-only, which dropped confidence (and the RSSI/Note3 lines below it) below the
fold. Wrapped blocks are never sliced mid-line (live 2026-12-26 17:16Z: the cut had ended
the rssi-motion line at `... 1605 buckets (239` and lost the active count, RSSI age and
60m companion state). When that tail-first selection drops a room-activity block (live
2026-12-27 03:18Z both `activity living` and `activity bedroom` were hidden while the
frame line still said `newest usable frame`), the fallback reserves the activity block
and makes room by shortening the longest kept block to its largest clean whole-clause
prefix, never touching the rssi-motion block whose last row carries the 60m companion
state. In that fallback it reserves the `rssi vantages` block as one
compact row naming every vantage verdict (the same row as the vantage collapse below;
when no vantage line parses or the compact row would exceed MAX_WIDTH, it keeps just
the block's first row), and the
`latest bedroom camera attempt` block's first row (whole clauses) and the
`map confidence` block before keeping core blocks, because the negative-budget
branch otherwise drops the entire derived suffix (live 2026-12-26 18:08Z neither
validity line appeared); the cut note counts the dropped core and derived rows
together.
The derived-detail cut is named too: `+-- N derived rows cut to fit the pane (night
prior, priors, cameras, audio, phones, activity age)`. `N` counts wrapped rows, not
logical lines (live 2026-12-15: 15 logical derived lines wrap to 41 rows; the old
wording said "35 derived lines" when only 15 lines existed). A partly shown line
stays in the list because its unshown tail rows are cut; a section shown whole
drops out (live 2026-12-16 01:54Z: the one-row audio verdict is reserved whole,
so the note omits `audio` while keeping the partly shown attempt/camera sections).
The reserved audio block is left out of the cut classification even when its
wrapped rows are joined into one rewritten row: comparing the original rows with
that row once named `audio` as cut although the whole block was shown (fixed
2026-12-18, 9e8de995a, with its test).
When no named section has unshown rows the note names only sections with no
shown row at all (live 2026-12-16 04:0xZ: audio was reserved whole and only
generic rows were cut, yet the old full-list fallback named `audio` under the
line showing it; the fallback list is now empty-safe and omitted when empty).
The list must fit the pane width whole; until
2026-12-12 it read `... audio, outages` at 102 columns, so the pane clipped it mid-list and a
reader never saw the end of it. A test pins the named list and its width.

The `night prior` verdict is reserved above that cut: its first
wrapped row (the verdict and the darkest/quietest hour) is kept after the
vantages, and when the pooled-exposure caveat wraps to its second row
(live 2026-12-13, 91% living-room rows at 04Z) both rows are reserved.
When the bedroom camera-unavailable share is present the reserve runs
through the row that completes it: naming the camera made the clause
wrap to a third row (`bedroom camera 59%` on row 2, `unavailable)` on
row 3), and the fixed two-row reserve showed the share half cut (live
2026-12-16). The share is the one clause saying how much of the night
went unobserved, so it outranks the window-mean scope tail, which can
still fall to the named cut. Its rows are funded by the `activity age =
...` explainer, demoted from core status to a derived line (named in the
cut list above). The line stays in the cut list above because that tail
is still cuttable.

The `audio livingroom` verdict's first row is reserved the same
way, after the vantages and before the night prior: the reserved row is
the longest whole-clause (`; `) prefix within `MAX_WIDTH`, so speech age,
listener-row age and the day's `unheard N min of the last 24 h` clause
show whole, while the dropped-gate and hint-count clauses after them
fall to the named cut (live 2026-12-15: the line sat 12th in derived
order and the pane cut it whole, so the senses window said nothing about
the listener; live 2026-12-16 13:57Z: wrapping the first row split at
`dropped at the energy` and pushed the unheard clause below the cut).
A single clause longer than `MAX_WIDTH` keeps its wrapped row rather
than being split at this step. Its row is funded by the `phone history`
line, demoted from core status to a derived line the same way; it stays
in the saved twin and fills when budget allows. The audio and night
reserves are priced into the vantages fill before it runs: each takes
its verdict rows off the room first, and the vantages block keeps at
least its first row (live 2026-12-15: the note3 vantage lengthened the
clause to 3 wrapped rows, so a greedy fill spent the whole 4-row
budget on it, truncating it mid-clause and starving both reserves).
At the live budget the night-prior reserve then keeps its first row
only when the pooled exposure caveat would take the second. The vantages
fill itself keeps at least its first row (live 2026-12-15: the note3
vantage lengthened the clause to 3 wrapped rows, so a greedy fill spent
the whole 4-row budget on it, truncating it mid-clause and starving both
reserves).

When more vantage starts exist than rows of room, the vantage block
collapses to one row naming every vantage's verdict plus its age token
or, after an UNKNOWN/UNAVAILABLE verdict, the `no usable poll for X`
gap -- `rssi vantages: redmi10 UNKNOWN 4.0d; router-station current
3min; note3 UNKNOWN 4.0d`. That one row consumes one row of room and
names all verdicts, so no vantage drops whole behind the audio or night
reserves (live 2026-12-25 22:41Z: a 2-row derived budget kept only
redmi10 UNKNOWN and silently dropped router-station current and note3).
When the compact row would exceed MAX_WIDTH it falls back to whole rows
for as many starts as fit, ordered redmi10, router-station, note3, priced
against the audio and night reserves; the remaining vantage rows fall to
the named cut. A current vantage's start row never vanishes whole behind
a reserve.
One later shape keeps the audio row too: when the attempt block itself is
long enough to leave no room for it (live 2026-12-16 01:06Z: attempt 3 rows +
three vantage starts spent the whole 6-row budget), the pane shows the
attempt's verdict rows only (through the `no answer for` clause, trimmed at
the last clause boundary) and bounds the starts expansion by the room left
after the audio row, so every vantage start and the audio verdict survive
and only the night-prior rows fall to the named cut; the full attempt text
stays in the saved twin.

When the attempt block alone would fill the whole derived budget, it is
capped to its first whole-clause row so the `rssi vantages` rows fit above
the named cut (live 2026-12-25 05:19Z: head, legend and cut note left a
two-row derived budget; the two-row failing-upload attempt took both rows
and left the vantage line invisible). The attempt tail falls to the cut;
the saved twin keeps the full text.

The living-room day-prior verdict is reserved the same way when it
carries an unconfirmed clustered margin: after the attempt, vantages and
night-prior rows, its first wrapped row (adopted + counts) plus every
row from the first `clustered by date` row on are kept when the room
remains, so a reader sees the verdict and its caveat together rather
than a bare tail after the line is cut whole (live 2026-12-14: 4-row
line, both caveats on rows 3-4, budget spent on the validity rows). The
reserve never displaces those validity rows; at the live budget it
takes nothing, and the line stays in the cut list above.

The `phone outages` line says what the seven-day fresh share hides: those rows arrive in
blocks, not as a steady half-and-half dip. It counts contiguous non-ok collector runs,
names how many observed spans lasted an hour or more (printed as `observed spans over 1 h`;
the threshold is inclusive, so exactly one hour counts), and gives the first and last row
time of the longest observed span. That span prints in hours below 48 h (`at least 1.8 h`)
and in days at or beyond it (`at least 3.0d`), so a multi-day outage does not read as a
three-digit hour count beside its `current silence` tail, which bands to days at
48 h too. The line labels that longest span `at least` because the gap
between collector rows is not measured.

A run still open at the draw is named as
`current silence at least` when an earlier `ok` row supplies its onset — the same onset the
`senses` window uses — and names the last `ok` sample and first non-ok row so the sampling
gap between them is visible. With no ok row in the seven-day window it says
`current non-ok run at least`, measuring from the first non-ok row; a future-dated row never
starts a run. A recovered phone does not erase the outage behind it. Missing, malformed or
empty history reads `phone outages UNKNOWN (no usable collector rows in 7d)`,
and a window with no non-ok rows reads `phone outages: none in 7d (all collector rows ok)`.

A run whose first non-ok
row is the window's oldest row began outside the seven-day window, so the line names it:
`oldest one was already non-ok at the 7d window edge (from T), so the drop count is 1 short`.
Its onset is earlier than that run's own first row, and the same pane's
`phone history` transition count includes only current-to-unavailable changes between rows
inside the window, so it cannot see that onset at all. Read the two counts with that difference in
mind: the run count can be one higher than the transition count for this reason and no bug, and
the named start time is a lower bound on the outage, not its true beginning.

The line changes
no phone verdict, placement or threshold: the collector's `ok`/`stale`/`unknown` statuses are
the only evidence, and they say nothing about where a person was.

The map draws a `rssi vantages` line first among the derived status lines, directly beneath the
core status: which vantage is answering decides whether the RSSI evidence means anything, so
sensor validity survives the pane cut ahead of the daily-pattern notes (until 2026-12-12 it sat
12th of 13 derived lines and was cut invisibly while the stale Redmi core line showed). It shows
each vantage's latest state and age (found over seven days), then its time-weighted
read-time coverage over the last hour (`% last hour`) and the share of recorded polls that came
back under that reader's own staleness bound (`% fresh at poll`), and — for a
vantage that still has a usable poll — the median age of those rows, or, when the last hour shows a
hole between polls (below), the hole instead. The poll share was labeled `% fresh` until
2026-12-21; "fresh at poll" names that it is judged at poll time, so `past 90s … 0% last hour,
100% fresh at poll` no longer reads as a contradiction (the newest poll can be stale now while
every recorded poll was fresh when written; the line still fits four wrapped rows at live width).
A vantage with no usable poll in the hour carries neither: its verdict is the gap itself
(`no usable poll for ...`), so a median over the one age at the hour edge beside it would read as a
healthy stream:
`redmi10 stale 2.9d (60s bound): 0% last hour, 38% fresh at poll, median 7h;
router-station current 4min (330s bound): 97% last hour, 92% fresh at poll (1 no value), median 2min;
note3 current 60s (180s bound): 98% last hour, 100% fresh at poll, median 1min`.

Both ages in that clause are compact: the median (`31s`, `2min`, `7h`) and the
vantage's own current/past/stale age band the same way (`current 4min`,
`current 60s`, hours as `%.1fh` above an hour and days as `%.1fd` beyond 48 h,
since 2026-12-16) when the live line read `current 309s (330s bound)` beside a
banded `median 2min`. Compact
units also keep the clause on its rows: at live widths the spaced `median 31 s`
split its unit onto a lone fourth wrapped row, and the pane cut showed `median
31` with no unit and no sign of the loss. The bound parenthetical stays raw
seconds (`(450s bound)`).

Three vantages are written by `tools/rssi_table.py`: the Redmi10 body queue
(60 s bound), the router's view of Redmi-10 (450 s), and the Note3 adb
sampler's own Wi-Fi link (180 s, one sampler row per minute). A stale reason
names the age in the map's bands — seconds under two minutes, minutes under
two hours, hours to 48 h, days beyond (`10 min old`, `3 h old`, `2.3d`) — not raw seconds beside a
banded age elsewhere on the pane; the numeric `*_age_s` fields and the stale
bounds stay exact. The Note3
vantage is the sampler path only — it never answers for the Note3 body-app
stream, silent since 2026-10-14 (the `household-phones` duty states it; see the NOTE3 sampler line below). Live 2026-12-15 12:02Z the table read
note3 at -15 dBm, 24 s old, from `note3_samples_run_unit.jsonl`.

The suffix counts the polls in that same last hour that carried no usable value: a poll with
no age, and an aged `UNKNOWN` one (below) alike — both are dead attempts. It is not a
seven-day total: live 2026-12-15 the seven-day scan carried 3,768 dead redmi10 polls, so a
7d denominator read `9% fresh (3768 no value)` beside `33% last hour` while the hour itself
was 20 fresh values of 27 polls. Poll shares, the no-value count and the median now share
the coverage hour; only the latest verdict and its gap since the last usable poll scan
seven days. The latest age
advances the recorded age by the age of the history row, so an old `current` sample cannot stay
current on a rerender. A latest poll without a numeric age reads `UNKNOWN`; its hour share
counts failed polls in the denominator: they lower the share, they do not vanish from
it. The named no-value count shows how much of the (hour's) miss is failed polls rather
than old rows:
`77% fresh at poll (6 no value)` is of the hour's attempts, answered and failed together. The two shares answer different questions.

The `fresh at poll` share counts the age each row recorded when it was written, so it says how many polls
came back fresh, not how much of the retained history is fresh now: every row ages while it sits
in the file. The `last hour` share is time-weighted over the trailing hour: each
usable row (one that carried a value) contributes `[source, source+bound)`, where the source time is the row time
minus its recorded age, duplicate polls of one source collapse, and the union is clipped to
the hour. On 2026-12-12 between 09:07Z and 09:24Z the router-station read
`92% fresh (330s bound)` over 7 days while a read-time row count over the same window
read only 0% still fresh, because most of its rows were hours old: a 330 s bound against
7 days of rows floors near 0% even when healthy, hiding a genuine lull. Recomputed over the
last hour instead, router-station covered 96% of the hour (sources about 321 s apart,
median), so that morning was the poll race, not a lull; the redmi10 covered 0%.

The median age is what the share alone cannot say: the
router-station bound is under two of its polls (about 5.6 min apart, measured on the retained
history), so a healthy router row is often over it when written. On 2026-12-12 the line read
`92% fresh (330s bound), median 2min` while also reading `stale 449s`, and the redmi10 median of 8.0h matched its 57h silence: the share ranks rows
against a bound, the median says how old a typical row is, and the hourly share says how much
of the last hour the vantage actually answered. The latest-age word follows the same race:
an age past the bound but under two bounds reads `past` (the next poll is simply not
due yet — about 6% of healthy router reads land there), and `stale` starts at two bounds, a
full missed interval. On 2026-12-15 the line read `router-station stale 372s (330s bound):
94% last hour` on exactly that race, which is why the band exists.
When the newest router poll is unusable (no age — the router probe holds off after an over-limit
read, so attempts keep landing without a usable client row), the line reads `UNKNOWN; no usable
poll for <gap>` once the gap since the last usable source passes two poll intervals (about
11 min), instead of bare `UNKNOWN`. Live 2026-12-15: `router-station UNKNOWN; no poll for
14 min … 92% fresh` during a self-limit holdoff (last OK poll 00:09:58Z, skipped rows from
00:16Z) — "no poll" read as a dead producer while attempts were landing every ~2 min; hence
"usable". A single failed poll stays bare `UNKNOWN`.
An aged `UNKNOWN` row is dead too, whatever its age: the router vantage writes one with a fresh
age when Redmi-10 is absent from the client list (`device not in router client list`, 360 rows
in seven days with runs to 287 min), and the phone vantage writes one for a clock-lag or stale
row. Freshness judged on age alone read `router-station current 45s` throughout such a run while
no poll carried the phone. The clause now counts only rows that carried a numeric dBm value
as usable sources, so a newest aged `UNKNOWN` names the same
`UNKNOWN; no usable poll for <gap>` past two poll intervals. Dead rows still count as
attempts in the hour's fresh-share denominator (above); the coverage percentage and the
median age describe usable polls only.
A phone-reported `UNAVAILABLE` row (fresh timestamp, no dBm: `phone reports disconnected`)
is dead the same way, but keeps its word: live 2026-12-15 12:13-13:01Z, 26 such redmi10 polls
counted as usable sources read `past 102s: 42% last hour` while the value coverage was ~1%
and the core line said the phone was disconnected. The clause reads
`UNAVAILABLE; no usable poll for <gap>` past two poll intervals, so the reader sees the phone
itself reported it, not a dead producer.


When that hour is under 90% covered and the
polls are a regular stream (at least two gaps, the median gap at most two bounds), a long
uncovered run between polls replaces the median with `hole <run> to <HH:MMZ>`, naming where
the run ended. Only interior runs count — a gap at either window edge does not, since an empty
or thin history is not an outage — and the run must be at least 1.5 bounds long. A sparse
history keeps the median: two rows an hour apart are thinness, not a vantage that went silent
between polls.

A flat phone `UNKNOWN` is often one vantage going stale
while the other stays fresh, so the clause shows the surviving evidence. A vantage with no rows
reads `UNKNOWN (no rows)`; a vantage with rows in the seven days but no usable value in the
coverage hour (every poll in that hour dead: no age, or aged `UNKNOWN`/`UNAVAILABLE`) reads instead
`<vantage> UNKNOWN; fresh share UNKNOWN (no numeric ages; N rows with no value)` — or
`UNAVAILABLE` for the word when the newest dead row is phone-reported — where N is
that hour's dead-poll count, not the seven-day scan's; when
the file is readable but holds no vantage rows at all in the seven days, the whole line reads
`rssi vantages UNKNOWN (no vantage rows in 7d)`. If polls are present but none has a usable RSSI,
it reads `rssi vantages UNKNOWN (no usable RSSI in 7d; polls present)`. A missing or unreadable `rssi-history.jsonl`
reads `rssi vantages UNKNOWN (rssi-history unreadable)`, never silence. It is
derived from history only and reads no sensor.
The `phone Redmi10 acceleration` line names a gap the stream-fresh `status ok` hides: the
collector's ok covers the stream row, not every channel inside it, and the accelerometer
can stop hours before the stream does. The line reads the same read-only coverage reader
the discovery pass uses (`read_redmi10_accel_coverage`), prints `fresh` only when the
newest acceleration row is valid and its age is within the freshness window. That age uses
the same accepted live phone-clock correction as the stream reader described above; a raw
age within 120 seconds needs no correction. The 3 h coverage bins count host-time
positions too: each phone stamp is shifted by the same live-measured lag before it
lands in a bin, so the bins and the freshness age agree on one clock. Otherwise the
line reads `UNKNOWN` with the reader's own reason and
coverage; an unreadable log or a broken reader is `UNKNOWN`, never silence. It changes no
verdict: it says the channel is missing, not that the phone is still.

The `phone Note3 body app` line names the other phone path on the map: a `silent` or `unknown`
body-app stream prints with its reason (the measured silence, banded as minutes under an
hour, hours under a day, days beyond — a sub-hour silence never reads `0.0 days`). When the same
`body/space.json` boundary has no durable node-state entry, or that entry is stale or undated, it adds
`app state UNKNOWN`; silence does not establish whether the app is installed, enabled or collecting. A live
body-app row names the worst receipt age aged by collector lag
(`phone Note3 body app live (receipt N s old)`), so `ok` cannot be read as freshness it
never stated; with no receipt ages it falls back to bare `ok`. It fails closed — with no
phone row at all the line is simply absent, never `ok`. Like the `NOTE3 sampler` line in
the `senses` window above, this is the
body-app path, not the adb sampler: a fresh `phone Redmi10` row never answers for it.
When the phone row's `note3.status` is `unknown`, the newest sampler row is an adb-failure
record, not a reading; the map then prints `; separate adb sampler tried N s ago: UNKNOWN
(<reason>)` instead of a bare age that reads as a working sampler.

When `lsusb` can read the host USB bus, the sampler appends the phone's USB state to that
adb-failure reason (and the `senses` window's `note3` row prints it too), so a reader can tell
a detached phone from one attached with USB debugging off: `phone attached on USB in MTP mode
only (04e8:6860), no ADB interface; enable USB debugging on the phone`, `phone attached on USB
(04e8:<product>), adb does not enumerate it; enable USB debugging on the phone`, or `phone not
present on host USB`. When `lsusb` is missing or fails, no note is added.


The `rssi` line uses the Wi-Fi level only. A study beside it asks whether the
*jitter* of the same phone's RSSI follows camera-seen activity better than the
level does: the `rssi-motion` duty re-runs it hourly over 15-minute buckets and
writes `senses/map/rssi-motion.json`. Every run also refreshes a senses archive
of the router-station client (`senses/map/router-station-redmi10.jsonl`, the
Redmi-10 rows from `network/router.jsonl`, one per poll) and writes the
router-station result (`senses/map/rssi-motion-router-station.json`); the exit
code follows the requested vantage only. A bucket counts as active when a room's
camera activity reaches that room's own 90th percentile, the score is AUC (0.5
is chance), and the null is the same score with the RSSI shifted by whole days,
so a shared daily rhythm cannot pass for a signal. A bucket at the sensor floor
is never a camera label: post-fix the study drops a bucket whose pairs are all dim
(`dim_pairs` present, no measurable `frame_pairs`), while a mixed bucket stays even
when its mean luma is dragged under 20; pre-fix buckets (neither key) fall back to
mean luma under 20, and a bucket with no recorded luma stays. The verdict is `SIGNAL`,
`NO_SIGNAL` or `UNKNOWN` (missing, stale or too little data); it measures
correlation with the camera, not presence or room. Beside that pooled verdict
the study also writes `stratified_by_hour`: the mean over UTC hours of the
per-hour AUC, under the same day-shift null, so the daily rhythm cannot carry
the score. It reports `hours_used`, and the pooled verdict does not depend on
it. The first run (2026-11-25, 881 buckets) read `NO_SIGNAL`: variance scored
0.60 against 0.48 for the level, but p was 0.12 against the day-shift null. The
map footer now reports the fresh router-station house result, its pooled and
hour-stratified p values, and the number of buckets with phone motion UNKNOWN;
it labels this as a house-wide correlation only, not room presence or occupancy.
The text pane's core status also carries a compact
`rssi-motion router-station: <state> ...` line directly before `map confidence`
so the 41-row cut cannot drop the verdict (the SVG footer keeps the fuller
line); it reads UNKNOWN for a missing, unreadable, malformed, stale or
incomplete report, adds the failed gate clause on `NO_SIGNAL`, and appends the
60-minute companion's state (`60m SIGNAL`/`NO_SIGNAL`, `60m UNKNOWN pre-start`
before its probe start, `60m UNKNOWN (no usable camera coarse buckets yet)`
after start while no camera coarse bucket is usable, otherwise `60m UNKNOWN` plus
the companion's own reason and progress when present (`60m UNKNOWN need >= 300
joined buckets and >= 20 active (49 joined, 8 active so far)`); a missing or
malformed companion file adds nothing). The line labels its age
`input RSSI <age> old` (since 2026-12-27): it adds the report's own age to
`newest_rssi_age_s`, the correlation input row, and the 6 h staleness gate
judges that combined age. The `input` prefix keeps it distinct from the
router-station vantage's `current`/`past`/`stale` age above, which judges the
poll log's newest usable poll; a stale correlation input does not mean the live
poll is stale.
The day-shift null uses 24 whole-day shifts, so the smallest p it can report is
0.04: a `p=0.04` means the observed score beat every shift, not that it was 24
times stronger, and one lucky shift would move it to 0.08. Beside it the line
carries `p ... vs rotation null`: 200 circular rotations of the RSSI series by
random whole-bucket offsets, which keep the series contiguous (and so its own
autocorrelation) while breaking its alignment with the label. It is not limited
to 24 draws (smallest p 0.005) and does not assume the only confound is the
daily rhythm; on the 2026-12-22 router-station report the day-shift p was 0.04
(the floor) while the rotation p was 0.01. Read either p beside the AUC, which
has no such floor. A `NO_SIGNAL` footer or signal line names the verdict gate
that failed whenever the report carries the best variance feature, its AUC, p
and lead, e.g. `NO_SIGNAL (gate failed: auc 0.587 < 0.60)` on the 2026-12-25
router-station report; a report missing those inputs gets no gate clause
rather than an invented threshold. The router-station archive samples the
client only every ~5.6 min, so each 15-minute bucket holds 2–3 RSSI rows
(median 3): downsampling the dense Redmi10 stream to 2–3 rows per bucket in
30 trials lowered its `rssi_std` AUC from 0.608 to a mean of 0.565 (range
0.528–0.585), and on the same 1,450 joined buckets through 2026-12-21 the
dense stream scored 0.608 while router-station scored 0.579. A router-station
AUC just under 0.60 is therefore sparse-sample attenuation of the same
relation, not evidence that RSSI variability carries no signal; the 0.60 gate
stays fixed rather than being moved after the result is seen. The
hour-stratified p compares a mean over hour
strata, and each shift can keep a different set of hours usable
(`hours_used`; on the 2026-12-09 router-station report the observed set had 18
hours and the shifts kept 0 to 21), so it is a coarser screen than the pooled p.
Missing, stale, malformed or incomplete reports stay UNKNOWN. AUC and p values
outside 0–1, non-integer counts, or an active count greater than the joined
count make the summary malformed and keep it UNKNOWN. A stale vantage's own line
names its vantage (`UNKNOWN (redmi10) newest RSSI row is ...`), so a reader who
meets the signal line alone knows which stream stopped and is not left to infer
it from the retained result file. The adopted router-station
result is separate from the Redmi10 phone-vantage result, which remains UNKNOWN
when its RSSI row is stale.
The one aggregate line the duty prints follows the phone vantage, carrying the
router-station verdict when the phone is `UNKNOWN` and the router is not. That
clause says "vantage is current" within the map's 450 s router freshness
bound, and also within two bounds (the same ordinary poll race the map calls
"past": the router polls about every 5.6 min), where it says "current (newest
row 7 min old, ordinary poll race past the 7 min bound)"; past two bounds, or
with no recorded age, it reads "verdict retained (newest row 60 min old, past
the 8 min freshness bound; not current)" and still carries
the router's numbers, since the hourly producer makes the retained verdict the
common case most of the hour. The 6 h study validity bound is unchanged.

Beside the 15-minute study the `rssi-motion` duty also runs a prospective
60-minute companion for the router-station vantage (experiment
`rssi-motion-60m`, started 2026-12-26, decision due 2027-01-25): each run writes
`senses/map/rssi-motion-router-station-60m.json` and prints a third line
`rssi-motion companion 60m (bucket 3600 s, prospective since 2026-12-27T00:00:00Z): ...`.
The 60-minute window was chosen on sampling grounds (about 10 rows per bucket
instead of 2-3) after an exploratory coarsening analysis of the retained
router archive found 15-minute attenuation; the fixed 0.60 gate, the day-shift
and rotation nulls, and the 300 joined / 20 active minimum are unchanged, and
`MIN_RSSI` is scaled to 8 rows per coarse bucket. Only data accumulated at or
after 2026-12-27T00:00:00Z is judged: earlier router rows and 15-minute camera
buckets are dropped, a coarse window needs at least 2 of its 4 camera
sub-buckets and its activity is their mean, and a room's active threshold is
its p90 recomputed over the post-start coarse series. Until 300 joined coarse
buckets exist the companion reads UNKNOWN with its joined/active progress; it
never changes the map footer, which keeps the 15-minute router verdict.
Gate power (field-review simulation, `SITE_HOME/analysis/rssi-motion-60m-power-20261226.md`;
corrected for day-shift null truncation by independent recheck
`SITE_HOME/analysis/rssi-motion-60m-power-recheck-20261226.md`): because `study()`
shifts each ±12-day null and keeps only overlapping buckets, at this gate
P(SIGNAL) at 300 joined is only about 0.19-0.27 for a true AUC of 0.60 and
0.48-0.54 for 0.65 (0.40-0.48 and 0.89-0.94 at 600; the earlier 0.43 / 0.80
figures came from a non-truncating null model), so `NO_SIGNAL` at the 300-bucket
minimum is inconclusive for an effect at the 0.60 gate, and it can never refute
a true AUC of exactly 0.60 because the gate threshold equals that effect. The
pre-registered decision rule for 2027-01-25: `SIGNAL` adopts the 60-minute
window as the router-station consumer; `NO_SIGNAL` with fewer than 600 joined
buckets continues prospectively to 600 with decision date 2027-02-15;
`NO_SIGNAL` with at least 600 joined buckets retires the companion (power about
0.9 or more against a true AUC of 0.65 or higher). Short-accrual branch (added
2026-12-31 before any verdict, companion still UNKNOWN): the host was down
2026-12-27T18:07Z–2026-12-31T07:58Z (journal boot boundary; router archive gap
86.9 h), leaving 21 of 300 joined buckets on 2026-12-31 at the historical
12–15 joined/day rate, so 300 arrives around 2027-01-19–23 with little margin.
If fewer than 300 joined buckets exist on 2027-01-25 (companion `UNKNOWN`), no
verdict is taken; the study continues prospectively on the same
post-2026-12-27T00:00:00Z data until 300 joined exist (decision date moved to
2027-02-15, or to the date of the first run with 300 joined if later), then the
same rule applies.

The same form covers a vantage whose study has no usable AUC: it reads
`UNKNOWN (router-station) too few joined buckets`, not a bare reason that reads
as if the whole signal had no evidence.

The `measured ... ago` part of that line is the vector's real age, printed in the map's bands
(seconds under two minutes, minutes under two hours, hours beyond; the same form the tile map
uses). The Redmi10 stamps rows with a clock that runs about 150 s behind the host, so the
map subtracts the lag measured by `rssi-table.json` and prints the phone-stamp offset (still exact
seconds) and raw stamp age beside the corrected age. The SVG footer
prints the same banded ages. Without a usable lag, or when the corrected age passes the 180 s limit, the vector reads `UNKNOWN` with the reason; a raw
stamp age above the limit alone is not a stale sample.

The SVG footer summarizes the router-station Redmi-10 archive: the median on
its first and last observed dates, the least-squares drift in dBm per calendar
day, and the observed-date count beside the inclusive calendar span (for
example, `2 observed dates/3 calendar days` when one date has no usable rows). A
negative slope means the signal weakened. It also gives the number of usable
samples on the latest observed date, the rows behind that date's median. A
missing archive or fewer than two observed dates with usable Redmi-10 rows reads
`UNKNOWN`, not a zero slope; malformed rows are skipped and counted when enough
daily data remains. This is an SVG footer line, not one of the terminal tile
map's derived status lines.

The `audio livingroom` line is a derived freshness, not a person or transcript
claim. It reads a bounded tail (200 KB, about 70 minutes) of the living-room
audio log and prints the age of the newest speech row alongside the newest
listener row, or `no speech in last X` when no speech row is present;
`speech X ago` counts a row whose status is `HINT` or `NO_HINT` (`NO_HINT` means
speech was heard without a hint word), and the line ends `(not a person claim)`.
A `SILENT_OR_DROPPED` row was never transcribed: the energy gate dropped it
below RMS 300. When the newest row is one and an earlier row was analysed, the
line adds `last analysed Y ago; dropped at gate` (or `newest segment dropped
at the energy gate, no analysed audio in tail` when the tail is all dropped).
The order and short drop clause keep both facts in the map's reserved one-row
audio cut; the median RMS of the tail's dropped rows
(`dropped rows here median RMS M (gate 300)`) follows below that row and
bounds `no speech in last X`
by the oldest analysed row, not any listener row. The median is there because
the living-room mic's own floor sits near the gate (tail median 232 over 172
drops; daily medians 206-270 over 36 days), so a bare "dropped as silence"
would read as a quiet room when the gate, not the room, decided the row.
Inside that span the analysed rows can still be sparse — a long stretch where
the energy gate dropped segments — so when the largest gap between two
analysed rows that contains a dropped segment exceeds three minutes, the line
adds `analysed gap up to Z inside that span (N dropped segments)`, naming
that gap's dropped count. A long gap with no dropped rows inside is a
listener pause, not a gate gap, and is not named here.
It also prints a seven-day wake-word hint count,
`wake-word hints N in 7d, newest Y ago`: a hint is the listener hearing the wake
word, and the age is that of the newest one, so "heard yesterday" cannot read as
first dated row older than seven days (or at 40 MB, since the log grows about
2.5 MB a day), and counts living-room `HINT` rows inside that window. When the
40 MB cap, not the window, ends the scan, the line reads
`wake-word hints N in latest X MB searched (7d cutoff not reached, oldest scanned Y ago, newest Z ago)`
so a capped count is never read as a full seven days; an unreadable log reads
`wake-word hints UNKNOWN`. Undated rows are skipped because they cannot locate
the window edge. A listener row older than 150 seconds, a missing log, a
malformed or partial row, or a log with no dated living-room row reads
`audio livingroom UNKNOWN` with the reason. When that age is over 60 seconds, the
line also names the median gap between the recent listener rows, as
`rows N s apart here`: a listener row's time is its segment start and rows appear
only when a cycle finishes, so a slow cycle (rows 40–90 s apart) can be told apart
from a stopped listener. The clause is omitted when the tail holds fewer than three
rows, and it never assumes a cadence.
Separately, the line names how much of the last 24 hours left no living-room audio
row evidence at all: it reads the log backwards to the 24 h boundary (not only the
200 KB tail), counts the minutes in gaps over 60 seconds between consecutive
living-room rows (including the lead-in from the window start and the trailing gap
to now), and appends `unheard N min of the last 24 h` when that total is nonzero;
on the map status line the clause sits immediately after the listener-row
age (before the slow-cycle, dropped-gate, sparse-analysed and hint
clauses) so the reserved pane row carries the day's blind time.
When gaps over 15 minutes (the notable ones) happened, the clause also names
how many, the longest and when the latest ended, plus any containment trip
record retained inside a gap, as `a containment trip record falls inside each
gap` or `a containment trip record falls inside 1 of 2 gaps`. The wording
states only where the record sits, never that the trip caused the whole gap:
one brief trip inside a 19-hour host-downtime gap is recorded there and says
nothing about the rest of the silence.
A notable gap that the responder log's spoken and ack rows cover, all but 30 seconds
of it, is named as Mishe's own speaking pause (`it is Mishe's own speaking pause
(listener muted while a line plays; not a fault)`; `each is ...` when every notable
gap is one, and `N of M are ...` for a mix). The listener mutes itself while
`speaking.lock` holds, so that blind spell is by design. A gap the rows do not cover
gets no such name and is still reported as unheard time.
A fully heard day adds nothing; a readable log with no row in the window reports
the whole day unheard, and an unreadable log prints `unheard UNKNOWN (audio log
unreadable)` rather than zero. The stale-row `UNKNOWN` line carries the same
clause after its reason, so a containment-trip gap is not hidden by a fresh row at
the end. When the listener's own status file
is fresh, says `LISTENING`, and shows capture coverage of at least 90% with
analysis coverage at least 10 points lower, the stale line adds
`mic capture N%, analysis N% (analysis behind)`: a slow transcriber can leave
the newest analysed row old while the microphone is still capturing. Both cases
stay UNKNOWN, and the clause is omitted when the status file is stale, absent or
does not show that gap. When a household stop is active (`audio-suspend.json`
holds a future `until`), the stale line instead adds `capture suspended by a
household stop until HH:MMZ`: the listener records the stop but writes no
analysed rows while it holds, so the row age alone would read like a dead
listener. An expired or unreadable stop record adds nothing and the line stays
the plain UNKNOWN. This is separate from the `LISTENER` line in the
`senses` window above, which is the listener process's own heartbeat; neither
draws audio content.
The `level` sparkline under the sound rows is on a fixed scale
(`MIC_FULL_SCALE_RMS`, 2000), not scaled to the loudest row in the window:
equal heights mean equal loudness across windows, and a quiet window at or
below the gate reads near the floor instead of filling the scale (live
2026-12-13: rows dropped at RMS 217 and below drew a full-height block).
Levels above full scale cap at the top block rather than stretching the rest.

The `night prior 21-05Z` line checks the assumed sleep window against measured
hourly living-room light and camera movement over the whole window. It reads
`fits` when both the darkest and quietest hours fall inside 21-05Z (the
darkest living-room hour is usually 03Z, inside the window); otherwise it prints
`unvalidated` with the measured hours, the window means, and which hours fall
outside. The reserved first row is a complete compact summary, such as
`fits: darkest 03Z luma 16 (living-room); quietest 04Z activity 0.002`; the two are separate
minima and often different hours, so one
hour's luma beside the activity read as if that hour were both. The darkest hour
comes first, and its hour before its luma, so both minima remain on the first
wrapped row when space is tight. A crowned
hour is a median's pick, not a per-night fact: hours within 15% of the minimum
are named beside it, nearest first, at most three with `+N` for the rest
(`03Z luma 16, 02/04Z 18`). They share one value only when every named hour
rounds to it; otherwise each carries its own, so the cap never hides that the
third is lower. Live 2026-12-13: luma 03Z 16.0, 04Z 17.6, 02Z 18.2, while the
raw living-room frames made 03Z the darkest hour on only 16 of 37 days
(02Z 11, 04Z 10). The verdict
parenthetical opens with `living room luma only`, because
the luma curve is one camera's, and it is said first: the pane keeps this line's
first wrapped row only, so a scope clause at the end was cut before a reader
ever saw it. The quietest hour is chosen only from buckets above floor luma
(mean luma at least 20): a bucket at the floor cannot crown it, because motion is
unmeasurable there and the number sits at the sensor floor, so counting it crowned
whichever night hour had the most dim rows (live: 04Z with 101 of 161 rows dim,
while the lit rows made 03Z quietest). Post-fix all-dim buckets carry no activity
number at all, and the mean-luma guard still drops pre-fix floor buckets on disk. When the crowned
hour rests on fewer than 30 above-dim rows the line adds `only N above-dim rows
there`: the median is thin evidence, not a rhythm. Dim buckets still count in
the pooled row exposure. When the newest valid priors artifact has bedroom night counts,
the line also appends `bedroom camera N% no usable frame`: the rounded share of assumed 21-05Z bedroom camera
hours without a usable frame. It sits beside the pooled activity exposure because the
learned-prior line may be cut from the short terminal pane; absent or malformed counts
leave the clause out. It prints `timing UNKNOWN` when either hourly curve is missing, older
than 30 minutes, or has no hour in the window, and
`UNKNOWN (renderer publishes a different window)` when a renderer marker carries
a different sleep window — so no window is judged that nobody agreed on. The
saved map file and the terminal `senses-map` pane draw their derived status
lines from one shared builder, so a reader sees the same lines and the same
fail-closed UNKNOWNs in both. The night prior that the map draws comes
from `senses/map/priors.json` (written by `tools/map_priors.py`). An hour uses
the learned value only when the prior file has a timezone-aware `generated_utc`
no more than 48 hours old and not future-dated, the gate for that hour's window
is adopted (`night_gate` in 21-05Z, `day_gate` outside it), that hour has at
least 20 held-out samples (`heldout_n >= 20`) from 20 distinct dates, and the
learned value beats the hand-set prior; otherwise the
map keeps a measured room level or the hand-set prior (the refusal rules below) and
its label says which (`room level prior` or `hand-set prior`). The label
includes the retained adoption reason when available, or names thin per-hour
evidence and a held-out loss, so a reader can tell why a learned value was
withheld. A stopped feature-update chain therefore cannot leave an old learned
value presented as current.

Learned prior fields also carry a forward slice: `forward_n`, `forward_days`,
`forward_brier_learned`, `forward_brier_hand_set` and `forward_confirmed` score the
newest 7 held-out days of the same leave-one-day-out rows against the hand-set
constant, and a gate whose slice scores worse is written `adopted: false` with a reason
ending `refused: the newest 7 days (N hours) scored learned Brier X against hand-set Brier Y`. The
aggregate averages all past days; the newest days are the closest evidence about next
week, so the reader sees a gate that won on average but not lately as not adopted.
The slice is absent when it has fewer than 8 hours or 5 dates. A recorded `level`
carries the same slice: `forward_brier_level`, `forward_brier_hand_set` and
`forward_confirmed` score its constant rate against 0.4 on the newest 7 held-out
dates, and `forward_confirmed: false` refuses the level (the renderer and the day-floor
line keep the hand-set 0.4) because the newest week contradicted the aggregate win
(live 2026-12-26: living-room day 0.523 scored 0.2554 against 0.2389 on 109 hours/7
dates and bedroom night 0.310 scored 0.2861 against 0.2600, so both levels are
refused; bedroom day 0.543 scored 0.2530 against 0.2574 and was kept; living-room
night recorded no level). A level written before this field existed (no `forward_confirmed`) keeps the
aggregate-validated verdict.

The pooled activity median weights every above-dim 15-minute row equally
(dim rows count only as exposure, above), so the quietest
hour can be the room that wrote the most rows rather than the apartment's
quiet: live 04Z had 144 living-room rows against 15 bedroom ones (pooled median
0.0015, bedroom alone 0.0183), and weighting the two rooms equally makes 03Z the
quietest hour instead. When one room wrote more than half the quiet hour's rows
and more than one room reported it, the line appends
`(pooled median; N% of rows <room>)`; a one-room hour already reads
`from <room> only`, and a balanced hour claims no share.

The separate `bedroom quietest` line summarizes the retained bedroom
camera-activity buckets by UTC hour: it reports the lowest and highest per-hour
median, total buckets and newest-bucket age, the age in the same banded form the
tile uses (seconds under two minutes, minutes under two hours, hours to 48 h,
days beyond; since 2026-12-16, not an unbanded `%.1f h old`). It also compares weekday and
weekend busiest hours using dated buckets, considering only hours with at least
two samples within that group; it names both peaks when they differ and stays
silent when they agree or either series is too thin. When the living room's
quietest hour differs from the bedroom's, it appends `living room quietest at
NNZ`, computed from that room's buckets under the same gates (a missing or
stale curve, or fewer than 24 living-room buckets, draws no contrast). A missing
or older-than-30-minute activity curve, fewer than 24 usable bedroom buckets, or
no dated bucket in the past reads `UNKNOWN` rather than guessing. The newest-bucket
age counts only buckets that carry a usable offset-aware `utc_iso` timestamp in
the past, including a UTC `Z` suffix; a bucket with no valid date, or a
future-dated one, is not aged. Buckets at the sensor floor never rank an hour:
post-fix a bucket is dim only when its pairs are all dim (no measurable
`frame_pairs`), so a mixed bucket whose mean luma is dragged under 20 by dim
frames still counts — its activity rests on measurable pairs; pre-fix buckets
(no `dim_pairs`/`frame_pairs` keys) fall back to recorded `mean_luma` under 20.
The medians, weekday/weekend peaks, day depth, the 24-bucket gate, the
newest-bucket age and the living-room contrast are all computed over above-dim
buckets only, the same exclusion the night-prior pooled median applies
(live 2026-12-15: bedroom 23Z crowned quietest at 0.0059 with 19 of 60
buckets dim, above-dim median 0.0118; the above-dim quietest is 16Z). A pre-luma
bucket with no recorded `mean_luma` stays evidence, as in the pooled median, so
pre-luma curves keep their readings. These are camera-activity rhythms, not claims
about a person's sleep or presence.

The line also states how many days each hour's median rests on (`days per
hour N-M`, naming the thinnest hour when hours differ). A median over many
days barely moves for one odd night, and the bedroom camera is unreachable
most nights while the Mac sleeps, so night hours rest on a handful of days
while daytime hours rest on dozens; a peak taken from a one-day hour reads
as thin. The count is distinct UTC dates of dated usable buckets, and an
hour with no recorded count is not assumed deep: an hour that produced
buckets but no usable date rests on no recorded day, so it is left out of
the range and the line says `(N hour(s) uncounted)` instead of naming a
thinnest hour that would then be false.

That prior uses a crude activity proxy, not an occupancy claim: an hour is active when its
camera-motion reading is above the median of its training hours. Validation holds out one
UTC date at a time and fits on every other date. Each fold therefore chooses both its median
and its per-hour rates without any row from the day being scored; including held-out hours
in either fit would manufacture a win. The deployed prior uses hours with a numeric motion
value and at least one usable camera frame; a frame-less row is excluded even if it carries a
motion number. A pre-fix hour whose every frame is under luma 20 (no `dim_pairs` key,
`luma_max` below 20) is likewise excluded: its motion rests on sensor-floor pairs, so it is
unusable evidence, not a still hour — though it still counts as observed night supply in
`room_hours` (see [Household feature store](household-features.md)).
This is leave-one-day-out evidence, not a prospective trial. The learner runs per camera
room: `rooms.<key>` holds one room's prior and its own night gate in
`rooms.<key>.night_gate`, and `room_hours.<key>` the availability counts behind that gate,
so a blocked camera in one room cannot make another room's gate look thin.

The `learned night prior (bedroom)` line reports the bedroom gate, the room whose
night prior the renderer scores at night, and its verdict is the rule a reader
needs: an hour is in use only when the aggregate gate is adopted, the hour has at
least 20 held-out hours from 20 distinct dates, a numeric `p_active` above 0.4 and
a score that beats the hand-set prior. A cell without `p_active` can clear the
counts and still not count. The 0.4 threshold is the renderer's hand-set night
prior (`map_render.NIGHT_BEDROOM`): a value at or below it cannot raise the
maximum over the fallback, and the rule is separate from the held-out Brier
comparison that decides whether the cell beats the hand-set rate in validation.
A daytime bedroom hour never counts: the renderer asks for this prior only in
21-05Z (it reads the living-room prior in the same window and keeps the higher)
and uses the living-room prior by day. Both the 20-hour/20-day gates and the
aggregate's adoption state are shown, so a cell that clears a gate cannot make a
thin aggregate look adopted.

The line prints its clauses in this order:

- the adoption verdict, `adopted`, `not adopted` or `adoption UNKNOWN`, from the
  room's own night gate;
- `best Nh/20 Nd/20` for the one night hour with the most held-out hours, then
  dates: one hour's counts, not the night's;
- `night Nh/Nd (…)` for the aggregate across the assumed night. Once the day count
  is met the parenthesis names what still holds it back rather than a gate the
  night already passed: `days met, Brier not beaten` when the aggregate is refused
  on held-out Brier, `days met, hour count short` when it is adopted but has fewer
  than 20 held-out hours, `days met` when both hold. Below the gate it reads
  `need 20d`, with `, camera Nd` appended when the artifact holds fewer
  camera-available nights than the gate: an independent date exists only where the
  camera produced a usable night hour, so a blocked camera caps the gate and more
  data alone will not close it (`room_hours.<key>.camera_night_dates`, written by
  `tools/map_priors.py`). The `best` clause is dropped when that ceiling rides
  here, to stay inside the pane;
- `, N% of camera-night hours with no usable frame` inside the same parenthesis when
  `room_hours.<key>` carries the `night` and `night_unavailable` counts: one usable
  night hour per date satisfies the day count while most of the night goes
  unobserved;
- `; and the margin is not significant once night hours are clustered by date
  (t N, learned side|base side)` after the parenthesis when the gate's
  `clustered_significant` is false: the adoption verdict is a pooled Brier margin,
  and hours are not independent rows (each date is a cluster), so a margin that
  does not survive per-date clustering is unconfirmed. The clause names the side
  the t favours and is absent when the artifact carries no clustered evidence
  (older artifacts never scored it) or when the margin is significant;
- the verdict: `Nh usable, rest hand-set`, carrying `(level-only)` when the
  learned Brier does not beat the no-hour night base rate, so the per-hour cells
  add nothing over one rate; `hand-set only` when no hour is in use; and, when
  hours clear the hour gates but none is in use, `Nh clear the hour gates, but the
  aggregate is not adopted: none in use`, `… but none beats the hand-set prior:
  none in use` for an adopted aggregate, or `… but the aggregate's adoption is
  UNKNOWN: none in use`. A gate with no adoption verdict is never called `not
  adopted`.

Legacy artifacts without the validation marker or day counts, and missing, stale
(over 48 h), future-dated or malformed artifacts, read `UNKNOWN` or keep the
hand-set value, never a zero. A cell whose field is present but not a number is
malformed evidence, not thin: the whole line reads `UNKNOWN (malformed night hour
cell)` rather than reporting the other hours as if the artifact were sound.
The next line, `learned Brier (bedroom)`, names the accuracy gate the count line cannot fit: it
prints the artifact's held-out Brier score against the hand-set one, and against the night base
rate when the artifact carries it (`learned Brier (bedroom):
0.227 vs hand-set 0.222, night base 0.216 — learned less accurate, hand-set kept`), so a reader can see that
clearing 20 days alone would not adopt a less accurate prior. Beating the hand-set constant is
the adoption test, not proof of an hour shape: a flat per-hour prior can win on the room's level
alone. The artifact also carries `brier_night_base`, the score of one night rate fitted per fold
on the training side; when it is present the line prints it (`… vs hand-set 0.244, night base
0.220 — beats both on held-out night hours`) and calls a win over the constant that does not
beat the base rate `level, not hour shape`. A loss to the constant still prints the base rate
when the artifact carries it (`… 0.227 vs hand-set 0.222, night base 0.216 — learned less
accurate, hand-set kept`): losing says only that the constant is kept, not which of the three
scores is best. An artifact without that field keeps the hand-set
wording: its shape was never scored. The line reads the same fresh, validated artifact as the
count line, from the same room's own gate, and reads `UNKNOWN` when either Brier score is
missing or not a number; it does not change the renderer or the gate.

The `senses` window's `MAP LEARNED PRIORS` line (`household_view.map_priors_line`, added
2026-12-25, gate-aware the same day) summarizes beside `MAP EVIDENCE` whether
`senses/map/priors.json` is fresh and adopted. A fresh adopted artifact prints
`fresh, N adopted hour prior(s) (of M room-hours); newest <age> old; held-out down to N days`
(or `newest per room <min> to <max> old` when the rooms' newest camera hours differ, or
`newest age UNKNOWN` / `held-out days UNKNOWN` when the artifact lacks `room_hours`),
counting an hour as adopted only when the renderer would read it as a learned hour prior:
its room's `night_gate` (21-05Z) or `day_gate` (outside) is adopted for that hour's window,
and its cell has `beats_hand_set` true, at least 20 held-out hours from at least 20 distinct
dates and a numeric `p_active`. Missing or unreadable files and files with no
`rooms` map omit the line; an mtime outside the 30-minute freshness bound reads `stale (no
fresh learned priors file)`, and an undated, naive, future-dated, non-`leave-one-day-out`,
over-48-hour or no-adopted-hour artifact reads `hand-set` or `stale` rather than claiming
learned priors. Like `MAP EVIDENCE`, its row is protected from the closing-pane cut.

The `senses` window's `PATTERNS` line (`household_view.patterns_line`, added
2026-12-25) replaces the old static "collecting … none claimed yet" promise beside
`BRUNO` with scores from `spatial/work/household/patterns.json` (written by
`tools/household_patterns.py`). A missing or unreadable file or one without a
`hypotheses` list renders as `PATTERNS: UNKNOWN (no pattern scores file)` instead of omitting
the line. Freshness is read from `generated_utc`, not the file mtime: the
`household-patterns` duty re-scores hourly (scores are still retrospective, not
held-out), and a 30-minute mtime gate hid its scores almost all the time.
An undated, naive or future-dated `generated_utc` reads `hand-set`, and scores
older than 48 h read `stale`. A
hypothesis counts as scored only when it has a positive `n` plus numeric
`hit_rate` and a two-element numeric Wilson `interval95` (a partial count such
as `n=1` with no interval stays unscored); it is supported when its interval
lies entirely at or above 0.5 and rejected when entirely at or below
0.5, with up to two hypotheses in each verdict named together with their hit
count (`id hit 3/49`; hits taken from `hits` or derived from `hit_rate * n`);
a scored hypothesis whose interval spans 0.5 is named as inconclusive with its
hit count. Hypotheses are otherwise only counted, never guessed by name, and
`tools/household_patterns.py` scores H2 (daily living-room evening peak) and
H4 (lights-out within 30 min of the last measurable living-room motion; a
lights-out event is a lit run then a dim run each at least 30 min, motion is a
lit frame pair whose grid change exceeds 0.02, and an event with no measured
motion stays unscored). When any hypotheses are
unscored the line says `<scored> of <total> scored` and ends with
`<unscored> UNKNOWN (no verdict yet)`. With no scored hypothesis the line
reads `fresh, no hypothesis scored yet`. Like `WHERE IS ILYA`, the row is
protected from the closing-pane cut.

Each window is gated in its own window. The renderer consults `night_gate`
only inside 21-05Z and `day_gate` only outside it (`map_render.room_prior`),
so neither window's adoption licenses the other's hours: an artifact with an
adopted night gate but no day gate (written before the day gate existed)
fails closed to the hand-set 0.4 by day. The learner scores both gates with
the same pooled rule (beat hand-set 0.4 and the window's own base rate, on
at least 20 held-out hours from 20 dates).

What a refused window keeps is the room's level, not always the constant. The learner
records `level` (the window's own base rate, its held-out score and the hand-set score)
whenever that rate beat the hand-set 0.4 on at least 20 held-out hours from 20 dates, and
the renderer falls back to it for an hour whose window's gate is refused, but only when
that gate carries a non-empty `reason`: a refused gate with no stated reason, like an
artifact with no level, keeps the hand-set 0.4. An adopted gate also falls back to the
level when the hour has no cell at all (`room level prior 0.53 (… adopted gate, no
usable prior for this hour)`), while a thin or malformed hour cell under an adopted gate
keeps the hand-set 0.4 (that hour's own held-out evidence is what withholds it). On 2026-12-18 the constant was
the worse guess in every window it could be scored for: bedroom day 0.2696 against the
rate's 0.2479, bedroom night 0.2177 against 0.2085, living room day 0.2657 against 0.2494;
the living room's night rate (0.2464) did not beat 0.2451, so that window keeps 0.4. A
refused hour reads `room level prior 0.53 (… room level (activity rate) 0.530 kept)` instead of
`hand-set prior 0.4 (…)`. A level without the day floor, a non-numeric value, a
`forward_confirmed: false` newest-days loss (see the forward slice above) or an
artifact written before this block still keeps the constant.

Those two lines name their room because a third line borrows the other one. Both
windows read both rooms: Ilya's and Rozalia's guesses take the higher of the
bedroom and living-room hour priors, each room under its own window's gate
(`map_render.add_guesses`, `_best_hour_prior`), so the pane can truthfully print
`hand-set only` for the bedroom while a guess is driven by an adopted living-room
value, or the reverse. The `learned day prior (living room)` line names the living
room as its scope, its day adoption verdict (`adopted; 8 hours usable, 5 drive
a guess`) and the held-out counts behind that verdict, or `not adopted` plus the
value a day guess keeps when the day gate is absent or not adopted: the other
room's adopted day gate when it has one, otherwise the refused window's measured
level (`room level 0.53 is the floor`) when that gate carries a non-empty `reason`,
a level beat the constant and its newest-days forward slice did not lose
(`forward_confirmed` is not false), else `hand-set 0.4`.
The usable count follows the renderer exactly: only a cell whose hour clears the
same 20-hour/20-day and accuracy gates and has a numeric `p_active` counts,
because those are the only cells `room_prior` consumes: a cell that clears the
gates with no `p_active` keeps the hand-set 0.4 in the renderer, so the line does
not count it. The second count is narrower: the guess keeps a prior only when it
beats the hand-set 0.4 fallback and the other room's prior for that hour, so a
learned hour at or below either is counted as usable only. Read the two numbers
separately: `usable` is what the gates admit, `drive` is what a person's guess
can actually consume.

Both adoption lines also carry the clustered check when the artifact has it. Hours
are not independent rows: each UTC date contributes a cluster, and a pooled
Brier margin can be carried by a few high-residual days. The learner scores the paired
per-hour difference (learned minus base, both from the same fold) averaged per date and
records the t of those date means as `clustered_t` (with `clustered_mean`,
`clustered_se` and `clustered_significant`: the mean is on the learned side and |t|
clears 2). The clause's sign matters: the t is printed with the side it favours,
`t 0.51, base side` for a positive t (the learned prior was worse than the base once
dates are the unit), `t -1.11, learned side` for a negative one (it was better; a bare
number used to read as a weak win whatever its sign), and `no t recorded` when no t
was recorded (the se was zero). Each
window is scored against its own window's base rate and cites
its own gate's t: the bedroom Brier line cites the night gate's t (`… not
significant once night hours are clustered by date (t -1.24, learned side)`), the
day-prior line cites the day gate's t for its own window, and — only when a
living-room night hour actually drives a guess — the same line also cites the
night gate's t for the night hours it consumes. Citing the night t *as* the
day verdict would judge daytime hours against the night rate; naming it
separately for the driving night hours does not. A gate without the fields
keeps the older wording, since its margin was never clustered. The check is an
adoption rule for a shape win: a prior that beats both the hand-set constant and its
window's base rate pooled is adopted only when the per-date mean is on the learned
side (significant, or every date agreeing exactly). A mean on the base side refuses
it (`learned hour prior Brier 0.2451 beats hand-set pooled, but the margin does not survive
clustering by date (t 0.31, base side): room level (activity rate) 0.533 kept`, live
2027-01-02); a learned-side mean that is merely not significant keeps the adoption and says so (`pooled win; not
significant once hours are clustered by date (t -1.25, learned side)`). A win that is
only the level (does not beat the base rate) is decided before this check, as above.

The existing `household-features` duty refreshes `priors.json` after every successful hourly
store update, using the same clock. A learner failure fails that producer with `priors_error`
instead of leaving an old artifact looking fresh; the map's 48-hour gate remains the outer
freshness bound.

The `network` window is watched by its own duty: `network-window`
(`duties.json`, every 300 s, `max_age` 900 s, resolver `network`) runs
`checks/network-care.py window`. It is RED when the `plants:network` window is
missing, when its pane is dead or is not running `tools/network_view.py`, when the
pane's live process no longer matches the view's recorded pid and start time, or
when the running copy of `tools/network_view.py` and `tools/network_boundary.py`
differs by content from the files on disk (it then prints the exact
`tmux respawn-pane` command to use). It is UNKNOWN when the tmux server cannot be
reached, the pane process cannot be read, or the view files cannot be read — a check
that cannot look is UNKNOWN, never a quiet pass. Comparing by content means
committing unchanged code is not a false RED.

Release-pinned view windows are watched by the `outer-pane-code` duty
(`duties.json`, every 300 s, resolver `genome`), which runs
`checks/outer-pane-code.py`. A long-lived pane that does not follow the pin
keeps the code it started from: promoting the pin does not restart it. The
check reads the pane's live cwd,
finds the release it started in, and compares that view's bytes with the script
at the current pin. For `senses-map`, it also compares the imported
`tools/map_tiles.py` and requires the pane to start from a committed site
release. RED names the pane and gives its respawn command. Identical files pass
across promotions. Checkout panes for other views are outside this check's
scope. A missing or dead window belongs to `view-window-coverage`.
The `senses-map` pane therefore heals itself on the next redraw after a pin
move (at most one 30 s interval): `tools/map_view.py` watches the pinned
`map_view.py`/`map_tiles.py`, probes a changed copy before touching the pane,
and re-execs from the pinned release root, so its cwd keeps naming the code it
runs. The duty samples the pin's age for this pane: within 60 s of a pin move
(one redraw plus the probe) a content mismatch is not judged, because the pane
is about to re-exec — measured 2026-12-12, when the 17:06Z sample RED at 10 s
after the 17:05:56Z pin flip and the pane had already re-execed in place by
17:07Z. Past that grace the duty remains the backstop: it catches a pane that
cannot follow (for example a refused copy), where RED with the respawn command
is still the honest reading. A pane outside any site release still REDs at
once, grace or not.
The `wake-view` pane follows the same rule since 2026-12-14: `tools/wake_view.py`
watches the pinned `wake_view.py`, probes the changed copy (it must start and print a
report) and re-execs from the release root; it runs as a direct pane command, not a
shell loop. Its own loop is what the registry now starts, and its `in flight` report
redraws every 5 minutes.
All seven self-following views — `senses` (`household_view.py`), `senses-map`,
`network`, `wake-view`, `delivery`, `house` and `fleet` — probe a changed copy and
re-exec from the release root on their next redraw; a copy that will not start is
refused in the pane while the running copy keeps drawing.

If tmux or the pane evidence is unreadable,
the check exits 3 and the producer logs the reason without refreshing the last
reading. That reading expires 900 seconds after the last successful poll, and
the expiry edge routes to Genome. To see the most recent poll outcome, run
`journalctl --user -u mishe-producer-outer-pane-code.service -n 12`.

**Rule: a view has a window.** Every `tools/*_view.py` renderer has a row in this table, an entry in the
site window registry (`restore: true`) and a live window in the `plants` session running it. A view
without a window is unfinished: the author adds the window and the row in the same change. The
`view-window-coverage` duty (`checks/view-window-coverage.py`, every 300 s, resolver steward) is RED for a view
with no registry entry, no live window, or a live window none of whose panes runs the view (a stale shell left
in the window). A pane counts as running the view when its own process or a direct child's command line names
`tools/<view>` as a whole file name (a helper such as `old_map_view.py` does not count for `map_view`),
read from /proc. A self-following view re-execs in place on a pin move and its `/proc/<pid>/cmdline`
is briefly empty during `execve` (measured 2026-12-20 02:11Z, 10 s after a pin flip); the check
re-reads an empty command line for up to 80 ms, and a command line still empty after that is RED as
before. It is UNKNOWN when tmux or the registry cannot be read, or when a live pane's process
identity cannot be read. A tool that only prints once and exits (such as `health_view.py`)
runs in a looped window command, as `budget` does; a view that redraws on a tty (`delivery_view.py`,
`wake_view.py`, `map_view.py`, `network_view.py`, `household_view.py`, `house_view.py`, `fleet_view.py`)
runs directly and follows the pin where its row says so.

Create a window: `tmux new-window -t plants -d -n NAME 'env MISHE_TAUFTAUF_HOME=... python3 tools/X_view.py'`.
Never type into another plant's panes. Keep this table current when a window is added or retired.

## Senses behind the map: camera and floor plan

The camera sense asks the plant's owner, in the owner's own chat, who is in
the room. The `frame-label-tick` duty (declared in `duties.json`) runs `tools/frame_label_tick.py` every five minutes: it sweeps frames
older than 24 hours, applies the replies that arrived, and when a room's
picture has changed enough it sends at most three photos per eight hours and
waits for the answer. Every reply consumed is recorded as its own receipt (a
row marked `applied`, `unmatched` or `malformed`), so a
reply that cannot be matched is visible rather than silently dropped. A stored
answer that the current parser would read differently is a stale label: the
duty exits RED while any stale label stays uncorrected, so the recurrence is
routed instead of sitting in the label record. Frames are deleted once used,
and the household's consent decides
which room may be asked at all. Only an answer that names a person (`ilya`,
`rozalia`, `bruno`, `other`) counts as labelling a room: `nobody` proves a frame
was seen and empty, and cannot settle who is in the room, so a room whose answers
are all `nobody` stays unlabelled and a noticeable camera change there still
asks the question. The cap of three photos per eight hours and the 45-minute
spacing bound how often a room may be asked. The bedroom camera's Mac target is
house data, not a constant in the tool: `frame_label_tick.py` reads it from
`SITE/spatial/work/household/rooms.json`, the same file the household collector
reads, so an address change is made in one place. When that file is missing,
malformed or names no target for the room, the capture fails closed and is
recorded as failed; it never falls back to a remembered address.
Two spellings name the one living room, by sense. Camera frames, labels and
`rooms.json` use `living room` (with the space); audio listener rows use
`livingroom` (no space). Join rooms across the camera and audio senses by
meaning, never by comparing the literal key.

The floor plan (`SITE/senses/map/floorplan.json`, in the ignored site home, not in git) labels every value with where it
came from. The file's own `provenance_kinds` key defines the five words:
`given` is stated by a person in a DM or label and is not measured by a sensor;
`measured` is read from a sensor or a physical measurement, with its source;
`inferred` is derived from sensing, with the method, sample count and
uncertainty recorded; `assumed` is a drawing placeholder and is not evidence;
`unknown` means no value yet. A field that is absent reads as `unknown`. The
renderer (`tools/map_render.py`) draws `assumed` rooms with dashed outlines and
the tag "assumed", and marks the blind spot as "BLIND SPOT (inferred)". Tokens
are not part of the floor plan; the render step places them from evidence and
they stay UNKNOWN until labelled fits pass leave-one-out, a test that predicts each
labelled point from the others (the file's note, as written, records 0 of 3).

## Restoring missing windows

`tools/tmux_restore.py` brings back outer and inner windows that are gone or whose panes died.
It reads the registry at `$MISHE_SEED_HOME/operator/window-registry.json` (site-local, not tracked):
each window names its session, its command and a `restore` flag.

The restorer uses `src/mishe_tauftauf/plant_tmux.py` for command-line arguments and
tmux pane-row decoding, and `src/mishe_tauftauf/state_files.py` for registry JSON.
Malformed pane rows or invalid JSON abort the run; failed-command stderr is printed
verbatim. These existing protocol boundaries are declared in `parsing-policy.json`;
the planner consumes decoded values.

- Dry run is the default. It prints the `DRY` actions it would take. `--apply` acts.
- Only entries with `"restore": true` and either a `command` or a `panes` list are touched. A
  window with a `panes` list gets each pane's own command (and `env`, falling back to the window's
  command). The first pane creates the window; each further pane is split in below it, so a
  multi-pane window comes back with its panes, not one. Entries marked
  `pending-decision`, `observed-only`, or `empty-shell` are skipped, and so are windows
  the registry does not list.
- A missing window is created; a dead pane (remain-on-exit) of a restorable window is respawned.
  It never types into a pane. It touches only registry entries with `restore: true`. In the
  registry as of 2026-11-13 those are the outer health, senses, senses-map, network and budget
  views and the inner chat, git and wakes tape views. No hold or guard window is registered, so
  the restorer cannot reach one. The `wakes` tape view is restorable, so the restorer can
  create or respawn it.
- When the outer `plants` server is missing, the restorer starts it in its own transient
  `systemd-run --user --scope` unit under `mishe-plants.slice`, so it survives the restorer's
  oneshot unit exiting. A scope that died and stayed loaded in `failed` state (for example after
  an OOM kill) would block the new unit with "already loaded", so the restorer first runs
  `systemctl --user reset-failed` for that one scope name. If `systemd-run` is unavailable, it
  falls back to launching `tmux` directly, with no scope and no reset.
- Panes start in the pinned release. When the site is known, the restorer takes the resolved
  `runtime/current` pin as the working directory of each pane it creates, not the checkout that ran
  the helper. A restore run from another checkout would otherwise leave a view outside
  `SITE/releases`, which the `outer-pane-code` duty flags RED. With no site set it falls back to
  its own checkout.
- A run with nothing to do prints `nothing to restore`. A run right after a successful apply
  should act on nothing, unless a restorable pane has died again.

The scope matters because the outer server's memory is charged to the cgroup it runs in, not to
whoever started it. `checks/plants-scope-memory-headroom.py` follows the live server rather than one
unit name: it asks the default socket for the outer server's pid — but only when that server holds
a `plants` session or its session list cannot be read, because a login's own tmux server can
answer on the same shared socket and is not a plants server (2026-12-16: pid 74923 from
`tmux new -t op`, judged as the plants server until this skip) — then the inner plant socket. It reads
`/proc/<pid>/cgroup`, and reports the kernel's `memory.peak`, `memory.current` and `memory.stat`
`anon` against `memory.max` for every answering server, worst reading first. It is RED while the
squeeze is live: an OOM kill in this life, or anonymous memory (`anon` in `memory.stat`, what a kill
would have to free) at 90% or more of the cap now; when `memory.stat` is unreadable it falls back to
`memory.current`. Judging `memory.current` alone kept a cache-filled scope RED forever (2026-12-25:
current 1024M of 1024M, anon 51M, 119194 cap-reclaim events, no OOM kill; commit `5b247a4a2`). A
peak at 90% or more, or a cache-filled current, with anon below the ratio is GREEN, reported with the
peak, anonymous memory and cap-reclaim counts kept in the line: `memory.peak` is a lifetime
high-water mark that never falls, so a verdict on the peak alone stayed RED for hours after one past
event (2026-12-10: peak 1024M of 1024M, current 66M, anon 52M, no OOM kill); a cache-filled current
is named as `current at X% of its cap now but anon Y% is below 90%`, with the rest named as
file and kernel memory, not all reclaimable. It is UNKNOWN when a
server is missing, its cgroup is unreadable, or its cgroup has no cap. In that last case it names the
nearest ancestor with a numeric `memory.max` and that ancestor's allowance, which bounds the server
but is not the server's own cap, and that reading helps show how much of the cap anonymous memory
uses. That was the live case until 2026-12-08: the outer server had been
started plainly and sat uncapped in `plant-mishe-ui.service` (peak 1.0G of unlimited), while the inner
server is bounded at 1G in an anonymous `run-*.scope`. A named `mishe-tmux-server-plants.scope` exists
only while the server is launched through `systemd-run --scope`, so reading that name alone said
UNKNOWN forever and watched nothing. `plant_boot.layout` now checks the live server's cgroup
(`outer_server_scoped`) and, when it is outside the scope and `systemd-run` is available, restarts it
under the scoped launch — unless the server holds any session besides `plants` (a human's own
shells, or a session list that cannot be read): such a server is never restarted, because after a
trip kills ours the next login may create the server on the default socket first and a kill would
take that login's work with it. That restart kills the old server, and layout then creates only the windows
it names itself (`op`, `budget`, `bash`, `mishe`, `android-body`): registry windows come back from
the `tmux-restorer` duty (below) within five minutes, while ad-hoc windows and extra panes are lost.
A UI restart therefore cannot put the server back in the
uncapped unit. Without `systemd-run` it keeps the plain server rather than lose it. To see where a live
server runs: `tmux -S /tmp/tmux-$(id -u)/default display -p '#{pid}'`, then `/proc/<pid>/cgroup`.

The `tmux-restorer` duty is in place (every 300 s, `max_age` 900 s, resolver steward). It runs
`tools/tmux_restore.py --apply`, so a missing or dead restorable window comes back without a hand. It
exits 2 (RED) when a restore command failed and 3 (UNKNOWN) when the registry or its sessions cannot be
read.

The restorer is also the only recovery after a `migrate` restart of the outer server (see "The scope
matters" above): only registry entries with `restore: true` come back, so an ad-hoc window or an extra
pane in a registered window is gone for good unless someone re-creates it by hand.

Still open:

- Many inner `mind-view` windows are `pending-decision`; they are not restored until someone
  classifies them as per-duty or drops them.

## A decisions window (proposed, not built)

A window that shows what the plant decided and why, rather than what it observed. It was
asked for on 2026-11-11. There is no renderer for it, no entry for it in the window
registry and no duty behind it, so nothing about it runs today; until one does, a reader
must take the decision records — the routing ledger, the sense labels, the dispositions —
as the evidence, and treat the absence of a decision view as UNKNOWN rather than as
"nothing was decided".

Two things have to be true before such a window means anything. It has to cover the
decisions the plant actually made, which the existing routing records do not: they capture
which candidate was selected, not the reasoning behind it. And it has to say what it does
not cover, so a gap in the record reads as a gap instead of as silence.

## Crash drill (not implemented)

A periodic crash-only drill (stop or crash the plant, confirm nothing continues on its own,
then confirm recovery resumes, including the tmux windows coming back) was proposed on
2026-10-31. As of 2026-11-11 there is no drill code in the repository and no timer for one.
Until a drill runs through the real detectors and recovery path, nothing shows that crash
recovery works end to end. The restorer runs on its 300 s duty, but that only restores windows;
it does not stop the plant and check that nothing continues on its own, so it is not a drill.
