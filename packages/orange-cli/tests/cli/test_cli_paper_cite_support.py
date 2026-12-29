"""``orange paper cite-support`` against a respx-mocked server, in both interface languages
(``docs/dev/WRITING.md`` part 5): estimate, interactive and non-interactive confirmation, ``--yes``,
``--json``, ``--show`` (weak evidence wording in both languages, stale marks), ``--follow``,
``progress`` and job panel rendering (C5, C15)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.commands import common as cli_common
from orange_cli.progress import JobView, render_job_line, render_job_panel
from orange_cli.testing import FakeServer, make_workspace, run_cli, sse_frames
from orange_core.i18n import set_locale, t
from rich.console import Console

LOCALES = ["en", "zh-CN"]

ESTIMATE_TWO = {
    "pairs": 3,
    "calls": 2,
    "cached": 0,
    "skipped": 0,
    "cannot_check": {"no_text": 1},
    "by_basis": {"fulltext": 1, "abstract": 1},
}

ESTIMATE_ZERO = {
    "pairs": 2,
    "calls": 0,
    "cached": 1,
    "skipped": 0,
    "cannot_check": {"no_text": 1},
    "by_basis": {"fulltext": 1, "abstract": 0},
}

JOB = {
    "id": "J0007",
    "kind": "cite_support",
    "state": "pending",
    "params": {"paper_id": "W0001", "refresh": False},
    "progress": None,
    "has_report": False,
}

SAMPLE_REPORT = {
    "schema_version": 1,
    "kind": "citation_support_check",
    "paper_id": "W0001",
    "job_id": "J0007",
    "created_at": "2026-12-01T10:00:00Z",
    "prompt_ref": "citation_reviewer.support@1#deadbeef",
    "counts": {
        "supported": 1,
        "partly_supported": 0,
        "contradicted": 1,
        "not_found": 1,
        "cannot_check": 1,
    },
    "weak": 1,
    "lowered": 1,
    "pairs": 4,
    "skipped": 0,
    "calls": 3,
    "cached": 0,
    "items": [
        {
            "id": "S1",
            "citekey": "alpha2026",
            "title": "Alpha method",
            "file": "sections/01-intro.tex",
            "line": 4,
            "section": "Introduction",
            "sentence": "Alpha reduces latency by half [@alpha2026].",
            "verdict": "contradicted",
            "basis": "fulltext",
            "quote": "Alpha increases latency by 20% under load.",
            "explanation": "The passage reports higher latency.",
            "reason": None,
            "weak_reason": None,
            "proposed_verdict": None,
            "model": "demo:fast",
            "cached": False,
            "key": "a" * 64,
        },
        {
            "id": "S2",
            "citekey": "beta2026",
            "title": "Beta abstract",
            "file": "sections/01-intro.tex",
            "line": 6,
            "section": "Introduction",
            "sentence": "Beta uses a quadratic penalty [@beta2026].",
            "verdict": "not_found",
            "basis": "abstract",
            "quote": "",
            "explanation": "The abstract does not mention a penalty term.",
            "reason": None,
            "weak_reason": "abstract_only",
            "proposed_verdict": None,
            "model": "demo:fast",
            "cached": False,
            "key": "b" * 64,
        },
        {
            "id": "S3",
            "citekey": "gamma2026",
            "title": "Gamma work",
            "file": "sections/02-method.tex",
            "line": 9,
            "section": "Method",
            "sentence": "Gamma scales linearly [@gamma2026].",
            "verdict": "cannot_check",
            "basis": "fulltext",
            "quote": "",
            "explanation": "Model claimed support.",
            "reason": "quote_not_found",
            "weak_reason": None,
            "proposed_verdict": "supported",
            "model": "demo:fast",
            "cached": False,
            "key": "c" * 64,
        },
        {
            "id": "S4",
            "citekey": "delta2026",
            "title": "Delta baseline",
            "file": "sections/02-method.tex",
            "line": 12,
            "section": "Method",
            "sentence": "Delta converges in five steps [@delta2026].",
            "verdict": "supported",
            "basis": "fulltext",
            "quote": "Delta converges within five iterations.",
            "explanation": "Supported by passage P1.",
            "reason": None,
            "weak_reason": None,
            "proposed_verdict": None,
            "model": "demo:fast",
            "cached": False,
            "key": "d" * 64,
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
def test_estimate_prints_caveats_and_starts_nothing(server: FakeServer, lang: str) -> None:
    get_route = server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": None, "markdown": None, "fresh": [], "estimate": ESTIMATE_TWO},
    )
    post_route = server.json("POST", server.wpath("/papers/W0001/cite-support"), JOB, status=202)
    result = run_cli(["paper", "cite-support", "1", "--estimate", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert get_route.called and not post_route.called
    out = squash(result.output)
    expected = squash(
        t(
            "cli.paper.cite_support.estimate",
            lang,
            paper="W0001",
            pairs=3,
            calls=2,
            cached=0,
            cannot_check=1,
            skipped=0,
        )
    )
    assert expected in out
    if lang == "en":
        assert "model calls" in out and "repeated once" in out and "embedding model" in out
    else:
        assert "模型调用" in out and "重试一次" in out and "嵌入模型" in out

    # --estimate --json returns the estimate object and starts nothing
    res_json = run_cli(["--json", "paper", "cite-support", "W1", "--estimate"])
    assert res_json.exit_code == 0, res_json.output
    assert json.loads(res_json.output) == ESTIMATE_TWO
    assert not post_route.called


def test_default_noninteractive_and_json_require_yes(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": None, "markdown": None, "fresh": [], "estimate": ESTIMATE_TWO},
    )
    post_route = server.json("POST", server.wpath("/papers/W0001/cite-support"), JOB, status=202)
    monkeypatch.setattr(cli_common, "is_interactive", lambda: False)

    res = run_cli(["paper", "cite-support", "W1", "--lang", "en"])
    assert res.exit_code != 0
    assert "--yes" in res.output
    assert not post_route.called

    res_zh = run_cli(["paper", "cite-support", "W1", "--lang", "zh-CN"])
    assert res_zh.exit_code != 0
    assert "--yes" in res_zh.output
    assert not post_route.called

    # --json without --yes also refuses even if interactive
    monkeypatch.setattr(cli_common, "is_interactive", lambda: True)
    res_json = run_cli(["--json", "paper", "cite-support", "W1"])
    assert res_json.exit_code != 0
    err = json.loads(res_json.output)["error"]
    assert err["code"] == "cli.paper.cite_support.confirm_required"
    assert "--yes" in err["message"]
    assert not post_route.called


def test_default_interactive_prompt_decline_and_confirm(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": None, "markdown": None, "fresh": [], "estimate": ESTIMATE_TWO},
    )
    post_route = server.json("POST", server.wpath("/papers/W0001/cite-support"), JOB, status=202)
    monkeypatch.setattr(cli_common, "is_interactive", lambda: True)

    declined = run_cli(["paper", "cite-support", "W1", "--lang", "en"], input="n\n")
    assert declined.exit_code == 1
    assert not post_route.called

    confirmed = run_cli(["paper", "cite-support", "W1", "--lang", "en"], input="y\n")
    assert confirmed.exit_code == 0, confirmed.output
    assert post_route.call_count == 1
    assert body(post_route) == {"refresh": False}
    assert squash(t("cli.paper.cite_support.started", "en", id="J0007", paper="W0001")) in squash(
        confirmed.output
    )


def test_yes_and_options_and_zero_calls_skip_prompt(
    server: FakeServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    get_route = server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": None, "markdown": None, "fresh": [], "estimate": ESTIMATE_TWO},
    )
    post_route = server.json("POST", server.wpath("/papers/W0001/cite-support"), JOB, status=202)
    monkeypatch.setattr(cli_common, "is_interactive", lambda: False)

    res = run_cli(
        [
            "--json",
            "paper",
            "cite-support",
            "W1",
            "--yes",
            "--refresh",
            "--budget",
            "2.5",
            "--model",
            "citation_reviewer=demo:fast",
        ]
    )
    assert res.exit_code == 0, res.output
    assert get_route.calls[-1].request.url.params.get("refresh") == "true"
    assert body(post_route) == {
        "budget": 2.5,
        "models": {"citation_reviewer": "demo:fast"},
        "refresh": True,
    }
    assert json.loads(res.output)["id"] == "J0007"

    # With calls == 0, no question is needed (even non-interactive & --json without --yes)
    server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": None, "markdown": None, "fresh": [], "estimate": ESTIMATE_ZERO},
    )
    res_zero = run_cli(["--json", "paper", "cite-support", "W1"])
    assert res_zero.exit_code == 0, res_zero.output
    assert post_route.call_count == 2


@pytest.mark.parametrize("lang", LOCALES)
def test_show_without_and_with_report_including_weak_and_stale(server: FakeServer, lang: str) -> None:
    server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": None, "markdown": None, "fresh": [], "estimate": ESTIMATE_TWO},
    )
    empty = run_cli(["paper", "cite-support", "W1", "--show", "--lang", lang])
    assert empty.exit_code == 0, empty.output
    assert squash(t("cli.paper.cite_support.none", lang, paper="W0001")) in squash(empty.output)

    # Report with S1 fresh, S2 weak abstract_only (stale), S3 lowered (fresh), S4 supported (fresh)
    payload = {
        "report": SAMPLE_REPORT,
        "markdown": "# Citation support check of W0001\n",
        "fresh": ["S1", "S3", "S4"],
        "estimate": ESTIMATE_ZERO,
    }
    server.json("GET", server.wpath("/papers/W0001/cite-support"), payload)
    res = run_cli(["paper", "cite-support", "W1", "--show", "--lang", lang])
    assert res.exit_code == 0, res.output
    out = squash(res.output)
    assert squash(t("papers.cite_support.md.notice", lang))[:40] in out
    assert squash(t("papers.cite_support.weak.abstract_only", lang)) in out
    assert squash(t("papers.cite_support.reason.quote_not_found", lang)) in out
    # S2 is not in fresh -> stale mark shown
    stale_head = t(
        "cli.paper.cite_support.item_head_stale",
        lang,
        id="S2",
        citekey="beta2026",
        verdict=t("papers.cite_support.verdict.not_found", lang),
        where="sections/01-intro.tex:6",
        basis=t("papers.cite_support.basis.abstract", lang),
    )
    assert squash(stale_head) in out

    # an item without a key (nothing was sent) is not called changed, fresh or not
    keyless = {**SAMPLE_REPORT["items"][1], "key": None, "verdict": "cannot_check", "reason": "no_text"}
    report = {**SAMPLE_REPORT, "items": [keyless]}
    server.json("GET", server.wpath("/papers/W0001/cite-support"), {**payload, "report": report, "fresh": []})
    plain = run_cli(["paper", "cite-support", "W1", "--show", "--lang", lang])
    marker = t("cli.paper.cite_support.item_head_stale", lang, id="", citekey="", verdict="", where="", basis="")
    assert squash(marker).split()[-1] not in squash(plain.output)
    server.json("GET", server.wpath("/papers/W0001/cite-support"), payload)

    # --show --json returns full payload
    res_json = run_cli(["--json", "paper", "cite-support", "W1", "--show"])
    assert res_json.exit_code == 0, res_json.output
    assert json.loads(res_json.output)["report"]["job_id"] == "J0007"


@pytest.mark.parametrize("lang", LOCALES)
def test_follow_and_progress_show_pairs_done_and_total(server: FakeServer, lang: str) -> None:
    server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": None, "markdown": None, "fresh": [], "estimate": ESTIMATE_TWO},
    )
    server.json("POST", server.wpath("/papers/W0001/cite-support"), JOB, status=202)
    server.json("GET", server.wpath(""), {"id": server.ws, "last_seq": 5})
    frames = sse_frames(
        [
            {
                "seq": 6,
                "type": "job.progress",
                "subject": "J0007",
                "data": {
                    "progress": {
                        "phase": "checking_support",
                        "paper_id": "W0001",
                        "pairs_total": 5,
                        "pairs_done": 3,
                        "agents": [
                            {
                                "role": "citation_reviewer",
                                "activity_key": "checking_cite_support",
                                "args": {"done": 3, "total": 5},
                            }
                        ],
                    }
                },
            },
            {
                "seq": 7,
                "type": "job.state_changed",
                "subject": "J0007",
                "data": {"from": "running", "to": "completed"},
            },
        ]
    )
    server.route("GET", server.wpath("/events")).mock(
        return_value=httpx.Response(200, headers={"content-type": "text/event-stream"}, content=frames)
    )
    res = run_cli(["paper", "cite-support", "W1", "--yes", "--follow", "--lang", lang])
    assert res.exit_code == 0, res.output
    out = squash(res.output)
    assert squash(t("cli.paper.cite_support.pairs_value", lang, done=3, total=5)) in out

    # render_job_panel & render_job_line directly for cite_support
    set_locale(lang)
    view = JobView.from_job(
        {
            **JOB,
            "state": "running",
            "progress": {"phase": "checking_support", "paper_id": "W0001", "pairs_done": 2, "pairs_total": 7},
        }
    )
    buf = Console(record=True, width=120)
    buf.print(render_job_panel(view))
    panel_text = squash(buf.export_text())
    assert squash(t("cli.job.kind.cite_support", lang)) in panel_text
    assert squash(t("cli.paper.cite_support.pairs_value", lang, done=2, total=7)) in panel_text
    assert squash(t("cli.paper.cite_support.pairs_value", lang, done=2, total=7)) in squash(render_job_line(view))

    # orange paper progress finds cite_support jobs via _latest_write_job
    done_job = {
        **JOB,
        "state": "completed",
        "created_at": "2026-12-01T10:00:00Z",
        "progress": {"phase": "done", "paper_id": "W0001", "pairs_done": 5, "pairs_total": 5},
    }

    def jobs_handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("kind") == "cite_support":
            return httpx.Response(200, json={"items": [done_job]})
        return httpx.Response(200, json={"items": []})

    server.route("GET", server.wpath("/jobs")).mock(side_effect=jobs_handler)
    prog = run_cli(["paper", "progress", "W1", "--lang", lang])
    assert prog.exit_code == 0, prog.output
    assert "J0007" in prog.output
    assert squash(t("cli.paper.cite_support.pairs_value", lang, done=5, total=5)) in squash(prog.output)


@pytest.mark.parametrize("lang", LOCALES)
def test_confirm_prompt_names_planned_calls_and_retry_without_upper_bound(lang: str) -> None:
    text = t("cli.paper.cite_support.confirm", lang, calls=3)
    assert "up to" not in text.lower()
    assert "最多" not in text
    assert "3" in text


def test_progress_prefers_running_write_job_over_newer_completed_cite_support_job(server: FakeServer) -> None:
    write_job = {
        "id": "J0005",
        "kind": "write",
        "state": "running",
        "created_at": "2026-12-01T09:00:00Z",
        "params": {"paper_id": "W0001"},
        "progress": {"phase": "drafting", "paper_id": "W0001", "sections_done": 1, "sections_total": 4},
        "has_report": False,
    }
    newer_cs_done = {
        **JOB,
        "id": "J0008",
        "state": "completed",
        "created_at": "2026-12-01T11:00:00Z",
        "progress": {"phase": "done", "paper_id": "W0001", "pairs_done": 4, "pairs_total": 4},
        "has_report": True,
    }

    def jobs_handler(request: httpx.Request) -> httpx.Response:
        kind = request.url.params.get("kind")
        if kind == "write":
            return httpx.Response(200, json={"items": [write_job]})
        if kind == "cite_support":
            return httpx.Response(200, json={"items": [newer_cs_done]})
        return httpx.Response(200, json={"items": []})

    server.route("GET", server.wpath("/jobs")).mock(side_effect=jobs_handler)
    res = run_cli(["--json", "paper", "progress", "W1"])
    assert res.exit_code == 0, res.output
    assert json.loads(res.output)["id"] == "J0005"


@pytest.mark.parametrize("lang", LOCALES)
def test_show_omits_empty_quote_and_explanation(server: FakeServer, lang: str) -> None:
    empty_item = {
        **SAMPLE_REPORT["items"][1],
        "id": "S1",
        "quote": "",
        "explanation": "",
        "verdict": "cannot_check",
        "reason": "no_text",
        "weak_reason": None,
        "key": None,
    }
    report = {**SAMPLE_REPORT, "items": [empty_item], "pairs": 1}
    server.json(
        "GET",
        server.wpath("/papers/W0001/cite-support"),
        {"report": report, "markdown": "# Report\n", "fresh": [], "estimate": ESTIMATE_ZERO},
    )
    res = run_cli(["paper", "cite-support", "W1", "--show", "--lang", lang])
    assert res.exit_code == 0, res.output
    assert "> —" not in res.output
    expl_label = t("papers.cite_support.md.explanation", lang)
    assert f"{expl_label}: —" not in res.output


@pytest.mark.parametrize("lang", LOCALES)
def test_show_with_unreadable_source_displays_report_and_note_without_stale_marks(
    server: FakeServer, lang: str
) -> None:
    payload = {
        "report": SAMPLE_REPORT,
        "markdown": "# Citation support check of W0001\n",
        "fresh": None,
        "estimate": None,
        "source_error": {
            "code": "papers.source_unreadable",
            "message": "sections/introduction.tex of paper W0001 cannot be read (not_utf8)",
            "details": {"file": "sections/introduction.tex", "reason": "not_utf8", "paper": "W0001"},
        },
    }
    server.json("GET", server.wpath("/papers/W0001/cite-support"), payload)
    res = run_cli(["paper", "cite-support", "W1", "--show", "--lang", lang])
    assert res.exit_code == 0, res.output
    out = squash(res.output)
    assert "alpha2026" in out
    assert squash(t("cli.paper.cite_support.source_unreadable_note", lang)) in out
    marker = t("cli.paper.cite_support.item_head_stale", lang, id="", citekey="", verdict="", where="", basis="")
    assert squash(marker).split()[-1] not in out

    # --estimate refuses with papers.source_unreadable when source is unreadable
    est_res = run_cli(["--json", "paper", "cite-support", "W1", "--estimate", "--lang", lang])
    assert est_res.exit_code != 0
    assert json.loads(est_res.output)["error"]["code"] == "papers.source_unreadable"

