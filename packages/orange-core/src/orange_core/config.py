"""Configuration files: ``orange.toml`` (:class:`ProjectConfig`) and ``~/.orange/config.toml`` (:class:`AppConfig`).

Both are plain TOML validated by Pydantic. Every key is documented on the model fields below (the
attribute docstrings also become JSON-schema descriptions, which the settings page shows).

Forward compatibility: every section accepts unknown keys and keeps them (``extra="allow"``), so a
file written by a newer Orange — or hand-edited with extra keys — survives a load/save round trip.
TOML comments are *not* preserved when Orange rewrites a file (no comment-preserving TOML writer is
in the dependency set); the header comment is regenerated.

Model routing is three-level (plan §5.7): app defaults (``AppConfig.models``) → project
(``ProjectConfig.models``) → per task. Model references are always ``"provider:model"`` with an
exact snapshot id.
"""

from __future__ import annotations

import os
import re
import tempfile
import tomllib
import uuid
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from orange_core.clock import utcnow
from orange_core.errors import ConflictError, NotFoundError, OrangeError
from orange_core.hosts import (
    HostValueError,
    validate_identity_file,
    validate_jump_host,
    validate_remote_path,
    validate_ssh_host,
    validate_ssh_user,
)
from orange_core.runtime_api import ModelRef

__all__ = [
    "BACKEND_ID_RE",
    "PERMISSION_TOOL_RE",
    "SUPPORTED_SCHEMA_VERSION",
    "ApiConfig",
    "AppConfig",
    "ApprovalsReviewer",
    "BudgetSection",
    "ComponentsSection",
    "ComputeBackendConfig",
    "ComputeSection",
    "ConfigConflict",
    "ConfigError",
    "ConfigNotFound",
    "ConfigParseError",
    "ConfigUnreadable",
    "ExecutorsSection",
    "ExploreSection",
    "GitSection",
    "JobsSection",
    "KbSection",
    "LiteratureSection",
    "LocaleSection",
    "MirrorsSection",
    "ModelPrice",
    "ModelsSection",
    "MveSection",
    "PermissionMode",
    "PermissionRule",
    "PermissionsSection",
    "PointsSection",
    "PrivacySection",
    "ProjectConfig",
    "ProjectPermissionsSection",
    "ProjectSection",
    "ProviderConfig",
    "ServerSection",
    "TelemetrySection",
    "VenueTarget",
    "VenuesSection",
    "changed_keys",
    "check_mirror_url",
    "config_schema_version",
    "dump_toml",
    "has_config",
    "load_app_config",
    "load_project_config",
    "patch_config",
    "read_toml",
    "save_app_config",
    "save_project_config",
    "set_project_workspace_id",
    "set_schema_version",
    "validate_project_config",
]

#: Highest ``schema_version`` of ``orange.toml`` / ``config.toml`` this program understands.
#: A workspace with a newer version opens read-only (plan §5.19).
SUPPORTED_SCHEMA_VERSION = 1

UiLocale = Literal["en", "zh-CN"]

C = TypeVar("C", bound=BaseModel)


class ConfigError(OrangeError):
    """A configuration file exists but does not validate."""

    code = "config.invalid"
    http_status = 422


class ConfigParseError(ConfigError):
    """A configuration file is not valid TOML."""

    code = "config.parse_error"


class ConfigUnreadable(ConfigError):
    """A configuration file, or the folder it is in, cannot be read (``details``: ``path``, ``error``)."""

    code = "config.unreadable"

    def __init__(self, path: Path, exc: OSError) -> None:
        reason = exc.strerror or str(exc)
        super().__init__(f"cannot read {path}: {reason}", details={"path": str(path), "error": reason})


class ConfigNotFound(NotFoundError):
    code = "config.not_found"


class ConfigConflict(ConflictError):
    """``orange.toml`` changed on disk (hand edit) since it was loaded; reload it before saving."""

    code = "config.conflict"


class _Section(BaseModel):
    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True, validate_assignment=True)


def _check_model_ref(value: str) -> str:
    ModelRef.parse(value)  # raises ValueError with a readable message
    return value


# ============================================================================================
# orange.toml
# ============================================================================================


class ProjectSection(_Section):
    """``[project]`` — identity of the workspace."""

    workspace_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    """Stable UUID4 of the workspace (registry key, event subject). Never change it by hand."""
    name: str = "Untitled project"
    """Human-readable project name shown in the CLI and web board."""
    created_at: datetime = Field(default_factory=lambda: utcnow().replace(microsecond=0))
    """When ``orange init`` created the workspace (UTC)."""

    @field_validator("workspace_id")
    @classmethod
    def _uuid(cls, v: str) -> str:
        try:
            uuid.UUID(v)
        except ValueError as exc:
            raise ValueError(f"workspace_id must be a UUID, got {v!r}") from exc
        return v


class LocaleSection(_Section):
    """``[locale]`` — the three language settings (plan §5.13)."""

    ui_locale: UiLocale = "en"
    """Interface language of CLI and web: ``en`` or ``zh-CN``."""
    agent_language: str = "en"
    """BCP-47 language for conversation, questions and reports written by agents (e.g. ``zh-CN``)."""
    paper_language: str = "en"
    """Default language of papers; drives template, ctex/xeCJK, citation style. Per-paper override possible."""


class VenueTarget(_Section):
    """One entry of ``[[venues.targets]]``."""

    id: str
    """Venue or tier profile id (e.g. ``ccf-a``, ``neurips``), see ``content/kb-venues``."""
    priority: Literal["primary", "secondary", "fallback"] = "primary"
    """Target priority: primary / secondary / fallback (plan §5.4 save rule)."""


