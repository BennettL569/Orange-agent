"""Tier-1 PDF parsing (MinerU) and PDF metadata sources (GROBID) for the knowledge base (plan D8).

* :class:`Tier1Parser` — turns a PDF into Markdown per page. :func:`tier1_pdf_parser` returns the MinerU
  parser when ``[components] pdf_parser = "auto"`` and the ``mineru`` component is installed, an
  always-unavailable stand-in while it is being installed (by this or another Orange process: nothing is
  re-read meanwhile), else ``None`` (the built-in pypdf reader is used). Cheap: file checks and the app
  settings.
* **File failures and component failures are told apart.** :meth:`MinerUParser.parse` raises an ordinary
  exception when MinerU cannot read *this file* (an ``ok: false`` answer about it, a crash or a timeout
  while parsing it, no text): the knowledge base records that and does not retry the file until it or the
  installation changes. It raises :class:`Tier1Unavailable` when MinerU itself is unusable — the worker
  cannot start or crashes / times out while loading its models, the component is not installed (removed
  or being reinstalled meanwhile), a protocol error — and also after :data:`CRASH_LIMIT` crashes or
  timeouts in a row (a GPU that fails on every parse must not mark the whole library). Then a circuit
  breaker keeps tier 1 off for :data:`RETRY_AFTER_S` in this process (``parse`` raises at once, no worker
  is started; :meth:`MinerUParser.available` is ``False``), keyed by the Orange home and the installation
  (:attr:`MinerUParser.attempt_id`), so a reinstall closes it. Nothing is recorded against the files
  then: they are read with the built-in reader for now and with MinerU once it works again.
* :class:`PdfMetadataSource` — bibliographic data of a PDF (:class:`BibHeader`: title, authors, year,
  DOI, abstract); GROBID implements it (:func:`orange_core.components.grobid.pdf_metadata_source`).

``orange_core.kb.ingest.read_pdf`` takes both; ``orange_core.kb.ingest.read_pdf_best`` resolves them
itself (the entry point for other callers, e.g. parsing reference PDFs into ``references/parsed/``).
"""

from __future__ import annotations

import io
import logging
import threading
import time
from pathlib import Path
from typing import Protocol, runtime_checkable

from pydantic import BaseModel, Field

from orange_core.components.errors import WorkerFailed, WorkerTimeout
from orange_core.components.manager import ComponentManager, default_manager
from orange_core.config import AppConfig

__all__ = [
    "CRASH_LIMIT",
    "MINERU_COMPONENT",
    "RETRY_AFTER_S",
    "BibAuthor",
    "BibHeader",
    "BibReference",
    "MinerUParser",
    "PdfMetadataSource",
    "Tier1Parser",
    "Tier1Result",
    "Tier1Unavailable",
    "pdf_page_count",
    "reset_tier1_breakers",
    "tier1_pdf_parser",
]

log = logging.getLogger(__name__)

MINERU_COMPONENT = "mineru"
#: Seconds per page a tier-1 parse may take on top of :data:`_PARSE_BASE_S` (CPU-only machines are slow).
_PARSE_PER_PAGE_S = 15.0
_PARSE_BASE_S = 120.0
_UNKNOWN_PAGES = 50
#: Seconds tier 1 stays off in this process after the component itself failed (module docstring).
RETRY_AFTER_S = 600.0
#: Crashes or timeouts on consecutive files after which the component counts as failed, not the files.
CRASH_LIMIT = 3


class Tier1Unavailable(Exception):
    """The tier-1 parser itself is unusable right now (not the file): nothing is recorded against the
    file, the built-in reader is used, and tier 1 is tried again later (module docstring). ``reason``:
    ``not_installed``, ``start``, ``protocol``, ``crashes``, ``backoff`` or ``error``."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


class _Breaker:
    """Process-wide state of the tier-1 circuit breakers: key → when tier 1 may be tried again, and
    key → crashes / timeouts on consecutive files."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open_until: dict[tuple[str, ...], float] = {}
        self._crashes: dict[tuple[str, ...], int] = {}

    def is_open(self, key: tuple[str, ...]) -> bool:
        with self._lock:
            until = self._open_until.get(key)
            if until is None:
                return False
            if time.monotonic() >= until:
                del self._open_until[key]
                return False
            return True

    def trip(self, key: tuple[str, ...]) -> None:
        with self._lock:
            self._open_until[key] = time.monotonic() + RETRY_AFTER_S
            self._crashes.pop(key, None)

    def crashed(self, key: tuple[str, ...]) -> int:
        with self._lock:
            count = self._crashes.get(key, 0) + 1
            self._crashes[key] = count
            return count

    def worked(self, key: tuple[str, ...]) -> None:
        with self._lock:
            self._crashes.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._open_until.clear()
            self._crashes.clear()


_BREAKER = _Breaker()


def reset_tier1_breakers() -> None:
    """Close every tier-1 circuit breaker of this process (tests)."""
    _BREAKER.reset()


class Tier1Result(BaseModel):
    pages: list[str]
    """Markdown of every page (unsanitised: the caller sanitises)."""
    title: str = ""


