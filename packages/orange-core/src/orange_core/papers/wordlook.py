r"""What LaTeX shows on paper and pandoc does not carry over: how wide a picture is printed, which pictures stand side by
side, and the rules inside a table.

:func:`picture_places` reads the text while the boxes are still in it. It follows the lengths as LaTeX does: in a
``minipage`` or a ``subfigure`` ``\textwidth``, ``\columnwidth`` and ``\linewidth`` are the width of the box, in a
``\parbox``, a ``\subcaptionbox`` or a ``p`` column only ``\linewidth`` is, in a ``\subfloat`` none of them. A picture without a
size has the one its file gives. The results are shares of the text width, so they hold for any page.

:func:`table_rules` notes the rules of a table under a mark in one of its cells. :mod:`~orange_core.papers.wordfinish` puts
both into the finished file.
"""

from __future__ import annotations

import io
import re
import struct
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from orange_core.papers.texscan import read_group, skip_space
from orange_core.papers.wordmacros import definitions
from orange_core.papers.wordnumbers import FLOATS, SUBFLOAT_COMMANDS, SUBFLOATS, read_options
from orange_core.papers.wordscan import (
    GLUE,
    PRIVATE,
    Edit,
    Env,
    Source,
    calls,
    commands,
    environments,
    math_mask,
    read_arguments,
    row_end,
    separators,
)
from orange_core.papers.wordtables import behind_rules, longtable_parts

__all__ = ["LABEL_MARK", "PICTURE_OPTIONS", "TABLE_MARK", "Cell", "Place", "TableRules", "natural_size", "note_partial_rules", "picture_places", "read_length", "table_rules"]

Lengths = dict[str, float]  # the name of a length (``linewidth``, ``em``) -> points of TeX
Types = Mapping[str, tuple[int, str]]  # the letter of a column type -> how many arguments it takes, and what it stands for
Size = tuple[float, float]

_BP = 72.27 / 72
_UNBROKEN = {" unbroken": 1.0}  # in a box as wide as its content
_UNITS = {
    "pt": 1.0, "bp": _BP, "px": _BP, "in": 72.27, "cm": 72.27 / 2.54, "mm": 72.27 / 25.4, "pc": 12.0, "sp": 1 / 65536,
    "dd": 1238 / 1157, "cc": 12 * 1238 / 1157,
}  # fmt: skip
_TOKEN = re.compile(r"\s*(?:(\d+(?:[.,]\d*)?|[.,]\d+)|\\([A-Za-z@]+)|(?:true\s*)?([a-z]{2})(?![a-z])|([-+*/(){}]))")
#: the options of ``\includegraphics`` that are read here
PICTURE_OPTIONS = frozenset({"width", "height", "totalheight", "scale", "keepaspectratio", "max width", "max height", "trim", "viewport", "clip"})
#: a link target of this name and a number stands in a table with rules (:func:`table_rules`)
TABLE_MARK = "orange-table-"
#: and one of this name behind the label of a list item that Word does not count
LABEL_MARK = "orange-label-"
# text width, column and text height of classes, with an option or without, and of packages that set their own page: the first that fits
_PAGES = {
    "IEEEtran conference": (516.0, 252.0, 672.0), "IEEEtran": (516.0, 252.0, 696.0), "mnras": (508.0, 244.0, 682.0), "llncs": (347.1, 347.1, 549.1),
    "acmart": (506.3, 241.1, 626.0), "elsarticle 1p": (384.0, 384.0, 562.0), "elsarticle 3p": (468.0, 468.0, 622.0), "elsarticle 5p": (522.0, 252.0, 682.0),
    "revtex4-. (?:twocolumn|reprint)": (510.0, 246.0, 672.0), "revtex4-.": (510.0, 510.0, 672.0), "scrartcl": (418.3, 418.3, 595.8),
    "neurips": (397.5, 397.5, 650.4), "iclr": (397.5, 397.5, 650.4), "icml": (487.8, 234.9, 650.4), "cvpr": (496.9, 237.1, 641.0), "iccv": (496.9, 237.1, 641.0),
    "eccv": (347.1, 347.1, 549.1), "acl": (455.2, 219.1, 705.0), "aaai": (505.9, 239.4, 650.4),
}  # fmt: skip
_BOX_ENVS = dict.fromkeys(("minipage", *SUBFLOATS), "ooom") | {"varwidth": "om"}
_LIST_MARGINS = (2.5, 2.2, 1.87, 1.7)  # in em, of the first to the fourth level
_LISTS = frozenset({"itemize", "enumerate", "description"})
_QUOTES = frozenset({"quote", "quotation", "verse"})
_TABLES = frozenset({"tabular", "tabular*", "tabularx", "longtable", "longtable*"})
_COMMAND_BOXES = {"parbox": "ooomm", **SUBFLOAT_COMMANDS}
_SCALED = {"resizebox": "*mmm", "scalebox": "mom", "adjustbox": "mm"}
_BREAK = re.compile(
    r"\\\\|\n[ \t]*\n|\\(?:newline|linebreak|par|vskip|hrule|caption|captionof|begin|end)(?![A-Za-z])"
)  # what ends a line between two boxes
# what stands between two boxes of a line; TeX skips the blanks behind a command that is a word
_GAP = re.compile(
    rf"\\hspace(?P<fixed>\*?)\s*\{{(?P<space>[^{{}}]*)\}}|\\hskip\s*(?P<skip>{GLUE})\s?|"
    r"\\(?P<name>hfill?|hss|q?quad|enspace|enskip|thinspace|space)(?![A-Za-z])\s*|(?P<thin>\\,)|(?P<blank>~|\\?\s+)"
)
_LINE_END = re.compile(r"\\\\|\n[ \t]*\n|\\(?:newline|par)(?![A-Za-z])")
_BLANK = 0.3  # em: a blank in a full line; TeX squeezes it a little before it breaks a line that is centred
_GAPS = {"quad": 1.0, "qquad": 2.0, "enspace": 0.5, "enskip": 0.5, "thinspace": 1 / 6, "space": _BLANK}  # in em
_DEF = re.compile(r"\\[egx]?def\s*\\([A-Za-z@]+)\s*(?=\{)")
_SET = re.compile(r"\\(setlength|addtolength)\s*(?:\{\s*\\([A-Za-z]+)\s*\}|\\([A-Za-z]+))\s*(?=\{)")
# what is measured here by these lengths has to know them: set to a value nobody can read, they stay as they were
_NEEDED = frozenset({"textwidth", "textheight", "columnwidth", "linewidth", "hsize", "columnsep", "tabcolsep"})
_INVISIBLE = re.compile(
    r"\\(?:caption(?:of|setup)?|label|vspace\*?|centering)(?![A-Za-z])\*?(?:\s*(?:\[[^]]*\]|\{(?:[^{}]|\{[^{}]*\})*\}))*|"
    r"\\c(?:midrule|line)\s*(?:\([^)]*\))?\s*\{[^{}]*\}|\\multicolumn\s*\{[^{}]*\}\s*\{(?:[^{}]|\{[^{}]*\})*\}|\\[A-Za-z]+|[{}\s~]"
)


