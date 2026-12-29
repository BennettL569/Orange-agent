r"""Pure LaTeX preparation for the one-way Word export.

The PDF template and its TeX macros are deliberately not given to pandoc. Orange renders the same
document order with a small article template, expands the checked inputs, and rewrites constructs
whose meaning pandoc would otherwise lose. A replacement that changes the number of line breaks also
splices ``WordSource.line_map``, so a flat line still maps to the checked workspace source. Rewrites
edit the start and the end of a construct and leave its contents in place, so that they nest.
"""

from __future__ import annotations

import itertools
import re
from dataclasses import dataclass

from orange_core.i18n import t
from orange_core.papers.build import BuildIssue, Prepared, render_main
from orange_core.papers.cite import convert_citations
from orange_core.papers.texscan import (
    _RANGE_REF_COMMANDS,
    _SINGLE_REF_COMMANDS,
    code_view,
    control_words,
    read_group,
    skip_space,
    strip_comments,
)

__all__ = ["WORD_TEMPLATE", "WordFigure", "WordSource", "flatten"]

WORD_TEMPLATE = r"""\documentclass{article}
@@ORANGE_HEADER@@
\title{@@ORANGE_TITLE@@}
\author{@@ORANGE_AUTHORS@@}
\begin{document}
\maketitle
@@ORANGE_ABSTRACT@@
@@ORANGE_KEYWORDS@@
@@ORANGE_BODY@@
@@ORANGE_BACKMATTER@@
\end{document}
"""

_FLOATS = frozenset({"figure", "figure*", "table", "table*", "wrapfigure", "wraptable"})
_SUBFLOATS = frozenset({"subfigure", "subfigure*", "subtable", "subtable*"})
_ALGORITHMS = frozenset({"algorithm", "algorithm*"})
_MATH_ENVS = frozenset({"equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray"})
_UNSUPPORTED = frozenset(
    {
        "algorithm",
        "algorithm*",
        "algorithmic",
        "algorithmic*",
        "tikzpicture",
        "tikzpicture*",
        "lstlisting",
        "lstlisting*",
        "minted",
        "minted*",
        "picture",
        "picture*",
        "pspicture",
        "pspicture*",
        "pgfpicture",
        "axis",
        "semilogxaxis",
        "semilogyaxis",
        "loglogaxis",
        "circuitikz",
        "forest",
    }
)
# every reference command Orange knows is rewritten here: none may reach pandoc, which prints keys
_REF_COMMANDS = _SINGLE_REF_COMMANDS | _RANGE_REF_COMMANDS
_BOXES = frozenset({"resizebox", "scalebox", "fbox", "framebox", "makebox", "mbox", "raisebox", "rotatebox"})
_TEXT_COMMANDS = frozenset(
    {"text", "textrm", "textbf", "textit", "textsf", "texttt", "textnormal", "mbox", "intertext"}
)
_DEFINERS = frozenset({"newcommand", "renewcommand", "providecommand", "DeclareRobustCommand"})
_EXPANDABLE_RAW_DEFINERS = frozenset({"def", "gdef"})
_PROTECTED_RAW_DEFINERS = frozenset({"edef", "xdef", "let"})
_RAW_DEFINERS = _EXPANDABLE_RAW_DEFINERS | _PROTECTED_RAW_DEFINERS
_OTHER_DEFINERS = frozenset({"NewDocumentCommand", "RenewDocumentCommand", "newenvironment", "renewenvironment"})
# a user macro whose body has one of these must be expanded before anything is numbered
_STRUCTURE = _REF_COMMANDS | frozenset(
    {
        "begin",
        "end",
        "label",
        "caption",
        "subcaption",
        "includegraphics",
        "section",
        "subsection",
        "subsubsection",
        "paragraph",
        "subparagraph",
        "makecell",
        "thead",
        "shortstack",
        "item",
        "quad",
        "qquad",
        "enspace",
        "hspace",
        "hskip",
        "thinspace",
        "hphantom",
        "checkmark",
        "dag",
        "ddag",
        "ding",
        "addlinespace",
        "specialrule",
        "noalign",
        "cdashline",
        "hdashline",
        "morecmidrules",
        "rowcolor",
        "cellcolor",
        "columncolor",
        "toprule",
        "midrule",
        "bottomrule",
        "cmidrule",
        "cline",
        "Xhline",
        "Xcline",
        "hhline",
        "arrayrulecolor",
        "doublerulesepcolor",
        "tabularnewline",
        "multicolumn",
        "multirow",
        "multirowcell",
        "multirowthead",
        "rothead",
        "pbox",
        "diagbox",
        "backslashbox",
        "slashbox",
        "tnote",
    }
)
_MAX_MACRO_DEPTH = 10
_MAX_MACRO_NESTING = 60  # uses of macros in the arguments of macros
# names the LaTeX kernel defines and Orange rewrites: \providecommand leaves them as they are
_KERNEL = {
    "ref", "pageref", "begin", "end", "label", "caption", "item", "section", "subsection", "subsubsection", "paragraph",
    "subparagraph", "quad", "qquad", "enspace", "hspace", "hskip", "thinspace", "hphantom", "dag", "ddag",
    "shortstack", "noalign", "cline", "hline", "multicolumn", "tabularnewline",
}  # fmt: skip
_CONDITIONALS = frozenset(
    {
        "if", "ifcat", "ifnum", "ifdim", "ifodd", "ifvmode", "ifhmode", "ifmmode", "ifinner", "ifvoid", "ifhbox",
        "ifvbox", "ifx", "ifeof", "iftrue", "iffalse", "ifcase", "ifdefined", "ifcsname", "iffontchar",
    }
)  # fmt: skip
_MAX_MACRO_CHARS = 400_000
_LABEL_RE = re.compile(r"^[^{}\\%#\s]+$")
_LISTS = frozenset({"itemize", "itemize*", "enumerate", "enumerate*", "description", "description*"})
_LONGTABLES = frozenset({"longtable", "longtable*"})
_TABLES = frozenset({"tabular", "tabular*", "tabularx", "longtable", "longtable*"})
_NESTED_TABLES = frozenset({"tabular", "tabular*", "tabularx"})
_STACKED_CELLS = frozenset({"makecell", "thead", "shortstack", "rothead", "pbox", "multirowcell", "multirowthead"})
_CELL_BOXES = {"minipage": 1, "varwidth": 1, "center": 0, "flushleft": 0, "flushright": 0}  # brace arguments
_TABLE_COLOURS = frozenset({"rowcolor", "cellcolor", "columncolor"})
# between rows: brace arguments. Those in _DRAWN draw a whole line: \\hline keeps the head row for pandoc
_TABLE_LAYOUT = {
    "addlinespace": 0, "specialrule": 3, "noalign": 1, "cdashline": 1, "hdashline": 0, "morecmidrules": 0,
    "cmidrule": 1, "cline": 1, "Xcline": 2, "Xhline": 1, "hhline": 1, "arrayrulecolor": 1,
    "doublerulesepcolor": 1, "pagebreak": 0, "nopagebreak": 0,
}  # fmt: skip
_DRAWN = frozenset({"Xhline", "hhline"})
_PLAIN_RULES = frozenset({"hline", "toprule", "midrule", "bottomrule"})
_DIMEN = r"[+-]?\s*(?:\d+(?:\.\d*)?|\.\d+)?\s*(?:pt|cm|mm|in|bp|pc|em|ex|mu|sp|fil{1,3}|\\[A-Za-z]+)(?![A-Za-z])"
_NOALIGN_LAYOUT = re.compile(
    r"(?:\s|\\(?:smallskip|medskip|bigskip|vspace\*?\s*\{[^{}]*\}|"
    rf"(?:vskip|kern)\s*{_DIMEN}(?:\s*(?:plus|minus)\s*{_DIMEN})*|"
    rf"hrule(?![A-Za-z])(?:\s*(?:height|depth|width)\s*{_DIMEN})*))+"
)
# an \item label that is only a list mark: Word shows its own
_BULLETS = frozenset(
    {"-", "--", "---", "*", "•", "$*$", "$-$", "$\\bullet$", "$\\cdot$", "$\\circ$", "$\\ast$", "$\\star$"}
    | {"\\textbullet", "\\textendash", "\\textemdash"}
)
_GLUE = frozenset({"quad", "qquad", "enspace", "hspace", "hskip", "thinspace", "hphantom"})
_HSKIP = re.compile(
    rf"[ \t]*(?P<amount>{_DIMEN})(?P<stretch>(?:\s*(?:plus|minus)\s*{_DIMEN})*)[ \t]?"
)
_TEXT_SYMBOLS = {"checkmark": "✓", "dag": "†", "ddag": "‡"}
_DING_SYMBOLS = {"51": "✓", "55": "✗"}
_LONGTABLE_PARTS = frozenset({"endfirsthead", "endhead", "endfoot", "endlastfoot"})
_RULES = re.compile(
    r"\\(?:hline\b|(?:toprule|midrule|bottomrule)\b(?:\s*\[[^]]*\])?)|"
    r"\\(?:cline|cmidrule)(?:\[[^]]*\])?(?:\([^)]*\))?\{[^{}]*\}"
)
_CONTINUED = re.compile(r"(?i)\b(?:continue[ds]?|carried)\b|\bcont\.|\b(?:next|previous) page\b|续|接[上下]|[下上转接]页")
_RELATIVE_WIDTH = re.compile(r"(\d+(?:\.\d*)?|\.\d+)?\s*\\(linewidth|textwidth|columnwidth|hsize)")
_FIXED_LENGTH = re.compile(r"(\d+(?:\.\d*)?|\.\d+)\s*(cm|mm|in|pt|bp|pc|em|px)?")
_SIZED_ENVS = frozenset({"subfigure", "subfigure*", "subtable", "subtable*", "minipage"})
_COLUMN_LEFT = "l"
_COLUMN_RIGHT = "r"
_COLUMN_PARAGRAPH = "p"


@dataclass
class WordFigure:
    n: int
    path: str
    file: str
    source_file: str | None
    source_line: int | None


@dataclass
class WordSource:
    tex: str
    line_map: list[tuple[str | None, int | None]]
    figures: list[WordFigure]
    issues: list[BuildIssue]
    counts: dict[str, int]


@dataclass
class _Line:
    text: str
    file: str | None
    line: int | None


@dataclass
class _Env:
    name: str
    start: int
    body_start: int
    body_end: int
    end: int
    name_start: int
    name_end: int


@dataclass
class _Target:
    kind: str
    number: str
    title: str
    name: str = ""  # a theorem-like environment's own title


@dataclass
class _Macro:
    args: int
    default: str | None
    body: str


@dataclass
class _Definition:
    command: str
    name: str
    start: int
    end: int
    macro: _Macro
    bodies: str
    delimited: bool = False


@dataclass
class _Theorem:
    title: str
    numbered: bool
    counter: str


def _emptied(text: str) -> str:
    """Stands for removed source: it prints nothing and keeps the line breaks, without a blank line."""
    lines = text.count("\n")
    return "{}" if not lines else "{}%\n" + "%\n" * (lines - 1) + "{}"


def _gone(text: str, start: int, end: int) -> str:
    """Stands for source removed between table rows (or anywhere it must not open a group): comment
    lines keep the line breaks, and no blank line, which would end the paragraph, is left."""
    after = skip_space(text, end, newlines=False)
    return "%\n" * text.count("\n", start, end) + ("%" if text[after : after + 1] in ("\n", "\r") else "")


def _covered(spans: list[tuple[int, int]], length: int) -> bytearray:
    out = bytearray(length)
    for start, end in spans:
        out[start:end] = b"\1" * (min(end, length) - start)
    return out


def _ends_in_word(text: str, end: int) -> bool:
    """Whether ``text[:end]`` ends in a control word, which a following letter would lengthen."""
    i = end
    while i > 0 and text[i - 1].isascii() and (text[i - 1].isalpha() or text[i - 1] == "@"):
        i -= 1
    slashes = i
    while slashes > 0 and text[slashes - 1] == "\\":
        slashes -= 1
    return i < end and (i - slashes) % 2 == 1


def _glued(pieces: list[str]) -> str:
    """The pieces joined as TeX joins tokens: a letter never lengthens a control word before it."""
    out = ""
    for piece in pieces:
        out += " " + piece if (piece[:1].isalpha() or piece[:1] == "@") and _ends_in_word(out, len(out)) else piece
    return out


