"""A command works on the folder the user is in or named, never on another folder with the same id: the CLI
against the real server app (requests are forwarded to it in process)."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from fastapi.testclient import TestClient
from orange_cli import sdk
from orange_cli.testing import BASE_URL, PORT, run_cli, write_server_json
from orange_core.i18n import t
from orange_core.testing import FakeRuntime
from orange_core.workspace import init_workspace, list_registered_workspaces, open_workspace
from orange_server.app import create_app
from orange_server.settings import ServerSettings

LOCALES = ["en", "zh-CN"]


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)
    monkeypatch.delenv("ORANGE_RUNTIME", raising=False)


@pytest.fixture
def start(orange_home: Path, tmp_path: Path) -> Iterator[Callable[[], TestClient]]:
    """Start the server app; a second call is a restart (nothing is open afterwards)."""
    running: list[TestClient] = []

    def stop() -> None:
        while running:
            running.pop().__exit__(None, None, None)

    def begin() -> TestClient:
        stop()
        settings = ServerSettings(port=PORT, home=orange_home, web_root=tmp_path / "web", dbos_enabled=False)
        app = create_app(settings, runtime_factory=FakeRuntime, enable_jobs=False)
        app.state.orange.extras["kb_watch"] = False
        client = TestClient(app, base_url=BASE_URL)
        client.__enter__()
        running.append(client)
        write_server_json(orange_home)
        return client

    def forward(request: httpx.Request) -> httpx.Response:
        client: Any = running[-1]
        headers = {"Authorization": f"Bearer {client.app.state.orange.auth.token}", "X-Orange-Client": "cli"}
        if "content-type" in request.headers:
            headers["content-type"] = request.headers["content-type"]
        answer = client.request(request.method, str(request.url), content=request.read(), headers=headers)
        kind = {"content-type": answer.headers.get("content-type", "")}
        return httpx.Response(answer.status_code, content=answer.content, headers=kind)

    with respx.mock(assert_all_called=False) as router:
        router.route(url__startswith=BASE_URL).mock(side_effect=forward)
        yield begin
        stop()


def make(root: Path, name: str) -> Path:
    ws = init_workspace(root, name=name, git=False)
    ws.close()
    return ws.root


def ideas(root: Path) -> list[str]:
    """Titles in the event log of the folder itself."""
    lines = [
        line for f in sorted((root / ".orange/events").glob("*.jsonl")) for line in f.read_text().splitlines()
    ]
    return [e["data"]["point"]["title"] for e in map(json.loads, lines) if e["type"] == "point.created"]


@pytest.mark.parametrize("restart", [False, True], ids=["original-open", "original-closed"])
@pytest.mark.parametrize("lang", LOCALES)
def test_a_command_in_a_copy_is_refused(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch, restart: bool, lang: str
) -> None:
    monkeypatch.setenv("ORANGE_LOCALE", lang)
    start()
    original = make(tmp_path / "orig", "Orig")
    monkeypatch.chdir(original)
    assert run_cli(["point", "add", "first", "--no-draft"]).exit_code == 0
    copy = Path(shutil.copytree(original, tmp_path / "copy")).resolve()
    if restart:
        start()
    expected = t("errors.workspace.duplicate_id", lang, open_path=str(original), requested_path=str(copy))
    assert str(original) in expected and str(copy) in expected
    monkeypatch.chdir(copy)
    for args in (
        ["point", "add", "second", "--no-draft"],
        ["point", "list"],
        ["direction", "set", "graph learning"],
        ["config", "set", "project.name", "Changed"],
        ["web", "--no-open"],
    ):
        result = run_cli(args)
        assert result.exit_code == 1, (args, result.output)
        assert expected in result.output, (args, result.output)
    monkeypatch.chdir(tmp_path)
    assert run_cli(["-w", str(copy), "point", "add", "third", "--no-draft"]).exit_code == 1
    assert ideas(original) == ["first"] and ideas(copy) == ["first"]
    assert [w.path for w in list_registered_workspaces()] == [str(original)]

    # the way out the message names; afterwards both are projects of their own
    refused = run_cli(["workspace", "new-id", str(original), "--yes"])
    assert (
        refused.exit_code == 1 and t("errors.workspace.id_listed", lang, path=str(original)) in refused.output
    )
    declined = run_cli(["workspace", "new-id", str(copy)], input="n\n")
    assert declined.exit_code == 1 and t("cli.workspace.new_id.aborted", lang) in declined.output
    assert str(original) in declined.output  # the question says who keeps the id
    done = run_cli(["workspace", "new-id", str(copy), "--yes"])
    assert done.exit_code == 0, done.output
    assert t("cli.workspace.new_id.same_name", lang, name="Orig") in done.output
    monkeypatch.chdir(copy)
    assert run_cli(["point", "add", "in the copy", "--no-draft"]).exit_code == 0
    monkeypatch.chdir(original)
    assert run_cli(["point", "add", "in the original", "--no-draft"]).exit_code == 0
    assert ideas(original) == ["first", "in the original"] and ideas(copy) == ["first", "in the copy"]


@pytest.mark.parametrize("lang", LOCALES)
def test_a_project_named_by_id_or_name_is_not_the_one_that_took_its_folder(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.setenv("ORANGE_LOCALE", lang)
    monkeypatch.chdir(tmp_path)
    start()
    alpha = make(tmp_path / "a", "Alpha")
    beta = make(tmp_path / "b", "Beta")
    ids = {w.name: w.id for w in list_registered_workspaces()}
    moved = (tmp_path / "a-moved").resolve()
    shutil.move(alpha, moved)
    gone = t("errors.workspace.folder_missing", lang, name="Alpha", path=str(alpha))
    shutil.move(beta, tmp_path / "b-tmp")
    assert gone in run_cli(["-w", "Alpha", "point", "list"]).output
    shutil.move(tmp_path / "b-tmp", alpha)
    taken = t("errors.workspace.folder_replaced", lang, name="Alpha", path=str(alpha), other_name="Beta")
    for name in ("Alpha", ids["Alpha"], ids["Alpha"][:8]):
        result = run_cli(["-w", name, "point", "add", "for Alpha", "--no-draft"])
        assert result.exit_code == 1 and taken in result.output, result.output
    assert ideas(alpha) == ideas(moved) == []

    # a moved project is found again by its new folder, and from then on by id and name
    assert run_cli(["-w", str(moved), "point", "add", "after the move", "--no-draft"]).exit_code == 0
    assert run_cli(["-w", "Alpha", "point", "add", "by name", "--no-draft"]).exit_code == 0
    assert ideas(moved) == ["after the move", "by name"] and ideas(alpha) == []


def test_a_moved_project_open_in_the_server_is_followed(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    start()
    root = make(tmp_path / "here", "Proj")
    monkeypatch.chdir(root)
    assert run_cli(["point", "add", "before", "--no-draft"]).exit_code == 0
    monkeypatch.chdir(tmp_path)
    there = Path(shutil.move(root, tmp_path / "there")).resolve()
    monkeypatch.chdir(there)
    assert run_cli(["point", "add", "after", "--no-draft"]).exit_code == 0
    assert ideas(there) == ["before", "after"] and not root.exists()


def test_new_id_reports_the_jobs_it_ends_as_json(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.events import Actor
    from orange_core.explore.jobs import JobService

    ws = init_workspace(tmp_path / "orig", name="Orig", git=False)
    job = JobService(ws).create("explore", {}, actor=Actor.user("cli"))
    ws.close()
    copy = Path(shutil.copytree(ws.root, tmp_path / "copy")).resolve()
    monkeypatch.chdir(copy)
    asked = run_cli(["--json", "workspace", "new-id"])
    assert asked.exit_code == 1 and json.loads(asked.stdout)["error"]["code"] == "cli.confirmation_required"
    done = run_cli(["--json", "workspace", "new-id", "--yes"])
    assert done.exit_code == 0, done.output
    data = json.loads(done.stdout)
    assert data == {
        "path": str(copy),
        "name": "Orig",
        "workspace_id": data["workspace_id"],
        "from_workspace_id": ws.id,
        "jobs_marked": [job.id],
    }
    own = open_workspace(copy)
    own.close()
    assert own.id == data["workspace_id"] != ws.id
    nothing = run_cli(["workspace", "new-id", str(tmp_path / "nowhere"), "--yes"])
    assert nothing.exit_code == 1 and t("errors.cli.no_workspace", "en") in nothing.output
