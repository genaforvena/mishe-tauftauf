"""Shared budget view for the sibling plants on one host.

One host runs several plants that spend the same subscriptions.  Only the plant that owns
the budget producer sees the windows; a sibling's roles name a ``budget_signal`` that did
not exist in its site, so its spontaneous wakes were held for lack of evidence, not for a
reason.  This module is the single writer of the shared view:

* ``engine/budget.json`` of each listed sibling is a copy of this plant's file (schema 1,
  ``produced_at`` kept, so the sibling's router ages it out exactly as here), plus a
  ``fleet`` block saying where it came from;
* each name in ``fleet.json`` ``mirror_signals`` is mirrored as a signal of the same name,
  value and cause, with the same ``max_age``;
* ``budget-free`` is derived here and published both in this plant's own signals and in
  each sibling: GREEN while some free route is not cooling, RED when every free route is
  cooling, UNKNOWN when the file is stale.

Fail closed: a sibling's copy of a signal expires by its own ``max_age`` if this producer
stops, and an expired or unreadable signal is not GREEN, so a dead producer holds the
siblings' spontaneous wakes instead of freeing them.  Writes are limited to those two
paths in sites named in ``fleet.json`` and registered in the unit directory's plant
registry; nothing else in a sibling is touched.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from . import (budget_producer, claude_error_text, cross_plant, engine_router, git_base_text,
               omp_usage_text, plant_lock, plant_view_boundary, signal_store, stats_boundary,
               token_usage, units, verdict_text)
from .live_signal import Signal
from .state_files import read_json, write_json

SOURCE = "fleet-budget"


def load_config(repo) -> dict:
    data = read_json(Path(repo) / "fleet.json")
    if not isinstance(data, dict) or not isinstance(data.get("plants"), list):
        raise ValueError("fleet.json missing or has no plants list")
    return data


def sibling_homes(config: dict, unit_dir, own_home) -> dict:
    """{plant: home} for listed plants that the plant registry binds to an existing site."""
    bound = plant_lock.registry(Path(unit_dir))
    out = {}
    for name in config["plants"]:
        home = (bound.get(name) or {}).get("home")
        if home and Path(home) != Path(own_home) and (Path(home) / "signals").is_dir():
            out[name] = Path(home)
    return out


def isolation_problems(plants: dict, unit_dir) -> dict:
    """{plant: why} for a bound sibling whose site and prefix disagree.

    The registry is the only thing this writer trusts before writing into a sibling, so a
    crossed binding (the site records another prefix, or the prefix's units name another
    home) must stop the write: ``plant_lock.guard`` refuses the same crossings for
    ``sync`` and ``doctor``, and a mirror into the wrong site is the 2026-11-20 damage.
    A site with no ``plant.json`` yet is judged on its units alone, and no evidence at all
    is not a problem (the binding itself is the record).
    """
    out = {}
    for name, entry in sorted(plants.items()):
        home = entry.get("home") if isinstance(entry, dict) else None
        if not home:
            continue
        recorded = plant_lock.site_prefix(Path(home))
        if recorded is not None and recorded != name:
            out[name] = f"site records prefix {recorded!r}, the binding says {name!r}"
            continue
        seen = plant_lock.evidence(Path(unit_dir), name)
        if seen and seen != {home}:
            out[name] = f"units name {sorted(seen)}, the binding says {home}"
    return out


def _role_config_paths(home) -> list[Path]:
    """Every current ``engines/ROLE.json``, excluding kept copies.

    The directory also keeps backups named ``ROLE.json.pre-...json`` (and
    ``ROLE.json.haiku-fallback``), which match a plain ``*.json`` glob but are not any
    role's current routing config: no wake is ever launched from them (see
    checks/wakes-view-engines.py:configured_models). Judging a copy reported phantom
    roles such as ``docs.json.pre-20261130T174113Z`` (2026-12-25).
    """
    try:
        return sorted(path for path in (Path(home) / "engines").glob("*.json")
                      if "." not in path.stem)
    except OSError:
        return []


def sibling_free_keys(dst_home) -> set | None:
    """Candidate keys of the free models a sibling's own engine configs name, else None.

    A sibling's ``budget-free`` gate admits only the models its engines actually run, so the
    shared verdict must be judged against that roster, not this plant's. The sources are the
    two shapes a sibling site carries (2026-12-24: tgft/gbt/gk pinned before routes.json use
    one legacy ``engines/<role>.json`` per role with ``engine``/``model``+``account``; newer
    pins use ``engine/routes.json`` with free candidates). Read-only evidence.
    """
    home = Path(dst_home)
    keys: set = set()
    found = False
    try:
        routes = read_json(home / "engine" / "routes.json")
    except (OSError, ValueError):
        routes = None
    if isinstance(routes, dict) and isinstance(routes.get("roles"), dict):
        found = True
        for cands in routes["roles"].values():
            if not isinstance(cands, list):
                continue
            for cand in cands:
                if isinstance(cand, dict) and cand.get("free") is True and isinstance(cand.get("model"), str):
                    # Same key the router uses: the candidate's account is part of it, so a
                    # free route on a named account is matched instead of silently dropped
                    # (an empty intersection would widen the verdict back to source-wide).
                    keys.add(engine_router.candidate_key({**cand, "engine": cand.get("engine") or "omp"}))
    engines = home / "engines"
    if engines.is_dir():
        for path in _role_config_paths(home):
            try:
                cfg = read_json(path)
            except (OSError, ValueError):
                continue
            if not isinstance(cfg, dict) or not isinstance(cfg.get("model"), str):
                continue
            found = True
            engine = cfg.get("engine") if isinstance(cfg.get("engine"), str) else "omp"
            account = cfg.get("account") if isinstance(cfg.get("account"), str) else "-"
            keys.add(f"{engine}:{cfg['model']}:{account}")
    return keys if found else None


def derive_free(budget: dict, now: float, *, keys: set | None = None) -> tuple[str | None, str]:
    """(value, reason) of ``budget-free``; value None means UNKNOWN.

    ``keys`` restricts the verdict to the free models a sibling's own roster names (tgft
    2026-12-24: its only model iceman-contributor-free was cooling while this plant's other
    free routes kept the shared signal GREEN and drove ~600 wasted 429 wakes a day). When
    the sibling names no model this view tracks, the source-wide verdict stands: there is
    nothing in the shared file to judge that roster by.
    """
    produced = budget.get("produced_at")
    if not isinstance(produced, (int, float)) or now - produced > budget_producer.MAX_AGE_S:
        return None, "budget.json is older than its freshness bound"
    # Retired is not capacity: a retired candidate is never selectable (engine_router.choose
    # skips it), so counting it here let `budget-free` read GREEN while the only selectable
    # free route was cooling. `in_routes` alone is not enough: budget.json's free row keeps
    # `in_routes: true` for a key retired after the ledger tally, so the retired set decides.
    retired = set((budget.get("retired_models") or {}))
    admitted = [k for k, v in (budget.get("free_models") or {}).items()
                if isinstance(v, dict) and v.get("free") and v.get("in_routes") and k not in retired]
    if keys is not None:
        tracked = set((budget.get("free_models") or {})) & keys
        if tracked:
            admitted = [k for k in admitted if k in tracked]
        else:
            # The sibling runs models this view does not track; keep the source verdict.
            keys = None
    free = admitted
    if not free:
        if keys is not None:
            return None, "no free route this roster can use is selectable"
        return None, "no free route is registered"
    cooling = budget.get("cooling") or {}
    # `active` is only the producer's opinion at its write time; the router itself judges by `until`
    # (cooling_table), so a cooling row past its until must not keep a free route reading RED when
    # budget.json is still within MAX_AGE_S and the cooldown has since expired.
    cooled = {engine_router.split_cooling_key(key)[1] for key, row in cooling.items()
              if isinstance(row, dict) and row.get("active")
              and not (isinstance(row.get("until"), (int, float)) and row["until"] <= now * 1000)} & set(free)
    scope = " this roster can use" if keys is not None else ""
    if len(cooled) == len(free):
        return "RED", f"all {len(free)} free routes{scope} are cooling"
    return "GREEN", f"{len(free) - len(cooled)} of {len(free)} free routes{scope} admit work"


USAGE_WINDOW = "24h"
# stats.db is written by the omp stats ingest, which reads omp's session files. The omp
# one-shot engine runs --no-session (engine_omp.command), so no session file is written and
# the database stops receiving rows: on 2026-12-13 its newest row was 2026-12-12 14:46Z
# while the plant kept waking, and the per-plant 24 h window read zero as if every plant
# were idle.  A day without a row is a dead writer, not a quiet host.
STATS_WRITER_MAX_AGE_S = 86400

# The wake streams are the only per-wake usage the plant still writes: an omp one-shot run
# keeps no session file, so stats.db (plant_usage above) stops advancing. Every wake's
# ``wakes/wake-<key>.prompt.out.jsonl`` carries a ``message_end`` per assistant turn with the
# provider, model and usage counters, decoded by ``omp_usage_text``. Scanning every plant's
# 1 h of streams measured 0.14 s (33 wakes) on 2026-12-14, so the fleet usage line can name
# which plant burns the shared subscriptions without the stats database.
WAKE_USAGE_WINDOW_H = 1.0


NO_YIELD_WINDOW_H = 24.0    # same window as the fleet no-yield finding (_unanswered_starts)
NO_YIELD_GRACE_S = 3600.0   # a wake younger than this has not failed yet (FLEET_UNANSWERED_S)


def _settled_keys(home) -> set:
    """Wake keys of ``home`` that have a yield receipt or a work record: the settled wakes.

    The name shape is the boundary's (``plant_view_boundary.wake_record``), not this
    module's: a record of any other shape is not a settled wake.
    """
    out = set()
    for suffix in (".yield.json", ".work.json"):
        for path in (Path(home) / "wakes").glob(f"*{suffix}"):
            record = plant_view_boundary.wake_record(path.name)
            if record:
                out.add(path.name[:-len(suffix)])
    return out


def wake_usage(now: float, *, hours: float = WAKE_USAGE_WINDOW_H, unit_dir=None) -> dict:
    """Token use per plant over the last ``hours``, from the wake streams.

    Mirrors :func:`plant_usage`: every registered plant is listed, a plant whose site cannot
    be read carries ``error`` instead of a zero, and a wake stream that cannot be read is
    skipped.  ``wakes`` counts the streams read.  A decode that
    carries a completion time is kept only when that time is inside the window: a stream's
    mtime says when it was last written, not when its turns ran, so a wake spanning the
    boundary would otherwise contribute tokens spent outside the advertised window (a
    3 h old turn in a just-touched stream was summed, reproduced 2026-12-18).  A turn
    carrying a usage block that ``omp_usage_text`` cannot read (a provider error with no
    response id, a missing counter) raises ``Uncountable``; dropping it silently made a
    working plant read as an idle one (bssh 2026-12-15: 27 assistant turns in three
    streams, 0 tokens), so the count lands in ``undecodable`` and the plant makes no zero
    claim.  A turn that decodes but carries no usage (tool result, user message) is not
    counted.  ``cost`` is the provider-reported spend the same turns carry: free-route
    plants (mishe, tgft, rtail, bssh read 0.00 on 2027-01-01 while burning 491M tokens/24 h)
    and paid ones (gbt+gk about $1.7/24 h) are told apart by it, so a reader does not
    optimize a token count that costs no money.

    ``no_yield_by_role`` counts, per role, starts in the last 24 h (older than an hour, so a
    running wake is not counted) whose key has no yield receipt and no work record: the wake
    never settled.  It is the same count as the fleet finding's ``_unanswered_starts``,
    split by role, because a plant can yield inside the window and still lose most of its
    wakes and a bare total does not say which role to fix (2026-12-16: bssh lost 109 of 199
    starts in 24 h, 62 of them builder).  Reads the same directory listing as the token scan.
    """
    plants = plant_lock.registry(Path(unit_dir or (Path.home() / ".config" / "systemd" / "user")))
    since = now - hours * 3600
    out: dict = {}
    for name, row in plants.items():
        home = (row or {}).get("home") if isinstance(row, dict) else None
        entry: dict = {"tokens": 0, "wakes": 0}
        out[name] = entry
        if not home:
            entry["error"] = "no bound site"
            continue
        try:
            entries = os.scandir(Path(home) / "wakes")
        except OSError as exc:
            entry["error"] = f"{type(exc).__name__}: {exc}"[:120]
            continue
        settled = _settled_keys(home)
        streams: list = []
        with entries:
            for stream in entries:
                key = omp_usage_text.stream_key(stream.name)
                if key is None:
                    continue
                streams.append(key)
                try:
                    if stream.stat().st_mtime < since:
                        continue
                    with open(stream.path, encoding="utf-8") as lines:
                        entry["wakes"] += 1
                        for line in lines:
                            if '"message_end"' not in line:
                                continue
                            try:
                                decoded = omp_usage_text.decode_line(line)
                            except omp_usage_text.Uncountable:
                                entry["undecodable"] = entry.get("undecodable", 0) + 1
                                continue
                            if decoded is None:
                                continue
                            if decoded[0] < since:
                                continue
                            _turns, output, inp, cache_read, cache_write, cost = decoded[3]
                            entry["tokens"] += output + inp + cache_read + cache_write
                            entry["cache_read"] = entry.get("cache_read", 0) + cache_read
                            entry["input"] = entry.get("input", 0) + inp
                            entry["output"] = entry.get("output", 0) + output
                            entry["cache_write"] = entry.get("cache_write", 0) + cache_write
                            entry["cost"] = entry.get("cost", 0.0) + cost
                except OSError:
                    continue
        no_yield: dict = {}
        for key in streams:
            parts = plant_view_boundary.wake_key_parts(key)
            if parts is None or key in settled:
                continue
            role, stamp = parts
            started = stamp / 1e9
            if not now - NO_YIELD_WINDOW_H * 3600 <= started <= now - NO_YIELD_GRACE_S:
                continue
            no_yield[role] = no_yield.get(role, 0) + 1
        if no_yield:
            entry["no_yield_by_role"] = no_yield
    return {"window_h": hours, "observed_at": now, "by_plant": out}


def _plant_prefixes(plants: dict) -> dict:
    """{"-<label>": plant} for every label a stats folder may start with.

    A stats folder is a cwd suffix (``-gk-novice-test`` for ``/home/mesh-home/gk-novice-test``).
    A plant is named two ways: by its unit prefix (the registry key, ``gk``) and by the
    directory that holds its site (``grainneukeln`` for ``.../grainneukeln/.mishe-tauftauf``).
    Both are candidates; the longest label wins, so ``-mishe-tauftauf2shell`` is not read as
    ``mishe`` unless no longer label fits.
    """
    labels = {}
    for name, row in plants.items():
        home = (row or {}).get("home")
        for label in (name, Path(home).parent.name if home else None):
            if label:
                labels["-" + label] = name
    return labels


def _under(folder: str, prefix: str) -> bool:
    """True when folder is prefix itself or a path below it (a ``-`` boundary follows).

    Manual slices, not ``startswith``: a new parsing site outside the named boundary
    adapters is refused by tools/check_parsing.py, and this is a label match, not a protocol.
    """
    return folder[:len(prefix)] == prefix and folder[len(prefix):len(prefix) + 1] in ("", "-")


def _owner(folder: str, labels: dict) -> str | None:
    """The plant a stats folder belongs to, or None when no label or two plants' labels match.

    The longest matching label wins only when every matching label names the same plant:
    ``-mishe`` and ``-mishe-tauftauf`` are both the main plant, while a folder matching two
    plants' labels (``-gk-novice`` vs ``-gk`` and ``-gk-novice``) is charged to neither.
    """
    hits = [label for label in labels if _under(folder, label)]
    if len({labels[h] for h in hits}) > 1:
        return None
    hit = max(hits, key=len, default=None)
    return labels[hit] if hit else None


def _bucket(rows: dict, plants: dict) -> dict:
    """Bucket stats folders by plant, so a row names the plant that burned a shared window.

    Every registered plant is listed (a zero is a real idle window), and a folder no plant
    label matches stays visible under ``unassigned`` instead of being dropped or guessed.
    A folder that only matches one plant's label with an extra ``-suffix`` (a sibling
    checkout named ``<plant>-newtrial``) is still attributed to that plant: the folder
    string alone cannot tell a subdirectory from a sibling directory, and the stats rows
    carry no path.  See ``_owner`` for the ambiguous case.
    """
    labels = _plant_prefixes(plants)
    out = {name: {"tokens": 0, "requests": 0} for name in plants}
    unassigned: dict = {}
    for folder, row in rows.items():
        plant = _owner(folder, labels)
        target = out[plant] if plant else unassigned.setdefault(folder, {"tokens": 0, "requests": 0})
        target["tokens"] += row["tokens"]
        target["requests"] += row["requests"]
    if unassigned:
        out["unassigned"] = unassigned
    return out


def _by_plant(rows: dict, plants: dict) -> dict:
    """Per-plant totals of ``_bucket``."""
    return _bucket(rows, plants)



def _last_seen(plants: dict, now: float, db_path=None) -> tuple[dict, str | None]:
    """({plant: newest stats timestamp ms}, error) over each plant's whole history.

    A plant whose 24 h window is zero is only *idle* if it has not run either; a plant with a
    recent row and a zero window means its spend sits under a folder no label maps (or in
    another stats home), which is a mapping finding, not an idle plant.  Ownership is decided
    per folder by ``_owner``, not from the window rows, so an empty window still ages the
    plants that ran.

    Read as one folder-grouped aggregate, not a newest-N scan: this host wrote 931458 rows in
    three months (10000 rows spanned 17 days on 2026-12-12), so any fixed row cap drops a
    plant that ran between cap rows ago and now and reads it as UNKNOWN.  ``MAX(timestamp)``
    grouped by folder is one row per distinct folder (17 on the real database, 1.6 s),
    whatever the row count.  Absence from the result is UNKNOWN, never idle.
    """
    labels = _plant_prefixes(plants)
    seen: dict = {}
    try:
        result = stats_boundary.query(db_path=db_path, group_by=["folder"], newest=True)
    except Exception as exc:  # the stats database is an external file; any failure is UNKNOWN, not idle
        return {}, f"{type(exc).__name__}: {exc}"
    if result.get("error"):
        return {}, str(result["error"])
    for row in result.get("rows") or []:
        plant = _owner(row.get("folder") or "", labels)
        stamp = row.get("max_ts")
        if plant and isinstance(stamp, int):
            seen[plant] = max(seen.get(plant, 0), stamp)
    return seen, None


def plant_usage(now: float, db_path=None, unit_dir=None) -> dict:
    """Token use per plant over USAGE_WINDOW, so a plant that burns a shared window is named.

    Read from OMP's stats database by folder, then bucketed by plant through the plant
    registry (see ``_bucket``). A read failure is recorded as the reason instead of a zero,
    so an unreadable total is never shown as an idle plant.  ``last_seen_at`` (ms) is the
    plant's newest row in the bounded scan, present only for plants the scan saw; a zero
    window with a fresh ``last_seen_at`` is a mapping question, not idleness.
    ``stats_writer_age_s`` and ``stats_writer_stale`` say whether the ingest that fills the
    database is still writing at all: every zero above means idle only when it is not stale.
    """
    try:
        report = token_usage.report(None, window=USAGE_WINDOW, now_ms=int(now * 1000), db_path=db_path)
    except Exception as exc:  # the stats database is an external file; any failure is a reason, not a crash
        return {"window": USAGE_WINDOW, "error": f"{type(exc).__name__}: {exc}"[:200]}
    if report.get("error"):
        return {"window": USAGE_WINDOW, "error": str(report["error"])[:200]}
    rows = {row["folder"]: {"tokens": row["tokens"], "requests": row["requests"]}
            for row in report.get("by_folder", [])}
    plants = plant_lock.registry(Path(unit_dir or (Path.home() / ".config" / "systemd" / "user")))
    by_plant = _bucket(rows, plants)
    last_seen, error = _last_seen(plants, now, db_path=db_path)
    for name, stamp in last_seen.items():
        if isinstance(by_plant.get(name), dict):
            by_plant[name]["last_seen_at"] = stamp
    usage = {"window": USAGE_WINDOW, "observed_at": now, "by_plant": by_plant}
    if error:
        usage["last_seen_error"] = error[:200]
    # A zero window is only idle when the writer is alive.  The newest row among the
    # registered plants is the writer's heartbeat: a plant that ran under any mapped folder
    # proves the ingest ran, and no row at all is UNKNOWN, never a calm zero.
    newest = max(last_seen.values(), default=None)
    if newest is None:
        usage["stats_writer_error"] = "no stats row for any plant; writer age UNKNOWN"
    else:
        age = max(0, now - newest / 1000)
        usage["stats_writer_age_s"] = round(age)
        usage["stats_writer_stale"] = age > STATS_WRITER_MAX_AGE_S
    return usage


def _mirror_signal(src_home, dst_home, name: str, now: float, value, reason: str, max_age: float) -> None:
    """Write one mirrored reading into a sibling, with the source's own value, cause and max_age.

    A source failure mirrors as a *readable* UNKNOWN: ``observe_unknown`` leaves ``.seen`` alone
    by design (a failed check is not evidence its input was fresh), but this producer did read
    the source and is that evidence.  Without the refresh a sibling that never had an OK
    observation of this name has no ``.seen`` at all and ``read`` answers "no readable
    observation", losing the provider cause the mirror just wrote (2026-12-13: gk/tgft
    budget-opencode-go).  The reading stays UNKNOWN either way: fail closed is unchanged.
    """
    known = signal_store.registry(dst_home).get(name, {})
    if not known:
        signal_store.register(dst_home, name, max_age=max_age, subscribers=(), wake_on="state", now=now)
    if value is None:
        signal_store.observe_unknown(dst_home, name, now=now, source=SOURCE, reason=reason or "unknown at source")
        signal_store.refresh(dst_home, name, now=now)
    else:
        signal_store.observe(dst_home, name, value, now=now, source=SOURCE, reason=reason)


def release_isolation_problems(home, registry: dict, config: dict) -> dict:
    """{plant: why} for a listed sibling whose pinned release would start this plant's units.

    The budget mirror is how a sibling's roles get their budget evidence, so a sibling
    pin that starts ``mishe-*`` wake or next-due units is a budget-allocation finding:
    its wakes and timers would run in this plant's slice.  ``cross_plant`` reads only the
    sibling's pinned source; each listed, registered sibling is judged alone so an
    unrelated neighbour is not named.  Carried as a finding, not a write refusal: the
    mirror is what the sibling needs, and the pinned release is fixed by its promotion.
    """
    out = {}
    prefix = plant_lock.site_prefix(Path(home)) or "mishe"
    for plant in config.get("plants", []):
        bound = (registry.get(plant) or {}).get("home")
        if not bound:
            continue
        # A plant's label (its unit prefix) is not its directory name: tgft lives in
        # finest-tunes/. Judge the directory this plant is actually bound to.
        root = str(Path(bound).resolve().parent)
        problems = cross_plant.release_problems(
            Path(home), our_prefix=prefix, our_marker=units.MARKER, only=Path(root).name)
        if problems:
            out[plant] = "; ".join(problems)[:200]
    return out


def publish(repo, home, unit_dir, *, now: float | None = None) -> dict:
    """Mirror the budget view into every listed sibling.  Returns {plant: "ok" | error text}."""
    now = time.time() if now is None else now
    home = Path(home)
    config = load_config(repo)
    budget = read_json(home / "engine" / "budget.json")
    if not isinstance(budget, dict) or budget.get("schema") != budget_producer.SCHEMA:
        raise ValueError("engine/budget.json missing or wrong schema")
    signals = {}
    for name in config.get("mirror_signals", []):
        try:
            sig = signal_store.read(home, name, now=now)
            entry = signal_store.registry(home)[name]
            signals[name] = (sig.value if sig.state == signal_store.OK else None, sig.reason or "", entry["max_age"])
        except (ValueError, KeyError):
            signals[name] = (None, "no such signal at source", 900.0)
    if "budget-free" in config.get("derived", []):
        value, reason = derive_free(budget, now)
        signals["budget-free"] = (value, reason, 900.0)
    usage = plant_usage(now, unit_dir=unit_dir)
    # Also keep the local copy: the budget view formats this file, and the local
    # engine/budget.json is written by the budget producer, which never computes usage.
    # stats.db stopped advancing at the --no-session cutover, so the token totals above are
    # zero for every plant; the wake streams are the only per-wake usage left, and they are
    # what says which plant burns.  Kept under its own key so a reader can tell the dead
    # database (by_plant) from the live streams (wake_usage) instead of summing them blindly.
    usage["wake_usage"] = wake_usage(now, unit_dir=unit_dir)
    # The stats.db column is frozen, so the 24 h figure the view shows comes from the wake
    # streams too (same reader, 24 h window), under its own key beside the 1 h one.
    usage["wake_usage_24h"] = wake_usage(now, hours=24, unit_dir=unit_dir)
    # Also keep the local copy: the budget view formats this file, and the local engine/budget.json
    # is written by the budget producer, which never computes per-plant usage.
    try:
        write_json(home / "engine" / "plant-usage.json", usage)
    except OSError:
        pass
    if "budget-free" in config.get("derived", []):
        _mirror_signal(home, home, "budget-free", now, *signals["budget-free"])
    out = {}
    registry = plant_lock.registry(Path(unit_dir))
    crossed = isolation_problems(registry, unit_dir)
    release = release_isolation_problems(home, registry, config)
    for plant, dst in sibling_homes(config, unit_dir, home).items():
        if plant in crossed:
            out[plant] = f"refused: {crossed[plant]}"
            continue
        try:
            copy = dict(budget)
            copy["fleet"] = {"from": plant_lock.site_prefix(home) or home.parent.name, "copied_at": now}
            if plant in release:
                copy["fleet"]["release_isolation"] = release[plant]
            copy["plant_usage"] = usage
            write_json(dst / "engine" / "budget.json", copy)
            for name, (value, reason, max_age) in signals.items():
                if name == "budget-free":
                    sib = sibling_free_keys(dst)
                    if sib is not None:
                        value, reason = derive_free(budget, now, keys=sib)
                _mirror_signal(home, dst, name, now, value, reason, max_age)
            out[plant] = f"ok; release isolation: {release[plant]}" if plant in release else "ok"
        except (OSError, ValueError) as exc:
            out[plant] = f"{type(exc).__name__}: {exc}"[:200]
    return out


def verdict(result: dict) -> tuple[int, str]:
    # A mirror entry is a status word, then detail: "ok" or "ok; <finding>" mirrored, "refused: ..."
    # or an exception's text is a failure.  The word is read by the boundary adapter, not here.
    bad = {p: r for p, r in result.items() if verdict_text.status_word(r) != "OK"}
    if not result:
        return 3, "no sibling plant is bound to a site named in fleet.json"
    if bad:
        return 2, "; ".join(f"{p}: {r}" for p, r in sorted(bad.items()))
    return 0, "mirrored to " + ", ".join(sorted(result))

# --- per-plant fleet findings (charter step 2) ---
# A failed unit or a silent plant is a finding on the fleet-budget signal itself, not only
# in the on-demand fleet view: on 2026-12-13 tgft had 12 failed units while its budget block
# read FRESH and fleet-budget read GREEN. The producer already runs every 5 min and already
# reads every registered plant's wakes for wake_usage, so the same scan answers this without
# a second duty. Thresholds mirror the fleet view's own urgent rule (_urgent in
FLEET_NO_YIELD_S = 86400.0
# The root-fs probe writes a sample every second, so a 5-minute-old file is a dead probe,
# not a slow one (release_promotion.PROBE_STALE_S); a doctor reads this same bound.
PROBE_STALE_S = 300


def _newest_yield(home, now: float, *, window_s: float | None = FLEET_NO_YIELD_S):
    """(newest yield stamp or None, error) from wake file names; only the window when given.

    A window is scanned for the finding (a plant encountered in practice yields daily), and
    ``window_s=None`` scans the whole history: an empty window then names the last yield ever
    instead of reading the same for a plant idle an hour and one dead three weeks.  An
    unreadable wakes directory is an error, never a silent plant: a missing directory is
    UNKNOWN, exactly as the fleet view's wake_rate reads it.
    """
    from . import plant_view_boundary
    newest = None
    try:
        with os.scandir(Path(home) / "wakes") as entries:
            for entry in entries:
                stamp = plant_view_boundary.yield_stamp(entry.name)
                if stamp is None or stamp > now + 3600 or stamp < 0:
                    continue
                if window_s is not None and now - stamp > window_s:
                    continue
                if newest is None or stamp > newest:
                    newest = stamp
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc}"[:120]
    return newest, None


FLEET_UNANSWERED_S = 3600.0
"""A wake start older than this with no yield is unanswered: the engine's hard cap is 35 min.
Measured 2026-12-15: 13 unanswered starts in the last 24 h in this plant, 13 in bssh, 16 in
gk, 2 in finest-tunes; nginx2root and rtail had none. A plant with a yield in the window can
still lose wakes, and the no-yield leg above cannot see that.

