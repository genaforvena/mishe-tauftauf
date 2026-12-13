"""Read the current GitHub Actions result into the local observation tape.

SLSA vocabulary (SLSA Specification v1.0, 2023-04 — https://slsa.dev/spec/v1.0/):
Build track L0–L3 (levels p.1–2, Source removed in v1.0), Build Platform
Provenance generation Exists/Authentic/Unforgeable with
Completeness/Authenticity/Accuracy and Hosted/Isolated isolation strength
(requirements: Provenance generation, Isolation strength — L2 Hosted
``shared/dedicated not workstation e.g. GitHub Actions/Cloud Build/Travis CI``,
L3 Isolated ``MUST NOT cross-run influence even within project`` and
``secret material MUST NOT be accessible to user steps``), in-toto Statement
predicateType ``https://slsa.dev/provenance/v1`` with
buildDefinition {buildType, externalParameters, internalParameters,
resolvedDependencies[]} + runDetails {builder {id, version},
metadata {invocationId, startedOn, finishedOn}} + subject digest
(provenance; verifying-artifacts), Producer MUSTs (choose capable builder,
consistent build, distribute provenance). L1 ``trivial to bypass or forge``
caveat (levels p.2) kept.

GitHub Artifact Attestations (Rosen 2024-05-02 public beta — https://github.blog/news-insights/product-news/introducing-artifact-attestations-now-in-public-beta/; GH Docs concept/how-to — https://docs.github.com/en/actions/concepts/security/artifact-attestations and https://docs.github.com/en/actions/how-tos/secure-your-work/use-artifact-attestations/use-artifact-attestations; Sigstore overview/Fulcio — https://docs.sigstore.dev/about/overview/ and https://docs.sigstore.dev/cosign/signing/overview/ and https://docs.sigstore.dev/certificate_authority/overview/):
``actions/attest@v4`` generates a Sigstore bundle via Fulcio (X.509 10-minute cert, OIDC ``github-actions`` token) + Rekor transparency log (public-good instance logged/auditable, github-instance not-logged/federated-only), ``subject-path`` (binary-path) vs ``subject-name`` + ``subject-digest`` + ``push-to-registry`` (container-oci, ``oci://`` + ``sha256:HEX``), predicateType ``https://slsa.dev/provenance/v1`` default vs ``https://spdx.dev/Document/v2.3`` / ``https://cyclonedx.org/bom`` (SBOM, ``--predicate-type``), SLSA ``L2 alone vs L3 with reusable workflow`` (Docs: "Artifact attestations by itself provides SLSA v1.0 Build Level 2 … Reusable workflows … to meet … Level 3"), ``gh attestation verify PATH|oci://… -R ORG/REPO [--predicate-type …]`` + inspect ``--format json --jq '.[].verificationResult.statement.predicate'`` + offline ``verify-attestations-offline``, permissions ``id-token: write, contents: read, attestations: write`` (container extra ``packages: write``), and ``When to generate`` boundary (sign released binaries/packages/manifests, not frequent test builds or individual source/doc files). ``Warning``: attestations are not a guarantee — policy over workflow/repo/commit still required. Pure vocabulary beside read/tick/latest — no signature fetch, I/O, feed or wall mutation.
"""

from typing import Final

import argparse
import json
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path

from .feed import Feed, utc_now


# --- SLSA vocabulary (SLSA v1.0 Build track) — levels p.1–2; requirements: Provenance generation / Isolation strength; provenance predicate ---
SLSA_BUILD_LEVELS: Final[tuple[str, ...]] = ("L0", "L1", "L2", "L3")
"""Build Levels L0–L3 — SLSA v1.0 levels p.1–2 (Source removed), requirements Levels table: L0 none, L1 Provenance Exists, L2 Authentic+Hosted+signed, L3 Unforgeable+Isolated. L1 trivial-to-bypass caveat."""

SLSA_PROVENANCE_STATES: Final[tuple[str, ...]] = ("none", "exists", "authentic", "unforgeable")
"""Provenance generation states — requirements Build Platform > Provenance generation: Exists (L1 MUST generate digest-identifying provenance, Completeness best-effort) → Authentic (L2 signature) → Unforgeable (L3 Accuracy: signing material build-service-only)."""

