"""Event sourcing for workspaces (ARCHITECTURE.md §4).

* :mod:`~orange_core.events.envelope` — :class:`Actor`, :class:`NewEvent`, :class:`Event`
* :mod:`~orange_core.events.store` — :class:`EventStore` (append-only monthly JSONL, file lock, idempotency)
* :mod:`~orange_core.events.slices` — :func:`register_slice`, :class:`StateContainer`, :class:`EntityRow`
* :mod:`~orange_core.events.projection` — :class:`Projector` (replay + ``state.db`` mirror)
* :mod:`~orange_core.events.registry_modules` — :data:`SLICE_MODULES`, :func:`load_all_slices`

Importing this package registers the foundation slices ``workspace`` and ``counters``.
"""

from __future__ import annotations

from orange_core.events import foundation as _foundation  # noqa: F401  (registers foundation slices)
from orange_core.events.envelope import ENVELOPE_VERSION, EVENT_TYPE_RE, Actor, Event, NewEvent
from orange_core.events.foundation import WorkspaceMeta
from orange_core.events.projection import Projector, StateMirror
from orange_core.events.registry_modules import SLICE_MODULES, load_all_slices
from orange_core.events.slices import (
    WILDCARD,
    EntityRow,
    ProjectionError,
    SliceSpec,
    StateContainer,
    register_slice,
    registered_slices,
    unregister_slice,
)
from orange_core.events.store import EventLogCorrupted, EventLogLocked, EventStore

__all__ = [
    "ENVELOPE_VERSION",
    "EVENT_TYPE_RE",
    "SLICE_MODULES",
    "WILDCARD",
    "Actor",
    "EntityRow",
    "Event",
    "EventLogCorrupted",
    "EventLogLocked",
    "EventStore",
    "NewEvent",
    "ProjectionError",
    "Projector",
    "SliceSpec",
    "StateContainer",
    "StateMirror",
    "WorkspaceMeta",
    "load_all_slices",
    "register_slice",
    "registered_slices",
    "unregister_slice",
]
