"""Small TeX source helpers shared by the sanitizer, ``lint-numbers`` and the citation gate.

These are *scanners*, not a TeX implementation: they assume standard LaTeX catcodes in the document
body, which the sanitizer enforces for section text (``\\catcode``, ``^^`` notation, ``\\csname``,
``\\makeatletter`` … are refused), so the token boundaries seen here are the ones TeX sees:

* :func:`control_words` yields ``(offset, name)`` of every control word. In section text ``@`` is not
  a letter (``\\gdef@x`` is ``\\gdef`` followed by ``@x``), so names are letters only; templates and
  packages read with ``@`` as a letter (``at_letter=True``).
* :func:`regions` finds what TeX does *not* read as ordinary code: comments (an unescaped ``%`` to the
  end of its line), verbatim text (``\\verb<d>…<d>``, the bodies of ``verbatim``, ``lstlisting``,
  ``minted``, ``comment`` …) and URL arguments (``\\url{…}``, the first argument of ``\\href`` …), in
  which ``%`` is an ordinary character and not a comment.
* :func:`strip_comments` blanks the comments only (verbatim text and URLs keep their ``%``);
  :func:`code_view` blanks comments, verbatim text and URL arguments. Both keep offsets, lines and
  columns intact (blanks are spaces, line breaks stay).
* :class:`LineIndex` maps offsets to 1-based ``(line, column)``;
* :func:`environments` lists the environments with their lines (a display ``\\[ … \\]`` is one too);
* :func:`read_group` / :func:`skip_space` read balanced ``{…}`` / ``[…]`` arguments.

Where the scanner and TeX could disagree (``\\verb`` inside another command's argument, a verbatim
environment that never ends), the scanner errs towards treating text as code. The sanitizer also
scans the raw text, comments and verbatim included, for everything security relevant.
"""

from __future__ import annotations

import bisect
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

__all__ = [
    "CONTROL_WORD_RE",
    "URL_COMMANDS",
    "VERBATIM_ENVS",
    "Environment",
    "LineIndex",
    "Region",
    "code_view",
    "control_symbols",
    "control_words",
    "environments",
    "group_end",
    "printed_text",
    "read_group",
    "regions",
    "skip_space",
    "strip_comments",
]

#: ``\name`` with ``@`` as a letter (templates and packages; ``\@input`` is one name there).
CONTROL_WORD_RE = re.compile(r"\\([A-Za-z@]+)")
#: Environments whose body TeX reads verbatim (``%`` and ``\`` are ordinary characters there).
VERBATIM_ENVS = frozenset(
    {"verbatim", "verbatim*", "Verbatim", "Verbatim*", "BVerbatim", "LVerbatim", "lstlisting", "minted",
     "comment"}
)  # fmt: skip
#: Commands whose (first) braced argument is a URL, read with ``%`` as an ordinary character.
URL_COMMANDS = frozenset({"url", "nolinkurl", "path", "href", "hyperref", "hyperimage", "hyperbaseurl"})
#: ``url.sty`` commands that also accept a non-brace delimiter (``\path|…|``, ``\url +…+``).
_DELIMITED_URL_COMMANDS = frozenset({"url", "nolinkurl", "path"})
_PRINTED_URL_COMMANDS = frozenset({"url", "nolinkurl", "path"})
_TIKZ_ENVS = frozenset({"tikzpicture", "tikzpicture*"})
_SINGLE_REF_COMMANDS = frozenset(
    {
        "ref", "eqref", "pageref", "autoref", "cref", "Cref", "cpageref", "Cpageref", "nameref",
        "vref", "vpageref", "labelcref", "labelcpageref", "namecref", "nameCref", "lcnamecref",
        "namecrefs", "nameCrefs",
    }
)  # fmt: skip
_RANGE_REF_COMMANDS = frozenset({"crefrange", "Crefrange", "cpagerefrange", "Cpagerefrange"})
_PATH_ONE_ARG_COMMANDS = frozenset(
    {"input", "include", "subfile", "verbatiminput", "InputIfFileExists", "IfFileExists"}
)
_PATH_OPT_ARG_COMMANDS = frozenset({"lstinputlisting", "includepdf"})
_PATH_TWO_ARG_COMMANDS = frozenset({"import", "subimport", "includefrom", "subincludefrom"})
_CITE_CMD_RE = re.compile(
    r"^(?:[cpftsa]|paren|foot|text|smart|super|auto|full|footfull|no|vol|pvol|fvol|ftvol|svol|tvol|"
    r"avol|note|pnote|fnote)?cite[a-z]*$",
    re.IGNORECASE,
)
_END_RE: dict[str, re.Pattern[str]] = {}


