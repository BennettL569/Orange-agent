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
    "looks_like_env_lock",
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

#: Other names a lock goes by: ``cpu.lock``, ``conda-linux-64.lock``, ``gpu-lock.txt``,
#: ``requirements-dev.txt``, ``environment_cuda.yml``, ``deps.freeze``.
_LOCK_LIKE_RE = re.compile(
    r".+\.(?:lock|freeze)|(?:.*[._-])?lock\.(?:txt|ya?ml|json|toml)|(?:.*[._-])?requirements(?![a-z]).*\.txt"
    r"|(?:.*[._-])?environment(?![a-z]).*\.ya?ml|pylock\..+\.toml",
    re.IGNORECASE,
)

_COMMENT_RE = re.compile(r"(^|\s+)#.*$")
#: ``--hash=…`` options count only at the end of a requirement (where pip reads them).
_HASHES_RE = re.compile(r"(\s+--hash(?:=|\s+)\w+:[0-9A-Fa-f]+)+$")
#: Options that change where packages come from, not which ones are installed. With exactly one value:
_VALUE_OPTIONS = frozenset(
    {"--index-url", "--extra-index-url", "--find-links", "--trusted-host", "--no-binary", "--only-binary"}
)
#: … and without one.
_PLAIN_OPTIONS = frozenset({"--no-index", "--prefer-binary", "--require-hashes", "--pre"})
_PINNED_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]*\s*(\[[^\]]*\])?\s*(===?\s*[A-Za-z0-9][A-Za-z0-9.!+_-]*|@\s*(?P<url>\S+))\s*(;.*)?$"
)
#: A direct URL pins only when it is ``http(s)://…``, or ``git+https://`` / ``git+http://`` /
#: ``git+ssh://`` whose path ends in ``@<40 hex>`` (an optional ``#…`` fragment may follow; a commit id
#: inside the fragment or a query pins nothing). Schemes are case-insensitive; anything else (a branch, a relative path, ``file:``, ``git+file:``) is not pinned.
_URL_PINNED_RE = re.compile(
    r"(?:https?://\S+|git\+(?:https?|ssh)://[^\s/#?]+/[^\s#?]*@[0-9a-fA-F]{40}(?:#\S*)?)",
    re.IGNORECASE,
)


def is_env_lock_name(name: str) -> bool:
    """True when ``name`` is exactly one of the known lock or environment file names."""
    return name in LOCK_NAMES or name in ENVIRONMENT_NAMES


def looks_like_env_lock(name: str) -> bool:
    """True when ``name`` is a known name or one of the usual variants of it."""
    return is_env_lock_name(name) or _LOCK_LIKE_RE.fullmatch(name) is not None


def _line_pinned(line: str) -> bool:
    m = _PINNED_RE.match(line)
    if m is None:
        return False
    url = m.group("url")
    return True if url is None else _URL_PINNED_RE.fullmatch(url) is not None


def _logical_lines(text: str) -> list[str]:
    """The lines as pip reads them: every Unicode line end counts, a trailing ``\\`` continues the line,
    and a comment line never continues (what follows it is a requirement of its own)."""
    out: list[str] = []
    open_line: str | None = None
    for line in text.splitlines():
        comment = _COMMENT_RE.match(line) is not None
        if line.endswith("\\") and not comment:
            open_line = (open_line or "") + line.strip("\\")
            continue
        out.append((open_line or "") + (f" {line}" if comment else line))
        open_line = None
    if open_line is not None:
        out.append(open_line)
    return out


def _harmless_option(line: str) -> bool:
    """One known option alone on its line; pip also accepts abbreviations and several options per line
    (``--no-index -e .``), so anything else is treated as not pinned."""
    if line in _PLAIN_OPTIONS:
        return True
    m = re.fullmatch(r"(--[a-z-]+)(?:=|\s+)([^\s-]\S*)", line)
    return m is not None and m.group(1) in _VALUE_OPTIONS


def is_pinned_requirements(text: str) -> bool:
    """True when every requirement line pins an exact version (``==`` / ``===``) or a direct URL that
    fixes the code, and there is at least one. A URL pins only when it is ``http(s)://…`` or a
    ``git+https://`` / ``git+http://`` / ``git+ssh://`` URL ending in ``@<40 hex>`` (an optional ``#…``
    fragment may follow); a branch/tag, a relative path and ``file:`` / ``git+file:`` URLs do not pin.
    Includes (``-r`` / ``-c``), editables (``-e``), environment variables (``${NAME}``) and every line
    this function does not fully understand are not pinned; a source option alone on its line (e.g.
    ``--index-url URL``) is ignored."""
    kept: list[str] = []
    for raw in _logical_lines(text):
        line = _COMMENT_RE.sub("", raw).strip()
        if not line:
            continue
        if "${" in line:
            return False
        if line.startswith("-"):
            if not _harmless_option(line):
                return False
            continue
        line = _HASHES_RE.sub("", line)
        if any(word.startswith("-") for word in line.split()):
            return False
        kept.append(line)
    return bool(kept) and all(_line_pinned(line) for line in kept)