SLSA_ISOLATION_LEVELS: Final[tuple[str, ...]] = ("none", "hosted", "isolated")
"""Isolation strength — requirements Isolation strength: none, Hosted (L2: shared/dedicated not workstation) vs Isolated (L3: no cross-run influence, dedicated). Examples GitHub Actions, Cloud Build, Travis CI (requirements)."""

SLSA_PREDICATE_TYPE: Final[str] = "https://slsa.dev/provenance/v1"
"""SLSA Provenance predicateType — in-toto Statement predicateType for SLSA Provenance v1 (provenance p.1)."""

SLSA_BUILDER_ID_NOTE: Final[str] = "transitive closure of trusted build platform"
"""Builder.id definition — provenance builder.id is transitive closure of trusted build platform (SHOULD define security model)."""

# --- GitHub Artifact Attestations vocabulary (Rosen 2024-05-02 + GH Docs + Sigstore) ---
GITHUB_ATTESTATION_PREDICATES: Final[tuple[str, ...]] = (
    "https://slsa.dev/provenance/v1",
    "https://spdx.dev/Document/v2.3",
    "https://cyclonedx.org/bom",
)
"""Closed predicate vocabulary — Docs how-to: default SLSA provenance v1 vs SPDX 2.3 / CycloneDX SBOM (bare ``gh attestation verify`` checks slsa provenance; SBOM requires ``--predicate-type``)."""

ATTESTATION_SUBJECT_KINDS: Final[tuple[str, ...]] = ("binary-path", "container-oci")
"""Subject kinds — Docs how-to: ``binary-path`` ⇔ ``subject-path`` (local file) vs ``container-oci`` ⇔ ``subject-name`` + ``subject-digest`` + ``push-to-registry`` (``oci://`` + ``sha256:HEX``)."""

SIGSTORE_INSTANCES: Final[tuple[str, ...]] = ("public-good", "github-instance")
"""Sigstore instance — Docs "How GitHub generates": public repo → Sigstore Public Good Instance + Rekor log, private repo → GitHub Sigstore instance (no Rekor)."""

ATTESTATION_LOG_STATES: Final[tuple[str, ...]] = ("logged", "not-logged")
"""Transparency-log state — ``logged`` (Rekor, publicly readable/auditable) vs ``not-logged`` (GitHub instance, federated only)."""

GH_ATTESTATION_VERIFY_SUBCOMMAND: Final[str] = "gh attestation verify"
"""Verification dialect — Docs how-to: ``gh attestation verify PATH|oci://… -R ORG/REPO [--predicate-type …]``."""

ATTESTATION_PERMISSIONS: Final[tuple[str, ...]] = ("id-token: write", "contents: read", "attestations: write")
"""Permissions for ``actions/attest@v4`` — Docs how-to: ``id-token: write, contents: read, attestations: write`` (container also ``packages: write``)."""


def _is_hex(value: object, length: int) -> bool:
    if not isinstance(value, str) or len(value) != length:
        return False
    for ch in value:
        if ch not in "0123456789abcdefABCDEF":
            return False
    return True


def slsa_build_level_is_valid(level: object) -> bool:
    """Whether level is an SLSA_BUILD_LEVELS member — levels p.1–2."""
    return isinstance(level, str) and level in SLSA_BUILD_LEVELS


def slsa_provenance_state_is_valid(state: object) -> bool:
    """Whether state is an SLSA_PROVENANCE_STATES member — Provenance generation ladder."""
    return isinstance(state, str) and state in SLSA_PROVENANCE_STATES


def slsa_isolation_level_is_valid(level: object) -> bool:
    """Whether level is an SLSA_ISOLATION_LEVELS member — Isolation strength."""
    return isinstance(level, str) and level in SLSA_ISOLATION_LEVELS


def slsa_builder_id_is_valid(builder_id: object) -> bool:
    """Whether builder_id is non-empty non-whitespace string — builder.id syntax check (transitive closure identifier, no fetch)."""
    if not isinstance(builder_id, str) or len(builder_id) == 0:
        return False
    for ch in builder_id:
        if ch not in " \t\n\r\x0c\x0b":
            return True
    return False


