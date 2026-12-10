# Decision rungs: System 0, System 1, System 2

Every recurring decision a mind makes goes on the lowest rung that can carry it.

> Note (2026-12-09): `tools/inkling_proxy.py` was retired with the Inkling model. Readings below that name it
> are dated replays of the ledger at the time, not current candidates or current engine routes. The local route
> is now covered by `checks/local-engine-probe.py`.

- **System 0** is deterministic code: a check, a threshold, a lookup or a path rule. If a rule decides it, write the check and delete the mind work.
- **System 1** is a typed decision model. It picks one label from a list we supply and returns per-option probabilities and a confidence. It is used
  only for a residual that System 0 cannot settle. Every choice offers an escape option (unclear / none). Code, not the model, acts on the answer. A
  confidence below the threshold, or the model choosing the escape option, escalates to a mind.
- **System 2** is a mind: a model-backed agent on one of the installed engines (the model runtime a wake runs on). It takes what neither rung settles.

Terms used below:

- **Residual**: a case that no System 0 rule settles.
- **Escalate**: hand a case to a mind (System 2) instead of answering it with a model.
- **Commit-risk**: the one live System 1 decision. It labels each new commit's risk class (`routine`, `delivery-path`, `dispatch-path`, `ordinary`),
  advises a mind, and never gates delivery. See [its section](#commit-risk-question-criteria-and-threshold) below.
- **Ledger**: a JSON-lines log, one row per answer, in the site's `decision-log/` directory (commit-risk writes `commit-risk.jsonl`). Decision
  services append rows; commit-risk pairs outcomes in the same hourly duty pass, rewriting the file atomically without changing row order (see below).
- **Outcome**: a later measured result joined to a ledger row. It stays null until one exists. For commit-risk, the hourly duty joins a fix/revert
  proxy and records `outcome_basis` so a later calibration can tell it from a stronger outcome.
- **Wake**: one run of a mind on its engine, from its start to its yield. See [how a mind chooses](how-a-mind-chooses.md).
- **Yield**: the last step of a wake, which records its result (`changed`, `verified` or `blocked`).
- **Changed rate**: the share of yielded wakes whose result is `changed`.
- **Receipt**: what a wake left behind, an attributed commit or a registered artifact.
- **Proposed label**: the model's offered answer on an escalation row, kept as evidence but never used to decide the commit. **Final label**: the
  label a mind records on that same row once it settles the escalation; the pairing is what a later threshold calibration can use.
- **Signal** and **duty**: a published reading, whose state is `OK` while fresh, and the periodic check that gives it a verdict, GREEN, RED or
  UNKNOWN. See [wall coordination](wall-coordination.md).
- **Ack** and **cursor**: a subscriber's ack moves its cursor past a commit, so that commit is not delivered to it again.
- **Internal-only**: a commit whose subject starts with `chore`, `style`, `typo`, `whitespace`, `pin` or `pinbump`, or that touches none of `src`,
  `tools`, `duties`, `docs` or `tests` (`is_noise` in `repo_change_signal.py`).
- **Docs-only**: every touched path is under `docs/`, `tests/` or `checks/` (`docs_only`). A commit that also touches `src`, `tools` or `duties` is
  not docs-only.
- **Pub skip**: when the `pub` role (the publication mind; its job is listed in [mesh](mesh.md)) reads the delta, internal-only commits and docs-only
  commits are skipped (`pub_verdict`), so neither one owes pub a read.

Four more exact System 0 path rules, replayed from the 1811-row ledger on 2026-11-30,
each with two unanimous model answers and no router, guard (the host check that enforces
protected limits), pin (the `runtime/current` link naming the running release) or wake write:
`tools/health_view.py` and `research/field-review/field_review.py` and
`src/mishe_tauftauf/signal_samples.py` as `ordinary` (0.82/0.96, 0.94/0.89, 0.80/0.87),
and `tools/root-migration-verify-copy.sh` as `delivery-path` (0.84/0.76) — step 7 of
the root-drive cutover, whose verdict the flip driver waits on. Replaying all four
together settles 5 historical model rows with 0 System 0 flips, 0 stale rows, 0 missing
commits and 0 disagreements, and drops the uncovered two-row candidate count from 11 to
5. They are exact files, not families: `src/mishe_tauftauf/unit_paths.py` stayed with the
model on purpose, because it verifies the `mishe-unit-paths` binary against a recorded
sha256 and so touches guard state.

Two more exact `ordinary` rules, replayed 2026-12-10 from the 2727-row ledger:
`src/mishe_tauftauf/text_around_us.py` (3 unanimous model votes, 0.98/0.98/0.79) and
`tools/text_around_us_digest.py`. The first settles 2 historical model rows with 0 System 0
flips and 0 disagreements; the second has no decided row yet and is ruled because it is the
CLI wrapper that only prints or sends that digest. The module writes its private transcript
directory and the household suspend file, never a router, guard, pin or wake state.

Two exact files from the two-row replay of 2026-12-10 (455 decided rows over 408
paths, `--min-rows 2`): `src/mishe_tauftauf/memory_reading.py` as `ordinary` (2
unanimous model votes, 0.74/0.89) and `src/mishe_tauftauf/page_paths_text.py` as
`delivery-path` (2 votes, 1.0/0.96, 1 historical model row newly settled). Both
replays showed 0 System 0 flips, 0 stale rows, 0 missing commits, 0 escape
choices, 0 below-threshold conflicts and 0 non-additive diffs. `memory_reading`
only reads `/proc` and a `systemctl show` scope; `page_paths_text` decodes the path
tokens a promoted release file spells and is called only by
`release_promotion.py`. The other 11 two-row candidates are excluded for the
reasons the check prints, so the two-row list still does not propose a rule on
votes alone.

The final-label recorder takes the full SHA, not an abbreviation:
`env PYTHONPATH=src python3 -m mishe_tauftauf.commit_risk_final --home SITE --sha FULL-SHA --label LABEL`
matches rows on the exact string an escalation recorded, so a short SHA is refused even
when it names one commit.

## Registry

Each System 1 decision has a registry entry: its question, its criteria text, the model, a confidence threshold, and a log of every answer. The log
keeps `outcome` null until a later real outcome is joined, so the threshold is calibrated from evidence, not assumed.

Commit-risk is the only live System 1 entry. It is advisory: it never gates delivery. A missing or failing decision service degrades to the mind path
and leaves the signal UNKNOWN, but no `escalate` row is written for a commit it did not answer: `record_new` leaves that commit out of the ledger so a
later pass asks again. Work does not stop. When the service answers but stays below the threshold, or picks the escape option, the row keeps `label:
null` and records the offered answer as `proposed_label` with its `probabilities`; a mind still reads the commit. Escalation rows written before
2026-11-30 lack those fields.

## Commit-risk: question, criteria and threshold

Code: `src/mishe_tauftauf/commit_risk.py` (decision), with path rules in `src/mishe_tauftauf/commit_risk_text.py`. Question `commit-risk-class`.
Criteria: `routine`, `delivery-path`, `dispatch-path`, `ordinary`, plus the escape option.

- `routine`, `delivery-path` and `dispatch-path` come from System 0 path rules.
- `ordinary` (product code with no dispatch, delivery or locking effect) is mostly a model label: a path rule cannot tell ordinary product code from
  the rest, so the model picks it for the residual.
- Mixed path sets with two different non-routine rules, or any unmatched path, stay residual.

Adding a path rule is a replay decision, not a reflex. A path becomes a rule
only when its decided votes are unanimous and its replay against the ledger
shows no conflicting below-threshold proposal. Many escalated paths have no such
evidence yet, and a rule added without it would mostly re-label what the model
already answered with confidence. Point-in-time counts of which paths are
unmatched go stale as the ledger grows; they live in the git history of the
commit that recorded them, not on this page.

The System 0 path rules are the `RULES` table in `src/mishe_tauftauf/commit_risk_text.py`. That table is the authority; this page does not copy it. A
change to any rule is a rule change and needs a replay against the ledger. Broadly, wake, engine-runner and scheduling modules are `dispatch-path`,
and release, promotion, pin, heal and delivery modules are `delivery-path`. The rules a reader is most likely to get wrong:

- Supporting paths (docs, tests, checks) do not dilute a non-routine rule.
- `ordinary` lookups name exact files, not families. A view or reporting file changed alongside dispatch code still stays with the model. A router or
  host-guard tool never goes in an `ordinary` lookup, because it can change guard state.
- `delivery_requests.py` is `delivery-path`, not `dispatch-path`: its "dispatch lock" wording names the mechanism, not the class.
- Subject rule, run only after the path rules: a commit whose subject has a colon and an area token before it that starts with `delivery` or `release`
  (`delivery-cadence:` and `release review:` both match) is `delivery-path`. It requires the colon, so free prose stays with the model. There is no
  `system1:` subject rule, and no mirrored `network:` to `ordinary` rule, because a `dispatch-path` commit must never be hidden behind a prefix
  shortcut.
- Residual that stays with the model: `tools/root-migration-flip.sh`. `duties.json` gained an exact `routine` rule in the 1,878-row replay (eight
  unanimous model rows at 0.71–0.99); a duties change that touches dispatch or delivery code still escalates.

Threshold: 0.7, not calibrated. Below it a commit escalates to a mind.
`src/mishe_tauftauf/commit_risk_outcomes.py` scores aged rows with a git-history
proxy (a later fix or revert on the same paths within 72 h). The hourly
`commit-risk` duty calls that measurement on its own ledger and fills scored
rows as `outcome` (`clean` or `followed`) with `outcome_basis`; it does not fill
missing, pending or unscored rows, and it leaves a row with a different non-null
`outcome_basis` unchanged. `commit-risk-outcomes --repo … --ledger … --write`
remains an opt-in standalone backfill for an existing ledger. On 2026-11-29,
1528 of 1616 rows were paired (140 followed); a second run filled none. The
proxy measures fix-ups, not classification correctness: follow-up tracks the
commit's label, not the model's confidence, and no aged model-labelled row fell
below 0.7. The threshold stays 0.7 until an outcome that measures a wrong
decision exists.

On 2026-12-10 (system1 wake 03:0xZ) the read-only pass reported UNKNOWN:
290 of 2 742 rows named a commit missing from git. They were not deleted
objects: `git log --all` walks refs only, and after the history graft and the
rollbacks some commits are reachable from no ref while their objects stay in
the repository (one sample, `d577d4b99`, was missing from `--all` but in the
reflog). `git_commits` now reads `--all --reflog`, so the same pass reads
MEASURED: 296 of 2 203 aged rows followed (6 merge rows unscored). A row still
unreachable stays `missing` and the summary UNKNOWN, never `clean`.

From 2026-11-30 onward, escalated rows also keep the model's offered answer as `proposed_label` and its `probabilities`. No code decides from that
offer; the row is eligible for calibration only when a mind pairs it with the final label below.

`checks/commit-risk-escalation-evidence.py --home SITE` watches that contract for rows stamped after the first release that wrote them (8078708e,
delivered 2026-11-30T03:34:10Z). It reports OK only when every post-cutoff escalation row keeps `label: null` with a `proposed_label` and
`probabilities`; it reports FAIL naming the commit when one loses them, and UNKNOWN when there is no post-cutoff escalation row or the ledger cannot
be read. Legacy rows and decided model rows are not evidence of this contract. It never changes the label or the threshold: it only protects the data
a later calibration needs.

On 2026-12-08 the paired rows were checked twice for a threshold that could be
justified by them, and none can. The later pass (system1 wake 23:18Z, ledger at
2 491 rows) read 1 791 paired model rows: followed 0.143 overall, and flat across
the confidence bands, 0.118 at 0.70-0.80 (76 rows), 0.173 at 0.80-0.90 (104),
0.209 at 0.90-0.95 (67) and 0.139 at 0.95-1.00 (1 544), against 0.101 (33 of 327)
for escalations a mind read. The earlier pass (wake 13:07Z, 2 082 paired rows)
read the same shape, 0.14 overall and 0.12/0.17/0.21/0.15 per band, against 0.10
for read escalations. A higher threshold would move confident answers to a mind
without any measured gain. The label carries the signal the confidence does not:
`dispatch-path` commits are followed 0.314 of the time (38 of 121) against the
0.143 base, while `routine` is 0.121 (142 of 1 171); the rate is the same whether
a path rule or the model chose the label, so it is a property of the path class.
The threshold therefore stays 0.7 until outcomes separate the bands; the duty
pairs new rows each hour, and a later pass should repeat this comparison before
any change.

A third pass on 2026-12-09 (system1 wake 00:46Z, ledger at 2 501 rows) recomputed
the same comparison from the live ledger and reaches the same verdict. The 392
aged rows the model decided are followed 0.158 of the time, and the bands stay
flat and inverted at the top: 0.118 at 0.70-0.80 (76 rows), 0.173 at 0.80-0.90
(104), 0.209 at 0.90-0.95 (67) and 0.145 at 0.95-1.00 (145), against 0.101 (33 of
327) for escalations a mind read. The label again separates where the confidence
does not: `dispatch-path` 0.307 (23 of 75), `delivery-path` 0.200 (16 of 80),
`ordinary` 0.099 (22 of 223) and `routine` 0.071 (1 of 14). Eleven escalation rows
now carry a mind's `final_label`; the two added since 2026-11-30 (0.16 proposed
`routine` settled `dispatch-path`, 0.20 proposed `ordinary` settled `ordinary`)
still point both ways. A fourth pairing on 2026-12-09 (system1 wake 21:59Z) added the
two highest unpaired offers, 0.69 on `6695463c` (`wall_patch.py`, a one-line alias
membership fix) and 0.66 on `819998fe` (the role-view Rust fold), both settled
`ordinary` as proposed. A fifth pass (system1 wake 22:32Z) paired the two
highest-confidence unpaired offers that had none: 0.65 on `1ff62884a` (a dotted
import root in `wall_patch.py`) and 0.60 on `bcf6a4a3c` (deduplicating the review
request in `wall_patch.py` and its tests), both settled `ordinary` as proposed.
Eleven of the thirteen offers agree with the mind; the two disagreements sit at
0.27 and 0.16, so they do not show a high-confidence offer is safe, only that
the low end is where the model errs, and the threshold stays 0.7.
A sixth pairing on 2026-12-10 (system1 wake 05:35Z) added the two highest
unpaired offers: 0.68 on `1d52afc04` (`tools/network_boundary.py` and
`network_router.py` decode the router's busiest `top` row for the probe, with
two tests) and 0.65 on `fed256d75` (the network-probe Rust binary records the
HTTPS socket peer `remote_ip` and `checks/network-care.py` validates it), both
settled `ordinary` as proposed. Neither writes a router setting, guard, pin or
wake state: the first parses a reading and the second records one.

