"""Fuzzy matching: titles, author surnames, years; candidate checks and de-duplication.

The verification rules of the citation gate (plan §5.11) live here so that the connectors (Crossref's
strict bibliographic match), the service and tests share one definition:

* title: similarity ``>=`` a length-dependent threshold (rapidfuzz ratio on the canonical titles —
  normalised, American spelling, plurals folded, redundant acronyms dropped —: 0.95 for titles of at
  most two content words, 0.93 up to four, 0.9 for longer ones; one word changes a short title less, in
  characters, than it changes its meaning) **and** the same content words (:func:`title_word_diff`:
  closed-class stop words dropped — negations such as "without" kept —, plurals and British spellings
  folded, the spacing of compounds and an acronym that repeats the words before it ignored, and a
  dropped, added or swapped letter in a word of 8+ letters tolerated as a typo, which is reported). A
  substituted letter is never a typo (``contractive`` / ``contrastive``, ``absorption`` /
  ``adsorption`` are different words), nor is a substituted, added or dropped word: "Sparse Gaussian
  Processes for Ocean *Currents*" is not a paper on ocean *waves*, however similar the two strings are.
  CJK titles are compared character by character (CJK function words such as 的 / 与 dropped);
* authors: surname overlap ``>= 0.5`` of the claimed surnames (accent-insensitive; surnames shorter
  than 7 letters must match exactly — ``Chen`` ≠ ``Cheng``, ``Yang`` ≠ ``Yan`` — longer ones tolerate
  one typo; never a suffix match — ``Smith`` ≠ ``Goldsmith``; a CJK full name stored in one field
  matches as a whole), **and** the claimed first author is one of the record's first two authors (a
  plausible colleague in front of the real co-authors is a fabrication pattern);
* year within ``±1`` (preprint vs. proceedings year) of the record's year — or of another publication
  year the services report for it (:attr:`Work.years <orange_core.literature.model.Work.years>`). The
  second case passes with ``year_discrepancy`` set (legacy proceedings without an issued date). A
  reported year more than :data:`MAX_YEAR_SPREAD` years after the earliest year a registry dates the
  published version with (:attr:`Work.dated_years <orange_core.literature.model.Work.dated_years>`) is
  a digitisation or re-deposit date and is never accepted (Crossref ``published-online`` of back
  files, OpenAlex years of proceedings scanned years later).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from functools import lru_cache
from typing import NamedTuple

from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from rapidfuzz.distance import OSA, Levenshtein

from orange_core.literature._text import CJK_RE, HAN_CLASS, light_stem, us_spelling
from orange_core.literature.identifiers import is_arxiv_doi
from orange_core.literature.model import Author, Work, WorkType

__all__ = [
    "AUTHOR_OVERLAP_THRESHOLD",
    "DEDUPE_TITLE_THRESHOLD",
    "FIRST_AUTHOR_POSITIONS",
    "MAX_YEAR_SPREAD",
    "SHORT_TITLE_THRESHOLDS",
    "TITLE_STOP_WORDS",
    "TITLE_THRESHOLD",
    "YEAR_TOLERANCE",
    "CandidateCheck",
    "TitleDiff",
    "author_overlap",
    "authors_compatible",
    "canonical_title",
    "check_candidate",
    "claimed_surname",
    "first_author_matches",
    "fold",
    "group_duplicates",
    "ids_conflict",
    "is_spelling_variant",
    "normalize_title",
    "publication_years",
    "same_work",
    "surname_matches",
    "title_similarity",
    "title_threshold",
    "title_word_diff",
    "title_words",
]

TITLE_THRESHOLD = 0.9
#: ``(max content words, threshold)``: stricter similarity thresholds for short titles (first match wins;
#: longer titles use :data:`TITLE_THRESHOLD`).
SHORT_TITLE_THRESHOLDS: tuple[tuple[int, float], ...] = ((2, 0.95), (4, 0.93))
AUTHOR_OVERLAP_THRESHOLD = 0.5
#: The claimed first author must be among this many first authors of the record.
FIRST_AUTHOR_POSITIONS = 2
YEAR_TOLERANCE = 1
#: Publication years of one work spread over at most this many years after the earliest dated one
#: (online first → print issue, event → proceedings volume); a later year is a digitisation date.
MAX_YEAR_SPREAD = 2
#: Stricter title threshold used when merging search results without a shared identifier.
DEDUPE_TITLE_THRESHOLD = 0.95

_NON_WORD = re.compile(r"[\W_]+", re.UNICODE)


def fold(text: str) -> str:
    """Accent-free, case-folded text (``"Schölkopf"`` → ``"scholkopf"``)."""
    decomposed = unicodedata.normalize("NFKD", text)
    stripped = "".join(c for c in decomposed if not unicodedata.combining(c))
    return stripped.replace("ß", "ss").replace("ø", "o").replace("Ø", "o").replace("ł", "l").casefold()


def normalize_title(title: str | None) -> str:
    """Folded title with punctuation replaced by spaces and whitespace collapsed."""
    if not title:
        return ""
    return " ".join(_NON_WORD.sub(" ", fold(title)).split())


# --- title tokens ---------------------------------------------------------------------------

_MARKUP_RE = re.compile(r"<[^>]{1,40}>")
#: Closed-class function words (articles, prepositions, conjunctions, pronouns, auxiliaries and
#: modals) ignored when titles are compared. Deliberately not the search stop-word list: "Go", "Use",
#: "Make" are content in a title, and so are negations and words that bound a claim ("without",
#: "beyond", "under", "few", "more").
TITLE_STOP_WORDS: frozenset[str] = frozenset(
    """
    a an the and or but nor of for in on at to from by with via into onto upon as than then so plus
    is are was were be been being am do does did has have had having can could may might will would
    should shall must this that these those it its it's itself their theirs they them we our ours us you
    your yours i me my he him his she her hers which who whom whose what when where why how there here
    about toward towards between among across through throughout during along around per
    also too very just only both each either all any some such own same e.g i.e
    """.split()
)
#: CJK function words dropped from CJK titles (closed class only — 研究, 方法, 技术 are content, as
#: "study", "method" and "technique" are in English titles). Multi-character words first.
_CJK_TITLE_STOP_WORDS: tuple[str, ...] = tuple(
    "以及 并且 或者 及其 关于 对于 针对 用于 基于 通过 中的 之中 其中 为了 的 之 与 和 及 或 并 "
    "の を に は が と で へ も や".split()
)
_CJK_TITLE_STOP_RE = re.compile("|".join(re.escape(w) for w in _CJK_TITLE_STOP_WORDS))
#: Runs compared character by character: Han ideographs and Japanese kana (Hangul is space-delimited).
_CJK_RUN_RE = re.compile(f"[{HAN_CLASS}぀-ヿ]+")
#: Content words of at least this length (both of them) tolerate one typo (a dropped, added or swapped
#: letter). Shorter words are often real words one letter apart ("model"/"modal", "leaning"/"learning").
TYPO_MIN_LEN = 8
#: Prefixes that negate or invert the word they precede (``unsupervised``, ``nonlinear``, ``asymmetric``).
_NEGATION_PREFIXES = ("un", "non", "in", "im", "il", "ir", "dis", "a", "an", "anti", "de", "mis", "counter")


class _Token(NamedTuple):
    word: str
    """Comparison form: folded, American spelling, plural folded (:func:`~orange_core.literature._text.light_stem`)."""
    acronym: bool = False
    """Repeats the initials of the content words just before it (``Generative Adversarial Networks (GANs)``)."""


def _initials(words: Sequence[str]) -> str:
    return "".join(w[0] for w in words if w)


@lru_cache(maxsize=4096)
def _title_tokens(title: str | None) -> tuple[_Token, ...]:
    """Content tokens of a title in order (see :func:`title_words`)."""
    if not title:
        return ()
    text = normalize_title(_MARKUP_RE.sub(" ", title))
    out: list[_Token] = []
    content: list[str] = []  # raw content words so far (for acronym detection)
    for raw in text.split():
        pieces = [raw]
        if CJK_RE.search(raw):
            # split a mixed token ("生成式对抗网络gan的研究进展") into CJK runs and the rest
            pieces = [p for p in re.split(f"({_CJK_RUN_RE.pattern})", raw) if p]
        for piece in pieces:
            if _CJK_RUN_RE.fullmatch(piece):
                out.extend(_Token(word=ch) for ch in _CJK_TITLE_STOP_RE.sub("", piece))
                content = []
                continue
            if piece in TITLE_STOP_WORDS:
                continue
            word = light_stem(us_spelling(piece))
            letters = piece[:-1] if piece.endswith("s") and len(piece) > 2 else piece
            acronym = (
                piece.isalpha()
                and 2 <= len(letters) <= 8
                and len(content) >= len(letters)
                and _initials(content[-len(letters) :]) == letters
            )
            out.append(_Token(word=word, acronym=acronym))
            content.append(piece)
    return tuple(out)


def title_words(title: str | None) -> list[str]:
    """Content words of a title in order: markup (``<i>``, ``<sub>``) removed, :func:`normalize_title`,
    :data:`TITLE_STOP_WORDS` dropped (negations and other meaning-changing words kept), British spellings
    in American form (:func:`~orange_core.literature._text.us_spelling`), plurals folded
    (:func:`~orange_core.literature._text.light_stem`). Digits and single letters are content
    (``GPT-3`` ≠ ``GPT-4``, ``E(3)`` ≠ ``SE(3)``). CJK text contributes one token per character, CJK
    function words dropped."""
    return [t.word for t in _title_tokens(title)]


@lru_cache(maxsize=4096)
def canonical_title(title: str | None) -> str:
    """The form titles are compared in by :func:`title_similarity`: :func:`normalize_title` with every
    word in American spelling and plurals folded, acronyms that repeat the words before them dropped
    (stop words and word order kept)."""
    if not title:
        return ""
    text = normalize_title(_MARKUP_RE.sub(" ", title))
    acronyms = {t.word for t in _title_tokens(title) if t.acronym}
    words = []
    for raw in text.split():
        if CJK_RE.search(raw):
            words.append(raw)
            continue
        word = light_stem(us_spelling(raw))
        if word not in acronyms:
            words.append(word)
    return " ".join(words)


def title_similarity(a: str | None, b: str | None) -> float:
    """0..1 similarity of two titles after :func:`canonical_title` (``Layer normalisation`` and ``Layer
    Normalization`` are identical)."""
    na, nb = canonical_title(a), canonical_title(b)
    if not na or not nb:
        return 0.0
    return fuzz.ratio(na, nb) / 100.0


class TitleDiff(BaseModel):
    """Content words that differ between a claimed and a found title (:func:`title_word_diff`)."""

    missing: list[str] = Field(default_factory=list)
    """Content words of the claimed title that the found title lacks."""
    extra: list[str] = Field(default_factory=list)
    """Content words of the found title that the claim lacks."""
    typos: list[tuple[str, str]] = Field(default_factory=list)
    """``(claimed, found)`` word pairs accepted as typos (a dropped, added or swapped letter)."""

    @property
    def same(self) -> bool:
        return not self.missing and not self.extra

    @property
    def size(self) -> int:
        """Number of differing words on the larger side (a substitution counts once)."""
        return max(len(self.missing), len(self.extra))


def _is_indel_or_swap(a: str, b: str) -> bool:
    """``a`` and ``b`` differ by exactly one dropped / added letter or one swap of adjacent letters —
    never by a substituted letter (which turns many words into other real words)."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) != len(b):
        return Levenshtein.distance(a, b, score_cutoff=1) == 1
    return OSA.distance(a, b, score_cutoff=1) == 1 and Levenshtein.distance(a, b, score_cutoff=2) == 2


