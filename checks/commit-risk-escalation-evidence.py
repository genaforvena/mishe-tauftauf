#!/usr/bin/env python3
"""Detector: every live commit-risk escalation keeps its model evidence.

Since release 8078708e (delivered 2026-11-30T03:34:10Z), an escalation row in
SITE/decision-log/commit-risk.jsonl keeps ``label: null`` and records the
offered answer as ``proposed_label`` with its ``probabilities``. That evidence
is the only way to calibrate the 0.7 threshold later. Earlier rows lack it and
are not a fault; a commit the provider did not answer is not logged at all, so
an empty post-cutoff set means the contract has not been exercised, not that it
holds.

Exit status:
  0  every post-cutoff escalation row carries the evidence
  2  a post-cutoff escalation row lost it, or answers a mind instead of
     leaving ``label: null``
  3  undecidable: no post-cutoff escalation row, or a missing, corrupt or
     unstamped ledger
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import sys
from fractions import Fraction
from pathlib import Path

LEDGER = "decision-log/commit-risk.jsonl"
# Release 8078708e delivered 1796009650.3255117 (2026-11-30T03:34:10Z), the
# first running bytes with proposed-label logging. Fixed because symlink mtime
# moves at every later pin; source: SITE/work/releases/8078708e-...json.
SINCE = 1796009650.3255117
# The lowest cut where the paired offers still show an ordering; above it the
# bands are too thin to read. Reported as evidence, never used to move THRESHOLD.
BAND_CUT = 0.5
# `commit_risk.THRESHOLD`: the score at or above which the model would decide
# instead of escalating. Read as a second, actionable split, never moved here.
GATE_CUT = 0.7
# `commit_risk.ORDINARY_THRESHOLD`: ordinary offers decide at this lower gate.
# Rows it decides (confidence in [0.5, 0.7)) are the gate's own calibration
# sample, reported beside the escalation reading. Legacy decided rows carry
# no proposal and are ignored, not failed: no future write can repair them.
ORDINARY_CUT = 0.5
# The `ordinary` gate is a measured cut, so a move is read off a ladder, not one
# number: at each cut, how many ordinary offers it would decide and how many of
# those a mind confirmed. `ORDINARY_CUT` is the live gate; the others show whether
# a lower cut would gain decisions without losing confirmation. Each cut is split
# by offer text like every other reading here (``CRITERIA_CHANGE``): pooling the
# pre-2026-12-12 rows, which were confirmed 34 of 34 at 0.5, with the current
# text's 88 of 101 lifts every cut's confirmation (Fisher p 0.04 at 0.5).
ORDINARY_LADDER = (0.3, 0.4, ORDINARY_CUT, 0.6)
# `commit_risk_outcomes.WINDOW`: the age after which the hourly duty scores a row. Read
# here only to say how much of the band is still unscored.
OUTCOME_WINDOW_H = 72

# `commit_risk.CRITERIA` changed text on 2026-12-12 (fe7e5ebfe), first running in
# release 385ae1456, delivered 1797047451.7955167 (work/releases/385ae145…json).
# A paired row's offer came from the text live when the duty classified it, so the
# two sides are reported apart: pooling them would silently mix two questions.
CRITERIA_CHANGE = 1797047451.7955167
# `commit_risk_outcomes.SCORED`: the two measured outcomes the hourly duty joins to
# a row. ``followed`` means a later fix or revert touched the same paths.
SCORED = ("clean", "followed")
FOLLOWED = "followed"
# `decision_provider.UNCLEAR`: the escape label a mind records when no criterion fits.
# Mirrored here so the check stays importable without the package, like ``SCORED``.
ESCAPE_LABEL = "unclear"
OK, FAIL, UNKNOWN = 0, 2, 3

def _upper_tail(hits: int, rows: int, other_hits: int, other_rows: int) -> float:
    """P(this side's followed count >= observed) with both sides' totals fixed.

    The band-versus-gate control compares two followed counts, and the raw split
    reads as a reversal even when the sample cannot tell it from chance: 3 of 23 in
    the band against 41 of 437 at the gate is one-sided p 0.38. The null is the
    hypergeometric draw of which rows followed, so the marginals stay as observed.
    """
    total, all_hits = rows + other_rows, hits + other_hits
    if not rows or not other_rows or not all_hits or all_hits == total:
        return 1.0
    return sum(math.comb(all_hits, i) * math.comb(total - all_hits, rows - i)
               for i in range(hits, min(all_hits, rows) + 1)) / math.comb(total, rows)


def _band_against_gate(aged: list[tuple[float, bool]]) -> str:
    """Follow-up count for aged ordinary rows: the 0.5-0.7 band against the 0.7 gate's rows.

    The band's own outcome count has a small ceiling by construction (every band row is
    also a 0.5-cut row), so the question a threshold move asks is whether the rows the
    low gate decides behave worse than the rows the model decides itself. Both sides are
    already aged, so the counts are like for like. A row offered below the low gate keeps
    ``label: null``, so there is no aged set below it to compare with and none is printed.
    The tail is printed beside the split so "the band follows more" is a number, not a
    reading of two fractions.
    """
    band = [hit for value, hit in aged if ORDINARY_CUT <= value < GATE_CUT]
    gate = [hit for value, hit in aged if value >= GATE_CUT]
    tail = _upper_tail(sum(band), len(band), sum(gate), len(gate))
    shown = "p<0.001" if tail < 0.001 else f"p={tail:.3f}"
    return (f"{sum(band)} of {len(band)} followed in the band, {sum(gate)} of {len(gate)} at the "
            f"{GATE_CUT:g} gate (one-sided {shown} on the band following more)")


def _reject_constant(name):
    raise ValueError(f"non-finite JSON constant {name}")


def _rows(path):
    """Parsed JSON rows; ValueError on a missing, corrupt or non-object line."""
    if not path.is_file():
        raise ValueError(f"{path} missing")
    rows = []
    with path.open(encoding="utf-8") as stream:
        for number, line in enumerate(stream, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line, parse_constant=_reject_constant)
            except ValueError as exc:
                raise ValueError(f"{path}:{number}: {exc}") from exc
            if not isinstance(row, dict):
                raise ValueError(f"{path}:{number}: row is not an object")
            rows.append(row)
    return rows


def _time(row, path):
    at = row.get("at")
    if isinstance(at, bool) or not isinstance(at, (int, float)) or not math.isfinite(at):
        raise ValueError(f"{path}: escalation row has no finite 'at': {row.get('sha')!r}")
    return at

def _bands(pairs: list[tuple[float, bool]], cut: float = BAND_CUT) -> tuple[int, int, int, int, float]:
    """(low rows, low agreements, high rows, high agreements, one-sided p) at ``cut``.

    The p is exact under the same shuffle null as ``_chance_agreement`` applied to
    the agreement indicators: given the total agreements, how often the high band
    agrees at least this much when the rows are dealt at random. It says the
    ordering is not noise, not that a band is calibrated; a tiny sample stays tiny
    whatever the p. The two nulls are not the same test: ``_chance_agreement``
    permutes final labels, so the agreement probability depends on the offered
    label and final-label frequencies, while this hypergeometric one treats the
    indicators as exchangeable. When offered labels differ across bands the
    exchangeability is an approximation, so read the p as a band-ordering signal,
    not as that permutation null.
    """
    low = [(value, hit) for value, hit in pairs if value < cut]
    high = [(value, hit) for value, hit in pairs if value >= cut]
    total, agreed, n, k = len(pairs), sum(hit for _, hit in pairs), len(high), sum(hit for _, hit in high)
    total_ways = math.comb(total, n)
    tail = sum(math.comb(agreed, i) * math.comb(total - agreed, n - i)
               for i in range(k, min(agreed, n) + 1))
    return len(low), sum(hit for _, hit in low), n, k, tail / total_ways


def _bands_below(pairs: list[tuple[float, bool]], cut: float = BAND_CUT) -> tuple[int, int, int, int, float]:
    """(low rows, low hits, high rows, high hits, one-sided p) with the tail on the low side.

    ``_bands`` asks how often the high band hits *at least* this much, which is the
    agreement question. A consequence count reads the other way: fewer ``followed``
    rows above the cut is the good outcome, so the tail is P(high hits <= observed)
    under the same shuffle null. Without it, a 3-versus-10 split on 133 rows reads as
    a reversal when the sample cannot tell it from chance.
    """
    low = [hit for value, hit in pairs if value < cut]
    high = [hit for value, hit in pairs if value >= cut]
    total, hits, n, k = len(pairs), sum(hit for _, hit in pairs), len(high), sum(high)
    tail = sum(math.comb(hits, i) * math.comb(total - hits, n - i) for i in range(k + 1))
    return len(low), sum(low), n, k, tail / math.comb(total, n)


def _constant(pairs: list[tuple[float, bool]], cut: float, majority: str,
              finals: list[str]) -> tuple[int, int]:
    """(below, at or above) rows a constant ``majority`` answer would agree with at ``cut``.

    ``pairs`` is aligned with ``finals`` row by row. The band p says the ordering is
    not noise; this says whether the offer beats always answering the majority label,
    which the raw agreement hides: on 2026-12-12 (95 pairs, constant 'ordinary') the
    offer beat the constant by 2 to 4 rows above every cut from 0.4 to 0.65 and trailed
    it by 0 to 2 rows below, so "orders at 0.5" is not "better than a constant at 0.5".
    """
    below = sum(1 for (value, _), final in zip(pairs, finals) if value < cut and final == majority)
    above = sum(1 for (value, _), final in zip(pairs, finals) if value >= cut and final == majority)
    return below, above


def _tail_at(hits: int, rows: int, rate: float) -> float:
    """P(X <= hits) for X ~ Binomial(rows, rate); 1.0 with no rows.

    The 80% line for the band's paired agreement is a hypothesis about the low
    gate, not a cut a reader can judge from 25 of 32 by eye: at a true 0.8 that
    count happens 46% of the time, so the line has not been separated from yet.
    Printed beside the count so the judgment is a number, not arithmetic in a
    mind's head. It is a single-look p-value: reading it at every new paired row
    and firing at 0.05 inflates the false fire (optional stopping; 11% by 200
    rows under a true 80% gate), so docs/decision-rungs.md uses 0.01 under
    repeated reading.
    """
    if rows <= 0:
        return 1.0
    return min(1.0, sum(math.comb(rows, k) * rate ** k * (1 - rate) ** (rows - k)
                       for k in range(hits + 1)))


def _fisher(a: int, b: int, c: int, d: int) -> float:
    """Two-sided Fisher exact p for a 2x2 table, summing outcomes no likelier than observed.

    The agreement bands test an *ordering* by cut; this tests a partition that has no
    ordering, such as "the mind chose the escape label" against "it chose a named one".
    A table with an empty margin has no comparison and reads p 1.
    """
    n = a + b + c + d
    if not a + b or not c + d or not a + c or not b + d:
        return 1.0
    def mass(x: int) -> float:
        return math.comb(a + b, x) * math.comb(c + d, a + c - x) / math.comb(n, a + c)
    observed = mass(a)
    low = max(0, a + c - (c + d))
    return min(1.0, sum(mass(x) for x in range(low, min(a + b, a + c) + 1) if mass(x) <= observed * (1 + 1e-9)))


def _stratified_fisher(strata: dict[str, list[int]]) -> tuple[int, int, int, int, float]:
    """(escape followed, escape rows, named followed, named rows, two-sided exact p) within bands.

    ``_fisher`` pools every row into one 2x2 table, which is only valid if the escape
    and named rows have the same confidence mix. They do not: a mind records
    ``unclear`` mostly at middling offers, and consequence is band-dependent, so a
    pooled p can be the mix rather than the label. Each stratum is its own table
    (escape vs named, followed vs not), and the exact null is the convolution of the
    per-stratum hypergeometric distributions over the total escape-followed count:
    the probability of each total under fixed margins within every band. Two-sided,
    summing totals no likelier than observed, the same rule as ``_fisher``. A table
    with an empty margin is skipped; with no table left the split has no comparison.
    """
    tables = [table for table in strata.values() if table[1] and table[3]]
    if not tables:
        return 0, 0, 0, 0, 1.0
    dist = {0: 1}
    observed = 0
    for escape_hit, escape_n, named_hit, named_n in tables:
        observed += escape_hit
        total, drawn, hits = escape_n + named_n, escape_n, escape_hit + named_hit
        ways = {x: math.comb(hits, x) * math.comb(total - hits, drawn - x)
                for x in range(max(0, hits - named_n), min(hits, drawn) + 1)}
        next_dist: dict[int, int] = {}
        for so_far, count in dist.items():
            for x, w in ways.items():
                next_dist[so_far + x] = next_dist.get(so_far + x, 0) + count * w
        dist = next_dist
    point = dist.get(observed, 0)
    tail = sum(w for w in dist.values() if w <= point * (1 + 1e-9))
    return (sum(t[0] for t in tables), sum(t[1] for t in tables),
            sum(t[2] for t in tables), sum(t[3] for t in tables),
            min(1.0, tail / sum(dist.values())))

def _gate_cut(pairs: list[tuple[float, bool]], gate: float) -> tuple[int, int, int, int, float]:
    """The same split at the gate's own threshold, where a score would start deciding.

    The 0.5 cut is a reading cut chosen to keep both bands populated; the gate cut
    asks the actionable question instead: at the score that would have let the model
    decide, does agreement hold or collapse? Reported beside the 0.5 line, never used
    to move ``THRESHOLD``. The gate reads the service's ``confidence``, not the chosen
    option's probability, so both lines are printed and the difference stays visible.
    """
    return _bands(pairs, gate)


def _brier(rows: list[tuple[dict, str]]) -> tuple[float, int, float, float]:
    """(Brier score, rows, majority one-hot, label-frequency record) for the records.

    Agreement counts only the offered label, so a row that offered the wrong label
    but put most of its mass on the mind's answer scores exactly like one that was
    confident and wrong: the single number the threshold reads hides the shape of the
    distribution. The Brier score sums, over every option in the record plus the
    mind's label, the squared error of the probability against the one-hot outcome,
    and averages over rows. Lower is better, and the two baselines that say whether
    the record carries anything are computed on the same rows: always naming the
    most common final label, and answering the final-label frequencies. Read the
    score against both, because they order differently with the label mix: a score
    above the frequency baseline is worse than knowing nothing but the base rates,
    and one above the majority one-hot is worse than one constant word. Rows whose
    record is not an object of finite numbers are left out of every figure rather
    than counted as perfect.
    """
    total = 0.0
    counted = 0
    kept: list[tuple[dict[str, float], str]] = []
    for probabilities, final in rows:
        values = {str(option): value for option, value in probabilities.items()
                  if isinstance(value, (int, float)) and not isinstance(value, bool)
                  and math.isfinite(value)}
        if not values:
            continue
        kept.append((values, final))
        counted += 1
    if not counted:
        return 0.0, 0, 0.0, 0.0
    for values, final in kept:
        total += sum((values.get(option, 0.0) - (1.0 if option == final else 0.0)) ** 2
                     for option in set(values) | {final})
    counts = collections.Counter(final for _, final in kept)
    majority = counts.most_common(1)[0][0]
    frequency = {option: n / counted for option, n in counts.items()}
    one_hot = 0.0
    at_frequency = 0.0
    for values, final in kept:
        one_hot += sum(((1.0 if option == majority else 0.0) - (1.0 if option == final else 0.0)) ** 2
                       for option in set(values) | {final, majority})
        at_frequency += sum((frequency.get(option, 0.0) - (1.0 if option == final else 0.0)) ** 2
                            for option in set(values) | {final})
    return total / counted, counted, one_hot / counted, at_frequency / counted


def _chance_agreement(proposed: list[str], finals: list[str]) -> tuple[float, float]:
    """(expected agreements, one-sided p) if ``finals`` were shuffled across rows.

    Exact permutation null: every assignment of the final-label multiset to the
    paired rows is equally likely. The null is computed from its factorial
    moments in closed form (see below), not by walking assignments, so the cost
    is quadratic in the paired rows and a growing ledger cannot push the check
    past the runner's per-check bound. The p-value is P(agreements >= observed),
    so a small value is what would argue the model's offer separates from the
    paired minds' labels. Nothing decides from these numbers; they are the
    calibration evidence.
    """
    observed = sum(1 for p, f in zip(proposed, finals) if p == f)
    remaining = collections.Counter(finals)
    labels = sorted(remaining)
    # Exact, without enumerating assignments.  S is the number of rows whose
    # shuffled final label equals that row's offer; its j-th factorial moment is
    # E[C(S, j)] = B_j (N-j)! / N!, where B_j sums over the ways to pick j rows
    # and the labels they are matched to (a rencontres count for repeated
    # labels: t_i of label i, weight C(o_i, t_i) C(c_i, t_i) t_i!).  B is the
    # product of one polynomial per label, so the cost is O(m N^2) -- the earlier
    # walk over every remaining multiset cost prod(c_i + 1) states and grew
    # superquadratically: 62k states at 38 s on the 2026-12-18 ledger, 3 m 54 s
    # for 174 rows, past the observer runner's 180 s per-check bound, so the
    # entry read UNKNOWN every cycle.  The tail is then exact:
    # P(S >= s) = sum_{j >= s} (-1)^(j-s) C(j-1, s-1) E[C(S, j)].
    offers = collections.Counter(proposed)
    moments = [1]
    for label in sorted(set(labels) | set(offers)):
        o_i, c_i = offers.get(label, 0), remaining.get(label, 0)
        degree = min(o_i, c_i)
        weight = [math.comb(o_i, t) * math.comb(c_i, t) * math.factorial(t)
                  for t in range(degree + 1)]
        grown = [0] * (len(moments) + degree)
        for power, ways in enumerate(moments):
            if ways:
                for t, w in enumerate(weight):
                    if w:
                        grown[power + t] += ways * w
        moments = grown
    rows = len(proposed)
    if len(moments) < 2:
        # No offer can ever match a shuffled final: one row, or disjoint labels.
        return 0.0, (1.0 if observed == 0 else 0.0)
    expected = moments[1] / rows
    if observed <= 0:
        return float(expected), 1.0
    # Exact rationals: B_j reaches N!-scale, so a float ratio overflows the numerator
    # long before the tail itself does (a 174-row ledger gave -2.4e7 under floats).
    total = math.factorial(rows)
    tail = Fraction(0)
    for j in range(observed, len(moments)):
        if moments[j]:
            term = Fraction(math.comb(j - 1, observed - 1) * moments[j]
                            * math.factorial(rows - j), total)
            tail += term if (j - observed) % 2 == 0 else -term
    return float(expected), float(tail)

def effective_label(row: dict):
    """The calibration label for a row: an ``independent_label`` recorded after
    pairing takes precedence, else the recorded ``final_label``. The original label
    stays on the row as evidence (``commit_risk.record_independent_read``)."""
    independent = row.get("independent_label")
    if independent is not None:
        return independent
    return row.get("final_label")


def _band_row(row: dict) -> bool:
    """A post-cutoff row the 0.5 ordinary gate decided, with its model proposal.

    Legacy decided rows predate proposal retention and stay out; namely one predicate
    here so the evidence check and the gate-trigger signal cannot pick different rows.
    """
    return (row.get("source") == "system1" and row.get("label") == "ordinary"
            and isinstance(row.get("proposed_label"), str) and row.get("proposed_label").strip()
            and isinstance(row.get("confidence"), (int, float))
            and not isinstance(row.get("confidence"), bool)
            and ORDINARY_CUT <= float(row["confidence"]) < GATE_CUT)


def _aged_ordinary(rows: list[dict]) -> list[tuple[float, bool]]:
    """Aged ordinary rows (confidence, followed) across both sides of the gate."""
    return [(float(row["confidence"]), row["outcome"] == FOLLOWED) for row in rows
            if row.get("source") == "system1" and row.get("label") == "ordinary"
            and row.get("outcome") in SCORED
            and isinstance(row.get("confidence"), (int, float))
            and not isinstance(row.get("confidence"), bool)]


def band_evidence(home: Path, since: float = SINCE
                  ) -> tuple[list[dict], list[dict], list[tuple[float, bool]]]:
    """Samples behind the ordinary-gate decision rule: (paired band rows, scored band
    rows, aged ordinary rows). Raises OSError/ValueError on an unreadable ledger, the
    same errors ``evaluate`` reports as UNKNOWN, so the trigger signal reuses this
    selection instead of re-deriving it."""
    path = home / LEDGER
    all_rows = _rows(path)
    decided_band = [row for row in all_rows
                    if _time(row, path) >= since and _band_row(row)]
    paired = [row for row in decided_band
              if isinstance(effective_label(row), str) and effective_label(row).strip()]
    scored = [row for row in decided_band if row.get("outcome") in SCORED]
    return paired, scored, _aged_ordinary(all_rows)


def evaluate(home: Path, since: float = SINCE) -> tuple[int, str]:
    """(code, verdict) for the logging contract, without raising."""
    path = home / LEDGER
    try:
        all_rows = _rows(path)
        selected = []
        decided_band: list[tuple] = []
        decided_rows: list[dict] = []
        for row in all_rows:
            at = _time(row, path)
            if at < since:
                continue
            if row.get("source") == "escalate":
                selected.append((row, at))
            if row.get("source") == "system1" and isinstance(row.get("label"), str) and row["label"].strip():
                decided_rows.append(row)
            if _band_row(row):
                decided_band.append(row)
    except (OSError, ValueError) as exc:
        return UNKNOWN, f"{exc}; cannot decide the escalation-evidence contract"
    # Decided rows are the model's own answers, and their per-label pairing is what
    # calibrates a label's gate above 0.7. A weak label must stay visible beside the
    # pooled escalation rate, so count every decided label, including legacy rows
    # that predate proposal retention. ``final_label`` is a mind's confirmation of
    # the decided ``label``, not ``proposed_label``.
    decided_by_label: dict[str, list[int]] = {}
    decided_paired = decided_agree = 0
    for row in decided_rows:
        label = row["label"]
        tally = decided_by_label.setdefault(label, [0, 0, 0])
        tally[2] += 1
        for field_name in ("final_label", "independent_label"):
            value = row.get(field_name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                return FAIL, f"{row.get('sha', '<no sha>')}: decided row {field_name} is not a label string"
        final_label = effective_label(row)
        if final_label is None:
            continue
        tally[0] += 1
        tally[1] += final_label == label
        decided_paired += 1
        decided_agree += final_label == label
    decided_split = ", ".join(
        f"`{label}` {agree} of {paired} paired ({decided} decided)"
        for label, (paired, agree, decided) in sorted(
            decided_by_label.items(), key=lambda item: (-item[1][0], item[0])))
    decided_detail = (
        f"; decided system1 rows: {len(decided_rows)} row(s), {decided_paired} paired, "
        f"{decided_agree} agree (by label {decided_split})" if decided_rows else "")
    band_paired = [row for row in decided_band
                   if isinstance(effective_label(row), str) and effective_label(row).strip()]
    band_agree = sum(1 for row in band_paired if effective_label(row) == row["proposed_label"])
    # Per-offer split: the band's threshold is the 0.50 ordinary gate, but a band
    # row can propose another label, and one pooled agreement rate would let
    # ordinary's strong record hide a weak label (or the reverse). Keyed by the
    # offer, values are (agree, paired).
    band_by_offer: dict[str, list[int]] = {}
    for row in band_paired:
        tally = band_by_offer.setdefault(row["proposed_label"], [0, 0])
        tally[0] += effective_label(row) == row["proposed_label"]
        tally[1] += 1
    # The band's consequence side fills by itself: the hourly duty scores every aged
    # row's fix-or-revert outcome, while agreement waits for a mind to pair it. Counting
    # it here keeps "0 of 0 agree" from reading as unmeasured when outcomes exist.
    band_scored = [row for row in decided_band if row.get("outcome") in SCORED]
    band_followed = sum(1 for row in band_scored if row["outcome"] == FOLLOWED)
    # The band's outcome count is the number a threshold move reads, and on its own it
    # cannot move: the band is a slice of the 0.5 cut, so its follow-up rate is bounded by
    # that cut's. The honest control is the rows *around* it, aged inside the same 72 h
    # window, split by whether the gate would have decided them. Pending rows stay out of
    # both sides, so "0 of 2 followed" prints with the age of the sample it came from.
    aged_offers = _aged_ordinary(all_rows)
    aged_pending = sum(1 for row in decided_band if row.get("outcome") not in SCORED)
    offer_split = (", ".join(f"`{offer}` {agree} of {paired}" for offer, (agree, paired)
                             in sorted(band_by_offer.items())) or "none paired")
    band_detail = (f"; decided ordinary at {ORDINARY_CUT:g}-{GATE_CUT:g} gate: {len(decided_band)} row(s), "
                   f"{len(band_paired)} paired, {band_agree} of {len(band_paired)} agree "
                   f"(by offer {offer_split}), at the 80% line P(X<={band_agree}) = "
                   f"{_tail_at(band_agree, len(band_paired), 0.8):.2f}, "
                   f"by outcome {band_followed} of {len(band_scored)} followed ({aged_pending} still inside the "
                   f"{OUTCOME_WINDOW_H} h window; lower is better), "
                   f"against aged ordinary rows: {_band_against_gate(aged_offers)}")
    calibrated = agree = 0
    disagreements: list[float] = []
    bands: list[tuple[float, bool]] = []
    band_finals: list[str] = []
    prob_bands: list[tuple[float, bool]] = []
    prob_disagreements: list[float] = []
    # The `ordinary` ladder's population: every paired row whose offer was `ordinary`,
    # from either source, tagged with its offer-text era. Reading only escalation rows
    # froze the 0.5 and 0.6 lines at the pre-gate sample once the 0.50 gate landed
    # (ae4191b56, 2026-12-15): an ordinary offer at or above it is now a decided
    # `system1` row, which the escalation loop never sees. The era tag keeps the two
    # texts apart, as every other reading does: the old text's rows were confirmed
    # 34 of 34 at 0.5, so pooling them lifts every cut's confirmation.
    ordinary_offers = [(float(row["confidence"]), effective_label(row) == row["proposed_label"],
                        at >= CRITERIA_CHANGE)
                       for row, at in ((row, _time(row, path)) for row in all_rows)
                       if row.get("proposed_label") == "ordinary"
                       and isinstance(effective_label(row), str) and effective_label(row).strip()
                       and isinstance(row.get("confidence"), (int, float))
                       and not isinstance(row.get("confidence"), bool)]
    proposed_labels: list[str] = []
    final_labels: list[str] = []
    outcome_bands: list[tuple[float, bool]] = []
    # (probability record, mind's label) per paired row, for the Brier score: the
    # agreement count reads only the offered label, and this reads the whole record.
    brier_rows: list[tuple[dict, str]] = []
    # The mind's escape label is a partition no confidence band can express: "none of
    # these fit" is not a low-confidence named answer. Scored paired rows are split on
    # it directly, [escape followed, escape scored, named followed, named scored], so
    # the split survives the pooling of the escape answer into the agreement count.
    escape_outcomes = [0, 0, 0, 0]
    # Per confidence band: [escape followed, escape rows, named followed, named rows],
    # for the stratified p beside the pooled one.
    escape_strata: dict[str, list[int]] = {}
    offers: dict[str, list[int]] = {}
    offer_confidences: dict[str, list[float]] = {}
    # Per offer and offer-text era: [paired, agree]. The by-offer line pools the two
    # texts, and an offer minds most disagree with can read worse after a text
    # change, which is a criteria-text question, not a threshold one.
    offer_sides: dict[str, dict[str, list[int]]] = {}
    offer_probabilities: dict[str, list[float]] = {}
    # [paired, agree, unpaired, at the gate]: an unpaired count keeps "no row yet"
    # apart from "rows waiting for a mind", so "0 of 0" cannot read as measured
    # agreement, and the gate count is the sample a threshold change waits on.
    text_sides: dict[str, list[int]] = {"old": [0, 0, 0, 0], "new": [0, 0, 0, 0]}
    # Each text era's own (confidence, agree) pairs. The pooled 0.5-cut band can be
    # entirely one era's doing: a separation that vanished after a criteria change
    # still reads p small in the pool, so the era's p is printed beside its count.
    era_bands: dict[str, list[tuple[float, bool]]] = {"old": [], "new": []}

    if not selected:
        return UNKNOWN, (f"no escalation row stamped after {since:.3f} in {path}; "
                         f"the proposed-label contract has not been exercised{band_detail}")

    for row, at in selected:
        sha = str(row.get("sha", "<no sha>"))
        if row.get("label") is not None:
            return FAIL, f"{sha}: escalation row answers label={row['label']!r}; a mind must still decide it"
        proposed = row.get("proposed_label")
        if not isinstance(proposed, str) or not proposed.strip():
            return FAIL, f"{sha}: escalation row has no proposed_label string; threshold calibration loses this answer"
        probabilities = row.get("probabilities")
        if not isinstance(probabilities, dict) or not probabilities:
            return FAIL, f"{sha}: escalation row has no probabilities record; threshold calibration loses this answer"
        for field_name in ("final_label", "independent_label"):
            value = row.get(field_name)
            if value is not None and (not isinstance(value, str) or not value.strip()):
                return FAIL, f"{sha}: {field_name} is not a label string; calibration loses this outcome"
        final_label = effective_label(row)
        if final_label is not None:
            calibrated += 1
            brier_rows.append((probabilities, final_label))
            proposed_labels.append(proposed)
            final_labels.append(final_label)
            hit = final_label == proposed
            side = text_sides["new" if at >= CRITERIA_CHANGE else "old"]
            side[0] += 1
            side[1] += hit
            confidence = row.get("confidence")
            known = isinstance(confidence, (int, float)) and not isinstance(confidence, bool)
            if known:
                bands.append((float(confidence), hit))
                # A row at or above the gate is the only kind that can calibrate it:
                # no row under the current text has reached it, so the per-era count
                # is what a threshold change waits on, not the pooled band.
                if float(confidence) >= GATE_CUT:
                    side[3] += 1
                era_bands["new" if at >= CRITERIA_CHANGE else "old"].append((float(confidence), hit))
                # Row-aligned with ``bands`` for the constant-answer baseline.
                band_finals.append(final_label)
            # The gate reads ``confidence``, but the calibration question is about the
            # chosen option's own probability: the two are different scales, so both
            # are reported and a high-probability override is not hidden by a low
            # confidence summary.
            chosen = probabilities.get(proposed)
            prob = float(chosen) if isinstance(chosen, (int, float)) and not isinstance(chosen, bool) else None
            if prob is not None:
                prob_bands.append((prob, hit))
                if not hit:
                    prob_disagreements.append(prob)
            if hit:
                agree += 1
            elif known:
                # A disagreement at high offered confidence is what would move the
                # threshold up; at low confidence it argues the band is already
                # escalated correctly. The numbers, not a verdict, are the output.
                disagreements.append(float(confidence))
            per_offer = offers.setdefault(proposed, [0, 0])
            per_offer[0] += 1
            per_offer[1] += hit
            side = offer_sides.setdefault(proposed, {"old": [0, 0], "new": [0, 0]})[
                "new" if at >= CRITERIA_CHANGE else "old"]
            side[0] += 1
            side[1] += hit
            if known:
                offer_confidences.setdefault(proposed, []).append(float(confidence))
            if prob is not None:
                offer_probabilities.setdefault(proposed, []).append(prob)
        else:
            text_sides["new" if at >= CRITERIA_CHANGE else "old"][2] += 1
        # A paired offer is calibrated against a mind's label; only the later
        # fix-or-revert outcome says whether that label was right. Joined here on the
        # same rows, banded by the same confidence, so a gate move can be read against
        # consequence instead of agreement. ``followed`` means a later commit fixed or
        # reverted the same paths, so lower is better.
        outcome = row.get("outcome")
        if final_label is not None and outcome in SCORED and known:
            outcome_bands.append((float(confidence), outcome == FOLLOWED))
        if final_label is not None and outcome in SCORED:
            # Independent of ``known``: the escape split is a partition of labels, not
            # a band by confidence, so a scored paired row without a confidence still
            # counts on the side its final label names.
            escape = final_label == ESCAPE_LABEL
            escape_outcomes[0] += escape and outcome == FOLLOWED
            escape_outcomes[1] += escape
            escape_outcomes[2] += not escape and outcome == FOLLOWED
            escape_outcomes[3] += not escape
            # The same rows, kept apart by offered confidence: the pooled table above
            # is only valid when escape and named rows share a confidence mix, and a
            # consequence rate that moves with confidence makes a mix alone look
            # like a label effect. ``none`` holds rows without a confidence.
            if not known:
                band = "none"
            elif float(confidence) >= GATE_CUT:
                band = f">={GATE_CUT:g}"
            elif float(confidence) >= BAND_CUT:
                band = f"{BAND_CUT:g}-{GATE_CUT:g}"
            else:
                band = f"<{BAND_CUT:g}"
            table = escape_strata.setdefault(band, [0, 0, 0, 0])
            table[0 if escape else 2] += outcome == FOLLOWED
            table[1 if escape else 3] += 1

    # "newest" is the last offer, not the last pairing: the wall reads it to decide
    # whether the paired sample has moved since its last measurement, so it must
    # move on every new row. The newest paired row is named separately.
    newest = max(at for _, at in selected)
    newest_paired = max((at for row, at in selected if row.get("final_label") is not None), default=None)
    detail = (f"{len(selected)} post-cutoff escalation row(s) keep label: null with proposed_label "
              f"and probabilities; {calibrated} paired with a mind's final label")
    if calibrated:
        expected, p_value = _chance_agreement(proposed_labels, final_labels)
        shown = (f"p={p_value:.2f}" if p_value >= 0.01 else
                 "p<0.001" if p_value < 0.001 else "p<0.01")
        detail += (f" ({agree} agree with the offer, {calibrated - agree} disagree, "
                   f"{expected:.1f} expected by chance, one-sided {shown}")
        if disagreements:
            detail += f"; disagree at offered confidence {', '.join(f'{c:.2f}' for c in sorted(disagreements))}"
        detail += ")"
        # The permutation null asks whether the offer knows *which* row is which.
        # A constant answer to the most common final label scores the same when the
        # offer mostly repeats that label, so the majority baseline is reported
        # beside it: agreement above chance is not evidence of skill above a constant.
        counts = collections.Counter(final_labels)
        majority_label, majority_hits = counts.most_common(1)[0]
        detail += (f"; a constant {majority_label!r} would agree {majority_hits} "
                   f"({majority_hits / calibrated:.2f})")
        brier, brier_n, one_hot_brier, frequency_brier = _brier(brier_rows)
        detail += (f"; Brier {brier:.3f} over {brier_n} probability record(s) "
                   f"(lower is better; {one_hot_brier:.3f} for a constant {majority_label!r}, "
                   f"{frequency_brier:.3f} at the label frequencies)")
        old, new = text_sides["old"], text_sides["new"]
        # The pooled 0.5-cut band can be one era's doing, so each era's own band p is
        # printed beside its agree count: a separation that vanished after the text
        # change must not read as a live one through the pool.
        def _era(label: str, name: str) -> str:
            pairs = era_bands[name]
            if not pairs:
                return f"{label} 0 paired"
            low_n, low_hit, high_n, high_hit, era_p = _bands(pairs)
            return (f"{label} {high_hit} of {high_n} at or above {BAND_CUT:g} agree against "
                    f"{low_hit} of {low_n} below (p={era_p:.2f})")
        detail += (f"; paired by offer text: old {old[1]} of {old[0]} agree ({old[2]} unpaired, "
                   f"{old[3]} at the {GATE_CUT:g} gate), 2026-12-12 text {new[1]} of {new[0]} agree "
                   f"({new[2]} unpaired, {new[3]} at the {GATE_CUT:g} gate)")
        detail += f"; at the {BAND_CUT:g} cut by text: {_era('old', 'old')}, {_era('2026-12-12 text', 'new')}"
        # Raw agreement hides which offers minds accept: the same total can be one
        # reliable label and one that minds override. Each offer is reported with
        # its paired count so a weak criteria text is visible, not averaged away,
        # and with the confidence range it was offered at: an offer minds override
        # only at low confidence argues the threshold is already escalating it
        # correctly, while a high-confidence override argues the criteria text.
        def _offer(label: str) -> str:
            count, hit = offers[label]
            seen = offer_confidences.get(label)
            span = "" if not seen else (
                f" at {min(seen):.2f}" if min(seen) == max(seen) else f" at {min(seen):.2f}-{max(seen):.2f}")
            chosen = offer_probabilities.get(label)
            prob = "" if not chosen else (
                f" chosen {min(chosen):.2f}" if min(chosen) == max(chosen) else
                f" chosen {min(chosen):.2f}-{max(chosen):.2f}")
            sides = offer_sides.get(label, {})
            old, new = sides.get("old", [0, 0]), sides.get("new", [0, 0])
            # Only when both texts offer this label: one side alone is the pooled count.
            split = (f" (old {old[1]} of {old[0]}, 2026-12-12 text {new[1]} of {new[0]})"
                     if old[0] and new[0] else "")
            return f"{label!r} {hit} of {count} agree{span}{prob}{split}"
        detail += "; by offer " + ", ".join(
            _offer(label) for label in sorted(offers, key=lambda item: (-offers[item][0], item)))
        if bands:
            # Each band also carries what a constant answer to the majority final label
            # would agree, on the same rows: the p says the ordering is not noise, the
            # constant says whether the offer is better than always naming the common
            # label. On 2026-12-12 the offer trails the constant below 0.5 and leads it
            # above, so neither number alone decides a threshold.
            majority = collections.Counter(final_labels).most_common(1)[0][0]
            low_n, low_hit, high_n, high_hit, band_p = _bands(bands)
            const_low, const_high = _constant(bands, BAND_CUT, majority, band_finals)
            detail += (f"; at the {BAND_CUT:g} cut {low_hit} of {low_n} below agree and "
                       f"{high_hit} of {high_n} at or above (one-sided p={band_p:.3f}; "
                       f"a constant {majority!r} agrees {const_low} and {const_high})")
            low_n, low_hit, high_n, high_hit, band_p = _gate_cut(bands, GATE_CUT)
            const_low, const_high = _constant(bands, GATE_CUT, majority, band_finals)
            detail += (f"; at the {GATE_CUT:g} gate cut {low_hit} of {low_n} below agree and "
                       f"{high_hit} of {high_n} at or above (one-sided p={band_p:.3f}; "
                       f"a constant {majority!r} agrees {const_low} and {const_high})")
        if prob_bands:
            low_n, low_hit, high_n, high_hit, band_p = _bands(prob_bands)
            detail += (f"; by chosen probability at the {BAND_CUT:g} cut {low_hit} of {low_n} below agree and "
                       f"{high_hit} of {high_n} at or above (one-sided p={band_p:.3f})")
            low_n, low_hit, high_n, high_hit, band_p = _gate_cut(prob_bands, GATE_CUT)
            detail += (f"; by chosen probability at the {GATE_CUT:g} gate cut {low_hit} of {low_n} below agree and "
                       f"{high_hit} of {high_n} at or above (one-sided p={band_p:.3f})")
            if prob_disagreements:
                detail += f"; disagree at chosen probability {', '.join(f'{p:.2f}' for p in sorted(prob_disagreements))}"
        if ordinary_offers:
            # Both texts printed for each cut, with the two-sided Fisher p on the split:
            # the cut question ("would a cut gain decisions without losing confirmation")
            # is asked of the current text, and the old side's perfect record must not
            # answer it. A cut with one era only prints that era, and a split with an
            # empty margin reads p 1 as elsewhere.
            def _ladder(cut: float) -> str:
                old = [hit for confidence, hit, is_new in ordinary_offers
                       if confidence >= cut and not is_new]
                new = [hit for confidence, hit, is_new in ordinary_offers
                       if confidence >= cut and is_new]
                total = f"{sum(old + new)} of {len(old + new)}"
                # A cut with one era only prints that era's count: a parenthetical
                # repeating the same number (and p 1 on an empty margin) is noise.
                if not old or not new:
                    return f"{cut:g}: {total}"
                split_p = _fisher(sum(old), len(old) - sum(old), sum(new), len(new) - sum(new))
                return (f"{cut:g}: {total} (old {sum(old)} of {len(old)}, 2026-12-12 text "
                        f"{sum(new)} of {len(new)}; two-sided p={split_p:.3f})")
            detail += ("; `ordinary` offers by cut (" + ", ".join(_ladder(cut) for cut in ORDINARY_LADDER)
                       + " confirmed)")
        if outcome_bands:
            # Scored rows only: a row whose 72 h window has not closed has no outcome,
            # so it is left out rather than counted clean. Lower is better here, the
            # opposite of the agreement bands above, so the counts read followed of
            # scored, never agree, and the p is the low-side tail: a small value is what
            # would argue the high band really has fewer bad outcomes, not the other way.
            def _outcome_band(cut: float) -> str:
                low_n, low_hit, high_n, high_hit, band_p = _bands_below(outcome_bands, cut)
                return (f"at the {cut:g} cut {low_hit} of {low_n} followed below and {high_hit} of "
                        f"{high_n} at or above (one-sided p={band_p:.3f})")
            detail += (f"; by fix-or-revert outcome on {len(outcome_bands)} scored paired row(s) "
                       f"(lower is better): {_outcome_band(BAND_CUT)}; {_outcome_band(GATE_CUT)}")
        esc_f, esc_n, named_f, named_n = escape_outcomes
        if esc_n and named_n:
            # A partition, not a band: the mind's escape answer says no named label fits,
            # which confidence cannot express. Two-sided, because the claim is that the
            # two groups differ, not that either is larger. Shown like the chance line's
            # p, so a split the sample decides reads as small rather than as "0.000".
            esc_p = _fisher(esc_f, esc_n - esc_f, named_f, named_n - named_f)
            esc_shown = (f"p={esc_p:.3f}" if esc_p >= 0.01 else
                         "p<0.001" if esc_p < 0.001 else "p<0.01")
            detail += (f"; a mind that recorded `{ESCAPE_LABEL}` saw {esc_f} of {esc_n} followed against "
                       f"{named_f} of {named_n} for every named label (two-sided {esc_shown})")
            # The pooled p assumes one confidence mix. Escape and named rows differ in it,
            # so on more than one populated band the stratified reading is printed too:
            # a split that lives only in the mix shows up small pooled and large here.
            if sum(1 for table in escape_strata.values() if table[1] and table[3]) > 1:
                s_f, s_n, n_f, n_n, s_p = _stratified_fisher(escape_strata)
                detail += (f"; within confidence bands {s_f} of {s_n} against {n_f} of {n_n} "
                           f"(two-sided p={s_p:.3f})")
    return OK, (f"{detail}{band_detail}{decided_detail}; newest {newest:.3f}"
                f"{'' if newest_paired is None else f'; newest paired {newest_paired:.3f}'}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--home", required=True)
    parser.add_argument("--since", type=float, default=SINCE,
                        help="cutoff epoch for rows that must carry the evidence")
    args = parser.parse_args(argv)
    code, detail = evaluate(Path(args.home), args.since)
    print(f"{'OK' if code == OK else 'FAIL' if code == FAIL else 'UNKNOWN'}: {detail}")
    return code


if __name__ == "__main__":
    sys.exit(main())
