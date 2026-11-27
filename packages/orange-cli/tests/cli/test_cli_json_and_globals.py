"""--json output stability, global options anywhere on the line, localized help, exit codes."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from pathlib import Path

import pytest
from orange_cli import sdk
from orange_cli.main import hoist_global_options
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t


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
        yield fake


ROW = {
    "id": "P0001",
    "title": "Ünïcode title 中文",
    "status": "candidate",
    "origin": "agent",
    "revision": 1,
    "cost_usd": 0.0,
    "pinned": False,
}


def test_json_list_output_is_stable(server: FakeServer) -> None:
    server.json("GET", server.wpath("/points"), {"items": [ROW]})
    result = run_cli(["--json", "point", "list"])
    assert result.exit_code == 0
    expected = json.dumps({"items": [ROW]}, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    assert result.stdout == expected
    # the same output whether --json comes before or after the subcommand, in any locale
    assert run_cli(["point", "list", "--json", "--lang", "zh-CN"]).stdout == expected
    # bare-array server responses are normalized to {"items": [...]}
    server.json("GET", server.wpath("/points"), [ROW])
    assert run_cli(["point", "list", "--json"]).stdout == expected


def test_json_error_envelope_and_exit_codes(server: FakeServer) -> None:
    server.error(
        "GET",
        server.wpath("/points/P0001"),
        "point.not_found",
        404,
        "research point P0001 does not exist",
        point_id="P0001",
    )
    result = run_cli(["point", "show", "1", "--json"])
    assert result.exit_code == 1
    assert json.loads(result.stdout) == {
        "error": {
            "code": "point.not_found",
            "details": {"point_id": "P0001"},
            "message": "research point P0001 does not exist",
            "status": 404,
        }
    }
    assert result.stderr == ""


def test_json_server_unavailable_exit_3(ws: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    class Proc:
        def poll(self) -> int:
            return 1

    monkeypatch.setattr(sdk, "spawn_server", lambda home: Proc())
    result = run_cli(["--json", "inbox"])
    assert result.exit_code == 3
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "cli.server_start_failed" and error["details"]["exit_code"] == 1


def test_human_errors_go_to_stderr_localized(server: FakeServer) -> None:
    server.error("GET", server.wpath("/questions"), "conflict", 409, "stale")
    result = run_cli(["inbox", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert result.stdout == ""
    assert t("cli.error.prefix", "zh-CN", message=t("errors.conflict", "zh-CN")) in result.stderr


def test_no_workspace_error(tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    with FakeServer(orange_home):
        result = run_cli(["point", "list"])
    assert result.exit_code == 1
    assert t("errors.cli.no_workspace", "en") in result.stderr


def test_workspace_ui_locale_is_default(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = make_workspace(tmp_path / "zh", locale="zh-CN")
    monkeypatch.chdir(root / "..")
    with FakeServer(orange_home) as fake:
        fake.json("GET", fake.wpath("/questions"), {"items": []})
        assert t("questions.inbox.empty", "zh-CN") in run_cli(["-w", str(root), "inbox"]).output
        monkeypatch.chdir(root)
        assert t("questions.inbox.empty", "zh-CN") in run_cli(["inbox"]).output
        # --lang and ORANGE_LOCALE override the workspace setting
        assert t("questions.inbox.empty", "en") in run_cli(["inbox", "--lang", "en"]).output
        monkeypatch.setenv("ORANGE_LOCALE", "en_US.UTF-8")
        assert t("questions.inbox.empty", "en") in run_cli(["inbox"]).output


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (["point", "list", "--json"], ["--json", "point", "list"]),
        (
            ["point", "show", "P1", "-w", "/x", "--lang=zh-CN"],
            ["-w", "/x", "--lang=zh-CN", "point", "show", "P1"],
        ),
        (["--json", "inbox"], ["--json", "inbox"]),
        (["answer", "Q1", "--", "--json"], ["answer", "Q1", "--", "--json"]),
        (["point", "list", "--workspace"], ["point", "list", "--workspace"]),
    ],
)
def test_hoist_global_options(argv: list[str], expected: list[str]) -> None:
    assert hoist_global_options(argv) == expected


def _squash(text: str) -> str:
    """Help panels wrap at 80 columns: compare without whitespace and box-drawing characters."""
    return re.sub(r"[\s│╭╮╰╯─]+", "", text)


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_help_is_localized(lang: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    root = run_cli(["--lang", lang, "--help"])
    assert root.exit_code == 0
    out = _squash(root.output)
    for key in ("cli.help.orange", "cli.help.point", "cli.help_ui.commands", "cli.opt.orange.json_output"):
        assert _squash(t(key, lang)) in out, key
    sub = run_cli(["explore", "start", "--help", "--lang", lang])
    assert sub.exit_code == 0
    out = _squash(sub.output)
    assert _squash(t("cli.help.explore.start", lang)) in out
    # long option help may be cut with "…" at 80 columns
    assert _squash(t("cli.opt.explore.start.prevent_sleep", lang))[:8] in out


def test_unknown_command_is_usage_error(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert run_cli(["frobnicate"]).exit_code == 2
    assert run_cli(["--lang", "fr", "inbox"]).exit_code == 2
