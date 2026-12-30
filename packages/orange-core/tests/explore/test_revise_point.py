"""Card revision after failed reasoning verification (package revise-point).

Covers automatic single-pass revision at standard/deep depth, eligibility & hard-gate checks,
blinded prompts, fresh judge scoring, audit trail, crash/recording replay (with and without
the ``revise_after_review`` settings key), budget stop between revision and second pass,
and on-demand ``--revise`` (``VerifyParams(revise=True)``) + refusals.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.errors import BudgetExceeded, OrangeError, PriceUnknown
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.explore import pipelines
from orange_core.explore.contracts import VerifyParams
from orange_core.explore.demo import demo_handler
from orange_core.explore.pipelines import NON_PERSPECTIVE_EXPLORERS, verify_pipeline
from orange_core.explore.schemas import RevisedCard
from orange_core.explore.services import ExploreServices
from orange_core.explore.testing import (
    AutoAnswerJobContext,
    DoubleExecJobContext,
    RecordingJobContext,
    ReplayJobContext,
    make_demo_services,
)
from orange_core.jobs import Control, JobState
from orange_core.literature import Work, WorkIds
from orange_core.literature.testing import FakeLiteratureService
from orange_core.models.errors import RoleUnset
from orange_core.points import Action, PointReviseRefused, PointStatus, revision_pending
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.runtime_api import AgentCall, AgentTimeout, CallAttribution
from orange_core.shared_types import Dimension, RigorItem
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace, init_workspace

from .review_answers import ReviewScript, check_answer, review_answer

PANEL = (
    ("demo:gpt-demo-1", "gpt"),
    ("demo:claude-demo-1", "claude"),
    ("demo:qwen-demo-1", "qwen"),
)

OBJECTION_1 = "Lanczos requires a symmetric operator, while most benchmark operators are non-symmetric."
OBJECTION_2 = "Constant label delay feeds both variants the identical sequence, so the test has zero power."


def _score_entry(val: float = 3.0) -> dict[str, Any]:
    return {
        "value": val,
        "evidence": ["card: hypothesis"],
        "judges": [
            {"model": m, "family": f, "value": val, "rationale": f"initial {val}"}
            for m, f in PANEL
        ],
    }


def _agent_point(
    s: Any,
    *,
    title: str = "Lanczos spectral surrogate for operator learning",
    problem: str = "Spectral approximations fail on general differential operators.",
    hypothesis: str = "Lanczos tridiagonalization reduces spectral approximation error across all PDE operators.",
    method: str = "Apply symmetric Lanczos iteration with constant label delay to all benchmark operators.",
    claimed_delta: str = "Lower error on general PDE operators.",
    datasets: list[str] | None = None,
    validation_idea: str = "Compare Lanczos vs FNO with constant delay.",
    search_queries: list[str] | None = None,
    scores: dict[str, Any] | None = None,
    ethics_block: str | None = None,
    enqueue: bool = True,
) -> str:
    p = s.points.create_candidate(
        title=title,
        problem=problem,
        hypothesis=hypothesis,
        method=method,
        claimed_delta=claimed_delta,
        resources={"datasets": datasets if datasets is not None else ["PDEBench-2D"]},
        validation={"mve_plan": validation_idea},
        scores=scores if scores is not None else {d: _score_entry(3.0) for d in "NSFVC"},
        provenance={
            "models": ["demo:deepseek-demo-1"],
            "search_queries": search_queries if search_queries is not None else ["lanczos spectral operator"],
        },
        ethics_block=ethics_block,
    )
    if enqueue:
        s.points.transition(p.id, Action.ENQUEUE)
    return p.id


def _meets_assessor() -> Any:
    async def fake(s: Any, payload: dict[str, Any]) -> dict[str, Any]:
        version = s.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": "meets", "profile_version": version}}

    return fake


def _stored_verdict(s: Any, pid: str, status: str = "inconclusive") -> None:
    s.points.transition(pid, Action.START_VERIFY)
    s.points.finish_verification(
        pid, status, evidence_type="reasoning", reason="prior_reason,another_reason",
        reasoning_reviews=[
            {"model": "demo:gpt-demo-1", "family": "gpt", "passed": False, "rationale": OBJECTION_1},
            {"model": "demo:claude-demo-1", "family": "claude", "passed": False, "rationale": OBJECTION_2},
        ],
    )
    if status == "below_bar":
        s.points.restore(pid)


def _setup(ws: Workspace, *, runtime: Any = None, revise_after_review: bool = True, depth: str = "standard") -> Any:
    cfg = ws.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    cfg.points.verify_depth = depth  # type: ignore[assignment]
    cfg.points.revise_after_review = revise_after_review
    ws.save_config(cfg)
    s = make_demo_services(ws, runtime=runtime)
    s.direction.set_text("Operator learning for PDEs", expected_revision=0, actor=Actor.user())
    return s


def _scripted_revision(
    *,
    title: str = "Arnoldi spectral surrogate for non-symmetric PDE operators",
    problem: str = "Non-symmetric differential operators break symmetric spectral approximations.",
    hypothesis: str = "Restarted Arnoldi projection with randomized label delay lowers spectral error on non-symmetric advection-diffusion operators.",
    method: str = "Replace Lanczos with restarted Arnoldi iteration and evaluate under randomized delay schedules.",
    claimed_delta: str = "Extends Krylov spectral surrogates to non-symmetric advection-diffusion operators.",
    datasets: list[str] | None = None,
    validation_idea: str = "3-seed run on Advection-Diffusion with randomized delay; success: >=10% RMSE reduction; stop if <2%.",
    search_queries: list[str] | None = None,
    changes: list[dict[str, str]] | None = None,
    give_up: bool = False,
    give_up_reason: str = "",
) -> dict[str, Any]:
    return {
        "title": title,
        "problem": problem,
        "hypothesis": hypothesis,
        "method": method,
        "claimed_delta": claimed_delta,
        "datasets": datasets if datasets is not None else ["PDEBench-AdvDiff"],
        "validation_idea": validation_idea,
        "search_queries": search_queries if search_queries is not None else ["arnoldi spectral pde", "non-symmetric krylov operator"],
        "changes": (
            changes
            if changes is not None
            else [
                {
                    "objection": "Lanczos needs a symmetric operator.",
                    "response": "Switched to restarted Arnoldi iteration and narrowed scope to non-symmetric advection-diffusion.",
                },
                {
                    "objection": "Constant label delay makes variants indistinguishable.",
                    "response": "Replaced constant delay with randomized delay schedules in the validation design.",
                },
            ]
        ),
        "give_up": give_up,
        "give_up_reason": give_up_reason,
    }


def _make_runtime(
    *,
    reason_sequence: list[bool],
    reviewers: int = 2,
    revision_response: dict[str, Any] | Exception | None = None,
    pass2_judge_value: int = 4,
    screen_n: int = 3,
    closest: list[str] | None = None,
    refuted_by: str | None = None,
    pass1_f_override: int | None = None,
    captured: list[AgentCall[Any]] | None = None,
    on_call: Any = None,
    usd_per_1k_tokens: float = 0.002,
) -> FakeRuntime:
    """Scripted runtime whose ``judge.reasoning_review`` follows ``reason_sequence`` (:class:`ReviewScript`)."""
    script = ReviewScript(reason_sequence, reviewers=reviewers)
    judge_calls = 0

    def handler(call: AgentCall[Any]) -> Any:
        nonlocal judge_calls
        if captured is not None:
            captured.append(call)
        if on_call is not None:
            on_call(call)
        prompt = call.prompt_ref.split("@", 1)[0]
        if prompt == "explorer.revise_card":
            if isinstance(revision_response, Exception):
                raise revision_response
            if revision_response is not None:
                return revision_response
            return _scripted_revision()
        produced = demo_handler(call)
        if prompt == "novelty_critic.screen":
            if closest is not None:
                produced = {**produced, "closest": [{"key": k} for k in closest]}
            if refuted_by == "__FIRST_WORK__":
                m = re.search(r"\[((?:doi|arxiv|openalex|dblp|pmid|openreview):[^\]\s]+)\]", call.instructions)
                assert m is not None, "no work key in novelty screen prompt"
                produced = {**produced, "n_score": 0, "refuted_by": m.group(1)}
            elif refuted_by:
                produced = {**produced, "n_score": 0, "refuted_by": refuted_by}
            else:
                produced = {**produced, "n_score": screen_n, "refuted_by": None}
        elif prompt.startswith("judge.score_v"):
            judge_calls += 1
            val = pass2_judge_value
            out = {**produced, **{d: {**produced[d], "value": val} for d in ("N", "S", "F", "V", "C")}}
            if pass1_f_override is not None and judge_calls <= 3:
                out["F"] = {**out["F"], "value": pass1_f_override}
            produced = out
        elif prompt == "judge.defect_check":
            return check_answer("cannot_tell" if script.split() else "holds")
        elif prompt == "judge.reasoning_review":
            reason_idx, passes = script.next(call.model.ref)
            arg = (
                OBJECTION_1
                if (reason_idx == 0 and not passes)
                else OBJECTION_2
                if (reason_idx == 1 and not passes)
                else ("Reasoning checks out cleanly on the current formulation." if passes else "Still fails reasoning verification.")
            )
            produced = {
                **review_answer(produced, passes, arg),
                "upgrade_experiment": "Run 3-seed MVE on Advection-Diffusion benchmark.",
            }
        return produced

    return FakeRuntime(default=handler, usd_per_1k_tokens=usd_per_1k_tokens)


# --------------------------------------------------------------------------------------------
# Core flows: reject -> revise -> pass / reject / split
# --------------------------------------------------------------------------------------------


async def test_reject_revise_pass_records_audit_fresh_scores_and_blinded_prompts(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(
        reason_sequence=[False, False, True, True],
        pass2_judge_value=4,
        screen_n=4,
        captured=captured,
    )
    s = _setup(workspace, runtime=runtime, depth="standard")
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    rec = RecordingJobContext(s, job.id)
    res = await verify_pipeline(rec, s, VerifyParams(job_id=job.id, point_ids=[pid], depth="standard"))

    assert res.outcome == "done"
    assert res.outcomes[pid] == "verified"

    # Unique deterministic step names
    assert len(rec.steps) == len(set(rec.steps))
    assert f"v0:{pid}:revise" in rec.steps
    assert f"v0:{pid}:revise:apply" in rec.steps
    assert f"v0:{pid}:rev1:lit" in rec.steps
    assert f"v0:{pid}:rev1:screen" in rec.steps
    assert f"v0:{pid}:rev1:judge:0" in rec.steps
    assert f"v0:{pid}:rev1:reason:0" in rec.steps

    # Verify revise_card prompt is blinded (no reviewer numbers or family/model names)
    revise_calls = [c for c in captured if c.prompt_ref.startswith("explorer.revise_card")]
    assert len(revise_calls) == 1
    rc = revise_calls[0]
    assert rc.attribution.stage == "verify"
    assert rc.attribution.point_id == pid
    assert "Fatal, confirmed by a second opinion" in rc.instructions
    assert rc.instructions.count("Second opinion (holds)") == 2
    assert "Reviewer 1" not in rc.instructions and "Reviewer 2" not in rc.instructions
    assert OBJECTION_1 in rc.instructions and OBJECTION_2 in rc.instructions
    # real cards said "the reviewer pointed out", which told the second reviewers of the revision
    assert "do not mention reviewers, objections, an earlier card" in " ".join(rc.instructions.split())
    for leaked in ("gpt", "claude", "demo:gpt-demo-1", "demo:claude-demo-1"):
        assert leaked not in rc.instructions.lower()

    # Second reviewers' prompts contain NEITHER the first reviews NOR the word "revision"/"revised"
    reason_calls = [c for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]
    assert len(reason_calls) == 4
    pass2_reason = reason_calls[2:]
    for c in pass2_reason:
        assert OBJECTION_1 not in c.instructions
        assert OBJECTION_2 not in c.instructions
        assert not re.search(r"\brevis(ion|ed|ing)\b", c.instructions, re.IGNORECASE)

    # Fresh judge scores replaced the initial 3.0 scores with 4.0
    point = s.points.get(pid)
    assert point.status is PointStatus.VERIFIED
    for dim in (Dimension.N, Dimension.S, Dimension.F, Dimension.V, Dimension.C):
        assert point.scores[dim].value == pytest.approx(4.0)
        assert all(j.rationale != "initial 3.0" for j in point.scores[dim].judges)

    # Card updated & audit trail stored
    assert "Arnoldi" in point.title
    assert "Restarted Arnoldi" in point.hypothesis
    assert "arnoldi spectral pde" in point.provenance.search_queries
    assert len(point.revisions) == 1
    rev = point.revisions[0]
    assert rev.model == "demo:deepseek-demo-1"
    assert rev.seq is not None
    assert "Lanczos" in rev.previous["hypothesis"]
    assert "Lanczos" in rev.previous["method"]
    assert len(rev.reviews) == 2
    assert all(not r.passed for r in rev.reviews)
    assert len(rev.changes) == 2
    assert not revision_pending(point)


async def test_reject_revise_reject_is_final_no_third_pass(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[False, False, False, False], captured=captured)
    s = _setup(workspace, runtime=runtime, depth="standard")
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "rejected"
    assert len([c for c in captured if c.prompt_ref.startswith("explorer.revise_card")]) == 1
    assert len([c for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]) == 4
    point = s.points.get(pid)
    assert point.status is PointStatus.REJECTED
    assert len(point.revisions) == 1
    assert all(not r.passed for r in point.reasoning_reviews)
    # the two reviewers run at the same time: either may be asked first
    assert {r.rationale for r in point.revisions[0].reviews} == {OBJECTION_1, OBJECTION_2}


async def test_split_review_triggers_revision_and_can_pass(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[AgentCall[Any]] = []
    # pass 1: split (1 pass, 1 fail); pass 2: both pass
    runtime = _make_runtime(reason_sequence=[True, False, True, True], captured=captured)
    s = _setup(workspace, runtime=runtime, depth="standard")
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "verified"
    assert len([c for c in captured if c.prompt_ref.startswith("explorer.revise_card")]) == 1
    rev_call = next(c for c in captured if c.prompt_ref.startswith("explorer.revise_card"))
    assert "Possibly fatal, not settled" in rev_call.instructions
    assert OBJECTION_2 in rev_call.instructions and "Second opinion (cannot_tell)" in rev_call.instructions
    assert len(s.points.get(pid).revisions) == 1


OLD_WORK = {"key": "doi:10.1000/membrane", "title": "Filtration membranes", "verified": True}


@pytest.mark.parametrize("edited_by_user", [False, True])
async def test_a_verification_replaces_the_closest_works_of_an_earlier_search(
    workspace: Workspace, edited_by_user: bool
) -> None:
    runtime = _make_runtime(reason_sequence=[False, False, False, False])
    s = _setup(workspace, runtime=runtime, depth="standard")
    pid = _agent_point(s)
    actor = Actor.user() if edited_by_user else Actor.agent("explorer")
    s.points.update_fields(pid, {"closest_work": [OLD_WORK]}, actor=actor, idem="t:closest")

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    keys = [w.key for w in s.points.get(pid).closest_work]
    if edited_by_user:
        assert keys == [OLD_WORK["key"]]
    else:
        assert keys and OLD_WORK["key"] not in keys


@pytest.mark.parametrize("closest", [[], ["doi:10.1000/invented"]])
@pytest.mark.parametrize("found", [True, False])
async def test_empty_screen_clears_agent_works_only_after_a_hit(
    workspace: Workspace, closest: list[str], found: bool
) -> None:
    s = _setup(workspace, runtime=_make_runtime(reason_sequence=[False, False], closest=closest), depth="quick")
    if not found:
        s.literature = FakeLiteratureService()
    pid = _agent_point(s)
    s.points.update_fields(pid, {"closest_work": [OLD_WORK]}, actor=Actor.agent("explorer"))
    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    rec = RecordingJobContext(s, job.id)
    result = await verify_pipeline(rec, s, VerifyParams(job_id=job.id, point_ids=[pid]))
    assert result.outcomes[pid] == "rejected"
    assert bool(next(v for _, n, v in rec.records if n.endswith(":lit"))["works"]) is found
    assert [w.key for w in s.points.get(pid).closest_work] == ([] if found else [OLD_WORK["key"]])


@pytest.mark.parametrize("resolve_reference", [False, True])
async def test_user_cleared_closest_works_stay_empty(workspace: Workspace, resolve_reference: bool) -> None:
    s = _setup(workspace, runtime=_make_runtime(reason_sequence=[False, False]), depth="quick")
    if resolve_reference:
        pid = s.points.add_user_point(
            "Self-consistency voting", hypothesis="Voting helps", method="Compare votes", papers=["arXiv:1706.03762"]
        ).id
    else:
        pid = _agent_point(s)
    p = s.points.update_fields(pid, {"closest_work": [OLD_WORK]}, actor=Actor.agent("explorer"))
    s.points.edit(pid, {"closest_work": []}, expected_revision=p.revision)
    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    rec = RecordingJobContext(s, job.id)
    await verify_pipeline(rec, s, VerifyParams(job_id=job.id, point_ids=[pid]))
    assert next(v for _, n, v in rec.records if n.endswith(":screen"))["output"]["closest"]
    if resolve_reference:
        assert s.points.get(pid).user_inputs.references[0].status == "resolved"
    assert s.points.get(pid).closest_work == []


async def test_reviewers_get_the_works_the_card_cites(workspace: Workspace) -> None:
    """First real run: the revised card rested on a theorem of a real paper the second search did not return;
    both reviewers failed the point because the paper was "unverified"."""
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[True, True], captured=captured)
    s = _setup(workspace, runtime=runtime, depth="standard")
    s.literature.add(
        Work(ids=WorkIds(doi="10.1000/anchor"), title="Zymurgy of barley", year=2017, sources_seen=["crossref"])
    )
    pid = _agent_point(
        s, method="Take the condition of doi:10.1000/anchor; the bound of doi:10.1000/invented is not used."
    )
    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    prompts = [c.instructions for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]
    assert prompts
    for text in prompts:
        listed = text.rsplit("<works>", 1)[1]
        assert "[doi:10.1000/anchor]" in listed and "Zymurgy of barley" in listed
        assert "10.1000/invented" not in listed


def test_citations_include_title_datasets_and_risks(workspace: Workspace) -> None:
    s = _setup(workspace)
    pid = _agent_point(s, title="Build on doi:10.1000/title", datasets=["doi:10.1000/data"])
    s.points.update_fields(
        pid, {"risks": ["See doi:10.1000/risk and doi:10.1000/title"]}, actor=Actor.agent("explorer")
    )
    snap = pipelines._load_point(s, pid)
    assert snap and snap["cited"] == ["doi:10.1000/title", "doi:10.1000/data", "doi:10.1000/risk"]


@pytest.mark.parametrize(("unknown", "added"), [(6, 5), (14, 1), (20, 0)])
async def test_cited_works_count_hits_and_bound_lookups(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, unknown: int, added: int
) -> None:
    s = _setup(workspace)
    seen = []
    keys = [f"doi:10.1000/w{i}" for i in range(unknown + 7)]

    async def lookup(key: str) -> Work | None:
        seen.append(key)
        if key in keys[:unknown]:
            return None
        return Work(ids=WorkIds(doi=key.removeprefix("doi:")), title="Known paper")

    monkeypatch.setattr(s.literature, "get", lookup)
    lit = await pipelines._card_literature(s, [], 1, cited=[keys[0], *keys])
    assert seen == keys[:min(15, unknown + pipelines.MAX_REFERENCE_WORKS)]
    assert [w["key"] for w in lit["works"]] == keys[unknown:unknown + added]


async def test_revision_keeps_cited_first_pass_openreview_work(workspace: Workspace) -> None:
    work = Work(ids=WorkIds(openreview="gbxhesw4UH"), title="Lanczos spectral operator",
                abstract="The original argument.", sources_seen=["openalex"])
    captured: list[AgentCall[Any]] = []

    def drop_first_hit(call: AgentCall[Any]) -> None:
        if call.prompt_ref.startswith("explorer.revise_card"):
            s.literature.works.clear()

    runtime = _make_runtime(
        reason_sequence=[False] * 4, captured=captured, on_call=drop_first_hit,
        revision_response=_scripted_revision(method=f"Use the bound from {work.key} with randomized delay."),
    )
    s = _setup(workspace, runtime=runtime)
    s.literature = FakeLiteratureService([work])
    pid = _agent_point(s)
    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    result = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))
    assert result.outcomes[pid] == "rejected"
    prompts = [c.instructions for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]
    assert len(prompts) == 4
    for prompt in prompts:
        listed = prompt.rsplit("<works>", 1)[1]
        assert f"[{work.key}] {work.title}" in listed and "The original argument." in listed


# --------------------------------------------------------------------------------------------
# Fallback cases: give_up, LLM error, unchanged/empty card
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("revise", "edit"), [
    (False, "reviewer"), (False, "explorer"), (False, "agent"), (True, "explorer"), (True, "undo"),
])
async def test_revision_skips_edits_since_the_snapshot(workspace: Workspace, revise: bool, edit: str) -> None:
    def edit_card(call: AgentCall[Any]) -> None:
        prompt = "judge.reasoning_review" if edit == "reviewer" else "explorer.revise_card"
        if not call.prompt_ref.startswith(prompt):
            return
        p = s.points.get(pid)
        if edit == "agent":
            s.points.update_fields(pid, {"method": "Concurrent edit"}, actor=Actor.agent("explorer"))
        else:
            changed = s.points.edit(pid, {"method": "Concurrent edit"}, expected_revision=p.revision)
            if edit == "undo":
                s.points.edit(pid, {"method": p.method}, expected_revision=changed.revision)

    s = _setup(workspace, runtime=_make_runtime(reason_sequence=[False, False], on_call=edit_card))
    pid = _agent_point(s)
    if revise:
        _stored_verdict(s, pid)
        s.points.edit(pid, {"method": "Earlier edit"}, expected_revision=s.points.get(pid).revision)
    job = s.jobs.create("verify", {"point_ids": [pid], "revise": revise}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[pid], revise=revise)
    rec = RecordingJobContext(s, job.id)
    result = await verify_pipeline(rec, s, params)
    assert result.outcomes[pid] == ("inconclusive" if revise else "rejected")
    point = s.points.get(pid)
    assert point.method == ("Earlier edit" if edit == "undo" else "Concurrent edit")
    assert not point.revisions and not any(":rev1:" in step for step in rec.steps)
    assert f"v0:{pid}:revise:apply" in rec.steps
    finding = next(e.data for e in workspace.events.effective_events() if e.data.get("kind") == "revision_failed")
    assert finding["data"]["reason"] == "card_changed"
    assert "edited" in finding["text"]
    assert "编辑" in pipelines.finding_text("revision_failed", finding["data"], "", "zh-CN")
    replay = ReplayJobContext(rec.records, job.id, workspace.id)
    assert await verify_pipeline(replay, s, params) == result and replay.exhausted


@pytest.mark.parametrize("error", [RoleUnset, OrangeError, BudgetExceeded, PriceUnknown])
async def test_revision_preparation_error_keeps_verdict_or_pauses(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, error: type[OrangeError]
) -> None:
    original = ExploreServices.make_call

    def prepare(self: Any, role: str, prompt_id: str, *args: Any, **kwargs: Any) -> Any:
        if prompt_id == "explorer.revise_card":
            raise error("cannot prepare revision")
        return original(self, role, prompt_id, *args, **kwargs)

    monkeypatch.setattr(ExploreServices, "make_call", prepare)
    s = _setup(workspace, runtime=_make_runtime(reason_sequence=[False, False]))
    pid = _agent_point(s)
    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[pid])
    rec = RecordingJobContext(s, job.id)
    result = await verify_pipeline(rec, s, params)
    failures = [e.data for e in workspace.events.effective_events() if e.data.get("kind") == "revision_failed"]
    if error in (BudgetExceeded, PriceUnknown):
        assert result.outcome == "paused" and result.reason == "budget"
        assert s.points.get(pid).status is PointStatus.QUEUED and not failures
    else:
        assert result.outcome == "done" and result.outcomes[pid] == "rejected"
        assert failures[0]["data"]["reason"] == "error"
        assert len(s.points.get(pid).reasoning_reviews) == 2
    replay = ReplayJobContext(rec.records, job.id, workspace.id)
    assert await verify_pipeline(replay, s, params) == result and replay.exhausted


async def test_give_up_keeps_first_verdict_and_card_unchanged(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(
        reason_sequence=[False, False],
        revision_response=_scripted_revision(give_up=True, give_up_reason="Core operator assumption cannot be repaired."),
        captured=captured,
    )
    s = _setup(workspace, runtime=runtime)
    pid = _agent_point(s)
    orig_hyp = s.points.get(pid).hypothesis

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "rejected"
    assert len([c for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]) == 2
    p = s.points.get(pid)
    assert p.hypothesis == orig_hyp
    assert p.revisions == []
    recorded = json.dumps([e.data for e in s.workspace.events.effective_events(0)], default=str)
    assert "revision_given_up" in recorded and "Core operator assumption cannot be repaired." in recorded


def test_over_long_notes_of_a_revision_are_cut_not_refused() -> None:
    from orange_core.explore.schemas import MAX_REVISION_CHANGE_CHARS, MAX_REVISION_CHANGES, RevisedCard

    card = RevisedCard.model_validate(
        {
            "problem": "p",
            "hypothesis": "h" * 900,
            "method": "m",
            "claimed_delta": "c",
            "validation_idea": "v",
            "changes": [{"objection": "o" * 5000, "response": "r" * 5000}] * 30,
            "datasets": ["d"] * 9,
            "search_queries": ["q"] * 9,
            "give_up_reason": "g" * 5000,
        }
    )
    assert len(card.changes) == MAX_REVISION_CHANGES
    assert len(card.changes[0].objection) == len(card.changes[0].response) == MAX_REVISION_CHANGE_CHARS
    assert (len(card.datasets), len(card.search_queries)) == (5, 4)
    assert len(card.give_up_reason) == MAX_REVISION_CHANGE_CHARS


def test_a_revision_with_lost_fields_is_asked_for_again() -> None:
    """Seen with a real model: a plain quotation mark ended ``problem`` early and every field up to
    ``validation_idea`` was lost; the call was paid for and nothing could be used."""
    from pydantic import ValidationError

    garbled = {
        "title": "干预式过滤搜索失效归因",
        "problem": "Curator 与 SIEVE 均将主因指向过滤诱导",
        "validation_idea": "单机 2 小时内完成。",
    }
    with pytest.raises(ValidationError, match="empty: hypothesis, method, claimed_delta") as refused:
        RevisedCard.model_validate(garbled)
    assert "quotation marks" in str(refused.value)
    assert RevisedCard.model_validate({"give_up": True, "give_up_reason": "already done"}).give_up


async def test_a_reviewer_gets_the_time_a_long_argument_takes(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    s = _setup(workspace, runtime=_make_runtime(reason_sequence=[False, False], captured=captured), depth="standard")
    pid = _agent_point(s)
    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    limits = {c.prompt_ref.split("@")[0]: c.timeout_s for c in captured}
    assert limits["judge.reasoning_review"] == limits["judge.defect_check"] == pipelines.MAX_CALL_S
    assert limits["explorer.revise_card"] < pipelines.MAX_CALL_S
    long = next(c for c in captured if c.prompt_ref.startswith("judge.reasoning_review"))
    assert pipelines._after_timeout(long).timeout_s == pipelines.MAX_CALL_S


async def test_llm_error_in_revision_keeps_first_verdict(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(
        reason_sequence=[False, False],
        revision_response=AgentTimeout("provider timed out"),
        captured=captured,
    )
    s = _setup(workspace, runtime=runtime)
    pid = _agent_point(s)
    orig_hyp = s.points.get(pid).hypothesis

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "rejected"
    assert len([c for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]) == 2
    p = s.points.get(pid)
    assert p.hypothesis == orig_hyp
    assert p.revisions == []


@pytest.mark.parametrize("case", ["unchanged", "empty_hypothesis"])
async def test_unchanged_or_empty_revised_card_keeps_first_verdict(workspace: Workspace, case: str) -> None:
    captured: list[AgentCall[Any]] = []
    s_init = _setup(workspace)
    pid = _agent_point(s_init)
    orig = s_init.points.get(pid)
    if case == "unchanged":
        rev_resp = _scripted_revision(
            title="New title only",
            problem=orig.problem,
            hypothesis=orig.hypothesis,
            method=orig.method,
        )
    else:
        rev_resp = _scripted_revision(hypothesis="   ")
    runtime = _make_runtime(reason_sequence=[False, False], revision_response=rev_resp, captured=captured)
    s = make_demo_services(workspace, runtime=runtime)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "rejected"
    assert len([c for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]) == 2
    p = s.points.get(pid)
    assert p.title == orig.title and p.hypothesis == orig.hypothesis
    assert p.revisions == []


# --------------------------------------------------------------------------------------------
# Ineligible cases: user point, hard gates, quick depth, setting off, recorded evidence
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(("patch", "revised"), [
    ({"hypothesis": "My own wording of the hypothesis."}, False),
    ({"motivation": "My reason to pursue this problem."}, False),
    ({"risks": ["a risk I noted"]}, True),  # no text a revision would replace
])
async def test_a_card_the_user_edited_is_not_revised_on_its_own(
    workspace: Workspace, patch: dict[str, Any], revised: bool
) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[False, False, True, True], captured=captured)
    s = _setup(workspace, runtime=runtime)
    pid = _agent_point(s)
    s.points.edit(pid, patch, expected_revision=s.points.get(pid).revision, actor=Actor.user("web"))
    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))
    assert any(c.prompt_ref.startswith("explorer.revise_card") for c in captured) is revised
    if not revised:
        assert s.points.get(pid).model_dump(include=set(patch)) == patch


async def test_user_added_point_is_never_revised(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[False, False], captured=captured)
    s = _setup(workspace, runtime=runtime, depth="standard")
    pid = s.points.add_user_point(
        "User idea on spectral operators",
        hypothesis="Lanczos reduces error on general operators.",
        method="Apply symmetric Lanczos iteration directly.",
        dataset="PDEBench",
    ).id

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "rejected"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured)
    assert s.points.get(pid).revisions == []


@pytest.mark.parametrize("gate", ["refuted", "low_n", "low_f", "ethics"])
async def test_hard_gate_failure_is_not_revised(workspace: Workspace, gate: str) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(
        reason_sequence=[False, False],
        screen_n=1 if gate == "low_n" else 3,
        refuted_by="__FIRST_WORK__" if gate == "refuted" else None,
        captured=captured,
    )
    s = _setup(workspace, runtime=runtime, depth="standard")
    scores = {d: _score_entry(1.0 if (gate == "low_f" and d == "F") else 3.0) for d in "NSFVC"}
    pid = _agent_point(
        s,
        scores=scores,
        ethics_block="Dual-use biosecurity risk" if gate == "ethics" else None,
    )

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "rejected"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured)
    assert s.points.get(pid).revisions == []


async def test_quick_depth_is_not_revised(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[False, False], captured=captured)
    s = _setup(workspace, runtime=runtime, depth="quick")
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="quick")
    )

    assert res.outcomes[pid] == "rejected"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured)


async def test_setting_off_disables_automatic_revision(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[False, False], captured=captured)
    s = _setup(workspace, runtime=runtime, revise_after_review=False, depth="standard")
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))

    assert res.outcomes[pid] == "rejected"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured)


def _import_run(s: Any, tmp_path: Path, name: str, value: float, seed: int, point_id: str) -> str:
    src = tmp_path / name
    src.mkdir(parents=True, exist_ok=True)
    (src / "run.json").write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
    (src / "metrics.jsonl").write_text(
        json.dumps({"name": "acc", "value": value, "seed": seed}) + "\n", encoding="utf-8"
    )
    (src / "stdout.log").write_text(f"run {name}\n", encoding="utf-8")
    return str(ExperimentService(s.workspace).import_run(src, point_id=point_id).run.id)


def _evidence_request(s: Any, tmp_path: Path, pid: str, tag: str, *, seeds: int = 2) -> EvidenceRequest:
    mids = [_import_run(s, tmp_path, f"{tag}-m{i}", 0.9 + 0.02 * i, i, pid) for i in range(1, seeds + 1)]
    bids = [_import_run(s, tmp_path, f"{tag}-b{i}", 0.5 + 0.02 * i, i, pid) for i in range(1, seeds + 1)]
    return EvidenceRequest(
        metric="acc",
        better="higher",
        method=mids,
        baseline=bids,
        rigor={item: True for item in RigorItem},
    )


async def test_valid_recorded_evidence_is_not_revised_but_voided_evidence_does_not_void_pass2(
    workspace: Workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[False, False, False, False, True, True], captured=captured)
    s = _setup(workspace, runtime=runtime, depth="standard")
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())

    # Point A: weak but valid experiment evidence (2 seeds -> E=2, falls back to reasoning, still has evidence)
    pid_a = _agent_point(s, title="Point with valid weak evidence")
    req_a = _evidence_request(s, tmp_path, pid_a, "valid-ev", seeds=2)
    s.points.record_evidence(pid_a, req_a)

    job_a = s.jobs.create("verify", {"ids": [pid_a]}, actor=Actor.user())
    res_a = await verify_pipeline(AutoAnswerJobContext(s, job_a.id), s, VerifyParams(job_id=job_a.id, point_ids=[pid_a]))
    assert res_a.outcomes[pid_a] == "rejected"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured)

    # Point B: experiment evidence was ALREADY voided before verification -> eligible for revision,
    # and refreshing evidence_stamp in _apply_revision prevents pass 2 from falsely voiding verdicts
    pid_b = _agent_point(s, title="Point with already-voided evidence")
    req_b = _evidence_request(s, tmp_path, pid_b, "void-ev", seeds=2)
    s.points.record_evidence(pid_b, req_b)
    ExperimentService(s.workspace).mark_run(req_b.method[0], "void", reason="corrupted run")
    assert s.points.get(pid_b).experiment_evidence is not None
    assert not s.points.get(pid_b).experiment_evidence.valid

    job_b = s.jobs.create("verify", {"ids": [pid_b]}, actor=Actor.user())
    res_b = await verify_pipeline(AutoAnswerJobContext(s, job_b.id), s, VerifyParams(job_id=job_b.id, point_ids=[pid_b]))
    assert res_b.outcomes[pid_b] == "verified"
    p_b = s.points.get(pid_b)
    assert p_b.status is PointStatus.VERIFIED
    assert len(p_b.revisions) == 1
    assert p_b.venue_fit  # verdicts were NOT falsely discarded as evidence_card_changed


# --------------------------------------------------------------------------------------------
# Replay: missing settings key, full crash replay, double execution (at-least-once)
# --------------------------------------------------------------------------------------------


async def test_replay_without_revise_after_review_key_replays_without_revision(workspace: Workspace) -> None:
    runtime = _make_runtime(reason_sequence=[False, False])
    s = _setup(workspace, runtime=runtime, revise_after_review=False, depth="standard")
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[pid], depth="standard")
    rec = RecordingJobContext(s, job.id)
    first = await verify_pipeline(rec, s, params)
    assert first.outcomes[pid] == "rejected"
    assert not any(":revise" in step for step in rec.steps)

    # Enable revise_after_review in the live config, strip the key from the recorded settings step
    cfg = workspace.config.model_copy(deep=True)
    cfg.points.revise_after_review = True
    workspace.save_config(cfg)

    stripped = []
    for kind, name, value in rec.records:
        if kind == "step" and name == "verify:settings" and isinstance(value, dict):
            value = {k: v for k, v in value.items() if k != "revise_after_review"}
        stripped.append((kind, name, value))

    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(stripped, job.id, workspace.id)
    second = await verify_pipeline(replay, dead, params)
    assert second.model_dump() == first.model_dump()
    assert replay.steps == rec.steps
    assert replay.exhausted


async def test_crash_replay_and_double_execution_of_revision(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())

    # 1. RecordingJobContext -> ReplayJobContext reproduces identical steps with zero side effects
    ws = init_workspace(tmp_path / "replay", name="replay", git=False, strict_reducers=True)
    try:
        runtime = _make_runtime(reason_sequence=[False, False, True, True], pass2_judge_value=4)
        s = _setup(ws, runtime=runtime, depth="standard")
        pid = _agent_point(s)
        job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
        params = VerifyParams(job_id=job.id, point_ids=[pid], depth="standard")
        rec = RecordingJobContext(s, job.id)
        first = await verify_pipeline(rec, s, params)
        assert first.outcomes[pid] == "verified"
        seq_before = ws.events.last_seq

        dead = make_demo_services(ws, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
        # An older recorded load and apply carried no edit boundary.
        for kind, _, value in rec.records:
            if kind == "step" and isinstance(value, dict):
                value.pop("snapshot_seq", None)
        replay = ReplayJobContext(rec.records, job.id, ws.id)
        second = await verify_pipeline(replay, dead, params)
        assert second.model_dump() == first.model_dump()
        assert replay.steps == rec.steps
        assert replay.exhausted
        assert ws.events.last_seq == seq_before
    finally:
        ws.close()

    # 2. DoubleExecJobContext (at-least-once crash replay of every step) writes every domain event once
    single = init_workspace(tmp_path / "single", name="single", git=False, strict_reducers=True)
    double = init_workspace(tmp_path / "double", name="double", git=False, strict_reducers=True)
    try:
        outcomes = []
        for w, ctx_cls in ((single, AutoAnswerJobContext), (double, DoubleExecJobContext)):
            # Use a fresh deterministic handler based on card text (independent of call count so double-exec returns identical outputs!)
            def deterministic_handler(call: AgentCall[Any]) -> Any:
                prompt = call.prompt_ref.split("@", 1)[0]
                if prompt == "explorer.revise_card":
                    return _scripted_revision()
                produced = demo_handler(call)
                if prompt == "novelty_critic.screen":
                    return {**produced, "n_score": 4, "refuted_by": None}
                if prompt.startswith("judge.score_v"):
                    return {**produced, **{d: {**produced[d], "value": 4} for d in ("N", "S", "F", "V", "C")}}
                if prompt == "judge.defect_check":
                    return check_answer()
                if prompt == "judge.reasoning_review":
                    passes = "Arnoldi" in call.instructions
                    return {
                        **review_answer(produced, passes, "Looks good." if passes else OBJECTION_1),
                        "upgrade_experiment": "3-seed AdvDiff MVE.",
                    }
                return produced

            s = _setup(w, runtime=FakeRuntime(default=deterministic_handler, usd_per_1k_tokens=0.002), depth="standard")
            pid = _agent_point(s)
            job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
            res = await verify_pipeline(ctx_cls(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))
            outcomes.append(res.outcomes)

        assert outcomes[0] == outcomes[1] == {"P0001": "verified"}
        assert len(single.state.points.get("P0001").revisions) == 1
        assert len(double.state.points.get("P0001").revisions) == 1

        def evs(w: Workspace) -> list[tuple[str, str | None, str | None]]:
            return [(e.type, "<ws>" if e.subject == w.id else e.subject, e.idem) for e in w.events.iter_events()]

        a, b = evs(single), evs(double)
        again = [e for e in b if e[0] == "budget.charged" and (e[2] or "").endswith("#attempt1")]
        assert len(again) == Counter(t for t, _, _ in a)["budget.charged"] > 0
        once = [e for e in b if e not in again]
        assert Counter(a) == Counter(once)
        idems = [i for _, _, i in b if i]
        assert len(idems) == len(set(idems))
    finally:
        single.close()
        double.close()


# --------------------------------------------------------------------------------------------
# Budget stop between revision and second pass
# --------------------------------------------------------------------------------------------


async def test_budget_stop_between_revision_and_pass2_continues_without_second_revision(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When budget expires after ``:revise:apply`` (before pass 2 completes), the point returns to
    the queue with the revised card stored; the next attempt verifies the revised card with a fresh
    judge panel and does NOT revise a second time (even when pass 2 fails)."""
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    captured_1: list[AgentCall[Any]] = []
    holder: dict[str, Any] = {"tripped": False}

    def trip_after_revise(call: AgentCall[Any]) -> None:
        # Once the card has been revised (Arnoldi appears in the pass-2 screen), clamp the point budget to 0
        if (
            not holder["tripped"]
            and call.prompt_ref.startswith("novelty_critic.screen")
            and "Arnoldi" in call.instructions
        ):
            holder["tripped"] = True
            holder["s"].budget.set_limit("point", holder["pid"], 0.0, actor=Actor.user())

    rt1 = _make_runtime(
        reason_sequence=[False, False, False, False],
        pass2_judge_value=4,
        captured=captured_1,
        on_call=trip_after_revise,
    )
    s1 = _setup(workspace, runtime=rt1, depth="standard")
    pid = _agent_point(s1)
    holder["s"] = s1
    holder["pid"] = pid

    job1 = s1.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res1 = await verify_pipeline(AutoAnswerJobContext(s1, job1.id), s1, VerifyParams(job_id=job1.id, point_ids=[pid]))
    assert res1.outcomes[pid] == "paused_budget"

    paused = s1.points.get(pid)
    assert paused.status is PointStatus.QUEUED
    assert paused.flags.paused and paused.flags.paused_reason == "budget"
    assert "Arnoldi" in paused.title
    assert len(paused.revisions) == 1
    assert revision_pending(paused)

    # Raise point budget and unpause point; next attempt must verify revised card afresh, NO second revision
    s1.budget.raise_limit("point", pid, 50.0, actor=Actor.user())
    s1.points.set_flag(pid, "paused", False, actor=Actor.user())
    assert not s1.points.get(pid).flags.paused

    captured_2: list[AgentCall[Any]] = []
    rt2 = _make_runtime(reason_sequence=[False, False], pass2_judge_value=4, captured=captured_2)
    s2 = make_demo_services(workspace, runtime=rt2)
    job2 = s2.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res2 = await verify_pipeline(AutoAnswerJobContext(s2, job2.id), s2, VerifyParams(job_id=job2.id, point_ids=[pid]))

    assert res2.outcomes[pid] == "rejected"
    # Fresh judge panel ran on the resumed attempt (did not reuse old 3.0 scores!)
    assert any(c.prompt_ref.startswith("judge.score_v") for c in captured_2)
    # Did NOT revise a second time even though reasoning failed!
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured_2)
    done = s2.points.get(pid)
    assert len(done.revisions) == 1
    assert not revision_pending(done)
    assert done.scores[Dimension.S].value == pytest.approx(4.0)


