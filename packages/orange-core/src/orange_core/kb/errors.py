"""Knowledge-base errors (stable codes; messages in ``content/locales/<loc>/errors.kb.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, OrangeError, ValidationFailed

__all__ = [
    "KbEmbedderMissing",
    "KbError",
    "KbFileExists",
    "KbIndexError",
    "KbIngestError",
    "KbNoWorkspace",
    "KbPackExists",
    "KbPackInvalid",
    "KbUnsupportedFile",
]


class KbError(OrangeError):
    code = "kb.error"


class KbPackInvalid(ValidationFailed):
    """``kbpack.toml`` is missing, unreadable or does not validate."""

    code = "kb.pack_invalid"


class KbPackExists(ConflictError):
    """A pack with the same id is already installed in the target layer (pass ``replace=True``)."""

    code = "kb.pack_exists"


class KbFileExists(ConflictError):
    """A different file with the same name already exists in the target layer (pass ``overwrite=True``)."""

    code = "kb.file_exists"


class KbUnsupportedFile(ValidationFailed):
    """Only Markdown, plain text and PDF files can be added to the knowledge base."""

    code = "kb.unsupported_file"


class KbNoWorkspace(ValidationFailed):
    """The project layer was requested but the knowledge base has no workspace."""

    code = "kb.no_workspace"


class KbIndexError(KbError):
    """The index could not be updated (embedder returned malformed vectors, storage failure)."""

    code = "kb.index_failed"
    http_status = 500


class KbEmbedderMissing(KbIndexError):
    """The index holds vectors of an embedding model but none was supplied. Updating it would drop
    every vector (and re-embedding later costs time and money), so nothing is changed: pass the
    embedder, or rebuild explicitly to go keyword-only (``details={"layer", "model_id"}``)."""

    code = "kb.embedder_missing"
    http_status = 409


class KbIngestError(KbError):
    """A source file could not be read (corrupt or encrypted PDF, undecodable text)."""

    code = "kb.ingest_failed"
    http_status = 422
