#!/usr/bin/env python3
"""Detector: the write-once clause for bound evidence is not enforceable by mode.

The plant's clause makes a bound artifact write-once evidence. The outcome
records the file's digest, and the standing audit keeps the row forever. The
clause is enforced on *publication*: the writer refuses an ineligible path, a
symlink component, a lexical traversal and a path another outcome already
bound. Since commit ``d9f4ebe`` the writer also makes the file read-only at
the moment it binds it.

That last part is the only thing standing between a bound row and a later edit
that drops it permanently — and it does not hold.

A read-only **mode** protects an **inode**, and the inode's owner can always
undo it. Two mechanisms defeat the clause, and they leave different traces.

* **Replacement.** Writers that save by writing a temporary sibling and
  renaming it over the target (``os.replace`` in ``seed._write_handoff``,
  ``cli.cmd_handoff``, ``checks.publish_report``, ``feed.Feed``) replace the
  *path*, not the inode the mode was applied to. The new inode arrives with
  the writer's own mode, so a bound file that was ``0444`` at publication is
  ``0644`` again after the next save, and the row's recorded digest no longer
  matches the bytes on disk.
* **Owner rewrite.** The evidence's own author reopens the bound inode with
  ``chmod u+w PATH``, writes or appends, then restores the mode, so the file
  still *looks* write-once. Measured on this plant: the pub wake of
  2026-11-14 (05:18–05:58Z) appended to
  ``artifacts/pub-outcome-evidence-20261114-wake17.md`` — bound at 05:53:41Z,
  appended at 05:58:03Z — with exactly ``chmod u+w … && cat >> … ; chmod 400
  …`` recorded in that wake's own transcript, and left it ``0400`` with a
  digest that no longer matches.

No mode can stop the second, because the owner may chmod its own file; the
mode is advisory. The durable defence is to keep the bound bytes themselves
(a content-addressed copy taken at publication) and to detect drift by digest.
Since ``d5e9730f`` the writer does that: it keeps one copy per digest at
``SITE/bound-bytes/<sha256>`` before it publishes the record, so a row that no
longer matches its path is **drift over held bytes** whenever that copy is
readable. Rows published before the store existed have no copy, and their
absence must read as UNKNOWN, not as lost bytes.

The mode loss is therefore reported as a design fact, not a verdict: a mode
protects an inode and the plant's save path replaces the path. What decides
the verdict is whether the publication root keeps the bytes it binds, and
whether a row published after the store was live has its copy.

This is not hypothetical. Measured on this plant (2026-10-29):

* the clause landed in ``3c22087`` and the read-only step in ``d9f4ebe``;
* of the **5442** outcomes published since the clause, **200** no longer match
  the digest they recorded;
* **23** of those were read-only at publication and were changed afterwards —
  the clause was applied and then defeated (re-measured 2026-11-17, the first
  such defeat traced end to end was an owner rewrite, not a rename, so this
  population is not evidence of the replacement class alone);
* **177** were published writable, so no clause was ever applied to them.

Both populations are reported here, from the record store directly, because
the two sibling checks that used to answer them were retired on 2026-11-17:
``writable-bound-evidence.py`` (a bound row writable now) and
``coverage-gap-remedy.py`` (a lost row's published remedy) read the plant's
published coverage report ``SITE/checks/initiative.json``, whose producer was
deleted with the pane runtime (``943276d9``, 2026-11-04); they returned
UNKNOWN from the report's last publication (2026-11-03) until retirement.

**What this check does not duplicate.** The surviving neighbour keeps to its
own question:

* ``check-cli-entry-root.py`` asks whether the *CLI* root carries the clause,
  by reading one root's bytes;
* this check asks whether the clause is **effective** — whether a bound file
  the clause made read-only survives the plant's own save path — and it
  measures that on every root that can carry a publication, by running the
  plant's own writers rather than by asserting what they ought to do.

**Two questions, kept apart because they have different owners.**

1. **Is the clause present on every root that can publish?** A root whose
   bytes predate ``d9f4ebe`` leaves every file it binds writable, so the
   clause is *absent* on that path rather than defeated. A pin advance fixes
   that; a mode does not.
2. **Where the clause is present, is it *effective*?** A root that applies the
   clause still loses the row when a later writer replaces the file. No pin
   advance fixes that, because the cause is the plant's own save path.

The first is answered by reading each root's bytes as **text** — the check
never imports or runs the plant package to decide it, so it cannot die because
an internal helper changed its signature. The second is answered by publishing
in a **disposable** home and then replacing the bound file the way the plant's
own writers do. A check that cannot decide says so.

Exit status:
  0  the clause is present on every root that can publish, the publication
     roots keep the bytes they bind, and no row published after the store was
     live lacks its copy
  2  the clause is absent from a root that can publish, the bytes a root binds
     are not kept anywhere, or a row published after the store was live has no
     held copy: the write-once property is not a property of the bytes
  3  the question cannot be decided: no root can be read, the probe cannot
     publish, or the plant's own save path cannot be found
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

#: The plant's package directory, relative to an import root.
PACKAGE = "mishe_tauftauf"

#: The module that publishes an outcome and applies the read-only step.
CLAUSE_MODULE = "wall.py"

#: The function that publishes the outcome. The clause is present when this
#: function exists and the module changes the evidence file's mode: a function
#: that only *read* the mode would not enforce anything.
CLAUSE_FUNCTION = "_publish_outcome"

#: The call that applies the mode change, matched by attribute name so a
#: renamed import of ``os`` still matches.
CLAUSE_CALL = "chmod"

#: The commit that introduced the write-once clause for bound evidence.
CLAUSE_COMMIT = "3c22087"

#: ``3c22087``'s own commit time (2026-10-06T16:22:11Z). History was rewritten,
#: so the object is reachable from no ref (``git branch -a --contains 3c22087``
#: is empty) and a fresh clone — CI, a new plant — cannot date it. The recorded
#: date keeps the standing-loss window stable; when the object is present,
#: ``commit_time`` is preferred and a test asserts the two agree.
CLAUSE_DATE = 1791303731.0

#: The commit that made the publishing writer set the bound file read-only.
READ_ONLY_COMMIT = "d9f4ebe"

#: The commit that made the publishing writer keep a content-addressed copy of
#: the bytes it binds. A row older than its first delivered release has no copy
#: and its absence is UNKNOWN rather than lost bytes.
COPY_COMMIT = "d5e9730f"

#: Delivered promotion records, relative to the home. The store went live when
#: the first release containing COPY_COMMIT was delivered, which is later than
#: the commit itself: rows published between the commit landing and that pin
#: move were written by the old running bytes and must not read as lost.
RELEASES_DIR = "work/releases"

#: The writer call that keeps the bound bytes. The clause is durable on a root
#: only when its bytes name this call.
STORE_CALL = "_preserve_bound_bytes"

#: Where a publication keeps one copy per digest, relative to the home.
STORE_DIR = "bound-bytes"

#: The site's record of the pin every service is started from.
PIN_RECORD = "health/runtime-release.json"

#: The site's record of the roots it keeps off the pin on purpose.
DECLARED_RECORD = "health/declared-roots.json"

#: The site's CLI entry points. The first that names an import root wins.
ENTRY_POINTS = ("bin/mishe-tauftauf", "bin/mishe")

#: The name of the environment variable that carries a process's import root.
PYTHONPATH_ENV = "PYTHONPATH"

#: The directory the published record store lives in, relative to the home.
RECORDS_DIR = "records"

#: Where the scan keeps what it already learned about each record: outside the
#: site, under the user's cache directory, one file per site home. The check
#: writes nothing into the site. Records are written once, so a record whose
#: size and mtime are unchanged is not read again; only new records cost a read.
RECORD_CACHE_VERSION = 1


def _record_cache_path(home: Path) -> Path:
    base = Path(os.environ.get("XDG_CACHE_HOME") or (Path.home() / ".cache"))
    key = hashlib.sha256(str(home).encode("utf-8")).hexdigest()[:16]
    return base / "mishe-bound-evidence" / ("records-%s.json" % key)


class Undecidable(Exception):
    """The check lacks the evidence to decide, and says so."""


def _read_text(path: Path) -> str:
    """The file's text, or the reason it cannot be read."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise Undecidable("%s cannot be read: %s" % (path, exc)) from exc


