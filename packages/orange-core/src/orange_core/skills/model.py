"""Skill value types (plan §5.8: "Skill 负责'怎么做'").

A skill is a folder containing ``SKILL.md`` (Agent Skills standard): YAML front matter followed by
Markdown instructions. Orange-specific fields live under ``metadata.orange``::

    ---
    name: novelty-check                    # optional; if present must equal the folder name
    description: >-                        # required; > 1024 characters is a warning; bilingual
      Argue novelty with real citations. 用真实引用论证新颖性。
    metadata:
      orange:
        stage: verify                      # pipeline stage the skill is meant for
        min-version: "0.1.0"               # lowest Orange version that understands the skill
        version: "1"                       # optional skill revision (shown on overrides)
    ---

Layers, nearest first: ``project`` (``<workspace>/.orange/skills``) > ``user``
(``~/.orange/skills``) > ``builtin`` (``content/skills``). On duplicate names the nearest layer wins
and the farther copies are recorded as shadowed.

Script consent (plan §5.17 item 9) is **not** stored in the skill folder: a project skill folder is
shared through git, so anything in it is controlled by whoever wrote the repository. Consents live in
the user's own store (:mod:`orange_core.skills.consent`).
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

__all__ = [
    "BUILTIN_MANIFEST_FILE",
    "MAX_DESCRIPTION_CHARS",
    "MAX_NAME_CHARS",
    "SIDECAR_FILE",
    "SKILL_FILE",
    "SKILL_LAYERS_NEAREST_FIRST",
    "BuiltinOverrideStatus",
    "BuiltinUpdateDiff",
    "ParsedSkill",
    "ShadowedSkill",
    "SkillCatalog",
    "SkillInfo",
    "SkillLayer",
    "SkillOrigin",
    "SkillScope",
    "SkillScripts",
    "SkillSidecar",
    "SkillSource",
    "SkipReason",
    "SkippedSkill",
]

SKILL_FILE = "SKILL.md"
SIDECAR_FILE = ".orange-skill.json"
#: ``content/skills/SHA256SUMS.json``: integrity hashes of the builtin skills (plan §5.8 L0).
BUILTIN_MANIFEST_FILE = "SHA256SUMS.json"
#: The Agent Skills limit; longer descriptions are kept with a ``description_too_long`` warning
#: (the Harness ``Skills`` capability only warns too, so both agree on which copy is active).
MAX_DESCRIPTION_CHARS = 1024
MAX_NAME_CHARS = 64


class SkillLayer(StrEnum):
    BUILTIN = "builtin"  # L0, shipped with Orange (read-only)
    USER = "user"  # L2, ~/.orange/skills
    PROJECT = "project"  # L3, <workspace>/.orange/skills


SKILL_LAYERS_NEAREST_FIRST: tuple[SkillLayer, ...] = (SkillLayer.PROJECT, SkillLayer.USER, SkillLayer.BUILTIN)


class SkillScope(StrEnum):
    """Writable layers (targets of ``add_skill`` / ``override_builtin``)."""

    USER = "user"
    PROJECT = "project"

    @property
    def layer(self) -> SkillLayer:
        return SkillLayer(self.value)


class SkipReason(StrEnum):
    """Why a ``SKILL.md`` was not loaded (localized as ``skills.skipped.<reason>``)."""

    UNREADABLE = "unreadable"  # I/O error or not UTF-8
    NO_FRONTMATTER = "no_frontmatter"  # does not start with a '---' line / unclosed
    INVALID_YAML = "invalid_yaml"  # YAML error, duplicate key, not a mapping
    INVALID_FIELD = "invalid_field"  # a standard field has the wrong type / value
    MISSING_DESCRIPTION = "missing_description"
    DESCRIPTION_TOO_LONG = "description_too_long"  # no longer a skip (now a warning); value kept stable
    INVALID_NAME = "invalid_name"  # not lower-case letters/digits/single hyphens, <= 64
    NAME_MISMATCH = "name_mismatch"  # frontmatter name != folder name


class ParsedSkill(BaseModel):
    """Validated front matter + body of one ``SKILL.md``."""

    name: str
    description: str
    when_to_use: str | None = None
    body: str = ""
    stage: str | None = None
    min_version: str | None = None
    skill_version: str | None = None
    model_invocable: bool = True
    user_invocable: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
    """Non-fatal problems (stable keys: ``description_too_long``, ``metadata_not_mapping``,
    ``min_version_invalid``…; localized as ``skills.warning.<key>``)."""


class SkillOrigin(BaseModel):
    """Where an installed skill came from (summary of the sidecar's :class:`SkillSource`)."""

    kind: Literal["builtin", "path"]
    path: str | None = None
    """For ``kind="path"``: the source **folder name** only. Sidecars of project skills are shared
    through git, so absolute local paths (user names, folder layout) are never recorded. ``None``
    for builtin copies (``builtin_name`` + ``orange_version`` identify them)."""
    builtin_name: str | None = None
    orange_version: str | None = None
    skill_version: str | None = None
    content_sha256: str | None = None


class SkillSource(SkillOrigin):
    """Full origin record kept in the sidecar. For builtin overrides it snapshots the builtin's
    files at copy time (hashes for all files, text for UTF-8 files ≤ 256 KiB) so later builtin
    updates can be diffed against the version that was copied."""

    files: dict[str, str] = Field(default_factory=dict)
    base_files: dict[str, str] = Field(default_factory=dict)

    def origin(self) -> SkillOrigin:
        return SkillOrigin.model_validate(self.model_dump(exclude={"files", "base_files"}))


class SkillSidecar(BaseModel):
    """``<skill>/.orange-skill.json`` written by ``add_skill`` / ``override_builtin``.

    Skills with scripts get ``requires_confirmation=True``; Orange never runs a skill's scripts
    automatically (plan §5.17 item 9). The sidecar is **untrusted** (it sits inside the skill folder,
    which a cloned repository controls): ``scripts_confirmed`` / ``confirmed_at`` are legacy fields
    that are never written and always ignored — consent lives in
    :mod:`orange_core.skills.consent`. ``has_scripts`` may only *add* the scripts flag (copies lose
    executable bits), never remove it.
    """

    schema_version: int = 1
    name: str
    installed_at: str
    source: SkillSource
    content_sha256: str
    has_scripts: bool = False
    requires_confirmation: bool = False
    scripts_confirmed: bool = False
    """Legacy, ignored (see class docstring)."""
    confirmed_at: str | None = None
    """Legacy, ignored."""


class ShadowedSkill(BaseModel):
    """A farther copy hidden by a nearer skill of the same name."""

    layer: SkillLayer
    path: Path


class SkillInfo(BaseModel):
    """One discovered skill (``list_skills``)."""

    name: str
    description: str
    layer: SkillLayer
    path: Path
    """The skill folder."""
    has_scripts: bool = False
    shadowed: list[ShadowedSkill] = Field(default_factory=list)
    """Copies in farther layers that this skill hides (empty for a hidden copy itself)."""
    active: bool = True
    """False for a copy hidden by a nearer layer (only listed with ``include_shadowed=True``)."""
    shadowed_by: SkillLayer | None = None
    when_to_use: str | None = None
    stage: str | None = None
    min_version: str | None = None
    skill_version: str | None = None
    compatible: bool = True
    """False when ``metadata.orange.min-version`` is newer than this Orange."""
    requires_confirmation: bool = False
    """Has scripts and is not a verified builtin, and the user has not confirmed the exact current
    files (hidden files included). Skills containing symbolic links always require confirmation."""
    scripts_confirmed: bool = False
    """The user's consent (from the consent store) matches the current files."""
    confirmed_at: str | None = None
    content_sha256: str = ""
    """Tree hash of the visible files (what an install copies); ``""`` if a file is unreadable."""
    origin: SkillOrigin | None = None
    warnings: list[str] = Field(default_factory=list)
    """Stable keys, localized as ``skills.warning.<key>`` (see :meth:`localized_warnings`)."""

    def localized_warnings(self, locale: str | None = None) -> list[str]:
        """User-facing warning texts (``skills.warning.<key>``)."""
        from orange_core.i18n import t

        out = []
        for key in self.warnings:
            if key == "description_too_long":
                out.append(
                    t(
                        f"skills.warning.{key}",
                        locale,
                        length=len(self.description),
                        max=MAX_DESCRIPTION_CHARS,
                    )
                )
            else:
                out.append(t(f"skills.warning.{key}", locale))
        return out


class SkippedSkill(BaseModel):
    """A ``SKILL.md`` that was not loaded (mirrors the Harness ``invalid`` skip)."""

    layer: SkillLayer
    path: Path
    reason: SkipReason
    message: str
    """English detail for logs."""
    args: dict[str, Any] = Field(default_factory=dict)

    def localized(self, locale: str | None = None) -> str:
        """User-facing message (``skills.skipped.<reason>``)."""
        from orange_core.i18n import t

        return t(f"skills.skipped.{self.reason.value}", locale, path=str(self.path), **self.args)


class SkillCatalog(BaseModel):
    """Result of a discovery pass over all layers."""

    skills: list[SkillInfo] = Field(default_factory=list)
    """Effective skills (nearest copy of each name), sorted by name."""
    shadowed: list[SkillInfo] = Field(default_factory=list)
    """Hidden copies (``active=False``)."""
    skipped: list[SkippedSkill] = Field(default_factory=list)
    directories: list[Path] = Field(default_factory=list)
    """Existing library directories, nearest first (what the Harness ``Skills`` capability gets)."""


class BuiltinUpdateDiff(BaseModel):
    """Comparison of an overridden builtin with the builtin shipped now (plan §5.8)."""

    name: str
    scope: SkillScope
    copy_path: Path
    builtin_path: Path | None
    recorded_orange_version: str | None = None
    current_orange_version: str
    recorded_sha256: str | None = None
    """Builtin tree hash when it was copied."""
    builtin_sha256: str | None = None
    """Builtin tree hash now (``None`` if the builtin was removed)."""
    copy_sha256: str
    builtin_changed: bool
    builtin_removed: bool = False
    locally_modified: bool
    diff: str
    """Unified diff: the copy in ``scope`` → the current builtin (empty if identical)."""
    upstream_diff: str | None = None
    """Unified diff: the builtin as copied → the current builtin (``None`` without a snapshot)."""


class BuiltinOverrideStatus(BaseModel):
    """One copy of a builtin skill in a writable layer, and whether the builtin moved on (plan §5.8).

    Hashes only (no diff text): enough to list the copies that need review after an Orange upgrade.
    """

    name: str
    scope: SkillScope
    path: Path
    builtin_name: str
    recorded_orange_version: str | None = None
    """Orange version the copy was made from (``None`` for a hand-written sidecar without one)."""
    current_orange_version: str
    builtin_changed: bool
    """The builtin shipped now differs from the version that was copied."""
    builtin_removed: bool = False
    """The builtin no longer ships (there is nothing to follow)."""
    locally_modified: bool
    """The copy differs from the builtin it records (local edits)."""
    active: bool = True
    """This copy is the effective skill of its name (a nearer layer does not shadow it)."""


class SkillScripts(BaseModel):
    """The script files of a skill, for informed consent (plan §5.17 item 9).

    Orange never runs skill scripts automatically; a confirmation covers exactly these files, bound
    to :attr:`files_sha256` (the folder's strict tree hash).
    """

    name: str
    layer: SkillLayer
    path: Path
    script_files: list[str] = Field(default_factory=list)
    """Skill-relative paths of the script files, sorted and capped (``integrity.MAX_SCRIPT_FILES``)."""
    has_symlinks: bool = False
    files_sha256: str
    """The folder's :func:`~orange_core.skills.integrity.strict_tree_hash` (hidden files included)."""
    scripts_confirmed: bool = False
    """The user's consent matches the current files."""
