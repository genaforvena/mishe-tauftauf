r"""Text boundary for the commit risk class: path-rule matching and git commit output.

The path-rule table and the parsing of ``git show`` output live here, as a named
parsing boundary, so ``commit_risk`` stays a decision module that works on plain
values. Adding a rule means editing ``RULES`` here.
End-anchored rules use `\Z`, not `$`: Python `$` also matches just before a
final newline, and `changed_paths` preserves newline-containing Git filenames.
"""
from __future__ import annotations

import json
import pathlib
import re
import subprocess

# Subject area tokens that settle the residual as dispatch-path by an exact match on the
# word before the colon (the engine and its router decide wake dispatch). See
# ``subject_label`` for the ledger evidence.
ENGINE_AREAS = frozenset({"engine", "engines", "engine-boundary"})

# Subject area tokens that settle the residual as ordinary: the area's name is the file or
# view that commit changes, and its work is product tooling, not dispatch, delivery or
# locking. Under token match: "map view" never settles "map", and a commit with
# dispatch or delivery code on its path still escalates. Evidence in ``subject_label``.
ORDINARY_AREAS = frozenset({"cli", "clock_bound", "map view", "snapshot"})

RULES = (
    # delivery_requests.py is delivery work (enqueue/consume, patch/revert phases,
    # release_promotion), not dispatch. Listing it in the dispatch pattern below used to
    # shadow the delivery pattern's deliver\w*, which would otherwise claim it. Two confident
    # model labels on that path (1.0, 0.89) agree it is delivery-path.
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/(wake|engine_\w+|owed|access|"
                                 r"work_state|dispositions|failure|host_capacity)\w*\.py\Z")),
    # arm.py is the scheduler's arming/due-timer path. All 6 model answers on it in the
    # 879-row ledger chose dispatch-path; no model chose another label. It is the cautious
    # label. One exact file, not a wake/engine_\w* family, so siblings stay residual.
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/arm\.py\Z")),
    ("delivery-path", re.compile(r"^(src/mishe_tauftauf/(release|deliver|delivery|heal|promotion|pin)\w*\.py"
                                 r"|scripts/.*(deliver|heal|release)\S*)")),
    ("delivery-path", re.compile(r"^tools/delivery_check\.py\Z")),
    # delivery_view.py reads the promotion fence and names in-flight promotes. All three
    # decided model answers chose delivery-path (0.86/0.77/1.0); replaying the full ledger
    # with this exact file settled 3 escalations, with 0 flips, 0 stale and 0 missing.
    # Exact file, not a tools/ family: a sibling path still leaves the residual to the model.
    ("delivery-path", re.compile(r"^tools/delivery_view\.py\Z")),
    # consumer_fence.py is delivery's queued/active wrong-pin consumer check. All 4 model
    # answers chose delivery-path, the cautious label. Exact file, not a consumer\w* family.
    ("delivery-path", re.compile(r"^src/mishe_tauftauf/consumer_fence\.py\Z")),
    ("ordinary", re.compile(r"^tools/network_view\.py\Z")),
    # Reporting/view files with repeated model answers of ``ordinary`` and no
    # dispatch/delivery effect: household_view 8/8, commit-msg-attribution 4/4,
    # provider_budget 4/4 and system1_savings 4 ordinary + 1 escalate in the
    # 773-row ledger. Replaying with these lookups settles 18 residual rows with
    # zero disagreement against a model label. Exact files, not a family: a
    # view change alongside dispatch code still leaves the residual to the model.
    ("ordinary", re.compile(r"^tools/household_view\.py\Z")),
    ("ordinary", re.compile(r"^tools/commit-msg-attribution\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/provider_budget\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/system1_savings\.py\Z")),
    # Two more exact-file ordinary lookups in the 879-row ledger: map_tiles 8/8 ordinary
    # and commit_risk_text 4/4 ordinary, no model labelling either dispatch or delivery.
    # Replaying them together with arm and consumer_fence settles 25 residual rows with
    # zero disagreement, zero label flips and zero regressions.
    ("ordinary", re.compile(r"^tools/map_tiles\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/commit_risk_text\.py\Z")),
    # map_render.py is the read-only apartment-map renderer. All 3 model answers on it in
    # the 879-row ledger were `ordinary` (0.90/0.99/0.98, all "map:" observation subjects).
    # Replaying with this lookup newly settles 2 residual rows with zero disagreement.
    ("ordinary", re.compile(r"^tools/map_render\.py\Z")),
    # retirement.py retires finished author branches and protects live runtime pins for
    # the delivery watcher — delivery work, the sibling of consumer_fence.py. Both model
    # answers (0.99, 0.73) chose delivery-path. Exact file, not a family: a mixed path set
    # with dispatch code still escalates.
    ("delivery-path", re.compile(r"^src/mishe_tauftauf/retirement\.py\Z")),
    # Exact-file lookups replayed from the 1603-row ledger on 2026-11-29. Every model
    # answer on each path has one label (house_view 7/7, network_devices 7/7,
    # rssi_motion 6/6, household_collector 5/5, rssi_text 4/4,
    # camera_signature 3/3, house_predict 3/3, map_priors 3/3 ordinary;
    # observer-checks 3/3 routine; repo_change_signal 4/4 dispatch-path at 0.70+).
    # That replay (eleven rules; code_map_experiment was later retired with its pilot,
    # leaving ten here) settled 27 model rows with zero disagreement and 10
    # below-threshold escalations, with no flip on any of the 971 system0 rows.
    # Reporting, sensing and map/prior tools; none changes a router, guard or pin.
    ("ordinary", re.compile(r"^tools/house_view\.py\Z")),
    ("ordinary", re.compile(r"^tools/network_devices\.py\Z")),
    ("ordinary", re.compile(r"^tools/rssi_motion\.py\Z")),
    ("ordinary", re.compile(r"^tools/household_collector\.py\Z")),
    ("ordinary", re.compile(r"^tools/rssi_text\.py\Z")),
    ("ordinary", re.compile(r"^tools/camera_signature\.py\Z")),
    ("ordinary", re.compile(r"^tools/house_predict\.py\Z")),
    ("ordinary", re.compile(r"^tools/map_priors\.py\Z")),
    # The check runner lives beside checks/, which is already routine; its three
    # model answers agree, and the two escalations are detector additions.
    ("routine", re.compile(r"^checks-runner/observer-checks\.py\Z")),
    # Signal producer that publishes repo-change edges to waking roles: the four
    # model answers call it dispatch-path, the cautious label. Seven escalations
    # on this file stay recorded; no model answer contradicted dispatch-path.
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/repo_change_signal\.py\Z")),
    # Engine and router dispatch modules. Two decided model answers each, all
    # dispatch-path with 0.86-0.99 confidence and no disagreement; a full-ledger
    # replay with these exact files flips no System 0 row, leaves no stale row,
    # and settles no older escalation (those commits also touch unruled paths).
    # Exact files, not families: a sibling stays residual, and a mixed set with
    # delivery code still escalates.
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/engines\.py\Z")),
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/model_policy\.py\Z")),
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/router_text\.py\Z")),
    # Four read-only observation/report paths, each with two unanimous `ordinary`
    # answers in the 1758-row ledger: body_perception 0.94/0.85, redmi10_stream
    # 0.92/0.76, wake_view 0.76/0.92 and household_features 0.98/1.0. Replaying
    # all four together settles 6 model rows and 4 below-threshold escalations
    # with zero disagreement, zero flips, zero stale rows and zero missing commits.
    # Exact files, not families: none writes a router, guard, pin or wake state.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/body_perception\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/redmi10_stream\.py\Z")),
    # Redmi10 acceleration coverage is a read-only observation sibling: the two
    # model answers (0.86/0.76) are ordinary. Full-ledger replay settled both rows,
    # including one below-threshold escalation, with no disagreements or flips.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/redmi10_accel\.py\Z")),
    ("ordinary", re.compile(r"^tools/wake_view\.py\Z")),
    # Two more exact files from the 2 398-row ledger (2026-12-08 replay):
    # audio_listener.py 4 unanimous `ordinary`, hint_calibration.py 3. The
    # full-ledger replay settles 4 model rows and 1 escalation for the first,
    # 3 model rows for the second, with 0 flips, 0 stale, 0 missing and no
    # escape refusals. Each writes only its own status ledger or temp audio
    # (the listener's suspend file is the household's speaking state, not a
    # router, guard, pin or wake state), so neither changes a risk class.
    ("ordinary", re.compile(r"^tools/audio_listener\.py\Z")),
    ("ordinary", re.compile(r"^tools/hint_calibration\.py\Z")),
    ("ordinary", re.compile(r"^tools/household_features\.py\Z")),
    # Four stable helper paths, each with two unanimous `ordinary` model answers
    # in the 1771-row ledger: claude_quota_text 0.92/1.0, disk_budget 0.99/1.0,
    # network_speed 0.95/0.94 and rssi_fingerprint 0.90/0.91. Replaying all four
    # together settles 5 model rows and 1 below-threshold escalation with 0 new
    # disagreements, 0 System 0 flips, 0 stale rows and 0 missing commits.
    # Exact files, not families: each computes text, budget or sensing values;
    # none writes a router, guard, pin or wake state.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/claude_quota_text\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/disk_budget\.py\Z")),
    ("ordinary", re.compile(r"^tools/network_speed\.py\Z")),
    ("ordinary", re.compile(r"^tools/rssi_fingerprint\.py\Z")),
    # feed.py is the framed-tape reader/writer with role folds, a verification pass and a
    # scan index, published under fcntl.flock. Pugachev 2025 (arXiv:2510.18893) §3.2 names
    # the observable-update, deterministic-convergence and monotonic-progress properties a
    # coordination substrate needs; §3.3 builds its own on Yjs/Hocuspocus, so the paper is
    # a comparison for these properties, not an identification of this file. Three unanimous
    # `ordinary` model answers in the 1867-row ledger (0.92/0.75/0.80, no escape).
    # Full-ledger replay with this exact file settles 2 escalations with 0 System 0
    # flips, 0 stale rows, 0 missing commits and 0 disagreements. Exact file, not a
    # family: a mixed path set with dispatch or delivery code still escalates.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/feed\.py\Z")),
    # Two-file batch replayed from the 1878-row ledger on 2026-12-01. The
    # duties.json rule carries the whole measured saving (17 escalations settled,
    # 0 System 0 flips, 0 stale rows, 0 missing commits, 0 disagreements);
    # household_activity.py settles none prospectively and is kept because its
    # decided rows agree and it is a read-only sibling of the already-ruled
    # household_features.py. Exact files, not families: a mixed path set with
    # dispatch or delivery code still escalates.
    #   tools/household_activity.py: ordinary 0.66/0.66, a household-features
    #     activity reader beside the already-ruled household_features.py;
    #     none writes a router, guard, pin or wake state.
    ("ordinary", re.compile(r"^tools/household_activity\.py\Z")),
    #   tools/network_router.py: two unanimous model answers (routine 0.98/0.98),
    #     left with the model on purpose. tests/test_commit_risk.py asserts the
    #     residual for that path, because a router tool can touch host-guard
    #     state; two model votes do not outrank that explicit decision. Its full
    #     ledger effect (2 escalations settled, 0 flips) stays measured evidence.
    #   duties.json: routine 0.99/0.98/0.86/0.89/0.71/0.95/0.72/0.78 in the eight
    #     decided rows that touch it, all of them adding a checks/ or src/
    #     detector row beside a test. The file is the duty schedule itself, so it
    #     is not product code, but a duties change that touched dispatch or
    #     delivery code escalates: this rule is the file alone.
    ("routine", re.compile(r"^duties\.json\Z")),
    # early_floor.py guards the memory floor that bounds wake and dispatch work.
    # Two unanimous dispatch-path model answers: 0.99 on 9d07bf0c and 0.91 on
    # Health's fresh 0942b570. Replaying with this exact file settles both model
    # rows with 0 System 0 flips, 0 stale rows and 0 new disagreements.
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/early_floor\.py\Z")),
    # Four exact-file lookups replayed from the 1811-row ledger on 2026-11-30,
    # each with two unanimous model answers and no router, guard, pin or wake
    # write: tools/health_view.py (ordinary 0.82/0.96, the read-only tending
    # outer window), src/mishe_tauftauf/signal_samples.py (ordinary 0.80/0.87,
    # a binary adapter over the sample store), research/field-review/field_review.py
    # (ordinary 0.94/0.89, the deterministic field-review lane) and
    # tools/root-migration-verify-copy.sh (delivery-path 0.84/0.76, step 7 of the
    # root-drive cutover whose verdict flip.sh waits on). Replaying all four
    # together settles 5 historical model rows with 0 System 0 flips, 0 stale
    # rows, 0 missing commits and 0 disagreements; the uncovered two-row
    # candidate count drops from 11 to 5. Exact files, not families: a mixed path
    # set with dispatch or delivery code still escalates.
    ("ordinary", re.compile(r"^tools/health_view\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/signal_samples\.py\Z")),
    ("ordinary", re.compile(r"^research/field-review/field_review\.py\Z")),
    ("delivery-path", re.compile(r"^tools/root-migration-verify-copy\.sh\Z")),
    # Two paths of the daily household digest, replayed 2026-12-10 from the
    # 2 727-row ledger. src/mishe_tauftauf/text_around_us.py had 3 decided model
    # answers, all `ordinary` (0.98/0.98/0.79): the pure core of the text store and
    # digest, which writes only its private transcript directory and the
    # household's suspend file, never a router, guard, pin or wake state.
    # tools/text_around_us_digest.py appears in no decided row yet, so its rule is
    # the reader's own: it is the CLI wrapper that prints or sends that digest.
    # Full-ledger replay of the src rule: 0 System 0 flips, 2 model rows newly
    # settled, 0 disagreements. Exact files, not a family: the listener wiring
    # beside them stays residual.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/text_around_us\.py\Z")),
    ("ordinary", re.compile(r"^tools/text_around_us_digest\.py\Z")),
    # Two exact files from the two-row replay, 2026-12-10 (455 decided rows over
    # 408 paths). Both had 2 unanimous model answers and a clean full-ledger
    # replay: 0 System 0 flips, 0 stale rows, 0 missing commits, 0 escape
    # choices, 0 below-threshold conflicts, 0 non-additive diffs.
    #   src/mishe_tauftauf/memory_reading.py: ordinary 0.74/0.89. Read-only
    #     /proc and `systemctl show` readers; the producer writes the sample row,
    #     this module writes nothing and touches no router, guard, pin or wake.
    #   src/mishe_tauftauf/page_paths_text.py: delivery-path 1.0/0.96. It decodes
    #     the path tokens a promoted release file spells, and its only caller is
    #     release_promotion.py, the release reviewer's described-file set. The
    #     rule settles 1 historical model row. Exact files, not families.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/memory_reading\.py\Z")),
    # wall_text.py is the wall/DM text boundary: comparison of wall documents, DM
    # addressing, sender naming and render digests, a read-only adapter whose
    # callers act on its plain answers. Replayed 2026-12-10 from the 2 848-row
    # ledger: 5 model rows on it are all `ordinary` (0.87-1.0, the mix of DM
    # classification and wall review work), and the
    # full-ledger replay with this exact file settles 6 model rows with 0 System 0
    # flips, 0 escalations settled and 0 disagreements (one dispatch-path answer
    # came from a commit that also touched failure.py, which the rule does not cover).
    # Exact file, not a family: a mixed path set with dispatch or delivery code
    # still escalates.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/wall_text\.py\Z")),
    # Replayed 2026-12-11 from the 2,947-row ledger (candidate check plus an
    # independent full-ledger replay): fleet_budget.py has 5 unanimous model answers
    # `ordinary` (0.86-1.0) with 0 System 0 flips, 0 escalations settled and 0
    # disagreements; the view mirrors signals into sibling sites but touches no
    # router, guard, pin or wake. rust/mishe-role-view/src/main.rs has 5 unanimous
    # `ordinary` (0.74-0.92), 0 flips, 7 escalations settled and 0 disagreements; it
    # reads the chat tape and prints role views, and the binary's caller (feed.py)
    # carries the dispatch rule. Exact files, not families.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/fleet_budget\.py\Z")),
    ("ordinary", re.compile(r"^rust/mishe-role-view/src/main\.rs\Z")),
    # rust/mishe-role-view/Cargo.toml is the manifest of that same read-only view
    # crate: the only commits touching it also touch main.rs (2 decided `ordinary`,
    # 0 disagreement) or escalate on a mixed set. Replayed 2026-12-15 (588 decided
    # rows, --min-rows 2): 0 System 0 flips, 0 escalations settled, 0 escape
    # choices, 0 below-threshold conflicts, 0 non-additive diff votes. Exact file,
    # not the Cargo.toml family: sibling manifests stay with the model.
    ("ordinary", re.compile(r"^rust/mishe-role-view/Cargo\.toml\Z")),
    # verdict_text.py is the signal/mirror verdict-word boundary adapter: it splits
    # "RED: detail" / "ok; finding" text and writes nothing; its callers (owed.py,
    # fleet_budget.py) keep the risk. Replayed 2026-12-15 (588 decided rows,
    # --min-rows 2): 2 decided model answers, both `ordinary` (0.95/0.74, no escape),
    # 0 System 0 flips, 0 escalations settled, 0 below-threshold conflicts and 0
    # non-additive diff votes. Exact file, not a family: siblings stay with the model.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/verdict_text\.py\Z")),
    ("delivery-path", re.compile(r"^src/mishe_tauftauf/page_paths_text\.py\Z")),
    # Two exact files from the 2026-12-12 replay (508 decided rows over 434 paths):
    #   src/mishe_tauftauf/retention_text.py: 3 unanimous `ordinary` model answers,
    #     1 newly settled, 0 disagreements, 0 System 0 flips. A pure text-boundary
    #     decoder (basenames, protected-name checks) beside the already-ruled
    #     wall_text.py; site_retention.py acts on its answers and keeps the risk.
    #   tools/fleet_view.py: 3 unanimous `ordinary` answers, 2 newly settled,
    #     0 disagreements, 0 flips. A read-only terminal view over sibling plants'
    #     mirrored budgets; it writes nothing and touches no router, guard, pin
    #     or wake state, like the already-ruled fleet_budget.py it displays.
    # Exact files, not families: a mixed path set with dispatch or delivery code
    # still escalates. The replay's other candidates stay with the model:
    # commit_risk.py and ci.yml carry escape refusals / below-threshold conflicts
    # and non-additive diffs, and Cargo.lock settles nothing prospectively.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/retention_text\.py\Z")),
    ("ordinary", re.compile(r"^tools/fleet_view\.py\Z")),
    # src/mishe_tauftauf/core/supervisor.py is the wake supervisor: it runs the dispatch,
    # the engine process and the start/end ledger writes. Replayed 2026-12-13 over the
    # whole ledger (3 683 rows, 0 missing commits): 0 System 0 flips, 3 model rows newly
    # settled and all 3 agree (dispatch-path 0.96/1.0/0.99, e.g. "starts queue in arrival
    # order"). Exact file, not the core/ family: the sibling state and registry modules
    # settle nothing, so they stay with the model.
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/core/supervisor\.py\Z")),
    # Replayed 2026-12-14 over the whole ledger (3 972 rows, 0 missing commits), exact
    # files only, each with its complete path set otherwise routine or unruled:
    #   wall_patch.py ordinary: 27 model offers ordinary against 9 delivery-path, and
    #     all 9 of those commits also carried a delivery-path path (release_promotion,
    #     delivery_requests), which still decides. The patch gate's review/reference
    #     code writes no router, guard, pin or wake state; a delivery plan it refuses is
    #     still delivery code's commit.
    #   plant_view_boundary.py ordinary: 15 of 17 offers ordinary; the one dispatch
    #     answer was a wake subject whose rule is reading a view, not admission.
    #   discovery.py ordinary: 22 of 25 offers ordinary, a read-only local scan.
    #   network_boundary.py ordinary: 29 of 31 offers ordinary, read-only probe decode.
    #   revive.py dispatch-path: 5 of 7 offers dispatch-path and it restarts wake and
    #     producer units inside the host guard, the cautious label.
    # Together, on path sets with no other unruled path: 0 System 0 flips, 0 stale rows,
    # 107 residual rows settled, 80 of them with a model offer and 73 of those matching
    # the rule. Where the offer differed the commit was followed by a fix 4 times in 14,
    # against 6 in 73 where it matched (p=0.055): the rule is not taking the side with
    # worse outcomes, and the sample is too small to claim more.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/wall_patch\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/plant_view_boundary\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/discovery\.py\Z")),
    ("ordinary", re.compile(r"^tools/network_boundary\.py\Z")),
    # host_stage_text.py is the /proc pressure and write-byte sample decoder: it
    # reads external text files and writes nothing, a read-only boundary adapter
    # whose caller (discovery.py, also ruled ordinary) keeps the scan work.
    # Replayed 2026-12-21 from the 727-decided-row ledger: 5 unanimous `ordinary`
    # model answers, 4 newly settled, 0 disagreements; full-ledger replay 0
    # System 0 flips, 3 escalations settled, 0 stale, 0 missing, 0 escape
    # choices, 0 below-threshold conflicts, 0 non-additive diff votes. Exact
    # file, not a family: a sibling stays with the model.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/host_stage_text\.py\Z")),
    ("dispatch-path", re.compile(r"^src/mishe_tauftauf/revive\.py\Z")),
    # Acting checks are not observation code, so the blanket checks/ routine rule
    # below must not claim them. units-after-trip.py revives enabled Mishe units
    # dead after a containment trip (reset-failed then start, --act in duties.json):
    # failure routing, the cautious dispatch-path label, like revive.py above.
    # telegram-bot-alive.py restarts one household bot unit and voice-clone-ready.py
    # starts/restarts the voice socket and downloads its model; both change
    # behaviour, so ordinary, not routine. Exact files, not the checks/ family:
    # every other check is observation and stays routine. Replayed 2026-12-15 over
    # the 4 392-row ledger: the 21 commits touching these files flip 19 routine
    # rows (9 recorded system0 by this same path rule, so no independent label;
    # 1 system1 routine at 0.82 on 25cc404876, the gap that prompted the rule);
    # no final_label contradicts the new labels.
    ("dispatch-path", re.compile(r"^checks/units-after-trip\.py\Z")),
    ("ordinary", re.compile(r"^checks/telegram-bot-alive\.py\Z")),
    ("ordinary", re.compile(r"^checks/voice-clone-ready\.py\Z")),
    # The novice round is tooling: novice.py clones the live pin into SITE/novice/, runs the
    # task set's own steps there and scores them; novice_text.py decodes the task text and
    # novice_cli.py is the `mishe novice` verb. Head-checked 2026-12-31 over the whole ledger
    # (6 477 rows, 0 missing commits; no model call, the balance is short): every decided or
    # escalated row naming one of the three carries the model offer `ordinary` (8 rows,
    # 0.50-0.98, no escape). Replay with the three added on 2026-12-31: 7 system1 rows
    # re-derived `ordinary`, 0 new disagreements, 0 System 0 flips, 0 stale rows and 0
    # missing commits; one historical escalation settles. Exact files, not a novice* family:
    # a mixed path set with dispatch or delivery code still escalates.
    #   The line-cap hooks once carried tool_ledger_text.py 2/2 (0.86) and both scripts
    #   2/2 (0.96), but neither file exists any more; their exact paths are ruled so such
    #   a commit is ordinary rather than residual, and a `pre-commit` path the obsolete
    #   blanket `.*\.md\Z` rule used to mark routine.
    ("ordinary", re.compile(r"^src/mishe_tauftauf/novice\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/novice_text\.py\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/novice_cli\.py\Z")),
    ("ordinary", re.compile(r"^tools/install-pre-commit-line-cap\.sh\Z")),
    ("ordinary", re.compile(r"^tools/pre-commit-line-cap\.sh\Z")),
    ("ordinary", re.compile(r"^src/mishe_tauftauf/tool_ledger_text\.py\Z")),
    # rust/mishe-snapshot is the read-only snapshot reader beside the already-ruled
    # rust/mishe-role-view crate; its caller (`mishe snapshot`) names what it reads. Every
    # one of the 7 ledger rows touching src/main.rs carries the model offer `ordinary`, no
    # escape: 5 decided system1 rows (0.81-0.99) and 2 escalations (0.46/0.49) whose mind
    # final_label is `ordinary`. Re-checked 2026-12-31 over the whole 6 477-row ledger using
    # the production path extraction: all 7 rows replay with exact path sets (recorded
    # n_paths matches), and adding this exact file settles the 2 escalations with 0 new
    # disagreements, 0 System 0 flips, 0 stale rows and 0 missing commits. Exact file, not a
    # mishe-snapshot* family: a sibling stays with the model, and a mixed path set with
    # dispatch or delivery code still escalates.
    ("ordinary", re.compile(r"^rust/mishe-snapshot/src/main\.rs\Z")),
    ("routine", re.compile(r"^(docs/|tests/|checks/|.*\.md\Z)")),
)


