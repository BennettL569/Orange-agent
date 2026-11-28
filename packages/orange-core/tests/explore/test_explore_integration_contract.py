"""Shared integration contract of the exploration engine (server / CLI / web agree on these):

* (b) ``job.progress``: ``progress.phase`` is a stable key (``explore.phase.<phase>``) and every
  ``agents[]`` entry is ``{role, activity, activity_key, args}`` (``explore.activity.<key>`` + args);
* (c) ``orphaned`` jobs are active, not terminal: resumable, cancellable, and they block a second
  exploration;
* (d) question options never carry numbering prefixes; the scope question lists bare titles and
  answering with an option's text selects that sub-direction;
* (g) ``JobKind.ANALYZE``: the analyze job records the checklist of the *current* text only.
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore.contracts import AnalyzeParams, ExploreParams, ScanParams
from orange_core.explore.jobs import ACTIVE_STATES, TERMINAL_STATES, JobAlreadyRunning, JobService
from orange_core.explore.pipelines import (
    ACTIVITY_KEYS,
    PROGRESS_PHASES,
    analyze_direction_pipeline,
    explore_pipeline,
    scan_pipeline,
)
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.i18n import t
from orange_core.jobs import Control, JobKind, JobState
from orange_core.resources import content_root
from orange_core.workspace import Workspace

COARSE = "Retrieval-augmented generation"
DETAILED = (
    "Problem: predict crack growth with a neural operator model; data: public fatigue benchmark; "
    "metric: RMSE error."
)


def _services(workspace: Workspace) -> Any:
    cfg = workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-b-ai-ml-conf")]
    cfg.points.verify_depth = "quick"
    workspace.save_config(cfg)
    return make_demo_services(workspace)


def _progress(workspace: Workspace, job_id: str) -> list[dict[str, Any]]:
    return [
        e.data["progress"]
        for e in workspace.events.iter_events()
        if e.type == "job.progress" and e.subject == job_id
    ]


def _catalog(locale: str, namespace: str) -> dict[str, str]:
    path = content_root() / "locales" / locale / f"{namespace}.json"
    data: dict[str, str] = json.loads(path.read_text(encoding="utf-8"))
    return data


# --- (b) progress keys --------------------------------------------------------------------------------


def test_every_phase_and_activity_key_has_messages_in_both_locales() -> None:
    for locale in ("en", "zh-CN"):
        catalog = _catalog(locale, "explore")
        for phase in PROGRESS_PHASES:
            assert f"explore.phase.{phase}" in catalog, (locale, phase)
        for key in ACTIVITY_KEYS:
            assert f"explore.activity.{key}" in catalog, (locale, key)


async def test_progress_agents_carry_activity_key_and_args(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("explore", {}, actor=Actor.user())
    await explore_pipeline(
        AutoAnswerJobContext(s, job.id, answer=lambda q: "1"), s, ExploreParams(job_id=job.id, max_rounds=1)
    )
    progress = _progress(workspace, job.id)
    assert progress
    assert {p["phase"] for p in progress} <= set(PROGRESS_PHASES)
    assert {"starting", "exploring", "screening", "scoring", "done"} <= {p["phase"] for p in progress}
    agents = [a for p in progress for a in p.get("agents", [])]
    assert agents
    for agent in agents:
        assert set(agent) == {"role", "activity", "activity_key", "args"}, agent
        assert agent["activity_key"] in ACTIVITY_KEYS
        assert isinstance(agent["args"], dict)
        assert all(isinstance(v, str | int) and not isinstance(v, bool) for v in agent["args"].values())
        # the fallback text is the same message in the agent language (en here), args filled in
        expected = t(f"explore.activity.{agent['activity_key']}", "en", **agent["args"])
        assert agent["activity"] == expected and "{" not in expected
        # a client renders it in another UI language from key + args alone
        zh = t(f"explore.activity.{agent['activity_key']}", "zh-CN", **agent["args"])
        assert zh != f"explore.activity.{agent['activity_key']}" and "{" not in zh
    exploring = [a for a in agents if a["activity_key"] == "exploring"]
    assert {a["args"]["perspective"] for a in exploring} == {
        r.split(".", 1)[1] for r in (a["role"] for a in exploring)
    }
    screening = next(a for a in agents if a["activity_key"] == "screening")
    assert screening["args"]["cards"] >= 1
    waiting = [a for a in agents if a["activity_key"] == "waiting"]
    assert waiting and all(a["args"]["question_id"].startswith("Q") for a in waiting)


# --- (c) orphaned jobs ----------------------------------------------------------------------------------


def test_orphaned_is_active_not_terminal(workspace: Workspace) -> None:
    assert JobState.ORPHANED in ACTIVE_STATES and JobState.ORPHANED not in TERMINAL_STATES
    jobs = JobService(workspace)
    job = jobs.create("explore", {}, actor=Actor.user())
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("x"))
    jobs.set_state(job.id, JobState.ORPHANED, reason="jobs.orphaned", actor=Actor.system("x"))
    assert [j.id for j in jobs.running(JobKind.EXPLORE)] == [job.id]
    with pytest.raises(JobAlreadyRunning) as refused:
        jobs.create("explore", {}, actor=Actor.user())
    assert refused.value.details == {"job_id": job.id, "state": "orphaned"}
    # other kinds may still start
    assert jobs.create("verify", {"point_ids": ["P0001"]}, actor=Actor.user()).state is JobState.PENDING

    # resumable ...
    resumed = jobs.request_control(job.id, Control.RUN, actor=Actor.user())
    assert resumed.control is Control.RUN and resumed.resumes == 1
    jobs.set_state(job.id, JobState.RUNNING, actor=Actor.system("x"))
    jobs.set_state(job.id, JobState.ORPHANED, reason="jobs.orphaned", actor=Actor.system("x"))
    # ... and cancelled at once (nothing executes an orphaned job's pipeline)
    cancelled = jobs.request_control(job.id, Control.CANCEL, actor=Actor.user())
    assert cancelled.state is JobState.CANCELLED and cancelled.reason == "user"
    assert jobs.create("explore", {}, actor=Actor.user()).state is JobState.PENDING


# --- (d) scope options --------------------------------------------------------------------------------


async def test_scope_question_lists_bare_titles_and_option_text_selects(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(COARSE, expected_revision=0, actor=Actor.user())
    job = s.jobs.create("scan", {}, actor=Actor.user())
    scanned = await scan_pipeline(AutoAnswerJobContext(s, job.id), s, ScanParams(job_id=job.id))
    q = s.questions.get(scanned.question_id or "")
    titles = [sd["title"] for sd in scanned.subdirections]
    assert q.options == titles
    assert not any(o[:1].isdigit() and o[1:3] in (". ", ") ") for o in q.options)

    # the web / CLI answer with the option's text (and its index): that sub-direction is selected
    s.questions.answer(q.id, titles[1], actor=Actor.user("web"))
    answered = s.questions.get(q.id)
    assert answered.option_index == 1
    chosen = s.direction.apply_scope_answer(
        answered.answer or "", answered.option_index, question_id=q.id, idem="t:apply"
    )
    assert chosen == [scanned.subdirections[1]["id"]]


# --- (g) analyze job ------------------------------------------------------------------------------------


async def test_analyze_job_reports_progress_and_completes(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(DETAILED, expected_revision=0, actor=Actor.user())
    job = s.jobs.create(JobKind.ANALYZE, {}, actor=Actor.user())
    assert job.kind is JobKind.ANALYZE
    res = await analyze_direction_pipeline(AutoAnswerJobContext(s, job.id), s, AnalyzeParams(job_id=job.id))
    assert res.outcome == "done" and res.kind == "detailed" and res.question_ids
    done = s.jobs.get(job.id)
    assert done.state is JobState.COMPLETED and done.kind is JobKind.ANALYZE
    assert [p["phase"] for p in _progress(workspace, job.id)] == ["clarifying", "done"]
    view = s.direction.get()
    assert view.analyzed and view.analysis_job_id == job.id

    # a second analysis of the same text (e.g. a PUT racing an exploration) reuses the first one
    again = s.jobs.create(JobKind.ANALYZE, {}, actor=Actor.user())
    res2 = await analyze_direction_pipeline(
        AutoAnswerJobContext(s, again.id), s, AnalyzeParams(job_id=again.id)
    )
    assert res2.question_ids == res.question_ids
    assert s.direction.get().analysis_job_id == job.id
    assert len(s.questions.list(None)) == len(res.question_ids)


class _EditDuringAnalysis(AutoAnswerJobContext):
    """Changes the direction text right after the clarifier's LLM call (a newer PUT /direction)."""

    async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        result = await super().step(name, fn, *args, **kwargs)
        if name == "analyze:llm":
            current = self.services.direction.get()
            self.services.direction.set_text(COARSE, expected_revision=current.revision, actor=Actor.user())
        return result


async def test_analysis_of_an_outdated_text_is_not_recorded(workspace: Workspace) -> None:
    s = _services(workspace)
    s.direction.set_text(DETAILED, expected_revision=0, actor=Actor.user())
    job = s.jobs.create(JobKind.ANALYZE, {}, actor=Actor.user())
    ctx = _EditDuringAnalysis(s, job.id)
    res = await analyze_direction_pipeline(ctx, s, AnalyzeParams(job_id=job.id))
    assert res.outcome == "done" and res.reason == "superseded" and res.kind is None
    assert s.jobs.get(job.id).state is JobState.COMPLETED and s.jobs.get(job.id).reason == "superseded"
    assert not [e for e in workspace.events.iter_events() if e.type == "direction.analyzed"]
    assert s.questions.list(None) == []  # no clarification questions for the outdated text