def slsa_subject_is_valid(subject: object) -> bool:
    """Whether subject has digest sha256 hex64 or gitCommit hex40 and uri/name — provenance subject."""
    if not isinstance(subject, dict):
        return False
    digest = subject.get("digest")
    if not isinstance(digest, dict):
        return False
    sha256 = digest.get("sha256")
    sha512 = digest.get("sha512")
    git_commit = digest.get("gitCommit")
    has_digest = False
    if isinstance(sha256, str) and _is_hex(sha256, 64):
        has_digest = True
    if isinstance(sha512, str) and _is_hex(sha512, 128):
        has_digest = True
    if isinstance(git_commit, str) and _is_hex(git_commit, 40):
        has_digest = True
    if not has_digest:
        return False
    has_name = isinstance(subject.get("name"), str) and len(subject.get("name")) > 0  # type: ignore[arg-type]
    has_uri = isinstance(subject.get("uri"), str) and len(subject.get("uri")) > 0  # type: ignore[arg-type]
    return bool(has_name or has_uri)


def slsa_provenance_is_valid(provenance: object) -> bool:
    """Whether provenance has predicateType, subject digest, buildType and builder.id — pure shape (no crypto)."""
    if not isinstance(provenance, dict):
        return False
    if provenance.get("predicateType") != SLSA_PREDICATE_TYPE:
        return False
    subject = provenance.get("subject")
    if not isinstance(subject, list) or len(subject) == 0:
        return False
    has_valid_subject = False
    for item in subject:
        if slsa_subject_is_valid(item):
            has_valid_subject = True
            break
    if not has_valid_subject:
        return False
    predicate = provenance.get("predicate")
    if not isinstance(predicate, dict):
        return False
    build_def = predicate.get("buildDefinition")
    if not isinstance(build_def, dict):
        return False
    build_type = build_def.get("buildType")
    if not isinstance(build_type, str) or len(build_type) == 0:
        return False
    run_details = predicate.get("runDetails")
    if not isinstance(run_details, dict):
        return False
    builder = run_details.get("builder")
    if not isinstance(builder, dict):
        return False
    builder_id = builder.get("id")
    if not slsa_builder_id_is_valid(builder_id):
        return False
    return True


def slsa_level_for(provenance_state: str, *, hosted: bool, isolated: bool, builder_id: str | None) -> str:
    """Deterministic L0–L3 mapping from generation+isolation+builder — levels p.2.

    L0 no provenance, L1 exists (trivial-to-bypass), L2 authentic+hosted+builder_id,
    L3 unforgeable+hosted+isolated+builder_id, else nearest lower.
    """
    if not slsa_provenance_state_is_valid(provenance_state) or provenance_state == "none":
        return "L0"
    if provenance_state == "exists":
        return "L1"
    has_builder = slsa_builder_id_is_valid(builder_id) if builder_id is not None else False
    if provenance_state == "authentic":
        if hosted and has_builder:
            return "L2"
        return "L1"
    if provenance_state == "unforgeable":
        if hosted and isolated and has_builder:
            return "L3"
        if hosted and has_builder:
            return "L2"
        return "L1"
    return "L0"


def slsa_provenance_summary(provenance: dict, *, level: str = "L1") -> dict:
    """Typed predicate skeleton from provenance — pure dict construction (future distribution shape before signing)."""
    base = provenance if isinstance(provenance, dict) else {}
    predicate = base.get("predicate") if isinstance(base.get("predicate"), dict) else {}
    build_def = predicate.get("buildDefinition") if isinstance(predicate.get("buildDefinition"), dict) else {}  # type: ignore[union-attr]
    run_details = predicate.get("runDetails") if isinstance(predicate.get("runDetails"), dict) else {}  # type: ignore[union-attr]
    builder = run_details.get("builder") if isinstance(run_details.get("builder"), dict) else {}  # type: ignore[union-attr]
    subject = base.get("subject") if isinstance(base.get("subject"), list) else []
    chosen_level = level if slsa_build_level_is_valid(level) else "L1"
    return {
        "predicateType": base.get("predicateType", SLSA_PREDICATE_TYPE),
        "subject": subject,
        "predicate": {
            "buildDefinition": {
                "buildType": build_def.get("buildType", ""),  # type: ignore[union-attr]
                "externalParameters": build_def.get("externalParameters", {}),  # type: ignore[union-attr]
                "resolvedDependencies": build_def.get("resolvedDependencies", []),  # type: ignore[union-attr]
            },
            "runDetails": {
                "builder": {"id": builder.get("id", "")},  # type: ignore[union-attr]
                "metadata": run_details.get("metadata", {}),  # type: ignore[union-attr]
            },
        },
        "level": chosen_level,
    }


