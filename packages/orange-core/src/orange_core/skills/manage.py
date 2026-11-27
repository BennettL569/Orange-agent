"""Installing skills into the user / project layer, overriding builtins and diffing builtin updates
(plan §5.8 "覆盖内置 Skill：先复制到 L2 或 L3，并记下来源 … 把新旧版本的差异展示给你").

Every install writes ``<skill>/.orange-skill.json`` (:class:`~orange_core.skills.model.SkillSidecar`)
recording the source (a folder *name* or the builtin's name and Orange version — never an absolute
local path, since project sidecars are shared through git), the tree hash and whether the skill
ships scripts. Skills with scripts get ``requires_confirmation=True`` and are **never run
automatically** (plan §5.17 item 9); a later sandboxed runner must check
:attr:`SkillInfo.requires_confirmation`. :func:`confirm_scripts` records consent in the user's own
store (:mod:`orange_core.skills.consent`), never in the skill folder.

Copies are atomic (staged next to the library, then renamed). Sources containing symbolic links are
refused; hidden files, VCS folders and caches are not copied; executable bits are not preserved.
Skill names given to :func:`override_builtin`, :func:`builtin_update_diff` and :func:`confirm_scripts`
must be valid skill names (no path separators), so they can never reach outside a library. Writes
to the project layer of a read-only workspace raise ``ReadOnlyWorkspace``. After an install into a
writable :class:`~orange_core.workspace.Workspace`, its ``kb.lock.json`` is rewritten (it pins the
effective skills).
"""

from __future__ import annotations

import difflib
import json
import logging
import os
from pathlib import Path
from typing import Any

from orange_core import __version__ as ORANGE_VERSION
from orange_core.clock import format_ts, utcnow
from orange_core.kb.files import install_tree, iter_tree, sha256_bytes, tree_hash
from orange_core.skills.consent import record_consent
from orange_core.skills.errors import (
    SkillExists,
    SkillInvalid,
    SkillNotBuiltinCopy,
    SkillNotFound,
    SkillTooLarge,
    SkillUnsafeSource,
)
from orange_core.skills.integrity import is_script_file, scan_skill_files, strict_tree_hash
from orange_core.skills.loader import (
    WorkspaceRef,
    _library_dir,
    _writable_dir,
    builtin_skills_dir,
    get_skill,
    parse_skill_md,
    read_sidecar,
    validate_name,
)
from orange_core.skills.model import (
    SIDECAR_FILE,
    SKILL_FILE,
    BuiltinUpdateDiff,
    SkillInfo,
    SkillScope,
    SkillSidecar,
    SkillSource,
    SkipReason,
)

__all__ = [
    "MAX_SKILL_BYTES",
    "MAX_SKILL_FILES",
    "add_skill",
    "builtin_update_diff",
    "confirm_scripts",
    "override_builtin",
]

log = logging.getLogger(__name__)

MAX_SKILL_FILES = 2000
MAX_SKILL_BYTES = 50 * 1024 * 1024
_SNAPSHOT_MAX_BYTES = 256 * 1024


def _skill_path(root: Path, name: str, layer: str) -> Path:
    """``root / name`` for a valid skill name; anything else (``..``, separators, unnormalised
    Unicode) is refused before any file is read or written."""
    if not isinstance(name, str) or validate_name(name) != name:
        raise SkillNotFound(
            f"{name!r} is not a valid skill name",
            details={"name": str(name), "layer": layer, "reason": SkipReason.INVALID_NAME.value},
        )
    path = root / name
    if path.parent != root or name in (".", ".."):  # pragma: no cover - excluded by validate_name
        raise SkillNotFound(f"{name!r} is not a valid skill name", details={"name": name, "layer": layer})
    return path


def _refresh_kb_lock(workspace: WorkspaceRef) -> None:
    """Rewrite ``kb.lock.json`` of a writable workspace object (it lists the effective skills).
    Failures are logged, never raised: the install itself succeeded."""
    if workspace is None or isinstance(workspace, (str, os.PathLike)):
        return
    if getattr(workspace, "read_only", False) or not hasattr(workspace, "paths"):
        return
    try:
        from orange_core.kb.service import KnowledgeBase

        KnowledgeBase(workspace).write_lock()
    except Exception as exc:  # the lock is a record; a failure must not undo the install
        log.warning("could not update kb.lock.json after a skill change: %s", exc)


def _sidecar_json(sidecar: SkillSidecar) -> str:
    return json.dumps(sidecar.model_dump(mode="json"), ensure_ascii=False, indent=1, sort_keys=True) + "\n"


