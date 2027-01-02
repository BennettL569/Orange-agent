"""``orange paper new|list|show|values|lint-numbers|cite-check|build|mark`` and ``orange lint-numbers``
against a respx-mocked server, in both interface languages."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from orange_cli import sdk
from orange_cli.testing import FakeServer, make_workspace, run_cli
from orange_core.i18n import t

LOCALES = ["en", "zh-CN"]

PAPER = {
    "id": "W0001",
    "dir": "papers/W0001-neurips",
    "title": "Graph transfer",
    "type": "empirical",
    "paper_language": "en",
    "venue": "venue/neurips",
    "template": "article-en",
    "points": ["P0007"],
    "experiments": [],
    "runs": [],
    "authors": 1,
    "status": "draft",
    "last_build": None,
    "toml": {"authors": [{"name": "Ada Lovelace"}]},
    "files": {"paper.toml": True},
    "ai_use_entries": 0,
    "actions": ["confirm_outline", "cancel", "archive"],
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
        yield fake


def body(route: Any, index: int = -1) -> Any:
    return json.loads(route.calls[index].request.content)


@pytest.mark.parametrize("lang", LOCALES)
def test_new(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/papers"), PAPER, status=201)
    result = run_cli(
        [
            "paper",
            "new",
            "Graph transfer",
            "--type",
            "survey",
            "--venue",
            "venue/neurips",
            "-p",
            "7",
            "-e",
            "1",
            "-r",
            "r3",
            "-a",
            "Ada Lovelace",
            "-k",
            "graphs",
            "--lang",
            lang,
        ]
    )
    assert result.exit_code == 0, result.output
    assert body(route) == {
        "title": "Graph transfer", "type": "survey", "venue": "venue/neurips", "points": ["P0007"], "experiments": ["E0001"],
        "runs": ["R0003"], "authors": [{"name": "Ada Lovelace"}], "keywords": ["graphs"], "prefix": "W",
    }  # fmt: skip
    assert t("cli.paper.created", lang, id="W0001", path="papers/W0001-neurips") in result.output
    assert t("cli.paper.new_hint", lang, id="W0001") in result.output


def test_new_refused_for_an_ai_author(server: FakeServer) -> None:
    server.error(
        "POST", server.wpath("/papers"), "papers.ai_author_forbidden", 422, name="ChatGPT", reason="ai_system"
    )
    result = run_cli(["paper", "new", "T", "-a", "ChatGPT", "--lang", "zh-CN"])
    assert (
        result.exit_code == 1
        and t("errors.papers.ai_author_forbidden", "zh-CN", name="ChatGPT") in result.output
    )


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize(
    ("title", "paper_language", "hint"),
    [
        ("图神经网络的迁移", "en", True),
        ("图神经网络的迁移", "zh-CN", False),
        ("Graph transfer", "en", False),
    ],
)
def test_new_hints_at_a_chinese_title_of_an_english_paper(
    server: FakeServer, lang: str, title: str, paper_language: str, hint: bool
) -> None:
    """The hint comes from the response (the language may come from the project): a Chinese title of an
    English paper is pointed out, a zh-CN paper or an English title is not; the exit code stays 0."""
    server.json(
        "POST", server.wpath("/papers"), {**PAPER, "title": title, "paper_language": paper_language}, status=201
    )
    result = run_cli(["paper", "new", title, "--lang", lang])
    assert result.exit_code == 0, result.output
    expected = t("cli.paper.title_language_hint", lang, path="papers/W0001-neurips")
    assert (expected in result.output) is hint


@pytest.mark.parametrize("lang", LOCALES)
def test_list_and_show(server: FakeServer, lang: str) -> None:
    server.json("GET", server.wpath("/papers"), {"items": [PAPER]})
    result = run_cli(["paper", "list", "--lang", lang])
    assert (
        result.exit_code == 0 and "W0001" in result.output and t("papers.status.draft", lang) in result.output
    )
    server.json("GET", server.wpath("/papers/W0001"), PAPER)
    result = run_cli(["paper", "show", "1", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "Ada Lovelace" in out and t("cli.paper.show.never_built", lang) in out
    assert t("papers.action.confirm_outline", lang) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_show_lists_gates_a_submittable_paper_fails_now(server: FakeServer, lang: str) -> None:
    stale = {
        **PAPER,
        "status": "submittable",
        "failing_gates": [{"gate": "build_outdated"}, {"gate": "undefined_citations", "count": 2}],
    }
    server.json("GET", server.wpath("/papers/W0001"), stale)
    result = run_cli(["paper", "show", "1", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert " ".join(t("cli.paper.show.failing_gates", lang, id="W0001").split()) in out
    assert " ".join(t("papers.gate.build_outdated", lang).split()) in out
    assert " ".join(t("papers.gate.undefined_citations", lang, count=2).split()) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_gates_renders_future_rewrite_date(server: FakeServer, lang: str) -> None:
    paper = {
        **PAPER,
        "status": "built",
        "failing_gates": [{"gate": "ai_text_rewrite_future", "items": ["2099-01-01"]}],
    }
    server.json("GET", server.wpath("/papers/W0001"), paper)
    result = run_cli(["paper", "show", "1", "--lang", lang])
    assert result.exit_code == 0, result.output
    out = " ".join(result.output.split())
    assert "2099-01-01" in out
    assert " ".join(t("papers.gate.ai_text_rewrite_future", lang, items="2099-01-01").split()) in out


@pytest.mark.parametrize("lang", LOCALES)
def test_values(server: FakeServer, lang: str) -> None:
    server.json(
        "POST",
        server.wpath("/papers/W0001/values"),
        {
            "paper": "W0001",
            "file": "papers/W0001/orange-values.tex",
            "values": [
                {"key": "R0003.acc.s3", "text": "0.81", "run": "R0003", "name": "acc", "split": "test"}
            ],
            "runs": ["R0003"],
            "excluded": [{"run": "R0004", "reason": "void"}],
        },
    )
    result = run_cli(["paper", "values", "W1", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert "R0003.acc.s3" in result.output and "0.81" in result.output
    assert (
        t("cli.paper.values.count", lang, count=1, runs=1, path="papers/W0001/orange-values.tex")
        in result.output
    )
    assert t("papers.values.excluded.void", lang, run="R0004") in result.output


@pytest.mark.parametrize("command", [["paper", "lint-numbers"], ["lint-numbers"]])
@pytest.mark.parametrize("lang", LOCALES)
def test_lint_numbers(server: FakeServer, command: list[str], lang: str) -> None:
    report = {
        "ok": False,
        "files": ["papers/W0001/sections/intro.tex"],
        "findings": [
            {
                "file": "papers/W0001/sections/intro.tex",
                "line": 3,
                "column": 9,
                "code": "unsourced_number",
                "number": "93.2",
                "context": "text",
                "suggestion": "R0003.acc",
            },
            {
                "file": "papers/W0001/sections/intro.tex",
                "line": 4,
                "column": 2,
                "code": "unsourced_number",
                "number": "0.99",
                "context": "math",
            },
            {
                "file": "papers/W0001/sections/intro.tex",
                "line": 5,
                "column": 1,
                "code": "unknown_value_key",
                "key": "R9.x",
            },
        ],
        "raw": [{"file": "x", "line": 1, "column": 1, "text": "0.001"}],
        "keys_used": [],
    }
    server.json("POST", server.wpath("/papers/W0001/lint-numbers"), report)
    result = run_cli([*command, "W0001", "--lang", lang])
    assert result.exit_code == 1
    out = " ".join(result.output.split())
    assert "papers/W0001/sections/intro.tex:3:9" in out
    assert t("papers.lint.unsourced_number", lang, number="93.2", context="text") in out
    assert t("papers.lint.suggest_key", lang, key="R0003.acc") in out
    assert " ".join(t("papers.lint.suggest_math", lang).split()) in out
    assert t("papers.lint.unknown_value_key", lang, key="R9.x") in out
    assert (
        t("cli.paper.lint.found", lang, count=3, files=1) in out
        and t("cli.paper.lint.raw", lang, count=1) in out
    )
    server.json(
        "POST",
        server.wpath("/papers/W0001/lint-numbers"),
        {"ok": True, "files": ["a"], "findings": [], "raw": []},
    )
    assert run_cli([*command, "W0001"]).exit_code == 0


def test_cite_check(server: FakeServer) -> None:
    report = {
        "ok": False,
        "errors": 1,
        "warnings": 1,
        "todos": 1,
        "cited": ["a", "b"],
        "bib_keys": ["a"],
        "bib": "papers/W0001/library.bib",
        "findings": [
            {
                "file": "f.tex",
                "line": 1,
                "column": 1,
                "code": "retracted_citekey",
                "severity": "error",
                "citekey": "b",
            },
            {
                "file": "f.tex",
                "line": 2,
                "column": 1,
                "code": "retraction_unknown",
                "severity": "warning",
                "citekey": "a",
            },
            {"file": "f.tex", "line": 3, "column": 1, "code": "todo", "severity": "todo", "token": "\\todo"},
        ],
    }
    server.json("POST", server.wpath("/papers/W0001/cite-check"), report)
    result = run_cli(["paper", "cite-check", "W0001"])
    assert result.exit_code == 1
    assert t("papers.cite.retracted_citekey", "en", key="b") in result.output
    assert t("cli.paper.cite.summary", "en", cited=2, errors=1, warnings=1, todos=1) in result.output
    assert t("cli.paper.cite.bib", "en", count=1, path="papers/W0001/library.bib") in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_build(server: FakeServer, lang: str) -> None:
    ok = {
        "ok": True, "stage": "done", "paper": "W0001", "pdf": "papers/W0001/build/main.pdf", "pages": 3, "duration_ms": 2100,
        "engine": {"kind": "texlive", "version": "pdfTeX 3.14"}, "bibliography": "natbib/plainnat (bibtex)", "errors": [],
        "warnings": [{"severity": "warning", "stage": "compile", "code": "undefined_reference", "key": "fig:x", "file": "a.tex", "line": 3}],
        "todos": 2,
    }  # fmt: skip
    route = server.json("POST", server.wpath("/papers/W0001/build"), ok)
    result = run_cli(["paper", "build", "1", "--engine", "texlive", "--timeout", "60", "--lang", lang])
    assert result.exit_code == 0, result.output
    assert body(route) == {"engine": "texlive", "timeout_s": 60}
    assert (
        t("cli.paper.build.ok", lang, path="papers/W0001/build/main.pdf", pages=3, seconds=2.1)
        in result.output
    )
    assert t("papers.build.undefined_reference", lang, key="fig:x") in result.output
    assert t("cli.paper.build.todos", lang, count=2) in result.output
    failed = {
        "ok": False, "stage": "sanitize", "paper": "W0001", "errors": [
            {"severity": "error", "stage": "sanitize", "code": "forbidden_command", "token": "\\write", "file": "s.tex", "line": 4, "column": 1},
            {"severity": "error", "stage": "sanitize", "code": "template_unsafe_path", "token": "\\input", "detail": "absolute", "file": "template:x/main.tex", "line": 2},
        ], "warnings": [],
    }  # fmt: skip
    server.json("POST", server.wpath("/papers/W0001/build"), failed)
    result = run_cli(["paper", "build", "W0001", "--lang", lang])
    assert result.exit_code == 1
    assert t("cli.paper.build.failed", lang, stage=t("cli.paper.stage.sanitize", lang)) in result.output
    assert (
        "s.tex:4:1" in result.output
        and t("papers.source.forbidden_command", lang, token="\\write") in result.output
    )
    template_line = t(
        "cli.paper.template_issue",
        lang,
        text=t("papers.source.unsafe_path", lang, token="\\input", detail="absolute"),
    )
    assert template_line in " ".join(result.output.split())


FORMAT = {
    "verdict": "no_venue", "state": "not_compared", "venue": None, "limit": None, "own_limit": False, "profile_limit": None,
    "counts": None, "counted": 11, "template": "article-en", "template_name": "General article", "more": 2, "unchecked": [],
    "pages": {"total": 14, "main": 11, "with_references": 12, "text_end": 11, "used": 0.2, "used_percent": 20, "columns": 1},
    "issues": [
        {"code": "too_wide", "kind": "table", "number": "2", "what": "Runtime", "file": "papers/W0001/sections/a.tex", "line": 4, "mm": 14.1},
        {"code": "too_wide", "kind": "table", "inner": True, "mm": 3.0},
        {"code": "too_wide", "kind": "reference", "key": "smith2020", "mm": 2.5},
        {"code": "too_tall", "kind": "page", "page": 3, "mm": 9.0},
        {"code": "small_text", "kind": "figure", "number": "1", "pt": 4.8, "width_mm": 88,
         "chart": {"name": "acc.pdf", "state": "redraw", "width_mm": 88, "papers": ["W0002", "W0004"]}},
        {"code": "small_text", "kind": "figure", "number": "2", "pt": 4.2, "width_mm": 76, "scaled": True,
         "chart": {"name": "scaled.pdf", "state": "scaled", "width_mm": 76}},
        {"code": "small_text", "kind": "figure", "number": "3", "pt": 3.1, "width_mm": 40,
         "chart": {"name": "narrow.pdf", "state": "narrow", "width_mm": 52}},
        {"code": "small_text", "kind": "figure", "number": "6", "pt": 4.1, "width_mm": 70, "scaled": True},
        {"code": "font_not_embedded", "kind": "figure", "number": "4", "font": "Helvetica",
         "chart": {"name": "old.pdf", "state": "redraw"}},
        {"code": "font_not_embedded", "kind": "figure", "number": "5", "font": "Helvetica",
         "chart": {"name": "new.pdf", "state": "changed"}},
        {"code": "low_resolution", "kind": "picture", "key": "figures/a.png, figures/b.png", "page": 2, "dpi": 90},
        {"code": "font_not_embedded", "kind": "document"},
        {"code": "too_wide", "kind": "statement", "mm": 16.4},
    ],
}  # fmt: skip


@pytest.mark.parametrize("lang", LOCALES)
@pytest.mark.parametrize("command", ["build", "show"])
def test_the_format_of_the_last_build(server: FakeServer, lang: str, command: str) -> None:
    def output(view: Any) -> str:
        if command == "build":
            built = {"ok": True, "pdf": "papers/W0001/build/main.pdf", "pages": 14, "duration_ms": 1, "format": view}
            server.json("POST", server.wpath("/papers/W0001/build"), built)
        else:
            server.json("GET", server.wpath("/papers/W0001"), {**PAPER, "files": {}, "actions": [], "format": view})
        result = run_cli(["paper", command, "W0001", "--lang", lang], env={"COLUMNS": "400"})
        assert result.exit_code == 0, result.output
        return result.output

    def what(kind: str, **args: Any) -> str:
        return t(f"papers.format.what.{kind}", lang, **{"number": "none", "words": "none", "key": "none", "page": "none"} | args)

    def issue(code: str, **args: Any) -> str:
        return t(f"papers.format.issue.{code}", lang, **args)

    text = output(FORMAT)
    for line in (
        t("papers.format.no_venue", lang, main=11),
        t("papers.format.page_used", lang, page=11, percent=20),
        t("papers.format.counted", lang, with_references=12, total=14, counts="main_text", uncounted="none"),
        issue("too_wide", what=what("table", number="2", words="Runtime"), mm=14.1) + " (papers/W0001/sections/a.tex:4)",
        issue("too_wide_inside", what=what("table"), mm=3.0),
        issue("too_wide", what=what("reference", key="smith2020"), mm=2.5),
        issue("too_tall", what=what("page", page="3"), mm=9.0),
        issue("small_text_orange", what=what("figure", number="1"), pt=4.8, chart="redraw", drawn=88),
        "orange figure redraw acc.pdf --width 88\n",
        t("papers.format.chart_papers", lang, papers="W0002, W0004"),
        issue("small_text_orange", what=what("figure", number="2"), pt=4.2, chart="scaled", drawn=76),
        issue("small_text_orange", what=what("figure", number="3"), pt=3.1, chart="narrow", drawn=52),
        issue("small_text", what=what("figure", number="6"), pt=4.1, width=70, scaled=True),
        issue("font_not_embedded_orange", what=what("figure", number="4"), font="Helvetica", chart="redraw"),
        "orange figure redraw old.pdf\n",
        issue("font_not_embedded_orange", what=what("figure", number="5"), font="Helvetica", chart="changed"),
        issue("low_resolution", what=what("picture", key="figures/a.png, figures/b.png", page="2"), dpi=90),
        issue("font_not_embedded", what=what("document"), font="?"),
        issue("too_wide", what=what("statement"), mm=16.4),
        t("papers.format.more", lang, count=2),
        t("papers.format.not_checked", lang),
    ):
        assert line in text, line
    assert text.count("orange figure redraw") == 2 and "[width=\\linewidth]" in text and "[width=70mm]" in text
    shown = text[text.index(t("papers.format.no_venue", lang, main=11)) :]
    assert "papers.format." not in shown and "none" not in shown and t("papers.format.clean", lang) not in shown

    pages = {**FORMAT["pages"], "main": 12}
    iclr = {"verdict": "general_template", "venue": {"id": "venue/iclr", "name": "ICLR"}, "limit": 9, "pages": pages}
    text = output(FORMAT | iclr | {"issues": [], "more": 0})
    assert t("papers.format.general_template", lang, main=12, venue="ICLR", limit=9, own=False) in text
    assert t("papers.format.float_after", lang, page=11, main=12) in text and t("papers.format.clean", lang) in text
    text = output(FORMAT | {"pages": {**FORMAT["pages"], "used": None, "used_percent": None}})  # a page break ends the text
    used = t("papers.format.page_used", lang, page=11, percent=77).split("77")[0]
    assert t("papers.format.no_venue", lang, main=11) in text and used not in text
    text = output(FORMAT | {"issues": [], "more": 0, "unchecked": ["figures"]})
    assert t("papers.format.unchecked.figures", lang) in text and t("papers.format.clean", lang) not in text
    uncounted = {"verdict": "not_counted", "pages": {**pages, "main": None, "text_end": None}}
    assert t("papers.format.not_counted", lang, total=14) in output(FORMAT | uncounted)
    old = output({"verdict": "outdated", "venue": None, "limit": None, "template": "article-en"})
    assert t("papers.format.outdated", lang) in old and t("papers.format.not_checked", lang) not in old
    assert t("papers.format.not_checked", lang) not in output(None)


@pytest.mark.parametrize("lang", LOCALES)
def test_the_pages_and_the_limit_in_words(server: FakeServer, lang: str) -> None:
    def output(**view: Any) -> str:
        shown = FORMAT | {"venue": {"id": "venue/iclr", "name": "ICLR"}, "limit": 9, "counts": "main_text", "issues": [], "more": 0} | view
        server.json("GET", server.wpath("/papers/W0001"), {**PAPER, "files": {}, "actions": [], "format": shown})
        result = run_cli(["paper", "show", "W0001", "--lang", lang], env={"COLUMNS": "400"})
        assert result.exit_code == 0 and "papers.format." not in result.output, result.output
        return result.output

    en = lang == "en"
    text = output(verdict="over", state="failed", uncounted=["Ethics", "Reproducibility"])
    assert ("The main text ends on page 11. ICLR allows 9." if en else "正文结束在第 11 页，ICLR 最多 9 页。") in text
    assert ("Not counted: Ethics, Reproducibility, acknowledgements" if en else "不计入：Ethics、Reproducibility、致谢") in text
    text = output(verdict="over", state="failed", text_within=True, pages={**FORMAT["pages"], "text_end": 9})
    late = "The text ends on page 9, but a figure or table of the main text stands on page 11. ICLR allows 9." if en else (
        "正文文字结束在第 9 页，但第 11 页上还有正文的图或表。ICLR 最多 9 页。"
    )  # fmt: skip
    assert late in text and text.count(late[:20]) == 1
    text = output(verdict="within", state="passed", own_limit=True, limit=12, profile_limit=9, counts="with_references", counted=12)
    assert ("Main text and references: 12 pages. Your limit: 12." if en else "正文和参考文献共 12 页，你设定的上限是 12 页。") in text
    assert ("set by you for this paper; the ICLR profile says 9." if en else "你为这篇论文设定；ICLR 画像为 9 页。") in text
    text = output(verdict="template_not_linked", template="ours", template_name="Ours", template_layer="user")
    assert ("the template “Ours” is not marked as the format of ICLR" if en else "模板“Ours”还没有标为 ICLR 的格式") in text
    assert "orange template update ours --venue venue/iclr" in text
    assert 'venues = ["venue/iclr"]' in output(verdict="template_not_linked", template="ours", template_name="Ours", template_layer="project")
    # what the template asks for and Orange leaves empty, and a page head without room for the title
    text = output(open_places=[{"code": "after_first_heading", "items": ["checklist.tex"]}], issues=[{"code": "title_suppressed", "kind": "page", "page": 2}])
    assert ("The sample also has: checklist.tex." if en else "样稿里还有：checklist.tex") in text
    assert "“Title Suppressed Due to Excessive Length”" in text
    text = output(verdict="counts_unknown", counts=None)
    assert ("Main text: 11 pages, 14 with everything; the limit is 9." if en else "正文 11 页，全部共 14 页，上限 9 页。") in text


NAMES = {"setting": "auto", "venue": "ICLR", "blind": True, "case": "omitted_venue", "accepted": False, "outdated": False,
         "acknowledgements_left_out": True}  # fmt: skip
PLACES = [
    {"code": "name_in_text", "file": "papers/W0001/sections/a.tex", "line": 4, "name": "Ada Lovelace", "blocking": True, "accepted": False, "hash": "1",
     "words": "…as Ada Lovelace said…"},
    {"code": "email_in_text", "page": 2, "name": "Ada Lovelace", "blocking": True, "accepted": True, "hash": "2"},
    {"code": "name_in_metadata", "name": "Ada Lovelace", "blocking": True, "accepted": False, "hash": "3"},
    {"code": "name_in_metadata", "file": "results/figures/a.pdf", "name": "Ada Lovelace", "blocking": True, "accepted": False, "hash": "4"},
    {"code": "name_maybe", "file": "papers/W0001/sections/b.tex", "line": 9, "name": "高峰", "count": 1, "blocking": False, "accepted": False, "hash": "5"},
    {"code": "name_alone", "file": "papers/W0001/sections/b.tex", "line": 2, "name": "高峰", "count": 62, "blocking": True, "accepted": True, "hash": "7"},
    {"code": "name_on_page", "page": 5, "name": "Ada Lovelace", "blocking": True, "accepted": True, "hash": "8"},
    {"code": "thanks_printed", "file": "papers/W0001/sections/b.tex", "line": 30, "blocking": False, "accepted": False, "hash": "9"},
    {"code": "link_may_identify", "page": 3, "host": "github.com", "blocking": False, "accepted": False, "hash": "6"},
]


@pytest.mark.parametrize("lang", LOCALES)
def test_author_names_and_where_the_paper_shows_them(server: FakeServer, lang: str) -> None:
    def output(names: dict[str, Any], command: str = "show", **view: Any) -> str:
        names = NAMES | names
        shown = None if view.get("no_build") else FORMAT | {"issues": [], "more": 0, "places": [], "author_names": names} | view
        gates = [{"gate": "names_printed", "items": ["ICLR"]}, {"gate": "not_anonymous", "count": 3}]
        paper = {**PAPER, "files": {}, "actions": [], "author_names": names, "format": shown, "failing_gates": gates}
        server.json("GET", server.wpath("/papers/W0001"), paper)
        result = run_cli(["paper", command, "W0001", "--lang", lang], env={"COLUMNS": "400"})
        assert result.exit_code == 0 and "papers.names." not in result.output and "papers.gate." not in result.output, result.output
        return result.output

    en = lang == "en"
    clean, unsearched = t("papers.names.clean", lang), t("papers.names.not_checked", lang)
    text = output({})
    assert ("Author names: left out (ICLR reviews blind)" if en else "作者署名：未印出（ICLR 匿名评审）") in text
    assert ("The acknowledgements are left out" if en else "致谢也不印出") in text and clean in text and unsearched in text
    assert ("ICLR reviews blind, but the author names are set to be printed" if en else "ICLR 匿名评审，但作者署名设为印出") in text
    assert ("3 places in the paper may show who you are" if en else "论文中有 3 处可能暴露作者身份") in text
    assert "orange paper accept-format W0001 --gate not_anonymous" in text and "--gate names_printed" in text
    text = output({}, places=PLACES, more_places=2)
    for line in (
        "An author’s name is in the text: Ada Lovelace “…as Ada Lovelace said…” (papers/W0001/sections/a.tex:4)" if en else "正文里出现了作者姓名：Ada Lovelace “…as Ada Lovelace said…” (papers/W0001/sections/a.tex:4)",
        "An author’s e-mail address is on page 2 of the PDF: that of Ada Lovelace (accepted)" if en else "PDF 第 2 页出现了作者的邮箱（Ada Lovelace）（已接受）",
        "in the properties of the PDF" if en else "PDF 的属性里有作者姓名",
        "in the properties of this figure: Ada Lovelace (results/figures/a.pdf)" if en else "这个图片文件的属性里有作者姓名：Ada Lovelace (results/figures/a.pdf)",
        "“高峰” here may be" if en else "这里的“高峰”可能是作者姓名，也可能是普通词语 (",
        "“高峰” stands alone here (the first of 62 places): an author’s name" if en else "这里单独出现了“高峰”（共 62 处，这是第一处）：是作者姓名",
        "on page 5 of the PDF: Ada Lovelace. Orange did not find" if en else "PDF 第 5 页里有作者姓名：Ada Lovelace。正文里没有找到",
        "These acknowledgements are printed." if en else "这里的致谢会印出。",
        "A link on page 3 of the PDF may show who you are: github.com" if en else "PDF 第 3 页的链接可能暴露作者身份：github.com",
        t("papers.names.more_places", lang, count=2),
    ):
        assert line in text, line
    assert clean not in text
    assert clean not in output({}, unchecked=["names"])
    text = output({}, unchecked=["authors"])
    assert clean not in text and ("paper.toml lists no authors" if en else "paper.toml 里没有填写作者") in text
    text = output({"case": "printed", "blind": False, "acknowledgements_left_out": False})
    assert ("Author names: printed\n" if en else "作者署名：印出\n") in text and clean not in text and unsearched not in text
    text = output({"case": "hidden", "switches": ["3: %\\conffinal"], "main": "/home/me/t/main.tex", "outdated": True})
    assert "%\\conffinal" in text and "/home/me/t/main.tex" in text and t("papers.names.outdated", lang) in text
    printed = t("papers.names.printed_blind", lang, venue="ICLR")
    assert printed + "\n" in output({"case": "printed_blind"}, "format", no_build=True)
    assert printed + (" (accepted)" if en else "（已接受）") in output({"case": "printed_blind", "accepted": True})


@pytest.mark.parametrize("lang", LOCALES)
def test_a_changed_template_names_the_command_that_tries_it_again(server: FakeServer, lang: str) -> None:
    server.error("POST", server.wpath("/papers/W0001/build"), "papers.template_not_ready", 422, "not ready", template="iclr-2027", reason="changed")
    text = run_cli(["paper", "build", "W0001", "--lang", lang], env={"COLUMNS": "400"}).output
    assert "orange template update iclr-2027 --try" in text and ": changed" not in text and "：changed" not in text
    view = {"verdict": "template_not_ready", "state": "failed", "problem": {"reason": "changed"}, "template": "iclr-2027",
            "template_name": "ICLR 2027", "template_layer": "user"}  # fmt: skip
    for layer, named in (("user", True), ("project", False)):
        server.json("GET", server.wpath("/papers/W0001"), {**PAPER, "files": {}, "actions": [], "format": view | {"template_layer": layer}})
        text = run_cli(["paper", "show", "W0001", "--lang", lang], env={"COLUMNS": "400"}).output
        assert ("orange template update iclr-2027 --try" in text) is named, text


@pytest.mark.parametrize("lang", LOCALES)
def test_a_new_venue_says_what_happens_to_the_names(server: FakeServer, lang: str) -> None:
    paper = {**PAPER, "toml_file_sha256": "a" * 64, "format": None, "author_names": NAMES}
    server.json("GET", server.wpath("/papers/W0001"), paper)
    server.json("GET", server.wpath("/papers:templates"), {"items": []})
    server.json("PUT", server.wpath("/papers/W0001/format"), paper)
    for option, said in ((["--venue", "venue/iclr"], True), (["--short-title", "Short"], False)):
        result = run_cli(["paper", "format", "W0001", *option, "--lang", lang], env={"COLUMNS": "400"})
        assert (t("papers.names.omitted_venue", lang, venue="ICLR") in result.output) is said, result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_names_are_set_and_a_gate_is_accepted(server: FakeServer, lang: str) -> None:
    paper = {**PAPER, "toml_file_sha256": "a" * 64, "revision": 12, "author_names": NAMES,
             "format": FORMAT | {"issues": [], "places": PLACES, "more_places": 3, "author_names": NAMES}}  # fmt: skip
    server.json("GET", server.wpath("/papers/W0001"), paper)
    put = server.json("PUT", server.wpath("/papers/W0001/format"), paper)
    post = server.json("POST", server.wpath("/papers/W0001/format/accept"), paper)
    for value in ("auto", "print", "omit"):
        result = run_cli(["paper", "format", "W0001", "--names", value, "--lang", lang], env={"COLUMNS": "400"})
        assert result.exit_code == 0 and t("papers.names.omitted_venue", lang, venue="ICLR") in result.output
        assert body(put) == {"names": value, "toml_sha256": "a" * 64}
    assert run_cli(["paper", "format", "W0001", "--names", "hide"]).exit_code == 2

    result = run_cli(
        ["paper", "accept-format", "1", "--gate", "not_anonymous", "--reason", "cited as a person", "--lang", lang], env={"COLUMNS": "400"}
    )
    assert result.exit_code == 0, result.output
    assert body(post) == {"gate": "not_anonymous", "reason": "cited as a person", "revision": 12}
    # what was accepted: those that block and were open
    assert "sections/a.tex:4" in result.output and "figures/a.pdf" in result.output and "sections/b.tex" not in result.output
    assert t("cli.paper.accept_format.done", lang, id="W0001") in result.output
    more = t("papers.names.more_places", lang, count=3)
    assert more not in result.output  # behind a hint there are only hints
    paper["format"]["places"] = [place for place in PLACES if place["blocking"]]
    server.json("GET", server.wpath("/papers/W0001"), paper)
    assert more in run_cli(["paper", "accept-format", "1", "--gate", "not_anonymous", "--reason", "x", "--lang", lang]).output
    data = json.loads(run_cli(["--json", "paper", "accept-format", "W0001", "--gate", "names_printed", "--reason", "final"]).stdout)
    assert data["id"] == "W0001" and body(post) == {"gate": "names_printed", "reason": "final"}
    for wrong in (["--gate", "names_printed"], ["--gate", "authors", "--reason", "x"]):
        assert run_cli(["paper", "accept-format", "W0001", *wrong]).exit_code == 2


@pytest.mark.parametrize("lang", LOCALES)
def test_format_shows_and_changes_the_settings(server: FakeServer, lang: str) -> None:
    paper = {**PAPER, "toml_file_sha256": "a" * 64, "page_limit": {"pages": 9, "counts": None, "own": False}, "format": None}
    server.json("GET", server.wpath("/papers/W0001"), paper)
    changed = {**paper, "toml_file_sha256": "b" * 64, "page_limit": {"pages": 10, "counts": "all", "own": True}}
    put = server.json("PUT", server.wpath("/papers/W0001/format"), changed)
    result = run_cli(["paper", "format", "1", "--lang", lang], env={"COLUMNS": "200"})
    assert result.exit_code == 0 and not put.calls
    limit = t("cli.paper.format.limit_profile", lang, limit=9, counts=t("venues.page_count.none", lang))
    assert limit in result.output and t("cli.paper.format.no_build", lang) in result.output
    server.json("GET", server.wpath("/papers/W0001"), {**paper, "format": FORMAT})
    assert t("papers.format.no_venue", lang, main=11) in run_cli(["paper", "format", "W0001", "--lang", lang], env={"COLUMNS": "200"}).output

    result = run_cli(["paper", "format", "W0001", "--page-limit", "10", "--counts", "all", "--lang", lang], env={"COLUMNS": "200"})
    assert result.exit_code == 0, result.output
    assert body(put) == {"page_limit": 10, "page_limit_counts": "all", "toml_sha256": "a" * 64}
    assert t("cli.paper.format.limit_own", lang, limit=10, counts=t("venues.page_count.all", lang)) in result.output
    assert t("cli.paper.format.saved", lang, id="W0001") in result.output
    run_cli(["paper", "format", "W0001", "--page-limit", "none", "--template", "none"])
    assert body(put) == {"page_limit": None, "template": None, "toml_sha256": "a" * 64}
    server.json("GET", server.wpath("/papers/W0001"), {**paper, "toml": {"format": {"short_title": "Graphs"}}})
    assert "Graphs" in run_cli(["paper", "format", "W0001", "--lang", lang], env={"COLUMNS": "200"}).output
    run_cli(["paper", "format", "W0001", "--short-title", "On graphs"])
    assert body(put) == {"short_title": "On graphs", "toml_sha256": "a" * 64}
    run_cli(["paper", "format", "W0001", "--short-title", "none"])
    assert body(put) == {"short_title": None, "toml_sha256": "a" * 64}
    server.json("GET", server.wpath("/papers/W0001"), paper)
    alone = run_cli(["paper", "format", "W0001", "--counts", "all", "--lang", lang], env={"COLUMNS": "200"})
    assert alone.exit_code == 2 and t("errors.cli.paper.format.counts_alone", lang) in alone.output
    for bad in ("0", "1001", "ten", "-3"):
        result = run_cli(["paper", "format", "W0001", f"--page-limit={bad}", "--lang", lang])
        assert result.exit_code == 2 and t("errors.cli.paper.format.bad_limit", lang)[:20] in result.output
    # a venue takes its official template along, when there is one and none is named
    templates = server.json("GET", server.wpath("/papers:templates"), {"items": [{"id": "iclr-2027", "official": True}, {"id": "article-en", "official": False}]})
    run_cli(["paper", "format", "W0001", "--venue", "venue/iclr"])
    assert dict(templates.calls[-1].request.url.params) == {"venue": "venue/iclr", "language": "en"}
    assert body(put) == {"venue": "venue/iclr", "template": "iclr-2027", "toml_sha256": "a" * 64}
    server.json("GET", server.wpath("/papers:templates"), {"items": [{"id": "article-en", "official": False}]})
    run_cli(["paper", "format", "W0001", "--venue", "venue/jcp"])
    assert body(put) == {"venue": "venue/jcp", "toml_sha256": "a" * 64}
    result = run_cli(["paper", "format", "W0001", "--venue", "none", "--json"])
    assert body(put) == {"venue": None, "toml_sha256": "a" * 64}
    assert json.loads(result.output)["page_limit"] == {"pages": 10, "counts": "all", "own": True}
    # the same settings again
    server.json("PUT", server.wpath("/papers/W0001/format"), paper)
    result = run_cli(["paper", "format", "W0001", "--venue", "none", "--lang", lang], env={"COLUMNS": "200"})
    assert t("cli.paper.format.unchanged", lang) in result.output
    assert t("cli.paper.format.saved", lang, id="W0001") not in result.output


@pytest.mark.parametrize("lang", LOCALES)
def test_format_says_first_what_is_broken(server: FakeServer, lang: str) -> None:
    details = {"path": "papers/W0001/paper.toml", "errors": [{"loc": "format.what", "msg": "not known"}]}
    error = {"code": "papers.config_invalid", "message": "cannot read it", "details": details}
    problem = {"reason": "file", "file": "own.sty", "line": 2, "token": "\\special", "code": "forbidden_command"}
    view = {"verdict": "template_invalid", "state": "failed", "template_name": "my-conf", "problem": problem}
    why = "own.sty, line 2: \\special is not allowed in a template" if lang == "en" else "own.sty 第 2 行：模板里不允许使用 \\special"
    server.json("GET", server.wpath("/papers/W0001"), {**PAPER, "toml_error": error, "format": view})
    for command in ("format", "show"):
        text = " ".join(run_cli(["paper", command, "W0001", "--lang", lang], env={"COLUMNS": "200"}).output.split())
        assert t("errors.papers.config_invalid", lang, path="papers/W0001/paper.toml") in text and "format.what: not known" in text
        assert t("cli.paper.format.limit", lang) + " —" not in text
        assert t("papers.format.template_invalid", lang, template="my-conf", detail=why) in text
    view |= {"verdict": "template_language", "detail": "zh-CN", "problem": None}
    server.json("GET", server.wpath("/papers/W0001"), {**PAPER, "format": view})
    text = run_cli(["paper", "format", "W0001", "--lang", lang], env={"COLUMNS": "200"}).output
    assert t("papers.format.template_language", lang, template="my-conf", detail=t("papers.language.zh-CN", lang)) in text


def test_the_format_is_in_the_json_output(server: FakeServer) -> None:
    server.json("GET", server.wpath("/papers/W0001"), {**PAPER, "files": {}, "actions": [], "format": FORMAT})
    result = run_cli(["paper", "show", "W0001", "--json"])
    assert json.loads(result.output)["format"] == FORMAT


def test_build_without_tex(server: FakeServer) -> None:
    server.error(
        "POST",
        server.wpath("/papers/W0001/build"),
        "papers.tex_not_found",
        424,
        tried="texlive, docker, tectonic",
    )
    result = run_cli(["paper", "build", "W0001", "--lang", "zh-CN"])
    assert result.exit_code == 1
    assert t("errors.papers.tex_not_found", "zh-CN", tried="texlive, docker, tectonic") in " ".join(
        result.output.split()
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_mark(server: FakeServer, lang: str) -> None:
    route = server.json("POST", server.wpath("/papers/W0001/mark"), {**PAPER, "status": "outline_confirmed"})
    result = run_cli(["paper", "mark", "W0001", "confirm-outline", "--lang", lang])
    assert result.exit_code == 0 and body(route) == {"action": "confirm_outline"}
    assert (
        t("cli.paper.marked", lang, id="W0001", status=t("papers.status.outline_confirmed", lang))
        in result.output
    )
    details = {
        "status": "draft",
        "action": "mark_submittable",
        "reason": "gates_failed",
        "failing": [{"gate": "lint_numbers", "count": 2}, {"gate": "build"}],
    }
    error = {"error": {"code": "papers.invalid_transition", "message": "not submittable", "details": details}}
    server.router.route(method="POST", path=server.wpath("/papers/W0001/mark")).mock(
        return_value=httpx.Response(409, json=error)
    )
    result = run_cli(["paper", "mark", "W0001", "submittable", "--lang", lang])
    assert result.exit_code == 1
    assert t("cli.paper.gates.title", lang, id="W0001") in result.output
    assert (
        t("papers.gate.lint_numbers", lang, count=2) in result.output
        and t("papers.gate.build", lang) in result.output
    )


@pytest.mark.parametrize("lang", LOCALES)
def test_the_gates_of_the_format_and_what_was_not_compared(server: FakeServer, lang: str) -> None:
    over = {"gate": "pages_over_limit", "count": 12, "limit": 9, "items": ["ICLR"]}
    failing = [
        over | {"counts": "main_text", "own": False}, over | {"counts": "with_references", "own": True},
        {"gate": "format_unchecked"}, {"gate": "format_unchecked", "detail": "names"}, {"gate": "template_missing", "items": ["iclr-2027"]},
        {"gate": "template_invalid", "items": ["iclr-2027"], "detail": "template.toml: unknown key"},
        {"gate": "template_language", "items": ["iclr-2027"], "detail": "zh-CN"},
    ]  # fmt: skip
    details = {"status": "built", "action": "mark_submittable", "reason": "gates_failed", "failing": failing}
    server.router.route(method="POST", path=server.wpath("/papers/W0001/mark")).mock(
        return_value=httpx.Response(409, json={"error": {"code": "papers.invalid_transition", "message": "no", "details": details}})
    )
    text = run_cli(["paper", "mark", "W0001", "submittable", "--lang", lang], env={"COLUMNS": "300"}).output
    en = lang == "en"
    for line in (
        "the main text (with figures and tables) has 12 pages, ICLR allows 9" if en else "正文（含图表）共 12 页，ICLR 最多 9 页",
        "the main text (with figures and tables) and the references have 12 pages, your limit is 9" if en else "正文（含图表）和参考文献共 12 页，你设定的上限是 9 页",
        "the last build is from before the format check" if en else "上次编译时还没有检查版式",
        "the last PDF could not be searched for the author names" if en else "未能在上次的 PDF 中查找作者姓名",
        "the template iclr-2027 is not on this computer" if en else "本机没有模板 iclr-2027",
        "the template iclr-2027 cannot be used: template.toml: unknown key" if en else "模板 iclr-2027 无法使用：template.toml: unknown key",
        "the template iclr-2027 is not made for papers in Simplified Chinese" if en else "模板 iclr-2027 不支持简体中文论文",
    ):
        assert line in text, line
    for state, said in (("not_compared", True), ("passed", False)):
        view = FORMAT | {"state": state}
        server.json("POST", server.wpath("/papers/W0001/mark"), {**PAPER, "status": "submittable", "format": view})
        text = run_cli(["paper", "mark", "W0001", "submittable", "--lang", lang], env={"COLUMNS": "300"}).output
        assert (t("papers.format.no_venue", lang, main=11) in text) is said


def test_help_is_localized() -> None:
    result = run_cli(["paper", "build", "--help", "--lang", "zh-CN"])
    assert result.exit_code == 0
    assert t("cli.help.paper.build", "zh-CN")[:10] in result.output


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_help_keeps_bracketed_text(lang: str) -> None:
    """Catalog help is plain text; Typer's rich help reads Rich markup, which took ``[@key]``,
    ``[review]`` and ``[user@]`` for tags and dropped them ("every  must be a verified library entry")."""
    import re

    def shown(args: list[str]) -> str:
        result = run_cli([*args, "--help", "--lang", lang], env={"COLUMNS": "400"})
        assert result.exit_code == 0, result.output
        return re.sub(r"[\s│]+", " ", result.output)  # the panels wrap and frame long lines

    assert "[@key]" in shown(["paper", "cite-check"])
    assert "[@key]" in shown(["paper"])  # the command list of the group
    assert "[review]" in shown(["paper", "review"])
    assert "[user@]host[:port]" in shown(["compute", "add"])
    assert "\\[" not in shown(["paper", "cite-check"])