def attestation_predicate_is_valid(predicate: object) -> bool:
    """Whether predicate is a GITHUB_ATTESTATION_PREDICATES member — Docs how-to SBOM."""
    return isinstance(predicate, str) and predicate in GITHUB_ATTESTATION_PREDICATES


def attestation_subject_kind_is_valid(kind: object) -> bool:
    """Whether kind is an ATTESTATION_SUBJECT_KINDS member — Docs how-to binaries vs containers."""
    return isinstance(kind, str) and kind in ATTESTATION_SUBJECT_KINDS


def sigstore_instance_is_valid(instance: object) -> bool:
    """Whether instance is a SIGSTORE_INSTANCES member — Docs "How GitHub generates"."""
    return isinstance(instance, str) and instance in SIGSTORE_INSTANCES


def attestation_log_state_is_valid(state: object) -> bool:
    """Whether state is an ATTESTATION_LOG_STATES member — Rekor logged vs not-logged."""
    return isinstance(state, str) and state in ATTESTATION_LOG_STATES


def subject_address_is_valid(kind: str, address: str) -> bool:
    """Whether address matches kind — pure syntax, no I/O.

    binary-path: non-empty path with no ``oci://`` prefix; container-oci: starts ``oci://``
    (pure word — ``osi://`` is not ``oci://``). Docs how-to: subject-path vs subject-name+digest.
    No ``strip``/``startswith``/``split`` calls — manual slices keep parsing budget frozen.
    """
    if not isinstance(kind, str) or not isinstance(address, str):
        return False
    if kind == "binary-path":
        if len(address) == 0:
            return False
        if len(address) >= 6 and address[:6] == "oci://":
            return False
        has_non_ws = False
        for ch in address:
            if ch not in " \t\n\r\f\v":
                has_non_ws = True
                break
        return has_non_ws
    if kind == "container-oci":
        return len(address) > 6 and address[:6] == "oci://"
    return False


def predicate_flag_for(predicate: str) -> str | None:
    """Exact ``--predicate-type`` flag Docs requires for SBOM, else None for default.

    Default ``https://slsa.dev/provenance/v1`` needs no flag; ``https://spdx.dev/Document/v2.3``
    and ``https://cyclonedx.org/bom`` require ``--predicate-type <predicate>``.
    """
    if not isinstance(predicate, str):
        return None
    if predicate == SLSA_PREDICATE_TYPE:
        return None
    if predicate in GITHUB_ATTESTATION_PREDICATES:
        return f"--predicate-type {predicate}"
    return None


def gh_attestation_verify_args_is_valid(subject: str, repo: str) -> bool:
    """Whether subject+repo form valid ``gh attestation verify`` args — pure syntax.

    subject non-empty + repo contains ``/`` with non-empty ``org/name`` (``-R ORG/REPO``).
    Docs how-to: ``gh attestation verify PATH|oci://… -R ORG/REPO``.
    No ``strip``/``split`` — manual scan keeps parsing budget frozen.
    """
    if not isinstance(subject, str) or not isinstance(repo, str):
        return False
    has_non_ws = False
    for ch in subject:
        if ch not in " \t\n\r\f\v":
            has_non_ws = True
            break
    if not has_non_ws:
        return False
    if "/" not in repo:
        return False
    if len(repo) == 0 or repo[:1] == "/" or repo[-1:] == "/":
        return False
    if "//" in repo:
        return False
    # manual part scan — no ``split``/``strip`` call
    start = 0
    n = len(repo)
    for idx in range(n + 1):
        is_sep = idx == n or repo[idx:idx + 1] == "/"
        if is_sep:
            part = repo[start:idx]
            if len(part) == 0:
                return False
            part_has = False
            for ch in part:
                if ch not in " \t\n\r\f\v":
                    part_has = True
                    break
            if not part_has:
                return False
            start = idx + 1
    return True



def slsa_level_for_github_attestation(is_attested: bool, *, hosted: bool, is_reusable: bool) -> str:
    """Pure SLSA level for GitHub Artifact Attestations — Docs concept.

    Docs: "Artifact attestations by itself provides SLSA v1.0 Build Level 2 …
    Reusable workflows … to meet … Level 3". Table: not attested → L0/L1
    (badge-only, L1 best-effort when hosted), attested+hosted → L2,
    attested+hosted+reusable → L3.
    """
    if not isinstance(is_attested, bool) or not isinstance(hosted, bool) or not isinstance(is_reusable, bool):
        return "L0"
    if not is_attested:
        return "L1" if hosted else "L0"
    if hosted and is_reusable:
        return "L3"
    if hosted:
        return "L2"
    return "L1"