def _is_letter(ch: str, at_letter: bool) -> bool:
    return ch.isascii() and (ch.isalpha() or (at_letter and ch == "@"))


def control_words(text: str, *, at_letter: bool = False) -> Iterator[tuple[int, str]]:
    """``(offset, name)`` of every control word (``\\name``). Control symbols (``\\\\``, ``\\%``,
    ``\\@``) are skipped, so ``\\\\input`` is a line break followed by the letters ``input``.
    ``at_letter``: whether ``@`` is a letter (templates and packages, not section text)."""
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "\\":
            i += 1
            continue
        j = i + 1
        while j < n and _is_letter(text[j], at_letter):
            j += 1
        if j == i + 1:
            i += 2  # control symbol
            continue
        yield i, text[i + 1 : j]
        i = j


def control_symbols(text: str) -> Iterator[tuple[int, str]]:
    """``(offset, char)`` of every control symbol (``\\`` followed by one non-letter)."""
    i = 0
    n = len(text)
    while i < n:
        if text[i] != "\\":
            i += 1
            continue
        if i + 1 >= n:
            return
        nxt = text[i + 1]
        if _is_letter(nxt, False):
            j = i + 1
            while j < n and _is_letter(text[j], False):
                j += 1
            i = j
            continue
        yield i, nxt
        i += 2


@dataclass(frozen=True)
class Region:
    """``text[start:end]`` is a comment, verbatim text or a URL argument."""

    start: int
    end: int
    kind: Literal["comment", "verbatim", "url"]
    command: str | None = None


def _is_tikz_group(text: str, i: int, opener: str) -> bool:
    """Whether ``[…]`` or ``(…)`` at ``i`` after ``\\path`` closes cleanly before any unbraced
    repetition of ``opener`` (TikZ options ``\\path[draw]`` or coordinates ``\\path (0,0)`` rather
    than ``url.sty``'s ``\\path[a/b[``)."""
    closer = _CLOSE[opener]
    j = i + 1
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            end = group_end(text, j)
            if end is None:
                return False
            j = end
            continue
        if ch == closer:
            return True
        if ch in ("}", opener):
            return False
        if ch == "\n":
            # do not cross a blank line when looking for a TikZ option/coordinate closer
            m = j + 1
            while m < n and text[m] in " \t\r":
                m += 1
            if m < n and text[m] == "\n":
                return False
        j += 1
    return False


def _end_re(env: str) -> re.Pattern[str]:
    pattern = _END_RE.get(env)
    if pattern is None:
        # lenient on spaces (TeX is strict): the region may only end earlier than TeX's, never later
        pattern = re.compile(r"\\end\s*\{" + re.escape(env) + r"\}")
        _END_RE[env] = pattern
    return pattern


