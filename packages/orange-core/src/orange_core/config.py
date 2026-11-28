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
from datetime import datetime
from pathlib import Path
from typing import Any, Literal, TypeVar

import tomli_w
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.clock import utcnow
from orange_core.errors import ConflictError, NotFoundError, OrangeError
from orange_core.runtime_api import ModelRef

__all__ = [
    "SUPPORTED_SCHEMA_VERSION",
    "ApiConfig",
    "AppConfig",
    "BudgetSection",
    "ConfigConflict",
    "ConfigError",
    "ConfigNotFound",
    "ConfigParseError",
    "ExecutorsSection",
    "ExploreSection",
    "GitSection",
    "LiteratureSection",
    "LocaleSection",
    "MirrorsSection",
    "ModelsSection",
    "MveSection",
    "PointsSection",
    "PrivacySection",
    "ProjectConfig",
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
    "load_app_config",
    "load_project_config",
    "patch_config",
    "read_toml",
    "save_app_config",
    "save_project_config",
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


class PointsSection(_Section):
    """``[points]`` — research-point verification and questioning policy (plan §5.2, §5.6)."""

    verify_mode: Literal["auto", "manual"] = "auto"
    """``auto``: queued points are verified automatically; ``manual``: only on explicit request."""
    verify_depth: Literal["quick", "standard", "deep"] = "standard"
    """Default verification depth (literature + reasoning; ``deep`` adds more sources/judges)."""
    ask_policy: Literal["balanced", "strict"] = "balanced"
    """``balanced``: blocking rule decides what to ask; ``strict``: every gap becomes a question."""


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
    contract_approval_over: float = Field(20.0, ge=0)
    """Experiment contracts estimated above this cost need explicit approval."""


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

    sources: list[str] = Field(default_factory=lambda: ["openalex", "crossref", "arxiv", "dblp"])
    """Enabled sources, queried in this order."""
    mailto: str | None = None
    """Contact e-mail for polite pools (OpenAlex / Crossref / Unpaywall); falls back to the app-level API config."""
    external_search: Literal["off", "keywords_only", "full"] = "keywords_only"
    """What may leave the machine: ``off`` (local mirror only), ``keywords_only`` (default), ``full`` (abstract-level text for semantic search)."""
    dblp_keyword_search: bool = False
    """Also send keyword searches to dblp's SPARQL endpoint. Off by default: multi-term SPARQL filters
    time out server-side; exact-title lookups for citation checks always use dblp."""


class PrivacySection(_Section):
    """``[privacy]`` (plan §5.18)."""

    local_models_only: bool = False
    """Refuse every non-local model provider for this project (unpublished ideas)."""


class GitSection(_Section):
    """``[git]`` (plan §5.19)."""

    auto_commit: bool = True
    """Commit a snapshot automatically after each completed stage."""
    hide_in_gui: bool = True
    """Hide git concepts in the web UI (snapshots are still taken)."""


class ExecutorsSection(_Section):
    """``[executors]`` (plan §5.10)."""

    default: str = "local"
    """Executor id used for experiments: ``local`` (v0.1); ``docker``/``ssh`` planned."""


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
    privacy: PrivacySection = Field(default_factory=PrivacySection)
    """Privacy restrictions for this project."""
    git: GitSection = Field(default_factory=GitSection)
    """Automatic git snapshots."""
    executors: ExecutorsSection = Field(default_factory=ExecutorsSection)
    """Where experiments run."""


# ============================================================================================
# ~/.orange/config.toml
# ============================================================================================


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
    enabled: bool = True
    """Disabled providers are never routed to."""
    preset: str | None = None
    """Built-in preset this provider was created from (``content/catalog``), if any."""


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


class ServerSection(_Section):
    """``[server]``."""

    port: int = Field(0, ge=0, le=65535)
    """Local HTTP port; 0 picks a free port at start-up."""


class TelemetrySection(_Section):
    """``[telemetry]`` (plan §5.18: zero telemetry by default)."""

    crash_reports: bool = False
    """Opt-in crash reports (never include prompts, points, papers, literature or paths)."""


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
    server: ServerSection = Field(default_factory=ServerSection)
    """Local API server (``orange serve``)."""
    telemetry: TelemetrySection = Field(default_factory=TelemetrySection)
    """Opt-in diagnostics; everything is off by default."""
    mirrors: MirrorsSection = Field(default_factory=MirrorsSection)
    """Download mirrors for optional components (PyPI, Python builds, Hugging Face, ModelScope)."""


# ============================================================================================
# load / save
# ============================================================================================


def read_toml(path: Path) -> dict[str, Any]:
    """Parse a TOML file; raises :class:`ConfigNotFound` / :class:`ConfigParseError`."""
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise ConfigNotFound(f"{path} not found", details={"path": str(path)}) from exc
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


def _app_config_path(path: Path | None) -> Path:
    if path is not None:
        return path
    from orange_core.paths import home_paths

    return home_paths().config_toml


def load_app_config(path: Path | None = None) -> AppConfig:
    """Load ``~/.orange/config.toml`` (defaults if the file does not exist)."""
    path = _app_config_path(path)
    if not path.exists():
        return AppConfig()
    return _validate(AppConfig, read_toml(path), path)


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
