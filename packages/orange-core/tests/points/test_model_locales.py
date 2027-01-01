"""Card model serialization and the ``points`` locale namespace."""

from __future__ import annotations

import functools
import itertools
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import get_args

import pytest
from orange_core.errors import OrangeError
from orange_core.events import Actor
from orange_core.i18n import t
from orange_core.points import review_rule, scoring, service, states, views
from orange_core.points.model import (
    EDITABLE_FIELDS,
    PATCHABLE_FIELDS,
    DefectCheck,
    PointFlag,
    PointFlags,
    ReasoningCheck,
    ResearchPoint,
    ReviewCounterexample,
    ReviewDefect,
    Transition,
    ValidationKind,
)
from orange_core.points.states import Action, InvalidTransition, PointStatus, Stage, plan_transition
from orange_core.resources import locales_root
from orange_core.shared_types import (
    Conclusion,
    Confidence,
    Dimension,
    EvidenceType,
    Origin,
    RigorItem,
    VenueVerdict,
    VerdictLevel,
)

TS = datetime(2026, 11, 27, 12, tzinfo=UTC)


def _catalog(locale: str, name: str = "points.json") -> dict[str, str]:
    return json.loads((Path(locales_root()) / locale / name).read_text(encoding="utf-8"))


# --- model ------------------------------------------------------------------------------------


def test_round_trip_and_flags() -> None:
    p = ResearchPoint(
        id="P0007",
        slug="x",
        origin=Origin.USER,
        title="T",
        status=PointStatus.QUEUED,
        flags=PointFlags(open_blocking_questions={"Q0003", "Q0001"}, stale=True, stale_reasons=["a"]),
        scores={Dimension.N: {"value": 3}},
        rigor={RigorItem.NO_LEAKAGE: None},
        venue_fit=[VenueVerdict(target_id="ccf-a", level=VerdictLevel.MEETS)],
        history=[
            Transition(from_=None, to=PointStatus.UNVERIFIED, action="create", actor=Actor.user(), ts=TS)
        ],
    )
    data = p.model_dump(mode="json")
    assert data["flags"]["open_blocking_questions"] == ["Q0001", "Q0003"]
    assert data["flags"]["needs_input"] is True
    assert data["history"][0]["from"] is None and data["history"][0]["to"] == "unverified"
    again = ResearchPoint.model_validate(data)
    assert again == p
    assert again.needs_input and again.score_value("N") == 3 and again.score_value(Dimension.E) is None
    assert again.verdict_for("ccf-a").level is VerdictLevel.MEETS and again.verdict_for("x") is None
    assert again.views_dirname() == "P0007-x"
    assert again.model_copy(update={"slug": ""}).views_dirname() == "P0007"
    assert not again.is_archived
    assert ResearchPoint.model_validate_json(p.model_dump_json()) == p


def test_transition_accepts_both_spellings() -> None:
    a = Transition.model_validate(
        {
            "from": "queued",
            "to": "verifying",
            "action": "start_verify",
            "actor": {"kind": "system", "id": "x"},
            "ts": TS.isoformat(),
        }
    )
    b = Transition(
        from_=PointStatus.QUEUED,
        to=PointStatus.VERIFYING,
        action="start_verify",
        actor=Actor.system("x"),
        ts=TS,
    )
    assert a == b


def test_field_sets() -> None:
    assert {"title", "problem", "hypothesis", "motivation", "method"} <= EDITABLE_FIELDS
    assert EDITABLE_FIELDS < PATCHABLE_FIELDS
    forbidden = {"id", "status", "stage", "revision", "history", "scores", "flags", "cost_usd", "origin"}
    assert not (forbidden & PATCHABLE_FIELDS)
    assert PATCHABLE_FIELDS <= set(ResearchPoint.model_fields)


def test_score_bounds() -> None:
    with pytest.raises(ValueError):
        ResearchPoint(id="P1", origin="agent", title="t", status="candidate", scores={"N": {"value": 5.5}})


# --- locales ----------------------------------------------------------------------------------


@functools.cache
def _transition_error_reasons() -> frozenset[str]:
    reasons: set[str] = set()
    options = {
        "origin": [None, Origin.USER],
        "outcome": [None, "verified", "selected"],
        "direction_confirmed": [False, True],
        "primary_venue": [None, "x"],
        "stage": [None, Stage.PLANNING, Stage.WRITING],
        "current_stage": [None, Stage.WRITING],
        "reason": [None],
        "archived_from": [None],
        "needs_input": [False, True],
        "paused": [False, True],
        "revision_unchecked": [False, True],
    }
    keys = list(options)
    for status, action in itertools.product(PointStatus, Action):
        for combo in itertools.product(*(options[k] for k in keys)):
            try:
                plan_transition(status, action, **dict(zip(keys, combo, strict=True)))
            except InvalidTransition as exc:
                reasons.add(exc.reason)
    # malformed context values (bad user input) are refused with their own reasons
    for status, action, ctx in (
        (PointStatus.SELECTED, Action.START_WORK, {"stage": "bogus"}),
        (PointStatus.IN_PROGRESS, Action.ADVANCE_STAGE, {"stage": "bogus"}),
        (PointStatus.QUEUED, Action.DEQUEUE, {"origin": "bogus"}),
    ):
        try:
            plan_transition(status, action, **ctx)
        except InvalidTransition as exc:
            reasons.add(exc.reason)
    return frozenset(reasons)


