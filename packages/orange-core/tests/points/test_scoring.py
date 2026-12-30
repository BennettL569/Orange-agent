"""Rubric, judge aggregation, composite, gates, classification and conclusions (plan §5.3, §5.3.1)."""

from __future__ import annotations

import json
import math
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.i18n import t
from orange_core.points.model import (
    DimensionScore,
    EvidenceArm,
    EvidenceRun,
    ExperimentEvidence,
    JudgeScore,
    ReasoningCheck,
    ReasoningReview,
    ResearchPoint,
    card_digest,
)
from orange_core.points.scoring import (
    ANCHORS,
    RUBRIC_VERSION,
    WEIGHT_PROFILES,
    InvalidPanel,
    aggregate_judges,
    best_verdict,
    build_conclusion,
    classify_point,
    classify_verification,
    composite,
    experiment_verified,
    is_legacy,
    meets_save_rule,
    panel_problems,
    passes_pre_gates,
    pre_gate_failures,
    ranking_scores,
    reasoning_outcome,
    reasoning_refuted,
    reasoning_verified,
    validate_panel,
    weights_for_profile,
)
from orange_core.points.states import PointStatus
from orange_core.resources import locales_root
from orange_core.shared_types import (
    PRE_DIMENSIONS,
    Conclusion,
    Dimension,
    EvidenceType,
    Origin,
    RigorItem,
    VenueVerdict,
    VerdictLevel,
    WorkRef,
)

D = Dimension
ALL_R = {item: True for item in RigorItem}


def judge(
    value: float, family: str = "openai", model: str | None = None, prompt: str | None = None
) -> JudgeScore:
    return JudgeScore(
        model=model or f"{family}:m", family=family, value=value, rationale="r", prompt_ref=prompt
    )


def scores(**values: float) -> dict[Dimension, DimensionScore]:
    return {Dimension(k): DimensionScore(value=v) for k, v in values.items()}


def point(status: PointStatus = PointStatus.CANDIDATE, **extra: object) -> ResearchPoint:
    extra.setdefault("rubric_version", RUBRIC_VERSION)
    return ResearchPoint(id="P0001", origin=Origin.AGENT, title="t", status=status, **extra)


def verdict(target: str, level: VerdictLevel, gaps: list[str] | None = None) -> VenueVerdict:
    return VenueVerdict(target_id=target, level=level, gaps=gaps or [])


GOOD = dict(N=4, S=4, F=4, V=4, C=4)


# --- anchors ----------------------------------------------------------------------------------


def test_anchors_cover_every_dimension_with_six_levels() -> None:
    assert set(ANCHORS) == set(Dimension)
    for texts in ANCHORS.values():
        assert len(texts) == 6
        assert all(text and text == text.strip() for text in texts)
    assert ANCHORS[D.N][0] == "Refuted by a specific paper"
    assert ANCHORS[D.E][3] == "Consistently beats the baseline over ≥3 random seeds"


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_anchor_messages_exist(locale: str) -> None:
    catalog = json.loads((Path(locales_root()) / locale / "points.json").read_text(encoding="utf-8"))
    for dim, texts in ANCHORS.items():
        for level, text in enumerate(texts):
            key = f"points.anchor.{dim.value}.{level}"
            assert key in catalog
            if locale == "en":
                assert catalog[key] == text  # the English catalog is generated from ANCHORS
    assert t("points.anchor.N.0", "zh-CN") == "被某篇具体论文否定"


# --- judges -----------------------------------------------------------------------------------


def test_aggregate_mean_and_disagreement() -> None:
    agg = aggregate_judges([judge(3), judge(4, "anthropic"), judge(5, "qwen")], evidence=["doi:10.1/x"])
    assert agg.value == 4.0
    assert agg.disagreement == 2.0
    assert agg.needs_human_review is True
    assert agg.evidence == ["doi:10.1/x"]
    assert len(agg.judges) == 3


@pytest.mark.parametrize(
    ("values", "review"),
    [
        ([3, 4, 4], False),
        ([3, 3, 3], False),
        ([2, 3.0, 3.01], True),
        ([0, 0, 5], True),
        ([2.5, 3.5, 3], False),
    ],
)
def test_human_review_only_above_one_point(values: list[float], review: bool) -> None:
    agg = aggregate_judges([judge(v) for v in values])
    assert agg.needs_human_review is review
    assert agg.disagreement == pytest.approx(max(values) - min(values))


