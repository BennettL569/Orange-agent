"""AI-use disclosure (placement per venue policy, paper language) and paper templates (layers, markers,
bibliography fallbacks, main.tex rendering)."""

from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

import pytest
from orange_core.papers import TemplateInvalid, TemplateNotFound
from orange_core.papers.aiuse import AiUseEntry, append_entry, build_disclosure, read_entries
from orange_core.papers.build import render_main
from orange_core.papers.model import PaperToml
from orange_core.papers.templates import (
    choose_bibliography,
    default_template_id,
    get_template,
    list_templates,
)
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.schema import AiPolicy
from orange_core.workspace import Workspace


def entry(
    target: str, ref: str, model: str = "anthropic:claude-x", action: str = "generated", **kw: Any
) -> AiUseEntry:
    return AiUseEntry(
        id=f"aiu_{ref}", target=target, ref=ref, model=model, date=date(2026, 11, 29), action=action, **kw
    )  # type: ignore[arg-type]


def test_ledger_file_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "ai-use.jsonl"
    path.write_text('{"broken": tru', encoding="utf-8")  # a crashed writer left half a line
    append_entry(path, entry("section", "sections/intro.tex"))
    append_entry(path, entry("code", "analysis/plot.py", action="revised"))
    assert [e.ref for e in read_entries(path)] == ["sections/intro.tex", "analysis/plot.py"]


def test_disclosure_text_and_placement() -> None:
    policy = AiPolicy(
        summary="x", disclosure_required=True, disclosure_placement=["acknowledgements", "cover_letter"]
    )
    entries = [
        entry("section", "sections/introduction.tex"),
        entry("section", "sections/method.tex", action="revised"),
        entry("figure", "figures/acc.pdf", model="openai:gpt-5", script="plot.py"),
    ]
    d = build_disclosure(
        entries,
        language="en",
        policy=policy,
        ideation_models=["deepseek:v3"],
        section_titles={"introduction": "Introduction", "method": "Method"},
    )
    assert d.include and d.recorded and d.in_paper == ["acknowledgements"] and d.outside == ["cover_letter"]
    assert d.text.startswith(
        "The authors used anthropic:claude-x to draft the section “Introduction” and revise the section “Method”. "
        "The authors used openai:gpt-5 to draft the plotting code of the figure acc.pdf. "
        "The research ideas this paper builds on were explored and assessed with deepseek:v3."
    )
    assert (
        "are not authors" in d.text
        and "No figure was created or altered with a generative AI model" in d.text
    )
    assert "\\newcommand*\\orangedisclosuretext{The authors used" in d.tex
    zh = build_disclosure(entries[:1], language="zh-CN", policy=None, section_titles={"introduction": "引言"})
    assert zh.text.startswith("作者使用 anthropic:claude-x 起草“引言”一节。") and zh.in_paper == [
        "dedicated_section"
    ]
    assert "生成式 AI 工具不是本文的作者。" in zh.text


def test_disclosure_when_nothing_was_recorded() -> None:
    """Orange knows only its own ledger: it never asserts that no tool was used (a \\todo asks the
    authors), and the authors' own statement from paper.toml is used as written."""
    policy = AiPolicy(summary="x", disclosure_required=True)
    required = build_disclosure([], language="en", policy=policy)
    assert required.include and not required.recorded and required.needs_statement
    assert "did not use" not in required.text and "[disclosure] statement" in required.text
    assert "\\newcommand*\\orangedisclosuretext{\\todo{Orange recorded no use" in required.tex
    zh = build_disclosure([], language="zh-CN", policy=policy)
    assert zh.needs_statement and "没有使用" not in zh.text and "\\todo{" in zh.tex
    own = build_disclosure(
        [], language="en", policy=policy, author_statement="  We used a spell checker\nonly; 100% {ours}. "
    )
    assert own.include and not own.needs_statement
    assert own.text == "We used a spell checker only; 100% {ours}."
    assert "\\orangedisclosuretext{We used a spell checker only; 100\\% \\{ours\\}.}" in own.tex
    recorded = build_disclosure(
        [entry("section", "sections/introduction.tex")],
        language="en",
        policy=policy,
        author_statement="Also X.",
    )
    assert recorded.text.endswith("Also X.") and recorded.text.startswith("The authors used")
    optional = build_disclosure([], language="en", policy=AiPolicy(summary="x", disclosure_required=False))
    assert (
        not optional.include and optional.text == "" and "\\newcommand*\\orangedisclosure{}" in optional.tex
    )
    unknown = build_disclosure([], language="en", policy=None)
    assert not unknown.include


