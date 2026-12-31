"""Read-only engine account inventory and quota dashboard.

Milestone 1 reports which subscription pools exist, what OMP last measured for
each account-bound window, and what is UNKNOWN. It makes no routing decision and
changes no launcher, credential or runtime. Protocol parsing lives in
engine_boundary; this module consumes decoded values only.

Each account reads quota through its own OMP credential store. OMP usage reports
carry no credential identity, so a report is attributed to a configured account
only when that account's store holds exactly one configured account for the
provider and yields exactly one report for it. Any other shape is UNATTRIBUTED
rather than guessed. Two accounts whose quota windows reset at identical instants
are treated as one entitlement under two credentials; both stay UNATTRIBUTED.

Last-good retention: a successful FRESH or STALE sample is kept in
engine/last-good.json. When a later read fails the row is UNKNOWN and carries that
sample as `last_good`, labelled with its own age; it is never presented as current.
"""
from datetime import datetime, timezone
import contextlib
import json
import os
import tempfile
import time

from . import engine_boundary as boundary
from . import budget_producer
from . import state_files
from . import engine_policy as policy

# The OMP store caches each provider's usage report and reuses it while its fetchedAt is
# within OMP's own refresh window (~5 min), so a correctly-working engine reading is often
# minutes old between refreshes. A TTL tighter than that window (this was 180 s) judged a
# live source STALE on every OMP cycle: budget.json then carried STALE windows, the budget
# signal flapped RED, and the router excluded the account. Align to the site's one freshness
# rule (budget_producer.MAX_AGE_S, also applied by the router at decision time).
#
# OMP stamps `fetchedAt` with the store's last poll time, which can land moments after the
# reader's clock: the producer is a separate process and reads the report the store cached
# at its previous poll. At 5 s this judged go-a UNKNOWN ("fetch timestamp is in the future")
# on 2026-12-31 15:15Z and flapped the budget signal RED->GREEN every cycle while the account
# held 96% of its 5h and 7d windows free. A stamp up to the store's own refresh window ahead
# of now is still a live reading; a larger gap is clock skew or a corrupt row and stays UNKNOWN.
REPORT_TTL_MS = int(budget_producer.MAX_AGE_S * 1000)
FUTURE_SKEW_MS = 300_000
ERROR_LOG = 'usage-errors.jsonl'
LAST_GOOD = 'last-good.json'
RANK = {'UNKNOWN': 3, 'UNATTRIBUTED': 2, 'STALE': 1, 'FRESH': 0}


def _iso(ms):
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def _pct(remaining):
    return f"{remaining * 100:.0f}%" if remaining is not None else 'n/a'


def _window_verdict(window, fetched, now):
    if window['problem']:
        return 'UNKNOWN', window['problem']
    if fetched - now > FUTURE_SKEW_MS:
        return 'UNKNOWN', 'provider fetch timestamp is in the future'
    if window['reset_ms'] <= fetched:
        return 'UNKNOWN', 'reset precedes provider observation'
    if now - fetched > REPORT_TTL_MS:
        return 'STALE', 'provider reading older than report TTL'
    return 'FRESH', None


def _live_credential(entry, creds):
    """The credential id this account reads, resolved against the live store.

    A registry entry may pin the id it was built with. A login that replaces the
    credential writes a new row and disables the old one, so a pinned id that is
    gone or disabled is followed to the store's remaining active credential for
    the same provider. Two active credentials for one provider cannot be
    attributed to a single account, so neither is chosen.
    """
    provider = entry['provider']
    pinned = entry['credential_id']
    if pinned is not None and pinned in creds and not creds[pinned]['disabled']:
        return pinned
    active = sorted(cid for cid, row in creds.items()
                     if row['provider'] == provider and not row['disabled'])
    if len(active) == 1:
        return active[0]
    return None


def _disabled_credential(entry, creds):
    """A disabled credential id for the account's provider, if the store holds one."""
    pinned = entry['credential_id']
    if pinned is not None and pinned in creds and creds[pinned]['disabled']:
        return pinned
    disabled = sorted(cid for cid, row in creds.items()
                      if row['provider'] == entry['provider'] and row['disabled'])
    return disabled[0] if disabled else None


