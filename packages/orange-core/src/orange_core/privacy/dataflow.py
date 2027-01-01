"""Data-flow registry (plan §5.18 "设置页里列出每个功能会访问哪些外部端点、会发送什么数据").

:func:`data_flow` lists every feature that can contact something outside this computer, given the
app configuration and (optionally) a project's ``orange.toml``: the hosts, what is sent, when, and
whether it is active, off (and why) or refused by a project privacy mode. Keys are stable English
identifiers; the UIs render them from the ``privacy`` message catalog (``privacy.feature.<feature>``,
``privacy.sends.<key>``, ``privacy.when.<key>``, ``privacy.reason.<key>``).

The statements follow what the code does (see the modules named per entry):

* **models** — every routed role sends prompts built from the project (direction, research points,
  drafts, the conversation, the text of PDFs and notes added to points or imported) to its provider's
  hosts (:func:`~orange_core.models.providers.provider_hosts`, the same rule as
  ``ProviderStatus.hosts``); the ``explorer`` also the user's reasons for ratings and archived
  research points (:mod:`orange_core.explore.judgement`), unless ``[explore] use_my_reasons`` is off; ``embedder`` /
  ``reranker`` send knowledge-base passages and search queries, and the ``embedder`` also a research point's text (title, problem, hypothesis, method, claimed
  increment) with a venue's recent abstracts for the scope comparison of venue assessments
  (:mod:`orange_core.venues.similarity`). A project privacy mode (``local_models_only``, ``zdr_only``) refuses a model
  before anything is sent (:func:`~orange_core.models.routing.privacy_violation`).
* **literature** (:mod:`orange_core.literature.service`) — ``external_search = "off"``: every request is
  served from the cache, nothing is sent (searches, reference checks, retraction checks, the literature
  watch, venue facts and full-text downloads alike). ``keywords_only`` (default): searches send keywords;
  reference checks send identifiers as they are and only *keywords* of a claimed title (plus author
  surnames and year). ``full``: search text and claimed titles verbatim, and OpenAlex semantic search
  (abstract-level text). The search sources are the ones ``[literature] sources`` enables
  (:data:`~orange_core.literature.http.SEARCH_SOURCES`; Semantic Scholar only after an explicit opt-in);
  the identifier helpers (:data:`~orange_core.literature.http.HELPER_SERVICES`: ``doi.org``, DataCite,
  OpenCitations, Unpaywall) answer questions about public identifiers. The contact e-mail (``mailto``)
  travels only to the polite pools that use it (:data:`~orange_core.literature.http.MAILTO_SERVICES`).
* **on request** — ranking-list downloads (:mod:`orange_core.venues`), optional component installs
  (:func:`~orange_core.components.manager.component_download_sources`), provider and API connection
  tests, SSH connection checks to compute servers, full-text downloads of reference-library entries
  (:mod:`orange_core.references.download`: arXiv, OpenReview and the open-access hosts the literature
  services name) and update checks / installs (:mod:`orange_core.updates.feed`; a daily check only with
  ``[updates] auto_check``; an install runs the release's ``install.sh``, which also downloads packages
  from PyPI or the remembered mirror, and possibly uv and a Python build): nothing about the project is
  sent.
* **telemetry** — none. Crash reports (``[telemetry] crash_reports``) stay on this computer
  (:mod:`orange_core.privacy.crash`).

Endpoints come from the constants the network code uses (a drift test in
``packages/orange-core/tests/privacy`` fails when a request URL constant is not covered here).
:func:`egress_allowlist` is the set of hosts Orange may contact with a configuration (the CI egress
assertion, ``packages/orange-server/tests/privacy/test_egress.py``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

from orange_core.components.definitions import get_definitions
from orange_core.components.manager import component_download_sources
from orange_core.config import AppConfig, PrivacySection, ProjectConfig
from orange_core.literature.api_presets import KNOWN_APIS
from orange_core.literature.http import HELPER_SERVICES, MAILTO_SERVICES, SEARCH_SOURCES
from orange_core.literature.service import DOI_RA_URL, LiteratureSettings
from orange_core.literature.sources.arxiv import ARXIV_API
from orange_core.literature.sources.crossref import CROSSREF_BASE
from orange_core.literature.sources.datacite import DATACITE_BASE
from orange_core.literature.sources.dblp import DBLP_SPARQL
from orange_core.literature.sources.europepmc import EUROPEPMC_BASE
from orange_core.literature.sources.openalex import OPENALEX_BASE
from orange_core.literature.sources.opencitations import OPENCITATIONS_BASE
from orange_core.literature.sources.openreview import OPENREVIEW_API, OPENREVIEW_WEB
from orange_core.literature.sources.semantic_scholar import SEMANTIC_SCHOLAR_BASE
from orange_core.literature.sources.unpaywall import UNPAYWALL_BASE
from orange_core.mirrors import PRESETS as MIRROR_PRESETS
from orange_core.mirrors import EffectiveMirrors, InstallRecord, effective_mirrors
from orange_core.models.catalog import ModelCatalog
from orange_core.models.errors import RoutingError
from orange_core.models.presets import (
    DataPolicy,
    Locality,
    ProviderPreset,
    load_presets,
    provider_is_zdr,
    provider_locality,
)
from orange_core.models.providers import provider_data_policy, provider_hosts
from orange_core.models.roles import ROLES
from orange_core.models.routing import RoutePlan, privacy_violation, resolve_all
from orange_core.updates.errors import FeedLocationInvalid
from orange_core.updates.feed import DEFAULT_FEED_URL, feed_host, local_path, resolve_feed
from orange_core.venues.ccf import CCF_HOSTS
from orange_core.venues.doaj import DOAJ_HOSTS
from orange_core.venues.importers import CCFDDL_ALLCONF_URL

__all__ = [
    "FULLTEXT_HOSTS",
    "GITHUB_ASSET_HOSTS",
    "HELPER_ENDPOINTS",
    "LITERATURE_ENDPOINTS",
    "PYPI_HOSTS",
    "DataFlowEntry",
    "DataFlowReport",
    "FlowGroup",
    "FlowStatus",
    "FlowWhen",
    "ModelFlow",
    "data_flow",
    "egress_allowlist",
    "host_of",
    "registry_hosts",
]

FlowGroup = Literal[
    "models",
    "knowledge",
    "literature",
    "venues",
    "components",
    "connections",
    "compute",
    "updates",
    "telemetry",
]
FlowStatus = Literal["active", "off", "refused", "local"]
FlowWhen = Literal[
    "when_you_chat",
    "while_jobs_run",
    "knowledge",
    "knowledge_and_venues",
    "during_verification",
    "on_request",
    "daily",
    "never",
]


def host_of(url: str) -> str | None:
    """Lower-case host name of ``url`` (``None`` for an unparsable one)."""
    host = urlparse(url).hostname
    return host.lower() if host else None


def _hosts(urls: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(h for h in (host_of(u) for u in urls) if h))


#: Literature search source → the request URL its connector uses (:mod:`orange_core.literature.sources`).
LITERATURE_ENDPOINTS: dict[str, str] = {
    "openalex": OPENALEX_BASE,
    "crossref": CROSSREF_BASE,
    "arxiv": ARXIV_API,
    "dblp": DBLP_SPARQL,
    "openreview": OPENREVIEW_API,
    "europepmc": EUROPEPMC_BASE,
    "semantic_scholar": SEMANTIC_SCHOLAR_BASE,
}
#: Identifier helper → its request URL (``doi``: the registration-agency lookup of doi.org).
HELPER_ENDPOINTS: dict[str, str] = {
    "doi": DOI_RA_URL,
    "datacite": DATACITE_BASE,
    "opencitations": OPENCITATIONS_BASE,
    "unpaywall": UNPAYWALL_BASE,
}
#: Hosts a full-text download of a reference-library entry contacts besides the open-access hosts the
#: literature services name for a work (``https://arxiv.org/e-print|pdf/<id>``, OpenReview's PDF links).
FULLTEXT_HOSTS: tuple[str, ...] = ("arxiv.org", host_of(OPENREVIEW_WEB) or "openreview.net")


class ModelFlow(BaseModel):
    """One model a role is routed to (primary, fallback or panel member)."""

    ref: str
    provider: str
    position: Literal["primary", "fallback", "panel"] = "primary"
    hosts: list[str] = Field(default_factory=list)
    """Hosts the provider's requests go to (empty for an unconfigured provider without a preset)."""
    locality: Locality = "remote"
    configured: bool = False
    enabled: bool = True
    data_policy: DataPolicy | None = None
    """The vendor's data policy as recorded in the preset (training use, retention, source, checked
    date) or the ``local_inference`` basis; ``None`` when Orange knows no preset."""
    zero_data_retention: bool = False
    """The user's attestation for this provider account (``[providers.<id>] zero_data_retention``)."""
    zdr: bool = False
    """``[privacy] zdr_only`` accepts it (local, or attested)."""
    refused_by: Literal["local_only", "zdr_only"] | None = None
    """The project privacy mode that refuses this model (nothing is sent to it)."""


