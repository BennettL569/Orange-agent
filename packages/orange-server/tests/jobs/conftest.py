"""Fixtures for server-jobs tests.

* ``dbos_fresh`` - DBOS launched on a fresh SQLite file in the test's event loop (no server);
* ``jobs_server`` - the full app (``create_app`` with jobs enabled) with its lifespan running in the
  test's event loop, an authenticated ``httpx.AsyncClient`` and helpers. DBOS uses
  ``<ORANGE_HOME>/durable.sqlite`` - ORANGE_HOME is a fresh temporary directory per test.

The repository-wide autouse fixture already isolates ``ORANGE_HOME`` and the secret store.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_core.testing import FakeRuntime
from orange_server.jobs import dbos_setup
from orange_server.jobs.workflows import clear_pipeline_overrides

TEST_PORT = 8765
BASE_URL = f"http://127.0.0.1:{TEST_PORT}"


@pytest.fixture
async def dbos_fresh(tmp_path: Path) -> AsyncIterator[Path]:
    """DBOS on ``tmp_path/dbos.sqlite`` with a fast polling interval (in this test's loop)."""
    with dbos_setup.fresh_dbos(tmp_path / "dbos.sqlite", polling_interval_s=0.02) as db:
        yield db


@dataclass
class JobsServer:
    app: Any
    client: httpx.AsyncClient
    runtime: FakeRuntime
    workspace_path: Path
    extras: dict[str, Any] = field(default_factory=dict)

    @property
    def state(self) -> Any:
        return self.app.state.orange

    async def new_workspace(self, name: str = "ws", *, direction: str | None = "Test research direction.") -> str:
        """A new workspace; with ``direction`` (default) its direction text is set, because an
        exploration or a scan without one is refused (``direction.empty``)."""
        r = await self.client.post(
            "/api/workspaces", json={"path": str(self.workspace_path / name), "init": True, "name": name}
        )
        assert r.status_code in (200, 201), r.text
        ws_id = r.json()["id"]
        if direction:
            from orange_core.events import Actor

            self.ows(ws_id).direction.set_text(direction, expected_revision=0, actor=Actor.user())
        return ws_id

    def ows(self, ws_id: str) -> Any:
        return self.state.workspaces.get(ws_id)

    async def job(self, ws_id: str, job_id: str) -> dict[str, Any]:
        r = await self.client.get(f"/api/workspaces/{ws_id}/jobs/{job_id}")
        assert r.status_code == 200, r.text
        return r.json()

    async def wait_job(
        self, ws_id: str, job_id: str, predicate: Callable[[dict[str, Any]], bool], limit_s: float = 15.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + limit_s
        last: dict[str, Any] = {}
        while time.monotonic() < deadline:
            last = await self.job(ws_id, job_id)
            if predicate(last):
                return last
            await asyncio.sleep(0.05)
        raise AssertionError(f"timeout waiting for job {job_id}; last: {last}")

    async def wait_state(
        self, ws_id: str, job_id: str, *states: str, limit_s: float = 15.0
    ) -> dict[str, Any]:
        return await self.wait_job(ws_id, job_id, lambda j: j["state"] in states, limit_s)

    async def open_questions(self, ws_id: str, job_id: str | None = None) -> list[dict[str, Any]]:
        params = {"status": "open"}
        if job_id:
            params["job_id"] = job_id
        r = await self.client.get(f"/api/workspaces/{ws_id}/questions", params=params)
        assert r.status_code == 200, r.text
        return r.json()["items"]

    async def wait_question(
        self, ws_id: str, job_id: str | None = None, limit_s: float = 15.0
    ) -> dict[str, Any]:
        deadline = time.monotonic() + limit_s
        while time.monotonic() < deadline:
            qs = await self.open_questions(ws_id, job_id)
            if qs:
                return qs[0]
            await asyncio.sleep(0.05)
        raise AssertionError("timeout waiting for a question")


def make_app(home: Path, tmp_path: Path, *, runtime: FakeRuntime | None = None, demo: bool = False) -> Any:
    from orange_server.app import create_app
    from orange_server.settings import ServerSettings

    settings = ServerSettings(
        port=TEST_PORT,
        home=home,
        web_root=tmp_path / "web",
        runtime_mode="demo" if demo else "real",
        dbos_enabled=True,
    )
    runtime = runtime if runtime is not None else FakeRuntime()
    app = create_app(settings, runtime_factory=None if demo else (lambda: runtime), enable_jobs=True)
    app.state.orange.extras["dbos_polling_interval_s"] = 0.02
    # no background knowledge-base polling: tests index explicitly (searches still refresh first)
    app.state.orange.extras["kb_watch"] = False
    if not demo:  # the reference library's retraction re-checks never reach the network in tests
        from orange_core.literature.testing import FakeLiteratureService

        app.state.orange.extras["references.literature"] = lambda state, ow: FakeLiteratureService()
    return app


class ServerFactory:
    """``async with factory.serve() as server`` - start (and stop) an app on the test's ORANGE_HOME;
    several sequential servers simulate restarts."""

    def __init__(self, home: Path, tmp_path: Path) -> None:
        self.home = home
        self.tmp_path = tmp_path

    def serve(self, *, demo: bool = False) -> Any:
        factory = self

        class _Ctx:
            async def __aenter__(self) -> JobsServer:
                runtime = FakeRuntime()
                app = make_app(factory.home, factory.tmp_path, runtime=runtime, demo=demo)
                self._serving = _serving(app)
                client = await self._serving.__aenter__()
                return JobsServer(
                    app=app, client=client, runtime=runtime, workspace_path=factory.tmp_path / "workspaces"
                )

            async def __aexit__(self, *exc: Any) -> None:
                await self._serving.__aexit__(*exc)

        return _Ctx()


@pytest.fixture
def server_factory(orange_home: Path, tmp_path: Path) -> Iterator[ServerFactory]:
    yield ServerFactory(orange_home, tmp_path)
    clear_pipeline_overrides()


@pytest.fixture
async def jobs_server(orange_home: Path, tmp_path: Path) -> AsyncIterator[JobsServer]:
    runtime = FakeRuntime()
    app = make_app(orange_home, tmp_path, runtime=runtime)
    async with _serving(app) as client:
        yield JobsServer(app=app, client=client, runtime=runtime, workspace_path=tmp_path / "workspaces")
    clear_pipeline_overrides()


@pytest.fixture
async def demo_server(orange_home: Path, tmp_path: Path) -> AsyncIterator[JobsServer]:
    app = make_app(orange_home, tmp_path, demo=True)
    async with _serving(app) as client:
        yield JobsServer(
            app=app, client=client, runtime=FakeRuntime(), workspace_path=tmp_path / "workspaces"
        )
    clear_pipeline_overrides()


class _serving:
    """Run the app lifespan in the current loop and yield an authenticated client."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self._lifespan: Any = None
        self._client: httpx.AsyncClient | None = None

    async def __aenter__(self) -> httpx.AsyncClient:
        self._lifespan = self.app.router.lifespan_context(self.app)
        await self._lifespan.__aenter__()
        token = self.app.state.orange.auth.token
        self._client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app),
            base_url=BASE_URL,
            headers={"Authorization": f"Bearer {token}", "X-Orange-Client": "cli"},
            timeout=30.0,
        )
        return self._client

    async def __aexit__(self, *exc: Any) -> None:
        assert self._client is not None
        await self._client.aclose()
        await self._lifespan.__aexit__(None, None, None)
