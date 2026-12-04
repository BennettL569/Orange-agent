"""``--model ROLE=PROVIDER:MODEL`` (plan §5.7 task level) on every command that starts a job."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orange_cli import sdk
from orange_cli.commands.common import parse_model_options
from orange_cli.state import CliError
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t

JOB: dict[str, Any] = {
    "id": "J0003",
    "kind": "explore",
    "state": "pending",
    "progress": None,
    "created_at": "2026-12-01T10:00:00Z",
}
PANEL = "openai:gpt-5.1,anthropic:claude-opus-5-5,deepseek:deepseek-v3.2"


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    with FakeServer(orange_home) as fake:
        fake.json("GET", fake.wpath("/config"), {"budget": {"currency": "CNY", "usd_to_cny": 7.0}})
        yield fake


def body(route: Any) -> Any:
    return json.loads(route.calls[-1].request.content)


def test_parse_model_options() -> None:
    assert parse_model_options(None) is None and parse_model_options([]) is None
    assert parse_model_options(
        [
            "explorer=deepseek:deepseek-v3.2",
            f"judge={PANEL}",
            " writer = zai:glm-5.3 ",
            "explorer=zai:glm-5.3",
        ]
    ) == {
        "explorer": "zai:glm-5.3",
        "judge": PANEL.split(","),
        "writer": "zai:glm-5.3",
    }
    for bad in ("explorer", "explorer=", "=a:b", "explorer=gpt-5.1"):
        with pytest.raises(CliError) as info:
            parse_model_options([bad])
        assert info.value.code == "cli.model_option_invalid" and info.value.exit_code == 2


def test_explore_start_sends_models(server: FakeServer) -> None:
    route = server.json("POST", server.wpath("/jobs"), JOB)
    result = run_cli(
        ["explore", "start", "--model", "explorer=deepseek:deepseek-v3.2", "-m", f"judge={PANEL}"]
    )
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "kind": "explore",
        "params": {
            "prevent_sleep": False,
            "models": {"explorer": "deepseek:deepseek-v3.2", "judge": PANEL.split(",")},
        },
    }


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_a_malformed_model_option_is_a_usage_error(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/jobs"), JOB)
    result = run_cli(["explore", "start", "--model", "explorer", "--lang", lang])
    assert result.exit_code == 2
    assert t("errors.cli.model_option_invalid", lang, value="explorer") in result.output
    assert not route.called


def test_direction_scan_and_point_verify_send_models(server: FakeServer) -> None:
    scan = server.json("POST", server.wpath("/direction/scan"), {**JOB, "kind": "scan"})
    result = run_cli(["direction", "scan", "--model", "literature_scout=zai:glm-5.3"])
    assert result.exit_code == 0, result.output
    assert body(scan) == {"models": {"literature_scout": "zai:glm-5.3"}}
    result = run_cli(["direction", "scan"])
    assert result.exit_code == 0, result.output
    assert body(scan) == {}

    point = {"id": "P0007", "title": "Sparse attention", "status": "queued", "revision": 4}
    server.json("GET", server.wpath("/points/P0007"), point)
    server.json("POST", server.wpath("/points/P0007/verify"), point)
    server.json("GET", server.wpath("/jobs"), {"items": []})
    verify = server.json("POST", server.wpath("/points:verify"), {**JOB, "kind": "verify"})
    result = run_cli(["point", "verify", "7", "--model", "novelty_critic=openai:gpt-5.1"])
    assert result.exit_code == 0, result.output
    assert body(verify) == {"ids": ["P0007"], "models": {"novelty_critic": "openai:gpt-5.1"}}


def test_point_verify_reports_unused_models_for_running_exploration(server: FakeServer) -> None:
    point = {"id": "P0007", "status": "queued", "revision": 4}
    server.json("GET", server.wpath("/points/P0007"), point)
    server.json("POST", server.wpath("/points/P0007/verify"), point)
    server.json("GET", server.wpath("/jobs"), {"items": [{**JOB, "state": "running"}]})
    batch = server.json("POST", server.wpath("/points:verify"), {})
    args = ["point", "verify", "7", "--lang", "en"]
    override = ["--model", "novelty_critic=openai:gpt-5.1"]
    note = t("cli.point.verify_models_unused", "en", id=JOB["id"])
    result = run_cli(args + override)
    assert result.exit_code == 0, result.output
    assert note in " ".join(result.output.split())
    assert note not in " ".join(run_cli(args).output.split())
    payload = json.loads(run_cli(args + override + ["--json"]).output)
    assert payload["job_id"] == JOB["id"] and payload["models_used"] is False
    assert "models_used" not in json.loads(run_cli([*args, "--json"]).output)
    assert not batch.called


def test_paper_write_and_review_send_models(server: FakeServer) -> None:
    write = server.json("POST", server.wpath("/papers/W0001/write"), {**JOB, "kind": "write"})
    result = run_cli(["paper", "write", "1", "--model", "section_writer=zai:glm-5.3"])
    assert result.exit_code == 0, result.output
    assert body(write)["models"] == {"section_writer": "zai:glm-5.3"}
    review = server.json("POST", server.wpath("/papers/W0001/review"), {**JOB, "kind": "review"})
    result = run_cli(["paper", "review", "1", "-m", "reviewer=anthropic:claude-opus-5-5"])
    assert result.exit_code == 0, result.output
    assert body(review)["models"] == {"reviewer": "anthropic:claude-opus-5-5"}
    result = run_cli(["paper", "review", "1"])
    assert result.exit_code == 0, result.output
    assert "models" not in body(review)