class DataFlowEntry(BaseModel):
    """One feature that can contact something outside this computer."""

    feature: str
    """Stable key (``model.explorer``, ``literature.search.openalex``, ``venues.ccf_download`` …)."""
    group: FlowGroup
    endpoints: list[str] = Field(default_factory=list)
    """Host names contacted."""
    sends: list[str] = Field(default_factory=list)
    """What is sent: keys of ``privacy.sends.*``."""
    when: FlowWhen
    status: FlowStatus = "active"
    """``active`` (sends data), ``off``, ``refused`` (by a project privacy mode) or ``local`` (on, but
    kept on this computer: crash reports)."""
    reason: str | None = None
    """Why the feature is ``off`` / ``refused`` / ``local`` (key of ``privacy.reason.*``)."""
    contact_email: bool = False
    """The user's contact e-mail travels in the User-Agent (literature polite pools)."""
    role: str | None = None
    models: list[ModelFlow] = Field(default_factory=list)
    detail: dict[str, Any] = Field(default_factory=dict)
    """Small extra facts (``source``, ``component``, ``backend``, ``external_search`` …)."""


class DataFlowReport(BaseModel):
    """What leaves this computer with the current configuration (``GET /api/privacy/dataflow``)."""

    scope: Literal["app", "project"] = "app"
    external_search: Literal["off", "keywords_only", "full"] = "keywords_only"
    local_models_only: bool = False
    zdr_only: bool = False
    telemetry: Literal["none"] = "none"
    """Orange sends no usage statistics, ever (plan §5.18)."""
    crash_reports: bool = False
    """Crash reports are kept on this computer (never sent)."""
    entries: list[DataFlowEntry] = Field(default_factory=list)

    def refused_roles(self, mode: Literal["local_only", "zdr_only"] | None = None) -> list[str]:
        """Roles with at least one model a privacy mode refuses (``mode``: only that mode)."""
        out: list[str] = []
        for e in self.entries:
            if e.role and any(m.refused_by and (mode is None or m.refused_by == mode) for m in e.models):
                out.append(e.role)
        return out


