"""The escalation-evidence detector must fail on lost calibration data, not on legacy rows."""

import importlib.util
import itertools
import json
import random
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "commit_risk_escalation_evidence", REPO / "checks/commit-risk-escalation-evidence.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

SINCE = 1796009650.3255117


def _home(tmp_path, *rows):
    ledger = tmp_path / "decision-log" / "commit-risk.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return tmp_path


def _escalation(**overrides):
    row = {
        "sha": "abc123", "at": SINCE + 10, "source": "escalate", "label": None,
        "proposed_label": "dispatch-path", "probabilities": {"dispatch-path": 0.73},
    }
    row.update(overrides)
    return row


def test_valid_row_passes_and_legacy_or_non_escalation_rows_are_ignored(tmp_path):
    home = _home(
        tmp_path,
        {"sha": "legacy", "at": SINCE - 1, "source": "escalate", "label": None},
        {"sha": "model", "at": SINCE + 1, "source": "system1", "label": "ordinary"},
        _escalation(),
    )
    assert check.evaluate(home)[0] == 0


def test_escape_answer_is_valid_evidence(tmp_path):
    home = _home(tmp_path, _escalation(proposed_label="unclear"))
    assert check.evaluate(home)[0] == 0



def test_final_label_is_counted_and_bad_final_label_fails(tmp_path):
    code, detail = check.evaluate(_home(tmp_path, _escalation(final_label="routine")))
    assert code == 0 and "1 paired" in detail
    code, detail = check.evaluate(_home(tmp_path, _escalation(final_label="  ")))
    assert code == 2 and "final_label" in detail


def _decided_ordinary(**overrides):
    row = {
        "sha": "decided1", "at": SINCE + 10, "source": "system1", "label": "ordinary",
        "confidence": 0.6, "proposed_label": "ordinary",
        "probabilities": {"ordinary": 0.6},
    }
    row.update(overrides)
    return row


def test_decided_ordinary_band_is_reported_with_its_pairing(tmp_path):
    # The rows the 0.50 ordinary gate actually decides are the gate's own
    # calibration sample: the detail must count them and their paired
    # agreement, or "watch fresh agreement" reads nothing. A legacy decided
    # row without a proposal is ignored, and a 0.9 decided row is outside
    # the band and not counted.
    home = _home(
        tmp_path,
        _escalation(),
        _decided_ordinary(sha="band-agree", final_label="ordinary"),
        _decided_ordinary(sha="band-miss", confidence=0.55, final_label="routine"),
        _decided_ordinary(sha="band-unpaired", confidence=0.65),
        _decided_ordinary(sha="above-band", confidence=0.9, final_label="ordinary"),
        {"sha": "legacy", "at": SINCE + 10, "source": "system1", "label": "ordinary",
         "confidence": 0.6},
    )
    code, detail = check.evaluate(home)
    assert code == 0
    # Both paired rows propose `ordinary` (band-miss only changes the mind's final
    # label), so the per-offer split must read 1 of 2 under that one offer.
    assert ("; decided ordinary at 0.5-0.7 gate: 3 row(s), 2 paired, 1 of 2 agree "
            "(by offer `ordinary` 1 of 2), at the 80% line P(X<=1) = 0.36, by outcome 0 of 0 followed (3 still inside the 72 h window; "
            "lower is better), against aged ordinary rows: 0 of 0 followed in the band, "
            "0 of 0 at the 0.7 gate (one-sided p=1.000 on the band following more)") in detail


def test_decided_rows_report_agreement_per_label(tmp_path):
    # The gate above 0.7 is calibrated by the model's own decided rows, and a weak
    # label must stay visible beside the pooled escalation rate. Count all decided
    # rows, including unpaired and legacy ones, while pairing each on its label.
    home = _home(
        tmp_path,
        _escalation(),
        {"sha": "d1", "at": SINCE + 10, "source": "system1", "label": "dispatch-path",
         "confidence": 0.8, "final_label": "dispatch-path"},
        {"sha": "d2", "at": SINCE + 10, "source": "system1", "label": "dispatch-path",
         "confidence": 0.8, "final_label": "ordinary"},
        {"sha": "d3", "at": SINCE + 10, "source": "system1", "label": "ordinary",
         "confidence": 0.6, "final_label": "ordinary"},
        {"sha": "d4", "at": SINCE + 10, "source": "system1", "label": "routine",
         "confidence": 0.75},
    )
    code, detail = check.evaluate(home)
    assert code == 0
    assert ("decided system1 rows: 4 row(s), 3 paired, 2 agree "
            "(by label `dispatch-path` 1 of 2 paired (2 decided), "
            "`ordinary` 1 of 1 paired (1 decided), "
            "`routine` 0 of 0 paired (1 decided))") in detail


def test_independent_label_overrides_the_recorded_pairing(tmp_path):
    row = _decided_ordinary(sha="band", final_label="dispatch-path",
                            independent_label="ordinary",
                            independent_reader="witness", independent_reason="diff")
    home = _home(tmp_path, _escalation(), row)
    code, detail = check.evaluate(home)
    assert code == 0
    assert ("decided ordinary at 0.5-0.7 gate: 1 row(s), 1 paired, 1 of 1 agree "
            "(by offer `ordinary` 1 of 1)") in detail
    paired, _scored, _aged = check.band_evidence(home)
    assert [r["sha"] for r in paired] == ["band"]
    assert check.effective_label(paired[0]) == "ordinary"


