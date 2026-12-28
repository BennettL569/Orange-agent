"""Server cancel route (``POST /api/workspaces/{ws}/jobs/{jid}/cancel``) with real ``verify_pipeline``:
cancelling a verify job while paused by budget, while running, or while pending never leaves its
points stuck in ``queued`` — both when the job queued them itself and in the real CLI / web
sequence (``POST .../points/{pid}/verify`` then ``POST .../points:verify``). Points queued by
Orange itself stay ``queued``; points named by another live job are not touched."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest
from orange_core.config import VenueTarget
from orange_core.events import Actor
from orange_core.explore.contracts import VerifyParams
from orange_core.explore.pipelines import verify_pipeline
from orange_core.jobs import JobState
from orange_core.points import Action, PointStatus, revision_pending
from orange_core.runtime_api import AgentCall
from orange_server.jobs import auto_verify
from orange_server.jobs.workflows import set_pipeline_override

PANEL = (
    ("demo:gpt-demo-1", "gpt"),
    ("demo:claude-demo-1", "claude"),
    ("demo:deepseek-demo-1", "deepseek"),
)
GOOD_SCORES = {
    d: {
        "value": 3.5,
        "evidence": ["card"],
        "judges": [{"model": m, "family": f, "value": 3.5} for m, f in PANEL],
    }
    for d in ("N", "S", "F", "V", "C")
}
FAILED_REVIEWS = [
    {"model": "demo:gpt-demo-1", "family": "gpt", "passed": False, "rationale": "Assumes symmetry."},
    {"model": "demo:claude-demo-1", "family": "claude", "passed": False, "rationale": "Weak baseline."},
]


@pytest.fixture(autouse=True)
def _short_auto_verify_debounce() -> Any:
    auto_verify.set_debounce(60.0)  # prevent AutoVerifier racing explicit verify jobs in tests
    yield
    auto_verify.set_debounce(None)


def _configure_ws(ows: Any, *, verify_mode: str = "manual", depth: str = "quick") -> None:
    cfg = ows.workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id="tier/ccf-c-ai-ml-conf", priority="primary")]
    cfg.points.verify_mode = verify_mode
    cfg.points.verify_depth = depth
    cfg.points.revise_after_review = False
    ows.workspace.save_config(cfg)


def _make_candidate(ows: Any, title: str = "Sparse attention candidate") -> str:
    return ows.points.create_candidate(
        title=title,
        problem="Long context is slow.",
        hypothesis="Sparse attention improves speed by 2x.",
        method="Use block-sparse masks.",
        scores=GOOD_SCORES,
    ).id


def _make_rejected(ows: Any, title: str = "Rejected candidate") -> str:
    pid = _make_candidate(ows, title=title)
    ows.points.transition(pid, Action.ENQUEUE)
    ows.points.transition(pid, Action.START_VERIFY)
    ows.points.finish_verification(
        pid,
        "rejected",
        evidence_type="reasoning",
        scores=GOOD_SCORES,
        reasoning_reviews=FAILED_REVIEWS,
    )
    return pid


def _make_inconclusive(ows: Any, title: str = "Inconclusive candidate") -> str:
    pid = _make_candidate(ows, title=title)
    ows.points.transition(pid, Action.ENQUEUE)
    ows.points.transition(pid, Action.START_VERIFY)
    ows.points.finish_verification(
        pid,
        "inconclusive",
        evidence_type="reasoning",
        scores=GOOD_SCORES,
        reasoning_reviews=FAILED_REVIEWS,
    )
    return pid


def _make_stale_verified(
    ows: Any,
    title: str = "Verified stale candidate",
    stale_reasons: tuple[str, ...] = ("direction_changed", "point_edited"),
) -> str:
    pid = _make_candidate(ows, title=title)
    ows.points.transition(pid, Action.ENQUEUE)
    ows.points.transition(pid, Action.START_VERIFY)
    ows.points.finish_verification(
        pid,
        "verified",
        evidence_type="reasoning",
        scores=GOOD_SCORES,
        verdicts=[{"target_id": "tier/ccf-c-ai-ml-conf", "level": "meets"}],
        upgrade_experiment="3-seed HotpotQA run",
    )
    for reason in stale_reasons:
        ows.points.set_flag(pid, "stale", True, reason)
    return pid


CLI_HEADERS = {"X-Orange-Client": "cli"}


async def _cli_queue(demo_server: Any, ws: str, pid: str) -> dict[str, Any]:
    """Queue one point exactly as ``orange point verify`` / ``useBatchVerify`` does."""
    got = await demo_server.client.get(f"/api/workspaces/{ws}/points/{pid}", headers=CLI_HEADERS)
    assert got.status_code == 200, got.text
    rev = int(got.json().get("revision") or 0)
    resp = await demo_server.client.post(
        f"/api/workspaces/{ws}/points/{pid}/verify", json={"revision": rev}, headers=CLI_HEADERS
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


async def test_cancel_route_on_budget_paused_verify_job_restores_points(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="manual", depth="quick")

    cand_pid = await asyncio.to_thread(_make_candidate, ows)
    rej_pid = await asyncio.to_thread(_make_rejected, ows)
    # Also a verified+stale point whose stale flag & reasons must survive cancellation
    ver_pid = await asyncio.to_thread(_make_candidate, ows, "Verified stale candidate")
    await asyncio.to_thread(lambda: (
        ows.points.transition(ver_pid, Action.ENQUEUE),
        ows.points.transition(ver_pid, Action.START_VERIFY),
        ows.points.finish_verification(
            ver_pid,
            "verified",
            evidence_type="reasoning",
            scores=GOOD_SCORES,
            verdicts=[{"target_id": "tier/ccf-c-ai-ml-conf", "level": "meets"}],
            upgrade_experiment="3-seed HotpotQA run",
        ),
        ows.points.set_flag(ver_pid, "stale", True, "direction_changed"),
    ))
    ver_before = ows.points.get(ver_pid)

    # Zero project budget: verify_pipeline queues the point, begins verification, hits budget and pauses
    await asyncio.to_thread(lambda: ows.budget.set_limit("project", None, 0.0, actor=Actor.user()))

    for pid, body, expected_status in (
        (cand_pid, {"ids": [cand_pid]}, PointStatus.CANDIDATE),
        (rej_pid, {"ids": [rej_pid], "revise": True}, PointStatus.REJECTED),
        (ver_pid, {"ids": [ver_pid]}, PointStatus.VERIFIED),
    ):
        r = await demo_server.client.post(f"/api/workspaces/{ws}/points:verify", json=body)
        assert r.status_code == 202, r.text
        jid = r.json()["id"]
        paused = await demo_server.wait_state(ws, jid, "paused")
        assert paused["reason"] == "budget"
        # While paused (not cancelled), point remains queued
        assert ows.points.get(pid).status is PointStatus.QUEUED

        # Cancel through the HTTP cancel route
        cancelled = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["state"] == "cancelled"
        assert ows.points.get(pid).status is expected_status

    ver_after = ows.points.get(ver_pid)
    assert ver_after.flags.stale is True
    assert ver_after.flags.stale_reasons == ["direction_changed"]
    assert ver_after.venue_fit == ver_before.venue_fit
    assert ver_after.scores == ver_before.scores


async def test_cancel_route_while_verify_job_is_running_and_after_revision(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="manual", depth="standard")
    rej_pid = await asyncio.to_thread(_make_rejected, ows)

    entered_rev1 = asyncio.Event()
    release_rev1 = asyncio.Event()

    async def gated_verify(ctx: Any, services: Any, params: VerifyParams) -> Any:
        # Wrap the real runtime so we pause right after explorer.revise_card applies, while the job is running
        orig_runtime = services.runtime

        class _GatedRuntime:
            def describe(self) -> dict[str, Any]:
                return orig_runtime.describe()

            async def run(self, call: AgentCall[Any]) -> Any:
                if call.prompt_ref.startswith("novelty_critic.screen"):
                    entered_rev1.set()
                    await release_rev1.wait()
                return await orig_runtime.run(call)

        services = services.__class__(**{**services.__dict__, "runtime": _GatedRuntime()})
        return await verify_pipeline(ctx, services, params)

    set_pipeline_override("verify", gated_verify)
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": [rej_pid], "revise": True}
    )
    assert r.status_code == 202, r.text
    jid = r.json()["id"]

    await asyncio.wait_for(entered_rev1.wait(), timeout=15.0)
    # Job is actively running right after revision was applied
    assert ows.jobs.get(jid).state is JobState.RUNNING
    assert revision_pending(ows.points.get(rej_pid))

    cancel_resp = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert cancel_resp.status_code == 200, cancel_resp.text
    release_rev1.set()

    done = await demo_server.wait_state(ws, jid, "cancelled")
    assert done["state"] == "cancelled"

    point = ows.points.get(rej_pid)
    assert point.status is PointStatus.REJECTED
    assert len(point.revisions) == 1
    assert revision_pending(point)
    assert not point.flags.stale

    # Server list & detail expose revision_pending, and POST .../verify accepts recheck. The card has
    # failed reviews, but its revision was not scored yet: Verify is offered, not a second revision.
    detail_resp = await demo_server.client.get(f"/api/workspaces/{ws}/points/{rej_pid}")
    assert detail_resp.status_code == 200, detail_resp.text
    detail_body = detail_resp.json()
    assert detail_body["revision_pending"] is True
    assert detail_body["can_revise"] is False

    list_resp = await demo_server.client.get(f"/api/workspaces/{ws}/points")
    assert list_resp.status_code == 200, list_resp.text
    row = next(item for item in list_resp.json()["items"] if item["id"] == rej_pid)
    assert row["revision_pending"] is True

    requeue = await demo_server.client.post(
        f"/api/workspaces/{ws}/points/{rej_pid}/verify",
        json={"revision": detail_body["revision"]},
    )
    assert requeue.status_code == 200, requeue.text
    assert requeue.json()["status"] == "queued"


async def test_cancel_route_while_pending_and_already_queued_points_stay_queued(demo_server: Any) -> None:
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="auto", depth="quick")

    # Fill the single job slot so the verify job stays pending
    demo_server.state.app_config.jobs.max_running = 1
    blocker_entered = asyncio.Event()
    blocker_release = asyncio.Event()

    async def blocking_scan(ctx: Any, services: Any, params: Any) -> dict[str, Any]:
        blocker_entered.set()
        await blocker_release.wait()
        return {"outcome": "done"}

    set_pipeline_override("scan", blocking_scan)
    r_scan = await demo_server.client.post(f"/api/workspaces/{ws}/direction/scan", json={})
    assert r_scan.status_code == 202, r_scan.text
    scan_jid = r_scan.json()["id"]
    await asyncio.wait_for(blocker_entered.wait(), timeout=10.0)

    # One point already queued by verify_mode = auto; one candidate not queued yet
    auto_pid = await asyncio.to_thread(
        lambda: ows.points.add_user_point("Auto point", hypothesis="h", method="m").id
    )
    cand_pid = await asyncio.to_thread(_make_candidate, ows)
    assert ows.points.get(auto_pid).status is PointStatus.QUEUED
    assert ows.points.get(cand_pid).status is PointStatus.CANDIDATE

    r_verify = await demo_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": [auto_pid, cand_pid]}
    )
    assert r_verify.status_code == 202, r_verify.text
    verify_jid = r_verify.json()["id"]
    # Wait until the verify job is queued for the capacity slot while still pending
    await demo_server.wait_job(ws, verify_jid, lambda j: j["state"] == "pending" and j.get("queued") is True)

    cancelled = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{verify_jid}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled"
    assert ows.points.get(auto_pid).status is PointStatus.QUEUED
    assert ows.points.get(cand_pid).status is PointStatus.CANDIDATE

    blocker_release.set()
    await demo_server.wait_state(ws, scan_jid, "completed")


async def test_cancel_route_preserves_already_queued_and_releases_job_queued_in_same_batch(
    demo_server: Any,
) -> None:
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="auto", depth="quick")

    auto_pid = await asyncio.to_thread(
        lambda: ows.points.add_user_point(
            "Auto-queued point", hypothesis="h", method="m", dataset="HotpotQA"
        ).id
    )
    cand_pid = await asyncio.to_thread(_make_candidate, ows)
    assert ows.points.get(auto_pid).status is PointStatus.QUEUED
    assert ows.points.get(cand_pid).status is PointStatus.CANDIDATE

    # Exhaust budget on cand_pid after auto_pid would pause, OR exhaust project budget immediately
    # after both points were processed: put cand_pid first so it gets queued & pauses on budget
    await asyncio.to_thread(lambda: ows.budget.set_limit("project", None, 0.0, actor=Actor.user()))
    r = await demo_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": [cand_pid, auto_pid]}
    )
    assert r.status_code == 202, r.text
    jid = r.json()["id"]
    paused = await demo_server.wait_state(ws, jid, "paused")
    assert paused["reason"] == "budget"
    assert ows.points.get(cand_pid).status is PointStatus.QUEUED
    assert ows.points.get(auto_pid).status is PointStatus.QUEUED

    cancelled = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled"
    # cand_pid was queued by this job -> returns to candidate; auto_pid was already queued -> stays queued
    assert ows.points.get(cand_pid).status is PointStatus.CANDIDATE
    assert ows.points.get(auto_pid).status is PointStatus.QUEUED


async def test_cli_sequence_cancel_while_paused_by_budget_restores_points(demo_server: Any) -> None:
    """Real CLI/web sequence (``POST /points/{pid}/verify`` then ``POST /points:verify``) cancelled
    after pausing on budget restores candidate, inconclusive, and stale verified points."""
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="manual", depth="quick")

    cand_pid = await asyncio.to_thread(_make_candidate, ows)
    inc_pid = await asyncio.to_thread(_make_inconclusive, ows)
    ver_pid = await asyncio.to_thread(_make_stale_verified, ows)
    before = {pid: ows.points.get(pid) for pid in (cand_pid, inc_pid, ver_pid)}

    await asyncio.to_thread(lambda: ows.budget.set_limit("project", None, 0.0, actor=Actor.user()))

    for pid, expected_status in (
        (cand_pid, PointStatus.CANDIDATE),
        (inc_pid, PointStatus.INCONCLUSIVE),
        (ver_pid, PointStatus.VERIFIED),
    ):
        queued = await _cli_queue(demo_server, ws, pid)
        assert queued["status"] == "queued"
        assert ows.points.get(pid).flags.stale is False

        r = await demo_server.client.post(
            f"/api/workspaces/{ws}/points:verify", json={"ids": [pid]}, headers=CLI_HEADERS
        )
        assert r.status_code == 202, r.text
        jid = r.json()["id"]
        paused = await demo_server.wait_state(ws, jid, "paused")
        assert paused["reason"] == "budget"
        assert ows.points.get(pid).status is PointStatus.QUEUED

        cancelled = await demo_server.client.post(
            f"/api/workspaces/{ws}/jobs/{jid}/cancel", headers=CLI_HEADERS
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["state"] == "cancelled"

        after = ows.points.get(pid)
        assert after.status is expected_status
        assert after.scores == before[pid].scores
        assert after.venue_fit == before[pid].venue_fit
        assert after.reasoning_reviews == before[pid].reasoning_reviews
        assert after.conclusion == before[pid].conclusion
        assert after.flags.stale is before[pid].flags.stale
        assert after.flags.stale_reasons == before[pid].flags.stale_reasons


async def test_cli_sequence_cancel_while_pending_restores_points(demo_server: Any) -> None:
    """Real CLI/web sequence cancelled while the verify job is still ``pending`` restores candidate,
    inconclusive, and stale verified points (with their stale reasons intact)."""
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="manual", depth="quick")

    demo_server.state.app_config.jobs.max_running = 1
    blocker_entered = asyncio.Event()
    blocker_release = asyncio.Event()

    async def blocking_scan(ctx: Any, services: Any, params: Any) -> dict[str, Any]:
        blocker_entered.set()
        await blocker_release.wait()
        return {"outcome": "done"}

    set_pipeline_override("scan", blocking_scan)
    r_scan = await demo_server.client.post(f"/api/workspaces/{ws}/direction/scan", json={})
    assert r_scan.status_code == 202, r_scan.text
    scan_jid = r_scan.json()["id"]
    await asyncio.wait_for(blocker_entered.wait(), timeout=10.0)

    cand_pid = await asyncio.to_thread(_make_candidate, ows)
    inc_pid = await asyncio.to_thread(_make_inconclusive, ows)
    ver_pid = await asyncio.to_thread(_make_stale_verified, ows)
    before = {pid: ows.points.get(pid) for pid in (cand_pid, inc_pid, ver_pid)}

    for pid in (cand_pid, inc_pid, ver_pid):
        queued = await _cli_queue(demo_server, ws, pid)
        assert queued["status"] == "queued"

    r_verify = await demo_server.client.post(
        f"/api/workspaces/{ws}/points:verify",
        json={"ids": [cand_pid, inc_pid, ver_pid]},
        headers=CLI_HEADERS,
    )
    assert r_verify.status_code == 202, r_verify.text
    verify_jid = r_verify.json()["id"]
    await demo_server.wait_job(ws, verify_jid, lambda j: j["state"] == "pending" and j.get("queued") is True)

    cancelled = await demo_server.client.post(
        f"/api/workspaces/{ws}/jobs/{verify_jid}/cancel", headers=CLI_HEADERS
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled"

    for pid, expected_status in (
        (cand_pid, PointStatus.CANDIDATE),
        (inc_pid, PointStatus.INCONCLUSIVE),
        (ver_pid, PointStatus.VERIFIED),
    ):
        after = ows.points.get(pid)
        assert after.status is expected_status
        assert after.scores == before[pid].scores
        assert after.venue_fit == before[pid].venue_fit
        assert after.reasoning_reviews == before[pid].reasoning_reviews
        assert after.conclusion == before[pid].conclusion
        assert after.flags.stale is before[pid].flags.stale
        assert after.flags.stale_reasons == before[pid].flags.stale_reasons

    blocker_release.set()
    await demo_server.wait_state(ws, scan_jid, "completed")


async def test_cli_sequence_cancel_while_running_restores_points(demo_server: Any) -> None:
    """Real CLI/web sequence cancelled while the verify job is actively ``running`` restores
    candidate, inconclusive, and stale verified points."""
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="manual", depth="quick")

    cand_pid = await asyncio.to_thread(_make_candidate, ows)
    inc_pid = await asyncio.to_thread(_make_inconclusive, ows)
    ver_pid = await asyncio.to_thread(_make_stale_verified, ows)
    before = {pid: ows.points.get(pid) for pid in (cand_pid, inc_pid, ver_pid)}

    gate: dict[str, asyncio.Event] = {}

    async def gated_verify(ctx: Any, services: Any, params: VerifyParams) -> Any:
        orig_runtime = services.runtime

        class _GatedRuntime:
            def describe(self) -> dict[str, Any]:
                return orig_runtime.describe()

            async def run(self, call: AgentCall[Any]) -> Any:
                if call.prompt_ref.startswith("novelty_critic.screen"):
                    gate["entered"].set()
                    await gate["release"].wait()
                return await orig_runtime.run(call)

        services = services.__class__(**{**services.__dict__, "runtime": _GatedRuntime()})
        return await verify_pipeline(ctx, services, params)

    set_pipeline_override("verify", gated_verify)

    for pid, expected_status in (
        (cand_pid, PointStatus.CANDIDATE),
        (inc_pid, PointStatus.INCONCLUSIVE),
        (ver_pid, PointStatus.VERIFIED),
    ):
        gate["entered"] = asyncio.Event()
        gate["release"] = asyncio.Event()

        queued = await _cli_queue(demo_server, ws, pid)
        assert queued["status"] == "queued"

        r = await demo_server.client.post(
            f"/api/workspaces/{ws}/points:verify", json={"ids": [pid]}, headers=CLI_HEADERS
        )
        assert r.status_code == 202, r.text
        jid = r.json()["id"]

        await asyncio.wait_for(gate["entered"].wait(), timeout=15.0)
        assert ows.jobs.get(jid).state is JobState.RUNNING
        assert ows.points.get(pid).status is PointStatus.VERIFYING

        cancel_resp = await demo_server.client.post(
            f"/api/workspaces/{ws}/jobs/{jid}/cancel", headers=CLI_HEADERS
        )
        assert cancel_resp.status_code == 200, cancel_resp.text
        gate["release"].set()

        done = await demo_server.wait_state(ws, jid, "cancelled")
        assert done["state"] == "cancelled"

        after = ows.points.get(pid)
        assert after.status is expected_status
        assert after.scores == before[pid].scores
        assert after.venue_fit == before[pid].venue_fit
        assert after.reasoning_reviews == before[pid].reasoning_reviews
        assert after.conclusion == before[pid].conclusion
        assert after.flags.stale is before[pid].flags.stale
        assert after.flags.stale_reasons == before[pid].flags.stale_reasons


async def test_cli_sequence_points_queued_by_orange_stay_queued_on_cancel(demo_server: Any) -> None:
    """Points queued by Orange itself (``verify_mode = auto``, an exploration, another job) stay
    ``queued`` even when the CLI-like sequence names them in a verify job that is then cancelled."""
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="auto", depth="quick")

    demo_server.state.app_config.jobs.max_running = 1
    blocker_entered = asyncio.Event()
    blocker_release = asyncio.Event()

    async def blocking_scan(ctx: Any, services: Any, params: Any) -> dict[str, Any]:
        blocker_entered.set()
        await blocker_release.wait()
        return {"outcome": "done"}

    set_pipeline_override("scan", blocking_scan)
    r_scan = await demo_server.client.post(f"/api/workspaces/{ws}/direction/scan", json={})
    assert r_scan.status_code == 202, r_scan.text
    scan_jid = r_scan.json()["id"]
    await asyncio.wait_for(blocker_entered.wait(), timeout=10.0)

    # 1. verify_mode = auto
    auto_pid = await asyncio.to_thread(
        lambda: ows.points.add_user_point("Auto point", hypothesis="h", method="m").id
    )
    # 2. exploration selection
    explore_pid = await asyncio.to_thread(_make_candidate, ows, "Exploration-queued point")
    await asyncio.to_thread(
        lambda: ows.points.transition(
            explore_pid, Action.ENQUEUE, actor=Actor.system("explore"), reason="selected"
        )
    )
    # 3. another verify job (already ended)
    other_job_pid = await asyncio.to_thread(_make_candidate, ows, "Other-job-queued point")

    def _queue_by_other_job() -> None:
        other = ows.jobs.create("verify", {"point_ids": [other_job_pid]}, actor=Actor.user("cli"))
        ows.points.request_verification(
            other_job_pid,
            actor=Actor.system("verify"),
            reason="verify_job",
            idem=f"{other.id}:a0:v0:request",
        )
        ows.jobs.set_state(other.id, JobState.FAILED, reason="transient", actor=Actor.system("explore"))

    await asyncio.to_thread(_queue_by_other_job)

    all_pids = [auto_pid, explore_pid, other_job_pid]
    for pid in all_pids:
        # CLI calls POST /points/{pid}/verify first — a no-op on already-queued points
        resp = await _cli_queue(demo_server, ws, pid)
        assert resp["status"] == "queued"

    r_verify = await demo_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": all_pids}, headers=CLI_HEADERS
    )
    assert r_verify.status_code == 202, r_verify.text
    verify_jid = r_verify.json()["id"]
    await demo_server.wait_job(ws, verify_jid, lambda j: j["state"] == "pending" and j.get("queued") is True)

    cancelled = await demo_server.client.post(
        f"/api/workspaces/{ws}/jobs/{verify_jid}/cancel", headers=CLI_HEADERS
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["state"] == "cancelled"
    for pid in all_pids:
        assert ows.points.get(pid).status is PointStatus.QUEUED

    blocker_release.set()
    await demo_server.wait_state(ws, scan_jid, "completed")


async def test_cli_sequence_second_live_job_naming_same_point_keeps_it_queued(
    demo_server: Any,
) -> None:
    """When two live verify jobs name the same user-queued points, cancelling the first leaves those
    points untouched; cancelling the second too returns them to their pre-user-request status."""
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="manual", depth="quick")

    demo_server.state.app_config.jobs.max_running = 1
    blocker_entered = asyncio.Event()
    blocker_release = asyncio.Event()

    async def blocking_scan(ctx: Any, services: Any, params: Any) -> dict[str, Any]:
        blocker_entered.set()
        await blocker_release.wait()
        return {"outcome": "done"}

    set_pipeline_override("scan", blocking_scan)
    r_scan = await demo_server.client.post(f"/api/workspaces/{ws}/direction/scan", json={})
    assert r_scan.status_code == 202, r_scan.text
    scan_jid = r_scan.json()["id"]
    await asyncio.wait_for(blocker_entered.wait(), timeout=10.0)

    cand_pid = await asyncio.to_thread(_make_candidate, ows)
    ver_pid = await asyncio.to_thread(_make_stale_verified, ows)
    ver_before = ows.points.get(ver_pid)

    await _cli_queue(demo_server, ws, cand_pid)
    await _cli_queue(demo_server, ws, ver_pid)
    rev_cand = ows.points.get(cand_pid).revision
    rev_ver = ows.points.get(ver_pid).revision

    r1 = await demo_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": [cand_pid, ver_pid]}, headers=CLI_HEADERS
    )
    assert r1.status_code == 202, r1.text
    j1 = r1.json()["id"]
    r2 = await demo_server.client.post(
        f"/api/workspaces/{ws}/points:verify", json={"ids": [cand_pid, ver_pid]}, headers=CLI_HEADERS
    )
    assert r2.status_code == 202, r2.text
    j2 = r2.json()["id"]
    await demo_server.wait_job(ws, j1, lambda j: j["state"] == "pending" and j.get("queued") is True)
    await demo_server.wait_job(ws, j2, lambda j: j["state"] == "pending" and j.get("queued") is True)

    # Cancel J1 while J2 is still live -> neither point is touched
    c1 = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{j1}/cancel", headers=CLI_HEADERS)
    assert c1.status_code == 200, c1.text
    assert c1.json()["state"] == "cancelled"
    assert ows.points.get(cand_pid).status is PointStatus.QUEUED
    assert ows.points.get(cand_pid).revision == rev_cand
    assert ows.points.get(ver_pid).status is PointStatus.QUEUED
    assert ows.points.get(ver_pid).revision == rev_ver

    # Cancel J2 too -> no live job names them anymore, so both return to pre-user-request state
    c2 = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{j2}/cancel", headers=CLI_HEADERS)
    assert c2.status_code == 200, c2.text
    assert c2.json()["state"] == "cancelled"
    assert ows.points.get(cand_pid).status is PointStatus.CANDIDATE
    ver_after = ows.points.get(ver_pid)
    assert ver_after.status is PointStatus.VERIFIED
    assert ver_after.flags.stale is True
    assert ver_after.flags.stale_reasons == ver_before.flags.stale_reasons

    blocker_release.set()
    await demo_server.wait_state(ws, scan_jid, "completed")


async def test_cancel_racing_budget_pause_cancels_job_and_releases_point(demo_server: Any) -> None:
    """When cancel arrives cooperatively while a running verify job is finalizing a budget pause
    (before ``verify:paused`` writes ``JobState.PAUSED``), ``run_job.finish()`` must honour the
    pending cancel instead of leaving ``state=paused``, ``control=cancel``, and point ``queued``."""
    ws = await demo_server.new_workspace()
    ows = demo_server.ows(ws)
    _configure_ws(ows, verify_mode="manual", depth="quick")
    pid = await asyncio.to_thread(_make_candidate, ows, "Cancel-vs-budget-pause candidate")
    await asyncio.to_thread(lambda: ows.budget.set_limit("project", None, 0.0, actor=Actor.user()))

    pausing_entered = asyncio.Event()
    pausing_release = asyncio.Event()

    async def gated_pause_verify(ctx: Any, services: Any, params: VerifyParams) -> Any:
        class _GatedCtx:
            def __getattr__(self, name: str) -> Any:
                return getattr(ctx, name)

            async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
                if name == "verify:paused":
                    # Pipeline caught BudgetExceeded and is about to write JobState.PAUSED while
                    # the job is still RUNNING and has no checkpoint left.
                    pausing_entered.set()
                    await pausing_release.wait()
                return await ctx.step(name, fn, *args, **kwargs)

        return await verify_pipeline(_GatedCtx(), services, params)

    set_pipeline_override("verify", gated_pause_verify)
    r = await demo_server.client.post(f"/api/workspaces/{ws}/points:verify", json={"ids": [pid]})
    assert r.status_code == 202, r.text
    jid = r.json()["id"]

    await asyncio.wait_for(pausing_entered.wait(), timeout=15.0)
    assert ows.jobs.get(jid).state is JobState.RUNNING
    assert ows.points.get(pid).status is PointStatus.QUEUED

    # Cancel arrives while the job is still RUNNING -> route returns cooperatively (control=cancel)
    cancel_resp = await demo_server.client.post(f"/api/workspaces/{ws}/jobs/{jid}/cancel")
    assert cancel_resp.status_code == 200, cancel_resp.text
    assert cancel_resp.json()["state"] == "running"
    assert cancel_resp.json()["control"] == "cancel"

    # Let verify:paused write PAUSED and verify_pipeline return paused to run_job.finish()
    pausing_release.set()

    done = await demo_server.wait_state(ws, jid, "cancelled")
    assert done["state"] == "cancelled"
    assert ows.jobs.get(jid).state is JobState.CANCELLED
    assert ows.points.get(pid).status is PointStatus.CANDIDATE


async def test_pre_change_cancelled_verify_replay_releases_queued_points(
    server_factory: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A pre-change verify run cancelled between two points (recorded without ``verify_stage_cancel``
    and whose recorded ``verify:cancelled`` step left the job terminal without releasing the queue)
    must replay deterministically and still release its remaining queued point in ``run_job.finish``."""
    from dbos import DBOS
    from orange_core.explore import pipelines as core_pipelines

    orig_settings = core_pipelines._verification_settings
    orig_release = core_pipelines._release_verify_queue
    p2_cancelled = asyncio.Event()

    async def fake_assess(s_arg: Any, payload: dict[str, Any]) -> dict[str, Any]:
        version = s_arg.venues.get(payload["target"]).profile_version
        return {"verdict": {"target_id": payload["target"], "level": "meets", "profile_version": version}}

    monkeypatch.setattr(core_pipelines, "_assess_venue", fake_assess)

    # Server 1: record an old-sequence cancelled run (no verify_stage_cancel, old _cancel_job does not
    # release the queue) and shut down after verify:cancelled commits, before run_job finishes.
    def old_settings(*args: Any, **kwargs: Any) -> dict[str, Any]:
        out = orig_settings(*args, **kwargs)
        out.pop("verify_stage_cancel", None)
        return out

    monkeypatch.setattr(core_pipelines, "_verification_settings", old_settings)
    monkeypatch.setattr(core_pipelines, "_release_verify_queue", lambda s, job_id: [])

    async def old_run_that_crashes_after_cancel(ctx: Any, services: Any, params: VerifyParams) -> Any:
        # Cancel after p1 finishes so the pre-existing checkpoint v1:control observes Control.CANCEL
        orig_step = ctx.step

        class _CancelAfterFirst:
            def __getattr__(self, name: str) -> Any:
                return getattr(ctx, name)

            async def step(self, name: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
                res = await orig_step(name, fn, *args, **kwargs)
                if name.endswith(":finish") and name.startswith("v0:"):
                    services.jobs.request_control(params.job_id, "cancel", actor=Actor.user())
                return res

        result = await verify_pipeline(_CancelAfterFirst(), services, params)
        p2_cancelled.set()
        await asyncio.Event().wait()  # server shuts down before run_job.finish() runs
        return result

    set_pipeline_override("verify", old_run_that_crashes_after_cancel)

    async with server_factory.serve(demo=True) as server1:
        ws = await server1.new_workspace()
        ows = server1.ows(ws)
        _configure_ws(ows, verify_mode="manual", depth="quick")
        p1 = await asyncio.to_thread(_make_candidate, ows, "First verified before cancel")
        p2 = await asyncio.to_thread(_make_candidate, ows, "Second still queued on old cancel")
        await _cli_queue(server1, ws, p1)
        await _cli_queue(server1, ws, p2)

        r = await server1.client.post(
            f"/api/workspaces/{ws}/points:verify", json={"ids": [p1, p2]}, headers=CLI_HEADERS
        )
        assert r.status_code == 202, r.text
        jid = r.json()["id"]
        await asyncio.wait_for(p2_cancelled.wait(), timeout=20.0)
        # Old recorded _cancel_job already wrote terminal CANCELLED, leaving p2 stuck in QUEUED
        assert ows.jobs.get(jid).state is JobState.CANCELLED
        p1_finished_status = ows.points.get(p1).status
        assert p1_finished_status not in (PointStatus.QUEUED, PointStatus.VERIFYING, PointStatus.CANDIDATE)
        assert ows.points.get(p2).status is PointStatus.QUEUED

    # Server 2: restore real code (real verify_pipeline, real _release_verify_queue) and recover
    set_pipeline_override("verify", None)
    monkeypatch.setattr(core_pipelines, "_verification_settings", orig_settings)
    monkeypatch.setattr(core_pipelines, "_release_verify_queue", orig_release)

    async with server_factory.serve(demo=True) as server2:
        # Wait for DBOS recovery to finish the workflow with SUCCESS
        wf_id = f"{ws}:{jid}:1"
        for _ in range(300):
            found = await DBOS.list_workflows_async(workflow_id_prefix=wf_id, load_input=False)
            if found and str(found[0].status) == "SUCCESS":
                break
            await asyncio.sleep(0.05)
        else:
            raise AssertionError("timeout waiting for recovered workflow to finish")

        job = await server2.job(ws, jid)
        assert job["state"] == "cancelled"
        ows2 = server2.ows(ws)
        assert ows2.points.get(p1).status is p1_finished_status
        assert ows2.points.get(p2).status is PointStatus.CANDIDATE

