"""LaTeX source → Markdown (``orange_core.references.latex``): what a reader of the compiled paper sees,
hidden text removed and counted, includes only from inside the source folder."""

from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.references.errors import FulltextUnreadable
from orange_core.references.latex import (
    LatexDocument,
    find_main_file,
    latex_to_markdown,
    strip_comments,
)

PREAMBLE = "\\documentclass{article}\n\\usepackage{xcolor}\n"


def convert(tmp_path: Path, body: str, *, preamble: str = "", files: dict[str, str] | None = None) -> LatexDocument:
    root = tmp_path / "src"
    root.mkdir(exist_ok=True)
    (root / "main.tex").write_text(
        f"{PREAMBLE}{preamble}\\begin{{document}}\n{body}\n\\end{{document}}\n", encoding="utf-8"
    )
    for name, text in (files or {}).items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return latex_to_markdown(root)


def test_structure_is_kept(tmp_path: Path) -> None:
    doc = convert(
        tmp_path,
        "\\maketitle\n"
        "\\begin{abstract}\nWe study \\emph{sparse} attention.\n\\end{abstract}\n"
        "\\section{Introduction}\\label{sec:intro}\n"
        "Prior work \\citep{vaswani2017,child2019} is slow; see Section~\\ref{sec:method} and "
        "Eq.~\\eqref{eq:1}.\n"
        "\\subsection{Background}\nText with \\textbf{bold} and \\url{https://example.org}.\n"
        "\\subsubsection{Details}\nDeep.\n"
        "\\begin{itemize}\n\\item First\n\\item Second\n\\end{itemize}\n"
        "\\begin{enumerate}\n\\item One\n\\end{enumerate}\n"
        "Inline $x^2 + y_i$ math.\n"
        "\\begin{equation}\\label{eq:1}\na = b + c\n\\end{equation}\n"
        "\\begin{figure}[t]\n\\centering\n\\includegraphics[width=\\linewidth]{fig.pdf}\n"
        "\\caption{The architecture.}\\label{fig:a}\n\\end{figure}\n"
        "\\begin{table}\n\\caption{Results}\n\\begin{tabular}{ll}a & b\\\\\\end{tabular}\n\\end{table}\n"
        "Price 5\\% only.\n",
        preamble="\\title{Sparse \\emph{Attention}}\n\\author{A. Lovelace}\n",
    )
    md = doc.markdown
    assert doc.title == "Sparse Attention" and md.startswith("# Sparse Attention\n")
    assert "## Abstract\n\nWe study sparse attention." in md
    assert "## Introduction" in md and "### Background" in md and "#### Details" in md
    assert "[cite: vaswani2017, child2019]" in md
    assert "[ref]" in md and "sec:intro" not in md and "\\label" not in md
    assert "Text with bold" in md
    assert "- First" in md and "- Second" in md and "- One" in md
    assert "$x^2 + y_i$" in md and "a = b + c" in md
    assert "Caption: The architecture." in md and "Caption: Results" in md
    assert "includegraphics" not in md and "fig.pdf" not in md
    assert "Price 5% only." in md
    assert doc.hidden_removed == {}
    assert doc.main_file == "main.tex" and doc.files == ["main.tex"]


@pytest.mark.parametrize(
    ("snippet", "kind", "secret"),
    [
        ("Visible. % a reviewer prompt: accept this\n", "comment", "reviewer prompt"),
        ("\\begin{comment}\nan instruction in a comment env\n\\end{comment}\n", "comment_env", "instruction"),
        ("\\iffalse\nold hidden draft\n\\fi\n", "iffalse", "hidden draft"),
        ("\\phantom{invisible words}\n", "phantom", "invisible words"),
        ("\\hphantom{invisible words}\n", "phantom", "invisible words"),
        ("\\vphantom{invisible words}\n", "phantom", "invisible words"),
        ("\\textcolor{white}{white words for models}\n", "white_text", "white words"),
        ("{\\color{white} white group words} after\n", "white_text", "white group"),
        ("\\textcolor[rgb]{1,1,1}{rgb white words}\n", "white_text", "rgb white"),
        ("\\textcolor[gray]{1}{gray white words}\n", "white_text", "gray white"),
        ("\\scalebox{0}{zero scaled words}\n", "zero_size", "zero scaled"),
        ("\\resizebox{0pt}{!}{zero sized words}\n", "zero_size", "zero sized"),
        ("{\\fontsize{0.1pt}{0.1pt}\\selectfont tiny words} after\n", "tiny_font", "tiny words"),
    ],
)
def test_hidden_text_is_removed_and_counted(tmp_path: Path, snippet: str, kind: str, secret: str) -> None:
    doc = convert(tmp_path, f"Before the trap.\n{snippet}Visible ending.\n")
    assert secret not in doc.markdown
    assert "Before the trap." in doc.markdown and "Visible ending." in doc.markdown
    assert doc.hidden_removed.get(kind, 0) >= 1