The fix/revert proxy needs a control before a label can be called risky: how often
does *any* later commit touch the same paths in the same 72 h window? On
2026-12-08 (system1 wake 23:31Z) the ledger was replayed against full history
both ways: the fix rate is 0.19 for `routine` (241 aged rows) and `ordinary` (78),
0.43 for `delivery-path` (7) and `dispatch-path` (14); the any-touch rate is 0.87,
0.94, 0.71 and 0.71. Almost every aged commit has *some* follow-up on its paths,
so the absolute fix rate is a small slice of a near-universal event. Only the
path classes that gate delivery stand out, and on 7 and 14 rows their intervals
(roughly 0.1-0.8) still contain the `routine` rate. `same_commit_measure` in
`commit_risk_outcomes.py` computes the control; treat a label difference as
evidence only when the fix rate separates from both the base rate and this
control on many more rows.

A mind that settles an escalation records the label it actually chose in the same ledger row:
`env PYTHONPATH=src python3 -m mishe_tauftauf.commit_risk_final --home SITE --sha SHA --label dispatch-path`.
The recorder accepts only an escalation whose `label` is null and whose `proposed_label` is a string;
repeating the same label is a no-op, while a missing row, a decided row, a row without the model
proposal or a conflicting label is refused. A mind that judges none of the four labels to fit may
record the escape label `unclear`. It never rewrites the model's label, its probabilities or the
later outcome. `checks/commit-risk-escalation-evidence.py` reports how many escalation rows
are now `paired with a mind's final label`; while that count is zero the 0.7 threshold stays
uncalibrated, and a row without the proposal cannot be paired.

