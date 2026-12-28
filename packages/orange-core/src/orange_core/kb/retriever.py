"""Retrieval over one knowledge layer: LanceDB tables with BM25 full-text search, an optional vector
column, and reciprocal-rank fusion (plan §D8).

Storage
-------
One LanceDB database per location and one current table per layer:

* project layer → ``<workspace>/.orange-cache/index/kb/chunks_project_<id>.lance``
* user layer    → ``~/.orange/cache/index/kb/chunks_user_<id>.lance``
* builtin layer → ``~/.orange/cache/index/kb/chunks_builtin_<id>.lance``

``chunks_<layer>.meta.json`` records the index configuration (schema version, chunker fingerprint,
full-text backend, **embedder model id and dimensions**), the name of the current table, a random
``index_id`` per full build and, per source file, its SHA-256, chunk count, the glyphs of a PDF whose
text could not be decoded (``partly_unreadable``), what was removed as hidden text (``hidden``), whether
its vectors are still missing (``vectors_pending``) and the reader of a PDF's text (``pdf_text``: the
built-in visible-text reader's :data:`~orange_core.kb.ingest.PDF_TEXT_VERSION`, or a tier-1 parser and
the hidden-text check that chose its pages, such as ``mineru-4.2.3+visible-1``, when the optional MinerU
component is installed — ``orange_core.components.pdf``, :func:`~orange_core.kb.ingest.tier1_reader`).
Re-indexing is incremental by content hash; an unchanged PDF read by another reader than the one
wanted now is read again when (a) tier 1 is wanted and its text has not already been refused for it
(``pdf_tier1_failed`` holds the tier-1 parser *and its installation*: a file tier 1 cannot read, or
whose tier-1 text cannot be kept apart from its hidden text, is not retried on every update, only after
it changes or tier 1 is installed again), (b) the built-in reader is wanted and tier 1 had read it
(MinerU was removed or ``[components] pdf_parser = "pypdf"``), (c) it was indexed by an older built-in
version (every version before ``visible-1`` indexed text a reader cannot see:
:func:`~orange_core.kb.ingest.pdf_text_changed`), or (d) tier 1 read it without today's hidden-text
check (:func:`~orange_core.kb.ingest.tier1_checked`; read again even while tier 1 is unusable). (c) and
(d) are decided before (a), so a PDF whose current text was never checked for hidden text is not left
as it is when tier 1 fails during the sync. The others are only stamped. When tier 1 is wanted but
**unusable right now** (its circuit breaker is open: the worker could not start, the component vanished
meanwhile…; ``orange_core.components.pdf``), neither (a) nor (b) applies — PDFs MinerU read keep their MinerU text — and new or changed PDFs are read with the
built-in reader without a failure mark, so they are read with tier 1 once it works again; if tier 1
becomes unusable during a sync, the files queued only for a tier-1 re-read keep their entry. A configuration difference (another embedding model, chunker, schema,
backend) makes the index ``needs_rebuild`` and the next :meth:`LanceRetriever.sync` rebuilds it from
scratch (plan §D8: "换嵌入模型会触发重建索引"). Supplying **no** embedder is not a model change: an
index with vectors is then left alone (``sync`` raises :class:`~orange_core.kb.errors.KbEmbedderMissing`
unless ``rebuild=True``) instead of silently dropping and later re-buying every vector. Indexes are
caches and can always be deleted.

An embedding provider failure (offline, out of credit, rate-limited, a vector size that no longer matches)
never stops indexing, and background budget / price refusals are handled the same way: successful batches
are stored, the remaining rows of new and changed files get null vectors (which vector search skips), and
their documents are marked ``vectors_pending``, so they are searchable by keywords at once. The next sync
that reaches the model submits only the stored rows still missing a vector — the files are not read again
(:attr:`SyncReport.vectors_added`); the caller decides when to retry
(:class:`~orange_core.kb.service.KnowledgeBase` backs off). Embedding stops at the first failing
batch, and for :data:`EMBED_COOLDOWN_S` seconds after a failure search uses BM25 alone instead of calling
the model for every query. Writers serialise on ``chunks_<layer>.lock`` (``filelock``);
readers never lock (Lance is MVCC).

Crash safety: the meta file is the commit point. A full rebuild fills a **new** table, then
atomically switches the meta file to it and only then drops the old table (and any orphan of an
interrupted build), so a failed or interrupted rebuild leaves the previous index fully usable. An
incremental sync first deletes every row of each document it is about to write (added, updated and
removed alike), so replaying a sync that stopped after ``add`` but before the meta write — Ctrl-C,
a killed process, a full disk — never duplicates rows or keeps stale text.

Full-text search and CJK
------------------------
Investigated in the installed LanceDB 0.41.0 (native FTS; the Tantivy backend is gone):

* ``base_tokenizer="simple"`` (default) — whitespace/punctuation split: a Chinese sentence becomes
  one token, so Chinese queries find nothing. Unusable for CJK.
* ``"jieba/*"`` / ``"lindera/*"`` — need dictionary models under ``LANCE_LANGUAGE_MODEL_HOME``
  (``~/Library/Application Support/lance/language_models`` by default); index creation fails without
  them and they would have to be downloaded or shipped. Not used (offline, no runtime downloads).
* ``"ngram"`` — works offline but n-grams Latin text too (``network`` also matches unrelated words
  sharing trigrams), hurting English precision.
* ``"icu"`` — ICU4X word segmentation whose CJK dictionaries are **compiled into the LanceDB
  binary**: works offline, segments Chinese/Japanese words (verified: "神经网络", "计算 力学",
  "形態素" all match) and keeps English stemming + stop words. **Chosen** (backend ``lance-icu``).

If creating the ICU index fails (another LanceDB build), the retriever falls back to the pure-Python
BM25 of :mod:`orange_core.kb.bm25` with CJK character bigrams (backend ``python-bm25``), computed
from the table rows at query time. ``fts_backend="python"`` forces the fallback.

Hybrid ranking
--------------
Each ranker (BM25, and cosine vector search when an :class:`~orange_core.runtime_api.Embedder` whose
``model_id`` matches the index is supplied) returns its top ``max(3k, 24)`` chunks; the lists are fused
with reciprocal-rank fusion, ``score = Σ 1 / (60 + rank)``. Rank-based scores are comparable across
layers, which lets :class:`~orange_core.kb.service.KnowledgeBase` merge layers fairly.

Telemetry (plan §5.18)
----------------------
Checked in the installed package: LanceDB 0.41.0 OSS sends **no usage telemetry** — the PostHog
"diagnostics" module of early releases (``lancedb.utils.events``/``lancedb.utils.config``) no longer
exists; the only metrics hook is the opt-in OpenTelemetry bridge
``lancedb.otel.instrument_lancedb_metrics``, which Orange never calls; network clients in the binary
are only used for remote URIs (``db://``, ``s3://``…), and Orange only opens local directories.
The Rust log level is set to ``error`` (``LANCEDB_LOG``) unless the user set it, to keep
"dataset will be created" warnings out of CLI output. ``tests/kb/test_telemetry.py`` fails if a
future version brings a telemetry module back.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar, runtime_checkable

from pydantic import BaseModel, Field

from orange_core.budget.meter import in_durable_job
from orange_core.clock import format_ts, utcnow
from orange_core.errors import BudgetExceeded, PriceUnknown, ReadOnlyWorkspace
from orange_core.kb.bm25 import BM25Index
from orange_core.kb.errors import KbEmbedderMissing, KbIndexError
from orange_core.kb.files import atomic_write_text
from orange_core.kb.ingest import (
    PDF_TEXT_VERSION,
    ChunkingOptions,
    ingest_file,
    is_tier1_reader,
    pdf_text_changed,
    tier1_attempt_id,
    tier1_available,
    tier1_checked,
    tier1_reader,
)
from orange_core.kb.model import (
    INGEST_REASONS,
    Chunk,
    HiddenTextSummary,
    Hit,
    KbLayer,
    KbProblem,
    KbProblemCode,
    MediaType,
)
from orange_core.pdftext.fonts import UndecodableFont
from orange_core.runtime_api import Embedder

if TYPE_CHECKING:
    import pyarrow as pa

    from orange_core.components.pdf import PdfMetadataSource, Tier1Parser

__all__ = [
    "EMBED_COOLDOWN_S",
    "FTS_LANCE",
    "FTS_PYTHON",
    "INDEX_SCHEMA_VERSION",
    "RRF_K",
    "FtsBackend",
    "IndexMeta",
    "IndexStatus",
    "IndexedDoc",
    "LanceRetriever",
    "Retriever",
    "SearchFilters",
    "SourceFile",
    "SyncReport",
    "import_lancedb",
    "rrf_fuse",
]

log = logging.getLogger(__name__)

_T = TypeVar("_T")

INDEX_SCHEMA_VERSION = 1
RRF_K = 60
EMBED_BATCH = 32
#: After an embedding failure, search skips the vector half (BM25 only) for this many seconds.
EMBED_COOLDOWN_S = 60.0
FTS_LANCE = "lance-icu"
FTS_PYTHON = "python-bm25"
FtsBackend = Literal["auto", "lance", "python"]
_LOCK_TIMEOUT_S = 300.0
#: How often a sync waiting for a file to be read or for an embedding request asks ``check_open``.
_STOP_POLL_S = 0.25
_DELETE_BATCH = 200
_COLUMNS = [
    "chunk_id",
    "doc_id",
    "relpath",
    "pack_id",
    "media_type",
    "title",
    "ordinal",
    "heading",
    "page_start",
    "page_end",
    "text",
]


def import_lancedb() -> Any:
    """Import ``lancedb`` with Orange's settings (quiet Rust logs; see module docstring on telemetry)."""
    os.environ.setdefault("LANCEDB_LOG", "error")
    import lancedb

    return lancedb


