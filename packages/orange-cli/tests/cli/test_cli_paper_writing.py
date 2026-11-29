"""``orange paper write|progress|outline|refs|accept-ref|dismiss-ref|report`` against a respx-mocked
server, in both interface languages (``docs/dev/WRITING.md`` part 2)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli, sse_frames
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]

JOB = {
    "id": "J0003",
    "kind": "write",
    "state": "pending",
    "params": {"paper_id": "W0001", "engine": "auto", "timeout_s": 180},
    "progress": None,
    "has_report": False,
}
OUTLINE = {
    "paper": "W0001",
    "status": "outline_pending",
    "file": "papers/W0001/outline.md",
    "markdown": "# Outline: Graph transfer\n\n## Introduction {#introduction}\n\n**Goal.** Motivate it.\n",
    "confirmed": False,
    "question_id": "Q0004",
    "outline": None,
}
PROPOSAL = {
    "id": "RP1",
    "description": "graph neural network pre-training",
    "section": "related-work",
    "status": "pending",
    "candidates": [
        {
            "key": "arxiv:1905.12265",
            "title": "Strategies for Pre-training Graph Neural Networks",
            "year": 2020,
            "authors": ["Hu", "Liu"],
            "venue": "ICLR",
        },
    ],
}


def squash(text: str) -> str:
    return " ".join(text.split())


@pytest.fixture(autouse=True)
def _no_spawn(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sdk, "spawn_server", lambda home: pytest.fail("the CLI must not spawn a server here"))
    monkeypatch.delenv("ORANGE_LOCALE", raising=False)


@pytest.fixture
def server(orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    root = make_workspace(tmp_path / "ws")
    monkeypatch.chdir(root)
    with FakeServer(orange_home) as fake:
        fake.json("POST", "/workspaces", {"id": fake.ws, "name": "Demo project", "path": str(root)})
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_write_starts_the_job(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/papers/W0001/write"), JOB, status=202)
    result = run_cli(
        ["paper", "write", "1", "-s", "method", "-s", "experiments", "--budget", "2", "--lang", lang]
    )
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "sections": ["method", "experiments"],
        "engine": "auto",
        "timeout_s": 180,
        "budget": 2.0,
    }
    assert squash(t("cli.paper.write.started", lang, id="J0003", paper="W0001")) in squash(result.output)


def test_write_error_is_localized(server: FakeServer) -> None:
    server.error(
        "POST", server.wpath("/papers/W0001/write"), "papers.writing_running", 409, "busy",
        paper="W0001", job_id="J0002",
    )  # fmt: skip
    result = run_cli(["paper", "write", "W1", "--lang", "zh-CN"])
    assert result.exit_code != 0
    assert squash(t("errors.papers.writing_running", "zh-CN", paper="W0001", job_id="J0002")) in squash(
        result.output
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_write_follow_stops_when_the_job_waits_and_shows_sections(server: FakeServer, lang: str) -> None:
    server.json("POST", server.wpath("/papers/W0001/write"), JOB, status=202)
    server.json("GET", server.wpath(""), {"id": server.ws, "last_seq": 10})
    frames = sse_frames(
        [
            {"seq": 11, "type": "job.progress", "subject": "J0003",
             "data": {"progress": {"phase": "drafting", "paper_id": "W0001", "sections_total": 6, "sections_done": 2,
                                   "agents": [{"role": "section_writer", "activity_key": "writing_section",
                                               "args": {"section": "Method"}}]}}},
            {"seq": 12, "type": "job.state_changed", "subject": "J0003", "data": {"from": "running", "to": "completed"}},
        ]
    )  # fmt: skip
    server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames)
    )
    result = run_cli(["paper", "write", "W0001", "--follow", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = squash(result.output)
    assert squash(t("cli.paper.write.sections_value", lang, done=2, total=6)) in out
    assert squash(t("cli.paper.write.done_hint", lang, id="J0003", paper="W0001")) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_progress_of_a_job_blocked_on_the_outline(server: FakeServer, lang: str) -> None:
    blocked = {
        **JOB,
        "state": "paused",
        "reason": "blocked:outline_unanswered",
        "progress": {"phase": "blocked"},
    }
    server.json(
        "GET",
        server.wpath("/jobs"),
        {"items": [blocked, {**JOB, "id": "J0001", "params": {"paper_id": "W0002"}}]},
    )
    result = run_cli(["paper", "progress", "W1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert squash(t("cli.paper.write.outline_blocked_hint", lang, id="J0003", paper="W0001")) in squash(
        result.output
    )


def test_progress_without_a_job(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": []})
    result = run_cli(["paper", "progress", "W1"])
    assert result.exit_code == 1
    assert squash(t("errors.cli.paper.write.no_job", "en", id="W0001")) in squash(result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_outline_show_confirm_and_revise(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/papers/W0001/outline"), OUTLINE)
    result = run_cli(["paper", "outline", "W1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "Motivate it." in result.output
    assert squash(t("cli.paper.outline.waiting", lang, paper="W0001", question="Q0004")) in squash(
        result.output
    )
    route = server.json("POST", server.wpath("/papers/W0001/outline"), {**OUTLINE, "confirmed": True})
    result = run_cli(["paper", "outline", "W1", "--confirm", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"action": "confirm", "note": ""}
    assert squash(t("cli.paper.outline.confirmed", lang, paper="W0001")) in squash(result.output)
    result = run_cli(["paper", "outline", "W1", "--revise", "Shorter intro", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"action": "revise", "note": "Shorter intro"}
    result = run_cli(["paper", "outline", "W1", "--revise", " ", "--lang", lang])
    assert result.exit_code == 1
    assert squash(t("errors.cli.paper.outline.note_required", lang)) in squash(result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_refs_accept_and_dismiss(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/papers/W0001/references"), {"items": [PROPOSAL]})
    result = run_cli(["paper", "refs", "W1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "Strategies for Pre-training Graph Neural Networks" in result.output
    assert t("cli.paper.refs.status.pending", lang) in result.output
    route = server.json(
        "POST", server.wpath("/papers/W0001/references/RP1/accept"),
        {"proposal": "RP1", "citekey": "hu2020strategies", "key": "arxiv:1905.12265", "citable": True},
    )  # fmt: skip
    result = run_cli(["paper", "accept-ref", "W1", "rp1", "--candidate", "1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"candidate": 1}
    assert squash(t("cli.paper.refs.accepted", lang, citekey="hu2020strategies", paper="W0001")) in squash(
        result.output
    )
    server.json(
        "POST",
        server.wpath("/papers/W0001/references/RP2/dismiss"),
        {"proposal": "RP2", "status": "dismissed"},
    )
    result = run_cli(["paper", "dismiss-ref", "W1", "RP2", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert squash(t("cli.paper.refs.dismissed", lang, proposal="RP2")) in squash(result.output)


def test_report_prints_the_markdown(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [{**JOB, "state": "completed", "has_report": True}]})
    server.route("GET", server.wpath("/jobs/J0003/report")).mock(
        return_value=httpx.Response(
            200, text="# Writing report J0003: paper W0001\n", headers={"content-type": "text/markdown"}
        )
    )
    result = run_cli(["paper", "report", "W1"])
    assert result.exit_code == 0, result.output
    assert "Writing report J0003" in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_help_is_localized(server: FakeServer, lang: str) -> None:
    result = run_cli(["paper", "write", "--help", "--lang", lang])
    assert result.exit_code == 0
    assert squash(t("cli.help.paper.write", lang))[:12] in squash(result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_show_points_at_the_outline_and_the_proposals(server: FakeServer, lang: str) -> None:
    paper = {
        "id": "W0001", "dir": "papers/W0001", "title": "Graph transfer", "type": "empirical", "paper_language": "en",
        "status": "outline_pending", "toml": {"authors": []}, "actions": [], "reference_proposals": [PROPOSAL],
    }  # fmt: skip
    server.json("GET", server.wpath("/papers/W0001"), paper)
    result = run_cli(["paper", "show", "W1", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = squash(result.output)
    assert squash(t("cli.paper.show.proposals", lang, count=1, paper="W0001")) in out
    assert squash(t("cli.paper.outline.confirm_now", lang, paper="W0001")) in out
