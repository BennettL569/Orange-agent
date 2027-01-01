from __future__ import annotations

import re
import time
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
            "\\begin{tabular}{lll}a&b&c\\\\\\cmidrule(lr){1-2} \\cline{2-3}d&e&f\\end{tabular}\n",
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
        ("l S[table-format=2.1] D{.}{.}{2} w{c}{2cm} C{2cm}", "lrrcl"),
        ("s[table-format=1] W{r}{1cm} L[x]{2cm} ?", "rrl"),
    ],
)
def test_column_specifications(tmp_path: Path, spec: str, expected: str) -> None:
    result = flatten(make_prepared(tmp_path, "\\begin{tabular}{" + spec + "}\na & b\\\\\n\\end{tabular}\n"))
    assert "\\begin{tabular}{" + expected + "}" in result.tex
    assert ("az x & b" if "!{x}" in spec else "a & b") in result.tex  # the text of the specification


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
    assert "\\caption{\\hypertarget{tab:r}{}Table~1: Results table}" in result.tex
    assert "\\caption{\\hypertarget{fig:w}{}Figure~1: Wrapped figure}" in result.tex
    assert "\\begin{multicols}" not in result.tex
    assert "\\begin{wrapfigure}" not in result.tex
    assert "0.4\\linewidth" not in result.tex
    assert "\\hyperref[tab:r]{1}" in result.tex
    assert "\\hyperref[fig:w]{Figure 1}" in result.tex
    assert result.counts["figures"] == 1
    assert result.counts["tables"] == 1


@pytest.mark.parametrize(
    ("body", "order"),
    [  # "p": a picture, "t": a table, "|": the next float; pandoc puts the title below all pictures of its float
        ("{P\\caption{A}}\\quad {P}", "pA|p"),
        ("{\\caption{A}P}\\quad {P}", "Ap|p"),
        ("\\caption{A}P\\quad {P}", "App"),
        ("P\\quad P\\caption{A}P", "ppA|p"),
        ("{P\\caption{A}}P{\\begin{center}P\\caption{B}\\end{center}}", "pA|p|pB"),
        ("P\\caption{A}P{P\\caption{B}}", "pA|p|pB"),
        ("P{\\caption{A}P}", "p|Ap"),
        ("TP\\caption{A}", "tpA"),
        ("PT\\captionof{table}{A}P", "p|tA|p"),
        ("\\captionof{table}{A}TP\\captionof{figure}{B}", "At|pB"),
        ("P\\caption{A}\\captionof{table}{B}T", "pA|Bt"),
        ("{P\\caption{A}}\\subfloat[c]{P}{P\\caption{B}}", "pA|pcpB"),
        ("P\\caption{A}\\subfloat[c]{P}", "pA|pc"),
    ],
)
def test_a_title_stays_with_its_pictures(tmp_path: Path, body: str, order: str) -> None:
    result = flatten(make_prepared(tmp_path, "\\begin{figure}" + body.replace("P", "\\includegraphics{a.png}").replace("T", tabular("x\\\\\n", "l")) + "\\end{figure}\n"))
    found = re.findall(r"\\(includeg|begin\{tabular)|\\caption\{(?:(?:Figure|Table)~\d: |\([a-z]\) )(\w)|\\end\{(?:figure|table)\}\s*(\\begin\{(?:figure|table)\})", result.tex)
    assert "".join(title or ("|" if cut else "p" if thing == "includeg" else "t") for thing, title, cut in found) == order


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
    assert warning.detail == "trim=1 2 3 4, angle=90"  # the size of this picture is not known
    assert warning.file == "papers/W0001/sections/main.tex"
    assert warning.line == 1