# ============================================================================================
# models
# ============================================================================================

_ROLE_WHEN: dict[str, FlowWhen] = {
    "orchestrator": "when_you_chat",
    # the knowledge base, and the scope comparison of every venue assessment (verification, assess jobs)
    "embedder": "knowledge_and_venues",
    "reranker": "knowledge",
    "citation_verifier": "during_verification",
}


def _model_flow(
    ref_provider: str,
    ref: str,
    model: str,
    position: Literal["primary", "fallback", "panel"],
    *,
    role: str,
    app: AppConfig,
    project: ProjectConfig | None,
    catalog: ModelCatalog,
    presets: Mapping[str, ProviderPreset],
) -> ModelFlow:
    cfg = app.providers.get(ref_provider)
    preset = presets.get(cfg.preset or ref_provider) if cfg is not None else presets.get(ref_provider)
    if cfg is not None:
        hosts = provider_hosts(cfg, preset)
    else:
        hosts = preset.all_hosts() if preset is not None else []
    locality = provider_locality(ref_provider, app.providers, presets)
    refused = privacy_violation(
        ref_provider, role=role, model=model, app=app, project=project, catalog=catalog
    )
    return ModelFlow(
        ref=ref,
        provider=ref_provider,
        position=position,
        hosts=hosts,
        locality=locality,
        configured=cfg is not None,
        enabled=cfg.enabled if cfg is not None else True,
        data_policy=provider_data_policy(preset, local=locality != "remote"),
        zero_data_retention=bool(cfg and cfg.zero_data_retention),
        zdr=provider_is_zdr(ref_provider, app.providers, presets),
        refused_by=refused.code.rsplit(".", 1)[-1] if refused is not None else None,  # type: ignore[arg-type]
    )


