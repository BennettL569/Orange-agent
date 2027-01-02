"""Workspace archives: ``orange export`` and ``orange import`` (plan §5.2.1, §5.19).

Export
------
A portable zip of a workspace. Excluded (plan §5.1 / §5.19): ``.orange-cache/`` (rebuildable),
``references/pdf/`` and ``references/parsed/`` (third-party PDFs and extracted full text never leave the
machine in an export), ``experiments/*/code/`` (nested git repositories), in ``papers/*/build/`` the files of
the template (official ones belong to their publisher; the next build writes them again), ``.git/`` (unless
``include_git``), earlier exports (``*.orange.zip`` and their temporary files), lock files and
``.DS_Store``. Symbolic links are never followed or stored. The archive holds the workspace under one top
folder plus ``orange-export.json`` (manifest, :data:`MANIFEST_NAME`) at its root::

    {"format": 1, "exported_at": "…", "orange_version": "0.1.0", "root": "my-project", "files": 123,
     "excluded": [...], "workspace_id": "…", "name": "…", "schema_version": 1}

The default archive goes next to the workspace (its parent folder) when the command runs inside the
workspace, so exports never pile up inside the folder they archive.

Import
------
:func:`import_workspace` is the counterpart. It treats the archive as untrusted input:

* everything is checked before anything is written: the manifest (``format`` not newer than
  :data:`EXPORT_FORMAT`, a safe ``root``), ``<root>/orange.toml`` (its ``schema_version`` not newer than this
  Orange), and every member - absolute paths, drive letters, backslashes, NUL, ``..``, names outside the
  root, links / devices / anything that is not a plain file or folder, duplicates and names that collide
  case-insensitively or after Unicode normalisation are refused (``import.unsafe_member``, the reason codes
  are :data:`UNSAFE_REASONS`);
* the cache is never imported: members below ``<root>/.orange-cache/`` (any spelling that a case-insensitive
  file system treats as that name) are skipped - exports never contain it, and an archive must not pre-seed
  ``state.db``, chat sessions or indexes;
* size limits: the declared total (default 20 GiB), the member count, the compression ratio, and the bytes
  actually read - a member that yields more than it declared is a corrupt archive (zip bomb with lying
  headers); free disk space is checked first;
* files are written by Orange itself (never ``extractall``): default permissions, no mode bits from the
  archive;
* extraction happens in a temporary sibling of the destination; only a complete, validated, migrated and
  re-marked workspace is renamed into place. The destination must not exist or be an empty folder.

After extraction: an older ``schema_version`` is migrated forward (no backup: the archive is the backup),
the workspace id is kept unless this machine already knows it (registry entry, even with a missing folder;
a relocated cache) or a new one is asked for, every job that was still active is marked ``failed`` with
reason ``jobs.needs_restart`` (running jobs are never carried over, plan §5.19), ``workspace.imported`` is
recorded, a snapshot is taken (in a new git repository unless the archive brought its history), and the
workspace is registered.

Version history: a ``.git/`` folder in the archive (``orange export --include-git``) is kept, but treated
like ``git clone`` treats a remote repository - its objects and refs are kept, its configuration is not.
Orange runs git in every workspace (snapshots), and a repository's own configuration or hooks could make git
run programs (``core.fsmonitor``, filter drivers, ``include.path`` …), so :func:`_sanitize_repository`
rewrites ``.git/config`` with only the repository-format keys and removes hooks, alternates and per-worktree
configuration. With ``git=False`` (``orange import --no-git``) the history is dropped and no repository is
created.

The repository folder must be named exactly ``.git``. Any other name that a file system or git may treat as
``.git`` (:func:`_names_repository`: other letter case - the same folder on macOS's and Windows' default
case-insensitive file systems -, trailing dots or spaces, ignorable Unicode code points, the NTFS short name
``git~1``, an NTFS stream suffix) is refused (reason ``repository_name``): such a folder would escape the
sanitising and ``--no-git``, and the snapshot after the import would run git with the archive's own
configuration. A repository name anywhere below the top folder (a nested repository) is refused as well
(reason ``nested_repository``).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import stat
import tempfile
import unicodedata
import uuid
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from orange_core import __version__ as CORE_VERSION
from orange_core.clock import utcnow
from orange_core.errors import ConflictError, OrangeError, ValidationFailed
from orange_core.paths import CACHE_DIR_NAME

__all__ = [
    "BACKUP_EXCLUDED_PATTERNS",
    "CORRUPT_REASONS",
    "DEFAULT_MAX_BYTES",
    "EXCLUDED_PATTERNS",
    "EXPORT_FORMAT",
    "EXPORT_SUFFIX",
    "MANIFEST_NAME",
    "UNSAFE_REASONS",
    "ArchiveCorrupt",
    "ArchiveNewerVersion",
    "ArchiveTooLarge",
    "ArchiveUnsafeMember",
    "ArchiveUnsupportedFormat",
    "ExportResult",
    "ImportDestinationExists",
    "ImportResult",
    "NotAnExport",
    "NotEnoughSpace",
    "default_export_path",
    "export_workspace",
    "import_workspace",
    "is_excluded",
    "read_manifest",
]

log = logging.getLogger(__name__)

MANIFEST_NAME = "orange-export.json"
EXPORT_FORMAT = 1
EXPORT_SUFFIX = ".orange.zip"
EXCLUDED_PATTERNS = (
    ".orange-cache/",
    "references/pdf/",
    "references/parsed/",
    "experiments/*/code/",
    "papers/*/build/ (except main.* and sections/)",
    "data/.orange-staging-*/",
)
#: Also left out of the backups Orange makes itself (before an update, ``orange self backup``, before a
#: migration): registered datasets (often many GB; ``data/MANIFEST.sha256`` and ``DATASHEET.md`` stay as
#: the record to check them against), reproduction packages and writing packs (both rebuilt on demand).
#: A backup protects Orange's own files; the data stay in the workspace, which a backup never deletes.
BACKUP_EXCLUDED_PATTERNS = ("data/raw/", "data/processed/", "results/repro/", "papers/packs/")
_STAGING_PREFIX = ".orange-staging-"
_SKIP_NAMES = frozenset({".DS_Store", "Thumbs.db"})

#: Default limit of the uncompressed size of an archive that ``orange import`` accepts.
DEFAULT_MAX_BYTES = 20 * 1024**3
MAX_MEMBERS = 200_000
#: A member that expands more than this (and is larger than :data:`_RATIO_MIN_BYTES`) is refused.
MAX_COMPRESSION_RATIO = 1000
_RATIO_MIN_BYTES = 1024**2
_COPY_CHUNK = 1024 * 1024

#: ``details.reason`` codes of :class:`ArchiveUnsafeMember` (each has the catalog label
#: ``errors.import.unsafe_member.reason.<code>``).
UNSAFE_REASONS = (
    "nul",
    "backslash",
    "absolute",
    "drive",
    "parent",
    "bad_name",
    "outside_root",
    "nested_repository",
    "repository_name",
    "link",
    "special_file",
    "duplicate",
    "case_conflict",
    "encrypted",
    "file_folder_conflict",
)
#: ``details.reason`` codes of :class:`ArchiveCorrupt` for a damaged member
#: (labels ``errors.import.corrupt.reason.<code>``).
CORRUPT_REASONS = ("damaged", "size_mismatch")


# ============================================================================================
# errors
# ============================================================================================


class NotAnExport(ValidationFailed):
    """The file is a zip but not an ``orange export`` archive (no or an unreadable manifest)."""

    code = "import.not_an_export"


class ArchiveCorrupt(ValidationFailed):
    """The file is not a readable zip, or a member is damaged / larger than it declares."""

    code = "import.corrupt"


class ArchiveUnsupportedFormat(ValidationFailed):
    """The archive format is newer than this Orange understands."""

    code = "import.unsupported_format"


class ArchiveNewerVersion(ValidationFailed):
    """The archived workspace was written by a newer Orange (``schema_version``)."""

    code = "import.newer_version"


class ArchiveNewerEvents(ValidationFailed):
    """The archived event log was written by a newer Orange (envelope ``v``)."""

    code = "import.newer_events"


class ArchiveUnsafeMember(ValidationFailed):
    """A member could escape the destination or is not a plain file / folder (``details.reason``)."""

    code = "import.unsafe_member"


class ArchiveTooLarge(ValidationFailed):
    """The archive exceeds a size limit (``details.limit``)."""

    code = "import.too_large"


class NotEnoughSpace(OrangeError):
    code = "import.not_enough_space"
    http_status = 507


class ImportDestinationExists(ConflictError):
    """The destination folder exists and is not empty (imports never overwrite or merge)."""

    code = "import.destination_exists"


# ============================================================================================
# export
# ============================================================================================


@dataclass
class ExportResult:
    path: Path
    files: int = 0
    bytes: int = 0
    skipped_symlinks: list[str] = field(default_factory=list)
    excluded: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "files": self.files,
            "bytes": self.bytes,
            "skipped_symlinks": self.skipped_symlinks,
            "excluded": self.excluded,
        }


def is_excluded(
    rel: PurePosixPath, *, is_dir: bool, include_git: bool = False, without_data: bool = False
) -> bool:
    """Whether a workspace-relative path is left out of the export (``without_data``: of a backup,
    :data:`BACKUP_EXCLUDED_PATTERNS` too)."""
    parts = rel.parts
    if not parts:
        return False
    if parts[0] == ".orange-cache":
        return True
    if parts[:2] in (("references", "pdf"), ("references", "parsed")):
        return True
    if len(parts) >= 2 and parts[0] == "data" and parts[1].startswith(_STAGING_PREFIX):
        return True  # a data import that was interrupted (copied, not yet registered)
    if without_data and parts[:2] in (
        ("data", "raw"),
        ("data", "processed"),
        ("results", "repro"),
        ("papers", "packs"),
    ):
        return True
    if len(parts) >= 3 and parts[0] == "experiments" and parts[2] == "code":
        return True
    if len(parts) >= 4 and parts[0] == "papers" and parts[2] == "build" and parts[3] != "sections":
        return not parts[3].startswith("main.")  # a template file has no such name (papers/templatestore.py)
    if not include_git and ".git" in parts:
        return True
    name = parts[-1]
    if not is_dir and (
        name in _SKIP_NAMES
        or name == ".lock"
        or ((parts[0] == ".orange" or ".git" in parts) and name.endswith(".lock"))
    ):
        return True
    if not is_dir and _is_export_archive(name):
        return True
    return False


def _is_export_archive(name: str) -> bool:
    """An earlier export (``<name>.orange.zip``) or the temp file of one being written."""
    if name.endswith(EXPORT_SUFFIX):
        return True
    return name.startswith(".") and name.endswith(".tmp") and f"{EXPORT_SUFFIX}." in name


def default_export_path(root: Path, directory: Path | None = None) -> Path:
    """``<dir>/<workspace>-<UTC stamp>.orange.zip``. Without ``directory``: the current directory,
    or the workspace's parent folder when the current directory is inside the workspace."""
    stamp = utcnow().strftime("%Y%m%d-%H%M%S")
    if directory is None:
        cwd = Path.cwd().resolve()
        resolved = root.resolve()
        directory = resolved.parent if cwd == resolved or resolved in cwd.parents else cwd
    return directory / f"{root.name}-{stamp}{EXPORT_SUFFIX}"


