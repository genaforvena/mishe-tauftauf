"""Read-only bounded area and retained wake-output views. No runtime actions.

Both panes are for people: every value is rendered as words, clock times and
counts, never as a dict, JSON or an epoch number. The host wrapper keeps only a
screenful, so the most important facts come first (top pane) or sit in the first
two lines (bottom pane). Raw bytes stay on disk and unreadable output is labelled
UNKNOWN rather than hidden.
"""
from __future__ import annotations

import math
import os
import shutil
import sys
import time
from pathlib import Path

from . import intentions, owed, signal_store, yielding
from .core.dispatch_record import read_record_fields, valid_role
from .engines import DEFAULT_CLAUDE_MODEL, DEFAULT_QWEN_MODEL
from .feed import Feed
from .plant_view_boundary import (arguments, brief, cut, file_tail_lines, fit_pane, git_head, git_state_paths,
                                  last_lines, output_view, readable_detail, readable_structured_detail, routed_models,
                                  safe, uncommitted, wake_commits, wake_key, wake_outputs, wall_lines, would_cut)
from .state_files import read_json, write_json
from .wall import addressed

_MAIL_CACHE = {}
_CHANGES_CACHE = {}
LINE = 150          # characters per displayed line; panes are ~170 columns wide
WALL_LINES = 5
WALL_READ_CHARS = 20000
LOG_REPLAY_LINES = 400      # what a restarted pane shows again from its log
LOG_RECENT_WAKES = 3        # what a pane shows the first time, before it has a log
LOG_MAX_BYTES = 5_000_000   # a log rotates to ROLE.log.1 beyond this; the wake files stay on disk anyway
LOG_KEEP_KEYS = 5000        # printed wakes remembered; older ones are covered by a high-water mark, never reprinted
WATCH_POLL_S = 0.25         # how often the follower stats its watched inputs for an early redraw
MIN_FOLLOW_INTERVAL_S = 0.05


def _mail(home, start):
    paths = (home / 'chat.log', Feed(home).index_path)
    signature = tuple((p.stat().st_ino, p.stat().st_size, p.stat().st_mtime_ns) for p in paths)
    key = (str(home), start)
    cached = _MAIL_CACHE.get(key)
    if cached is None or cached[0] != signature:
        # Presentation only: the pane shows these bodies as text and never
        # consumes a cited record, so the child-spawning verification pass
        # (0.1 s on the first record-bearing window, per pane per append)
        # buys nothing here. plant-cpu-throttle, 2026-12-12.
        entries = Feed(home).view_entries(start=start, verify_records=False)
        if len(_MAIL_CACHE) >= 16:
            _MAIL_CACHE.clear()
        _MAIL_CACHE[key] = (signature, entries)
    return _MAIL_CACHE[key][1]


# --- time -------------------------------------------------------------------

def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _plausible(epoch) -> bool:
    """A time worth formatting: finite and inside the range `time.gmtime` accepts (years 1654 to 5138)."""
    return _finite(epoch) and -1e10 < epoch < 1e11


def _span(seconds: float, *, coarse: bool = False) -> str:
    """A duration. `coarse` is for ages shown on a refreshing pane: under a minute it is constant text."""
    s = int(abs(seconds))
    if s < 60:
        return 'under a minute' if coarse else f'{s} s'
    if s < 3600:
        return f'{s // 60} min'
    if s < 86400:
        return f'{s // 3600} h {s % 3600 // 60} min'
    return f'{s // 86400} d {s % 86400 // 3600} h'


def _exact_span(seconds: float) -> str:
    """A duration with its seconds, for a running wake's live age."""
    s = int(abs(seconds))
    if s < 60:
        return f'{s} s'
    if s < 3600:
        return f'{s // 60} min {s % 60} s'
    if s < 86400:
        return f'{s // 3600} h {s % 3600 // 60} min {s % 3600 % 60} s'
    return f'{s // 86400} d {s % 86400 // 3600} h {s % 3600 // 60} min'


def _stamp(epoch, now: float, *, exact: bool = False) -> str:
    """'18:52Z (4 min ago)'; exact adds seconds and an age in seconds."""
    if not _plausible(epoch):
        return 'time UNKNOWN'
    day = time.gmtime(epoch)[:3] != time.gmtime(now)[:3]
    clock = time.strftime('%Y-%m-%d %H:%MZ' if day else '%H:%MZ', time.gmtime(epoch))
    delta = epoch - now
    if exact:
        clock = time.strftime('%Y-%m-%d %H:%M:%SZ' if day else '%H:%M:%SZ', time.gmtime(epoch))
        return f'{clock} (in {_exact_span(delta)})' if delta > 0 else f'{clock} ({_exact_span(delta)} ago)'
    return f'{clock} (in {_span(delta, coarse=True)})' if delta > 0 else f'{clock} ({_span(delta, coarse=True)} ago)'


