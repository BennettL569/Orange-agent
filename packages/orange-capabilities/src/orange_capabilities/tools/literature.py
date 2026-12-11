"""Literature tools over :class:`~orange_core.literature.LiteratureService`.

Privacy (plan §5.8, §5.18) is enforced by the service, not here: in ``keywords_only`` mode (the
default) only the keywords of a query leave the machine and ``off`` serves from the cache only; the
result reports the text actually sent (``query_sent``) so the agent can explain it. Semantic search
(which sends abstract-level text) is not offered as a tool.
"""

from __future__ import annotations

from typing import Annotated, Any

from orange_core.literature import (
    OfflineCacheMiss,
    SourceAuthFailed,
    SourceBlocked,
    SourceRateLimited,
    SourceUnavailable,
    Work,
)
from orange_core.literature.errors import LiteratureError, LookupUnsupported
from orange_core.runtime_api import ToolContext
from pydantic import Field

from orange_capabilities._common import (
    ABSTRACT_CHARS,
    EXTERNAL_NOTE,
    LONG_ABSTRACT_CHARS,
    TITLE_CHARS,
    clip,
    enum_value,
    prune,
    require,
    rnd,
    services_of,
)

__all__ = ["OPENREVIEW_KEY_NOTE", "get_work", "search_literature", "verify_reference", "work_row"]

MAX_RESULTS = 20
_ISSUE_LOCALE = "en"
#: Outages the model cannot fix by changing its arguments: reported in the result instead of raised
#: (a raised error becomes a retry prompt, and repeated retries would fail the whole agent run).
_OUTAGES: tuple[type[LiteratureError], ...] = (
    SourceUnavailable,
    SourceRateLimited,
    SourceAuthFailed,
    SourceBlocked,
    OfflineCacheMiss,
)
_OUTAGE_NOTE = "The literature services cannot be reached right now; tell the user or continue without them."
#: Shown with search results that contain works known only to OpenReview.
OPENREVIEW_KEY_NOTE = (
    'Works with an "openreview:" key exist only on OpenReview, which Orange can check only together with '
    "the title: pass the title with the key when you record one as a closest work."
)


def _outage(exc: LiteratureError) -> dict[str, Any]:
    return {"error": exc.code, "note": _OUTAGE_NOTE}


def work_row(
    work: Work,
    *,
    abstract_chars: int = ABSTRACT_CHARS,
    authors: int = 3,
    full: bool = False,
    sources: bool = False,
) -> dict[str, Any]:
    """Compact record of a work; ``key`` is what other tools and point cards cite. ``sources`` (always
    with ``full``) lists the literature sources that returned it."""
    names = [a.display_name for a in work.authors]
    row: dict[str, Any] = {
        "key": work.key,
        "title": clip(work.title, TITLE_CHARS),
        "authors": [clip(n, 80) for n in names[:authors]],
        "more_authors": len(names) - authors if len(names) > authors else None,
        "year": work.year,
        "venue": clip(work.venue, 160),
        "type": enum_value(work.type),
        "cited_by": work.cited_by,
        "url": work.url,
        "abstract": clip(work.abstract, abstract_chars) if abstract_chars > 0 else None,
        "retracted": True if work.retracted else None,
    }
    if sources and not full:
        row["sources"] = list(work.sources_seen)
    if full:
        row.update(
            {
                "ids": prune(work.ids.model_dump(mode="json")),
                "topics": [clip(x, 80) for x in work.topics[:8]],
                "oa_pdf_url": work.oa_pdf_url,
                "retraction_checked": work.retracted is not None,
                "sources": list(work.sources_seen),
            }
        )
    return prune(row)


async def search_literature(
    ctx: ToolContext,
    query: Annotated[str, Field(min_length=1, max_length=2000)],
    limit: Annotated[int, Field(ge=1, le=MAX_RESULTS)] = 10,
    year_from: Annotated[int, Field(ge=1900, le=2100)] | None = None,
) -> dict[str, Any]:
    """Search the project's enabled literature sources (merged and de-duplicated). "sources" lists
    the sources actually queried (with hit counts and errors), each item's "sources" the ones that
    returned it. In the default privacy mode only the query's keywords are sent; "query_sent" shows
    what left the machine.

    Args:
        query: Topic or question to search for. Pass English keywords: the international databases
            (OpenAlex, Crossref, arXiv) index mostly English titles and abstracts, whatever language
            the conversation is in.
        limit: Maximum number of works to return.
        year_from: Only works published in or after this year.
    """
    literature = require(services_of(ctx), "literature")
    try:
        results = await literature.search(query, limit=max(1, min(limit, MAX_RESULTS)), year_from=year_from)
    except _OUTAGES as exc:
        return {
            "query_sent": literature.outgoing_query(query),
            "privacy_mode": literature.settings.external_search,
            "items": [],
            "total": 0,
        } | _outage(exc)
    out: dict[str, Any] = {
        "query_sent": results.outgoing_query,
        "privacy_mode": results.privacy_mode,
        "sources": [
            prune(
                {
                    "source": r.source,
                    "count": r.count,
                    "from_cache": r.from_cache or None,
                    "error": r.error,
                }
            )
            for r in results.requests
        ],
        "items": [work_row(w, sources=True) for w in results.works],
        "total": len(results.works),
        "note": EXTERNAL_NOTE,
    }
    if results.source_errors:
        out["source_errors"] = dict(results.source_errors)
    if any(w.key.startswith("openreview:") for w in results.works):
        out["openreview_note"] = OPENREVIEW_KEY_NOTE
    return out


