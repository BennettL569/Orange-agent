"""The service bundle the exploration pipelines run on (contract: :mod:`orange_core.explore.contracts`).

:func:`build_services` wires everything one workspace needs: the given runtime wrapped in
:class:`~orange_core.budget.MeteredRuntime` (budget checks + ledger), the domain services (points,
questions, budget, venues, literature, optional knowledge base), the model catalog and routing, and
the layered prompt registry. :meth:`ExploreServices.make_call` turns ``(role, prompt, variables,
output type)`` into a ready :class:`~orange_core.runtime_api.AgentCall`: the prompt is rendered, the
role is routed to concrete models (three-level routing, plan §5.7) and the output language is injected.

Task level: :meth:`ExploreServices.for_task` returns the bundle with a job's ``models`` parameter
(``{"explorer": "deepseek:deepseek-v3.2", "judge": [...]}``) on top of the project / app routing;
every pipeline entry applies it, so :meth:`~ExploreServices.route`, :meth:`~ExploreServices.judge_panel`,
:meth:`~ExploreServices.pick_model` and :meth:`~ExploreServices.make_call` of that job see it.
"""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, get_args, get_origin

from pydantic import BaseModel

from orange_core.agent_context import AgentContextRuntime
from orange_core.budget import BudgetService, MeteredRuntime, default_catalog
from orange_core.config import AppConfig
from orange_core.explore.direction import DirectionService
from orange_core.explore.jobs import JobService
from orange_core.i18n import normalize_locale
from orange_core.literature import LiteratureHttp, LiteratureService
from orange_core.literature.language import primary_retrieval_language
from orange_core.models.catalog import ModelCatalog
from orange_core.models.routing import (
    RoutePlan,
    TaskModels,
    is_panel_role,
    normalize_task_models,
    plan_panel,
    resolve_role,
    task_model_for,
)
from orange_core.points import PointService
from orange_core.prompts import PromptRegistry, language_instruction, retrieval_language_instruction
from orange_core.questions import QuestionService
from orange_core.runtime_api import AgentCall, AgentRuntime, CallAttribution, Embedder, ModelRef
from orange_core.venues.errors import VenueNotFound
from orange_core.venues.loader import VenueRegistry

if TYPE_CHECKING:
    from orange_core.kb.service import KnowledgeBase
    from orange_core.secrets import SecretStore
    from orange_core.workspace import Workspace

__all__ = [
    "DEFAULT_USER_PROMPT",
    "QUERY_FIELDS",
    "WEIGHT_PROFILE_ORDER",
    "ExploreServices",
    "build_services",
    "query_output_fields",
    "tier_weight_profile",
]

log = logging.getLogger(__name__)

DEFAULT_USER_PROMPT = (
    "Carry out the task described in your instructions for the data given there and return the "
    "structured result."
)

#: Weight profiles of :data:`orange_core.points.scoring.WEIGHT_PROFILES`, lowest bar first.
WEIGHT_PROFILE_ORDER: tuple[str, ...] = ("entry", "standard", "top")

#: Output fields that carry literature queries (the retrieval-language exception applies to them).
QUERY_FIELDS = frozenset({"search_queries", "queries"})


def _nested_models(annotation: Any) -> list[type[BaseModel]]:
    """The Pydantic models inside an annotation (lists, optionals, unions included)."""
    out: list[type[BaseModel]] = []
    if get_origin(annotation) is not None:
        for arg in get_args(annotation):
            out.extend(_nested_models(arg))
    elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
        out.append(annotation)
    return out


def query_output_fields(output_type: type[BaseModel]) -> tuple[str, ...]:
    """Dotted paths of the ``search_queries`` / ``queries`` fields of an output model, nested models
    and lists included (``cards.search_queries`` of :class:`ExplorerCards`)."""
    found: list[str] = []
    seen: set[type] = set()

    def walk(model: type[BaseModel], prefix: str) -> None:
        if model in seen:
            return
        seen.add(model)
        for name, field_info in model.model_fields.items():
            path = f"{prefix}.{name}" if prefix else name
            if name in QUERY_FIELDS:
                found.append(path)
            for nested in _nested_models(field_info.annotation):
                walk(nested, path)

    walk(output_type, "")
    return tuple(dict.fromkeys(found))

