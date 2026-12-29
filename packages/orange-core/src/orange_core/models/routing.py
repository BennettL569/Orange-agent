"""Role → model routing (plan §5.7, ARCHITECTURE.md §5).

Three levels, most specific first: **task** override → **project** (``orange.toml`` ``[models]``) →
**app** (``~/.orange/config.toml`` ``[models]``). Each level has the same shape
(:class:`~orange_core.config.ModelsSection`): ``roles`` (role → ``"provider:model"``), ``fallbacks``
(role → ordered list) and ``panels`` (panel name → list).

* :func:`resolve_role` → :class:`RoutePlan` ``(primary, fallbacks, source)``. The primary comes from
  the most specific level that sets it; fallbacks from the most specific level that sets *them*
  (a task override replaces only the primary). Sub-roles (``explorer.gap``) use their own entry
  when present at a level, else the base role's entry at that same level.
* Every reference is checked with :meth:`ModelCatalog.pin`: aliases the catalog can resolve are
  replaced by the exact snapshot id; undated / unpinned ids are kept and reported in
  ``RoutePlan.warnings``.
* ``[privacy] local_models_only`` (project): a non-local primary raises
  :class:`~orange_core.models.errors.LocalOnlyViolation`; non-local fallbacks are dropped (warning).
* :func:`resolve_panel` validates multi-model panels (judge: ≥ 3 members from ≥ 2 known families;
  review_panel: ≥ 2 from ≥ 2).
* :func:`check_constraints` enforces family-diversity rules between roles (reviewer ≠ writer,
  novelty critic preferably ≠ explorer), against the other role **and every configured sub-role
  of it** (``explorer.gap`` / ``explorer.transfer`` …, ``writer.intro``).
* Panel roles (judge, review_panel) are configured with ``[models.panels]`` only: :func:`resolve_all` always
  reports the panel as the role's plan (a single ``roles.judge`` value is ignored with a
  ``models.warning.panel_role_model_ignored`` note), and ``models.role_unset`` for them points to
  the panel command. :func:`check_panel` validates a proposed member list (size, families) without
  the project privacy check, for the settings API.
* Task level (:data:`TaskModels`, the ``models`` parameter of every job, ``orange … --model
  ROLE=MODEL``): role → ``"provider:model"``, a panel role (judge) → a list of models.
  :func:`normalize_task_models` checks the shape (known chat roles, well-formed references; a panel
  given as one comma-separated string is split), :func:`check_task_models` checks them against the
  project (local-only, panel size / families, required family rules) before a job starts, and
  :func:`task_model_for` looks a role up (its own entry, else its base role's).

Nothing here touches the network or the secret store: whether a provider is configured / has a key
is checked later by :class:`~orange_core.models.providers.ProviderResolverImpl` (at call time).
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from enum import StrEnum
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field

from orange_core.config import AppConfig, ModelsSection, ProjectConfig
from orange_core.models.catalog import ModelCatalog, Pinning
from orange_core.models.errors import (
    FamilyConflict,
    InvalidModelRef,
    LocalOnlyViolation,
    PanelSingleFamily,
    PanelTooSmall,
    PanelUnset,
    PrivacyModeViolation,
    RoleUnknown,
    RoleUnset,
    RoleWithoutModel,
    RoutingError,
    ZdrOnlyViolation,
)
from orange_core.models.roles import ROLES, base_role, is_known_role
from orange_core.runtime_api import ModelRef

__all__ = [
    "DEFAULT_PANEL_MIN_FAMILIES",
    "DEFAULT_PANEL_MIN_SIZE",
    "TASK_MODELS_DESCRIPTION",
    "ConstraintIssue",
    "PanelPlan",
    "RoutePlan",
    "RouteSource",
    "RouteWarning",
    "TaskModels",
    "TaskModelsParam",
    "check_constraints",
    "check_panel",
    "check_task_models",
    "is_panel_role",
    "normalize_task_models",
    "panel_config_hint",
    "plan_panel",
    "resolve_all",
    "resolve_panel",
    "resolve_role",
    "set_command",
    "task_model_for",
]

DEFAULT_PANEL_MIN_SIZE = 3
DEFAULT_PANEL_MIN_FAMILIES = 2


class RouteSource(StrEnum):
    TASK = "task"
    PROJECT = "project"
    APP = "app"
    UNSET = "unset"


class RouteWarning(BaseModel):
    """Non-fatal routing note. ``code`` is also the message key (``models`` namespace) and ``details``
    holds its placeholders, so ``i18n.t(w.code, **w.details)`` renders it."""

    model_config = ConfigDict(frozen=True)

    code: str
    ref: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)


class RoutePlan(BaseModel):
    """Concrete models for one role. ``primary`` is ``None`` only when ``source == "unset"``."""

    role: str
    primary: ModelRef | None = None
    fallbacks: list[ModelRef] = Field(default_factory=list)
    source: RouteSource = RouteSource.UNSET
    fallback_source: RouteSource = RouteSource.UNSET
    configured_as: str | None = None
    """The config key that matched (``explorer`` for sub-role ``explorer.gap`` without its own entry)."""
    from_panel: bool = False
    """True when the plan was built from ``[models.panels]`` (primary = first member; see
    :func:`resolve_all`)."""
    warnings: list[RouteWarning] = Field(default_factory=list)

    @property
    def models(self) -> list[ModelRef]:
        """Primary followed by fallbacks (what ``AgentCall.model`` / ``fallback_models`` receive)."""
        return ([self.primary] if self.primary else []) + list(self.fallbacks)

    def require_primary(self) -> ModelRef:
        if self.primary is None:
            raise RoleUnset(_unset_message(self.role), details=_unset_details(self.role))
        return self.primary


class PanelPlan(BaseModel):
    name: str
    members: list[ModelRef]
    families: dict[str, str | None]
    """member ref → family (``None`` = unknown; unknown members never count toward diversity)."""
    source: RouteSource
    warnings: list[RouteWarning] = Field(default_factory=list)


class ConstraintIssue(BaseModel):
    """A family-diversity finding. ``code`` doubles as the message key (``models`` namespace)."""

    model_config = ConfigDict(frozen=True)

    code: str
    strength: Literal["required", "preferred"]
    role: str
    other_role: str
    family: str | None = None
    ref: str | None = None
    other_ref: str | None = None


# ============================================================================================
# helpers
# ============================================================================================


def set_command(role: str) -> str:
    """The CLI command that configures ``role`` (shown in errors)."""
    return f"orange model set {role} <provider:model>"


def panel_config_hint(name: str) -> str:
    """The CLI command that configures panel ``name`` (shown in errors and unset hints)."""
    spec = ROLES.get(base_role(name))
    size = spec.panel_min_size if spec is not None and spec.needs_panel else DEFAULT_PANEL_MIN_SIZE
    members = " ".join(["<provider:model>"] * max(size, 1))
    return f"orange model panel {name} {members}"


def _is_panel_role(role: str) -> bool:
    spec = ROLES.get(base_role(role))
    return bool(spec is not None and spec.needs_panel)


def _unset_message(role: str) -> str:
    if _is_panel_role(role):
        return (
            f"no models are configured for panel role {role!r} (task, project or app level); "
            f"set its panel in Settings → Model routing or with: {panel_config_hint(role)}"
        )
    return (
        f"no model is configured for role {role!r} (task, project or app level); "
        f"set one with: {set_command(role)}"
    )


def _unset_details(role: str) -> dict[str, Any]:
    """``how`` selects the hint in ``errors.models.role_unset``: ``panel`` or ``model``."""
    if _is_panel_role(role):
        return {"role": role, "how": "panel", "command": panel_config_hint(role)}
    return {"role": role, "how": "model", "command": set_command(role)}


def _parse_ref(value: str | ModelRef, *, role: str, level: RouteSource) -> ModelRef:
    if isinstance(value, ModelRef):
        return value
    try:
        return ModelRef.parse(value)
    except ValueError as exc:
        raise InvalidModelRef(
            f"invalid model reference {value!r} for {role!r} ({level.value} level): {exc}",
            details={"role": role, "value": value, "level": level.value},
        ) from exc


def _levels(app: AppConfig, project: ProjectConfig | None) -> list[tuple[RouteSource, ModelsSection]]:
    levels: list[tuple[RouteSource, ModelsSection]] = []
    if project is not None:
        levels.append((RouteSource.PROJECT, project.models))
    levels.append((RouteSource.APP, app.models))
    return levels


def _keys(role: str) -> list[str]:
    base = base_role(role)
    return [role] if base == role else [role, base]


def _lookup(
    levels: list[tuple[RouteSource, ModelsSection]], attr: str, role: str
) -> tuple[RouteSource, str, Any] | None:
    for level, section in levels:
        table = getattr(section, attr)
        for key in _keys(role):
            if key in table:
                return level, key, table[key]
    return None


def _configured_anywhere(role: str, app: AppConfig, project: ProjectConfig | None) -> bool:
    for _level, section in _levels(app, project):
        if role in section.roles or role in section.panels or role in section.fallbacks:
            return True
    return False


def _local_only(project: ProjectConfig | None) -> bool:
    return bool(project is not None and project.privacy.local_models_only)


def _local_only_details(cat: ModelCatalog, role: str, ref: ModelRef) -> dict[str, Any]:
    """Details of :class:`LocalOnlyViolation`. ``hint = "self_hosted"`` when the provider is a
    server on the network that could be marked as the user's own (``orange provider self-hosted``):
    a ``kind = "local"`` provider on a LAN address is no longer local unless flagged."""
    return {
        "role": role,
        "model": ref.ref,
        "provider": ref.provider,
        "hint": "self_hosted" if cat.could_be_self_hosted(ref.provider) else "none",
    }


def _zdr_only(project: ProjectConfig | None) -> bool:
    return bool(project is not None and project.privacy.zdr_only)


def privacy_violation(
    provider: str, *, role: str, model: str, app: AppConfig, project: ProjectConfig | None,
    catalog: ModelCatalog | None = None,
) -> PrivacyModeViolation | None:
    """The error the project's privacy modes raise for a model of ``provider`` (``None``: allowed).
    Public for the data-flow report (:mod:`orange_core.privacy.dataflow`)."""
    cat = _catalog(catalog, app)
    return _privacy_violation(cat, app, project, role, ModelRef(provider=provider, model=model))


def _privacy_violation(
    cat: ModelCatalog, app: AppConfig, project: ProjectConfig | None, role: str, ref: ModelRef
) -> PrivacyModeViolation | None:
    """The error the project's privacy modes raise for ``ref`` (``None``: allowed). Local-only is the
    stricter mode and is checked first; a local provider satisfies both."""
    if _local_only(project) and not cat.is_local(ref.provider):
        return LocalOnlyViolation(
            f"project allows only local models, but role {role!r} is routed to {ref.ref}",
            details=_local_only_details(cat, role, ref),
        )
    if _zdr_only(project) and not cat.is_zdr(ref.provider):
        return ZdrOnlyViolation(
            f"project allows only zero-data-retention providers, but role {role!r} is routed to {ref.ref}",
            details={
                "role": role,
                "model": ref.ref,
                "provider": ref.provider,
                # a configured provider can be marked (``orange provider zdr <id> --on``)
                "hint": "zero_data_retention" if ref.provider in app.providers else "none",
            },
        )
    return None


def _is_known_model(
    catalog: ModelCatalog,
    app: AppConfig,
    ref: ModelRef,
    known_models: Mapping[str, Collection[str]] | None,
) -> bool:
    """True when ``ref`` is known via ``model_prices`` (any configured provider) or the
    caller-supplied ``known_models`` (cached model list of a configured non-preset provider)."""
    cfg = app.providers.get(ref.provider)
    if cfg is None:
        return False
    if ref.model in cfg.model_prices:
        return True
    if catalog.preset_for(ref.provider) is None and known_models is not None:
        return ref.model in known_models.get(ref.provider, ())
    return False


def _pin(
    catalog: ModelCatalog,
    ref: ModelRef,
    warnings: list[RouteWarning],
    *,
    app: AppConfig,
    known_models: Mapping[str, Collection[str]] | None = None,
) -> ModelRef:
    result = catalog.pin(ref)
    if result.pinning is Pinning.UNKNOWN and (
        catalog.is_local(ref.provider) or _is_known_model(catalog, app, ref, known_models)
    ):
        return result.ref  # local, priced, or discovered relay models: not worth an unknown-model warning
    if result.warning is not None:
        details: dict[str, Any] = {"requested": ref.ref, "resolved": result.ref.ref}
        if result.release_date:
            details["release_date"] = result.release_date
        warnings.append(RouteWarning(code=result.warning, ref=ref.ref, details=details))
    return result.ref


def _price_warnings(cat: ModelCatalog, refs: Sequence[ModelRef]) -> list[RouteWarning]:
    return [
        RouteWarning(code="models.warning.price_unknown", ref=ref.ref, details=problem.details)
        for ref in refs
        if (problem := cat.price_problem(ref)) is not None
    ]


def _catalog(catalog: ModelCatalog | None, app: AppConfig) -> ModelCatalog:
    """The given catalog bound to ``app``'s providers (provider ids → presets / regions / locality)."""
    if catalog is None:
        return ModelCatalog.load(app_config=app)
    return catalog.with_providers(app.providers)