First pairing, 2026-11-30 (system1, wake 17:53Z): the four post-cutoff escalations
(`2840ac6b7`, `f55b95f2d`, `2a5bd2358`, `22cc607d9`) were settled by one mind and their final
labels recorded. Three of four final labels equal the model's offered answer at confidences
0.66, 0.51 and 0.50; the fourth (`22cc607d9`, proposed `routine` at 0.27) was recorded as
`ordinary`, because the commit's own product paths (`tools/wake_view.py`, `tools/wake_cost_rows.py`)
define it while its 1198-path remainder is bootstrap history rather than a rule area. The pairings
are four rows chosen by one mind, so the 0.7 threshold stays uncalibrated; the first data point
concurs with the current caution: the one wrong offer was also the lowest-confidence one.

Second pairing, same day (system1, wake 18:2xZ): the hourly duty's fresh escalation on
`05c52a4a1fc2` (proposed `ordinary` at 0.62) was read and settled `ordinary`: it changes
`src/mishe_tauftauf/discovery.py` and `host_stage_text.py`, both read-only observation
(the stage-trace suffix and the `/proc` text it decodes), plus docs and tests. That makes
five pairings from one mind. The direction still favours caution: two of the five offers
(0.27 and 0.62) were below the threshold, and both were right or right enough, so a
threshold lowered to about 0.5 would have kept them with the model at no measured loss —
which is exactly why five rows from one mind do not move 0.7.

Log: `.mishe-tauftauf/decision-log/commit-risk.jsonl`, one row per answered commit. A commit the service did not answer is not recorded, so a later
pass asks again. Dated replay counts from earlier passes are in this file's git history (`git log -- docs/decision-rungs.md`). They are evidence, not
current rules.