def _check_source(src: Path) -> list[tuple[str, Path]]:
    """Files to copy from ``src`` (refusing symlinks and oversized trees)."""
    if not src.is_dir():
        raise SkillNotFound(f"{src} is not a directory", details={"path": str(src)})
    if not (src / SKILL_FILE).is_file():
        raise SkillInvalid(
            f"{src} has no {SKILL_FILE}", details={"reason": SkipReason.UNREADABLE.value, "path": str(src)}
        )
    for dirpath, dirnames, filenames in os.walk(src):
        for name in [*dirnames, *filenames]:
            if Path(dirpath, name).is_symlink():
                raise SkillUnsafeSource(
                    "skill folders must not contain symbolic links",
                    details={"path": str(Path(dirpath, name))},
                )
    files = [(rel, path) for rel, path in iter_tree(src) if rel != SIDECAR_FILE]
    total = sum(path.stat().st_size for _, path in files)
    if len(files) > MAX_SKILL_FILES or total > MAX_SKILL_BYTES:
        raise SkillTooLarge(
            "skill folder is too large",
            details={
                "files": len(files),
                "bytes": total,
                "max_files": MAX_SKILL_FILES,
                "max_bytes": MAX_SKILL_BYTES,
            },
        )
    return files


def _copied_files_have_scripts(files: list[tuple[str, Path]]) -> bool:
    """Whether the files an install copies include scripts (judged on the sources, whose executable
    bits the copies lose)."""
    return any(is_script_file(rel, path)[0] for rel, path in files)


def _install(
    files: list[tuple[str, Path]],
    library: Path,
    name: str,
    source: SkillSource,
    *,
    overwrite: bool,
    has_scripts: bool,
    content_sha256: str,
) -> Path:
    dest = library / name
    if dest.exists() and not overwrite:
        raise SkillExists(
            f"a skill named {name!r} already exists in {library}", details={"name": name, "path": str(dest)}
        )
    sidecar = SkillSidecar(
        name=name,
        installed_at=format_ts(utcnow()),
        source=source,
        content_sha256=content_sha256,
        has_scripts=has_scripts,
        requires_confirmation=has_scripts,
    )
    try:
        install_tree(
            files,
            dest,
            replace=overwrite,
            extra={SIDECAR_FILE: _sidecar_json(sidecar)},
            staging_parent=library.parent,
        )
    except FileExistsError as exc:  # raced with another installer
        raise SkillExists(f"a skill named {name!r} already exists", details={"name": name}) from exc
    return dest


def add_skill(
    src_dir: str | os.PathLike[str],
    scope: SkillScope | str = SkillScope.PROJECT,
    workspace: WorkspaceRef = None,
    *,
    overwrite: bool = False,
) -> SkillInfo:
    """Copy the skill folder ``src_dir`` into the ``scope`` layer and return it as listed.

    The destination folder is the skill's ``name`` (or the source folder name when the front matter
    has none), so the installed copy always satisfies "name equals folder name". Raises
    :class:`SkillInvalid` (``SKILL.md`` does not validate), :class:`SkillExists`,
    :class:`SkillUnsafeSource` (symbolic links), :class:`SkillTooLarge`, :class:`SkillNoWorkspace`,
    :class:`~orange_core.errors.ReadOnlyWorkspace`.
    """
    src = Path(src_dir).expanduser().resolve()
    files = _check_source(src)
    text = (src / SKILL_FILE).read_bytes()
    parsed = _parse_for_install(src, text)
    library = _writable_dir(scope, workspace)
    if (library / parsed.name).resolve() == src:
        raise SkillExists(
            "the skill is already installed there", details={"name": parsed.name, "path": str(src)}
        )
    has_scripts = _copied_files_have_scripts(files)
    content = tree_hash(src, exclude=frozenset({SIDECAR_FILE}))
    source = SkillSource(  # the folder name only: no local absolute path in a shared sidecar
        kind="path", path=src.name, skill_version=parsed.skill_version, content_sha256=content
    )
    _install(
        files,
        library,
        parsed.name,
        source,
        overwrite=overwrite,
        has_scripts=has_scripts,
        content_sha256=content,
    )
    _refresh_kb_lock(workspace)
    return get_skill(parsed.name, workspace, layer=SkillScope(scope).layer)


