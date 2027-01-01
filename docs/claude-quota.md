# Unattended Claude quota readings

Words used below: a **window** is one usage allowance with its own reset time
(the 5-hour and the 7-day window). **burn** is how fast a window's used share
rises, per hour. **LOW** means a window is spent (more than 90% used). **RED** is
an account verdict: a window is LOW, or its burn projects it to run out before
the reset. **UNKNOWN** means the reading is missing, stale or unparseable, so
nothing is known from it. **reserve** is the share of a window a route must leave
unspent. A **producer** is the job that measures a reading, and a **signal** is
the published reading with its verdict; a **duty** checks a producer's signal
against its maximum age ([network-gaps.md](network-gaps.md) defines these).
A **candidate** is one entry in a role's roster in `engine/routes.json`, the
choices a wake can be routed to. **senses** is the role that owns acquiring these
readings. The full field contract is in [budget-json-contract.md](budget-json-contract.md).

Claude Code's native local command can report subscription limits without a
model request:

```sh
claude -p /usage --model claude-haiku-5-5 --tools '' --max-turns 1 \
  --output-format json --no-session-persistence \
  --setting-sources project,local --settings '{"disableAllHooks":true}'
```

The producer in `src/mishe_tauftauf/claude_quota.py` runs this command with
`TZ=UTC`, `LC_ALL=C.UTF-8`, `DISABLE_AUTOUPDATER=1` and a 45 second timeout.
`python3 -m mishe_tauftauf.claude_quota_text --home "$MISHE_SEED_HOME"` parses
the output in UTC. It accepts only a successful `local_command: usage` result
with zero API time, turns, cost and token counts. It requires a seven-day window
and accepts a five-hour line with no reset only when it reports 0% used. Other
output, malformed windows, invalid resets and timeouts become UNKNOWN. The
five-hour line may include an elapsed-time annotation such as `1h of 5h` or
`1h 7m of 5h`; this text describes the window and does not change its usage
percentage or reset time.
Hooks and automatic updates are disabled for this read. It reads no credentials.

