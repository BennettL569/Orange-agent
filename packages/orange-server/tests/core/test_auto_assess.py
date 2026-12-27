"""Fine assessment after selection (plan D11a option C) and re-assessment after experiment evidence is
recorded (design §7): which selects / recordings start an ``assess`` job (unit level; the end-to-end path
with durable jobs is in ``tests/jobs/test_assess_jobs.py`` and ``tests/jobs/test_evidence_e2e.py``)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from orange_core.config import VenueTarget
from orange_core.events import Actor, Event
from orange_server.jobs import auto_assess
from orange_server.jobs.auto_assess import (
    AutoAssessor,
    evidence_assessment_for,
    evidence_points,
    fine_assessment_for,
    selected_points,
)


def _event(pid: str, to: str) -> Event:
    return Event.model_validate(
        {
            "seq": 1,
            "id": f"e-{pid}-{to}",
            "ts": "2026-12-04T10:00:00Z",
            "type": "point.transitioned",
            "actor": Actor.user().model_dump(mode="json"),
            "subject": pid,
            "data": {"from": "verified", "to": to, "action": "select"},
        }
    )


PANEL = (("openai:gpt-5", "openai"), ("anthropic:claude", "anthropic"), ("deepseek:v3", "deepseek"))
GOOD = {
    d: {
        "value": 4,
        "evidence": ["doi:10.1/x"],
        "judges": [{"model": m, "family": f, "value": 4} for m, f in PANEL],
    }
    for d in "NSFVC"
}


def _verified(ow: Any, title: str = "Verified idea", scores: Any = GOOD) -> str:
    svc = ow.points
    pid = svc.add_user_point(title, actor=Actor.user()).id
    if svc.get(pid).status.value == "unverified":
        svc.transition(pid, "request_verify")
    svc.transition(pid, "start_verify")
    svc.finish_verification(pid, "verified", evidence_type="experiment")
    if scores:
        svc.record_scores(pid, scores)
    return pid


def test_selected_points() -> None:
    events = [_event("P0001", "selected"), _event("P0002", "in_progress"), _event("P0001", "selected")]
    assert selected_points(events) == ["P0001"]


def _evidence_event(pid: str, seq: int = 1) -> Event:
    return Event.model_validate(
        {
            "seq": seq,
            "id": f"e-ev-{pid}-{seq}",
            "ts": "2026-12-04T10:00:00Z",
            "type": "point.evidence_recorded",
            "actor": Actor.user().model_dump(mode="json"),
            "subject": pid,
            "data": {"evidence": {}},
        }
    )


def test_evidence_points() -> None:
    events = [_evidence_event("P0001"), _event("P0002", "selected"), _evidence_event("P0001", 2)]
    assert evidence_points(events) == ["P0001"]


class _Host:
    def __init__(self) -> None:
        self.shutting_down = False
        self.submitted: list[Any] = []

    def submit(self, coro: Any) -> None:
        self.submitted.append(coro)


def test_one_pending_start_per_point() -> None:
    host = _Host()
    assessor = AutoAssessor(host)
    assessor.on_events("w1", [_event("P0001", "selected")])
    assessor.on_events("w1", [_event("P0001", "selected"), _event("P0002", "selected")])
    assessor.on_events("w1", [_event("P0003", "verified")])
    assert len(host.submitted) == 2 and assessor._pending == {
        ("w1", "P0001", "selected"),
        ("w1", "P0002", "selected"),
    }
    # the same point may have a selected and an evidence start pending at once
    assessor.on_events("w1", [_evidence_event("P0001")])
    assert ("w1", "P0001", "evidence") in assessor._pending and len(host.submitted) == 3
    for coro in host.submitted:
        coro.close()
    host.shutting_down = True
    assessor.on_events("w2", [_event("P0009", "selected")])
    assert ("w2", "P0009", "selected") not in assessor._pending


def test_select_answers_what_happens_next(api: Any, ws_id: str, ow: Any) -> None:
    pid = _verified(ow)
    rev = ow.points.get(pid).revision
    r = api.post(
        f"/api/workspaces/{ws_id}/points/{pid}/select",
        {"revision": rev, "direction_confirmed": True, "primary_venue": "venue/jcp"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "selected" and body["primary_venue"] == "venue/jcp"
    # this test app runs without the job host: the assessment would be planned but cannot start here
    assert body["fine_assessment"] == {"target": "venue/jcp", "planned": False, "reason": "unavailable"}
    assert fine_assessment_for(ow, pid).planned

    other = _verified(ow, "Another idea")
    rev = ow.points.get(other).revision
    r = api.post(
        f"/api/workspaces/{ws_id}/points/{other}/select",
        {"revision": rev, "direction_confirmed": True, "primary_venue": "A journal Orange has no profile of"},
    )
    assert r.json()["fine_assessment"] == {"target": None, "planned": False, "reason": "venue_not_found"}

    # a tier primary target gets no automatic fine pass; nor does a point the job would skip
    tiered = _verified(ow, "A tiered idea")
    rev = ow.points.get(tiered).revision
    r = api.post(
        f"/api/workspaces/{ws_id}/points/{tiered}/select",
        {"revision": rev, "direction_confirmed": True, "primary_venue": "tier/ccf-b-ai-ml-conf"},
    )
    assert r.json()["fine_assessment"] == {
        "target": "tier/ccf-b-ai-ml-conf",
        "planned": False,
        "reason": "tier_target",
    }
    unscored = _verified(ow, "An unscored idea", scores=None)
    rev = ow.points.get(unscored).revision
    r = api.post(
        f"/api/workspaces/{ws_id}/points/{unscored}/select",
        {"revision": rev, "direction_confirmed": True, "primary_venue": "jcp"},
    )
    assert r.json()["fine_assessment"] == {"target": "venue/jcp", "planned": False, "reason": "not_scored"}


def test_assess_on_select_can_be_switched_off(api: Any, ws_id: str, ow: Any) -> None:
    r = api.patch(f"/api/workspaces/{ws_id}/config", {"venues": {"assess_on_select": False}})
    assert r.status_code == 200, r.text
    pid = _verified(ow)
    rev = ow.points.get(pid).revision
    r = api.post(
        f"/api/workspaces/{ws_id}/points/{pid}/select",
        {"revision": rev, "direction_confirmed": True, "primary_venue": "jcp"},
    )
    assert r.json()["fine_assessment"]["reason"] == "disabled"


# --- re-assessment after a recording (design §7, test 26) -------------------------------------------


class _RecordingHost:
    """A host whose submitted coroutines are run by the test; ``start_job`` is captured, not run."""

    def __init__(self, ow: Any) -> None:
        self.shutting_down = False
        self.submitted: list[Any] = []
        self.started: list[dict[str, Any]] = []
        self.state = SimpleNamespace(workspaces=SimpleNamespace(get=lambda _ws_id: ow))

    def submit(self, coro: Any) -> None:
        self.submitted.append(coro)


def _target_config(ow: Any, *, targets: list[str], on_select: bool = True) -> None:
    cfg = ow.workspace.config.model_copy(deep=True)
    cfg.venues.targets = [VenueTarget(id=t, priority="primary") for t in targets]
    cfg.venues.assess_on_select = on_select
    ow.workspace.save_config(cfg)


def _capture_start(host: _RecordingHost, monkeypatch: Any, on_start: Any = None) -> None:
    async def fake_start_job(state: Any, ows: Any, kind: str, params: dict[str, Any], **kw: Any) -> Any:
        host.started.append({"kind": kind, "params": params, **kw})
        if on_start is not None:
            on_start(len(host.started))
        return SimpleNamespace(id=f"J{len(host.started):04d}")

    monkeypatch.setattr("orange_server.jobs.runner.start_job", fake_start_job)


async def test_a_recording_starts_one_job_with_trigger_evidence(
    ow: Any, ws_id: str, monkeypatch: Any
) -> None:
    _target_config(ow, targets=["tier/ccf-b-ai-ml-conf"])
    pid = _verified(ow)
    host = _RecordingHost(ow)
    assessor = AutoAssessor(host)
    _capture_start(host, monkeypatch)
    auto_assess.set_debounce(0)
    try:
        assessor.on_events(ws_id, [_evidence_event(pid)])
        assessor.on_events(ws_id, [_evidence_event(pid)])  # deduplicated while pending
        assert len(host.submitted) == 1
        for coro in list(host.submitted):
            await coro
        assert len(host.started) == 1
        assert host.started[0]["kind"] == "assess"
        assert host.started[0]["params"] == {
            "point_ids": [pid],
            "targets": ["tier/ccf-b-ai-ml-conf"],
            "trigger": "evidence",
        }
        assert host.started[0]["delegation"] == {"via": "auto_assess"}
        assert evidence_assessment_for(ow, pid).planned
    finally:
        auto_assess.set_debounce(None)


async def test_no_evidence_job_when_switched_off(ow: Any, ws_id: str, monkeypatch: Any) -> None:
    _target_config(ow, targets=["tier/ccf-b-ai-ml-conf"], on_select=False)
    pid = _verified(ow)
    host = _RecordingHost(ow)
    assessor = AutoAssessor(host)
    _capture_start(host, monkeypatch)
    auto_assess.set_debounce(0)
    try:
        assessor.on_events(ws_id, [_evidence_event(pid)])
        for coro in list(host.submitted):
            await coro
        assert host.started == []
        assert evidence_assessment_for(ow, pid).reason == "disabled"
    finally:
        auto_assess.set_debounce(None)


async def test_no_evidence_job_without_targets(ow: Any, ws_id: str, monkeypatch: Any) -> None:
    _target_config(ow, targets=[])
    pid = _verified(ow)
    host = _RecordingHost(ow)
    assessor = AutoAssessor(host)
    _capture_start(host, monkeypatch)
    auto_assess.set_debounce(0)
    try:
        assessor.on_events(ws_id, [_evidence_event(pid)])
        for coro in list(host.submitted):
            await coro
        assert host.started == []
        assert evidence_assessment_for(ow, pid).reason == "no_targets"
    finally:
        auto_assess.set_debounce(None)


async def test_two_quick_recordings_both_start(ow: Any, ws_id: str, monkeypatch: Any) -> None:
    """The pending key is discarded right after the debounce, so a second recording arriving while the
    first job starts is not lost: both jobs run, and the stamp check (test 22) keeps the second's verdict."""
    _target_config(ow, targets=["tier/ccf-b-ai-ml-conf"])
    pid = _verified(ow)
    host = _RecordingHost(ow)
    assessor = AutoAssessor(host)

    def second_recording(n: int) -> None:
        if n == 1:
            assessor.on_events(ws_id, [_evidence_event(pid, seq=2)])

    _capture_start(host, monkeypatch, on_start=second_recording)
    auto_assess.set_debounce(0)
    try:
        assessor.on_events(ws_id, [_evidence_event(pid, seq=1)])
        assert len(host.submitted) == 1
        await host.submitted[0]
        assert len(host.submitted) == 2  # the second recording scheduled another start
        await host.submitted[1]
        assert len(host.started) == 2
        assert all(j["params"]["trigger"] == "evidence" for j in host.started)
    finally:
        auto_assess.set_debounce(None)
