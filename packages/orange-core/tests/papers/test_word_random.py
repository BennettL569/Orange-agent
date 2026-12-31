r"""Small random papers whose Word text is known: the net for faults that come from neighbours.

A fixed number of papers is put together from pieces that ordinary papers have, with the joints between
the pieces chosen at random (a space, a line end, a comment, a line of comment, ``%`` at the line end, a
definition). Every word is used once, so a lost, doubled, moved or fused word shows. When a paper fails,
the assertion prints its LaTeX: cut it down and add the case to ``test_word_pandoc.py``.
"""

from __future__ import annotations

import base64
import io
import random
import re
import zipfile
from pathlib import Path
from types import SimpleNamespace
from xml.etree import ElementTree

import pytest
from orange_core.papers.aiuse import Disclosure
from orange_core.papers.build import Prepared
from orange_core.papers.cite import CiteReport
from orange_core.papers.model import PaperToml
from orange_core.papers.templates import BibConfig
from orange_core.papers.values import ValuesResult
from orange_core.papers.word import export

pytestmark = pytest.mark.needs_pandoc
PAPERS = 40
W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
M = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
HEAD = (
    "\\section{Start}\\label{s}\n\\newcommand{\\ours}{Orange}\\newcommand{\\both}[2]{\\textbf{#1}\\quad #2}\n"
    "\\newcommand{\\net}{\\textsc{Net}\\xspace}\\newif\\ifanon\\anontrue\\newcommand{\\anon}[2]{\\ifanon #1\\else #2\\fi}\n"
    "\\newcommand{\\pair}[2]{#1 & #2}\\newcolumntype{R}{>{\\small}r}\\newcommand{\\see}[1]{\\ref{#1}}\\newcommand{\\two}[2]{\\begin{tabular}{@{}c@{}}#1\\\\#2\\end{tabular}}\n"
    "\\newcommand{\\add}[1]{\\color{red}{#1}}\\newcommand{\\vx}{\\mathbf{x}}\\newcommand{\\dm}{\\ensuremath{d_{0}}\\xspace}\\newcommand{\\nr}{\\#1}\\newcommand{\\rate}{\\giga\\byte\\per\\second}\\newcommand{\\cell}[1]{{\\centering #1}}\n\n"
)
LOSSES = {"text_missing", "command_skipped", "macro_not_expanded", "math_as_tex", "figure_missing", "reference_unresolved", "unit_unknown", "group_not_closed", "condition_undecided"}