def path_label(path: str) -> str | None:
    """The label of the first rule that matches ``path``, or None when no rule does."""
    return next((label for label, rx in RULES if rx.search(path)), None)

def subject_label(subject: str) -> str | None:
    """The label for a commit whose subject names its area, or None when it does not.

    Minds write subjects as ``area: imperative summary`` ("delivery: re-arm ...",
    "release review: ...", "release_promotion: ..."). On the model's residual every
    2026-11-14..19 ledger row whose area token starts with ``delivery`` or ``release``
    was answered ``delivery-path`` (38 of 38 model answers), and that is the cautious
    label, so the token settles the residual without a call. The colon is required:
    free prose without an area token stays with the model. This runs only after the
    path rules: three ledger rows with such subjects were settled ``routine`` by the
    byte-exact path rules ("delivery-cadence: ...", "delivery: the pin-delivery
    check ..."), so paths decide first.

    ``engine``, ``engines`` and ``engine-boundary`` are an exact-token rule for the
    same reason, read off the 60 ledger rows carrying those tokens (2026-12-31): 44
    dispatch-path System 0 hits from the path rules, 12 dispatch-path model answers at
    0.79-0.99, one mind final label dispatch-path, no settled row with any other
    label. Additive only: no existing row changes label, and a model offering anything
    else on such a commit stays a below-threshold conflict, never a flip.

    ``cli``, ``clock_bound``, ``map view`` and ``snapshot`` are the same exact-token rule
    for the ordinary label, read off the ledger on 2026-12-31 (6 477 rows): every settled
    row with one of those tokens carries an ordinary label or model offer, (``cli``
    2 ordinary of 2 decided and 2 ordinary offers of 3, ``clock_bound`` 10 ordinary of 10,
    ``map view`` 3 of 3, ``snapshot`` 6 of 6), and they settle 220 historical escalations.
    Additive only: whole-ledger replay 2026-12-31 keeps the 9 pre-existing drifts (six
    `routine` rows whose `checks/telegram-bot-alive.py` now rules ordinary and three whose
    `units-after-trip`-side paths no longer match), adds no flip, and a model offering
    anything else on such a commit stays a below-threshold conflict.
    """
    head, sep, _ = subject.strip().partition(":")
    if not sep:
        return None
    if head.startswith(("delivery", "release")):
        return "delivery-path"
    if head.split("(")[0].strip().lower() in ENGINE_AREAS:
        return "dispatch-path"
    if head.split("(")[0].strip().lower() in ORDINARY_AREAS:
        return "ordinary"
    return None