def _letters(text: str) -> int:
    """About how many letters wide ``text`` is, with the spaces between its words."""
    return len(" ".join(_INVISIBLE.sub(lambda found: " " if found[0] in "~ \t\n" else "", text).split()))


def _text_lines(text: str, start: int, end: int) -> list[tuple[int, int]]:
    """Where the lines between ``start`` and ``end`` begin and end that the text itself divides, without what divides them."""
    lines, at = [], start
    for found in _LINE_END.finditer(text, start, end):
        lines.append((at, max(at, found.start())))
        at = min(end, row_end(text, found.end())) if found[0] == "\\\\" else found.end()
    return [(a, b) for a, b in [*lines, (at, end)] if text[a:b].strip()]


@dataclass(frozen=True)
class Cell:
    """One of the boxes that stand side by side in a float."""

    width: float  # share of the text width
    picture: bool  # whether it holds one
    align: str = "bottom"
    inside: bool = False  # whether it stands in a cell of a table, not around one


@dataclass(frozen=True)
class Place:
    """How LaTeX prints a picture; sizes are shares of the text width (in a paper of two columns: of the column)."""

    width: float | None = None
    height: float | None = None
    points: Size | None = None  # its size instead, when it goes by that of the letters
    crop: tuple[float, float, float, float] | None = None  # left, top, right, bottom: the shares that are cut away
    unread: tuple[str, ...] = ()  # the options with a length that could not be read
    around: tuple[str, ...] = ()  # the widths of what it stands in that could not be read, as they are written
    line: int = 0  # the number of the line it shares with other pictures, nothing but blanks between them; 0: alone
    row: int = 0  # the number of its row of boxes; 0 without one
    cell: int = 0
    cells: tuple[Cell, ...] = ()


@dataclass(frozen=True)
class TableRules:
    """The rules inside a table: behind which rows, counted from 1."""

    rows: int
    head: int  # so many rows are the head of the table; 0: it has none, or nobody knows
    full: frozenset[int] = frozenset()
    partial: tuple[tuple[int, int, int], ...] = ()  # row, first and last column
    columns: int = 0  # which the table had when these were counted


# ---- lengths


def read_length(text: str, known: Mapping[str, float]) -> float | None:
    r"""``0.45\linewidth``, ``\dimexpr\linewidth-2cm\relax``, ``(\linewidth - 6pt) * \real{0.4}`` in points of TeX; a number alone
    counts in bp, as graphicx reads it. ``None``: a length nobody knows."""
    tokens: list[tuple[str, str]] = []
    at, text = 0, text.strip()
    while at < len(text):
        found = _TOKEN.match(text, at)
        if found is None:
            return None
        kind = ("number", "word", "unit", "sign")[found.lastindex - 1]  # type: ignore[operator]
        if (kind, found[found.lastindex]) != ("word", "relax"):  # type: ignore[index]
            tokens.append((kind, found[found.lastindex]))  # type: ignore[index]
        at = found.end()
    i = 0

    def ahead() -> tuple[str, str]:
        return tokens[i] if i < len(tokens) else ("", "")

    def take() -> tuple[str, str]:
        nonlocal i
        i += 1
        return tokens[i - 1] if i <= len(tokens) else ("", "")

    def one() -> tuple[float, int]:  # a value and its dimension
        kind, what = take()
        if (kind, what) in (("sign", "-"), ("sign", "+")):
            value, power = one()
            return -value if what == "-" else value, power
        if kind == "sign" and what in "({":
            value = total()
            if take()[1] != {"(": ")", "{": "}"}[what]:
                raise ValueError(text)
            return value
        if kind == "word" and what in ("dimexpr", "glueexpr", "numexpr"):
            return total()
        if kind == "word" and what == "real":
            return one()
        if kind == "number":
            number = float(what.replace(",", "."))
            if ahead()[0] in ("word", "unit"):
                value, power = one()
                return number * value, power
            return number, 0
        if kind == "word" and what in known:
            return known[what], 1
        if kind == "unit" and (what in _UNITS or what in known):
            return _UNITS.get(what) or known[what], 1
        raise ValueError(text)

    def product() -> tuple[float, int]:
        value, power = one()
        while ahead()[1] in ("*", "/") and ahead()[1]:
            sign = take()[1]
            other, its = one()
            value, power = (value * other, power + its) if sign == "*" else (value / other, power - its)
        return value, power

    def total() -> tuple[float, int]:
        value, power = product()
        while ahead()[1] in ("+", "-") and ahead()[1]:
            sign = take()[1]
            other, its = product()
            if its != power:
                raise ValueError(text)
            value += other if sign == "+" else -other
        return value, power

    try:
        value, power = total()
    except (ValueError, ZeroDivisionError, RecursionError):
        return None
    if i < len(tokens) or power not in (0, 1):
        return None
    return value if power else value * _BP


@dataclass(frozen=True)
class _Template:
    """What the main file and the ``files`` it reads name: what several of them define in different ways is not known, unless the main file has it."""

    main: str
    files: tuple[str, ...] = ()
    macros: dict[str, str] = field(default_factory=dict)  # those without arguments: ``0.48\\columnwidth``
    types: dict[str, tuple[int, str]] = field(default_factory=dict)  # of columns

    @staticmethod
    def of(main: str, files: Iterable[str]) -> _Template:
        found = _Template(main, tuple(files))
        for texts in (found.files, (main,)):
            macros: dict[str, set[str]] = {}
            types: dict[str, set[tuple[int, str]]] = {}
            for text in texts:
                for d in definitions(text):
                    if not d.args and not d.foreign and not (texts == (main,) and d.command == "providecommand" and d.name in found.macros):
                        macros.setdefault(d.name, set()).add(d.body)
                for word in _DEF.finditer(text):
                    macros.setdefault(word[1], set()).add((read_group(text, word.end()) or ("",))[0])
                for call in calls(text, {"newcolumntype": "mom"}):
                    count = call.args[1].text.strip() if call.args[1] else "0"
                    types.setdefault(call.args[0].text.strip(), set()).add((int(count) if count.isdecimal() else 0, call.args[2].text))
            for known, new in ((found.macros, macros), (found.types, types)):
                for name, meant in new.items():
                    known.pop(name, None)  # type: ignore[attr-defined]
                    if len(meant) == 1:
                        known[name] = meant.pop()  # type: ignore[index]
        return found

    def spelled(self, length: str) -> str:
        """``length`` with the macros of the template."""
        for _ in range(10):
            new = re.sub(r"\\([A-Za-z@]+)[ \t]*", lambda word: self.macros.get(word[1], word[0]), length)
            if new == length or len(new) > 2000:
                break
            length = new
        return length


