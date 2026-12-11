"""What a skill folder really contains: script detection, the strict content hash, and the integrity
manifest of the builtin skills (plan §5.8 "L0 … M1 用 SHA-256 做校验", §5.17 item 9).

:func:`strict_tree_hash` covers **every** file of a skill folder — hidden files and ``__pycache__``
included, symbolic links recorded by their target — except the sidecar (``.orange-skill.json``) and
desktop clutter (``.DS_Store``, ``Thumbs.db``). It is the hash a script confirmation is bound to and
the hash shipped for each builtin skill in ``content/skills/SHA256SUMS.json``. (The lenient
:func:`orange_core.kb.files.tree_hash` that ignores hidden files is what an install copies and what
``kb.lock.json`` records; it must never be used for consent or integrity.) Unreadable entries raise
``OSError``: an unverifiable folder is never treated as verified.

Regenerate the builtin manifest after editing a seed skill::

    uv run python -m orange_core.skills.manifest          # write content/skills/SHA256SUMS.json
    uv run python -m orange_core.skills.manifest --check  # exit 1 if it is out of date
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

from orange_core.kb.files import atomic_write_text, sha256_file
from orange_core.skills.model import BUILTIN_MANIFEST_FILE, SIDECAR_FILE, SKILL_FILE

__all__ = [
    "HASH_ALGORITHM",
    "MAX_SCRIPT_FILES",
    "SCRIPT_SUFFIXES",
    "SkillFileScan",
    "builtin_skill_hashes",
    "is_script_file",
    "main",
    "read_builtin_manifest",
    "render_builtin_manifest",
    "scan_skill_files",
    "strict_tree_hash",
    "write_builtin_manifest",
]

log = logging.getLogger(__name__)

HASH_ALGORITHM = "orange-skill-tree-v1"
_CLUTTER = frozenset({".DS_Store", "Thumbs.db"})

SCRIPT_SUFFIXES = frozenset(
    {
        ".py", ".pyw", ".pyc", ".pyo", ".sh", ".bash", ".zsh", ".fish", ".ksh", ".csh", ".command", ".js",
        ".mjs", ".cjs", ".ts", ".rb", ".pl", ".php", ".lua", ".r", ".ps1", ".psm1", ".bat", ".cmd", ".vbs",
        ".applescript", ".scpt", ".exe", ".bin", ".so", ".dylib", ".dll", ".jar", ".wasm",
    }
)  # fmt: skip


# --- strict hash ------------------------------------------------------------------------------


def _strict_lines(directory: Path, prefix: str, out: list[str]) -> None:
    with os.scandir(directory) as it:  # OSError propagates: an unreadable folder is unverifiable
        entries = sorted(it, key=lambda e: e.name)
    for entry in entries:
        rel = f"{prefix}{entry.name}"
        if entry.name in _CLUTTER or rel == SIDECAR_FILE:
            continue
        if entry.is_symlink():
            out.append(f"{rel}\0symlink:{os.readlink(entry.path)}\n")
        elif entry.is_dir(follow_symlinks=False):
            _strict_lines(Path(entry.path), rel + "/", out)
        elif entry.is_file(follow_symlinks=False):
            out.append(f"{rel}\0{sha256_file(Path(entry.path))}\n")
        else:  # fifo, socket, device: never part of a legitimate skill
            out.append(f"{rel}\0special\n")


def strict_tree_hash(skill_dir: Path) -> str:
    """SHA-256 over every entry of ``skill_dir`` (see module docstring). Raises ``OSError``."""
    lines: list[str] = []
    _strict_lines(Path(skill_dir), "", lines)
    digest = hashlib.sha256(f"{HASH_ALGORITHM}\n".encode())
    digest.update("".join(sorted(lines)).encode("utf-8", "surrogateescape"))
    return digest.hexdigest()


# --- script detection -------------------------------------------------------------------------


#: Most script paths :func:`scan_skill_files` lists (a skill with more is still flagged ``has_scripts``).
MAX_SCRIPT_FILES = 200


@dataclass
class SkillFileScan:
    """Result of :func:`scan_skill_files`."""

    has_scripts: bool = False
    """Anything executable: a file below ``scripts/``, a script/binary suffix, an executable bit, a
    ``#!`` line, or a folder that could not be listed (its content is unknown)."""
    has_symlinks: bool = False
    """A symbolic link anywhere below the skill folder (it could point at anything)."""
    unreadable: bool = False
    """Some entry could not be listed or read."""
    script_files: list[str] = field(default_factory=list)
    """Skill-relative paths of the script files found, sorted and capped at :data:`MAX_SCRIPT_FILES`
    (for informed consent: the user sees exactly which files a confirmation covers)."""