Same day, this plant's 21 unanswered starts split by work record: 3 had none (the host
restarted 16.6 h before the scan and their process vanished with it), 5 were cut at
first_output (a dead candidate, ~120-byte stream), 3 at hard_cap and 5 settled with no cut
and no yield (their commit or bookkeeping is in the work record). Only the first kind is a
lost wake; the rest already left their transcript, so the finding names the split.

Re-measured 2026-12-15T12:49Z: a start is only named once older than an hour (grace), so
``settled`` here means a wake that ended without a yield receipt, not one still running. A
one-hour grace over a day window is also the work inside the wakes directory: 54k names
scanned in ~1 s, so the split is cheap next to a plant read.

Re-measured 2026-12-15T16:29Z across the fleet: rtail's 28 were all one burst 03:04-05:23Z
whose work records claim no result and whose streams end ``turn.failed: workspace routing
discovery failed`` (a provider outage, not lost processes); tgft's 53 ``none`` records and
bssh's are the same kind. They are now ``errored``, so the split does not read a provider
failure as a clean settle.

The first_output count is not a dead-candidate count: a wake cut at the 120 s first-output
bound may have had a slow but live provider (median first event 9.5 s for subq-savant but
p90 412 s, 77 s / 433 s for muse-ember, measured from wake streams) or an empty aborted
request (0-byte stream, ``Request was aborted``). The finding keeps the cut kind; the
stream and the latency ledger are where a reader tells the two apart.

