"""p03 point lifecycle in the CLI: work stages, completion, pause/resume, purge, score review, re-scoring,
``config reload``, ``budget raise --point`` and the per-target scores in ``point show`` (en and zh-CN)."""

from __future__ import annotations

import json
import re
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


POINT: dict[str, Any] = {
    "id": "P0006",
    "slug": "stress-surrogate",
    "title": "Stress surrogate for lattices",
    "origin": "agent",
    "status": "selected",
    "stage": None,
    "revision": 7,
    "composite": 72.0,
    "primary_target": "ccf-a",
    "scores": {"N": {"value": 3.5}, "S": {"value": 4.0}},
    "flags": {"needs_input": False, "paused": False, "failed": False, "stale": False},
    "pinned": False,
}


def _point(server: FakeServer, **changes: Any) -> dict[str, Any]:
    point = {**POINT, **changes}
    server.json("GET", server.wpath(f"/points/{point['id']}"), point)
    return point


# --- work stages ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", LOCALES)
def test_point_start_in_planning_or_a_given_stage(server: FakeServer, lang: str) -> None:
    _point(server)
    after = {**POINT, "status": "in_progress", "stage": "planning", "revision": 8}
    route = server.json("POST", server.wpath("/points/P0006/start_work"), after)
    result = run_cli(["point", "start", "6", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 7}
    assert t("cli.point.start_work_done", lang, id="P0006", status=t("points.status.in_progress", lang)) in result.output
    assert run_cli(["point", "start", "6", "--stage", "experimenting"]).exit_code == 0
    assert body(route) == {"revision": 7, "stage": "experimenting"}
    assert run_cli(["point", "start", "6", "--stage", "sideways"]).exit_code == 2


@pytest.mark.parametrize("lang", LOCALES)
def test_point_stage_forward_and_back_with_a_reason(server: FakeServer, lang: str) -> None:
    _point(server, status="in_progress", stage="writing")
    route = server.json(
        "POST", server.wpath("/points/P0006/advance_stage"), {**POINT, "status": "in_progress", "stage": "reviewing"}
    )
    result = run_cli(["point", "stage", "6", "reviewing", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 7, "stage": "reviewing"}
    stage = t("points.stage.reviewing", lang)
    assert t("cli.point.advance_stage_done", lang, id="P0006", stage=stage) in result.output
    run_cli(["point", "stage", "6", "experimenting", "--reason", "new baseline"])
    assert body(route) == {"revision": 7, "stage": "experimenting", "reason": "new baseline"}


def test_point_stage_back_without_a_reason_is_refused_by_the_server(server: FakeServer) -> None:
    _point(server, status="in_progress", stage="writing")
    details = {"status": "in_progress", "action": "advance_stage", "reason": "stage_backward_needs_reason"}
    server.json(
        "POST",
        server.wpath("/points/P0006/advance_stage"),
        {"error": {"code": "point.invalid_transition", "message": "going back needs a reason", "details": details}},
        status=409,
    )
    result = run_cli(["point", "stage", "6", "planning"])
    assert result.exit_code == 1
    assert t("points.transition_error.stage_backward_needs_reason", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_complete_asks_first(server: FakeServer, lang: str) -> None:
    _point(server, status="in_progress", stage="reviewing")
    route = server.json("POST", server.wpath("/points/P0006/complete"), {**POINT, "status": "completed"})
    declined = run_cli(["point", "complete", "6", "--lang", lang], input="n\n")
    assert declined.exit_code == 1 and not route.called
    assert t("cli.point.complete_confirm", lang, id="P0006", title=POINT["title"]) in declined.output
    result = run_cli(["point", "complete", "6", "--lang", lang], input="y\n")
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 7}
    assert t("cli.point.complete_done", lang, id="P0006", status=t("points.status.completed", lang)) in result.output
    assert run_cli(["--json", "point", "complete", "6"]).exit_code == 1  # --json needs --yes
    assert route.call_count == 1
    data = json.loads(run_cli(["--json", "point", "complete", "6", "--yes"]).stdout)
    assert data["status"] == "completed" and route.call_count == 2


# --- pause / resume / purge ------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", LOCALES)
def test_point_pause_and_resume(server: FakeServer, lang: str) -> None:
    _point(server, status="queued")
    paused = server.json(
        "POST", server.wpath("/points/P0006/pause"), {**POINT, "status": "queued", "flags": {"paused": True}}
    )
    result = run_cli(["point", "pause", "6", "--reason", "later", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(paused) == {"revision": 7, "reason": "later"}
    assert t("cli.point.pause_done", lang, id="P0006", status=t("points.status.queued", lang)) in result.output
    resumed = server.json("POST", server.wpath("/points/P0006/resume"), {**POINT, "status": "queued"})
    result = run_cli(["point", "resume", "6", "--lang", lang])
    assert result.exit_code == 0 and body(resumed) == {"revision": 7}
    assert t("cli.point.resume_done", lang, id="P0006", status=t("points.status.queued", lang)) in result.output


def test_point_resume_paused_by_budget_is_refused_with_the_way_out(server: FakeServer) -> None:
    _point(server, status="queued", flags={"paused": True, "paused_reason": "budget"})
    server.error(
        "POST",
        server.wpath("/points/P0006/resume"),
        "budget.point_exhausted",
        409,
        "point budget exhausted",
        point_id="P0006",
        spent=1.2,
        limit=1.0,
        currency="CNY",
    )
    result = run_cli(["point", "resume", "6"])
    assert result.exit_code == 1
    assert t("errors.budget.point_exhausted", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_purge_needs_confirmation(server: FakeServer, lang: str) -> None:
    _point(server, status="archived")
    route = server.json("POST", server.wpath("/points/P0006/purge"), None, status=204)
    declined = run_cli(["point", "purge", "6", "--lang", lang], input="n\n")
    assert declined.exit_code == 1 and not route.called
    assert t("cli.point.purge_confirm", lang, id="P0006", title=POINT["title"]) in declined.output
    result = run_cli(["point", "purge", "6", "--lang", lang], input="y\n")
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 7, "confirm": True}
    assert t("cli.point.purge_done", lang, id="P0006") in result.output
    data = json.loads(run_cli(["--json", "point", "purge", "6", "--yes"]).stdout)
    assert data == {"id": "P0006", "purged": True}


# --- reasoning checks -----------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", LOCALES)
def test_point_check_show_list_and_finished_verification(server: FakeServer, lang: str) -> None:
    check = {
        "rule": "defects-1", "outcome": "passed",
        "defects": [
            dict(id="D1", state="todo", severity="fatal", kind="already_done", statement="Same method?",
                 proof="Both use [bold] vectors", work_key="key-1", quote="The methods overlap",
                 raised_by=["a"], check=dict(family="b", model="b:1", verdict="does_not_hold",
                                             reasoning="The methods differ")),
            dict(id="D2", state="todo", severity="fixable", kind="control", statement="Missing control",
                 repair="Match budgets", raised_by=["b"], done=True, note="future_note"),
        ],
        "counterexamples": [dict(family="b", case="Empty graph", effect="harmless")],
    }
    point = _point(
        server, status="verified", evidence_type="reasoning", reasoning_check=check, open_fixes=1,
        earlier_review_rule=False, closest_work=[{"title": "Closest paper"}],
        reasoning_reviews=[dict(model="a:1", family="a", passed=True, rationale="Independent argument")],
    )
    args = ["point", "show", "6", "--lang", lang]
    result = run_cli(args, env={"COLUMNS": "160"})
    assert result.exit_code == 0, result.output
    out = result.output
    sentence = t("points.status_label.verified_reasoning_checked", lang, n=1)
    assert out.index("Closest paper") < out.index(t("points.review.heading", lang))
    assert out.count(sentence) == 2  # status and check result
    for text in (
        t("points.review.limit", lang), t("points.review.disputed", lang),
        t("points.review.second_opinion", lang, family="b"), t("points.review.raised_by", lang, families="a"),
        t("points.review.verdict.does_not_hold", lang), t("points.review.effect.harmless", lang),
        "[ ] D1", "[x] D2", "Both use [bold] vectors", "key-1", "The methods overlap", "The methods differ",
        "future_note", "Match budgets", "Independent argument", "Empty graph",
    ):
        assert text in out
    assert t("points.review.earlier_rule", lang) not in out
    assert json.loads(run_cli(["--json", *args]).stdout) == point

    rows = [{**POINT, "status": "verified", "evidence_type": "reasoning", "open_fixes": 1, "earlier_review_rule": False},
            {**POINT, "id": "P0007", "status": "verified", "evidence_type": "reasoning", "open_fixes": 0}]
    server.json("GET", server.wpath("/points"), {"items": rows})
    listing = run_cli(["point", "list", "--lang", lang], env={"COLUMNS": "160"}).output
    assert t("cli.point.flag.to_fix", lang, n=1) in listing and t("cli.point.flag.to_fix", lang, n=0) not in listing
    assert t("cli.point.status_checked", lang) in listing and sentence not in listing
    assert t("points.status.verified", lang) not in listing
    assert json.loads(run_cli(["--json", "point", "list"]).stdout) == {"items": rows}

    job = dict(id="J0001", kind="verify", state="completed", params={"point_ids": ["P0006"]})
    server.json("GET", server.wpath("/jobs/J0001"), job)
    finished = run_cli(["explore", "status", "--job", "1", "--lang", lang], env={"COLUMNS": "160"})
    assert t("cli.explore.verify_outcome", lang, id="P0006", title=point["title"], status=sentence) in finished.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_earlier_rule_and_unsettled_claims(server: FakeServer, lang: str) -> None:
    _point(server, status="verified", evidence_type="reasoning", earlier_review_rule=True, open_fixes=None)
    args = ["point", "show", "6", "--lang", lang]
    old = run_cli(args, env={"COLUMNS": "160"}).output
    assert t("points.review.earlier_rule", lang) in old and t("points.review.earlier_rule_verify", lang) in old
    _point(server, status="selected", evidence_type="reasoning", earlier_review_rule=True, open_fixes=None)
    selected = run_cli(args, env={"COLUMNS": "160"}).output
    assert t("points.review.earlier_rule", lang) in selected
    assert t("points.review.earlier_rule_verify", lang) not in selected
    assert t("points.status.verified", lang) in old and t("points.review.limit", lang) not in old

    defects = [
        dict(id="D1", state="fatal", kind="other", raised_by=["a", "b"], statement="Prior work", note="raised_by_two"),
        dict(id="D2", state="undecided", kind="other", raised_by=["b"], statement="No test", note="over_limit"),
        dict(id="D3", state="todo", kind="other", raised_by=["a"], statement="Clarify", note="no_repair"),
    ]
    _point(server, status="rejected", reasoning_check=dict(outcome="failed", defects=defects), open_fixes=1)
    out = run_cli(args, env={"COLUMNS": "160"}).output
    assert t("points.review.outcome.failed", lang) in out
    assert t("points.review.group.fatal", lang) in out and t("points.review.group.undecided", lang) in out
    assert "D1" in out and "D2" in out and "[ ] D1" not in out and "[ ] D2" not in out
    assert "[ ] D3" in out and out.count(t("points.review.no_repair", lang)) == 1
    assert t("points.review.note.over_limit", lang) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_revised_unchecked_point_promises_nothing(server: FakeServer, lang: str) -> None:
    check = {"rule": "defects-1", "outcome": "passed", "defects": [
        dict(id="D1", state="todo", severity="fatal", kind="other", statement="Old fault", raised_by=["a"],
             check=dict(family="b", model="b:1", verdict="repairable", reasoning="Fixable", repair="Do it")),
    ]}
    point = dict(status="verified", evidence_type="reasoning", reasoning_check=check, open_fixes=1, check_outdated=True)
    _point(server, **point)
    out = run_cli(["point", "show", "6", "--lang", lang], env={"COLUMNS": "200"}).output
    promise = t("points.status_label.verified_reasoning_checked", lang, n=1)
    unchecked = t("points.status_label.verified_revision_unchecked", lang)
    again = t("points.review.outdated_verify", lang)
    assert unchecked in out and again in out and promise not in out
    assert t("points.review.disputed_repairable", lang) in out and t("points.review.disputed", lang) not in out
    server.json("GET", server.wpath("/points"), {"items": [{**POINT, **point}]})
    listing = run_cli(["point", "list", "--lang", lang], env={"COLUMNS": "200"}).output
    assert unchecked in listing and t("cli.point.status_checked", lang) not in listing

    _point(server, **{**point, "status": "inconclusive", "reasoning_check": {**check, "outcome": "undecided"}})
    out = run_cli(["point", "show", "6", "--lang", lang], env={"COLUMNS": "200"}).output
    assert again in out and t("points.review.outcome.undecided", lang) in out
    for status in ("verifying", "selected"):
        _point(server, **{**point, "status": status})
        out = run_cli(["point", "show", "6", "--lang", lang], env={"COLUMNS": "200"}).output
        assert t("points.review.outdated", lang) in out and again not in out and promise not in out
    _point(server, **{**point, "status": "queued", "check_outdated": False})
    out = run_cli(["point", "show", "6", "--lang", lang], env={"COLUMNS": "200"}).output
    assert t("points.review.waiting", lang) in out and t("points.review.outdated", lang) not in out


@pytest.mark.parametrize("outcome", ["failed", "undecided"])
def test_a_check_that_did_not_pass_is_not_called_passed_after_the_runs_are_voided(server: FakeServer, outcome: str) -> None:
    """Verified by experiment, then a run was voided: no evidence is left, and the check never passed."""
    point = dict(status="verified", evidence_type=None, open_fixes=0,
                 reasoning_check={"rule": "defects-1", "outcome": outcome, "defects": []})
    _point(server, **point)
    server.json("GET", server.wpath("/points"), {"items": [{**POINT, **point}]})
    shown = run_cli(["point", "show", "6"], env={"COLUMNS": "200"}).output
    listing = run_cli(["point", "list"], env={"COLUMNS": "200"}).output
    assert t("points.status_label.verified_reasoning_checked", "en", n=0) not in shown
    assert t("cli.point.status_checked", "en") not in listing and t("points.status.verified", "en") in listing


def test_point_list_shows_control_characters_as_escapes(server: FakeServer) -> None:
    server.json("GET", server.wpath("/points"), {"items": [{**POINT, "title": "Clear\x1b[2J \x07 screen"}]})
    out = run_cli(["point", "list"], env={"COLUMNS": "200"}).output
    assert "\x1b[2J" not in out and "\x07" not in out and "screen" in out


@pytest.mark.parametrize("lang", LOCALES)
def test_point_show_says_why_a_point_needs_re_checking(server: FakeServer, lang: str) -> None:
    flags = {"stale": True, "stale_reasons": ["direction_changed", "edited_after_verification", "my own reason"]}
    point = _point(server, status="verified", evidence_type="reasoning", flags=flags)
    out = run_cli(["point", "show", "6", "--lang", lang], env={"COLUMNS": "200"}).output
    reasons = [t("points.stale_reason.direction_changed", lang), t("points.stale_reason.edited_after_verification", lang)]
    joined = t("points.view.list_separator", lang).join([*reasons, "my own reason"])
    assert t("points.view.stale", lang, reasons=joined) in out
    _point(server, **{**point, "flags": {}})
    assert joined not in run_cli(["point", "show", "6", "--lang", lang], env={"COLUMNS": "200"}).output


def test_point_show_never_sends_control_characters_of_a_text(server: FakeServer) -> None:
    evil = "\x1b[2J\x1b]0;x\x07\x9b1mtext"
    defect = dict(id="D1", state="todo", severity="fatal", kind="control", statement=evil, proof=evil, repair=evil,
                  work_key=evil, quote=evil, raised_by=[evil],
                  check=dict(family=evil, model=evil, verdict="does_not_hold", reasoning=evil))
    check = dict(rule="defects-1", outcome="passed", defects=[defect],
                 counterexamples=[dict(family=evil, case=evil, effect="harmless")])
    point = _point(
        server, title=evil, problem=evil, hypothesis=evil, method=evil, status="verified", evidence_type="reasoning",
        reasoning_check=check, reasoning_reviews=[dict(model=evil, family=evil, passed=True, rationale=evil)],
        closest_work=[dict(title=evil)], refuted_by=evil, validation=dict(mve_plan=evil),
    )
    out = run_cli(["point", "show", "6"], env={"COLUMNS": "200"}).output
    assert not re.search(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]", out)
    assert out.count("\\x1b[2J") >= 10 and "text" in out
    assert json.loads(run_cli(["--json", "point", "show", "6"]).stdout) == point


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("undo", [False, True])
def test_point_fix(server: FakeServer, lang: str, undo: bool) -> None:
    _point(server, status="verified")
    defects = [dict(id="D3", state="todo", statement="Add a matched [control] arm. " * 9)]
    after = {**POINT, "status": "verified", "revision": 8, "open_fixes": int(undo),
             "reasoning_check": {"outcome": "passed", "defects": defects}}
    route = server.json("POST", server.wpath("/points/P0006/fixes/D3"), after)
    args = ["point", "fix", "6", "d3", "--lang", lang]
    if undo:
        args.append("--undo")
    result = run_cli(args, env={"COLUMNS": "400"})
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 7, "done": not undo}
    key = "cli.point.fix_undone" if undo else "cli.point.fix_done"
    text = ("Add a matched [control] arm. " * 9)[:119] + "…"
    assert t(key, lang, id="P0006", item="D3", n=int(undo), text=text) in result.output
    assert json.loads(run_cli(["--json", *args]).stdout) == after


@pytest.mark.parametrize("lang", LOCALES)
def test_point_fix_refused(server: FakeServer, lang: str) -> None:
    _point(server)
    server.error("POST", server.wpath("/points/P0006/fixes/D1"), "point.fix_refused", 409,
                 "cannot mark D1", reason="not_a_fix")
    args = ["point", "fix", "6", "D1", "--lang", lang]
    result = run_cli(args)
    assert result.exit_code == 1 and t("errors.point.fix_refused", lang) in result.output
    assert t("points.fix_error.not_a_fix", lang) in result.output
    assert "not_a_fix" not in result.output
    error = json.loads(run_cli(["--json", *args]).stdout)["error"]
    assert error["code"] == "point.fix_refused" and error["details"] == {"reason": "not_a_fix"}


# --- score review ----------------------------------------------------------------------------------------


@pytest.mark.parametrize("lang", LOCALES)
def test_point_review_score(server: FakeServer, lang: str) -> None:
    _point(server)
    after = {**POINT, "scores": {"S": {"value": 4.5, "human_review": {"note": "strong pull"}}}}
    route = server.json("POST", server.wpath("/points/P0006/scores/S/review"), after)
    result = run_cli(["point", "review-score", "6", "S", "--value", "4.5", "--note", " strong pull ", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"revision": 7, "value": 4.5, "note": "strong pull"}
    assert t("cli.point.review_score_done", lang, id="P0006", dimension="S", value="4.5") in result.output
    run_cli(["point", "review-score", "6", "S", "--note", "keep the mean"])
    assert body(route) == {"revision": 7, "note": "keep the mean"}


def test_point_review_score_input_checks(server: FakeServer) -> None:
    route = server.route("POST", server.wpath("/points/P0006/scores/S/review"))
    assert run_cli(["point", "review-score", "6", "S", "--note", "   "]).exit_code == 1
    assert run_cli(["point", "review-score", "6", "S", "--note", "x", "--value", "6"]).exit_code == 2
    assert run_cli(["point", "review-score", "6", "Q", "--note", "x"]).exit_code == 2
    assert run_cli(["point", "review-score", "6", "S"]).exit_code == 2  # --note is required
    assert not route.called
    _point(server)
    server.error(
        "POST",
        server.wpath("/points/P0006/scores/S/review"),
        "point.score_review_refused",
        409,
        "not flagged",
        reason="not_flagged",
    )
    result = run_cli(["point", "review-score", "6", "S", "--note", "x"])
    assert result.exit_code == 1
    assert t("errors.point.score_review_refused", "en") in result.output
    # the stable reason code is worded (not shown raw), and the server's English message is not repeated
    assert t("points.score_review_error.not_flagged", "en") in " ".join(result.output.split())
    assert "not_flagged" not in result.output and "not flagged" not in result.output


# --- re-scoring ------------------------------------------------------------------------------------------

PLAN = {
    "point_ids": ["P0002", "P0005"],
    "skipped": {"P0006": "current_rubric"},
    "estimate": {
        "points": 2,
        "judges": 3,
        "amount": 1.2,
        "per_point": 0.6,
        "currency": "CNY",
        "basis": {"literature": "catalog", "novelty_critic": "ledger", "judge": "ledger"},
    },
}


@pytest.mark.parametrize("lang", LOCALES)
def test_point_rescore_shows_the_estimate_then_starts_a_job(server: FakeServer, lang: str) -> None:
    job = {"id": "J0009", "kind": "rescore", "state": "pending", "params": {"point_ids": ["P0002", "P0005"]}}
    route = server.route("POST", server.wpath("/points:rescore"))
    route.side_effect = lambda request: (
        __import__("httpx").Response(200, json=PLAN)
        if json.loads(request.content).get("dry_run")
        else __import__("httpx").Response(202, json=job)
    )
    declined = run_cli(["point", "rescore", "--lang", lang], input="n\n")
    assert declined.exit_code == 1 and route.call_count == 1
    assert body(route, 0) == {"dry_run": True}
    out = declined.output
    assert t("cli.point.rescore_points", lang, count=2, ids="P0002, P0005") in out
    assert t("cli.point.rescore_basis.mixed", lang) in out
    reason = t("cli.point.rescore_skip.current_rubric", lang)
    assert t("cli.point.rescore_skipped", lang, id="P0006", reason=reason) in out

    result = run_cli(["point", "rescore", "2", "5,6", "--budget", "3", "--yes", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route, -2) == {"ids": ["P0002", "P0005", "P0006"], "dry_run": True}
    assert body(route) == {"ids": ["P0002", "P0005"], "dry_run": False, "budget": 3.0}
    assert t("cli.point.rescore_started", lang, count=2, id="J0009") in result.output
    data = json.loads(run_cli(["--json", "point", "rescore", "--yes"]).stdout)
    assert data["job"]["id"] == "J0009" and data["estimate"]["amount"] == 1.2


def test_point_rescore_with_an_unknown_cost(server: FakeServer) -> None:
    unknown = {**PLAN, "estimate": {**PLAN["estimate"], "amount": None, "per_point": None, "basis": {}}}
    server.json("POST", server.wpath("/points:rescore"), unknown)
    result = run_cli(["point", "rescore"], input="n\n")
    assert t("cli.point.rescore_estimate_unknown", "en") in result.output
    assert t("cli.point.rescore_unknown_cost", "en") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_point_rescore_with_nothing_to_do_is_not_an_error(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/points:rescore"), {"point_ids": [], "skipped": {}, "estimate": {}})
    result = run_cli(["point", "rescore", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert t("cli.point.nothing_to_rescore", lang) in result.output
    assert route.call_count == 1  # the dry run only


# --- config reload, budget raise --point ---------------------------------------------------------------


@pytest.mark.parametrize("lang", LOCALES)
def test_config_reload(server: FakeServer, lang: str) -> None:
    route = server.json(
        "POST",
        server.wpath("/config/reload"),
        {"changed": ["mve.gpu_hours", "venues.targets"], "config": {}, "stale_points": ["P0001", "P0004"]},
    )
    result = run_cli(["config", "reload", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert route.called
    assert t("cli.config.reload_done", lang, count=2, keys="mve.gpu_hours, venues.targets") in result.output
    assert t("cli.config.reload_stale", lang, count=2, ids="P0001, P0004") in result.output
    server.json("POST", server.wpath("/config/reload"), {"changed": [], "config": {}, "stale_points": []})
    result = run_cli(["config", "reload", "--lang", lang])
    assert t("cli.config.reload_unchanged", lang) in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_budget_raise_for_a_point(server: FakeServer, lang: str) -> None:
    route = server.json(
        "POST",
        server.wpath("/budget/raise"),
        {"currency": "CNY", "limit": 6, "spent": 1.2, "resumed_points": ["P0003"]},
    )
    result = run_cli(["budget", "raise", "5", "--point", "3", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"amount": 5.0, "scope": "point", "scope_id": "P0003"}
    assert t("cli.budget.raised", lang, amount=5, currency="CNY", kind="point", id="P0003") in result.output
    assert t("cli.budget.point_resumed", lang, id="P0003") in result.output
    both = run_cli(["budget", "raise", "5", "--point", "3", "--job", "1"])
    assert both.exit_code == 1 and route.call_count == 1


# --- per-target scores in point show ---------------------------------------------------------------------


def test_point_show_lists_the_score_under_every_target(server: FakeServer) -> None:
    point = _point(
        server,
        status="verified",
        composites={"ccf-a": 72.4, "neurips": 64.0},
        venue_fit=[{"target_id": "ccf-a", "level": "meets", "gaps": [], "confidence": "medium"}],
        scores={"S": {"value": 4.5, "human_review": {"note": "x"}}},
        legacy_scores=True,
        flags={"paused": True, "paused_reason": "budget"},
    )
    # a verdict without a judgment record is shown with its target's current flags (GET …/venues)
    server.json("GET", server.wpath("/venues"), {"targets": []})
    result = run_cli(["point", "show", "6"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert t("cli.col.composite", "en") in out
    rows = {line.split()[0].strip("★"): line for line in out.splitlines() if line.strip().startswith(("ccf-a", "neurips"))}
    assert "72" in rows["ccf-a"] and "Meets" in rows["ccf-a"]
    assert "64" in rows["neurips"] and t("cli.point.not_assessed", "en") in rows["neurips"]
    assert t("cli.point.reviewed_by_you", "en") in out
    assert t("cli.point.rescore_hint", "en", id=point["id"]) in out
    assert t("cli.point.paused_budget", "en", id=point["id"]) in out