def test_bad_independent_label_fails(tmp_path):
    home = _home(
        tmp_path,
        _escalation(),
        _decided_ordinary(sha="bad", final_label="ordinary", independent_label="  "),
    )
    code, detail = check.evaluate(home)
    assert code == 2 and "independent_label" in detail


def test_bad_final_label_on_a_decided_row_fails(tmp_path):
    home = _home(
        tmp_path,
        _escalation(),
        {"sha": "bad", "at": SINCE + 10, "source": "system1", "label": "ordinary",
         "confidence": 0.6, "final_label": "  "},
    )
    code, detail = check.evaluate(home)
    assert code == 2 and "final_label" in detail


def test_decided_ordinary_band_without_proposal_is_not_failed(tmp_path):
    # Legacy decided rows predate proposal retention; failing them would
    # make the detector red over rows no future write can repair.
    home = _home(tmp_path, _escalation(),
                 {"sha": "legacy", "at": SINCE + 10, "source": "system1",
                  "label": "ordinary", "confidence": 0.6})
    code, detail = check.evaluate(home)
    assert code == 0
    assert ("decided ordinary at 0.5-0.7 gate: 0 row(s), 0 paired, 0 of 0 agree "
            "(by offer none paired), at the 80% line P(X<=0) = 1.00, by outcome 0 of 0 followed (0 still inside the 72 h window; "
            "lower is better)") in detail


def test_decided_ordinary_band_counts_its_outcome_without_a_mind_label(tmp_path):
    # The band's consequence side fills by itself: an aged decided row carries a
    # fix-or-revert outcome with no final_label, so counting only paired rows would
    # read "0 of 0 agree" while real outcomes exist. ``followed`` is the bad one.
    home = _home(tmp_path, _escalation(),
                 _decided_ordinary(sha="aged-followed", outcome="followed"),
                 _decided_ordinary(sha="aged-clean", confidence=0.55, outcome="clean"),
                 _decided_ordinary(sha="young", confidence=0.65, outcome=None))
    code, detail = check.evaluate(home)
    assert code == 0
    assert ("decided ordinary at 0.5-0.7 gate: 3 row(s), 0 paired, 0 of 0 agree "
            "(by offer none paired), at the 80% line P(X<=0) = 1.00, by outcome 1 of 2 followed (1 still inside the 72 h window; "
            "lower is better), against aged ordinary rows: 1 of 2 followed in the band, "
            "0 of 0 at the 0.7 gate (one-sided p=1.000 on the band following more)") in detail


def test_tail_at_is_the_lower_binomial_tail():
    # The live band read 25 of 32 agreed: P(X <= 25 | p 0.8) = 0.46, so the count
    # is no evidence against the line; at p 0.9 the same count is 0.036, the
    # strongest reading the sample can give. No rows means no evidence (1.0).
    assert abs(check._tail_at(25, 32, 0.8) - 0.4645) < 1e-3
    assert abs(check._tail_at(25, 32, 0.9) - 0.0358) < 1e-3
    assert check._tail_at(0, 0, 0.8) == 1.0
    # Every row agreeing can never be evidence against the line.
    assert check._tail_at(32, 32, 0.8) == 1.0


def test_band_offer_split_keeps_each_offer_apart(tmp_path):
    # The band pools every offer under the 0.50 cut, so one strong label could hide a
    # weak one. Two paired `ordinary` offers that agree and one paired `routine`
    # offer that does not must read as `ordinary` 2 of 2, `routine` 0 of 1, not 2 of 3.
    home = _home(tmp_path, _escalation(),
                 _decided_ordinary(sha="a1", final_label="ordinary"),
                 _decided_ordinary(sha="a2", confidence=0.55, final_label="ordinary"),
                 _decided_ordinary(sha="b1", confidence=0.65, proposed_label="routine",
                                   final_label="ordinary"))
    code, detail = check.evaluate(home)
    assert code == 0
    assert ("3 row(s), 3 paired, 2 of 3 agree (by offer `ordinary` 2 of 2, `routine` 0 of 1), "
            "at the 80% line P(X<=2) = 0.49, by outcome 0 of 0 followed") in detail


def test_band_outcome_is_compared_with_the_rows_the_model_decides(tmp_path):
    # "0 of 2 followed" inside a ten-row band reads as harmless on its own, but the band
    # is a slice of the 0.5 cut and cannot be compared with itself. The like-for-like
    # control is the aged rows above the 0.7 gate: a band that follows more than those
    # is what would argue the low gate is too permissive. A young row stays out of both.
    home = _home(tmp_path, _escalation(),
                 _decided_ordinary(sha="band-clean", confidence=0.6, outcome="clean"),
                 _decided_ordinary(sha="band-followed", confidence=0.55, outcome="followed"),
                 _decided_ordinary(sha="band-young", confidence=0.65, outcome=None),
                 _decided_ordinary(sha="gate-clean", confidence=0.9, outcome="clean"),
                 _decided_ordinary(sha="gate-clean-2", confidence=0.75, outcome="clean"),
                 _decided_ordinary(sha="gate-followed", confidence=0.99, outcome="followed"))
    code, detail = check.evaluate(home)
    assert code == 0
    assert ("against aged ordinary rows: 1 of 2 followed in the band, "
            "1 of 3 at the 0.7 gate (one-sided p=0.700 on the band following more)") in detail