class Writer:
    """Pieces as ``(LaTeX, what Word shows)``."""

    def __init__(self, seed: int) -> None:
        self.r = random.Random(seed)
        self.zh = seed % 3 == 0
        self.used: set[str] = set()
        self.notes: list[str] = []
        self.floats = {"figure": 0, "table": 0}

    def word(self) -> str:
        letters = ("天地玄黄宇宙洪荒日月盈昃", "辰宿列张寒来暑往秋收冬藏") if self.zh else ("bdgkpt", "aeiou")
        while True:
            word = "".join(self.r.choice(letters[n % 2]) for n in range(4 if self.zh else 6))
            if word not in self.used:
                self.used.add(word)
                return word

    def number(self) -> str:
        return f"{self.r.randint(10, 99)}.{self.r.randint(10, 99)}"

    def piece(self, *, cell: bool = False) -> tuple[str, str]:
        a, b = self.word(), self.word()
        plain = [
            (a, a), (a, a), (a, a), (f"\\textbf{{{a}}}", a), (f"{{\\bf {a}}}", a), (f"\\verb|%{a}|", f"%{a}"),
            (f"\\lstinline|{a} % {b}|", f"{a} % {b}"), (f"$x_{{\\mathrm{{{'k' if self.zh else a}}}}}$", "x" + ("k" if self.zh else a)),
            ("\\ours{}", "Orange"), (f"\\both{{{a}}}{{{b}}}", f"{a} {b}"), ("\\see{s}", "1"), (f"\\mbox{{{a}}}", a),
            (f"{a}\\label{{l{len(self.used)}}}", a), ("50\\%", "50%"), (f"\\net {a}", f"Net {a}"), (f"\\anon{{{a}}}{{{b}}}", a), (f"{{\\small%\n{a}}}", a),
            (f"{{\\ttfamily {self.number()[:2]}7}}", None), (f"9\\;[{a}]", f"9 [{a}]"), (f"\\textcolor{{red}}{{{a}}}", a),
            (f"\\add{{{a}}}", a), (f"{{\\color{{blue}} {a}}}", a), ("$\\hat\\vx$", "x"), (f"\\textbf\\ours{{}} {a}", f"Orange {a}"), ("\\SI{16}{\\rate}", "16 GB s−1"),
            ("\\qty{3}{\\watt\\per\\metre\\per\\kelvin}", "3 W m−1 K−1"), (f"\\shortstack{{{a}\\\\{b}}}", f"{a}/{b}"),
            (f"\\text{{{a}}}", a), (f"\\begin{{math}}\\begin{{aligned}}[t]{'k' if self.zh else a}\\end{{aligned}}\\end{{math}}", "k" if self.zh else a),
            (f"\\dm {a}", f"d0 {a}"), ("$\\dm+\\dm$", "d0+d0"), ("\\nr{}", "#1"),
        ]  # fmt: skip
        if not cell:
            c, d = self.word(), self.word()
            plain += [
                (f"\\textbf{{{a}\n% {c} {{\n{b}}}", self.joined(a, b)), (f"\\url{{https://ex.org/{b[:3]}%20x}}", f"https://ex.org/{b[:3]}%20x"),
                (f"{a}\\footnote{{{b}\n  % {c}\n{d}}}", a), (f"{a}\\\\*{b}", f"{a}/{b}"), (f"{a}\\\\*[2pt]\n{b}", f"{a}/{b}"),
            ]  # fmt: skip
        found = self.r.choice(plain)
        found = found[0], found[1] or found[0][11:14]
        if "\\footnote" in found[0]:
            self.notes.append(self.joined(b, d))
        return found

    def joined(self, left: str, right: str) -> str:
        return left + ("" if self.zh and left[-1] > "\u3400" and right[0] > "\u3400" else " ") + right

    def text(self, n: int, *, cell: bool = False) -> tuple[str, str]:
        tex, shown = self.piece(cell=cell)
        for _ in range(n - 1):
            more, seen = self.piece(cell=cell)
            hidden = self.word()
            joint = self.r.choice([" ", " ", "\n", f" % {hidden}\n", f"\n% {hidden} \\begin{{x}}\n", f"\n  % {hidden}\n  ", "%\n", "def"])
            if joint == "%\n":
                shown += seen
            elif joint == " ":
                shown += " " + seen
            else:
                shown = self.joined(shown, seen)
            tex += (f"\n\\newcommand{{\\new{'abcdefgh'[len(tex) % 8]}{hidden if not self.zh else 'x'}}}{{\\ref{{s}}}}\n" if joint == "def" else joint) + more
        return tex, shown

    def table(self) -> tuple[str, list[list[str]]]:
        r = self.r
        spec, joint, shown_joint = r.choice([
            ("r@{$\\pm$}l", "&", "±"), ("r@{ (}l<{)}", "&", " ("), ("r@{.}l", "&", "."), ("r@{[}l<{]}", "&", "["),
        ])  # fmt: skip
        end = {" (": ")", "[": "]"}.get(shown_joint, "")
        rows, grid = [], []
        for _ in range(r.randint(2, 5)):
            tex, shown = self.text(1, cell=True)
            if r.random() < 0.3:
                a, b = self.word(), self.word()
                tex, shown = r.choice([f"\\makecell{{{a}\\\\{b}}}", f"\\two{{{a}}}{{{b}}}", f"\\shortstack[l]{{{a}\\\\ {b}}}"]), f"{a}/{b}"
            value, small = self.number(), self.number()
            styled = r.choice([value, value, f"${value}$", f"\\textbf{{{value}}}", f"\\bf {value}", f"$\\mathbf{{{value}}}$"])
            last = self.word()
            before = r.choice(["", "", "", "\\rowcolor{gray} ", "\\midrule\n", "\\cmidrule(lr){1-2}", "\\addlinespace[2pt]\n", f"% {self.word()} & x \\\\\n"])
            after = r.choice([" \\\\\n", "\\\\", " \\\\[2pt]\n", f" \\\\ % {self.word()}\n", " \\\\ \\hline\n"])
            if r.random() < 0.2:
                last = f"[{last}]"
            if r.random() < 0.15:
                rows.append(f"{before}\\multicolumn{{4}}{{l}}{{{tex}}}{after}")
                grid.append([shown])
                continue
            middle = f"{styled} {joint} {small}" if r.random() < 0.8 else f"\\pair{{{styled}}}{{{small}}}"
            rows.append(f"{before}{tex} & {middle} & {last}{after}")
            grid.append([shown, value + shown_joint + small + end, last])
        return f"\\begin{{tabular}}{{l{spec}{r.choice(['c', 'R', '*{1}{R}'])}}}\n\\toprule\n{''.join(rows)}\\bottomrule\n\\end{{tabular}}", grid

    def lined(self) -> tuple[str, list[list[str]]]:
        r"""Cells with lines of their own (``\\`` after ``\centering`` in the cell or its column) and words beside a merged cell."""
        r, rows, grid = self.r, [], []
        below = False
        for left in range(r.randint(2, 5), 0, -1):
            a, b, c, d, e = (self.word() for _ in range(5))
            first = ("", "") if below else r.choice([(e, e), (f"\\multirow{{2}}{{*}}{{{e}}}", e), (f"\\multirow{{2}}{{*}}{{{e}}} ({d})", f"{e} ({d})")] if left > 1 else [(e, e)])
            below = first[0].startswith("\\multirow")
            end = r.choice(["\\\\", "\\\\ ", "\\\\[2pt]", "\\\\*", "\\\\\n"])
            second = r.choice([
                (f"\\centering {a}{end}{b}", f"{a}/{b}"), (f"{{\\raggedright {a}{end}{b}}} {c}", f"{a}/{b} {c}"), (f"{a}\\raggedleft{end}{b}", f"{a}/{b}"), (a, a),
                (f"\\textbf{{\\centering {a}{end}{b}}}", f"{a}/{b}"),
            ])  # fmt: skip
            third = r.choice([(f"{c}{end}{d}", f"{c}/{d}"), (f"\\arraybackslash {c}", c), (f"\\cell{{{c}{end}{d}}}", f"{c}/{d}"), ("", "")])
            value = self.number()
            rows.append(f"{first[0]} & {second[0]} & {third[0]} & {value}" + r.choice(["\\\\\n", "\\tabularnewline\n", " \\\\ \\hline\n"]))
            grid.append([first[1], second[1], third[1], value])
        return f"\\begin{{tabular}}{{lp{{3cm}}>{{\\centering}}p{{3cm}}r}}\n\\toprule\n{''.join(rows)}\\bottomrule\n\\end{{tabular}}", grid

    def caption(self, kind: str) -> tuple[str, str]:
        self.floats[kind] += 1
        name = {"figure": "图", "table": "表"}[kind] if self.zh else kind.capitalize()
        tex, shown = self.text(2, cell=True)
        return f"\\caption{{{tex}}}\\label{{{kind}{self.floats[kind]}}}", f"{name} {self.floats[kind]}{'　' if self.zh else ': '}{shown}"


