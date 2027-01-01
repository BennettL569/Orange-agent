"""The experiment-evidence rule (design §3): observations per arm in, E + explanation out.

Pure: no I/O, no clock, no workspace. All arithmetic is exact (:class:`fractions.Fraction` of the
values' ``repr``); squares are compared, never a root, and nothing is rounded before a comparison.
Floats are produced only for display (``means``, ``stds``, ``p_value``).  Large inputs stay fast: sums
run over scaled integers, losses are counted by bisection, and the exact test has a size limit.

Stable advantage needs ≥3 distinct known seeds per arm, a positive oriented mean difference ``D``,
a mean advantage above one standard deviation of the difference, and at most 10 % ties or losses
(paired: per seed; unpaired: over every cross pair). Significance is an exact two-sided test over
doubled midranks (Wilcoxon signed-rank paired, rank-sum permutation unpaired); ``p < 1/20`` is
significant. Above :data:`EXACT_PAIRS` / :data:`EXACT_SEEDS` the normal approximation with tie and
continuity correction replaces it (note ``p_approximate``). See ``docs/dev/EVIDENCE.md``.

:func:`evidence_outcome` is the pure status rule (design §5): the point's status after a recording.
"""

from __future__ import annotations

import math
import sys
from bisect import bisect_left
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from fractions import Fraction
from typing import TYPE_CHECKING, Any, Literal

from orange_core.errors import ConflictError
from orange_core.points.scoring import (
    classify_verification,
    ranking_scores,
    reasoning_refuted,
    reasoning_verified,
)
from orange_core.points.states import PointStatus
from orange_core.shared_types import Dimension, EvidenceType, RigorItem

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.points.model import ExperimentEvidence, ResearchPoint

__all__ = [
    "EVIDENCE_RULE_VERSION",
    "ArmStats",
    "EvidenceRefused",
    "EvidenceResult",
    "Observation",
    "assess_arms",
    "assessment_evidence",
    "evidence_outcome",
    "fraction_and_percent",
]

#: Version of the E rule stored with every recorded evidence.
EVIDENCE_RULE_VERSION = "experiment-evidence-2"

#: Largest exact tests: pairs with a difference (paired), seeds of both arms together (unpaired).
EXACT_PAIRS = 200
EXACT_SEEDS = 100

_SIGNIFICANCE = Fraction(1, 20)
#: The square of the two-sided 5 % point of the normal distribution (1.959964^2).
_Z2_SIGNIFICANT = Fraction("3.841458820694124")


class EvidenceRefused(ConflictError):
    """Evidence cannot be recorded in the point's current status (``details.reason`` = the status):
    wait for the verification, confirm the draft, or restore the point first (design §5)."""

    code = "point.evidence_refused"


@dataclass(frozen=True)
class Observation:
    """One ledger value of a used run (``seed`` ``None`` = unknown)."""

    run_id: str
    entry_id: str
    seed: int | None
    value: float


@dataclass(frozen=True)
class ArmStats:
    """Display summary of one arm: known seeds, unit count, mean over units, std over seed means."""

    seeds: list[int]
    n: int
    mean: float | None
    std: float | None


@dataclass(frozen=True)
class EvidenceResult:
    """What :func:`assess_arms` derived; the caller adds metric, runs, rigor and recording data."""

    method: ArmStats
    baseline: ArmStats
    difference: float | None
    paired: bool
    stable: bool
    p_value: float | None
    seeds: int
    e_score: int
    reason: str
    notes: list[str] = field(default_factory=list)
    rule_version: str = EVIDENCE_RULE_VERSION