# ============================================================================================
# roles
# ============================================================================================


def resolve_role(
    role: str,
    *,
    app: AppConfig,
    project: ProjectConfig | None = None,
    task_override: str | ModelRef | None = None,
    catalog: ModelCatalog | None = None,
    required: bool = True,
    known_models: Mapping[str, Collection[str]] | None = None,
) -> RoutePlan:
    """Concrete models for ``role``.

    Raises :class:`RoleUnset` (``models.role_unset``) when nothing is configured and ``required``
    (otherwise returns a plan with ``source="unset"``), :class:`RoleUnknown` for an unknown role that
    is not configured anywhere, :class:`RoleWithoutModel` for roles that do not use an LLM,
    :class:`InvalidModelRef` for malformed config values and :class:`LocalOnlyViolation` when the
    project allows only local models.
    """
    spec = ROLES.get(base_role(role))
    if spec is None and task_override is None and not _configured_anywhere(role, app, project):
        raise RoleUnknown(f"unknown role {role!r}", details={"role": role, "known": list(ROLES)})
    if spec is not None and not spec.uses_llm:
        raise RoleWithoutModel(f"role {role!r} does not use a language model", details={"role": role})

    levels = _levels(app, project)
    warnings: list[RouteWarning] = []
    primary_raw: tuple[RouteSource, str, Any] | None
    if task_override is not None:
        primary_raw = (RouteSource.TASK, role, task_override)
    else:
        primary_raw = _lookup(levels, "roles", role)
    if primary_raw is None:
        if required:
            raise RoleUnset(_unset_message(role), details=_unset_details(role))
        return RoutePlan(role=role)

    cat = _catalog(catalog, app)
    source, configured_as, value = primary_raw
    primary = _pin(
        cat, _parse_ref(value, role=role, level=source), warnings, app=app, known_models=known_models
    )

    fallbacks: list[ModelRef] = []
    fallback_source = RouteSource.UNSET
    found = _lookup(levels, "fallbacks", role)
    if found is not None:
        fallback_source, _key, values = found
        for item in values:
            ref = _pin(
                cat,
                _parse_ref(item, role=role, level=fallback_source),
                warnings,
                app=app,
                known_models=known_models,
            )
            if ref != primary and ref not in fallbacks:
                fallbacks.append(ref)

    violation = _privacy_violation(cat, app, project, role, primary)
    if violation is not None:
        raise violation
    kept: list[ModelRef] = []
    for ref in fallbacks:
        dropped = _privacy_violation(cat, app, project, role, ref)
        if dropped is None:
            kept.append(ref)
            continue
        reason = dropped.code.rsplit(".", 1)[-1]  # local_only | zdr_only
        warnings.append(
            RouteWarning(code=f"models.warning.{reason}_dropped", ref=ref.ref, details={"ref": ref.ref})
        )
    fallbacks = kept
    if spec is None or spec.kind == "chat":
        warnings.extend(_price_warnings(cat, [primary, *fallbacks]))

    return RoutePlan(
        role=role,
        primary=primary,
        fallbacks=fallbacks,
        source=source,
        fallback_source=fallback_source,
        configured_as=configured_as,
        warnings=warnings,
    )