def test_upper_tail_reads_the_band_split_as_a_number():
    # The live control read 3 of 23 followed in the band against 41 of 437 at the gate:
    # one-sided p 0.38, so the raw fractions are not a reversal. An empty side, or every
    # row on both sides following, has no contrast and reads p 1.
    assert abs(check._upper_tail(3, 23, 41, 437) - 0.3806) < 1e-3
    assert check._upper_tail(0, 0, 0, 0) == 1.0
    assert check._upper_tail(4, 4, 4, 4) == 1.0
    # Every band row following and none at the gate is the strongest split the sample can
    # give: 1 / C(10, 5) over five band rows in ten.
    assert abs(check._upper_tail(5, 5, 0, 5) - 1 / 252) < 1e-9


def test_chance_agreement_is_exact_under_the_permutation_null():
    # One repeated final: two offers match it and one cannot, whatever the order.
    assert check._chance_agreement(["a", "a", "b"], ["a", "a", "a"]) == (2.0, 1.0)
    # Two distinct finals against two matching offers: 2 of the 2 assignments agree
    # fully, so the expected count is 1 and the one-sided p is 1/2.
    expected, p_value = check._chance_agreement(["a", "b"], ["a", "b"])
    assert (expected, p_value) == (1.0, 0.5)
    # Four finals, four matching offers: 4! = 24 assignments, only one agrees fully.
    expected, p_value = check._chance_agreement(["a", "b", "c", "d"], ["a", "b", "c", "d"])
    assert expected == 1.0 and p_value == 1 / 24


def _brute_null(proposed, finals):
    """The same null by walking every distinct permutation of the finals."""
    assignments = set(itertools.permutations(finals))
    observed = sum(1 for p, f in zip(proposed, finals) if p == f)
    hits = [sum(1 for p, f in zip(proposed, perm) if p == f) for perm in assignments]
    return sum(hits) / len(hits), sum(1 for h in hits if h >= observed) / len(hits)


def test_chance_agreement_matches_a_brute_force_walk_of_the_same_null():
    # The closed form replaced a walk over every remaining label multiset, which grew
    # past the observer runner's 180 s bound at 174 paired rows (2026-12-18). It must
    # still be the same exact null, so every small mix is checked against the walk.
    generator = random.Random(7)
    for _ in range(60):
        rows = generator.randint(1, 6)
        labels = ["a", "b", "c"][:generator.randint(1, 3)]
        finals = [generator.choice(labels) for _ in range(rows)]
        proposed = [generator.choice(labels) for _ in range(rows)]
        expected, p_value = check._chance_agreement(proposed, finals)
        brute_expected, brute_p = _brute_null(proposed, finals)
        assert abs(expected - brute_expected) < 1e-9
        assert abs(p_value - brute_p) < 1e-9


def test_chance_agreement_with_no_shared_label_is_certain():
    # No shuffled final can ever equal an offer, so the observation is not surprising.
    assert check._chance_agreement(["a", "b"], ["c", "c"]) == (0.0, 1.0)


def test_chance_agreement_stays_far_inside_the_runner_bound_on_a_grown_ledger():
    # 174 paired rows over five labels took 3 m 54 s as a multiset walk, so the runner
    # cut it at 180 s every cycle and the entry read UNKNOWN. The closed form must stay
    # far inside that bound and must not grow with the label mix.
    generator = random.Random(11)
    finals = [generator.choice(["ordinary"] * 102 + ["dispatch-path"] * 37 + ["unclear"] * 16
                               + ["routine"] * 10 + ["delivery-path"] * 9) for _ in range(174)]
    proposed = [generator.choice(["ordinary", "dispatch-path", "unclear", "routine"])
                for _ in range(174)]
    started = time.monotonic()
    expected, p_value = check._chance_agreement(proposed, finals)
    assert time.monotonic() - started < 2.0
    assert 0.0 <= p_value <= 1.0 and expected > 0


def test_paired_detail_reports_the_chance_baseline(tmp_path):
    home = _home(tmp_path, _escalation(final_label="routine"))
    code, detail = check.evaluate(home)
    assert code == 0
    assert "0 agree with the offer, 1 disagree" in detail
    assert "0.0 expected by chance, one-sided p=1.00" in detail