# --- public models ----------------------------------------------------------------------------


class SearchFilters(BaseModel):
    """Restrict a search. ``None`` means "no restriction"; an empty list matches nothing."""

    layers: list[KbLayer] | None = None
    pack_ids: list[str] | None = None
    doc_ids: list[str] | None = None
    media_types: list[MediaType] | None = None

    def is_empty_match(self) -> bool:
        return any(
            v is not None and len(v) == 0
            for v in (self.layers, self.pack_ids, self.doc_ids, self.media_types)
        )


@runtime_checkable
class Retriever(Protocol):
    """Anything that answers knowledge queries (a single layer or the whole knowledge base)."""

    async def search(self, query: str, k: int = 8, filters: SearchFilters | None = None) -> list[Hit]:
        """Top ``k`` hits for ``query`` (best first)."""
        ...


class SourceFile(BaseModel):
    """A file the knowledge base wants indexed in a layer."""

    relpath: str
    path: Path
    content_sha256: str
    pack_id: str | None = None


class IndexedDoc(BaseModel):
    content_sha256: str
    pack_id: str | None = None
    media_type: MediaType | None = None
    title: str = ""
    chunks: int = 0
    error: str | None = None
    """Why the file could not be ingested (English, for logs; kept until its content changes)."""
    error_reason: str | None = None
    """Stable reason of the failure (a ``kb.ingest.reason.<reason>`` key)."""
    undecodable: list[UndecodableFont] = Field(default_factory=list)
    """A PDF whose text is incomplete: the fonts whose glyphs could not be decoded, with their pages."""
    pdf_text: str | None = None
    """The reader a PDF was read with: the built-in :data:`~orange_core.kb.ingest.PDF_TEXT_VERSION` or a
    tier-1 parser and its hidden-text check (``mineru-4.2.3+visible-1``,
    :func:`~orange_core.kb.ingest.tier1_reader`) (``None``: before versions were recorded, or not a PDF)."""
    pdf_tier1_failed: str | None = None
    """The tier-1 parser and installation (``attempt_id``, ``mineru-4.2.3@<installed_at>``) whose text is not
    used for this PDF — it could not read it, or its text could not be kept apart from the PDF's hidden
    text (its text is the built-in reader's; not retried until the file changes or tier 1 is installed
    again)."""
    hidden: HiddenTextSummary | None = None
    """A PDF indexed without text a reader cannot see: what was removed (counts and pages only)."""
    vectors_pending: bool = False
    """Indexed for keyword search, but (some of) its vectors are missing: the embedding model failed
    when it was indexed. The next sync that reaches the model adds them from the stored rows."""


class IndexMeta(BaseModel):
    """``<table>.meta.json``."""

    schema_version: int = INDEX_SCHEMA_VERSION
    layer: KbLayer
    fts_backend: str
    chunker: str
    embedder_model_id: str | None = None
    embedder_dimensions: int | None = None
    table: str | None = None
    """Current LanceDB table (a fresh name per full build; ``None``: legacy ``chunks_<layer>``)."""
    index_id: str | None = None
    """Random id of the current full build (changes with every rebuild)."""
    docs: dict[str, IndexedDoc] = Field(default_factory=dict)
    updated_at: str | None = None


class IndexStatus(BaseModel):
    """Health of one layer's index (``orange doctor``, ``GET /kb``)."""

    layer: KbLayer
    db_path: str
    table: str
    exists: bool
    docs: int = 0
    chunks: int = 0
    failed: int = 0
    partly_unreadable: int = 0
    """Indexed PDFs whose text is incomplete (glyphs that could not be decoded)."""
    hidden_text: int = 0
    """Indexed PDFs from which text a reader cannot see was removed (figure trims not counted)."""
    vectors_pending: int = 0
    """Indexed files without (all of) their vectors yet: found by keywords only until the embedding
    model answers again."""
    fts_backend: str | None = None
    embedder_model_id: str | None = None
    embedder_missing: bool = False
    """The index has vectors but this retriever has no embedder: vector search is off and
    :meth:`LanceRetriever.sync` refuses to update the index (pass the embedder, or rebuild)."""
    needs_rebuild: bool = False
    reasons: list[str] = Field(default_factory=list)
    """Stable keys: ``schema``, ``chunker``, ``embedder``, ``fts_backend``, ``missing_table``."""
    updated_at: str | None = None


class SyncReport(BaseModel):
    """What :meth:`LanceRetriever.sync` did."""

    layer: KbLayer
    added: list[str] = Field(default_factory=list)
    updated: list[str] = Field(default_factory=list)
    removed: list[str] = Field(default_factory=list)
    unchanged: int = 0
    failed: dict[str, KbProblem] = Field(default_factory=dict)
    """Files that could not be ingested: relpath → :class:`KbProblem` (``ingest_failed`` /
    ``unreadable``; localizable)."""
    partly_unreadable: dict[str, KbProblem] = Field(default_factory=dict)
    """Files ingested in this sync whose text is incomplete: relpath → :class:`KbProblem`
    (``partly_unreadable``: PDF glyphs that could not be decoded, indexed as U+FFFD)."""
    hidden_text: dict[str, KbProblem] = Field(default_factory=dict)
    """PDFs ingested in this sync without text a reader cannot see: relpath → :class:`KbProblem`
    (``hidden_text_removed``; a possible prompt injection, plan §5.17 item 7)."""
    vectors_added: list[str] = Field(default_factory=list)
    """Files indexed earlier with missing vectors for which this sync added at least one vector."""
    vectors_pending: list[str] = Field(default_factory=list)
    """Files of the layer still without (all of) their vectors after this sync."""
    embed_failed: KbProblem | None = None
    """The embedding model failed during this sync (``embed_failed``): the files in
    :attr:`vectors_pending` are searchable by keywords only until a later sync reaches it."""
    docs: int = 0
    chunks: int = 0
    rebuilt: bool = False
    rebuild_reasons: list[str] = Field(default_factory=list)
    fts_backend: str = FTS_LANCE
    embedder_model_id: str | None = None

    @property
    def changed(self) -> bool:
        return bool(self.added or self.updated or self.removed or self.rebuilt or self.vectors_added)


