r"""The LaTeX text the Word passes work on, and the one place that changes it.

:func:`normalised` reads a source file once, as TeX's eyes do. A comment goes with its line end and the
indentation of the next line, so a line that holds only a comment leaves nothing behind (a blank line
after it still ends the paragraph). A control word ends before a letter outside of ASCII (``\ours在``),
which pandoc would take into its name. Verbatim text, inline code and URL arguments become one private
character each (:class:`Store`): no pass can read, split or change them, and :meth:`Store.restored`
puts them back at the very end. After that every ``\``, ``{``, ``$``, ``&`` in the text means what it
says; no scanner needs to know about comments or verbatim text.

:class:`Source` is a text that knows where each of its lines comes from. All changes go through
:meth:`Source.edit`, which looks at both ends of every replacement and keeps the neighbours apart:

* a control word never grows by a letter (``\bf`` + ``words``);
* two ``$`` never become ``$$``;
* a ``[`` or ``*`` never becomes the option of a row end, a rule, ``\item`` or ``\newline`` before it (``\\`` + ``[95\% CI]``);
* a line that an edit empties goes away: it would end the paragraph.

So a pass writes what it means and never pads its replacements.
"""

from __future__ import annotations

import re
import sys
from bisect import bisect_left
from collections.abc import Container, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from functools import lru_cache

from orange_core.papers.texscan import URL_COMMANDS, VERBATIM_ENVS, read_group, skip_space

__all__ = [
    "DIMEN", "GLUE", "PRIVATE", "Argument", "Call", "Edit", "Env", "Origin", "Source", "Store", "between", "calls", "commands", "environments", "group_end", "grows", "in_formula", "is_inside",
    "math_mask", "math_spans", "normalised", "private_items", "read_arguments", "row_end", "separators",
]  # fmt: skip

Origin = tuple[str | None, int | None]
Edit = tuple[int, int, "str | Source"]

DIMEN = r"[+-]?\s*(?:\d+(?:\.\d*)?|\.\d+)?\s*(?:pt|cm|mm|in|bp|pc|em|ex|mu|sp|fil{1,3}|\\[A-Za-z]+)(?![A-Za-z])"
GLUE = rf"{DIMEN}(?:\s*(?:plus|minus)\s*{DIMEN})*"
_FIRST_PRIVATE, _LAST_PRIVATE = 0x40000, 0xDFFFF  # planes 4 to 13, where Unicode has assigned nothing
PRIVATE = re.compile(f"[{chr(_FIRST_PRIVATE)}-{chr(_LAST_PRIVATE)}]")
_TOKEN = re.compile(r"\\(?:([A-Za-z]+)|.)|%", re.S)
_COMMAND = re.compile(r"\\(?:([A-Za-z]+)|.)", re.S)
_LAST_WORD = re.compile(r"\\[A-Za-z@]+$")
_ROW_END = re.compile(r"\\(?:\\\*?(?:\[[^][]*\])?|newline|item|hline|(?:top|mid|bottom)rule)\s*$")
_EMPTY_END = re.compile(r"(?:^|\n)[ \t]*$")
_EMPTY_START = re.compile(r"[ \t]*\n")
_MATH_ENVS = frozenset({"equation", "align", "gather", "multline", "flalign", "alignat", "eqnarray", "math", "displaymath"})
_MATH_MARK = re.compile(r"\$\$?|\\.", re.S)
_INSIDE_TOKEN = re.compile(r"\\(?P<edge>begin|end)\s*\{\s*(?P<env>[A-Za-z]+)\*?\s*\}|\\[A-Za-z@]+\*?|\\.|\$\$?|[{}\[\]]", re.S)
_SEPARATOR = re.compile(r"\\(begin|end)(?![A-Za-z])|\\\\|\\tabularnewline(?![A-Za-z])|\\.|[{}&]", re.S)
_LENGTH = re.compile(rf"\s*{DIMEN}\s*")
_INLINE_CODE = frozenset({"verb", "lstinline", "mintinline", "Verb"})
_CODE_ESCAPES = {
    "\\": "\\textbackslash{}", "{": "\\{", "}": "\\}", "$": "\\$", "&": "\\&", "#": "\\#", "_": "\\_", "%": "\\%",
    "~": "\\textasciitilde{}", "^": "\\textasciicircum{}", "'": "\\textquotesingle{}",
    "-": "-{}", "<": "<{}", ">": ">{}", '"': "\\textquotedbl{}", "`": "\\`{}", " ": "\\ ",
}  # fmt: skip