def _clock(epoch) -> str:
    return time.strftime('%H:%M:%SZ', time.gmtime(epoch)) if _plausible(epoch) else '?'


# --- model ------------------------------------------------------------------

def _configured(home, role) -> tuple[str, str | None]:
    """(engine, model) this role will wake with, from engines/ROLE.json or the default."""
    try:
        config = read_json(Path(home) / 'engines' / f'{role}.json') or {}
        if not isinstance(config, dict):
            raise ValueError('engine config is not a record')
    except (OSError, ValueError):
        return 'UNKNOWN engine', None
    kind = config.get('engine', 'claude')
    defaults = {'claude': DEFAULT_CLAUDE_MODEL, 'qwen': DEFAULT_QWEN_MODEL}
    model = config.get('model', defaults.get(kind))
    return safe(kind), safe(model) if model else None


def _with_routed(home, facts, key, role, running):
    """Fill `models` from this wake's selection; only a keyless header may use the role's latest pick."""
    if facts and facts.get('models'):
        return facts
    by_wake, by_role = routed_models(Path(home) / 'engine' / 'routing-ledger.jsonl')
    model = by_wake.get(key)
    routed = True
    if not model and key is not None:
        try:
            record = read_json(yielding.snapshot_path(home, key))
        except (OSError, ValueError):
            record = None
        if isinstance(record, dict) and isinstance(record.get('model'), str) and record['model']:
            model = record['model']
            routed = bool(record.get('routed'))
    if not model and running:
        model = by_role.get(role)
    if not model:
        return facts
    blank = {'text': '', 'turns': None, 'seconds': None, 'cost': None, 'tokens_in': None, 'tokens_out': None,
             'error': False, 'subtype': None, 'stop': None, 'denials': None}
    merged = dict(blank, **(facts or {}))
    merged['models'] = [safe(model)]
    merged['routed'] = routed
    return merged


def _model_text(facts, configured) -> str:
    engine, model = configured
    if facts and facts.get('models'):
        actual = ', '.join(facts['models'])
        note = '' if model is None or model in facts['models'] or facts.get('routed') else f' (configured {model}; differs)'
        return f'model {actual}{note}'
    return f'model {model or "UNKNOWN"} (configured, {engine} engine; not reported by the run)'


# --- what a wake changed ------------------------------------------------------

def _wake_span(home, key, now, *, running, out_path=None):
    """(start, end, ended) for a wake from the files it left; None start if unrecorded."""
    try:
        start = yielding.snapshot_path(home, key).stat().st_mtime
    except OSError:
        return None, None, False
    receipt = read_json(yielding.receipt_path(home, key))
    settled = receipt.get('settled_at') if isinstance(receipt, dict) else None
    if _plausible(settled) and settled >= start:
        return start, settled, True
    if running or out_path is None:
        return start, max(now, start), False
    try:
        return start, max(start, out_path.stat().st_mtime), False
    except OSError:
        return start, max(now, start), False


def _changes(home, span):
    """List of commits made in the wake window, or an UNKNOWN string.

    Running wakes recompute only when HEAD moves: a commit made during the wake changes
    HEAD, so polling git log every refresh would spend the pane's poll on the same answer.
    """
    start, end, ended = span
    if start is None:
        return 'the wake start was not recorded (a wake that has only just begun has none yet)'
    home = Path(home)
    if ended:
        key = (str(home), int(start), int(end), True, None)
    else:
        head = git_head(home)
        key = (str(home), int(start), None, False, head) if head is not None else None
    if key is not None and key in _CHANGES_CACHE:
        return _CHANGES_CACHE[key]
    try:
        result = wake_commits(home, start, end)
    except ValueError as exc:
        return safe(exc)
    if key is not None:
        if len(_CHANGES_CACHE) >= 64:
            _CHANGES_CACHE.clear()
        _CHANGES_CACHE[key] = result
    return result


def _per_file(commits) -> dict:
    merged = {}
    for commit in commits:
        for added, deleted, name in commit['files']:
            old = merged.get(name, (0, 0, False))
            merged[name] = (old[0] + (added or 0), old[1] + (deleted or 0),
                            old[2] or added is None or deleted is None)
    return merged


