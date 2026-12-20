#!/usr/bin/env python3
"""An outer view running code from a superseded release must not look healthy.

Delivery verifies systemd consumers and the pin, but a long-lived outer tmux
pane that does not follow the pin keeps the code it started with: promoting the
pin does not restart it. Views in SELF_REEXEC_VIEWS re-exec onto the pin themselves.
Senses found `plants:senses-map` running tools/map_view.py from an old release
for days through several promotions (DM 303596, 2026-11-20). For every
registered outer window whose command runs a tools/*_view.py, this check reads
the live pane's cwd through the process boundary and compares its release's
code with the current pin. The map requires a release cwd so the code loaded
by its long-running process can be identified, including the imported map
model. Other checkout panes keep their existing policy. Comparison is by
content, so unchanged promotions pass. Missing or dead windows belong to
view-window-coverage. Unreadable tmux, registry, cwd, pin or code is UNKNOWN.
Exit codes: 0 GREEN, 2 RED, 3 UNKNOWN.
"""
from __future__ import annotations

import argparse
import hashlib
import shlex
import subprocess
import sys
import time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
from mishe_tauftauf.proc_table import (  # noqa: E402
    decode_genome_pane_table,
    read_pane_cwd,
    release_names,
)
from mishe_tauftauf.state_files import read_json  # noqa: E402

SESSION = "plants"
RELEASE_COMPANIONS = {"map_view.py": ("map_tiles.py",)}
# Views that redraw in place and re-exec onto the pin copy themselves
# (maybe_reexec): a mismatch inside the grace is a pane about to heal.
SELF_REEXEC_VIEWS = {"map_view.py", "delivery_view.py", "house_view.py", "fleet_view.py",
                     "network_view.py", "household_view.py", "wake_view.py"}
# Seconds after a pin move during which a self-reexecing pane may still be
# running its previous copy: the pane checks the pin once per redraw
# (30-60 s) and probes a changed copy before re-execing in place, so 60 s
# covers one full cycle for the 30 s panes; the 60 s panes are judged on the
# next outer-pane-code run (every 300 s) after their first redraw. A mismatch
# still present after the grace is a pane that cannot follow: RED as before.
PIN_MOVE_GRACE_S = 60


def views(repo: Path) -> list[str]:
    return sorted(p.name for p in (repo / "tools").glob("*_view.py"))


def view_entry(view: str, windows: list[dict]):
    for w in windows:
        command = w.get("command")
        if isinstance(command, list) and any(view in str(arg) for arg in command):
            return w
    return None


def script_of(entry: dict, view_names: list[str]) -> str | None:
    """The tools/*_view.py this registered window runs, from decoded command args."""
    args = entry.get("command")
    if not isinstance(args, list):
        return None
    for view in view_names:
        if any(view in str(arg) for arg in args):
            return view
    return None


def digest(path: Path) -> bytes | None:
    try:
        return hashlib.sha256(path.read_bytes()).digest()
    except OSError:
        return None


def respawn_command(home: Path, pin_dir: Path, entry: dict, index: str) -> str:
    target = f"{SESSION}:{entry['name']}.{index}"
    return shlex.join([
        "tmux", "respawn-pane", "-k", "-c", str(pin_dir), "-t", target,
        "env", f"MISHE_TAUFTAUF_HOME={home.absolute()}", *entry["command"],
    ])


