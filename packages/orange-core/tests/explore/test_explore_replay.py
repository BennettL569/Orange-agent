"""DBOS determinism (ARCHITECTURE.md §6, EXPLORE-PIPELINE §6): replaying recorded step results
reproduces the identical step sequence and final state with no side effects, and steps that run
twice (at-least-once execution) write every domain event once (their model calls are charged per
execution, like the provider bills them)."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreParams, VerifyParams
from orange_core.explore.pipelines import explore_pipeline, verify_pipeline
from orange_core.explore.testing import (
    AutoAnswerJobContext,
    DoubleExecJobContext,
    RecordingJobContext,
    ReplayDivergence,
    ReplayJobContext,
    make_demo_services,
)
from orange_core.literature.testing import FakeLiteratureService
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace, init_workspace

DIRECTION = "Retrieval-augmented generation"


def _prepare(ws: Workspace) -> Any:
    cfg = ws.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-b-ai-ml-conf")]
    cfg.points.verify_depth = "quick"
    ws.save_config(cfg)
    services = make_demo_services(ws)
    services.direction.set_text(DIRECTION, expected_revision=0, actor=Actor.user())
    return services


def _snapshot(ws: Workspace) -> dict[str, Any]:
    return {
        "last_seq": ws.events.last_seq,
        "points": {p.id: p.model_dump(mode="json") for p in ws.state.points.points.values()},
        "jobs": {j: vars(r).copy() for j, r in ws.state.jobs.jobs.items()},
        "direction": vars(ws.state.direction).copy(),
        "findings": len(ws.state.memory.findings),
        "questions": {q: v.model_dump(mode="json") for q, v in ws.state.questions.questions.items()},
    }


async def test_replay_reproduces_steps_and_state_without_side_effects(workspace: Workspace) -> None:
    services = _prepare(workspace)
    job = services.jobs.create("explore", {}, actor=Actor.user())
    params = ExploreParams(job_id=job.id, max_rounds=2)
    recording = RecordingJobContext(services, job.id, answer=lambda q: "1,2")
    first = await explore_pipeline(recording, services, params)
    assert first.outcome == "done"
    assert len(recording.steps) == len(set(recording.steps)), "step names must be unique within a run"
    before = _snapshot(workspace)
    report = (workspace.root / (first.report_path or "")).read_text(encoding="utf-8")

    # replay on services whose runtime / literature would fail if anything were executed
    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(recording.records, job.id, workspace.id)
    second = await explore_pipeline(replay, dead, params)

    assert second.model_dump() == first.model_dump()
    assert replay.steps == recording.steps
    assert replay.exhausted
    assert _snapshot(workspace) == before  # no event, no state change
    assert (workspace.root / (first.report_path or "")).read_text(encoding="utf-8") == report


async def test_replay_detects_divergence(workspace: Workspace) -> None:
    services = _prepare(workspace)
    job = services.jobs.create("explore", {}, actor=Actor.user())
    recording = RecordingJobContext(services, job.id, answer=lambda q: "1")
    await explore_pipeline(recording, services, ExploreParams(job_id=job.id, max_rounds=1))
    tampered = [r for r in recording.records if r[1] != "dir:read"]
    with pytest.raises(ReplayDivergence):
        await explore_pipeline(
            ReplayJobContext(tampered, job.id, workspace.id),
            services,
            ExploreParams(job_id=job.id, max_rounds=1),
        )


def _events(ws: Workspace) -> list[tuple[str, str | None, str | None]]:
    """(type, subject, idem) of every event; the workspace's own id is masked (it differs)."""
    return [(e.type, "<ws>" if e.subject == ws.id else e.subject, e.idem) for e in ws.events.iter_events()]


async def test_double_execution_writes_every_event_once(tmp_path: Path, orange_home: Path) -> None:
    single = init_workspace(tmp_path / "single", name="single", git=False, strict_reducers=True)
    double = init_workspace(tmp_path / "double", name="double", git=False, strict_reducers=True)
    try:
        results = []
        for ws, ctx_cls in ((single, AutoAnswerJobContext), (double, DoubleExecJobContext)):
            services = _prepare(ws)
            user_point = services.points.add_user_point(
                "Self-consistency voting for multi-hop questions on HotpotQA data",
                hypothesis="Voting over 5 samples improves exact match by 2 points.",
                method="Sample 5 chains and majority-vote the answer.",
            )
            job = services.jobs.create("explore", {}, actor=Actor.user())
            ctx = ctx_cls(services, job.id, answer=lambda q: "1,3")
            results.append(await explore_pipeline(ctx, services, ExploreParams(job_id=job.id, max_rounds=2)))
            vjob = services.jobs.create("verify", {}, actor=Actor.user())
            vctx = ctx_cls(services, vjob.id)
            results.append(
                await verify_pipeline(vctx, services, VerifyParams(job_id=vjob.id, point_ids=[user_point.id]))
            )
        assert results[0].model_dump(exclude={"summary"}) == results[2].model_dump(exclude={"summary"})
        assert results[0].summary["outcomes"] == results[2].summary["outcomes"]
        assert results[1].outcomes == results[3].outcomes
        a, b = _events(single), _events(double)
        # every execution of a model call reached the provider, so it is charged (M0 P0-2: the ledger
        # follows the provider bill): the second execution of each call under its own key ...
        again = [e for e in b if e[0] == "budget.charged" and (e[2] or "").endswith("#attempt1")]
        assert len(again) == Counter(t for t, _, _ in a)["budget.charged"] > 0
        assert {e[2].removesuffix("#attempt1") for e in again} == {
            i for t, _, i in a if t == "budget.charged"
        }
        # ... and every other event is written once
        once = [e for e in b if e not in again]
        assert Counter(t for t, _, _ in a) == Counter(t for t, _, _ in once)
        # concurrent steps (a judge panel) may commit in any order; the set of writes is identical
        assert Counter(a) == Counter(once)
        idems = [i for _, _, i in b if i]
        assert len(idems) == len(set(idems))
    finally:
        single.close()
        double.close()


