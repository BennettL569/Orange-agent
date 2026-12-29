"""Venue assessment with durable jobs (plan D11a option C): ``POST …/points:assess`` and the fine
assessment the job host starts after a point is selected."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from typing import Any

import pytest
from orange_core.events import Actor
from orange_server.jobs import auto_assess

PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
GOOD = {
    d: {
        "value": 4,
        "evidence": ["doi:10.1/x"],
        "judges": [{"model": m, "family": f, "value": 4} for m, f in PANEL],
    }
    for d in "NSFVC"
}


@pytest.fixture(autouse=True)
def _short_debounce() -> Iterator[None]:
    auto_assess.set_debounce(0.1)
    yield
    auto_assess.set_debounce(None)


async def _until(predicate: Any, limit_s: float = 20.0) -> Any:
    for _ in range(int(limit_s / 0.05)):
        value = predicate()
        if value:
            return value
        await asyncio.sleep(0.05)
    raise AssertionError("condition not reached")


def _assess_jobs(server: Any, ws: str) -> list[Any]:
    return [j for j in server.ows(ws).jobs.list() if getattr(j.kind, "value", j.kind) == "assess"]


def _verified(ow: Any, title: str = "Self-consistency voting for multi-hop QA") -> str:
    svc = ow.points
    pid = svc.create_candidate(
        title=title,
        problem="Multi-hop QA is brittle.",
        hypothesis="Voting helps.",
        method="Vote over 5.",
        scores=GOOD,
    ).id
    svc.transition(pid, "enqueue")
    svc.transition(pid, "start_verify")
    svc.finish_verification(
        pid, "verified", evidence_type="reasoning", upgrade_experiment="Run it on 500 questions."
    )
    return pid


async def test_assess_route_plans_then_runs(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    ow = demo_server.ows(ws)
    pid = _verified(ow)
    fresh = ow.points.add_user_point("Not verified yet", actor=Actor.user()).id
    url = f"/api/workspaces/{ws}/points:assess"

    plan = await client.post(url, json={"ids": [pid, fresh, "P0999"], "targets": ["jcp"], "dry_run": True})
    assert plan.status_code == 200, plan.text
    assert plan.json() == {
        "point_ids": [pid],
        "skipped": {fresh: plan.json()["skipped"][fresh], "P0999": "not_found"},
        "targets": {pid: ["venue/jcp"]},
    }
    assert plan.json()["skipped"][fresh] in {"not_verified", "verifying"}
    assert _assess_jobs(demo_server, ws) == []

    unknown = await client.post(url, json={"ids": [pid], "targets": ["no-such-venue"]})
    assert unknown.status_code == 404 and unknown.json()["error"]["code"] == "venues.not_found"
    nothing = await client.post(url, json={"ids": ["P0999"]})
    assert nothing.status_code == 422 and nothing.json()["error"]["code"] == "points.nothing_to_assess"
    assert nothing.json()["error"]["details"]["skipped"] == {"P0999": "not_found"}

    started = await client.post(url, json={"ids": [pid], "targets": ["jcp"]})
    assert started.status_code == 202, started.text
    job = started.json()
    assert job["kind"] == "assess"
    assert job["params"] == {"point_ids": [pid], "targets": ["venue/jcp"], "trigger": "user"}
    await demo_server.wait_state(ws, job["id"], "completed", limit_s=30)
    point = (await client.get(f"/api/workspaces/{ws}/points/{pid}")).json()
    assert "venue/jcp" in {v["target_id"] for v in point["venue_fit"]}
    assert point["status"] == "verified"

    bad = await client.post(f"/api/workspaces/{ws}/jobs", json={"kind": "assess", "params": {}})
    assert bad.status_code == 422 and bad.json()["error"]["code"] == "jobs.invalid_params"


async def test_selecting_a_point_starts_its_fine_assessment(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    ow = demo_server.ows(ws)
    pid = _verified(ow)
    rev = ow.points.get(pid).revision
    r = await client.post(
        f"/api/workspaces/{ws}/points/{pid}/select",
        json={"revision": rev, "direction_confirmed": True, "primary_venue": "venue/jcp"},
    )
    assert r.status_code == 200, r.text
    assert r.json()["fine_assessment"] == {"target": "venue/jcp", "planned": True, "reason": None}
    jobs = await _until(lambda: _assess_jobs(demo_server, ws))
    assert len(jobs) == 1
    assert jobs[0].params == {"point_ids": [pid], "targets": ["venue/jcp"], "trigger": "selected"}
    # the delegation ledger names the automatic fine assessment, and the job has its contract
    assert jobs[0].delegation == {"via": "auto_assess"}
    assert [c["id"] for c in jobs[0].contract["acceptance_criteria"]] == ["venues_assessed", "within_budget"]
    await demo_server.wait_state(ws, jobs[0].id, "completed", limit_s=30)
    receipt = await _until(lambda: ow.jobs.get(jobs[0].id).receipt)  # recorded right after the end
    assert receipt["passed"], receipt
    point = ow.points.get(pid)
    verdict = next(v for v in point.venue_fit if v.target_id == "venue/jcp")
    assert len(verdict.judges) >= 3 and point.status.value == "selected"
    await asyncio.sleep(0.3)
    assert len(_assess_jobs(demo_server, ws)) == 1  # started once


async def test_no_fine_assessment_when_switched_off(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client = demo_server.client
    patched = await client.patch(f"/api/workspaces/{ws}/config", json={"venues": {"assess_on_select": False}})
    assert patched.status_code == 200, patched.text
    ow = demo_server.ows(ws)
    pid = _verified(ow)
    r = await client.post(
        f"/api/workspaces/{ws}/points/{pid}/select",
        json={"revision": ow.points.get(pid).revision, "direction_confirmed": True, "primary_venue": "jcp"},
    )
    assert r.json()["fine_assessment"]["reason"] == "disabled"
    await asyncio.sleep(0.5)
    assert _assess_jobs(demo_server, ws) == []


async def test_own_venue_and_tier_work_like_builtin_ones(demo_server: Any) -> None:
    """A venue and a tier class of the user, with a rating system of their own, as targets, in
    verification, in assess jobs, as a point's and a paper's venue and in a writing package."""
    ws = await demo_server.new_workspace()
    client = demo_server.client
    ow = demo_server.ows(ws)
    base = {
        "venue_type": "journal",
        "discipline": "cs",
        "scope": {"summary": {"en": "Multi-hop question answering and voting."}},
    }
    for pid, kind, extra in (
        ("venue/own-journal", "venue", {}),
        ("tier/school-a", "tier", {"systems": {"school_list": {"tier": "A"}}}),
    ):
        made = await client.put(
            f"/api/venues/profiles/{pid}",
            json={
                "layer": "workspace",
                "workspace": ws,
                "profile": {**base, "id": pid, "kind": kind, "name": {"en": pid}, **extra},
            },
        )
        assert made.status_code == 201, made.text
    targets = [{"id": "venue/own-journal", "priority": "primary"}, {"id": "tier/school-a", "priority": "secondary"}]
    patched = await client.patch(f"/api/workspaces/{ws}/config", json={"venues": {"targets": targets}})
    assert patched.status_code == 200, patched.text

    added = ow.points.add_user_point(
        "Voting over five reasoning chains improves multi-hop QA",
        venue="tier/school-a",
        hypothesis="Voting over five chains raises exact match on HotpotQA by two points.",
        method="Sample five chains and take the majority answer; compare with greedy decoding.",
        dataset="HotpotQA",
        actor=Actor.user(),
    )
    verify = await client.post(f"/api/workspaces/{ws}/points:verify", json={"ids": [added.id]})
    if verify.status_code == 202:  # otherwise it was queued and picked up by itself
        await demo_server.wait_state(ws, verify.json()["id"], "completed", limit_s=60)
    await _until(lambda: ow.points.get(added.id).venue_fit, 60.0)
    verdicts = {v.target_id: v for v in ow.points.get(added.id).venue_fit}
    assert "tier/school-a" in verdicts, verdicts
    assert {v.profile_layer for v in verdicts.values()} == {"workspace"}

    pid = _verified(ow)
    started = await client.post(
        f"/api/workspaces/{ws}/points:assess",
        json={"ids": [pid], "targets": ["venue/own-journal", "tier/school-a"]},
    )
    assert started.status_code == 202, started.text
    await demo_server.wait_state(ws, started.json()["id"], "completed", limit_s=60)
    point = ow.points.get(pid)
    assert {(v.target_id, v.profile_layer, v.confidence.value) for v in point.venue_fit} == {
        ("venue/own-journal", "workspace", "low"),
        ("tier/school-a", "workspace", "low"),
    }
    assert point.outdated_verdicts == []

    paper = ow.papers.create(title="A paper", venue="venue/own-journal")
    assert paper.venue == "venue/own-journal"
    packed = await client.post(f"/api/workspaces/{ws}/papers:pack", json={"points": [pid], "venue": "tier/school-a"})
    assert packed.status_code == 201, packed.text
    text = next(ow.root.glob("papers/packs/*/venue/requirements.md")).read_text(encoding="utf-8")
    assert "your own profile" in text and "scope" in text


async def test_demo_registry_tracks_new_and_edited_targets(demo_server: Any) -> None:
    from orange_core.venues.own import profile_digest
    from orange_server.jobs.runtime_select import job_services

    ws = await demo_server.new_workspace()
    client, ow = demo_server.client, demo_server.ows(ws)
    pid = _verified(ow)
    job_services(demo_server.state, ow).venues.load()
    ref = "venue/added"
    base = f"/api/workspaces/{ws}"
    revision = None
    for name in ("First", "Edited"):
        profile = {"id": ref, "kind": "venue", "name": name, "venue_type": "journal", "scope": {"summary": name}}
        body = {"layer": "workspace", "workspace": ws, "profile": profile, "expected_revision": revision}
        res = await client.put(f"/api/venues/profiles/{ref}", json=body)
        assert res.status_code in (200, 201), res.text
        revision = res.json()["revision"]
        if name == "First":
            targets = [{"id": ref, "priority": "primary"}]
            assert (await client.patch(base + "/config", json={"venues": {"targets": targets}})).status_code == 200
        started = await client.post(base + "/points:assess", json={"ids": [pid]})
        assert started.status_code == 202, started.text
        await demo_server.wait_state(ws, started.json()["id"], "completed", limit_s=30)
        point = ow.points.get(pid)
        assert [(v.target_id, v.profile_digest) for v in point.venue_fit] == [(ref, profile_digest(ow.venues.get(ref)))]
        assert point.outdated_verdicts == []


async def test_local_only_refuses_assess_before_job_exists(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    client, ow = demo_server.client, demo_server.ows(ws)
    pid = _verified(ow)
    res = await client.patch(f"/api/workspaces/{ws}/config", json={"privacy": {"local_models_only": True}})
    assert res.status_code == 200, res.text
    refused = await client.post(f"/api/workspaces/{ws}/points:assess", json={"ids": [pid]})
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "models.local_only"
    jobs = (await client.get(f"/api/workspaces/{ws}/jobs", params={"kind": "assess"})).json()["items"]
    assert jobs == []
