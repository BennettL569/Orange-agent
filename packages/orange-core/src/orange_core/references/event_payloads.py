"""Payload models of the ``reference.*`` events (the reference library timeline).

Registered when :mod:`orange_core.references.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload

__all__ = [
    "ReferenceAddedData",
    "ReferenceConfirmedData",
    "ReferenceFulltextFetchedData",
    "ReferenceImportedData",
    "ReferenceRemovedData",
    "ReferenceRetractionsCheckedData",
    "ReferenceVerifiedData",
]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class ReferenceAddedData(BaseModel):
    """``data`` of ``reference.added``."""

    model_config = _CONFIG

    citekey: str
    key: str | None = None
    """Canonical work key."""
    verified: bool = False
    method: str | None = None
    """Verification method."""
    origin: str | None = None
    """``identifier`` / ``title`` / ``point`` / ``manual``."""
    points: list[str] | None = None
    """Point ids, only when added from points."""


class ReferenceConfirmedData(BaseModel):
    """``data`` of ``reference.confirmed``."""

    model_config = _CONFIG

    citekey: str
    key: str | None = None
    note: str = ""


class ReferenceRemovedData(BaseModel):
    """``data`` of ``reference.removed``."""

    model_config = _CONFIG

    citekey: str
    key: str | None = None


class ReferenceRetractionsCheckedData(BaseModel):
    """``data`` of ``reference.retractions_checked``."""

    model_config = _CONFIG

    checked: int = 0
    newly_retracted: list[str] = Field(default_factory=list)
    unretracted: list[str] = Field(default_factory=list)
    unknown: int = 0
    errors: int = 0


class ReferenceFulltextFetchedData(BaseModel):
    """``data`` of ``reference.fulltext_fetched``."""

    model_config = _CONFIG

    citekey: str
    key: str | None = None
    origin: str | None = None
    """``arxiv_source`` / ``arxiv_pdf`` / ``oa_pdf``."""
    chars: int | None = None
    pages: int | None = None
    hidden_removed: dict[str, int] = Field(default_factory=dict)


class ReferenceImportedData(BaseModel):
    """``data`` of ``reference.imported``."""

    model_config = _CONFIG

    format: str = ""
    sha256: str = ""
    total: int = 0
    citekeys: list[str] = Field(default_factory=list)
    duplicates: int = 0
    invalid: int = 0


class ReferenceVerifiedData(BaseModel):
    """``data`` of ``reference.verified``."""

    model_config = _CONFIG

    verified: list[str] = Field(default_factory=list)
    not_verified: list[str] = Field(default_factory=list)
    not_checked: int = 0


def register_payloads() -> None:
    from orange_core.references import events as ev

    register_payload(ev.REFERENCE_ADDED, ReferenceAddedData)
    register_payload(ev.REFERENCE_CONFIRMED, ReferenceConfirmedData)
    register_payload(ev.REFERENCE_REMOVED, ReferenceRemovedData)
    register_payload(ev.REFERENCE_RETRACTIONS_CHECKED, ReferenceRetractionsCheckedData)
    register_payload(ev.REFERENCE_FULLTEXT_FETCHED, ReferenceFulltextFetchedData)
    register_payload(ev.REFERENCE_IMPORTED, ReferenceImportedData)
    register_payload(ev.REFERENCE_VERIFIED, ReferenceVerifiedData)
