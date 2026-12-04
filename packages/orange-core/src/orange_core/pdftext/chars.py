"""Invisible characters (plan §5.17 item 7): :func:`sanitize_text` and :func:`hidden_character_kind`.

Shared by knowledge-base ingestion (:mod:`orange_core.kb.ingest`, which re-exports both) and the visible
text of PDFs (:mod:`orange_core.pdftext.visible`). :func:`sanitize_text` removes characters that are
invisible when a document is read but still reach a model: zero-width characters, soft hyphens,
bidirectional overrides, Unicode *tag* characters ("ASCII smuggling"), every other format (``Cf``) and
control (``Cc``) character except newline and tab, private-use code points, and every other
``Default_Ignorable_Code_Point`` (variation selectors, the Hangul fillers U+115F/U+1160/U+3164/U+FFA0,
the combining grapheme joiner U+034F, Khmer U+17B4/U+17B5, Mongolian free variation selectors…).
"""

from __future__ import annotations

import re
import unicodedata

__all__ = ["hidden_character_kind", "sanitize_text"]

_LINE_BREAKS = str.maketrans({"\r": "\n", " ": "\n", " ": "\n\n", "\x0c": "\n\n", "\x85": "\n"})
_SPACE_CONTROLS = str.maketrans({"\x0b": " ", "\x1c": " ", "\x1d": " ", "\x1e": " ", "\x1f": " "})


# Default_Ignorable_Code_Point ranges (Unicode DerivedCoreProperties) — rendered as nothing, so they
# can carry hidden data. Most are also Cf; the others (Mn, Lo, Cn) are listed here explicitly.
_DEFAULT_IGNORABLE: tuple[tuple[int, int], ...] = (
    (0x00AD, 0x00AD),  # soft hyphen
    (0x034F, 0x034F),  # combining grapheme joiner
    (0x061C, 0x061C),  # Arabic letter mark
    (0x115F, 0x1160),  # Hangul choseong / jungseong fillers
    (0x17B4, 0x17B5),  # Khmer inherent vowels
    (0x180B, 0x180F),  # Mongolian free variation selectors, vowel separator
    (0x200B, 0x200F),  # zero-width space / joiners, LRM / RLM
    (0x202A, 0x202E),  # bidi embeddings / overrides
    (0x2060, 0x206F),  # word joiner, invisible operators, bidi isolates, deprecated formats
    (0x3164, 0x3164),  # Hangul filler
    (0xFE00, 0xFE0F),  # variation selectors
    (0xFEFF, 0xFEFF),  # zero-width no-break space / BOM
    (0xFFA0, 0xFFA0),  # halfwidth Hangul filler
    (0xFFF0, 0xFFF8),  # unassigned specials
    (0x1BCA0, 0x1BCA3),  # shorthand format controls
    (0x1D173, 0x1D17A),  # musical symbol format controls
    (0xE0000, 0xE0FFF),  # tags, variation selectors supplement, reserved
)


def _is_default_ignorable(cp: int) -> bool:
    return any(lo <= cp <= hi for lo, hi in _DEFAULT_IGNORABLE)


def _is_hidden(ch: str) -> bool:
    if " " <= ch <= "~" or ch in "\n\t":  # printable ASCII fast path
        return False
    cat = unicodedata.category(ch)
    if cat in ("Cf", "Cc", "Co", "Cs"):
        return True
    return _is_default_ignorable(ord(ch))


def hidden_character_kind(ch: str) -> str | None:
    """Why :func:`sanitize_text` removes ``ch`` (``None``: it is kept): ``format`` (zero-width
    characters, bidirectional controls, Unicode tags: category ``Cf``), ``control`` (``Cc`` other than
    newline and tab), ``private_use``, ``surrogate`` or ``ignorable`` (other default-ignorable code
    points: variation selectors, Hangul fillers …). Used by the hidden-text report of the review stage."""
    if not _is_hidden(ch):
        return None
    cat = unicodedata.category(ch)
    return {"Cf": "format", "Cc": "control", "Co": "private_use", "Cs": "surrogate"}.get(cat, "ignorable")


def sanitize_text(text: str) -> str:
    """Remove invisible / control characters and normalise line breaks (see module docstring).

    Keeps ``\\n`` and ``\\t``; ``\\r\\n``/``\\r``/U+2028 become ``\\n``, U+2029 and form feeds a blank
    line; trailing spaces are dropped and runs of 3+ blank lines collapse to one blank line.
    """
    if not text:
        return ""
    text = text.replace("\r\n", "\n").translate(_LINE_BREAKS).translate(_SPACE_CONTROLS)
    text = "".join(ch for ch in text if not _is_hidden(ch))
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip("\n")
