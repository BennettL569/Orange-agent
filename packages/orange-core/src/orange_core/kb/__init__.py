"""Knowledge base (plan §5.8 "知识库包负责'是什么'", §D8).

* :mod:`~orange_core.kb.model` — :class:`KnowledgePack` (``kbpack.toml``), :class:`Document`,
  :class:`Chunk`, :class:`Hit`, :class:`KbLayer`, :class:`KbScope`
* :mod:`~orange_core.kb.ingest` — loading (md / txt / pdf via pypdf), sanitising, CJK-aware chunking
* :mod:`~orange_core.kb.retriever` — :class:`Retriever` protocol, :class:`LanceRetriever`
  (LanceDB BM25 with the ICU tokenizer + optional vectors + RRF)
* :mod:`~orange_core.kb.service` — :class:`KnowledgeBase` (layers, ``refresh``, ``search``,
  ``add_pack``, ``add_files``, ``list_packs``, ``kb.lock.json``)
* :mod:`~orange_core.kb.events` — the ``kb`` projection slice (``kb.pack_added``, ``kb.files_added``,
  ``kb.indexed``)

This package imports lazily: importing :mod:`orange_core.kb.events` (done for every workspace) does
not load LanceDB / pyarrow.
"""

from __future__ import annotations

import importlib
from typing import Any

__all__ = [
    "Chunk",
    "ChunkingOptions",
    "Document",
    "Hit",
    "IndexStatus",
    "KbLayer",
    "KbProblem",
    "KbProblemCode",
    "KbScope",
    "KnowledgeBase",
    "KnowledgePack",
    "LanceRetriever",
    "PackInfo",
    "RefreshReport",
    "Retriever",
    "SearchFilters",
    "SyncReport",
    "load_manifest",
]

_EXPORTS = {
    "Chunk": "orange_core.kb.model",
    "Document": "orange_core.kb.model",
    "Hit": "orange_core.kb.model",
    "KbLayer": "orange_core.kb.model",
    "KbProblem": "orange_core.kb.model",
    "KbProblemCode": "orange_core.kb.model",
    "KbScope": "orange_core.kb.model",
    "KnowledgePack": "orange_core.kb.model",
    "PackInfo": "orange_core.kb.model",
    "load_manifest": "orange_core.kb.model",
    "ChunkingOptions": "orange_core.kb.ingest",
    "IndexStatus": "orange_core.kb.retriever",
    "LanceRetriever": "orange_core.kb.retriever",
    "Retriever": "orange_core.kb.retriever",
    "SearchFilters": "orange_core.kb.retriever",
    "SyncReport": "orange_core.kb.retriever",
    "KnowledgeBase": "orange_core.kb.service",
    "RefreshReport": "orange_core.kb.service",
}


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module 'orange_core.kb' has no attribute {name!r}")
    return getattr(importlib.import_module(module), name)


def __dir__() -> list[str]:
    return sorted(__all__)
