"""SKILL.md parsing and layered discovery (plan §5.8, R1).

Parsing follows the rules of the Harness ``Skills`` capability (``pydantic_ai_harness.skills``,
checked against the installed 0.71.0) so that what Orange lists is exactly what the agent loads:

* the file must be UTF-8 and start with a line ``---``; the front matter ends at the next ``---`` line;
* the front matter is YAML read with *string scalars only* (``BaseLoader``) and unique keys, and must
  be a mapping;
* ``description`` is required and non-empty; ``name``, ``when_to_use`` must be strings when present.
  A description over the standard's 1024 characters is a ``description_too_long`` **warning**, not a
  skip — the Harness only warns too, so both pick the same copy of a name;
  ``disable-model-invocation`` / ``user-invocable`` must be ``true`` or ``false``;
* the name (``name`` or, if absent, the folder name) is NFKC-normalised and must be ≤ 64 lower-case
  Unicode letters/digits and single hyphens without a leading/trailing hyphen; a ``name`` that differs
  from the folder name skips the skill **with a warning** (the Harness skips it as ``invalid``);
* an invalid ``SKILL.md`` never hides a valid skill of the same name in a farther layer.

Orange extensions under ``metadata.orange`` (``stage``, ``min-version``, ``version``) are optional; a
malformed value is a warning, not a skip (the Harness ignores ``metadata``).

Layering: :func:`skill_dirs` returns ``[<ws>/.orange/skills, ~/.orange/skills, content/skills]``
(existing ones, nearest first). Passing that list to
``Skills(dirs, duplicate_names="keep_first", missing_directories="skip")`` gives the agent the same
"nearest wins" result that :func:`list_skills` reports (``tests/skills/test_loader.py`` checks this
against the installed Harness).

Scripts (plan §5.17 item 9): ``has_scripts`` comes from a walk of **all** files
(:func:`~orange_core.skills.integrity.scan_skill_files`; hidden files included, a symbolic link
anywhere counts). ``requires_confirmation`` is cleared only by a consent in the user's store
(:mod:`orange_core.skills.consent`) whose hash matches the folder's current
:func:`~orange_core.skills.integrity.strict_tree_hash`; nothing inside the skill folder (e.g. its
sidecar) can confirm it. Skills containing symbolic links can never be confirmed. Builtin skills
are trusted only when they match ``content/skills/SHA256SUMS.json`` (warnings ``builtin_tampered``
/ ``builtin_unverified`` otherwise).
"""

from __future__ import annotations

import logging
import os
import unicodedata
from collections.abc import Hashable
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from orange_core import __version__ as ORANGE_VERSION
from orange_core.errors import ReadOnlyWorkspace
from orange_core.kb.files import tree_hash
from orange_core.paths import WorkspacePaths, home_paths
from orange_core.skills.consent import ConsentStore, read_consents
from orange_core.skills.errors import SkillInvalid, SkillNotFound, SkillNoWorkspace
from orange_core.skills.integrity import (
    SCRIPT_SUFFIXES,
    read_builtin_manifest,
    scan_skill_files,
    strict_tree_hash,
)
from orange_core.skills.model import (
    MAX_DESCRIPTION_CHARS,
    MAX_NAME_CHARS,
    SIDECAR_FILE,
    SKILL_FILE,
    ParsedSkill,
    ShadowedSkill,
    SkillCatalog,
    SkillInfo,
    SkillLayer,
    SkillScope,
    SkillSidecar,
    SkippedSkill,
    SkipReason,
)

if TYPE_CHECKING:
    from typing import TypeAlias

    from orange_core.workspace import Workspace

    WorkspaceRef: TypeAlias = Workspace | Path | str | None

__all__ = [
    "SCRIPT_SUFFIXES",
    "WorkspaceRef",
    "builtin_skills_dir",
    "detect_scripts",
    "discover_skills",
    "get_skill",
    "layer_dir",
    "layer_dirs",
    "list_skills",
    "normalize_name",
    "parse_skill_md",
    "parse_skill_text",
    "read_sidecar",
    "skill_dirs",
    "validate_name",
    "version_tuple",
]

log = logging.getLogger(__name__)

if not TYPE_CHECKING:
    #: A workspace for the project layer: an open :class:`~orange_core.workspace.Workspace`, its
    #: root directory, or ``None`` (no project layer).
    WorkspaceRef = Any


# --- names & versions -------------------------------------------------------------------------


