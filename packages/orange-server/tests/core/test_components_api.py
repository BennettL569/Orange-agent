"""Optional components over REST (plan §5.16): ``/api/components``, the local models in ``GET /models``,
the doctor row and ``[components]`` settings. The server's manager gets a fake runner: nothing is
installed or downloaded."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest
from fastapi.testclient import TestClient
from orange_core.components import ComponentManager
from orange_core.components.model import ModelArtifact
from orange_core.components.testing import FakeRunner, fake_manager, write_install_record
from orange_server.routes.components import attach, component_manager

WEIGHTS = b"weights"


@pytest.fixture
def runner() -> FakeRunner:
    files = {"model.safetensors": WEIGHTS, "tokenizer.json": WEIGHTS}
    return FakeRunner(model_files={"Qwen3-Embedding-0.6B": dict(files), "Qwen3-Reranker-0.6B": dict(files)})


@pytest.fixture
def manager(state: Any, runner: FakeRunner) -> ComponentManager:
    real = component_manager(state)
    defs = dict(real.definitions)
    digest = hashlib.sha256(WEIGHTS).hexdigest()
    for cid in ("qwen3-embedding", "qwen3-reranker"):
        spec = defs[cid]
        models = tuple(
            ModelArtifact(
                **{**m.model_dump(), "verify_sha256": {"model.safetensors": digest, "tokenizer.json": digest}}
            )
            for m in spec.models
        )
        defs[cid] = spec.model_copy(update={"models": models})
    mgr = fake_manager(
        state.settings.home, runner=runner, definitions=defs, app_config=lambda: state.app_config
    )
    attach(state, mgr)
    return mgr


def test_the_server_owns_a_manager_on_its_home(state: Any) -> None:
    manager = component_manager(state)
    assert manager.home == state.settings.home
    assert component_manager(state) is manager


def test_list_and_status(api: Any, manager: ComponentManager) -> None:
    body = api.get("/api/components").json()
    ids = [c["id"] for c in body["items"]]
    assert ids == ["qwen3-embedding", "qwen3-reranker", "mineru", "grobid", "texlive"]
    mineru = next(c for c in body["items"] if c["id"] == "mineru")
    assert mineru["state"] == "not_installed" and mineru["license_review"] is True
    one = api.get("/api/components/qwen3-embedding").json()
    assert (
        one["state"] == "not_installed" and one["download_sources"]["packages"] == "https://pypi.org/simple"
    )
    assert one["path"].endswith("runtime/components/qwen3-embedding")


def test_unknown_component_is_404(api: Any, manager: ComponentManager, err: Any) -> None:
    err(api.get("/api/components/nope"), 404, "components.unknown")
    err(api.post("/api/components/nope/install", {}), 404, "components.unknown")


def test_install_returns_202_and_finishes_in_the_background(api: Any, manager: ComponentManager) -> None:
    response = api.post("/api/components/qwen3-embedding/install", {})
    assert response.status_code == 202, response.text
    assert response.json()["state"] == "installing"
    manager.wait(30)
    view = api.get("/api/components/qwen3-embedding").json()
    assert view["state"] == "installed", view
    assert view["record"]["packages"]["torch"] == "2.15.0"
    assert view["installed_at"] and view["disk_bytes"]


def test_licence_refusal_and_acceptance(api: Any, manager: ComponentManager, err: Any) -> None:
    error = err(api.post("/api/components/mineru/install", {}), 422, "components.license_not_accepted")
    assert error["details"]["license"] == "LicenseRef-MinerU-Open-Source-License"
    assert "accept" in error["message"].lower() or "--accept-license" in error["message"]
    response = api.post("/api/components/mineru/install", {"accept_license": True})
    assert response.status_code == 202
    manager.wait(30)
    assert api.get("/api/components/mineru").json()["state"] == "installed"
    err(api.post("/api/components/grobid/install", {"unexpected": 1}), 422, "validation_failed")


def test_install_failure_is_reported_with_step_and_log(
    api: Any, manager: ComponentManager, runner: FakeRunner
) -> None:
    runner.exit_codes["uv-venv"] = 1
    assert api.post("/api/components/qwen3-reranker/install").status_code == 202
    manager.wait(30)
    view = api.get("/api/components/qwen3-reranker").json()
    assert view["state"] == "failed"
    assert (
        view["error"]["code"] == "components.install_failed" and view["error"]["details"]["step"] == "python"
    )
    assert view["log_tail"] and view["log_path"]


def test_cancel_and_remove(api: Any, manager: ComponentManager, runner: FakeRunner, err: Any) -> None:
    runner.block = "uv-sync"
    assert api.post("/api/components/qwen3-embedding/install").status_code == 202
    assert runner.started.wait(10)
    error = err(api.post("/api/components/qwen3-reranker/install"), 409, "components.install_running")
    assert error["details"]["running"] == "qwen3-embedding"
    err(api.delete("/api/components/qwen3-embedding"), 409, "components.install_running")
    view = api.post("/api/components/qwen3-embedding/cancel").json()
    assert view["state"] == "failed" and view["error"]["code"] == "components.install_cancelled"
    runner.block = None
    write_install_record(manager, "qwen3-embedding")
    assert api.get("/api/components/qwen3-embedding").json()["state"] == "installed"
    response = api.delete("/api/components/qwen3-embedding")
    assert response.status_code == 204 and response.content == b""
    assert api.get("/api/components/qwen3-embedding").json()["state"] == "not_installed"
    assert api.delete("/api/components/qwen3-embedding").status_code == 204  # idempotent


def test_check(api: Any, manager: ComponentManager, err: Any) -> None:
    err(api.post("/api/components/qwen3-reranker/check"), 409, "components.not_installed")
    write_install_record(manager, "qwen3-reranker")
    result = api.post("/api/components/qwen3-reranker/check").json()
    assert result["ok"] is True and result["component"] == "qwen3-reranker"


def test_mutations_need_auth_and_the_client_header(
    client: TestClient, state: Any, manager: ComponentManager, err: Any
) -> None:
    err(client.get("/api/components"), 401, "auth.required")
    headers = {"Authorization": f"Bearer {state.auth.token}"}
    response = client.post("/api/components/texlive/install", headers=headers)
    assert response.status_code == 403
    assert manager.runner.calls == []  # type: ignore[attr-defined]


def test_models_lists_local_models(api: Any, manager: ComponentManager) -> None:
    items = api.get("/api/models").json()["items"]
    local = {m["id"]: m for m in items if m["provider"] == "local"}
    assert set(local) == {"local:qwen3-embedding-0.6b", "local:qwen3-reranker-0.6b"}
    assert local["local:qwen3-embedding-0.6b"]["type"] == "embedding"
    assert local["local:qwen3-embedding-0.6b"]["installed"] is False
    assert local["local:qwen3-embedding-0.6b"]["dimensions"] == 1024
    write_install_record(manager, "qwen3-embedding")
    only = api.get("/api/models", params={"provider": "local"}).json()["items"]
    assert {m["id"] for m in only} == set(local)
    assert next(m for m in only if m["id"] == "local:qwen3-embedding-0.6b")["installed"] is True
    others = api.get("/api/models", params={"provider": "ollama"}).json()["items"]
    assert all(m["provider"] != "local" for m in others)


def test_routing_accepts_local_models(api: Any, manager: ComponentManager) -> None:
    response = api.put(
        "/api/models/routing", {"scope": "app", "roles": {"embedder": "local:qwen3-embedding-0.6b"}}
    )
    assert response.status_code == 200, response.text


def test_doctor_reports_components(api: Any, manager: ComponentManager) -> None:
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert checks["components"]["status"] == "info"
    assert checks["components"]["details"]["components"] == []
    write_install_record(manager, "qwen3-embedding")
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert checks["components"]["status"] == "ok"
    assert "qwen3-embedding" in checks["components"]["message"]
    write_install_record(manager, "grobid", fingerprint="0" * 64)  # outdated
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert checks["components"]["status"] == "warn" and "grobid" in checks["components"]["message"]
    zh = {c["id"]: c for c in api.get("/api/doctor", params={"locale": "zh-CN"}).json()["checks"]}
    assert "grobid" in zh["components"]["message"] and "需要处理" in zh["components"]["message"]


def test_doctor_warns_about_a_provider_named_local(api: Any, state: Any) -> None:
    from orange_core.config import ProviderConfig

    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert "reserved_provider" not in checks  # shown only when there is such a provider
    # configured before "local" became reserved (e.g. an Ollama server added as "local")
    old = ProviderConfig(kind="local", base_url="http://localhost:11434/v1")
    state.update_app_config(
        state.app_config.model_copy(update={"providers": {**state.app_config.providers, "local": old}})
    )
    checks = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    row = checks["reserved_provider"]
    assert row["status"] == "warn" and row["code"] == "doctor.reserved_provider_local"
    assert "http://localhost:11434/v1" in row["message"] and "[providers.local]" in row["message"]
    zh = {c["id"]: c for c in api.get("/api/doctor", params={"locale": "zh-CN"}).json()["checks"]}
    assert "保留给 Orange 自己的本地模型" in zh["reserved_provider"]["message"]


def test_components_settings_through_the_generic_config(api: Any, state: Any, err: Any) -> None:
    response = api.patch("/api/config", {"components": {"pdf_parser": "pypdf", "worker_idle_s": 600}})
    assert response.status_code == 200, response.text
    assert response.json()["components"]["pdf_parser"] == "pypdf"
    assert state.app_config.components.worker_idle_s == 600
    err(api.patch("/api/config", {"components": {"pdf_parser": "mineru"}}), 422, "config.invalid")
    err(api.patch("/api/config", {"components": {"worker_idle_s": 5}}), 422, "config.invalid")