"""

ENGINE_BOUND_S = 1770.0
"""An ``errored`` start fills the bound AND its stream does not end on a provider error.

Measured 2026-12-15T22:15Z: bssh's 68 ``errored`` no-yield starts split 47 real provider
failures and 21 runs of exactly 1800 s; its sample cut at the cap was a ``message_end``
thought "Let me run with timing and capture output", so the work continued when the bound
fired. ``bookkeeping`` is what ``mishe yield`` classifies a wall edit without ``wall
outcome``, so those 21 read ``errored`` only because the receipt was never written, and
one count cannot tell a provider outage from a live run the bound ended. The work record
of a cap cut carries ``cut: hard_cap`` (work_receipts.complete) only when the engine
raised the timeout; the slack below 1800 keeps the count from moving on engine_seconds
rounding.

Seconds alone do not earn the key (pub, 2026-12-16): wake-health-1796616783709662200 ran
1873 s and ended `agent_end`/`stopReason: error` 429 after a failed `auto_retry_end`, a
provider failure that retried past the bound. So `@cap` also reads the stream tail: a
terminal provider error (or a missing/unreadable tail) stays `errored`, carrying its
provider class when the tail names one. Measured
across retained wakes: bssh 66 capped rows, 1 terminal-error; this plant 2 capped rows,
1 terminal-error (the health wake above) and 1 mid-work.
"""


def _stream_ends_on_provider_error(home, key: str) -> bool:
    """True when the wake stream ends on a terminal provider error (see router_text)."""
    from . import router_text
    return router_text.ends_on_provider_error(Path(home) / "wakes" / f"{key}.prompt.out.jsonl")


def _stream_provider_label(home, key: str) -> str | None:
    """A short provider class for a wake's terminal error, or None (see router_text).

    A Claude CLI wake keeps no event stream, only its one result document
    (``.prompt.out.json``), so a refusal there is read from that document through its own
    boundary.  Without this a spent weekly window settled as a flat ``errored`` with no
    cause (this plant, 2026-12-23: 9 of 11 unlabelled errored starts were Claude CLI runs
    refused ``usage_limit_reached``).
    """
    from . import router_text
    stream = Path(home) / "wakes" / f"{key}.prompt.out.jsonl"
    if stream.exists():
        label = router_text.provider_class(stream)
        if label:
            # A monthly cap is not a rate limit: it stays blocked until the reset date, so
            # the view names it apart from a transient 429 (gk 2026-01-02: OpenCode Go
            # "usage limit reached (monthly, resets in 14d 7h)").
            if label == "HTTP 429" and "monthly" in (router_text.terminal_error_label(stream) or "").lower():
                return "HTTP 429 monthly cap"
            return label
        # A withdrawn model is a dead start: omp prints 'Model "provider/id" not found'
        # and exits without writing an event, so provider_class finds nothing and a plant
        # whose whole route names it read as a flat "errored" (2026-12-24: bssh and tgft
        # lost every wake after subq-savant-1.4-free was withdrawn, 246 and 246 starts).
        missing = router_text.unresolved_model_class(stream)
        if missing:
            return missing
    document = claude_error_text.load(Path(home) / "wakes" / f"{key}.prompt.out.json")
    text = claude_error_text.refusal(document)
    if not text:
        return None
    status = claude_error_text.api_status(document)
    return f"HTTP {status}" if status else text[:60]


def _has_stream(home, key: str) -> bool:
    """True when the wake left engine output, so its process ran.

    A Claude CLI wake's output is its result document (``.prompt.out.json``), so a
    document-only wake has run too: without it such a start read ``lost`` (a vanished
    process) while its refusal sat on disk.
    """
    for suffix in (".prompt.out.jsonl", ".prompt.out.json"):
        try:
            return (Path(home) / "wakes" / f"{key}{suffix}").stat().st_size > 0
        except OSError:
            continue
    return False


CONTAINMENT_STATE = Path("/var/lib/mishe-containment")
"""Where the host containment sentinel archives its latches and trips (host_containment.STATE).

