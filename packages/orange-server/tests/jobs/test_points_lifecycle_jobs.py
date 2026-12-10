"""Point lifecycle with durable jobs (p03): ``verify_mode = "auto"`` verifies points the user adds, and
re-scoring points of an older rubric (``POST …/points:rescore``, the ``rescore`` job)."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from orange_core.points.scoring import RUBRIC_VERSION
from orange_server.jobs import auto_verify

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
GOOD = {
    d: {"value": 3, "evidence": ["doi:10.1/x"], "judges": [{"model": m, "family": f, "value": 3} for m, f in PANEL]}
    for d in "NSFVC"
}


@pytest.fixture(autouse=True)
def _short_debounce() -> Iterator[None]:
    auto_verify.set_debounce(0.3)
    yield
    auto_verify.set_debounce(None)


async def _until(predicate: Any, limit_s: float = 20.0) -> Any:
    for _ in range(int(limit_s / 0.05)):
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


def _verify_jobs(server: Any, ws: str) -> list[Any]:
    return [j for j in server.ows(ws).jobs.list() if getattr(j.kind, "value", j.kind) == "verify"]


async def test_auto_mode_verifies_points_added_together_in_one_job(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    ids = []
    for idea in ("Sparse attention for protein folding", "Graph transformers for toxicity"):
        r = await client.post(f"/api/workspaces/{ws}/points", json={"idea": idea})
        assert r.status_code == 201, r.text
        assert r.json()["status"] == "queued"
        ids.append(r.json()["id"])
    jobs = await _until(lambda: _verify_jobs(demo_server, ws))
    assert len(jobs) == 1 and jobs[0].params["point_ids"] == ids
    assert "depth" not in jobs[0].params  # the project's [points] verify_depth
    await demo_server.wait_state(ws, jobs[0].id, "completed", limit_s=30)
    await asyncio.sleep(0.5)
    assert len(_verify_jobs(demo_server, ws)) == 1  # nothing started twice
    # delegation ledger + verification receipt of the automatic verification
    done = await demo_server.wait_job(ws, jobs[0].id, lambda j: j.get("receipt") is not None)
    assert done["delegation"] == {"via": "auto_verify"}
    assert done["created_by"] == {"kind": "system", "id": "auto_verify"}
    assert done["receipt"]["passed"] is True, done["receipt"]
    r = await client.get(f"/api/workspaces/{ws}/jobs", params={"via": "auto_verify"})
    assert [j["id"] for j in r.json()["items"]] == [jobs[0].id]
    r = await client.get(f"/api/workspaces/{ws}/jobs", params={"via": "chat"})
    assert r.json()["items"] == []


async def test_manual_mode_starts_no_verification(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    assert (await client.patch(f"/api/workspaces/{ws}/config", json={"points": {"verify_mode": "manual"}})).status_code == 200
    r = await client.post(f"/api/workspaces/{ws}/points", json={"idea": "Wait for me"})
    assert r.json()["status"] == "unverified"
    await asyncio.sleep(0.8)
    assert _verify_jobs(demo_server, ws) == []


async def test_rescore_dry_run_then_job(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    ow = demo_server.ows(ws)
    old = ow.points.create_candidate(
        title="Self-consistency voting for multi-hop QA",
        problem="Multi-hop QA is brittle.",
        hypothesis="Voting over 5 samples improves exact match by 2 points.",
        method="Sample 5 chains and majority-vote the answer.",
        scores=GOOD,
        rubric_version="rubric-0",
    ).id
    current = ow.points.create_candidate(title="Current", problem="p", hypothesis="h", scores=GOOD).id
    url = f"/api/workspaces/{ws}/points:rescore"

    plan = await client.post(url, json={"dry_run": True})
    assert plan.status_code == 200, plan.text
    body = plan.json()
    assert body["point_ids"] == [old] and body["skipped"] == {}
    assert set(body["estimate"]) == {"points", "judges", "amount", "per_point", "currency", "basis"}
    assert body["estimate"]["points"] == 1 and body["estimate"]["currency"] == "CNY"
    named = (await client.post(url, json={"ids": [old, current, "P0999"], "dry_run": True})).json()
    assert named["point_ids"] == [old] and named["skipped"] == {current: "current_rubric", "P0999": "not_found"}
    assert _rescore_jobs(demo_server, ws) == []  # a dry run starts nothing

    started = await client.post(url, json={})
    assert started.status_code == 202, started.text
    job = started.json()
    assert job["kind"] == "rescore" and job["params"] == {"point_ids": [old]}
    await demo_server.wait_state(ws, job["id"], "completed", limit_s=30)
    point = (await client.get(f"/api/workspaces/{ws}/points/{old}")).json()
    assert point["rubric_version"] == RUBRIC_VERSION and point["legacy_scores"] is False
    assert point["status"] == "candidate"  # only the scores changed

    nothing = await client.post(url, json={})
    assert nothing.status_code == 422
    assert nothing.json()["error"]["code"] == "points.nothing_to_rescore"

    # the generic job route takes the same kind (``ids`` is accepted for ``point_ids``)
    ow.points.record_scores(current, GOOD, rubric_version="rubric-0")
    generic = await client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "rescore", "params": {"ids": [current]}})
    assert generic.status_code == 202, generic.text
    assert generic.json()["params"] == {"point_ids": [current]}
    await demo_server.wait_state(ws, generic.json()["id"], "completed", limit_s=30)
    bad = await client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "rescore", "params": {}})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "jobs.invalid_params"


def _rescore_jobs(server: Any, ws: str) -> list[Any]:
    return [j for j in server.ows(ws).jobs.list() if getattr(j.kind, "value", j.kind) == "rescore"]


def test_rescore_estimate_with_an_unrouted_role_is_unknown_not_an_error() -> None:
    """A routing problem only makes the estimate unknown: here the judge panel resolves but the
    ``novelty_critic`` role is unset (the catalog price runs later, inside ``estimate_rescore``)."""
    from types import SimpleNamespace

    from orange_core.models.errors import RoleUnset
    from orange_server.routes.jobs import _rescore_estimate

    class _Services:
        catalog = SimpleNamespace(estimate_usd=lambda ref, input_tokens, output_tokens: 0.01)

        def judge_panel(self) -> list[str]:
            return ["openai:gpt-5", "anthropic:claude", "deepseek:v3"]

        def route(self, role: str) -> Any:
            raise RoleUnset(f"no model for {role}")

    budget = SimpleNamespace(charges=lambda: [], to_currency=lambda usd: usd * 7, currency="CNY")
    ow = SimpleNamespace(services=_Services(), budget=budget)
    estimate = _rescore_estimate(None, ow, 2)
    assert estimate["amount"] is None and estimate["per_point"] is None
    assert estimate["basis"] == {"judge": "catalog", "novelty_critic": "unknown"}
    assert estimate["points"] == 2 and estimate["judges"] == 3 and estimate["currency"] == "CNY"