def test_aggregate_needs_judges() -> None:
    with pytest.raises(ValueError):
        aggregate_judges([])


@given(st.lists(st.floats(min_value=0, max_value=5, allow_nan=False), min_size=1, max_size=8))
def test_aggregate_is_bounded(values: list[float]) -> None:
    agg = aggregate_judges([judge(v) for v in values])
    assert 0 <= agg.value <= 5
    assert min(values) - 1e-6 <= agg.value <= max(values) + 1e-6
    assert agg.needs_human_review == (agg.disagreement > 1)


def test_validate_panel() -> None:
    ok = [judge(3, "openai"), judge(3, "anthropic"), judge(4, "openai")]
    validate_panel(ok)
    assert panel_problems(ok) == []
    with pytest.raises(InvalidPanel) as info:
        validate_panel(ok[:2])
    assert info.value.details["problems"] == ["too_few_judges"]
    assert info.value.code == "point.invalid_panel"
    one_family = [judge(3, "openai"), judge(3, "OpenAI "), judge(4, "openai")]
    assert panel_problems(one_family) == ["too_few_families"]
    assert panel_problems([judge(1, "x")]) == ["too_few_judges", "too_few_families"]
    validate_panel(ok[:2], min_judges=2)
    with pytest.raises(InvalidPanel):
        validate_panel(ok, min_families=3)


def test_validate_panel_prompt_variants() -> None:
    same = [
        judge(3, "a", prompt="judge@1#aa"),
        judge(3, "b", prompt="judge@1#aa"),
        judge(3, "a", prompt="judge@1#aa"),
    ]
    assert panel_problems(same) == []
    assert panel_problems(same, min_prompt_variants=2) == ["too_few_prompt_variants"]
    varied = [*same[:2], judge(3, "a", prompt="judge@1#bb")]
    validate_panel(varied, min_prompt_variants=2)


# --- composite --------------------------------------------------------------------------------


def test_composite_is_weighted_geometric_mean() -> None:
    s = scores(N=5, S=5, F=5, V=5, C=5)
    assert composite(s, weights_for_profile("standard", False)) == 100.0
    s = scores(N=4, F=2)
    weights = {D.N: 3.0, D.F: 1.0}
    want = 100 * math.exp((3 * math.log(4 / 5) + 1 * math.log(2 / 5)) / 4)
    assert composite(s, weights) == pytest.approx(want, abs=0.01)


def test_composite_zero_dimension_fails_everything() -> None:
    s = scores(N=5, S=5, F=0, V=5, C=5)
    assert composite(s, weights_for_profile("top", False)) == 0.0
    # an unweighted zero does not matter
    assert composite(s, {D.N: 1.0, D.F: 0.0}) == 100.0


def test_composite_missing_dimensions_are_renormalized() -> None:
    full = composite(scores(N=4, S=4), {D.N: 1.0, D.S: 1.0, D.E: 5.0})
    assert full == 80.0
    assert composite({}, {D.N: 1.0}) is None
    assert composite(scores(E=3), weights_for_profile("standard", post_verification=False)) is None


def test_composite_accepts_plain_numbers() -> None:
    assert composite({D.N: 5.0, D.S: 5}, {D.N: 1, D.S: 1}) == 100.0


@given(
    st.dictionaries(
        st.sampled_from(list(Dimension)), st.floats(min_value=0, max_value=5, allow_nan=False), min_size=1
    ),
    st.sampled_from(sorted(WEIGHT_PROFILES)),
    st.booleans(),
)
def test_composite_bounds_and_monotonicity(values: dict, profile: str, post: bool) -> None:
    weights = weights_for_profile(profile, post)
    s = {d: DimensionScore(value=v) for d, v in values.items()}
    c = composite(s, weights)
    if c is None:
        assert not any(d in weights for d in values)
        return
    assert 0 <= c <= 100
    # raising any scored dimension never lowers the composite
    for dim in values:
        higher = dict(s)
        higher[dim] = DimensionScore(value=min(5.0, values[dim] + 1))
        c2 = composite(higher, weights)
        assert c2 is not None and c2 >= c - 1e-9


