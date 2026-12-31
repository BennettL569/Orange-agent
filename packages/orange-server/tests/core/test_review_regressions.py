"""Regression tests for defects found in review (one block per defect)."""

from __future__ import annotations

import json
import logging
import shutil
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from orange_core.cache_location import MARKER_NAME, move_cache
from orange_core.config import load_app_config, patch_config, save_app_config
from orange_core.errors import OrangeError, ValidationFailed
from orange_core.i18n import t
from orange_core.jobs import JobState
from orange_core.paths import home_paths
from orange_core.testing import FakeRuntime
from orange_core.workspace import (
    WorkspaceNotFound,
    init_workspace,
    list_registered_workspaces,
    open_workspace,
)
from orange_server.app import MAX_BODY_BYTES, create_app
from orange_server.auth import COOKIE_NAME
from orange_server.errors import error_body
from orange_server.jobs.workflows import try_open_workspace
from orange_server.lifecycle import GRACEFUL_SHUTDOWN_S, ServerThread, read_server_json, server_status
from orange_server.settings import ServerSettings
from orange_server.workspaces import ServiceFactories, WorkspaceManager

BASE_URL = "http://127.0.0.1:8765"


class Api:
    """Bearer-authenticated JSON helper (like conftest's ``api`` fixture, for apps built here)."""

    def __init__(self, client: TestClient, token: str) -> None:
        self.client = client
        self.headers = {"Authorization": f"Bearer {token}", "X-Orange-Client": "cli"}

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.client.get(path, headers=self.headers, **kwargs)

    def post(self, path: str, json: Any = None) -> Any:
        return self.client.post(path, json=json, headers=self.headers)

    def put(self, path: str, json: Any = None) -> Any:
        return self.client.put(path, json=json, headers=self.headers)


def _edit_on_disk(path: Path, patch: dict[str, Any]) -> None:
    """What ``orange config set --app`` or a hand edit does while the server runs."""
    save_app_config(patch_config(load_app_config(path), patch), path)


# --- app config: edits made outside the server are never reverted ------------------------------
def test_external_config_edits_survive_server_writes(api: Any, state: Any, orange_home: Path) -> None:
    path = orange_home / "config.toml"
    _edit_on_disk(path, {"locale": {"ui_locale": "zh-CN"}, "server": {"port": 9123}})

    saved = api.post("/api/apis", {"id": "crossref", "mailto": "me@example.org"})
    assert saved.status_code == 200, saved.text
    on_disk = load_app_config(path)
    assert on_disk.locale.ui_locale == "zh-CN" and on_disk.server.port == 9123
    assert on_disk.apis["crossref"].mailto == "me@example.org"
    assert state.app_config.locale.ui_locale == "zh-CN"

    # reads follow the file too
    _edit_on_disk(path, {"models": {"roles": {"explorer": "openai:gpt-4o-mini"}}})
    roles = {r["role"]: r for r in api.get("/api/models/routing").json()["roles"]}
    assert roles["explorer"]["app"] == "openai:gpt-4o-mini"

    # routing writes start from the file (writer: a single-model role; the judge is a panel)
    _edit_on_disk(path, {"locale": {"ui_locale": "en"}})
    put = api.put("/api/models/routing", {"scope": "app", "roles": {"writer": "openai:gpt-4o"}})
    assert put.status_code == 200, put.text
    on_disk = load_app_config(path)
    assert on_disk.locale.ui_locale == "en"
    assert on_disk.models.roles == {"explorer": "openai:gpt-4o-mini", "writer": "openai:gpt-4o"}

    # provider writes too (the resolver works on the reloaded file)
    _edit_on_disk(path, {"server": {"port": 9200}})
    added = api.post("/api/providers", {"id": "deepseek", "kind": "openai-compatible", "api_key": "sk-x"})
    assert added.status_code == 201, added.text
    on_disk = load_app_config(path)
    assert on_disk.server.port == 9200 and "deepseek" in on_disk.providers
    assert on_disk.apis["crossref"].mailto == "me@example.org"
    _edit_on_disk(path, {"locale": {"ui_locale": "zh-CN"}})
    assert api.put("/api/providers/deepseek/enabled", {"enabled": False}).status_code == 200
    on_disk = load_app_config(path)
    assert on_disk.locale.ui_locale == "zh-CN" and on_disk.providers["deepseek"].enabled is False


