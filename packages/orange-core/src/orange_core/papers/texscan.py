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
from typing import Literal

__all__ = [
    "CONTROL_WORD_RE",
    "URL_COMMANDS",
    "VERBATIM_ENVS",
    "LineIndex",
    "Region",
    "code_view",
    "control_symbols",
    "control_words",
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


def _end_re(env: str) -> re.Pattern[str]:
    pattern = _END_RE.get(env)
    if pattern is None:
        # lenient on spaces (TeX is strict): the region may only end earlier than TeX's, never later
        pattern = re.compile(r"\\end\s*\{" + re.escape(env) + r"\}")
        _END_RE[env] = pattern
    return pattern


def _braced_end(text: str, i: int) -> int | None:
    """End (index of the closing brace) of the balanced group opening at ``text[i] == "{"``."""
    depth = 0
    n = len(text)
    j = i
    while j < n:
        ch = text[j]
        if ch == "\\":
            j += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return j
        j += 1
    return None


def regions(text: str) -> list[Region]:
    """Comments, verbatim text and URL arguments of ``text``, in order (see the module docstring)."""
    out: list[Region] = []
    n = len(text)
    i = 0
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
                close = text.find(delim, k + 1)
                newline = text.find("\n", k + 1)
                if close >= 0 and (newline < 0 or close < newline):
                    out.append(Region(k + 1, close, "verbatim"))
                    i = close + 1
                    continue
            i = j  # an unclosed \verb is a TeX error; read on as code
            continue
        if name in URL_COMMANDS:
            k = skip_space(text, j)
            if name == "href" and k < n and text[k] == "[":
                opt = read_group(text, k, "[")
                k = skip_space(text, opt[1]) if opt else k
            if k < n and text[k] == "{":
                close = _braced_end(text, k)
                if close is not None:
                    out.append(Region(k + 1, close, "url"))
                    i = close + 1
                    continue
            i = j
            continue
        if name == "begin":
            k = skip_space(text, j)
            group = read_group(text, k)
            if group is not None and group[0].strip() in VERBATIM_ENVS:
                env = group[0].strip()
                m = _end_re(env).search(text, group[1])
                stop = m.start() if m else n
                out.append(Region(group[1], stop, "verbatim"))
                i = m.end() if m else n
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


def skip_space(text: str, i: int, *, newlines: bool = True) -> int:
    """First offset at or after ``i`` that is not a space (or tab / line break)."""
    n = len(text)
    while i < n and (text[i] in " \t" or (newlines and text[i] in "\r\n")):
        i += 1
    return i


_CLOSE = {"{": "}", "[": "]", "(": ")"}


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