def _page(template: _Template) -> Lengths:
    """The lengths of the page the main file of the template sets, and those of their own its files have. `` frame``: what a picture is a share of."""
    main = template.main
    found = next(calls(main, {"documentclass": "om"}), None)
    options, name = (found.args[0].text if found and found.args[0] else "", found.args[1].text.strip()) if found else ("", "article")
    words = [word.strip() for word in options.split(",")]
    size = next((float(m[1]) for word in words if (m := re.fullmatch(r"(\d+(?:\.\d+)?)pt", word))), 10.0)
    size = {"zihao=-4": 12.0, "zihao=5": 10.5}.get(next((word.replace(" ", "") for word in words if word.startswith("zihao")), ""), size)
    lengths = {"em": size, "ex": 0.43 * size, "baselineskip": 1.2 * size, "tabcolsep": 6.0, "columnsep": 10.0, "fboxsep": 3.0, "fboxrule": 0.4, "arrayrulewidth": 0.4, "parindent": 1.5 * size}
    paper = (597.5, 845.0) if "a4paper" in main else (614.3, 794.97)
    lengths |= {"paperwidth": paper[0], "paperheight": paper[1]}
    two = "twocolumn" in words or re.search(r"\\twocolumn(?![A-Za-z])", main) is not None
    width = 360.0 if 10.5 < size < 11.5 else 390.0 if size >= 11.5 else 345.0
    height = 0.7 * paper[1]
    loaded = [*(f"{name} {word}" for word in words), name, *(part.strip() for call in calls(main, {"usepackage": "om", "RequirePackage": "om"}) for part in call.args[1].text.split(","))]
    own = next((page for key, page in _PAGES.items() if any(re.match(key + r"(?![a-z])", part) for part in loaded)), None)
    if own is not None and not {"onecolumn", "acmsmall", "acmlarge", "manuscript"} & {*words}:
        width, its, height = own
        if its < width:
            two, lengths["columnsep"] = True, width - 2 * its
    elif two:
        width = 469.0
    given: dict[str, str] = {}
    fixed = -1  # where geometry set the page for the last time
    for call in calls(main, {"usepackage": "om", "geometry": "m"}):
        if call.name == "usepackage" and call.args[1].text.strip() != "geometry":
            continue
        given |= read_options(call.args[0].text) if call.args[0] else {}
        fixed = call.start

    def side(names: tuple[str, ...], page: float, body: tuple[str, ...]) -> float | None:
        direct = next((read_length(given[key], lengths) for key in body if key in given), None)
        if direct is not None:
            return direct
        margins = [next((read_length(given[key], lengths) for key in keys.split() if key in given), None) for keys in names]
        if margins == [None, None]:
            return None
        first, second = margins
        return page - (first if first is not None else second) - (second if second is not None else first)  # type: ignore[operator]

    if given:
        both = [part.strip() for part in re.split(r",", given.get("total", given.get("body", "")).strip("{}"))]
        if len(both) == 2:
            given |= {"textwidth": both[0], "textheight": both[1]}
        width = side(("left lmargin inner hmargin margin", "right rmargin outer hmargin margin"), paper[0], ("textwidth", "width")) or width
        height = side(("top tmargin vmargin margin", "bottom bmargin vmargin margin"), paper[1], ("textheight", "height")) or height
        lengths["columnsep"] = read_length(given.get("columnsep", ""), lengths) or lengths["columnsep"]

    def column() -> Lengths:  # as the class sets it, and \begin{document} once more
        its = (lengths["textwidth"] - lengths["columnsep"]) / 2 if two else lengths["textwidth"]
        return _columns_of(its if its > 0 else width)

    lengths |= {"textwidth": width, "textheight": height}
    lengths |= column()
    of_page = frozenset(lengths)  # what a style file does to those is not followed: _PAGES has the page of the common ones
    for text in template.files:
        for _, command, name, value in _set_lengths(text):
            if name not in of_page:
                _assign(lengths, command, name, template.spelled(value))
    for at, command, name, value in _set_lengths(main):
        if at > fixed or name not in ("textwidth", "textheight", *given):  # geometry sets what its options name once more
            _assign(lengths, command, name, template.spelled(value))
    return lengths | column()


def _columns_of(column: float) -> Lengths:
    return {"columnwidth": column, "linewidth": column, "hsize": column, " frame": column}


def _set_lengths(text: str, start: int = 0, end: int | None = None) -> Iterator[tuple[int, str, str, str]]:
    r"""``(offset, command, name, value)`` of every ``\setlength`` and ``\addtolength``."""
    for found in _SET.finditer(text, start, len(text) if end is None else end):
        value = read_group(text, found.end())
        if value is not None:
            yield found.start(), found[1], found[2] or found[3], value[0]


def _group_ends(text: str, places: Iterable[int]) -> dict[int, int]:
    """Where the group ends that each of ``places`` stands in; one that stands in none is left out."""
    ends: dict[int, int] = {}
    waiting, open_groups = sorted(places, reverse=True), [[]]  # type: ignore[var-annotated]
    for found in re.finditer(r"\\.|[{}]", text, re.DOTALL) if waiting else ():
        while waiting and waiting[-1] < found.start():
            open_groups[-1].append(waiting.pop())
        if found[0] == "{":
            open_groups.append([])
        elif found[0] == "}" and len(open_groups) > 1:
            ends |= dict.fromkeys(open_groups.pop(), found.start())
    return ends


def _assign(lengths: Lengths, command: str, name: str, value: str) -> None:
    new = read_length(value, lengths)
    if new is None:
        if name not in _NEEDED:
            lengths.pop(name, None)
    else:
        lengths[name] = new + (lengths.get(name, 0.0) if command == "addtolength" else 0.0)


