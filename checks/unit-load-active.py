#!/usr/bin/env python3
"""Detector: a unit systemd refuses to start must not read as healthy.

Two readings of one unit can disagree, and the healthy-looking one is the
wrong one to trust:

* ``active (running)`` with a load state systemd rejects. Observed
  2026-10-16 in the android-body plant: a generated fragment lost its
  ``[Unit]``/``[Service]`` sections, loaded as ``bad-setting``, and systemd
  refused every restart while the process from the earlier valid generation
  still read ``active (running)``. An ``is-active`` check cannot see this.
* a unit file present and previously running, but ``masked`` on disk. A
  masked unit vanishes from ``list-units`` entirely, so a list-based check
  reads GREEN over its absence. Observed 2026-12-10: ``android-body-usb``
  (the Note3 USB loopback keeper) was masked, the host lost the
  ``adb reverse`` mapping, and the Note3 body-app stream stayed silent for
  weeks behind a fresh adb sampler. The ``note3-body-app`` duty named the
  silence; nothing named the masked keeper.

This check reads both lanes and trusts the worse one:

1. ``systemctl --user list-units <patterns> --all`` — every loaded unit must
   have load state ``loaded``. A ``failed`` active state is *not* judged
   here: ``failed-unit-residue`` owns failed units; duplicating it would let
   the two verdicts disagree about which duty resolves them.
2. ``systemctl --user list-unit-files <patterns>`` — each *watched* unit
   (the delivery chain whose loss is silent: USB keeper, rendezvous,
   perception, node-state and spool-read publications, Note3 sampler and
   tailscaled keeper) must have a unit file systemd will start: ``enabled``,
   ``static``, ``indirect``, ``linked`` or ``generated``. ``masked``,
   ``disabled``, ``bad``, ``error`` or a missing file is RED — a watched
   unit that cannot auto-start at boot is a stopped stream waiting for the
   next reboot, however healthy it reads today.

``list-units`` alone cannot see a masked unit (it is not loaded), and
``list-unit-files`` alone cannot see a loaded-but-broken fragment; the pair
is the detector. An unreadable systemctl, or an empty dump, is UNKNOWN -
never GREEN over unobserved units.

Exit codes: 0 GREEN, 2 RED, 3 UNKNOWN. Reads systemctl only; resets nothing.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
#: Unit patterns whose loaded rows are judged for load state: the
#: android-body physical chain and this site's Note3 units. Deliberately not
#: ``mishe-*``: one user manager hosts several sites' producer units, and a
#: sibling site's broken fragment must not RED this site's signal (its own
#: instance of this check, from its pin, owns it; a producer unit that never
#: loads also ages its signal UNKNOWN by max_age).
PATTERNS = (
    "android-body-*.service", "android-body-*.timer",
    "mishe-note3-*.service",
)


#: Units whose unit-file state is judged individually. These are the links
#: of the Note3/android-body delivery chain: losing any one silently stops
#: a stream while its neighbours stay fresh. A watched unit absent from
#: ``list-unit-files`` is RED (the contract is explicit; retiring a link
#: means removing it here, not masking it).
WATCHED = (
    "android-body-usb.service",
    "android-body-rendezvous.service",
    "android-body-perception.service",
    "android-body-node-state.service",
    "android-body-node-state.timer",
    "android-body-spool-read.service",
    "android-body-spool-read.timer",
    "mishe-note3-sampler.service",
    "mishe-note3-tailscaled.service",
)

#: Unit-file states systemd will start from (at boot or on request).
STARTABLE = frozenset({"enabled", "static", "indirect", "linked", "generated"})

#: The only load state meaning systemd accepted the fragment.
LOADED = "loaded"


def parse_list_units(text: str) -> list[tuple[str, str, str, str]]:
    """``(unit, load, active, sub)`` rows for services and timers in a dump.

    Rows are ``UNIT LOAD ACTIVE SUB DESCRIPTION``; only the first four
    fields are read. Malformed or short rows are dropped rather than guessed.
    """
    rows = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        unit, load, active, sub = fields[:4]
        if unit.endswith((".service", ".timer")):
            rows.append((unit, load, active, sub))
    return rows


def parse_unit_files(text: str) -> dict[str, str]:
    """``{unit: state}`` from ``list-unit-files --plain --no-legend`` output.

    Rows are ``UNIT STATE PRESET``. The header (``UNIT FILE``) and blank
    lines carry no state and are skipped.
    """
    states = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 2 or fields[0] == "UNIT":
            continue
        if fields[0].endswith((".service", ".timer")):
            states[fields[0]] = fields[1]
    return states


def classify(units_text: str, files_text: str, watched=WATCHED) -> tuple[int, str]:
    """Return (exit code, line) for one pair of systemctl dumps."""
    rows = parse_list_units(units_text)
    if not rows:
        return 3, "UNKNOWN no unit row could be read from list-units"
    states = parse_unit_files(files_text)
    if not states:
        return 3, "UNKNOWN no unit file row could be read from list-unit-files"

    refused = [f"{unit} load={load} active={active}"
               for unit, load, active, _sub in rows if load != LOADED]

    unstartable = []
    for unit in watched:
        state = states.get(unit)
        if state is None:
            unstartable.append(f"{unit} missing unit file")
        elif state not in STARTABLE:
            unstartable.append(f"{unit} {state}")

    problems = refused + unstartable
    if problems:
        return 2, "RED " + "; ".join(problems)
    return 0, (f"GREEN {len(rows)} loaded unit(s) load clean; "
               f"{len(watched)} watched unit(s) startable")


def _run(args):
    return subprocess.run(args, capture_output=True, text=True, timeout=30)


def _dump(run, verb: str) -> str | None:
    """One systemctl dump, or None when it cannot be read."""
    try:
        result = run(["systemctl", "--user", verb, "--plain", "--no-legend",
                      "--all", *PATTERNS])
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    return result.stdout


def sample(run, watched=WATCHED) -> tuple[int, str]:
    units_text = _dump(run, "list-units")
    if units_text is None:
        return 3, "UNKNOWN list-units unreadable"
    files_text = _dump(run, "list-unit-files")
    if files_text is None:
        return 3, "UNKNOWN list-unit-files unreadable"
    return classify(units_text, files_text, watched)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--unit", action="append", default=[],
                        help="additional watched unit (repeatable); the "
                             "built-in delivery chain is always watched")
    args = parser.parse_args(argv)
    watched = (*WATCHED, *args.unit)
    code, line = sample(_run, watched)
    print(line)
    return code


if __name__ == "__main__":
    sys.exit(main())
