"""The last step of the Word export: what pandoc cannot write, put right in the finished file.

pandoc cuts the pictures of a figure with parts down to a fraction of the page, puts all parts into one row of a table with
rules, sets tables at the left margin, knows one row of table head and no rule below it, and writes the brace of an
``\\underbrace`` as a small letter. :func:`finish` changes only these places of ``document.xml`` and ``footnotes.xml``; every
other part of the package stays byte for byte. It sets properties of the paragraphs and tables themselves, never a style: a
reference document of the user keeps its look.
"""

from __future__ import annotations

import io
import itertools
import re
import zipfile
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from xml.etree import ElementTree
from xml.etree.ElementTree import Element

from orange_core.papers.worddoc import _xml_part
from orange_core.papers.wordlook import LABEL_MARK, TABLE_MARK, Cell, Place, TableRules
from orange_core.papers.wordtex import WordSource

__all__ = ["finish"]

_NS = {
    "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
    "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
    "a": "http://schemas.openxmlformats.org/drawingml/2006/main",
    "wp": "http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing",
    "pic": "http://schemas.openxmlformats.org/drawingml/2006/picture",
}
_W, _M, _A, _WP, _PIC = (f"{{{_NS[prefix]}}}" for prefix in ("w", "m", "a", "wp", "pic"))
_TWIPS, _EMU = 20, 12700  # to a point
_FIGURE = re.compile(r"fig-(\d+)\.\w+$")
# the order of the children in the schema: Word repairs a file that breaks it
_ORDERS = {
    f"{_W}{name}": {f"{_W}{child}": n for n, child in enumerate(children.split())}
    for name, children in {
        "tblPr": "tblStyle tblpPr tblOverlap bidiVisual tblStyleRowBandSize tblStyleColBandSize tblW jc tblCellSpacing tblInd tblBorders shd tblLayout "
        "tblCellMar tblLook tblCaption tblDescription",
        "tcPr": "cnfStyle tcW gridSpan hMerge vMerge tcBorders shd noWrap tcMar textDirection tcFitText vAlign hideMark",
        "tcBorders": "top start left bottom end right insideH insideV tl2br tr2bl",
        "pPr": "pStyle keepNext keepLines pageBreakBefore framePr widowControl numPr suppressLineNumbers pBdr shd tabs suppressAutoHyphens kinsoku "
        "wordWrap overflowPunct topLinePunct autoSpaceDE autoSpaceDN bidi adjustRightInd snapToGrid spacing ind contextualSpacing mirrorIndents "
        "suppressOverlap jc textDirection textAlignment textboxTightWrap outlineLvl divId cnfStyle rPr sectPr pPrChange",
    }.items()
}
# signs that stretch over or under a formula: below it or above it
_STRETCHED = {"⏟": "bot", "⎵": "bot", "⏝": "bot", "⏞": "top", "⎴": "top", "⏜": "top"}
_NO_MARKER = "1000"  # pandoc's list for the further paragraphs of an item: it prints no bullet
_ONE_PAGE = 15  # rows: a longer table may leave too much of a page empty
_ONE_LINE = 80  # characters
_CELL_SPACE = 108  # twips: what Word leaves free at the left and the right of a cell
_BLANK = 0.28  # em: a blank of Word, in the widest of the common letters
_THIN = 0.36  # em: a thin letter or sign, also in bold
_EVEN = 0.62  # em: each letter in typewriter, and at least each letter and digit of a formula
_MIXED = 0.25  # em: the space that Word sets by itself between a Chinese character and a Latin letter or a digit
_SLACK = 10  # twips: a column exactly as wide as its text may still break it
_SIGNS = re.compile(r"[+<=>:\u00b1\u00b7\u00d7\u00f7\u2190-\u21ff\u2208-\u220d\u2212\u2213\u2217-\u2219\u221d\u2223-\u222a\u2236-\u22ff]")
_DRAWN = {_M + "rad": "\u221a", _M + "d": "()"}  # what a formula shows and does not have as text
_WIDE = r"\u2e80-\u9fff\uf900-\ufaff\uff00-\uffef"
_WORD = re.compile(rf"[{_WIDE}]{{1,4}}|[^\s{_WIDE}]+")  # Chinese breaks anywhere, but not into a column of single letters
_LINE = re.compile(r"\S(?:[^\n]*\S)?")


def _new(tag: str, *children: Element, **attributes: object) -> Element:
    element = Element(_W + tag, {_W + name: str(value) for name, value in attributes.items()})
    element.extend(children)
    return element


def _put(parent: Element, child: Element) -> Element:
    """``child`` in the place the schema has for it, instead of one of the same name."""
    for old in parent.findall(child.tag):
        parent.remove(old)
    rank = _ORDERS.get(parent.tag, {})
    own = rank.get(child.tag, len(rank))
    parent.insert(next((n for n, other in enumerate(parent) if rank.get(other.tag, len(rank)) > own), len(parent)), child)
    return child


def _properties(element: Element, tag: str) -> Element:
    found = element.find(_W + tag)
    if found is None:
        found = _new(tag)
        element.insert(0, found)
    return found