#: (evaluation system, tier) → weight profile. Plan §5.3: top venues weigh N and E, lower tiers F and V.
_TIER_PROFILES: dict[str, dict[str, str]] = {
    "ccf": {"A": "top", "B": "standard", "C": "entry"},
    "core": {"A*": "top", "A": "top", "B": "standard", "C": "entry"},
    "jcr": {"Q1": "top", "Q2": "standard", "Q3": "entry", "Q4": "entry"},
    "cas2025": {"1": "top", "2": "standard", "3": "entry", "4": "entry"},
    "xinrui2026": {"1": "top", "2": "standard", "3": "entry", "4": "entry"},
    "sjr": {"Q1": "top", "Q2": "standard", "Q3": "entry", "Q4": "entry"},
    "sci": {"indexed": "standard"},
    "scopus": {"indexed": "entry"},
    "ei": {"indexed": "entry"},
    "pku_core": {"core": "entry"},
    "cssci": {"core": "entry", "extended": "entry"},
    "cscd": {"core": "entry", "extended": "entry"},
    "doaj": {"listed": "entry"},
    "openalex": {"listed": "entry"},
}


def tier_weight_profile(systems: Mapping[str, Any], profile_id: str = "") -> str:
    """Weight profile (``top`` / ``standard`` / ``entry``) of a venue or tier profile from its ranks
    (the highest bar any of its systems implies); ``standard`` when nothing is known. Workshop /
    preprint profiles are ``entry``."""
    best: str | None = None
    for system_id, rank in systems.items():
        tier = getattr(rank, "tier", rank)
        profile = _TIER_PROFILES.get(str(system_id), {}).get(str(tier))
        if profile is None:
            continue
        if best is None or WEIGHT_PROFILE_ORDER.index(profile) > WEIGHT_PROFILE_ORDER.index(best):
            best = profile
    if best is None and ("workshop" in profile_id or "preprint" in profile_id):
        return "entry"
    return best or "standard"


