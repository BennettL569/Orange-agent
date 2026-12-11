"""``.orange/kb.lock.json`` — pins knowledge packs, skills and the embedding model of a workspace
for reproducibility (plan §5.8, §5.20). ``embedder`` is the model the project index was built with
(see :meth:`~orange_core.kb.service.KnowledgeBase.lock`). It lives in git, so it is deterministic:
sorted keys, no timestamps, rewritten only when its content changes.

::

    {
      "schema_version": 1,
      "embedder": {"model_id": "local:qwen3-embedding-0.6b", "dimensions": 1024},   // or null
      "index": {"chunker": "md-heading-v2:800:100"},
      "packs": [{"layer": "project", "id": "fem-basics", "version": "1.2.0", "name": "...",
                 "path": "fem-basics", "content_sha256": "...", "license": "...", "source": "...",
                 "embedding_model": null}],
      "skills": [{"name": "novelty-check", "layer": "builtin", "content_sha256": "...",
                  "skill_version": "1", "builtin_orange_version": null, "builtin_sha256": null}]
    }
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field

from orange_core.kb.files import atomic_write_text

__all__ = [
    "LOCK_SCHEMA_VERSION",
    "KbLock",
    "LockedEmbedder",
    "LockedIndex",
    "LockedPack",
    "LockedSkill",
    "read_kb_lock",
    "render_kb_lock",
    "write_kb_lock",
]

log = logging.getLogger(__name__)

LOCK_SCHEMA_VERSION = 1


class LockedEmbedder(BaseModel):
    model_id: str
    dimensions: int


class LockedIndex(BaseModel):
    model_config = ConfigDict(extra="allow")

    chunker: str


class LockedPack(BaseModel):
    layer: str
    id: str
    version: str
    name: str = ""
    path: str
    """Pack folder relative to its layer root."""
    content_sha256: str | None
    """Tree hash of the pack (``None`` when a file of the pack could not be read)."""
    license: str = ""
    source: str = ""
    embedding_model: str | None = None


class LockedSkill(BaseModel):
    name: str
    layer: str
    content_sha256: str
    skill_version: str | None = None
    builtin_orange_version: str | None = None
    """For overridden builtins: the Orange version the builtin was copied from."""
    builtin_sha256: str | None = None
    """For overridden builtins: the builtin's tree hash when it was copied."""


class KbLock(BaseModel):
    model_config = ConfigDict(extra="allow")

    schema_version: int = LOCK_SCHEMA_VERSION
    embedder: LockedEmbedder | None = None
    index: LockedIndex
    packs: list[LockedPack] = Field(default_factory=list)
    skills: list[LockedSkill] = Field(default_factory=list)


def render_kb_lock(lock: KbLock) -> str:
    """Canonical text of a lock (stable ordering, trailing newline)."""
    data = lock.model_dump(mode="json")
    data["packs"] = sorted(data["packs"], key=lambda p: (p["layer"], p["id"], p["path"]))
    data["skills"] = sorted(data["skills"], key=lambda s: (s["name"], s["layer"]))
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def read_kb_lock(path: Path) -> KbLock | None:
    """Parse ``kb.lock.json`` (``None`` if missing or unreadable — it is regenerated on write)."""
    try:
        return KbLock.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable %s: %s", path, exc)
        return None


def write_kb_lock(path: Path, lock: KbLock) -> bool:
    """Write the lock if its canonical text changed; returns whether the file was written.

    Never overwrites (downgrades) an existing lock whose ``schema_version`` is newer than
    :data:`LOCK_SCHEMA_VERSION`: the file is kept, a warning logged and ``False`` returned."""
    text = render_kb_lock(lock)
    try:
        existing = path.read_text(encoding="utf-8")
    except (FileNotFoundError, UnicodeDecodeError):
        existing = None
    if existing is not None:
        try:
            raw = json.loads(existing)
        except ValueError:
            raw = None
        if isinstance(raw, dict):
            version = raw.get("schema_version")
            if isinstance(version, int) and not isinstance(version, bool) and version > LOCK_SCHEMA_VERSION:
                log.warning(
                    "not overwriting %s: its schema_version %s is newer than this Orange supports (%s)",
                    path,
                    version,
                    LOCK_SCHEMA_VERSION,
                )
                return False
        if existing == text:
            return False
    atomic_write_text(path, text)
    return True
