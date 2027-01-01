"""direction / explore / point / inbox / answer against a respx-mocked server, in en and zh-CN."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, judgement, make_workspace, next_rating, run_cli, sse_frames
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"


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


POINT: dict[str, Any] = {
    "id": "P0007",
    "slug": "sparse-attention",
    "title": "Sparse attention for protein folding",
    "origin": "user",
    "status": "verified",
    "stage": None,
    "evidence_type": "reasoning",
    "revision": 4,
    "cost_usd": 1.0,
    "composite": 71.6,
    "primary_target": "ccf-a",
    "hypothesis": "Sparse attention keeps accuracy at 30% of the cost.",
    "conclusion": {
        "value": "recommend",
        "reason_key": "points.reason.meets_target",
        "next_step_key": "points.next_step.select",
        "args": {"target": "ccf-a"},
    },
    "scores": {
        "N": {"value": 3.7, "disagreement": 0.4},
        "S": {"value": 4.0, "disagreement": 1.5, "needs_human_review": True},
        "F": {"value": 3.0, "disagreement": 0.0},
        "V": {"value": 4.0},
        "C": {"value": 3.3},
    },
    "rigor": {"no_leakage": True, "fair_baseline": True, "preregistered_metric": False},
    "venue_fit": [
        {"target_id": "ccf-a", "level": "meets", "gaps": [], "confidence": "medium", "disagreement": 0.3},
        {"target_id": "neurips", "level": "borderline", "gaps": ["3 seeds", "ablation"], "confidence": "low"},
    ],
    "closest_work": [
        {"key": "doi:10.1000/xyz", "title": "Efficient folding", "year": 2025, "verified": True}
    ],
    "flags": {"needs_input": False, "paused": False, "failed": False, "stale": False},
    "pinned": False,
}


# ============================================================================================
# direction
# ============================================================================================

DIRECTION = {
    "text": "Efficient protein structure prediction on one GPU",
    "revision": 2,
    "kind": "rough",
    "checklist": [
        {"item": "domain", "present": True, "value": "computational biology"},
        {"item": "metric", "present": False, "value": None},
    ],
    "subdirections": [
        {"id": "sd1", "title": "Sparse attention", "heat": "high", "competition": "high", "selected": False},
        {"id": "sd2", "title": "Distillation", "heat": "medium", "selected": False},
        {"id": "sd3", "title": "Retrieval-augmented folding", "selected": False},
    ],
}


@pytest.mark.parametrize("lang", LOCALES)
def test_direction_show(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/direction"), DIRECTION)
    result = run_cli(["direction", "show", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert DIRECTION["text"] in out
    assert t("cli.direction.title", lang, revision=2) in out
    assert t("cli.direction.kind.rough", lang) in out
    assert t("cli.direction.item.domain", lang) in out
    assert "Retrieval-augmented folding" in out
    assert t("cli.direction.select_hint", lang) in out
    # heat / competition levels are localized (they were shown as raw "high" / "medium")
    assert t("explore.level.high", lang) in out and t("explore.level.medium", lang) in out
    if lang == "zh-CN":
        assert "high" not in out and "medium" not in out


@pytest.mark.parametrize("lang", LOCALES)
def test_direction_show_analysis_and_stale_subdirections(server: FakeServer, lang: str) -> None:
    """After the text changed, the sub-directions of the old text are marked as such (``scanned:
    false``) instead of asking to choose among them; a rough direction without sub-directions
    suggests a scan; a pending analysis is announced."""
    server.json("GET", server.wpath("/direction"), {**DIRECTION, "scanned": False})
    out = " ".join(run_cli(["direction", "show", "--lang", lang]).output.split())
    assert " ".join(t("cli.direction.subdirections_stale", lang).split()) in out
    assert t("cli.direction.select_hint", lang) not in out
    server.json("GET", server.wpath("/direction"), {**DIRECTION, "subdirections": []})
    out = " ".join(run_cli(["direction", "show", "--lang", lang]).output.split())
    missing = t("cli.direction.item.metric", lang)
    assert " ".join(t("cli.direction.rough_hint", lang, missing=missing).split()) in out
    pending = {"text": "x", "revision": 1, "checklist": [], "analysis_pending": True}
    server.json("GET", server.wpath("/direction"), pending)
    assert t("cli.direction.analysis_pending", lang) in run_cli(["direction", "show", "--lang", lang]).output


@pytest.mark.parametrize("lang", LOCALES)
def test_direction_set_announces_the_analysis(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/direction"), DIRECTION)
    server.json(
        "PUT",
        server.wpath("/direction"),
        {**DIRECTION, "revision": 3, "analysis_pending": True, "analyze_job_id": "J0012"},
    )
    out = " ".join(run_cli(["direction", "set", "new text", "--lang", lang]).output.split())
    assert " ".join(t("cli.direction.analyzing", lang, id="J0012").split()) in out
    assert t("cli.direction.next_hint", lang) not in out


def test_direction_show_empty(server: FakeServer) -> None:
    server.json("GET", server.wpath("/direction"), {"text": "", "revision": 0, "checklist": []})
    result = run_cli(["direction", "show"])
    assert t("cli.direction.empty", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_direction_set_text_uses_revision(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/direction"), DIRECTION)
    put = server.json("PUT", server.wpath("/direction"), {**DIRECTION, "text": "New text", "revision": 3})
    result = run_cli(["direction", "set", "New text", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(put) == {"text": "New text", "revision": 2}
    assert t("cli.direction.saved", lang, revision=3) in result.output


def test_direction_set_from_file_and_stdin(server: FakeServer, tmp_path: Path) -> None:
    server.json("GET", server.wpath("/direction"), DIRECTION)
    put = server.json("PUT", server.wpath("/direction"), DIRECTION)
    src = tmp_path / "direction.md"
    src.write_text("From a file\n", encoding="utf-8")
    assert run_cli(["direction", "set", "--file", str(src)]).exit_code == 0
    assert body(put)["text"] == "From a file\n"
    assert run_cli(["direction", "set", "--file", "-"], input="From stdin").exit_code == 0
    assert body(put)["text"] == "From stdin"


def test_direction_set_edit(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    from orange_cli.commands import research

    server.json("GET", server.wpath("/direction"), DIRECTION)
    put = server.json("PUT", server.wpath("/direction"), DIRECTION)
    monkeypatch.setattr(research, "edit_text", lambda initial: initial + " (edited)")
    assert run_cli(["direction", "set", "--edit"]).exit_code == 0
    assert body(put)["text"] == DIRECTION["text"] + " (edited)"
    monkeypatch.setattr(research, "edit_text", lambda initial: None)
    result = run_cli(["direction", "set", "--edit"])
    assert t("cli.direction.unchanged", "en") in result.output
    assert put.call_count == 1


def test_direction_set_needs_exactly_one_source(server: FakeServer) -> None:
    result = run_cli(["direction", "set"])
    assert result.exit_code == 1
    assert t("errors.cli.direction.one_source", "en") in result.output


def test_direction_set_conflict(server: FakeServer) -> None:
    server.json("GET", server.wpath("/direction"), DIRECTION)
    server.error("PUT", server.wpath("/direction"), "conflict", 409, "stale revision")
    result = run_cli(["direction", "set", "x", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.conflict", "zh-CN") in result.output
    assert t("cli.hint.conflict", "zh-CN") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_direction_scan(server: FakeServer, lang: str) -> None:
    route = server.json(
        "POST", server.wpath("/direction/scan"), {"id": "J0002", "kind": "scan", "state": "pending"}
    )
    result = run_cli(["direction", "scan", "--lang", lang])
    assert result.exit_code == 0
    assert body(route) == {}
    assert t("cli.direction.scan_started", lang, id="J0002") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_direction_select_by_number(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/direction"), DIRECTION)
    route = server.json("POST", server.wpath("/direction/subdirections"), DIRECTION)
    result = run_cli(["direction", "select", "1,3", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"selected": ["sd1", "sd3"], "revision": 2}
    assert t("cli.direction.selected", lang, count=2) in result.output
    assert "Retrieval-augmented folding" in result.output


def test_direction_select_rejects_bad_index(server: FakeServer) -> None:
    server.json("GET", server.wpath("/direction"), DIRECTION)
    result = run_cli(["direction", "select", "4"])
    assert result.exit_code == 1
    assert t("errors.cli.direction.bad_index", "en", index=4, count=3) in result.output


# ============================================================================================
# explore
# ============================================================================================

JOB = {
    "id": "J0001",
    "kind": "explore",
    "state": "running",
    "params": {},
    "created_at": "2026-11-27T10:00:00Z",
    "progress": {
        "round": 2,
        "max_rounds": 10,
        "phase": "screening",
        "agents": [{"role": "explorer.gap", "activity": "searching"}],
        "points_added": 3,
        "points_dropped": 1,
        "spent": 12.5,
        "budget": 50,
        "open_questions": 1,
    },
}


@pytest.mark.parametrize("lang", LOCALES)
def test_explore_start_sends_only_given_params(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/jobs"), {**JOB, "state": "pending", "progress": None})
    result = run_cli(
        [
            "explore",
            "start",
            "--hours",
            "4",
            "--budget",
            "30",
            "--max-rounds",
            "8",
            "--depth",
            "quick",
            "--prevent-sleep",
            "--lang",
            lang,
        ]
    )
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "kind": "explore",
        "params": {"hours": 4.0, "budget": 30.0, "max_rounds": 8, "depth": "quick", "prevent_sleep": True},
    }
    assert t("cli.explore.started", lang, id="J0001") in result.output
    assert t("cli.explore.prevent_sleep_note", lang) in result.output


def test_explore_start_rejects_too_many_rounds(server: FakeServer) -> None:
    result = run_cli(["explore", "start", "--max-rounds", "51"])
    assert result.exit_code == 2


def test_explore_start_already_running(server: FakeServer) -> None:
    server.error(
        "POST", server.wpath("/jobs"), "job.already_running", 409, "An exploration is already running."
    )
    result = run_cli(["explore", "start"])
    assert result.exit_code == 1
    assert "An exploration is already running." in result.output
    # the running one may be orphaned (contract: it still blocks a second one): say how to go on
    assert "orange explore resume" in result.output and "orange explore cancel" in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_explore_status_panel(server: FakeServer, lang: str) -> None:
    older = {**JOB, "id": "J0000", "state": "completed", "created_at": "2026-11-20T10:00:00Z"}
    server.json("GET", server.wpath("/jobs"), {"items": [older, JOB]})
    result = run_cli(["explore", "status", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "J0001" in out and "J0000" not in out
    assert t("cli.job.state.running", lang) in out
    assert "2/10" in out
    assert t("explore.phase.screening", lang) in out
    assert t("cli.explore.points_value", lang, added=3, dropped=1) in out
    assert t("cli.explore.spent_of", lang, spent="¥12.5", budget="¥50") in out
    assert t("cli.perspective.gap", lang) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_explore_status_shows_delegation_queue_and_receipt(server: FakeServer, lang: str) -> None:
    """Job contracts (plan D1′): who started the job, a queued job, and the verification receipt."""
    queued = {
        **JOB,
        "state": "running",
        "queued": True,
        "delegation": {"via": "answer", "question_id": "Q0004"},
    }
    server.json("GET", server.wpath("/jobs/J0001"), queued)
    out = run_cli(["explore", "status", "--job", "1", "--lang", lang]).output
    assert t("jobs.via.answer", lang, question="Q0004") in out
    assert t("jobs.queued_short", lang) in out

    receipt = {
        "state": "completed",
        "passed": False,
        "status": "ok",
        "criteria": [
            {"id": "report_written", "status": "passed", "evidence": {}},
            {"id": "within_budget", "status": "failed", "evidence": {"spent": 60, "limit": 50}},
        ],
    }
    done = {**JOB, "state": "completed", "receipt": receipt, "delegation": {"via": "chat"}}
    server.json("GET", server.wpath("/jobs/J0001"), done)
    out = run_cli(["explore", "status", "--job", "1", "--lang", lang]).output
    assert t("jobs.via.chat", lang) in out
    assert t("jobs.receipt.failed", lang) in out
    assert t("jobs.criterion.within_budget", lang) in out
    assert t("jobs.criterion.report_written", lang) not in out
    server.json("GET", server.wpath("/jobs/J0001"), {**done, "receipt": {**receipt, "passed": True}})
    assert (
        t("jobs.receipt.passed", lang) in run_cli(["explore", "status", "--job", "1", "--lang", lang]).output
    )
    # a passed receipt with a not_applicable criterion that has a reason: a dim line
    passed_with_reason = {
        "state": "completed",
        "passed": True,
        "status": "ok",
        "criteria": [
            {"id": "outline_confirmed", "status": "passed", "evidence": {}},
            {"id": "sections_written", "status": "passed", "evidence": {}},
            {
                "id": "build_attempted",
                "status": "not_applicable",
                "evidence": {"build": None, "reason": "no_tex"},
            },
            {"id": "within_budget", "status": "passed", "evidence": {}},
        ],
    }
    server.json(
        "GET",
        server.wpath("/jobs/J0001"),
        {
            **JOB,
            "state": "completed",
            "kind": "write",
            "receipt": passed_with_reason,
            "delegation": {"via": "user"},
        },
    )
    out = run_cli(["explore", "status", "--job", "1", "--lang", lang]).output
    assert t("jobs.receipt.passed", lang) in out
    assert t("jobs.criterion.build_attempted", lang) in out
    # the locale label was found (not the fallback key): check for distinctive content
    assert "PDF" in out and "TeX" in out, f"reason text not visible in: {out}"
    assert "no_tex" not in out  # the fallback key is never shown

    server.json("GET", server.wpath("/jobs/J0001"), {**JOB, "state": "failed"})
    assert (
        t("jobs.receipt.missing", lang) in run_cli(["explore", "status", "--job", "1", "--lang", lang]).output
    )


def test_explore_status_by_job_id(server: FakeServer) -> None:
    route = server.json("GET", server.wpath("/jobs/J0003"), {**JOB, "id": "J0003"})
    assert run_cli(["explore", "status", "--job", "3"]).exit_code == 0
    assert route.called


def test_explore_status_no_job(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": []})
    result = run_cli(["explore", "status"])
    assert result.exit_code == 1
    assert t("errors.cli.explore.no_job", "en") in result.output
    assert t("cli.hint.cli.explore.no_job", "en") in result.output


@pytest.mark.parametrize(("control", "lang"), [("pause", "en"), ("resume", "zh-CN"), ("cancel", "en")])
def test_explore_controls(server: FakeServer, control: str, lang: str) -> None:
    paused = {**JOB, "state": "paused"}
    server.json("GET", server.wpath("/jobs"), {"items": [paused if control == "resume" else JOB]})
    new_state = {"pause": "paused", "resume": "running", "cancel": "cancelled"}[control]
    route = server.json("POST", server.wpath(f"/jobs/J0001/{control}"), {**JOB, "state": new_state})
    args = ["explore", control, "--lang", lang] + (["--yes"] if control == "cancel" else [])
    result = run_cli(args)
    assert result.exit_code == 0, result.output
    assert route.called
    assert (
        t(f"cli.explore.{control}_done", lang, id="J0001", state=t(f"cli.job.state.{new_state}", lang))
        in result.output
    )


@pytest.mark.parametrize("control", ["pause", "cancel"])
@pytest.mark.parametrize("lang", LOCALES)
def test_explore_pause_and_cancel_are_requests(server: FakeServer, control: str, lang: str) -> None:
    """Regression: `explore pause` answered "J0001: Running" — the server records the request
    (`control`) and the job stops at its next checkpoint."""
    server.json("GET", server.wpath("/jobs"), {"items": [JOB]})
    server.json(
        "POST", server.wpath(f"/jobs/J0001/{control}"), {**JOB, "state": "running", "control": control}
    )
    result = run_cli(
        ["explore", control, "--yes", "--lang", lang]
        if control == "cancel"
        else ["explore", control, "--lang", lang]
    )
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert " ".join(t(f"cli.explore.{control}_requested", lang, id="J0001").split()) in out
    assert t("cli.job.state.running", lang) not in out


def test_explore_cancel_asks_for_confirmation(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [JOB]})
    route = server.json("POST", server.wpath("/jobs/J0001/cancel"), {**JOB, "state": "cancelled"})
    result = run_cli(["explore", "cancel"], input="n\n")
    assert result.exit_code == 1 and not route.called
    result = run_cli(["explore", "cancel"], input="y\n")
    assert result.exit_code == 0 and route.called


def test_explore_pause_without_active_job(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [{**JOB, "state": "completed"}]})
    result = run_cli(["explore", "pause", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.cli.explore.no_active_job", "zh-CN") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_explore_follow_renders_canned_stream(server: FakeServer, lang: str) -> None:
    start = {**JOB, "progress": {}}
    server.json("GET", server.wpath("/jobs"), {"items": [start]})
    server.json("GET", server.wpath(""), {"id": server.ws, "last_seq": 40, "counts_by_status": {}})
    stream = (FIXTURES / "explore_follow.sse").read_bytes()
    events = server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)
    )
    result = run_cli(["explore", "status", "--follow", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert events.calls.last.request.headers["Last-Event-ID"] == "40"
    out = result.output
    lines = [line for line in out.splitlines() if line.startswith("J0001 ·")]
    # one line per change of J0001 (snapshot, 3 progress events, completion); J0002 and others ignored
    assert len(lines) == 5, out
    assert t("cli.explore.round_short", lang, round=1, max=3) in lines[1]
    assert t("cli.explore.round_short", lang, round=2, max=3) in lines[2]
    assert t("cli.explore.questions_short", lang, count=1) in lines[2]
    assert t("cli.job.state.completed", lang) in lines[4]
    assert "99" not in out  # the J0002 progress never shows up
    # final panel + report hint
    assert t("cli.explore.points_value", lang, added=4, dropped=2) in out
    assert t("cli.explore.report_hint", lang, id="J0001") in out


def test_explore_follow_json_lines(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [JOB]})
    server.json("GET", server.wpath(""), {"last_seq": 40})
    stream = (FIXTURES / "explore_follow.sse").read_bytes()
    server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)
    )
    result = run_cli(["--json", "explore", "status", "-f"])
    assert result.exit_code == 0
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    assert lines[0]["type"] == "job.snapshot"
    # every event of J0001 (including the question it raised), none of J0002
    assert [e["seq"] for e in lines[1:]] == [42, 44, 45, 46, 47]


def test_explore_start_follow(server: FakeServer) -> None:
    server.json("POST", server.wpath("/jobs"), {**JOB, "state": "pending", "progress": None})
    server.json("GET", server.wpath(""), {"last_seq": 40})
    stream = (FIXTURES / "explore_follow.sse").read_bytes()
    server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)
    )
    result = run_cli(["explore", "start", "--follow"])
    assert result.exit_code == 0, result.output
    assert t("cli.explore.started", "en", id="J0001") in result.output
    assert t("cli.job.state.completed", "en") in result.output


def _sse(*events: dict[str, Any]) -> httpx.Response:
    from orange_cli.testing import sse_frames

    return httpx.Response(
        200, headers={"content-type": "text/event-stream"}, content=sse_frames(list(events))
    )


def _progress_event(seq: int, phase: str, activity: str, jid: str = "J0001") -> dict[str, Any]:
    progress = {
        "round": 1,
        "max_rounds": 2,
        "phase": phase,
        "agents": [{"role": "judge", "activity_key": activity}],
        "points_added": 1,
        "points_dropped": 0,
    }
    return {"seq": seq, "type": "job.progress", "subject": jid, "data": {"progress": progress}}


@pytest.mark.parametrize("lang", LOCALES)
def test_follow_stops_with_a_hint_when_the_job_is_orphaned(server: FakeServer, lang: str) -> None:
    """Contract: orphaned is not terminal (resume or cancel it) — following stops there with a hint
    instead of waiting forever, and the command exits 1 (the job did not complete)."""
    server.json("GET", server.wpath(""), {"last_seq": 40})
    server.json("GET", server.wpath("/jobs/J0001"), JOB)
    orphaned = {
        "seq": 42,
        "type": "job.state_changed",
        "subject": "J0001",
        "data": {"job_id": "J0001", "from": "running", "to": "orphaned"},
    }
    late = _progress_event(43, "scoring", "scoring")
    server.route("GET", server.wpath("/events")).mock(
        return_value=_sse(_progress_event(41, "exploring", "exploring"), orphaned, late)
    )
    result = run_cli(["explore", "status", "--job", "J0001", "--follow", "--lang", lang])
    assert result.exit_code == 1, result.output
    out = " ".join(result.output.split())
    assert t("cli.job.state.orphaned", lang) in out
    assert " ".join(t("cli.explore.orphaned_hint", lang, id="J0001").split()) in out
    assert t("explore.phase.scoring", lang) not in out  # stopped following at the orphaned event


def test_follow_an_already_orphaned_job_shows_the_hint(server: FakeServer) -> None:
    server.json("GET", server.wpath(""), {"last_seq": 40})
    server.json("GET", server.wpath("/jobs/J0001"), {**JOB, "state": "orphaned"})
    events = server.route("GET", server.wpath("/events"))
    result = run_cli(["explore", "status", "--job", "J0001", "--follow"])
    assert result.exit_code == 1
    assert "orange explore resume --job J0001" in " ".join(result.output.split())
    assert not events.called


def test_explore_resume_defaults_to_the_orphaned_job(server: FakeServer) -> None:
    older = {**JOB, "id": "J0000", "state": "completed", "created_at": "2026-11-20T10:00:00Z"}
    server.json("GET", server.wpath("/jobs"), {"items": [older, {**JOB, "state": "orphaned"}]})
    route = server.json("POST", server.wpath("/jobs/J0001/resume"), {**JOB, "state": "running"})
    result = run_cli(["explore", "resume"])
    assert result.exit_code == 0, result.output
    assert route.called


def test_follow_lines_are_not_repeated(server: FakeServer) -> None:
    """Regression: without a terminal, an agent-only change printed the same progress line again."""
    server.json("GET", server.wpath(""), {"last_seq": 40})
    server.json("GET", server.wpath("/jobs/J0001"), {**JOB, "progress": None})
    done = {"seq": 45, "type": "job.state_changed", "subject": "J0001", "data": {"state": "completed"}}
    server.route("GET", server.wpath("/events")).mock(
        return_value=_sse(
            _progress_event(41, "verifying", "reasoning"),
            _progress_event(42, "verifying", "assessing"),  # only the agent's activity changed
            _progress_event(43, "verifying", "reasoning"),
            _progress_event(44, "reporting", "reporting"),
            done,
        )
    )
    result = run_cli(["explore", "status", "--job", "J0001", "--follow"])
    assert result.exit_code == 0, result.output
    lines = [line for line in result.output.splitlines() if line.startswith("J0001 ·")]
    assert len(lines) == len(set(lines)) == 4, result.output  # snapshot, verifying, reporting, done


def _ordered(order: list[str], name: str, response: httpx.Response) -> Any:
    def handler(_request: httpx.Request) -> httpx.Response:
        order.append(name)
        return response

    return handler


FAILED_EVENT = {
    "seq": 41,
    "type": "job.state_changed",
    "subject": "J0001",
    "data": {"job_id": "J0001", "state": "failed", "reason": "models.role_unset"},
}


@pytest.mark.parametrize("lang", LOCALES)
def test_explore_start_follow_reads_resume_point_before_the_job_exists(server: FakeServer, lang: str) -> None:
    """Regression: `last_seq` was read after `start_job`, so a job failing at once (its terminal
    event landing in between) was never streamed and --follow hung forever."""
    order: list[str] = []
    server.route("GET", server.wpath("")).mock(
        side_effect=_ordered(order, "summary", httpx.Response(200, json={"last_seq": 40}))
    )
    server.route("POST", server.wpath("/jobs")).mock(
        side_effect=_ordered(
            order, "start", httpx.Response(200, json={**JOB, "state": "pending", "progress": None})
        )
    )
    events = server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=sse_frames([FAILED_EVENT])
        )
    )
    result = run_cli(["explore", "start", "--follow", "--lang", lang])
    assert order == ["summary", "start"]
    assert events.calls.last.request.headers["Last-Event-ID"] == "40"
    # a failed exploration is visible to scripts
    assert result.exit_code == 1, result.output
    assert t("cli.job.state.failed", lang) in result.output


def test_explore_status_follow_reads_resume_point_before_the_snapshot(server: FakeServer) -> None:
    order: list[str] = []
    server.route("GET", server.wpath("")).mock(
        side_effect=_ordered(order, "summary", httpx.Response(200, json={"last_seq": 40}))
    )
    server.route("GET", server.wpath("/jobs")).mock(
        side_effect=_ordered(order, "jobs", httpx.Response(200, json={"items": [JOB]}))
    )
    server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(
            200, headers={"content-type": "text/event-stream"}, content=sse_frames([FAILED_EVENT])
        )
    )
    result = run_cli(["--json", "explore", "status", "--follow"])
    assert order == ["summary", "jobs"]
    assert result.exit_code == 1
    lines = [json.loads(line) for line in result.stdout.splitlines()]
    assert lines[0]["type"] == "job.snapshot" and lines[-1]["seq"] == 41


@pytest.mark.parametrize(
    ("final", "code"), [("failed", 1), ("cancelled", 1), ("orphaned", 1), ("completed", 0)]
)
def test_follow_exit_code_of_an_already_finished_job(server: FakeServer, final: str, code: int) -> None:
    server.json("GET", server.wpath(""), {"last_seq": 40})
    server.json("GET", server.wpath("/jobs/J0001"), {**JOB, "state": final})
    events = server.route("GET", server.wpath("/events"))
    assert run_cli(["explore", "status", "--job", "J0001", "--follow"]).exit_code == code
    result = run_cli(["--json", "explore", "status", "--job", "J0001", "--follow"])
    assert result.exit_code == code
    assert json.loads(result.stdout)["data"]["state"] == final
    assert not events.called
    # without --follow, status is a plain query
    assert run_cli(["explore", "status", "--job", "J0001"]).exit_code == 0


@pytest.mark.parametrize("lang", LOCALES)
def test_explore_report(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [{**JOB, "state": "completed", "has_report": True}]})
    server.route("GET", server.wpath("/jobs/J0001/report")).mock(
        return_value=httpx.Response(
            200, headers={"content-type": "text/markdown"}, text="# Report\n\n- P0007\n"
        )
    )
    result = run_cli(["explore", "report", "--lang", lang])
    assert result.exit_code == 0
    assert "# Report" in result.output and "- P0007" in result.output
    result = run_cli(["--json", "explore", "report", "j1"])  # ids are normalized: j1 → J0001
    assert json.loads(result.stdout)["markdown"] == "# Report\n\n- P0007\n"


def test_explore_report_json_body(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs/J0001/report"), {"markdown": "# R"})
    result = run_cli(["--json", "explore", "report", "J0001"])
    assert json.loads(result.stdout) == {"job_id": "J0001", "markdown": "# R"}


# ============================================================================================
# points
# ============================================================================================


@pytest.mark.parametrize("lang", LOCALES)
def test_point_add(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/points"), {**POINT, "status": "candidate", "id": "P0011"})
    result = run_cli(
        [
            "point",
            "add",
            "Use sparse attention",
            "--hypothesis",
            "H",
            "--paper",
            "10.1/a",
            "--paper",
            "arXiv:2401.1",
            "--venue",
            "ccf-a",
            "--lang",
            lang,
        ]
    )
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "idea": "Use sparse attention",
        "hypothesis": "H",
        "papers": ["10.1/a", "arXiv:2401.1"],
        "venue": "ccf-a",
        "draft": True,
    }
    assert t("cli.point.added", lang, id="P0011", status=t("points.status.candidate", lang)) in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_list(server: FakeServer, lang: str) -> None:
    rows = [
        {
            **POINT,
            "primary_score": 71.6,
            "best_target": "ccf-a",
            "best_level": "meets",
            "pinned": True,
            "conclusion": "recommend",
        },
        {
            "id": "P0002",
            "slug": "",
            "title": "Second",
            "origin": "agent",
            "status": "candidate",
            "cost_usd": 0,
            "needs_input": True,
            "revision": 1,
        },
    ]
    route = server.json("GET", server.wpath("/points"), {"items": rows})
    result = run_cli(
        [
            "point",
            "list",
            "--status",
            "verified,candidate",
            "--origin",
            "user",
            "--all",
            "--sort",
            "id",
            "--lang",
            lang,
        ]
    )
    assert result.exit_code == 0, result.output
    params = route.calls.last.request.url.params
    assert params.get_list("status") == ["verified", "candidate"]
    assert params["origin"] == "user" and params["archived"] == "true"
    out = result.output
    assert out.index("P0002") < out.index("P0007")  # --sort id
    assert t("points.status.verified", lang) in out
    assert t("points.conclusion.recommend", lang) in out
    assert t("points.verdict.meets", lang) in out
    assert "¥7" in out  # 1 USD at 7.0 CNY/USD
    assert "★" in out and "?" in out
    assert t("cli.point.count", lang, count=2) in out


def test_point_list_empty(server: FakeServer) -> None:
    server.json("GET", server.wpath("/points"), {"items": []})
    assert t("cli.point.none", "en") in run_cli(["point", "list"]).output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show(server: FakeServer, lang: str) -> None:
    route = server.json("GET", server.wpath("/points/P0007"), POINT)
    server.json("GET", server.wpath("/venues"), {"targets": []})
    result = run_cli(["point", "show", "7", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.called
    out = result.output
    assert t("points.conclusion.recommend", lang) in out
    assert t("points.reason.meets_target", lang, target="ccf-a") in out
    assert t("cli.point.next_step", lang, step=t("points.next_step.select", lang, target="ccf-a")) in out
    for dim in ("N", "S", "F", "V", "C", "E"):
        assert t(f"points.dimension.{dim}", lang) in out
    assert t("cli.point.rigor", lang) in out and "2/5" in out
    assert "±1.5" in out and t("cli.point.needs_review", lang) in out
    assert "█" in out
    assert t("venues.matrix.gaps", lang, count=2) in out
    assert t("points.verdict.borderline", lang) in out
    assert "Efficient folding" in out and "doi:10.1000/xyz" in out
    assert t("cli.point.composite", lang, score=72, target="ccf-a") in out


def test_point_show_without_target_has_no_dangling_dash(server: FakeServer) -> None:
    """Regression: without a primary target the card said "— Score 71" ("— 综合分 71")."""
    point = {**POINT, "primary_target": None, "venue_fit": []}
    server.json("GET", server.wpath("/points/P0007"), point)
    for lang in LOCALES:
        out = run_cli(["point", "show", "7", "--lang", lang]).output
        assert t("cli.point.composite_no_target", lang, score=72) in out
        assert f"— {t('cli.point.composite_no_target', lang, score=72)}" not in out


def test_point_show_not_found(server: FakeServer) -> None:
    server.error(
        "GET", server.wpath("/points/P0099"), "point.not_found", 404, "research point P0099 does not exist"
    )
    result = run_cli(["point", "show", "P0099"])
    assert result.exit_code == 1
    assert "P0099" in result.output


@pytest.mark.parametrize(
    ("action", "extra", "expected_body"),
    [
        ("archive", ["--reason", "duplicate"], {"revision": 4, "reason": "duplicate"}),
        ("restore", [], {"revision": 4}),
        ("pin", [], {"revision": 4}),
        ("unpin", [], {"revision": 4}),
    ],
)
@pytest.mark.parametrize("lang", LOCALES)
def test_point_actions(
    server: FakeServer, action: str, extra: list[str], expected_body: dict[str, Any], lang: str
) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    after = {**POINT, "status": "verified", "revision": 5}
    route = server.json("POST", server.wpath(f"/points/P0007/{action}"), after)
    result = run_cli(["point", action, "P0007", *extra, "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == expected_body
    assert (
        t(f"cli.point.{action}_done", lang, id="P0007", status=t(f"points.status.{after['status']}", lang))
        in result.output
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_point_archive_never_again(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    after = {**POINT, "status": "archived", "negative_memory": True, "revision": 5}
    route = server.json("POST", server.wpath("/points/P0007/archive"), after)
    blocked = t("cli.point.archive_blocked_done", lang, id="P0007")
    result = run_cli(["point", "archive", "P0007", "--reason", "only a table", "--never-again", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 4, "reason": "only a table", "negative_memory": True}
    assert blocked in " ".join(result.output.split())
    # the message follows the answer: a rejected point stays away without the option too
    result = run_cli(["point", "archive", "P0007", "--lang", lang])
    assert body(route) == {"revision": 4}
    assert blocked in " ".join(result.output.split())
    # ... and an ordinary archive promises nothing
    server.json("POST", server.wpath("/points/P0007/archive"), {**after, "negative_memory": False})
    result = run_cli(["point", "archive", "P0007", "--lang", lang])
    assert t("cli.point.archive_done", lang, id="P0007") in result.output
    assert blocked not in " ".join(result.output.split())


@pytest.mark.parametrize("lang", LOCALES)
def test_point_archive_twice_says_how_to_change_it(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/points/P0007"), {**POINT, "status": "archived"})
    details = {"status": "archived", "action": "archive", "reason": "already_archived"}
    error = {"code": "point.invalid_transition", "message": "not allowed", "details": details}
    server.json("POST", server.wpath("/points/P0007/archive"), {"error": error}, status=409)
    result = run_cli(["point", "archive", "P0007", "--lang", lang], env={"COLUMNS": "250"})
    assert result.exit_code == 1
    assert t("points.transition_error.already_archived", lang) in result.output
    assert "--reason" in result.output and "--never-again" in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_says_why_it_is_archived_and_whether_it_comes_back(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/venues"), {"targets": []})

    def show(**fields: Any) -> str:
        server.json("GET", server.wpath("/points/P0007"), {**POINT, "status": "archived", **fields})
        return run_cli(["point", "show", "7", "--lang", lang], env={"COLUMNS": "250"}).output

    def reason(text: str) -> str:
        return t("points.view.archive_reason", lang, reason=text)

    away = t("cli.point.kept_away", lang)
    same_words = t("cli.point.kept_away_same_words", lang, id="P0007")
    # the user's own words are printed as typed, also when they look like a code
    typed = show(
        archive_reason="aged_out", archive_reason_typed=True, archived_by_user=True, negative_memory=True
    )
    assert reason("aged_out") in typed and away in typed and same_words not in typed
    # archived by Orange: the codes in words, and no promise about reworded versions
    codes = show(archive_reason="novelty_low,feasibility_low", archived_by_user=False, negative_memory=True)
    words = [t(f"explore.gate.{c}", lang) for c in ("novelty_low", "feasibility_low")]
    assert reason(t("points.view.list_separator", lang).join(words)) in codes
    assert same_words in codes and away not in codes
    # neither a reason nor a block; and nothing of this on a point that is not archived
    plain = show(archive_reason=None, archived_by_user=True, negative_memory=False)
    open_point = show(status="candidate", archive_reason=None, negative_memory=False)
    for out in (plain, open_point):
        assert out and reason("").strip() not in out and away not in out and same_words not in out


def test_point_action_refused(server: FakeServer) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    server.error(
        "POST",
        server.wpath("/points/P0007/restore"),
        "point.invalid_transition",
        409,
        "cannot restore",
        reason="not archived",
    )
    result = run_cli(["point", "restore", "P0007"])
    assert result.exit_code == 1
    assert "not archived" in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_refusal_is_localized(server: FakeServer, lang: str) -> None:
    """The server's refusal details (status + reason code) are shown in the interface language
    instead of "action 'request_verify' is not allowed … (not_allowed)" and "Reason: not_allowed"."""
    server.json("GET", server.wpath("/jobs"), {"items": []})
    server.json("GET", server.wpath("/points/P0007"), POINT)
    message = "action 'request_verify' is not allowed for a point in status 'verified' (not_allowed)"
    for reason in ("not_allowed", "needs_input"):
        details = {"status": "verified", "action": "request_verify", "reason": reason}
        server.json(
            "POST",
            server.wpath("/points/P0007/verify"),
            {"error": {"code": "point.invalid_transition", "message": message, "details": details}},
            status=409,
        )
        out = run_cli(["point", "verify", "7", "--lang", lang]).output
        assert t("errors.point.invalid_transition", lang) in out
        assert t("cli.error.point_status", lang, status=t("points.status.verified", lang)) in out
        assert "request_verify" not in out and "not_allowed" not in out
        if reason == "needs_input":
            assert t("points.transition_error.needs_input", lang) in out
        else:  # the generic reason would only repeat the message
            assert t("points.transition_error.not_allowed", lang) not in out or lang == "zh-CN"
            assert t("cli.error.reason", lang, reason="").strip() not in out


def _queueable(server: FakeServer, *pids: str, status: str = "candidate", after: str = "queued") -> list[Any]:
    routes = []
    for n, pid in enumerate(pids):
        point = {**POINT, "id": pid, "status": status, "revision": n + 1}
        server.json("GET", server.wpath(f"/points/{pid}"), point)
        routes.append(server.json("POST", server.wpath(f"/points/{pid}/verify"), {**point, "status": after}))
    return routes


def test_point_verify_many_uses_batch(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": []})
    queued = _queueable(server, "P0001", "P0002", "P0003")
    route = server.json(
        "POST", server.wpath("/points:verify"), {"id": "J0004", "kind": "verify", "state": "pending"}
    )
    result = run_cli(["point", "verify", "P0001", "2,3", "1"])
    assert result.exit_code == 0, result.output
    assert [body(r) for r in queued] == [{"revision": 1}, {"revision": 2}, {"revision": 3}]
    assert body(route) == {"ids": ["P0001", "P0002", "P0003"]}
    assert t("cli.point.verify_batch", "en", count=3, id="J0004") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_verify_one_point_starts_a_verification_job(server: FakeServer, lang: str) -> None:
    """Regression: `point verify P` only queued the point; with no exploration running nothing ever
    verified it. Without an active exploration a verification job is started, also for one point."""
    finished = {**JOB, "id": "J0002", "state": "completed"}
    paused = {**JOB, "id": "J0003", "state": "paused"}
    jobs = server.json("GET", server.wpath("/jobs"), {"items": [finished, paused]})
    (queue,) = _queueable(server, "P0013", status="unverified")
    route = server.json(
        "POST", server.wpath("/points:verify"), {"id": "J0004", "kind": "verify", "state": "pending"}
    )
    result = run_cli(["point", "verify", "13", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert jobs.calls.last.request.url.params["kind"] == "explore"
    assert queue.called and body(route) == {"ids": ["P0013"]}
    assert t("cli.point.verify_batch", lang, count=1, id="J0004") in result.output
    assert t("cli.point.verify_follow_hint", lang, id="J0004") in result.output
    data = json.loads(run_cli(["--json", "point", "verify", "13"]).stdout)
    assert data["job_id"] == "J0004" and data["job"]["kind"] == "verify"


def test_point_verify_refusal_comes_from_the_server_and_starts_nothing(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": []})
    server.json("GET", server.wpath("/points/P0007"), POINT)  # verified
    server.error(
        "POST",
        server.wpath("/points/P0007/verify"),
        "point.invalid_transition",
        409,
        "cannot verify",
        reason="already verified",
    )
    batch = server.route("POST", server.wpath("/points:verify"))
    result = run_cli(["point", "verify", "7"])
    assert result.exit_code == 1
    assert "already verified" in result.output and not batch.called


def test_point_verify_leaves_points_being_verified_alone(server: FakeServer) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": []})
    _queueable(server, "P0001", status="verifying", after="verifying")
    _queueable(server, "P0002")
    route = server.json("POST", server.wpath("/points:verify"), {"id": "J0005", "kind": "verify"})
    result = run_cli(["point", "verify", "1,2"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"ids": ["P0002"]}
    assert (
        t("cli.point.verify_done", "en", id="P0001", status=t("points.status.verifying", "en"))
        in result.output
    )
    # nothing left to start
    server.json("GET", server.wpath("/points/P0002"), {**POINT, "id": "P0002", "status": "verifying"})
    server.json("POST", server.wpath("/points/P0002/verify"), {**POINT, "id": "P0002", "status": "verifying"})
    assert run_cli(["point", "verify", "1,2"]).exit_code == 0
    assert route.call_count == 1


@pytest.mark.parametrize("lang", LOCALES)
def test_point_verify_queues_while_an_exploration_runs(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/jobs"), {"items": [JOB]})  # J0001 running
    server.json("GET", server.wpath("/points/P0007"), POINT)
    server.json("GET", server.wpath("/points/P0008"), {**POINT, "id": "P0008", "revision": 2})
    first = server.json("POST", server.wpath("/points/P0007/verify"), {**POINT, "status": "queued"})
    second = server.json(
        "POST", server.wpath("/points/P0008/verify"), {**POINT, "id": "P0008", "status": "queued"}
    )
    batch = server.route("POST", server.wpath("/points:verify"))
    result = run_cli(["point", "verify", "7,8", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(first) == {"revision": 4} and body(second) == {"revision": 2}
    assert not batch.called
    queued = t("points.status.queued", lang)
    assert t("cli.point.verify_done", lang, id="P0007", status=queued) in result.output
    assert t("cli.point.verify_done", lang, id="P0008", status=queued) in result.output
    assert t("cli.point.verify_by_exploration", lang, id="J0001") in result.output
    data = json.loads(run_cli(["--json", "point", "verify", "7"]).stdout)
    assert data["job_id"] == "J0001" and data["items"][0]["status"] == "queued"


@pytest.mark.parametrize("lang", LOCALES)
def test_point_select_confirms_direction(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    server.json(
        "GET", server.wpath("/venues"), {"profiles": [], "targets": [], "problems": []}
    )  # no profile: as typed
    route = server.json("POST", server.wpath("/points/P0007/select"), {**POINT, "status": "selected"})
    result = run_cli(["point", "select", "P0007", "--venue", "neurips", "--lang", lang], input="y\n")
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 4, "direction_confirmed": True, "primary_venue": "neurips"}
    assert t("cli.point.select_confirm", lang, id="P0007", venue="neurips") in result.output
    assert (
        t(
            "cli.point.select_done",
            lang,
            id="P0007",
            venue="neurips",
            status=t("points.status.selected", lang),
        )
        in result.output
    )


def test_point_select_defaults_to_primary_target_and_json_needs_yes(server: FakeServer) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    route = server.json("POST", server.wpath("/points/P0007/select"), {**POINT, "status": "selected"})
    result = run_cli(["--json", "point", "select", "P0007"])
    assert result.exit_code == 1
    assert json.loads(result.stdout)["error"]["code"] == "cli.confirmation_required"
    assert not route.called
    result = run_cli(["--json", "point", "select", "P0007", "--yes"])
    assert result.exit_code == 0
    assert body(route)["primary_venue"] == "ccf-a"


def test_point_select_declined(server: FakeServer) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
    route = server.json("POST", server.wpath("/points/P0007/select"), POINT)
    result = run_cli(["point", "select", "P0007"], input="n\n")
    assert result.exit_code == 1 and not route.called


def _sync_response(
    patch: dict[str, str] | None = None,
    conflicts: list[dict[str, str]] | None = None,
    missing: list[str] | None = None,
    point: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """``POST /points/{pid}/sync`` body (``SyncResult`` + the point after the import)."""
    return {
        "result": {
            "point_id": "P0007",
            "view_revision": 4,
            "current_revision": 4,
            "patch": patch or {},
            "conflicts": conflicts or [],
            "missing_fields": missing or [],
        },
        "point": point or POINT,
    }


@pytest.mark.parametrize("lang", LOCALES)
def test_point_sync_uses_server_sync(server: FakeServer, ws: Path, lang: str) -> None:
    """Regression: the CLI used to diff point.md locally and PATCH the point, which left the view's
    header hashes stale (false conflicts later, point.md never refreshed). The server's /sync does
    the three-way check, the edit and the forced view rewrite in one step."""
    updated = {**POINT, "hypothesis": "A sharper hypothesis.", "revision": 5}
    route = server.json(
        "POST",
        server.wpath("/points/P0007/sync"),
        _sync_response({"hypothesis": "A sharper hypothesis."}, point=updated),
    )
    patch = server.json("PATCH", server.wpath("/points/P0007"), updated)
    result = run_cli(["point", "sync", "7", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.call_count == 1 and not patch.called
    # the field names are localized (they were the raw English keys)
    field = t("points.view.heading.hypothesis", lang)
    assert t("cli.point.sync_done", lang, id="P0007", fields=field) in result.output
    data = json.loads(run_cli(["--json", "point", "sync", "P0007"]).stdout)
    assert data["applied"] is True and data["patch"] == {"hypothesis": "A sharper hypothesis."}
    assert data["point"]["revision"] == 5 and data["conflicts"] == [] and data["missing_fields"] == []


def test_point_sync_nothing_missing_and_conflict(server: FakeServer) -> None:
    route = server.route("POST", server.wpath("/points/P0007/sync"))
    route.mock(return_value=httpx.Response(200, json=_sync_response(missing=["method"])))
    result = run_cli(["point", "sync", "P0007"])
    assert result.exit_code == 0, result.output
    assert t("cli.point.sync_nothing", "en", id="P0007") in result.output
    assert t("cli.point.sync_missing", "en", id="P0007", fields="method") in result.output
    # edited in point.md and changed in Orange meanwhile: nothing imported, exit 1
    conflict = {"field": "hypothesis", "file_value": "My edit.", "current_value": "Changed by Orange."}
    route.mock(return_value=httpx.Response(200, json=_sync_response(conflicts=[conflict])))
    result = run_cli(["point", "sync", "P0007", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("cli.point.sync_conflicts", "zh-CN", id="P0007", count=1) in result.output
    assert "Changed by Orange." in result.output and "My edit." in result.output
    data = json.loads(run_cli(["--json", "point", "sync", "P0007"]).stdout)
    assert data["applied"] is False and data["conflicts"] == [conflict]


def test_point_sync_without_view(server: FakeServer) -> None:
    server.error("POST", server.wpath("/points/P0007/sync"), "points.view_missing", 404, "no point.md")
    result = run_cli(["point", "sync", "P0007"])
    assert result.exit_code == 1


# ============================================================================================
# inbox / answer
# ============================================================================================

QUESTIONS = [
    {
        "id": "Q0003",
        "text": "Which dataset should be used?",
        "why": "It changes the hypothesis.",
        "options": ["CASP15", "CAMEO"],
        "category": "dataset",
        "blocking": True,
        "point_id": "P0007",
        "status": "open",
        "created_at": "2026-11-27T10:00:00Z",
    },
    {
        "id": "Q0004",
        "text": "Preferred wording?",
        "why": "",
        "options": [],
        "category": "wording",
        "blocking": False,
        "status": "open",
        "created_at": "2026-11-27T10:00:00Z",
    },
]


@pytest.mark.parametrize("lang", LOCALES)
def test_inbox(server: FakeServer, lang: str) -> None:
    route = server.json("GET", server.wpath("/questions"), {"items": QUESTIONS})
    result = run_cli(["inbox", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.calls.last.request.url.params["status"] == "open"
    out = result.output
    assert t("questions.inbox.summary", lang, open=2, blocking=1) in out
    assert "Which dataset should be used?" in out and "1. CASP15" in out and "2. CAMEO" in out
    assert "1. 1." not in out
    assert t("questions.category.dataset", lang) in out
    assert t("questions.blocking.yes", lang) in out
    assert "orange answer Q0003 --option 1" in out


def test_inbox_numbers_options_once(server: FakeServer) -> None:
    """Regression: options that arrived numbered ("1. …") were shown as "1. 1. …". Clients number
    options; a leading copy of the option's own number is dropped."""
    question = {
        **QUESTIONS[0],
        "options": ["1. [DEMO] Robust evaluation", "2) Efficient methods", "1.5x faster decoding"],
    }
    server.json("GET", server.wpath("/questions"), {"items": [question]})
    out = run_cli(["inbox"]).output
    assert "1. [DEMO] Robust evaluation" in out and "1. 1." not in out
    assert "2. Efficient methods" in out and "2) " not in out
    assert "3. 1.5x faster decoding" in out