def test_venue_profiles_carry_placements(workspace: Workspace) -> None:
    registry = VenueRegistry.for_workspace(workspace)
    placements = {
        vid: [p.value for p in registry.get(vid).ai_policy.disclosure_placement]
        for vid in ("venue/iclr", "venue/jcp", "venue/neurips")
    }
    assert placements == {
        "venue/iclr": ["dedicated_section", "submission_form"],
        "venue/jcp": ["dedicated_section"],
        "venue/neurips": ["methods"],
    }


def test_builtin_templates(workspace: Workspace) -> None:
    ids = {t.id: t for t in list_templates(workspace)}
    assert {"article-en", "article-zh-cn"} <= set(ids)
    en, zh = ids["article-en"], ids["article-zh-cn"]
    assert (en.spec.engine, en.spec.languages, en.spec.license, en.layer) == (
        "pdflatex",
        ["en"],
        "Apache-2.0",
        "builtin",
    )
    assert (zh.spec.engine, zh.spec.languages, zh.spec.bibliography.style) == (
        "xelatex",
        ["zh-CN"],
        "gb7714-2015",
    )
    assert [f.package for f in zh.spec.fallbacks] == ["gbt7714", "natbib"]
    assert (
        default_template_id("zh-CN") == "article-zh-cn"
        and default_template_id("en", "https://x.org/style.zip") == "article-en"
    )
    assert default_template_id("en", "article-en") == "article-en"
    with pytest.raises(TemplateNotFound):
        get_template(workspace, "../etc")


def test_bibliography_fallbacks(workspace: Workspace) -> None:
    zh = get_template(workspace, "article-zh-cn").spec
    assert choose_bibliography(zh, lambda name: True) == (zh.bibliography, False)
    cfg, fallback = choose_bibliography(zh, lambda name: name != "gb7714-2015.bbx")
    assert fallback and cfg.package == "gbt7714"
    cfg, fallback = choose_bibliography(zh, lambda name: True, lambda backend: backend != "biber")
    assert fallback and cfg.package == "gbt7714"  # biber that does not run
    cfg, fallback = choose_bibliography(zh, lambda name: False)
    assert fallback and cfg.style == "unsrtnat"


def test_project_templates_win_and_are_checked(workspace: Workspace) -> None:
    folder = workspace.paths.dot_orange / "templates" / "article-en"
    folder.mkdir(parents=True)
    (folder / "template.toml").write_text(
        'id = "article-en"\nengine = "pdflatex"\nlanguages = ["en"]\n'
        '[bibliography]\nbackend = "bibtex"\npackage = "natbib"\nstyle = "plainnat"\ncite_command = "\\\\citep"\n',
        encoding="utf-8",
    )
    (folder / "main.tex").write_text("\\documentclass{article} no markers", encoding="utf-8")
    tpl = get_template(workspace, "article-en")
    assert tpl.layer == "project"
    with pytest.raises(TemplateInvalid) as info:
        tpl.main_text()
    assert info.value.details["reason"] == "markers"
    bad = workspace.paths.dot_orange / "templates" / "broken"
    bad.mkdir()
    (bad / "template.toml").write_text('id = "other"\nengine = "pdflatex"\n', encoding="utf-8")
    assert "broken" not in {t.id for t in list_templates(workspace)}  # skipped, not fatal
    with pytest.raises(TemplateInvalid):
        get_template(workspace, "broken")


