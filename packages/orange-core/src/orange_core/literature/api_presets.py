"""The non-model APIs Orange knows (``GET/POST /apis``, ``POST /apis/{id}/test``; plan §5.8).

Labels, default endpoints and what each needs (an API key, a contact e-mail for the polite pool).
OpenAlex and Crossref are the literature connectors' own endpoints; Unpaywall and Semantic Scholar
are only contacted by an explicit connection test (``orange api test``, the web settings) — Orange has
no Unpaywall or Semantic Scholar connector yet. The data-flow report (:mod:`orange_core.privacy.dataflow`)
lists these hosts, so they live here rather than in the server route.
"""

from __future__ import annotations

from typing import Any

from orange_core.literature.sources.crossref import CROSSREF_BASE
from orange_core.literature.sources.openalex import OPENALEX_BASE

__all__ = ["KNOWN_APIS", "SEMANTIC_SCHOLAR_BASE", "UNPAYWALL_BASE"]

UNPAYWALL_BASE = "https://api.unpaywall.org/v2"
SEMANTIC_SCHOLAR_BASE = "https://api.semanticscholar.org/graph/v1"

#: Built-in knowledge about the APIs Orange talks to (labels, endpoints, what they need).
KNOWN_APIS: dict[str, dict[str, Any]] = {
    "openalex": {
        "label": "OpenAlex",
        "base_url": OPENALEX_BASE,
        "key": "optional",
        "mailto": "recommended",
    },
    "crossref": {
        "label": "Crossref",
        "base_url": CROSSREF_BASE,
        "key": None,
        "mailto": "recommended",
    },
    "unpaywall": {
        "label": "Unpaywall",
        "base_url": UNPAYWALL_BASE,
        "key": None,
        "mailto": "required",
    },
    "semantic_scholar": {
        "label": "Semantic Scholar",
        "base_url": SEMANTIC_SCHOLAR_BASE,
        "key": "optional",
        "mailto": None,
    },
}
