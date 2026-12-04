"""``orange ref list|show|add|from-point|confirm|remove|check-retractions|fetch|text`` and the retraction
line of ``orange paper cite-check``, against a respx-mocked server."""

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

ENTRY: dict[str, Any] = {
    "citekey": "lovelace2021attention",
    "key": "doi:10.1000/attn",
    "title": "Attention over molecular graphs",
    "authors": ["Ada Lovelace"],
    "year": 2021,
    "venue": "Journal of Tests",
    "type": "article-journal",
    "doi": "10.1000/attn",
    "arxiv": None,
    "dblp": None,
    "openalex": None,
    "url": None,
    "status": "verified",
    "verified": True,
    "citable": True,
    "retracted": False,
    "method": "doi",
    "note": None,
    "checked_at": "2026-11-20T00:00:00.000Z",
    "issues": [],
    "retraction": None,
    "retraction_checkable": True,
    "retraction_checked_at": "2026-11-20T00:00:00.000Z",
    "retraction_fresh": False,
    "concern": False,
    "fulltext": None,
    "fulltext_available": False,
    "oa_pdf_url": None,
    "revision": 1,
    "added_at": "2026-11-20T00:00:00.000Z",
    "updated_at": "2026-11-20T00:00:00.000Z",
}
UNVERIFIED = {**ENTRY, "citekey": "hopper1987handbook", "key": None, "doi": None, "title": "A handbook",
              "status": "unverified", "verified": False, "citable": False, "method": None,
              "retraction_checkable": False, "fulltext_available": True}  # fmt: skip