async def test_verify_replay_of_a_snapshot_without_the_evidence_key(workspace: Workspace) -> None:
    """A verify job recorded before experiment evidence existed: its ``:load`` snapshots have no
    ``experiment_evidence`` key; the replay keeps the same step sequence (design §6)."""
    services = _prepare(workspace)
    point = services.points.add_user_point(
        "Self-consistency voting for multi-hop questions on HotpotQA data",
        hypothesis="Voting over 5 samples improves exact match by 2 points.",
        method="Sample 5 chains and majority-vote the answer.",
    )
    job = services.jobs.create("verify", {}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[point.id])
    recording = RecordingJobContext(services, job.id)
    first = await verify_pipeline(recording, services, params)
    assert first.outcome == "done"
    loads = [v for k, n, v in recording.records if k == "step" and n.endswith(":load")]
    assert loads, "the verify pipeline must load the point"
    # the current snapshot carries the key (None here: no evidence recorded)
    assert all(isinstance(v, dict) and "experiment_evidence" in v for v in loads)
    stripped = []
    for k, n, value in recording.records:
        if k == "step" and n.endswith(":load") and isinstance(value, dict):
            value = {key: v for key, v in value.items() if key != "experiment_evidence"}
        stripped.append((k, n, value))
    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(stripped, job.id, workspace.id)
    second = await verify_pipeline(replay, dead, params)
    assert second.model_dump() == first.model_dump()
    assert replay.steps == recording.steps
    assert replay.exhausted


async def test_step_results_are_json_round_trippable(workspace: Workspace) -> None:
    services = _prepare(workspace)
    job = services.jobs.create("explore", {}, actor=Actor.user())
    recording = RecordingJobContext(services, job.id, answer=lambda q: "2")
    result = await explore_pipeline(recording, services, ExploreParams(job_id=job.id, max_rounds=1))
    assert result.outcome == "done"
    kinds = Counter(kind for kind, _, _ in recording.records)
    assert kinds["step"] > 50 and kinds["now"] >= 2 and kinds["answer"] == 1 and kinds["checkpoint"] >= 1


async def test_replay_of_resumed_attempt_keeps_the_step_sequence(workspace: Workspace) -> None:
    """Crash replay of a resumed attempt that continued round 1's verification phase reproduces the
    identical step sequence without re-reading the now-completed workspace state."""
    from orange_core.explore.demo import demo_handler
    from orange_core.jobs import Control

    cfg = workspace.config.model_copy(deep=True)
    from orange_core.config import VenueTarget

    cfg.venues.targets = [VenueTarget(id="tier/ccf-b-ai-ml-conf")]
    cfg.points.verify_depth = "quick"
    workspace.save_config(cfg)

    holder: dict[str, Any] = {"paused": False}

    def pause_on_verify(call: Any) -> Any:
        if call.prompt_ref.split("@", 1)[0] == "judge.reasoning_verify" and not holder["paused"]:
            holder["paused"] = True
            holder["s"].jobs.request_control(holder["job"], Control.PAUSE, actor=Actor.user())
        return demo_handler(call)

    services = make_demo_services(workspace, runtime=FakeRuntime(default=pause_on_verify, usd_per_1k_tokens=0.002))
    holder["s"] = services
    services.direction.set_text(
        "Problem: improve RAG robustness; data: NQ benchmark; metric: exact match; compute: one GPU.",
        expected_revision=0,
        actor=Actor.user(),
    )
    job = services.jobs.create("explore", {"max_rounds": 1}, actor=Actor.user())
    holder["job"] = job.id
    params = ExploreParams(job_id=job.id, max_rounds=1)

    first = await explore_pipeline(AutoAnswerJobContext(services, job.id), services, params)
    assert first.outcome == "paused"

    services.jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    recording = RecordingJobContext(services, job.id)
    resumed = await explore_pipeline(recording, services, params)
    assert resumed.outcome == "done" and resumed.rounds == 1
    assert not any(step.startswith("r1:explore:") for step in recording.steps)
    assert len(recording.steps) == len(set(recording.steps)), "step names must be unique within a run"
    before = _snapshot(workspace)

    # replay attempt 1 while the workspace is already COMPLETED with rounds_completed == 1
    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(recording.records, job.id, workspace.id)
    replayed = await explore_pipeline(replay, dead, params)

    assert replayed.model_dump() == resumed.model_dump()
    assert replay.steps == recording.steps
    assert replay.exhausted
    assert _snapshot(workspace) == before


async def test_replay_of_explore_settings_recorded_before_resume_round_keys(workspace: Workspace) -> None:
    """A run whose recorded ``explore:settings`` step lacks the new resume keys replays identically."""
    services = _prepare(workspace)
    job = services.jobs.create("explore", {}, actor=Actor.user())
    params = ExploreParams(job_id=job.id, max_rounds=1)
    recording = RecordingJobContext(services, job.id, answer=lambda q: "1")
    first = await explore_pipeline(recording, services, params)
    assert first.outcome == "done"

    stripped = []
    for k, n, value in recording.records:
        if k == "step" and n == "explore:settings" and isinstance(value, dict):
            value = {
                key: v
                for key, v in value.items()
                if key not in ("resume_phase", "prior_round_live", "watch_done")
            }
        stripped.append((k, n, value))

    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(stripped, job.id, workspace.id)
    second = await explore_pipeline(replay, dead, params)
    assert second.model_dump() == first.model_dump()
    assert replay.steps == recording.steps
    assert replay.exhausted
