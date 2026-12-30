"""Scoring rubric, judge aggregation, composite score, hard gates and card conclusions (plan §5.3, §5.3.1).

* Scores are 0–5 per :class:`~orange_core.shared_types.Dimension`, each anchored by a text
  (:data:`ANCHORS`, English source; localized as ``points.anchor.<dim>.<0-5>``).
* A panel needs ≥3 judges from ≥2 model families (:func:`validate_panel`); :func:`aggregate_judges`
  reports the mean and the disagreement (max − min); disagreement above 1 needs human review.
* :func:`composite` is the weighted geometric mean of ``value / 5`` scaled to 0–100; any weighted
  dimension at 0 makes it 0. Weights depend on the target tier (:data:`WEIGHT_PROFILES`).
* Hard gates (:func:`passes_pre_gates`, :func:`experiment_verified`, :func:`reasoning_verified`)
  and :func:`classify_verification` implement the "conclusion states" of plan §5.2.
* :func:`build_conclusion` produces the one-line card conclusion of §5.3.1.
* Rubric versioning (§5.20): scores recorded under another :data:`RUBRIC_VERSION` are *legacy* and
  excluded from ranking (:func:`is_legacy`, :func:`ranking_scores`).

Everything in this module is pure.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from orange_core.errors import ValidationFailed
from orange_core.points.model import (
    REVERIFIABLE,
    CardConclusion,
    DimensionScore,
    ExperimentEvidence,
    JudgeScore,
    ReasoningCheck,
    ReasoningReview,
    ResearchPoint,
    check_outdated,
)
from orange_core.points.states import PointStatus
from orange_core.shared_types import (
    PRE_DIMENSIONS,
    VERDICT_ORDER,
    Conclusion,
    Dimension,
    EvidenceType,
    RigorItem,
    VenueVerdict,
    VerdictLevel,
)

__all__ = [
    "ANCHORS",
    "DOABLE_MIN_COMPOSITE",
    "RECOMMEND_MIN_COMPOSITE",
    "RUBRIC_VERSION",
    "WEIGHT_PROFILES",
    "Classification",
    "InvalidPanel",
    "aggregate_judges",
    "best_verdict",
    "build_conclusion",
    "classify_point",
    "classify_verification",
    "composite",
    "experiment_verified",
    "is_legacy",
    "meets_save_rule",
    "panel_problems",
    "passes_pre_gates",
    "passes_ranking_gates",
    "pre_gate_failures",
    "ranking_scores",
    "reasoning_outcome",
    "reasoning_refuted",
    "reasoning_verified",
    "validate_panel",
    "weights_for_profile",
]

#: Version of the scoring rubric (anchors + weights + gates). Bump on any change (plan §5.20).
#: It is tied to the judge prompts: every ``content/prompts/judge/score_v*.md`` declares
#: ``rubric_version: N`` and this constant must be ``rubric-N`` (checked by
#: ``tests/points/test_rubric_version.py``). Bumping one without the other fails the tests; after a
#: bump, every point scored under the old version is *legacy* until ``orange point rescore``.
RUBRIC_VERSION = "rubric-1"

#: Exact anchor texts of plan §5.3 (English source; zh-CN in ``points.anchor.<dim>.<n>``).
ANCHORS: dict[Dimension, tuple[str, str, str, str, str, str]] = {
    Dimension.N: (
        "Refuted by a specific paper",
        "Trivial variant",
        "Incremental: differs from existing work in only one minor dimension",
        "Clear difference in at least one major dimension (problem, method, data or finding)",
        "No close work found after searching ≥3 sources with several paraphrased queries",
        "Opens a new direction",
    ),
    Dimension.S: (
        "No clear audience",
        "Solves only a small engineering detail",
        "Of interest to a small circle",
        "A recognized problem of the subfield",
        "A core problem of the field, or a large effect",
        "Would change common practice in the field",
    ),
    Dimension.F: (
        "Data or compute cannot be obtained at all",
        "Needs resources far beyond the budget",
        "Barely doable within the budget limit",
        "Doable within the budget",
        "Easily done within the budget, with existing baselines",
        "Can be finished within a few days",
    ),
    Dimension.V: (
        "Not falsifiable",
        "Only qualitative judgement is possible",
        "Has a measurable metric, but the experiment exceeds the MVE limits",
        "A falsification experiment fits within the MVE limits",
        "As 3, plus explicit success or stop-loss thresholds",
        "As 4, plus a result within one hour",
    ),
    Dimension.C: (
        "Only a vague topic",
        "Clear direction, but no concrete problem",
        "Clear problem, method still vague",
        "Problem, method and data are all clear",
        "As 3, plus clear metrics and baselines",
        "Can be written up directly as an experiment contract",
    ),
    Dimension.E: (
        "The MVE refuted the hypothesis",
        "Could not be run",
        "Right direction, but within the noise",
        "Consistently beats the baseline over ≥3 random seeds",
        "As 3, plus ablation or robustness experiments",
        "As 4, plus statistical significance",
    ),
}

#: Weights per target tier. ``top``: novelty and evidence emphasized; ``entry``: feasibility and
#: verifiability emphasized. ``E`` is only used after verification.
WEIGHT_PROFILES: dict[str, dict[Dimension, float]] = {
    "top": {
        Dimension.N: 3.0,
        Dimension.S: 2.0,
        Dimension.F: 1.0,
        Dimension.V: 1.0,
        Dimension.C: 1.0,
        Dimension.E: 3.0,
    },
    "standard": {
        Dimension.N: 2.0,
        Dimension.S: 1.5,
        Dimension.F: 1.5,
        Dimension.V: 1.5,
        Dimension.C: 1.0,
        Dimension.E: 2.0,
    },
    "entry": {
        Dimension.N: 1.0,
        Dimension.S: 1.0,
        Dimension.F: 2.5,
        Dimension.V: 2.5,
        Dimension.C: 1.0,
        Dimension.E: 1.5,
    },
}

#: Composite (0–100) needed for "recommend" / "doable with gaps" (plan §5.3.1).
RECOMMEND_MIN_COMPOSITE = 60.0
DOABLE_MIN_COMPOSITE = 40.0

_PASS_E = 3.0
_MIN_N = 2.0
_MIN_F = 2.0
_REVIEW_DISAGREEMENT = 1.0


class InvalidPanel(ValidationFailed):
    """A judge panel does not meet the minimum size / diversity (plan §5.3)."""

    code = "point.invalid_panel"


# --------------------------------------------------------------------------------------------
# judges
# --------------------------------------------------------------------------------------------


def aggregate_judges(judges: Sequence[JudgeScore], evidence: Iterable[str] = ()) -> DimensionScore:
    """Mean of the judges' values; ``disagreement`` = max − min; ``needs_human_review`` when the
    disagreement exceeds 1 point. Raises ``ValueError`` for an empty panel."""
    if not judges:
        raise ValueError("cannot aggregate an empty judge panel")
    values = [j.value for j in judges]
    mean = round(sum(values) / len(values), 6)
    spread = round(max(values) - min(values), 6)
    return DimensionScore(
        value=min(5.0, max(0.0, mean)),
        evidence=list(evidence),
        judges=list(judges),
        disagreement=spread,
        needs_human_review=spread > _REVIEW_DISAGREEMENT,
    )


def panel_problems(
    judges: Sequence[JudgeScore], *, min_judges: int = 3, min_families: int = 2, min_prompt_variants: int = 1
) -> list[str]:
    """Problem codes of a panel (empty = valid): ``too_few_judges``, ``too_few_families``,
    ``too_few_prompt_variants`` (only checked when ``min_prompt_variants`` > 1)."""
    problems: list[str] = []
    if len(judges) < min_judges:
        problems.append("too_few_judges")
    if len({j.family.strip().lower() for j in judges if j.family.strip()}) < min_families:
        problems.append("too_few_families")
    if min_prompt_variants > 1 and len({j.prompt_ref for j in judges if j.prompt_ref}) < min_prompt_variants:
        problems.append("too_few_prompt_variants")
    return problems


def validate_panel(
    judges: Sequence[JudgeScore], min_judges: int = 3, min_families: int = 2, *, min_prompt_variants: int = 1
) -> None:
    """Raise :class:`InvalidPanel` unless the panel has ≥ ``min_judges`` judges from ≥
    ``min_families`` model families (and, optionally, ≥ ``min_prompt_variants`` paraphrased prompts)."""
    problems = panel_problems(
        judges, min_judges=min_judges, min_families=min_families, min_prompt_variants=min_prompt_variants
    )
    if problems:
        raise InvalidPanel(
            f"judge panel is not valid: {', '.join(problems)}",
            details={
                "problems": problems,
                "judges": len(judges),
                "families": sorted({j.family for j in judges}),
                "min_judges": min_judges,
                "min_families": min_families,
            },
        )


# --------------------------------------------------------------------------------------------
# composite
# --------------------------------------------------------------------------------------------


def _value(score: DimensionScore | float | int | None) -> float | None:
    if score is None:
        return None
    if isinstance(score, DimensionScore):
        return score.value
    return float(score)


def weights_for_profile(name: str, post_verification: bool) -> dict[Dimension, float]:
    """Weights of profile ``top`` / ``standard`` / ``entry``; ``E`` only when ``post_verification``.
    Raises ``KeyError`` for an unknown profile."""
    profile = WEIGHT_PROFILES[name]
    return {d: w for d, w in profile.items() if post_verification or d is not Dimension.E}


def composite(
    scores: Mapping[Dimension, DimensionScore | float], weights: Mapping[Dimension, float]
) -> float | None:
    """Weighted geometric mean of ``value / 5`` over the weighted dimensions, scaled to 0–100.

    Dimensions without a score are left out and the remaining weights renormalized; any weighted
    dimension scored 0 makes the composite 0. Returns ``None`` when no weighted dimension is scored.
    """
    log_sum = 0.0
    weight_sum = 0.0
    for dim, weight in weights.items():
        if weight <= 0:
            continue
        value = _value(scores.get(Dimension(dim)))
        if value is None:
            continue
        ratio = min(value, 5.0) / 5.0
        if ratio <= 0:
            return 0.0
        log_sum += weight * math.log(ratio)
        weight_sum += weight
    if weight_sum == 0:
        return None
    return round(100.0 * math.exp(log_sum / weight_sum), 2)


def is_legacy(point_or_version: ResearchPoint | str | None) -> bool:
    """True when the scores were recorded under another rubric version (plan §5.20)."""
    version = (
        point_or_version.rubric_version if isinstance(point_or_version, ResearchPoint) else point_or_version
    )
    return version is not None and version != RUBRIC_VERSION


def ranking_scores(point: ResearchPoint) -> dict[Dimension, DimensionScore]:
    """Scores usable for ranking: the point's scores, or ``{}`` when they are legacy."""
    return {} if is_legacy(point) else dict(point.scores)