def test_inbox_hint_for_a_scope_question_allows_several(server: FakeServer) -> None:
    scope = {**QUESTIONS[0], "category": "scope", "options": ["A", "B", "C"]}
    server.json("GET", server.wpath("/questions"), {"items": [scope]})
    assert "orange answer Q0003 1,2" in run_cli(["inbox"]).output


def test_inbox_all_and_empty(server: FakeServer) -> None:
    route = server.json("GET", server.wpath("/questions"), {"items": []})
    result = run_cli(["inbox", "--all", "--lang", "zh-CN"])
    assert route.calls.last.request.url.params["status"] == "all"
    assert t("questions.inbox.empty", "zh-CN") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_answer_with_option(server: FakeServer, lang: str) -> None:
    route = server.json(
        "POST", server.wpath("/questions/Q0003/answer"), {**QUESTIONS[0], "status": "answered"}
    )
    result = run_cli(["answer", "3", "--option", "2", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"answer": "", "option_index": 1}
    assert t("questions.notice.answered", lang, id="Q0003") in result.output


def test_answer_with_text_and_missing(server: FakeServer) -> None:
    route = server.json("POST", server.wpath("/questions/Q0004/answer"), QUESTIONS[1])
    assert run_cli(["answer", "Q0004", "Plain words"]).exit_code == 0
    assert body(route) == {"answer": "Plain words"}
    result = run_cli(["answer", "Q0004"])
    assert result.exit_code == 1
    assert t("errors.cli.answer.missing", "en") in result.output


def test_the_folder_is_opened_on_the_server_before_its_id_is_used(server: FakeServer, ws: Path) -> None:
    by_id = server.json("GET", server.wpath("/questions"), {"items": QUESTIONS[:1]})
    result = run_cli(["inbox"])
    assert result.exit_code == 0, result.output
    assert body(server.open_route) == {"path": str(ws), "init": False}
    assert server.open_route.call_count == 1 and by_id.called
    assert "Q0003" in result.output

    # the id of orange.toml alone is never trusted
    refused = server.error("POST", "/workspaces", "workspace.duplicate_id", 409)
    asked = by_id.call_count
    assert run_cli(["inbox"]).exit_code == 1
    assert refused.called and by_id.call_count == asked


def test_follow_uses_live_panel_on_a_terminal(server: FakeServer, ws: Path) -> None:
    """On a TTY the progress is one Rich Live panel that is redrawn in place."""
    import io

    from orange_cli.commands.research import _follow
    from orange_cli.progress import JobView
    from orange_cli.state import AppState
    from rich.console import Console

    stream = (FIXTURES / "explore_follow.sse").read_bytes()
    server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, content=stream)
    )
    buffer = io.StringIO()
    state = AppState(workspace_option=str(ws))
    state._console = Console(file=buffer, force_terminal=True, width=100, color_system=None)
    view = JobView.from_job({**JOB, "progress": {}}, "CNY")
    try:
        _follow(state, state.client(), view, 40)
    finally:
        state.close()
    out = buffer.getvalue()
    assert view.state == "completed" and view.progress["round"] == 3
    assert "\x1b[" in out  # cursor movement: the panel was redrawn in place
    assert t("cli.job.state.completed", "en") in out
    assert t("cli.explore.report_hint", "en", id="J0001") in out