def test_weight_profiles() -> None:
    assert set(WEIGHT_PROFILES) == {"top", "standard", "entry"}
    top, std, entry = (WEIGHT_PROFILES[k] for k in ("top", "standard", "entry"))

    def share(profile: dict, dim: Dimension) -> float:
        return profile[dim] / sum(profile.values())

    for dim in (D.N, D.E):
        assert share(top, dim) > share(std, dim) > share(entry, dim)
    for dim in (D.F, D.V):
        assert share(entry, dim) > share(std, dim) > share(top, dim)
    assert D.E not in weights_for_profile("top", post_verification=False)
    assert set(weights_for_profile("top", post_verification=False)) == set(PRE_DIMENSIONS)
    assert D.E in weights_for_profile("entry", post_verification=True)
    with pytest.raises(KeyError):
        weights_for_profile("nope", False)


def test_profiles_change_the_ranking() -> None:
    novel = scores(N=5, S=4, F=2, V=2, C=4)
    easy = scores(N=2, S=3, F=5, V=5, C=4)
    top = weights_for_profile("top", False)
    entry = weights_for_profile("entry", False)
    assert composite(novel, top) > composite(easy, top)
    assert composite(easy, entry) > composite(novel, entry)


def test_legacy_scores_are_not_ranked() -> None:
    current = point(scores=scores(**GOOD))
    legacy = point(scores=scores(**GOOD), rubric_version="rubric-0")
    assert not is_legacy(current) and is_legacy(legacy)
    assert is_legacy("rubric-0") and not is_legacy(None) and not is_legacy(RUBRIC_VERSION)
    assert ranking_scores(current) == current.scores
    assert ranking_scores(legacy) == {}


# --- gates ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("values", "kwargs", "failures"),
    [
        (GOOD, {}, []),
        ({**GOOD, "N": 2, "F": 2}, {}, []),
        ({**GOOD, "N": 1.9}, {}, ["novelty_low"]),
        ({**GOOD, "N": 0}, {}, ["novelty_refuted"]),
        (GOOD, {"refuted": True}, ["novelty_refuted"]),
        ({**GOOD, "F": 1}, {}, ["feasibility_low"]),
        (GOOD, {"ethics_blocked": True}, ["ethics_block"]),
        ({"S": 3}, {}, ["missing_score_N", "missing_score_F"]),
        (
            {**GOOD, "N": 1, "F": 1},
            {"ethics_blocked": True},
            ["novelty_low", "feasibility_low", "ethics_block"],
        ),
    ],
)
def test_pre_gates(values: dict, kwargs: dict, failures: list[str]) -> None:
    s = scores(**values)
    assert pre_gate_failures(s, **kwargs) == failures
    assert passes_pre_gates(s, **kwargs) is (not failures)


@pytest.mark.parametrize(
    ("e", "rigor", "ok"),
    [
        (3, ALL_R, True),
        (5, ALL_R, True),
        (2.9, ALL_R, False),
        (4, {**ALL_R, RigorItem.NO_LEAKAGE: False}, False),
        (4, {**ALL_R, RigorItem.FAIR_BASELINE: None}, False),
        (4, {k: v for k, v in ALL_R.items() if k is not RigorItem.SEALED_EVALUATOR}, False),
        (None, ALL_R, False),
    ],
)
def test_experiment_verified(e: float | None, rigor: dict, ok: bool) -> None:
    s = scores(**GOOD) if e is None else scores(**GOOD, E=e)
    assert experiment_verified(s, rigor) is ok


@pytest.mark.parametrize(
    ("reviews", "ok"),
    [
        ([("openai", True), ("anthropic", True)], True),
        ([("openai", True), ("openai", True)], False),
        ([("openai", True), ("anthropic", False)], False),
        ([("openai", True)], False),
        ([], False),
        ([("openai", True), ("anthropic", True), ("qwen", True)], True),
    ],
)
def test_reasoning_verified(reviews: list[tuple[str, bool]], ok: bool) -> None:
    items = [ReasoningReview(model=f"{f}:m", family=f, passed=p) for f, p in reviews]
    assert reasoning_verified(items) is ok