def _escaped(text: str, at: int) -> bool:
    """Whether the character at ``at`` belongs to a control symbol (an odd number of ``\\`` before it)."""
    i = at
    while i > 0 and text[i - 1] == "\\":
        i -= 1
    return (at - i) % 2 == 1


def _ends_with(pattern: re.Pattern[str], left: str) -> bool:
    found = pattern.search(left)
    return found is not None and not _escaped(left, found.start())


def grows(left: str, right: str) -> bool:
    """Whether the control word at the end of ``left`` would take letters of ``right``: for pandoc those of every script."""
    return (right[:1].isalpha() or right[:1] == "@") and _ends_with(_LAST_WORD, left[-200:])


def between(left: str, right: str) -> str:
    """What has to stand between an edit and its neighbour so that both are still read as they were."""
    if grows(left, right):
        return " "
    if right[:1] == "$" and left[-1:] == "$" and not _escaped(left, len(left) - 1):
        return "{}"
    following = right.lstrip()[:1]
    if following in ("[", "*") and following and _ends_with(_ROW_END, left):
        return "{}"
    return ""


@dataclass
class Source:
    text: str
    lines: list[Origin]  # where each line of ``text`` comes from
    store: Store
    _ends: tuple[str, list[int]] = ("", [])  # a text and its line ends

    @classmethod
    def of(cls, text: str, file: str | None, store: Store, first: int = 1) -> Source:
        count = text.count("\n") + 1
        return cls(text, [(file, first + n) if file else (None, None) for n in range(count)], store)

    def line(self, offset: int) -> int:
        if self._ends[0] is not self.text:
            self._ends = self.text, [m.start() for m in re.finditer("\n", self.text)]
        return bisect_left(self._ends[1], offset)

    def place(self, offset: int) -> Origin:
        return self.lines[self.line(offset)]

    def part(self, start: int, end: int) -> Source:
        """``text[start:end]`` with its lines: a replacement made of it keeps them."""
        return Source(self.text[start:end], self.lines[self.line(start) : self.line(end) + 1], self.store)

    def edit(self, edits: Iterable[Edit], *, comments: bool = False) -> None:
        """Replace ``text[start:end]`` for every ``(start, end, replacement)``. Of overlapping edits the
        outermost wins; an insertion goes before a replacement that starts at the same place.
        ``comments``: the edits take comments away, and TeX does read on across those."""
        text = self.text
        out, tail, lines = [], "", [self.lines[0]]
        cursor = line = 0  # in the old text

        def add(piece: str, origins: list[Origin]) -> None:
            nonlocal tail
            if not piece:
                return
            if _EMPTY_END.search(tail):  # a line comes from where its first word does
                lines[-1] = origins[0]
            out.append(piece)
            tail = (tail + piece)[-200:]
            lines.extend(origins[1:])

        def copy(end: int) -> None:
            nonlocal cursor, line
            count = text.count("\n", cursor, end)
            add(text[cursor:end], self.lines[line : line + count + 1])
            cursor, line = end, line + count

        changed = False
        ordered = sorted(edits, key=lambda e: (e[0], e[1] > e[0], -e[1]))
        for n, (start, end, new) in enumerate(ordered):
            if start < cursor or (start == end and not new) or (changed and start == cursor == end == 0 and not new):
                continue
            copy(start)
            count = text.count("\n", start, end)
            here = self.lines[line : line + count + 1]
            piece, origins = (new, here) if isinstance(new, str) else (new.text, new.lines)
            wanted = piece.count("\n") + 1
            origins = (origins + [origins[-1]] * wanted)[:wanted]
            cursor, line, changed = end, line + count, True
            if not comments:
                if piece and _EMPTY_END.search(tail) and (blank := _EMPTY_START.match(piece)) is not None:
                    piece, origins = piece[blank.end() :], origins[1:]
                add(between(tail, piece) if piece else "", here[:1])
            add(piece, origins)
            if not comments and end > start and _EMPTY_END.search(tail):
                blank = _EMPTY_START.match(text, cursor)
                if blank is not None and not (n + 1 < len(ordered) and ordered[n + 1][0] <= blank.end()):
                    cursor, line = blank.end(), line + 1
            seam = between(tail, text[cursor : cursor + 200])
            if seam and (not comments or seam == " "):
                add(seam, here[-1:])
        copy(len(text))
        self.text, self.lines = "".join(out), lines