def changed_paths(repo, sha: str) -> tuple[str, list[str]]:
    """Return ``(subject, changed paths)`` for one commit.

    A merge has no diff against HEAD alone, so plain ``git show --name-only``
    printed nothing and the merge was escalated to the model with no evidence
    (ledger 5901e2cc5). ``-m`` shows the diff against each parent; the union is
    the path set the merge could have introduced. On 5901e2cc5 the first-parent
    diff is empty (the merge kept the first parent's tree) and the second
    parent's diff holds all five paths, so a first-parent-only read would stay
    pathless. Duplicates across parents are dropped, keeping first-seen order.
    """
    subject = subprocess.run(["git", "-C", str(repo), "show", "-s", "--format=%s", sha], check=True,
                             capture_output=True, text=True).stdout.strip()
    # -z keeps paths with spaces or newlines intact; split on NUL, not whitespace.
    files = subprocess.run(["git", "-C", str(repo), "show", "-m", "-z", "--format=", "--name-only", sha],
                           check=True, capture_output=True, text=True).stdout.split("\0")
    return subject, list(dict.fromkeys(path for path in files if path))


def recent_shas(repo, count: int) -> list[str]:
    """Up to ``count`` commit SHAs reachable from HEAD, oldest first."""
    out = subprocess.run(["git", "-C", str(repo), "rev-list", "--reverse", f"-n{int(count)}", "HEAD"], check=True,
                         capture_output=True, text=True).stdout
    return [sha for sha in out.split() if sha]