def evaluate(home: Path, entries: list[dict], view_names: list[str],
             pids: dict[str, list[tuple[str, str]]], cwds: dict[str, str],
             pin: str, pin_age_s: float | None = None) -> list[tuple[int, str]]:
    """Return (severity, sentence) for each finding; ``pids`` maps window name to
    (pane_index, pane_pid) rows already decoded by the boundary. ``pin_age_s``
    is the pin symlink's age at sampling; a self-reexecing companion pane
    (map_view.py) inside ``PIN_MOVE_GRACE_S`` of a pin move is not judged on a
    content mismatch it is about to heal by re-exec, while a pane outside any
    site release still fails at once."""
    findings: list[tuple[int, str]] = []
    release_dir = (home / "releases").resolve()
    pin_dir = release_dir / pin
    for entry in entries:
        script = script_of(entry, view_names)
        if script is None:
            continue  # not a tools/*_view.py window; nothing here to compare
        name = entry.get("name")
        rows = pids.get(name)
        if not rows:
            continue  # no live window: view-window-coverage reports that gap
        files = (script, *RELEASE_COMPANIONS.get(script, ()))
        expected = {file: digest(pin_dir / "tools" / file) for file in files}
        unreadable = [file for file, value in expected.items() if value is None]
        if unreadable:
            findings.append((3, f"{name}: pinned code unreadable in {pin_dir}/tools "
                             f"({', '.join(unreadable)}); cannot tell"))
            continue
        for index, pid in rows:
            cwd = cwds.get(pid, "")
            if not cwd:
                findings.append((3, f"{name}: pane {pid} cwd unreadable; cannot tell"))
                continue
            releases = release_names(cwd)
            if len(releases) > 1:
                findings.append((3, f"{name}: pane {pid} names several releases; cannot tell"))
                continue
            running_dir = release_dir / releases[0] if releases else None
            if script in RELEASE_COMPANIONS and running_dir is None:
                findings.append((2, f"{name}: pane {pid} started outside the site's releases at "
                                 f"{cwd}; respawn with: {respawn_command(home, pin_dir, entry, index)}"))
                continue
            if running_dir is None:
                continue
            if script in RELEASE_COMPANIONS and Path(cwd) != running_dir:
                findings.append((3, f"{name}: pane {pid} cwd {cwd} does not identify "
                                 "a site release root; cannot tell"))
                continue
            in_grace = (script in SELF_REEXEC_VIEWS and pin_age_s is not None
                        and pin_age_s < PIN_MOVE_GRACE_S)
            for file, want in expected.items():
                running = running_dir / "tools" / file
                have = digest(running)
                if have is None:
                    findings.append((3, f"{name}: pane {pid} code {running} unreadable; cannot tell"))
                elif have != want and not in_grace:
                    findings.append((2, f"{name}: pane {pid} runs tools/{file} from release "
                                     f"{running_dir.name}, which differs from pin {pin}; "
                                     f"respawn with: {respawn_command(home, pin_dir, entry, index)}"))
    return findings


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--repo", type=Path, required=True)
    a = ap.parse_args(argv)
    registry_path = a.home / "operator" / "window-registry.json"
    try:
        registry = read_json(registry_path)
    except (OSError, ValueError) as exc:
        print(f"outer-pane-code: registry unreadable ({exc}); cannot tell", file=sys.stderr)
        return 3
    if registry is None:
        print("outer-pane-code: window registry missing; cannot tell", file=sys.stderr)
        return 3
    windows = registry.get("windows") if isinstance(registry, dict) else registry
    if not isinstance(windows, list):
        print("outer-pane-code: window registry malformed; cannot tell", file=sys.stderr)
        return 3
    entries = [w for w in windows if isinstance(w, dict) and w.get("session") == "outer"]
    view_names = views(a.repo)
    if not view_names:
        print("outer-pane-code: no tools/*_view.py found; cannot tell", file=sys.stderr)
        return 3
    try:
        pin_dir = (a.home / "runtime" / "current").resolve(strict=True)
        release_dir = (a.home / "releases").resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        print(f"outer-pane-code: pin unreadable ({exc}); cannot tell", file=sys.stderr)
        return 3
    if pin_dir.parent != release_dir or not pin_dir.is_dir() or release_names(str(pin_dir)) != [pin_dir.name]:
        print("outer-pane-code: pin does not name a site release directory; cannot tell", file=sys.stderr)
        return 3
    try:
        pin_age_s = time.time() - (a.home / "runtime" / "current").lstat().st_mtime
    except OSError as exc:
        print(f"outer-pane-code: pin unreadable ({exc}); cannot tell", file=sys.stderr)
        return 3

    pids: dict[str, list[tuple[str, str]]] = {}
    for entry in entries:
        if script_of(entry, view_names) is None:
            continue
        name = entry.get("name")
        try:
            r = subprocess.run(
                ["tmux", "list-panes", "-t", f"{SESSION}:{name}", "-F",
                 "#{pane_index}:#{pane_dead}:#{pane_pid}"],
                capture_output=True, text=True, timeout=10,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"outer-pane-code: tmux unreadable for {name} ({exc}); cannot tell", file=sys.stderr)
            return 3
        if r.returncode != 0:
            if "no server" in r.stderr or "error connecting" in r.stderr:
                print("outer-pane-code: tmux server unreachable; cannot tell", file=sys.stderr)
                return 3
            if "can't find window" in r.stderr or "window not found" in r.stderr:
                continue  # a missing window is view-window-coverage's finding
            # tmux returns 1 for failures beyond server-down (permission denied,
            # empty stderr, a vanished session). Only the missing-window case
            # above is a quiet pass; every other nonzero must be UNKNOWN, or
            # the loop falls through and prints a false GREEN.
            detail = r.stderr.strip() or f"rc {r.returncode} with no detail"
            print(f"outer-pane-code: tmux unreadable for {name} ({detail}); cannot tell",
                  file=sys.stderr)
            return 3
        try:
            rows = decode_genome_pane_table(r.stdout)
        except ValueError:
            print(f"outer-pane-code: malformed pane rows for {name}; cannot tell", file=sys.stderr)
            return 3
        pids[name] = [(idx, pid) for idx, dead, pid in rows if dead == "0"]

    live_pids = [pid for rows in pids.values() for _, pid in rows]
    cwds = {pid: read_pane_cwd(pid) for pid in live_pids}
    findings = evaluate(a.home, entries, view_names, pids, cwds, pin_dir.name,
                        pin_age_s=pin_age_s)
    for severity, text in findings:
        print(f"outer-pane-code: {text}", file=sys.stderr)
    if any(sev == 2 for sev, _ in findings):
        return 2
    if findings:
        return 3
    print("outer-pane-code: GREEN (required release provenance and watched code match)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