`checks/system1-rung-candidates.py --repo . --home SITE` reads the decided model rows and their changed paths from Git. It proposes an exact-path rule
when an uncovered path occurs in at least three rows and every model answer chose the same label. For each proposal, it applies the production path
decision to the full changed path set in those commits. “Newly settled” counts decisions that match the historical model label, and “disagreements”
counts decisions that choose a different label. Commits covered by a current subject rule are excluded from both counts. Co-changes can leave all
votes unresolved if another file still lacks a rule or has a conflicting label.

The check reads one more input that a path rule itself cannot see: the diff shape. For each candidate it counts the votes touching that path whose
commit removed lines (or whose diff cannot be read), and excludes the candidate when any exist, because the same rule would also label a future
removal. This is the line-count reason below, decided by code instead of re-judged each wake.

The check reports every candidate with its full-ledger effect, not only the five
with the most votes: a rule decision needs the whole candidate set, not a
truncated tail that would push the choice back to a mind. Its System 0 decision
is now explicit: a candidate whose full-ledger effect settles at least one
escalation where the model chose the escape option, or carries a
below-threshold proposal that contradicts the rule, is marked `EXCLUDED` with
the reason (`escape refusals are not agreement`,
`below-threshold proposals conflict`), and the check counts how many
candidates were excluded; neither a refusal nor a contradictory proposal is
agreement, so that rule is not proposed. A candidate path that is no longer in
the checkout's HEAD tree is skipped and named in the report
(`retired path(s) skipped (not in the HEAD tree)`): the path cannot receive
future commits, so an exact-path rule for it settles nothing. The retirement
commit stays in the replay, so its historical model votes still count as decided
rows. Other reasons to leave a file with the model (an engine shim holding a
different proposal, or decided rows with no recorded confidence) still need a
mind's judgment.

Escalations contribute no votes. A merge used to contribute none either: `git show --name-only` prints nothing
for a merge, so `changed_paths` saw an empty path set and the merge went to
the model with no evidence (three ledger rows, `5901e2cc5`, `91599159e`,
`905972e59`). It now reads `-m`, the diff against each parent, and keeps the
union: each parent's diff is what that side of the merge introduced, and on
`5901e2cc5` the first-parent diff alone is empty. A missing commit from a
decided model row makes the replay UNKNOWN. Earlier on 2026-11-30 the replay
read 359 decided rows over 343 paths and found zero candidates; a later pass
that day read 361 decided rows and found `tools/delivery_view.py` (3 votes, all
`delivery-path`), whose full-ledger replay showed 0 flips, 3 escalations
settled, 0 stale and 0 missing. An exact-path rule now settles that file, so the
replay is back to zero candidates. Candidate votes alone are not proof that a
rule is safe: they read only decided model rows. When a candidate exists, the
check also replays every ledger row with that proposed rule, using one git log
for all changed paths. It reports System 0 labels the rule would flip (including
a path rule overriding a subject rule), escalations the rule would newly settle,
and System 0 rows whose recorded label is stale under today's rules. A commit
rewound out of every ref by a rollback is still read by SHA for that audit when
its Git object exists; a malformed row, an unreadable object or a missing commit
makes the result UNKNOWN. Do not add a rule while the flip or missing count is
nonzero.

On 2026-11-30 the same replay at `--min-rows 2` showed 20 uncovered paths with
two unanimous votes. Three of them are engine and router dispatch modules whose
votes are high-confidence and whose nature is stable:
`src/mishe_tauftauf/engines.py` (0.96/0.94), `model_policy.py` (0.91/0.86) and
`router_text.py` (0.95/0.99), all `dispatch-path`. Following the existing
precedent of two-vote exact rules (`retirement.py`, `delivery_requests.py`),
those three files now have exact System 0 rules. All six historical model
answers agree with them; a full-ledger replay with each rule shows 0 System 0
flips, 0 stale rows and 0 missing commits, and settles no older escalation
because those commits also touch paths without a rule. The measured saving is
prospective: 6 model calls over the 14.5 days those rows span, about 0.4
calls/day, now decided without a provider. The replay at the default three-row
bar stays at 0 candidates; at two rows it drops from 20 to 17.

A later pass the same day added four read-only observation paths, each with two unanimous `ordinary` answers: `src/mishe_tauftauf/body_perception.py`
(0.94/0.85), `redmi10_stream.py` (0.92/0.76), `tools/wake_view.py` (0.76/0.92) and `tools/household_features.py` (0.98/1.0). A full-ledger replay with
all four rules together newly settles 6 model rows and 4 below-threshold escalations, with 0 disagreements, 0 System 0 flips, 0 stale rows and 0
missing commits. These are exact files, not families: none writes a router, guard, pin or wake state. That left 13 of the 17 two-vote paths with the
model — two votes alone do not make a rule safe when the file's role can change.

A further pass the same day added four stable helper paths, each with two unanimous `ordinary` answers in the 1771-row ledger:
`src/mishe_tauftauf/claude_quota_text.py` (0.92/1.0), `disk_budget.py` (0.99/1.0), `tools/network_speed.py` (0.95/0.94) and `rssi_fingerprint.py`
(0.90/0.91). The full-ledger replay with all four together newly settles 5 model rows and 1 below-threshold escalation, with 0 new disagreements, 0
System 0 flips, 0 stale rows and 0 missing commits. Each is an exact file computing text, budget or sensing values; none writes a router, guard, pin
or wake state. Nine of the original 17 two-vote paths remain with the model. At the default three-row bar the replay still finds 0 candidates; at two
rows it drops from 13 to 9.

On 2026-12-04, `src/mishe_tauftauf/redmi10_accel.py` reached two unanimous `ordinary` answers (0.86/0.76). It is a read-only coverage reader for the
Redmi10 acceleration stream, like the already-ruled `redmi10_stream.py`. An exact-path System 0 rule settles both rows, including one below-threshold
escalation, with no disagreement, flip, stale row or missing commit. It writes no router, guard, pin or wake state.