def test_paired_detail_reports_the_constant_answer_baseline(tmp_path):
    # The permutation null asks whether the offer knows which row is which. Here the
    # offer is right on the two repeated rows and wrong on the third, which is exactly
    # what always answering the majority final label would score, so the baseline line
    # must show that a small p alone is not skill above a constant.
    rows = [_escalation(proposed_label="ordinary", final_label="ordinary"),
            _escalation(proposed_label="ordinary", final_label="ordinary"),
            _escalation(proposed_label="ordinary", final_label="dispatch-path")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "2 agree with the offer, 1 disagree" in detail
    assert "a constant 'ordinary' would agree 2 (0.67)" in detail


def test_brier_reads_the_whole_record_not_just_the_offered_label():
    # Two rows both disagree with the mind, so agreement scores them alike: one put
    # all its mass on the wrong option, the other split it toward the right one.
    # The Brier score must separate them: 2.0 for the confident miss (1 off the
    # wrong option, 1 off the mind's), 0.5 for the split (0.25 off each option).
    rows = [({"routine": 1.0}, "ordinary"), ({"routine": 0.5, "ordinary": 0.5}, "ordinary")]
    assert check._brier(rows) == (1.25, 2, 0.0, 0.0)
    # A record with no finite number is left out, never counted as perfect.
    assert check._brier([({"routine": "high"}, "ordinary"), ({"ordinary": 0.0}, "ordinary")]) == (1.0, 1, 0.0, 0.0)


def test_brier_baselines_separate_base_rates_from_a_constant():
    # The record splits its mass between the majority label and the mind's answer,
    # so it beats the majority constant but loses to base rates: both baselines
    # must be printed, since only the constant one says whether the record carries
    # anything a fixed word does not.
    rows = [({"ordinary": 0.6, "routine": 0.4}, "ordinary"),
            ({"ordinary": 0.6, "routine": 0.4}, "ordinary"),
            ({"ordinary": 0.6, "routine": 0.4}, "routine")]
    score, n, one_hot, frequency = check._brier(rows)
    assert n == 3
    assert round(score, 4) == round(1.36 / 3, 4)   # 0.72 off each row, averaged
    assert round(one_hot, 4) == round(2 / 3, 4)    # the 2-of-3 constant
    assert round(frequency, 4) == round(4 / 9, 4)  # answering at the label frequencies
    assert frequency < score < one_hot
    # A record with no finite number contributes to no figure, not just the score.
    assert check._brier([({"routine": "high"}, "ordinary"), ({"ordinary": 0.0}, "ordinary")]) == (1.0, 1, 0.0, 0.0)


def test_paired_detail_reports_the_brier_score(tmp_path):
    # One paired row whose record is certain and right: the score is 0 and the count
    # is one, printed beside the agreement line so a well-agreed sample is not read
    # as well-calibrated on the agreement count alone.
    home = _home(tmp_path, _escalation(probabilities={"dispatch-path": 1.0},
                                      final_label="dispatch-path"))
    code, detail = check.evaluate(home)
    assert code == 0
    assert "Brier 0.000 over 1 probability record(s)" in detail


def test_escape_label_rows_are_split_from_named_labels_by_outcome(tmp_path):
    # The escape answer is a partition, not a band: a mind saying "none of these fit"
    # is not a low-confidence named answer, and pooling it into the agreement count
    # hides that those rows follow up far more often. Eight escape rows, four of them
    # followed, against forty named rows, none followed: the split must read that, with
    # a p small enough to exclude the pooled rate.
    rows = [_escalation(sha=f"esc{i}", proposed_label="ordinary", final_label="unclear",
                        outcome="followed" if i < 4 else "clean") for i in range(8)]
    rows += [_escalation(sha=f"named{i}", proposed_label="ordinary", final_label="ordinary",
                         outcome="clean") for i in range(40)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert ("a mind that recorded `unclear` saw 4 of 8 followed against 0 of 40 for every "
            "named label (two-sided p<0.001)") in detail


def test_escape_split_prints_the_stratified_reading_when_bands_differ(tmp_path):
    # Two populated bands. Pooled, escape is 1 of 2 followed against 0 of 2 named; but
    # inside each band the table is 1 of 1 against 0 of 1, which is no split at all:
    # the pooled p must not be the only reading printed.
    rows = [_escalation(sha="esc-hi", proposed_label="ordinary", final_label="unclear",
                        confidence=0.6, outcome="followed"),
            _escalation(sha="esc-lo", proposed_label="ordinary", final_label="unclear",
                        confidence=0.3, outcome="clean")]
    rows += [_escalation(sha="named-hi", proposed_label="ordinary", final_label="ordinary",
                         confidence=0.6, outcome="clean"),
             _escalation(sha="named-lo", proposed_label="ordinary", final_label="ordinary",
                         confidence=0.3, outcome="clean")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "within confidence bands 1 of 2 against 0 of 2 (two-sided p=1.000)" in detail



def test_stratified_fisher_skips_bands_with_an_empty_margin():
    # A band with named rows only has no comparison; pooling its margin would read the
    # escape side as larger than it is. Two real bands, both exactly the observed split.
    strata = {"a": [1, 2, 1, 2], "b": [1, 2, 1, 2], "c": [0, 0, 5, 5]}
    assert check._stratified_fisher(strata) == (2, 4, 2, 4, 1.0)
    assert check._stratified_fisher({"c": [0, 0, 5, 5]}) == (0, 0, 0, 0, 1.0)


def test_escape_split_is_absent_when_one_side_is_empty(tmp_path):
    # "4 of 4 against 0 of 0" would read as a measured split with no comparison behind
    # it. An unscored window or a single-group sample prints nothing rather than a p of 1.
    only_named = [_escalation(sha=f"n{i}", proposed_label="ordinary", final_label="ordinary",
                              outcome="clean") for i in range(3)]
    code, detail = check.evaluate(_home(tmp_path, *only_named))
    assert code == 0 and "a mind that recorded" not in detail
    only_escape = [_escalation(sha="e1", proposed_label="ordinary", final_label="unclear",
                               outcome="followed")]
    code, detail = check.evaluate(_home(tmp_path, *only_escape))
    assert code == 0 and "a mind that recorded" not in detail


def test_newest_names_the_last_offer_and_the_last_pairing_separately(tmp_path):
    # The wall decides whether the paired sample moved by comparing "newest paired":
    # an unpaired offer is newer here, so "newest" alone would read as a changed sample.
    rows = [_escalation(at=SINCE + 10, final_label="dispatch-path"),
            _escalation(at=SINCE + 20)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert f"newest {SINCE + 20:.3f}; newest paired {SINCE + 10:.3f}" in detail
    code, detail = check.evaluate(_home(tmp_path, _escalation(at=SINCE + 20)))
    assert code == 0 and detail.endswith(f"newest {SINCE + 20:.3f}")

def test_paired_detail_reports_agreement_per_offer(tmp_path):
    # Raw agreement hides which offer minds accept: 'ordinary' is kept twice and
    # 'routine' overridden once, and the line must show both, not just 2 of 3.
    rows = [_escalation(proposed_label="ordinary", final_label="ordinary"),
            _escalation(proposed_label="ordinary", final_label="ordinary"),
            _escalation(proposed_label="routine", final_label="ordinary")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "by offer 'ordinary' 2 of 2 agree, 'routine' 0 of 1 agree" in detail


def test_offer_line_splits_by_offer_text_only_when_both_eras_have_rows(tmp_path):
    # Pooled, 'dispatch-path' reads 1 of 3. Split, the old text kept its 1 and the
    # new text lost both: that is a criteria-text reading, not a threshold one, so
    # the line must show it. An offer seen under one text only stays pooled.
    rows = [_escalation(at=check.CRITERIA_CHANGE - 1, proposed_label="dispatch-path",
                        final_label="dispatch-path"),
            _escalation(at=check.CRITERIA_CHANGE, proposed_label="dispatch-path",
                        final_label="ordinary"),
            _escalation(at=check.CRITERIA_CHANGE + 1, proposed_label="dispatch-path",
                        final_label="routine"),
            _escalation(proposed_label="ordinary", final_label="ordinary")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "'dispatch-path' 1 of 3 agree chosen 0.73 (old 1 of 1, 2026-12-12 text 0 of 2)" in detail
    assert "'ordinary' 1 of 1 agree;" in detail
    assert "'ordinary' 1 of 1 agree (" not in detail

def test_offer_line_shows_the_confidence_range_it_was_offered_at(tmp_path):
    # An offer minds override only at low confidence argues the threshold already
    # escalates it correctly; the range must be visible beside the count.
    rows = [_escalation(proposed_label="routine", confidence=0.2, final_label="ordinary"),
            _escalation(proposed_label="routine", confidence=0.6, final_label="ordinary"),
            _escalation(proposed_label="delivery-path", confidence=0.5, final_label="delivery-path")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "'routine' 0 of 2 agree at 0.20-0.60" in detail
    assert "'delivery-path' 1 of 1 agree at 0.50" in detail


def test_offer_line_shows_the_chosen_probability_beside_confidence(tmp_path):
    # The gate reads the service's confidence, but calibration is about the chosen
    # option's probability: a row can be overridden at a high probability yet a low
    # confidence, and that override must be visible rather than averaged away.
    rows = [_escalation(proposed_label="routine", confidence=0.3,
                        probabilities={"routine": 0.7}, final_label="ordinary"),
            _escalation(proposed_label="routine", confidence=0.5,
                        probabilities={"routine": 0.5}, final_label="ordinary"),
            _escalation(proposed_label="ordinary", confidence=0.6,
                        probabilities={"ordinary": 0.75}, final_label="ordinary")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "'routine' 0 of 2 agree at 0.30-0.50 chosen 0.50-0.70" in detail
    assert "'ordinary' 1 of 1 agree at 0.60 chosen 0.75" in detail


def test_chosen_probability_band_and_overrides_are_reported(tmp_path):
    # Three pairs: the two low-probability offers both miss, the high one hits. Given
    # 1 agreement among 3 pairs and 1 high row, P(the high row agrees) = 1/3.
    rows = [_escalation(probabilities={"dispatch-path": 0.2}, final_label="ordinary"),
            _escalation(probabilities={"dispatch-path": 0.4}, final_label="ordinary"),
            _escalation(probabilities={"dispatch-path": 0.8}, final_label="dispatch-path")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "by chosen probability at the 0.5 cut 0 of 2 below agree and 1 of 1 at or above" in detail
    assert "disagree at chosen probability 0.20, 0.40" in detail


def test_paired_detail_does_not_hide_a_small_p_behind_one_floor(tmp_path):
    labels = ["ordinary", "routine", "dispatch-path"]
    rows = [_escalation(proposed_label=l, final_label=l) for l in labels] * 3
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    # Nine matching offers over three finals: 9!/(3!3!3!) = 1680 assignments, so the
    # smallest non-zero tail is 1/1680 and the one-sided p here is below 0.001.
    assert "one-sided p<0.001" in detail


def test_paired_rows_are_split_by_the_criteria_text_that_offered_them(tmp_path):
    # Pooling the two sides would mix two different questions: an offer from the old
    # text and one from the 2026-12-12 text are not the same answer. One row each
    # side, the old agreeing and the new disagreeing, must show as 1 of 1 and 0 of 1.
    rows = [_escalation(at=check.CRITERIA_CHANGE - 1, final_label="dispatch-path"),
            _escalation(at=check.CRITERIA_CHANGE, final_label="ordinary")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "paired by offer text: old 1 of 1 agree (0 unpaired, 0 at the 0.7 gate), 2026-12-12 text 0 of 1 agree (0 unpaired, 0 at the 0.7 gate)" in detail


def test_split_line_counts_unpaired_rows_so_zero_of_zero_is_not_agreement(tmp_path):
    # An unpaired new-text row must show as pending, not vanish into "0 of 0 agree":
    # the two readings support opposite decisions about the new criteria text.
    rows = [_escalation(at=check.CRITERIA_CHANGE, final_label="ordinary"),
            _escalation(at=check.CRITERIA_CHANGE + 1),
            _escalation(at=check.CRITERIA_CHANGE + 2)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "2026-12-12 text 0 of 1 agree (2 unpaired, 0 at the 0.7 gate)" in detail


def test_split_line_counts_the_rows_at_or_above_the_gate(tmp_path):
    # The gate can only be calibrated by rows at or above it. Under the current text
    # none have been, so the per-era count must be reported rather than inferred from
    # the pooled band: a 0.7 row agrees and a 0.69 row misses on the old text, and
    # both miss on the new one, so the new era's agree count hides its gate row.
    rows = [_escalation(at=check.CRITERIA_CHANGE - 1, confidence=0.70, final_label="dispatch-path"),
            _escalation(at=check.CRITERIA_CHANGE - 1, confidence=0.69, final_label="ordinary"),
            _escalation(at=check.CRITERIA_CHANGE, confidence=0.70, final_label="ordinary"),
            _escalation(at=check.CRITERIA_CHANGE, confidence=0.69, final_label="ordinary")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "old 1 of 2 agree (0 unpaired, 1 at the 0.7 gate)" in detail
    assert "2026-12-12 text 0 of 2 agree (0 unpaired, 1 at the 0.7 gate)" in detail

def test_split_line_reports_each_era_band_p_so_a_pooled_separation_is_not_read_as_live(tmp_path):
    # The pool can carry a separation that only the old text has: three old rows
    # above 0.5 all agree against one below that misses, and two new rows below 0.5
    # that already disagree, so the new era's own band has no high row at all and
    # its p cannot be read as the pooled one's.
    rows = [_escalation(at=check.CRITERIA_CHANGE - 1, confidence=0.6, final_label="dispatch-path"),
            _escalation(at=check.CRITERIA_CHANGE - 1, confidence=0.6, final_label="dispatch-path"),
            _escalation(at=check.CRITERIA_CHANGE - 1, confidence=0.6, final_label="dispatch-path"),
            _escalation(at=check.CRITERIA_CHANGE - 1, confidence=0.2, final_label="ordinary"),
            _escalation(at=check.CRITERIA_CHANGE, confidence=0.3, final_label="ordinary"),
            _escalation(at=check.CRITERIA_CHANGE, confidence=0.3, final_label="ordinary")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    # Old: given 3 agreements among 4 pairs and 3 high rows, P(all 3 high agree) = 1/4.
    assert "at the 0.5 cut by text: old 3 of 3 at or above 0.5 agree against 0 of 1 below (p=0.25)" in detail
    # New: 0 agreements, 0 high rows: no high row can agree, so p is 1, not a pass.
    assert "2026-12-12 text 0 of 0 at or above 0.5 agree against 0 of 2 below (p=1.00)" in detail


def test_bands_split_agreements_at_the_cut_with_the_exact_null():
    # Four pairs: the two low offers both miss, the two high offers both hit.
    # Given 2 agreements among 4 pairs and 2 high rows, P(both high agree) = 1/6.
    pairs = [(0.2, False), (0.4, False), (0.6, True), (0.8, True)]
    low_n, low_hit, high_n, high_hit, p_value = check._bands(pairs)
    assert (low_n, low_hit, high_n, high_hit) == (2, 0, 2, 2)
    assert p_value == 1 / 6
    # No high row: the tail is the whole space, so the p is 1, never a division by zero.
    assert check._bands([(0.1, False)]) == (1, 0, 0, 0, 1.0)


def test_paired_detail_reports_the_band_split(tmp_path):
    rows = [_escalation(confidence=0.2, final_label="ordinary"),
            _escalation(confidence=0.8, final_label="dispatch-path")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "at the 0.5 cut 0 of 1 below agree and 1 of 1 at or above" in detail


def test_constant_baseline_is_row_aligned_with_the_bands():
    # The constant answer is scored on the same rows as the band, so a row without a
    # confidence (absent from ``pairs``) cannot shift a later row's final label.
    pairs = [(0.2, True), (0.8, False)]
    finals = ["ordinary", "dispatch-path"]
    assert check._constant(pairs, 0.5, "ordinary", finals) == (1, 0)
    assert check._constant(pairs, 0.5, "dispatch-path", finals) == (0, 1)


def test_paired_detail_shows_the_constant_where_the_offer_trails_it(tmp_path):
    # Above the cut the offer is right once and the majority constant twice: the line
    # must show that a small band p is not the offer beating always answering the
    # common label, which is the reading the 2026-12-12 docs passage was missing.
    rows = [_escalation(confidence=0.2, proposed_label="dispatch-path", final_label="ordinary"),
            _escalation(confidence=0.8, proposed_label="dispatch-path", final_label="dispatch-path"),
            _escalation(confidence=0.9, proposed_label="ordinary", final_label="dispatch-path")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "at the 0.5 cut 0 of 1 below agree and 1 of 2 at or above" in detail
    assert "a constant 'dispatch-path' agrees 0 and 2" in detail


def test_paired_detail_reports_the_gate_cut_beside_the_reading_cut(tmp_path):
    # The 0.5 cut is a reading choice; 0.7 is where a score would decide. The 0.6 row
    # agrees and the 0.8 row misses, so the two cuts must disagree in the line: at 0.5
    # both are high (1 of 2 agree), at 0.7 only the agree row is below it (1 of 1) and
    # the miss is above (0 of 1). That separates "orders at all" from "orders where
    # it would act", on both the confidence and the chosen-probability line.
    rows = [_escalation(confidence=0.6, probabilities={"dispatch-path": 0.6},
                        final_label="dispatch-path"),
            _escalation(confidence=0.8, probabilities={"dispatch-path": 0.8},
                        final_label="routine")]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert "at the 0.5 cut 0 of 0 below agree and 1 of 2 at or above" in detail
    assert "at the 0.7 gate cut 1 of 1 below agree and 0 of 1 at or above" in detail
    assert "by chosen probability at the 0.7 gate cut 1 of 1 below agree and 0 of 1 at or above" in detail


def test_paired_detail_reports_the_scored_outcome_per_band(tmp_path):
    # Agreement with a mind is not consequence: the same paired rows carry the later
    # fix-or-revert outcome, and only scored rows may count. ``followed`` is the bad
    # outcome, so the line reads followed of scored, with the unscored row left out
    # rather than counted clean, and the p is the low-side tail beside each cut.
    rows = [_escalation(sha="low", confidence=0.2, final_label="ordinary", outcome="followed"),
            _escalation(sha="high", confidence=0.8, final_label="ordinary", outcome="clean"),
            _escalation(sha="unscored", confidence=0.9, final_label="ordinary", outcome=None)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0
    assert ("by fix-or-revert outcome on 2 scored paired row(s) (lower is better): at the 0.5 cut "
            "1 of 1 followed below and 0 of 1 at or above (one-sided p=0.500); at the 0.7 cut "
            "1 of 1 followed below and 0 of 1 at or above (one-sided p=0.500)") in detail


def test_outcome_band_p_is_the_low_side_tail():
    # Fewer followed above the cut is the good outcome, so the tail must count
    # high-band hits at most the observed count. Six clean high rows against two
    # followed low rows is the strongest ordering a small sample can show.
    pairs = [(0.2, True), (0.3, True)] + [(0.8, False)] * 6
    low_n, low_hit, high_n, high_hit, p_value = check._bands_below(pairs, 0.5)
    assert (low_n, low_hit, high_n, high_hit) == (2, 2, 6, 0)
    # P(0 of 6 high rows followed | 2 of 8 followed overall) = C(6,6)/C(8,6) = 1/28.
    assert abs(p_value - 1 / 28) < 1e-12
    # The agreement tail reads the other way on the same pairs, which is why the
    # outcome line cannot reuse it: P(high agrees >= 0) = 1.
    assert check._bands(pairs, 0.5)[4] == 1.0


def test_missing_evidence_fails_with_the_sha(tmp_path):
    for field in ("proposed_label", "probabilities"):
        row = _escalation(**{field: None})
        home = _home(tmp_path, row)
        code, detail = check.evaluate(home)
        assert code == 2 and "abc123" in detail and field in detail


def test_blank_proposal_and_answered_label_fail(tmp_path):
    assert check.evaluate(_home(tmp_path, _escalation(proposed_label="  ")))[0] == 2
    code, detail = check.evaluate(_home(tmp_path, _escalation(label="ordinary")))
    assert code == 2 and "ordinary" in detail


def test_ordinary_offer_ladder_shows_decided_and_confirmed_per_cut(tmp_path):
    # A gate move is read off the ladder, so each cut must report both numbers on
    # the same ordinary offers: one 0.45 offer a mind confirmed and one 0.55 offer
    # it overrode read 1 of 1 at 0.5 but 1 of 2 at 0.3, and a lower cut that only
    # adds decisions cannot be read without the confirmation beside them.
    home = _home(
        tmp_path,
        _escalation(sha="low", confidence=0.45, proposed_label="ordinary",
                    probabilities={"ordinary": 0.5}, final_label="ordinary"),
        _escalation(sha="high", confidence=0.55, proposed_label="ordinary",
                    probabilities={"ordinary": 0.6}, final_label="dispatch-path"),
    )
    code, detail = check.evaluate(home)
    assert code == 0
    assert "`ordinary` offers by cut (0.3: 1 of 2, 0.4: 1 of 2, 0.5: 0 of 1, 0.6: 0 of 0 confirmed)" in detail


def test_ordinary_ladder_reads_decided_rows_too(tmp_path):
    # Since the 0.50 gate landed (2026-12-15) an ordinary offer at or above it is a
    # decided system1 row, not an escalation. Reading only escalation rows froze the
    # 0.5 and 0.6 lines at the pre-gate sample, so a decided row must enter the
    # ladder; a decided row's own offer is what the gate confirms or overrides.
    home = _home(
        tmp_path,
        _escalation(sha="esc", confidence=0.55, proposed_label="ordinary",
                    probabilities={"ordinary": 0.6}, final_label="ordinary"),
        _decided_ordinary(sha="dec-ok", confidence=0.62, final_label="ordinary"),
        _decided_ordinary(sha="dec-no", confidence=0.66, final_label="dispatch-path"),
    )
    code, detail = check.evaluate(home)
    assert code == 0
    assert "`ordinary` offers by cut (0.3: 2 of 3, 0.4: 2 of 3, 0.5: 2 of 3, 0.6: 1 of 2 confirmed)" in detail


def test_ordinary_ladder_counts_only_paired_ordinary_offers(tmp_path):
    # Unpaired rows and other offers have no mind answer, so they must not enter
    # the ladder: one paired ordinary offer is 1 of 1 at every cut it clears.
    home = _home(
        tmp_path,
        _escalation(sha="paired", confidence=0.35, proposed_label="ordinary",
                    probabilities={"ordinary": 0.4}, final_label="ordinary"),
        _escalation(sha="open", confidence=0.9, proposed_label="ordinary",
                    probabilities={"ordinary": 0.9}),
        _escalation(sha="other", confidence=0.9, final_label="dispatch-path"),
    )
    code, detail = check.evaluate(home)
    assert code == 0
    assert "`ordinary` offers by cut (0.3: 1 of 1, 0.4: 0 of 0, 0.5: 0 of 0, 0.6: 0 of 0 confirmed)" in detail


def test_ordinary_ladder_splits_the_two_offer_texts(tmp_path):
    # The ladder pools escalation and decided rows, and the two offer texts answer
    # differently: two old-text ordinary offers a mind confirmed at 0.55 and 0.58
    # sit beside a current-text one it overrode. The cut's total alone would read
    # 2 of 3; the split must show old 2 of 2 against the 2026-12-12 text 0 of 1,
    # with the two-sided p on that table (Fisher exact here is 1/3).
    home = _home(
        tmp_path,
        _escalation(sha="old-ok", confidence=0.55, proposed_label="ordinary",
                    probabilities={"ordinary": 0.6}, final_label="ordinary"),
        _escalation(sha="old-ok2", confidence=0.58, proposed_label="ordinary",
                    probabilities={"ordinary": 0.6}, final_label="ordinary"),
        _escalation(sha="new-no", at=check.CRITERIA_CHANGE + 1, confidence=0.56,
                    proposed_label="ordinary", probabilities={"ordinary": 0.6},
                    final_label="dispatch-path"),
    )
    code, detail = check.evaluate(home)
    assert code == 0
    assert "0.5: 2 of 3 (old 2 of 2, 2026-12-12 text 0 of 1; two-sided p=0.333)" in detail


def test_unexercised_or_unreadable_contract_stays_unknown(tmp_path):
    assert check.evaluate(tmp_path)[0] == 3  # no ledger
    assert check.evaluate(_home(tmp_path))[0] == 3  # no post-cutoff row
    corrupt = _home(tmp_path, _escalation())
    (corrupt / "decision-log" / "commit-risk.jsonl").write_text("{oops\n", encoding="utf-8")
    assert check.evaluate(corrupt)[0] == 3
    assert check.evaluate(_home(tmp_path, _escalation(at="recent")))[0] == 3


def test_cli_reports_the_exit_code(tmp_path):
    home = _home(tmp_path, _escalation())
    assert check.main(["--home", str(home)]) == 0
    assert check.main(["--home", str(home), "--since", str(SINCE + 100)]) == 3
