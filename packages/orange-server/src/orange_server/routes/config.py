"""``GET/PATCH /workspaces/{ws}/config`` — the project manifest ``orange.toml``.

PATCH is a deep merge (RFC 7396 style: objects merge, lists and scalars replace, ``null`` resets a
key to its default) followed by validation and :meth:`Workspace.save_config`. A hand edit of the file
is taken in before any request of the workspace is handled (:meth:`OpenWorkspace.check_config_file`);
one that lands between that check and the save gives 409 ``config.conflict``. Changing ``venues`` /
``budget`` recomputes the card conclusions of every point (targets and weights may have changed);
changing a key a verification depends on (targets, save threshold, evaluation systems, MVE limits,
per-point verification budget) flags the verified points ``stale`` (:meth:`OpenWorkspace.after_config_change`).
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Body, Request
from orange_core.config import patch_config
from orange_core.errors import ValidationFailed
from orange_core.snapshots import hold_snapshots

from orange_server.approvals import check_permission_patch
from orange_server.routes import ActorDep, WorkspaceDep

router = APIRouter(tags=["config"])
log = logging.getLogger(__name__)


class UnknownVenueTarget(ValidationFailed):
    """``venues.targets[*].id`` names no venue / tier profile (422; ``orange venue target add``
    refuses the same ids)."""

    code = "venues.not_found"


def _check_new_targets(ow: Any, patch: dict[str, Any]) -> None:
    """Refuse target ids that are new in ``patch`` and name no profile. Targets already configured are
    let through (a profile may have been removed since; re-sending the list must keep working)."""
    venues = patch.get("venues")
    targets = venues.get("targets") if isinstance(venues, dict) else None
    if not isinstance(targets, list):
        return
    current = {str(t.id) for t in ow.workspace.config.venues.targets}
    for i, target in enumerate(targets):
        tid = target.get("id") if isinstance(target, dict) else target
        if not isinstance(tid, str) or tid in current:
            continue
        if not ow.venues.has(tid):
            raise UnknownVenueTarget(
                f"there is no venue profile {tid!r}",
                details={"id": tid, "field": f"venues.targets.{i}.id"},
            )


def _check_systems(ow: Any, patch: dict[str, Any]) -> None:
    """Canonicalise ``venues.systems`` in ``patch`` (``cas`` → ``cas2025``, ``scimago`` → ``sjr``) and
    refuse **new** ids that are neither registered nor found in an imported ranking list (422
    ``venues.unknown_system``). Ids already in the basis stay accepted: removing the last list of a
    custom system must not lock the basis (every later change resends the whole list)."""
    from orange_core.venues.errors import UnknownBasisSystem
    from orange_core.venues.importers import list_imports
    from orange_core.venues.systems import canonical_system_id, is_known_system

    venues = patch.get("venues")
    systems = venues.get("systems") if isinstance(venues, dict) else None
    if systems is None:
        return
    if not isinstance(systems, list) or not all(isinstance(s, str) for s in systems):
        raise ValidationFailed("venues.systems must be a list of system ids", details={"field": "venues.systems"})
    imported = {summary.system for summary in list_imports()}
    current = {canonical_system_id(str(s)) for s in ow.workspace.config.venues.systems}
    out: list[str] = []
    for i, raw in enumerate(systems):
        sid = canonical_system_id(raw.strip())
        if not (is_known_system(sid) or sid in imported or sid in current):
            raise UnknownBasisSystem(
                f"unknown evaluation system {raw!r}",
                details={"system": raw, "field": f"venues.systems.{i}", "imported": sorted(imported)},
            )
        if sid not in out:
            out.append(sid)
    venues["systems"] = out


def config_json(ow: Any) -> dict[str, Any]:
    return ow.workspace.config.model_dump(mode="json")


@router.get("/workspaces/{ws}/config")
def get_config(ow: WorkspaceDep) -> dict[str, Any]:
    """``orange.toml`` as JSON (unknown keys preserved)."""
    return config_json(ow)


@router.post("/workspaces/{ws}/config/reload")
def reload_config(request: Request, ow: WorkspaceDep, actor: ActorDep) -> dict[str, Any]:
    """Re-read ``orange.toml`` after a hand edit (clears a ``config.conflict``; the server also takes
    hand edits in by itself on the next request). ``changed``: the dotted keys taken in (also those this
    request picked up automatically); ``stale_points``: the points flagged ``stale`` because a key
    their verification depends on changed. A file that cannot be read is refused here (422
    ``config.invalid`` and friends) while the last valid settings stay in use."""
    auto: dict[str, list[str]] = getattr(request.state, "config_taken_in", None) or {}
    result = ow.reload_config_file(actor=actor)
    changed = list(dict.fromkeys([*auto.get("changed", []), *result["changed"]]))
    stale = sorted({*auto.get("stale_points", []), *result["stale_points"]})
    return {"changed": changed, "config": config_json(ow), "stale_points": stale}


@router.patch("/workspaces/{ws}/config")
def patch_project_config(
    ow: WorkspaceDep, actor: ActorDep, patch: Annotated[dict[str, Any], Body()]
) -> dict[str, Any]:
    """Deep-merge ``patch`` into ``orange.toml`` and save it (``config.changed`` event)."""
    if not isinstance(patch, dict):
        raise ValidationFailed("the config patch must be a JSON object")
    for key in ("schema_version",):
        if key in patch:
            raise ValidationFailed(f"{key} cannot be changed through the API", details={"key": key})
    project = patch.get("project")
    if isinstance(project, dict) and "workspace_id" in project:
        raise ValidationFailed(
            "project.workspace_id cannot be changed", details={"key": "project.workspace_id"}
        )
    _check_new_targets(ow, patch)
    _check_systems(ow, patch)
    with hold_snapshots(ow.workspace.root):  # the version holds the rewritten point views too
        with ow.workspace.transaction():
            old = ow.workspace.config
            new_config = patch_config(old, patch)
            check_permission_patch(patch, new_config)  # 422 permissions.unknown_tool
            events = ow.workspace.save_config(new_config, actor=actor)
        changed: list[str] = []
        for event in events:
            changed.extend(event.data.get("changed", []))
        # conclusions refreshed, dependent points flagged stale (never fails: the config is saved)
        ow.after_config_change(old, changed, actor=actor)
    return config_json(ow)