def test_meets_save_rule() -> None:
    vs = [verdict("a", VerdictLevel.BELOW), verdict("b", VerdictLevel.BORDERLINE)]
    assert meets_save_rule(vs)
    assert not meets_save_rule(vs, "meets")
    assert meets_save_rule([*vs, verdict("c", VerdictLevel.MEETS)], VerdictLevel.MEETS)
    assert not meets_save_rule([verdict("x", VerdictLevel.OUT_OF_SCOPE)])
    assert not meets_save_rule([])


# --- classification ---------------------------------------------------------------------------


def _reviews(
    *passed: bool, families: tuple[str, ...] = ("openai", "anthropic", "qwen")
) -> list[ReasoningReview]:
    return [
        ReasoningReview(model="m", family=families[i % len(families)], passed=p) for i, p in enumerate(passed)
    ]


EXP = EvidenceType.EXPERIMENT
REA = EvidenceType.REASONING


@pytest.mark.parametrize(
    ("values", "kwargs", "outcome", "reasons"),
    [
        ({**GOOD, "E": 3}, {"evidence_type": EXP, "rigor": ALL_R}, PointStatus.VERIFIED, ["passed"]),
        (
            {**GOOD, "E": 3},
            {"evidence_type": EXP, "rigor": ALL_R, "meets_save_rule": False},
            PointStatus.BELOW_BAR,
            ["save_rule_failed"],
        ),
        (
            {**GOOD, "E": 0},
            {"evidence_type": EXP, "rigor": ALL_R},
            PointStatus.REJECTED,
            ["evidence_refuted"],
        ),
        (
            {**GOOD, "E": 1},
            {"evidence_type": EXP, "rigor": ALL_R},
            PointStatus.INCONCLUSIVE,
            ["evidence_weak"],
        ),
        (
            {**GOOD, "E": 2},
            {"evidence_type": EXP, "rigor": ALL_R},
            PointStatus.INCONCLUSIVE,
            ["evidence_weak"],
        ),
        ({**GOOD, "E": 4}, {"evidence_type": EXP, "rigor": {}}, PointStatus.INCONCLUSIVE, ["rigor_failed"]),
        (GOOD, {"evidence_type": EXP}, PointStatus.INCONCLUSIVE, ["missing_evidence"]),
        ({**GOOD, "E": 4}, {"evidence_type": None}, PointStatus.INCONCLUSIVE, ["missing_evidence"]),
        ({**GOOD, "E": 4}, {"evidence_type": "undecided"}, PointStatus.INCONCLUSIVE, ["missing_evidence"]),
        (
            {**GOOD, "N": 0, "E": 4},
            {"evidence_type": EXP, "rigor": ALL_R},
            PointStatus.REJECTED,
            ["novelty_refuted"],
        ),
        (
            {**GOOD, "E": 4},
            {"evidence_type": EXP, "rigor": ALL_R, "refuted": True},
            PointStatus.REJECTED,
            ["novelty_refuted"],
        ),
        (
            {**GOOD, "F": 1, "E": 4},
            {"evidence_type": EXP, "rigor": ALL_R},
            PointStatus.REJECTED,
            ["feasibility_low"],
        ),
        (
            {**GOOD, "E": 4},
            {"evidence_type": EXP, "rigor": ALL_R, "ethics_blocked": True},
            PointStatus.REJECTED,
            ["ethics_block"],
        ),
        ({**GOOD, "N": 1, "E": 1}, {"evidence_type": EXP}, PointStatus.REJECTED, ["novelty_low"]),
        (
            {"S": 3, "E": 4},
            {"evidence_type": EXP, "rigor": ALL_R},
            PointStatus.INCONCLUSIVE,
            ["missing_score_N", "missing_score_F"],
        ),
        (
            GOOD,
            {"evidence_type": REA, "reasoning_reviews": _reviews(True, True)},
            PointStatus.VERIFIED,
            ["passed"],
        ),
        (
            GOOD,
            {"evidence_type": REA, "reasoning_reviews": _reviews(True, False)},
            PointStatus.INCONCLUSIVE,
            ["reasoning_split"],
        ),
        (
            GOOD,
            {"evidence_type": REA, "reasoning_reviews": _reviews(False, False)},
            PointStatus.REJECTED,
            ["reasoning_refuted"],
        ),
        (
            GOOD,
            {"evidence_type": REA, "reasoning_reviews": _reviews(True, True, families=("a",))},
            PointStatus.INCONCLUSIVE,
            ["reasoning_insufficient"],
        ),
        (GOOD, {"evidence_type": REA}, PointStatus.INCONCLUSIVE, ["reasoning_insufficient"]),
        (
            {**GOOD, "E": 0},
            {"evidence_type": REA, "reasoning_reviews": _reviews(True, True)},
            PointStatus.REJECTED,
            ["evidence_refuted"],
        ),
        (
            GOOD,
            {"evidence_type": REA, "reasoning_reviews": _reviews(True, True), "meets_save_rule": False},
            PointStatus.BELOW_BAR,
            ["save_rule_failed"],
        ),
    ],
)
def test_classify_verification(values: dict, kwargs: dict, outcome: PointStatus, reasons: list[str]) -> None:
    kwargs = {"meets_save_rule": True, **kwargs}
    result = classify_verification(scores(**values), **kwargs)
    assert result.outcome is outcome
    assert result.reasons == reasons


