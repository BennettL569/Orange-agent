"""Small text helpers shared by the literature modules (character classes built from code points so the
source stays ASCII)."""

from __future__ import annotations

import re
from collections.abc import Mapping

__all__ = ["CJK_CLASS", "CJK_RE", "HAN_CLASS", "LATIN_EXT_CLASS", "light_stem", "us_spelling"]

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


#: Endings after which a final ``s`` is not a plural (``analysis``, ``corpus``, ``class``, ``chaos``).
_NOT_PLURAL = ("ss", "us", "is", "os", "as")


def light_stem(word: str) -> str:
    """Conservative stem of a lower-case word, for *comparing* words (never shown or sent).

    Only regular English plurals are folded (``networks`` → ``network``, ``studies`` → ``study``,
    ``boxes`` → ``box``, ``biases`` → ``bias``, ``analyses`` → ``analysis``) plus the British ``-isation``
    spelling (``normalisation`` → ``normalization``). A final ``-se`` loses its ``e`` so that ``phase`` /
    ``phases`` and ``bias`` / ``biases`` meet. Derivational endings (``-ing``, ``-ed``, ``-ation``) are kept:
    ``learning`` and ``learned`` stay different words. Applied the same way to both sides of a
    comparison, so an imperfect stem (``physics`` → ``physic``, ``phase`` → ``phas``) is harmless."""
    w = word
    if w.endswith("isations"):
        w = w[:-8] + "izations"
    elif w.endswith("isation"):
        w = w[:-7] + "ization"
    if len(w) <= 3 or not w.isalpha():
        return w
    if w.endswith(("yses", "heses")):
        return w[:-2] + "is"
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith(("sses", "shes", "ches", "xes", "zes")):
        return w[:-2]
    if w.endswith("s") and not w.endswith(_NOT_PLURAL):
        w = w[:-1]
    if len(w) >= 4 and w.endswith("se"):
        w = w[:-1]
    return w


# --- British → American spelling ------------------------------------------------------------

#: British spellings of common academic words → American (the spelling most indexed text uses).
_UK_US: Mapping[str, str] = {
    "behaviour": "behavior",
    "behaviours": "behaviors",
    "behavioural": "behavioral",
    "neighbour": "neighbor",
    "neighbours": "neighbors",
    "neighbouring": "neighboring",
    "neighbourhood": "neighborhood",
    "neighbourhoods": "neighborhoods",
    "colour": "color",
    "colours": "colors",
    "coloured": "colored",
    "colouring": "coloring",
    "flavour": "flavor",
    "harbour": "harbor",
    "humour": "humor",
    "rumour": "rumor",
    "honour": "honor",
    "labour": "labor",
    "favour": "favor",
    "favourable": "favorable",
    "vapour": "vapor",
    "tumour": "tumor",
    "tumours": "tumors",
    "centre": "center",
    "centres": "centers",
    "centred": "centered",
    "fibre": "fiber",
    "fibres": "fibers",
    "litre": "liter",
    "litres": "liters",
    "metre": "meter",
    "metres": "meters",
    "theatre": "theater",
    "grey": "gray",
    "aluminium": "aluminum",
    "sulphur": "sulfur",
    "sulphate": "sulfate",
    "programme": "program",
    "programmes": "programs",
    "catalogue": "catalog",
    "catalogues": "catalogs",
    "dialogue": "dialog",
    "analogue": "analog",
    "defence": "defense",
    "licence": "license",
    "offence": "offense",
    "ageing": "aging",
    "artefact": "artifact",
    "artefacts": "artifacts",
    "manoeuvre": "maneuver",
    "oesophagus": "esophagus",
    "oestrogen": "estrogen",
    "haemoglobin": "hemoglobin",
    "haemorrhage": "hemorrhage",
    "anaemia": "anemia",
    "anaesthesia": "anesthesia",
    "paediatric": "pediatric",
    "orthopaedic": "orthopedic",
    "foetal": "fetal",
    "analyse": "analyze",
    "analysed": "analyzed",
    "analysing": "analyzing",
    "catalyse": "catalyze",
    "catalysed": "catalyzed",
    "paralyse": "paralyze",
    "paralysed": "paralyzed",
}
#: Stems whose British ``-is(e|ed|ing|er|ation)`` form is ``-iz…`` in American spelling (an explicit list:
#: ``supervised``, ``revised``, ``promised``, ``denoised`` must not change).
_IZE_STEMS = (
    "amort binar capital categor central character custom discret general global harmon initial lemmat "
    "linear local maxim minim normal optim organ parameter parametr personal polar priorit quant random "
    "real recogn regular serial special stabil standard summar symmetr synchron token util vector visual"
).split()
_IZE_RE = re.compile(r"^(" + "|".join(_IZE_STEMS) + r")is(e|es|ed|ing|er|ers|ation|ations|ability)$")
_DOUBLE_L_RE = re.compile(
    r"^([a-z]*(?:model|label|travel|signal|tunnel|cancel|channel|fuel|level|marshal|counsel|jewel))l(ing|ed|er|ers)$"
)


def us_spelling(term: str) -> str:
    """American spelling of a British-spelled academic term (``normalisation`` → ``normalization``,
    ``modelling`` → ``modeling``, ``labelled`` → ``labeled``, ``colour`` → ``color``, ``centre`` →
    ``center``); other terms unchanged. Hyphenated terms are converted part by part. Used to compare
    titles and to send search terms in the spelling most indexed text uses."""
    if "-" in term:
        return "-".join(us_spelling(p) for p in term.split("-"))
    if term in _UK_US:
        return _UK_US[term]
    if m := _IZE_RE.match(term):
        return f"{m.group(1)}iz{m.group(2)}"
    if m := _DOUBLE_L_RE.match(term):
        return f"{m.group(1)}{m.group(2)}"
    return term
