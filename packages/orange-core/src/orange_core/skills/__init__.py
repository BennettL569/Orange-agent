"""Skills: SKILL.md discovery and layering (plan §5.8, R1).

* :mod:`~orange_core.skills.model` — :class:`SkillInfo`, :class:`SkillLayer`, :class:`SkillScope`…
* :mod:`~orange_core.skills.loader` — parsing (Harness-compatible), :func:`list_skills`,
  :func:`skill_dirs` (ordered directories for the Harness ``Skills`` capability)
* :mod:`~orange_core.skills.manage` — :func:`add_skill`, :func:`override_builtin`,
  :func:`builtin_update_diff`, :func:`builtin_override_status`, :func:`keep_override`,
  :func:`skill_scripts`, :func:`confirm_scripts`, :func:`revoke_scripts`
* :mod:`~orange_core.skills.consent` — the user's script consents (``~/.orange/skill-consents.json``)
* :mod:`~orange_core.skills.integrity` — script detection, the strict content hash and the builtin
  integrity manifest (``content/skills/SHA256SUMS.json``; regenerate with
  ``uv run python -m orange_core.skills.manifest``)

Layers, nearest first: project ``<ws>/.orange/skills`` > user ``~/.orange/skills`` > builtin
``content/skills``. Skills never run scripts automatically.
"""

from __future__ import annotations

from orange_core.skills.consent import ScriptConsent, read_consents, revoke_consent
from orange_core.skills.errors import (
    SkillBuiltinRemoved,
    SkillChanged,
    SkillError,
    SkillExists,
    SkillInvalid,
    SkillNotBuiltinCopy,
    SkillNotFound,
    SkillNoWorkspace,
    SkillTooLarge,
    SkillUnsafeSource,
)
from orange_core.skills.loader import (
    discover_skills,
    get_skill,
    layer_dir,
    layer_dirs,
    list_skills,
    parse_skill_md,
    parse_skill_text,
    skill_dirs,
)
from orange_core.skills.manage import (
    add_skill,
    builtin_override_status,
    builtin_update_diff,
    confirm_scripts,
    keep_override,
    override_builtin,
    revoke_scripts,
    skill_scripts,
)
from orange_core.skills.model import (
    SIDECAR_FILE,
    SKILL_FILE,
    BuiltinOverrideStatus,
    BuiltinUpdateDiff,
    ParsedSkill,
    ShadowedSkill,
    SkillCatalog,
    SkillInfo,
    SkillLayer,
    SkillOrigin,
    SkillScope,
    SkillScripts,
    SkillSidecar,
    SkillSource,
    SkippedSkill,
    SkipReason,
)

__all__ = [
    "SIDECAR_FILE",
    "SKILL_FILE",
    "BuiltinOverrideStatus",
    "BuiltinUpdateDiff",
    "ParsedSkill",
    "ScriptConsent",
    "ShadowedSkill",
    "SkillBuiltinRemoved",
    "SkillCatalog",
    "SkillChanged",
    "SkillError",
    "SkillExists",
    "SkillInfo",
    "SkillInvalid",
    "SkillLayer",
    "SkillNoWorkspace",
    "SkillNotBuiltinCopy",
    "SkillNotFound",
    "SkillOrigin",
    "SkillScope",
    "SkillScripts",
    "SkillSidecar",
    "SkillSource",
    "SkillTooLarge",
    "SkillUnsafeSource",
    "SkipReason",
    "SkippedSkill",
    "add_skill",
    "builtin_override_status",
    "builtin_update_diff",
    "confirm_scripts",
    "discover_skills",
    "get_skill",
    "keep_override",
    "layer_dir",
    "layer_dirs",
    "list_skills",
    "override_builtin",
    "parse_skill_md",
    "parse_skill_text",
    "read_consents",
    "revoke_consent",
    "revoke_scripts",
    "skill_dirs",
    "skill_scripts",
]
