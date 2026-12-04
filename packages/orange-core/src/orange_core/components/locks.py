"""Hash locks of the uv components and the definition fingerprint.

Each uv component's complete dependency set lives in ``content/components/locks/<lock>``, made by
``scripts/lock_components.py`` with ``uv pip compile --universal --generate-hashes --python-version
<python> --exclude-newer <cutoff>`` from the definition's top-level pins. The installer applies it with
``uv pip sync --require-hashes``, so every file is checked against its sha256 whichever index or mirror
serves it. :func:`lock_problems` is the offline consistency check (``lock_components.py --check`` and the
tests).
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from orange_core.components.definitions import RUNNER_PROTOCOL
from orange_core.components.model import ComponentSpec
from orange_core.resources import content_root

__all__ = [
    "fingerprint",
    "lock_path",
    "lock_problems",
    "lock_sha256",
    "locks_dir",
    "normalize_name",
    "parse_lock",
    "split_pin",
]

_REQ_RE = re.compile(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?:\[[^\]]*\])?==([^\s;\\]+)")


def locks_dir() -> Path:
    return content_root() / "components" / "locks"


def lock_path(spec: ComponentSpec) -> Path | None:
    return locks_dir() / spec.lock if spec.lock else None


def lock_sha256(spec: ComponentSpec) -> str | None:
    path = lock_path(spec)
    if path is None:
        return None
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def normalize_name(name: str) -> str:
    """PEP 503 name normalization."""
    return re.sub(r"[-_.]+", "-", name).lower()


def split_pin(requirement: str) -> tuple[str, str]:
    """``"torch==2.15.0"`` → ``("torch", "2.15.0")``; anything but an exact pin raises ``ValueError``."""
    m = _REQ_RE.match(requirement.strip())
    if m is None or requirement.strip()[m.end() :].strip():
        raise ValueError(f"not an exact pin: {requirement!r}")
    return normalize_name(m.group(1)), m.group(2)


def _entries(text: str) -> list[tuple[str, str, str]]:
    """``(name, version, whole entry text)`` of every requirement of a pip-compile output."""
    entries: list[tuple[str, str, str]] = []
    current: list[str] | None = None
    for line in text.splitlines():
        if line[:1].isspace():  # continuation: --hash lines, "# via" comments
            if current is not None:
                current.append(line)
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", "-")):  # header comments, global options
            continue
        if current is not None:
            entries.append(_finish(current))
        current = [line]
    if current is not None:
        entries.append(_finish(current))
    return entries


def _finish(lines: list[str]) -> tuple[str, str, str]:
    m = _REQ_RE.match(lines[0])
    whole = "\n".join(lines)
    if m is None:
        return ("", "", whole)
    return (normalize_name(m.group(1)), m.group(2), whole)


def parse_lock(text: str) -> dict[str, str]:
    """Normalized package name → locked version (several marker-specific entries keep the first)."""
    out: dict[str, str] = {}
    for name, version, _whole in _entries(text):
        if name:
            out.setdefault(name, version)
    return out


def lock_problems(spec: ComponentSpec, text: str | None = None) -> list[str]:
    """Why the lock of ``spec`` does not match its definition (empty: consistent)."""
    if spec.kind != "uv":
        return []
    path = lock_path(spec)
    if path is None:
        return [f"{spec.id}: no lock file in the definition"]
    if text is None:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            return [f"{spec.id}: cannot read {path}: {exc}"]
    problems: list[str] = []
    entries = _entries(text)
    if not entries:
        problems.append(f"{spec.id}: the lock lists no requirement")
    for name, _version, whole in entries:
        if not name:
            problems.append(f"{spec.id}: unparseable lock entry {whole.splitlines()[0]!r}")
        elif "--hash=sha256:" not in whole:
            problems.append(f"{spec.id}: {name} has no --hash")
    locked = parse_lock(text)
    for requirement in spec.requirements:
        try:
            name, version = split_pin(requirement)
        except ValueError as exc:
            problems.append(f"{spec.id}: {exc}")
            continue
        if locked.get(name) != version:
            problems.append(f"{spec.id}: {name}=={version} is locked as {locked.get(name)!r}")
    return problems


def fingerprint(spec: ComponentSpec) -> str:
    """sha256 over everything that pins an installation of ``spec`` (requirements, lock, model revisions
    and hashes, image and digest, runner protocol). A record with another fingerprint is ``outdated``."""
    data = {
        "id": spec.id,
        "kind": spec.kind,
        "version": spec.version,
        "python": spec.python,
        "requirements": list(spec.requirements),
        "lock": lock_sha256(spec),
        "models": [m.model_dump(mode="json") for m in spec.models],
        "model_download": spec.model_download,
        "runner_args": list(spec.runner_args),
        "docker": spec.docker.model_dump(mode="json", exclude={"env_override"}) if spec.docker else None,
        "protocol": RUNNER_PROTOCOL,
    }
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode("utf-8")).hexdigest()