def _plus_minus(added, deleted) -> str:
    return f'+{added} −{deleted}'


def _changes_summary(commits) -> str:
    """One line: how many lines changed, in how many files and commits, and where."""
    if isinstance(commits, str):
        return f'Changes UNKNOWN: {commits}'
    if not commits:
        return 'Made no commits (walls and site notes are outside git)'
    files = _per_file(commits)
    added, deleted = sum(v[0] for v in files.values()), sum(v[1] for v in files.values())
    top = sorted(files.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))[:2]
    where = ', '.join(f'{name} {_plus_minus(v[0], v[1])}' for name, v in top)
    more = f', +{len(files) - 2} more' if len(files) > 2 else ''
    return (f'Changed {_plus_minus(added, deleted)} lines in {len(files)} file{"s" * (len(files) != 1)}, '
            f'{len(commits)} commit{"s" * (len(commits) != 1)}: {where}{more}')


def _changes_detail(commits, file_limit=5, commit_limit=3) -> list[str]:
    if isinstance(commits, str) or not commits:
        return [_changes_summary(commits)]
    files = sorted(_per_file(commits).items(), key=lambda kv: -(kv[1][0] + kv[1][1]))
    out = ['Changes in git during this wake:']
    out += [f'  commit {c["id"]} {cut(c["subject"], 110)} ({cut(c["author"], 30)})' for c in commits[:commit_limit]]
    if len(commits) > commit_limit:
        out.append(f'  … {len(commits) - commit_limit} more commits')
    for name, (added, deleted, binary) in files[:file_limit]:
        out.append(f'  {_plus_minus(added, deleted)}{" (binary part)" if binary else ""}  {cut(name, 120)}')
    if len(files) > file_limit:
        out.append(f'  … {len(files) - file_limit} more files')
    return out


def _uncommitted_line(home) -> str | None:
    try:
        state = uncommitted(Path(home))
    except ValueError:
        return None
    if not state['files'] and not state['untracked']:
        return None
    added = sum(a or 0 for a, _, _ in state['files'])
    deleted = sum(d or 0 for _, d, _ in state['files'])
    return (f'Uncommitted in the shared checkout now: {_plus_minus(added, deleted)} lines in '
            f'{len(state["files"])} tracked file(s), {state["untracked"]} untracked')


# --- pieces of the top pane ---------------------------------------------------

def _wall_block(home, role) -> list[str]:
    path = home / 'walls' / f'{role}.md'
    with path.open(encoding='utf-8') as handle:
        raw = handle.read(WALL_READ_CHARS + 1)
    unread = len(raw) > WALL_READ_CHARS
    lines = wall_lines(raw[:WALL_READ_CHARS])
    shown = [cut(ln) for ln in lines[:WALL_LINES]]
    shortened = any(would_cut(ln, LINE) for ln in lines[:WALL_LINES])
    if len(lines) <= WALL_LINES and not shortened and not unread:
        note = 'whole wall'
    else:
        why = [f'first {len(shown)} of {len(lines)}{"+" if unread else ""} lines']
        if shortened:
            why.append('long lines shortened')
        if unread:
            why.append(f'only the first {WALL_READ_CHARS} characters were read')
        note = '; '.join(why)
    return [f'Wall ({note}; the full wall is canonical):'] + shown


def _signal_lines(home, role, now) -> list[str]:
    if not (home / 'signals').is_dir():
        raise ValueError('signal directory missing')
    groups = {}
    for name, entry in sorted(signal_store.registry(home).items()):
        if role not in entry.get('subscribers', []):
            continue
        sig = signal_store.read(home, name, now=now)
        state = str(sig.value) if sig.state == 'OK' else str(sig.state)
        age = f' ({_span(now - sig.observed_at, coarse=True)} ago)' if _plausible(sig.observed_at) and state != 'GREEN' else ''
        groups.setdefault(safe(state), []).append(safe(name) + age)
    if not groups:
        return ['Signals: none subscribed']
    order = sorted(groups, key=lambda s: (s != 'RED', s == 'GREEN', s))
    out = []
    for state in order:
        names = groups[state]
        out.append(cut(f'Signals {state} ({len(names)}): ' + ', '.join(names[:2])
                        + (f', +{len(names) - 2} more' if len(names) > 2 else ''), 2 * LINE))
    return out