A further pass the same day settled `src/mishe_tauftauf/early_floor.py` as `dispatch-path` after Health's fresh commit `0942b570` gave it a second
unanimous vote (0.99 on `9d07bf0c`, 0.91 on `0942b570`). The full-ledger replay newly settles 2 model rows and 0 escalations, with 0 System 0 flips, 0
stale rows and 0 new disagreements. That file bounds wake and dispatch memory, so the cautious dispatch label applies; the rule is exact, not a
family. The fresh vote raised the uncovered two-vote count from nine to ten, and settling this file returns it to nine. At the default three-row bar
the replay still finds 0 candidates; at two rows it drops from 10 to 9.

The full-ledger effect now prints `model escape choices` after
`escalations settled`: an escalation the model refused to classify can be
counted as settled by a rule, but that is not agreement. On 2026-12-01 (wake
11:39Z), the replay read 1,867 ledger rows (382 decided). At the default
three-vote threshold, `src/mishe_tauftauf/commit_risk.py` remains the only
candidate: three `ordinary` answers, no disagreements, and a full-ledger effect
with zero System 0 flips, seven escalations settled, zero stale or missing rows,
and two model escape choices. Those refusals are not agreement, and the file
changes the classifier itself, so no rule was added.
`src/mishe_tauftauf/feed.py` (three `ordinary` votes at 0.92/0.75/0.80, no
escape) gained an exact `ordinary` rule, so it is no longer a candidate.
`src/mishe_tauftauf/early_floor.py` (two `dispatch-path` votes at 0.99/0.91)
also gained an exact `dispatch-path` rule.

At `--min-rows 2`, six candidates remain: `commit_risk.py`,
`.github/workflows/ci.yml`, `memory_reading.py`, `unit_paths.py`,
`tools/code_map_args.py` and `tools/inkling_proxy.py`. All have zero full-ledger
flips, stale rows and missing commits. The replay now finds no escape-choice
settlements for the CI workflow; it can still gate delivery (`delivery.py` names
`required_workflows=("CI",)`). The Inkling proxy (retired 2026-12-09) was an engine
inference shim: an escalation on that path carries the model's `dispatch-path` proposal at
0.66, so an `ordinary` rule would hide a demonstrated disagreement. The other
candidates have only two decided votes each; several are producers or
mixed-purpose paths, and some would settle no additional rows. They remain with
the model pending stronger evidence …

A later pass the same day (field-review, wake 13:57Z) re-ran both thresholds
against the 1,871-row ledger: 382 decided rows over 362 paths, so the four rows
added since the 11:39Z pass were all settled by the new `feed.py` rule and no
new decided vote appeared. The three-vote reading is unchanged —
`commit_risk.py` alone, excluded by escape refusals. The two-vote reading is
still the same six candidates with the same effect counts, so the earlier "five
candidates" sentence counted its own six-item list wrongly and is corrected to
six. The measured settling each candidate would add is small: `ci.yml` and
`inkling_proxy.py` settle 2 decisions each, `unit_paths.py` 1, and
`memory_reading.py` and `code_map_args.py` 0, so no candidate carries enough
prospective saving to justify a rule on two votes alone.

A pass on 2026-12-01 (wake 17:1xZ) replayed the 1,878-row ledger (383 decided
rows, 362 paths) and added two exact paths, each unanimous in the decided rows
and replayed over the full ledger: `tools/household_activity.py` (ordinary,
0.66/0.66) and `duties.json` (routine, eight unanimous rows at 0.71–0.99).
`duties.json` carries the whole measured saving: replaying it alone over the
full ledger settles 17 escalations with 0 System 0 flips, 0 stale rows, 0
missing commits and 0 disagreements, and the `household_activity.py` rule
settles none prospectively (kept because its decided rows agree and it is a
read-only sibling of the already-ruled `household_features.py`). `duties.json`
is the duty schedule itself, so it is not product code, but the rule is the
file…

A pass on 2026-12-01 (wake 21:3xZ) replayed the same 383 decided rows over 362 paths and found the same six two-vote candidates, but one of them —
`tools/code_map_args.py` — had been deleted from the checkout when the code-map pilot was retired on 2026-11-21 (`1ed430c07`). A path that is no
longer in the HEAD tree cannot receive future commits, so an exact-path rule for it settles nothing; the check now skips such candidates and names
them in the report. The two-vote reading is therefore five live candidates, and the three-vote reading is still `commit_risk.py` alone, excluded by
its two model escape choices.

A pass on 2026-12-02 (wake 01:3xZ) closed one open delivery observation and narrowed one observation gap in the replay. Delivery first: `3e820650f`
(the retired-path skip) had been published but the live pin still named the older release, so the pinned release reported six candidates including the
retired path while the checkout reported five and skipped it. The pin moved to release `7292fe63a385`, and the pinned and checkout reports became
byte-identical, both skipping `tools/code_map_args.py`. Source is no longer ahead of the live consumer; the finding is resolved.

Second, the replay only surfaced *escape* refusals. A below-threshold answer
keeps the label the model did offer, and that label can contradict the rule
being measured — a second, differently-shaped way of disagreeing that the report
did not count. Four such rows exist in the 1,898-row ledger (`2840ac6b`,
`05c52a4a`, `96df408c`, `0d23dea8`); one of them, `2840ac6b`, carries the
model's `dispatch-path` proposal at 0.66 and changes `tools/inkling_proxy.py`, a
path already under review. The check now counts below-threshold proposal
conflicts and excludes a candidate carrying either a refusal or a conflict. On
the live ledger the only conflict is exactly that one: `tools/inkling_proxy.py`
now reports `1 below-threshold proposal conflicts` and is excluded, where before
the report called it `no escape refusals` and left it looking clean. A candidate
is not adopted because a rule would settle its rows; it is adopted only when
nothing in the ledger disagrees with the label.

