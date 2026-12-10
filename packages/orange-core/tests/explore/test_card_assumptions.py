"""Sourced assumptions produced by ``explorer.complete_card`` (plan §5.6): recorded when the rule and
a fail-closed basis check allow it (the work continues), otherwise asked as questions."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore.contracts import VerifyParams
from orange_core.explore.demo import build_demo_runtime, demo_handler
from orange_core.explore.pipelines import config_key_exists, verify_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.workspace import Workspace

PAPER = "doi:10.1000/demo-paper"


def _card(*assumptions: dict[str, Any]) -> dict[str, Any]:
    return {
        "hypothesis": "[DEMO] Graph surrogates cut crack-growth prediction error by 10%; less refutes it.",
        "method": "[DEMO] Train a graph surrogate and compare with a Paris-law baseline.",
        "problem": "[DEMO] crack growth",
        "datasets": ["public benchmark subset"],
        "validation_idea": "[DEMO] 3 seeds",
        "search_queries": ["graph surrogate crack growth", "fatigue crack neural operator"],
        "assumptions": list(assumptions),
    }


def _assumption(**over: Any) -> dict[str, Any]:
    base = {
        "text": "Report the error as mean ± std over 3 seeds.",
        "category": "default_param",
        "basis_kind": "paper",
        "basis_ref": PAPER,
        "question": "How many seeds should the validation report?",
        "options": ["3 seeds", "5 seeds"],
    }
    return {**base, **over}


def _services(workspace: Workspace, card: dict[str, Any], *, ask_policy: str = "balanced") -> Any:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    cfg.points.ask_policy = ask_policy  # type: ignore[assignment]
    workspace.save_config(cfg)
    runtime = build_demo_runtime()

    def explorer(call: Any) -> Any:
        if call.prompt_ref.split("@", 1)[0] == "explorer.complete_card":
            return card
        return demo_handler(call)

    runtime.set_handler("explorer", explorer)
    s = make_demo_services(workspace, runtime=runtime)
    s.direction.set_text("Fatigue crack growth surrogates", expected_revision=0, actor=Actor.user())
    return s


async def _verify(s: Any) -> tuple[str, str, Any]:
    point = s.points.add_user_point("Graph surrogates for crack growth", papers=[PAPER])
    job = s.jobs.create("verify", {"ids": [point.id]}, actor=Actor.user())
    result = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[point.id])
    )
    return point.id, job.id, result


async def test_allowed_assumption_is_recorded_and_work_continues(workspace: Workspace) -> None:
    s = _services(workspace, _card(_assumption()))
    pid, jid, result = await _verify(s)
    assert result.outcomes[pid] in {"verified", "inconclusive", "rejected", "below_bar"}
    recorded = s.questions.list_assumptions(point_id=pid)
    assert len(recorded) == 1
    a = recorded[0]
    assert a.basis.kind.value == "paper" and a.basis.ref == PAPER and a.recorded_by == "explorer"
    assert a.job_id == jid and a.category.value == "default_param"
    assert s.questions.open_blocking_for_point(pid) == []
    assert s.points.get(pid).hypothesis.startswith("[DEMO]")  # the card was filled


@pytest.mark.parametrize(
    ("assumption", "reason"),
    [
        (_assumption(basis_ref="doi:10.9999/not-given"), "unknown paper"),
        (_assumption(basis_kind="prior_answer", basis_ref="Q0042"), "unanswered question"),
        (_assumption(basis_kind="config", basis_ref="mve.no_such_key"), "unknown config key"),
        (_assumption(basis_kind="user_note", basis_ref="ORANGE.md"), "no briefing written"),
    ],
)
async def test_invalid_basis_becomes_a_question(workspace: Workspace, assumption: dict[str, Any], reason: str) -> None:
    s = _services(workspace, _card(assumption))
    pid, _, result = await _verify(s)
    assert s.questions.list_assumptions(point_id=pid) == [], reason
    asked = [q for q in s.questions.list(point_id=pid) if q.text == assumption["question"]]
    assert len(asked) == 1, reason
    assert not asked[0].blocking  # default_param is non-blocking: the work continues
    assert result.outcomes[pid] in {"verified", "inconclusive", "rejected", "below_bar"}


async def test_blocking_category_waits_like_needs_input(workspace: Workspace) -> None:
    s = _services(workspace, _card(_assumption(category="dataset", question="Which dataset should be used?")))
    pid, _, result = await _verify(s)
    assert result.outcomes[pid] == "needs_input"
    blocking = s.questions.open_blocking_for_point(pid)
    assert [q.text for q in blocking] == ["Which dataset should be used?"]
    point = s.points.get(pid)
    assert point.flags.needs_input and not point.hypothesis.strip()  # the card was not filled
    assert s.questions.list_assumptions(point_id=pid) == []


async def test_strict_policy_asks(workspace: Workspace) -> None:
    s = _services(workspace, _card(_assumption()), ask_policy="strict")
    pid, _, _ = await _verify(s)
    assert s.questions.list_assumptions(point_id=pid) == []
    assert any(q.text == _assumption()["question"] for q in s.questions.list(point_id=pid))


async def test_valid_config_and_briefing_bases(workspace: Workspace) -> None:
    workspace.paths.orange_md.write_text("# Notes\nAlways report 3 seeds.\n", encoding="utf-8")
    s = _services(
        workspace,
        _card(
            _assumption(basis_kind="config", basis_ref="mve.wall_clock_hours", text="Budget the MVE at 2 h."),
            _assumption(basis_kind="user_note", basis_ref="ORANGE.md#notes", text="Use 3 seeds as noted."),
        ),
    )
    pid, _, _ = await _verify(s)
    kinds = sorted(a.basis.kind.value for a in s.questions.list_assumptions(point_id=pid))
    assert kinds == ["config", "user_note"]


async def test_replay_records_no_duplicate(workspace: Workspace) -> None:
    from orange_core.explore.pipelines import _record_card_assumptions

    s = _services(workspace, _card())
    point = s.points.add_user_point("Idempotent assumption", papers=[PAPER])
    args = (s, point.id, [_assumption()], [PAPER], None, "J0001:a1:v:assume")
    first = _record_card_assumptions(*args)
    second = _record_card_assumptions(*args)
    assert first == second and len(first["assumptions"]) == 1
    assert len(s.questions.list_assumptions(point_id=point.id)) == 1


def test_config_key_exists() -> None:
    assert config_key_exists("mve.wall_clock_hours")
    assert config_key_exists("points.ask_policy")
    assert not config_key_exists("mve")  # a section, not a setting
    assert not config_key_exists("mve.nope")
    assert not config_key_exists("")


# --- the card draft of a point the user added (the ``draft`` job, plan §5.2.1) -------------------------


async def _draft(s: Any) -> tuple[str, Any]:
    from orange_core.explore.contracts import DraftParams
    from orange_core.explore.drafting import draft_pipeline

    point = s.points.add_user_point("Graph surrogates for crack growth", papers=[PAPER], draft=True)
    job = s.jobs.create("draft", {"point_ids": [point.id]}, actor=Actor.user())
    result = await draft_pipeline(
        AutoAnswerJobContext(s, job.id), s, DraftParams(job_id=job.id, point_ids=[point.id])
    )
    return point.id, result


async def test_draft_records_assumptions_and_fills_the_card(workspace: Workspace) -> None:
    s = _services(workspace, _card(_assumption()))
    pid, result = await _draft(s)
    assert result.outcomes == {pid: "drafted"}
    recorded = s.questions.list_assumptions(point_id=pid)
    assert [(a.basis.kind.value, a.basis.ref) for a in recorded] == [("paper", PAPER)]
    point = s.points.get(pid)
    assert point.status.value == "draft" and point.draft is not None and point.draft.completed
    assert point.hypothesis.startswith("[DEMO]")


async def test_draft_refused_assumption_is_asked_as_a_draft_question(workspace: Workspace) -> None:
    from orange_core.explore.drafting import DRAFT_QUESTION_STAGE

    s = _services(workspace, _card(_assumption(category="dataset", question="Which dataset should be used?")))
    pid, result = await _draft(s)
    assert result.outcomes == {pid: "needs_input"}
    blocking = s.questions.open_blocking_for_point(pid)
    assert [(q.text, q.stage) for q in blocking] == [("Which dataset should be used?", DRAFT_QUESTION_STAGE)]
    point = s.points.get(pid)
    assert point.draft is not None and not point.draft.completed and not point.hypothesis.strip()
    assert s.questions.list_assumptions(point_id=pid) == []


async def test_redraft_after_the_answer_does_not_record_the_assumption_again(workspace: Workspace) -> None:
    """An accepted assumption next to a refused blocking one: the draft waits; the draft job the answer
    starts proposes the accepted one again, which is not recorded twice."""
    from orange_core.explore.contracts import DraftParams
    from orange_core.explore.drafting import draft_pipeline
    from orange_core.questions import QuestionStatus

    card = _card(_assumption(), _assumption(text="Use CIFAR-10.", category="dataset", question="Which dataset?"))
    s = _services(workspace, card)
    pid, first = await _draft(s)
    assert first.outcomes == {pid: "needs_input"}
    assert len(s.questions.list_assumptions(point_id=pid)) == 1
    [question] = s.questions.list(QuestionStatus.OPEN, point_id=pid)
    s.questions.answer(question.id, "A public benchmark", actor=Actor.user())

    job = s.jobs.create("draft", {"point_ids": [pid]}, actor=Actor.user())
    await draft_pipeline(AutoAnswerJobContext(s, job.id), s, DraftParams(job_id=job.id, point_ids=[pid]))
    texts = [a.text for a in s.questions.list_assumptions(point_id=pid)]
    assert texts == ["Report the error as mean ± std over 3 seeds."]


def test_paper_bases_include_the_resolved_works() -> None:
    from orange_core.explore.pipelines import paper_bases

    snap = {
        "user_inputs": {
            "papers": ["Language Models are Few-Shot Learners", "10.1/x"],
            "references": [
                {"input": "Language Models are Few-Shot Learners", "work": {"key": "arxiv:2005.14165"}},
                {"input": "10.1/x", "work": None},
            ],
        },
        "closest": [{"key": "doi:10.2/y"}],
    }
    assert paper_bases(snap) == [
        "Language Models are Few-Shot Learners",
        "10.1/x",
        "arxiv:2005.14165",
        "doi:10.2/y",
    ]
    assert paper_bases({}) == []
