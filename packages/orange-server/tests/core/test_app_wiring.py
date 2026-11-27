"""create_app wiring: optional server-jobs modules, runtime selection, explore services, OpenAPI."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orange_core.runtime_api import AgentRuntime
from orange_server.app import create_app
from orange_server.settings import PRIVACY_ENV_DEFAULTS, ServerSettings, apply_privacy_env
from orange_server.workspaces import ServiceFactories, WorkspaceManager, optional_import


def test_optional_import_only_tolerates_the_missing_module(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert optional_import("orange_server.no_such_module") is None
    assert optional_import("orange_server.no_such_pkg.runner") is None
    assert optional_import("orange_server.settings", "ServerSettings") is ServerSettings
    (tmp_path / "orange_broken_mod.py").write_text("import orange_missing_dependency_xyz\n", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    with pytest.raises(ModuleNotFoundError):
        optional_import("orange_broken_mod")
    sys.modules.pop("orange_broken_mod", None)


def test_privacy_env_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    env: dict[str, str] = {"HF_HUB_DISABLE_TELEMETRY": "0", "DBOS__CLOUD": "1"}
    applied = apply_privacy_env(env)
    assert env["PYDANTIC_AI_NO_BANNER"] == "1" and env["OTEL_SDK_DISABLED"] == "true"
    assert env["HF_HUB_DISABLE_TELEMETRY"] == "0"  # an explicit user value is kept
    assert "DBOS__CLOUD" not in env
    assert set(applied) == set(PRIVACY_ENV_DEFAULTS) - {"HF_HUB_DISABLE_TELEMETRY"}


def test_real_runtime_factory_is_lazy_and_shared(settings: ServerSettings) -> None:
    app = create_app(settings, enable_jobs=False)
    state = app.state.orange
    runtime = state.runtime_factory()
    assert isinstance(runtime, AgentRuntime)
    assert runtime.describe()["runtime"] == "pydantic-ai"
    assert state.runtime_factory() is runtime
    assert state.jobs_enabled is False


def test_demo_mode_uses_server_jobs_runtime(settings: ServerSettings) -> None:
    pytest.importorskip("orange_server.jobs.runtime_select")
    settings.runtime_mode = "demo"
    app = create_app(settings, enable_jobs=False)
    runtime = app.state.orange.runtime_factory()
    assert isinstance(runtime, AgentRuntime)
    assert runtime.describe()["runtime"] != "pydantic-ai"


def test_jobs_routers_are_included_when_available(settings: ServerSettings, fake_runtime: Any) -> None:
    pytest.importorskip("orange_server.routes.jobs")
    app = create_app(settings, runtime_factory=lambda: fake_runtime, enable_jobs=True)
    assert "/api/workspaces/{ws}/jobs" in app.openapi()["paths"]
    without = create_app(settings, runtime_factory=lambda: fake_runtime, enable_jobs=False)
    assert "/api/workspaces/{ws}/jobs" not in without.openapi()["paths"]


def test_explore_services_are_built_lazily(api: Any, ws_id: str, ow: Any, state: Any, err: Any) -> None:
    built: list[Any] = []

    def fake_build(open_ws: Any, app_state: Any) -> dict[str, Any]:
        built.append((open_ws.id, app_state.runtime_factory()))
        return {"services": open_ws.id}

    ow._manager.factories.services = fake_build
    assert ow.services == {"services": ws_id}
    assert ow.services is ow.services
    assert len(built) == 1


def test_real_explore_services(settings: ServerSettings, fake_runtime: Any, tmp_path: Path) -> None:
    pytest.importorskip("orange_core.explore.services")
    factories = ServiceFactories.default()
    assert factories.services is not None
    app = create_app(
        settings,
        runtime_factory=lambda: fake_runtime,
        enable_jobs=False,
        workspaces=WorkspaceManager(factories=factories),
    )
    state = app.state.orange
    ow = state.workspaces.open_or_init(tmp_path / "svc", init=True)
    try:
        services = ow.services
        assert services is ow.services
        assert services.workspace is ow.workspace
    finally:
        state.workspaces.close_all()


def test_services_unavailable_without_engine(
    settings: ServerSettings, fake_runtime: Any, tmp_path: Path
) -> None:
    from orange_server.errors import FeatureUnavailable

    app = create_app(
        settings,
        runtime_factory=lambda: fake_runtime,
        enable_jobs=False,
        workspaces=WorkspaceManager(factories=ServiceFactories()),
    )
    ow = app.state.orange.workspaces.open_or_init(tmp_path / "bare", init=True)
    try:
        assert ow.jobs is None and ow.direction is None
        with pytest.raises(FeatureUnavailable):
            _ = ow.services
    finally:
        app.state.orange.workspaces.close_all()


def test_openapi_schema_and_export_script(client: TestClient, api: Any, tmp_path: Path) -> None:
    schema = api.get("/api/openapi.json").json()
    paths = set(schema["paths"])
    for path in (
        "/api/version",
        "/api/workspaces",
        "/api/workspaces/{ws}",
        "/api/workspaces/{ws}/points/{pid}/{action}",
        "/api/workspaces/{ws}/events",
        "/api/models/routing",
        "/api/providers/{provider_id}/key",
        "/api/doctor",
    ):
        assert path in paths, path
    assert not any(p == "/" or p.startswith("/{") for p in paths)  # the web catch-all is hidden

    script = Path(__file__).resolve().parents[4] / "scripts" / "export_openapi.py"
    spec = importlib.util.spec_from_file_location("export_openapi", script)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    out = tmp_path / "openapi.json"
    assert module.main(["--out", str(out), "--no-jobs"]) == 0
    exported = json.loads(out.read_text(encoding="utf-8"))
    assert "/api/workspaces/{ws}/points" in exported["paths"]
    assert module.main(["--out", str(out), "--no-jobs", "--check"]) == 0