def export_workspace(
    root: Path,
    out: Path,
    *,
    include_git: bool = False,
    manifest: dict[str, Any] | None = None,
    without_data: bool = False,
) -> ExportResult:
    """Write the zip atomically (temp file + rename) and return what was written. ``without_data``: a
    backup — registered datasets, reproduction packages and writing packs are left out too
    (:data:`BACKUP_EXCLUDED_PATTERNS`; listed in the manifest's ``excluded``)."""
    root = root.resolve()
    out = out.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    top = root.name or "workspace"
    result = ExportResult(
        path=out,
        excluded=[
            *EXCLUDED_PATTERNS,
            *(BACKUP_EXCLUDED_PATTERNS if without_data else ()),
            *([] if include_git else [".git/"]),
        ],
    )
    fd, tmp_name = tempfile.mkstemp(prefix=f".{out.name}.", suffix=".tmp", dir=out.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with zipfile.ZipFile(tmp, "w", compression=zipfile.ZIP_DEFLATED, strict_timestamps=False) as zf:
            for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
                here = Path(dirpath)
                rel_dir = (
                    PurePosixPath(here.relative_to(root).as_posix()) if here != root else PurePosixPath()
                )
                kept_dirs = []
                for name in sorted(dirnames):
                    full = here / name
                    rel = rel_dir / name
                    if full.is_symlink():
                        result.skipped_symlinks.append(rel.as_posix())
                        continue
                    if is_excluded(rel, is_dir=True, include_git=include_git, without_data=without_data):
                        continue
                    kept_dirs.append(name)
                dirnames[:] = kept_dirs
                for name in sorted(filenames):
                    full = here / name
                    rel = rel_dir / name
                    if full == out or full == tmp:
                        continue
                    if full.is_symlink():
                        result.skipped_symlinks.append(rel.as_posix())
                        continue
                    if is_excluded(rel, is_dir=False, include_git=include_git, without_data=without_data):
                        continue
                    if not full.is_file():
                        continue
                    try:
                        size = full.stat().st_size
                        zf.write(full, f"{top}/{rel.as_posix()}")
                    except FileNotFoundError:
                        # removed while the export ran (a temporary file of git's background
                        # maintenance or of another tool): it is not part of the workspace
                        continue
                    result.files += 1
                    result.bytes += size
            info = {
                "format": EXPORT_FORMAT,
                "exported_at": utcnow().replace(microsecond=0).isoformat(),
                "orange_version": CORE_VERSION,
                "root": top,
                "files": result.files,
                "excluded": result.excluded,
                **(manifest or {}),
            }
            zf.writestr(MANIFEST_NAME, json.dumps(info, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
        os.replace(tmp, out)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return result


# ============================================================================================
# import: validation
# ============================================================================================


@dataclass
class ImportResult:
    path: Path
    workspace_id: str
    name: str
    from_workspace_id: str | None = None
    id_reason: str | None = None
    """Why the id changed: ``requested`` (``--new-id``), ``registered`` (this machine knows the id)."""
    files: int = 0
    bytes: int = 0
    schema_version: int = 1
    migrated_from: int | None = None
    jobs_marked: list[str] = field(default_factory=list)
    git: str = "skipped"
    git_history: str = "none"
    """``none`` (the archive had no ``.git``), ``kept`` (its history was kept, with a safe configuration) or
    ``dropped`` (``git=False``, or the ``.git`` was not a folder)."""
    exported_at: str | None = None
    export_orange_version: str | None = None
    storage_warnings: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "path": str(self.path),
            "workspace_id": self.workspace_id,
            "name": self.name,
            "from_workspace_id": self.from_workspace_id,
            "id_changed": self.from_workspace_id is not None,
            "id_reason": self.id_reason,
            "files": self.files,
            "bytes": self.bytes,
            "schema_version": self.schema_version,
            "migrated_from": self.migrated_from,
            "jobs_marked": list(self.jobs_marked),
            "git": self.git,
            "git_history": self.git_history,
            "exported_at": self.exported_at,
            "export_orange_version": self.export_orange_version,
            "storage_warnings": list(self.storage_warnings),
        }


@dataclass(frozen=True)
class _Member:
    info: zipfile.ZipInfo
    rel: PurePosixPath
    is_dir: bool


def _unsafe(member: str, reason: str) -> ArchiveUnsafeMember:
    return ArchiveUnsafeMember(
        f"the archive member {member!r} is not allowed ({reason})",
        details={"member": member, "reason": reason},
    )


#: Code points HFS+ ignores in names (git's ``is_hfs_dotgit``): ``.g\u200cit`` is ``.git`` there.
_HFS_IGNORABLE = frozenset(
    [0x200C, 0x200D, 0x200E, 0x200F, *range(0x202A, 0x202F), *range(0x206A, 0x2070), 0xFEFF]
)


def _fold(name: str) -> str:
    """``name`` as a case-insensitive, normalising file system (or git's checks) may see it: NFC, without
    HFS-ignorable code points, cut at an NTFS stream suffix (``:``), without trailing dots and spaces
    (NTFS), case-folded."""
    text = unicodedata.normalize("NFC", name)
    text = "".join(ch for ch in text if ord(ch) not in _HFS_IGNORABLE)
    text = text.split(":", 1)[0].rstrip(". ")
    return text.casefold()


def _names_repository(name: str) -> bool:
    """Whether a file system or git may treat the path component ``name`` as ``.git`` (see the module
    docstring; ``git~1`` is the NTFS short name of ``.git``)."""
    return _fold(name) in (".git", "git~1")


def _names_cache(name: str) -> bool:
    return _fold(name) == CACHE_DIR_NAME


def _safe_component(name: str) -> bool:
    return (
        bool(name) and name not in (".", "..") and "/" not in name and "\\" not in name and "\x00" not in name
    )


def read_manifest(zf: zipfile.ZipFile) -> dict[str, Any]:
    """The parsed manifest of an export archive (raises :class:`NotAnExport` /
    :class:`ArchiveUnsupportedFormat`)."""
    try:
        info = zf.getinfo(MANIFEST_NAME)
    except KeyError:
        raise NotAnExport(
            f"the archive has no {MANIFEST_NAME}: it was not made by `orange export`",
            details={"manifest": MANIFEST_NAME},
        ) from None
    if info.file_size > 1024**2:
        raise NotAnExport("the archive manifest is implausibly large", details={"manifest": MANIFEST_NAME})
    try:
        data = json.loads(zf.read(info).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, zipfile.BadZipFile, OSError) as exc:
        raise NotAnExport(
            f"the archive manifest cannot be read: {type(exc).__name__}", details={"manifest": MANIFEST_NAME}
        ) from None
    if not isinstance(data, dict):
        raise NotAnExport("the archive manifest is not a JSON object", details={"manifest": MANIFEST_NAME})
    fmt = data.get("format")
    if not isinstance(fmt, int) or isinstance(fmt, bool) or fmt < 1:
        raise NotAnExport("the archive manifest has no valid format", details={"manifest": MANIFEST_NAME})
    if fmt > EXPORT_FORMAT:
        raise ArchiveUnsupportedFormat(
            f"the archive format {fmt} is newer than this Orange understands ({EXPORT_FORMAT}); update Orange",
            details={"format": fmt, "supported": EXPORT_FORMAT},
        )
    root = data.get("root")
    if not isinstance(root, str) or not _safe_component(root) or root.startswith("."):
        raise NotAnExport(
            "the archive manifest names no valid root folder", details={"manifest": MANIFEST_NAME}
        )
    return data


def name_fault(name: str) -> str | None:
    """Why no archive member may have this name (a ``details.reason`` of :class:`ArchiveUnsafeMember`), or ``None``:
    unpacked, it could land outside the folder the archive is unpacked into."""
    if "\x00" in name:
        return "nul"
    if "\\" in name:
        return "backslash"
    if name.startswith("/"):
        return "absolute"
    if len(name) >= 2 and name[1] == ":":
        return "drive"
    parts = name.rstrip("/").split("/")
    if any(p in ("", ".", "..") for p in parts):
        return "parent" if ".." in parts else "bad_name"
    return None


def _check_members(zf: zipfile.ZipFile, root: str, max_bytes: int) -> tuple[list[_Member], int]:
    """Validate every member; returns the members to write and their declared total size."""
    infos = zf.infolist()
    if len(infos) > MAX_MEMBERS:
        raise ArchiveTooLarge(
            f"the archive has {len(infos)} entries (limit {MAX_MEMBERS})",
            details={"members": len(infos), "limit": MAX_MEMBERS, "kind": "members"},
        )
    members: list[_Member] = []
    seen: set[str] = set()
    folded: dict[str, str] = {}
    total = 0
    for info in infos:
        name = info.filename
        if name == MANIFEST_NAME:
            continue
        if (fault := name_fault(name)) is not None:
            raise _unsafe(name, fault)
        rel_text = name.rstrip("/")
        parts = rel_text.split("/")
        if parts[0] != root:
            raise _unsafe(name, "outside_root")
        if len(parts) > 1 and parts[1] != ".git" and _names_repository(parts[1]):
            # ``.GIT`` is ``.git`` on a case-insensitive file system, but would escape the sanitising
            raise _unsafe(name, "repository_name")
        if any(_names_repository(p) for p in parts[2:]):
            # only the workspace's own repository (<root>/.git) may come along: git looks into nested
            # repositories (submodule status) and would use their configuration
            raise _unsafe(name, "nested_repository")
        mode = (info.external_attr >> 16) & 0xFFFF
        kind = stat.S_IFMT(mode)
        is_dir = info.is_dir()
        if kind and kind not in (stat.S_IFREG, stat.S_IFDIR):
            raise _unsafe(name, "link" if kind == stat.S_IFLNK else "special_file")
        if is_dir and kind == stat.S_IFREG:
            raise _unsafe(name, "special_file")
        if rel_text in seen:
            raise _unsafe(name, "duplicate")
        seen.add(rel_text)
        key = unicodedata.normalize("NFC", rel_text).casefold()
        other = folded.get(key)
        if other is not None and other != rel_text:
            raise _unsafe(name, "case_conflict")
        folded[key] = rel_text
        if info.flag_bits & 0x1:
            raise _unsafe(name, "encrypted")
        if len(parts) > 1 and _names_cache(parts[1]):
            continue  # the rebuildable cache is never imported (module docstring)
        if not is_dir:
            if info.file_size > _RATIO_MIN_BYTES and info.file_size > MAX_COMPRESSION_RATIO * max(
                info.compress_size, 1
            ):
                raise ArchiveTooLarge(
                    f"the archive member {name!r} expands too much",
                    details={"member": name, "kind": "ratio", "limit": MAX_COMPRESSION_RATIO},
                )
            total += info.file_size
            if total > max_bytes:
                raise ArchiveTooLarge(
                    f"the archive expands to more than {max_bytes} bytes",
                    details={"size": total, "limit": max_bytes, "kind": "size"},
                )
        members.append(
            _Member(info, PurePosixPath(*parts[1:]) if len(parts) > 1 else PurePosixPath(), is_dir)
        )
    # a member that is also the parent folder of another member
    files = {str(m.rel) for m in members if not m.is_dir}
    for m in members:
        parent = m.rel.parent
        while str(parent) not in ("", "."):
            if str(parent) in files:
                raise _unsafe(f"{root}/{m.rel}", "file_folder_conflict")
            parent = parent.parent
    if not any(str(m.rel) == "orange.toml" and not m.is_dir for m in members):
        raise NotAnExport(
            f"the archive has no {root}/orange.toml: it does not hold an Orange workspace",
            details={"manifest": MANIFEST_NAME, "root": root},
        )
    return members, total


def _archived_toml(zf: zipfile.ZipFile, root: str) -> dict[str, Any]:
    import tomllib

    info = zf.getinfo(f"{root}/orange.toml")
    if info.file_size > 1024**2:
        raise NotAnExport("the archived orange.toml is implausibly large", details={"root": root})
    try:
        return tomllib.loads(zf.read(info).decode("utf-8"))
    except (ValueError, UnicodeDecodeError, zipfile.BadZipFile, OSError) as exc:
        raise NotAnExport(
            f"the archived orange.toml cannot be read: {type(exc).__name__}", details={"root": root}
        ) from None


# ============================================================================================
# import: extraction and the steps after it
# ============================================================================================


def _write_member(zf: zipfile.ZipFile, member: _Member, target: Path) -> int:
    """Copy one member to ``target`` (new file, default permissions); refuse more bytes than declared."""
    declared = member.info.file_size
    written = 0
    try:
        with zf.open(member.info) as src, open(target, "xb") as dst:
            while True:
                chunk = src.read(_COPY_CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > declared:
                    raise ArchiveCorrupt(
                        f"the archive member {member.info.filename!r} is larger than it declares",
                        details={"member": member.info.filename, "reason": "size_mismatch"},
                    )
                dst.write(chunk)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, EOFError) as exc:
        raise ArchiveCorrupt(
            f"the archive member {member.info.filename!r} is damaged: {type(exc).__name__}",
            details={"member": member.info.filename, "reason": "damaged"},
        ) from None
    except OSError as exc:
        if "CRC" in str(exc) or "Bad" in str(exc):
            raise ArchiveCorrupt(
                f"the archive member {member.info.filename!r} is damaged",
                details={"member": member.info.filename, "reason": "damaged"},
            ) from None
        raise
    if written != declared:
        raise ArchiveCorrupt(
            f"the archive member {member.info.filename!r} is shorter than it declares",
            details={"member": member.info.filename, "reason": "size_mismatch"},
        )
    return written


def _extract(zf: zipfile.ZipFile, members: list[_Member], dest: Path) -> tuple[int, int]:
    files = 0
    size = 0
    for member in members:
        target = dest.joinpath(*member.rel.parts) if member.rel.parts else dest
        # defence in depth: the joined path stays inside dest
        if dest != target and dest not in target.parents:
            raise _unsafe(member.info.filename, "outside_root")
        if member.is_dir:
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.parent.is_symlink() or target.exists():
            raise _unsafe(member.info.filename, "duplicate")
        size += _write_member(zf, member, target)
        files += 1
    return files, size


#: ``.git/config`` keys kept by :func:`_sanitize_repository` (the repository format, nothing that runs code).
_SAFE_GIT_KEYS = {
    "core": frozenset(
        {
            "repositoryformatversion",
            "filemode",
            "logallrefupdates",
            "ignorecase",
            "precomposeunicode",
            "symlinks",
        }
    ),
    "extensions": frozenset({"objectformat", "compatobjectformat", "refstorage"}),
}
_GIT_SECTION_RE = re.compile(r"^\[\s*([A-Za-z0-9.-]+)\s*\]\s*(?:[#;].*)?$")
_GIT_KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9-]*)\s*=\s*([A-Za-z0-9._-]+)\s*(?:[#;].*)?$")


def _sanitize_repository(root: Path) -> None:
    """Make the ``.git`` folder of an imported workspace safe to run git in (see the module docstring):
    ``config`` is rewritten with only :data:`_SAFE_GIT_KEYS`, and ``hooks/``, ``config.worktree``,
    ``commondir`` and object alternates are removed."""
    git_dir = root / ".git"
    if not git_dir.is_dir() or git_dir.is_symlink():
        return
    kept: dict[str, dict[str, str]] = {"core": {}, "extensions": {}}
    config = git_dir / "config"
    if config.is_dir() and not config.is_symlink():
        shutil.rmtree(config)  # a folder where the configuration belongs: replaced below
    try:
        text = config.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    section: str | None = None
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line[0] in "#;":
            continue
        if line.startswith("["):
            header = _GIT_SECTION_RE.match(line)
            section = header.group(1).lower() if header is not None else None
            continue
        key = _GIT_KEY_RE.match(line)
        if section in kept and key is not None and key.group(1).lower() in _SAFE_GIT_KEYS[section]:
            kept[section][key.group(1).lower()] = key.group(2)
    kept["core"].setdefault("repositoryformatversion", "0")
    kept["core"]["bare"] = "false"
    lines = ["# rewritten by orange import: only the repository format was kept\n"]
    for name, values in kept.items():
        if values:
            lines.append(f"[{name}]\n")
            lines.extend(f"\t{k} = {v}\n" for k, v in values.items())
    config.write_text("".join(lines), encoding="utf-8")
    for rel in ("config.worktree", "commondir", "objects/info/alternates", "objects/info/http-alternates"):
        path = git_dir / rel
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    hooks = git_dir / "hooks"
    if hooks.exists():
        shutil.rmtree(hooks)
        hooks.mkdir()


def _id_known(workspace_id: str) -> bool:
    """This machine already knows the id: a registry entry (even with a missing folder: DBOS runs and
    orphan entries are keyed by it) or a relocated cache folder."""
    from orange_core.paths import home_paths
    from orange_core.workspace import list_registered_workspaces

    if any(w.id == workspace_id for w in list_registered_workspaces()):
        return True
    return home_paths(create=False).workspace_cache(workspace_id).exists()


def mark_active_jobs(ws: Any, *, actor: Any) -> list[str]:
    """Every active job → failed (``jobs.needs_restart``) and its open questions withdrawn, since nothing waits
    for the answers; returns the job ids."""
    try:
        from orange_core.explore.jobs import ACTIVE_STATES, JobService
        from orange_core.questions import QuestionService
    except ModuleNotFoundError:  # pragma: no cover - the engine ships with orange-core
        return []
    service, questions = JobService(ws), QuestionService(ws)
    marked: list[str] = []
    for job in service.list():
        if job.state in ACTIVE_STATES:
            service.set_state(job.id, "failed", reason="jobs.needs_restart", actor=actor)
            questions.cancel_open("job needs a restart", actor, job_id=job.id)
            marked.append(job.id)
    return sorted(marked)


def _free_space_ok(folder: Path, needed: int) -> bool:
    try:
        return shutil.disk_usage(folder).free >= needed + 64 * 1024**2
    except OSError:  # pragma: no cover - best effort
        return True


def import_workspace(
    archive: str | os.PathLike[str],
    dest: str | os.PathLike[str] | None = None,
    *,
    new_id: bool = False,
    max_bytes: int = DEFAULT_MAX_BYTES,
    git: bool = True,
    register: bool = True,
    actor: Any = None,
) -> ImportResult:
    """Restore a workspace from an ``orange export`` archive (see the module docstring).

    ``dest`` defaults to ``<cwd>/<root folder of the archive>``. ``git=False``: drop the archived version
    history and create no repository. Raises the ``import.*`` errors of this module; nothing is left behind
    when it fails.
    """
    from orange_core.config import SUPPORTED_SCHEMA_VERSION, config_schema_version, set_project_workspace_id
    from orange_core.events import Actor, NewEvent
    from orange_core.snapshots import snapshot
    from orange_core.workspace import (
        _git_init,
        detect_storage_warnings,
        open_workspace,
        register_workspace,
    )

    path = Path(archive).expanduser()
    if not path.is_file():
        raise ValidationFailed(f"{path} is not a file", details={"path": str(path)})
    try:
        zf = zipfile.ZipFile(path)
    except (zipfile.BadZipFile, OSError) as exc:
        raise ArchiveCorrupt(
            f"{path.name} is not a readable zip archive: {type(exc).__name__}", details={"file": path.name}
        ) from None
    with zf:
        manifest = read_manifest(zf)
        root_name = str(manifest["root"])
        members, total = _check_members(zf, root_name, max_bytes)
        repo_members = [m for m in members if m.rel.parts[:1] == (".git",)]
        git_history = "none"
        if repo_members:
            # a ``.git`` *file* would point git at a repository elsewhere: never kept
            usable = git and not any(m.rel == PurePosixPath(".git") and not m.is_dir for m in repo_members)
            git_history = "kept" if usable else "dropped"
            if not usable:
                members = [m for m in members if m.rel.parts[:1] != (".git",)]
                total -= sum(m.info.file_size for m in repo_members if not m.is_dir)
        raw = _archived_toml(zf, root_name)
        try:
            version = config_schema_version(raw)
        except OrangeError:
            raise NotAnExport("the archived orange.toml has no valid schema_version", details={}) from None
        if version > SUPPORTED_SCHEMA_VERSION:
            raise ArchiveNewerVersion(
                f"the archived workspace needs a newer Orange (format {version}; this version supports "
                f"{SUPPORTED_SCHEMA_VERSION})",
                details={"schema_version": version, "supported": SUPPORTED_SCHEMA_VERSION},
            )
        project = raw.get("project") if isinstance(raw.get("project"), dict) else {}
        archived_id = project.get("workspace_id")
        try:
            uuid.UUID(str(archived_id))
        except ValueError:
            raise NotAnExport("the archived orange.toml has no valid workspace_id", details={}) from None

        target = Path(dest).expanduser() if dest is not None else Path.cwd() / root_name
        target = target.absolute()
        if target.exists() and (not target.is_dir() or any(target.iterdir())):
            raise ImportDestinationExists(
                f"{target} already exists; choose an empty or new folder", details={"path": str(target)}
            )
        parent = target.parent
        parent.mkdir(parents=True, exist_ok=True)
        if not _free_space_ok(parent, total):
            raise NotEnoughSpace(
                f"not enough free disk space in {parent} for {total} bytes",
                details={"path": str(parent), "size": total},
            )
        staging = Path(tempfile.mkdtemp(prefix=f".{target.name}.importing-", dir=parent))
        try:
            files, size = _extract(zf, members, staging)
            # defence in depth: only the exact ``.git`` may be a repository folder (validated above)
            for entry in os.listdir(staging):
                if entry != ".git" and _names_repository(entry):
                    raise _unsafe(f"{root_name}/{entry}", "repository_name")
            from orange_core.events.envelope import ENVELOPE_VERSION
            from orange_core.events.store import probe_event_log_version

            archived_event_version = probe_event_log_version(staging / ".orange" / "events")
            if archived_event_version > ENVELOPE_VERSION:
                raise ArchiveNewerEvents(
                    f"the archived event log needs a newer Orange (envelope v{archived_event_version}; "
                    f"this version supports {ENVELOPE_VERSION})",
                    details={
                        "event_version": archived_event_version,
                        "supported_event_version": ENVELOPE_VERSION,
                    },
                )
            if git_history == "kept":
                _sanitize_repository(staging)
            result = ImportResult(
                path=parent.resolve() / target.name,
                workspace_id=str(archived_id),
                name=str(project.get("name") or root_name),
                files=files,
                bytes=size,
                schema_version=version,
                git_history=git_history,
                exported_at=manifest.get("exported_at")
                if isinstance(manifest.get("exported_at"), str)
                else None,
                export_orange_version=(
                    manifest.get("orange_version")
                    if isinstance(manifest.get("orange_version"), str)
                    else None
                ),
            )
            if version < SUPPORTED_SCHEMA_VERSION:
                from orange_core.migrations import apply_migrations

                apply_migrations(staging, version, SUPPORTED_SCHEMA_VERSION)
                result.migrated_from = version
                result.schema_version = SUPPORTED_SCHEMA_VERSION
            if new_id or _id_known(result.workspace_id):
                result.id_reason = "requested" if new_id else "registered"
                result.from_workspace_id = result.workspace_id
                result.workspace_id = str(uuid.uuid4())
                set_project_workspace_id(staging / "orange.toml", result.workspace_id)
            ws = open_workspace(staging, register=False, new_id=result.from_workspace_id is not None)
            if ws.read_only and ws.read_only_reason == "events":
                # the tail probe missed a newer event followed by current ones; the full replay caught it
                newer_version = ws.read_only_event_version
                ws.close()
                raise ArchiveNewerEvents(
                    f"the archived event log needs a newer Orange (envelope v{newer_version}; "
                    f"this version supports {ENVELOPE_VERSION})",
                    details={
                        "event_version": newer_version,
                        "supported_event_version": ENVELOPE_VERSION,
                    },
                )
            try:
                result.name = ws.name
                with ws.transaction():
                    result.jobs_marked = mark_active_jobs(ws, actor=Actor.system("import"))
                    data: dict[str, Any] = {
                        "workspace_id": result.workspace_id,
                        "archive": path.name,
                        "exported_at": result.exported_at,
                        "export_orange_version": result.export_orange_version,
                        "orange_version": CORE_VERSION,
                        "schema_version": result.schema_version,
                        "jobs_marked": result.jobs_marked,
                    }
                    if result.from_workspace_id:
                        data["from_workspace_id"] = result.from_workspace_id
                    if result.migrated_from is not None:
                        data["migrated_from"] = result.migrated_from
                    ws.commit(
                        NewEvent(
                            type="workspace.imported",
                            actor=actor or Actor.user("cli"),
                            subject=result.workspace_id,
                            data={k: v for k, v in data.items() if v is not None},
                        )
                    )
            finally:
                ws.close()
            # the cache was built in the staging folder; it is rebuilt where the workspace ends up
            shutil.rmtree(staging / ".orange-cache", ignore_errors=True)
            if target.exists():
                target.rmdir()  # empty (checked above)
            os.replace(staging, target)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise
    result.path = target.resolve()
    if git:
        if (result.path / ".git").exists():
            result.git = "existing"
        else:
            result.git = _git_init(result.path)
        if result.git in ("initialized", "existing"):
            snapshot(result.path, f"Orange snapshot: imported from {path.name}")
    if register:
        register_workspace(result.workspace_id, result.path, result.name)
    result.storage_warnings = detect_storage_warnings(result.path)
    return result