class VenuesSection(_Section):
    """``[venues]`` — target venues and evaluation systems (plan §5.4)."""

    systems: list[str] = Field(default_factory=list)
    """Rating systems used to compare tiers, e.g. ``["ccf", "cas"]``. Tiers are only compared within a system."""
    save_threshold: Literal["borderline", "meets"] = "borderline"
    """A point is kept when it reaches this verdict on at least one target: ``borderline`` (default) or ``meets``."""
    targets: list[VenueTarget] = Field(default_factory=list)
    """Target venues / tiers with priorities. Without priorities all targets are treated equally."""
    assess_on_select: bool = True
    """Fine assessment after selection (plan D11a): when a point is selected with a primary venue that has a
    venue profile, a background ``assess`` job assesses it against that venue with the whole judge panel."""


class PointsSection(_Section):
    """``[points]`` — research-point verification and questioning policy (plan §5.2, §5.6)."""

    verify_mode: Literal["auto", "manual"] = "auto"
    """``auto``: queued points are verified automatically; ``manual``: only on explicit request."""
    verify_depth: Literal["quick", "standard", "deep"] = "standard"
    """Default verification depth: ``quick`` = literature scan + reasoning verification by two
    judge-panel families; ``standard`` = the same for now (no experiment runner; recorded as a
    reasoning fallback); ``deep`` = a third family verifies the reasoning and every target gets a
    venue assessment."""
    ask_policy: Literal["balanced", "strict"] = "balanced"
    """``balanced``: blocking rule decides what to ask; ``strict``: every gap becomes a question."""
    revise_after_review: bool = True
    """When reasoning verification fails for an agent-proposed point at ``standard`` or ``deep`` depth
    (and no hard gate failed), revise the card once from the reviewers' objections and verify the
    revised card from the start."""


class ExploreSection(_Section):
    """``[explore]`` — autonomous exploration funnel (plan §5.5)."""

    max_rounds: int = Field(10, ge=1)
    """Maximum exploration rounds per window."""
    top_k: int = Field(3, ge=1)
    """Candidates promoted to verification per round."""
    idle_rounds_stop: int = Field(3, ge=1)
    """Stop after this many consecutive rounds without a new point."""
    explorers: list[str] = Field(default_factory=lambda: ["gap", "transfer", "data"])
    """Explorer perspectives run in parallel each round."""
    cards_per_explorer: int = Field(3, ge=1)
    """Idea cards each explorer returns per round."""
    max_hours: float = Field(8.0, gt=0)
    """Wall-clock limit of one autonomous window (hours)."""
    exploration_c: float = Field(0.5, ge=0)
    """Exploration bonus coefficient (UCB-style) used when selecting top-k."""
    candidate_max_unselected_rounds: int = Field(3, ge=1)
    """A candidate not selected for this many rounds is retired."""
    literature_watch_points: int = Field(3, ge=0)
    """Literature watch (plan §5.2 flag ``stale``): at the start of each exploration, at most this many
    verified / selected / in-progress points are looked up again for newly published colliding work
    (keyword queries only; one novelty-critic call per point that has new papers). ``0`` = off."""
    literature_watch_days: int = Field(30, ge=1)
    """A point is looked up again at most once in this many days (counted from its last check, else
    from its verification)."""
    use_my_reasons: bool = True
    """Tell the explorers what the user wrote when rating or archiving earlier research points (the client
    that starts an exploration shows the text first). ``false``: no exploration of this project gets it."""


class BudgetSection(_Section):
    """``[budget]`` — money limits, in ``currency`` units (plan §5.9)."""

    currency: Literal["CNY", "USD"] = "CNY"
    """Currency used for all limits and reports."""
    usd_to_cny: float = Field(7.2, gt=0)
    """User-settable FX rate used to convert provider prices (USD) to CNY."""
    project_limit: float | None = Field(None, ge=0)
    """Hard limit for the whole project; omit for no project limit."""
    explore_window: float = Field(50.0, ge=0)
    """Default budget of one autonomous exploration window."""
    per_point_verify: float = Field(10.0, ge=0)
    """Default budget for verifying one point."""
    verify_cost_target: float = Field(5.0, ge=0)
    """Target for the median (P50) cost of verifying one point, checked by ``orange budget report``
    (plan M0 P1-4 cost baseline). A target, not a limit: nothing is stopped when it is exceeded."""
    contract_approval_over: float = Field(20.0, ge=0)
    """Unused: Orange does not run experiments, so there is nothing to approve. Still accepted so that
    existing orange.toml files load."""


class MveSection(_Section):
    """``[mve]`` — limits of minimal verification experiments (plan §5.10)."""

    wall_clock_hours: float = Field(2, gt=0)
    """Wall-clock limit per MVE."""
    gpu_hours: float = Field(1, ge=0)
    """GPU-hour limit per MVE."""
    llm_cost_per_point: float = Field(10.0, ge=0)
    """LLM spend limit per point for MVE design and analysis (``budget.currency``)."""


class ModelsSection(_Section):
    """``[models]`` — role → model routing (plan §5.7). Same shape at app and project level."""

    roles: dict[str, str] = Field(default_factory=dict)
    """Role id → ``"provider:model"`` (exact snapshot id), e.g. ``{"explorer": "deepseek:deepseek-v3.2"}``."""
    panels: dict[str, list[str]] = Field(default_factory=dict)
    """Multi-model panels, e.g. ``{"judge": ["openai:gpt-5.1", "anthropic:claude-sonnet-4-5"]}``."""
    fallbacks: dict[str, list[str]] = Field(default_factory=dict)
    """Role id → ordered fallback models used when the primary is unavailable."""

    @field_validator("roles")
    @classmethod
    def _roles(cls, v: dict[str, str]) -> dict[str, str]:
        for ref in v.values():
            _check_model_ref(ref)
        return v

    @field_validator("panels", "fallbacks")
    @classmethod
    def _lists(cls, v: dict[str, list[str]]) -> dict[str, list[str]]:
        for refs in v.values():
            for ref in refs:
                _check_model_ref(ref)
        return v


