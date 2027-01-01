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
    parents: dict[Element, Element] = field(default_factory=dict)

    def run(self, root: Element) -> None:
        for look in root.iter(_W + "pPr"):  # pandoc writes the alignment of a picture in a cell twice
            for extra in [node for n, node in enumerate(look) if any(node.tag == other.tag for other in look[:n])]:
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

    # ---- figures with parts

    def figures(self, root: Element) -> None:
        """pandoc's table around a figure of several pictures: rows of parts as in the PDF, or no table at all."""
        for parent in list(root.iter()):
            for table in [child for child in parent if child.tag == _W + "tbl"]:
                style = table.find(f"{_W}tblPr/{_W}tblStyle")
                if style is not None and style.get(_W + "val") == "FigureTable":
                    at = list(parent).index(table)
                    parent.remove(table)
                    for n, element in enumerate(self.arranged(table)):
                        parent.insert(at + n, element)

    def arranged(self, table: Element) -> list[Element]:
        blocks = [[child for child in cell if child.tag != _W + "tcPr" and not _empty(child)] for cell in table.iterfind(f"{_W}tr/{_W}tc")]
        out: list[Element | _Row] = []
        waiting: list[Element] = []  # text above the first picture
        row, number, at = None, 0, 0
        for block in filter(None, blocks):
            for inner in block:
                if inner.tag == _W + "tbl" and _pictures(inner):
                    self.picture_table(inner)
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
                look = _new("tcPr", _new("tcW", type="dxa", w=lines[last] - (lines[first] if first >= 0 else 0)))
                if last - first > 1:
                    look.append(_new("gridSpan", val=last - first))
                look.append(_new("vAlign", val=cell.align))
                centred = cell.picture or all(len(_words(p)) <= _ONE_LINE for element in content for p in element.iter(_W + "p"))
                for element in content:
                    self.in_part(element, centred)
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

    def picture_table(self, table: Element) -> None:
        """A table of pictures in a figure: without rules, unless it has some of its own, and its columns as wide as the pictures."""
        ruled = any(mark.get(_W + "name", "").startswith(TABLE_MARK) for mark in table.iter(_W + "bookmarkStart"))
        space = 2 * (_CELL_SPACE if ruled else 60)
        if not ruled:
            look = _properties(table, "tblPr")
            self.no_rules(look, 60)
            shown = look.find(_W + "tblLook")
            if shown is not None:
                shown.attrib.update({_W + "firstRow": "0", _W + "val": "0000"})
        grid = table.find(_W + "tblGrid")
        columns = list(grid) if grid is not None else []
        widths = [0.0] * len(columns)
        for row in table.iterfind(_W + "tr"):
            for column, span, cell in _cells(row):
                if span == 1 and column < len(widths):
                    lines = [sum(self.extent(picture)[0] for picture in _pictures(p)) * _TWIPS / _EMU or 100 * len(_words(p)) for p in cell.iter(_W + "p")]
                    widths[column] = max(widths[column], *lines, 0) if lines else widths[column]
        total = sum(width + space for width in widths)
        if total > self.width > space * len(widths):
            factor = (self.width - space * len(widths)) / sum(widths)
            self.scale([table], factor)
            widths = [width * factor for width in widths]
        for column, width in zip(columns, widths, strict=True):
            column.set(_W + "w", str(round(width + space)))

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
            width, layout = look.find(_W + "tblW"), look.find(_W + "tblLayout")
            if not nested and width is not None and width.get(_W + "type") == "pct" and layout is not None and layout.get(_W + "type") == "fixed":
                self.columns(table, look)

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

    def columns(self, table: Element, look: Element) -> None:
        """Columns with a width are as wide as in LaTeX: pandoc counts them on a page of its own, and without the space between them."""
        grid = table.findall(f"{_W}tblGrid/{_W}gridCol")
        given = [_number(column, "w", 0) for column in grid]
        shares = [width / 7920 for width in given]
        if not shares or min(shares) <= 0 or sum(shares) > 1.5:
            return
        space = 2 * _CELL_SPACE
        widths = [share * self.width + space for share in shares]
        if sum(widths) > self.width:
            widths = [width * self.width / sum(widths) for width in widths]
        _put(look, _new("tblW", type="dxa", w=round(sum(widths))))
        for column, width in zip(grid, widths, strict=True):
            column.set(_W + "w", str(round(width)))
        for row in table.iterfind(_W + "tr"):
            for column, span, cell in _cells(row):
                room = (sum(widths[column : column + span]) - space) * _EMU / _TWIPS
                for picture in _pictures(cell):
                    width, _ = self.extent(picture)
                    if width > room > 0:
                        self.scale([picture], room / width)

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


def finish(data: bytes, source: WordSource) -> bytes:
    """The file ``data`` with its pictures, tables and braces as they are in the PDF; ``source``: what the export knows of them."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = [(info, archive.read(info)) for info in archive.infolist()]
    parts = {info.filename: body for info, body in entries}
    document = _xml_part(parts["word/document.xml"])
    width, height = _text_size(document)
    unmarked = f'w:numId="{_NO_MARKER}"'.encode() in parts.get("word/numbering.xml", b"")
    work = _Finish(source, width, height, _aligned_styles(parts["word/styles.xml"]), unmarked)
    new: dict[str, bytes] = {}
    for name in ("word/document.xml", "word/footnotes.xml"):
        if name in parts:
            root = document if name == "word/document.xml" else _xml_part(parts[name])
            work.run(root)
            new[name] = _written(root, parts[name])
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as target:
        for info, body in entries:
            target.writestr(info, new.get(info.filename, body))
    return output.getvalue()
