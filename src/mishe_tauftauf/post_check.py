"""Private fail-closed publication preflight. Never modifies feed or task state.

Merton 1942 CUDOS vocabulary (Robert K. Merton "The Normative Structure of Science" 1942,
Panarchy transcription https://www.panarchy.org/merton/science.html — ~9,600 words, 22 footnotes):
  universalism → impersonal criteria (not role) — "truth-claims ... subjected to preestablished
    impersonal criteria: consonant with observation and with previously confirmed knowledge ...
    not to depend on personal or social attributes" (Universalism, paras. 1–3; Objectivity precludes particularism)
  communism → communal evidence (not private hash) — "findings ... assigned to the community ... Secrecy
    is the antithesis ... full and open communication its enactment" (Communism, paras. 1–4; CUDOS mnemonic is later, not Merton's heading)
  disinterestedness → policing by compeers (not sincerity) — "not altruism ... distinctive pattern of
    institutional control ... on pain of sanctions ... accountability ... to ... compeers ... rigorous policing"
    (Disinterestedness, paras. 1–4)
  organized skepticism → suspension until verification (not prose readability) — "temporary suspension of
    judgment and detached scrutiny ... methodological and institutional mandate" (Organized skepticism, paras. 1–3)
C2PA Ch.1 box p.2 SHOULD NOT provide value judgments still bounds provenance: cleared binding is not truth.
This vocabulary does not gate seed yield/wall.write in this commit; it makes communism/universalism/
disinterestedness/organized-skepticism checkable per publication.
"""
from __future__ import annotations
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import selectors
import signal
import time
import tempfile
import shutil
import importlib.util
from typing import Final
from .pitfall_questions import VERSION, questions

MAX_BYTES = 2_000_000
WORKER_STDERR_TAIL = 600
"""Bytes of a failed worker's stderr kept in the raised error message."""

MERTON_NORMS: Final[tuple[str, ...]] = ("universalism", "communism", "disinterestedness", "organized-skepticism")
"""Four institutional norms per Merton 1942 sections Universalism/Communism/Disinterestedness/Organized skepticism (CUDOS is later mnemonic). SHOULD NOT provide value judgments (C2PA Ch.1 box p.2) still bounds."""

SKEPTICISM_STATES: Final[tuple[str, ...]] = ("suspended", "cleared", "refused", "unknown")
"""Organized-skepticism lifecycle: suspended = temporary suspension until compeer verification, cleared/refused = verdict, unknown = no compeer check ran (Merton temporary suspension + docs/publication-checks.md:17-19 bootstrap unknown)."""

COMMUNAL_BOUNDARY_DOC: Final[str] = "outcome_publication._contained_location / eligible_evidence_path; gitignored SITE (.mishe-tauftauf/) is private — Secrecy is the antithesis; full and open communication its enactment (Merton Communism)"
"""Communism boundary doc: communal = reader can fetch from public repo or stable https URL; private-site = under .mishe-tauftauf/ (gitignored)."""