def ledger_shas(ledger: pathlib.Path) -> set[str]:
    """SHAs already answered in a commit-risk ledger; an absent ledger has none."""
    if not ledger.exists():
        return set()
    return {json.loads(line)["sha"] for line in ledger.read_text(encoding="utf-8").splitlines() if line.strip()}


def duty_args(argv=None):
    """The advisory duty's own flags: --home SITE and --repo CHECKOUT (both required)."""
    import argparse
    parser = argparse.ArgumentParser(description="Advisory commit-risk pass (never gates delivery).")
    parser.add_argument("--home", type=pathlib.Path, required=True)
    parser.add_argument("--repo", type=pathlib.Path, required=True)
    return parser.parse_args(argv)


def load_rows(ledger: pathlib.Path) -> list[dict]:
    """Ledger rows as dicts; an absent ledger has none."""
    rows = []
    if not ledger.exists():
        return rows
    for line in ledger.read_text(encoding="utf-8").splitlines():
        if line.strip():
            rows.append(json.loads(line))
    return rows


def pairing_owed(rows: list[dict], now: float) -> list[float]:
    """Ages in seconds of the rows a mind can still pair.

    A pairable row keeps a non-empty ``proposed_label`` and carries no ``final_label``:
    an escalation (``label: null``) or a row the model itself decided
    (``source: system1``). The decided rows are the low gate's own calibration sample
    (``record_final_label`` accepts them), so counting only escalations read zero owed
    while 72 decided ordinary offers still waited. Legacy rows written before proposal
    retention cannot be paired at all and are not owed.
    """
    ages = []
    for row in rows:
        source = row.get("source")
        if source == "escalate":
            if row.get("label") is not None:
                continue
        elif source != "system1":
            continue
        proposed = row.get("proposed_label")
        at = row.get("at")
        if not isinstance(proposed, str) or not proposed.strip() or row.get("final_label") is not None:
            continue
        if isinstance(at, (int, float)) and not isinstance(at, bool):
            ages.append(now - at)
    return ages