# ---- the size a file gives its picture


def natural_size(data: bytes) -> Size | None:
    """The size of a picture without options in bp: by the density of its file, or 72 dots to an inch."""
    try:
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return _png_size(data)
        if data.startswith(b"\xff\xd8\xff"):
            return _jpeg_size(data)
        if data.startswith(b"%PDF-"):
            return _pdf_size(data)
    except Exception:
        return None
    return None


def _png_size(data: bytes) -> Size:
    width, height = struct.unpack(">II", data[16:24])
    across, down, at = 72.0, 72.0, 8
    while at + 8 <= len(data):
        length, kind = struct.unpack(">I4s", data[at : at + 8])
        if kind == b"pHYs":
            x, y, unit = struct.unpack(">IIB", data[at + 8 : at + 17])
            if unit == 1 and x and y:
                across, down = x * 0.0254, y * 0.0254
        if kind in (b"pHYs", b"IDAT"):
            break
        at += 12 + length
    return width * 72 / across, height * 72 / down


def _jpeg_size(data: bytes) -> Size | None:
    across, down, at = 72.0, 72.0, 2
    while at + 4 <= len(data) and data[at] == 0xFF:
        marker, length = data[at + 1], int.from_bytes(data[at + 2 : at + 4], "big")
        if marker == 0xE0 and data[at + 4 : at + 9] == b"JFIF\0":
            unit, x, y = struct.unpack(">BHH", data[at + 11 : at + 16])
            if unit in (1, 2) and x and y:
                across, down = (x, y) if unit == 1 else (x * 2.54, y * 2.54)
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            height, width = struct.unpack(">HH", data[at + 5 : at + 9])
            return width * 72 / across, height * 72 / down
        at += 2 + length
    return None


def _pdf_size(data: bytes) -> Size:
    from pypdf import PdfReader

    page = PdfReader(io.BytesIO(data)).pages[0]
    width, height = float(page.cropbox.width), float(page.cropbox.height)
    return (height, width) if (page.rotation or 0) % 180 else (width, height)


# ---- where the pictures stand


@dataclass
class _Picture:
    start: int
    end: int
    size: tuple[float | None, float | None]  # in points of TeX
    frame: float  # the width it is a share of
    crop: tuple[float, float, float, float] | None
    letters: bool  # its size goes by that of the letters
    unread: tuple[str, ...]
    room: float  # the width of the line it stands in; infinite where TeX breaks none
    line: int = 0
    row: tuple[int, int, tuple[Cell, ...]] = (0, 0, ())


@dataclass
class _Box:
    start: int
    body_start: int
    body_end: int
    end: int
    width: float | None
    frame: float
    align: str = "bottom"


@dataclass
class _Scaled:
    start: int
    end: int
    how: Callable[[Size], float]  # the natural size of its content -> the factor