def normalize_name(name: str) -> str:
    return unicodedata.normalize("NFKC", name)


def validate_name(name: str) -> str | None:
    """NFKC-normalised name if valid (Harness rules), else ``None``."""
    n = normalize_name(name)
    if (
        not n
        or len(n) > MAX_NAME_CHARS
        or n != n.lower()
        or n.startswith("-")
        or n.endswith("-")
        or "--" in n
        or not all(ch.isalnum() or ch == "-" for ch in n)
    ):
        return None
    return n


def version_tuple(value: str) -> tuple[int, ...] | None:
    """``"0.1.0"`` → ``(0, 1, 0)``; pre-release suffixes are ignored (``"1.2rc1"`` → ``(1, 2)``);
    ``None`` if there is no leading number."""
    parts: list[int] = []
    for piece in value.strip().lstrip("vV").split("."):
        digits = ""
        for ch in piece:
            if ch.isdigit():
                digits += ch
            else:
                break
        if not digits:
            break
        parts.append(int(digits))
        if len(digits) != len(piece):
            break
    return tuple(parts) or None


def _version_newer(required: str, current: str = ORANGE_VERSION) -> bool | None:
    req, cur = version_tuple(required), version_tuple(current)
    if req is None or cur is None:
        return None
    width = max(len(req), len(cur))
    return req + (0,) * (width - len(req)) > cur + (0,) * (width - len(cur))


# --- parsing ----------------------------------------------------------------------------------


class _UniqueKeyLoader(yaml.BaseLoader):
    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        keys: set[str] = set()
        for key_node, _ in node.value:
            if not isinstance(key_node, yaml.ScalarNode):
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    "found a non-scalar key",
                    key_node.start_mark,
                )
            if key_node.value in keys:
                raise yaml.constructor.ConstructorError(
                    "while constructing a mapping",
                    node.start_mark,
                    f"found duplicate key {key_node.value!r}",
                    key_node.start_mark,
                )
            keys.add(key_node.value)
        return super().construct_mapping(node, deep=deep)


def _invalid(reason: SkipReason, message: str, **args: Any) -> SkillInvalid:
    return SkillInvalid(message, details={"reason": reason.value, **args})


def _bool_field(meta: dict[str, Any], key: str, default: bool) -> bool:
    if key not in meta:
        return default
    value = meta[key]
    if isinstance(value, str) and value.lower() in ("true", "false"):
        return value.lower() == "true"
    raise _invalid(SkipReason.INVALID_FIELD, f"{key} must be true or false", field=key)


