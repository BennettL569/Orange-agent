"""``orange paper review|reviews|accept-review|review-external`` against a respx-mocked server, in both
interface languages (``docs/dev/WRITING.md`` part 3): every output calls the review a pre-submission
self-check; the external review shows the publishers' warning and refuses remote models unless the
user confirms them for the run."""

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

JOB = {
    "id": "J0005",
    "kind": "review",
    "state": "pending",
    "params": {"paper_id": "W0001", "revise": True, "engine": "auto", "timeout_s": 180},
    "progress": None,
    "has_report": False,
}
ROUNDS = {
    "items": [
        {"round": 2, "kind": "pre_submission_self_check", "job_id": "J0005", "blockers": 1, "majors": 0,
         "minors": 2, "open_blockers": ["K1"], "dropped": 1, "hidden_pieces": 2,
         "dir": "papers/W0001/reviews/round-2", "response": False},
        {"round": 1, "kind": "pre_submission_self_check", "job_id": "J0005", "blockers": 0, "majors": 2,
         "minors": 3, "open_blockers": [], "dropped": 1, "hidden_pieces": 0,
         "dir": "papers/W0001/reviews/round-1", "response": True},
    ],
    "last_review": {"round": 2, "open_blockers": ["K1"], "accepted": [], "blockers": 1},
    "review_waived": None,
}  # fmt: skip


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
def test_review_starts_the_job(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/papers/W0001/review"), JOB, status=202)
    result = run_cli(["paper", "review", "1", "--rounds", "1", "--no-revise", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"rounds": 1, "revise": False, "engine": "auto", "timeout_s": 180}
    out = squash(result.output)
    assert squash(t("cli.paper.review.started", lang, id="J0005", paper="W0001")) in out
    assert squash(t("cli.paper.review.self_check_note", lang)) in out


def test_review_refusal_is_localized(server: FakeServer) -> None:
    server.error(
        "POST", server.wpath("/papers/W0001/review"), "papers.review_running", 409, "busy",
        paper="W0001", job_id="J0004",
    )  # fmt: skip
    result = run_cli(["paper", "review", "W1", "--lang", "zh-CN"])
    assert result.exit_code != 0
    assert squash(t("errors.papers.review_running", "zh-CN", paper="W0001", job_id="J0004")) in squash(result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_reviews_lists_the_rounds_and_the_open_blockers(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/papers/W0001/reviews"), ROUNDS)
    result = run_cli(["paper", "reviews", "W1", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = squash(result.output)
    assert squash(t("cli.paper.reviews.title", lang, paper="W0001")) in out
    assert "round-2" in out and "round-1" in out
    assert squash(t("cli.paper.reviews.open_blockers", lang, count=1, items="K1", paper="W0001")) in out


def test_reviews_shows_one_round(server: FakeServer) -> None:
    data = {"round": 1, "markdown": "# Pre-submission self-check of W0001, round 1\n\n- M1", "dir": "papers/W0001/reviews/round-1",
            "response_markdown": "# Response\n\n- **M1** changed"}  # fmt: skip
    route = server.json("GET", server.wpath("/papers/W0001/reviews/latest"), data)
    result = run_cli(["paper", "reviews", "W1", "--round", "latest", "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert route.called and "self-check" in result.output and "M1" in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_accept_review_records_the_reason(server: FakeServer, lang: str) -> None:
    detail = {"id": "W0001", "last_review": {"round": 2, "open_blockers": ["K1"], "accepted": ["K1"]}, "gates": []}
    route = server.json("POST", server.wpath("/papers/W0001/review/accept"), detail)
    result = run_cli(["paper", "accept-review", "W1", "--reason", "template text", "-i", "k1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"reason": "template text", "items": ["K1"]}
    assert squash(t("cli.paper.reviews.accepted_now", lang, items="K1", round=2)) in squash(result.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_review_external_shows_the_warning_and_the_folder(server: FakeServer, tmp_path: Path, lang: str) -> None:
    pdf = tmp_path / "manuscript.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    result_body = {"dir": "/home/me/.orange/reviews/external/xrev_1", "blockers": 1, "majors": 0, "minors": 2,
                   "hidden_text": {"pieces": {"low_contrast": 1}, "characters": {}}, "remote_confirmed": False}  # fmt: skip
    route = server.json("POST", server.wpath("/papers:review-external"), result_body)
    result = run_cli(["paper", "review-external", str(pdf), "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"path": str(pdf.resolve()), "confirm_remote": False}
    out = squash(result.output)
    assert squash(t("papers.review.external.warning", lang))[:40] in out
    assert squash(t("cli.paper.review_external.done", lang, dir=result_body["dir"])) in out
    assert squash(t("cli.paper.review_external.undecodable", lang, count=1, fonts="x"))[:12] not in out


@pytest.mark.parametrize("lang", LOCALES)
def test_review_external_warns_about_text_orange_could_not_decode(server: FakeServer, tmp_path: Path, lang: str) -> None:
    pdf = tmp_path / "manuscript.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    undecodable = [{"font": "Opaque-Identity-H", "reason": "unknown_collection", "glyphs": 7, "pages": [2]},
                   {"font": "Other", "reason": "unmapped_cid", "glyphs": 1, "pages": [3]}]  # fmt: skip
    server.json("POST", server.wpath("/papers:review-external"),
                {"dir": "/tmp/x", "hidden_text": {"pieces": {}, "characters": {}, "undecodable": undecodable}})  # fmt: skip
    result = run_cli(["paper", "review-external", str(pdf), "--lang", lang])
    assert result.exit_code == 0, result.output
    want = t("cli.paper.review_external.undecodable", lang, count=8, fonts="Opaque-Identity-H, Other")
    assert squash(want) in squash(result.output)


def test_review_external_refused_for_remote_models_without_a_tty(server: FakeServer, tmp_path: Path) -> None:
    pdf = tmp_path / "manuscript.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    route = server.error(
        "POST", server.wpath("/papers:review-external"), "papers.external_review_remote", 409, "remote",
        models="anthropic:claude-x-1",
        roles=[{"role": "methods_reviewer", "model": "anthropic:claude-x-1", "locality": "remote"}],
    )  # fmt: skip
    result = run_cli(["paper", "review-external", str(pdf), "--lang", "en"])
    assert result.exit_code == 1
    out = squash(result.output)
    assert "anthropic:claude-x-1" in out and squash(t("cli.paper.review_external.refused_hint", "en")) in out
    assert route.call_count == 1  # asked once, never again without the user's confirmation


@pytest.mark.parametrize("lang", LOCALES)
def test_review_external_into_a_workspace_is_refused_and_said_so(server: FakeServer, tmp_path: Path, lang: str) -> None:
    """A relative ``--out`` resolves against the current folder, usually the project: the server refuses a
    results folder inside a workspace, and the CLI says why (its snapshots would commit the manuscript)."""
    import httpx

    pdf = tmp_path / "manuscript.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    target = Path("my-review").resolve()
    details = {"path": str(target), "workspace": str(target.parent)}
    route = server.route("POST", server.wpath("/papers:review-external")).mock(
        return_value=httpx.Response(409, json={"error": {"code": "papers.external_review_in_workspace",
                                                         "message": "inside", "details": details}})
    )  # fmt: skip
    result = run_cli(["paper", "review-external", str(pdf), "--out", "my-review", "--lang", lang])
    assert result.exit_code != 0 and route.called, result.output
    assert body(route)["out"] == str(target)
    expected = t("errors.papers.external_review_in_workspace", lang, **details)
    assert squash(expected)[:60] in squash(result.output), result.output
    assert not target.exists()


def test_review_external_with_confirmation(server: FakeServer, tmp_path: Path) -> None:
    pdf = tmp_path / "manuscript.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    route = server.json(
        "POST", server.wpath("/papers:review-external"), {"dir": "/tmp/x", "remote_confirmed": True, "hidden_text": {}}
    )
    result = run_cli(["paper", "review-external", str(pdf), "--confirm-remote", "--lang", "en"])
    assert result.exit_code == 0, result.output
    assert json.loads(route.calls[-1].request.content)["confirm_remote"] is True
    assert squash(t("cli.paper.review_external.remote_used", "en")) in squash(result.output)


@pytest.mark.parametrize(
    ("flags", "panel"), [([], None), (["--panel"], True), (["--no-panel"], False)]
)
def test_review_sends_the_panel_switch_only_when_given(server: FakeServer, flags: list[str], panel: bool | None) -> None:
    route = server.json("POST", server.wpath("/papers/W0001/review"), JOB, status=202)
    result = run_cli(["paper", "review", "1", *flags, "-m", "review_panel=a:x,b:y", "--lang", "en"])
    assert result.exit_code == 0, result.output
    sent = body(route)
    assert sent.get("panel") is panel and ("panel" in sent) is (panel is not None)
    assert sent["models"] == {"review_panel": ["a:x", "b:y"]}


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_reviews_names_the_disputed_blockers(server: FakeServer, lang: str) -> None:
    last = {"round": 2, "open_blockers": ["M2", "K1"], "disputed": ["M2"], "accepted": [], "blockers": 2}
    server.json("GET", server.wpath("/papers/W0001/reviews"), {**ROUNDS, "last_review": last})
    result = run_cli(["paper", "reviews", "W1", "--lang", lang])
    assert squash(t("cli.paper.reviews.disputed", lang, items="M2", paper="W0001")) in squash(result.output)


def test_every_panel_role_is_read_as_a_list() -> None:
    from orange_cli.commands.common import PANEL_ROLES
    from orange_core.models.roles import ROLES

    assert PANEL_ROLES == {r.id for r in ROLES.values() if r.needs_panel}


@pytest.mark.parametrize("lang", LOCALES)
def test_review_submittable_advises_reopen_without_raw_reason(server: FakeServer, lang: str) -> None:
    import httpx

    details = {"paper": "W0001", "status": "submittable", "action": "start_review", "reason": "submittable"}
    server.route("POST", server.wpath("/papers/W0001/review")).mock(
        return_value=httpx.Response(
            409,
            json={
                "error": {
                    "code": "papers.invalid_transition",
                    "message": "paper W0001 cannot be reviewed while it is submittable",
                    "details": details,
                }
            },
        )
    )
    res = run_cli(["paper", "review", "W1", "--lang", lang])
    assert res.exit_code == 1
    assert "orange paper mark W0001 reopen" in res.output
    assert "reason:" not in res.output and "not_allowed" not in res.output and "原因：" not in res.output


@pytest.mark.parametrize("lang", LOCALES)
def test_reviews_shows_revised_no_when_response_has_no_revised_section(server: FakeServer, lang: str) -> None:
    """F11: a round with response.json where venue policy stopped every section must show revised: no."""
    rounds = {
        "items": [
            {
                "round": 1,
                "kind": "pre_submission_self_check",
                "job_id": "J0005",
                "blockers": 0,
                "majors": 1,
                "minors": 0,
                "open_blockers": [],
                "dropped": 0,
                "hidden_pieces": 0,
                "dir": "papers/W0001/reviews/round-1",
                "response": True,
                "revised": False,
            },
        ],
        "last_review": {"round": 1, "open_blockers": [], "accepted": [], "blockers": 0},
        "review_waived": None,
    }
    server.json("GET", server.wpath("/papers/W0001/reviews"), rounds)
    result = run_cli(["paper", "reviews", "W1", "--lang", lang], env={"COLUMNS": "300"})
    assert result.exit_code == 0, result.output
    row_line = next(line for line in result.output.splitlines() if "round-1" in line)
    assert t("cli.paper.reviews.revised.no", lang) in row_line
    assert t("cli.paper.reviews.revised.yes", lang) not in row_line