@dataclass
class _Reader:
    """One walk through the text with the lengths that hold at each place."""

    text: str
    data: Mapping[str, bytes]
    template: _Template
    lengths: Lengths
    pictures: list[_Picture] = field(default_factory=list)
    boxes: list[_Box] = field(default_factory=list)
    scaled: list[_Scaled] = field(default_factory=list)
    tables: list[Env] = field(default_factory=list)
    unread: list[tuple[int, int, str]] = field(default_factory=list)  # from where to where a width holds that cannot be read, and that width

    def run(self) -> dict[int, Place]:
        self._walk()
        open_boxes = [box for box in self.boxes if box.width is None]  # as wide as what they hold
        for thing in sorted([*open_boxes, *self.scaled], key=lambda thing: -thing.start):  # the inner ones first
            if isinstance(thing, _Box):
                thing.width = self._extent(thing.body_start, thing.body_end)[0]
                continue
            factor = thing.how(self._extent(thing.start, thing.end))
            for picture in self._within(self.pictures, thing.start, thing.end):
                picture.size = tuple(None if side is None else side * factor for side in picture.size)  # type: ignore[assignment]
            for box in self._within(self.boxes, thing.start, thing.end):
                box.width = (box.width or 0.0) * factor
        self._rows()
        self._lines()
        return {picture.start: self._place(picture) for picture in self.pictures}

    @staticmethod
    def _within(things: Iterable, start: int, end: int) -> list:
        return [thing for thing in things if start <= thing.start < end]

    def _length(self, written: str, here: Lengths, start: int = 0, end: int = 0) -> float | None:
        """``written`` in points of TeX, or ``None``, which is noted for the pictures between ``start`` and ``end``."""
        value = read_length(self.template.spelled(written), here)
        if value is None and end and written.strip() not in ("", "!"):
            self.unread.append((start, end, written.strip()))
        return value

    def _place(self, picture: _Picture) -> Place:
        (width, height), (row, cell, cells) = picture.size, picture.row
        around = tuple(dict.fromkeys(written for start, end, written in self.unread if start <= picture.start < end))
        if picture.letters and width is not None and height is not None:
            return Place(points=(width / _BP, height / _BP), crop=picture.crop, unread=picture.unread, around=around, line=picture.line, row=row, cell=cell, cells=cells)
        shares = [None if side is None else side / picture.frame for side in (width, height)]
        if shares[0] is not None and shares[0] > 1:  # as wide as the text at most
            shares = [1.0, None if shares[1] is None else shares[1] / shares[0]]
        return Place(*shares, crop=picture.crop, unread=picture.unread, around=around, line=picture.line, row=row, cell=cell, cells=cells)

    # ---- the walk

    def _walk(self) -> None:
        text, envs = self.text, environments(self.text)
        self.tables = [env for env in envs if env.name in _TABLES]
        opened: list[tuple[int, int, Callable[[Lengths], Lengths]]] = []
        for env in envs:
            opened.append((env.start, env.body_end, self._opening(env)))
            if env.name in _TABLES and "\\includegraphics" in text[env.start : env.end]:
                opened += self._columns(env)
        for call in calls(text, _COMMAND_BOXES):
            opened.append((call.start, call.end, self._command_box(call.name, call)))
        for call in calls(text, _SCALED):
            opened.append((call.start, call.end, self._scaling(call)))
        events: list[tuple[int, int, object]] = [(start, 0, (end, enter)) for start, end, enter in opened]
        assigned = list(_set_lengths(text))
        events += [(at, 1, (at, rest)) for at, *rest in assigned]
        names, before = {at: name for at, _, name, _ in assigned}, {}
        events += [(end, -1, at) for at, end in _group_ends(text, names).items()]
        page, gap = self.lengths["textwidth"], self.lengths["columnsep"]
        events += [(at, 3, page if name == "onecolumn" else (page - gap) / 2) for at, name in commands(text, {"onecolumn", "twocolumn"})]
        events += [(call.start, 2, call) for call in calls(text, {"includegraphics": "*oom"})]
        stack: list[tuple[int, Lengths]] = [(len(text) + 1, dict(self.lengths))]
        for at, kind, what in sorted(events, key=lambda e: e[:2]):
            while stack[-1][0] <= at:
                stack.pop()
            here = stack[-1][1]
            if kind == 0:
                end, enter = what  # type: ignore[misc]
                stack.append((end, enter(dict(here))))
            elif kind == 1:
                start, rest = what  # type: ignore[misc]
                before[start] = here.get(rest[1])
                _assign(here, *rest[:2], self.template.spelled(rest[2]))
            elif kind == -1:
                here.pop(names[what], None)  # type: ignore[index]
                here |= {names[what]: before[what]} if before[what] is not None else {}  # type: ignore[index]
            elif kind == 3:
                for lengths in (here, stack[0][1]):
                    lengths |= _columns_of(what)  # type: ignore[arg-type]
            else:
                self.pictures.append(self._picture(what, here))

    def _opening(self, env: Env) -> Callable[[Lengths], Lengths]:
        def enter(here: Lengths) -> Lengths:
            if env.name in _BOX_ENVS or env.name == "adjustbox":
                found = read_arguments(self.text, env.body_start, _BOX_ENVS.get(env.name, "m"))
                if found is None:
                    return here
                if env.name == "adjustbox":
                    self._fit(found[1], env.body_end, read_options(found[0][0].text), here)  # type: ignore[union-attr]
                    return here | _UNBROKEN
                return self._boxed(env.start, found[1], env.body_end, env.end, found[0][-1].text, here, found[0][0].text if found[0][0] else "")  # type: ignore[union-attr]
            if env.name in ("wrapfigure", "wraptable") and (found := read_arguments(self.text, env.body_start, "omom")) is not None:
                width = self._length(found[0][3].text, here, env.start, env.end)  # type: ignore[union-attr]
                return here | ({"hsize": width, "linewidth": width} if width else {})
            if env.name in ("figure*", "table*"):
                page = self.lengths["textwidth"]
                return here | {"hsize": page, "linewidth": page, " frame": page}
            if env.name.rstrip("*") in ("sidewaysfigure", "sidewaystable"):  # a minipage as wide as the page is high
                return here | {"textwidth": here["textheight"]} | _columns_of(here["textheight"])
            if env.name in ("multicols", "multicols*") and (found := read_arguments(self.text, env.body_start, "m")) is not None and found[0][0].text.strip().isdecimal():  # type: ignore[union-attr]
                n = max(1, int(found[0][0].text))  # type: ignore[union-attr]
                width = (here["linewidth"] - (n - 1) * here["columnsep"]) / n
                return here | {"hsize": width, "linewidth": width, "columnwidth": width}
            if env.name.startswith("adjustwidth") and (found := read_arguments(self.text, env.body_start, "mm")) is not None:
                return here | {"linewidth": here["linewidth"] - sum(self._length(margin.text, here, env.start, env.end) or 0.0 for margin in found[0])}  # type: ignore[union-attr]
            if env.name in _LISTS or env.name in _QUOTES:
                level = int(here.get(" level", 0))
                margin = _LIST_MARGINS[min(level, 3)] * here["em"] * (1 if env.name in _LISTS else 2)
                return here | {"linewidth": here["linewidth"] - margin, " level": level + 1}
            return here

        return enter

    def _boxed(self, start: int, body_start: int, body_end: int, end: int, given: str, here: Lengths, position: str = "", *, narrow: bool = False) -> Lengths:
        width = self._length(given, here, start, end)
        align = {"t": "top", "b": "bottom", "c": "center"}.get(position.strip(), "bottom" if not self.text.startswith("\\begin{minipage", start) else "center")
        self.boxes.append(_Box(start, body_start, body_end, end, width, here[" frame"], align))
        if width is None or width <= 0:
            return here
        inside = here | {"hsize": width, "linewidth": width, " unbroken": 0.0}
        return inside if narrow else inside | {"textwidth": width, "columnwidth": width}

    def _command_box(self, name: str, call) -> Callable[[Lengths], Lengths]:
        def enter(here: Lengths) -> Lengths:
            content = call.args[-1]
            around = call.start, content.start + 1, content.end - 1, call.end
            if name == "parbox":
                return self._boxed(*around, call.args[3].text, here, call.args[0].text if call.args[0] else "c", narrow=True)
            if name == "subcaptionbox" and call.args[3] is not None:  # a \parbox, too
                return self._boxed(*around, call.args[3].text, here, narrow=True)
            self.boxes.append(_Box(*around, None, here[" frame"]))
            return here | _UNBROKEN

        return enter

    def _scaling(self, call) -> Callable[[Lengths], Lengths]:
        def enter(here: Lengths) -> Lengths:
            content = call.args[-1]
            start, end = content.start + 1, content.end - 1
            if call.name == "adjustbox":
                self._fit(start, end, read_options(call.args[0].text), here)
            elif call.name == "resizebox":
                self._fit(start, end, {"width": call.args[1].text.strip(), "height": call.args[2].text.strip()}, here)
            else:
                factor = re.fullmatch(r"\s*-?(\d*\.?\d+)\s*", self.template.spelled(call.args[0].text))  # -1: mirrored
                if factor:
                    self.scaled.append(_Scaled(start, end, lambda _: float(factor[1])))
                else:
                    self.unread.append((start, end, call.args[0].text.strip()))
            return here | _UNBROKEN

        return enter

    def _fit(self, start: int, end: int, options: Mapping[str, str], here: Lengths) -> None:
        given = {key: self._length(options.get(key, "!"), here, start, end) for key in ("width", "height", "max width", "max height")}
        times = re.fullmatch(r"(\d*\.?\d+)", options.get("scale", ""))

        def how(size: Size) -> float:
            factor = 1.0 if times is None else float(times[1])
            across, down = (limit / side if limit and side else None for limit, side in ((given["width"], size[0]), (given["height"], size[1])))
            if across or down:
                factor = across or down  # type: ignore[assignment]
            limits = [limit / side for limit, side in ((given["max width"], size[0]), (given["max height"], size[1])) if limit and side]
            return min([factor, *limits])

        self.scaled.append(_Scaled(start, end, how))

    # ---- columns

    def _columns(self, env: Env) -> Iterator[tuple[int, int, Callable[[Lengths], Lengths]]]:
        """The cells with a picture in columns that have a width."""
        found = read_arguments(self.text, env.body_start, "mom" if env.name in ("tabular*", "tabularx") else "om")
        if found is None:
            return
        spec, start = _column_widths(found[0][-1].text, self.template.types), found[1]  # type: ignore[union-attr]
        total = found[0][0].text if env.name == "tabularx" else ""  # type: ignore[union-attr]
        body = self.text[start : env.body_end]
        texts = [0.0] * len(spec)  # the letters in each column
        cells: list[tuple[int, int, int]] = []
        for column, _, a, b in _cells(body):
            if column < len(spec) and "\\multicolumn" not in body[a:b]:
                lines = (re.sub(r"\\includegraphics\*?(?:\[[^]]*\])?\{[^{}]*\}", "", body[x:y]) for x, y in _text_lines(body, a, b))
                texts[column] = max([texts[column], *map(_letters, lines)])
            if "\\includegraphics" in body[a:b]:
                cells.append((column, a, b))

        def enter(given: str | None, a: int, b: int) -> Callable[[Lengths], Lengths]:
            def inside(here: Lengths) -> Lengths:
                width = None
                if given == "X":
                    whole = self._length(total, here, a, b)
                    widths = [self._length(kind, here, a, b) if kind else 0.0 if kind is None else 0.45 * here["em"] * texts[n] for n, kind in enumerate(spec) if kind != "X"]
                    if whole:
                        width = (whole - sum(w or 0.0 for w in widths) - 2 * here["tabcolsep"] * len(spec)) / spec.count("X")
                elif given:
                    width = self._length(given, here, a, b)
                return here | ({"hsize": width, "linewidth": width, " unbroken": 0.0} if width and width > 0 else _UNBROKEN)

            return inside

        for column, a, b in cells:
            given = spec[column] if column < len(spec) else None
            first = behind_rules(body, a, b)
            if body.startswith("\\multicolumn", first) and (own := read_arguments(body, first + len("\\multicolumn"), "amm")) is not None:
                # it has the width of its own column, if any, and not that of the first one it covers (an X is as wide as the other X)
                given = next((width for width in _column_widths(own[0][1].text, self.template.types) if width != "X" or "X" in spec), None)  # type: ignore[union-attr]
            yield start + a, start + b, enter(given, start + a, start + b)

    # ---- pictures

    def _picture(self, call, here: Lengths) -> _Picture:
        options = {key: self.template.spelled(value) for key, value in read_options(",".join(x.text for x in call.args[1:3] if x)).items()}
        natural = natural_size(self.data.get(call.args[3].text.strip(), b""))
        size, crop, unread = natural, None, []
        if box := next((key for key in ("trim", "viewport") if key in options), None):
            cut = [self._length(part, here) for part in options[box].split()]
            if natural is not None and len(cut) == 4 and None not in cut:
                left, below, right, above = (part / _BP for part in cut)  # type: ignore[operator]
                if box == "viewport":
                    right, above = natural[0] - right, natural[1] - above
                shares = left / natural[0], above / natural[1], right / natural[0], below / natural[1]
                if shares[0] + shares[2] < 0.99 and shares[1] + shares[3] < 0.99 and options.get("clip", "false") != "false":
                    size = natural[0] * (1 - shares[0] - shares[2]), natural[1] * (1 - shares[1] - shares[3])
                    crop = tuple(max(0.0, share) for share in shares)  # type: ignore[assignment]
                else:  # without ``clip`` LaTeX shows all of it, over what stands around
                    unread.append(box)
            else:
                unread.append(box)
        given = {}
        for key, name in {"width": "width", "height": "height", "totalheight": "height", "max width": "max width", "max height": "max height"}.items():
            if key in options and options[key] != "!":
                value = self._length(options[key], here)
                if value is None or value <= 0:
                    unread.append(key)
                else:
                    given[name] = value
        width, height = given.get("width"), given.get("height")
        across, down = (side * _BP for side in size) if size else (None, None)
        if width is None and height is None and across is not None:
            times = re.fullmatch(r"\s*(\d*\.?\d+)\s*", options.get("scale", "1"))
            width, height = (side * float(times[1]) if times else side for side in (across, down))  # type: ignore[operator]
        elif across and down:
            if (width is not None and height is not None and options.get("keepaspectratio", "false") != "false") or (width and height and "keepaspectratio" in options):
                factor = min(width / across, height / down)
                width, height = across * factor, down * factor
            elif width is None and height is not None:
                width = height * across / down
            elif height is None and width is not None:
                height = width * down / across
        for limit, side in ((given.get("max width"), width), (given.get("max height"), height)):
            if limit and side and side > limit:
                width, height = (None if s is None else s * limit / side for s in (width, height))
        letters = any(re.search(r"\d\s*(?:em|ex)\b|\\(?:baselineskip|ht)", options.get(key, "")) for key in ("width", "height", "totalheight"))
        room = float("inf") if here.get(" unbroken") else here["linewidth"]
        return _Picture(call.start, call.end, (width, height), here[" frame"], crop, letters, tuple(unread), room)

    # ---- what stands side by side

    def _extent(self, start: int, end: int) -> Size:
        """The natural size of what stands between ``start`` and ``end``, as far as its pictures and letters tell."""
        text, em = self.text, self.lengths["em"]
        table = next((env for env in environments(text[start:end], _TABLES)), None)
        if table is not None:
            found = read_arguments(text, start + table.body_start, "mom" if table.name in ("tabular*", "tabularx") else "om")
            first = found[1] if found else start + table.body_start
            given = [self._length(width, self.lengths) if width else None for width in _column_widths(found[0][-1].text, self.template.types)] if found else []  # type: ignore[union-attr]
            gap, heights = 2 * self.lengths["tabcolsep"], []  # type: ignore[var-annotated]
            cells: list[tuple[int, int, float]] = []
            for column, span, a, b in _cells(text[first : start + table.body_end]):
                width, height = self._extent(first + a, first + b) if text[first + a : first + b].strip() else (0.0, 0.0)  # of several lines, too
                cells.append((span, column, ((given[column] if span == 1 and column < len(given) else None) or width) + gap))
                heights = [*heights[:-1], max(heights[-1], height)] if column else [*heights, height]
            widths = [0.0] * max(column + span for span, column, _ in cells)
            for span, column, width in sorted(cells):  # each column as wide as its widest cell; what is set over several makes the last one wider
                widths[column + span - 1] += max(0.0, width - sum(widths[column : column + span]))
            return sum(widths), sum(heights)
        sizes = [self._line(a, b) for a, b in _text_lines(text, start, end)] or [(0.0, 0.0)]
        return max(size[0] for size in sizes) or em, sum(size[1] for size in sizes) or em

    def _line(self, start: int, end: int) -> Size:
        boxes = [box for box in self._within(self.boxes, start, end) if box.width]
        outer = [box for box in boxes if not any(o is not box and o.start <= box.start and box.end <= o.end for o in boxes)]
        free = [p for p in self._within(self.pictures, start, end) if not any(box.start <= p.start < box.end for box in outer)]
        words = self.text[start:end]
        for thing in sorted([*outer, *free], key=lambda x: -x.start):
            words = words[: thing.start - start] + words[thing.end - start :]
        width = sum(box.width or 0.0 for box in outer) + sum(p.size[0] or 0.0 for p in free) + 0.45 * self.lengths["em"] * _letters(words)
        heights = [p.size[1] or 0.0 for p in self._within(self.pictures, start, end)]
        return width, max(heights, default=1.2 * self.lengths["em"])

    def _rows(self) -> None:
        """Which boxes stand in one line, in a float and in what lies between two of them: a title does not need a float."""
        count, end, parts = 0, 0, []
        for env in environments(self.text, FLOATS):
            if env.start >= end:
                parts += [(end, env.start), (env.body_start, env.body_end)]
                end = env.end
        for start, stop in [*parts, (end, len(self.text))]:
            if not self._within(self.boxes, start, stop) or not self._within(self.pictures, start, stop):
                continue
            for row in self._rows_of(start, stop, None):
                count += 1
                cells = tuple(self._cell(thing) for thing in row)
                for n, thing in enumerate(row):
                    for picture in self._within(self.pictures, thing.start, thing.end):
                        picture.row = count, n, cells

    def _cell(self, thing: _Box | _Picture) -> Cell:
        width = thing.width if isinstance(thing, _Box) else thing.size[0]
        picture = isinstance(thing, _Picture) or bool(self._within(self.pictures, thing.start, thing.end))
        inside = any(env.start < thing.start < env.end for env in self.tables)
        return Cell(min(1.0, (width or 0.0) / thing.frame), picture, thing.align if isinstance(thing, _Box) else "bottom", inside)

    def _rows_of(self, start: int, end: int, width: float | None) -> list[list[_Box | _Picture]]:
        """The boxes and bare pictures between ``start`` and ``end``, line by line. A line of one box that holds several is theirs."""
        boxes = [box for box in self._within(self.boxes, start, end) if box.body_end <= end]
        outer = [box for box in boxes if not any(o is not box and o.start <= box.start and box.end <= o.end for o in boxes)]
        outer = [box for box in outer if self._within(self.pictures, box.start, box.end) or _INVISIBLE.sub("", self.text[box.body_start : box.body_end])]
        free = [p for p in self._within(self.pictures, start, end) if not any(box.start <= p.start < box.end for box in outer)]
        things: list[_Box | _Picture] = sorted([*outer, *free], key=lambda thing: thing.start)
        rows: list[list[_Box | _Picture]] = []
        filled: float | None = None
        last = start
        for thing in things:
            wide = (thing.width if isinstance(thing, _Box) else thing.size[0]) or 0.0
            filled = self._goes_on(filled, self.text[last : thing.start], wide, width or thing.frame)
            if filled is None:
                rows.append([])
                filled = wide
            rows[-1].append(thing)
            last = thing.end
        out = []
        for row in rows:
            inner = self._rows_of(row[0].body_start, row[0].body_end, row[0].width) if len(row) == 1 and isinstance(row[0], _Box) else []
            if any(len(line) > 1 for line in inner) and any(isinstance(thing, _Box) for line in inner for thing in line):
                out += inner
            elif any(isinstance(thing, _Box) for thing in row):
                out.append(row)
                for box in row:  # with a title of its own it is a figure of its own, unless it is a part of this one
                    if isinstance(box, _Box) and self._titled(box) and not self.text.startswith("\\begin{sub", box.start):
                        out += [line for line in self._rows_of(box.body_start, box.body_end, box.width) if len(line) > 1]
        return out

    def _goes_on(self, filled: float | None, between: str, wide: float, room: float) -> float | None:
        """How far a line is filled with one more box behind ``between``; ``None``: that stands in the next one."""
        if filled is None or _BREAK.search(between):
            return None
        em, breaks = self.lengths["em"], None
        for found in _GAP.finditer(between):
            name, length = "thinspace" if found["thin"] else found["name"], found["space"] or found["skip"]
            filled += (self._length(re.split(r"plus|minus", length)[0], self.lengths) or 0.0) if length else em * (_BLANK if found["blank"] else _GAPS.get(name, 0.0))
            if breaks is None and name not in ("enspace", "thinspace"):  # the first one that is no kern tells
                breaks = found["blank"] != "~" and not found["fixed"]
        return None if breaks and filled + wide > room + 0.02 * em else filled + wide

    def _lines(self) -> None:
        """Which pictures without a box of their own stand in one line."""
        count, filled, last = 0, None, None
        for picture in self.pictures:
            between = self.text[last.end : picture.start] if last else ""
            alone = last is None or self._around(last) is not self._around(picture) or "&" in between or _INVISIBLE.sub("", _GAP.sub("", between))
            filled, wide = None if alone else filled, picture.size[0] or 0.0
            filled = self._goes_on(filled, between, wide, picture.room)
            if filled is None:
                filled = wide
            else:
                count += not last.line  # type: ignore[union-attr]
                picture.line = last.line = last.line or count  # type: ignore[union-attr]
            last = picture

    def _around(self, picture: _Picture) -> _Box | None:
        return max((box for box in self.boxes if box.body_start <= picture.start < box.body_end), key=lambda box: box.start, default=None)

    def _titled(self, box: _Box) -> bool:
        inner = self._within(self.boxes, box.body_start, box.body_end)
        titles = (found.start() for found in re.finditer(r"\\caption(?:of)?(?![A-Za-z])", self.text[box.body_start : box.body_end]))
        return any(not any(b.start <= box.body_start + at < b.end for b in inner) for at in titles)


