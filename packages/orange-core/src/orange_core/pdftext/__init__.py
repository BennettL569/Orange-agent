"""Reading the text of PDFs with pypdf — shared by the knowledge base (:mod:`orange_core.kb.ingest`) and
the review stage (:mod:`orange_core.papers.reviewing`).

* :mod:`~orange_core.pdftext.visible` — the **visible** text of a PDF (plan §5.17 item 7): every glyph a
  reader cannot see (white on white, render mode 3, tiny or off-page text, text covered or clipped,
  optional content that is off …) is left out and reported (:class:`HiddenTextReport`). Every PDF that
  enters the knowledge base and every manuscript a reviewer reads goes through it.
* :mod:`~orange_core.pdftext.chars` — invisible *characters* (zero-width, bidirectional controls, Unicode
  tags …): :func:`sanitize_text`.
* :mod:`~orange_core.pdftext.fonts` — Type 0 (CID-keyed) fonts without a usable ``/ToUnicode``: an
  in-memory map from their character collection, U+FFFD and a report (:class:`UndecodableFont`) for
  what cannot be decoded.
* :mod:`~orange_core.pdftext.cidmaps` — the CID → Unicode tables of the Adobe character collections
  (package data under ``data/mapping-resources-pdf/``, BSD-3-Clause, ``third_party/mapping-resources-pdf/``).
* :mod:`~orange_core.pdftext.objects` — defensive access to pypdf objects.
* :mod:`~orange_core.pdftext.errors` — :class:`PdfUnreadable` (re-exported by :mod:`orange_core.papers.errors`).

This package imports neither :mod:`orange_core.kb` nor :mod:`orange_core.papers` (an import-linter
contract), so both can use it without an import cycle.
"""

from __future__ import annotations

__all__: list[str] = []