def _picture_size(key: str, value: str) -> str | None:
    """A ``width`` / ``height`` value as pandoc reads it; ``None`` when it would ignore it."""
    value = value.strip()
    if value.startswith("{") and value.endswith("}"):
        value = value[1:-1].strip()
    fixed = _FIXED_LENGTH.fullmatch(value)
    if fixed is not None:
        unit = fixed[2] or ""
        number = fixed[1].removesuffix(".")
        return ("0" + number if number.startswith(".") else number) + ("pt" if unit == "bp" else unit)  # a quarter of a per cent apart
    relative = _RELATIVE_WIDTH.fullmatch(value) if key == "width" else None
    if relative is None:
        return None
    factor = relative[1] or ""
    factor = "0" + factor if factor.startswith(".") else factor.removesuffix(".")
    name = "textwidth" if relative[2] == "textwidth" else "linewidth"
    return factor + "\\" + name


def _apply(
    text: str, ops: list[tuple[int, int, str]], line_map: list[tuple[str | None, int | None]] | None = None
) -> str:
    """Apply non-overlapping replacements (at a nested start, the outermost span wins) and keep
    ``line_map`` in step with the line breaks they add or remove."""
    chosen: list[tuple[int, int, str]] = []
    cursor = -1
    # an insertion goes before a replacement that starts at the same place
    for start, end, replacement in sorted(ops, key=lambda op: (op[0], op[1] > op[0], -op[1])):
        if start < cursor:
            continue
        chosen.append((start, end, replacement))
        cursor = end
    for start, end, replacement in reversed(chosen):
        if line_map is not None:
            before, after = text.count("\n", start, end), replacement.count("\n")
            if before != after:
                index = text.count("\n", 0, start)
                old = line_map[index + 1 : index + 1 + before]
                last = old[-1] if old else line_map[min(index, len(line_map) - 1)]
                line_map[index + 1 : index + 1 + before] = old[:after] + [last] * (after - len(old))
        following = text[end : end + 1]
        if (replacement[:1] or following).isalpha() and _ends_in_word(text, start):
            replacement = " " + replacement
        if following.isalpha() and _ends_in_word(replacement, len(replacement)):
            replacement += " "
        text = text[:start] + replacement + text[end:]
    return text


def _display_math(text: str) -> list[tuple[int, int, int, int]]:
    r"""``(start, body_start, body_end, end)`` of every ``\[ \]``, ``$$ $$`` and ``displaymath``."""
    code = code_view(text)
    out: list[tuple[int, int, int, int]] = []
    opened: tuple[str, int] | None = None
    i = 0
    while i < len(code):
        if code.startswith("\\\\", i) or code.startswith("\\$", i):
            i += 2
            continue
        token = next(
            (x for x in ("\\[", "\\]", "$$", "\\begin{displaymath}", "\\end{displaymath}") if code.startswith(x, i)),
            None,
        )
        if token is None:
            i += 1
            continue
        if opened is None and token in ("\\[", "$$", "\\begin{displaymath}"):
            closer = {"\\[": "\\]", "$$": "$$"}.get(token, "\\end{displaymath}")
            opened = (closer, i)
        elif opened is not None and token == opened[0]:
            width = 2 if token in ("\\]", "$$") else len("\\begin{displaymath}")
            out.append((opened[1], opened[1] + width, i, i + len(token)))
            opened = None
        i += len(token)
    return out


def _definitions(text: str) -> list[_Definition]:
    """Every macro and environment definition of ``text``, in order."""
    code = code_view(text)
    out: list[_Definition] = []
    done = 0
    for offset, command in control_words(code):
        if code[offset] != "\\" or command not in _DEFINERS | _RAW_DEFINERS | _OTHER_DEFINERS or offset < done:
            continue
        i = skip_space(code, offset + 1 + len(command))
        if command not in _RAW_DEFINERS and i < len(code) and code[i] == "*":
            i = skip_space(code, i + 1)
        group = None if command in _RAW_DEFINERS else read_group(text, i)
        if group is not None:
            name, i = group[0].strip().removeprefix("\\"), group[1]
        else:
            match = re.compile(r"\\([A-Za-z@]+)").match(code, i)
            if match is None:
                continue
            name, i = match[1], match.end()
        if command == "let":
            i = skip_space(code, i)
            if code.startswith("=", i):
                i = skip_space(code, i + 1)
            target = re.compile(r"(?:\\[A-Za-z@]+|\\.|[^\s])").match(code, i)
            if target is None:
                continue
            i = target.end()
            done = i
            out.append(_Definition(command, name, offset, i, _Macro(0, None, ""), ""))
            continue
        args, default, bodies = 0, None, []
        delimited = False
        if command in _RAW_DEFINERS:
            opening = i
            valid = True
            while opening < len(code) and code[opening] != "{":
                ch = code[opening]
                if ch == "#":
                    if opening + 1 >= len(code) or code[opening + 1] != str(args + 1) or args == 9:
                        valid = False
                        break
                    args += 1
                    opening += 2
                    continue
                if args == 0:
                    if ch in " \t\r\n":
                        opening += 1
                        continue
                    valid = False
                    break
                if ch == "}" or re.match(r"\n[ \t\r]*\n", code[opening:]):
                    valid = False
                    break
                delimited = True
                opening += 2 if ch == "\\" else 1
            if not valid or opening >= len(code) or code[opening] != "{":
                continue
            i = opening
        elif command.endswith("DocumentCommand"):
            spec = read_group(text, skip_space(text, i))
            if spec is None:
                continue
            i = spec[1]
        else:
            count = _optional(text, i)
            if count is not None:
                args, i = int(count[0]) if count[0].strip().isdecimal() else 0, count[1]
                first = _optional(text, i)
                if first is not None:
                    default, i = first
        for _ in range(2 if command.endswith("environment") else 1):
            body = read_group(text, skip_space(text, i))
            if body is None:
                break
            bodies.append(body[0])
            i = body[1]
        if not bodies:
            continue
        done = i
        out.append(
            _Definition(command, name, offset, i, _Macro(args, default, bodies[0]), " ".join(bodies), delimited)
        )
    return out


def _definition_guard(text: str) -> tuple[list[tuple[int, int]], frozenset[str]]:
    definitions = _definitions(text)
    return [(d.start, d.end) for d in definitions], frozenset(d.name for d in definitions)


def _structural_names(definitions: list[_Definition]) -> set[str]:
    uses = [(d.name, {name for _, name in control_words(code_view(d.bodies), at_letter=True)}, d.bodies) for d in definitions]
    found: set[str] = set()
    while True:
        more = {
            name
            for name, words, body in uses
            if name not in found and (words & (_STRUCTURE | found) or "\\[" in body or "$$" in body)
        }
        if not more:
            return found
        found |= more


def _environments(text: str) -> list[_Env]:
    chars = list(code_view(text))
    for definition in _definitions(text):  # \begin in a definition opens nothing
        for i in range(definition.start, definition.end):
            if chars[i] not in "\r\n":
                chars[i] = " "
    code = "".join(chars)
    stack: list[tuple[str, int, int, int, int]] = []
    out: list[_Env] = []
    for offset, name in control_words(code):
        if code[offset] != "\\" or name not in ("begin", "end"):
            continue
        i = skip_space(code, offset + 1 + len(name))
        group = read_group(code, i)
        if group is None:
            continue
        env = group[0].strip()
        if name == "begin":
            stack.append((env, offset, group[1], i + 1, group[1] - 1))
            continue
        found = next((n for n in range(len(stack) - 1, -1, -1) if stack[n][0] == env), None)
        if found is None:
            continue
        env_name, start, body_start, name_start, name_end = stack.pop(found)
        del stack[found:]
        out.append(_Env(env_name, start, body_start, offset, group[1], name_start, name_end))
    return sorted(out, key=lambda e: (e.start, -e.body_end))


def _optional(text: str, i: int, opener: str = "[") -> tuple[str, int] | None:
    i = skip_space(text, i)
    return read_group(text, i, opener)


def _shifts(text: str) -> list[tuple[int, int]]:
    """``(offset, width)`` of the math shifts of a text-mode argument, outside its inner groups."""
    out: list[tuple[int, int]] = []
    depth = i = 0
    while i < len(text):
        if text[i] == "\\":
            if depth == 0 and text[i + 1 : i + 2] in ("(", ")"):
                out.append((i, 2))
            i += 2
            continue
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if text[i] == "$" and depth == 0:
            out.append((i, 1))
        i += 1
    return out


def _math_spans(text: str) -> list[tuple[int, int]]:
    """``(start, end)`` of the body of every formula, ``$..$`` inside a formula's text included."""
    code = code_view(text)
    spans = [(body_start, body_end) for _, body_start, body_end, _ in _display_math(text)]
    spans += [
        (env.body_start, env.body_end)
        for env in _environments(text)
        if env.name.removesuffix("*") in _MATH_ENVS | {"math"}
    ]
    displays = {start: end for start, _, _, end in _display_math(text)}

    def closer(i: int, end: int, mark: str) -> int | None:
        depth = 0
        while i < end:
            if depth <= 0 and code.startswith(mark, i):
                return i
            if code[i] == "\\":
                i += 2
                continue
            if code[i] == "\n" and not code[i + 1 : code.find("\n", i + 1) + 1].strip(" \t\r\n"):
                return None  # a paragraph ends every inline formula
            depth += {"{": 1, "}": -1}.get(code[i], 0)
            i += 1
        return None

    def scan(i: int, end: int) -> None:
        while i < end:
            if i in displays:
                i += 2  # the delimiter: inline formulas in the display's \text{..} still count
                continue
            if code.startswith("$$", i):
                i += 2
                continue
            mark = "\\)" if code.startswith("\\(", i) else "$" if code[i] == "$" else None
            if mark is not None:
                start = i + (2 if mark == "\\)" else 1)
                stop = closer(start, end, mark)
                if stop is not None:
                    spans.append((start, stop))
                    scan(start, stop)
                    i = stop + len(mark)
                    continue
            i += 2 if code[i] == "\\" else 1

    scan(0, len(code))
    return spans


def _in_math(offset: int, math: list[tuple[int, int]], words: list[tuple[int, int]]) -> tuple[bool, bool]:
    """``(inside a formula, in math mode there)``: the innermost formula or text argument decides."""
    formula = max((a for a, b in math if a <= offset < b), default=-1)
    if formula < 0:
        return False, False
    text = max((a for a, b in words if a <= offset < b), default=-1)
    return True, formula > text


def _labels(text: str, start: int = 0, end: int | None = None) -> list[tuple[str, int, int]]:
    end = len(text) if end is None else end
    part = text[start:end]
    code = code_view(part)
    out: list[tuple[str, int, int]] = []
    for offset, name in control_words(code):
        if name != "label" or code[offset] != "\\":
            continue
        i = skip_space(code, offset + 6)
        group = read_group(code, i)
        if group is not None:
            out.append((group[0].strip(), start + offset, start + group[1]))
    return out


def _commands(text: str, names: frozenset[str]) -> list[tuple[int, str]]:
    code = code_view(text)
    return [
        (offset, name)
        for offset, name in control_words(code)
        if name in names and code[offset] == "\\"
    ]


def _following_label(text: str, i: int) -> list[tuple[str, int, int]]:
    i = skip_space(text, i)
    if not text.startswith("\\label", i):
        return []
    group = read_group(text, skip_space(text, i + 6))
    return [] if group is None else [(group[0].strip(), i, group[1])]


def _input_lines(prepared: Prepared, main: str) -> list[_Line]:
    sources = prepared.sources

    def expand(text: str, rel: str | None, depth: int, stack: tuple[str, ...]) -> list[_Line]:
        origin_file = f"{prepared.rel_dir}/{rel}" if rel else None
        result: list[_Line] = []
        for line_number, line in enumerate(text.splitlines(keepends=True), start=1):
            spans: list[tuple[int, int, str]] = []
            code = code_view(line)
            for offset, name in control_words(code):
                if name not in ("input", "include") or code[offset] != "\\":
                    continue
                i = skip_space(code, offset + 1 + len(name))
                group = read_group(code, i)
                if group is None:
                    continue
                target = group[0].strip()
                candidate = target if target.endswith(".tex") else target + ".tex"
                if candidate in sources and depth < 8 and candidate not in stack:
                    spans.append((offset, group[1], candidate))
            if not spans:
                result.append(_Line(line, origin_file, line_number if rel else None))
                continue
            current = _Line("", origin_file, line_number if rel else None)
            merged = [current]
            last = 0
            for start, end, candidate in spans:
                current.text += line[last:start]
                children = expand(strip_comments(sources[candidate]), candidate, depth + 1, (*stack, candidate))
                for child in children:
                    if not current.text:
                        current.file, current.line = child.file, child.line
                    current.text += child.text
                    if child.text.endswith("\n"):
                        current = _Line("", origin_file, line_number if rel else None)
                        merged.append(current)
                last = end
            current.text += line[last:]
            result.extend(merged)
        return result

    return expand(main, None, 0, ())