def test_a_width_nobody_can_read_has_one_entry(tmp_path: Path) -> None:
    part = "\\begin{subfigure}{\\halfcol}\\includegraphics[width=\\linewidth]{figures/a.pdf}\\end{subfigure}\n"
    prepared = make_prepared(tmp_path, "\\begin{figure}\n" + part * 2 + "\\begin{minipage}{\\w}\\includegraphics{b.pdf}\\end{minipage}\\end{figure}\n")
    found = [(i.line, i.token, i.detail) for i in flatten(prepared).issues if i.code == "width_unknown"]
    assert found == [(2, "figures/a.pdf", "\\halfcol"), (4, "b.pdf", "\\w")]
    prepared.template_files = {"conf.sty": "% \\newcommand{\\halfcol}{5cm}\n\\newcommand{\\halfcol}{0.48\\linewidth}\n\\newlength{\\w}\\setlength{\\w}{3cm}\n"}
    result = flatten(prepared)
    assert not [i for i in result.issues if i.code == "width_unknown"] and [round(f.place.width or 0, 2) for f in result.figures[:2]] == [0.48, 0.48]


def test_a_table_that_counts_its_rows_keeps_the_width_of_its_columns(tmp_path: Path) -> None:
    def widths(first: str) -> list[float | None]:
        rows = "\\begin{tabularx}{\\linewidth}{" + first + "XX>{\\raggedright}m{0.2\\linewidth}}" + "&\\includegraphics[width=\\linewidth]{a.pdf}" * 3 + "\\end{tabularx}\n"
        return [figure.place.width for figure in flatten(make_prepared(tmp_path, "\\newcounter{r}" + rows)).figures]

    counted, plain = widths(">{\\stepcounter{r}\\ther}l"), widths("l")
    assert counted == [pytest.approx(width, abs=0.01) for width in plain] and counted[2] == pytest.approx(0.2)


@pytest.mark.parametrize(
    ("parts", "partial"),
    [
        ("A&B&C\\\\\\cmidrule{2-3}D&E&F\\\\\\midrule\\endfirsthead G&H&I\\\\\\cmidrule{1-2}\\endhead\\bottomrule\\endlastfoot ", ((1, 2, 3), (3, 1, 2))),
        ("A&B&C\\\\\\midrule\\endhead ", ((2, 1, 2),)),
        ("A&B&C\\\\\\midrule\\endhead\\cline{2-2}Sum&1&2\\\\\\cmidrule{3-3}Note&&\\\\\\endfoot ", ((2, 1, 2), (4, 2, 2), (5, 3, 3))),  # the foot comes last
        ("", ((1, 1, 2),)),
    ],
)
def test_partial_rules_in_a_longtable_with_a_head(tmp_path: Path, parts: str, partial: tuple) -> None:
    body = "\\begin{longtable}{lll}\\caption{T}\\\\" + parts + "a&b&c\\\\\\cmidrule(lr){1-2}d&e&f\\\\g&h&i\\\\\\end{longtable}\n"
    (rules,) = flatten(make_prepared(tmp_path, body), marked=True).rules
    assert rules.partial == partial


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
    assert "\\text{(1)}" in result.tex
    assert "\\text{(2)}" in result.tex
    assert "\\tag" not in result.tex
    assert "\\nonumber" not in result.tex
    assert "\\label" not in result.tex
    assert "\\hypertarget{eq:first}{}\\begin{equation}" in result.tex
    assert "\\hyperref[eq:first]{special}" in result.tex
    assert "\\hyperref[eq:second]{(1)}" in result.tex
    assert "\\hyperref[eq:third]{(2)}" in result.tex
    assert result.counts["equations"] == 4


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
    body = "\\newtheorem{theorem}{Theorem}\n\\newtheorem{lemma}[theorem]{Lemma}\n\\begin{theorem}[Useful]\\label{thm:x}\nA proposition.\n\\end{theorem}\n\\begin{lemma}\nAnother.\n\\end{lemma}\n\\begin{proof}\nBy inspection.\n\\end{proof}\nSee \\autoref{thm:x}, \\nameref{thm:x}.\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "\\textbf{Theorem 1 (Useful)}" in result.tex
    assert "\\textbf{Lemma 2}" in result.tex
    assert "\\textbf{Proof.}" in result.tex
    assert "□" in result.tex
    assert "\\hyperref[thm:x]{Theorem 1}" in result.tex
    assert "\\hyperref[thm:x]{Useful}" in result.tex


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
    assert result.tex.count("??") == 2
    assert [i.code for i in result.issues].count("reference_unresolved") == 1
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
    assert "\n\\/{\\/{\\/{inner words}}}\n" in result.tex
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
        "S \\hyperref[fig:a]{1a} \\hyperref[fig:both]{1} \\hyperref[fig:one]{2} \\hyperref[图:二]{3} "
        "\\hyperref[fig:one]{Figure 2}, \\hyperref[图:二]{Figure 3}, ??" in result.tex
    )
    assert "R \\hyperref[app:b]{B} \\hyperref[app:deep]{B.1}" in result.tex
    assert "\\section*{A A}" in result.tex and "\\section*{B B}" in result.tex and "\\subsection*{B.1 D}" in result.tex
    assert "\\linewidth" not in result.tex
    assert "\\caption{\\hypertarget{fig:one}{}Figure~2: First}\\end{figure}\n\\begin{figure}" in result.tex
    assert [issue.key for issue in result.issues] == ["no"]


