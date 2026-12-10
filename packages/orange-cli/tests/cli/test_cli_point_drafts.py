"""Card drafts (plan §5.2.1): ``orange point add`` (draft by default, PDFs, waiting, confirming),
``point confirm``, ``point edit`` and ``point import`` against a respx-mocked server, in en and zh-CN."""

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
        fake.json("GET", fake.wpath("/config"), {"budget": {"currency": "CNY", "usd_to_cny": 7.0}})
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


DRAFT: dict[str, Any] = {
    "id": "P0011",
    "slug": "sparse-attention",
    "title": "Sparse attention for protein folding",
    "origin": "user",
    "status": "draft",
    "revision": 1,
    "hypothesis": "",
    "scores": {},
    "venue_fit": [],
    "closest_work": [],
    "flags": {"needs_input": False, "paused": False, "failed": False, "stale": False},
    "pinned": False,
    "draft": {"job_id": None, "completed": False, "error": None},
    "user_inputs": {"idea": "Sparse attention", "papers": ["arXiv:1706.03762"], "references": []},
}
DRAFTED: dict[str, Any] = {
    **DRAFT,
    "revision": 3,
    "hypothesis": "Sparse attention keeps accuracy at 30% of the cost.",
    "draft": {"job_id": "J0003", "completed": True, "error": None},
    "user_inputs": {
        **DRAFT["user_inputs"],
        "references": [
            {
                "input": "arXiv:1706.03762",
                "kind": "arxiv",
                "status": "resolved",
                "work": {"key": "arxiv:1706.03762", "title": "Attention Is All You Need", "verified": True},
            },
            {"input": "notes.pdf", "kind": "pdf", "status": "read", "hidden_text_removed": True},
        ],
    },
}
JOB_DONE = {"id": "J0003", "kind": "draft", "state": "completed", "progress": {"phase": "done"}}


def _draft_routes(server: FakeServer, questions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "add": server.json("POST", server.wpath("/points"), {**DRAFT, "draft_job": "J0003"}, status=201),
        "job": server.json("GET", server.wpath("/jobs/J0003"), JOB_DONE),
        "get": server.json("GET", server.wpath("/points/P0011"), DRAFTED),
        "questions": server.json("GET", server.wpath("/questions"), {"items": questions or []}),
        "confirm": server.json("POST", server.wpath("/points/P0011/confirm"), {**DRAFTED, "status": "queued"}),
    }