@dataclass
class _Item:
    kind: str  # "code", "url", "verbatim", "literal" (such a character of the author's), "definition", "source", and marks for the passes: "group", "counted", "xspace", "list of", "condition"
    source: Source  # as it was written
    words: str = ""  # of inline code; the options of a listing as they are written; "begin" or "end" of a group; "if", "else" or "fi" of a condition; the environment that begins the next list


@dataclass
class Store:
    """What stands behind the private characters."""

    items: list[_Item] = field(default_factory=list)

    def put(self, kind: str, source: Source, words: str = "") -> str:
        self.items.append(_Item(kind, source, words))
        if len(self.items) >= _LAST_PRIVATE - _FIRST_PRIVATE:  # the last two are those of the macros
            raise ValueError("a paper with more marks than there are characters for them")
        return chr(_FIRST_PRIVATE + len(self.items) - 1)

    def mark(self, kind: str, words: str = "") -> str:
        """A character that stands for nothing the author wrote."""
        return self.put(kind, Source("", [(None, None)], self), words)

    def item(self, char: str) -> _Item:
        return self.items[ord(char) - _FIRST_PRIVATE]

    def written(self, text: str) -> str:
        """``text`` as the author wrote it (for messages and for what is shown as source)."""

        def back(found: re.Match[str]) -> str:
            item = self.item(found[0])
            return item.source.text if item.kind == "literal" else self.written(item.source.text)

        return PRIVATE.sub(back, text)

    def opened(self, text: str) -> str:
        """The body ``text`` of a macro, with inline code and addresses that hold an argument as text again."""

        def shown(found: re.Match[str]) -> str:
            item = self.item(found[0])
            return item.source.text if item.kind in ("code", "url") and re.search("#[1-9]", item.source.text) else found[0]

        return PRIVATE.sub(shown, text)

    def restored(self, source: Source) -> Source:
        """``source`` with everything put back in the form pandoc reads."""
        out = Source(source.text, source.lines, self)
        edits: list[Edit] = []
        for found in PRIVATE.finditer(source.text):
            item = self.item(found[0])
            if item.kind == "condition":  # in a copy of a text, as the title of a theorem: both branches print
                edits.append((found.start(), found.end(), ""))
            elif item.kind == "code":
                edits.append((found.start(), found.end(), _code(self.written(item.words))))
            elif item.kind == "url":  # a bare % in a table cell would end the table
                edits.append((found.start(), found.end(), re.sub(r"(?<!\\)%", r"\\%", self.written(item.source.text))))
            else:
                written = Source(self.written(found[0]), item.source.lines, self)
                edits.append((found.start(), found.end(), written))
        out.edit(edits, comments=True)
        return out


def _code(words: str) -> str:
    r"""Inline code for pandoc. A ``%`` in ``\verb`` makes it print the rest of a table row twice."""
    mark = None if "%" in words else next((ch for ch in "|!+/;:=~^@\"'?" if ch not in words), None)
    if mark is not None:
        return "\\verb" + mark + words + mark
    return "\\texttt{" + "".join(_CODE_ESCAPES.get(ch, ch) for ch in words) + "}"


def _inline_code(text: str, name: str, i: int) -> tuple[str, int] | None:
    """``(words, end)`` of the inline code command ``name`` whose arguments start at ``i``."""
    if text.startswith("*", i):
        i += 1
    if name != "verb":
        i = skip_space(text, i, newlines=False)
        optional = read_group(text, i, "[")
        i = i if optional is None else skip_space(text, optional[1], newlines=False)
        if name == "mintinline":
            language = read_group(text, i)
            if language is None:
                return None
            i = language[1]
        group = read_group(text, i)
        if group is not None:
            return None if "\n" in group[0] else group
    if i >= len(text) or text[i].isspace() or text[i] == "}":
        return None
    line = text[i + 1 : text.find("\n", i) if "\n" in text[i:] else len(text)]
    words, close, _ = line.partition(text[i])  # without its end it stops with the line, as in LaTeX
    return words, i + 1 + len(words) + len(close)