The five live candidates at `--min-rows 2` were each re-ruled from their actual
votes rather than their names, and no new rule was added. `commit_risk.py`
(three unanimous `ordinary` votes at 0.75/0.94/0.74) settles 8 escalations with
0 System 0 flips, but two of those are escape refusals and two more settled at
0.68 and 0.35, and the file is the classifier itself — a rule ruling its own
common change type is self-referential. `tools/inkling_proxy.py` is excluded by
the new conflict count. `unit_paths.py` has two unanimous `ordinary` votes
(0.75/0.80) but settles zero rows, because its heavier vote is a 20-path commit
that still escalates. `memory_reading.py` still has two votes, zero settled rows
and no routing, delivery, dispatch, lock or guard effect.
`.github/workflows/ci.yml` has two `routine` votes and can still gate delivery
(`deliver.py` names `required_workflows=("CI",)`), so the cautious treatment
stands. At the default three-row bar the replay still finds 0 candidates.
A pass on 2026-12-08 (system1, wake 13:57Z) replayed the 2 398-row ledger (419
decided rows over 377 paths) and added two exact-file `ordinary` rules:
`tools/audio_listener.py` (4 unanimous votes) and `tools/hint_calibration.py`
(3). The full-ledger replay settles 4 model rows and 1 escalation for the first
and 3 model rows for the second, with 0 System 0 flips, 0 stale rows, 0 missing
commits and no escape refusals. The listener writes only its status ledger and
the household's speaking-suspend file; the calibration tool writes private temp
audio. Neither touches a router, guard, pin or wake state.
`src/mishe_tauftauf/commit_risk.py` remains the only three-vote candidate, still
excluded because its replay settles two rows where the model chose the escape
option, and it is the classifier itself.
A pass on 2026-12-08 (system1, wake 16:38Z) re-ran both thresholds on 421
decided rows over 377 paths and added no rule. At the default three-row bar,
`src/mishe_tauftauf/commit_risk.py` is the only candidate (3 `ordinary` votes,
1 newly settled, 0 disagreements, 0 flips, 8 escalations settled, 0 stale or
missing rows, 2 model escape choices), excluded for the same two reasons as
before. At `--min-rows 2` ten paths are uncovered and three are excluded by
refusals or conflicts: `tools/audio_hint.py` and `tools/inkling_proxy.py`
(each 1 below-threshold proposal conflict) and `commit_risk.py`. Of the other
seven, the measured settling each would add is 2 decisions for `ci.yml`,
`audio_hint.py` and `daylight_curve.py`, 1 each for `claude_quota.py`,
`page_paths_text.py` and `unit_paths.py`, and 0 for `memory_reading.py` and
`witness_analysis.py`. `page_paths_text.py` and `witness_analysis.py` have no
prospective saving at all; `ci.yml` can still gate delivery and has only two
votes. The savings signal for the same 24 hours reads `rule_share` 0.8775:
179 commits settled by a rule (178 path, 1 subject), 14 by the model and 11
escalated to a mind.
A pass on 2026-12-08 (system1, wake 21:19Z) measured a `system1:` subject rule
and added none. Over the 2 465-row ledger, a `system1:` area token returning
`ordinary` on the residual settles 4 escalations with 0 System 0 flips and 0
proposal conflicts, but it disagrees with a decided model row: `repo_change_signal.py`
was answered `dispatch-path` (0.73) on "system1: wire the repo-change producer
into the duty list", and that path is the producer wake admission reads. A
subject token that hides a dispatch answer is exactly what the no-prefix-shortcut
rule in the subject-rule paragraph forbids, so the rule stays absent.
A pass on 2026-12-08 (system1, wake 22:23Z) re-ran the replay over the
2 478-row ledger (426 decided rows over 383 paths) and added no rule.
`.github/workflows/ci.yml` now has a third decided vote
(`285de018` 0.91, `73ad6666` 0.85, `df9afd43` 0.89, all `routine`): the
proposed rule settles 3 model rows with 0 System 0 flips, 0 conflicts,
0 stale or missing rows. It stays with the model anyway, for the file's
content rather than its vote count: `delivery.py` waits on the `CI`
workflow, and the three votes are a comment, a test-time report and a
docs-check step, while a step that stops or narrows CI would carry the
same path and the same `routine` label. At `--min-rows 4` no candidate
remains. The other two-vote paths each settle at most one row in the
current ledger, measured with the full-ledger effect: `daylight_curve.py`,
`claude_quota.py`, `unit_paths.py` and `page_paths_text.py` all read
0 escalations settled, 0 flips, 0 conflicts. `audio_hint.py`,
`inkling_proxy.py` and `code-health-baseline.json` are excluded by
below-threshold proposal conflicts, and `commit_risk.py` by escape
refusals.

`.github/workflows/ci.yml` has no path rule. Its three `routine` votes were
each decided on a diff that is not purely additive, measured with `git show --numstat`:
`285de018` (3 added, 1 deleted), `73ad6666` (6 added, 2 deleted) and `df9afd43`
(8 added, 0 deleted) - an earlier passage here said all three were additive, and
the numstat bytes say two of them removed lines. The one larger removal
(`2e3e4483`, 13 deleted) was answered with the escape option. A path rule
cannot see whether a diff adds or removes lines, so it would also call a future
step removal `routine`, and `delivery.py` waits on the `CI` workflow.
`checks/system1-rung-candidates.py` now reads that shape itself: it counts the
votes touching a candidate path whose commit removed lines, or whose diff it
cannot read, and excludes the candidate while naming those SHAs. On the
2026-12-09 13:52Z replay it excluded `ci.yml` with `285de0185, 73ad66664`.
A pass on 2026-12-09 (system1 wake 11:46Z, 2 604-row ledger) replayed the same
proposal and still adds no rule. The exact-path rule would settle 3 model rows
with 0 System 0 flips, 0 stale rows and 0 below-threshold proposal conflicts
(290 rows are missing commits, a separate pairing matter). The reason stays the
one above, now measured on the diffs: of the 38 commits that ever touch
`ci.yml`, only 5 change nothing else, and the largest real changes are
non-additive or unanswered: `943276d92` (1 added, 38 deleted, no ledger row),
`e90292baa` (8 added, 7 deleted, no row), `f0081fa12` and `932690863` (1 added,
1 deleted each, no row). A rule would label a future CI-narrowing step
`routine`, and `delivery.py` waits on the `CI` workflow.