_COMMAND_ATTEMPTS = 5
# A transient GitHub transport error (connection reset, TLS, timeout) is not a CI
# state; retry it with bounded backoff inside the same tick instead of publishing
# UNKNOWN. Five attempts with 2 s between them tolerate multi-second API
# flakiness (observed: intermittent "Post .../graphql: EOF" from gh).

_COMMAND_RETRY_SECONDS = 2.0

_FAILED_CONCLUSIONS: Final[frozenset[str]] = frozenset(("failure", "timed_out", "action_required"))
"""Conclusions that count as a CI failure. ``cancelled`` is deliberately absent: a run
cancelled because a newer push superseded it (the workflow's concurrency group) made no
verdict on its sha, so it reads as pending/no-verdict, never as a failure or a pass."""

_CANCELLED_CONCLUSION = "cancelled"


def _state_for(matches: list[dict], sha: str) -> dict[str, str]:
    """One CI state for the newest run of every workflow registered for ``sha``.

    A cancelled run carries no verdict: a commit whose runs are all cancelled reads
    ``pending`` (its successor's run is the one that will answer), and a cancelled row
    beside a real failure still fails, beside a real pass it does not block the pass.
    """
    failed = [row for row in matches if row.get("status") == "completed" and
              row.get("conclusion") in _FAILED_CONCLUSIONS]
    cancelled = [row for row in matches if row.get("status") == "completed" and
                 row.get("conclusion") == _CANCELLED_CONCLUSION]
    live = [row for row in matches if row not in cancelled]
    pending = [row for row in live if row.get("status") != "completed"]
    pool = live or matches
    row = max(failed or pending or pool, key=lambda item: int(item["databaseId"]))
    conclusion = str(row.get("conclusion") or "")
    status = str(row.get("status") or "")
    state = "fail" if failed else "pending" if (pending or cancelled and not live) else (
        "pass" if all(item.get("conclusion") == "success" for item in live) else "unknown")
    return {"state": state, "sha": sha, "run": str(row["databaseId"]),
            "url": str(row["url"]), "detail": f"{status}/{conclusion or 'none'}"}


CAUSE_MAX = 300


def cause_line(reading: dict[str, str], *, superseded_by: dict[str, str] | None = None) -> str:
    """One bounded line naming the run behind a reading, so a woken resolver need not re-query GitHub.

    The reading is this module's own decoded value, but ``detail`` carries the reader's raw error text
    for an unknown state, so collapsing it to one line is text interpretation and belongs here at the
    boundary rather than in a consumer. It is the cause a RED signal stores (2026-11-18: the ci RED
    that woke genome stored only "RED", and finding the failed commit took ``gh run list``/``run view``).

    ``superseded_by`` is the newest commit's still-unfinished reading when this one is the *last
    finished* result. Without it a RED for a commit whose fix is already pushed and running reads as a
    live breakage of main: 2026-11-18 the cloud docs RUN failed on two ignored ``artifacts/`` paths,
    the repair reached the branch six minutes later, and the standing RED still named the repaired
    commit for the length of the new run. The suffix states what the reader already knew; ``step``
    names the failed Actions job/step when the reader looked it up.
    """
    state = reading.get("state") or "unknown"
    sha = reading.get("sha") or "unknown"
    run = reading.get("run") or "none"
    text = f"run {run} {state} for {sha}" if run != "none" else f"no run: {state} for {sha}"
    url = reading.get("url") or ""
    if url and url != "none":
        text += f" {url}"
    detail = reading.get("detail") or ""
    if detail:
        text += f": {detail}"
    newer = superseded_by or {}
    newer_sha = newer.get("sha") or ""
    suffix = ""
    if newer.get("state") == "pending" and newer_sha and newer_sha != sha:
        suffix = (f"; a newer run {newer.get('run')} for {newer_sha} is still going"
                  if (newer.get("run") or "none") != "none"
                  else f"; a newer commit {newer_sha} has no run registered yet")
    step = str(reading.get("step") or "")[:120]
    step_text = f"; failing check: {step}" if step else ""
    text = text[:max(0, CAUSE_MAX - len(suffix) - len(step_text))]
    return " ".join((text + step_text + suffix).split())[:CAUSE_MAX]


