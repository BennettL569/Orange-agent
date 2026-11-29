"""Reading the text of PDFs with pypdf where pypdf alone gets it wrong — shared by the knowledge base
(:mod:`orange_core.kb.ingest`) and the review stage (:mod:`orange_core.papers.visible`).

* :mod:`~orange_core.pdftext.fonts` — Type 0 (CID-keyed) fonts without a usable ``/ToUnicode``: an
  in-memory map from their character collection, U+FFFD and a report (:class:`UndecodableFont`) for
  what cannot be decoded.
* :mod:`~orange_core.pdftext.cidmaps` — the CID → Unicode tables of the Adobe character collections
  (package data under ``data/mapping-resources-pdf/``, BSD-3-Clause, ``third_party/mapping-resources-pdf/``).
* :mod:`~orange_core.pdftext.objects` — defensive access to pypdf objects.

This package imports neither :mod:`orange_core.kb` nor :mod:`orange_core.papers` (an import-linter
contract), so both can use it without an import cycle.
"""

from __future__ import annotations

__all__: list[str] = []