def _next_due(home, role, now) -> str:
    entries = intentions.list_(home, role)
    if not entries:
        return 'Next due: nothing scheduled'
    first = sorted(entries, key=lambda i: i.get('due', float('inf')))[0]
    when = first.get('when')
    if isinstance(when, dict) and 'signal' in when:
        wait = f'when signal {safe(when["signal"])} is {safe(when.get("equals", when.get("state")))}'
    else:
        wait = None
    due = _stamp(first['due'], now) if 'due' in first else None
    timing = ' or '.join(x for x in (due, wait) if x)
    more = f' (+{len(entries) - 1} more)' if len(entries) > 1 else ''
    return cut(f'Next due: {timing} — {brief(first.get("note", ""), 90)}{more}')


def _mail_lines(home, role, cursor_start, *, all_mail=False):
    mail = _mail(home, cursor_start)
    mine = [e for e in mail if addressed(e, role)]
    head = f'Unread mail for {role}: {len(mine)}'
    if all_mail:
        # One-shot reads (mishe view without --follow, pain read) are the documented
        # "what would it be told" answer, so they must not hide the task question
        # behind the pane's latest-2 screen bound (2026-12-13, gardener T07).
        # Each message is still shortened to one line by brief/cut below.
        shown = mine
    else:
        if len(mine) > 2:
            head += ' (latest 2 shown; earlier omitted from screen, none marked read)'
        shown = mine[-2:]
    return [head] + [cut(f'#{e.sequence} {brief(e.body, 200)}') for e in shown]


# --- the views ----------------------------------------------------------------

def _verdict(home, role, now) -> str:
    """One line at the top: the worst subscribed signal (RED before UNKNOWN) with its recorded cause."""
    try:
        rows = []
        for name, entry in sorted(signal_store.registry(home).items()):
            if role not in entry.get('subscribers', []):
                continue
            sig = signal_store.read(home, name, now=now)
            value = str(sig.value) if sig.state == 'OK' else str(sig.state)
            if value != 'GREEN':
                rows.append((0 if value == 'RED' else 1, name, value, sig.reason))
        if not rows:
            return 'Verdict: GREEN — every subscribed signal is GREEN'
        _, name, value, reason = sorted(rows)[0]
        more = f'; {len(rows) - 1} more not GREEN' if len(rows) > 1 else ''
        # The detail gets the room left after the prefix and suffix, not a fixed 90: the 90-char
        # cut landed the verdict on "(46.2 h ago; row 46 h old … [excerpt]" just before "reader
        # requires <=2 min", the one fact that says what "stale" means (2026-12-18). brief()
        # appends " … [excerpt]" beyond its limit, so that marker is reserved too; otherwise
        # cut() slices a longer cause mid-word, or the marker itself, with no sign of the cut.
        prefix = f'Verdict: {safe(value)} — {safe(name)}: '
        room = max(40, 2 * LINE - len(prefix) - len(more) - len(' … [excerpt]'))
        why = (readable_structured_detail(reason, room) if reason
               else 'no cause was recorded when this state was set')
        return cut(f'{prefix}{why}{more}', 2 * LINE)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        return f'Verdict UNKNOWN: {safe(exc)}'


def _header(home, role, now, configured, facts=None):
    held = (home / 'hold').exists()
    if facts and facts.get('models'):
        shown = _model_text(facts, configured)
    else:
        # engines/ROLE.json is only what is configured; the router's ledger says what the role's latest wake really ran on.
        routed = routed_models(Path(home) / 'engine' / 'routing-ledger.jsonl')[1].get(role)
        shown = f'model {safe(routed)} (router\'s latest pick for this role)' if routed else _model_text(facts, configured)
    title = cut(f'{role} — {shown} — view at {_clock(now)} — {_verdict(home, role, now)}', 2 * LINE)
    state = ('HELD — autonomous work stopped' if held
             else 'Not held (a hold stops new wakes; its absence does not show work is running)')
    return [title, state]