def _model_entries(
    app: AppConfig,
    project: ProjectConfig | None,
    catalog: ModelCatalog,
    presets: Mapping[str, ProviderPreset],
) -> list[DataFlowEntry]:
    # what is configured, ignoring the privacy modes (they are applied per model below, so a refused
    # model is listed as refused instead of disappearing)
    unrestricted = project.model_copy(update={"privacy": PrivacySection()}) if project is not None else None
    plans: dict[str, RoutePlan] = resolve_all(app=app, project=unrestricted, catalog=catalog)
    entries: list[DataFlowEntry] = []
    for role_id, plan in plans.items():
        spec = ROLES[role_id]
        knowledge = spec.kind in ("embedding", "reranking")
        models: list[ModelFlow] = []
        for i, ref in enumerate(plan.models):
            position: Literal["primary", "fallback", "panel"] = (
                "panel" if plan.from_panel else ("primary" if i == 0 else "fallback")
            )
            try:
                models.append(
                    _model_flow(
                        ref.provider,
                        ref.ref,
                        ref.model,
                        position,
                        role=role_id,
                        app=app,
                        project=project,
                        catalog=catalog,
                        presets=presets,
                    )
                )
            except RoutingError:  # pragma: no cover - defensive: a broken entry must not hide the rest
                continue
        entry = DataFlowEntry(
            feature=f"model.{role_id}",
            group="knowledge" if knowledge else "models",
            endpoints=list(dict.fromkeys(h for m in models if not m.refused_by for h in m.hosts)),
            sends=(["knowledge_text", "point_text"] if role_id == "embedder" else ["knowledge_text"])
            if knowledge
            else ["project_text"],
            when=_ROLE_WHEN.get(role_id, "while_jobs_run"),
            role=role_id,
            models=models,
        )
        if role_id == "explorer" and (project is None or project.explore.use_my_reasons):
            entry.sends.append("judgement_notes")
        usable = [m for m in models if m.refused_by is None and m.enabled]
        if not models:
            entry.status, entry.reason = "off", "not_routed"
        elif not usable and any(m.refused_by for m in models):
            entry.status = "refused"
            entry.reason = next(m.refused_by for m in models if m.refused_by)
        elif not usable:
            entry.status, entry.reason = "off", "provider_disabled"
        if all(m.locality != "remote" for m in usable) and usable:
            entry.detail["local"] = True
        entries.append(entry)
    return entries


# ============================================================================================
# literature
# ============================================================================================


def _service_hosts(settings: LiteratureSettings, sources: Iterable[str], helpers: Iterable[str] = ()) -> list[str]:
    """Hosts of the enabled ``sources`` (search sources) and ``helpers`` (identifier helpers)."""
    urls = [LITERATURE_ENDPOINTS[s] for s in sources if s in settings.sources and s in LITERATURE_ENDPOINTS]
    urls += [HELPER_ENDPOINTS[h] for h in helpers if h in settings.helpers and h in HELPER_ENDPOINTS]
    return _hosts(urls)


def _gets_contact(settings: LiteratureSettings, services: Iterable[str]) -> bool:
    """The contact e-mail travels to one of ``services`` (configured, and a polite pool that uses it)."""
    return bool(settings.mailto) and any(s in MAILTO_SERVICES for s in services)