def _auth(entry, creds, blocks, store_error, now):
    if entry['state'] != 'configured':
        return {'state': 'not-configured', 'reason': None, 'blocked_until': None}
    if store_error:
        return {'state': 'unknown', 'reason': store_error, 'blocked_until': None}
    credential_id = _live_credential(entry, creds)
    if credential_id is None:
        disabled = _disabled_credential(entry, creds)
        if disabled is not None:
            return {'state': 'disabled', 'reason': 'credential disabled by OMP', 'blocked_until': None}
        if not any(row['provider'] == entry['provider'] for row in creds.values()):
            # The store holds no credential of this provider at all: the login lives elsewhere
            # (an env key), so say what is absent rather than implying a lost reference.
            return {'state': 'missing', 'reason': 'no credential for this provider in the store',
                    'blocked_until': None}
        return {'state': 'missing', 'reason': 'credential reference absent from store', 'blocked_until': None}
    row = creds[credential_id]
    if row['provider'] != entry['provider']:
        return {'state': 'mismatch', 'reason': 'credential provider differs from registry', 'blocked_until': None}
    if row['disabled']:
        return {'state': 'disabled', 'reason': 'credential disabled by OMP', 'blocked_until': None}
    active = [b['blocked_until_ms'] for b in blocks.get(credential_id, [])
              if type(b['blocked_until_ms']) in (int, float) and b['blocked_until_ms'] > now]
    if active:
        return {'state': 'blocked', 'reason': 'OMP credential block active',
                'blocked_until': _iso(max(active)), 'credential_id': credential_id}
    return {'state': 'ok', 'reason': None, 'blocked_until': None, 'credential_id': credential_id}


def _registry_view(alias, entry, auth):
    return {
        'alias': alias,
        'provider': entry['provider'],
        'store': entry['store'],
        'registry_state': entry['state'],
        'entitlement': entry['entitlement'],
        'credential_id': auth.get('credential_id', entry['credential_id']),
        'evidence': entry['evidence'],
        'evidence_at': entry['evidence_at'],
        'auth': auth,
    }


def _credential_stores(home, registry):
    """Credential metadata for each store a configured account reads: {store: (creds, blocks, error)}."""
    stores = {}
    for entry in registry.values():
        if entry['state'] != 'configured' or entry['store'] in stores:
            continue
        try:
            creds, blocks = boundary.credential_store(home / entry['store'])
            stores[entry['store']] = (creds, blocks, None)
        except ValueError as exc:
            stores[entry['store']] = ({}, {}, str(exc))
    return stores


def _unregistered(registry, store, creds):
    referenced = set()
    for entry in registry.values():
        if entry['state'] != 'configured' or entry['store'] != store:
            continue
        resolved = _live_credential(entry, creds)
        if resolved is not None:
            referenced.add(resolved)
    counts = {}
    for cid, row in creds.items():
        if cid not in referenced:
            counts[row['provider']] = counts.get(row['provider'], 0) + 1
    return counts


def _unregistered_by_store(registry, stores):
    found = {}
    for store, (creds, _, error) in stores.items():
        counts = {} if error else _unregistered(registry, store, creds)
        if counts:
            found[store] = counts
    return found


def accounts(home, now_ms=None):
    """Registry and credential-store view. Reads no provider quota."""
    now = now_ms if now_ms is not None else time.time() * 1000
    _, registry = boundary.load_registry(home)
    stores = _credential_stores(home, registry)
    rows = {}
    for alias, entry in registry.items():
        creds, blocks, store_error = stores.get(entry['store'], ({}, {}, None))
        rows[alias] = _registry_view(alias, entry, _auth(entry, creds, blocks, store_error, now))
    store_errors = {store: err for store, (_, _, err) in stores.items() if err}
    state = 'FRESH' if rows and all(r['registry_state'] == 'configured' and r['auth']['state'] == 'ok' for r in rows.values()) else 'PARTIAL'
    if store_errors:
        state = 'UNKNOWN'
    return {'state': state, 'observed_at': _iso(now), 'accounts': rows,
            'unregistered_credentials': _unregistered_by_store(registry, stores), 'store_errors': store_errors}