def _disclosure_body(prepared: Prepared) -> str:
    text = prepared.disclosure.tex
    for offset, name in control_words(text):
        if name != "newcommand":
            continue
        i = skip_space(text, offset + len(name) + 1)
        if i < len(text) and text[i] == "*":
            i = skip_space(text, i + 1)
        if not text.startswith("\\orangedisclosuretext", i):
            continue
        i = skip_space(text, i + len("\\orangedisclosuretext"))
        group = read_group(text, i)
        if group is not None:
            return group[0]
    return ""


def _clean_columns(spec: str) -> str:
    """A column specification pandoc reads; a column type it does not know becomes a plain one."""
    out: list[str] = []
    i = 0

    def take(opener: str = "{") -> str | None:
        nonlocal i
        group = read_group(spec, skip_space(spec, i), opener)
        if group is None:
            return None
        i = group[1]
        return group[0]

    while i < len(spec):
        ch = spec[i]
        i += 1
        if ch in "lcr":
            out.append(ch)
        elif ch in "pmb":
            width = take()
            out.append(_COLUMN_LEFT if width is None else _COLUMN_PARAGRAPH + "{" + width + "}")
        elif ch == "X":
            out.append(_COLUMN_LEFT)
        elif ch in "Ss":
            take("[")
            out.append(_COLUMN_RIGHT)
        elif ch == "D":
            for _ in range(3):
                take()
            out.append(_COLUMN_RIGHT)
        elif ch in "wW":
            align = (take() or "").strip()
            take()
            out.append(align if align in ("l", "c", "r") else _COLUMN_LEFT)
        elif ch in "@!<>":
            take()
        elif ch == "*":
            count = take()
            repeated = take()
            if count is not None and repeated is not None and count.strip().isdecimal():
                out.append(_clean_columns(repeated) * min(100, int(count.strip())))
        elif ch.isalpha():  # a \newcolumntype: consume its arguments
            while take("[") is not None or take() is not None:
                pass
            out.append(_COLUMN_LEFT)
    return "".join(out)


def _column_count(spec: str) -> int:
    return sum(ch in "lcrp" for ch in re.sub(r"\{[^{}]*\}", "", _clean_columns(spec)))


def _span_text(text: str, i: int, name: str) -> tuple[str, int] | None:
    """``(number of cells, opening brace of the printed text)`` of a ``\\multicolumn`` / ``\\multirow``."""

    def argument(i: int) -> tuple[str, int] | None:
        i = skip_space(text, i)
        group = read_group(text, i)
        return group if group is not None else (text[i], i + 1) if text[i : i + 1] in tuple("*=0123456789") else None

    def options(i: int) -> int:
        while (found := _optional(text, i)) is not None:
            i = found[1]
        return i

    multirow = name == "multirow"
    count = argument(options(i) if multirow else i)
    second = None if count is None else argument(options(count[1]) if multirow else count[1])
    if count is None or second is None:
        return None
    opening = skip_space(text, options(second[1]) if multirow else second[1])
    return (count[0].strip(), opening) if read_group(text, opening) is not None else None


def _unspanned(text: str) -> str:
    """Text for one cell: a ``\\multicolumn`` / ``\\multirow`` in it is only its words."""
    ops = []
    for offset, name in _commands(text, frozenset({"multicolumn", "multirow"})):
        found = _span_text(text, offset + 1 + len(name), name)
        if found is not None:
            ops.append((offset, found[1], "%\n" * text.count("\n", offset, found[1])))
    return _apply(text, ops)


def _stacked_lines(text: str) -> str:
    code = code_view(text)
    math = _covered(_math_spans(text), len(text))
    ops: list[tuple[int, int, str]] = []
    braces = environments = i = 0
    while i < len(code):
        if code.startswith("\\\\", i) and not braces and not environments and not math[i]:
            end = i + 2
            if code.startswith("*", end):
                end += 1
            optional = read_group(code, end, "[") if end < len(code) and code[end] == "[" else None
            if optional is not None:
                end = optional[1]
            ops.append((i, end, "\\newline "))
            following = skip_space(code, end, newlines=False)
            if code.startswith("*", following):
                ops.append((following, following + 1, "{*}"))
            i = end
            continue
        if code[i] == "\\":
            found = re.match(r"\\(begin|end)(?![A-Za-z])", code[i:])
            if found is not None:
                group = read_group(code, skip_space(code, i + found.end()))
                if group is not None:
                    environments += 1 if found[1] == "begin" else -1
                    environments = max(0, environments)
                    i = group[1]
                    continue
            i += 2
            continue
        braces += {"{": 1, "}": -1}.get(code[i], 0)
        braces = max(0, braces)
        i += 1
    return _apply(text, ops)


def _nested_rows(body: str, defined: frozenset[str] = frozenset()) -> list[list[tuple[int, int]]]:
    """The rows of a nested table as ``(start, end)`` of their cells that print something."""
    code = code_view(body)
    printed = strip_comments(body)
    math = _covered(_math_spans(body), len(body))
    rows: list[list[tuple[int, int]]] = [[]]
    start = braces = environments = i = 0

    def cell(start: int, end: int) -> None:
        start = skip_space(printed, start)
        while (rule := _RULES.match(code, start)) is not None and rule[0][1:].split("[")[0].strip() not in defined:
            start = skip_space(printed, rule.end())
        end = start + len(printed[start:end].rstrip())
        if start < end:
            rows[-1].append((start, end))

    while i < len(code):
        top = not braces and not environments and not math[i]
        if top and code[i] == "&":
            cell(start, i)
            i += 1
            start = i
            continue
        if top and code.startswith("\\\\", i):
            cell(start, i)
            i += 3 if code.startswith("*", i + 2) else 2
            optional = read_group(code, i, "[")
            i = i if optional is None else optional[1]
            start = i
            rows.append([])
            continue
        if code[i] == "\\":
            found = re.compile(r"\\(begin|end)(?![A-Za-z])").match(code, i)
            group = None if found is None else read_group(code, skip_space(code, found.end()))
            if found is not None and group is not None:
                environments = max(0, environments + (1 if found[1] == "begin" else -1))
                i = group[1]
                continue
            i += 2
            continue
        braces = max(0, braces + {"{": 1, "}": -1}.get(code[i], 0))
        i += 1
    cell(start, len(body))
    return [row for row in rows if row]


def _nested_text(text: str, start: int, body_start: int, body_end: int, end: int, defined: frozenset[str]) -> str:
    """The nested table ``text[start:end]`` as the lines of one cell, every line break where it was."""
    out = ""
    done = start  # line breaks up to here are written
    for n, row in enumerate(_nested_rows(text[body_start:body_end], defined)):
        for m, (a, b) in enumerate(row):
            a, b = a + body_start, b + body_start
            breaks = "%\n" * text.count("\n", done, a)
            words = _unspanned(re.sub(r"\n[ \t\r]*(?=\n)", "\n%", text[a:b]))
            if m:
                out += " " + breaks + words
            elif n:
                out += "\\newline " + breaks + ("{*}" + words[1:] if words.startswith("*") else words)
            else:
                out += breaks + "{" + words
            done = b
    tail = _gone(text, done, end) if "\n" in text[done:end] else ""
    return out + "}" + tail if out else "{}" + tail


def _same_line_count(original: str, replacement: str) -> str:
    missing = original.count("\n") - replacement.count("\n")
    return replacement + "%\n" * missing if missing > 0 else replacement


