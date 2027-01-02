"""What the last build looks like: pages of the main text, what sticks out, figures and fonts
(``docs/dev/WRITING.md`` §6a).

:func:`examine` reads the finished ``build/`` of a successful build and returns **facts**
(:class:`~orange_core.papers.model.LayoutFacts`, recorded in ``paper.built``) without a word of the paper:

* *pages* from the marks that :data:`PAGE_MARKS` writes into ``main.aux`` — the page and the position on
  it where each part of the paper ends and where each float stands (:func:`page_facts`);
* *what sticks out* from TeX's log: every box that is at least :data:`MIN_BOX_MM` too wide, and every float
  or page that is too tall, with the table, figure, formula, paragraph or reference it belongs to;
* *figures and fonts* from the PDF: the size of the text in a figure as it is printed, the resolution of
  a picture, fonts that are not embedded;
* *names*: where a paper without author names still shows them (:mod:`~orange_core.papers.anonymity`).

Whether the facts are good enough depends on the page limit and is never stored: :func:`verdict` says it on
reading. :func:`words_of` reads a caption or the first words of a paragraph for the clients.
"""

from __future__ import annotations

import hashlib
import io
import logging
import math
import re
import struct
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.literature.bibtex import unescape_latex
from orange_core.papers import anonymity
from orange_core.papers.cjk import CJK_RE
from orange_core.papers.model import (
    LAYOUT_ISSUES_KEPT,
    NAME_PLACES_KEPT,
    LayoutFacts,
    LayoutIssue,
    LayoutPages,
)
from orange_core.papers.texlog import LogIssue, LogReport
from orange_core.papers.texscan import (
    Environment,
    LineIndex,
    code_view,
    control_words,
    environments,
    printed_text,
    read_group,
    skip_space,
)

if TYPE_CHECKING:
    from orange_core.papers.build import Prepared

__all__ = [
    "MIN_BOX_MM",
    "MIN_DPI",
    "MIN_TEXT_PT",
    "PAGE_MARKS",
    "PageLimit",
    "examine",
    "label_numbers",
    "page_facts",
    "part",
    "verdict",
    "words_of",
]

_log = logging.getLogger(__name__)

#: Common values, not rules of one venue.
MIN_BOX_MM = 1.0
MIN_TEXT_PT = 6.0
MIN_DPI = 150
_MM = 25.4 / 72.27  # of a TeX point
_MAX_AUX_BYTES = 16 * 1024 * 1024
#: Larger drawings are not read (a scatter plot with a million points would take minutes).
_MAX_STREAM_BYTES = 6 * 1024 * 1024
#: Drawing commands read for one PDF, each use of a drawing counted again: about 10 s. Drawings nested in each other can ask
#: for hours of work in a file of 2 KB.
_MAX_STEPS = 2_500_000

#: The preamble lines that write the marks. ``\orangepart{x}`` ends the current part and begins ``x``; every float writes a mark
#: with the part it began in (``\@endfloatbox`` closes the box of each kind of float, also of those a template defines). A mark
#: holds the page and, in sp, its position and the page's measures, all taken when the page is put out. It stands before the
#: last vertical space, so nothing on the page moves. ``break`` instead of ``end``: the page (or column) was still empty, so
#: the part ended with a page break; a float at the top may push such a mark down. ``on`` says that marks are written: one that
#: is missing then was put out with no page, because nothing followed it. Without the page counter of LaTeX 2020-10 or
#: ``\pdfsavepos`` (LuaTeX) there are none.
PAGE_MARKS = r"""% marks in main.aux for counting pages; they print nothing
\ifdefined\ReadonlyShipoutCounter\ifdefined\pdfsavepos
\makeatletter
\newdimen\orange@H
\AddToHook{shipout/before}{\global\orange@H=\dimexpr\ht\ShipoutBox+\dp\ShipoutBox+2in+2\voffset\relax}
\newcommand\orangemark[4]{}
\newcommand\orange@part{main}
\newcommand\orange@mark[1]{\pdfsavepos\begingroup\edef\x{\endgroup\write\noexpand\@mainaux{\string\orangemark{#1}{\orange@part}%
  {\noexpand\the\noexpand\ReadonlyShipoutCounter}%
  {\noexpand\the\noexpand\pdflastxpos,\noexpand\the\noexpand\pdflastypos,%
  \noexpand\number\noexpand\dimexpr\noexpand\ifdim\noexpand\pdfpageheight=0pt\noexpand\orange@H\noexpand\else\noexpand\pdfpageheight\noexpand\fi
    -1in-\noexpand\voffset-\noexpand\topmargin-\noexpand\headheight-\noexpand\headsep\relax,%
  \noexpand\number\noexpand\dimexpr1in+\noexpand\hoffset+\noexpand\oddsidemargin\relax,%
  \noexpand\number\noexpand\columnwidth,\noexpand\number\noexpand\textwidth,\noexpand\number\noexpand\textheight}}}\x}
\newcommand\orange@end{\orange@mark{\ifdim\pagegoal=\maxdimen break\else end\fi}}
\newcommand\orangepart[1]{\par\skip@\lastskip
  \ifdim\skip@=\z@\orange@end\else\vskip-\skip@\orange@end\nobreak\vskip\skip@\fi
  \gdef\orange@part{#1}}
\AddToHook{begindocument}{\immediate\write\@mainaux{\string\orangemark{on}{}{}{}}%
  \let\orange@endfloatbox\@endfloatbox\def\@endfloatbox{\par\orange@mark{float}\orange@endfloatbox}}
\makeatother
\fi\fi
\providecommand\orangepart[1]{\par}
"""


