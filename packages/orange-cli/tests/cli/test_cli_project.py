"""init / web / server / config / doctor / export / migrate, in en and zh-CN (self: test_cli_self.py)."""

from __future__ import annotations

import json
import shutil
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx
from orange_cli import __version__, sdk
from orange_cli.commands import project
from orange_cli.testing import BASE_URL, WORKSPACE_ID, FakeServer, make_workspace, run_cli, write_server_json
from orange_core.i18n import t
from orange_core.venues import ccf

LOCALES = ["en", "zh-CN"]


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def server(orange_home: Path, ws: Path) -> Iterator[FakeServer]:
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "Demo project", "path": str(ws)})
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


# ============================================================================================
# init
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_init_creates_workspace_locally(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.chdir(tmp_path)
    target = tmp_path / "thesis"
    result = run_cli(["init", str(target), "--name", "Thesis", "--no-git", "--locale", lang, "--lang", lang])
    assert result.exit_code == 0, result.output
    assert (target / "orange.toml").is_file() and (target / ".orange" / "events").is_dir()
    assert t("workspace.init.created", lang, name="Thesis", path=str(target.resolve())) in result.output
    assert t("workspace.init.git.skipped", lang) in result.output
    assert t("cli.init.next_steps", lang) in result.output
    from orange_core.config import load_project_config

    assert load_project_config(target / "orange.toml").locale.ui_locale == lang
    # a second init of the same folder is refused with a localized message
    again = run_cli(["init", str(target), "--no-git", "--lang", lang])
    assert again.exit_code == 1
    assert t("errors.workspace.already_exists", lang) in again.output


def test_init_answers_in_the_new_workspace_language(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: `orange init ws --locale zh-CN` printed its messages in English, although every
    later command in that workspace speaks Chinese; an explicit --lang still wins."""
    monkeypatch.chdir(tmp_path)
    result = run_cli(["init", "ws", "--name", "演示", "--no-git", "--locale", "zh-CN"])
    assert result.exit_code == 0, result.output
    assert t("cli.init.next_steps", "zh-CN") in result.output
    assert t("cli.init.next_steps", "en") not in result.output
    result = run_cli(["init", "ws2", "--no-git", "--locale", "zh-CN", "--lang", "en"])
    assert t("cli.init.next_steps", "en") in result.output


def test_init_json_and_default_locale_from_env(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORANGE_LOCALE", "zh_CN.UTF-8")
    result = run_cli(["--json", "init", "--no-git"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert data["path"] == str(tmp_path.resolve()) and data["locale"] == "zh-CN" and data["git"] == "skipped"
    assert sorted(data) == ["git", "locale", "name", "path", "storage_warnings", "workspace_id"]


def test_init_rejects_unknown_locale(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = run_cli(["init", "--no-git", "--locale", "fr"])
    assert result.exit_code == 1
    assert t("errors.cli.invalid_locale", "en", value="fr") in result.output


# ============================================================================================
# web
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_web_no_open_prints_single_use_link(server: FakeServer, lang: str) -> None:
    code = server.json("POST", "/auth/code", {"code": "one-time-abc", "expires_at": "2026-11-27T12:05:00Z"})
    result = run_cli(["web", "--no-open", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert code.calls.last.request.headers["X-Orange-Client"] == "cli"
    assert f"{BASE_URL}/w/{server.ws}?code=one-time-abc" in result.output
    assert t("cli.web.single_use_warning", lang) in result.output


def test_web_opens_browser_without_printing_code(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    server.json("POST", "/auth/code", {"code": "one-time-xyz"})
    opened: list[str] = []
    monkeypatch.setattr(project, "open_browser", lambda url: opened.append(url) or True)
    result = run_cli(["web"])
    assert result.exit_code == 0, result.output
    assert opened == [f"{BASE_URL}/w/{server.ws}?code=one-time-xyz"]
    assert "one-time-xyz" not in result.output
    assert t("cli.web.opened", "en", url=f"{BASE_URL}/w/{server.ws}") in result.output


def test_web_falls_back_when_browser_fails(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # outside any workspace → root page
    monkeypatch.setattr(project, "open_browser", lambda url: False)
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/auth/code", {"code": "c0de"})
        result = run_cli(["--json", "web"])
    data = json.loads(result.stdout)
    assert data == {"url": f"{BASE_URL}/", "opened": False, "login_url": f"{BASE_URL}/?code=c0de"}


# ============================================================================================
# server
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_server_status_running_and_stopped(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.chdir(tmp_path)
    result = run_cli(["server", "status", "--lang", lang])
    assert result.exit_code == 3
    assert t("cli.server.stopped", lang) in result.output
    with FakeServer(orange_home):
        result = run_cli(["server", "status", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.server.running", lang) in result.output and BASE_URL in result.output


def test_server_status_incompatible(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home, version={"api_version": sdk.API_VERSION + 1, "version": "2.0.0"}):
        result = run_cli(["--json", "server", "status"])
    assert result.exit_code == 3
    data = json.loads(result.stdout)
    assert data["running"] is True and data["compatible"] is False
    assert "2.0.0" in data["error"]


@pytest.mark.parametrize("command", [["server", "status"], ["doctor"]])
@pytest.mark.parametrize("lang", LOCALES)
def test_a_server_from_another_version_is_named_with_what_to_do(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str, command: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home, version={"api_version": sdk.API_VERSION - 1, "version": "0.9.0"}):
        result = run_cli([*command, "--lang", lang])
    text = "".join(result.output.split())
    assert result.exit_code != 0 and "0.9.0" in text
    assert "".join(t("cli.hint.cli.server_incompatible", lang).split()) in text


def test_server_start_existing_and_spawned(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home):
        result = run_cli(["server", "start"])
    assert result.exit_code == 0
    assert t("cli.server.already_running", "en") in result.output

    (orange_home / "server.json").unlink()

    class Proc:
        def poll(self) -> None:
            write_server_json(orange_home)

    monkeypatch.setattr(sdk, "spawn_server", lambda home: Proc())
    monkeypatch.setattr(sdk, "_sleep", lambda s: None)
    with respx.mock(base_url=BASE_URL + "/api") as router:
        router.get("/version").mock(
            return_value=httpx.Response(200, json={"api_version": sdk.API_VERSION, "version": "0.1.0"})
        )
        result = run_cli(["server", "start", "--lang", "zh-CN"])
    assert result.exit_code == 0, result.output
    assert t("cli.server.starting", "zh-CN") in result.output
    assert t("cli.server.started", "zh-CN") in result.output


def test_server_start_failure_exit_code(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)

    class Proc:
        def poll(self) -> int:
            return 1

    monkeypatch.setattr(sdk, "spawn_server", lambda home: Proc())
    result = run_cli(["server", "start", "--lang", "zh-CN"])
    assert result.exit_code == 3
    log = str(orange_home / "cache" / "server-start.log")
    assert t("errors.cli.server_start_failed", "zh-CN", exit_code=1, log=log) in result.output
    assert t("cli.hint.cli.server_start_failed", "zh-CN") in result.output


@pytest.mark.parametrize("outcome", ["stopped", "not_running", "timeout", "unresponsive"])
def test_server_stop_messages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path, outcome: str) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(project, "stop_server", lambda home, force=False: outcome)
    result = run_cli(["server", "stop", "--lang", "zh-CN"])
    assert result.exit_code == (0 if outcome in ("stopped", "not_running") else 1)
    assert t(f"cli.server.stop.{outcome}", "zh-CN") in result.output


# ============================================================================================
# config
# ============================================================================================

CONFIG = {
    "schema_version": 1,
    "project": {
        "workspace_id": "11111111-2222-4333-8444-555555555555",
        "name": "Demo project",
        "created_at": "2026-11-27T10:00:00Z",
    },
    "locale": {"ui_locale": "en", "agent_language": "en", "paper_language": "en"},
    "budget": {"currency": "CNY", "usd_to_cny": 7.2, "project_limit": None, "explore_window": 50.0},
    "explore": {"max_rounds": 10, "top_k": 3},
}


def test_config_show_project_toml_and_key(server: FakeServer) -> None:
    server.json("GET", server.wpath("/config"), CONFIG)
    result = run_cli(["config", "show"])
    assert result.exit_code == 0, result.output
    assert "[budget]" in result.output and 'currency = "CNY"' in result.output
    result = run_cli(["config", "show", "explore.max_rounds"])
    assert result.output.strip() == "10"
    result = run_cli(["--json", "config", "show", "budget"])
    assert json.loads(result.stdout)["usd_to_cny"] == 7.2
    result = run_cli(["config", "show", "nope.key", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.cli.config.unknown_key", "zh-CN", key="nope.key") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_config_set_project(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/config"), CONFIG)
    patch = server.json("PATCH", server.wpath("/config"), CONFIG)
    result = run_cli(["config", "set", "explore.max_rounds", "20", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(patch) == {"explore": {"max_rounds": 20}}
    assert (
        t(
            "cli.config.set_done",
            lang,
            key="explore.max_rounds",
            value="20",
            scope=t("cli.scope.project", lang),
        )
        in result.output
    )
    run_cli(["config", "set", "budget.project_limit", "null"])
    assert body(patch) == {"budget": {"project_limit": None}}
    result = run_cli(["config", "set", "venues.systems", '["ccf", "cas"]', "--lang", lang])
    assert body(patch) == {"venues": {"systems": ["ccf", "cas"]}}
    # a real setting that orange.toml does not spell out yet is not a typo
    assert t("cli.config.new_key_warning", lang, key="venues.systems") not in result.output
    result = run_cli(["config", "set", "venues.sytems", '["ccf"]', "--lang", lang])
    assert t("cli.config.new_key_warning", lang, key="venues.sytems") in result.output
    run_cli(["config", "set", "project.name", "Plain text"])
    assert body(patch) == {"project": {"name": "Plain text"}}


def test_config_set_invalid_value_from_server(server: FakeServer) -> None:
    server.json("GET", server.wpath("/config"), CONFIG)
    server.error("PATCH", server.wpath("/config"), "config.invalid", 422, "explore.max_rounds: must be >= 1")
    result = run_cli(["config", "set", "explore.max_rounds", "0", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.config.invalid", "zh-CN") in result.output
    assert "explore.max_rounds: must be >= 1" in result.output


def test_config_app_scope_is_local(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = run_cli(["config", "set", "--app", "locale.ui_locale", "zh-CN"])
    assert result.exit_code == 0, result.output
    from orange_core.config import load_app_config

    assert load_app_config().locale.ui_locale == "zh-CN"
    # the app default now localizes the CLI outside workspaces
    result = run_cli(["config", "show", "--app"])
    assert "[locale]" in result.output
    assert t("cli.help.orange", "zh-CN") in run_cli(["--help"]).output
    bad = run_cli(["config", "set", "--app", "server.port", "99999"])
    assert bad.exit_code == 1
    assert t("errors.config.invalid", "zh-CN") in bad.output


APP_CONFIG = {
    "schema_version": 1,
    "locale": {"ui_locale": "en", "agent_language": "en", "paper_language": "en"},
    "models": {"roles": {}, "panels": {}, "fallbacks": {}},
    "providers": {},
    "apis": {},
    "server": {"port": 0},
    "telemetry": {"crash_reports": False},
}


@pytest.mark.parametrize("lang", LOCALES)
def test_config_app_goes_through_the_running_server(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    """Contract: with a server running, `config set --app` is `PATCH /api/config` (the server saves
    config.toml and refreshes its own copy); `config show --app` reads `GET /api/config`."""
    monkeypatch.chdir(tmp_path)
    config = orange_home / "config.toml"
    updated = {**APP_CONFIG, "locale": {**APP_CONFIG["locale"], "ui_locale": "zh-CN"}}
    with FakeServer(orange_home) as server:
        get = server.json("GET", "/config", APP_CONFIG)
        patch = server.json("PATCH", "/config", updated)
        result = run_cli(["config", "set", "--app", "locale.ui_locale", "zh-CN", "--lang", lang])
        assert result.exit_code == 0, result.output
        assert body(patch) == {"locale": {"ui_locale": "zh-CN"}}
        assert patch.calls.last.request.headers["X-Orange-Client"] == "cli"
        assert (
            t(
                "cli.config.set_done",
                lang,
                key="locale.ui_locale",
                value="zh-CN",
                scope=t("cli.scope.app", lang),
            )
            in result.output
        )
        assert t("cli.config.new_key_warning", lang, key="locale.ui_locale") not in result.output
        assert not config.exists()  # written by the server, not by the CLI
        shown = run_cli(["config", "show", "--app", "server.port"])
        assert shown.exit_code == 0 and shown.output.strip() == "0"
        assert get.called
        data = json.loads(run_cli(["--json", "config", "set", "--app", "models.roles.judge", "x:y"]).stdout)
        assert data["locale"]["ui_locale"] == "zh-CN"
        assert body(patch) == {"models": {"roles": {"judge": "x:y"}}}
        server.error("PATCH", "/config", "config.invalid", 422, "server.port: must be <= 65535")
        bad = run_cli(["config", "set", "--app", "server.port", "99999", "--lang", lang])
    assert bad.exit_code == 1
    assert t("errors.config.invalid", lang) in bad.output
    assert "server.port: must be <= 65535" in bad.output


@pytest.mark.parametrize("lang", LOCALES)
def test_config_set_app_refused_by_a_server_without_the_endpoint(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    """A server keeps the app settings in memory and would save its stale copy over config.toml:
    with an (older) server that has no `/api/config`, or one of another API version, the CLI
    refuses instead of writing the file behind its back."""
    monkeypatch.chdir(tmp_path)
    config = orange_home / "config.toml"
    with FakeServer(orange_home) as server:
        server.error("GET", "/config", "not_found", 404, "Not Found")
        server.error("PATCH", "/config", "not_found", 404, "Not Found")
        result = run_cli(["config", "set", "--app", "locale.ui_locale", "zh-CN", "--lang", lang])
        assert result.exit_code == 1
        assert t("errors.cli.config.server_running", lang) in result.output
        # reading still works (from config.toml)
        shown = run_cli(["config", "show", "--app", "locale.ui_locale"])
        assert shown.exit_code == 0 and shown.output.strip() == "en"
    assert not config.exists()
    # a server of another API version is just as live
    with FakeServer(orange_home, version={"api_version": 99, "version": "9.0.0"}):
        result = run_cli(["--json", "config", "set", "--app", "locale.ui_locale", "zh-CN"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "cli.config.server_running"
    assert not config.exists()


# ============================================================================================
# doctor
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_doctor_merges_local_and_server_checks(server: FakeServer, lang: str) -> None:
    route = server.json(
        "GET",
        "/doctor",
        {
            "checks": [
                {"id": "keyring", "status": "ok", "message": "macOS Keychain"},
                {"id": "orphaned_jobs", "status": "warning", "message": "1 orphaned job"},
            ]
        },
    )
    result = run_cli(["doctor", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["workspace"] == server.ws
    # the server words its messages in the interface language (they were in its default, English)
    assert route.calls.last.request.url.params["locale"] == lang
    out = result.output
    for check in (
        "home",
        "app_config",
        "workspace",
        "schema",
        "storage",
        "server",
        "keyring",
        "orphaned_jobs",
    ):
        assert t(f"cli.doctor.check.{check}", lang) in out
    assert "1 orphaned job" in out
    assert t("cli.doctor.summary", lang, failed=0, warned=1) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_doctor_names_the_scope_of_repeated_server_checks(server: FakeServer, lang: str) -> None:
    """The server checks the search index and orphaned jobs both for Orange home and for the
    workspace; the two rows had the same label."""
    server.json(
        "GET",
        "/doctor",
        {
            "checks": [
                {"id": "index", "status": "ok", "message": "home index ok", "details": {"scope": "home"}},
                {"id": "orphaned_jobs", "status": "ok", "message": "none", "details": {"scope": "home"}},
                {
                    "id": "index",
                    "status": "ok",
                    "message": "project index ok",
                    "details": {"workspace_id": server.ws, "path": "/x"},
                },
                {"id": "tex", "status": "info", "message": "TeX found", "details": {}},
            ]
        },
    )
    out = run_cli(["doctor", "--lang", lang]).output
    name = t("cli.doctor.check.index", lang)
    home = t("cli.doctor.scoped", lang, check=name, scope=t("cli.doctor.scope.home", lang))
    project = t("cli.doctor.scoped", lang, check=name, scope=t("cli.doctor.scope.project", lang))
    rows = [line for line in out.splitlines() if "index ok" in line]
    assert home in rows[0] and project in rows[1]
    # a check that appears once keeps its plain label
    orphaned = t("cli.doctor.check.orphaned_jobs", lang)
    assert (
        orphaned in out and t("cli.doctor.scope.home", lang) not in out.split(orphaned, 1)[1].splitlines()[0]
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_doctor_in_copy_omits_open_original(
    orange_home: Path, ws: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    copy = shutil.copytree(ws, ws.parent / "copy")
    monkeypatch.chdir(copy)
    with FakeServer(orange_home) as server:
        server.error(
            "POST", "/workspaces", "workspace.duplicate_id", 409,
            workspace_id=server.ws, open_path=str(ws), requested_path=str(copy),
        )
        original = {"workspace_id": server.ws, "workspace_name": "Demo project", "path": str(ws)}
        rows = [
            {"id": key, "status": "ok", "message": str(ws), "details": original}
            for key in ("cache", "state_mirror", "orphaned_jobs")
        ]
        report = server.json("GET", "/doctor", {"checks": [{"id": "index", "status": "ok"}, *rows]})
        result = run_cli(["--json", "doctor", "--lang", lang])
        assert result.exit_code == 1
        assert "workspace" not in report.calls.last.request.url.params
        data = json.loads(result.stdout)
    assert data.keys() == {"ok", "checks"} and data["ok"] is False
    refusal = next(c for c in data["checks"] if c["id"] == "workspace_server")
    assert refusal["status"] == "fail" and str(ws) in refusal["message"]
    assert all(str(ws) not in json.dumps(c) for c in data["checks"] if c != refusal)
    assert [c["id"] for c in data["checks"] if c["source"] == "server"] == ["index"]


@pytest.mark.parametrize("lang", LOCALES)
def test_doctor_outside_names_open_projects(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.chdir(tmp_path)
    a = {"workspace_id": "a", "workspace_name": "Lab", "path": "/east/lab"}
    b = {"workspace_id": "b", "workspace_name": "Lab", "path": "/west/lab"}
    c = {"workspace_id": "c", "workspace_name": "Thesis", "path": "/docs/thesis"}
    rows = [
        {"id": "index", "status": "ok", "message": "east", "details": a},
        {"id": "index", "status": "ok", "message": "west", "details": b},
        {"id": "state_mirror", "status": "ok", "message": "mirror", "details": a},
        {"id": "cache", "status": "ok", "message": "cache", "details": c},
    ]
    with FakeServer(orange_home) as server:
        report = server.json("GET", "/doctor", {"checks": rows})
        result = run_cli(["doctor", "--lang", lang])
        assert "workspace" not in report.calls.last.request.url.params
        data = json.loads(run_cli(["--json", "doctor", "--lang", lang]).stdout)
    assert result.exit_code == 0, result.output
    assert t("cli.doctor.scope.project", lang) not in result.output
    for row in rows:
        line = next(line for line in result.output.splitlines() if line.rstrip().endswith(row["message"]))
        assert row["details"]["workspace_name"] in line
        assert (row["details"]["path"] in line) == (row["details"] != c)
    assert [r for r in data["checks"] if r["source"] == "server"] == [
        {**row, "source": "server"} for row in rows
    ]


@pytest.mark.parametrize("lang", LOCALES)
def test_doctor_only_merges_matching_project_checks(server: FakeServer, lang: str) -> None:
    here = {"workspace_id": server.ws, "workspace_name": "Demo project"}
    other = {"workspace_id": "other", "workspace_name": "Thesis"}
    rows = [
        {"id": "schema", "status": "ok", "message": "already checked", "details": here},
        {"id": "schema", "status": "ok", "message": "other schema", "details": other},
        {"id": "index", "status": "ok", "message": "local index", "details": here},
        {"id": "index", "status": "ok", "message": "other index", "details": other},
    ]
    server.json("GET", "/doctor", {"checks": rows})
    result = run_cli(["doctor", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "already checked" not in result.output
    assert t("cli.doctor.scope.project", lang) in next(
        line for line in result.output.splitlines() if "local index" in line
    )
    for message in ("other schema", "other index"):
        assert "Thesis" in next(line for line in result.output.splitlines() if message in line)


def test_doctor_reports_server_failure(orange_home: Path, ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Proc:
        def poll(self) -> int:
            return 2

    monkeypatch.setattr(sdk, "spawn_server", lambda home: Proc())
    result = run_cli(["--json", "doctor"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["ok"] is False
    server_check = next(c for c in data["checks"] if c["id"] == "connection")
    assert server_check["status"] == "fail" and "2" in server_check["message"]


@pytest.mark.parametrize("lang", LOCALES)
def test_doctor_keeps_reporting_when_the_server_refuses_the_workspace(
    orange_home: Path, ws: Path, lang: str
) -> None:
    """Regression: an invalid orange.toml made the server refuse the workspace and doctor printed
    only that one error instead of its report."""
    with FakeServer(orange_home) as server:
        server.error("POST", "/workspaces", "config.invalid", 422, "explore.max_rounds: not an integer")
        rows = [
            {"id": "keyring", "status": "ok", "message": "ok"},
            {"id": "state_mirror", "status": "error", "details": {"workspace_id": "other"}},
        ]
        route = server.json("GET", "/doctor", {"checks": rows})
        result = run_cli(["doctor", "--lang", lang])
        assert result.exit_code == 1
        assert "workspace" not in route.calls.last.request.url.params
        assert t("cli.doctor.check.workspace_server", lang) in result.output
        assert t("errors.config.invalid", lang) in result.output
        assert t("cli.doctor.check.keyring", lang) in result.output  # the server's own checks
        assert t("cli.doctor.check.home", lang) in result.output  # and the local ones
        data = json.loads(run_cli(["--json", "doctor"]).stdout)
    assert data["ok"] is False
    failed = [c for c in data["checks"] if c["status"] == "fail"]
    assert [c["id"] for c in failed] == ["workspace_server"]


def test_doctor_unreadable_project_is_not_outside_a_project(server: FakeServer, ws: Path) -> None:
    (ws / "orange.toml").write_text("[broken", encoding="utf-8")
    rows = [
        {"id": "index", "status": "ok"},
        {"id": "cache", "status": "ok", "details": {"workspace_id": "other"}},
    ]
    server.json("GET", "/doctor", {"checks": rows})
    data = json.loads(run_cli(["--json", "doctor"]).stdout)
    assert data["ok"] is False
    assert [c["id"] for c in data["checks"] if c["source"] == "server"] == ["index"]


def test_doctor_falls_back_to_general_server_checks(orange_home: Path, ws: Path) -> None:
    with FakeServer(orange_home) as server:
        server.json("POST", "/workspaces", {"id": server.ws, "path": str(ws)})

        def doctor(request: httpx.Request) -> httpx.Response:
            if "workspace" in request.url.params:
                return httpx.Response(500, json={"error": {"code": "internal", "message": "boom"}})
            rows = [
                {"id": "keyring", "status": "ok"},
                {"id": "state_mirror", "status": "ok", "details": {"workspace_id": server.ws}},
            ]
            return httpx.Response(200, json={"checks": rows})

        route = server.route("GET", "/doctor").mock(side_effect=doctor)
        data = json.loads(run_cli(["--json", "doctor"]).stdout)
    assert route.call_count == 2
    ids = {c["id"]: c["status"] for c in data["checks"]}
    assert ids["workspace_server"] == "fail" and ids["keyring"] == "ok" and data["ok"] is False
    assert "state_mirror" not in ids


def test_doctor_reports_an_id_edited_by_hand(orange_home: Path, ws: Path) -> None:
    """It is no UUID and so no name of a cache in Orange home; the report must still be printed."""
    toml = ws / "orange.toml"
    toml.write_text(toml.read_text(encoding="utf-8").replace(WORKSPACE_ID, "my-project"), encoding="utf-8")
    assert "my-project" in toml.read_text(encoding="utf-8")
    with FakeServer(orange_home) as server:
        server.error("POST", "/workspaces", "config.invalid", 422, "project.workspace_id: not a UUID")
        server.json("GET", "/doctor", {"checks": []})
        data = json.loads(run_cli(["--json", "doctor"]).stdout)
    assert [c["id"] for c in data["checks"] if c["status"] == "fail"] == ["schema", "workspace_server"]
    assert "cache" in {c["id"] for c in data["checks"]}


def test_doctor_warns_about_a_newer_event_log(server: FakeServer, ws: Path) -> None:
    from orange_core.clock import utcnow
    from orange_core.events.envelope import ENVELOPE_VERSION

    events = ws / ".orange" / "events"
    events.mkdir(parents=True, exist_ok=True)
    path = events / "2026-12.jsonl"
    newer = json.dumps(
        {
            "v": ENVELOPE_VERSION + 1,
            "seq": 99,
            "id": "evt_newer",
            "ts": utcnow().isoformat(),
            "type": "point.pinned",
            "actor": {"kind": "system", "id": "test"},
            "data": {},
        }
    )
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(newer + "\n")
    server.json("GET", "/doctor", {"checks": []})
    data = json.loads(run_cli(["--json", "doctor"]).stdout)
    check = next(c for c in data["checks"] if c["id"] == "events")
    assert check["status"] == "warn"
    assert str(ENVELOPE_VERSION + 1) in check["message"]


def test_doctor_rebuild_requires_stopped_server(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.workspace import init_workspace

    root = tmp_path / "real"
    init_workspace(root, name="Real", git=False).close()
    monkeypatch.chdir(root)
    with FakeServer(orange_home):
        refused = run_cli(["doctor", "--rebuild"])
    assert refused.exit_code == 1
    assert t("errors.cli.doctor.server_running", "en") in refused.output
    (orange_home / "server.json").unlink()
    result = run_cli(["doctor", "--rebuild", "--lang", "zh-CN"])
    assert result.exit_code == 0, result.output
    assert t("cli.doctor.rebuilt", "zh-CN", seq=1) in result.output


# ============================================================================================
# export / migrate / self update
# ============================================================================================


def test_export_zip_contents(tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_core.workspace import init_workspace

    root = tmp_path / "proj"
    init_workspace(root, name="Proj", git=False).close()
    files = {
        "direction/direction.md": "My direction",
        "points/P0001-x/point.md": "card",
        "references/pdf/paper.pdf": "PDF",
        "references/parsed/paper.json": "{}",
        "references/notes/n.md": "note",
        "experiments/E0001/code/train.py": "print()",
        "experiments/E0001/run.json": "{}",
        ".orange-cache/state.db": "x",
        ".git/HEAD": "ref",
        "data/raw/a.csv": "1,2",
        ".DS_Store": "junk",
    }
    for rel, text in files.items():
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (root / "outside-link").symlink_to(tmp_path)
    monkeypatch.chdir(root)
    out = tmp_path / "out" / "export.zip"
    result = run_cli(["export", "--out", str(out), "--lang", "zh-CN"])
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(out) as zf:
        names = set(zf.namelist())
        manifest = json.loads(zf.read("orange-export.json"))
    expected_in = {
        "proj/orange.toml",
        "proj/ORANGE.md",
        "proj/direction/direction.md",
        "proj/points/P0001-x/point.md",
        "proj/references/notes/n.md",
        "proj/experiments/E0001/run.json",
        "proj/data/raw/a.csv",
    }
    assert expected_in <= names
    assert any(n.startswith("proj/.orange/events/") and n.endswith(".jsonl") for n in names)
    for excluded in (
        "pdf/paper.pdf",
        "parsed/paper.json",
        "code/train.py",
        "state.db",
        ".git/HEAD",
        ".DS_Store",
        "outside-link",
    ):
        assert not any(n.endswith(excluded) for n in names), excluded
    assert not any(n.endswith("/.lock") for n in names)
    assert manifest["name"] == "Proj" and manifest["format"] == 1 and manifest["root"] == "proj"
    assert t("cli.export.symlinks", "zh-CN", count=1) in result.output
    assert str(out.resolve()) in result.output


def test_export_include_git_and_default_name(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_workspace(tmp_path / "proj")
    (root / ".git").mkdir()
    (root / ".git" / "HEAD").write_text("ref", encoding="utf-8")
    monkeypatch.chdir(root)
    dest = tmp_path / "exports"
    dest.mkdir()
    result = run_cli(["--json", "export", "-o", str(dest), "--include-git"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.stdout)
    assert Path(data["path"]).parent == dest.resolve() and data["path"].endswith(".orange.zip")
    with zipfile.ZipFile(data["path"]) as zf:
        assert "proj/.git/HEAD" in zf.namelist()
    assert data["files"] == 2


def test_export_default_goes_next_to_the_workspace_and_skips_old_exports(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: the default archive was written into the workspace (cwd) and the next export
    swallowed it, so archives grew with every run."""
    root = make_workspace(tmp_path / "proj")
    (root / "notes").mkdir()
    (root / "notes" / "a.md").write_text("a", encoding="utf-8")
    # leftovers of earlier exports kept inside the workspace (e.g. with --out .)
    (root / "proj-20260101-000000.orange.zip").write_bytes(b"old archive")
    (root / "notes" / ".proj-x.orange.zip.abc123.tmp").write_bytes(b"partial")
    monkeypatch.chdir(root / "notes")
    paths = []
    for _ in range(2):
        result = run_cli(["--json", "export"])
        assert result.exit_code == 0, result.output
        paths.append(Path(json.loads(result.stdout)["path"]))
    for path in paths:
        assert path.parent == tmp_path.resolve() and path.name.endswith(".orange.zip")
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
        assert "proj/notes/a.md" in names
        assert not any(n.endswith(".orange.zip") or n.endswith(".tmp") for n in names), names
    assert sorted(p.name for p in root.rglob("*.orange.zip")) == ["proj-20260101-000000.orange.zip"]
    # outside the workspace the archive still goes to the current directory
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    result = run_cli(["--json", "--workspace", str(root), "export"])
    assert Path(json.loads(result.stdout)["path"]).parent == elsewhere.resolve()


@pytest.mark.parametrize("lang", LOCALES)
def test_migrate_reports_schema(ws: Path, lang: str) -> None:
    result = run_cli(["migrate", "--dry-run", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.migrate.version", lang, version=1, supported=1) in result.output
    assert t("cli.migrate.status.current", lang) in result.output
    assert t("cli.migrate.dry_run", lang) in result.output


def test_migrate_newer_workspace(ws: Path) -> None:
    toml = ws / "orange.toml"
    toml.write_text(
        toml.read_text(encoding="utf-8").replace("schema_version = 1", "schema_version = 7"), encoding="utf-8"
    )
    result = run_cli(["--json", "migrate"])
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert (data["schema_version"], data["status"], data["migrations"]) == (7, "newer", [])


def test_migrate_needs_workspace(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    result = run_cli(["migrate", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.cli.no_workspace", "zh-CN") in result.output
    assert t("cli.hint.cli.no_workspace", "zh-CN") in result.output


def _install_record(home: Path, **values: str) -> None:
    """``runtime/install.toml`` as packaging/install.sh writes it."""
    record = home / "runtime" / "install.toml"
    record.parent.mkdir(parents=True, exist_ok=True)
    keys = ("mirror", "pypi_mirror", "python_mirror", "uv_mirror")
    body = "".join(f'{k} = "{values.get(k, "")}"\n' for k in keys)
    record.write_text('schema_version = 1\norange_version = "0.1.0"\n' + body, encoding="utf-8")


@pytest.mark.parametrize("lang", LOCALES)
def test_doctor_shows_the_mirrors_in_effect(server: FakeServer, orange_home: Path, lang: str) -> None:
    server.json("GET", "/doctor", {"checks": []})
    data = json.loads(run_cli(["--json", "doctor"]).stdout)
    check = next(c for c in data["checks"] if c["id"] == "mirrors")
    assert check["status"] == "info"
    assert check["message"] == t("cli.doctor.msg.mirrors_none", "en")

    from orange_core.mirrors import PRESETS

    cn = PRESETS["cn"]
    _install_record(orange_home, mirror="cn", pypi_mirror=cn.pypi_index, python_mirror=cn.python_downloads)
    (orange_home / "config.toml").write_text(
        '[mirrors]\nhf_endpoint = "https://hf.example"\n', encoding="utf-8"
    )
    result = run_cli(["doctor", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("cli.doctor.check.mirrors", lang) in out
    assert cn.pypi_index in out and "https://hf.example" in out and cn.modelscope_endpoint in out
    for source in ("installer", "config"):
        assert t(f"cli.doctor.mirror.source.{source}", lang) in out
    assert t("cli.doctor.mirror.source.preset", lang, preset="cn") in out
    assert t("cli.doctor.summary", lang, failed=0, warned=0) in out  # information only


def test_version_flag() -> None:
    result = run_cli(["--version"])
    assert result.exit_code == 0 and result.output.strip() == f"orange {__version__}"


def test_workspace_option_by_path_and_registry(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from orange_core.workspace import init_workspace

    root = tmp_path / "reg"
    ws = init_workspace(root, name="Registered", git=False, locale="zh-CN")
    ws_id = ws.id
    ws.close()
    monkeypatch.chdir(tmp_path)
    # by path, by registry id and by name; the workspace ui_locale (zh-CN) localizes output
    for ref in (str(root), ws_id, "Registered"):
        result = run_cli(["migrate", "-w", ref])
        assert t("cli.migrate.status.current", "zh-CN") in result.output, ref
    result = run_cli(["migrate", "--workspace", str(tmp_path / "missing")])
    assert result.exit_code == 1


def test_init_mentions_the_ccf_download_but_never_downloads_by_itself(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "orange_cli.state.ensure_server", lambda *a, **k: pytest.fail("init must not contact a server")
    )
    for lang in LOCALES:
        result = run_cli(["init", f"ws-{lang}", "--no-git", "--lang", lang])
        assert result.exit_code == 0, result.output
        assert " ".join(t("cli.init.ccf_hint", lang).split()) in " ".join(result.output.split())


@pytest.mark.parametrize("lang", LOCALES)
def test_init_download_ccf_opt_in(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    """``--download-ccf`` (plan D9 "初始化时下载"): the new workspace is opened on the server and the CCF
    list is downloaded there; a failure is a warning and the workspace still exists."""
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home) as fake:
        opened = fake.json("POST", "/workspaces", {"id": fake.ws, "name": "ws", "path": str(tmp_path / "ws")})
        result_ccf = {"system": "ccf", "edition": "7th", "count": 640, "total": 640, "warnings": []}
        download = fake.json(
            "POST", "/venues/downloads/ccf", {"results": [result_ccf], "report": {}, "items": []}, status=201
        )
        result = run_cli(["init", "ws", "--no-git", "--download-ccf", "--lang", lang])
        assert result.exit_code == 0, result.output
        assert body(opened)["path"] == str((tmp_path / "ws").resolve())
        assert body(download) == {"workspace": fake.ws}
        out = " ".join(result.output.split())
        hosts = "www.ccf.org.cn, api.openalex.org, ccfddl.com"
        assert " ".join(t("cli.venue.download.hosts", lang, hosts=hosts).split()) in out
        ccf = t("venues.system.ccf", lang)
        assert (
            " ".join(t("cli.venue.download.done", lang, count=640, system=ccf, edition="7th").split()) in out
        )
        assert t("cli.init.ccf_hint", lang) not in out

        fake.error("POST", "/venues/downloads/ccf", "venues.download_failed", 502, "network down")
        result = run_cli(["--json", "init", "ws2", "--no-git", "--download-ccf", "--lang", lang])
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert data["ccf"]["ok"] is False and data["ccf"]["code"] == "venues.download_failed"
        assert (tmp_path / "ws2" / "orange.toml").is_file()
        result = run_cli(["init", "ws3", "--no-git", "--download-ccf", "--lang", lang])
        assert result.exit_code == 0
        error = t("errors.venues.download_failed", lang)
        assert " ".join(t("cli.init.ccf_failed", lang, error=error).split()) in " ".join(
            result.output.split()
        )


@pytest.mark.parametrize("lang", LOCALES)
def test_init_download_ccf_refused_says_the_official_list_was_not_used(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "ws", "path": str(tmp_path / "ws")})
        warning = {
            "code": "ccf_official_unavailable",
            "row": None,
            "message": t(
                "venues.import.ccf_official_unavailable",
                lang,
                cause="refused",
                reason="HTTP 403",
                url=ccf.CCF_LANDING_URL,
            ),
        }
        result_ccf = {"system": "ccf", "edition": "7th-2026", "count": 2, "total": 2, "warnings": [warning]}
        report = {
            "official": False,
            "counts": {},
            "matched": 0,
            "tier_conflicts": [],
            "unconfirmed": [],
            "hosts": ["www.ccf.org.cn", "api.openalex.org", "ccfddl.com"],
        }
        fake.json(
            "POST", "/venues/downloads/ccf", {"results": [result_ccf], "report": report, "items": []}, status=201
        )
        result = run_cli(["init", "ws", "--no-git", "--download-ccf", "--lang", lang])
        assert result.exit_code == 0, result.output
        out = " ".join(result.output.split())
        assert "⚠" in out and " ".join(warning["message"].split()) in out
        assert ccf.CCF_LANDING_URL in out and "--file" in out
        data = json.loads(
            run_cli(["--json", "init", "ws2", "--no-git", "--download-ccf", "--lang", lang]).stdout
        )
        assert data["ccf"]["ok"] is True and data["ccf"]["official"] is False
        assert data["ccf"]["results"][0]["total"] == 2
        assert data["ccf"]["results"][0]["warnings"][0]["code"] == "ccf_official_unavailable"


@pytest.mark.parametrize("lang", LOCALES)
def test_init_download_ccf_kept_list_prints_no_saved_line(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "ws", "path": str(tmp_path / "ws")})
        warning = {
            "code": "ccf_official_kept",
            "row": None,
            "message": t(
                "venues.import.ccf_official_kept",
                lang,
                cause="refused",
                reason="HTTP 403",
                url=ccf.CCF_LANDING_URL,
                edition="7th-2026",
            ),
        }
        kept = {"system": "ccf", "edition": "7th-2026", "count": 0, "total": 681, "warnings": [warning]}
        core = {"system": "core", "edition": "ccfddl", "count": 1, "total": 1, "warnings": []}
        report = {
            "official": True,
            "counts": {"conference-A": 58},
            "matched": 0,
            "tier_conflicts": [],
            "unconfirmed": [],
            "hosts": [],
        }
        fake.json(
            "POST", "/venues/downloads/ccf", {"results": [kept, core], "report": report, "items": []}, status=201
        )
        result = run_cli(["init", "ws", "--no-git", "--download-ccf", "--lang", lang])
        assert result.exit_code == 0, result.output
        out = " ".join(result.output.split())
        saved_zero = t(
            "cli.venue.download.done", lang, count=0, system=t("venues.system.ccf", lang), edition="7th-2026"
        )
        assert " ".join(saved_zero.split()) not in out
        assert "⚠" in out and " ".join(warning["message"].split()) in out
        saved_core = t(
            "cli.venue.download.done", lang, count=1, system=t("venues.system.core", lang), edition="ccfddl"
        )
        assert " ".join(saved_core.split()) in out


def test_profile_transfer_hints(tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from datetime import date

    from orange_core.papers import PaperService
    from orange_core.points.service import PointService
    from orange_core.venues.loader import VenueRegistry
    from orange_core.venues.own import save_profile
    from orange_core.workspace import init_workspace

    with init_workspace(tmp_path / "source", name="Transfer", git=False) as ws:
        reg = VenueRegistry.for_workspace(ws)
        for ref in ("venue/point", "venue/paper", "venue/unused"):
            save_profile(reg, "user", {"id": ref, "kind": "venue", "name": "Mine", "venue_type": "journal",
                                       "scope": {"summary": "Mine."}}, expected_revision=None, today=date.today())
        PointService(ws).add_user_point("Idea", venue="venue/point")
        PaperService(ws).create(title="Paper", venue="venue/paper")
    monkeypatch.chdir(ws.root)
    archive = tmp_path / "out.zip"
    ids = ["venue/paper", "venue/point"]
    result = run_cli(["--json", "export", "-o", str(archive)])
    assert json.loads(result.output)["excluded_venue_profiles"] == ids
    shown = run_cli(["export", "-o", str(tmp_path / "other.zip")])
    assert "orange venue profile export" in shown.output and all(i in shown.output for i in ids)
    monkeypatch.setenv("ORANGE_HOME", str(tmp_path / "new-home"))
    imported = run_cli(["--json", "import", str(archive), str(tmp_path / "dest"), "--no-git"])
    assert json.loads(imported.output)["missing_venue_profiles"] == ids
    shown = run_cli(["import", str(archive), str(tmp_path / "copy"), "--no-git", "--new-id"])
    assert "orange venue profile import" in shown.output and all(i in shown.output for i in ids)