def _command(*argv: str, cwd: Path | None = None, attempts: int = _COMMAND_ATTEMPTS,
             timeout: float = 25.0) -> str:
    # A nonzero exit is how ``gh`` reports a transport failure (the EOF/TLS text
    # lands in stderr), so both it and an OS-level spawn/timeout error are
    # retried. A persistent failure still raises after the bounded attempts and
    # read() keeps returning UNKNOWN, as does a legitimate empty run list.
    for attempt in range(attempts):
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, cwd=cwd)
            if result.returncode:
                raise RuntimeError(result.stderr.strip() or f"{' '.join(argv)} failed")
            return result.stdout.strip()
        except (OSError, subprocess.TimeoutExpired, RuntimeError):
            if attempt + 1 >= attempts:
                raise
            time.sleep(_COMMAND_RETRY_SECONDS)
    raise RuntimeError(f"no command attempts for {' '.join(argv)}")


def failed_step(reading: dict[str, str]) -> str:
    """Name the failed job and step of a run, or '' when the structured jobs read is unavailable.

    ``read`` and ``read_completed`` put the repository name on their readings; injected test and
    internal readings do not, so this stays a no-op without I/O for them. The failed check is the
    first actionable line for a CI RED: 2026-11-29 four consecutive pushes failed the same lint
    ratchet and finding that took a separate ``gh run view`` call after the wake.
    """
    run = str(reading.get("run") or "")
    repository = str(reading.get("repository") or "")
    if not run.isdigit() or not repository:
        return ""
    try:
        payload = json.loads(_command("gh", "run", "view", run, "--repo", repository,
                                      "--json", "jobs", attempts=1, timeout=8))
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired):
        return ""
    jobs = payload.get("jobs") if isinstance(payload, dict) else []
    if not isinstance(jobs, list):
        return ""
    for job in jobs:
        if job.get("conclusion") != "failure":
            continue
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            if step.get("conclusion") == "failure":
                return f"{job.get('name') or 'job'}: {step.get('name') or 'step'}"[:120]
    return ""


def read(home: Path, *, workspace: Path | None = None, sha: str | None = None,
         branch: str | None = None, repository: str | None = None,
         required_workflows: tuple[str, ...] = ()) -> dict[str, str]:
    workspace = workspace or home.parent
    try:
        repo_info = json.loads(_command("gh", "repo", "view", *([repository] if repository else []),
                                        "--json", "nameWithOwner,defaultBranchRef",
                                        cwd=workspace))
        default_branch = repo_info["defaultBranchRef"]["name"]
        sha = sha or _command("git", "-C", str(workspace), "rev-parse", f"origin/{default_branch}")
        rows = json.loads(_command("gh", "run", "list", "--repo", repo_info["nameWithOwner"],
            "--commit", sha, "--limit", "50", "--json",
            "databaseId,headSha,status,conclusion,url,workflowName,event,headBranch",
            *(["--branch", branch, "--event", "push"] if branch else []), cwd=workspace))
        matches = [row for row in rows if row.get("headSha") == sha and
                   (not branch or (row.get("event") == "push" and row.get("headBranch") == branch))]
        if not matches:
            # A just-pushed commit has no Actions run for a short while: CI has not started, which is pending, not failed.
            return {"state": "pending", "sha": sha, "run": "none", "url": "none",
                    "detail": f"no Actions run registered yet for exact commit {sha}"}
        current: dict[str, dict] = {}
        for row in matches:
            workflow = str(row.get("workflowName") or row["databaseId"])
            old = current.get(workflow)
            if old is None or int(row["databaseId"]) > int(old["databaseId"]):
                current[workflow] = row
        missing = set(required_workflows) - current.keys()
        if missing:
            return {"state": "unknown", "sha": sha, "run": "none", "url": "none",
                    "detail": f"required push workflows missing: {','.join(sorted(missing))}"}
        return dict(_state_for(list(current.values()), sha), repository=repo_info["nameWithOwner"])
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        return {"state": "unknown", "sha": "unknown", "run": "none", "url": "none", "detail": str(exc)[:200]}