def _negates(a: str, b: str) -> bool:
    """One word is the other with a negating prefix (``unsupervised`` / ``supervised``)."""
    short, long_ = sorted((a, b), key=len)
    return any(long_ == p + short for p in _NEGATION_PREFIXES)


def _typo(a: str, b: str) -> bool:
    if min(len(a), len(b)) < TYPO_MIN_LEN or a[0] != b[0] or not (a.isalpha() and b.isalpha()):
        return False
    return not _negates(a, b) and _is_indel_or_swap(a, b)


_INFLECTIONS = ("ing", "ed", "es", "er", "ers", "s", "d", "e", "")


def _inflection_base(word: str) -> set[str]:
    return {word[: len(word) - len(s)] for s in _INFLECTIONS if word.endswith(s) and len(word) - len(s) >= 3}


def is_spelling_variant(a: str, b: str) -> bool:
    """Two content words (comparison forms, :func:`title_words`) that cannot differ in meaning: the same
    word inflected differently (``learned`` / ``learning``) or with one dropped, added or swapped letter
    (``lerning``, ``ueber`` / ``uber``) — never a negating prefix (``entscheidbare`` / ``unentscheidbare``)
    and never a substituted letter or another word (``image`` / ``video``, ``structured`` /
    ``selective``). Used to accept a resolved identifier whose record's title differs only so."""
    if a == b:
        return True
    if not (a.isalpha() and b.isalpha()) or a[0] != b[0] or _negates(a, b):
        return False
    if _inflection_base(a) & _inflection_base(b):
        return True
    return min(len(a), len(b)) >= 4 and _is_indel_or_swap(a, b)