class CorrectionRequired(ValueError):
    def __init__(self, report):
        self.report = report
        self.report_path = Path(report['report_path'])
        super().__init__('publication correction required; private report: ' + str(self.report_path))


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _save(path, report):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix='.draft-')
    try:
        with os.fdopen(fd, 'w') as stream:
            stream.write(_json(report) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def _is_structured_state(value):
    """True when a decoded JSON value is substantial state, not a prose literal.

    Trivial literals — empty or small flat lists, one-key dicts, coordinates,
    pid lists — are natural in readable prose and are not refused. Structured
    state has breadth (many keys/elements), depth (a non-empty dict or list
    nested inside), or both, and belongs in referenced evidence rather than
    the shared text surface.
    """
    if isinstance(value, dict):
        if len(value) >= 3:
            return True
        return any(isinstance(v, (dict, list)) and v for v in value.values())
    if isinstance(value, list):
        if len(value) >= 4:
            return True
        return any(isinstance(v, (dict, list)) and v for v in value)
    return False


def _deterministic(body):
    failures = []
    decoder = json.JSONDecoder()
    # Decode at every possible object/list start, including prose and fences.
    # No presentation wrapper authorizes structured state on the shared text
    # surface. A `[` right after an identifier character or a closing bracket
    # is source syntax (argv[0], rows[i - 1]), not the start of a JSON literal,
    # so it cannot begin structured data. This keeps embedded Python and shell
    # text like tracebacks from being refused as state dumps. Trivial literals
    # (empty/small flat lists, one-key dicts) are prose, not state; only
    # substantial structured state — breadth, depth or nesting — is refused.
    for match in re.finditer(r'(?<![\w\]])[\[{]', body):
        try:
            value, length = decoder.raw_decode(body[match.start():])
        except (ValueError, TypeError):
            continue
        if isinstance(value, (dict, list)) and _is_structured_state(value):
            failures.append({'id': 'D01', 'verdict': 'suspicious', 'reason': 'Structured JSON belongs in referenced evidence.', 'offending_text': body[match.start():match.start()+length], 'evidence': []})
            break
    text = re.sub(r'\b[0-9a-fA-F]{32,64}\b', '', body)
    text = re.sub(r'\b(?:Evidence|record|hash|sha256|fingerprint)\b', '', text, flags=re.I)
    if not re.search(r'[A-Za-z]{3}', text):
        failures.append({'id':'D02','verdict':'suspicious','reason':'Explain the event and evidence in readable prose.', 'offending_text':body,'evidence':[]})
    return failures


class WorkerFailed(subprocess.CalledProcessError):
    """A non-zero worker that keeps its stderr tail in the message.

    ``subprocess.CalledProcessError.__str__`` drops ``stderr``, so callers that
    record ``str(exc)`` rendered every reviewer crash as an opaque
    "returned non-zero exit status 1" with no cause. The captured tail names the
    real failure (a provider error, an import crash) without unbounded text.
    """

    def __init__(self, returncode, cmd, stderr_tail):
        super().__init__(returncode, cmd)
        self.stderr_tail = stderr_tail

    def __str__(self):
        base = super().__str__()
        return f"{base} stderr tail: {self.stderr_tail!r}" if self.stderr_tail else base


def _worker(command, encoded, timeout):
    # Disk-backed input avoids stdin pipe deadlock; output is capped while running.
    with tempfile.TemporaryFile() as incoming:
        incoming.write(encoded)
        incoming.seek(0)
        proc = subprocess.Popen(command, stdin=incoming, stdout=subprocess.PIPE, stderr=subprocess.PIPE, shell=False, start_new_session=True)
        output = bytearray()
        errors = bytearray()
        total = 0
        deadline = time.monotonic() + timeout
        try:
            with selectors.DefaultSelector() as ready:
                ready.register(proc.stdout, selectors.EVENT_READ)
                ready.register(proc.stderr, selectors.EVENT_READ)
                while ready.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise subprocess.TimeoutExpired(command, timeout)
                    for key, _ in ready.select(min(remaining, 0.2)):
                        chunk = os.read(key.fileobj.fileno(), 65536)
                        if not chunk:
                            ready.unregister(key.fileobj)
                            continue
                        total += len(chunk)
                        if total > MAX_BYTES:
                            raise ValueError('worker exceeds combined output byte budget')
                        if key.fileobj is proc.stdout:
                            output.extend(chunk)
                        else:
                            errors.extend(chunk)
                            if len(errors) > WORKER_STDERR_TAIL:
                                del errors[:-WORKER_STDERR_TAIL]
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                code = proc.wait(timeout=remaining)
                if code:
                    tail = bytes(errors).decode('utf-8', 'replace').strip()
                    raise WorkerFailed(code, command, tail)
            return bytes(output)
        finally:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.wait()
            proc.stdout.close()
            proc.stderr.close()


def _file_identity(path):
    path = Path(path).resolve()
    stat = path.stat()
    result = {'path':str(path),'device':stat.st_dev,'inode':stat.st_ino,'size':stat.st_size,'mtime_ns':stat.st_mtime_ns,'ctime_ns':stat.st_ctime_ns}
    if path.is_file() and stat.st_size <= 16_000_000:
        result['sha256'] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def _checker_identity(raw):
    identities = [_file_identity(__file__), _file_identity(Path(__file__).with_name('pitfall_questions.py'))]
    if raw is None:
        return identities
    try:
        config = json.loads(raw)
        command = config.get('command', [])
        if not isinstance(command, list):
            return identities
        for index, arg in enumerate(command):
            if not isinstance(arg, str):
                continue
            candidate = shutil.which(arg) if index == 0 else arg
            if candidate and Path(candidate).exists():
                path = Path(candidate)
                if path.is_dir():
                    # Checkpoint trees use metadata manifests, not a multi-GB rehash
                    # on every post. The pinned worker hashes weights when invoked.
                    identities.extend(_file_identity(p) for p in sorted(path.rglob('*')) if p.is_file())
                else:
                    identities.append(_file_identity(path))
            if index and command[index-1] == '-m':
                spec = importlib.util.find_spec(arg)
                if spec and spec.origin and Path(spec.origin).is_file():
                    identities.append(_file_identity(spec.origin))
    except (OSError, ValueError, TypeError, AttributeError, ImportError) as exc:
        identities.append({'unavailable':str(exc)})
    return identities


def review(home, source, body, context=None, stage='post'):
    home = Path(home)
    bank = questions(stage)
    config_path = home / 'publication-check.json'
    raw = config_path.read_bytes() if config_path.exists() else None
    inputs = {'version': VERSION, 'checker_identity':_checker_identity(raw), 'source':source,'body':body,'context':context or {},'stage':stage,'questions':bank,'config':raw.decode('utf-8', errors='replace') if raw is not None else None}
    digest = hashlib.sha256(_json(inputs).encode()).hexdigest()
    path = home / 'post-checks' / (digest + '.json')
    report = {'version':1,'input_hash':digest,'source':source,'body':body,'context':context or {},'stage':stage,'report_path':str(path),'results':_deterministic(body),'semantic_status':'untested','clear':False}
    # Exact input cache binds config, gate/bank and worker file identity. Unknown is retried.
    if path.exists():
        cached = json.loads(path.read_text())
        if cached.get('input_hash') == digest and cached.get('status') in {'clear','suspicious'}:
            return cached
    if raw is not None and not report['results']:
        try:
            config = json.loads(raw)
            command = config['command']
            timeout = config.get('timeout_seconds', 30)
            if not isinstance(command,list) or not command or not all(isinstance(x,str) and x for x in command):
                raise ValueError('command must be a nonempty argv list')
            if isinstance(timeout,bool) or not isinstance(timeout,(int,float)) or not math.isfinite(timeout) or not 0 < timeout <= 300:
                raise ValueError('timeout_seconds must be finite and in (0, 300]')
            request = {k:v for k,v in inputs.items() if k != 'config'}
            scoped = inputs['context'].get('question_episodes') if isinstance(inputs['context'], dict) else None
            if scoped is not None:
                if not isinstance(scoped, dict) or any(not isinstance(scoped.get(q['id']), dict) for q in bank):
                    raise ValueError('missing or invalid complete question episode')
                # Full input still owns the cache/report identity. The transport
                # omits duplicated audit views, never question evidence or text.
                request['context'] = {'question_episodes': {q['id']: scoped[q['id']] for q in bank}}
                request['audit_reference'] = {'path': str(path), 'input_hash': digest,
                    'binding': 'input_hash binds exact full draft/context, checker identity and configuration; full audit retained privately'}
            request['input_hash'] = digest
            request['deadline_seconds'] = timeout
            encoded = _json(request).encode()
            if len(encoded) > MAX_BYTES:
                raise ValueError('episode exceeds input byte budget')
            report['worker_input_bytes'] = len(encoded)
            # A crash or unavailable reviewer must leave the original full draft
            # and evidence durable before the external process starts.
            _save(path, report)
            output = _worker(command, encoded, timeout)
            answer = json.loads(output)
            if not isinstance(answer, dict):
                raise ValueError('worker response must be an object')
            if answer.get('version') != 1 or answer.get('input_hash') != digest:
                raise ValueError('worker protocol/input hash mismatch')
            rows = answer['results']
            if not isinstance(rows,list) or not all(isinstance(r,dict) for r in rows) or len(rows)!=len(bank) or {r['id'] for r in rows}!={q['id'] for q in bank}:
                raise ValueError('worker skipped or duplicated questions')
            for row in rows:
                if row.get('verdict') not in {'clear','suspicious','unknown'} or not isinstance(row.get('evidence'),list) or not isinstance(row.get('reason'),str):
                    raise ValueError('invalid typed verdict')
            report['results'].extend(rows)
            report['semantic_status'] = 'suspicious' if any(r['verdict']=='suspicious' for r in rows) else 'unknown' if any(r['verdict']=='unknown' for r in rows) else 'clear'
            report['worker_metadata'] = answer.get('model', {})
        except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
            report['semantic_status'] = 'unknown'
            report['error'] = str(exc)
    report['status'] = 'suspicious' if any(r['verdict']=='suspicious' for r in report['results']) else 'unknown' if report['semantic_status']=='unknown' else 'clear'
    report['clear'] = report['status']=='clear'
    report['untested_questions'] = [q['id'] for q in bank if q['id'] not in {r['id'] for r in report['results']}]
    report['required_correction'] = 'Correct flagged questions; supply missing evidence or retry the exact unavailable checker. Resubmit without repeating prior external effects.' if not report['clear'] else None
    _save(path, report)
    return report


def require(home, source, body, context=None, stage='post'):
    report = review(home, source, body, context=context, stage=stage)
    if not report['clear']:
        raise CorrectionRequired(report)
    return report


def require_prose(home, source, body):
    """Keep chat readable without running a semantic publication gate."""
    failures = _deterministic(body)
    if not failures:
        return
    digest = hashlib.sha256(_json({"source":source,"body":body,"stage":"prose"}).encode()).hexdigest()
    path = Path(home) / "post-checks" / (digest + ".json")
    report = {"version":1, "input_hash":digest, "source":source, "body":body,
              "stage":"prose", "report_path":str(path), "results":failures,
              "semantic_status":"not a publication gate", "clear":False,
              "status":"suspicious", "required_correction":"Keep structured state in referenced evidence and explain the event in prose."}
    _save(path, report)
    raise CorrectionRequired(report)


def merton_norm_is_valid(norm: object) -> bool:
    """Whether norm is a Merton 1942 norm — membership in MERTON_NORMS (universalism/communism/disinterestedness/organized-skepticism)."""
    return isinstance(norm, str) and norm in MERTON_NORMS


def skepticism_state_is_valid(state: object) -> bool:
    """Whether state is an organized-skepticism lifecycle member — membership in SKEPTICISM_STATES (suspended/cleared/refused/unknown)."""
    return isinstance(state, str) and state in SKEPTICISM_STATES


def publication_skepticism_state(*, has_checker: bool, deterministic_failures: list[dict], semantic_results: list[dict] | None) -> str:
    """Map deterministic + semantic verdicts to skepticism state — Merton temporary suspension + bootstrap unknown.

    D01/D02 suspensions → "suspended", configured clear → "cleared", suspicious → "refused",
    no/semantic-unknown/unavailable → "unknown" per docs/publication-checks.md:17-19.
    """
    if deterministic_failures:
        return "suspended"
    if not has_checker:
        return "unknown"
    if semantic_results is None:
        return "unknown"
    has_suspicious = any(isinstance(r, dict) and r.get("verdict") == "suspicious" for r in semantic_results)
    if has_suspicious:
        return "refused"
    has_unknown = any(isinstance(r, dict) and r.get("verdict") == "unknown" for r in semantic_results)
    if has_unknown:
        return "unknown"
    if semantic_results and all(isinstance(r, dict) and r.get("verdict") == "clear" for r in semantic_results):
        return "cleared"
    return "unknown"


def is_communal_evidence_path(path: str) -> bool:
    """Whether path is communal (public) vs private-site — pure analogue of eligible_evidence_path.

    True for public repo paths like "docs/mesh.md"; False for private SITE paths like ".mishe-tauftauf/artifacts/private.md".
    Merton communism: "Secrecy is the antithesis; full and open communication its enactment."
    """
    if not isinstance(path, str) or not path:
        return False
    if ".mishe-tauftauf" in path:
        return False
    if path[:7] == "http://" or path[:8] == "https://":
        return True
    return True


def disinterestedness_is_effectual(*, has_independent_checker: bool, verdict_source_is_author: bool) -> bool:
    """Whether disinterestedness is effectual — Merton 1942 Disinterestedness: institutional control via compeers.

    Effectual only when a compeer-class checker independent of the author produced the verdict
    ("accountability ... to ... compeers" + "rigorous policing ... on pain of sanctions").
    Author sincerity alone is not evidence.
    """
    return bool(has_independent_checker and not verdict_source_is_author)