def _log_usage_error(home, now, store, usage):
    directory = home / 'engine'
    directory.mkdir(parents=True, exist_ok=True)
    line = json.dumps({'observed_at': _iso(now), 'store': store, 'error': usage['error'],
                       'stderr': usage['stderr']}, sort_keys=True)
    path = directory / ERROR_LOG
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as handle:
        handle.write(line + '\n')


def _save_last_good(home, samples):
    directory = home / 'engine'
    directory.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix='.last-good-', suffix='.tmp')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as handle:
            json.dump({'version': 1, 'accounts': samples}, handle, sort_keys=True)
        os.replace(tmp, directory / LAST_GOOD)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


def _attribute(entry, registry, store_reports, now):
    provider = entry['provider']
    peers = [a for a, e in registry.items()
             if e['state'] == 'configured' and e['store'] == entry['store'] and e['provider'] == provider]
    reports = [r for r in store_reports if r['provider'] == provider]
    empty = {'windows': [], 'fetched_at': None, 'fetched_ms': None, 'age_seconds': None}
    if not reports:
        return {'state': 'UNKNOWN', 'reason': 'no provider report', **empty}
    if len(peers) > 1:
        return {'state': 'UNATTRIBUTED',
                'reason': 'several accounts share this credential store and provider; OMP report carries no credential identity',
                **empty}
    if len(reports) > 1:
        return {'state': 'UNATTRIBUTED', 'reason': 'several reports for one configured account', **empty}
    report = reports[0]
    if report['problem']:
        return {'state': 'UNKNOWN', 'reason': report['problem'], **empty}
    verdicts, windows = [], []
    for window in report['windows']:
        verdict, reason = _window_verdict(window, report['fetched_ms'], now)
        verdicts.append((verdict, reason))
        windows.append({
            'limit': window['id'],
            'window': window['window_id'],
            'label': window['label'],
            'remaining_fraction': window['remaining_fraction'],
            'reset_at': _iso(window['reset_ms']),
            'duration_ms': window['duration_ms'],
            'provider_status': window['provider_status'],
            'state': verdict,
            'reason': reason,
        })
    if not windows:
        worst, reason = 'UNKNOWN', 'report carries no windows'
    else:
        worst, reason = max(verdicts, key=lambda pair: RANK[pair[0]], default=('UNKNOWN', None))
    return {
        'state': worst,
        'reason': reason,
        'windows': windows,
        'fetched_at': _iso(report['fetched_ms']),
        'fetched_ms': report['fetched_ms'],
        'age_seconds': round((now - report['fetched_ms']) / 1000, 1),
    }


def _shared_windows(rows, registry):
    """Mark configured accounts of one provider whose windows reset at identical instants."""
    signatures = {alias: {(w['limit'], w['window'], w['reset_at']) for w in row['windows'] if w['reset_at']}
                  for alias, row in rows.items()
                  if row['state'] in ('FRESH', 'STALE') and registry[alias]['state'] == 'configured'}
    flagged = set()
    aliases = sorted(signatures)
    for i, a in enumerate(aliases):
        for b in aliases[i + 1:]:
            if rows[a]['provider'] == rows[b]['provider'] and signatures[a] & signatures[b]:
                flagged |= {a, b}
    for alias in flagged:
        rows[alias].update(state='UNATTRIBUTED', windows=[], fetched_at=None, fetched_ms=None, age_seconds=None,
                           reason='window resets match another account; possibly one entitlement under two credentials')
    return flagged


BUDGET_FILE = 'engine/budget.json'
OMP_GAP_REASON = 'no provider report'