def _match_compounds(words: list[str], left: list[int], other: list[str], other_left: list[int]) -> None:
    """Match an unmatched word of ``other`` with 2-3 consecutive unmatched words of ``words`` that spell
    it (``pretraining`` = ``pre`` + ``training``); matched indices are removed from the ``*left`` lists."""
    for j in list(other_left):
        target = other[j]
        for n in (2, 3):
            hit = next(
                (
                    i
                    for i in range(len(words) - n + 1)
                    if all(i + k in left for k in range(n)) and "".join(words[i : i + n]) == target
                ),
                None,
            )
            if hit is not None:
                for k in range(n):
                    left.remove(hit + k)
                other_left.remove(j)
                break


def title_word_diff(claimed: str | None, found: str | None) -> TitleDiff:
    """Content-word difference of two titles (multiset, order ignored — word order is checked by the
    similarity threshold). Tolerated: plural/singular, British/American spelling, compounds written
    with or without a space or hyphen (``pre-training`` / ``pretraining``), an acronym that repeats the
    words before it (``Physics-Informed Neural Networks (PINNs)``), one dropped, added or swapped letter
    in words of at least :data:`TYPO_MIN_LEN` letters (``atention``; reported in ``typos``). Anything
    else — a substituted, added or dropped content word, a substituted letter — is a difference."""
    ta, tb = _title_tokens(claimed), _title_tokens(found)
    a, b = [t.word for t in ta], [t.word for t in tb]
    left_a, left_b = list(range(len(a))), list(range(len(b)))
    for i in list(left_a):
        j = next((j for j in left_b if b[j] == a[i]), None)
        if j is not None:
            left_a.remove(i)
            left_b.remove(j)
    _match_compounds(a, left_a, b, left_b)
    _match_compounds(b, left_b, a, left_a)
    typos: list[tuple[str, str]] = []
    for i in list(left_a):
        j = next((j for j in left_b if _typo(a[i], b[j])), None)
        if j is not None:
            left_a.remove(i)
            left_b.remove(j)
            typos.append((a[i], b[j]))
    return TitleDiff(
        missing=[a[i] for i in left_a if not ta[i].acronym],
        extra=[b[j] for j in left_b if not tb[j].acronym],
        typos=typos,
    )


