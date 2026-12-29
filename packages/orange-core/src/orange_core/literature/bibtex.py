"""BibTeX rendering with proper escaping (LaTeX specials, accented Latin letters → macros).

Characters without an ASCII/LaTeX form (CJK, Greek …) are kept as UTF-8 — biber/biblatex and
ctex/xeCJK handle them; classic 8-bit BibTeX users should switch to biber for such entries.
"""

from __future__ import annotations

import re
import unicodedata
from bisect import bisect_left
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

__all__ = [
    "MAX_BIBTEX_VALUE",
    "BibRecord",
    "bibtex_entry",
    "escape_latex",
    "format_bibtex_name",
    "parse_bibtex",
    "protect_title",
    "split_bibtex_authors",
    "unescape_latex",
]

MAX_BIBTEX_VALUE = 100_000
_MAX_VALUE_ATOMS = 10_000
_MAX_UNESCAPE_DEPTH = 8
_MAX_ACCENT_BRACE_LEN = 64
_MACRO_TOO_LONG = object()


class _ValueTooLong(Exception):
    pass

_SPECIALS: dict[str, str] = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "&": r"\&",
    "%": r"\%",
    "$": r"\$",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
# Code points are written as numbers so the source stays ASCII.
_LETTERS: dict[int, str] = {
    0x00DF: r"{\ss}",
    0x00F8: r"{\o}",
    0x00D8: r"{\O}",
    0x00E6: r"{\ae}",
    0x00C6: r"{\AE}",
    0x0153: r"{\oe}",
    0x0152: r"{\OE}",
    0x00E5: r"{\aa}",
    0x00C5: r"{\AA}",
    0x0142: r"{\l}",
    0x0141: r"{\L}",
    0x0131: r"{\i}",
    0x0110: r"{\DJ}",
    0x0111: r"{\dj}",
    0x00D0: r"{\DH}",
    0x00F0: r"{\dh}",
    0x00DE: r"{\TH}",
    0x00FE: r"{\th}",
}
_TYPOGRAPHY: dict[int, str] = {
    0x2013: "--",  # en dash
    0x2014: "---",  # em dash
    0x2018: "`",
    0x2019: "'",
    0x201C: "``",
    0x201D: "''",
    0x00A0: "~",  # no-break space
    0x2026: r"\ldots{}",
    0x00AB: r"\guillemotleft{}",
    0x00BB: r"\guillemotright{}",
}
#: combining mark → accent command (single-letter commands need no space before the letter)
_ACCENTS: dict[int, str] = {
    0x0301: "\\'",
    0x0300: "\\`",
    0x0302: "\\^",
    0x0308: '\\"',
    0x0303: "\\~",
    0x0304: "\\=",
    0x0307: "\\.",
    0x0327: "\\c",
    0x030C: "\\v",
    0x0306: "\\u",
    0x030A: "\\r",
    0x030B: "\\H",
    0x0328: "\\k",
    0x0323: "\\d",
}


def _accented(ch: str) -> str | None:
    decomposed = unicodedata.normalize("NFD", ch)
    base, marks = decomposed[0], decomposed[1:]
    if not base.isascii() or not marks or any(ord(m) not in _ACCENTS for m in marks):
        return None
    if base == "i":
        inner = r"\i"
    elif base == "j":
        inner = r"\j"
    else:
        inner = base
    for mark in marks:
        cmd = _ACCENTS[ord(mark)]
        inner = f"{cmd}{{{inner}}}" if cmd[-1].isalpha() else f"{cmd}{inner}"
    return "{" + inner + "}"


def escape_latex(text: str) -> str:
    """Escape LaTeX specials and convert accented Latin letters to macros (``é`` → ``{\\'e}``)."""
    out: list[str] = []
    for ch in unicodedata.normalize("NFC", text):
        if ch in _SPECIALS:
            out.append(_SPECIALS[ch])
        elif ch.isascii():
            out.append(ch)
        elif ord(ch) in _LETTERS:
            out.append(_LETTERS[ord(ch)])
        elif ord(ch) in _TYPOGRAPHY:
            out.append(_TYPOGRAPHY[ord(ch)])
        else:
            out.append(_accented(ch) or ch)
    return "".join(out)


