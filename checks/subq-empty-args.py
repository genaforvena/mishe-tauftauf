#!/usr/bin/env python3
"""Empty tool-call arguments that subq-proxy saw in the last hour, per tool.

subq-proxy turns an upstream function call with empty or missing `arguments` into "{}" and logs one
line per such call: `subq-proxy empty-arguments tool=NAME raw=TYPE`. This counts those lines in the
user journal of subq-proxy.service over the last hour, so the weak-model tool-argument rate is a
signal instead of a one-off analysis. It reads no argument bodies.

First-guess limit, to be revisited by 2027-01-15 against the hourly series: RED at 20 or more
empty-argument calls in an hour. GREEN below that, also when the count is zero.

Usage: subq-empty-args.py
Exit 0 GREEN, 1 RED, 2 UNKNOWN (journal unreadable).
"""
import re
import subprocess
import sys
from collections import Counter

UNIT = "subq-proxy.service"
LIMIT_PER_HOUR = 20
LINE = re.compile(r"subq-proxy empty-arguments tool=(\S+)")


def main() -> int:
    try:
        done = subprocess.run(
            ["journalctl", "--user", "-u", UNIT, "--since", "-1h", "--no-pager", "-o", "cat"],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError) as error:
        print(f"UNKNOWN subq-empty-args: cannot read {UNIT} journal: {error}")
        return 2
    if done.returncode != 0:
        print(f"UNKNOWN subq-empty-args: journalctl exit {done.returncode}: {done.stderr.strip()[:200]}")
        return 2
    tools = Counter(match.group(1) for match in map(LINE.search, done.stdout.splitlines()) if match)
    total = sum(tools.values())
    by_tool = ", ".join(f"{name} {count}" for name, count in tools.most_common(5)) or "none"
    if total >= LIMIT_PER_HOUR:
        print(f"RED subq-empty-args: {total} empty-argument calls in the last hour (limit {LIMIT_PER_HOUR}); by tool: {by_tool}")
        return 1
    print(f"GREEN subq-empty-args: {total} empty-argument calls in the last hour; by tool: {by_tool}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