def _reaged_state(entry, now_s):
    """The state the router would admit this budget.json account at: a FRESH label stands only while
    every window it names is still observed within MAX_AGE_S and not yet reset (budget_producer's one rule)."""
    if entry.get('state') != 'FRESH':
        return entry.get('state') or 'UNKNOWN'
    # Mirrors engine_router._budget_windows/_row_state: a window needs a numeric remaining and reset_at,
    # no usable window is UNREADABLE, any stale window is STALE, and a malformed one makes the row UNREADABLE.
    windows = entry.get('windows')
    rows, malformed, stale = 0, 0, False
    for w in (windows.values() if isinstance(windows, dict) else []):
        if not isinstance(w, dict) or not _is_num(w.get('remaining')) or not _is_num(w.get('reset_at')):
            malformed += 1
            continue
        rows += 1
        if w.get('state') != 'FRESH' or not budget_producer.window_fresh_at(w.get('observed_at'), w.get('reset_at'), now_s):
            stale = True
    if not rows:
        return 'UNREADABLE'
    if stale:
        return 'STALE'
    return 'UNREADABLE' if malformed else 'FRESH'


def _is_num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x == x and x not in (float('inf'), float('-inf'))


def _label_budget_authority(home, rows, now_ms):
    """An account OMP cannot report (no provider report) keeps its OMP UNKNOWN, but the row names the
    engine/budget.json reading that the router and the budget view actually use, re-aged at now so a
    stale file cannot read FRESH. A missing, unreadable or malformed budget file names no reading."""
    now_s = now_ms / 1000
    try:
        budget = state_files.read_json(home / BUDGET_FILE)
    except (OSError, ValueError):
        budget = None
    if not isinstance(budget, dict):
        return
    produced = budget.get('produced_at')
    file_fresh = (budget.get('schema') == budget_producer.SCHEMA and isinstance(produced, (int, float))
                  and not isinstance(produced, bool) and now_s - budget_producer.MAX_AGE_S <= produced <= now_s + 5)
    accounts = budget.get('accounts')
    if not isinstance(accounts, dict):
        return
    for alias, row in rows.items():
        if row['state'] != 'UNKNOWN' or row.get('reason') != OMP_GAP_REASON:
            continue
        entry = accounts.get(alias)
        if not isinstance(entry, dict):
            continue
        state = _reaged_state(entry, now_s) if file_fresh else 'STALE'
        row['reason'] = f"{OMP_GAP_REASON}; authoritative reading is {BUDGET_FILE} ({state})"
        row['budget_json'] = {'state': state, 'provider': entry.get('provider'),
                              'windows': entry.get('windows') or {}}


def status(home, now_ms=None, omp='omp'):
    """Full dashboard: registry, credential metadata, per-store OMP usage windows with freshness and last-good samples."""
    now = now_ms if now_ms is not None else time.time() * 1000
    _, registry = boundary.load_registry(home)
    stores = _credential_stores(home, registry)
    # A store whose metadata cannot be read is not handed to OMP, which could migrate it.
    usages = {store: boundary.usage(home / store, omp) for store, (_, _, err) in stores.items() if not err}
    for store, usage in usages.items():
        if usage['error']:
            _log_usage_error(home, now, store, usage)
    rows = {}
    for alias, entry in registry.items():
        creds, blocks, store_error = stores.get(entry['store'], ({}, {}, None))
        auth = _auth(entry, creds, blocks, store_error, now)
        row = _registry_view(alias, entry, auth)
        if entry['state'] != 'configured':
            row.update(state='NOT_CONFIGURED', reason='validated but no credential configured', windows=[],
                       fetched_at=None, fetched_ms=None, age_seconds=None)
        elif auth['state'] not in ('ok', 'blocked'):
            row.update(state='UNKNOWN', reason=auth['reason'], windows=[], fetched_at=None, fetched_ms=None,
                       age_seconds=None)
        elif usages[entry['store']]['error']:
            row.update(state='UNKNOWN', reason=f"usage read failed: {usages[entry['store']]['error']}", windows=[],
                       fetched_at=None, fetched_ms=None, age_seconds=None)
        else:
            row.update(_attribute(entry, registry, usages[entry['store']]['reports'], now))
        rows[alias] = row
    flagged = _shared_windows(rows, registry)
    _label_budget_authority(home, rows, now)

    last_good, last_good_error = boundary.last_good_samples(home / 'engine' / LAST_GOOD)
    samples = {}
    for alias, row in rows.items():
        if row['state'] in ('FRESH', 'STALE') and row['fetched_ms'] is not None:
            samples[alias] = {'fetched_ms': row['fetched_ms'], 'windows': row['windows']}
        elif row['state'] == 'UNKNOWN' and alias in last_good:
            sample = last_good[alias]
            row['last_good'] = {'fetched_at': _iso(sample['fetched_ms']),
                                'age_seconds': round((now - sample['fetched_ms']) / 1000, 1),
                                'windows': sample['windows']}
    if samples and not last_good_error:
        retained = {alias: s for alias, s in last_good.items() if alias in registry}
        retained.update(samples)
        _save_last_good(home, retained)
    for row in rows.values():
        row.pop('fetched_ms', None)
        row.setdefault('last_good', None)

    gaps = {
        'usage_errors': {store: u['error'] for store, u in usages.items() if u['error']},
        'store_errors': {store: err for store, (_, _, err) in stores.items() if err},
        'unregistered_credentials': _unregistered_by_store(registry, stores),
        'without_usage': {store: u['without_usage'] for store, u in usages.items() if u['without_usage']},
        'disabled': {store: u['disabled'] for store, u in usages.items() if u['disabled']},
        'shared_windows': sorted(flagged),
        'last_good': last_good_error,
    }
    if rows and all(r['state'] == 'FRESH' for r in rows.values()) and not any(gaps.values()):
        state = 'FRESH'
    elif any(r['state'] == 'FRESH' for r in rows.values()):
        state = 'PARTIAL'
    else:
        state = 'UNKNOWN'
    return {'state': state, 'observed_at': _iso(now), 'ttl_seconds': REPORT_TTL_MS // 1000,
            'omp_generated_at': {store: _iso(u['generated_ms']) for store, u in usages.items() if u['generated_ms']},
            'accounts': rows, 'coverage': gaps}


