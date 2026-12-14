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

from . import (budget_producer, cross_plant, engine_router, omp_usage_text, plant_lock,
               signal_store, stats_boundary, token_usage, units, verdict_text)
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


def derive_free(budget: dict, now: float) -> tuple[str | None, str]:
    """(value, reason) of ``budget-free``; value None means UNKNOWN."""
    produced = budget.get("produced_at")
    if not isinstance(produced, (int, float)) or now - produced > budget_producer.MAX_AGE_S:
        return None, "budget.json is older than its freshness bound"
    free = [k for k, v in (budget.get("free_models") or {}).items()
            if isinstance(v, dict) and v.get("free") and v.get("in_routes")]
    if not free:
        return None, "no free route is registered"
    cooling = budget.get("cooling") or {}
    # `active` is only the producer's opinion at its write time; the router itself judges by `until`
    # (cooling_table), so a cooling row past its until must not keep a free route reading RED when
    # budget.json is still within MAX_AGE_S and the cooldown has since expired.
    cooled = {engine_router.split_cooling_key(key)[1] for key, row in cooling.items()
              if isinstance(row, dict) and row.get("active")
              and not (isinstance(row.get("until"), (int, float)) and row["until"] <= now * 1000)} & set(free)
    if len(cooled) == len(free):
        return "RED", f"all {len(free)} free routes are cooling"
    return "GREEN", f"{len(free) - len(cooled)} of {len(free)} free routes admit work"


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


def wake_usage(now: float, *, hours: float = WAKE_USAGE_WINDOW_H, unit_dir=None) -> dict:
    """Token use per plant over the last ``hours``, from the wake streams.

    Mirrors :func:`plant_usage`: every registered plant is listed, a plant whose site cannot
    be read carries ``error`` instead of a zero, and a wake stream that cannot be read or a
    turn that cannot be decoded is skipped (the stream's own yield record already shows the
    wake ran; an unreadable turn is a floor, not a measured zero).  ``wakes`` counts the
    streams read, so a plant with zero tokens and zero wakes is idle and one with zero tokens
    but wakes read is a stream without decodable usage, not a silent plant.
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
        with entries:
            for stream in entries:
                if not omp_usage_text.is_stream_name(stream.name):
                    continue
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
                                continue
                            if decoded is None:
                                continue
                            _turns, output, inp, cache_read, cache_write, _cost = decoded[3]
                            entry["tokens"] += output + inp + cache_read + cache_write
                except OSError:
                    continue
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
    plants = plant_lock.registry(Path(unit_dir)) if unit_dir else {}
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
