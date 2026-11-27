"""Skills (plan §5.8): ``GET /skills`` (by layer: project > user > builtin) and ``POST /skills``.

Skills never run scripts automatically; a skill with scripts shows ``requires_confirmation`` until the
user confirms it from the CLI.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from orange_core.skills import SkillLayer, add_skill, discover_skills
from pydantic import BaseModel, Field

from orange_server.routes import StateDep, items
from orange_server.state import AppState

router = APIRouter(tags=["skills"])


class AddSkillRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096, description="Skill folder containing SKILL.md")
    scope: Literal["user", "project"] = "project"
    workspace: str | None = Field(default=None, description="Workspace id (required for scope=project)")
    overwrite: bool = False


def skill_json(info: Any, locale: str | None = None) -> dict[str, Any]:
    data = info.model_dump(mode="json")
    data["warnings_localized"] = info.localized_warnings(locale)
    return data


def _workspace(state: AppState, ws_id: str | None) -> Any:
    return state.workspaces.get(ws_id).workspace if ws_id else None


@router.get("/skills")
def list_skills(
    state: StateDep,
    workspace: Annotated[str | None, Query(description="Include the project layer of this workspace")] = None,
    include_shadowed: Annotated[bool, Query()] = False,
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Effective skills (nearest layer wins), grouped by layer in ``by_layer``; invalid ones in ``skipped``."""
    loc = locale or state.app_config.locale.ui_locale
    catalog = discover_skills(_workspace(state, workspace))
    skills = list(catalog.skills)
    if include_shadowed:
        skills += sorted(catalog.shadowed, key=lambda s: (s.name, s.layer.value))
    rows = [skill_json(s, loc) for s in skills]
    by_layer: dict[str, list[str]] = {layer.value: [] for layer in SkillLayer}
    for s in catalog.skills:
        by_layer[s.layer.value].append(s.name)
    skipped = [
        {"layer": s.layer.value, "path": str(s.path), "reason": s.reason.value, "message": s.localized(loc)}
        for s in catalog.skipped
    ]
    return items(rows, by_layer=by_layer, skipped=skipped)


@router.post("/skills", status_code=201)
def install_skill(state: StateDep, body: Annotated[AddSkillRequest, Body()]) -> dict[str, Any]:
    """Copy a skill folder into the user or project layer (scripts are never run on install)."""
    info = add_skill(body.path, body.scope, _workspace(state, body.workspace), overwrite=body.overwrite)
    return skill_json(info, state.app_config.locale.ui_locale)