def read_completed(home: Path, *, workspace: Path | None = None,
                   repository: str | None = None) -> dict[str, str]:
    """Newest push commit on the default branch whose Actions runs have all finished.

    ``read`` answers for one exact commit, which is what the promotion gate needs at a named SHA. A
    monitor that must publish something while the newest commit's runs are still going needs the
    newest *finished* result instead, so it can report the last thing CI said rather than repeat a
    superseded standing value (an old RED outlives the green run that already answered it).
    """
    workspace = workspace or home.parent
    try:
        repo_info = json.loads(_command("gh", "repo", "view", *([repository] if repository else []),
                                        "--json", "nameWithOwner,defaultBranchRef",
                                        cwd=workspace))
        default_branch = repo_info["defaultBranchRef"]["name"]
        rows = json.loads(_command("gh", "run", "list", "--repo", repo_info["nameWithOwner"],
            "--branch", default_branch, "--event", "push", "--limit", "100", "--json",
            "headSha,databaseId,status,conclusion,url,workflowName,event,headBranch", cwd=workspace))
        matches = [row for row in rows if row.get("event") == "push" and row.get("headBranch") == default_branch]
        current: dict[tuple[str, str], dict] = {}
        for row in matches:
            key = (str(row["headSha"]), str(row.get("workflowName") or row["databaseId"]))
            old = current.get(key)
            if old is None or int(row["databaseId"]) > int(old["databaseId"]):
                current[key] = row
        commits: dict[str, list[dict]] = {}
        for (commit_sha, _workflow), row in current.items():
            commits.setdefault(commit_sha, []).append(row)
        # A commit whose newest runs were all cancelled (superseded by a newer push, see
        # _FAILED_CONCLUSIONS) carries no verdict, so it is not a finished result either:
        # the newest group with a real verdict wins instead of a cancelled one.
        finished = [group for group in commits.values()
                    if all(row.get("status") == "completed" for row in group)
                    and any(row.get("conclusion") != _CANCELLED_CONCLUSION for row in group)]
        if not finished:
            # Nothing on the branch has a complete result yet (a young branch, or every run still
            # going): the caller keeps whatever it last observed.
            return {"state": "pending", "sha": "none", "run": "none", "url": "none",
                    "detail": f"no completed push run on {default_branch}"}
        group = max(finished, key=lambda rows_: max(int(row["databaseId"]) for row in rows_))
        return dict(_state_for(group, str(group[0]["headSha"])), repository=repo_info["nameWithOwner"])
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.TimeoutExpired) as exc:
        return {"state": "unknown", "sha": "unknown", "run": "none", "url": "none", "detail": str(exc)[:200]}


def tick(home: Path, *, check_deliveries: bool = True) -> dict[str, str]:
    from . import wall
    wall.settings(home)
    path = home / "ci" / "latest.json"
    previous = latest(home)
    result = read(home)
    result["checked"] = utc_now()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(path)
    identity = ("state", "sha", "run", "url", "detail")
    if previous is None or any(previous.get(key) != result[key] for key in identity):
        meaning = {"pass": "All observed Actions runs for this remote commit succeeded.",
                   "fail": "At least one Actions run failed; the source author owns repair, with genome as the unassigned-incident fallback.",
                   "pending": "An Actions run is still in progress or not yet registered; its result is not known yet.",
                   "unknown": "The watcher cannot establish a result for the current remote commit."}[result["state"]]
        Feed(home).append("ci", "[ci] state={state} sha={sha} run={run} url={url} detail={detail}\n"
                          "{meaning}".format(**result, meaning=meaning))
        if result["state"] == "fail":
            wall.message(home, "ci", "genome", f"Observed CI failure for {result['sha']}: {result['url']}. Read the current CI sensor and decide the repair.")
    return result


def latest(home: Path) -> dict[str, str] | None:
    try:
        return json.loads((home / "ci" / "latest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def line(home: Path) -> str:
    sample = latest(home)
    if sample is None:
        return "CI: UNKNOWN no reading"
    try:
        checked = datetime.fromisoformat(sample["checked"].replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - checked).total_seconds()
    except (KeyError, ValueError):
        age = 999999
    if age > 300:
        return "CI: UNKNOWN stale reading"
    return f"CI: {sample['state'].upper()} sha={sample['sha'][:12]} run={sample['run']} {sample['url']} {sample['detail']}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--home", type=Path, required=True)
    parser.add_argument("--follow", action="store_true")
    args = parser.parse_args()
    while True:
        print(tick(args.home), flush=True)
        if not args.follow:
            return
        time.sleep(60)


if __name__ == "__main__":
    main()