def _dispatch(home, role, now):
    """(lines, record key or None, running?) for the role's latest wake."""
    try:
        record_path = home / 'dispatch' / f'{role}.json'
        record_path.stat()  # distinguish absence from malformed retained protocol bytes
        record = read_record_fields(record_path)
        if record['role'] != role or Path(record['key']).name != record['key'] or record['key'] in ('.', '..'):
            raise ValueError('dispatch identity does not match this view')
        key = record['key']
        running = str(record['state']).lower() == 'started'
        start, _, _ = _wake_span(home, key, now, running=running)
        detail = readable_detail(record['detail'], 100, evidence_source=str(record_path.relative_to(home)))
        facts = [x for x in ((f'started {_stamp(start, now, exact=True)}' if start is not None else ''), detail) if x]
        out = [cut(f'Wake {str(record["state"]).upper()}' + (' — ' + '; '.join(facts) if facts else ''))]
        receipt = read_json(yielding.receipt_path(home, key))
        if (isinstance(receipt, dict) and receipt.get('role') == role and receipt.get('key') == key
                and receipt.get('result') in ('changed', 'verified', 'blocked')
                and _plausible(receipt.get('settled_at'))):
            again = {True: 'continues in another wake', False: 'no immediate continuation'}.get(
                receipt.get('continue'), 'continuation UNKNOWN')
            out.append(f'YIELDED {receipt["result"]} at {_stamp(receipt["settled_at"], now, exact=True)}; {again} '
                       '— a transport receipt, not acceptance')
        elif receipt is not None:
            out.append('Yield UNKNOWN: malformed or mismatched receipt; original bytes retained')
        return out, key, running
    except FileNotFoundError:
        return (['Dispatch UNKNOWN: no dispatch recorded; awaiting a wake or historical reconciliation. '
                 'Absence does not establish that earlier work had no effect.'], None, False)
    except (OSError, ValueError) as exc:
        return [f'Dispatch UNKNOWN: {safe(exc)}'], None, False


def _summary_parts(span, facts, commits, now):
    parts = []
    start, end, ended = span
    if start is not None:
        parts.append(f'{_clock(start)}–{_clock(end)}' if ended else f'since {_clock(start)}')
    if facts:
        if facts['error']:
            parts.append('ERROR' + (f' ({facts["subtype"]})' if facts['subtype'] else ''))
        if facts['turns'] is not None:
            parts.append(f'{facts["turns"]:.0f} turns')
        if facts['seconds'] is not None:
            parts.append(_span(facts['seconds']))
        if facts['cost'] is not None:
            parts.append(f'${facts["cost"]:.4f}')
        if facts['tokens_in'] is not None and facts['tokens_out'] is not None:
            parts.append(f'tokens {facts["tokens_in"]:,.0f} in / {facts["tokens_out"]:,.0f} out')
        if facts['denials']:
            parts.append(f'{facts["denials"]} tool call(s) denied')
    if isinstance(commits, str):
        parts.append('changes UNKNOWN')
    elif commits:
        files = _per_file(commits)
        parts.append(f'git {_plus_minus(sum(v[0] for v in files.values()), sum(v[1] for v in files.values()))}'
                     f' in {len(files)} file(s), {len(commits)} commit(s)')
    else:
        parts.append('no commits')
    return parts


def render_output(home, role: str, *, now: float) -> str:
    """Bottom pane. Lines 1-2 (model, newest wake summary) survive a screen-sized tail cut."""
    configured = _configured(home, role)
    dispatch_lines, key, running = _dispatch(home, role, now)
    # Exact role prefix; older records retained on disk and visible across wakes.
    paths = [path for _, path in _wake_outputs(home, role)[-3:]]
    views = []
    for path in paths:
        try:
            facts, text = output_view(path)
            file_key = wake_key(path)
            facts = _with_routed(home, facts, file_key, role, running and file_key == key)
            span = _wake_span(home, file_key, now, running=running and file_key == key, out_path=path)
            views.append((path, facts, text, span, _changes(home, span)))
        except OSError as exc:
            views.append((path, None, f'Output UNKNOWN: {safe(exc)}', (None, None, False), 'output unreadable'))
    newest = views[-1] if views else None
    out = _header(home, role, now, configured, newest[1] if newest else None)
    if newest:
        out.insert(1, cut('Latest retained output: ' + ' · '.join(_summary_parts(newest[3], newest[1], newest[4], now))))
    else:
        out.insert(1, 'No wake output retained yet')
    out += dispatch_lines
    for path, facts, _, span, commits in views[:-1]:
        out.append(cut('Earlier wake: ' + ' · '.join([_model_text(facts, configured)]
                                                      + _summary_parts(span, facts, commits, now))))
    if not views:
        out.append('IDLE / UNKNOWN output: no reactive engine output retained; see historical archives')
    else:
        path, facts, text, span, commits = newest
        out += [f'── final output of the newest wake ({path.name}) ──', text, *_changes_detail(commits)]
    pending = _uncommitted_line(home)
    if pending:
        out.append(pending)
    return '\n'.join(out)


# --- the bottom pane as a log: each wake's output is appended once, never repainted ----------