def test_namespace_files_have_identical_keys() -> None:
    for name in ("points.json", "errors.points.json"):
        assert set(_catalog("en", name)) == set(_catalog("zh-CN", name))


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_every_enum_value_is_translated(locale: str) -> None:
    cat = _catalog(locale)
    required = [
        *(f"points.status.{s.value}" for s in PointStatus),
        *(f"points.status_label.verified_{e.value}" for e in EvidenceType),
        *(f"points.stage.{s.value}" for s in Stage),
        *(f"points.action.{a.value}" for a in Action),
        "points.action.create",
        *(f"points.origin.{o.value}" for o in Origin),
        *(f"points.dimension.{d.value}" for d in Dimension),
        *(f"points.rigor.{r.value}" for r in RigorItem),
        *(f"points.conclusion.{c.value}" for c in Conclusion),
        *(f"points.flag.{f.value}" for f in PointFlag),
        "points.flag.needs_input",
        *(f"points.validation_kind.{k.value}" for k in ValidationKind),
        *(f"points.evidence_type.{e.value}" for e in EvidenceType),
        *(f"points.verdict.{v.value}" for v in VerdictLevel),
        *(f"points.confidence.{c.value}" for c in Confidence),
        *(f"points.transition_error.{r}" for r in _transition_error_reasons()),
        *(
            f"points.panel_problem.{p}"
            for p in ("too_few_judges", "too_few_families", "too_few_prompt_variants")
        ),
        *(f"points.archive_reason.{r}" for r in ("below_bar", "aged_out")),
        "points.reason.reasoning_fatal",
        "points.reason.reasoning_undecided",
        "points.next_step.settle_defect",
        "points.next_step.verify_again",
        "points.status_label.verified_reasoning_checked",
        "points.revise_error.wrong_status",
        "points.revise_error.no_failed_review",
        "points.stale_reason.edited_after_verification",
    ]
    missing = [key for key in required if key not in cat]
    assert missing == []
    assert all(v.strip() for v in cat.values())


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_review_codes_are_translated(locale: str) -> None:
    cat = _catalog(locale)
    codes = {
        "kind": review_rule.FATAL_KINDS | review_rule.FIXABLE_KINDS,
        "verdict": get_args(DefectCheck.model_fields["verdict"].annotation),
        "effect": get_args(ReviewCounterexample.model_fields["effect"].annotation),
        "group": get_args(ReviewDefect.model_fields["state"].annotation),
        "outcome": get_args(ReasoningCheck.model_fields["outcome"].annotation),
        "note": ("no_proof", "work_not_listed", "quote_not_found", "source_removed",
                 "from_counterexample", "raised_by_two", "over_limit"),
    }
    for group, values in codes.items():
        assert values
        for value in values:
            assert cat[f"points.review.{group}.{value}"].strip()
    assert cat["points.review.no_repair"].strip()
    for reason in ("no_check", "not_a_fix", "no_such_item", "busy"):
        assert cat[f"points.fix_error.{reason}"].strip()


def test_every_transition_error_reason_is_documented() -> None:
    import re

    doc = states.InvalidTransition.__doc__ or ""
    documented = set(re.findall(r"``(\w+)``", doc.split("``reason`` is a stable code", 1)[1])) - {
        "details",
        "reason",
    }
    documented = {r for r in documented if not r.startswith("points")}
    assert _transition_error_reasons() == documented


def _error_classes() -> list[type[OrangeError]]:
    out = []
    for module in (states, scoring, service, views):
        for value in vars(module).values():
            if (
                isinstance(value, type)
                and issubclass(value, OrangeError)
                and value.__module__ == module.__name__
            ):
                out.append(value)
    return out


@pytest.mark.parametrize("locale", ["en", "zh-CN"])
def test_error_codes_have_messages(locale: str) -> None:
    classes = _error_classes()
    assert {c.code for c in classes} == {
        "point.invalid_transition",
        "point.invalid_panel",
        "point.not_found",
        "point.field_not_editable",
        "point.invalid_flag",
        "point.view_missing",
        "point.unverified_reference",
        "point.invalid_score",
        "point.upgrade_experiment_missing",
        "point.fix_refused",
        "point.score_review_refused",
        "point.rating_changed",
        "point.rating_refused",
        "point.purge_not_confirmed",
        "point.evidence_runs_refused",
        "point.evidence_split_ambiguous",
        "point.evidence_metric_unknown",
        "point.revise_refused",
    }
    errors = _catalog(locale, "errors.points.json")
    for cls in classes:
        assert f"errors.{cls.code}" in errors


def test_messages_format() -> None:
    assert (
        t("points.reason.borderline_target", "en", target="ccf-b", gaps=1) == "Borderline for ccf-b (1 gap)."
    )
    assert (
        t("points.reason.borderline_target", "zh-CN", target="ccf-b", gaps=0)
        == "接近 ccf-b 的要求（没有列出缺口）。"
    )
    assert (
        t("points.next_step.close_gap", "zh-CN", gap="3 种子消融实验", target="CCF-B")
        == "补上“3 种子消融实验”后，可以冲 CCF-B。"
    )
    assert (
        t("points.reason.judges_disagree", "en", dimension="E") == "The judges disagree on evidence strength."
    )
    assert t("points.view.cost_usd", "en", amount=0.125) == "US$0.125"
    # the status (no target meets the save rule) reads differently from a single target's verdict
    assert t("points.status.below_bar", "zh-CN") == "未达任何目标"
    assert t("points.verdict.below", "zh-CN") == "未达标"
