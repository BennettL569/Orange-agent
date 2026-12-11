"""``orange skill override / diff / keep / check / confirm`` against a respx-mocked server."""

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


SKILL = {"name": "review", "layer": "user", "requires_confirmation": False, "origin": {"kind": "builtin"}}
DIFF = {
    "name": "review",
    "scope": "user",
    "recorded_orange_version": "0.1.0",
    "current_orange_version": "0.2.0",
    "builtin_changed": True,
    "builtin_removed": False,
    "locally_modified": True,
    "diff": "--- user/review/SKILL.md\n+++ builtin/review/SKILL.md\n@@ -1 +1 @@\n-old line\n+new line\n",
    "upstream_diff": "--- base/review/SKILL.md\n+++ builtin/review/SKILL.md\n@@ -1 +1 @@\n-base line\n+new line\n",
}


@pytest.mark.parametrize("lang", LOCALES)
def test_skill_override(server: FakeServer, lang: str) -> None:
    route = server.json("POST", "/skills/review/override", SKILL)
    result = run_cli(["skill", "override", "review", "--scope", "user", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"scope": "user", "overwrite": False}
    assert t("cli.skill.overridden", lang, name="review", scope=t("cli.layer.user", lang)) in result.output


def test_skill_override_overwrite_asks_when_locally_modified(server: FakeServer) -> None:
    server.json("GET", "/skills/review/diff", DIFF)
    route = server.json("POST", "/skills/review/override", SKILL)
    declined = run_cli(["skill", "override", "review", "--scope", "user", "--overwrite"], input="n\n")
    assert route.call_count == 0
    assert t("cli.skill.override_aborted", "en") in declined.output
    accepted = run_cli(["skill", "override", "review", "--scope", "user", "--overwrite", "--yes"])
    assert accepted.exit_code == 0, accepted.output
    assert body(route)["overwrite"] is True


def test_skill_override_overwrite_no_copy_no_prompt(server: FakeServer) -> None:
    server.error("GET", "/skills/review/diff", "skills.not_found", 404)
    route = server.json("POST", "/skills/review/override", SKILL)
    result = run_cli(["skill", "override", "review", "--scope", "user", "--overwrite", "--yes"])
    assert result.exit_code == 0, result.output
    assert route.call_count == 1


@pytest.mark.parametrize("lang", LOCALES)
def test_skill_diff(server: FakeServer, lang: str) -> None:
    server.json("GET", "/skills/review/diff", DIFF)
    result = run_cli(["skill", "diff", "review", "--scope", "user", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "-old line" in result.output and "+new line" in result.output
    assert t("cli.skill.builtin_changed", lang) in result.output
    upstream = run_cli(["skill", "diff", "review", "--scope", "user", "--upstream"])
    assert "-base line" in upstream.output
    data = json.loads(run_cli(["--json", "skill", "diff", "review", "--scope", "user"]).stdout)
    assert data["builtin_changed"] is True


def test_skill_keep(server: FakeServer) -> None:
    route = server.json(
        "POST", "/skills/review/keep", {**DIFF, "builtin_changed": False, "upstream_diff": ""}
    )
    result = run_cli(["skill", "keep", "review", "--scope", "user"])
    assert result.exit_code == 0, result.output
    assert body(route)["scope"] == "user"
    assert t("cli.skill.kept", "en", name="review") in result.output


def test_skill_check(server: FakeServer) -> None:
    server.json(
        "GET",
        "/skills/overrides",
        {
            "items": [
                {
                    "name": "review",
                    "scope": "user",
                    "recorded_orange_version": "0.1.0",
                    "builtin_changed": True,
                    "builtin_removed": False,
                    "locally_modified": True,
                }
            ]
        },
    )
    result = run_cli(["skill", "check"])
    assert result.exit_code == 0, result.output
    assert "review" in result.output and t("cli.skill.builtin_changed", "en") in result.output
    empty = run_cli(["skill", "check"])
    assert empty.exit_code == 0


def test_skill_check_empty(server: FakeServer) -> None:
    server.json("GET", "/skills/overrides", {"items": []})
    result = run_cli(["skill", "check"])
    assert result.exit_code == 0
    assert t("cli.skill.check_none", "en") in result.output


SCRIPTS = {
    "name": "runner",
    "layer": "user",
    "path": "/tmp/runner",
    "script_files": ["scripts/x.py"],
    "has_symlinks": False,
    "files_sha256": "abc123",
    "scripts_confirmed": False,
}


def test_skill_confirm_sends_expected_sha(server: FakeServer) -> None:
    server.json("GET", "/skills/runner/scripts", SCRIPTS)
    route = server.json("POST", "/skills/runner/confirm", {"name": "runner", "scripts_confirmed": True})
    result = run_cli(["skill", "confirm", "runner", "--scope", "user", "--yes"])
    assert result.exit_code == 0, result.output
    assert body(route)["expected_sha256"] == "abc123"
    assert "scripts/x.py" in result.output
    assert t("cli.skill.never_runs", "en") in result.output
    assert t("cli.skill.confirmed", "en", name="runner") in result.output


def test_skill_confirm_asks_and_can_decline(server: FakeServer) -> None:
    server.json("GET", "/skills/runner/scripts", SCRIPTS)
    route = server.json("POST", "/skills/runner/confirm", {"name": "runner"})
    declined = run_cli(["skill", "confirm", "runner", "--scope", "user"], input="n\n")
    assert route.call_count == 0
    assert t("cli.skill.confirm_aborted", "en") in declined.output


def test_skill_confirm_json_needs_yes(server: FakeServer) -> None:
    server.json("GET", "/skills/runner/scripts", SCRIPTS)
    result = run_cli(["--json", "skill", "confirm", "runner", "--scope", "user"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "cli.confirmation_required"


def test_skill_confirm_revoke(server: FakeServer) -> None:
    route = server.json("DELETE", "/skills/runner/confirm", {"revoked": True})
    result = run_cli(["skill", "confirm", "runner", "--scope", "user", "--revoke"])
    assert result.exit_code == 0, result.output
    assert route.call_count == 1
    assert t("cli.skill.revoked", "en", name="runner") in result.output


def test_skill_list_marks_changed_builtin(server: FakeServer) -> None:
    server.json("GET", "/skills", {"items": [{"name": "review", "layer": "user", "description": "Reviews"}]})
    server.json(
        "GET",
        "/skills/overrides",
        {"items": [{"name": "review", "builtin_changed": True, "builtin_removed": False}]},
    )
    result = run_cli(["skill", "list"])
    assert result.exit_code == 0, result.output
    assert t("cli.skill.builtin_changed", "en") in result.output


def test_skill_list_json_carries_builtin_flags(server: FakeServer) -> None:
    server.json("GET", "/skills", {"items": [{"name": "review", "layer": "user", "description": "Reviews"}]})
    server.json(
        "GET",
        "/skills/overrides",
        {"items": [{"name": "review", "builtin_changed": True, "builtin_removed": False}]},
    )
    data = json.loads(run_cli(["--json", "skill", "list"]).stdout)
    item = data["items"][0]
    assert item["builtin_changed"] is True and item["builtin_removed"] is False


def test_skill_override_not_builtin_copy_asks(server: FakeServer) -> None:
    server.error("GET", "/skills/review/diff", "skills.not_builtin_copy", 422)
    route = server.json("POST", "/skills/review/override", SKILL)
    declined = run_cli(["skill", "override", "review", "--scope", "user", "--overwrite"], input="n\n")
    assert route.call_count == 0
    assert t("cli.skill.override_aborted", "en") in declined.output
    accepted = run_cli(["skill", "override", "review", "--scope", "user", "--overwrite", "--yes"])
    assert accepted.exit_code == 0, accepted.output
    assert route.call_count == 1


def test_skill_override_diff_server_error_propagates(server: FakeServer) -> None:
    server.error("GET", "/skills/review/diff", "server.feature_unavailable", 503)
    route = server.json("POST", "/skills/review/override", SKILL)
    result = run_cli(["skill", "override", "review", "--scope", "user", "--overwrite", "--yes"])
    assert result.exit_code != 0
    assert route.call_count == 0  # no override POST after a failed diff


def test_skill_override_unmodified_copy_still_asks(server: FakeServer) -> None:
    server.json("GET", "/skills/review/diff", {**DIFF, "locally_modified": False})
    route = server.json("POST", "/skills/review/override", SKILL)
    declined = run_cli(["skill", "override", "review", "--scope", "user", "--overwrite"], input="n\n")
    assert route.call_count == 0  # the prompt is shown even though the copy is "unmodified"
    assert t("cli.skill.override_aborted", "en") in declined.output


def test_skill_check_removed_copy_note(server: FakeServer) -> None:
    server.json(
        "GET",
        "/skills/overrides",
        {
            "items": [
                {
                    "name": "gone",
                    "scope": "user",
                    "recorded_orange_version": "0.1.0",
                    "builtin_changed": True,
                    "builtin_removed": True,
                    "locally_modified": False,
                }
            ]
        },
    )
    result = run_cli(["skill", "check"])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())  # the table folds long cells across lines
    assert t("cli.skill.next_removed", "en") in flat
    assert "override" not in result.output  # no override --overwrite suggestion for a removed builtin
    assert t("cli.layer.user", "en") in result.output  # localized layer label


def test_skill_diff_escapes_terminal_controls(server: FakeServer) -> None:
    evil = "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-old\x1b[2J\n+new\u202e\n"
    server.json("GET", "/skills/review/diff", {**DIFF, "diff": evil})
    result = run_cli(["skill", "diff", "review", "--scope", "user"])
    assert result.exit_code == 0, result.output
    assert "\x1b" not in result.output and "\u202e" not in result.output
    assert "\\x1b[2J" in result.output and "\\u202e" in result.output


def test_print_diff_headers_not_coloured() -> None:
    from orange_cli.commands.settings import _print_diff

    calls: list[tuple[str, str | None]] = []

    class Recorder:
        def text(self, value: str, *, style: str | None = None) -> None:
            calls.append((value, style))

    _print_diff(Recorder(), "--- a/f\n+++ b/f\n@@ -1 +1 @@\n-old\n+new\n context\n")  # type: ignore[arg-type]
    assert ("--- a/f", None) in calls
    assert ("+++ b/f", None) in calls
    assert ("@@ -1 +1 @@", None) in calls
    assert ("-old", "red") in calls
    assert ("+new", "green") in calls