def test_render_main(workspace: Workspace) -> None:
    tpl = get_template(workspace, "article-en")
    toml = PaperToml(
        id="W0001",
        title="A & B: 100% {safe}",
        authors=[
            {"name": "Ada Lovelace", "affiliation": "Engines_Ltd", "corresponding": True},
            {"name": "Grace Hopper"},
        ],
        keywords=["graphs", "transfer"],
        sections=["abstract", "introduction", "acknowledgements"],
        appendix=["proofs"],
    )
    disclosure = build_disclosure(
        [entry("section", "sections/introduction.tex")],
        language="en",
        policy=AiPolicy(summary="x", disclosure_placement=["acknowledgements"]),
    )
    text = render_main(
        tpl.main_text(),
        paper_id="W0001",
        toml=toml,
        template_id=tpl.id,
        bib=tpl.spec.bibliography,
        has_citations=True,
        disclosure=disclosure,
        present=[
            "sections/abstract.tex",
            "sections/introduction.tex",
            "sections/acknowledgements.tex",
            "sections/proofs.tex",
        ],
    )
    assert "@@ORANGE" not in text
    assert "\\title{A \\& B: 100\\% \\{safe\\}}" in text
    assert (
        "Ada Lovelace\\thanks{Corresponding author.}\\\\ {\\small Engines\\_Ltd} \\and Grace Hopper" in text
    )
    assert "\\begin{abstract}\n\\input{sections/abstract}\n\\end{abstract}" in text
    assert "\\noindent\\textbf{Keywords:} graphs, transfer" in text
    assert "\\section*{Acknowledgements}\n\\input{sections/acknowledgements}\n\\orangedisclosure" in text
    assert text.index("\\orangedisclosure") < text.index("\\bibliography{library}") < text.index("\\appendix")
    assert "\\usepackage[round]{natbib}" in text and text.index("natbib") < text.index("hyperref")
    no_cites = render_main(
        tpl.main_text(),
        paper_id="W0001",
        toml=toml,
        template_id=tpl.id,
        bib=tpl.spec.bibliography,
        has_citations=False,
        disclosure=disclosure,
        present=[],
    )
    assert "natbib" not in no_cites and "\\bibliography" not in no_cites


def test_main_tex_fixes_the_pdf_id(workspace: Workspace) -> None:
    """``main.tex`` gives the PDF a trailer ``/ID`` from the sources' fingerprint and its own text, in
    pdfTeX, LuaTeX and XeTeX: the same sources the same ``/ID``, other sources another one."""
    import re

    from orange_core.papers.build import pdf_id_tex

    tpl = get_template(workspace, "article-en")
    toml = PaperToml(id="W0001", title="T", authors=[{"name": "Ada Lovelace"}], sections=["introduction"])
    disclosure = build_disclosure([], language="en", policy=None)

    def main(seed: str, title: str = "T") -> str:
        return render_main(
            tpl.main_text(), paper_id="W0001", toml=toml.model_copy(update={"title": title}),
            template_id=tpl.id, bib=tpl.spec.bibliography, has_citations=False, disclosure=disclosure,
            present=["sections/introduction.tex"], pdf_id_seed=seed,
        )  # fmt: skip

    def pdf_id(text: str) -> str:
        found = set(re.findall(r"<([0-9a-f]{32})>", text))
        found |= set(re.findall(r"\\pdftrailerid\{([0-9a-f]{32})\}", text))
        assert len(found) == 1, found
        return found.pop()

    text = main("a" * 64)
    assert "@@ORANGE" not in text
    assert "\\pdftrailerid{" in text and "\\pdfvariable trailerid{" in text
    assert "\\AddToHook{shipout/firstpage}{\\special{pdf:trailerid [" in text  # XeTeX: on the first page
    assert pdf_id_tex(pdf_id(text)) in text
    assert text.index("trailerid") < text.index("hyperref") < text.index("\\begin{document}")
    assert main("a" * 64) == text  # pure: the same inputs, the same main.tex
    assert pdf_id(main("b" * 64)) != pdf_id(text)  # other sources (main.tex only \\inputs them)
    assert pdf_id(main("a" * 64, title="Another title")) != pdf_id(text)  # another main.tex
    with pytest.raises(ValueError):
        pdf_id_tex("}\\input{/etc/passwd}")