def test_invalid_config_on_disk_is_never_overwritten(
    api: Any, state: Any, orange_home: Path, err: Any
) -> None:
    path = orange_home / "config.toml"
    _edit_on_disk(path, {"locale": {"ui_locale": "zh-CN"}})
    assert state.app_config.locale.ui_locale == "zh-CN"
    broken = "[locale]\nui_locale = 42\n# the user is halfway through an edit\n"
    path.write_text(broken, encoding="utf-8")
    # reads keep the last good settings
    assert state.app_config.locale.ui_locale == "zh-CN"
    assert api.get("/api/apis").status_code == 200
    # writes refuse instead of replacing the user's edit with the server's copy
    err(api.post("/api/apis", {"id": "crossref", "mailto": "me@example.org"}), 422, "config.invalid")
    assert path.read_text(encoding="utf-8") == broken


# --- cached exploration services follow app-config changes -----------------------------------
@pytest.fixture
def engine_api(orange_home: Path, tmp_path: Path) -> Iterator[tuple[Api, Any]]:
    pytest.importorskip("orange_core.explore.services")
    settings = ServerSettings(port=8765, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)
    fake = FakeRuntime()
    app = create_app(
        settings,
        runtime_factory=lambda: fake,
        enable_jobs=False,
        workspaces=WorkspaceManager(factories=ServiceFactories.default()),
    )
    with TestClient(app, base_url=BASE_URL) as client:
        yield Api(client, app.state.orange.auth.token), app.state.orange


def test_services_are_rebuilt_after_routing_changes(
    engine_api: tuple[Api, Any], tmp_path: Path, orange_home: Path
) -> None:
    from orange_core.models import RoleUnset

    api, state = engine_api
    ws_id = api.post("/api/workspaces", {"path": str(tmp_path / "p"), "init": True}).json()["id"]
    ow = state.workspaces.get(ws_id)
    before = ow.services
    with pytest.raises(RoleUnset):
        before.route("explorer").require_primary()

    put = api.put("/api/models/routing", {"scope": "app", "roles": {"explorer": "openai:gpt-4.1"}})
    assert put.status_code == 200, put.text
    after = ow.services
    assert after is not before
    assert after.app_config.models.roles["explorer"] == "openai:gpt-4.1"
    assert after.route("explorer").primary.ref == "openai:gpt-4.1"
    assert ow.services is after  # cached again until the next change

    # an edit of config.toml made outside the server is picked up as well
    _edit_on_disk(orange_home / "config.toml", {"models": {"roles": {"explorer": "openai:gpt-4o"}}})
    assert ow.services.route("explorer").primary.ref == "openai:gpt-4o"


def test_invalidation_during_a_build_is_not_lost(state: Any, ws_id: str) -> None:
    ow = state.workspaces.get(ws_id)
    built: list[int] = []

    def factory(open_ws: Any, app_state: Any) -> Any:
        built.append(len(built))
        if len(built) == 1:  # the config changes while the first bundle is being built
            open_ws.invalidate_services()
        return object()

    state.workspaces.factories.services = factory
    first = ow.services
    second = ow.services
    assert first is not second and len(built) == 2
    assert ow.services is second


# --- one copied workspace cannot shadow the original ------------------------------------------
def test_opening_a_copy_of_an_open_workspace_is_refused(api: Any, tmp_path: Path, err: Any) -> None:
    original = tmp_path / "projA"
    ws_id = api.post("/api/workspaces", {"path": str(original), "init": True}).json()["id"]
    copy = tmp_path / "projB"
    shutil.copytree(original, copy)

    error = err(api.post("/api/workspaces", {"path": str(copy)}), 409, "workspace.duplicate_id")
    assert error["details"]["open_path"] == str(original.resolve())
    assert error["details"]["requested_path"] == str(copy.resolve())
    entries = {w.id: w.path for w in list_registered_workspaces()}
    assert entries[ws_id] == str(original.resolve())  # the registry still points at the original
    summary = api.get(f"/api/workspaces/{ws_id}").json()
    assert summary["path"] == str(original.resolve())
    # the original itself still opens
    assert api.post("/api/workspaces", {"path": str(original)}).json()["id"] == ws_id
    for lang in ("en", "zh-CN"):  # the message names both folders and the way out
        msg = t("errors.workspace.duplicate_id", lang, open_path="/X", requested_path="/Y", workspace_id="ID")
        assert "/X" in msg and 'orange workspace new-id "/Y"' in msg and "orange workspace remove ID" in msg