_MARK = "COMMIT\x00"
FIX_PREFIXES = ("fix", "revert")
#: One leading `area: ` token, as in `health: fix session-watch ...`. A fix is often
#: filed under the area it repairs, and matching only a bare prefix missed it
#: (measured 2026-12-18: 153 aged ledger rows flip clean -> followed).
_AREA_PREFIX = re.compile(r"[a-z][a-z0-9_-]*:\s*", re.IGNORECASE)


def is_fix(subject: str) -> bool:
    """True when a commit subject is a fix or a revert, bare or after one `area: ` prefix."""
    lowered = subject.lower()
    if lowered.startswith(FIX_PREFIXES):
        return True
    match = _AREA_PREFIX.match(lowered)
    if match is None:
        return False
    return lowered[match.end():].startswith(FIX_PREFIXES)


def parse_git_log(text: str) -> list[dict]:
    """Parse ``git log -m --name-only`` output written with the ``_MARK`` format.

    ``-m`` repeats a merge's marker once per parent, so a repeated SHA keeps the
    entry already seen and adds that parent's paths to it instead of starting a
    second entry that would hide the first parent's diff.
    """
    commits: list[dict] = []
    by_sha: dict[str, dict] = {}
    current: dict | None = None
    for line in text.splitlines():
        if line.startswith(_MARK):
            _, sha, ct, subject = line.split("\x00", 3)
            current = by_sha.get(sha)
            if current is None:
                current = {"sha": sha, "ct": int(ct), "subject": subject, "paths": set()}
                by_sha[sha] = current
                commits.append(current)
        elif line.strip() and current is not None:
            current["paths"].add(line.strip())
    return commits