def _wake_block(home, role, path, now, configured, *, running):
    facts, text = output_view(path, final=not running)
    facts = _with_routed(home, facts, wake_key(path), role, running)
    span = _wake_span(home, wake_key(path), now, running=running, out_path=path)
    commits = _changes(home, span)
    head = '══ ' + ' · '.join([_model_text(facts, configured)] + _summary_parts(span, facts, commits, now)) + ' ══'
    return '\n'.join([cut(head, 2 * LINE), text, *_changes_detail(commits), ''])


def _wake_outputs(home, role):
    """(mtime_ns, path) of the role's retained wake outputs, oldest first."""
    try:
        rows = [(stat.st_mtime_ns, path) for stat, path in wake_outputs(Path(home) / 'wakes', role)]
    except OSError:     # a missing directory is empty; a vanished entry is not evidence any more
        return []
    rows.sort()
    return rows


def log_step(home, role: str, now: float, *, replay: bool = False) -> list[str]:
    """New text for the pane, also appended to pane-logs/ROLE.log. Nothing when nothing is new.

    A wake is printed once, when it has settled; a running wake gets one "started" line. The
    set of printed wakes is kept in pane-logs/ROLE.json, so a restarted pane (`replay=True` on its
    first step) shows its log tail again and carries on instead of repeating or losing history.
    """
    home = Path(home)
    if not valid_role(role):
        raise ValueError('invalid role')
    if not home.is_dir():     # never create a site tree (a mistyped path would become a stray one)
        return [f'View UNKNOWN: the site home {safe(home)} does not exist; nothing was written']
    directory = home / 'pane-logs'
    log, state_path = directory / f'{role}.log', directory / f'{role}.json'
    state = read_json(state_path)
    fresh = not isinstance(state, dict) or not isinstance(state.get('printed'), list)
    printed = set() if fresh else {x for x in state['printed'] if isinstance(x, str)}
    announced = None if fresh else state.get('announced')
    floor = state.get('floor') if not fresh and type(state.get('floor')) is int else 0   # wakes at or below it were printed
    chunks = []
    if fresh:
        chunks.append(f'{role} — every wake\'s output is appended here; the full log is {log}')
    elif replay:
        try:
            chunks.append(last_lines(log.read_text(encoding='utf-8'), LOG_REPLAY_LINES))
        except (OSError, UnicodeError):
            chunks.append(f'{role} — log UNKNOWN: {log} is unreadable; wakes are printed from now on')
    configured = _configured(home, role)
    _, key, running = _dispatch(home, role, now)
    new = []
    last_error = None if fresh else state.get('error')
    error = None
    rows = _wake_outputs(home, role)
    paths = [path for _, path in rows]
    stamps = {wake_key(path): stamp for stamp, path in rows}
    if fresh:
        paths_to_print = paths[-LOG_RECENT_WAKES:]
        printed |= {wake_key(p) for p in paths[:-LOG_RECENT_WAKES]}     # older ones are on disk, not replayed
    else:
        paths_to_print = [p for p in paths if wake_key(p) not in printed and stamps[wake_key(p)] > floor]
    for path in paths_to_print:
        file_key = wake_key(path)
        if running and file_key == key:
            continue                                                      # still being written
        try:
            new.append(_wake_block(home, role, path, now, configured, running=False))
        except OSError as exc:       # said once for this wake; the file itself stays on disk as evidence
            new.append(f'Output UNKNOWN: {file_key}: {safe(exc)}')
        printed.add(file_key)
    if running and key is not None and announced != key:
        start, _, _ = _wake_span(home, key, now, running=True)
        facts = _with_routed(home, None, key, role, False)
        if start is not None and facts and facts.get('models'):
            new.append(f'▶ wake started {_clock(start)}; '
                       f'{_model_text(facts, configured)} — its output appears here when it settles')
            announced = key
    if not paths and not new and (fresh or replay):     # said once per pane start; an idle poll prints nothing
        new.append('IDLE / UNKNOWN output: no reactive engine output retained; see historical archives')
    if new or fresh or error != last_error:
        directory.mkdir(parents=True, exist_ok=True)
        try:
            if log.exists() and log.stat().st_size > LOG_MAX_BYTES:
                log.replace(directory / f'{role}.log.1')
        except OSError:
            pass
        with log.open('a', encoding='utf-8') as handle:
            handle.write('\n'.join(new) + ('\n' if new else ''))
        if len(printed) > LOG_KEEP_KEYS:
            # Forget the oldest keys, but remember how far back they reached so their files are never
            # mistaken for new wakes (every retained wake file is still enumerated each step).
            stamps = {wake_key(p): p.stat().st_mtime_ns for p in paths}
            ordered = sorted(printed, key=lambda k: (stamps.get(k, 0), k))
            dropped, kept = ordered[:-LOG_KEEP_KEYS], ordered[-LOG_KEEP_KEYS:]
            floor = max([floor] + [stamps.get(k, 0) for k in dropped])
            printed = set(kept)
        write_json(state_path, {'printed': sorted(printed), 'announced': announced, 'floor': floor, 'error': error})
    if not (new or fresh or replay):
        return []
    return chunks + new

