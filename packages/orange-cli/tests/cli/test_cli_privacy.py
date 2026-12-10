"""``orange privacy …`` and ``orange provider zdr`` against a respx-mocked server (plan §5.18)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import typer
from orange_cli import sdk
from orange_cli.state import cli_command
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.config import load_app_config, save_app_config
from orange_core.errors import OrangeError
from orange_core.i18n import t
from orange_core.privacy.crash import list_crash_reports
from typer.testing import CliRunner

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


@pytest.fixture
def bare_server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    outside = tmp_path / "elsewhere"
    outside.mkdir()
    monkeypatch.chdir(outside)
    with FakeServer(orange_home) as fake:
        yield fake


REPORT: dict[str, Any] = {
    "workspace": None,
    "scope": "project",
    "external_search": "keywords_only",
    "local_models_only": False,
    "zdr_only": True,
    "telemetry": "none",
    "crash_reports": True,
    "entries": [
        {
            "feature": "telemetry.crash_reports",
            "group": "telemetry",
            "endpoints": [],
            "sends": ["nothing"],
            "when": "never",
            "status": "local",
            "reason": "kept_locally",
        },
        {
            "feature": "model.explorer",
            "group": "models",
            "endpoints": [],
            "sends": ["project_text"],
            "when": "while_jobs_run",
            "status": "refused",
            "reason": "zdr_only",
            "contact_email": False,
            "role": "explorer",
            "models": [{"ref": "deepseek:deepseek-v4-pro", "provider": "deepseek", "refused_by": "zdr_only"}],
            "detail": {},
        },
        {
            "feature": "model.writer",
            "group": "models",
            "endpoints": [],
            "sends": ["project_text"],
            "when": "while_jobs_run",
            "status": "off",
            "reason": "not_routed",
            "role": "writer",
            "models": [],
        },
        {
            "feature": "literature.search.openalex",
            "group": "literature",
            "endpoints": ["api.openalex.org"],
            "sends": ["keywords"],
            "when": "while_jobs_run",
            "status": "active",
            "reason": None,
            "contact_email": True,
            "models": [],
        },
        {
            "feature": "components.install.grobid",
            "group": "components",
            "endpoints": ["docker.io"],
            "sends": ["public_download"],
            "when": "on_request",
            "status": "active",
        },
    ],
}


@pytest.mark.parametrize("lang", LOCALES)
def test_privacy_dataflow_in_project(server: FakeServer, lang: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("COLUMNS", "220")
    route = server.json("GET", "/privacy/dataflow", {**REPORT, "workspace": server.ws})
    result = run_cli(["privacy", "dataflow", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls[-1].request.url.params["workspace"] == server.ws
    flat = " ".join(result.output.split())
    assert t("cli.privacy.telemetry_none", lang) in flat
    assert t("cli.privacy.mode.zdr_only", lang) in flat
    assert "deepseek:deepseek-v4-pro" in flat and "api.openalex.org" in flat
    assert t("privacy.status.local", lang) in flat
    assert t("privacy.status.refused", lang) in flat
    assert "grobid" in flat  # (table cells wrap in the narrow test terminal)
    assert t("cli.privacy.hidden_unrouted", lang, count=1) in flat


def test_privacy_dataflow_app_only_and_json(server: FakeServer) -> None:
    route = server.json("GET", "/privacy/dataflow", {**REPORT, "scope": "app"})
    result = run_cli(["--json", "privacy", "dataflow", "--app", "--all"])
    assert result.exit_code == 0, result.output
    assert "workspace" not in route.calls[-1].request.url.params
    assert json.loads(result.output)["scope"] == "app"


@pytest.mark.parametrize("lang", LOCALES)
def test_crash_reports_commands(bare_server: FakeServer, lang: str) -> None:
    report = {
        "id": "0123456789ab",
        "created_at": "2026-12-04T10:00:00Z",
        "exception_type": "builtins.RuntimeError",
        "error_code": None,
        "where": {"kind": "job", "job_kind": "explore"},
        "frames": [{"module": "orange_core.explore.pipelines", "function": "run", "line": 10}],
    }
    bare_server.json("GET", "/crash-reports", {"items": [report], "enabled": True})
    result = run_cli(["privacy", "crash-reports", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "0123456789ab" in result.output and t("cli.privacy.crash.enabled", lang)[:20] in result.output
    assert t("privacy.crash.kind.job", lang) in result.output

    bare_server.json("GET", "/crash-reports/0123456789ab", report)
    result = run_cli(["privacy", "crash-reports", "show", "0123456789ab", "--lang", lang])
    assert result.exit_code == 0 and "orange_core.explore.pipelines" in result.output

    cleared = bare_server.json("DELETE", "/crash-reports", {"removed": 1})
    result = run_cli(["privacy", "crash-reports", "clear", "--lang", lang])
    assert result.exit_code == 0 and cleared.called
    assert t("cli.privacy.crash.cleared", lang, count=1) in result.output


def test_crash_reports_empty_and_off(bare_server: FakeServer) -> None:
    bare_server.json("GET", "/crash-reports", {"items": [], "enabled": False})
    result = run_cli(["privacy", "crash-reports", "list", "--lang", "en"])
    assert result.exit_code == 0
    assert t("cli.privacy.crash.none", "en") in result.output
    assert t("cli.privacy.crash.disabled", "en")[:25] in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_provider_zdr_and_list_column(bare_server: FakeServer, lang: str) -> None:
    info = {"id": "deepseek", "kind": "openai-compatible", "key_present": True, "enabled": True}
    flag = bare_server.json(
        "PUT", "/providers/deepseek/zero_data_retention", {**info, "zero_data_retention": True}
    )
    result = run_cli(["provider", "zdr", "deepseek", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert json.loads(flag.calls[-1].request.content) == {"zero_data_retention": True}
    assert t("cli.provider.zdr_on", lang, id="deepseek")[:12] in result.output

    result = run_cli(["provider", "zdr", "deepseek", "--off", "--lang", lang])
    assert json.loads(flag.calls[-1].request.content) == {"zero_data_retention": False}
    assert t("cli.provider.zdr_off", lang, id="deepseek") in " ".join(result.output.split())

    bare_server.json(
        "GET",
        "/providers",
        {
            "items": [
                {**info, "zero_data_retention": True, "local": False},
                {**info, "id": "kimi", "zero_data_retention": False, "local": False},
                {**info, "id": "ollama", "kind": "local", "local": True, "locality": "this_machine"},
            ]
        },
    )
    result = run_cli(["provider", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.provider.col.zdr", lang) in result.output
    assert t("cli.provider.zdr.attested", lang) in result.output
    assert t("cli.provider.zdr.local", lang) in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_lists_assumptions(server: FakeServer, lang: str) -> None:
    point = {
        "id": "P0001",
        "title": "Graph surrogates",
        "status": "verified",
        "origin": "user",
        "revision": 3,
        "assumptions": [
            {
                "id": "A0001",
                "text": "Report results over 3 seeds.",
                "category": "default_param",
                "basis": {"kind": "prior_answer", "ref": "Q0002", "quote": None},
                "recorded_by": "explorer",
            }
        ],
    }
    server.json("GET", server.wpath("/points/P0001"), point)
    server.json("GET", server.wpath("/config"), {"budget": {"currency": "USD"}})
    result = run_cli(["point", "show", "P0001", "--lang", lang])
    assert result.exit_code == 0, result.output
    flat = " ".join(result.output.split())
    assert t("cli.point.assumptions", lang) in flat
    assert "A0001" in flat and "Report results over 3 seeds." in flat and "Q0002" in flat


@pytest.mark.parametrize(
    ("enabled", "error", "count"),
    [
        (True, RuntimeError("unexpected"), 1),
        (False, RuntimeError("unexpected"), 0),
        (True, typer.Exit(1), 0),
        (True, typer.BadParameter("invalid"), 0),
        (True, OrangeError("expected"), 0),
    ],
)
def test_cli_crash_producer(orange_home: Path, enabled: bool, error: Exception, count: int) -> None:
    config = load_app_config()
    config.telemetry.crash_reports = enabled
    save_app_config(config)
    app = typer.Typer()

    @app.command()
    @cli_command
    def probe(ctx: typer.Context) -> None:
        raise error

    result = CliRunner().invoke(app, [], prog_name="probe")
    assert result.exit_code != 0
    reports = list_crash_reports(home=orange_home)
    assert len(reports) == count
    if reports:
        assert reports[0].where.kind == "cli" and reports[0].where.command == "probe"