def resolve_all(
    *,
    app: AppConfig,
    project: ProjectConfig | None = None,
    catalog: ModelCatalog | None = None,
    known_models: Mapping[str, Collection[str]] | None = None,
) -> dict[str, RoutePlan]:
    """Plans of every LLM role (``source="unset"`` where nothing is configured) for settings pages.

    Panel roles (judge, review_panel) always report their validated ``[models.panels]`` entry: ``primary`` = first
    member, ``fallbacks`` = the other members, ``from_panel=True``. A single ``roles.<role>`` value
    set for a panel role (app or project level) is ignored — no code path uses it — and reported as
    a ``models.warning.panel_role_model_ignored`` warning. Roles whose configuration is invalid (bad
    reference, local-only violation, a panel that is too small or single-family) are reported as
    unset with a warning instead of raising.
    """
    cat = _catalog(catalog, app)
    plans: dict[str, RoutePlan] = {}
    for spec in ROLES.values():
        if not spec.uses_llm:
            continue
        if spec.needs_panel:
            plan = _panel_route(
                spec.id, app=app, project=project, catalog=cat, known_models=known_models
            )
            legacy = _lookup(_levels(app, project), "roles", spec.id)
            if legacy is not None:
                ref = str(legacy[2])
                plan.warnings.append(
                    RouteWarning(
                        code="models.warning.panel_role_model_ignored",
                        ref=ref,
                        details={"role": spec.id, "ref": ref},
                    )
                )
            plans[spec.id] = plan
            continue
        try:
            plan = resolve_role(
                spec.id,
                app=app,
                project=project,
                catalog=cat,
                required=False,
                known_models=known_models,
            )
        except (InvalidModelRef, PrivacyModeViolation) as exc:
            plan = RoutePlan(
                role=spec.id, warnings=[RouteWarning(code=f"errors.{exc.code}", details=exc.details)]
            )
        plans[spec.id] = plan
    return plans


