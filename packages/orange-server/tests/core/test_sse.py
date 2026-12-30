"""SSE domain-event stream: replay, live delivery, resume, pings, other writers, disconnect."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orange_core.events import Actor
from orange_server import sse


@pytest.fixture(autouse=True)
def fast_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sse, "PING_INTERVAL_S", 0.2)
    monkeypatch.setattr(sse, "POLL_INTERVAL_S", 0.05)


class FrameReader:
    """Parses SSE frames from one streaming response (its line iterator can only be created once)."""

    def __init__(self, response: Any) -> None:
        self.lines = response.iter_lines()

    def read(self, count: int, *, timeout: float = 10.0, pings: int = 0) -> tuple[list[dict[str, Any]], int]:
        """Read until ``count`` data frames (and ``pings`` ping comments) arrived."""
        frames: list[dict[str, Any]] = []
        seen_pings = 0
        current: dict[str, Any] = {}
        deadline = time.monotonic() + timeout
        for line in self.lines:
            if time.monotonic() > deadline:
                raise AssertionError(f"timed out; got {frames}")
            if line == "":
                if "data" in current:
                    frames.append(current)
                current = {}
                if len(frames) >= count and seen_pings >= pings:
                    return frames, seen_pings
                continue
            if line.startswith(":"):
                if line.strip() == ": ping":
                    seen_pings += 1
                continue
            name, _, value = line.partition(":")
            current[name] = value[1:] if value.startswith(" ") else value
        raise AssertionError("stream ended")


def read_frames(reader: FrameReader, count: int, **kwargs: Any) -> tuple[list[dict[str, Any]], int]:
    return reader.read(count, **kwargs)


def events_url(ws_id: str, **params: Any) -> str:
    query = "&".join(f"{k}={v}" for k, v in params.items())
    return f"/api/workspaces/{ws_id}/events" + (f"?{query}" if query else "")


def test_format_frame_contains_type() -> None:
    from datetime import UTC, datetime

    from orange_core.events import Event

    event = Event(
        seq=7,
        id="evt_1",
        ts=datetime(2026, 1, 1, tzinfo=UTC),
        type="point.created",
        actor=Actor.user(),
        subject="P0001",
        data={"x": "a\nb"},
    )
    frame = sse.format_frame(event)
    lines = frame.split("\n")
    assert lines[0] == "id: 7" and lines[1] == "event: point.created"
    payload = json.loads(lines[2].removeprefix("data: "))
    assert payload["type"] == "point.created" and payload["seq"] == 7 and payload["data"]["x"] == "a\nb"
    assert frame.endswith("\n\n") and frame.count("\n") == 4


def test_replay_then_live(api: Any, client: TestClient, ws_id: str, ow: Any) -> None:
    api.post(f"/api/workspaces/{ws_id}/points", {"idea": "First"})
    last = ow.workspace.state.last_seq
    assert last >= 3
    with client.stream("GET", events_url(ws_id, since=0), headers=api.headers) as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")
        reader = FrameReader(response)
        replay, _ = read_frames(reader, last)
        ids = [int(f["id"]) for f in replay]
        assert ids == list(range(1, last + 1))  # contiguous from the start of the log
        assert replay[0]["event"] == "workspace.initialized"
        for frame in replay:
            payload = json.loads(frame["data"])
            assert payload["type"] == frame["event"] and payload["seq"] == int(frame["id"])
        # a live event committed by the domain layer (another thread)
        ow.points.add_user_point("Live idea", actor=Actor.user("web"))
        live, _ = read_frames(reader, 1)
        assert int(live[0]["id"]) == last + 1
        assert live[0]["event"] == "point.created"


def test_default_starts_at_the_end_and_resume_with_last_event_id(
    api: Any, client: TestClient, ws_id: str, ow: Any
) -> None:
    api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Before"})
    last = ow.workspace.state.last_seq
    with client.stream("GET", events_url(ws_id), headers=api.headers) as response:
        reader = FrameReader(response)
        ow.points.add_user_point("After", actor=Actor.user())
        frames, _ = read_frames(reader, 1)
        assert int(frames[0]["id"]) == last + 1
    # Last-Event-ID wins over ?since=
    with client.stream(
        "GET", events_url(ws_id, since=0), headers={**api.headers, "Last-Event-ID": "2"}
    ) as response:
        frames, _ = read_frames(FrameReader(response), 1)
        assert int(frames[0]["id"]) == 3


def test_pings_keep_the_connection_alive(api: Any, client: TestClient, ws_id: str) -> None:
    with client.stream("GET", events_url(ws_id), headers=api.headers) as response:
        _, pings = read_frames(FrameReader(response), 0, pings=2)
        assert pings >= 2


def test_events_from_another_writer_are_streamed(api: Any, client: TestClient, ws_id: str, ow: Any) -> None:
    from orange_core.points import PointService
    from orange_core.workspace import open_workspace

    last = ow.workspace.state.last_seq
    other = open_workspace(ow.workspace.root, register=False)  # like a second process
    try:
        with client.stream("GET", events_url(ws_id, since=last), headers=api.headers) as response:
            reader = FrameReader(response)
            PointService(other).add_user_point("From elsewhere", actor=Actor.user())
            frames, _ = read_frames(reader, 1)
            assert frames[0]["event"] == "point.created"
            assert int(frames[0]["id"]) == last + 1
        # the server's projection followed the foreign events
        assert any(p.title == "From elsewhere" for p in ow.workspace.state.points.values())
    finally:
        other.close()


def test_disconnect_unsubscribes(api: Any, client: TestClient, ws_id: str, ow: Any) -> None:
    before = len(ow.workspace._subscribers)
    with client.stream("GET", events_url(ws_id), headers=api.headers) as response:
        reader = FrameReader(response)  # keep it: dropping the line iterator closes the response
        read_frames(reader, 0, pings=1)
        assert len(ow.workspace._subscribers) == before + 1
    deadline = time.monotonic() + 5
    while len(ow.workspace._subscribers) != before and time.monotonic() < deadline:
        time.sleep(0.02)
    assert len(ow.workspace._subscribers) == before


def test_stream_needs_auth_and_known_workspace(client: TestClient, api: Any, ws_id: str, err: Any) -> None:
    err(client.get(events_url(ws_id)), 401, "auth.required")
    err(api.get(events_url("unknown-ws")), 404, "workspace.not_found")
    err(api.get(events_url(ws_id, since=-1)), 422, "validation_failed")


def test_read_since_and_stream_do_not_recreate_deleted_or_moved_folder(
    api: Any, client: TestClient, tmp_path: Path, state: Any
) -> None:
    """Finding F: polling _read_since or an open SSE stream while a project folder is deleted or
    moved must not recreate the old folder (e.g. .orange/events/.lock) and keeps the stream open."""
    import shutil

    # 1. Deleted folder: _read_since and a live stream
    res1 = api.post("/api/workspaces", {"path": str(tmp_path / "sse-del"), "init": True, "name": "SseDel"})
    assert res1.status_code == 201
    ws1_id = res1.json()["id"]
    ow1 = state.workspaces.get(ws1_id)
    root1 = ow1.root
    last1 = ow1.workspace.state.last_seq

    with client.stream("GET", events_url(ws1_id, since=last1), headers=api.headers) as response:
        reader = FrameReader(response)
        shutil.rmtree(root1)
        assert not root1.exists()
        assert sse._read_since(ow1.workspace, last1) == ([], last1)
        assert not root1.exists()
        # Stream stays open and emits pings across poll intervals without recreating root1
        _, pings = read_frames(reader, 0, pings=2)
        assert pings >= 2
        assert not root1.exists(), "SSE stream must not recreate a deleted workspace folder"

    # 2. Moved folder: _read_since returns ([], since) and does not recreate the old path
    res2 = api.post("/api/workspaces", {"path": str(tmp_path / "sse-move"), "init": True, "name": "SseMove"})
    assert res2.status_code == 201
    ws2_id = res2.json()["id"]
    ow2 = state.workspaces.get(ws2_id)
    root2 = ow2.root
    moved2 = tmp_path / "sse-moved-away"
    last2 = ow2.workspace.state.last_seq
    shutil.move(root2, moved2)
    assert not root2.exists()

    assert sse._read_since(ow2.workspace, last2) == ([], last2)
    assert not root2.exists(), "_read_since must not recreate a moved workspace folder"
