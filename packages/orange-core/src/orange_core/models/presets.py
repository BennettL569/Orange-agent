"""Built-in provider presets (``content/catalog/providers.yaml``, plan §5.9).

A preset describes one vendor endpoint family: wire protocol, the pydantic-ai provider the runtime
should prefer, regional base URLs, the matching models.dev catalog provider(s) and the vendor's data
policy (training use / retention, with the source page and the date it was checked). Users create
providers *from* presets (``[providers.<id>] preset = "deepseek"``) and may override every field.

Regions: cloud presets use ``cn`` (mainland China endpoint) and ``intl`` (international endpoint);
local runtimes (Ollama, vLLM, LM Studio) use ``local``.

Alternative wire protocols: ``alt_base_urls`` lists a vendor's endpoints for *another* ``kind``
(MiniMax serves both an Anthropic- and an OpenAI-compatible API). A provider created from a preset
with a different ``kind`` uses those URLs, or must set its own ``base_url`` — it never gets the
preset's URL for the other protocol.

Locality: :func:`provider_is_local` is the single rule for "inference stays on this machine / the
private network" (privacy ``local_models_only``, zero price, data-flow panel).
"""

from __future__ import annotations

import ipaddress
import threading
from collections.abc import Mapping
from datetime import date
from enum import StrEnum
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.config import ProviderConfig
from orange_core.models.errors import CatalogInvalid, PresetUnknown
from orange_core.runtime_api import ApiProtocol

__all__ = [
    "PRESETS_FILE",
    "BaseUrlCheck",
    "DataPolicy",
    "DataPolicyBasis",
    "ProviderKind",
    "ProviderPreset",
    "Region",
    "TrainingUse",
    "get_preset",
    "is_private_host",
    "load_presets",
    "protocol_for_kind",
    "provider_is_local",
]

PRESETS_FILE = "providers.yaml"

ProviderKind = Literal["openai-compatible", "anthropic-compatible", "gemini", "local"]
Region = Literal["cn", "intl", "local"]

_KIND_PROTOCOL: dict[str, ApiProtocol] = {
    "openai-compatible": ApiProtocol.OPENAI_CHAT,
    "anthropic-compatible": ApiProtocol.ANTHROPIC_MESSAGES,
    "gemini": ApiProtocol.GEMINI,
    "local": ApiProtocol.OPENAI_CHAT,
}


def protocol_for_kind(kind: str) -> ApiProtocol:
    """Default wire protocol of a provider ``kind`` (``config.ProviderConfig.kind``)."""
    return _KIND_PROTOCOL.get(kind, ApiProtocol.OPENAI_CHAT)


class TrainingUse(StrEnum):
    """Whether the vendor uses API inputs/outputs for training (as stated on ``source_url``)."""

    UNKNOWN = "unknown"
    NO = "no"
    YES = "yes"
    OPT_OUT = "opt_out"  # used unless you opt out


class DataPolicyBasis(StrEnum):
    """What a :class:`DataPolicy` statement rests on."""

    VENDOR_POLICY = "vendor_policy"
    """The vendor's policy page ``source_url``, read on ``checked_at``."""
    LOCAL_INFERENCE = "local_inference"
    """Not a vendor statement: the runtime runs on the user's own machine, so prompts do not reach a
    vendor at all. Valid only while the provider stays local (:func:`provider_is_local`)."""


class DataPolicy(BaseModel):
    """Data-retention / training statement of a vendor.

    With ``basis = vendor_policy`` (the default) facts are only filled from the page ``source_url``
    read on ``checked_at``; otherwise ``training_use`` stays ``unknown``. ``basis = local_inference``
    (local runtimes) is derived from running locally, not from a policy page: UIs must say so instead
    of showing a "checked on" line, and must not show it for a provider that is no longer local.
    """

    model_config = ConfigDict(frozen=True)

    basis: DataPolicyBasis = DataPolicyBasis.VENDOR_POLICY
    training_use: TrainingUse = TrainingUse.UNKNOWN
    retention: str | None = None
    source_url: str | None = None
    checked_at: date | None = None
    note: str | None = None


