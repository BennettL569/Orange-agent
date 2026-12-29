"""Model registry: ``GET /models`` (catalog) and ``GET/PUT /models/routing`` (plan §5.7, §5.9).

Routing has three levels (task → project → app). ``PUT /models/routing`` writes one level:
``{scope: "app"}`` updates ``~/.orange/config.toml``, ``{scope: "project", workspace}`` updates the
workspace's ``orange.toml``; ``roles: {role: "provider:model" | null}`` (``null`` clears the role at
that level), optional ``fallbacks`` / ``panels`` likewise. Panel roles (judge, review_panel) take only a panel:
a non-empty ``roles`` / ``fallbacks`` value for them is refused (422 ``models.panel_role``), and a
``panels`` list is validated for size and family diversity (422 ``models.panel_too_small`` /
``models.panel_single_family``) and stored as the user gave it (stripped, de-duplicated in order;
pinning happens at run time). A ``panels`` entry for an unknown role is refused (422
``models.role_unknown``) and for a known non-panel role (422 ``models.not_panel``); clearing a panel
(``null`` / ``[]``) stays allowed for any name. For other roles, a model the catalog knows must fit the role's
kind (422 ``models.kind_mismatch``): the ``embedder`` role takes an embedding model, the ``reranker`` role
a reranking model, chat roles and panels neither; Orange's own local models (``local:…``, optional
components) are checked the same way. Models the catalog does not know (a local server's) are accepted.
``GET`` reports per role the effective route, its warnings, and the scope's own values: ``app`` /
``project`` (roles), ``panel`` (panel roles), ``fallbacks_at`` (the scope's own fallback list).
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from orange_core.components import LOCAL_PROVIDER_ID, local_model, local_model_entries
from orange_core.config import AppConfig, ModelsSection
from orange_core.errors import ValidationFailed
from orange_core.models import ROLES, ModelCatalog, RoleUnknown, resolve_all
from orange_core.models.catalog import ModelInfo
from orange_core.models.errors import InvalidModelRef, ModelKindMismatch, NotAPanel, PanelRole
from orange_core.models.roles import base_role, get_role, is_known_role
from orange_core.models.routing import check_panel, is_panel_role, panel_config_hint
from orange_core.runtime_api import ModelRef
from pydantic import BaseModel, Field

from orange_server.provider_models import ModelList
from orange_server.routes import ActorDep, StateDep, items
from orange_server.routes.components import component_manager
from orange_server.routes.providers import provider_json
from orange_server.state import AppState
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["models"])


class PutRoutingRequest(BaseModel):
    scope: Literal["app", "project"]
    workspace: str | None = Field(default=None, description="Workspace id (required for scope=project)")
    roles: dict[str, str | None] = Field(default_factory=dict)
    fallbacks: dict[str, list[str] | None] | None = None
    panels: dict[str, list[str] | None] | None = None


def catalog_for(state: AppState) -> ModelCatalog:
    return ModelCatalog.load(app_config=state.app_config)


def model_json(provider_id: str, info: ModelInfo, catalog: ModelCatalog) -> dict[str, Any]:
    cost, source = catalog.price_info(ModelRef(provider=provider_id, model=info.id))
    return {
        "id": f"{provider_id}:{info.id}",
        "provider": provider_id,
        "model": info.id,
        "name": info.name or info.id,
        "family": info.family,
        "protocol": info.protocol.value if hasattr(info.protocol, "value") else info.protocol,
        "context_window": info.context,
        "max_output": info.max_output,
        "cost": cost.model_dump() if cost else None,
        "price_source": source,
        "release_date": info.release_date,
        "status": info.status,
        "deprecated": info.deprecated,
        "type": info.type,
        "open_weights": info.open_weights,
        "capabilities": info.capabilities.model_dump(mode="json"),
    }


def _provider_ids(state: AppState, include_presets: bool) -> list[str]:
    resolver = state.provider_resolver
    ids = list(state.app_config.providers)
    for status in resolver.list_providers(include_presets=True):
        if status.id in ids:
            continue
        if include_presets or status.ready:
            ids.append(status.id)
    return ids


@router.get("/models")
def list_models(
    state: StateDep,
    provider: Annotated[str | None, Query(description="Only this provider id")] = None,
    include_presets: Annotated[
        bool, Query(description="Also list models of presets that are not configured yet")
    ] = False,
    include_deprecated: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """Catalog models of the configured providers (and keyless / keyed presets), ``provider:model`` ids,
    then Orange's own local models (provider ``local``: ``component``, ``installed``)."""
    catalog = catalog_for(state)
    providers = [provider] if provider else _provider_ids(state, include_presets)
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for pid in providers:
        if pid == LOCAL_PROVIDER_ID:
            continue
        entries = catalog.models(pid)
        if (config := state.app_config.providers.get(pid)) is not None:
            status = state.provider_resolver.status(pid)
            ids: list[str] = []
            if catalog.preset_for(pid) is None:
                cache = ModelList.read(state.settings.home, pid, status.base_url)
                ids += cache.ids if cache else []
            # A model the user entered a price for is in use, listed or not (new models, silent relays).
            known = {info.id for info in entries}
            for model in dict.fromkeys([*ids, *config.model_prices]):
                if model in known:
                    continue
                ref = ModelRef(provider=pid, model=model)
                entries.append(ModelInfo(
                    id=model, provider=pid, protocol=status.protocol,
                    family=catalog.family_of(ref), type=catalog.model_type(ref),
                ))
        for info in entries:
            if info.deprecated and not include_deprecated:
                continue
            data = model_json(pid, info, catalog)
            if data["id"] not in seen:
                seen.add(data["id"])
                out.append(data)
    if provider in (None, LOCAL_PROVIDER_ID):
        out.extend(local_models_json(state))
    return items(out, total=len(out))


