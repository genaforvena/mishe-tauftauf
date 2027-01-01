# Decision rungs: System 0, System 1, System 2

Every recurring decision a mind makes goes on the lowest rung that can carry it.

> `tools/inkling_proxy.py` is retired with the Inkling model. Readings below that name it are replays of the
> ledger at the time, not current candidates or engine routes. The local-engine probe duty
> (`checks/local-engine-probe.py`) was retired 2026-12-15 with the Magnitude/qwen4 trial and its check and
> tests deleted with the Nanbeige trial the same day; this plant routes no local engine.

- **System 0** is deterministic code: a check, a threshold, a lookup or a path rule. If a rule decides it, write the check and delete the mind work.
- **System 1** is a typed decision model. It picks one label from a list we supply and returns per-option probabilities and a confidence. It is used
  only for a residual that System 0 cannot settle. Every choice offers an escape option (unclear / none). Code, not the model, acts on the answer. A
  confidence below the threshold, or the model choosing the escape option, escalates to a mind.
- **System 2** is a mind: a model-backed agent on one of the installed engines (the model runtime a wake runs on). It takes what neither rung settles.

Terms used below:

- **Residual**: a case that no System 0 rule settles.
- **Escalate**: hand a case to a mind (System 2) instead of answering it with a model.
- **Commit-risk**: the one live RouterAI System 1 decision. It labels each new commit's risk
  class (`routine`, `delivery-path`, `dispatch-path`, `ordinary`), advises a mind, and never
  gates delivery. The speaker call-intent pre-screen is a second rung-shaped decision running
  on Haiku while RouterAI has no balance; see [the registry](#registry). See
  [its section](#commit-risk-question-criteria-and-threshold) below.
- **Ledger**: a JSON-lines log, one row per answer, in the site's `decision-log/` directory (commit-risk writes `commit-risk.jsonl`). Decision
  services append rows; commit-risk pairs outcomes in the same hourly duty pass, rewriting the file atomically without changing row order (see below).
  Every commit-risk writer (the append, the final-label pairing and the outcome fill) holds an exclusive
  lock on the ledger across its read-modify-write, so a concurrent append or another mind's sweep
  between them is not lost; the append checks the sha under that lock, so two concurrent advisory
  passes write one row per commit instead of a duplicate that the pairing then refuses.
  The outcome fill pre-checks without the lock and returns before taking one when no row
  scores, so a read-only pass creates no lock file; a scored rewrite skips the fsync
  (`fsync=False`) because outcomes are recomputed from git on every pass.
- **Outcome**: a later measured result joined to a ledger row. It stays null until one exists. For commit-risk, the hourly duty joins a fix/revert
  proxy and records `outcome_basis` so a later calibration can tell it from a stronger outcome.
- **Wake**: one run of a mind on its engine, from its start to its yield. See [how a mind chooses](how-a-mind-chooses.md).
- **Yield**: the last step of a wake, which records its result (`changed`, `verified` or `blocked`).
- **Changed rate**: the share of yielded wakes whose result is `changed`.
- **Settled**: decided and recorded, so it counts in a rate. A *settled wake* ended with a recorded yield
  result (`changed`, `verified` or `blocked`); an unsettled end (missing, failed or unknown) never counts
  as done work. For a commit-risk row, settled likewise means a rule or the model answered it, or a mind
  recorded its final label on an escalation.
- **Plate**: a role's open work, as kept on its wall (its intentions and blockers). An empty plate means
  nothing is owed, so repeats of the same dossier yield `verified`.
- **Receipt**: what a wake left behind, an attributed commit or a registered artifact.
- **Proposed label**: the model's offered answer, kept on an escalation row and on a row the
  model itself decided, as evidence but never used to decide the commit. **Final label**: the
  label a mind records on that same row once it settles the row; the pairing is what a later
  threshold calibration can use.
- **Signal** and **duty**: a published reading, whose state is `OK` while fresh, and the periodic check that gives it a verdict, GREEN, RED or
  UNKNOWN. See [wall coordination](wall-coordination.md).
- **Ack** and **cursor**: a subscriber's ack moves its cursor past a commit, so that commit is not delivered to it again.
- **Internal-only**: a commit whose subject is one of `chore`, `style`, `typo`, `whitespace`, `pin` or `pinbump` as a whole word (followed by
  whitespace, a colon or the end of the subject, so `pin-lag:` and `pin-delivery:` are not pin bumps), or that touches none of `src`,
  `tools`, `duties`, `docs` or `tests` (`is_noise` in `repo_change_signal.py`). Paths under `checks/` count as `tools`, so a detector commit is not
  internal-only; `rust/` and other unlisted top-level paths are `other` and are.
- **Docs-only**: every touched path is under `docs/`, `tests/` or `checks/` (`docs_only`). A commit that also touches `src`, `tools` or `duties` is
  not docs-only.
- **Pub skip**: when the `pub` role (the publication mind; its job is listed in [mesh](mesh.md)) reads the delta, internal-only commits and docs-only
  commits are skipped (`pub_verdict`), so neither one owes pub a read.

Rules are added by replay, not by reflex. `checks/system1-rung-candidates.py --repo . --home SITE` proposes an exact-path rule only when an uncovered
path has decided model rows that all chose one label (three rows by default; `--min-rows 2` shows the two-vote candidates). A candidate is kept only
when a full-ledger replay with it shows zero System 0 flips, zero stale rows touching that path, zero
missing commits, no model escape choice counted as agreement, no
below-threshold proposal that contradicts the label, and no vote on that path whose diff is not purely additive (a rule decides by path, so it would
also label a future removal; see the diff-shape reason below). A rule names one exact file, never a directory family.
That bar reads decided model rows only, so an escalated path can never become a rule however
consistently minds label it. Measured 2026-12-18 20:49Z (scripts
`SITE_HOME/work/system1-20261218-mind-consensus/measure.py` and `vetoes.py`, 184 paired escalations):
15 paths carry three or more unanimous mind labels on escalated rows; nine of them are already
covered by a System 0 rule, and all six uncovered ones — `wall_review.py` and `unit_cpu.py`
`ordinary`, `signal_store.py` and `tend_wakes.py` `dispatch-path`, `tmux_restore.py` and
`audio_hint.py` `ordinary` — have zero System 0 flips, zero stale rows, no escape refusal and no
mind conflict, yet every one has commits whose diff removes lines in it: 12 of 12 rows for
`wall_review.py`, 22 of 27 for `signal_store.py`, and 5 of 6, 5 of 6, 5 of 5 and 3 of 3 for
`tmux_restore.py`, `audio_hint.py`, `unit_cpu.py` and `tend_wakes.py`. So the mind-consensus bar
adds no rule today: the same non-additive-diff caution that
excludes the model's candidates excludes these, and it is a structural property of hot files, not a
gap in the measurement.
Measured 2026-12-19 00:36Z on the 647-row decided set (throwaway script, artifact
`SITE_HOME/artifacts/system1-diff-shape-20261219.txt`): the non-additive exclusion is not a rare
tail. All 17 candidates carry at least one removal, and 14 of them carry removals only; on the 17
candidate paths, 82 of 150 historical commits remove lines (0.547), so a removal-only rule would
forgo about half of what a path rule could decide. The exclusion also has little to do with
agreement: on already-covered paths, the model matched the rule on 5 of 19 additive-only commits
(0.26) and 13 of 32 commits with a removal (0.41). A rule conditioned on shape — it fires only when
the commit's changes to that one file are purely additions — was replayed on 2026-12-19 00:39Z
(`SITE_HOME/work/system1-20261219-shape/shape_replay.py`): with the guard disabled it reproduces the
unconditional counts exactly (16 escalations settled, 2 escape choices, 5 below-threshold proposal
conflicts, 0 flips, 0 stale rows, 0 missing commits), and with the guard on it settles 5. Two of
those 5 are escape refusals the bar never counts as agreement and two are proposals that contradict
the label (`ci.yml`, `mishe-records/src/lib.rs`), so the shape condition buys one agreeing
escalation across 17 paths while making the rule's decision depend on the diff it is reading. It is
measured and not adopted: the plain path rule keeps its bar, and the remaining candidates stay with
the model, which decides them inside its own threshold.
Re-measured 2026-12-23 22:04Z on the live ledger (783 decided model rows; artifact
`SITE_HOME/artifacts/system1-shape-veto-20261223.txt`): for 17 of the 23 live candidates the shape
veto is the only exclusion; the other six also have a below-threshold proposal conflict. Those 17
would settle 3 escalations together if it were dropped, so the veto is not a formality: each is a
3-to-9-vote path with one label. It rests on a caution, not an observed disagreement: every
decided vote on a candidate path agrees with that path's label, whether its diff added (32 of 32)
or removed (74 of 74) lines. On all 415 paired rows a mind agreed
with the offer 34 of 48 times (0.708) where the commit only added lines and 290 of 365 (0.795)
where it removed some (two-sided Fisher p 0.191), so removals are not the harder case. On the 234
paths that saw both shapes, the model's majority label is the same for both 185 times. The veto
stays because a path rule cannot see the shape it is reading, but its cost is now measured:
relaxing it is a reviewed change to the bar, not a reading.
The rules in force are the `RULES`
table in `src/mishe_tauftauf/commit_risk_text.py`, which is the authority; the dated replay counts behind each rule are in this file's git history
(`git log -- docs/decision-rungs.md`), not here.

The final-label recorder takes the full SHA, not an abbreviation:
`env PYTHONPATH=src python3 -m mishe_tauftauf.commit_risk_final --home SITE --sha FULL-SHA --label LABEL`
matches rows on the exact string an escalation recorded, so a short SHA is refused even
when it names one commit.

## Registry

Each System 1 decision has a registry entry: its question, its criteria text, the model, a confidence threshold, and a log of every answer. The log
keeps `outcome` null until a later real outcome is joined, so the threshold is calibrated from evidence, not assumed.

Commit-risk is the only live RouterAI System 1 entry. It is advisory: it never gates delivery.
A missing or failing decision service degrades to the mind path
and leaves the signal UNKNOWN, but no `escalate` row is written for a commit it did not answer: `record_new` leaves that commit out of the ledger so a
later pass asks again. Work does not stop. When the service answers but stays below the threshold, or picks the escape option, the row keeps `label:
null` and records the offered answer as `proposed_label` with its `probabilities`; a mind still reads the commit. Escalation rows written before
2026-11-30 lack those fields.

A second rung-shaped decision runs beside it: the speaker call-intent pre-screen
(`tools/household_intent.py`, called from `tools/household_call_watcher.py`) decides what a
room call needs before any mind wakes or sound plays. Labels are `nothing`, `device`, `chat`,
`task`, `long_lived` and the escape `unsure`; fixed device phrases are System 0 and call no
model, and any model failure, timeout or unreadable answer becomes `unsure` and wakes the
mind as before. Because RouterAI returned HTTP 402 (no balance) on 2027-01-01, the live
classifier runs on Haiku (`claude-haiku-5-5`, 9 s timeout), an installed mind engine asked
for one JSON label and a confidence, not a RouterAI typed decision model; it has no
per-option probabilities and no confidence threshold yet. Every decision (call time, intent,
action, model, latency, confidence) is logged to
`SITE/spatial/work/household/intent.jsonl`, later right/wrong verdicts join the row in place,
and `spatial/work/household/intent.off` is the reversible off switch. The registered
experiment `speaker-intent-routing` (decision due 2027-01-07) decides from at least 20 judged
real calls whether it stays live; moving the question to a RouterAI decision model is the
step a RouterAI top-up enables.

## Commit-risk: question, criteria and threshold

Code: `src/mishe_tauftauf/commit_risk.py` (decision), with path rules in `src/mishe_tauftauf/commit_risk_text.py`. Question `commit-risk-class`.
Criteria: `routine`, `delivery-path`, `dispatch-path`, `ordinary`, plus the escape option.

- `routine`, `delivery-path` and `dispatch-path` come from System 0 path rules.
- `ordinary` (product code with no dispatch, delivery or locking effect) is decided by exact-file path rules where the ledger supports them
  (`wall_patch.py`, `discovery.py`, `tools/network_boundary.py` and similar read-only or review code; 2026-12-14 replay: 107 residual rows settled,
  0 System 0 flips, 73 of 80 model offers on those rows matched the rule). A path with no rule still goes to the model, and a path rule cannot tell
  ordinary product code from the rest in general, so the model keeps the residual. The novice round (`novice.py`, `novice_text.py`, `novice_cli.py`)
  is `ordinary` by exact file since 2026-12-31: seven decided rows re-derive `ordinary` with no new disagreement, since the round only runs its
  task steps in a sandbox copy and names its own verdicts.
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
- Acting checks are not `routine` observation code, even though `checks/` is: `checks/units-after-trip.py`
  revives units after a containment trip and is `dispatch-path`; `checks/telegram-bot-alive.py` and
  `checks/voice-clone-ready.py` restart/start units (and the latter downloads a model) and are
  `ordinary`. Exact files; every other check stays `routine` (replayed 2026-12-15 over the 4,392-row
  ledger: 19 routine rows flip, no recorded final label contradicted).
- `delivery_requests.py` is `delivery-path`, not `dispatch-path`: its "dispatch lock" wording names the mechanism, not the class.
- Subject rule, run only after the path rules: a commit whose subject has a colon and an area token before it that starts with `delivery` or `release`
  (`delivery-cadence:` and `release review:` both match) is `delivery-path`; an area token that is exactly `engine`, `engines` or `engine-boundary` is
  `dispatch-path`. Both require the colon, so free prose stays with the model. The engine token is exact, not a prefix: `engine_boundary:` and
  `engineers:` stay with the model, and `_` is not `-`. An area token that is exactly `cli`, `clock_bound`, `map view` or `snapshot` is `ordinary`
  (2026-12-31: every settled ledger row carrying one of them is ordinary or an ordinary model offer, and they settle 220 historical escalations
  with no new flip). There is no `system1:` subject rule, and no mirrored `network:` to `ordinary` rule, because a `dispatch-path` commit must never
  be hidden behind a prefix shortcut; the ordinary tokens name the file or view the commit changes, and a mixed set with dispatch or delivery code
  still escalates.

  The engine rule (2026-12-31) is additive by construction: it can only change a commit whose paths all fall outside the non-routine path
  rules, and the ledger's own `engine`/`engines`/`engine-boundary` subjects record 44 `dispatch-path` System 0 rows, 12 `dispatch-path`
  model answers at 0.79-0.99, one mind final label `dispatch-path` and no settled row with another label. It separates the residual by
  what the commit touches, not by who wrote it or whether it was a published boot attempt. The local ledger cannot certify "0 flips" the
  way older replays did: 1,258 of its System 0 rows were recorded by rules that have since left `RULES` and now read outside their
  non-routine rule, though their recorded labels agree with the history. Read a local replay here as evidence of settlement and
  disagreement only; the path rules themselves were not edited.
- Residual that stays with the model: `tools/root-migration-flip.sh`. `duties.json` gained an exact `routine` rule in the 1,878-row replay (eight
  unanimous model rows at 0.71–0.99); a duties change that touches dispatch or delivery code still escalates.

Threshold: 0.7 for every label except `ordinary`, which decides at 0.50 (`ORDINARY_THRESHOLD` in
`commit_risk.py`). Below its label's gate a commit escalates to a mind. The per-label split is
measured, not assumed: on the 184 paired escalations the evidence check reads (2026-12-18),
`ordinary` offers at 0.50-0.70 agreed with the mind's final label 56 of 61 times, while every
other offer in that band agreed only 18 of 36 (one-sided Fisher p < 0.0001) — `dispatch-path` 15
of 22, `routine` 3 of 9, `delivery-path` 0 of 5. Confidence does not rescue those offers, so they
keep the 0.7 gate; only one paired row sits at or above 0.7, so the gate above 0.7 remains
uncalibrated rather than confirmed.

The rows the 0.50 gate itself decides are its calibration sample, so a decided
`system1` row keeps `proposed_label` and `probabilities` like an escalation, and can
be paired with a mind's `final_label` through `commit-risk-final`. The escalation-evidence
check reports that band (`decided ordinary at 0.5-0.7 gate: N row(s), P paired, A of P agree
(by offer `LABEL` a of p, ...), by outcome F of S followed (K still inside the 72 h window;
lower is better), against aged ordinary rows: b of n followed in the band, g of m at the 0.7
gate`); decided rows written before proposal retention carry no proposal and are ignored
there, not failed. The per-offer split is there because the band pools every offer under the
one 0.50 cut: a pooled rate would let `ordinary`'s strong record hide a weak label, so read
each offer's own a of p. The outcome count needs no mind: the hourly scoring fills it once
each row's 72 h window closes, so `0 of 0 agree` beside `0 of 0 followed` means nothing is
measured yet, while a followed count is consequence evidence even before anyone pairs the
row. The band cannot calibrate itself on consequences: every band row is also a 0.5-cut row,
so its follow-up rate is bounded by that cut's and the band against itself would always
read equal. The like-for-like control printed beside it is the aged rows above the 0.7 gate,
which the model decides without the low gate; a band that follows clearly more than those
rows is what would argue the low gate is too permissive, and the printed one-sided p is
that judgment as a number (3 of 25 against 41 of 440 is p 0.43, no evidence either way). No
aged set exists below the 0.5 cut to compare with, because a row offered there keeps
`label: null`. If paired agreement in the decided band falls clearly below 80%, raise
`ORDINARY_THRESHOLD` back toward 0.70; the escalation band is the one no cut decides.
"Clearly" is the printed tail: the lower binomial tail `P(X<=A)` at a true 0.8, and it is
a one-look p-value. The gate is re-read as paired rows accumulate, so a fixed 0.05 tail
is not a 5% test: under a true 80% gate, firing the first time the tail reaches 0.05
from the 34-paired/27-agreeing band fires by mistake 5.1% of the time by 100 rows,
10.9% by 200 and 18.0% by 500 (optional stopping; eventually almost surely). Use the
printed tail at most 0.01 under repeated reading (false fire 1.9% by 200 rows and 4.0%
by 500; a true 0.70 still fires by 200 rows 77% of the time), or keep 0.05 for one
prechosen single look (n=116 has 80% power at 0.70, 5% once).

The gate's cut is a measured number, so the evidence check prints a ladder over every
paired `ordinary` offer, from escalation and decided rows alike, at 0.3, 0.4, the live
0.5 and 0.6. Each cut is split by offer text, because the two texts answer differently and
pooling them mixes two questions. The old text has no disagreement at the live cut, so its
rows lift every cut's pooled confirmation; read the current text's column when asking what
a cut would decide. These counts show how many offers each cut would decide and how many a
mind confirmed; read both together, never the decided count alone. While the current
text's sample does not separate the cuts, the gate stays at 0.5.

The live read is not copied here: run
`env PYTHONPATH=src python3 checks/commit-risk-escalation-evidence.py --home SITE_HOME`
or read the latest output the `commit-risk` duty recorded; dated readings remain in
`git log -- docs/decision-rungs.md`. What moves the gate is a decision rule, not a
timestamp: the check prints the 0.50-0.70 band's paired agreement, the lower binomial tail
`P(X<=A)` at a true 80% line, and the band's matured fix-or-revert outcomes against the
aged rows above the 0.7 gate as a one-sided p. Raise `ORDINARY_THRESHOLD` toward 0.70 when
paired agreement in the decided band falls clearly below 80% (the printed lower tail is
the number; "clearly" means at most 0.01 under repeated reading, or 0.05 at one
prechosen look — see above and the 2026-12-23 sequential-look artifact under
`SITE_HOME/artifacts/`), or when matured band outcomes follow clearly
more than the aged 0.7-gate control, whose one-sided hypergeometric p is read against
the same 0.01 repeated-reading tail. The `commit-risk-gate-trigger` duty
(`checks/commit-risk-gate-trigger.py`, hourly, resolver research-methods) evaluates both
tails from the same band sample and reads RED when either is at most 0.01, GREEN when
neither is, and UNKNOWN while the ledger is unreadable or the band has no paired row, so
the rule fires on a signal rather than a wall timer. The lower-tail rule's own power is small at the
band's current size: at a true agreement rate of 0.70 it needs 116 paired band rows for
80% power (threshold agrees at most 85; 115 gives 0.79), and at 0.75 it needs 433
(threshold at most 332; 2026-12-23 arithmetic in the research-methods gate-power
artifact under `SITE_HOME/artifacts/`), so rechecking on a clock before the disagreement
trigger changes nothing. The band pools every offer under the one 0.50 cut,
so read each offer's own a-of-p before raising it. `0 of 0 agree` beside `0 of 0 followed`
means nothing is measured yet: the hourly scoring fills the outcome once a row's 72 h
window closes, so a followed count is consequence evidence even before anyone pairs the
row. The band cannot calibrate itself on consequences: every band row is also a 0.5-cut
row, so its follow-up rate is bounded by that cut's and the band against itself would
always read equal; the like-for-like control is the aged rows above the 0.7 gate, which
the model decides without the low gate. No aged set exists below the 0.5 cut to compare
with, because a row offered there keeps `label: null`.

Pairing is a mind's job: only `commit-risk-final` writes a `final_label`, so the
`commit-risk` duty reports `N row(s) still unpaired` as a fact and a sweep is the whole
repair. The debt counts every row with a `proposed_label` and no `final_label` (widened
from escalation rows by `c21652cf3`), which is why the decided rows the 0.50 gate
calibrates on appear in it.

A mind's gray-row judgment does not raise the gate by itself. When the band's agreement
sits near the 80% line, an independent label read takes the disputed rows from their diffs
at those commits first: a change that alters whether a call wakes a speaker mind or
whether a proxy serves it is `dispatch-path`, not `ordinary`, while wording, docs and
display-only expiry changes keep the offer. One mind's labels are not independent support
for another's: a precedent row that was itself an escalated offer is not an elevated
label. A gate change needs the evidence check and is a reviewed change with its own drill.

Pairing is write-once: `record_final_label` refuses a conflicting `final_label`
(`commit_risk.py` raises rather than overwriting evidence). A post-pairing
independent read — the read the band rule above asks for near the 80% line — is
kept beside the first pairing instead of replacing it:
`env PYTHONPATH=src python3 -m mishe_tauftauf.commit_risk_final --home SITE
--sha FULL-SHA --label LABEL --independent-reader ROLE --reason TEXT` records
`independent_label`, `independent_reader`, `independent_reason` and
`independent_at` on the same row and leaves `final_label` untouched. The
escalation-evidence check and the gate trigger read `independent_label` when it
is present (one `effective_label` helper), and the read is itself write-once: a
conflicting second read is refused. On 2026-12-23 the witness read called
`2bdab0fe04` `ordinary` where the recorded label was `dispatch-path`; recording
that read moves the live band from 27 of 34 agree (lower tail 0.53) to 28 of 34
(0.70), no gate move either way. A gate change still needs the evidence check and
a reviewed change with its own drill.

The band line prints the 80% line's own tail beside the count: `at the 80% line
P(X<=A) = p`, the chance of A or fewer agreements in P paired rows when the low gate
truly agrees 80% of the time (`_tail_at` in the check). The tail is the lower one,
P(X<=A), because the question is whether agreement is too low; against a higher rate 0.9
the lower tail separates a too-low line, never a too-high one. A reader does not do that
arithmetic by hand.

The check also prints the `decided system1 rows:` clause: every post-cutoff row the
model decided (including legacy rows without `proposed_label`), its `label` paired with a
mind's `final_label`, and per-label agreement. Rows that predate proposal retention can
never pair; the count grows only as a mind sweeps. The paired finals are mostly
`ordinary`. At roughly 20 paired rows the plan was to move the 0.7 gate if `dispatch-path`
agreement stayed near half; read the live per-label counts rather than a dated snapshot.
A gate change there would be a reviewed change with its own drill. No escalation offers a
label at or above 0.7 because the gate escalates those rows, so that region is calibrated
only by decided rows.

A cut on the model's `probabilities` instead of its `confidence` was measured and not
adopted (2026-12-23; artifact `SITE_HOME/artifacts/system1-pordinary-cut-20261223.txt`):
on paired escalations since the 2026-12-15 gate, no cut from 0.20 to 0.50 reached 0.80
agreement, because the residual escalations are the genuinely ambiguous rows. The gate
stays on `confidence` at 0.50 and the probabilities add no decision rule.

`src/mishe_tauftauf/commit_risk_outcomes.py` scores aged rows with a git-history
proxy (a later fix or revert on the same paths within 72 h). The hourly
`commit-risk` duty calls that measurement on its own ledger and fills scored
rows as `outcome` (`clean` or `followed`) with `outcome_basis`; it does not fill
missing, pending or young unscored rows, and it leaves a row with a different non-null
`outcome_basis` unchanged. One exception (2026-12-14): a commit with no per-path diff
(a merge) read `unscored` forever; once its 72 h window has closed it is `clean` — it
introduced no path a later fix could touch — while a young one stays `unscored`.
`commit-risk-outcomes --repo … --ledger … --write`
remains an opt-in standalone backfill for an existing ledger. On 2026-11-29,
1528 of 1616 rows were paired (140 followed); a second run filled none.
A fix is matched by `is_fix` in `commit_risk_text.py`: a subject that starts with `fix` or
`revert`, bare or after one `area: ` prefix (`health: fix session-watch false RED` counts,
`health: raise probe budget` does not). Before 2026-12-18 only the bare prefix counted, so
area-filed fixes were invisible. Replayed 2026-12-18 06:25Z on the live ledger (4,836 rows,
8,989 commits; script `SITE_HOME/artifacts/commit-risk-fixmatch-20261218.py`): followed aged
rows rise 465 to 618 of 4,312, and `rules.rung_strata` z moves -1.76 to -2.38 (the model's
rows followed less than path-rule rows of the same path count). Counts drift as commits
land; the artifact's output is the reading above. Of the 618, 298 share only `docs/` paths
with their fix, so the docs-churn caveat below applies more strongly, not less.
`system1_savings` only pools the named same-path basis in `rules.outcomes`,
`rules.rung_strata` and `rules.offer_strata`; its `rules.outcome_bases` counts
other and missing bases separately. Hunk overlap is read as its own stratum below,
with an interpretation that must not be mixed into these same-path pools.

## The hunk-overlap measure, and what it means

The fix-or-revert proxy above counts a later fix on any shared *path*, so it over-counts churn
on hot files. The stronger basis asks whether the fix's changed hunks actually intersect the
commit's own hunks on a shared path (`git show --unified=0`, new-side ranges). It is a different
`outcome_basis`, so `system1_savings` keeps it out of the same-path pools by construction, and
it is read only as its own stratum.

Measured 2026-12-14 08:40Z on the ledger as it stood (4,013 rows, 3,045 scored; artifact
`SITE_HOME/artifacts/commit-risk-hunk-basis-20261214.txt`): of 411 rows followed by the file
proxy, 66 also share a hunk. By deciding source: System 0 45 of 2,182 scored (2.1%), the model
17 of 474 (3.6%), escalations 4 of 389 (1.0%). The model's confidence bands do not order
monotonically (1/92, 2/125, 6/85 and 8/172 from 0.7 upward), so this basis does not separate the
bands either.

The interpretation this basis was waiting for: it is a *noise filter for the followed tail*, not
a correctness score for a label. Adjudicating every file-followed system1 row on 2026-12-13
(`SITE_HOME/decision-log/commit-risk-adjudication-20261213.md`) found 49 of 66 shared no hunk
with their fix, 17 did, and of those 17 the label was defensible in 16 -- while one wrong label
(`25cc404876`, `routine` for a check that restarts a service) sat *outside* the hunk set because
System 0 gives the same path set the same label. So the basis bounds how much of a rung's
followed rate is real coupling, and it does not adjudicate the label: a rate computed on it
still cannot move the threshold, and any future hunk-based figure must be compared within its
own basis, never pooled with the same-path numbers above.


2026-12-12, on 3,438 rows (2026-11-14..12-12): System 0 rules decided 1,851
scored rows (248 followed, 13%), the model 439 (65 followed, 15%) and
escalations to a mind 373 (36 followed, 10%). A lower threshold still cannot decide
the model rows: every scored model row carries at least 0.7, so a cut below it only
admits escalations (61 scored escalation rows carry a proposal: one at 0.85, the rest
below 0.7, 8 followed in all; a 0.5 cut admits 35 with 6 followed and a 0.6 cut 18
with 4). That buys a few mind turns at the model's own follow rate, not a measured
accuracy gain. The proxy measures fix-ups, not classification
correctness: follow-up tracks the commit's label, not the model's confidence,
and the lowest scored model row is exactly 0.7. (2026-12-15 note: this dated reading predates the
per-label gate above; the `ordinary` gate moved to 0.50 on paired agreement, the rest stayed.)

Under the 2026-12-12 criteria text the paired escalations had not reached the 0.7 gate: of the 42 paired
since the text change, none was offered at 0.7 confidence or above (the highest is 0.69), so a
further move of that gate had no row in its own band to be judged on, and the split line reports that count
per text era (`old … 1 at the 0.7 gate, 2026-12-12 text … 0 at the 0.7 gate`). The `ordinary` gate
itself moved separately, to 0.50 on the paired agreement above.

A ledger row that names a commit missing from git is not necessarily a deleted object. `git log --all` walks refs only, so a commit
reachable from no ref but still stored (found in the reflog) looks missing to it. `git_commits` therefore reads `--all --reflog`. A row still
unreachable stays `missing` and the summary reads UNKNOWN, never `clean`. Earlier readings are in `git log -- docs/decision-rungs.md`.

From 2026-11-30 onward, escalated rows also keep the model's offered answer as `proposed_label` and its `probabilities`. No code decides from that
offer; the row is eligible for calibration only when a mind pairs it with the final label below.

`checks/commit-risk-escalation-evidence.py --home SITE` watches that contract for rows stamped after the first release that wrote them (8078708e,
delivered 2026-11-30T03:34:10Z). It reports OK only when every post-cutoff escalation row keeps `label: null` with a `proposed_label` and
`probabilities`; it reports FAIL naming the commit when one loses them, and UNKNOWN when there is no post-cutoff escalation row or the ledger cannot
be read. Legacy rows and decided model rows are not evidence of this contract. It never changes the label or the threshold: it only protects the data
a later calibration needs.

The non-`ordinary` gate stays at 0.7 and is not calibrated (the `ordinary` gate is 0.50, above).
Re-measured 2026-12-14 18:55Z (script `SITE_HOME/artifacts/band-recompute-20261212.py`,
artifact `SITE_HOME/artifacts/band-recompute-20261214.txt`, 4,147 ledger rows) on 561 decided model rows with aged outcomes: the follow-up
rate does not rise with confidence. The bands are 0.7–0.8: 107 rows, 0.11; 0.8–0.9: 140 rows, 0.14; 0.9–0.95: 107 rows, 0.14; 0.95–1.0: 143 rows,
0.12; exactly 1.0: 64 rows, 0.14. A five-band chi-square is 0.82 on four degrees of freedom (p 0.94), and the low half (below 0.9) does not differ
from the high half (0.130 against 0.131).

The label effect is mostly the changed-path count, not the label. The fix/revert proxy needs a later fix on the
same paths, so a commit touching more paths is likelier to be followed whatever its label: over the 2,671 aged
ledger rows one path is followed 0.114, two 0.096, three or more 0.212, while the any-touch control — any later
commit within 72 h touching a shared path (`same_commit_measure` in `commit_risk_outcomes.py`) — stays near
0.91 in every band (0.886-0.941 across the five confidence bands; 0.915 overall).
`dispatch-path` rows (aged, counting a mind's final label on a settled escalation) are followed 0.286
(48/168) overall, but within the three-or-more-path stratum
0.364 (32/88) against 0.186 (96/517) for the rest (z-score 3.8, the rate difference in standard-error units),
and within the two-path stratum 0.169 (10/59) against 0.089 (70/784) (z-score 2.0), below the
6.2 overall z-score; escalation rows (no label) sit below their stratum base. A 60 s window
flattens every label to 0.00, so
the proxy tracks ordinary churn on popular paths, not same-minute coupling, and a per-path popularity
expectation leaves `dispatch-path` about twice the residual without explaining it. The rung comparison is the
rate not depending on whether a path rule or the model chose the label. `system1_savings._rung_strata`
stratifies by changed-path count alone and reads z -2.95 on 2,324 rows (live
`python3 -m mishe_tauftauf.system1_savings`, 2026-12-12 23:20Z): the model's rows were followed *less* than
a path rule's rows of the same path count. That is composition, not a rung verdict, because
the label mix differs inside a path stratum: on one-path rows the model labelled 16 commits
`ordinary` and the rules 1,092 `routine`, and a rules `routine` row is followed at 0.12 (175/1,508) while
`dispatch-path` is followed at 0.29 (48/168). Adding the label as a second stratum (Mantel-Haenszel,
8 path strata become 26 path x label strata) moves the same comparison to z -3.46, and a
permutation of source across the 2,373 labelled rows (2,000 shuffles, seed 0) gives p 0.0005:
the model decided fewer followed commits than rules of the same path count and label, and
the gap is not a label mix. The cells that carry it are `ordinary` ones (model 4/112
against rules 20/115 on two-path rows, 8/62 against 18/66 on three-path rows); the
`dispatch-path` cells agree (model 0.29, rules 0.29 overall). The mind rung is not
distinguishable from either: the 61 mind-settled escalations read z -0.71 against the rules and
0.36 against the model, so they separate nothing. The proxy still measures
fix-ups, not classification correctness, so this is a reason to look at the model's
`ordinary` calls, not to move the threshold. Script
`SITE_HOME/work/field-review-20261212-rung-strata/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-rung-strata-20261212.txt`.
Because the fix/revert proxy counts a later fix on the same paths, it needs a control:
`src/mishe_tauftauf/commit_risk_outcomes.py` counts how often any later commit within 72 h touches the same paths
(`same_commit_measure`; the unrestricted any-time, either-direction share among scored rows is 0.992 and is not
this control). Measured 2026-12-12 on the
2,671 aged rows: 0.915 have one (0.82-0.96 per `source:label` group), so the control is nearly universal and cannot separate labels by itself.
The 349 `followed` rows are not themselves fixes: only 18 carry a fix or revert subject (the 2026-12-11 reading of 318 of 318 counted the matched
fix commit, not the row's own commit). They also come from only 30 distinct fix commits: one `fix: settle yielded wakes after engine timeout` is the
match for 62 rows and a pin-delivery fix for 57, so the fix rate counts a few broad fixes many times rather than
many independent failures. What the match shares is often a docs page: 167 of the 349 followed rows share only
`docs/` paths with
their fix, so a docs fix on the same page counts as a follow-up of a code commit. Removing those, the overall rate falls from 0.131 to 0.068, the
model's from 0.148 to 0.121, the System 0 rules' from 0.134 to 0.053 and escalations' from 0.097 to 0.080, and the confidence bands flatten
(0.08, 0.13, 0.12, 0.12 and 0.14). The proxy over-counts docs churn, so the band comparison above is repeated on code-shared paths before any
threshold move.

Repeated on code-shared paths on 2026-12-12 (script `SITE_HOME/work/system1-20261212-code-only-strata/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-code-only-strata-20261212.txt`): each scored row's matched fix is re-derived from the checkout's git log (the ledger
carries no paths) and the shared paths are split. Of 2,698 scored rows / 355 followed, 168 share only `docs/` and 54 only `docs/`, `tests/` or
`checks/`. On `system1_savings`' own population (2,324 rules and model rows, escalations excluded) the path-stratified z is -2.95 on all follows,
-1.06 keeping code-shared follows and +1.54 keeping only follows that share a non-docs/tests/checks path: the path-only gap is mostly docs churn.
That restricts to `system1_savings`' population (docs wake 2026-12-12, script
`SITE_HOME/work/docs-20261212-code-strata-check/measure_restricted.py`): those three numbers
reproduce exactly, but they are not the cited artifact's population. The artifact stratifies every
labelled row, so mind-settled escalations sit on the rules side; on the restricted population the
label-stratified z is -3.78 / -2.75 / -2.56 (24 path x label strata), in the same direction and
stronger. With the label as a second stratum on the cited artifact's population it weakens but
survives: -3.39 / -2.54 / -2.22, each with one-sided permutation p 0.0005 (2,000 label shuffles,
seed 0). The mind rung stays indistinguishable from both (-1.02..+0.75 in every view). So the
model's lower follow rate at fixed path count and label is not explained by docs fixes alone, while
the headline path-only number is.
Recomputed 2026-12-12 with matched fixes re-derived, the label-adjusted gap is not one fix's artefact
(script `SITE_HOME/work/system1-20261212-fix-cluster/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-fix-cluster-20261212.txt`): the 355 follows match 31 distinct fix commits, and
dropping any single matched fix leaves the paths+label z at -2.64..-4.01 on all follows (-3.39 full) and
-1.26..-2.94 on strict-code follows (-2.22 full); dropping the five largest clusters leaves -1.74 and -0.41.
So the gap survives any one broad fix but is not robust to removing the largest clusters in the strict-code view.
Split by era at the median scored-row commit time (2026-11-25T23:42Z; script
`SITE_HOME/work/system1-20261212-time-split/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-time-split-20261212.txt`), the gap keeps its sign in both halves
but neither half reaches the pooled strength: paths+label z -0.91 in the first half (1,101 rows)
and -2.03 in the second (1,285 rows) on all follows, against -3.39 pooled; strict-code -0.88 and
-1.78 against -2.22 pooled. The `ordinary` cells keep the same direction in both eras (first half
model 9/164 against rules 9/53; second half 15/96 against 42/218), so the pooled gap is not one
era's artefact either, but halved samples are expected to lose roughly sqrt(2) of z, and the first
half sits below even that. Treat the pooled number as era-stable in sign, not yet as era-stable in
strength.
The strata themselves were then varied (2026-12-12; script `SITE_HOME/work/system1-20261212-ordinary-paths/mh.py`,
artifact `SITE_HOME/artifacts/commit-risk-ordinary-paths-mh-20261212.txt`), because the production key caps the
path count at 8 and pools a one-file and an eight-file commit of one label in a cell. Recomputing the same
matched-fix comparison with exact path counts, with a size band (1-2, 3-4, 5+) or with the label alone leaves
the gap in place: all labels read -3.43 under the production key, -3.37 with exact counts, -3.46 with the band
and -1.97 with the label alone; on `ordinary` rows only they read -4.25, -4.25, -4.13 and -3.24. So the
ordinary cells carry a gap stronger than the pooled number and path-count pooling is not what makes it.
The exact-count ordinary cells keep the same direction as the pooled ones (two paths: model 4/94 against rules
10/74; three paths: 7/60 against 17/49), and the model's `ordinary` rows are larger commits than the rules'
(mean 3.19 against 2.44 paths), which the strata now hold fixed rather than assume.
Set against path popularity instead of path count (2026-12-13; script
`SITE_HOME/work/system1-20261212-ordinary-paths/popularity.py`, artifact
`SITE_HOME/artifacts/commit-risk-popularity-strata-20261213.txt`), the gap holds: stratifying by decile of the
commit's summed per-path touch count crossed with the label gives z -2.48 on all labels (35 strata) and -2.54 on
`ordinary` alone, against -2.00 label-only and -3.78 under the production path x label key on the same 2,333 rows.
The direct per-commit exposure -- fix commits in the 72 h window touching one of its paths -- cannot be a
stratifier: a row is followed exactly when that count is positive (0/2,011 followed at zero, 294/294 at one or
more), so it carries no information beyond the outcome. Popularity does not remove the gap either.
The exact path set does not settle it either, and that is the limit of this line of evidence (2026-12-13; script
`SITE_HOME/work/system1-20261212-ordinary-paths/exact_paths.py` and `ordinary_paths.py`, artifact
`SITE_HOME/artifacts/commit-risk-exact-path-strata-20261213.txt`). Stratifying by exact path set x label
gives z -1.49, but only 259 of 2,333 rows fall in strata that hold both rungs, and on that same subset
n_paths x label reads -1.80 and label alone -1.62: the exact key buys no separation over a coarser one,
it only loses rows, and its permutation p is 0.10. Restricting rows to paths this repository owns (src,
tools, duties, docs, tests, checks) gives -2.90 for n_paths x label but -1.02 for the exact set. The
direct count says why the strata are sparse and what the gap is made of: the model's `ordinary` rows touch
274 distinct paths against the rules' 53, and on the 48 paths both rungs use the model is followed 35/278
(0.13) against the rules' 126/510 (0.25); dropping the two largest shared paths (`tools/map_tiles.py` and
its test) leaves 0.12 against 0.21. So the model's `ordinary` commits are mostly on paths a `routine` rule
has never covered, and where the two rungs do share a path the model is still followed half as often. That
is a property of which commits reach the model, not a composition the strata can remove.
A label difference counts as
evidence only when the fix rate separates from both the base rate and that control on many more rows. The per-group rates are kept in the
ignored artifact `SITE_HOME/artifacts/commit-risk-touch-control-20261212.json`: `dispatch-path` has the highest fix rate (0.29 from the path rule
on 72 rows, 0.29 from the model on 86, 0.22 on 9 settled escalations), while `ordinary` and `routine` stay at 0.06-0.21. The
threshold moves only after outcomes separate the bands and the paired escalations are a non-trivial count and their agreement separates from
chance (the live pairing line below reads the ledger; repeat the band comparison before any change).
Re-read 2026-12-12 (19:47Z) on 3,457 rows / 2,671 aged, after 836c0fe52, 3b23ecffd and 8a1be8a91 landed in the ledger:
the source splits move only with the new unscored rows (System 0 1,859 scored, 248 followed; model 439, 65;
escalations 373, 36), the five confidence bands are unchanged row for row, and the chi-square recomputes to
1.77 on four degrees of freedom (was 1.8). The one-path / two-path / three-or-more strata are also unchanged
(0.114, 0.096, 0.212). The 0.7 threshold still has no evidence to move. Script: `SITE_HOME/artifacts/band-recompute-20261212.py`.

A shape-aware path rule was also retired this wake. The candidate fires only when a unanimous path's diff in
this commit is purely additive. Unfiltered it would settle 17 of 415 escalations, but of the 7 a mind later
paired it agrees 3 and disagrees 4, against the model's own 75 of 101. Requiring two, three or four unanimous
votes first does not rescue it: paired agreement is 1 of 3, 1 of 2, and 0 of 0, and every settled row is
unfollowed either way. It contradicts 0 decided model rows at every bar, which is why the candidate check's
non-additive exclusion alone cannot settle it — the paired minds can, and they did. Scripts:
`SITE_HOME/artifacts/shape-aware-rule-20261212.py` and `SITE_HOME/artifacts/shape-aware-v3-20261212.py`.

A mind that settles a row records the label it actually chose in the same ledger row:
`env PYTHONPATH=src python3 -m mishe_tauftauf.commit_risk_final --home SITE --sha SHA --label dispatch-path`.
The recorder accepts an escalation whose `label` is null, or a row the model itself decided
(`source: system1`), when the row's `proposed_label` is a string;
repeating the same label is a no-op, while a missing row, a row without a pairable proposal
or a conflicting label is refused. A mind that judges none of the four labels to fit may
record the escape label `unclear`. It never rewrites the model's label, its probabilities or the
later outcome. `checks/commit-risk-escalation-evidence.py` reports how many escalation rows
are now `paired with a mind's final label`; while that count is zero the per-label gates stay
uncalibrated above their measured bands, and a row without the proposal cannot be paired.

Pairing is the one calibration input only a mind can supply, so the hourly commit-risk duty
reports what is still owed: `mishe: commit-risk: … N row(s) still unpaired, oldest H h`
(`pairing_debt` in `commit_risk.py`, which counts rows with a `proposed_label` but no
`final_label`: an escalation with `label: null`, or a row the model itself decided, since the
recorder accepts both and the decided rows are the 0.50 gate's own sample). Counting only
escalations read 0 owed on 2026-12-23 while 72 decided `ordinary` offers (oldest 102 h) still
waited, so the decided rows are counted too. Legacy rows without a proposal are not counted;
nothing can pair them. The count and age are a fact for a reader, not a verdict: the duty
stays GREEN with a backlog, because an unpaired row costs calibration, not work. Read
2026-12-23 14:04Z: 72 owed, oldest 102 h; 312 older escalations that carry no proposal can
never pair. The input grows as new commits escalate or the model decides, and each one
waits for a mind until someone sweeps again.

Mind-settled escalations are still few. The live count is the
`checks/commit-risk-escalation-evidence.py` line, which reads the ledger rather than repeating a copy here: how many paired rows matched the
offered answer, how many did not, at which offered confidences the disagreements sat, and the agreement expected if the final labels were shuffled
across the paired rows (exact permutation null, with its one-sided p). The baseline matters because the minds' final labels are themselves mostly one
label, so raw agreement flatters the offer. A handful of pairings by a few minds is a small sample to keep growing, not calibration, and a low p
value is a reason to gather more pairings, not to move the threshold on its own.

That p is still the exact permutation null, but computed from the factorial moments of the agreement
count instead of by walking every remaining label multiset. The walk's cost grew with the product of
the label counts and reached 3 m 54 s on the 174 paired rows live on 2026-12-18, past the observer
runner's 180 s per-check bound, so the entry was cut and read UNKNOWN every cycle; the closed form
reads the same ledger in under a second. Tests compare it against a brute-force walk of the same null.

Agreement with a mind is not consequence, so the same line now also joins the later fix-or-revert
outcome to the paired rows and splits them at the same 0.5 and 0.7 cuts: `by fix-or-revert outcome on
N scored paired row(s) (lower is better): …`, each cut with its own one-sided p on the low side. A row
is scored only once its 72 h window has closed, so a young unscored row is left out rather than
counted clean (an aged pathless one is clean, as above), and `followed` (a later fix or revert on the
same paths) is the bad outcome, the opposite direction from the agreement bands above, so the p
counts high-band hits at most the observed count. Re-read 2026-12-14 (14:20Z): at the 0.5 cut 4 of 64
followed below and 9 of 69 at or above (p 0.95); at the 0.7 gate cut 12 of 132 below and 1 of 1 at or
above (p 1.00). Neither count orders consequence: the split reads only by direction, and the p says
this sample cannot tell that direction from chance. Read together with the decided rows (every
`system1` answer, which is by construction at or above the gate) at 67 of 475 followed against 37 of
392 for the escalated rows, the gate does not order consequence by confidence; the decided label does
more of that (`dispatch-path` 26 of 93 followed, `ordinary` 24 of 281), which is a label-order
question, not a reason to move the threshold.

The same line now also prints a Brier score over the paired rows' whole probability
record: `Brier 0.515 over 210 probability record(s)` on 2026-12-23. Agreement counts only
the offered label, so a row that offered the wrong label but put most of its mass on the
mind's answer scores exactly like one that was confident and wrong; the Brier score sums
the squared error of every option's probability against the one-hot mind label and averages
over rows, so lower is better and the shape of the record shows. It is read against two
baselines on the same rows, never against zero: a constant answer to the most common mind
label (0.790 on those 210 rows) and a constant answer at the label frequencies (0.572).
The frequencies are the stricter one here, and the records beat them by only 0.057, which
is within noise (paired standard error 0.035, z 1.6): the reading says the record is not
worse than base rates, not that it is proven better. Against the majority constant the
gain is 0.275 (z 4.1), so the record does carry something one fixed word does not. The two
baselines order differently with the label mix, so both are printed.

Recent commit rate was tested as a missing input to the commit-risk decision and rejected before
any code or threshold change (2026-12-21). The question was whether a burst of commits, decided one
at a time with the same criteria, escalates more or agrees less. The live ledger after the 0.50
ordinary gate landed (2026-12-15 07:05Z, when decided model rows also started keeping their
proposals) was split at the top quartile of trailing git commits per row: at a 4 h window cut of
48 commits, burst rows were 14 of 58 escalations (24.1%) against 39 of 162 (24.1%) in calm
windows, with paired agreement 26 of 34 (76.5%) against 68 of 93 (73.1%) and mean offered
confidence 0.743 against 0.759. At a 24 h window cut of 267 commits the split was 16 of 56
escalations (28.6%) against 37 of 164 (22.6%) and agreement 32 of 45 (71.1%) against 62 of 82
(75.6%): a small-sample direction, not a separation. The pre-gate appearance of a burst difference
was a confound: before 2026-12-15 only escalation rows carried `proposed_label`, so the escalation
share of rows with proposals was 100% by construction. Neither escalation nor agreement moves with
rate in the comparable sample, so the state stays subject and paths only. Script:
`SITE_HOME/artifacts/commit-risk-burst-rate-20261221.py`.

The 72 h outcome cannot replace that mind label. It is the obvious cheap pairing (it fills
by itself) and it fails on the same rows: on the 174 scored paired rows the follow-up rate is
15 of 116 followed where a mind kept the offer and 5 of 58 where it overrode the offer, so
agreeing with the model does not predict a worse consequence at all (two-sided p 0.46); if
anything it predicts the opposite of what a calibration would need. The mind's label does
carry one candidate consequence split the model does not, but the pooled reading overstates it:
minds that recorded the escape label `unclear` saw a later fix or revert on 5 of 16 rows
against 15 of 158 for every named label (pooled two-sided p 0.023), while by the model's own offer `unclear`
is 1 of 1 and the named offers range from 1 of 20 to 10 of 88. `unclear` rows are not a
random slice: they sit at middling offered confidence, where consequence is also higher, so the
pooled table compares two different mixes. Kept apart by confidence band the same rows read
4 of 15 against 15 of 158, two-sided p 0.083: a direction, not a measured split. The evidence
line prints both, quoted from the live run:
"`unclear` saw 5 of 16 followed against 15 of 158 for every named label (two-sided p=0.023);
within confidence bands 4 of 15 against 15 of 158 (two-sided p=0.083)".
The stratified line appears only when more than one band has both groups; it prints nothing
while either side is empty, so an unscored window or a one-group sample cannot read as a
measured split. What the reading supports is a hypothesis to test on more pairs, not a gate.
Age does not explain the pooled split: on the 2026-12-20 193-row sample `unclear` rows were
younger (median 92 h against 185 h)
and a young row has less time to be followed up, yet matched to the named rows of the same
age the split was 4 of 10 against 8 of 131 (exact p 0.005). The confidence mix is the
confound that matters. Script: `SITE_HOME/work/system1-20261218-outcome-pair/stratify.py`.

The escape label could also be folded into the agreement count itself (count a mind's
`unclear` as agreeing with an `ordinary` offer, say) instead of only being split out on
the consequence side. Measured on the 184 paired rows, no fold helps: merging `unclear`
into `ordinary` gives 130 agree against 79.3 expected, so the excess over chance falls
from 54.9 to 50.8 (permutation p 0.97), and every other pairwise merge also lowers it
(best `delivery-path` into `dispatch-path`, -1.4, p 0.85). The labels are already
maximally separated, and with only 16 escape rows a real fold would move the excess by
about 8, so this sample could not confirm one either. The escape label's usable signal
is the consequence split above, not agreement. Script: `SITE_HOME/work/system1-20261218-escape-rows/`.
Nothing logged predicts the escape label either, so it cannot be pre-screened. On the same
paired rows the model's own `unclear` probability does not rank it: 10 of 109 rows above 0.05
are escape finals (label-shuffle p 0.50), 2 of 41 above 0.1 (p 0.90), 1 of 7 above 0.2
(p 0.48), and the single offer whose argmax was `unclear` (0.88) is the one escape final a
mind agreed with. Mean `unclear` probability is 0.106 on escape finals against 0.069 on named
finals (one-sided p 0.079), and normalized max probability is 0.609 against 0.550 for named
overrides (+0.059, one-sided p 0.054): both are directions, neither separates. Scripts:
`SITE_HOME/work/system1-20261218-escape-predictor/`.

The second candidate, a path rule that labels a row without a mind so the outcome alone could
calibrate it, is refuted by the same rows. Of the 174 paired escalations, 99 have one path
label across all their paths and the rule agrees with the mind on only 18 of them; 81 of the
disagreements are the `routine` family rule (`^(docs/|tests/|checks/|.*\.md\Z)`) claiming a
commit that changed a behaviour path elsewhere, and minds called 69 of those `ordinary`. The
other three live rules a mind contradicted are single rows: `tools/delivery_view.py` on a
commit whose subject is "view: attribute fence holders" (delivery-path against the mind's
ordinary), `src/mishe_tauftauf/plant_view_boundary.py` (ordinary against dispatch-path) and
`src/mishe_tauftauf/wall_patch.py` (ordinary against dispatch-path); all three commits are
clean on their outcome, so nothing there changes a consequence. Replaying today's `RULES`
over the paired rows settles 36 and agrees with the mind on 30, so the rule table is not the
weak link on the residual; the mixed-class rows the previous reading found stay the reason a
model or a mind is still needed there. Scripts and the path cache:
`SITE_HOME/work/system1-20261218-outcome-pair/`.

On 2026-12-11 a mind paired every post-cutoff escalation (75 rows): 56 agree with the offer, 36.2 expected by chance (exact p 3.7e-06). The
agreement is not uniform across the offer, and the check line now prints it per offer
(`by offer 'ordinary' 43 of 44 agree at 0.18-0.69, …`) instead of leaving
it to a hand tally: offered `ordinary`, 43 of 44 agree; offered `dispatch-path`, 9 of 11. Offered `routine`, 2 of 12
agree, and offered `delivery-path`, 1 of 7: minds answered `ordinary` instead (9 of the 12 `routine` offers, 4 of the 7 `delivery-path` offers).
Those counts are the 2026-12-11 reading of 75 paired rows, not current totals: later pairings moved them (see the readings by
offer text below) while the per-offer pattern held. Each offer also shows the confidence range it was offered
at, so a weak offer can be told apart from a
miscalibrated threshold: every paired offer sat between 0.16 and 0.85, and the `routine` (0.16-0.62) and
`delivery-path` (0.18-0.64) offers that minds overrode were all below 0.7 and escalated by the threshold as designed.
So the offer carries signal where it names product code or dispatch, and the residual's weak spot is over-calling a commit `routine` or
`delivery-path`. That is a problem with the criteria text or the model's reading of it, not evidence to lower the threshold: every one of
those offers sat below 0.7, so they escalated and a mind decided them, which is the designed path. A threshold change would need disagreements
at high offered confidence, and there is still only one paired row above 0.7 (it agrees), so high-confidence disagreement remains unmeasured.

An offer seen under both texts now carries its own split beside the pooled count
(`'dispatch-path' 20 of 28 agree … (old 12 of 14, 2026-12-12 text 8 of 14)`, 2026-12-14), printed only when
both texts have a paired row for that offer. It matters because the pooled number can hide a change of reading: the
`dispatch-path` offer kept 12 of 14 under the old text and 8 of 14 under the new one (exact Fisher two-sided
p 0.21, so a direction, not a result), while `ordinary` stayed 53 of 55 and 18 of 21. A per-offer drop after a text change is a
criteria-text question, not a threshold one, so the two must not be read as one count. The other offers are too
thin per era to read (`routine` old 3 of 13 against new 2 of 3; `delivery-path` old 1 of 10 against new 1 of 4).

The p-value answers only "does the offer know which row is which". It does not say the offer beats a constant: on 2026-12-11,
always answering `ordinary` would have agreed 58 of the 75 paired rows (0.77), more than the offer's 56 (0.75), because the minds'
final labels are themselves mostly `ordinary`. The evidence check now prints that constant-answer baseline beside the
permutation null, so a small p is read as "not noise", never as "skill".

Confidence orders agreement, and the ordering held at a 0.5 cut on the smaller samples below; the
eighth reading on 113 paired rows (end of this section) shows the cut is really a label split — each
offered label is flat across the cut — so read the separation that follows as the label effect it
was on those rows, not as confidence calibration. On the 75 paired offers of 2026-12-11, the 34 below 0.5 agreed 21
times and the 41 at 0.5 or above agreed 35 times (exact one-sided hypergeometric p 0.019); on the 101 paired rows of 2026-12-12 it is 32 of 51
against 43 of 50 (p 0.007), the figures the live check prints at the 0.5 cut. Those 0.5-cut figures are the same rows as a 0.6 cut by chosen
probability, not by confidence: no paired row has chosen probability equal to confidence (mean gap 0.11), and the row set {confidence < 0.5} is
exactly {chosen probability < 0.6} (51 rows), so re-reading the old sentence "at a 0.6 cut ... 43 of 50" as confidence mixed two scales. On the
confidence scale a 0.6 cut is 49 of 70 against 26 of 31 (p 0.11); by chosen probability the 2026-12-11 reading
was 37 of 52 against 19 of 23 (p 0.23) and is now 32 of 51 against 43 of 50. Above 0.7 there is one paired
row. A sweep of the same rows puts the best
separation at the 0.5 cut itself: p is 0.074 at 0.4, 0.011 at 0.45, 0.007 at 0.5, 0.074 at 0.55, 0.11 at 0.6, 0.057 at 0.65 and
0.74 at 0.7 (recomputed with the check's own `_bands`), so none of these cuts recommends moving the gate: every model answer is an
escalation, so every band is below 0.7 by construction. The band p is not the offer beating a constant: the check now prints, beside
each cut, how often a constant answer to the majority final label would agree. On the 101 paired rows that is 33 below 0.5 against the
offer's 32, and 40 at or above against 43: the offer trails the constant by one row below the cut and leads it by three above. At
the 0.7 gate cut below it the offer agrees 74 against the constant's 73, and above it 1 against 0. A caution on

Re-read 2026-12-14 (03:35Z) on the 126 paired rows now in the ledger (exact hypergeometric, the
check's own band arithmetic): by confidence 38 of 60 agree below 0.5 against 56 of 66 at or above
(p 0.005), 62 of 87 below 0.6 against 32 of 39 above (p 0.14), and 93 of 125 below 0.7 against 1 of 1
above. By chosen probability 0.5 is weaker: 20 of 31 below against 74 of 95 above (p 0.11). The
0.5 confidence separation is not era-stable: split at the 2026-12-12 criteria change it is 41 of 47
against 29 of 46 on the old text (p 0.006), but 18 of 24 against 11 of 18 on the new text (p 0.26),
and by chosen probability the new text shows no separation at all (22 of 32 against 7 of 10, p 0.67).
Re-read 2026-12-14 (16:15Z) on 135 paired rows, the same split; the check now prints each era's own
band p beside its agree count, so the pooled p=0.006 is not read as a live separation.
It also rests on the label mix, not on calibration: of the 135 paired rows, 76 are `ordinary`
offers (71 accepted), 28 `dispatch-path` (20), 16 `routine` (5), 14 `delivery-path` (2) and 1 `unclear` (1), and
within the `dispatch-path` offers no confidence cut separates agreement (8 of 12 below 0.45
against 12 of 16 above; 14 of 21 against 6 of 7 at 0.5). So a lower threshold would answer more
rows at 0.83 agreement (59 of 71 at a 0.5 cut) than the 0.73 it escalates now, but most of that
gain is the `ordinary` offer repeating itself, the new criteria text has not reproduced it, and
one paired row above 0.7 leaves the gate itself untested.
A caution on reading the number as calibration: the service's
`confidence` is not the chosen option's probability on any of the rows that carry probabilities (a row offers `dispatch-path` 0.73
at confidence 0.66, another `routine` 0.33 at 0.16), so it is a summary to validate, not a calibrated score.
Scored by Brier loss (lower is better; artifact `SITE_HOME/artifacts/commit-risk-offer-score-20261212.txt`, script
`SITE_HOME/work/system1-20261212-offer-score/measure.py`), neither is: on the 101 paired rows the `confidence` scores 0.248 and
the chosen option's probability 0.202, both worse than one global constant (0.191), and a leave-one-out per-offer constant
(always answering the offered label's usual outcome) scores 0.104. Blending the chosen probability toward that constant gets
monotonically worse as the model's weight rises (0.104 at 0, 0.124 at 0.5, 0.202 at 1). The same sign holds causally, with each
row's prior fitted only on earlier rows (0.202 model, 0.200 global prefix constant, 0.117 per-offer prefix prior, 0.129 half
blend; artifact `SITE_HOME/artifacts/commit-risk-causal-offer-score-20261212.txt`, script
`SITE_HOME/work/field-review-20261212-causal-offer/measure.py`), so the loss is not an artifact of fitting the constant on the
rows it scores. The label is still informative in rank, but how much of that is rank and how much is the common label: the mind's
final label is the model's second choice on 18 of its 26 disagreements, so top-2 contains it on 93 of 101 (recomputed here
2026-12-12: shuffled finals give a mean of 77.3 top-2 hits over 20,000 permutations, none reaching 93, one-sided p<0.0001;
the exact expectation is the same 77.3). The null matters because 14 of
those 18 rescues are the label `ordinary`, which a constant answer already gets: the implementable rule
"second choice if it is `ordinary`, else top-1" agrees 77 of 101 (null p 0.0001) against top-1's 75
(p<0.0001) and the constant's 73 (p 1.0 by construction), so rank buys 2 rows over top-1 and 4 over
the constant, not 18. Script `SITE_HOME/work/system1-20261212-rank/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-rank-20261212.txt` (the top-2 null above is not in that artifact: it was recomputed for
this passage, seed 0, finals shuffled across rows with each row keeping its own probability vector).
Re-read 2026-12-19 on all 177 paired escalation rows now in the ledger (script
`SITE_HOME/work/system1-20261219-top2/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-top2-20261219.txt`, 5,000 permutations, seed 0): the mind's final
label is the model's first choice on 118 rows, second on 33, third on 13, fourth on 10 and fifth on 3.
The mind's `unclear` is the exception: 15 of its 16 finals rank third or fourth with a median
`unclear` probability of 0.06 and only one of them was offered `unclear`, so "none of these fit" is
mostly a judgment the option list cannot express, not a low score on a listed option. Excluding
those finals, top-2 contains the mind's label on 150 of 161 (shuffled finals mean 116.5,
p<0.0001), so rank is still informative; and the implementable rule "second choice if it is
`ordinary`, else top-1" now agrees 111 of 177 against top-1's 118, losing on the 62 rows where they
differ (rule wins 23, top-1 wins 30). The 2-row gain measured on 101 rows did not hold on the wider
set, so no rule built on the second choice is justified.

Direction, not just agreement, was measured on 2026-12-13 over the same 101 paired rows (script
`SITE_HOME/work/system1-20261213-correction-direction/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-correction-direction-20261213.txt`). Ordering the labels by consequence
(`routine` < `ordinary` < `delivery-path` < `dispatch-path`, `unclear` at delivery-path level), a mind moved
11 offers safer and 14 riskier, and 76 stayed at the same risk. The later fix-or-revert outcome does not
distinguish the two: same-risk rows were followed 8 of 47 (0.17), mind-riskier 1 of 11, mind-safer 0 of 6, so
the proxy gives no evidence that either direction was the better call and none that the offer was calibrated
against consequence. What the gate would decide, if lowered, is likewise balanced: at 0.5 it would decide 50
rows containing 3 under-calls and 3 over-calls, at 0.6 31 rows with 2 and 3, at 0.65 15 rows with 0 and 1.
The gate is not the lever the direction data points at; the offer's own label order is.
The later fix-or-revert outcome
does not follow confidence either: 6 of 35 scored model rows were followed, 1 of 10 at confidence 0.3-0.5. The outcome follows the settled
label instead: of the 373 scored escalation rows, a mind-settled `ordinary` was followed 4 of 48, `dispatch-path` 2 of 9, and unsettled rows
28 of 312 (re-read 2026-12-12 20:35Z from the ledger). A threshold calibrated on mind agreement would calibrate the offer against a mind,
not against a measured consequence; the
outcome table is in `system1_savings`' `rules.outcomes` block, keyed `source:label`.

The criteria text was then measured, not guessed. On 2026-12-12 the 19 paired rows that offered `routine` or
`delivery-path` were replayed twice with the same state: the offer repeated itself on 18 of 19 rows (16 exactly
as recorded), so the weak offers are stable, not noise. Two candidate texts were run over the same rows. The
kept text says `routine` is every path under docs, tests or checks (or a static baseline or config), that
`delivery-path` is the behaviour and not a view or report of it, and that `ordinary` is product code outside
those. It agreed with the mind's final label on 8 of 19 rows against 3 for the old text (6 moved toward the
mind, 1 away). It also raised the confidence of several overrides: `routine` is now offered at 0.85-1.0 on
rows a mind called `ordinary`, so those offers would clear 0.7 and be wrong with high confidence, which is
what a threshold calibration needs to see. The artifacts are in `SITE_HOME/artifacts/commit-risk-*-20261212.json`.
Split by criteria-text era on the live ledger (2026-12-13; script
`SITE_HOME/work/system1-20261213-pairing-era/era_split.py`, artifact
`SITE_HOME/artifacts/commit-risk-pairing-era-20261213.txt`), the pooled routine 3/13 and
delivery-path 1/10 agreements are entirely the old text: all 93 old-text escalation rows are paired,
and minds overrode 9 of 13 old `routine` offers and 5 of 10 old `delivery-path` offers to `ordinary`.
Under the 2026-12-12 text, 8 rows are paired and none offered `routine` or `delivery-path` (ordinary
4/5, dispatch-path 1/3), with 8 more unpaired. So the over-call has not recurred in paired rows, but
there is no new-text routine/delivery pairing to confirm the fix either; the text change stays
unproven on live rows, and no threshold move follows from it.
How much of that over-call a rule could recover was read on 2026-12-12 over the 101 paired rows (script
`SITE_HOME/work/system1-20261212-offer-cut/variants.py`, artifact
`SITE_HOME/artifacts/commit-risk-offer-overcall-20261212.txt`). Of the 23 rows that offered `routine` or
`delivery-path`, a mind settled only 5 as offered (4 `routine`, 1 `delivery-path`) and 14 as `ordinary`, and every one
of those offers sat at confidence 0.16-0.64, below the 0.7 gate: they escalated, so no wrong decision was made, only
a mind turn. Rewriting those offers to `ordinary` agrees 85 of 101, against the raw offer's 75 and the constant's 73.
A restricted argmax over `ordinary`, `dispatch-path` and `unclear` agrees 84, and leave-one-out gives the same 84
with the same three labels chosen in all 101 fits, so that subset is stable rather than lucky. The gain is smaller
than it reads, though: on the 23 rows the rewrite wins 14 and loses 4 (exact sign test p 0.031), while rewriting the
same number of rows to `ordinary` at random reaches the same net with p 0.145. Most of the 10 rows is the minds'
general bias to answer `ordinary`, not a mechanism the label subset found. The rule also is not free: it breaks the
9 rows where a mind did confirm a `routine` or `delivery-path` offer or moved it to `dispatch-path` or `unclear`, such
as `routine` 0.50 on a checks commit and `delivery-path` 0.56 on the ci fold. So the over-call is real and mostly
escalates by design, a post-rule would buy about ten agreements with a four-row loss, and the criteria text remains
the better lever: the rule is recorded, not wired.
Two baselines read the same 85 against weaker comparisons, and neither is a rung. The 85 is what a
per-offer majority predicts: taking, for each offered label, the final label other rows with that offer
most often got (leave-one-out) also agrees 85 of 101, and a causal version that only reads earlier rows
agrees 79 against the raw offer's 75 (first half 38 against 37, second half 41 against 38). The relabel
rule is therefore the same answer as "the offered label is usually not the mind's label", not a
mechanism of its own. Weighted by consequence it is nearly neutral: multiplying each row's label by that
label's measured fix-or-revert rate over the ledger (`dispatch-path` 0.286, `ordinary` 0.141,
`delivery-path` 0.139, `routine` 0.116) gives an expected follow mass of 16.70 for the raw offer and
17.03 for the rewrite over 101 rows. Its agreement gain is also not above a label-shuffled null
(observed 10, null mean 15.6, one-sided p 0.99), because most of any rule's score is the majority label;
only the paired sign test on the 18 rows it changes (14 wins, 4 losses, p 0.015) speaks for it, and that
is the same weak evidence the passage above already records. Script
`SITE_HOME/work/system1-20261212-relabel-cost/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-relabel-cost-20261212.txt`.
A deterministic subject/path cut does not separate them either (2026-12-12 21:50Z, script
`SITE_HOME/work/system1-20261212-subject-cut/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-subject-cut-20261212.txt`): confirmed, `ordinary` and other-final rows are
all mixed-path commits with overlapping top directories (`rust`, `checks`, `tests` appear on both sides), and no
single path or top directory appears in two or more confirmed rows and no re-labelled row. Identical shapes sit on
both sides — a one-file `code-health-baseline.json` `routine` offer was confirmed at 0.37 and two identical-shape
offers were re-labelled `ordinary` at 0.52 and 0.39 — so the split is the model's reading of the diff, not a path
lookup a System 0 rule could carry. The only one-sided features are absence features (`src` in 7 re-labelled rows,
`.gitignore` in 4, none confirmed), which describe the residual mix rather than separate the confirmed five.

