"""``GET/PATCH /workspaces/{ws}/config`` — the project manifest ``orange.toml``.

PATCH is a deep merge (RFC 7396 style: objects merge, lists and scalars replace, ``null`` resets a
key to its default) followed by validation and :meth:`Workspace.save_config`; a hand edit that was
not reloaded yet gives 409 ``config.conflict``. Changing ``venues`` / ``budget`` recomputes the card
conclusions of every point (targets and weights may have changed).
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Body
from orange_core.config import patch_config
from orange_core.errors import ValidationFailed

from orange_server.routes import ActorDep, WorkspaceDep

router = APIRouter(tags=["config"])
log = logging.getLogger(__name__)

#: Sections whose change can alter scores, targets or conclusions.
_CONCLUSION_SECTIONS = ("venues.", "budget.")


def config_json(ow: Any) -> dict[str, Any]:
    return ow.workspace.config.model_dump(mode="json")


@router.get("/workspaces/{ws}/config")
def get_config(ow: WorkspaceDep) -> dict[str, Any]:
    """``orange.toml`` as JSON (unknown keys preserved)."""
    return config_json(ow)


@router.post("/workspaces/{ws}/config/reload")
def reload_config(ow: WorkspaceDep, actor: ActorDep) -> dict[str, Any]:
    """Re-read ``orange.toml`` after a hand edit (clears a ``config.conflict``)."""
    changed = ow.workspace.reload_config(actor=actor)
    if any(k.startswith(_CONCLUSION_SECTIONS) for k in changed):
        ow.reload_venues()
        ow.points.refresh_conclusions(actor=actor)
    return {"changed": changed, "config": config_json(ow)}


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
    with ow.workspace.transaction():
        new_config = patch_config(ow.workspace.config, patch)
        events = ow.workspace.save_config(new_config, actor=actor)
    changed: list[str] = []
    for event in events:
        changed.extend(event.data.get("changed", []))
    if any(k.startswith(_CONCLUSION_SECTIONS) for k in changed):
        try:
            ow.reload_venues()
            ow.points.refresh_conclusions(actor=actor)
        except Exception:  # the config is saved; conclusions are refreshed again on the next change
            log.exception("refreshing card conclusions after a config change failed")
    return config_json(ow)