def in_group(tex: str) -> str:
    return f"{{\\renewcommand{{\\thetable}}{{S\\arabic{{table}}}}\n{tex}\n}}"


def paper(seed: int) -> tuple[Writer, str, list[str], list[list[list[str]]]]:
    w = Writer(seed)
    body, paragraphs, grids = [HEAD], [], []
    for _ in range(5):
        kind = w.r.choice(["text", "text", "box", "list", "table", "table", "figure", "sub", "parts", "pair"])
        if kind == "text":
            tex, shown = w.text(w.r.randint(3, 8))
            paragraphs.append(shown)
        elif kind == "box":
            tex, shown = w.text(3)
            tex = f"\\begin{{minipage}}{{0.8\\linewidth}}\n{{\\bfseries {w.word()}}} {tex}\n\\end{{minipage}}"
            paragraphs.append(re.search(r"bfseries (\w+)", tex)[1] + " " + shown)
        elif kind == "list":
            items = [w.text(3) for _ in range(3)]
            tex = f"\\begin{{itemize}}{w.r.choice(['', '[leftmargin=*]'])}\n" + "\n".join(f"\\item {x}" for x, _ in items) + "\n\\end{itemize}"
            paragraphs += [shown for _, shown in items]
        elif kind == "table":
            inner, grid = w.table() if w.r.random() < 0.6 else w.lined()
            caption, shown = w.caption("table")
            tex = f"\\begin{{table}}[t]\n\\centering\n{caption}\n{inner}\n\\end{{table}}"
            if w.r.random() < 0.3:  # its form holds for this one only
                tex = in_group(tex)
                shown = re.sub(r"(\d+)", r"S\1", shown, count=1)
            paragraphs.append(shown)
            grids.append(grid)
        elif kind == "pair":  # a table and a picture in one float, each with a title of its own
            (inner, grid), (title, shown), (caption, last) = w.lined(), w.caption("table"), w.caption("figure")
            grids.append(grid)
            paragraphs += [shown, last]
            title = w.r.choice([title.replace("\\caption", "\\captionof{table}", 1), "\\captionsetup{type=table}" + title])
            inner = w.r.choice([inner + title, title + inner])
            inner = w.r.choice(["{%s}", "\\begin{center}%s\\end{center}", "\\begin{minipage}{5cm}\\begin{center}%s\\end{center}\\end{minipage}"]) % inner
            both = [inner, "\\begin{minipage}{5cm}\\includegraphics{a.png}" + caption + "\\end{minipage}"]
            tex = "\\begin{figure}\n" + "\\hfill\n".join(w.r.sample(both, 2)) + "\n\\end{figure}"
        elif kind == "parts":
            tex = ""
            for letter in "ab":
                (inner, grid), title = w.table(), w.word()
                grids.append(grid)
                paragraphs.append(f"({letter}) {title}")
                tex += f"\\begin{{subtable}}{{0.5\\linewidth}}\n\\caption{{{title}}}\n{inner}\n\\end{{subtable}}\\hfill\n"
            caption, shown = w.caption("table")
            tex = f"\\begin{{table}}\n{caption}\n{tex}\\end{{table}}" if w.r.random() < 0.5 else f"\\begin{{table}}\n{tex}{caption}\n\\end{{table}}"
            paragraphs.append(shown)
        else:
            picture = "\\includegraphics[width=\\linewidth]{a.png}"
            sub = w.word()
            inner = picture if kind == "figure" else f"\\subfloat[{sub}\\label{{sub{seed}}}]{{{picture}}}"
            paragraphs += [] if kind == "figure" else [f"(a) {sub}"]
            caption, shown = w.caption("figure")
            tex = f"\\begin{{figure}}\n\\centering\n{inner}\n{caption}\n\\end{{figure}}"
            paragraphs.append(shown)
        body.append(tex + "\n\n")
    return w, "".join(body), paragraphs, grids