def body_of(result) -> str:
    return result.tex.split("\\begin{abstract}")[-1].split("\\maketitle")[1]


def codes(result) -> list[str]:
    return [issue.code for issue in result.issues]


def test_boxes_in_formulas_become_text_or_braces(tmp_path: Path) -> None:
    body = (
        "\\begin{equation} f=\\begin{cases} 1 & \\mbox{if } x>0\\end{cases}\\end{equation}\n"
        "\\[ \\fbox{$E=mc^2$} \\]\n$a \\mbox{if $x>0$ then} b$ \\(\\raisebox{1pt}{\\mbox{deep $y$}}\\)\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "1 & \\text{if } x>0" in result.tex
    assert "\\[ {E=mc^2} \\]" in result.tex
    assert "$a \\text{if }{x>0}\\text{ then} b$" in result.tex
    assert "\\(\\text{{deep $y$}}\\)" in result.tex


def test_macros_that_hide_structure_are_expanded(tmp_path: Path) -> None:
    body = (
        "\\newcommand{\\be}{\\begin{equation}}\n\\newcommand{\\ee}{\\end{equation}}\n"
        "\\be\\label{eq:z} a=b \\ee and \\be c=d \\ee See \\eqref{eq:z}.\n"
        "\\newcommand*\\figref[2][Fig.]{#1~\\ref{#2}}\n\\newcommand{\\both}[1]{\\figref{#1}}\n"
        "\\begin{figure}\\includegraphics{a.png}\\caption{C}\\label{fig:x}\\end{figure}\n"
        "Then \\both{fig:x} and \\figref[Figure]{fig:x}; \\verb|\\be| stays. \\newcommand{\\R}{\\mathbb{R}}$\\R$\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert result.tex.count("\\qquad\\text{(1)}") == 1 and "\\qquad\\text{(2)}" in result.tex
    assert "\\hyperref[eq:z]{(1)}" in result.tex
    assert result.tex.count("Fig.~\\hyperref[fig:x]{1}") == 1
    assert "Figure~\\hyperref[fig:x]{1}" in result.tex
    assert "\\verb|\\be| stays. $\\mathbb{R}$" in result.tex
    assert "figref" not in result.tex and "\\newcommand{\\be}" not in result.tex
    assert not result.issues
    line = next(n for n, text in enumerate(result.tex.splitlines()) if text.startswith("Then "))
    assert result.line_map[line] == ("papers/W0001/sections/main.tex", 7)


@pytest.mark.parametrize(
    "body",
    [
        "\\newcommand{\\x}{\\label{a}\\x}\n\\x\n",
        "\\newcommand{\\x}{\\label{a}\\x\\x\\x\\x\\x\\x\\x\\x}\n\\x\n",
        "\\newcommand{\\x}[1]{\\ref{#1}}\n\\x",
    ],
)
def test_a_macro_that_cannot_be_expanded_is_reported(tmp_path: Path, body: str) -> None:
    result = flatten(make_prepared(tmp_path, body))
    assert "macro_not_expanded" in codes(result)
    assert len(result.tex) < 100_000
    assert result.counts["equations"] == 0


def test_a_structural_newenvironment_is_expanded(tmp_path: Path) -> None:
    body = "\\newenvironment{x}{\\begin{equation}}{\\end{equation}}\n\\begin{x}a\\end{x}\n"
    result = flatten(make_prepared(tmp_path, body))
    assert result.counts["equations"] == 1
    assert "macro_not_expanded" not in codes(result)


def test_subequations_number_like_latex(tmp_path: Path) -> None:
    body = (
        "\\begin{subequations}\\label{eq:sys}\\begin{align} a&=b\\label{eq:a}\\\\ c&=d\\label{eq:b}\\end{align}"
        "\\end{subequations}\n\\begin{equation} e \\label{eq:n}\\end{equation}\n"
        "\\eqref{eq:sys} \\eqref{eq:b} \\eqref{eq:n}\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "subequations" not in result.tex
    assert "\\qquad\\text{(1a)}" in result.tex and "\\qquad\\text{(1b)}" in result.tex
    assert "\\hyperref[eq:sys]{(1)} \\hyperref[eq:b]{(1b)} \\hyperref[eq:n]{(2)}" in result.tex
    assert result.tex.index("\\hypertarget{eq:sys}{}") < result.tex.index("\\begin{align}")


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        ("\\ref*{f}", "\\hyperref[f]{1}"),
        ("\\vref{f}", "\\hyperref[f]{1}"),
        ("\\autoref*{f}", "\\hyperref[f]{Figure 1}"),
        ("\\cref*{f}", "\\hyperref[f]{Figure 1}"),
        ("\\labelcref{f,e}", "\\hyperref[f]{1}, \\hyperref[e]{(1)}"),
        ("\\crefrange{f}{g}", "Figure \\hyperref[f]{1}–\\hyperref[g]{2}"),
        ("\\namecref{f}", "\\hyperref[f]{figure}"),
        ("\\nameCrefs{e}", "\\hyperref[e]{Equations}"),
        ("\\cpageref{f}", "??"),
        ("\\vpageref[above][below]{f}", "??"),
        ("\\cpagerefrange{f}{g}", "??"),
        ("$a \\overset{\\eqref{e}}{=} b$", "$a \\overset{\\text{(1)}}{=} b$"),
        ("$\\text{by \\ref{f}}$", "$\\text{by 1}$"),
    ],
)
def test_every_reference_command_is_rewritten(tmp_path: Path, command: str, expected: str) -> None:
    body = (
        "\\begin{figure}\\includegraphics{a.png}\\caption{A}\\label{f}\\end{figure}\n"
        "\\begin{figure}\\includegraphics{b.png}\\caption{B}\\label{g}\\end{figure}\n"
        "\\begin{equation}x\\label{e}\\end{equation}\nSee " + command + ".\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "See " + expected + "." in result.tex
    assert codes(result).count("page_reference") == (1 if "page" in command else 0)


def test_wrapfigure_overhang_is_removed(tmp_path: Path) -> None:
    body = "\\begin{wrapfigure}[8]{r}[1cm]{0.4\\textwidth}\n\\includegraphics{a.png}\n\\end{wrapfigure}\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "1cm" not in result.tex and "0.4" not in result.tex


def printed_body(result) -> str:
    return result.tex.split("\\maketitle")[1].split("\\end{document}")[0]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (
            "\\begin{enumerate}[(a)]\\item[(a)] One.\\item [(b)] Two.\\end{enumerate}",
            "\\begin{itemize}\\item {(a)} One.\\item {(b)} Two.\\end{itemize}",
        ),
        (
            "\\begin{enumerate}\\item One.\\item[(b)] Two.\\end{enumerate}",
            "\\begin{enumerate}\\item One.\\par\\/{(b)} Two.\\end{enumerate}",
        ),
        (
            "\\begin{itemize}\\item[] a\\item[--] b\\item[$\\bullet$] c\\item[{[1]}] d\\item[\\textbf{RQ1:}] e\\end{itemize}",
            "\\begin{itemize}\\item {}a\\item{}b\\item{}c\\item {{[1]}} d\\item {\\textbf{RQ1:}} e\\end{itemize}",
        ),
        (
            "\\begin{itemize}\\item[(i)] a\\begin{description}\\item[T] d\\end{description}\\end{itemize}",
            "\\begin{itemize}\\item {(i)} a\\begin{description}\\item[T] d\\end{description}\\end{itemize}",
        ),
        (
            "\\begin{description}\\item[T] d\\begin{itemize}\\item[(i)] e\\end{itemize}\\end{description}",
            "\\begin{description}\\item[T] d\\begin{itemize}\\item {(i)} e\\end{itemize}\\end{description}",
        ),
    ],
)
def test_item_labels_become_text(tmp_path: Path, source: str, expected: str) -> None:
    assert expected in printed_body(flatten(make_prepared(tmp_path, source + "\n")))