_WORD_RE = re.compile(r"(\s+)")


def _needs_protection(word: str) -> bool:
    letters = [c for c in word if c.isalpha()]
    if not letters:
        return False
    # acronyms (BERT, GPT-4), inner capitals (ImageNet, iPhone), letters mixed with digits (3D, ResNet50)
    if any(c.isupper() for c in letters[1:]):
        return True
    if word[0].islower() and any(c.isupper() for c in letters):
        return True
    return any(c.isdigit() for c in word) and any(c.isupper() for c in letters)


def protect_title(title: str) -> str:
    """Escape a title and brace words whose capitalisation must survive BibTeX styles."""
    parts = _WORD_RE.split(title)
    out = []
    for part in parts:
        if not part or part.isspace():
            out.append(" " if part else "")
            continue
        escaped = escape_latex(part)
        out.append("{" + escaped + "}" if _needs_protection(part) else escaped)
    return "".join(out).strip()


def format_bibtex_name(family: str | None, given: str | None) -> str | None:
    """``Family, Given`` (escaped); organisations / single names become ``{Whole Name}``."""
    if not family and not given:
        return None
    if family and not given:
        name = escape_latex(family)
        return "{" + name + "}" if (" " in family or "," in family) else name
    fam = escape_latex(family or "")
    if " and " in f" {fam.lower()} " or "," in (family or ""):
        fam = "{" + fam + "}"
    giv = escape_latex(given or "")
    return f"{fam}, {giv}" if fam else giv


def bibtex_entry(
    entry_type: str, citekey: str, fields: Mapping[str, str | None] | Iterable[tuple[str, str | None]]
) -> str:
    """Render ``@type{key, field = {value}, …}``. Values must already be escaped; empty ones are skipped."""
    items = fields.items() if isinstance(fields, Mapping) else fields
    lines = [f"@{entry_type}{{{citekey},"]
    rendered = [f"  {name} = {{{value}}}" for name, value in items if value not in (None, "")]
    lines.append(",\n".join(rendered))
    lines.append("}")
    return "\n".join(lines)


# ============================================================================================
# parsing & LaTeX unescaping (inverse of the tables above)
# ============================================================================================

_BIB_MONTHS: dict[str, str] = {
    "jan": "January",
    "feb": "February",
    "mar": "March",
    "apr": "April",
    "may": "May",
    "jun": "June",
    "jul": "July",
    "aug": "August",
    "sep": "September",
    "oct": "October",
    "nov": "November",
    "dec": "December",
}
_VERBATIM_FIELDS: frozenset[str] = frozenset({"url", "doi", "eprint"})
_VERBATIM_UNESCAPE_RE = re.compile(r"\\([_&%#])")

_SYMBOL_ACCENTS: dict[str, str] = {
    cmd[1:]: chr(cp) for cp, cmd in _ACCENTS.items() if len(cmd) == 2 and not cmd[1].isalpha()
}
_LETTER_ACCENTS: dict[str, str] = {
    cmd[1:]: chr(cp) for cp, cmd in _ACCENTS.items() if len(cmd) == 2 and cmd[1].isalpha()
}
_SPECIAL_CHARS: dict[str, str] = {
    cmd[1:]: ch for ch, cmd in _SPECIALS.items() if len(cmd) == 2 and cmd.startswith("\\")
}
_SPECIAL_WORDS: dict[str, str] = {
    cmd[1:].rstrip("{}"): ch
    for ch, cmd in _SPECIALS.items()
    if cmd.startswith("\\") and cmd[1:2].isalpha()
}
_LETTER_WORDS: dict[str, str] = {
    cmd.strip("{}")[1:]: chr(cp) for cp, cmd in _LETTERS.items()
} | {"j": "\u0237"}
_TYPOGRAPHY_WORDS: dict[str, str] = {
    cmd[1:].rstrip("{}"): chr(cp)
    for cp, cmd in _TYPOGRAPHY.items()
    if cmd.startswith("\\")
}

