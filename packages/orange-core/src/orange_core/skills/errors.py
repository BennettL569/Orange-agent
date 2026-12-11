"""Skill errors (stable codes; messages in ``content/locales/<loc>/errors.skills.json``)."""

from __future__ import annotations

from orange_core.errors import ConflictError, NotFoundError, OrangeError, PermissionDenied, ValidationFailed

__all__ = [
    "SkillBuiltinRemoved",
    "SkillChanged",
    "SkillError",
    "SkillExists",
    "SkillInvalid",
    "SkillNoWorkspace",
    "SkillNotBuiltinCopy",
    "SkillNotFound",
    "SkillTooLarge",
    "SkillUnsafeSource",
]


class SkillError(OrangeError):
    code = "skills.error"


class SkillInvalid(ValidationFailed):
    """``SKILL.md`` is missing or does not follow the standard (``details["reason"]`` is a
    :class:`~orange_core.skills.model.SkipReason` value)."""

    code = "skills.invalid"


class SkillExists(ConflictError):
    """A skill with this name already exists in the target layer (pass ``overwrite=True``)."""

    code = "skills.exists"


class SkillNotFound(NotFoundError):
    code = "skills.not_found"


class SkillNotBuiltinCopy(ValidationFailed):
    """The skill in that layer was not created by ``override_builtin`` (no record of its source)."""

    code = "skills.not_builtin_copy"


class SkillUnsafeSource(PermissionDenied):
    """The source folder contains symbolic links (they could expose files outside the skill)."""

    code = "skills.unsafe_source"


class SkillNoWorkspace(ValidationFailed):
    """The project layer needs a workspace."""

    code = "skills.no_workspace"


class SkillTooLarge(ValidationFailed):
    """The skill folder exceeds the size / file-count limit."""

    code = "skills.too_large"


class SkillBuiltinRemoved(ConflictError):
    """The builtin a copy was made from no longer ships, so there is nothing to keep up with."""

    code = "skills.builtin_removed"


class SkillChanged(ConflictError):
    """The skill's files changed since the user looked at them (``expected_sha256`` no longer matches)."""

    code = "skills.changed"