class LiteratureSection(_Section):
    """``[literature]`` — literature sources (plan §5.8)."""

    sources: list[str] = Field(
        default_factory=lambda: ["openalex", "crossref", "arxiv", "dblp", "openreview", "europepmc"]
    )
    """Enabled search sources, queried in this order: ``openalex``, ``crossref``, ``arxiv``, ``dblp``,
    ``openreview``, ``europepmc`` and — opt-in, non-commercial terms — ``semantic_scholar`` (used only
    when an ``[apis.<id>]`` entry of that kind is enabled too). A project created before OpenReview and
    Europe PMC existed keeps the list it has; add them here to use them."""
    mailto: str | None = None
    """Contact e-mail for polite pools (OpenAlex / Crossref / Unpaywall); falls back to the app-level API config."""
    external_search: Literal["off", "keywords_only", "full"] = "keywords_only"
    """What may leave the machine: ``off`` (local mirror only), ``keywords_only`` (default), ``full`` (abstract-level text for semantic search)."""
    dblp_keyword_search: bool = False
    """Also send keyword searches to dblp's SPARQL endpoint. Off by default: multi-term SPARQL filters
    time out server-side; exact-title lookups for citation checks always use dblp."""
    doi_cross_check: bool = True
    """Before a reference is verified, confirm a DOI that only an aggregator (OpenAlex, Europe PMC,
    Semantic Scholar, dblp) reported with its registry (Crossref, else doi.org and DataCite). A DOI no
    registry holds fails a reference that cites it, and is dropped from a work found by its title."""
    query_expansion: bool = True
    """Before the quick verification of a point that has no search queries (one you added), ask the
    ``literature_scout`` model for keyword queries in the field's vocabulary. The model sees the card
    (like every model Orange uses); only the keywords reach the literature services. Skipped when no
    model is routed to ``literature_scout``."""


class KbSection(_Section):
    """``[kb]`` — the knowledge base (plan §5.8, §D8). In ``orange.toml`` a key overrides the app's."""

    embedding_dimensions: int | None = Field(None, ge=1, le=65536)
    """Vector size of the model routed to the ``embedder`` role. Unset: Orange asks the model once (one
    short request) and remembers the answer."""
    request_dimensions: bool = False
    """Ask the embedding API for ``embedding_dimensions`` (models that can shorten their vectors, such
    as ``text-embedding-3-*`` or Qwen3-Embedding). Off: the model's own size must equal it."""
    watch: bool = True
    """Re-index ``knowledge/`` automatically when its files change (the server checks every few
    seconds). Off: run ``orange kb refresh`` after a change (searches still refresh first)."""


class PrivacySection(_Section):
    """``[privacy]`` (plan §5.18)."""

    local_models_only: bool = False
    """Refuse every non-local model provider for this project (unpublished ideas)."""
    zdr_only: bool = False
    """Allow only zero-data-retention providers for this project: models on this computer or on your
    own server (they count as ZDR), and providers you marked ``zero_data_retention`` (your account has
    a zero-data-retention agreement). Both modes may be on; ``local_models_only`` is the stricter one."""


#: ``PermissionRule.tool``: a tool name (``update_point``), a tool group (``group:points``) or ``*``.
PERMISSION_TOOL_RE = re.compile(r"^(\*|[a-z][a-z0-9_]{0,63}|group:[a-z][a-z0-9_]{0,63})$")

PermissionMode = Literal["default", "accept_edits", "read_only", "bypass"]
ApprovalsReviewer = Literal["user", "auto_review"]


class PermissionRule(_Section):
    """One allow / ask / deny rule (``[[permissions.rules]]``; ``docs/dev/PRIVACY.md`` "Permissions").

    Only the shape is checked here; the server rejects rules naming a tool or group that does not
    exist, and a policy holding such a rule denies every tool with side effects (fail closed)."""

    tool: str = Field(min_length=1, max_length=70)
    """A tool name (``update_point``), a tool group (``group:points``) or ``*`` (every tool)."""
    resource: str = Field("*", min_length=1, max_length=200)
    """``fnmatch`` pattern over what the call acts on: a point id (``P0007``, ``P00*``), ``new`` for an
    added point, ``explore`` for an exploration; ``*`` = anything."""
    action: Literal["allow", "ask", "deny"]
    """``allow`` runs the call, ``ask`` waits for your approval, ``deny`` refuses it. When several rules
    match a call, deny beats ask and ask beats allow."""

    @field_validator("tool")
    @classmethod
    def _tool_shape(cls, value: str) -> str:
        value = value.strip()
        if not PERMISSION_TOOL_RE.match(value):
            raise ValueError("expected a tool name, 'group:<group>' or '*'")
        return value


class PermissionsSection(_Section):
    """``[permissions]`` of the app config — what the chat agent may do without asking (plan D1′).

    Agent roles keep their fixed tool sets whatever this says (a background role never gets a tool
    that changes anything); these settings only narrow or widen approvals inside those limits."""

    project_may_relax: bool = False
    """Allow projects to increase tool access or delegate human approvals to a model."""

    mode: PermissionMode = "default"
    """``default``: the agent may change your project records (add points, queue verification) but asks
    before editing a point's card and before starting work that spends money; ``accept_edits``: it also
    edits cards without asking, and still asks before spending; ``read_only``: it may only read
    (AgentScope's EXPLORE mode; renamed because "explore" already means Orange's exploration jobs);
    ``bypass``: nothing is asked (budget limits and deny rules still hold)."""
    rules: list[PermissionRule] = Field(default_factory=list)
    """Allow / ask / deny rules; they apply before the mode's defaults."""
    approvals_reviewer: ApprovalsReviewer = "user"
    """Who answers approval requests: ``user`` (you, in the chat) or ``auto_review`` (a reviewer model
    of the ``approval_reviewer`` role decides; when it cannot, the request comes back to you)."""