#: formatting commands and switches: removed, their text is kept
_FORMAT_WORDS: frozenset[str] = frozenset(
    "textit textbf emph textsc textrm texttt textsf textsl textup textmd textnormal textsuperscript "
    "textsubscript underline mathrm mathit mathbf mathsf url "
    "em it bf sc rm tt sl sf itshape bfseries scshape upshape rmfamily ttfamily sffamily".split()
)
#: further commands that stand for one character
_TEXT_WORDS: dict[str, str] = {
    "textless": "<",
    "textgreater": ">",
    "textendash": "\u2013",
    "textemdash": "\u2014",
    "textquoteleft": "\u2018",
    "textquoteright": "\u2019",
    "textquotedblleft": "\u201c",
    "textquotedblright": "\u201d",
}

_UNESCAPE_SCAN_RE = re.compile(r"[\\{}~-]|``|''")
_CMD_WORD_RE = re.compile(r"[A-Za-z]+")
_SPACES_RE = re.compile(r"[ \t]+")
_BRACE_SCAN_RE = re.compile(r"\{+|\}+|\\.", re.DOTALL)
_QUOTE_SCAN_RE = re.compile(r'\{+|\}+|"|\\.', re.DOTALL)
_PAREN_SCAN_RE = re.compile(r'[(){"\\]')
_NL_RE = re.compile(r"\n")
_STRING_HINT_RE = re.compile(r"@string[ \t]*[{(]", re.IGNORECASE)
_AUTHOR_SPLIT_RE = re.compile(r"\\.|[{}]|(?<!\s)(?>\s+)and\s+", re.IGNORECASE | re.DOTALL)
_TAIL_AND_RE = re.compile(r"(?<!\s)(?>\s+)and\s+", re.IGNORECASE)
_TRAILING_BIB_ET_AL = frozenset({"others", "et al", "et al.", "等"})
_CHUNK_START_RE = re.compile(r"^[ \t]*@([A-Za-z]+)[ \t]*([{(])", re.MULTILINE)
_INLINE_ENTRY_RE = re.compile(r"@([A-Za-z]+)[ \t]*([{(])")
_WS_RE = re.compile(r"[ \t\n]*")
_KEY_RE = re.compile(r"[^,\s{}()]+")
_FIELD_NAME_RE = re.compile(r"[A-Za-z0-9_:\-.]+")
_IDENT_RE = re.compile(r"[A-Za-z][A-Za-z0-9_:\-.]*")
_DIGITS_RE = re.compile(r"[0-9]+")


@dataclass
class BibRecord:
    """One parsed BibTeX entry (or a damaged chunk with ``broken`` set)."""

    entry_type: str
    key: str | None = None
    fields: dict[str, str] = field(default_factory=dict)
    raw: dict[str, str] = field(default_factory=dict)
    field_lines: dict[str, int] = field(default_factory=dict)
    line: int = 1
    broken: str | None = None


def _find_matching_brace(text: str, open_pos: int, end: int) -> int | None:
    """Index of the ``}`` closing ``text[open_pos] == '{'`` (``None`` if unclosed)."""
    depth = 1
    pos = open_pos + 1
    while pos < end:
        m = _BRACE_SCAN_RE.search(text, pos, end)
        if m is None:
            return None
        tok = m.group(0)
        ch = tok[0]
        if ch == "\\":
            pos = m.end()
        elif ch == "{":
            depth += len(tok)
            pos = m.end()
        else:
            n = len(tok)
            if n >= depth:
                return m.start() + depth - 1
            depth -= n
            pos = m.end()
    return None


def _find_closing_quote(text: str, open_pos: int, end: int) -> int | None:
    """Index of the ``\"`` closing ``text[open_pos] == '\"'`` at brace depth 0 (``None`` if unclosed)."""
    pos = open_pos + 1
    while pos < end:
        m = _QUOTE_SCAN_RE.search(text, pos, end)
        if m is None:
            return None
        tok = m.group(0)
        ch = tok[0]
        if ch == "\\":
            pos = m.end()
        elif ch == "{":
            # Skip any nested brace block without matching inner quotes; if unclosed, depth never returns to 0.
            close = _find_matching_brace(text, m.start(), end)
            if close is None:
                return None
            pos = close + 1
        elif ch == "}":
            pos = m.end()
        elif ch == '"':
            return m.start()
        else:
            pos = m.end()
    return None


