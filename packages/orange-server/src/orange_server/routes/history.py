"""Version history and rollback (plan §8 Q17, §5.19; :mod:`orange_core.history`).

* ``GET /workspaces/{ws}/history`` - the automatic snapshots, newest first (``status``: ``ok`` |
  ``no_repo`` | ``unavailable``; ``hide_git``: the workspace's ``[git] hide_in_gui``, so the web shows
  "versions" instead of commits);
* ``GET /workspaces/{ws}/history/{version}`` - what rolling back to that version would change;
* ``POST /workspaces/{ws}/history/{version}/rollback`` ``{"confirm": true}`` - roll back. The workspace is
  closed for the operation (``WorkspaceManager.maintenance``: refused while a job is active, 409
  ``workspace.jobs_active``) and reopened afterwards; SSE streams end and reconnect.
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Body, Path, Query
from orange_core.errors import ValidationFailed
from orange_core.history import list_snapshots, preview_rollback, rollback
from orange_core.workspace import open_workspace
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, StateDep, WorkspaceDep

router = APIRouter(tags=["history"])
log = logging.getLogger(__name__)

VersionPath = Annotated[
    str,
    Path(min_length=4, max_length=64, pattern=r"^[0-9a-fA-F]+$", description="Version (commit id or prefix)"),
]


class RollbackRequest(BaseModel):
    confirm: bool = Field(description="Must be true: the user confirmed the rollback")


@router.get("/workspaces/{ws}/history")
def get_history(
    ow: WorkspaceDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    skip: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
) -> dict[str, Any]:
    """Snapshots of the workspace, newest first."""
    status, entries, has_more = list_snapshots(ow.root, limit=limit, skip=skip)
    return {
        "status": status,
        "items": [e.as_json() for e in entries],
        "has_more": has_more,
        "hide_git": ow.workspace.config.git.hide_in_gui,
        "auto_commit": ow.workspace.config.git.auto_commit,
        "last_rollback": ow.workspace.state.workspace.last_rollback or None,
    }


@router.get("/workspaces/{ws}/history/{version}")
def get_version(ow: WorkspaceDep, version: VersionPath) -> dict[str, Any]:
    """What a rollback to ``version`` would change (files, blockers); changes nothing."""
    return preview_rollback(ow.workspace, version)


@router.post("/workspaces/{ws}/history/{version}/rollback")
def post_rollback(
    state: StateDep,
    actor: ActorDep,
    ws: Annotated[str, Path(description="Workspace id (registry UUID)")],
    version: VersionPath,
    body: Annotated[RollbackRequest, Body()],
) -> dict[str, Any]:
    """Roll the workspace back to ``version`` (a snapshot is taken first, so it can be undone)."""
    if not body.confirm:
        raise ValidationFailed("confirm the rollback", details={"field": "confirm"})
    strict = state.workspaces.strict_reducers

    def operation(root: Any) -> dict[str, Any]:
        workspace = open_workspace(root, register=False, strict_reducers=strict)
        try:
            return rollback(workspace, version, actor=actor)
        finally:
            workspace.close()

    result = state.workspaces.maintenance(ws, operation)
    ow = state.workspaces.get(ws)
    return {**result, "last_seq": ow.workspace.state.last_seq}