REPORT = {
    "checked": ["lovelace2021attention"],
    "skipped_fresh": [],
    "no_doi": [],
    "missing": [],
    "newly_retracted": [],
    "retracted": [],
    "unretracted": [],
    "unknown": [],
    "concerns": [],
    "errors": [],
    "offline": False,
}
FULLTEXT = {
    "origin": "arxiv_source",
    "parsed": "references/parsed/lovelace2021attention.md",
    "pdf": None,
    "source_dir": "references/parsed/lovelace2021attention.source",
    "hidden_removed": {"comment": 2},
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
def test_list_and_show(server: FakeServer, lang: str) -> None:
    counts = {"total": 2, "citable": 1, "unverified": 1, "retracted": 0, "fulltext": 1}
    route = server.json("GET", server.wpath("/references"), {"items": [ENTRY, UNVERIFIED], "counts": counts})
    result = run_cli(["ref", "list", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "lovelace2021attention" in result.output and "hopper1987handbook" in result.output
    assert t("cli.ref.status.unverified", lang) in result.output
    assert t("cli.ref.counts", lang, **counts) in result.output.replace("\n", " ")
    result = run_cli(["ref", "list", "--status", "unverified", "--json"])
    assert result.exit_code == 0 and json.loads(result.output)["counts"] == counts
    assert route.calls[-1].request.url.params["status"] == "unverified"

    server.json("GET", server.wpath("/references/lovelace2021attention"), ENTRY)
    result = run_cli(["ref", "show", "lovelace2021attention", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "Attention over molecular graphs" in result.output and "doi: 10.1000/attn" in result.output
    assert t("cli.ref.show.no_fulltext", lang) in result.output


def test_add(server: FakeServer) -> None:
    route = server.json("POST", server.wpath("/references"), {"entry": ENTRY, "created": True, "verification": {}}, status=201)
    result = run_cli(["ref", "add", "10.1000/attn", "--author", "Ada Lovelace", "--year", "2021"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"text": "10.1000/attn", "authors": ["Ada Lovelace"], "year": 2021}
    assert t("cli.ref.add.added", "en", citekey="lovelace2021attention") in result.output

    route = server.json("POST", server.wpath("/references"), {"entry": UNVERIFIED, "created": True, "verification": {}}, status=201)
    result = run_cli(["ref", "add", "A handbook", "--allow-unverified", "--citekey", "hopper1987handbook"])
    assert result.exit_code == 0, result.output
    assert body(route)["allow_unverified"] is True and body(route)["citekey"] == "hopper1987handbook"
    assert "orange ref confirm hopper1987handbook" in result.output.replace("\n", " ")


def test_add_not_verified_exits_1_with_the_reasons(server: FakeServer) -> None:
    server.error(
        "POST",
        server.wpath("/references"),
        "references.not_verified",
        422,
        exists=False,
        issues=["not_found"],
        issue_details=[{"code": "not_found", "blocking": True, "details": {"identifier": "doi:10.9/x"}}],
        candidates=[{"key": "doi:10.1000/attn", "title": "Attention over molecular graphs", "year": 2021, "authors": ["Ada Lovelace"]}],
    )
    result = run_cli(["ref", "add", "10.9/x"])
    assert result.exit_code == 1
    out = result.output.replace("\n", " ")
    assert t("cli.ref.add.candidates", "en") in out and "Attention over molecular graphs" in out
    assert "--allow-unverified" in out
    result = run_cli(["ref", "add", "10.9/x", "--json"])
    assert result.exit_code == 1 and json.loads(result.output)["error"]["code"] == "references.not_verified"


def test_from_point(server: FakeServer) -> None:
    items = [
        {"key": "doi:10.1000/attn", "title": "Attention", "points": ["P0001"], "outcome": "added", "citekey": "a2021"},
        {"key": "doi:10.1000/gone", "title": "Gone", "points": ["P0001"], "outcome": "not_verified", "issues": ["retracted"]},
    ]  # fmt: skip
    route = server.json("POST", server.wpath("/references:from-points"), {"items": items})
    result = run_cli(["ref", "from-point", "1", "P0002", "--key", "doi:10.1000/attn"])
    assert result.exit_code == 1  # a work could not be verified
    assert body(route) == {"points": ["P0001", "P0002"], "keys": ["doi:10.1000/attn"]}
    assert t("cli.ref.from_point.summary", "en", added=1, failed=1, total=2) in result.output
    server.json("POST", server.wpath("/references:from-points"), {"items": items[:1]})
    assert run_cli(["ref", "from-point", "1"]).exit_code == 0


def test_confirm_and_remove(server: FakeServer) -> None:
    route = server.json("POST", server.wpath("/references/hopper1987handbook/confirm"), {**UNVERIFIED, "verified": True})
    result = run_cli(["ref", "confirm", "hopper1987handbook", "--note", "Checked the catalogue", "--revision", "3"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"note": "Checked the catalogue", "revision": 3}

    removed = server.json("DELETE", server.wpath("/references/hopper1987handbook"), None, status=204)
    result = run_cli(["ref", "remove", "hopper1987handbook"], input="n\n")
    assert removed.call_count == 0 and t("cli.ref.remove.aborted", "en") in result.output
    result = run_cli(["ref", "remove", "hopper1987handbook", "--yes"])
    assert result.exit_code == 0 and removed.call_count == 1
    assert t("cli.ref.removed", "en", citekey="hopper1987handbook") in result.output


def test_check_retractions(server: FakeServer) -> None:
    route = server.json("POST", server.wpath("/references:check-retractions"), REPORT)
    result = run_cli(["ref", "check-retractions", "--paper", "1", "--force"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"paper": "W0001", "force": True}
    assert t("cli.ref.retractions.summary", "en", checked=1, fresh=0, retracted=0, errors=0) in result.output

    bad = {**REPORT, "newly_retracted": ["lovelace2021attention"], "retracted": ["lovelace2021attention"],
           "errors": [{"citekey": "x2020", "code": "literature.source_unavailable"}]}  # fmt: skip
    server.json("POST", server.wpath("/references:check-retractions"), bad)
    result = run_cli(["ref", "check-retractions", "lovelace2021attention", "x2020"])
    assert result.exit_code == 1  # a checked work is retracted
    assert t("cli.ref.retractions.retracted", "en", citekey="lovelace2021attention") in result.output
    assert "x2020" in result.output
    result = run_cli(["ref", "check-retractions", "--json"])
    assert result.exit_code == 1 and json.loads(result.output)["retracted"] == ["lovelace2021attention"]


def test_fetch_one_several_and_all(server: FakeServer) -> None:
    ok = server.json("POST", server.wpath("/references/lovelace2021attention/fulltext"), {"entry": ENTRY, "fulltext": FULLTEXT})
    result = run_cli(["ref", "fetch", "lovelace2021attention", "--prefer", "source"])
    assert result.exit_code == 0, result.output
    assert body(ok) == {"prefer": "source"}
    assert FULLTEXT["parsed"] in result.output.replace("\n", "")
    assert t("cli.ref.fetched_hidden", "en", count=2) in result.output

    server.error("POST", server.wpath("/references/hopper1987handbook/fulltext"), "references.no_open_access", 404, reason="none")
    gone = {**ENTRY, "citekey": "hopper2020gone", "status": "retracted", "retracted": True, "citable": False}
    gone_route = server.error("POST", server.wpath("/references/hopper2020gone/fulltext"), "references.fulltext_retracted", 409)
    listing = {"items": [ENTRY, {**UNVERIFIED, "fulltext_available": False}, gone], "counts": {}}
    server.json("GET", server.wpath("/references"), listing)
    result = run_cli(["ref", "fetch", "--all", "--refresh"])
    assert result.exit_code == 1  # one of the two failed; the other was still fetched
    assert body(ok) == {"prefer": "auto", "refresh": True}
    assert t("cli.ref.fetch.summary", "en", fetched=1, failed=1) in result.output
    assert gone_route.call_count == 0  # retracted works are skipped, not counted as failures
    result = run_cli(["ref", "fetch", "lovelace2021attention", "hopper1987handbook", "--json"])
    items = json.loads(result.output)["items"]
    assert [(i["citekey"], i["ok"]) for i in items] == [("lovelace2021attention", True), ("hopper1987handbook", False)]
    assert items[1]["error"]["code"] == "references.no_open_access"

    assert run_cli(["ref", "fetch"]).exit_code != 0  # citekeys or --all
    assert run_cli(["ref", "fetch", "x", "--all"]).exit_code != 0


def test_fetch_stops_when_downloads_are_off(server: FakeServer) -> None:
    first = server.error(
        "POST", server.wpath("/references/a2020/fulltext"), "references.offline", 409, reason="demo"
    )
    second = server.json("POST", server.wpath("/references/b2021/fulltext"), {"entry": ENTRY, "fulltext": FULLTEXT})
    result = run_cli(["ref", "fetch", "a2020", "b2021"])
    assert result.exit_code == 1
    assert first.call_count == 1 and second.call_count == 0  # every other entry would fail the same way


def test_text(server: FakeServer) -> None:
    server.json(
        "GET",
        server.wpath("/references/lovelace2021attention/fulltext"),
        {"citekey": "lovelace2021attention", "path": FULLTEXT["parsed"], "text": "# Attention\n\nBody.", "truncated": True, "origin": "arxiv_source"},
    )  # fmt: skip
    result = run_cli(["ref", "text", "lovelace2021attention"])
    assert result.exit_code == 0 and "Body." in result.output
    assert FULLTEXT["parsed"] in result.output.replace("\n", "")


def test_cite_check_prints_the_retraction_recheck(server: FakeServer) -> None:
    report = {"ok": True, "submittable": True, "cited": ["a"], "bib_keys": ["a"], "findings": [], "errors": 0,
              "warnings": 0, "todos": 0, "bib": "papers/W0001/library.bib",
              "retractions": {**REPORT, "newly_retracted": ["a"], "retracted": ["a"]}}  # fmt: skip
    route = server.json("POST", server.wpath("/papers/W0001/cite-check"), report)
    result = run_cli(["paper", "cite-check", "W0001"])
    assert body(route) == {}
    assert t("cli.ref.retractions.newly", "en", keys="a") in result.output.replace("\n", " ")
    result = run_cli(["paper", "cite-check", "W0001", "--no-retraction-check"])
    assert body(route) == {"recheck_retractions": False}
    failed = {**report, "retractions": None, "retractions_error": {"code": "literature.source_unavailable", "message": "down"}}
    server.json("POST", server.wpath("/papers/W0001/cite-check"), failed)
    result = run_cli(["paper", "cite-check", "W0001"])
    assert result.exit_code == 0
    assert "literature" in result.output.lower() or "文献" in result.output