def title_threshold(title: str | None) -> float:
    """Similarity threshold for a claimed title: stricter for short titles (:data:`SHORT_TITLE_THRESHOLDS`;
    acronyms that repeat earlier words are not counted)."""
    n = sum(1 for t in _title_tokens(title) if not t.acronym)
    for max_words, threshold in SHORT_TITLE_THRESHOLDS:
        if n <= max_words:
            return threshold
    return TITLE_THRESHOLD


_title_threshold = title_threshold  # check_candidate's parameter of the same name shadows it


# --- authors --------------------------------------------------------------------------------

_INITIAL_RE = re.compile(r"^(?:[A-Z]\.?-?){1,3}$")
#: Initials glued to a surname: ``N.Gomez``, ``J.-P.Sartre`` (a Crossref oddity).
_LEADING_INITIALS_RE = re.compile(r"^(?:[A-Z]\.-?\s*){1,3}(?=[^\W\d_]{2})")
#: Surnames shorter than this must match exactly; longer ones (both names) with the same first letter
#: tolerate :data:`FUZZY_SURNAME_MAX_EDITS` edits (a typo such as ``Vaswanl``).
FUZZY_SURNAME_MIN_LEN = 7
FUZZY_SURNAME_MAX_EDITS = 1
_SKIP_TOKENS = frozenset({"et", "al", "al.", "and", "&", "others"})
_CJK_RE = CJK_RE
_HAN_RUN_RE = re.compile(f"[{HAN_CLASS}]{{2,}}")


def _norm_name(text: str) -> str:
    return _NON_WORD.sub("", fold(_LEADING_INITIALS_RE.sub("", text.strip())))


