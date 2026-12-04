"""SHA-256 integrity manifest of the built-in venue profiles (plan §5.8: L0 knowledge is read-only,
versioned and checked with SHA-256 in M1; signatures follow in M2).

``content/kb-venues/SHA256SUMS.json``::

    {"algorithm": "sha256-lf-v1", "schema_version": 1,
     "files": {"tiers/ccf-a-ai-ml-conf.yaml": "<sha256 hex>", ...}}

covers every ``*.yaml`` / ``*.yml`` file below the built-in root (POSIX relative paths; the SHA-256 of
the file's bytes with CRLF line endings read as LF, so a git checkout with ``core.autocrlf`` verifies
the same as the wheel).
:class:`~orange_core.venues.loader.VenueRegistry` loads a built-in file only when its hash matches;
a modified or unlisted file is skipped and reported (``registry.problems``, ``orange doctor``).
Your own changes belong in the user layer (``~/.orange/venues/``) or the project layer
(``<workspace>/.orange/venues/``), which are never checked.

Regenerate the manifest after editing a built-in profile (CI fails while it is stale)::

    uv run python -m orange_core.venues.manifest          # write content/kb-venues/SHA256SUMS.json
    uv run python -m orange_core.venues.manifest --check  # exit 1 if it is out of date
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import sys
import tempfile
from pathlib import Path

from pydantic import BaseModel, Field

__all__ = [
    "HASH_ALGORITHM",
    "MANIFEST_FILE",
    "IntegrityReport",
    "builtin_profile_files",
    "check_integrity",
    "main",
    "read_manifest",
    "render_manifest",
    "sha256_bytes",
    "write_manifest",
]

log = logging.getLogger(__name__)

MANIFEST_FILE = "SHA256SUMS.json"
HASH_ALGORITHM = "sha256-lf-v1"


def sha256_bytes(data: bytes) -> str:
    """SHA-256 (hex) of ``data`` with CRLF line endings normalised to LF."""
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def builtin_profile_files(root: Path) -> dict[str, Path]:
    """``{relative posix path: path}`` of every profile file below ``root`` (sorted)."""
    root = Path(root)
    if not root.is_dir():
        return {}
    files = [p for ext in ("yaml", "yml") for p in root.rglob(f"*.{ext}") if p.is_file()]
    return {p.relative_to(root).as_posix(): p for p in sorted(files)}


def read_manifest(root: Path) -> dict[str, str] | None:
    """The shipped ``{relpath: sha256}`` map, or ``None`` when the manifest is missing or malformed."""
    path = Path(root) / MANIFEST_FILE
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable venue profile manifest %s: %s", path, exc)
        return None
    files = data.get("files") if isinstance(data, dict) else None
    if not isinstance(files, dict) or data.get("algorithm") != HASH_ALGORITHM:
        log.warning("ignoring venue profile manifest %s: unknown format", path)
        return None
    return {str(k): str(v) for k, v in files.items()}


def render_manifest(root: Path) -> str:
    """The manifest text for the profiles currently below ``root``."""
    files = {rel: sha256_bytes(path.read_bytes()) for rel, path in builtin_profile_files(root).items()}
    data = {"algorithm": HASH_ALGORITHM, "files": files, "schema_version": 1}
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def _atomic_write_text(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_manifest(root: Path | None = None) -> Path:
    """(Re)write ``SHA256SUMS.json`` for the profiles in ``root`` (default: ``content/kb-venues``)."""
    root = _default_root(root)
    path = root / MANIFEST_FILE
    _atomic_write_text(path, render_manifest(root))
    return path


class IntegrityReport(BaseModel):
    """Result of :func:`check_integrity` for one built-in root."""

    manifest: bool  # a readable manifest exists
    verified: list[str] = Field(default_factory=list)  # relpaths whose hash matches
    modified: list[str] = Field(default_factory=list)  # hash differs
    unlisted: list[str] = Field(default_factory=list)  # file present, not in the manifest
    missing: list[str] = Field(default_factory=list)  # in the manifest, file absent

    @property
    def ok(self) -> bool:
        return self.manifest and not (self.modified or self.unlisted or self.missing)

    def problems(self, root: Path) -> list[str]:
        """English problem lines (``registry.problems`` style)."""
        root = Path(root)
        if not self.manifest:
            return [f"{root / MANIFEST_FILE}: missing or unreadable; built-in venue profiles are unverified"]
        out = [
            f"{root / rel}: built-in profile modified since release (SHA-256 mismatch); not loaded"
            for rel in self.modified
        ]
        out += [
            f"{root / rel}: built-in profile not listed in {MANIFEST_FILE}; not loaded"
            for rel in self.unlisted
        ]
        out += [f"{root / rel}: listed in {MANIFEST_FILE} but missing" for rel in self.missing]
        return out


def check_integrity(root: Path, manifest: dict[str, str] | None = None) -> IntegrityReport:
    """Compare the profile files below ``root`` with its manifest (read when not given)."""
    root = Path(root)
    expected = manifest if manifest is not None else read_manifest(root)
    files = builtin_profile_files(root)
    if expected is None:
        return IntegrityReport(manifest=False)
    report = IntegrityReport(manifest=True)
    for rel, path in files.items():
        want = expected.get(rel)
        if want is None:
            report.unlisted.append(rel)
            continue
        try:
            actual = sha256_bytes(path.read_bytes())
        except OSError:
            actual = None
        (report.verified if actual == want else report.modified).append(rel)
    report.missing = sorted(rel for rel in expected if rel not in files)
    return report


def _default_root(root: Path | None) -> Path:
    if root is not None:
        return Path(root)
    from orange_core.resources import venues_root

    return venues_root()


def main(argv: list[str] | None = None) -> int:
    """Command line: regenerate (default) or ``--check`` the built-in venue profile manifest."""
    parser = argparse.ArgumentParser(prog="python -m orange_core.venues.manifest", description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=None, help="profiles folder (default: content/kb-venues)"
    )
    parser.add_argument("--check", action="store_true", help="only verify; exit 1 when out of date")
    args = parser.parse_args(argv)
    root = _default_root(args.root)
    expected = render_manifest(root)
    path = root / MANIFEST_FILE
    if args.check:
        try:
            current = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            current = ""
        if current != expected:
            print(
                f"{path} is out of date; run: uv run python -m orange_core.venues.manifest", file=sys.stderr
            )
            return 1
        print(f"{path} is up to date")
        return 0
    _atomic_write_text(path, expected)
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
