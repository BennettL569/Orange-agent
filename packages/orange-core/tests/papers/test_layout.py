"""What the last build looks like (``orange_core.papers.layout``, docs/dev/WRITING.md §6a): pages of the main text,
what sticks out and its name, figures and fonts, the recorded facts and what the user reads of them."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import struct
import subprocess
import zlib
from collections.abc import Callable
from dataclasses import replace
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.literature import Library
from orange_core.papers import PaperService, layout
from orange_core.papers import build as build_mod
from orange_core.papers import events as pevents
from orange_core.papers.engine import discover_engine
from orange_core.papers.figures import write_provenance
from orange_core.papers.layout import PageLimit, page_facts, verdict, words_of
from orange_core.papers.model import LayoutFacts, LayoutIssue, LayoutPages, Paper
from orange_core.papers.templates import DEFAULT_TEMPLATES
from orange_core.papers.texlog import parse_log
from orange_core.papers.texscan import environments
from orange_core.resources import content_root
from orange_core.results.draw import Canvas
from orange_core.workspace import Workspace

from .conftest import record, work

needs_tex = pytest.mark.needs_tex
needs_xetex = pytest.mark.needs_tex("xelatex")

WIDE = r"\mbox{" + "incomprehensibilities" * 9 + "}"


class Sheet:
    """A paper whose sections, tables and figures a test writes, and its build."""

    def __init__(self, workspace: Workspace, **settings: Any) -> None:
        self.ws = workspace
        self.svc = PaperService(workspace)
        settings = {"title": "On widths", "authors": ["Ada Lovelace"], "paper_language": "en"} | settings
        self.paper = self.svc.create(**settings)
        self.folder = workspace.root / self.paper.dir
        self.dir = self.paper.dir

    def write(self, files: dict[str, str | bytes], *, sections: list[str], appendix: tuple[str, ...] = ()) -> None:
        for rel, content in files.items():
            path = self.folder / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode())
            if rel.startswith("figures/"):
                write_provenance(
                    path, script="", ledger_entries=[], runs=[], inputs=self.svc.figure_inputs(), generator="author"
                )
        toml = self.folder / "paper.toml"
        text = re.sub(r"(?ms)^sections = \[.*?\]", f"sections = {json.dumps(sections)}", toml.read_text("utf-8"))
        text = re.sub(r"(?ms)^appendix = \[.*?\]", f"appendix = {json.dumps(list(appendix))}", text)
        toml.write_text(text, encoding="utf-8")

    def build(self, **kwargs: Any) -> Any:
        result = self.svc.build(self.paper.id, **kwargs)
        assert result.ok, [(e.code, e.message) for e in result.errors]
        return result

    def view(self) -> dict[str, Any]:
        return self.svc.detail(self.paper.id)["format"]


def _own_template(workspace: Workspace, language: str = "en", *, columns: int = 1, packages: str = "", environments: tuple[str, ...] = ()) -> str:
    """A template of the user's own, made from the general one of the language."""
    folder = workspace.root / ".orange/templates/own"
    shutil.copytree(content_root() / "templates" / DEFAULT_TEMPLATES[language], folder)  # type: ignore[index]
    spec = (folder / "template.toml").read_text("utf-8")
    spec = re.sub(r"(?m)^id = .*$", f'id = "own"\nenvironments = {json.dumps(list(environments))}', spec)
    (folder / "template.toml").write_text(spec, encoding="utf-8")
    main = (folder / "main.tex").read_text("utf-8").replace("\\documentclass[", "\\documentclass[twocolumn," if columns == 2 else "\\documentclass[", 1)
    (folder / "main.tex").write_text(main.replace("@@ORANGE_PREAMBLE@@", packages + "\n@@ORANGE_PREAMBLE@@"), encoding="utf-8")
    return "own"


@pytest.fixture
def sheet(workspace: Workspace) -> Callable[..., Sheet]:
    return lambda **settings: Sheet(workspace, **settings)


def _brief(facts: LayoutFacts | None) -> list[tuple[Any, ...]]:
    assert facts is not None
    return [
        (i.code, i.kind, i.number or i.key, i.file and i.file.rsplit("/", 1)[-1], i.line) for i in facts.issues
    ]


# ============================================================================================
# pages
# ============================================================================================


def _mark(kind: str, part: str, page: int, *, y: float = 400, x: float = 72, column: int = 345) -> str:
    """A mark ``y`` points above the lower edge of a page whose text area is 72 … 672, 345 wide."""
    sp = [round(v * 65536) for v in (x, y, 672, 72, column, 345, 600)]
    return f"\\orangemark{{{kind}}}{{{part}}}{{{page}}}{{{','.join(map(str, sp))}}}\n"


def test_page_facts() -> None:
    marks = (
        _mark("float", "main", 2)
        + _mark("end", "main", 3, y=552)
        + _mark("float", "main", 5)
        + _mark("end", "back", 4)
        + _mark("end", "refs", 4)
        + _mark("float", "appendix", 8)
        + _mark("end", "appendix", 7)
    )
    # the references end on page 4, a figure of the text stands on page 5; the appendix never counts
    assert page_facts(marks, 8) == LayoutPages(total=8, main=5, with_references=5, text_end=3, used=0.2, columns=1)
    # a mark at the top of a page: the text ended on the page before, how far down is not known (\\clearpage)
    full = page_facts(_mark("end", "main", 3, y=671.5), 3)
    assert (full.main, full.text_end, full.used) == (2, 2, None)
    assert page_facts(_mark("end", "main", 1, y=671.5), 1).main == 1
    # a float at the top of the new page pushes the mark down: TeX says that it stands behind a break
    pushed = page_facts(_mark("break", "main", 3, y=500), 3)
    assert (pushed.main, pushed.text_end, pushed.used) == (2, 2, None)
    assert page_facts(_mark("break", "main", 3, column=160, x=260, y=500), 3).main == 3  # the second column of the page
    # two columns: the first one ends at its foot, the second one begins at the top of the same page
    left = page_facts(_mark("end", "main", 2, column=160, y=372), 2)
    right = page_facts(_mark("end", "main", 2, column=160, x=260, y=672), 2)
    assert (left.main, left.used, left.columns) == (2, 0.25, 2)
    assert (right.main, right.used, right.columns) == (2, None, 2)
    assert page_facts("\\relax\n", 4) == LayoutPages(total=4)
    # marks are on, but the last ones were put out with no page, since nothing followed: they belong to the last page
    on = "\\orangemark{on}{}{}{}\n"
    assert page_facts(on, 4) == LayoutPages(total=4, main=4, with_references=4, text_end=4)
    assert page_facts(on + _mark("end", "main", 2), 4).with_references == 4


