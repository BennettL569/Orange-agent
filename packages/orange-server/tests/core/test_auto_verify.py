"""``[points] verify_mode = "auto"``: which points the job host verifies by itself (unit level; the
end-to-end path with durable jobs is in ``tests/jobs/test_points_lifecycle_jobs.py``)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import pytest
from orange_core.events import Actor, Event
from orange_server.jobs.auto_verify import AutoVerifier, auto_queued_points, points_needing_verification


@dataclass
class _Job:
    kind: str
    state: str
    params: dict[str, Any] = field(default_factory=dict)


class _Jobs:
    def __init__(self, *jobs: _Job) -> None:
        self.jobs = list(jobs)

    def list(self) -> list[_Job]:
        return list(self.jobs)


class _Ow:
    def __init__(self, ow: Any, *jobs: _Job) -> None:
        self.points = ow.points
        self.jobs = _Jobs(*jobs)


def _event(pid: str, to: str, reason: str | None) -> Event:
    return Event.model_validate(
        {
            "seq": 1,
            "id": f"e-{pid}-{to}",
            "ts": "2026-12-04T10:00:00Z",
            "type": "point.transitioned",
            "actor": Actor.user().model_dump(mode="json"),
            "subject": pid,
            "data": {"from": "unverified", "to": to, "action": "request_verify", "reason": reason},
        }
    )


def test_only_points_queued_by_auto_mode_are_picked_up() -> None:
    events = [
        _event("P0001", "queued", "verify_mode_auto"),
        _event("P0002", "queued", None),  # queued by the user's "verify": that path starts its own job
        _event("P0003", "verifying", "verify_mode_auto"),
        _event("P0001", "queued", "verify_mode_auto"),
    ]
    assert auto_queued_points(events) == ["P0001"]


def test_points_needing_verification(ow: Any, ws_id: str) -> None:
    svc = ow.points
    waiting = svc.add_user_point("Waiting", actor=Actor.user()).id  # verify_mode = auto: queued
    paused = svc.add_user_point("Paused", actor=Actor.user()).id
    svc.pause(paused, "later", actor=Actor.user())
    taken = svc.add_user_point("Taken", actor=Actor.user()).id
    assert svc.get(waiting).status.value == "queued"

    verify = _Job("verify", "running", {"point_ids": [taken]})
    assert points_needing_verification(_Ow(ow, verify), [waiting, paused, taken, "P0999"]) == [waiting]
    # a finished verify job does not hold its points any more
    assert points_needing_verification(_Ow(ow, _Job("verify", "completed", {"point_ids": [taken]})), [taken]) == [taken]
    # an active exploration verifies the queue itself
    for state in ("pending", "running", "waiting_input", "paused", "orphaned"):
        assert points_needing_verification(_Ow(ow, _Job("explore", state)), [waiting]) == [], state
    assert points_needing_verification(_Ow(ow, _Job("explore", "completed")), [waiting]) == [waiting]
    # no job tracking (server without jobs): nothing is started
    no_jobs = _Ow(ow)
    no_jobs.jobs = None  # type: ignore[assignment]
    assert points_needing_verification(no_jobs, [waiting]) == []


class _Host:
    def __init__(self) -> None:
        self.shutting_down = False
        self.submitted: list[Any] = []

    def submit(self, coro: Any) -> None:
        self.submitted.append(coro)


def test_points_added_together_share_one_batch() -> None:
    host = _Host()
    verifier = AutoVerifier(host)
    verifier.on_events("w1", [_event("P0001", "queued", "verify_mode_auto")])
    verifier.on_events("w1", [_event("P0002", "queued", "verify_mode_auto"), _event("P0001", "queued", "verify_mode_auto")])
    verifier.on_events("w2", [_event("P0001", "queued", None)])
    assert len(host.submitted) == 1  # one pending batch for w1; w2 had nothing to verify
    assert verifier._pending == {"w1": ["P0001", "P0002"]}
    for coro in host.submitted:
        coro.close()
    host.shutting_down = True
    verifier.on_events("w3", [_event("P0005", "queued", "verify_mode_auto")])
    assert "w3" not in verifier._pending


@pytest.fixture(autouse=True)
def _auto_mode(api: Any, ws_id: str) -> None:
    """The server's default is ``verify_mode = "auto"``; make it explicit for these tests."""
    assert api.patch(f"/api/workspaces/{ws_id}/config", {"points": {"verify_mode": "auto"}}).status_code == 200