async def test_job_budget_pause_after_revise_resumes_same_job_without_second_revision(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """When a job budget runs out after ``:revise:apply`` during a ``--revise`` job, resuming the job
    verifies the already-revised card directly without calling ``explorer.revise_card`` again."""
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    s_init = _setup(workspace, depth="standard")
    pid = _agent_point(s_init, enqueue=False)
    s_init.points.transition(pid, Action.ENQUEUE)
    s_init.points.transition(pid, Action.START_VERIFY)
    s_init.points.finish_verification(
        pid,
        "rejected",
        evidence_type="reasoning",
        reasoning_reviews=[
            {"model": "demo:gpt-demo-1", "family": "gpt", "passed": False, "rationale": OBJECTION_1},
            {"model": "demo:claude-demo-1", "family": "claude", "passed": False, "rationale": OBJECTION_2},
        ],
    )

    holder: dict[str, Any] = {"tripped": False}

    def trip_job_budget(call: AgentCall[Any]) -> None:
        if not holder["tripped"] and call.prompt_ref.startswith("novelty_critic.screen"):
            holder["tripped"] = True
            holder["s"].budget.set_limit("job", holder["job_id"], 0.0, actor=Actor.user())

    captured_1: list[AgentCall[Any]] = []
    rt1 = _make_runtime(reason_sequence=[True, True], captured=captured_1, on_call=trip_job_budget)
    s1 = make_demo_services(workspace, runtime=rt1)
    job = s1.jobs.create("verify", {"point_ids": [pid], "revise": True}, actor=Actor.user())
    holder["s"] = s1
    holder["job_id"] = job.id
    params = VerifyParams(job_id=job.id, point_ids=[pid], revise=True)

    res1 = await verify_pipeline(AutoAnswerJobContext(s1, job.id), s1, params)
    assert res1.outcome == "paused" and res1.reason == "budget"
    assert s1.jobs.get(job.id).state is JobState.PAUSED
    assert s1.points.get(pid).status is PointStatus.QUEUED
    assert revision_pending(s1.points.get(pid))
    assert len([c for c in captured_1 if c.prompt_ref.startswith("explorer.revise_card")]) == 1

    # Raise job budget and resume
    s1.budget.raise_limit("job", job.id, 50.0, actor=Actor.user())
    s1.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    captured_2: list[AgentCall[Any]] = []
    rt2 = _make_runtime(reason_sequence=[True, True], pass2_judge_value=4, captured=captured_2)
    s2 = make_demo_services(workspace, runtime=rt2)
    res2 = await verify_pipeline(AutoAnswerJobContext(s2, job.id), s2, params)
    assert res2.outcome == "done" and res2.outcomes[pid] == "verified"
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured_2)
    assert any(c.prompt_ref.startswith("judge.score_v") for c in captured_2)
    assert len(s2.points.get(pid).revisions) == 1


