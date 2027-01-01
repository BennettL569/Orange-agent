r"""The tables of a paper in the one form pandoc reads whole.

pandoc drops a table, or cells of it, without a word when a cell holds a ``\makecell`` or another table,
when a ``\multirow`` is too long, or when it does not know a rule. Each outermost table is taken out of the
text, worked on alone and put back (:func:`tables`): first what stands inside the cells, then rules and row
ends, then the cells themselves (merged cells, and the text of the column specification, which pandoc
ignores), last the parts of a ``longtable``. Which ``\\`` ends a row and which a line of its cell is settled
before all of that and before anything is counted (:func:`line_ends`): from there on every ``\\`` of a cell ends its row.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import TYPE_CHECKING

from orange_core.papers.texscan import read_group, skip_space
from orange_core.papers.wordscan import (
    DIMEN,
    GLUE,
    PRIVATE,
    Argument,
    Edit,
    Env,
    Source,
    Store,
    between,
    calls,
    commands,
    environments,
    group_end,
    in_formula,
    math_mask,
    read_arguments,
    row_end,
    separators,
)  # fmt: skip

if TYPE_CHECKING:
    from orange_core.papers.wordtex import Paper

__all__ = ["ALIGNED", "CELL_BOXES", "LONGTABLES", "STACKED", "TABLES", "TABLE_COMMANDS", "behind_rules", "column_argument", "column_count", "counting_columns", "formula_cells", "line_ends", "longtable_parts", "tables"]

LONGTABLES = frozenset({"longtable", "longtable*"})
TABLES = frozenset({"tabular", "tabular*", "tabularx", "array"}) | LONGTABLES
_SIZED = frozenset({"tabular*", "tabularx"})
_NESTED = frozenset({"tabular", "tabular*", "tabularx"})
CELL_BOXES = {"minipage": "ooom", "varwidth": "om", "center": "", "flushleft": "", "flushright": ""}
_LISTS = frozenset({"itemize", "enumerate", "description"})
# cell commands and the shapes of their arguments (the content is the last one)
STACKED = {"makecell": "*om", "thead": "*om", "rothead": "*om", "shortstack": "om", "pbox": "omm", "multirowcell": "moom", "multirowthead": "moom"}
_SPLIT_HEADS = {"diagbox": "omm", "backslashbox": "oomm", "slashbox": "oomm"}
_LAYOUT = {
    "addlinespace": "o", "specialrule": "mmm", "noalign": "m", "cdashline": "mo", "hdashline": "o", "morecmidrules": "", "cmidrule": "opm",
    "cline": "m", "Xcline": "mm", "arrayrulecolor": "om", "doublerulesepcolor": "om", "pagebreak": "o", "nopagebreak": "o",
}  # fmt: skip
_RULES = {"hline": "", "toprule": "o", "midrule": "o", "bottomrule": "o", "Xhline": "m", "hhline": "m"}
_COLOURS = {"rowcolor": "omoo", "columncolor": "omoo", "cellcolor": "om", "rowcolors": "*ommm"}
_PARTS = {"endfirsthead": "", "endhead": "", "endfoot": "", "endlastfoot": ""}
_SPANS = {"multicolumn": "amm", "multirow": "oaoaom"}
#: what this module looks at
TABLE_COMMANDS = frozenset().union(STACKED, _SPLIT_HEADS, _LAYOUT, _RULES, _COLOURS, _PARTS, _SPANS, {"tabularnewline"})

_FORMULA_TEXTS = ("text", "textrm", "textbf", "textit", "textsf", "texttt", "textnormal", "mbox")  # what is in them is no formula
# after these ``\\`` ends a line of the cell, and after ``\arraybackslash`` the row again; \RaggedRight and its kin leave it as it is in a table
ALIGNED = ("centering", "raggedright", "raggedleft", "justifying", "center", "flushleft", "flushright")
_ALIGNED = "|".join(ALIGNED)
_ROW_END_MEANS = re.compile(rf"\\(?:({_ALIGNED})|arraybackslash)(?![A-Za-z])")
_CELL_TOKEN = re.compile(
    rf"\\(?:(?P<env>begin|end)|(?P<aligned>{_ALIGNED})|(?P<other>arraybackslash|multicolumn|caption)|tabularnewline)(?![A-Za-z])|\\.|[{{}}&]", re.S
)
# environments that are no more than a group
_GROUP_ENV = re.compile(r"\s*\{(?:tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|huge|Huge|sloppypar|samepage)\}")
# what only follows the end of a row
_NEW_ROW = re.compile(
    rf"\s*(?:\Z|\\(?:{'|'.join([*(_LAYOUT.keys() - {'pagebreak', 'nopagebreak'}), *_RULES, *_PARTS, 'rowcolor', 'multicolumn'])})(?![A-Za-z]))"
)
# what may follow the last line of a cell
_LAST_LINE = re.compile(r"(?:[\s}]|\\end\s*\{[^{}]*\})*(?:\Z|&|\\\\|\\tabularnewline(?![A-Za-z]))")
_NOALIGN = re.compile(
    r"(?:\s|\\(?:(?:small|med|big)(?:skip|break)(?![A-Za-z])|(?:nobreak|allowbreak|break|relax)(?![A-Za-z])|"
    r"penalty\s*-?\d+|vspace\*?\s*\{[^{}]*\}|"
    rf"(?:vskip|kern)\s*{GLUE}|hrule(?![A-Za-z])(?:\s*(?:height|depth|width)\s*{DIMEN})*))*"
)
_COLUMN_LAYOUT = re.compile(
    r"\\(?:extracolsep|fontsize\s*\{[^{}]*\}|(?:row|column|cell)?color(?:\s*\[[^]]*\])?)\s*\{[^{}]*\}(?:\s*\[[^]]*\]){0,2}|"
    rf"\\(?:kern|hsize\s*=?|advance\s*\\[A-Za-z]+\s*(?:by)?)\s*{DIMEN}|"
    rf"\\(?:vrule|hrule)(?![A-Za-z])(?:\s*(?:height|depth|width)\s*{DIMEN})*|"
    r"\\(?:centering|raggedright|raggedleft|arraybackslash|noindent|strut|hfill?|relax|ignorespaces|unskip|selectfont|"
    r"bfseries|mdseries|itshape|slshape|scshape|upshape|rmfamily|sffamily|ttfamily|normalfont|bf|it|sl|sc|rm|sf|tt|em|"
    r"tiny|scriptsize|footnotesize|small|normalsize|large|Large|LARGE|huge|Huge|displaystyle|textstyle|scriptstyle|boldmath)(?![A-Za-z])\s*"
)
_COLUMN_SPACE = re.compile(
    rf"\\hspace\*?\s*\{{[^{{}}]*\}}|\\hskip\s*{GLUE}|\\[,;:! /]|\\(?:q?quad|enspace|thinspace)(?![A-Za-z])|[~{{}}\s]"
)
_COLUMN_WORDS = frozenset(
    "text textrm textbf textit textsf texttt textnormal mbox emph underline textsuperscript textsubscript textsc textpm textdegree textbar "
    "textendash textemdash ldots dots slash quad qquad enspace thinspace hspace hskip space pm ensuremath".split()
)
_FONT_SWITCH = re.compile(r"\\(?:bf|bfseries|it|itshape|em|small|footnotesize|scriptsize|tiny|large|Large|LARGE|color)(?![A-Za-z])")
_RULE = re.compile(r"\\(?:hline(?![A-Za-z])|(?:top|mid|bottom)rule(?![A-Za-z])(?:\s*\[[^\[\]]*\])?)")  # with its thickness
_CONTINUED = re.compile(
    r"(?i)continue[ds]?|continuation|continuing|contd?|carried|next|previous|preceding|"
    r"[续接转承见未完待继上下前一页表格附0-9]*[续接转继页][续接转承见未完待继上下前一页表格附0-9]*"
)
_CONTINUED_FILL = re.compile(
    r"(?i)table|tab|from|on|onto|to|over|forward|the|of|page|and|see|is|be|following|d|s|\d+|[续接转承见未完待继上下前一页表格附0-9]+"
)


def tables(paper: Paper) -> None:
    while stacks := _stacks(paper.text):
        paper.edit(stacks)
    envs = environments(paper.text, TABLES)
    outer = [e for n, e in enumerate(envs) if not any(o.end >= e.end for o in envs[:n])]
    parts: list[Edit] = []
    for env in outer:
        part = paper.source.part(env.start, env.end)
        paper.counts["layout_ignored"] += _Table(part, paper.report).run()
        parts.append((env.start, env.end, part))
    paper.edit(parts)


# ---- the column specification


@dataclass
class _Column:
    kind: str
    written: str  # with its arguments: ``X``, ``m{3cm}``
    before: str = ""
    after: str = ""
    gap: str = ""
    tight: bool = False  # nothing keeps it apart from the next column
    space_after: bool = False
    lines: bool = False  # ``\\`` ends a line of its cells, not the row

    @property
    def texts(self) -> str:
        """The column with its texts, as it is written."""
        between = ("!", self.gap[1:]) if self.space_after else ("@", self.gap)
        before, after, gap = (f"{mark}{{{text}}}" if text else "" for mark, text in ((">", self.before), ("<", self.after), between))
        return before + self.written + after + gap


def _printed(part: str) -> str:
    """The text of ``>{..}`` or ``@{..}`` when it prints more than space."""
    text = _COLUMN_LAYOUT.sub("", part)
    return text if _COLUMN_SPACE.sub("", text) else ""


def _columns(spec: str) -> list[_Column]:
    out: list[_Column] = []
    pending = lead = opened = ""
    i, begins, expansions = 0, 0, 0

    def take(opener: str = "{") -> str | None:
        nonlocal i
        group = read_group(spec, skip_space(spec, i), opener)
        i = i if group is None else group[1]
        return None if group is None else group[0]

    def column(kind: str) -> None:
        nonlocal pending, lead, opened
        meant = [found[1] for found in _ROW_END_MEANS.finditer(opened) if group_end(opened, found.end(), len(opened)) == len(opened)]
        out.append(_Column(kind, spec[begins:i], lead + pending, lines=bool(meant and meant[-1])))
        pending = lead = opened = ""

    while i < len(spec) and expansions < 200:
        ch, begins = spec[i], i
        i += 1
        if ch in "lcr":
            column(ch)
        elif ch in "pmb":
            width = take()
            column("l" if width is None else "p{" + width + "}")
        elif ch in "Ss":
            take("[")
            column("r")
        elif ch == "D":
            take(), take(), take()
            column("r")
        elif ch in "wW":
            align = (take() or "").strip()
            take()
            column(align if align in ("l", "c", "r") else "l")
        elif ch == ">":
            text = take() or ""
            pending, opened = _printed(text) + pending, text + opened
        elif ch == "<":
            text = _printed(take() or "")
            if out:
                out[-1].after = text + out[-1].after
        elif ch in "@!":
            text = _printed(take() or "")
            if not out:
                lead += text
            elif text:
                out[-1].gap += text if ch == "@" else " " + text
                out[-1].space_after = ch == "!"
                if ch == "@":
                    out[-1].tight = re.search(r"\\q?quad\s*$", text) is None
        elif ch == "*":
            count, repeated = take(), take()
            if count is not None and repeated is not None and count.strip().isdecimal() and len(spec) < 20_000:
                spec, i, expansions = repeated * min(100, int(count)) + spec[i:], 0, expansions + 1
        elif ch.isalpha():  # X, or a type nobody defined
            while take("[") is not None or take() is not None:
                pass
            column("l")
    return out


def column_argument(text: str, name: str, body_start: int) -> Argument | None:
    """The columns of the table ``name`` whose body starts there."""
    found = read_arguments(text, body_start, "mom" if name in _SIZED else "om")
    return None if found is None else found[0][-1]


def counting_columns(paper: Paper) -> None:
    r"""``>{\stepcounter{row}\therow}l`` numbers the rows of a table: LaTeX carries it out in each cell of the column, so there it goes."""
    text, edits = paper.text, []
    for env in environments(text, TABLES):
        spec = column_argument(text, env.name, env.body_start)
        if spec is None or not _counts(spec.text):
            continue
        columns = _columns(spec.text)
        counting = [_counts(c.texts) for c in columns]
        for c in itertools.compress(columns, counting):
            c.after, c.gap = (c.after + c.gap, "") if _counts(c.gap) else (c.after, c.gap)
        kept = (_Column(c.kind, c.written, gap=c.gap, space_after=c.space_after) if counts else c for c, counts in zip(columns, counting, strict=True))
        edits.append((spec.start, spec.end, "{" + "".join(c.texts for c in kept) + "}"))
        # the marks of a condition are no part of a cell
        body = PRIVATE.sub(lambda mark: " " if paper.source.store.item(mark[0]).kind == "condition" else mark[0], text[spec.end : env.body_end])
        for row in _rows(body):
            column = 0
            for a, end, _ in row:
                start = min(behind_rules(body, a, end), end)
                if (len(row) == 1 and start == end) or body.startswith("\\caption", start):  # behind the last row, or a title, which is no cell
                    break
                span = read_arguments(body, start + len("\\multicolumn"), "amm") if body.startswith("\\multicolumn", start) else None
                if span is None and column < len(columns) and counting[column]:
                    c = columns[column]
                    edits += [(spec.end + start, spec.end + start, c.before), (spec.end + end, spec.end + end, c.after)]
                count = span[0][0].text.strip() if span else "1"  # type: ignore[union-attr]
                column += int(count) if count.isdecimal() else 1
    paper.edit(edits)


def behind_rules(body: str, start: int, end: int) -> int:
    """Where the text of a cell at ``start`` begins: behind the rules, the colour of the row and the marks of a ``longtable`` before it."""
    for call in calls(body, _LAYOUT | _RULES | _PARTS | {"rowcolor": _COLOURS["rowcolor"]}, start, end):
        if body[start : call.start].strip():
            break
        start = call.end
    return skip_space(body, start)


def _counts(text: str) -> bool:
    return next(commands(text, {"stepcounter", "refstepcounter"}), None) is not None


def column_count(spec: str) -> int:
    return max(1, len(_columns(spec)))


def formula_cells(text: str) -> list[tuple[int, int]]:
    """The cells of columns such as ``>{$}l<{$}`` that bring no dollars of their own."""
    out: list[tuple[int, int]] = []
    for env in environments(text, TABLES - {"array"}):
        spec = column_argument(text, env.name, env.body_start)
        if spec is None:
            continue
        columns, body = _columns(spec.text), text[spec.end : env.body_end]
        opened = [_opens_math(c.before) for c in columns]
        for row in _rows(body):
            column = 0
            for start, end, _ in row:
                span = read_arguments(body, start + len("\\multicolumn"), "amm") if body.startswith("\\multicolumn", start) else None
                if span is not None:
                    count = span[0][0].text.strip()  # type: ignore[union-attr]
                    formula = any(_opens_math(c.before) for c in _columns(span[0][1].text)[:1])  # type: ignore[union-attr]
                    start, end = span[0][2].start, span[0][2].end  # type: ignore[union-attr]
                else:
                    count, formula = "1", column < len(opened) and opened[column]
                column += int(count) if count.isdecimal() else 1
                if formula and not _own_dollars(body[start:end]) and "\\caption" not in body[start:end]:
                    out.append((spec.end + start, spec.end + end))
    return out


def line_ends(paper: Paper) -> None:
    r"""The ``\\`` that end a line of their cell and not the row, as ``\newline``: those in a group, and those after
    ``\centering`` and its kin, in the cell or in the ``>{..}`` of its column, until the cell or the group ends. What LaTeX
    refuses is read as it was meant: before a rule the row ends, and when a row has too many cells, it ended at the last ``\\``."""
    text, edits = paper.text, []
    for env in environments(text, TABLES - {"array"}):
        spec = column_argument(text, env.name, env.body_start)
        if spec is not None and (columns := _columns(spec.text)):
            edits += [(start + spec.end, end + spec.end, new) for start, end, new in _line_ends(text[spec.end : env.body_end], columns)]
    paper.edit(edits)


def _line_ends(body: str, columns: list[_Column]) -> Iterator[Edit]:
    math = math_mask(body)
    column = inside = past = 0  # ``inside``: of so many environments
    lines, groups = columns[0].lines, []  # whether ``\\`` ends a line here, and in the groups around
    open_: list[tuple[int, int, int]] = []  # the line ends of this row outside of groups: start, end, column

    def line(start: int, end: int) -> Edit:
        return start, end, " " if _LAST_LINE.match(body, end) else "\\newline "

    for found in _CELL_TOKEN.finditer(body):
        start, end = found.span()
        if math[start] or start < past:
            continue
        opens = found[0] == "{" or found["env"] == "begin"
        if found["env"] and not (inside == 0 and _GROUP_ENV.match(body, end)):
            inside = max(0, inside + (1 if found["env"] == "begin" else -1))
        elif inside:
            continue
        elif found[0] == "{" and body[max(0, start - 20) : start].rstrip().endswith("\\substack"):  # a formula, in a column of them
            past = (read_group(body, start) or ("", start))[1]
        elif opens:
            groups.append(lines)
        elif found[0] == "}" or found["env"]:
            lines = groups.pop() if groups else lines
        elif found["aligned"] or found[0] == "\\arraybackslash":
            lines = found["aligned"] is not None
        elif found["other"] and not groups:  # both leave out what the column brings
            lines = False
            span = read_arguments(body, end, "a") if found["other"] == "multicolumn" else None
            count = span[0][0].text.strip() if span else ""  # type: ignore[union-attr]
            column += max(1, int(count)) - 1 if count.isdecimal() else 0
        elif found[0] in ("\\\\", "\\tabularnewline") and groups:
            yield line(start, row_end(body, end))
        elif found[0] == "\\\\" and lines and not _NEW_ROW.match(body, row_end(body, end)):
            open_.append((start, row_end(body, end), column))
        elif found[0] in ("\\\\", "\\tabularnewline"):
            yield from (line(a, b) for a, b, _ in open_)
            open_, column, lines = [], 0, columns[0].lines
        elif found[0] == "&" and not groups:
            column += 1
            while open_ and column >= len(columns):
                last = open_[-1][2]
                open_ = [mark for mark in open_ if mark[2] != last]
                column -= last
            lines = column < len(columns) and columns[column].lines
    yield from (line(a, b) for a, b, _ in open_)


# ---- the text of a cell


def _joined(*pieces: str) -> str:
    out = ""
    for piece in pieces:
        out += between(out, piece) + piece
    return out


def _edited(text: str, start: int, end: int, edits: list[Edit]) -> str:
    source = Source.of(text[start:end], None, Store())
    source.edit((a - start, b - start, new) for a, b, new in edits)
    return source.text


def _stacked(text: str, *, groups: bool = False) -> str:
    source = Source.of(text, None, Store())
    source.edit((start, end, "\\newline ") for start, end, mark in separators(text, groups=groups) if mark != "&")
    return source.text


def _stacks(text: str) -> list[Edit]:
    r"""``\makecell``, ``\shortstack`` and the like, in a table or outside: their lines, one below the other."""
    edits: list[Edit] = []
    math = math_mask(text)
    for call in calls(text, STACKED | _SPLIT_HEADS):
        if math[call.start]:
            continue
        content, end = call.args[-1].text, call.end
        if call.name in _SPLIT_HEADS:
            heads = [call.args[-2].text, content]
            if call.name == "diagbox" and (third := read_arguments(text, end, "m")) is not None:
                heads, end = [*heads, third[0][0].text], third[1]  # type: ignore[union-attr]
            shown = "{" + (" / " if call.name == "slashbox" else " \\textbackslash{} ").join(heads) + "}"
        else:
            shown = "{" + _stacked(_unspanned(content)) + "}"
            if call.name.startswith("multirow"):
                shown = "\\multirow{" + call.args[0].text + "}{*}" + shown
        edits.append((call.start, end, shown))
    return edits


def _unspanned(text: str) -> str:
    source = Source.of(text, None, Store())
    source.edit((call.start, call.args[-1].start, "") for call in calls(text, _SPANS))
    return source.text


def _box_text(text: str) -> str:
    """The text of a box in a cell: its lists become lines, for pandoc drops them there."""
    source = Source.of(text, None, Store())
    edits: list[Edit] = []
    lists = environments(text, _LISTS)
    for env in lists:
        optional = read_arguments(text, env.body_start, "o")
        after = text[env.end :].lstrip()
        goes_on = after and not after.startswith(("\\end", "\\item", "\\\\", "}"))
        edits += [(env.start, optional[1] if optional else env.body_start, ""), (env.body_end, env.end, "\\newline " if goes_on else "")]
    for n, call in enumerate(calls(text, {"item": "o"})):
        env = max((e for e in lists if e.holds(call.start)), key=lambda e: e.start, default=None)
        if env is None:
            continue
        mark = "{" + call.args[0].text + "} " if call.args[0] else "• "
        first = n == 0 and not re.sub(r"\\[A-Za-z]+|[{}\s]", "", text[: env.start])
        edits.append((call.start, skip_space(text, call.end), ("" if first else "\\newline ") + mark))
    source.edit(edits)
    return _stacked(source.text, groups=True)


@dataclass
class _Cell:
    start: int
    end: int
    stop: int  # where the ``&`` or the row end stands
    column: int = 0
    span: int = 1
    command: str = ""  # multicolumn or multirow
    args: list[Argument] | None = None
    rows: Argument | None = None  # the number of the ``\\multirow`` that is the whole cell, or all of its ``\\multicolumn``

    @property
    def empty(self) -> bool:
        return self.start == self.end or (self.args is not None and not self.args[-1].text.strip())


class _Table:
    def __init__(self, source: Source, report: Callable[..., None]) -> None:
        self.source, self.report = source, report
        self.ignored = 0
        self.lost_columns: set[str] = set()

    @property
    def text(self) -> str:
        return self.source.text

    def issue(self, offset: int, code: str, **about: str) -> None:
        self.report(self.source.place(offset), code, **about)

    @property
    def env(self) -> Env:
        return environments(self.text, TABLES)[0]

    def run(self) -> int:
        """Rewrite the table; the result is how much of its layout was left out."""
        for step in (self.nested, self.boxes):
            while edits := step():
                self.source.edit(edits)
        self.grid()
        return self.ignored

    def grid(self) -> None:
        self.source.edit(self.layout())
        self.source.edit(self.longtable())
        self.cells()

    # ---- inside the cells

    def nested(self) -> list[Edit]:
        """The innermost tables inside the cells as lines of text."""
        envs = [e for e in environments(self.text, _NESTED) if e.start]
        edits: list[Edit] = []
        for n, env in enumerate(envs):
            if n + 1 < len(envs) and envs[n + 1].start < env.end:
                continue
            inner = _Table(self.source.part(env.start, env.end), self.report)
            if inner.spec() is None:
                continue
            inner.grid()
            self.ignored += inner.ignored
            edits.append((env.start, env.end, inner.as_lines()))
        return edits

    def as_lines(self) -> Source:
        text, env, spec = self.text, self.env, self.spec()
        assert spec is not None
        if column_count(spec.text) != 1:
            self.issue(0, "nested_table_as_text", token=env.name)
        body = text[spec.end : env.body_end]
        rows = [[(a + spec.end, b + spec.end, stop + spec.end) for a, b, stop in row] for row in _rows(body)]
        full = [cell for row in rows for cell in row if cell[0] < cell[1]]
        edits: list[Edit] = [(0, env.end, "{}")]
        if full:
            edits = [(0, full[0][0], "{"), (full[-1][1], env.end, "}")]
            for start, end, mark in separators(body):
                new = " " if mark == "&" else "\\newline" if body.startswith("\n", end) else "\\newline "
                edits.append((start + spec.end, end + spec.end, new))
            edits += [(found.start(), found.end(), "") for found in _RULE.finditer(text, spec.end)]
            edits += [(call.start, call.args[-1].start, "") for call in calls(text, _SPANS)]
        self.source.edit(edits)
        return self.source

    def boxes(self) -> list[Edit]:
        text, edits = self.text, []
        boxes = [e for e in environments(text, CELL_BOXES) if e.start]
        for n, env in enumerate(boxes):
            found = read_arguments(text, env.body_start, CELL_BOXES[env.name])
            if found is None or (n + 1 < len(boxes) and boxes[n + 1].start < env.end):
                continue
            edits.append((env.start, env.end, "{" + _box_text(text[found[1] : env.body_end].strip()) + "}"))
        return edits

    # ---- rules and row ends

    def layout(self) -> list[Edit]:
        text, env = self.text, self.env
        math = math_mask(text)
        edits: list[Edit] = []
        coloured = other = False
        for call in calls(text, _LAYOUT | _RULES | _COLOURS):
            if not env.holds(call.start) or math[call.start]:
                continue
            new = ""
            if call.name in _RULES:
                new = "\\hline" if call.name in ("Xhline", "hhline") else "\\" + call.name
            elif call.name in _COLOURS:
                if not coloured:
                    self.issue(call.start, "command_skipped", token="\\" + call.name)
                coloured = True
            elif call.name == "noalign" and _NOALIGN.fullmatch(call.args[0].text) is None:
                if not other:  # as it stands it would be a cell
                    self.issue(call.start, "command_skipped", token=text[call.start : call.end])
                other = True
            else:
                new = "\\hline" if call.name == "noalign" and "\\hrule" in call.args[0].text else ""
                self.ignored += call.name not in ("cline", "cmidrule")
            edits.append((call.start, call.end, new))
        for found in re.finditer(r"\\\\|\\tabularnewline(?![A-Za-z])|\\.", text):
            if len(found[0]) > 2 or found[0] == "\\\\":
                if env.holds(found.start()) and not math[found.start()]:
                    edits.append((found.start(), row_end(text, found.end()), "\\\\"))
        return edits

    # ---- the cells

    def spec(self) -> Argument | None:
        return column_argument(self.text, self.env.name, self.env.body_start)

    def read(self, start: int, end: int, edits: list[Edit]) -> list[list[_Cell]]:
        """The rows between ``start`` and ``end``; those with a title or nothing in them are left out."""
        body = self.text[start:end]
        out: list[list[_Cell]] = []
        for row in _rows(body):
            if (len(row) == 1 and row[0][0] == row[0][1]) or any("\\caption" in body[a:b] for a, b, _ in row):
                continue
            cells: list[_Cell] = []
            column = 0
            for a, b, stop in row:
                cell = _Cell(start + a, start + b, start + stop, column)
                call = next(calls(body[a:b], _SPANS), None)
                if call is not None and call.start == 0 and call.end == b - a:
                    cell.command = call.name
                    cell.args = [None if x is None else Argument(x.start + cell.start, x.end + cell.start, x.text) for x in call.args]  # type: ignore[misc]
                    if call.name == "multicolumn" and call.args[0].text.strip().isdecimal():
                        cell.span = max(1, int(call.args[0].text))
                    elif call.name == "multicolumn":  # \\numexpr
                        self.issue(cell.start, "command_skipped", token="\\multicolumn{" + call.args[0].text + "}")
                inner = cell.args[-1] if cell.args else Argument(cell.start, cell.end, "")
                for call in calls(self.text, {"multirow": _SPANS["multirow"]}, cell.start, cell.end):
                    around = self.text[inner.start : call.start] + self.text[call.end : inner.end]
                    if call.start == cell.start or (cell.command == "multicolumn" and not around.strip("{} \n") and not call.args[1].text.strip().startswith("-")):
                        cell.rows = call.args[1]
                    else:  # pandoc would drop its text, or cover the cells below
                        edits.append((call.start, call.args[-1].start, ""))
                        self.issue(call.start, "command_skipped", token="\\multirow")
                column += cell.span
                cells.append(cell)
            out.append(cells)
        return out

    def beside(self) -> list[Edit]:
        r"""What stands beside a ``\multirow`` or a ``\multicolumn`` in its cell (``\multirow{2}{*}{Ours}$^\dagger$``) goes into it, and so does what
        the format of a ``\multicolumn`` prints: pandoc reads ``\multicolumn{..}{..}{\multirow{..}{..}{everything}}`` and drops the rest."""
        spec = self.spec()
        text, edits = self.text, []
        if spec is None:
            return []
        formulas = [_opens_math(c.before) for c in _columns(spec.text)]
        for row in _rows(text[spec.end : self.env.body_end]):
            column = -1
            for start, end in ((a + spec.end, b + spec.end) for a, b, _ in row):
                column += 1
                if "\\caption" in text[start:end]:
                    continue
                first, last = start, end  # of what a column adds its text to
                formula = column < len(formulas) and formulas[column]
                whole = next(calls(text, {"multicolumn": _SPANS["multicolumn"]}, start, end), None)
                whole = whole if whole is not None and whole.start == start else None
                if whole is not None:
                    count, kind, content = whole.args
                    column += max(1, int(count.text)) - 1 if count.text.strip().isdecimal() else 0
                    first, last = skip_space(text, content.start + 1), content.end - 1
                    formula = any(_opens_math(c.before) for c in _columns(kind.text)[:1])
                inner = list(calls(text, {"multirow": _SPANS["multirow"]}, first, last))
                formula = formula and not _own_dollars(_edited(text, first, last, [(c.start, c.end, "") for c in inner]))
                if inner and inner[0].args[1].text.strip().startswith("-") and _FONT_SWITCH.sub("", text[first : inner[0].start]).strip("{}~ \n"):
                    continue  # the text before it stands in this row, that of the \\multirow in the rows above: read() reports it
                held: list[Edit] = [(c.start, c.end, in_formula(c.args[-1].text)) if formula else (c.start, c.args[-1].start, "") for c in inner]
                before, after, align = "", "", ""
                if whole is not None and (inner or whole.end < end):
                    before, after, align = self.own_texts(start, kind.text, _edited(text, first, last, held))
                alone = not inner or (inner[0].start == first and not text[inner[0].end : last].strip())
                if alone and not before + after and (whole is None or whole.end == end):
                    continue
                opened, closed = ("\\multirow{" + inner[0].args[1].text + "}{*}{", "}") if inner else ("", "")
                edits += [(first, first, opened + before), *held]
                if whole is None:
                    edits.append((end, end, closed))
                else:
                    edits += [(kind.start, kind.end, "{" + align + "}"), (last, content.end, after), (end, end, closed + "}")]
        return edits

    def column_texts(self, offset: int, *texts: str) -> list[str]:
        """``texts`` without those that hold a command whose meaning in a cell is not known."""
        out = []
        for text in texts:
            if set(re.findall(r"\\([A-Za-z]+)", re.sub(r"\$[^$]*\$", "", text))) - _COLUMN_WORDS:
                if text not in self.lost_columns:
                    self.lost_columns.add(text)
                    self.issue(offset, "command_skipped", token=text)
                text = ""
            out.append(text)
        return out

    def own_texts(self, offset: int, spec: str, content: str) -> tuple[str, str, str]:
        """What the format ``spec`` of a ``\\multicolumn`` prints before and after ``content``, and its alignment."""
        own = _columns(spec)
        before = after = ""
        if own and content.strip():
            before, after = self.column_texts(offset, own[0].before, _joined(own[0].after, own[0].gap))
            if _opens_math(before) and _own_dollars(content):
                before = after = ""
        return before, after, next((c.kind for c in own if c.kind in ("l", "c", "r")), "l")

    def cells(self) -> None:
        self.source.edit(self.beside())
        env, spec = self.env, self.spec()
        if spec is None:
            return
        columns = _columns(spec.text)
        edits: list[Edit] = []
        rows = self.read(spec.end, env.body_end, edits)
        merged: set[int] = set()  # the columns that go into one cell with the next one
        if env.name != "array":
            for c in columns:
                c.before, c.after, c.gap = self.column_texts(env.start, c.before, c.after, c.gap)
            merged = {n for n, c in enumerate(columns[:-1]) if c.gap and c.tight and all(_can_merge(row, n) for row in rows)}

        def around(cell: _Cell) -> tuple[str, str]:
            if cell.start == cell.end or cell.command == "multicolumn" or cell.column >= len(columns):
                return "", ""
            column = columns[cell.column]
            before, after = column.before, column.after
            if _opens_math(before) and _own_dollars(self.text[cell.start : cell.end]):
                before = after = ""  # the cell brings its own dollars
            return before, after if cell.column in merged else _joined(after, column.gap)

        for ri, row in enumerate(rows):
            for n, cell in enumerate(row):
                left = row[n - 1] if n and row[n - 1].column + row[n - 1].span - 1 in merged else None
                right = n + 1 < len(row) and cell.column + cell.span - 1 in merged
                before, after = around(cell)
                start, end = cell.start, cell.end
                if cell.args is not None:
                    if left is not None or right:
                        edits.append((cell.start, cell.args[-1].start, ""))
                    elif not self.span(rows, ri, cell, merged, edits, before, after):
                        continue
                    start, end = cell.args[-1].start + 1, cell.end - 1
                if left is not None:
                    previous = columns[cell.column - 1]
                    gap = " " if left.command == "multicolumn" else previous.gap + (" " if previous.space_after else "")
                    gap = "" if left.start == left.end and cell.start == cell.end else gap
                    edits.append((left.end, cell.start, _joined(around(left)[1], gap, before)))
                elif before:
                    edits.append((start, start, before))
                if (left is not None or right) and _FONT_SWITCH.search(self.text[cell.start : cell.end]):
                    edits += [(cell.start, cell.start, "{"), (cell.end, cell.end, "}")]
                if after and not right:
                    edits.append((end, end, after))
        kinds = "".join(c.kind for n, c in enumerate(columns) if n - 1 not in merged)
        edits.append((spec.start, spec.end, "{" + kinds + "}"))
        if env.name in _SIZED and (width := read_arguments(self.text, env.body_start, "m")) is not None:
            edits.append((env.body_start, width[1], "{0pt}"))
        self.source.edit(edits)

    def span(self, rows: list[list[_Cell]], ri: int, cell: _Cell, merged: set[int], edits: list[Edit], before: str, after: str) -> bool:
        """The one form of a merged cell pandoc reads, and whether it stays where it is. ``merged``: the columns that went into
        the next one; ``before``, ``after``: what its column adds."""
        assert cell.args is not None
        content = cell.args[-1]
        number = cell.rows.text.strip() if cell.rows else ""
        if number.isdecimal():  # pandoc drops the text of a cell that a longer one covers
            below = [[c for c in row if c.column < cell.column + cell.span and cell.column < c.column + c.span] for row in rows[ri + 1 : ri + int(number)]]
            free = next((n for n, covered in enumerate(below) if not all(c.empty for c in covered)), len(below))
            number = str(min(int(number), 1 + free))
            _uncover(cell, below[:free], merged, edits)
        if cell.command == "multicolumn":
            if cell.rows:
                edits.append((cell.rows.start, cell.rows.end, "{" + number + "}"))
            before, after, align = self.own_texts(cell.start, cell.args[1].text, content.text)
            edits += [(content.start + 1, content.start + 1, before), (content.end - 1, content.end - 1, after)]
            edits.append((cell.start, content.start, "\\multicolumn{" + str(_width(cell, merged)) + "}{" + align + "}"))
            return True
        if number.startswith("-"):
            return self.move_up(rows, ri, cell, number[1:], merged, edits, before, after)
        edits.append((cell.start, content.start, "\\multirow{" + number + "}{*}"))
        return True

    def move_up(self, rows: list[list[_Cell]], ri: int, cell: _Cell, number: str, merged: set[int], edits: list[Edit], before: str, after: str) -> bool:
        r"""``\multirow{-2}``: the text stands in the last row of its cell; pandoc wants it in the first. A filled cell stays."""
        content = cell.args[-1]  # type: ignore[index]
        first = max(0, ri + 1 - int(number)) if number.isdecimal() else ri
        filled = (n for n in range(first, ri) if any(not c.empty for c in rows[n] if c.column <= cell.column < c.column + c.span))
        first = max(filled, default=first - 1) + 1
        number = str(ri + 1 - first)
        target = next((c for c in rows[first] if c.column == cell.column), None) if 0 <= first < ri else None
        if target is None or target.start < target.end:
            edits.append((cell.start, content.start, ""))
            return True
        _uncover(cell, [[c for c in row if c.column <= cell.column < c.column + c.span] for row in rows[first + 1 : ri]], merged, edits)
        shown = "\\multirow{" + number + "}{*}{" + _joined(before, content.text, after) + "}"
        edits += [(target.start, target.end, shown), (cell.start, cell.end, "")]
        return False

    # ---- the parts of a longtable

    def longtable(self) -> list[Edit]:
        """The first head stays, the last foot goes to the end, and what repeats on every page goes."""
        env, spec = self.env, self.spec()
        if spec is None:
            return []
        edits: list[Edit] = []
        dropped: list[tuple[int, int]] = []
        moved: Source | None = None
        *parts, (start, _, _) = ((a + spec.end, b + spec.end, kind) for a, b, kind in longtable_parts(self.text[spec.end : env.body_end]))
        for a, b, kind in parts:
            end = next(call.end for call in calls(self.text, _PARTS, b))
            if kind == "last":
                part = self.source.part(a, b)
                moved = part if _RULE.sub("", part.text).replace("\\\\", "").strip() else None
            elif kind == "dropped":
                dropped.append((a, b))
            edits.append((b if kind == "shown" else a, end, ""))
        shown = self.text[spec.end : env.body_end]
        for a, b in reversed(dropped):
            shown = shown[: a - spec.end] + shown[b - spec.end :]
        for a, b in dropped:
            self.report_lost_rows(a, b, shown)
        if moved is not None:
            rest = _RULE.sub("", self.text[start : env.body_end]).rstrip()
            edits += [(env.body_end, env.body_end, "" if not rest or rest.endswith("\\\\") else "\\\\"), (env.body_end, env.body_end, moved)]
        return edits

    def report_lost_rows(self, start: int, end: int, shown: str) -> None:
        """Report the rows between ``start`` and ``end`` that say something ``shown`` does not."""

        def words(text: str) -> list[str]:
            text = re.sub(r"\\(?:ref|eqref|begin|end|label|hypertarget)\s*\{[^{}]*\}", " ", _unspanned(text.replace("\\\\", " ")))
            return re.findall(r"[^\W_]+", re.sub(r"\\[A-Za-z]+\*?", " ", text))

        there = [word.casefold() for word in words(shown)]
        known, joined = set(there), "".join(there)
        for row in _rows(self.text[start:end]):
            text = self.text[start + row[0][0] : start + row[-1][1]]
            own = words(text)
            new = [word for word in own if word.casefold() not in known and (word.isascii() or word not in joined)]
            fill = all(_CONTINUED.fullmatch(word) or _CONTINUED_FILL.fullmatch(word) for word in new)
            if not new or (fill and any(map(_CONTINUED.fullmatch, own))) or ("\\caption" in text and "\\caption" in shown):
                continue
            self.issue(start + row[0][0], "text_missing", detail=" ".join(own)[:200])


def longtable_parts(body: str) -> list[tuple[int, int, str]]:
    r"""``(start, end, kind)`` of the parts of a table that ``\endhead`` and its kin end, and of its rows behind them. ``"shown"``: where it stands,
    ``"last"``: behind all rows, ``"dropped"``: what LaTeX repeats on the next pages."""
    marks = list(calls(body, _PARTS))
    names = {call.name for call in marks}
    parts, start = [], 0
    for call in marks:
        last = call.name == "endlastfoot" or (call.name == "endfoot" and "endlastfoot" not in names)
        repeated = call.name == "endfoot" or (call.name == "endhead" and "endfirsthead" in names)
        parts.append((start, call.start, "last" if last else "dropped" if repeated else "shown"))
        start = call.end
    return [*parts, (start, len(body), "shown")]


def _rows(body: str) -> list[list[tuple[int, int, int]]]:
    """The cells of ``body`` as ``(start, end, where its separator stands)``, without the rules before them."""
    rows: list[list[tuple[int, int, int]]] = [[]]
    start = 0
    for stop, end, mark in [*separators(body), (len(body), len(body), "")]:
        first = min(skip_space(body, start), stop)
        while (rule := _RULE.match(body, first)) is not None:
            first = min(skip_space(body, rule.end()), stop)
        rows[-1].append((first, first + len(body[first:stop].rstrip()), stop))
        start = end
        if mark == "\\\\":
            rows.append([])
    return rows


def _width(cell: _Cell, merged: set[int]) -> int:
    """How many columns ``cell`` has when those of ``merged`` went into the next one."""
    return cell.span - sum(cell.column <= n < cell.column + cell.span - 1 for n in merged)


def _uncover(cell: _Cell, below: list[list[_Cell]], merged: set[int], edits: list[Edit]) -> None:
    r"""An empty ``\multicolumn`` in ``below`` that is wider than the ``cell`` over it becomes single cells: pandoc takes away all of what is covered."""
    for c in itertools.chain(*below):
        if c.command == "multicolumn" and not (cell.column <= c.column and c.column + c.span <= cell.column + cell.span):
            edits.append((c.start, c.end, " & " * (_width(c, merged) - 1)))


def _can_merge(row: list[_Cell], n: int) -> bool:
    pair = [c for c in row if c.column + c.span - 1 == n or c.column == n + 1]
    return len(pair) < 2 or all(c.span == 1 and c.command != "multirow" for c in pair)


def _opens_math(text: str) -> bool:
    return len(re.findall(r"(?<!\\)(?:\\\\)*\$", text)) % 2 == 1


def _own_dollars(cell: str) -> bool:
    r"""Whether a cell of a column of formulas brings its own: not ``\$``, and not those of a text in the formula."""
    if "$" not in cell:
        return False
    texts = [call.args[0] for call in calls(cell, dict.fromkeys(_FORMULA_TEXTS, "m"))]
    return any(not any(a.start < found.start() < a.end for a in texts) for found in re.finditer(r"(?<!\\)(?:\\\\)*\$", cell))
