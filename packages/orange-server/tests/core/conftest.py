"""Fixtures for server-core tests: an app with ``enable_jobs=False`` and a FakeRuntime, a TestClient
addressed to ``127.0.0.1:<port>``, an authenticated API helper and fake exploration-engine services.

The repository-wide autouse fixture already isolates ``ORANGE_HOME`` and uses the memory secret store.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orange_core.errors import ConflictError
from orange_core.jobs import JobInfo, JobKind, JobState
from orange_core.literature.testing import FakeLiteratureService
from orange_core.testing import FakeRuntime
from orange_server.app import create_app
from orange_server.settings import ServerSettings
from orange_server.workspaces import ServiceFactories, WorkspaceManager

TEST_PORT = 8765
BASE_URL = f"http://127.0.0.1:{TEST_PORT}"


class FakeDirectionService:
    """In-memory stand-in for ``orange_core.explore.direction.DirectionService`` (no events)."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.text = ""
        self.revision = 0
        self.kind: str | None = None
        self.checklist: dict[str, Any] = {
            "domain": {"present": True, "value": "structural mechanics", "evidence": "line 1"},
            "problem": {"present": False, "value": None, "evidence": None},
        }
        self.subdirections: list[dict[str, Any]] = []
        self.calls: list[tuple[str, Any]] = []

    def get(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "revision": self.revision,
            "kind": self.kind,
            "checklist": self.checklist,
            "subdirections": [dict(s) for s in self.subdirections],
            "updated_at": None,
        }

    def _check(self, expected: int) -> None:
        if expected != self.revision:
            raise ConflictError(
                "direction changed", details={"revision": self.revision, "expected_revision": expected}
            )

    def set_text(self, text: str, *, expected_revision: int, actor: Any) -> dict[str, Any]:
        self._check(expected_revision)
        self.calls.append(("set_text", actor))
        self.text = text
        self.revision += 1
        return self.get()

    def select_subdirections(self, ids: list[str], *, expected_revision: int, actor: Any) -> dict[str, Any]:
        self._check(expected_revision)
        self.calls.append(("select", ids))
        for s in self.subdirections:
            s["selected"] = s["id"] in ids
        self.revision += 1
        return self.get()


class FakeJobService:
    """Stand-in for ``orange_core.explore.jobs.JobService`` (only what server-core reads)."""

    def __init__(self, workspace: Any) -> None:
        self.workspace = workspace
        self.jobs: list[JobInfo] = []

    def add(self, state: JobState = JobState.RUNNING, kind: JobKind = JobKind.EXPLORE) -> JobInfo:
        info = JobInfo(
            id=f"J{len(self.jobs) + 1:04d}", kind=kind, workspace_id=self.workspace.id, state=state
        )
        self.jobs.append(info)
        return info

    def running(self, kind: Any = None) -> list[JobInfo]:
        # like the core's ACTIVE_STATES: every job that is not finished, orphaned ones included
        active = {
            JobState.PENDING,
            JobState.RUNNING,
            JobState.WAITING_INPUT,
            JobState.PAUSED,
            JobState.ORPHANED,
        }
        return [j for j in self.jobs if j.state in active]

    def list(self, kind: Any = None, state: Any = None) -> list[JobInfo]:
        return [j for j in self.jobs if state is None or j.state == state]


@pytest.fixture
def settings(orange_home: Path, tmp_path: Path) -> ServerSettings:
    return ServerSettings(port=TEST_PORT, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)


@pytest.fixture
def factories() -> ServiceFactories:
    return ServiceFactories(jobs=FakeJobService, direction=FakeDirectionService, services=None)


@pytest.fixture
def app(settings: ServerSettings, fake_runtime: FakeRuntime, factories: ServiceFactories) -> Any:
    app = create_app(
        settings,
        runtime_factory=lambda: fake_runtime,
        enable_jobs=False,
        workspaces=WorkspaceManager(factories=factories),
    )
    # no background knowledge-base polling: tests run one round explicitly (knowledge.watch_once)
    app.state.orange.extras["kb_watch"] = False
    # the reference library (cite-check's retraction re-check …) never reaches the network in tests:
    # an empty fake corpus unless a test installs its own
    app.state.orange.extras["references.literature"] = lambda state, ow: FakeLiteratureService()
    return app


@pytest.fixture
def state(app: Any) -> Any:
    return app.state.orange


@pytest.fixture
def client(app: Any) -> Iterator[TestClient]:
    with TestClient(app, base_url=BASE_URL) as c:
        yield c


class Api:
    """Authenticated JSON helper: bearer token on every call, ``X-Orange-Client: cli`` on mutations."""

    def __init__(self, client: TestClient, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}"}

    def request(self, method: str, path: str, **kwargs: Any) -> Any:
        headers = {**self.headers, **kwargs.pop("headers", {})}
        if method.upper() in ("POST", "PUT", "PATCH", "DELETE"):
            headers.setdefault("X-Orange-Client", "cli")
        return self.client.request(method, path, headers=headers, **kwargs)

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def post(self, path: str, json: Any = None, **kwargs: Any) -> Any:
        return self.request("POST", path, json=json, **kwargs)

    def put(self, path: str, json: Any = None, **kwargs: Any) -> Any:
        return self.request("PUT", path, json=json, **kwargs)

    def patch(self, path: str, json: Any = None, **kwargs: Any) -> Any:
        return self.request("PATCH", path, json=json, **kwargs)

    def delete(self, path: str, **kwargs: Any) -> Any:
        return self.request("DELETE", path, **kwargs)


@pytest.fixture
def api(client: TestClient, state: Any) -> Api:
    return Api(client, state.auth.token)


@pytest.fixture
def ws_id(api: Api, tmp_path: Path) -> str:
    response = api.post(
        "/api/workspaces", {"path": str(tmp_path / "proj"), "init": True, "name": "Test project"}
    )
    assert response.status_code == 201, response.text
    return response.json()["id"]


@pytest.fixture
def ow(state: Any, ws_id: str) -> Any:
    """The server's OpenWorkspace of ``ws_id`` (for arranging domain state directly)."""
    return state.workspaces.get(ws_id)


def assert_error(response: Any, status: int, code: str) -> dict[str, Any]:
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error"}, body
    assert body["error"]["code"] == code, body
    assert isinstance(body["error"]["message"], str) and body["error"]["message"]
    assert isinstance(body["error"]["details"], dict)
    return body["error"]


@pytest.fixture
def err() -> Any:
    """``err(response, status, code)`` → the error object, after checking the envelope shape."""
    return assert_error
