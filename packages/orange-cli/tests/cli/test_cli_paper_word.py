"""``orange paper export-word`` against a respx-mocked server."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t

RESULT = {
    "ok": True,
    "stage": "done",
    "paper": "W0001",
    "file": "papers/W0001/export/W0001.docx",
    "sha256": "a" * 64,
    "bytes": 12345,
    "pandoc_version": "3.9.0.2",
    "csl": "custom",
    "reference_doc": "custom",
    "figure_converter": "pdftocairo",
    "sources_sha256": "b" * 64,
    "equations": 2,
    "figures": 1,
    "tables": 3,
    "cited": ["work"],
    "layout_ignored": 4,
    "timed_out": False,
    "duration_ms": 1200,
    "errors": [],
    "warnings": [
        {"severity": "warning", "stage": "word", "code": "figure_option_ignored", "token": "figures/a.pdf", "detail": "trim=1 2 3 4", "file": "papers/W0001/sections/main.tex", "line": 7}
    ],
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
        fake.json("GET", fake.wpath("/papers/W0001"), {"id": "W0001", "author_names": {"case": "printed"}})
        yield fake


def request_body(route: Any) -> Any:
    return json.loads(route.calls[-1].request.content)


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_export_word(server: FakeServer, ws: Path, lang: str) -> None:
    route = server.json("POST", server.wpath("/papers/W0001/word"), RESULT)
    result = run_cli([
        "paper", "export-word", "1", "--csl", "style.csl", "--reference-doc", "template.docx",
        "--timeout", "60", "--lang", lang,
    ])
    assert result.exit_code == 0, result.output
    body = request_body(route)
    assert body["csl"] == str((ws / "style.csl").absolute())
    assert body["reference_doc"] == str((ws / "template.docx").absolute())
    assert body["timeout_s"] == 60
    assert t("cli.paper.word.ok", lang, path="papers/W0001/export/W0001.docx", bytes=12345) in result.output
    assert t("cli.paper.word.style", lang, csl="custom", figures=1, tables=3, equations=2) in result.output
    assert t("cli.paper.word.one_way", lang) in result.output
    assert t("papers.word.figure_option_ignored", lang, token="figures/a.pdf", detail="trim=1 2 3 4") in result.output
    assert "papers/W0001/sections/main.tex:7" in result.output
    # the PDF leaves the author names out, the Word file never does
    assert t("papers.word.names", lang) not in result.output
    for case in ("omitted_venue", "omitted_own"):
        server.json("GET", server.wpath("/papers/W0001"), {"id": "W0001", "author_names": {"case": case}})
        assert t("papers.word.names", lang) in run_cli(["paper", "export-word", "W0001", "--lang", lang], env={"COLUMNS": "400"}).output


def test_export_word_names_the_file_with_the_full_list(server: FakeServer) -> None:
    server.json("POST", server.wpath("/papers/W0001/word"), {**RESULT, "warnings": RESULT["warnings"][:1] * 16})
    assert "papers/W0001/export/word-report.json" in run_cli(["paper", "export-word", "W0001"]).output
    server.json("POST", server.wpath("/papers/W0001/word"), RESULT)
    assert "word-report.json" not in run_cli(["paper", "export-word", "W0001"]).output


def test_export_word_json_and_failure(server: FakeServer) -> None:
    server.json("POST", server.wpath("/papers/W0001/word"), RESULT)
    result = run_cli(["paper", "export-word", "W0001", "--csl", "chicago-author-date", "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["file"] == RESULT["file"]
    failed = {**RESULT, "ok": False, "stage": "word", "file": None, "errors": [{"severity": "error", "stage": "word", "code": "timeout", "detail": "120"}]}
    server.json("POST", server.wpath("/papers/W0001/word"), failed)
    result = run_cli(["paper", "export-word", "W0001"])
    assert result.exit_code == 1
    assert t("papers.word.timeout", "en", detail="120") in result.output
    assert t("cli.paper.word.one_way", "en") in result.output