def test_classify_point_reads_the_card() -> None:
    p = point(
        scores=scores(**GOOD, E=4),
        rigor=ALL_R,
        evidence_type=EXP,
        refuted_by=WorkRef(key="doi:10.1/x", title="Prior"),
    )
    assert classify_point(p, meets_save_rule=True).outcome is PointStatus.REJECTED
    p.refuted_by = None
    assert classify_point(p, meets_save_rule=True).outcome is PointStatus.VERIFIED
    p.ethics_block = "human subjects"
    assert classify_point(p, meets_save_rule=True).reasons == ["ethics_block"]


# --- conclusions ------------------------------------------------------------------------------


def _c(
    p: ResearchPoint,
    comp: float | None,
    verdicts: list[VenueVerdict] | None = None,
    target: str | None = None,
):
    c = build_conclusion(p, comp, verdicts, primary_target=target)
    return (
        c.value,
        c.reason_key.removeprefix("points.reason."),
        c.next_step_key.removeprefix("points.next_step."),
        c.args,
    )


NR, GAPS, REC = Conclusion.NOT_RECOMMENDED, Conclusion.DOABLE_WITH_GAPS, Conclusion.RECOMMEND


def test_conclusion_hard_gates() -> None:
    p = point(scores=scores(**GOOD), refuted_by=WorkRef(key="doi:1", title="Prior art"))
    assert _c(p, 70) == (NR, "novelty_refuted_by", "archive", {"work": "Prior art"})
    assert _c(point(scores=scores(**{**GOOD, "N": 0})), 0)[:3] == (NR, "novelty_refuted", "archive")
    assert _c(point(scores=scores(**GOOD), ethics_block="x"), 70)[:2] == (NR, "ethics_block")
    assert _c(point(scores=scores(**{**GOOD, "N": 1})), 30)[:3] == (NR, "novelty_low", "rethink")
    assert _c(point(scores=scores(**{**GOOD, "F": 1})), 30)[:3] == (NR, "feasibility_low", "rethink")


@pytest.mark.parametrize(
    ("values", "evidence", "reason"),
    [
        ({**GOOD, "F": 1}, None, "feasibility_low"),
        ({**GOOD, "N": 1}, None, "novelty_low"),
        ({**GOOD, "E": 0}, EXP, "evidence_refuted"),
        (GOOD, REA, "reasoning_refuted"),
        ({**GOOD, "E": 4}, EXP, "rejected"),
    ],
)
def test_conclusion_rejected_reasons(values: dict, evidence: EvidenceType | None, reason: str) -> None:
    p = point(PointStatus.REJECTED, scores=scores(**values), evidence_type=evidence)
    assert _c(p, 50)[:3] == (NR, reason, "archive")


def test_conclusion_below_bar_and_archived_negative_memory() -> None:
    p = point(PointStatus.BELOW_BAR, scores=scores(**GOOD))
    assert _c(p, 80)[:3] == (NR, "below_bar", "retarget")
    archived = point(PointStatus.ARCHIVED, archived_from=PointStatus.BELOW_BAR, scores=scores(**GOOD))
    # judged by the status it had, but nothing but restore / purge can be done to an archived point
    assert _c(archived, 80)[:3] == (NR, "below_bar", "none")


