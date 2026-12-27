"""Environment-lock file names and the pinned-requirements check (pure; used by the importer and repro).

A lock file pins a whole environment (``uv.lock``, ``pixi.lock``, …). ``requirements.txt`` counts
only when every package is pinned to an exact version or a direct URL that fixes the code (an
``http(s)://`` URL, or a ``git+http(s)://`` / ``git+ssh://`` URL pinned to a full 40-hex commit);
``environment.yml`` / ``environment.yaml`` describe an environment but need not pin it, so they are
never auto-detected.
"""

from __future__ import annotations

import re

__all__ = [
    "ENVIRONMENT_NAMES",
    "LOCK_NAMES",
    "is_env_lock_name",
    "is_pinned_requirements",
]

#: Files that always pin a whole environment.
LOCK_NAMES = (
    "uv.lock",
    "pixi.lock",
    "pylock.toml",
    "poetry.lock",
    "pdm.lock",
    "Pipfile.lock",
    "conda-lock.yml",
    "conda-lock.yaml",
    "Manifest.toml",
    "renv.lock",
)
#: Files that describe an environment but need not pin it.
ENVIRONMENT_NAMES = ("requirements.txt", "environment.yml", "environment.yaml")

_COMMENT_RE = re.compile(r"\s+#.*$")
_HASH_RE = re.compile(r"\s+--hash=\S+")
_PINNED_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*\s*(\[[^\]]*\])?\s*(===?\s*[^\s*;,#]+|@\s*(?P<url>\S+))\s*(;.*)?$"
)
#: A direct URL pins only when it is ``http(s)://…``, or ``git+https://`` / ``git+http://`` /
#: ``git+ssh://`` ending in ``@<40 hex>`` (an optional ``#…`` fragment may follow). Schemes are
#: case-insensitive; anything else (a branch, a relative path, ``file:``, ``git+file:``) is not pinned.
_URL_PINNED_RE = re.compile(
    r"(?:https?://\S+|git\+(?:https?|ssh)://\S*@[0-9a-fA-F]{40}(?:#\S*)?)",
    re.IGNORECASE,
)


def is_env_lock_name(name: str) -> bool:
    """True when ``name`` is exactly one of the known lock or environment file names."""
    return name in LOCK_NAMES or name in ENVIRONMENT_NAMES


def _line_pinned(line: str) -> bool:
    m = _PINNED_RE.match(line)
    if m is None:
        return False
    url = m.group("url")
    return True if url is None else _URL_PINNED_RE.fullmatch(url) is not None


def is_pinned_requirements(text: str) -> bool:
    """True when every requirement line pins an exact version (``==`` / ``===``) or a direct URL that
    fixes the code, and there is at least one. A URL pins only when it is ``http(s)://…`` or a
    ``git+https://`` / ``git+http://`` / ``git+ssh://`` URL ending in ``@<40 hex>`` (an optional ``#…``
    fragment may follow); a branch/tag, a relative path and ``file:`` / ``git+file:`` URLs do not pin.
    Includes (``-r`` / ``-c``), editables (``-e``) are not pinned; other ``--`` options (e.g.
    ``--index-url``) are ignored."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\\\n", " ")
    kept: list[str] = []
    for raw in text.split("\n"):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        line = _COMMENT_RE.sub("", line).strip()
        line = _HASH_RE.sub("", line).strip()
        if not line:
            continue
        if line.startswith(("-r", "-c", "-e", "--requirement", "--constraint", "--editable")):
            return False
        if line.startswith("--"):
            continue
        kept.append(line)
    return bool(kept) and all(_line_pinned(line) for line in kept)