def is_script_file(rel: str, path: Path) -> tuple[bool, bool]:
    """``(is_script, unreadable)`` for one regular file at skill-relative path ``rel``."""
    if rel.startswith("scripts/") or Path(rel).suffix.lower() in SCRIPT_SUFFIXES:
        return True, False
    try:
        if path.stat().st_mode & 0o111:
            return True, False
        with path.open("rb") as fh:
            return fh.read(2) == b"#!", False
    except OSError:
        return False, True


def scan_skill_files(skill_dir: Path) -> SkillFileScan:
    """Walk **all** of ``skill_dir`` (hidden files included, symlinks not followed)."""
    scan = SkillFileScan()
    stack: list[tuple[Path, str]] = [(Path(skill_dir), "")]
    while stack:
        directory, prefix = stack.pop()
        try:
            with os.scandir(directory) as it:
                entries = list(it)
        except OSError:
            scan.unreadable = True
            if prefix:  # an unlistable sub-folder may hold anything
                scan.has_scripts = True
            continue
        for entry in entries:
            rel = f"{prefix}{entry.name}"
            if entry.name in _CLUTTER or rel == SIDECAR_FILE:
                continue
            try:
                if entry.is_symlink():
                    scan.has_symlinks = True
                    continue
                if entry.is_dir(follow_symlinks=False):
                    stack.append((Path(entry.path), rel + "/"))
                    continue
                if not entry.is_file(follow_symlinks=False):
                    scan.has_scripts = True  # fifo / device / socket
                    continue
            except OSError:
                scan.unreadable = True
                continue
            is_script, unreadable = is_script_file(rel, Path(entry.path))
            scan.has_scripts = scan.has_scripts or is_script
            scan.unreadable = scan.unreadable or unreadable
            if is_script:
                scan.script_files.append(rel)
    scan.script_files = sorted(scan.script_files)[:MAX_SCRIPT_FILES]
    return scan


# --- builtin manifest -------------------------------------------------------------------------


def builtin_skill_hashes(root: Path) -> dict[str, str]:
    """``{folder name: strict_tree_hash}`` of every skill folder directly below ``root``."""
    hashes: dict[str, str] = {}
    for child in sorted(Path(root).iterdir(), key=lambda p: p.name):
        if child.is_dir() and not child.is_symlink() and (child / SKILL_FILE).is_file():
            hashes[child.name] = strict_tree_hash(child)
    return hashes


def render_builtin_manifest(hashes: dict[str, str]) -> str:
    data = {"algorithm": HASH_ALGORITHM, "schema_version": 1, "skills": dict(sorted(hashes.items()))}
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def read_builtin_manifest(root: Path) -> dict[str, str] | None:
    """The shipped ``{name: hash}`` map (``None`` if the manifest is missing or malformed)."""
    path = Path(root) / BUILTIN_MANIFEST_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable builtin skill manifest %s: %s", path, exc)
        return None
    skills = data.get("skills") if isinstance(data, dict) else None
    if not isinstance(skills, dict) or data.get("algorithm") != HASH_ALGORITHM:
        log.warning("ignoring builtin skill manifest %s: unknown format", path)
        return None
    return {str(k): str(v) for k, v in skills.items()}


def write_builtin_manifest(root: Path | None = None) -> Path:
    """(Re)write ``SHA256SUMS.json`` for the skills in ``root`` (default: ``content/skills``)."""
    if root is None:
        from orange_core.resources import skills_root

        root = skills_root()
    path = Path(root) / BUILTIN_MANIFEST_FILE
    atomic_write_text(path, render_builtin_manifest(builtin_skill_hashes(Path(root))))
    return path


def main(argv: list[str] | None = None) -> int:
    """Command line: regenerate (default) or ``--check`` the builtin skill manifest."""
    parser = argparse.ArgumentParser(prog="python -m orange_core.skills.manifest", description=__doc__)
    parser.add_argument("--root", type=Path, default=None, help="skills folder (default: content/skills)")
    parser.add_argument("--check", action="store_true", help="only verify; exit 1 when out of date")
    args = parser.parse_args(argv)
    root = args.root
    if root is None:
        from orange_core.resources import skills_root

        root = skills_root()
    expected = render_builtin_manifest(builtin_skill_hashes(root))
    path = Path(root) / BUILTIN_MANIFEST_FILE
    if args.check:
        try:
            current = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            current = ""
        if current != expected:
            print(
                f"{path} is out of date; run: uv run python -m orange_core.skills.manifest", file=sys.stderr
            )
            return 1
        print(f"{path} is up to date")
        return 0
    atomic_write_text(path, expected)
    print(f"wrote {path}")
    return 0
