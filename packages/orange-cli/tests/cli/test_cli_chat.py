"""``orange chat list / show / rename / delete`` against a respx-mocked server, in en and zh-CN."""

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
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    return root


@pytest.fixture
def server(orange_home: Path, ws: Path) -> Iterator[FakeServer]:
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "Demo", "path": str(ws)})
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


SUMMARY = {
    "id": "c1",
    "title": "Graph ML ideas",
    "updated_at": "2026-11-27T12:00:00Z",
    "requests": 3,
    "pending": True,
}


@pytest.mark.parametrize("lang", LOCALES)
def test_chat_list(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/conversations"), {"items": [SUMMARY]})
    result = run_cli(["chat", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "c1" in result.output and "Graph ML ideas" in result.output
    assert t("cli.chat.col.pending", lang) in result.output


def test_chat_list_empty_and_json(server: FakeServer) -> None:
    server.json("GET", server.wpath("/conversations"), {"items": []})
    result = run_cli(["chat", "list"])
    assert t("cli.chat.none", "en") in result.output
    route = server.json("GET", server.wpath("/conversations"), {"items": [SUMMARY]})
    data = json.loads(run_cli(["--json", "chat", "list", "--limit", "5"]).stdout)
    assert data["items"][0]["id"] == "c1"
    assert route.calls.last.request.url.params["limit"] == "5"


def test_chat_list_untitled(server: FakeServer) -> None:
    server.json(
        "GET", server.wpath("/conversations"), {"items": [{**SUMMARY, "title": None, "pending": False}]}
    )
    result = run_cli(["chat", "list"])
    assert t("cli.chat.untitled", "en") in result.output


VIEW = {
    "id": "c1",
    "title": "Graph ML ideas",
    "updated_at": "2026-11-27T12:00:00Z",
    "messages": [
        {"id": "u1", "role": "user", "content": "hello"},
        {
            "id": "a1",
            "role": "assistant",
            "content": "let me check",
            "toolCalls": [
                {"id": "t1", "type": "function", "function": {"name": "list_points", "arguments": "{}"}}
            ],
        },
        {"id": "r1", "role": "tool", "toolCallId": "t1", "content": "x" * 600},
    ],
    "pending_tool_call_ids": ["q1"],
    "interrupts": [],
}


@pytest.mark.parametrize("lang", LOCALES)
def test_chat_show(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/conversations/c1"), VIEW)
    result = run_cli(["chat", "show", "c1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.chat.role_user", lang) in result.output and "hello" in result.output
    assert "list_points({})" in result.output
    assert t("cli.chat.pending_note", lang) in result.output
    assert "x" * 500 in result.output and "x" * 501 not in result.output  # clipped to 500


def test_chat_show_json(server: FakeServer) -> None:
    server.json("GET", server.wpath("/conversations/c1"), VIEW)
    data = json.loads(run_cli(["--json", "chat", "show", "c1"]).stdout)
    assert data["id"] == "c1" and data["pending_tool_call_ids"] == ["q1"]


def test_chat_rename(server: FakeServer) -> None:
    route = server.json("PATCH", server.wpath("/conversations/c1"), {**SUMMARY, "title": "New title"})
    result = run_cli(["chat", "rename", "c1", "New title"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"title": "New title"}
    assert t("cli.chat.renamed", "en", title="New title") in result.output


def test_chat_delete_yes(server: FakeServer) -> None:
    route = server.json("DELETE", server.wpath("/conversations/c1"), None, 204)
    result = run_cli(["chat", "delete", "c1", "--yes"])
    assert result.exit_code == 0, result.output
    assert route.call_count == 1
    assert t("cli.chat.deleted", "en", id="c1") in result.output


def test_chat_delete_asks_first(server: FakeServer) -> None:
    route = server.json("DELETE", server.wpath("/conversations/c1"), None, 204)
    declined = run_cli(["chat", "delete", "c1"], input="n\n")
    assert route.call_count == 0
    assert t("cli.chat.delete_aborted", "en") in declined.output
    accepted = run_cli(["chat", "delete", "c1"], input="y\n")
    assert accepted.exit_code == 0, accepted.output
    assert route.call_count == 1


def test_chat_delete_json_needs_yes(server: FakeServer) -> None:
    result = run_cli(["--json", "chat", "delete", "c1"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "cli.confirmation_required"


def test_chat_list_time_is_local(server: FakeServer) -> None:
    from datetime import datetime

    server.json("GET", server.wpath("/conversations"), {"items": [SUMMARY]})
    result = run_cli(["chat", "list"])
    assert result.exit_code == 0, result.output
    expected = datetime.fromisoformat("2026-11-27T12:00:00+00:00").astimezone().strftime("%Y-%m-%d %H:%M")
    assert expected in result.output


def test_chat_show_escapes_terminal_controls(server: FakeServer) -> None:
    evil = {**VIEW, "messages": [{"id": "u1", "role": "user", "content": "hi\x1b[2J\u202e"}]}
    server.json("GET", server.wpath("/conversations/c1"), evil)
    result = run_cli(["chat", "show", "c1"])
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output and "\u202e" not in result.output
    assert "\\x1b[2J" in result.output and "\\u202e" in result.output