def part(name: str) -> str:
    """The line of ``main.tex`` at which the part ``name`` begins (``back``, ``refs``, ``appendix``, ``done``)."""
    return f"\\orangepart{{{name}}}\n"


# ---- pages

_MARK_RE = re.compile(r"^\\orangemark\{(end|break|float)\}\{(\w+)\}\{(\d+)\}\{(-?\d+(?:,-?\d+){6})\}", re.MULTILINE)


def page_facts(aux: str, total: int | None) -> LayoutPages:
    """The pages from the marks in ``main.aux`` (pure). A mark behind a page break, or at the top of a page or
    column: the text before it ended on the page before, but not how far down."""
    ends: dict[str, tuple[int, float | None]] = {}
    floats: dict[str, int] = {}
    columns = None
    for kind, name, page_text, numbers in _MARK_RE.findall(aux):
        page = int(page_text)
        if kind == "float":
            floats[name] = max(page, floats.get(name, 0))
            continue
        x, y, top, left, column, width, height = (int(n) for n in numbers.split(","))
        two = column < 0.75 * width
        second = two and x - left > column / 2
        used: float | None = None
        if kind == "end" and abs(y - top) >= 65536 and height > 0:
            used = min(1.0, max(0.0, (top - y) / height))
            used = used / 2 + (0.5 if second else 0.0) if two else used
        elif not second and page > 1:
            page -= 1
        ends[name] = (page, used)
        if name == "main":
            columns = 2 if two else 1
    if total and "\\orangemark{on}" in aux:
        ends = dict.fromkeys(("main", "back", "refs"), (total, None)) | ends
    if "main" not in ends:
        return LayoutPages(total=total)
    text_end, used = ends["main"]
    main = max(text_end, floats.get("main", 0))
    rest = [ends[n][0] for n in ("back", "refs") if n in ends] + [floats.get(n, 0) for n in ("back", "refs")]
    return LayoutPages(
        total=total, main=main, with_references=max(main, *rest), text_end=text_end,
        used=None if used is None else round(used, 3), columns=columns,
    )  # fmt: skip


def _reference_pages(aux: str, total: int | None) -> range:
    """The pages on which references stand, those included on which they begin and end."""
    pages = {name: int(page) for kind, name, page, _ in _MARK_RE.findall(aux) if kind != "float"}
    return range(pages["back"], pages.get("refs", total or pages["back"]) + 1) if "back" in pages else range(0)


@dataclass(frozen=True)
class PageLimit:
    """The page limit of a paper, and what decides whether the pages of its last build can be compared with it."""

    pages: int | None = None
    counts: str | None = None
    """``main_text``, ``with_references``, ``all``; ``None``: the profile does not say."""
    own: bool = False
    """Set for this paper (``[format] page_limit``), not by the venue's profile."""
    venue: str | None = None
    general: bool = False
    """The paper uses one of Orange's two general templates."""
    official: bool = False
    """Its template is an official one of the venue."""

    @property
    def obstacle(self) -> str | None:
        """Why no build of the paper can be compared with the limit."""
        if not self.own and self.venue is None:
            return "no_venue"
        if self.pages is None:
            return "no_limit"
        if self.general:
            return "general_template"
        return None if self.own or self.official else "template_not_linked"

    def counted(self, pages: LayoutPages) -> int | None:
        """The pages that the limit counts (the main text when it is not stated)."""
        return {"with_references": pages.with_references, "all": pages.total}.get(self.counts or "", pages.main)


def verdict(facts: LayoutFacts | None, limit: PageLimit, *, current: bool = True) -> str:
    """What the pages mean for the limit (pure; never stored). ``current``: the facts were counted with the
    template and the sections that the paper and its venue ask for now."""
    if facts is None or not current:
        return "outdated"
    pages = facts.pages
    if pages.main is None:
        return "not_counted"
    if limit.obstacle is not None or limit.pages is None:
        return limit.obstacle or "no_limit"
    if limit.counts is None:  # within or over by every rule, or nobody can tell
        if pages.total is not None and pages.total <= limit.pages:
            return "within"
        return "over" if pages.main > limit.pages else "counts_unknown"
    counted = limit.counted(pages)
    if counted is None:
        return "not_counted"
    return "within" if counted <= limit.pages else "over"