_ENDS = {
    "paragraph": "Last sentence of the paper, long enough to fill more than one line of a column in any of the classes "
    "tried here, I think.\\truth",
    "list": "\\begin{itemize}\\item one\\item two\\truth\\end{itemize}",
    "formula": "Some words\n\\begin{equation}a=b\\truth\\end{equation}",
}


def _latex(folder: Path, program: str, text: str) -> str:
    """``main.aux`` of a document compiled once."""
    (folder / "main.tex").write_text(text, encoding="utf-8")
    tool = discover_engine("texlive", program=program).programs[program]
    subprocess.run([tool, "-interaction=batchmode", "main.tex"], cwd=folder, capture_output=True, timeout=300, check=False)
    return (folder / "main.aux").read_text(encoding="utf-8", errors="replace")


@pytest.mark.parametrize("columns", [1, 2])
@pytest.mark.parametrize(
    "program", [pytest.param("pdflatex", marks=needs_tex), pytest.param("xelatex", marks=needs_xetex)]
)
def test_the_page_of_the_last_main_text_is_right_at_every_height(tmp_path: Path, program: str, columns: int) -> None:
    """The text ends at 20 heights near the foot of a page; a second mark inside the text says the true page."""
    option = "[twocolumn]" if columns == 2 else ""
    body, heights = [], range(24, 44)
    for end in _ENDS.values():
        for left in heights:
            body.append("\\clearpage\\makeatletter\\gdef\\orange@part{main}\\makeatother\n")
            if columns == 2 and left % 2:
                body.append("\\noindent\\vbox to \\textheight{\\hbox{x}\\vfil}\\par\\newpage\n")
            body.append("\\noindent\\hbox{y}\\par\\nointerlineskip\\nobreak")
            body.append(f"\\vbox to \\dimexpr\\textheight-\\topskip-{left}pt{{}}\\par\n{end}\n")
            body.append(layout.part("refs") + "\\section*{References}\\noindent [1] Something.\\par\n" + layout.part("done"))
    aux = _latex(
        tmp_path,
        program,
        f"\\documentclass{option}{{article}}\n{layout.PAGE_MARKS}"
        "\\makeatletter\\newcommand\\truth{\\orange@mark{truth}}\\makeatother\n"
        f"\\begin{{document}}\n{''.join(body)}\\end{{document}}\n",
    )
    cases = re.findall(r"(?s)(.*?\\orangemark\{end\}\{refs\}[^\n]*\n)", aux)
    assert len(cases) == len(_ENDS) * len(heights)
    wrong = []
    for n, case in enumerate(cases):
        true_page = int(re.findall(r"\\orangemark\{truth\}\{main\}\{(\d+)\}", case)[-1])
        end_page = int(re.findall(r"\\orangemark\{end\}\{main\}\{(\d+)\}", case)[-1])
        if not end_page == true_page == page_facts(case, None).text_end:  # a plain \\write is carried over
            wrong.append((n, true_page, end_page))
    assert not wrong


@pytest.mark.parametrize("columns", [1, 2])
@pytest.mark.parametrize(
    "program", [pytest.param("pdflatex", marks=needs_tex), pytest.param("xelatex", marks=needs_xetex)]
)
def test_a_break_ends_the_main_text_also_when_the_next_page_begins_with_a_table(
    tmp_path: Path, program: str, columns: int
) -> None:
    body = []
    breaks = ("\\clearpage", "\\newpage", "\\pagebreak")
    for text, command in product(("", "\\vspace*{.8\\textheight}", "\\vspace*{.95\\textheight}"), breaks):
        for where in ("t", "h"):
            body.append("\\clearpage\\makeatletter\\gdef\\orange@part{main}\\makeatother\n")
            body.append(f"{text}\n{_ENDS['paragraph']}\n\n{command}\n{layout.part('back')}\\section{{Reproducibility}}\n")
            body.append(f"Words.\n\\begin{{table}}[{where}]\\centering x\\caption{{T}}\\end{{table}}\nMore words.\n\n{layout.part('refs')}")
    aux = _latex(
        tmp_path,
        program,
        f"\\documentclass{'[twocolumn]' if columns == 2 else ''}{{article}}\n{layout.PAGE_MARKS}"
        "\\makeatletter\\newcommand\\truth{\\orange@mark{truth}}\\makeatother\n"
        f"\\begin{{document}}\n{''.join(body)}\\end{{document}}\n",
    )
    cases = re.findall(r"(?s)(.*?\\orangemark\{end\}\{back\}[^\n]*\n)", aux)
    assert len(cases) == 18
    true_pages = [int(re.findall(r"\\orangemark\{truth\}\{main\}\{(\d+)\}", case)[-1]) for case in cases]
    assert [page_facts(case, None).main for case in cases] == true_pages


@needs_tex
def test_old_latex_has_no_marks_and_the_pages_are_not_counted(tmp_path: Path) -> None:
    aux = _latex(
        tmp_path,
        "pdflatex",
        f"\\documentclass{{article}}\n\\let\\ReadonlyShipoutCounter\\undefined\n{layout.PAGE_MARKS}"
        f"\\begin{{document}}Text.\n{layout.part('back')}{layout.part('done')}\\end{{document}}\n",
    )
    assert "\\end{document}" not in aux and "orangemark" not in aux
    pages = page_facts(aux, 1)
    assert pages == LayoutPages(total=1)
    assert verdict(LayoutFacts(pages=pages), PageLimit(general=True)) == "not_counted"
    assert (tmp_path / "main.pdf").is_file()


_RICH = {
    "sections/abstract.tex": "We measure widths.\n",
    "sections/introduction.tex": r"""\section{Introduction}
Words before the floats, as in every paper.

\begin{table}[t]
\caption{Full width}\label{tab:full}
\begin{tabular*}{\textwidth}{@{\extracolsep{\fill}}ll}
a & b\\
\end{tabular*}
\end{table}

\begin{figure}[ht]
\caption{The picture is the last thing in the float}\label{fig:last}
\centering
\includegraphics[width=.5\linewidth]{figures/plot.png}
\end{figure}

\begin{table*}[t]
\begin{tabular}{l}a\\\end{tabular}
\caption{Below}
\end{table*}
See Figure~\ref{fig:last}.
\begin{itemize}
\item a list at the end
\end{itemize}
""",
    "sections/method.tex": "\\section{Method}\nIt works as follows.\n\\begin{equation}a=b\\end{equation}\n",
    "sections/acknowledgements.tex": "We thank everybody.\n",
    "sections/proofs.tex": "\\section{Proofs}\nClear.\n",
}