def git_commits(repo: pathlib.Path) -> list[dict]:
    """Every commit in the checkout with its changed paths, parsed from git log.

    ``--all`` walks refs only, so a ledger row can name a commit whose object is
    still in the repository but which no ref reaches any more (2026-12-10: 290
    rows, after rollbacks and grafts rewound history). ``--reflog`` adds those
    entries where the reflog keeps them; a row still missing stays ``missing``
    in the outcome summary, never ``clean``.

    ``-m`` shows a merge against each parent, as ``changed_paths`` does: without
    it a merge has no diff against HEAD alone, so it read as pathless and its
    ledger row stayed ``unscored`` forever (six aged rows on 2026-12-11, e.g.
    91599159e whose paths live only in the second parent's diff).
    """
    out = subprocess.run(
        ["git", "log", "-m", "--all", "--reflog", "--name-only",
         "--format=COMMIT%x00%H%x00%ct%x00%s"],
        cwd=repo, capture_output=True, text=True, check=True,
    ).stdout
    return parse_git_log(out)


def outcome_args(argv=None):
    """The measurement's flags: --repo CHECKOUT and --ledger PATH (both required), optional --now and --write."""
    import argparse
    parser = argparse.ArgumentParser(description="Commit-risk ground-truth measurement; read-only unless --write.")
    parser.add_argument("--repo", required=True, type=pathlib.Path)
    parser.add_argument("--ledger", required=True, type=pathlib.Path)
    parser.add_argument("--now", type=float, default=None)
    parser.add_argument("--write", action="store_true", help="fill scored outcomes in the ledger (opt-in)")
    return parser.parse_args(argv)



def checked_text(value, what: str) -> str:
    """A required non-blank text value, stripped; raises ValueError naming ``what``."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"an independent read needs a non-empty {what}")
    return value.strip()


def has_text(row: dict, field: str) -> bool:
    """Whether a ledger row's field carries a non-blank string label."""
    value = row.get(field)
    return isinstance(value, str) and bool(value.strip())


def final_label_args(argv=None):
    """The final-label recorder's flags: --home SITE, --sha and --label (all required).

    ``--independent-reader`` and ``--reason`` turn the call into a post-pairing
    independent read recorded beside the existing final label; both are required
    together and are refused on their own.
    """
    import argparse
    parser = argparse.ArgumentParser(description="Record a mind's final label for a commit-risk escalation.")
    parser.add_argument("--home", required=True, type=pathlib.Path)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--label", required=True, help="one of the four commit-risk labels or unclear")
    parser.add_argument("--independent-reader", default=None,
                        help="role that read the diff independently after the pairing (requires --reason)")
    parser.add_argument("--reason", default=None,
                        help="short evidence for an independent read (requires --independent-reader)")
    args = parser.parse_args(argv)
    if (args.independent_reader is None) != (args.reason is None):
        parser.error("--independent-reader and --reason must be given together")
    return args