@pytest.mark.parametrize(("name", "part"), [("figure", "subfigure"), ("figure*", "subfigure"), ("table", "subtable"), ("wrapfigure", "subfigure")])
def test_a_subcaptionblock_is_a_part_of_its_float(tmp_path: Path, name: str, part: str) -> None:
    block = "\\begin{subcaptionblock}[b]{.4\\textwidth}\\includegraphics{a.png}\\caption{One}\\label{one}\\end{subcaptionblock}"
    arguments = "{r}{0.5\\textwidth}" if name == "wrapfigure" else ""
    result = flatten(make_prepared(tmp_path, f"\\begin{{{name}}}{arguments}{block}\\hfill\n{block.replace('one', 'two')}\\caption{{All}}\\end{{{name}}}\nSee \\ref{{two}}.\n"))
    assert "subcaptionblock" not in result.tex and ".4" not in printed_body(result)
    assert "(a) One" in result.tex and "1b" in result.tex.split("See ")[1]


def test_the_margins_of_adjustwidth_are_no_text(tmp_path: Path) -> None:
    result = flatten(make_prepared(tmp_path, "\\begin{adjustwidth}{-1cm}{-1cm}Words.\\end{adjustwidth}\n\\begin{adjustwidth*}{}{-2cm}More.\\end{adjustwidth*}\n"))
    assert "Words." in result.tex and "More." in result.tex and "cm" not in printed_body(result) and "adjustwidth" not in result.tex
    assert not codes(result)