def _read_json(path: Path) -> dict:
    """A JSON object at path, or the reason it cannot be read."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Undecidable("%s cannot be read: %s" % (path, exc)) from exc
    if not isinstance(payload, dict):
        raise Undecidable("%s does not hold a JSON object" % path)
    return payload


def _function_body(text: str, name: str) -> str | None:
    """The text from ``def name(`` to the next top-level definition.

    The body is delimited by a definition at column zero, so a nested helper
    stays inside the body it was written in and a module-level neighbour does
    not.
    """
    marker = "def %s(" % name
    start = text.find(marker)
    if start < 0:
        return None
    rest = text[start + len(marker):]
    end = rest.find("\ndef ")
    return rest if end < 0 else rest[:end]


def carries_clause(root: Path) -> bool:
    """Whether the plant package at ``root`` applies the write-once clause.

    The clause is decided by reading the module as text. The check never
    imports the package: a measurement that imports the plant dies silently
    when an internal helper changes its signature, which is how a measurement
    script of discover's died on 2026-10-21.

    The mode call must sit inside the publishing function's own body. A
    ``chmod`` anywhere else in the module is not the clause: the store added
    in ``d5e9730f`` chmods the copy it writes, and a module-wide match would
    read that as the clause even after the publication stopped applying it.
    """
    module = root / PACKAGE / CLAUSE_MODULE
    if not module.is_file():
        return False
    body = _function_body(_read_text(module), CLAUSE_FUNCTION)
    if body is None:
        return False
    return CLAUSE_CALL in body


def carries_store(root: Path) -> bool:
    """Whether the plant package at ``root`` keeps the bytes it binds.

    Read as text like ``carries_clause``, and with the same rule: the call must
    sit in the publishing function's own body. A helper that exists but is not
    called keeps nothing, and a module-wide match would call that a store.
    """
    module = root / PACKAGE / CLAUSE_MODULE
    if not module.is_file():
        return False
    body = _function_body(_read_text(module), CLAUSE_FUNCTION)
    if body is None:
        return False
    return STORE_CALL in body


def held_bytes(home: Path, digest: str) -> bool:
    """Whether the store still holds readable bytes hashing to ``digest``.

    The copy's own digest is compared, so a truncated or rewritten copy is not
    counted as held: the point is the bytes, not the filename.
    """
    copy = home / STORE_DIR / digest
    try:
        return hashlib.sha256(copy.read_bytes()).hexdigest() == digest
    except OSError:
        return False


def _is_root(path: Path) -> bool:
    """Whether ``path`` is an import root of the plant package."""
    return (path / PACKAGE / "__init__.py").is_file()


def pinned_root(home: Path) -> Path | None:
    """The import root the plant's pin names, or None when it names none."""
    record = home / PIN_RECORD
    if not record.is_file():
        return None
    payload = _read_json(record)
    source = payload.get("source")
    if not isinstance(source, str) or not source:
        return None
    root = Path(source)
    return root if _is_root(root) else None


def declared_roots(home: Path) -> dict[Path, str]:
    """The off-pin roots the site declares, mapped to the unit that owns them."""
    record = home / DECLARED_RECORD
    if not record.is_file():
        return {}
    payload = _read_json(record)
    units = payload.get("units")
    if not isinstance(units, dict):
        return {}
    roots: dict[Path, str] = {}
    for unit, entry in units.items():
        if not isinstance(entry, dict):
            continue
        value = entry.get("root")
        if isinstance(value, str) and value:
            root = Path(value)
            if _is_root(root):
                roots[root] = str(unit)
    return roots


def entry_point_root(home: Path) -> tuple[Path, Path] | None:
    """The import root the site's CLI entry point exports, and the script."""
    for name in ENTRY_POINTS:
        script = home / name
        if not script.is_file():
            continue
        for line in _read_text(script).splitlines():
            line = line.strip()
            if not line.startswith("export %s=" % PYTHONPATH_ENV):
                continue
            value = line.split("=", 1)[1].strip().strip("\"'")
            for part in value.split(":"):
                if part and _is_root(Path(part)):
                    return Path(part), script
    return None


def live_roots() -> dict[Path, int]:
    """The import roots of the plant's own running processes, with counts.

    A root the site holds but nothing runs is a copy; a root something runs is
    a live path a publication can travel. Only processes whose command line
    names the plant package are read, and only their ``PYTHONPATH`` is taken.
    """
    live: dict[Path, int] = {}
    proc = Path("/proc")
    if not proc.is_dir():
        return live
    for entry in proc.iterdir():
        if not entry.name.isdigit():
            continue
        try:
            cmdline = (entry / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace")
            environ = (entry / "environ").read_bytes().split(b"\0")
        except OSError:
            continue
        if PACKAGE not in cmdline:
            continue
        for item in environ:
            if not item.startswith((PYTHONPATH_ENV + "=").encode()):
                continue
            value = item.split(b"=", 1)[1].decode("utf-8", "replace")
            for part in value.split(":"):
                if not part:
                    continue
                root = Path(part)
                if _is_root(root):
                    live[root] = live.get(root, 0) + 1
    return live


def candidate_roots(home: Path) -> dict[Path, str]:
    """Every root on this site that can carry a publication, with its reason.

    The set is the roots the plant itself names — the pin, the CLI entry point,
    the declared off-pin roots and the roots its own processes run. Snapshot
    copies under ``artifacts/`` are not in it: a copy that nothing runs and
    that no record names cannot publish, so calling it a root would report
    the plant's history as its present.
    """
    roots: dict[Path, str] = {}
    pin = pinned_root(home)
    if pin is not None:
        roots[pin] = "the pin"
    entry = entry_point_root(home)
    if entry is not None:
        roots.setdefault(entry[0], "the CLI entry point")
    for root, unit in declared_roots(home).items():
        roots.setdefault(root, "declared by %s" % unit)
    live = live_roots()
    for root in live:
        roots.setdefault(root, "a running process")
    return roots


def _disposable_home() -> Path:
    """A throwaway site home the probe may write into.

    The probe must never publish into the plant's own home: the plant's
    binding rules treat a second conversation tape as a defect, and a probe
    publication would bind evidence the plant did not intend to bind. The
    probe home lives in the system temporary directory, outside the plant.
    """
    home = Path(tempfile.mkdtemp(prefix="clause-probe-"))
    for name in ("artifacts", "minds", "top-pains", "charters", "walls", "records", "logs"):
        (home / name).mkdir(parents=True, exist_ok=True)
    (home / "chat.log").write_text("", encoding="utf-8")
    (home / "coordination-mode.json").write_text(json.dumps({"mode": "wall"}), encoding="utf-8")
    launcher = home / "minds" / "inference-research"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    os.chmod(launcher, 0o755)
    (home / "charters" / "inference-research.md").write_text("# probe\n", encoding="utf-8")
    return home


def _publish(home: Path, root: Path, evidence: Path, prose: Path,
             site: Path | None = None) -> subprocess.CompletedProcess:
    """Publish one outcome through ``root`` into the disposable home.

    The publication is isolated from the plant's own home, so the plant's save
    path cannot bind evidence the plant did not intend. The pinned bytes resolve
    the chat tape and the record verifier from the site home or an explicit
    ``MISHE_TAPE_BIN``/``MISHE_RECORDS_BIN``; with the site home removed those
    binaries must be named, or the probe would report the live roots' clause
    unmeasured only because it could not publish through them.
    """
    env = dict(os.environ)
    env[PYTHONPATH_ENV] = str(root)
    env.pop("MISHE_SEED_HOME", None)
    if site is not None:
        for variable, name in (("MISHE_TAPE_BIN", "mishe-tape"),
                               ("MISHE_RECORDS_BIN", "mishe-records")):
            binary = site / "bin" / name
            if binary.is_file() and os.access(binary, os.X_OK):
                env[variable] = str(binary)
    return subprocess.run(
        [sys.executable, "-m", PACKAGE, "--home", str(home), "wall", "outcome",
         "--owner", "inference-research", "--kind", "accepted",
         "--file", str(prose), "--evidence", str(evidence)],
        capture_output=True, text=True, env=env, cwd=str(home), timeout=120)


def _loaded_module(root: Path) -> str:
    """The module path the plant package loads from ``root``, or an error."""
    env = dict(os.environ)
    env[PYTHONPATH_ENV] = str(root)
    env.pop("MISHE_SEED_HOME", None)
    result = subprocess.run(
        [sys.executable, "-c", "import %s; print(%s.__file__)" % (PACKAGE, PACKAGE)],
        capture_output=True, text=True, env=env, cwd=str(root), timeout=120)
    if result.returncode != 0:
        return "unresolved: " + (result.stderr or "").strip()[-200:]
    return result.stdout.strip()


def _replace(path: Path) -> None:
    """Replace the file at ``path`` the way the plant's own writers do.

    Every writer in this plant that saves a file writes a temporary sibling and
    renames it over the target, so the mode the target had does not carry
    over. Doing exactly that is what makes the probe a measurement rather
    than an assertion.
    """
    temporary = path.parent / ("." + path.name + ".probe")
    temporary.write_bytes(b"# replaced by the probe\n")
    os.replace(temporary, path)


def probe_root(root: Path, site: Path | None = None) -> dict:
    """Whether a file the clause made read-only can be replaced anyway.

    The probe publishes a bound artifact through ``root``, checks the mode the
    clause left it in, then replaces it the way the plant's writers do and
    checks whether the mode and the bytes survived.
    """
    probe_home = _disposable_home()
    try:
        evidence = probe_home / "artifacts" / "clause-probe.md"
        evidence.write_text("# bound artifact\n\nthe bytes the outcome binds\n", encoding="utf-8")
        prose = probe_home / "prose.md"
        prose.write_text("probe publication for the write-once clause\n", encoding="utf-8")
        before = stat.S_IMODE(evidence.stat().st_mode)
        digest_before = hashlib.sha256(evidence.read_bytes()).hexdigest()
        result = _publish(probe_home, root, evidence, prose, site)
        if result.returncode != 0:
            return {"decided": False,
                    "reason": (result.stderr or result.stdout or "").strip()[-300:]}
        after_publish = stat.S_IMODE(evidence.stat().st_mode)
        _replace(evidence)
        after_replace = stat.S_IMODE(evidence.stat().st_mode)
        digest_after = hashlib.sha256(evidence.read_bytes()).hexdigest()
        return {
            "decided": True,
            "mode_before": before,
            "mode_after_publish": after_publish,
            "mode_after_replace": after_replace,
            "clause_applied": not (after_publish & 0o222),
            "read_only_survived": not (after_replace & 0o222),
            "bytes_survived": digest_before == digest_after,
            "bytes_kept": held_bytes(probe_home, digest_before),
        }
    finally:
        shutil.rmtree(probe_home, ignore_errors=True)


def commit_time(repo: Path, commit: str) -> float | None:
    """When ``commit`` landed, as a POSIX timestamp, or None if it is absent.

    The date is taken from the commit that introduced the behaviour rather than
    from a literal in this file, so the measurement does not drift as the tree
    moves. Callers fall back to a recorded date only when the object is
    unreachable (``3c22087`` after the history rewrite), never to move the window.
    """
    result = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%ct", commit],
        capture_output=True, text=True, timeout=60)
    if result.returncode != 0:
        return None
    try:
        return float(result.stdout.strip())
    except ValueError:
        return None


def store_live_time(home: Path, repo: Path, copy_commit: str) -> float | None:
    """When the bound-bytes store first ran, or None when no record can date it.

    The store landed in ``COPY_COMMIT``, but the writer only kept copies once a
    release containing that commit was delivered and became the pin. Rows
    published between the commit landing and the pin move were written by the
    old running bytes; dating the store from the commit makes them a permanent
    false loss. Read the earliest delivered promotion record whose sha contains
    ``copy_commit`` and use its ``delivered_at``; without a readable record the
    question stays UNKNOWN instead of falling back to the commit time.
    """
    directory = home / RELEASES_DIR
    commit_ts = commit_time(repo, copy_commit)
    if commit_ts is None:
        return None
    try:
        records = list(directory.glob("*.json"))
    except OSError:
        return None
    candidates: list[tuple[float, Path]] = []
    for record in records:
        try:
            stamp = float(record.stem.rsplit("-", 1)[1]) / 1e9
        except (IndexError, ValueError):
            try:
                stamp = record.stat().st_mtime
            except OSError:
                continue
        # A record created before the commit cannot be the release that
        # delivered it; the small margin absorbs clock skew between hosts.
        if stamp + 300 < commit_ts:
            continue
        candidates.append((stamp, record))
    candidates.sort()
    for _, record in candidates:
        try:
            payload = json.loads(record.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict):
            continue
        sha = payload.get("sha")
        delivered = payload.get("delivered_at")
        if not isinstance(sha, str) or not isinstance(delivered, (int, float)):
            continue
        result = subprocess.run(
            ["git", "-C", str(repo), "merge-base", "--is-ancestor", copy_commit, sha],
            capture_output=True, timeout=60)
        if result.returncode == 0:
            return float(delivered)
    return None


def _record_row(record: Path) -> dict | None:
    """The bound row a record carries, or None when it carries none."""
    try:
        payload = json.loads(record.read_text(encoding="utf-8"))
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get("kind") != "wall-outcome":
        return None
    body = payload.get("payload")
    if not isinstance(body, dict):
        return None
    evidence = body.get("evidence")
    if not isinstance(evidence, dict):
        return None
    path = evidence.get("path")
    digest = evidence.get("sha256")
    if not isinstance(path, str) or not isinstance(digest, str):
        return None
    return {"path": path, "sha256": digest}


def _wall_outcome_rows(home: Path, directory: Path) -> list[tuple[float, str, str]]:
    """(published mtime, evidence path, digest) for each bound row on the store.

    Every record is looked at once. The answer for each record name is kept in
    the home's cache keyed by its size and mtime, so a later run reads only the
    records written since. A cache that cannot be read or written only costs
    time: the scan falls back to reading the store, and never changes a row.
    """
    cache_path = _record_cache_path(home)
    try:
        cached = json.loads(cache_path.read_text(encoding="utf-8"))
        entries = cached.get("entries") if isinstance(cached, dict) else None
        if cached.get("version") != RECORD_CACHE_VERSION or not isinstance(entries, dict):
            entries = {}
    except (OSError, ValueError, AttributeError):
        entries = {}
    fresh: dict[str, dict] = {}
    rows: list[tuple[float, str, str]] = []
    for name in sorted(os.listdir(directory)):
        if not name.endswith(".json"):
            continue
        record = directory / name
        try:
            st = record.stat()
        except OSError:
            continue
        signature = [st.st_size, st.st_mtime_ns]
        entry = entries.get(name)
        if not isinstance(entry, dict) or entry.get("sig") != signature:
            try:
                entry = {"sig": signature, "row": _record_row(record)}
            except OSError:
                # An unreadable record is skipped and not remembered, as the
                # uncached scan skipped it: a transient read must not stick.
                continue
        fresh[name] = entry
        row = entry.get("row")
        if isinstance(row, dict):
            rows.append((st.st_mtime, row["path"], row["sha256"]))
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        handle, tmp = tempfile.mkstemp(dir=cache_path.parent, prefix=".bound-records-")
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump({"version": RECORD_CACHE_VERSION, "entries": fresh}, out)
        os.replace(tmp, cache_path)
    except OSError:
        pass
    return rows


def standing_loss(home: Path, since: float | None,
                  copy_since: float | None = None) -> dict:
    """The bound rows whose bytes no longer match the digest they recorded.

    The rows are read from the published record store, which is the plant's
    own record of every binding it has made. The two populations are reported
    apart, because they have different causes: a row that was published
    writable never had the clause applied to it, while a row that is read-only
    now was rewritten either in place by its owner (who may chmod its own
    file, e.g. ``chmod u+w``, append, ``chmod 400``) or by a mode-preserving
    writer. A read-only mode is therefore not evidence that the bytes are the
    bound ones; only the digest is.

    Each lost row is then asked the question the clause now rests on: does the
    content-addressed store still hold bytes hashing to the digest the row
    recorded? A held row is **drift over held bytes** — the bound evidence is
    recoverable and the drift is provable. An unheld row is only a gap when it
    was published after the store was live: a row older than ``copy_since``
    (the delivery time of the first release containing COPY_COMMIT) was
    published before the store existed, so its absence is UNKNOWN rather than
    lost.
    """
    directory = home / RECORDS_DIR
    if not directory.is_dir():
        return {"decided": False, "reason": "the record store is not readable"}
    total = 0
    lost_writable = 0
    lost_readonly = 0
    missing = 0
    held = 0
    unheld_pre_store = 0
    unheld_after_store = 0
    for published, path, digest in _wall_outcome_rows(home, directory):
        if since is not None and published < since:
            continue
        target = Path(path)
        if not target.is_absolute():
            target = home / target
        try:
            data = target.read_bytes()
            mode = stat.S_IMODE(target.stat().st_mode)
        except OSError:
            missing += 1
            data = None
            mode = 0
        else:
            total += 1
            if hashlib.sha256(data).hexdigest() == digest:
                continue
            if mode & 0o222:
                lost_writable += 1
            else:
                lost_readonly += 1
        if held_bytes(home, digest):
            held += 1
        elif copy_since is not None and published >= copy_since:
            unheld_after_store += 1
        else:
            unheld_pre_store += 1
    return {"decided": True, "total": total, "lost_writable": lost_writable,
            "lost_readonly": lost_readonly, "missing": missing, "held": held,
            "unheld_pre_store": unheld_pre_store,
            "unheld_after_store": unheld_after_store}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--home", type=Path, required=True, help="site home of the plant")
    parser.add_argument("--repo", type=Path, default=None,
                        help="reviewed repository (default: the checkout holding the home)")
    args = parser.parse_args(argv)
    home = args.home.resolve()
    repo = (args.repo or home.parent).resolve()

    try:
        roots = candidate_roots(home)
        if not roots:
            raise Undecidable("no root that can carry a publication was found under %s" % home)
        live = live_roots()
        states = {root: carries_clause(root) for root in roots}
        stores = {root: carries_store(root) for root in roots}
    except Undecidable as exc:
        print("UNKNOWN — " + str(exc))
        return 3

    print("site home : %s" % home)
    print("roots     : %d root(s) that can carry a publication" % len(roots))
    print("")
    absent = []
    for root in sorted(roots, key=lambda p: str(p)):
        state = "carries the clause" if states[root] else "DOES NOT CARRY the clause"
        store = "keeps the bound bytes" if stores[root] else "keeps no copy"
        print("  %-27s %-21s live=%-3d %-28s %s"
              % (state, store, live.get(root, 0), roots[root], root))
        if not states[root]:
            absent.append(root)

    print("")
    print("clause time: commit %s (%s)" % (CLAUSE_COMMIT, _clause_stamp(repo)))
    print("read-only : commit %s" % READ_ONLY_COMMIT)
    print("")

    failed = False
    if absent:
        failed = True
        print("VERDICT: %d root(s) that can carry a publication do not carry the write-once "
              "clause — every outcome published through %s leaves its bound evidence writable"
              % (len(absent), "them" if len(absent) > 1 else "it"))
        for root in sorted(absent, key=lambda p: str(p)):
            print("          %s (%s)" % (root, roots[root]))
    else:
        print("verdict   : every root that can carry a publication carries the clause")

    print("")
    print("probe     : does a bound file the clause made read-only survive a replacement?")
    probed = 0
    pin = pinned_root(home)
    entry = entry_point_root(home)
    primary = {root for root in (pin, entry[0] if entry is not None else None)
               if root is not None}
    for root in sorted(roots, key=lambda p: (p not in primary, -live.get(p, 0), str(p))):
        if not states[root]:
            continue
        try:
            result = probe_root(root, home)
        except (OSError, subprocess.SubprocessError) as exc:
            print("          %s — the probe could not run: %s" % (root, type(exc).__name__))
            continue
        if not result.get("decided"):
            print("          %s — the probe could not publish: %s" % (root, result.get("reason")))
            continue
        probed += 1
        print("          %s" % root)
        print("            module loaded  : %s" % _loaded_module(root))
        print("            after publish  : %s" % oct(result["mode_after_publish"]))
        print("            after replace  : %s" % oct(result["mode_after_replace"]))
        print("            bytes survived : %s" % ("yes" if result["bytes_survived"] else "no"))
        print("            bytes kept     : %s" % ("yes" if result["bytes_kept"] else "no"))
        if not result["read_only_survived"]:
            print("            the mode does not survive — a mode protects an inode and the "
                  "plant's own writers replace the path; the clause is durable only through "
                  "the bytes kept above")
        if not result["bytes_kept"]:
            if stores[root]:
                failed = True
                print("            this root names the store but its publication kept no copy: "
                      "the writer is not keeping the bytes it binds")
            elif root in primary:
                failed = True
                print("            this publication root keeps no copy of the bytes it binds: "
                      "it predates the store commit %s, and a pin that contains it starts the "
                      "store" % COPY_COMMIT)
            else:
                print("            an off-pin copy older than %s keeps no bytes; nothing "
                      "publishes here for the pin" % COPY_COMMIT)
        if probed >= 3:
            break

    if probed == 0:
        print("UNKNOWN — no root that carries the clause could be probed")
        return 3

    print("")
    since = commit_time(repo, CLAUSE_COMMIT) or CLAUSE_DATE
    copy_since = store_live_time(home, repo, COPY_COMMIT)
    loss = standing_loss(home, since, copy_since)
    if not loss.get("decided"):
        print("standing loss: UNKNOWN — %s" % loss.get("reason"))
    else:
        lost = loss["lost_writable"] + loss["lost_readonly"] + loss["missing"]
        print("standing loss since the clause (%d bound row(s) read):" % loss["total"])
        print("  lost, file writable now (no clause was applied) : %d" % loss["lost_writable"])
        print("  lost, file read-only now (the clause was defeated): %d" % loss["lost_readonly"])
        print("  bound file missing                              : %d" % loss["missing"])
        print("  of those %d lost row(s):" % lost)
        print("    drift over held bytes (the store has them)    : %d" % loss["held"])
        if copy_since is None:
            print("    no copy held (no delivered release containing %s was found) : UNKNOWN"
                  % COPY_COMMIT)
        else:
            print("    no copy, published before the store           : %d (UNKNOWN, not lost)"
                  % loss["unheld_pre_store"])
            print("    no copy, published after the store went live  : %d"
                  % loss["unheld_after_store"])
            if loss["unheld_after_store"]:
                failed = True
                print("            a row published after %s went live (%s) has no held "
                      "copy: the writer was live and did not keep the bytes it bound"
                      % (COPY_COMMIT,
                         datetime.datetime.fromtimestamp(
                             copy_since, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")))

    if failed:
        return 2
    print("")
    print("VERDICT: the write-once clause is present on every publishing root and the "
          "bytes it binds are kept on this site")
    return 0


def _clause_stamp(repo: Path) -> str:
    """The clause commit's date, as text, or the recorded date when unreadable."""
    result = subprocess.run(
        ["git", "-C", str(repo), "log", "-1", "--format=%cI", CLAUSE_COMMIT],
        capture_output=True, text=True, timeout=60)
    if result.returncode == 0 and result.stdout.strip():
        return result.stdout.strip()
    return "recorded %s; the commit object is not in this clone" % datetime.datetime.fromtimestamp(
        CLAUSE_DATE, datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


if __name__ == "__main__":
    sys.exit(main())
