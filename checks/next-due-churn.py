#!/usr/bin/env python3
"""Detector: the due-time timer is replaced instead of kept, so every arm costs a restart.

Every producer signal write arms the single next-due timer, and until commit 606330ad the
scheduler stopped and re-created the pending transient timer on every arm even when it already
fired sooner. Measured 2026-11-18 09:47Z at the unfixed pin (release 4f0962ae): 156 distinct
``mishe-next-due-<hex>.timer`` units started in ten minutes while only one due handler ran — about
15 timer restarts a minute. The 2026-11-14 incident showed the same churn pushing an overdue retry
out until it never fired.

The window is five minutes, so a reading settles quickly after a pin move instead of carrying the
old release's churn for ten.

The invariant is the pairing, not an absolute rate: a due handler fire legitimately re-arms the
timer once, so a timer start whose unit never ran its due handler in the same window is a
replacement that cost a restart. A kept timer shows up once, at arm time, and fires.

``checks/next-due-armed.py`` owns "a timer exists"; this check only judges whether the scheduler
keeps it, so an empty window is undecidable here rather than a second GREEN for the same fact.
The ``--home`` argument scopes the journal to this plant: two plants on one host share the user
systemd manager and arm same-named transient timers, so an unscoped read counts the neighbour's churn.

Exit status:
  0  GREEN   at most --max-churn timer starts had no matching due handler run
  2  RED     more (the detail gives the counts, the window and the unfixed baseline)
  3  UNKNOWN journalctl could not be read, or no next-due timer was started in the window
"""
from __future__ import annotations

import argparse
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from mishe_tauftauf.arm import timer_base  # noqa: E402

HEX_LEN = 12
TAGGED = rf"(?:[0-9a-f]{{8}}-)?"
WINDOW_S = 300.0
MAX_CHURN = 10
BASELINE = "156 timer starts against 1 due handler run in 10 min at release 4f0962ae (2026-11-18 09:47Z)"


def _patterns(home: str) -> tuple[re.Pattern, re.Pattern, re.Pattern]:
    """Timer-start, due-service and hex patterns for ``home``'s own next-due base.

    The base carries the site's unit prefix (``mishe-next-due-<tag>`` here,
    ``tgft-next-due-<tag>`` at finest-tunes), so a neighbour's timers never match.
    """
    base = re.escape(timer_base(home))
    return (re.compile(rf"Started ({base}-[0-9a-f]{{{HEX_LEN}}}\.timer)"),
            re.compile(rf"(?:Starting|Finished|Failed) ({base}-[0-9a-f]{{{HEX_LEN}}}\.service)"),
            re.compile(rf"{base}-([0-9a-f]{{{HEX_LEN}}})\."))


def units_started(journal: str, home: str) -> tuple[set[str], set[str]]:
    """Start hexes of this plant's next-due timers and hexes of its due-handler services.

    Two plants on one host share the user systemd manager, so a journal is scoped to
    ``home``: by its ``--home`` argument and by its base, which names its own prefix.
    """
    # A substring also matches /site/us-b when home is /site/us; the arg is
    # followed by a space before "due" in the systemd journal description.
    marker = re.compile(rf"--home {re.escape(home)}(?=\s|$)")
    journal = "\n".join(line for line in journal.splitlines() if marker.search(line))
    timer_start, service_run, hex_ = _patterns(home)
    timers = {hex_.search(name).group(1) for name in timer_start.findall(journal)}
    services = {hex_.search(name).group(1) for name in service_run.findall(journal)}
    return timers, services


def evaluate(timers: set[str], services: set[str], *, window_s: float, home: str,
             max_churn: int = MAX_CHURN) -> tuple[int, list[str]]:
    """Return (exit_code, lines) for the observed unit starts in the window."""
    minutes = int(window_s // 60)
    name = timer_base(home)
    if not timers:
        return 3, [f"no {name} timer was started in the last {minutes} min, so churn cannot be judged "
                   f"(checks/next-due-armed.py owns 'a timer exists')"]
    churn = timers - services
    if len(churn) <= max_churn:
        return 0, [f"{len(timers)} {name} timer(s) started, {len(timers) - len(churn)} ran a due "
                   f"handler, {len(churn)} replaced without a run in the last {minutes} min: "
                   f"at most {max_churn} is GREEN"]
    return 2, [f"{len(timers)} {name} timer(s) started, {len(timers) - len(churn)} ran a due "
               f"handler, {len(churn)} replaced without a run in the last {minutes} min: the scheduler "
               f"replaces a pending timer instead of keeping it (more than {max_churn} is RED); "
               f"baseline {BASELINE}"]


def read_journal(window_s: float) -> str:
    done = subprocess.run(["journalctl", "--user", "--since", f"-{int(window_s)}s", "--no-pager", "-o", "cat"],
                          capture_output=True, text=True, errors="replace", timeout=45)
    if done.returncode != 0:
        raise RuntimeError((done.stderr or done.stdout).strip()[:160])
    return done.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--window-seconds", type=float, default=WINDOW_S)
    parser.add_argument("--max-churn", type=int, default=MAX_CHURN)
    parser.add_argument("--home", help="only count timer units armed for this site home")
    args = parser.parse_args(argv)
    if not args.home:
        print("UNKNOWN: --home is required to attribute next-due timers to this plant")
        return 3
    try:
        journal = read_journal(args.window_seconds)
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        print(f"journal unreadable, so churn cannot be judged: {exc}")
        return 3
    timers, services = units_started(journal, home=args.home)
    code, lines = evaluate(timers, services, window_s=args.window_seconds, home=args.home,
                           max_churn=args.max_churn)
    print("\n".join(lines))
    return code


if __name__ == "__main__":
    sys.exit(main())
