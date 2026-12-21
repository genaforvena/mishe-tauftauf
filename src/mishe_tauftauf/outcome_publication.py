"""Outcome publication dialect: the approved adapter for wall-outcome tape text.

A wall outcome is published on the chat tape as a reserved header, the mind's
prose, and one immutable record reference:

    Wall outcome <kind> by <role>
    <prose>
    [record] records/<digest>.json sha256=<digest>

The writer (``wall.py``) renders that shape and ``records.py`` verifies the
reference; this adapter owns everything *between* the bytes and a decision, so
the two consumers that read the same publication — the evidence-coverage
classifier in ``outcome_events.py`` and the analysis advisor's previous-context
reader in ``witness_analysis.py`` — never re-derive the syntax themselves.

Recognition and validation are deliberately separate here. A classifier must
treat a reserved-but-damaged publication as a coverage gap rather than drop it,
so it recognizes a candidate by prefix and then validates it against decoded
pieces; a verifier needs the whole publication or nothing, so
:func:`decode_publication_body` returns one decoded publication or ``None``.
Both get their syntax from the same place, which is what keeps a malformed
publication from meaning one thing to each.

The vocabulary is deliberately narrow. A header is one full line: the reserved
prefix, a supported kind, and a role of lowercase letters, digits and hyphens.
A prose line is anything else, so a mind's evidence can quote a reserved header
without impersonating a publication — the classifier's own rule that the header
must be the first significant line of the publication decides whether the quote
is a candidate at all. A reference is one line naming a content-addressed
record. Everything the dialect cannot decode stays undecoded: the adapter
returns ``None`` rather than guessing, so an unreadable publication reaches the
consumer as a gap it must report.

Provenance vocabulary (C2PA Content Credentials 2.2, 2025-05-01) — additive:
typed, pure, verdict-free facts beside the wall-outcome decoder so a published
artifact can name its ingredients, disclosure level and validation state without
changing any ``Feed.append``, ``seed yield`` or DEV publish behaviour.
``Ch. 1 Guiding Principles box p.2 SHOULD NOT provide value judgments``;
``Ch. 2 Glossary pp.6-8 / Ch. 6 Assertions pp.23-26 / Ch. 10 Claims pp.36-45
/ Ch. 11 Manifests pp.47-56 / Sec. 18.15 Ingredient pp.186-197`` define
``Manifest / Claim / Assertion / ingredient``; ``Ch. 9 pp.34-35 / Sec. 18.5
Data Hash pp.130-132`` define hard bindings (``c2pa.hash.data`` sha256) and
``Sec. 18.10 Soft Binding pp.162-166`` the perceptual alternative;
``Ch. 10.3-10.4 pp.39-45 / Fig. 13 p.73`` define claim creation with
``c2pa.actions`` (``created|edited|published``); ``Ch. 14 Trust Model
pp.63-72 / Ch. 15 Validation pp.73-105 esp. Sec. 15.2 pp.74-78`` define
``Well-Formed / Valid / Trusted`` and status codes
``claimSignature.validated / assertion.dataHash.match / signingCredential.trusted``;
``Sec. 14.4-14.5 p.72`` define the trust list and OCSP ``rVals`` that make
``Trusted`` checkable; ``Ch. 16.3 Disclosure Levels p.111 / Sec. 6.8 p.25
redactedAssertions`` define ``minimal / standard / full``; ``Ch. 17
pp.113-114 / Sec. 14.2 p.63`` list harms/misuse and the open-problem boundary.
For UTF-8 tape text the hard binding is ``sha256(bytes)`` — already the
``[record]`` hex64 but now labeled ``c2pa.hash.data``; no soft binding for
prose; embedding is external manifest per ``Ch. 11.4-11.5 pp.55-56`` not JUMBF
in markdown. No X.509/COSE signing, JUMBF, watermark, trust-list fetch or
assertion redaction is implemented here; the vocabulary only makes
“published = authentic” checkable from bytes.

Verifiable Credentials Data Model 2.0 (W3C Recommendation REC-vc-data-model-2.0-20250515, https://www.w3.org/TR/vc-data-model-2.0/) — additive:
typed, pure, verdict-free data-model facts beside C2PA so a wall outcome can name
who asserted, who holds, who decides to rely, and that verifiable ≠ true, without
changing any ``Feed.append`` or tape shape.
``§1.1 verifiable credential/presentation definitions & verifiable does not imply truth``:
"verifiability does not imply truth — upon establishing authenticity and currency a
verifier validates claims using their own business rules before relying";
``§1.2 ecosystem issuer/holder/verifier & holder may be distinct from subject``
(parent holds child's credential — holder ≠ subject is a typed distinction);
``§1.3 conformance: a conforming document MUST be application/vc (credential) or
application/vp (presentation) and MUST be secured by at least one securing mechanism
(§4.12)``; ``§4.10 credentialStatus (e.g. BitstringStatusListEntry)`` with status-list
without stripping the credential; ``§4.12 securing mechanism (DataIntegrityProof /
JsonWebSignature2020 / Ed25519Signature2020)``; ``§5.2 Extensibility / §5.3 Integrity
of Related Resources / §5.5 termsOfUse (DoNotArchive, PresentationSharingRestricted)``.
No DID issuance/resolution, wallet, status-list fetch, JOSE signing, selective disclosure
is a data model for issuer/holder/verifier ecosystems, not a git publishing manual.
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Final

from .records import REFERENCE_RE

OUTCOME_KINDS: Final[tuple[str, ...]] = ('accepted', 'blocker-resolved', 'blocker-retired', 'hypothesis-changed')
"""The publication kinds the reserved header may name."""

_HEADER = re.compile(r'Wall outcome (' + '|'.join(OUTCOME_KINDS) + r') by ([a-z0-9-]+)\Z')
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')
OUTCOME_PREFIX: Final[str] = 'Wall outcome '
REFERENCE_LINE_PREFIX: Final[str] = '[record]'
"""The opener a publication's record-reference line carries."""
WORK_CHANNEL_PREFIX: Final[str] = '[work] channel=witness '
HANDOFF_MARKER: Final[str] = 'HANDOFF:\n'

# --- Provenance vocabulary (C2PA 2.2) — Ch.1 box p.2 SHOULD NOT; Ch.2/6/10/11/18.15; Ch.9/18.5 hard; 18.10 soft; 15.2 status; 14.3-14.5 states; 16.3 disclosure; 17 harms ---
DISCLOSURE_LEVELS: Final[tuple[str, ...]] = ("minimal", "standard", "full")
"""Disclosure levels per C2PA Ch.16.3 p.111 (minimal/standard/full) — creator control, cf. Ch.1 p.2 privacy control and Sec.6.8 redactedAssertions analogue. No assertion is redacted by this vocab."""