def _number(element: Element | None, name: str, default: float) -> float:
    try:
        return float(element.get(_W + name, "")) if element is not None else default
    except ValueError:
        return default


def _style_of(paragraph: Element) -> str:
    style = paragraph.find(f"{_W}pPr/{_W}pStyle")
    return "" if style is None else style.get(_W + "val", "")


def _words(element: Element) -> str:
    return "".join(node.text or "" for node in element.iter() if node.tag in (_W + "t", _M + "t"))


def _pictures(element: Element) -> list[Element]:
    return list(element.iter(_WP + "inline"))


def _empty(paragraph: Element) -> bool:
    return paragraph.tag == _W + "p" and not _words(paragraph).strip() and next(
        (node for node in paragraph.iter() if node.tag in (_WP + "inline", _W + "bookmarkStart", _W + "footnoteReference", _M + "oMath")), None) is None  # fmt: skip


def _parts(element: Element) -> list[Element]:
    """The cells of pandoc's table around the content of a figure; none for anything else."""
    figure = element.tag == _W + "tbl" and element.find(f"{_W}tblPr/{_W}tblStyle[@{_W}val='FigureTable']") is not None
    return element.findall(f"{_W}tr/{_W}tc") if figure else []


def _blocks(cell: Element) -> Iterator[Element]:
    """What stands in a cell of it. A sub-figure with a table has one more around it, where nothing is as wide as it has to be."""
    for child in cell:
        inner = _parts(child)
        if any(part.find(_W + "tbl") is not None for part in inner):
            for part in inner:
                yield from _blocks(part)
        elif child.tag != _W + "tcPr" and not _empty(child):
            yield child


def _wide(text: str, least: float = 0.0) -> float:
    """The width of ``text`` in em, rather too much than too little: a column as wide does not break it. No letter is narrower than ``least``."""
    return sum(
        max(least, 1.0 if (ord(ch) >= 0x1100 and ch != "\u2009") or ch in "MW%@" else _BLANK if ch.isspace() else 0.84 if ch.isupper() or ch in "mw&\u03c6\u03c8\u03c9\u03d5" else _THIN if ch in "fijlt.,:;!'()[]-" else 0.56)
        for ch in text
    )


def _is_wide(ch: str) -> bool:
    return ord(ch) >= 0x2E80


def _in_formula(ch: str, before: str) -> float:
    """What ``ch`` takes at least in a formula: Word sets spaces around a relation and an operator, but none behind the sign of a number."""
    if _SIGNS.match(ch):
        return 0.8 if ch in "+\u2212\u00b1\u2213" and not before.strip() else 1.4
    return _EVEN if ch.isalnum() else 0.42


def _measured(paragraph: Element) -> tuple[str, list[float]]:
    """The text of ``paragraph`` and the width of each of its letters in em, as :func:`_wide` counts them, also in typewriter and in formulas."""
    text, widths = "", []
    for node in paragraph.iter():
        shown = _DRAWN.get(node.tag, "")
        if node.tag in (_W + "r", _M + "r"):
            shown = "".join("\n" if part.tag == _W + "br" else part.text or "" for part in node if part.tag in (_W + "t", _M + "t", _W + "br"))
        formula = node.tag.startswith(_M)
        even = bool(shown) and node.find(f"{_M}rPr/{_M}scr[@{_M}val='monospace']" if formula else f"{_W}rPr/{_W}rStyle[@{_W}val='VerbatimChar']") is not None
        for ch in shown:
            space = _MIXED if text[-1:].isalnum() and ch.isalnum() and _is_wide(ch) != _is_wide(text[-1]) else 0.0
            widths.append(_wide(ch, _EVEN if even else _in_formula(ch, text[-1:]) if formula else 0.0) + space)
            text += ch
    return text, widths


@dataclass
class _Row:
    cells: tuple[Cell, ...]
    content: list[list[Element]]