def _read_accent_arg(text: str, pos: int, end: int, depth: int = 0) -> tuple[str, int] | None:
    """Read the argument of a LaTeX accent macro (``{e}``, ``e``, ``\\i``, or a nested accent)."""
    if depth >= _MAX_UNESCAPE_DEPTH:
        return None
    m_sp = _SPACES_RE.match(text, pos, end)
    if m_sp:
        pos = m_sp.end()
    if pos >= end:
        return None
    ch = text[pos]
    if ch == "{":
        limit = min(end, pos + _MAX_ACCENT_BRACE_LEN)
        close = _find_matching_brace(text, pos, limit)
        if close is None:
            return None
        inner = _unescape_span(text, pos + 1, close, for_accent=True, depth=depth + 1)
        return inner, close + 1
    if ch == "\\":
        if pos + 1 >= end:
            return None
        nxt = text[pos + 1]
        if nxt in _SYMBOL_ACCENTS:
            sub = _read_accent_arg(text, pos + 2, end, depth + 1)
            if sub is not None and sub[0]:
                return unicodedata.normalize("NFC", sub[0] + _SYMBOL_ACCENTS[nxt]), sub[1]
            return None
        mw = _CMD_WORD_RE.match(text, pos + 1, end)
        if mw:
            word = mw.group(0)
            after = mw.end()
            if word in ("i", "j"):
                if text.startswith("{}", after):
                    after += 2
                return word, after
            if word in _LETTER_ACCENTS and after < end and text[after] in "{ \t\\":
                sub = _read_accent_arg(text, after, end, depth + 1)
                if sub is not None and sub[0]:
                    return unicodedata.normalize("NFC", sub[0] + _LETTER_ACCENTS[word]), sub[1]
        return None
    if ch.isalpha():
        return ch, pos + 1
    return None


def _unescape_span(text: str, start: int, end: int, *, for_accent: bool = False, depth: int = 0) -> str:
    if depth >= _MAX_UNESCAPE_DEPTH:
        return text[start:end]
    out: list[str] = []
    pos = start
    while pos < end:
        m = _UNESCAPE_SCAN_RE.search(text, pos, end)
        if m is None:
            out.append(text[pos:end])
            break
        if m.start() > pos:
            out.append(text[pos : m.start()])
        i = m.start()
        tok = m.group(0)
        if tok in ("{", "}"):
            pos = i + 1
        elif tok == "~":
            out.append("\u00a0")
            pos = i + 1
        elif tok == "-":
            if text.startswith("---", i):
                out.append("\u2014")
                pos = i + 3
            elif text.startswith("--", i):
                out.append("\u2013")
                pos = i + 2
            else:
                out.append("-")
                pos = i + 1
        elif tok == "``":
            out.append("\u201c")
            pos = i + 2
        elif tok == "''":
            out.append("\u201d")
            pos = i + 2
        else:  # backslash
            if i + 1 >= end:
                out.append("\\")
                pos = end
                continue
            nxt = text[i + 1]
            if nxt in _SPECIAL_CHARS:
                out.append(_SPECIAL_CHARS[nxt])
                pos = i + 2
            elif nxt in _SYMBOL_ACCENTS:
                arg = _read_accent_arg(text, i + 2, end, depth + 1)
                if arg is not None and arg[0]:
                    out.append(unicodedata.normalize("NFC", arg[0] + _SYMBOL_ACCENTS[nxt]))
                    pos = arg[1]
                else:
                    out.append(text[i : i + 2])
                    pos = i + 2
            elif mw := _CMD_WORD_RE.match(text, i + 1, end):
                word = mw.group(0)
                w_end = mw.end()
                if word in _LETTER_ACCENTS and w_end < end and text[w_end] in "{ \t\\":
                    arg = _read_accent_arg(text, w_end, end, depth + 1)
                    if arg is not None and arg[0]:
                        out.append(unicodedata.normalize("NFC", arg[0] + _LETTER_ACCENTS[word]))
                        pos = arg[1]
                    else:
                        out.append(text[i:w_end])
                        pos = w_end
                elif word in _FORMAT_WORDS:  # the braces around the text go with the grouping ones
                    m_sp = _SPACES_RE.match(text, w_end, end)
                    pos = m_sp.end() if m_sp else w_end
                elif word in _TEXT_WORDS:
                    out.append(_TEXT_WORDS[word])
                    pos = w_end + 2 if text.startswith("{}", w_end) else w_end
                elif word in _SPECIAL_WORDS:
                    out.append(_SPECIAL_WORDS[word])
                    pos = w_end + 2 if text.startswith("{}", w_end) else w_end
                elif word in _TYPOGRAPHY_WORDS:
                    out.append(_TYPOGRAPHY_WORDS[word])
                    pos = w_end + 2 if text.startswith("{}", w_end) else w_end
                elif word in _LETTER_WORDS:
                    if for_accent and word in ("i", "j"):
                        out.append(word)
                    else:
                        out.append(_LETTER_WORDS[word])
                    if text.startswith("{}", w_end):
                        pos = w_end + 2
                    else:
                        m_sp = _SPACES_RE.match(text, w_end, end)
                        pos = m_sp.end() if m_sp else w_end
                else:
                    out.append(text[i:w_end])
                    if text.startswith("{", w_end, end):  # dropping the brace must not glue the words
                        out.append(" ")
                    pos = w_end
            else:
                out.append(text[i : i + 2])
                pos = i + 2
    return "".join(out)