class _Rewrite:
    def __init__(self, prepared: Prepared, text: str, line_map: list[tuple[str | None, int | None]]) -> None:
        self.prepared = prepared
        self.text = text
        self.line_map = line_map
        self.issues: list[BuildIssue] = []
        self.figures: list[WordFigure] = []
        self.targets: dict[str, _Target] = {}
        self.counts = {"equations": 0, "figures": 0, "tables": 0, "layout_ignored": 0}
        self.equation_number = 0  # LaTeX's counter: tagged rows do not step it
        self.group: tuple[str, int] | None = None  # the open subequations: (number, rows so far)
        self.language = prepared.toml.paper_language

    def apply(self, ops: list[tuple[int, int, str]]) -> None:
        self.text = _apply(self.text, ops, self.line_map)

    def commands(self, names: frozenset[str]) -> list[tuple[int, str]]:
        """Commands outside the environments that are shown as source (those stay as written)."""
        spans = [(e.start, e.end) for e in _environments(self.text) if e.name in _UNSUPPORTED]
        return [c for c in _commands(self.text, names) if not any(a < c[0] < b for a, b in spans)]

    def place(self, offset: int) -> tuple[str | None, int | None]:
        index = self.text.count("\n", 0, offset)
        return self.line_map[index] if index < len(self.line_map) else (None, None)

    def issue(self, offset: int, code: str, *, key: str | None = None, token: str | None = None, detail: str | None = None) -> None:
        file, line = self.place(offset)
        self.issues.append(
            BuildIssue(severity="warning", stage="word", code=code, file=file, line=line, key=key, token=token, detail=detail)
        )

    def register(self, labels: list[tuple[str, int, int]], target: _Target) -> None:
        for label, _, _ in labels:
            if _LABEL_RE.match(label):
                self.targets[label] = target

    def macros(self) -> None:
        """Expand user macros that hide structure (environments, labels, references, floats)."""
        definitions = _definitions(self.text)
        kept = [d for d in definitions if d.command == "providecommand" and d.name in _KERNEL]
        if kept:
            self.apply([(d.start, d.end, _gone(self.text, d.start, d.end)) for d in kept])
            definitions = _definitions(self.text)
        structural = _structural_names(definitions)
        if not structural:
            return
        code = code_view(self.text)
        scopes = self._scopes(code, definitions)
        reported: set[tuple[int, str]] = set()

        def lost(place: int, token: str) -> None:
            if (place, token) not in reported:
                reported.add((place, token))
                self.issue(place, "macro_not_expanded", token=token)

        undo: list[tuple[int, str, _Macro | None, bool]] = []  # (end of the group, name, before it)
        known: dict[str, _Macro] = {}
        other: set[str] = set()  # defined in a form Orange does not expand
        budget = [_MAX_MACRO_CHARS]
        ops: list[tuple[int, int, str]] = []

        def expanded(text: str, stack: tuple[str, ...], at: int, level: int) -> str:
            return _apply(text, expand(text, code_view(text), stack, at, level))

        def expand(
            text: str, view: str, stack: tuple[str, ...], at: int | None, level: int = 0
        ) -> list[tuple[int, int, str]]:
            found: list[tuple[int, int, str]] = []
            done = 0
            for offset, name in control_words(view, at_letter=True):
                if offset < done or view[offset] != "\\":
                    continue
                if at is None:
                    while definitions_left and definitions_left[0].start <= offset:
                        leave(definitions_left[0].start)
                        define(definitions_left.pop(0))
                    leave(offset)
                    if any(d.start <= offset < d.end for d in definitions):
                        continue
                place = offset if at is None else at
                if name == "begin" and at is None:
                    env = read_group(view, skip_space(view, offset + 6))
                    if env is not None and env[0].strip() in other:
                        lost(place, env[0].strip())
                    continue
                macro = known.get(name)
                if macro is None:
                    if name in other:
                        lost(place, "\\" + name)
                    continue
                i = offset + 1 + len(name)
                args: list[str] = []
                if macro.args and macro.default is not None:
                    given = _optional(text, i)
                    args.append(macro.default if given is None else given[0])
                    i = i if given is None else given[1]
                while len(args) < macro.args:
                    i = skip_space(text, i)
                    group = read_group(text, i)
                    # a missing argument must not swallow the end of a paragraph or environment
                    token = re.compile(r"(?!\\(?:begin|end|par)(?![A-Za-z]))(?:\\(?:[A-Za-z@]+|.)|[^\s{}\\])").match(text, i)
                    if re.search(r"\n\s*\n", text[offset:i]):
                        break
                    if group is not None:
                        args.append(group[0])
                        i = group[1]
                    elif token is not None:
                        args.append(token[0])
                        i = token.end()
                    else:
                        break
                shown = None
                recursive = name in stack or len(stack) >= _MAX_MACRO_DEPTH
                if len(args) == macro.args and not recursive and budget[0] > 0:
                    if level < _MAX_MACRO_NESTING:
                        args = [expanded(arg, stack, place, level + 1) for arg in args]
                    else:
                        lost(place, "\\" + name)
                    body = re.sub(r"\n[ \t\r]*\n\s*", r"\\par ", macro.body).replace("\n", " ")
                    pieces = re.split(r"(##|#[1-9])", body)
                    for n in range(1, len(pieces), 2):
                        number = pieces[n][1:]
                        pieces[n] = "#" if number == "#" else args[int(number) - 1] if int(number) <= len(args) else ""
                    body = _glued(pieces)
                    budget[0] -= len(body) + 1
                    if budget[0] >= 0:
                        shown = expanded(body, (*stack, name), place, level)
                        if re.search(r"\\[A-Za-z@]+$", shown) and text[i : i + 1].isalpha():
                            shown += " "
                if shown is None:
                    lost(place, "\\" + name)
                    shown, i = "\\texttt{\\textbackslash{}" + name + "}", offset + 1 + len(name)
                found.append((offset, i, shown))
                done = i
            return found

        def leave(offset: int) -> None:
            while undo and undo[-1][0] <= offset:
                _, name, macro, unknown = undo.pop()
                known.pop(name, None)
                other.discard(name)
                if macro is not None:
                    known[name] = macro
                if unknown:
                    other.add(name)

        def define(definition: _Definition) -> None:
            name = definition.name
            if scopes.get(definition.start) is not None:
                undo.append((scopes[definition.start], name, known.get(name), name in other))
            if name not in structural:
                known.pop(name, None)
                return
            expandable = definition.command in _DEFINERS or (
                definition.command in _EXPANDABLE_RAW_DEFINERS and not definition.delimited
            )
            if not expandable:
                known.pop(name, None)
                other.add(name)
                return
            if definition.command != "providecommand" or name not in known:
                known[name] = definition.macro
            other.discard(name)
            ops.append((definition.start, definition.end, ""))

        definitions_left = list(definitions)
        ops += expand(self.text, code, (), None)
        while definitions_left:
            define(definitions_left.pop(0))
        self.apply(ops)

    def _scopes(self, code: str, definitions: list[_Definition]) -> dict[int, int]:
        """Where the group or environment around each local definition ends."""
        out: dict[int, int] = {}
        opened: list[list[int]] = [[]]
        tokens = re.compile(r"\\(?:(begingroup|bgroup|begin)|(endgroup|egroup|end))(?![A-Za-z@])|\\.|([{])|([}])", re.S)
        i = 0
        for d in [*definitions, None]:
            stop = len(code) if d is None else d.start
            while (found := tokens.search(code, i, stop)) is not None:
                i = found.end()
                if found[1] or found[3]:
                    group = read_group(code, skip_space(code, i)) if found[1] == "begin" else None
                    i = i if group is None else group[1]
                    opened.append([])
                    if group is not None and group[0].strip() == "document":
                        opened.pop()
                elif found[2] or found[4]:
                    group = read_group(code, skip_space(code, i)) if found[2] == "end" else None
                    if len(opened) > 1 and not (group is not None and group[0].strip() == "document"):
                        for start in opened.pop():
                            out[start] = found.start()
                    i = i if group is None else group[1]
            if d is not None:
                if d.command not in ("gdef", "xdef") and len(opened) > 1:
                    opened[-1].append(d.start)
                i = d.end
        return out

    def inactive(self) -> None:
        r"""``\iffalse .. \fi`` (up to its ``\else``): the PDF shows nothing of it, and a definition in it
        defines nothing."""
        code = code_view(self.text)
        words = list(control_words(code, at_letter=True))
        names = _CONDITIONALS | {
            m[1] for m in re.finditer(r"\\newif\s*\{?\s*\\(if[A-Za-z@]+)", code)
        }
        ops: list[tuple[int, int, str]] = []
        done = 0
        for n, (offset, name) in enumerate(words):
            if name != "iffalse" or offset < done:
                continue
            depth = 0
            alternative = None
            matched = False
            for at, word in words[n + 1 :]:
                if word in names:
                    depth += 1
                elif word == "fi":
                    if depth:
                        depth -= 1
                        continue
                    end = at + 1 + len(word)
                    first_end = end if alternative is None else alternative
                    ops.append((offset, first_end, _gone(self.text, offset, first_end)))
                    if alternative is not None:
                        ops.append((at, end, _gone(self.text, at, end)))
                    done = first_end
                    matched = True
                    break
                elif word == "else" and not depth and alternative is None:
                    alternative = at + 1 + len(word)
            if not matched:
                done = len(self.text)
        self.apply(ops)

    def values_and_citations(self) -> None:
        values = self.prepared.values.by_key()
        disclosure = _disclosure_body(self.prepared)

        def handler(offset: int, name: str) -> tuple[int, int, str] | None:
            if name in ("orangedisclosure", "orangedisclosuretext"):
                end = offset + 1 + len(name)
                return offset, end, disclosure
            i = skip_space(self.text, offset + 1 + len(name))
            group = read_group(self.text, i)
            if group is None:
                return None
            if name == "orangeraw":
                replacement = group[0]
            else:
                value = values.get(group[0].strip())
                if value is None:
                    return None
                replacement = value.number + (value.unit if name == "ov" else "")
            return offset, group[1], replacement

        ops = [op for offset, name in _commands(self.text, frozenset({"ov", "ovn", "orangeraw", "orangedisclosure", "orangedisclosuretext"})) if (op := handler(offset, name))]
        self.apply(ops)
        self.text = convert_citations(self.text, "\\citep")
        label = t("papers.tex.todo_label", self.prepared.toml.paper_language)
        ops = []
        for offset, _name in _commands(self.text, frozenset({"todo"})):
            i = skip_space(self.text, offset + 5)
            optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
            if optional is not None:
                i = skip_space(self.text, optional[1])
            group = read_group(self.text, i)
            if group is not None:
                ops.append((offset, group[1], "\\textbf{[" + label + ": " + group[0] + "]}"))
        self.apply(ops)

    def unprinted(self) -> None:
        """What the PDF does not print: ``comment`` environments and ``\\captionsetup``."""
        ops = [(e.start, e.end, _gone(self.text, e.start, e.end)) for e in _environments(self.text) if e.name == "comment"]
        for offset, name in self.commands(frozenset({"captionsetup"})):
            i = skip_space(self.text, offset + 1 + len(name))
            optional = read_group(self.text, i, "[")
            group = read_group(self.text, i if optional is None else skip_space(self.text, optional[1]))
            if group is not None:
                ops.append((offset, group[1], _gone(self.text, offset, group[1])))
        self.apply(ops)

    def item_labels(self) -> None:
        """pandoc keeps the label of ``\\item[..]`` in ``description`` only: in the other lists it
        becomes the first text of the item. A list whose items all have a label shows no numbers."""
        envs = _environments(self.text)
        lists = [e for e in envs if e.name in _LISTS or e.name == "tablenotes"]
        labelled: dict[int, list[bool]] = {}
        ops: list[tuple[int, int, str]] = []
        for offset, name in self.commands(frozenset({"item"})):
            around = [e for e in lists if e.start < offset < e.body_end]
            if not around:
                continue
            owner = min(around, key=lambda e: e.body_end - e.start)
            if owner.name.startswith("description"):
                continue
            end = offset + 1 + len(name)
            i = skip_space(self.text, end)
            group = read_group(self.text, i, "[")
            if owner.name == "tablenotes":  # not a list to pandoc: a paragraph for each note
                shown = "" if group is None else "\\textsuperscript{" + group[0] + "} "
                ops.append((offset, end if group is None else group[1], "\\par " + shown))
                continue
            labelled.setdefault(owner.start, []).append(group is not None)
            if group is None:
                continue
            label = group[0].strip()
            if not label or label.strip("{}").replace(" ", "") in _BULLETS:
                ops.append((i, group[1], _emptied(self.text[i : group[1]])))
                continue
            close = group[1] - 1
            after = group[1]
            while self.text[after : after + 1] in (" ", "\t"):
                after += 1
            # the braces keep pandoc from reading the label as anything but text
            ops.append((i, i + 1, " {" if i == end else "{"))
            ops.append((close, after, "} "))
        for env in lists:
            own = labelled.get(env.start)
            if not env.name.startswith("enumerate") or not own or not all(own):
                continue
            ops.append((env.name_start, env.name_end, "itemize"))
            end_name = self.text.rfind("{" + env.name + "}", env.body_end, env.end)
            if end_name >= 0:
                ops.append((end_name + 1, end_name + 1 + len(env.name), "itemize"))
            optional = read_group(self.text, skip_space(self.text, env.body_start), "[")
            if optional is not None:  # the numbering style of the list it no longer is
                ops.append((env.body_start, optional[1], _emptied(self.text[env.body_start : optional[1]])))
        self.apply(ops)

    def longtable_parts(self) -> None:
        """A ``longtable`` repeats its head and foot on every page; Word gets each once."""
        ops: list[tuple[int, int, str]] = []
        code = code_view(self.text)
        moves: list[tuple[int, list[tuple[str | None, int | None]]]] = []  # line, origins of the next ones
        for env in _environments(self.text):
            if env.name not in _LONGTABLES:
                continue
            body = self.text[env.body_start : env.body_end]
            marks = [(env.body_start + at, name) for at, name in _commands(body, _LONGTABLE_PARTS)]
            if not marks:
                continue
            i = skip_space(self.text, env.body_start)
            optional = read_group(self.text, i, "[")
            spec = read_group(self.text, i if optional is None else skip_space(self.text, optional[1]))
            start = env.body_start if spec is None else spec[1]
            names = {name for _, name in marks}
            moved: list[tuple[str, int]] = []  # (text, line)
            dropped: list[tuple[int, int]] = []
            for at, name in marks:
                end = at + 1 + len(name)
                # the last foot (or the only one) ends the table; a repeated head or foot goes
                last = name == "endlastfoot" or (name == "endfoot" and "endlastfoot" not in names)
                if last:
                    part = strip_comments(self.text[start:at])
                    if _RULES.sub("", part).replace("\\\\", "").strip():
                        first = self.text.count("\n", 0, start)
                        moved += [(x.strip(), first + n) for n, x in enumerate(part.split("\n")) if x.strip()]
                elif name == "endfoot" or (name == "endhead" and "endfirsthead" in names):
                    dropped.append((start, at))
                if last or name == "endfoot" or (name == "endhead" and "endfirsthead" in names):
                    # comments only: a group here would open a row of its own before a rule
                    ops.append((start, end, _gone(self.text, start, end)))
                else:
                    ops.append((at, end, _gone(self.text, at, end)))
                following = skip_space(code, end)
                if code.startswith("[", following):  # or pandoc reads it as an option of the row end
                    ops.append((following, following, "{}"))
                start = end
            shown = self.text[env.body_start : env.body_end]
            for a, b in reversed(dropped):
                shown = shown[: a - env.body_start] + shown[b - env.body_start :]
            for a, b in dropped:
                self._report_lost_rows(a, b, shown)
            if moved:
                rest = _RULES.sub("", strip_comments(self.text[start : env.body_end])).rstrip()
                row_end = "" if not rest or re.search(r"\\\\\*?\s*(?:\[[^][]*\])?$", rest) else "\\\\ "
                if moved[0][0].startswith("["):
                    moved[0] = ("{}" + moved[0][0], moved[0][1])
                line = self.text.count("\n", 0, env.body_end) + sum(len(x) + 1 for _, x in moves)
                moves.append((line, [self.line_map[n] for _, n in moved]))
                ops.append((env.body_end, env.body_end, row_end + "%\n" + "".join(x + "\n" for x, _ in moved)))
        self.apply(ops)
        for line, origins in moves:
            self.line_map[line + 1 : line + 1 + len(origins)] = origins

    def _report_lost_rows(self, start: int, end: int, shown: str) -> None:
        """A repeated head or foot is not written twice; what stands only in it is reported."""

        def words(text: str) -> list[str]:
            text = text.replace("\\\\", " ")
            text = re.sub(r"\\(?:begin|end|label|hypertarget)\s*\{[^{}]*\}", " ", _unspanned(strip_comments(text)))
            return re.findall(r"[^\W_]+", re.sub(r"\\[A-Za-z@]+\*?", " ", _RULES.sub(" ", text)))

        known = {word.casefold() for word in words(shown)}
        for row in _nested_rows(self.text[start:end]):
            a, b = start + row[0][0], start + row[-1][1]
            text = self.text[a:b]
            own = words(text)
            if all(word.casefold() in known for word in own) or _CONTINUED.search(text):
                continue
            if "\\caption" in text and "\\caption" in shown:
                continue  # the short caption of the next pages
            self.issue(a, "text_missing", detail=" ".join(own)[:200])

    def longtable_titles(self) -> None:
        """After numbering: pandoc prints the ``*`` of ``\\caption*`` in a ``longtable`` as its title,
        and does not read ``longtable*``."""
        ops: list[tuple[int, int, str]] = []
        for env in _environments(self.text):
            if env.name not in _LONGTABLES:
                continue
            if env.name == "longtable*":
                ops.append((env.name_start, env.name_end, "longtable"))
                end_name = self.text.rfind("{" + env.name + "}", env.body_end, env.end)
                if end_name >= 0:
                    ops.append((end_name + 1, end_name + 1 + len(env.name), "longtable"))
            for at, name in _commands(self.text[env.body_start : env.body_end], frozenset({"caption"})):
                star = env.body_start + at + 1 + len(name)
                if self.text.startswith("*", star):
                    ops.append((star, star + 1, ""))
        self.apply(ops)

    def spaces(self) -> None:
        """pandoc drops ``\\quad``, ``\\hspace`` and the like outside formulas, which joins words."""
        math = _math_spans(self.text)
        definitions, defined_names = _definition_guard(self.text)
        ops: list[tuple[int, int, str]] = []
        for offset, name in self.commands(_GLUE):
            if name in defined_names or any(a <= offset < b for a, b in math + definitions):
                continue
            end = offset + 1 + len(name)
            positive = True
            if name == "hspace":
                i = skip_space(self.text, end)
                if self.text.startswith("*", i):
                    i = skip_space(self.text, i + 1)
                group = read_group(self.text, i)
                if group is None:
                    continue
                end = group[1]
                length = group[0].replace(" ", "")
                amount = re.match(r"\+?(\d*\.?\d+)", length)
                positive = bool(length) and not length.startswith("-") and not (amount and float(amount[1]) == 0)
                positive = positive or "plus" in length
            elif name == "hskip":
                found = _HSKIP.match(self.text, end)
                if found is None:
                    continue
                end = found.end()
                amount = re.match(r"\+?\s*(\d*\.?\d*)", found["amount"])
                positive = not found["amount"].startswith("-") and (amount is None or not amount[1] or float(amount[1]) > 0)
                positive = positive or "plus" in found["stretch"]
            elif name == "hphantom":
                group = read_group(self.text, skip_space(self.text, end))
                if group is None:
                    continue
                end = group[1]
                positive = bool(group[0])
            elif self.text[end : end + 2] == "{}":
                end += 2
            # TeX skips them after a command word; after an argument they print, and must when nothing else does
            while (positive or name in ("quad", "qquad", "enspace", "thinspace")) and self.text[end : end + 1] in (" ", "\t"):
                end += 1
            if not positive:
                shown = "{}"
            elif name in ("quad", "qquad") and not any(a <= offset < b for a, b in definitions):
                shown = "\u2003"
            else:
                shown = "\\ "  # also right where the macro is used in a formula
            ops.append((offset, end, shown))
        self.apply(ops)

    def text_symbols(self) -> None:
        math = _math_spans(self.text)
        definitions, defined_names = _definition_guard(self.text)
        ops: list[tuple[int, int, str]] = []
        for offset, name in self.commands(frozenset(_TEXT_SYMBOLS) | frozenset({"ding"})):
            if name in defined_names or any(a <= offset < b for a, b in math + definitions):
                continue
            end = offset + 1 + len(name)
            if name == "ding":
                group = read_group(self.text, skip_space(self.text, end))
                if group is None or group[0].strip() not in _DING_SYMBOLS:
                    continue
                end = group[1]
                symbol = _DING_SYMBOLS[group[0].strip()]
            else:
                symbol = _TEXT_SYMBOLS[name]
                end = skip_space(self.text, end, newlines=False)  # as TeX does after a command word
            ops.append((offset, end, symbol))
        self.apply(ops)

    def spans(self) -> None:
        """``\\multirow`` and ``\\multicolumn`` in the one form pandoc reads; one row end only."""
        definitions, defined_names = _definition_guard(self.text)
        ops: list[tuple[int, int, str]] = []
        for offset, name in self.commands(frozenset({"multirow", "multicolumn", "tabularnewline"}) - defined_names):
            if any(a <= offset < b for a, b in definitions):
                continue
            i = offset + 1 + len(name)
            if name == "tabularnewline":
                ops.append((offset, i, "\\\\"))
                continue
            found = _span_text(self.text, i, name)
            if found is None:
                continue
            count, opening = found
            second = "*"
            if name == "multicolumn":
                spec = read_group(self.text, skip_space(self.text, i))
                spec = None if spec is None else read_group(self.text, skip_space(self.text, spec[1]))
                second = next((ch for ch in _clean_columns(spec[0] if spec else "l") if ch in "lcr"), "l")
            pad = "%\n" * self.text.count("\n", offset, opening)
            ops.append((offset, opening, "\\" + name + "{" + count + "}{" + second + "}" + pad))
        self.apply(ops)

    def table_cells(self) -> None:
        names = _STACKED_CELLS | {"diagbox", "backslashbox", "slashbox", "tnote"}
        while True:
            math = _math_spans(self.text)
            definitions, defined_names = _definition_guard(self.text)
            ops: list[tuple[int, int, str]] = []
            for offset, name in self.commands(names - defined_names):
                if any(a <= offset < b for a, b in math + definitions):
                    continue
                i = skip_space(self.text, offset + 1 + len(name))
                if self.text.startswith("*", i):
                    i = skip_space(self.text, i + 1)
                rows = None
                if name.startswith("multirow"):
                    rows = read_group(self.text, i)
                    i = i if rows is None else rows[1]
                while (optional := _optional(self.text, i)) is not None:
                    i = optional[1]
                if name == "pbox":  # the width
                    group = read_group(self.text, skip_space(self.text, i))
                    i = i if group is None else group[1]
                group = read_group(self.text, skip_space(self.text, i))
                if group is None:
                    continue
                end = group[1]
                if name == "tnote":
                    shown = "\\textsuperscript{" + group[0] + "}"
                elif name.endswith("box") and name != "pbox":
                    parts = [group[0]]
                    while (group := read_group(self.text, end)) is not None and len(parts) < 3:
                        parts.append(group[0])
                        end = group[1]
                    shown = "{" + (" / " if name == "slashbox" else " \\textbackslash{} ").join(parts) + "}"
                else:
                    shown = "{" + _stacked_lines(_unspanned(group[0])) + "}"
                    if name.startswith("multirow"):
                        shown = "\\multirow{" + (rows[0] if rows else "1") + "}{*}" + shown
                ops.append((offset, end, _same_line_count(self.text[offset:end], shown)))
            if not ops:
                break
            self.apply(ops)

        while True:
            envs = _environments(self.text)
            _, defined_names = _definition_guard(self.text)
            outside = [e for e in envs if e.name in _TABLES]
            nested = [
                e
                for e in envs
                if e.name in _NESTED_TABLES and any(o.start < e.start and e.end <= o.body_end for o in outside)
            ]
            ops = []
            for env in nested:
                if any(env.start < other.start and other.end <= env.end for other in nested):
                    continue  # the innermost first
                i = skip_space(self.text, env.body_start)
                if env.name in ("tabular*", "tabularx"):
                    width = read_group(self.text, i)
                    if width is None:
                        continue
                    i = skip_space(self.text, width[1])
                optional = _optional(self.text, i)
                if optional is not None:
                    i = skip_space(self.text, optional[1])
                spec = read_group(self.text, i)
                if spec is None:
                    continue
                if _column_count(spec[0]) != 1:
                    self.issue(env.start, "nested_table_as_text", token=env.name)
                shown = _nested_text(self.text, env.start, spec[1], env.body_end, env.end, defined_names)
                ops.append((env.start, env.end, shown))
            if not ops:
                break
            self.apply(ops)
        self.cell_boxes()

    def cell_boxes(self) -> None:
        """A ``minipage`` or ``center`` in a cell: its ``\\\\`` would end the row of the table."""
        while True:
            envs = _environments(self.text)
            tables = [e for e in envs if e.name in _TABLES]
            boxes = [
                e
                for e in envs
                if e.name in _CELL_BOXES and any(o.start < e.start and e.end <= o.body_end for o in tables)
            ]
            code = code_view(self.text)
            ops: list[tuple[int, int, str]] = []
            for env in boxes:
                if any(env.start < other.start and other.end <= env.end for other in boxes):
                    continue
                i = env.body_start
                if _CELL_BOXES[env.name]:
                    while (optional := _optional(self.text, i)) is not None:
                        i = optional[1]
                    width = read_group(self.text, skip_space(self.text, i))
                    i = i if width is None else width[1]
                start = min(skip_space(code, i), env.body_end)
                end = start + len(code[start : env.body_end].rstrip())
                words = _stacked_lines(self.text[start:end])
                shown = (
                    _gone(self.text, env.start, i)
                    + self.text[i:start]
                    + "{"
                    + words
                    + "}"
                    + self.text[end : env.body_end]
                    + _gone(self.text, env.body_end, env.end)
                )
                ops.append((env.start, env.end, shown))
            if not ops:
                return
            self.apply(ops)

    def table_layout(self) -> None:
        envs = [env for env in _environments(self.text) if env.name in _TABLES]
        math = _math_spans(self.text)
        definitions, defined_names = _definition_guard(self.text)
        code = code_view(self.text)
        ops: list[tuple[int, int, str]] = []
        colours_reported: set[int] = set()
        for offset, name in self.commands((frozenset(_TABLE_LAYOUT) | _TABLE_COLOURS | _PLAIN_RULES) - defined_names):
            owners = [env for env in envs if env.body_start <= offset < env.body_end]
            if not owners or any(a <= offset < b for a, b in math + definitions):
                continue
            # the outermost: nested tables become text of its cells
            owner = max(owners, key=lambda env: env.body_end - env.body_start)
            end = after = offset + 1 + len(name)
            shown = ""
            if name in _PLAIN_RULES:
                optional = None if name == "hline" else _optional(self.text, end)
                if optional is not None:
                    after = optional[1]
                    ops.append((end, after, _gone(self.text, end, after)))
            else:
                optional = None if name in ("specialrule", "noalign", "cline", "hhline") else _optional(self.text, end)
                after = end if optional is None else optional[1]
                if name == "cmidrule":
                    trim = read_group(self.text, skip_space(self.text, after), "(")
                    after = after if trim is None else trim[1]
                content = ""
                for _ in range(_TABLE_LAYOUT.get(name, 1)):
                    group = read_group(self.text, skip_space(self.text, after))
                    if group is None:
                        break
                    content, after = group
                else:
                    group = ("", after)
                if group is None or (name == "noalign" and _NOALIGN_LAYOUT.fullmatch(content) is None):
                    continue
                if name in _TABLE_COLOURS:
                    for _ in range(2):
                        optional = _optional(self.text, after)
                        after = after if optional is None else optional[1]
                    if owner.start not in colours_reported:
                        self.issue(offset, "command_skipped", token="\\" + name)
                        colours_reported.add(owner.start)
                elif name not in ("cline", "cmidrule"):
                    self.counts["layout_ignored"] += 1
                if name in _DRAWN or (name == "noalign" and "\\hrule" in content):
                    shown = "\\hline "
                ops.append((offset, after, shown + _gone(self.text, offset, after)))
            following = skip_space(code, after)
            if code.startswith("[", following):  # pandoc would read it as an option of the row end or rule
                ops.append((following, following, "{}"))
        for env in envs:
            body = self.text[env.body_start : env.body_end]
            view = code_view(body)
            local_math = _covered(_math_spans(body), len(body))
            start = 0
            while (found := view.find("\\\\*", start)) >= 0:
                absolute = env.body_start + found
                if not local_math[found] and not any(a <= absolute < b for a, b in definitions):
                    ops.append((absolute + 2, absolute + 3, ""))
                start = found + 3
        self.apply(ops)

    def boxes_and_rules(self) -> None:
        ops: list[tuple[int, int, str]] = []
        boxes: list[tuple[int, int, int]] = []  # (command, opening brace, after the closing brace)
        for offset, name in self.commands(_BOXES):
            i = skip_space(self.text, offset + 1 + len(name))
            if name == "resizebox":
                first = read_group(self.text, i)
                second = read_group(self.text, skip_space(self.text, first[1])) if first else None
                content = read_group(self.text, skip_space(self.text, second[1])) if second else None
            elif name == "scalebox":
                first = read_group(self.text, i)
                i = skip_space(self.text, first[1]) if first else i
                optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
                i = skip_space(self.text, optional[1]) if optional else i
                content = read_group(self.text, i)
            elif name in ("raisebox", "rotatebox"):
                if name == "rotatebox":
                    optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
                    i = skip_space(self.text, optional[1]) if optional else i
                first = read_group(self.text, i)
                i = skip_space(self.text, first[1]) if first else i
                if name == "raisebox":
                    for _ in range(2):
                        optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
                        if optional is None:
                            break
                        i = skip_space(self.text, optional[1])
                content = read_group(self.text, i)
            else:
                if name in ("framebox", "makebox"):
                    for _ in range(2):
                        optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
                        if optional is None:
                            break
                        i = skip_space(self.text, optional[1])
                content = read_group(self.text, i)
            if content is not None:
                boxes.append((offset, content[1] - 2 - len(content[0]), content[1]))
        math = _math_spans(self.text)
        words = [(opening, end) for _, opening, end in boxes] + self.text_arguments()
        for offset, opening, end in boxes:
            # the braces stay: they keep a \bfseries inside the box. The \/ prints nothing and keeps
            # pandoc from reading the group as an argument of \centering, \noindent and the like
            formula, mathematics = _in_math(offset, math, words)
            if not mathematics:  # in a formula's text the \/ would turn the formula into TeX source
                ops.append((offset, opening, "" if formula else "\\/"))
                continue
            content = self.text[opening + 1 : end - 1]
            shifts = _shifts(content)
            stripped = content.strip()
            if (
                len(shifts) == 2
                and shifts[0][1] == 1
                and stripped.startswith("$")
                and stripped.endswith("$")
            ):
                ops.append((offset, opening + 2 + shifts[0][0], "{"))
                ops.append((opening + 1 + shifts[1][0], end, "}"))
                continue
            ops.append((offset, opening + 1, "\\text{"))
            for n, (at, width) in enumerate(shifts):
                ops.append((opening + 1 + at, opening + 1 + at + width, "}{" if n % 2 == 0 else "}\\text{"))
        for offset, name in self.commands(frozenset({"noindent", "centering", "raggedright", "raggedleft"})):
            i = skip_space(self.text, offset + 1 + len(name))
            if re.compile(r"[{[0-9.+-]").match(self.text, i) and not any(a <= offset < b for a, b in math):
                ops.append((i, i, "\\/"))  # or pandoc takes the group or number for an argument and drops it
        for offset, name in self.commands(frozenset({"paragraph", "subparagraph"})):
            i = offset + 1 + len(name)
            if i < len(self.text) and self.text[i] != "*":
                ops.append((i, i, "*"))
        for offset, name in self.commands(frozenset({"cmidrule", "cline"})):
            i = skip_space(self.text, offset + 1 + len(name))
            if name == "cmidrule":
                trim = read_group(self.text, i, "(") if i < len(self.text) and self.text[i] == "(" else None
                i = skip_space(self.text, trim[1]) if trim else i
            group = read_group(self.text, i)
            if group is not None:
                ops.append((offset, group[1], ""))
        self.apply(ops)

    def text_arguments(self) -> list[tuple[int, int]]:
        out: list[tuple[int, int]] = []
        for offset, name in _commands(self.text, _TEXT_COMMANDS):
            group = read_group(self.text, skip_space(self.text, offset + 1 + len(name)))
            if group is not None:
                out.append((group[1] - 2 - len(group[0]), group[1]))
        return out

    def columns(self) -> None:
        envs = _environments(self.text)
        ops: list[tuple[int, int, str]] = []
        for env in envs:
            if env.name not in ("tabular", "tabular*", "tabularx", "longtable", "longtable*", "array"):
                continue
            i = skip_space(self.text, env.body_start)
            if env.name in ("tabular*", "tabularx"):
                width = read_group(self.text, i)
                if width is None:
                    continue
                ops.append((i, width[1], "{0pt}"))
                i = skip_space(self.text, width[1])
            optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
            if optional is not None:
                i = skip_space(self.text, optional[1])
            group = read_group(self.text, i)
            if group is not None:
                ops.append((i, group[1], "{" + _clean_columns(group[0]) + "}"))
        self.apply(ops)

    def simplify_environments(self) -> None:
        ops: list[tuple[int, int, str]] = []
        envs = _environments(self.text)
        floats = [(e.start, e.end) for e in envs if e.name in _FLOATS]
        for env in envs:
            normalized = {"figure*": "figure", "table*": "table", "wrapfigure": "figure", "wraptable": "table"}.get(env.name)
            if normalized is not None:
                ops.append((env.name_start, env.name_end, normalized))
                end_name = self.text.rfind("{" + env.name + "}", env.body_end, env.end)
                if end_name >= 0:
                    ops.append((end_name + 1, end_name + 1 + len(env.name), normalized))
            if env.name in ("wrapfigure", "wraptable"):
                i = skip_space(self.text, env.body_start)
                optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
                i = skip_space(self.text, optional[1]) if optional else i
                end = i
                for _ in range(2):
                    group = read_group(self.text, end)
                    if group is None:
                        break
                    end = skip_space(self.text, group[1])
                    overhang = _optional(self.text, end)  # between the placement and the width
                    end = skip_space(self.text, overhang[1]) if overhang else end
                if end > env.body_start:
                    ops.append((env.body_start, end, ""))
            if env.name in _SIZED_ENVS:
                end = skip_space(self.text, env.body_start)
                while end < len(self.text) and self.text[end] == "[":
                    optional = read_group(self.text, end, "[")
                    if optional is None:
                        break
                    end = skip_space(self.text, optional[1])
                width = read_group(self.text, end)
                after = env.body_start if width is None else width[1]
                if env.name == "minipage" and any(a < env.start and env.end <= b for a, b in floats):
                    # pandoc loses the captions of side-by-side minipages: keep only the contents
                    ops.append((env.start, after, ""))
                    ops.append((env.body_end, env.end, "\\par "))
                elif width is not None and env.name.startswith("subfigure"):
                    # pandoc reads one {width}: without it, it takes the picture for the width. It does
                    # not use the value, and would report a \textwidth in it as skipped
                    ops.append((env.body_start, after, "{0pt}"))
                elif width is not None:
                    ops.append((env.body_start, after, ""))
            if env.name in ("threeparttable", "tablenotes"):
                optional = _optional(self.text, env.body_start)
                ops.append((env.start, env.body_start if optional is None else optional[1], ""))
                ops.append((env.body_end, env.end, "\\par "))
            if env.name in ("multicols", "multicols*", "adjustbox"):
                i = skip_space(self.text, env.body_start)
                end = i
                optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
                if optional is not None:
                    end = skip_space(self.text, optional[1])
                if env.name.startswith("multicols"):
                    group = read_group(self.text, end)
                    if group is not None:
                        end = group[1]
                else:
                    group = read_group(self.text, end)
                    if group is not None:
                        end = group[1]
                ops.append((env.start, end, ""))
                ops.append((env.body_end, env.end, ""))
        self.apply(ops)

    def includegraphics(self) -> None:
        ops: list[tuple[int, int, str]] = []
        allowed = {"width", "height", "scale", "keepaspectratio"}
        definitions = [d for d in _definitions(self.text) if d.command != "let"]
        for offset, name in self.commands(frozenset({"includegraphics"})):
            i = skip_space(self.text, offset + 1 + len(name))
            if i < len(self.text) and self.text[i] == "*":
                i = skip_space(self.text, i + 1)
            options: list[str] = []
            while i < len(self.text) and self.text[i] == "[":
                group = read_group(self.text, i, "[")
                if group is None:
                    break
                options.append(group[0])
                i = skip_space(self.text, group[1])
            group = read_group(self.text, i)
            if group is None:
                continue
            original = group[0].strip()
            n = len(self.figures) + 1
            file = f"fig-{n}"
            source_file, source_line = self.place(offset)
            self.figures.append(
                WordFigure(n=n, path=original, file=file, source_file=source_file, source_line=source_line)
            )
            kept: list[str] = []
            ignored: list[str] = []
            words = {d.name: d.macro.body for d in definitions if not d.macro.args and d.start < offset}
            for option in ",".join(options).split(","):
                option = option.strip()
                if not option:
                    continue
                key, _, value = (part.strip() for part in option.partition("="))
                if key in ("width", "height"):
                    for _ in range(3):  # \newcommand{\plotwidth}{0.5\linewidth}
                        value = re.sub(r"\\([A-Za-z@]+)", lambda m, w=words: w.get(m[1], m[0]), value)
                    size = _picture_size(key, value)
                    (ignored if size is None else kept).append(option if size is None else f"{key}={size}")
                else:
                    (kept if key in allowed else ignored).append(option)
            if ignored:
                self.issue(offset, "figure_option_ignored", token=original, detail=", ".join(ignored))
            opt = "[" + ",".join(kept) + "]" if kept else ""
            ops.append((offset, group[1], "\\includegraphics" + opt + "{" + file + ".png}"))
        self.apply(ops)

    def _caption_owner(self, envs: list[_Env], offset: int) -> _Env | None:
        owners = [e for e in envs if e.start < offset < e.body_end]
        owners.sort(key=lambda e: e.body_end - e.start)
        return next((e for e in owners if e.name in _FLOATS | _SUBFLOATS | _ALGORITHMS | {"longtable"}), None)

    def captions(self) -> None:
        envs = _environments(self.text)
        captions: list[tuple[int, int, int, _Env]] = []
        subs: list[tuple[int, int, int, _Env]] = []
        ops: list[tuple[int, int, str]] = []
        for offset, name in _commands(self.text, frozenset({"caption", "subcaption"})):
            owner = self._caption_owner(envs, offset)
            if owner is None or owner.name in _ALGORITHMS:  # unsupported() numbers algorithms
                continue
            i = skip_space(self.text, offset + 1 + len(name))
            optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
            after = i if optional is None else skip_space(self.text, optional[1])
            group = read_group(self.text, after)
            if group is None:
                continue
            found = (offset, after, group[1], owner)
            (subs if owner.name in _SUBFLOATS or name == "subcaption" else captions).append(found)
            # pandoc has no use for the short form of the list of figures
            if optional is not None and not owner.name.startswith("subtable") and found not in subs:
                ops.append((i, after, ""))
        by_float: dict[int, list[tuple[str, _Target]]] = {}
        numbers = {"figure": 0, "table": 0}
        longtables = [e for e in envs if e.name == "longtable"]  # each takes a number, also without a caption
        numbered: dict[int, str] = {}

        def pass_longtables(offset: int) -> None:
            while longtables and longtables[0].start < offset:
                numbers["table"] += 1
                numbered[longtables.pop(0).start] = str(numbers["table"])

        for offset, group_start, group_end, owner in captions:
            pass_longtables(offset)
            kind = "figure" if "figure" in owner.name else "table"
            title = self.text[group_start + 1 : group_end - 1]
            repeated = owner.start in by_float and owner.start in numbered
            if owner.start in numbered:
                number = numbered[owner.start]
            else:
                numbers[kind] += 1
                number = str(numbers[kind])
            self.counts["figures" if kind == "figure" else "tables"] += not repeated
            prefix = t(f"papers.word.caption.{kind}", self.language, n=number)
            target = _Target(kind, number, title)
            by_float.setdefault(owner.start, []).append((prefix, target))
            if not repeated:
                ops.append((group_start + 1, group_start + 1, prefix))
            labels = _labels(self.text, group_start, group_end) + _following_label(self.text, group_end)
            self.register(labels, target)
        pass_longtables(len(self.text))
        for env in envs:
            if env.start in numbered and env.start not in by_float:
                self.register(_labels(self.text, env.body_start, env.body_end), _Target("table", numbered[env.start], ""))
        ops += self._further_titles(envs, numbered)
        subcounts: dict[int, int] = {}
        for offset, group_start, group_end, owner in subs:
            direct = owner.name in _FLOATS  # \subcaption in a float or in one of its minipages
            parent = next(
                (e for e in envs if e.name in _FLOATS and e.start <= owner.start and owner.end <= e.end), None
            )
            if parent is None:
                continue
            subcounts[parent.start] = subcounts.get(parent.start, 0) + 1
            letter = chr(ord("a") + subcounts[parent.start] - 1)
            title = self.text[group_start + 1 : group_end - 1]
            if direct or owner.name.startswith("subtable"):
                # pandoc drops these captions: they become a paragraph where they stand
                ops.append((offset, group_end, f"\\par ({letter}) {title}\\par "))
            else:
                ops.append((group_start + 1, group_start + 1, f"({letter}) "))
            if parent.start in by_float:
                main = by_float[parent.start][0][1]
                labels = [] if direct else _labels(self.text, owner.body_start, owner.body_end)
                labels += _following_label(self.text, group_end)
                self.register(labels, _Target(main.kind, f"{main.number}({letter})", title))
        for env in envs:
            if env.name.startswith("subtable"):
                ops.append((env.start, env.body_start, ""))
                ops.append((env.body_end, env.end, "\\par "))
        # A label elsewhere in the float belongs to its (first) caption.
        for env in envs:
            if env.start in by_float:
                rest = [x for x in _labels(self.text, env.body_start, env.body_end) if x[0] not in self.targets]
                self.register(rest, by_float[env.start][0][1])
        ops += self._split_floats(envs, captions)
        self.apply(ops)

    def _further_titles(self, envs: list[_Env], numbered: dict[int, str]) -> list[tuple[int, int, str]]:
        """pandoc keeps the last caption of a ``longtable`` only: the first stays, the others become rows."""
        ops: list[tuple[int, int, str]] = []
        for env in envs:
            if env.name not in _LONGTABLES:
                continue
            i = skip_space(self.text, env.body_start)
            optional = read_group(self.text, i, "[")
            spec = read_group(self.text, i if optional is None else skip_space(self.text, optional[1]))
            columns = 1 if spec is None else max(1, _column_count(spec[0]))
            own = _commands(self.text[env.body_start : env.body_end], frozenset({"caption"}))
            for at, name in own[1:]:
                at += env.body_start
                i = skip_space(self.text, at + 1 + len(name))
                starred = self.text.startswith("*", i)
                i = skip_space(self.text, i + 1) if starred else i
                optional = read_group(self.text, i, "[")
                i = i if optional is None else skip_space(self.text, optional[1])
                if read_group(self.text, i) is None:
                    continue
                number = numbered.get(env.start)
                prefix = "" if starred or number is None else t("papers.word.caption.table", self.language, n=number)
                ops.append((at, i + 1, "\\multicolumn{" + str(columns) + "}{c}{" + prefix))
        return ops

    def _split_floats(self, envs: list[_Env], captions: list[tuple[int, int, int, _Env]]) -> list[tuple[int, int, str]]:
        """pandoc keeps one caption per float and repeats it for every table in it: give every further
        caption, and every further table, a float of its own."""
        ops: list[tuple[int, int, str]] = []
        code = code_view(self.text)
        tabulars = [e for e in envs if e.name in ("tabular", "tabular*", "tabularx", "longtable")]
        for env in envs:
            own = [c for c in captions if c[3].start == env.start and env.name in _FLOATS]
            if not own:
                continue
            name = "figure" if "figure" in env.name else "table"
            cuts: list[int] = []
            if len(own) >= 2:
                content = _commands(self.text[env.body_start : env.body_end], frozenset({"includegraphics", "begin"}))
                above = not content or own[0][0] < env.body_start + content[0][0]
                for first, second in itertools.pairwise(own):
                    if above:
                        cuts.append(second[0])
                    else:
                        label = _following_label(self.text, first[2])
                        cuts.append(label[0][2] if label else first[2])
            elif name == "table":
                # each table with what wraps it inside the float (a subtable, a center)
                units = sorted(
                    {
                        next(
                            (o.start, o.end)
                            for o in envs  # outermost first
                            if env.body_start <= o.start <= e.start and e.end <= o.end <= env.body_end
                        )
                        for e in tabulars
                        if env.body_start <= e.start and e.end <= env.body_end
                    }
                )
                if len(units) >= 2:
                    at = units[0][1] if own[0][0] < units[0][0] else units[-2][1]
                    while (closing := skip_space(self.text, at)) < len(self.text) and self.text[closing] == "}":
                        at = closing + 1
                    cuts.append(at)
            for at in cuts:
                before = code[env.body_start : at]
                if before.count("{") != before.count("}") or before.count("\\begin") != before.count("\\end"):
                    continue  # inside a group or environment: the coverage check reports a lost caption
                ops.append((at, at, f"\\end{{{name}}}\n\\begin{{{name}}}"))
        return ops

    def empty_floats(self) -> None:
        ops: list[tuple[int, int, str]] = []
        envs = _environments(self.text)
        for env in envs:
            if env.name not in ("figure", "table"):
                continue
            body = self.text[env.body_start : env.body_end]
            needed = "includegraphics" if env.name == "figure" else "tabular"
            if any(name == needed for _, name in _commands(body, frozenset({needed}))):
                continue
            if env.name == "table" and re.search(r"\\begin\s*\{(?:tabular|longtable)", code_view(body)):
                continue
            caption_ops: list[tuple[int, int, str]] = []
            captions: list[str] = []
            for offset, name in _commands(body, frozenset({"caption"})):
                owner = self._caption_owner(envs, env.body_start + offset)
                if owner is None or owner.start != env.start:
                    continue
                i = skip_space(body, offset + 1 + len(name))
                optional = read_group(body, i, "[") if i < len(body) and body[i] == "[" else None
                if optional is not None:
                    i = skip_space(body, optional[1])
                group = read_group(body, i)
                if group is not None:
                    caption_ops.append((env.body_start + offset, env.body_start + group[1], ""))
                    captions.append(group[0])
            if not captions:
                continue
            begin_end = env.body_start
            optional = read_group(self.text, begin_end, "[") if self.text.startswith("[", begin_end) else None
            if optional is not None:
                begin_end = optional[1]
            ops.append((env.start, begin_end, ""))
            ops += caption_ops
            ops.append((env.body_end, env.end, "\n\\par " + "\n\\par ".join(captions) + "\n"))
        self.apply(ops)

    def unsupported(self) -> None:
        ops: list[tuple[int, int, str]] = []
        done = 0
        algorithms = 0
        for env in _environments(self.text):
            if env.name not in _UNSUPPORTED or env.start < done:
                continue
            done = env.end
            raw = self.text[env.start : env.end]
            body = self.text[env.body_start : env.body_end]
            captions: list[str] = []
            for offset, name in _commands(body, frozenset({"caption"})):
                i = skip_space(body, offset + 1 + len(name))
                optional = read_group(body, i, "[") if i < len(body) and body[i] == "[" else None
                if optional is not None:
                    i = skip_space(body, optional[1])
                group = read_group(body, i)
                if group is not None:
                    captions.append(group[0])
            if captions and env.name in _ALGORITHMS:
                algorithms += 1
                self.register(_labels(raw), _Target("algorithm", str(algorithms), captions[0]))
                captions[0] = t("papers.word.caption.algorithm", self.language, n=algorithms) + captions[0]
            anchors = "".join(
                f"\\hypertarget{{{label}}}{{}}" for label, _, _ in _labels(raw) if label in self.targets
            )
            prefix = "\\par " + "\n\\par ".join(captions) + "\n" if captions else ""
            self.issue(env.start, "environment_as_source", detail=env.name)
            ops.append((env.start, env.start, anchors + prefix + "\n\\begin{verbatim}\n"))
            ops.append((env.end, env.end, "\n\\end{verbatim}\n"))
        self.apply(ops)

    @staticmethod
    def _rows(body: str) -> list[tuple[str, str]]:
        rows: list[tuple[str, str]] = []
        start = 0
        depth = 0
        i = 0
        while i < len(body):
            ch = body[i]
            if ch == "\\" and depth == 0 and i + 1 < len(body) and body[i + 1] == "\\":
                end = i + 2
                optional = read_group(body, end, "[") if end < len(body) and body[end] == "[" else None
                if optional is not None:
                    end = optional[1]
                rows.append((body[start:i], body[i:end]))
                start = end
                i = end
                continue
            if ch == "\\":
                if body.startswith("\\begin", i):
                    depth += 1
                elif body.startswith("\\end", i):
                    depth = max(0, depth - 1)
                i += 2
                continue
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth = max(0, depth - 1)
            i += 1
        rows.append((body[start:], ""))
        return rows

    def _row(self, row: str, *, starred: bool, extra_labels: list[tuple[str, int, int]]) -> tuple[str, str]:
        """One numbered unit of a display: ``(anchors, row)`` with tag and labels resolved."""
        tag_text: str | None = None
        silent: list[tuple[int, int, str]] = []
        for offset, _ in _commands(row, frozenset({"tag"})):
            i = skip_space(row, offset + 4)
            if i < len(row) and row[i] == "*":
                i = skip_space(row, i + 1)
            group = read_group(row, i)
            if group is not None:
                tag_text = group[0]
                silent.append((offset, group[1], ""))
        labels = _labels(row)
        silent += [(start, end, "") for _, start, end in labels]
        skip = _commands(row, frozenset({"nonumber", "notag"}))
        silent += [(offset, offset + 1 + len(name), "") for offset, name in skip]
        row = _apply(row, silent)
        number = tag_text
        if not starred and (tag_text is not None or (not skip and row.strip())):
            self.counts["equations"] += 1
            if number is None and self.group is not None:
                parent, rows = self.group
                number = parent + chr(ord("a") + rows % 26)
                self.group = (parent, rows + 1)
            elif number is None:
                self.equation_number += 1
                number = str(self.equation_number)
        if number is None:
            return "".join(f"\\hypertarget{{{label}}}{{}}" for label, _, _ in labels), row
        stripped = row.rstrip()
        row = stripped + "\\qquad\\text{(" + number + ")}" + row[len(stripped) :]
        target = _Target("equation", number, "")
        self.register(labels + extra_labels, target)
        return "".join(f"\\hypertarget{{{label}}}{{}}" for label, _, _ in labels), row

    def equations(self) -> None:
        ops: list[tuple[int, int, str]] = []
        spans = [(start, body_start, body_end, end, True) for start, body_start, body_end, end in _display_math(self.text)]
        spans += [
            (env.start, env.body_start, env.body_end, env.end, env.name.endswith("*"))
            for env in _environments(self.text)
            if env.name.removesuffix("*") in _MATH_ENVS
        ]
        groups = [e for e in _environments(self.text) if e.name == "subequations"]
        current: _Env | None = None

        def leave(group: _Env, inner: list[tuple[int, int]]) -> None:
            """Drop the wrapper; its own labels name the group's number, anchored before the rows."""
            assert self.group is not None
            own = [
                x
                for x in _labels(self.text, group.body_start, group.body_end)
                if not any(a <= x[1] < b for a, b in inner)
            ]
            self.register(own, _Target("equation", self.group[0], ""))
            anchors = "".join(f"\\hypertarget{{{label}}}{{}}" for label, _, _ in own)
            ops.extend((a, b, "") for _, a, b in own)
            ops.append((group.start, group.body_start, anchors))
            ops.append((group.body_end, group.end, ""))
            self.group = None

        inner = [(start, end) for start, _, _, end, _ in spans]
        pending = list(groups)
        for start, body_start, body_end, end, starred in sorted(spans):
            if current is not None and start >= current.end:
                leave(current, inner)
                current = None
            while current is None and pending and pending[0].start < start:
                group = pending.pop(0)
                self.equation_number += 1
                self.group = (str(self.equation_number), 0)
                if start < group.end:
                    current = group
                else:  # no display in it: LaTeX still steps the counter
                    leave(group, inner)
            body = self.text[body_start:body_end]
            if starred and not _commands(body, frozenset({"tag", "label", "nonumber", "notag"})):
                continue
            opening = self.text[start:body_start]
            single = opening.startswith(("\\begin{equation", "\\begin{multline", "\\begin{displaymath", "\\[", "$$"))
            after_labels = _following_label(self.text, end) if current is None else []
            output: list[str] = []
            anchors = ""
            for row, delimiter in [(body, "")] if single else self._rows(body):
                found, row = self._row(row, starred=starred, extra_labels=after_labels)
                anchors += found
                output.append(row + delimiter)
            ops.append((start, end, anchors + opening + "".join(output) + self.text[body_end:end]))
        if current is not None:
            leave(current, inner)
        for group in pending:
            self.equation_number += 1
            self.group = (str(self.equation_number), 0)
            leave(group, inner)
        self.apply(ops)

    def theorem_definitions(self) -> dict[str, _Theorem]:
        definitions: dict[str, _Theorem] = {}
        ops: list[tuple[int, int, str]] = []
        for offset, name in _commands(self.text, frozenset({"newtheorem"})):
            i = skip_space(self.text, offset + 1 + len(name))
            numbered = True
            if i < len(self.text) and self.text[i] == "*":
                numbered = False
                i = skip_space(self.text, i + 1)
            env = read_group(self.text, i)
            if env is None:
                continue
            i = skip_space(self.text, env[1])
            shared = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
            if shared is not None:
                i = skip_space(self.text, shared[1])
            title = read_group(self.text, i)
            if title is None:
                continue
            i = title[1]
            within = read_group(self.text, skip_space(self.text, i), "[")
            if within is not None:
                i = within[1]
            env_name = env[0].strip()
            definitions[env_name] = _Theorem(title[0], numbered, shared[0].strip() if shared else env_name)
            ops.append((offset, i, ""))
        self.apply(ops)
        return definitions

    def theorems(self) -> None:
        definitions = self.theorem_definitions()
        counters: dict[str, int] = {}
        ops: list[tuple[int, int, str]] = []
        for env in _environments(self.text):
            definition = definitions.get(env.name)
            is_proof = env.name == "proof"
            if definition is None and not is_proof:
                continue
            body_start = env.body_start
            i = skip_space(self.text, body_start)
            note = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
            if note is not None:
                body_start = note[1]
            if is_proof:
                heading = t("papers.word.proof", self.language)
                if note is not None:
                    heading += " (" + note[0] + ")"
                stop = "。" if self.language.startswith("zh") else "."
                opening, closing = "\\par \\textbf{" + heading + stop + "} ", "\\par □\\par "
            else:
                assert definition is not None
                number = ""
                if definition.numbered:
                    counters[definition.counter] = counters.get(definition.counter, 0) + 1
                    number = str(counters[definition.counter])
                heading = definition.title + (" " + number if number else "")
                if note is not None:
                    heading += " (" + note[0] + ")"
                opening, closing = "\\par \\textbf{" + heading + "} ", "\\par "
                if number:
                    own = [x for x in _labels(self.text, body_start, env.body_end) if x[0] not in self.targets]
                    target = _Target("theorem", number, note[0] if note else definition.title, definition.title)
                    self.register(own, target)
            ops.append((env.start, body_start, opening))
            ops.append((env.body_end, env.end, closing))
        self.apply(ops)

    def sections(self) -> None:
        ops: list[tuple[int, int, str]] = []
        counters = [0, 0, 0]
        appendix = False
        names = ("section", "subsection", "subsubsection")
        for offset, name in _commands(self.text, frozenset({*names, "appendix"})):
            if name == "appendix":
                appendix = True
                counters = [0, 0, 0]
                ops.append((offset, offset + 9, ""))
                continue
            level = names.index(name)
            i = skip_space(self.text, offset + 1 + len(name))
            starred = i < len(self.text) and self.text[i] == "*"
            if starred:
                i = skip_space(self.text, i + 1)
            optional = read_group(self.text, i, "[") if i < len(self.text) and self.text[i] == "[" else None
            if optional is not None:
                i = skip_space(self.text, optional[1])
            group = read_group(self.text, i)
            if group is None:
                continue
            number = ""
            if not starred:
                counters[level] += 1
                counters[level + 1 :] = [0] * (2 - level)
                parts = [str(n) for n in counters[: level + 1]]
                if appendix:
                    parts[0] = chr(ord("A") + max(counters[0], 1) - 1)
                number = ".".join(parts)
            title = group[0]
            if appendix and not starred:
                ops.append((offset + 1 + len(name), offset + 1 + len(name), "*"))
                ops.append((i + 1, i + 1, number + " "))
            if number:
                target = _Target("appendix" if appendix else "section", number, title)
                self.register(_labels(self.text, i, group[1]), target)
                self.register(_following_label(self.text, group[1]), target)
        self.apply(ops)

    def named_reference(self, target: _Target, number: str | None = None) -> str:
        number = target.number if number is None else number
        if target.kind == "theorem":
            return target.name + " " + number
        key = target.kind if target.kind in ("figure", "table", "equation", "section", "appendix", "algorithm") else "section"
        return t(f"papers.word.reference.{key}", self.prepared.toml.paper_language, n=number)

    def kind_name(self, target: _Target, command: str) -> str:
        """What ``\\namecref`` prints: the name without the number."""
        name = re.sub(r"[（(]\s*[)）]", "", self.named_reference(target, "")).strip()
        if not self.language.startswith("zh"):
            name = name.lower() if command.startswith(("namecref", "lcname")) else name
            name += "s" if command.endswith("s") else ""
        return name

    def references(self) -> None:
        ops: list[tuple[int, int, str]] = []
        math = _math_spans(self.text)
        words = self.text_arguments()
        separator = "、" if self.language.startswith("zh") else ", "
        for offset, name in _commands(self.text, _REF_COMMANDS):
            i = skip_space(self.text, offset + 1 + len(name))
            if i < len(self.text) and self.text[i] == "*":
                i = skip_space(self.text, i + 1)
            if name == "vpageref":
                for _ in range(2):
                    optional = _optional(self.text, i)
                    i = skip_space(self.text, optional[1]) if optional else i
            group = read_group(self.text, i)
            if group is None:
                continue
            end = group[1]
            keys = [group[0]]
            if name in _RANGE_REF_COMMANDS:
                second = read_group(self.text, skip_space(self.text, end))
                if second is None:
                    continue
                keys.append(second[0])
                end = second[1]
            elif name.lower().startswith(("autoref", "cref", "labelcref", "cpageref", "labelcpageref")):
                keys = group[0].split(",")
            keys = [key.strip() for key in keys]
            formula, mathematics = _in_math(offset, math, words)

            def link(label: str, shown: str, formula: bool = formula) -> str:
                return shown if formula else "\\hyperref[" + label + "]{" + shown + "}"

            targets = [self.targets.get(key) for key in keys]
            if "page" in name:
                self.issue(offset, "page_reference", key=", ".join(keys))
                shown = "??"
            elif name in _RANGE_REF_COMMANDS:
                for key, target in zip(keys, targets, strict=True):
                    if target is None:
                        self.issue(offset, "reference_unresolved", key=key)
                numbers = "–".join(
                    "??" if target is None else link(key, target.number)
                    for key, target in zip(keys, targets, strict=True)
                )
                first = targets[0]
                shown = numbers if first is None else self.named_reference(first, numbers)
            else:
                parts: list[str] = []
                for label, target in zip(keys, targets, strict=True):
                    if target is None:
                        self.issue(offset, "reference_unresolved", key=label)
                        parts.append("??")
                        continue
                    if name == "eqref" or (name == "labelcref" and target.kind == "equation"):
                        part = "(" + target.number + ")"
                    elif name == "nameref":
                        part = target.title or "??"
                    elif name in ("autoref", "cref", "Cref"):
                        part = self.named_reference(target)
                    elif "namecref" in name.lower():
                        part = self.kind_name(target, name)
                    else:
                        part = target.number
                    parts.append(link(label, part))
                shown = separator.join(parts)
            if mathematics:  # a link there would turn the whole formula into TeX source
                shown = "\\text{" + shown + "}"
            ops.append((offset, end, shown))
        self.apply(ops)
        self.anchors()

    def anchors(self) -> None:
        """A ``\\hypertarget`` for every label. In a float it goes into the caption: beside it, pandoc
        takes the anchor for a second picture and halves the real one."""
        envs = _environments(self.text)
        captions: dict[int, list[tuple[int, int, int]]] = {}  # float: (command, opening brace, end)
        for offset, _ in _commands(self.text, frozenset({"caption"})):
            owner = self._caption_owner(envs, offset)
            i = skip_space(self.text, offset + len("\\caption"))
            if self.text.startswith("*", i):
                i = skip_space(self.text, i + 1)
            optional = read_group(self.text, i, "[") if self.text.startswith("[", i) else None
            i = i if optional is None else skip_space(self.text, optional[1])
            group = read_group(self.text, i)
            if owner is not None and group is not None:
                captions.setdefault(owner.start, []).append((offset, i, group[1]))
        inside = [(a, b) for found in captions.values() for _, a, b in found]
        # a longtable takes its anchor in the caption like a float; without one it stays where it is
        floats = [
            e for e in envs if e.name in _FLOATS | _SUBFLOATS or (e.name == "longtable" and e.start in captions)
        ]
        ops: list[tuple[int, int, str]] = []
        for label, start, end in _labels(self.text):
            anchor = "\\hypertarget{" + label + "}{}"
            around = [e for e in floats if e.start < start < e.body_end]
            if not around or any(a < start < b for a, b in inside):
                ops.append((start, end, anchor))
                continue
            # a label alone on its line must not leave an empty line, which ends a paragraph
            line_start = self.text.rfind("\n", 0, start) + 1
            line_end = self.text.find("\n", end)
            alone = not (self.text[line_start:start] + self.text[end : line_end if line_end >= 0 else None]).strip()
            ops.append((start, end, "%" if alone else ""))
            around.sort(key=lambda e: e.body_end - e.start)
            found = next((captions[e.start] for e in around if e.start in captions), None)
            if found is None:
                at = around[-1].start
            else:
                at = next((c for c in reversed(found) if c[0] < start), found[0])[1] + 1
            ops.append((at, at, anchor))
        self.apply(ops)

    def run(self) -> WordSource:
        self.unprinted()
        self.inactive()
        self.macros()
        self.values_and_citations()
        self.item_labels()
        self.spans()
        self.table_layout()
        self.table_cells()
        self.boxes_and_rules()
        self.columns()
        self.longtable_parts()
        self.spaces()
        self.text_symbols()
        self.simplify_environments()
        self.includegraphics()
        self.captions()
        self.longtable_titles()
        self.empty_floats()
        self.unsupported()
        self.equations()
        self.theorems()
        self.sections()
        self.references()
        return WordSource(self.text, self.line_map, self.figures, self.issues, self.counts)


