"""Routes of the user's own venue profiles (plan §5.4, M2-08; rules in :mod:`orange_core.venues.own`).

* ``GET|PUT|DELETE /venues/profiles/{kind}/{slug}``, ``GET …/export`` — one profile.
* ``POST /venues/profiles/draft|check|import`` — a draft, a check (nothing stored), an import.
* ``GET|PUT|DELETE /venues/profile-files/{layer}/{name}`` — one file as text (the CLI's editor, repair
  or removal of a broken file).

``workspace`` is optional; without it only the built-in and user layers exist. No answer holds an
absolute path.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path as FsPath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Path, Query, Response
from orange_core.clock import utcnow
from orange_core.errors import ValidationFailed
from orange_core.venues import own
from orange_core.venues.errors import ProfileConflict, ProfileInUse, ProfileInvalid, VenuesOffline
from orange_core.venues.events import record_profile_change
from orange_core.venues.loader import ProfileEntry, VenueRegistry
from orange_core.venues.reader import (
    MAX_PROFILE_BYTES,
    FieldError,
    ProfileReadError,
    field_error,
    strict_load,
)
from orange_core.venues.schema import expired_fields, field_expiry_dates
from pydantic import BaseModel, ConfigDict, Field

from orange_server.routes import ActorDep, StateDep
from orange_server.routes.venues import (
    TRANSPORT_EXTRA,
    _client,
    _openalex_settings,
    _require_network,
    errors_json,
    profile_json,
)
from orange_server.state import AppState
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["venues"])
log = logging.getLogger(__name__)
#: hard cap on a YAML body; above the profile limit so that the core answers with a field error
MAX_BODY_TEXT = 4 * MAX_PROFILE_BYTES

OwnLayer = Literal["user", "workspace"]
AnyLayer = Literal["builtin", "user", "workspace"]
Kind = Literal["venue", "tier"]
Slug = Annotated[str, Path(max_length=80, pattern=r"^[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$")]
FileName = Annotated[str, Path(max_length=200)]
WorkspaceQuery = Annotated[str | None, Query(description="Workspace id (adds the project layer)")]
LocaleQuery = Annotated[str | None, Query()]


def _open(state: AppState, workspace: str | None) -> OpenWorkspace | None:
    if not workspace:
        return None
    ow = state.workspaces.get(workspace)
    ow.check_config_file()
    ow.check_venue_files()
    return ow


def _registry(ow: OpenWorkspace | None) -> VenueRegistry:
    """A registry that reads the files as they are now."""
    return VenueRegistry.for_workspace(ow.workspace) if ow is not None else VenueRegistry()


def _writable(ow: OpenWorkspace | None, layer: str) -> None:
    if layer == "workspace":
        if ow is None:
            raise ValidationFailed("the project layer needs a workspace", details={"fields": ["workspace"]})
        ow.workspace.ensure_writable()


def _locale(state: AppState, ow: OpenWorkspace | None, locale: str | None) -> str:
    if locale:
        return locale
    return ow.workspace.config.locale.ui_locale if ow is not None else state.app_config.locale.ui_locale


@contextmanager
def _localized_errors(locale: str) -> Iterator[None]:
    """The field errors of a refused write, with their messages in ``locale``."""
    try:
        yield
    except ProfileInvalid as exc:
        errors = errors_json([FieldError(**e) for e in exc.details.get("errors", [])], locale)
        raise ProfileInvalid(exc.message, details={**exc.details, "errors": errors}) from None


def _scope(state: AppState, ow: OpenWorkspace | None, layer: str) -> tuple[list[Any], list[dict[str, Any]]]:
    """The workspaces a change of ``layer`` can affect, and the registered ones that are not open."""
    if layer != "user":
        return ([ow] if ow is not None else []), []
    opened = state.workspaces.opened()
    if ow is not None and all(o.id != ow.id for o in opened):
        opened.append(ow)
    unchecked = [
        {"workspace": row["id"], "workspace_name": row["name"]}
        for row in state.workspaces.list()
        if not row["open"] and row["id"] not in {o.id for o in opened}
    ]
    return opened, unchecked


def _usage(
    state: AppState, ow: OpenWorkspace | None, registry: VenueRegistry, ref: str, layer: str
) -> dict[str, Any]:
    opened, unchecked = _scope(state, ow, layer)
    found = own.usage(registry, ref, layer, opened)
    found["unchecked"] = unchecked
    return found


def _changed(state: AppState, ow: OpenWorkspace | None) -> None:
    """After a write: every open workspace looks at the files again (outdated verdicts)."""
    opened = state.workspaces.opened()
    if ow is not None and all(o.id != ow.id for o in opened):
        opened.append(ow)
    for other in opened:
        other.check_venue_files()


def _record(
    ow: OpenWorkspace | None,
    actor: Any,
    ref: str,
    *,
    layer: str,
    action: str,
    file: str,
    entry: ProfileEntry | None = None,
    previous_version: str | None = None,
) -> None:
    if ow is None or ow.workspace.read_only:
        return
    record_profile_change(
        ow.workspace,
        ref,
        layer=layer,
        action=action,
        profile_version=entry.profile.profile_version if entry else None,
        previous_version=previous_version,
        digest=own.profile_digest(entry.profile) if entry else None,
        file=file,
        actor=actor,
    )


def _has_comments(text: str) -> bool:
    ours = ("# Orange venue profile ", "# It belongs in ")
    return any(
        (line.lstrip().startswith("#") and not line.startswith(ours)) or " # " in line
        for line in text.splitlines()
    )


def _detail(
    state: AppState,
    ow: OpenWorkspace | None,
    registry: VenueRegistry,
    ref: str,
    layer: str | None,
    locale: str | None,
) -> dict[str, Any]:
    entry = registry.entry(ref, layer)
    profile = entry.profile
    loc = _locale(state, ow, locale)
    own_layer = entry.layer != "builtin"
    file = revision = None
    shared = comments = False
    if own_layer:
        file = FsPath(entry.path).name
        text, revision, _errors = own.read_file(registry, entry.layer, file)
        entry = registry.entry(ref, entry.layer)
        profile = entry.profile
        shared = sum(1 for p in registry.entries() if p.path == entry.path) > 1
        comments = _has_comments(text)
    basis = list(ow.workspace.config.venues.systems) if ow is not None else None
    return {
        "summary": profile_json(entry, loc, systems=basis),
        "profile": profile.model_dump(mode="json", by_alias=True),
        "layer": entry.layer,
        "layers": [
            {
                "layer": e.layer,
                "profile_version": e.profile.profile_version,
                "file": FsPath(e.path).name if e.layer != "builtin" else None,
            }
            for e in registry.layers_of(ref)
        ],
        "file": file,
        "revision": revision,
        "shared_file": shared,
        "has_comments": comments,
        "expiry": {k: v.isoformat() for k, v in field_expiry_dates(profile).items()},
        "unconfirmed_fields": own.unconfirmed_fields(profile) if own_layer else [],
        "stale_fields": expired_fields(profile, utcnow()),
        "usage": _usage(state, ow, registry, profile.id, entry.layer),
    }


# ----------------------------------------------------------------------------- one profile


class SaveProfileRequest(BaseModel):
    layer: OwnLayer
    workspace: str | None = None
    profile: dict[str, Any]
    expected_revision: str | None = Field(default=None, description="Revision the edit is based on; none: create")
    replace: bool = False


@router.get("/venues/profiles/{kind}/{slug}")
def get_profile(
    state: StateDep,
    kind: Kind,
    slug: Slug,
    workspace: WorkspaceQuery = None,
    layer: Annotated[AnyLayer | None, Query()] = None,
    locale: LocaleQuery = None,
) -> dict[str, Any]:
    """``{summary, profile, layer, layers, file, revision, shared_file, has_comments, expiry,
    unconfirmed_fields, stale_fields, usage}``; ``layer`` picks a replaced definition."""
    ow = _open(state, workspace)
    return _detail(state, ow, _registry(ow), f"{kind}/{slug}", layer, locale)


@router.put("/venues/profiles/{kind}/{slug}")
def put_profile(
    state: StateDep,
    actor: ActorDep,
    response: Response,
    kind: Kind,
    slug: Slug,
    body: Annotated[SaveProfileRequest, Body()],
    locale: LocaleQuery = None,
) -> dict[str, Any]:
    """Create (no ``expected_revision``; 201) or update an own profile: the GET body plus ``changed``."""
    ref = f"{kind}/{slug}"
    ow = _open(state, body.workspace)
    _writable(ow, body.layer)
    registry = _registry(ow)
    with _localized_errors(_locale(state, ow, locale)):
        if body.profile.get("id") != ref:
            raise own.invalid([field_error("id", "invalid_id")])
        result = own.save_profile(
            registry,
            body.layer,
            body.profile,
            expected_revision=body.expected_revision,
            replace=body.replace,
            today=utcnow().date(),
        )
    if result.changed:
        _record(
            ow,
            actor,
            ref,
            layer=body.layer,
            action=result.action,
            file=result.file,
            entry=result.entry,
            previous_version=result.previous_version,
        )
        _changed(state, ow)
    if result.action == "created":
        response.status_code = 201
    return {**_detail(state, ow, registry, ref, body.layer, locale), "changed": result.changed}


@router.delete("/venues/profiles/{kind}/{slug}")
def delete_profile(
    state: StateDep,
    actor: ActorDep,
    kind: Kind,
    slug: Slug,
    layer: Annotated[OwnLayer, Query()],
    workspace: WorkspaceQuery = None,
    force: bool = False,
    expected_revision: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Delete an own profile: ``{deleted: {id, layer, file}, usage}``; in use and not ``force`` → 409
    ``venues.profile_in_use`` with ``details.usage``."""
    ref = f"{kind}/{slug}"
    ow = _open(state, workspace)
    _writable(ow, layer)
    registry = _registry(ow)
    registry.entry(ref, layer)
    used = _usage(state, ow, registry, ref, layer)
    if not force and _in_use(used):
        raise ProfileInUse(f"{ref} is in use", details={"id": ref, "usage": used})
    result = own.delete_profile(registry, layer, ref, expected_revision=expected_revision)
    _record(
        ow, actor, ref, layer=layer, action="deleted", file=result.file, previous_version=result.versions[ref]
    )
    _changed(state, ow)
    return {"deleted": {"id": ref, "layer": layer, "file": result.file}, "usage": used}


