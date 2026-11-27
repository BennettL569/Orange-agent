"""Literature connectors: OpenAlex, Crossref, arXiv, dblp (SPARQL). Each maps its payloads to
:class:`~orange_core.literature.model.Work`."""

from __future__ import annotations

from orange_core.literature.sources.arxiv import ArxivSource
from orange_core.literature.sources.base import LiteratureSource, SourceSearch
from orange_core.literature.sources.crossref import BibliographicMatch, CrossrefSource
from orange_core.literature.sources.dblp import DblpSource
from orange_core.literature.sources.openalex import OpenAlexSource

__all__ = [
    "ArxivSource",
    "BibliographicMatch",
    "CrossrefSource",
    "DblpSource",
    "LiteratureSource",
    "OpenAlexSource",
    "SourceSearch",
]
