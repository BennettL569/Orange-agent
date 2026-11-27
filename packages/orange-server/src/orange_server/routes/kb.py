"""Knowledge packs (plan §5.8): ``GET /kb`` (packs of every layer) and ``POST /kb`` (install a pack).

Installing copies the pack folder into the ``user`` layer (``~/.orange/knowledge``) or the
``project`` layer (``<workspace>/knowledge``, needs ``workspace``); indexing happens on the next
knowledge-base refresh. ``path`` is a folder on this machine chosen by the (authenticated) user.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, StateDep, items
from orange_server.state import AppState

router = APIRouter(tags=["knowledge"])


class AddPackRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096, description="Pack folder (or its kbpack.toml)")
    scope: Literal["user", "project"] = "project"
    workspace: str | None = Field(default=None, description="Workspace id (required for scope=project)")
    replace: bool = False


def pack_json(pack: Any, locale: str | None = None) -> dict[str, Any]:
    manifest = pack.manifest
    return {
        "id": manifest.id,
        "name": manifest.name,
        "version": manifest.version,
        "description": manifest.description.get(locale) if hasattr(manifest.description, "get") else None,
        "license": manifest.license,
        "source": manifest.source,
        "layer": pack.layer.value,
        "path": str(pack.path),
        "relpath": pack.relpath,
        "files": pack.files,
        "content_sha256": pack.content_sha256,
    }


def _knowledge_base(state: AppState, workspace: str | None) -> Any:
    from orange_core.kb.service import KnowledgeBase

    ws = state.workspaces.get(workspace).workspace if workspace else None
    return KnowledgeBase(ws)


@router.get("/kb")
def list_packs(
    state: StateDep,
    workspace: Annotated[str | None, Query(description="Include the project layer of this workspace")] = None,
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    kb = _knowledge_base(state, workspace)
    loc = locale or state.app_config.locale.ui_locale
    return items([pack_json(p, loc) for p in kb.list_packs()], layers=[layer.value for layer in kb.layers()])


@router.post("/kb", status_code=201)
def add_pack(state: StateDep, actor: ActorDep, body: Annotated[AddPackRequest, Body()]) -> dict[str, Any]:
    kb = _knowledge_base(state, body.workspace)
    info = kb.add_pack(body.path, body.scope, replace=body.replace, actor=actor)
    return pack_json(info, state.app_config.locale.ui_locale)