def test_conclusion_without_current_scores() -> None:
    # regression: a new, unscored user point read "doable, with clear gaps" before any assessment
    none = Conclusion.NOT_ASSESSED
    assert _c(point(PointStatus.UNVERIFIED, rubric_version=None), None)[:3] == (none, "not_scored", "verify")
    assert _c(point(PointStatus.QUEUED, rubric_version=None), None)[:3] == (
        none,
        "not_scored",
        "wait_verification",
    )
    assert _c(point(PointStatus.VERIFIED, rubric_version=None), None)[:3] == (none, "not_scored", "score")
    legacy = point(scores=scores(**GOOD), rubric_version="rubric-0")
    assert _c(legacy, None)[:3] == (GAPS, "legacy_scores", "rescore")
    # gates are not judged on legacy scores
    legacy_zero = point(scores=scores(**{**GOOD, "N": 0}), rubric_version="rubric-0")
    assert _c(legacy_zero, None)[1] == "legacy_scores"


def test_conclusion_inconclusive() -> None:
    p = point(PointStatus.INCONCLUSIVE, scores=scores(**GOOD, E=2))
    assert _c(p, 70)[:3] == (GAPS, "inconclusive", "retry_or_reasoning")
    # after a reasoning verification, "switch to reasoning verification" makes no sense
    reasoned = p.model_copy(update={"evidence_type": EvidenceType.REASONING})
    assert _c(reasoned, 70)[:3] == (GAPS, "inconclusive", "retry_or_archive")


# --- experiment evidence conclusions (design §7, test 19) ---------------------------------------


def evidence(
    e_score: int, *, void: bool = False, rigor: dict | None = None, metric: str = "acc"
) -> ExperimentEvidence:
    return ExperimentEvidence(
        metric=metric,
        better="higher",
        runs=[
            EvidenceRun(run_id="R0001", experiment_id="E0001", arm="method", used=True),
            EvidenceRun(run_id="R0002", experiment_id="E0001", arm="baseline", used=True),
        ],
        values=[],
        method=EvidenceArm(seeds=[1], n=1, mean=0.9, std=None),
        baseline=EvidenceArm(seeds=[1], n=1, mean=0.5, std=None),
        difference=0.4,
        paired=True,
        stable=False,
        p_value=None,
        seeds=1,
        e_score=e_score,
        reason="stable",
        notes=[],
        rule_version="experiment-evidence-1",
        rigor=ALL_R if rigor is None else rigor,
        void_runs=["R0001"] if void else [],
    )


def test_conclusion_rejected_with_valid_refuting_evidence() -> None:
    p = point(
        PointStatus.REJECTED, scores=scores(**GOOD, E=4), evidence_type=REA, experiment_evidence=evidence(0)
    )
    assert _c(p, 50)[:3] == (NR, "evidence_refuted", "archive")


def test_conclusion_experiment_refutes() -> None:
    p = point(PointStatus.VERIFIED, scores=scores(**GOOD), experiment_evidence=evidence(0))
    assert _c(p, 70) == (NR, "experiment_refutes", "review_evidence", {"metric": "acc"})


def test_conclusion_evidence_void() -> None:
    p = point(PointStatus.VERIFIED, scores=scores(**GOOD), experiment_evidence=evidence(3, void=True))
    assert _c(p, 70) == (GAPS, "evidence_void", "record_evidence", {"runs": "R0001"})


def test_conclusion_experiment_inconclusive() -> None:
    p = point(PointStatus.VERIFIED, scores=scores(**GOOD), experiment_evidence=evidence(2))
    assert _c(p, 70) == (GAPS, "experiment_inconclusive", "strengthen_experiment", {"metric": "acc", "score": 2})


def test_a_refuted_reasoning_stays_next_to_a_refuted_experiment() -> None:
    reviews = [ReasoningReview(model=f"{f}:m", family=f, passed=False) for f in ("a", "b")]
    result = classify_verification(
        scores(**GOOD, E=0), evidence_type=REA, meets_save_rule=True, reasoning_reviews=reviews
    )
    assert result.outcome is PointStatus.REJECTED
    assert result.reasons == ["evidence_refuted", "reasoning_refuted"]


def test_conclusion_rigor_incomplete() -> None:
    rigor = {**ALL_R, RigorItem.NO_LEAKAGE: None}
    p = point(PointStatus.VERIFIED, scores=scores(**GOOD), experiment_evidence=evidence(3, rigor=rigor))
    assert _c(p, 70) == (GAPS, "rigor_incomplete", "complete_rigor", {})


