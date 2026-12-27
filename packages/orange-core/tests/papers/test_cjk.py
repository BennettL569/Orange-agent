"""Chinese (CJK) characters in an English paper: the CJKutf8 preamble is loaded only when needed, a
missing TeX file stops the build before TeX runs, and the message says what to do (no TeX needed)."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path
from typing import Any

import pytest
from orange_core.i18n import t
from orange_core.literature.library import LibraryEntry, work_to_csl
from orange_core.papers import aiuse
from orange_core.papers.build import Prepared, prepare, render_main
from orange_core.papers.cjk import CJK_FALLBACK_FILES, CJK_FILES, CJK_PREAMBLE, template_has_cjk
from orange_core.papers.figures import FigureInputs
from orange_core.papers.model import PaperToml
from orange_core.papers.templates import Template, get_template
from orange_core.papers.values import PaperValue, ValuesResult

from .conftest import work


def _toml(**updates: Any) -> PaperToml:
    data: dict[str, Any] = {
        "id": "W0001",
        "title": "Graph transfer",
        "paper_language": "en",
        "template": "article-en",
        "authors": [{"name": "Ada Lovelace"}],
        "sections": ["introduction"],
    }
    data.update(updates)
    return PaperToml.model_validate(data)


def _prepare(
    folder: Path,
    toml: PaperToml,
    *,
    template: Template,
    library: list[LibraryEntry] | None = None,
    values: ValuesResult | None = None,
    engine: Any = None,
    section_texts: dict[str, str] | None = None,
) -> Prepared:
    """``prepare`` over a paper folder on disk, without an engine (no TeX, no kpsewhich)."""
    paper = folder / "paper"
    (paper / "sections").mkdir(parents=True, exist_ok=True)
    texts = section_texts or {}
    for name in toml.sections:
        rel = f"sections/{name}.tex"
        (paper / rel).write_text(texts.get(name, f"\\section{{{name}}}\nText.\n"), encoding="utf-8")
    return prepare(
        paper_id=toml.id,
        paper_dir=paper,
        rel_dir=f"papers/{toml.id}",
        toml=toml,
        template=template,
        values=values or ValuesResult(),
        library=library or [],
        ai_entries=[],
        ai_policy=None,
        ideation_models=[],
        figures_dir=None,
        figure_inputs=FigureInputs(),
        engine=engine,
    )


def test_a_paper_without_cjk_keeps_its_main_tex() -> None:
    tpl = get_template(None, "article-en")
    toml = PaperToml.model_validate({"id": "W0001", "title": "Graph transfer & molecules", "type": "empirical",
        "paper_language": "en", "template": "article-en", "authors": [{"name": "José Núñez", "affiliation": "Uni"}],
        "keywords": ["graphs"], "sections": ["abstract", "introduction"]})
    disclosure = aiuse.build_disclosure([], language="en", policy=None, ideation_models=[], section_titles={},
        author_statement=None)
    text = render_main(tpl.main_text(), paper_id="W0001", toml=toml, template_id=tpl.id, bib=tpl.spec.bibliography,
        has_citations=True, disclosure=disclosure,
        present=["sections/abstract.tex", "sections/introduction.tex"], pdf_id_seed="seed")
    assert hashlib.sha256(text.encode("utf-8")).hexdigest() == (
        "86d354a0e82422760f8bd7a7977baa9617afca4aa1ffc668cefaac6c0031bbf1"
    )
    cjk = render_main(tpl.main_text(), paper_id="W0001", toml=toml, template_id=tpl.id, bib=tpl.spec.bibliography,
        has_citations=True, disclosure=disclosure,
        present=["sections/abstract.tex", "sections/introduction.tex"], pdf_id_seed="seed", cjk=True)
    assert "CJKutf8" in cjk and cjk.index("CJKutf8") < cjk.index("natbib")
    assert r"\ifmmode\mbox" in cjk and r"\ifmmode\mbox" not in text


def test_template_has_cjk() -> None:
    assert not template_has_cjk("\\doctext % CJK\n")
    assert template_has_cjk(r"\usepackage{xeCJK}")
    assert template_has_cjk(r"\documentclass{ctexart}")
    assert template_has_cjk(r"\usepackage{ctex}")


@pytest.mark.parametrize(
    ("case", "loaded"),
    [
        ("title", True),
        ("author", True),
        ("affiliation", True),
        ("keyword", True),
        ("value_unit", True),
        ("value_unit_unused", False),
        ("section", True),
        ("cited_reference", True),
        ("comment_only", False),
        ("english_accents", False),
        ("zh_cn", False),
        ("template_has_cjk", False),
    ],
)
def test_cjk_support_is_loaded_only_when_needed(tmp_path: Path, case: str, loaded: bool) -> None:
    template = get_template(None, "article-en")
    toml = _toml()
    library: list[LibraryEntry] = []
    values = ValuesResult()
    section_texts: dict[str, str] = {}
    if case == "title":
        toml = _toml(title="图神经网络的迁移")
    elif case == "author":
        toml = _toml(authors=[{"name": "张三"}])
    elif case == "affiliation":
        toml = _toml(authors=[{"name": "Ada Lovelace", "affiliation": "清华大学"}])
    elif case == "keyword":
        toml = _toml(keywords=["图神经网络"])
    elif case in ("value_unit", "value_unit_unused"):
        values.values.append(PaperValue(
            key="R0001.time.s3", value=2, number="2", unit="秒", text="2 秒", run_id="R0001",
            experiment_id="E0001", point_id=None, entry_id="led_1", name="time", split=None, seed=3,
            step=None, ledger_unit=None, source_file="metrics.json", source_line=None,
        ))
        prefix = "" if case == "value_unit" else "% "
        section_texts = {"introduction": prefix + "Time: \\ov{R0001.time.s3}.\n"}
    elif case == "section":
        section_texts = {"introduction": "\\section{Introduction}\n图神经网络的迁移。\n"}
    elif case == "cited_reference":
        zh = work("10.1000/zh", "图神经网络的迁移")
        library = [LibraryEntry(citekey="zhang2024graph", title=zh.title, verified=True, retracted=False,
                                csl=work_to_csl(zh, "zhang2024graph"))]
        section_texts = {"introduction": "\\section{Introduction}\nPrior work [@zhang2024graph].\n"}
    elif case == "comment_only":
        section_texts = {"introduction": "\\section{Introduction}\n% 图神经网络\nEnglish text.\n"}
    elif case == "english_accents":
        toml = _toml(title="Café — “graphs”")
    elif case == "zh_cn":
        template = get_template(None, "article-zh-cn")
        toml = _toml(title="图神经网络的迁移", paper_language="zh-CN", template="article-zh-cn")
    elif case == "template_has_cjk":
        root = tmp_path / "tpl"
        shutil.copytree(template.root, root)
        main = root / template.spec.main
        main.write_text(
            main.read_text(encoding="utf-8").replace("\\begin{document}", "\\usepackage{CJKutf8}\n\\begin{document}"),
            encoding="utf-8",
        )
        template = Template(spec=template.spec, root=root, layer="project")
        toml = _toml(title="图神经网络的迁移")
    prepared = _prepare(
        tmp_path, toml, template=template, library=library, values=values, section_texts=section_texts
    )
    assert prepared.ok, [i.model_dump() for i in prepared.issues]
    # Orange's own CJK block (a template may load CJKutf8 itself; that is not Orange loading it)
    assert (CJK_PREAMBLE in prepared.generated["main.tex"]) is loaded
    if case == "zh_cn":
        assert r"\ifmmode\mbox" in prepared.generated["main.tex"]


@pytest.mark.parametrize("command", ["url", "nolinkurl", "path"])
def test_printed_cjk_url_stops_before_tex(tmp_path: Path, command: str) -> None:
    template = get_template(None, "article-en")
    prepared = _prepare(
        tmp_path, _toml(), template=template,
        section_texts={"introduction": f"See\n\\{command}{{https://example.org/中文}}\n"},
    )
    assert not prepared.ok and prepared.stage == "prepare"
    assert [(i.stage, i.code, i.file, i.line, i.key) for i in prepared.issues if i.severity == "error"] == [
        ("prepare", "missing_character", "papers/W0001/sections/introduction.tex", 2, "中 (U+4E2D)")
    ]


def test_cjk_href_target_is_allowed(tmp_path: Path) -> None:
    prepared = _prepare(
        tmp_path, _toml(), template=get_template(None, "article-en"),
        section_texts={"introduction": r"\href{https://example.org/中文}{x}"},
    )
    assert prepared.ok, [i.model_dump() for i in prepared.issues]


def test_bibliography_encodes_only_non_ascii_url_characters(tmp_path: Path) -> None:
    entries = []
    urls = ["https://example.org/中文", "https://example.org/a%20b?x=1&y=2"]
    for index, url in enumerate(urls):
        key = f"graph{index}"
        item = work_to_csl(work(f"10.1000/{key}", "Graph transfer"), key)
        item["URL"] = url
        entries.append(LibraryEntry(citekey=key, verified=True, retracted=False, csl=item))
    prepared = _prepare(
        tmp_path, _toml(), template=get_template(None, "article-en"), library=entries,
        section_texts={"introduction": "Prior work [@graph0; @graph1].\n"},
    )
    assert prepared.ok, [i.model_dump() for i in prepared.issues]
    bib = prepared.generated["library.bib"]
    assert "https://example.org/%E4%B8%AD%E6%96%87" in bib and urls[1] in bib
    assert [entry.csl["URL"] for entry in entries] == urls


class _Engine:
    """A ``TexEngine`` stand-in: records every ``has_tex_file`` call and refuses the named files."""

    def __init__(self, missing: tuple[str, ...] = ()) -> None:
        self.missing = set(missing)
        self.asked: list[str] = []

    def has(self, program: str) -> bool:
        return True

    def has_tex_file(self, name: str) -> bool:
        self.asked.append(name)
        return name not in self.missing


def test_missing_cjk_files_stop_the_build_before_tex(tmp_path: Path) -> None:
    template = get_template(None, "article-en")
    engine = _Engine(missing=("gbsnu4e.tfm",))
    prepared = _prepare(tmp_path, _toml(title="图神经网络的迁移"), template=template, engine=engine)
    errors = [i for i in prepared.issues if i.severity == "error"]
    assert len(errors) == 1
    issue = errors[0]
    assert issue.code == "cjk_support_missing" and issue.stage == "prepare"
    assert issue.file is not None and issue.file.endswith("paper.toml")
    assert issue.token == "图" and issue.detail is not None and "gbsnu4e.tfm" in issue.detail
    assert prepared.stage == "prepare" and not prepared.ok
    assert "CJKutf8" in prepared.generated["main.tex"]  # still rendered
    # an English paper asks has_tex_file for none of CJK_FILES
    plain = _Engine()
    _prepare(tmp_path / "en", _toml(), template=template, engine=plain)
    assert not set(plain.asked) & set(CJK_FILES)


def test_traditional_font_is_checked_only_when_needed(tmp_path: Path) -> None:
    template = get_template(None, "article-en")
    engine = _Engine(missing=("bsmiu4e.tfm",))
    simple = _prepare(tmp_path, _toml(title="图神经网络"), template=template, engine=engine)
    assert simple.ok and not set(engine.asked) & set(CJK_FALLBACK_FILES)
    traditional = _prepare(tmp_path, _toml(title="臺灣"), template=template, engine=engine)
    assert not traditional.ok and traditional.stage == "prepare"
    assert [(i.code, i.token, i.detail) for i in traditional.issues if i.severity == "error"] == [
        ("cjk_support_missing", "臺", "bsmiu4e.tfm")
    ]
    mixed = _prepare(
        tmp_path, _toml(title="图神经网络"), template=template, engine=engine,
        section_texts={"introduction": "臺灣"},
    )
    issue = next(i for i in mixed.issues if i.code == "cjk_support_missing")
    assert (issue.file, issue.token) == ("papers/W0001/sections/introduction.tex", "臺")
    both = _prepare(
        tmp_path, _toml(title="图與臺灣"), template=template, engine=_Engine(("gbsnu4e.tfm", "bsmiu4e.tfm"))
    )
    issue = next(i for i in both.issues if i.code == "cjk_support_missing")
    assert (issue.token, issue.detail) == ("图", "gbsnu4e.tfm, bsmiu4e.tfm")


@pytest.mark.parametrize("code", ["cjk_support_missing", "missing_character"])
@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_messages_say_what_to_do(code: str, lang: str) -> None:
    text = t(f"papers.build.{code}", lang, key="喆 (U+5586)", token="图", detail="gbsnu4e.tfm")
    assert text != f"papers.build.{code}"
    assert "paper.toml" in text
    if code == "missing_character":
        assert r"\text{" in text and "%E4" in text


def test_place_character_finds_where_the_character_is(tmp_path: Path) -> None:
    """The three branches of ``_place_character``: the section line the log names, the first place in
    what TeX prints (a character or a whole font plane), and keeping what the log gave."""
    from orange_core.papers.build import _place_character
    from orange_core.papers.texlog import LogIssue

    prepared = _prepare(
        tmp_path,
        _toml(title="图神经网络"),
        template=get_template(None, "article-en"),
        section_texts={"introduction": "\\section{Introduction}\n한\nạ\n"},
    )
    assert prepared.ok, [i.model_dump() for i in prepared.issues]
    rel = "papers/W0001"
    sec = f"{rel}/sections/introduction.tex"

    def issue(**kw: Any) -> LogIssue:
        return LogIssue(severity="error", kind="missing_character", message="m", **kw)

    # 1. the log names a section file and a line: keep them, name the character of that line
    assert _place_character(prepared, issue(char="한", file=sec, line=2)) == (sec, 2, "한 (U+D55C)")
    # 2. no location: the first place in what TeX prints — the title in paper.toml (no line)
    assert _place_character(prepared, issue(char="图")) == (f"{rel}/paper.toml", None, "图 (U+56FE)")
    # 2b. a font plane: the first character of that plane — ạ on line 3 of the section
    assert _place_character(prepared, issue(plane=0x1E)) == (sec, 3, "ạ (U+1EA1)")
    # 3. nothing found: keep what the log gave
    assert _place_character(prepared, issue(char="😀", file="x.tex", line=5, key="k")) == ("x.tex", 5, "k")


@pytest.mark.parametrize("lang", ["en", "zh-CN"])
def test_write_report_localizes_the_character_errors(lang: str) -> None:
    """A writing report whose last build failed with a character error holds the localized message,
    not the bare code; every other build code stays as it is."""
    from orange_core.papers.writing_report import render_write_report

    settings = {"locale": lang, "paper_id": "W0001", "sections": []}
    payload = {
        "outcome": "done",
        "builds": [
            {
                "ok": False,
                "stage": "compile",
                "errors": [
                    {"code": "missing_character", "file": "papers/W0001/paper.toml", "key": "喆 (U+5586)"},
                    {"code": "cjk_support_missing", "file": "papers/W0001/paper.toml", "token": "图",
                     "detail": "gbsnu4e.tfm"},
                    {"code": "engine_failed", "detail": "1"},
                ],
            }
        ],
    }
    report = render_write_report(settings, "J0001", payload)
    assert t("papers.build.missing_character", lang, key="喆 (U+5586)") in report
    assert t("papers.build.cjk_support_missing", lang, token="图", detail="gbsnu4e.tfm") in report
    assert "missing_character" not in report and "cjk_support_missing" not in report
    assert "engine_failed" in report  # every other code stays the raw code
