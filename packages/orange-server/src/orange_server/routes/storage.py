"""Where a workspace keeps its cache (plan §5.1, §7; :mod:`orange_core.cache_location`).

* ``GET /workspaces/{ws}/cache`` - ``{"location": "workspace" | "home", "path", "other_chats", "size_bytes",
  "storage_warnings"}``; ``other_chats`` are the places with chats that this cache does not have
  (:func:`orange_core.cache_location.other_chats`);
* ``POST /workspaces/{ws}/cache/move`` ``{"to": "home" | "workspace"}`` - move it (the web storage banner's
  "Keep the cache on this computer"). The workspace is closed for the move
  (``WorkspaceManager.maintenance``: refused while a job is active) and reopened afterwards.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Path
from orange_core.cache_location import cache_size, move_cache, other_chats
from pydantic import BaseModel, Field

from orange_server.routes import StateDep, WorkspaceDep
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["workspaces"])


class CacheMoveRequest(BaseModel):
    to: Literal["home", "workspace"] = Field(
        description="``home``: ~/.orange/workspaces/<id>/ on this computer; ``workspace``: <workspace>/.orange-cache"
    )


def cache_json(ow: OpenWorkspace, *, with_size: bool = False) -> dict[str, Any]:
    ws = ow.workspace
    kind = "home" if ws.paths.cache_relocated else "workspace"
    cache = ws.paths.cache_dir
    out: dict[str, Any] = {"location": kind, "path": str(cache)}
    out["other_chats"] = [chats.as_json() for chats in other_chats(ws.root, ws.id, cache)]
    if with_size:
        out["size_bytes"] = cache_size(cache) if cache.exists() else 0
        out["storage_warnings"] = list(ws.storage_warnings)
    return out


@router.get("/workspaces/{ws}/cache")
def get_cache(ow: WorkspaceDep) -> dict[str, Any]:
    """Where the cache is and how large it is."""
    return cache_json(ow, with_size=True)


@router.post("/workspaces/{ws}/cache/move")
def post_cache_move(
    state: StateDep,
    ws: Annotated[str, Path(description="Workspace id (registry UUID)")],
    body: Annotated[CacheMoveRequest, Body()],
) -> dict[str, Any]:
    """Move the cache to this computer (``home``) or back into the workspace folder."""
    result = state.workspaces.maintenance(ws, lambda root: move_cache(root, ws, body.to))
    ow = state.workspaces.get(ws)
    return {**result.as_json(), "cache": cache_json(ow, with_size=False)}