DIALOGUE_LINES = 4
DIALOGUE_TAIL_BYTES = 6000


def _dialogue_tail(path) -> list[str]:
    """The last few lines of a conversation log, raw and shortened; the log is canonical."""
    return [cut(row) for row in file_tail_lines(path, DIALOGUE_LINES, DIALOGUE_TAIL_BYTES)]


def _dialogue_block(home) -> list[str]:
    """Operator's top pane: both household conversations and how to write, so no one concludes
    'no contact' from a wall that was not rewritten. Missing log is UNKNOWN, never empty."""
    base = Path(os.environ.get('MISHE_HUMAN_DIALOGUE_DIR') or Path.home() / '.mesh')
    out = ['Conversations (raw tails; the logs are canonical):']
    for who, name, how in (
            ('Ilya', 'voice-in.log', 'mesh-tg "text"   (also --file PATH for a photo)'),
            ('Rozalia', 'roz-in.log', 'mesh-tg-roz "текст"   (Russian; her name is Rozalia/Розалия)')):
        out.append(f'  {who}: write with {how}')
        try:
            rows = _dialogue_tail(base / name)
        except (OSError, ValueError):
            out.append(f'    UNKNOWN: {name} not readable')
            continue
        out += [f'    {row}' for row in rows] or ['    (nothing logged)']
    out.append('  Already-given approvals: operator/standing-approvals.md. Covered means do it; do not re-ask or spam.')
    out.append('  Her replies reach roz-in.log only through mesh-roz-channel; if its cursor lags tg-strangers.log, that is the gap, not "no reply".')
    return out


def render(home, role: str, *, now: float, output=False, all_mail=False) -> str:
    home = Path(home)
    if not valid_role(role):
        raise ValueError('invalid role')
    if output:
        return render_output(home, role, now=now)
    configured = _configured(home, role)
    out = _header(home, role, now, configured, _with_routed(home, None, None, role, True))
    lines, key, running = _dispatch(home, role, now)
    if role == 'operator':
        out += _dialogue_block(home)
    out += lines
    if key is not None:
        out.append(cut(_changes_summary(_changes(home, _wake_span(home, key, now, running=running)))))
    try:
        out += _wall_block(home, role)
    except (OSError, UnicodeError) as exc:
        out.append(f'Wall UNKNOWN: {safe(exc)}')
    try:
        out += _signal_lines(home, role, now)
    except (OSError, ValueError, TypeError, KeyError) as exc:
        out.append(f'Signals UNKNOWN: {safe(exc)}')
    try:
        out.append(_next_due(home, role, now))
    except (OSError, ValueError, TypeError) as exc:
        out.append(f'Intentions UNKNOWN: {safe(exc)}')
    try:
        cursor = read_json(owed.cursor_path(home, role)) or {}
        out += _mail_lines(home, role, cursor.get('tape_seq', 0) + 1, all_mail=all_mail)
    except (OSError, ValueError, TypeError, AttributeError) as exc:
        out.append(f'Mail UNKNOWN: {safe(exc)}')
    return '\n'.join(out)


def _terminal_size() -> tuple[int, int]:
    size = shutil.get_terminal_size((80, 24))
    return size.columns, size.lines


def _path_signature(path: Path):
    try:
        st = path.stat()
    except OSError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns)