@dataclass
class ExploreServices:
    """Everything the pipelines need for one workspace. Build with :func:`build_services`."""

    workspace: Workspace
    runtime: AgentRuntime
    """The metered runtime (every LLM call is budget-checked and charged)."""
    inner_runtime: AgentRuntime
    app_config: AppConfig
    points: PointService
    questions: QuestionService
    budget: BudgetService
    venues: VenueRegistry
    literature: LiteratureService
    prompts: PromptRegistry
    jobs: JobService
    direction: DirectionService
    catalog: ModelCatalog | None = None
    kb: KnowledgeBase | None = None
    secrets: SecretStore | None = None
    demo: bool = False
    """DEMO mode (``ORANGE_RUNTIME=demo``, :mod:`orange_core.explore.demo`): the writing job seeds an
    empty library with works verified against the offline demo corpus."""
    task_models: TaskModels = field(default_factory=dict)
    """Task-level routing of the running job (its ``models`` parameter, see :meth:`for_task`)."""
    _profile_cache: dict[str, str] = field(default_factory=dict, repr=False)

    # --- settings -----------------------------------------------------------------------------
    @property
    def agent_language(self) -> str:
        return self.workspace.config.locale.agent_language

    @property
    def retrieval_language(self) -> str:
        """The derived retrieval language (plan §5.13, :mod:`orange_core.literature.language`): the
        language of the literature queries, from the workspace's language settings and the enabled
        sources. Durable pipelines record it in their settings step and read it from there."""
        return primary_retrieval_language(
            self.workspace.config.locale, getattr(self.literature, "enabled_sources", ())
        )

    # --- venues -------------------------------------------------------------------------------
    def profile_for(self, target_id: str) -> str:
        """Weight profile of a target (venue registry tier → ``top`` / ``standard`` / ``entry``)."""
        cached = self._profile_cache.get(target_id)
        if cached is not None:
            return cached
        try:
            profile = self.venues.get(target_id)
        except VenueNotFound:
            result = "standard"
        except Exception:  # broken profile files must not break scoring
            log.exception("cannot load venue profile %r; using the standard weights", target_id)
            result = "standard"
        else:
            result = tier_weight_profile(profile.systems, profile.id)
        self._profile_cache[target_id] = result
        return result

    def embedder(self) -> Embedder | None:
        """The routed ``embedder`` of the workspace's knowledge base (the scope similarity of a venue
        assessment, plan §5.4 item 2.1), ``None`` without one, in demo mode, or when it cannot be read."""
        if self.demo or self.kb is None:
            return None
        try:
            return getattr(self.kb, "embedder", None)
        except Exception:  # a knowledge base that cannot be opened never blocks an assessment
            log.info("no embedder for the scope similarity: the knowledge base cannot be read")
            return None

    # --- routing ------------------------------------------------------------------------------
    def for_task(self, models: Mapping[str, str | list[str]] | None) -> ExploreServices:
        """This bundle with the task-level ``models`` (a job's ``models`` parameter) on top of the
        project / app routing; ``self`` when there are none. The domain services are shared."""
        normalized = normalize_task_models(models) if models else None
        if not normalized:
            return self
        return dataclasses.replace(self, task_models=normalized)

    def task_model(self, role: str) -> str | None:
        """The task-level model of ``role`` (a panel's first member for a panel role), if any."""
        value = task_model_for(self.task_models, role)
        if isinstance(value, list):
            return value[0] if value else None
        return value

    def route(self, role: str, *, model_override: str | ModelRef | None = None) -> RoutePlan:
        """Concrete models for ``role`` (plan §5.7): ``model_override`` (one call, e.g. one judge
        of a panel), else the task level (:attr:`task_models`), else project → app."""
        return resolve_role(
            role,
            app=self.app_config,
            project=self.workspace.config,
            task_override=model_override if model_override is not None else self.task_model(role),
            catalog=self.catalog,
        )

    def task_plans(self) -> dict[str, RoutePlan]:
        """Plans of the roles the task overrides (panels excluded), for family-rule checks
        (``check_constraints(..., others=...)``)."""
        return {role: self.route(role) for role in self.task_models if not is_panel_role(role)}

    def judge_panel(self) -> list[ModelRef]:
        """The validated judge panel (≥3 members from ≥2 families; the task's panel when it sets
        one); raises the routing errors."""
        override = task_model_for(self.task_models, "judge")
        members = None if override is None else ([override] if isinstance(override, str) else list(override))
        return plan_panel(
            "judge",
            app=self.app_config,
            project=self.workspace.config,
            task_override=members,
            catalog=self.catalog,
        ).members

    def family_of(self, ref: ModelRef | str) -> str | None:
        if self.catalog is not None:
            return self.catalog.family_of(ref)
        from orange_core.models.families import family_from_model_id

        model = ref.model if isinstance(ref, ModelRef) else ModelRef.parse(ref).model
        return family_from_model_id(model)

    def pick_model(self, role: str, *, avoid_families: Sequence[str] = ()) -> ModelRef:
        """The first model of ``role``'s plan (primary, then fallbacks) whose family is not in
        ``avoid_families``; the primary when every model shares an avoided family (preference only,
        plan §5.7 ``prefer_differ_from``)."""
        plan = self.route(role)
        primary = plan.require_primary()
        avoid = {f for f in avoid_families if f}
        for model in plan.models:
            family = self.family_of(model)
            if family is not None and family not in avoid:
                return model
        return primary

    def router_fn(self, role: str) -> list[ModelRef]:
        """``RouterFn`` for :mod:`orange_core.venues.assess` (primary + fallbacks of ``role``)."""
        plan = self.route(role)
        plan.require_primary()
        return plan.models

    # --- calls --------------------------------------------------------------------------------
    def make_call(
        self,
        role: str,
        prompt_id: str,
        vars: Mapping[str, Any],
        output_type: type[BaseModel],
        *,
        attribution: CallAttribution,
        allow_needs_input: bool = False,
        model_override: str | ModelRef | None = None,
        user_prompt: str | None = None,
        metadata: Mapping[str, Any] | None = None,
        temperature: float | None = None,
        language: str | None = None,
        retrieval_language: str | None = None,
    ) -> AgentCall[Any]:
        """Render ``prompt_id`` with ``vars``, route ``role`` and return the :class:`AgentCall`.

        The instructions are the rendered (English) prompt followed by the output-language
        instruction for the workspace's ``agent_language`` (or ``language``: the paper's
        ``paper_language`` for text that goes into a paper, plan §5.13). ``model_override`` is the
        task-level routing override (e.g. one judge of a panel).

        ``retrieval_language`` (the derived language of the literature queries, recorded in a durable
        job's settings step): when it differs from the output language and the output type has
        ``search_queries`` / ``queries`` fields, a second instruction tells the model to write those
        fields in the retrieval language. ``None`` adds nothing — a run recorded before the
        retrieval language existed replays its original instructions.
        """
        rendered = self.prompts.render(prompt_id, **dict(vars))
        plan = self.route(role, model_override=model_override)
        model = plan.require_primary()
        lang = language or self.agent_language
        instructions = rendered.text.rstrip() + "\n\n" + language_instruction(lang)
        if retrieval_language is not None and normalize_locale(retrieval_language) != normalize_locale(lang):
            fields = query_output_fields(output_type)
            if fields:
                instructions += "\n\n" + retrieval_language_instruction(retrieval_language, fields)
        return AgentCall[output_type](  # type: ignore[valid-type]
            role=role,
            prompt_ref=rendered.ref,
            instructions=instructions,
            user_prompt=user_prompt or DEFAULT_USER_PROMPT,
            output_type=output_type,
            model=model,
            fallback_models=list(plan.fallbacks),
            allow_needs_input=allow_needs_input,
            output_language=lang,
            temperature=temperature,
            attribution=attribution,
            metadata=dict(metadata or {}),
        )

    def attribution(
        self,
        role: str,
        *,
        stage: str,
        job_id: str | None = None,
        point_id: str | None = None,
        card: str | None = None,
    ) -> CallAttribution:
        return CallAttribution(
            role=role,
            workspace_id=self.workspace.id,
            point_id=point_id,
            stage=stage,
            job_id=job_id,
            card=card,
        )