class ProjectPermissionsSection(_Section):
    """``[permissions]`` of a project: tightens the app policy unless the app allows projects to relax it."""

    mode: PermissionMode | None = None
    """This project's mode (see the app config); empty = the app's."""
    rules: list[PermissionRule] = Field(default_factory=list)
    """Rules of this project, applied together with the app's rules."""
    approvals_reviewer: ApprovalsReviewer | None = None
    """This project's approval reviewer; empty = the app's."""


class GitSection(_Section):
    """``[git]`` (plan §5.19)."""

    auto_commit: bool = True
    """Commit a snapshot automatically after each completed stage."""
    hide_in_gui: bool = True
    """Hide git concepts in the web UI (snapshots are still taken)."""


#: Compute backend ids (``[compute.backends.<id>]``, ``[executors] default``): like provider ids.
BACKEND_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")


class ExecutorsSection(_Section):
    """``[executors]`` (plan §5.10)."""

    default: str = "local"
    """Compute backend for this project's experiments: ``local`` (this computer) or the id of a server
    defined in the app config under ``[compute.backends.<id>]``. Orange does not run experiments
    automatically yet; the backend is recorded with imported runs and used once execution exists.
    Any value written by an older version still loads (``orange compute default`` only writes ids
    of configured servers); an id that names no server simply matches none."""


class ProjectConfig(_Section):
    """``orange.toml`` — the project manifest. Top-level key ``schema_version`` plus the sections below."""

    schema_version: int = Field(SUPPORTED_SCHEMA_VERSION, ge=1)
    """Format version of this file; newer than :data:`SUPPORTED_SCHEMA_VERSION` → read-only workspace."""
    project: ProjectSection = Field(default_factory=ProjectSection)
    """Identity of the workspace: id, name, creation time."""
    locale: LocaleSection = Field(default_factory=LocaleSection)
    """Interface, agent and paper languages."""
    venues: VenuesSection = Field(default_factory=VenuesSection)
    """Target venues and rating systems."""
    points: PointsSection = Field(default_factory=PointsSection)
    """Research-point verification and questioning policy."""
    explore: ExploreSection = Field(default_factory=ExploreSection)
    """Autonomous exploration limits."""
    budget: BudgetSection = Field(default_factory=BudgetSection)
    """Money limits and currency."""
    mve: MveSection = Field(default_factory=MveSection)
    """Limits of minimal verification experiments."""
    models: ModelsSection = Field(default_factory=ModelsSection)
    """Project-level model routing (overrides the app defaults)."""
    literature: LiteratureSection = Field(default_factory=LiteratureSection)
    """Literature sources and what may be sent to them."""
    kb: KbSection = Field(default_factory=KbSection)
    """Knowledge-base settings of this project (override the app's)."""
    privacy: PrivacySection = Field(default_factory=PrivacySection)
    """Privacy restrictions for this project."""
    permissions: ProjectPermissionsSection = Field(default_factory=ProjectPermissionsSection)
    """What the chat agent may do without asking in this project (adds to the app's rules)."""
    git: GitSection = Field(default_factory=GitSection)
    """Automatic git snapshots."""
    executors: ExecutorsSection = Field(default_factory=ExecutorsSection)
    """Where experiments run."""


# ============================================================================================
# ~/.orange/config.toml
# ============================================================================================


class ModelPrice(_Section):
    """User's final rates per million tokens, in the indicated currency."""

    input: float = Field(ge=0, allow_inf_nan=False)
    """Uncached input price."""
    output: float = Field(ge=0, allow_inf_nan=False)
    """Output price."""
    cache_read: float | None = Field(None, ge=0, allow_inf_nan=False)
    """Cached input (cache read) price; defaults to the input price."""
    cache_write: float | None = Field(None, ge=0, allow_inf_nan=False)
    """Cache write price, defaults to the input price."""
    currency: Literal["USD", "CNY"] = "USD"
    """Currency of these rates."""


class ProviderConfig(_Section):
    """``[providers.<id>]`` — a model provider (plan §5.9). Keys live in the keyring; only ``key_ref`` is stored."""

    kind: Literal["openai-compatible", "anthropic-compatible", "gemini", "local"]
    """Wire protocol family."""
    base_url: str | None = None
    """API base URL (required for most openai-compatible providers)."""
    region: Literal["cn", "intl"] | None = None
    """Region of the endpoint (mainland China or international), used for presets and data-flow display."""
    key_ref: str | None = None
    """Id of the API key in the secret store (``orange_core.secrets``); never the key itself."""
    label: str | None = None
    """Display name."""
    price_multiplier: float | None = Field(None, ge=0, le=1000, allow_inf_nan=False)
    """Factor applied to catalog and reference prices. Zero means free."""
    model_prices: dict[str, ModelPrice] = Field(default_factory=dict, exclude_if=lambda prices: not prices)
    """Exact model id to final price. Overrides the multiplier."""
    enabled: bool = True
    """Disabled providers are never routed to."""
    preset: str | None = None
    """Built-in preset this provider was created from (``content/catalog``), if any."""
    zero_data_retention: bool = False
    """Set by the user: "I have a zero-data-retention agreement / ZDR is enabled for this provider
    account" (vendors grant ZDR per account, e.g. on request for enterprise API keys). Orange cannot
    verify it and the built-in presets make no ZDR claims; only with this flag does ``[privacy]
    zdr_only`` accept a cloud provider (local ones always count)."""
    self_hosted: bool = False
    """Set by the user: "I run this model server myself" (a vLLM / Ollama / LM Studio server in the
    lab or on a cloud machine I control). Only then does ``[privacy] local_models_only`` accept a
    ``base_url`` that is not on this computer; the data-flow display shows "your server <host>".
    Requires a ``base_url``."""
    self_hosted_host: str | None = None
    """Host the ``self_hosted`` flag was given for (written together with it by ``orange provider
    self-hosted`` / the settings page). The flag counts only while ``base_url`` still points to this
    host: a ``base_url`` changed later (``PATCH /config``, a hand edit) is a server on the network
    again until the user confirms it. Hand-written configs set both keys."""
    max_concurrent: int | None = Field(None, ge=1, le=1024)
    """At most this many requests to this provider in flight at once (plan §5.5 machine-level
    scheduling). The limit is shared by every project, job and chat turn of the Orange server. Unset:
    8 (``orange_core.models.providers.DEFAULT_PROVIDER_MAX_CONCURRENT``). Waiting for a free slot counts
    toward a call's time limit."""
    requests_per_minute: int | None = Field(None, ge=1, le=100_000)
    """At most this many requests started per rolling minute, shared like ``max_concurrent``. Unset:
    no per-minute limit."""

    @field_validator("self_hosted_host")
    @classmethod
    def _host_lower(cls, v: str | None) -> str | None:
        text = (v or "").strip().strip("[]").lower()
        return text or None

    @model_validator(mode="after")
    def _self_hosted_needs_url(self) -> ProviderConfig:
        if self.self_hosted and not (self.base_url or "").strip():
            raise ValueError("self_hosted needs a base_url (the address of your server)")
        return self


