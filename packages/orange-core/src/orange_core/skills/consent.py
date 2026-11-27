"""The user's script consents (plan §5.17 item 9: skills with scripts need confirmation and are
never run automatically).

A consent must not live inside the skill folder: project skills are shared through git, so a cloned
repository could ship a "confirmed" record for its own scripts. Consents are therefore kept in the
user's Orange home, ``~/.orange/skill-consents.json``::

    {"schema_version": 1,
     "consents": {"/abs/resolved/skill/dir": {"name": "...", "layer": "project",
                                              "files_sha256": "...", "confirmed_at": "..."}}}

A consent is keyed by the skill folder's resolved path and bound to its
:func:`~orange_core.skills.integrity.strict_tree_hash` (every file, hidden ones included): any later
change to the folder — or moving it — needs a new confirmation. Writers serialise on
``skill-consents.json.lock``; the file is written atomically.
"""

from __future__ import annotations

import logging
from pathlib import Path

from pydantic import BaseModel, Field

from orange_core.clock import format_ts, utcnow
from orange_core.kb.files import atomic_write_text
from orange_core.paths import home_paths
from orange_core.skills.model import SkillLayer

__all__ = [
    "CONSENT_FILE",
    "ConsentStore",
    "ScriptConsent",
    "consent_key",
    "consent_path",
    "read_consents",
    "record_consent",
    "revoke_consent",
]

log = logging.getLogger(__name__)

CONSENT_FILE = "skill-consents.json"
_LOCK_TIMEOUT_S = 30.0


class ScriptConsent(BaseModel):
    """The user confirmed the scripts of one skill folder in exactly this state."""

    name: str
    layer: SkillLayer
    files_sha256: str
    confirmed_at: str


class ConsentStore(BaseModel):
    schema_version: int = 1
    consents: dict[str, ScriptConsent] = Field(default_factory=dict)

    def get(self, skill_dir: Path) -> ScriptConsent | None:
        return self.consents.get(consent_key(skill_dir))


def consent_path() -> Path:
    """``<orange home>/skill-consents.json``."""
    return home_paths().root / CONSENT_FILE


def consent_key(skill_dir: Path) -> str:
    return str(Path(skill_dir).resolve())


def read_consents() -> ConsentStore:
    """The consent store (empty when missing or unreadable — consent is then simply absent)."""
    path = consent_path()
    try:
        return ConsentStore.model_validate_json(path.read_bytes())
    except FileNotFoundError:
        return ConsentStore()
    except (OSError, ValueError) as exc:
        log.warning("ignoring unreadable skill consent store %s: %s", path, exc)
        return ConsentStore()


def _update(change: dict[str, ScriptConsent | None]) -> None:
    from filelock import FileLock

    path = consent_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with FileLock(str(path) + ".lock", timeout=_LOCK_TIMEOUT_S):
        store = read_consents()
        for key, value in change.items():
            if value is None:
                store.consents.pop(key, None)
            else:
                store.consents[key] = value
        store.consents = dict(sorted(store.consents.items()))
        atomic_write_text(path, store.model_dump_json(indent=1) + "\n")


def record_consent(skill_dir: Path, *, name: str, layer: SkillLayer, files_sha256: str) -> ScriptConsent:
    """Record that the user confirmed the scripts of ``skill_dir`` as hashed by ``files_sha256``."""
    consent = ScriptConsent(
        name=name, layer=layer, files_sha256=files_sha256, confirmed_at=format_ts(utcnow())
    )
    _update({consent_key(skill_dir): consent})
    return consent


def revoke_consent(skill_dir: Path) -> bool:
    """Forget the consent for ``skill_dir``; returns whether there was one."""
    key = consent_key(skill_dir)
    if key not in read_consents().consents:
        return False
    _update({key: None})
    return True