# --------------------------------------------------------------------------------------------
# On-demand --revise (VerifyParams(revise=True)) and refusals
# --------------------------------------------------------------------------------------------


@pytest.mark.parametrize("revise", [False, True])
async def test_resumed_verify_charges_only_unfinished_points(workspace: Workspace, revise: bool) -> None:
    # The first point ends inconclusive and remains eligible for a retry or an explicit revision.
    runtime = _make_runtime(reason_sequence=[True, False, False, False])
    s = _setup(workspace, runtime=runtime, revise_after_review=False)
    first, second = _agent_point(s), _agent_point(s, title="Second candidate")
    if revise:
        _stored_verdict(s, first)
    _stored_verdict(s, second)  # the same status, from outside this job
    ids = [first, second]
    job = s.jobs.create("verify", {"point_ids": ids, "revise": revise}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=ids, revise=revise)

    class PauseAtSecond(RecordingJobContext):
        async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
            if name == "v1:request":
                s.budget.set_limit("job", job.id, 0.0, actor=Actor.user())
            return await super().step(name, fn, *args, **kwargs)

    initial = PauseAtSecond(s, job.id)
    paused = await verify_pipeline(initial, s, params)
    assert paused.reason == "budget" and paused.outcomes == {first: "inconclusive"}
    before = s.points.get(first)
    charges = s.budget.charges(job_id=job.id, point_id=first)
    assert charges and s.points.get(second).status is PointStatus.QUEUED
    s.budget.raise_limit("job", job.id, 50.0, actor=Actor.user())
    s.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    rec = RecordingJobContext(s, job.id)
    resumed = await verify_pipeline(rec, s, params)
    assert s.budget.charges(job_id=job.id, point_id=first) == charges
    assert s.budget.charges(job_id=job.id, point_id=second)
    assert resumed.outcomes == {first: "inconclusive", second: "rejected"}
    assert "v0:request" not in rec.steps and "v1:request" in rec.steps
    assert s.points.get(first) == before
    replay = ReplayJobContext(rec.records, job.id, workspace.id)
    assert await verify_pipeline(replay, s, params) == resumed and replay.exhausted
    # A resumed attempt recorded before the finished map existed still visits both points,
    # even though the live log now holds both finish events.
    for kind, name, value in initial.records:
        if kind == "step" and name == "verify:start":
            value["attempt"] = 1
        if kind == "step" and isinstance(value, dict):
            value.pop("finished", None)
            value.pop("snapshot_seq", None)
    legacy = ReplayJobContext(initial.records, job.id, workspace.id)
    assert await verify_pipeline(legacy, s, params) == paused and legacy.exhausted


