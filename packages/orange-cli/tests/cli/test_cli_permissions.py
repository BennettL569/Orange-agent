"""``orange permissions …`` against a respx-mocked server (plan D1′)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "Demo project", "path": str(root)})
        yield fake


@pytest.fixture
def bare_server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)
    with FakeServer(orange_home) as fake:
        yield fake


def _data(**over: Any) -> dict[str, Any]:
    data: dict[str, Any] = {
        "workspace": None,
        "app": {
            "mode": "default",
            "rules": [{"tool": "group:jobs", "resource": "*", "action": "deny"}],
            "approvals_reviewer": "user",
        },
        "project": {
            "mode": None,
            "rules": [{"tool": "add_point", "resource": "new", "action": "ask"}],
            "approvals_reviewer": "auto_review",
        },
        "effective": {
            "mode": "default",
            "approvals_reviewer": "auto_review",
            "rules": [
                {"tool": "group:jobs", "resource": "*", "action": "deny", "level": "app"},
                {"tool": "add_point", "resource": "new", "action": "ask", "level": "project"},
            ],
        },
        "problems": [],
        "reviewer_routed": False,
        "tools": [
            {"name": "update_point", "group": "points", "action": "edit", "decision": "ask"},
            {"name": "start_exploration", "group": "jobs", "action": "run", "decision": "deny"},
        ],
    }
    data.update(over)
    return data


@pytest.mark.parametrize("lang", LOCALES)
def test_show(server: FakeServer, lang: str) -> None:
    server.json("GET", "/permissions", _data(workspace=server.ws))
    result = run_cli(["permissions", "show", "--lang", lang])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert t("cli.permissions.mode.default", lang) in flat
    assert t("cli.permissions.reviewer_not_routed", lang).split()[0] in flat
    assert "update_point" in flat and t("cli.permissions.decision.deny", lang) in flat
    assert t("cli.permissions.group", lang, group="jobs") in flat


def test_show_json_and_problems(bare_server: FakeServer) -> None:
    route = bare_server.json("GET", "/permissions", _data(problems=["rm_rf"]))
    result = run_cli(["permissions", "show", "--json"])
    assert result.exit_code == 0 and json.loads(result.stdout)["problems"] == ["rm_rf"]
    assert "workspace" not in str(route.calls[0].request.url.params)
    result = run_cli(["permissions", "show"])
    assert "rm_rf" in result.output


def test_mode_and_reviewer_patch_the_project(server: FakeServer) -> None:
    patch = server.json("PATCH", server.wpath("/config"), {})
    server.json("GET", "/permissions", _data())
    assert run_cli(["permissions", "mode", "accept_edits"]).exit_code == 0
    assert json.loads(patch.calls[-1].request.content) == {"permissions": {"mode": "accept_edits"}}
    assert run_cli(["permissions", "reviewer", "user"]).exit_code == 0
    assert json.loads(patch.calls[-1].request.content) == {"permissions": {"approvals_reviewer": "user"}}
    assert run_cli(["permissions", "mode", "everything"]).exit_code != 0


def test_mode_app_patches_the_app_config(server: FakeServer) -> None:
    patch = server.json("PATCH", "/config", {})
    server.json("GET", "/permissions", _data())
    assert run_cli(["permissions", "mode", "read_only", "--app"]).exit_code == 0
    assert json.loads(patch.calls[-1].request.content) == {"permissions": {"mode": "read_only"}}


def test_rule_add_and_remove(server: FakeServer) -> None:
    patch = server.json("PATCH", server.wpath("/config"), {})
    server.json("GET", "/permissions", _data())
    result = run_cli(["permissions", "rule", "add", "request_verification", "deny", "--resource", "P00*"])
    assert result.exit_code == 0, result.output
    assert json.loads(patch.calls[-1].request.content) == {
        "permissions": {
            "rules": [
                {"tool": "add_point", "resource": "new", "action": "ask"},
                {"tool": "request_verification", "resource": "P00*", "action": "deny"},
            ]
        }
    }
    assert run_cli(["permissions", "rule", "remove", "1"]).exit_code == 0
    assert json.loads(patch.calls[-1].request.content) == {"permissions": {"rules": []}}
    result = run_cli(["permissions", "rule", "remove", "5"])
    assert result.exit_code == 1 and "5" in result.output


def test_unknown_tool_error_is_shown(server: FakeServer) -> None:
    server.json("GET", "/permissions", _data())
    server.error(
        "PATCH",
        server.wpath("/config"),
        "permissions.unknown_tool",
        422,
        "permission rules name unknown tools or groups: rm_rf",
        tools=["rm_rf"],
    )
    result = run_cli(["permissions", "rule", "add", "rm_rf", "allow"])
    assert result.exit_code == 1
    assert t("errors.permissions.unknown_tool", "en") in " ".join(result.output.split())


@pytest.mark.parametrize(
    "args",
    [
        ["show"],
        ["mode", "bypass"],
        ["reviewer", "auto_review"],
        ["rule", "add", "start_exploration", "allow"],
    ],
)
def test_ignored_project_settings_notice(server: FakeServer, args: list[str]) -> None:
    server.json("PATCH", server.wpath("/config"), {})
    server.json(
        "GET",
        "/permissions",
        _data(
            ignored_project_settings=[
                {"kind": "mode", "value": "bypass"},
                {"kind": "approvals_reviewer", "value": "auto_review"},
                {
                    "kind": "rule",
                    "rule": {"tool": "start_exploration", "resource": "explore", "action": "allow"},
                },
            ]
        ),
    )
    result = run_cli(["permissions", *args, "--lang", "en"])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert t("cli.permissions.ignored", "en") in flat
    assert t("cli.permissions.mode", "en", mode=t("cli.permissions.mode.bypass", "en")) in flat