def test_a_copy_does_not_take_over_the_id_while_the_original_is_closed(
    api: Any, state: Any, tmp_path: Path, err: Any
) -> None:
    """After a server restart no project is open: opening the copy moved the id to it, and every request
    with the id (an open web tab, a script) then wrote into the copy."""
    original = init_workspace(tmp_path / "projA", name="A", git=False)
    original.close()
    copy = tmp_path / "projB"
    shutil.copytree(original.root, copy)

    def files() -> dict[str, bytes]:
        return {str(p): p.read_bytes() for p in copy.rglob("*") if p.is_file()}

    before = files()
    error = err(api.post("/api/workspaces", {"path": str(copy)}), 409, "workspace.duplicate_id")
    assert error["details"]["open_path"] == str(original.root)
    assert error["details"]["requested_path"] == str(copy.resolve())
    assert state.workspaces.opened() == []

    added = api.post(f"/api/workspaces/{original.id}/points", {"idea": "meant for A"})
    assert added.status_code == 201, added.text
    assert state.workspaces.get(original.id).root == original.root
    assert files() == before
    # a job of the original that was started when it lived where the copy is now
    assert try_open_workspace(SimpleNamespace(state=state), original.id, str(copy)).root == original.root


def test_a_job_of_a_removed_project_leaves_its_folder_alone(api: Any, state: Any, tmp_path: Path) -> None:
    root = tmp_path / "proj"
    ws_id = api.post("/api/workspaces", {"path": str(root), "init": True}).json()["id"]
    assert api.delete(f"/api/workspaces/{ws_id}").status_code == 200
    shutil.rmtree(root / "papers")
    with pytest.raises(WorkspaceNotFound):
        state.workspaces.open_or_init(root, init=False, for_job=True)
    assert not (root / "papers").exists() and list_registered_workspaces() == []


def test_a_job_is_not_continued_in_a_copy(state: Any, tmp_path: Path) -> None:
    """The listed folder cannot be opened and the folder recorded with the job is a copy: the job waits."""
    original = init_workspace(tmp_path / "projA", name="A", git=False)
    original.close()
    copy = tmp_path / "projB"
    shutil.copytree(original.root, copy)
    (original.root / "orange.toml").write_text("[project\n")
    assert try_open_workspace(SimpleNamespace(state=state), original.id, str(copy)) is None
    assert state.workspaces.opened() == []


def test_the_same_folder_spelled_differently_is_no_copy(api: Any, state: Any, tmp_path: Path) -> None:
    root = tmp_path / "Proj"
    ws_id = api.post("/api/workspaces", {"path": str(root), "init": True}).json()["id"]
    if not (tmp_path / "pROJ").exists():
        pytest.skip("this file system tells upper and lower case apart")
    again = api.post("/api/workspaces", {"path": str(tmp_path / "pROJ")})
    assert again.status_code == 200 and again.json()["id"] == ws_id
    assert len(state.workspaces.opened()) == 1

    # maintenance has the folder closed: the other spelling must not open it meanwhile
    def operation(folder: Path) -> dict[str, Any]:
        shutil.rmtree(folder / ".orange-cache")
        busy = api.post("/api/workspaces", {"path": str(tmp_path / "pROJ")})
        return {"status": busy.status_code, "opened": (folder / ".orange-cache").exists()}

    assert state.workspaces.maintenance(ws_id, operation) == {"status": 503, "opened": False}

    # the list may have the other spelling: the project can still be taken off it
    open_workspace(tmp_path / "pROJ").close()
    listed = list_registered_workspaces()[0].path
    assert listed.endswith("pROJ")
    assert api.delete(f"/api/workspaces/{ws_id}?path={listed}").status_code == 200