def _panel_route(
    name: str,
    *,
    app: AppConfig,
    project: ProjectConfig | None,
    catalog: ModelCatalog,
    known_models: Mapping[str, Collection[str]] | None = None,
) -> RoutePlan:
    try:
        panel = plan_panel(name, app=app, project=project, catalog=catalog, known_models=known_models)
    except PanelUnset:
        return RoutePlan(role=name)
    except RoutingError as exc:
        return RoutePlan(role=name, warnings=[RouteWarning(code=f"errors.{exc.code}", details=exc.details)])
    return RoutePlan(
        role=name,
        primary=panel.members[0],
        fallbacks=panel.members[1:],
        source=panel.source,
        fallback_source=panel.source,
        configured_as=name,
        from_panel=True,
        warnings=panel.warnings,
    )


# ============================================================================================
# panels
# ============================================================================================


def check_panel(
    name: str, members: Sequence[str | ModelRef], *, app: AppConfig, catalog: ModelCatalog
) -> PanelPlan:
    """Validate a proposed panel member list (size, families, references) for the settings API.

    Exactly the checks of :func:`plan_panel` on a task override, but without the project privacy
    check: the list is stored as given (pinning happens at run time, where privacy modes apply).
    Raises :class:`InvalidModelRef`, :class:`PanelTooSmall` or :class:`PanelSingleFamily`.
    """
    return plan_panel(name, app=app, project=None, task_override=members, catalog=catalog)