class ApiConfig(_Section):
    """``[apis.<id>]`` — a non-model API (OpenAlex, Crossref, Semantic Scholar, Zotero …)."""

    kind: str
    """API kind, e.g. ``openalex``, ``crossref``, ``semantic_scholar``, ``zotero``."""
    key_ref: str | None = None
    """Secret-store id of the API key / token, if the API needs one."""
    mailto: str | None = None
    """Contact e-mail for polite pools."""
    base_url: str | None = None
    """Override of the default endpoint."""
    enabled: bool = True
    """Disabled APIs are never called."""


class ComputeBackendConfig(_Section):
    """``[compute.backends.<id>]`` — a machine that runs computations: a GPU server, a lab
    workstation, a cloud VM (plan §5.10, D7). Machine-level, like providers.

    Orange never stores passwords or private keys here: SSH authentication uses your SSH agent, your
    ``~/.ssh/config`` or the key file named by ``identity_file`` (only its path is stored).
    Plugin kinds may add their own keys (kept as extra keys).
    """

    kind: str = "ssh"
    """Backend kind: ``ssh`` (built in) or a kind provided by a plugin (entry point group
    ``orange.compute_backends``). The built-in ``local`` backend (this computer) needs no entry."""
    host: str | None = None
    """Host name, IP address or ``~/.ssh/config`` alias of the server (``ssh`` kind: required)."""
    user: str | None = None
    """Remote user name; empty = the user from ``~/.ssh/config`` or your local user name."""
    port: int | None = Field(None, ge=1, le=65535)
    """SSH port; empty = 22 or the port from ``~/.ssh/config``."""
    identity_file: str | None = None
    """Path of the private key file to use (``ssh -i``). Only the path is stored, never the key."""
    jump_host: str | None = None
    """Bastion host(s) to go through (``ssh -J``): ``[user@]host[:port]``, several separated by commas."""
    remote_workdir: str | None = None
    """Directory on the server where Orange will place runs once remote execution exists."""
    connect_timeout_s: int = Field(10, ge=1, le=120)
    """Seconds to wait for the connection (``ssh -o ConnectTimeout``)."""
    label: str | None = None
    """Display name."""
    notes: str | None = None
    """Free-form notes (e.g. GPU type, who to ask for access)."""

    @field_validator("kind")
    @classmethod
    def _kind(cls, v: str) -> str:
        if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", v):
            raise ValueError(f"kind must be lower-case letters, digits, '-', '_', got {v!r}")
        return v

    @field_validator("host")
    @classmethod
    def _host(cls, v: str | None) -> str | None:
        return _host_value(v, validate_ssh_host)

    @field_validator("user")
    @classmethod
    def _user(cls, v: str | None) -> str | None:
        return _host_value(v, validate_ssh_user)

    @field_validator("jump_host")
    @classmethod
    def _jump(cls, v: str | None) -> str | None:
        return _host_value(v, validate_jump_host)

    @field_validator("identity_file")
    @classmethod
    def _identity(cls, v: str | None) -> str | None:
        return _host_value(v, validate_identity_file)

    @field_validator("remote_workdir")
    @classmethod
    def _workdir(cls, v: str | None) -> str | None:
        return _host_value(v, validate_remote_path)

    @model_validator(mode="after")
    def _ssh_needs_host(self) -> ComputeBackendConfig:
        if self.kind == "ssh" and not self.host:
            raise ValueError("an ssh backend needs a host")
        if self.kind == "local":
            raise ValueError("'local' is built in (this computer) and cannot be defined in config.toml")
        return self


def _host_value(value: str | None, check: Any) -> str | None:
    if value is None:
        return None
    try:
        return check(value)
    except HostValueError as exc:
        raise ValueError(str(exc)) from None


class ComputeSection(_Section):
    """``[compute]`` — servers that run computations (plan §5.10). Experiments are not run
    automatically yet; results computed elsewhere are imported with ``orange run import``."""

    backends: dict[str, ComputeBackendConfig] = Field(default_factory=dict)
    """Backend id → server definition. Ids: lower-case letters, digits, ``-``, ``_``; not ``local``."""

    @field_validator("backends")
    @classmethod
    def _ids(cls, v: dict[str, ComputeBackendConfig]) -> dict[str, ComputeBackendConfig]:
        for backend_id in v:
            if not BACKEND_ID_RE.match(backend_id) or backend_id == "local":
                raise ValueError(f"invalid compute backend id {backend_id!r}")
        return v


class ServerSection(_Section):
    """``[server]``."""

    port: int = Field(0, ge=0, le=65535)
    """Local HTTP port; 0 picks the port of the last start, or a free one, at start-up."""