def _cells(body: str) -> Iterator[tuple[int, int, int, int]]:
    """``(column, number of columns, start, end)`` of the cells of a table."""
    column = start = 0
    for stop, after, mark in [*separators(body), (len(body), len(body), "")]:
        found = re.match(r"\\multicolumn\s*\{\s*(\d+)\s*\}", body[behind_rules(body, start, stop) : stop])
        span = min(200, max(1, int(found[1]))) if found else 1
        yield column, span, start, stop
        column = column + span if mark == "&" else 0
        start = after


def _column_widths(spec: str, types: Types) -> list[str | None]:
    """For each column its width as it is written, ``X``, or ``None``. ``types``: those of the template; the paper's own are written out already."""
    out: list[str | None] = []
    i, expansions = 0, 0

    def take(opener: str = "{") -> str:
        nonlocal i
        group = read_group(spec, skip_space(spec, i), opener)
        i = i if group is None else group[1]
        return "" if group is None else group[0]

    while i < len(spec) and expansions < 200:
        ch = spec[i]
        i += 1
        if ch in types and len(spec) < 20_000:
            count, meant = types[ch]
            for n in range(1, count + 1):
                meant = meant.replace(f"#{n}", take())
            spec, i, expansions = meant + spec[i:], 0, expansions + 1
        elif ch in "pmb":
            out.append(take() or None)
        elif ch in "wW":
            take()
            out.append(take() or None)
        elif ch in "><@!":
            take()
        elif ch == "*":
            count, repeated = take(), take()
            if count.strip().isdecimal() and len(spec) < 20_000:
                spec, i, expansions = repeated * min(100, int(count)) + spec[i:], 0, expansions + 1
        elif ch == "X":
            out.append("X")
        elif ch.isalpha():
            take("[")
            while spec[i : i + 1] == "{":
                take()
            out.append(None)
    return out