# --------------------------------------------------------------------------------------------
# hard gates
# --------------------------------------------------------------------------------------------


def pre_gate_failures(
    scores: Mapping[Dimension, DimensionScore | float], *, refuted: bool = False, ethics_blocked: bool = False
) -> list[str]:
    """Failed pre-verification gates (plan §5.3): ``novelty_refuted`` (refuted or N = 0),
    ``novelty_low`` (N < 2), ``feasibility_low`` (F < 2), ``ethics_block``; missing N / F give
    ``missing_score_N`` / ``missing_score_F``."""
    failures: list[str] = []
    n = _value(scores.get(Dimension.N))
    f = _value(scores.get(Dimension.F))
    if refuted or n == 0:
        failures.append("novelty_refuted")
    elif n is None:
        failures.append("missing_score_N")
    elif n < _MIN_N:
        failures.append("novelty_low")
    if f is None:
        failures.append("missing_score_F")
    elif f < _MIN_F:
        failures.append("feasibility_low")
    if ethics_blocked:
        failures.append("ethics_block")
    return failures


def passes_pre_gates(
    scores: Mapping[Dimension, DimensionScore | float], *, refuted: bool = False, ethics_blocked: bool = False
) -> bool:
    """N ≥ 2, novelty not refuted, F ≥ 2, no ethics block."""
    return not pre_gate_failures(scores, refuted=refuted, ethics_blocked=ethics_blocked)