Read only, for naming the cause of a no-yield wake: the guard's ``stop()`` writes
``cgroup.kill`` to the plant slice, so a trip and an unfinished stream end together.
"""

KILL_MATCH_S = 120.0
"""How close a stream's end and a containment trip must be to call the trip the cause.

One sample of slack: the io probe takes up to 5 s, ``stop()`` follows, and the unit's last
stream write is a few seconds before the SIGKILL. Measured 2026-12-17 09:56:48Z: thirteen
wake units killed together, their streams ending 1-41 s before the trip record. A wake
that ended minutes away from any trip keeps the plain class.
"""


def _containment_trips(state: Path | None = None) -> list[tuple[float, str]]:
    """[(epoch, reason)] of archived containment trips, oldest first; empty when unreadable.

    A trip is archived as ``trip-<ns>.json``/``tripped-<ns>.json`` under the guard's state
    directory. The directory belongs to the root sentinel, so a plant may not be able to
    read it: that is an empty list (the plain class), never an error of the finding.
    """
    state = CONTAINMENT_STATE if state is None else state
    trips: list[tuple[float, str]] = []
    try:
        paths = list(state.glob("trip-*.json")) + list(state.glob("tripped-*.json"))
    except OSError:
        return trips
    for path in paths:
        try:
            row = read_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        at, why = row.get("at"), row.get("reason")
        if isinstance(at, (int, float)) and not isinstance(at, bool) and isinstance(why, str):
            trips.append((float(at), why))
    trips.sort()
    return trips


def _killed_by(stream: Path, trips: list[tuple[float, str]], started: float | None = None) -> str | None:
    """The containment trip reason that ended this stream, or None.

    The stream's mtime is its last write, within seconds of the kill (measured 2026-12-17
    09:56:48: thirteen wake units SIGKILLed together, their streams ending 1-41 s before
    the trip record). Nearest trip wins, only within ``KILL_MATCH_S``, and never one from
    before the wake started (``started``): an unrelated old trip cannot name a cause.
    """
    try:
        ended = stream.stat().st_mtime
    except OSError:
        return None
    if started is not None:
        trips = [trip for trip in trips if trip[0] >= started]
    if not trips:
        return None
    at, why = min(trips, key=lambda trip: abs(trip[0] - ended))
    return why if abs(at - ended) <= KILL_MATCH_S else None


def _unanswered_starts(home, now: float, *, window_s: float = FLEET_NO_YIELD_S,
                       grace_s: float = FLEET_UNANSWERED_S, trips=None,
                       newest: dict | None = None) -> tuple[dict | None, str | None]:
    """({outcome: count} of starts in the window older than ``grace_s`` with no yield, error).

    When ``newest`` is a dict, it is filled with ``outcome -> newest started timestamp`` so
    the finding can say whether a cause is still firing or only aging out of the 24 h
    window (measured 2026-12-24: bssh/tgft read as broken long after their withdrawn-model
    engine configs were repaired at 05:38Z, because 332/380 pre-repair starts keep the
    24 h count high).

    Read from file names alone, like ``_newest_yield``: a wake writes its start marker
    (``.prompt.md`` / ``.work-start.json``) before running and its ``.yield.json`` after,
    all named by the same key, so a start with no yield of its own key is a wake that
    never ended.  The outcome splits it by the wake's own work record, because the one
    count read the same for a vanished process and a settled wake whose transcript is
    already on disk: ``lost`` has no ``.work.json`` and no stream (the start marker wrote
    and the process left nothing), ``killed (<reason>)`` has a stream but no ``.work.json``
    whose end coincides with a host containment trip (the guard SIGKILLs the slice, so the
    stream has no terminal event), ``abandoned`` is that same shape with no trip to name,
    ``cut:<kind>`` ended with an engine cut,
    ``errored`` settled without a claimed result (the engine failed, e.g. a provider
    turn.failed, and the mind never got to yield), and ``settled`` ended with no cut, a
    claimed result and no yield receipt.  ``None`` is an unreadable wakes directory, never
    a silent zero.
    """
    from . import plant_view_boundary
    try:
        names = os.listdir(Path(home) / "wakes")
    except OSError as exc:
        return None, f"{type(exc).__name__}: {exc}"[:120]
    if trips is None:
        trips = _containment_trips()   # once per scan; see the per-wake note below
    yielded: set[str] = set()
    starts: dict[str, str] = {}
    recorded: set[str] = set()
    for name in names:
        record = plant_view_boundary.wake_record(name)
        if record is None:
            continue
        kind, stamp = record
        if kind == "yield":
            yielded.add(stamp)
        elif kind == "work":
            recorded.add(stamp)
        else:
            starts[stamp] = plant_view_boundary.wake_key(Path(name))
    counts: dict[str, int] = {}
    for stamp, key in starts.items():
        started = int(stamp) / 1e9
        if stamp in yielded or started > now or now - started < grace_s or now - started > window_s:
            continue
        # A stream but no work record: the engine ran and the harness never settled it.
        # Not `lost` (no process evidence at all) and not `errored` (no work record to read
        # a cut or a claim from): this plant, 2026-12-15 19:34Z, 3 wakes killed with
        # the containment trip after 878-5.6 MB of stream and no work record.
        outcome = "lost"
        if _has_stream(home, key):
            # Name the kill when the guard tripped it: the sentinel's stop() SIGKILLs the
            # slice, so these streams end with no terminal event and no work record
            # (measured 2026-12-18: 35 of 39 such wakes in 24 h ended within 41 s of a
            # trip, 5 h of engine time). Keeps the plain class when the state is unreadable.
            # The trips were read once before the loop: re-globbing them per wake cost
            # 4.6 s of a 20 s producer run over 110 wakes (2026-12-22).
            killed = _killed_by(Path(home) / "wakes" / f"{key}.prompt.out.jsonl", trips, started)
            outcome = f"killed ({killed})" if killed else "abandoned"
        if stamp in recorded:
            outcome = "settled"
            work: dict = {}
            try:
                work = read_json(Path(home) / "wakes" / f"{key}.work.json") or {}
            except (OSError, ValueError):
                work = {}
            cut = work.get("cut") or {}
            if cut.get("kind") not in (None, "none"):
                outcome = f"cut:{cut['kind']}"
            elif work.get("claimed_result") is None:
                seconds = work.get("engine_seconds")
                capped = (isinstance(seconds, (int, float)) and seconds >= ENGINE_BOUND_S
                          and not _stream_ends_on_provider_error(home, key))
                if capped:
                    outcome = "errored@cap"
                else:
                    # Name the provider cause when the tail carries one, so a refused or
                    # rate-limited wake is not read as a mind that died mid-work (rtail
                    # 2026-12-16: 79 errored were 51 routing-discovery failures and 28 429s).
                    label = _stream_provider_label(home, key)
                    outcome = f"errored ({label})" if label else "errored"
        counts[outcome] = counts.get(outcome, 0) + 1
        if newest is not None and (newest.get(outcome) is None or started > newest[outcome]):
            newest[outcome] = started
    return counts, None


def _unanswered_text(counts: dict, *, newest: dict | None = None, now: float | None = None) -> str:
    """`N wake(s) started in the last 24h with no yield (a lost, b errored, c errored@cap, …)`.

    ``errored@cap`` reads after ``errored`` in the size order, and a reader tells the two
    apart by the key: a provider failure versus a run the 1800 s bound ended (see
    ENGINE_BOUND_S).  With ``newest`` (outcome -> newest started timestamp) and ``now``,
    each class carries the age of its newest start, so a high count of an already-fixed
    cause is not mistaken for an active one.
    """
    total = sum(counts.values())
    parts = []
    for k in sorted(counts, key=lambda k: (-counts[k], k)):
        part = f"{counts[k]} {k}"
        when = (newest or {}).get(k)
        if when is not None and now is not None:
            part += f" (newest {_age_phrase(max(now - when, 0.0))} ago)"
        parts.append(part)
    return f"{total} wake(s) started in the last 24h with no yield ({', '.join(parts)})"


def _age_phrase(seconds: float) -> str:
    """An age a reader judges at a glance: minutes, hours, then days (display only)."""
    if seconds < 5400:
        return f"{seconds / 60:.0f} min"
    if seconds < 48 * 3600:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 86400:.1f} d"

FAILED_NAMES_SHOWN = 6


def _failed_units_by_prefix(plants: dict, *, runner=None) -> tuple[dict, str | None]:
    """({plant: [failed unit names]}, error) from one ``systemctl --user`` read, longest prefix wins.

    Mirrors tools/fleet_view.failed_units (including the unassigned bucket) so the signal
    and the view cannot disagree about which plant a unit belongs to. Names are kept, not
    only counts: a count cannot tell 13 failures from one missing producer tree (tgft,
    2026-12-14) from 13 distinct faults, and the reader then re-runs systemctl to learn it.
    A systemctl failure is the error, never a calm zero. ``runner`` is injectable for tests.
    """
    import subprocess
    from . import plant_view_boundary
    run = runner
    if run is None:
        def run(argv, **kw):
            return subprocess.run(argv, capture_output=True, text=True, timeout=10)
    try:
        result = run(["systemctl", "--user", "list-units", "--state=failed", "--all",
                      "--plain", "--no-legend"])
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"{type(exc).__name__}: {exc}"
    if result.returncode != 0:
        return {}, f"systemctl exit {result.returncode}: {plant_view_boundary.first_line(result.stderr or '')}"
    prefixes = {f"{name}-": name for name in plants}
    prefixes.update({f"plant-{name}-": name for name in plants})
    names: dict[str, list[str]] = {name: [] for name in plants}
    unassigned: list[str] = []
    for unit in plant_view_boundary.failed_unit_names(result.stdout):
        hits = [p for p in prefixes if unit[:len(p)] == p]
        if hits:
            names[prefixes[max(hits, key=len)]].append(unit)
        else:
            unassigned.append(unit)
    if unassigned:
        names["unassigned"] = unassigned
    return names, None


def _failed_text(label: str, units: list[str]) -> str:
    """`<label>: N failed unit(s): a, b, … (+k more)` — count first, names capped."""
    shown = ", ".join(sorted(units)[:FAILED_NAMES_SHOWN])
    rest = len(units) - FAILED_NAMES_SHOWN
    tail = f" (+{rest} more)" if rest > 0 else ""
    return f"{label}: {len(units)} failed unit(s): {shown}{tail}"


PIN_LAG_RED_S = 3 * 3600.0
"""Pin age beyond which a sibling's runtime is a fleet finding (mirrors pin-lag's red_age).

