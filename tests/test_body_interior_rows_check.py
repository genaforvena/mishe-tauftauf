"""checks/body-interior-rows.py: the duty's --home resolves the linked android-body lane.

The duty passes this plant's site home as --home; the queue lives in the
linked android-body site home named by health/linked-sites.json.  Without that
resolution the live signal read UNKNOWN FileNotFoundError on the wrong path
instead of observing the lane (RED: 6 interior rows, 2026-12-19).
"""
from __future__ import annotations

import importlib.util
import json
from datetime import datetime, timezone
from pathlib import Path


REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "body_interior_rows", REPO / "checks/body-interior-rows.py")
check = importlib.util.module_from_spec(spec)
spec.loader.exec_module(check)


def write_registry(home: Path, sites: list[dict]) -> None:
    health = home / "health"
    health.mkdir(parents=True, exist_ok=True)
    (health / "linked-sites.json").write_text(
        json.dumps({"version": 1, "sites": sites}), encoding="utf-8")


def body_bytes(rows: list[str]) -> int:
    parsed = check.clock_bound.parse_row_lines(rows)
    return sum(check.clock_bound.post_body_bytes(row) for row in parsed)


def write_clean_lane(body_home: Path, node: str = "note3") -> None:
    queues = body_home / "body" / "queues"
    queues.mkdir(parents=True, exist_ok=True)
    rows = ["1 100 hello", "2 100 world"]
    (queues / f"{node}.observations.log").write_text("\n".join(rows) + "\n", encoding="utf-8")
    stamp = datetime.fromtimestamp(120, timezone.utc).isoformat()
    receipt = {"ts": stamp, "records": len(rows), "node": node,
               "kind": "observations", "byte_count": body_bytes(rows)}
    (queues / "writes.jsonl").write_text(json.dumps(receipt) + "\n", encoding="utf-8")


def test_duty_home_resolves_the_linked_android_body_lane(tmp_path):
    own, body = tmp_path / "own", tmp_path / "android-body"
    write_registry(own, [{"session": "android-body", "home": str(body)}])
    write_clean_lane(body)
    code, message = check.evaluate(own, "note3")
    assert code == 0
    assert message.startswith("GREEN: note3 lane fully paired")
    assert check.resolve_body_home(own) == (body, "")


def test_explicit_android_home_still_reads_its_own_queues(tmp_path):
    body = tmp_path / "android-body"
    write_clean_lane(body)
    code, message = check.evaluate(body, "note3")
    assert code == 0
    assert message.startswith("GREEN: note3 lane fully paired")
    assert check.resolve_body_home(body) == (body, "")


def test_missing_registry_is_unknown_not_green(tmp_path):
    code, message = check.evaluate(tmp_path / "own", "note3")
    assert code == 3
    assert message.startswith("UNKNOWN: cannot resolve android-body home:")


def test_registry_without_one_android_body_site_is_unknown(tmp_path):
    own = tmp_path / "own"
    write_registry(own, [{"session": "tgft", "home": str(tmp_path / "other")}])
    code, message = check.evaluate(own, "note3")
    assert code == 3
    assert "names 0 android-body sites" in message


def write_batched_lane(body_home: Path, batches: list[list[str]],
                       omit_receipt: int | None = None,
                       node: str = "note3") -> None:
    queues = body_home / "body" / "queues"
    queues.mkdir(parents=True, exist_ok=True)
    rows = [row for batch in batches for row in batch]
    (queues / f"{node}.observations.log").write_text(
        "\n".join(rows) + "\n", encoding="utf-8")
    receipts = []
    for index, batch in enumerate(batches):
        if index == omit_receipt:
            continue
        byte_count = body_bytes(batch)
        stamp = datetime.fromtimestamp(120 + index, timezone.utc).isoformat()
        receipts.append(json.dumps({
            "ts": stamp, "records": len(batch), "node": node,
            "kind": "observations", "byte_count": byte_count}))
    (queues / "writes.jsonl").write_text("\n".join(receipts) + "\n",
                                         encoding="utf-8")


def test_lost_interior_receipt_is_red(tmp_path):
    body = tmp_path / "android-body"
    write_batched_lane(body, [
        ["1 100 a", "2 100 bb"],
        ["3 105 ccc", "4 105 dddd"],
        ["5 110 eeeee", "6 110 ffffff"],
    ], omit_receipt=1)
    code, message = check.evaluate(body, "note3")
    assert code == 2
    assert message.startswith("RED: 2 interior rows unpaired in lane for note3")


def test_contradictory_snapshot_is_unknown_not_green(tmp_path):
    body = tmp_path / "android-body"
    queues = body / "body" / "queues"
    write_batched_lane(body, [
        ["1 100 a", "2 100 bb"],
        ["3 105 ccc", "4 105 dddd"],
    ])
    # Simulate a live append: the rows snapshot predates the second batch, but
    # the journal snapshot already carries its receipt.  The shifted backward
    # walk reports zero interior rows; that must not read GREEN.
    rows_path = queues / "note3.observations.log"
    rows_path.write_text("1 100 a\n2 100 bb\n", encoding="utf-8")
    code, message = check.evaluate(body, "note3")
    assert code == 3
    assert message.startswith("UNKNOWN:")
    assert "not GREEN" in message


def test_redmi10_lost_interior_receipt_is_red_on_its_own_lane(tmp_path):
    body = tmp_path / "android-body"
    write_batched_lane(body, [
        ["1 100 a", "2 100 bb"],
        ["3 105 ccc", "4 105 dddd"],
        ["5 110 eeeee", "6 110 ffffff"],
    ], omit_receipt=1, node="redmi10")
    code, message = check.evaluate(body, "redmi10")
    assert code == 2
    assert message.startswith("RED: 2 interior rows unpaired in lane for redmi10")
    assert check.main(["--home", str(body), "--node", "redmi10"]) == 2