def normalised(text: str, file: str | None, store: Store, *, origins: list[Origin] | None = None) -> Source:
    """``text`` without comments, its verbatim text, inline code and URLs behind private characters."""
    source = Source.of(text.replace("\r\n", "\n").replace("\r", "\n"), file, store)
    if origins is not None:
        source.lines = origins
    else:
        source.edit([(m.start(), m.end(), store.put("literal", source.part(m.start(), m.end()))) for m in PRIVATE.finditer(source.text)])
    text = source.text
    edits: list[Edit] = []
    comments: list[Edit] = []
    i = 0
    code_start = code_end = len(text)  # of the listing whose options are being read
    while (found := _TOKEN.search(text, i)) is not None:
        if found.start() >= code_start:
            i, code_start = code_end, len(text)
            continue
        i = found.end()
        name = found[1]
        if name and name not in _INLINE_CODE and text[i : i + 1].isalpha():
            edits.append((i, i, " "))
        if found[0] == "%":
            line_end = text.find("\n", i)
            line_end = len(text) if line_end < 0 else line_end
            i = skip_space(text, line_end + 1, newlines=False) if line_end < len(text) else line_end
            before = text[text.rfind("\n", 0, found.start()) + 1 : found.start()]
            if text[i : i + 1] in ("\n", "") or (before.strip() and before[-1] in " \t"):
                i = line_end  # a blank line follows: it stays; or a space stands before: the same as a line end
            comments.append((found.start(), i, ""))
        elif name in _INLINE_CODE:
            code = _inline_code(text, name, i)
            if code is not None:
                edits.append((found.start(), code[1], store.put("code", source.part(found.start(), code[1]), code[0])))
                i = code[1]
        elif name in URL_COMMANDS:
            at = skip_space(text, i)
            if name == "href" and (optional := read_group(text, at, "[")) is not None:
                at = skip_space(text, optional[1])
            url = read_group(text, at)
            if url is None and name in ("url", "nolinkurl", "path") and text[at : at + 1] in tuple("|!+=/\"'"):
                close = text.find(text[at], at + 1)
                url = None if close < 0 else (text[at + 1 : close], close + 1)
            # a macro in an address without a %: read again after the expansion
            later = r"|\\[A-Za-z]" if origins is None and url is not None and "%" not in url[0] else ""
            if url is not None and url[0] and re.search("^" + PRIVATE.pattern + "$" + later, url[0]) is None:
                edits.append((at, url[1], "{" + store.put("url", source.part(at + 1, url[1] - 1)) + "}"))
                i = url[1]
        elif name == "begin":
            env = read_group(text, skip_space(text, i))
            if env is not None and env[0].strip() in VERBATIM_ENVS:
                start, words = env[1], ""
                if env[0].strip() == "lstlisting" and (options := read_group(text, skip_space(text, start, newlines=False), "[")) is not None:
                    start, words = options[1], text[start : options[1]]  # LaTeX reads them like any text: a caption can hold macros and citations
                end = re.compile(r"\\end\s*\{" + re.escape(env[0].strip()) + r"\}").search(text, start)
                stop = len(text) if end is None else end.start()
                if stop > start and PRIVATE.fullmatch(text, start, stop) is None:
                    edits.append((start, stop, store.put("verbatim", source.part(start, stop), words)))
                i, code_start, code_end = env[1], start, len(text) if end is None else end.end()
    source.edit(edits + comments, comments=True)
    return source


# ---- reading


def private_items(source: Source, *kinds: str) -> Iterator[tuple[int, Source]]:
    """``(offset, what it stands for)`` of the private characters of ``kinds`` in ``source``."""
    for found in PRIVATE.finditer(source.text):
        item = source.store.item(found[0])
        if item.kind in kinds:
            yield found.start(), item.source


def commands(text: str, names: Container[str], start: int = 0, end: int = sys.maxsize) -> Iterator[tuple[int, str]]:
    r"""``(offset, name)`` of every command of ``names``, words (``hspace``) and symbols (``;``)."""
    for found in _COMMAND.finditer(text, start, end):
        name = found[1] or found[0][1]
        if name in names:
            yield found.start(), name


