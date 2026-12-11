"""Skills (plan §5.8): listing, installing, overriding builtins, diffing updates and script consent.

* ``GET /skills`` (by layer: project > user > builtin) and ``POST /skills`` install a folder;
* ``GET /skills/overrides`` lists the builtin copies whose builtin changed or was removed;
* ``POST /skills/{name}/override`` copies a builtin into a writable layer (``overwrite`` follows an
  update); ``GET /skills/{name}/diff`` shows the copy→builtin and builtin-as-copied→builtin diffs;
  ``POST /skills/{name}/keep`` keeps the user's copy (re-points its source at the builtin shipped now);
* ``GET /skills/{name}/scripts`` lists a skill's script files for informed consent;
  ``POST /skills/{name}/confirm`` records it (bound to ``expected_sha256`` so changed files are
  refused) and ``DELETE /skills/{name}/confirm`` withdraws it.

Skills never run scripts automatically; a skill with scripts shows ``requires_confirmation`` until the
user confirms it (from the web Settings or the CLI). Diff text is untrusted: clients render it as text
only, never as HTML. When ``scope`` is omitted on diff / keep / scripts / confirm, the nearest writable
layer that has a skill of that name is used (project when a workspace is given and has one, else user);
when neither has one → 404 ``skills.not_found``.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from orange_core.skills import (
    SKILL_FILE,
    SkillLayer,
    SkillNotFound,
    SkillScope,
    add_skill,
    builtin_override_status,
    builtin_update_diff,
    confirm_scripts,
    discover_skills,
    keep_override,
    layer_dir,
    override_builtin,
    revoke_scripts,
    skill_scripts,
)
from orange_core.skills.loader import validate_name
from pydantic import BaseModel, Field

from orange_server.routes import LocalPath, StateDep, items
from orange_server.state import AppState

router = APIRouter(tags=["skills"])


class AddSkillRequest(BaseModel):
    path: LocalPath = Field(description="Skill folder containing SKILL.md")
    scope: Literal["user", "project"] = "project"
    workspace: str | None = Field(default=None, description="Workspace id (required for scope=project)")
    overwrite: bool = False


class OverrideSkillRequest(BaseModel):
    scope: Literal["user", "project"] = "project"
    workspace: str | None = Field(default=None, description="Workspace id (required for scope=project)")
    overwrite: bool = Field(default=False, description="Replace an existing copy (follow a builtin update)")


class KeepSkillRequest(BaseModel):
    scope: Literal["user", "project"] | None = None
    workspace: str | None = None


class ConfirmScriptsRequest(BaseModel):
    scope: Literal["user", "project"] | None = None
    workspace: str | None = None
    expected_sha256: str | None = Field(
        default=None, description="The strict tree hash the user reviewed (GET …/scripts)"
    )


def skill_json(info: Any, locale: str | None = None) -> dict[str, Any]:
    data = info.model_dump(mode="json")
    data["warnings_localized"] = info.localized_warnings(locale)
    return data


def _workspace(state: AppState, ws_id: str | None) -> Any:
    return state.workspaces.get(ws_id).workspace if ws_id else None


def _nearest_scope(state: AppState, name: str, scope: str | None, workspace: str | None) -> SkillScope:
    """The explicit scope, or the nearest writable layer that has a skill of this name."""
    if scope is not None:
        return SkillScope(scope)
    if validate_name(name) is None:
        raise SkillNotFound(f"{name!r} is not a valid skill name", details={"name": name})
    ws = _workspace(state, workspace)
    candidates: list[tuple[SkillScope, Any]] = [(SkillScope.USER, None)]
    if ws is not None:
        candidates.insert(0, (SkillScope.PROJECT, ws))
    for candidate, ref in candidates:
        library = layer_dir(candidate.layer, ref)
        if library is not None and (library / name / SKILL_FILE).is_file():
            return candidate
    raise SkillNotFound(f"no skill named {name!r} in a writable layer", details={"name": name})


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


@router.get("/skills/overrides")
def list_overrides(
    state: StateDep,
    workspace: Annotated[str | None, Query(description="Also check this workspace's project layer")] = None,
) -> dict[str, Any]:
    """The builtin copies whose builtin changed or was removed (hashes only, no diff text)."""
    statuses = builtin_override_status(_workspace(state, workspace))
    return items([s.model_dump(mode="json") for s in statuses])


@router.post("/skills/{name}/override", status_code=201)
def override_skill(
    state: StateDep, name: str, body: Annotated[OverrideSkillRequest, Body()]
) -> dict[str, Any]:
    """Copy builtin ``name`` into a writable layer, where it shadows the builtin."""
    info = override_builtin(name, body.scope, _workspace(state, body.workspace), overwrite=body.overwrite)
    return skill_json(info, state.app_config.locale.ui_locale)


@router.get("/skills/{name}/diff")
def skill_diff(
    state: StateDep,
    name: str,
    scope: Annotated[Literal["user", "project"] | None, Query()] = None,
    workspace: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """The copy→builtin diff and the builtin-as-copied→builtin diff (untrusted text)."""
    resolved = _nearest_scope(state, name, scope, workspace)
    diff = builtin_update_diff(name, resolved, _workspace(state, workspace))
    return diff.model_dump(mode="json")


@router.post("/skills/{name}/keep")
def keep_skill(state: StateDep, name: str, body: Annotated[KeepSkillRequest, Body()]) -> dict[str, Any]:
    """Keep my copy: re-point its source at the builtin shipped now (the copy's files stay)."""
    resolved = _nearest_scope(state, name, body.scope, body.workspace)
    diff = keep_override(name, resolved, _workspace(state, body.workspace))
    return diff.model_dump(mode="json")


@router.get("/skills/{name}/scripts")
def list_scripts(
    state: StateDep,
    name: str,
    scope: Annotated[Literal["user", "project"] | None, Query()] = None,
    workspace: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """The skill's script files, its strict tree hash and whether consent already covers them."""
    resolved = _nearest_scope(state, name, scope, workspace)
    listing = skill_scripts(name, resolved, _workspace(state, workspace))
    return listing.model_dump(mode="json")


@router.post("/skills/{name}/confirm")
def confirm_skill_scripts(
    state: StateDep, name: str, body: Annotated[ConfirmScriptsRequest, Body()]
) -> dict[str, Any]:
    """Record script consent (bound to ``expected_sha256`` when given); nothing is executed."""
    resolved = _nearest_scope(state, name, body.scope, body.workspace)
    info = confirm_scripts(
        name, resolved, _workspace(state, body.workspace), expected_sha256=body.expected_sha256
    )
    return skill_json(info, state.app_config.locale.ui_locale)


@router.delete("/skills/{name}/confirm")
def revoke_skill_scripts(
    state: StateDep,
    name: str,
    scope: Annotated[Literal["user", "project"] | None, Query()] = None,
    workspace: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Withdraw the script confirmation; ``{revoked: bool}``."""
    resolved = _nearest_scope(state, name, scope, workspace)
    revoked = revoke_scripts(name, resolved, _workspace(state, workspace))
    return {"revoked": revoked}