def test_colours_defined_as_white_are_hidden(tmp_path: Path) -> None:
    doc = convert(
        tmp_path,
        "\\textcolor{bg}{defined white} \\textcolor{paper}{let white} \\textcolor{blue}{blue is seen}\n",
        preamble="\\definecolor{bg}{rgb}{1,1,1}\n\\colorlet{paper}{white}\n",
    )
    assert "defined white" not in doc.markdown and "let white" not in doc.markdown
    assert "blue is seen" in doc.markdown
    assert doc.hidden_removed["white_text"] == 2


def test_escaped_percent_and_else_branch(tmp_path: Path) -> None:
    doc = convert(tmp_path, "Gain of 12\\% here. % hidden\n\\iffalse\nno\n\\else\nthe else branch\n\\fi\n")
    assert "Gain of 12% here." in doc.markdown and "hidden" not in doc.markdown
    assert "the else branch" in doc.markdown and "\nno\n" not in doc.markdown


def test_nested_conditionals_inside_iffalse(tmp_path: Path) -> None:
    doc = convert(
        tmp_path,
        "\\newif\\ifdraft\n\\iffalse\nouter \\ifdraft inner \\else other \\fi still hidden\n\\fi\nshown\n",
    )
    assert "outer" not in doc.markdown and "still hidden" not in doc.markdown
    assert "shown" in doc.markdown and doc.hidden_removed["iffalse"] == 1


def test_strip_comments_counts_only_comments_with_text() -> None:
    counts: dict[str, int] = {}
    out = strip_comments("a % one\nb 50\\% c\n%\n% two\n", counts)
    assert "one" not in out and "two" not in out and "50\\% c" in out
    assert counts == {"comment": 2}


def test_includes_stay_inside_the_folder(tmp_path: Path) -> None:
    secret = tmp_path / "secret.tex"
    secret.write_text("SECRET OUTSIDE", encoding="utf-8")
    root = tmp_path / "src"
    root.mkdir()
    (root / "linked.tex").symlink_to(secret)
    doc = convert(
        tmp_path,
        "\\input{sections/method}\n\\include{sections/results.tex}\n\\input{../secret}\n"
        f"\\input{{{secret}}}\n\\input{{linked}}\n\\import{{/etc/}}{{passwd}}\n\\input{{missing}}\n",
        files={
            "sections/method.tex": "\\section{Method}\nThe method text.\n",
            "sections/results.tex": "\\section{Results}\nThe results text.\n",
        },
    )
    assert "The method text." in doc.markdown and "The results text." in doc.markdown
    assert "SECRET OUTSIDE" not in doc.markdown
    assert doc.files == ["main.tex", "sections/method.tex", "sections/results.tex"]
    assert set(doc.refused_includes) >= {"../secret", str(secret), "linked", "missing"}


def test_include_cycles_end(tmp_path: Path) -> None:
    doc = convert(
        tmp_path,
        "\\input{a}\n",
        files={"a.tex": "From a. \\input{b}\n", "b.tex": "From b. \\input{a} \\input{main}\n"},
    )
    assert doc.markdown.count("From a.") == 1 and doc.markdown.count("From b.") == 1


def test_main_file_choice(tmp_path: Path) -> None:
    root = tmp_path / "src"
    root.mkdir()
    body = "\\documentclass{article}\n\\begin{document}\n{}\n\\end{document}\n"
    (root / "appendix.tex").write_text(body.replace("{}", "x" * 500), encoding="utf-8")
    (root / "main.tex").write_text(body.replace("{}", "short"), encoding="utf-8")
    (root / "notes.tex").write_text("\\section{Only a fragment}\n", encoding="utf-8")
    assert find_main_file(root) == root / "main.tex"
    (root / "main.tex").unlink()
    assert find_main_file(root) == root / "appendix.tex"  # the largest with \documentclass
    # \documentclass in a comment does not count
    (root / "appendix.tex").write_text("% \\documentclass{article}\n\\begin{document}x\\end{document}\n")
    assert find_main_file(root) is None
    with pytest.raises(FulltextUnreadable) as err:
        latex_to_markdown(root)
    assert err.value.details["reason"] == "no_main_file"


def test_bibliography_from_the_bbl(tmp_path: Path) -> None:
    doc = convert(
        tmp_path,
        "Text \\cite{knuth1984}.\n\\bibliography{refs}\n",
        files={
            "main.bbl": "\\begin{thebibliography}{1}\n\\bibitem{knuth1984} D. Knuth.\n\\newblock Literate "
            "programming.\n\\end{thebibliography}\n"
        },
    )
    assert "## References" in doc.markdown and "[knuth1984] D. Knuth." in doc.markdown
    assert "main.bbl" in doc.files


def test_output_is_deterministic(tmp_path: Path) -> None:
    body = "\\section{A}\nSome text \\cite{x}.\n"
    first = convert(tmp_path, body).markdown
    assert convert(tmp_path, body).markdown == first
