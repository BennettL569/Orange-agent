"""Knowledge-base value types (plan §5.8 "知识库包负责'是什么'", §D8).

* :class:`KnowledgePack` — the ``kbpack.toml`` manifest of a knowledge pack::

      schema_version = 1
      id = "fem-basics"                       # [a-z0-9][a-z0-9._-]{0,63}; the pack's folder name
      name = "Finite element basics"
      version = "1.2.0"
      license = "CC-BY-4.0"
      source = "https://example.org/fem"      # where the material comes from (URL or free text)
      embedding_model = "local:qwen3-embedding-0.6b"   # optional: model the author tested with

      [description]
      en = "Lecture notes on FEM."
      zh = "有限元方法讲义。"

* :class:`Document`, :class:`Chunk` — what ingestion produces (:mod:`orange_core.kb.ingest`).
* :class:`Hit` — one search result (:mod:`orange_core.kb.retriever`, :mod:`orange_core.kb.service`).
* :class:`KbProblem` — a non-fatal problem found while scanning / indexing, with a stable code
  (:class:`KbProblemCode`) localized as ``kb.problem.<code>``.

Layers (plan §5.8): ``builtin`` (L0, shipped with Orange, read-only), ``user`` (L2,
``~/.orange/knowledge``), ``project`` (L3, ``<workspace>/knowledge``) and ``session`` (L4: files attached
to one chat conversation, kept under the workspace cache and dropped when the session ends,
:mod:`orange_core.kb.session`). L1 (organisation) is planned for M3. Enum values are stable English keys.
"""

from __future__ import annotations

import re
import tomllib
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.kb.errors import KbPackInvalid
from orange_core.pdftext.fonts import UndecodableFont

__all__ = [
    "BUILTIN_MANIFEST_FILE",
    "INGEST_REASONS",
    "KB_LAYERS_NEAREST_FIRST",
    "MANIFEST_FILE",
    "PACK_ID_RE",
    "PACK_SCHEMA_VERSION",
    "BilingualText",
    "Chunk",
    "Document",
    "HiddenTextSummary",
    "Hit",
    "KbLayer",
    "KbProblem",
    "KbProblemCode",
    "KbScope",
    "KnowledgePack",
    "MediaType",
    "PackInfo",
    "load_manifest",
]

MANIFEST_FILE = "kbpack.toml"
PACK_SCHEMA_VERSION = 1
#: Use with ``fullmatch`` (``$`` would also accept a trailing newline).
PACK_ID_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")
#: ``content/kb/SHA256SUMS.json``: ``{"files": {relpath: sha256}}`` of the builtin (L0) knowledge files.
BUILTIN_MANIFEST_FILE = "SHA256SUMS.json"


class KbLayer(StrEnum):
    """Where a knowledge source lives. Nearest (``project``) wins ties in ranking."""

    BUILTIN = "builtin"  # L0
    USER = "user"  # L2
    PROJECT = "project"  # L3
    SESSION = "session"  # L4: files attached to one chat conversation (temporary)
    REFERENCES = "references"
    """The project's reference full texts: ``references/parsed/`` (third-party papers fetched by
    ``orange ref fetch``; read-only, indexed like the project layer; ``docs/dev/REFERENCES.md``)."""


#: Layers ordered from nearest to farthest (search boost order).
KB_LAYERS_NEAREST_FIRST: tuple[KbLayer, ...] = (
    KbLayer.SESSION,
    KbLayer.PROJECT,
    KbLayer.REFERENCES,
    KbLayer.USER,
    KbLayer.BUILTIN,
)


class KbScope(StrEnum):
    """Writable layers (``add_pack`` / ``add_files`` targets)."""

    USER = "user"
    PROJECT = "project"

    @property
    def layer(self) -> KbLayer:
        return KbLayer(self.value)


class MediaType(StrEnum):
    MARKDOWN = "md"
    TEXT = "txt"
    PDF = "pdf"