@runtime_checkable
class Tier1Parser(Protocol):
    reader_id: str
    """Recorded per indexed PDF (``mineru-4.2.3``); another value re-reads the PDF."""
    attempt_id: str
    """Recorded as ``pdf_tier1_failed`` when tier 1 cannot read a file: the reader *and* its installation
    (``mineru-4.2.3@<installed_at>``), so a reinstall gives such files another chance."""

    def available(self) -> bool:
        """``False`` while the parser is known to be unusable (circuit breaker open): don't wait for it."""
        ...

    def parse(self, path: Path) -> Tier1Result:
        """Markdown per page. Raises :class:`Tier1Unavailable` when the parser itself is unusable, any other
        exception when it cannot read this file."""
        ...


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


class _MinerUInstalling:
    """:class:`Tier1Parser` while MinerU is being (re)installed: wanted, but unusable until the installation
    ends — the knowledge base keeps every PDF's text meanwhile instead of going back to the built-in
    reader (and reading everything with MinerU again afterwards)."""

    def __init__(self, version: str) -> None:
        self.reader_id = f"mineru-{version}"
        self.attempt_id = f"{self.reader_id}@installing"

    def available(self) -> bool:
        return False

    def parse(self, path: Path) -> Tier1Result:
        raise Tier1Unavailable("MinerU is being installed", reason="installing")


class MinerUParser:
    """:class:`Tier1Parser` of the ``mineru`` component (MinerU's parser SDK, tier ``basic``, in the
    component's worker; ``docs/dev/PDF-PARSER-BENCH.md``)."""

    def __init__(self, manager: ComponentManager | None = None) -> None:
        self.manager = manager or default_manager()
        record = self.manager.require_installed(MINERU_COMPONENT)
        self.reader_id = f"mineru-{record.version}"
        self.attempt_id = f"{self.reader_id}@{record.installed_at}"
        self._key = (str(self.manager.home), MINERU_COMPONENT, self.attempt_id)

    def available(self) -> bool:
        return not _BREAKER.is_open(self._key)

    def _unavailable(self, reason: str, message: str) -> Tier1Unavailable:
        _BREAKER.trip(self._key)
        log.warning(
            "MinerU is unusable (%s: %s); the built-in PDF reader is used for %d s",
            reason,
            message,
            int(RETRY_AFTER_S),
        )
        return Tier1Unavailable(message, reason=reason)

    def parse(self, path: Path) -> Tier1Result:
        if _BREAKER.is_open(self._key):
            raise Tier1Unavailable("MinerU failed recently; not retried yet", reason="backoff")
        path = Path(path).resolve()
        pages = pdf_page_count(path) or _UNKNOWN_PAGES
        try:
            worker = self.manager.worker(MINERU_COMPONENT)
        except Exception as exc:  # not installed (removed / being reinstalled meanwhile), settings…
            reason = "not_installed" if getattr(exc, "code", "") == "components.not_installed" else "error"
            raise self._unavailable(reason, str(exc)) from exc
        try:
            answer = worker.request(
                "parse", {"path": str(path)}, timeout=_PARSE_BASE_S + _PARSE_PER_PAGE_S * pages
            )
        except (WorkerFailed, WorkerTimeout) as exc:
            phase = exc.details.get("phase")
            reason = str(exc.details.get("reason") or "")
            if phase != "request" or reason == "protocol":
                # cannot start / load, or the protocol broke: MinerU, not this file
                raise self._unavailable("start" if phase == "start" else "protocol", exc.message) from exc
            if isinstance(exc, WorkerTimeout) or reason == "exited":
                if _BREAKER.crashed(self._key) >= CRASH_LIMIT:
                    raise self._unavailable("crashes", exc.message) from exc
                raise  # a crash or timeout on this file
            _BREAKER.worked(self._key)  # an ok:false answer: the worker works, this file does not
            raise
        except Exception as exc:  # anything unexpected is not the file's fault
            raise self._unavailable("error", f"{type(exc).__name__}: {exc}") from exc
        got = answer.get("pages")
        if not isinstance(got, list) or not all(isinstance(p, str) for p in got):
            raise self._unavailable("protocol", "MinerU returned no pages")
        _BREAKER.worked(self._key)
        return Tier1Result(pages=got, title=str(answer.get("title") or ""))


def tier1_pdf_parser(
    app_config: AppConfig | None = None, manager: ComponentManager | None = None
) -> Tier1Parser | None:
    """The tier-1 parser to use now, or ``None`` for the built-in reader (module docstring)."""
    manager = manager or default_manager()
    config = app_config if app_config is not None else manager.app_config()
    if config.components.pdf_parser != "auto":
        return None
    if MINERU_COMPONENT not in manager.definitions:
        return None
    if manager.is_installing(MINERU_COMPONENT):
        return _MinerUInstalling(manager.spec(MINERU_COMPONENT).version)
    if not manager.is_installed(MINERU_COMPONENT):
        return None
    try:
        return MinerUParser(manager)
    except Exception as exc:  # e.g. removed in between: the built-in reader is always there
        log.info("tier-1 PDF parser unavailable: %s", exc)
        return None
