#!/usr/bin/env python3
"""Detector: the wakes window renders every engine's newest wake output readably.

Minds run on several engines and models (Claude Haiku, OMP with gpt-6.1-terra,
OMP with glm-5.3, others). Each engine writes its own output shape, and the
wakes window decodes that shape through `plant_view_boundary.output_view`. When
the shape changes, the window prints tool output two or three times, leaks turn
and message bookkeeping, or shows raw JSON. This check renders the newest
retained output of each model in use, through that same live code path, in both
modes the pane uses (the newest output, and a settled wake's final answer), and
fails on:

  - an `UNKNOWN event` line for an event type the renderer knows;
  - an `UNKNOWN stream record` line whose raw record carries a known event type;
  - a finished tool result the raw stream carries twice for one call id;
  - bookkeeping lines (turn_start, turn_end, message_start, session, ...);
  - raw JSON or dict syntax in the rendered text (the pane's own machine_syntax rules);
  - an exception raised by the renderer.

Engine change: every SITE/engines/ROLE.json names a model. If a role's
configured model has never produced a retained wake output, that model cannot be
shown passing, so it is UNKNOWN until its first wake is rendered. The next wake of
that role after a model change is therefore the one that must pass. This is an
existence test over every retained output, not the newest `--limit`: a model that
merely stopped being routed must not read as never-run.

On a failure with --route, the renderer owner (genome) gets one DM per distinct
failure, naming the sample wake key. The same failure is not re-sent, and it is
the same failure when the live pin renders it too: the tree that produced it is
not part of the identity, so a pin move while a fix is being delivered does not
re-route it. The identity is kept in SITE/checks/wakes-view-engines-route.json.

Exit status:
  0  every model in use renders readably in both modes
  2  at least one rendered output fails a rule (each is listed with its wake key)
  3  undecidable: no output, no engine config, the renderer cannot be imported,
     or a configured model has no retained output yet
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import inspect
import json
import re
import subprocess
from pathlib import Path

KNOWN_KINDS = frozenset({
    'session', 'turn_start', 'turn_end', 'message_start', 'message_update', 'message_end',
    'tool_execution_start', 'tool_execution_update', 'tool_execution_end', 'tool_stream_update',
    'auto_retry_start', 'auto_retry_end', 'thinking_level_changed', 'agent_start', 'agent_end',
})
BOOKKEEPING = re.compile(r'^(UNKNOWN event |\[)?(turn_start|turn_end|message_start|session|tool_stream_update|thinking_level_changed)(?=$|[\s;}\]])')
TOOL_LABELS = ('[tool output]', '[tool error]')
# A renderer label is a bracketed word ([assistant], [tool bash], [agent_end]); a JSON array opener such as "[" or "[1," is content.
# Only these labels are emitted by the stream renderer. Tool output can contain
# its own bracketed labels (for example browser output's [eval] and [act ok]);
# treating every bracketed word as a renderer boundary leaks following content
# into the bookkeeping linter.
RENDERER_LABEL = re.compile(r'^\[(?:assistant(?: error)?|tool(?:\s|\])|agent_(?:start|end)|provider (?:retry|error|notice))')
# Keys only an engine's event envelope carries; a rendered line that shows one is a leaked record.
ENVELOPE_KEY = re.compile(r'"(assistantMessageEvent|partialResult|toolCallId|stopReason|modelUsage|'
                          r'tool_execution_\w+|message_(start|update|end)|turn_(start|end))"\s*:')
MODEL_RE = re.compile(rb'"model"\s*:\s*"([^"\\]{1,120})"')
SAMPLE_LIMIT = 16000


def wake_key(path: Path) -> str:
    return path.name.partition('.')[0]


def recorded_model(path: Path) -> str | None:
    """The model the router recorded for this wake, from its snapshot beside the output.

    Every engine writes a stream, but not every stream names its model: Codex JSONL is
    thread/turn/item records with no ``model`` field, so the output alone cannot say which
    model produced it. The wake snapshot records the routing decision (``engine`` and
    ``model``), and it is written for every wake, so it answers for engines whose stream
    does not. None when the snapshot is missing, unreadable or names no model.
    """
    snapshot = path.with_name(f"{wake_key(path)}.snapshot.json")
    try:
        value = json.loads(snapshot.read_text(encoding='utf-8'))
    except (OSError, ValueError, RecursionError):
        return None
    model = value.get('model') if isinstance(value, dict) else None
    return model.rsplit('/', 1)[-1] if isinstance(model, str) and model else None




# Bump when what model_name reads changes: a cached [size, name] pair from the old
# reading is not evidence for the new one.
MODEL_CACHE_VERSION = 2
#
# The cache file is {"version": MODEL_CACHE_VERSION, "models": {file name: [size, model]}}, so a
# reserved key can never collide with a wake output's file name.
CACHE_VERSION_KEY = "version"


def model_name(path: Path, read_size: int = 1024 * 1024) -> str | None:
    """The model that produced one retained output, or None when it cannot be told."""
    if path.suffix == '.json':
        try:
            value = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError, RecursionError):
            return recorded_model(path)
        usage = value.get('modelUsage') if isinstance(value, dict) else None
        if isinstance(usage, dict) and usage:
            return sorted(usage)[0].rsplit('/', 1)[-1]
        return recorded_model(path)
    try:
        with path.open('rb') as handle:
            size = path.stat().st_size
            handle.seek(max(0, size - read_size))
            found = MODEL_RE.findall(handle.read())
    except OSError:
        return None  # removed after the listing: nothing to read, so no model to count
    if found:
        return found[-1].decode('utf-8', 'replace').rsplit('/', 1)[-1]
    # A stream that never names its model (Codex) is identified by its recorded routing.
    return recorded_model(path)


def newest_first(wakes: Path) -> list[Path]:
    """Retained outputs newest first. An output removed after the listing is dropped, not raised."""
    listed = []
    for path in wakes.glob('wake-*.prompt.out.*'):
        try:
            listed.append((path.stat().st_mtime_ns, path))
        except OSError:
            continue  # removed between the listing and the stat: nothing to count or render
    listed.sort(key=lambda item: item[0], reverse=True)
    return [path for _, path in listed]


SETTLED_QUIET_S = 120
"""Seconds without a write before a retained output counts as settled. A wake still
running (producer at 11:44:42Z sampled wake-system1-…2057589602688 while it was
written until 11:46:41Z) ends mid-line: the renderer cites the partial record as an
UNKNOWN stream record for a known type, minting a false RED. An output still being
written is not evidence about the renderer; the next settled output for the model is."""


def is_settled(path: Path, now: float | None = None) -> bool:
    """A retained output is settled once it has been quiet for SETTLED_QUIET_S.
    An unreadable file (removed after listing) is not settled: nothing to render."""
    import time
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return False
    return (time.time() if now is None else now) - mtime >= SETTLED_QUIET_S


def newest_per_model(wakes: Path, limit: int) -> dict[str, Path]:
    paths = newest_first(wakes)[:limit]
    newest: dict[str, Path] = {}
    for path in paths:
        if path.suffix not in ('.json', '.jsonl'):
            continue
        if not is_settled(path):
            continue  # still being written: its tail is a partial record, not renderer evidence
        name = model_name(path)
        if name and name not in newest:
            newest[name] = path
    return newest


def models_ever_seen(wakes: Path, skip: int, cache_path: Path | None = None) -> set[str]:
    """Model names in the retained outputs the newest `skip` files do not cover.

    `newest_per_model` bounds rendering work, but it is the wrong bound for the
    question "has this model ever produced output": a quiet model ages past a fixed
    window and reads as never-run. Callers union this set with the rendered window
    to answer existence over every retained output.

    Retained outputs are written once, so each file's model name is cached by file
    name and size. A run then reads only files it has not seen before; re-reading
    every retained output each pass pulled tens of GB through the page cache.
    """
    paths = newest_first(wakes)[skip:]
    # The version is a reserved key: a cache written by an older reading of model_name
    # is discarded whole, because a [size, name] hit from it is not evidence for this one.
    cache: dict = {}
    if cache_path is not None:
        try:
            loaded = json.loads(cache_path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            loaded = {}
        if (isinstance(loaded, dict) and loaded.get(CACHE_VERSION_KEY) == MODEL_CACHE_VERSION
                and isinstance(loaded.get('models'), dict)):
            cache = loaded['models']
    fresh: dict = {}
    seen = set()
    for path in paths:
        if path.suffix not in ('.json', '.jsonl'):
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue  # removed after the listing: a vanished output has no model to count
        hit = cache.get(path.name)
        if isinstance(hit, list) and len(hit) == 2 and hit[0] == size:
            name = hit[1]
        else:
            name = model_name(path)
        fresh[path.name] = [size, name]
        if name:
            seen.add(name)
    if cache_path is not None and fresh != cache:
        # Rewrite only when the set changed; pruning vanished files happens here too.
        # The cache is an optimisation: a missing directory or a failed write must not
        # fail the check, it only costs a full re-read on the next run.
        tmp = cache_path.with_suffix('.tmp')
        payload = {CACHE_VERSION_KEY: MODEL_CACHE_VERSION, 'models': fresh}
        try:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            tmp.write_text(json.dumps(payload, separators=(',', ':')), encoding='utf-8')
            tmp.replace(cache_path)
        except OSError:
            pass
    return seen


def configured_models(home: Path) -> dict[str, tuple[str, str]]:
    """role -> (engine, model) for every current engines/ROLE.json.

    Only a file named exactly ``ROLE.json`` counts. The directory also keeps retired
    copies (``senses.json.pre-20261130T174113Z.json``, ``docs.json.haiku-fallback``), and a
    model named only by a copy is not configured for any role: counting it reported a
    pending model forever, because no wake is ever routed to a backup file's role.
    """
    out = {}
    for path in sorted((home / 'engines').glob('*.json')):
        if '.' in path.stem:
            continue  # a copy, not a role's routing config
        try:
            config = json.loads(path.read_text(encoding='utf-8'))
        except (OSError, ValueError):
            continue
        model = config.get('model') if isinstance(config, dict) else None
        if isinstance(model, str) and model:
            out[path.stem] = (str(config.get('engine', '?')), model.rsplit('/', 1)[-1])
    return out


def lint(text: str, repeated_calls: frozenset[str] = frozenset()) -> list[str]:
    """Every rule violation in one rendered output, as short descriptions."""
    problems = []
    lines = text.splitlines()
    in_tool = False  # tool output is what a command printed, e.g. source code quoting envelope keys: content, not a leak
    for line in lines:
        if line.startswith(TOOL_LABELS) or line.startswith('[tool '):
            in_tool = True  # a tool call's arguments can span lines (a script the mind ran) and are content too
        elif RENDERER_LABEL.match(line) or line.startswith('UNKNOWN'):
            in_tool = False
        if line.startswith('UNKNOWN event '):
            kind = line[len('UNKNOWN event '):].split(';', 1)[0].strip()
            if kind in KNOWN_KINDS:
                problems.append(f'UNKNOWN event for known type {kind}')
        elif line.startswith('UNKNOWN stream record'):
            raw = line.partition('; raw: ')[2]
            try:
                event = json.loads(raw)
            except ValueError:
                event = None
            if isinstance(event, dict) and event.get('type') in KNOWN_KINDS:
                problems.append(f"UNKNOWN stream record for known type {event['type']}")
        if not in_tool and BOOKKEEPING.match(line):
            problems.append('bookkeeping line: ' + line.strip()[:60])
        if not in_tool and ENVELOPE_KEY.search(line):
            problems.append('raw event envelope key: ' + line.strip()[:60])
        if not in_tool and line.strip().startswith('{'):
            try:
                if isinstance(json.loads(line), dict):
                    problems.append('raw JSON object line: ' + line.strip()[:60])
            except ValueError:
                pass
    # The stream renderer groups a call's results by call id and counts a repeated result instead of
    # printing it again (_collapse_repeated_results). Two equal blocks from *different* calls are
    # different work: two scans both printing 41, or two silent commands, are not a renderer repeat
    # (2026-12-14: wake-health-1797268516046439821 ran two greps that both printed nothing). So the
    # only repeat the renderer can have missed is one call id whose finished result appears more than
    # once, which repeated_calls names from the raw stream. Text alone cannot tell those apart.
    for call in sorted(repeated_calls):
        problems.append('tool result repeated for one call: ' + call[:60])
    return problems


def repeated_calls(path: Path) -> frozenset[str]:
    """Call ids whose finished result the raw stream carries more than once.

    The renderer counts such a repeat instead of printing it again, so seeing one twice in the
    pane is a renderer defect. Equal results from different calls are not: only the id decides.
    """
    try:
        lines = path.read_text(errors='replace').splitlines()
    except OSError:
        return frozenset()  # an unreadable stream is the renderer's problem to report, not a repeat
    seen: set[str] = set()
    repeated: set[str] = set()
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict) or event.get('type') != 'tool_execution_end':
            continue
        call = event.get('toolCallId')
        if not isinstance(call, str):
            continue
        (repeated if call in seen else seen).add(call)
    return frozenset(repeated)


def render_modes(output_view) -> tuple[bool, ...]:
    """The pane modes this renderer supports: a settled-wake final mode exists only where output_view takes `final`."""
    return (False, True) if 'final' in inspect.signature(output_view).parameters else (False,)


def render_problems(path: Path, machine_syntax, output_view) -> tuple[list[str], str]:
    """Render one output in every pane mode the target supports, through its live code, and lint each."""
    repeats = repeated_calls(path)
    problems = []
    for final in render_modes(output_view):
        try:
            _, text = (output_view(path, limit=SAMPLE_LIMIT, final=final) if 'final' in
                       inspect.signature(output_view).parameters else output_view(path, limit=SAMPLE_LIMIT))
        except Exception as exc:  # any renderer exception is a violation, not a crash of the check
            problems.append(f'render exception (final={final}): {type(exc).__name__}: {str(exc)[:120]}')
            continue
        problems += [f'final={final}: {p}' for p in lint(text, repeats)]
        # Only JSON structure and control bytes from the boundary's rules: agent output legitimately
        # carries paths, PIDs and timestamps, which are content, not renderer leaks.
        problems += [f'final={final}: {m}' for m in machine_syntax(text)
                     if ': a line that opens or closes a JSON structure' in m or ': a control byte' in m]
    return problems, wake_key(path)


def failure_key(problems: list[tuple[str, str, str, str]]) -> str:
    """The identity of a route: the sample and the violation, not the tree that rendered it.

    HEAD and the live pin usually differ by a delivery or two, so the pin keeps
    rendering a violation HEAD already fixed until the fix is delivered. That is
    one renderer failure for its owner, not a new one each time the pin moves.
    """
    return hashlib.sha256('\n'.join(sorted(f'{k}|{p}' for _, k, _, p in problems)).encode()).hexdigest()


def route(home: Path, problems: list[tuple[str, str, str, str]]) -> str:
    """One DM to the renderer owner per distinct failure; nothing for a repeat. Returns what happened."""
    state_path = home / 'checks' / 'wakes-view-engines-route.json'
    key_sig = failure_key(problems)
    try:
        last = json.loads(state_path.read_text(encoding='utf-8')).get('signature')
    except (OSError, ValueError, AttributeError):
        last = None
    if last == key_sig:
        return 'already routed to genome for this failure'
    lines = ['[dm] to=genome',
             'Wakes view: a renderer failure for the engine outputs listed below (check wakes-view-engines).',
             'Resolver=genome (renderer). Live path: src/mishe_tauftauf/plant_view_boundary.py output_view and stream_text.']
    for model, sample_key, target, problem in problems[:12]:
        lines.append(f'- model={model} sample={sample_key}: {target}: {problem}')
    lines.append('Re-run: checks/wakes-view-engines.py --home SITE --repo REPO. A repeated failure is not re-sent.')
    cli = home / 'bin' / 'mishe-tauftauf'
    try:
        result = subprocess.run([str(cli), '--home', str(home), 'append', '--source', 'sensor/wakes-view-engines'],
                                input='\n'.join(lines), text=True, capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        return f'route UNKNOWN: genome not told ({type(exc).__name__}: {exc})'
    if result.returncode != 0:
        return 'route UNKNOWN: genome not told (' + (' '.join(result.stderr.split())[:160] or 'no stderr') + ')'
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps({'signature': key_sig}), encoding='utf-8')
    return 'routed to genome (renderer) with the sample wake key'


def targets(home: Path, repo: Path) -> list[tuple[str, Path]]:
    """What the wakes window can show: the checkout being delivered (HEAD) and the live pin the panes run."""
    out = [('HEAD', repo)]
    try:
        pin = (home / 'runtime' / 'current').resolve(strict=True)
    except OSError:
        pin = None
    if pin is not None and pin.resolve() != repo.resolve():
        out.append(('live pin ' + pin.name[:10], pin))
    return out


def load_renderer(root: Path):
    """Load the target's self-contained renderer without replacing the caller's package."""
    path = root / 'src' / 'mishe_tauftauf' / 'plant_view_boundary.py'
    spec = importlib.util.spec_from_file_location('_wakes_view_target', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.machine_syntax, module.output_view


def evaluate(home: Path, repo: Path, limit: int, do_route: bool) -> tuple[int, list[str]]:
    newest = newest_per_model(home / 'wakes', limit)
    if not newest:
        return 3, [f'no retained engine outputs under {home}/wakes']
    roles = configured_models(home)
    if not roles:
        return 3, [f'no engine configuration under {home}/engines']
    lines, failures = [], []
    for label, root in targets(home, repo):
        try:
            machine_syntax, output_view = load_renderer(root)
        except Exception as exc:
            failures.append(('-', '-', label,
                             f'renderer cannot be imported from {root}/src: {type(exc).__name__}: {str(exc)[:120]}'))
            continue
        for model, path in sorted(newest.items()):
            problems, sample = render_problems(path, machine_syntax, output_view)
            state = 'FAIL' if problems else 'PASS'
            lines.append(f'{label} model {model}: {state} (sample {sample})')
            failures += [(model, sample, label, p) for p in problems]
    pending = []
    missing = [(role, engine, model) for role, (engine, model) in sorted(roles.items())
               if model not in newest]
    if missing:
        # A model absent from the render window may still have produced output the
        # window no longer covers: existence is the pending question, not recency.
        older = models_ever_seen(home / 'wakes', limit, home / 'checks' / 'wakes-view-engines-models.json')
        pending = [f'role {role}: model {model} ({engine}) has no retained wake output yet; UNKNOWN until its first wake renders'
                   for role, engine, model in missing if model not in older]
    if failures:
        out = [f'{len(failures)} rendering violation(s) across {len(newest)} model(s) and {len(targets(home, repo))} renderer(s)']
        if do_route:
            out.append(route(home, failures))
        out += [f'{m} sample={k}: {t}: {p}' for m, k, t, p in failures[:12]]
        return 2, out + lines + pending
    if pending:
        return 3, lines + pending
    return 0, [f'{len(newest)} model(s) render readably in both pane modes on {len(targets(home, repo))} renderer(s)'] + lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--home', required=True, type=Path)
    parser.add_argument('--repo', required=True, type=Path)
    parser.add_argument('--limit', type=int, default=400, help='retained outputs scanned for the newest per model')
    parser.add_argument('--route', action='store_true', help='DM genome once per distinct failure')
    args = parser.parse_args(argv)
    code, lines = evaluate(args.home, args.repo, args.limit, args.route)
    print('\n'.join(lines))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
