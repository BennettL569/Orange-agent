"""``orange point rate`` (blind, and one research point by its id), the ratings and the table of ``orange point
judgement``, and the hint after a followed exploration."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli.testing import FakeServer, judgement, make_workspace, next_rating, run_cli, sse_frames
from orange_core.i18n import t

LOCALES = ("en", "zh-CN")
WIDE = {"COLUMNS": "250"}
TARGET = "tier/ccf-b-ai-ml-conf"
OTHER = "venue/neurips"
CARD = {
    "title": "Tables and\x1b[31m noise",
    "problem": "the problem",
    "hypothesis": "the hypothesis",
    "motivation": "the motivation",
    "claimed_delta": "the contribution",
    "method": "the method",
    "mve_plan": "the plan",
    "datasets": ["Data A", "Data B"],
    "compute": "1 GPU",
    "closest_work": [
        {"key": "doi:10.1/a", "title": "Work A", "year": 2024, "venue": "ICML", "url": "https://example.org/a"},
        {"key": "arxiv:2401.00001", "title": "Work B", "year": None, "venue": None, "url": None},
    ],
}


@pytest.fixture
def server(tmp_path: Path, orange_home: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeServer]:
    monkeypatch.chdir(make_workspace(tmp_path / "ws"))
    with FakeServer(orange_home) as fake:
        profiles = [{"id": TARGET, "kind": "tier", "name": "CCF-B 会议"}, {"id": OTHER, "kind": "venue", "name": "NeurIPS"}]
        fake.json("GET", fake.wpath("/venues"), {"profiles": profiles, "targets": [], "problems": []})
        yield fake


@pytest.fixture
def terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("orange_cli.commands.ratings.is_interactive", lambda: True)


def todo(pid: str, done: int = 0, size: int = 2, job: str = "J0012", **fields: Any) -> dict[str, Any]:
    card = {"job_id": job, "done": done, "size": size, "pid": pid, "digest": f"d-{pid}", "ticket": f"t-{pid}", "card": CARD}
    return next_rating(**{**card, **fields})


def rating(answer: str, **fields: Any) -> dict[str, Any]:
    orange = {
        "status": "candidate", "checked": False, "conclusion": "doable_with_gaps", "reason_key": "points.reason.high_score",
        "args": {"score": 62}, "composite": 62.4, "target": TARGET, "rubric_version": "rubric-1",
    }  # fmt: skip
    return {
        "answer": answer, "reason": None, "known_work": None, "not_blind": None,
        "idea": {"digest": "d", "title": "Tables", "hypothesis": ""}, "orange": orange,
        "actor": {"kind": "user", "id": "cli"}, "ts": "2027-01-01T12:00:00Z", "seq": 5, **fields,
    }  # fmt: skip


def saved(
    pid: str, answer: str, *, status: str = "candidate", orange: dict[str, Any] | None = None, held: bool = False, **fields: Any
) -> dict[str, Any]:
    given = rating(answer, **fields)
    view = {**given["orange"], "defect": None, "closest_work": None, **(orange or {})}
    point = {"id": pid, "title": "Tables", "revision": 9, "status": status, "note_withheld": held}
    return {"rating": given, "orange": view, "point": point}


def answers(server: FakeServer, method: str, path: str, *replies: Any) -> Any:
    """One reply per request, in this order."""
    responses = [r if isinstance(r, httpx.Response) else httpx.Response(200, json=r) for r in replies]
    return server.route(method, server.wpath(path)).mock(side_effect=responses)


def error(code: str, status: int) -> httpx.Response:
    return httpx.Response(status, json={"error": {"code": code, "message": code, "details": {}}})


def sent(route: Any) -> list[dict[str, Any]]:
    return [json.loads(call.request.content) for call in route.calls]


@pytest.mark.parametrize("lang", LOCALES)
def test_the_blind_rating(server: FakeServer, terminal: None, lang: str) -> None:
    answers(server, "GET", "/ratings/next", todo("P0005"), todo("P0009", 1), todo("P0009", 1), next_rating(job_id="J0012", done=2, size=2))
    work = CARD["closest_work"][1]
    first = answers(server, "POST", "/points/P0005/rating", saved("P0005", "not_worth", reason="only tables", orange={"defect": {"state": "todo", "statement": "No \x1b[2Jcontrol"}, "closest_work": work}))
    archive = answers(server, "POST", "/points/P0005/archive", {"id": "P0005", "status": "archived"})
    second = answers(server, "POST", "/points/P0009/rating", error("point.rating_changed", 409), saved("P0009", "worth", status="verified", orange={"target": None, "checked": True}))
    typed = ["n", "7", "2", "  only   tables ", "", "y", "1", "x" * 301, "Cheap", "Smith 2024", "1", "", "-"]
    result = run_cli(["point", "rate", "--lang", lang], input="\n".join(typed) + "\n", env=WIDE)
    assert result.exit_code == 0, result.output
    out = result.output

    def text(key: str, **args: Any) -> str:
        return t(key, lang, **args)

    before, after = out.split(text("cli.point.rate.saved"), 1)
    assert before.startswith(text("cli.point.rate.seen_before", job="J0012"))
    assert text("cli.point.rate.progress", n=1, size=2) in before and "\x1b" not in out
    for shown in ("the problem", "the hypothesis", "the motivation", "the contribution", "the method", "the plan", "Data A", "1 GPU",
                  "Work A (ICML, 2024) · https://example.org/a", "Work B · arxiv:2401.00001"):  # fmt: skip
        assert shown in before, shown
    # nothing Orange thinks, and not which research point it is
    for hidden in ("P0005", "62", TARGET, "CCF-B", text("points.conclusion.doable_with_gaps"), text("points.rating.early")):
        assert (hidden not in before and hidden in after) or hidden == TARGET, hidden
    assert TARGET not in out  # the venue by its name

    view = " · ".join(
        [text("points.conclusion.doable_with_gaps"), text("points.rating.score", score=62, target="CCF-B 会议"), text("points.rating.early"), "P0005"]
    )
    for line in (view, text("points.reason.high_score", score=62), text("points.rating.defect.todo", text="No \\x1b[2Jcontrol"),
                 text("points.rating.closest_work") + " Work B · arxiv:2401.00001"):  # fmt: skip
        assert line in after, line
    assert text("points.rating.not_verified_alone") in after and text("cli.point.rate.archive") in after
    assert sent(first) == [
        {"answer": "not_worth", "digest": "d-P0005", "seen_before": False, "ticket": "t-P0005", "reason": "only tables", "known_work": None}
    ]
    assert sent(archive) == [{"revision": 9, "reason": "only tables", "negative_memory": True}]
    assert text("cli.point.archive_blocked_done", id="P0005") in after

    # the second one was changed meanwhile: read it again, the typed words are kept
    assert text("cli.point.rate.too_long", limit=300, count=301) in after
    assert text("cli.point.rate.changed") in after and after.count(text("cli.point.rate.progress", n=2, size=2)) == 2
    assert text("cli.point.rate.why_keep", text="Cheap") in after and text("cli.point.rate.known_work_keep", text="Smith 2024") in after
    assert [(b["reason"], b["known_work"]) for b in sent(second)] == [("Cheap", "Smith 2024"), ("Cheap", None)]
    assert text("points.rating.score_no_target", score=62) in after and text("points.rating.checked") in after
    assert text("points.rating.not_retired") not in after  # it is no candidate any more
    assert text("points.rating.set_done", job="J0012") in after
    assert not [c for c in server.router.calls if c.request.url.path.endswith(("/points", "/points/P0005", "/points/P0009"))]


def test_seen_before_is_sent_with_every_answer(server: FakeServer, terminal: None) -> None:
    answers(server, "GET", "/ratings/next", todo("P0005"), todo("P0009", 1), next_rating(job_id="J0012", done=2, size=2))
    routes = [answers(server, "POST", f"/points/{pid}/rating", saved(pid, "worth")) for pid in ("P0005", "P0009")]
    result = run_cli(["point", "rate", "--lang", "en"], input="y\n1\n\n\n1\n\n\n", env=WIDE)
    assert result.exit_code == 0, result.output
    assert [b["seen_before"] for r in routes for b in sent(r)] == [True, True]
    assert result.output.count(t("cli.point.rate.seen_note", "en")) == 1
    assert "reason" not in t("cli.point.rate.seen_note", "en")  # the switch may be off: no promise that it is used
    assert result.output.count(t("points.rating.not_retired", "en")) == 2 and "orange point pin P0009" in result.output
    assert "Archive it" not in result.output


def test_only_the_keys_of_the_question_answer_it(server: FakeServer, terminal: None) -> None:
    """Anything else asks again, before a word is typed that would be lost."""
    answers(server, "GET", "/ratings/next", todo("P0005"), next_rating(job_id="J0012", done=1, size=1))
    route = answers(server, "POST", "/points/P0005/rating", saved("P0005", "unsure"))
    wrong = ["se", "eq", "seq", "x", "12"]
    result = run_cli(["point", "rate", "--lang", "en"], input="\n".join(["n", *wrong, "3", "", ""]) + "\n", env=WIDE)
    assert result.exit_code == 0, result.output
    assert result.output.count(t("cli.point.rate.prompt", "en")) == len(wrong) + 1 and len(route.calls) == 1
    assert "Archive it" not in result.output  # only after "not worth it"


@pytest.mark.parametrize("lang", LOCALES)
def test_a_wrong_answer_to_yes_or_no_says_what_to_type(server: FakeServer, terminal: None, lang: str) -> None:
    """Not the English "Error: invalid input" of the library. Enter: the first question has no default, the second has."""
    answers(server, "GET", "/ratings/next", todo("P0005"), next_rating(job_id="J0012", done=1, size=1))
    route = answers(server, "POST", "/points/P0005/rating", saved("P0005", "not_worth"))
    result = run_cli(["point", "rate", "--lang", lang], input="\n看过\nYES\n2\n\n\n不\n\n", env=WIDE)
    assert result.exit_code == 0, result.output
    assert result.output.count(t("cli.type_yes_or_no", lang)) == 3 and "invalid" not in result.output
    assert result.output.count(t("cli.point.rate.seen_before", lang, job="J0012") + " [y/n]: ") == 3
    assert result.output.count(t("cli.point.rate.archive_no_reason", lang) + " [y/N]: ") == 2
    assert [b["seen_before"] for b in sent(route)] == [True]  # and nothing is archived


def test_a_dash_is_no_reason_at_the_first_question_too(server: FakeServer, terminal: None) -> None:
    answers(server, "GET", "/ratings/next", todo("P0005"), next_rating(job_id="J0012", done=1, size=1))
    route = answers(server, "POST", "/points/P0005/rating", saved("P0005", "worth"))
    assert run_cli(["point", "rate", "--lang", "en"], input="n\n1\n-\n - \n", env=WIDE).exit_code == 0
    assert [(b["reason"], b["known_work"]) for b in sent(route)] == [(None, None)]


@pytest.mark.parametrize("lang", LOCALES)
def test_the_reason_names_the_venue_it_is_about(server: FakeServer, lang: str) -> None:
    """Also when it is another one than that of the score."""
    server.json("GET", server.wpath("/points/P0007"), {"id": "P0007", "title": "Tables", "card_digest": "d7", "ratings": []})
    for target, name in ((TARGET, "CCF-B 会议"), (OTHER, "NeurIPS"), ("venue/unknown", "venue/unknown")):
        orange = {"reason_key": "points.reason.borderline_target", "args": {"target": target, "gaps": 4}}
        server.json("POST", server.wpath("/points/P0007/rating"), saved("P0007", "worth", orange=orange))
        out = run_cli(["point", "rate", "P0007", "--answer", "worth", "--lang", lang], env=WIDE).output
        assert t("points.reason.borderline_target", lang, target=name, gaps=4) in out
        assert t("points.rating.score", lang, score=62, target="CCF-B 会议") in out and TARGET not in out


def test_skip_enough_and_stop(server: FakeServer, terminal: None) -> None:
    skip = answers(server, "POST", "/ratings:skip", todo("P0009", 1, 3), next_rating(job_id="J0012", done=3, size=3))
    server.json("GET", server.wpath("/ratings/next"), todo("P0005", 0, 3))
    result = run_cli(["point", "rate", "--lang", "en"], input="n\ns\nE\n", env=WIDE)
    assert result.exit_code == 0 and sent(skip) == [{"pid": "P0005"}, {"rest": True, "job_id": "J0012"}]
    assert t("points.rating.set_done", "en", job="J0012") in result.output
    # before the first card: what is skipped is gone, and what keeps the rest
    assert result.output.index(t("cli.point.rate.skip_hint", "en")) < result.output.index("the problem")
    result = run_cli(["point", "rate", "--lang", "en"], input="n\nq\n", env=WIDE)
    assert result.exit_code == 0 and len(skip.calls) == 2
    assert result.output.rstrip().endswith(t("cli.point.rate.stopped", "en"))
    server.json("GET", server.wpath("/ratings/next"), next_rating(job_id="J0012", done=3, size=3))
    result = run_cli(["point", "rate", "--lang", "en"], env=WIDE)
    assert result.output.strip() == t("points.rating.nothing", "en")


def test_a_newer_exploration_ends_the_run(server: FakeServer, terminal: None) -> None:
    """Whether its scores were seen has not been asked."""
    answers(server, "GET", "/ratings/next", todo("P0005"), todo("P0020", job="J0013"))
    answers(server, "POST", "/points/P0005/rating", error("point.not_found", 404))
    result = run_cli(["point", "rate", "--lang", "en"], input="n\n3\n\n\n", env=WIDE)
    assert result.exit_code == 0 and t("errors.point.not_found", "en") in result.output
    assert result.output.count("the problem") == 1 and t("points.rating.set_done", "en", job="J0012") not in result.output


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize(
    "options", [[], ["--answer", "worth"], ["P0007"], ["--json"], ["P0007", "--json"], ["--why", "x"]]
)
def test_without_a_terminal_the_answer_must_be_given(server: FakeServer, lang: str, options: list[str]) -> None:
    """Nothing is requested (the test would fail)."""
    result = run_cli(["point", "rate", *options, "--lang", lang], env=WIDE)
    assert result.exit_code == 2
    if "--json" not in options:
        assert t("errors.cli.point.rate_needs_answer", lang) in result.output
    else:
        assert json.loads(result.output)["error"]["code"] == "cli.point.rate_needs_answer"


def test_one_point_by_its_id(server: FakeServer) -> None:
    point = {"id": "P0007", "title": "Tables", "card_digest": "d7", "ratings": []}
    server.json("GET", server.wpath("/points/P0007"), point)
    route = server.json("POST", server.wpath("/points/P0007/rating"), saved("P0007", "not_worth", not_blind="picked"))
    result = run_cli(["point", "rate", "7", "--answer", "not-worth", "--why", " too\nsmall ", "--known-work", "A", "--lang", "en"], env=WIDE)
    assert result.exit_code == 0, result.output
    expected = {"answer": "not_worth", "digest": "d7", "seen_before": True, "ticket": None, "reason": "too small", "known_work": "A"}
    assert sent(route) == [expected]
    assert t("points.rating.answer.not_worth", "en") in result.output and "Archive it" not in result.output
    result = run_cli(["point", "rate", "P0007", "--answer", "unsure", "--json"])
    assert json.loads(result.output)["point"]["id"] == "P0007" and sent(route)[-1]["reason"] is None

    result = run_cli(["point", "rate", "P0007", "--answer", "worth", "--known-work", "x" * 201, "--lang", "en"], env=WIDE)
    assert result.exit_code == 2 and t("errors.cli.point.rate_too_long", "en", count=201, limit=200) in result.output
    assert len(route.calls) == 2
    server.error("POST", server.wpath("/points/P0007/rating"), "point.rating_changed", 409)
    result = run_cli(["point", "rate", "P0007", "--answer", "worth", "--lang", "en"], env=WIDE)
    assert result.exit_code == 1 and t("errors.cli.point.rate_changed", "en", id="P0007") in result.output


def test_what_is_not_given_stays_with_the_same_answer(server: FakeServer) -> None:
    """Without a terminal, as in one; the words of another answer are not taken over."""
    present = rating("worth", reason="cheap", known_work="Smith 2024")
    server.json("GET", server.wpath("/points/P0007"), {"id": "P0007", "title": "T", "card_digest": "d7", "ratings": [rating("unsure", reason="old"), present]})
    route = server.json("POST", server.wpath("/points/P0007/rating"), saved("P0007", "worth"))
    for options in (["worth"], ["worth", "--known-work", "B"], ["worth", "--why", "fast"], ["worth", "--why", ""], ["unsure"]):
        assert run_cli(["point", "rate", "P0007", "--answer", *options, "--json"]).exit_code == 0
    assert [(b["reason"], b["known_work"]) for b in sent(route)] == [
        ("cheap", "Smith 2024"), ("cheap", "B"), ("fast", "Smith 2024"), (None, "Smith 2024"), (None, None),
    ]  # fmt: skip


@pytest.mark.parametrize("lang", LOCALES)
def test_whether_held_back_words_go_out_is_said(server: FakeServer, lang: str) -> None:
    kept = t("cli.point.not_passed_on", lang, id="P0007")
    new = t("cli.point.new_words_passed_on", lang, id="P0007")

    def rate(before: bool, now: bool, reason: str | None = "a", enabled: bool = True) -> str:
        point = {"id": "P0007", "title": "T", "card_digest": "d7", "ratings": [], "note_withheld": before}
        server.json("GET", server.wpath("/points/P0007"), point)
        server.json("GET", server.wpath("/judgement"), judgement(enabled=enabled))
        server.json("POST", server.wpath("/points/P0007/rating"), saved("P0007", "worth", held=now, reason=reason))
        return run_cli(["point", "rate", "P0007", "--answer", "worth", "--why", "a", "--lang", lang], env=WIDE).output

    assert kept in rate(True, True) and new not in rate(True, True)
    assert new in rate(True, False) and kept not in rate(True, False)
    for silent in (rate(False, False), rate(True, False, reason=None), rate(True, False, enabled=False)):
        assert new not in silent and kept not in silent


def test_changing_an_answer_in_a_terminal(server: FakeServer, terminal: None) -> None:
    """The words of the present answer are offered again for the same answer, not for another one."""
    point = {"id": "P0007", "title": "Tables", "card_digest": "d7", "ratings": [rating("unsure"), rating("worth", reason="cheap")]}
    server.json("GET", server.wpath("/points/P0007"), point)
    route = server.json("POST", server.wpath("/points/P0007/rating"), saved("P0007", "worth"))
    for typed in ("1\n\n\n", "3\n\n\n"):
        result = run_cli(["point", "rate", "P0007", "--lang", "en"], input=typed, env=WIDE)
        assert result.exit_code == 0, result.output
    result = run_cli(["point", "rate", "P0007", "--answer", "worth", "--why", "", "--lang", "en"], input="\n", env=WIDE)
    assert [(b["answer"], b["reason"]) for b in sent(route)] == [("worth", "cheap"), ("unsure", None), ("worth", None)]


@pytest.mark.parametrize("lang", LOCALES)
def test_one_point_is_not_blind_and_says_so_before_the_question(server: FakeServer, terminal: None, lang: str) -> None:
    note, first = t("cli.point.rate.not_blind", lang), t("points.rating.first_blind_stays", lang)
    server.json("POST", server.wpath("/points/P0007/rating"), saved("P0007", "worth", not_blind="picked"))
    for earlier, blind in (([], False), ([rating("unsure", not_blind="picked")], False), ([rating("unsure")], True)):
        server.json("GET", server.wpath("/points/P0007"), {"id": "P0007", "title": "T", "card_digest": "d7", "ratings": earlier})
        out = run_cli(["point", "rate", "P0007", "--lang", lang], input="1\n\n\n", env=WIDE).output
        assert out.index(note) < out.index(t("cli.point.rate.prompt_one", lang)) and (first in out) is blind


# --- what is shown afterwards ----------------------------------------------------------------------


def table(n: int, **fields: Any) -> dict[str, Any]:
    rows = [
        {"checked": True, "conclusion": "recommend", "worth": n, "not_worth": 0, "unsure": 0},
        {"checked": False, "conclusion": "recommend", "worth": 0, "not_worth": 0, "unsure": 0},
    ]
    excluded = {"not_blind": 0, "older_rubric": 0, "other_target": 0}
    return {"target": TARGET, "n": n, "rows": rows if n else [], "excluded": excluded, **fields}


@pytest.mark.parametrize("lang", LOCALES)
def test_ratings_and_table(server: FakeServer, lang: str) -> None:
    rows = [
        {"id": "P0009", "title": "B\x1b[2J", "changed": True, "rating": rating("worth", not_blind="seen", known_work="Smith 2024")},
        {"id": "P0005", "title": "A", "changed": False, "rating": rating("not_worth", reason="too small")},
        {"id": "P0004", "title": "C", "changed": False, "rating": rating("unsure", not_blind="picked")},
    ]

    def show(**view: Any) -> str:
        server.json("GET", server.wpath("/judgement"), judgement(ratings=rows, **view))
        result = run_cli(["point", "judgement", "--lang", lang], env=WIDE)
        assert result.exit_code == 0, result.output
        return result.output

    def text(key: str, **args: Any) -> str:
        return t(f"points.rating.{key}", lang, **args)

    out = show(table=table(1, excluded={"not_blind": 2, "older_rubric": 3, "other_target": 4}))
    assert "\x1b" not in out and out.index("P0009") < out.index("P0005")
    for part in (
        f"{text('answer.worth')} · {text('not_blind.seen')} · {text('changed')}",
        f"{text('answer.not_worth')} · {text('blind')}\n",
        f"{text('answer.unsure')} · {text('not_blind.picked')}\n",
        t("cli.point.judgement.rating_why", lang, text="too small"),
        t("cli.point.judgement.rating_work", lang, text="Smith 2024"),
        text("in_project"),
        text("table.heading", target="CCF-B 会议"),
        text("table.compared", target="CCF-B 会议"),
        text("table.checked"),
        text("table.early"),
        text("table.not_counted", not_blind=2, other_target=4, older_rubric=3),
    ):
        assert part in out, part
    assert TARGET not in out

    out = show(table=table(0, target=None))
    assert text("table.heading_no_target") in out and text("table.compared_no_target") in out
    assert text("table.checked") not in out and text("table.not_counted", not_blind=0, other_target=0, older_rubric=0) not in out
    for n in (0, 1, 29, 30):
        out = show(table=table(n))
        assert text("table.count", count=n) in out and (text("table.few") in out) is (n < 30)
        assert (text("table.first_answer") in out) is (n > 0)

    server.json("GET", server.wpath("/judgement"), judgement())
    out = run_cli(["point", "judgement", "--lang", lang], env=WIDE).output
    assert t("cli.point.judgement.ratings", lang) not in out and text("table.few") not in out


def test_the_date_of_a_rating_is_the_users_day(server: FakeServer, monkeypatch: pytest.MonkeyPatch) -> None:
    """In both places: 20:00 UTC is the next day in China and the same day in California."""
    given = rating("worth", ts="2026-12-31T20:00:00Z")
    server.json("GET", server.wpath("/points/P0007"), {"id": "P0007", "title": "T", "status": "candidate", "ratings": [given]})
    rows = [{"id": "P0007", "title": "T", "changed": False, "rating": given}]
    server.json("GET", server.wpath("/judgement"), judgement(ratings=rows))
    try:
        with monkeypatch.context() as patch:
            for zone, day in (("Asia/Shanghai", "2027-01-01"), ("America/Los_Angeles", "2026-12-31")):
                patch.setenv("TZ", zone)
                time.tzset()
                for command in (["point", "show", "P0007"], ["point", "judgement"]):
                    assert day in run_cli([*command, "--lang", "en"], env=WIDE).output, (zone, command)
    finally:
        time.tzset()


def test_point_show_names_the_present_rating(server: FakeServer) -> None:
    point = {"id": "P0007", "title": "T", "status": "candidate", "note_withheld": True}
    point["ratings"] = [rating("unsure"), rating("not_worth", reason="too small", known_work="Smith 2024")]
    server.json("GET", server.wpath("/points/P0007"), point)
    out = run_cli(["point", "show", "P0007", "--lang", "en"], env=WIDE).output
    assert t("cli.point.rated", "en", date="2027-01-01", answer="Not worth it — too small — Smith 2024") in out
    assert t("cli.point.not_passed_on", "en", id="P0007") in out


@pytest.mark.parametrize("lang", LOCALES)
def test_hint_after_a_followed_exploration(server: FakeServer, lang: str) -> None:
    job = {"id": "J0012", "kind": "explore", "state": "running", "params": {}, "progress": None, "receipt": {"status": "ok"}}
    server.json("GET", server.wpath("/jobs/J0012"), job)
    server.json("GET", server.wpath(""), {"id": server.ws, "last_seq": 7, "counts_by_status": {}})
    end = {"seq": 8, "type": "job.state_changed", "subject": "J0012", "data": {"from": "running", "to": "completed"}}
    frames = sse_frames([{"id": "e", "ts": "2027-01-01T00:00:00Z", "actor": {"kind": "system", "id": "x"}, **end}])
    stream = httpx.Response(200, content=frames, headers={"content-type": "text/event-stream"})
    server.route("GET", server.wpath("/events")).mock(return_value=stream)

    def follow() -> str:
        result = run_cli(["explore", "status", "--job", "J0012", "--follow", "--lang", lang], env=WIDE)
        assert result.exit_code == 0, result.output
        return result.output

    hint = t("cli.explore.rate_hint", lang, count=4)
    server.json("GET", server.wpath("/ratings/next"), todo("P0005", 1, 5))
    out = follow()
    assert out.index(hint) < out.index(t("cli.explore.report_hint", lang, id="J0012"))
    for waiting in (next_rating(job_id="J0012", done=5, size=5), todo("P0005", 1, 5, job="J0013")):
        server.json("GET", server.wpath("/ratings/next"), waiting)
        assert hint not in follow()
    server.error("GET", server.wpath("/ratings/next"), "internal", 500)
    assert t("cli.explore.report_hint", lang, id="J0012") in follow()