def passes_ranking_gates(point: ResearchPoint) -> bool:
    """Hard-gate component of the M1 ranking (plan §5.3.1 "hard gates + weighted score + pinned"):
    the pre-verification gates pass on the current (non-legacy) scores and the point was not
    ``rejected`` / ``below_bar`` (archived points are judged by the status they were archived from).
    Missing N or F counts as not passing."""
    status = _effective_status(point)
    if status in (PointStatus.REJECTED, PointStatus.BELOW_BAR):
        return False
    return passes_pre_gates(
        ranking_scores(point), refuted=point.refuted_by is not None, ethics_blocked=bool(point.ethics_block)
    )


def experiment_verified(
    scores: Mapping[Dimension, DimensionScore | float], rigor: Mapping[RigorItem, bool | None]
) -> bool:
    """E ≥ 3 and every R item passes (an unassessed item does not pass)."""
    e = _value(scores.get(Dimension.E))
    return e is not None and e >= _PASS_E and all(rigor.get(item) is True for item in RigorItem)


def _two_or_more_families(reviews: Sequence[ReasoningReview]) -> bool:
    return len({r.family.strip().lower() for r in reviews if r.family.strip()}) >= 2


def reasoning_outcome(
    reviews: Sequence[ReasoningReview], check: ReasoningCheck | None = None
) -> Literal["insufficient", "passed", "failed", "undecided", "split"]:
    """Use the recorded check when present, preserving unanimity for earlier reviews."""
    if check is not None:
        return check.outcome
    if not _two_or_more_families(reviews):
        return "insufficient"
    if all(r.passed for r in reviews):
        return "passed"
    return "split" if any(r.passed for r in reviews) else "failed"