def test_wait_for_receipt_polls_briefly_and_follow_prints_late_receipt(ws: Path) -> None:
    import io

    from orange_cli.commands.research import _follow
    from orange_cli.progress import JobView, wait_for_receipt
    from orange_cli.state import AppState
    from rich.console import Console

    receipt = {"status": "ok", "passed": True, "criteria": []}
    now = [0.0]

    def fake_monotonic() -> float:
        return now[0]

    def fake_sleep(dt: float) -> None:
        now[0] += dt

    class FakeClient:
        def __init__(self, responses: list[dict[str, Any]]) -> None:
            self._responses = list(responses)
            self.calls = 0

        def get_job(self, ws_id: str, jid: str) -> dict[str, Any]:
            idx = min(self.calls, len(self._responses) - 1)
            self.calls += 1
            return self._responses[idx]

        def next_rating(self, ws_id: str) -> dict[str, Any]:
            return next_rating()

        def stream_events(self, ws_id: str, *, since: int | None = None) -> Any:
            events = [
                {"seq": 41, "type": "job.state_changed", "subject": "J0001", "data": {"to": "completed"}}
            ]

            def gen() -> Any:
                yield from events

            return gen()

    # Receipt arrives on the 3rd poll
    late = FakeClient([{**JOB, "state": "completed"}, {**JOB, "state": "completed"}, {**JOB, "state": "completed", "receipt": receipt}])
    view = JobView.from_job({**JOB, "state": "completed"})
    assert wait_for_receipt(late, "ws1", view, timeout_s=1.0, interval_s=0.1, sleep=fake_sleep, monotonic=fake_monotonic)
    assert view.receipt == receipt and late.calls == 3

    # Job never gets a receipt -> stops at timeout and keeps receipt None
    now[0] = 0.0
    never = FakeClient([{**JOB, "state": "completed"}])
    view2 = JobView.from_job({**JOB, "state": "completed"})
    assert not wait_for_receipt(never, "ws1", view2, timeout_s=0.5, interval_s=0.2, sleep=fake_sleep, monotonic=fake_monotonic)
    assert view2.receipt is None and now[0] >= 0.5 and never.calls <= 5

    # End-to-end _follow prints the passed receipt instead of "No receipt recorded"
    late_follow = FakeClient([{**JOB, "state": "completed"}, {**JOB, "state": "completed", "receipt": receipt}])
    buf = io.StringIO()
    state = AppState(workspace_option=str(ws))
    state._console = Console(file=buf, force_terminal=False, width=100, color_system=None)
    state._remote_id = "ws1"
    state._client = late_follow  # type: ignore[assignment]
    view3 = JobView.from_job({**JOB, "state": "running"})
    _follow(state, late_follow, view3, 40)  # type: ignore[arg-type]
    out = buf.getvalue()
    assert t("jobs.receipt.passed", "en") in out
    assert t("jobs.receipt.missing", "en") not in out