def claimed_surname(author: str | Author) -> str | None:
    """Normalised surname of a claimed author: ``"Vaswani, A."``, ``"A. Vaswani"``, ``"Vaswani A"``,
    ``"Ashish Vaswani"`` → ``"vaswani"``. ``"et al."`` → ``None``."""
    if isinstance(author, Author):
        return _norm_name(author.family) if author.family else None
    text = " ".join(author.split())
    if not text or text.lower().strip(".") in {"et al", "others"}:
        return None
    if "," in text:
        family = text.split(",", 1)[0]
        return _norm_name(family) or None
    if _CJK_RE.search(text) and " " not in text:
        return _norm_name(text)
    tokens = [t for t in text.split(" ") if t.lower() not in _SKIP_TOKENS and not _INITIAL_RE.match(t)]
    if not tokens:
        return None
    return _norm_name(tokens[-1]) or None


def _found_names(author: Author) -> set[str]:
    names = set()
    if author.family:
        names.add(_norm_name(author.family))
        # last word of a multi-word family name ("van der Waals" → "waals")
        names.add(_norm_name(author.family.split(" ")[-1]))
    if author.family and author.given:
        names.add(_norm_name(author.family + author.given))
        names.add(_norm_name(author.given + author.family))
    # a CJK full name stored in one field next to its romanisation (Crossref records of Chinese
    # journals: given "孙毅", family "Sun Yi"; OpenAlex: display name "孙毅 Sun Yi"): every run of Han
    # characters is a name a CJK claim may give
    for part in (author.given, author.family):
        if part:
            names.update(_HAN_RUN_RE.findall(part))
    return {n for n in names if n}


def _names_match(claimed: str, name: str) -> bool:
    if claimed == name:
        return True
    if min(len(claimed), len(name)) < FUZZY_SURNAME_MIN_LEN or claimed[0] != name[0]:
        return False  # short names (Chen/Cheng, Yang/Yan, Lee/Klee) must be equal
    return (
        Levenshtein.distance(claimed, name, score_cutoff=FUZZY_SURNAME_MAX_EDITS) <= FUZZY_SURNAME_MAX_EDITS
    )


def surname_matches(claimed: str, found: Author) -> bool:
    """Accent-insensitive comparison of a normalised claimed surname with an author.

    Exact for surnames shorter than :data:`FUZZY_SURNAME_MIN_LEN` characters (common Chinese surnames
    differ by one letter: Chen/Cheng, Zhang/Zhan, Yang/Yan); longer surnames with the same first
    letter tolerate one edit (a typo such as ``Vaswanl``).
    Handles initials glued to the name (``"N.Gomez"``), particles (``"van der Waals"``) and CJK full
    names written without a space. Never a suffix match: ``Smith`` ≠ ``Goldsmith``.
    """
    if not claimed:
        return False
    return any(_names_match(claimed, name) for name in _found_names(found))


_BARE_LETTER_RE = re.compile(r"^[A-Z]$")


def _claimed_surnames(author: str | Author) -> list[str]:
    """:func:`claimed_surname` plus, for a name ending in a bare capital letter (``"Weinan E"``), that
    letter: a one-letter surname reads like an initial (``"Smith J"``), so both readings are tried."""
    primary = claimed_surname(author)
    out = [primary] if primary else []
    if isinstance(author, str) and "," not in author:
        tokens = author.split()
        if len(tokens) >= 2 and _BARE_LETTER_RE.match(tokens[-1]):
            out.append(tokens[-1].casefold())
    return out


def _claim_matches(author: str | Author, found: Author) -> bool:
    return any(surname_matches(s, found) for s in _claimed_surnames(author))


def first_author_matches(claimed: Sequence[str | Author], found: Sequence[Author]) -> bool | None:
    """The first claimed author (with a surname) is among the first :data:`FIRST_AUTHOR_POSITIONS`
    authors of ``found``; ``None`` when there is nothing to compare."""
    first = next((a for a in claimed if _claimed_surnames(a)), None)
    if first is None or not found:
        return None
    return any(_claim_matches(first, f) for f in found[:FIRST_AUTHOR_POSITIONS])


def author_overlap(claimed: Sequence[str | Author], found: Sequence[Author]) -> float | None:
    """Fraction of claimed surnames found among ``found`` authors; ``None`` when nothing to compare."""
    named = [a for a in claimed if _claimed_surnames(a)]
    if not named or not found:
        return None
    hits = sum(1 for a in named if any(_claim_matches(a, f) for f in found))
    return hits / len(named)


