"""venue list / show / target add|remove|list against a respx-mocked server, in en and zh-CN."""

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


def _profile(pid: str, name: str, *, kind: str, system: str, tier: str, venue_type: str) -> dict[str, Any]:
    return {
        "id": pid,
        "slug": pid.split("/", 1)[1],
        "name": name,
        "kind": kind,
        "system": system,
        "tier": tier,
        "systems": {system: tier},
        "venue_type": venue_type,
        "discipline": "cs",
        "profile_version": "2026.11.1",
        "default_confidence": "medium",
        "layer": "builtin",
    }


# real built-in ids, so `venue show` / `--search` also find the profiles' details locally
PROFILES = [
    _profile(
        "tier/ccf-a-ai-ml-conf",
        "CCF-A AI / ML conference (tier class)",
        kind="tier",
        system="ccf",
        tier="A",
        venue_type="conference",
    ),
    _profile(
        "tier/ccf-b-ai-ml-conf",
        "CCF-B AI / ML conference (tier class)",
        kind="tier",
        system="ccf",
        tier="B",
        venue_type="conference",
    ),
    _profile(
        "tier/sci-q1-comp-mechanics",
        "SCI Q1 computational mechanics journal (tier class)",
        kind="tier",
        system="jcr",
        tier="Q1",
        venue_type="journal",
    ),
    _profile("venue/neurips", "NeurIPS", kind="venue", system="ccf", tier="A", venue_type="conference"),
]