def picture_places(text: str, main: str, data: Mapping[str, bytes], files: Iterable[str] = ()) -> dict[int, Place]:
    r"""For each ``\includegraphics`` of ``text``, by its offset, how LaTeX prints it. ``main``: the main file of the
    template, which sets the page; ``data``: the pictures by their path; ``files``: the other files of the template, which may name lengths and columns, too."""
    template = _Template.of(main, files)
    return _Reader(text, data, template, _page(template)).run()


# ---- the rules of tables


def _outer_tables(text: str) -> list[Env]:
    envs, math = environments(text, _TABLES), math_mask(text)
    return [e for n, e in enumerate(envs) if not math[e.start] and not any(o.end >= e.end for o in envs[:n])]


def _table_rows(body: str) -> list[tuple[int, int]]:
    """Where each row starts and ends, without those pandoc makes no row of: an empty one, and a title."""
    rows, start = [], 0
    for stop, after, mark in [*separators(body), (len(body), len(body), "\\\\")]:
        if mark == "&":
            continue
        first = min(behind_rules(body, start, stop), stop)
        if body[first:stop].strip() and "\\caption" not in body[first:stop]:
            rows.append((first, stop))
        start = after
    return rows


def note_partial_rules(source: Source) -> None:
    r"""``\cmidrule`` and ``\cline`` go with the rewriting of the tables: a private character in ``[..]`` before the columns keeps them."""
    text, edits = source.text, []
    for env in _outer_tables(text):
        sized = env.name in ("tabular*", "tabularx")
        found = read_arguments(text, env.body_start, "mom" if sized else "om")
        if found is None:
            continue
        body, rules = text[found[1] : env.body_end], []
        rows, above = _table_rows(body), 0
        for a, b, _ in sorted((part for part in longtable_parts(body) if part[2] != "dropped"), key=lambda part: part[2] == "last"):  # as Word shows them
            for call in calls(body, {"cmidrule": "opm", "cline": "m", "Xcline": "mm"}, a, b):
                span = re.fullmatch(r"\s*(\d+)\s*-\s*(\d+)\s*", call.args[2 if call.name == "cmidrule" else 0].text)
                if span is not None:
                    rules.append(f"{above + sum(a <= first and stop < call.start for first, stop in rows)}.{int(span[1])}.{int(span[2])}")
            above += sum(a <= first < b for first, _ in rows)
        if rules:
            position = found[0][1 if sized else 0]
            at = (position.start, position.end) if position else (found[0][-1].start,) * 2  # type: ignore[union-attr]
            columns = len(_column_widths(found[0][-1].text, {}))  # type: ignore[union-attr]
            edits.append((*at, "[" + source.store.mark("rules", " ".join([str(columns), *rules])) + "]"))
    source.edit(edits)


