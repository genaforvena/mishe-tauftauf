"""Literal boundary for Claude Code's native, zero-inference `/usage` report.

The native display rounds percentages and reset times. Keep its precision and
source explicit; never substitute a model answer or a statusLine render time.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re

WINDOWS = {"Current session": ("five_hour", 5 * 3600),
           "Current week (all models)": ("seven_day", 7 * 86400)}
MONTHS = {m: i for i, m in enumerate(
    ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
LINE = re.compile(r"(?P<label>Current session|Current week \(all models\)): "
                  r"(?P<used>\d{1,3})% used"
                  # Elapsed-time annotations the native report adds (observed 2026-12-08):
                  # "· 7m of 5h" in the session line, "· 1h of 5h" (no minutes, 2026-12-11),
                  # "· 1h 7m of 5h" too; "· day 7 of 7" in the week line.
                  r"(?: · (?:\d+h(?: \d+m)?|\d+m) of 5h| · day \d of 7)?"
                  r"(?: · resets (?P<month>[A-Z][a-z]{2}) "
                  r"(?P<day>\d{1,2}), (?:(?P<year>\d{4}), )?(?P<hour>\d{1,2})(?::(?P<minute>\d{2}))?"
                  # Year appeared in the week line 2026-12-31: "resets Jan 6, 2027, 3am (UTC)".
                  r"(?P<period>am|pm) \(UTC\))?")
RESET_PRECISION_S = 60  # native /usage reports reset times rounded to the minute
CLAUDE_HISTORY = "claude-native-rate-history.jsonl"


NO_WINDOW_LINES = "native quota windows not reported; the report carries no window lines"
FIVE_HOUR_PENDING = "five_hour reset not yet reported; sample not trusted"


def read_rate_limit_event(raw, *, now):
    """Both windows from the ``rate_limit_event`` of a stream-json call (utilization is 0..1)."""
    found = None
    for line in raw.splitlines():
        row = json.loads(line) if line.startswith("{") else None
        if isinstance(row, dict) and row.get("type") == "rate_limit_event":
            found = row.get("rate_limit_info")
    windows = found.get("unifiedWindows") if isinstance(found, dict) else None
    if not isinstance(windows, dict):
        raise ValueError("no rate limit event with quota windows")
    result = dict(state="FRESH", source="claude-native-usage", method="rate_limit_event",
                  observed_at=now)
    for key, duration in WINDOWS.values():
        window = windows.get(key)
        used = window.get("utilization") if isinstance(window, dict) else None
        reset = window.get("resetsAt") if isinstance(window, dict) else None
        if (type(used) not in (int, float) or not 0 <= used <= 1 or
                type(reset) not in (int, float) or
                not now - RESET_PRECISION_S < reset <= now + duration + RESET_PRECISION_S):
            raise ValueError("malformed or expired rate limit window")
        result[key] = dict(used_percentage=round(used * 100, 2), resets_at=reset, observed_at=now)
    return result


def read_usage(raw, *, now):
    row = json.loads(raw)
    if (not isinstance(row, dict) or row.get("type") != "result" or
            row.get("subtype") != "success" or row.get("is_error") is not False or
            row.get("local_command") != "usage" or row.get("modelUsage") != {}):
        raise ValueError("not a successful native usage report")
    for key in ("duration_api_ms", "num_turns", "total_cost_usd"):
        if type(row.get(key)) not in (int, float) or row[key] != 0:
            raise ValueError("quota command performed inference or lacks zero-inference evidence")
    usage = row.get("usage")
    for key in ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"):
        if not isinstance(usage, dict) or type(usage.get(key)) is not int or usage[key] != 0:
            raise ValueError("quota command lacks zero-token evidence")
    if not isinstance(row.get("result"), str):
        raise ValueError("native usage text missing")
    result = dict(state="FRESH", source="claude-native-usage", observed_at=now,
                  reset_precision_seconds=RESET_PRECISION_S, usage_precision_percentage_points=1)
    year = datetime.fromtimestamp(now, timezone.utc).year
    pending = set()
    for line in row["result"].splitlines():
        if not any(line.startswith(label + ":") for label in WINDOWS):
            continue
        match = LINE.fullmatch(line)
        if not match:
            raise ValueError("unsupported native quota window format")
        v = match.groupdict(); key, duration = WINDOWS[v["label"]]
        if key in result or int(v["used"]) > 100:
            raise ValueError("duplicate or malformed quota window")
        if v["month"] is None:
            # Right after a window resets, /usage prints "0% used" with no reset
            # clause. That sample proves neither the new reset time nor a usage
            # value, so it is UNKNOWN: never publish it as 0%.
            if key != "five_hour" or int(v["used"]) != 0:
                raise ValueError("quota reset time missing for a non-reset sample")
            pending.add(key)
            continue
        if v["month"] not in MONTHS:
            raise ValueError("duplicate or malformed quota window")
        hour, minute = int(v["hour"]), int(v["minute"] or 0)
        if not 1 <= hour <= 12 or not 0 <= minute < 60:
            raise ValueError("invalid quota reset time")
        hour = hour % 12 + (12 if v["period"] == "pm" else 0)
        candidates = []
        for y in ((int(v["year"]),) if v["year"] else (year, year + 1)):
            try:
                reset = datetime(y, MONTHS[v["month"]], int(v["day"]), hour, minute,
                                 tzinfo=timezone.utc).timestamp()
            except ValueError:
                continue
            # The display rounds the reset down to the minute, so a live window can show a
            # reset up to RESET_PRECISION_S seconds in the past. Tolerate that on the lower
            # bound; a genuinely stale sample (reset minutes old) still finds no candidate.
            if now - RESET_PRECISION_S < reset <= now + duration + RESET_PRECISION_S:
                candidates.append(reset)
        if len(candidates) != 1:
            raise ValueError("quota reset is expired or outside its window")
        result[key] = dict(used_percentage=int(v["used"]), resets_at=candidates[0], observed_at=now)
    if any(key not in result and key not in pending for key, _ in WINDOWS.values()):
        # Distinguish two very different failures (2026-12-02): no matching line at all
        # (the native report lost its window lines — a client/server change upstream, observed
        # since 2026-11-30T23:43Z), against a line present but unusable (a reset clause missing or
        # a malformed window, which read_usage already rejected above). Naming the shape keeps the
        # signal reason actionable instead of repeating the policy for an absent report.
        if not any(label in row["result"] for label in WINDOWS):
            raise ValueError(NO_WINDOW_LINES)
        raise ValueError("both native quota windows are required")
    if pending:
        # Keep the valid window from this sample, publish no five_hour value.
        result.update(state="UNKNOWN", error=FIVE_HOUR_PENDING)
    return result


def append_history(path, row):
    with Path(path).open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(dict(at=row["observed_at"], **{
            k: [row[k]["used_percentage"], row[k]["resets_at"]]
            for k, _ in WINDOWS.values()})) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True, type=Path)
    args = parser.parse_args()
    from .claude_quota import collect
    result = collect(args.home)
    print(result["state"] + ": " + result.get("error", result["source"]))
    return 0 if result["state"] == "FRESH" else 1


if __name__ == "__main__":
    raise SystemExit(main())