# --- candidate checks -----------------------------------------------------------------------


class CandidateCheck(BaseModel):
    """Result of comparing a claimed reference with one candidate :class:`Work`."""

    title_score: float | None = None
    title_threshold: float | None = None
    """Similarity threshold applied to this claimed title (:func:`title_threshold`)."""
    title_missing: list[str] = Field(default_factory=list)
    """Content words of the claimed title missing from the candidate's (:func:`title_word_diff`)."""
    title_extra: list[str] = Field(default_factory=list)
    """Content words of the candidate's title that the claim lacks."""
    title_typos: list[tuple[str, str]] = Field(default_factory=list)
    """``(claimed, found)`` words accepted as typos (the title rule passed; worth a warning)."""
    author_overlap: float | None = None
    first_author: bool | None = None
    """The claimed first author is one of the candidate's first authors (:func:`first_author_matches`)."""
    year_delta: int | None = None
    """Candidate's (preferred) year minus the claimed year."""
    year_discrepancy: bool = False
    """The year rule passed, but the claimed year is not the record's own year (±1): another service's
    year (:attr:`Work.years <orange_core.literature.model.Work.years>`), or the record's year is a
    digitisation year (:func:`publication_years`)."""
    years: list[int] = Field(default_factory=list)
    """The publication years the claimed year was compared with (when a year was claimed): the work's
    known years without digitisation years (:data:`MAX_YEAR_SPREAD`)."""
    failures: list[str] = Field(default_factory=list)
    """Failed rules: ``title``, ``authors``, ``year``."""
    unchecked: list[str] = Field(default_factory=list)
    """Rules that could not be checked because the candidate lacks the data (``authors``, ``year``)."""

    @property
    def passed(self) -> bool:
        return not self.failures

    @property
    def title_words_differ(self) -> bool:
        return bool(self.title_missing or self.title_extra)


def publication_years(work: Work) -> tuple[int | None, list[int]]:
    """``(preferred year, accepted years)`` of ``work`` for the year rule.

    Accepted: every year the services report (:meth:`Work.known_years
    <orange_core.literature.model.Work.known_years>`) that is not more than :data:`MAX_YEAR_SPREAD`
    years after the earliest year a registry dates the published version with (``Work.dated_years``):
    a later year is a digitisation, re-deposit or indexing date. Earlier years (a preprint, online
    first) are kept. The preferred year is the record's own year if it is accepted, else the earliest
    dated year."""
    known = work.known_years()
    if not known:
        return None, []
    anchor = min(work.dated_years) if work.dated_years else None
    accepted = [y for y in known if anchor is None or y <= anchor + MAX_YEAR_SPREAD]
    preferred = work.year if work.year in accepted else (anchor if anchor is not None else accepted[0])
    return preferred, accepted


def check_candidate(
    work: Work,
    *,
    title: str | None = None,
    authors: Sequence[str | Author] | None = None,
    year: int | None = None,
    title_threshold: float | None = None,
    author_threshold: float = AUTHOR_OVERLAP_THRESHOLD,
    year_tolerance: int = YEAR_TOLERANCE,
) -> CandidateCheck:
    """Apply the citation-gate rules to ``work``; claimed fields that are ``None`` are not checked.

    ``title_threshold`` overrides the length-dependent similarity threshold; the content-word rule
    applies regardless."""
    check = CandidateCheck()
    if title:
        threshold = title_threshold if title_threshold is not None else _title_threshold(title)
        check.title_threshold = threshold
        check.title_score = round(title_similarity(title, work.title), 4)
        diff = title_word_diff(title, work.title)
        check.title_missing, check.title_extra, check.title_typos = diff.missing, diff.extra, diff.typos
        if check.title_score < threshold or not diff.same:
            check.failures.append("title")
    if authors:
        overlap = author_overlap(authors, work.authors)
        check.author_overlap = None if overlap is None else round(overlap, 4)
        if overlap is None:
            if any(claimed_surname(a) for a in authors):
                check.unchecked.append("authors")
        else:
            check.first_author = first_author_matches(authors, work.authors)
            if overlap < author_threshold or check.first_author is False:
                check.failures.append("authors")
    if year is not None:
        preferred, accepted = publication_years(work)
        if preferred is None:
            check.unchecked.append("year")
        else:
            check.years = accepted
            check.year_delta = preferred - year
            if abs(check.year_delta) > year_tolerance and not any(
                abs(y - year) <= year_tolerance for y in accepted
            ):
                check.failures.append("year")
            elif work.year is not None and abs(work.year - year) > year_tolerance:
                # passes, but not on the record's own year (another service's, or the record's year is
                # a digitisation year): worth a warning
                check.year_discrepancy = True
    return check


