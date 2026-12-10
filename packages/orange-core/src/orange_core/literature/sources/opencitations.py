"""OpenCitations connector (``https://api.opencitations.net``): the open (CC0) citation graph of DOIs.

Orange uses it for the citation-graph step of a novelty lookup when OpenAlex is not available
(disabled for the project, or out of daily credits), see
:meth:`~orange_core.literature.service.LiteratureService.citation_neighbours`:

* ``GET /index/v2/references/doi:<doi>`` — what a work cites; ``GET /index/v2/citations/doi:<doi>`` —
  what cites it. Each entry names the two works by every identifier OpenCitations knows
  (``"omid:br/… doi:10.… pmid:… openalex:W…"``). An unknown DOI answers ``[]``.
* ``GET /meta/v1/metadata/doi:<a>__doi:<b>…`` — bibliographic records of several DOIs at once (title,
  ``"Family, Given [orcid:…]; …"`` authors, ``pub_date``, venue, type); unknown DOIs are left out.

Only DOIs are sent, never keywords. An access token is optional (``authorization`` header, from an
``[apis.<id>]`` entry with ``kind = "opencitations"``). No rate limit is published and the service sends
no rate-limit headers (verified 2026-12-04); Orange sends one request a second.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import datetime
from typing import Any
from urllib.parse import quote

from orange_core.clock import utcnow
from orange_core.literature.http import LiteratureHttp
from orange_core.literature.identifiers import KeyScheme, normalize_doi, normalize_openalex_id, normalize_pmid
from orange_core.literature.model import Author, Work, WorkIds, WorkType, clean_text
from orange_core.literature.sources.base import SourceSearch

__all__ = [
    "META_BATCH",
    "OPENCITATIONS_BASE",
    "OpenCitationsSource",
    "parse_id_list",
    "work_from_opencitations",
]

OPENCITATIONS_BASE = "https://api.opencitations.net"
#: DOIs per ``/meta`` request (the ids are part of the URL path).
META_BATCH = 25
_BRACKETS = re.compile(r"\s*\[[^\]]*\]\s*")
_ORCID_IN = re.compile(r"orcid:(\d{4}-\d{4}-\d{4}-\d{3}[\dX])", re.IGNORECASE)
_TYPES: dict[str, WorkType] = {
    "journal article": WorkType.JOURNAL_ARTICLE,
    "proceedings article": WorkType.CONFERENCE_PAPER,
    "book chapter": WorkType.BOOK_CHAPTER,
    "book": WorkType.BOOK,
    "dissertation": WorkType.DISSERTATION,
    "report": WorkType.REPORT,
    "dataset": WorkType.DATASET,
    "posted content": WorkType.PREPRINT,
}


def parse_id_list(text: Any) -> dict[str, str]:
    """``"omid:br/061 doi:10.1/x pmid:1 openalex:W2"`` → ``{"omid": "br/061", "doi": "10.1/x", …}``
    (the first value of each scheme)."""
    out: dict[str, str] = {}
    for token in str(text or "").split():
        scheme, sep, value = token.partition(":")
        if sep and value:
            out.setdefault(scheme.lower(), value)
    return out


def _authors(text: Any) -> list[Author]:
    out: list[Author] = []
    for part in str(text or "").split(";"):
        orcid_match = _ORCID_IN.search(part)
        name = _BRACKETS.sub(" ", part).strip()
        if not name:
            continue
        orcid = orcid_match.group(1) if orcid_match else None
        out.append(Author.parse(name, orcid=orcid))
    return out


def work_from_opencitations(
    record: Mapping[str, Any], *, retrieved_at: datetime | None = None
) -> Work | None:
    """Map one ``/meta`` record to :class:`Work` (``None`` without a usable identifier)."""
    ids = parse_id_list(record.get("id"))
    work_ids = WorkIds(
        doi=normalize_doi(ids.get("doi")),
        openalex=normalize_openalex_id(ids.get("openalex")),
        pmid=normalize_pmid(ids.get("pmid")) if ids.get("pmid") else None,
    )
    if work_ids.key() is None:
        return None
    date = str(record.get("pub_date") or "")
    year = int(date[:4]) if date[:4].isdigit() else None
    venue = _BRACKETS.sub(" ", str(record.get("venue") or "")).strip() or None
    raw_type = str(record.get("type") or "").strip().lower()
    work_type = _TYPES.get(raw_type, WorkType.OTHER) if raw_type else None
    return Work(
        ids=work_ids,
        title=clean_text(record.get("title")) if isinstance(record.get("title"), str) else "",
        authors=_authors(record.get("author")),
        year=year,
        years=[year] if year is not None else [],
        venue=venue,
        type=work_type,
        url=f"https://doi.org/{work_ids.doi}" if work_ids.doi else None,
        sources_seen=["opencitations"],
        retrieved_at=retrieved_at or utcnow(),
    )


class OpenCitationsSource:
    """References, citations and metadata of DOIs (no search, no lookups by other identifiers)."""

    name = "opencitations"
    schemes = frozenset({KeyScheme.DOI})

    def __init__(
        self, http: LiteratureHttp, *, access_token: str | None = None, base_url: str = OPENCITATIONS_BASE
    ) -> None:
        self.http = http
        self._token = access_token or None
        self.base_url = base_url.rstrip("/")

    def _headers(self) -> dict[str, str]:
        return {"authorization": self._token} if self._token else {}

    async def _list(self, path: str) -> list[Mapping[str, Any]]:
        resp = await self.http.request(self.name, f"{self.base_url}{path}", headers=self._headers())
        if resp.status in (400, 404):
            return []
        data = resp.json_body(self.name)
        return [e for e in data if isinstance(e, Mapping)] if isinstance(data, list) else []

    async def references(self, doi: str) -> list[str]:
        """DOIs the work cites, in OpenCitations' order (``[]`` when it does not know the DOI)."""
        norm = normalize_doi(doi)
        if norm is None:
            return []
        entries = await self._list(f"/index/v2/references/doi:{quote(norm, safe='/')}")
        return list(
            dict.fromkeys(
                d for d in (normalize_doi(parse_id_list(e.get("cited")).get("doi")) for e in entries) if d
            )
        )

    async def citations(self, doi: str) -> list[str]:
        """DOIs of the works citing ``doi``."""
        norm = normalize_doi(doi)
        if norm is None:
            return []
        entries = await self._list(f"/index/v2/citations/doi:{quote(norm, safe='/')}")
        return list(
            dict.fromkeys(
                d for d in (normalize_doi(parse_id_list(e.get("citing")).get("doi")) for e in entries) if d
            )
        )

    async def metadata(self, dois: Sequence[str]) -> SourceSearch:
        """Records of ``dois`` (in the given order; unknown DOIs left out), :data:`META_BATCH` per request."""
        wanted = list(dict.fromkeys(d for d in (normalize_doi(x) for x in dois) if d))
        found: dict[str, Work] = {}
        cached = True
        for start in range(0, len(wanted), META_BATCH):
            batch = wanted[start : start + META_BATCH]
            path = "/meta/v1/metadata/" + "__".join(f"doi:{quote(d, safe='/')}" for d in batch)
            resp = await self.http.request(self.name, f"{self.base_url}{path}", headers=self._headers())
            cached = cached and resp.from_cache
            if resp.status in (400, 404):
                continue
            data = resp.json_body(self.name)
            for record in data if isinstance(data, list) else []:
                if isinstance(record, Mapping):
                    work = work_from_opencitations(record, retrieved_at=resp.fetched_at)
                    if work is not None and work.ids.doi:
                        found[work.ids.doi] = work
        works = [found[d] for d in wanted if d in found]
        return SourceSearch(
            source=self.name,
            works=works,
            query="meta:" + " ".join(f"doi:{d}" for d in wanted),
            total=len(works),
            from_cache=cached and bool(wanted),
        )

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        if scheme is not KeyScheme.DOI:
            return None
        found = await self.metadata([value])
        return found.works[0] if found.works else None