@pytest.mark.parametrize("status", ["inconclusive", "below_bar"])
@pytest.mark.parametrize("failure", ["give_up", "error"])
async def test_failed_on_demand_revision_preserves_stored_verdict(
    workspace: Workspace, status: str, failure: str
) -> None:
    response = _scripted_revision(give_up=True) if failure == "give_up" else AgentTimeout("timeout")
    s = _setup(workspace, runtime=_make_runtime(reason_sequence=[], revision_response=response))
    pid = _agent_point(s)
    _stored_verdict(s, pid, status)
    before = s.points.get(pid)
    job = s.jobs.create("verify", {"point_ids": [pid], "revise": True}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[pid], revise=True)
    result = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    point = s.points.get(pid)
    assert result.outcomes[pid] == status == point.status.value
    assert point.history[-1].reason == "prior_reason,another_reason"
    assert point.reasoning_reviews == before.reasoning_reviews and point.scores == before.scores
    assert not point.revisions and point.evidence_type == before.evidence_type


@pytest.mark.parametrize("initial_status", ["rejected", "inconclusive", "below_bar"])
async def test_on_demand_revise_skips_first_pass_and_verifies_revised_card(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch, initial_status: str
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(reason_sequence=[True, True], pass2_judge_value=4, screen_n=4, captured=captured)
    s = _setup(workspace, runtime=runtime, revise_after_review=False, depth="standard")
    pid = _agent_point(s)
    s.points.transition(pid, Action.START_VERIFY)
    reviews = (
        [
            {"model": "demo:gpt-demo-1", "family": "gpt", "passed": True, "rationale": "Mostly fine."},
            {"model": "demo:claude-demo-1", "family": "claude", "passed": False, "rationale": OBJECTION_1},
        ]
        if initial_status == "inconclusive"
        else [
            {"model": "demo:gpt-demo-1", "family": "gpt", "passed": False, "rationale": OBJECTION_1},
            {"model": "demo:claude-demo-1", "family": "claude", "passed": False, "rationale": OBJECTION_2},
        ]
    )
    s.points.finish_verification(
        pid,
        initial_status,
        evidence_type="reasoning",
        reasoning_reviews=reviews,
        upgrade_experiment="3-seed AdvDiff MVE.",
    )
    if initial_status == "below_bar":
        # Agent below_bar points are auto-archived; restore puts them back in below_bar.
        s.points.restore(pid)
    assert s.points.get(pid).status.value == initial_status
    s.points.edit(pid, {"method": "Edited before the explicit request"}, expected_revision=s.points.get(pid).revision)

    job = s.jobs.create("verify", {"point_ids": [pid], "revise": True}, actor=Actor.user())
    res = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], revise=True)
    )
    assert res.outcome == "done" and res.outcomes[pid] == "verified"

    # The very first LLM call paid is explorer.revise_card (NO first pass!)
    prompt_order = [c.prompt_ref.split("@", 1)[0] for c in captured]
    assert prompt_order[0] == "explorer.revise_card"
    assert prompt_order.count("explorer.revise_card") == 1
    assert prompt_order.count("novelty_critic.screen") == 1
    assert sum(1 for p in prompt_order if p.startswith("judge.score_v")) == 3
    assert prompt_order.count("judge.reasoning_review") == 2
    assert len(s.points.get(pid).revisions) == 1