# ---- things in the sources

_FLOATS = {"table": "table", "longtable": "table", "sidewaystable": "table", "figure": "figure", "wrapfigure": "figure",
           "sidewaysfigure": "figure", "algorithm": "algorithm"}  # fmt: skip
_FORMULAS = frozenset(
    {"equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray", "displaymath", "math", "\\["}
)
#: What a float with several captions is made of.
_PARTS = frozenset({"minipage", "subfigure", "subtable"})
_CAPTION_RE = re.compile(r"\\caption(?:\*|(?![A-Za-z]))")
_LABEL_RE = re.compile(r"\\label\s*\{([^{}]*)\}")
#: ``3``, ``2.1a``, ``A.4``, ``S-2``, ``B``, ``XVII``: a ``\tag`` may hold a word, which must not get into the facts.
_NUMBER_RE = re.compile(r"(?:[A-Za-z]{1,2}[.\-]?)?\d{1,4}(?:[.\-]\d{1,4}){0,4}[A-Za-z]?|[IVXLC]{1,8}|[A-Za-z]")
_INPUT_LINE_RE = re.compile(r"^\\input\{(sections/[^{}]+)\}")
_DISPLAY_END_RE = re.compile(r"\s*(?:\\end\s*\{[^{}]*\}|\\\])\s*")
#: In the options of ``\includegraphics``: a figure with another width in its file is printed as wide as before.
_WIDTH_RE = re.compile(r"(?:^|,)\s*(?:max\s+)?width\s*=")
_TABULAR_RE = re.compile(r"\\begin\s*\{(?:tabular|longtable|array)")


def _kind(env: Environment) -> str | None:
    name = env.name.rstrip("*")
    return _FLOATS.get(name) or ("formula" if name in _FORMULAS else None)


def label_numbers(aux: str) -> dict[str, str]:
    """Label → number as ``\\ref`` prints it, from ``\\newlabel{key}{{number}{page}…}``."""
    found: dict[str, str] = {}
    for m in re.finditer(r"^\\newlabel\{([^{}]+)\}\{", aux, re.MULTILINE):
        group = read_group(aux, m.end())
        number = re.sub(r"[{}\s]|\\[A-Za-z@]+", "", group[0]) if group else ""
        if _NUMBER_RE.fullmatch(number):
            found[m[1]] = number
    return found


class _Sources:
    """The checked sources of the build: which thing stands at a line."""

    def __init__(self, prepared: Prepared, labels: Mapping[str, str]) -> None:
        self.texts = prepared.sources
        self.labels = labels
        self.rel_dir = prepared.rel_dir
        self._environments: dict[str, list[Environment]] = {}

    @cached_property
    def uses(self) -> list[tuple[str, int, str, str, str]]:
        """``(file, line, command, path, options)`` of every ``\\input`` and ``\\includegraphics``."""
        found: list[tuple[str, int, str, str, str]] = []
        for rel, text in self.texts.items():
            code, index = code_view(text), LineIndex.of(text)
            for offset, name in control_words(code):
                if name not in ("input", "include", "includegraphics"):
                    continue
                i = skip_space(code, offset + 1 + len(name))
                i = skip_space(code, i + 1) if code.startswith("*", i) else i
                if (option := read_group(code, i, "[")) is not None:
                    i = skip_space(code, option[1])
                if (group := read_group(code, i)) is not None:
                    found.append((rel, index.position(offset)[0], name, group[0].strip(), option[0] if option else ""))
        return found

    def around(self, rel: str, line: int, text: bool, depth: int = 0) -> tuple[str, str, Environment] | None:
        """``(kind, file, environment)``: the innermost float at a line, or its part with a caption of its own
        (a minipage, a subfigure), else the formula, unless it is ``text`` that sticks out (the words before a
        display end at its first line); for a file that is ``\\input``, also of the file around it."""
        if rel not in self._environments:
            self._environments[rel] = environments(self.texts[rel])
        inside = [e for e in self._environments[rel] if e.first <= line <= e.last]
        kinds = [(kind, e) for e in inside if (kind := _kind(e)) and not (text and kind == "formula")]
        kinds.sort(key=lambda found: found[0] == "formula")  # stable: a formula in a table is the table
        if kinds:
            kind, env = kinds[0]
            code = code_view(self.texts[rel])
            if len(_CAPTION_RE.findall(code, env.start, env.end)) > 1:
                parts = (e for e in inside if e.name in _PARTS and _CAPTION_RE.search(code, e.start, e.end))
                env = next((e for e in parts if env.start < e.start), env)
            return kind, rel, env
        for parent, at, command, path, _ in self.uses if depth < 8 else ():
            if command != "includegraphics" and path.removesuffix(".tex") + ".tex" == rel:
                if (found := self.around(parent, at, text, depth + 1)) is not None:
                    return found
        return None

    def issue(
        self, code: str, rel: str, start: int, end: int, *, text: bool = False, depth: int = 0, **amounts: Any
    ) -> LayoutIssue:
        """The issue ``code`` for the thing whose paragraph began at ``start`` and ended at ``end``."""
        found = self.around(rel, end, text)
        if found is not None:
            kind, rel, env = found
            if kind == "formula":
                amounts.pop("inner", None)
            keys = _LABEL_RE.findall(code_view(self.texts[rel])[env.start : env.end])
            if kind == "formula" and len(keys) > 1:
                keys = []  # one of several lines: TeX does not say which
            number = self.labels.get(keys[-1]) if keys else None
            return LayoutIssue(code=code, kind=kind, number=number, file=f"{self.rel_dir}/{rel}", line=env.first, **amounts)
        line, block = _block(self.texts[rel], start, end)
        last = line + block.count("\n")
        for parent, at, command, path, _ in self.uses:
            inner = path.removesuffix(".tex") + ".tex"
            if (parent, at) == (rel, last) and command != "includegraphics" and inner in self.texts and depth < 8:
                # the paragraph is that of the file read there, which ended without an empty line
                last = self.texts[inner].count("\n") + 1
                return self.issue(code, inner, start, last, text=text, depth=depth + 1, **amounts)
        amounts.pop("inner", None)
        kind = "table" if _TABULAR_RE.search(block) else "figure" if "\\includegraphics" in block else "paragraph"
        return LayoutIssue(code=code, kind=kind, file=f"{self.rel_dir}/{rel}", line=line, **amounts)


