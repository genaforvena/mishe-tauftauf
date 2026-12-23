#!/usr/bin/env python3
"""Detector: every engine candidate the site still routes to exists in its provider's catalogue.

The gap this closes.  ``engine/routes.json`` is hand-edited site state (gitignored), and
providers rename and withdraw models.  A withdrawn name is not a routing decision the
router can see: ``omp`` starts, writes its own stderr line to the wake stream, and exits
nonzero with **no JSON events at all** (measured 2026-11-30: ``wake-rust-plan-1796074484378275641.prompt.out.jsonl``
is 116 bytes holding only ``Model "opencode-go/hungerg-free" not found``).  Because the
stream has no assistant message, ``refused_before_effect`` returns None, so the router
records an ordinary outcome, cools the candidate for ``cool_off_s`` (1800 s by default)
and offers it again - the same dead start, for every role that lists it, forever.

Measured waste from one withdrawn name, on 2026-11-30: three wakes (field-review
20:14:17Z, system1 and rust-plan 21:34:45Z) each burned ~13 s and a 116-byte stream, and
raised unit failure signals - ``failed-mishe-wake-rust-plan-service`` RED with incident
count 34 - for a roster entry no mind had wanted since it stopped existing.

What this detector decides: for every ``omp`` candidate in a role, whether the model id
still resolves against that provider's live catalogue.  Local engines and non-omp engines
are out of scope (a local llama server and a codex/claude/qwen login are not the omp
catalogue).  Retired candidates are reported as retired, not dead.

Verdict is a state word for the producer machinery: exit 0 GREEN, 2 RED, 3 UNKNOWN.
A crash of this script is exit 1 and ages the signal UNKNOWN; a missing catalogue is
UNKNOWN, never GREEN, because an absent listing is not evidence that every candidate
lives.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from mishe_tauftauf.engine_omp import LOCAL_PROVIDERS
from mishe_tauftauf.router_text import go_free_listings

GREEN, RED, UNKNOWN = 0, 2, 3
SCOPE_ENGINE = "omp"
CATALOGUE_TIMEOUT_S = 60.0


def price_catalogue_path() -> Path:
    """The tracked omp price catalogue in the checkout, however this check was started.

    A running release holds only committed source, so ``parents[1]/node_modules`` inside
    ``SITE_HOME/releases/<sha>`` never exists and the guard read UNKNOWN from receipt: on
    2026-12-18 the live signal was UNKNOWN "the omp price catalogue is unreadable" while the
    same bytes checked GREEN from the checkout, and the steward initiative whose acceptance
    reads that report (review-go-free-listings) exited 3 for the same reason.
    ``node_modules`` is gitignored, so it lives in the installed checkout: name it by
    ``MISHE_REPO`` (set in every generated unit), else the directory holding the site home,
    else the script's own checkout when it runs from one. A path that does not exist is
    still an error the caller reports UNKNOWN, never GREEN.
    """
    relative = Path("node_modules") / "@oh-my-pi" / "pi-catalog" / "src" / "models.json"
    repo = os.environ.get("MISHE_REPO")
    if repo:
        return Path(repo) / relative
    home = os.environ.get("MISHE_SEED_HOME") or os.environ.get("MISHE_TAUFTAUF_HOME")
    if home:
        return Path(home).resolve().parent / relative
    return Path(__file__).resolve().parents[1] / relative


def priced_catalogue(path: Path | None = None) -> dict:
    """{provider/model: cost} for every catalogue model with a positive per-token price.

    A routed candidate marked ``free: true`` is admitted without reading any account window
    and is never paced.  The flag is hand-written in the gitignored routes file while the
    provider's own model catalogue carries the price: on 2026-12-18 a metered opencode-go
    model (catalogue cost $0.15/$0.60 per 1M) stayed ``free: true`` in all 15 roles, drained
    the go-a weekly window to a 36 h depletion forecast and no router gate could see it.
    This source is the repo's tracked price catalogue; an unreadable file raises ValueError
    so the caller cannot report GREEN by absence.
    """
    source = price_catalogue_path() if path is None else Path(path)
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"price catalogue {source} does not exist") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"price catalogue {source} is unreadable: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError(f"price catalogue {source} is not a provider map")
    priced = {}
    for provider, models in data.items():
        if not isinstance(models, dict):
            continue
        for name, entry in models.items():
            if not isinstance(entry, dict):
                continue
            cost = entry.get("cost")
            if not isinstance(cost, dict):
                continue
            if any(isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0
                   for v in cost.values()):
                priced[f"{provider}/{name}"] = cost
    return priced


def _is_local(model: str) -> bool:
    """Local models have no provider catalogue to live in.

    The list is ``engine_omp``'s own: that module decides when a provider needs no
    credential, so the roster's notion of "local" cannot drift from the engine's.
    """
    return model.partition("/")[0] in LOCAL_PROVIDERS


def candidates(routes: dict) -> tuple[list[dict], set[str]]:
    """(in-service candidates, retired model ids) from a validated route table."""
    retired = {c["model"] for c in routes.get("retired") or []}
    live: list[dict] = []
    for role, cands in (routes.get("roles") or {}).items():
        for cand in cands:
            if cand.get("engine") != SCOPE_ENGINE:
                continue
            live.append({"role": role, "model": cand.get("model"),
                         "free": cand.get("free") is True})
    return live, retired


def catalogue(now: float | None = None, *, discovery=None) -> set[str]:
    """Every model id ``omp models`` lists, as ``provider/model`` or bare ``model``.

    The listing is per provider, so a model id is addressable under the provider that
    prints it: ``opencode-go/hy4-flash`` appears under ``opencode-go`` as
    ``hy4-flash``.  Both spellings are collected, so a candidate id matches whichever
    form the provider uses.  A timeout or an unreadable listing raises ValueError,
    which the caller turns into UNKNOWN.
    """
    try:
        proc = subprocess.run(["omp", "models"], capture_output=True, text=True,
                              timeout=CATALOGUE_TIMEOUT_S, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"omp models is unreadable: {exc}") from exc
    if proc.returncode != 0:
        raise ValueError(f"omp models exited {proc.returncode}: {(proc.stderr or '').strip()[:120]}")
    if discovery is not None:
        discovery["go_free_listings"] = go_free_listings(proc.stdout)
    found: set[str] = set()
    for line, provider in _sections(proc.stdout):
        if not line.startswith("│"):
            continue
        stripped = line.strip()
        if "model" in stripped or "─" in stripped:
            continue
        cells = [c.strip() for c in stripped.strip("│").split("│")]
        if not cells or not cells[0]:
            continue
        name = cells[0]
        found.add(name)
        if provider:
            found.add(f"{provider}/{name}")
    return found


def _sections(stdout: str):
    """(row, provider) per line of ``omp models``; provider is None before the first heading.

    A heading is a top-level ``name (n)`` line; every other non-table line is skipped, so a
    wrapped continuation or a summary cannot be mistaken for a provider.
    """
    provider = None
    for line in stdout.splitlines():
        stripped = line.strip()
        if stripped and re.fullmatch(r"[^\s()]+ \(\d+\)", stripped):
            provider = stripped.split(" ")[0]
            yield line, provider
            continue
        if stripped and not line.startswith(("│", "┌", "├", "└")):
            continue
        yield line, provider


def evaluate(routes: dict, models: set[str], prices: dict | None = None) -> tuple[int, list]:
    """(exit code, lines) for the roster's omp candidates against a live catalogue.

    ``prices`` is priced_catalogue()'s {provider/model: cost}; None means the price source
    was not supplied and no free candidate can be verified GREEN."""
    live, retired = candidates(routes)
    if not live:
        return 3, ["UNKNOWN: no omp candidate in any role; nothing this check can answer for"]
    # A provider that publishes no catalogue section at all: omp still resolves its ids by
    # name (openrouter on 2026-11-30), so an id it does not list is not withdrawal evidence.
    sectioned = {m.split("/")[0] for m in models if m.count("/") == 1}
    dead: dict[str, list[str]] = {}
    out_of_scope: list[str] = []
    local = 0
    for cand in live:
        model = cand["model"]
        if not isinstance(model, str) or not model:
            continue
        if _is_local(model):
            local += 1
            continue
        provider = model.split("/")[0] if "/" in model else ""
        if provider and provider not in sectioned:
            out_of_scope.append(model)
            continue
        if provider and provider in sectioned:
            # A provider that has its own catalogue block must list the id itself.  A bare
            # name from another provider must not redeem a qualified candidate: on
            # 2026-12-23 opencode-go dropped subq-savant-1.4-free while runcomputer still
            # listed the bare name, and this check read GREEN through the 16 routed roles.
            if model in models:
                continue
        elif model in models or model.split("/")[-1] in models:
            continue
        dead.setdefault(model, []).append(cand["role"])
    if dead:
        lines = []
        for model, roles in sorted(dead.items()):
            lines.append(f"RED: {model} is not in the omp catalogue and is still routed for "
                         f"{len(roles)} role(s): {', '.join(sorted(roles))}")
        lines.append("Every wake on this candidate burns a dead start: omp writes only "
                     "\"Model ... not found\" to the stream and no JSON event, so no refusal "
                     "is recorded, the 1800 s cool-off returns and it is offered again. "
                     "Repair: edit SITE_HOME/engine/routes.json (retire the candidate, or "
                     "rename it to a listed model), then retry the routing state. Resolver health.")
        return 2, lines
    free_candidates = [cand for cand in live if cand.get("free") is True]
    if prices is None and free_candidates:
        return 3, ["UNKNOWN: the omp price catalogue is unreadable; "
                   f"{len(free_candidates)} free candidate(s) cannot be verified as unmetered"]
    mislabeled: dict[str, list[str]] = {}
    for cand in free_candidates:
        model = cand.get("model")
        if not isinstance(model, str) or not isinstance(prices, dict):
            continue
        cost = prices.get(model)
        if isinstance(cost, dict):
            mislabeled.setdefault(model, []).append(cand["role"])
    if mislabeled:
        lines = []
        for model, roles in sorted(mislabeled.items()):
            cost = prices[model]
            lines.append(
                f"RED: {model} is routed free:true for {len(roles)} role(s): "
                f"{', '.join(sorted(roles))}; the omp catalogue prices it "
                f"(input ${cost.get('input')}/1M, output ${cost.get('output')}/1M). "
                "A free candidate skips account windows and pacing, so metered quota drains "
                "unseen. Repair: point it at its account with pace, or retire it. Resolver steward/health.")
        return 2, lines
    detail = f"{len(live)} omp candidate(s) all resolve in the live omp catalogue"
    if free_candidates:
        detail += f"; {len(free_candidates)} free candidate(s) checked unmetered in the price catalogue"
    if local:
        detail += f"; {local} local engine(s) out of catalogue scope"
    if out_of_scope:
        detail += (f"; {len(set(out_of_scope))} candidate(s) on providers with no catalogue "
                   f"section are not checkable here: {', '.join(sorted(set(out_of_scope)))}")
    return 0, [f"GREEN: {detail}"]


def run(routes_path: Path) -> tuple[int, dict]:
    """(exit code, report) reading one route file.  Raises ValueError on unreadable input."""
    try:
        routes = json.loads(routes_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"{routes_path} does not exist") from exc
    except (OSError, ValueError) as exc:
        raise ValueError(f"{routes_path} is unreadable: {exc}") from exc
    if not isinstance(routes, dict) or not isinstance(routes.get("roles"), dict):
        raise ValueError(f"{routes_path} has no roles map")
    live, retired = candidates(routes)
    discovery = {}
    models = catalogue(discovery=discovery)
    prices = None
    try:
        prices = priced_catalogue()
    except ValueError as exc:
        discovery["price_error"] = str(exc)
    code, lines = evaluate(routes, models, prices)
    report = {**discovery, "verdict": {0: "GREEN", 2: "RED", 3: "UNKNOWN"}[code],
              "checked_at": time.time(), "routes": str(routes_path),
              "routed": len(live), "retired": sorted(retired),
              "catalogue_models": len(models),
              "priced_models": len(prices) if prices is not None else None, "lines": lines}
    return code, report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--routes", required=True, type=Path,
                        help="the site's engine/routes.json")
    parser.add_argument("--state", type=Path,
                        help="write this JSON result to this path as well")
    args = parser.parse_args(argv)
    try:
        code, report = run(args.routes)
    except ValueError as exc:
        print(f"UNKNOWN: {exc}")
        code, report = 3, {"verdict": "UNKNOWN", "checked_at": time.time(),
                           "routes": str(args.routes), "lines": [f"UNKNOWN: {exc}"]}
    print(report["lines"][0])
    if args.state:
        path = Path(args.state)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(report, indent=2), encoding="utf-8")
        tmp.replace(path)
    return code


if __name__ == "__main__":
    sys.exit(main())