def reasoning_verified(reviews: Sequence[ReasoningReview], check: ReasoningCheck | None = None) -> bool:
    return reasoning_outcome(reviews, check) == "passed"


def reasoning_refuted(reviews: Sequence[ReasoningReview], check: ReasoningCheck | None = None) -> bool:
    return reasoning_outcome(reviews, check) == "failed"


def meets_save_rule(
    verdicts: Iterable[VenueVerdict], threshold: VerdictLevel | str = VerdictLevel.BORDERLINE
) -> bool:
    """Plan §5.4: kept when *any* target reaches ``threshold`` (``borderline`` by default) or better."""
    need = VERDICT_ORDER[VerdictLevel(threshold)]
    return any(VERDICT_ORDER[v.level] >= need for v in verdicts)


@dataclass(frozen=True)
class Classification:
    """Result of :func:`classify_verification`: the outcome status and the reason codes behind it."""

    outcome: PointStatus
    reasons: list[str] = field(default_factory=list)


def classify_verification(
    scores: Mapping[Dimension, DimensionScore | float],
    *,
    evidence_type: EvidenceType | str | None,
    meets_save_rule: bool,
    rigor: Mapping[RigorItem, bool | None] | None = None,
    reasoning_check: ReasoningCheck | None = None,
    reasoning_reviews: Sequence[ReasoningReview] = (),
    refuted: bool = False,
    ethics_blocked: bool = False,
) -> Classification:
    """Outcome of a finished verification (plan §5.2 "conclusion states").

    * ``rejected`` — a hard gate failed: novelty refuted / N = 0 or N < 2, F < 2, ethics block,
      the hypothesis refuted (E = 0, for every evidence kind), or reasoning verification failed;
    * ``inconclusive`` — E in (0, 3) (could not run / weak signal), E ≥ 3 but the R checklist did not
      pass, reasoning undecided, reviews split or fewer than 2 families, missing evidence or N / F scores;
    * ``below_bar`` — every gate passed but no target meets the save rule (``meets_save_rule`` False);
    * ``verified`` — otherwise.
    """
    rejected: list[str] = []
    inconclusive: list[str] = []
    for failure in pre_gate_failures(scores, refuted=refuted, ethics_blocked=ethics_blocked):
        (inconclusive if failure.startswith("missing_score") else rejected).append(failure)

    kind = EvidenceType(evidence_type) if evidence_type not in (None, "", "undecided") else None
    e = _value(scores.get(Dimension.E))
    reasoning = reasoning_outcome(reasoning_reviews, reasoning_check)
    failure_reason = "reasoning_fatal" if reasoning_check else "reasoning_refuted"
    if e == 0:
        # a refuted hypothesis rejects for every evidence kind (design §6)
        rejected.append("evidence_refuted")
        if reasoning == "failed":
            rejected.append(failure_reason)  # stands on its own when the evidence is voided
    elif kind is EvidenceType.EXPERIMENT:
        if e is None:
            inconclusive.append("missing_evidence")
        elif e < _PASS_E:
            inconclusive.append("evidence_weak")
        elif not experiment_verified(scores, rigor or {}):
            inconclusive.append("rigor_failed")
    elif kind is EvidenceType.REASONING:
        if reasoning == "failed":
            rejected.append(failure_reason)
        elif reasoning != "passed":
            inconclusive.append(f"reasoning_{reasoning}")
    else:
        inconclusive.append("missing_evidence")

    if rejected:
        return Classification(PointStatus.REJECTED, rejected)
    if inconclusive:
        return Classification(PointStatus.INCONCLUSIVE, inconclusive)
    if not meets_save_rule:
        return Classification(PointStatus.BELOW_BAR, ["save_rule_failed"])
    reason = "reasoning_no_fatal" if reasoning_check and kind is EvidenceType.REASONING else "passed"
    return Classification(PointStatus.VERIFIED, [reason])