def local_models_json(state: AppState) -> list[dict[str, Any]]:
    """Orange's own local models (``local:…``), served by optional components."""
    out: list[dict[str, Any]] = []
    for entry in local_model_entries(component_manager(state)):
        out.append(
            {
                "id": entry["ref"],
                "provider": LOCAL_PROVIDER_ID,
                "model": entry["model"],
                "name": entry["model"],
                "family": "qwen3",
                "protocol": None,
                "context_window": None,
                "max_output": None,
                "cost": {"input": 0.0, "output": 0.0, "cache_read": None, "cache_write": None},
                "price_source": "local",
                "release_date": None,
                "status": None,
                "deprecated": False,
                "type": entry["type"],
                "open_weights": True,
                "capabilities": {},
                "component": entry["component"],
                "installed": entry["installed"],
                "dimensions": entry["dimensions"],
            }
        )
    return out


def _known_models(state: AppState, catalog: ModelCatalog) -> dict[str, frozenset[str]]:
    """Cached model ids per configured non-preset provider (suppresses false ``models.pin.unknown``)."""
    known: dict[str, frozenset[str]] = {}
    for pid in state.app_config.providers:
        if catalog.preset_for(pid) is not None:
            continue
        status = state.provider_resolver.status(pid)
        cache = ModelList.read(state.settings.home, pid, status.base_url)
        if cache:
            known[pid] = frozenset(cache.ids)
    return known


def routing_json(state: AppState, ow: OpenWorkspace | None) -> dict[str, Any]:
    app = state.app_config
    project = ow.workspace.config if ow is not None else None
    catalog = catalog_for(state)
    plans = resolve_all(app=app, project=project, catalog=catalog, known_models=_known_models(state, catalog))
    roles = []
    for role_id, plan in plans.items():
        spec = ROLES.get(role_id)
        roles.append(
            {
                "role": role_id,
                "model": plan.primary.ref if plan.primary else None,
                "source": plan.source.value,
                "fallbacks": [m.ref for m in plan.fallbacks],
                "fallbacks_at": {
                    "app": app.models.fallbacks.get(role_id),
                    "project": project.models.fallbacks.get(role_id) if project is not None else None,
                },
                "fallback_source": plan.fallback_source.value,
                "from_panel": plan.from_panel,
                "app": app.models.roles.get(role_id),
                "project": project.models.roles.get(role_id) if project is not None else None,
                "panel": {
                    "app": app.models.panels.get(role_id),
                    "project": project.models.panels.get(role_id) if project is not None else None,
                }
                if spec is not None and spec.needs_panel
                else None,
                "panel_rule": {"min_size": spec.panel_min_size, "min_families": spec.panel_min_families}
                if spec is not None and spec.needs_panel
                else None,
                "tier": spec.tier.value if spec is not None else None,
                "kind": spec.kind if spec is not None else "chat",
                "warnings": [w.model_dump(mode="json") for w in plan.warnings],
            }
        )
    demo = getattr(state.settings, "runtime_mode", "real") == "demo"
    if demo:
        _apply_demo_routing(roles)
    resolver = state.provider_resolver
    providers = [provider_json(s) for s in resolver.list_providers(include_presets=False)]
    return {
        "roles": roles,
        "providers": providers,
        "workspace": ow.id if ow is not None else None,
        "demo": demo,
    }


def _apply_demo_routing(roles: list[dict[str, Any]]) -> None:
    """Demo mode (``ORANGE_RUNTIME=demo``): jobs run every role on the scripted demo models whatever
    the configured routing says; show that (``source: demo``) instead of "not set"."""
    from orange_core.explore.demo import DEMO_MODELS

    for entry in roles:
        model = DEMO_MODELS.get(entry["role"])
        if model is not None:
            entry.update({"model": model, "source": "demo", "fallbacks": [], "warnings": []})


@router.get("/models/routing")
def get_routing(
    state: StateDep, workspace: Annotated[str | None, Query(description="Include the project level")] = None
) -> dict[str, Any]:
    ow = state.workspaces.get(workspace) if workspace else None
    return routing_json(state, ow)


def _check_ref(role: str, value: str) -> str:
    try:
        ModelRef.parse(value)
    except ValueError as exc:
        raise InvalidModelRef(str(exc), details={"role": role, "ref": value}) from None
    return value


