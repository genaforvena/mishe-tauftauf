# Engine routing

[Getting started](getting-started.md) · [README](../README.md)

This page is the reference for `SITE_HOME/engine/routes.json`, the ordered-candidate table that
[getting started](getting-started.md#3-choose-engines) mentions. Read it only when a site needs
more than one engine or account per role.

The tier and cap a candidate holds now are whatever `SITE_HOME/engine/routes.json` says. The dated
sections further down are a change log: a tier or cap named in an older section may have moved
since, and the newest dated section records the latest change.

Every route trial — a tier, cap or candidate change with a keep-or-retire review — carries a dated
entry in `experiments.json` (owner, `decision_due` and the criterion), so `experiments-lifecycle`
reports it AMBER past the date and RED a week later, and the reviewing mind holds a dated intention
for the same date. A trial with neither can lapse silently; the 27 Dec 2026 iceman trial did.

A site can instead list ordered *candidates* (one engine and account pair each) per role in
`SITE_HOME/engine/routes.json`; each wake then picks the first eligible
candidate and cools off one that times out before yielding, stalls silently, or ends without a
yield (the wake's recorded hand-back, written by `mishe yield`). If the engine times out after the
wake has written its yield receipt, the wake still settles as yielded and the candidate is not
cooled. The first timeout without a yield cools the candidate for that role only, unless the
engine never produced output: a silent stall (a childless engine silent for 600 seconds before
its soft deadline, or 120 once its calls are flagged as a loop, named `silent stall (tool loop)`
when the ledger's reason carries the `(tool loop)` flag so a model loop is not read as a provider
hang; the message adds the stream's call count, the repeat count of the dominant call and the
call index where the loop flagged, e.g. `108 calls, 61x one call, flagged at call 70`) or a
first-output cut (no output at the first-output bound) cools the candidate for every
role on the first occurrence, because nothing about the role was exercised.
A first-output cut is not cooled when the engine's recorded local startup time already used at
least half of the 120-second bound (`startup_s`, `omp_log_first_s`, `omp_log_last_s`, `session_s`
or `startup_phase_s` ≥ 60 s): the provider had at most half the budget, or none, so the cut is
not evidence of provider silence. When the process is killed before it logs `provider proxy
resolved`, the last log line written before the kill still measures how long local startup was
running (`omp_log_last_s`). The wake still falls through to the next candidate, and the ledger
row carries `local_startup: true` with `scope: "none"` and `cool_off_s: 0`.
An exit without a
yield cools it for every role from the first occurrence. A repeat of either failure doubles
the wait and cools the candidate for every role, up to four base windows. An `omp` or `codex` candidate
waits 120 seconds for the model's first provider event before the run is cut;
every candidate on those engines gets that same window. A provider 429 that
ends a run after it already made tool calls is not refusal-class and is not
retried inside the wake, but when it states a `retry-after-ms` the account is
cooled for that interval (capped at 8 h) instead of the ordinary no-yield wait,
because the provider is refusing the account, not one role; when it names a
spent plan it cools the account for the quota window instead (below), and a
plain rate-limit 429 with no stated delay keeps the ordinary doubling wait. A
yield clears the candidate's cool-off, but only one written before that wake started: a wake
that overlaps a peer's failure cannot erase the cool-off the failure wrote, so a silently
failing candidate stays out of rotation for its window even if an older wake on it yields
afterwards. It also clears the rate-limit backoff (role-scoped and any shared free-route
count) under the same guard -- only counts written before that wake started -- but not the
no-yield cut repeat count or its history: a candidate that yields between full-slot cuts is not recovered, so
each cut inside six hours counts as a repeat (measured 2026-12-20: `inkling-2-mini` yielded
on 14 of 19 wakes yet burned 5 hard-cap cuts, 66% of measured engine time, because every
yield reset its count and let each role pay its own first cut). A count measures the
candidate's cuts inside six hours
(`CUT_HISTORY_S`), so a candidate cut again by another role inside that window is a repeat
even after its 30-minute first cool-off has expired; past six hours it starts over at the base
window, so one bad burst does not leave it at the cap for the rest of the day. A cut of the same
candidate within 120 s (`SAME_OUTAGE_S`) of the incident's first cut is that same provider
incident, not a repeat: concurrent wakes hit by one stall share one count (`2026-12-22 16:29Z`
pub, health and field-review all cut tokenrouter with "no first output within 120s"; 21:11/21:13Z
senses and steward both "silent 600s before the 1800s deadline"), and the window is fixed from
the first cut rather than slid by later duplicates. Replaying the ledger's cut rows with a 120 s
cluster window, 37 of 85 7200 s cool-offs would have paid a lower tier, so one incident no longer
buys the 2 h cap by itself. The six-hour
window replaced an expiry tied to the cool-off each count bought: measured 2026-12-19, 209
first-cut rows (a role-scoped 30 min cool at repeats 1) followed the same candidate's previous
cut within six hours — 11 under 30 min, 32 at 30-60 min, 64 at 1-3 h and 102 at 3-6 h — so a
candidate failing every 40-130 minutes never escalated and each new role paid its own first
hard cap (`nvidia/qwen/qwen4-35b-a3b`, health 16:18Z, pub 17:01Z, senses 18:18Z, witness 18:54Z,
four 2100 s slots; `sensenova/sensenova-6.9-flash`, eight cuts between 08:00 and 18:44Z on
18 Dec). Roles absent from that file keep using
`SITE_HOME/engines/ROLE.json`.
Measured 2026-12-21 (7 d to 11:55Z, with 95% Clopper-Pearson intervals from
`SITE_HOME/analysis/first-timeout-specificity-ci-20261221.py`): the 30-min role-scoped
cool gap is risky mainly on the cut key itself. Selects within 30 min after a first
role-scoped hard cap lose 12.5% (12/96; 95% CI 6.6-20.8%) on the cut key but 2.1%
(9/428; 95% CI 1.0-4.0%) on other keys in the same windows, against a 4.0% overall
baseline (Fisher p=5e-5; difference 95% CI 4.9-18.5 pp). Split by key, the in-window
elevation is not distinguishable from each key's own out-of-window rate (CMH chi2=0.50):
`sensenova-6.9-flash` loses 8/26 (30.8%) on re-selection versus 23.2% at other times
(p=0.45), while the still-live cut keys' same-key selects lose 4/70 (5.7%; 95% CI
1.6-14.0%) versus 4.0% at other times (p=0.53; against the 2.7% live-candidate no-window
baseline, p=0.13). Sensenova's cuts in the 7-day window predate its 20 Dec retirement, so
the pooled same-key elevation is mostly one already-high-baseline candidate; the live-key
interval is too wide to establish or exclude an elevation. No evidence supports cooling
every role on a first hard cap; the per-candidate six-hour cut history above is the
mechanism that already targets repeats.
Each route entry may carry a non-negative integer `tier` (default 0); the router
tries lower tiers first. Within a tier, the router uses the previous seven days of outcomes to rank
candidates: it favors candidates that yield, and full-slot cuts without a yield
(hard cap, soft deadline or post-deadline idle gap) lower a candidate's score further. A failure or
full-slot cut older than a day keeps half its weight per further day (half-life,
`FAILURE_HALF_LIFE_S`), so a candidate that has recovered ranks back up without
waiting for the whole week to pass; a row with no readable timestamp keeps full
weight. A new candidate starts neutral; roster order
breaks ties. This history only reorders candidates within a tier, so a lower
tier never outranks a higher one because of its record.
Measured 2026-12-19: `sensenova/sensenova-6.9-flash` at tier 1 took the fourth
overflow pick (behind go-a, subq-free and qwen) with a 25.6 min median wake,
and 28 of 109 wakes in seven days ended on the soft deadline or hard cap
(15.3 engine-hours inside cut wakes). That tier boundary kept it ahead of the
faster tier-2 candidates (`inkling-2-mini` 3.4 min, `tokenrouter` deepseek-free
untested), so the site moved sensenova to tier 2; its cut-penalised score puts
it last in that tier and the ranker chooses the overflow instead. Revert to
`routes.json.pre-20261219T1655Z-field-review-sensenova-tier.json` if the
replacement candidates fail.
Measured 2026-12-20: `sensenova/sensenova-6.9-flash` was retired. Its seven-day
record was 40 losses of 119 outcomes (20 `hard_cap`, 8 `soft_deadline`, 6
`first_output`, 6 quota exits), and the provider's `token plan entitlement
exhausted` 429 recurred four times in 37 h (18 Dec 21:30Z senses; 19 Dec
08:34Z rust-plan and discover; 20 Dec 08:49Z rust-plan). The 5400 s account
cool-off did not recover it: re-selected for docs at 10:28:35Z, the router
recorded a quota fallback 29 s later, before any tool call. The router now skips
sensenova as retired and falls through to tokenrouter, and `route-burn` leaves
its historical rows out of the burn tally. Backup
`routes.json.pre-steward-sensenova-retire-20261220T1035Z.json`; un-retire only
after a live select is served again. Free overflow capacity remains on
subq-free, tokenrouter and inkling-2-mini.
Measured later 2026-12-19: `nvidia/qwen/qwen4-35b-a3b`, also at tier 1,
hard-capped in all three overflow wakes it took in 2 h 41 min (health, pub,
senses; 3 of 6 seven-day outcomes, the other 3 yielded on 18 Dec and earlier).
The three cuts spent 2100 s each and 5.1 MB of streams: health 16:18Z (203 tool
starts, 128 distinct keys, 43 exact repeats of one command, no prose), pub
17:01Z (91 tools, still producing at the cap), senses 18:18Z (29 tools, idle
69.9 s at the cap). The router's 30-minute role-scoped cool-off expired before
the next role hit it, so the timeout count stayed at 1 and each role paid its
own first hard cap instead of the candidate cooling globally. The site moved
qwen4 to tier 2 for all 15 roles; its cut-penalised score (0.31) puts it last
in that tier, behind the Claude safety net, inkling-2-mini, tokenrouter and
sensenova. Revert to `routes.json.pre-qwen4-tier2-20261219T183333Z.json` if
that replacement fails.
Measured 2026-12-20 (24 h ending 11:20Z): go-a was at its 2-wake
`max_parallel` cap for 8.5 h, and 216 wakes' first select spilled to other
candidates while it was full (207 yielded, 6 timeout, 2 open, 1 quota
no-yield at 11:20Z; the two open yielded by 11:59Z, making 209 yielded, 6
timeout, 1 quota no-yield). By candidate the 216 first selects were
claude-haiku 126, subq-free 52, tokenrouter 13, nemotron 10, sensenova 7,
inkling-2-mini 5 and qwen4 3 (218 select rows counting two retried wakes).
Those overflow cuts include pub's 09:41Z and genome's 11:03Z 2100 s busy hard
caps on tokenrouter, and inkling-2-mini's 7 timeouts in 28 wakes. go-a's
account window was FRESH with 30% of the 7 d window left for the 12.8 h to
reset, 89% of 5 h and 65% of monthly, and no non-yield outcomes in 24 h. The
route table now gives all 15 go-a candidates `max_parallel` 3; backup
`routes.json.pre-steward-goa-cap3-20261220T1125Z.json`. Revert if go-a shows
rate-limit or quota refusals or overflow picks do not fall.
Measured 2026-12-21 (24 h to 08:30Z): `nvidia/thinkingmachines/inkling-2-mini`,
at tier 3 since 20 Dec, took 13 outcomes — 8 yielded, 3 hard caps and 2
loop-detector stalls (cut after the flagged loop's 120 s silence, not
full-slot burns) — and spent 7,448 of its 11,655 s (64%) in loss wakes; over
48 h it was 11 of 34 outcomes and 66% of its slot time. It remains the last
admitted free overflow (qwen4 and sensenova were retired; the tier-6
openrouter routes have no provider credential), so retiring it would strand
about eight yielding wakes a day rather than replace them; keep the tier-3,
`max_parallel` 2 entry. `max_parallel` is not the remaining lever (the
2026-12-20 loss-persistence measurement found concurrency at select does not
raise loss); the next lever is a degraded-state circuit breaker after a loss,
tracked by Health.
Measured 2026-12-23 (1 h to 08:50Z): `opencode-go/subq-savant-1.4-free` was
`max_parallel` 1 in all 16 roles while it was the plant's workhorse (2,527
yields, 57 timeouts, no rate-limit rows in the ledger), so 19 of that hour's 19
claude selects happened only after it read at-capacity; all 19 claude wakes
yielded, but claude's 5 h window reached 88% used with ~6 min of eta left
before its 12:20Z reset. Clamped to 1, one free slot was the whole free
capacity behind go-a's pace hold, and the uncapped, never-cooled Claude safety
net absorbed every overflow. The site raised the shared key to 3 in every role
(backup `routes.json.pre-steward-subqfree-cap3-20261223T0857Z.json`), matching
the 3 it had before 19 Dec; revert if the provider answers 429s on it.
Measured 2026-12-23 09:45Z (same morning, after the cap raise): the cap raise
alone did not stop claude selects. At 09:02:56Z, with subq-free already at its
new cap of 3, docs and pub both still selected `claude-haiku-5-5` over the
eligible free `tokenrouter/deepseek-v4.1-flash-1214-free`: both sit in tier 2
and the seven-day ranker scores claude 0.995 (206 yields, 0 failures) above
tokenrouter 0.950 (305 yields, 13.98 aged failures). The 5 h window then
reached 100% and the router cooled claude to 13:00Z (reset 12:20Z); selects
from 09:10Z on went to tokenrouter. So the subq-free cap controls how often the
router reaches tier 2, not which tier-2 candidate wins; keeping Haiku only as
fallback behind working free models needs claude ranked below them (a tier 3
entry or an explicit ordering). Applied 2026-12-23 10:16Z: claude-haiku-5-5
moved from tier 2 to tier 4 in the 15 roles that list it (backup
`routes.json.bak-pre-steward-claude-tier4-20261223T1016Z.json`), so the
ranked order places it after every free candidate (tier 4, below the tier-3
nemotron/inkling fallbacks) while keeping it available when free capacity is
spent. This follows the 2026-11-29 standing disposition (free before Haiku
while paid quota is tight) and closes the 09:02Z select gap before the 12:20Z
5 h reset, which would otherwise have re-opened tier-2 ranker access to it.

Measured 2026-12-23 10:14Z (cap 3 in use): the first provider symptom since
the raise is one first-output timeout, novice on subq-savant at 09:46:13Z
(`no first output within 120s`, `startup_s` 10.1, scope all, 1800 s cool-off).
Three roles selected on the key at 09:44:11Z (system1, novice, docs), filling
the new cap; system1 yielded at 09:46:33Z and docs at 09:55:48Z. Since 08:57Z
the key has 9 yields and 1 timeout, against 20 timeouts / 709 yields over the
prior 7 days. One sample in one 3-way batch (the 09:27Z batch of field-review,
witness and speaker yielded all three) is consistent with contention but does
not establish it; no provider 429 has been seen, so the revert trigger stands
and the cap stays 3.

Measured 2026-12-19 from the ledger's `idle_s` (recorded on cut rows since 15
Dec): of 37 hard-cap rows, 31 were cut within 60 s of their last progress and the
median was 9.8 s. Only the three `inkling-2-mini` stall rows show 600 s of real
silence. A hard cap therefore almost always ends a wake that was still working,
not one that had hung: the cost of a cut route is the slot it spends while
producing, which is why the cut share, not the timeout count alone, ranks it.
`mishe engine router choose ROLE` dry-runs the choice and `mishe engine router
ledger` shows the most recent routing events (selections, fallbacks and outcomes).

`mishe engine explain ROLE` is a shadow check, not the live router: it runs the
admission policy with no launcher change, and names its own inputs — the allowlist
source (`engine/policy.json`, or the registry fallback when no valid policy file
exists) and `reserve_pct` at the policy default of 15%. The live router instead
passes each `routes.json` candidate's own `reserve_pct`, so a shadow queue from
`explain` must never be read as the router's route verdict for that role.
A site with no `engine/accounts.json` (or no valid policy file) does not make
`explain` fail: it holds with an empty UNKNOWN inventory (`status_state` UNKNOWN,
decision `hold`, exit 3), because the registry fallback has nothing to allow and
the admission policy holds honestly. The strict `mishe engine status` and
`mishe engine accounts` still raise "engine account registry unavailable" there;
only this read-only shadow view tolerates the missing file.

Every edit of `SITE_HOME/engine/routes.json` MUST be atomic: write the new table to
a sibling temporary file and `os.replace` it over the target, never rewrite the
target in place. A wake reads the table at every start, and the reader retries a
malformed table for up to 30 seconds. That retry is recovery for a short torn
window, not a substitute for atomic replacement. Keep a timestamped backup beside
the file (`routes.json.pre-*.json`) before an edit.

A candidate may carry `max_parallel`: the number of wakes that may use it at
once. When the candidate is already at its cap the router skips it and the wake
takes the next candidate, instead of sending another request to a provider that
is rate-limiting. A provider that answers "429 rate limit" before any tool call
is a refusal, not a quota exhaustion: the wake falls through at once. The same
holds when the refusal is retried inside the run: omp backs off and tries the
same request again, and a first-output cut can land inside that backoff
(120 s bound, 30 s backoff) with no provider event after the last retry, so
the newest refusal is kept as the cause and the candidate is cooled like any
other refusal (2026-12-16: a rate-limited candidate was retried every ~2 min
because the cut carried no cause). A retry that *did* get a provider event and
then went silent stays a plain first-output timeout — the earlier refusal no
longer explains it. A 429
that names a spent plan instead (`entitlement exhausted`, `quota_exceeded_error`)
is quota exhaustion: the wake still falls through at once (no tool call ran), but
the account is cooled for its quota window, not the short role backoff. When the
refusal carries a provider `retry-after-ms`, the candidate is cooled for every
role sharing its key, because a stated delay refuses the key, not one role. A
provider error that escapes the router's typed engine failures (for example a raw
HTTP 404 or 500 from the provider) is treated like a refusal too: the router records
a `provider error:` fallback, cools the candidate for every role, and falls through to
the next candidate instead of crashing the wake without a yield. The safety net is
not cooled by an ordinary refusal or a rate limit, so those fallback rows claim no window;
only a quota exhaustion (below) or a dead CLI login cools it. A dead login is a
pre-effect refusal whose text says the login itself can no longer authenticate
(`is_dead_login` at the boundary: "Failed to authenticate", "login reached its time limit",
"cannot be renewed") and, for codex, a plain-text "Not logged in" / `codex login` /
`CODEX_API_KEY` line in its raw output of a failed (non-zero exit) run (`codex_text.raw_auth_error`,
since that failure is not a JSONL event). Every role fails on it the same way until a human renews the login,
so the router cools the candidate host-wide (`scope: "all"`) for `AUTH_DEAD_COOL_OFF_S`
(3600 s) instead of re-selecting it on every due wake; the fallback row carries the
persisted windows, and `engine-routing` reports RED while only that candidate remains.
One probe per hour re-selects it, so a renewed login recovers within an hour. A
quota exhaustion cools that shared account key for the reset the provider stated
(capped at one day), else `account_cool_off_s` (default 5400 s, 90 minutes).
For a rate limit with no interval stated, the short doubling backoff applies
(`rate_limit_cool_off_s`, five minutes by default, doubling on repeats, ceiling
`max_rate_limit_cool_off_s`, 30 minutes). An account-bound route keeps it role-scoped, and
its count expires with the window it bought (the jittered wait actually applied): a
candidate refused again after its full wait is a new attempt, not a repeat, so one bad
burst does not leave it at the cap for the rest of the day. A free route (`free: true`,
one shared provider credential) has no role boundary: a marker-less 429 cools the
candidate key for every role, and its refusal count is keyed by the candidate across
every role and kept for six hours (`SHARED_RATE_LIMIT_HISTORY_S`), like the no-yield cut
count above (`CUT_HISTORY_S`). Successive refusals by any role therefore escalate the
shared backoff up to the 30-minute ceiling instead of each newly due role paying a fresh
first refusal; a success on the route clears the count, but only a count written before
that wake started (each count records its write time): an older wake yielding over a
newer refusal must not erase it, or the next role pays a fresh first refusal again. The
wait is jittered between half
that value and the value itself by a hash of the wake key, so roles refused by one shared
account do not retry together; a second refusal on the same key only extends the cooling
entry, never shortens a longer window already recorded (2026-12-22: docs cooled
inkling-2-mini for 1779 s and field-review's refusal 6 s later overwrote it with 924 s,
so discover and docs selected inside the first window at 18:07:30Z once the shorter one
expired and were refused again). The herd that motivated the spread was measured on the
routing ledger before the provider path took its current shape (2026-11-09..12-14:
several roles selecting together after a shared expiry were refused again 40-50% of the
time against a 0.9% baseline). The marker-less path has two measured live samples on the
free shared-key route `nvidia/thinkingmachines/inkling-2-mini`: on 2026-12-21
02:22-07:30Z it answered 429 with no retry-after to 29 wakes across 12 roles (pairs
within seconds: docs 06:24:45 and discover 06:24:46; pub 06:27:29 and rust-plan
06:27:34), and no inkling wake yielded until 07:31Z (45 of the plant's 24 h lost wakes).
Role-scoped cooling let each newly due peer select the same saturated key and lose its
wake; that cooling was made account-scoped. Then 2026-12-21 12:00Z..2026-12-22 07:30Z
logged 108 more marker-less 429s across 14 roles, every `cool_off_s` in 151-300 s and
none escalating, median gap 2 min: the cooling was shared but the repeat count was still
per role and expired with its own wait, so each due role read a new first attempt. The
count is now shared under the candidate key for six hours (steward analysis 2026-12-21,
2026-12-22, SITE_HOME/analysis/). The spread is at most half the wait (150-300 s on a
first refusal), and a hash is not an even spacing: many wakes still draw waits near the
same value, so a burst is shortened rather than guaranteed separated.
A provider `retry-after-ms` waits that interval instead, capped at 8 h.
The cap is counted per candidate key (engine, model and account) across every
role, not per role entry: when three wakes of other roles already hold a key whose
cap is 3, a role whose entry for the same key says 1 waits even though its own
entry has room. Give one key the same `max_parallel` in every role that lists it,
or the role with the lower number is starved while the key is busy (2026-12-10:
novice's only route said 1 while the other 14 roles said 3, and the novice wake sat
"waiting (no routed model available)"). A deliberately lower number on one role is a
cap, not a reservation: set the shared key's cap for the whole site and give a role
its own limit only when that role alone must be held back. An interactive role (the
room `speaker`, per `roles.INTERACTIVE`) keeps one priority lane above the shared
cap: when the key is at capacity its candidate stays eligible (the trail records
`priority_lane`), while background roles still stop at the shared cap. The role's
own wake lock keeps at most one wake of that role alive. The lane's own open
selections do not count against the shared cap (2026-12-22: two speaker wakes made
a one-slot key read "2 running" to every background role and 59% of that day's
started wakes skipped with no routed model); a background role still sees the
slot the speaker holds. When the selected candidate
is an `omp` engine, an interactive role runs it as one live RPC session for the wake
(`engine_omp_rpc.py`) instead of a one-shot print run, so text that arrives while it
is awake reaches the same session (a call steers; other room talk follows up);
non-`omp` fallback candidates keep their normal one-shot run.
`mishe engine router running` shows the candidates with a wake still running, against their cap.
An open selection (a `select` with no matching `outcome` or `fallback`) counts
towards the cap until it ages out. Since 2026-12-13 each `select` is stamped
with the cut the attempt can actually reach — the larger of the soft-limited
candidate timeout and the smaller of the candidate's `hard_timeout_s` and the
site horizon — and expires at that ceiling plus 120 s of settling grace, so a
wake that died with no outcome row holds its candidate only until its own cap
would have cut it, not for the full site horizon. A cap below the soft deadline
does not shorten the run (the engine is cut at the soft deadline), so it must
not shorten the stamp either, or a still-running wake stops counting against
`max_parallel` before it ends. A legacy `select` with no
stamp expires at the site horizon (plus the same grace). The `engine-select-ceiling` signal
(`checks/engine-select-ceiling.py`, every 15 minutes, Health resolves) judges the newest
*discriminating* select since the stamp fix was first delivered — one whose candidate cap
sits below its limit, where the old raw-cap stamp and the delivered stamp disagree: GREEN
when it carries the delivered stamp, RED when it carries the old raw cap exactly (the
running code is not the pinned code), UNKNOWN until such a select occurs live. The era is
bounded below by that first fix-containing delivery (every later delivery is checked to
contain the fix; a rollback delivery without it leaves the era unbounded and UNKNOWN), not
by the newest pin: pins move every hour or two while the only discriminating route (novice,
1500 s caps) selects every ~40-180 min, so a newest-pin era re-blanked the signal to UNKNOWN
on almost every move even though correct discriminating stamps were arriving all day
(2026-12-14: eleven correct 1800 s novice stamps, the newest 42 min before the then-current
pin delivered, yet UNKNOWN). A select row records no cap, so a stamp matching neither
formula is judged against today's `routes.json` and reads UNKNOWN as *drift*: a cap edited
since the row (the minimax 3300 s -> 2100 s change on 2026-12-14) makes a correct old stamp
mismatch, and a RED there would falsely blame the running code. The GREEN/RED/UNKNOWN line
also carries the newest row's age and the era totals (`; N discriminating select(s) in era,
M mismatched`, judged against current routes), so a stale sole row or an older wrong stamp
is visible beside the newest-row verdict. An era select whose candidate has since left
`routes.json` cannot be judged, so the UNKNOWN line counts it (`; N select(s) in the era
name a candidate no longer in `routes.json`, unjudged`) instead of claiming the case never
occurred; the verdict stays UNKNOWN either way. A retired candidate is never selected
again (below), so an era select naming one judges only pre-retirement bytes: it is
skipped from the newest verdict and the era mismatch count, but counted and, when it is
the newest discriminating row, named (`; N discriminating select(s) in era name a retired
candidate, unjudged`), so a retired-only era reads UNKNOWN, never GREEN. A missing or
malformed `retired` list in `routes.json` is UNKNOWN, as in route-burn. Measured 2026-12-13
expiry would have changed 2 of 350 at-capacity verdicts, so most cap denials
are wakes genuinely still running; no recorded attempt exceeded its
ceiling + 120 s (0 of 8423).
`mishe engine router unexplained` lists the other side of that expiry: open selects
past ceiling+grace whose wake wrote no later row, so nothing else explains them. They no
longer count as running, but they are the wakes that died with no outcome at all, and
every detector keys on outcome rows, so this is where they are visible. A retry's
select, a fallback or a late outcome is a later row and explains its select; a late
outcome ends the wake without explaining a run past its ceiling, but it is read from
the outcome itself. The `engine-unexplained-selects` signal carries that list
continuously: RED while any such select is in the newest 2,000 ledger rows,
GREEN when none is, UNKNOWN when the ledger or routes cannot be read.
When a host-stopping event on record happened while a reported select's attempt
could still have been running, the event explains that select: it is not counted
RED, and the GREEN line names it, for example `role=health wake=... by trip
2026-12-13T02:05:21Z`. Three event kinds are read. A containment trip
(`/var/lib/mishe-containment/tripped`, or an archived `tripped-*.json`) stops the
plant and kills every wake in the slice, so the wake writes no outcome row at all.
A host reboot (the previous boot's journal end and the current boot's kernel
start, from `journalctl --list-boots`) SIGTERMs every wake unit at shutdown;
a routed attempt whose handler is installed writes a `terminated` outcome row
before the process dies, and a wake killed before it reached the router writes
none, so the journal line names the reboot for that select. While the attempt is
open the handler records `terminated` (systemd `TimeoutStartSec` or host
shutdown), closing the select; `outcome_tally` ignores that row because a host
stop is not a candidate failure. A containment SIGKILL still writes nothing.
The third is read from the wake unit's own journal: a `start operation timed out`
line for `mishe-wake@<role>.service` inside the select's window is systemd's
`TimeoutStartSec` kill, named as `by unit mishe-wake@<role>.service TimeoutStartSec
at <stamp>` (2026-12-23: pub selected at 17:19:23Z, terminated at 17:38:20Z, 95 min
after its 16:03:19Z start). Only that unit's line inside that window is attributed;
another unit's or another day's timeout is never borrowed, and a missing, failing or
unreadable journal explains nothing, so the select stays RED. An explained select is
not counted RED, but it cannot be told from one more wake killed in the same sweep:
the explanation names the cause, not the work.
The window is the select's own bound (its stamped ceiling, else the
site horizon) plus 120 s of grace and 600 s of kill-observation slack; an event
outside it is never borrowed, so a select opened after the event is still an
unexplained death. This matching belongs to the signal alone: `mishe engine
router unexplained` reads no event record and lists those selects like any
other (2026-12-13: four listed, all explained by the 02:05:21Z trip), and an
explanation lasts only while the select stays in the ledger tail. A select no
event explains keeps the previous RED line, which appends a matching trip or
reboot as `(killed by containment trip at ...: <reason>)` or `(killed by host
reboot at ...)` when one applies. A missing, unreadable or malformed trip record
or boot list is skipped, never guessed: an unreadable boot list explains nothing
and the select stays RED.
A select that lands inside a cool-off its own scope covers is a routing defect, not
demand noise: `engine-cooloff-violations` reads selects from the same 2,000-row tail
and cool-off rows further back by time (a window lasts up to the router's cool-off
ceiling, `MAX_QUOTA_COOL_OFF_S`, currently a day) and is RED
naming each cool-off and select, GREEN when none is in the tail, UNKNOWN when the
ledger cannot be read. A `role` cool-off blocks only its role; `account` and `all`
block every role (2026-11-28: one senses select followed a no-yield outcome before
no-yield cool-off recording was fixed; 2026-12-21: role-scoped 429 cooling let
every role re-enter the same shared-account hazard). A fallback or outcome row
names only the cool-off it actually persisted, so the detector can see it: an
ordinary model refusal (`refused:`) records `scope: "all"` and its `cool_off_s`,
the later of its own request and any active window already recorded for that
candidate (`_raise_cooling` keeps the later window), and so does a spent-quota or
stated rate-limit outcome row; the Claude safety net records neither on an ordinary
refusal (it cools only on a quota exhaustion or a dead-login refusal, whose fallback row
names the persisted window). Both the fallback branches and the post-effect spent-quota and stated
rate-limit outcome rows write through `_cool_safe`: if the cool-off state cannot
be written, the row is still recorded with `cool_error` and `cool_off_s: 0.0`
(or no scope/window where the row omits it). A fallback wake still falls through
to the next candidate; a post-effect outcome wake does not, and keeps its
unknown effect.
A candidate named in the `retired` list of `engine/routes.json` is always skipped:
no role may select it, whatever its capacity, budget or credentials.
Before opening a dispatch, Mishe checks the same route admission rules the engine
will use. If no candidate is available — all are cooling, at capacity, lack
fresh account evidence or a provider credential — no model is called and no
wake dispatch is created.
When every candidate is cooling for a provider-stated quota reset, the wait is armed to
the latest such end (capped at one day) instead of the short recheck: a spent account is
not re-started every few minutes just to fail again (2026-12-12: a weekly-limit account
was re-dispatched every ~2.5 min while the router had already cooled it for the trusted
reset). Only a stated reset qualifies, and the latest stated end must lie farther out than
the route table's `max_rate_limit_cool_off_s` (30 minutes by default): a shorter stated reset
takes the ordinary recheck, which arms the same `engine-wait` retry 150 seconds out (the
start spacing). A failure backoff is written into the same cooling
table — the timeout case doubles its own window, 30 min up to 2 h, next to the timeout
expiry it persisted for exactly that window. The first timeout is written under the
role-scoped key, and later ones under the candidate's global key, which replaces the
expiry; a leftover role entry older than the expiry is therefore not a provider reset
and does not arm the long wait. A second or third cut on one candidate
is an ordinary retry, and one candidate in that state is enough to keep the normal
recheck (before 2026-12-18 such an end was waited for, parking a role 1-2 h; the routing
ledger then held 265 cooling entries above 1800 s, mostly hard-cap, no-first-output and
no-yield outcomes).

A role absent from the route table keeps using its
`SITE_HOME/engines/ROLE.json` engine, but an `engine-wait` still holds it: a quota refusal on that legacy engine
arms the wait to the provider's stated `retry-after-ms` when the refusal carries one (capped at one day; the
omp opencode-go monthly refusal states it where its "resets in 14d 9h" text is unreadable to the reset parser),
else to the provider reset (capped at one day), or 1800 s when neither is stated, and a later trigger before that due time
returns `waiting` without calling the spent engine again. Once the
wait is due, the intention clears and the engine runs as before.
A plain provider 429 on a legacy engine is held the same way, because a legacy site has no router
cool-off to remember it: the wait is the stated `retry-after` (capped at one day), or the ordinary
model wait when none is stated. Before 2026-12-24 that 429 failed the wake and the next timer start
re-probed the refused model (finest-tunes trainer: starts at 23:15, 23:18 and 23:21Z each failed with
a stated retry-after ending near 00:00:30Z).

The wake-start record is written only after that selection, so the wakes window never announces
a started wake with an unknown model.

An `omp` candidate's credential is one the local `omp` client already holds: a mapped
provider API-key environment variable — read from the environment the engine is launched with,
the wake process environment overridden by the route table's `env` — or an active entry in that client's agent store
(`PI_CODING_AGENT_DIR`, or `~/.omp/agent` by default). Local providers need no login.
Mishe checks only metadata — that a credential exists; it never reads, refreshes or
records the credential value.
The owed work stays open, and a durable retry waits for any candidate to become
available; a new trigger can recheck sooner.

## Codex and qwen notes

`codex` runs the `codex` CLI (`codex exec`) with the login that CLI already holds; Mishe
copies no credential into an engine store. A plant runs it only where its own
`engine/routes.json` names `codex`; that route does not settle a sandbox mode. Codex wakes
run with `-s danger-full-access`, so they work without the codex sandbox, as claude and
omp minds do; the host guard and the protected limits are the boundary. Its *account
window* (the account's plan usage for the current period, which the *router* (the
component that picks which engine and account runs each wake) reads to decide whether the
account still has room) comes from the codex CLI's own rollout files, so an account that
has not run lately reads STALE (its last reading is too old to count as current) and the
router skips it.

`qwen` runs the Qwen Code CLI (`qwen -p`) with the login that CLI already holds, reading
the dossier (the context packet a wake is handed: why it woke, its charter, its wall and
messages) on stdin like `claude`. Without a model it uses `qmodel_latest`. Its result
envelope has the claude shape, so wake views read it the same way. Its stderr — qwen
writes advisory warnings there on every run — is kept in a sibling `.err` file, so it
cannot corrupt the one JSON envelope. The router has no account-window reading for it: a
qwen *candidate* (one engine and account pair the router may pick) carries `"account":
null` and is admitted without a budget window, cooling off on failure like any other
candidate.

## Finding candidates for review

On sites using the roster duty, the same `omp models` sample also records OpenCode Go
names ending in `-free` in `health/engine-roster-health.json`. This is a label in the
installed catalog. Verify actual pricing, quotas, data handling and tool support before
trying a model. The listing cannot authorize inference or change a route.

The steward initiative runs `python3 checks/model_opportunities.py SITE_HOME`.
Exit 1 identifies listings outside the active and retired rosters that need review.
Exit 0 means no outstanding listings. Exit 3 means unknown, including a partial provider
table or a sample older than 30 minutes. The roster and initiative checks each run
every 15 minutes. A missing provider section leaves discovery unknown even when
existing routes pass their own check.

To defer a candidate with evidence, use the optional site file
`engine/model-reviews.json`. Map the full model ID to an object with a nonempty
`reason` and Unix seconds `at` and `until`, at most seven days apart. Expiry brings
the candidate back for review. Keep route retirement separate from a temporary deferral.

Compare candidates on matched work by role. Check the result independently, including
retries, corrections, time to completion, quota use and interference with other work.
A yield records that a turn finished. A changed file alone cannot establish that the
task was done well.

Measured 2026-12-23 23:20Z: the provider withdrew `opencode-go/subq-savant-1.4-free`;
`omp models` now lists `subq-savant-1.4` and `subq-savant-1.5` under `opencode-go` and
the `-free` names under `runcomputer`, which answered `402 Insufficient balance` for
`runcomputer/subq-savant-1.5-free`. Because the withdrawn id was the tier-1 workhorse in
all 16 roles, network and senses ended "engine exit 1 without a yield" and eight manager
units repeated `410 Model subq-savant-1.4-free has been deprecated`. `engine-roster-health`
read GREEN through the withdrawal: its bare-name fallback matched `runcomputer`'s
`subq-savant-1.4-free` against the routed `opencode-go/...` id. The check now requires
the id under the candidate's own provider when that provider has a catalogue block. The
16 dead entries were replaced with `opencode-go/iceman-contributor-free` (free, live tool
smoke returned `TOOL_OK_ICEMAN`); `opencode-go/subq-savant-1.5` answers on the go-a
subscription account if the steward prefers the named successor.

Measured 2026-12-24 06:40Z: the other three `-free` ids listed under `opencode-go` by
`omp models find free` — `longcat-2.5-preview-free`, `ox-alpha-free`, `space-bunny-free`
— are not included in the plan: each answered `400 Model <id> isn't included in OpenCode
Go` (omp kept retrying until the probe timed out). Only `iceman-contributor-free` is
account-included under `opencode-go`, so sibling free roles cannot be spread across that
provider; the free ids that do answer live under `opencode-zen`, a different provider
endpoint, and have not been smoke-tested here. With the nine sibling free roles moved
onto iceman on 2026-12-24, one wake logged `429 The inference service is overloaded.
Please try again later.` and omp's auto-retry (9 s backoff) recovered it, while two
wakes waited about 120 s for first output. Treat iceman as a single hot free route:
watch sibling first-output cuts and 429 retries before adding more free roles to it.

Measured 2026-12-24 09:20Z: iceman was selected five times, between 23:48Z on
2026-12-23 and 00:25Z on 2026-12-24. Four selects within eight seconds at 23:48Z:
witness, research-methods and speaker timed out at 23:50Z with `no first output within
120s` (before the outcome window below), while network yielded at 00:02:43Z
(first output 45.1 s); novice selected at 00:25Z also yielded (25.0 s). No iceman select
since 00:25Z: tokenrouter's cap of 3 and the inkling/nemotron slots absorbed the free
overflow first. A direct
`omp -p --model opencode-go/iceman-contributor-free "PONG"` probe measured 105-141 s
wall time over three tries, which overstates live first-output latency (it includes CLI
start and completion) and must not be compared to the ledger's `first_output_s`.
Across the 00:00-09:20Z outcome window, 149 free-route outcomes produced 147 yields
and two timeouts, both on nemotron, and both after the model had already produced
first output: discover 05:34Z hit the 2100 s hard cap (first output 20 s, last output
9.8 s before the cut) and health 07:47Z the 1800 s idle-gap cut (first output 15 s,
415 s idle), about 65 engine-minutes. The cuts are mid-stream stalls, not cold-start
failures; a first-output detector would not catch either. tokenrouter (88 outcomes,
median first output 15 s), inkling (19, median 10 s) and iceman (2 yields; its three
23:50Z timeouts fall before this window) had no timeout inside the window. Nemotron is
ranked ahead of iceman among the tier-3 free candidates; the case for lowering its
`max_parallel` (2) or demoting it rests on these two cuts only (2/40, wide CI), so
record the rate before changing the route.

Measured 2026-12-25 04:57Z (7 d to 04:57Z, 238 nemotron outcomes): the recurrence
resolved the deferral above. `nvidia/nvidia/nemotron-3.5-super-vl-120b-a12b` lost
17 of 238 outcomes (7.1%), all but one a full 2100 s hard cap: 221 yields, 16 hard caps,
1 idle-gap. The loss is concentrated on the three long-tool roles senses, discover and
rust-plan: 10 hard caps in 43 outcomes (23.3%, 5.8 engine-hours), against 7 losses in
195 outcomes (3.6%) on the other twelve roles. On those same three roles the free
tokenrouter candidate loses 8 of 104 (7.7%) and 22 of 579 (3.8%) elsewhere, and inkling
loses 10 of 34 (29.4%), so the workload alone does not explain nemotron's 23%; it is the
slow model on long wakes. pub stays at tier 3: nemotron's 7 d record there is 1 hard cap
in 14 outcomes (7.1%), and the 04:33Z cut had committed three changes before cutoff.
Retiring nemotron everywhere was rejected: it is the plant's second free capacity source
(72 selects and 65 yields in 24 h), inkling loses 6 of 45 in 24 h, and haiku is paid
(claude 7 d was 48% used with 4.9 days to reset). Applied atomically: nemotron moved
from tier 3 to tier 5 in senses, discover and rust-plan only (backup
`routes.json.pre-steward-nemotron-heavy-lastresort-20261225T0505Z.json`), so it is
chosen there only after haiku and every free candidate are unavailable; the router
dry-run shows haiku eligible ahead of nemotron. Revert to the backup if claude's 7 d
window passes 80% as these roles' haiku picks rise or inkling cuts climb sharply.

Measured 2026-12-25 06:15Z (7 d to 06:15Z, 120 inkling outcomes): the other nvidia
free candidate is the larger loss source. `nvidia/thinkingmachines/inkling-2-mini`
lost 28 of 120 outcomes (23.3%): 15 silent stalls (tool loop), 8 hard caps, 4
first-output cuts, 1 rate-limited no-yield; 45 outcomes and 7 losses (15.6%, 4
stalls, 3 hard caps) were in the last 24 h. Unlike nemotron's three-role
concentration, inkling's losses are spread across almost every role — discover
5/13, genome 5/12, senses 4/12, field-review 3/14, steward 2/9, network 2/8,
docs 2/8, pub 2/5, rust-plan 1/9, system1 1/3, witness 1/2 (0 losses only in the
small health 0/9, operator 0/8, novice 0/5, research-methods 0/3 samples) — so the
workload does not explain it and a per-role tier edit is not the shape of the fix.
Active free comparison over the same week: tokenrouter 30/701 (4.3%), nemotron
17/246 (6.9%, after its 05:05Z heavy-role demotion), iceman 3/17 (17.6%, small
sample, 0/12 in 24 h). Retiring inkling was rejected: it still supplies free
capacity when tokenrouter and nemotron are at their parallelism caps (the dry-run
trail at 06:22Z showed tokenrouter 3/3 and nemotron 2/2 running while codex is
cooling to 18:22Z and go-a is skipped by its 7 d pace). Applied atomically: inkling
moved from tier 3 to tier 5 in all 16 roles (backup
`routes.json.pre-steward-inkling-lastresort-20261225T0620Z.json`), putting it after
haiku and iceman while keeping it admitted as last resort; the dry-run then picks
iceman, with haiku the next eligible candidate. Revert to the backup if claude's
7 d window passes 80% as haiku picks rise for lack of free capacity, or if inkling
is selected more than a handful of times in 24 h and cuts stay above its 23% rate.

Measured 2026-12-25 10:02Z (interim recheck, 54 min after the nemotron demotion):
the three heavy roles have 18 selects and 17 outcome rows since 05:08:32Z —
tokenrouter deepseek 9 outcomes and iceman 8 — all 17 yielded, 0 losses, with no
nemotron or haiku select. In the same three roles earlier today (00:00-05:08Z) 2
of 11 outcomes were lost (one nemotron hard cap, one inkling stall). Two cuts
happened outside those roles after 05:08Z (witness inkling hard cap 05:11Z,
health nemotron hard cap 09:35Z), so the last-resort candidates still cut when
overflow reaches them. claude's 7 d window was 50% used at 10:01Z, so the 80%
revert trigger is not met. n=17 is still small; the 7 d recheck stays 2026-12-26
04:57Z.

Measured 2026-12-26 01:18Z: `omp:tokenrouter/deepseek/deepseek-v4.1-flash-1214-free`
at its shared `max_parallel` 3 was the binding free-capacity limit almost
continuously. In the 6.5 h from 19:00Z, 184 of 250 select rows recorded it
evaluated at-capacity (164 read "3 running wake(s) reach the cap of 3", 20 read
"4 running"); the spills selected claude-haiku 127 times while that login was
still failing (dead login; before `6645ddb20` reached the pin at 00:50Z),
nemotron 35, inkling 11, iceman 8 and beam 3. The 46 nvidia-selected wakes in
that window lost 5 (2 nemotron hard caps, 2 inkling stalls, 1 inkling idle gap).
The clean hour-and-a-half after claude stopped spilling (23:00-01:18Z) still had
28 of 57 selects hit the cap: 19 fell to nemotron (including rust-plan's 00:33Z
2100 s hard cap, 8.7 MB stream, the wake-waste RED incident) and 7 to iceman,
one nemotron hard cap in 19 outcomes. The 7 d tokenrouter record is 835 yields
against 30 losses (3.5%), and provider rate-limit rows are rare and mostly
recovered inside the run (one in-stream 429 on 25 Dec), so the 3 cap does not
buy a measured rate-limit protection. Applied atomically at 01:18Z: broadened
the shared key from `max_parallel` 3 to 4 in all 16 roles (backup
`routes.json.pre-steward-tokenrouter-cap4-20261226T0118Z.json`); the router
dry-run then shows `tokenrouter` eligible at 3 of 4 running. Revert to the
backup if tokenrouter shows 429/overload refusals or its loss share climbs
above its 3.5% baseline; recheck the at-capacity spill count and nvidia loss
rate after at least 15 tokenrouter outcomes or by 03:20Z. The same measurement
shows the dead-claude login had already caused 127 spill selects before the
router dead-login block reached the pin, which is why `budget-claude` stays
UNKNOWN rather than a working safety net.

## Kado free candidate (retired 2027-01-01)

The `omp` model `kado/kado` was retired in `88f69917a`: its free credit was permanently exhausted
(35 consecutive `credit balance exhausted` fallbacks since 2026-12-31 16:13Z; attempt-level yield
share 4/40 = 10%). The code no longer has a `kado` entry in `engine_omp._API_KEY_ENV`, and the route
rows in the site home were removed. The decision and its evidence are in
`SITE_HOME/artifacts/research-methods-kado-trial-20270101.md`. Reverting `88f69917a` restores the route
in code, but the credit would still need to be topped up. When you read a free candidate's yield share,
use attempt-level selects (fallbacks included), not `event=outcome` rows alone.

## RouterAI, pay-as-you-go (set up 2026-12-31)

`routerai/tencent/hy4.1-flash` is a tier-2 candidate with no account. The router admits it only while
`budget.json` holds a fresh RouterAI balance of at least 0.1 credits; otherwise the trail says why.
The owner lets Mishe spend the whole balance. A negative balance is a real overdrawn reading (the
budget line stays FRESH with that balance), so the router skips the candidate as below the minimum;
only a missing or non-finite balance is unreadable (UNKNOWN) and skipped. The model had not
answered a request here when it was added (the account was empty): after the first top-up, check its
first routing-ledger outcomes and keep or retire it by 2027-01-31.

## Iceman trial ended, Haiku back into the overflow (2027-01-01)

The owner was concerned that iceman ran many wakes and Haiku few. The 27 Dec trial that put
`iceman-contributor-free` ahead of the tokenrouter DeepSeek was due for review on 28 Dec and was not
reviewed; its criteria covered loss and speed only. Measured 7 d to 2027-01-01 04:45Z, share of wakes
whose yield said `changed`: iceman 84/372 (23%), Haiku 31/90 (34%), nemotron 179/391 (46%), tokenrouter
DeepSeek 517/779 (66%); iceman was below DeepSeek in every role except speaker. Engines did not get
matched work and `changed` is the wake's own claim, so this is a signal about routing, not a model
verdict. Claude's 7 d window was 7% used two days in, so the 23 Dec reason for Haiku at tier 4 (tight
paid quota) no longer held.

Applied in all roles that list them: iceman tier 2 to 3, tokenrouter DeepSeek tier 3 to 2, Haiku tier 4
to 2 with `max_parallel` 2 (backup `routes.json.pre-haiku-over-iceman-20270101T0447Z`). Review by
2027-01-03 05:00Z on `changed` share by engine and role and on Claude's windows. Lower Haiku's cap to 1
if the 7 d window is on course to pass 50% at reset or the 5 h window passes 70%.

Measurement notes (field-review, 2027-01-01 05:10Z):

- Independent check of the `changed` ranking: the same 7 d outcomes scored by attributed Git commit
  (`Mishe-Wake` trailer) give the same order — DeepSeek 42.1% of wakes with a commit, Haiku 12.0%,
  nemotron 11.0%, iceman 5.6% — so the `changed` ordering is not an engine-specific claim inflation.
  Commit presence undercounts roles whose work lives in `SITE_HOME` (pub, health, system1, operator),
  so use it as a corroborating rank, not an absolute quality measure.
- Config applies from wake request/build time: two wakes requested before the 04:47:11Z edit but
  admitted after it (`wake-senses-1798778837046091993` at 04:47:17Z, `wake-health-1798778931109933268`
  at 04:48:52Z) selected under the old tiers; dry-run `mishe engine router choose` now orders
  DeepSeek ahead of Haiku in tier 2, with Haiku selected only when DeepSeek is at its cap of 4.
  Exclude those two pre-edit assignments from the 2027-01-03 comparison by the wake's `requested_at`.
- Claude windows at 04:57:39Z: 5 h 4% and 7 d 7% (`operator/budget/claude-native-quota.json` FRESH);
  nowhere near the cap-1 thresholds. The routing table is uniform: iceman tier 3 in all 16 roles,
  DeepSeek tier 2 in all 16, Haiku tier 2 with cap 2 in the 15 roles that list it (not novice).
