"""Projection slice ``references`` (ARCHITECTURE.md §4: ``reference.*`` events are owned by the reference
library, :mod:`orange_core.references`).

``references/library.json`` stays the authoritative store of the library (plan §5.1); these events
record *who changed it and why* (the timeline, git snapshots, SSE updates of the web)::

    reference.added               subject=<citekey>  data={citekey, key, verified, method,
                                                          origin: identifier|title|point|manual,
                                                          points?: [point ids]}
    reference.confirmed           subject=<citekey>  data={citekey, key, note}
    reference.removed             subject=<citekey>  data={citekey, key}
    reference.retractions_checked subject=None       data={checked, newly_retracted: [citekeys],
                                                          unretracted: [citekeys], unknown, errors}
    reference.fulltext_fetched    subject=<citekey>  data={citekey, key, origin, chars, pages,
                                                          hidden_removed: {kind: count}}
    reference.imported            subject=None       data={format, sha256, total, citekeys,
                                                          duplicates, invalid}
    reference.verified            subject=None       data={verified: [citekeys],
                                                          not_verified: [citekeys], not_checked: int}

State (``ws.state.references``): :class:`ReferencesState` — counters, the citekeys confirmed by hand
(note, actor, time), the last retraction re-check, import and batch verification, and the origin of each
fetched full text. Reducers are tolerant of missing fields.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from orange_core.events import Event, register_slice

__all__ = [
    "EVENT_TYPES",
    "REFERENCE_ADDED",
    "REFERENCE_CONFIRMED",
    "REFERENCE_FULLTEXT_FETCHED",
    "REFERENCE_IMPORTED",
    "REFERENCE_REMOVED",
    "REFERENCE_RETRACTIONS_CHECKED",
    "REFERENCE_VERIFIED",
    "SLICE_NAME",
    "ReferencesState",
]

SLICE_NAME = "references"
REFERENCE_ADDED = "reference.added"
REFERENCE_CONFIRMED = "reference.confirmed"
REFERENCE_REMOVED = "reference.removed"
REFERENCE_RETRACTIONS_CHECKED = "reference.retractions_checked"
REFERENCE_FULLTEXT_FETCHED = "reference.fulltext_fetched"
REFERENCE_IMPORTED = "reference.imported"
REFERENCE_VERIFIED = "reference.verified"
EVENT_TYPES = (
    REFERENCE_ADDED,
    REFERENCE_CONFIRMED,
    REFERENCE_REMOVED,
    REFERENCE_RETRACTIONS_CHECKED,
    REFERENCE_FULLTEXT_FETCHED,
    REFERENCE_IMPORTED,
    REFERENCE_VERIFIED,
)


@dataclass
class ReferencesState:
    added: int = 0
    removed: int = 0
    confirmed: dict[str, dict[str, Any]] = field(default_factory=dict)
    """Citekey → ``{note, actor, ts, seq}`` of its manual confirmation."""
    last_retraction_check: dict[str, Any] | None = None
    """Data of the last ``reference.retractions_checked`` plus ``seq`` and ``ts``."""
    last_import: dict[str, Any] | None = None
    """Data of the last ``reference.imported`` plus ``seq`` and ``ts``."""
    last_verification: dict[str, Any] | None = None
    """Data of the last ``reference.verified`` plus ``seq`` and ``ts``."""
    fulltext: dict[str, str] = field(default_factory=dict)
    """Citekey → origin of its fetched full text (``arxiv_source``, ``arxiv_pdf``, ``oa_pdf``)."""


def _citekey(event: Event) -> str:
    value = event.data.get("citekey") or event.subject
    return value if isinstance(value, str) else ""


def _on_added(state: ReferencesState, event: Event) -> None:
    state.added += 1


def _on_confirmed(state: ReferencesState, event: Event) -> None:
    key = _citekey(event)
    if key:
        note = event.data.get("note")
        state.confirmed[key] = {
            "note": note if isinstance(note, str) else "",
            "actor": f"{event.actor.kind}:{event.actor.id}",
            "ts": event.ts.isoformat(),
            "seq": event.seq,
        }


def _on_removed(state: ReferencesState, event: Event) -> None:
    key = _citekey(event)
    state.removed += 1
    state.confirmed.pop(key, None)
    state.fulltext.pop(key, None)


def _on_retractions_checked(state: ReferencesState, event: Event) -> None:
    state.last_retraction_check = {**event.data, "seq": event.seq, "ts": event.ts.isoformat()}


def _on_fulltext(state: ReferencesState, event: Event) -> None:
    key = _citekey(event)
    origin = event.data.get("origin")
    if key and isinstance(origin, str):
        state.fulltext[key] = origin


def _on_imported(state: ReferencesState, event: Event) -> None:
    citekeys = event.data.get("citekeys")
    if isinstance(citekeys, list):
        state.added += len(citekeys)
    state.last_import = {**event.data, "seq": event.seq, "ts": event.ts.isoformat()}


def _on_verified(state: ReferencesState, event: Event) -> None:
    state.last_verification = {**event.data, "seq": event.seq, "ts": event.ts.isoformat()}


register_slice(
    SLICE_NAME,
    initial=ReferencesState,
    reducers={
        REFERENCE_ADDED: _on_added,
        REFERENCE_CONFIRMED: _on_confirmed,
        REFERENCE_REMOVED: _on_removed,
        REFERENCE_RETRACTIONS_CHECKED: _on_retractions_checked,
        REFERENCE_FULLTEXT_FETCHED: _on_fulltext,
        REFERENCE_IMPORTED: _on_imported,
        REFERENCE_VERIFIED: _on_verified,
    },
)

from orange_core.references.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
