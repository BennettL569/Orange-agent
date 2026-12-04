"""``orange point assess`` and the fine assessment after ``orange point select`` (plan D11a option C)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]
PROFILES = [
    {"id": "venue/jcp", "slug": "jcp", "kind": "venue", "name": "Journal of Computational Physics"},
    {"id": "venue/neurips", "slug": "neurips", "kind": "venue", "name": "NeurIPS"},
    {"id": "tier/ccf-b-ai-ml-conf", "slug": "ccf-b-ai-ml-conf", "kind": "tier", "name": "CCF-B"},
]
POINT = {
    "id": "P0007",
    "title": "Neural operators",
    "status": "verified",
    "revision": 4,
    "primary_target": None,
}


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    with FakeServer(orange_home) as fake:
        fake.json("GET", fake.wpath("/venues"), {"profiles": PROFILES, "targets": [], "problems": []})
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


PLAN = {
    "point_ids": ["P0002", "P0005"],
    "skipped": {"P0006": "not_verified"},
    "targets": {"P0002": ["venue/jcp"], "P0005": ["venue/jcp"]},
}
JOB = {"id": "J0011", "kind": "assess", "state": "pending", "params": {"point_ids": ["P0002", "P0005"]}}


def _assess_route(server: FakeServer, plan: dict[str, Any] = PLAN) -> Any:
    route = server.route("POST", server.wpath("/points:assess"))
    route.side_effect = lambda request: (
        httpx.Response(200, json=plan)
        if json.loads(request.content).get("dry_run")
        else httpx.Response(202, json=JOB)
    )
    return route


@pytest.mark.parametrize("lang", LOCALES)
def test_point_assess_shows_the_plan_then_starts_a_job(server: FakeServer, lang: str) -> None:
    route = _assess_route(server)
    declined = run_cli(["point", "assess", "2,5", "6", "--venue", "jcp", "--lang", lang], input="n\n")
    assert declined.exit_code == 1 and route.call_count == 1
    assert body(route, 0) == {"ids": ["P0002", "P0005", "P0006"], "targets": ["venue/jcp"], "dry_run": True}
    out = declined.output
    assert t("cli.point.assess_targets", lang, id="P0002", targets="venue/jcp") in out
    reason = t("cli.point.assess_skip.not_verified", lang)
    assert t("cli.point.assess_skipped", lang, id="P0006", reason=reason) in out
    assert t("cli.point.assess_confirm", lang, count=2, targets=2) in out
    assert t("cli.point.assess_default_targets", lang) not in out  # --venue given

    result = run_cli(["point", "assess", "2,5", "--venue", "jcp", "--budget", "2", "--yes", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"ids": ["P0002", "P0005"], "targets": ["venue/jcp"], "budget": 2.0}
    assert t("cli.point.assess_started", lang, count=2, id="J0011") in result.output


def test_point_assess_default_targets_json_and_unknown_venue(server: FakeServer) -> None:
    route = _assess_route(server)
    data = json.loads(run_cli(["--json", "point", "assess", "2", "5", "--yes"]).stdout)
    assert data["job"]["id"] == "J0011" and data["targets"] == PLAN["targets"]
    assert body(route, 0) == {"ids": ["P0002", "P0005"], "dry_run": True}
    assert "targets" not in body(route)
    result = run_cli(["--json", "point", "assess", "2"])
    assert json.loads(result.stdout)["error"]["code"] == "cli.confirmation_required"
    unknown = run_cli(["--json", "point", "assess", "2", "--venue", "nature-of-things", "--yes"])
    assert unknown.exit_code != 0 and json.loads(unknown.stdout)["error"]["code"] == "cli.venue.not_found"


@pytest.mark.parametrize("lang", LOCALES)
def test_point_assess_with_nothing_to_do_is_not_an_error(server: FakeServer, lang: str) -> None:
    route = _assess_route(
        server, {"point_ids": ["P0002"], "skipped": {"P0009": "archived"}, "targets": {"P0002": []}}
    )
    result = run_cli(["point", "assess", "2", "9", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.point.nothing_to_assess", lang) in result.output
    assert t("cli.point.assess_no_targets", lang, id="P0002") in result.output
    assert route.call_count == 1  # the dry run only


@pytest.mark.parametrize("lang", LOCALES)
def test_point_select_names_the_fine_assessment(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    fine = {"target": "venue/jcp", "planned": True, "reason": None}
    route = server.json(
        "POST", server.wpath("/points/P0007/select"), {**POINT, "status": "selected", "fine_assessment": fine}
    )
    result = run_cli(["point", "select", "7", "--venue", "JCP", "--yes", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route)["primary_venue"] == "venue/jcp"  # the short name became the profile id
    assert t("cli.point.fine_assessment.planned", lang, id="P0007", venue="venue/jcp") in result.output


@pytest.mark.parametrize(
    ("fine", "key", "kw"),
    [
        ({"target": None, "planned": False, "reason": "venue_not_found"}, "cli.point.fine_assessment.venue_not_found", {"venue": "Some Journal"}),
        ({"target": "Some Journal", "planned": False, "reason": "disabled"}, "cli.point.fine_assessment.skipped", {"reason": "disabled"}),
        ({"target": "tier/ccf-b-ai-ml-conf", "planned": False, "reason": "tier_target"}, "cli.point.fine_assessment.skipped", {"reason": "tier_target"}),
        ({"target": "venue/jcp", "planned": False, "reason": "legacy_scores"}, "cli.point.fine_assessment.skipped", {"reason": "legacy_scores"}),
    ],
)  # fmt: skip
def test_point_select_explains_why_there_is_none(
    server: FakeServer, fine: dict[str, Any], key: str, kw: dict[str, str]
) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    server.json(
        "POST", server.wpath("/points/P0007/select"), {**POINT, "status": "selected", "fine_assessment": fine}
    )
    result = run_cli(["point", "select", "7", "--venue", "Some Journal", "--yes"])
    assert result.exit_code == 0, result.output
    if "reason" in kw:
        kw = {"reason": t(f"cli.point.fine_assessment.reason.{kw['reason']}", "en")}
    assert t(key, "en", **kw) in result.output


def test_venue_show_lists_the_auto_generated_fields(server: FakeServer, orange_home: Path) -> None:
    import yaml
    from orange_core.resources import content_root

    data = yaml.safe_load((content_root() / "kb-venues" / "venues" / "jcp.yaml").read_text(encoding="utf-8"))
    data["openalex_id"] = "S148709879"
    data["exemplars"] = ["10.1016/j.jcp.2022.111902"]
    data["scope"]["topic_distribution"] = {
        "source": "S148709879",
        "from_year": 2023,
        "to_year": 2025,
        "works": 2179,
        "retrieved_at": "2026-12-04",
        "topics": [{"id": "T10173", "name": "Computational Fluid Dynamics", "share": 0.2056, "count": 448}],
    }
    (orange_home / "venues").mkdir(parents=True, exist_ok=True)
    (orange_home / "venues" / "jcp.yaml").write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")
    result = run_cli(["venue", "show", "jcp"])
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert t("cli.venue.show.topic_distribution", "en") in out
    assert "Computational Fluid Dynamics" in out and "2179" in out and "2023–2025" in out
    assert "https://doi.org/10.1016/j.jcp.2022.111902" in out and "S148709879" in out