def _file_usage(
    state: AppState, ow: OpenWorkspace | None, registry: VenueRegistry, layer: str, name: str
) -> dict[str, dict[str, Any]]:
    """``{id: usage}`` of every definition the file holds, also one another layer replaces here."""
    ids = [
        ref
        for ref in registry.ids()
        if any(e.layer == layer and FsPath(e.path).name == name for e in registry.layers_of(ref))
    ]
    return {ref: _usage(state, ow, registry, ref, layer) for ref in ids}


def _in_use(used: dict[str, Any]) -> bool:
    return bool(used["targets"] or used["points"] or used["papers"])


@router.get("/venues/profiles/{kind}/{slug}/export")
def export_profile(
    state: StateDep,
    kind: Kind,
    slug: Slug,
    workspace: WorkspaceQuery = None,
    layer: Annotated[AnyLayer | None, Query()] = None,
) -> dict[str, str]:
    """``{filename, yaml}`` of one profile."""
    ow = _open(state, workspace)
    filename, text = own.export_text(_registry(ow).entry(f"{kind}/{slug}", layer))
    return {"filename": filename, "yaml": text}


# ----------------------------------------------------------------------------- draft / check / import


class CheckProfileRequest(BaseModel):
    profile: dict[str, Any] | None = None
    yaml: str | None = Field(default=None, max_length=MAX_BODY_TEXT)


