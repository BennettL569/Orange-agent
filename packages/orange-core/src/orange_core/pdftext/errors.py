"""Errors of :mod:`orange_core.pdftext` (re-exported where the callers expect them)."""

from __future__ import annotations

from orange_core.errors import ValidationFailed

__all__ = ["PdfUnreadable"]


class PdfUnreadable(ValidationFailed):
    """A PDF cannot be read (``details.reason``: ``not_absolute``, ``not_found``, ``not_a_file``,
    ``too_large``, ``too_many_pages``, ``encrypted``, ``invalid_pdf``).

    The code stays ``papers.pdf_unreadable`` (the review stage raised it first; clients localize it as
    ``errors.papers.pdf_unreadable``). :mod:`orange_core.papers.errors` re-exports this very class, and the
    knowledge base turns it into a :class:`~orange_core.kb.errors.KbIngestError` with the same reason."""

    code = "papers.pdf_unreadable"