def _block(text: str, start: int, end: int) -> tuple[int, str]:
    """First line and text of the last paragraph between two lines (both 1-based); one that goes on after a
    display begins behind it."""
    lines = text.splitlines()
    last = min(end, len(lines))
    while last > 1 and not lines[last - 1].strip():
        last -= 1
    first = last
    while first > max(1, start if start <= last else 1) and lines[first - 2].strip():
        first -= 1
    while first < last and _DISPLAY_END_RE.fullmatch(lines[first - 1]):
        first += 1
    return first, "\n".join(lines[first - 1 : last])


# ---- what sticks out


def _boxes(prepared: Prepared, report: LogReport, aux: str, bbl: str) -> Iterator[tuple[LogIssue, LayoutIssue]]:
    """Each box of the log that is large enough to matter, with the thing it belongs to."""
    sources = _Sources(prepared, label_numbers(aux))
    main = prepared.generated["main.tex"].splitlines()
    for box in report.warnings:
        mm = round((box.points or 0) * _MM, 1)
        if mm < MIN_BOX_MM:
            continue
        if box.kind == "page_too_tall":
            yield box, LayoutIssue(code="too_tall", kind="page", page=box.page, mm=mm)
            continue
        code = "too_wide" if box.sideways else "too_tall"
        start, end = box.line or 1, box.end_line or box.line or 1
        rel = (box.file or "").removeprefix(f"{prepared.rel_dir}/")
        if box.kind == "overfull_box" and not box.sideways:
            # a box of fixed height: some classes have one for title and authors, and print on into the text below
            if rel == "main.tex" and (issue := _in_main(sources, main, code, start, end, text=False, mm=mm)).kind == "title":
                yield box, issue
        elif box.kind in ("overfull_box", "float_too_large"):
            if rel == "main.tex":
                yield box, _in_main(sources, main, code, start, end, text=box.in_paragraph, mm=mm)
            elif rel == "main.bbl":
                yield box, LayoutIssue(code=code, kind="reference", key=_entry(bbl, start if start <= end else end), mm=mm)
            elif rel not in sources.texts:  # a file of the template or a class: not the user's
                yield box, LayoutIssue(code=code, kind="paragraph", mm=mm)
            elif end < start and not any(f == rel and at <= end and cmd != "includegraphics" for f, at, cmd, *_ in sources.uses):
                yield box, LayoutIssue(code=code, kind="title", mm=mm)  # it began before the first section
            else:
                yield box, sources.issue(code, rel, start, end, text=box.in_paragraph, mm=mm, inner=box.has_text or None)