MANIFEST_STATES: Final[tuple[str, ...]] = ("well-formed", "valid", "trusted")
"""Manifest validation states per C2PA Sec.14.3/15.3 pp.64,84-85 (Well-Formed -> Valid (hash+signature) -> Trusted (signer in trust list)). C2PA SHOULD NOT provide value judgments (Ch.1 box p.2) — trusted binding is not truth."""

PROVENANCE_ALG: Final[str] = "sha256"
"""Hash alg for hard binding per C2PA Sec.13.1 p.58 / Sec.18.5 p.130 (c2pa.hash.data alg set sha256|sha384|sha512); this plant uses sha256 for tape/markdown hard bindings."""

TRUSTED_SIGNERS: Final[tuple[str, ...]] = ()
"""Placeholder trust list per C2PA Sec.14.4 p.63 — future Trusted anchor; empty means no signer is Trusted yet, so Valid is the ceiling. No network fetch here."""

# --- Golaszewski critique vocabulary (arXiv:2604.24890v1 + IACR 2026/804 + AFIP 2026-04-20) — 5 goals vs 2 claimed, revocation, timestamp binding, strong vs weak, validator consistency, stripping ---
# UNACTIVATED: no production caller; not in running pin 91d5385. Revocation and timestamp
# predicates test C2PA 2.2 status codes (see each docstring for the mapping and its limits).
PROVENANCE_SECURITY_GOALS: Final[tuple[str, ...]] = ("claim-integrity", "weak-file-integrity", "timestamp-agreement", "validator-consistency", "strong-file-integrity")
"""Five security goals per Golaszewski 2026 p.2 — two C2PA-claimed (claim-integrity, weak-file-integrity) + three essential (timestamp-agreement, validator-consistency, strong-file-integrity). weak vs strong kept distinct."""

PROVENANCE_REVOCATION_STATES: Final[tuple[str, ...]] = ("revoked", "not-revoked", "unchecked")
"""Revocation trichotomy per Golaszewski p.3-4 Fig.2 — revoked / not-revoked / unchecked (unchecked is the spec-legal default that defeats all goals)."""

PROVENANCE_FILE_INTEGRITY_LEVELS: Final[tuple[str, ...]] = ("weak", "strong")
"""File-integrity levels per Golaszewski p.4 Fig.3 — weak (excluded bytes ignored) vs strong (every byte protected)."""
# --- Verifiable Credentials vocabulary (W3C REC-vc-data-model-2.0-20250515) — §1.1 verifiable≠true, §1.2 issuer/holder/verifier, §1.3 application/vc|vp, §4.10 credentialStatus, §4.12 securing, §5.5 termsOfUse ---
VC_ROLES: Final[tuple[str, ...]] = ("issuer", "holder", "verifier")
"""VC roles per §1.2 — issuer asserts claims, holder stores/presents, verifier decides to rely."""

VC_DOCUMENT_TYPES: Final[tuple[str, ...]] = ("credential", "presentation")
"""VC document types per §3.2/3.3 — credential (issued) vs presentation (holder-derived)."""

VC_MEDIA_TYPES: Final[tuple[str, ...]] = ("application/vc", "application/vp")
"""VC media types per §1.3 Conformance MUST — application/vc (credential) or application/vp (presentation)."""

VC_STATUS_TYPES: Final[tuple[str, ...]] = ("BitstringStatusListEntry", "RevocationList2020Status", "StatusList2021Entry")
"""VC status types per §4.10 example + extensions — credentialStatus without stripping credential."""

VC_SECURING_MECHANISMS: Final[tuple[str, ...]] = ("DataIntegrityProof", "JsonWebSignature2020", "Ed25519Signature2020")
"""VC securing mechanisms per §4.12 — securing required, distinct from claims."""

VC_TRUTH_IMPLIED_BY_VERIFIABLE: Final[bool] = False
"""VC §1.1 literal: verifiability does not imply truth of claims."""

VC_TERMS_OF_USE: Final[tuple[str, ...]] = ("DoNotArchive", "PresentationSharingRestricted")
"""VC termsOfUse placeholder per §5.5 — verifier-checked usage constraints, distinct from disclosure."""

# --- PROV-DM vocabulary (W3C REC-prov-dm-20130430 — 2013-04-30) — §5.1.1 Entity / §5.1.2 Activity / §5.2 Agent, Table 2 Relations, §5.2/§6.1 Derivation subtypes, §5.4 Bundles ---
# Additive typed vocabulary beside C2PA and VC so an evidence file (Entity) can be
# related to the activity that generated it and the agent it is attributed to, without
# conflating bytes, act and responsibility. No emitted path or feed shape changes.
PROV_TYPES: Final[tuple[str, ...]] = ("Entity", "Activity", "Agent")
"""PROV-DM types per §5.1.1 Entity / §5.1.2 Activity / §5.2 Agent (p.5 §1 six components)."""

PROV_RELATIONS: Final[tuple[str, ...]] = ("wasGeneratedBy", "wasDerivedFrom", "wasAttributedTo", "wasAssociatedWith", "used", "wasInformedBy", "actedOnBehalfOf", "hadMember", "specializationOf", "alternateOf")
"""PROV-DM relations per Table 2 §2.1 + §5.3/§5.4 — wasGeneratedBy / wasDerivedFrom / wasAttributedTo / wasAssociatedWith / used / wasInformedBy / actedOnBehalfOf / hadMember / specializationOf / alternateOf. Evidence binding uses at least the first eight."""

PROV_DERIVATION_SUBTYPES: Final[tuple[str, ...]] = ("Revision", "Quotation", "PrimarySource")
"""Subtypes of wasDerivedFrom per §5.2 / §6.1 — Revision, Quotation, PrimarySource; remedy naming is Revision (prov:type="revision")."""


def prov_type_is_valid(value: object) -> bool:
    """Whether value is a PROV_TYPES member — Entity/Activity/Agent."""
    return isinstance(value, str) and value in PROV_TYPES


def prov_relation_is_valid(value: object) -> bool:
    """Whether value is a PROV_RELATIONS member — e.g. wasGeneratedBy."""
    return isinstance(value, str) and value in PROV_RELATIONS