#: Catalog ``type`` of the models each non-chat role kind takes.
_KIND_TYPES: dict[str, frozenset[str]] = {
    "embedding": frozenset({"embedding"}),
    "reranking": frozenset({"reranking"}),
}
_NOT_CHAT = frozenset({"embedding", "reranking"})


def _check_kind(catalog: ModelCatalog | None, role: str, kind: str, value: str) -> str:
    """``value`` unless the catalog — or, for ``local:…``, Orange's own local models — knows it as a model
    of another kind than the role needs. A ``local:`` name Orange does not have is refused
    (``components.unknown_model``): the ``local`` provider is reserved for them."""
    if value.partition(":")[0] == LOCAL_PROVIDER_ID:
        model_type = local_model(value).type  # raises components.unknown_model
    else:
        if catalog is None:
            return value
        try:
            info = catalog.lookup(value)
        except Exception:  # an unreadable catalog entry: nothing to check against
            return value
        if info is None:
            return value  # a local server's model: the user knows what it serves
        model_type = (info.type or "chat").lower()
    wanted = _KIND_TYPES.get(kind)
    fits = model_type in wanted if wanted is not None else model_type not in _NOT_CHAT
    if not fits:
        raise ModelKindMismatch(
            f"{value} is a {model_type} model; role {role} needs a {kind} model",
            details={"role": role, "ref": value, "model_type": model_type, "expected": kind},
        )
    return value


def _role_kind(role: str) -> str:
    spec = ROLES.get(role)
    return spec.kind if spec is not None else "chat"


def _panel_role_error(message: str, role: str) -> PanelRole:
    spec = get_role(role)
    return PanelRole(
        message,
        details={
            "role": role, "min_size": spec.panel_min_size, "min_families": spec.panel_min_families,
            "command": panel_config_hint(base_role(role)),
        },
    )  # fmt: skip


def _apply(
    section: ModelsSection, body: PutRoutingRequest, catalog: ModelCatalog | None, app: AppConfig
) -> ModelsSection:
    roles = dict(section.roles)
    for role, ref in body.roles.items():
        if not is_known_role(role):
            raise RoleUnknown(f"unknown role {role!r}", details={"role": role, "known": list(ROLES)})
        if ref is None or ref.strip() == "":
            roles.pop(role, None)
        elif is_panel_role(role):
            raise _panel_role_error(f"role {role!r} is a panel; set its panel instead of a single model", role)
        else:
            roles[role] = _check_kind(catalog, role, _role_kind(role), _check_ref(role, ref.strip()))
    fallbacks = dict(section.fallbacks)
    for role, refs in (body.fallbacks or {}).items():
        if not is_known_role(role):
            raise RoleUnknown(f"unknown role {role!r}", details={"role": role, "known": list(ROLES)})
        if not refs:
            fallbacks.pop(role, None)
        elif is_panel_role(role):
            raise _panel_role_error(f"role {role!r} is a panel; it has no fallbacks", role)
        else:
            fallbacks[role] = [
                _check_kind(catalog, role, _role_kind(role), _check_ref(role, r.strip())) for r in refs
            ]
    panels = dict(section.panels)
    for name, refs in (body.panels or {}).items():
        if not refs:
            panels.pop(name, None)  # clearing stays allowed for any name (remove old entries)
        else:
            if not is_known_role(name):
                raise RoleUnknown(f"unknown role {name!r}", details={"role": name, "known": list(ROLES)})
            if not is_panel_role(name):
                raise NotAPanel(f"role {name!r} is not a panel role", details={"role": name})
            # store the refs as the user gave them (stripped, de-duplicated in order); pinning and
            # the project privacy check happen at run time, and their warnings stay visible
            members = list(
                dict.fromkeys(_check_kind(catalog, name, "chat", _check_ref(name, r.strip())) for r in refs)
            )
            check_panel(name, members, app=app, catalog=catalog or ModelCatalog.load(app_config=app))
            panels[name] = members
    try:
        return ModelsSection.model_validate(
            {**section.model_dump(mode="python"), "roles": roles, "fallbacks": fallbacks, "panels": panels}
        )
    except ValueError as exc:
        raise ValidationFailed(str(exc)) from None


@router.put("/models/routing")
def put_routing(
    state: StateDep, actor: ActorDep, body: Annotated[PutRoutingRequest, Body()]
) -> dict[str, Any]:
    catalog = catalog_for(state)
    if body.scope == "app":
        # read-modify-write of config.toml as it is on disk (providers / apis use the same lock)
        state.edit_app_config(
            lambda current: current.model_copy(
                update={"models": _apply(current.models, body, catalog, current)}
            )
        )
        ow = state.workspaces.get(body.workspace) if body.workspace else None
        return routing_json(state, ow)
    if not body.workspace:
        raise ValidationFailed("scope 'project' needs the workspace id", details={"field": "workspace"})
    ow = state.workspaces.get(body.workspace)
    ws = ow.workspace
    with ws.transaction():
        new_models = _apply(ws.config.models, body, catalog, state.app_config)
        ws.save_config(ws.config.model_copy(update={"models": new_models}), actor=actor)
    return routing_json(state, ow)