def table_rules(source: Source) -> Iterator[tuple[int, TableRules | None, list[Edit]]]:
    """For each table with more rules than one below its first row, and each of pictures with any: where a mark can stand (behind the text of a cell), the rules,
    and the edits that take the note away."""
    text = source.text
    for env in _outer_tables(text):
        found = read_arguments(text, env.body_start, "mom" if env.name in ("tabular*", "tabularx") else "om")
        if found is None:
            continue
        noted, edits, columns = found[0][-2], [], 0
        partial: tuple[tuple[int, int, int], ...] = ()
        if noted is not None and PRIVATE.fullmatch(noted.text):
            edits.append((noted.start, noted.end, ""))
            first, *rules = source.store.item(noted.text).words.split()
            columns, partial = int(first), tuple(tuple(map(int, rule.split("."))) for rule in rules)  # type: ignore[assignment]
        body = text[found[1] : env.body_end]
        rows = _table_rows(body)
        lines = list(calls(body, dict.fromkeys(("hline", "midrule", "toprule", "bottomrule"), "")))
        full = {sum(stop < line.start for _, stop in rows) for line in lines} - {0, len(rows)}
        head = min(full, default=0)
        above = "".join(body[a:b] for a, b in rows[:head])
        if head > 1 and not (head <= 4 and (re.search(r"\\multi(?:column|row)", above) or any(row < head for row, _, _ in partial))):
            head = 0  # the first of several groups of rows
        cells = (a + len(cell.rstrip()) for a, cell in _cell_texts(body, rows) if cell.strip() and not re.match(r"\s*\{?\s*\\multi", cell))
        place = next(cells, None)
        if place is None or not (partial or full - {1} or (lines and "\\includegraphics" in body)):
            yield 0, None, edits
            continue
        yield found[1] + place, TableRules(len(rows), head, frozenset(full), partial, columns), edits


def _cell_texts(body: str, rows: Iterable[tuple[int, int]]) -> Iterator[tuple[int, str]]:
    for start, stop in rows:
        at = start
        for end, after, _ in [*separators(body[start:stop]), (stop - start, stop - start, "")]:
            yield at, body[at : start + end]
            at = start + after