def plan_panel(
    name: str = "judge",
    *,
    app: AppConfig,
    project: ProjectConfig | None = None,
    task_override: Sequence[str | ModelRef] | None = None,
    catalog: ModelCatalog | None = None,
    min_size: int | None = None,
    min_families: int | None = None,
    known_models: Mapping[str, Collection[str]] | None = None,
) -> PanelPlan:
    """Validated panel ``name`` with provenance and warnings (see :func:`resolve_panel`)."""
    spec = ROLES.get(base_role(name))
    if min_size is None:
        min_size = spec.panel_min_size if spec is not None and spec.needs_panel else DEFAULT_PANEL_MIN_SIZE
    if min_families is None:
        min_families = (
            spec.panel_min_families if spec is not None and spec.needs_panel else DEFAULT_PANEL_MIN_FAMILIES
        )
    levels = _levels(app, project)
    if task_override is not None:
        source, raw_members = RouteSource.TASK, list(task_override)
    else:
        found = _lookup(levels, "panels", name)
        if found is None:
            raise PanelUnset(
                f"no models are configured for panel {name!r}; set {panel_config_hint(name)} "
                f"with at least {min_size} models from {min_families} families",
                details={
                    "panel": name,
                    "min_size": min_size,
                    "min_families": min_families,
                    "command": panel_config_hint(name),
                },
            )
        source, _key, raw_members = found
    cat = _catalog(catalog, app)
    warnings: list[RouteWarning] = []
    members: list[ModelRef] = []
    for item in raw_members:
        ref = _pin(
            cat, _parse_ref(item, role=name, level=source), warnings, app=app, known_models=known_models
        )
        if ref not in members:
            members.append(ref)
    refused = [v for ref in members if (v := _privacy_violation(cat, app, project, name, ref)) is not None]
    if refused:
        first = refused[0]
        same_mode = [str(v.details["model"]) for v in refused if v.code == first.code]
        raise type(first)(
            f"{first.message} (panel {name!r}: {', '.join(same_mode)})",
            details={**first.details, "models": same_mode},
        )
    if len(members) < min_size:
        raise PanelTooSmall(
            f"panel {name!r} has {len(members)} distinct models; at least {min_size} are required",
            details={
                "panel": name,
                "size": len(members),
                "min_size": min_size,
                "members": [m.ref for m in members],
            },
        )
    families = {m.ref: cat.family_of(m) for m in members}
    known = {f for f in families.values() if f}
    if len(known) < min_families:
        raise PanelSingleFamily(
            f"panel {name!r} uses {len(known)} known model families ({', '.join(sorted(known)) or 'none'}); "
            f"at least {min_families} are required",
            details={
                "panel": name,
                "families": sorted(known),
                "family_count": len(known),
                "min_families": min_families,
                "unknown": [ref for ref, fam in families.items() if fam is None],
            },
        )
    for ref, fam in families.items():
        if fam is None:
            warnings.append(
                RouteWarning(code="models.warning.family_unknown", ref=ref, details={"ref": ref, "panel": name})
            )
    warnings.extend(_price_warnings(cat, members))
    return PanelPlan(name=name, members=members, families=families, source=source, warnings=warnings)


