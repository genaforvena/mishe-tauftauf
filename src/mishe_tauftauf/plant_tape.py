"""Append-only presentation of canonical Git and wake history; no runtime actions.

History lives in Git and the retained wakes/ records and engine output. Each pane replays a bounded recent portion
on opening, then follows new records without repainting or clearing scrollback.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

from .state_files import read_json
from .plant_view_boundary import (git_tape, safe, tape_arguments, output_text, wake_key, last_lines, final_answer,
                                  progress_text, wake_model_states, read_records, keyed_records)


def git_step(repo, cursor):
    return git_tape(Path(repo), cursor)


OUTPUT_GRACE_SECONDS = 300
PROGRESS_SECONDS = 600   # one progress block per running wake per ten minutes: concurrent omp wakes made the tape scroll every two
PROGRESS_LINES = 6
PROGRESS_MAX_AGE = 2 * 3600   # an unsettled record older than any wake can run is a stale record, not a running wake


def wakes_step(home, cursor):
    root = Path(home) / 'wakes'
    if not root.is_dir():
        raise ValueError(f'wake history missing: {root}')
    known = set() if cursor is None else set(cursor)
    # One directory pass; with a cursor, only names not seen before need a stat for ordering (the directory holds
    # thousands of retained records and this runs every few seconds). Which name is which record is the
    # boundary's reading; this module only orders and renders what it is told.
    all_names = [e.name for e in os.scandir(root)]
    listing, starts = read_records(all_names)
    names = {name for _, name in listing}
    # Every wake's outputs and terminal records, indexed by key once: the progress scan below used to glob the whole
    # retained directory (over 100k names) for each running start, several CPU-seconds per poll.
    outputs_by_key, settled_keys = keyed_records(all_names)
    fresh = listing if cursor is None else [(kind, name) for kind, name in listing if name not in known]
    paths = sorted(((kind, root / name) for kind, name in fresh), key=lambda row: (row[1].stat().st_mtime_ns,
                   wake_key(row[1]), {'wake': 0, 'settled': 1, 'output': 2}[row[0]]))
    selected = paths[-60:] if cursor is None else paths
    blocks = []
    deferred = set()
    now = time.time()
    models = wake_model_states(home)
    snapshot_models = {}
    model_marks = set()

    def model_mark(state):
        if not state:
            return None
        return state.get('key') or state.get('ran') or 'none'

    def model_from_record(record):
        model = record.get('model') if isinstance(record, dict) else None
        if not isinstance(model, str) or not model:
            return None
        engine = record.get('engine')
        return safe(f'{engine} {model}' if isinstance(engine, str) and engine else model)

    def recorded_model(key, record=None):
        if record is not None:
            return model_from_record(record)
        if key not in snapshot_models:
            try:
                snapshot = read_json(root / f'{key}.snapshot.json')
            except (OSError, ValueError):
                snapshot = None
            snapshot_models[key] = model_from_record(snapshot)
        return snapshot_models[key]

    def ran(key, pending=False, record=None):
        # The router ledger is authoritative across fallback; the start record carries the first selected model.
        state = models.get(key)
        if state:
            return safe(state['text'])
        recorded = recorded_model(key, record)
        if recorded:
            return recorded
        return safe('model: not selected yet' if pending else 'model UNKNOWN')
    for kind, path in selected:
        if kind == 'output':
            # The work record can appear before the engine output is written: a block emitted now would say 'Output UNKNOWN' and the
            # name, once retained, would never be revisited. Wait for the output, the settlement, or a fixed grace period.
            key = wake_key(path)
            if (not list(root.glob(key + '.prompt.out.*')) and not (root / (key + '.yield.json')).exists()
                    and now - path.stat().st_mtime < OUTPUT_GRACE_SECONDS):
                deferred.add(path.name)
                continue
        record = read_json(path)
        if not isinstance(record, dict) or not isinstance(record.get('role'), str):
            raise ValueError(f'malformed wake record: {path}')
        key = wake_key(path)
        stamp = time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(path.stat().st_mtime))
        role = safe(record['role'])
        if kind == 'wake':
            snapshot = record.get('snapshot')
            if not isinstance(snapshot, dict) or not isinstance(snapshot.get('reasons'), list):
                raise ValueError(f'malformed wake snapshot: {path}')
            label, text = 'WAKE', 'Reasons: ' + ', '.join(safe(x) for x in snapshot['reasons'])
            terminal = key + '.yield.json' in names or key + '.work.json' in names
            if (key not in models and recorded_model(key, record) is None and not terminal
                    and now - path.stat().st_mtime < OUTPUT_GRACE_SECONDS):
                deferred.add(path.name)
                continue
        elif kind == 'settled':
            label, text = 'SETTLED', 'Reported result: ' + safe(record.get('result', 'UNKNOWN'))
            text += '\nA settlement records the handoff; it does not prove successful delivery.'
        else:
            label = 'OUTPUT'
            outputs = sorted(root.glob(key + '.prompt.out.*'))
            # A wake that ended without a yield (timeout, kill) is shown the same way: its last words, never its whole stream.
            text = ('\n'.join(final_answer(output_text(p)) if p.suffix == '.jsonl' else output_text(p) for p in outputs) if outputs
                    else 'Output UNKNOWN: no retained engine output.')
            if not (root / (key + '.yield.json')).exists():
                text = 'Settlement UNKNOWN: the engine ended without a yield receipt.\n' + text
        shown_model = ran(key, False, record if kind == 'wake' else None)
        if label == 'WAKE' and model_mark(models.get(key)):
            model_marks.add(f'model:{key}:{model_mark(models[key])}')
        blocks.append(f'══ {stamp} · {label} {role} · {shown_model} · {key} ══\n{text}\n')
    if cursor is None and not paths:
        blocks.append('Wake history empty; following new starts and settlements.')
    # A wake's output block appears only when it ends, so a long wake (slower omp models) showed nothing for minutes.
    # While a wake runs, add one short progress block per PROGRESS_SECONDS bucket: the last lines of its stream so far.
    progress = set()
    for start in (root / name for name in starts):
        key = wake_key(start)
        # `names` was listed before this loop; a record that lands in between is caught by the exists() recheck below.
        if key in settled_keys:
            continue
        if (root / (key + '.work.json')).exists() or (root / (key + '.yield.json')).exists():
            continue
        # Cheap checks first: most unfinished starts are older than any wake can run, and their progress is never shown.
        age = now - start.stat().st_mtime
        if age > PROGRESS_MAX_AGE:
            continue
        record = None
        state = models.get(key)
        token = model_mark(state)
        mark = f'model:{key}:{token}' if token else None
        if mark and mark not in known and mark not in model_marks:
            record = read_json(start)
            role = safe(record.get('role', '?')) if isinstance(record, dict) else '?'
            stamp = time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(now))
            blocks.append(f'── {stamp} · MODEL {role} · {safe(state["text"])} · {key} ──\n'
                          'Current router state for this wake.\n')
            model_marks.add(mark)
        bucket = int(age // PROGRESS_SECONDS)
        mark = f'progress:{key}:{bucket}'
        if bucket < 1 or mark in known:
            continue
        outputs = [root / name for name in outputs_by_key.get(key, ())]
        if not outputs:
            continue
        progress.add(mark)
        # A Claude wake writes one JSON document at its end: nothing to tail while it runs, and that is not a failure.
        tail = (last_lines(progress_text(outputs[-1]), PROGRESS_LINES) if outputs[-1].suffix == '.jsonl'
                else 'still running; this engine reports its output when the wake ends')
        if record is None:
            record = read_json(start)
        role = safe(record.get('role', '?')) if isinstance(record, dict) else '?'
        stamp = time.strftime('%Y-%m-%d %H:%M:%SZ', time.gmtime(now))
        blocks.append(f'── {stamp} · RUNNING {role} {bucket * PROGRESS_SECONDS // 60}+ min · {ran(key, True)} · {key} · latest ──\n{tail}\n')
    # Retain seen names across deletion, so history is never silently replayed.
    return known | (names - deferred) | progress | model_marks, '\n'.join(blocks)


class Follower:
    """Keep the cursor on failed reads and make failure/recovery visible once."""
    def __init__(self, step):
        self.step = step
        self.cursor = None
        self.failure = None

    def poll(self):
        try:
            cursor, text = self.step(self.cursor)
        except Exception as exc:
            failure = f'View UNKNOWN: {type(exc).__name__}: {safe(exc)}'
            changed = failure != self.failure
            self.failure = failure
            return failure if changed else ''
        recovered = 'View recovered; following canonical history again.\n' if self.failure else ''
        self.cursor, self.failure = cursor, None
        return recovered + text


def main():
    args = tape_arguments()
    step = (lambda cursor: git_step(args.home.parent, cursor)) if args.tape == 'git' else (
        lambda cursor: wakes_step(args.home, cursor))
    print(f'{args.tape} — recent canonical history, then new entries; scroll with Ctrl-a [.', flush=True)
    follower = Follower(step)
    while True:
        text = follower.poll()
        if text:
            print(text, flush=True)
        if not args.follow:
            break
        time.sleep(5)


if __name__ == '__main__':
    main()
