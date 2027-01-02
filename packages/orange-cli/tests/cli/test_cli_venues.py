"""venue list / show / target add|remove|list against a respx-mocked server, in en and zh-CN."""

from __future__ import annotations

import base64
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t
from orange_core.venues import ccf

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
    blind = t("cli.venue.show.author_names", lang)
    assert blind not in out  # its profile does not say
    shown = run_cli(["venue", "show", "venue/neurips", "--lang", lang]).output
    assert blind in shown and t("venues.author_names.hidden", lang) in shown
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


# ============================================================================================
# data-quality flags in venue list / show (stale, low-confidence only, checksum, imported ranks)
# ============================================================================================

JCR_RANK = {
    "name": "Journal of Computational Physics",
    "issn": "0021-9991",
    "eissn": "1090-2716",
    "abbr": None,
    "system": "jcr",
    "tier": "Q1",
    "edition": "JCR 2025",
    "source": "csv:jcr2025.csv",
    "license": "Clarivate (user import)",
    "retrieved_at": "2026-12-01",
    "venue_type": "journal",
    "in_basis": True,
    "attribution": None,
    "unconfirmed": False,
}
DOAJ_RANK = {
    **JCR_RANK,
    "system": "doaj",
    "tier": "listed",
    "edition": "2026-12-01",
    "source": "https://doaj.org/csv",
    "license": "CC BY-SA 4.0 (DOAJ)",
    "in_basis": False,
    "attribution": "doaj",
}


def _flagged_profiles() -> list[dict[str, Any]]:
    jcp = {
        **_profile(
            "venue/jcp",
            "Journal of Computational Physics",
            kind="venue",
            system="sci",
            tier="indexed",
            venue_type="journal",
        ),
        "discipline": "engineering",
        "stale_fields": ["ai_policy"],
        "low_confidence_only": True,
        "verified": True,
        "imported_ranks": [JCR_RANK, DOAJ_RANK],
    }
    broken = {**PROFILES[1], "verified": False, "stale_fields": [], "low_confidence_only": False}
    return [PROFILES[0], broken, jcp]


