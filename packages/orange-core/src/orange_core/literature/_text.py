"""Small text helpers shared by the literature modules (character classes built from code points so the
source stays ASCII)."""

from __future__ import annotations

import re

__all__ = ["CJK_CLASS", "CJK_RE", "HAN_CLASS", "LATIN_EXT_CLASS"]

#: Han ideographs (CJK unified, extension A, compatibility).
_HAN_RANGES = ((0x3400, 0x4DBF), (0x4E00, 0x9FFF), (0xF900, 0xFAFF))
#: Han plus Japanese kana and Korean Hangul syllables.
_CJK_RANGES = (*_HAN_RANGES, (0x3040, 0x30FF), (0xAC00, 0xD7AF))
#: Latin-1 supplement letters and Latin Extended-A/B (accented Latin letters).
_LATIN_EXT_RANGES = ((0x00C0, 0x024F),)


def _char_class(ranges: tuple[tuple[int, int], ...]) -> str:
    return "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in ranges)


HAN_CLASS = _char_class(_HAN_RANGES)
CJK_CLASS = _char_class(_CJK_RANGES)
LATIN_EXT_CLASS = _char_class(_LATIN_EXT_RANGES)
CJK_RE = re.compile(f"[{HAN_CLASS}]")
