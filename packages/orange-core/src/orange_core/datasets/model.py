"""Datasets as Orange registers them (plan §5.10 "数据集登记", §5.1 ``data/``)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

__all__ = [
    "DATASET_PREFIX",
    "UNKNOWN_LICENSES",
    "Dataset",
    "DatasetKind",
    "DatasetMeta",
    "license_known",
]

DATASET_PREFIX = "D"
DatasetKind = Literal["raw", "processed"]
#: Licence values that say nothing (case-insensitive): the dataset shows "licence unknown".
UNKNOWN_LICENSES = frozenset({"", "unknown", "noassertion", "none", "?", "n/a", "未知"})

NAME_MAX = 200
SOURCE_MAX = 2_000
LICENSE_MAX = 200
VERSION_MAX = 100
DESCRIPTION_MAX = 20_000
CITATION_MAX = 500


def license_known(value: str | None) -> bool:
    return (value or "").strip().casefold() not in UNKNOWN_LICENSES


def _clean(value: Any) -> Any:
    if isinstance(value, str):
        text = value.replace("\r\n", "\n").replace("\r", "\n")
        return "".join(ch for ch in text if ch in "\n\t" or ord(ch) >= 32).strip()
    return value


class DatasetMeta(BaseModel):
    """What the user says about a dataset (import, registration, edits). Empty strings mean "not given"."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=NAME_MAX)
    source: str = Field(default="", max_length=SOURCE_MAX)
    """Where the data come from: a URL, a DOI, "lab instrument …" (Orange never fetches it)."""
    license: str = Field(default="", max_length=LICENSE_MAX)
    """An SPDX id (``CC-BY-4.0``) or free text; empty / ``unknown`` = not known."""
    version: str = Field(default="", max_length=VERSION_MAX)
    description: str = Field(default="", max_length=DESCRIPTION_MAX)
    citation: str = Field(default="", max_length=CITATION_MAX)
    """A DOI or a citekey of the paper that describes the data."""

    @field_validator("name", "source", "license", "version", "description", "citation", mode="before")
    @classmethod
    def _strip(cls, value: Any) -> Any:
        value = _clean(value)
        return "" if value is None else value

    @field_validator("name", "license", "version", "citation")
    @classmethod
    def _one_line(cls, value: str) -> str:
        return " ".join(value.split())


class Dataset(BaseModel):
    """One registered dataset (``data/raw/<slug>`` or ``data/processed/<slug>``)."""

    model_config = ConfigDict(frozen=True)

    id: str
    """Display id, ``D0001``."""
    name: str
    slug: str
    kind: DatasetKind = "raw"
    path: str
    """Workspace-relative POSIX path (a folder, or a single file registered in place)."""
    source: str = ""
    license: str = ""
    version: str = ""
    description: str = ""
    citation: str = ""
    files: int = 0
    bytes: int = 0
    sha256: str = ""
    """Fingerprint: SHA-256 over the sorted ``(path, size, SHA-256)`` of the dataset's files."""
    imported: bool = False
    """Copied in by Orange (``orange data import``) rather than registered in place."""
    original_name: str | None = None
    """Name of the imported file or folder (never its full path)."""
    created_at: datetime | None = None
    updated_at: datetime | None = None
    revision: int = 0
    updated_seq: int = 0

    @property
    def license_known(self) -> bool:
        return license_known(self.license)

    def as_json(self) -> dict[str, Any]:
        data = self.model_dump(mode="json")
        data["license_known"] = self.license_known
        return data
