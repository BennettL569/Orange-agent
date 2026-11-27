"""server-core routes on the real exploration engine (``orange_core.explore``: DirectionService,
JobService) through the default :class:`ServiceFactories` — skipped while the engine is absent."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orange_core.events import Actor
from orange_server.app import create_app
from orange_server.settings import ServerSettings
from orange_server.workspaces import ServiceFactories, WorkspaceManager

pytest.importorskip("orange_core.explore.direction")
pytest.importorskip("orange_core.explore.jobs")


@pytest.fixture
def real(
    orange_home: Path, tmp_path: Path, fake_runtime: Any
) -> Iterator[tuple[TestClient, Any, dict[str, str]]]:
    settings = ServerSettings(port=8765, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)
    factories = ServiceFactories.default()
    assert factories.direction is not None and factories.jobs is not None
    app = create_app(
        settings,
        runtime_factory=lambda: fake_runtime,
        enable_jobs=False,
        workspaces=WorkspaceManager(factories=factories),
    )
    state = app.state.orange
    headers = {"Authorization": f"Bearer {state.auth.token}", "X-Orange-Client": "web"}
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        yield client, state, headers


def test_direction_and_jobs_with_the_real_engine(real: Any, tmp_path: Path, err: Any) -> None:
    client, state, headers = real
    ws_id = client.post(
        "/api/workspaces", json={"path": str(tmp_path / "p"), "init": True}, headers=headers
    ).json()["id"]
    view = client.get(f"/api/workspaces/{ws_id}/direction", headers=headers).json()
    assert view["text"] == "" and view["revision"] == 0 and view["kind"] is None
    assert view["checklist"] == [] and view["subdirections"] == []

    put = client.put(
        f"/api/workspaces/{ws_id}/direction",
        json={"text": "Neural operators for fracture", "revision": 0},
        headers=headers,
    )
    assert put.status_code == 200, put.text
    assert put.json()["text"].startswith("Neural operators") and put.json()["revision"] == 1
    err(
        client.put(f"/api/workspaces/{ws_id}/direction", json={"text": "x", "revision": 0}, headers=headers),
        409,
        "conflict",
    )
    e = err(
        client.post(
            f"/api/workspaces/{ws_id}/direction/subdirections",
            json={"selected": ["s1"], "revision": 1},
            headers=headers,
        ),
        409,
        "direction.no_scan",
    )
    assert isinstance(e["details"], dict)

    ow = state.workspaces.get(ws_id)
    job = ow.jobs.create("explore", {"hours": 1}, actor=Actor.user("web"))
    summary = client.get(f"/api/workspaces/{ws_id}", headers=headers).json()
    assert [j["id"] for j in summary["running_jobs"]] == [job.id]
    assert summary["running_jobs"][0]["kind"] == "explore"
    assert summary["running_jobs"][0]["progress"] is None
    assert summary["running_jobs"][0]["has_report"] is False
    doctor = client.get("/api/doctor", params={"workspace": ws_id}, headers=headers).json()
    assert next(c for c in doctor["checks"] if c["id"] == "orphaned_jobs")["status"] == "ok"