class BilingualText(BaseModel):
    """A short text in English and Chinese (either may be empty)."""

    model_config = ConfigDict(extra="allow")

    en: str = ""
    zh: str = ""

    def get(self, locale: str | None = None) -> str:
        """Text for ``locale`` (``zh*`` → Chinese), falling back to the other language."""
        if locale and locale.lower().startswith("zh"):
            return self.zh or self.en
        return self.en or self.zh


class KnowledgePack(BaseModel):
    """``kbpack.toml`` manifest. Unknown keys are kept (forward compatibility, plan §5.19)."""

    model_config = ConfigDict(extra="allow")

    schema_version: int = PACK_SCHEMA_VERSION
    id: str = Field(json_schema_extra={"pattern": r"^[a-z0-9][a-z0-9._-]{0,63}$"})
    name: str
    version: str
    description: BilingualText = Field(default_factory=BilingualText)
    license: str = ""
    source: str = ""
    embedding_model: str | None = None

    @field_validator("id")
    @classmethod
    def _valid_id(cls, value: str) -> str:
        if not PACK_ID_RE.fullmatch(value):
            raise ValueError(
                "pack id must be 1-64 lower-case letters, digits, '.', '_' or '-', starting with a letter or digit"
            )
        return value

    @field_validator("name", "version")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("must not be empty")
        return value

    @field_validator("description", mode="before")
    @classmethod
    def _description(cls, value: Any) -> Any:
        if isinstance(value, str):  # a single string is accepted as the English text
            return {"en": value}
        return value