def test_a_refused_moved_project_is_left_as_it_is(api: Any, state: Any, tmp_path: Path, err: Any) -> None:
    """A chat answer is still being written when the folder is moved: the new folder and the relocated cache
    are not touched by the request that is refused."""
    root = tmp_path / "here"
    ws_id = api.post("/api/workspaces", {"path": str(root), "init": True}).json()["id"]
    state.workspaces.maintenance(ws_id, lambda folder: move_cache(folder, ws_id, "home"))
    marker = home_paths().workspace_cache(ws_id) / MARKER_NAME
    before = marker.read_bytes()
    state.workspaces.begin_chat(state.workspaces.get(ws_id))
    moved = Path(shutil.move(root, tmp_path / "there"))
    shutil.rmtree(moved / "papers")
    err(api.post("/api/workspaces", {"path": str(moved)}), 409, "workspace.moved_busy")
    assert marker.read_bytes() == before and not (moved / "papers").exists()


def test_an_id_is_not_answered_by_the_project_open_in_its_folder(state: Any, tmp_path: Path) -> None:
    """A's folder now holds B (open), and B's orange.toml is being edited by hand (not readable): the id of A
    must not lead to B."""
    a = init_workspace(tmp_path / "proj", name="A", git=False)
    a.close()
    shutil.move(a.root, tmp_path / "moved")
    b = state.workspaces.open_or_init(a.root, init=True, name="B")
    registry = home_paths().workspaces_json
    entries = json.loads(registry.read_text())
    registry.write_text(json.dumps({**entries, a.id: {**entries[b.id], "name": "A"}}))
    toml = a.root / "orange.toml"
    toml.write_text(toml.read_text() + "\n[broken")
    with pytest.raises(OrangeError):
        state.workspaces.get(a.id)
    assert state.workspaces.get(b.id) is b


# --- cookies set by other apps on localhost must not hide the session ------------------------
@pytest.mark.parametrize(
    "noise",
    ["a=b c", 'json={"x":1}', "theme", "path=/", 'sb-localhost-auth-token=["a","b"]', 'x="unterminated'],
)
def test_session_cookie_found_after_foreign_cookies(client: TestClient, state: Any, noise: str) -> None:
    sid = state.auth.create_session()
    client.cookies.clear()
    response = client.get("/api/workspaces", headers={"Cookie": f"{noise}; {COOKIE_NAME}={sid}"})
    assert response.status_code == 200, response.text


def test_session_cookie_in_a_second_cookie_header(app: Any, state: Any) -> None:
    import asyncio

    sid = state.auth.create_session()
    statuses: list[int] = []

    async def run() -> None:
        scope = {
            "type": "http",
            "method": "GET",
            "path": "/api/workspaces",
            "raw_path": b"/api/workspaces",
            "query_string": b"",
            "root_path": "",
            "scheme": "http",
            "http_version": "1.1",
            "server": ("127.0.0.1", 8765),
            "client": ("127.0.0.1", 50000),
            "headers": [
                (b"host", b"127.0.0.1:8765"),
                (b"cookie", b"theme=dark"),
                (b"cookie", f"{COOKIE_NAME}={sid}".encode()),
            ],
        }

        async def receive() -> dict[str, Any]:
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                statuses.append(message["status"])

        await app(scope, receive, send)

    asyncio.run(run())
    assert statuses == [200]


# --- non-finite numbers ------------------------------------------------------------------------
def test_infinite_budget_amount_is_a_validation_error(api: Any, ws_id: str, err: Any) -> None:
    for raw in ('{"amount": Infinity}', '{"amount": 1e309}', '{"amount": NaN}'):
        response = api.request(
            "POST",
            f"/api/workspaces/{ws_id}/budget/raise",
            content=raw,
            headers={"Content-Type": "application/json"},
        )
        err(response, 422, "validation_failed")


def test_error_details_with_non_finite_floats_serialize() -> None:
    body = error_body("budget.invalid_amount", "bad", {"amount": float("inf"), "nested": [float("nan"), 1.5]})
    assert json.loads(json.dumps(body, allow_nan=False))["error"]["details"] == {
        "amount": "inf",
        "nested": ["nan", 1.5],
    }


