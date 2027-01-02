# `engine/budget.json` contract

Read this first if you are new. The file is one snapshot of how much of each model
account's quota is left, and what the router did with it. A *producer* is a timer-run
command that writes the file. A *duty* is a recurring check or producer declared in
`duties.json`, and a *signal* is its latest stored reading. A *wake* is one agent run for
one role, and a *resolver* is the role a duty's RED verdict wakes to act on it (see
[getting-started](getting-started.md) for these). A *window* is one quota period of an
account, named by its length (`5h`, `7d`, or a provider's own label such as `43200m`
on the codex free plan). Each window and each account is labelled `FRESH`, `STALE`,
`UNKNOWN` or `UNREADABLE`; anything other than `FRESH` means the router does not admit
that account, never that it is empty. A *candidate* is one `engine:model:account` route
the router may select for a role, and a *steward* is the role that owns budget allocation
(see [mesh](mesh.md)). `budget-consistency` judges the file's internal consistency;
`budget-opencode-go` watches the opencode-go allowance window (both below).

Paths written as `operator/…` or `producers/…` below are in the site home
(`$MISHE_SEED_HOME`), not in the git clone; they are untracked, so a clone cannot open them.
The `src/…` and `checks/…` paths are in the clone.

Four more terms recur below. The **ledger** is the append-only record of routing
decisions (`select`: a candidate chosen for a wake) and wake outcomes: `outcome` is
`yielded`, `timeout`, or `no yield (exit N)`, which may add `quota spent after acting` or
`rate limited after acting` (a provider 429 after the wake acted, whose stated retry-after
cools the account), all in `engine/routing-ledger.jsonl`; the ledger sections
count its rows. Some outcome rows also carry `first_output_s`: seconds from engine start until
the loop detects the first provider event, rounded to 0.1 s but detected only on the engine
process loop's 5 s poll, so recorded values land on 5 s multiples (in 272 ledger samples,
97.8% are exact multiples of 5, the rest within 0.3 s of one; the value is a detection-time
ceiling, never evidence that a provider answered in under 5 s). This excludes time queued before the engine starts;
the field is absent when that event was not observed. A `timeout` row also carries `cut`:
the bound that ended the run (`hard_cap`, `stall`, `idle_gap`, `first_output`,
`tool_wait_grace`, `soft_deadline`), the same kind the work record keeps, so a reader need not
re-derive it from the `reason` text. A `first_output` timeout row from omp also carries the
local-startup measurements when its per-process log was readable: `startup_s` (seconds from
engine spawn to omp's `provider proxy resolved` log line, the last local step before the
provider request), `session_s` (seconds from spawn to the stream's `session` timestamp),
`omp_log_first_s` (seconds from spawn to the log's first line), `omp_log_last_s` (seconds from
spawn to the last log line before `provider proxy resolved`, or to the last line written when
the process was cut before resolving — a lower bound on how long local startup ran) and `startup_phase_s` (the last
plain preamble "Still starting after Ns — phase: …" line before the session event, never a line
quoted inside a JSON event payload; its phase text stays in the work record).
They separate startup contention from provider silence; absent fields were not recorded. A
`first_output` timeout whose local milestone reached half the bound (60 s) is recorded
`local_startup: true` with `scope: "none"` and `cool_off_s: 0`: it did not cool the candidate,
because the provider did not get half the bound to answer in. When the cut detail provides
them, timeout rows also carry
`idle_s` (seconds since output last grew) and the numeric measurements `mem_mib`,
`mem_peak_mib`, `mem_max_mib` and `procs`; absent fields were not recorded. See the
[turn reference](reference-turns.md) for what omitted measurements mean. **Cooling** holds a
candidate out of selection until a time (`until`, epoch milliseconds) and names a reason, such as a
timeout.
A free-models-per-day 429 with a stated reset cools every free route from the same provider (the
model prefix before `/`, such as `opencode-go`) until that reset, not only the candidate that
failed; free routes from other providers, and paid routes including ones on the same account,
stay in service. The **native tap** is
`operator/budget/claude_ratelimit_tap.py`, which copies Claude's own `/usage` figures
into `claude-native-quota.json`. The **engine status** is the `quota.json` file the
engine writes with each account's windows.

Status: **active, partial**. `src/mishe_tauftauf/budget_producer.py` produces the `accounts`
section from the engine status and the native Claude tap (`mishe budget-produce --out …`);
`checks/budget-consistency.py` judges it. The router reads the accounts section through
`engine_router.live_status()`; it no longer reads `engine_usage.status` or refetches stale
readings. The producer also writes the routerai, cooling and ledger sections (`routerai`,
`free_models`, `paid_models`, `unclassified_models`, `retired_models`, `per_mind`,
`ledger`).

The `budget` duty runs the producer after the old collector: the site-local
`producers/budget.sh` runs the collector first and `mishe budget-produce` after it, so the
producer reads this tick's `quota.json`. The file's age limit is 900 s (`MAX_AGE_S` in the
producer), so a 600 s period keeps it fresh. A role whose candidate reads an account window
therefore never routes on stale evidence. Roles whose candidates are all free models or the
Claude safety net read no window and are unaffected. When a fresh window's `reset_at` falls
inside the timer period, the wrapper invalidates opencode-go's ~5-minute OMP usage cache
near the reset and schedules a transient start of the budget service shortly after every
such reset (not only the earliest one), so the reading lands on the refilled window instead
of leaving the account STALE until the next regular tick (2026-12-20 01:48-01:57Z: 10 go-a
selects spilled while the 5h window reset passed between ticks; 11:48-11:54Z: 2 more). When
a tick straddles a reset and the published window is still non-FRESH with its reset just
passed (the provider still described the expired window at 2026-12-31 13:03:01Z, 8 s after
the 13:02:53Z reset), the wrapper schedules one short retry (+60 s) to re-read the refilled
window in the same period instead of waiting for the next tick.

Each account row carries `source_observed_at`: when that account's source last spoke (the
native tap's own `observed_at` for claude, the engine row's `observed_at` otherwise), never
the file's `produced_at`. A missing or non-numeric stamp writes no field. An account carrying
a `reason` and no FRESH window whose `source_observed_at` is older than `--max-age` at the
file's own `produced_at` is RED in `budget-consistency`: the source went silent, which is a
different failure from a source that keeps re-observing and reporting a diagnosis. A spent
window is not silence: when the account carries a window measured at nothing left (99% used
or more, or no remaining) whose reset is still ahead, that measurement explains the STALE
state, no successful reading can exist until the reset, and the row skips the silent-source
test (`exhausted_windows` in the report still names the window). A structured future
`blocked_until` is the same known unavailability (for example a codex provider refusal
measured at 98% used that will not be re-read until its reset), and skips the silent-source
test as well; a past or malformed block does not. The rule
exists because the native `/usage` report lost its window lines upstream on 2026-11-30 and the
claude account sat UNREADABLE 58 h with nothing on the row aging.

Each fresh window carries `burn_h` (used fraction per hour over the rate history, needing at
least 1500 s of span within the same reset) and `eta_s` (seconds to 100% at that burn). A
`burn_source` says where a burn came from: `history`
(a measured rate reading) or `window-elapsed` (an estimate: used / hours elapsed in a 5h,
7d or 30d window, used only when history has no honest reading and at least 1 h of the window
has passed). A window-elapsed burn is an estimate, not a measurement.
The rollout reader labels codex-a's free-plan windows `1440m` (24 h) and `43200m` (30 d);
`WINDOW_DURATION_S` carries both, so elapsed-burn ETA and router pacing can see their
lengths. The older engine name `30d` still names the same monthly window.

