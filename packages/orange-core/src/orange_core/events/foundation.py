"""Foundation-owned slices: ``workspace`` (identity / config history) and ``counters`` (display ids).

Event types owned here (ARCHITECTURE.md §4):

``workspace.initialized``
    ``data = {workspace_id, name, locale, schema_version, orange_version}``; written once by
    :func:`orange_core.workspace.init_workspace`.
``config.changed``
    ``data = {changed: [dotted keys], source: "api" | "file"}``; written by
    ``Workspace.save_config`` / ``Workspace.reload_config``.
``workspace.imported``
    ``data = {workspace_id, from_workspace_id?, archive, exported_at, export_orange_version, orange_version,
    schema_version, migrated_from?, jobs_marked}``; written once by ``orange import``
    (:func:`orange_core.archive.import_workspace`). A changed id replaces the initialised one.
``workspace.id_changed``
    ``data = {workspace_id, from_workspace_id, jobs_marked, orange_version}``; written by ``orange workspace
    new-id`` in a copied folder (:func:`orange_core.new_id.give_new_id`). Replaces the initialised id.
``workspace.migrated``
    ``data = {from, to, steps, backup, orange_version}``; written by ``orange migrate``
    (:func:`orange_core.migrations.migrate_workspace`).
``workspace.rolled_back``
    ``data = {to_commit, to_seq, before_commit, effective}``; written by a rollback to an automatic
    snapshot (:func:`orange_core.history.rollback`). The projection rule is in
    :mod:`orange_core.events.rollback`.
``workspace.judgement_claimed``
    ``data = {mine}``; the user's answer to whose the opinions from before an import are
    (:func:`orange_core.explore.judgement.claim`). It changes the ``authorship`` slice, which also keeps
    folding events a rollback voided: who wrote a sentence is a fact a rollback does not change.

The ``counters`` slice keeps folding events a rollback voided (``keep_on_rollback``): a display id is
never handed out twice.

Counters: every event whose type ends in ``.created`` (or is one of ``_ALSO_NEW``) and whose
``data.display_id`` is a display id (``P0007``) raises ``counters["P"]`` to at least 7. Allocation itself
happens in ``Workspace.allocate_display_id``.
"""

from __future__ import annotations

import copy
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime

from orange_core.events.envelope import Event
from orange_core.events.slices import EntityRow, register_slice
from orange_core.ids import DISPLAY_ID_RE

__all__ = ["Authorship", "WorkspaceMeta"]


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
    imported: dict = field(default_factory=dict)
    """``data`` of the ``workspace.imported`` event (with ``seq`` / ``ts``), when the workspace was imported."""
    migrations: list = field(default_factory=list)
    """``data`` of every ``workspace.migrated`` event (with ``seq`` / ``ts``)."""
    last_rollback: dict = field(default_factory=dict)
    """``data`` of the latest ``workspace.rolled_back`` event without ``effective`` (with ``seq`` / ``ts``)."""


@dataclass
class Authorship:
    """State of the ``authorship`` slice: which opinions in the project are the user's own
    (:func:`orange_core.points.ratings.is_mine`)."""

    imported_seq: int = 0
    """``seq`` of the last ``workspace.imported`` event; what is older may be somebody else's."""
    claimed: bool | None = None
    """The user's answer for what is older: theirs, somebody else's, not answered. Every import asks anew."""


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


def _with_stamp(event: Event, *, drop: tuple[str, ...] = ()) -> dict:
    data = {k: copy.deepcopy(v) for k, v in event.data.items() if k not in drop}
    return {**data, "seq": event.seq, "ts": event.ts.isoformat()}


def _on_imported(state: WorkspaceMeta, event: Event) -> None:
    state.imported = _with_stamp(event)
    _on_id_changed(state, event)  # the import may have given the copy a new id


def _on_id_changed(state: WorkspaceMeta, event: Event) -> None:
    new_id = event.data.get("workspace_id")
    if isinstance(new_id, str) and new_id:
        state.workspace_id = new_id  # orange.toml carries it


def _on_migrated(state: WorkspaceMeta, event: Event) -> None:
    state.migrations.append(_with_stamp(event))
    to = event.data.get("to")
    if isinstance(to, int) and not isinstance(to, bool):
        state.schema_version = to


def _on_rolled_back(state: WorkspaceMeta, event: Event) -> None:
    state.last_rollback = _with_stamp(event, drop=("effective",))


def _on_import_boundary(state: Authorship, event: Event) -> None:
    state.imported_seq, state.claimed = event.seq, None


def _on_judgement_claimed(state: Authorship, event: Event) -> None:
    mine = event.data.get("mine")
    if isinstance(mine, bool):
        state.claimed = mine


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


#: Events that bring something with a new id and are not called ``*.created``.
_ALSO_NEW = ("run.imported", "assumption.recorded")


def _bump_counter(counters: dict[str, int], event: Event) -> None:
    if not event.type.endswith(".created") and event.type not in _ALSO_NEW:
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
    reducers={
        "workspace.initialized": _on_initialized,
        "config.changed": _on_config_changed,
        "workspace.imported": _on_imported,
        "workspace.id_changed": _on_id_changed,
        "workspace.migrated": _on_migrated,
        "workspace.rolled_back": _on_rolled_back,
    },
    entity_rows=_workspace_rows,
)

register_slice("counters", initial=dict, reducers={"*": _bump_counter}, keep_on_rollback=True)

register_slice(
    "authorship",
    initial=Authorship,
    reducers={
        "workspace.imported": _on_import_boundary,
        "workspace.judgement_claimed": _on_judgement_claimed,
    },
    keep_on_rollback=True,
)

from orange_core.events.foundation_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