def unescape_latex(text: str) -> str:
    """Invert :func:`escape_latex` (specials, letters, typography, accents), drop grouping braces and
    formatting commands. Unknown LaTeX commands stay as text."""
    if not text:
        return ""
    return _unescape_span(text, 0, len(text))


def _is_wholly_braced(raw: str) -> bool:
    """Whether ``raw`` starts with ``{`` and ends with its matching ``}``."""
    s = raw.strip()
    if len(s) < 2 or s[0] != "{" or s[-1] != "}":
        return False
    return _find_matching_brace(s, 0, len(s)) == len(s) - 1


def split_bibtex_authors(raw: str, *, max_authors: int | None = None) -> list[tuple[str, bool]]:
    """Split a RAW BibTeX ``author`` / ``editor`` value at `` and `` on brace level 0.

    Returns ``(decoded_name, is_organization)`` pairs: a name wholly enclosed in braces is an
    organisation.
    """
    if not raw or not raw.strip():
        return []
    out: list[tuple[str, bool]] = []
    depth = 0
    seg_start = 0
    pos = 0
    end = len(raw)
    capped = False
    while pos < end:
        m = _AUTHOR_SPLIT_RE.search(raw, pos, end)
        if m is None:
            break
        tok = m.group(0)
        if tok == "{":
            depth += 1
        elif tok == "}":
            depth = max(0, depth - 1)
        elif tok[0] != "\\" and depth == 0:
            piece = raw[seg_start : m.start()].strip()
            seg_start = m.end()
            if piece:
                is_org = _is_wholly_braced(piece)
                name = unescape_latex(piece).strip()
                if name:
                    out.append((name, is_org))
                    if max_authors is not None and len(out) >= max_authors:
                        capped = True
                        break
        pos = m.end()

    if capped:
        tail = raw[max(seg_start, end - 40) : end]
        last_part = _TAIL_AND_RE.split(tail)[-1].strip()
        if last_part:
            tail_name = unescape_latex(last_part).strip()
            if tail_name.casefold() in _TRAILING_BIB_ET_AL:
                out.append((tail_name, False))
        return out

    piece = raw[seg_start:end].strip()
    if piece:
        is_org = _is_wholly_braced(piece)
        name = unescape_latex(piece).strip()
        if name:
            out.append((name, is_org))
    return out


def _skip_ws(text: str, pos: int, end: int) -> int:
    m = _WS_RE.match(text, pos, end)
    return m.end() if m else pos