# --- NUL bytes in paths ------------------------------------------------------------------------
def test_paths_with_nul_bytes_are_422(api: Any, ws_id: str, tmp_path: Path, err: Any, state: Any) -> None:
    bad = str(tmp_path / "a\x00b")
    err(api.post("/api/workspaces", {"path": bad}), 422, "validation_failed")
    err(api.post("/api/workspaces", {"path": bad, "init": True}), 422, "validation_failed")
    err(api.post("/api/kb", {"path": bad, "scope": "project", "workspace": ws_id}), 422, "validation_failed")
    err(
        api.post("/api/skills", {"path": bad, "scope": "project", "workspace": ws_id}),
        422,
        "validation_failed",
    )
    with pytest.raises(ValidationFailed):
        state.workspaces.open_or_init(bad, init=False)


# --- wrong method on an existing API path is 405 ------------------------------------------------
def test_wrong_method_on_api_route_is_405(api: Any, ws_id: str, err: Any) -> None:
    error = err(api.put(f"/api/workspaces/{ws_id}", {}), 405, "method_not_allowed")
    assert "GET" in error["details"]["allowed"]
    response = api.put(f"/api/workspaces/{ws_id}/points", {})
    err(response, 405, "method_not_allowed")
    assert "GET" in response.headers["allow"] and "POST" in response.headers["allow"]
    err(api.post("/api/version"), 405, "method_not_allowed")
    err(api.get("/api/auth/code"), 405, "method_not_allowed")
    # unknown API paths stay 404
    err(api.post("/api/nothing-here"), 404, "not_found")
    err(api.get("/api/nothing-here"), 404, "not_found")