def parse_skill_text(text: str, folder_name: str) -> ParsedSkill:
    """Validate the text of a ``SKILL.md`` living in folder ``folder_name``.

    Raises :class:`~orange_core.skills.errors.SkillInvalid` with ``details["reason"]`` (a
    :class:`~orange_core.skills.model.SkipReason` value) and reason-specific arguments.
    """
    lines = text.splitlines()
    if not lines or lines[0] != "---":
        raise _invalid(SkipReason.NO_FRONTMATTER, "SKILL.md must start with YAML front matter ('---')")
    closing = next((i for i, line in enumerate(lines[1:], start=1) if line == "---"), None)
    if closing is None:
        raise _invalid(SkipReason.NO_FRONTMATTER, "SKILL.md front matter is not closed with '---'")
    try:
        meta = yaml.load("\n".join(lines[1:closing]), Loader=_UniqueKeyLoader)
    except yaml.YAMLError as exc:
        raise _invalid(
            SkipReason.INVALID_YAML, f"invalid YAML front matter: {exc}", error=str(exc).splitlines()[0]
        ) from exc
    if not isinstance(meta, dict):
        raise _invalid(SkipReason.INVALID_YAML, "front matter must be a mapping", error="not a mapping")
    body_lines = lines[closing + 1 :]
    while body_lines and not body_lines[0].strip():
        body_lines.pop(0)
    while body_lines and not body_lines[-1].strip():
        body_lines.pop()

    for key in ("name", "description", "when_to_use"):
        if key in meta and not isinstance(meta[key], str):
            raise _invalid(SkipReason.INVALID_FIELD, f"{key} must be a string", field=key)
    description = (meta.get("description") or "").strip()
    if not description:
        raise _invalid(SkipReason.MISSING_DESCRIPTION, "description is required")
    raw_name = meta.get("name")
    candidate = raw_name if raw_name is not None else folder_name
    name = validate_name(candidate)
    if name is None:
        raise _invalid(SkipReason.INVALID_NAME, f"invalid skill name {candidate!r}", name=candidate)
    if raw_name is not None and name != normalize_name(folder_name):
        raise _invalid(
            SkipReason.NAME_MISMATCH,
            f"skill name {raw_name!r} must match its folder name {folder_name!r}",
            name=raw_name,
            folder=folder_name,
        )
    model_invocable = not _bool_field(meta, "disable-model-invocation", False)
    user_invocable = _bool_field(meta, "user-invocable", True)
    when = meta.get("when_to_use")
    when_to_use = (when.strip() or None) if isinstance(when, str) else None

    warnings: list[str] = []
    if len(description) > MAX_DESCRIPTION_CHARS:
        # The Harness keeps such a skill (it only warns), so Orange must too: skipping it here would
        # list a farther copy as active while the agent loads this one.
        warnings.append("description_too_long")
    stage = min_version = skill_version = None
    metadata = meta.get("metadata")
    if metadata is not None and not isinstance(metadata, dict):
        warnings.append("metadata_not_mapping")
        metadata = {}
    orange = (metadata or {}).get("orange")
    if orange is not None and not isinstance(orange, dict):
        warnings.append("orange_metadata_not_mapping")
        orange = None
    if isinstance(orange, dict):
        for key, target in (("stage", "stage"), ("min-version", "min_version"), ("version", "skill_version")):
            value = orange.get(key)
            if value is None:
                continue
            if not isinstance(value, str) or not value.strip():
                warnings.append(f"orange_{target}_invalid")
                continue
            if target == "stage":
                stage = value.strip()
            elif target == "min_version":
                min_version = value.strip()
                if version_tuple(min_version) is None:
                    warnings.append("min_version_invalid")
            else:
                skill_version = value.strip()
    return ParsedSkill(
        name=name,
        description=description,
        when_to_use=when_to_use,
        body="\n".join(body_lines),
        stage=stage,
        min_version=min_version,
        skill_version=skill_version,
        model_invocable=model_invocable,
        user_invocable=user_invocable,
        metadata=metadata or {},
        warnings=warnings,
    )


def parse_skill_md(skill_dir: Path) -> ParsedSkill:
    """Parse ``<skill_dir>/SKILL.md`` (see :func:`parse_skill_text`)."""
    path = skill_dir / SKILL_FILE
    try:
        text = path.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise _invalid(SkipReason.UNREADABLE, f"cannot read {path}: {exc}", error=type(exc).__name__) from exc
    return parse_skill_text(text, skill_dir.name)


# --- layers -----------------------------------------------------------------------------------


def builtin_skills_dir() -> Path | None:
    """``content/skills`` (``None`` when Orange's content directory cannot be found)."""
    from orange_core.resources import ContentMissing, skills_root

    try:
        return skills_root()
    except ContentMissing as exc:
        log.warning("built-in skills unavailable: %s", exc.message)
        return None


def _project_root(workspace: WorkspaceRef) -> Path | None:
    if workspace is None:
        return None
    if isinstance(workspace, (str, os.PathLike)):
        return Path(workspace)
    return Path(workspace.root)


def layer_dir(layer: SkillLayer | SkillScope | str, workspace: WorkspaceRef = None) -> Path | None:
    """Library directory of ``layer`` (``None``: project layer without workspace / no builtin content)."""
    layer = SkillLayer(str(layer.value if isinstance(layer, (SkillLayer, SkillScope)) else layer))
    if layer is SkillLayer.PROJECT:
        root = _project_root(workspace)
        return WorkspacePaths(root).skills_dir if root is not None else None
    if layer is SkillLayer.USER:
        return home_paths().skills
    return builtin_skills_dir()


def _library_dir(scope: SkillScope | str, workspace: WorkspaceRef) -> Path:
    """Library of a writable layer, for reading (raises ``SkillNoWorkspace``)."""
    scope = SkillScope(scope)
    path = layer_dir(scope.layer, workspace)
    if path is None:
        raise SkillNoWorkspace("the project skill layer needs a workspace", details={"scope": scope.value})
    return path


def _writable_dir(scope: SkillScope | str, workspace: WorkspaceRef) -> Path:
    """Library of a writable layer, for writing: also refuses the project layer of a read-only
    :class:`~orange_core.workspace.Workspace` (written by a newer Orange) with ``ReadOnlyWorkspace``."""
    scope = SkillScope(scope)
    path = _library_dir(scope, workspace)
    if (
        scope is SkillScope.PROJECT
        and workspace is not None
        and not isinstance(workspace, (str, os.PathLike))
        and getattr(workspace, "read_only", False)
    ):
        raise ReadOnlyWorkspace("this workspace is read-only (written by a newer Orange)")
    return path