def _parse_value(
    text: str,
    pos: int,
    end: int,
    macros: dict[str, str | object],
    *,
    max_len: int = MAX_BIBTEX_VALUE,
    budget: list[int] | None = None,
) -> tuple[str, int] | None:
    """Parse one BibTeX field value expression (atoms joined with ``#``).

    Raises :class:`_ValueTooLong` if the expanded value exceeds ``max_len``, has more than
    ``_MAX_VALUE_ATOMS`` concatenated pieces, references an oversized macro, or exhausts ``budget``.
    """
    atoms: list[str] = []
    total_len = 0
    while True:
        pos = _skip_ws(text, pos, end)
        if pos >= end:
            return None
        ch = text[pos]
        atom: str
        if ch == "{":
            close = _find_matching_brace(text, pos, end)
            if close is None:
                return None
            atom_len = close - (pos + 1)
            if total_len + atom_len > max_len:
                raise _ValueTooLong
            atom = text[pos + 1 : close]
            pos = close + 1
        elif ch == '"':
            close = _find_closing_quote(text, pos, end)
            if close is None:
                return None
            atom_len = close - (pos + 1)
            if total_len + atom_len > max_len:
                raise _ValueTooLong
            atom = text[pos + 1 : close]
            pos = close + 1
        elif md := _DIGITS_RE.match(text, pos, end):
            atom = md.group(0)
            pos = md.end()
        elif mi := _IDENT_RE.match(text, pos, end):
            ident = mi.group(0)
            resolved = macros.get(ident.lower(), ident)
            if resolved is _MACRO_TOO_LONG:
                raise _ValueTooLong
            assert isinstance(resolved, str)
            atom = resolved
            pos = mi.end()
        else:
            return None
        total_len += len(atom)
        if total_len > max_len or len(atoms) >= _MAX_VALUE_ATOMS:
            raise _ValueTooLong
        atoms.append(atom)
        pos = _skip_ws(text, pos, end)
        if pos < end and text[pos] == "#":
            pos += 1
            continue
        break
    if len(atoms) == 1:
        return atoms[0], pos
    if budget is not None:
        if budget[0] < total_len:
            raise _ValueTooLong
        budget[0] -= total_len
    return "".join(atoms), pos


def _skip_balanced(text: str, open_pos: int, end: int, close_delim: str) -> int | None:
    if close_delim == "}":
        close = _find_matching_brace(text, open_pos, end)
        return close + 1 if close is not None else None
    depth = 1
    pos = open_pos + 1
    while pos < end:
        m = _PAREN_SCAN_RE.search(text, pos, end)
        if m is None:
            return None
        ch = m.group(0)
        if ch == "\\":
            pos = m.end() + 1
        elif ch == "{":
            close = _find_matching_brace(text, m.start(), end)
            if close is None:
                return None
            pos = close + 1
        elif ch == '"':
            close = _find_closing_quote(text, m.start(), end)
            if close is None:
                return None
            pos = close + 1
        elif ch == "(":
            depth += 1
            pos = m.end()
        elif ch == ")":
            depth -= 1
            pos = m.end()
            if depth == 0:
                return pos
    return None


def _parse_string_macro(
    text: str,
    open_pos: int,
    end: int,
    close_delim: str,
    macros: dict[str, str | object],
    budget: list[int],
) -> int | None:
    pos = _skip_ws(text, open_pos + 1, end)
    mi = _IDENT_RE.match(text, pos, end)
    if mi is None:
        return None
    name = mi.group(0).lower()
    pos = _skip_ws(text, mi.end(), end)
    if pos >= end or text[pos] != "=":
        return None
    try:
        val = _parse_value(text, pos + 1, end, macros, budget=budget)
    except _ValueTooLong:
        macros[name] = _MACRO_TOO_LONG
        return _skip_balanced(text, open_pos, end, close_delim)
    if val is None:
        return None
    raw_val, pos = val
    pos = _skip_ws(text, pos, end)
    if pos >= end or text[pos] != close_delim:
        return None
    macros[name] = raw_val
    return pos + 1


def _decode_field(name: str, raw_val: str) -> str:
    if name in _VERBATIM_FIELDS:
        return _VERBATIM_UNESCAPE_RE.sub(r"\1", raw_val)
    return unescape_latex(raw_val)


