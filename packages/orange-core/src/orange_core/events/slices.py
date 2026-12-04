"""Projection slices (ARCHITECTURE.md §4).

Each domain module registers a *slice* of the projected state::

    register_slice(
        "points",
        initial=dict,                                   # fresh state factory
        reducers={"point.created": on_created, ...},    # (state, event) -> None, mutate in place
        entity_rows=lambda s: (EntityRow(kind="point", id=p.id, ...) for p in s.values()),
    )

Rules for reducers: pure (no I/O, no clock, no randomness — use ``event.ts``), deterministic, and
tolerant of events they do not understand. Every replay hands reducers freshly parsed events, so a
reducer may keep references into ``event.data`` in its slice and mutate them later without
affecting the log, other readers or a later rebuild (all slices of one pass do share the same event
object, though — copy before mutating something another slice may also have stored). Event types no slice handles are ignored, so newer logs
remain readable (forward compatibility). The special reducer key ``"*"`` receives every event.

``entity_rows`` (optional) exposes the slice as rows of ``.orange-cache/state.db`` for SQL queries.

Rollbacks (``workspace.rolled_back``, :mod:`orange_core.events.rollback`): events that a rollback voided
are applied only to slices registered with ``keep_on_rollback=True`` - facts that a rollback must not
undo, such as display-id counters (an id is never handed out twice) and money spent (budget).
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, Field

from orange_core.events.envelope import Event

__all__ = [
    "WILDCARD",
    "EntityRow",
    "ProjectionError",
    "Reducer",
    "SliceSpec",
    "StateContainer",
    "register_slice",
    "registered_slices",
    "unregister_slice",
]

log = logging.getLogger(__name__)

WILDCARD = "*"

Reducer = Callable[[Any, Event], None]


class EntityRow(BaseModel):
    """A row mirrored into ``state.db`` table ``entities``.

    ``updated_seq``: set it (from ``event.seq`` in the reducer) for an exact "last changed at" stamp.
    Left ``None``, the projector stamps the seq of the commit batch in which it saw the row change; a
    full mirror rewrite (rebuild, stale mirror after an upgrade or a crash) keeps the stamp of rows
    whose content did not change and stamps changed / new rows with the log head. Either way the
    stamp is ``>=`` the seq of the row's last change, so "changed since seq N" queries never miss a
    row (they may return a few extra after a full rewrite). ``(kind, id)`` must be unique across
    all slices.
    """

    kind: str
    id: str
    status: str | None = None
    revision: int = 0
    data: dict[str, Any] = Field(default_factory=dict)
    updated_seq: int | None = None


@dataclass(frozen=True)
class SliceSpec:
    name: str
    initial: Callable[[], Any]
    reducers: Mapping[str, Reducer]
    entity_rows: Callable[[Any], Iterable[EntityRow]] | None = None
    module: str | None = None
    keep_on_rollback: bool = False
    """Also apply events that a rollback voided (see the module docstring)."""

    def handles(self, event_type: str) -> bool:
        return event_type in self.reducers or WILDCARD in self.reducers


_registry: dict[str, SliceSpec] = {}


def register_slice(
    name: str,
    initial: Callable[[], Any],
    reducers: Mapping[str, Reducer],
    entity_rows: Callable[[Any], Iterable[EntityRow]] | None = None,
    *,
    keep_on_rollback: bool = False,
) -> SliceSpec:
    """Register (or re-register, e.g. on module reload) the slice ``name``.

    ``keep_on_rollback``: the slice also folds events that a rollback voided (counters, budget).

    Raises ``ValueError`` if a *different* module already registered the same name, or if the
    name is not a valid identifier (it becomes an attribute of :class:`StateContainer`).
    """
    if not name.isidentifier() or name.startswith("_"):
        raise ValueError(f"slice name must be a public identifier, got {name!r}")
    if name in {"last_seq", "errors", "names", "apply", "get", "slices"}:
        raise ValueError(f"slice name {name!r} is reserved")
    module = getattr(initial, "__module__", None)
    for r in reducers.values():
        module = getattr(r, "__module__", module)
        break
    existing = _registry.get(name)
    if existing is not None and existing.module != module:
        raise ValueError(f"slice {name!r} already registered by {existing.module}")
    spec = SliceSpec(
        name=name,
        initial=initial,
        reducers=dict(reducers),
        entity_rows=entity_rows,
        module=module,
        keep_on_rollback=keep_on_rollback,
    )
    _registry[name] = spec
    return spec


def unregister_slice(name: str) -> None:
    """Remove a slice (tests only)."""
    _registry.pop(name, None)


def registered_slices() -> dict[str, SliceSpec]:
    """Snapshot of the registry (name → spec)."""
    return dict(_registry)


@dataclass
class ProjectionError:
    """A reducer raised while applying an event (recorded instead of aborting the projection)."""

    seq: int
    event_type: str
    slice: str
    error: str


@dataclass(eq=False)
class StateContainer:
    """Projected state: one attribute (and key) per slice, plus ``last_seq``.

    ``state.points`` and ``state["points"]`` are the same object. The set of slices is fixed when the
    container is created (from the registry unless ``slices`` is given).
    """

    slices: Mapping[str, SliceSpec] = field(default_factory=registered_slices)
    strict: bool = False
    last_seq: int = 0
    errors: list[ProjectionError] = field(default_factory=list)

    def __post_init__(self) -> None:
        self.slices = dict(self.slices)
        self._states: dict[str, Any] = {name: spec.initial() for name, spec in self.slices.items()}
        self._kept: frozenset[str] = frozenset(n for n, spec in self.slices.items() if spec.keep_on_rollback)
        self._by_type: dict[str, list[tuple[str, Reducer]]] = {}
        self._wildcards: list[tuple[str, Reducer]] = []
        for name, spec in self.slices.items():
            for event_type, reducer in spec.reducers.items():
                if event_type == WILDCARD:
                    self._wildcards.append((name, reducer))
                else:
                    self._by_type.setdefault(event_type, []).append((name, reducer))

    # --- access -------------------------------------------------------------------------------
    def __getattr__(self, name: str) -> Any:
        states = self.__dict__.get("_states")
        if states is not None and name in states:
            return states[name]
        raise AttributeError(f"no projected slice {name!r} (registered: {sorted(states or {})})")

    def __getitem__(self, name: str) -> Any:
        try:
            return self._states[name]
        except KeyError:
            raise KeyError(f"no projected slice {name!r}") from None

    def __contains__(self, name: object) -> bool:
        return name in self._states

    def __iter__(self) -> Iterator[str]:
        return iter(self._states)

    def get(self, name: str, default: Any = None) -> Any:
        return self._states.get(name, default)

    def names(self) -> list[str]:
        return list(self._states)

    # --- folding ------------------------------------------------------------------------------
    def slices_for(self, event_type: str) -> set[str]:
        names = {n for n, _ in self._by_type.get(event_type, ())}
        names.update(n for n, _ in self._wildcards)
        return names

    def reset(self) -> None:
        """Back to the initial state of every slice (``last_seq`` 0), keeping this container object
        (used to replay the log in place after a rollback)."""
        self._states = {name: spec.initial() for name, spec in self.slices.items()}
        self.last_seq = 0
        self.errors = []

    def apply(self, event: Event, *, in_effect: bool = True) -> bool:
        """Apply one event (ignored if ``event.seq <= last_seq``); returns whether it was applied.

        ``in_effect=False`` (the event was voided by a rollback) applies it only to the slices
        registered with ``keep_on_rollback``; ``last_seq`` advances either way."""
        if event.seq <= self.last_seq:
            return False
        for name, reducer in (*self._by_type.get(event.type, ()), *self._wildcards):
            if not in_effect and name not in self._kept:
                continue
            try:
                reducer(self._states[name], event)
            except Exception as exc:
                if self.strict:
                    raise
                log.exception("reducer of slice %r failed on event #%d (%s)", name, event.seq, event.type)
                self.errors.append(
                    ProjectionError(event.seq, event.type, name, f"{type(exc).__name__}: {exc}")
                )
        self.last_seq = event.seq
        return True

    def apply_all(self, events: Iterable[Event]) -> list[Event]:
        return [e for e in events if self.apply(e)]