Still open: per-candidate token attribution in the producer, and deleting the old writers
(step 5). The file already carries routing and ledger verdicts. The `budget-consistency`
duty is installed and separate from this producer. Dated rollout observations are in
`analysis/budget-contract-status-history.md` under the site home, not in this contract.
Owner of the model/account mapping: `engine/routes.json`. Owner of this contract: steward.

Claude burn uses `operator/budget/claude-native-rate-history.jsonl`, which contains
complete native `/usage` samples. The older `claude-rate-history.jsonl` combines
native observations and statusLine renders and is retained as historical evidence.

Codex-a burn uses `operator/budget/quota-history.jsonl`. `budget-produce` appends one row per
observation (`{"at": …, "q": {"codex-a/5h": [remaining, reset_at], …}}`). `at` is the engine's
`observed_at` for the reading. Deduplication compares against the newest usable Codex observation
in the burn history. Collector rows for other accounts can carry later collection times without
preventing a fresh Codex reading from being recorded. A stale or absent Codex reading writes no
row, so its burn is not measured until a fresh reading arrives, and the window-elapsed estimate
applies meanwhile; a missing row is not a zero burn.

Codex quota comes from the CLI's own session rollouts. `budget-produce` can run a
quota probe when the latest reading is at least 120 s old or missing
(`PROBE_AFTER_S`; the age that keeps the reading fresh between two producer ticks).
An attempt that produces no newer reading starts a 30-minute probe cooldown. The
next eligible producer tick can try again. A refusal is not an attempt worth
paying for: when the provider has refused a call (a `rate_limits` event with no
windows) more recently than the last measured reading, and a measured window's
reset is still ahead, no probe runs. The codex-a account row then stays STALE
with a reason naming the refusal time, the measured reading and the reset, so
`budget-codex` prints "refused until <reset>" rather than unmeasured. The router
still requires a fresh reading after the reported quota reset passes.

When the codex CLI is logged out, its rollouts read STALE even while the engine's own
codex-a credential reads FRESH. The producer then keeps the engine row and drops the
rollout row, so `budget.json` shows codex-a FRESH from the live engine reading (`14fd1addf`,
2027-01-01). The rollout row is dropped only when it is not FRESH and an engine row is FRESH;
a FRESH rollout row is kept as before.

When `budget-codex` reports UNKNOWN around a reset, steward can compare the
reset time in the quota history with the user journal for
`mishe-producer-budget.service` and the attempt timestamp and `reading` flag in
`engine/codex-probe.json`. Capture that file while diagnosing the delay because
each attempt overwrites it. If the file has already been overwritten, look for
the relevant CLI rollout metadata with a `codex-probe-*` working directory and
compare its quota errors and reading timestamps to the journal ticks.

## Problem (state before the 2026-11-12 cutover)

The budget window had three independent writers and a viewer that carried its own
mapping:

- `operator/budget/collector.py` writes `state.json` (turns/tokens from transcripts).
- the engine status path writes `quota.json` (account windows).
- `operator/budget/claude_ratelimit_tap.py` writes `claude-native-quota.json`.
- `operator/budget/budget_view.py` carries `MAP` (account -> provider names) and computes
  used %, burn/h, ETA and verdicts itself.

Consequences observed 2026-11-10:

1. Free models (`longcat-2.5-free`, `opencode-go/beam-free`, `ollama/k2-horizon-7b`) have
   `account: null` in `routes.json`, but `budget_view.MAP` books their turns under `go-a`,
   so `go-a` reads 100% while the free models keep running.
2. The routing ledger counts a wake only at completion. Timeouts and no-yield wakes are
   never counted, so the places where tokens burn fastest vanish from the table.
3. The router (`engine_router.assess`), the budget window and the duties each read a
   different combination of the three writers, and disagree without any check.

## Design

One producer writes one file, `engine/budget.json`, atomically. Every other consumer reads
only that file and computes nothing itself.

- **Producer**: `src/mishe_tauftauf/budget_producer.py`. Writes `engine/budget.json` atomically
  with `produced_at` and its own id. The shipped slice builds only the `accounts` section, from
  `quota.json` and `claude-native-quota.json`; the ledger sections will also read `routes.json`
  (mapping owner), `engine/routing-ledger.jsonl`, `engine/routing-state.json`, `state.json` and
  `engine_router.live_status()` for the live account windows.
- **Consumers**: `engine_router.assess()`/`live_status()` (account windows and routing
  assessment), `budget_view.py` (render only), the steward, and the `budget-consistency`
  duty. None of them reads `state.json`, `quota.json` or `claude-native-quota.json`
  directly after migration, and none carries a model/account MAP.
  `live_status()` reads the `accounts` section and maps each window (`remaining`,
  `reset_at`, `state`) into the row shape :mod:`engine_policy` admits on; the router adds
  `UNREADABLE` to its non-admitting states. A missing, malformed, wrong-schema or
  older-than-`MAX_AGE_S` file reads as no status (UNKNOWN), never as an empty reading.
- **Migration**: the producer and `budget_view.py` render-only ship as one independent
  delivery. The old writers and the viewer's MAP/computations are deleted in the same
  delivery, or the delivery is not activated. No two sources at any activated state.

## Schema (version 1)

```json
{
  "schema": 1,
  "produced_at": 1794321600.0,
  "producer": "src/mishe_tauftauf/budget_producer.py",
  "accounts": {
    "claude": {
      "provider": "claude-code",
      "state": "FRESH",
      "observed_at": 1794321447.2,
      "windows": {
        "5h": {"used": 0.28, "remaining": 0.72, "reset_at": 1794327600.0,
               "source": "claude-native-usage", "observed_at": 1794321447.2, "state": "FRESH"},
        "7d": {"used": 0.95, "remaining": 0.05, "reset_at": 1794366000.0,
               "source": "claude-native-usage", "observed_at": 1794321447.2, "state": "FRESH"}
      }
    }
  },
  "free_models": {
    "omp:longcat-2.5-free": {
      "free": true, "account": null,
      "turns_1h": 12, "out_1h": 123, "in_1h": 456,
      "turns_24h": 120, "out_24h": 1234, "in_24h": 4567,
      "last_outcome": {"role": "docs", "outcome": "yielded", "at": "2026-11-10T14:35:18Z"},
      "pending": 1
    }
  },
  "paid_models": {
    "omp:minimax-code/MiniMax-M3.1-Flash": {
      "free": false, "account": "minimax-a",
      "turns_1h": 3, "out_1h": 40, "in_1h": 50,
      "turns_24h": 20, "out_24h": 200, "in_24h": 300,
      "last_outcome": {"role": "genome", "outcome": "timeout", "at": "2026-11-10T13:28:00Z"},
      "pending": 0
    }
  },
  "retired_models": {
    "omp:routerai/deepseek/deepseek-v4.1-flash:-": {
      "free": null, "account": null, "in_routes": false, "verdict": "RETIRED",
      "note": "retired from routes.json: no role selects it",
      "turns_1h": 0, "turns_24h": 0, "out_1h": null, "out_24h": null,
      "in_1h": null, "in_24h": null,
      "last_outcome": {"role": "rust-plan", "outcome": "yielded", "at": "2026-11-11T08:41:39Z"},
      "pending": 0
    }
  },
  "per_mind": {
    "genome": {
      "omp:longcat-2.5-free": {"turns_1h": 2, "out_1h": 20, "in_1h": 30,
                               "turns_24h": 10, "out_24h": 100, "in_24h": 150,
                               "last_outcome": {"outcome": "yielded", "at": "..."}}
    }
  },
  "cooling": {"genome|omp:longcat-2.5-free:-": {"until": 1794255604449.7, "reason": "timeout"}},
  "routing": {
    "state": "GREEN", "reason": "every role has an admitted candidate on fresh windows",
    "roles": {"genome": {"selected": "omp:longcat-2.5-free:-", "decision": "select"}},
    "cooled": []
  },
  "unknowns": ["claude-native-quota.json unreadable: ..."]
}
```