def prov_derivation_subtype_is_valid(value: object) -> bool:
    """Whether value is a PROV_DERIVATION_SUBTYPES member — Revision/Quotation/PrimarySource."""
    return isinstance(value, str) and value in PROV_DERIVATION_SUBTYPES


# --- TSP vocabulary (IETF RFC 3161 §2.4.1 MessageImprint / §2.4.2 TSTInfo / Accuracy / §3 nonce) ---
# Additive typed vocabulary beside C2PA / VC / PROV / SLSA so an evidence digest
# can be named as a MessageImprint (hashAlgorithm + hashedMessage together, not
# separate optional fields) and a timestamp can be named as genTime + Accuracy
# (seconds/millis/micros) with nonce freshness, without conflating a local
# clock instant with a TSA-asserted time. No emitted path or feed shape changes.
# UNACTIVATED: no TSA, no X.509/CMS SignedData, no trust anchor, no network
# fetch — vocabulary only, citing RFC 3161 §1 proof-of-existence / §2.4.1
# MessageImprint (hashAlgorithm + hashedMessage) / §2.4.2 TSTInfo (version,
# policy, messageImprint, serialNumber, genTime, accuracy, ordering, nonce,
# tsa) / Accuracy (seconds/millis/micros) / §3 nonce freshness.
TSP_HASH_ALGS: Final[tuple[str, ...]] = ("sha256", "sha384", "sha512")
"""Hash algorithms for MessageImprint.hashAlgorithm per RFC 3161 §2.4.1 (cf. C2PA Sec.13.1 p.58)."""

TSP_TSTINFO_FIELDS: Final[tuple[str, ...]] = ("version", "policy", "messageImprint", "serialNumber", "genTime", "accuracy", "ordering", "nonce", "tsa")
"""TSTInfo SEQUENCE members per RFC 3161 §2.4.2 l.416-430 (evidence binding uses at least messageImprint/genTime/accuracy/nonce/policy/serialNumber)."""

TSP_ACCURACY_UNITS: Final[tuple[str, ...]] = ("seconds", "millis", "micros")
"""Accuracy SEQUENCE members per RFC 3161 §2.4.2 l.530 (seconds/millis/micros) — per-token stated looseness."""

TSP_MESSAGE_IMPRINT_VERSION: Final[int] = 1
"""TSTInfo.version per RFC 3161 §2.4.2 l.416 (version INTEGER { v1(1) })."""


def tsp_hash_alg_is_valid(value: object) -> bool:
    """Whether value is a TSP_HASH_ALGS member — sha256/sha384/sha512."""
    return isinstance(value, str) and value in TSP_HASH_ALGS


def tsp_accuracy_is_valid(value: object) -> bool:
    """Whether value is a TSP Accuracy dict — optional int keys seconds/millis/micros, each 0 <= v < 1000, at least one present."""
    if not isinstance(value, dict):
        return False
    if not value:
        return False
    allowed = set(TSP_ACCURACY_UNITS)
    for k, v in value.items():
        if k not in allowed:
            return False
        if not isinstance(v, int) or isinstance(v, bool):
            return False
        if not (0 <= v < 1000):
            return False
    return True


_TSP_HEX = re.compile(r"[0-9a-f]+\Z")


def tsp_message_imprint_is_valid(value: object) -> bool:
    """Whether value is a MessageImprint dict — hashAlgorithm in TSP_HASH_ALGS and hashedMessage hex of that alg's length (sha256→64, sha384→96, sha512→128)."""
    if not isinstance(value, dict):
        return False
    alg = value.get("hashAlgorithm")
    digest = value.get("hashedMessage")
    if not isinstance(alg, str) or alg not in TSP_HASH_ALGS:
        return False
    if not isinstance(digest, str):
        return False
    expected_len = {"sha256": 64, "sha384": 96, "sha512": 128}[alg]
    if len(digest) != expected_len:
        return False
    return bool(_TSP_HEX.fullmatch(digest))


def tsp_tstinfo_holds(*, message_imprint: object, gen_time: object, accuracy: object | None = None, nonce: object | None = None) -> bool:
    """Whether a TSTInfo-shaped binding holds — MessageImprint valid, genTime parseable, accuracy valid when present (RFC 3161 §2.4.1/§2.4.2/§3)."""
    if not tsp_message_imprint_is_valid(message_imprint):
        return False
    if not isinstance(gen_time, str):
        return False
    try:
        decode_timestamp(gen_time)
    except Exception:
        return False
    if accuracy is not None and not tsp_accuracy_is_valid(accuracy):
        return False
    if nonce is not None and not isinstance(nonce, int):
        return False
    return True


EVIDENCE_REMEDY_SUFFIX = re.compile(r'^(?P<stem>.+?)-(?P<sfx>v\d+|final|final-v\d+)$')
"""The clause's own remedy-naming convention, read as an artifact's name.

The vocabulary names the corrected **artifact** (``-v2``, ``-final``), not a
**status about** it. A ``-ci`` suffix names the CI disposition of the work —
the run URL, the head SHA, the outcome — and such a note carries none of the
lost artifact's content, so it cannot be evidence that the work was
re-evidenced. Measured over the plant's live ledger, that is the difference
between the two: of the ten remedy-name links, the nine naming a corrected
artifact were repairs and the single ``-ci`` one was a citation that
satisfied the naming convention without carrying the work. A convention that
a status note can satisfy is not a convention about the artifact, so the
suffix is not in the vocabulary.
"""


def remedy_stem(value, vocabulary=None) -> str | None:
    """The lost artifact's stem when the named path is its corrected form.

    ``None`` when the path is not named under the remedy vocabulary, so the
    caller sees no relation rather than a wrong one. The vocabulary is an
    argument so the same population can be read under a different vocabulary
    without editing this adapter.
    """
    pattern = vocabulary if vocabulary is not None else EVIDENCE_REMEDY_SUFFIX
    match = pattern.match(Path(value).stem)
    return match.group("stem") if match else None


def remedy_successor(lost_path, successor_path) -> bool:
    """Whether the successor names the lost artifact's corrected form.

    The clause's remedy naming, applied in the lost artifact's own path
    namespace: the successor's stem is the lost artifact's stem plus a remedy
    suffix, and both live in the same directory. The directory rule matters
    because two different losses can share a stem, and one successor cannot be
    the corrected form of both.

    The relation is decidable without reading prose, which is why a reader can
    apply it without interpreting an artifact's content.
    """
    lost = Path(lost_path)
    successor = Path(successor_path)
    stem = remedy_stem(successor)
    return stem is not None and stem == lost.stem and successor.parent == lost.parent