@pytest.mark.parametrize("lang", LOCALES)
def test_add_drafts_waits_and_confirms_with_yes(server: FakeServer, ws: Path, lang: str) -> None:
    routes = _draft_routes(server)
    pdf = ws / "notes.pdf"
    pdf.write_bytes(b"%PDF-1.4 test")
    result = run_cli(
        [
            "point", "add", "Sparse attention", "--paper", "arXiv:1706.03762", "--paper", str(pdf),
            "--dataset", "CASP15", "--dataset", "PDB", "--yes", "--lang", lang,
        ]
    )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert body(routes["add"]) == {
        "idea": "Sparse attention",
        "papers": ["arXiv:1706.03762"],
        "pdfs": [{"path": str(pdf.resolve())}],
        "datasets": ["CASP15", "PDB"],
        "draft": True,
    }
    assert body(routes["confirm"]) == {"revision": 3}
    out = result.output
    assert "Attention Is All You Need" in out and t("points.reference.status.read", lang) in out
    assert t("points.view.reference_hidden_text", lang) in out
    assert t("cli.point.confirmed", lang, id="P0011", status=t("points.status.queued", lang)) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_add_a_draft_that_needs_an_answer_is_not_confirmed(server: FakeServer, lang: str) -> None:
    routes = _draft_routes(server, [{"id": "Q0004", "point_id": "P0011", "text": "Which dataset?"}])
    result = run_cli(["point", "add", "Sparse attention", "--yes", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert not routes["confirm"].called
    assert t("cli.point.draft_question", lang, id="Q0004", text="Which dataset?") in result.output
    assert t("cli.point.draft_answer_hint", lang) in result.output


def test_add_without_waiting_and_without_draft(server: FakeServer) -> None:
    routes = _draft_routes(server)
    result = run_cli(["point", "add", "Sparse attention", "--no-wait", "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert not routes["job"].called and not routes["confirm"].called
    assert t("cli.point.draft_started", "en", id="J0003", pid="P0011") in result.output

    plain = server.json("POST", server.wpath("/points"), {**DRAFT, "status": "unverified"}, status=201)
    result = run_cli(["point", "add", "Sparse attention", "--no-draft", "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert "draft" not in body(plain)
    assert t("cli.point.added_hint", "en") in result.output


def test_add_refuses_a_missing_pdf(server: FakeServer) -> None:
    result = run_cli(["point", "add", "x", "--paper", "missing.pdf", "--lang", "en"])
    assert result.exit_code != 0
    assert t("errors.cli.point.pdf_not_found", "en", path="missing.pdf") in result.output


def test_add_json_emits_the_final_point(server: FakeServer) -> None:
    _draft_routes(server)
    result = run_cli(["--json", "point", "add", "Sparse attention", "--yes"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["status"] == "queued"


@pytest.mark.parametrize("lang", LOCALES)
def test_confirm_several(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/points/P0011"), DRAFTED)
    server.json("GET", server.wpath("/points/P0012"), {**DRAFTED, "id": "P0012", "status": "verified", "revision": 9})
    ok = server.json("POST", server.wpath("/points/P0011/confirm"), {**DRAFTED, "status": "unverified"})
    server.error(
        "POST", server.wpath("/points/P0012/confirm"), "point.invalid_transition", 409, reason="not_allowed"
    )
    result = run_cli(["point", "confirm", "P11,P12", "--lang", lang])
    assert result.exit_code == 1, result.output
    assert body(ok) == {"revision": 3}
    assert t("cli.point.confirmed", lang, id="P0011", status=t("points.status.unverified", lang)) in result.output
    assert "P0012" in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_edit_sends_the_fields_with_the_revision(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/points/P0011"), {**DRAFTED, "resources": {"datasets": ["A"], "compute": "1 GPU"}})
    patch = server.json("PATCH", server.wpath("/points/P0011"), DRAFTED)
    result = run_cli(
        ["point", "edit", "P11", "--title", "New", "--dataset", "B", "--risk", "R1", "--lang", lang]
    )
    assert result.exit_code == 0, result.output
    assert body(patch) == {
        "revision": 3,
        "title": "New",
        "resources": {"datasets": ["B"], "compute": "1 GPU"},
        "risks": ["R1"],
    }
    assert t("cli.point.edited", lang, id="P0011", fields="resources, risks, title") in result.output


def test_edit_conflict_and_nothing_to_edit(server: FakeServer) -> None:
    server.json("GET", server.wpath("/points/P0011"), DRAFTED)
    server.error("PATCH", server.wpath("/points/P0011"), "conflict", 409)
    result = run_cli(["point", "edit", "P11", "--title", "New", "--lang", "en"])
    assert result.exit_code != 0
    assert t("errors.cli.point.edit_conflict", "en", id="P0011") in result.output
    result = run_cli(["point", "edit", "P11", "--lang", "en"])
    assert result.exit_code == 2


@pytest.mark.parametrize("lang", LOCALES)
def test_import_a_file_and_stdin(server: FakeServer, ws: Path, lang: str) -> None:
    notes = ws / "ideas.md"
    notes.write_text("- Sparse attention\n- Graph transformers\n", encoding="utf-8")
    start = server.json("POST", server.wpath("/points:import"), {"id": "J0005", "kind": "draft", "state": "pending"}, status=202)
    progress = {
        "phase": "done",
        "created": ["P0011"],
        "duplicates": [{"title": "Graph transformers", "duplicate_of": "P0002", "similarity": 96.0}],
        "outcomes": {"P0011": "needs_input"},
    }
    server.json("GET", server.wpath("/jobs/J0005"), {"id": "J0005", "kind": "draft", "state": "completed", "progress": progress})
    server.json("GET", server.wpath("/points/P0011"), DRAFT)
    result = run_cli(["point", "import", str(notes), "--venue", "tier/ccf-a-ai-ml-conf", "--max", "5", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(start) == {"path": str(notes.resolve()), "venue": "tier/ccf-a-ai-ml-conf", "max_points": 5}
    out = result.output
    assert t("cli.point.import_done", lang, id="J0005", state=t("cli.job.state.completed", lang), count=1) in out
    assert "Sparse attention for protein folding" in out and t("cli.point.import_needs_input", lang) in out
    assert t("cli.point.import_duplicate", lang, title="Graph transformers", of="P0002") in out

    result = run_cli(["point", "import", "-", "--no-wait", "--lang", lang], input="- An idea\n")
    assert result.exit_code == 0, result.output
    assert body(start) == {"text": "- An idea\n", "name": "stdin.md"}
    assert t("cli.point.import_started", lang, id="J0005") in result.output