def _literature_entries(
    app: AppConfig, project: ProjectConfig | None, *, embedder: DataFlowEntry | None = None
) -> list[DataFlowEntry]:
    """``embedder``: the ``model.embedder`` entry (the scope comparison needs a usable embedding model;
    ``None``: not known, counted as usable)."""
    settings = LiteratureSettings.resolve(project.literature if project is not None else None, app)
    mode = settings.external_search
    enabled = [s for s in SEARCH_SOURCES if s in settings.sources]
    helpers = [h for h in HELPER_SERVICES if h in settings.helpers]
    off = mode == "off"
    entries: list[DataFlowEntry] = []

    def add(entry: DataFlowEntry, *, needs: Iterable[str] = ()) -> None:
        needs = list(needs)
        if off:
            entry.status, entry.reason = "off", "external_search_off"
        elif needs and not any(s in enabled or s in helpers for s in needs):
            entry.status, entry.reason = "off", "source_disabled"
        entry.detail.setdefault("external_search", mode)
        entries.append(entry)

    search_sends = ["keywords"] if mode != "full" else ["search_text"]
    keyword_sources = [s for s in enabled if s != "dblp" or settings.dblp_keyword_search]
    for source in SEARCH_SOURCES:
        entry = DataFlowEntry(
            feature=f"literature.search.{source}",
            group="literature",
            endpoints=_hosts([LITERATURE_ENDPOINTS[source]]),
            sends=search_sends,
            when="while_jobs_run",
            contact_email=_gets_contact(settings, [source]),
            detail={"source": source},
        )
        if source not in enabled:
            entry.status, entry.reason = "off", "source_disabled"
            entry.detail["external_search"] = mode
            entries.append(entry)
            continue
        if source == "dblp" and not settings.dblp_keyword_search and not off:
            entry.status, entry.reason = "off", "dblp_keyword_search_off"
            entry.detail["external_search"] = mode
            entries.append(entry)
            continue
        add(entry)

    semantic = DataFlowEntry(
        feature="literature.semantic_search",
        group="literature",
        endpoints=_hosts([OPENALEX_BASE]),
        sends=["abstract_text"],
        when="while_jobs_run",
        contact_email=_gets_contact(settings, ["openalex"]),
        detail={"source": "openalex"},
    )
    if mode != "full" and not off:
        semantic.status, semantic.reason = "off", "needs_full"
        semantic.detail["external_search"] = mode
        entries.append(semantic)
    else:
        add(semantic, needs=["openalex"])

    watch_points = project.explore.literature_watch_points if project is not None else None
    watch = DataFlowEntry(
        feature="literature.watch",
        group="literature",
        endpoints=_service_hosts(settings, keyword_sources),
        sends=search_sends,
        when="while_jobs_run",
        contact_email=_gets_contact(settings, keyword_sources),
    )
    if watch_points == 0 and not off:
        watch.status, watch.reason = "off", "watch_disabled"
        watch.detail["external_search"] = mode
        entries.append(watch)
    else:
        add(watch, needs=keyword_sources)

    # OpenAlex's citation lists; OpenCitations (DOIs only) when OpenAlex is off or out of credits
    graph_services = ["openalex", "opencitations"]
    graph = DataFlowEntry(
        feature="literature.citation_graph",
        group="literature",
        endpoints=_service_hosts(settings, ["openalex"], ["opencitations"]),
        sends=["identifiers"],
        when="while_jobs_run",
        contact_email=_gets_contact(settings, [s for s in graph_services if s in enabled]),
        detail={"source": "openalex"},
    )
    add(graph, needs=graph_services)

    # identifier and title lookups in every enabled source, the DOI registries (doi.org, DataCite)
    ref_helpers = ["doi", "datacite"]
    refs = DataFlowEntry(
        feature="literature.reference_checks",
        group="literature",
        endpoints=_service_hosts(settings, enabled, ref_helpers),
        sends=["identifiers", "titles_full" if mode == "full" else "title_keywords"],
        when="during_verification",
        contact_email=_gets_contact(settings, enabled),
    )
    add(refs, needs=[*SEARCH_SOURCES, *ref_helpers])

    retraction_sources = [s for s in ("crossref", "openalex") if s in enabled]
    retractions = DataFlowEntry(
        feature="literature.retractions",
        group="literature",
        endpoints=_service_hosts(settings, retraction_sources),
        sends=["identifiers"],
        when="during_verification",
        contact_email=_gets_contact(settings, retraction_sources),
    )
    add(retractions, needs=["crossref", "openalex"])

    # Unpaywall: an open-access copy of a DOI (only with a contact e-mail, which it requires) — asked by
    # the agents' get_work tool (jobs and chat) and by ``orange ref fetch``
    open_access = DataFlowEntry(
        feature="literature.open_access",
        group="literature",
        endpoints=_hosts([UNPAYWALL_BASE]),
        sends=["identifiers"],
        when="while_jobs_run",
        contact_email=bool(settings.mailto),
        detail={"source": "unpaywall"},
    )
    if "unpaywall" not in helpers and not off:
        open_access.status = "off"
        open_access.reason = "needs_contact_email" if not settings.mailto else "source_disabled"
        open_access.detail["external_search"] = mode
        entries.append(open_access)
    else:
        add(open_access, needs=["unpaywall"])

    # full texts of reference-library entries (orange ref fetch): arXiv, OpenReview and the open-access
    # hosts the literature services name; the generic User-Agent, never the contact e-mail
    fulltext = DataFlowEntry(
        feature="references.fulltext",
        group="literature",
        endpoints=list(FULLTEXT_HOSTS),
        sends=["identifiers"],
        when="on_request",
        detail={"open_access_hosts": True},
    )
    add(fulltext)

    facts = DataFlowEntry(
        feature="venues.facts",
        group="venues",
        endpoints=_hosts([OPENALEX_BASE]),
        sends=["venue_names"],
        when="on_request",
        contact_email=_gets_contact(settings, ["openalex"]),
        detail={"source": "openalex"},
    )
    add(facts, needs=["openalex"])

    # the scope similarity of a venue assessment (verification, assess jobs): the venue's recent works
    # (its OpenAlex id or ISSN); the point's text and those abstracts go to the embedding model (its own
    # entry, ``model.embedder``). Without a usable embedder nothing is requested at all.
    similarity = DataFlowEntry(
        feature="venues.scope_similarity",
        group="venues",
        endpoints=_hosts([OPENALEX_BASE]),
        sends=["venue_names"],
        when="while_jobs_run",
        contact_email=_gets_contact(settings, ["openalex"]),
        detail={"source": "openalex", "embedder": "model.embedder"},
    )
    if embedder is not None and embedder.status != "active" and not off:
        similarity.status, similarity.reason = "off", "no_embedder"
        similarity.detail["external_search"] = mode
        entries.append(similarity)
    else:
        add(similarity, needs=["openalex"])
    return entries