@dataclass(frozen=True)
class Argument:
    start: int  # with its delimiters
    end: int
    text: str


def read_arguments(text: str, i: int, shape: str) -> tuple[list[Argument | None], int] | None:
    r"""The arguments at ``i``: ``*`` a star, ``o`` ``[..]``, ``p`` ``(..)`` (all three may be missing), ``m`` ``{..}``
    and ``a`` ``{..}`` or a digit or star without braces (which may not: ``None``). The second item is where they end."""
    out: list[Argument | None] = []
    end = i
    for kind in shape:
        at = skip_space(text, end)
        if kind == "*":
            found = ("*", at + 1) if text.startswith("*", at) else None
        elif kind == "a" and text[at : at + 1] in tuple("*=0123456789"):
            found = text[at], at + 1
        else:
            found = read_group(text, at, {"o": "[", "p": "("}.get(kind, "{"))
        if found is None:
            if kind in "ma":
                return None
            out.append(None)
            continue
        out.append(Argument(at, found[1], found[0]))
        end = found[1]
    return out, end


@dataclass(frozen=True)
class Call:
    """A command with its arguments; ``args`` has one item for each letter of its shape."""

    start: int
    name: str
    args: list
    end: int


def calls(text: str, shapes: Mapping[str, str], start: int = 0, end: int = sys.maxsize) -> Iterator[Call]:
    r"""The commands of ``shapes`` (name -> shape of :func:`read_arguments`) that have all their arguments."""
    for offset, name in commands(text, shapes, start, end):
        found = read_arguments(text, offset + 1 + len(name), shapes[name])
        if found is not None:
            yield Call(offset, name, *found)


def group_end(text: str, i: int, end: int) -> int:
    """Where the group around ``i`` ends: at its ``}``, or at ``end`` when it has none before that."""
    depth = 0
    for found in re.compile(r"\\.|[{}]", re.S).finditer(text, i, end):
        depth += {"{": 1, "}": -1}.get(found[0], 0)
        if depth < 0:
            return found.start()
    return end


@dataclass(frozen=True)
class Env:
    name: str
    start: int
    body_start: int
    body_end: int
    end: int

    def holds(self, offset: int) -> bool:
        return self.start < offset < self.body_end


def environments(text: str, wanted: Container[str] | None = None) -> list[Env]:
    """The environments of ``text`` (those ``wanted``), outer ones before the inner ones."""
    stack: list[tuple[str, int, int]] = []
    out: list[Env] = []
    for call in calls(text, {"begin": "m", "end": "m"}):
        env = call.args[0].text.strip()
        if call.name == "begin":
            stack.append((env, call.start, call.end))
            continue
        found = next((n for n in range(len(stack) - 1, -1, -1) if stack[n][0] == env), None)
        if found is not None:
            out.append(Env(env, *stack[found][1:], call.start, call.end))
            del stack[found:]
    return sorted((e for e in out if wanted is None or e.name in wanted), key=lambda e: (e.start, -e.end))


@lru_cache(maxsize=4)  # one pass after the other asks for the same text
def math_spans(text: str) -> tuple[tuple[int, int, int, int], ...]:
    r"""``(start, body start, body end, end)`` of every formula, also of those in the ``\text`` of another one."""
    spans = [(e.start, e.body_start, e.body_end, e.end) for e in environments(text) if e.name.removesuffix("*") in _MATH_ENVS]

    def closer(i: int, end: int, mark: str) -> int | None:
        depth = 0
        while i < end:
            if depth <= 0 and text.startswith(mark, i):
                return i
            if text[i] == "\\":
                i += 2
                continue
            if text[i] == "\n" and mark in ("$", "\\)") and _EMPTY_START.match(text, i + 1):
                return None  # a paragraph end: the dollar was a mistake
            depth += {"{": 1, "}": -1}.get(text[i], 0)
            i += 1
        return None

    def scan(i: int, end: int) -> None:
        while (found := _MATH_MARK.search(text, i, end)) is not None:
            start, i = found.span()
            mark = {"\\[": "\\]", "\\(": "\\)"}.get(found[0], found[0])
            if mark[0] == "\\" and mark == found[0]:
                continue
            stop = closer(i, end, mark)
            if stop is not None:
                spans.append((start, i, stop, stop + len(mark)))
                scan(i, stop)
                i = stop + len(mark)

    scan(0, len(text))
    return tuple(spans)


