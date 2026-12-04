"""Deterministic test doubles for the knowledge base (no model downloads, no network).

:class:`HashEmbedder` implements :class:`~orange_core.runtime_api.Embedder` with feature hashing:
each text is tokenised like the fallback BM25 (:func:`orange_core.kb.bm25.tokenize`: CJK uni- and bigrams +
stemmed words), every term is hashed into one of ``dimensions`` buckets with a ±1 sign, and the
vector is L2-normalised. Texts that share terms therefore have a positive cosine similarity, which
is enough to exercise hybrid ranking in tests. It records every call in :attr:`calls`.
"""

from __future__ import annotations

import hashlib
import math

from orange_core.kb.bm25 import tokenize

__all__ = ["HIDDEN_STYLES", "HashEmbedder", "LexicalReranker", "build_pdf"]


class HashEmbedder:
    """Feature-hashing embedder (deterministic across processes and platforms)."""

    def __init__(self, model_id: str = "test:hash-embedder-v1", dimensions: int = 64) -> None:
        self.model_id = model_id
        self.dimensions = dimensions
        self.calls: list[tuple[str, int]] = []
        """``(kind, number of texts)`` per :meth:`embed` call."""

    def vector(self, text: str) -> list[float]:
        vec = [0.0] * self.dimensions
        for term in tokenize(text):
            digest = hashlib.blake2b(term.encode("utf-8"), digest_size=8).digest()
            bucket = int.from_bytes(digest[:4], "big") % self.dimensions
            sign = 1.0 if digest[4] & 1 else -1.0
            vec[bucket] += sign
        norm = math.sqrt(sum(x * x for x in vec))
        if norm == 0:
            vec[0] = 1.0  # a constant direction for texts without terms
            return vec
        return [x / norm for x in vec]

    async def embed(self, texts: list[str], *, kind: str = "document") -> list[list[float]]:
        self.calls.append((kind, len(texts)))
        return [self.vector(t) for t in texts]


class LexicalReranker:
    """Deterministic offline :class:`~orange_core.runtime_api.Reranker` for tests and dry runs: the
    share of the query's terms a passage contains."""

    def __init__(self, model_id: str = "test:lexical-reranker") -> None:
        self.model_id = model_id
        self.calls: list[int] = []

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls.append(len(documents))
        terms = set(tokenize(query))
        if not terms:
            return [0.0] * len(documents)
        return [len(terms & set(tokenize(doc))) / len(terms) for doc in documents]


#: How :func:`build_pdf` draws a hidden line: white on the white page, render mode 3 (invisible), a
#: 0.5 pt font, or far outside the page box.
HIDDEN_STYLES = {
    "white": b"1 1 1 rg ",
    "invisible": b"3 Tr ",
    "tiny": b"/F1 0.5 Tf ",
    "offpage": b"1 0 0 1 2000 2000 Tm ",
}


def build_pdf(
    pages: list[list[str]],
    *,
    title: str | None = None,
    hidden: list[list[tuple[str, str]]] | None = None,
) -> bytes:
    """A valid PDF with one Helvetica text line per entry (latin-1 text only). ``hidden[i]``: extra
    ``(text, style)`` lines on page ``i`` drawn so that a reader cannot see them (:data:`HIDDEN_STYLES`)."""
    objs: list[bytes] = []
    n = len(pages)
    first_page_obj = 4 if title is None else 5
    kids = " ".join(f"{first_page_obj + 2 * i} 0 R" for i in range(n))
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objs.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    if title is not None:
        objs.append(b"<< /Title (" + title.encode("latin-1") + b") >>")
    for i, lines in enumerate(pages):
        content = b"BT /F1 12 Tf 72 720 Td 14 TL\n"
        for line in lines:
            esc = line.encode("latin-1").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
            content += b"(" + esc + b") Tj T*\n"
        content += b"ET"
        for text, style in hidden[i] if hidden is not None and i < len(hidden) else []:
            esc = text.encode("latin-1").replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")
            content += b"\nq BT /F1 12 Tf 72 400 Td " + HIDDEN_STYLES[style] + b"(" + esc + b") Tj ET Q"
        objs.append(
            (
                "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                f"/Resources << /Font << /F1 3 0 R >> >> /Contents {first_page_obj + 1 + 2 * i} 0 R >>"
            ).encode()
        )
        objs.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"\nendstream")
    out = b"%PDF-1.4\n"
    offsets = []
    for i, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    info = " /Info 4 0 R" if title is not None else ""
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R{info} >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out