def resolve_panel(
    name: str = "judge",
    *,
    app: AppConfig,
    project: ProjectConfig | None = None,
    task_override: Sequence[str | ModelRef] | None = None,
    catalog: ModelCatalog | None = None,
    min_size: int | None = None,
    min_families: int | None = None,
) -> list[ModelRef]:
    """Members of panel ``name`` (task → project → app), aliases resolved, duplicates removed.

    Raises :class:`PanelUnset`, :class:`PanelTooSmall` (``models.panel_too_small``: fewer than
    ``min_size`` distinct members, default 3) or :class:`PanelSingleFamily`
    (``models.panel_single_family``: fewer than ``min_families`` known families, default 2;
    members of unknown family do not count).
    """
    return plan_panel(
        name,
        app=app,
        project=project,
        task_override=task_override,
        catalog=catalog,
        min_size=min_size,
        min_families=min_families,
    ).members


# ============================================================================================
# family constraints
# ============================================================================================


def _related(role: str) -> list[tuple[str, Literal["required", "preferred"]]]:
    """Roles constrained against ``role`` (both directions)."""
    base = base_role(role)
    pairs: list[tuple[str, Literal["required", "preferred"]]] = []
    for spec in ROLES.values():
        for other in spec.must_differ_from:
            if spec.id == base:
                pairs.append((other, "required"))
            elif other == base:
                pairs.append((spec.id, "required"))
        for other in spec.prefer_differ_from:
            if spec.id == base:
                pairs.append((other, "preferred"))
            elif other == base:
                pairs.append((spec.id, "preferred"))
    return list(dict.fromkeys(pairs))


def _role_variants(role: str, app: AppConfig, project: ProjectConfig | None) -> list[str]:
    """``role`` plus every sub-role of it that may route differently: ``<role>.*`` keys of the
    ``roles`` tables (project and app level) and, for ``explorer``, the project's
    ``[explore] explorers`` perspectives (``explorer.gap`` …)."""
    out = [role]
    for _level, section in _levels(app, project):
        for key in section.roles:
            if key not in out and key != role and base_role(key) == role:
                out.append(key)
    if role == "explorer":
        perspectives = project.explore.explorers if project is not None else []
        for name in perspectives:
            key = f"explorer.{name}"
            if key not in out:
                out.append(key)
    return out