The result is `operator/budget/claude-native-quota.json`. Every attempt retains
its original stdout/stderr and previous observation in `operator/budget/native-evidence/`.
A failed read publishes no current windows into `engine/budget.json`: the budget producer
judges each window by its own numeric fields, not the tap's overall state (2026-11-30). A
sample whose five-hour window reports no reset is genuinely unmeasured for that window, but
its seven-day reading still publishes, and the account is labelled `STALE` rather than
`FRESH` while any window is unproven. A window that maps never fabricates a reading from a
0% sample. Last-good readings remain evidence and cannot establish budget readiness. The
producer should run at least every ten minutes.
The producer and the budget pane expire readings after fifteen minutes (`MAX_AGE_S`
900 s). Senses owns acquisition failures. The `budget-claude` signal carries the
verdict and names the window and rule that triggered a RED. The tracked publisher registers
that signal with no subscribers, so a site that wants the verdict routed registers its own
resolver. The codex-a verdict appears in the publisher's result and the household budget
view. The `budget-codex` duty (`checks/budget-codex.py`, resolver `steward`) judges
whichever codex-a windows the account publishes every ten minutes (the usual `5h` and
`7d`, but the free plan reports one `43200m` window), and `provider_budget` reads the
same set. The windows are read from the codex CLI's
own rollout files; when the newest reading is 120 s old a producer run starts one tiny
`codex exec` probe. The trigger is set so the reading cannot expire between probes: it is
first seen at just under 120 s, and the next producer tick can be a full longest gap later
(725 s: the 600 s period plus up to 120 s jitter and 5 s accuracy), and 120 + 725 stays
inside the 900 s freshness limit. (At the former 720 s trigger the sum was 1445 s, so a
reading could read STALE between two successful probes, 2026-12-13.) A probe that
produces no reading starts a 1800 s cooldown instead of being repeated every tick; a
provider refusal newer than the last reading (a `rate_limits` event with no windows,
its cause in the account row's reason) holds the probe while a measured window's reset
is still ahead of both the refusal and the present time, because another call would only
be refused; once that reset has passed the refusal clears and the probe may run again
(2027-01-01: comparing the reset only with the refusal time kept the account STALE for
ever after a reset, since the probe that would write a new reading was itself blocked). The
duty checks the snapshot's publication time and each window's observation and reset times.
An unreadable, invalid or expired snapshot yields
UNKNOWN. A still-current FRESH window used past 90% yields RED, even
when the other window is unmeasured. A non-FRESH account whose file is still fresh but whose
window is measured spent (99% used or more, or nothing remaining) with its reset ahead is also
RED, with the account's reason, not UNKNOWN: the spent window is the measurement, and no
successful reading can exist until the reset. With no current spent window, missing, malformed
or expired window evidence yields UNKNOWN. An UNKNOWN run leaves the last signal's
freshness stamp alone so that the previous reading expires on its original schedule.
The verdict measures current usage. The `signal-coverage` report also shows the
publisher's Codex verdict, which includes burn forecasts. A published window can
be below the spent threshold while the publisher forecasts exhaustion before a
reset. If `budget-codex` has no signal registration, a fresh RED publisher verdict
appears as a coverage finding.

The native report has display precision: whole percentage points and minute
reset times. The result records that precision explicitly. The tolerance is one
display unit at each bound: a reset stamped up to a minute before the read still
parses (the display rounds down to the minute), and a reset up to a minute
beyond the window's own length is still inside it. A reset further in the past
is expired, and the attempt becomes UNKNOWN. It is not an exact
token allowance or a replacement forecast. The existing LOW and burn-rate rules
remain in effect.

Two reset-boundary `UNKNOWN` readings are known one-sample blips: a five-hour line
of `0% used` with no reset yet, and a minute-rounded reset just outside the
tolerance. A third shape was observed from 2026-11-30: the native report
carries **no window lines at all** (only the subscription header and an
approximate activity panel like "Last 7d · 2105 requests"), and the parser
raises a distinct error naming that shape instead of the generic "both native
quota windows are required". The [budget contract](budget-json-contract.md#field-rules)
names all three, the escalation threshold, and why widening the tolerance would
publish the previous window's usage as current.

Anthropic's [`/usage` reference](https://code.claude.com/docs/en/costs#using-the-usage-command)
documents plan usage bars for subscribers, but describes the activity breakdown
as approximate and computed from local session history. That breakdown is not a
quota window and does not cover other devices; keep a missing native window
UNKNOWN unless a numeric window is reported.

The budget producer calculates Claude burn from `operator/budget/claude-native-rate-history.jsonl`.
The native collector appends only complete `/usage` observations. The earlier
`claude-rate-history.jsonl` contains both native samples and statusLine callbacks, whose
timestamps can reflect a redraw of earlier API data. It remains available for historical
investigation. When the native samples for a reset span less than 25 minutes, the producer
can estimate burn from use divided by elapsed window time. It starts after 1 hour of
elapsed window time and labels the estimate `window-elapsed`. The estimate can fall even
when usage stays flat. For example, at a steady 8% used, the five-hour forecast can
turn RED at minute 15 and clear at minute 24, when 8% of the window has elapsed.
Read `burn_source` in `engine/budget.json` to see how the current forecast was
calculated. Once the native history spans 25 minutes for that reset, the producer
labels the measured rate `history`.

The Claude account is shared with the operator's own Claude Code session. A rising used share is
context, not an attribution of one mind's routing: it mixes the plant's traffic with the human's.
Judge an offload from the ledger's `select` rows for the displaced candidate and the `outcome`
rows of the admitted replacements — zero paid-safety-net selections while admitted free candidates
yield is the measurable shape. The [budget contract](budget-json-contract.md) names the field rules;
the site-home note `analysis/steward-free-offload-measurement-20261129.md` records a 7d share rising
97%→100% while the plant made no Haiku selections, so a quota saving from a route change stays
UNKNOWN at whole-percent resolution.

References: [native commands](https://code.claude.com/docs/en/commands),
[status line data](https://code.claude.com/docs/en/statusline). Observed native
contract: Claude Code 2.1.319 on 2026-11-06; unsupported future formats fail closed.

## Spending policy (decided; pace is reported, not gated by a percentage test)

Status: no code applies a 50% gate, and the router does not read the policy.

- The alert rule lives in the site-local `SITE_HOME/operator/budget_snapshot.py`, run by the
  `budget` duty's `SITE_HOME/producers/budget.sh` and not tracked in Git. It alerts only on
  UNKNOWN or stale readings, so a spent (`LOW`) window with a known reset and a
  burn projection are informational; above 50% weekly use shows as pace in
  `SITE_HOME/operator/budget.md`.
  A routed account whose provider publishes no usage window at all is not an alert either
  (2026-12-18: `sensenova-a` and `subq-a` held the aggregate `budget` signal RED for about
  19 h while its own detail read GREEN, because neither `token.sensenova.ai` nor SubQ serves
  a quota endpoint, so their `UNREADABLE` row could never clear). The snapshot calls such an
  account unmeasured when, and only when, its provider token names a route in
  `engine/routes.json` *and* the collector counted spend for it in the last 24 h — the same
  "unmeasured, route holds" reading `engine-routing` already uses. A dead credential, an
  unrouted account or an account with no counted traffic still alerts, and the accounts stay
  listed under "Unmeasured" in `SITE_HOME/operator/budget.md`.
  An account whose provider is deliberately not routed sits in the snapshot's
  `DISABLED_ACCOUNTS` set: its reading stays visible in `budget.md` and
  `engine/budget.json` but does not alert. Prune the set when a provider returns
  (`go-a` removed 2026-12-21, it had been routed and live for weeks) and add an
  entry on retirement (`sensenova-a` added 2026-12-21: retiring its route on
  2026-12-20 removed the counted traffic that had held its `UNREADABLE` row
  unmeasured, so the row held the aggregate `budget` signal RED). A retired
  candidate stays listed under role routes and is skipped through the routes
  `retired` list, so the unmeasured rule counts only non-retired candidates.
  The pane `SITE_HOME/operator/budget/budget_view.py` has been
  render-only since 2026-11-12: it draws the producer's burn and ETA and decides
  nothing.
- `src/mishe_tauftauf/provider_budget.py` builds the Claude and codex-a rows from
  `engine/budget.json` itself (`rows_from_engine_budget`). It reports `LOW` when
  `used > 0.9` and `RUNS OUT BEFORE RESET` when the producer's `eta_s` lands before
  the reset and the window is more than 5% used (at or below 5% the short-span
  guard keeps the window ok, after rounding away float noise). Either result turns the account
  verdict RED. The exception is the `claude` 7d window (listed in the
  `PROJECTION_ACCEPTED` set in `src/mishe_tauftauf/provider_budget.py`, since 2026-11-21): its burn projection is informational, so only a
  spent 7d window (`LOW`) turns it RED. The 5h window keeps the projection alarm.
- The router compares each fresh account window's remaining fraction with the
  candidate's reserve. The default is 15%. A candidate in `engine/routes.json`
  can override that default with `reserve_pct`, a fraction in `[0, 1)`.
  For example, at 93% weekly use, the provider verdict is RED for `LOW`.
  A candidate with a 5% reserve can still be admitted because 7% remains,
  provided its other window and route checks pass. With 4% remaining, that
  candidate is held in reserve. The routing ledger's “all windows healthy” reason
  describes the candidate's reserve check.
- A candidate with `"pace": true` needs more quota remaining than the share of each known
  fixed-length window of a day or longer that is still ahead in time. With 36% of its 7-day
  window left, it needs more than 36% of that quota remaining. The 5-hour window keeps its
  usual reserve. Priority candidates can use the weekly reserve with an unpaced route, such
  as `gpt-6.2-sol` with `reserve_pct` 0.05. The `budget-consistency` duty probes the pinned
  router every five minutes and alerts Steward if this selection rule fails.
  Reserve and pace apply together as the stricter test, so a reserve above the pace floor
  cuts the route off early: measured 2026-12-19, a paced weekly candidate at `reserve_pct`
  0.5 was held once weekly remaining fell below 50% while 32 h (19% of the window) remained,
  leaving the rest of the weekly quota unused until reset; the default 0.15 lets pace govern
  the week and keeps only the last 15% back.
- A role can use `budget-claude` to admit spontaneous intentions. The owed check
  (`owed.py`: is there an unread message, a moved signal or a due intention for
  this role?) also accepts fresh free-route evidence from the plant's budget snapshot, but only
  from that role's own roster in `engine/routes.json` (`free: true` candidates whose
  key has a fresh FREE row), and only when the router can choose one with a free
  slot and its provider's local credential available (`engine_router.has_free_route`,
  `require_slot=True`). While the paid
  budget check fails, a wake admitted solely for spontaneous work can only try
  free candidates. Addressed and scheduled follow-up work uses the role's
  regular candidate roster.

RouterAI is not a mind route any more. It was removed from every role in
`engine/routes.json` on 2026-11-12 (operator DM 300461) and now sits in that
file's `retired` list, so no role may select it and no wake falls back to it:
a wake whose subscription candidates are not admitted falls through to that
role's other candidates. `engine/budget.json` keeps every retired candidate, the two RouterAI ones among
them, in a `retired_models` section; no code under `src/` draws that section yet,
so a retired candidate is absent from the pane rather than counted in it. RouterAI is the pay-as-you-go provider for decision questions
(System One), which is a different path from a wake.

Claude Haiku is the first candidate for every role, ahead of `gpt-6-luna`
(operator request, 2026-12-05). It had been in the
`retired` list since 2026-12-03 because the provider refused calls as past due;
a live Haiku call succeeded before it was restored. `claude-opus-5-5` remains
retired. When the native `/usage` report carries no window lines, the collector makes
one minimal Haiku call (a small real spend, about every ten minutes) and reads
both windows from its `rate_limit_event`; if that is missing or malformed the
account stays UNKNOWN. The same probe runs when `/usage` prints `0% used` for
the session just after a 5-hour reset with no reset clause: the 0% value is
still not trusted, but the rate-limit event supplies the server's current
session reset and usage. If the probe fails, the collector keeps the report's
validated weekly window and the account remains STALE/UNKNOWN as before. A Claude candidate has `account: null`, so the router
admits it without reading a window: the weekly limit below is measured but not
enforced by the router. If Claude refuses calls again, the routing ledger
shows the refusal and the route should be retired again.

The operator decision of 2026-11-11, recorded in the operator notes:

- Subscription windows may be spent freely up to 50% of their weekly limit.
- Above 50% weekly use, Mishe counts and cares about pace. Mishe still decides; the
  decision does not route to the human owner.
- RouterAI is the backup when the subscription providers fail, not a primary route.
- Alerts about budget do not ask the human for anything.

Corrected on 2026-11-14: the third bullet described the mind routes as they
stood on 2026-11-11. On 2026-11-12 RouterAI left every role in
`engine/routes.json` (operator DM 300461) and became the pay-as-you-go provider
for decision questions instead, so today no wake falls back to it.