def shown_text(node: ElementTree.Element) -> str:
    return "".join("/" if n.tag == W + "br" else n.text or "" for n in node.iter() if n.tag in (W + "t", M + "t", W + "br"))


def squeezed(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@pytest.mark.parametrize("seed", range(PAPERS))
def test_a_random_paper_arrives_whole(tmp_path: Path, seed: int) -> None:
    writer, body, paragraphs, grids = paper(seed)
    language = "zh-CN" if writer.zh else "en"
    prepared = Prepared(
        paper_id="W0001", paper_dir=tmp_path, rel_dir="papers/W0001",
        toml=PaperToml(id="W0001", title="T", paper_language=language, authors=[{"name": "A"}], keywords=[], sections=["main"]),
        template=SimpleNamespace(id="article-test"),
        bib=BibConfig(backend="bibtex", package="natbib", style="plainnat", cite_command="\\citep"), bib_fallback=False,
        values=ValuesResult(), cite=CiteReport(cited=[], bib_keys=[]), sanitize=SimpleNamespace(),
        disclosure=Disclosure(include=False, required=None), sources={"sections/main.tex": body},
        figure_data={"a.png": PNG}, sources_sha256="abc123",
    )  # fmt: skip
    result, data = export(prepared, timeout_s=60)
    assert result.ok and data is not None, (result.errors, body)
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        root = ElementTree.fromstring(archive.read("word/document.xml"))
        notes = ElementTree.fromstring(archive.read("word/footnotes.xml"))
    # pandoc lays sub-figures out in a table without rules of its own: its text counts as paragraphs
    own = [table for table in root.iter(W + "tbl") if next(table.iter(W + "drawing"), None) is None]
    tables = [[[squeezed(shown_text(c)) for c in row.findall(W + "tc")] for row in table.findall(W + "tr")] for table in own]
    assert tables == [[[squeezed(c) for c in row] for row in grid] for grid in grids], body
    inside = {id(p) for table in own for p in table.iter(W + "p")}
    found = [squeezed(shown_text(p)) for p in root.iter(W + "p") if id(p) not in inside]
    found = [text for text in found if text]
    found = found[next(n for n, text in enumerate(found) if text.endswith("Start")) + 1 :]
    assert sorted(found) == sorted(squeezed(text) for text in paragraphs), body
    assert [squeezed(shown_text(p)) for p in notes.iter(W + "p") if shown_text(p).strip()] == [squeezed(x) for x in writer.notes], body
    reported = [(w.code, w.token, w.detail) for w in result.warnings if w.code in LOSSES]
    assert [x for x in reported if "rowcolor" not in (x[1] or "")] == [], body