# ============================================================================================
# explicit downloads, installs, tests, compute
# ============================================================================================


def _venue_download_entries() -> list[DataFlowEntry]:
    return [
        DataFlowEntry(
            feature="venues.ccf_download",
            group="venues",
            endpoints=list(dict.fromkeys([*CCF_HOSTS, *_hosts([CCFDDL_ALLCONF_URL])])),
            sends=["public_download"],
            when="on_request",
        ),
        DataFlowEntry(
            feature="venues.doaj_download",
            group="venues",
            endpoints=list(DOAJ_HOSTS),
            sends=["public_download"],
            when="on_request",
        ),
    ]


def _component_entries(mirrors: EffectiveMirrors) -> list[DataFlowEntry]:
    entries: list[DataFlowEntry] = []
    for spec in get_definitions().values():
        sources = component_download_sources(spec, mirrors)
        hosts: list[str] = []
        for key, value in sources.items():
            for part in value.split(" | "):
                part = part.strip()
                if key == "image":  # a Docker reference: registry host first
                    hosts.append(part.split("/", 1)[0].lower())
                elif (h := host_of(part)) is not None:
                    hosts.append(h)
        entries.append(
            DataFlowEntry(
                feature=f"components.install.{spec.id}",
                group="components",
                endpoints=list(dict.fromkeys(hosts)),
                sends=["public_download"],
                when="on_request",
                detail={"component": spec.id, "sources": sources},
            )
        )
    return entries


def _connection_entries(app: AppConfig, presets: Mapping[str, ProviderPreset]) -> list[DataFlowEntry]:
    provider_hosts_: list[str] = []
    for pid, cfg in app.providers.items():
        if not cfg.enabled:
            continue
        preset = presets.get(cfg.preset or pid)
        if provider_locality(pid, app.providers, presets) == "this_machine":
            continue
        provider_hosts_.extend(provider_hosts(cfg, preset))
    api_urls = [str(info["base_url"]) for info in KNOWN_APIS.values()]
    api_urls += [api.base_url for api in app.apis.values() if api.base_url and api.enabled]
    return [
        DataFlowEntry(
            feature="connections.provider_test",
            group="connections",
            endpoints=list(dict.fromkeys(provider_hosts_)),
            sends=["connection_test"],
            when="on_request",
            status="active" if provider_hosts_ else "off",
            reason=None if provider_hosts_ else "nothing_configured",
        ),
        DataFlowEntry(
            feature="connections.api_test",
            group="connections",
            endpoints=_hosts(api_urls),
            sends=["api_test"],
            when="on_request",
        ),
    ]


def _jump_hosts(value: str | None) -> list[str]:
    hosts: list[str] = []
    for part in (value or "").split(","):
        part = part.strip()
        if not part:
            continue
        host = part.rsplit("@", 1)[-1]
        if host.startswith("["):  # [v6]:port
            host = host[1:].split("]", 1)[0]
        elif host.count(":") == 1:
            host = host.split(":", 1)[0]
        hosts.append(host.lower())
    return hosts


def _compute_entries(app: AppConfig) -> list[DataFlowEntry]:
    entries: list[DataFlowEntry] = []
    for backend_id, cfg in app.compute.backends.items():
        hosts = [*([cfg.host.lower()] if cfg.host else []), *_jump_hosts(cfg.jump_host)]
        entries.append(
            DataFlowEntry(
                feature=f"compute.ssh.{backend_id}",
                group="compute",
                endpoints=list(dict.fromkeys(hosts)),
                sends=["ssh_check"],
                when="on_request",
                detail={"backend": backend_id, "kind": cfg.kind},
            )
        )
    return entries


#: Where ``orange self update`` downloads a release's files from the default feed (GitHub answers each
#: download with a redirect to its file storage, :data:`GITHUB_ASSET_HOSTS`).
RELEASE_DOWNLOAD_HOST = "github.com"
#: GitHub's file storage for release downloads (the redirect target; also of uv's and
#: python-build-standalone's GitHub releases).
GITHUB_ASSET_HOSTS: tuple[str, ...] = ("release-assets.githubusercontent.com", "objects.githubusercontent.com")
#: The default package index of ``packaging/install.sh`` (its "simple" pages and the wheel files).
PYPI_HOSTS: tuple[str, ...] = ("pypi.org", "files.pythonhosted.org")


