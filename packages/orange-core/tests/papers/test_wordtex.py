from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from orange_core.papers.aiuse import Disclosure
from orange_core.papers.build import Prepared
from orange_core.papers.cite import CiteReport
from orange_core.papers.model import PaperToml
from orange_core.papers.templates import BibConfig
from orange_core.papers.values import ValuesResult
from orange_core.papers.wordtex import flatten


def make_prepared(
    tmp_path: Path,
    body: str,
    *,
    language: str = "en",
    sources: dict[str, str] | None = None,
    values: ValuesResult | None = None,
    disclosure: Disclosure | None = None,
    cited: bool = False,
) -> Prepared:
    toml = PaperToml(
        id="W0001",
        title="A test paper",
        paper_language=language,
        authors=[{"name": "Ada Lovelace"}, {"name": "Grace Hopper"}],
        keywords=["testing"],
        sections=["main"],
    )
    bib = BibConfig(backend="bibtex", package="natbib", style="plainnat", cite_command="\\citep")
    return Prepared(
        paper_id="W0001",
        paper_dir=tmp_path,
        rel_dir="papers/W0001",
        toml=toml,
        template=SimpleNamespace(id="article-test"),
        bib=bib,
        bib_fallback=False,
        values=values or ValuesResult(),
        cite=CiteReport(cited=["work"] if cited else [], bib_keys=["work"] if cited else []),
        sanitize=SimpleNamespace(),
        disclosure=disclosure or Disclosure(include=False, required=None),
        sources=sources or {"sections/main.tex": body},
        sources_sha256="abc123",
    )


def test_values_citations_todo_and_disclosure(tmp_path: Path) -> None:
    values = ValuesResult(
        values=[
            SimpleNamespace(key="R0001.acc", number="0.8134", unit="\\%"),
            SimpleNamespace(key="R0001.bleu", number="31.5", unit="\\,BLEU"),
        ]
    )
    disclosure = Disclosure(
        include=True,
        required=True,
        tex="\\newcommand*\\orangedisclosuretext{AI disclosure text}\n",
    )
    result = flatten(
        make_prepared(
            tmp_path,
            "Score \\ov{R0001.acc}, \\ovn{R0001.bleu}, raw \\orangeraw{42}. [@work, p. 12]\n"
            "\\todo[inline]{fill this}\n\\orangedisclosure\n",
            values=values,
            disclosure=disclosure,
            cited=True,
        )
    )
    assert "Score 0.8134\\%, 31.5, raw 42. \\citep[p.~12]{work}" in result.tex
    assert "\\textbf{[To do: fill this]}" in result.tex
    assert "AI disclosure text" in result.tex
    assert "\\section*{References}\n\\hypertarget{orange-refs}{}" in result.tex
    assert "\\ov" not in result.tex
    assert "[@" not in result.tex


def test_nested_inputs_comments_and_line_map(tmp_path: Path) -> None:
    sources = {
        "sections/main.tex": "Before\n\\input{sections/more}\nAfter % hidden\n",
        "sections/more.tex": "Inner one\n\\input{tables/values}\n",
        "tables/values.tex": "Cell text\n\\verb|\\ov{kept}| % comment\n",
    }
    result = flatten(make_prepared(tmp_path, "", sources=sources))
    assert "Inner one\nCell text\n\\verb|\\ov{kept}|" in result.tex
    assert "hidden" not in result.tex
    inner = result.tex.splitlines().index("Inner one")
    assert result.line_map[inner] == ("papers/W0001/sections/more.tex", 1)
    cell = result.tex.splitlines().index("Cell text")
    assert result.line_map[cell] == ("papers/W0001/tables/values.tex", 1)


def test_boxes_rules_and_paragraphs_keep_their_text(tmp_path: Path) -> None:
    result = flatten(
        make_prepared(
            tmp_path,
            "\\resizebox{\\linewidth}{!}{boxed text} \\scalebox{2}{scaled} \\fbox{framed}\n"
            "\\makebox[2cm][c]{made} \\mbox{mbox} \\raisebox{2pt}{raised} \\rotatebox{90}{rotated}\n"
            "\\paragraph{Run-in} \\subparagraph{Small}\n"
            "\\cmidrule(lr){1-2} \\cline{2-3}\n",
        )
    )
    for text in ("boxed text", "scaled", "framed", "made", "mbox", "raised", "rotated"):
        assert text in result.tex
    assert "\\resizebox" not in result.tex
    assert "\\cmidrule" not in result.tex
    assert "\\paragraph*{Run-in}" in result.tex
    assert "\\subparagraph*{Small}" in result.tex


