"""Task-level model routing (plan §5.7 task -> project -> app): the ``models`` job parameter."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.budget.events import EVENT_CHARGED
from orange_core.config import AppConfig, ProjectConfig
from orange_core.events import Actor
from orange_core.explore.contracts import AnalyzeParams, ExploreParams, ScanParams, VerifyParams
from orange_core.explore.pipelines import verify_pipeline
from orange_core.explore.testing import AutoAnswerJobContext, make_demo_services
from orange_core.models import (
    FamilyConflict,
    LocalOnlyViolation,
    PanelSingleFamily,
    PanelTooSmall,
    RouteSource,
    check_task_models,
    normalize_task_models,
    task_model_for,
)
from orange_core.papers.review_schemas import ReviewParams
from orange_core.papers.writing_schemas import WriteParams
from orange_core.workspace import Workspace
from pydantic import ValidationError

APP = AppConfig.model_validate(
    {
        "models": {
            "roles": {
                "explorer": "deepseek:deepseek-v3.2",
                "writer": "deepseek:deepseek-v3.2",
                "reviewer": "anthropic:claude-opus-5-5",
            },
            "fallbacks": {"explorer": ["zai:glm-5.3"]},
        }
    }
)
PANEL = ["openai:gpt-5.1", "anthropic:claude-opus-5-5", "deepseek:deepseek-v3.2"]


# --- shape ------------------------------------------------------------------------------------------


def test_normalize_task_models() -> None:
    assert normalize_task_models(None) is None
    assert normalize_task_models({}) is None
    assert normalize_task_models({"explorer": "  ", "writer": None}) is None
    assert normalize_task_models(
        {
            "writer": [" openai:gpt-5.1 "],
            "explorer.gap": "zai:glm-5.3",
            "judge": "openai:gpt-5.1, anthropic:claude-opus-5-5,openai:gpt-5.1,deepseek:deepseek-v3.2",
        }
    ) == {
        "explorer.gap": "zai:glm-5.3",
        "judge": PANEL,
        "writer": "openai:gpt-5.1",
    }


@pytest.mark.parametrize(
    ("raw", "fragment"),
    [
        ({"critic": "a:b"}, "unknown role"),
        ({"embedder": "a:b"}, "does not use a chat model"),
        ({"run_monitor": "a:b"}, "does not use a chat model"),
        ({"explorer": "gpt-5.1"}, "provider:model"),
        ({"explorer": ["a:b", "c:d"]}, "takes one model"),
        ({"explorer": 3}, "provider:model"),
        ({"judge": ["a:b", "bad"]}, "provider:model"),
    ],
)
def test_malformed_task_models(raw: dict[str, Any], fragment: str) -> None:
    with pytest.raises(ValueError, match=fragment):
        normalize_task_models(raw)


@pytest.mark.parametrize(
    "params",
    [
        lambda m: ExploreParams(job_id="J1", models=m),
        lambda m: VerifyParams(job_id="J1", point_ids=["P0001"], models=m),
        lambda m: ScanParams(job_id="J1", models=m),
        lambda m: AnalyzeParams(job_id="J1", models=m),
        lambda m: WriteParams(job_id="J1", paper_id="paper-1", models=m),
        lambda m: ReviewParams(job_id="J1", paper_id="paper-1", models=m),
    ],
)
def test_every_job_takes_models(params: Any) -> None:
    assert params({"judge": ",".join(PANEL)}).models == {"judge": PANEL}
    assert params(None).models is None
    with pytest.raises(ValidationError):
        params({"nope": "a:b"})


def test_task_model_for_falls_back_to_the_base_role() -> None:
    models = {"explorer": "a:b", "explorer.gap": "c:d", "judge": PANEL}
    assert task_model_for(models, "explorer.gap") == "c:d"
    assert task_model_for(models, "explorer.transfer") == "a:b"
    assert task_model_for(models, "judge") == PANEL
    assert task_model_for(models, "writer") is None
    assert task_model_for(None, "writer") is None


# --- routing rules -----------------------------------------------------------------------------------


def test_check_task_models_resolves_the_overrides() -> None:
    plans = check_task_models({"explorer": "openai:gpt-5.1", "judge": PANEL}, app=APP)
    explorer = plans["explorer"]
    assert explorer.source is RouteSource.TASK and explorer.primary.ref == "openai:gpt-5.1"  # type: ignore[union-attr]
    assert [f.ref for f in explorer.fallbacks] == ["zai:glm-5.3"]  # fallbacks stay as configured
    assert [m.ref for m in plans["judge"].members] == PANEL  # type: ignore[union-attr]
    assert check_task_models(None, app=APP) == {}


def test_check_task_models_refuses_what_the_routing_refuses() -> None:
    with pytest.raises(PanelTooSmall):
        check_task_models({"judge": PANEL[:2]}, app=APP)
    with pytest.raises(PanelSingleFamily):
        check_task_models({"judge": ["openai:gpt-5.1", "openai:gpt-5.1-mini", "openai:gpt-4.1"]}, app=APP)
    with pytest.raises(FamilyConflict):  # the reviewer must not share the writer's family
        check_task_models({"reviewer": "deepseek:deepseek-r2"}, app=APP)
    with pytest.raises(FamilyConflict):  # both overridden: checked against each other
        check_task_models(
            {"writer": "anthropic:claude-sonnet-4-5", "reviewer": "anthropic:claude-opus-5-5"}, app=APP
        )
    local_only = ProjectConfig.model_validate({"privacy": {"local_models_only": True}})
    with pytest.raises(LocalOnlyViolation):
        check_task_models({"explorer": "openai:gpt-5.1"}, app=APP, project=local_only)


# --- services and pipelines --------------------------------------------------------------------------


def test_services_for_task(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    assert s.for_task(None) is s and s.for_task({}) is s
    t = s.for_task(
        {
            "explorer": "demo:qwen-demo-1",
            "judge": ["demo:gpt-demo-1", "demo:claude-demo-1", "demo:deepseek-demo-1"],
        }
    )
    assert t is not s and t.points is s.points and s.task_models == {}
    assert t.route("explorer").primary.ref == "demo:qwen-demo-1"  # type: ignore[union-attr]
    assert t.route("explorer").source is RouteSource.TASK
    assert t.route("explorer.gap").primary.ref == "demo:qwen-demo-1"  # type: ignore[union-attr]
    assert t.route("explorer", model_override="demo:gpt-demo-1").primary.ref == "demo:gpt-demo-1"  # type: ignore[union-attr]
    assert s.route("explorer").primary.ref == "demo:deepseek-demo-1"  # type: ignore[union-attr]
    assert [m.ref for m in t.judge_panel()] == [
        "demo:gpt-demo-1",
        "demo:claude-demo-1",
        "demo:deepseek-demo-1",
    ]
    assert [m.ref for m in s.judge_panel()] == ["demo:gpt-demo-1", "demo:claude-demo-1", "demo:qwen-demo-1"]
    assert t.pick_model("explorer").ref == "demo:qwen-demo-1"
    assert set(t.task_plans()) == {"explorer"}


async def test_a_verify_job_runs_on_its_task_models(workspace: Workspace) -> None:
    s = make_demo_services(workspace)
    s.direction.set_text(
        "Medical report triage with language models", expected_revision=0, actor=Actor.user()
    )
    point = s.points.add_user_point(
        "Self-consistency voting for multi-hop questions",
        hypothesis="Voting over 5 samples improves exact match by 2 points on HotpotQA.",
        method="Sample 5 chains, majority-vote the answer, compare with greedy decoding.",
        dataset="HotpotQA",
    )
    panel = ["demo:gpt-demo-1", "demo:claude-demo-1", "demo:deepseek-demo-1"]
    models = {"novelty_critic": "demo:claude-demo-1", "judge": panel}
    job = s.jobs.create("verify", {"ids": [point.id], "models": models}, actor=Actor.user())
    params = VerifyParams(job_id=job.id, point_ids=[point.id], models=models)
    result = await verify_pipeline(AutoAnswerJobContext(s, job.id), s, params)
    assert result.outcome == "done"
    charged = [e.data for e in workspace.events.iter_events(0) if e.type == EVENT_CHARGED]
    by_role: dict[str, set[str]] = {}
    for c in charged:
        by_role.setdefault(c["role"], set()).add(c["model"])
    assert by_role["novelty_critic"] == {"demo:claude-demo-1"}
    assert "demo:deepseek-demo-1" in by_role["judge"] and "demo:qwen-demo-1" not in by_role["judge"]
    assert s.task_models == {}  # the shared bundle is untouched