def math_mask(text: str) -> bytearray:
    """One byte for each character: whether it belongs to a formula."""
    out = bytearray(len(text))
    for _, start, end, _ in math_spans(text):
        out[start:end] = b"\1" * (end - start)
    return out


def is_inside(before: str) -> bool:
    r"""Whether a formula or the ``[..]`` of a command is open at the end of ``before``, a paragraph."""
    formulas: list[tuple[str, str]] = []  # those that are open, one in the \text of the other: how each began, and what was open there
    open_, after = "", 0  # "[", "{" for a group that is an argument and "(" for another one; where the last command with its arguments ends
    for found in _INSIDE_TOKEN.finditer(before):
        token, env = found[0], found["env"]
        follows = after > 0 and not before[after : found.start()].strip(" \t")
        if env or token[0] == "$" or token in ("\\(", "\\)", "\\[", "\\]"):
            formula, around = formulas[-1] if formulas else ("", "")
            if formula == "" or len(open_.replace("[", "")) > len(around.replace("[", "")):
                if env is None or (env in _MATH_ENVS and found["edge"] == "begin"):
                    formulas.append((env or token, open_))
            elif token == {"\\(": "\\)", "\\[": "\\]"}.get(formula, formula) or (env == formula and found["edge"] == "end"):
                formulas.pop()
                open_ = around  # [0,1) in it opened nothing
            after = found.end() if env else 0
        elif token == "{" or (token == "[" and follows):
            open_ += token if follows else "("
        elif token == "}" and (at := max(open_.rfind("{"), open_.rfind("("))) >= 0:
            open_, after = open_[:at], found.end() if open_[at] == "{" else 0
        elif token == "]" and open_[-1:] == "[":
            open_, after = open_[:-1], found.end()
        elif token[1:2].isalpha():
            after = found.end()
    return bool(formulas) or "[" in open_


def in_formula(box: str) -> str:
    r"""The content of a box (``\mbox``, ``\multirow``) as a part of a formula: its words as ``\text{..}``, its own formulas beside them."""
    shifts, depth = [], 0
    for found in re.finditer(r"\\.|[{}$]", box, re.S):
        depth += {"{": 1, "}": -1}.get(found[0], 0)
        if found[0] in ("$", "\\(", "\\)") and depth == 0:
            shifts.append(found.span())
    words = box.strip()
    if len(shifts) == 2 and words[0] == words[-1] == "$":  # only the formula
        return "{" + words[1:-1] + "}"
    new, last = "\\text{", 0
    for n, (at, end) in enumerate(shifts):
        new += box[last:at] + ("}{" if n % 2 == 0 else "}\\text{")
        last = end
    return new + box[last:] + "}"


def row_end(text: str, i: int) -> int:
    r"""The end of the ``\\`` before ``i`` with its star and its length."""
    end = i + 1 if text.startswith("*", i) else i
    at = skip_space(text, end)
    optional = read_group(text, at, "[")
    return optional[1] if optional is not None and (at == end or _LENGTH.fullmatch(optional[0])) else end


def separators(text: str, *, groups: bool = False) -> list[tuple[int, int, str]]:
    r"""``(start, end, "&" or "\\")`` of the cell and row ends outside of formulas, environments and groups
    (``groups``: also of those in groups)."""
    math = math_mask(text)
    out: list[tuple[int, int, str]] = []
    braces = depth = i = 0
    while (found := _SEPARATOR.search(text, i)) is not None:
        start, i = found.span()
        if found[0] in "{}":
            braces = max(0, braces + (1 if found[0] == "{" else -1))
        elif found[1]:
            depth = max(0, depth + (1 if found[1] == "begin" else -1))
        elif found[0] in ("&", "\\\\", "\\tabularnewline") and (groups or not braces) and not depth and not math[start]:
            i = i if found[0] == "&" else row_end(text, i)
            out.append((start, i, "&" if found[0] == "&" else "\\\\"))
    return out