def regions(text: str) -> list[Region]:
    """Comments, verbatim text and URL arguments of ``text``, in order (see the module docstring)."""
    out: list[Region] = []
    n = len(text)
    i = 0
    line_end = tikz_depth = 0
    while i < n:
        ch = text[i]
        if ch == "%":
            end = text.find("\n", i)
            end = n if end < 0 else end
            if end > i and text[end - 1] == "\r":
                end -= 1
            out.append(Region(i, end, "comment"))
            i = end
            continue
        if ch != "\\":
            i += 1
            continue
        j = i + 1
        while j < n and _is_letter(text[j], False):
            j += 1
        if j == i + 1:
            i += 2  # control symbol: \% is a percent sign, \\ a line break
            continue
        name = text[i + 1 : j]
        if name == "verb":
            k = j + 1 if j < n and text[j] == "*" else j
            if k < n and text[k] not in "\r\n":
                delim = text[k]
                if line_end <= k:
                    newline = text.find("\n", k + 1)
                    line_end = newline if newline >= 0 else n
                close = text.find(delim, k + 1, line_end)
                if close >= 0:
                    out.append(Region(k + 1, close, "verbatim"))
                    i = close + 1
                    continue
            i = j  # an unclosed \verb is a TeX error; read on as code
            continue
        if name in URL_COMMANDS:
            if name == "path" and tikz_depth > 0:
                i = j
                continue
            k = skip_space(text, j)
            if name == "href" and (end := group_end(text, k, "[")) is not None:
                k = skip_space(text, end)
            if k < n and text[k] == "{":
                end = group_end(text, k)
                if end is not None:
                    out.append(Region(k + 1, end - 1, "url", name))
                    i = end
                    continue
            elif name in _DELIMITED_URL_COMMANDS and k < n and text[k] != "}":
                delim = text[k]
                if not (name == "path" and delim in ("[", "(") and _is_tikz_group(text, k, delim)):
                    close = text.find(delim, k + 1)
                    if close >= 0:
                        out.append(Region(k + 1, close, "url", name))
                        i = close + 1
                        continue
            i = j
            continue
        if name == "begin":
            k = skip_space(text, j)
            end = group_end(text, k)
            if end is not None and end - k < _NEAR:
                env = text[k + 1 : end - 1].strip()
                if env in VERBATIM_ENVS:
                    m = _end_re(env).search(text, end)
                    stop = m.start() if m else n
                    out.append(Region(end, stop, "verbatim"))
                    i = m.end() if m else n
                    continue
                if env in _TIKZ_ENVS:
                    tikz_depth += 1
                    i = end
                    continue
        if name == "end":
            k = skip_space(text, j)
            end = group_end(text, k)
            if end is not None and end - k < _NEAR and text[k + 1 : end - 1].strip() in _TIKZ_ENVS:
                tikz_depth = max(0, tikz_depth - 1)
                i = end
                continue
        i = j
    return out


def _blank(text: str, spans: list[Region]) -> str:
    if not spans:
        return text
    chars = list(text)
    for r in spans:
        for k in range(r.start, r.end):
            if chars[k] not in "\r\n":
                chars[k] = " "
    return "".join(chars)


def strip_comments(text: str) -> str:
    """``text`` with every comment replaced by spaces (same length, same line breaks).

    A ``%`` starts a comment unless it is escaped (``\\%`` is a percent sign, ``\\\\%`` is a line
    break followed by a comment) or stands in verbatim text or a URL argument (``\\verb|%|``,
    ``\\url{http://x/%20}``)."""
    return _blank(text, [r for r in regions(text) if r.kind == "comment"])


def code_view(text: str) -> str:
    """``text`` with comments, verbatim text and URL arguments replaced by spaces: what TeX reads as
    commands and prose (same length, same line breaks)."""
    return _blank(text, regions(text))


def _blank_spans(text: str, spans: list[tuple[int, int]]) -> str:
    if not spans:
        return text
    chars = list(text)
    for start, end in spans:
        for k in range(start, end):
            if chars[k] not in "\r\n":
                chars[k] = " "
    return "".join(chars)