async def verify_reference(
    ctx: ToolContext,
    title: Annotated[str, Field(max_length=1000)] | None = None,
    doi: Annotated[str, Field(max_length=300)] | None = None,
    arxiv: Annotated[str, Field(max_length=100)] | None = None,
    authors: Annotated[list[Annotated[str, Field(max_length=200)]], Field(max_length=50)] | None = None,
    year: Annotated[int, Field(ge=1500, le=2100)] | None = None,
    pmid: Annotated[str, Field(max_length=100)] | None = None,
    openreview: Annotated[str, Field(max_length=300)] | None = None,
) -> dict[str, Any]:
    """Check that a reference really exists and matches (citation gate): the DOI / arXiv id / PubMed id
    must resolve, the title must match, author surnames must overlap and the year must be within one.
    An OpenReview id is checked through the title (give both). Only cite works with "verified": true.

    Args:
        title: Claimed title.
        doi: Claimed DOI.
        arxiv: Claimed arXiv id.
        authors: Claimed author names (surnames are enough).
        year: Claimed publication year.
        pmid: Claimed PubMed id.
        openreview: Claimed OpenReview id or forum URL (needs the title too).
    """
    literature = require(services_of(ctx), "literature")
    try:
        result = await literature.verify_reference(
            title=title, doi=doi, arxiv=arxiv, authors=authors, year=year, pmid=pmid, openreview=openreview
        )
    except _OUTAGES as exc:
        return {"verified": False, "exists": False, "issues": []} | _outage(exc)
    out: dict[str, Any] = {
        "verified": result.verified,
        "exists": result.exists,
        "method": enum_value(result.method),
        "issues": [
            {
                "code": issue.code.value,
                "blocking": issue.blocking,
                "message": clip(issue.message(_ISSUE_LOCALE), 300),
            }
            for issue in result.issues
        ],
    }
    if result.score is not None:
        out["title_similarity"] = rnd(result.score, 2)
    if result.work is not None:
        out["work"] = work_row(result.work, abstract_chars=0)
    if result.candidates:
        out["candidates"] = [work_row(w, abstract_chars=0) for w in result.candidates[:3]]
    return out


async def get_work(
    ctx: ToolContext, key: Annotated[str, Field(min_length=1, max_length=300)]
) -> dict[str, Any]:
    """Look up one work by key or identifier ("doi:…", "arxiv:…", "openalex:W…", "dblp:…", "pmid:…", a
    DOI or an arXiv / PubMed URL) and return its details with a longer abstract and, when one is known,
    a legal open-access PDF link ("oa_pdf_url"). OpenReview ids cannot be looked up: search for the
    paper's title instead.

    Args:
        key: Work key or identifier.
    """
    literature = require(services_of(ctx), "literature")
    try:
        work = await literature.get(key.strip(), open_access=True)
    except LookupUnsupported as exc:
        source = str(exc.details.get("source") or "")
        reason = str(exc.details.get("reason") or "")
        if reason == "disabled":
            note = (
                f"No enabled literature source can look this kind of id up: the user must add {source} to "
                "the project's literature sources. Meanwhile use search_literature with the paper's title."
            )
        else:
            note = "OpenReview ids cannot be looked up; use search_literature with the paper's title."
        return prune(
            {
                "found": False,
                "key": key.strip(),
                "error": exc.code,
                "reason": reason or None,
                "source": source or None,
                "note": note,
            }
        )
    except _OUTAGES as exc:
        return {"found": False, "key": key.strip()} | _outage(exc)
    if work is None:
        return {"found": False, "key": key.strip()}
    return {
        "found": True,
        "work": work_row(work, abstract_chars=LONG_ABSTRACT_CHARS, authors=10, full=True),
        "note": EXTERNAL_NOTE,
    }