def _contained_location(home, value, *, resolved_home=None):
    """The resolved file and site-relative parts for a contained path, else None.

    Containment is the rule that predates the allowlist: the bound file must
    be inside the owned site, with no traversal and no symlink component.
    Callers that already resolved ``home`` pass it as ``resolved_home`` so a
    whole-ledger scan does not re-resolve the same site root for every row.
    """
    from pathlib import Path
    home_path = Path(resolved_home) if resolved_home is not None else Path(home).resolve()
    path = Path(value)
    if path.is_absolute():
        try:
            relative = path.relative_to(home_path)
        except ValueError:
            return None
    else:
        relative = path
    if any(part in {".", ".."} for part in relative.parts):
        return None
    candidate = path if path.is_absolute() else home_path / path
    try:
        resolved = candidate.resolve()
        # resolve() walks every component, so a symlink anywhere in the path
        # (the rejection this function exists for) shows as a resolved path
        # that differs from the lexical one. The parts are taken from the
        # resolved path, so a symlinked component would also have been
        # stat'ed twice by a second per-component walk.
        if resolved != candidate:
            return None
        parts = resolved.relative_to(home_path).parts
    except (OSError, RuntimeError, ValueError):
        return None
    return resolved, parts


def _eligible_parts(parts) -> bool:
    """Whether resolved site-relative parts satisfy the evidence allowlist."""
    if len(parts) == 2 and parts[0] == "artifacts":
        return True
    if len(parts) == 2 and parts[0] == "discovery":
        return parts[1].startswith("scan-") and parts[1].endswith(".json")
    if len(parts) == 2 and parts[0] == "dms":
        return parts[1].endswith(".md")
    return False


def contained_evidence_path(home, value) -> bool:
    """Whether the path names a file inside the owned site.

    This is the rule that was in force before the 2026-10-16 allowlist
    amendment: a single file inside the owned site, with no traversal and no
    symlink component. A row bound before the amendment that names such a
    path was compliant then, so the current allowlist's exclusion of it is a
    policy version rather than a violation under the rule then in force. A
    path outside the site was never eligible under either rule, so it is
    never a version.
    """
    return _contained_location(home, value) is not None


def eligible_evidence_path(home, value) -> bool:
    """Decode an owned-site evidence path against the explicit allowlist.

    The caller checks existence and nonempty bytes. This predicate also serves
    the observer, where a missing formerly eligible path must remain class C.
    """
    location = _contained_location(home, value)
    return location is not None and _eligible_parts(location[1])


@dataclass(frozen=True)
class OutcomePublication:
    """One decoded wall-outcome publication body.

    ``text`` is the prose between the header and the final reference line, as
    the body carries it; the record's own payload text is a separate fact the
    consumer compares against it. ``reference`` is the standalone final
    ``[record]`` line and ``digest`` the record digest it names.
    """

    kind: str
    role: str
    text: str
    reference: str
    digest: str


def body_lines(body: str) -> list[str]:
    """The body's lines, in order, without their terminators."""
    return body.splitlines()


def has_outcome_prefix(line: str) -> bool:
    """Report whether a line opens the reserved outcome header.

    Leading blanks are ignored because a publication may be indented inside a
    larger document; the prefix alone identifies a candidate, not a valid one.
    """
    return line.lstrip().startswith(OUTCOME_PREFIX)


def starts_outcome_publication(body: str) -> bool:
    """Report whether a body opens with the reserved header, exactly.

    Not indented and not blank-first: this is the recognition a bare
    publication gets on the tape, where no larger document wraps it.
    """
    return body.startswith(OUTCOME_PREFIX)


def first_significant_line(lines: list[str]) -> str:
    """The first line carrying content, or empty text when none does."""
    return next((line for line in lines if line.strip()), '')


def parse_header(line: str) -> tuple[str, str] | None:
    """Decode one full header line into its kind and role, or None.

    Exactly one line, so a header with trailing prose or a prefix reused as a
    sentence opener is not a header.
    """
    match = _HEADER.fullmatch(line)
    return None if match is None else (match.group(1), match.group(2))


def reference_lines(lines: list[str]) -> list[str]:
    """The publication's record-reference lines, in order.

    A reference is recognized after leading blanks, matching the reference
    check ``records.py`` performs, so an indented reference is not invisible
    to one consumer and visible to the other.
    """
    return [line for line in lines if line.lstrip().startswith(REFERENCE_LINE_PREFIX)]


def body_may_carry_publication(body: str) -> bool:
    """Whether a raw body can still contain a reserved header or a reference.

    A conservative pre-filter for a whole-tape scan: both candidate predicates
    are line-leading tests on a literal that the line must therefore contain,
    so a body carrying neither literal anywhere cannot produce a reserved
    header or a reference line. False is exact — such a body has no candidate
    and no reference — while True only means "not yet excluded".
    """
    return OUTCOME_PREFIX in body or REFERENCE_LINE_PREFIX in body


def sole_final_reference(lines: list[str]) -> str | None:
    """The one reference line that is also the last line, or None.

    A publication carries its reference last and alone: a second reference
    line or trailing prose after it means the body is not the shape the
    dialect prescribes, so it is not decoded rather than decoded loosely.
    """
    refs = reference_lines(lines)
    if len(refs) != 1 or not lines or refs[0] != lines[-1]:
        return None
    return refs[0]


def reference_digest(line: str) -> str | None:
    """The record digest a reference line names, or None when it names none."""
    match = REFERENCE_RE.fullmatch(line)
    return None if match is None else match.group(1)


def decode_publication_body(body: str) -> OutcomePublication | None:
    """Decode a complete wall-outcome publication body, or None.

    Requires the strict header on the first line, prose, and exactly one
    record reference that is the final line. Returns ``None`` for anything
    else — a damaged, displaced or replaced publication — so the caller
    reports a gap instead of reading a different publication than the tape
    carries.
    """
    lines = body_lines(body)
    if not lines:
        return None
    header = parse_header(lines[0])
    if header is None:
        return None
    reference = sole_final_reference(lines)
    if reference is None:
        return None
    digest = reference_digest(reference)
    if digest is None:
        return None
    kind, role = header
    return OutcomePublication(kind=kind, role=role,
                              text='\n'.join(lines[1:-1]),
                              reference=reference, digest=digest)


def publication_prose(lines: list[str]) -> str:
    """The prose a body carries between its header and its final reference."""
    return '\n'.join(lines[1:-1])