async def test_on_demand_revise_give_up_pays_no_second_pass(workspace: Workspace) -> None:
    captured: list[AgentCall[Any]] = []
    runtime = _make_runtime(
        reason_sequence=[],
        revision_response=_scripted_revision(give_up=True, give_up_reason="Cannot repair."),
        captured=captured,
    )
    s = _setup(workspace, runtime=runtime)
    pid = _agent_point(s)
    s.points.transition(pid, Action.START_VERIFY)
    s.points.finish_verification(
        pid,
        "rejected",
        evidence_type="reasoning",
        reasoning_reviews=[
            {"model": "demo:gpt-demo-1", "family": "gpt", "passed": False, "rationale": OBJECTION_1},
            {"model": "demo:claude-demo-1", "family": "claude", "passed": False, "rationale": OBJECTION_2},
        ],
    )
    job = s.jobs.create("verify", {"point_ids": [pid], "revise": True}, actor=Actor.user())
    res = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], revise=True)
    )
    assert res.outcomes[pid] == "rejected"
    assert [c.prompt_ref.split("@", 1)[0] for c in captured] == ["explorer.revise_card"]
    assert s.points.get(pid).revisions == []


@pytest.mark.parametrize(
    ("case", "expected_reason"),
    [
        ("user_origin", "user_origin"),
        ("wrong_status_verified", "wrong_status"),
        ("wrong_status_candidate", "wrong_status"),
        ("no_failed_review", "no_failed_review"),
        ("hard_gate_refuted", "hard_gate"),
        ("hard_gate_low_n", "hard_gate"),
        ("hard_gate_low_f", "hard_gate"),
        ("hard_gate_ethics", "hard_gate"),
        ("experiment_evidence", "experiment_evidence"),
    ],
)
async def test_on_demand_revise_refusals_pay_zero_calls(
    workspace: Workspace, tmp_path: Path, case: str, expected_reason: str
) -> None:
    captured: list[AgentCall[Any]] = []
    s = _setup(workspace, runtime=_make_runtime(reason_sequence=[], captured=captured))

    if case == "user_origin":
        pid = s.points.add_user_point("User idea", hypothesis="H", method="M").id
        s.points.transition(pid, Action.START_VERIFY)
        s.points.finish_verification(
            pid,
            "rejected",
            evidence_type="reasoning",
            reasoning_reviews=[
                {"model": "a:1", "family": "a", "passed": False, "rationale": OBJECTION_1},
                {"model": "b:1", "family": "b", "passed": False, "rationale": OBJECTION_2},
            ],
        )
    elif case == "wrong_status_candidate":
        pid = _agent_point(s, enqueue=False)
    else:
        scores = {d: _score_entry(1.0 if (case == "hard_gate_low_n" and d == "N") or (case == "hard_gate_low_f" and d == "F") else 3.0) for d in "NSFVC"}
        pid = _agent_point(
            s,
            scores=scores,
            ethics_block="Harmful" if case == "hard_gate_ethics" else None,
        )
        s.points.transition(pid, Action.START_VERIFY)
        if case == "wrong_status_verified":
            s.points.finish_verification(
                pid,
                "verified",
                evidence_type="reasoning",
                upgrade_experiment="3-seed run.",
                reasoning_reviews=[
                    {"model": "a:1", "family": "a", "passed": True, "rationale": "ok"},
                    {"model": "b:1", "family": "b", "passed": True, "rationale": "ok"},
                ],
            )
        elif case == "no_failed_review":
            s.points.finish_verification(
                pid,
                "rejected",
                evidence_type="reasoning",
                reasoning_reviews=[
                    {"model": "a:1", "family": "a", "passed": True, "rationale": "ok"},
                    {"model": "b:1", "family": "b", "passed": True, "rationale": "ok"},
                ],
            )
        elif case == "hard_gate_refuted":
            s.points.finish_verification(
                pid,
                "rejected",
                evidence_type="reasoning",
                refuted_by={"key": "doi:10.1000/prior", "title": "Prior", "verified": True},
                reasoning_reviews=[
                    {"model": "a:1", "family": "a", "passed": False, "rationale": OBJECTION_1},
                    {"model": "b:1", "family": "b", "passed": False, "rationale": OBJECTION_2},
                ],
            )
        else:
            s.points.finish_verification(
                pid,
                "rejected",
                evidence_type="reasoning",
                reasoning_reviews=[
                    {"model": "a:1", "family": "a", "passed": False, "rationale": OBJECTION_1},
                    {"model": "b:1", "family": "b", "passed": False, "rationale": OBJECTION_2},
                ],
            )
            if case == "experiment_evidence":
                s.points.record_evidence(pid, _evidence_request(s, tmp_path, pid, "ev", seeds=2))

    with pytest.raises(PointReviseRefused) as exc_info:
        s.points.check_revisable(pid)
    assert exc_info.value.reason == expected_reason

    with pytest.raises(PointReviseRefused) as exc_info2:
        s.points.request_verification(pid, revise=True)
    assert exc_info2.value.reason == expected_reason

    assert captured == []