def _scaled(values: Sequence[Fraction]) -> tuple[list[int], int]:
    """The values as integers over one common denominator (exact, and much faster to add and sort)."""
    denominator = math.lcm(*(v.denominator for v in values))
    return [v.numerator * (denominator // v.denominator) for v in values], denominator


def _mean(values: Sequence[Fraction]) -> Fraction:
    scaled, denominator = _scaled(values)
    return Fraction(sum(scaled), len(scaled) * denominator)


def _sample_variance(values: Sequence[Fraction]) -> Fraction:
    n = len(values)
    if n < 2:
        return Fraction(0)
    scaled, denominator = _scaled(values)
    total = sum(scaled)
    return Fraction(n * sum(v * v for v in scaled) - total * total, n * (n - 1) * denominator**2)


def _to_float(value: Fraction) -> float:
    """``float(value)``; a value beyond the float range becomes the largest float of its sign."""
    try:
        return float(value)
    except OverflowError:
        return -sys.float_info.max if value < 0 else sys.float_info.max


def _sqrt(value: Fraction) -> float:
    """The root of ``value`` >= 0, also where the float of ``value`` itself would over- or underflow."""
    if value == 0:
        return 0.0
    shift = (256 - value.numerator.bit_length() + value.denominator.bit_length()) // 2
    scaled = value * Fraction(4) ** shift
    return _to_float(math.isqrt(scaled.numerator // scaled.denominator) / Fraction(2) ** shift)


def _arm_units(observations: Sequence[Observation], sign: int) -> tuple[dict[int, Fraction], list[Fraction], bool]:
    """Oriented seed means (a repeated seed is one seed), oriented unknown-seed units, repeated flag."""
    by_seed: dict[int, list[Fraction]] = {}
    unknown: list[Fraction] = []
    for obs in observations:
        value = sign * Fraction(repr(obs.value))
        if obs.seed is None:
            unknown.append(value)
        else:
            by_seed.setdefault(obs.seed, []).append(value)
    means = {seed: _mean(values) for seed, values in by_seed.items()}
    repeated = any(len(values) > 1 for values in by_seed.values())
    return means, unknown, repeated


def _doubled_midranks(values: Sequence[Fraction]) -> list[int]:
    """Midranks for ties, doubled so every rank is an integer (positions are 1-based)."""
    if not values:
        return []
    scaled, _ = _scaled(values)
    order = sorted(range(len(scaled)), key=lambda i: scaled[i])
    ranks = [0] * len(scaled)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scaled[order[j + 1]] == scaled[order[i]]:
            j += 1
        doubled = (i + 1) + (j + 1)
        for k in range(i, j + 1):
            ranks[order[k]] = doubled
        i = j + 1
    return ranks


def _two_sided(observed: int, distribution: dict[int, int], total: int) -> Fraction:
    le = sum(count for value, count in distribution.items() if value <= observed)
    ge = sum(count for value, count in distribution.items() if value >= observed)
    return min(Fraction(1), 2 * min(Fraction(le, total), Fraction(ge, total)))


def _slots(packed: int, size: int) -> dict[int, int]:
    """Unpack ``{sum: ways}`` from one integer with ``size`` bytes per sum."""
    data = packed.to_bytes((packed.bit_length() + 7) // 8, "little")
    return {
        i // size: ways
        for i in range(0, len(data), size)
        if (ways := int.from_bytes(data[i : i + size], "little"))
    }


def _sign_flip_distribution(ranks: Sequence[int]) -> dict[int, int]:
    """How many of the ``2^n`` sign choices give each sum of positive ranks. All counts are kept in one
    integer (a slot per sum, wide enough for ``2^n``), so adding a rank is one shift and one addition."""
    size = len(ranks) // 8 + 1
    packed = 1
    for rank in ranks:
        packed += packed << (8 * size * rank)
    return _slots(packed, size)


def _rank_sum_distribution(ranks: Sequence[int], chosen: int) -> dict[int, int]:
    """How many choices of ``chosen`` ranks give each rank sum (packed like the sign flips)."""
    size = len(ranks) // 8 + 1
    packed = [1] + [0] * chosen
    for seen, rank in enumerate(ranks, start=1):
        for count in range(min(seen, chosen), 0, -1):
            packed[count] += packed[count - 1] << (8 * size * rank)
    return _slots(packed[chosen], size)


def _normal_test(doubled_sum: int, center: Fraction, variance: Fraction) -> tuple[float, bool]:
    """Two-sided normal approximation of a rank statistic (given doubled) with continuity correction.
    The decision compares ``z^2`` exactly; only the reported p is a float (never 0: its floor is the
    smallest normal float)."""
    deviation = max(Fraction(0), abs(Fraction(doubled_sum, 2) - center) - Fraction(1, 2))
    z2 = deviation**2 / variance
    return max(math.erfc(_sqrt(z2 / 2)), sys.float_info.min), z2 > _Z2_SIGNIFICANT


def _tie_sum(ranks: Sequence[int]) -> int:
    """``sum(t^3 - t)`` over the groups of equal ranks."""
    return sum(t**3 - t for t in Counter(ranks).values())


def _stable(
    a_means: dict[int, Fraction],
    b_means: dict[int, Fraction],
    a_all: Sequence[Fraction],
    b_all: Sequence[Fraction],
    *,
    paired: bool,
) -> bool:
    """The stable-advantage test of design §3.5 for arm ``a`` over arm ``b`` (oriented values)."""
    if len(a_means) < 3 or len(b_means) < 3 or not a_all or not b_all:
        return False
    if _mean(a_all) - _mean(b_all) <= 0:
        return False
    if paired:
        differences = [a_means[seed] - b_means[seed] for seed in sorted(a_means)]
        center = _mean(differences)
        losses = sum(1 for d in differences if d <= 0)
        return center > 0 and center**2 > _sample_variance(differences) and 10 * losses <= len(differences)
    a_values = [a_means[seed] for seed in sorted(a_means)]
    b_values = [b_means[seed] for seed in sorted(b_means)]
    gap = _mean(a_values) - _mean(b_values)
    ordered = sorted(b_values)
    losses = sum(len(ordered) - bisect_left(ordered, a) for a in a_values)  # pairs with a <= b
    return (
        gap > 0
        and gap**2 > _sample_variance(a_values) + _sample_variance(b_values)
        and 10 * losses <= len(a_values) * len(b_values)
    )


def _significance(
    m_means: dict[int, Fraction], b_means: dict[int, Fraction], *, paired: bool
) -> tuple[float | None, bool, list[str]]:
    """Two-sided p of the stable advantage (``None`` = not tested), significant, notes."""
    notes: list[str] = []
    m_values = [m_means[seed] for seed in sorted(m_means)]
    b_values = [b_means[seed] for seed in sorted(b_means)]
    if _sample_variance(m_values) == 0 and _sample_variance(b_values) == 0:
        return None, False, ["zero_variance"]
    if paired:
        differences = [m_means[seed] - b_means[seed] for seed in sorted(m_means)]
        nonzero = [d for d in differences if d != 0]
        ranks = _doubled_midranks([abs(d) for d in nonzero])
        observed = sum(rank for d, rank in zip(nonzero, ranks, strict=True) if d > 0)
        n = len(ranks)
        if n > EXACT_PAIRS:
            variance = Fraction(n * (n + 1) * (2 * n + 1), 24) - Fraction(_tie_sum(ranks), 48)
            p, significant = _normal_test(observed, Fraction(n * (n + 1), 4), variance)
            return p, significant, ["p_approximate"]
        distribution = _sign_flip_distribution(ranks)
        total = 2 ** len(ranks)
        smallest = Fraction(2, total)
    else:
        combined = m_values + b_values
        ranks = _doubled_midranks(combined)
        observed = sum(ranks[: len(m_values)])
        n, n_m, n_b = len(ranks), len(m_values), len(b_values)
        if n > EXACT_SEEDS:
            variance = Fraction(n_m * n_b, 12) * (n + 1 - Fraction(_tie_sum(ranks), n * (n - 1)))
            p, significant = _normal_test(observed, Fraction(n_m * (n + 1), 2), variance)
            return p, significant, ["p_approximate"]
        distribution = _rank_sum_distribution(ranks, len(m_values))
        total = math.comb(len(combined), len(m_values))
        smallest = Fraction(2, total)
    exact = _two_sided(observed, distribution, total)
    if smallest >= _SIGNIFICANCE:
        notes.append("too_few_seeds_for_test")
    return float(exact), exact < _SIGNIFICANCE, notes


def _stats(means: dict[int, Fraction], unknown: Sequence[Fraction], sign: int) -> ArmStats:
    seeds = sorted(means)
    units = [*means.values(), *unknown]
    mean = _to_float(sign * _mean(units)) if units else None
    std = _sqrt(_sample_variance([means[seed] for seed in seeds])) if len(seeds) >= 2 else None
    return ArmStats(seeds=seeds, n=len(units), mean=mean, std=std)


def assess_arms(
    method: Sequence[Observation],
    baseline: Sequence[Observation],
    *,
    better: Literal["higher", "lower"],
    ablation_runs: int,
) -> EvidenceResult:
    """E (0–5) and its explanation from the observations of the used runs (design §3).

    ``ablation_runs`` is the number of used ablation runs; they are not judged by value. Unknown-seed
    observations count only towards ``D``, never as seeds, for stability or the test.
    """
    if better not in ("higher", "lower"):
        raise ValueError(f"better must be 'higher' or 'lower', not {better!r}")
    sign = 1 if better == "higher" else -1
    m_means, m_unknown, m_repeated = _arm_units(method, sign)
    b_means, b_unknown, b_repeated = _arm_units(baseline, sign)
    m_all = [*m_means.values(), *m_unknown]
    b_all = [*b_means.values(), *b_unknown]
    n_m, n_b = len(m_means), len(b_means)
    paired = bool(m_means) and m_means.keys() == b_means.keys()
    difference = _mean(m_all) - _mean(b_all) if m_all and b_all else None

    notes: list[str] = []
    if m_repeated or b_repeated:
        notes.append("seed_repeated")
    if m_unknown or b_unknown:
        notes.append("seed_unknown")
    if m_means.keys() != b_means.keys():
        notes.append("seeds_differ")

    stable = _stable(m_means, b_means, m_all, b_all, paired=paired)
    worse = _stable(b_means, m_means, b_all, m_all, paired=paired)
    p_value: float | None = None
    significant = False
    if stable:
        p_value, significant, test_notes = _significance(m_means, b_means, paired=paired)
        notes.extend(test_notes)

    if difference is None:
        e_score, reason = 1, "no_usable_run"
    elif worse:
        e_score, reason = 0, "refuted"
    elif stable and ablation_runs >= 1 and significant:
        e_score, reason = 5, "significant"
    elif stable and ablation_runs >= 1:
        e_score, reason = 4, "stable_checked"
    elif stable:
        e_score, reason = 3, "stable"
    elif difference > 0 and (n_m < 3 or n_b < 3):
        e_score, reason = 2, "too_few_seeds"
    elif difference > 0:
        e_score, reason = 2, "not_stable"
    else:
        e_score, reason = 1, "no_advantage"

    return EvidenceResult(
        method=_stats(m_means, m_unknown, sign),
        baseline=_stats(b_means, b_unknown, sign),
        difference=_to_float(difference) if difference is not None else None,
        paired=paired,
        stable=stable,
        p_value=p_value,
        seeds=min(n_m, n_b),
        e_score=e_score,
        reason=reason,
        notes=notes,
    )


def fraction_and_percent(ours: float | None, theirs: float | None) -> bool:
    """Whether two means look like the same kind of value, once as a fraction and once as a percentage (0.93 and
    90.2): about a hundred times apart, one not above 1 and the other not above 100. Only ever a hint."""
    if ours is None or theirs is None or ours * theirs <= 0:
        return False
    low, high = sorted((abs(ours), abs(theirs)))
    return low <= 1 < high <= 100 and 50 <= high / low <= 200


#: Statuses in which recording evidence is refused (design §5).
_REFUSED_STATUSES = frozenset({PointStatus.VERIFYING, PointStatus.DRAFT, PointStatus.ARCHIVED})
#: Statuses that never change when evidence is recorded (design §5).
_UNCHANGED_STATUSES = frozenset(
    {
        PointStatus.CANDIDATE,
        PointStatus.UNVERIFIED,
        PointStatus.QUEUED,
        PointStatus.SELECTED,
        PointStatus.IN_PROGRESS,
        PointStatus.COMPLETED,
    }
)


def evidence_outcome(point_after: ResearchPoint, previous_evidence: ExperimentEvidence | None) -> PointStatus:
    """The status after recording evidence (design §5), pure. ``point_after`` is the point with the
    new evidence applied. The save rule is not applied here (only a verification applies it), so the
    classification always assumes it met. Raises :class:`EvidenceRefused` in ``verifying`` / ``draft``
    / ``archived``. A point that passed reasoning verification keeps its
    verification. One that failed is ``rejected`` once its experiment no longer passes.
    """
    status = point_after.status
    if status in _REFUSED_STATUSES:
        raise EvidenceRefused(
            f"evidence cannot be recorded for research point {point_after.id} in status {status.value}",
            details={"point_id": point_after.id, "reason": status.value},
        )
    if status in _UNCHANGED_STATUSES:
        return status
    scores = ranking_scores(point_after)
    if Dimension.N not in scores or Dimension.F not in scores:
        return status  # N / F missing or legacy: unchanged, whatever the status
    classification = classify_verification(
        scores,
        evidence_type=EvidenceType.EXPERIMENT,
        meets_save_rule=True,
        reasoning_reviews=point_after.reasoning_reviews,
        reasoning_check=point_after.reasoning_check,
        rigor=point_after.rigor,
        refuted=point_after.refuted_by is not None,
        ethics_blocked=bool(point_after.ethics_block),
    )
    outcome = classification.outcome
    reviews, check = point_after.reasoning_reviews, point_after.reasoning_check
    if status in (PointStatus.INCONCLUSIVE, PointStatus.BELOW_BAR):
        return outcome if outcome in (PointStatus.VERIFIED, PointStatus.REJECTED) else status
    if status is PointStatus.REJECTED:
        if outcome is PointStatus.VERIFIED:
            return PointStatus.VERIFIED
        if (
            outcome is PointStatus.INCONCLUSIVE
            and previous_evidence is not None
            and previous_evidence.e_score == 0
            and not reasoning_refuted(reviews, check)
        ):
            return PointStatus.INCONCLUSIVE
        return status
    if status is PointStatus.VERIFIED:
        if outcome is PointStatus.VERIFIED or reasoning_verified(reviews, check):
            return status
        return PointStatus.REJECTED if reasoning_refuted(reviews, check) else outcome
    return status


def assessment_evidence(point: ResearchPoint) -> dict[str, Any]:
    """What the venue assessor sees of the point's evidence (design §7):
    ``{"evidence_type", "seeds", "rigor_passed"}``. Valid recorded evidence that compares at least one
    method run with one baseline run gives ``"experiment"``, its seeds and whether every rigor item is
    true; otherwise the point's own ``evidence_type`` (``None`` when unverified) with unknown seeds and
    rigor (``None``)."""
    evidence = point.experiment_evidence
    if evidence is not None and evidence.valid and evidence.compared:
        return {
            "evidence_type": EvidenceType.EXPERIMENT.value,
            "seeds": evidence.seeds,
            "rigor_passed": all(evidence.rigor.get(item) is True for item in RigorItem),
        }
    return {
        "evidence_type": point.evidence_type.value if point.evidence_type is not None else None,
        "seeds": None,
        "rigor_passed": None,
    }