def check_constraints(
    plan: RoutePlan,
    *,
    app: AppConfig,
    project: ProjectConfig | None = None,
    catalog: ModelCatalog | None = None,
    others: Mapping[str, RoutePlan] | None = None,
    strict: bool = True,
) -> list[ConstraintIssue]:
    """Check ``plan`` against the family rules of :data:`ROLES` (``must_differ_from`` /
    ``prefer_differ_from``, in both directions).

    The other role is checked as configured *and* per configured sub-role (``explorer.gap``,
    ``explorer.transfer`` … or ``writer.intro``): one issue per sub-role whose model differs from the
    base role's; ``other_role`` names the sub-role. Plans come from ``others`` (keyed by role or
    sub-role id) or are resolved with the same app/project config.
    A violated *required* rule raises :class:`FamilyConflict` (``models.same_family``) when
    ``strict``; everything else is returned as issues: ``models.constraint.same_family``
    (``strength`` tells required / preferred), ``models.constraint.family_unknown`` (cannot verify),
    ``models.constraint.fallback_same_family`` (a fallback would break a required rule).
    """
    if plan.primary is None or not is_known_role(plan.role):
        return []
    cat = _catalog(catalog, app)
    issues: list[ConstraintIssue] = []
    for base_other, strength in _related(plan.role):
        seen: set[tuple[str | None, RouteSource, str]] = set()
        for other_role in _role_variants(base_other, app, project):
            other = (others or {}).get(other_role)
            if other is None:
                try:
                    other = resolve_role(other_role, app=app, project=project, catalog=cat, required=False)
                except (InvalidModelRef, PrivacyModeViolation):
                    continue
            if other.primary is None:
                continue
            key = (other.configured_as, other.source, other.primary.ref)
            if key in seen:
                continue  # a sub-role without its own entry routes like the base role
            seen.add(key)
            issues.extend(_check_pair(plan, other_role, other, strength, cat, strict=strict))
    return issues


def same_model(a: ModelRef, b: ModelRef) -> bool:
    """The same model: the same reference, or the same model id at two providers (case and an
    ``org/`` prefix ignored: ``deepseek:deepseek-chat`` and ``openrouter:deepseek/deepseek-chat``)."""

    def key(ref: ModelRef) -> str:
        return ref.model.strip().lower().rsplit("/", 1)[-1]

    return a.ref == b.ref or (bool(key(a)) and key(a) == key(b))


def _check_pair(
    plan: RoutePlan,
    other_role: str,
    other: RoutePlan,
    strength: Literal["required", "preferred"],
    cat: ModelCatalog,
    *,
    strict: bool,
) -> list[ConstraintIssue]:
    assert plan.primary is not None and other.primary is not None
    issues: list[ConstraintIssue] = []
    mine, theirs = cat.family_of(plan.primary), cat.family_of(other.primary)
    if (mine is None or theirs is None) and same_model(plan.primary, other.primary):
        # one model is one family, whether the catalog knows the family or not
        mine = theirs = mine or theirs or plan.primary.ref
    common = {
        "strength": strength,
        "role": plan.role,
        "other_role": other_role,
        "ref": plan.primary.ref,
        "other_ref": other.primary.ref,
    }
    if mine is None or theirs is None:
        return [ConstraintIssue(code="models.constraint.family_unknown", **common)]
    if mine == theirs:
        if strength == "required" and strict:
            raise FamilyConflict(
                f"role {plan.role!r} ({plan.primary.ref}) must not use the same model family "
                f"({mine}) as {other_role!r} ({other.primary.ref})",
                details={
                    "role": plan.role,
                    "other_role": other_role,
                    "family": mine,
                    "model": plan.primary.ref,
                    "other_model": other.primary.ref,
                },
            )
        issues.append(ConstraintIssue(code="models.constraint.same_family", family=mine, **common))
    if strength == "required":
        for fb in plan.fallbacks:
            if cat.family_of(fb) == theirs or same_model(fb, other.primary):
                issues.append(
                    ConstraintIssue(
                        code="models.constraint.fallback_same_family",
                        strength=strength,
                        role=plan.role,
                        other_role=other_role,
                        family=theirs,
                        ref=fb.ref,
                        other_ref=other.primary.ref,
                    )
                )
    return issues


# ============================================================================================
# task level (plan §5.7: task -> project -> app)
# ============================================================================================

#: Task-level routing: role (or sub-role) -> ``"provider:model"``; a panel role -> list of models.
TaskModels = dict[str, str | list[str]]


def is_panel_role(role: str) -> bool:
    """``role`` is a multi-model panel (judge): its task override is a list of models."""
    spec = ROLES.get(base_role(role))
    return bool(spec is not None and spec.needs_panel and base_role(role) == role)


def _task_ref(value: Any, role: str) -> str:
    if not isinstance(value, str):
        raise ValueError(f"model for role {role!r} must be a 'provider:model' string, got {type(value).__name__}")
    ref = value.strip()
    try:
        ModelRef.parse(ref)
    except ValueError:
        raise ValueError(f"model for role {role!r} must look like 'provider:model', got {value!r}") from None
    return ref