class _PaneWatcher:
    """The small set of files one pane render reads, stat-polled for an early redraw.

    A change to any watched file wakes the follower within WATCH_POLL_S instead of
    waiting out the whole display interval. Watched paths are rebuilt only when the
    signal registry, this role's dispatch key, or the wake listing changes shape.
    """

    def __init__(self, home, role: str, *, output: bool = False):
        self.home = Path(home)
        self.role = role
        self.output = output
        self._registry_signature = None
        self._dispatch_signature = None
        self._wakes_signature = None
        self._paths: list[Path] = []
        self._refresh_paths()

    def _refresh_paths(self):
        home, role = self.home, self.role
        registry_path = home / 'signals' / 'registry.json'
        dispatch_path = home / 'dispatch' / f'{role}.json'
        wakes_dir = home / 'wakes'
        paths = [
            home / 'walls' / f'{role}.md',
            dispatch_path,
            home / 'hold',
            home / 'engines' / f'{role}.json',
            home / 'engine' / 'routing-ledger.jsonl',
            owed.cursor_path(home, role),
            home / 'chat.log',
            Feed(home).index_path,
            registry_path,
            home / 'intentions' / role,
        ]
        try:
            registry = signal_store.registry(home)
        except (OSError, ValueError, TypeError):
            registry = {}
        for name, entry in sorted(registry.items()):
            if isinstance(entry, dict) and role in entry.get('subscribers', []):
                paths.append(home / 'signals' / f'{name}.json')
                paths.append(home / 'signals' / f'{name}.cause')
        try:
            record = read_json(dispatch_path)
        except (OSError, ValueError):
            record = None
        key = record.get('key') if isinstance(record, dict) else None
        if isinstance(key, str) and key and Path(key).name == key:
            paths.append(wakes_dir / f'{key}.snapshot.json')
            paths.append(wakes_dir / f'{key}.yield.json')
        if self.output:
            paths.append(wakes_dir)
            for _, path in _wake_outputs(home, role)[-LOG_RECENT_WAKES:]:
                paths.append(path)
        paths.extend(git_state_paths(home))
        self._paths = paths
        self._registry_signature = _path_signature(registry_path)
        self._dispatch_signature = _path_signature(dispatch_path)
        self._wakes_signature = _path_signature(wakes_dir) if self.output else None

    def signature(self):
        home, role = self.home, self.role
        registry = _path_signature(home / 'signals' / 'registry.json')
        dispatch = _path_signature(home / 'dispatch' / f'{role}.json')
        wakes = _path_signature(home / 'wakes') if self.output else None
        if (registry != self._registry_signature or dispatch != self._dispatch_signature
                or wakes != self._wakes_signature):
            self._refresh_paths()
        return tuple(_path_signature(path) for path in self._paths)


def _wait_for_change(watcher: _PaneWatcher, signature, *, interval: float, size=None) -> bool:
    """Sleep until a watched file, the pane size, or the display interval comes round.

    Returns True on an early wake (a file or the terminal changed). The whole interval
    still expires so an event-free pane redraws its clock and relative ages.
    """
    deadline = time.monotonic() + max(MIN_FOLLOW_INTERVAL_S, interval)
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        time.sleep(min(WATCH_POLL_S, remaining))
        if watcher.signature() != signature:
            return True
        if size is not None and _terminal_size() != size:
            return True


def main():
    args = arguments()
    interval = max(MIN_FOLLOW_INTERVAL_S, args.interval)
    if args.log:
        first, last_failure = True, None
        watcher = _PaneWatcher(args.home, args.role, output=True) if args.follow else None
        while True:
            signature = watcher.signature() if watcher is not None else None
            try:
                chunks = log_step(args.home, args.role, time.time(), replay=first)
                first, last_failure = False, None
            except Exception as exc:     # the follower must outlive any input: a dead pane shows nothing at all
                failure = f'View UNKNOWN: {type(exc).__name__}: {safe(exc)}'
                chunks = [failure] if failure != last_failure else []     # one line per distinct fault, not per poll
                last_failure = failure
            for chunk in chunks:
                print(chunk, flush=True)
            if not args.follow:
                break
            _wait_for_change(watcher, signature, interval=interval)
        return
    previous = None
    watcher = _PaneWatcher(args.home, args.role, output=args.output) if args.follow else None
    while True:
        signature = watcher.signature() if watcher is not None else None
        try:
            text = render(args.home, args.role, now=time.time(), output=args.output)
        except Exception as exc:        # the view must outlive any input; a dead pane shows nothing at all
            text = f'View UNKNOWN: {type(exc).__name__}: {safe(exc)}'
        size = None
        if args.follow and sys.stdout.isatty():
            size = _terminal_size()
            text = fit_pane(text, output=args.output, columns=size[0], rows=size[1])
        if text != previous:
            # \033[3J also drops tmux scrollback: without it every redraw adds a frame to history
            # and the pane's tmux server grows until its cgroup kills it (OOM at 19:09Z 2026-11-04).
            print(('\033[H\033[2J\033[3J' if args.follow else '') + text, flush=True)
            previous = text
        if not args.follow:
            break
        _wait_for_change(watcher, signature, interval=interval, size=size)


if __name__ == '__main__':
    main()