The threshold itself was then read against the paired labels, split by criteria text (2026-12-12; script kept
at `SITE_HOME/work/system1-20261212-signal/measure.py`, so the table can be re-run). At that reading every post-cutoff
escalation with an offer was paired (101 rows: 75 agree, 47.4 expected by chance, p<0.001; a constant
`ordinary` would agree 73, 0.73); three newer new-text rows have since escalated unpaired, so the live
check now reads 101 paired of 104 with offers. By `confidence` on the 93 old-text pairs: a 0.4 cut would decide 64 and be
wrong 12 (0.81 agree), 0.5 decides 47 and is wrong 6 (0.87), 0.6 decides 28 and is wrong 4 (0.86), and 0.7
decides 1 and is wrong 0. Against a constant `ordinary` on the same rows the offer is ahead at every cut
(wrong 14, 8, 5 and 1), but only by 2, 2, 1 and 1 rows: the ordering is real and the offer's edge over always
naming the common label is small. The eight rows on the new text are too few to read. So the ordering does reach
0.5-0.6, and the per-offer split says where the offer is weak: offered `ordinary` 57 of 60 agree,
`dispatch-path` 13 of 17, `routine` 3 of 13 and `delivery-path` 1 of 10. The six errors a 0.5 cut admits are
five over-called `routine` or `delivery-path` offers on commits a mind called `ordinary` (two `routine`
code-health/role-view rows, `routine` 0.62 on the Inkling retire, `delivery-path` 0.64 on the rust retire and
0.56 on the ci fold) and one `dispatch-path` 0.64 on `audio_hint`. None changes dispatch, delivery or
locking, which is the failure a lower gate would make cheap; but six wrong of 47 is not zero, and a gate move
needs the disagreements to cluster at the gate, not merely a good rate below it. 0.7 stays, and the reading
is recorded here rather than acted on.

