"""Literal boundary for plant revival: arguments, guard/readiness JSON, systemd and tmux text.

Only the framing of these machine outputs is interpreted here. `revive.py` acts on the
decoded values and never parses text itself. Malformed or missing input decodes to None
or is skipped, so an unreadable reading can never be mistaken for a healthy one.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path


def arguments(argv=None):
    parser = argparse.ArgumentParser(description='Bring a dead or tripped plant back to life, within the guard\'s own gates')
    parser.add_argument('--home', required=True, type=Path)
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--dry-run', action='store_true', help='probe and plan; change nothing')
    parser.add_argument('--auto', action='store_true', help='unattended (timer) use: revive as soon as the guard readiness gate passes (no trip-age cooldown)')
    parser.add_argument('--ignore-cap', action='store_true', help='human override: skip only the repeating-restore backoff (all other gates still apply); never set by the timer')
    parser.add_argument('--prefix', default='mishe', help='unit prefix of this plant (mishe, tgft, bssh, gk, rtail, ...); main plant also kicks plant-<prefix>-revive units after a rearm')
    return parser.parse_args(argv)


def decode_json(text):
    """A JSON value, or None when absent or malformed."""
    if text is None:
        return None
    try:
        return json.loads(text)
    except (ValueError, TypeError, RecursionError):
        return None


def dumps(value) -> str:
    return json.dumps(value, sort_keys=True)


def jsonl(text) -> list[dict]:
    """Records of a JSON-lines file; malformed lines are skipped, not trusted."""
    out = []
    for line in (text or '').splitlines():
        value = decode_json(line) if line.strip() else None
        if isinstance(value, dict):
            out.append(value)
    return out


def in_mishe_slice(cgroup_text) -> bool:
    return any('/mishe.slice' in line for line in (cgroup_text or '').splitlines())


def parent_pid(status_text):
    for line in (status_text or '').splitlines():
        if line.startswith('PPid:'):
            fields = line.split()
            if len(fields) == 2 and fields[1].isdigit():
                return int(fields[1])
    return None


def restore_archive(name: str, text):
    """(restore time in seconds, original trip reason) of a guard-archived latch `tripped-<ns>.json`."""
    stamp = name.removesuffix('.json').partition('-')[2]
    value = decode_json(text)
    if not stamp.isdigit() or not isinstance(value, dict):
        return None
    return int(stamp) / 1e9, value.get('reason')


def guard_trip(name: str, text):
    """(stop time, clear time or None, reason) of a live ``tripped`` latch or a ``tripped-<ns>.json`` archive.

    The latch JSON records the stop time; the archive name records the clear time (its nanosecond
    stamp). Malformed or unrelated names decode to None, so an unreadable trip never proves coverage.
    """
    value = decode_json(text)
    if not isinstance(value, dict):
        return None
    at = value.get('at')
    if not isinstance(at, (int, float)) or isinstance(at, bool):
        return None
    if name == 'tripped':
        cleared = None
    else:
        stamp = name.removesuffix('.json').partition('-')[2]
        if not stamp.isdigit():
            return None
        cleared = int(stamp) / 1e9
    return float(at), cleared, value.get('reason')


def unit_rows(text) -> list[tuple[str, str, str, str]]:
    """(unit, active, sub, description) from `systemctl list-units --plain --no-legend`."""
    rows = []
    for line in (text or '').splitlines():
        fields = line.split(None, 4)
        if len(fields) >= 4:
            rows.append((fields[0], fields[2], fields[3], fields[4] if len(fields) > 4 else ''))
    return rows

def unit_file_rows(text) -> list[tuple[str, str]]:
    """(unit, state) from `systemctl list-unit-files --plain --no-legend`."""
    rows = []
    for line in (text or '').splitlines():
        fields = line.split()
        if len(fields) >= 2:
            rows.append((fields[0], fields[1]))
    return rows

def revive_prefix(name: str) -> str | None:
    """Plant prefix of `plant-<prefix>-revive.service`, or None for another shape."""
    if name.startswith('plant-') and name.endswith('-revive.service'):
        return name[len('plant-'):-len('-revive.service')] or None
    return None


def unit_condition_results(text) -> dict[str, bool]:
    """Read the last aggregate condition result for each loaded unit."""
    results, unit = {}, None
    for line in (text or '').splitlines():
        key, _, value = line.partition('=')
        if key == 'Id':
            unit = value
        elif key == 'ConditionResult' and unit and value in ('yes', 'no'):
            results[unit] = value == 'yes'
    return results


def systemd_unit_object(text: str) -> str | None:
    """Decode the object path returned by systemd's GetUnit method."""
    reply = decode_json(text)
    if not isinstance(reply, dict) or reply.get('type') != 'o':
        return None
    data = reply.get('data')
    if isinstance(data, list) and len(data) == 1 and isinstance(data[0], str) and data[0].startswith('/'):
        return data[0]
    return None


def failed_latch_condition(text: str, latch: Path) -> bool | None:
    """Read systemd's typed Conditions property. A failed condition has result -1."""
    reply = decode_json(text)
    if not isinstance(reply, dict) or reply.get('type') != 'a(sbbsi)' or not isinstance(reply.get('data'), list):
        return None
    failed = False
    for row in reply['data']:
        if not isinstance(row, list) or len(row) != 5:
            return None
        kind, trigger, negated, path, result = row
        if (not isinstance(kind, str) or type(trigger) is not bool or type(negated) is not bool
                or not isinstance(path, str) or type(result) is not int):
            return None
        failed |= kind == 'ConditionPathExists' and not trigger and negated and path == str(latch) and result == -1
    return failed


def session_names(text) -> list[str]:
    return [line.strip() for line in (text or '').splitlines() if line.strip()]


def first_line(text, limit=160) -> str:
    for line in (text or '').splitlines():
        if line.strip():
            return line.strip()[:limit]
    return ''


def dual_probe_name(prefix: str) -> str:
    """The root-fs stall probe unit belonging to a plant prefix."""
    return f'{prefix}-dual-probe.service'


def timer_name(service: str) -> str:
    """``mishe-producer-x.service`` -> ``mishe-producer-x.timer``; other names pass through."""
    return service[:-len('.service')] + '.timer' if service.endswith('.service') else service


def is_active_output(text) -> bool:
    """True when ``systemctl is-active`` printed the word active."""
    return (text or '').strip() == 'active'


def pinned_path(unit_text):
    """The PYTHONPATH a generated wake unit is pinned to."""
    for line in (unit_text or '').splitlines():
        if line.startswith('Environment=PYTHONPATH='):
            return line.partition('Environment=PYTHONPATH=')[2].strip()
    return None


def unit_kind(name: str, description: str = '', prefix: str = 'mishe') -> str:
    """Which part of the plant a systemd unit is: wake-path, wake-service, timer, service, plant-scope or other."""
    if name.startswith(f'{prefix}-wake-') and name.endswith('.path'):
        return 'wake-path'
    if name.startswith(f'{prefix}-wake@') and name.endswith('.service'):
        return 'wake-service'
    if name.startswith(f'{prefix}-') and name.endswith('.timer'):
        return 'timer'
    if name.startswith(f'{prefix}-failed@') and name.endswith('.service'):
        # A failure report, not a unit with a verdict of its own: it exists only to record another unit's failure.
        return 'failure-report'
    if name.startswith(f'{prefix}-') and name.endswith('.service'):
        return 'service'
    if name.startswith('run-') and name.endswith('.scope') and 'plant_boot' in description:
        return 'plant-scope'
    return 'other'