# ============================================================================================
# untrusted text is never parsed as Rich markup
# ============================================================================================

TRAP = "[/INST] [bold]x[/bold] [link=https://evil.example/x]docs[/link]"


@pytest.fixture
def markup_console(monkeypatch: pytest.MonkeyPatch) -> None:
    """Consoles that *do* parse markup (the CLI's own consoles do not, as a second line of defence),
    so these tests prove that every dynamic cell is escaped by the renderer itself."""
    import sys

    from orange_cli import state as state_module
    from rich.console import Console

    def make(*, stderr: bool = False) -> Console:
        stream = sys.stderr if stderr else sys.stdout
        return Console(file=stream, highlight=False, markup=True, width=250, soft_wrap=False)

    monkeypatch.setattr(state_module, "_make_console", make)


@pytest.mark.usefixtures("markup_console")
def test_point_show_prints_closest_work_title_verbatim(server: FakeServer) -> None:
    """Regression: `[/INST]` in a paper title crashed `point show` with a MarkupError."""
    work = {"key": "doi:10.1/[a-z]", "title": TRAP, "year": 2025, "verified": False}
    server.json("GET", server.wpath("/points/P0007"), {**POINT, "closest_work": [work]})
    server.json("GET", server.wpath("/venues"), {"targets": []})
    result = run_cli(["point", "show", "P0007"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    assert TRAP in result.output and "doi:10.1/[a-z]" in result.output


@pytest.mark.usefixtures("markup_console")
def test_direction_show_prints_llm_text_verbatim(server: FakeServer) -> None:
    subs = [{"id": "sd1", "title": "Transformers [/s] " + TRAP, "heat": "[red]hot", "selected": False}]
    checklist = [{"item": "metric", "present": True, "value": "[link=https://evil.example]F1[/link]"}]
    server.json(
        "GET", server.wpath("/direction"), {**DIRECTION, "subdirections": subs, "checklist": checklist}
    )
    result = run_cli(["direction", "show"], env={"COLUMNS": "250"})
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Transformers [/s] " + TRAP in out and "[red]hot" in out
    assert "[link=https://evil.example]F1[/link]" in out


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_marks_low_confidence_and_stale_verdicts(server: FakeServer, lang: str) -> None:
    """§5.4 item 5 ("低置信度估计") and §5.21 ("数据可能已过时") on the card; non-blocking format and
    policy notes are listed under the gaps."""
    fits = [
        {
            "target_id": "jcp",
            "level": "borderline",
            "gaps": [],
            "confidence": "low",
            "low_confidence_only": True,
            "stale_fields": ["ai_policy"],
            "notes": [
                {
                    "code": "ai_disclosure_required",
                    "severity": "warning",
                    "message": "This target requires a disclosure of AI use. https://example.org",
                    "params": {"url": "https://example.org"},
                },
                {"code": "ai_policy_stale", "severity": "warning", "message": "stale", "params": {}},
            ],
            "record": {"judges": [{"model": "fake:judge", "stance": 0, "level": "borderline"}]},
        },
        {"target_id": "ccf-a", "level": "meets", "gaps": [], "confidence": "medium"},
    ]
    server.json("GET", server.wpath("/points/P0007"), {**POINT, "venue_fit": fits})
    server.json("GET", server.wpath("/venues"), {"targets": [{"id": "ccf-a", "low_confidence_only": False}]})
    result = run_cli(["point", "show", "7", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert "≈ " + " ".join(t("venues.confidence.low_estimate", lang).split()) in out
    assert "⚠ jcp: " + t("venues.stale.fields", lang, fields="ai_policy") in out
    assert t("cli.point.notes_for", lang, target="jcp") in out
    disclosure = t("venues.feasibility.ai_disclosure_required", lang, url="https://example.org")
    assert " ".join(disclosure.split()) in out
    # the stale AI-policy note is the ⚠ footnote already, not repeated
    assert t("venues.feasibility.ai_policy_stale", lang) not in out
    data = json.loads(run_cli(["--json", "point", "show", "7"]).stdout)
    assert data["venue_fit"][0]["record"]["judges"][0]["model"] == "fake:judge"


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_takes_the_target_flags_for_an_old_verdict(server: FakeServer, lang: str) -> None:
    """A verdict stored before the per-verdict flags existed (no judgment record) is marked from its
    target's current flags (GET …/venues); a verdict with a record keeps its own flag."""
    old = {"target_id": "cas-q2", "level": "meets", "gaps": [], "confidence": "low"}
    server.json("GET", server.wpath("/points/P0007"), {**POINT, "venue_fit": [old]})
    venues = server.json(
        "GET",
        server.wpath("/venues"),
        {
            "targets": [
                {"id": "cas-q2", "low_confidence_only": True, "stale_fields": ["review_criteria"]},
                {"id": "jcp", "low_confidence_only": True, "stale_fields": []},
            ]
        },
    )
    result = run_cli(["point", "show", "7", "--lang", lang], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert venues.called
    out = " ".join(result.output.split())
    assert "≈ " + " ".join(t("venues.confidence.low_estimate", lang).split()) in out
    assert "⚠ cas-q2: " + t("venues.stale.fields", lang, fields="review_criteria") in out
    # --json shows the stored verdicts only, without asking for the targets
    venues.reset()
    assert json.loads(run_cli(["--json", "point", "show", "7"]).stdout)["venue_fit"] == [old]
    assert not venues.called
    # a verdict with a judgment record has its own flag: no target lookup, no ≈
    new = {"target_id": "jcp", "level": "meets", "gaps": [], "confidence": "medium", "record": {"judges": []}}
    server.json("GET", server.wpath("/points/P0007"), {**POINT, "venue_fit": [new]})
    out = " ".join(run_cli(["point", "show", "7", "--lang", lang], env={"COLUMNS": "200"}).output.split())
    assert " ".join(t("venues.confidence.low_estimate", lang).split()) not in out
    assert not venues.called


@pytest.mark.parametrize("lang", LOCALES)
def test_point_verify_revise_starts_revise_job(server: FakeServer, lang: str) -> None:
    route = server.json(
        "POST", server.wpath("/points:verify"), {"id": "J0009", "kind": "verify", "state": "pending"}
    )
    single_verify = server.route("POST", server.wpath("/points/P0001/verify"))
    result = run_cli(["point", "verify", "P0001", "--revise", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"ids": ["P0001"], "revise": True}
    assert not single_verify.called
    assert t("cli.point.verify_revise_batch", lang, count=1, id="J0009") in result.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("reason", ["user_origin", "hard_gate", "no_failed_review", "wrong_status", "experiment_evidence"])
def test_point_verify_revise_refusal_is_localized(server: FakeServer, lang: str, reason: str) -> None:
    server.json(
        "POST",
        server.wpath("/points:verify"),
        {
            "error": {
                "code": "point.revise_refused",
                "message": f"research point P0001 cannot be revised ({reason})",
                "details": {"point_id": "P0001", "reason": reason},
            }
        },
        status=409,
    )
    result = run_cli(["point", "verify", "P0001", "--revise", "--lang", lang])
    assert result.exit_code == 1
    out = " ".join(result.output.split())
    assert " ".join(t("errors.point.revise_refused", lang).split()) in out
    assert " ".join(t(f"points.revise_error.{reason}", lang).split()) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_renders_revisions(server: FakeServer, lang: str) -> None:
    revised = {
        **POINT,
        "origin": "agent",
        "revisions": [
            {
                "previous": {"hypothesis": "Old hypothesis before revision."},
                "reviews": [
                    {"model": "openai:gpt-5", "family": "gpt", "passed": False, "rationale": "Symmetric assumption fails."}
                ],
                "changes": [
                    {
                        "objection": "Lanczos needs symmetry.",
                        "response": "Switched to restarted Arnoldi.",
                    }
                ],
                "model": "deepseek:deepseek-v3.2",
                "ts": "2026-12-27T12:00:00Z",
            }
        ],
    }
    server.json("GET", server.wpath("/points/P0007"), revised)
    server.json("GET", server.wpath("/venues"), {"targets": []})
    result = run_cli(["point", "show", "7", "--lang", lang], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert " ".join(t("points.view.heading.revisions", lang).split()) in out
    assert " ".join(t("points.view.revised_summary", lang, count=1).split()) in out
    assert "Lanczos needs symmetry." in out
    assert "Switched to restarted Arnoldi." in out
    assert "Old hypothesis before revision." in out



# --- what the explorers are told about the user's opinions ------------------------------------------------

NOTES = (
    ('- P0009 "Tables" | archived by the researcher | why: "Too small"', ["P0009"]),
    ('- 2 ideas: P0004 "A"; P0003 "B" | archived by the researcher | why: "Done before"', ["P0004", "P0003"]),
)


@pytest.mark.parametrize("lang", LOCALES)
def test_explore_start_says_what_the_explorers_are_told(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/jobs"), {**JOB, "state": "pending", "progress": None})

    def start(view: dict[str, Any], *options: str) -> tuple[str, dict[str, Any]]:
        server.json("GET", server.wpath("/judgement"), view)
        result = run_cli(["explore", "start", *options, "--lang", lang])
        assert result.exit_code == 0, result.output
        return result.output, body(route)["params"]

    told = t("cli.explore.my_reasons", lang, count=3)
    output, params = start(judgement(*NOTES))
    assert output.index(told) < output.index(t("cli.explore.started", lang, id="J0001"))
    assert params == {"prevent_sleep": False, "use_my_reasons": True}
    # nothing is sent that was not announced
    for view, options in (
        (judgement(*NOTES), ["--no-my-reasons"]),
        (judgement(*NOTES, enabled=False), []),
        (judgement(), []),
    ):
        output, params = start(view, *options)
        assert told not in output and "use_my_reasons" not in params
    output, params = start(judgement(imported={"ratings": 1, "reasons": 2, "mine": None}))
    assert t("cli.explore.imported_reasons", lang, ratings=1, reasons=2) in output and "use_my_reasons" not in params
    output, _ = start(judgement(*NOTES, imported={"ratings": 1, "reasons": 2, "mine": True}))
    assert t("cli.explore.imported_reasons", lang, ratings=1, reasons=2) not in output

    output, params = start(judgement(*NOTES), "--json")
    assert json.loads(output)["my_reasons"] == 3 and params["use_my_reasons"] is True
    output, params = start(judgement(*NOTES), "--json", "--no-my-reasons")
    assert json.loads(output)["my_reasons"] == 0 and "use_my_reasons" not in params


@pytest.mark.parametrize("lang", LOCALES)
def test_point_judgement_shows_the_text(server: FakeServer, lang: str) -> None:
    withheld = {"text": '- P0002 "Old" | archived by the researcher | why: "\x1b[31mNo"', "ids": ["P0002"]}
    view = judgement(*NOTES, withheld=[withheld], imported={"ratings": 0, "reasons": 1, "mine": False})
    view["passed_on"]["left_out"] = 4
    server.json("GET", server.wpath("/judgement"), view)

    def show(*options: str) -> str:
        result = run_cli(["point", "judgement", *options, "--lang", lang])
        assert result.exit_code == 0, result.output
        return result.output

    output = show()
    assert NOTES[0][0] + "\n" + NOTES[1][0] + "\n" in output  # word for word, one line each
    for key, args in (
        ("explore.judgement.intro", {}),
        ("explore.judgement.left_out", {"count": 4}),
        ("explore.judgement.scope", {}),
        ("cli.point.judgement.withheld", {}),
        ("cli.point.judgement.imported.not_mine", {"ratings": 0, "reasons": 1}),
    ):
        assert t(key, lang, **args) in output, key
    assert "\x1b[31m" not in output and output.index(t("cli.point.judgement.withheld", lang)) < output.index("P0002")
    assert json.loads(show("--json")) == view

    server.json("GET", server.wpath("/judgement"), judgement(*NOTES, enabled=False))
    output = show()
    assert t("cli.point.judgement.off", lang) in output and t("explore.judgement.intro", lang) not in output
    server.json("GET", server.wpath("/judgement"), judgement(imported={"ratings": 0, "reasons": 1, "mine": None}))
    output = show()
    assert t("explore.judgement.nothing", lang) in output
    assert t("cli.point.judgement.imported.unanswered", lang, ratings=0, reasons=1) in output


def test_point_judgement_changes_what_is_passed_on(server: FakeServer) -> None:
    line = {"text": NOTES[0][0], "ids": ["P0009"]}
    server.json("GET", server.wpath("/points"), {"items": [{"id": "P0008"}, {"id": "P0009"}]})
    withhold = server.json("POST", server.wpath("/judgement:withhold"), judgement(withheld=[line]))
    result = run_cli(["point", "judgement", "--withhold", "9", "--withhold", "P0008", "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert body(withhold) == {"ids": ["P0009", "P0008"], "withheld": True}
    assert t("cli.point.judgement.no_sentence", "en", ids="P0008") in result.output  # nothing to hold back
    server.json("POST", server.wpath("/judgement:withhold"), judgement(NOTES[0]))
    result = run_cli(["point", "judgement", "--pass-on", "P0009", "--lang", "en"])
    assert body(withhold) == {"ids": ["P0009"], "withheld": False} and "no reason of yours" not in result.output
    claim = server.json("POST", server.wpath("/judgement:claim"), judgement(imported={"ratings": 0, "reasons": 1, "mine": True}))
    for option, mine in (("--mine", True), ("--not-mine", False)):
        result = run_cli(["point", "judgement", option, "--lang", "en"])
        assert result.exit_code == 0 and body(claim) == {"mine": mine}
        assert t("cli.point.judgement.imported.none", "en") not in result.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("option", ["--mine", "--not-mine"])
def test_point_judgement_without_an_import_has_nothing_to_answer(server: FakeServer, lang: str, option: str) -> None:
    server.json("POST", server.wpath("/judgement:claim"), judgement())
    server.json("GET", server.wpath("/judgement"), judgement())
    none = t("cli.point.judgement.imported.none", lang)
    assert run_cli(["point", "judgement", option, "--lang", lang]).output.count(none) == 1
    assert none not in run_cli(["point", "judgement", "--lang", lang]).output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize(
    ("options", "code", "ids"),
    [
        (["--withhold", "P0006", "--pass-on", "P0099", "--withhold", "98"], "judgement_unknown", "P0098, P0099"),
        (["--mine", "--pass-on", "P0099"], "judgement_unknown", "P0099"),
        (["--withhold", "P0006", "--pass-on", "6"], "judgement_twice", "P0006"),
    ],
)
def test_point_judgement_changes_all_or_nothing(
    server: FakeServer, lang: str, options: list[str], code: str, ids: str
) -> None:
    """A change is a request (none is allowed here: the test would fail); the ids are checked before the first."""
    points = server.json("GET", server.wpath("/points"), {"items": [{"id": "P0006"}]})
    result = run_cli(["point", "judgement", *options, "--lang", lang], env={"COLUMNS": "250"})
    assert result.exit_code == 1 and t(f"errors.cli.point.{code}", lang, ids=ids) in result.output
    if code == "judgement_unknown":
        assert points.calls[-1].request.url.params["archived"] == "true"  # they are archived, after all


@pytest.mark.parametrize("lang", LOCALES)
def test_point_archive_says_what_is_passed_on(
    server: FakeServer, lang: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def archive(
        *options: str, typed: bool, enabled: bool = True, rated: tuple[str | None, str | None] | None = None,
        line: bool = True, held: bool = False, now: bool = False,
    ) -> str:  # fmt: skip
        ratings = [{"reason": "old", "known_work": None}, {"reason": rated[0], "known_work": rated[1]}] if rated else []
        server.json("GET", server.wpath("/points/P0007"), {**POINT, "note_withheld": held})
        after = {**POINT, "status": "archived", "archive_reason_typed": typed, "ratings": ratings, "note_withheld": now}
        server.json("POST", server.wpath("/points/P0007/archive"), after)
        lines = [("the line", ["P0009", "P0007"])] if (rated or typed) and line and not now else []
        server.json("GET", server.wpath("/judgement"), judgement(*lines, enabled=enabled))
        result = run_cli(["point", "archive", "P0007", *options, "--lang", lang], env={"COLUMNS": "250"})
        assert result.exit_code == 0, result.output
        return result.output

    no_reason = t("cli.point.archive_no_reason", lang, id="P0007")
    too_long = t("cli.point.archive_long_reason", lang, count=300)
    assert no_reason not in archive(typed=False)  # a script gets no hints
    monkeypatch.setattr("rich.console.Console.is_terminal", property(lambda self: True))
    assert no_reason in archive(typed=False)
    assert no_reason not in archive(typed=False, enabled=False)
    assert no_reason not in archive("--json", typed=False)
    assert no_reason not in archive("--never-again", typed=True)  # the reason of before still stands
    assert too_long in archive("--reason", "x" * 301, typed=True)
    output = archive("--reason", "x" * 300, typed=True)
    assert too_long not in output and no_reason not in output

    # the words of a rating are passed on: after archiving without a reason, and after the reason was removed
    def of_rating(text: str) -> str:
        return t("cli.point.archive_rating_passed_on", lang, id="P0007", text=text)

    for options in ([], ["--reason", ""]):
        output = archive(*options, typed=False, rated=("too\x1b[2J small", "Smith 2024"))
        assert of_rating("too\\x1b[2J small — Smith 2024") in output and no_reason not in output
    assert of_rating("Smith 2024") in archive(typed=False, rated=(None, "Smith 2024"))
    assert of_rating("too small") not in archive(typed=False, rated=("too small", None), enabled=False)
    assert no_reason in archive(typed=False, rated=("too small", None), line=False)  # written too long ago
    # held back before
    kept = t("cli.point.not_passed_on", lang, id="P0007")
    new = t("cli.point.new_words_passed_on", lang, id="P0007")
    output = archive("--reason", "the same", typed=True, held=True, now=True)
    assert kept in output and new not in output
    output = archive("--reason", "", typed=False, rated=("too small", None), held=True, now=True)
    assert kept in output and no_reason not in output and of_rating("too small") not in output
    output = archive("--reason", "a new one", typed=True, held=True)
    assert new in output and kept not in output
    assert new not in archive("--never-again", typed=True, held=True)


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_says_a_reason_is_not_passed_on(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/venues"), {"targets": []})
    held = t("cli.point.not_passed_on", lang, id="P0007")
    for withheld in (True, False):
        point = {**POINT, "status": "archived", "archive_reason": "Too small", "archive_reason_typed": True}
        server.json("GET", server.wpath("/points/P0007"), {**point, "note_withheld": withheld})
        output = run_cli(["point", "show", "7", "--lang", lang], env={"COLUMNS": "250"}).output
        assert (held in output) is withheld
