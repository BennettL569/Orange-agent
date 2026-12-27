"""Acceptance (design §11, test 27): a point earns E from imported runs, is assessed again and can be
recommended; and the negative paths. Offline with the demo runtime.

The demo reviewer's level depends on a hash, so it is forced to "meets" here; the deterministic caps of
the venue assessment stay real."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orange_core.explore import demo
from orange_core.shared_types import RigorItem
from orange_server.jobs import auto_assess

TARGET = "tier/ccf-b-ai-ml-conf"
PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
GOOD = {
    d: {
        "value": 4,
        "evidence": ["doi:10.1/x"],
        "judges": [{"model": m, "family": f, "value": 4} for m, f in PANEL],
    }
    for d in "NSFVC"
}
ALL_PASSED = {item.value: True for item in RigorItem}


@pytest.fixture(autouse=True)
def _setup(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    real = demo._HANDLERS["venue_assessor.simulated_review"]

    def meets(call: Any) -> dict[str, Any]:
        return {**real(call), "level": "meets", "missing": []}

    monkeypatch.setitem(demo._HANDLERS, "venue_assessor.simulated_review", meets)
    auto_assess.set_debounce(0.1)
    yield
    auto_assess.set_debounce(None)


def _verified(ow: Any, title: str) -> str:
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
        pid,
        "verified",
        evidence_type="reasoning",
        reasoning_reviews=[
            {"model": f"{family}:m", "family": family, "passed": True} for family in ("openai", "anthropic")
        ],
        upgrade_experiment="Run it on 500 questions.",
    )
    return pid


def _runs(ow: Any, root: Path, pid: str, arm: str, values: list[float]) -> list[str]:
    out = []
    for seed, value in enumerate(values, start=1):
        src = root / f"{pid}-{arm}-{seed}"
        src.mkdir(parents=True)
        (src / "run.json").write_text(json.dumps({"exit_code": 0}), encoding="utf-8")
        (src / "metrics.jsonl").write_text(
            json.dumps({"name": "acc", "value": value, "seed": seed}) + "\n", encoding="utf-8"
        )
        (src / "stdout.log").write_text(f"{pid} {arm} seed {seed}\n", encoding="utf-8")
        out.append(str(ow.experiments.import_run(src, point_id=pid).run.id))
    return out


def _body(method: list[str], baseline: list[str], **over: Any) -> dict[str, Any]:
    return {
        "metric": "acc",
        "better": "higher",
        "method": method,
        "baseline": baseline,
        "rigor": ALL_PASSED,
        **over,
    }


def _assess_jobs(server: Any, ws: str) -> list[Any]:
    jobs = [j for j in server.ows(ws).jobs.list() if getattr(j.kind, "value", j.kind) == "assess"]
    return sorted(jobs, key=lambda j: j.id)


async def _evidence_job(server: Any, ws: str, count: int) -> None:
    """Wait until ``count`` assess jobs exist and all of them completed."""
    for _ in range(400):
        jobs = _assess_jobs(server, ws)
        if len(jobs) >= count:
            break
        await asyncio.sleep(0.05)
    jobs = _assess_jobs(server, ws)
    assert len(jobs) == count, [j.params for j in jobs]
    for job in jobs:
        await server.wait_state(ws, job.id, "completed", limit_s=30)


def _verdict(ow: Any, pid: str) -> Any:
    return next(v for v in ow.points.get(pid).venue_fit if v.target_id == TARGET)


async def _workspace(server: Any) -> tuple[str, Any]:
    ws = await server.new_workspace()
    patched = await server.client.patch(
        f"/api/workspaces/{ws}/config",
        json={"venues": {"targets": [{"id": TARGET, "priority": "primary"}]}},
    )
    assert patched.status_code == 200, patched.text
    return ws, server.ows(ws)


async def test_imported_runs_earn_e_and_can_be_recommended(demo_server: Any, tmp_path: Path) -> None:
    ws, ow = await _workspace(demo_server)
    client = demo_server.client
    pid = _verified(ow, "Self-consistency voting for multi-hop QA")

    started = await client.post(f"/api/workspaces/{ws}/points:assess", json={"ids": [pid], "targets": [TARGET]})
    assert started.status_code == 202, started.text
    await _evidence_job(demo_server, ws, 1)
    before = _verdict(ow, pid)
    assert before.level.value == "borderline"
    assert "evidence_missing" in {str(g.code) for g in before.record.threshold_gaps}

    method = _runs(ow, tmp_path, pid, "method", [0.90, 0.91, 0.92])
    baseline = _runs(ow, tmp_path, pid, "baseline", [0.80, 0.81, 0.82])
    r = await client.post(f"/api/workspaces/{ws}/points/{pid}/evidence", json=_body(method, baseline))
    assert r.status_code == 200, r.text
    assert r.json()["assessment"] == {"targets": [TARGET], "planned": True, "reason": None}
    assert r.json()["experiment_evidence"]["e_score"] == 3
    assert r.json()["evidence_type"] == "experiment"

    await _evidence_job(demo_server, ws, 2)
    assert _assess_jobs(demo_server, ws)[1].params["trigger"] == "evidence"
    after = _verdict(ow, pid)
    assert after.level.value == "meets", after.record.threshold_gaps
    point = ow.points.get(pid)
    assert point.conclusion.value.value == "recommend", point.conclusion

    voided = await client.post(
        f"/api/workspaces/{ws}/runs/{method[0]}/mark", json={"mark": "void", "reason": "bug"}
    )
    assert voided.status_code == 200, voided.text
    point = ow.points.get(pid)
    assert point.conclusion.reason_key == "points.reason.evidence_void"
    assert "E" not in {str(d) for d in point.scores}


async def test_an_unanswered_rigor_item_stays_borderline(demo_server: Any, tmp_path: Path) -> None:
    ws, ow = await _workspace(demo_server)
    client = demo_server.client
    pid = _verified(ow, "Unanswered checklist")
    method = _runs(ow, tmp_path, pid, "method", [0.90, 0.91, 0.92])
    baseline = _runs(ow, tmp_path, pid, "baseline", [0.80, 0.81, 0.82])
    rigor = dict(ALL_PASSED)
    rigor.pop(next(iter(rigor)))
    r = await client.post(
        f"/api/workspaces/{ws}/points/{pid}/evidence", json=_body(method, baseline, rigor=rigor)
    )
    assert r.status_code == 200, r.text
    await _evidence_job(demo_server, ws, 1)
    assert _verdict(ow, pid).level.value == "borderline"
    assert ow.points.get(pid).conclusion.value.value != "recommend"
    assert ow.points.get(pid).conclusion.reason_key == "points.reason.rigor_incomplete"


async def test_weak_refuted_and_foreign_runs(demo_server: Any, tmp_path: Path) -> None:
    ws, ow = await _workspace(demo_server)
    client = demo_server.client
    two = _verified(ow, "Two seeds only")
    overlap = _verified(ow, "Overlapping arms")
    worse = _verified(ow, "Worse than the baseline")
    cases = {
        two: ([0.90, 0.91], [0.80, 0.81], 2),
        overlap: ([0.80, 0.90, 0.85], [0.82, 0.79, 0.88], 2),
        worse: ([0.70, 0.71, 0.72], [0.80, 0.81, 0.82], 0),
    }
    named: dict[str, list[str]] = {}
    for pid, (m, b, expected) in cases.items():
        method = _runs(ow, tmp_path, pid, "method", m)
        baseline = _runs(ow, tmp_path, pid, "baseline", b)
        named[pid] = method
        r = await client.post(f"/api/workspaces/{ws}/points/{pid}/evidence", json=_body(method, baseline))
        assert r.status_code == 200, r.text
        assert r.json()["experiment_evidence"]["e_score"] == expected, pid
        assert r.json()["conclusion"]["value"] != "recommend"
    assert ow.points.get(worse).conclusion.reason_key == "points.reason.experiment_refutes"

    refused = await client.post(
        f"/api/workspaces/{ws}/points/{two}/evidence", json=_body(named[overlap], named[two])
    )
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "point.evidence_runs_refused"
    assert {r["reason"] for r in refused.json()["error"]["details"]["runs"]} == {"other_point"}
    await _evidence_job(demo_server, ws, 3)


async def test_the_preview_plans_for_the_point_after_the_recording(demo_server: Any, tmp_path: Path) -> None:
    ws, ow = await _workspace(demo_server)
    svc = ow.points
    pid = svc.create_candidate(
        title="Preview", problem="p", hypothesis="h", method="m", scores=GOOD
    ).id
    svc.transition(pid, "enqueue")
    svc.transition(pid, "start_verify")
    svc.finish_verification(pid, "inconclusive")
    good = _runs(ow, tmp_path, pid, "method", [0.9, 0.91, 0.92])
    bad = _runs(ow, tmp_path, pid, "baseline", [0.5, 0.51, 0.52])
    url = f"/api/workspaces/{ws}/points/{pid}/evidence"
    for method, baseline in ((bad, good), (good, bad)):  # refuted first (no assessment), then verified
        before = svc.get(pid).revision
        preview = (await demo_server.client.post(url, json=_body(method, baseline, dry_run=True))).json()
        assert preview["revision"] == before == svc.get(pid).revision
        r = await demo_server.client.post(url, json=_body(method, baseline, revision=preview["revision"]))
        assert r.status_code == 200, r.text
        assert r.json()["assessment"] == preview["assessment"]
        assert r.json()["status"] == preview["status"]["to"]
    stale = await demo_server.client.post(url, json=_body(good, bad, revision=preview["revision"]))
    assert stale.status_code == 409, stale.text