One more measured fact: the threshold gates the service's `confidence`, which is below the chosen option's
probability on every row that carries both (101 today, mean 0.48 against 0.58). Gating at 0.7 on the chosen
probability instead would have decided 22 paired rows rather than 1, agreeing with a mind 18 times against
57 of 79 below (one-sided p 0.266, no accuracy gain measured). No gate change was made on that evidence.

The check also reports the chosen option's own probability beside `confidence`, because the two
scales disagree and a high-probability override is invisible in a confidence line that tops out at 0.73.
Measured 2026-12-12 on the 101 paired rows: by chosen probability at the 0.5 cut, 17 of 28 below
agree and 58 of 73 at or above (one-sided p 0.049). Twenty-six overrides sit at chosen probabilities from
0.33 to 0.73, including seven at or above 0.6 (offered `ordinary` 0.73, `dispatch-path` 0.71, `delivery-path` 0.71 and 0.65,
`routine` 0.70, 0.68 and 0.62; the minds answered `ordinary` on five, `routine` on one and `unclear` on one). The per-offer line shows
the span for each offer: `ordinary` 57 of 60 at chosen 0.34-0.75, `dispatch-path` 13 of 17 at 0.40-0.75,
`routine` 3 of 13 at 0.33-0.70, `delivery-path` 1 of 10 at 0.34-0.71. This is the high-confidence
disagreement a threshold calibration needs, but it argues about the criteria text and the probability
gate, not about moving 0.7 on confidence: the gate still reads confidence, and 26 overrides is a small
sample.
The check also splits each band at the gate itself, 0.7, because a 0.5 cut is a reading
cut chosen to keep both bands populated while 0.7 is where a score would start deciding.
On today's pairs, by chosen probability, 18 of 22 at 0.7 or above agree and 57 of 79
below (one-sided p 0.266), and by confidence 1 of 1 above agrees and 74 of 100 below
(p 0.743). So the ordering at 0.5 does not survive to the gate: the rows a probability
gate would decide agree no better than the ones it would still escalate, and the sample
above 0.7 is 22 rows (1 by confidence). That is evidence against gating on probability
at 0.7 as much as it is against 0.7 on confidence; neither moves on it.