@pytest.mark.parametrize(
    ("source", "token"),
    [
        ("\\newtcolorbox{mybox}[2][]{colback=red,title=#2,#1}", "\\newtcolorbox"),
        ("\\titleformat{\\section}{\\large}{}{0pt}{\\MakeUppercase{#1}}", "\\titleformat"),
    ],
)
def test_a_definition_with_an_argument_is_dropped_and_told(tmp_path: Path, source: str, token: str) -> None:
    result = flatten(make_prepared(tmp_path, "Before.\n\n" + source + "\nAfter \\#1 and \\url{https://example.org/a#1} and \\href{https://example.org/b#2}{it}.\n"))
    body = printed_body(result)
    assert token not in body and "Before." in body and "a#1" in body and "b#2" in body and "\\#1" in body
    assert [issue.token for issue in result.issues if issue.code == "command_skipped"] == [token]


def test_a_style_with_an_argument_does_not_take_the_drawing_away(tmp_path: Path) -> None:
    drawing = "\\begin{tikzpicture}[box/.style={draw=#1}]\\node[box=red]{Words};\\end{tikzpicture}"
    result = flatten(make_prepared(tmp_path, "\\begin{figure}\\resizebox{\\linewidth}{!}{" + drawing + "}\\caption{One}\\end{figure}\n"))
    assert "draw=#1" in result.tex and codes(result) == ["environment_as_source"]