@router.post("/venues/profiles/check")
def check_profile(
    state: StateDep, body: Annotated[CheckProfileRequest, Body()], locale: LocaleQuery = None
) -> dict[str, Any]:
    """``{ok, errors, unconfirmed_fields, stale_fields}``; nothing is stored."""
    if (body.profile is None) == (body.yaml is None):
        raise ValidationFailed("give exactly one of profile and yaml", details={"fields": ["profile", "yaml"]})
    loc = _locale(state, None, locale)
    today = utcnow().date()
    try:
        data = body.profile if body.yaml is None else strict_load(body.yaml)
    except ProfileReadError as exc:
        return {
            "ok": False,
            "errors": errors_json(exc.errors, loc),
            "unconfirmed_fields": [],
            "stale_fields": [],
        }
    many = isinstance(data, list)
    errors: list[Any] = []
    unconfirmed: list[str] = []
    stale: list[str] = []
    for index, item in enumerate(data if many else [data]):
        result = own.check_profile(item, today=today)
        prefix = f"{index}." if many else ""
        errors += [e.model_copy(update={"field": (prefix + e.field).rstrip(".")}) for e in result.errors]
        unconfirmed += [prefix + f for f in result.unconfirmed_fields]
        stale += [prefix + f for f in result.stale_fields]
    return {
        "ok": not errors,
        "errors": errors_json(errors, loc),
        "unconfirmed_fields": unconfirmed,
        "stale_fields": stale,
    }


