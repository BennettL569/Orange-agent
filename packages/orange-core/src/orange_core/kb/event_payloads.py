"""Payload models of the ``kb.*`` events.

Registered when :mod:`orange_core.kb.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload

__all__ = ["KbFilesAddedData", "KbIndexedData", "KbPackAddedData"]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class KbPackAddedData(BaseModel):
    """``data`` of ``kb.pack_added``."""

    model_config = _CONFIG

    pack_id: str
    layer: str
    """``user`` / ``project``."""
    name: str = ""
    version: str = ""
    path: str = ""
    """Pack folder relative to the layer root."""
    content_sha256: str | None = None
    license: str = ""
    source: str = ""
    replaced: bool = False
    """True when an existing pack was upgraded."""


class KbFilesAddedData(BaseModel):
    """``data`` of ``kb.files_added``."""

    model_config = _CONFIG

    layer: str
    files: list[str] = Field(default_factory=list)
    """Relative paths added."""
    count: int


class KbIndexedData(BaseModel):
    """``data`` of ``kb.indexed`` (only written when an index actually changed)."""

    model_config = _CONFIG

    layer: str
    added: int = 0
    updated: int = 0
    removed: int = 0
    unchanged: int = 0
    failed: int = 0
    docs: int = 0
    chunks: int = 0
    rebuilt: bool = False
    rebuild_reasons: list[str] = Field(default_factory=list)
    fts_backend: str | None = None
    embedder_model_id: str | None = None
    vectors_added: int = 0
    vectors_pending: int = 0


def register_payloads() -> None:
    from orange_core.kb import events as ev

    register_payload(ev.KB_PACK_ADDED, KbPackAddedData)
    register_payload(ev.KB_FILES_ADDED, KbFilesAddedData)
    register_payload(ev.KB_INDEXED, KbIndexedData)