def classify_point(point: ResearchPoint, *, meets_save_rule: bool) -> Classification:
    """:func:`classify_verification` with everything taken from ``point``."""
    return classify_verification(
        point.scores,
        evidence_type=point.evidence_type,
        meets_save_rule=meets_save_rule,
        rigor=point.rigor,
        reasoning_reviews=point.reasoning_reviews,
        reasoning_check=point.reasoning_check,
        refuted=point.refuted_by is not None,
        ethics_blocked=bool(point.ethics_block),
    )


# --------------------------------------------------------------------------------------------
# conclusion (plan §5.3.1)
# --------------------------------------------------------------------------------------------


def best_verdict(verdicts: Sequence[VenueVerdict], primary_target: str | None = None) -> VenueVerdict | None:
    """Highest verdict level; ties go to the primary target, then to the earlier verdict."""
    best: VenueVerdict | None = None
    best_key: tuple[int, int] | None = None
    for verdict in verdicts:
        key = (VERDICT_ORDER[verdict.level], 1 if verdict.target_id == primary_target else 0)
        if best_key is None or key > best_key:
            best, best_key = verdict, key
    return best


def _weakest(scores: Mapping[Dimension, DimensionScore]) -> Dimension | None:
    order = [*PRE_DIMENSIONS, Dimension.E]
    scored = [(scores[d].value, order.index(d), d) for d in order if d in scores]
    return min(scored)[2] if scored else None


def _review_dimension(scores: Mapping[Dimension, DimensionScore]) -> Dimension | None:
    for dim in (*PRE_DIMENSIONS, Dimension.E):
        score = scores.get(dim)
        if score is not None and score.needs_human_review:
            return dim
    return None


