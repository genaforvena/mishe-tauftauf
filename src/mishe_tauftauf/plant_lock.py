"""One prefix, one site: the lock that keeps a sync from crossing plants.

Several plants share one user unit directory, each under its own prefix. Twice a sync
aimed at the wrong site (or with the default prefix against another plant's site) wrote one
plant's units or signals into another's: 2026-11-20 (the second plant rewrote 179 of the
main plant's units) and 2026-12-09 (the main binary, ``--home`` the bssh site, default
prefix: ~120 main signals registered into the bssh site). ``doctor`` saw both afterwards.
This refuses them before anything is written.

The binding is two-way and explicit:

* the site records its prefix (``plant.json`` in the site home);
* the live unit directory records which site owns each prefix (``mishe-plants.json``).

``sync`` takes an exclusive lock on the unit directory and ``doctor`` a shared one: two
syncs cannot interleave, and read-only doctors do not queue behind each other (or behind a
sync) for the length of a whole run. A prefix with no record is adopted from evidence (its
generated units already name this site) or claimed explicitly with ``--claim-prefix``; a
record that names another site is never overridden silently (``--rebind-prefix`` says so
out loud). Scratch unit directories are only checked against the site's own record.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import re
import time
from pathlib import Path
from typing import Any

from .state_files import write_json

REGISTRY = "mishe-plants.json"
LOCK = "mishe-plants.lock"
SITE_FILE = "plant.json"
_SEED = re.compile(r"^Environment=MISHE_SEED_HOME=(.+)$", re.MULTILINE)


class PlantLockError(ValueError):
    """The requested sync or doctor would cross plants."""


def _read(path: Path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def site_prefix(home: Path) -> str | None:
    data = _read(home / SITE_FILE)
    value = data.get("prefix") if data else None
    return value if isinstance(value, str) and value else None

def prefix_for(home: Path, unit_dir: Path | None = None) -> str | None:
    """The prefix bound to ``home``: its own ``plant.json``, else the live registry's reverse lookup.

    Tgft's site has the registry entry (``tgft`` -> finest-tunes) but no ``plant.json`` (its
    release predates the binding writer), so a promotion there must resolve the prefix from
    the registry, never default to ``mishe`` and rewrite the main plant's units.
    """
    recorded = site_prefix(Path(home))
    if recorded:
        return recorded
    if unit_dir is None:
        return None
    resolved = str(Path(home).resolve())
    for prefix, entry in registry(Path(unit_dir)).items():
        if isinstance(entry, dict) and entry.get("home") and str(Path(entry["home"]).resolve()) == resolved:
            return prefix
    return None


def registry(unit_dir: Path) -> dict:
    data = _read(unit_dir / REGISTRY) or {}
    plants = data.get("plants")
    return plants if isinstance(plants, dict) else {}


def evidence(unit_dir: Path, prefix: str) -> set[str]:
    """Sites that the generated ``<prefix>-*.service`` units in unit_dir already name."""
    sites = set()
    for path in sorted(unit_dir.glob(f"{prefix}-*.service")):
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeError):
            continue
        found = _SEED.search(text)
        if found:
            sites.add(found.group(1).strip())
    return sites


@contextlib.contextmanager
def guard(home: Path, prefix: str, unit_dir: Path, *, live: bool, bind: bool,
          claim: bool = False, rebind: bool = False, now: float | None = None):
    """Check that (home, prefix, unit_dir) belong together, then hold the lock while the caller works.

    ``live`` is True when unit_dir is the directory systemd loads. ``bind`` records the pairing on
    success (sync) as opposed to only checking it (doctor).
    """
    home = Path(home).resolve()
    recorded = site_prefix(home)
    if recorded is not None and recorded != prefix and not rebind:
        raise PlantLockError(
            f"site {home} belongs to prefix {recorded!r}, not {prefix!r}: "
            f"run it with --prefix {recorded} (or --rebind-prefix to move the site on purpose)")
    if not live:
        yield
        return
    unit_dir = Path(unit_dir)
    unit_dir.mkdir(parents=True, exist_ok=True)
    # Read-only callers (doctor) never write the registry, so they take a shared lock: the
    # check below is a read, and an exclusive lock made every doctor wait behind every sync
    # and behind every other doctor holding the lock for its whole (minutes-long, under
    # memory throttle) run (2026-12-14 03:39Z: doctor killed at its 300 s start limit while
    # another plant's doctor held the exclusive lock). Syncs still exclude each other and
    # every reader.
    with open(unit_dir / LOCK, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX if bind else fcntl.LOCK_SH)
        try:
            plants = registry(unit_dir)
            owner = plants.get(prefix, {}).get("home") if isinstance(plants.get(prefix), dict) else None
            if owner is not None and Path(owner) != home and not rebind:
                raise PlantLockError(
                    f"prefix {prefix!r} belongs to the site {owner}, not {home}: "
                    f"another plant's sync must not touch it (use that plant's own sync; "
                    f"--rebind-prefix only when the site really moved)")
            for other, entry in plants.items():
                if other != prefix and isinstance(entry, dict) and Path(entry.get("home", "")) == home and not rebind:
                    raise PlantLockError(
                        f"site {home} is already bound to prefix {other!r}, not {prefix!r}: "
                        f"use --prefix {other}")
            if owner is None and not claim:
                seen = evidence(unit_dir, prefix)
                if seen and seen != {str(home)}:
                    raise PlantLockError(
                        f"prefix {prefix!r} has units for {sorted(seen)}, not for {home}: "
                        f"refusing to write over another plant")
                if not seen and bind:
                    raise PlantLockError(
                        f"prefix {prefix!r} is not bound to any site and has no units here: "
                        f"a new plant must say so with --claim-prefix")
            yield
            if bind:
                plants = registry(unit_dir)
                plants[prefix] = {"home": str(home), "bound_at": time.time() if now is None else now}
                write_json(unit_dir / REGISTRY, {"plants": plants})
                write_json(home / SITE_FILE, {"prefix": prefix})
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


class Hold:
    """A reacquirable plant lock handle.

    ``doctor`` holds the shared lock for its unit comparison but must drop it
    while waiting for a promotion's unit sync. Activation holds the exclusive
    dispatch lock and then asks this lock exclusively for its sync, so a doctor
    waiting under the shared lock blocks the sync it is waiting for (2026-12-27
    08:06Z: the 60 s settle deadline expired against a ~120 s activation and
    doctor reported relay-unit drift 7 s before sync wrote them).
    """

    def __init__(self, home: Path, prefix: str, unit_dir: Path, *, live: bool, bind: bool,
                 claim: bool = False, rebind: bool = False):
        self._home = home
        self._prefix = prefix
        self._unit_dir = unit_dir
        self._live = live
        self._bind = bind
        self._claim = claim
        self._rebind = rebind
        self._cm: Any = None

    def acquire(self) -> None:
        if self._cm is None:
            cm = guard(self._home, self._prefix, self._unit_dir, live=self._live, bind=self._bind,
                       claim=self._claim, rebind=self._rebind)
            cm.__enter__()
            self._cm = cm

    def release(self) -> None:
        cm, self._cm = self._cm, None
        if cm is not None:
            cm.__exit__(None, None, None)

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc):
        self.release()
        return False

    @contextlib.contextmanager
    def paused(self):
        """Drop the lock for a wait, then reacquire it (blocking behind a sync) before returning."""
        self.release()
        try:
            yield
        finally:
            self.acquire()


def problems(unit_dir: Path) -> list[str]:
    """Bound plants whose units no longer name their site: the damage a crossed sync leaves."""
    out = []
    for prefix, entry in sorted(registry(unit_dir).items()):
        home = entry.get("home") if isinstance(entry, dict) else None
        if not home:
            out.append(f"plant {prefix}: binding has no site")
            continue
        seen = evidence(Path(unit_dir), prefix)
        if seen and seen != {home}:
            out.append(f"plant {prefix}: units name {sorted(seen)}, the binding says {home}")
    return out


def adopt(unit_dir: Path, now: float | None = None) -> list[str]:
    """Bind every prefix whose generated units agree on one site and that has no record yet."""
    unit_dir = Path(unit_dir)
    adopted = []
    with open(unit_dir / LOCK, "a+", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            plants = registry(unit_dir)
            for arm in sorted(unit_dir.glob("*-arm.service")):
                prefix = arm.name[: -len("-arm.service")]
                if prefix in plants:
                    continue
                seen = evidence(unit_dir, prefix)
                if len(seen) != 1:
                    continue
                site = next(iter(seen))
                if not Path(site).is_dir():
                    continue
                plants[prefix] = {"home": site, "bound_at": time.time() if now is None else now}
                adopted.append(f"{prefix} -> {site}")
            write_json(unit_dir / REGISTRY, {"plants": plants})
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
    return adopted