@dataclass
class _Finish:
    source: WordSource
    width: float  # of the text, in twips
    height: float
    aligned: set[str]  # the table styles that say themselves where a table stands
    unmarked: bool  # whether the file has pandoc's list without a marker
    letter: float  # the size of the letters of the text, in twips
    parents: dict[Element, Element] = field(default_factory=dict)

    def run(self, root: Element) -> None:
        for look in root.iter():  # pandoc writes the alignment of a picture in a cell twice, and bold in bold
            for extra in [node for n, node in enumerate(look) if any(node.tag == other.tag for other in look[:n])] if look.tag in (_W + "pPr", _W + "rPr") else ():
                look.remove(extra)
        self.braces(root)
        self.sizes(root)
        self.figures(root)
        self.apart(root)
        self.parents = {child: parent for parent in root.iter() for child in parent}
        self.marks(root)
        self.tables(root)
        self.proofs(root)

    # ---- formulas

    def braces(self, root: Element) -> None:
        r"""The brace of an ``\underbrace`` as the sign Word stretches (``m:groupChr``)."""
        for tag in ("limLow", "limUpp"):
            for limit in root.iter(_M + tag):
                base, sign = limit.find(_M + "e"), limit.find(_M + "lim")
                place = _STRETCHED.get(_words(sign).strip()) if base is not None and sign is not None else None
                if place is None or (place == "bot") != (tag == "limLow"):
                    continue
                look = Element(_M + "groupChrPr")
                for name, value in (("chr", _words(sign).strip()), ("pos", place), ("vertJc", "top" if place == "bot" else "bot")):  # type: ignore[arg-type]
                    look.append(Element(_M + name, {_M + "val": value}))
                limit.tag = _M + "groupChr"
                limit[:] = [look, base]  # type: ignore[list-item]

    # ---- pictures

    def place(self, picture: Element) -> Place | None:
        name = next(picture.iter(_PIC + "cNvPr"), None)
        found = _FIGURE.search(name.get("descr", "")) if name is not None else None
        n = int(found[1]) if found else 0
        return self.source.figures[n - 1].place if 0 < n <= len(self.source.figures) else None

    @staticmethod
    def extent(picture: Element) -> tuple[float, float]:
        extent = picture.find(_WP + "extent")
        return (0.0, 0.0) if extent is None else (float(extent.get("cx", 0)), float(extent.get("cy", 0)))

    @staticmethod
    def resize(picture: Element, width: float, height: float) -> None:
        size = {"cx": str(max(1, int(width))), "cy": str(max(1, int(height)))}
        for node in (picture.find(_WP + "extent"), *(shape.find(_A + "ext") for shape in picture.iter(_A + "xfrm"))):
            if node is not None:
                node.attrib.update(size)

    def scale(self, elements: Iterable[Element], factor: float) -> None:
        for picture in (picture for element in elements for picture in _pictures(element)):
            width, height = self.extent(picture)
            self.resize(picture, width * factor, height * factor)

    def sizes(self, root: Element) -> None:
        """Each picture with the share of the text width it has in the PDF, and without what LaTeX cuts away."""
        unit = _EMU / _TWIPS
        for paragraph in root.iter(_W + "p"):
            level = paragraph.find(f"{_W}pPr/{_W}numPr/{_W}ilvl")
            room = (self.width - (720 * (_number(level, "val", 0) + 1) if level is not None else 0)) * unit
            for picture in _pictures(paragraph):
                for side in "TBLR":  # LibreOffice moves a picture aside that does not say 0
                    picture.attrib.setdefault(f"dist{side}", "0")
                place = self.place(picture)
                if place is None:
                    continue
                natural = self.extent(picture)
                if place.points is not None:
                    width, height = (side * _EMU for side in place.points)
                elif place.width is not None:
                    width = place.width * self.width * unit
                    height = width * natural[1] / natural[0] if place.height is None and natural[0] else (place.height or 0) * self.width * unit
                else:
                    continue
                factor = min(1.0, room / width, 0.95 * self.height * unit / height if height else 1.0)
                self.resize(picture, width * factor, height * factor)
                fill = next(picture.iter(_PIC + "blipFill"), None)
                if place.crop is not None and fill is not None and any(place.crop):
                    sides = zip("ltrb", place.crop, strict=True)
                    crop = Element(_A + "srcRect", {side: str(round(share * 100_000)) for side, share in sides if share > 0})
                    fill.insert(next((n for n, node in enumerate(fill) if node.tag == _A + "stretch"), len(fill)), crop)
            self.fit(paragraph, room / unit)

    def lines(self, paragraph: Element) -> list[tuple[list[Element], float]]:
        """The pictures that stand in one line in the PDF, with the width of the blanks between them, and before them where a line went before."""
        out: list[tuple[list[Element], float]] = []
        number, blanks = 0, 0.0
        for node in paragraph.iter():
            if node.tag == _W + "t":
                blanks += _wide(node.text or "") * self.letter
            elif node.tag == _WP + "inline":
                place = self.place(node)
                before, number = number, place.line if place is not None else 0
                if number and number == before:
                    out[-1] = [*out[-1][0], node], out[-1][1] + blanks
                else:
                    out.append(([node], blanks if number and before else 0.0))
                blanks = 0.0
        return out

    def taken(self, pictures: list[Element]) -> float:
        return sum(self.extent(picture)[0] for picture in pictures) * _TWIPS / _EMU

    def fit(self, paragraph: Element, room: float) -> None:
        """What is one line in the PDF is one in Word: the blanks between its pictures go off their widths."""
        for pictures, blanks in self.lines(paragraph):
            wide = self.taken(pictures)
            if wide + blanks > room > 2 * blanks:
                self.scale(pictures, (room - blanks) / wide)

    # ---- figures with parts

    def figures(self, root: Element) -> None:
        """pandoc's table around a figure of several pictures: rows of parts as in the PDF, or no table at all."""
        for parent in list(root.iter()):
            for table in [child for child in parent if _parts(child)]:
                at = list(parent).index(table)
                parent.remove(table)
                for n, element in enumerate(self.arranged(table)):
                    parent.insert(at + n, element)

    def arranged(self, table: Element) -> list[Element]:
        blocks = [list(_blocks(cell)) for cell in _parts(table)]
        out: list[Element | _Row] = []
        waiting: list[Element] = []  # text above the first picture
        row, number, at = None, 0, 0
        for block in filter(None, blocks):
            places = [self.place(picture) for element in block for picture in _pictures(element)]
            place = next((place for place in places if place is not None and place.row), None)
            if place is not None:
                if row is None or number != place.row:
                    row, number, at = _Row(place.cells, [[] for _ in place.cells]), place.row, place.cell
                    before = at - 1 if at and not place.cells[at - 1].picture else at
                    row.content[before] += waiting
                    out.append(row)
                    waiting = []
                at = place.cell
                row.content[at] += block
            elif places:
                out += [*waiting, *block]
                waiting, row = [], None
            elif row is None:
                waiting += block
            elif at + 1 < len(row.cells) and not row.cells[at + 1].picture:
                at += 1
                row.content[at] += block
            elif at + 1 < len(row.cells) or len(row.cells) == 1 or not row.cells[at].picture or any(len(content) > 1 for content in row.content[:at]):
                row.content[at] += block
            else:  # below all of them
                out += block
                row = None
        return self.stacked([*out, *waiting])

    def stacked(self, things: list[Element | _Row]) -> list[Element]:
        out: list[Element] = []
        rows: list[_Row] = []

        def close() -> None:
            if rows:
                out.append(self.side_by_side(rows))
                rows.clear()

        def add(element: Element) -> None:
            if element.tag == _W + "p" and _pictures(element) and "Caption" not in _style_of(element):  # as the only picture of a figure
                _put(_properties(element, "pPr"), _new("pStyle", val="CaptionedFigure"))
            elif element.tag == _W + "tbl" and _pictures(element):
                self.picture_table(element, self.width)
            out.append(element)

        for thing in things:
            if isinstance(thing, _Row):
                full = [n for n, content in enumerate(thing.content) if content]
                if len(full) > 1:
                    rows.append(_Row(tuple(thing.cells[n] for n in full), [thing.content[n] for n in full]))
                    continue
                close()
                for element in (element for n in full for element in thing.content[n]):
                    add(element)
            else:
                close()
                add(thing)
        close()
        return out

    @staticmethod
    def apart(root: Element) -> None:
        """An empty paragraph between two tables that meet: Word would make one of them."""
        for parent in list(root.iter()):
            blocks = [child for child in parent if child.tag in (_W + "p", _W + "tbl")]
            for first, second in itertools.pairwise(blocks):
                if first.tag == second.tag == _W + "tbl":
                    parent.insert(list(parent).index(second), _new("p"))

    def side_by_side(self, rows: list[_Row]) -> Element:
        """A table without rules, as wide as the text; what LaTeX leaves free between the boxes is shared out among them."""
        edges: list[list[int]] = []
        for row in rows:
            widths = [max(cell.width, 0.02) * self.width for cell in row.cells]
            free = self.width - sum(widths)
            if free < 0:
                for content in row.content:
                    self.scale(content, self.width / sum(widths))
                widths, free = [width * self.width / sum(widths) for width in widths], 0
            at, own = 0.0, []
            for width in widths:
                at += width + free / len(widths)
                own.append(round(at))
            edges.append([*own[:-1], round(self.width)])
        lines: list[int] = []
        for edge in sorted({edge for own in edges for edge in own}):
            if not lines or edge - lines[-1] > 60:
                lines.append(edge)
        lines[-1] = round(self.width)

        def line(edge: int) -> int:
            return min(range(len(lines)), key=lambda n: abs(lines[n] - edge))

        table = _new("tbl", _new("tblPr", _new("tblStyle", val="FigureTable"), _new("tblW", type="dxa", w=lines[-1]), _new("tblLook", firstRow=0, lastRow=0, firstColumn=0, lastColumn=0)))
        self.no_rules(table[0], 0)
        _put(table[0], _new("tblLayout", type="fixed"))
        table.append(_new("tblGrid", *(_new("gridCol", w=b - a) for a, b in zip([0, *lines], lines, strict=False))))
        for row, own in zip(rows, edges, strict=True):
            line_ = _new("tr", _new("trPr", _new("cantSplit")))
            first = -1
            for cell, content, edge in zip(row.cells, row.content, own, strict=True):
                last = max(line(edge), first + 1)
                room = lines[last] - (lines[first] if first >= 0 else 0)
                look = _new("tcPr", _new("tcW", type="dxa", w=room))
                if last - first > 1:
                    look.append(_new("gridSpan", val=last - first))
                look.append(_new("vAlign", val=cell.align))
                centred = cell.picture or all(len(_words(p)) <= _ONE_LINE for element in content for p in element.iter(_W + "p"))
                for element in content:
                    self.in_part(element, centred)
                    if element.tag == _W + "p":
                        self.fit(element, room)
                    elif _pictures(element):
                        self.picture_table(element, room)
                    elif any(_shares(element)):  # a share of the line of its box
                        self.fit_columns(element, min(room, cell.width * self.width), _CELL_SPACE, _CELL_SPACE)
                line_.append(_new("tc", look, *content, *([_new("p")] if content[-1].tag == _W + "tbl" else [])))
                first = last
            table.append(line_)
        return table

    @staticmethod
    def in_part(element: Element, centred: bool) -> None:
        """The parts stay on one page with the title of the figure below them; longer text is not centred."""
        for paragraph in element.iter(_W + "p"):
            look = _properties(paragraph, "pPr")
            _put(look, _new("keepNext"))
            if _style_of(paragraph) == "ImageCaption":  # the title of the figure follows
                _put(look, _new("spacing", after=60))
            if not centred and (position := look.find(_W + "jc")) is not None:
                look.remove(position)

    @staticmethod
    def no_rules(look: Element, space: int) -> None:
        """Without the rules and the space of the style; also where ``FigureTable`` is not defined and the default style steps in."""
        _put(look, _new("jc", val="center"))
        _put(look, _new("tblBorders", *(_new(side, val="nil") for side in ("top", "left", "bottom", "right", "insideH", "insideV"))))
        _put(look, _new("tblCellMar", *(_new(side, w=space, type="dxa") for side in ("left", "right"))))

    def picture_table(self, table: Element, room: float) -> None:
        """A table of pictures in a figure: without rules, unless it has some of its own."""
        if any(mark.get(_W + "name", "").startswith(TABLE_MARK) for mark in table.iter(_W + "bookmarkStart")):
            self.fit_columns(table, room, _CELL_SPACE, _CELL_SPACE)
            return
        alone = len(table.findall(f"{_W}tblGrid/{_W}gridCol")) == 1
        space = self.fit_columns(table, room, *((0, 0) if alone else (15, 60)))
        look = _properties(table, "tblPr")
        self.no_rules(look, space)
        shown = look.find(_W + "tblLook")
        if shown is not None:
            shown.attrib.update({_W + "firstRow": "0", _W + "val": "0000"})

    def fit_columns(self, table: Element, room: float, least_space: int, space: int) -> int:
        """The columns as wide as the pictures and words in them, those with a share of the line as in LaTeX; the result is the space at each side of a
        cell. Where ``room`` is too narrow, the columns come closer, then the words break, between two of them, and then the pictures get smaller."""
        columns, given = table.findall(f"{_W}tblGrid/{_W}gridCol"), _shares(table)
        pictures, words, whole = ([0.0] * len(columns) for _ in range(3))  # of each column: its widest line of pictures, word and paragraph
        over: list[tuple[int, int, float, float, float]] = []  # what stands over several columns
        for column, span, cell in (place for row in table.iterfind(_W + "tr") for place in _cells(row) if sum(place[:2]) <= len(columns)):
            places = [place for picture in _pictures(cell) if (place := self.place(picture)) is not None and place.row]
            box = max((place.cells[place.cell].width * self.width for place in places if place.cells[place.cell].inside), default=0.0)  # a title in it is not wider
            for paragraph in cell.iter(_W + "p"):
                lines = self.lines(paragraph)
                text, letters = _measured(paragraph)
                wide = max((self.taken(line) + blanks for line, blanks in lines), default=0.0)
                word, all_ = (max((sum(letters[slice(*part.span())]) * self.letter + _SLACK for part in parts.finditer(text)), default=0.0) for parts in (_WORD, _LINE))
                full = box or wide + all_
                if span > 1:
                    over.append((span, column, wide, word, full))
                    continue
                pictures[column], words[column], whole[column] = max(pictures[column], wide), max(words[column], word), max(whole[column], full)
        least = [max(both) for both in zip(pictures, words, strict=True)]
        for span, column, wide, _, _ in sorted(over):  # the last one gets what is missing, as in LaTeX
            last = max((n for n in range(column, column + span) if not given[n]), default=None)
            if last is not None and (lack := wide - sum(least[column : column + span])) > 0:
                least[last] = pictures[last] = least[last] + lack
        wanted = sum(share * room or some for share, some in zip(given, least, strict=True))
        space = round(max(least_space, min(space, (room - wanted) // (2 * len(columns) or 1))))
        line = room - 2 * space * len(columns)
        if any(given):
            widths = _shared(given, least, whole, over, room, line)
            _put(_properties(table, "tblPr"), _new("tblW", type="dxa", w=round(sum(widths) + room - line)))
            for column, span, cell in (place for row in table.iterfind(_W + "tr") for place in _cells(row)):  # no picture is wider than its cell
                for paragraph in cell.iter(_W + "p"):
                    self.fit(paragraph, sum(widths[column : column + span]) + 2 * space * (span - 1) + 1)
        elif sum(least) > line > 0:
            fixed = sum(word for picture, word in zip(pictures, words, strict=True) if word > picture)
            fixed = fixed if fixed < line / 2 else 0.0
            factor = min(1.0, (line - fixed) / (sum(least) - fixed))
            self.scale([table], factor)
            widths = [word if fixed and word > picture else max(picture, word) * factor for picture, word in zip(pictures, words, strict=True)]
        else:
            widths = _grown(least, whole, line)
        for column, width in zip(columns, widths, strict=True):
            column.set(_W + "w", str(round(width + 2 * space)))
        return space

    # ---- tables

    def around(self, element: Element | None, tag: str) -> Element | None:
        while element is not None and element.tag != _W + tag:
            element = self.parents.get(element)
        return element

    def marks(self, root: Element) -> None:
        """The marks of ``wordtex`` go. The rules of the table around one are drawn, and a list item with a label of its own loses its bullet."""
        for mark in list(root.iter(_W + "bookmarkStart")):
            name = mark.get(_W + "name", "")
            if not name.startswith((TABLE_MARK, LABEL_MARK)):
                continue
            parent = self.parents[mark]
            for node in [mark, *(node for node in parent if node.tag == _W + "bookmarkEnd" and node.get(_W + "id") == mark.get(_W + "id"))]:
                parent.remove(node)
            if name.startswith(TABLE_MARK):
                table, number = self.around(parent, "tbl"), name.removeprefix(TABLE_MARK)
                if table is not None and number.isdecimal() and int(number) < len(self.source.rules):
                    self.draw(table, self.source.rules[int(number)])
            elif (paragraph := self.around(parent, "p")) is not None and self.unmarked:
                number_ = paragraph.find(f"{_W}pPr/{_W}numPr/{_W}numId")
                if number_ is not None:
                    number_.set(_W + "val", _NO_MARKER)

    @staticmethod
    def draw(table: Element, rules: TableRules) -> None:
        """The head of a table with more than one row, and the rules between its rows."""
        rows = table.findall(_W + "tr")
        if len(rows) != rules.rows:
            return
        cells = [list(_cells(row)) for row in rows]
        columns = max((column + span for column, span, _ in cells[0]), default=0)

        def goes_on(n: int, column: int) -> bool:  # into the row below
            below = next((cell for at, _, cell in cells[n] if at == column), None) if n < len(cells) else None
            merge = below.find(f"{_W}tcPr/{_W}vMerge") if below is not None else None
            return merge is not None and merge.get(_W + "val") != "restart"

        def rule(n: int, size: int, wanted: Callable[[int, int, Element], bool]) -> None:
            for column, span, cell in cells[n - 1]:
                if wanted(column, span, cell) and not goes_on(n, column):
                    borders = _properties(_properties(cell, "tcPr"), "tcBorders")
                    _put(borders, _new("bottom", val="single", sz=size, space=0, color="auto") if size else _new("bottom", val="nil"))
                    _put(cell[0], borders)

        if rules.head > 1:
            for row in rows[: rules.head]:
                _put(_properties(row, "trPr"), _new("tblHeader"))
            look = _put(_properties(table, "tblPr"), _new("tblLook"))
            look.attrib.update({_W + "val": "0020", **{_W + name: "0" for name in ("lastRow", "firstColumn", "lastColumn", "noHBand", "noVBand")}, _W + "firstRow": "1"})
            for n in range(1, rules.head):
                rule(n, 0, lambda *_: True)  # not here, where the style has it, but below the last row of the head
        same = columns == rules.columns
        for n, first, last in rules.partial:
            if 0 < n < len(rows) and n not in rules.full:  # columns that were merged into one: then those below a title for several of them
                rule(n, 4, lambda at, span, cell, a=first, b=last: a <= at + 1 and at + span <= b if same else span > 1 and bool(_words(cell).strip()))
        for n in rules.full:
            if n > 1 or rules.head != 1:
                rule(n, 6, lambda *_: True)

    def tables(self, root: Element) -> None:
        for table in root.iter(_W + "tbl"):
            look = _properties(table, "tblPr")
            style = look.find(_W + "tblStyle")
            nested = self.parents.get(table) is not None and self.parents[table].tag == _W + "tc"
            if not nested and look.find(_W + "jc") is None and (style is None or style.get(_W + "val") not in self.aligned):
                _put(look, _new("jc", val="center"))
            for row in table.iterfind(_W + "tr"):  # never over two pages; LibreOffice does not read it from the style
                _put(_properties(row, "trPr"), _new("cantSplit"))
            for merge in table.iterfind(f"{_W}tr/{_W}tc/{_W}tcPr"):
                if (rows := merge.find(_W + "vMerge")) is not None and rows.get(_W + "val") == "restart":
                    _put(merge, _new("vAlign", val="center"))  # as \multirow does
            if not nested:
                self.with_title(table)
            grid = table.findall(f"{_W}tblGrid/{_W}gridCol")
            done = look.find(_W + "tblCellMar") is not None or look.find(f"{_W}tblW[@{_W}type='dxa']") is not None  # as one of a figure
            if not nested and not done and (any(_shares(table)) or _pictures(table)):
                self.fit_columns(table, self.width, _CELL_SPACE, _CELL_SPACE)
            elif not nested and (wide := sum(_number(column, "w", 0) for column in grid)) > self.width:  # pandoc's own page is wider than a narrow column
                for column in grid:
                    column.set(_W + "w", str(int(_number(column, "w", 0) * self.width / wide)))

    def with_title(self, table: Element) -> None:
        """A table with a title, above it or below, does not go over two pages, as a float does not, and its notes stay with it. A single short note
        stands below the middle."""
        around = [element for element in self.parents.get(table, ()) if element.tag in (_W + "p", _W + "tbl")]
        at = around.index(table) if table in around else -1
        above, behind = at > 0 and _style_of(around[at - 1]) == "TableCaption", around[at + 1 : at + 4]
        titles = [element for element in behind[:1] if _style_of(element) == "ImageCaption"]
        notes = list(itertools.takewhile(lambda element: _style_of(element) == "TableNote", behind[len(titles) :]))
        if len(notes) == 1 and len(_words(notes[0])) <= _ONE_LINE:
            _put(_properties(notes[0], "pPr"), _new("jc", val="center"))
        rows = table.findall(_W + "tr")
        if (above or titles) and len(rows) <= _ONE_PAGE:
            for element in [*rows, *titles, *notes[:1]][:-1]:  # each stays with what follows it
                for paragraph in element.iter(_W + "p"):
                    _put(_properties(paragraph, "pPr"), _new("keepNext"))

    # ---- proofs

    def proofs(self, root: Element) -> None:
        """The box at the end of a proof stands at the right margin, in the last line where that is text."""
        for box in [p for p in root.iter(_W + "p") if _words(p).strip() == "□" and not _pictures(p)]:
            around = self.parents.get(box)
            if around is None or around.tag == _W + "tc":
                continue
            siblings = list(around)
            before = siblings[siblings.index(box) - 1] if box is not siblings[0] else None
            own_line = before is None or before.tag != _W + "p" or before.find(f"{_W}pPr/{_W}numPr") is not None or next(before.iter(_M + "oMathPara"), None) is not None
            if own_line or not _words(before) or "Caption" in _style_of(before) or _pictures(before):  # type: ignore[arg-type]
                _put(_properties(box, "pPr"), _new("jc", val="right"))
                continue
            _put(_properties(before, "pPr"), _new("tabs", _new("tab", val="right", pos=round(self.width))))  # type: ignore[arg-type]
            before.append(_new("r", _new("tab")))  # type: ignore[union-attr]
            before.extend(child for child in box if child.tag != _W + "pPr")  # type: ignore[union-attr]
            around.remove(box)


def _cells(row: Element) -> Iterator[tuple[int, int, Element]]:
    """``(first column, number of columns, cell)`` of a row."""
    at = int(_number(row.find(f"{_W}trPr/{_W}gridBefore"), "val", 0))
    for cell in row.iterfind(_W + "tc"):
        span = max(1, int(_number(cell.find(f"{_W}tcPr/{_W}gridSpan"), "val", 1)))
        yield at, span, cell
        at += span


def _shares(table: Element) -> list[float]:
    r"""Of each column the share of the line that LaTeX gives it (``p{0.3\linewidth}``), or 0. pandoc counts them on a page of its own, and sets the
    columns without one to 0: in a table like that Word prints one letter below the other."""
    grid, look = table.findall(f"{_W}tblGrid/{_W}gridCol"), table.find(_W + "tblPr")
    width, layout = (look.find(_W + tag) if look is not None else None for tag in ("tblW", "tblLayout"))
    read = width is not None and width.get(_W + "type") == "pct" and layout is not None and layout.get(_W + "type") == "fixed"
    return [_number(column, "w", 0) / 7920 if read else 0.0 for column in grid]


def _grown(least: list[float], full: list[float], room: float, rates: list[float] | None = None) -> list[float]:
    """Widths of ``room`` together, from the ``least`` ones to the ``full`` ones: all grow at the same rate, so what is short is whole first. Where the
    least are too much, all of them smaller."""
    if sum(least) >= room:
        return [some * max(0.0, room) / (sum(least) or 1.0) for some in least]

    def grown(rate: float) -> list[float]:
        return [max(some, min(all_, rate * own)) for some, all_, own in zip(least, full, rates or [1.0] * len(least), strict=True)]

    low, high = 0.0, max(1.0, *full) / min(rates or [1.0])
    for _ in range(50):
        middle = (low + high) / 2
        low, high = (middle, high) if sum(grown(middle)) <= room else (low, middle)
    return grown(low)


def _shared(given: list[float], least: list[float], whole: list[float], over: list[tuple[int, int, float, float, float]], room: float, line: float) -> list[float]:
    """The widths of the columns when ``given`` has a share of ``room`` for some of them; ``line``: what is free for all. What the others hold stays in
    one line, where that leaves each of those at least half of its width. Else it breaks, as in an ``X`` column, and those keep theirs."""
    full = [share * room or max(both) for share, both in zip(given, zip(least, whole, strict=True), strict=True)]
    for span, column, _, word, text in sorted(over):  # a head over several columns makes the last of them wider, and a long note breaks
        last = max((n for n in range(column, column + span) if not given[n]), default=None)
        if last is not None:
            taken = sum(full[column : column + span])
            full[last] += max(0.0, word - taken, min(text - taken, line - sum(full)))
    least = [min(both) for both in zip(least, full, strict=True)]
    columns = list(zip(given, least, full, strict=True))
    for floor in ([max(some, all_ / 2) if share else all_ for share, some, all_ in columns], [all_ if share else some for share, some, all_ in columns]):
        if sum(floor) <= line:
            least = floor
            break
    return _grown(least, full, line, [share or 1 / len(given) for share in given])


def _text_size(root: Element) -> tuple[float, float]:
    """Width and height of the text in twips; Word's own page where the file sets none."""
    section = next(reversed(list(root.iter(_W + "sectPr"))), None)
    page, margins, columns = (section.find(_W + tag) if section is not None else None for tag in ("pgSz", "pgMar", "cols"))
    width = _number(page, "w", 12240) - _number(margins, "left", 1800) - _number(margins, "right", 1800) - _number(margins, "gutter", 0)
    height = _number(page, "h", 15840) - abs(_number(margins, "top", 1440)) - abs(_number(margins, "bottom", 1440))
    count = _number(columns, "num", 1)
    if count > 1:
        width = (width - (count - 1) * _number(columns, "space", 720)) / count
    return (width if width > 1000 else 8640.0), (height if height > 1000 else 12960.0)


def _aligned_styles(styles: bytes) -> set[str]:
    """The table styles with an alignment, their own or that of the style they stand on."""
    root = _xml_part(styles)
    found = {style.get(_W + "styleId", ""): style for style in root.iter(_W + "style") if style.get(_W + "type") == "table"}
    out = set()
    for name, style in found.items():
        seen: set[str] = set()
        while style is not None and style.get(_W + "styleId", "") not in seen:
            seen.add(style.get(_W + "styleId", ""))
            if style.find(f"{_W}tblPr/{_W}jc") is not None:
                out.add(name)
            base = style.find(_W + "basedOn")
            style = found.get(base.get(_W + "val", "")) if base is not None else None  # type: ignore[assignment]
    return out


def _letter_size(styles: bytes) -> float:
    """The size of the letters of the text in twips: that of its style, of the document, or that of Word."""
    root = _xml_part(styles)
    normal = [style for style in root.iter(_W + "style") if style.get(_W + "type") == "paragraph" and style.get(_W + "default") in ("1", "true")]
    sizes = [node for place in (*normal, *root.iter(_W + "rPrDefault")) for node in place.iterfind(f"{_W}rPr/{_W}sz")]
    return 10 * _number(sizes[0] if sizes else None, "val", 20)


def _written(root: Element, data: bytes) -> bytes:
    """``root`` as XML with the prefixes of ``data``: an attribute such as ``mc:Ignorable`` names them."""
    declared = {}
    for _, (prefix, uri) in ElementTree.iterparse(io.BytesIO(data), events=("start-ns",)):
        declared.setdefault(prefix, uri)
    for prefix, uri in declared.items():
        if prefix and re.fullmatch(r"ns\d+", prefix) is None:
            ElementTree.register_namespace(prefix, uri)
    text = ElementTree.tostring(root, encoding="unicode")
    end = text.index(">")
    missing = "".join(f' xmlns:{prefix}="{uri}"' for prefix, uri in declared.items() if prefix and f"xmlns:{prefix}=" not in text[:end])
    return ('<?xml version="1.0" encoding="UTF-8"?>\n' + text[:end].removesuffix("/") + missing + ("/" if text[end - 1] == "/" else "") + text[end:]).encode("utf-8")


def _only_known_styles(root: Element, styles: bytes) -> None:
    """A style that the template does not have is not named: Word takes its default then as well, but LibreOffice takes the tables apart."""
    known = {style.get(_W + "styleId") for style in _xml_part(styles).iter(_W + "style")}
    for look in root.iter():
        for named in [node for node in look if node.tag in (_W + "pStyle", _W + "rStyle", _W + "tblStyle") and node.get(_W + "val") not in known]:
            look.remove(named)


def finish(data: bytes, source: WordSource) -> bytes:
    """The file ``data`` with its pictures, tables and braces as they are in the PDF; ``source``: what the export knows of them."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = [(info, archive.read(info)) for info in archive.infolist()]
    parts = {info.filename: body for info, body in entries}
    document = _xml_part(parts["word/document.xml"])
    width, height = _text_size(document)
    unmarked = f'w:numId="{_NO_MARKER}"'.encode() in parts.get("word/numbering.xml", b"")
    work = _Finish(source, width, height, _aligned_styles(parts["word/styles.xml"]), unmarked, _letter_size(parts["word/styles.xml"]))
    new: dict[str, bytes] = {}
    for name in ("word/document.xml", "word/footnotes.xml"):
        if name in parts:
            root = document if name == "word/document.xml" else _xml_part(parts[name])
            work.run(root)
            _only_known_styles(root, parts["word/styles.xml"])
            new[name] = _written(root, parts[name])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        for info, body in entries:
            target.writestr(info, new.get(info.filename, body))
    return output.getvalue()