@pytest.mark.parametrize(
    "language", [pytest.param("en", marks=needs_tex), pytest.param("zh-CN", marks=needs_xetex)]
)
@pytest.mark.parametrize("columns", [1, 2])
def test_the_marks_change_nothing_on_the_page(
    workspace: Workspace, sheet: Callable[..., Sheet], monkeypatch: pytest.MonkeyPatch, language: str, columns: int
) -> None:
    from pypdf import PdfReader

    thanks = columns == 1
    own = {"template": _own_template(workspace, language, columns=columns)} if columns == 2 else {}
    s = sheet(paper_language=language, **own)
    listed = ["abstract", "introduction", "method", *(["acknowledgements"] if thanks else [])]
    s.write(_RICH | {"figures/plot.png": _png(600, 300)}, sections=listed, appendix=("proofs",))

    def contents() -> list[bytes]:
        reader = PdfReader(s.folder / "build/main.pdf")
        return [page.get_contents().get_data() for page in reader.pages]  # type: ignore[union-attr]

    first = s.build()
    marked = contents()
    assert "orangemark" in (s.folder / "build/main.aux").read_text("utf-8")
    assert first.format.pages.main is not None
    s.build()
    assert s.svc.get(s.paper.id).last_build.pdf_sha256 == first.pdf_sha256  # the same sources, the same bytes
    render = build_mod.render_main
    monkeypatch.setattr(build_mod, "render_main", lambda *a, **k: render(*a, **(k | {"marks": False})))
    assert s.build().sources_sha256 == first.sources_sha256  # no paper is outdated because of the marks
    assert "orangemark" not in (s.folder / "build/main.aux").read_text("utf-8")
    assert contents() == marked


