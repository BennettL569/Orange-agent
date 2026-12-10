"""The non-model APIs Orange knows (``GET/POST /apis``, ``POST /apis/{id}/test``; plan §5.8).

Labels, default endpoints and what each needs (an API key, a contact e-mail for the polite pool).
The literature search sources (``role = "source"``) and the identifier helpers (``role = "helper"``)
are the services :class:`~orange_core.literature.http.LiteratureHttp` talks to; the endpoints are the
ones their connectors use (:mod:`orange_core.literature.sources`). The data-flow report
(:mod:`orange_core.privacy.dataflow`) lists these hosts, so they live here rather than in the server
route.
"""

from __future__ import annotations

from typing import Any

from orange_core.literature.sources.crossref import CROSSREF_BASE
from orange_core.literature.sources.datacite import DATACITE_BASE
from orange_core.literature.sources.europepmc import EUROPEPMC_BASE
from orange_core.literature.sources.openalex import OPENALEX_BASE
from orange_core.literature.sources.opencitations import OPENCITATIONS_BASE
from orange_core.literature.sources.openreview import OPENREVIEW_API
from orange_core.literature.sources.semantic_scholar import SEMANTIC_SCHOLAR_BASE
from orange_core.literature.sources.unpaywall import UNPAYWALL_BASE

__all__ = ["KNOWN_APIS", "SEMANTIC_SCHOLAR_BASE", "UNPAYWALL_BASE"]

#: Built-in knowledge about the APIs Orange talks to (labels, endpoints, what they need). ``role``:
#: ``source`` — a literature search source (``[literature] sources``); ``helper`` — answers questions
#: about identifiers only. ``opt_in``: off until an ``[apis.<id>]`` entry enables it. ``terms``: a
#: licence note the settings page shows (``literature.api_status.<kind>_terms``).
KNOWN_APIS: dict[str, dict[str, Any]] = {
    "openalex": {
        "label": "OpenAlex",
        "base_url": OPENALEX_BASE,
        "key": "optional",
        "mailto": "recommended",
        "role": "source",
    },
    "crossref": {
        "label": "Crossref",
        "base_url": CROSSREF_BASE,
        "key": None,
        "mailto": "recommended",
        "role": "source",
    },
    "arxiv": {
        "label": "arXiv",
        "base_url": "https://export.arxiv.org/api",
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "dblp": {
        "label": "dblp",
        "base_url": "https://sparql.dblp.org",
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "openreview": {
        "label": "OpenReview",
        "base_url": OPENREVIEW_API,
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "europepmc": {
        "label": "Europe PMC (PubMed)",
        "base_url": EUROPEPMC_BASE,
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "semantic_scholar": {
        "label": "Semantic Scholar",
        "base_url": SEMANTIC_SCHOLAR_BASE,
        "key": "optional",
        "mailto": None,
        "role": "source",
        "opt_in": True,
        "terms": "non_commercial",
    },
    "doi": {
        "label": "doi.org (DOI registration agencies)",
        "base_url": "https://doi.org",
        "key": None,
        "mailto": None,
        "role": "helper",
    },
    "datacite": {
        "label": "DataCite",
        "base_url": DATACITE_BASE,
        "key": None,
        "mailto": None,
        "role": "helper",
    },
    "opencitations": {
        "label": "OpenCitations",
        "base_url": OPENCITATIONS_BASE,
        "key": "optional",
        "mailto": None,
        "role": "helper",
    },
    "unpaywall": {
        "label": "Unpaywall",
        "base_url": UNPAYWALL_BASE,
        "key": None,
        "mailto": "required",
        "role": "helper",
    },
}
