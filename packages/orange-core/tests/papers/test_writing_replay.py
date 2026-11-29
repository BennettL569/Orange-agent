"""DBOS determinism of the writing job (ARCHITECTURE.md §6, like ``test_explore_replay``): replaying
the recorded step results reproduces the step sequence and the result without any side effect, and
steps that run twice (a crash after the side effect, before the checkpoint) write every event once."""

from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from orange_core.events import Actor
from orange_core.experiments import ExperimentService
from orange_core.explore.testing import (
    AutoAnswerJobContext,
    DoubleExecJobContext,
    RecordingJobContext,
    ReplayDivergence,
    ReplayJobContext,
    make_demo_services,
)
from orange_core.jobs import JobKind
from orange_core.literature.testing import FakeLiteratureService
from orange_core.papers import PaperService
from orange_core.papers.writing import write_pipeline
from orange_core.papers.writing_schemas import WriteParams
from orange_core.points import PointService
from orange_core.testing import FakeRuntime
from orange_core.workspace import Workspace, init_workspace

from .conftest import run_folder


def _prepare(ws: Workspace, runs_dir: Path) -> tuple[Any, WriteParams]:
    services = make_demo_services(ws)
    point = PointService(ws).add_user_point("Graph transfer", hypothesis="It transfers.", method="GIN")
    exp = ExperimentService(ws)
    outcome = exp.import_run(run_folder(runs_dir, "a", {"acc": 0.8134}), title="Sweep", point_id=point.id)
    exp.mark_run(outcome.run.id, "for_paper")
    paper = PaperService(ws).create(
        title="Graph transfer", points=[point.id], authors=["Ada Lovelace"], keywords=["graph transfer"]
    )
    job = services.jobs.create(JobKind.WRITE, {"paper_id": paper.id}, actor=Actor.user())
    return services, WriteParams(job_id=job.id, paper_id=paper.id)


def _confirm(q: Any) -> tuple[str, int]:
    return q.options[0], 0


def _snapshot(ws: Workspace) -> dict[str, Any]:
    return {
        "last_seq": ws.events.last_seq,
        "papers": {p: v.model_dump(mode="json") for p, v in ws.state.papers.items()},
        "jobs": {j: vars(r).copy() for j, r in ws.state.jobs.jobs.items()},
        "questions": {q: v.model_dump(mode="json") for q, v in ws.state.questions.questions.items()},
    }


def _files(ws: Workspace, pid: str) -> dict[str, bytes]:
    folder = ws.root / PaperService(ws).get(pid).dir
    return {
        p.relative_to(folder).as_posix(): p.read_bytes()
        for p in sorted(folder.rglob("*"))
        if p.is_file() and "build" not in p.relative_to(folder).parts
    }


@pytest.mark.uses_tex
async def test_replay_reproduces_steps_and_result_without_side_effects(
    workspace: Workspace, tmp_path: Path
) -> None:
    services, params = _prepare(workspace, tmp_path / "runs")
    recording = RecordingJobContext(services, params.job_id, answer=_confirm)
    first = await write_pipeline(recording, services, params)
    assert first.outcome == "done"
    assert len(recording.steps) == len(set(recording.steps)), "step names must be unique within a run"
    before, files = _snapshot(workspace), _files(workspace, params.paper_id)
    # services whose runtime and literature fail if anything were executed
    dead = make_demo_services(workspace, runtime=FakeRuntime(), literature=FakeLiteratureService([]))
    replay = ReplayJobContext(recording.records, params.job_id, workspace.id)
    second = await write_pipeline(replay, dead, params)
    assert second.model_dump() == first.model_dump()
    assert replay.steps == recording.steps and replay.exhausted
    assert _snapshot(workspace) == before  # no event, no state change
    assert _files(workspace, params.paper_id) == files  # no file written


@pytest.mark.uses_tex
async def test_replay_detects_divergence(workspace: Workspace, tmp_path: Path) -> None:
    services, params = _prepare(workspace, tmp_path / "runs")
    recording = RecordingJobContext(services, params.job_id, answer=_confirm)
    await write_pipeline(recording, services, params)
    tampered = [r for r in recording.records if r[1] != "write:evidence"]
    with pytest.raises(ReplayDivergence):
        await write_pipeline(ReplayJobContext(tampered, params.job_id, workspace.id), services, params)


def _events(ws: Workspace) -> list[tuple[str, str | None, str | None]]:
    return [(e.type, "<ws>" if e.subject == ws.id else e.subject, e.idem) for e in ws.events.iter_events()]


@pytest.mark.uses_tex
async def test_double_execution_writes_every_event_once(tmp_path: Path, orange_home: Path) -> None:
    single = init_workspace(tmp_path / "single", name="single", git=False, strict_reducers=True)
    double = init_workspace(tmp_path / "double", name="double", git=False, strict_reducers=True)
    try:
        results = []
        for ws, ctx_cls in ((single, AutoAnswerJobContext), (double, DoubleExecJobContext)):
            services, params = _prepare(ws, tmp_path / f"runs-{ws.config.project.name}")
            results.append(
                await write_pipeline(ctx_cls(services, params.job_id, answer=_confirm), services, params)
            )
        assert results[0].outcome == results[1].outcome == "done"
        assert results[0].sections_written == results[1].sections_written
        # a step that ran twice reports what the first execution did (e.g. the proposed references)
        assert results[0].summary == results[1].summary and results[0].summary["proposals"]
        reports = [
            (ws.root / PaperService(ws).get("W0001").dir / "reports" / f"{r.job_id}.md").read_text(encoding="utf-8")
            for ws, r in ((single, results[0]), (double, results[1]))
        ]
        assert reports[0] == reports[1]
        a, b = _events(single), _events(double)
        # each execution of a model call reached the provider and is charged under its own key ...
        again = [e for e in b if e[0] == "budget.charged" and (e[2] or "").endswith("#attempt1")]
        assert len(again) == Counter(t for t, _, _ in a)["budget.charged"] > 0
        # ... and every other event is written once
        once = [e for e in b if e not in again]
        assert Counter(a) == Counter(once)
        idems = [i for _, _, i in b if i]
        assert len(idems) == len(set(idems))
        # the AI-use ledger has each entry once
        ids = [e.id for e in PaperService(double).ai_use("W0001")]
        assert len(ids) == len(set(ids)) == len(PaperService(single).ai_use("W0001"))
    finally:
        single.close()
        double.close()


@pytest.mark.uses_tex
async def test_step_results_are_json_round_trippable(workspace: Workspace, tmp_path: Path) -> None:
    services, params = _prepare(workspace, tmp_path / "runs")
    recording = RecordingJobContext(services, params.job_id, answer=_confirm)
    result = await write_pipeline(recording, services, params)
    assert result.outcome == "done"
    kinds = Counter(kind for kind, _, _ in recording.records)
    assert kinds["step"] > 30 and kinds["answer"] == 1 and kinds["checkpoint"] >= 5
