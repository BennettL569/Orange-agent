"""``orange point evidence`` (design §8.2): preview then confirm, ``--dry-run``, rigor answers, refused
runs, the view without options, and the "stops at borderline" hint of ``point show``."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import render, sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t
from rich.console import Console

LOCALES = ["en", "zh-CN"]
EVIDENCE = {
    "metric": "acc",
    "better": "higher",
    "runs": [
        {"run_id": "R0001", "arm": "method", "used": True, "reason": None},
        {"run_id": "R0002", "arm": "baseline", "used": False, "reason": "not_succeeded"},
    ],
    "values": [{"run_id": "R0001", "entry_id": "M1", "seed": 7, "value": 0.91}],
    "method": {"seeds": [7], "n": 1, "mean": 0.91, "std": None},
    "baseline": {"seeds": [], "n": 0, "mean": None, "std": None},
    "e_score": 1,
    "reason": "no_usable_run",
    "notes": ["seeds_differ"],
    "rule_version": "experiment-evidence-1",
    "rigor": {"fair_baseline": True},
}
POINT = {"id": "P0007", "title": "Neural operators", "status": "verified", "revision": 4}
PREVIEW = {
    "dry_run": True,
    "revision": 6,  # the point changed after it was read
    "plan_seq": 12,
    "evidence": EVIDENCE,
    "passes": False,
    "status": {"from": "verified", "to": "verified"},
    "conclusion": {"value": "doable_with_gaps", "reason_key": "points.reason.experiment_inconclusive"},
    "assessment": {"targets": ["tier/ccf-b-ai-ml-conf"], "planned": True, "reason": None},
}
DONE = {**POINT, "assessment": PREVIEW["assessment"]}
ARGS = ["--metric", "acc", "--better", "higher", "--method", "1", "--baseline", "R0002"]


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    with FakeServer(orange_home) as fake:
        fake.json("GET", fake.wpath("/points/P0007"), POINT)
        yield fake


def _route(server: FakeServer) -> Any:
    route = server.route("POST", server.wpath("/points/P0007/evidence"))
    route.side_effect = lambda request: httpx.Response(
        200, json=PREVIEW if json.loads(request.content).get("dry_run") else DONE
    )
    return route


def _body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_preview_then_confirm(server: FakeServer, lang: str) -> None:
    route = _route(server)
    declined = run_cli(["point", "evidence", "7", *ARGS, "--lang", lang], input="n\n")
    assert declined.exit_code == 1 and route.call_count == 1
    assert _body(route)["dry_run"] is True
    out = declined.output
    assert t("cli.point.evidence.confirm", lang, id="P0007") in out
    assert t("points.evidence.reason.no_usable_run", lang) in out
    assert t("points.evidence.lowers_verdict", lang) in out

    answers = ["--rigor", "no_leakage=no", "--rigor", "all=yes", "--note", "no_leakage=held out"]
    result = run_cli(["point", "evidence", "7", *ARGS, *answers, "--yes", "--lang", lang])
    assert result.exit_code == 0, result.output
    sent = _body(route)
    assert (sent["revision"], sent["plan_seq"]) == (6, 12) and "dry_run" not in sent
    assert sent["method"] == ["R0001"] and sent["baseline"] == ["R0002"]
    assert sent["rigor"]["no_leakage"] is False and sent["rigor"]["fair_baseline"] is True
    assert sent["rigor_notes"] == {"no_leakage": "held out"}
    assert t("cli.point.evidence.done", lang, id="P0007") in result.output


def test_dry_run_sends_no_real_call_and_usage_errors(server: FakeServer) -> None:
    route = _route(server)
    data = json.loads(run_cli(["--json", "point", "evidence", "7", *ARGS, "--dry-run"]).stdout)
    assert data["evidence"]["e_score"] == 1 and route.call_count == 1
    missing = run_cli(["point", "evidence", "7", "--metric", "acc", "--lang", "en"])
    assert missing.exit_code == 2 and "--baseline" in missing.output
    assert run_cli(["point", "evidence", "7", *ARGS, "--rigor", "bogus=yes"]).exit_code == 2
    assert route.call_count == 1


def test_refused_runs_are_listed(server: FakeServer) -> None:
    route = server.route("POST", server.wpath("/points/P0007/evidence"))
    route.side_effect = lambda request: httpx.Response(
        422,
        json={
            "error": {
                "code": "point.evidence_runs_refused",
                "message": "refused",
                "details": {"point_id": "P0007", "runs": [{"run": "R0002", "reason": "other_point"}]},
            }
        },
    )
    result = run_cli(["point", "evidence", "7", *ARGS, "--lang", "en"])
    assert result.exit_code == 1
    assert f"R0002: {t('points.evidence.run_reason.other_point', 'en')}" in result.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize(
    ("code", "field", "options", "en", "zh"),
    [
        (
            "point.evidence_split_ambiguous", "splits", ["", "test"],
            "Splits: (no split), test", "可选的数据划分：（未划分）, test",
        ),
        (
            "point.evidence_metric_unknown", "available", ["acc", "loss"],
            "Metrics of these runs: acc, loss", "这些运行有的指标：acc, loss",
        ),
    ],
    ids=["splits", "metrics"],
)
def test_evidence_errors_list_choices(
    server: FakeServer, lang: str, code: str, field: str, options: list[str], en: str, zh: str
) -> None:
    path = server.wpath("/points/P0007/evidence")
    args = ["point", "evidence", "7", *ARGS, "--lang", lang]
    server.error("POST", path, code, 422, **{field: options})
    result = run_cli(args)
    assert result.exit_code == 1
    line = en if lang == "en" else zh
    assert line in result.output
    server.error("POST", path, code, 422, **{field: []})
    empty = run_cli(args)
    assert empty.exit_code == 1
    assert line.split(":" if lang == "en" else "：")[0] not in empty.output


@pytest.mark.parametrize("lang", LOCALES)
def test_evidence_refusal_uses_localized_status(server: FakeServer, lang: str) -> None:
    server.error(
        "POST", server.wpath("/points/P0007/evidence"), "point.evidence_refused", 409, reason="draft"
    )
    result = run_cli(["point", "evidence", "7", *ARGS, "--lang", lang])
    assert result.exit_code == 1
    assert t("points.status.draft", lang) in result.output
    assert t("cli.error.reason", lang, reason="draft") not in result.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("reason", ["disabled", "verifying"])
def test_preview_explains_why_targets_will_not_be_assessed(
    server: FakeServer, lang: str, reason: str
) -> None:
    assessment = {**PREVIEW["assessment"], "planned": False, "reason": reason}
    server.json("POST", server.wpath("/points/P0007/evidence"), {**PREVIEW, "assessment": assessment})
    result = run_cli(["point", "evidence", "7", *ARGS, "--dry-run", "--lang", lang])
    assert result.exit_code == 0
    assert "tier/ccf-b-ai-ml-conf" not in result.output
    prefix = "fine_assessment.reason" if reason == "disabled" else "assess_skip"
    label = t(f"cli.point.{prefix}.{reason}", lang)
    assert t("cli.point.evidence.wont_assess", lang, reason=label) in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_without_options_shows_the_record_and_the_runs(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/runs"), {"items": [{"id": "R0001", "status": "succeeded"}]})
    server.json("GET", server.wpath("/ledger"), {"items": [{"run_id": "R0001", "name": "acc"}]})
    result = run_cli(["point", "evidence", "7", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("points.evidence.none", lang) in result.output
    assert t("cli.point.evidence.run_line", lang, run="R0001", status=t("compute.run_status.succeeded", lang), metrics="acc") in result.output


def test_without_options_offers_metrics_from_the_second_ledger_page(server: FakeServer) -> None:
    server.json("GET", server.wpath("/runs"), {"items": [{"id": "R0001", "status": "succeeded"}]})
    entries = [{"run_id": "R0001", "name": "acc", "seed": seed} for seed in range(2000)]
    entries.append({"run_id": "R0001", "name": "last_metric", "seed": 1})

    def page(request: httpx.Request) -> httpx.Response:
        assert request.url.params["point"] == "P0007"
        offset = int(request.url.params.get("offset", 0))
        limit = int(request.url.params["limit"])
        assert limit <= 2000
        return httpx.Response(200, json={"items": entries[offset : offset + limit], "total": len(entries)})

    route = server.route("GET", server.wpath("/ledger"))
    route.side_effect = page
    result = run_cli(["point", "evidence", "7", "--lang", "en"])
    assert result.exit_code == 0
    assert "acc, last_metric" in result.output
    assert [int(call.request.url.params.get("offset", 0)) for call in route.calls] == [0, 2000]


def _render(point: dict[str, Any]) -> str:
    console = Console(width=200, record=True)
    console.print(render.point_detail(point))
    return console.export_text()


def test_the_hint_shows_only_for_a_borderline_verdict_without_experiment() -> None:
    def fit(level: str, code: str) -> dict[str, Any]:
        return {"target_id": "tier/x", "level": level, "record": {"threshold_gaps": [{"code": code}]}}

    hint = t("venues.gap.evidence_hint", "en")
    assert hint in _render({**POINT, "venue_fit": [fit("borderline", "evidence_missing")]})
    assert hint not in _render({**POINT, "venue_fit": [fit("meets", "evidence_missing")]})
    assert hint not in _render({**POINT, "venue_fit": [fit("borderline", "novelty_low")]})
    assert t("points.evidence.title", "en") in _render({**POINT, "experiment_evidence": EVIDENCE})


def test_show_marks_verdict_made_before_the_evidence() -> None:
    text = _render({
        **POINT, "venue_fit": [{"target_id": "tier/x", "level": "meets"}],
        "outdated_verdicts": ["tier/x"],
    })
    assert "made before the current evidence" in text
