"""Literature connectors. Each maps its payloads to :class:`~orange_core.literature.model.Work`.

Search sources: OpenAlex, Crossref, arXiv, dblp (SPARQL), OpenReview, Europe PMC and — opt-in —
Semantic Scholar. Identifier helpers: DataCite, OpenCitations, Unpaywall.
"""

from __future__ import annotations

from orange_core.literature.sources.arxiv import ArxivSource
from orange_core.literature.sources.base import LiteratureSource, SourceSearch
from orange_core.literature.sources.crossref import BibliographicMatch, CrossrefSource
from orange_core.literature.sources.datacite import DataCiteSource
from orange_core.literature.sources.dblp import DblpSource
from orange_core.literature.sources.europepmc import EuropePmcSource
from orange_core.literature.sources.openalex import OpenAlexSource
from orange_core.literature.sources.opencitations import OpenCitationsSource
from orange_core.literature.sources.openreview import OpenReviewSource
from orange_core.literature.sources.semantic_scholar import SemanticScholarSource
from orange_core.literature.sources.unpaywall import UnpaywallSource

__all__ = [
    "ArxivSource",
    "BibliographicMatch",
    "CrossrefSource",
    "DataCiteSource",
    "DblpSource",
    "EuropePmcSource",
    "LiteratureSource",
    "OpenAlexSource",
    "OpenCitationsSource",
    "OpenReviewSource",
    "SemanticScholarSource",
    "SourceSearch",
    "UnpaywallSource",
]
