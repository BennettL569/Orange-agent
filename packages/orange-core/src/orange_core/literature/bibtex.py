"""BibTeX rendering with proper escaping (LaTeX specials, accented Latin letters → macros).

Characters without an ASCII/LaTeX form (CJK, Greek …) are kept as UTF-8 — biber/biblatex and
ctex/xeCJK handle them; classic 8-bit BibTeX users should switch to biber for such entries.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping

__all__ = ["bibtex_entry", "escape_latex", "format_bibtex_name", "protect_title"]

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