## Retired System 1 entries

### DM triage

`src/mishe_tauftauf/dm_triage.py` keeps a System 0 pass over machine-addressed mail: a bracketed record tag and the fixed OnFailure sentence
`failure.report` writes decide `fyi` and `action`; prose is left to the mind. The two templates live in `wall_text`, shared by reporter and matcher.
The log is `.mishe-tauftauf/decision-log/dm-triage.jsonl`, written at the wake mail seam (`wake.py` `_execute`), never raising, with no consumer in
dispatch.

The System 1 question `dm-triage-class` was removed on 2026-11-18 for three measured reasons:

- No consumer. Nothing in `src/`, `tests/`, `tools/`, `checks/` or `docs/` read its answer.
- No outcome. Two attribution proxies failed (the containing wake's result; a message-level join over 301 rows). The message-level join inverted the
  classes, because naming a path reports on it as often as it requests work. `outcome` stayed null, so 0.70 was never calibrated.
- Cost without benefit: 80 provider calls in 24 h, one per residual DM, on the critical path before the wake engine started.

Do not re-add the model without an outcome that separates "the recipient had to act" from "the recipient knew something", and a consumer of the
answer.

### Per-start wake-needed gate

The wake gate once asked a System 1 model on every wake start whether the wake had owed work. Measured 2026-11-16: `owed-work` precision was 43%
against an always-wake base rate of 41%. The per-start call was removed. New rows in `decision-log/wake-gate.jsonl` keep `decision: null`. The System
0 `same_dossier_as_last` verdict (the dossier is the context packet a wake is handed, see [How a mind chooses](how-a-mind-chooses.md)) is the only
gate signal. `wake-gate-live.jsonl` has no producer.

Gating signal and inbox wakes was measured and closed on 2026-11-19. Over 1,611 clean yielded starts, 170 of 562 signal wakes changed (30.2%), and no
subgroup had both a near-zero changed rate and useful volume. `same_dossier_as_last` is true on 0 signal wakes. Intention wakes are the only class
where a repeated dossier discriminates (3/50 changed), but a blanket skip loses productive rechecks, so they stay ungated too. Reopen only with a
pre-wake field that leaves a skip-eligible subgroup with a near-zero changed rate and non-trivial volume, or a corrected rule that neither relies on
same-dossier for signal wakes nor loses productive changed wakes.

A run-length replay on 2026-12-09 tested the narrowest version of that corrected rule over the whole shadow ledger: a wake whose dossier is unchanged
for the second, third or later consecutive time still changed or blocked in 9-11% of cases, and the rate does not fall as the run grows
(`decision-log/wake-gate.jsonl`, `unchanged_runs` in `system1-savings`). For comparison, a wake whose dossier differs changed 44% of the time. A 10%
loss rate is not a near-zero one, so no run-length threshold is gated either; the measurement stays in the savings report so a future rule can be
judged against it.

That 9-11% was read over every deep repeat, including wakes whose end row is missing or whose engine never settled, and those count as a loss although
no settled wake could have done work. Read again on 2026-12-09 over settled wakes only, the deep band changed at about 0.26, not 0.09, and most of
those settled repeats were `again` timer wakes, not signal or inbox wakes. So a deep run is not the near-zero-loss population the earlier reading
suggested; the repeats are mostly a timer that keeps firing on a role whose work is not done. The report now keeps `bands` and a `settled_runs` split
by trigger, so a later rule is judged on settled wakes and on one trigger class, never on a pooled count that mixes unsettled ends into the loss.

The same split by role shows why the pool is misleading. Of the settled deep repeats, `operator` settled 28 with 0 changed and `steward` 4 with 0,
while `rust-plan` changed 6 of 8, `witness` 4 of 4 and `network` 4 of 8. A role whose plate is empty keeps re-waking on an unchanged dossier and
yields `verified`; a role with open work changes or blocks. `settled_runs.by_role` records that per-role split, so any future rule is judged per role,
never on the pooled 0.26.

Any future live gate needs three escapes: force a wake if a role has had none for more than 3 hours; a human DM or a RED signal always wakes; the gate
disables itself if the changed-rate among wakes still running falls below the ungated baseline. Wake dispatch is high-impact, so a gate also needs a
deterministic activation, revert and reapply drill and a fresh review by a mind that did not author it.

## The duty

The `commit-risk` duty (hourly, `duties.json`) runs the advisory pass over recent commits:

- GREEN: the pass ran. With the daily cap spent, residual commits are held and reported, which is not a fault.
- UNKNOWN: the decision provider is not configured or unreadable, or residual commits stay unanswered while the daily cap has room (the service is
  failing).

The signal is advisory. A missing or failing decision service never stops work: the commit is read by a mind instead.

The hourly duty pairs aged answers with outcomes in the same pass that records new ones, so the log does not decay as new rows arrive. A failed ledger
write is reported in the signal detail (`outcome pairing unavailable`) and does not change the verdict: the advisory signal still stays GREEN. The
standalone `--write` measurement stays opt-in for backfill and replay.

## Budget view

The live budget pane (`SITE_HOME/operator/budget/budget_view.py`, looped by `budget_pane.sh`) shows the one live System 1 entry's daily call cap and
spend under `SYSTEM ONE DECISION BUDGET`. It reads only `engine/budget.json` -> `routerai.decision`, which the budget producer writes from the
decision provider's config and ledger. The view computes no budget: a missing, stale or malformed row reads UNKNOWN, STALE or MALFORMED and shows no
live numbers, and it never reads or prints the provider key. `spend` is reserved decision cost from the ledger, not the shared RouterAI key balance;
no rubles conversion is claimed.


## Measured saving

In plain words: a commit can be settled three ways. A rule settles it (System 0, no model call), a model answers it (System 1), or it goes to a mind
to read. This section counts how often each happens over the last 24 hours, so a rule that takes work off the minds can be seen. The one number to
read first is `rule_share`, the fraction settled with no model and no mind.

Moves down a rung are only useful if the load they removed is visible. The `system1-savings` signal reports a `rules` block from
`decision-log/commit-risk.jsonl` for the trailing 24 hours: `system0` (commits a path or subject rule settled, split into `path_rule` and
`subject_rule`), against `system1` (model answers) and `escalate` (a mind read the commit). `rule_share` is the fraction settled without a model or a
mind. A row with `source: system0` is one the model and the mind did not take.

Rows outside the window and rows stamped more than 5 seconds in the future are skipped, not counted. Rows with a torn or non-numeric timestamp, a
non-object row, or a `source` other than `system0`, `system1` or `escalate` are counted as `malformed`. A missing ledger reports null counts (`ledger:
missing`), never a zero saving. An empty ledger reports zero counts and no share. A missing commit-risk ledger does not turn the duty UNKNOWN, because
the wake numbers remain measured.

Cumulative shares are a sanity check on the 24 h figure, not a second measurement. The commit-risk ledger since 2026-12-01 (read 2026-12-10,
940 rows) is 802 `system0`, 76 `system1` and 62 `escalate`: `rule_share` 0.853. The same ledger by week is 0.43 (2026-W46, partial), 0.58, 0.73
and 0.84 (2026-W49), then 0.84 again for the partial current week, so the share has been flat at about 0.84 for a week and a half and the recent
path rules settle a small tail: the class mix of incoming commits, not the rung code, sets the share. That is why the band comparison below, not the
share alone, decides a threshold.

The signal also reports, per trigger class over the trailing 24 hours,
`changed_by_trigger` and `changed_by_signal` (a wake co-firing on several
signals counts once per name). The changed rate uses wakes that settled as
`yielded` with a recorded result, and is null when there are none.
`changed_rate_all` keeps the whole ended population as its denominator.
`retirement_candidates` lists signals with at least 20 ended wakes and a changed
rate below 15%: a flag for review, never an auto-skip. For each flagged name,
`retirement_review` shows how many changed wakes carried another independent
wake reason, and `changed_all_cofired: true` means the signal added no changed
wake on its own. A candidate with zero changed wakes needs the same judgment,
not a vacuous pass. A ledger with no readable start reports UNKNOWN.

`projected_skip` counts every ended same-dossier wake in the window, but a gate is
not allowed to skip all of them: the escapes required above force a wake when a
role has had none for three hours. `skip_eligible` and `skip_forced` apply that
escape to the same wakes, using each role's previous start in the ledger (not only
starts inside the window), and `changed_rate_skip_eligible` is the changed rate of
the wakes a gate could actually skip. The idle-escape projection needs the whole
ledger to know a role's real previous wake, so its eligible list spans all of it,
while the report is a trailing-24 h measurement: `skip_eligible_in_window` counts
only those eligible starts inside the window, and that is the number to read
against the window's other counts (`skip_eligible` is a lifetime figure and grows
with the ledger). On 2026-12-09 (system1 wake 08:02Z) the report read
`skip_eligible` 438 over the whole ledger but 10 in the window, `skip_forced` 5
and `changed_rate_skip_eligible` 0.0936 against 0.5565 for all ended wakes; of the
10 in-window eligible wakes, 2 changed, both from roles that had open work
(rust-plan 5, operator 3, network 1, witness 1). The earlier 2026-12-08 reading
(437 against 5, changed rate 0.092 against 0.387) quoted the lifetime figure
against window counts; its conclusion is unchanged, since the in-window sample is
also about one wake in ten changed and too small to gate on.
`projected_skip` still counts every same-dossier wake, so read the numbers together.