class TelemetrySection(_Section):
    """``[telemetry]`` (plan §5.18: zero telemetry by default)."""

    crash_reports: bool = False
    """Keep crash reports on this computer (``~/.orange/crash-reports/``), off by default. A report
    holds only the error type, Orange's error code, the code location (module, function, line) and
    the versions — never prompts, research points, papers, literature, file paths or error messages.
    Nothing is sent anywhere: attach a report to a bug report yourself if you want
    (``orange crash-reports``, ``orange_core.privacy.crash``)."""


#: Characters a mirror URL may contain (no spaces, quotes or backslashes: the URL ends up in TOML files,
#: environment variables and messages).
_URL_RE = re.compile(r"^https?://[A-Za-z0-9.-]+(:[0-9]{1,5})?(/[A-Za-z0-9._~:/?#@!&()*+,;=%-]*)?$")


def check_mirror_url(value: str) -> str:
    """Validate a mirror URL: ``http(s)://host[:port][/path]``, without a user name or password.

    Credentials are refused because ``config.toml`` and ``runtime/install.toml`` are plain text; a mirror
    that needs a login belongs in uv's own configuration (``uv.toml`` / ``UV_INDEX_*`` variables).
    Raises ``ValueError`` (a readable message) otherwise; returns the URL without a trailing space.
    """
    text = value.strip()
    authority = text.split("://", 1)[-1].split("/", 1)[0]
    if "@" in authority:
        raise ValueError("a mirror URL must not contain a user name or password")
    if not _URL_RE.match(text):
        raise ValueError(f"not a mirror URL (http:// or https://, a host, no spaces or quotes): {text!r}")
    return text


class MirrorsSection(_Section):
    """``[mirrors]`` — download mirrors (plan §5.16 "国内网络") for the optional components (local
    embedding models, MinerU, GROBID, TeX), which build their own uv environments and download models.

    Unset keys fall back to what ``packaging/install.sh`` remembered (``--mirror cn`` …) and to the preset;
    :func:`orange_core.mirrors.effective_mirrors` merges them. Nothing here changes Orange's own model or
    literature requests."""

    preset: Literal["cn", "none"] | None = None
    """``cn``: start from the mainland-China mirrors (``orange_core.mirrors.PRESETS``); ``none``: no preset,
    even if the installer used one; unset: the installer's choice."""
    pypi_index: str | None = None
    """PyPI "simple" index for the uv environments of optional components (``UV_DEFAULT_INDEX``)."""
    python_downloads: str | None = None
    """Mirror of the python-build-standalone releases (``UV_PYTHON_INSTALL_MIRROR``)."""
    hf_endpoint: str | None = None
    """Hugging Face Hub endpoint for model downloads (``HF_ENDPOINT``), e.g. ``https://hf-mirror.com``."""
    modelscope_endpoint: str | None = None
    """ModelScope endpoint (``MODELSCOPE_ENDPOINT``), e.g. ``https://modelscope.cn``."""
    model_source: Literal["auto", "huggingface", "modelscope"] | None = None
    """Where optional components download models from (MinerU: ``MINERU_MODEL_SOURCE``)."""

    @field_validator("pypi_index", "python_downloads", "hf_endpoint", "modelscope_endpoint")
    @classmethod
    def _url(cls, value: str | None) -> str | None:
        return None if value is None else check_mirror_url(value)


class ComponentsSection(_Section):
    """``[components]`` — how Orange uses the optional components (plan §5.16; ``docs/dev/COMPONENTS.md``).

    Components are only downloaded by ``orange component install <id>``; these keys never trigger a
    download, they only say whether an installed component is used."""

    pdf_parser: Literal["auto", "pypdf"] = "auto"
    """Knowledge-base PDF text: ``auto`` = MinerU (tier 1) when the ``mineru`` component is installed,
    else the built-in pypdf reader; ``pypdf`` = always the built-in reader."""
    pdf_metadata: Literal["auto", "off"] = "auto"
    """PDF titles and references: ``auto`` = GROBID when the ``grobid`` component is installed and Docker
    runs; ``off`` = never start GROBID."""
    device: Literal["auto", "cpu"] = "auto"
    """Where local models run: ``auto`` = GPU when the component finds one (CUDA, Apple MPS), else CPU."""
    worker_idle_s: int = Field(300, ge=30, le=86400)
    """Seconds an unused component process (local model, MinerU, GROBID container) stays loaded."""


class UpdatesSection(_Section):
    """``[updates]`` — new Orange versions (plan §5.16 "更新"; ``orange self check|update``).

    Orange never installs an update on its own: ``orange self update`` does, after asking, with a backup
    first and the workspace migrations afterwards. Checking for a new version reads the release feed
    (one GET request; nothing about you or your research is sent)."""

    channel: Literal["stable", "beta"] = "stable"
    """``stable``: releases only; ``beta``: pre-releases (alphas, betas, release candidates) too."""
    auto_check: bool = False
    """Let the local server look at the release feed about once a day. Off by default: Orange makes no
    network request on its own. Without it, ``orange self check`` (or the web Settings page) checks."""
    remind: bool = True
    """Remind you in the command line and the web UI when the last check found a newer version, and
    suggest a check when none happened for 30 days."""
    feed_url: str | None = None
    """Where the list of releases comes from: an ``https://`` URL or a local file (``file://`` URL or
    absolute path) in the JSON shape of GitHub's release list. Unset: the GitHub releases of Orange.
    ``ORANGE_UPDATE_FEED`` overrides it."""
    keep_backups: int = Field(3, ge=0)
    """How many backups made by ``orange self update`` are kept (``~/.orange/backups/``, with the
    workspace archives they list); older ones are removed when a new one is made. ``0`` keeps all.
    Backups made by ``orange self backup`` are never removed."""

    @field_validator("feed_url")
    @classmethod
    def _feed(cls, value: str | None) -> str | None:
        if value is None:
            return None
        from orange_core.updates.feed import check_feed_location

        return check_feed_location(value)