def _effective_status(point: ResearchPoint) -> PointStatus:
    """The status a conclusion is judged by: archived points are judged by the status they had."""
    if point.status is PointStatus.ARCHIVED and point.archived_from is not None:
        return point.archived_from
    return point.status


def _next_for_status(status: PointStatus, target: str | None) -> tuple[str, dict[str, str | int | float]]:
    if status is PointStatus.DRAFT:
        return "confirm_draft", {}
    if status in (PointStatus.CANDIDATE, PointStatus.UNVERIFIED):
        return "verify", {}
    if status in (PointStatus.QUEUED, PointStatus.VERIFYING):
        return "wait_verification", {}
    if status is PointStatus.VERIFIED:
        return ("select", {"target": target}) if target else ("assess_venues", {})
    if status is PointStatus.SELECTED:
        return "start_work", {}
    if status is PointStatus.IN_PROGRESS:
        return "continue_work", {}
    return "none", {}


def _conclusion(
    value: Conclusion, reason: str, next_step: str, args: Mapping[str, str | int | float | None]
) -> CardConclusion:
    return CardConclusion(
        value=value,
        reason_key=f"points.reason.{reason}",
        next_step_key=f"points.next_step.{next_step}",
        args={k: v for k, v in args.items() if v is not None},
    )


def build_conclusion(
    point: ResearchPoint,
    primary_composite: float | None,
    verdicts: Sequence[VenueVerdict] | None = None,
    *,
    primary_target: str | None = None,
) -> CardConclusion:
    """Card conclusion "recommend / doable with gaps / not recommended" + reason + next step.

    ``verdicts`` defaults to ``point.venue_fit``; ``primary_target`` to ``point.primary_venue``.
    Archived points are judged by the status they were archived from (value and reason), but their
    next step is ``restore`` — or ``none`` for negative memory and points not recommended — because
    nothing else can be done to an archived point. Rules, first match wins:

    A card checked by reasoning whose text was changed since keeps value and reason but goes back to a
    verification (``verify_again``) while its status allows one and no experiment evidence is recorded.

    1. novelty refuted (refuted_by or N = 0), ethics block, status ``rejected``, N < 2 or F < 2
       → not recommended (next: archive / rethink); within ``rejected``, a refuted experiment
       (E = 0, or valid recorded evidence with E = 0) gives ``evidence_refuted``. Invalid evidence
       gives the reason of rule 3b unless reasoning verification failed, which gives
       ``reasoning_fatal`` (previous rule: ``reasoning_refuted``);
    2. status ``below_bar`` → not recommended (next: retarget);
    2b. valid recorded evidence with E = 0 → not recommended, ``experiment_refutes`` (next:
       review_evidence);
    3. no current scores: legacy rubric → doable with gaps (next: rescore); never scored → not
       assessed yet (next: verify / wait for the verification / score);
    3b. recorded experiment evidence with gaps → doable with gaps: a used run was voided
       → ``evidence_void`` (next: record_evidence); the hypothesis or method changed since →
       ``evidence_card_changed`` (next: record_evidence_again); valid with E < 3 → ``experiment_inconclusive``
       (next: strengthen_experiment); valid with E ≥ 3 but the rigor checklist not all true →
       ``rigor_incomplete`` (next: complete_rigor);
    4. status ``inconclusive`` → doable with gaps (next: retry, or switch to reasoning verification;
       for an unsettled claim: settle_defect, otherwise retry or archive);
    5. with venue verdicts: the best target ``meets`` → recommend if the composite ≥ 60 and no
       dimension needs human review (else doable with gaps); best ``borderline`` → doable with gaps
       (next: close the first gap for that target); otherwise not recommended (next: retarget).
       Verdicts made before the current evidence (``point.outdated_verdicts``) do not count; when they
       are all there is, or the others reach no target → doable with gaps, ``verdict_outdated``
       (next: assess_again);
    6. without verdicts: composite ≥ 60 → recommend; ≥ 40 → doable with gaps (next: strengthen the
       weakest dimension); below → not recommended.
    """
    result = _judge(point, primary_composite, verdicts, primary_target)
    if point.status is PointStatus.ARCHIVED:
        step = "none" if point.negative_memory or result.value is Conclusion.NOT_RECOMMENDED else "restore"
        result = result.model_copy(update={"next_step_key": f"points.next_step.{step}"})
    elif (
        point.status in REVERIFIABLE
        and point.evidence_type is EvidenceType.REASONING
        and point.experiment_evidence is None
        and check_outdated(point)
    ):
        result = result.model_copy(update={"next_step_key": "points.next_step.verify_again"})
    return result