def load_manifest(path: Path) -> KnowledgePack:
    """Read and validate a ``kbpack.toml`` (``path`` may be the file or the pack directory).

    Raises :class:`~orange_core.kb.errors.KbPackInvalid` with ``details={"path", "errors"}``.
    """
    file = path / MANIFEST_FILE if path.is_dir() else path
    try:
        raw = tomllib.loads(file.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise KbPackInvalid(f"{file} does not exist", details={"path": str(file)}) from exc
    except (tomllib.TOMLDecodeError, UnicodeDecodeError, OSError) as exc:
        raise KbPackInvalid(f"{file}: {exc}", details={"path": str(file)}) from exc
    try:
        manifest = KnowledgePack.model_validate(raw)
    except ValidationError as exc:
        errors = [{"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]} for err in exc.errors()]
        raise KbPackInvalid(
            f"{file}: invalid manifest", details={"path": str(file), "errors": errors}
        ) from exc
    if manifest.schema_version > PACK_SCHEMA_VERSION:
        raise KbPackInvalid(
            f"{file}: schema_version {manifest.schema_version} is newer than this Orange supports",
            details={"path": str(file), "schema_version": manifest.schema_version},
        )
    return manifest


class PackInfo(BaseModel):
    """A knowledge pack found in a layer (``KnowledgeBase.list_packs``)."""

    manifest: KnowledgePack
    layer: KbLayer
    path: Path
    """Absolute path of the pack directory."""
    relpath: str
    """Pack directory relative to the layer root (posix)."""
    files: int = 0
    """Number of indexable files (md / txt / pdf) in the pack."""
    content_sha256: str | None = None
    """Tree hash of the pack's files (computed for ``kb.lock.json``; ``None`` when not computed)."""

    @property
    def id(self) -> str:
        return self.manifest.id

    @property
    def version(self) -> str:
        return self.manifest.version


class HiddenTextSummary(BaseModel):
    """What the visible-text extraction of a PDF left out (plan §5.17 item 7), without the hidden text
    itself: :class:`~orange_core.pdftext.visible.HiddenTextReport` minus its samples."""

    pieces: dict[str, int] = Field(default_factory=dict)
    """Reason → pieces of shown text with hidden glyphs (reasons of
    :data:`~orange_core.pdftext.visible.HIDDEN_REASONS`)."""
    glyphs: dict[str, int] = Field(default_factory=dict)
    """Reason → glyphs removed."""
    characters: dict[str, int] = Field(default_factory=dict)
    """Kind → invisible characters removed (``format``, ``control`` …)."""
    pages: list[int] = Field(default_factory=list)
    """1-based pages with hidden text."""

    def blocking_pieces(self) -> int:
        """Pieces hidden for a reason that can be a sign of hiding on purpose (figure trims excluded)."""
        from orange_core.pdftext.visible import blocking_pieces

        return blocking_pieces(self.pieces)

    def blocking_reasons(self) -> list[str]:
        from orange_core.pdftext.visible import FIGURE_REASONS

        return sorted(r for r, n in self.pieces.items() if n and r not in FIGURE_REASONS)


class Document(BaseModel):
    """One source file after loading (text extracted, hidden control characters removed; PDFs: only
    the visible text, :func:`orange_core.kb.ingest.read_pdf`)."""

    doc_id: str
    """``<layer>:<relpath>`` — stable while the file stays at the same place."""
    layer: KbLayer
    relpath: str
    """Path relative to the layer root (posix)."""
    pack_id: str | None = None
    media_type: MediaType
    title: str = ""
    content_sha256: str
    pages: int | None = None
    """PDF page count (``None`` for text formats)."""
    text: str = ""
    """Full extracted text (pages joined with form feeds for PDFs). Not stored in the index."""
    undecodable: list[UndecodableFont] = Field(default_factory=list)
    """PDF fonts whose glyphs could not be decoded, with their pages (U+FFFD stands there in ``text``
    and in the chunks): the text of the source is incomplete (:func:`orange_core.kb.ingest.read_pdf`)."""
    hidden: HiddenTextSummary | None = None
    """PDFs: what was removed because a reader cannot see it (``None``: nothing, or not a PDF). Applies to
    the tier-1 parser's text too (:func:`orange_core.kb.ingest.read_pdf`, "Hidden text")."""
    pdf_text: str | None = None
    """PDFs: the reader that produced ``text`` — :data:`~orange_core.kb.ingest.PDF_TEXT_VERSION` (built-in
    visible-text reader) or a tier-1 parser id such as ``mineru-4.2.3`` (``None`` for text formats)."""
    pdf_tier1_failed: str | None = None
    """PDFs: the tier-1 parser and installation (``attempt_id``) whose text is not used for this file — it
    could not read it, or the file has hidden text on every page tier 1 would give (the built-in reader's
    text is used instead; ``None`` also when tier 1 itself was unusable)."""


class Chunk(BaseModel):
    """A retrievable passage of a :class:`Document`."""

    chunk_id: str
    """``<doc_id>#<ordinal:04d>``."""
    doc_id: str
    ordinal: int
    text: str
    heading_path: list[str] = Field(default_factory=list)
    """Markdown headings enclosing the chunk, outermost first."""
    page_start: int | None = None
    """1-based PDF page where the chunk starts (``None`` for text formats)."""
    page_end: int | None = None
    token_count: int = 0
    """Approximate token count (:func:`orange_core.kb.ingest.count_tokens`)."""

    @property
    def search_text(self) -> str:
        """What is indexed: the heading path (context) followed by the chunk text."""
        if self.heading_path:
            return " > ".join(self.heading_path) + "\n" + self.text
        return self.text


class Hit(BaseModel):
    """One search result. ``score`` is a reciprocal-rank-fusion score (higher is better), boosted by
    layer proximity when it comes from :class:`~orange_core.kb.service.KnowledgeBase`."""

    doc_id: str
    chunk_id: str
    text: str
    score: float
    source_path: str
    """Absolute path of the source file (resolved against the layer root at search time)."""
    layer: KbLayer
    pack_id: str | None = None
    title: str = ""
    heading_path: list[str] = Field(default_factory=list)
    page_start: int | None = None
    page_end: int | None = None
    media_type: MediaType | None = None
    matched_by: list[str] = Field(default_factory=list)
    """Which rankers returned the chunk: ``"bm25"`` and/or ``"vector"``, plus ``"rerank"`` when the
    reranker ordered it."""
    rerank_score: float | None = None
    """The reranker's relevance score (``None`` without a reranker)."""


class KbProblemCode(StrEnum):
    """Stable codes of :class:`KbProblem` (localized as ``kb.problem.<code>``)."""

    PACK_INVALID = "pack_invalid"  # a kbpack.toml that does not validate (its files count as loose)
    TOO_LARGE = "too_large"  # a source file over the size limit (not indexed)
    UNREADABLE = "unreadable"  # a source / pack file that cannot be read (I/O error)
    INGEST_FAILED = "ingest_failed"  # the file was read but could not be parsed (args: reason)
    # a PDF was indexed, but the text of some glyphs could not be decoded (args: glyphs, pages, fonts)
    PARTLY_UNREADABLE = "partly_unreadable"
    EMBEDDER_MISSING = "embedder_missing"  # index has vectors but no embedder given (args: model_id)
    LOCK_FAILED = "lock_failed"  # kb.lock.json could not be written
    BUILTIN_TAMPERED = "builtin_tampered"  # an L0 file differs from content/kb/SHA256SUMS.json
    BUILTIN_UNVERIFIED = "builtin_unverified"  # an L0 file not covered by the manifest
    # a PDF was indexed without text a reader cannot see (args: pieces, pages, reasons)
    HIDDEN_TEXT_REMOVED = "hidden_text_removed"
    # the embedding model failed: files with missing vectors, keyword-only for now (args: model_id, count)
    EMBED_FAILED = "embed_failed"


class KbProblem(BaseModel):
    """A non-fatal problem reported by :meth:`~orange_core.kb.service.KnowledgeBase.refresh` /
    :meth:`~orange_core.kb.retriever.LanceRetriever.sync`. ``message`` is English for logs; show
    :meth:`localized` to users."""

    code: KbProblemCode
    layer: KbLayer | None = None
    path: str | None = None
    """Path relative to the layer root (posix), when the problem concerns one file or pack."""
    args: dict[str, Any] = Field(default_factory=dict)
    """Code-specific values: ``reason`` (ingest_failed: a ``kb.ingest.reason.<reason>`` key),
    ``max_bytes`` (too_large), ``model_id`` (embedder_missing, embed_failed), ``count`` (embed_failed:
    files with missing vectors), ``reason`` (embed_failed: price_unknown / budget_exceeded),
    ``glyphs`` / ``pages`` / ``fonts``
    (partly_unreadable: the count, the 1-based pages as ``1–3, 7``, the font names)."""
    message: str = ""

    def __str__(self) -> str:
        where = ":".join(x for x in (self.layer.value if self.layer else None, self.path) if x)
        return f"{where}: {self.message or self.code.value}" if where else (self.message or self.code.value)

    def localized(self, locale: str | None = None) -> str:
        """User-facing message (``kb.problem.<code>``)."""
        from orange_core.i18n import t

        args: dict[str, Any] = {k: v for k, v in self.args.items() if k not in ("layer", "path")}
        if self.code is KbProblemCode.INGEST_FAILED:
            reason = str(self.args.get("reason") or "error")
            if reason not in INGEST_REASONS:
                reason = "error"
            args["reason"] = t(f"kb.ingest.reason.{reason}", locale)
        elif self.code is KbProblemCode.HIDDEN_TEXT_REMOVED:
            reasons = self.args.get("reasons") or []
            if isinstance(reasons, str):
                reasons = [reasons]
            sep = "、" if locale and locale.lower().startswith("zh") else ", "
            args["reasons"] = sep.join(t(f"kb.hidden_reason.{r}", locale) for r in reasons)
        layer = t(f"kb.layer.{self.layer.value}", locale) if self.layer is not None else ""
        code = self.code.value
        if self.code is KbProblemCode.EMBED_FAILED and self.args.get("reason") in (
            "budget_exceeded",
            "price_unknown",
        ):
            code = f"{code}_{self.args['reason']}"
        return t(f"kb.problem.{code}", locale, layer=layer, path=self.path or "", **args)


#: Stable ``reason`` values of ingest failures (``KbIngestError.details["reason"]``), localized as
#: ``kb.ingest.reason.<reason>``.
INGEST_REASONS = frozenset(
    {
        "encrypted",
        "invalid_pdf",
        "not_utf8",
        "io_error",
        "unsupported",
        "too_large",
        "too_many_pages",
        "error",
    }
)