def _parse_for_install(src: Path, text: bytes) -> Any:
    from orange_core.skills.loader import parse_skill_text

    try:
        decoded = text.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SkillInvalid(
            f"{src / SKILL_FILE} is not UTF-8", details={"reason": SkipReason.UNREADABLE.value}
        ) from exc
    try:
        return parse_skill_text(decoded, src.name)
    except SkillInvalid as exc:
        if exc.details.get("reason") != SkipReason.NAME_MISMATCH.value:
            raise
        # Installed under its declared name, the copy will match its folder.
        declared = exc.details.get("name")
        if not isinstance(declared, str) or validate_name(declared) is None:
            raise
        return parse_skill_text(decoded, validate_name(declared) or declared)


def _snapshot(directory: Path) -> tuple[dict[str, str], dict[str, str]]:
    """``(hashes, texts)`` of a skill folder (sidecar excluded; texts only for small UTF-8 files)."""
    hashes: dict[str, str] = {}
    texts: dict[str, str] = {}
    for rel, path in iter_tree(directory):
        if rel == SIDECAR_FILE:
            continue
        data = path.read_bytes()
        hashes[rel] = sha256_bytes(data)
        if len(data) <= _SNAPSHOT_MAX_BYTES:
            try:
                texts[rel] = data.decode("utf-8")
            except UnicodeDecodeError:
                pass
    return hashes, texts


def override_builtin(
    name: str,
    scope: SkillScope | str = SkillScope.PROJECT,
    workspace: WorkspaceRef = None,
    *,
    overwrite: bool = False,
) -> SkillInfo:
    """Copy the builtin skill ``name`` into the ``scope`` layer (where it then shadows the builtin)
    and record its source: Orange version, the builtin's tree hash and a snapshot of its files.
    ``overwrite=True`` re-copies (e.g. to follow a builtin update after reviewing
    :func:`builtin_update_diff`). An invalid ``name`` raises :class:`SkillNotFound`."""
    builtin_root = builtin_skills_dir()
    builtin = _skill_path(builtin_root, name, "builtin") if builtin_root is not None else None
    if builtin is None or not (builtin / SKILL_FILE).is_file():
        raise SkillNotFound(f"no builtin skill named {name!r}", details={"name": name, "layer": "builtin"})
    parsed = parse_skill_md(builtin)
    files = _check_source(builtin)
    hashes, texts = _snapshot(builtin)
    content = tree_hash(builtin, exclude=frozenset({SIDECAR_FILE}))
    source = SkillSource(
        kind="builtin",
        path=None,  # builtin_name + orange_version identify it; no install path in a shared file
        builtin_name=parsed.name,
        orange_version=ORANGE_VERSION,
        skill_version=parsed.skill_version,
        content_sha256=content,
        files=hashes,
        base_files=texts,
    )
    library = _writable_dir(scope, workspace)
    _install(
        files,
        library,
        parsed.name,
        source,
        overwrite=overwrite,
        has_scripts=_copied_files_have_scripts(files),
        content_sha256=content,
    )
    _refresh_kb_lock(workspace)
    return get_skill(parsed.name, workspace, layer=SkillScope(scope).layer)


def _file_lines(text: str) -> list[str]:
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n\\ No newline at end of file\n"
    return lines


def _unified(
    a_hashes: dict[str, str],
    a_texts: dict[str, str],
    b_hashes: dict[str, str],
    b_texts: dict[str, str],
    a_label: str,
    b_label: str,
) -> str:
    out: list[str] = []
    for rel in sorted(set(a_hashes) | set(b_hashes)):
        ha, hb = a_hashes.get(rel), b_hashes.get(rel)
        if ha == hb:
            continue
        a_name = f"{a_label}/{rel}" if ha is not None else "/dev/null"
        b_name = f"{b_label}/{rel}" if hb is not None else "/dev/null"
        a_text = a_texts.get(rel) if ha is not None else ""
        b_text = b_texts.get(rel) if hb is not None else ""
        if a_text is None or b_text is None:
            out.append(f"Binary files {a_name} and {b_name} differ\n")
            continue
        out.extend(
            difflib.unified_diff(_file_lines(a_text), _file_lines(b_text), fromfile=a_name, tofile=b_name)
        )
    return "".join(out)


