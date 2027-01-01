"""Regressions from the acceptance run, CLI side (integrator pass), against a respx-mocked server."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli, sse_frames
from orange_core.i18n import t
from orange_core.workspace import init_workspace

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


PAUSED = {
    "id": "J0005",
    "kind": "explore",
    "state": "paused",
    "reason": "budget",
    "params": {},
    "created_at": "2026-11-27T10:00:00Z",
    "progress": {"round": 2, "max_rounds": 3, "phase": "paused", "spent": 0.25, "budget": 0.2, "open_questions": 0},
}


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_pause_says_why_and_what_to_do(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [PAUSED]})
    result = run_cli(["explore", "status", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    reason = t("explore.stop_reason.budget", lang)
    assert " ".join(t("cli.explore.paused_because", lang, reason=reason).split()) in out
    assert " ".join(t("cli.explore.budget_paused_hint", lang, id="J0005").split()) in out


def test_follow_stops_when_the_job_pauses_for_budget(server: FakeServer) -> None:
    """``explore start --follow`` waited forever once the budget ran out."""
    running = {**PAUSED, "state": "running", "reason": None, "progress": {"round": 1, "max_rounds": 3}}
    server.json("GET", server.wpath("/jobs"), {"items": [running]})
    server.json("GET", server.wpath(""), {"id": server.ws, "last_seq": 10})
    frames = sse_frames(
        [
            {
                "seq": 11,
                "type": "job.state_changed",
                "subject": "J0005",
                "data": {"from": "running", "to": "paused", "reason": "budget"},
            },
            # never reached: following must stop at the pause
            {"seq": 12, "type": "job.progress", "subject": "J0005", "data": {"progress": {"round": 3}}},
        ]
    )
    server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames)
    )
    result = run_cli(["explore", "status", "--follow"])
    assert result.exit_code == 0, result.output
    assert t("cli.explore.budget_paused_hint", "en", id="J0005") in " ".join(result.output.split())


def test_finished_job_panel_has_no_stale_question_count_or_phase(server: FakeServer) -> None:
    done = {
        **PAUSED,
        "id": "J0004",
        "kind": "verify",
        "state": "cancelled",
        "reason": "user",
        "progress": {"phase": "verifying", "open_questions": 1},
    }
    server.json("GET", server.wpath("/jobs/J0004"), done)
    result = run_cli(["explore", "status", "--job", "J0004"])
    assert result.exit_code == 0, result.output
    assert t("cli.explore.open_questions", "en") not in result.output
    assert t("explore.phase.verifying", "en") not in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_declined_cancel_says_nothing_was_cancelled(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [{**PAUSED, "state": "running"}]})
    cancel = server.route("POST", server.wpath("/jobs/J0005/cancel"))
    result = run_cli(["explore", "cancel", "--lang", lang], input="n\n")
    assert result.exit_code == 1 and not cancel.called
    assert t("cli.explore.cancel_aborted", lang) in result.output
    assert t("cli.aborted", lang) not in result.output.replace(t("cli.explore.cancel_aborted", lang), "")


def test_point_verify_passes_the_depth(server: FakeServer) -> None:
    point = {"id": "P0014", "status": "unverified", "revision": 1, "title": "x"}
    server.json("GET", server.wpath("/points/P0014"), point)
    server.json("POST", server.wpath("/points/P0014/verify"), {**point, "status": "queued", "revision": 2})
    server.json("GET", server.wpath("/jobs"), {"items": []})
    batch = server.json("POST", server.wpath("/points:verify"), {"id": "J0007", "kind": "verify", "state": "pending"})
    result = run_cli(["point", "verify", "P0014", "--depth", "deep"])
    assert result.exit_code == 0, result.output
    assert body(batch) == {"ids": ["P0014"], "depth": "deep"}


def test_orphaned_jobs_are_listed_and_abandoned_without_a_workspace(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)  # not inside a workspace: its folder is missing
    entry = {
        "workspace_id": "w1",
        "job_id": "J0004",
        "workspace_path": "/Volumes/ext/ws",
        "workflow_id": "w1:J0004:1",
        "kind": "explore",
        "since": "2026-11-27T10:00:00Z",
        "decision": None,
    }
    with FakeServer(orange_home) as server:
        server.json("GET", "/jobs/orphaned", {"items": [entry]})
        listed = run_cli(["explore", "orphaned"])
        assert listed.exit_code == 0, listed.output
        assert "J0004" in listed.output and "/Volumes/ext/ws" in listed.output
        decide = server.json("POST", "/jobs/orphaned/w1/J0004/abandon", {**entry, "decision": "abandon"})
        done = run_cli(["explore", "orphaned", "--abandon", "4"])
        assert done.exit_code == 0, done.output
        assert decide.called
        assert t("cli.explore.orphan_abandon_done", "en", id="J0004") in done.output


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_an_orphaned_job_number_shared_by_projects_is_never_guessed(
    orange_home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lang: str
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORANGE_LOCALE", lang)
    a = init_workspace(tmp_path / "a", name="Alpha", git=False)
    b = init_workspace(tmp_path / "b", name="Beta", git=False)
    c = init_workspace(tmp_path / "c", name="Gamma", git=False)
    for ws in (a, b, c):
        ws.close()
    shutil.rmtree(b.root)  # where an orphaned job usually is: its folder cannot be reached
    entries = [
        {"workspace_id": w.id, "job_id": "J0004", "workspace_path": str(w.root), "kind": "explore", "decision": None}
        for w in (a, b)
    ]
    with FakeServer(orange_home, ws=a.id) as server:
        server.json("GET", "/jobs/orphaned", {"items": entries})
        abandon = {
            w.id: server.json("POST", f"/jobs/orphaned/{w.id}/J0004/abandon", {"decision": "abandon"}) for w in (a, b)
        }
        guess = run_cli(["explore", "orphaned", "--abandon", "J0004"])
        assert guess.exit_code == 1
        projects = f"{a.root}; {b.root}"
        assert t("errors.cli.explore.orphan_ambiguous", lang, id="J0004", projects=projects) in guess.output
        other = run_cli(["-w", str(c.root), "explore", "orphaned", "--abandon", "J0004"])
        assert other.exit_code == 1
        assert t("errors.cli.explore.no_orphan", lang, id="J0004") in other.output  # not Alpha's, not Beta's
        assert not abandon[a.id].called and not abandon[b.id].called
        named = run_cli(["-w", "Beta", "explore", "orphaned", "--abandon", "J0004"])
        assert named.exit_code == 0, named.output
        assert abandon[b.id].call_count == 1
        monkeypatch.chdir(a.root)
        assert run_cli(["explore", "orphaned", "--abandon", "J0004"]).exit_code == 0
        assert abandon[a.id].call_count == 1 and abandon[b.id].call_count == 1


def test_zh_errors_do_not_show_the_english_server_detail(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs/J0002"), {**PAUSED, "id": "J0002", "state": "completed"})
    server.error(
        "POST",
        server.wpath("/jobs/J0002/resume"),
        "job.invalid_transition",
        409,
        "only a paused job can be resumed",
        job_id="J0002",
        state="completed",
        control="run",
    )
    result = run_cli(["explore", "resume", "--job", "J0002", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.job.invalid_transition", "zh-CN") in result.output
    assert "only a paused job" not in result.output
    en = run_cli(["explore", "resume", "--job", "J0002", "--lang", "en"])
    assert "only a paused job can be resumed" in en.output  # English keeps the detail
