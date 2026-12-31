"""A command works on the folder the user is in or named, never on another folder with the same id: the CLI
against the real server app (requests are forwarded to it in process)."""

from __future__ import annotations

import json
import shlex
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
from orange_core.workspace import (
    init_workspace,
    list_registered_workspaces,
    open_workspace,
    unregister_workspace,
)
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
    ws_id = list_registered_workspaces()[0].id
    paths = {"open_path": str(original), "requested_path": str(copy)}
    expected = t("errors.workspace.duplicate_id", lang, **paths, workspace_id=ws_id)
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
        refused.exit_code == 1
        and t("errors.workspace.id_listed", lang, path=str(original), workspace_id=ws_id) in refused.output
    )
    declined = run_cli(["workspace", "new-id", str(copy)], input="n\n")
    assert declined.exit_code == 1 and t("cli.workspace.new_id.aborted", lang) in declined.output
    assert str(original) in declined.output  # the question says who keeps the id
    done = run_cli(["workspace", "new-id", str(copy), "--yes"])
    assert done.exit_code == 0, done.output
    assert t("cli.workspace.new_id.same_name", lang, name="Orig", path=str(copy)) in done.output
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


def test_the_commands_the_messages_name_work(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when another project was in the folder before (its old entry has the same path)."""

    def command(text: str, start: str) -> list[str]:
        line = next(part for part in text.split("orange ") if part.startswith(start))
        return shlex.split(line.splitlines()[0].split(". To keep")[0])

    monkeypatch.chdir(tmp_path)
    start()
    alpha = make(tmp_path / "slot", "Alpha")
    shutil.move(alpha, tmp_path / "alpha-moved")
    beta = make(tmp_path / "slot", "Beta")
    copy = Path(shutil.copytree(beta, tmp_path / "copy")).resolve()
    refused = run_cli(["-w", str(copy), "point", "add", "x", "--no-draft"])
    done = run_cli([*command(refused.output, "workspace new-id"), "--yes"])
    assert done.exit_code == 0, done.output
    rename = command(done.output, "--workspace")
    assert rename[-1] == "NAME"
    assert run_cli([*rename[:-1], "Beta 2"]).exit_code == 0
    assert run_cli(["-w", "Beta 2", "point", "add", "in the copy", "--no-draft"]).exit_code == 0
    assert run_cli(["-w", "Beta", "point", "add", "in the original", "--no-draft"]).exit_code == 0
    assert ideas(copy) == ["in the copy"] and ideas(beta) == ["in the original"]

    # keep a copy instead of the folder on the list
    second = Path(shutil.copytree(beta, tmp_path / "second")).resolve()
    refused = run_cli(["-w", str(second), "point", "list"])
    remove = command(refused.output, "workspace remove")
    remove[-1] = remove[-1].rstrip(".")
    assert run_cli([*remove, "--yes"]).exit_code == 0
    assert run_cli(["-w", str(second), "point", "add", "kept", "--no-draft"]).exit_code == 0
    assert ideas(second) == ["in the original", "kept"] and ideas(beta) == ["in the original"]


def test_a_folder_replaced_while_the_command_starts_is_not_written_to(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    start()
    monkeypatch.chdir(tmp_path)
    alpha = make(tmp_path / "a", "Alpha")
    beta = make(tmp_path / "b", "Beta")
    ask = sdk.OrangeClient.open_workspace

    def swapped(self: Any, path: Any, **kwargs: Any) -> Any:
        shutil.move(alpha, tmp_path / "a-moved")
        shutil.move(beta, alpha)
        return ask(self, path, **kwargs)

    monkeypatch.setattr(sdk.OrangeClient, "open_workspace", swapped)
    result = run_cli(["-w", "Alpha", "point", "add", "for Alpha", "--no-draft"])
    taken = t("errors.workspace.folder_replaced", "en", name="Alpha", path=str(alpha), other_name="Beta")
    assert result.exit_code == 1 and taken in result.output
    assert ideas(alpha) == ideas(tmp_path / "a-moved") == []


def test_an_orphaned_job_is_decided_only_for_the_project_that_is_meant(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    start()
    original = make(tmp_path / "orig", "Orig")
    copy = Path(shutil.copytree(original, tmp_path / "copy")).resolve()
    other = make(tmp_path / "other", "Other")
    slot = make(tmp_path / "slot", "Before")
    shutil.move(slot, tmp_path / "slot-moved")
    now = make(tmp_path / "slot", "Now")
    ids = {w.name: w.id for w in list_registered_workspaces()}
    decided: list[tuple[str, str]] = []

    def orphans(*names: str) -> None:
        entries = [
            {
                "workspace_id": ids[n],
                "job_id": "J0001",
                "workspace_path": n,
                "kind": "explore",
                "decision": None,
            }
            for n in names
        ]
        monkeypatch.setattr(sdk.OrangeClient, "list_orphaned_jobs", lambda self: entries)

    def decide(self: Any, ws: str, job: str, decision: str) -> Any:
        decided.append((ws, job))
        return {"decision": decision}

    monkeypatch.setattr(sdk.OrangeClient, "decide_orphaned_job", decide)
    args = ["explore", "orphaned", "--abandon", "J0001"]
    orphans("Orig")
    monkeypatch.chdir(copy)  # the job is one of the original
    assert "orange workspace new-id" in run_cli(args).output
    monkeypatch.chdir(other)  # another project has no such job
    unclear = run_cli(args)
    assert t("errors.cli.explore.orphan_ambiguous", "en", id="J0001", projects="Orig") in unclear.output
    assert decided == []
    monkeypatch.chdir(tmp_path)  # outside a project the number is enough while only one has it
    assert run_cli(args).exit_code == 0 and decided.pop() == (ids["Orig"], "J0001")
    orphans("Before", "Now")  # a folder means the project that is in it, a name the project of that name
    assert run_cli(["-w", str(now), *args]).exit_code == 0 and decided.pop() == (ids["Now"], "J0001")
    assert run_cli(["-w", "Before", *args]).exit_code == 0 and decided.pop() == (ids["Before"], "J0001")
    assert run_cli(["-w", str(tmp_path / "nowhere"), *args]).exit_code == 1 and decided == []
    shutil.rmtree(original)  # where an orphaned job usually is: its folder cannot be reached
    orphans("Orig", "Now")
    assert run_cli(["-w", str(original), *args]).exit_code == 0 and decided.pop() == (ids["Orig"], "J0001")
    (other / "orange.toml").write_text("[project\n")  # it cannot be opened: named, it is still the one meant
    orphans("Other", "Now")
    assert run_cli(["-w", ids["Other"], *args]).exit_code == 0 and decided.pop() == (ids["Other"], "J0001")
    (slot / "orange.toml").write_text('schema_version = 1\n[project]\nname = "New"\n')
    orphans("Before", "Now")  # a folder with a project that cannot be told is neither of them
    assert run_cli(["-w", str(slot), *args]).exit_code == 1 and decided == []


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
        "chats_copied_from": None,
        "chats_left_with": None,
    }
    own = open_workspace(copy)
    own.close()
    assert own.id == data["workspace_id"] != ws.id
    nothing = run_cli(["workspace", "new-id", str(tmp_path / "nowhere"), "--yes"])
    assert nothing.exit_code == 1 and t("errors.cli.no_workspace", "en") in nothing.output


def make_relocated(root: Path, chat: str = "hello") -> tuple[Path, str]:
    """A project with a chat, whose cache is in Orange home."""
    import sqlite3

    from orange_core.cache_location import move_cache
    from orange_core.paths import home_paths

    orig = make(root, "Orig")
    wid = list_registered_workspaces()[0].id
    move_cache(orig, wid, "home")
    sessions = home_paths().workspace_cache(wid) / "sessions"
    sessions.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(sessions / "conversations.sqlite")
    conn.execute("CREATE TABLE messages (body TEXT)")
    conn.execute("INSERT INTO messages VALUES (?)", (chat,))
    conn.commit()
    conn.close()
    return orig, wid


@pytest.mark.parametrize("lang", LOCALES)
def test_new_id_cli_says_where_the_chats_are_in_both_languages(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    from orange_core.paths import home_paths

    monkeypatch.setenv("ORANGE_LOCALE", lang)
    orig, wid = make_relocated(tmp_path / "orig")
    copy = Path(shutil.copytree(orig, tmp_path / "copy")).resolve()
    third = Path(shutil.copytree(orig, tmp_path / "third")).resolve()

    def new_id(folder: Path, key: str, **params: Any) -> None:
        result = run_cli(["workspace", "new-id", str(folder), "--yes"])
        assert result.exit_code == 0, result.output
        keys = ("chats_copied", "chats_copied_missing", "chats_copied_replaced", "chats_left", "chats_left_own")
        said = [
            k for k in keys
            if t(f"cli.workspace.new_id.{k}", lang, name="Orig", path=str(folder), **params) in result.output
        ]
        assert said == [key], result.output

    cache = str(home_paths().workspace_cache(wid))
    new_id(third, "chats_left", other=str(orig), cache=cache)

    away = tmp_path / "away"
    shutil.move(orig, away)
    open_workspace(copy).close()  # copy takes cache over
    shutil.move(away, orig)
    new_id(orig, "chats_copied", other=str(copy), cache=cache)

    fourth = Path(shutil.copytree(copy, tmp_path / "fourth")).resolve()
    shutil.rmtree(copy)  # or its drive is not connected
    new_id(fourth, "chats_copied_missing", other=str(copy), cache=cache)

    fifth, wid = make_relocated(tmp_path / "fifth")
    cache = str(home_paths().workspace_cache(wid))
    old = fifth.rename(tmp_path / "fifth-old")
    shutil.copytree(old, fifth)
    open_workspace(fifth).close()
    assert unregister_workspace(wid)
    new_id(fifth, "chats_copied_replaced", other=str(fifth), cache=cache)
    sixth = Path(shutil.copytree(old, tmp_path / "sixth")).resolve()
    (sixth / ".orange-cache" / "sessions").mkdir(parents=True)  # by an older Orange, nobody knows where
    new_id(sixth, "chats_left_own", other=str(fifth), cache=cache)


@pytest.mark.parametrize("lang", LOCALES)
def test_cache_move_in_a_kept_copy_leaves_the_cache_of_the_original(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    from orange_core.paths import home_paths

    monkeypatch.setenv("ORANGE_LOCALE", lang)
    orig, wid = make_relocated(tmp_path / "orig")
    copy = Path(shutil.copytree(orig, tmp_path / "copy")).resolve()
    start()
    assert run_cli(["workspace", "remove", str(orig), "--yes"]).exit_code == 0
    assert run_cli(["-w", str(copy), "cache", "show"]).exit_code == 0
    orig.rename(tmp_path / "away")
    home = home_paths().workspace_cache(wid)
    moved = run_cli(["-w", str(copy), "cache", "move"])
    assert moved.exit_code == 1
    assert t("errors.cache.in_use", lang, workspace_root=str(orig), path=str(home)) in moved.output
    assert "hello" in (home / "sessions" / "conversations.sqlite").read_bytes().decode("latin1")


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("case", ["another drive", "in its place"])
def test_cache_move_back_and_again(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch, lang: str, case: str
) -> None:
    """Orange cannot tell whether the folder before is gone for good, and keeps the cache for it. That is no
    reason to refuse the next move."""
    from orange_core.paths import home_paths

    monkeypatch.setenv("ORANGE_LOCALE", lang)
    orig, wid = make_relocated(tmp_path / "orig")
    backup = Path(shutil.copytree(orig, tmp_path / "backup")).resolve()
    shutil.rmtree(orig)
    if case == "another drive":
        project, key = backup, "kept"
    else:
        project, key = backup.rename(orig), "kept_replaced"
    home = home_paths().workspace_cache(wid)
    start()
    back = run_cli(["-w", str(project), "cache", "move", "--back"])
    assert back.exit_code == 0, back.output
    assert t(f"cli.cache.moved.{key}", lang, path=str(home), other=str(orig)) in back.output
    chats = project / ".orange-cache" / "sessions" / "conversations.sqlite"
    assert "hello" in chats.read_bytes().decode("latin1")
    for _ in range(2):  # open and look
        shown = run_cli(["-w", str(project), "--json", "cache", "show"])
        assert json.loads(shown.stdout)["location"] == "workspace"
    again = run_cli(["-w", str(project), "cache", "move"])
    assert again.exit_code == 0, again.output
    assert "hello" in (home / "sessions" / "conversations.sqlite").read_bytes().decode("latin1")
    assert not (project / ".orange-cache").exists()


def test_discover_workspace_skips_unreadable_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_cli.state import discover_workspace

    ws_root = make(tmp_path / "outer", "Outer")
    mid = ws_root / "mid"
    leaf = mid / "leaf"
    leaf.mkdir(parents=True)
    real_is_file = Path.is_file

    def guarded(self: Path) -> bool:
        if self == mid / "orange.toml":
            raise PermissionError(13, "Permission denied", str(self))
        return real_is_file(self)

    monkeypatch.setattr(Path, "is_file", guarded)
    assert discover_workspace(leaf) == ws_root


@pytest.mark.skipif(
    __import__("os").name == "nt" or __import__("os").geteuid() == 0, reason="needs folder permissions"
)
@pytest.mark.parametrize("lang", LOCALES)
def test_unreadable_and_unwritable_cli_messages_without_tracebacks(
    tmp_path: Path, start: Any, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    import os

    from orange_core.config import load_project_config

    monkeypatch.setenv("ORANGE_LOCALE", lang)
    monkeypatch.chdir(tmp_path)
    start()
    proj = make(tmp_path / "a", "Alpha")
    wid = list_registered_workspaces()[0].id
    copy = Path(shutil.copytree(proj, tmp_path / "copy")).resolve()

    # 1. folder chmod 000: -w <path> -> config.unreadable; -w <id> / -w <name> -> folder_missing
    proj.chmod(0)
    try:
        res_path = run_cli(["-w", str(proj), "point", "list"])
        assert res_path.exit_code == 1 and "Traceback" not in res_path.output
        assert t(
            "errors.config.unreadable", lang, path=str(proj / "orange.toml"), error="Permission denied"
        ) in res_path.output

        missing_msg = t("errors.workspace.folder_missing", lang, name="Alpha", path=str(proj))
        for ref in (wid, "Alpha"):
            res = run_cli(["-w", ref, "point", "list"])
            assert res.exit_code == 1 and "Traceback" not in res.output
            assert missing_msg in res.output
    finally:
        proj.chmod(0o755)

    # 2. orange.toml chmod 000: -w <path>, -w <id>, -w <name>, and inside the folder -> config.unreadable
    toml = proj / "orange.toml"
    toml.chmod(0)
    try:
        unreadable_msg = t("errors.config.unreadable", lang, path=str(toml), error="Permission denied")
        for ref in (str(proj), wid, "Alpha"):
            res = run_cli(["-w", ref, "point", "list"])
            assert res.exit_code == 1 and "Traceback" not in res.output
            assert unreadable_msg in res.output, (ref, res.output)
        monkeypatch.chdir(proj)
        res_inside = run_cli(["point", "list"])
        assert res_inside.exit_code == 1 and "Traceback" not in res_inside.output
        assert unreadable_msg in res_inside.output
    finally:
        monkeypatch.chdir(tmp_path)
        toml.chmod(0o644)

    # 3. inside the folder when folder itself is chmod 000 -> config.unreadable, no traceback
    monkeypatch.chdir(proj)
    proj.chmod(0)
    try:
        res_cwd = run_cli(["point", "list"])
        assert res_cwd.exit_code == 1 and "Traceback" not in res_cwd.output
        assert "Permission denied" in res_cwd.output
    finally:
        proj.chmod(0o755)
        monkeypatch.chdir(tmp_path)

    # 4. chmod -R a-w copy -> orange workspace new-id -> workspace.new_id_failed
    for dirpath, dirnames, filenames in os.walk(copy, topdown=False):
        for name in filenames:
            (Path(dirpath) / name).chmod(0o444)
        for name in dirnames:
            (Path(dirpath) / name).chmod(0o555)
    copy.chmod(0o555)
    try:
        res_new_id = run_cli(["workspace", "new-id", str(copy), "--yes"])
        assert res_new_id.exit_code == 1 and "Traceback" not in res_new_id.output
        expected_fail = t(
            "errors.workspace.new_id_failed", lang, path=str(copy), error="Permission denied"
        )
        assert expected_fail in res_new_id.output, res_new_id.output
        assert load_project_config(copy / "orange.toml").project.workspace_id == wid
    finally:
        copy.chmod(0o755)
        for dirpath, dirnames, filenames in os.walk(copy):
            for name in dirnames:
                (Path(dirpath) / name).chmod(0o755)
            for name in filenames:
                (Path(dirpath) / name).chmod(0o644)