# --------------------------------------------------------------------------------------------
# Prompt / language / demo runtime checks
# --------------------------------------------------------------------------------------------


def test_revise_prompt_language_and_non_perspective_exclusion(workspace: Workspace) -> None:
    assert "revise_card" in NON_PERSPECTIVE_EXPLORERS
    cfg = workspace.config.model_copy(deep=True)
    cfg.locale.agent_language = "zh-CN"
    workspace.save_config(cfg)
    s = make_demo_services(workspace)
    call = s.make_call(
        "explorer",
        "explorer.revise_card",
        {"card": "c", "reviews": "r", "upgrade_experiment": "u", "works": "w", "limits": "l"},
        RevisedCard,
        attribution=CallAttribution(role="explorer", stage="verify", point_id="P0001"),
        retrieval_language="en",
    )
    assert "Simplified Chinese" in call.instructions
    assert "search_queries" in call.instructions
    # Demo runtime returns a valid RevisedCard without the word "revision"/"revised"
    demo_out = RevisedCard.model_validate(demo_handler(call))
    assert not demo_out.give_up
    assert demo_out.changes
    for field in (demo_out.title, demo_out.problem, demo_out.hypothesis, demo_out.method):
        assert not re.search(r"\brevis(ion|ed|ing)\b", field, re.IGNORECASE)


