"""Fine assessment after selection (plan D11a option C): which selects start an ``assess`` job (unit level;
the end-to-end path with durable jobs is in ``tests/jobs/test_assess_jobs.py``)."""

from __future__ import annotations

from typing import Any

from orange_core.events import Actor, Event
from orange_server.jobs.auto_assess import AutoAssessor, fine_assessment_for, selected_points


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


def _verified(ow: Any, title: str = "Verified idea") -> str:
    svc = ow.points
    pid = svc.add_user_point(title, actor=Actor.user()).id
    if svc.get(pid).status.value == "unverified":
        svc.transition(pid, "request_verify")
    svc.transition(pid, "start_verify")
    svc.finish_verification(pid, "verified", evidence_type="experiment")
    return pid


def test_selected_points() -> None:
    events = [_event("P0001", "selected"), _event("P0002", "in_progress"), _event("P0001", "selected")]
    assert selected_points(events) == ["P0001"]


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
    assert len(host.submitted) == 2 and assessor._pending == {("w1", "P0001"), ("w1", "P0002")}
    for coro in host.submitted:
        coro.close()
    host.shutting_down = True
    assessor.on_events("w2", [_event("P0009", "selected")])
    assert ("w2", "P0009") not in assessor._pending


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