def flatten(prepared: Prepared) -> WordSource:
    """Flatten and rewrite the checked sources of ``prepared`` into pandoc's one LaTeX input."""
    cited = bool(prepared.cite.bib_keys)
    main = render_main(
        WORD_TEMPLATE,
        paper_id=prepared.paper_id,
        toml=prepared.toml,
        template_id=prepared.template.id,
        bib=prepared.bib,
        has_citations=cited,
        disclosure=prepared.disclosure,
        present=[rel for rel in prepared.sources if rel.startswith("sections/")],
        pdf_id_seed=prepared.sources_sha256,
    )
    if cited:
        bibliography = (
            "\\printbibliography\n"
            if prepared.bib.package == "biblatex"
            else f"\\bibliographystyle{{{prepared.bib.style}}}\n\\bibliography{{library}}\n"
        )
        refs = "\\section*{" + t("papers.word.references", prepared.toml.paper_language) + "}\n\\hypertarget{orange-refs}{}\n"
        main = main.replace(bibliography, refs)
    lines = _input_lines(prepared, main)
    text = "".join(line.text for line in lines)
    line_map = [(line.file, line.line) for line in lines]
    if len(line_map) != text.count("\n") + (0 if text.endswith("\n") else 1):
        # splitlines(keepends=True) has one item per source line; this is a guard for inline inputs.
        line_map = (line_map + [(None, None)] * (text.count("\n") + 1))[: text.count("\n") + 1]
    rewrite = _Rewrite(prepared, text, line_map)
    return rewrite.run()
