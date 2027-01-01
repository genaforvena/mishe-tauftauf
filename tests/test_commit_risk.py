from __future__ import annotations

import dataclasses
import contextlib
import io
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

from unittest.mock import patch


from mishe_tauftauf import commit_risk as cr
from mishe_tauftauf import decision_provider as dp


def _provider(root: pathlib.Path, key: bool = True) -> dp.Provider:
    key_file = root / "routerai.key"
    if key and not key_file.exists():
        key_file.write_text("ROUTERAI_API_KEY=test-only\n", encoding="utf-8")
        key_file.chmod(0o600)
    return dp.Provider(name="routerai", protocol="systemone", base_url="https://routerai.ru",
                       key_file=key_file, model="typesafe/jev-1.14", daily_cap=10,
                       spend_limit=50.0, price_per_token=4.5e-06, timeout=5.0,
                       budget_file=root / "budget.json")


def _post(choice: str, confidence: float):
    probs = {label: 0.0 for label in list(cr.CRITERIA) + [dp.UNCLEAR]}
    probs[choice] = 1.0

    def post(url, body, key, timeout):
        return json.dumps({"answers": {cr.QUESTION: {"choice": choice, "probabilities": probs,
                                                     "confidence": confidence}}}).encode()
    return post


class CommitRiskTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = pathlib.Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_path_rules_decide_pure_commits_without_a_model(self):
        self.assertEqual(cr.system0(["docs/a.md", "tests/test_x.py"]), "routine")
        self.assertEqual(cr.system0(["checks/initiative.py", "tests/test_initiative_check.py"]), "routine")
        self.assertEqual(cr.system0(["src/mishe_tauftauf/release_promotion.py"]), "delivery-path")
        self.assertEqual(cr.system0(["src/mishe_tauftauf/owed.py"]), "dispatch-path")
        self.assertEqual(cr.system0(["src/mishe_tauftauf/engine_codex.py"]), "dispatch-path")
        self.assertEqual(cr.system0(["src/mishe_tauftauf/engine_process.py",
                                     "tests/test_engine_process.py"]), "dispatch-path")
        self.assertEqual(cr.system0(["docs/decision-rungs.md",
                                     "src/mishe_tauftauf/release_promotion.py"]), "delivery-path")
        self.assertEqual(cr.system0(["tools/network_view.py"]), "ordinary")
        self.assertEqual(cr.system0(["tools/delivery_check.py",
                                     "tests/test_delivery_check_script.py"]), "delivery-path")

    def test_acting_checks_are_not_routine(self):
        # checks/ is routine only for observation code. These three checks act on
        # units (restart/start/reset-failed), so an exact-file rule placed before
        # the blanket checks/ rule decides them; a sibling check stays routine.
        self.assertEqual(cr.system0(["checks/units-after-trip.py",
                                     "tests/test_units_after_trip.py"]), "dispatch-path")
        self.assertEqual(cr.system0(["checks/telegram-bot-alive.py",
                                     "tests/test_telegram_bot_alive.py"]), "ordinary")
        self.assertEqual(cr.system0(["checks/voice-clone-ready.py"]), "ordinary")
        self.assertEqual(cr.system0(["checks/initiative.py",
                                     "tests/test_initiative_check.py"]), "routine")
        self.assertNotEqual(cr.path_label("checks/telegram-bot-alive.py\n"), "ordinary")
        # A mixed set with dispatch code still escalates to the model.
        self.assertIsNone(cr.system0(["checks/telegram-bot-alive.py",
                                      "src/mishe_tauftauf/owed.py"]))

    def test_reporting_file_lookups_are_exact_and_do_not_shadow_dispatch(self):
        for path in ("tools/household_view.py", "tools/commit-msg-attribution.py",
                     "src/mishe_tauftauf/provider_budget.py",
                     "src/mishe_tauftauf/system1_savings.py"):
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), "ordinary")
                self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), "ordinary")
                self.assertIsNone(cr.path_label(path + "\n"))
                # A view change alongside dispatch stays the model's residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/owed.py"]))
                result = cr.classify("unrelated subject", [path], None)
                self.assertEqual((result["label"], result["source"]), ("ordinary", "system0"))

    def test_new_exact_lookups_decide_without_a_model(self):
        checks = (
            ("src/mishe_tauftauf/arm.py", "dispatch-path"),
            ("src/mishe_tauftauf/consumer_fence.py", "delivery-path"),
            ("tools/map_tiles.py", "ordinary"),
            ("src/mishe_tauftauf/commit_risk_text.py", "ordinary"),
            ("tools/map_render.py", "ordinary"),
            ("src/mishe_tauftauf/retirement.py", "delivery-path"),
        )
        for path, label in checks:
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), label)
                self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), label)
                self.assertIsNone(cr.path_label(path + "\n"))
                # Exact files, not families: a sibling still leaves the residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
                result = cr.classify("unrelated subject", [path], None)
                self.assertEqual((result["label"], result["source"]), (label, "system0"))
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/arm.py",
                                      "src/mishe_tauftauf/consumer_fence.py"]))
        # Two different non-routine exact rules still leave the residual to the model.
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/retirement.py",
                                      "src/mishe_tauftauf/arm.py"]))

    def test_novice_round_lookups_decide_without_a_model(self):
        # Whole-ledger replay 2026-12-31: 7 system1 novice rows re-derived `ordinary`,
        # 0 new disagreements, 0 System 0 flips, 0 stale rows, 0 missing commits.
        checks = (
            "src/mishe_tauftauf/novice.py",
            "src/mishe_tauftauf/novice_text.py",
            "src/mishe_tauftauf/novice_cli.py",
        )
        for path in checks:
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), "ordinary")
                self.assertEqual(cr.system0([path, "tests/test_novice_round.py"]), "ordinary")
                # Exact files, not a novice* family: a sibling stays residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
        # The round runs inside the checkout, so a round step is not observation code:
        # a novice change that also moves dispatch code still goes to the model.
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/novice.py",
                                      "src/mishe_tauftauf/owed.py"]))

    def test_snapshot_reader_main_decides_without_a_model(self):
        # Whole-ledger replay 2026-12-31: 2 escalations settled (offers 0.46/0.49 and
        # finals both `ordinary`), 5 system1 rows re-derived `ordinary`, 0 new
        # disagreements, 0 System 0 flips, 0 stale rows, 0 missing commits.
        path = "rust/mishe-snapshot/src/main.rs"
        self.assertEqual(cr.system0([path]), "ordinary")
        self.assertEqual(cr.system0([path, "tests/test_snapshot.py"]), "ordinary")
        # Exact file, not a mishe-snapshot* family: a sibling stays residual.
        self.assertIsNone(cr.system0([path, "rust/mishe-snapshot/src/project.rs"]))
        # A snapshot change that also moves dispatch code still goes to the model.
        self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/owed.py"]))

    def test_ledger_backed_exact_lookups_decide_without_a_model(self):
        checks = (
            ("tools/house_view.py", "ordinary"),
            ("tools/network_devices.py", "ordinary"),
            ("tools/rssi_motion.py", "ordinary"),
            ("tools/household_collector.py", "ordinary"),
            ("tools/rssi_text.py", "ordinary"),
            ("tools/camera_signature.py", "ordinary"),
            ("tools/house_predict.py", "ordinary"),
            ("tools/map_priors.py", "ordinary"),
            ("checks-runner/observer-checks.py", "routine"),
            ("src/mishe_tauftauf/repo_change_signal.py", "dispatch-path"),
            ("src/mishe_tauftauf/engines.py", "dispatch-path"),
            ("src/mishe_tauftauf/model_policy.py", "dispatch-path"),
            ("src/mishe_tauftauf/router_text.py", "dispatch-path"),
            ("tools/delivery_view.py", "delivery-path"),
            ("src/mishe_tauftauf/memory_reading.py", "ordinary"),
            ("src/mishe_tauftauf/page_paths_text.py", "delivery-path"),
            ("src/mishe_tauftauf/fleet_budget.py", "ordinary"),
            ("src/mishe_tauftauf/verdict_text.py", "ordinary"),
            ("rust/mishe-role-view/src/main.rs", "ordinary"),
            ("src/mishe_tauftauf/core/supervisor.py", "dispatch-path"),
        )
        for path, label in checks:
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), label)
                self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), label)
                self.assertIsNone(cr.path_label(path + "\n"))
                # Exact files, not families: an unmatched sibling stays residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
                result = cr.classify("unrelated subject", [path], None)
                self.assertEqual((result["label"], result["source"]), (label, "system0"))
        # The signal producer's cautious label still conflicts with delivery code.
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/repo_change_signal.py",
                                      "src/mishe_tauftauf/release_promotion.py"]))

    def test_read_only_observation_lookups_decide_without_a_model(self):
        checks = (
            ("src/mishe_tauftauf/body_perception.py", "ordinary"),
            ("src/mishe_tauftauf/redmi10_stream.py", "ordinary"),
            ("tools/wake_view.py", "ordinary"),
            ("tools/household_features.py", "ordinary"),
            ("src/mishe_tauftauf/wall_text.py", "ordinary"),
        )
        for path, label in checks:
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), label)
                self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), label)
                self.assertIsNone(cr.path_label(path + "\n"))
                # Exact files, not families: a sibling stays residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
                result = cr.classify("unrelated subject", [path], None)
                self.assertEqual((result["label"], result["source"]), (label, "system0"))
        # wall_text is a text boundary, not a dispatch module: a wake change beside it
        # stays the model's residual, as the one dispatch-path answer on it showed.
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/wall_text.py", "src/mishe_tauftauf/wake.py"]))

    def test_retention_and_fleet_view_lookups_decide_without_a_model(self):
        # 2026-12-12 replay: retention_text 3/3 ordinary (1 newly settled) and
        # fleet_view 3/3 ordinary (2 newly settled), 0 disagreements, 0 flips.
        checks = (
            ("src/mishe_tauftauf/retention_text.py", "ordinary"),
            ("tools/fleet_view.py", "ordinary"),
        )
        for path, label in checks:
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), label)
                self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), label)
                self.assertIsNone(cr.path_label(path + "\n"))
                # Exact files, not families: a sibling stays residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
                result = cr.classify("unrelated subject", [path], None)
                self.assertEqual((result["label"], result["source"]), (label, "system0"))
        # fleet_budget is the ruled mirror beside fleet_view; its view beside
        # dispatch code still escalates, while a sibling view alone is ordinary.
        self.assertIsNone(cr.system0(["tools/fleet_view.py", "src/mishe_tauftauf/owed.py"]))

    def test_helper_lookups_decide_without_a_model(self):
        checks = (
            ("src/mishe_tauftauf/claude_quota_text.py", "ordinary"),
            ("src/mishe_tauftauf/disk_budget.py", "ordinary"),
            ("tools/network_speed.py", "ordinary"),
            ("tools/rssi_fingerprint.py", "ordinary"),
        )
        for path, label in checks:
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), label)
                self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), label)
                self.assertIsNone(cr.path_label(path + "\n"))
                # Exact files, not families: a sibling stays residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
                result = cr.classify("unrelated subject", [path], None)
                self.assertEqual((result["label"], result["source"]), (label, "system0"))

    def test_early_floor_lookup_decides_without_a_model(self):
        # Two unanimous dispatch-path answers: 0.99 (9d07bf0c) and 0.91 (0942b570).
        path = "src/mishe_tauftauf/early_floor.py"
        result = cr.classify("unrelated subject", [path], None)
        self.assertEqual((result["label"], result["source"]), ("dispatch-path", "system0"))
        self.assertIsNone(cr.path_label(path + "\n"))
        # Exact file, not a family: an unruled sibling stays with the model.
        self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
        # The fresh health commit's other paths already have rules, so it settles.
        self.assertEqual(cr.system0([path, "src/mishe_tauftauf/wake_memory.py",
                                     "tests/test_wake_memory.py"]), "dispatch-path")

    def test_replayed_exact_lookups_20261214(self):
        # Whole-ledger replay (3 972 rows): 107 residual rows settled, 0 System 0 flips,
        # 0 stale rows; 80 had a model offer and 73 matched the rule.
        checks = (
            ("src/mishe_tauftauf/wall_patch.py", "ordinary"),
            ("src/mishe_tauftauf/plant_view_boundary.py", "ordinary"),
            ("src/mishe_tauftauf/discovery.py", "ordinary"),
            ("tools/network_boundary.py", "ordinary"),
            ("src/mishe_tauftauf/revive.py", "dispatch-path"),
        )
        for path, label in checks:
            with self.subTest(path=path):
                self.assertEqual(cr.system0([path]), label)
                self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), label)
                # Exact files, not families: a sibling stays residual.
                self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
        # Two different non-routine labels stay residual even beside an exact-file rule:
        # wall_patch is ordinary, so a patch-gate commit that also moves release code
        # still goes to the model.
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/wall_patch.py",
                                      "src/mishe_tauftauf/release_promotion.py"]))
        # revive is dispatch-path, not delivery: it restarts wake and producer units.
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/revive.py",
                                      "src/mishe_tauftauf/delivery_requests.py"]))

    def test_role_view_manifest_lookup_decides_without_a_model(self):
        # Replayed 2026-12-15 (588 decided rows, --min-rows 2): 0 System 0 flips,
        # 0 escalations settled, 0 escape choices, 0 conflicts, 0 non-additive votes.
        self.assertEqual(cr.system0(["rust/mishe-role-view/Cargo.toml"]), "ordinary")
        self.assertEqual(cr.system0(["rust/mishe-role-view/Cargo.toml",
                                     "rust/mishe-role-view/src/main.rs"]), "ordinary")
        # Exact file, not the Cargo.toml family: a sibling manifest stays residual.
        self.assertIsNone(cr.system0(["rust/mishe-records/Cargo.toml"]))


    def test_host_stage_text_lookup_decides_without_a_model(self):
        # Replayed 2026-12-21 (727 decided rows): 5 unanimous ordinary model
        # answers, 4 newly settled, 0 disagreements, 0 System 0 flips, 3
        # escalations settled, 0 escape/conflict/non-additive votes.
        path = "src/mishe_tauftauf/host_stage_text.py"
        self.assertEqual(cr.system0([path]), "ordinary")
        self.assertEqual(cr.system0([path, "docs/decision-rungs.md"]), "ordinary")
        self.assertEqual(cr.system0([path, "src/mishe_tauftauf/discovery.py"]), "ordinary")
        self.assertIsNone(cr.path_label(path + "\n"))
        # Exact file, not a family: a sibling stays the model's residual.
        self.assertIsNone(cr.system0([path, "src/mishe_tauftauf/budget_producer.py"]))
        result = cr.classify("unrelated subject", [path], None)
        self.assertEqual((result["label"], result["source"]), ("ordinary", "system0"))

    def test_delivery_requests_is_delivery_not_dispatch(self):
        # delivery_requests.py is delivery work (enqueue/consume, patch/revert,
        # release_promotion), not dispatch. Two confident model labels (1.0, 0.89) on
        # that path say delivery-path; listing it in the dispatch pattern used to shadow
        # the delivery deliver\w* match, so both paths decide together now.
        self.assertEqual(cr.system0(["src/mishe_tauftauf/delivery_requests.py"]), "delivery-path")
        self.assertEqual(cr.system0(["src/mishe_tauftauf/delivery_requests.py",
                                      "src/mishe_tauftauf/release_promotion.py"]), "delivery-path")

    def test_ordinary_is_model_only_except_the_view_lookup(self):
        self.assertIn("ordinary", cr.CRITERIA)
        self.assertNotIn(dp.UNCLEAR, cr.CRITERIA)
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/budget_producer.py"]))
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/decision_provider.py"]))
        # The boundary decodes probe rows and writes nothing (2026-12-14 replay: 29 of
        # 31 model offers ordinary); the router that holds guard state stays residual.
        self.assertEqual(cr.system0(["tools/network_boundary.py"]), "ordinary")
        self.assertIsNone(cr.system0(["tools/network_router.py"]))
        # If the view changes alongside dispatch code, the residual still goes to the model.
        self.assertIsNone(cr.system0(["tools/network_view.py", "src/mishe_tauftauf/owed.py"]))
        # The delivery check alone is a rule; with dispatch code the residual still goes to the model.
        self.assertIsNone(cr.system0(["tools/delivery_check.py", "src/mishe_tauftauf/owed.py"]))

    def test_two_non_routine_rules_or_an_unmatched_path_are_the_residual(self):
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/owed.py",
                                      "src/mishe_tauftauf/release_promotion.py"]))
        self.assertIsNone(cr.system0(["docs/a.md", "src/mishe_tauftauf/budget_producer.py"]))
        self.assertIsNone(cr.system0(["src/mishe_tauftauf/budget_producer.py"]))
        self.assertIsNone(cr.system0([]))

    def test_delivery_check_lookup_requires_the_complete_filename(self):
        paths = ["tools/delivery_check.py\n"]
        self.assertIsNone(cr.system0(paths))
        result = cr.classify("unknown file", paths, None)
        self.assertEqual((result["label"], result["source"]), (None, "escalate"))

    def test_every_end_anchored_rule_rejects_a_trailing_newline(self):
        for path in ("src/mishe_tauftauf/owed.py\n", "tools/network_view.py\n", "notes.md\n"):
            with self.subTest(path=path):
                self.assertIsNone(cr.path_label(path))
                result = cr.classify("unknown file", [path], None)
                self.assertEqual((result["label"], result["source"]), (None, "escalate"))

    def test_rule_hit_never_calls_the_provider(self):
        calls = []

        def post(*args):
            calls.append(args)
            raise AssertionError("model must not run for a rule hit")

        result = cr.classify("docs: note", ["docs/x.md"], _provider(self.root), post=post)
        self.assertEqual((result["label"], result["source"]), ("routine", "system0"))
        self.assertEqual(calls, [])

    def test_subject_rule_settles_residual_delivery_without_a_model(self):
        calls = []

        def post(*args):
            calls.append(args)
            raise AssertionError("model must not run for a subject rule hit")

        for subject in ("delivery: re-arm the promotion gate", "release review: fresh eyes",
                        "release_promotion: retry the latch"):
            with self.subTest(subject=subject):
                result = cr.classify(subject, ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root), post=post)
                self.assertEqual((result["label"], result["source"], result["reason"]),
                                 ("delivery-path", "system0", "subject rule"))
        self.assertEqual(calls, [])

    def test_path_rule_beats_the_subject_rule(self):
        # Ledger counterexample: "delivery: the pin-delivery check ..." landed on
        # routine paths, and the byte-exact path rule settled it routine. Paths decide
        # first; the subject token only settles the path rule's residual.
        result = cr.classify("delivery: the pin-delivery check keeps the latch", ["docs/x.md"],
                             _provider(self.root), post=_post("delivery-path", 0.9))
        self.assertEqual((result["label"], result["source"], result["reason"]),
                         ("routine", "system0", "path rule"))

    def test_subject_rule_requires_an_area_token_with_a_colon(self):
        provider = _provider(self.root)
        no_colon = cr.classify("release notes for the week", ["src/mishe_tauftauf/budget_producer.py"], provider,
                               post=_post("ordinary", 0.9))
        self.assertEqual((no_colon["label"], no_colon["source"]), ("ordinary", "system1"))
        other_area = cr.classify("network: router load line", ["src/mishe_tauftauf/budget_producer.py"], provider,
                                 post=_post("ordinary", 0.9))
        self.assertEqual((other_area["label"], other_area["source"]), ("ordinary", "system1"))

    def test_engine_area_token_settles_the_residual_as_dispatch(self):
        # Ledger 2026-12-31: 56 rows with engine/engines/engine-boundary tokens, every
        # settled one dispatch-path. 92058b930 (engine_omp+engine_router+unruled
        # budget_producer) stayed residual for lack of this rule and the pointer is now
        # spent, so a settled case is the only one the gate can still observe.
        calls = []

        def post(*args):
            calls.append(args)
            raise AssertionError("model must not run for an exact engine-area token")

        for subject in ("engine: cool a spent account and fall through",
                        "engines: cap subagents through a per-run overlay",
                        "engine-boundary: decode a balance reading",
                        "engine(boundary): decode a balance reading"):
            with self.subTest(subject=subject):
                result = cr.classify(subject, ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root), post=post)
                self.assertEqual((result["label"], result["source"], result["reason"]),
                                 ("dispatch-path", "system0", "subject rule"))
        self.assertEqual(calls, [])

    def test_engine_subject_rule_is_exact_not_a_prefix(self):
        # engine_boundary.py is rule-ordinary by path and the undone boot attempt
        # (a945ec4b, never committed) was titled "engine_boundary: ...": a prefix rule
        # naming the engine would have settled that ordinary work dispatch-path.
        provider = _provider(self.root)
        for subject in ("engine_boundary: accept a negative balance as a reading",
                        "engineers: tidy the router note"):
            with self.subTest(subject=subject):
                result = cr.classify(subject, ["src/mishe_tauftauf/budget_producer.py"], provider,
                                     post=_post("ordinary", 0.9))
                self.assertEqual(result["source"], "system1")
                self.assertEqual(result["label"], "ordinary")

    def test_ordinary_area_token_settles_the_residual_as_ordinary(self):
        # Ledger 2026-12-31: every settled row carrying one of these tokens is ordinary
        # (cli 2/2 decided, clock_bound 10/10, map view 3/3, snapshot 6/6); the three
        # all-ordinary heads settle 2 historical escalations with 0 flips.
        calls = []

        def post(*args):
            calls.append(args)
            raise AssertionError("model must not run for an exact ordinary-area token")

        for subject in ("cli: add a read-only `mishe view ROLE`",
                        "clock_bound: memoize walk verdicts by offset",
                        "map view: draw the paused slice",
                        "snapshot: emit frame offsets"):
            with self.subTest(subject=subject):
                result = cr.classify(subject, ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root), post=post)
                self.assertEqual((result["label"], result["source"], result["reason"]),
                                 ("ordinary", "system0", "subject rule"))
        self.assertEqual(calls, [])
        # Exact tokens, not prefixes: a neighbouring area stays with the model.
        for subject in ("map: draw a pane", "clock: read the monotonic offset",
                        "snapshotter: tidy the reader", "cli-library: rename a module"):
            with self.subTest(subject=subject):
                result = cr.classify(subject, ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root),
                                     post=_post("dispatch-path", 0.9))
                self.assertEqual(result["source"], "system1")

    def test_residual_takes_a_confident_model_label(self):
        result = cr.classify("feed refactor", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root),
                             post=_post("dispatch-path", 0.9))
        self.assertEqual((result["label"], result["source"]), ("dispatch-path", "system1"))

    def test_decided_model_row_keeps_its_proposal_for_later_pairing(self):
        # A decided system1 row must keep the offer it decided on, or a mind's
        # later final_label can never be paired with it and the gate cannot be
        # calibrated on the rows it actually decided.
        result = cr.classify("feed refactor", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root),
                             post=_post("dispatch-path", 0.9))
        self.assertEqual((result["label"], result["source"]), ("dispatch-path", "system1"))
        self.assertEqual(result["proposed_label"], "dispatch-path")
        self.assertEqual(result["probabilities"]["dispatch-path"], 1.0)

    def test_low_confidence_or_escape_escalates(self):
        low = cr.classify("x", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root), post=_post("routine", 0.4))
        self.assertEqual((low["label"], low["source"]), (None, "escalate"))
        self.assertEqual(low["proposed_label"], "routine")
        self.assertEqual(low["probabilities"]["routine"], 1.0)
        escape = cr.classify("x", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root),
                             post=_post(dp.UNCLEAR, 0.95))
        self.assertEqual((escape["label"], escape["source"]), (None, "escalate"))
        self.assertEqual(escape["proposed_label"], dp.UNCLEAR)

    def test_ordinary_offer_decides_at_the_lower_gate_other_labels_do_not(self):
        # Per-label gate (2026-12-15): ordinary offers at 0.50 decide on the
        # paired agreement (47 of 49 at 0.50-0.70); the same confidence on any
        # other offer still escalates at the 0.70 gate.
        decided = cr.classify("x", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root),
                              post=_post("ordinary", 0.5))
        self.assertEqual(decided["proposed_label"], "ordinary")
        self.assertEqual(decided["probabilities"]["ordinary"], 1.0)
        below = cr.classify("x", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root),
                            post=_post("ordinary", 0.49))
        self.assertEqual((below["label"], below["source"]), (None, "escalate"))
        self.assertEqual(below["proposed_label"], "ordinary")
        for label in ("dispatch-path", "routine", "delivery-path"):
            held = cr.classify("x", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root),
                               post=_post(label, 0.6))
            self.assertEqual((held["label"], held["source"]), (None, "escalate"), label)
            self.assertEqual(held["proposed_label"], label)
            self.assertIn("below threshold", held["reason"])

    def test_failure_drill_missing_provider_escalates_not_defaults(self):
        result = cr.classify("x", ["src/mishe_tauftauf/budget_producer.py"], None)
        self.assertEqual((result["label"], result["source"]), (None, "escalate"))
        self.assertEqual(result["reason"], "no decision provider")
        self.assertNotIn("proposed_label", result)

    def test_missing_key_file_is_unknown_and_escalates(self):
        result = cr.classify("x", ["src/mishe_tauftauf/budget_producer.py"], _provider(self.root, key=False))
        self.assertEqual((result["label"], result["source"]), (None, "escalate"))

    def test_ledger_keeps_outcome_open_for_later_ground_truth(self):
        cr.record(self.root, "abc123", {"label": "routine", "source": "system0"}, now=1.0)
        row = json.loads((self.root / "decision-log" / "commit-risk.jsonl").read_text().splitlines()[0])
        self.assertEqual(row["sha"], "abc123")
        self.assertIsNone(row["outcome"])