def build_services(
    workspace: Workspace,
    *,
    runtime: AgentRuntime,
    app_config: AppConfig,
    secrets: SecretStore | None = None,
    http: LiteratureHttp | None = None,
    kb: KnowledgeBase | None = None,
    literature: LiteratureService | None = None,
    catalog: ModelCatalog | None = None,
    prompts: PromptRegistry | None = None,
    venues: VenueRegistry | None = None,
) -> ExploreServices:
    """Wire the services of one workspace (see the module docstring).

    ``http``: the literature transport (default: a cached client in ``.orange-cache/http``); with
    ``[literature] external_search = "off"`` the service only serves the cache (offline).
    ``literature`` / ``catalog`` / ``prompts`` / ``venues`` replace the defaults (tests, demo mode).
    A runtime that is already a :class:`MeteredRuntime` is not wrapped twice. Under the meter every
    call gets the project briefing and the skills of its stage
    (:class:`~orange_core.agent_context.AgentContextRuntime`).
    """
    if catalog is None:
        catalog = default_catalog(app_config)
    budget = BudgetService(workspace)
    if isinstance(runtime, MeteredRuntime):
        metered = runtime
        if not isinstance(runtime.inner, AgentContextRuntime):
            runtime.inner = AgentContextRuntime(runtime.inner, workspace)
        inner = runtime.inner
    else:
        inner = (
            runtime if isinstance(runtime, AgentContextRuntime) else AgentContextRuntime(runtime, workspace)
        )
        metered = MeteredRuntime(inner, workspace, budget, catalog, app_config=app_config)
    if literature is None:
        section = workspace.config.literature
        if http is not None:
            literature = LiteratureService(http, section, secrets, app_config=app_config)
        else:
            literature = LiteratureService.create(
                workspace=workspace,
                app_config=app_config,
                secrets=secrets,
                offline=section.external_search == "off",
            )
    venue_registry = venues if venues is not None else VenueRegistry.for_workspace(workspace)
    services = ExploreServices(
        workspace=workspace,
        runtime=metered,
        inner_runtime=inner,
        app_config=app_config,
        points=PointService(workspace),
        questions=QuestionService(workspace),
        budget=budget,
        venues=venue_registry,
        literature=literature,
        prompts=prompts if prompts is not None else PromptRegistry.for_workspace(workspace.paths.prompts_dir),
        jobs=JobService(workspace),
        direction=DirectionService(workspace),
        catalog=catalog,
        kb=kb,
        secrets=secrets,
    )
    services.points = PointService(workspace, profile_for=services.profile_for)
    return services