The new text first ran in release 385ae1456 (delivered 2026-12-12T03:50:51Z), so a paired escalation can now come
from either text and pooling them would mix two questions. The check splits paired rows at that delivery time and
prints `paired by offer text`, with each side's still-unpaired count beside it so "no row yet" reads differently
from "rows waiting for a mind". First reading at 2026-12-12 09:54Z: old 56 of 75 agree, new text 0 of 0. In the
13 model-path rows after that delivery, 1 escalated (0.08) against 34 of 79 (0.43) in the 2.5 days before
(one-sided Fisher p 0.015). That is a short window with no paired outcome yet, so it is a reason to keep
measuring, not a calibration: the minds' agreement on the new text's offers is still unmeasured.
Second reading at 10:22Z, after a mind settled the two post-change escalations: old 56 of 75 agree (18 unpaired),
new text 1 of 2 agree (0 unpaired). The two: `815b83b78` (revive resets a killed failure report) was offered
`dispatch-path` at 0.68 and settled `dispatch-path`; `f32528167` (docs plus a docstring-only edit of
`producers.py`) was offered `dispatch-path` at 0.25 and settled `routine`, because no code behavior changed.
Two rows is a first sample, not calibration.
Third reading at 10:50Z after three more of the 18 old-text unpaired rows were settled: old 59 of 78 agree
(15 unpaired), new text 1 of 2. `85b79177f` (system1_savings and wake_gate_log) offered `dispatch-path` at
0.69 and `354a2c48f` (work_boundary failure-exit classification) offered `dispatch-path` at 0.31, both settled
`dispatch-path`; `3455fb414` (only code-health-baseline.json) offered `routine` at 0.37 and settled `routine`.
Fourth reading at 11:00Z, when every post-cutoff escalation had been paired: old 70 of 93 agree (0 unpaired), new text 1 of 2.
Fifth reading at 17:48Z, after pairing the three rows that had since escalated: old 70 of 93 agree (0 unpaired),
new text 5 of 7 agree (0 unpaired) — `7894b1ef6` (`ordinary` 0.34, audio-hint pin chaining) and `053f72e6a`
(`ordinary` 0.65, codex-review character ceiling) agreed, and `8247fc482` (`ordinary` 0.66, the staged line-cap
gate over checks/tests/tools/docs) was settled `routine`, the same over-called-ordinary-on-a-routine-shaped-commit
error in reverse. Sixth reading at 20:46Z, after pairing one more row: old 70 of 93 agree (0 unpaired),
new text 5 of 8 (2 unpaired). Overall 75 of 101 paired rows agree where a constant `ordinary` agrees 73 (0.72), so the offer is still only
2 rows ahead of the constant: the `ordinary` offer is reliable (57 of 60) and the `routine`/`delivery-path` offers are not (3 of 13, 1 of 10).
Seventh reading at 2026-12-13 05:40Z, after a mind settled the twelve aged unpaired rows (1.5-11 h old): 113 paired rows,
87 agree with the offer (51.6 expected by chance, one-sided p<0.001), where a constant `ordinary` agrees 79 (0.70). By
confidence: below 0.5 agree 36 of 55, at or above 51 of 58 (+0.225, permutation p 0.0043; excluding this wake's twelve
pairings +0.233, p 0.0071). That ordering is new: it is the first paired sample where the offer separates at the 0.5
reading cut, and it holds at a 0.3 cut (+0.390, p 0.0033) but not at 0.6 (p 0.12). It still does not reach the gate:
0.7 has one row above it (p 0.77), so 0.7 stays. Reasons for each label and the analysis script are in
`SITE_HOME/artifacts/system1-20261213-wake1797140105322872211/`. Eighth reading at 07:34Z on the same
113 paired rows, split by the label the model offered instead of by confidence: the `ordinary` and
`dispatch-path` offers keep 81 of 88 (0.92), while every other offer — `routine`, `delivery-path`
and the single `unclear` offer kept — keeps 6 of 25 (0.24). By confidence band each label is flat
(`ordinary` 23 of 25 below 0.5 and 40 of 41 at or above, `routine` 2 of 9 and 1 of 4,
`delivery-path` 2 of 9 and 0 of 2; `dispatch-path` is the exception in level but flat too, 9 of 12
and 9 of 10). So the confidence cut is not what separates the
reliable offers: offered `routine` and `delivery-path` are over-offered on commits a mind reads as
`ordinary`, and the threshold alone would admit exactly those at a high score. That is a reason to
calibrate per label rather than to lower 0.7 globally; 0.7 stays.