class JobsSection(_Section):
    """``[jobs]`` — the machine-wide capacity controller (plan §5.5, DeerFlow's capacity controller)."""

    max_running: int = Field(4, ge=1, le=64)
    """Background jobs that may execute at the same time on this computer, across all projects; a job
    waiting for your answer, paused or orphaned does not count. Further jobs wait in the queue."""


class NotificationsSection(_Section):
    """``[notifications]`` — local desktop alerts for the inbox (plan §5.6)."""

    os: bool = False
    """Show a desktop notification on this computer when a question is waiting for your answer: when
    it is asked and at the 12-hour reminders. It shows only the question id and the first line of the
    question; nothing leaves the computer."""


class AppConfig(_Section):
    """``~/.orange/config.toml`` — machine-wide defaults."""

    schema_version: int = Field(SUPPORTED_SCHEMA_VERSION, ge=1)
    """Format version of this file (plan §5.19); written by Orange, do not edit."""
    locale: LocaleSection = Field(default_factory=LocaleSection)
    """Default language settings for new workspaces and the UI outside a workspace."""
    models: ModelsSection = Field(default_factory=ModelsSection)
    """App-level default routing (lowest of the three routing levels)."""
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    """Provider id → provider configuration."""
    apis: dict[str, ApiConfig] = Field(default_factory=dict)
    """API id → non-model API configuration."""
    compute: ComputeSection = Field(default_factory=ComputeSection)
    """Compute servers (GPU servers, lab machines) that can run experiments."""
    server: ServerSection = Field(default_factory=ServerSection)
    """Local API server (``orange serve``)."""
    telemetry: TelemetrySection = Field(default_factory=TelemetrySection)
    """Opt-in diagnostics; everything is off by default."""
    mirrors: MirrorsSection = Field(default_factory=MirrorsSection)
    """Download mirrors for optional components (PyPI, Python builds, Hugging Face, ModelScope)."""
    kb: KbSection = Field(default_factory=KbSection)
    """Knowledge-base defaults (embedding vector size, automatic re-indexing)."""
    components: ComponentsSection = Field(default_factory=ComponentsSection)
    """Use of the installed optional components (tier-1 PDF parser, GROBID, local models)."""
    updates: UpdatesSection = Field(default_factory=UpdatesSection)
    """Update channel, automatic checks (off by default) and reminders."""
    permissions: PermissionsSection = Field(default_factory=PermissionsSection)
    """What the chat agent may do without asking (mode, allow / ask / deny rules, approval reviewer)."""
    jobs: JobsSection = Field(default_factory=JobsSection)
    """Background jobs on this computer (how many may run at the same time)."""
    notifications: NotificationsSection = Field(default_factory=NotificationsSection)
    """Desktop notifications on this computer when a question is waiting (off by default)."""


# ============================================================================================
# load / save
# ============================================================================================


def has_config(folder: Path) -> bool:
    """Whether ``folder`` has an ``orange.toml``; raises :class:`ConfigUnreadable` when nobody can tell."""
    path = folder / "orange.toml"
    try:
        return path.is_file()
    except OSError as exc:
        raise ConfigUnreadable(path, exc) from exc


