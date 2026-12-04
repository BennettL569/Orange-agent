"""Point lifecycle completion (p03): score review, staleness on config changes, budget pause reason,
literature checks and the per-target composite column of venue-fit.md."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.config import VenueTarget, patch_config
from orange_core.events import Actor
from orange_core.points import (
    Action,
    PointService,
    PointStatus,
    ScoreReviewRefused,
)
from orange_core.points.staleness import stale_reasons_for_config
from orange_core.points.views import render_views, set_composites_resolver, write_views
from orange_core.shared_types import Dimension, EvidenceType
from orange_core.workspace import Workspace, open_workspace

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))


def panel(value: float, spread: tuple[float, ...] | None = None) -> dict[str, Any]:
    values = spread or (value, value, value)
    return {
        "value": sum(values) / len(values),
        "evidence": ["doi:10.1/x"],
        "judges": [{"model": m, "family": f, "value": v} for (m, f), v in zip(PANEL, values, strict=True)],
    }


GOOD = {d: panel(4) for d in "NSFVC"}


@pytest.fixture
def manual(workspace: Workspace) -> PointService:
    workspace.save_config(patch_config(workspace.config, {"points": {"verify_mode": "manual"}}))
    return PointService(workspace)


def verified(svc: PointService, title: str = "Graph transfer") -> str:
    p = svc.create_candidate(title=title, problem="p", hypothesis="h", scores=GOOD)
    svc.transition(p.id, Action.ENQUEUE)
    svc.transition(p.id, Action.START_VERIFY)
    svc.finish_verification(
        p.id,
        PointStatus.VERIFIED,
        evidence_type=EvidenceType.EXPERIMENT,
        scores={"E": {"value": 4, "evidence": ["run:mve-1"]}},
        verdicts=[{"target_id": "ccf-b", "level": "meets"}],
    )
    return p.id


# --- score review --------------------------------------------------------------------------------


def test_review_score_keeps_mean_or_sets_value(manual: PointService, workspace: Workspace) -> None:
    p = manual.create_candidate(
        title="Disputed", problem="p", hypothesis="h", scores={**GOOD, "C": panel(0, spread=(4, 2, 1))}
    )
    assert p.scores[Dimension.C].needs_human_review
    reviewed = manual.review_score(p.id, "C", note="the metric is in the appendix", actor=Actor.user("web"))
    score = reviewed.scores[Dimension.C]
    assert score.value == pytest.approx(7 / 3) and not score.needs_human_review
    assert score.human_review is not None and score.human_review.note == "the metric is in the appendix"
    assert score.human_review.previous_value == pytest.approx(7 / 3) and score.human_review.actor.kind == "user"
    assert [j.value for j in score.judges] == [4, 2, 1]  # the judges' record stays

    # a second review is refused: nothing is flagged any more
    with pytest.raises(ScoreReviewRefused) as info:
        manual.review_score(p.id, "C", note="again")
    assert info.value.details["reason"] == "not_flagged"

    q = manual.create_candidate(title="Other", problem="p", hypothesis="h", scores={**GOOD, "S": panel(0, (5, 1, 3))})
    q = manual.review_score(q.id, "S", value=4.5, note="strong application pull", expected_revision=q.revision)
    assert q.scores[Dimension.S].value == 4.5 and q.scores[Dimension.S].human_review.previous_value == 3

    # the review is an event: a fresh projection agrees
    workspace.close()
    again = PointService(open_workspace(workspace.root)).get(q.id)
    assert again.scores[Dimension.S].value == 4.5 and again.scores[Dimension.S].human_review is not None


def test_new_scores_replace_a_review(manual: PointService) -> None:
    """A review settles the judges' scores it was given for; scoring the dimension again (a re-score or a
    re-verification) brings a fresh panel, flagged again if the judges disagree again."""
    p = manual.create_candidate(title="Disputed", problem="p", hypothesis="h", scores={**GOOD, "C": panel(0, (5, 1, 3))})
    manual.review_score(p.id, "C", value=4, note="clear enough")
    again = manual.record_scores(p.id, {"C": panel(0, (5, 1, 2))})
    score = again.scores[Dimension.C]
    assert score.human_review is None and score.needs_human_review
    assert score.value == pytest.approx(8 / 3)


def test_review_score_refusals(manual: PointService) -> None:
    p = manual.create_candidate(title="Plain", problem="p", hypothesis="h", scores=GOOD)
    with pytest.raises(ScoreReviewRefused) as info:
        manual.review_score(p.id, "E", note="x")
    assert info.value.details["reason"] == "not_scored"
    with pytest.raises(ScoreReviewRefused) as info:
        manual.review_score(p.id, "N", note="x")
    assert info.value.details["reason"] == "not_flagged"
    legacy = manual.create_candidate(title="Old", problem="p", hypothesis="h", scores=GOOD)
    manual.record_scores(legacy.id, {"N": panel(0, (5, 1, 3))}, rubric_version="rubric-0")
    with pytest.raises(ScoreReviewRefused) as info:
        manual.review_score(legacy.id, "N", note="x")
    assert info.value.details["reason"] == "legacy_scores"
    disputed = manual.create_candidate(title="D", problem="p", hypothesis="h", scores={**GOOD, "C": panel(0, (5, 1, 3))})
    with pytest.raises(Exception, match="note"):
        manual.review_score(disputed.id, "C", note="  ")
    with pytest.raises(Exception, match="0"):
        manual.review_score(disputed.id, "C", value=7, note="too high")


# --- staleness after config changes ----------------------------------------------------------------


def test_stale_reasons_for_config(workspace: Workspace) -> None:
    old = workspace.config
    assert stale_reasons_for_config(old, old) == []
    targets = patch_config(old, {"venues": {"targets": [{"id": "ccf-a", "priority": "primary"}]}})
    assert stale_reasons_for_config(old, targets) == ["targets_changed"]
    # a priority change of the same targets is not a target change
    same = old.model_copy(update={"venues": old.venues.model_copy(update={"targets": [VenueTarget(id="ccf-a")]})})
    reprio = same.model_copy(
        update={"venues": same.venues.model_copy(update={"targets": [VenueTarget(id="ccf-a", priority="secondary")]})}
    )
    assert stale_reasons_for_config(same, reprio) == []
    assert stale_reasons_for_config(old, patch_config(old, {"mve": {"gpu_hours": 99}})) == ["config_changed"]
    assert stale_reasons_for_config(old, patch_config(old, {"budget": {"per_point_verify": 9}})) == ["config_changed"]
    assert stale_reasons_for_config(old, patch_config(old, {"explore": {"top_k": 9}})) == []


def test_mark_stale_for_config_flags_only_concluded_points(manual: PointService, workspace: Workspace) -> None:
    done = verified(manual)
    fresh = manual.create_candidate(title="Fresh", problem="p", hypothesis="h", scores=GOOD)
    old = workspace.config
    new = patch_config(old, {"venues": {"targets": [{"id": "ccf-a", "priority": "primary"}]}, "mve": {"gpu_hours": 3}})
    assert manual.mark_stale_for_config(old, new) == [done]
    point = manual.get(done)
    assert point.flags.stale and set(point.flags.stale_reasons) == {"targets_changed", "config_changed"}
    assert not manual.get(fresh.id).flags.stale
    before = len(list(workspace.events.iter_events(0)))
    assert manual.mark_stale_for_config(old, new) == []  # nothing new: no event
    assert len(list(workspace.events.iter_events(0))) == before


def test_set_targets_marks_verified_points_stale(manual: PointService, workspace: Workspace) -> None:
    from orange_core.venues.events import set_targets

    done = verified(manual)
    set_targets(workspace, ["tier/ccf-c-ai-ml-conf"])
    assert "targets_changed" in manual.get(done).flags.stale_reasons


# --- budget pause reason, literature checks ---------------------------------------------------------


def test_paused_reason_is_kept_until_resumed(manual: PointService) -> None:
    p = manual.create_candidate(title="Costly", problem="p", hypothesis="h", scores=GOOD)
    p = manual.set_flag(p.id, "paused", True, "budget", actor=Actor.system("budget"))
    assert p.flags.paused and p.flags.paused_reason == "budget"
    p = manual.resume(p.id)
    assert not p.flags.paused and p.flags.paused_reason is None


def test_paused_reason_survives_a_replay(manual: PointService, workspace: Workspace) -> None:
    p = manual.create_candidate(title="Costly", problem="p", hypothesis="h", scores=GOOD)
    manual.set_flag(p.id, "paused", True, "budget", actor=Actor.system("budget"))
    other = manual.create_candidate(title="Later", problem="p", hypothesis="h", scores=GOOD)
    manual.pause(other.id, "after the deadline")
    workspace.close()
    fresh = PointService(open_workspace(workspace.root))
    assert fresh.get(p.id).flags.paused_reason == "budget"
    assert fresh.get(other.id).flags.paused_reason == "after the deadline"


def test_record_literature_check(manual: PointService) -> None:
    pid = verified(manual)
    p = manual.record_literature_check(pid, new_keys=["arxiv:2611.00001"], collided=False)
    assert p.literature_checked_at is not None and not p.flags.stale
    p = manual.record_literature_check(pid, new_keys=["arxiv:2611.00002"], collided=True, work="A colliding paper")
    assert p.flags.stale and "new_literature" in p.flags.stale_reasons
    # idempotent per key
    again = manual.record_literature_check(pid, collided=True, idem="watch:1")
    assert manual.record_literature_check(pid, collided=True, idem="watch:1").revision == again.revision


# --- views ----------------------------------------------------------------------------------------


def test_venue_fit_md_lists_configured_targets_with_composites(manual: PointService, workspace: Workspace) -> None:
    pid = verified(manual)
    point = manual.get(pid)
    files = render_views(point, composites={"ccf-b": 71.4, "ccf-a": None})
    venue = files["venue-fit.md"]
    assert "| ccf-b | 71 |" in venue and "| ccf-a | — | not assessed |" in venue
    plain = render_views(point)["venue-fit.md"]
    assert "Score (0–100)" not in plain and "| ccf-b |" in plain

    set_composites_resolver(workspace, lambda p: {"ccf-b": 50.0})
    try:
        written = write_views(workspace, pid, force=True)
        text = (written.directory / "venue-fit.md").read_text(encoding="utf-8")
        assert "| ccf-b | 50 |" in text
    finally:
        set_composites_resolver(workspace, None)


def test_views_mark_reviewed_scores(manual: PointService) -> None:
    p = manual.create_candidate(title="Disputed", problem="p", hypothesis="h", scores={**GOOD, "C": panel(0, (4, 2, 1))})
    p = manual.review_score(p.id, "C", value=3, note="baseline is clear in §4", actor=Actor.user("web"))
    files = render_views(p)
    assert "reviewed by you" in files["point.md"] or "reviewed by you" in files["critique.md"]
    assert "baseline is clear in §4" in files["critique.md"]