class BaseUrlCheck(BaseModel):
    """Where a preset's base URLs were confirmed."""

    model_config = ConfigDict(frozen=True)

    status: Literal["verified", "unverified"] = "unverified"
    source_url: str | None = None
    checked_at: date | None = None
    note: str | None = None


class ProviderPreset(BaseModel):
    """One entry of ``providers.yaml``."""

    model_config = ConfigDict(frozen=True)

    id: str
    label: dict[str, str] = Field(default_factory=dict)
    kind: ProviderKind
    protocol: ApiProtocol
    native: str | None = None
    keyless: bool = False
    default_region: Region = "intl"
    base_urls: dict[str, str | None] = Field(default_factory=dict)
    alt_base_urls: dict[str, dict[str, str | None]] = Field(default_factory=dict)
    """Endpoints of the same vendor for another ``kind`` (``{"openai-compatible": {cn, intl}}``)."""
    base_url_check: BaseUrlCheck = Field(default_factory=BaseUrlCheck)
    hosts: list[str] = Field(default_factory=list)
    key_env: str | None = None
    docs_url: str | None = None
    models_dev_provider: str | dict[str, str] | None = None
    default_family: str | None = None
    data_policy: DataPolicy = Field(default_factory=DataPolicy)

    @field_validator("base_urls")
    @classmethod
    def _regions(cls, value: dict[str, str | None]) -> dict[str, str | None]:
        unknown = set(value) - {"cn", "intl", "local"}
        if unknown:
            raise ValueError(f"unknown base_urls regions: {sorted(unknown)}")
        return value

    @field_validator("alt_base_urls")
    @classmethod
    def _alt_regions(cls, value: dict[str, dict[str, str | None]]) -> dict[str, dict[str, str | None]]:
        unknown = set(value) - set(_KIND_PROTOCOL)
        if unknown:
            raise ValueError(f"unknown alt_base_urls kinds: {sorted(unknown)}")
        for urls in value.values():
            cls._regions(urls)
        return value

    @property
    def local(self) -> bool:
        """True for local runtimes (Ollama, vLLM, LM Studio): nothing leaves the machine by default."""
        return self.kind == "local"

    @property
    def regions(self) -> list[str]:
        """Regions with a known base URL (the default region first)."""
        found = [r for r, url in self.base_urls.items() if url]
        return sorted(found, key=lambda r: (r != self.default_region, r))

    def base_url(self, region: str | None = None, kind: str | None = None) -> str | None:
        """Base URL for ``region`` (default region if ``None``); falls back to the default region's URL
        when the requested region has none (single-endpoint vendors). ``None`` = SDK default.

        ``kind`` other than the preset's own selects :attr:`alt_base_urls`; ``None`` when the vendor
        has no endpoint for that kind (the provider then needs its own ``base_url``).
        """
        urls = self.base_urls if kind is None or kind == self.kind else self.alt_base_urls.get(kind)
        if not urls:
            return None
        if region and urls.get(region):
            return urls[region]
        return urls.get(self.default_region) or next((url for url in urls.values() if url), None)

    def supports_kind(self, kind: str) -> bool:
        """True if the preset has endpoints for ``kind`` (its own kind or an ``alt_base_urls`` entry)."""
        return kind == self.kind or any((self.alt_base_urls.get(kind) or {}).values())

    def models_dev_providers(self, region: str | None = None) -> list[str]:
        """models.dev provider ids for catalog lookups, the one for ``region`` first."""
        mdp = self.models_dev_provider
        if mdp is None:
            return []
        if isinstance(mdp, str):
            return [mdp]
        first = region if region in mdp else self.default_region
        ordered = [mdp[first]] if first in mdp else []
        ordered += [v for k, v in sorted(mdp.items()) if v not in ordered]
        return ordered

    def all_hosts(self, kind: str | None = None) -> list[str]:
        """Hostnames this preset talks to (data-flow panel, plan §5.18), for ``kind`` (default: own)."""
        own = kind is None or kind == self.kind
        if self.hosts and own:
            return list(self.hosts)
        urls = self.base_urls if own else (self.alt_base_urls.get(kind) or {})
        hosts: list[str] = []
        for url in urls.values():
            host = urlparse(url).hostname if url else None
            if host and host not in hosts:
                hosts.append(host)
        return hosts

    def label_for(self, locale: str | None = None) -> str:
        """Display name: the ``models.provider.<id>`` message if the catalogs have one, else the YAML label."""
        from orange_core import i18n

        key = f"models.provider.{self.id}"
        text = i18n.t(key, locale)
        if text != key:
            return text
        loc = i18n.normalize_locale(locale or i18n.get_locale())
        if loc.startswith("zh") and "zh" in self.label:
            return self.label["zh"]
        return self.label.get("en") or self.id


