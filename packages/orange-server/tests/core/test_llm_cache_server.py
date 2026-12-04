"""The LLM request cache on the server: off unless ORANGE_LLM_CACHE says otherwise, wrapped under the
budget meter, flagged by start-up log and ``orange doctor`` (orange_core.llm_cache)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
from orange_core.agent_context import AgentContextRuntime
from orange_core.budget import MeteredRuntime
from orange_core.llm_cache import CachingRuntime
from orange_core.testing import FakeRuntime
from orange_core.workspace import init_workspace
from orange_server.app import create_app
from orange_server.settings import ServerSettings
from orange_server.workspaces import WorkspaceManager, with_llm_cache
from starlette.testclient import TestClient

from .conftest import BASE_URL, TEST_PORT, Api


def test_the_cache_is_off_by_default(monkeypatch: pytest.MonkeyPatch, orange_home: Path) -> None:
    monkeypatch.delenv("ORANGE_LLM_CACHE", raising=False)
    monkeypatch.delenv("ORANGE_LLM_CACHE_DIR", raising=False)
    settings = ServerSettings(home=orange_home)
    assert settings.llm_cache == "off" and settings.llm_cache_dir is None
    runtime = FakeRuntime()
    assert with_llm_cache(runtime, object(), settings) is runtime  # type: ignore[arg-type]


def test_settings_read_the_environment(
    monkeypatch: pytest.MonkeyPatch, orange_home: Path, tmp_path: Path
) -> None:
    monkeypatch.setenv("ORANGE_LLM_CACHE", "Replay")
    monkeypatch.setenv("ORANGE_LLM_CACHE_DIR", str(tmp_path / "rec"))
    settings = ServerSettings(home=orange_home)
    assert settings.llm_cache == "replay" and settings.llm_cache_dir == tmp_path / "rec"
    monkeypatch.setenv("ORANGE_LLM_CACHE", "sometimes")
    with pytest.raises(ValueError):
        ServerSettings(home=orange_home)


def test_with_llm_cache_uses_the_workspace_store(orange_home: Path, tmp_path: Path) -> None:
    ws = init_workspace(tmp_path / "proj", name="p")
    settings = ServerSettings(home=orange_home, llm_cache="reuse", llm_cache_dir=None)  # type: ignore[arg-type]
    runtime = FakeRuntime()
    wrapped = with_llm_cache(runtime, ws, settings)
    assert isinstance(wrapped, CachingRuntime)
    assert wrapped.inner is runtime and wrapped.mode == "reuse"
    assert wrapped.store.root == ws.paths.llm_cache
    shared = with_llm_cache(
        runtime,
        ws,
        ServerSettings(home=orange_home, llm_cache="record", llm_cache_dir=tmp_path / "shared"),  # type: ignore[arg-type]
    )
    assert shared.store.root == tmp_path / "shared"


def test_services_meter_the_cached_runtime_and_doctor_warns(
    orange_home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    pytest.importorskip("orange_core.explore.services")
    settings = ServerSettings(
        port=TEST_PORT,
        home=orange_home,
        web_root=tmp_path / "web",
        dbos_enabled=False,
        llm_cache="replay",  # type: ignore[arg-type]
        llm_cache_dir=tmp_path / "rec",
    )
    with caplog.at_level(logging.WARNING, logger="orange_server.app"):
        app = create_app(
            settings, runtime_factory=FakeRuntime, enable_jobs=False, workspaces=WorkspaceManager()
        )
    assert any("LLM request cache is ON" in r.getMessage() for r in caplog.records)
    state = app.state.orange
    with TestClient(app, base_url=BASE_URL) as client:
        api = Api(client, state.auth.token)
        r = api.post("/api/workspaces", {"path": str(tmp_path / "proj"), "init": True, "name": "p"})
        assert r.status_code == 201, r.text
        ows = state.workspaces.get(r.json()["id"])
        runtime = ows.services.runtime
        assert isinstance(runtime, MeteredRuntime)
        # meter → project briefing / stage skills → cache: the cache sees the call the model gets
        assert isinstance(runtime.inner, AgentContextRuntime)
        cached = runtime.inner.inner
        assert isinstance(cached, CachingRuntime) and cached.mode == "replay"
        assert cached.store.root == tmp_path / "rec"

        checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
        check: dict[str, Any] = checks["llm_cache"]
        assert check["status"] == "warn" and check["code"] == "doctor.llm_cache_on"
        assert check["args"]["mode"] == "replay"
        zh = {c["id"]: c for c in api.get("/api/doctor", params={"locale": "zh-CN"}).json()["checks"]}
        assert "LLM 请求缓存" in zh["llm_cache"]["message"]


def test_doctor_has_no_cache_check_when_off(api: Any) -> None:
    ids = {c["id"] for c in api.get("/api/doctor").json()["checks"]}
    assert "llm_cache" not in ids