class RecordNewTest(unittest.TestCase):
    def setUp(self):
        import subprocess
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name) / "repo"
        self.home = pathlib.Path(self.tmp.name) / "home"
        self.repo.mkdir()
        self.git = lambda *a: subprocess.run(["git", "-C", str(self.repo), *a], check=True,
                                             capture_output=True, text=True).stdout
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self._commit(["docs/a.md"], "docs: a")
        self._commit(["src/mishe_tauftauf/release_x.py"], "release: x")
        # Residual: budget_producer.py matches no rule, so no System 0 answer. The space checks -z parsing.
        self._commit(["tests/t one.py", "src/mishe_tauftauf/budget_producer.py"], "mixed: residual")
        # Residual paths, but the subject names the area: the subject rule settles it.
        self._commit(["src/mishe_tauftauf/budget_producer.py", "docs/delivery.md"], "delivery: residual named")

    def tearDown(self):
        self.tmp.cleanup()

    def _commit(self, paths, subject):
        for path in paths:
            target = self.repo / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(subject + path, encoding="utf-8")
            self.git("add", "--", path)
        self.git("commit", "-q", "-m", subject)

    def test_no_provider_records_system0_only_then_idempotent(self):
        rows = cr.record_new(self.repo, self.home, None)
        self.assertEqual([r["label"] for r in rows], ["routine", "delivery-path", "delivery-path"])
        self.assertEqual({r["source"] for r in rows}, {"system0"})
        self.assertEqual(cr.record_new(self.repo, self.home, None), [])
        self.assertEqual(len(cr.recorded_shas(self.home)), 3)

    def test_subject_rule_records_residual_without_a_provider_and_keeps_it_answered(self):
        rows = cr.record_new(self.repo, self.home, None)
        self.assertEqual([r["label"] for r in rows], ["routine", "delivery-path", "delivery-path"])
        self.assertEqual(rows[2]["reason"], "subject rule")
        self.assertEqual(cr.unanswered(self.repo, self.home, None), [self.git("rev-parse", "HEAD~1").strip()])

    def test_residual_is_answered_when_a_provider_exists(self):
        cr.record_new(self.repo, self.home, None)
        seen = {}

        def stub(subject, paths, provider, *, post=None, threshold=cr.THRESHOLD):
            seen["subject"], seen["paths"] = subject, paths
            return {"label": "dispatch-path", "source": "system1", "confidence": 0.9, "reason": "stub"}

        original = cr.classify
        cr.classify = stub
        try:
            rows = cr.record_new(self.repo, self.home, object())
        finally:
            cr.classify = original
        self.assertEqual([r["label"] for r in rows], ["dispatch-path"])
        self.assertEqual(seen["subject"], "mixed: residual")
        self.assertIn("tests/t one.py", seen["paths"])
        self.assertEqual(len(cr.recorded_shas(self.home)), 4)

    def test_unanswered_commit_is_not_recorded_so_a_later_pass_asks_again(self):
        def refused(subject, paths, provider, *, post=None, threshold=cr.THRESHOLD):
            return {"label": None, "source": "escalate", "confidence": None, "reason": "call refused"}

        original = cr.classify
        failures = {}
        cr.classify = refused
        try:
            self.assertEqual(cr.record_new(self.repo, self.home, object(), failures=failures), [])
        finally:
            cr.classify = original
        unresolved = self.git("rev-parse", "HEAD~1").strip()
        self.assertIn(unresolved, failures)
        self.assertEqual(set(failures.values()), {"call refused"})
        self.assertEqual(len(cr.recorded_shas(self.home)), 0)

    def test_two_concurrent_passes_do_not_append_duplicate_rows(self):
        # Both passes read the ledger before either appended, so each classified the
        # same residual commits; the second append made a duplicate row, and
        # record_final_label then refuses that sha (probe: 8 rows, 4 shas).
        import threading
        barrier = threading.Barrier(2)

        def stub(subject, paths, provider, *, post=None, threshold=cr.THRESHOLD):
            result = {"label": "ordinary", "source": "system1", "confidence": 0.9,
                      "reason": "stub", "proposed_label": "ordinary", "probabilities": {"ordinary": 0.9}}
            barrier.wait(5)  # both passes have read the ledger before either appends
            return result

        original = cr.classify
        cr.classify = stub
        written = []
        try:
            threads = [threading.Thread(target=lambda: written.append(len(cr.record_new(self.repo, self.home, object()))))
                       for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(10)
        finally:
            cr.classify = original
        shas = [row["sha"] for row in cr.text.load_rows(self.home / "decision-log" / "commit-risk.jsonl")]
        self.assertEqual(len(shas), len(set(shas)))
        # Each sha got exactly one row however the two passes interleaved, and the
        # pass reports only the rows it itself wrote.
        self.assertEqual(len(shas), 4)
        self.assertEqual(sum(written), 4)

    def test_a_merge_reads_the_paths_of_both_parents(self):
        # A merge has no diff against HEAD alone, so git show --name-only printed
        # nothing and the merge was escalated with n_paths 0 (ledger 5901e2cc5).
        self.git("checkout", "-q", "-b", "side")
        self._commit(["src/mishe_tauftauf/budget_producer.py"], "side: residual path")
        side = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", "-")
        self._commit(["tools/merge_probe.py"], "tools: main moves")
        self.git("merge", "-q", "--no-ff", "-m", "Merge side into main", side)
        sha = self.git("rev-parse", "HEAD").strip()
        subject, paths = cr.changed_paths(self.repo, sha)
        self.assertEqual(subject, "Merge side into main")
        # Each parent contributes its own diff; the merge introduced both paths.
        self.assertEqual(sorted(paths),
                         ["src/mishe_tauftauf/budget_producer.py", "tools/merge_probe.py"])
        self.assertEqual(len(paths), len(set(paths)))


class AdvisoryDutyTest(unittest.TestCase):
    """The duty's observation: UNKNOWN only for a missing provider or a service failing with cap room."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = pathlib.Path(self.tmp.name) / "repo"
        self.home = pathlib.Path(self.tmp.name) / "home"
        self.repo.mkdir()
        self.home.mkdir()
        self.fake = dataclasses.replace(_provider(self.home), daily_cap=10)
        originals = (dp.load_providers, dp.select, dp.calls_today, cr.unanswered, cr.record_new)
        self.addCleanup(self.tmp.cleanup)
        self.addCleanup(self._restore, originals)

    def _restore(self, originals):
        dp.load_providers, dp.select, dp.calls_today, cr.unanswered, cr.record_new = originals

    def _with_provider(self, calls, pending):
        dp.load_providers = lambda path: {}
        dp.select = lambda providers, name: self.fake
        dp.calls_today = lambda provider, day: calls
        cr.unanswered = lambda repo, home, provider, **kw: pending
        cr.record_new = lambda repo, home, provider, **kw: []

    def _budget(self, balance, observed_at, state="FRESH"):
        path = self.home / "engine" / "budget.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"routerai": {"decision": {
            "balance": balance, "state": state, "observed_at": observed_at}}}), encoding="utf-8")

    def test_unfunded_decision_rung_holds_a_stable_cause_and_skips_the_model(self):
        # 2027-01-01: hourly HTTP 402 made the failure SHAs and call counts differ each run, so
        # every commit-risk UNKNOWN was a new edge that woke system1 only to re-record the gap.
        now = 1_000_000.0
        self._budget(-0.00084, now)
        self._with_provider(calls=2, pending=["abc"])
        seen = {}

        def record(repo, home, provider, **kw):
            seen["provider"] = provider
            return []

        cr.record_new = record
        code, reason = cr.advisory_duty(self.repo, self.home, now=now)
        self.assertEqual(code, 3)
        self.assertIn("decision rung unfunded", reason)
        self.assertIsNone(seen["provider"])
        # Same cause even when the pending set changes: the producer writes no new edge.
        from mishe_tauftauf.producers import cause_key
        cr.unanswered = lambda repo, home, provider, **kw: ["abc", "def"]
        self.assertEqual(cause_key(reason), cause_key(cr.advisory_duty(self.repo, self.home, now=now)[1]))

    def test_stale_unfunded_budget_keeps_the_ordinary_failure_reason(self):
        now = 1_000_000.0
        self._budget(-0.00084, now - 3600)
        self._with_provider(calls=2, pending=["abc"])
        code, reason = cr.advisory_duty(self.repo, self.home, now=now)
        self.assertEqual(code, 3)
        self.assertIn("1 residual commits unanswered", reason)

    def test_missing_provider_config_is_unknown(self):
        code, reason = cr.advisory_duty(self.repo, self.home)
        self.assertEqual(code, 3)
        self.assertTrue(reason.startswith("UNKNOWN"))

    def test_unanswered_with_cap_room_is_unknown(self):
        self._with_provider(calls=2, pending=["abc"])
        code, reason = cr.advisory_duty(self.repo, self.home)
        self.assertEqual(code, 3)
        self.assertIn("1 residual commits unanswered", reason)

    def test_unanswered_unknown_names_the_provider_failure(self):
        self._with_provider(calls=2, pending=["abcdef0123456789"])

        def failed(repo, home, provider, *, failures=None, **kw):
            if failures is not None:
                failures["abcdef0123456789"] = "HTTP 429: slow down"
            return []

        cr.record_new = failed
        code, reason = cr.advisory_duty(self.repo, self.home)
        self.assertEqual(code, 3)
        self.assertIn("HTTP 429: slow down", reason)
        self.assertIn("abcdef012345", reason)

    def test_unanswered_with_cap_spent_is_green_and_states_the_no_answer(self):
        # The duty cannot tell "held by the cap" from "refused": record_new leaves both
        # unrecorded. 2026-12-31 the detail said "6 held by the daily cap" while all six
        # were HTTP 402 refusals, so the clause claims only what is known.
        self._with_provider(calls=10, pending=["abc"])
        code, reason = cr.advisory_duty(self.repo, self.home)
        self.assertEqual(code, 0)
        self.assertIn("1 unanswered by the service", reason)

    def test_fully_classified_pass_is_green_without_a_service_clause(self):
        self._with_provider(calls=10, pending=[])
        code, reason = cr.advisory_duty(self.repo, self.home)
        self.assertEqual(code, 0)
        self.assertNotIn("unanswered", reason)



class OutcomePairingDutyTest(unittest.TestCase):
    """The hourly duty pairs aged answers; a failed write degrades, never changes the verdict."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name) / "repo"
        self.home = pathlib.Path(self.tmp.name) / "home"
        (self.repo / "docs").mkdir(parents=True)
        (self.home / "decision-log").mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        for key, value in (("user.email", "t@example.invalid"), ("user.name", "t")):
            subprocess.run(["git", "-C", str(self.repo), "config", key, value], check=True)
        (self.repo / "docs" / "a.md").write_text("a", encoding="utf-8")
        subprocess.run(["git", "-C", str(self.repo), "add", "docs/a.md"], check=True)
        old = dict(os.environ, GIT_AUTHOR_DATE="2026-11-20T00:00:00 +0000",
                   GIT_COMMITTER_DATE="2026-11-20T00:00:00 +0000")
        subprocess.run(["git", "-C", str(self.repo), "commit", "-q", "-m", "docs: a"],
                       check=True, env=old)
        self.sha = subprocess.run(["git", "-C", str(self.repo), "rev-parse", "HEAD"],
                                  check=True, capture_output=True, text=True).stdout.strip()
        self.ledger = self.home / "decision-log" / "commit-risk.jsonl"
        row = {"sha": self.sha, "at": 1000, "label": "routine", "source": "system0", "outcome": None}
        self.ledger.write_text(json.dumps(row) + "\n", encoding="utf-8")
        self.original_duty = cr.advisory_duty
        cr.advisory_duty = lambda repo, home: (0, "GREEN: 0 classified this pass")
        self.addCleanup(self._restore)

    def _restore(self):
        cr.advisory_duty = self.original_duty

    def _run_main(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cr.main(["--home", str(self.home), "--repo", str(self.repo)])
        return code, out.getvalue()

    def test_main_pairs_an_aged_answer(self):
        code, output = self._run_main()
        self.assertEqual(code, 0)
        self.assertIn("1 outcomes paired", output)
        row = json.loads(self.ledger.read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual(row["outcome"], "clean")
        self.assertIn("fix-or-revert", row["outcome_basis"])

    def test_write_failure_keeps_the_verdict_and_the_ledger(self):
        before = self.ledger.read_text(encoding="utf-8")
        with patch.object(cr.outcomes, "write_outcomes", side_effect=OSError("read-only ledger")):
            code, output = self._run_main()
        self.assertEqual(code, 0)
        self.assertIn("outcome pairing unavailable (OSError)", output)
        self.assertEqual(self.ledger.read_text(encoding="utf-8"), before)

    def test_missing_ledger_reports_no_pairing(self):
        self.ledger.unlink()
        code, output = self._run_main()
        self.assertEqual(code, 0)
        self.assertNotIn("outcomes paired", output)
        self.assertNotIn("unavailable", output)

    def test_main_reports_rows_still_owed_a_pairing(self):
        escalation = {"sha": "esc1", "at": 2000, "label": None, "source": "escalate", "outcome": None,
                      "proposed_label": "routine", "probabilities": {"routine": 0.4}}
        with self.ledger.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(escalation) + "\n")
        code, output = self._run_main()
        self.assertEqual(code, 0)
        self.assertIn("1 row(s) still unpaired", output)


class FinalLabelTest(unittest.TestCase):
    """A mind's final label must join the model proposal without rewriting it."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.home = pathlib.Path(self._tmp.name)
        self.ledger = self.home / "decision-log" / "commit-risk.jsonl"
        self.ledger.parent.mkdir(parents=True)
        self.rows = [
            {"sha": "aaa", "at": 1.0, "outcome": None, "label": None, "source": "escalate",
             "confidence": 0.42, "reason": "low", "proposed_label": "routine",
             "probabilities": {"routine": 0.42}},
            {"sha": "bbb", "at": 2.0, "outcome": None, "label": "ordinary", "source": "system1",
             "confidence": 0.9, "reason": "decided"},
        ]
        self._write(self.rows)

    def tearDown(self):
        self._tmp.cleanup()

    def _write(self, rows):
        self.ledger.write_text("".join(json.dumps(row, sort_keys=True) + "\n" for row in rows), encoding="utf-8")

    def _read(self):
        return [json.loads(line) for line in self.ledger.read_text(encoding="utf-8").splitlines() if line]

    def test_pairs_a_decided_model_row_that_kept_its_proposal(self):
        # Rows the model decided (the 0.50 ordinary band included) must be
        # pairable too, or the gate's own decisions are never calibrated.
        self.rows[1]["proposed_label"] = "ordinary"
        self.rows[1]["probabilities"] = {"ordinary": 0.9}
        self._write(self.rows)
        self.assertTrue(cr.record_final_label(self.home, "bbb", "dispatch-path", now=5.0))
        rows = self._read()
        self.assertEqual((rows[1]["final_label"], rows[1]["final_label_at"]), ("dispatch-path", 5.0))
        self.assertEqual(rows[1]["label"], "ordinary")
        self.assertEqual(rows[1]["proposed_label"], "ordinary")
        self.assertEqual(rows[0], self.rows[0])

    def test_pairs_a_mind_label_without_touching_model_evidence(self):
        self.assertTrue(cr.record_final_label(self.home, "aaa", "dispatch-path", now=3.0))
        rows = self._read()
        self.assertEqual([row["sha"] for row in rows], ["aaa", "bbb"])
        self.assertEqual((rows[0]["final_label"], rows[0]["final_label_at"]), ("dispatch-path", 3.0))
        self.assertEqual(rows[0]["proposed_label"], "routine")
        self.assertEqual(rows[0]["probabilities"], {"routine": 0.42})
        self.assertIsNone(rows[0]["label"])
        self.assertEqual(rows[1], self.rows[1])
        self.assertFalse(cr.record_final_label(self.home, "aaa", "dispatch-path", now=4.0))
        self.assertEqual(self._read()[0]["final_label_at"], 3.0)

    def test_escape_final_label_is_recorded(self):
        self.assertTrue(cr.record_final_label(self.home, "aaa", dp.UNCLEAR))
        self.assertEqual(self._read()[0]["final_label"], dp.UNCLEAR)

    def test_independent_read_keeps_the_recorded_pairing(self):
        self.assertTrue(cr.record_final_label(self.home, "aaa", "dispatch-path", now=3.0))
        self.assertTrue(cr.record_independent_read(
            self.home, "aaa", "ordinary", reader="witness",
            reason="diff is reporting only", now=6.0))
        row = self._read()[0]
        self.assertEqual((row["final_label"], row["final_label_at"]), ("dispatch-path", 3.0))
        self.assertEqual((row["independent_label"], row["independent_reader"]), ("ordinary", "witness"))
        self.assertEqual((row["independent_reason"], row["independent_at"]),
                         ("diff is reporting only", 6.0))
        self.assertFalse(cr.record_independent_read(
            self.home, "aaa", "ordinary", reader="witness", reason="again"))
        with self.assertRaises(ValueError):
            cr.record_independent_read(self.home, "aaa", "routine", reader="witness", reason="different")
        with self.assertRaises(ValueError):
            cr.record_independent_read(self.home, "aaa", "ordinary", reader="", reason="no reader")
        with self.assertRaises(ValueError):
            cr.record_independent_read(self.home, "aaa", "ordinary", reader="witness", reason="")
        rows = self._read()
        rows[1]["proposed_label"] = "ordinary"
        self._write(rows)
        with self.assertRaises(ValueError):
            cr.record_independent_read(self.home, "bbb", "ordinary", reader="witness", reason="unpaired")

    def test_cli_records_an_independent_read(self):
        from mishe_tauftauf import commit_risk_final
        self.assertTrue(cr.record_final_label(self.home, "aaa", "dispatch-path"))
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = commit_risk_final.main([
                "--home", str(self.home), "--sha", "aaa", "--label", "ordinary",
                "--independent-reader", "witness", "--reason", "diff"])
        self.assertEqual(code, 0)
        row = self._read()[0]
        self.assertEqual((row["final_label"], row["independent_label"]), ("dispatch-path", "ordinary"))
        self.assertIn("independent read recorded aaa ordinary", out.getvalue())
        with self.assertRaises(SystemExit):
            commit_risk_final.main([
                "--home", str(self.home), "--sha", "aaa", "--label", "ordinary",
                "--independent-reader", "witness"])

    def test_concurrent_final_labels_do_not_drop_a_pairing(self):
        # Two minds sweeping the pairing debt at once each load the ledger, edit
        # one row and replace the file. Without a shared lock the second replace
        # erases the first pairing while its caller still printed "recorded".
        import threading
        import time
        self.rows[1]["proposed_label"] = "ordinary"
        self.rows[1]["probabilities"] = {"ordinary": 0.9}
        self._write(self.rows)
        entered, release = threading.Event(), threading.Event()
        original = cr.state_files.write_text_atomic
        calls = []

        def slow_write(path, text):
            calls.append(path)
            if len(calls) == 1:
                entered.set()
                release.wait(5)
            original(path, text)

        errors = []

        def label(sha, value):
            try:
                cr.record_final_label(self.home, sha, value)
            except Exception as exc:  # pragma: no cover - failure detail
                errors.append(exc)

        with patch.object(cr.state_files, "write_text_atomic", side_effect=slow_write):
            first = threading.Thread(target=label, args=("aaa", "dispatch-path"))
            first.start()
            self.assertTrue(entered.wait(5))
            second = threading.Thread(target=label, args=("bbb", "ordinary"))
            second.start()
            time.sleep(0.3)  # the second writer reaches the lock, or finishes if unlocked
            release.set()
            first.join(5)
            second.join(5)
        self.assertEqual(errors, [])
        rows = {row["sha"]: row for row in self._read()}
        self.assertEqual(rows["aaa"].get("final_label"), "dispatch-path")
        self.assertEqual(rows["bbb"].get("final_label"), "ordinary")

    def test_refuses_missing_wrong_and_conflicting_rows(self):
        self.assertTrue(cr.record_final_label(self.home, "aaa", "dispatch-path"))
        before = self.ledger.read_text(encoding="utf-8")
        for sha, label in (("zzz", "routine"), ("aaa", "not-a-label"), ("bbb", "routine"), ("aaa", "ordinary")):
            with self.assertRaises(ValueError):
                cr.record_final_label(self.home, sha, label)
            self.assertEqual(self.ledger.read_text(encoding="utf-8"), before)
        rows = self._read()
        rows[0].pop("proposed_label")
        self._write(rows)
        with self.assertRaises(ValueError):
            cr.record_final_label(self.home, "aaa", "routine")

    def test_cli_records_and_reports_failure(self):
        from mishe_tauftauf import commit_risk_final
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = commit_risk_final.main(["--home", str(self.home), "--sha", "aaa", "--label", "ordinary"])
        self.assertEqual((code, self._read()[0]["final_label"]), (0, "ordinary"))
        self.assertIn("recorded aaa ordinary", out.getvalue())
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = commit_risk_final.main(["--home", str(self.home), "--sha", "bbb", "--label", "ordinary"])
        self.assertEqual(code, 2)
        self.assertIn("FAIL", out.getvalue())


class PairingDebtTest(unittest.TestCase):
    """The duty's unpaired count names only rows a mind can actually pair."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = pathlib.Path(self._tmp.name)
        self.ledger = self.home / "decision-log" / "commit-risk.jsonl"
        self.ledger.parent.mkdir(parents=True)
        self.now = 100_000.0

    def _write(self, rows):
        self.ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def test_counts_pairable_unpaired_rows_and_their_oldest_age(self):
        base = {"outcome": None, "label": None, "source": "escalate"}
        self._write([
            dict(base, sha="old", at=self.now - 7200, proposed_label="routine"),
            dict(base, sha="new", at=self.now - 3600, proposed_label="dispatch-path"),
            # legacy row without a proposal: no mind can pair it, so it is not owed
            dict(base, sha="legacy", at=self.now - 90000),
            # already paired
            dict(base, sha="paired", at=self.now - 8000, proposed_label="routine", final_label="ordinary"),
            # decided by the model: the low gate's own sample, still pairable
            {"sha": "decided", "at": self.now - 5000, "outcome": None, "label": "ordinary",
             "source": "system1", "proposed_label": "ordinary", "confidence": 0.55},
            # decided and already paired
            {"sha": "decided-paired", "at": self.now - 9000, "outcome": None, "label": "ordinary",
             "source": "system1", "proposed_label": "ordinary", "confidence": 0.55, "final_label": "ordinary"},
            # a path-rule row keeps no proposal, so nothing can pair it
            {"sha": "rule", "at": self.now - 9000, "outcome": None, "label": "routine", "source": "system0"},
        ])
        self.assertEqual(cr.pairing_debt(self.home, now=self.now), (3, 2.0))

    def test_missing_ledger_owes_nothing(self):
        self.assertEqual(cr.pairing_debt(self.home, now=self.now), (0, None))

if __name__ == "__main__":
    unittest.main()