async def test_deep_depth_revises_once_with_three_families(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    captured: list[AgentCall[Any]] = []
    # Deep depth uses 3 reasoning families per pass: 3 fails -> revise -> 3 passes
    runtime = _make_runtime(reason_sequence=[False, False, False, True, True, True], reviewers=3, captured=captured)
    s = _setup(workspace, runtime=runtime, depth="deep")
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(
        AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid], depth="deep")
    )
    assert res.outcomes[pid] == "verified"
    assert len([c for c in captured if c.prompt_ref.startswith("explorer.revise_card")]) == 1
    assert len([c for c in captured if c.prompt_ref.startswith("judge.reasoning_review")]) == 6
    assert len(s.points.get(pid).revisions) == 1
    assert len(s.points.get(pid).revisions[0].reviews) == 3


async def test_crash_replay_in_the_middle_pays_revision_once(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulated crash right after ``v0:revise:apply``: replaying the recorded prefix takes the
    identical steps without re-running ``v0:revise`` or paying for it again, then executes pass 2 live."""
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())

    class _CrashAfterApply(BaseException):
        pass

    class _CrashAfterStepCtx(RecordingJobContext):
        def __init__(self, *args: Any, crash_on: str, **kw: Any) -> None:
            super().__init__(*args, **kw)
            self._crash_on = crash_on

        async def step(self, name: str, fn: Any, *args: Any, **kw: Any) -> Any:
            if name == self._crash_on:
                raise _CrashAfterApply(name)
            return await super().step(name, fn, *args, **kw)

    class _ResumeReplayCtx(AutoAnswerJobContext):
        """Replays recorded prefix from ``records``, then executes new steps live."""

        def __init__(self, services: Any, job_id: str, records: list[tuple[str, str, Any]]) -> None:
            super().__init__(services, job_id)
            self._records = list(records)
            self._pos = 0
            self.steps: list[str] = []

        async def step(self, name: str, fn: Any, *args: Any, **kw: Any) -> Any:
            self.steps.append(name)
            if self._pos < len(self._records):
                kind, rec_name, value = self._records[self._pos]
                assert (kind, rec_name) == ("step", name), (kind, rec_name, name)
                self._pos += 1
                return value
            return await super().step(name, fn, *args, **kw)

        async def now(self) -> Any:
            if self._pos < len(self._records) and self._records[self._pos][0] == "now":
                from datetime import datetime

                value = self._records[self._pos][2]
                self._pos += 1
                return datetime.fromisoformat(value)
            return await super().now()

        async def checkpoint(self) -> None:
            if self._pos < len(self._records) and self._records[self._pos][0] == "checkpoint":
                self._pos += 1
                return
            await super().checkpoint()

    captured_1: list[AgentCall[Any]] = []
    rt1 = _make_runtime(reason_sequence=[False, False], captured=captured_1)
    s1 = _setup(workspace, runtime=rt1, depth="standard")
    pid = _agent_point(s1)
    job = s1.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[pid], depth="standard")

    # Attempt 1 crashes right before v0:P0001:rev1:lit (after v0:P0001:revise and :revise:apply succeeded)
    ctx1 = _CrashAfterStepCtx(s1, job.id, crash_on=f"v0:{pid}:rev1:lit")
    with pytest.raises(_CrashAfterApply):
        await verify_pipeline(ctx1, s1, params)
    assert f"v0:{pid}:revise" in ctx1.steps and f"v0:{pid}:revise:apply" in ctx1.steps
    assert len([c for c in captured_1 if c.prompt_ref.startswith("explorer.revise_card")]) == 1
    revise_charges_before = [
        e for e in workspace.events.iter_events() if e.type == "budget.charged" and "revise" in (e.idem or "")
    ]
    assert len(revise_charges_before) == 1

    # DBOS replays the same workflow: prefix comes from recorded steps, pass 2 runs live
    captured_2: list[AgentCall[Any]] = []
    rt2 = _make_runtime(reason_sequence=[True, True], pass2_judge_value=4, screen_n=4, captured=captured_2)
    s2 = make_demo_services(workspace, runtime=rt2)
    ctx2 = _ResumeReplayCtx(s2, job.id, ctx1.records)
    res = await verify_pipeline(ctx2, s2, params)

    assert res.outcome == "done" and res.outcomes[pid] == "verified"
    assert ctx2.steps[: len(ctx1.steps)] == ctx1.steps
    # explorer.revise_card was NOT called or charged a second time
    assert not any(c.prompt_ref.startswith("explorer.revise_card") for c in captured_2)
    revise_charges_after = [
        e for e in workspace.events.iter_events() if e.type == "budget.charged" and "revise" in (e.idem or "")
    ]
    assert len(revise_charges_after) == 1
    assert len(s2.points.get(pid).revisions) == 1


async def test_revision_scrubs_invented_work_keys(
    workspace: Workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(pipelines, "_assess_venue", _meets_assessor())
    rev = _scripted_revision(
        method="Use restarted Arnoldi as in doi:10.9999/invented-key with randomized delay.",
        changes=[
            {
                "objection": "Lanczos needs symmetry.",
                "response": "Switched to Arnoldi; see arxiv:9999.99999 for details.",
            }
        ],
    )
    runtime = _make_runtime(reason_sequence=[False, False, True, True], revision_response=rev)
    s = _setup(workspace, runtime=runtime, depth="standard")
    pid = _agent_point(s)

    job = s.jobs.create("verify", {"ids": [pid]}, actor=Actor.user())
    res = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, VerifyParams(job_id=job.id, point_ids=[pid]))
    assert res.outcomes[pid] == "verified"
    p = s.points.get(pid)
    assert "doi:10.9999/invented-key" not in p.method
    assert "arxiv:9999.99999" not in p.revisions[0].changes[0].response

