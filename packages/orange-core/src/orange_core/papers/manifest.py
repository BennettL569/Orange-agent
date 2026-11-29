"""``manifest.json`` of a writing package (format ``orange-writing-pack``, version :data:`PACK_VERSION`).

The manifest is the stable contract the M1b writing pipeline reads. Rules for changes (plan §5.19):
adding an optional field keeps ``version``; renaming, removing or changing the meaning of a field or
of a file in the package raises it. ``schemas/papers/writing-pack-manifest.schema.json`` is generated
from :class:`PackManifest` (``scripts/export_schemas.py``).

``created_at`` is the only time stamp in the package: every other file is a function of the
workspace state (same points, revisions, library, runs and profile give byte-identical files), and
``files`` lists the SHA-256 of each of them.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

__all__ = [
    "PACK_FORMAT",
    "PACK_VERSION",
    "ExcludedReference",
    "ExcludedRun",
    "PackFile",
    "PackManifest",
    "PackPoint",
    "PackReferences",
    "PackRuns",
    "PackSkill",
    "PackVenue",
    "PackWarning",
]

PACK_FORMAT = "orange-writing-pack"
PACK_VERSION = 1


class _Model(BaseModel):
    model_config = ConfigDict(extra="allow")


class PackPoint(_Model):
    id: str
    revision: int
    """Point revision the package was built from (``point.*`` events +1 each)."""
    title: str
    status: str
    evidence_type: str | None = None
    verified: bool
    """The point passed verification (status verified, selected, in progress or completed)."""
    dir: str
    """Folder of the point in the package (``points/P0007``)."""


class PackFile(_Model):
    path: str
    """Path inside the package, ``/``-separated."""
    sha256: str
    bytes: int


class PackVenue(_Model):
    id: str
    profile_version: str
    kind: str
    name: str
    source: Literal["option", "points", "target"]
    """``option``: asked for; ``points``: the primary target of the points; ``target``: the
    project's primary target."""


class PackSkill(_Model):
    name: str
    version: str | None = None
    sha256: str | None = None
    """Tree hash of the built-in skill (``content/skills/SHA256SUMS.json``)."""


class ExcludedReference(_Model):
    citekey: str | None = None
    key: str | None = None
    """Canonical work key (``doi:…``, ``arxiv:…``) when known."""
    title: str = ""
    reason: Literal["retracted", "unverified", "not_in_library"]
    points: list[str] = Field(default_factory=list)
    """Packed points that name the work (closest work, refutation, evidence)."""


class PackReferences(_Model):
    included: list[str] = Field(default_factory=list)
    """Citekeys in ``references/references.json`` (verified, not retracted)."""
    excluded: list[ExcludedReference] = Field(default_factory=list)


class ExcludedRun(_Model):
    id: str
    point_id: str | None = None
    reason: Literal["void"]


class PackRuns(_Model):
    included: list[str] = Field(default_factory=list)
    excluded: list[ExcludedRun] = Field(default_factory=list)


class PackWarning(_Model):
    code: str
    """``point_not_verified``, ``point_stale``, ``point_needs_input``, ``no_venue``,
    ``venue_data_outdated``, ``no_references``, ``run_provenance_partial`` (messages
    ``papers.warning.<code>``)."""
    point_id: str | None = None
    detail: str | None = None


class PackManifest(_Model):
    format: Literal["orange-writing-pack"] = PACK_FORMAT
    version: int = PACK_VERSION
    orange_version: str
    created_at: datetime
    workspace_id: str
    language: str
    """Language of README, outline and cards (the project's ``agent_language``)."""
    paper_language: str
    paper_type: Literal["empirical", "theoretical"]
    """``empirical`` when a point is experiment-verified, plans an experiment or has runs;
    ``theoretical`` otherwise (reasoning verification, no experiments)."""
    points: list[PackPoint]
    venue: PackVenue | None = None
    references: PackReferences = Field(default_factory=PackReferences)
    runs: PackRuns = Field(default_factory=PackRuns)
    skill: PackSkill | None = None
    warnings: list[PackWarning] = Field(default_factory=list)
    files: list[PackFile] = Field(default_factory=list)
    """Every file of the package except ``manifest.json``, sorted by path."""