@pytest.mark.parametrize(
    ("formula", "expected"),
    [
        ("\\[\\mathop{\\underbrace{a+b}}\\limits_{c}\\]", "{\\underbrace{a+b}}\\limits_{c}"),
        ("\\[\\mathop{\\underbrace{a+b}}_{c}\\]", "{\\underbrace{a+b}}\\limits_{c}"),
        ("$\\mathop{x_1}_{c}$", "${x_1}_{c}$"),
        ("\\[\\mathop{\\mathrm{argmin}}_{c}\\]", "\\mathop{\\mathrm{argmin}}\\limits_{c}"),
    ],
)
def test_what_stands_in_a_mathop_is_kept(tmp_path: Path, formula: str, expected: str) -> None:
    body = printed_body(flatten(make_prepared(tmp_path, formula + "\n")))
    assert expected in body and ("\\mathop" in body) == ("\\mathop" in expected)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("A\\quad B", "A\u2003B"),
        ("A\\qquad{}B", "A\u2003B"),
        ("A\\enspace B", "A\\ B"),
        ("A\\hspace{1em}B \\hspace*{\\fill}C", "A\\ B \\ C"),
        ("A\\hspace{-1em}B\\hspace{0pt}C\\hspace{0.0em}D", "A{}B{}C{}D"),
        ("$x\\quad y\\hspace{1em}$ \\verb|\\quad|", "$x\\quad y\\hspace{1em}$ \\verb|\\quad|"),
        ("\\LaTeX\\quad x", "\\LaTeX\u2003x"),
    ],
)
def test_horizontal_space_outside_formulas_stays(tmp_path: Path, source: str, expected: str) -> None:
    assert expected in printed_body(flatten(make_prepared(tmp_path, source + "\n")))