def _feed_location(app: AppConfig) -> str | None:
    """The release feed a check reads (``ORANGE_UPDATE_FEED`` > ``[updates] feed_url`` > GitHub); ``None``
    when the configured location is invalid (a check would refuse it)."""
    try:
        return resolve_feed(app.updates.feed_url)
    except FeedLocationInvalid:
        return None


def _installer_hosts(record: InstallRecord | None) -> list[str]:
    """Hosts the release's ``install.sh`` downloads from besides the release files: the package index
    (PyPI or the remembered ``--pypi-mirror``), uv (GitHub, the PyPI index or ``--uv-mirror``) and a Python
    build when one is needed (python-build-standalone on GitHub or ``--python-mirror``). ``orange self
    update`` passes the remembered mirrors (:func:`~orange_core.mirrors.installer_args`)."""
    preset = MIRROR_PRESETS.get(record.mirror) if record is not None and record.mirror else None
    pypi = (record.pypi_mirror if record else None) or (preset.pypi_index if preset else None)
    python = (record.python_mirror if record else None) or (preset.python_downloads if preset else None)
    uv = (record.uv_mirror if record else None) or (preset.uv_download if preset else None)
    hosts: list[str] = _hosts([pypi]) if pypi else list(PYPI_HOSTS)
    github = False
    if uv is None:
        github = True
    elif uv != "pypi":
        hosts += _hosts([uv])
    if python:
        hosts += _hosts([python])
    else:
        github = True
    if github:
        hosts += [RELEASE_DOWNLOAD_HOST, *GITHUB_ASSET_HOSTS]
    return list(dict.fromkeys(hosts))


def _update_entries(app: AppConfig, record: InstallRecord | None = None) -> list[DataFlowEntry]:
    location = _feed_location(app)
    host = feed_host(location) if location is not None else None
    local = location is not None and local_path(location) is not None
    check = DataFlowEntry(
        feature="updates.check",
        group="updates",
        endpoints=[host.lower()] if host else [],
        sends=["release_check"],
        when="daily" if app.updates.auto_check else "on_request",
        detail={"auto_check": app.updates.auto_check, "feed": "local" if local else "url"},
    )
    if local:
        check.status, check.reason = "local", "local_feed"
    # the release files (a local feed names a release folder that may be anywhere: not listed), then
    # what the release's installer downloads
    if local:
        release: list[str] = []
    elif location == DEFAULT_FEED_URL:
        release = [RELEASE_DOWNLOAD_HOST, *GITHUB_ASSET_HOSTS]
    else:
        release = [h.lower() for h in [host] if h]
    install = DataFlowEntry(
        feature="updates.install",
        group="updates",
        endpoints=list(dict.fromkeys([*release, *_installer_hosts(record)])),
        sends=["public_download"],
        when="on_request",
        detail={"feed": "local" if local else "url", "mirrors": bool(record and (record.mirror or record.pypi_mirror))},
    )
    return [check, install]


def _telemetry_entries(app: AppConfig) -> list[DataFlowEntry]:
    return [
        DataFlowEntry(
            feature="telemetry.usage",
            group="telemetry",
            sends=["nothing"],
            when="never",
            status="off",
            reason="zero_telemetry",
        ),
        DataFlowEntry(
            feature="telemetry.crash_reports",
            group="telemetry",
            sends=["nothing"],
            when="never",
            status="local" if app.telemetry.crash_reports else "off",
            reason="kept_locally" if app.telemetry.crash_reports else "crash_reports_off",
        ),
    ]


# ============================================================================================
# public API
# ============================================================================================


def data_flow(
    app: AppConfig,
    project: ProjectConfig | None = None,
    *,
    catalog: ModelCatalog | None = None,
    presets: Mapping[str, ProviderPreset] | None = None,
    mirrors: EffectiveMirrors | None = None,
    install_record: InstallRecord | None = None,
) -> DataFlowReport:
    """The data-flow report for ``app`` (machine-wide settings) and, if given, a project.

    Without a project the literature entries show the defaults a new project gets and no privacy
    mode applies. ``mirrors``: the effective mirror settings (default: from ``app`` alone; the server
    passes the installer's record too). ``install_record``: the installer's record, whose mirrors an
    update's installer uses again (``None``: the installer's defaults)."""
    presets = presets if presets is not None else load_presets()
    cat = (catalog or ModelCatalog.load(app_config=app, presets=presets)).with_providers(app.providers)
    mirrors = mirrors if mirrors is not None else effective_mirrors(app)
    settings = LiteratureSettings.resolve(project.literature if project is not None else None, app)
    models = _model_entries(app, project, cat, presets)
    embedder = next((e for e in models if e.feature == "model.embedder"), None)
    entries = [
        *models,
        *_literature_entries(app, project, embedder=embedder),
        *_venue_download_entries(),
        *_component_entries(mirrors),
        *_connection_entries(app, presets),
        *_compute_entries(app),
        *_update_entries(app, install_record),
        *_telemetry_entries(app),
    ]
    return DataFlowReport(
        scope="project" if project is not None else "app",
        external_search=settings.external_search,
        local_models_only=bool(project and project.privacy.local_models_only),
        zdr_only=bool(project and project.privacy.zdr_only),
        crash_reports=app.telemetry.crash_reports,
        entries=entries,
    )