def test_conclusion_passing_evidence_does_not_add_a_gap() -> None:
    p = point(PointStatus.VERIFIED, scores=scores(**GOOD, E=3), experiment_evidence=evidence(3))
    assert _c(p, 70) == (REC, "high_score", "assess_venues", {"score": 70})
    p.experiment_evidence.rigor = {}
    assert _c(p, 70) == (GAPS, "rigor_incomplete", "complete_rigor", {})


@pytest.mark.parametrize("kind", [EXP, REA, None])
def test_e_zero_rejects_for_every_evidence_kind(kind: EvidenceType | None) -> None:
    result = classify_verification(
        scores(**GOOD, E=0),
        evidence_type=kind,
        meets_save_rule=True,
        rigor=ALL_R,
        reasoning_reviews=_reviews(True, True),
    )
    assert result.outcome is PointStatus.REJECTED
    assert "evidence_refuted" in result.reasons


def test_conclusion_with_verdicts() -> None:
    s = scores(**GOOD)
    meets = [verdict("ccf-b", VerdictLevel.MEETS), verdict("ccf-a", VerdictLevel.BELOW)]
    assert _c(point(PointStatus.VERIFIED, scores=s), 75, meets, "ccf-a") == (
        REC,
        "meets_target",
        "select",
        {"target": "ccf-b"},
    )
    assert _c(point(PointStatus.CANDIDATE, scores=s), 75, meets)[:3] == (REC, "meets_target", "verify")
    assert _c(point(PointStatus.SELECTED, scores=s), 75, meets)[2] == "start_work"
    assert _c(point(PointStatus.IN_PROGRESS, scores=s), 75, meets)[2] == "continue_work"
    assert _c(point(PointStatus.COMPLETED, scores=s), 75, meets)[2] == "none"
    low = _c(point(PointStatus.VERIFIED, scores=scores(N=3, S=3, F=2, V=3, C=3)), 55, meets)
    assert low == (GAPS, "low_composite", "strengthen", {"score": 55, "dimension": "F"})
    review = scores(**GOOD)
    review[D.S] = DimensionScore(value=4, disagreement=2, needs_human_review=True)
    assert _c(point(PointStatus.VERIFIED, scores=review), 80, meets) == (
        GAPS,
        "judges_disagree",
        "review_scores",
        {"dimension": "S"},
    )
    border = [verdict("ccf-a", VerdictLevel.BORDERLINE, ["3-seed ablation", "stronger baseline"])]
    assert _c(point(PointStatus.VERIFIED, scores=s), 75, border) == (
        GAPS,
        "borderline_target",
        "close_gap",
        {"target": "ccf-a", "gaps": 2, "gap": "3-seed ablation"},
    )
    no_gaps = _c(point(PointStatus.VERIFIED, scores=s), 75, [verdict("x", VerdictLevel.BORDERLINE)])
    assert no_gaps[:3] == (GAPS, "borderline_target", "strengthen")
    none = [verdict("a", VerdictLevel.BELOW), verdict("b", VerdictLevel.OUT_OF_SCOPE)]
    assert _c(point(PointStatus.VERIFIED, scores=s), 90, none)[:3] == (NR, "no_target_reached", "retarget")


def test_conclusion_defaults_to_point_verdicts_and_primary_venue() -> None:
    p = point(
        PointStatus.VERIFIED,
        scores=scores(**GOOD),
        venue_fit=[verdict("a", VerdictLevel.MEETS), verdict("b", VerdictLevel.MEETS)],
        primary_venue="b",
    )
    assert _c(p, 80)[3] == {"target": "b"}


def test_conclusion_composite_only() -> None:
    s = scores(**GOOD)
    assert _c(point(PointStatus.CANDIDATE, scores=s), 72.4) == (REC, "high_score", "verify", {"score": 72})
    assert _c(point(PointStatus.VERIFIED, scores=s), 72, None, "ccf-a")[2:] == (
        "select",
        {"score": 72, "target": "ccf-a"},
    )
    assert _c(point(PointStatus.VERIFIED, scores=s), 72)[2] == "assess_venues"
    assert _c(point(scores=scores(N=3, S=2, F=3, V=3, C=3)), 45) == (
        GAPS,
        "low_composite",
        "strengthen",
        {"score": 45, "dimension": "S"},
    )
    assert _c(point(scores=s), 39.6)[:2] == (NR, "weak_overall")
    review = scores(**GOOD)
    review[D.C] = DimensionScore(value=4, disagreement=1.5, needs_human_review=True)
    assert _c(point(scores=review), 90)[:2] == (GAPS, "judges_disagree")
    assert _c(point(scores=review), 30)[:2] == (NR, "weak_overall")


