"""Common interface of the literature connectors."""

from __future__ import annotations

from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from orange_core.literature.identifiers import KeyScheme
from orange_core.literature.model import Work

__all__ = ["LiteratureSource", "SourceSearch"]


class SourceSearch(BaseModel):
    """One connector's search result."""

    source: str
    works: list[Work] = Field(default_factory=list)
    query: str
    """The exact query as sent to the service (parameter string / search_query / SPARQL filter terms)."""
    total: int | None = None
    """Total hits reported by the service, if any."""
    from_cache: bool = False


@runtime_checkable
class LiteratureSource(Protocol):
    """A connector. ``search`` receives text that already passed the privacy reduction."""

    name: str
    schemes: frozenset[KeyScheme]
    """Identifier schemes :meth:`get` can resolve."""

    async def search(self, query: str, *, limit: int = 20, year_from: int | None = None) -> SourceSearch: ...

    async def get(self, scheme: KeyScheme, value: str) -> Work | None:
        """Resolve one normalised identifier; ``None`` when the service does not know it."""
        ...