def venues_body(targets: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {"profiles": PROFILES, "targets": targets or [], "systems": [], "problems": []}


def target(pid: str, priority: str = "primary") -> dict[str, Any]:
    return {"id": pid, "priority": priority, "profile_id": pid, "weight_profile": None}


# ============================================================================================
# venue list / show
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_list_marks_targets_and_localizes(server: FakeServer, lang: str) -> None:
    route = server.json(
        "GET", server.wpath("/venues"), venues_body([target("tier/ccf-b-ai-ml-conf", "secondary")])
    )
    result = run_cli(["venue", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["locale"] == lang  # profile names in the UI language
    out = result.output
    for p in PROFILES:
        assert p["id"] in out
    assert t("venues.kind.tier", lang) in out and t("venues.type.journal", lang) in out
    assert t("venues.rank", lang, system="CCF", tier="B") in out
    assert t("venues.priority.secondary", lang) in out
    assert t("cli.venue.count", lang, count=4) in out
    assert t("cli.venue.list_hint", lang) in out


def test_venue_list_filters_by_kind_and_search(server: FakeServer) -> None:
    server.json("GET", server.wpath("/venues"), venues_body())
    out = run_cli(["venue", "list", "--kind", "venue"]).output
    assert "venue/neurips" in out and "tier/ccf-a-ai-ml-conf" not in out
    out = run_cli(["venue", "list", "--search", "ccf b"]).output
    assert "tier/ccf-b-ai-ml-conf" in out and "tier/ccf-a-ai-ml-conf" not in out
    # words of the scope / topics of the profile files count too
    out = run_cli(["venue", "list", "--kind", "tier", "--search", "finite element"]).output
    assert "tier/sci-q1-comp-mechanics" in out and "ccf" not in out
    result = run_cli(["venue", "list", "--search", "no such venue anywhere"])
    assert result.exit_code == 0 and t("cli.venue.none", "en") in result.output
    data = json.loads(run_cli(["--json", "venue", "list", "--kind", "tier"]).stdout)
    assert [p["id"] for p in data["items"]] == [p["id"] for p in PROFILES if p["kind"] == "tier"]
    assert data["targets"] == []


def test_venue_list_without_workspace_reads_profiles_locally(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # no workspace, no server
    result = run_cli(["venue", "list", "--kind", "tier", "--lang", "zh-CN"])
    assert result.exit_code == 0, result.output
    assert "tier/ccf-b-ai-ml-conf" in result.output and "venue/neurips" not in result.output
    assert "CCF-B 类人工智能" in result.output  # Chinese profile name
    result = run_cli(["venue", "show", "neurips"])
    assert result.exit_code == 0, result.output
    assert "venue/neurips" in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_show_by_slug_with_profile_details(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/venues"), venues_body([target("tier/ccf-b-ai-ml-conf")]))
    result = run_cli(["venue", "show", "CCF-B-AI-ML-CONF", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "tier/ccf-b-ai-ml-conf" in out
    assert t("venues.priority.primary", lang) in out
    assert t("cli.venue.show.criteria", lang) in out and t("cli.venue.show.evidence_bar", lang) in out
    # the profile's own disclaimer, in the interface language
    assert ("not an official standard" if lang == "en" else "非官方标准") in out
    data = json.loads(run_cli(["--json", "venue", "show", "ccf-b-ai-ml-conf"]).stdout)
    assert data["id"] == "tier/ccf-b-ai-ml-conf" and data["target"]["priority"] == "primary"
    assert data["profile"]["review_criteria"]


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_show_unknown_lists_candidates(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/venues"), venues_body())
    result = run_cli(["venue", "show", "ccf", "--lang", lang])
    assert result.exit_code == 1
    candidates = "tier/ccf-a-ai-ml-conf, tier/ccf-b-ai-ml-conf"
    expected = t("errors.cli.venue.not_found", lang, id="ccf", has_candidates="yes", candidates=candidates)
    assert expected in " ".join(result.output.split())
    assert t("cli.hint.cli.venue.not_found", lang) in result.output
    result = run_cli(["--json", "venue", "show", "zzz"])
    error = json.loads(result.stdout)["error"]
    assert error["code"] == "cli.venue.not_found" and error["details"]["has_candidates"] == "no"


def test_venue_slug_prefers_the_specific_venue(server: FakeServer) -> None:
    profiles = [*PROFILES, {**PROFILES[3], "id": "tier/neurips", "kind": "tier", "name": "Tier neurips"}]
    server.json("GET", server.wpath("/venues"), {**venues_body(), "profiles": profiles})
    data = json.loads(run_cli(["--json", "venue", "show", "neurips"]).stdout)
    assert data["id"] == "venue/neurips"


# ============================================================================================
# venue target add / remove / list
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_target_add_patches_the_project_config(server: FakeServer, lang: str) -> None:
    existing = [target("venue/neurips", "secondary")]
    after = [*existing, target("tier/ccf-b-ai-ml-conf")]
    server.router.get(server.wpath("/venues")).mock(
        side_effect=[
            httpx.Response(200, json=venues_body(existing)),
            httpx.Response(200, json=venues_body(after)),
        ]
    )
    patch = server.json("PATCH", server.wpath("/config"), {"venues": {"targets": after}})
    result = run_cli(["venue", "target", "add", "ccf-b-ai-ml-conf", "--priority", "primary", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(patch) == {
        "venues": {
            "targets": [
                {"id": "venue/neurips", "priority": "secondary"},
                {"id": "tier/ccf-b-ai-ml-conf", "priority": "primary"},
            ]
        }
    }
    out = " ".join(result.output.split())
    assert (
        t(
            "cli.venue.target.added",
            lang,
            id="tier/ccf-b-ai-ml-conf",
            name=PROFILES[1]["name"],
            priority=t("venues.priority.primary", lang),
        )
        in out
    )
    # the list after the change: the primary target first
    assert out.index("tier/ccf-b-ai-ml-conf", out.index(t("cli.venue.col.priority", lang))) < out.rindex(
        "venue/neurips"
    )


def test_target_add_changes_priority_or_does_nothing(server: FakeServer) -> None:
    current = [target("tier/ccf-b-ai-ml-conf"), target("venue/neurips", "secondary")]
    server.json("GET", server.wpath("/venues"), venues_body(current))
    patch = server.json("PATCH", server.wpath("/config"), {})
    result = run_cli(["venue", "target", "add", "tier/ccf-b-ai-ml-conf"])
    assert result.exit_code == 0, result.output
    assert not patch.called
    assert t(
        "cli.venue.target.unchanged",
        "en",
        id="tier/ccf-b-ai-ml-conf",
        name="",
        priority=t("venues.priority.primary", "en"),
    ) in " ".join(result.output.split())
    data = json.loads(run_cli(["--json", "venue", "target", "add", "neurips", "-p", "fallback"]).stdout)
    assert data["result"] == "updated"
    assert body(patch) == {
        "venues": {
            "targets": [
                {"id": "tier/ccf-b-ai-ml-conf", "priority": "primary"},
                {"id": "venue/neurips", "priority": "fallback"},
            ]
        }
    }


def test_target_add_without_priority_adds_a_secondary_next_to_a_primary(server: FakeServer) -> None:
    """Regression: every ``target add`` without --priority added a primary target, so a project got
    two of them."""
    current = [target("tier/ccf-b-ai-ml-conf")]
    server.json("GET", server.wpath("/venues"), venues_body(current))
    patch = server.json("PATCH", server.wpath("/config"), {})
    result = run_cli(["venue", "target", "add", "neurips"])
    assert result.exit_code == 0, result.output
    assert body(patch)["venues"]["targets"][-1] == {"id": "venue/neurips", "priority": "secondary"}


def test_target_add_unknown_profile_is_refused(server: FakeServer) -> None:
    server.json("GET", server.wpath("/venues"), venues_body())
    patch = server.route("PATCH", server.wpath("/config"))
    result = run_cli(["venue", "target", "add", "ccf-z"])
    assert result.exit_code == 1 and not patch.called
    assert "ccf-z" in result.output
    assert run_cli(["venue", "target", "add", "neurips", "--priority", "best"]).exit_code == 2


@pytest.mark.parametrize("lang", LOCALES)
def test_target_remove(server: FakeServer, lang: str) -> None:
    current = [target("tier/ccf-b-ai-ml-conf"), target("venue/neurips", "secondary")]
    server.json("GET", server.wpath("/venues"), venues_body(current))
    patch = server.json("PATCH", server.wpath("/config"), {})
    result = run_cli(["venue", "target", "remove", "ccf-b-ai-ml-conf", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(patch) == {"venues": {"targets": [{"id": "venue/neurips", "priority": "secondary"}]}}
    assert t("cli.venue.target.removed", lang, id="tier/ccf-b-ai-ml-conf") in result.output
    result = run_cli(["venue", "target", "remove", "tier/sci-q1-comp-mechanics", "--lang", lang])
    assert result.exit_code == 1
    assert t("errors.cli.venue.not_a_target", lang, id="tier/sci-q1-comp-mechanics") in result.output
    assert t("cli.hint.cli.venue.not_a_target", lang) in result.output


def test_target_remove_a_target_without_profile(server: FakeServer) -> None:
    """A hand-written target whose profile no longer exists can still be removed by its id."""
    stale = {"id": "Old-Venue", "priority": "primary", "profile_id": None, "weight_profile": None}
    server.json("GET", server.wpath("/venues"), venues_body([stale]))
    patch = server.json("PATCH", server.wpath("/config"), {})
    listed = run_cli(["venue", "target", "list"])
    assert "Old-Venue" in listed.output and t("cli.venue.target.unresolved", "en") in listed.output
    assert run_cli(["venue", "target", "remove", "old-venue"]).exit_code == 0
    assert body(patch) == {"venues": {"targets": []}}


@pytest.mark.parametrize("lang", LOCALES)
def test_target_list(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/venues"), venues_body())
    result = run_cli(["venue", "target", "list", "--lang", lang])
    assert result.exit_code == 0
    assert t("cli.venue.target.none", lang) in " ".join(result.output.split())
    current = [target("venue/neurips", "fallback"), target("tier/ccf-a-ai-ml-conf", "primary")]
    server.json("GET", server.wpath("/venues"), venues_body(current))
    data = json.loads(run_cli(["--json", "venue", "target", "list"]).stdout)
    assert [(r["id"], r["priority"]) for r in data["items"]] == [
        ("tier/ccf-a-ai-ml-conf", "primary"),
        ("venue/neurips", "fallback"),
    ]
    assert data["items"][0]["name"] == PROFILES[0]["name"]


def test_target_commands_need_a_workspace(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    result = run_cli(["venue", "target", "list"])
    assert result.exit_code == 1
    assert t("errors.cli.no_workspace", "en") in result.output