On 2026-12-16 gk/bssh/rtail ran pin b5b75a3 (2026-11-26, 3112 commits behind HEAD)
and nginx2root 0d686bb (2026-11-20) while fleet-budget read calm on the pin leg:
_pin_problem judged pointer/record agreement only, never age. A sibling on a
months-old release misses scheduler/budget fixes it cannot see, so age is judged here.
"""


def _promoter_units(unit_dir, name: str) -> list[str]:
    """Promotion units installed for ``name``: a cadence that starts promotions, or a pin-delivery watcher.

    A plant whose pin trails needs something in its own unit prefix that moves the pin. Only
    this plant's ``mishe`` prefix carries ``producer-delivery-cadence``; a sibling's
    ``producer-release`` publishes its own GitHub release and never promotes a pin (checked
    2026-12-19: gbt/rtail/tgft have no promotion unit at all, and bssh's release.sh exits 0
    while its pin stays put). Naming that distinction keeps a reader from hunting a stalled
    promoter in a plant that has none.
    """
    directory = Path(unit_dir or (Path.home() / ".config" / "systemd" / "user"))
    wanted = (f"{name}-producer-delivery-cadence.timer", f"{name}-producer-pin-delivery.timer")
    return [unit for unit in wanted if (directory / unit).exists()]


def _pin_problem(home, now: float | None = None, *, runner=None, name: str | None = None,
                 unit_dir=None) -> str | None:
    """A finding when the pin pointer is dangling, its record disagrees, or it is stale.

    Mirrors tools/fleet_view.pin_rows: ``runtime/current`` is the authority and
    ``health/runtime-release.json`` its mirror, so a disagreement is shown, never silently
    resolved. A plant with neither readable is UNKNOWN in the view but is not, by itself, a
    fleet RED here: pin absence is a per-plant fact the view already names, and the no-yield
    and failed-unit legs below catch a plant that is actually stalled. A symlink whose
    target is gone is different: ``realpath`` still names the sha, so record and pointer
    agree while the plant runs nothing — that is a finding, not agreement.

    Age: when the pin names a commit in the owner repo (the pin's parent checkout)
    and that checkout's HEAD has moved past it, the oldest unreleased commit's age
    is judged against PIN_LAG_RED_S (pin-lag's red_age). An unreadable git read or
    a pin that is not an ancestor of HEAD yields no age finding — pin-lag (UNKNOWN)
    and the legs above own those shapes; this leg must never invent a lag it cannot read.

    A stale pin whose plant has no promotion unit in ``unit_dir`` says so: that pin
    cannot move by any timer of its own, so the finding names the missing promoter
    instead of leaving a resolver to look for a stalled one.
    """
    home = Path(home)
    record = read_json(home / "health" / "runtime-release.json")
    sha = record.get("sha") if isinstance(record, dict) and isinstance(record.get("sha"), str) else ""
    link = home / "runtime" / "current"
    pointed = Path(os.path.realpath(link)).name if link.is_symlink() else ""
    if link.is_symlink() and not link.exists():
        return f"pin target missing (pointer {pointed[:9]})"
    if sha and pointed and sha != pointed:
        return f"pin record stale (pointer {pointed[:9]}, record {sha[:9]})"
    pin = pointed or sha
    if not pin or now is None:
        return None
    # A sibling's pin names a commit of THIS plant's repo, not of the sibling's
    # checkout (gk's pin 2163b27 is not an object in grainneukeln). Judge against
    # the repo that owns the pin: this module's own tree root. The fleet-budget
    # unit runs the pinned copy whose parents[2] is that release, and its git
    # dir is the mishe checkout's when the release was materialized from it;
    # in tests the runner answers regardless of -C.
    repo = Path(__file__).resolve().parents[2]
    if runner is None:
        import subprocess

        def runner(argv, **kw):
            return subprocess.run(argv, capture_output=True, text=True, timeout=10)
    try:
        head = runner(["git", "-C", str(repo), "rev-parse", "HEAD"])
        if head.returncode != 0:
            return None
        head_sha = git_base_text.first_line(head.stdout)
        if not head_sha or head_sha == pin:
            return None
        anc = runner(["git", "-C", str(repo), "merge-base", "--is-ancestor", pin, head_sha])
        if anc.returncode != 0:
            return None
        log = runner(["git", "-C", str(repo), "log", f"{pin}..{head_sha}", "--format=%ct"])
        if log.returncode != 0:
            return None
    except (OSError, Exception):
        return None
    times = git_base_text.unix_times(log.stdout)
    if not times:
        return None
    age = now - times[0]
    if age <= PIN_LAG_RED_S:
        return None
    behind = (f"pin stale (pin {pin[:9]}, {len(times)} commit(s) behind HEAD, "
              f"oldest unreleased {_age_phrase(age)} old, limit {_age_phrase(PIN_LAG_RED_S)})")
    if name and not _promoter_units(unit_dir, name):
        # Short on purpose: one mirrored signal is capped at producers.REASON_MAX (1200 chars),
        # and the long sentence once pushed the last plants' findings out of the reading
        # entirely (mishe's no-yield split was cut mid-word at 20:15Z, 2026-12-23). The pin
        # line above already names the lag; this adds only why it cannot move.
        return f"{behind}; no promotion unit installed for {name}, so this pin cannot move"
    return behind


def _probe_problem(home, name: str, now: float, fields: dict) -> str | None:
    """A finding when the plant's root-fs probe is not live with fresh samples; None when it is.

    The probe is the plant's only continuous root-filesystem observation, and systemd never
    retries a unit its containment condition skipped: on 2026-12-14 rtail's and nginx2root's
    probes had been dead since the 2026-12-13 stop, so their doctors ran RED and every
    root-fs check read an empty sample, while fleet-budget (failed units, yields, pin) stayed
    calm because a skipped probe is neither failed nor silent. ``fields`` is this unit's row
    from one ``systemctl show`` read (LoadState, ActiveState, ConditionResult): an unknown
    unit also reports ConditionResult=no, so the skipped wording needs LoadState=loaded.
    """
    from . import release_boundary, release_promotion
    unit = release_promotion.dual_probe_unit(name)
    state = fields.get("ActiveState") or "UNKNOWN"
    if state != "active":
        if fields.get("LoadState") == "not-found":
            return f"{name}: root-fs probe {unit} not installed"
        skipped = (" skipped by its condition and never restarted"
                   if fields.get("ConditionResult") == "no" else "")
        return f"{name}: root-fs probe {unit} {state}{skipped}"
    newest = release_boundary.newest_sample_at(Path(home) / "operator" / "dual-probe.jsonl")
    if newest is None:
        return f"{name}: root-fs probe active but operator/dual-probe.jsonl has no readable sample"
    if now - newest > PROBE_STALE_S:
        return f"{name}: root-fs probe sample {now - newest:.0f}s old (limit {PROBE_STALE_S:.0f}s)"
    return None

def parked_paths(plants: dict, *, runner=None) -> tuple[dict, str | None]:
    """({plant: [disabled wake paths]}, error) from one ``list-unit-files`` read; empty lists omitted.

    A plant whose every ``<prefix>-wake-*.path`` is disabled takes no triggers, so its silence
    is a decision, not a stall: nginx2root has been parked since 2026-11-20 and read as "no
    yield in 24h; last yield 24.7 d ago" beside genuinely stalled plants.  Only a plant with
    at least one wake path and all of them disabled is parked; a partially disabled plant is
    still working and is judged by its yields.  A systemctl failure is the error, never a
    calm fleet, and a plant with no installed wake path is not parked (its units are missing,
    which its failed-unit and probe legs already judge).
    """
    import subprocess
    from . import plant_view_boundary
    run = runner
    if run is None:
        def run(argv, **kw):
            return subprocess.run(argv, capture_output=True, text=True, timeout=10)
    try:
        result = run(["systemctl", "--user", "list-unit-files", "--no-legend", "--plain"])
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"{type(exc).__name__}: {exc}"
    if result.returncode != 0:
        return {}, f"systemctl exit {result.returncode}: {plant_view_boundary.first_line(result.stderr or '')}"
    seen = plant_view_boundary.wake_path_rows(result.stdout or "", plants)
    out: dict[str, list[str]] = {}
    for name, rows in seen.items():
        if rows and all(state == "disabled" for _, state in rows):
            out[name] = sorted(unit for unit, _ in rows)
    return out, None


def _probe_states(plants: dict, *, runner=None) -> tuple[dict, str | None]:
    """({plant: show fields}, error) for every plant's root-fs probe from one systemctl read.

    A plant is judged on its own ``<prefix>-dual-probe.service``: the plants share one user
    manager, so a prefix mix-up would otherwise read another plant's live probe as its own.
    A systemctl failure is the error, never a calm fleet; a unit systemd does not know
    appears as ``LoadState=not-found`` and is judged inactive. ``runner`` is injectable.
    """
    import subprocess
    from . import release_boundary, release_promotion
    run = runner
    if run is None:
        def run(argv, **kw):
            return subprocess.run(argv, capture_output=True, text=True, timeout=10)
    by_unit = {release_promotion.dual_probe_unit(name): name for name in plants}
    argv = ["systemctl", "--user", "show", "-p", "Id", "-p", "LoadState", "-p", "ActiveState",
            "-p", "ConditionResult", *sorted(by_unit)]
    try:
        result = run(argv)
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"{type(exc).__name__}: {exc}"
    if result.returncode != 0:
        return {}, f"systemctl exit {result.returncode}"
    out: dict[str, dict] = {}
    for fields in release_boundary.unit_blocks(result.stdout or ""):
        name = by_unit.get(fields.get("Id"))
        if name:
            out[name] = fields
    return out, None

def _revive_states(plants: dict, *, runner=None) -> tuple[dict, str | None]:
    """({plant: show fields}, error) for every plant's revive timer from one systemctl read.

    Self-revival is the culture's recovery path, so a dead ``plant-<p>-revive.timer`` is a
    fleet finding, not a silent gap: the plant would stay down after the next trip. One
    ``show`` read like the probe leg; a unit systemd does not know appears as
    ``LoadState=not-found`` and is judged not installed. ``runner`` is injectable.
    """
    import subprocess
    from . import release_boundary, release_promotion
    run = runner
    if run is None:
        def run(argv, **kw):
            return subprocess.run(argv, capture_output=True, text=True, timeout=10)
    by_unit = {release_promotion.revive_timer_unit(name): name for name in plants}
    argv = ["systemctl", "--user", "show", "-p", "Id", "-p", "LoadState", "-p", "ActiveState",
            "-p", "ConditionResult", *sorted(by_unit)]
    try:
        result = run(argv)
    except (OSError, subprocess.SubprocessError) as exc:
        return {}, f"{type(exc).__name__}: {exc}"
    if result.returncode != 0:
        return {}, f"systemctl exit {result.returncode}"
    out: dict[str, dict] = {}
    for fields in release_boundary.unit_blocks(result.stdout or ""):
        name = by_unit.get(fields.get("Id"))
        if name:
            out[name] = fields
    return out, None


def _revive_problem(name: str, fields: dict, *, parked: bool) -> str | None:
    """A finding when the plant's revive timer is not live; None when it is (or must not be).

    A parked plant (all wake paths disabled, e.g. nginx2root) runs no revive timer by
    decision, so its absence is not a finding. Every other plant must have one: without it
    a trip leaves the plant down until a human or the main kick notices.
    """
    if parked:
        return None
    state = fields.get("ActiveState") or "UNKNOWN"
    if state == "active":
        return None
    if fields.get("LoadState") == "not-found":
        return f"{name}: self-revival timer not installed"
    skipped = (" skipped by its condition and never restarted"
               if fields.get("ConditionResult") == "no" else "")
    return f"{name}: self-revival timer {state}{skipped}"


def _mirror_problem(dst_home, name: str, now: float) -> str | None:
    """A finding when a sibling's mirrored budget reading is missing or stale.

    One culture, one budget view: a sibling whose ``budget*`` mirror cannot be read (no
    registration, no reading) or is older than twice its declared ``max_age`` is spending
    blind -- its roles hold for lack of evidence, or worse run on a stale GREEN. The
    mirror carries the source's max_age, so expiry is judged against the sibling's own
    registration.
    """
    try:
        entry = signal_store.registry(dst_home).get(name)
        if not entry:
            return f"budget mirror {name!r} not registered"
        reading = signal_store.recorded(dst_home, name)
        if reading is None:
            return f"budget mirror {name!r} has no readable reading"
        observed = reading.get("observed_at")
        if not isinstance(observed, (int, float)):
            return f"budget mirror {name!r} has no observed_at"
        # An unchanged reading keeps its edge observed_at: signal_store.observe touches only
        # .seen and .cause while the value stays the same (2026-12-16: gk/tgft budget mirrors
        # were named stale for hours while their .seen was 60 s old and the writer ran on time).
        # Freshness is .seen, the same stamp signal_store.read expires against.
        try:
            seen = (Path(dst_home) / "signals" / f"{name}.seen").stat().st_mtime
        except OSError:
            return f"budget mirror {name!r} has no readable reading"
        max_age = float(entry.get("max_age") or 0)
        if max_age > 0 and now - seen > 2 * max_age:
            return (f"budget mirror {name!r} stale "
                    f"({_age_phrase(now - seen)} old, limit {_age_phrase(2 * max_age)})")
    except (OSError, ValueError, TypeError):
        return f"budget mirror {name!r} unreadable"
    return None


def _signal_producer_live(home, name: str, now: float) -> bool:
    """True when ``signals/NAME.ran`` beat within the signal's registered max_age.

    A non-OK reading whose producer still beats is a live producer reporting the world
    (a spent quota, say); only a signal whose beat stopped is a dead gate whose
    producers no longer refresh it.
    """
    try:
        reg = signal_store.registry(home)
        entry = reg.get(name) if isinstance(reg, dict) else None
        max_age = float(entry.get("max_age")) if isinstance(entry, dict) else 0.0
        ran = (Path(home) / "signals" / f"{name}.ran").stat().st_mtime_ns / 1e9
    except (OSError, ValueError, TypeError):
        return False
    return max_age > 0 and 0.0 <= now - ran <= max_age


def _spontaneous_free_route(home, role: str, kind: str, now: float | None) -> bool:
    """True when spontaneous wakes of this role admit on a free route with a slot.

    ``owed.check`` ORs the budget gate with ``engine_router.has_free_route``. A role
    file naming a paid engine can still be routed through a free candidate in
    ``engine/routes.json``, so a dead gate must not claim its spontaneous wakes wait.
    """
    if kind == "free-model role":
        return True
    if now is None:
        return False
    try:
        return engine_router.has_free_route(home, role, now=now, require_slot=True)
    except (OSError, ValueError):
        return False


def _budget_free_model_ids(home) -> set[str]:
    """Model ids the budget view marks free (``opencode-go/beam-contributor`` lacks "free" in its name)."""
    from . import router_text
    try:
        budget = read_json(Path(home) / "engine" / "budget.json")
    except (OSError, ValueError):
        return set()
    rows = budget.get("free_models") if isinstance(budget, dict) else None
    if not isinstance(rows, dict):
        return set()
    out: set[str] = set()
    for key, row in rows.items():
        if isinstance(row, dict) and row.get("free") is True and isinstance(key, str):
            model = router_text.candidate_key_model(key)
            if model:
                out.add(model)
    return out


def _engine_budget_problems(home, signals: set[str] | None = None, *, now: float | None = None,
                            mirror_signals: tuple | list = ()) -> list[str]:
    """Role configs under ``engines/*.json`` that name no ``budget_signal``, or one their site does not register.

    ``owed._budget_gate`` falls back to the aggregate ``budget`` signal when the field is
    absent.  That signal is RED on any account alert (a stale or unreadable account), so a
    role with a paid engine waits on an unrelated account and a free-model role waits on a
    paid account instead of ``budget-free``.  A configured signal that the site's registry
    lacks is the same misleading gate by another name: ``signal_store.read`` raises "not
    registered", so ``owed._budget_gate`` returns False (bssh, 2026-12-20: four free-model
    roles name ``budget-free``, which only a fleet mirror would register, while the plant is
    outside fleet.json).  The consequence differs by role kind, and the message says which:
    a paid role's spontaneous wakes are held by that gate; a free-model role's are not,
    because ``owed`` ORs the gate with ``engine_router.has_free_route`` (a free route with a
    slot admits them anyway) -- but its paid inference still waits on a signal that can
    never turn green, and a gate that reads "not registered" hides a real misconfiguration.
    Unreadable or non-object files are left to their own validator; only readable configs
    are judged here.  ``signals`` is the site's registered names; None skips that leg.
    When ``now`` is given, a registered signal that was observed and has since expired
    (UNKNOWN/STALE with an ``observed_at`` and no fresh ``.ran`` beat) is also named: the
    gate exists but its producer stopped, so a paid role waits forever while its wakes
    keep being triggered.  rtail's ``budget-codex`` read UNKNOWN since 2026-12-16 while its
    codex roles ran 137 wakes that all died on the shared spent window (2026-12-23).  A
    live producer beating within its max_age is reporting the world (a spent account
    quota, say), not a dead gate, and is left to the signal's own subscribers.  For a
    plant in ``mirror_plants`` its mirror signals are skipped: a stale mirror is already
    reported by ``_mirror_problem``.
    """
    # Roles sharing one (signal, kind, engine, model, admits_free) are one finding, not one
    # per role: bssh's four free-model roles naming budget-free said the same 295-char
    # sentence four times and crowded every other plant out of the fleet detail (2026-12-23).
    # Order is first seen.  ``admits_free`` is whether a free route with a slot keeps the
    # role's spontaneous wakes admitting despite the gate (owed ORs the gate with it).
    grouped: dict[tuple, list[str]] = {}
    dead: dict[tuple, tuple[list[str], Signal]] = {}
    mismatched: dict[tuple, list[str]] = {}
    paid_gates = ("budget-claude", "budget-codex", "budget-opencode-go")
    try:
        paths = _role_config_paths(home)
    except OSError:
        return []
    free_ids = _budget_free_model_ids(home)
    for path in paths:
        try:
            config = read_json(path)
        except (OSError, ValueError):
            continue
        if not isinstance(config, dict):
            continue
        engine = str(config.get("engine") or "UNKNOWN")
        model = str(config.get("model") or "UNKNOWN")
        free = "free" in model.lower() or model in free_ids
        kind = "free-model role" if free else "paid role"
        signal = config.get("budget_signal")
        if isinstance(signal, str) and signal:
            if signals is not None and signal not in signals:
                admits = _spontaneous_free_route(home, path.stem, kind, now)
                grouped.setdefault((signal, kind, engine, model, admits), []).append(path.stem)
            elif signals is not None and signal in signals:
                # A registered gate of the wrong kind admits the role on evidence that does not
                # describe its account: a paid model under budget-free keeps waking while its
                # spent paid account fails provider-side (gbt paid opencode-go roles, 2026-12-24:
                # free routes still yielded while the paid Go allowance was exhausted), and a
                # free model under a paid gate waits for an account it never draws.
                if (not free and signal == "budget-free") or (free and signal in paid_gates):
                    mismatched.setdefault((signal, kind, engine, model), []).append(path.stem)
            if (now is not None and signal not in mirror_signals
                    and (signals is None or signal in signals)):
                try:
                    reading = signal_store.read(home, signal, now=now)
                except (OSError, ValueError):
                    reading = None
                if (reading is not None and reading.state != signal_store.OK
                        and reading.observed_at is not None
                        and not _signal_producer_live(home, signal, now)):
                    admits = _spontaneous_free_route(home, path.stem, kind, now)
                    dead.setdefault((signal, kind, engine, model, admits), ([], reading))[0].append(path.stem)
            continue
        grouped.setdefault((None, kind, engine, model, False), []).append(path.stem)
    out: list[str] = []
    for (signal, kind, engine, model, admits), roles in grouped.items():
        named = (f"role {roles[0]!r}" if len(roles) == 1
                 else "roles " + ", ".join(repr(r) for r in roles))
        who = f"{named} ({kind}, engine {engine}, model {model})"
        if signal is None:
            out.append(f"{who} has no budget_signal; it falls back to the aggregate 'budget' signal")
            continue
        effect = ("its spontaneous wakes still admit on a free route with a slot, but its "
                  "paid inference waits on a signal this site can never turn green" if admits
                  else "its spontaneous wakes wait with no producer to make it green")
        out.append(f"{who} "
                   f"{'names' if len(roles) == 1 else 'name'} budget_signal {signal!r}, which this site "
                   f"does not register: {effect}")
    for (signal, kind, engine, model), roles in mismatched.items():
        named = (f"role {roles[0]!r}" if len(roles) == 1
                 else "roles " + ", ".join(repr(r) for r in roles))
        who = f"{named} ({kind}, engine {engine}, model {model})"
        verb = "names" if len(roles) == 1 else "name"
        if signal == "budget-free":
            out.append(f"{who} {verb} budget_signal 'budget-free', a free-route gate that does not "
                       "describe its paid account: its wakes admit while that account is spent or "
                       "blocked and fail provider-side")
        else:
            out.append(f"{who} {verb} budget_signal {signal!r}, a paid-account gate a free model "
                       "never draws: its wakes wait when that account is spent")
    if now is not None:
        for (signal, kind, engine, model, admits), (roles, reading) in dead.items():
            if reading.observed_at is None:
                continue
            named = (f"role {roles[0]!r}" if len(roles) == 1
                     else "roles " + ", ".join(repr(r) for r in roles))
            who = f"{named} ({kind}, engine {engine}, model {model})"
            age = max(0.0, now - reading.observed_at)
            reason = reading.reason or "no reason recorded"
            if len(reason) > 120:
                reason = reason[:117] + "..."
            effect = ("its spontaneous wakes still admit on a free route with a slot, but its "
                      "paid inference waits on a signal no producer refreshes" if admits
                      else "its spontaneous wakes wait with no producer to make it green")
            out.append(f"{who} "
                       f"{'names' if len(roles) == 1 else 'name'} budget_signal {signal!r}, which reads "
                       f"{reading.state} (last observed {_age_phrase(age)} ago: {reason}): {effect}")
    return out


def fleet_findings(now: float, *, plants: dict | None = None, unit_dir=None, runner=None,
                     homes: dict | None = None, mirror_signals=(), mirror_plants=()) -> list[str]:
    """Per-plant RED findings for the fleet signal: failed units, silent plant, stale pin, dead probe,
    dead self-revival timer, a role with no budget_signal (or one its site does not register),
    and (for plants in ``mirror_plants``) a missing or stale budget mirror.

    ``plants`` maps plant name to its site home (or a registry row carrying ``home``);
    when omitted it is read from the plant registry in ``unit_dir``. Every registered
    plant is judged, not only the fleet.json mirror list: a plant outside the mirror list
    can still burn a shared window and stall unnoticed. A plant whose wakes directory is
    unreadable contributes an UNKNOWN finding (never a silent zero), and a failed
    systemctl read contributes one UNKNOWN rather than a calm fleet. ``mirror_signals``
    and ``mirror_plants`` are the fleet.json lists; the production caller passes both so
    a listed sibling spending blind reddens the same signal the steward owns, while a
    plant the owner kept out of scope is judged on yields, not on mirrors it must not get.
    """
    if plants is None:
        plants = plant_lock.registry(Path(unit_dir or (Path.home() / ".config" / "systemd" / "user")))
    resolved: dict[str, str] = {}
    for name, row in (plants or {}).items():
        home = homes.get(name) if homes else None
        if not home and isinstance(row, dict):
            home = row.get("home")
        if not isinstance(home, str):
            home = row if isinstance(row, str) else None
        if home:
            resolved[name] = home
    findings: list[str] = []
    probes, probe_error = _probe_states(resolved, runner=runner)
    if probe_error:
        findings.append(f"fleet: UNKNOWN (root-fs probe state unreadable: {probe_error})")
    failed, failed_error = _failed_units_by_prefix(resolved, runner=runner)
    if failed_error:
        findings.append(f"fleet: UNKNOWN (failed units unreadable: {failed_error})")
    parked, parked_error = parked_paths(resolved, runner=runner)
    if parked_error:
        findings.append(f"fleet: UNKNOWN (wake path state unreadable: {parked_error})")
    revives, revive_error = _revive_states(resolved, runner=runner)
    if revive_error:
        findings.append(f"fleet: UNKNOWN (self-revival timer state unreadable: {revive_error})")
    for name in sorted(resolved):
        home = resolved[name]
        if not Path(home).is_dir():
            findings.append(f"{name}: UNKNOWN (site missing)")
            continue
        if not failed_error and failed.get(name):
            findings.append(_failed_text(name, failed[name]))
        if name in parked:
            # Disabled wake paths are a decision, not a stall: naming the plant parked keeps
            # its silence from reading like a dead one (nginx2root, since 2026-11-20).
            last, _ = _newest_yield(home, now, window_s=None)
            detail = f"; last yield {_age_phrase(now - last)} ago" if last else ""
            findings.append(f"{name}: parked ({len(parked[name])} wake path(s) disabled{detail})")
        else:
            newest, error = _newest_yield(home, now)
            if error:
                findings.append(f"{name}: UNKNOWN (wakes unreadable: {error})")
            elif newest is None:
                # Name the last yield ever, not only the empty window: "no yield in 24h" reads
                # the same for a plant idle an hour and one dead for weeks.
                last, last_error = _newest_yield(home, now, window_s=None)
                if last_error:
                    detail = f"last yield UNKNOWN ({last_error})"
                elif last is None:
                    detail = "no yield record ever"
                else:
                    detail = f"last yield {_age_phrase(now - last)} ago"
                findings.append(f"{name}: no yield in 24h; {detail}")
            else:
                # A yield in the window does not mean every wake ended: count the starts with
                # no yield of their own key (see _unanswered_starts).
                newest_start: dict = {}
                unanswered, unanswered_error = _unanswered_starts(home, now, newest=newest_start)
                if unanswered_error:
                    findings.append(f"{name}: UNKNOWN (wake starts unreadable: {unanswered_error})")
                elif unanswered:
                    findings.append(f"{name}: {_unanswered_text(unanswered, newest=newest_start, now=now)}")
        problem = _pin_problem(home, now, runner=runner, name=name, unit_dir=unit_dir)
        if problem:
            findings.append(f"{name}: {problem}")
        if not probe_error:
            probe = _probe_problem(home, name, now, probes.get(name) or {})
            if probe:
                findings.append(probe)
        if not revive_error:
            revive = _revive_problem(name, revives.get(name) or {}, parked=name in parked)
            if revive:
                findings.append(revive)
        try:
            registered = set(signal_store.registry(home))
        except (OSError, ValueError):
            registered = None
        for problem in _engine_budget_problems(
                home, registered, now=now,
                mirror_signals=mirror_signals if name in mirror_plants else ()):
            findings.append(f"{name}: {problem}")
        if name in mirror_plants:
            for mirror in mirror_signals:
                problem = _mirror_problem(Path(home), mirror, now)
                if problem:
                    findings.append(f"{name}: {problem}")
    if failed.get("unassigned"):
        findings.append(_failed_text("fleet", failed["unassigned"]) + " unassigned to any plant")
    return findings


def usage_text(wake: dict) -> str:
    """One line naming each plant's 1 h wake usage, largest burner first ("" when none).

    ``wake`` is :func:`wake_usage`'s result.  A plant that burned a shared window shows in
    the fleet-budget text itself, not only in engine/plant-usage.json.
    """
    rows = (wake or {}).get("by_plant") or {}
    if not rows:
        return ""
    ranked = sorted(rows.items(), key=lambda kv: -int(kv[1].get("tokens") or 0))
    parts = [f"{plant} {int(row.get('tokens') or 0)} tok/{int(row.get('wakes') or 0)} wakes"
             for plant, row in ranked]
    return "usage 1h: " + ", ".join(parts)


def fleet_verdict(findings: list[str], *, plants_seen: int = 1, usage: str = "") -> tuple[int, str]:
    """(exit code, text) for ``checks/fleet-budget.py``: 0 GREEN, 2 RED, 3 no plants.

    The boundary adapter maps 2 to RED and 3 to UNKNOWN (see the unit's
    ``--red-codes 2 --unknown-codes 3``), so a finding is RED and an empty plant set is
    UNKNOWN, never GREEN by absence of evidence.  ``usage`` (see :func:`usage_text`) is
    appended to a GREEN or RED text, never to the UNKNOWN one.
    """
    if plants_seen <= 0:
        return 3, "fleet UNKNOWN: no plant is bound in the registry"
    suffix = f"; {usage}" if usage else ""
    if not findings:
        return 0, "fleet green: every plant has failed units 0 and a yield in 24h" + suffix
    return 2, "; ".join(findings) + suffix
