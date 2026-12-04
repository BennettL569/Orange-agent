"""DataCite connector (``https://api.datacite.org``): records of the DOIs DataCite registers — Zenodo,
Figshare, Dryad, institutional repositories, software and datasets, many preprint servers.

Orange asks DataCite only about a DOI that ``https://doi.org/ra/<doi>`` names DataCite for, after
Crossref and OpenAlex did not know it (:meth:`~orange_core.literature.service.LiteratureService.get`,
the citation gate and the DOI cross-check). ``GET /dois/<doi>`` answers the record, 404 when DataCite
does not hold the DOI. Only the DOI is sent; no contact address, no key.

Quirks (verified 2026-12-04): Zenodo puts whole names into ``familyName`` without a ``givenName``;
``publisher`` is a string (``{"name": …}`` with ``publisher=true``); the documented limit is 3,000
requests per 5 minutes per IP address — Orange sends at most 2 a second.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote

from orange_core.clock import utcnow
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, normalize_arxiv_id, normalize_doi
from orange_core.literature.model import Author, Work, WorkIds, WorkType, clean_text

__all__ = ["DATACITE_BASE", "DataCiteSource", "work_from_datacite"]

DATACITE_BASE = "https://api.datacite.org"
_TYPES: dict[str, WorkType] = {
    "journalarticle": WorkType.JOURNAL_ARTICLE,
    "conferencepaper": WorkType.CONFERENCE_PAPER,
    "conferenceproceeding": WorkType.CONFERENCE_PAPER,
    "preprint": WorkType.PREPRINT,
    "book": WorkType.BOOK,
    "bookchapter": WorkType.BOOK_CHAPTER,
    "dissertation": WorkType.DISSERTATION,
    "report": WorkType.REPORT,
    "dataset": WorkType.DATASET,
    "software": WorkType.SOFTWARE,
    "computationalnotebook": WorkType.SOFTWARE,
}


def _creator(raw: Mapping[str, Any]) -> Author | None:
    orcid = None
    for ident in raw.get("nameIdentifiers") or []:
        if isinstance(ident, Mapping) and str(ident.get("nameIdentifierScheme", "")).upper() == "ORCID":
            orcid = str(ident.get("nameIdentifier") or "") or None
    name = clean_text(raw.get("name")) if isinstance(raw.get("name"), str) else None
    if raw.get("nameType") == "Organizational":
        return Author(family=name, orcid=orcid) if name else None
    family, given = raw.get("familyName"), raw.get("givenName")
    if isinstance(family, str) and isinstance(given, str) and family.strip() and given.strip():
        return Author(family=family, given=given, orcid=orcid)
    text = name or (family if isinstance(family, str) else None)
    return Author.parse(text, orcid=orcid) if text else None


def _publisher(value: Any) -> str | None:
    if isinstance(value, Mapping):
        value = value.get("name")
    return clean_text(value) if isinstance(value, str) else None


def work_from_datacite(attributes: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> Work | None:
    """Map a DataCite DOI record's ``attributes`` to :class:`Work` (``None`` without a DOI)."""
    doi = normalize_doi(attributes.get("doi"))
    if doi is None:
        return None
    titles = [t for t in attributes.get("titles") or [] if isinstance(t, Mapping) and t.get("title")]
    main = next((t for t in titles if not t.get("titleType")), titles[0] if titles else None)
    types = attributes.get("types") if isinstance(attributes.get("types"), Mapping) else {}
    general = str(types.get("resourceTypeGeneral") or "").replace(" ", "").lower()
    work_type = _TYPES.get(general, WorkType.OTHER) if general else None
    year = attributes.get("publicationYear")
    year = int(year) if isinstance(year, int | str) and str(year).isdigit() else None
    container = attributes.get("container") if isinstance(attributes.get("container"), Mapping) else {}
    abstract = next(
        (
            d.get("description")
            for d in attributes.get("descriptions") or []
            if isinstance(d, Mapping)
            and d.get("descriptionType") == "Abstract"
            and isinstance(d.get("description"), str)
        ),
        None,
    )
    arxiv = None
    for rel in attributes.get("relatedIdentifiers") or []:
        if (
            isinstance(rel, Mapping)
            and str(rel.get("relatedIdentifierType", "")).lower() == "arxiv"
            and rel.get("relationType") in ("IsIdenticalTo", "IsVersionOf", "IsVariantFormOf")
        ):
            arxiv = normalize_arxiv_id(str(rel.get("relatedIdentifier") or ""))
            break
    authors = [
        a for a in (_creator(c) for c in attributes.get("creators") or [] if isinstance(c, Mapping)) if a
    ]
    url = attributes.get("url")
    return Work(
        ids=WorkIds(doi=doi, arxiv=arxiv),
        title=main.get("title") if main else "",
        authors=authors,
        year=year,
        years=[year] if year is not None else [],
        # the registry's own publication year (a preprint server's is not a published version's)
        dated_years=[year] if year is not None and work_type is not WorkType.PREPRINT else [],
        venue=_publisher(container.get("title")) or _publisher(attributes.get("publisher")),
        type=work_type,
        abstract=abstract,
        url=url if isinstance(url, str) and url.startswith("http") else f"https://doi.org/{doi}",
        sources_seen=["datacite"],
        retrieved_at=retrieved_at or utcnow(),
    )


class DataCiteSource:
    """DataCite DOI records (no search)."""

    name = "datacite"
    schemes = frozenset({KeyScheme.DOI})

    def __init__(self, http: LiteratureHttp, *, base_url: str = DATACITE_BASE) -> None:
        self.http = http
        self.base_url = base_url.rstrip("/")

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        """The DataCite record of a DOI; ``None`` when DataCite does not hold it."""
        if scheme is not KeyScheme.DOI:
            return None
        doi = normalize_doi(value)
        if doi is None:
            return None
        resp = await self.http.request(self.name, f"{self.base_url}/dois/{quote(doi, safe='/')}")
        if resp.status in (400, 404):
            return None
        data = resp.json_body(self.name)
        record = data.get("data") if isinstance(data, Mapping) else None
        attributes = record.get("attributes") if isinstance(record, Mapping) else None
        if not isinstance(attributes, Mapping):
            return None
        return work_from_datacite(attributes, retrieved_at=resp.fetched_at)