### Field rules

- **Keys** are the router candidate key `engine:model:account` (`account` is `-` when
  null), exactly as in `routing-ledger.jsonl` and `routes.json`.
- **`accounts`** come from the engine status windows (`quota.json` shape) plus the native
  Claude tap. `used` is `1 - remaining`. A window's `state` is the engine's own label carried
  through: `FRESH`, `STALE`, `UNKNOWN`, `UNATTRIBUTED` or `UNREADABLE`. Only a window the engine
  labels `FRESH` can be `FRESH`, and the producer re-ages it at its own `now` (observed within
  `MAX_AGE_S`, not from the future, reset still ahead), otherwise `STALE`. Every non-`FRESH`
  window state is a legitimate non-admitting state, never a malformed file. An account is
  `FRESH` only when every window is `FRESH`; `UNREADABLE` with no windows or with a malformed
  window (one the producer cannot read a number from); otherwise `STALE`.
  An account carrying a source `reason` is `STALE` even when every window is `FRESH`:
  the windows can all be fresh while the account is not fully usable (an OMP credential
  block with an until time, or a diagnosed window that was not publishable at all and
  stays unproven). `budget-consistency` rejects an account labelled `FRESH` with a reason.
  Provenance is the engine's own `observed_at` (window, else account); a window with no
  observation time is dropped, never stamped with the collection time. A missing or unreadable
  account is `UNREADABLE`, never OK. An account with no windows carries the source's own
  diagnosis as `reason` when that source reported one (2026-11-17: the native tap's
  `five_hour reset not yet reported; sample not trusted`), so a consumer names the cause
  instead of repeating `UNREADABLE`; it is evidence about a failed read, never a window and
  never a headroom claim. `routing.state` is `UNKNOWN` when a windowed candidate's
  account row is missing or its window is `STALE`, `UNKNOWN` or `UNATTRIBUTED` (the Claude
  safety net reads no window and is not counted), so missing collector output cannot read as
  GREEN. An account that is `UNREADABLE` because its provider publishes no usage window
  (windowless, e.g. `subq-a`, `sensenova-a` and `runcomputer-a`) is not missing evidence: its route holds and it is named in
  `routing.unmeasured` while `routing.state` stays `GREEN` (commit `1c18bc546`). A
  `STALE` account that carries a structured `blocked_until` timestamp (the end of an OMP
  credential block or of a provider refusal, carried from the engine status auth row or the
  codex refusal's window reset) that parses to a time in the
  future is known unavailability, not missing evidence: its route holds (it still never
  admits) and it is named in `routing.blocked` while `routing.state` stays `GREEN`. A
  past, malformed or absent `blocked_until` still reads as stale and turns `routing.state`
  `UNKNOWN`; a role whose only candidate is blocked still reads `RED` (no working
  candidate). SenseNova
  (`token.sensenova.ai`) publishes no usage, balance or quota endpoint (probed 2026-12-15:
  `/v1/usage`, `/v1/credits`, `/v1/balance`, `/v1/quota` all 404), so `sensenova-a` is windowless
  like `subq-a`; its selectable route is the free candidate, which needs no window, while a
  windowed route on the account holds until a fresh window exists. Runcomputer
  (`api.runcomputer.id/v1`, registered 2026-12-16) is the same shape: its tier-0 free candidate
  (`deepseek-v4.1-flash-1214-free`) needs no account window and `RUNCOMPUTER_API_KEY` in the
  route env alone admits the provider, verified live at zero balance (free model answers, paid
  sibling does not).
The account row carries the source's `reason` itself, truncated to 200 characters, so the
holder of `budget.json` reads the cause without re-deriving it (2026-12-12: an OMP credential
blocked until a date, carried from the engine status). When the engine status auth row names
a `blocked_until`, the account row also carries that ISO timestamp as `blocked_until`
(truncated to 64 characters; non-strings dropped), which the router parses for the known-block
rule above. The codex reader writes the same field from a provider refusal's window reset.
`tools/fleet_view.py` shows `reason` after the account state, cut to 90 characters.
  Two native-tap `UNKNOWN` shapes are single-tick blips, not accounting failures:
  (1) `five_hour reset not yet reported; sample not trusted` (native `/usage` prints
  `0% used` with no reset just after a reset; the collector now probes one minimal Haiku
  call for its `rate_limit_event` and stays UNKNOWN only if that probe fails), and
  (2) `quota reset is expired or outside its window` (the minute-rounded reset stamp falls
  just outside the 60 s tolerance). Both clear on the next sample. The third shape,
  (3) `native quota windows not reported; the report carries no window lines`, is NOT a blip:
  it has been observed continuously since 2026-11-30, when the native report
  returns only the subscription header and an approximate activity panel like "Last 7d · 2105
  requests", with no "Current session" or "Current week" window lines. It persists across
  samples and must be read as a standing upstream condition that keeps the affected windows
  non-`FRESH` until the report carries window lines again. With per-window mapping (2026-11-30) the seven-day value IS published from such a
  sample: the producer judges each window by its own numeric fields, publishes the seven-day
  reading, and keeps the account `STALE` (not `FRESH`) while the five-hour window is unproven,
  so a missing window never masquerades as fully measured. Escalate only on more than two
  consecutive `UNKNOWN` samples, or a missing seven-day value in an otherwise readable sample;
  widening the reset tolerance or the trust rule to erase the blip would publish the previous
  window's usage as current.
- **`free_models`** are the `routes.json` candidates with `free: true` / `account: null`.
  They get their own rows and MUST NOT be summed into any paid account window. Their
  verdict is `FREE` with `no limit known`, plus turns/h and last outcome. A free row's
  `observed_at` is the producer's read time, not the newest ledger event of any role: a free
  route has no window to age, and on a quiet ledger that old event would read stale and hold
  a free route with an open slot (fixed in 54b0772f).
- A free candidate on the same provider as a paid account (for example any
  `omp:opencode-go/*` candidate and `go-a`) still spends that provider's shared
  quota: `engine/accounts.json` ties go-a to the default OMP client's
  opencode-go credential, and the provider reports one `shared` quota for that
  account. `verdict: FREE` means the router reads no account window for the
  candidate, not that the candidate costs nothing. Observed 2026-11-20: go-a
  fell about 4%/h while the main ledger had zero go-a-attributed selects, with
  `hy4-flash-free` free selects locally and glm-5.3 selects in two sibling
  plants on the same credential. `budget-consistency` rule 2 catches a free
  model *booked under* a paid account, not this shared-quota case; the drop in
  the provider quota history is the detector.
- A window on an account shared with the operator's own session is context, not an
  attribution of one mind's routing. Judge an offload from the ledger's `select` rows
  for the displaced candidate and the `outcome` rows of the admitted replacements: a
  shared percentage can keep rising while the plant's own selections of a paid
  candidate are zero (2026-11-29 17:48–22:3xZ: zero Haiku selects while the Claude 7d
  window rose 97%→100% with Ilya's Claude Code on the same account). Detail in
  `analysis/steward-free-offload-measurement-20261129.md` under the site home.
- **`paid_models`** are candidates with an account. Their spend is the ledger's, not a
  share of the account window. **Exception (steward decision, DM 300199):** the Claude
  subscription safety net is listed here with `account: null`, `in_routes: true` and an
  explicit note that no unwindowed subscription window is read. The producer never infers a
  quota account for it; the exception is not a general rule for `account: null` candidates.
- **`unclassified_models`** are ledger candidates absent from `routes.json`. Free or paid
  cannot be read from the file, so they are never placed in `free_models` or `paid_models`
  and never inferred from their names. Each row carries `free: null`, `account: null`,
  `in_routes: false` and `verdict: UNKNOWN`, with the same turns/pending/last-outcome fields.
  Their last outcome is kept whatever its age, including older than 24 h, so a retired
  candidate stays visible. They also appear in `per_mind` and are named in `unknowns`.
- **`retired_models`** are the candidates named in the `retired` list of `routes.json`
  — removed from every role, so no role may select them. Each row carries `free: null`,
  `account: null`, `in_routes: false`, `verdict: RETIRED` and the note
  "retired from routes.json: no role selects it", with the same turns/pending/last-outcome
  fields. A retired candidate keeps its last outcome whatever its age, so its spend stays
  visible; its rows are **not** named in `unknowns`, because a retired candidate is known,
  not unclassified. Retired and unclassified are different things: the two RouterAI
  candidates in the site's `retired` list read as retired, while a candidate that only
  appears in the ledger (an older model, a model since removed without a `retired` entry)
  reads as unclassified.
- **`ledger`** is the meta block for the ledger sections: `present`, `events` (rows read as
  events), `malformed_skipped` (lines that were not valid UTF-8 or not a JSON object, plus
  select/outcome/fallback rows with no role or key string; all are excluded from the counts
  and named in `unknowns`, so the counts are partial whenever this is nonzero), `newest_event_at` (the newest ledger event, not proof the
  collector ran or the ledger is complete) and `produced_at` (the producer clock). An idle
  ledger and a failed writer can both show an old `newest_event_at`; a consumer must not read
  an old value as either fresh or failed without also checking `produced_at` and the `unknowns`.
  The ledger is append-only, so the producer does not re-read it whole every 10 minutes: the
  first run (or a run after the cache is missing, corrupt, or the ledger was replaced or
  rewritten in place — checked by device/inode and a prefix fingerprint) scans from the start
  and keeps the whole-file aggregates in `engine/budget-ledger-state.json` (site-local derived
  state, safe to delete), and each later run reads only the complete lines appended since the
  saved byte offset. `events`, `malformed_skipped`, `newest_event_at`, every candidate's
  last outcome whatever its age, and the 1 h/24 h turn counts are therefore still whole-file
  facts; a final line without a newline waits for the writer to finish it.
- **Ledger counts** include every `outcome` event (`yielded`, `timeout`, `lost`, any
  other) and every `select` with no later `outcome` or `fallback` for the same wake, role and
  candidate key is `pending` (UNKNOWN, never 0), until the router's own bound expires it: a select
  stamped with a ceiling stops counting at that ceiling, an unstamped one at the site horizon
  (`hard_timeout_s` in `routes.json`), each plus the 120 s settling grace `engine_router` already
  applies when deciding what is still running (since 2026-12-13; before it, an interrupted wake's
  select never closed and read as load that did not exist — 105 open selects, 100 older than a day
  that morning). A wake that times out or dies is counted, because that is where burn is
  highest.
- **`per_mind`** is actual spend per role per model from the ledger, not a historic share
  estimate. It replaces the "historic 6h share" column of the pre-cutover `budget_view.window_models`,
  deleted with the 2026-11-12 render-only switch (step 3 below).
- **`routing`** is `engine_router.assess(routes, live_status, cooling, now)` computed by
  the producer at write time, so the view and the router cannot disagree about the next
  selection. A declared role absent from `routes.json` is added after the assessment with
  `decision: "legacy"` (`"legacy-unknown"` when its engine config cannot be read), its
  configured engine as `selected` in candidate-key form, and a single eligible `trail`
  entry naming that engine. The router's state/reason and routed roles are unchanged;
  these rows only let the budget window name the model every mind will run next.
- **`routerai`** has two lines, `llm` (minds' RouterAI turns on the shared key) and `decision`
  (System One choice questions). Both carry the shared key `balance` from
  `routerai GET /api/v1/credits`, its `balance_unit` (`credits`; not confirmed as rubles),
  and `provider: "routerai"`. `observed_at` belongs to each line's own read: `llm` carries
  the balance read time (null when the balance read failed), while `decision` carries the
  decision-ledger read time on a readable config and ledger and is null on the config or
  ledger UNKNOWN paths — never inherited from the shared balance fetch, so a failing
  /credits does not make a fresh decision reading look unobserved (2026-12-27). `llm` adds
  `turns_24h`: `outcome` events for `omp:routerai/*` candidates in the last 24 h, counted
  from only the ledger tail that can hold rows in that window
  (`router_text.ledger_events(since_ms=...)`), so the 10-minute producer does not decode
  the whole append-only ledger; an unreadable ledger yields 0. Its `state` is `FRESH`
  only with a balance, else `UNKNOWN` with `reason` naming the exception class. Per-call
  spend is unknown (`spent: null`, `spend_state: "UNKNOWN"`) because RouterAI exposes no
  cost for the shared key; `spend_limit` is `null` because there is no cap below the key
  balance (owner, 2026-12-31). `decision` reads `engine/decision-providers.json` and the decision
  provider's own daily ledger for `model`, `daily_cap`, `calls_today`, `calls_remaining`,
  `spend_limit`, `spent`, `spend_remaining` and `price_per_1m_input`; a missing or
  unreadable config or ledger is `UNKNOWN` with `reason`, never a default cap or zero.
  A readable decision line is `FRESH` with its own `observed_at` even when the shared
  balance read failed, carrying `balance: null` and `balance_note` that /credits exposes
  no split per budget.
- **`fleet`** appears only in a *sibling's* copy, written by the
  `fleet-budget` duty (`src/mishe_tauftauf/fleet_budget.py`, config `fleet.json`). One host
  runs several plants that spend the same subscriptions, so the plant that owns the producer
  copies its file to each listed sibling's `engine/budget.json`, and keeps the same
  per-plant usage locally in `engine/plant-usage.json` (the producer's own
  `engine/budget.json` never carries it, so the budget view formats that local file).
  `tools/fleet_view.py` renders it as one `usage` line under the first plant block.
  The mirrored `budget-free` value is derived per sibling: `fleet_budget.sibling_free_keys`
  reads the free models the sibling's own `engine/routes.json` or legacy `engines/*.json`
  names (read-only), and `derive_free` restricts the shared cooling verdict to those models;
  a sibling whose roster names no model the shared `free_models` tracks keeps the source-wide
  verdict (2026-12-24: tgft's only model was cooling while the source plant's 3 other free
  routes kept a GREEN reading that drove ~600 wasted 429 wakes a day). When the restriction is
  active the reason names it (`all 1 free routes this roster can use are cooling`); a
  tracked route that is retired or absent from `in_routes` reads UNKNOWN (`no free route
  this roster can use is selectable`), and an untracked roster keeps the source wording
  (`7 of 7 free routes admit work`). Routed candidates are keyed as the router keys them
  (`engine:model:account`, account `-` when null), so a free route on a named account
  restricts the verdict instead of falling through to source-wide.
  Before writing, the
  mirror checks the binding itself (`fleet_budget.isolation_problems`): a sibling whose
  site records another prefix in `plant.json`, or whose units name another home, is
  refused — nothing is written into it (no `engine/budget.json`, no mirrored signals)
  and the duty reads RED naming the plant and why (`refused: …`), the same crossing
  `plant_lock.guard` refuses for `sync` and `doctor` (2026-11-20 crossed-sync damage).
A site with no `plant.json` yet is judged on its units alone, and no evidence at all
is not a problem. A second, separate check judges only the sibling's pinned release:
if it would start this plant's `mishe-*` wake or next-due units, the copy still mirrors
(`fleet_budget.release_isolation_problems`, by the sibling's bound directory, since a
plant label is not a directory name) but its `fleet` block carries `release_isolation`
naming why, and the duty's verdict text says `ok; release isolation: …` while staying
exit 0 — the sibling needs the evidence, and its pin is fixed by promotion, not by this
writer refusing. `fleet` names the source
plant (`from`) and when it was copied (`copied_at`); `produced_at` is kept unchanged, so the
  sibling ages the copy out by the same `MAX_AGE_S` as here. `plant_usage` is 24-hour token
  and request counts per plant (`by_plant`), read from the OMP stats database by folder and
  bucketed through the plant registry: a stats folder is a suffix of the working
  directory (cwd) the stats row was recorded under (`-gk-novice-test`),
  and a plant is named by its unit prefix (`gk`) or by the directory holding its site
  (`grainneukeln`). A label matches only at a `-` boundary, so `-mishe2-tmp` does not
  match `mishe`, while `-mishe-tauftauf-shell` matches the main plant's longer label.
  The longest matching label wins only when every matching label names the same plant;
  if a folder matches labels belonging to different plants, it stays under `unassigned`
  rather than being charged to either. A folder matching only one plant's label with an
  extra `-suffix` remains attributed to that plant because the stats row contains no path
  to distinguish a subdirectory from a sibling checkout. Other unmatched folders stay
  visible under `unassigned`. Every registered plant is listed, so a
  sibling can see which plant burns a shared window; a zero window alone is not idleness.
  `last_seen_at` (ms) is the plant's newest stats row, read per plant with a folder-filtered
  `MAX(timestamp)` aggregate (`stats_boundary.query(..., newest=True)`): one row per folder
  whatever the table size. A folder no label maps is kept under `unassigned` and is not
  charged to any plant's `last_seen_at`, so a plant whose spend sits only under an unmapped
  folder shows a zero window and an UNKNOWN age, never an implied idle; check the
  `unassigned` map for that spend. A row cap is not used for this because this host writes more rows per day than
  one capped read holds (10000 rows spanned 17 days on 2026-12-12), which would silently drop
  a plant that ran between cap rows ago and now. A plant absent from the aggregate has an
  UNKNOWN age, never an implied idle. A failed read is recorded as `error` (and
  `last_seen_error` for the age read), never as an idle plant with zero use.
  `tools/fleet_view.py` renders that failure instead of an idle zero: a
  present `last_seen_error` appends `last_seen UNKNOWN (<error>, cut to 80
  characters)` to the usage line, and a sibling with zero in-window tokens
  but a fresh `last_seen_at` is listed with `last run <age>` rather than hidden
  (when the stats writer is fresh — see below).
  `stats_writer_age_s` and `stats_writer_stale` (older than a day) judge the writer itself:
  the omp one-shot engine runs `--no-session`, so omp's stats ingest has no session file to
  read and the database stops receiving rows while wakes keep running (newest row
  2026-12-12 14:46Z, read 2026-12-13 21:29Z). Every per-plant zero is then UNKNOWN, not
  idle. The zero rows and their `last run` ages are the dead database's own stale rows, so
  the view leads the usage line with
  `stats writer STALE (<age>): token use UNKNOWN, zero rows are not idle plants` and drops
  those zero rows, keeping only nonzero totals after the warning (putting the warning after
  six plants' zero rows cut it off at 170 columns on the live view, 2026-12-19). No row at
  all is `stats_writer_error`, rendered as `stats writer UNKNOWN`. Token use is therefore
  UNKNOWN in this database from the cutover to
  `--no-session`; the wake streams' own `usage` records are summed per wake by
  `tools/wake_cost_rows.py` (per wake and model) and at fleet scale by
  `fleet_budget.wake_usage`: `engine/plant-usage.json` carries it under `wake_usage` (1 h) and
  `wake_usage_24h` (the same reader over 24 h, written beside the frozen stats column since
  2027-01-01). Each plant
  entry's `tokens` is the sum of four counters it also carries: `input`, `output`,
  `cache_read` and `cache_write` (added 2027-01-01 in 21250b5ee so the cache re-read share can be
  seen; `tokens` itself is unchanged). The view
  prints both keys as rows, `wake usage 1h: mishe 81,726,931 tok; bssh ...` and
  `wake usage 24h: mishe 414,340,843 tok; gbt 40,621,342 tok ($0.75); ...` (the 24 h row
  added 2027-01-02, b1c43d1), naming each plant that burned a shared subscription from its
  `wakes/*.prompt.out.jsonl`
  `message_end` records (decoded by `omp_usage_text`). A paid plant also shows its
  provider-reported spend in parentheses, `bssh 1,234 tok ($1.74)`; a plant whose turns cost
  `$0.00` shows tokens alone, so a free route's token count is not read as money. The
  `fleet-budget` signal text below carries tokens only, no cost. A plant whose site cannot be read is
  named UNKNOWN, never shown as zero; a stale scan is UNKNOWN. A plant that was scanned and
  spent nothing is a measured zero, not a missing plant: it is listed after the spenders as
  `idle: tgft 0 tok` when no wake stream fell in the window, or `no tokens: gbt 0 tok
  (7 wakes)` when that plant woke and every turn was zero-usage (a model-less quota wait or
  a 429 refusal, as gbt/gk showed on 2027-01-02) — a spent account is not called idle —
  while a plant with undecodable turns keeps its UNKNOWN text. A turn
  the decoder cannot read (a provider error with no response id, a missing counter) is
  counted as `undecodable` rather than dropped, and a plant with no decoded tokens but
  such turns is named `PLANT UNKNOWN (N undecodable turn(s))` instead of reading as idle;
  a plant with decoded tokens keeps its token total (2026-12-15: `bssh` showed 0 tokens
  while 27 assistant turns ran). The budget view itself does not read it.
  The same burners ride the `fleet-budget` signal text: it ends with
  `usage 1h: mishe 81726931 tok/14 wakes, bssh …`, largest first, appended to a GREEN or
  RED text (never to the no-plant UNKNOWN one). An unreadable wake scan appears there as
  `usage 1h: UNKNOWN (wake streams unreadable)`.
  A plant can yield inside the 24 h window and still lose most of its wakes, so a second
  line names who lost them: `wakes with no yield, 24h by role: mishe 14 (novice 2, health 2,
  genome 2, +7 role(s))`, counting the starts 1 h–24 h old whose key has neither a yield
  receipt nor a work record, most lost first, at most four roles named per plant
  (`no_yield_by_role` in `engine/plant-usage.json`). It is the same count the signal's
  finding gives as one total, split by role. A plant whose pinned release writes no wake
  streams has nothing to tally and is absent from this line, not counted as zero.
- **Fleet signal rows**: each plant block in `tools/fleet_view.py` also carries the
  release it runs (`pin`, from `runtime/current` with `health/runtime-release.json` shown as
  a STALE record when they disagree, and a pointer whose target is gone shown DANGLING —
  `realpath` still names the deleted release's sha, so agreement alone would read as running),
  starts (`wake-<role>-<ns>.prompt.md`/`.work-start.json`) and yields in 24 h / 6 h / 1 h
  with the age of the newest yield (counted by wake key from the file names in the site's
  `wakes/`, so no file is opened and two start markers for one wake count once; on
  2026-12-24 bssh read `wakes: 39 in 24h (0 in 1h)` as if idle while 56 wakes started and
  failed in the hour, so the row now names starts and yields separately: `N started (A in 6h,
  B in 1h), M yielded (C in 6h, D in 1h)`); a plant with no yield in the window shows the age of its last
  one ever, with `(parked: wake paths disabled)` appended when every wake path is
  disabled — the same parked fact the `fleet-budget` finding names, from one shared read
  taken only for a silent plant),
  and the failed user units charged to it by unit prefix from one
  `systemctl --user list-units --state=failed` read, taken once for the whole
  host. The row is count-first and names the units, `failed units: N: a, b, …`,
  the first 3 names sorted then `(+k more)` (2026-12-14: a count could not tell
  one missing producer tree from many faults). A failed unit naming no
  registered plant is charged under `unassigned` and rendered as its own footer
  row, `failed units unassigned to any plant: N: a, b, …` (6 names, then
  `(+k more)`); a systemctl failure reads UNKNOWN, never zero.
  These per-plant findings also ride the `fleet-budget` signal itself: after a clean
  mirror, `checks/fleet-budget.py` runs `fleet_budget.fleet_findings` over every
  registered plant (read-only: wake file names, one `systemctl --user` failed-units
  read, one `systemctl show` of each plant's own `<prefix>-dual-probe.service`,
  the pin pointer/record pair, and `operator/dual-probe.jsonl` in the site home)
  RED on the signal — when a plant has any failed unit, no yield in 24 h (unless it is
  parked, below), a
  wake start at least an hour old without its matching yield receipt, a stale pin
  record, a dangling pin target, or a pin whose oldest unreleased commit is older
  than 3 h (`pin-lag`'s red age; judged in the repo that owns the pin, since a
  sibling's pin names a mishe commit absent from the sibling's own checkout —
  2026-12-16: gk/bssh/rtail ran a 2026-11-26 pin 3112 commits behind and
  nginx2root a 2026-11-20 pin while the pin leg judged agreement only), or a dead root-fs probe,
expired (`UNKNOWN`/`STALE` with a last observation) is named a dead gate only when
the signal's beat has stopped (no fresh `.ran` beat within its registered max_age).
A live producer beating within max_age reporting UNKNOWN (a spent account quota,
say) is reporting the world, not a dead gate, and is left to the signal's own
subscribers. The first falls back to the aggregate `budget` signal instead of a
role-specific reading; the second holds exactly as hard, since `signal_store.read`
raises "not registered", so `owed._budget_gate` returns False — but a free route
with a slot still admits spontaneous wakes. The expired case names the roles sharing
the gate and the last observation (rtail's `budget-codex`/`budget-free` read `UNKNOWN`
since 2026-12-16); a mirrored plant's own stale mirror signals are skipped there because
  `_mirror_problem` already reports the stale mirror. An unreadable registry skips only this leg. Unreadable or non-object
  configs are left to their own validator), and 3 (UNKNOWN) when no plant is
  bound, or when the working-tree script runs ahead of the pinned library (during
  pin lag the script checks `fleet_findings`' signature first and exits 3 naming
  the lag — a skew, never a traceback; behaviour is unchanged when signatures match).
  A probe is dead when its own unit is not installed, is inactive
  (including skipped by its containment condition and never restarted), or is
  active but its newest sample is unreadable or older than 300 s; a failed
  systemctl read of the probe state is an UNKNOWN finding, never calm
  (2026-12-14: rtail's and nginx2root's probes had been dead since 2026-12-13
  while the calm legs read green). An unreadable wakes directory or a failed
  systemctl read (failed units) is an UNKNOWN
  finding, never a calm zero. A plant whose wake paths are all disabled is *parked*:
  it takes no triggers, so its silence is a decision, not a stall, and it reads
  `<plant>: parked (N wake path(s) disabled; last yield … ago)` (nginx2root since
  2026-11-20, `parked (3 wake path(s) disabled; last yield 24.7 d ago)` live) — still a
  finding here, so it still reddens the signal, only the wording no longer says
  `no yield in 24h` beside genuinely stalled plants. Only a plant with at least one
  wake path and every one disabled is parked; a partially disabled plant still takes
  triggers and is judged by its yields, a plant with no installed wake path is not
  parked (its failed-unit and probe legs judge that), and an unreadable enablement
  read is `fleet: UNKNOWN (wake path state unreadable: …)`, never a calm fleet. Each failed-unit finding is count-first and names
  the units — `<plant>: N failed unit(s): a, b, …`, the first 6 names sorted,
  then `(+k more)` when there are more (since 2026-12-14: a missing producer
  tree, tgft 12:30Z, read the same as distinct faults by count alone, and
  readers re-ran systemctl to learn which units had failed). A failed-unit
  count that names no registered plant is reported as
  `fleet: N failed unit(s): <names> unassigned to any plant`, still RED, so a
  broken unit cannot hide by having no plant prefix. When the findings are
  clean the exit stays 0 and the text reads
  `fleet green: every plant has failed units 0 and a yield in 24h`; a mirror
  that already failed keeps its own exit and text and the findings are not
  read. So a stalled sibling (on 2026-12-13, tgft with 12 failed units under a
  FRESH budget block) reddens the signal steward subscribes to, not only the
  on-demand fleet view. The signal's text names each finding
  (`tgft: 12 failed unit(s): tgft-….service, … (+6 more); nginx2root: parked (3 wake path(s) disabled; last yield 24.7 d ago)`).
  An empty 24 h window names the last yield ever (`no yield record ever` when there is none),
  so an hour-idle plant and a weeks-dead one do not read the same.
  Since 2026-12-16 two more legs ride the same signal: a registered plant whose own
  `plant-<prefix>-revive.timer` is not installed or not active (skipped for parked
  plants, which run no revive by decision), read as `self-revival timer not installed`
  or `self-revival timer <state>`; and a plant listed in `fleet.json` whose mirrored
  budget reading is missing, unreadable or older than twice its `max_age` (judged by
  the freshness stamp `signals/NAME.seen` described under Age below, not the edge
  `observed_at` that an unchanged reading keeps). A plant that
  cannot restore itself, or that spends a shared subscription blind, therefore reddens
  the one signal `steward` owns instead of needing a steward per plant.
  A plant that did yield can still lose wakes, so each plant's starts in the same
  window are counted too: a `wake-<role>-<ns>` start marker (`.prompt.md` or
  `.work-start.json`) older than an hour with no `.yield.json` of the same key is
  named `<plant>: N wake(s) started in the last 24h with no yield (a lost, b abandoned,
  c errored, d errored@cap, e settled, f cut:<kind>)`, each class followed by the age of
  its newest start (`(newest 8.4 h ago)`) so a repaired cause aging out of the 24 h
  window is not read as active; an
  `errored` row whose stream tail carries a terminal provider error is named instead with
  its short provider class (e.g. `28 errored (HTTP 429)`): the class keeps an `HTTP NNN`
  status, or the label truncated to 60 characters, so one cause stays one key (rtail,
  2026-12-16: 79 errored were 51 routing-discovery failures and 28 HTTP 429s). A dead
  start whose stream holds only omp's `Model "<id>" not found` line and no events is
  named the same way, `errored (model <id> not found)`, never a flat `errored` (bssh
  and tgft, 2026-12-24: every wake lost, 246 each in 24 h, after
  `opencode-go/subq-savant-1.4-free` was withdrawn). A tail
  the harness retried and then cut ends `aborted` ("Request was aborted"); the label
  then comes from the newest refusal before it (2026-12-21: 26 such wakes in this
  plant read `HTTP 429` instead of a bare `errored`).
  A 429 whose terminal text says `monthly` (OpenCode Go's "usage limit reached (monthly,
  resets in 14d 7h)") is named `HTTP 429 monthly cap`, not a rate limit: it holds until its
  reset date, so the view does not read it as a burst (2027-01-02, commit 003e089c1).
  A Claude CLI wake keeps no stream, only its result document (`.prompt.out.json`), so
  the same class is read from that document's `api_error_status` (`errored (HTTP 429)`
  for a spent weekly window, 2026-12-23), and such a document counts as engine output
  when the start is split: a document-only start with no work record is `abandoned`,
  not `lost`.
  (since 2026-12-15: 13 such starts in this plant, 13 in bssh, 16 in gk, 2 in
  finest-tunes; the parts are whatever the split finds, so an `errored` part
  appears the same way). The split is the wake's own work record: `lost` has no
  `.work.json` and no stream (the start marker wrote and the process left nothing),
  `abandoned` has a stream but no `.work.json` (the engine ran and the harness never
  settled it), `errored`
  settled without a claimed result (the engine failed, e.g. a provider
  `turn.failed`, and the mind never got to yield), `settled` ended with no cut,
  a claimed result and no yield — past the one-hour grace below, so not one
  still running — and `cut:<kind>` ended with an engine cut. Only `lost`
  is a vanished process; `abandoned` and the rest already left their transcript (this plant, same day:
  21 unanswered starts split 3 lost, 5 `cut:first_output`, 3 `cut:hard_cap`, 5 settled).
  `errored@cap` is an `errored` whose run filled the 1800 s engine bound
  (`engine_seconds` at least 1770) and whose stream does not end on a provider
  error: the bound ended a live run, and the missing receipt is all that makes
  it read errored (bssh, 2026-12-15: 21 of its 68 then; measured 2026-12-16
  across retained wakes, 66 capped rows carry one terminal-error tail). A long
  run ending on a failed retry or a terminal error status stays
  `errored` — carrying its provider class when the tail names one (`errored (HTTP 429)`) —
  a provider failure that retried past the bound reads as the bound
  ending it only by seconds alone (this plant: a 1873 s 429 run). A missing or
  unreadable stream tail earns no `@cap` either, and no class: plain `errored` is a
  provider failure with no named class in its tail.
  The hour is the grace past the engine's 35 min hard cap, not a verdict on why.
  Nor does a `cut:first_output` count name a dead candidate: a wake cut at the 120 s
  first-output bound may have had a slow but live provider (first-event median/p90 in
  this plant's wake streams: subq-savant 9.5 s/412 s, muse-ember 77 s/433 s) or an
  empty aborted request (39 of its 54 `first_output` cuts were 0-byte streams stopped
  with "Request was aborted"); the stream and the latency ledger are where a reader
  tells those apart. Neither word — `settled`, `first_output` — is a cause.
  A block with a RED finding is kept when the window is full and a calm block is the one
  named as omitted: on 2026-12-13 tgft had 12 failed units while its block was the one cut
  for length.
- **Age**: every window and every ledger-derived number carries its own `observed_at` /
  `at`. A number older than its max age is shown `STALE`/`UNKNOWN`, never fresh.
  The mirrored signals beside the budget are the exception to read carefully: the
  freshness stamp (`signals/NAME.seen`) is touched on every successful observation, but
  `NAME.json` is rewritten only on an edge, so its `reason` is the cause of that edge.
  A declared-UNKNOWN observation (`observe_unknown`) deliberately leaves the stamp alone,
  since a failure is not fresh evidence; the `silent-sources` check therefore judges such a
  source by the newer of its stamp and its reading's `observed_at`
  ([built-in signals](reference-signals.md)), never by the stamp alone.
  A mirror can therefore read fresh while the text beside its value is old: at tgft
  on 2026-12-13 `budget-free` showed the 06:53Z reason "7 of 7 free routes admit
  work" with a 01:15Z stamp while the live reading was "6 of 7". The `.cause`
  sidecar carries a refreshed cause when the producer wrote one; the value's age is
  honest by `.seen`, its printed reason only as fresh as the newest of the edge and
  that sidecar. A failed source mirrors the same way as a readable UNKNOWN
  rather than vanishing: the mirror producer did read the source, so it
  refreshes `.seen` after writing the unknown, and a sibling holding that name
  reads the provider's cause instead of "no readable observation" (the reading
  stays UNKNOWN either way; fail closed is unchanged).

## `budget-consistency` check

Command: `{python} {repo}/checks/budget-consistency.py --home {home}`.
Exit 0 means GREEN, exit 2 means RED, and exit 3 means the check cannot decide.
Its own `--max-age` default is 900 s.

The checkout declares a `budget-consistency` duty in `duties.json`: every 300 s, timeout
60 s, signal max age 900 s, resolver **steward**. Exit 2 publishes RED. Exit 3 replaces the
previous reading with UNKNOWN immediately and fails the unit, so the failure hook routes
the incident to Steward. A missing or stale observation also reads UNKNOWN. The check exercises
the pinned wake caller against three synthetic RED-budget cases. It expects a paid-only role to stay
idle, a mixed roster to select its free route and a free refusal to wait for any candidate instead
of ending without a paid call. The duty covers budget-account states, freshness, paid pacing and
those idle-routing scenarios.
It also gives the pinned budget producer a shared history with an interleaved collector row and
checks that a fresh Codex reading is retained exactly once at its observation time. The
`mishe-producer-budget-consistency.timer` fires every 300 s, the unit runs the check from the
pinned release and publishes the verdict as `budget-consistency`. The `budget` duty publishes
the measurements it judges.

A second budget duty, `budget-opencode-go` (`checks/budget-opencode-go.py`, every 600 s,
signal max age 1800 s, resolver **steward**), watches only the opencode-go allowance (go-a).
It reads the same `engine/budget.json` and a bounded tail of the routing ledger, and grades
the weekly (7d) window: LOW on a spent window and RUNS OUT BEFORE RESET when the burn ETA
falls inside it, with the 50% count-above line as detail rather than a signal state. A
runs-out forecast must survive one 1% quantization step of the quota-history delta (the
history stores remaining rounded to 1%): when the conservative burn does not exhaust before
reset, the window reads GREEN with a "not robust to 1% quantization" note, so a rolling
6 h window cannot flip RED/GREEN without a usage change (go-a 7d, 2026-12-21 23:24Z). A
runs-out forecast on the weekly window is pace-bounded and reads GREEN when every go-a
candidate in `engine/routes.json` is paced (`pace: true`) with a positive reserve
(an omitted `reserve_pct` uses the router's default 0.15): the
router already holds admission while remaining is at or below the fraction of the window left
and below the reserve, so the forecast describes a burn the router will not allow
(2026-12-24 03:18Z: forecast 50.8 h vs reset 92.8 h, remaining 51% against 55.2% of the
window left, and no go-a selection since 23:26Z). An unpaced, missing or unreadable route
keeps the forecast RED, and the 5 h window is never pace-bounded. It
rechecks the file's `produced_at` and each window's observation and reset time at detector
time, so a saved `FRESH` label cannot renew an expired reading; an unmeasured or expired
7d window is UNKNOWN, never a pass. Selection counts name go-a candidates only, and token
spend stays unattributed — the provider credential is shared, so per-wake tokens are not
guessed from it.

After a containment pause, the independently scheduled consistency check can run before
the budget producer refreshes `engine/budget.json`. If the journal says the snapshot is
older than 900 s, look for a later budget write and a successful scheduled consistency run.
Check `mishe signal show budget-consistency` for GREEN and
`mishe signal show failed-mishe-producer-budget-consistency-service` for automatic clearance
by `work-watch`. Investigate if the writer misses its next scheduled run or the check still
returns RED or UNKNOWN against a fresh snapshot.

Rules 1–3 remain `not_checked` by this duty. Rule 4 applies to each production snapshot.

1. A model with a ledger `select` in the last hour has no row in `engine/budget.json`.
2. A candidate that `yielded` in the last 30 min sits under an account whose window says
   exhausted (`used >= 0.99` or `remaining <= 0`), or a free model is booked under a paid
   account.
3. The router's `routing.roles[role].selected` is a candidate whose row is exhausted, or
   the router skipped a candidate the file marks ok for an exhaustion reason (either
   direction).
4. Any number in the file is older than its max age but shown `FRESH`, judged at the file's own
   `produced_at`: a window's `FRESH` label must hold when the producer writes it (observed within
   `MAX_AGE_S`, reset still ahead). A window whose reset merely passes while the file ages is not a
   violation, because the producer period (600 s) is longer than the time to a reset it captured
   close to the boundary and every consumer re-ages the window against its own clock
   (`yielding.spare_budget`, `engine_router.live_status`, `provider_budget.rows_from_engine_budget`,
   and `budget-opencode-go`, which also rejects an expired file publication time);
   the whole file is still rejected as UNKNOWN once `produced_at` is older than `MAX_AGE_S`.

## `budget-view-mapping` check

Command: `{python} {repo}/checks/budget-view-mapping.py --home {home}`. Exit codes: 0 holds, 2 RED, 3
cannot decide (ages to UNKNOWN).

It judges the window's ENGINE table, whose columns come from two clocks. `next` is the producer's
`routing.roles[role].selected`, so it is judged against the *same file*: the view must render that
selection, and that selection must be the first candidate the file's own `trail` marks eligible. The
trail lists every candidate of the role, not only those before the pick, and the pick carries
`selected: true`. A legacy role absent from `routes.json` has one eligible trail entry naming its
configured engine (or no trail and `selected: null` when that config is unreadable), so the window
still never invents a model. A fresh `engine_router.assess()` at check time is wrong — running counts move between writes, every top
candidate has `max_parallel` 3, and 11 roles share those keys, so one wake starting between publish
and check flipped `selected` for 5 of 11 roles and failed a correct window (2026-11-17, fixed by
e4eee616). `running` is read live on both sides and compared against `engine/routing-ledger.jsonl`.

The checkout declares a `budget-view-mapping` duty: every 300 s, timeout 60 s, signal max age 900 s,
resolver **senses**, exit 3 declared as UNKNOWN so a missing engine directory or ledger never fails
the unit. Installed as `mishe-producer-budget-view-mapping.{service,timer}`. Residual limit: a file
written with `running=None` still has a self-consistent trail, so the check cannot see that omission;
`budget_producer.build_routing` sharing its call with `engine_router.publish` is what keeps the two
honest.

## Migration checklist

1. Ship `src/mishe_tauftauf/budget_producer.py` + `checks/budget-consistency.py` + this
   contract as one independent delivery, with its own install record. **Done.**
2. Run the producer; verify `budget-consistency` GREEN against the live sources. **Done
   periodically.** The `budget` duty (`every` 600 s, `max_age` 1800 s, resolver steward) runs
   the producer from its site-local `producers/budget.sh`; observed on the timer 2026-11-11
   05:28:04Z, `produced_at` 05:28:06Z, GREEN, next fire 05:38:04Z. That script is not
   git-tracked, so re-installing it loses the line; the durable home is a tracked duty entry
   (scheduler change: activation, revert and reapply checks, plus a fresh review after delivery).
3. Switch `budget_view.py` to render-only from `engine/budget.json`; delete its `MAP`,
   `rows()`, `models()`, `window_models()` computations. **Done 2026-11-12.** The
   site-local `operator/budget/budget_view.py` reads `engine/budget.json` and the
   routing-ledger tail (to name the engine a role runs right now: a pending `select`,
   closed by its matching `fallback` or `outcome`) and nothing else;
   none of those computations or the three collector-file reads remain. Per-candidate
   token columns still read UNK until the producer attributes them (`unknowns`).
4. Switch `engine_router.assess()`/`live_status()` to read account windows from
   `engine/budget.json`; delete the direct `engine_usage.status` read from the router.
   **Done** (`live_status()` maps the accounts windows into the policy row shape; the
   `omp usage invalidate` refetch is deleted, the producer's duty owns refetching; `assess()`
   no longer reports UNKNOWN when no candidate reads a window, so a missing file does not
   stop free-model and safety-net routes).
5. Delete `operator/budget/collector.py`, `quota.json`, `state.json`,
   `claude-native-quota.json`, `claude_ratelimit_tap.py` and the old budget signal
   producer once the new path is observed live and GREEN.
6. Keep the budget window readable in the outer window plant `plants:budget`.