# ============================================================================================
# locality
# ============================================================================================

#: Host-name suffixes reserved for private networks (mDNS, ICANN ``.internal``, RFC 8375 home.arpa).
_PRIVATE_SUFFIXES = (".local", ".internal", ".lan", ".home.arpa")


def is_private_host(host: str) -> bool:
    """True for loopback / private / link-local addresses, ``localhost``, private-network suffixes
    (``.local``, ``.internal``, ``.lan``, ``.home.arpa``) and single-label LAN names (``gpu-box``)."""
    host = host.strip().strip("[]").rstrip(".").lower()
    if not host:
        return False
    if host in {"localhost", "localhost.localdomain"} or host.endswith(_PRIVATE_SUFFIXES):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host and ":" not in host
    return ip.is_loopback or ip.is_private or ip.is_link_local


def provider_is_local(
    provider_id: str,
    providers: Mapping[str, ProviderConfig],
    presets: Mapping[str, ProviderPreset],
) -> bool:
    """The one locality rule (used by the catalog, routing and the provider resolver).

    * a configured provider is local iff ``kind = "local"`` **and** its own ``base_url`` (if any)
      points to this machine or the private network (:func:`is_private_host`) — a local preset whose
      ``kind`` was changed, or that points to a cloud host, is *not* local;
    * an unconfigured id is local iff it names a local preset (Ollama, vLLM, LM Studio).
    """
    cfg = providers.get(provider_id)
    if cfg is None:
        preset = presets.get(provider_id)
        return bool(preset is not None and preset.local)
    if cfg.kind != "local":
        return False
    if cfg.base_url:
        host = urlparse(cfg.base_url.strip()).hostname
        return bool(host) and is_private_host(host or "")
    return True


class _PresetFile(BaseModel):
    presets: list[ProviderPreset]


_cache_lock = threading.Lock()
_cache: dict[Path, tuple[float, dict[str, ProviderPreset]]] = {}


def _default_path() -> Path:
    from orange_core.resources import catalog_root

    return catalog_root() / PRESETS_FILE


def _parse(path: Path) -> dict[str, ProviderPreset]:
    try:
        raw: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as exc:
        raise CatalogInvalid(f"{path}: {exc}", details={"path": str(path)}) from exc
    try:
        parsed = _PresetFile.model_validate(raw)
    except ValidationError as exc:
        raise CatalogInvalid(f"{path}: {exc}", details={"path": str(path)}) from exc
    presets: dict[str, ProviderPreset] = {}
    for preset in parsed.presets:
        if preset.id in presets:
            raise CatalogInvalid(f"{path}: duplicate preset {preset.id!r}", details={"path": str(path)})
        presets[preset.id] = preset
    return presets


def load_presets(path: Path | None = None) -> dict[str, ProviderPreset]:
    """Presets keyed by id (cached per file, reloaded when the file's mtime changes)."""
    path = (path or _default_path()).resolve()
    try:
        mtime = path.stat().st_mtime
    except OSError as exc:
        raise CatalogInvalid(f"{path} not found", details={"path": str(path)}) from exc
    with _cache_lock:
        hit = _cache.get(path)
        if hit is not None and hit[0] == mtime:
            return dict(hit[1])
    presets = _parse(path)
    with _cache_lock:
        _cache[path] = (mtime, presets)
    return dict(presets)


def get_preset(preset_id: str, presets: Mapping[str, ProviderPreset] | None = None) -> ProviderPreset:
    """The preset ``preset_id``; raises :class:`~orange_core.models.errors.PresetUnknown`."""
    table = presets if presets is not None else load_presets()
    try:
        return table[preset_id]
    except KeyError:
        raise PresetUnknown(
            f"unknown provider preset {preset_id!r}",
            details={"preset": preset_id, "known": sorted(table)},
        ) from None