# --- de-duplication -------------------------------------------------------------------------


def _is_preprint_record(work: Work) -> bool:
    return work.type is WorkType.PREPRINT or work.ids.arxiv is not None


def ids_conflict(a: Work, b: Work) -> bool:
    """Two records cannot be the same work: different real DOIs, different arXiv ids, different PMIDs,
    or — when neither is a preprint record — different OpenAlex ids, dblp keys or OpenReview forum ids.

    A service keeps one record per published work, so two published records with different ids of the
    same scheme are two works (``Deep learning`` by LeCun et al. 2015 vs. Goodfellow et al. 2016). A
    preprint and its published version may have separate records in one service (dblp's CoRR record
    next to the proceedings record), so preprint records are exempt.
    """
    da, db = a.ids.doi, b.ids.doi
    if da and db and da != db and not is_arxiv_doi(da) and not is_arxiv_doi(db):
        return True
    if a.ids.arxiv and b.ids.arxiv and a.ids.arxiv != b.ids.arxiv:
        return True
    if a.ids.pmid and b.ids.pmid and a.ids.pmid != b.ids.pmid:
        return True
    if _is_preprint_record(a) or _is_preprint_record(b):
        return False
    if a.ids.openalex and b.ids.openalex and a.ids.openalex != b.ids.openalex:
        return True
    if a.ids.openreview and b.ids.openreview and a.ids.openreview != b.ids.openreview:
        return True
    return bool(a.ids.dblp and b.ids.dblp and a.ids.dblp != b.ids.dblp)


def authors_compatible(a: Work, b: Work) -> bool:
    """``True`` unless both records list authors and they clearly differ: the first author of either
    record must appear in the other's list, or half of either list's surnames must."""
    if not a.authors or not b.authors:
        return True
    for x, y in ((a, b), (b, a)):
        first = author_overlap(x.authors[:1], y.authors)
        if first:
            return True
        overlap = author_overlap(x.authors, y.authors)
        if overlap is not None and overlap >= AUTHOR_OVERLAP_THRESHOLD:
            return True
    return False


def same_work(a: Work, b: Work, *, title_threshold: float = DEDUPE_TITLE_THRESHOLD) -> bool:
    """Shared identifier, or (no conflicting identifiers and) near-identical title with year ±1 and
    compatible authors (generic titles such as "Introduction" or "Deep learning" are shared by
    different works)."""
    if set(a.aliases()) & set(b.aliases()):
        return True
    if ids_conflict(a, b):
        return False
    if title_similarity(a.title, b.title) < title_threshold:
        return False
    if a.year is not None and b.year is not None and abs(a.year - b.year) > YEAR_TOLERANCE:
        return False
    return authors_compatible(a, b)


def group_duplicates(works: Sequence[Work]) -> list[list[int]]:
    """Group indices of ``works`` that describe the same work (order of first appearance kept).

    Identifier matches are transitive (union-find); a title-only match joins a record to an existing
    group when it matches any member and conflicts with none.
    """
    parent = list(range(len(works)))

    def find(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def union(i: int, j: int) -> None:
        ri, rj = find(i), find(j)
        if ri != rj:
            parent[max(ri, rj)] = min(ri, rj)

    by_alias: dict[str, int] = {}
    for i, w in enumerate(works):
        for alias in w.aliases():
            if alias in by_alias:
                union(i, by_alias[alias])
            else:
                by_alias[alias] = i
    # fuzzy pass (title + year, no conflicting ids within the target group)
    for i, w in enumerate(works):
        for j in range(i):
            if find(i) == find(j):
                continue
            if not same_work(w, works[j]):
                continue
            members = [k for k in range(len(works)) if find(k) in (find(j), find(i))]
            if any(ids_conflict(works[a], works[b]) for a in members for b in members if a < b):
                continue
            union(i, j)
    groups: dict[int, list[int]] = {}
    for i in range(len(works)):
        groups.setdefault(find(i), []).append(i)
    return sorted(groups.values(), key=lambda g: g[0])