class ImportProfileRequest(BaseModel):
    yaml: str = Field(min_length=1, max_length=MAX_BODY_TEXT)
    layer: OwnLayer
    workspace: str | None = None
    id: str | None = Field(default=None, max_length=80, description="Import under this id")
    replace: bool = False


@router.post("/venues/profiles/import", status_code=201)
def import_profile(
    state: StateDep,
    actor: ActorDep,
    body: Annotated[ImportProfileRequest, Body()],
    locale: LocaleQuery = None,
) -> dict[str, Any]:
    """Take in a profile somebody else wrote: the GET body plus ``dropped_statements``."""
    ow = _open(state, body.workspace)
    _writable(ow, body.layer)
    registry = _registry(ow)
    with _localized_errors(_locale(state, ow, locale)):
        result, dropped = own.import_text(
            registry, body.layer, body.yaml, new_id=body.id, replace=body.replace, today=utcnow().date()
        )
    ref = result.ids[0]
    _record(
        ow,
        actor,
        ref,
        layer=body.layer,
        action="imported",
        file=result.file,
        entry=result.entry,
        previous_version=result.previous_version,
    )
    _changed(state, ow)
    return {**_detail(state, ow, registry, ref, body.layer, locale), "dropped_statements": dropped}


class DraftProfileRequest(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    source: Literal["blank", "copy", "openalex"] = Field(alias="from")
    kind: Kind = "venue"
    name: str = Field(default="", max_length=200)
    venue_type: Literal["conference", "journal"] = "journal"
    discipline: Literal["cs", "engineering", "science", "general"] = "general"
    source_id: str | None = Field(default=None, max_length=200, description="Profile to copy")
    source_layer: AnyLayer | None = Field(default=None, description="Copy this layer's definition")
    new_id: str | None = Field(default=None, max_length=80)
    query: str | None = Field(default=None, max_length=300, description="ISSN or venue name")
    openalex_id: str | None = Field(default=None, max_length=100)
    like: str | None = Field(default=None, max_length=200, description="Tier profile to take estimates from")
    workspace: str | None = None


@router.post("/venues/profiles/draft")
async def draft_profile(
    state: StateDep, body: Annotated[DraftProfileRequest, Body()], locale: LocaleQuery = None
) -> dict[str, Any]:
    """``{profile, suggested_id, candidates}``; nothing is stored. ``openalex`` sends the typed name or
    ISSN, then the public source id, to api.openalex.org."""
    ow = _open(state, body.workspace)
    registry = _registry(ow)
    profile: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = []
    if body.source == "blank":
        profile = own.draft_blank(
            registry, body.kind, body.name, venue_type=body.venue_type, discipline=body.discipline
        )
    elif body.source == "copy":
        if not body.source_id:
            raise ValidationFailed("a copy needs source_id", details={"fields": ["source_id"]})
        entry = registry.entry(body.source_id, body.source_layer)
        kind = entry.profile.kind.value
        new_id = body.new_id or own.suggest_id(registry, kind, body.name or f"{entry.profile.slug} own")
        with _localized_errors(_locale(state, ow, locale)):
            profile = own.draft_copy(entry, new_id)
        if body.name:
            profile["name"] = {"en": body.name}
    else:
        profile, candidates = await _openalex_draft(state, ow, registry, body)
    return {"profile": profile, "suggested_id": profile["id"] if profile else None, "candidates": candidates}


async def _openalex_draft(
    state: AppState, ow: OpenWorkspace | None, registry: VenueRegistry, body: DraftProfileRequest
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    from orange_core.literature.service import LiteratureService

    if not (body.query or "").strip() and not body.openalex_id:
        raise ValidationFailed("give a name, an ISSN or an OpenAlex id", details={"fields": ["query"]})
    ws = ow.workspace if ow is not None else None
    _require_network(state, ws)
    if not _openalex_settings(state, ws)[0]:
        raise VenuesOffline("OpenAlex is disabled", details={"reason": "openalex_disabled"})
    service = LiteratureService.create(
        workspace=ws,
        app_config=state.app_config,
        secrets=state.secrets,
        offline=False,
        client=_client(state, follow_redirects=True)
        if state.extras.get(TRANSPORT_EXTRA) is not None
        else None,
    )
    async with service:
        return await own.draft_openalex(
            registry,
            service,
            query=body.query,
            openalex_id=body.openalex_id,
            discipline=body.discipline,
            like=body.like,
            today=utcnow().date(),
        )


# ----------------------------------------------------------------------------- one file as text


class SaveFileRequest(BaseModel):
    yaml: str = Field(max_length=MAX_BODY_TEXT)
    expected_revision: str | None = None
    replace: bool = False


@router.get("/venues/profile-files/{layer}/{name}")
def get_profile_file(
    state: StateDep,
    layer: OwnLayer,
    name: FileName,
    workspace: WorkspaceQuery = None,
    locale: LocaleQuery = None,
) -> dict[str, Any]:
    """``{yaml, revision, errors, usage}`` of one file of an own layer; ``usage`` is ``{id: usage}`` for
    the ids it defines (empty for a file that cannot be read)."""
    ow = _open(state, workspace)
    if layer == "workspace" and ow is None:
        raise ValidationFailed("the project layer needs a workspace", details={"fields": ["workspace"]})
    registry = _registry(ow)
    text, revision, errors = own.read_file(registry, layer, name)
    return {
        "yaml": text,
        "revision": revision,
        "errors": errors_json(errors, _locale(state, ow, locale)),
        "usage": _file_usage(state, ow, registry, layer, name),
    }


@router.put("/venues/profile-files/{layer}/{name}")
def put_profile_file(
    state: StateDep,
    actor: ActorDep,
    layer: OwnLayer,
    name: FileName,
    body: Annotated[SaveFileRequest, Body()],
    workspace: WorkspaceQuery = None,
    locale: LocaleQuery = None,
) -> dict[str, Any]:
    """Save one file as text (comments kept): ``{yaml, revision, errors, changed, ids}``."""
    ow = _open(state, workspace)
    _writable(ow, layer)
    registry = _registry(ow)
    with _localized_errors(_locale(state, ow, locale)):
        result = own.save_file_text(
            registry,
            layer,
            name,
            body.yaml,
            expected_revision=body.expected_revision,
            replace=body.replace,
            today=utcnow().date(),
        )
    if result.changed:
        for ref, (action, previous_version) in result.changes.items():
            _record(
                ow,
                actor,
                ref,
                layer=layer,
                action=action,
                file=name,
                entry=None if action == "deleted" else registry.entry(ref, layer),
                previous_version=previous_version,
            )
        _changed(state, ow)
    text, revision, errors = own.read_file(registry, layer, name)
    return {
        "yaml": text,
        "revision": revision,
        "errors": errors_json(errors, _locale(state, ow, locale)),
        "changed": result.changed,
        "ids": result.ids,
    }


@router.delete("/venues/profile-files/{layer}/{name}")
def delete_profile_file(
    state: StateDep,
    actor: ActorDep,
    layer: OwnLayer,
    name: FileName,
    workspace: WorkspaceQuery = None,
    force: bool = False,
    expected_revision: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Delete one file of an own layer (broken files too): ``{deleted: {ids, layer, file}, usage}``."""
    ow = _open(state, workspace)
    _writable(ow, layer)
    registry = _registry(ow)
    if expected_revision is not None and own.read_file(registry, layer, name)[1] != expected_revision:
        raise ProfileConflict("the file changed", details={"file": name, "reason": "changed"})
    used = _file_usage(state, ow, registry, layer, name)
    if not force:
        busy = {ref: found for ref, found in used.items() if _in_use(found)}
        if busy:
            first = next(iter(busy))
            raise ProfileInUse(
                f"{', '.join(busy)}: in use",
                details={"id": first, "usage": busy[first], "usages": busy},
            )
    result = own.delete_file(registry, layer, name)
    for ref in result.ids:
        _record(
            ow, actor, ref, layer=layer, action="deleted", file=name, previous_version=result.versions[ref]
        )
    _changed(state, ow)
    return {"deleted": {"ids": result.ids, "layer": layer, "file": name}, "usage": used}