def normalize_task_models(raw: Mapping[str, Any] | None) -> TaskModels | None:
    """The task-level models in canonical form, or ``None`` when there are none.

    Keys are chat roles or sub-roles (``explorer``, ``explorer.gap``, ``judge`` …); values are
    ``"provider:model"``. A panel role (judge) takes a list (or one comma-separated string), any
    other role exactly one model. Empty values are dropped. Raises ``ValueError`` (a readable message
    naming the role) for anything else; references are checked for shape only (see
    :func:`check_task_models` for the routing rules).
    """
    if raw is None:
        return None
    if not isinstance(raw, Mapping):
        raise ValueError("models must be an object mapping roles to models")
    out: TaskModels = {}
    for key, value in raw.items():
        role = str(key).strip()
        spec = ROLES.get(base_role(role))
        if not role or spec is None:
            raise ValueError(f"unknown role {role!r}; roles: {', '.join(r for r, s in ROLES.items() if s.uses_llm and s.kind == 'chat')}")
        if not spec.uses_llm or spec.kind != "chat":
            raise ValueError(f"role {role!r} does not use a chat model and cannot be overridden per task")
        if value is None or (isinstance(value, str) and not value.strip()):
            continue
        if is_panel_role(role):
            items = value.split(",") if isinstance(value, str) else value
            if not isinstance(items, list | tuple):
                raise ValueError(f"panel {role!r} takes a list of models")
            members = list(dict.fromkeys(_task_ref(item, role) for item in items if not (isinstance(item, str) and not item.strip())))
            if members:
                out[role] = members
            continue
        if isinstance(value, list | tuple):
            if len(value) != 1:
                raise ValueError(f"role {role!r} takes one model, got {len(value)}")
            value = value[0]
        out[role] = _task_ref(value, role)
    return dict(sorted(out.items())) or None


def _validate_task_models(value: TaskModels | None) -> TaskModels | None:
    return normalize_task_models(value)


#: Description of the ``models`` parameter every job takes (OpenAPI / JSON schemas).
TASK_MODELS_DESCRIPTION = (
    'Task-level model routing (plan §5.7): role -> "provider:model", a panel role (judge, review_panel) -> a list of '
    "models; applies on top of the project / app routing to this job only"
)

#: The ``models`` field of the job parameter models (normalized on validation).
TaskModelsParam = Annotated[TaskModels | None, AfterValidator(_validate_task_models)]


def task_model_for(models: Mapping[str, str | list[str]] | None, role: str) -> str | list[str] | None:
    """The task-level entry for ``role``: its own, else its base role's (``explorer.gap`` ->
    ``explorer``), like the other levels."""
    if not models:
        return None
    for key in _keys(role):
        if key in models:
            return models[key]
    return None


def check_task_models(
    models: Mapping[str, str | list[str]] | None,
    *,
    app: AppConfig,
    project: ProjectConfig | None = None,
    catalog: ModelCatalog | None = None,
) -> dict[str, RoutePlan | PanelPlan]:
    """Resolve every task-level entry against the configuration and return the plans.

    Raises the routing errors a job would hit later: :class:`InvalidModelRef`,
    :class:`LocalOnlyViolation` (``[privacy] local_models_only``), :class:`PanelTooSmall` /
    :class:`PanelSingleFamily` for a judge panel, and :class:`FamilyConflict` when a required family
    rule (reviewer != writer …) is broken by the overrides (other roles routed as configured).
    """
    plans: dict[str, RoutePlan | PanelPlan] = {}
    if not models:
        return plans
    cat = _catalog(catalog, app)
    role_plans: dict[str, RoutePlan] = {}
    for role, value in models.items():
        if is_panel_role(role):
            members = [value] if isinstance(value, str) else list(value)
            plans[role] = plan_panel(role, app=app, project=project, task_override=members, catalog=cat)
        else:
            ref = value if isinstance(value, str) else value[0]
            plan = resolve_role(role, app=app, project=project, task_override=ref, catalog=cat)
            plans[role] = role_plans[role] = plan
    for role, route in plans.items():
        spec = ROLES.get(base_role(role))
        if spec is None or spec.kind == "chat":
            cat.require_prices(route.members if isinstance(route, PanelPlan) else route.models)
    for plan in role_plans.values():
        check_constraints(plan, app=app, project=project, catalog=cat, others=role_plans)
    return plans
