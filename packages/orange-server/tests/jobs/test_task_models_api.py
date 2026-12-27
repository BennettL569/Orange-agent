"""Task-level models (plan §5.7) through the job routes: stored on the job, handed to the pipeline,
and refused before a job exists when malformed or against the routing rules."""

from __future__ import annotations

from typing import Any

import pytest
from orange_core.config import AppConfig
from orange_core.explore.contracts import ScanResult, VerifyResult
from orange_server.jobs.workflows import set_pipeline_override

PANEL = ["openai:gpt-5.1", "anthropic:claude-opus-5-5", "deepseek:deepseek-v3.2"]
SEEN: dict[str, Any] = {}


async def verify_pipeline(ctx: Any, services: Any, params: Any) -> VerifyResult:
    SEEN["verify"] = params.models
    return VerifyResult(job_id=ctx.job_id, outcome="done")


async def scan_pipeline(ctx: Any, services: Any, params: Any) -> ScanResult:
    SEEN["scan"] = params.models
    return ScanResult(job_id=ctx.job_id, outcome="done")


async def paper_pipeline(ctx: Any, services: Any, params: Any) -> Any:
    SEEN[ctx.job_id] = params.models
    from orange_core.papers.writing_schemas import WriteResult

    return WriteResult(job_id=ctx.job_id, outcome="done", paper_id=params.paper_id)


@pytest.fixture(autouse=True)
def _routing(jobs_server: Any) -> None:
    SEEN.clear()
    jobs_server.state.app_config = AppConfig.model_validate(
        {"models": {"roles": {"writer": "deepseek:deepseek-v3.2", "reviewer": "anthropic:claude-opus-5-5"}}}
    )


async def test_verify_and_scan_routes_take_models(jobs_server: Any) -> None:
    set_pipeline_override("verify", verify_pipeline)
    set_pipeline_override("scan", scan_pipeline)
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/points:verify",
        json={"ids": ["P0001"], "models": {"novelty_critic": " openai:gpt-5.1 ", "judge": ", ".join(PANEL)}},
    )
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["params"]["models"] == {"judge": PANEL, "novelty_critic": "openai:gpt-5.1"}
    await jobs_server.wait_state(ws, job["id"], "completed")
    assert SEEN["verify"] == {"judge": PANEL, "novelty_critic": "openai:gpt-5.1"}

    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/direction/scan", json={"models": {"literature_scout": "zai:glm-5.3"}}
    )
    assert r.status_code == 202, r.text
    await jobs_server.wait_state(ws, r.json()["id"], "completed")
    assert SEEN["scan"] == {"literature_scout": "zai:glm-5.3"}

    r = await jobs_server.client.post(f"/api/workspaces/{ws}/direction/scan", json={})
    assert r.status_code == 202, r.text
    assert "models" not in r.json()["params"]


@pytest.mark.parametrize(
    ("models", "code"),
    [
        ({"critic": "openai:gpt-5.1"}, "jobs.invalid_params"),
        ({"explorer": "gpt-5.1"}, "jobs.invalid_params"),
        ({"explorer": ["openai:gpt-5.1", "zai:glm-5.3"]}, "jobs.invalid_params"),
        ({"judge": PANEL[:2]}, "models.panel_too_small"),
        ({"reviewer": "deepseek:deepseek-r2"}, "models.same_family"),
    ],
)
async def test_refused_models_create_no_job(jobs_server: Any, models: dict[str, Any], code: str) -> None:
    ws = await jobs_server.new_workspace()
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/jobs", json={"kind": "explore", "params": {"models": models}}
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == code
    jobs = (await jobs_server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"]
    assert jobs == []


async def test_paper_routes_take_models(jobs_server: Any) -> None:
    pytest.importorskip("orange_core.papers.writing")
    set_pipeline_override("write", paper_pipeline)
    ws = await jobs_server.new_workspace()
    point = jobs_server.ows(ws).points.add_user_point(
        "Graph transfer", hypothesis="It transfers.", method="GIN"
    )
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/papers", json={"title": "Graph transfer", "points": [point.id]}
    )
    assert r.status_code == 201, r.text
    pid = r.json()["id"]
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/write", json={"models": {"section_writer": "zai:glm-5.3"}}
    )
    assert r.status_code == 202, r.text
    job = r.json()
    assert job["params"]["models"] == {"section_writer": "zai:glm-5.3"}
    await jobs_server.wait_state(ws, job["id"], "completed", "failed")
    assert SEEN[job["id"]] == {"section_writer": "zai:glm-5.3"}
    # the review route validates the same way (a reviewer of the writer's family is refused)
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/papers/{pid}/review", json={"models": {"reviewer": "deepseek:deepseek-r2"}}
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "models.same_family"


async def test_unpriced_task_override_is_refused_before_creation(jobs_server: Any) -> None:
    ws = await jobs_server.new_workspace()
    jobs_server.state.app_config = AppConfig.model_validate({
        "providers": {"relay": {"kind": "openai-compatible", "base_url": "https://relay.invalid/v1"}},
    })
    r = await jobs_server.client.post(
        f"/api/workspaces/{ws}/points:verify",
        json={"ids": ["P0001"], "models": {"novelty_critic": "relay:foo-1"}},
    )
    assert r.status_code == 422, r.text
    assert r.json()["error"]["code"] == "budget.price_unknown"
    assert not (await jobs_server.client.get(f"/api/workspaces/{ws}/jobs")).json()["items"]