def _parse_one_entry(
    text: str,
    entry_type: str,
    open_pos: int,
    end: int,
    close_delim: str,
    entry_line: int,
    newlines: list[int],
    macros: dict[str, str | object],
    expanded: list[int],
) -> tuple[BibRecord, int | None]:
    """``expanded``: the characters that field values may still add up to in the whole file."""
    pos = _skip_ws(text, open_pos + 1, end)
    key: str | None = None
    if pos < end and text[pos] == close_delim:
        return BibRecord(entry_type=entry_type, key=None, line=entry_line), pos + 1
    if pos < end and text[pos] != ",":
        mk = _KEY_RE.match(text, pos, end)
        if mk is None:
            return BibRecord(entry_type=entry_type, line=entry_line, broken="syntax"), None
        key = mk.group(0)
        pos = _skip_ws(text, mk.end(), end)
    if pos >= end:
        return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None
    if text[pos] == close_delim:
        return BibRecord(entry_type=entry_type, key=key, line=entry_line), pos + 1
    if text[pos] != ",":
        return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None
    pos += 1

    fields: dict[str, str] = {}
    raw: dict[str, str] = {}
    field_lines: dict[str, int] = {}

    while True:
        pos = _skip_ws(text, pos, end)
        if pos >= end:
            return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None
        if text[pos] == close_delim:
            return (
                BibRecord(
                    entry_type=entry_type,
                    key=key,
                    fields=fields,
                    raw=raw,
                    field_lines=field_lines,
                    line=entry_line,
                ),
                pos + 1,
            )
        mf = _FIELD_NAME_RE.match(text, pos, end)
        if mf is None:
            return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None
        fname = mf.group(0).lower()
        fline = bisect_left(newlines, mf.start()) + 1
        pos = _skip_ws(text, mf.end(), end)
        if pos >= end or text[pos] != "=":
            return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None
        try:
            val = _parse_value(text, pos + 1, end, macros)
        except _ValueTooLong:
            return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="too_long"), None
        if val is None:
            return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None
        raw_val, pos = val
        # many references to one long macro would multiply a small file into gigabytes of text
        if len(raw_val) > expanded[0]:  # not charged: a later, ordinary entry still fits
            return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="too_long"), None
        expanded[0] -= len(raw_val)
        if fname not in raw:
            raw[fname] = raw_val
            fields[fname] = _decode_field(fname, raw_val)
            field_lines[fname] = fline
        pos = _skip_ws(text, pos, end)
        if pos >= end:
            return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None
        if text[pos] == ",":
            pos += 1
            continue
        if text[pos] == close_delim:
            return (
                BibRecord(
                    entry_type=entry_type,
                    key=key,
                    fields=fields,
                    raw=raw,
                    field_lines=field_lines,
                    line=entry_line,
                ),
                pos + 1,
            )
        return BibRecord(entry_type=entry_type, key=key, line=entry_line, broken="syntax"), None


_META_ENTRY_TYPES: frozenset[str] = frozenset({"string", "comment", "preamble"})


def _outside_comments(text: str, starts: list[re.Match[str]]) -> list[re.Match[str]]:
    """``starts`` without those inside a ``@comment`` or ``@preamble`` that is closed somewhere later.

    One that is never closed hides nothing. The look-aheads that fail share a budget, so that
    thousands of unclosed blocks do not each scan to the end of the file."""
    kept: list[re.Match[str]] = []
    hidden_until = 0
    budget = 4 * len(text)
    for m in starts:
        if m.start() < hidden_until:
            continue
        kept.append(m)
        if budget > 0 and m.group(1).lower() in ("comment", "preamble"):
            close = _skip_balanced(text, m.end() - 1, len(text), "}" if m.group(2) == "{" else ")")
            if close is None:
                budget -= len(text) - m.start()
            else:
                hidden_until = close
    return kept