@needs_tex
def test_a_float_after_the_references_still_belongs_to_the_main_text(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    page = "\\begin{figure}[p]\\rule{1cm}{.7\\textheight}\\caption{F}\\end{figure}\n"
    s.write(
        {
            "sections/introduction.tex": f"\\section{{One}}\nText.\n{page * 2}",
            "sections/proofs.tex": f"\\section{{Proofs}}\nClear.\n{page}",
        },
        sections=["introduction"],
        appendix=("proofs",),
    )
    pages = s.build().format.pages
    assert pages.text_end == 1
    assert pages.main is not None and pages.main > 1
    assert pages.total > pages.main
    assert s.view()["verdict"] == "no_venue"


@needs_tex
@pytest.mark.parametrize(
    ("columns", "packages", "environment"),
    [
        (2, "", "table*[t]"),
        (1, "\\usepackage{rotating}", "sidewaystable[p]"),
        (1, "\\usepackage{float}\\newfloat{listing}{tbp}{lol}", "listing[p]"),
    ],
)
def test_every_kind_of_float_of_the_main_text_counts(
    workspace: Workspace, sheet: Callable[..., Sheet], columns: int, packages: str, environment: str
) -> None:
    name, _, place = environment.partition("[")
    template = _own_template(workspace, columns=columns, packages=packages, environments=(name,) if "*" not in name else ())
    s = sheet(template=template)
    body = f"\\begin{{{name}}}[{place}\\caption{{Late}}\\begin{{tabular}}{{l}}a\\end{{tabular}}\\end{{{name}}}\n"
    s.write(
        {"sections/introduction.tex": f"\\section{{One}}\nWords.\n\n{body}", "sections/acknowledgements.tex": "Thanks.\n"},
        sections=["introduction", "acknowledgements"],
    )
    pages = s.build().format.pages
    assert (pages.text_end, pages.main, pages.total, pages.columns) == (1, 2, 2, columns)


@needs_tex
def test_acknowledgements_do_not_count_and_a_page_break_hides_how_far_the_text_goes(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    s.write(
        {
            "sections/introduction.tex": "\\section{One}\nWords.\n\\clearpage\n",
            "sections/acknowledgements.tex": "We thank everybody.\n\\clearpage\nAnd all others.\n",
        },
        sections=["introduction", "acknowledgements"],
    )
    pages = s.build().format.pages
    assert (pages.main, pages.text_end, pages.with_references, pages.total) == (1, 1, 3, 3)
    assert pages.used is None and "used_percent" not in s.view()["pages"]


@needs_tex
def test_a_full_last_page_with_nothing_behind_it_is_counted(sheet: Callable[..., Sheet]) -> None:
    """The mark moves to a next page that is never put out."""
    s = sheet()
    lines = "A short line of the paper.\n\n" * 39
    s.write(
        {"sections/introduction.tex": f"\\section{{One}}\n{lines}\\medskip\nThe loss is\n\\begin{{equation}}\na=b.\n\\end{{equation}}\n"},
        sections=["introduction"],
    )
    pages = s.build().format.pages
    assert pages.main == pages.text_end == pages.with_references == pages.total == 1


# ============================================================================================
# what sticks out
# ============================================================================================


@pytest.mark.parametrize(
    "language", [pytest.param("en", marks=needs_tex), pytest.param("zh-CN", marks=needs_xetex)]
)
def test_the_last_paragraph_of_every_section_is_reported_with_its_own_file_and_line(
    sheet: Callable[..., Sheet], language: str
) -> None:
    s = sheet(paper_language=language)
    s.write(
        {
            "sections/abstract.tex": f"First.\n\nThe abstract ends with {WIDE}\n",
            "sections/introduction.tex": f"\\section{{One}}\nText.\n\nThe first one ends with {WIDE}\n",
            "sections/method.tex": f"\\section{{Two}}\nText.\n\n\nSee Section~\\ref{{sec:end}}, the middle\none ends with {WIDE}",
            "sections/results.tex": f"\\section{{Three}}\\label{{sec:end}}\nThe last one of them all ends here, with {WIDE}\n\n",
            "sections/proofs.tex": f"\\section{{Four}}\nProofs end with {WIDE}\n",
        },
        sections=["abstract", "introduction", "method", "results"],
        appendix=("proofs",),
    )
    result = s.build()
    found = {(i["file"].rsplit("/", 1)[-1], i["line"]): i for i in s.view()["issues"]}
    assert {k: i["what"][:42] for k, i in found.items()} == {
        ("abstract.tex", 3): "The abstract ends with incomprehensibiliti",
        ("introduction.tex", 4): "The first one ends with incomprehensibilit",
        ("method.tex", 5): "See Section 3, the middle one ends with …",
        ("results.tex", 2): "The last one of them all ends here, …",
        ("proofs.tex", 2): "Proofs end with incomprehensibilitiesincom",
    }
    assert all(i["code"] == "too_wide" and i["kind"] == "paragraph" and i["mm"] > 20 for i in found.values())
    # one place for each finding: they are no warnings of the build as well
    assert not [w for w in result.warnings if w.code == "overfull_box"]


@needs_tex
def test_each_thing_is_named_and_reported_once(sheet: Callable[..., Sheet]) -> None:
    s = sheet(title="A title with " + "incomprehensibilities" * 7)
    wide = "x+" * 120 + "x"
    s.write(
        {
            "tables/runs.tex": f"% made by Orange\n\\begin{{tabular}}{{ll}}\n{WIDE} & b\\\\\n\\end{{tabular}}\n",
            "sections/introduction.tex": f"""\\section{{One}}
Text before
\\begin{{equation}}\\label{{eq:w}}
{wide}
\\end{{equation}}
\\[ {wide} \\]
\\begin{{table}}[t]
\\caption[short]{{Runs of \\emph{{all}} variants, see Table~\\ref{{tab:b}}}}\\label{{tab:a}}
\\input{{tables/runs}}
\\end{{table}}
\\begin{{table}}[t]
\\begin{{tabular}}{{p{{1cm}}}}
\\texttt{{averylongcommandwithoutaplacetobreakit}}\\\\
\\end{{tabular}}
\\caption{{Cell}}\\label{{tab:b}}
\\end{{table}}
\\begin{{figure}}[t]
\\rule{{1cm}}{{1.2\\textheight}}
\\caption{{Tower}}\\label{{fig:t}}
\\end{{figure}}

\\begin{{tabular}}{{l}}
{WIDE}\\\\
\\end{{tabular}}

\\noindent\\hbox to \\dimexpr\\linewidth+1pt{{a\\hfil b}}
""",
        },
        sections=["introduction"],
    )
    result = s.build()
    found = _brief(result.format)
    assert len(found) == len(set(found))
    assert set(found) == {
        ("too_wide", "title", None, None, None),
        ("too_wide", "formula", "1", "introduction.tex", 3),
        ("too_wide", "formula", None, "introduction.tex", 6),
        ("too_wide", "table", "1", "introduction.tex", 7),
        ("too_wide", "table", "2", "introduction.tex", 11),
        ("too_wide", "table", None, "introduction.tex", 22),
        ("too_tall", "figure", "1", "introduction.tex", 17),
    }
    whats = {(i["kind"], i.get("number")): (i.get("what"), i.get("inner")) for i in s.view()["issues"]}
    assert whats["table", "1"] == ("Runs of all variants, see Table 2", None)
    assert whats["table", "2"] == ("Cell", True)  # the text is too wide for its cell, not the table for the page
    assert whats["figure", "1"] == ("Tower", None)
    assert whats["formula", "1"] == (None, None)
    # less than 1 mm stays a warning of the build
    assert len([w for w in result.warnings if w.code == "overfull_box"]) == 1


@needs_tex
def test_text_next_to_a_display_is_text(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    s.write(
        {
            "sections/introduction.tex": f"""\\section{{One}}
The weights are {WIDE}
\\begin{{equation}}\\label{{eq:w}}
a = b
\\end{{equation}}
where the first part is {WIDE} again
\\[ c = d \\]
and so on.
""",
        },
        sections=["introduction"],
    )
    assert _brief(s.build().format) == [
        ("too_wide", "paragraph", None, "introduction.tex", 6), ("too_wide", "paragraph", None, "introduction.tex", 2),
    ]  # fmt: skip
    assert [i["what"][:23] for i in s.view()["issues"]] == ["where the first part is", "The weights are incompr"]


@needs_tex
def test_the_statement_on_the_use_of_ai_is_named(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    s.write({"sections/introduction.tex": "\\section{One}\nWords.\n"}, sections=["introduction"])
    toml = s.folder / "paper.toml"
    name = "incomprehensibilities" * 9
    toml.write_text(f'{toml.read_text("utf-8")}\n[disclosure]\nstatement = "We used {name} to polish the text."\n', encoding="utf-8")
    assert _brief(s.build().format) == [("too_wide", "statement", None, None, None)]


@needs_tex
def test_one_of_two_pictures_side_by_side_is_named_itself(sheet: Callable[..., Sheet]) -> None:
    s = sheet()

    def part(name: str, width: str) -> str:
        return (
            f"\\begin{{minipage}}{{.45\\linewidth}}\n\\includegraphics[width={width}\\linewidth]{{figures/a.png}}\n"
            f"\\caption{{{name}}}\\label{{fig:{name}}}\n\\end{{minipage}}\n"
        )

    s.write(
        {
            "figures/a.png": _png(3000, 300),
            "sections/introduction.tex": "\\section{One}\nWords.\n\n\\begin{figure}[t]\n" + part("Left", "1.5") + part("Right", "1")
            + "\\end{figure}\n",
        },
        sections=["introduction"],
    )  # fmt: skip
    assert _brief(s.build().format) == [("too_wide", "figure", "1", "introduction.tex", 5)]
    assert s.view()["issues"][0]["what"] == "Left"


@needs_tex
def test_a_file_within_a_section_is_named_itself(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    s.write(
        {
            "sections/introduction.tex": "\\section{One}\n\\begin{table}[t]\n\\begin{tabular}{l}a\\end{tabular}\n\\end{table}\n"
            "\\input{sections/parts/first}\n",
            "sections/parts/first.tex": f"Nothing here.\n\nThe part ends with {WIDE}\n",
            "sections/method.tex": "\\section{Two}\nText.\n\n\\input{tables/plain}\n",
            "tables/plain.tex": f"% made by Orange\n\\begin{{tabular}}{{l}}\n{WIDE}\\\\\n\\end{{tabular}}\n",
        },
        sections=["introduction", "method"],
    )
    assert set(_brief(s.build().format)) == {
        ("too_wide", "paragraph", None, "first.tex", 3),
        ("too_wide", "table", None, "plain.tex", 2),
    }


@needs_tex
def test_a_wide_entry_of_the_reference_list_is_named_by_its_key(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    library = Library.for_workspace(s.ws)
    for key, title in (("narrow2020", "Short"), ("wide2021", "incomprehensibilities" * 9)):
        doi = f"10.1000/{key}"
        library.add(work(doi, title, retracted=False), citekey=key, verification=record(f"doi:{doi}"))
    s.write(
        {"sections/introduction.tex": "\\section{One}\nAs shown [@narrow2020; @wide2021].\n"}, sections=["introduction"]
    )
    assert _brief(s.build().format) == [("too_wide", "reference", "wide2021", None, None)]


def _sources(**texts: str) -> Any:
    """What ``layout`` reads of a prepared build."""
    main = "\\documentclass{article}\n\\begin{document}\n\\maketitle\n" + "".join(
        f"\\input{{sections/{name}}}\n" for name in texts
    ) + "\\orangepart{back}\n\\end{document}\n"
    return SimpleNamespace(
        paper_id="W0001", rel_dir="papers/W0001", generated={"main.tex": main}, figure_data={},
        sources={f"sections/{name}.tex": text for name, text in texts.items()},
    )  # fmt: skip


def test_boxes_are_found_from_the_log_alone() -> None:
    """No TeX: the forms of the log that :func:`examine` tells apart."""
    prepared = _sources(
        one="\\section{One}\nA first\nparagraph.\n\n\\begin{align}\na\\label{eq:a}\\\\\nb\\label{eq:b}\n\\end{align}\n",
        two="\\section{Two}\n% \\begin{table}\nlast words\n",
    )
    log = r"""(./main.tex
Overfull \hbox (28.45274pt too wide) in paragraph at lines 3--3
 []\OT1/cmr/bx/n/17 Title

(./sections/one.tex
Overfull \hbox (30.0pt too wide) in paragraph at lines 3--1
[]\OT1/cmr/m/n/10 keywords

Overfull \hbox (40.10876pt too wide) in paragraph at lines 2--3
[]\OT1/cmr/m/n/10 words

Overfull \hbox (2.0pt too wide) in paragraph at lines 2--3
[]\OT1/cmr/m/n/10 words

Overfull \hbox (50.0pt too wide) detected at line 8
[]

) (./sections/two.tex [1]
Overfull \vbox (60.0pt too high) has occurred while \output is active []


[2])
Overfull \hbox (70.0pt too wide) in paragraph at lines 3--6
[]\OT1/cmr/m/n/10 words
)
Output written on main.pdf (2 pages, 1 bytes).
"""
    report = parse_log(log, file_map={"./main.tex": "papers/W0001/main.tex", "./sections/one.tex": "papers/W0001/sections/one.tex",
                                      "./sections/two.tex": "papers/W0001/sections/two.tex"})  # fmt: skip
    aux = "\\newlabel{eq:a}{{1}{1}}\n\\newlabel{eq:b}{{2}{1}}\n"
    found = [
        (i.code, i.kind, i.number, i.file and i.file[-7:], i.line, i.page, i.mm)
        for _, i in layout._boxes(prepared, report, aux, "")
    ]
    assert found == [
        ("too_wide", "title", None, None, None, None, 10.0),
        ("too_wide", "title", None, None, None, None, 10.5),  # the keywords, ended by the first section
        ("too_wide", "paragraph", None, "one.tex", 2, None, 14.1),
        ("too_wide", "formula", None, "one.tex", 5, None, 17.6),  # two numbers: TeX does not say which
        ("too_tall", "page", None, None, None, 2, 21.1),
        ("too_wide", "paragraph", None, "two.tex", 3, None, 24.6),
    ]


def test_parentheses_in_the_words_of_a_box_do_not_lead_to_another_file() -> None:
    log = r"""(./main.tex (./sections/one.tex
Underfull \hbox (badness 10000) in paragraph at lines 1--2
[]\OT1/cmr/m/n/10 (Wan2.2-5B, 30 blocks; all at
 []


Overfull \hbox (30.0pt too wide) in paragraph at lines 3--4
\OT1/cmr/m/n/10 in our lab-o-ra-tory) and (the set-tings in) configs.yaml) (./sections/three.tex
 []

) (./sections/two.tex
Overfull \hbox (40.0pt too wide) in alignment at lines 5--6
[] [] []
 []

Overfull \vbox (60.0pt too high) detected at line 7
 []

) (./sections/four.tex
Overfull \hbox (9.0pt too wide) detected at line 8

 []

) (./sections/five.tex
Overfull \hbox (9.0pt too wide) detected at line 9
a log that does not end as TeX ends it
./sections/five.tex:10: Undefined control sequence.
"""
    boxes = [(w.file, w.line, w.in_paragraph, w.has_text) for w in parse_log(log).warnings]
    assert boxes == [
        ("sections/one.tex", 1, True, True), ("sections/one.tex", 3, True, True), ("sections/two.tex", 5, False, False),
        ("sections/two.tex", 7, False, False), ("sections/four.tex", 8, False, False), ("sections/five.tex", 9, False, True),
    ]  # fmt: skip
    assert [(e.file, e.line) for e in parse_log(log).errors] == [("sections/five.tex", 10)]  # no error is lost


def test_the_number_of_a_thing_is_no_word() -> None:
    """A ``\\tag`` may hold anything; the facts hold no word of the paper."""
    numbers = ["3", "2.1a", "A.4", "S-2", "B", "XVII", "Lovelace", "Ada", "C1a2b"]
    aux = "".join(f"\\newlabel{{k{n}}}{{{{{number}}}{{1}}}}\n" for n, number in enumerate(numbers))
    assert list(layout.label_numbers(aux).values()) == numbers[:6]


def test_environments_ignore_comments_and_find_displays() -> None:
    text = "% \\begin{table}\n\\begin{figure}\n\\begin{center}\n\\[ a \\\\[2pt] b \\]\n\\end{center}\n\\end{figure}\n\\begin{open}\n"
    assert [(e.name, e.first, e.last) for e in environments(text)] == [("\\[", 4, 4), ("center", 3, 5), ("figure", 2, 6)]


def test_words_of_a_thing() -> None:
    def words(text: str, kind: str = "paragraph", line: int = 1) -> str | None:
        return words_of(LayoutIssue(code="too_wide", kind=kind, line=line), text, {"fig:a": "4"})

    assert words("In Fig.~\\ref{fig:a} we \\emph{see} \\ov{R1.acc.test} \\%, [@smith2020] and\nmuch more of it all") == (
        "In Fig. 4 we see … %, and …"
    )
    assert words("Short \\citep[see][p.~3]{smith2020} text.\n\nNext.") == "Short text."
    assert words("这是一个很长的段落，用来检查中文的首字。") == "这是一个很长的段落，用来检查中文…"
    assert words("\\begin{table}\n\\caption{" + "word " * 30 + "}\n\\end{table}", "table") == ("word " * 30)[:59].rstrip() + "…"
    assert words("\\begin{table}\n\\end{table}", "table") is None
    assert words("\\begin{figure}\\begin{minipage}{1cm}a\\end{minipage}\n\\caption*{Whole}\\end{figure}", "figure") == "Whole"
    # no names of environments, no floats within the paragraph, … for a formula
    assert words("\\end{equation} where\n\\begin{figure}[t]\\caption{No}\\end{figure}\n$a$ is\n\\begin{align*}b\\end{align*}\nso") == (
        "where a is … so"
    )
    assert words("\\begin{theorem}[Hopf] All of \\[a\\] it.\n\\orangepart{done}\n\\end{document}") == "All of … it."
    assert words("", "table", 9) is None


# ============================================================================================
# figures and fonts
# ============================================================================================


def _png(width: int, height: int) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    head = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
    rows = zlib.compress((b"\x00" + b"\x80" * width) * height)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", rows) + chunk(b"IEND", b"")


def _chart(width: float = 360, *, size: float = 7, small: float = 4) -> bytes:
    """An Orange chart: labels of ``size``, and a few characters of ``small`` (an index)."""
    canvas = Canvas(width, 200)
    canvas.text(20, 100, "an axis with a rather long name", size)
    canvas.text(20, 50, "ij", small)
    return canvas.to_pdf(title="chart")


def _old_chart(width: float) -> bytes:
    """The same of an Orange that could not embed the font yet."""
    data = _chart(width)
    for new, old in ((b"(Orange chart 2)", b"(Orange chart 1)"), (b"/BaseFont /OrangeChartSans", b"/BaseFont /Helvetica"), (b"/FontDescriptor 7 0 R", b"")):
        assert data.count(new) == 1
        data = data.replace(new, old.ljust(len(new)))
    return data


def _type3_figure() -> bytes:
    """A PDF figure like the ones of matplotlib's defaults: its only font is Type 3."""
    from pypdf import PdfReader, PdfWriter
    from pypdf.generic import DictionaryObject, NameObject

    writer = PdfWriter(clone_from=PdfReader(io.BytesIO(_chart(200, size=10, small=10))))
    fonts: Any = writer.pages[0]["/Resources"]["/Font"]  # type: ignore[index]
    fonts[NameObject("/F1")] = writer._add_object(
        DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type3"),
                          NameObject("/Name"): NameObject("/DejaVu")})
    )  # fmt: skip
    writer.add_metadata({"/Producer": "drawn by hand"})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@pytest.mark.parametrize(
    "language", [pytest.param("en", marks=needs_tex), pytest.param("zh-CN", marks=needs_xetex)]
)
def test_figures_as_they_are_printed(sheet: Callable[..., Sheet], language: str) -> None:
    s = sheet(paper_language=language)

    def figure(name: str, width: str) -> str:
        label = name.split(".")[0]
        return (
            f"\\begin{{figure}}[ht]\\centering\n\\includegraphics[width={width}]{{figures/{name}}}\n"
            f"\\caption{{About {label}}}\\label{{fig:{label}}}\\end{{figure}}\n\n"
        )

    s.write(
        {
            "figures/small.pdf": _old_chart(360),
            "figures/large.pdf": _old_chart(361),
            "figures/new.pdf": _chart(362),
            "figures/type3.pdf": _type3_figure(),
            "figures/fine.png": _png(1200, 600),
            "figures/coarse.png": _png(200, 100),
            "figures/twin1.png": _png(210, 100),
            "figures/twin2.png": _png(210, 100),
            "sections/introduction.tex": "\\section{One}\nText.\n\n"
            + figure("small.pdf", "88mm")
            + figure("large.pdf", "127mm")
            + figure("type3.pdf", "60mm")
            + figure("new.pdf", "127mm")
            + figure("fine.png", "100mm")
            + figure("coarse.png", "50.8mm")
            + figure("twin1.png", "30mm")
            + figure("twin2.png", "50mm"),
        },
        sections=["introduction"],
    )
    facts = s.build().format
    assert facts is not None and facts.unchecked == ()
    dump = [i.model_dump(exclude_none=True, exclude={"file", "line", "chart_sha256"}) for i in facts.issues]
    drawn = {i.chart: i.chart_sha256 for i in facts.issues if i.chart}
    assert drawn == {name: hashlib.sha256((s.folder / name).read_bytes()).hexdigest() for name in ("figures/small.pdf", "figures/large.pdf")}
    page = next(i.page for i in facts.issues if i.kind == "picture")
    helvetica = {"code": "font_not_embedded", "kind": "figure", "font": "Helvetica"}
    assert dump == [
        helvetica | {"number": "1", "chart": "figures/small.pdf", "width_mm": 88},
        helvetica | {"number": "2", "chart": "figures/large.pdf"},
        {"code": "font_type3", "kind": "figure", "number": "3", "font": "DejaVu"},
        {"code": "low_resolution", "kind": "figure", "number": "6", "dpi": 100},
        {"code": "low_resolution", "kind": "picture", "key": "figures/twin1.png, figures/twin2.png", "page": page, "dpi": 107},
        # 7 pt in a drawing of 127 mm, printed 88 mm wide; the two characters of 4 pt do not count
        {"code": "small_text", "kind": "figure", "number": "1", "pt": 4.8, "width_mm": 88, "chart": "figures/small.pdf"},
    ]
    assert [i["what"] for i in s.view()["issues"] if i["kind"] == "figure"] == [
        "About small", "About large", "About type3", "About coarse", "About small",
    ]  # fmt: skip


def _pages(*pages: bytes) -> bytes:
    from pypdf import PdfReader, PdfWriter

    writer = PdfWriter()
    for page in pages:
        writer.append(PdfReader(io.BytesIO(page)))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


@needs_tex
def test_other_pages_and_other_uses_of_a_figure(sheet: Callable[..., Sheet]) -> None:
    s = sheet()

    def figure(name: str, option: str) -> str:
        return f"\\begin{{figure}}[ht]\n\\includegraphics[{option}]{{figures/{name}}}\n\\caption{{F}}\\end{{figure}}\n\n"

    s.write(
        {
            "figures/two.pdf": _pages(_chart(300, size=20, small=20), _chart(360)),
            "figures/again.pdf": _chart(361),
            "sections/introduction.tex": "\\section{One}\nText.\n\n"
            + figure("two.pdf", "page=2,width=60mm")
            + figure("again.pdf", "width=150mm")
            + figure("again.pdf", "width=50mm"),
        },
        sections=["introduction"],
    )
    facts = s.build().format
    assert facts is not None and facts.unchecked == ()
    small = [(i.kind, i.key, i.line, i.width_mm) for i in facts.issues if i.code == "small_text"]
    # the same file in two places: Orange does not know which of them is the small one, only its page
    assert small == [("picture", "figures/again.pdf", None, 50), ("figure", None, 4, 60)]


@needs_tex
def test_a_figure_that_is_not_found_in_the_pdf_is_not_called_fine(
    sheet: Callable[..., Sheet], monkeypatch: pytest.MonkeyPatch
) -> None:
    s = sheet()
    s.write(
        {
            "figures/a.pdf": _chart(),
            "sections/introduction.tex": "\\section{One}\nText.\n\n\\includegraphics[width=50mm]{figures/a.pdf}\n",
        },
        sections=["introduction"],
    )
    assert s.build().format.unchecked == ()
    unlike = iter(range(1000))
    monkeypatch.setattr(layout, "_digest", lambda data: str(next(unlike)))
    assert s.build().format.unchecked == ("figures",)


def test_drawings_within_drawings_do_not_hold_up_the_build() -> None:
    """A file of 2 KB can ask for hours of work: 20 uses of a drawing on each of 7 levels."""
    from pypdf import PdfWriter
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject, StreamObject

    writer = PdfWriter()
    page = writer.add_blank_page(200, 200)
    box = ArrayObject(NumberObject(n) for n in (0, 0, 200, 200))
    inner = None
    for _ in range(8):
        form = StreamObject()
        form._data = b"/X Do\n" * 20 if inner else b"0 0 1 1 re f /Tf\n"
        names = {NameObject("/X"): inner} if inner else {}
        form.update({NameObject("/Subtype"): NameObject("/Form"), NameObject("/BBox"): box,
                     NameObject("/Resources"): DictionaryObject({NameObject("/XObject"): DictionaryObject(names)})})  # fmt: skip
        inner = writer._add_object(form)
    page[NameObject("/Contents")] = inner
    page[NameObject("/Resources")] = inner.get_object()["/Resources"]  # type: ignore[union-attr]
    out = io.BytesIO()
    writer.write(out)
    read = layout._Reader(out.getvalue(), {})
    assert not read.complete and read.steps <= layout._MAX_STEPS + 1000


@needs_tex
def test_a_figure_that_cannot_be_read_does_not_fail_the_build(
    sheet: Callable[..., Sheet], monkeypatch: pytest.MonkeyPatch
) -> None:
    s = sheet()
    s.write(
        {"sections/introduction.tex": f"\\section{{One}}\nWide {WIDE}.\n"}, sections=["introduction"]
    )

    def broken(*args: Any) -> Any:
        raise RuntimeError("a PDF that pypdf does not read")

    monkeypatch.setattr(layout, "_pictures", broken)
    facts = s.build().format
    assert facts is not None and facts.unchecked == ("figures",)
    assert len(facts.issues) == 1 and facts.pages.main == 1
    monkeypatch.setattr(layout, "_boxes", broken)
    result = s.build()
    assert result.format.unchecked == ("boxes", "figures") and result.format.issues == ()
    assert [w.code for w in result.warnings if "box" in w.code] == ["overfull_box"]  # not lost


def test_pixels_of_a_picture() -> None:
    jpeg = b"\xff\xd8\xff\xe0\x00\x10" + b"J" * 14 + b"\xff\xff\xc2\x00\x11\x08" + struct.pack(">HH", 480, 640) + b"\x00" * 9
    assert layout._pixels(_png(7, 3)) == (7, 3)
    assert layout._pixels(jpeg) == (640, 480)
    assert layout._pixels(b"\xff\xd8\xff") is None and layout._pixels(b"GIF89a") is None


# ============================================================================================
# the record and what the user reads
# ============================================================================================


_PAGES = LayoutPages(total=14, main=10, with_references=12, text_end=10)
_ICLR = PageLimit(pages=9, counts="main_text", venue="venue/iclr", official=True)


@pytest.mark.parametrize(
    ("pages", "limit", "expected"),
    [
        (None, _ICLR, "outdated"),
        (None, PageLimit(general=True), "outdated"),
        (LayoutPages(total=14), _ICLR, "not_counted"),
        (LayoutPages(total=14), PageLimit(), "not_counted"),
        (_PAGES, PageLimit(), "no_venue"),
        (_PAGES, PageLimit(general=True), "no_venue"),
        (_PAGES, replace(_ICLR, pages=None), "no_limit"),
        (_PAGES, replace(_ICLR, pages=None, general=True, official=False), "no_limit"),
        (_PAGES, replace(_ICLR, general=True, official=False), "general_template"),
        (_PAGES, PageLimit(pages=20, counts="main_text", own=True, general=True), "general_template"),  # an own limit too
        (_PAGES, replace(_ICLR, official=False), "template_not_linked"),
        (_PAGES, replace(_ICLR, official=False, own=True), "over"),  # the user's own limit needs no venue's template
        (_PAGES, PageLimit(pages=10, counts="main_text", own=True), "within"),
        (_PAGES, _ICLR, "over"),
        (_PAGES, replace(_ICLR, pages=10), "within"),
        (_PAGES, replace(_ICLR, pages=11, counts="with_references"), "over"),
        (_PAGES, replace(_ICLR, pages=12, counts="with_references"), "within"),
        (_PAGES, replace(_ICLR, pages=13, counts="all"), "over"),
        (_PAGES, replace(_ICLR, pages=14, counts="all"), "within"),
        (LayoutPages(main=10), replace(_ICLR, pages=14, counts="all"), "not_counted"),
        # the profile does not say what the limit counts: only what is so by every rule is said
        (_PAGES, replace(_ICLR, pages=14, counts=None), "within"),
        (_PAGES, replace(_ICLR, pages=9, counts=None), "over"),
        (_PAGES, replace(_ICLR, pages=10, counts=None), "counts_unknown"),
        (_PAGES, replace(_ICLR, pages=13, counts=None), "counts_unknown"),
    ],
)  # fmt: skip
def test_verdict(pages: LayoutPages | None, limit: PageLimit, expected: str) -> None:
    facts = LayoutFacts(pages=pages) if pages else None
    assert verdict(facts, limit) == expected
    assert verdict(facts, limit, current=False) == "outdated"


@needs_tex
def test_paper_built_holds_facts_but_no_words_and_no_names(sheet: Callable[..., Sheet]) -> None:
    s = sheet(venue="venue/iclr")
    s.write(
        {
            "sections/introduction.tex": f"""\\section{{One}}
Ada Lovelace wrote {WIDE} herself.

\\begin{{table}}[t]
\\caption{{Lovelace's runs}}\\label{{tab:l}}
\\begin{{tabular}}{{l}}{WIDE}\\\\\\end{{tabular}}
\\end{{table}}
""",
        },
        sections=["introduction"],
    )
    s.build()
    (event,) = [e for e in s.ws.events.iter_events() if e.type == "paper.built"]
    facts = event.data["format"]
    assert sorted(i["kind"] for i in facts["issues"]) == ["paragraph", "table"]
    assert [(p["code"], p["line"], sorted(k for k, v in p.items() if v is not None)) for p in facts["places"]] == [
        ("name_in_text", 2, ["author", "code", "file", "hash", "line"])
    ]
    assert not re.search(r"Ada|Lovelace|wrote|runs|incomprehens", json.dumps(event.data))
    view = s.view()
    assert {i["what"] for i in view["issues"]} == {"Lovelace's runs", "Ada Lovelace wrote incomprehensibilitiesincomprehensibiliti…"}
    assert (view["verdict"], view["limit"], view["venue"]["id"]) == ("general_template", 9, "venue/iclr")
    assert "ICLR" in view["venue"]["name"] and view["venue"]["url"].startswith("https://media.iclr.cc/")
    # what is shown is read from the files that were built, else from the paper's own
    (s.folder / "sections/introduction.tex").write_text("\\section{One}\nOther words.\n", encoding="utf-8")
    assert s.view()["issues"] == view["issues"]
    (s.folder / "build/sections/introduction.tex").unlink()
    assert {i.get("what") for i in s.view()["issues"]} == {"Other words.", None}
    # build/ still holds the later build after a rollback: its words are not those of this one
    (s.folder / "build/sections/introduction.tex").write_text("\\section{One}\nLater words.\n", encoding="utf-8")
    (s.folder / "build/main.pdf").write_bytes(b"a later build")
    assert {i.get("what") for i in s.view()["issues"]} == {"Other words.", None}


def test_builds_from_before_this_check_and_damaged_facts(sheet: Callable[..., Sheet]) -> None:
    from orange_core.events import Actor, NewEvent

    s = sheet()
    assert s.view() is None
    old = {"ok": True, "stage": "done", "template": "article-en", "errors": 0, "warnings": 0, "pages": 3}
    s.ws.commit([NewEvent(type="paper.built", actor=Actor.user(), subject=s.paper.id, data=old)])
    view = s.view()
    assert (view["verdict"], view["state"], view["venue"], view["limit"]) == ("outdated", "not_compared", None, None)
    assert "pages" not in view and "issues" not in view
    for damaged in ("x", {"pages": 3}, {"issues": [{"kind": "table"}]}):
        built = pevents.build_record(old | {"format": damaged})
        assert built is not None and built.format is None and built.ok
    later = pevents.build_record(old | {"format": {"v": 2, "pages": {"total": 3, "main": 2, "new": 1}, "names": "omit", "other": 1}})
    assert later is not None and later.format == LayoutFacts(v=2, pages=LayoutPages(total=3, main=2), names="omit")


def test_a_venue_without_a_limit_or_without_a_profile_has_no_limit(sheet: Callable[..., Sheet]) -> None:
    s = sheet(venue="venue/jcp")
    facts = LayoutFacts(pages=LayoutPages(total=3, main=2, with_references=3, text_end=2, used=0.413, columns=1))
    built = pevents.build_record({"ok": True, "stage": "done", "template": "article-en", "format": facts.model_dump()})
    paper: Paper = s.svc.get(s.paper.id).model_copy(update={"last_build": built})
    toml = s.svc.read_toml(s.paper.id)
    view = s.svc._format_view(paper, toml)
    assert view is not None
    assert (view["verdict"], view["venue"]["name"]) == ("no_limit", "Journal of Computational Physics")
    assert view["venue"]["url"] is None  # its profile names no place for a template
    assert view["pages"]["used_percent"] == 40
    # paper.toml cannot be read: the venue that was recorded last
    gone = s.svc._format_view(paper.model_copy(update={"venue": "venue/gone"}), None)
    assert gone is not None and gone["verdict"] == "no_limit"
    assert gone["venue"] == {"id": "venue/gone", "name": "venue/gone", "url": None}


@needs_tex
def test_a_repeated_job_step_records_the_build_once(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    s.write({"sections/introduction.tex": f"\\section{{One}}\nWide {WIDE}.\n"}, sections=["introduction"])
    first = s.build(idem="J0001:a1:build")
    second = s.build(idem="J0001:a1:build")
    assert first.format == second.format
    assert len([e for e in s.ws.events.iter_events() if e.type == "paper.built"]) == 1


def test_sections_may_not_write_marks_themselves(sheet: Callable[..., Sheet]) -> None:
    s = sheet()
    s.write(
        {"sections/introduction.tex": "\\orangepart{back}\n\\renewcommand{\\orangemark}[4]{}\n"}, sections=["introduction"]
    )
    result = s.svc.build(s.paper.id)
    assert not result.ok and result.stage == "sanitize" and result.format is None
    assert {(e.code, e.token) for e in result.errors} == {
        ("forbidden_command", "\\orangepart"), ("forbidden_command", "\\orangemark"),
        ("redefines_protected", "\\orangemark"),
    }  # fmt: skip
