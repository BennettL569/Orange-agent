"""Projection slice ``venues`` (ARCHITECTURE.md §4: ``venue.*`` events belong to this area).

Events
------
``venue.imported``  subject=``"<system>-<edition-slug>"``
    data = ``{"system", "edition", "count", "total", "sources": [...], "license", "retrieved_at",
    "path", "warnings": [codes]}`` — a rank list imported into ``~/.orange/venues/imports`` was used
    by this workspace (provenance of the rank data behind its verdicts).

``venue.targets_changed``  subject=workspace id
    data = ``{"targets": [{"id", "priority"}], "save_threshold": "borderline"|"meets",
    "systems": [...], "revision": int}`` — the selected targets were changed through
    :func:`set_targets` (which also writes ``[venues]`` of ``orange.toml``; the config file stays the
    authority for the current targets, this event is the audit trail + revision counter).

``venue.profile_changed``  subject=profile id
    data = ``{"layer", "action": "created"|"updated"|"imported"|"deleted", "profile_version",
    "previous_version", "digest", "file"}`` — one of the user's own profiles was written or deleted
    from this workspace (audit only: the files are the authority).

Slice state (``ws.state.venues``)::

    {"imports": {"<system>-<edition>": {...data, "imported_at": ts, "seq": n}},
     "targets": [{"id", "priority"}], "save_threshold": str | None, "systems": [...],
     "targets_revision": int, "targets_changed_at": ts | None}
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import Any

from orange_core.clock import format_ts, utcnow
from orange_core.errors import ConflictError, ValidationFailed
from orange_core.events import Actor, EntityRow, Event, NewEvent, register_slice
from orange_core.venues.importers import ImportResult, edition_slug

__all__ = [
    "IMPORTED",
    "PROFILE_CHANGED",
    "SLICE",
    "TARGETS_CHANGED",
    "initial_state",
    "record_import",
    "record_profile_change",
    "set_targets",
]

SLICE = "venues"
IMPORTED = "venue.imported"
TARGETS_CHANGED = "venue.targets_changed"
PROFILE_CHANGED = "venue.profile_changed"


def initial_state() -> dict[str, Any]:
    return {
        "imports": {},
        "targets": [],
        "save_threshold": None,
        "systems": [],
        "targets_revision": 0,
        "targets_changed_at": None,
    }


def _on_imported(state: dict[str, Any], event: Event) -> None:
    data = event.data
    key = event.subject or f"{data.get('system')}-{edition_slug(str(data.get('edition', '')))}"
    state["imports"][key] = {**data, "imported_at": format_ts(event.ts), "seq": event.seq}


def _on_targets_changed(state: dict[str, Any], event: Event) -> None:
    data = event.data
    state["targets"] = [dict(t) for t in data.get("targets", [])]
    if data.get("save_threshold") is not None:
        state["save_threshold"] = data["save_threshold"]
    if data.get("systems") is not None:
        state["systems"] = list(data["systems"])
    state["targets_revision"] = int(data.get("revision", state["targets_revision"] + 1))
    state["targets_changed_at"] = format_ts(event.ts)


def _on_profile_changed(state: dict[str, Any], event: Event) -> None:
    """Audit only: the profile files are the authority."""


def _entity_rows(state: dict[str, Any]) -> Iterable[EntityRow]:
    for key, data in state["imports"].items():
        yield EntityRow(
            kind="venue_import", id=key, status="imported", data=data, updated_seq=data.get("seq")
        )
    if state["targets_revision"]:
        yield EntityRow(
            kind="venue_targets",
            id="targets",
            revision=state["targets_revision"],
            data={
                "targets": state["targets"],
                "save_threshold": state["save_threshold"],
                "systems": state["systems"],
            },
        )


register_slice(
    SLICE,
    initial=initial_state,
    reducers={
        IMPORTED: _on_imported,
        TARGETS_CHANGED: _on_targets_changed,
        PROFILE_CHANGED: _on_profile_changed,
    },
    entity_rows=_entity_rows,
)

from orange_core.venues.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()


def record_import(ws: Any, result: ImportResult, *, actor: Actor | None = None) -> Event:
    """Commit ``venue.imported`` for ``result`` in workspace ``ws`` (idempotent per file + timestamp)."""
    key = f"{result.system}-{edition_slug(result.edition)}"
    data = {
        "system": result.system,
        "edition": result.edition,
        "count": result.count,
        "total": result.total,
        "sources": list(result.sources),
        "license": result.license,
        "retrieved_at": format_ts(result.retrieved_at),
        "path": result.path,
        "warnings": sorted({w.code for w in result.warnings}),
    }
    events = ws.commit(
        NewEvent(
            type=IMPORTED,
            actor=actor or Actor.system("venues"),
            subject=key,
            data=data,
            idem=f"venue.imported:{key}:{data['retrieved_at']}",
        )
    )
    return events[0]


def record_profile_change(
    ws: Any,
    ref: str,
    *,
    layer: str,
    action: str,
    profile_version: str | None = None,
    previous_version: str | None = None,
    digest: str | None = None,
    file: str = "",
    actor: Actor | None = None,
) -> Event:
    """Commit ``venue.profile_changed`` in workspace ``ws`` (where the change was made from)."""
    stamp = format_ts(utcnow())
    events = ws.commit(
        NewEvent(
            type=PROFILE_CHANGED,
            actor=actor or Actor.user(),
            subject=ref,
            data={
                "layer": layer,
                "action": action,
                "profile_version": profile_version,
                "previous_version": previous_version,
                "digest": digest,
                "file": file,
            },
            idem=f"venue.profile_changed:{ref}:{layer}:{action}:{digest}:{stamp}",
        )
    )
    return events[0]


def set_targets(
    ws: Any,
    targets: Sequence[Any],
    *,
    save_threshold: str | None = None,
    systems: Sequence[str] | None = None,
    expected_revision: int | None = None,
    registry: Any = None,
    actor: Actor | None = None,
) -> Event:
    """Validate and store the selected targets: writes ``[venues]`` of ``orange.toml`` and commits
    ``venue.targets_changed``.

    ``targets``: ``{id, priority}`` dicts, ``VenueTarget`` objects or bare ids (priority defaults to
    ``primary``). Ids are checked against ``registry`` (default: a :class:`VenueRegistry` for ``ws``)
    and stored in canonical form (``neurips`` → ``venue/neurips``). ``expected_revision`` (the slice's
    ``targets_revision``) guards against concurrent edits (:class:`ConflictError`). ``systems`` accepts
    aliases and stores canonical ids (``cas`` → ``cas2025``, ``pku`` → ``pku_core``). Points whose
    verification depends on what changed are flagged ``stale``
    (:meth:`~orange_core.points.service.PointService.mark_stale_for_config`).
    """
    from orange_core.config import VenueTarget
    from orange_core.venues.errors import VenueNotFound
    from orange_core.venues.loader import VenueRegistry
    from orange_core.venues.save_rule import normalize_targets
    from orange_core.venues.systems import canonical_system_id, is_known_system

    reg = registry if registry is not None else VenueRegistry.for_workspace(ws)
    specs = normalize_targets(targets)
    canonical: list[VenueTarget] = []
    seen: set[str] = set()
    for spec in specs:
        try:
            target_id = reg.resolve_id(spec.id)
        except VenueNotFound as exc:
            raise ValidationFailed(
                f"unknown venue target {spec.id!r}", details={"target": spec.id, "code": exc.code}
            ) from exc
        if target_id in seen:
            raise ValidationFailed(f"duplicate venue target {target_id!r}", details={"target": target_id})
        seen.add(target_id)
        canonical.append(
            VenueTarget(
                id=target_id, priority=str(getattr(spec.priority, "value", spec.priority) or "primary")
            )
        )
    if save_threshold is not None and save_threshold not in ("borderline", "meets"):
        raise ValidationFailed(
            "save_threshold must be 'borderline' or 'meets'", details={"save_threshold": save_threshold}
        )
    if systems is not None:
        from orange_core.venues.importers import list_imports

        imported = {summary.system for summary in list_imports()}
        current = {canonical_system_id(str(x)) for x in ws.config.venues.systems}
        allowed = imported | current  # custom lists, and ids already in the basis (their list may be gone)
    unknown = [s for s in systems or () if not (is_known_system(s) or canonical_system_id(s) in allowed)]
    if unknown:
        raise ValidationFailed(f"unknown evaluation systems: {unknown}", details={"systems": unknown})
    if systems is not None:
        systems = list(dict.fromkeys(canonical_system_id(s) for s in systems))

    with ws.transaction():
        current = ws.state.venues["targets_revision"]
        if expected_revision is not None and expected_revision != current:
            raise ConflictError(
                "venue targets were changed elsewhere",
                details={"expected_revision": expected_revision, "revision": current},
            )
        venues = ws.config.venues.model_copy(
            update={
                "targets": canonical,
                **({"save_threshold": save_threshold} if save_threshold is not None else {}),
                **({"systems": list(systems)} if systems is not None else {}),
            }
        )
        old_config = ws.config
        new_config = ws.config.model_copy(update={"venues": venues})
        ws.save_config(new_config, actor=actor)
        # points verified against other targets / another save rule need re-checking (plan §5.2)
        from orange_core.points.service import PointService

        PointService(ws).mark_stale_for_config(old_config, ws.config, actor=Actor.system("venues"))
        events = ws.commit(
            NewEvent(
                type=TARGETS_CHANGED,
                actor=actor or Actor.user(),
                subject=ws.id,
                data={
                    "targets": [t.model_dump(mode="json") for t in canonical],
                    "save_threshold": venues.save_threshold,
                    "systems": list(venues.systems),
                    "revision": current + 1,
                },
            )
        )
        return events[0]