def egress_allowlist(
    app: AppConfig,
    project: ProjectConfig | None = None,
    *,
    include_on_request: bool = False,
    presets: Mapping[str, ProviderPreset] | None = None,
    mirrors: EffectiveMirrors | None = None,
    install_record: InstallRecord | None = None,
) -> frozenset[str]:
    """Hosts Orange may contact with this configuration (plan §5.18 "只允许访问你配置过的模型
    Provider 和文献 API"): the configured and enabled providers' hosts and, unless
    ``external_search = "off"``, the enabled literature search sources and identifier helpers
    (``doi.org``, DataCite, OpenCitations, Unpaywall with a contact e-mail); the release feed's host
    when ``[updates] auto_check`` is on. ``include_on_request`` adds what only an explicit action of the
    user contacts: ranking-list downloads, component installs, API connection tests, compute servers,
    full-text downloads (their known hosts; the open-access hosts a literature service names for a
    work cannot be listed in advance), update checks and installs.
    Providers on this computer are left out (loopback is never egress); the user's own servers are in."""
    presets = presets if presets is not None else load_presets()
    hosts: set[str] = set()
    for pid, cfg in app.providers.items():
        if cfg.enabled and provider_locality(pid, app.providers, presets) != "this_machine":
            hosts.update(provider_hosts(cfg, presets.get(cfg.preset or pid)))
    settings = LiteratureSettings.resolve(project.literature if project is not None else None, app)
    if settings.external_search != "off":
        hosts.update(_service_hosts(settings, settings.sources, settings.helpers))
    if app.updates.auto_check:  # the server reads the release feed about once a day on its own
        hosts.update(e for entry in _update_entries(app)[:1] if entry.status == "active" for e in entry.endpoints)
    if include_on_request:
        mirrors = mirrors if mirrors is not None else effective_mirrors(app)
        for entry in (
            *_venue_download_entries(),
            *_component_entries(mirrors),
            *_connection_entries(app, presets),
            *_compute_entries(app),
            *_update_entries(app, install_record),
            *_literature_entries(app, project),
        ):
            if entry.status != "off":  # what a setting switched off is not contacted
                hosts.update(entry.endpoints)
    return frozenset(h.lower() for h in hosts)


def registry_hosts(presets: Mapping[str, ProviderPreset] | None = None) -> frozenset[str]:
    """Every host the registry can name with *some* configuration (the drift test's reference): the
    literature, venue, full-text, update and component endpoints (all mirror presets included), the known
    APIs and every provider preset's hosts."""
    presets = presets if presets is not None else load_presets()
    hosts: set[str] = set(_hosts([*LITERATURE_ENDPOINTS.values(), *HELPER_ENDPOINTS.values()]))
    hosts.update(FULLTEXT_HOSTS)
    hosts.update(_hosts([DEFAULT_FEED_URL]))
    hosts.add(RELEASE_DOWNLOAD_HOST)
    hosts.update(GITHUB_ASSET_HOSTS)
    hosts.update(_installer_hosts(None))
    hosts.update(_hosts(str(info["base_url"]) for info in KNOWN_APIS.values()))
    for entry in _venue_download_entries():
        hosts.update(entry.endpoints)
    for name in MIRROR_PRESETS:
        hosts.update(_installer_hosts(InstallRecord(mirror=name)))  # type: ignore[arg-type]
    for mirror in (None, *MIRROR_PRESETS.values()):
        values = {} if mirror is None else mirror.model_dump(exclude={"uv_download", "model_source"})
        # "auto": both model hubs of the preset may be used
        mirrors = EffectiveMirrors(**values, model_source="auto")
        for entry in _component_entries(mirrors):
            hosts.update(entry.endpoints)
    for preset in presets.values():
        hosts.update(preset.all_hosts())
        for kind in getattr(preset, "alt_base_urls", {}) or {}:
            hosts.update(preset.all_hosts(kind))
    return frozenset(hosts)