def test_best_verdict_prefers_level_then_primary() -> None:
    vs = [
        verdict("a", VerdictLevel.BORDERLINE),
        verdict("b", VerdictLevel.MEETS),
        verdict("c", VerdictLevel.MEETS),
    ]
    assert best_verdict(vs).target_id == "b"
    assert best_verdict(vs, "c").target_id == "c"
    assert best_verdict([]) is None


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_every_conclusion_key_is_translated(locale: str) -> None:
    """Every reason / next-step key build_conclusion can produce exists in the catalogs."""
    catalog = json.loads((Path(locales_root()) / locale / "points.json").read_text(encoding="utf-8"))
    import inspect

    from orange_core.points import scoring

    src = (
        inspect.getsource(scoring.build_conclusion)
        + inspect.getsource(scoring._judge)
        + inspect.getsource(scoring._next_for_status)
    )
    import re

    codes = set(re.findall(r'_conclusion\(\s*\w+,\s*"(\w+)",\s*"(\w+)"', src))
    assert codes  # sanity
    for reason, step in codes:
        assert f"points.reason.{reason}" in catalog
        assert f"points.next_step.{step}" in catalog
    for step in re.findall(r'return \(?"(\w+)"', src):
        assert f"points.next_step.{step}" in catalog
    for step in ("restore", "none"):  # archived points
        assert f"points.next_step.{step}" in catalog


@pytest.mark.parametrize(("flags", "expected"), [
    ([], "insufficient"), ([False], "insufficient"), ([True, False], "split"),
    ([False, False], "failed"), ([True, True], "passed"),
])
def test_unanimity_without_check(flags, expected):
    reviews = [ReasoningReview(model=f"x:{i}", family=str(i), passed=b) for i, b in enumerate(flags)]
    assert reasoning_outcome(reviews) == expected
    assert reasoning_refuted(reviews) == (expected == "failed")
    assert reasoning_verified(reviews) == (expected == "passed")


@pytest.mark.parametrize(("outcome", "expected", "reason"), [
    ("failed", PointStatus.REJECTED, "reasoning_fatal"),
    ("undecided", PointStatus.INCONCLUSIVE, "reasoning_undecided"),
    ("passed", PointStatus.VERIFIED, "reasoning_no_fatal"),
])
def test_stored_check_has_priority_over_compatibility_flags(outcome, expected, reason):
    from orange_core.points.evidence import evidence_outcome

    check = ReasoningCheck(rule="defects-1", outcome=outcome)
    reviews = [ReasoningReview(model=f"x:{f}", family=f, passed=outcome != "passed") for f in "ab"]
    assert reasoning_outcome(reviews, check) == outcome
    assert reasoning_refuted(reviews, check) == (outcome == "failed")
    assert reasoning_verified(reviews, check) == (outcome == "passed")
    p = point(expected, scores=scores(**GOOD), evidence_type=REA, reasoning_reviews=reviews, reasoning_check=check)
    check.card_digest = card_digest(p)
    result = classify_point(p, meets_save_rule=True)
    assert result.outcome == expected and result.reasons == [reason]
    if outcome != "passed":
        conclusion = build_conclusion(p, 80)
        assert conclusion.reason_key == f"points.reason.{reason}"
        assert conclusion.next_step_key == ("points.next_step.archive" if outcome == "failed" else "points.next_step.settle_defect")
    else:
        assert classify_point(p, meets_save_rule=False).reasons == ["save_rule_failed"]
    p.status = PointStatus.VERIFIED
    p.scores = scores(**GOOD, E=2)
    assert evidence_outcome(p, None) == expected
    p.scores = scores(**GOOD, E=0)
    assert classify_point(p, meets_save_rule=True).reasons == (
        ["evidence_refuted", "reasoning_fatal"] if outcome == "failed" else ["evidence_refuted"]
    )
