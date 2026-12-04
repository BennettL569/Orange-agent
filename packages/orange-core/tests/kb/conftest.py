"""Helpers for knowledge-base tests: a minimal PDF writer and a deterministic embedder."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from orange_core.kb.testing import HashEmbedder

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


@pytest.fixture
def make_pdf() -> Callable[..., bytes]:
    return build_pdf


@pytest.fixture
def hash_embedder() -> HashEmbedder:
    return HashEmbedder()


@pytest.fixture
def write(tmp_path: Path) -> Callable[[Path, str | bytes], Path]:
    """``write(path, content)`` creating parent folders; str is written as UTF-8."""

    def _write(path: Path, content: str | bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            path.write_bytes(content)
        else:
            path.write_text(content, encoding="utf-8")
        return path

    return _write