@pytest.mark.parametrize(
    ("spec", "expected"),
    [
        ("|m{2cm}|S X l", "p{2cm}rll"),
        ("*{2}{c}|p{1cm}", "ccp{1cm}"),
        (">{\\bfseries}r@{ }!{x}<{z}c", "rc"),
    ],
)
def test_column_specifications(tmp_path: Path, spec: str, expected: str) -> None:
    result = flatten(make_prepared(tmp_path, "\\begin{tabular}{" + spec + "}\na & b\\\\\n\\end{tabular}\n"))
    assert "\\begin{tabular}{" + expected + "}" in result.tex
    assert "a & b" in result.tex


def test_float_rewrites_captions_and_multicols(tmp_path: Path) -> None:
    body = (
        "\\begin{table*}\n\\caption{Results table}\\label{tab:r}\n"
        "\\begin{tabular}{l}\nvalue\\\\\n\\end{tabular}\n\\end{table*}\n"
        "\\begin{multicols}{2}\nTwo column prose\n\\end{multicols}\n"
        "\\begin{wrapfigure}{r}{0.4\\linewidth}\n\\includegraphics{figures/a.png}\n"
        "\\caption{Wrapped figure}\\label{fig:w}\n\\end{wrapfigure}\n"
        "See \\ref{tab:r}, \\autoref{fig:w}.\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "\\begin{table}" in result.tex
    assert "\\caption{Table~1: Results table}" in result.tex
    assert "\\caption{Figure~1: Wrapped figure}" in result.tex
    assert "\\begin{multicols}" not in result.tex
    assert "\\begin{wrapfigure}" not in result.tex
    assert "0.4\\linewidth" not in result.tex
    assert "\\hyperref[tab:r]{1}" in result.tex
    assert "\\hyperref[fig:w]{Figure 1}" in result.tex
    assert result.counts["figures"] == 1
    assert result.counts["tables"] == 1


def test_caption_of_float_without_content_becomes_a_paragraph(tmp_path: Path) -> None:
    result = flatten(make_prepared(tmp_path, "\\begin{figure}\nOnly prose\n\\caption{Caption text}\n\\end{figure}\n"))
    assert "\\begin{figure}" not in result.tex
    assert "Only prose" in result.tex
    assert "\\par Figure~1: Caption text" in result.tex
    assert "\\caption" not in result.tex


def test_includegraphics_options_and_figure_record(tmp_path: Path) -> None:
    result = flatten(
        make_prepared(
            tmp_path,
            "\\includegraphics[width=0.5\\linewidth,trim=1 2 3 4,angle=90,keepaspectratio]{figures/a.pdf}\n",
        )
    )
    assert result.figures[0].n == 1
    assert result.figures[0].path == "figures/a.pdf"
    assert result.figures[0].file == "fig-1"
    assert "\\includegraphics[width=0.5\\linewidth,keepaspectratio]{fig-1.png}" in result.tex
    warning = next(i for i in result.issues if i.code == "figure_option_ignored")
    assert warning.detail == "trim=1 2 3 4, angle=90"
    assert warning.file == "papers/W0001/sections/main.tex"
    assert warning.line == 1


def test_equation_numbers_tags_nonumber_and_references(tmp_path: Path) -> None:
    body = (
        "\\begin{equation}\\label{eq:first} a=b \\tag{special}\\end{equation}\n"
        "\\begin{align}\nx &= y \\label{eq:second}\\\\\n"
        "z &= q \\nonumber\\\\\n"
        "r &= s \\label{eq:third}\n\\end{align}\n"
        "\\begin{equation*} u=v \\tag{star}\\end{equation*}\n"
        "See \\ref{eq:first}, \\eqref{eq:second}, \\eqref{eq:third}.\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "\\text{(special)}" in result.tex
    assert "\\text{(2)}" in result.tex
    assert "\\text{(3)}" in result.tex
    assert "\\tag" not in result.tex
    assert "\\nonumber" not in result.tex
    assert "\\label" not in result.tex
    assert "\\hypertarget{eq:first}{}\\begin{equation}" in result.tex
    assert "\\hyperref[eq:first]{special}" in result.tex
    assert "\\hyperref[eq:second]{(2)}" in result.tex
    assert "\\hyperref[eq:third]{(3)}" in result.tex
    assert result.counts["equations"] == 3


def test_appendix_and_section_references(tmp_path: Path) -> None:
    body = "\\section{Introduction}\\label{sec:i}\n\\appendix\n\\section{Proofs}\\label{app:p}\n\\subsection{Details}\\label{app:d}\nSee \\autoref{sec:i}, \\autoref{app:p}, \\ref{app:d}.\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "\\section{Introduction}" in result.tex
    assert "\\section*{A Proofs}" in result.tex
    assert "\\subsection*{A.1 Details}" in result.tex
    assert "\\hyperref[sec:i]{Section 1}" in result.tex
    assert "\\hyperref[app:p]{Appendix A}" in result.tex
    assert "\\hyperref[app:d]{A.1}" in result.tex


def test_newtheorem_proof_and_reference(tmp_path: Path) -> None:
    body = "\\newtheorem{theorem}{Theorem}\n\\newtheorem{lemma}[theorem]{Lemma}\n\\begin{theorem}[Useful]\\label{thm:x}\nA proposition.\n\\end{theorem}\n\\begin{lemma}\nAnother.\n\\end{lemma}\n\\begin{proof}\nBy inspection.\n\\end{proof}\nSee \\autoref{thm:x}.\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "\\textbf{Theorem 1 (Useful)}" in result.tex
    assert "\\textbf{Lemma 2}" in result.tex
    assert "\\textbf{Proof.}" in result.tex
    assert "□" in result.tex
    assert "\\hyperref[thm:x]{Useful 1}" in result.tex


def test_algorithm_becomes_numbered_caption_and_source_with_location(tmp_path: Path) -> None:
    result = flatten(make_prepared(tmp_path, "Before\n\\begin{algorithm}\n\\caption{Sort}\\label{alg:s}\n\\STATE sort\n\\end{algorithm}\nSee \\autoref{alg:s}.\n"))
    assert "\\par Algorithm~1: Sort" in result.tex
    assert "\\begin{verbatim}" in result.tex
    assert "\\STATE sort" in result.tex
    assert "\\hyperref[alg:s]{Algorithm 1}" in result.tex
    issue = next(i for i in result.issues if i.code == "environment_as_source")
    assert issue.detail == "algorithm"
    assert issue.file == "papers/W0001/sections/main.tex"
    assert issue.line == 2


def test_unresolved_and_page_references_are_reported(tmp_path: Path) -> None:
    result = flatten(make_prepared(tmp_path, "\\begin{enumerate}\\item\\label{item:x} One\\end{enumerate}\n\\ref{item:x} \\pageref{item:x} \\ref{missing}\n"))
    assert result.tex.count("??") == 3
    assert [i.code for i in result.issues].count("reference_unresolved") == 2
    assert [i.code for i in result.issues].count("page_reference") == 1


@pytest.mark.parametrize("env", ["split", "aligned", "cases", "matrix"])
def test_inner_environment_rows_are_not_numbered(tmp_path: Path, env: str) -> None:
    body = f"\\begin{{equation}}\\begin{{{env}}} a \\\\ b \\end{{{env}}}\\end{{equation}}\n"
    result = flatten(make_prepared(tmp_path, body))
    assert result.counts["equations"] == 1
    assert f"\\begin{{{env}}} a \\\\ b \\end{{{env}}}\\qquad\\text{{(1)}}" in result.tex
    assert "(2)" not in result.tex


@pytest.mark.parametrize(("opening", "closing"), [("\\[", "\\]"), ("$$", "$$"), ("\\begin{displaymath}", "\\end{displaymath}")])
def test_unnumbered_displays_keep_tag_and_label(tmp_path: Path, opening: str, closing: str) -> None:
    body = f"a \\\\[2pt] b\n{opening} q = 1 \\tag{{Q}}\\label{{eq:q}} {closing}\nSee \\eqref{{eq:q}}.\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "\\qquad\\text{(Q)}" in result.tex
    assert "\\tag" not in result.tex and "\\label" not in result.tex
    assert "See \\hyperref[eq:q]{(Q)}." in result.tex
    assert not result.issues


def test_nested_boxes_and_rules_are_all_removed(tmp_path: Path) -> None:
    body = (
        "\\resizebox{\\textwidth}{!}{\\begin{tabular}{cc}\\cmidrule(lr){1-2} A & B\\end{tabular}}\n"
        "\\resizebox{1cm}{!}{\\fbox{\\mbox{inner words}}}\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "\\begin{tabular}{cc} A & B\\end{tabular}" in result.tex
    assert "\ninner words\n" in result.tex
    for gone in ("resizebox", "fbox", "mbox", "cmidrule"):
        assert gone not in result.tex


def test_line_shifts_keep_paragraphs_source_and_places(tmp_path: Path) -> None:
    body = (
        "\\newtheorem{theorem}{Theorem}\n"  # 1
        "\\begin{theorem}\n"  # 2
        "First paragraph.\n"
        "\n"
        "Second paragraph.\n"
        "\\end{theorem}\n"  # 6
        "\\begin{algorithm}\n"  # 7
        "\\caption{Steps}\n"
        "\\STATE one\n"
        "\\end{algorithm}\n"  # 10
        "\\pageref{x}\n"  # 11
        "\\includegraphics{figures/a.png}\n"  # 12
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "First paragraph.\n\nSecond paragraph.\n" in result.tex
    assert "\\begin{verbatim}\n\\begin{algorithm}\n\\caption{Steps}\n\\STATE one\n\\end{algorithm}\n\\end{verbatim}" in result.tex
    assert "\\par Algorithm~1: Steps" in result.tex
    places = {issue.code: issue.line for issue in result.issues}
    assert places == {"environment_as_source": 7, "page_reference": 11}
    assert result.figures[0].source_line == 12
    lines = result.tex.split("\n")
    assert result.line_map[next(i for i, x in enumerate(lines) if "??" in x)][1] == 11
    assert result.line_map[next(i for i, x in enumerate(lines) if "includegraphics" in x)][1] == 12


def test_appendix_letters_subfigures_two_captions_and_reference_lists(tmp_path: Path) -> None:
    body = (
        "\\begin{figure}\\begin{subfigure}{.5\\linewidth}\\includegraphics{a.png}\\caption{left}\\label{fig:a}"
        "\\end{subfigure}\\caption{Both}\\label{fig:both}\\end{figure}\n"
        "\\begin{figure}\\includegraphics{a.png}\\caption{First}\\label{fig:one}\\includegraphics{a.png}"
        "\\caption{Second}\\label{图:二}\\end{figure}\n"
        "S \\ref{fig:a} \\ref{fig:both} \\ref{fig:one} \\ref{图:二} \\cref{fig:one,图:二,no}\n"
        "R \\ref{app:b} \\ref{app:deep}\n"
        "\\appendix\n\\section{A}\n\\section{B}\\label{app:b}\n\\subsection{D}\\label{app:deep}\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert (
        "S \\hyperref[fig:a]{1(a)} \\hyperref[fig:both]{1} \\hyperref[fig:one]{2} \\hyperref[图:二]{3} "
        "\\hyperref[fig:one]{Figure 2}, \\hyperref[图:二]{Figure 3}, ??" in result.tex
    )
    assert "R \\hyperref[app:b]{B} \\hyperref[app:deep]{B.1}" in result.tex
    assert "\\section*{A A}" in result.tex and "\\section*{B B}" in result.tex and "\\subsection*{B.1 D}" in result.tex
    assert "\\linewidth" not in result.tex
    assert "\\caption{Figure~2: First}\\hypertarget{fig:one}{}\\end{figure}\n\\begin{figure}" in result.tex
    assert [issue.key for issue in result.issues] == ["no"]