def parse_bibtex(text: str, *, max_entries: int | None = None) -> list[BibRecord]:
    """Parse BibTeX entries from ``text``.

    Chunks start at ``^[ \\t]*@[A-Za-z]+[ \\t]*[{(]`` at line starts so one damaged entry never
    affects another; a closed ``@comment`` or ``@preamble`` block is ignored as a whole. Pass 1 collects
    ``@string`` macros across the whole file; pass 2 parses every
    bibliographic entry (ignoring ``@string``, ``@comment`` and ``@preamble``). When ``max_entries``
    is set and more bibliographic entries are present, parsing stops early and returns more than
    ``max_entries`` placeholder/parsed records so callers can reject oversized files in linear time.
    """
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    starts = _outside_comments(text, list(_CHUNK_START_RE.finditer(text)))
    if not starts:
        return []

    if max_entries is not None:
        non_meta = sum(1 for m in starts if m.group(1).lower() not in _META_ENTRY_TYPES)
        if non_meta > max_entries:
            return [BibRecord(entry_type="misc", line=1)] * non_meta

    newlines = [m.start() for m in _NL_RE.finditer(text)]
    chunks = [
        (starts[i], starts[i + 1].start() if i + 1 < len(starts) else len(text))
        for i in range(len(starts))
    ]

    # Pass 1: collect @string macros across the whole file (linear total work budget).
    macros: dict[str, str | object] = dict(_BIB_MONTHS)
    if _STRING_HINT_RE.search(text):
        pass1_budget = [max(MAX_BIBTEX_VALUE, len(text) * 2)]
        for first_m, c_end in chunks:
            c_start = first_m.start()
            first_type = first_m.group(1).lower()
            if first_type == "string":
                open_pos = first_m.end() - 1
                close_delim = "}" if first_m.group(2) == "{" else ")"
                nxt = _parse_string_macro(text, open_pos, c_end, close_delim, macros, pass1_budget)
                if nxt is None or text.find("@", nxt, c_end) == -1:
                    continue
                pos = nxt
            elif not _STRING_HINT_RE.search(text, c_start, c_end):
                continue
            else:
                pos = c_start
            while pos < c_end:
                m = _INLINE_ENTRY_RE.search(text, pos, c_end)
                if m is None:
                    break
                etype = m.group(1).lower()
                close_delim = "}" if m.group(2) == "{" else ")"
                open_pos = m.end() - 1
                if etype == "string":
                    nxt = _parse_string_macro(text, open_pos, c_end, close_delim, macros, pass1_budget)
                    if nxt is None:
                        break
                    pos = nxt
                else:
                    nxt = _skip_balanced(text, open_pos, c_end, close_delim)
                    if nxt is None:
                        break
                    pos = nxt

    # Pass 2: parse bibliographic entries.
    records: list[BibRecord] = []
    expanded = [max(4 * MAX_BIBTEX_VALUE, 2 * len(text))]
    for first_m, c_end in chunks:
        first_type = first_m.group(1).lower()
        open_pos = first_m.end() - 1
        close_delim = "}" if first_m.group(2) == "{" else ")"
        if first_type in _META_ENTRY_TYPES:
            if text.find("@", open_pos, c_end) == -1:
                continue
            nxt = _skip_balanced(text, open_pos, c_end, close_delim)
            if nxt is None:
                continue
            pos = nxt
        else:
            entry_line = bisect_left(newlines, first_m.start()) + 1
            rec, nxt = _parse_one_entry(
                text, first_type, open_pos, c_end, close_delim, entry_line, newlines, macros, expanded
            )
            records.append(rec)
            if max_entries is not None and len(records) > max_entries:
                return records
            if nxt is None or text.find("@", nxt, c_end) == -1:
                continue
            pos = nxt

        while pos < c_end:
            m = _INLINE_ENTRY_RE.search(text, pos, c_end)
            if m is None:
                break
            etype = m.group(1).lower()
            close_delim = "}" if m.group(2) == "{" else ")"
            open_pos = m.end() - 1
            if etype in _META_ENTRY_TYPES:
                nxt = _skip_balanced(text, open_pos, c_end, close_delim)
                if nxt is None:
                    break
                pos = nxt
                continue
            entry_line = bisect_left(newlines, m.start()) + 1
            rec, nxt = _parse_one_entry(
                text, etype, open_pos, c_end, close_delim, entry_line, newlines, macros, expanded
            )
            records.append(rec)
            if max_entries is not None and len(records) > max_entries:
                return records
            if nxt is None:
                break
            pos = nxt
    return records
