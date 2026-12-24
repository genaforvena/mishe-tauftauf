"""The gate-trigger signal must fire on the two decision-rule tails and stay honest otherwise."""

import importlib.util
import json
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "commit_risk_gate_trigger", REPO / "checks/commit-risk-gate-trigger.py")
check = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(check)

SINCE = 1796009650.3255117


def _home(tmp_path, *rows):
    ledger = tmp_path / "decision-log" / "commit-risk.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
    return tmp_path


def _band(sha, *, confidence=0.6, agree=True, outcome=None, at=SINCE + 10):
    row = {
        "sha": sha, "at": at, "source": "system1", "label": "ordinary",
        "confidence": confidence, "proposed_label": "ordinary",
        "probabilities": {"ordinary": confidence},
    }
    if agree is not None:
        row["final_label"] = "ordinary" if agree else "routine"
    if outcome is not None:
        row["outcome"] = outcome
    return row


def _gate(sha, *, outcome=None, at=SINCE + 10):
    row = {
        "sha": sha, "at": at, "source": "system1", "label": "ordinary",
        "confidence": 0.8, "proposed_label": "ordinary",
        "probabilities": {"ordinary": 0.8},
    }
    if outcome is not None:
        row["outcome"] = outcome
    return row


def test_high_agreement_band_is_green_and_names_its_tails(tmp_path):
    rows = [_band(f"b{i}") for i in range(10)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0 and detail.startswith("GREEN")
    assert "band 10 paired, 10 agree" in detail and "0 of 0 in band followed" in detail


def test_low_agreement_tail_fires_red(tmp_path):
    rows = [_band(f"b{i}", agree=(i < 2)) for i in range(10)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 2 and detail.startswith("RED")
    assert "paired agreement lower tail" in detail
    assert "band 10 paired, 2 agree" in detail


def test_independent_read_counts_toward_band_agreement(tmp_path):
    rows = []
    for i in range(10):
        row = _band(f"b{i}", agree=(i < 2))
        if i < 8:
            row["independent_label"] = "ordinary"
            row["independent_reader"] = "witness"
            row["independent_reason"] = "diff"
        rows.append(row)
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0 and detail.startswith("GREEN")
    assert "band 10 paired, 8 agree" in detail


def test_band_outcomes_following_more_fire_red(tmp_path):
    rows = [_band(f"a{i}") for i in range(10)]
    rows += [_band(f"f{i}", outcome="followed") for i in range(12)]
    rows += [_gate(f"g{i}", outcome="clean") for i in range(20)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 2 and detail.startswith("RED")
    assert "band-follows-more outcome control" in detail
    assert "12 of 12 in band followed vs 0 of 20 at the 0.7 gate" in detail


def test_gate_rows_do_not_count_as_band_outcomes(tmp_path):
    # Same counts as the firing case except the followed outcomes sit above the
    # 0.7 gate instead of in the band: nothing should fire.
    rows = [_band(f"a{i}") for i in range(10)]
    rows += [_gate(f"f{i}", outcome="followed") for i in range(12)]
    rows += [_band(f"c{i}", outcome="clean") for i in range(20)]
    code, detail = check.evaluate(_home(tmp_path, *rows))
    assert code == 0 and detail.startswith("GREEN")
    assert "0 of 20 in band followed vs 12 of 12 at the 0.7 gate" in detail


def test_pre_cutoff_and_unpaired_rows_leave_the_band_unmeasured(tmp_path):
    home = _home(
        tmp_path,
        _band("old", at=SINCE - 1),
        _band("unpaired", agree=None),
        {"sha": "legacy", "at": SINCE + 10, "source": "system1",
         "label": "ordinary", "confidence": 0.6},
    )
    code, detail = check.evaluate(home)
    assert code == 3 and detail.startswith("UNKNOWN")
    assert "no paired row" in detail


def test_missing_or_corrupt_ledger_is_unknown(tmp_path):
    code, detail = check.evaluate(tmp_path)
    assert code == 3 and detail.startswith("UNKNOWN")
    ledger = tmp_path / "decision-log" / "commit-risk.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text("{not json\n", encoding="utf-8")
    code, detail = check.evaluate(tmp_path)
    assert code == 3 and detail.startswith("UNKNOWN")


def test_tail_argument_moves_the_trigger(tmp_path):
    # 27 of 34 (the live band) sits at P(X<=27|0.8)=0.53: green at 0.01, red
    # when a reader passes a looser tail.
    rows = [_band(f"b{i}", agree=(i < 27)) for i in range(34)]
    home = _home(tmp_path, *rows)
    assert check.evaluate(home)[0] == 0
    assert check.evaluate(home, tail=0.60)[0] == 2


def test_main_exit_codes_follow_the_verdict(tmp_path, capsys):
    home = _home(tmp_path, *[_band(f"b{i}") for i in range(10)])
    assert check.main(["--home", str(home)]) == 0
    assert "commit-risk-gate-trigger: GREEN" in capsys.readouterr().out
    home = _home(tmp_path, *[_band(f"b{i}", agree=(i < 1)) for i in range(10)])
    assert check.main(["--home", str(home)]) == 2
    assert "commit-risk-gate-trigger: RED" in capsys.readouterr().err