def _invalid_evidence(value: Conclusion, evidence: ExperimentEvidence) -> CardConclusion:
    if evidence.void_runs:
        return _conclusion(value, "evidence_void", "record_evidence", {"runs": ", ".join(evidence.void_runs)})
    return _conclusion(value, "evidence_card_changed", "record_evidence_again", {})


def _judge(
    point: ResearchPoint,
    primary_composite: float | None,
    verdicts: Sequence[VenueVerdict] | None,
    primary_target: str | None,
) -> CardConclusion:
    verdicts = list(point.venue_fit if verdicts is None else verdicts)
    primary_target = primary_target or point.primary_venue
    status = _effective_status(point)
    scores = ranking_scores(point)
    n = _value(scores.get(Dimension.N))
    f = _value(scores.get(Dimension.F))
    e = _value(scores.get(Dimension.E))
    ev = point.experiment_evidence
    not_rec = Conclusion.NOT_RECOMMENDED
    gaps = Conclusion.DOABLE_WITH_GAPS

    # 1. hard gates
    if point.refuted_by is not None:
        return _conclusion(not_rec, "novelty_refuted_by", "archive", {"work": point.refuted_by.title})
    if n == 0:
        return _conclusion(not_rec, "novelty_refuted", "archive", {})
    if point.ethics_block:
        return _conclusion(not_rec, "ethics_block", "archive", {})
    if status is PointStatus.REJECTED:
        if f is not None and f < _MIN_F:
            return _conclusion(not_rec, "feasibility_low", "archive", {})
        if n is not None and n < _MIN_N:
            return _conclusion(not_rec, "novelty_low", "archive", {})
        if (point.evidence_type is EvidenceType.EXPERIMENT and e == 0) or (
            ev is not None and ev.valid and ev.e_score == 0
        ):
            return _conclusion(not_rec, "evidence_refuted", "archive", {})
        failed = reasoning_refuted(point.reasoning_reviews, point.reasoning_check)
        if ev is not None and not ev.valid and not failed:
            return _invalid_evidence(not_rec, ev)
        if failed and point.reasoning_check:
            return _conclusion(not_rec, "reasoning_fatal", "archive", {})
        if point.evidence_type is EvidenceType.REASONING or failed:
            return _conclusion(not_rec, "reasoning_refuted", "archive", {})
        return _conclusion(not_rec, "rejected", "archive", {})
    if n is not None and n < _MIN_N:
        return _conclusion(not_rec, "novelty_low", "rethink", {})
    if f is not None and f < _MIN_F:
        return _conclusion(not_rec, "feasibility_low", "rethink", {})

    # 2. below the bar of every target
    if status is PointStatus.BELOW_BAR:
        return _conclusion(not_rec, "below_bar", "retarget", {})

    # 2b. a valid recorded experiment that refutes the hypothesis (design §7)
    if ev is not None and ev.valid and ev.e_score == 0:
        return _conclusion(not_rec, "experiment_refutes", "review_evidence", {"metric": ev.metric})

    # 3. nothing current to judge by
    if not scores or primary_composite is None:
        if is_legacy(point):
            return _conclusion(gaps, "legacy_scores", "rescore", {})
        step = "score"
        if status is PointStatus.DRAFT:
            step = "confirm_draft"
        elif status in (PointStatus.CANDIDATE, PointStatus.UNVERIFIED):
            step = "verify"
        elif status in (PointStatus.QUEUED, PointStatus.VERIFYING):
            step = "wait_verification"
        return _conclusion(Conclusion.NOT_ASSESSED, "not_scored", step, {})

    # 3b. recorded experiment evidence with gaps (design §7), all "doable with gaps"
    if ev is not None:
        if not ev.valid:
            return _invalid_evidence(gaps, ev)
        if ev.e_score < 3:
            return _conclusion(
                gaps,
                "experiment_inconclusive",
                "strengthen_experiment",
                {"metric": ev.metric, "score": ev.e_score},
            )
        if not all(ev.rigor.get(item) is True for item in RigorItem):
            return _conclusion(gaps, "rigor_incomplete", "complete_rigor", {})

    # 4. inconclusive verification (a reasoning verification cannot "switch to reasoning")
    if status is PointStatus.INCONCLUSIVE:
        if reasoning_outcome(point.reasoning_reviews, point.reasoning_check) == "undecided":
            return _conclusion(gaps, "reasoning_undecided", "settle_defect", {})
        step = "retry_or_archive" if point.evidence_type is EvidenceType.REASONING else "retry_or_reasoning"
        return _conclusion(gaps, "inconclusive", step, {})

    score = round(primary_composite)
    weakest = _weakest(scores)
    review = _review_dimension(scores)
    weakest_code = weakest.value if weakest is not None else None

    # 5. venue verdicts
    outdated = [v for v in verdicts if v.target_id in point.outdated_verdicts]
    best = best_verdict([v for v in verdicts if v not in outdated], primary_target)
    if outdated and (best is None or best.level not in (VerdictLevel.MEETS, VerdictLevel.BORDERLINE)):
        code = "verdict_outdated"
        if all(point.outdated_reasons.get(v.target_id) == "profile_changed" for v in outdated):
            code = "verdict_outdated_profile"
        return _conclusion(gaps, code, "assess_again", {"id": point.id})
    if best is not None:
        target = best.target_id
        if best.level is VerdictLevel.MEETS:
            if review is not None:
                return _conclusion(gaps, "judges_disagree", "review_scores", {"dimension": review.value})
            if primary_composite < RECOMMEND_MIN_COMPOSITE:
                return _conclusion(
                    gaps, "low_composite", "strengthen", {"score": score, "dimension": weakest_code}
                )
            step, args = _next_for_status(status, target)
            return _conclusion(Conclusion.RECOMMEND, "meets_target", step, {"target": target, **args})
        if best.level is VerdictLevel.BORDERLINE:
            if best.gaps:
                return _conclusion(
                    gaps,
                    "borderline_target",
                    "close_gap",
                    {"target": target, "gaps": len(best.gaps), "gap": best.gaps[0]},
                )
            return _conclusion(
                gaps,
                "borderline_target",
                "strengthen",
                {"target": target, "gaps": 0, "dimension": weakest_code},
            )
        return _conclusion(not_rec, "no_target_reached", "retarget", {})

    # 6. composite only
    if primary_composite >= RECOMMEND_MIN_COMPOSITE and review is None:
        step, args = _next_for_status(status, primary_target)
        return _conclusion(Conclusion.RECOMMEND, "high_score", step, {"score": score, **args})
    if review is not None and primary_composite >= DOABLE_MIN_COMPOSITE:
        return _conclusion(gaps, "judges_disagree", "review_scores", {"dimension": review.value})
    if primary_composite >= DOABLE_MIN_COMPOSITE:
        return _conclusion(gaps, "low_composite", "strengthen", {"score": score, "dimension": weakest_code})
    return _conclusion(not_rec, "weak_overall", "rethink", {"score": score})
