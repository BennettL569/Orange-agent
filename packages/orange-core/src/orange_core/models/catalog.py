"""Model catalog: the bundled models.dev snapshot plus the user's overrides (plan §5.9, D6).

Sources
-------
* ``content/catalog/models.json`` — trimmed models.dev snapshot (MIT; see ``content/catalog/NOTICE.md``),
  regenerated with ``scripts/update_model_catalog.py``. Keyed by **models.dev provider id**
  (``alibaba-cn``, ``moonshotai``, ``zhipuai`` …).
* ``~/.orange/models.toml`` — user overrides / additions (every field optional except ``provider`` and
  ``id``)::

      [[models]]
      provider = "deepseek"           # Orange provider id, preset id or models.dev provider id
      id = "deepseek-v4-pro"
      context = 1048576
      cost = { input = 0.30, output = 1.20 }     # USD per 1M tokens

      [[models]]
      provider = "deepseek"
      id = "deepseek-chat"
      alias_of = "deepseek-v4-flash"  # pin a moving alias to the snapshot it currently serves

      [[models]]
      provider = "my-vllm"
      id = "Qwen/Qwen3-32B"
      family = "qwen"
      snapshot = true                 # treat as an exact snapshot (no "unpinned" warning)

Lookup
------
Model references use **Orange provider ids** (``[providers.<id>]`` in ``config.toml``). The catalog
maps a provider id to catalog keys through its preset and region: ``dashscope`` with region ``cn``
looks in ``alibaba-cn`` first, then ``alibaba``. A provider id that is itself a models.dev id
(``zhipuai``) works without a preset. Pass the app's providers (``ModelCatalog.load(app_config=...)``
or :meth:`ModelCatalog.with_providers`) so custom provider ids resolve.

Snapshot ids (plan §5.9: "only record exact snapshot ids")
---------------------------------------------------------
:meth:`ModelCatalog.pin` classifies a reference before it is written to config or a ledger:

* ``exact`` — a dated id (``…-20250929``, ``…-2411``, ``…-260813``) or a catalog id with no sign of
  being an alias;
* ``resolved`` — an alias (``claude-sonnet-4-5``, ``gemini-flash-latest``, an ``alias_of`` override)
  that the catalog maps to exactly one snapshot describing the *same* model (same release date,
  prices and context window as the alias's own entry): **record the resolved ref instead**. A dated
  sibling released on another day (``deepseek-v4-flash`` vs ``deepseek-v4-flash-0731``) is a
  different model, so the id is reported ``unpinned`` instead of being silently swapped;
* ``undated`` — the vendor publishes dated snapshots (Anthropic, OpenAI) but this id has none (the
  newest Claude models only have undated ids on models.dev): accepted, flagged, and the catalog's
  ``release_date`` / ``last_updated`` are returned so they can be recorded next to the id;
* ``unpinned`` — an alias (``*-latest``, an untagged Ollama model, ``deepseek-chat``) the catalog
  cannot resolve: accepted with a warning;
* ``unknown`` — not in the catalog (local models, new releases): recorded as given.

Prices
------
:meth:`ModelCatalog.price_usd` follows the pydantic-ai / genai-prices convention that
``Usage.input_tokens`` *includes* cache reads and writes: uncached input = input − cache_read −
cache_write. Missing cache prices fall back to the input price. Tiered / long-context surcharges
are not modelled (the catalog keeps base prices only), so long-context calls are under-estimated.
Local providers (:func:`~orange_core.models.presets.provider_is_local`) without a catalog price cost
``0.0``. Unknown prices return ``None`` — never 0.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
import threading
import tomllib
from collections.abc import Iterable, Mapping, Sequence
from copy import copy
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import Any, Literal, NamedTuple

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orange_core.config import AppConfig, BudgetSection, ModelPrice, ProviderConfig
from orange_core.errors import PriceUnknown
from orange_core.i18n import error_message
from orange_core.models.errors import CatalogInvalid
from orange_core.models.families import family_from_model_id, lineage
from orange_core.models.presets import (
    ProviderPreset,
    load_presets,
    provider_is_local,
    provider_is_zdr,
    provider_locality,
    self_hosted_refusal,
)
from orange_core.runtime_api import ApiProtocol, ModelRef, Usage

__all__ = [
    "CATALOG_FILE",
    "DATED_SNAPSHOT_VENDORS",
    "KNOWN_MOVING_ALIASES",
    "OVERRIDES_FILE",
    "CatalogProvider",
    "ModelCapabilities",
    "ModelCatalog",
    "ModelCost",
    "ModelInfo",
    "ModelOverride",
    "PinResult",
    "Pinning",
    "PriceSource",
    "SnapshotMeta",
    "is_dated_id",
    "is_latest_alias",
    "load_overrides",
]

log = logging.getLogger(__name__)

CATALOG_FILE = "models.json"
OVERRIDES_FILE = "models.toml"

#: Vendors (catalog provider ids / preset ids) that publish dated snapshot ids; their undated ids are
#: aliases or, when no dated sibling exists, flagged as ``undated``.
DATED_SNAPSHOT_VENDORS: frozenset[str] = frozenset({"anthropic", "openai"})

#: Ids documented by their vendors as names that move to newer model versions.
KNOWN_MOVING_ALIASES: frozenset[str] = frozenset({"deepseek-chat", "deepseek-reasoner"})

_DATE_TAIL = r"(\d{8}|\d{4}-\d{2}-\d{2}|\d{6}|\d{4}|\d{2}-\d{4})"
_DATED_RE = re.compile(rf"[-_@]{_DATE_TAIL}$")
_DATE_ONLY_RE = re.compile(rf"^{_DATE_TAIL}$")
_LATEST_RE = re.compile(r"(^|[-_.:/@])latest$")


def is_dated_id(model_id: str) -> bool:
    """True if the id ends in a date-like snapshot suffix (``-20250929``, ``-2024-11-20``, ``-2411``, ``-260813``)."""
    return bool(_DATED_RE.search(model_id))


def is_latest_alias(model_id: str) -> bool:
    """True for ``latest`` / ``*-latest`` / ``*:latest`` ids."""
    return bool(_LATEST_RE.search(model_id.lower()))


# ============================================================================================
# value types
# ============================================================================================


PriceSource = Literal["user", "catalog", "reference", "local", "unknown"]


def _reference_key(model_id: str) -> str:
    return model_id.lower().replace(".", "-")


class ModelCost(BaseModel):
    """USD per 1M tokens (models.dev convention). ``None`` = unknown."""

    model_config = ConfigDict(frozen=True)

    input: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    output: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cache_read: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cache_write: float | None = Field(default=None, ge=0, allow_inf_nan=False)

    def scaled(self, factor: float) -> ModelCost:
        if factor == 1:
            return self
        return ModelCost(**{k: v * factor for k, v in self.model_dump(exclude_none=True).items()})

    def price_usd(self, usage: Usage) -> float | None:
        """Price of ``usage`` in USD, or ``None`` if a price this usage needs is unknown."""
        cache_read = max(usage.cache_read_tokens, 0)
        cache_write = max(usage.cache_write_tokens, 0)
        uncached = max(usage.input_tokens - cache_read - cache_write, 0)
        read_price = self.cache_read if self.cache_read is not None else self.input
        write_price = self.cache_write if self.cache_write is not None else self.input
        parts: list[tuple[int, float | None]] = [
            (uncached, self.input),
            (max(usage.output_tokens, 0), self.output),
            (cache_read, read_price),
            (cache_write, write_price),
        ]
        total = 0.0
        for tokens, price in parts:
            if tokens == 0:
                continue
            if price is None:
                return None
            total += tokens * price
        return total / 1_000_000


class _Reference(NamedTuple):
    provider: str
    model: str
    cost: ModelCost
    type: str | None
    family: str | None


class ModelCapabilities(BaseModel):
    model_config = ConfigDict(frozen=True)

    reasoning: bool = False
    tool_call: bool = False
    structured_output: bool | None = None  # None = not stated by the catalog
    attachment: bool = False
    temperature: bool = True
    input_modalities: tuple[str, ...] = ("text",)
    output_modalities: tuple[str, ...] = ("text",)


class ModelInfo(BaseModel):
    """Everything Orange knows about one model as served by one provider."""

    model_config = ConfigDict(frozen=True)

    id: str
    provider: str
    """Catalog key the entry came from (models.dev provider id, or the override's ``provider``)."""
    name: str | None = None
    family: str | None = None
    """Lineage used by routing diversity rules (``claude``, ``gpt``, ``qwen`` …; see ``families``)."""
    catalog_family: str | None = None
    """models.dev's own (finer) family, e.g. ``claude-opus``."""
    protocol: ApiProtocol = ApiProtocol.OPENAI_CHAT
    context: int | None = None
    max_output: int | None = None
    cost: ModelCost | None = None
    capabilities: ModelCapabilities = Field(default_factory=ModelCapabilities)
    release_date: str | None = None
    last_updated: str | None = None
    knowledge: str | None = None
    status: str | None = None
    """``deprecated`` / ``beta`` / ``alpha`` (models.dev), or None."""
    type: str | None = None
    """``embedding`` / ``reranking`` / ``chat`` …; None means a chat model."""
    open_weights: bool | None = None
    source: Literal["models.dev", "override", "models.dev+override"] = "models.dev"

    @property
    def deprecated(self) -> bool:
        return self.status == "deprecated"


class SnapshotMeta(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    source: str = ""
    retrieved_at: str = ""
    license: str = "MIT"
    attribution: str = ""
    source_sha256: str | None = None
    provider_count: int = 0
    model_count: int = 0


class CatalogProvider(BaseModel):
    model_config = ConfigDict(extra="allow", frozen=True)

    id: str
    name: str | None = None
    npm: str | None = None
    api: str | None = None
    env: list[str] = Field(default_factory=list)
    doc: str | None = None
    protocol: ApiProtocol = ApiProtocol.OPENAI_CHAT
    model_list: bool = True


class _CostOverride(BaseModel):
    model_config = ConfigDict(extra="forbid")

    input: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    output: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cache_read: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cache_write: float | None = Field(default=None, ge=0, allow_inf_nan=False)


class ModelOverride(BaseModel):
    """One ``[[models]]`` entry of ``~/.orange/models.toml`` (unset fields keep the catalog value)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    id: str
    name: str | None = None
    family: str | None = None
    protocol: ApiProtocol | None = None
    context: int | None = Field(default=None, ge=0)
    max_output: int | None = Field(default=None, ge=0)
    cost: _CostOverride | None = None
    reasoning: bool | None = None
    tool_call: bool | None = None
    structured_output: bool | None = None
    attachment: bool | None = None
    temperature: bool | None = None
    input_modalities: list[str] | None = None
    output_modalities: list[str] | None = None
    release_date: str | None = None
    last_updated: str | None = None
    knowledge: str | None = None
    status: str | None = None
    type: str | None = None
    snapshot: bool | None = None
    """``true``: this id is an exact snapshot (suppresses alias / undated warnings)."""
    alias_of: str | None = None
    """This id is an alias of that snapshot id (same provider); :meth:`ModelCatalog.pin` resolves it."""


class Pinning(StrEnum):
    EXACT = "exact"
    RESOLVED = "resolved"
    UNDATED = "undated"
    UNPINNED = "unpinned"
    UNKNOWN = "unknown"


class PinResult(BaseModel):
    """Outcome of :meth:`ModelCatalog.pin`: record ``ref`` (not ``requested``)."""

    model_config = ConfigDict(frozen=True)

    requested: ModelRef
    ref: ModelRef
    pinning: Pinning
    in_catalog: bool
    warning: str | None = None
    """Message key (``models.pin.<pinning>``) when the user should be told, else None."""
    release_date: str | None = None
    last_updated: str | None = None

    @property
    def ok(self) -> bool:
        """True when ``ref`` is a known exact snapshot (no warning to show)."""
        return self.warning is None


# ============================================================================================
# loading
# ============================================================================================

_doc_lock = threading.Lock()
_doc_cache: dict[Path, tuple[float, dict[str, Any]]] = {}


def _default_catalog_path() -> Path:
    from orange_core.resources import catalog_root

    return catalog_root() / CATALOG_FILE


def _default_overrides_path() -> Path:
    from orange_core.paths import orange_home

    return orange_home() / OVERRIDES_FILE


def _load_document(path: Path) -> dict[str, Any]:
    path = path.resolve()
    try:
        mtime = path.stat().st_mtime
    except OSError as exc:
        raise CatalogInvalid(f"{path} not found", details={"path": str(path)}) from exc
    with _doc_lock:
        hit = _doc_cache.get(path)
        if hit is not None and hit[0] == mtime:
            return hit[1]
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise CatalogInvalid(f"{path}: {exc}", details={"path": str(path)}) from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("providers"), dict):
        raise CatalogInvalid(f"{path}: missing 'providers' object", details={"path": str(path)})
    with _doc_lock:
        _doc_cache[path] = (mtime, doc)
    return doc


def load_overrides(path: Path | None = None) -> list[ModelOverride]:
    """Parse ``models.toml`` (missing file → ``[]``); raises :class:`CatalogInvalid` on bad entries."""
    path = path or _default_overrides_path()
    if not path.exists():
        return []
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise CatalogInvalid(f"{path}: {exc}", details={"path": str(path)}) from exc
    entries = data.get("models", [])
    if not isinstance(entries, list):
        raise CatalogInvalid(
            f"{path}: 'models' must be an array of tables ([[models]])", details={"path": str(path)}
        )
    out: list[ModelOverride] = []
    for i, entry in enumerate(entries):
        try:
            out.append(ModelOverride.model_validate(entry))
        except ValidationError as exc:
            raise CatalogInvalid(
                f"{path}: models[{i}]: {exc}", details={"path": str(path), "index": i}
            ) from exc
    return out


# ============================================================================================
# catalog
# ============================================================================================


class ModelCatalog:
    """Read-only view over the snapshot + overrides, bound to the app's provider configuration.

    Thread-safe (immutable after construction). Build with :meth:`load`.
    """

    def __init__(
        self,
        document: Mapping[str, Any],
        overrides: Sequence[ModelOverride] = (),
        *,
        presets: Mapping[str, ProviderPreset] | None = None,
        providers: Mapping[str, ProviderConfig] | None = None,
    ) -> None:
        self._budget = BudgetSection()
        self._doc = document
        self._catalog: Mapping[str, Any] = document.get("providers", {})
        self._overrides: dict[tuple[str, str], ModelOverride] = {}
        for ov in overrides:
            self._overrides[(ov.provider, ov.id)] = ov  # later entries win
        self._presets: Mapping[str, ProviderPreset] = presets if presets is not None else load_presets()
        self._providers: Mapping[str, ProviderConfig] = dict(providers or {})

    # --- construction ----------------------------------------------------------------------------
    @classmethod
    def load(
        cls,
        *,
        app_config: AppConfig | None = None,
        path: Path | None = None,
        overrides_path: Path | None = None,
        presets: Mapping[str, ProviderPreset] | None = None,
        overrides: Sequence[ModelOverride] | None = None,
    ) -> ModelCatalog:
        """Load the bundled snapshot (or ``path``) and ``~/.orange/models.toml`` (or ``overrides_path``)."""
        doc = _load_document(path or _default_catalog_path())
        ovs = list(overrides) if overrides is not None else load_overrides(overrides_path)
        return cls(doc, ovs, presets=presets, providers=app_config.providers if app_config else None)

    def with_providers(self, providers: Mapping[str, ProviderConfig]) -> ModelCatalog:
        """Same data, bound to another provider configuration."""
        if self._providers == providers:
            return self
        bound = copy(self)
        bound._providers = dict(providers)
        return bound

    def with_budget(self, budget: BudgetSection) -> ModelCatalog:
        """Use the workspace FX rate for explicit CNY prices (app-level views use BudgetSection defaults)."""
        bound = copy(self)
        bound._budget = budget
        return bound

    # --- metadata --------------------------------------------------------------------------------
    @property
    def snapshot(self) -> SnapshotMeta:
        return SnapshotMeta.model_validate(self._doc.get("snapshot") or {})

    @property
    def presets(self) -> Mapping[str, ProviderPreset]:
        return self._presets

    def providers(self) -> list[CatalogProvider]:
        """Catalog providers (models.dev ids) in snapshot order."""
        return [
            CatalogProvider.model_validate({k: v for k, v in entry.items() if k != "models"})
            for entry in self._catalog.values()
        ]

    # --- provider mapping ---------------------------------------------------------------------------
    def preset_for(self, provider: str) -> ProviderPreset | None:
        """Preset of an Orange provider id (its configured preset, or the id itself if it names a preset)."""
        cfg = self._providers.get(provider)
        preset_id = cfg.preset if cfg is not None and cfg.preset else provider
        return self._presets.get(preset_id)

    def _preset_for_catalog_key(self, key: str) -> ProviderPreset | None:
        """The preset whose models.dev provider(s) include catalog key ``key`` (``alibaba-cn`` → dashscope)."""
        for preset in self._presets.values():
            if key in preset.models_dev_providers():
                return preset
        return None

    def is_local(self, provider: str) -> bool:
        """True if inference stays on this computer or on the user's own (``self_hosted``) server
        (:func:`~orange_core.models.presets.provider_is_local`, the rule shared with the resolver)."""
        return provider_is_local(provider, self._providers, self._presets)

    def is_zdr(self, provider: str) -> bool:
        """True when ``[privacy] zdr_only`` accepts the provider: local, or marked
        ``zero_data_retention`` by the user (:func:`~orange_core.models.presets.provider_is_zdr`)."""
        return provider_is_zdr(provider, self._providers, self._presets)

    def could_be_self_hosted(self, provider: str) -> bool:
        """True for a configured provider with its own ``base_url`` that is not on this computer but
        could be marked as the user's own server (``orange provider self-hosted <id>``): the hint a
        ``local_models_only`` refusal gives."""
        cfg = self._providers.get(provider)
        if cfg is None or not cfg.base_url:
            return False
        if provider_locality(provider, self._providers, self._presets) != "remote":
            return False
        return self_hosted_refusal(cfg.kind, cfg.base_url, self._presets) is None

    def _region(self, provider: str) -> str | None:
        cfg = self._providers.get(provider)
        return cfg.region if cfg is not None else None

    def catalog_keys(self, provider: str) -> list[str]:
        """models.dev provider ids searched for ``provider`` (region-specific first)."""
        preset = self.preset_for(provider)
        keys: list[str] = []
        if preset is not None:
            keys.extend(preset.models_dev_providers(self._region(provider)))
        cfg = self._providers.get(provider)
        if (cfg is None or not cfg.preset) and provider not in keys and provider in self._catalog:
            keys.append(provider)
        return [k for k in keys if k in self._catalog]

    def _override_keys(self, provider: str) -> list[str]:
        keys = [provider]
        preset = self.preset_for(provider)
        if preset is not None:
            keys.append(preset.id)
            keys.extend(preset.models_dev_providers(self._region(provider)))
        keys.extend(self.catalog_keys(provider))
        return list(dict.fromkeys(keys))

    def _override_for(self, provider: str, model_id: str) -> ModelOverride | None:
        for key in self._override_keys(provider):
            ov = self._overrides.get((key, model_id))
            if ov is not None:
                return ov
        return None

    def _raw(self, provider: str, model_id: str) -> tuple[str, dict[str, Any]] | None:
        for key in self.catalog_keys(provider):
            models = self._catalog[key].get("models") or {}
            raw = models.get(model_id)
            if isinstance(raw, dict):
                return key, raw
        return None

    # --- lookups ---------------------------------------------------------------------------------
    def get(self, provider: str, model_id: str) -> ModelInfo | None:
        """Catalog entry for ``model_id`` served by ``provider`` (Orange provider id, preset id or
        models.dev id), with overrides applied; ``None`` if neither the snapshot nor an override has it."""
        found = self._raw(provider, model_id)
        ov = self._override_for(provider, model_id)
        if found is None and ov is None:
            return None
        return self._build(provider, model_id, found, ov)

    def lookup(self, ref: ModelRef | str) -> ModelInfo | None:
        """:meth:`get` for a ``ModelRef`` / ``"provider:model"`` string."""
        ref = _as_ref(ref)
        return self.get(ref.provider, ref.model)

    def models(self, provider: str | None = None) -> list[ModelInfo]:
        """All entries of one provider (by Orange id / preset / models.dev id) or of the whole catalog.

        The whole-catalog listing is keyed by models.dev provider ids exactly as in the snapshot (no
        preset / region mapping), with overrides stored under that same key applied.
        """
        out: list[ModelInfo] = []
        if provider is None:
            for key, entry in self._catalog.items():
                for mid, raw in (entry.get("models") or {}).items():
                    if isinstance(raw, dict):
                        out.append(self._build(key, mid, (key, raw), self._overrides.get((key, mid))))
            return out
        seen: set[str] = set()
        for key in self.catalog_keys(provider)[:1]:
            for mid in self._catalog[key].get("models") or {}:
                info = self.get(provider, mid)
                if info is not None:
                    out.append(info)
                    seen.add(mid)
        for (okey, mid), _ov in self._overrides.items():
            if okey in self._override_keys(provider) and mid not in seen:
                info = self.get(provider, mid)
                if info is not None:
                    out.append(info)
                    seen.add(mid)
        return out

    def _build(
        self,
        provider: str,
        model_id: str,
        found: tuple[str, dict[str, Any]] | None,
        ov: ModelOverride | None,
    ) -> ModelInfo:
        key, raw = found if found is not None else (ov.provider if ov else provider, {})
        preset = self.preset_for(provider) or self._preset_for_catalog_key(key)
        if found is not None:
            entry = self._catalog[key]
            default_protocol = entry.get("protocol") or (
                preset.protocol if preset else ApiProtocol.OPENAI_CHAT
            )
        else:
            default_protocol = preset.protocol if preset else ApiProtocol.OPENAI_CHAT
        mods = raw.get("modalities") or {}
        cost_raw = dict(raw.get("cost") or {})
        limit = raw.get("limit") or {}
        values: dict[str, Any] = {
            "name": raw.get("name"),
            "catalog_family": raw.get("family"),
            "protocol": raw.get("protocol") or default_protocol,
            "context": limit.get("context"),
            "max_output": limit.get("output"),
            "reasoning": bool(raw.get("reasoning", False)),
            "tool_call": bool(raw.get("tool_call", False)),
            "structured_output": raw.get("structured_output"),
            "attachment": bool(raw.get("attachment", False)),
            "temperature": bool(raw.get("temperature", True)),
            "input_modalities": tuple(mods.get("input") or ("text",)),
            "output_modalities": tuple(mods.get("output") or ("text",)),
            "release_date": raw.get("release_date"),
            "last_updated": raw.get("last_updated"),
            "knowledge": raw.get("knowledge"),
            "status": raw.get("status"),
            "type": raw.get("type"),
            "open_weights": raw.get("open_weights"),
        }
        if ov is not None:
            simple = ov.model_dump(
                exclude_none=True, exclude={"provider", "id", "cost", "family", "snapshot", "alias_of"}
            )
            for field_name, value in simple.items():
                if field_name in ("input_modalities", "output_modalities"):
                    value = tuple(value)
                values[field_name] = value
            if ov.family is not None:
                values["catalog_family"] = ov.family
            if ov.cost is not None:
                cost_raw.update(ov.cost.model_dump(exclude_none=True))
        family = (
            lineage(values["catalog_family"])
            or family_from_model_id(model_id)
            or (preset.default_family if preset else None)
        )
        if ov is not None and ov.family is not None:
            family = lineage(ov.family) or ov.family
        cost = ModelCost.model_validate(cost_raw) if cost_raw else None
        source: Any = "models.dev" if ov is None else ("models.dev+override" if found else "override")
        return ModelInfo(
            id=model_id,
            provider=key,
            name=values["name"],
            family=family,
            catalog_family=values["catalog_family"],
            protocol=values["protocol"],
            context=values["context"],
            max_output=values["max_output"],
            cost=cost,
            capabilities=ModelCapabilities(
                reasoning=values["reasoning"],
                tool_call=values["tool_call"],
                structured_output=values["structured_output"],
                attachment=values["attachment"],
                temperature=values["temperature"],
                input_modalities=values["input_modalities"],
                output_modalities=values["output_modalities"],
            ),
            release_date=values["release_date"],
            last_updated=values["last_updated"],
            knowledge=values["knowledge"],
            status=values["status"],
            type=values["type"],
            open_weights=values["open_weights"],
            source=source,
        )

    # --- families ----------------------------------------------------------------------------------
    def family_of(self, ref: ModelRef | str) -> str | None:
        """Model lineage (``claude``, ``gpt``, ``deepseek``, ``qwen`` …) or ``None`` if unknown.

        Catalog family first, then the model id, then the provider preset's default family.
        """
        ref = _as_ref(ref)
        info = self.lookup(ref)
        if info is not None and info.family:
            return info.family
        found = family_from_model_id(ref.model)
        if found:
            return found
        preset = self.preset_for(ref.provider)
        return preset.default_family if preset else None

    # --- prices ------------------------------------------------------------------------------------
    @cached_property
    def _references(self) -> dict[str, list[_Reference]]:
        # Index only the immutable vendor snapshot. An override for one provider must never
        # change a different provider's reference price, alias pinning or family.
        index: dict[str, list[_Reference]] = {}
        for key, provider in self._catalog.items():
            for mid, raw in (provider.get("models") or {}).items():
                if not isinstance(raw, dict) or not raw.get("cost"):
                    continue
                cost = ModelCost.model_validate(raw["cost"])
                if not (cost.input or cost.output):
                    continue
                entry = _Reference(key, mid, cost, raw.get("type"), lineage(raw.get("family")))
                index.setdefault(_reference_key(mid), []).append(entry)
        return index

    def _reference(self, model_id: str) -> _Reference | None:
        key = _reference_key(model_id)
        candidates = self._references.get(key) or self._references.get(key.rsplit("/", 1)[-1])
        if not candidates:
            return None
        family = family_from_model_id(model_id)
        if not family:
            families = {item.family for item in candidates if item.family}
            family = next(iter(families)) if len(families) == 1 else None
        preferred = {
            provider
            for preset in self._presets.values()
            if family and preset.default_family == family
            for provider in preset.models_dev_providers()
        }
        # Provider and id break equal-price ties independently of snapshot iteration order.
        return max(
            candidates,
            key=lambda item: (
                item.provider in preferred,
                (item.cost.input or 0) + (item.cost.output or 0),
                item.provider,
                item.model,
            ),
        )

    def reference_price(self, model_id: str) -> ModelCost | None:
        """Vendor list price for the same id, never an approximate match or a routing alias."""
        entry = self._reference(model_id)
        return entry.cost if entry else None

    def model_type(self, ref: ModelRef) -> str | None:
        """Picker hint only. Never infer a new model id from discovery."""
        info = self.lookup(ref)
        if info and info.type:
            return info.type
        entry = self._reference(ref.model)
        if entry and entry.type:
            return entry.type
        name = ref.model.rsplit("/", 1)[-1].lower()
        if "rerank" in name:
            return "reranking"
        if "embedding" in name or "embed-" in name or name.startswith("bge-"):
            return "embedding"
        return None

    def price_info(self, ref: ModelRef | str) -> tuple[ModelCost | None, PriceSource]:
        """Effective USD rates per million tokens, shared by meters, discovery and the pickers."""
        ref = _as_ref(ref)
        cfg = self._providers.get(ref.provider)
        ov = self._override_for(ref.provider, ref.model)
        if ov and ov.cost is not None:
            info = self.lookup(ref)  # also merges partial overrides with the underlying price
            if info and info.cost:
                return info.cost, "user"
        if cfg and (price := self._entered_price(cfg, ref)) is not None:
            cost = ModelCost.model_validate(price.model_dump())
            return cost.scaled(1 / self._budget.usd_to_cny if price.currency == "CNY" else 1), "user"
        factor = cfg.price_multiplier if cfg and cfg.price_multiplier is not None else 1.0
        if cfg is None or self.preset_for(ref.provider):
            info = self.lookup(ref)
            if info and info.cost:
                return info.cost.scaled(factor), "catalog"
        elif not self.is_local(ref.provider):
            reference = self.reference_price(ref.model)
            if reference:
                return reference.scaled(factor), "reference"
        if self.is_local(ref.provider):
            return ModelCost(input=0, output=0), "local"
        if factor == 0:
            return ModelCost(input=0, output=0), "user"
        return None, "unknown"

    def _entered_price(self, cfg: ProviderConfig, ref: ModelRef) -> ModelPrice | None:
        """The price the user entered for ``ref``, also when they entered it for the alias that routing
        replaced by this exact snapshot (``claude-sonnet-4-5`` → ``claude-sonnet-4-5-20250929``)."""
        if (price := cfg.model_prices.get(ref.model)) is not None or self.preset_for(ref.provider) is None:
            return price
        for alias, entered in cfg.model_prices.items():
            if self.pin(ModelRef(provider=ref.provider, model=alias)).ref.model == ref.model:
                return entered
        return None

    def multiplier(self, provider: str) -> float | None:
        """The price multiplier the user set for ``provider``."""
        cfg = self._providers.get(provider)
        return cfg.price_multiplier if cfg is not None else None

    def price_problem(self, ref: ModelRef, *, strict: bool = False) -> PriceUnknown | None:
        """Only configured providers are subject to the guard, except in a capped real baseline."""
        if (ref.provider not in self._providers and not strict) or self.is_local(ref.provider):
            return None
        cost, _ = self.price_info(ref)
        if cost is not None and cost.input is not None and cost.output is not None:
            return None
        command = shlex.join(["orange", "provider", "price", ref.provider, ref.model]) + " --input X --output Y"
        details = {"model": ref.ref, "provider": ref.provider, "command": command}
        return PriceUnknown(error_message(PriceUnknown.code, **details), details=details)

    def require_prices(self, refs: Iterable[ModelRef], *, strict: bool = False) -> None:
        for ref in refs:
            if problem := self.price_problem(ref, strict=strict):
                raise problem

    def price_usd(self, ref: ModelRef | str, usage: Usage) -> float | None:
        cost, _ = self.price_info(ref)
        return cost.price_usd(usage) if cost is not None else None

    def estimate_usd(self, ref: ModelRef | str, *, input_tokens: int, output_tokens: int) -> float | None:
        """Pre-call cost estimate for budget checks (no cache discount)."""
        return self.price_usd(ref, Usage(input_tokens=input_tokens, output_tokens=output_tokens))

    # --- pinning -----------------------------------------------------------------------------------
    def pin(self, ref: ModelRef | str) -> PinResult:
        """Classify ``ref`` and resolve aliases to exact snapshot ids (module docstring)."""
        ref = _as_ref(ref)
        info = self.lookup(ref)
        ov = self._override_for(ref.provider, ref.model)

        def result(target: ModelRef, pinning: Pinning, target_info: ModelInfo | None = None) -> PinResult:
            shown = target_info if target_info is not None else info
            warning = None if pinning is Pinning.EXACT else f"models.pin.{pinning.value}"
            return PinResult(
                requested=ref,
                ref=target,
                pinning=pinning,
                in_catalog=(target_info or info) is not None,
                warning=warning,
                release_date=shown.release_date if shown else None,
                last_updated=shown.last_updated if shown else None,
            )

        if ov is not None and ov.alias_of:
            target = ModelRef(provider=ref.provider, model=ov.alias_of)
            return result(target, Pinning.RESOLVED, self.lookup(target))
        if ov is not None and ov.snapshot:
            return result(ref, Pinning.EXACT)

        model = ref.model
        preset = self.preset_for(ref.provider)
        latest = is_latest_alias(model) or (preset is not None and preset.id == "ollama" and ":" not in model)
        if is_dated_id(model) and not latest:
            return result(ref, Pinning.EXACT)

        candidates, had_siblings = self._alias_targets(ref, info, latest=latest)
        if len(candidates) == 1:
            target = ModelRef(provider=ref.provider, model=candidates[0])
            return result(target, Pinning.RESOLVED, self.lookup(target))
        if latest or had_siblings or model in KNOWN_MOVING_ALIASES:
            return result(ref, Pinning.UNPINNED)
        vendor_keys = {preset.id} if preset is not None else set()
        vendor_keys.add(info.provider if info is not None else ref.provider)
        if vendor_keys & DATED_SNAPSHOT_VENDORS and (
            info is None or info.type not in ("embedding", "reranking")
        ):
            return result(ref, Pinning.UNDATED)
        if info is None:
            return result(ref, Pinning.UNKNOWN)
        return result(ref, Pinning.EXACT)

    def _alias_targets(
        self, ref: ModelRef, info: ModelInfo | None, *, latest: bool
    ) -> tuple[list[str], bool]:
        """(snapshot ids ``ref`` may alias — unique or ambiguous, whether any candidate sibling exists).

        Candidates: dated siblings ``<id>-<date>``; for ``*-latest`` ids also entries of the same
        catalog family released the same day. When ``ref`` has a catalog entry, only candidates that
        describe the same model survive (:func:`_same_model`); nothing surviving means the id is not a
        known alias of any snapshot (``had_siblings`` stays True so :meth:`pin` reports ``unpinned``).
        """
        keys = (
            [info.provider]
            if info is not None and info.provider in self._catalog
            else self.catalog_keys(ref.provider)
        )
        if not keys:
            return [], False
        entries: dict[str, dict[str, Any]] = self._catalog[keys[0]].get("models") or {}
        model = ref.model
        candidates: list[str] = []
        if latest:
            base = re.sub(r"[-_.:/@]?latest$", "", model, flags=re.IGNORECASE)
            for mid, raw in entries.items():
                if mid == model or is_latest_alias(mid):
                    continue
                same_lineage = (
                    info is not None
                    and info.catalog_family is not None
                    and raw.get("family") == info.catalog_family
                    and info.release_date is not None
                    and raw.get("release_date") == info.release_date
                )
                dated_child = (
                    bool(base)
                    and mid.startswith(base + "-")
                    and bool(_DATE_ONLY_RE.match(mid[len(base) + 1 :]))
                )
                if same_lineage or dated_child:
                    candidates.append(mid)
        else:
            for mid in entries:
                if mid != model and mid.startswith(model) and len(mid) > len(model) + 1:
                    sep, rest = mid[len(model)], mid[len(model) + 1 :]
                    if sep in "-_@" and _DATE_ONLY_RE.match(rest):
                        candidates.append(mid)
        had_siblings = bool(candidates)
        if info is not None:
            own = entries.get(model)
            spec = _spec(own) if isinstance(own, dict) else _info_spec(info)
            candidates = [c for c in candidates if _same_model(spec, _spec(entries[c]))]
        return sorted(candidates), had_siblings

    def resolve_refs(self, refs: Iterable[ModelRef | str]) -> list[PinResult]:
        """:meth:`pin` for several references."""
        return [self.pin(r) for r in refs]


def _as_ref(ref: ModelRef | str) -> ModelRef:
    return ref if isinstance(ref, ModelRef) else ModelRef.parse(ref)


_Spec = tuple[str | None, dict[str, float] | None, int | None]


def _norm_cost(cost: Any) -> dict[str, float] | None:
    if not isinstance(cost, Mapping):
        return None
    out = {
        str(k): float(v) for k, v in cost.items() if isinstance(v, (int, float)) and not isinstance(v, bool)
    }
    return out or None


def _spec(raw: Mapping[str, Any]) -> _Spec:
    """(release date, prices, context window) of a raw catalog entry."""
    limit = raw.get("limit") or {}
    return raw.get("release_date"), _norm_cost(raw.get("cost")), limit.get("context")


def _info_spec(info: ModelInfo) -> _Spec:
    return (
        info.release_date,
        _norm_cost(info.cost.model_dump(exclude_none=True) if info.cost else None),
        info.context,
    )


def _same_model(alias: _Spec, candidate: _Spec) -> bool:
    """True if ``candidate`` matches every fact the alias entry states (release date, prices, context).

    A fact the alias states but the candidate lacks counts as a mismatch: when in doubt the id is
    reported ``unpinned`` (a warning) rather than silently replaced by another model.
    """
    return all(a is None or a == c for a, c in zip(alias, candidate, strict=True))
