"""Foundation-owned slices: ``workspace`` (identity / config history) and ``counters`` (display ids).

Event types owned here (ARCHITECTURE.md §4):

``workspace.initialized``
    ``data = {workspace_id, name, locale, schema_version, orange_version}``; written once by
    :func:`orange_core.workspace.init_workspace`.
``config.changed``
    ``data = {changed: [dotted keys], source: "api" | "file"}``; written by
    ``Workspace.save_config`` / ``Workspace.reload_config``.

Counters: every event whose type ends in ``.created`` and whose ``data.display_id`` is a display id
(``P0007``) raises ``counters["P"]`` to at least 7. Allocation itself happens in
``Workspace.allocate_display_id``.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime

from orange_core.events.envelope import Event
from orange_core.events.slices import EntityRow, register_slice
from orange_core.ids import DISPLAY_ID_RE

__all__ = ["WorkspaceMeta"]


@dataclass
class WorkspaceMeta:
    """State of the ``workspace`` slice."""

    initialized: bool = False
    workspace_id: str | None = None
    name: str | None = None
    locale: str | None = None
    initialized_at: datetime | None = None
    schema_version: int | None = None
    config_revision: int = 0
    """+1 per ``config.changed`` event."""
    last_config_change: dict = field(default_factory=dict)
    """``data`` of the latest ``config.changed`` event plus its ``seq`` and ``ts``."""


def _on_initialized(state: WorkspaceMeta, event: Event) -> None:
    data = event.data
    state.initialized = True
    state.workspace_id = data.get("workspace_id", state.workspace_id)
    state.name = data.get("name", state.name)
    state.locale = data.get("locale", state.locale)
    state.schema_version = data.get("schema_version", state.schema_version)
    state.initialized_at = event.ts


def _on_config_changed(state: WorkspaceMeta, event: Event) -> None:
    state.config_revision += 1
    state.last_config_change = {**copy.deepcopy(event.data), "seq": event.seq, "ts": event.ts.isoformat()}
    name = event.data.get("name")
    if isinstance(name, str):
        state.name = name


def _workspace_rows(state: WorkspaceMeta) -> Iterator[EntityRow]:
    if state.workspace_id:
        yield EntityRow(
            kind="workspace",
            id=state.workspace_id,
            status="active" if state.initialized else "unknown",
            revision=state.config_revision,
            data={
                "name": state.name,
                "locale": state.locale,
                "schema_version": state.schema_version,
                "initialized_at": state.initialized_at.isoformat() if state.initialized_at else None,
            },
        )


def _bump_counter(counters: dict[str, int], event: Event) -> None:
    if not event.type.endswith(".created"):
        return
    display_id = event.data.get("display_id")
    if not isinstance(display_id, str):
        return
    m = DISPLAY_ID_RE.match(display_id)
    if m is None:
        return
    prefix, number = m.group("prefix"), int(m.group("number"))
    if number > counters.get(prefix, 0):
        counters[prefix] = number


register_slice(
    "workspace",
    initial=WorkspaceMeta,
    reducers={"workspace.initialized": _on_initialized, "config.changed": _on_config_changed},
    entity_rows=_workspace_rows,
)

register_slice("counters", initial=dict, reducers={"*": _bump_counter})