def printed_text(text: str) -> str:
    """``text`` with comments and non-printed command arguments replaced by spaces (same length,
    same line breaks): URL targets of ``\\href`` / ``\\hyperref`` / ``\\hyperimage`` /
    ``\\hyperbaseurl``, keys of ``\\label`` and ``\\ref``-like commands, citation keys of ``\\cite``
    variants (keeping printed pre-/post-notes), and paths of ``\\includegraphics`` / ``\\input``-like
    commands. Verbatim text and printed URL commands (``\\url``, ``\\nolinkurl``, ``\\path``) stay."""
    regs = regions(text)
    spans: list[tuple[int, int]] = [
        (r.start, r.end)
        for r in regs
        if r.kind == "comment" or (r.kind == "url" and r.command not in _PRINTED_URL_COMMANDS)
    ]
    no_comments = _blank(text, [r for r in regs if r.kind == "comment"])
    code = _blank(text, regs)
    n = len(no_comments)

    def blank_group(i: int, opener: str = "{") -> int | None:
        g = read_group(no_comments, i, opener)
        if g is None:
            return None
        spans.append((i + 1, g[1] - 1))
        return g[1]

    def skip_star(i: int) -> int:
        i = skip_space(no_comments, i)
        return skip_space(no_comments, i + 1) if i < n and no_comments[i] == "*" else i

    for offset, name in control_words(text):
        if code[offset] != "\\":
            continue  # inside a comment, verbatim text or URL argument
        i = skip_space(no_comments, offset + 1 + len(name))
        if name == "href":
            if i < n and no_comments[i] == "[":
                end = blank_group(i, "[")
                if end is not None:
                    i = skip_space(no_comments, end)
            blank_group(i)
        elif name == "hyperref":
            if i < n and no_comments[i] == "[":
                blank_group(i, "[")
            elif i < n and no_comments[i] == "{":
                # \hyperref{url}{category}{name}{text}: first 3 args are non-printed, 4th is printed
                for _ in range(3):
                    end = blank_group(i)
                    if end is None:
                        break
                    i = skip_space(no_comments, end)
        elif name == "label":
            if i < n and no_comments[i] == "[":
                end = blank_group(i, "[")
                if end is not None:
                    i = skip_space(no_comments, end)
            blank_group(i)
        elif name in _SINGLE_REF_COMMANDS:
            i = skip_star(i)
            if name == "vpageref":
                for _ in range(2):
                    opt = read_group(no_comments, i, "[")
                    if opt is None:
                        break
                    i = skip_space(no_comments, opt[1])
            blank_group(i)
        elif name in _RANGE_REF_COMMANDS:
            i = skip_star(i)
            end = blank_group(i)
            if end is not None:
                blank_group(skip_space(no_comments, end))
        elif name == "includegraphics":
            i = skip_star(i)
            for _ in range(2):
                if i < n and no_comments[i] == "[":
                    end = blank_group(i, "[")
                    if end is None:
                        break
                    i = skip_space(no_comments, end)
            blank_group(i)
        elif name in _PATH_ONE_ARG_COMMANDS:
            blank_group(skip_star(i))
        elif name in _PATH_OPT_ARG_COMMANDS:
            i = skip_star(i)
            if i < n and no_comments[i] == "[":
                end = blank_group(i, "[")
                if end is not None:
                    i = skip_space(no_comments, end)
            blank_group(i)
        elif name in _PATH_TWO_ARG_COMMANDS:
            i = skip_star(i)
            end = blank_group(i)
            if end is not None:
                blank_group(skip_space(no_comments, end))
        elif _CITE_CMD_RE.match(name) and name.casefold() != "citetext":
            folded = name.casefold()
            i = skip_star(i)
            is_vol = folded.endswith(("volcite", "volcites"))
            is_multi = folded.endswith(("cites", "footcitetexts"))
            if is_multi:
                for _ in range(2):
                    paren = read_group(no_comments, i, "(")
                    if paren is None:
                        break
                    i = skip_space(no_comments, paren[1])
            while True:
                if is_vol:
                    opt = read_group(no_comments, i, "[")
                    if opt is not None:
                        i = skip_space(no_comments, opt[1])
                    vol = read_group(no_comments, i, "{")
                    if vol is None:
                        break
                    i = skip_space(no_comments, vol[1])
                    page = read_group(no_comments, i, "[")
                    if page is not None:
                        i = skip_space(no_comments, page[1])
                    end = blank_group(i)
                else:
                    for _ in range(2):
                        opt = read_group(no_comments, i, "[")
                        if opt is None:
                            break
                        i = skip_space(no_comments, opt[1])
                    end = blank_group(i)
                if end is None:
                    break
                i = skip_space(no_comments, end)
                if not is_multi:
                    if folded in ("citefield", "citelist", "citename"):
                        opt = read_group(no_comments, i, "[")
                        if opt is not None:
                            i = skip_space(no_comments, opt[1])
                        blank_group(i)
                    break
                if i >= n or no_comments[i] not in "[{":
                    break
    return _blank_spans(text, spans)


@dataclass
class LineIndex:
    """Offset → 1-based (line, column)."""

    starts: list[int]

    @classmethod
    def of(cls, text: str) -> LineIndex:
        starts = [0]
        for i, ch in enumerate(text):
            if ch == "\n":
                starts.append(i + 1)
        return cls(starts)

    def position(self, offset: int) -> tuple[int, int]:
        line = bisect.bisect_right(self.starts, offset) - 1
        return line + 1, offset - self.starts[line] + 1


@dataclass(frozen=True)
class Environment:
    """``text[start:end]`` is the environment ``name`` from its ``\\begin`` to its ``\\end{name}``."""

    name: str
    start: int
    end: int
    first: int
    """Its first line (1-based)."""
    last: int


