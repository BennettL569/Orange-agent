"""Tier-1 PDF parsing (MinerU) and PDF metadata sources (GROBID) for the knowledge base (plan D8).

* :class:`Tier1Parser` — turns a PDF into Markdown per page. :func:`tier1_pdf_parser` returns the MinerU
  parser when ``[components] pdf_parser = "auto"`` and the ``mineru`` component is installed, else
  ``None`` (the built-in pypdf reader is used). Cheap: a file check and the app settings.
* :class:`PdfMetadataSource` — bibliographic data of a PDF (:class:`BibHeader`: title, authors, year,
  DOI, abstract); GROBID implements it (:func:`orange_core.components.grobid.pdf_metadata_source`).

``orange_core.kb.ingest.read_pdf`` takes both; ``orange_core.kb.ingest.read_pdf_best`` resolves them
itself (the entry point for other callers, e.g. parsing reference PDFs into ``references/parsed/``).
"""

from __future__ import annotations

import io
import logging
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from orange_core.components.errors import WorkerFailed
from orange_core.components.manager import ComponentManager, default_manager
from orange_core.config import AppConfig

__all__ = [
    "MINERU_COMPONENT",
    "BibAuthor",
    "BibHeader",
    "BibReference",
    "MinerUParser",
    "PdfMetadataSource",
    "Tier1Parser",
    "Tier1Result",
    "pdf_page_count",
    "tier1_pdf_parser",
]

log = logging.getLogger(__name__)

MINERU_COMPONENT = "mineru"
#: Seconds per page a tier-1 parse may take on top of :data:`_PARSE_BASE_S` (CPU-only machines are slow).
_PARSE_PER_PAGE_S = 15.0
_PARSE_BASE_S = 120.0
_UNKNOWN_PAGES = 50


class Tier1Result(BaseModel):
    pages: list[str]
    """Markdown of every page (unsanitised: the caller sanitises)."""
    title: str = ""


@runtime_checkable
class Tier1Parser(Protocol):
    reader_id: str
    """Recorded per indexed PDF (``mineru-4.2.3``); another value re-reads the PDF."""

    def parse(self, path: Path) -> Tier1Result: ...


class BibAuthor(BaseModel):
    given: str = ""
    family: str = ""

    @property
    def name(self) -> str:
        return " ".join(p for p in (self.given, self.family) if p)


class BibHeader(BaseModel):
    """Bibliographic data of a PDF's own header."""

    title: str = ""
    authors: list[BibAuthor] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    abstract: str = ""


class BibReference(BaseModel):
    """One entry of a PDF's reference list."""

    title: str = ""
    authors: list[BibAuthor] = Field(default_factory=list)
    year: int | None = None
    doi: str | None = None
    arxiv: str | None = None
    venue: str = ""
    raw: str = ""


@runtime_checkable
class PdfMetadataSource(Protocol):
    source_id: str

    def header(self, path: Path) -> BibHeader | None:
        """The PDF's header data; ``None`` (never an exception) when it cannot be read."""
        ...


def pdf_page_count(path: Path) -> int | None:
    """Page count from a quick pypdf read (``None`` when the file cannot be read)."""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(path.read_bytes()))
        if reader.is_encrypted and not reader.decrypt(""):
            return None
        return len(reader.pages)
    except Exception:
        return None


class MinerUParser:
    """:class:`Tier1Parser` of the ``mineru`` component (MinerU's parser SDK, tier ``basic``, in the
    component's worker; ``docs/dev/PDF-PARSER-BENCH.md``)."""

    def __init__(self, manager: ComponentManager | None = None) -> None:
        self.manager = manager or default_manager()
        record = self.manager.require_installed(MINERU_COMPONENT)
        self.reader_id = f"mineru-{record.version}"

    def parse(self, path: Path) -> Tier1Result:
        path = Path(path).resolve()
        pages = pdf_page_count(path) or _UNKNOWN_PAGES
        worker = self.manager.worker(MINERU_COMPONENT)
        answer = worker.request(
            "parse", {"path": str(path)}, timeout=_PARSE_BASE_S + _PARSE_PER_PAGE_S * pages
        )
        got = answer.get("pages")
        if not isinstance(got, list) or not all(isinstance(p, str) for p in got):
            raise WorkerFailed(
                "MinerU returned no pages",
                details={"component": MINERU_COMPONENT, "reason": "protocol", "log": str(worker.log_path)},
            )
        return Tier1Result(pages=got, title=str(answer.get("title") or ""))


def tier1_pdf_parser(
    app_config: AppConfig | None = None, manager: ComponentManager | None = None
) -> Tier1Parser | None:
    """The tier-1 parser to use now, or ``None`` for the built-in reader (module docstring)."""
    manager = manager or default_manager()
    config = app_config if app_config is not None else manager.app_config()
    if config.components.pdf_parser != "auto":
        return None
    if MINERU_COMPONENT not in manager.definitions or not manager.is_installed(MINERU_COMPONENT):
        return None
    try:
        return MinerUParser(manager)
    except Exception as exc:  # e.g. removed in between: the built-in reader is always there
        log.info("tier-1 PDF parser unavailable: %s", exc)
        return None
