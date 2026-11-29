"""``orange paper pack`` and ``orange budget report`` against a respx-mocked server."""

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

PACK = {
    "name": "writing-pack-P0007-P0012-20261128-120000",
    "path": "/home/me/proj/papers/packs/writing-pack-P0007-P0012-20261128-120000",
    "relative_path": "papers/packs/writing-pack-P0007-P0012-20261128-120000",
    "zip": False,
    "files": 14,
    "bytes": 20480,
    "in_workspace": True,
    "manifest": {
        "format": "orange-writing-pack",
        "version": 1,
        "points": [{"id": "P0007"}, {"id": "P0012"}],
        "references": {"included": ["a2024x", "b2023y"], "excluded": []},
        "runs": {"included": ["R0003"], "excluded": []},
        "venue": {"id": "tier/ccf-b-ai-ml-conf"},
    },
    "warnings": [{"code": "point_not_verified", "point_id": "P0012", "detail": "inconclusive"}],
}

REPORT = {
    "version": 1,
    "currency": "CNY",
    "job": None,
    "since": "2026-11-01",
    "totals": {"calls": 120, "points": 21, "jobs": 3, "cost": 61.5},
    "per_point": {
        "units": 21,
        "cost": {"n": 21, "p50": 2.1, "p90": 4.4, "total": 48.0},
        "tokens": {"n": 21, "p50": 15000, "p90": 31000, "total": 400000},
        "literature": {"n": 21, "p50": 4, "p90": 6, "total": 90},
        "literature_by_source": {"openalex": {"n": 21, "p50": 2, "p90": 2, "total": 42}},
    },
    "per_point_all_in": {"units": 21, "cost": {"p50": 2.9, "p90": 5.1, "total": 60.0}},
    "per_verification": {"units": 12, "cost": {"p50": 3.3, "p90": 4.9, "total": 40.0}},
    "stages": [
        {
            "stage": "verify",
            "unit": "point",
            "verification": True,
            "metrics": {
                "units": 12,
                "cost": {"p50": 1.2, "p90": 2.0},
                "tokens": {"p50": 9000, "p90": 12500},
                "literature": {"p50": 5, "p90": 8},
                "literature_by_source": {"openalex": {"n": 12, "p50": 3, "p90": 7, "total": 41}},
            },
        },
        {
            "stage": "score",
            "unit": "card",
            "verification": False,
            "metrics": {
                "units": 40,
                "cost": {"p50": 0.2, "p90": 0.3},
                "tokens": {"p50": 3000, "p90": 3500},
                "literature": {},
            },
        },
        {"stage": "explore", "unit": "job", "verification": False, "metrics": {"units": 3, "cost": {"p50": 3.0, "p90": 4.0}, "tokens": {"p50": 20000}, "literature": {}}},
    ],
    "points": [],
    "target": {"target": 5.0, "currency": "CNY", "p50": 3.3, "verifications": 12, "status": "pass"},
    "sources": ["openalex"],
    "notes": ["estimated_prices"],
}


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


@pytest.mark.parametrize("lang", LOCALES)
def test_paper_pack(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/papers:pack"), PACK, status=201)
    result = run_cli(["paper", "pack", "7", "P0012", "p7", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"points": ["P0007", "P0012"], "zip": False}
    out = result.output
    assert t("cli.paper.packed", lang, path=PACK["relative_path"], count=2) in out
    assert t("cli.paper.contents", lang, files=14, references=2, runs=1, venue="tier/ccf-b-ai-ml-conf") in out
    status = t("points.status.inconclusive", lang)
    assert t("papers.warning.point_not_verified", lang, point_id="P0012", detail=status) in out


def test_paper_pack_out_zip_venue(server: FakeServer, tmp_path: Path) -> None:
    route = server.json(
        "POST", server.wpath("/papers:pack"), {**PACK, "zip": True, "in_workspace": False, "relative_path": None}, status=201
    )
    result = run_cli(["paper", "pack", "P0007", "--venue", "venue/iclr", "--out", "exports/p.zip", "--zip"])
    assert result.exit_code == 0, result.output
    sent = body(route)
    assert sent["venue"] == "venue/iclr" and sent["zip"] is True
    assert Path(sent["out"]).is_absolute() and sent["out"].endswith("exports/p.zip")
    assert t("cli.paper.packed_zip", "en", path=PACK["path"], count=1) in result.output


def test_paper_pack_json_and_errors(server: FakeServer) -> None:
    server.json("POST", server.wpath("/papers:pack"), PACK, status=201)
    result = run_cli(["paper", "pack", "P0007", "--json"])
    assert result.exit_code == 0 and json.loads(result.output)["name"] == PACK["name"]
    server.error("POST", server.wpath("/papers:pack"), "point.not_found", 404, point_id="P0099")
    result = run_cli(["paper", "pack", "P0099", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.point.not_found", "zh-CN", point_id="P0099") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_report(server: FakeServer, lang: str) -> None:
    route = server.json("GET", server.wpath("/budget/report"), REPORT)
    result = run_cli(["budget", "report", "--job", "2", "--since", "2026-11-01", "--lang", lang])
    assert result.exit_code == 0, result.output
    params = route.calls[0].request.url.params
    assert params["job"] == "J0002" and params["since"] == "2026-11-01"
    out = result.output
    assert t("cli.budget.report.title", lang) in out
    assert t("cli.budget.report.target_pass", lang, p50="¥3.3", target="¥5", count=12) in out
    assert t("cli.budget.report.group.per_verification", lang) in out and "P90" in out
    assert t("cli.budget.report.metric.source", lang, source="OpenAlex") in out
    assert t("cli.budget.stage.verify", lang) in out
    # each stage row says what one unit is: pre-scores per card are not mixed with per-point scores
    def row(stage: str) -> list[str]:
        name = t(f"cli.budget.stage.{stage}", lang)
        return next(line.strip()[len(name) :].split() for line in out.splitlines() if line.strip().startswith(name))

    assert row("score")[:2] == [t("cli.budget.report.unit.card", lang), "40"]
    assert row("explore")[:2] == [t("cli.budget.report.unit.job", lang), "3"]
    assert t("cli.budget.report.col.tokens_p90", lang) in out and "12500" in out
    # literature requests by stage and service: only stages that made requests
    assert t("cli.budget.report.literature_title", lang) in out
    lines = out.split(t("cli.budget.report.literature_title", lang), 1)[1].splitlines()
    rows = [line.split() for line in lines if "OpenAlex" in line]
    assert rows and rows[0][-4:] == ["OpenAlex", "3", "7", "41"]
    stage_unit = t(
        "cli.budget.report.stage_unit",
        lang,
        stage=t("cli.budget.stage.verify", lang),
        unit=t("cli.budget.report.unit.point", lang),
    )
    assert stage_unit in " ".join(" ".join(lines).split())
    assert t("budget.report.note.estimated_prices", lang) in out


def test_budget_report_failing_target_and_bad_date(server: FakeServer) -> None:
    failing = {**REPORT, "target": {"target": 5.0, "currency": "CNY", "p50": 7.25, "verifications": 4, "status": "fail"}}
    server.json("GET", server.wpath("/budget/report"), failing)
    result = run_cli(["budget", "report"])
    assert result.exit_code == 0
    assert t("cli.budget.report.target_fail", "en", p50="¥7.25", target="¥5", count=4) in result.output
    result = run_cli(["budget", "report", "--json"])
    assert json.loads(result.output)["target"]["status"] == "fail"
    result = run_cli(["budget", "report", "--since", "last week"])
    assert result.exit_code == 1
    assert t("errors.cli.budget.invalid_since", "en", value="last week") in result.output