def render(report):
    lines = [f"engine {report['state']}  observed {report['observed_at']}"]
    for alias, row in report['accounts'].items():
        auth = row['auth']
        head = f"{alias:<10} {row['provider']:<13} {row['state']:<14} auth={auth['state']}"
        if auth.get('blocked_until'):
            head += f" blocked_until={auth['blocked_until']}"
        if row.get('reason'):
            head += f"  ({row['reason']})"
        lines.append(head)
        lines.append(f"  store {row['store']}")
        if row.get('fetched_at'):
            lines.append(f"  fetched {row['fetched_at']} age {row['age_seconds']}s")
        for w in row.get('windows', []):
            lines.append(f"  {w['limit']:<16} remaining {_pct(w['remaining_fraction']):<5} resets {w['reset_at']}  {w['state']}")
        last = row.get('last_good')
        if last:
            lines.append(f"  last good {last['fetched_at']} age {last['age_seconds']}s (not current)")
            for w in last['windows']:
                lines.append(f"    {w['limit']:<16} remaining {_pct(w['remaining_fraction']):<5} resets {w['reset_at']}")
        if row.get('evidence'):
            lines.append(f"  evidence: {row['evidence']} ({row.get('evidence_at')})")
    gaps = {k: v for k, v in (report.get('coverage') or {}).items() if v}
    if gaps:
        lines.append('coverage gaps: ' + json.dumps(gaps, sort_keys=True))
    return '\n'.join(lines)


def cmd_engine(args) -> int:
    report = accounts(args.home) if args.engine_command == 'accounts' else status(args.home)
    if args.json or args.engine_command == 'accounts':
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print(render(report))
    return 0 if report['state'] == 'FRESH' else 3


