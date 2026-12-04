"""Unpaywall connector (``https://api.unpaywall.org/v2``): legal open-access copies of a DOI.

``GET /v2/<doi>?email=<contact>`` — Unpaywall requires a real contact e-mail on every request, so Orange
calls it only when the user configured one (``[literature] mailto`` or the ``mailto`` of an
``[apis.<id>]`` entry); it is used to fill in a missing open-access PDF link when a work is looked up
with ``open_access`` or ``enrich`` (:meth:`~orange_core.literature.service.LiteratureService.get`; the
agents' ``get_work`` tool asks for it). The e-mail is never written to logs, caches or error
details (``email`` is a secret parameter of :mod:`~orange_core.literature.http`). 404 for a DOI Unpaywall
does not know. Documented limit: 100,000 requests a day; Orange sends at most one a second.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from urllib.parse import quote

from orange_core.clock import utcnow
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, is_arxiv_doi, normalize_doi
from orange_core.literature.model import Author, Work, WorkIds, WorkType

__all__ = ["UNPAYWALL_BASE", "UnpaywallSource", "work_from_unpaywall"]

UNPAYWALL_BASE = "https://api.unpaywall.org/v2"
_TYPES: dict[str, WorkType] = {
    "journal-article": WorkType.JOURNAL_ARTICLE,
    "proceedings-article": WorkType.CONFERENCE_PAPER,
    "posted-content": WorkType.PREPRINT,
    "book-chapter": WorkType.BOOK_CHAPTER,
    "book": WorkType.BOOK,
    "dissertation": WorkType.DISSERTATION,
    "report": WorkType.REPORT,
    "dataset": WorkType.DATASET,
}


def _pdf(record: Mapping[str, Any]) -> str | None:
    """The best open-access PDF link (``best_oa_location`` first, then the other locations)."""
    locations = [record.get("best_oa_location"), *(record.get("oa_locations") or [])]
    for loc in locations:
        if isinstance(loc, Mapping) and isinstance(loc.get("url_for_pdf"), str) and loc["url_for_pdf"]:
            return str(loc["url_for_pdf"])
    return None


def work_from_unpaywall(record: Mapping[str, Any], *, retrieved_at: datetime | None = None) -> Work | None:
    doi = normalize_doi(record.get("doi")) if isinstance(record.get("doi"), str) else None
    if doi is None:
        return None
    year = record.get("year") if isinstance(record.get("year"), int) else None
    authors: list[Author] = []
    for a in record.get("z_authors") or []:
        if not isinstance(a, Mapping):
            continue
        if a.get("family"):
            authors.append(Author(family=a.get("family"), given=a.get("given")))
        elif isinstance(a.get("raw_author_name"), str) and a["raw_author_name"].strip():
            authors.append(Author.parse(a["raw_author_name"]))
    genre = record.get("genre")
    return Work(
        ids=WorkIds(doi=doi),
        title=record.get("title") if isinstance(record.get("title"), str) else "",
        authors=authors,
        year=year,
        years=[year] if year is not None else [],
        venue=record.get("journal_name") if isinstance(record.get("journal_name"), str) else None,
        type=_TYPES.get(genre, WorkType.OTHER) if isinstance(genre, str) and genre else None,
        url=f"https://doi.org/{doi}",
        oa_pdf_url=_pdf(record),
        sources_seen=["unpaywall"],
        retrieved_at=retrieved_at or utcnow(),
    )


class UnpaywallSource:
    """Open-access locations of a DOI (requires the user's contact e-mail)."""

    name = "unpaywall"
    schemes = frozenset({KeyScheme.DOI})

    def __init__(self, http: LiteratureHttp, *, email: str, base_url: str = UNPAYWALL_BASE) -> None:
        if not email:
            raise ValueError("Unpaywall needs the user's contact e-mail")
        self.http = http
        self._email = email
        self.base_url = base_url.rstrip("/")

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        if scheme is not KeyScheme.DOI:
            return None
        doi = normalize_doi(value)
        if doi is None or is_arxiv_doi(doi):
            return None
        resp = await self.http.request(
            self.name, f"{self.base_url}/{quote(doi, safe='/')}", params={"email": self._email}
        )
        if resp.status in (400, 404, 422):
            return None
        data = resp.json_body(self.name)
        return work_from_unpaywall(data, retrieved_at=resp.fetched_at) if isinstance(data, Mapping) else None
