"""direction / explore / point / inbox / answer against a respx-mocked server, in en and zh-CN."""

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
    assert t("cli.phase.screening", lang) in out
    assert t("cli.explore.points_value", lang, added=3, dropped=1) in out
    assert t("cli.explore.spent_of", lang, spent="¥12.5", budget="¥50") in out
    assert t("cli.perspective.gap", lang) in out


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
        ("verify", [], {"revision": 4}),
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
    after = {**POINT, "status": "queued" if action == "verify" else "verified", "revision": 5}
    route = server.json("POST", server.wpath(f"/points/P0007/{action}"), after)
    result = run_cli(["point", action, "P0007", *extra, "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == expected_body
    assert (
        t(f"cli.point.{action}_done", lang, id="P0007", status=t(f"points.status.{after['status']}", lang))
        in result.output
    )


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


def test_point_verify_many_uses_batch(server: FakeServer) -> None:
    route = server.json(
        "POST", server.wpath("/points:verify"), {"id": "J0004", "kind": "verify", "state": "pending"}
    )
    result = run_cli(["point", "verify", "P0001", "2,3"])
    assert result.exit_code == 0, result.output
    assert body(route) == {"ids": ["P0001", "P0002", "P0003"]}
    assert t("cli.point.verify_batch", "en", count=3, id="J0004") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_select_confirms_direction(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/points/P0007"), POINT)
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
    assert t("cli.point.sync_done", lang, id="P0007", fields="hypothesis") in result.output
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
    assert t("questions.category.dataset", lang) in out
    assert t("questions.blocking.yes", lang) in out
    assert "orange answer Q0003 --option 1" in out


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


def test_workspace_opened_on_server_when_unknown(server: FakeServer, ws: Path) -> None:
    other = "99999999-2222-4333-8444-555555555555"
    server.error("GET", server.wpath("/questions"), "workspace.not_found", 404)
    opened = server.json("POST", "/workspaces", {"id": other, "name": "Demo", "path": str(ws)})
    server.json("GET", f"/workspaces/{other}/questions", {"items": QUESTIONS[:1]})
    result = run_cli(["inbox"])
    assert result.exit_code == 0, result.output
    assert body(opened) == {"path": str(ws), "init": False}
    assert "Q0003" in result.output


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