Ninth reading at 07:55Z, asking whether the label split matters for consequences rather than only
for agreement. The fix-or-revert outcome on the 69 scored escalation rows that carried an offer
(script `SITE_HOME/work/system1-20261213-per-label/measure.py`, artifact
`SITE_HOME/artifacts/commit-risk-per-label-20261213.txt`) does not follow the offer: `ordinary` 4 of 41
followed (0.10), `routine` 2 of 11 (0.18), `dispatch-path` 2 of 9 (0.22), `delivery-path` 0 of 7.
The `ordinary`+`dispatch-path` offers against the rest is a difference of -0.04 in followed rate
(two-sided label-shuffled permutation p 0.70), and stratified by changed-path count the
Mantel-Haenszel z is 0.24 in the live report (`rules.offer_strata`, bucketed at eight paths
and above) and 0.94 in the offline script above, which buckets at five — the same 69 rows,
two bucketings, and neither separates the labels. The proxy is also a worse forecast
of the offer than a constant: Brier 0.113 for the base rate against 0.302 for `1 - confidence`,
0.220 for `1 -` the chosen probability and 0.123 for a leave-one-out per-offer constant. So the
per-label split is a real agreement finding with no measured consequence yet, on a small
scored sample: a per-label gate would need an outcome that separates the labels, and none does.
The per-offer agreement split by criteria text: all 93 old-text pairs carry the `routine` (3 of 13)
and `delivery-path` (1 of 10) over-calls, while the 20 paired new-text rows offer only `ordinary`
(10 of 11), `dispatch-path` (6 of 8) and `delivery-path` (1 of 1, agreed), with 4 still unpaired.

Ninth reading is followed by a tenth at 13:11Z, after a mind read the diffs of the thirteen then-unpaired
new-text escalations and paired all of them: 126 paired rows, 94 agree with the offer (57.1 expected by chance,
one-sided p<0.001), where a constant `ordinary` agrees 89 (0.71). By offer text: old 70 of 93 agree, new text
24 of 33 agree (0 unpaired on either side). By offered label the new pairs move `ordinary` to 69 of 72 and
`dispatch-path` to 18 of 26, and add `routine` 4 of 15 overall; the disagreements among the thirteen are the
model calling a codex probe-timing, a CI concurrency change, a yielding disposition-clear and a budget-producer
pending-expiry `dispatch-path`/`delivery-path` where the diffs change no wake admission, scheduling, locking or
delivery behaviour, so they settle `ordinary` (and, for the CI queueing commit, `routine`). The per-label pattern
from the ninth reading holds on the larger sample; 0.7 stays, and no path rule is added: the replay still reads
549 decided rows, 4 candidates, all excluded.

