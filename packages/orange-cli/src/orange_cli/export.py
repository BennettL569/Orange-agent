"""``orange export``: a portable zip of a workspace, built locally with orange_core only.

Excluded (plan §5.1 / §5.19): ``.orange-cache/`` (rebuildable), ``references/pdf/`` and
``references/parsed/`` (third-party PDFs and extracted full text never leave the machine in an
export), ``experiments/*/code/`` (nested git repositories), ``.git/`` (unless ``include_git``),
earlier exports (``*.orange.zip`` and their temporary files), lock files and ``.DS_Store``.
Symbolic links are never followed or stored. The archive holds the workspace under one top folder
plus ``orange-export.json`` (manifest) at its root.

The default archive goes next to the workspace (its parent folder) when the command runs inside the
workspace, so exports never pile up inside the folder they archive.
"""

from __future__ import annotations

import json
import os
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from orange_core import __version__ as CORE_VERSION
from orange_core.clock import utcnow

__all__ = [
    "EXCLUDED_PATTERNS",
    "MANIFEST_NAME",
    "ExportResult",
    "default_export_path",
    "export_workspace",
    "is_excluded",
]

MANIFEST_NAME = "orange-export.json"
EXPORT_FORMAT = 1
EXPORT_SUFFIX = ".orange.zip"
EXCLUDED_PATTERNS = (".orange-cache/", "references/pdf/", "references/parsed/", "experiments/*/code/")
_SKIP_NAMES = frozenset({".DS_Store", "Thumbs.db"})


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


def is_excluded(rel: PurePosixPath, *, is_dir: bool, include_git: bool = False) -> bool:
    """Whether a workspace-relative path is left out of the export."""
    parts = rel.parts
    if not parts:
        return False
    if parts[0] == ".orange-cache":
        return True
    if parts[:2] in (("references", "pdf"), ("references", "parsed")):
        return True
    if len(parts) >= 3 and parts[0] == "experiments" and parts[2] == "code":
        return True
    if not include_git and ".git" in parts:
        return True
    name = parts[-1]
    if not is_dir and (
        name in _SKIP_NAMES or name == ".lock" or (parts[0] == ".orange" and name.endswith(".lock"))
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
) -> ExportResult:
    """Write the zip atomically (temp file + rename) and return what was written."""
    root = root.resolve()
    out = out.expanduser().resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    top = root.name or "workspace"
    result = ExportResult(path=out, excluded=list(EXCLUDED_PATTERNS) + ([] if include_git else [".git/"]))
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
                    if is_excluded(rel, is_dir=True, include_git=include_git):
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
                    if is_excluded(rel, is_dir=False, include_git=include_git):
                        continue
                    if not full.is_file():
                        continue
                    zf.write(full, f"{top}/{rel.as_posix()}")
                    result.files += 1
                    result.bytes += full.stat().st_size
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