def _in_main(sources: _Sources, main: list[str], code: str, start: int, end: int, *, text: bool, mm: float) -> LayoutIssue:
    """A box that ended in the generated ``main.tex``: of the section before that line, when its paragraph
    began there (the abstract ends in ``main.tex``); else of the AI-use statement, the title block or the
    reference list, or of text of the template."""
    before = [(n, m[1] + ".tex") for n, line in enumerate(main[:end], 1) if (m := _INPUT_LINE_RE.match(line))]
    if before and not before[-1][0] < start <= end and before[-1][1] in sources.texts:
        rel = before[-1][1]
        return sources.issue(code, rel, start, len(sources.texts[rel].splitlines()), text=text, mm=mm)
    if any(line.startswith("\\orangedisclosure") for line in main[start - 1 : end]):
        return LayoutIssue(code=code, kind="statement", mm=mm)
    if any("\\printbibliography" in line for line in main[start - 1 : end]):
        return LayoutIssue(code=code, kind="reference", mm=mm)  # biblatex: the log does not say which
    if all(rel == "sections/abstract.tex" for _, rel in before):
        return LayoutIssue(code=code, kind="title", mm=mm)
    return LayoutIssue(code=code, kind="paragraph", file=f"{sources.rel_dir}/main.tex", line=start, mm=mm)


def _entry(bbl: str, line: int) -> str | None:
    """The citekey of the ``\\bibitem`` at or above a line of ``main.bbl``."""
    i = bbl.rfind("\\bibitem", 0, sum(len(x) + 1 for x in bbl.split("\n")[:line]))
    if i < 0:
        return None
    i = skip_space(bbl, i + len("\\bibitem"))
    if (option := read_group(bbl, i, "[")) is not None:
        i = skip_space(bbl, option[1])
    group = read_group(bbl, i)
    return group[0].strip()[:200] if group else None


# ---- figures and fonts

_Matrix = tuple[float, float, float, float]


def _mul(m: _Matrix, n: _Matrix) -> _Matrix:
    return (
        m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3], m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
    )  # fmt: skip


def _floats(values: Any) -> list[float]:
    return [float(v) for v in values]


def _resolved(value: Any) -> Any:
    return value.get_object() if hasattr(value, "get_object") else value


def _entries(resources: Any, key: str) -> dict[str, Any]:
    return {str(k): _resolved(v) for k, v in (_resolved((resources or {}).get(key)) or {}).items()}


def _digest(stream: bytes) -> str:
    """Of a page's drawing commands: pdfTeX and XeTeX keep them, apart from the space between streams."""
    return hashlib.sha256(b" ".join(stream.split())).hexdigest()


def _pixels(data: bytes) -> tuple[int, int] | None:
    """Width and height of a PNG or JPEG file."""
    if data.startswith(b"\x89PNG\r\n\x1a\n") and len(data) >= 24:
        width, height = struct.unpack(">II", data[16:24])
        return width, height
    i = 2
    while data.startswith(b"\xff\xd8") and i + 9 <= len(data) and data[i] == 0xFF:
        if data[i + 1] == 0xFF:  # fill byte
            i += 1
        elif 0xC0 <= data[i + 1] <= 0xCF and data[i + 1] not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[i + 5 : i + 9])
            return width, height
        else:
            i += 2 + int.from_bytes(data[i + 2 : i + 4], "big")
    return None


@dataclass
class _Shown:
    """A figure of the paper as one page shows it."""

    paths: tuple[str, ...]
    """The files it may be: two can hold the same drawing."""
    page: int
    width: float
    """Printed width in big points (1/72 inch)."""
    sizes: Counter[float] = field(default_factory=Counter)
    """Font size as printed → characters."""
    fonts: list[Any] = field(default_factory=list)

    @property
    def text_size(self) -> float | None:
        """The smallest size that at least a tenth of the characters do not exceed (an index does not count)."""
        below, total = 0, sum(self.sizes.values())
        for size in sorted(self.sizes):
            below += self.sizes[size]
            if below * 10 >= total:
                return size
        return None


class _Enough(Exception):
    """The PDF asks for more than :data:`_MAX_STEPS`."""


