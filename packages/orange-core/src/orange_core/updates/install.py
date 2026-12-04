"""What ``orange self update`` needs to install a release: is this Orange the installer's environment, the
release's own installer (checked against the release's ``SHA256SUMS``), and the installer command.

The update runs the TARGET release's ``install.sh`` (``scripts/build_release.sh`` puts it into every
release and lists it in ``SHA256SUMS``), so each version is installed by the installer that knows it. The
installer builds the new environment next to the running one and switches only after it works
(``packaging/install.sh``), so a failed update leaves the installed Orange as it was.
"""

from __future__ import annotations

import hashlib
import os
import sys
from pathlib import Path

import httpx

from orange_core.mirrors import install_record_path
from orange_core.paths import HomePaths, orange_home
from orange_core.updates.errors import (
    InstallerUnverified,
    ReleaseFileUnavailable,
    ReleaseNotInstallable,
    UpdateFeedNotFound,
    UpdateFeedUnavailable,
)
from orange_core.updates.feed import Release, fetch_release_file

__all__ = [
    "INSTALLER_NAME",
    "SUMS_NAME",
    "fetch_verified_installer",
    "installer_command",
    "is_installer_managed",
    "parse_sha256sums",
]

INSTALLER_NAME = "install.sh"
SUMS_NAME = "SHA256SUMS"


def is_installer_managed(*, prefix: str | os.PathLike[str] | None = None, home: Path | None = None) -> bool:
    """This Python runs in the environment ``packaging/install.sh`` made (``<ORANGE_HOME>/runtime/env``)
    and the installer's record exists: only then can ``orange self update`` replace it."""
    home = home if home is not None else orange_home(create=False)
    env = HomePaths(home).runtime_env
    here = Path(prefix if prefix is not None else sys.prefix)
    try:
        same = here.resolve() == env.resolve()
    except OSError:
        return False
    return same and install_record_path(home).is_file()


def parse_sha256sums(text: str) -> dict[str, str]:
    """``{file name: sha256}`` of a ``SHA256SUMS`` file (``<hex>  <name>``; a ``*`` before the name is
    the binary-mode marker of ``sha256sum``)."""
    sums: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2:
            continue
        digest, name = parts[0].lower(), parts[1].strip().lstrip("*")
        if len(digest) == 64 and all(c in "0123456789abcdef" for c in digest):
            sums[name] = digest
    return sums


def _release_file(release: Release, source: str, name: str, client: httpx.Client | None) -> bytes:
    """One file of the release folder; a failed download is :class:`ReleaseFileUnavailable` (the feed
    errors that :func:`fetch_release_file` raises would talk about the release list)."""
    try:
        return fetch_release_file(source, name, client=client)
    except (UpdateFeedNotFound, UpdateFeedUnavailable) as exc:
        details: dict[str, object] = {"version": release.version, "file": name, "source": source}
        for key in ("status", "reason", "error"):
            if key in exc.details:
                details[key] = exc.details[key]
        raise ReleaseFileUnavailable(
            f"{name} of release {release.version} could not be read: {exc.message}", details=details
        ) from exc


def fetch_verified_installer(release: Release, dest_dir: Path, *, client: httpx.Client | None = None) -> Path:
    """Download (or copy) the release's ``install.sh`` into ``dest_dir`` after checking it against the
    release's ``SHA256SUMS``. Raises :class:`ReleaseNotInstallable` / :class:`ReleaseFileUnavailable` /
    :class:`InstallerUnverified`."""
    if release.source is None:
        raise ReleaseNotInstallable(
            f"release {release.version} has no {SUMS_NAME}", details={"version": release.version}
        )
    sums_text = _release_file(release, release.source, SUMS_NAME, client).decode("utf-8", "replace")
    expected = parse_sha256sums(sums_text).get(INSTALLER_NAME)
    if expected is None:
        raise InstallerUnverified(
            f"{INSTALLER_NAME} is not listed in the {SUMS_NAME} of release {release.version}",
            details={"version": release.version, "reason": "not_listed"},
        )
    body = _release_file(release, release.source, INSTALLER_NAME, client)
    actual = hashlib.sha256(body).hexdigest()
    if actual != expected:
        raise InstallerUnverified(
            f"{INSTALLER_NAME} of release {release.version} does not match its {SUMS_NAME}",
            details={"version": release.version, "reason": "mismatch"},
        )
    dest_dir.mkdir(parents=True, exist_ok=True)
    path = dest_dir / INSTALLER_NAME
    path.write_bytes(body)
    os.chmod(path, 0o700)
    return path


def installer_command(
    installer: str | os.PathLike[str], *, version: str, source: str, mirror_args: list[str], lang: str
) -> list[str]:
    """``sh install.sh --force --version X --source S [mirror options] --lang en|zh``."""
    return [
        "sh",
        os.fspath(installer),
        "--force",
        "--version",
        version,
        "--source",
        source,
        *mirror_args,
        "--lang",
        "zh" if lang.lower().startswith("zh") else "en",
    ]