Log: `.mishe-tauftauf/decision-log/commit-risk.jsonl`, one row per answered commit. A commit the service did not answer is not recorded, so a later
pass asks again. Dated replay counts from earlier passes are in this file's git history (`git log -- docs/decision-rungs.md`). They are evidence, not
current rules.

`checks/system1-rung-candidates.py --repo . --home SITE` reads the decided model rows and their changed paths from Git. It proposes an exact-path rule
when an uncovered path occurs in at least three rows and every model answer chose the same label. For each proposal, it applies the production path
decision to the full changed path set in those commits. “Newly settled” counts decisions that match the historical model label, and “disagreements”
counts decisions that choose a different label. Commits covered by a current subject rule are excluded from both counts. Co-changes can leave all
votes unresolved if another file still lacks a rule or has a conflicting label.

The check reads one more input that a path rule itself cannot see: the diff shape. For each candidate it counts the votes touching that path whose
diff removed lines in that same path (or whose diff for it cannot be read), and excludes the candidate when any exist, because the same rule
would also label a future removal. A removal in another file of the same commit does not exclude: the rule decides by path, and the shape is read
per path (`non_additive_votes` in the check). This is the line-count reason below, decided by code instead of re-judged each wake.
Re-run 2026-12-18 20:42Z on the 4,963-row ledger: 644 decided model rows over 502 paths, 16 uncovered
single-label candidates at three or more votes, all 16 excluded — 13 have a non-additive diff vote,
four a below-threshold proposal conflict (`.github/workflows/ci.yml`, `tools/audio_hint.py`,
`rust/mishe-role-view/Cargo.lock`, `rust/mishe-records/src/lib.rs`), and `commit_risk.py` also has
escape refusals. 0 survive, so no path rule was added. Only `tools/audio_hint.py` had unanimous
votes (3 of 3 `ordinary`) and it is excluded by its one conflicting proposal and two non-additive
diffs. On 2026-12-12 two exact files did pass this bar and became rules (`retention_text.py`,
`tools/fleet_view.py`); that reading is in this page's git history.
Lowering the vote threshold does not help either. Re-measured 2026-12-15 on the
4,264-row ledger, after two unanimous votes the third agreed 126 of 143 times
(0.88; 493 of 535 over every unanimous prefix), but a shuffle null of labels
within each path's sequence gives p 0.83, so that agreement is the paths' label
mix, not evidence for a two-vote bar. The default stays three rows. The other
stronger basis measured the same day also carries nothing: on paths with at least
two votes and more than one label, same-path vote pairs whose hunks overlap agreed
295 of 482 times (0.612) against 3,533 of 6,478 disjoint pairs (0.545), an effect
of 0.067 that a within-path label shuffle reproduces with p 0.20, so hunk overlap
does not predict agreement either; no basis replaces the three unanimous,
additive, unconflicted votes.
Two readings bound what those exclusions mean, without removing them. On diff shape
(artifact `SITE_HOME/artifacts/commit-risk-diff-shape-20261215.txt`, scripts
`SITE_HOME/work/system1-wake-20261215/diff_shape_outcome.py` and `permute.py`): a commit that deletes
lines is followed 366 of 3,243 (0.113) against 79 of 829 (0.095) for purely additive diffs, but
stratified by changed-path count the Mantel-Haenszel z is 0.53 and a within-stratum permutation
(2,000 shuffles, seed 0) gives p 0.65, so the non-additive exclusion is a structural caution — a
path rule would also label a future removal — not an observed worse outcome. On the settled split
(artifact `SITE_HOME/artifacts/commit-risk-settled-split-20261215.txt`, script
`SITE_HOME/work/system1-wake-20261215/settled_rows.py`): among the 561 scored rows the model decided,
the 303 that today's rules would also settle are followed 46 (0.152) against 27 of 255 (0.106) still
residual (3 unread), z 2.88 stratified by path count, so the rules' share of the model's rows is not
easier-than-average work and adding rules would not be buying easy commits. Both readings use the
same-path fix/revert proxy, which measures follow-up, not label correctness.
The residual inventory (script `SITE_HOME/work/system1-20261218-unruled/inventory.py`, re-run
2026-12-18 20:47Z) names what the model's residual is made of: 639 of the 4,963 rows stay residual, and
the unruled files carrying most of them split across classes rather than agreeing — `producers.py` 15
ordinary and 9 dispatch-path on the 26 rows where it is the only unruled path, `runtime_cli.py` 13
ordinary and 8 delivery-path on 24, `units.py` 16 ordinary with 3 dispatch and 3 delivery on 22,
`signal_store.py` 6 ordinary and 5 dispatch-path. No unruled file with six or more sole rows has one
class on four rows in five, so none of them is a candidate at all. `budget_producer.py` came closest
(14 ordinary to 2 dispatch-path on its 16 sole rows) and still fails the bar: its votes are not
unanimous. Its counts come from mind final labels, so they show where minds agree, not what the model
decided; the candidate check above reads only decided model rows.

The same run ends with an `escalations replayed` line: how many historical escalations today's
path rules would now settle (a rule added after the commit was escalated), how many of those
scored rows had a later fix or revert on the same paths, how many are still residual with the
same followed count for them, and how many of the rows a mind paired with a final label agree
with the model's offer. This is the rule rung's delayed saving, which the candidate pass cannot see
because escalation rows carry no model label, plus the same paired-agreement count the evidence check
reports.

Read 2026-12-18 20:42Z on the 4,963-row ledger: 211 now settled by today's rules (35 of 211 scored
followed, 0.166), 275 still residual (24 of 250 scored followed, 0.096), and 116 of 174 mind-paired
rows agreeing with the offer. Settled rows are followed by a later fix or revert more often than
residual ones — z 2.24, one-sided Fisher p 0.018 — the same direction as the first reading of this
line (0.16 against 0.05) and weaker than the 2026-12-13 one (z 3.67). Read the gap as a caution, not
a reason to add rules: the escalations today's rules settle were followed more often than the ones
still left to a mind, so a rule that settles a residual row takes the harder-looking cases, and its
candidate audit (flips, escape refusals, non-additive diffs) still decides each one.

The settled figure is not a fixed property of the ledger. Replaying the same rows against today's rule
tables gives a different count than a replay on an older ledger, because exact path rules added since
then now settle rows that escalated before those rules existed. A reading of this line is a reading of
today's rule set against today's ledger; the dated counts behind each reading are in this page's git
history, and they are not comparable with each other row for row.

The gap is not just unequal churn, though churn is part of the mechanism it is read through. On 381
scored escalation rows aged 72 h (2026-12-13), settled rows average 31.9 later commits touching their
paths within the window against 14.5 for residual rows (five-churn-decile permutation p 0.0005, 2,000
shuffles), and the any-commit control is near-saturated in both groups (0.956 settled, 0.887
residual), so a settled row had more chances for a fix subject to match. Stratified by churn quintile
x changed-path count the Mantel-Haenszel z is 4.18 (permutation p 0.001, 2,000 shuffles) against the
raw 3.45, so the gap survives the churn strata with its sign and roughly its size. What the strata
cannot remove: settlement is exactly "a path rule covers this path set", so a settled row's paths are,
by construction, paths the rules already cover, and no residual row shares its exact path set. The gap
is evidence that the escalations left to minds are the ones on less-covered, less-churned paths; it
does not yet show that a rule would have judged those commits better.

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

Escalations contribute no votes. A merge is read with `-m`, the diff against each parent, and its path set is the union: each
parent's diff is what that side of the merge introduced. The first-parent diff alone can be empty, so reading only it would leave
a merge with no evidence. The outcome measure reads the same git log, so a merge's fix-or-revert outcome is paired on the same
union rather than staying unscored. A missing commit from a decided model row makes the replay UNKNOWN. Replay counts from each pass are in
`git log -- docs/decision-rungs.md`, not here. Candidate votes alone are not proof that a
rule is safe: they read only decided model rows. When a candidate exists, the
check also replays every ledger row with that proposed rule, using one git log
for all changed paths. It reports System 0 labels the rule would flip (including
a path rule overriding a subject rule), escalations the rule would newly settle,
and System 0 rows whose recorded label is stale under today's rules. A commit
rewound out of every ref by a rollback is still read by SHA for that audit when
its Git object exists; a malformed row, an unreadable object or a missing commit
makes the result UNKNOWN. A stale row is not a flip, but a stale row on the candidate's path is not a clean audit
either: it means the ledger's recorded System 0 label for a commit that touched that path no longer matches
today's rules, so the row cannot certify a new rule for it. The check therefore excludes a candidate whose
replay shows a stale row touching its path and names the reason (`EXCLUDED: stale System 0 rows`), the same
way it excludes escape refusals, below-threshold proposal conflicts and non-additive diffs. The count is
scoped to the path on purpose: `record_new` never reclassifies a SHA, so every rule addition strands the rows
that rule now relabels, and a ledger-wide veto would be absorbing. On 2026-12-18 nine stale rows (five
`telegram-bot-alive`, three `units-after-trip`, one `voice-clone-ready`, recorded `routine` before their exact
rules) touched none of the fifteen candidate paths, yet excluded all fifteen; the check now reports them as
`N stale System 0 row(s) touch no candidate path and do not exclude one`. Do not add a rule while the flip or
missing count is nonzero.

The stale rows are kept, not relabelled. A row is the ledger's record of what the rule table said when the
decision was taken, and the ledger is append-only evidence: `record` only appends, `record_final_label`
rewrites a row only to pair a mind's answer with a model proposal, refusing a conflicting label rather than
overwriting one, and a later independent read is added beside that pairing as `independent_label` by
`record_independent_read`, never over it. Today's label for a stale row is recovered on demand by replaying the row's commit against
`RULES`, which is what the check does. A rewrite would trade that recoverable history for a number that reads
zero. The stale count is instead reported every time the check runs, so it cannot grow unnoticed.

Left with the model. Some candidates stay without a rule for structural reasons, not for lack of a vote. `src/mishe_tauftauf/commit_risk.py` is the
classifier itself, and its replay includes escape refusals. `.github/workflows/ci.yml` can gate delivery (`delivery.py` waits on the `CI` workflow),
and its votes include commits that removed lines, which a path rule cannot see. The check excludes a candidate that carries an escape refusal, a
below-threshold proposal that conflicts with its label, or a commit that removed lines (or whose diff it cannot read), and names the SHAs. A candidate
whose path is no longer in the HEAD tree is skipped, because it cannot receive future commits. Two-vote paths whose replay settles at most one or two
escalations stay with the model until a stronger reason appears, since a wrong rule would hide a change for a small saving. The live candidate list is
the check's report, not this page.

## Retired System 1 entries

### DM triage

The System 1 question `dm-triage-class` was removed on 2026-11-18 for three measured reasons:

- No consumer. Nothing in `src/`, `tests/`, `tools/`, `checks/` or `docs/` read its answer.
- No outcome. Two attribution proxies failed (the containing wake's result; a message-level join over 301 rows). The message-level join inverted the
  classes, because naming a path reports on it as often as it requests work. `outcome` stayed null, so 0.70 was never calibrated.
- Cost without benefit: 80 provider calls in 24 h, one per residual DM, on the critical path before the wake engine started.

Its System 0 successor was retired too, on 2026-12-11. The pass classified machine-addressed mail (a bracketed record tag, the fixed OnFailure
sentence `failure.report` writes) into `decision-log/dm-triage.jsonl` at the wake mail seam. Nothing read the rows for dispatch, and the 1,206
System 0 rows written from 2026-11-18 to 2026-12-11 all say `action`: a class the mind already sees in the dossier's unread list, so the row added no
decision. The historical rows stay in the site log as evidence; the code, its wake-seam call and its tests were deleted.

Do not re-add the model or the pass without an outcome that separates "the recipient had to act" from "the recipient knew something", and a consumer
of the answer.

### Per-start wake-needed gate

The wake gate once asked a System 1 model on every wake start whether the wake had owed work. Measured 2026-11-16: `owed-work` precision was 43%
against an always-wake base rate of 41%. The per-start call was removed. New rows in `decision-log/wake-gate.jsonl` keep `decision: null`. The System
0 `same_dossier_as_last` verdict (the dossier is the context packet a wake is handed, see [How a mind chooses](how-a-mind-chooses.md)) is the only
gate signal. `wake-gate-live.jsonl` has no producer. The live-outcomes check
(`checks/system1-live-outcomes.py --check shadow`) counts the decided starts before the
removal; since 2026-12-16 a count met only by rows older than 24 h reads `RETIRED`, not
`DONE`, because the producer that wrote them was retired that day and writes nothing live —
the milestone was met then, and proves nothing answers now.

The same file carries `blocked` rows, which are not gate decisions: a start that ran but was
sent back because it reused the key of another role's dispatch still open to reconcile writes one with the blocking
role as `owner` (since 2026-12-12 an open record no longer bars every
other role; it bars only its own role's next dispatch and any reuse of its
key). The `blocked-starts` signal counts them per owner (see
[the built-in signals](reference-signals.md)); they show the peer starts a key clash cost, not evidence for or against gating.

Gating signal and inbox wakes was measured and closed on 2026-11-19. Over 1,611 clean yielded starts, 170 of 562 signal wakes changed (30.2%), and no
subgroup had both a near-zero changed rate and useful volume. `same_dossier_as_last` is true on 0 signal wakes. Intention wakes are the only class
where a repeated dossier discriminates (3/50 changed), but a blanket skip loses productive rechecks, so they stay ungated too. Reopen only with a
pre-wake field that leaves a skip-eligible subgroup with a near-zero changed rate and non-trivial volume, or a corrected rule that neither relies on
same-dossier for signal wakes nor loses productive changed wakes.

A run-length rule is not gated. A wake whose dossier is unchanged for a second, third or later consecutive time still changes or blocks at a
rate that does not fall as the run grows, and that rate is far from near-zero, while a wake whose dossier differs changes much more often
(`decision-log/wake-gate.jsonl`, `unchanged_runs` in `system1-savings`). The measurement stays in the savings report so a future rule can be
judged against it.

The rate must be read over settled wakes only. Unsettled deep repeats (end row missing, or engine never settled) count as losses although no
settled wake could have done work. Over settled wakes the deep band is much higher than the pooled figure: a deep run is not a near-zero-loss
population. The report keeps `bands` and a `settled_runs` split by trigger class, by the intentions the wake carried (`by_reason`: `again_only`,
`idle_only`, `both`, `other`) and by role, each with a `..._recent` twin over the last 7 days, so a later rule is judged on settled wakes and on
one class, never on a pooled count that mixes unsettled ends into the loss.

The skip bands and the deep split read two different populations, and the latest readings must be read that way.
`bands` keeps only a start whose `same_dossier_as_last` is true (the previous wake of the role yielded
`verified`), because that is the population a skip rule would act on. `settled_runs` keeps every deep run of
an unchanged dossier, whether or not the previous wake verified, because a run-length rule acts on the run.
On the 2026-12-12 ledger the difference is large, not a rounding: of 123 deep starts inside the 3 h idle
escape, 58 carry the verified predecessor (5 changed, 0.09; one more never settled) and 64 do not (16
settled, 14 changed, 0.88; 48 unsettled). So the deep band is not near zero on either reading: 0.09 for the skip-eligible
question, and 19 of 74 settled (0.26, upper bound 0.35) for the whole run, which is not below the
0.311 verified-predecessor baseline (one-sided p 0.19). The earlier sentence that the deep band is
"much higher than the pooled figure" holds only for the second, and quoting one as the run-length
rate would misstate the other. A future rule is judged on which question it asks: the skip
population for "may this wake be skipped", the whole run for "has this run gone stale".

The reason split is the one that changes the question, not just the number. Read 2026-12-11 with the delivered code (`system1-savings`), the
`run6+` band was `again_only` 7 of 24 changed (0.29), `idle_only` 4 of 23 (0.17), `both` 8 of 25 (0.32), `other` 0 of 2, and the 7-day window held
only five settled deep wakes, all changed. A deep `again` repeat is a timer re-firing on work that was already owed; a deep idle repeat is a role
with nothing owed waking itself. Neither class is near zero, so neither justifies a skip, and a split that pooled them could show a low rate from
one class while the other was productive.

The same split by role shows why the pool is misleading: a role whose plate (its open work, as
kept on its wall) is empty keeps re-waking on an unchanged dossier and yields
`verified`, while a role with open work changes or blocks. `settled_runs.by_role` holds the lifetime per-role split and `by_role_recent` the
same split over the last 7 days, so any future rule is judged per role and on recent rows, never on a pooled rate.

The split is also unstable over time, so an old row is not a current rate. `by_role_recent` is that dated split, computed by the report itself
instead of by hand. Read 2026-12-11 from the delivered code against the live ledger: the deep band (`run6+`) has 74 settled wakes, 19 changed or
blocked (0.257), and 47 ended rows that never settled (44 `unknown`, 2 `failed`, one start with no end row), excluded from the rate. By role it is
`witness` 4 of 4, `senses` 2 of 2 and `docs` 2 of 2, `rust-plan` 6 of 8, `network` 4 of 8, `pub` 1 of 17, and `operator` 0 of 28, `steward` 0 of 4,
`system1` 0 of 1. Only `witness` and `rust-plan` have settled deep wakes in the last 7 days (all changed); `operator`'s 28 zero-change wakes are
older. A rule that read the pooled 0.257, or a role's lifetime 0.0, as a stable skip rate would be reading a composition that has already changed,
and a rule that read only the recent 1.0 would be reading five wakes. No rule: the recent deep population is too small, and the only near-zero
per-role rates are old rows of roles whose recent wakes are all productive.
Re-read 2026-12-12 22:07Z on the whole ledger (15,352 starts), settled ends only
(`SITE_HOME/work/system1-20261212-deep-runs/measure.py`, artifact
`SITE_HOME/artifacts/wake-deep-runs-20261212.txt`): over skip-eligible same-dossier wakes (the 3 h
idle escape already applied) run 2 is 28 of 229 changed or blocked (0.12), run 3 13 of 98 (0.13),
run 4 6 of 49 (0.12), run 5 3 of 23 (0.13) and run 6+ 5 of 58 (0.09, exact one-sided 95% upper
bound 0.17). A script that counted every settled run, without the report's 3 h escape, reads
0.37, 0.31, 0.30, 0.33 and 0.26 instead: most repeats follow a `verified` wake, which is itself less
likely to be followed by a change, so a pooled run band mixes up to four different compositions
and cannot answer a run-length question. Within the eligible population the rate is flat from
run 2 to run 5 (0.12-0.13) and does not fall with the run. The deep band's 0.09 does not separate
from the eligible shallow bands either (0.125 over 399; one-sided exact p 0.25): it is below the
verified-predecessor baseline of a different-dossier wake (0.311, p < 0.001), but that baseline
answers a different question, so it is not evidence for a run-length cut. Its bound 0.17 is not
near zero, and the 58 wakes are `operator` 0 of 27, `pub` 1 of 17, and 4 of 14 spread over six
roles, so one role's old quiet run would not be a skip rate.
The one sharp split the ledger does show is not a dossier rule: a same-dossier wake
whose role's previous wake yielded `verified` changes or blocks 55 of 462 times (0.12), against
2,151 of 6,908 (0.31) for a verified-preceding wake whose dossier differs. The `verified`
predecessor is the discriminator: after a `changed` wake the next wake changes 0.66, after
`blocked` 0.75. Splitting the verified same-dossier group by idle gap does not find a dead band:
under 2 h it is 34 of 287 (0.12) and 2-6 h 21 of 175 (0.12), but only 13 different-dossier wakes
followed a verified one 6-12 h later (6 changed, 0.46), so the long-gap side is too small to read.
`same_dossier_as_last` already requires that `verified` predecessor, so this is the existing
System 0 verdict's measured value, not a new rule: it is a third of the base rate, and still not
near zero.

Re-read 2026-12-23 18:22Z over all 21,294 starts in the ledger (`work/system1-20261223-same-dossier/measure.py`
under the site home): 565 same-dossier starts (2.7%), of which 76 changed, 460 verified,
5 blocked and 18 kept no result (6 with no end row). The older half reads 402 same-dossier
starts with 36 changed (0.09), the newer half 163 with 40 changed (0.24): the changed share
has risen as the population shrank, so the old quiet figure is not a current skip rate and
the 2.7% volume is small. The savings report over the last 24 h agrees in kind: 14 settled
skip-eligible wakes changed at 0.21, against 0.42 for all wakes, so the same-dossier set is
about half the base rate, not near zero. No rule.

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

The live budget pane (`SITE_HOME/operator/budget/budget_view.py`, looped by `budget_pane.sh`) shows the RouterAI System 1 entry's daily call cap and
spend under `SYSTEM ONE DECISION BUDGET`. It reads only `engine/budget.json` -> `routerai.decision`, which the budget producer writes from the
decision provider's config and ledger. The view computes no budget: a missing, stale or malformed row reads UNKNOWN, STALE or MALFORMED and shows no
live numbers, and it never reads or prints the provider key. `spend` is reserved decision cost from the ledger, not the shared RouterAI key balance;
no rubles conversion is claimed.

The 50-credit decision budget was superseded on 2026-12-31: the owner directed that Mishe may spend the whole RouterAI balance
(pay-as-you-go). The LLM line's `spend_limit` is `null` (no cap below the key balance) and the decision provider config's
`spend_limit` is raised to the whole-balance ceiling (1,000,000) from 50; the daily call cap (2000, sized from the per-token price)
still paces calls so a day's spend is bounded. The `decision-budget-50-rub` initiative is retired as superseded by that instruction.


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

The 0.50 `ordinary` gate has a direct before/after reading (2026-12-23 16:58Z ledger read, equal
eight-day windows ending and starting at the gate's 2026-12-15 07:05Z start): the eight days before
it held 2,107 rows with 115 escalations (5.5%) and 40 `ordinary` offers at 0.50-0.70 that escalated
(5.0/day); the eight days after held 1,473 rows with 64 escalations (4.3%), no `ordinary` offer in
that band escalated, and 32 rows the gate decided (4.0/day). That is about four mind reads per day
the gate now answers itself. The ledger classified fewer rows per day after the gate (184 against
263), so compare the escalation share and the band count, not the raw totals. The saving holds only
while the decided rows keep confirming the offer: 25 of 32 paired agree with the mind's label and
the aged band outcome is still unseparated from the 0.7 gate (see the threshold section above).

The same block also reports `outcomes`: the retained ledger's rows that already carry a later
fix-or-revert outcome, grouped by deciding source and label (`system0:dispatch-path`,
`system1:ordinary`, `escalate:dispatch-path`) and counted as `rows` with how many were `followed`.
It reads the whole ledger, not the window, because an outcome is only filled after its 72 h window
has elapsed. The source is part of the key because a label is not one rung: `dispatch-path` is
offered by a path rule and by the model, and a pooled group would mix two rungs' answers. An
escalation has no label of its own, so its group names the label a mind settled it with, or
`escalate:unsettled` while none has; the settled groups remain small (2026-12-11: `dispatch-path` 2 of 6
followed, `ordinary` 3 of 29, `routine` 1 of 1, `delivery-path` 0 of 1) against 28 of 312 unsettled,
so they are read as a growing sample, never as the rung's rate. Re-read 2026-12-14 (12:50Z) over
scored rows, `system0` is 0.140 (309 of 2,202), `system1` 0.141 (67 of 475) and `escalate` 0.094
(37 of 392).
The pooled `system1` versus `system0` score, stratified by changed-path count, is `z` -4.07 over
2,677 scored rows (`rules.rung_strata` in the live report): the model's rows were
followed *less* than a path rule's rows of the same path count. The sign holds at bucket caps of three
paths and above (`z` -3.41 at a cap of 3, -3.97 to -4.08 at caps of 4 to 10, -4.03 uncapped; recomputed
2026-12-14), weaker at a cap of 2 (`z` -1.81, where one- and two-path rows pool together), with any one
stratum dropped (-4.12 to -3.01) and within the
`ordinary` label alone (-6.35 on 574 rows), so no single stratum carries it. The raw rates above
are a composition, not a comparison: the follow rate rises with the path count (one path 0.11,
two 0.12, three to five 0.20, six or more 0.35) and the model only sees mixed-path residual
commits. So this weak fix-or-revert proxy does not show one rung's answer is better; if anything
it argues the model decides nothing a rule would decide worse, and the non-`ordinary` gate stays at 0.7.
These groups are descriptive, not confidence calibration: they do not split rows by confidence. A path-count control on `ordinary`
commits gives the same caution: excluding commits attributed to `senses`, System 0 versus System 1
stays negative across the one-, two-, and three-or-more-path strata (z -1.21; followed/rows
0/17, 5/47, 6/40 versus 0/9, 3/71, 12/101). An earlier reading of this control gave z 0.53; that
does not reproduce, and the strata printed with it (0/17, 6/52, 12/46 versus 0/9, 3/73, 13/103)
compute to z -2.56 on their own, so the positive value was wrong whichever table is used. With all
roles included the adjusted z is -3.44: role mix changes the size, not the sign. 14 scored ordinary
rows have no `Mishe-Role` trailer and remain in the unattributed group. No rung change is supported
by this comparison. The separate confidence-band comparison below asks whether follow-up rates
rise with confidence. Read 2026-12-11
over 415 aged decided rows, the decided rows below 0.85 confidence had a follow-up rate of 0.11 and
those at or above it 0.18, with `dispatch-path` separating most clearly (0.16 vs 0.37) and
`delivery-path` not at all (0.22 vs 0.18); the exact-confidence buckets hold 6 to 48 rows each, so
that gap is a weak signal and the 0.7 gate for non-`ordinary` labels stays as it is.

The strata keep the rung comparison honest but not independent: one later fix follows many earlier
commits. Measured 2026-12-19 (5,023 rows, 667 followed), those 667 rows rest on 54 later commits;
one pin-delivery fix follows 62 rows and one docs fix 52. `rules.outcome_fixes` reports that
distinct count and `rules.outcome_fix` names the largest with its row count, and a followed ledger
row carries `outcome_fix` and `outcome_fix_paths` so the match need not be recomputed.
Where the `ordinary` deficit sits: within (path count, area) strata it stays z -3.63 on 998 rows, so
area mix is not it; one file is. `tools/map_tiles.py` carries 65 of the 147 followed `system0`
`ordinary` rows, and with those rows in their own stratum the `ordinary` comparison is z -0.34
(+0.26 with them removed) against -3.98 pooled: the deficit is that file's churn history, not the
rung. `src/` `ordinary` rows are followed at the same rate on both rungs (5/67 rules, 11/144 model).
So the sign of the `ordinary` comparison is a composition of which files each rung answers, and no
threshold move follows from it.

The pooled rung z is not the evidence its size suggests, because it counts one later fix once per
row. Measured 2026-12-19 on the live ledger (`rung_strata.clusters`): resampling that same
Mantel-Haenszel z with one unit per matched fix and one per clean row (2,000 resamples, seed 0)
puts a 95% interval straddling zero around the pooled z (roughly -7 to +0.3 for a pooled z near
-3.5), with 96% of resamples negative. The exact bounds move as the ledger grows; read them from
the report. So the direction holds and the pooled z's size does not: it is not a 3.5-sigma
verdict. The report carries `clusters` (`units`, `ci95`, `share_negative`) beside the pooled z; a
gap between the two means the rows are clustered, not that the rung differs. No threshold move
follows from either. A first attempt used a sandwich variance at fixed stratum totals and read
-1.39; it understates because it ignores that the strata totals themselves vary across
resamples, so the resampling interval is the one kept.

Cumulative shares are a sanity check on the 24 h figure, not a second measurement. The commit-risk ledger since 2026-12-01 (read 2026-12-10,
1,094 rows) is 942 `system0`, 88 `system1` and 64 `escalate`:
`rule_share` 0.861. Across the full retained ledger, grouped by week, shares
are 0.43 (2026-W46, partial), 0.58, 0.73
and 0.84 (2026-W49), then 0.86 for the partial current week, so the share has been flat at about 0.85 for a week and a half and the recent
path rules settle a small tail: the class mix of incoming commits, not the rung code, sets the share. That is why the band comparison below, not the
share alone, decides a threshold.

The signal also reports, per trigger class over the trailing 24 hours,
`changed_by_trigger` and `changed_by_signal` (a wake co-firing on several
signals counts once per name). Each entry carries `changed` and `verified`
beside `yielded`, so a low rate can be read as mostly-verified rather than
wasted. The changed rate uses wakes that settled as
`yielded` with a recorded result, and is null when there are none.
`changed_rate_all` keeps the whole ended population as its denominator.
`retirement_candidates` lists signals with at least 20 ended wakes, at least 20
settled (`yielded`) wakes, and a changed rate below 15%: a flag for review,
never an auto-skip. The settled floor matches the denominator the rate divides
by: 20 ended wakes with only 7 settled can read 1/7 below 15% on noise, and
waits until the sample is real (rust-plan-progress, 2026-12-23: 20 ended, 7
settled, 1 changed, kept as a healthy liveness detector). For each flagged name,
`retirement_review` shows how many changed wakes carried another independent
wake reason, and `changed_all_cofired: true` means the signal added no changed
wake on its own. A candidate with zero changed wakes needs the same judgment,
not a vacuous pass. A ledger with no readable start reports UNKNOWN.

`trigger_trend` re-reads the same wakes per trigger class over three trailing
bands measured from now (last day, the week before it, everything older), because
a lifetime rate is a composition that can hide a changed population: on
2026-12-11 the `repo-change-system1` class of `system1` read 0.10 changed older
than a week, 0.25 the week before, and 0.72 in the last day, against one lifetime
0.31. Each band reports `ended`, `settled`, `changed` and `changed_rate`, and the
rate divides by `settled` (state `yielded` with a known result), never by `ended`:
a wake that never settled could not have done work, and pairing its rate with
`ended` would divide by the wrong sample. Read 2026-12-11 over 90 days, the
`signal` class was day 234 of 354 settled (0.66, 358 ended), week 1017 of 2204
(0.46, 2246) and older 1750 of 5167 (0.34, 5395). Bands are measured from now,
not from the newest row, so a stale ledger does not relabel old wakes as recent.

`repo_change_classes` splits settled repo-change wakes by the path class of the commit each
wake's start row recorded, not by the newest commit when the wake began: wake intervals overlap,
so the newest commit is not deterministic attribution. `code` is a commit touching a path a rung
or risk decision can depend on (the producer's code areas, minus its docs/tests/checks-only rule),
`docs` a commit of only `docs/`, `tests/` and `checks/` paths, `other` anything else. A start row
without the recorded reading (rows written before 2026-12-11), an unsettled reading, a commit
git cannot read, or repo-change readings that name two different commits is counted once under
`unattributed` with its end result, never guessed; a wake co-fired on two repo-change signals is
attributed only when they agree on one commit. With `--repo` omitted every repo-change wake is
unattributed. The `system1-savings` duty passes `--repo`, and the first start rows with the field
were written 2026-12-11 23:55Z: until those wakes settle the classes stay empty and every older
wake is unattributed. Read an empty class as UNKNOWN, not as a zero rate.
Read 2026-12-13 13:10Z on the live ledger, the split is no longer empty: 225 code wakes (155 changed, 0.70),
81 docs (67, 0.85), 2 other (2) and none unattributed.
Re-read 2026-12-14 22:15Z: code keeps that reading for the pooled population. Over the 7 days to
then, `system1-savings --repo --window-s 604800` reports 461 code wakes settled 455 with 306
changed (0.67), 176 docs settled 174 with 140 (0.80), 9 other (all changed) and 745 unattributed
(older rows without the field, 475 of 737 settled, 0.64). The pool is every repo-change wake
(`REPO_CHANGE_SIGNALS`: `repo-change`, `repo-change-pub`, `repo-change-system1`, in
`system1_savings.py`), not system1's wakes alone: over the same window the `repo-change-system1`
signal itself is 173 changed of 423 yielded (0.41; 427 ended), so the pooled code rate must not
be read as system1's rate. The producer wakes system1 only for code commits, so the docs class
is peer readers' wakes (docs, pub), not system1's.

`by_role` repeats the same split per waking role, because the pool hides them. Re-read
2026-12-14 23:53Z over the same 7 days: for code-class commits the docs role is 121 settled,
105 changed (0.868), pub 144 settled, 127 changed (0.882), and system1 206 settled, 85 changed
(0.413) against the pool's 0.673. The earlier reading "a code commit ... still does real work
on seven in ten" was the pool's number, not system1's: system1 verifies on most code wakes.
That is a reason to keep measuring, not yet to skip: the skip-eligible settled lost rate is
0.339, from 59 settled starts among 60 eligible in the window (9 eligible wakes remain
unsettled across the retained ledger).

`projected_skip` counts every ended same-dossier wake in the window, but a gate is
not allowed to skip all of them: the escapes required above force a wake when a
role has had none for three hours. `skip_eligible` and `skip_forced` apply that
escape to the same wakes, using each role's previous start in the ledger (not only
starts inside the window), and `changed_rate_skip_eligible` is the changed rate of
the wakes a gate could actually skip. A wake that would have blocked also loses work
when skipped, so `lost_rate_skip_eligible` counts changed or blocked together and is
the rate a gate should be judged against; the changed-only figure understates it.
The idle-escape projection needs the whole
ledger to know a role's real previous wake, so its eligible list spans all of it,
while the report is a trailing-24 h measurement: `skip_eligible_in_window` counts
only those eligible starts inside the window, and that is the number to read
against the window's other counts (`skip_eligible` is a lifetime figure and grows
with the ledger). `skip_forced` is likewise lifetime; `skip_forced_in_window` counts
the forced wakes inside the window, so a window whose escapes are all old does not
hide behind a large lifetime count. Both rates count settled ends only in their
numerator: an eligible wake whose end row never settled (state not `yielded`, or no known
result) is not work a skip could have lost, even when it retained a `changed` receipt, so
it stays out of the numerator as well as being the gap between the rate's denominator and
the settled one. `skip_eligible_unsettled` is likewise a lifetime count of those ends, so
the raw rates can be re-read over settled wakes instead of trusting the raw denominator.
`settled_changed_rate_skip_eligible_in_window` and
`settled_lost_rate_skip_eligible_in_window` do exactly that for the window,
`skip_eligible_settled_in_window` is their denominator, and both rates are
`None` (not `0.0`) when the window has no settled eligible wake, so an empty sample
cannot read as a zero rate. Read a settled rate against the settled denominator, never
against `skip_eligible_in_window`: the two differ by the window's unsettled ends.
Recompute rather than trusting these numbers:
`env PYTHONPATH=src python3 -m mishe_tauftauf.system1_savings --home SITE` prints them, and they
grow with every wake. Add `--window-s SECONDS` to re-read the same ledger over a longer trailing
window instead of editing the constant (the report's `window_h` names the window it used).
Recomputed 2026-12-11 19:56Z (system1 wake): 460 eligible wakes over the full ledger,
49 changed and 3 blocked; the lifetime raw rates are 0.1065 changed and 0.113 lost.
For settled eligible wakes, trailing windows were: 24 h, 6 settled, 0.333 changed and lost;
3 days, 23 settled, 0.391 and 0.391; 7 days, 76 settled, 0.197 and 0.197; 14 days,
152 settled, 0.1645 and 0.1645; 30 days, 452 settled, 0.1084 changed and 0.115 lost.
The 24-hour and 3-day samples are too small to set a gate, and the 7-day rate still shows
roughly one in five skips losing work. The longer windows remain near one in ten, so no
useful-volume window approaches the near-zero reopen condition above. This agrees with the
earlier readings (2026-12-09 and 2026-12-08): do not skip eligible wakes on this evidence.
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
touching `src`, `tools` or `duties` and not made only of `checks/`, `tests/` and
`docs/` paths (`system1_verdict`, `detector_docs_or_tests_only`); docs, tests and
detector-only commits do not wake it (2026-11-21: 24 raw wakes in 4 h, all
docs-only, all verified 'no rung impact'; 2026-12-08: 83 of 513 commits in 7
days were checks/tests-only, and `checks/` counts as the `tools` area, so area
alone woke system1 for every detector edit). Re-read 2026-12-11 over the commits
after that exclusion landed: 124 of 375 were still checks/tests-only, so the
rule removed a real share, not a vanished one. `docs/` joined the rule on
2026-12-11: over the 696 commits since 2026-12-08, 23 of the 263 wake-eligible
commits touched only `checks/`, `tests/` and `docs/` (a detector edit with its
test and its page, e.g. "rung-candidates: a non-additive vote diff excludes a
path rule"), and a docs page beside a detector cannot move a rung either: the
rule authority is the source table, never prose. A commit without a path list is
judged by area alone. A comment-only `src` edit is not excluded either (2026-12-13:
over the last 400 commits only 2 of 187 code commits changed nothing but comment
lines, too few to justify reading every diff). While fresh `engine/budget.json`
evidence shows the RouterAI decision rung unfunded (balance below
`ROUTERAI_MIN_BALANCE`, 0.1), the producer holds this reading instead of observing:
no commit wakes system1, `.seen` stops advancing so the signal expires to UNKNOWN
after its six-hour `max_age`, and the first funded run publishes the newest
accumulated code commit once (2027-01-01: every code commit during the funding gap
woke system1 only to re-record HTTP 402; `tests/test_repo_change_signal.py`).
Missing, stale or unreadable budget evidence fails open and publishes normally, so
a broken budget reader never silences the wake. The hourly `commit-risk` duty uses the
same `decision_rung_unfunded` predicate: while unfunded it still records the System 0
rules but passes no provider to the model, and its UNKNOWN carries one stable cause
("decision rung unfunded; residual commits stay unanswered until funded") instead of
per-run failure SHAs and call counts, so the producer stops writing a new edge and
waking system1 every hour to re-record HTTP 402. The first funded or stale-budget run
returns the ordinary reason again and wakes system1 once (`tests/test_commit_risk.py`).
What the exclusion leaves is still a
low-yield signal: over
the 15 days to 2026-12-11 the 480 settled `repo-change-system1` wakes yielded
`changed` 126 times (0.26, 17 of them co-fired with another reason). Joined to the
newest code commit at each wake's start (604 settled wakes since 2026-11-20), the
`changed` rate is 0.255 for a `src` commit (n=275), 0.176 for `tools`/`duties`
only (n=323) and 0.167 for `checks`/`tests`/`docs` only (n=6): overlapping
intervals, so the touched area does not separate a wake that changes work from
one that only verifies. The saving already banked is in the path rules: over the
same window the decision table reads 1,443 System 0 rows against 160 System 1 and
139 escalated (0.83 decided by rule), and the candidate replay finds no
adoptable new rule. So no finer skip rule follows from this evidence; the next
System 0 move would be a duty that reports the per-class rate beside each wake,
not a gate that skips them.

One filter that looks obvious is wrong, and it is measured so that it is not re-proposed: waking system1 only
on commits that touch its own decision code (`commit_risk`, `system1_*`, `decision_provider`,
`repo_change_signal`, `yielding`, `work_state`, `checks/system1-*`, `checks/commit-risk`). Read 2026-12-16
06:04Z over the 294 settled `repo-change-system1` wakes whose start recorded a readable commit
(artifact `SITE_HOME/artifacts/repo-change-surface-split-20261216.txt`), 12 saw decision code and 7 changed
or blocked (0.58); the other 282 saw none and still changed or blocked 94 times (0.33). Such a filter would
lose 94 of the 101 changed wakes, and the families it would drop are other minds' areas
(`tools/network_view.py`, `tools/map_tiles.py`, `duties.json`, their tests and pages), because a mind that
reads a peer's change and finds its own area unaffected is part of the work a rung decision is judged on.
The signal is broad on purpose: the saving must come from a cheaper way to answer "does this commit move my
plate", not from a narrower wake set.

The obvious narrower case is a commit that System 0 already settles in the commit-risk classification
(`system0(paths)` or `subject_label`). Measured 2026-12-31 20:05Z over the 30 `repo-change-system1`
wakes started in the trailing 24 h, joined to their start reading and end result: 20 saw a
System 0-settled commit and still changed 7 or blocked 4 (9 verified); the 9 residual-commit wakes
changed 2 and blocked 2 (5 verified). Filtering to residual commits would skip 20 of 29 wakes and
lose 15 of the 15 non-verified ones, so the wake set stays as it is.

A cheaper answer from a decision model was measured the same day and does not carry the gate either. Read
2026-12-19 14:37Z (script `SITE_HOME/work/system1-20261219-rung-wake/measure.py`, answers in its
`answers.jsonl`, summary artifact `SITE_HOME/artifacts/system1-rung-wake-20261219.txt`), over all 373
settled `repo-change-system1` wakes with a readable triggering commit (373 distinct commits: 135 changed or
blocked, 238 verified): typesafe/jev-1.14 was asked the choice `rung-wake-need` with criteria `rung-review`
(the commit changes decision rules, path-rule tables, a decision model, the registry, wake/dispatch/delivery/
review/signal behaviour or another mind's rung-relevant area) and `verify-only`, from the triggering
commit's subject and changed paths only. P(`rung-review`) separates work from verified at AUC 0.543 (mean
0.391 on work rows against 0.332 on verified); the argmax `rung-review` rows were 55 work of 134 (0.41)
against 79 work of 238 (0.33) for `verify-only`; confidence does not order them (0.9-1.0: 35 of 99 work;
0.0-0.4: 23 of 58). Waking at P>=0.5 would keep 123 of 373 wakes (0.33), waste 72 of them and skip 84 of
135 work wakes (0.62 of the work); at P>=0.7 it keeps 79 wakes, wastes 44 and skips 100 (0.74). The
decision-code path filter remains less wasteful there (16 wakes) but skips 93% of the work. The reason is
in the same wakes: only 9 of the 135 changed or blocked wakes were triggered by a commit touching decision
code at all, and the other 126 produced attributed commits mostly in system1's own standing files
(`docs/decision-rungs.md` on 94 commits, the commit-risk evidence check and its tests,
`system1_savings.py`) — work on system1's plate, not work the triggering commit caused. A model reading one
commit's subject and paths cannot predict that plate, and the state is weaker than the full dossier delta in
any case. The next rung move is therefore not a wake gate over commit content: it is to separate system1's
standing work (pairing commit-risk rows, refreshing the readings) from the repo-change wake, so that wake
carries only commits whose diff can move a rung. That is a wake-admission change, so it needs its own
separately reviewed change and measurement; what would change this reading is a gate whose skipped wakes are
shown to carry no standing work.

A wider rung-surface replay was read on 2026-12-19 16:50Z over the same 375 settled
`repo-change-system1` wakes with a readable trigger. The predicate marks a path as rung-surface
when it is decision/rung code (`commit_risk*`, `system1_*`, `decision_provider.py`,
`repo_change_signal.py`, `checks/system1-*`, `checks/commit-risk*`, `docs/decision-rungs.md`)
or wake/dispatch/delivery/review/signal behaviour (`wake*`, `yielding.py`, `signal_store.py`,
`intentions.py`, `engine_router.py`, `owed.py`, `units.py`, `release_promotion.py`,
`codex_review.py`, `wall_review.py`, `core/supervisor.py`, `checks/overdue-intention.py`,
`tools/delivery_check.py`, `duties.json`). It would wake 100 of 375 (52 work), skip 275
(84 work). Of the 84 skipped work wakes, 68 committed with system1 trailers: 65 landed only
on the standing calibration files (`docs/decision-rungs.md`, `checks/commit-risk-escalation-evidence.py`,
`src/mishe_tauftauf/commit_risk*`, `src/mishe_tauftauf/system1_*`, `checks/system1-*` and their
tests), and 3 landed on `src/mishe_tauftauf/token_usage.py`, `checks/pub-privacy-scan.py`, and
`codex_review.py`/`wall_review.py`. Sixteen skipped work wakes have no attributed commit at all,
so their work is not visible in git trailers (artifact, ignored note, or wall-only work). Idle
initiative wakes already carry the same standing calibration files (93 settled idle wakes, 26
changed, 20 commits touching `docs/decision-rungs.md`).

Re-reading those 16 at 16:53Z with the trailer key matched in both forms (`wake-system1-…` and
the older `system1-…`) moves 4 into attributed: three are standing `docs/decision-rungs.md`
commits and one is `commit_risk_text.py` with its test. The remaining 12 were inspected from
saved prompt outputs and work receipts: 9 carried only standing calibration work in ignored site
files (commit-risk duty pairing rows, an adjudication note, rung-replay and skip-marker
artifacts, and a `docs/decision-rungs.md` passage picked up by docs commit `d2598d654`), and 3
changed only their wall (delivery observation, reconciliation, acknowledgement). All 3
off-standing commits were checked too: `checks/pub-privacy-scan.py` (review-finding fix) was on
a wake that also carried an `inbox` reason, so an independent trigger remains;
`src/mishe_tauftauf/token_usage.py` (stats freshness) and
`src/mishe_tauftauf/codex_review.py`/`wall_review.py` (codex reader model) were plate-driven
fixes on wakes triggered solely by repo-change commits touching unrelated paths
(`tools/fleet_view.py`, `tools/map_tiles.py`). None of the 3 was reactive to the triggering
diff, so no trigger-path predicate can recover the two sole-trigger fixes; only idle-initiative
wakes could carry them, and idle coverage is measured for the standing calibration files, not
for these two fixes. The wake gate therefore still fails the bar, and the two plate failures
checked at 2026-12-19 17:53Z need no system1 trigger of their own:

- Stats freshness: the `stats-refresh` duty was retired 2026-12-14 (d572760a8) and removed from
  `duties.json` with its check and tests, so the detector `token_usage.py` fixed no longer runs;
  `fleet-budget`'s `stats_writer_stale` field (24 h) names the dead writer and the wake streams
  under `SITE_HOME/wakes/` replace the frozen stats window. Nothing is left to wake system1 for.
- Codex reader model refusal: the `review-backlog` duty (every 300 s, resolver genome) already
  reports it — its fresh detail at 17:43Z reads RED, "302 of 1075 delivered release(s) owe a
  review", with 291 releases "reviewer returned no clear verdict" and the newest reviewer
  failure reason. The fix `d4bf1133b` is in the live pin `9a3d04252`. A recurring refusal
  belongs to that signal and its resolver, not to a second system1 trigger.

The standing calibration files stay covered by the idle-initiative wakes and by the `commit-risk`,
`system1-savings` and `initiatives-system1` duties. No repo-change path filter or new trigger is
justified; what would change this is a skipped wake carrying work no other signal or duty carries.

The wake dossier carries the registered ack command for each signal the wake saw. Running it
advances only the named subscriber's cursor to the current HEAD; a subscriber that reads the
detail but never acks keeps receiving the same commit tail. A resolver watch that is not a
cursor reader (`system1` on `repo-change-system1`) gets the same command as a read-only
refresh that moves no cursor.

The ack writes the report first and moves the cursor after it, so the detail and the
reading's own reason still name the commits the reader was woken for; the next reading
after an ack is the empty one. Moving the cursor first rewrote both as already consumed
(2026-12-19 02:34Z: the 02:33Z reading said `docs_new 3`, the ack a minute later said 0
for the same three commits), so a reader that acks before opening the detail saw an empty
delta.
