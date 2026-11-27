"""Fuzzy matching: titles, author surnames, years; candidate checks and de-duplication.

The verification rules of the citation gate (plan §5.11) live here so that the connectors (Crossref's
strict bibliographic match), the service and tests share one definition:

* title similarity ``>= 0.9`` (rapidfuzz ratio on normalised titles);
* author surname overlap ``>= 0.5`` of the claimed surnames (accent-insensitive; surnames shorter than
  7 letters must match exactly — ``Chen`` ≠ ``Cheng``, ``Yang`` ≠ ``Yan`` — longer ones tolerate one
  typo; never a suffix match — ``Smith`` ≠ ``Goldsmith``);
* year within ``±1`` (preprint vs. proceedings year).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from rapidfuzz.distance import Levenshtein

from orange_core.literature._text import CJK_RE
from orange_core.literature.identifiers import is_arxiv_doi
from orange_core.literature.model import Author, Work, WorkType

__all__ = [
    "AUTHOR_OVERLAP_THRESHOLD",
    "DEDUPE_TITLE_THRESHOLD",
    "TITLE_THRESHOLD",
    "YEAR_TOLERANCE",
    "CandidateCheck",
    "author_overlap",
    "authors_compatible",
    "check_candidate",
    "claimed_surname",
    "fold",
    "group_duplicates",
    "ids_conflict",
    "normalize_title",
    "same_work",
    "surname_matches",
    "title_similarity",
]

TITLE_THRESHOLD = 0.9
AUTHOR_OVERLAP_THRESHOLD = 0.5
YEAR_TOLERANCE = 1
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


def title_similarity(a: str | None, b: str | None) -> float:
    """0..1 similarity of two titles after :func:`normalize_title`."""
    na, nb = normalize_title(a), normalize_title(b)
    if not na or not nb:
        return 0.0
    return fuzz.ratio(na, nb) / 100.0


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


def author_overlap(claimed: Sequence[str | Author], found: Sequence[Author]) -> float | None:
    """Fraction of claimed surnames found among ``found`` authors; ``None`` when nothing to compare."""
    surnames = [s for s in (claimed_surname(a) for a in claimed) if s]
    if not surnames or not found:
        return None
    hits = sum(1 for s in surnames if any(surname_matches(s, f) for f in found))
    return hits / len(surnames)


# --- candidate checks -----------------------------------------------------------------------


class CandidateCheck(BaseModel):
    """Result of comparing a claimed reference with one candidate :class:`Work`."""

    title_score: float | None = None
    author_overlap: float | None = None
    year_delta: int | None = None
    failures: list[str] = Field(default_factory=list)
    """Failed rules: ``title``, ``authors``, ``year``."""
    unchecked: list[str] = Field(default_factory=list)
    """Rules that could not be checked because the candidate lacks the data (``authors``, ``year``)."""

    @property
    def passed(self) -> bool:
        return not self.failures


def check_candidate(
    work: Work,
    *,
    title: str | None = None,
    authors: Sequence[str | Author] | None = None,
    year: int | None = None,
    title_threshold: float = TITLE_THRESHOLD,
    author_threshold: float = AUTHOR_OVERLAP_THRESHOLD,
    year_tolerance: int = YEAR_TOLERANCE,
) -> CandidateCheck:
    """Apply the citation-gate rules to ``work``; claimed fields that are ``None`` are not checked."""
    check = CandidateCheck()
    if title:
        check.title_score = round(title_similarity(title, work.title), 4)
        if check.title_score < title_threshold:
            check.failures.append("title")
    if authors:
        overlap = author_overlap(authors, work.authors)
        check.author_overlap = None if overlap is None else round(overlap, 4)
        if overlap is None:
            if any(claimed_surname(a) for a in authors):
                check.unchecked.append("authors")
        elif overlap < author_threshold:
            check.failures.append("authors")
    if year is not None:
        if work.year is None:
            check.unchecked.append("year")
        else:
            check.year_delta = work.year - year
            if abs(check.year_delta) > year_tolerance:
                check.failures.append("year")
    return check


# --- de-duplication -------------------------------------------------------------------------


def _is_preprint_record(work: Work) -> bool:
    return work.type is WorkType.PREPRINT or work.ids.arxiv is not None


def ids_conflict(a: Work, b: Work) -> bool:
    """Two records cannot be the same work: different real DOIs, different arXiv ids, or — when
    neither is a preprint record — different OpenAlex ids or different dblp keys.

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
    if _is_preprint_record(a) or _is_preprint_record(b):
        return False
    if a.ids.openalex and b.ids.openalex and a.ids.openalex != b.ids.openalex:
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