def decode_timestamp(text: str) -> datetime:
    """Decode a feed entry's UTC stamp into an aware datetime.

    Raises :class:`ValueError` for a malformed stamp and :class:`TypeError`
    for a non-string, so the caller records the publication as incomplete
    instead of comparing it against an unreadable time.
    """
    return datetime.fromisoformat(text.replace('Z', '+00:00'))


def decode_text(value: object) -> str | None:
    """The reported text when it is a string carrying content, else None.

    Whitespace-only prose is not a contribution, so it reads as absent rather
    than as a valid empty one.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    return value


def decode_evidence(value: object) -> dict | None:
    """The bound evidence when it carries a path and a digest, else None.

    The binding names one write-once file inside the owned site and the digest
    of the bytes recorded with it; a missing path, a blank one or a digest that
    is not a hex SHA-256 is not a binding, so the consumer reports the gap
    instead of reading evidence that was never bound.
    """
    if not isinstance(value, dict):
        return None
    path, digest = value.get('path'), value.get('sha256')
    if not isinstance(path, str) or not path:
        return None
    if not isinstance(digest, str) or _DIGEST.fullmatch(digest) is None:
        return None
    return {'path': path, 'sha256': digest}


def decode_supersedes(value: object) -> list[str]:
    """The record digests a publication claims to supersede.

    The supersession link is the plant's decidable work-identity relation: an
    outcome that re-evidences an earlier one names that outcome's record
    digest in a structured field, so a consumer can check the link without
    reading prose. The digests are decoded values, so the link is admissible
    under the parsing policy where a digest mentioned in prose is not.

    A value that is not a list of record digests decodes to no link rather
    than to a guess: a malformed field must not be read as a claim, and a
    publication that carries none is simply a publication that supersedes
    nothing.

    A list holding **any** malformed element decodes to no link at all, not
    to the well-formed part of it. A field that claims two supersessions and
    names one of them badly is a malformed field; keeping the element that
    happens to parse would let a malformed publication dispose a real row's
    debt, which is the failure the field's own contract forbids.
    """
    if not isinstance(value, list):
        return []
    digests = []
    for item in value:
        if not isinstance(item, str) or _DIGEST.fullmatch(item) is None:
            return []
        digests.append(item)
    return digests


def decode_work_handoff(body: str) -> str | None:
    """The witness work-channel handoff text a seed body carries, or None.

    The work channel is the legacy handoff dialect: a ``[work]`` header naming
    the witness channel followed by the handoff text after its marker. A body
    without the channel header is not a handoff, so it is distinguished from a
    handoff whose marker is missing rather than treated as one.
    """
    if not body.startswith(WORK_CHANNEL_PREFIX):
        return None
    return body.split(HANDOFF_MARKER, 1)[-1]


def decode_excerpt(body: str) -> str:
    """The body's prose with framed JSON lines removed.

    A task-state publication frames its explanation as JSON, and the complete
    source stays available by sequence and body hash; the excerpt keeps the
    producer's readable lines only, so an advisor reads prose rather than a
    transcript of a control frame.
    """
    return '\n'.join(line for line in body_lines(body)
                     if not line.startswith('{'))

def provenance_data_hash(data: bytes) -> str:
    """Hard binding for tape/markdown bytes — c2pa.hash.data (C2PA Sec.18.5 p.130, alg sha256).

    Pure ``hashlib.sha256(data).hexdigest()`` with no I/O; the bound is the
    64-hex sha256 already carried as ``[record] ... sha256=<hex>`` on the final
    reference line, now labeled as ``c2pa.hash.data`` so a reader can check
    ``assertion.dataHash.match`` without re-deriving the hash. Soft binding
    (C2PA Sec.18.10 watermark) does not apply to prose — there is no perceptual
    hash for UTF-8 tape text (App.A lists JPEG/PNG/MP4/PDF containers only).
    """
    return hashlib.sha256(data).hexdigest()


def provenance_ingredient(path: str, sha256: str, *, state: str = "valid") -> dict | None:
    """Typed ingredient record mirroring C2PA Sec.18.15 c2pa.ingredient.

    Returns ``{"path": ..., "sha256": ..., "alg": "sha256", "validationState": state}``
    when ``sha256`` is a 64-hex ``_DIGEST`` and ``state`` is in ``MANIFEST_STATES``
    (``well-formed``/``valid``/``trusted`` per Sec.14.3/15.3), else ``None``.
    ``None``-on-mismatch is the vocabulary's denier — no invented verdict.
    ``path`` is caller-held (e.g. ``SITE/artifacts/...``); no filesystem read.
    """
    if not isinstance(path, str) or not path:
        return None
    if not isinstance(sha256, str) or _DIGEST.fullmatch(sha256) is None:
        return None
    if state not in MANIFEST_STATES:
        return None
    return {"path": path, "sha256": sha256, "alg": PROVENANCE_ALG, "validationState": state}


def provenance_manifest_summary(ingredients: list[dict], *, disclosure: str = "standard") -> dict | None:
    """Typed manifest summary over ingredients — c2pa Manifest/Claim shape (C2PA Ch.11/10).

    Returns ``{"alg": "sha256", "disclosureLevel": ..., "ingredients": [...], "ingredientCount": n}``
    when ``disclosure`` is in ``DISCLOSURE_LEVELS`` (minimal/standard/full per
    Ch.16.3 p.111) and each ingredient is a ``provenance_ingredient``-shaped
    dict whose ``sha256`` is hex64 and ``validationState`` is in
    ``MANIFEST_STATES``; else ``None``. No signing, no JUMBF, no network.
    ``minimal`` carries only ``claimSignature.validated + dataHash`` per
    Ch.16.3, ``full`` all ingredient digests — the privacy choice the header
    documents (Ch.1 p.2 SHOULD NOT; Sec.6.8 redactedAssertions analogue).
    """
    if disclosure not in DISCLOSURE_LEVELS:
        return None
    if not isinstance(ingredients, list):
        return None
    for ing in ingredients:
        if not isinstance(ing, dict):
            return None
        sha = ing.get("sha256")
        st = ing.get("validationState")
        if not isinstance(sha, str) or _DIGEST.fullmatch(sha) is None:
            return None
        if not isinstance(st, str) or st not in MANIFEST_STATES:
            return None
    return {"alg": PROVENANCE_ALG, "disclosureLevel": disclosure, "ingredients": list(ingredients), "ingredientCount": len(ingredients)}


def provenance_validation_state(status_codes: list[str]) -> str | None:
    """Map C2PA status codes to ManifestValidationState — Sec.15.2 pp.74-78, Sec.14.3/15.3.

    Codes: ``claimSignature.validated``, ``assertion.dataHash.match``,
    ``signingCredential.trusted`` (success) plus ``ingredient.unknownProvenance``
    (informational) — all from Sec.15.2. ``Valid`` requires
    ``claimSignature.validated`` and ``assertion.dataHash.match``; ``Trusted``
    additionally requires ``signingCredential.trusted`` (whose anchor is
    ``TRUSTED_SIGNERS`` per Sec.14.4 — empty here, so ``Valid`` is the ceiling
    until a trust list is configured). Non-list or malformed element -> ``None``;
    empty list -> ``None``; no success pair -> ``None`` (unknown).
    """
    if not isinstance(status_codes, list) or not status_codes:
        return None
    for code in status_codes:
        if not isinstance(code, str) or not code:
            return None
    has_sig = "claimSignature.validated" in status_codes
    has_hash = "assertion.dataHash.match" in status_codes
    has_trusted = "signingCredential.trusted" in status_codes
    if has_sig and has_hash and has_trusted:
        return "trusted"
    if has_sig and has_hash:
        return "valid"
    return None


def provenance_revocation_status(status_codes: list[str]) -> str:
    """Map C2PA status codes to revocation trichotomy — Golaszewski p.3-4 Fig.2 / Sec.15.6.

    C2PA 2.2 Sec. 15.2.2 emits revocation as OCSP-scoped codes:
    ``signingCredential.ocsp.revoked`` (failure table) -> ``"revoked"``;
    ``signingCredential.ocsp.notRevoked`` (success table) -> ``"not-revoked"``.
    Revoked wins if both appear (conservative). Anything else, including
    ``ocsp.skipped`` / no OCSP code, -> ``"unchecked"``
    (spec-legal default that defeats all goals). Non-list or malformed -> ``"unchecked"``.
    The word is the detector, not a fetch.
    """
    if not isinstance(status_codes, list):
        return "unchecked"
    for code in status_codes:
        if not isinstance(code, str) or not code:
            return "unchecked"
    if "signingCredential.ocsp.revoked" in status_codes:
        return "revoked"
    if "signingCredential.ocsp.notRevoked" in status_codes:
        return "not-revoked"
    return "unchecked"


def provenance_timestamp_binding_holds(status_codes: list[str]) -> bool:
    """Whether timestamp is bound to claim — Golaszewski p.3 Fig.1 / Sec.15.2.

    Mapping (interpretive, not a verbatim C2PA definition): ``timeStamp.validated``
    means the time-stamp token's message imprint verifies against the claim
    signature, which is the binding Fig.1 asks for. ``timeStamp.trusted`` alone
    is trust in the TSA, not binding, so it does not count. The earlier names
    ``timestamp.boundToClaim``, ``timestampAgreement.validated`` and
    ``claimSignature.coversTimestamp`` were removed: they are not C2PA codes.
    Non-list or malformed -> ``False``.
    """
    if not isinstance(status_codes, list):
        return False
    for code in status_codes:
        if not isinstance(code, str) or not code:
            return False
    return "timeStamp.validated" in status_codes


def provenance_strong_integrity_holds(status_codes: list[str], *, has_exclusion: bool = False) -> bool:
    """Whether strong file integrity holds — Golaszewski p.4 Fig.3 / Sec.18.5.

    True only when ``assertion.dataHash.match`` is present and no exclusion
    range hides mutable bytes. ``has_exclusion=True`` means an exclusion
    range exists (e.g. GPS/front-matter) so binding is at most ``weak``.
    Non-list or malformed -> ``False``.
    """
    if not isinstance(status_codes, list):
        return False
    for code in status_codes:
        if not isinstance(code, str) or not code:
            return False
    if "assertion.dataHash.match" not in status_codes:
        return False
    return not has_exclusion


def provenance_validators_agree(codes_a: list[str], codes_b: list[str]) -> bool:
    """Whether two validators agree — Golaszewski p.4 Finding 3 / p.6.

    Agree when they map to the same ``manifestState`` and same
    revocation/timestamp/strong-integrity trichotomies; otherwise
    ``validator-disagreement``. Non-list inputs -> ``False``.
    """
    if not isinstance(codes_a, list) or not isinstance(codes_b, list):
        return False
    for code in codes_a + codes_b:
        if not isinstance(code, str) or not code:
            return False
    return (provenance_validation_state(codes_a) == provenance_validation_state(codes_b)
            and provenance_revocation_status(codes_a) == provenance_revocation_status(codes_b)
            and provenance_timestamp_binding_holds(codes_a) == provenance_timestamp_binding_holds(codes_b)
            and provenance_strong_integrity_holds(codes_a, has_exclusion=False) == provenance_strong_integrity_holds(codes_b, has_exclusion=False))


def provenance_is_stripped(manifest_bytes: bytes | None) -> bool:
    """Whether manifest is stripped — AFIP/NIST table: no credential found.

    ``None`` or empty bytes means stripped (``no credential`` != ``invalid``).
    ``"no credential"`` must be distinguished from ``not AI`` / ``not published``.
    """
    return manifest_bytes is None or len(manifest_bytes) == 0


def provenance_disclosure_is_valid(level: object) -> bool:
    """Whether the disclosure level is a C2PA Ch.16.3 value — minimal|standard|full."""
    return isinstance(level, str) and level in DISCLOSURE_LEVELS


def vc_role_is_valid(role: object) -> bool:
    """Whether role is a VC_ROLES member — §1.2 issuer/holder/verifier."""
    return isinstance(role, str) and role in VC_ROLES


def vc_document_type_is_valid(doc_type: object) -> bool:
    """Whether doc_type is a VC_DOCUMENT_TYPES member — §3.2/3.3 credential vs presentation."""
    return isinstance(doc_type, str) and doc_type in VC_DOCUMENT_TYPES


def vc_media_type_is_valid(media: object) -> bool:
    """Whether media is a VC_MEDIA_TYPES member — §1.3 application/vc|application/vp."""
    return isinstance(media, str) and media in VC_MEDIA_TYPES


def vc_status_type_is_valid(status_type: object) -> bool:
    """Whether status_type is a VC_STATUS_TYPES member — §4.10 credentialStatus."""
    return isinstance(status_type, str) and status_type in VC_STATUS_TYPES


def vc_securing_mechanism_is_valid(mechanism: object) -> bool:
    """Whether mechanism is a VC_SECURING_MECHANISMS member — §4.12."""
    return isinstance(mechanism, str) and mechanism in VC_SECURING_MECHANISMS


def is_verifiable_credential_with_status(doc_type: str, status_type: str | None) -> bool:
    """Whether doc_type+status_type forms a verifiable-credential-with-status shape — §4.10.

    True when doc_type == "credential" and status_type is either None (no status
    check — attacker analogue to C2PA unchecked) or a member of VC_STATUS_TYPES.
    Pure predicate, no status-list fetch.
    """
    if not isinstance(doc_type, str) or doc_type != "credential":
        return False
    if status_type is None:
        return True
    return isinstance(status_type, str) and status_type in VC_STATUS_TYPES


def is_holder_subject_distinct(holder: str, subject: str) -> bool:
    """Whether holder and subject are distinct — §1.2 Note holder≠subject.

    Parent holds child's credential — True when holder != subject, pure string compare.
    """
    if not isinstance(holder, str) or not isinstance(subject, str):
        return False
    return holder != subject


def credential_truth_implies_verifiable(is_verifiable: bool, is_true: bool) -> bool:
    """Whether truth implies verifiable holds — §1.1 verifiable≠true boundary.

    Documents: verifiable=False ⇒ reliance False is required; verifiable=True
    does not imply is_true. Material implication: is_true -> is_verifiable,
    i.e. truth requires verifiability, but verifiability does not require truth.
    Pure logic, no I/O.
    """
    if not isinstance(is_verifiable, bool) or not isinstance(is_true, bool):
        return False
    # truth implies verifiable: ¬truth ∨ verifiable
    if is_true and not is_verifiable:
        return False
    return True

# --- Austin 1962 speech-act vocabulary — Lect.I/II/VII/VIII; Searle 1975 via Winograd 1986 Ch.5 ---
# UNACTIVATED: no header emission, no ProtocolError change — vocabulary only.
# Austin 1962 Lect.I p.6 performative vs constative; Lect.II pp.14-16 six
# rules A.1 A.2 B.1 B.2 Γ.1 Γ.2 misfire/abuse/misinvocation/misexecution/flaw/hitch;
# Lect.VII pp.67-69 abandonment; Lect.VIII pp.94-109 locutionary
# (phonetic/phatic/rhetic) vs illocutionary vs perlocutionary, force vs
# meaning, conventional act p.100; Searle 1975 five points via Winograd 1986
# pp.58-59; Winograd & Flores 1986 Fig.5.1 CfA Request→Promise→Assert→Declare
# + grounding p.69. Cf. outcome_publication.py header/decoder as locutionary
# well-formedness, publication_lock+fsync as conventional ratification.

AUSTIN_FELICITY_CONDITIONS: Final[tuple[str, ...]] = ("A.1", "A.2", "B.1", "B.2", "\u0393.1", "\u0393.2")
"""Six felicity rules per Austin Lect.II p.14 — A.1 conventional procedure
with conventional effect, A.2 appropriate persons/circumstances, B.1
correctly, B.2 completely, \u0393.1 requisite thoughts/feelings/intentions + intention
to so conduct, \u0393.2 actually so conduct subsequently."""

AUSTIN_INFELICITY_CLASSES: Final[tuple[str, ...]] = ("misfire", "abuse", "misinvocation", "misapplication", "misexecution", "flaw", "hitch")
"""Infelicity classes per Austin Lect.II pp.14-16 — misfire (A/B, act void)
vs abuse (\u0393, act hollow) (p.16 l.557); subdivision: misinvocation (A) incl.
misapplication (A.2) vs misexecution (B) incl. flaw (B.1)/hitch (B.2)."""

AUSTIN_LOCUTIONARY_LEVELS: Final[tuple[str, ...]] = ("phonetic", "phatic", "rhetic")
"""Locutionary sub-acts per Austin Lect.VIII p.95 — phonetic (noises),
phatic (vocables+grammar), rhetic (sense+reference)."""

AUSTIN_ILLOCUTIONARY_FORCES_AUSTIN: Final[tuple[str, ...]] = ("verdictive", "exercitive", "commissive", "behabitive", "expositive")
"""Austin's five illocutionary classes, Lect.XII p.150ff — verdictive (giving
a verdict), exercitive (exercising power), commissive (committing),
behabitive (attitude), expositive (exposition)."""

ILLOCUTIONARY_POINTS_SEARLE: Final[tuple[str, ...]] = ("assertive", "directive", "commissive", "expressive", "declaration")
"""Searle's five illocutionary points via Winograd 1986 p.59 (1975 taxonomy)
— assertive/directive/commissive/expressive/declaration; maps OUTCOME_KINDS
to forces without changing kinds."""

SPEECH_ACT_LEVELS: Final[tuple[str, ...]] = ("locutionary", "illocutionary", "perlocutionary")
"""Three levels per Austin Lect.VIII pp.94-109 — saying something
(locutionary), in saying something (illocutionary, conventional), by saying
something (perlocutionary, consequential)."""

CFA_STATES: Final[tuple[str, ...]] = ("request", "promise", "counter", "decline", "assert", "declare", "cancel", "withdraw")
"""Conversation-for-action states per Winograd & Flores Fig.5.1 p.63 (basic
CfA + negotiation/withdrawal branches) — maps task-announce \u2192 promise \u2192 assert
\u2192 declare with breakdown loops."""

CFA_BREAKDOWN_SIGNALS: Final[tuple[str, ...]] = ("breakdown", "grounding")
"""CfA breakdown vocabulary per Winograd Ch.5 pp.63-68 — breakdown as
anticipation failure, grounding as the committed follow-up speech act
(p.69 l.3650)."""


def austin_felicity_condition_is_valid(value: object) -> bool:
    """Whether *value* is an AUSTIN_FELICITY_CONDITIONS member."""
    return isinstance(value, str) and value in AUSTIN_FELICITY_CONDITIONS


def austin_infelicity_class_is_valid(value: object) -> bool:
    """Whether *value* is an AUSTIN_INFELICITY_CLASSES member."""
    return isinstance(value, str) and value in AUSTIN_INFELICITY_CLASSES


def locutionary_level_is_valid(value: object) -> bool:
    """Whether *value* is an AUSTIN_LOCUTIONARY_LEVELS member."""
    return isinstance(value, str) and value in AUSTIN_LOCUTIONARY_LEVELS


def searle_point_is_valid(value: object) -> bool:
    """Whether *value* is an ILLOCUTIONARY_POINTS_SEARLE member."""
    return isinstance(value, str) and value in ILLOCUTIONARY_POINTS_SEARLE


def speech_act_level_is_valid(value: object) -> bool:
    """Whether *value* is a SPEECH_ACT_LEVELS member."""
    return isinstance(value, str) and value in SPEECH_ACT_LEVELS


def cfa_state_is_valid(value: object) -> bool:
    """Whether *value* is a CFA_STATES member."""
    return isinstance(value, str) and value in CFA_STATES


def outcome_illocutionary_point(kind: str) -> str | None:
    """Map OUTCOME_KINDS to Searle point — accepted/hypothesis-changed→assertive.

    Pure, no I/O. ``accepted`` and ``hypothesis-changed`` map to
    ``assertive``/``expressive`` (verdictive), ``blocker-resolved``/
    ``blocker-retired`` to ``declaration``/``commissive``. ``None`` when
    *kind* not in ``OUTCOME_KINDS``.
    """
    if not isinstance(kind, str) or kind not in OUTCOME_KINDS:
        return None
    if kind in ("accepted", "hypothesis-changed"):
        return "assertive"
    return "declaration"


def classify_outcome_felicity(*, header_ok: bool, reference_complete: bool, procedure_exists: bool, persons_appropriate: bool, sincere: bool | None = None, subsequently_honoured: bool | None = None) -> str | None:
    """Classify a wall-outcome publication against Austin A/B/\u0393.

    Returns ``misfire``/``abuse``/``happy`` or ``None`` when locutionary
    check alone is insufficient to judge (\u0393 needs subsequent conduct).
    Pure; does not raise. Mapping: !header_ok/\u2192B.1 flaw (misfire);
    !reference_complete\u2192B.2 hitch (misfire); !procedure_exists\u2192A.1
    misinvocation; !persons_appropriate\u2192A.2 misapplication; sincere is
    False\u2192\u0393.1 abuse; subsequently_honoured is False\u2192\u0393.2 abuse; else happy
    or None when \u0393 is None.
    """
    if not header_ok or not reference_complete or not procedure_exists or not persons_appropriate:
        return "misfire"
    if sincere is False or subsequently_honoured is False:
        return "abuse"
    if sincere is None or subsequently_honoured is None:
        return None
    return "happy"


def cfa_grounding_required(state: str, breakdown: bool) -> bool:
    """Whether CfA requires grounding — per Winograd p.69 l.3650.

    An ``assert`` (statement) in breakdown commits the speaker to a further
    grounding speech act. Pure.
    """
    if not isinstance(state, str) or not isinstance(breakdown, bool):
        return False
    return state == "assert" and breakdown


# --- CloudEvents vocabulary (CNCF CloudEvents v1.0 2019-10-26) — §Context Attributes / §REQUIRED / §OPTIONAL / §Message ---
# Additive typed vocabulary beside OUTCOME_KINDS so a wall-outcome publication
# can be named as a CloudEvent context without changing header regex, decoder
# return type or accepted body shape. Mirrors the C2PA/VC/PROV/SLSA/Austin/AutoGen
# advisory blocks: vocabulary only, decoders stay tolerant prose. Context vs
# Data separation (§Context Attributes) — context inspectable without
# deserializing data — source+id uniqueness invariant (§REQUIRED), specversion
# MUST be "1.0" (§REQUIRED), subject as filter-without-parse (§OPTIONAL),
# structured vs binary as rendering note (§Message/Event Format/Protocol
# Binding). Spec: https://raw.githubusercontent.com/cloudevents/spec/v1.0/spec.md
# (viewer https://github.com/cloudevents/spec/blob/v1.0/spec.md).
# UNACTIVATED: no caller in running pin, no decoder gate, no new bytes until
# a dashboard or store-Census consumer opts in via explicit import.
CLOUDEVENTS_REQUIRED: Final[tuple[str, ...]] = ("id", "source", "specversion", "type")
"""REQUIRED context attributes per CloudEvents §Context Attributes / §REQUIRED —
id (unique in producer), source (URI-reference), specversion (MUST be "1.0"),
type (reverse-DNS SHOULD, producer-defined). source+id MUST be unique."""

CLOUDEVENTS_OPTIONAL: Final[tuple[str, ...]] = ("datacontenttype", "dataschema", "subject", "time")
"""OPTIONAL context attributes per CloudEvents §OPTIONAL — datacontenttype
(RFC 2046), dataschema (URI), subject (in-source subject for suffix filter),
time (RFC 3339). Consumer MAY ignore."""

CLOUDEVENT_PUBLICATION_SPEC_VERSION: Final[str] = "1.0"
"""Publication dialect version per CloudEvents §specversion MUST be "1.0"."""


def cloudevent_required_is_valid(value: object) -> bool:
    """Whether *value* is a CLOUDEVENTS_REQUIRED member — id/source/specversion/type."""
    return isinstance(value, str) and value in CLOUDEVENTS_REQUIRED


def cloudevent_optional_is_valid(value: object) -> bool:
    """Whether *value* is a CLOUDEVENTS_OPTIONAL member — datacontenttype/dataschema/subject/time."""
    return isinstance(value, str) and value in CLOUDEVENTS_OPTIONAL


def publication_context(*, source: str, type: str, id: str, specversion: str = "1.0", subject: str | None = None, time: str | None = None) -> dict[str, str] | None:
    """Map wall-outcome header fields to CloudEvents context for typing/forwarding only.

    source≈role wall, type≈OUTCOME_KINDS kind, id≈digest prefix; subject
    future-names the addressed wall item, time is RFC 3339. Returns None on
    REQUIRED miss; never raises ProtocolError and never gates decode_*.
    Pure, UNACTIVATED — no decoder caller until a dashboard/store-Census
    consumer opts in via explicit import (same posture as Austin/AutoGen blocks).
    """
    if not isinstance(source, str) or not source:
        return None
    if not isinstance(type, str) or type not in OUTCOME_KINDS:
        return None
    if not isinstance(id, str) or not id:
        return None
    if specversion != CLOUDEVENT_PUBLICATION_SPEC_VERSION:
        return None
    ctx: dict[str, str] = {"source": source, "type": type, "id": id, "specversion": specversion}
    if subject is not None:
        if not isinstance(subject, str) or not subject:
            return None
        ctx["subject"] = subject
    if time is not None:
        if not isinstance(time, str) or not time:
            return None
        try:
            decode_timestamp(time)
        except Exception:
            return None
        ctx["time"] = time
    return ctx