class _Reader:
    """Walks over the pages of the PDF: the figures of the paper, its pictures and the fonts."""

    def __init__(self, pdf: bytes, figures: Mapping[str, bytes]) -> None:
        from pypdf import PdfReader

        self.reader = PdfReader(io.BytesIO(pdf))
        self.steps = 0
        self.drawings: dict[str, tuple[str, ...]] = {}
        self.shown: list[_Shown] = []
        self.pictures: list[tuple[int, tuple[int, int], float]] = []
        """``(page, pixels, printed width)`` of each picture."""
        self.fonts: list[Any] = []
        self.complete = True
        try:
            for path, data in figures.items():  # each page: \includegraphics[page=2] shows another one
                for page in PdfReader(io.BytesIO(data)).pages if path.lower().endswith(".pdf") else ():
                    if (stream := self._data(page.get_contents())).strip():
                        digest = _digest(stream)
                        self.drawings[digest] = tuple(dict.fromkeys((*self.drawings.get(digest, ()), path)))
            for number, page in enumerate(self.reader.pages, 1):
                resources = _resolved(page.get("/Resources"))
                self._walk(page.get_contents(), resources, (1.0, 0.0, 0.0, 1.0), None, number, 0)
        except _Enough:
            self.complete = False

    def _data(self, stream: Any) -> bytes:
        data: bytes = stream.get_data() if stream is not None else b""
        self._count(5 + len(data) // 50)
        return data

    def _count(self, steps: int) -> None:
        self.steps += steps
        if self.steps > _MAX_STEPS:
            raise _Enough

    def _walk(self, stream: Any, resources: Any, ctm: _Matrix, figure: _Shown | None, page: int, depth: int) -> None:
        from pypdf.generic import ContentStream

        fonts, objects = _entries(resources, "/Font"), _entries(resources, "/XObject")
        self._count(len(fonts) + len(objects))
        if figure is None:
            self.fonts += fonts.values()
        data = self._data(stream)
        if figure is not None and b"Tf" not in data and b"Do" not in data:
            return  # no text and no other drawing, as the markers of a scatter plot
        if len(data) > _MAX_STREAM_BYTES or depth > 8:
            self.complete = False
            return
        saved: list[tuple[_Matrix, float, Any, bool]] = []
        size, font, visible, text = 0.0, None, True, ctm
        operations = ContentStream(stream, self.reader, "bytes").operations
        self._count(len(operations))
        for operands, operator in operations:
            if operator == b"q":
                saved.append((ctm, size, font, visible))
            elif operator == b"Q" and saved:
                ctm, size, font, visible = saved.pop()
            elif operator == b"cm":
                ctm = _mul(tuple(_floats(operands[:4])), ctm)  # type: ignore[arg-type]
            elif operator == b"Do" and (target := objects.get(str(operands[0]))) is not None:
                if target.get("/Subtype") == "/Image":
                    if figure is None:
                        pixels = (int(target["/Width"]), int(target["/Height"]))
                        self.pictures.append((page, pixels, math.hypot(ctm[0], ctm[1])))
                elif target.get("/Subtype") == "/Form":
                    matrix = _mul(tuple(_floats(target.get("/Matrix", (1, 0, 0, 1)))[:4]), ctm)  # type: ignore[arg-type]
                    inner = figure
                    if figure is None and (paths := self.drawings.get(_digest(target.get_data()))):
                        x0, _, x1, _ = _floats(target["/BBox"])
                        inner = _Shown(paths, page, abs(x1 - x0) * math.hypot(matrix[0], matrix[1]))
                    self._walk(target, _resolved(target.get("/Resources")) or resources, matrix, inner, page, depth + 1)
                    if inner is not None and figure is None:
                        self.shown.append(inner)
            elif figure is None:
                continue
            elif operator == b"BT":
                text = ctm
            elif operator == b"Tm":
                text = _mul(tuple(_floats(operands[:4])), ctm)  # type: ignore[arg-type]
            elif operator == b"Tf":
                font, size = fonts.get(str(operands[0])), float(operands[1])
            elif operator == b"Tr":
                visible = int(operands[0]) not in (3, 7)
            elif operator in (b"Tj", b"TJ", b"'", b'"') and visible and font is not None:
                strings = operands[0] if operator == b"TJ" else operands[-1:]
                count = sum(len(s) for s in strings if isinstance(s, bytes | str))
                printed = round(abs(size) * math.hypot(text[2], text[3]), 2)
                if count and printed >= 1:
                    figure.sizes[printed] += count // 2 if font.get("/Subtype") == "/Type0" else count
                    figure.fonts.append(font)


def _font_issue(font: Any) -> tuple[str, str] | None:
    """``(code, name)`` of a font that is Type 3 or not in the file."""
    name = re.sub(r"^/?(?:[A-Z]{6}\+)?", "", str(font.get("/BaseFont") or font.get("/Name") or ""))
    if font.get("/Subtype") == "/Type3":
        return "font_type3", name
    if font.get("/Subtype") == "/Type0":
        font = _resolved(_resolved(font["/DescendantFonts"])[0])
    described = _resolved(font.get("/FontDescriptor")) or {}
    if any(key in described for key in ("/FontFile", "/FontFile2", "/FontFile3")):
        return None
    return "font_not_embedded", name


def _pictures(prepared: Prepared, pdf: bytes, aux: str) -> tuple[list[LayoutIssue], bool]:
    """Issues of the figures and fonts of the PDF, and whether everything was read."""
    sources = _Sources(prepared, label_numbers(aux))
    read = _Reader(pdf, prepared.figure_data)
    found: list[LayoutIssue] = []

    def add(code: str, paths: Sequence[str], page: int, **amounts: Any) -> None:
        if code in ("small_text", "font_not_embedded") and b"/Producer (Orange chart" in (data := prepared.figure_data[paths[0]]):
            amounts |= {"chart": paths[0], "chart_sha256": hashlib.sha256(data).hexdigest()}
        places = [(rel, line) for rel, line, _, target, _ in sources.uses if target in paths]
        if len(places) == 1:
            found.append(sources.issue(code, *places[0], places[0][1], **amounts))
        else:  # the PDF does not say which of the places it is
            found.append(LayoutIssue(code=code, kind="picture", key=", ".join(paths)[:200], page=page, **amounts))

    def fonts(items: list[Any], put: Callable[..., None]) -> None:
        problems = dict.fromkeys(p for f in {id(f): f for f in items}.values() if (p := _font_issue(f)))
        for code in ("font_not_embedded", "font_type3"):
            if names := [name for c, name in problems if c == code]:
                put(code, font=", ".join(n for n in names[:3] if n)[:200] or None)

    for figure in read.shown:
        small = {}
        if (size := figure.text_size) is not None and round(size, 1) < MIN_TEXT_PT:
            small = {"width_mm": round(figure.width * 25.4 / 72)}
            if not all(_WIDTH_RE.search(options) for *_, target, options in sources.uses if target in figure.paths):
                small["scaled"] = True
            add("small_text", figure.paths, figure.page, pt=round(size, 1), **small)
        fonts(figure.fonts, lambda code, figure=figure, small=small, **a: add(code, figure.paths, figure.page, **a, **small))
    fonts(read.fonts, lambda code, **a: found.append(LayoutIssue(code=code, kind="document", **a)))
    files: dict[tuple[int, int], list[str]] = {}
    for path, data in prepared.figure_data.items():
        if not path.lower().endswith(".pdf") and (size_ := _pixels(data)) is not None:
            files.setdefault(size_, []).append(path)
    for page, pixels, width in read.pictures:
        if pixels in files and width > 0 and (dpi := round(pixels[0] * 72 / width)) < MIN_DPI:
            add("low_resolution", files[pixels], page, dpi=dpi)
    known = {path for figure in read.shown for path in figure.paths}
    unseen = [p for *_, p, _ in sources.uses if p in prepared.figure_data and p.lower().endswith(".pdf") and p not in known]
    return found, read.complete and not unseen


# ---- together

_ORDER = ("title_suppressed", "too_wide", "too_tall", "font_not_embedded", "font_type3", "low_resolution", "small_text")
_SUPPRESSED_RE = re.compile(r"Title\s+Suppressed\s+Due\s+to\s+Excessive\s+(?:Length|Size)")


def _page_head(pdf: bytes) -> list[LayoutIssue]:
    """Springer's class and ICML's style print a sentence of their own in place of a title that is too long for the
    page head."""
    import pypdf

    try:
        reader = pypdf.PdfReader(io.BytesIO(pdf))
        for number in range(1, min(3, len(reader.pages))):
            if _SUPPRESSED_RE.search(reader.pages[number].extract_text()):
                return [LayoutIssue(code="title_suppressed", kind="page", page=number + 1)]
    except Exception as exc:  # pypdf raises many kinds; the page is there to be looked at
        _log.info("the page head was not read: %s", type(exc).__name__)
    return []


def _once(issues: list[LayoutIssue]) -> list[LayoutIssue]:
    """One issue of a kind for each thing — the worst —, the largest first."""

    def size(i: LayoutIssue) -> tuple[bool, float]:
        return bool(i.inner), -(i.mm or 0) + (i.pt or 0) + (i.dpi or 0)

    worst: dict[tuple[Any, ...], LayoutIssue] = {}
    for issue in sorted(issues, key=size):
        worst.setdefault((issue.code, issue.kind, issue.number, issue.key, issue.page, issue.file, issue.line), issue)
    return sorted(worst.values(), key=lambda i: (_ORDER.index(i.code), size(i)[1]))


def examine(prepared: Prepared, build: Path, report: LogReport) -> tuple[LayoutFacts, list[LogIssue]]:
    """The facts about a successful build, and the warnings of its log that are issues of them. A check
    that fails never fails the build: it is named in ``unchecked``."""
    aux = _read(build / "main.aux")
    issues: list[LayoutIssue] = []
    taken: list[LogIssue] = []
    unchecked: list[str] = []
    try:
        boxes = list(_boxes(prepared, report, aux, _read(build / "main.bbl")))
        taken, issues = [box for box, _ in boxes], [issue for _, issue in boxes]
        if report.truncated:
            unchecked.append("boxes")
    except Exception as exc:
        _log.warning("the boxes of %s were not checked: %s", prepared.paper_id, type(exc).__name__, exc_info=exc)
        unchecked.append("boxes")
    pdf = b""
    try:
        pdf = (build / "main.pdf").read_bytes()
        issues += _page_head(pdf)
        pictures, complete = _pictures(prepared, pdf, aux)
        issues += pictures
        if not complete:
            unchecked.append("figures")
    except Exception as exc:  # pypdf raises many kinds
        _log.warning("the figures of %s were not checked: %s", prepared.paper_id, type(exc).__name__, exc_info=exc)
        unchecked.append("figures")
    shown, places = None, []
    try:
        shown, places = anonymity.check(prepared, pdf, _reference_pages(aux, report.pages))
    except Exception as exc:
        _log.warning("the author names in %s were not checked: %s", prepared.paper_id, type(exc).__name__)
        if prepared.omit_names:
            unchecked.append("names")
    if prepared.omit_names and not prepared.toml.authors:
        unchecked.append("authors")
    issues = _once(issues)
    facts = LayoutFacts(
        pages=page_facts(aux, report.pages).model_copy(update={"uncounted": prepared.uncounted}), issues=tuple(issues[:LAYOUT_ISSUES_KEPT]),
        more=max(0, len(issues) - LAYOUT_ISSUES_KEPT), unchecked=tuple(unchecked),
        names="omit" if prepared.omit_names else "print", names_in_pdf=shown,
        places=tuple(places[:NAME_PLACES_KEPT]), more_places=max(0, len(places) - NAME_PLACES_KEPT),
    )  # fmt: skip
    return facts, taken


def _read(path: Path) -> str:
    try:
        with path.open("rb") as file:
            return file.read(_MAX_AUX_BYTES).decode("utf-8", "replace")
    except OSError:
        return ""


# ---- words for the clients

_REF_RE = re.compile(r"\\(?:eq|auto|c|C)?ref\*?\s*\{([^{}]*)\}")
_VALUE_RE = re.compile(r"\\ovn?(?:\[[^\]]*\])?\{[^{}]*\}")
_CITE_RE = re.compile(r"\[@[^\]]*\]|\\[A-Za-z]*cite[A-Za-z]*\*?(?:\[[^\]]*\])*\{[^{}]*\}")
_MARKUP_RE = re.compile(r"\\(?:begin|end|orangepart)\s*\{[^{}]*\}(?:\[[^\]]*\]|\{[^{}]*\})*")
_LEFT_RE = re.compile(r"\\[A-Za-z@]+\*?(?:\[[^\]]*\])?|\\.|[{}$~&]")
_WORDS, _CHARACTERS, _LENGTH = 8, 16, 60


def words_of(issue: LayoutIssue, text: str, numbers: Mapping[str, str]) -> str | None:
    """The caption of the float, or the first words of the paragraph, that ``issue`` is about; ``text`` is
    the source file it names, ``numbers`` those of the labels (:func:`label_numbers`)."""
    line = issue.line or 0
    if issue.kind == "paragraph":
        lines = text.splitlines()
        stop = next((n for n in range(line, len(lines)) if not lines[n].strip()), len(lines))
        text = "\n".join(lines[max(0, line - 1) : stop])
        kept, at = [], 0
        for env in sorted((e for e in environments(text) if _kind(e)), key=lambda e: e.start):
            if env.start >= at:  # else it is part of the one before
                kept += [text[at : env.start], "…" if _kind(env) == "formula" else ""]
                at = env.end
        plain = _plain(" ".join([*kept, text[at:]]), numbers)
        if CJK_RE.search(plain):
            return plain if len(plain) <= _CHARACTERS else plain[:_CHARACTERS] + "…"
        words = plain.split(" ")
        return _short(plain if len(words) <= _WORDS else " ".join(words[:_WORDS]) + " …")
    if issue.kind == "formula":
        return None
    code = code_view(text)
    for env in environments(text):
        captions = [m.end() for m in _CAPTION_RE.finditer(code, env.start, env.end)]
        if env.first == line and captions and (_kind(env) == issue.kind or env.name in _PARTS):
            i = skip_space(code, captions[-1])
            if (option := read_group(code, i, "[")) is not None:
                i = skip_space(code, option[1])
            group = read_group(text, i)
            return _short(_plain(group[0], numbers)) if group else None
    return None


def _short(plain: str) -> str | None:
    return (plain if len(plain) <= _LENGTH else plain[: _LENGTH - 1].rstrip() + "…") or None


def _plain(text: str, numbers: Mapping[str, str]) -> str:
    """LaTeX source as words: numbers for references, … for values of the ledger, no citations."""
    text = _REF_RE.sub(lambda m: numbers.get(m[1], "?"), text)
    text = _CITE_RE.sub("", _VALUE_RE.sub("…", printed_text(text)))
    text = " ".join(_LEFT_RE.sub(" ", unescape_latex(_MARKUP_RE.sub(" ", text))).split())
    return re.sub(r" ([.,;:!?)])", r"\1", text)