def environments(text: str) -> list[Environment]:
    """The environments of ``text`` that are closed, by their end (an inner one before the one around it);
    a display ``\\[ … \\]`` is named ``\\[``."""
    code = code_view(text)
    index = LineIndex.of(text)
    found: list[Environment] = []
    open_: list[tuple[str, int]] = []
    marks = [(i, name) for i, name in control_words(code) if name in ("begin", "end")]
    marks += [(i, char) for i, char in control_symbols(code) if char in "[]"]
    for i, mark in sorted(marks):
        if mark in "[]":
            name, stop = "\\[", i + 2
        else:
            group = read_group(code, skip_space(code, i + 1 + len(mark)))
            if group is None:
                continue
            name, stop = group[0].strip(), group[1]
        if mark in ("begin", "["):
            open_.append((name, i))
            continue
        at = next((k for k in range(len(open_) - 1, -1, -1) if open_[k][0] == name), None)
        if at is None:
            continue
        start = open_[at][1]
        del open_[at:]  # what was opened inside and never closed
        found.append(Environment(name, start, stop, index.position(start)[0], index.position(stop - 1)[0]))
    return found


def skip_space(text: str, i: int, *, newlines: bool = True) -> int:
    """First offset at or after ``i`` that is not a space (or tab / line break)."""
    n = len(text)
    while i < n and (text[i] in " \t" or (newlines and text[i] in "\r\n")):
        i += 1
    return i


_CLOSE = {"{": "}", "[": "]", "(": ")"}
_NEAR = 60
_DELIMITERS = re.compile(r"\\.|[{}\[\]()]", re.DOTALL)


def read_group(text: str, i: int, opener: str = "{") -> tuple[str, int] | None:
    """Read a balanced group starting exactly at ``i`` (``text[i] == opener``).

    Returns ``(content, end)`` with ``end`` just after the closing delimiter, or ``None`` when
    ``text[i]`` is not the opener or the group never closes. Braces nest; ``[``/``(`` groups end at
    the first closing delimiter outside braces. Escaped delimiters (``\\{``) do not count."""
    if i >= len(text) or text[i] != opener:
        return None
    closer = _CLOSE[opener]
    depth = 0
    j = i + 1
    n = len(text)
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            if opener == "{" and depth == 0:
                return text[i + 1 : j], j + 1
            depth -= 1
            if depth < 0:
                return None
        elif ch == closer and depth == 0 and opener != "{":
            return text[i + 1 : j], j + 1
        j += 1
    return None


def group_end(text: str, i: int, opener: str = "{") -> int | None:
    """Where the group ends that :func:`read_group` reads at ``i``. For text that comes from elsewhere: beyond the next
    :data:`_NEAR` characters all groups of ``text`` are looked up in one pass, so that thousands of groups that never
    close do not cost a pass each."""
    near = read_group(text[i : i + _NEAR], 0, opener)
    if near is not None or i + _NEAR >= len(text) or text[i] != opener:
        return None if near is None else i + near[1]
    k = i
    while k and text[k - 1] == "\\":
        k -= 1
    if (i - k) % 2:  # an escaped opener: no group of the text
        found = read_group(text, i, opener)
        return None if found is None else found[1]
    return _group_ends(_Same(text)).get(i)


class _Same:
    """A text as a cache key that is compared as an object, not by all of its characters."""

    __slots__ = ("text",)

    def __init__(self, text: str) -> None:
        self.text = text

    def __hash__(self) -> int:
        return id(self.text)

    def __eq__(self, other: object) -> bool:
        return isinstance(other, _Same) and self.text is other.text


@lru_cache(maxsize=4)
def _group_ends(key: _Same) -> dict[int, int]:
    """Where every group of the text ends, by where it opens; one that never closes is left out."""
    ends: dict[int, int] = {}
    levels: list[tuple[int, dict[str, list[int]]]] = [(-1, {"]": [], ")": []})]
    for m in _DELIMITERS.finditer(key.text):
        ch, at = m[0], m.start()
        if ch == "{":
            levels.append((at, {"]": [], ")": []}))
        elif ch == "}":
            opened, _ = levels.pop()
            if opened >= 0:
                ends[opened] = at + 1
            else:
                levels.append((-1, {"]": [], ")": []}))
        elif ch in "[(":
            levels[-1][1][_CLOSE[ch]].append(at)
        elif ch in "])":
            ends.update(dict.fromkeys(levels[-1][1][ch], at + 1))
            levels[-1][1][ch].clear()
    return ends