# --- request body limit: JSON envelope, no ERROR log -------------------------------------------
def test_too_large_body_is_413_envelope(
    client: TestClient, err: Any, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    headers = {"X-Orange-Client": "web", "Content-Type": "application/json"}
    big = b"x" * (MAX_BODY_BYTES + 1)
    err(client.post("/api/auth/session", content=big, headers=headers), 413, "request_too_large")

    def chunks() -> Iterator[bytes]:  # no Content-Length: the limit applies while reading
        for _ in range(17):
            yield b" " * (1024 * 1024)

    err(client.post("/api/auth/session", content=chunks(), headers=headers), 413, "request_too_large")
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


# --- doctor: knowledge index, home-level orphans, localized messages ----------------------------
def _stale_project_index(ow: Any) -> None:
    from orange_core.kb import KbLayer, KnowledgeBase
    from orange_core.kb.retriever import IndexMeta

    retriever = KnowledgeBase(ow.workspace).retriever(KbLayer.PROJECT)
    retriever.meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta = IndexMeta(schema_version=999, layer=KbLayer.PROJECT, fts_backend="python", chunker="old")
    retriever.meta_path.write_text(meta.model_dump_json(), encoding="utf-8")


def test_doctor_reports_index_and_home_orphans(api: Any, ws_id: str, ow: Any, orange_home: Path) -> None:
    orphans = pytest.importorskip("orange_server.jobs.orphans")
    registry = orphans.OrphanRegistry(orange_home)
    registry.mark(
        workspace_id=ws_id, job_id="J0042", workspace_path=str(ow.root), workflow_id="wf", kind="explore"
    )
    registry.mark(
        workspace_id="gone-ws",
        job_id="J0007",
        workspace_path="/Volumes/USB/p",
        workflow_id="w2",
        kind="verify",
    )
    _stale_project_index(ow)

    checks = api.get("/api/doctor").json()["checks"]
    home_orphans = next(
        c for c in checks if c["id"] == "orphaned_jobs" and c["details"].get("scope") == "home"
    )
    assert home_orphans["status"] == "warn" and home_orphans["code"] == "doctor.orphans_waiting"
    assert {(o["workspace_id"], o["job_id"]) for o in home_orphans["details"]["orphans"]} == {
        (ws_id, "J0042"),
        ("gone-ws", "J0007"),
    }
    ws_orphans = next(
        c for c in checks if c["id"] == "orphaned_jobs" and c["details"].get("workspace_id") == ws_id
    )
    assert ws_orphans["status"] == "warn" and "J0042" in ws_orphans["details"]["jobs"]

    index = next(c for c in checks if c["id"] == "index" and c["details"].get("workspace_id") == ws_id)
    assert index["status"] == "warn" and index["code"] == "doctor.index_rebuild"
    assert index["details"]["layers"] == "project"
    stale = index["details"]["indexes"][0]
    assert stale["needs_rebuild"] and "schema" in stale["reasons"]
    home_index = next(c for c in checks if c["id"] == "index" and c["details"].get("scope") == "home")
    assert home_index["status"] == "ok"

    registry.decide(ws_id, "J0042", "abandon")
    registry.decide("gone-ws", "J0007", "abandon")
    checks = api.get("/api/doctor").json()["checks"]
    home_orphans = next(
        c for c in checks if c["id"] == "orphaned_jobs" and c["details"].get("scope") == "home"
    )
    assert home_orphans["status"] == "ok"


def test_doctor_messages_are_localized(api: Any, ws_id: str, ow: Any, orange_home: Path) -> None:
    _stale_project_index(ow)
    ow.jobs.add(JobState.ORPHANED)
    for locale in ("en", "zh-CN"):
        checks = api.get("/api/doctor", params={"locale": locale}).json()["checks"]
        for check in checks:
            assert check["message"] and "{" not in check["message"], check
            if check["status"] != "ok":
                code = check["code"]
                assert code, check
                scalars = {k: v for k, v in check["details"].items() if isinstance(v, str | int | float)}
                # a client (the CLI) can rebuild the same text from code + scalar details
                assert t(f"errors.{code}", locale, **scalars) == check["message"]
                assert t(f"errors.{code}", locale) != f"errors.{code}"
    zh = {c["id"]: c for c in api.get("/api/doctor", params={"locale": "zh-CN"}).json()["checks"]}
    assert "检索索引" in zh["index"]["message"]
    assert "孤儿作业" in zh["orphaned_jobs"]["message"]
    # default: the app's ui_locale
    _edit_on_disk(orange_home / "config.toml", {"locale": {"ui_locale": "zh-CN"}})
    default = {c["id"]: c for c in api.get("/api/doctor").json()["checks"]}
    assert default["web_assets"]["message"] == zh["web_assets"]["message"]


def test_cli_entry_point_localizes_insecure_bind(
    orange_home: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from orange_core.i18n import set_default_locale
    from orange_server.__main__ import main

    _edit_on_disk(orange_home / "config.toml", {"locale": {"ui_locale": "zh-CN"}})
    try:
        assert main(["--host", "0.0.0.0", "--status"]) == 1
    finally:
        set_default_locale("en")
    err_text = capsys.readouterr().err
    assert err_text.strip() == t("errors.server.insecure_bind", "zh-CN")


# --- settings.home is the home of the whole server ----------------------------------------------
def test_settings_home_is_used_for_all_state(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORANGE_HOME", str(orange_home))  # restored after the test
    other = tmp_path / "other-home"
    settings = ServerSettings(port=8765, home=other, web_root=tmp_path / "web", dbos_enabled=False)
    app = create_app(settings, runtime_factory=FakeRuntime, enable_jobs=False)
    state = app.state.orange
    assert state.config_path == other / "config.toml"
    with TestClient(app, base_url=BASE_URL) as client:
        api = Api(client, state.auth.token)
        assert api.post("/api/workspaces", {"path": str(tmp_path / "w"), "init": True}).status_code == 201
        assert api.post("/api/apis", {"id": "crossref", "mailto": "me@example.org"}).status_code == 200
    assert (other / "workspaces.json").is_file() and (other / "config.toml").is_file()
    assert not (orange_home / "workspaces.json").exists() and not (orange_home / "config.toml").exists()


# --- live server: proxy-proof status probe, SSE ends promptly on shutdown ----------------------
@pytest.fixture
def live_settings(orange_home: Path, tmp_path: Path) -> ServerSettings:
    return ServerSettings(port=0, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)


def test_status_probe_ignores_proxy_environment(
    live_settings: ServerSettings, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.delenv(name, raising=False)
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    with ServerThread(live_settings, enable_jobs=False, runtime_factory=FakeRuntime):
        assert server_status(orange_home)["reachable"] is True


def test_sse_streams_end_promptly_on_shutdown(
    live_settings: ServerSettings, orange_home: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO)
    srv = ServerThread(live_settings, enable_jobs=False, runtime_factory=FakeRuntime).start()
    try:
        info = read_server_json(orange_home)
        assert info is not None
        headers = {"Authorization": f"Bearer {info['token']}", "X-Orange-Client": "cli"}
        ws_id = httpx.post(
            f"{srv.url}/api/workspaces",
            json={"path": str(tmp_path / "p"), "init": True},
            headers=headers,
            timeout=10,
            trust_env=False,
        ).json()["id"]
        connected = threading.Event()
        ended: dict[str, Any] = {}

        def listen() -> None:
            try:
                with httpx.Client(timeout=30, trust_env=False) as client:
                    with client.stream(
                        "GET", f"{srv.url}/api/workspaces/{ws_id}/events", headers=headers
                    ) as r:
                        for line in r.iter_lines():
                            if line.startswith(": connected"):
                                connected.set()
                ended["clean"] = True
            except Exception as exc:  # pragma: no cover - reported below
                ended["error"] = repr(exc)

        reader = threading.Thread(target=listen, daemon=True)
        reader.start()
        assert connected.wait(10)
    finally:
        started = time.monotonic()
        srv.stop()
        elapsed = time.monotonic() - started
    reader.join(5)
    assert elapsed < GRACEFUL_SHUTDOWN_S - 0.5, elapsed
    assert ended.get("clean") is True, ended
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "graceful shutdown exceeded" not in text and "Exception in ASGI application" not in text


def test_connection_test_of_a_local_provider_bypasses_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_server.routes import providers

    seen: list[bool] = []
    real_client = httpx.Client

    def client(*args: Any, **kwargs: Any) -> httpx.Client:
        seen.append(kwargs.get("trust_env", True))
        return real_client(*args, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"data": []})), **kwargs)

    monkeypatch.setattr(providers.httpx, "Client", client)
    assert providers.run_probe("http://127.0.0.1:11434/v1/models", {})["ok"] is True
    assert providers.run_probe("http://localhost:1234/v1/models", {})["ok"] is True
    assert providers.run_probe("https://api.example.com/v1/models", {})["ok"] is True
    assert seen == [False, False, True]


# --- folder replaced in place by another folder with the same workspace id ---------------------


def _copy_folder(source: Path, target: Path) -> Path:
    """Without ``.git``: Orange may be saving a version there at this moment, and its lock files come and go."""
    return Path(shutil.copytree(source, target, ignore=shutil.ignore_patterns(".git"))).resolve()


def _swap_folders(a: Path, b: Path, tmp_path: Path) -> None:
    holder = tmp_path / f"swap-{a.name}-{b.name}-{time.monotonic_ns()}"
    shutil.move(str(a), str(holder))
    shutil.move(str(b), str(a))
    shutil.move(str(holder), str(b))


def test_swapped_diverged_folders_with_same_id_reopen_cleanly(
    api: Any, state: Any, tmp_path: Path
) -> None:
    from orange_core.events import Actor
    from orange_core.points import PointService

    folder_a = (tmp_path / "projA").resolve()
    ws_id = api.post("/api/workspaces", {"path": str(folder_a), "init": True, "name": "Alpha"}).json()["id"]

    # make two diverged copies with the same workspace id
    folder_b = _copy_folder(folder_a, tmp_path / "projB")
    folder_long = _copy_folder(folder_a, tmp_path / "projLong")

    # A gets one point via the server
    created_a = api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Idea ONLY in A"})
    assert created_a.status_code == 201, created_a.text
    ow_a = state.workspaces.get(ws_id)
    # no swap: the open object stays the exact same instance
    assert state.workspaces.get(ws_id) is ow_a
    assert state.workspaces.open_or_init(folder_a, init=False) is ow_a

    # B gets one different point locally (same number of events as A)
    ws_b = open_workspace(folder_b, register=False)
    try:
        PointService(ws_b).add_user_point("Idea ONLY in B", actor=Actor.user("cli"))
    finally:
        ws_b.close()

    # Long copy gets several points locally (longer log than A/B)
    ws_long = open_workspace(folder_long, register=False)
    try:
        svc = PointService(ws_long)
        for i in range(1, 5):
            svc.add_user_point(f"Long idea #{i}", actor=Actor.user("cli"))
    finally:
        ws_long.close()

    # the other folder has as many events; A is open in the server
    _swap_folders(folder_a, folder_b, tmp_path)
    listed = api.get(f"/api/workspaces/{ws_id}/points")
    assert listed.status_code == 200, listed.text
    titles = [p["title"] for p in listed.json()["items"]]
    assert titles == ["Idea ONLY in B"]
    ow_b = state.workspaces.get(ws_id)
    assert ow_b is not ow_a

    # Editing P0001 changes the new folder's card and writes nothing from A into it
    p1 = api.get(f"/api/workspaces/{ws_id}/points/P0001").json()
    edited = api.patch(
        f"/api/workspaces/{ws_id}/points/P0001",
        {"revision": p1["revision"], "title": "Edited B title"},
    )
    assert edited.status_code == 200, edited.text
    cards = list((folder_a / "points").glob("P0001*/point.md"))
    assert len(cards) == 1
    card_text = cards[0].read_text(encoding="utf-8")
    assert "Edited B title" in card_text and "Idea ONLY in A" not in card_text
    # No swap now: open object stays the same
    assert state.workspaces.get(ws_id) is ow_b

    # a longer log is no damaged log either
    _swap_folders(folder_a, folder_long, tmp_path)
    listed_long = api.get(f"/api/workspaces/{ws_id}/points")
    assert listed_long.status_code == 200, listed_long.text
    assert [p["title"] for p in listed_long.json()["items"]] == [f"Long idea #{i}" for i in range(1, 5)]
    ow_long = state.workspaces.get(ws_id)
    assert ow_long is not ow_b
    assert state.workspaces.open_or_init(folder_a, init=False) is ow_long


def test_swapped_folder_concurrent_requests_and_active_chat(
    api: Any, state: Any, tmp_path: Path
) -> None:
    from orange_core.events import Actor
    from orange_core.points import PointService

    folder_a = (tmp_path / "projA").resolve()
    ws_id = api.post("/api/workspaces", {"path": str(folder_a), "init": True, "name": "Alpha"}).json()["id"]
    folder_b = _copy_folder(folder_a, tmp_path / "projB")
    folder_c = _copy_folder(folder_a, tmp_path / "projC")

    api.post(f"/api/workspaces/{ws_id}/points", {"idea": "Idea A"})
    for folder, idea in ((folder_b, "Idea B"), (folder_c, "Idea C")):
        ws = open_workspace(folder, register=False)
        try:
            PointService(ws).add_user_point(idea, actor=Actor.user("cli"))
        finally:
            ws.close()

    # Active chat blocks closing/reopening; replayed state serves the new folder
    ow_a = state.workspaces.get(ws_id)
    end_chat = state.workspaces.begin_chat(ow_a)
    try:
        _swap_folders(folder_a, folder_b, tmp_path)
        assert state.workspaces.get(ws_id) is ow_a
        listed = api.get(f"/api/workspaces/{ws_id}/points")
        assert listed.status_code == 200
        assert [p["title"] for p in listed.json()["items"]] == ["Idea B"]
    finally:
        end_chat()
    ow_b = state.workspaces.get(ws_id)
    assert ow_b is not ow_a  # the chat is over

    # Once idle, concurrent requests right after a swap both succeed without error
    _swap_folders(folder_a, folder_c, tmp_path)
    ow_b.workspace.refresh()  # the file watcher was first
    barrier = threading.Barrier(2)
    results: list[Any] = []
    errors: list[BaseException] = []

    def fetch(use_open: bool) -> None:
        try:
            barrier.wait(timeout=5)
            ow = (
                state.workspaces.open_or_init(folder_a, init=False)
                if use_open
                else state.workspaces.get(ws_id)
            )
            results.append(ow)
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=fetch, args=(False,))
    t2 = threading.Thread(target=fetch, args=(True,))
    t1.start()
    t2.start()
    t1.join(timeout=10)
    t2.join(timeout=10)
    assert errors == [] and len(results) == 2
    assert results[0] is results[1] and results[0] is not ow_b
    assert [p.title for p in results[0].points.list()] == ["Idea C"]