def layer_dirs(workspace: WorkspaceRef = None) -> list[tuple[SkillLayer, Path]]:
    """``(layer, directory)`` nearest first; directories may not exist."""
    out: list[tuple[SkillLayer, Path]] = []
    for layer in (SkillLayer.PROJECT, SkillLayer.USER, SkillLayer.BUILTIN):
        path = layer_dir(layer, workspace)
        if path is not None:
            out.append((layer, path))
    return out


def skill_dirs(workspace: WorkspaceRef = None, *, existing_only: bool = True) -> list[Path]:
    """Ordered library directories for the Harness ``Skills`` capability (nearest first).

    Use with ``duplicate_names="keep_first"`` (and ``missing_directories="skip"`` if
    ``existing_only=False``) so the nearest layer wins, as in :func:`list_skills`.
    """
    dirs = [path for _, path in layer_dirs(workspace)]
    return [d for d in dirs if d.is_dir()] if existing_only else dirs


# --- discovery --------------------------------------------------------------------------------


def detect_scripts(skill_dir: Path) -> bool:
    """True if the skill ships anything executable: a non-empty ``scripts/`` folder, a file with a
    script/binary suffix (``.pyc`` included), a file starting with ``#!``, a file with an executable
    bit — hidden files included — or any symbolic link (it could point at anything). The sidecar
    is ignored."""
    scan = scan_skill_files(skill_dir)
    return scan.has_scripts or scan.has_symlinks


def read_sidecar(skill_dir: Path) -> SkillSidecar | None:
    """The ``.orange-skill.json`` of an installed skill (``None`` if absent or unreadable)."""
    path = skill_dir / SIDECAR_FILE
    try:
        return SkillSidecar.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable skill sidecar %s: %s", path, exc)
        return None


class _ScanContext:
    """Per-discovery data read once: the user's consents and the builtin integrity manifest."""

    def __init__(self) -> None:
        self._consents: ConsentStore | None = None
        self._manifests: dict[Path, dict[str, str] | None] = {}

    @property
    def consents(self) -> ConsentStore:
        if self._consents is None:
            self._consents = read_consents()
        return self._consents

    def builtin_manifest(self, library: Path) -> dict[str, str] | None:
        if library not in self._manifests:
            self._manifests[library] = read_builtin_manifest(library)
        return self._manifests[library]


def _builtin_verified(skill_dir: Path, ctx: _ScanContext, warnings: list[str]) -> bool:
    manifest = ctx.builtin_manifest(skill_dir.parent)
    expected = manifest.get(skill_dir.name) if manifest is not None else None
    if expected is None:
        warnings.append("builtin_unverified")
        return False
    try:
        actual = strict_tree_hash(skill_dir)
    except OSError:
        actual = None
    if actual != expected:
        warnings.append("builtin_tampered")
        return False
    return True


def _info(
    layer: SkillLayer, skill_dir: Path, parsed: ParsedSkill, ctx: _ScanContext | None = None
) -> SkillInfo:
    ctx = ctx or _ScanContext()
    warnings = list(parsed.warnings)
    sidecar = read_sidecar(skill_dir) if layer is not SkillLayer.BUILTIN else None
    scan = scan_skill_files(skill_dir)
    # The sidecar may only *add* the flag (copies lose executable bits); it can never clear it.
    has_scripts = scan.has_scripts or scan.has_symlinks or bool(sidecar and sidecar.has_scripts)
    if scan.has_symlinks:
        warnings.append("contains_symlinks")
    try:
        content = tree_hash(skill_dir, exclude=frozenset({SIDECAR_FILE}))
    except OSError as exc:
        log.warning("cannot hash skill %s: %s", skill_dir, exc)
        content = ""
        scan.unreadable = True
    if scan.unreadable:
        warnings.append("unreadable_files")
    trusted = False
    if layer is SkillLayer.BUILTIN:
        trusted = _builtin_verified(skill_dir, ctx, warnings)
    confirmed_at = None
    if has_scripts and not trusted and not scan.has_symlinks:
        # A consent covers the exact files the user confirmed (hidden ones included): any later
        # change needs a new one. Only the user's own store counts, never the skill folder.
        consent = ctx.consents.get(skill_dir)
        if consent is not None:
            try:
                if consent.files_sha256 == strict_tree_hash(skill_dir):
                    confirmed_at = consent.confirmed_at
            except OSError:
                confirmed_at = None
    confirmed = confirmed_at is not None
    compatible = True
    if parsed.min_version:
        newer = _version_newer(parsed.min_version)
        if newer:
            compatible = False
            warnings.append("requires_newer_orange")
    return SkillInfo(
        name=parsed.name,
        description=parsed.description,
        layer=layer,
        path=skill_dir,
        has_scripts=has_scripts,
        when_to_use=parsed.when_to_use,
        stage=parsed.stage,
        min_version=parsed.min_version,
        skill_version=parsed.skill_version,
        compatible=compatible,
        requires_confirmation=has_scripts and not trusted and not confirmed,
        scripts_confirmed=confirmed,
        confirmed_at=confirmed_at,
        content_sha256=content,
        origin=sidecar.source.origin() if sidecar is not None else None,
        warnings=warnings,
    )