#: Characters of context on each side of an exact match (:meth:`LanceRetriever.grep`).
GREP_CONTEXT = 150


# --- fusion -----------------------------------------------------------------------------------


def rrf_fuse(ranked: list[tuple[str, list[str]]], *, k: int = RRF_K) -> list[tuple[str, float, list[str]]]:
    """Reciprocal-rank fusion of named ranked id lists → ``(id, score, rankers)`` best first.

    Ties are broken by id so results are deterministic.
    """
    scores: dict[str, float] = {}
    sources: dict[str, list[str]] = {}
    for name, ids in ranked:
        seen: set[str] = set()
        for rank, item in enumerate(ids, start=1):
            if item in seen:
                continue
            seen.add(item)
            scores[item] = scores.get(item, 0.0) + 1.0 / (k + rank)
            sources.setdefault(item, []).append(name)
    ordered = sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))
    return [(item, score, sources[item]) for item, score in ordered]


def _sql_str(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _where_clause(filters: SearchFilters | None) -> str | None:
    if filters is None:
        return None
    parts = []
    for column, values in (
        ("pack_id", filters.pack_ids),
        ("doc_id", filters.doc_ids),
        ("media_type", [m.value for m in filters.media_types] if filters.media_types is not None else None),
    ):
        if values is not None:
            parts.append(f"{column} IN ({', '.join(_sql_str(v) for v in values)})")
    return " AND ".join(parts) or None


def _row_matches(row: dict[str, Any], filters: SearchFilters | None) -> bool:
    if filters is None:
        return True
    if filters.pack_ids is not None and row.get("pack_id") not in filters.pack_ids:
        return False
    if filters.doc_ids is not None and row.get("doc_id") not in filters.doc_ids:
        return False
    return not (
        filters.media_types is not None
        and row.get("media_type") not in {m.value for m in filters.media_types}
    )


# --- the retriever ----------------------------------------------------------------------------


class LanceRetriever:
    """Index + search for one layer (see module docstring).

    ``root`` is the layer's source directory (hits resolve ``source_path`` against it, so an index
    survives the workspace being moved). ``embedder`` adds a vector column; without one the index is
    BM25-only. ``fts_backend``: ``"auto"`` (ICU in LanceDB, falling back to Python BM25), ``"lance"``
    or ``"python"``. ``pdf_tier1`` / ``pdf_metadata``: the tier-1 PDF parser and the PDF metadata
    source; ``"auto"`` (default) resolves them at every :meth:`sync` from the app settings and the
    installed optional components (``orange_core.components.pdf.tier1_pdf_parser``,
    ``orange_core.components.grobid.pdf_metadata_source``), ``None`` disables them. ``check_open``: called
    before every step of :meth:`sync` that writes the index folder (and between the files and embedding
    requests of a sync); it raises to stop the sync there. The knowledge base passes one that raises
    ``workspace.closed`` once its workspace was closed: the folder may be moved or rolled back meanwhile
    (``orange_server`` maintenance).
    """

    def __init__(
        self,
        db_dir: Path,
        layer: KbLayer,
        root: Path,
        *,
        embedder: Embedder | None = None,
        fts_backend: FtsBackend = "auto",
        chunking: ChunkingOptions | None = None,
        pdf_tier1: Tier1Parser | Literal["auto"] | None = "auto",
        pdf_metadata: PdfMetadataSource | Literal["auto"] | None = "auto",
        check_open: Callable[[], None] | None = None,
    ) -> None:
        self.db_dir = Path(db_dir)
        self.layer = KbLayer(layer)
        self.root = Path(root)
        self.embedder = embedder
        self.fts_backend: FtsBackend = fts_backend
        self.chunking = chunking or ChunkingOptions()
        self.pdf_tier1 = pdf_tier1
        self.pdf_metadata = pdf_metadata
        self.check_open = check_open
        self.base_name = f"chunks_{self.layer.value}"
        self.meta_path = self.db_dir / f"{self.base_name}.meta.json"
        self.lock_path = self.db_dir / f"{self.base_name}.lock"
        self._table_re = re.compile(rf"{re.escape(self.base_name)}(?:_[0-9a-f]{{8,32}})?")
        self._db: Any = None
        self._bm25_cache: tuple[tuple[str, str, int], BM25Index, dict[str, dict[str, Any]]] | None = None
        self._cache_lock = threading.Lock()
        self._embed_down_until = 0.0
        """``time.monotonic()`` until which search does not call the embedder (after a failure)."""

    def __repr__(self) -> str:
        return f"<LanceRetriever {self.layer.value} at {self.db_dir}>"

    def _check_open(self) -> None:
        if self.check_open is not None:
            self.check_open()

    async def _unless_stopped(self, awaitable: Awaitable[_T]) -> _T:
        """Await ``awaitable`` — a step that writes nothing to the index folder (reading a file, an
        embedding request) — and abandon it as soon as ``check_open`` raises: a tier-1 parse can take
        minutes, and whoever closed the workspace waits for the sync to stop. An abandoned worker thread
        runs to its end but its result is dropped."""
        if self.check_open is None:
            return await awaitable
        task = asyncio.ensure_future(awaitable)
        try:
            while True:
                done, _ = await asyncio.wait({task}, timeout=_STOP_POLL_S)
                if done:
                    return task.result()
                self._check_open()
        except BaseException:
            task.cancel()
            raise

    def _pdf_readers(self) -> tuple[Tier1Parser | None, PdfMetadataSource | None]:
        """The tier-1 parser and metadata source of this sync (never raises: the built-in reader is
        always there)."""
        tier1 = self.pdf_tier1
        metadata = self.pdf_metadata
        if tier1 == "auto" or metadata == "auto":
            try:
                from orange_core.components.manager import default_manager

                manager = default_manager()
                config = manager.app_config()
            except Exception as exc:
                log.warning("cannot check the optional PDF components: %s", exc)
                return (None if tier1 == "auto" else tier1), (None if metadata == "auto" else metadata)  # type: ignore[return-value]
            if tier1 == "auto":
                try:
                    from orange_core.components.pdf import tier1_pdf_parser

                    tier1 = tier1_pdf_parser(config, manager)
                except Exception as exc:
                    log.warning("cannot use the tier-1 PDF parser: %s", exc)
                    tier1 = None
            if metadata == "auto":
                try:
                    from orange_core.components.grobid import pdf_metadata_source

                    metadata = pdf_metadata_source(config, manager)
                except Exception as exc:
                    log.warning("cannot use the PDF metadata source: %s", exc)
                    metadata = None
        return tier1, metadata  # type: ignore[return-value]

    @staticmethod
    async def _pdf_reread(
        src: SourceFile, old: IndexedDoc, tier1: Tier1Parser | None, *, tier1_down: bool = False
    ) -> str | None:
        """Why an unchanged PDF, read by another reader than the one wanted now, is read again (module
        docstring, rules ``"a"`` to ``"d"``), ``None`` when it is not (``tier1_down``: tier 1 is wanted but
        unusable right now). Only ``"a"`` (a tier-1 re-read) may be dropped when tier 1 fails during the
        sync: the others replace text that must not stay (hidden text) or a reader that is not wanted.
        So ``"d"`` and ``"c"`` are decided first: a PDF whose current text was not checked for hidden text
        is never queued as a droppable ``"a"``, even when tier 1 has not tried it yet."""
        if is_tier1_reader(old.pdf_text) and not tier1_checked(old.pdf_text):
            return "d"  # tier 1's text, not chosen by today's hidden-text check
        if (
            not is_tier1_reader(old.pdf_text)
            and old.pdf_text != PDF_TEXT_VERSION
            and await asyncio.to_thread(pdf_text_changed, src.path, old.pdf_text)
        ):
            return "c"  # an older built-in version (every one before visible-1 indexed hidden text)
        if tier1 is not None:
            if not tier1_down and old.pdf_tier1_failed != tier1_attempt_id(tier1):
                return "a"  # tier 1 has not tried this file (with this installation) yet
        elif is_tier1_reader(old.pdf_text):
            return "b"  # back to the built-in reader
        return None

    # --- metadata -----------------------------------------------------------------------------
    def read_meta(self) -> IndexMeta | None:
        try:
            return IndexMeta.model_validate_json(self.meta_path.read_bytes())
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning(
                "kb index metadata %s is unreadable (%s); the index will be rebuilt", self.meta_path, exc
            )
            return None

    def _write_meta(self, meta: IndexMeta) -> None:
        atomic_write_text(self.meta_path, meta.model_dump_json(indent=1) + "\n")

    def _table_of(self, meta: IndexMeta | None) -> str:
        return (meta.table if meta is not None else None) or self.base_name

    @property
    def table_name(self) -> str:
        """Name of the current table (from the metadata; the legacy name when there is none)."""
        return self._table_of(self.read_meta())

    def embedder_missing(self, meta: IndexMeta | None = None) -> str | None:
        """Model id of the index's vectors when this retriever has no embedder (else ``None``)."""
        meta = meta if meta is not None else self.read_meta()
        if self.embedder is None and meta is not None and meta.embedder_model_id:
            return meta.embedder_model_id
        return None

    @property
    def embedder_model_id(self) -> str | None:
        return self.embedder.model_id if self.embedder is not None else None

    def _embedder_dims(self) -> int | None:
        return int(self.embedder.dimensions) if self.embedder is not None else None

    def rebuild_reasons(self, meta: IndexMeta | None = None) -> list[str]:
        """Why the stored index does not match this retriever's configuration (empty = up to date).

        A missing index is not a reason: it is simply built by the next :meth:`sync`.
        """
        meta = meta if meta is not None else self.read_meta()
        if meta is None:
            return []
        reasons = []
        if meta.schema_version != INDEX_SCHEMA_VERSION:
            reasons.append("schema")
        if meta.chunker != self.chunking.fingerprint():
            reasons.append("chunker")
        # Only a *different* model (or dimensions) is a reason. No embedder at all is not: that
        # would drop every vector and re-embed the whole corpus on the next run with the embedder.
        if self.embedder is not None and (
            meta.embedder_model_id != self.embedder_model_id
            or meta.embedder_dimensions != self._embedder_dims()
        ):
            reasons.append("embedder")
        wanted = {"lance": FTS_LANCE, "python": FTS_PYTHON}.get(self.fts_backend)
        if wanted is not None and meta.fts_backend != wanted:
            reasons.append("fts_backend")
        if not self._table_exists(self._table_of(meta)):
            reasons.append("missing_table")
        return reasons

    @property
    def needs_rebuild(self) -> bool:
        """True when the stored index was built with another embedder / chunker / schema / backend."""
        return bool(self.rebuild_reasons())

    def status(self) -> IndexStatus:
        meta = self.read_meta()
        if meta is None:
            return IndexStatus(layer=self.layer, db_path=str(self.db_dir), table=self.base_name, exists=False)
        reasons = self.rebuild_reasons(meta)
        return IndexStatus(
            layer=self.layer,
            db_path=str(self.db_dir),
            table=self._table_of(meta),
            exists=True,
            embedder_missing=self.embedder_missing(meta) is not None,
            docs=sum(1 for d in meta.docs.values() if d.error is None),
            chunks=sum(d.chunks for d in meta.docs.values()),
            failed=sum(1 for d in meta.docs.values() if d.error is not None),
            partly_unreadable=sum(1 for d in meta.docs.values() if d.error is None and d.undecodable),
            hidden_text=sum(
                1
                for d in meta.docs.values()
                if d.error is None and d.hidden is not None and d.hidden.blocking_pieces()
            ),
            vectors_pending=sum(1 for d in meta.docs.values() if d.error is None and d.vectors_pending),
            fts_backend=meta.fts_backend,
            embedder_model_id=meta.embedder_model_id,
            needs_rebuild=bool(reasons),
            reasons=reasons,
            updated_at=meta.updated_at,
        )

    # --- LanceDB plumbing ---------------------------------------------------------------------
    def _connect(self) -> Any:
        if self._db is None:
            self.db_dir.mkdir(parents=True, exist_ok=True)
            self._db = import_lancedb().connect(str(self.db_dir))
        return self._db

    def _table_exists(self, name: str | None = None) -> bool:
        return (self.db_dir / f"{name or self.table_name}.lance").is_dir()

    def _open_table(self, name: str | None = None) -> Any | None:
        name = name or self.table_name
        if not self._table_exists(name):
            return None
        try:
            return self._connect().open_table(name)
        except (ValueError, FileNotFoundError):
            return None

    def _drop_table(self, name: str) -> None:
        try:
            self._connect().drop_table(name)
        except Exception as exc:  # already gone, or a half-written directory
            log.debug("could not drop LanceDB table %s: %s", name, exc)
            import shutil

            shutil.rmtree(self.db_dir / f"{name}.lance", ignore_errors=True)

    def _drop_others(self, keep: str | None) -> None:
        """Drop every table of this layer except ``keep`` (old builds, orphans of interrupted ones)."""
        try:
            entries = list(self.db_dir.iterdir())
        except OSError:
            return
        for entry in entries:
            if entry.suffix != ".lance" or not self._table_re.fullmatch(entry.stem) or entry.stem == keep:
                continue
            self._drop_table(entry.stem)

    def _schema(self, dims: int | None) -> pa.Schema:
        import pyarrow as pa

        fields = [
            pa.field("chunk_id", pa.string(), nullable=False),
            pa.field("doc_id", pa.string(), nullable=False),
            pa.field("relpath", pa.string()),
            pa.field("pack_id", pa.string()),
            pa.field("media_type", pa.string()),
            pa.field("title", pa.string()),
            pa.field("ordinal", pa.int32()),
            pa.field("heading", pa.string()),
            pa.field("page_start", pa.int32()),
            pa.field("page_end", pa.int32()),
            pa.field("token_count", pa.int32()),
            pa.field("text", pa.string()),
            pa.field("search_text", pa.string()),
        ]
        if dims:
            fields.append(pa.field("vector", pa.list_(pa.float32(), dims)))
        return pa.schema(fields)

    def _create_fts_index(self, table: Any) -> None:
        from lancedb.index import FTS

        table.create_index("search_text", config=FTS(base_tokenizer="icu", with_position=False), replace=True)

    def clear(self) -> None:
        """Delete this layer's tables and metadata (the next :meth:`sync` rebuilds)."""
        with self._locked():
            self.meta_path.unlink(missing_ok=True)  # the commit point goes first
            self._drop_others(None)
            self._bm25_cache = None

    def _locked(self) -> Any:
        """Cross-process writer lock. ``thread_local=False`` so :meth:`sync` can acquire it in a
        worker thread (never blocking the event loop) and release it from the loop thread."""
        from filelock import FileLock

        self.db_dir.mkdir(parents=True, exist_ok=True)
        return FileLock(str(self.lock_path), timeout=_LOCK_TIMEOUT_S, thread_local=False)

    # --- embedding ----------------------------------------------------------------------------
    async def _embed_batch(self, batch: list[str], kind: str) -> list[list[float]]:
        """One embedding request; :class:`KbIndexError` for provider / vector failures. Budget, price
        and read-only refusals propagate unchanged so an explicit index build shows the real error."""
        assert self.embedder is not None
        dims = self._embedder_dims()
        try:
            vectors = await self.embedder.embed(batch, kind=kind)
        except (BudgetExceeded, PriceUnknown, ReadOnlyWorkspace):
            raise
        except Exception as exc:
            # Only the exception type: its text may contain an endpoint URL or a key.
            raise KbIndexError(
                "the embedding model failed",
                details={"model_id": self.embedder.model_id, "error": type(exc).__name__},
            ) from exc
        if len(vectors) != len(batch):
            raise KbIndexError(
                "embedder returned a wrong number of vectors",
                details={"expected": len(batch), "got": len(vectors), "model_id": self.embedder.model_id},
            )
        out: list[list[float]] = []
        for vec in vectors:
            values = [float(x) for x in vec]
            if len(values) != dims or not all(math.isfinite(x) for x in values):
                raise KbIndexError(
                    "embedder returned a malformed vector",
                    details={
                        "expected_dimensions": dims,
                        "got": len(values),
                        "model_id": self.embedder.model_id,
                    },
                )
            out.append(values)
        return out

    async def _embed(self, texts: list[str], kind: str) -> list[list[float]]:
        """Every vector, or :class:`KbIndexError` (search: the query)."""
        out: list[list[float]] = []
        for start in range(0, len(texts), EMBED_BATCH):
            out.extend(await self._embed_batch(texts[start : start + EMBED_BATCH], kind))
        return out

    async def _embed_partial(
        self, texts: list[str], kind: str, *, strict_embed: bool = False
    ) -> tuple[list[list[float] | None], KbIndexError | None]:
        """The vectors of ``texts`` batch by batch, stopping at the first failing batch (no point in
        sending the rest to a model that just failed): ``None`` for that batch and every later text,
        and the error."""
        out: list[list[float] | None] = []
        for start in range(0, len(texts), EMBED_BATCH):
            self._check_open()
            try:
                out.extend(await self._unless_stopped(self._embed_batch(texts[start : start + EMBED_BATCH], kind)))
            except KbIndexError as exc:
                self._embed_down_until = time.monotonic() + EMBED_COOLDOWN_S
                out.extend([None] * (len(texts) - start))
                return out, exc
            except (BudgetExceeded, PriceUnknown) as exc:
                if strict_embed or (isinstance(exc, BudgetExceeded) and in_durable_job()):
                    raise
                reason = "budget_exceeded" if isinstance(exc, BudgetExceeded) else "price_unknown"
                out.extend([None] * (len(texts) - start))
                return out, KbIndexError(
                    "the embedding request was refused",
                    details={"model_id": self.embedder.model_id, "error": type(exc).__name__, "reason": reason},
                )
        if texts:
            self._embed_down_until = 0.0
        return out, None

    # --- indexing -----------------------------------------------------------------------------
    async def sync(
        self, sources: list[SourceFile], *, rebuild: bool = False, strict_embed: bool = False
    ) -> SyncReport:
        """Make the index reflect ``sources`` (all files of the layer): ingest new / changed files
        (by SHA-256), drop removed ones, rebuild everything when the configuration changed or
        ``rebuild`` is set. Files that cannot be ingested — for *any* reason — are reported in
        ``failed`` and skipped until their content changes. When the embedding model fails, the files
        are indexed without vectors (``vectors_pending``, ``embed_failed``; module docstring) and a
        later sync adds them without reading the files again. Background syncs treat budget / price
        refusals the same way; ``strict_embed=True`` (an explicit refresh) raises them before the commit.
        Raises :class:`KbIndexError` if storage
        fails (the previous index stays usable), :class:`KbEmbedderMissing` when the index has vectors
        but no embedder was given (pass ``rebuild=True`` to rebuild it without vectors). Blocking
        work (ingestion, LanceDB writes) runs in worker threads."""
        from filelock import Timeout

        self._check_open()  # before _locked() creates the index folder
        lock = self._locked()
        try:
            # Waiting happens in a worker thread: a second sync of the same layer in this event
            # loop (or another process) waits without blocking the loop the holder runs on.
            await asyncio.to_thread(lock.acquire)
        except Timeout as exc:
            raise KbIndexError(
                "the knowledge index is busy (another Orange process is indexing)",
                details={"lock": str(self.lock_path)},
            ) from exc
        try:
            self._check_open()
            return await self._sync_locked(sources, rebuild=rebuild, strict_embed=strict_embed)
        finally:
            lock.release()

    async def _sync_locked(
        self, sources: list[SourceFile], *, rebuild: bool, strict_embed: bool = False
    ) -> SyncReport:
        meta = await asyncio.to_thread(self.read_meta)
        if not rebuild and (missing := self.embedder_missing(meta)) is not None:
            raise KbEmbedderMissing(
                "the index has vectors but no embedding model was given",
                details={"layer": self.layer.value, "model_id": missing},
            )
        reasons = self.rebuild_reasons(meta) if meta is not None else []
        full = rebuild or bool(reasons) or meta is None
        if full:
            index_id = uuid.uuid4().hex
            meta = IndexMeta(
                layer=self.layer,
                fts_backend=FTS_PYTHON if self.fts_backend == "python" else FTS_LANCE,
                chunker=self.chunking.fingerprint(),
                embedder_model_id=self.embedder_model_id,
                embedder_dimensions=self._embedder_dims(),
                table=f"{self.base_name}_{index_id[:16]}",
                index_id=index_id,
            )
        assert meta is not None
        report = SyncReport(
            layer=self.layer,
            rebuilt=full and (rebuild or bool(reasons)),
            rebuild_reasons=list(reasons) if full else [],
            fts_backend=meta.fts_backend,
            embedder_model_id=meta.embedder_model_id,
        )

        by_rel = {s.relpath: s for s in sources}
        report.removed = sorted(rel for rel in meta.docs if rel not in by_rel)
        tier1, pdf_metadata = await asyncio.to_thread(self._pdf_readers)
        wanted = tier1_reader(tier1) if tier1 is not None else PDF_TEXT_VERSION
        # tier 1 wanted but unusable right now (circuit breaker open): keep what each PDF has
        tier1_down = tier1 is not None and not await asyncio.to_thread(tier1_available, tier1)
        todo: list[SourceFile] = []
        catch_up: list[str] = []  # unchanged files whose vectors are still missing
        reread_only: set[str] = set()  # unchanged PDFs queued only to be read by tier 1 (rule "a")
        for rel in sorted(by_rel):
            src = by_rel[rel]
            old = meta.docs.get(rel)
            if old is None:
                report.added.append(rel)
                todo.append(src)
            elif old.content_sha256 != src.content_sha256 or old.pack_id != src.pack_id:
                report.updated.append(rel)
                todo.append(src)
            elif old.error is None and old.media_type is MediaType.PDF and old.pdf_text != wanted:
                why = await self._pdf_reread(src, old, tier1, tier1_down=tier1_down)
                if why is not None:
                    report.updated.append(rel)
                    todo.append(src)
                    if why == "a":
                        reread_only.add(rel)
                else:
                    if not is_tier1_reader(old.pdf_text) and old.pdf_text != PDF_TEXT_VERSION:
                        meta.docs[rel] = old.model_copy(update={"pdf_text": PDF_TEXT_VERSION})
                    report.unchanged += 1
                    if old.vectors_pending and self.embedder is not None:
                        catch_up.append(rel)
            else:
                report.unchanged += 1
                if old.error is None and old.vectors_pending and self.embedder is not None:
                    catch_up.append(rel)

        # 0) the stored rows of the files whose vectors are missing (they are not read again); a file
        #    whose rows are incomplete (an interrupted write) is read again instead
        stored: dict[str, list[dict[str, Any]]] = {}
        if catch_up:
            stored = await asyncio.to_thread(self._stored_rows, meta, catch_up)
            for rel in list(catch_up):
                if len(stored.get(rel, ())) != meta.docs[rel].chunks:
                    catch_up.remove(rel)
                    stored.pop(rel, None)
                    report.unchanged -= 1
                    report.updated.append(rel)
                    todo.append(by_rel[rel])
            report.updated.sort()

        # 1) ingest + embed first: a failure here leaves the stored index untouched
        new_docs: dict[str, IndexedDoc] = {}
        rows: list[dict[str, Any]] = []
        chunks_all: list[Chunk] = []
        for src in todo:
            self._check_open()  # reading a file can take minutes (tier 1): stop between them
            if tier1_down and src.relpath in reread_only:
                # tier 1 became unusable during this sync: reading it with the built-in reader again
                # would change nothing (or downgrade an older tier-1 text); keep its entry
                report.updated.remove(src.relpath)
                report.unchanged += 1
                continue
            try:
                document, chunks = await self._unless_stopped(
                    asyncio.to_thread(
                        ingest_file,
                        src.path,
                        layer=self.layer,
                        relpath=src.relpath,
                        content_sha256=src.content_sha256,
                        pack_id=src.pack_id,
                        options=self.chunking,
                        tier1=tier1,
                        metadata=pdf_metadata,
                    )
                )
            except Exception as exc:  # one bad file must never abort the layer...
                self._check_open()  # ...but a stopped sync stops
                problem = _ingest_problem(self.layer, src.relpath, exc)
                log.warning("cannot index %s: %s", src.path, problem.message)
                report.failed[src.relpath] = problem
                new_docs[src.relpath] = IndexedDoc(
                    content_sha256=src.content_sha256,
                    pack_id=src.pack_id,
                    error=problem.message,
                    error_reason=str(problem.args.get("reason") or "error"),
                )
                continue
            new_docs[src.relpath] = IndexedDoc(
                content_sha256=src.content_sha256,
                pack_id=src.pack_id,
                media_type=document.media_type,
                title=document.title,
                chunks=len(chunks),
                undecodable=document.undecodable,
                pdf_text=(document.pdf_text or PDF_TEXT_VERSION) if document.media_type is MediaType.PDF else None,
                pdf_tier1_failed=document.pdf_tier1_failed,
                hidden=document.hidden,
            )
            if document.hidden is not None and document.hidden.blocking_pieces():
                problem = _hidden_text_problem(self.layer, src.relpath, document.hidden)
                log.warning("indexed %s without hidden text: %s", src.path, problem.message)
                report.hidden_text[src.relpath] = problem
            if (
                tier1 is not None
                and not tier1_down
                and document.media_type is MediaType.PDF
                and not tier1_available(tier1)
            ):
                tier1_down = True
                log.warning("the tier-1 PDF parser is unusable; the rest of this sync uses the built-in reader")
            if document.undecodable:
                problem = _partly_unreadable_problem(self.layer, src.relpath, document.undecodable)
                log.warning("indexed %s with text missing: %s", src.path, problem.message)
                report.partly_unreadable[src.relpath] = problem
            for chunk in chunks:
                chunks_all.append(chunk)
                rows.append(
                    {
                        "chunk_id": chunk.chunk_id,
                        "doc_id": chunk.doc_id,
                        "relpath": src.relpath,
                        "pack_id": src.pack_id or "",
                        "media_type": document.media_type.value,
                        "title": document.title,
                        "ordinal": chunk.ordinal,
                        "heading": json.dumps(chunk.heading_path, ensure_ascii=False),
                        "page_start": chunk.page_start,
                        "page_end": chunk.page_end,
                        "token_count": chunk.token_count,
                        "text": chunk.text,
                        "search_text": chunk.search_text,
                    }
                )
        # 1b) vectors: the new rows first, then only the stored rows that still lack theirs. Every
        #     successful batch is written, even when a later batch fails; the other rows keep their
        #     existing vectors and the affected files stay keyword-searchable until complete.
        embed_error: KbIndexError | None = None
        if self.embedder is not None and (rows or catch_up):
            missing_stored = {
                rel: [row for row in stored[rel] if row.get("vector") is None] for rel in catch_up
            }
            texts = [c.search_text for c in chunks_all]
            texts.extend(str(row.get("search_text") or "") for rel in catch_up for row in missing_stored[rel])
            vectors, embed_error = await self._embed_partial(texts, "document", strict_embed=strict_embed)
            missing: set[str] = set()
            for row, vec in zip(rows, vectors, strict=False):
                row["vector"] = vec
                if vec is None:
                    missing.add(str(row["relpath"]))
            for rel in missing:
                new_docs[rel] = new_docs[rel].model_copy(update={"vectors_pending": True})
            offset = len(rows)
            for rel in catch_up:
                old_rows = stored[rel]
                missing_rows = missing_stored[rel]
                got = vectors[offset : offset + len(missing_rows)]
                offset += len(missing_rows)
                for row, vec in zip(missing_rows, got, strict=True):
                    row["vector"] = vec
                if any(vec is not None for vec in got) or not missing_rows:
                    rows.extend(old_rows)
                    report.vectors_added.append(rel)
                    new_docs[rel] = meta.docs[rel].model_copy(
                        update={"vectors_pending": any(row.get("vector") is None for row in old_rows)}
                    )

        # 2) write (blocking LanceDB calls, off the event loop; the file lock is still held)
        changed = bool(report.removed or todo or full or report.vectors_added)
        await asyncio.to_thread(self._write_locked, meta, report, rows, new_docs, full=full, changed=changed)
        report.docs = sum(1 for d in meta.docs.values() if d.error is None)
        report.chunks = sum(d.chunks for d in meta.docs.values())
        report.vectors_pending = sorted(
            rel for rel, d in meta.docs.items() if d.error is None and d.vectors_pending
        )
        if embed_error is not None:
            report.embed_failed = _embed_failed_problem(
                self.layer, str(meta.embedder_model_id or ""), len(report.vectors_pending), embed_error
            )
            log.warning("%s", report.embed_failed.message)
        return report

    def _stored_rows(self, meta: IndexMeta, relpaths: list[str]) -> dict[str, list[dict[str, Any]]]:
        """The stored rows of ``relpaths`` (by ordinal), including vectors already paid for."""
        table = self._open_table(self._table_of(meta))
        if table is None:
            return {}
        columns = [f.name for f in self._schema(meta.embedder_dimensions)]
        out: dict[str, list[dict[str, Any]]] = {rel: [] for rel in relpaths}
        for start in range(0, len(relpaths), _DELETE_BATCH):
            batch = relpaths[start : start + _DELETE_BATCH]
            ids = ", ".join(_sql_str(f"{self.layer.value}:{rel}") for rel in batch)
            limit = sum(meta.docs[rel].chunks for rel in batch) + 1
            found = table.search().where(f"doc_id IN ({ids})").select(columns).limit(limit).to_list()
            for row in found:
                rel = row.get("relpath")
                if rel in out:
                    out[rel].append({c: row.get(c) for c in columns})
        for rows in out.values():
            rows.sort(key=lambda r: int(r.get("ordinal") or 0))
        return out

    def _write_locked(
        self,
        meta: IndexMeta,
        report: SyncReport,
        rows: list[dict[str, Any]],
        new_docs: dict[str, IndexedDoc],
        *,
        full: bool,
        changed: bool,
    ) -> None:
        """Apply a sync to storage; the meta file is written last (the commit point)."""
        import pyarrow as pa

        self._check_open()  # the last chance before writing, in the thread that writes
        name = self._table_of(meta)
        schema = self._schema(meta.embedder_dimensions)
        try:
            if full:
                # Build the new table next to the old one; the old index stays valid until the
                # meta file points at the new table.
                table = self._connect().create_table(name, schema=schema, mode="overwrite")
            else:
                table = self._open_table(name)
                if table is None:  # vanished since the check: rebuild next time
                    raise KbIndexError("the knowledge index table is missing", details={"table": name})
                # Every document about to be written is deleted first — added ones included — so a
                # replay after an interrupted sync never duplicates rows or keeps stale text. Rows that
                # only get a vector are updated in place instead: a failed write loses neither the
                # passages nor the vectors that were already paid for.
                if report.vectors_added:
                    docs = {f"{self.layer.value}:{rel}" for rel in report.vectors_added}
                    filled = [r for r in rows if r["doc_id"] in docs and r["vector"] is not None]
                    rows = [row for row in rows if row["doc_id"] not in docs]
                    if filled:
                        table.merge_insert("chunk_id").when_matched_update_all().execute(
                            pa.Table.from_pylist(filled, schema=schema)
                        )
                stale = [
                    f"{self.layer.value}:{rel}" for rel in (*report.removed, *report.updated, *report.added)
                ]
                for start in range(0, len(stale), _DELETE_BATCH):
                    batch = stale[start : start + _DELETE_BATCH]
                    table.delete(f"doc_id IN ({', '.join(_sql_str(d) for d in batch)})")
            if rows:
                table.add(pa.Table.from_pylist(rows, schema=schema))
            if changed and meta.fts_backend == FTS_LANCE:
                try:
                    self._create_fts_index(table)
                except Exception as exc:
                    if self.fts_backend == "lance":
                        raise
                    log.warning(
                        "LanceDB ICU full-text index unavailable (%s); using the Python BM25 fallback", exc
                    )
                    meta.fts_backend = FTS_PYTHON
                    report.fts_backend = FTS_PYTHON
            if changed:
                try:
                    table.optimize()
                except Exception as exc:  # compaction is an optimisation only
                    log.debug("LanceDB optimize() failed for %s: %s", name, exc)
            for rel in report.removed:
                meta.docs.pop(rel, None)
            meta.docs.update(new_docs)
            meta.updated_at = format_ts(utcnow()) if changed or meta.updated_at is None else meta.updated_at
            self._write_meta(meta)  # commit point
        except BaseException as exc:
            if full:
                self._drop_table(name)  # never leave a half-built table behind
            if isinstance(exc, KbIndexError) or not isinstance(exc, Exception):
                raise
            raise KbIndexError(
                f"could not update the knowledge index: {exc}", details={"table": name}
            ) from exc
        self._bm25_cache = None
        if full:
            self._drop_others(name)  # the old table (and orphans of interrupted builds)

    # --- search -------------------------------------------------------------------------------
    def _bm25_rows(self, table: Any, meta: IndexMeta) -> tuple[BM25Index, dict[str, dict[str, Any]]]:
        # Keyed on the build id + table name + version: a rebuild by another process creates a new
        # table (whose version counter restarts), so (name, version) alone could repeat.
        key = (meta.index_id or "", self._table_of(meta), int(table.version))
        with self._cache_lock:
            cached = self._bm25_cache
            if cached is not None and cached[0] == key:
                return cached[1], cached[2]
        data = table.to_arrow().select([*_COLUMNS, "search_text"]).to_pylist()
        rows = {r["chunk_id"]: r for r in data}
        index = BM25Index([(r["chunk_id"], r["search_text"] or "") for r in data])
        with self._cache_lock:
            self._bm25_cache = (key, index, rows)
        return index, rows

    def _fts_ranked(
        self, table: Any, meta: IndexMeta, query: str, n: int, filters: SearchFilters | None
    ) -> tuple[list[str], dict[str, dict[str, Any]]]:
        if meta.fts_backend == FTS_LANCE:
            try:
                q = table.search(query, query_type="fts", fts_columns="search_text")
                where = _where_clause(filters)
                if where:
                    q = q.where(where, prefilter=True)
                found = q.limit(n).select(_COLUMNS).to_list()
                return [r["chunk_id"] for r in found], {r["chunk_id"]: r for r in found}
            except Exception as exc:
                log.warning("LanceDB full-text search failed (%s); using the Python BM25 fallback", exc)
        index, rows = self._bm25_rows(table, meta)
        allowed = None
        if filters is not None and (
            filters.pack_ids is not None or filters.doc_ids is not None or filters.media_types is not None
        ):
            allowed = {cid for cid, r in rows.items() if _row_matches(r, filters)}
        ranked = index.search(query, n, allowed)
        return [cid for cid, _ in ranked], {cid: rows[cid] for cid, _ in ranked}

    def _keyword_search(
        self, query: str, n: int, filters: SearchFilters | None
    ) -> tuple[Any, IndexMeta, list[str], dict[str, dict[str, Any]]] | None:
        """Blocking part of :meth:`search` (runs in a worker thread). Retries once when a concurrent
        rebuild switched tables between reading the metadata and opening the table."""
        for attempt in range(2):
            meta = self.read_meta()
            if meta is None:
                return None
            name = self._table_of(meta)
            table = self._open_table(name)
            try:
                if table is None:
                    raise FileNotFoundError(name)
                ids, rows = self._fts_ranked(table, meta, query, n, filters)
                return table, meta, ids, rows
            except Exception:
                latest = self.read_meta()
                if attempt == 0 and latest is not None and self._table_of(latest) != name:
                    continue  # the index was rebuilt meanwhile: use the new table
                if table is None:
                    return None
                raise
        return None  # pragma: no cover

    def _vector_search(
        self, table: Any, vec: list[float], n: int, filters: SearchFilters | None
    ) -> list[dict[str, Any]]:
        q = table.search(vec, vector_column_name="vector").distance_type("cosine")
        where = _where_clause(filters)
        if where:
            q = q.where(where, prefilter=True)
        return q.limit(n).select(_COLUMNS).to_list()

    async def search(self, query: str, k: int = 8, filters: SearchFilters | None = None) -> list[Hit]:
        """Hybrid search in this layer; ``Hit.score`` is the RRF score (see module docstring).
        LanceDB / BM25 work runs in a worker thread, never on the event loop."""
        if k <= 0 or not query.strip():
            return []
        if filters is not None:
            if filters.is_empty_match():
                return []
            if filters.layers is not None and self.layer not in filters.layers:
                return []
        n = max(3 * k, 24)
        found_kw = await asyncio.to_thread(self._keyword_search, query, n, filters)
        if found_kw is None:
            return []
        table, meta, fts_ids, fts_rows = found_kw
        ranked: list[tuple[str, list[str]]] = [("bm25", fts_ids)]
        rows: dict[str, dict[str, Any]] = dict(fts_rows)
        if (
            self.embedder is not None
            and meta.embedder_model_id == self.embedder.model_id
            and meta.embedder_dimensions == self._embedder_dims()
            and time.monotonic() >= self._embed_down_until  # it just failed: BM25 only for a while
        ):
            try:
                vec = (await self._embed([query], "query"))[0]
                found = await asyncio.to_thread(self._vector_search, table, vec, n, filters)
            except Exception as exc:
                if isinstance(exc, BudgetExceeded) and in_durable_job():
                    raise
                log.warning("vector search unavailable for %s (%s); using BM25 only", self.layer.value, exc)
                if isinstance(exc, KbIndexError):
                    self._embed_down_until = time.monotonic() + EMBED_COOLDOWN_S
                found = []
            else:
                ranked.append(("vector", [r["chunk_id"] for r in found]))
            for r in found:
                rows.setdefault(r["chunk_id"], r)
        hits = []
        for chunk_id, score, rankers in rrf_fuse(ranked)[:k]:
            hits.append(self._hit(rows[chunk_id], score, rankers))
        return hits

    def _grep_rows(self) -> list[dict[str, Any]]:
        """Every indexed row (cached with the BM25 rows); [] without an index."""
        for attempt in range(2):
            meta = self.read_meta()
            if meta is None:
                return []
            table = self._open_table(self._table_of(meta))
            if table is None:
                return []
            try:
                _, rows = self._bm25_rows(table, meta)
                return list(rows.values())
            except Exception:
                latest = self.read_meta()
                if attempt == 0 and latest is not None and self._table_of(latest) != self._table_of(meta):
                    continue
                raise
        return []  # pragma: no cover

    async def grep(
        self,
        text: str,
        *,
        case_sensitive: bool = False,
        limit: int = 20,
        filters: SearchFilters | None = None,
    ) -> list[Hit]:
        """Passages containing ``text`` literally (whitespace runs match any whitespace; no regular
        expressions), in document order. ``Hit.text`` is a snippet around the first match;
        ``matched_by`` is ``["exact"]``. Searches the indexed text, so hidden PDF text never matches."""
        needle = " ".join(text.split())
        if limit <= 0 or not needle:
            return []
        if filters is not None and (
            filters.is_empty_match() or (filters.layers is not None and self.layer not in filters.layers)
        ):
            return []
        rows = await asyncio.to_thread(self._grep_rows)
        pattern = re.compile(
            r"\s+".join(re.escape(part) for part in needle.split(" ")), 0 if case_sensitive else re.IGNORECASE
        )
        found: list[tuple[tuple[str, int], Hit]] = []
        for row in rows:
            if not _row_matches(row, filters):
                continue
            body = row.get("text") or ""
            match = pattern.search(body)
            if match is None:
                continue
            start, end = max(0, match.start() - GREP_CONTEXT), min(len(body), match.end() + GREP_CONTEXT)
            snippet = ("…" if start else "") + body[start:end] + ("…" if end < len(body) else "")
            hit = self._hit({**row, "text": snippet}, 1.0, ["exact"])
            found.append(((str(row.get("relpath") or ""), int(row.get("ordinal") or 0)), hit))
        found.sort(key=lambda item: item[0])
        return [hit for _, hit in found[:limit]]

    def _hit(self, row: dict[str, Any], score: float, rankers: list[str]) -> Hit:
        try:
            heading = json.loads(row.get("heading") or "[]")
        except ValueError:
            heading = []
        media = row.get("media_type")
        return Hit(
            doc_id=row["doc_id"],
            chunk_id=row["chunk_id"],
            text=row.get("text") or "",
            score=score,
            source_path=str(self.root / row["relpath"]),
            layer=self.layer,
            pack_id=row.get("pack_id") or None,
            title=row.get("title") or "",
            heading_path=heading if isinstance(heading, list) else [],
            page_start=row.get("page_start"),
            page_end=row.get("page_end"),
            media_type=MediaType(media) if media in MediaType._value2member_map_ else None,
            matched_by=rankers,
        )


def _page_ranges(pages: list[int]) -> str:
    """``[1, 2, 3, 7]`` → ``"1–3, 7"``."""
    runs: list[list[int]] = []
    for page in sorted(set(pages)):
        if runs and page == runs[-1][1] + 1:
            runs[-1][1] = page
        else:
            runs.append([page, page])
    return ", ".join(str(a) if a == b else f"{a}–{b}" for a, b in runs)


def _partly_unreadable_problem(layer: KbLayer, relpath: str, fonts: list[UndecodableFont]) -> KbProblem:
    """An indexed PDF with glyphs that could not be decoded, as a localizable problem."""
    glyphs = sum(f.glyphs for f in fonts)
    pages = _page_ranges([p for f in fonts for p in f.pages]) or "-"
    names = ", ".join(sorted({f.font for f in fonts}))
    message = f"the text of {glyphs} glyph(s) on page(s) {pages} could not be decoded (fonts: {names})"
    return KbProblem(
        code=KbProblemCode.PARTLY_UNREADABLE,
        layer=layer,
        path=relpath,
        args={"glyphs": glyphs, "pages": pages, "fonts": names},
        message=message[:500],
    )


def _embed_failed_problem(layer: KbLayer, model_id: str, count: int, exc: KbIndexError) -> KbProblem:
    """``embed_failed``: never the exception text (it may hold an endpoint or a key), only its type."""
    cause = str(exc.details.get("error") or exc.message)
    args: dict[str, Any] = {"model_id": model_id, "count": count}
    reason = exc.details.get("reason")
    if reason in ("budget_exceeded", "price_unknown"):
        args["reason"] = reason
    return KbProblem(
        code=KbProblemCode.EMBED_FAILED,
        layer=layer,
        args=args,
        message=(
            f"the embedding model {model_id} failed ({cause}); {count} file(s) of the {layer.value} layer "
            "are searchable by keywords only until it answers again"
        ),
    )


def _hidden_text_problem(layer: KbLayer, relpath: str, hidden: HiddenTextSummary) -> KbProblem:
    """A PDF indexed without text a reader cannot see, as a localizable problem (counts only: the
    hidden text itself is never repeated)."""
    pieces = hidden.blocking_pieces()
    pages = _page_ranges(hidden.pages) or "-"
    reasons = hidden.blocking_reasons()
    message = f"{pieces} piece(s) of hidden text removed on page(s) {pages} ({', '.join(reasons)})"
    return KbProblem(
        code=KbProblemCode.HIDDEN_TEXT_REMOVED,
        layer=layer,
        path=relpath,
        args={"pieces": pieces, "pages": pages, "reasons": reasons},
        message=message[:500],
    )


def _ingest_problem(layer: KbLayer, relpath: str, exc: Exception) -> KbProblem:
    """A failed ingestion as a localizable problem (English text for logs)."""
    details = getattr(exc, "details", None)
    reason = details.get("reason") if isinstance(details, dict) else None
    if reason not in INGEST_REASONS:
        reason = "io_error" if isinstance(exc, OSError) else "error"
    message = getattr(exc, "message", None) or f"{type(exc).__name__}: {exc}"
    code = KbProblemCode.UNREADABLE if reason == "io_error" else KbProblemCode.INGEST_FAILED
    return KbProblem(
        code=code, layer=layer, path=relpath, args={"reason": reason}, message=str(message)[:500]
    )