def read_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML file; raises :class:`ConfigNotFound`, :class:`ConfigUnreadable` or
    :class:`ConfigParseError`."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise ConfigNotFound(f"{path} not found", details={"path": str(path)}) from exc
    except OSError as exc:
        raise ConfigUnreadable(path, exc) from exc
    try:
        return tomllib.loads(raw.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigParseError(f"{path}: {exc}", details={"path": str(path), "error": str(exc)}) from exc


def _validate(model: type[C], data: dict[str, Any], path: Path | None) -> C:
    try:
        return model.model_validate(data)
    except ValidationError as exc:
        errors = [
            {"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
            for err in exc.errors(include_url=False)
        ]
        where = str(path) if path else model.__name__
        summary = "; ".join(f"{e['loc']}: {e['msg']}" for e in errors)
        raise ConfigError(f"{where}: {summary}", details={"path": where, "errors": errors}) from exc


def _to_toml_data(model: BaseModel) -> dict[str, Any]:
    # exclude_none: TOML has no null; None means "unset" for every optional key above.
    return model.model_dump(mode="python", exclude_none=True)


def dump_toml(model: BaseModel, *, header: str | None = None) -> str:
    text = tomli_w.dumps(_to_toml_data(model))
    if header:
        lines = "".join(f"# {line}\n" if line else "#\n" for line in header.splitlines())
        text = lines + "\n" + text
    return text


def _atomic_write(path: Path, text: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        elif path.exists():
            os.chmod(tmp, path.stat().st_mode & 0o777)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


_PROJECT_HEADER = """Orange project manifest (plan §5.1). Safe to edit by hand; Orange validates it on load.
Changing it marks affected research points as stale. Docs: every key is described in orange_core/config.py."""

_APP_HEADER = """Orange app configuration (machine-wide defaults). API keys are NOT stored here: only their
key_ref ids; the keys themselves live in the system keyring."""


def config_schema_version(data: dict[str, Any], path: Path | None = None) -> int:
    """``schema_version`` of parsed config data (missing → :data:`SUPPORTED_SCHEMA_VERSION`).

    Raises :class:`ConfigError` if it is not an integer.
    """
    version = data.get("schema_version", SUPPORTED_SCHEMA_VERSION)
    if not isinstance(version, int) or isinstance(version, bool):
        where = str(path) if path else "config"
        raise ConfigError(f"{where}: schema_version must be an integer", details={"path": where})
    return version


def validate_project_config(data: dict[str, Any], path: Path | None = None) -> ProjectConfig:
    """Validate parsed ``orange.toml`` data; raises :class:`ConfigError` with per-key messages."""
    return _validate(ProjectConfig, data, path)


def load_project_config(path: Path) -> ProjectConfig:
    """Load and validate ``orange.toml``."""
    return validate_project_config(read_toml(path), path)


def save_project_config(path: Path, config: ProjectConfig) -> None:
    """Atomically write ``orange.toml`` (unknown keys preserved, comments regenerated)."""
    _atomic_write(path, dump_toml(config, header=_PROJECT_HEADER))


_TABLE_HEADER_RE = re.compile(r"^\s*\[")
_SCHEMA_LINE_RE = re.compile(r"^(\s*schema_version\s*=\s*)(\d+)(.*)$")
_WORKSPACE_ID_LINE_RE = re.compile(r"""^(\s*workspace_id\s*=\s*)(["'])([^"']*)(["'])(.*)$""")


def _edit_lines(
    path: Path, edit: Callable[[list[str]], list[str]], check: Callable[[dict[str, Any]], bool]
) -> None:
    """Apply a line edit to a TOML file, keeping comments, layout and line endings. Raises
    :class:`ConfigError` (and writes nothing) if the edited text does not parse to the wanted value."""
    text = path.read_bytes().decode("utf-8")
    lines = text.splitlines(keepends=True)
    edited = "".join(edit(lines))
    try:
        ok = check(tomllib.loads(edited))
    except tomllib.TOMLDecodeError:
        ok = False
    if not ok:
        raise ConfigError(f"{path}: cannot edit the file in place", details={"path": str(path)})
    _atomic_write(path, edited)


def set_schema_version(path: Path, version: int) -> None:
    """Set the top-level ``schema_version`` of ``orange.toml`` in place (comments and layout kept;
    the key is added before the first table when missing). Used by the migration framework."""

    def edit(lines: list[str]) -> list[str]:
        out = list(lines)
        for i, line in enumerate(out):
            if _TABLE_HEADER_RE.match(line):
                break
            m = _SCHEMA_LINE_RE.match(line.rstrip("\r\n"))
            if m:
                ending = line[len(line.rstrip("\r\n")) :]
                out[i] = f"{m.group(1)}{version}{m.group(3)}{ending or chr(10)}"
                return out
        insert_at = next((i for i, line in enumerate(out) if _TABLE_HEADER_RE.match(line)), len(out))
        return [*out[:insert_at], f"schema_version = {version}\n\n", *out[insert_at:]]

    _edit_lines(path, edit, lambda data: data.get("schema_version") == version)


def set_project_workspace_id(path: Path, workspace_id: str) -> None:
    """Set ``[project] workspace_id`` of ``orange.toml`` in place (comments and layout kept). Only an
    import and ``orange workspace new-id`` give a workspace a new id (a copy next to the original); nothing
    else may change it."""
    uuid.UUID(workspace_id)

    def edit(lines: list[str]) -> list[str]:
        out = list(lines)
        in_project = False
        for i, line in enumerate(out):
            stripped = line.strip()
            if _TABLE_HEADER_RE.match(line):
                in_project = stripped.split("#", 1)[0].strip() == "[project]"
                continue
            m = _WORKSPACE_ID_LINE_RE.match(line.rstrip("\r\n"))
            if in_project and m:
                ending = line[len(line.rstrip("\r\n")) :]
                out[i] = f"{m.group(1)}{m.group(2)}{workspace_id}{m.group(4)}{m.group(5)}{ending or chr(10)}"
                return out
        return out

    def check(data: dict[str, Any]) -> bool:
        project = data.get("project")
        return isinstance(project, dict) and project.get("workspace_id") == workspace_id

    try:
        _edit_lines(path, edit, check)
    except ConfigError:
        # an unusual layout (e.g. an inline ``project = {…}`` table): rewrite the validated file instead
        config = load_project_config(path)
        config.project.workspace_id = workspace_id
        save_project_config(path, config)


def _app_config_path(path: Path | None) -> Path:
    if path is not None:
        return path
    from orange_core.paths import home_paths

    return home_paths().config_toml


def load_app_config(path: Path | None = None) -> AppConfig:
    """Load ``~/.orange/config.toml`` (defaults if the file does not exist)."""
    path = _app_config_path(path)
    try:
        data = read_toml(path)
    except ConfigNotFound:
        return AppConfig()
    return _validate(AppConfig, data, path)


def save_app_config(config: AppConfig, path: Path | None = None) -> Path:
    """Atomically write the app config with mode 0600; returns the path written."""
    path = _app_config_path(path)
    _atomic_write(path, dump_toml(config, header=_APP_HEADER), mode=0o600)
    return path


# ============================================================================================
# helpers
# ============================================================================================


def _deep_merge(base: dict[str, Any], patch: dict[str, Any]) -> dict[str, Any]:
    out = dict(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value)
        elif value is None:
            out.pop(key, None)  # None in a patch means "unset" (back to the default)
        else:
            out[key] = value
    return out


def patch_config(config: C, patch: dict[str, Any]) -> C:
    """Deep-merge ``patch`` into ``config`` and re-validate (``None`` values reset keys to defaults).

    Lists are replaced, not merged. Used by ``PATCH /workspaces/{ws}/config``.
    """
    merged = _deep_merge(config.model_dump(mode="python"), patch)
    return _validate(type(config), merged, None)


def _flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            out.update(_flatten(v, f"{prefix}{k}."))
        if not value and prefix:
            out[prefix[:-1]] = {}
        return out
    return {prefix[:-1]: value}


def changed_keys(old: BaseModel, new: BaseModel) -> list[str]:
    """Dotted keys whose values differ between two configs (lists compare as a whole)."""
    a = _flatten(old.model_dump(mode="json"))
    b = _flatten(new.model_dump(mode="json"))
    return sorted(k for k in a.keys() | b.keys() if a.get(k, _MISSING) != b.get(k, _MISSING))


_MISSING = object()