def _scan_layer(
    layer: SkillLayer, library: Path, ctx: _ScanContext | None = None
) -> tuple[list[SkillInfo], list[SkippedSkill]]:
    ctx = ctx or _ScanContext()
    found: list[SkillInfo] = []
    skipped: list[SkippedSkill] = []
    if not library.is_dir() or (library / SKILL_FILE).is_file():
        return found, skipped  # missing, or a skill folder passed as a library (Harness: skill_package)
    try:
        children = sorted(library.iterdir(), key=lambda p: p.name)
    except OSError as exc:
        log.warning("cannot list the %s skill library %s: %s", layer.value, library, exc)
        return found, skipped
    for child in children:
        try:
            if not child.is_dir() or not (child / SKILL_FILE).is_file():
                continue
        except OSError:
            continue
        try:
            parsed = parse_skill_md(child)
        except SkillInvalid as exc:
            reason = SkipReason(exc.details.get("reason", SkipReason.INVALID_FIELD.value))
            args = {k: v for k, v in exc.details.items() if k != "reason"}
            entry = SkippedSkill(layer=layer, path=child, reason=reason, message=exc.message, args=args)
            log.warning("skipping skill %s (%s layer): %s", child, layer.value, exc.message)
            skipped.append(entry)
            continue
        found.append(_info(layer, child, parsed, ctx))
    return found, skipped


def discover_skills(workspace: WorkspaceRef = None) -> SkillCatalog:
    """Scan all layers (nearest first) and resolve duplicate names (nearest wins)."""
    catalog = SkillCatalog()
    winners: dict[str, SkillInfo] = {}
    ctx = _ScanContext()
    for layer, library in layer_dirs(workspace):
        if library.is_dir():
            catalog.directories.append(library)
        infos, skipped = _scan_layer(layer, library, ctx)
        catalog.skipped.extend(skipped)
        for info in infos:
            winner = winners.get(info.name)
            if winner is None:
                winners[info.name] = info
                continue
            winner.shadowed.append(ShadowedSkill(layer=info.layer, path=info.path))
            catalog.shadowed.append(info.model_copy(update={"active": False, "shadowed_by": winner.layer}))
    catalog.skills = sorted(winners.values(), key=lambda s: s.name)
    return catalog


def list_skills(workspace: WorkspaceRef = None, *, include_shadowed: bool = False) -> list[SkillInfo]:
    """Effective skills sorted by name; with ``include_shadowed`` the hidden copies follow
    (``active=False``, ``shadowed_by`` set). Invalid skills are skipped with a logged warning
    (use :func:`discover_skills` to get them as :class:`SkippedSkill`)."""
    catalog = discover_skills(workspace)
    if include_shadowed:
        return [*catalog.skills, *sorted(catalog.shadowed, key=lambda s: (s.name, s.layer.value))]
    return catalog.skills


def get_skill(
    name: str, workspace: WorkspaceRef = None, *, layer: SkillLayer | str | None = None
) -> SkillInfo:
    """The effective skill ``name`` (or its copy in ``layer``); raises ``SkillNotFound``."""
    wanted = normalize_name(name)
    for info in list_skills(workspace, include_shadowed=layer is not None):
        if info.name == wanted and (layer is None or info.layer == SkillLayer(str(layer))):
            return info
    raise SkillNotFound(
        f"no skill named {name!r}", details={"name": name, "layer": str(layer) if layer else None}
    )
