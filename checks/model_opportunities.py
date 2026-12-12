"""Steward initiative acceptance. Read the existing catalogue sample, never launch a model."""
import sys
import time
from pathlib import Path

from mishe_tauftauf.engine_router import load_routes
from mishe_tauftauf.router_text import load_json


def pending(home, now):
    report = load_json(home / "health/engine-roster-health.json")
    if report["verdict"] not in ("GREEN", "RED") or not 0 <= now - report["checked_at"] <= 1800:
        raise ValueError("unusable or expired catalogue")
    offers = report["go_free_listings"]
    if not isinstance(offers, list) or not all(isinstance(m, str) and m for m in offers):
        raise ValueError("incomplete OpenCode Go catalogue")
    routes = load_routes(home)
    if not routes or not routes["roles"]:
        raise ValueError("missing roster")
    known = {c["model"] for group in [*routes["roles"].values(), routes["retired"]]
             for c in group if c["engine"] == "omp"}
    review_file = home / "engine/model-reviews.json"
    try:
        reviews = load_json(review_file)
    except FileNotFoundError:
        reviews = {}
    if not isinstance(reviews, dict):
        raise ValueError("invalid review register")
    for model, review in reviews.items():
        if not isinstance(review, dict) or not isinstance(review.get("reason"), str) or not review["reason"].strip():
            raise ValueError("review requires a reason")
        if not 0 < review["until"] - review["at"] <= 7 * 86400 or review["at"] > now:
            raise ValueError("invalid review interval")
        if now < review["until"]:
            known.add(model)
    return sorted(set(offers) - known)


def main(home):
    try:
        models = pending(home, time.time())
    except (OSError, ValueError, KeyError, TypeError, OverflowError) as exc:
        print(f"UNKNOWN: {exc}")
        return 3
    if models:
        print("Review free labels before use:", ", ".join(models))
        return 1
    print("No outstanding OpenCode Go free labels")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])) if len(sys.argv) == 2 else 3)