def _flat(text: str) -> str:
    return " ".join(text.split())


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_list_and_show_flag_data_quality(server: FakeServer, lang: str) -> None:
    profiles = _flagged_profiles()
    server.json("GET", server.wpath("/venues"), {**venues_body([target("venue/jcp")]), "profiles": profiles})
    out = _flat(run_cli(["venue", "list", "--lang", lang]).output)
    assert "⚠≈" in out and "✗" in out  # marks on the profiles (the name column may wrap)
    assert _flat(t("cli.venue.note.stale", lang)) in out
    assert _flat(t("cli.venue.note.low_estimate", lang)) in out
    assert _flat(t("cli.venue.note.unverified", lang)) in out
    # imported ranks complete the rank text (one per system the profile does not rank itself)
    assert t("venues.rank", lang, system="JCR", tier="Q1") in out

    result = run_cli(["venue", "show", "venue/jcp", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert t("venues.stale.fields", lang, fields="ai_policy") in out
    assert _flat(t("venues.confidence.low_estimate", lang)) in out
    assert t("cli.venue.ranks.title", lang) in out and "JCR 2025" in out and "csv:jcr2025.csv" in out
    assert t("cli.venue.basis", lang) in out  # jcr is in the project's evaluation basis
    assert _flat(t("venues.attribution.doaj", lang)) in out
    out = _flat(run_cli(["venue", "show", "tier/ccf-b-ai-ml-conf", "--lang", lang]).output)
    assert _flat(t("venues.verified.no", lang)) in out

    rows = json.loads(run_cli(["--json", "venue", "target", "list"]).stdout)["items"]
    assert rows[0]["stale_fields"] == ["ai_policy"] and rows[0]["low_confidence_only"] is True


def test_local_venue_list_uses_the_shared_profile_summary(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Outside a workspace the profiles are read locally, with the server's summary fields."""
    monkeypatch.chdir(tmp_path)
    data = json.loads(run_cli(["--json", "venue", "list", "--kind", "venue"]).stdout)
    jcp = next(p for p in data["items"] if p["id"] == "venue/jcp")
    assert {"stale_fields", "low_confidence_only", "verified", "schema_version", "imported_ranks"} <= set(jcp)
    assert jcp["verified"] is True and jcp["schema_version"] == 1


# ============================================================================================
# ranking lists: import / data / rank / download / facts
# ============================================================================================


def _import_result(**over: Any) -> dict[str, Any]:
    result: dict[str, Any] = {
        "system": "jcr",
        "edition": "JCR 2025",
        "count": 2,
        "total": 2,
        "replaced": 0,
        "skipped": 1,
        "sources": ["csv:jcr.csv"],
        "license": None,
        "retrieved_at": "2026-12-01T00:00:00Z",
        "warnings": [
            {"code": "missing_field", "row": 4, "message": "Row 4 skipped: missing tier."},
            {
                "code": "jcr_year_warning",
                "row": None,
                "message": "JCR editions are often labelled by data year.",
            },
        ],
    }
    result.update(over)
    return result


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_import_sends_the_path_and_shows_warnings(
    server: FakeServer, tmp_path: Path, lang: str
) -> None:
    csv = tmp_path / "jcr.csv"
    csv.write_text("name,issn,tier\nJournal of Computational Physics,0021-9991,Q1\n", encoding="utf-8")
    route = server.json("POST", "/venues/imports", {"results": [_import_result()], "items": []}, status=201)
    args = ["venue", "import", str(csv), "--system", "jcr", "--edition", "JCR 2025", "--type", "journal"]
    result = run_cli([*args, "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "path": str(csv.resolve()),
        "system": "jcr",
        "edition": "JCR 2025",
        "venue_type": "journal",
        "workspace": server.ws,  # recorded as venue.imported in the project
    }
    assert route.calls.last.request.url.params["locale"] == lang
    out = _flat(result.output)
    system = t("venues.system.jcr", lang)
    assert _flat(t("cli.venue.import.done", lang, count=2, system=system, edition="JCR 2025", total=2)) in out
    assert _flat(t("cli.venue.import.skipped", lang, count=1)) in out
    assert "⚠ JCR editions are often labelled by data year." in out
    assert "Row 4 skipped: missing tier." in out
    assert _flat(t("cli.venue.import.licence_note", lang)) in out
    data = json.loads(run_cli(["--json", "venue", "import", str(csv)]).stdout)
    assert data["results"][0]["warnings"][1]["code"] == "jcr_year_warning"


def test_venue_import_tier_option_and_need_tier(server: FakeServer, tmp_path: Path) -> None:
    csv = tmp_path / "cssci.csv"
    csv.write_text("期刊名称,ISSN\n管理世界,1002-5502\n", encoding="utf-8")
    server.error("POST", "/venues/imports", "venues.import_failed", 422, "no tier column", hint_tier="tier")
    for lang in LOCALES:
        result = run_cli(["venue", "import", str(csv), "--system", "cssci", "--edition", "2025", "--lang", lang])
        assert result.exit_code == 1
        assert _flat(t("errors.cli.venue.import.need_tier", lang, file="cssci.csv")) in _flat(result.output)
    done = _import_result(system="cssci", edition="2025", count=1, total=1, skipped=0, warnings=[])
    route = server.json("POST", "/venues/imports", {"results": [done], "items": []}, status=201)
    args = ["venue", "import", str(csv), "--system", "cssci", "--edition", "2025", "--tier", "core"]
    assert run_cli(args).exit_code == 0
    assert body(route)["tier"] == "core"


def test_venue_import_shows_a_warning_of_several_lists_once(server: FakeServer, tmp_path: Path) -> None:
    csv = tmp_path / "mixed.csv"
    csv.write_text("name,system,tier,edition\nA,jcr,Q1,JCR 2025\nB,sjr,Q2,SJR 2024\n", encoding="utf-8")
    note = {"code": "encoding_fallback", "row": None, "message": "Read as GB18030."}
    results = [
        _import_result(warnings=[note]),
        _import_result(system="sjr", edition="SJR 2024", warnings=[note]),
    ]
    server.json("POST", "/venues/imports", {"results": results, "items": []}, status=201)
    out = run_cli(["venue", "import", str(csv)]).output
    assert out.count("Read as GB18030.") == 1


def test_venue_import_outside_a_workspace_and_errors(
    tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    csv = tmp_path / "list.csv"
    csv.write_text("name,issn,system,tier\nX,0021-9991,jcr,Q1\n", encoding="utf-8")
    with FakeServer(orange_home) as fake:
        route = fake.json("POST", "/venues/imports", {"results": [_import_result(warnings=[])], "items": []})
        assert run_cli(["venue", "import", "list.csv"]).exit_code == 0
        assert body(route) == {"path": str(csv.resolve())}  # no workspace: nothing to record
        missing = run_cli(["venue", "import", "nope.csv"])
        assert missing.exit_code == 1 and route.call_count == 1
        path = str((tmp_path / "nope.csv").resolve())
        assert _flat(t("errors.cli.venue.import.no_file", "en", path=path)) in _flat(missing.output)
        fake.error("POST", "/venues/imports", "venues.import_failed", 422, "no valid rows", hint="edition")
        result = run_cli(["venue", "import", "list.csv", "--lang", "zh-CN"])
        assert result.exit_code == 1
        expected = t("errors.cli.venue.import.need_edition", "zh-CN", file="list.csv")
        assert _flat(expected) in _flat(result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_data_lists_and_removes(server: FakeServer, lang: str) -> None:
    lists = [
        {
            "key": "ccf-7th",
            "system": "ccf",
            "label": "CCF",
            "edition": "7th",
            "count": 640,
            "sources": ["https://www.ccf.org.cn/x.pdf"],
            "licenses": ["China Computer Federation (CCF); official list"],
            "retrieved_at": "2026-12-04T08:00:00Z",
            "attributions": ["ccf_official", "ccfddl"],
            "unconfirmed": 3,
            "custom": False,
        }
    ]
    server.json("GET", "/venues/imports", {"items": lists})
    result = run_cli(["venue", "data", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert "ccf-7th" in out and "640" in out and "2026-12-04" in out
    assert _flat(t("venues.data.unconfirmed", lang, count=3)) in out
    # a mixed-source list needs every attribution line
    assert _flat(t("venues.attribution.ccf_official", lang)) in out
    assert _flat(t("venues.attribution.ccfddl", lang)) in out
    server.json("GET", "/venues/imports", {"items": []})
    assert _flat(t("cli.venue.data.none", lang)) in _flat(run_cli(["venue", "data", "--lang", lang]).output)
    remove = server.json("DELETE", "/venues/imports/ccf-7th", {"removed": lists[0]})
    result = run_cli(["venue", "data", "remove", "ccf-7th", "--lang", lang])
    assert result.exit_code == 0 and remove.called
    assert _flat(t("cli.venue.data.removed", lang, system="CCF", edition="7th", count=640)) in _flat(
        result.output
    )
    server.error("DELETE", "/venues/imports/nope", "venues.import_not_found", 404)
    result = run_cli(["venue", "data", "remove", "nope", "--lang", lang])
    assert result.exit_code == 1 and _flat(t("errors.venues.import_not_found", lang)) in _flat(result.output)


def test_venue_rank_and_attribution(server: FakeServer) -> None:
    route = server.json(
        "GET",
        "/venues/ranks",
        {"items": [JCR_RANK, DOAJ_RANK], "attributions": ["Data: DOAJ (doaj.org), CC BY-SA 4.0"]},
    )
    result = run_cli(["venue", "rank", "0021-9991", "--system", "jcr", "--system", "doaj"])
    assert result.exit_code == 0, result.output
    params = route.calls.last.request.url.params
    assert params["q"] == "0021-9991" and params["systems"] == "jcr,doaj"
    out = _flat(result.output)
    assert "Journal of Computational Physics" in out and "JCR 2025" in out and "CC BY-SA 4.0" in out
    server.json("GET", "/venues/ranks", {"items": [], "attributions": []})
    assert _flat(t("cli.venue.rank.none", "en", query="zzz")) in _flat(
        run_cli(["venue", "rank", "zzz"]).output
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_download_ccf_prints_hosts_results_and_report(server: FakeServer, lang: str) -> None:
    report = {
        "official": True,
        "counts": {"journal-A": 37, "conference-A": 56},
        "matched": 80,
        "tier_conflicts": [{"name": "X", "official_tier": "A", "other_tier": "B", "other_source": "y"}],
        "unconfirmed": ["Z"],
        "hosts": ["www.ccf.org.cn", "api.openalex.org", "ccfddl.com"],
    }
    conflict = {"code": "ccf_tier_conflicts", "row": None, "message": "1 venue has another CCF tier."}
    results = [
        _import_result(system="ccf", edition="7th", count=93, total=93, skipped=0, warnings=[conflict]),
        _import_result(system="core", edition="CORE2023", count=10, total=10, skipped=0, warnings=[]),
    ]
    route = server.json(
        "POST", "/venues/downloads/ccf", {"results": results, "report": report, "items": []}, status=201
    )
    result = run_cli(["venue", "download", "ccf", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"workspace": server.ws}
    out = _flat(result.output)
    hosts = "www.ccf.org.cn, api.openalex.org, ccfddl.com"
    assert _flat(t("cli.venue.download.hosts", lang, hosts=hosts)) in out
    ccf = t("venues.system.ccf", lang)
    assert _flat(t("cli.venue.download.done", lang, count=93, system=ccf, edition="7th")) in out
    line = t(
        "cli.venue.download.report", lang, official="yes", entries=93, matched=80, conflicts=1, unconfirmed=1
    )
    assert _flat(line) in out
    assert "1 venue has another CCF tier." in out
    for key in ("ccf_official", "openalex", "ccfddl"):
        assert _flat(t(f"venues.attribution.{key}", lang)) in out
    data = json.loads(run_cli(["--json", "venue", "download", "ccf"]).stdout)
    assert data["report"]["matched"] == 80 and len(data["results"]) == 2


def test_venue_download_doaj_and_refusal(server: FakeServer) -> None:
    doaj = _import_result(system="doaj", edition="2026-12-04", count=20000, warnings=[])
    server.json("POST", "/venues/downloads/doaj", {"results": [doaj], "items": []}, status=201)
    out = _flat(run_cli(["venue", "download", "doaj"]).output)
    # the hosts come from orange_core (DOAJ_HOSTS), the S3 redirect target included
    hosts = "doaj.org, doaj-live-journal-csv.s3.amazonaws.com"
    assert _flat(t("cli.venue.download.hosts", "en", hosts=hosts)) in out
    assert _flat(t("venues.attribution.doaj", "en")) in out
    server.error("POST", "/venues/downloads/doaj", "venues.offline", 409, "off", reason="external_search_off")
    result = run_cli(["venue", "download", "doaj"])
    assert result.exit_code == 1 and _flat(t("errors.venues.offline", "en")) in _flat(result.output)
    assert run_cli(["venue", "download", "everything"]).exit_code == 2


# ============================================================================================
# venue download ccf --file (a PDF the user saved from the CCF site)
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_download_ccf_file_sends_the_pdf(server: FakeServer, tmp_path: Path, lang: str) -> None:
    pdf = tmp_path / "ccf.pdf"
    pdf.write_bytes(b"%PDF-1.4 synthetic")
    warning = {"code": "ccf_from_file", "row": None, "message": "Read from the PDF you provided."}
    results = [
        _import_result(system="ccf", edition="7th-2026", count=1, total=1, skipped=0, warnings=[warning])
    ]
    report = {
        "official": True,
        "user_file": True,
        "counts": {"conference-A": 1},
        "matched": 0,
        "tier_conflicts": [],
        "unconfirmed": [],
        "hosts": [],
    }
    items = [
        {"key": "ccf-7th-2026", "system": "ccf", "edition": "7th-2026", "attributions": ["ccf_official"]}
    ]
    route = server.json(
        "POST", "/venues/imports/ccf", {"results": results, "report": report, "items": items}, status=201
    )
    download = server.route("POST", "/venues/downloads/ccf")
    result = run_cli(["venue", "download", "ccf", "--file", str(pdf), "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "content_base64": base64.b64encode(b"%PDF-1.4 synthetic").decode("ascii"),
        "workspace": server.ws,
    }
    assert route.calls.last.request.url.params["locale"] == lang
    assert not download.called  # the file never goes through the download route
    out = _flat(result.output)
    hosts = "api.openalex.org, ccfddl.com"  # www.ccf.org.cn is never contacted
    assert _flat(t("cli.venue.download.file_note", lang, file=str(pdf.resolve()), hosts=hosts)) in out
    ccf_label = t("venues.system.ccf", lang)
    assert _flat(t("cli.venue.download.done", lang, count=1, system=ccf_label, edition="7th-2026")) in out
    assert _flat(t("venues.attribution.ccf_official", lang)) in out
    assert run_cli(["venue", "download", "ccf", "-f", str(pdf)]).exit_code == 0  # short option
    data = json.loads(run_cli(["--json", "venue", "download", "ccf", "--file", str(pdf)]).stdout)
    assert data["report"]["user_file"] is True


def test_venue_download_ccf_file_missing(server: FakeServer, tmp_path: Path) -> None:
    route = server.route("POST", "/venues/imports/ccf")
    missing = tmp_path / "nope.pdf"
    result = run_cli(["venue", "download", "ccf", "--file", str(missing)])
    assert result.exit_code == 1 and not route.called
    path = str(missing.resolve())
    assert _flat(t("errors.cli.venue.import.no_file", "en", path=path)) in _flat(result.output)


def test_venue_download_ccf_file_too_large(server: FakeServer, tmp_path: Path) -> None:
    from orange_core.venues.ccf import MAX_PDF_BYTES

    big = tmp_path / "big.pdf"
    with open(big, "wb") as fh:  # a sparse file: the size is checked before anything is read
        fh.truncate(MAX_PDF_BYTES + 1)
    route = server.route("POST", "/venues/imports/ccf")
    result = run_cli(["venue", "download", "ccf", "--file", str(big)])
    assert result.exit_code == 1 and not route.called
    out = _flat(result.output)
    assert _flat(t("errors.venues.ccf_file_rejected.reason.too_large", "en")) in out
    assert ccf.CCF_LANDING_URL in out


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_download_file_only_ccf(server: FakeServer, tmp_path: Path, lang: str) -> None:
    pdf = tmp_path / "list.pdf"
    pdf.write_bytes(b"%PDF-1.4 synthetic")
    result = run_cli(["venue", "download", "doaj", "--file", str(pdf), "--lang", lang])
    assert result.exit_code == 2
    assert _flat(t("errors.cli.venue.download.file_only_ccf", lang)) in _flat(result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_download_ccf_file_rejected_by_the_server(
    server: FakeServer, tmp_path: Path, lang: str
) -> None:
    pdf = tmp_path / "page.pdf"
    pdf.write_bytes(b"%PDF-1.4 not the list")
    server.error(
        "POST",
        "/venues/imports/ccf",
        "venues.ccf_file_rejected",
        422,
        "the CCF PDF was rejected (not_ccf_list)",
        reason="not_ccf_list",
        url=ccf.CCF_LANDING_URL,
        expected_edition="7th-2026",
    )
    result = run_cli(["venue", "download", "ccf", "--file", str(pdf), "--lang", lang])
    assert result.exit_code == 1
    out = _flat(result.output)
    assert _flat(t("errors.venues.ccf_file_rejected.reason.not_ccf_list", lang)) in out
    assert ccf.CCF_LANDING_URL in out


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_download_refused_prints_the_way_out(server: FakeServer, lang: str) -> None:
    warning = {
        "code": "ccf_official_unavailable",
        "row": None,
        "message": t(
            "venues.import.ccf_official_unavailable",
            lang,
            cause="refused",
            reason="HTTP 403",
            url=ccf.CCF_LANDING_URL,
        ),
    }
    results = [_import_result(system="ccf", edition="7th-2026", count=2, total=2, skipped=0, warnings=[warning])]
    report = {
        "official": False,
        "counts": {},
        "matched": 0,
        "tier_conflicts": [],
        "unconfirmed": [],
        "hosts": ["www.ccf.org.cn", "api.openalex.org", "ccfddl.com"],
    }
    server.json(
        "POST", "/venues/downloads/ccf", {"results": results, "report": report, "items": []}, status=201
    )
    result = run_cli(["venue", "download", "ccf", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    assert "⚠" in out and _flat(warning["message"]) in out
    assert ccf.CCF_LANDING_URL in out and "--file" in out


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_download_kept_list_prints_no_saved_line(server: FakeServer, lang: str) -> None:
    warning = {
        "code": "ccf_official_kept",
        "row": None,
        "message": t(
            "venues.import.ccf_official_kept",
            lang,
            cause="refused",
            reason="HTTP 403",
            url=ccf.CCF_LANDING_URL,
            edition="7th-2026",
        ),
    }
    results = [
        _import_result(system="ccf", edition="7th-2026", count=0, total=681, skipped=0, warnings=[warning]),
        _import_result(system="core", edition="ccfddl", count=10, total=10, skipped=0, warnings=[]),
    ]
    report = {
        "official": True,
        "counts": {"conference-A": 58},
        "matched": 0,
        "tier_conflicts": [],
        "unconfirmed": [],
        "hosts": [],
    }
    items = [
        {
            "key": "ccf-7th-2026",
            "system": "ccf",
            "edition": "7th-2026",
            "attributions": ["ccf_official", "openalex", "ccfddl"],
        },
        {"key": "core-ccfddl", "system": "core", "edition": "ccfddl", "attributions": ["ccfddl"]},
    ]
    server.json(
        "POST", "/venues/downloads/ccf", {"results": results, "report": report, "items": items}, status=201
    )
    result = run_cli(["venue", "download", "ccf", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = _flat(result.output)
    saved_zero = t(
        "cli.venue.download.done", lang, count=0, system=t("venues.system.ccf", lang), edition="7th-2026"
    )
    assert _flat(saved_zero) not in out  # the kept list was not written again
    assert "⚠" in out and _flat(warning["message"]) in out
    saved_core = t(
        "cli.venue.download.done", lang, count=10, system=t("venues.system.core", lang), edition="ccfddl"
    )
    assert _flat(saved_core) in out
    # open data reused from this computer needs its attribution even though hosts is empty
    assert _flat(t("venues.attribution.openalex", lang)) in out
    assert out.count(_flat(t("venues.attribution.ccfddl", lang))) == 1


@pytest.mark.parametrize("lang", LOCALES)
def test_venue_facts(server: FakeServer, lang: str) -> None:
    facts = {
        "openalex_id": "S1",
        "display_name": "Journal of Computational Physics",
        "issn_l": "0021-9991",
        "issns": ["0021-9991", "1090-2716"],
        "publisher": "Elsevier BV",
        "type": "journal",
        "is_oa": False,
        "is_in_doaj": False,
        "apc_usd": 3450,
        "works_count": 20000,
        "cited_by_count": 900000,
        "h_index": 300,
        "homepage_url": "https://example.org/jcp",
        "topics": ["Computational Fluid Dynamics"],
        "source_url": "https://openalex.org/S1",
    }
    answer = {
        "facts": facts,
        "imported_ranks": [JCR_RANK],
        "doaj": None,
        "attributions": [t("venues.attribution.openalex", lang)],
    }
    route = server.json("GET", "/venues/facts", answer)
    result = run_cli(["venue", "facts", "0021-9991", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["workspace"] == server.ws
    out = _flat(result.output)
    assert "Elsevier BV" in out and "3450" in out and "Computational Fluid Dynamics" in out
    assert t("cli.venue.facts.no", lang) in out and t("cli.venue.ranks.title", lang) in out
    assert _flat(t("venues.attribution.openalex", lang)) in out
    server.json(
        "GET", "/venues/facts", {"facts": None, "imported_ranks": [], "doaj": None, "attributions": []}
    )
    out = _flat(run_cli(["venue", "facts", "nothing", "--lang", lang]).output)
    assert _flat(t("cli.venue.facts.none", lang, query="nothing")) in out