def builtin_update_diff(
    name: str, scope: SkillScope | str = SkillScope.PROJECT, workspace: WorkspaceRef = None
) -> BuiltinUpdateDiff:
    """Compare the overridden copy of builtin ``name`` in ``scope`` with the builtin shipped now.

    ``diff`` goes from the copy (including local edits) to the current builtin; ``upstream_diff``
    from the builtin as it was copied to the current builtin (what changed upstream).
    Raises :class:`SkillNotFound` (no copy in that layer) or :class:`SkillNotBuiltinCopy` (the copy
    was not made by :func:`override_builtin`).
    """
    scope = SkillScope(scope)
    library = _library_dir(scope, workspace)  # read-only operation
    copy_dir = _skill_path(library, name, scope.value)
    if not (copy_dir / SKILL_FILE).is_file():
        raise SkillNotFound(
            f"no skill named {name!r} in the {scope.value} layer",
            details={"name": name, "layer": scope.value},
        )
    sidecar = read_sidecar(copy_dir)
    if sidecar is None or sidecar.source.kind != "builtin":
        raise SkillNotBuiltinCopy(
            f"{copy_dir} was not copied from a builtin skill", details={"name": name, "layer": scope.value}
        )
    builtin_root = builtin_skills_dir()
    builtin_name = sidecar.source.builtin_name or name
    if validate_name(builtin_name) != builtin_name:  # the sidecar is untrusted input
        raise SkillNotBuiltinCopy(
            f"{copy_dir} names an invalid builtin skill", details={"name": name, "layer": scope.value}
        )
    builtin_dir = builtin_root / builtin_name if builtin_root is not None else None
    removed = builtin_dir is None or not (builtin_dir / SKILL_FILE).is_file()

    copy_hashes, copy_texts = _snapshot(copy_dir)
    if removed:
        b_hashes: dict[str, str] = {}
        b_texts: dict[str, str] = {}
        builtin_sha = None
    else:
        assert builtin_dir is not None
        b_hashes, b_texts = _snapshot(builtin_dir)
        builtin_sha = tree_hash(builtin_dir, exclude=frozenset({SIDECAR_FILE}))
    copy_sha = tree_hash(copy_dir, exclude=frozenset({SIDECAR_FILE}))
    recorded = sidecar.source.content_sha256
    upstream = None
    if sidecar.source.files:
        upstream = _unified(
            sidecar.source.files,
            sidecar.source.base_files,
            b_hashes,
            b_texts,
            f"base/{builtin_name}",
            f"builtin/{builtin_name}",
        )
    return BuiltinUpdateDiff(
        name=name,
        scope=scope,
        copy_path=copy_dir,
        builtin_path=None if removed else builtin_dir,
        recorded_orange_version=sidecar.source.orange_version,
        current_orange_version=ORANGE_VERSION,
        recorded_sha256=recorded,
        builtin_sha256=builtin_sha,
        copy_sha256=copy_sha,
        builtin_changed=builtin_sha != recorded,
        builtin_removed=removed,
        locally_modified=copy_sha != recorded,
        diff=_unified(
            copy_hashes, copy_texts, b_hashes, b_texts, f"{scope.value}/{name}", f"builtin/{builtin_name}"
        ),
        upstream_diff=upstream,
    )


def confirm_scripts(
    name: str, scope: SkillScope | str = SkillScope.PROJECT, workspace: WorkspaceRef = None
) -> SkillInfo:
    """Record that the user confirmed the scripts of skill ``name`` in ``scope``.

    The consent goes to the user's store (:mod:`orange_core.skills.consent`), bound to the folder's
    current :func:`~orange_core.skills.integrity.strict_tree_hash` (hidden files included); the skill
    folder is not written. Nothing is executed: a sandboxed runner may then run the scripts on
    request. Raises :class:`SkillNotFound` (no such skill / invalid name), :class:`SkillInvalid`
    (``SKILL.md`` invalid or a file is unreadable) and :class:`SkillUnsafeSource` (the folder
    contains symbolic links, which can point anywhere and so can never be confirmed).
    """
    scope = SkillScope(scope)
    library = _library_dir(scope, workspace)  # consent is the user's: allowed in read-only workspaces
    skill_dir = _skill_path(library, name, scope.value)
    if not (skill_dir / SKILL_FILE).is_file():
        raise SkillNotFound(
            f"no skill named {name!r} in the {scope.value} layer",
            details={"name": name, "layer": scope.value},
        )
    parse_skill_md(skill_dir)  # must be valid
    scan = scan_skill_files(skill_dir)
    if scan.has_symlinks:
        raise SkillUnsafeSource(
            "skills containing symbolic links cannot be confirmed",
            details={"name": name, "layer": scope.value},
        )
    try:
        digest = strict_tree_hash(skill_dir)
    except OSError as exc:
        raise SkillInvalid(
            f"cannot read every file of {skill_dir}: {exc}",
            details={"reason": SkipReason.UNREADABLE.value, "name": name, "error": type(exc).__name__},
        ) from exc
    record_consent(skill_dir, name=name, layer=scope.layer, files_sha256=digest)
    return get_skill(name, workspace, layer=scope.layer)