Read `sole_signal_receipts` alongside the claimed yield rates. For clean yields with a single signal reason, it counts known and unknown work receipts
and how many wakes had an attributed commit or a registered artifact. Missing, malformed or mismatched receipts count as unknown. Before retiring a
trigger, read the evidence behind its receipts and check for findings recorded only in walls or local notes.

## Docs-naming seam (repo-change, System 0)

`mishe_tauftauf.repo_change_docs.docs_naming()` answers which reader docs name a changed source path, from the changed paths alone. For each path it
searches the reader corpus defined by `docs_tools.search_docs` (README.md and immediate `docs/*.md`, symlinks excluded) for three identifiers: the
full relative path, the dotted module name for `src/` Python files, and the file stem. The stem is dropped when it is shorter than three characters or
is a generic name (`__init__`, `readme`, `conftest`, `test`, `tests`, `docs`), because it would match nearly every doc. A hit must match the whole
identifier, not a substring. A path with no hit is a complete negative, and an unreadable corpus raises rather than reporting a false no-hit.

This is evidence for a later rung, not a decision. The builtin `repo-change` duty (`duties.json`, every 900 s, `max_age` 2700 s) runs that seam for
each changed path. It publishes the newest commit with per-subscriber deltas for `pub` and `docs`, calls no model and wakes no one itself.

`docs` is the one reader of the raw `repo-change` signal, so it wakes on every
commit. `pub` listens on `repo-change-pub`, whose value is the newest commit in
pub's delta that is neither internal-only nor docs-only (`pub_verdict`); a
commit that is internal-only or docs-only does not wake pub. `system1` listens
on `repo-change-system1`, whose value is the newest non-internal-only commit
touching `src`, `tools` or `duties` and not made only of `checks/` and `tests/`
paths (`system1_verdict`, `checks_or_tests_only`); docs, tests and detector-only
commits do not wake it (2026-11-21: 24 raw wakes in 4 h, all docs-only, all
verified 'no rung impact'; 2026-12-08: 83 of 513 commits in 7 days were
checks/tests-only, and `checks/` counts as the `tools` area, so area alone woke
system1 for every detector edit). A commit without a path list is judged by area
alone.

The wake dossier carries the registered ack command for each signal the wake saw. Running it advances only the named subscriber's cursor to the
current HEAD; a subscriber that reads the detail but never acks keeps receiving the same commit tail. A resolver watch that is not a cursor reader
(`system1` on `repo-change-system1`) gets the same command as a read-only refresh that moves no cursor.
