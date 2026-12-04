"""Compatibility module: the visible text of a PDF now lives in :mod:`orange_core.pdftext.visible`,
shared by the review stage and knowledge-base ingestion (plan §5.17 item 7). This module re-exports its
public names for the review stage and older imports."""

from __future__ import annotations

from orange_core.pdftext.visible import (
    ALPHA_MIN,
    BLOCKING_REASONS,
    CONTRAST_MIN,
    FIGURE_REASONS,
    HIDDEN_REASONS,
    MAX_PAGES,
    MAX_PDF_BYTES,
    MIN_FONT_PT,
    MIN_WIDTH_PT,
    UNDECODABLE_REASONS,
    HiddenSample,
    HiddenTextReport,
    UndecodableFont,
    VisibleText,
    blocking_pieces,
    extract_visible_text,
    number_lines,
)

__all__ = [
    "ALPHA_MIN",
    "BLOCKING_REASONS",
    "CONTRAST_MIN",
    "FIGURE_REASONS",
    "HIDDEN_REASONS",
    "MAX_PAGES",
    "MAX_PDF_BYTES",
    "MIN_FONT_PT",
    "MIN_WIDTH_PT",
    "UNDECODABLE_REASONS",
    "HiddenSample",
    "HiddenTextReport",
    "UndecodableFont",
    "VisibleText",
    "blocking_pieces",
    "extract_visible_text",
    "number_lines",
]