def test_longtable_parts_are_printed_once_and_lines_keep_their_numbers(tmp_path: Path) -> None:
    body = (
        "\\begin{longtable}{ll}\n\\caption{Long}\\label{l}\\\\\n\\hline N & M\\\\\n\\endfirsthead\n"
        "\\caption[]{Again}\\\\\nN & M\\\\\n\\endhead\n\\multicolumn{2}{r}{Continued}\\\\\n\\endfoot\n"
        "\\bottomrule\nLast & foot\\\\\n\\endlastfoot\na & b\n\\end{longtable}\nSee \\ref{l}. \\todo{here}\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    for gone in ("Again", "Continued", "\\endhead", "\\endfoot", "\\endfirsthead", "\\endlastfoot"):
        assert gone not in result.tex
    assert "\\caption{\\hypertarget{l}{}Table~1: Long}" in result.tex
    assert result.counts["tables"] == 1
    assert "a & b\n\\\\\n\\bottomrule\nLast & foot\\\\\n\\end{longtable}" in result.tex
    assert "\n\n" not in result.tex.split("\\begin{longtable}")[1].split("\\end{longtable}")[0]
    line = result.tex[: result.tex.index("See ")].count("\n")
    assert result.line_map[line] == ("papers/W0001/sections/main.tex", body[: body.index("See ")].count("\n") + 1)


@pytest.mark.parametrize(
    "command",
    ["makecell", "makecell*", "makecell[c]", "thead", "thead*[c]", "shortstack", "shortstack[l]"],
)
def test_stacked_cell_commands_become_newlines(tmp_path: Path, command: str) -> None:
    body = "\\begin{tabular}{c}\\" + command + "{A\\\\B\\\\*[2pt]{C\\\\D}}\\end{tabular}\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "\\begin{tabular}{c}{A\\newline B\\newline {C\\newline D}}\\end{tabular}" in result.tex
    assert "\\" + command.split("*")[0].split("[")[0] not in result.tex


def test_stacked_cell_command_in_a_user_macro_is_expanded(tmp_path: Path) -> None:
    body = "\\newcommand{\\head}[1]{\\makecell[c]{#1}}\n\\begin{tabular}{c}\\head{A\\\\B}\\end{tabular}\n"
    result = flatten(make_prepared(tmp_path, body))
    assert "\\begin{tabular}{c}{A\\newline B}\\end{tabular}" in result.tex
    assert "newcommand" not in result.tex and "makecell" not in result.tex


def test_nested_tables_become_cell_text_without_moving_later_lines(tmp_path: Path) -> None:
    body = (
        "\\begin{table}\n"
        "\\caption{Main}\n"
        "\\begin{tabular}{l}\n"
        "\\begin{tabular}[c]{@{}c@{}}\n"
        "First\\\\\n"
        "Second\n"
        "\\end{tabular}\n"
        "\\end{tabular}\n"
        "\\end{table}\n"
        "\\pageref{missing}\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert result.tex.count("\\begin{tabular}") == 1
    assert "{First\\newline\nSecond}" in result.tex
    assert result.tex.count("\\caption{Table~1: Main}") == 1
    assert result.counts["tables"] == 1
    assert next(issue for issue in result.issues if issue.code == "page_reference").line == 10

    body = (
        "\\begin{table}\\caption{Main}\\begin{tabular}{l}"
        "\\begin{tabular}{cc}A&B\\\\C&D\\end{tabular}"
        "\\end{tabular}\\end{table}\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "{A B\\newline C D}" in result.tex
    assert result.tex.count("\\caption{Table~1: Main}") == 1
    warning = next(issue for issue in result.issues if issue.code == "nested_table_as_text")
    assert warning.token == "tabular"


def test_table_layout_commands_are_removed_before_span_cells(tmp_path: Path) -> None:
    commands = [
        "\\addlinespace",
        "\\addlinespace[2pt]",
        "\\specialrule{1pt}{2pt}{3pt}",
        "\\noalign{\\smallskip}",
        "\\cdashline{1-3}",
        "\\hdashline",
        "\\morecmidrules",
        "\\rowcolor{gray}",
        "\\rowcolor[HTML]{EFEFEF}[2pt][3pt]",
    ]
    layout = 0
    for command in commands:
        body = (
            "\\begin{tabular}{lcc}d&e&f\\\\*" + command
            + "\\multicolumn{3}{c}{\\textbf{Group words}}\\\\g&h&i\\\\\\end{tabular}\n"
        )
        result = flatten(make_prepared(tmp_path, body))
        assert "\\\\*" not in result.tex, command
        assert "\\multicolumn{3}{c}{\\textbf{Group words}}" in result.tex, command
        for name in ("addlinespace", "specialrule", "noalign", "cdashline", "hdashline", "morecmidrules", "rowcolor"):
            assert "\\" + name not in result.tex, (command, name)
        expected_warnings = 1 if command.startswith("\\rowcolor") else 0
        assert codes(result).count("command_skipped") == expected_warnings, command
        layout += result.counts["layout_ignored"]
    assert layout == len(commands) - 2


def test_item_commands_in_user_macros_are_expanded_before_label_rewrites(tmp_path: Path) -> None:
    body = (
        "\\newcommand{\\rqitem}[1]{\\item[\\textbf{RQ#1}]}\n"
        "\\begin{itemize}\\rqitem{1} Does it work?\\rqitem{2} Why so?\\end{itemize}\n"
    )
    result = flatten(make_prepared(tmp_path, body))
    assert "\\begin{itemize}\\item {\\textbf{RQ1}} Does it work?\\item {\\textbf{RQ2}} Why so?\\end{itemize}" in result.tex
    assert not result.issues


def test_sized_table_width_does_not_reach_pandoc(tmp_path: Path) -> None:
    for environment in ("tabular*", "tabularx"):
        body = "\\begin{" + environment + "}{\\linewidth}{lc}A&B\\\\\\end{" + environment + "}\n"
        result = flatten(make_prepared(tmp_path, body))
        assert "\\begin{" + environment + "}{0pt}{lc}" in result.tex
        assert "\\linewidth" not in result.tex


def tabular(rows: str, spec: str = "lll") -> str:
    return "\\begin{tabular}{" + spec + "}" + rows + "\\end{tabular}"


def longtable(rows: str, spec: str = "ll") -> str:
    return "\\begin{longtable}{" + spec + "}" + rows + "\\end{longtable}"


@pytest.mark.parametrize(
    ("body", "lines"),
    [
        ("One\n" + tabular("A&B\\\\\n\\addlinespace\nC&\\pageref{q}\\\\\n", "ll"), [4]),
        (longtable("\nA&B\\\\\n\\endhead\nF&\\pageref{q}\\\\\n\\endfoot\nC&D\\\\\n") + "\n\\pageref{q}", [4, 8]),
        (tabular("L&\\begin{tabular}{l}\nFoo\\\\\n\\pageref{q}\n\\end{tabular}\\\\\nx&\\pageref{q}", "ll"), [3, 5]),
    ],
)
def test_lines_in_rewritten_tables(tmp_path: Path, body: str, lines: list[int]) -> None:
    result = flatten(make_prepared(tmp_path, body + "\n", language="en"))
    assert sorted(i.line for i in result.issues if i.code == "page_reference") == lines


def test_deep_macro_arguments_are_reported(tmp_path: Path) -> None:
    body = "\\newcommand{\\pad}[1]{\\hspace{0pt}#1}" + "\\pad{" * 550 + "END" + "}" * 550 + "\n"
    result = flatten(make_prepared(tmp_path, body, language="en"))
    assert any(i.code == "macro_not_expanded" for i in result.issues)


def test_a_long_nested_table_takes_linear_time(tmp_path: Path) -> None:
    rows = "Number of samples contributing to the mean $a+b$\\\\\n"
    times = []
    for n in (500, 4000):
        start = time.perf_counter()
        flatten(make_prepared(tmp_path / str(n), tabular(tabular(rows * n, "l"), "l") + "\n", language="en"))
        times.append(time.perf_counter() - start)
    assert times[1] < 14 * times[0]


def test_lines_stay_where_cells_are_merged(tmp_path: Path) -> None:
    body = tabular("a & 1 % note & x\n & 2\\\\\nb & 3\n&\n4\\\\\n", "lr@{.}l") + "\n\\pageref{q}\n"
    result = flatten(make_prepared(tmp_path, body, language="en"))
    assert "1.2" in result.tex and "3.4" in result.tex
    assert [i.line for i in result.issues if i.code == "page_reference"] == [7]


def test_much_inline_code_takes_linear_time(tmp_path: Path) -> None:
    times = []
    for n in (250, 2000):
        prepared = make_prepared(tmp_path / str(n), "Some words \\lstinline|\\quad x| here.\n" * n, language="en")
        start = time.perf_counter()
        assert flatten(prepared).tex.count("\\verb") == n
        times.append(time.perf_counter() - start)
    assert times[1] < 14 * times[0]


def test_column_text_of_a_merged_cell_is_printed(tmp_path: Path) -> None:
    body = tabular("\\multicolumn{2}{>{[}c}{Values}\\\\a&b", "ll")
    result = flatten(make_prepared(tmp_path, body, language="en"))
    assert "\\multicolumn{2}{c}{[Values}" in result.tex


@pytest.mark.parametrize(
    "body",
    [
        "\\newtheorem{claim}{Claim}[claim]\\begin{claim}A.\\end{claim}",
        "\\numberwithin{equation}{equation}\\begin{equation}a\\end{equation}",
        "\\renewcommand{\\thetable}{\\thefigure}\\renewcommand{\\thefigure}{\\thetable}Table \\thetable.",
    ],
    ids=["a theorem", "an equation", "two forms"],
)
def test_counters_that_name_each_other_end(tmp_path: Path, body: str) -> None:
    assert "\\the" not in flatten(make_prepared(tmp_path, body)).tex


def test_a_long_table_of_ragged_cells_takes_no_time(tmp_path: Path) -> None:
    rows = "".join(f"Item {n} & \\raggedright one {n}\\\\two & {n}\\tabularnewline\n\\multirow{{2}}{{*}}{{M{n}}}$^a$ & x & y\\\\ & z & {n}\\\\\n" for n in range(1500))
    prepared = make_prepared(tmp_path, "\\begin{longtable}{lp{4cm}l}\n" + rows + "\\end{longtable}\n")
    start = time.perf_counter()
    result = flatten(prepared)
    assert time.perf_counter() - start < 5
    assert result.tex.count("\\newline two & ") == 1500 and result.tex.count("\\multirow{2}{*}{{M") == 1500
