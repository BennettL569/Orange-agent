"""The normalised literature record: :class:`Work` (one paper, merged across services).

Every connector maps its native payload to :class:`Work`; the service merges records describing the
same paper (:func:`merge_works`). ``Work.key`` is the canonical key (see
:mod:`orange_core.literature.identifiers`) and is derived from ``ids`` — it is never stored
independently, so it cannot drift from the identifiers.
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from collections.abc import Iterable, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_validator, model_validator

from orange_core.clock import utcnow
from orange_core.literature._text import CJK_RE
from orange_core.literature.identifiers import (
    arxiv_doi,
    arxiv_id_from_doi,
    canonical_key,
    is_arxiv_doi,
    normalize_arxiv_id,
    normalize_dblp_key,
    normalize_doi,
    normalize_openalex_id,
    normalize_openreview_id,
    normalize_orcid,
    normalize_pmid,
)
from orange_core.literature.terms import AbstractProfile
from orange_core.shared_types import WorkRef

__all__ = [
    "SOURCE_PRIORITY",
    "Author",
    "RetractionNotice",
    "RetractionStatus",
    "Work",
    "WorkIds",
    "WorkType",
    "clean_text",
    "merge_works",
    "reconstruct_abstract",
]

#: Field-preference order when records from several services are merged (OpenCitations' titles are
#: title-cased, so it comes after arXiv).
SOURCE_PRIORITY: tuple[str, ...] = (
    "openalex",
    "crossref",
    "datacite",
    "dblp",
    "europepmc",
    "semantic_scholar",
    "openreview",
    "arxiv",
    "opencitations",
    "unpaywall",
)


class WorkType(StrEnum):
    """Normalised publication type (services use different vocabularies)."""

    JOURNAL_ARTICLE = "journal-article"
    CONFERENCE_PAPER = "conference-paper"
    PREPRINT = "preprint"
    BOOK = "book"
    BOOK_CHAPTER = "book-chapter"
    DISSERTATION = "dissertation"
    DATASET = "dataset"
    SOFTWARE = "software"
    REPORT = "report"
    REVIEW = "review"
    OTHER = "other"


def clean_text(value: str | None) -> str | None:
    """Collapse whitespace (arXiv titles contain newlines); ``None`` for empty strings."""
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


# --- authors --------------------------------------------------------------------------------

_PARTICLES = frozenset(
    {
        "van",
        "von",
        "der",
        "den",
        "de",
        "del",
        "della",
        "di",
        "da",
        "dos",
        "das",
        "du",
        "la",
        "le",
        "ter",
        "ten",
        "bin",
        "al",
        "el",
    }
)
_SUFFIXES = frozenset({"jr", "jr.", "sr", "sr.", "ii", "iii", "iv"})
_ORG_WORDS = re.compile(
    r"\b(collaboration|consortium|group|team|committee|editors|organi[sz]ation|institute|university|"
    r"laboratory|association|society|council|project|initiative|network|foundation|working)\b",
    re.IGNORECASE,
)
_CJK_RE = CJK_RE
_CN_COMPOUND_SURNAMES = frozenset(
    {
        "欧阳",
        "司马",
        "诸葛",
        "上官",
        "东方",
        "皇甫",
        "尉迟",
        "公孙",
        "慕容",
        "长孙",
        "宇文",
        "司徒",
        "夏侯",
        "令狐",
        "端木",
    }
)
_DBLP_HOMONYM_RE = re.compile(r"\s+\d{4}$")


class Author(BaseModel):
    """One author. Organisations ("The ATLAS Collaboration") have only ``family``."""

    model_config = ConfigDict(extra="ignore")

    family: str | None = None
    given: str | None = None
    orcid: str | None = None
    """Bare ORCID iD (``0000-0002-7794-2085``)."""

    @field_validator("family", "given", mode="before")
    @classmethod
    def _clean(cls, v: Any) -> str | None:
        return clean_text(v) if isinstance(v, str) else v

    @field_validator("orcid", mode="before")
    @classmethod
    def _orcid(cls, v: Any) -> str | None:
        return normalize_orcid(v) if isinstance(v, str) else None

    @property
    def display_name(self) -> str:
        if self.given and self.family:
            if _CJK_RE.search(self.family):
                return f"{self.family}{self.given}"
            return f"{self.given} {self.family}"
        return self.family or self.given or ""

    @property
    def is_organization(self) -> bool:
        return (
            not self.given
            and bool(self.family)
            and (" " in self.family or bool(_ORG_WORDS.search(self.family)))
        )

    @classmethod
    def parse(cls, name: str, *, orcid: str | None = None) -> Author:
        """Split a display name: ``"Ashish Vaswani"``, ``"Brown, Tom B."``, ``"Ludwig van Beethoven"``,
        ``"The ATLAS Collaboration"`` (organisation), ``"张三"`` (CJK, surname first), dblp's
        ``"Wei Wang 0001"`` (homonym number dropped)."""
        text = clean_text(name) or ""
        text = _DBLP_HOMONYM_RE.sub("", text)
        if not text:
            return cls(orcid=orcid)
        if _ORG_WORDS.search(text):
            return cls(family=text, orcid=orcid)
        if "," in text:
            family, _, given = text.partition(",")
            return cls(family=family.strip() or None, given=given.strip() or None, orcid=orcid)
        if _CJK_RE.search(text) and " " not in text:
            cut = 2 if text[:2] in _CN_COMPOUND_SURNAMES and len(text) > 2 else 1
            if len(text) == 1:
                return cls(family=text, orcid=orcid)
            return cls(family=text[:cut], given=text[cut:], orcid=orcid)
        tokens = text.split(" ")
        suffix: list[str] = []
        while len(tokens) > 2 and tokens[-1].lower().rstrip(",") in _SUFFIXES:
            suffix.insert(0, tokens.pop())
        if len(tokens) == 1:
            return cls(family=tokens[0], orcid=orcid)
        # family = last token plus any lower-case particles directly before it ("van der Waals")
        i = len(tokens) - 1
        while i > 1 and tokens[i - 1].lower() in _PARTICLES and tokens[i - 1][:1].islower():
            i -= 1
        given = " ".join(tokens[:i])
        family = " ".join(tokens[i:])
        if suffix:
            given = f"{given} {' '.join(suffix)}" if given else " ".join(suffix)
        return cls(family=family, given=given or None, orcid=orcid)


# --- identifiers ----------------------------------------------------------------------------


class WorkIds(BaseModel):
    """Identifiers of a work, normalised on input (invalid values become ``None``)."""

    model_config = ConfigDict(extra="ignore")

    doi: str | None = None
    """Lower-cased bare DOI (may be arXiv's DataCite DOI ``10.48550/arxiv.<id>``)."""
    arxiv: str | None = None
    """arXiv id without version."""
    openalex: str | None = None
    """OpenAlex work id (``W…``)."""
    dblp: str | None = None
    """dblp record key (``conf/nips/VaswaniSPUJGKP17``)."""
    pmid: str | None = None
    """PubMed id (Europe PMC / PubMed records)."""
    openreview: str | None = None
    """OpenReview forum id (``gbxhesw4UH``)."""

    @field_validator("doi", mode="before")
    @classmethod
    def _doi(cls, v: Any) -> str | None:
        return normalize_doi(v) if isinstance(v, str) else None

    @field_validator("arxiv", mode="before")
    @classmethod
    def _arxiv(cls, v: Any) -> str | None:
        return normalize_arxiv_id(v) if isinstance(v, str) else None

    @field_validator("openalex", mode="before")
    @classmethod
    def _openalex(cls, v: Any) -> str | None:
        return normalize_openalex_id(v) if isinstance(v, str) else None

    @field_validator("dblp", mode="before")
    @classmethod
    def _dblp(cls, v: Any) -> str | None:
        return normalize_dblp_key(v) if isinstance(v, str) else None

    @field_validator("pmid", mode="before")
    @classmethod
    def _pmid(cls, v: Any) -> str | None:
        if isinstance(v, int) and not isinstance(v, bool):
            v = str(v)
        return normalize_pmid(v) if isinstance(v, str) else None

    @field_validator("openreview", mode="before")
    @classmethod
    def _openreview(cls, v: Any) -> str | None:
        return normalize_openreview_id(v) if isinstance(v, str) else None

    @model_validator(mode="after")
    def _arxiv_from_doi(self) -> WorkIds:
        if self.arxiv is None and (arx := arxiv_id_from_doi(self.doi)):
            self.arxiv = arx
        return self

    def key(self) -> str | None:
        return canonical_key(
            doi=self.doi,
            arxiv=self.arxiv,
            openalex=self.openalex,
            dblp=self.dblp,
            pmid=self.pmid,
            openreview=self.openreview,
        )

    def aliases(self) -> list[str]:
        """Every key under which this work can be found (canonical key first)."""
        out: list[str] = []
        canonical = self.key()
        if canonical:
            out.append(canonical)
        if self.doi and not is_arxiv_doi(self.doi):
            out.append(f"doi:{self.doi}")
        if self.arxiv:
            out.extend([f"arxiv:{self.arxiv}", f"doi:{arxiv_doi(self.arxiv)}"])
        if self.openalex:
            out.append(f"openalex:{self.openalex}")
        if self.dblp:
            out.append(f"dblp:{self.dblp}")
        if self.pmid:
            out.append(f"pmid:{self.pmid}")
        if self.openreview:
            out.append(f"openreview:{self.openreview}")
        return list(dict.fromkeys(out))

    def merged_with(self, other: WorkIds) -> WorkIds:
        """Fill missing identifiers from ``other``; a real (non-arXiv) DOI beats arXiv's DataCite DOI."""
        doi = self.doi
        if other.doi and (doi is None or (is_arxiv_doi(doi) and not is_arxiv_doi(other.doi))):
            doi = other.doi
        return WorkIds(
            doi=doi,
            arxiv=self.arxiv or other.arxiv,
            openalex=self.openalex or other.openalex,
            dblp=self.dblp or other.dblp,
            pmid=self.pmid or other.pmid,
            openreview=self.openreview or other.openreview,
        )


# --- work -----------------------------------------------------------------------------------


class Work(BaseModel):
    """A published work as returned by (and merged across) literature services."""

    model_config = ConfigDict(extra="ignore")

    ids: WorkIds
    title: str
    authors: list[Author] = Field(default_factory=list)
    year: int | None = None
    """Preferred publication year (the record's own; after a merge, the preferred service's)."""
    years: list[int] = Field(default_factory=list)
    """Every publication year the services report for this work, ascending: Crossref issued / print /
    online-first / posted / event dates (and the year in an event name such as IJCNN'91), OpenAlex
    ``publication_year``, dblp year, arXiv first version. Not DOI registration dates, and not a
    Crossref ``published-online`` date years after the print one (back-file digitisation). Empty when no
    service gave a dated publication (``year`` may then come from a weaker source)."""
    dated_years: list[int] = Field(default_factory=list)
    """The subset of :attr:`years` that a registry dates the *published version* with: Crossref issued /
    print / online-first / event years of a non-preprint record and dblp's year of a non-preprint
    record — not arXiv versions, Crossref ``posted`` dates or OpenAlex's ``publication_year`` (which
    may be a preprint's or a digitisation year). The earliest of them bounds the other years: a year
    reported more than :data:`~orange_core.literature.matching.MAX_YEAR_SPREAD` years later is not
    accepted as the work's year (:func:`~orange_core.literature.matching.publication_years`)."""
    venue: str | None = None
    """Venue name (journal / proceedings / ``arXiv``); for OpenAlex the primary location's source."""
    type: WorkType | None = None
    abstract: str | None = None
    abstract_profile: AbstractProfile | None = None
    """What the local ordering may read of an abstract the record does not carry as text
    (:mod:`~orange_core.literature.terms`): set only from a stored profile in a record, which no
    literature service sends — Orange's sanitised eval fixtures carry one in place of each abstract. The
    text, when present, always wins (:attr:`text_profile`)."""
    cited_by: int | None = None
    url: str | None = None
    """Landing page."""
    oa_pdf_url: str | None = None
    """Open-access PDF, if any service knows one."""
    topics: list[str] = Field(default_factory=list)
    retracted: bool | None = None
    """``True`` retracted/withdrawn, ``False`` checked and not retracted, ``None`` unknown."""
    sources_seen: list[str] = Field(default_factory=list)
    """Services that returned this work (``openalex``, ``crossref``, ``arxiv``, ``dblp``)."""
    retrieved_at: datetime = Field(default_factory=utcnow)

    @field_validator("title", mode="before")
    @classmethod
    def _title(cls, v: Any) -> Any:
        return clean_text(v) or "" if isinstance(v, str) or v is None else v

    @field_validator("venue", "abstract", "url", "oa_pdf_url", mode="before")
    @classmethod
    def _text(cls, v: Any) -> Any:
        return clean_text(v) if isinstance(v, str) else v

    @field_validator("type", mode="before")
    @classmethod
    def _type(cls, v: Any) -> Any:
        if isinstance(v, str) and v not in WorkType._value2member_map_:
            return WorkType.OTHER
        return v

    @field_validator("years", "dated_years", mode="before")
    @classmethod
    def _years(cls, v: Any) -> Any:
        if isinstance(v, list | tuple | set):
            return sorted({int(y) for y in v if isinstance(y, int) and not isinstance(y, bool)})
        return v

    @model_validator(mode="after")
    def _needs_identifier(self) -> Work:
        if self.ids.key() is None:
            raise ValueError("a Work needs at least one identifier (doi, arxiv, openalex or dblp)")
        return self

    @property
    def text_profile(self) -> AbstractProfile | None:
        """The abstract as the local ordering reads it: the profile of :attr:`abstract` when the record
        carries the text (every term, keys = terms; built here, never stored), else the record's stored
        :attr:`abstract_profile`, else ``None``."""
        if self.abstract:
            return AbstractProfile.from_text(self.abstract)
        return self.abstract_profile

    def known_years(self) -> list[int]:
        """``years`` plus ``year``, ascending (what the citation gate compares a claimed year with)."""
        return sorted({*self.years, *([self.year] if self.year is not None else [])})

    @computed_field  # type: ignore[prop-decorator]
    @property
    def key(self) -> str:
        """Canonical key (DOI > arXiv > OpenAlex > dblp > PMID > OpenReview)."""
        key = self.ids.key()
        assert key is not None  # guaranteed by _needs_identifier
        return key

    def aliases(self) -> list[str]:
        return self.ids.aliases()

    @property
    def first_author_family(self) -> str | None:
        return self.authors[0].family if self.authors else None

    def to_work_ref(self, *, verified: bool = False, differences: dict[str, str] | None = None) -> WorkRef:
        """Shared :class:`~orange_core.shared_types.WorkRef`.

        ``verified`` defaults to ``False`` like ``WorkRef`` itself: a :class:`Work` may be rebuilt from
        an unverified library item (:func:`~orange_core.literature.library.csl_to_work`). Pass
        ``verified=True`` only after a successful check (``VerificationResult.verified``), or use
        :meth:`LibraryEntry.to_work_ref <orange_core.literature.library.LibraryEntry.to_work_ref>`.
        """
        return WorkRef(
            key=self.key,
            title=self.title,
            year=self.year,
            venue=self.venue,
            url=self.url,
            verified=verified,
            differences=dict(differences or {}),
        )


def reconstruct_abstract(inverted: dict[str, list[int]] | None) -> str | None:
    """Rebuild an abstract from OpenAlex's ``abstract_inverted_index`` (``None`` when absent/empty)."""
    if not inverted:
        return None
    positions: dict[int, str] = {}
    for word, idxs in inverted.items():
        for i in idxs or ():
            if isinstance(i, int):
                positions[i] = word
    if not positions:
        return None
    return clean_text(" ".join(positions[i] for i in sorted(positions)))


# --- merging --------------------------------------------------------------------------------


def _priority(work: Work) -> int:
    ranks = [SOURCE_PRIORITY.index(s) for s in work.sources_seen if s in SOURCE_PRIORITY]
    return min(ranks) if ranks else len(SOURCE_PRIORITY)


def _first(values: Iterable[Any]) -> Any:
    for v in values:
        if v not in (None, "", []):
            return v
    return None


def _strip_accents(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def merge_works(works: Sequence[Work]) -> Work:
    """Merge records of the *same* work from several services into one.

    Field preference follows :data:`SOURCE_PRIORITY` (OpenAlex, Crossref, DataCite, dblp, …); identifiers,
    topics and ``sources_seen`` are unions; ``cited_by`` is the maximum; ``retracted`` is ``True`` if any
    service says so, else ``False`` if any service checked, else ``None``. A real venue beats ``arXiv``.
    """
    if not works:
        raise ValueError("merge_works needs at least one work")
    if len(works) == 1:
        return works[0]
    ordered = sorted(works, key=_priority)
    ids = ordered[0].ids
    for w in ordered[1:]:
        ids = ids.merged_with(w.ids)
    venues = [w.venue for w in ordered if w.venue]
    venue = next((v for v in venues if v.strip().lower() != "arxiv"), venues[0] if venues else None)
    # authors: prefer the preferred source's list unless another has strictly more names
    authors = _first(w.authors for w in ordered) or []
    for w in ordered:
        if len(w.authors) > len(authors):
            authors = w.authors
    authors = _copy_orcids(authors, ordered)
    flags = [w.retracted for w in ordered]
    retracted = True if any(f is True for f in flags) else (False if any(f is False for f in flags) else None)
    cited = [w.cited_by for w in ordered if w.cited_by is not None]
    topics = list(dict.fromkeys(t for w in ordered for t in w.topics))
    seen = list(dict.fromkeys(s for w in works for s in w.sources_seen))
    # the abstract (text, or a stored profile in its place) of the first record that has one: a replay
    # of profiles picks the same record as the live run that saw the texts
    carrier = next((w for w in ordered if w.abstract or w.abstract_profile is not None), None)
    abstract = carrier.abstract if carrier is not None else None
    return Work(
        ids=ids,
        title=_first(w.title for w in ordered) or ordered[0].title,
        authors=authors,
        year=_first(w.year for w in ordered),
        # a service record with a year but no ``years`` has only a weak year (Crossref: the DOI
        # registration date): it stays the record's display year but is not a publication year
        years=sorted(
            {y for w in ordered for y in (w.years if w.years or w.sources_seen else w.known_years())}
        ),
        dated_years=sorted({y for w in ordered for y in w.dated_years}),
        venue=venue,
        type=_merged_type(ordered),
        abstract=abstract,
        abstract_profile=carrier.abstract_profile if carrier is not None and not abstract else None,
        cited_by=max(cited) if cited else None,
        url=_first(w.url for w in ordered),
        oa_pdf_url=_first(w.oa_pdf_url for w in ordered),
        topics=topics,
        retracted=retracted,
        sources_seen=seen,
        retrieved_at=max(w.retrieved_at for w in ordered),
    )


def _orcid_key(author: Author) -> tuple[str, str] | None:
    """(folded family name, first letter of the folded given name) — ``None`` without a family name."""
    if not author.family:
        return None
    given = _strip_accents(author.given or "").casefold().lstrip(" .-'")
    return _strip_accents(author.family).casefold(), given[:1]


def _copy_orcids(authors: list[Author], records: Sequence[Work]) -> list[Author]:
    """Fill missing ORCIDs from other records — only when the author is unambiguous.

    Authors are matched by family name *and* given-name initial; a key shared by two authors of one
    list (``Wang Wei`` / ``Wang Wan``) or mapped to two different ORCIDs is never used, so co-authors
    with the same surname never receive each other's ORCID.
    """
    target_counts = Counter(k for k in (_orcid_key(a) for a in authors) if k)
    found: dict[tuple[str, str], set[str]] = {}
    for w in records:
        counts = Counter(k for k in (_orcid_key(a) for a in w.authors) if k)
        for a in w.authors:
            key = _orcid_key(a)
            if a.orcid and key and counts[key] == 1:
                found.setdefault(key, set()).add(a.orcid)
    out: list[Author] = []
    for a in authors:
        key = _orcid_key(a)
        candidates = found.get(key, set()) if key else set()
        if a.orcid or key is None or target_counts[key] != 1 or len(candidates) != 1:
            out.append(a)
        else:
            out.append(a.model_copy(update={"orcid": next(iter(candidates))}))
    return out


def _merged_type(ordered: Sequence[Work]) -> WorkType | None:
    types = [w.type for w in ordered if w.type is not None]
    published = [t for t in types if t not in (WorkType.PREPRINT, WorkType.OTHER)]
    return published[0] if published else (types[0] if types else None)


# --- retraction status ----------------------------------------------------------------------


class RetractionNotice(BaseModel):
    """One editorial update attached to a work (Crossref ``updated-by``; Retraction Watch data)."""

    type: str
    """``retraction``, ``withdrawal``, ``removal``, ``expression_of_concern``, ``correction`` …"""
    notice_doi: str | None = None
    source: str | None = None
    """``retraction-watch`` or ``publisher`` (Crossref), ``openalex``, ``pubmed`` (Europe PMC)."""
    date: str | None = None


class RetractionStatus(BaseModel):
    """Retraction check of one DOI (and/or PubMed id). ``retracted`` is ``None`` when no service could
    tell."""

    doi: str = ""
    """The DOI checked (empty when the work has only a PubMed id)."""
    pmid: str | None = None
    """The PubMed id Europe PMC was asked about, if any (PubMed's ``Retracted Publication`` flag)."""
    retracted: bool | None = None
    notices: list[RetractionNotice] = Field(default_factory=list)
    """Retraction / withdrawal / removal notices."""
    concerns: list[RetractionNotice] = Field(default_factory=list)
    """Expressions of concern (a warning, not a retraction)."""
    checked_via: str | None = None
    error: str | None = None
    """Error code when a service failed and the answer is therefore unknown."""
    fetched_at: datetime | None = None
    """When the oldest service answer this status relies on was fetched (a cached answer keeps the time
    it was fetched); ``None`` when unknown."""
