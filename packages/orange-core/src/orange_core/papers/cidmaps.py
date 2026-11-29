"""Moved to :mod:`orange_core.pdftext.cidmaps`, which the knowledge base shares with the review stage
(the tables are under ``orange_core/pdftext/data/mapping-resources-pdf/``). This name re-exports it for
existing imports."""

from __future__ import annotations

from orange_core.pdftext.cidmaps import (
    COLLECTIONS,
    DATA_DIR,
    FORMAT_VERSION,
    CidMap,
    cid_map,
    collection_of,
    decode_table,
    encode_table,
)

__all__ = [
    "COLLECTIONS",
    "DATA_DIR",
    "FORMAT_VERSION",
    "CidMap",
    "cid_map",
    "collection_of",
    "decode_table",
    "encode_table",
]