def _explain_status(home):
    """status() for shadow explain: a fresh site with no registry degrades to an
    empty UNKNOWN inventory, which decide() holds honestly, instead of raising
    'engine account registry unavailable'. The strict status/accounts commands
    keep raising; only this read-only shadow view tolerates the missing file."""
    try:
        return status(home)
    except Exception:
        return {'state': 'UNKNOWN', 'observed_at': _iso(time.time() * 1000),
                'ttl_seconds': REPORT_TTL_MS // 1000, 'accounts': {}, 'coverage': {}}

def cmd_explain(args) -> int:
    """Shadow policy decision for a role. No launcher or runtime change."""
    from pathlib import Path
    from .state_files import read_json as _load_json
    live = _explain_status(args.home)
    allowlist = {}
    shadow_source = 'registry fallback (no valid engine/policy.json)'
    policy_path = Path(args.home) / 'engine' / 'policy.json'
    if policy_path.is_file() and not policy_path.is_symlink():
        try:
            raw = _load_json(policy_path)
            if isinstance(raw, dict):
                for role, routes in raw.items():
                    if isinstance(role, str) and isinstance(routes, list):
                        clean = []
                        for r in routes:
                            if isinstance(r, dict) and isinstance(r.get('provider'), str) and isinstance(r.get('alias'), str):
                                clean.append({
                                    'provider': r['provider'],
                                    'alias': r['alias'],
                                    'model': r.get('model', f"{r['provider']}/auto"),
                                    'effort': r.get('effort', 'high'),
                                    'runner': r.get('runner', 'omp'),
                                })
                        if clean:
                            allowlist[role] = clean
                            shadow_source = 'engine/policy.json'
        except Exception:
            pass
    if not allowlist:
        # No valid policy file (missing, unparseable, or no usable routes):
        # fall back to every configured account in registry order. A missing
        # registry (fresh site) leaves the allowlist empty: decide() then
        # holds honestly instead of raising. A valid policy file always wins;
        # the fallback is only the standing default.
        try:
            _, registry = boundary.load_registry(Path(args.home))
        except Exception:
            registry = {}
        default_routes = []
        for alias, entry in registry.items():
            if entry['state'] == 'configured':
                default_routes.append({'provider': entry['provider'], 'alias': alias, 'model': f"{entry['provider']}/auto", 'effort': 'high', 'runner': 'omp'})
        if default_routes:
            allowlist = {args.role: default_routes, 'default': default_routes}
    target_role = args.role if args.role in allowlist else ('default' if 'default' in allowlist else next(iter(allowlist), args.role))
    effective_allowlist = {target_role: allowlist.get(target_role, allowlist.get('default', []))}
    # Shadow uses policy.decide defaults (reserve_pct=0.15); the live router passes each
    # route candidate's reserve_pct from engine/routes.json. Name both so a shadow queue
    # is never read as the router's route verdict.
    shadow_reserve_pct = 0.15
    result = policy.decide(role=target_role, status=live, allowlist=effective_allowlist, current_route=None, now_ms=None, reservations=None, reserve_pct=shadow_reserve_pct)
    shadow_note = (f"shadow policy (not the live router): allowlist from {shadow_source}; "
                   f"reserve_pct={shadow_reserve_pct:.0%} (policy default; live routes.json candidates carry their own reserve_pct)")
    if args.json:
        print(json.dumps({'role': target_role, 'shadow': True, 'reserve_pct': shadow_reserve_pct, 'allowlist_source': shadow_source, 'status_state': live.get('state'), 'decision': result, 'live': live}, indent=2, sort_keys=True))
    else:
        print(shadow_note)
        print(policy.explain(role=target_role, status=live, allowlist=effective_allowlist, current_route=None, reserve_pct=shadow_reserve_pct))
        # Also show per-account shadow health for quick diagnosis
        print('\n-- live status --')
        print(render(live))
    # explain never claims delivery; 0 is shadow ok, 3 when queue/hold
    return 0 if result.get('decision') in ('stay', 'select') else 3


def register(sub):
    engine = sub.add_parser('engine', help='Read-only subscription account inventory and quota dashboard').add_subparsers(dest='engine_command', required=True)
    p = engine.add_parser('accounts', help='Registered accounts and credential state (no provider reads)')
    p.add_argument('--json', action='store_true'); p.set_defaults(func=cmd_engine)
    p = engine.add_parser('status', help='Per-account quota windows with provider freshness')
    p.add_argument('--json', action='store_true'); p.set_defaults(func=cmd_engine)
    p = engine.add_parser('explain', help='Shadow admission decision for a role (no launcher change)')
    p.add_argument('role', nargs='?', default='default', help='role whose allowlist to evaluate')
    p.add_argument('--json', action='store_true'); p.set_defaults(func=cmd_explain)
    from . import engine_router
    engine_router.register(engine)
