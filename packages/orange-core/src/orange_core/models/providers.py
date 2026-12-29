"""Provider credentials and endpoints (plan §5.9): :class:`ProviderResolverImpl`.

Implements :class:`orange_core.runtime_api.ProviderResolver`: the runtime asks for a provider id
(the part before ``:`` of a :class:`~orange_core.runtime_api.ModelRef`) and receives a
:class:`~orange_core.runtime_api.ResolvedProvider` — protocol, base URL, API key, preferred
pydantic-ai provider module and extra headers.

Merging rules (``[providers.<id>]`` in ``~/.orange/config.toml`` over ``content/catalog/providers.yaml``):

* ``preset`` = ``ProviderConfig.preset``, or the provider id itself when it names a preset;
* ``base_url`` = the user's ``base_url``, else the preset URL of the user's ``region`` (default:
  the preset's ``default_region``) **for the provider's ``kind``**; ``None`` means "SDK default"
  (Google);
* ``protocol`` / ``native`` come from the preset unless the user changed ``kind`` (e.g. MiniMax used
  through its OpenAI-compatible endpoint), in which case the protocol follows ``kind``, no native
  provider is preferred, and the base URL comes from the preset's ``alt_base_urls`` for that kind —
  never from the preset's URL for the other protocol. Without one the provider needs its own
  ``base_url`` (``add_provider`` enforces it; ``resolve`` raises ``models.base_url_missing``). An
  extra ``protocol = "..."`` key in the provider table wins over both;
* extra ``headers = {...}`` in the provider table are passed through;
* the key is read from the :class:`~orange_core.secrets.SecretStore` under ``key_ref`` (default: the
  provider id). Keyless local runtimes (Ollama, vLLM, LM Studio, or ``kind = "local"``) need none.
  An invalid key id (``"my key"``) is reported as ``models.key_missing`` with
  ``reason = "secrets.invalid_ref"``, never as a bare secrets error;
* API keys never travel over plain ``http`` to a public host: ``resolve`` re-checks every base URL
  it returns together with a key (hand-edited ``config.toml`` included) and raises
  ``models.provider_base_url_invalid``; ``add_provider`` / ``set_api_key`` refuse such setups.

Rate limits (plan §5.5): ``resolve`` also returns the provider's effective request limits —
``max_concurrent`` (``[providers.<id>] max_concurrent``, else :data:`DEFAULT_PROVIDER_MAX_CONCURRENT`)
and ``requests_per_minute`` (unset = none). The runtime enforces them process-wide, per provider id
(``orange_runtime.limits``), so every workspace of a server shares one quota per provider.

Implicit providers: a preset id that has no ``[providers.<id>]`` table still resolves when the
preset is keyless (``ollama:qwen3:8b`` works out of the box) or when a key is stored under the
preset id (e.g. ``ORANGE_SECRET_DEEPSEEK`` in CI).

Every failure raises a subclass of :class:`~orange_core.runtime_api.ModelUnavailable` with its own
code (``models.provider_not_configured``, ``models.provider_disabled``, ``models.key_missing``,
``models.base_url_missing``, ``models.provider_base_url_invalid``), so runtimes can move on to
fallback models.

Management (``add_provider`` / ``remove_provider`` / ``set_enabled`` / ``set_api_key``) returns the
new :class:`~orange_core.config.AppConfig`; persisting it (``save_app_config``) is the caller's job.
API keys go to the secret store only — never into config files, events or logs.
"""

from __future__ import annotations

import logging
import re
import threading
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse, urlsplit

from pydantic import BaseModel, ConfigDict, Field

from orange_core.components.definitions import LOCAL_PROVIDER_ID
from orange_core.config import AppConfig, ModelPrice, ProjectConfig, ProviderConfig
from orange_core.errors import OrangeError, ValidationFailed
from orange_core.hosts import host_of_url
from orange_core.models.errors import (
    InvalidProviderId,
    ProviderBaseUrlInvalid,
    ProviderBaseUrlMissing,
    ProviderDisabled,
    ProviderExists,
    ProviderKeyMissing,
    ProviderNotConfigured,
    ProviderNotFound,
    ReservedProviderId,
    SelfHostedInvalid,
)
from orange_core.models.presets import (
    DataPolicy,
    DataPolicyBasis,
    Locality,
    ProviderPreset,
    SelfHostedIssue,
    get_preset,
    is_private_host,
    load_presets,
    protocol_for_kind,
    provider_is_local,
    provider_is_zdr,
    provider_locality,
    self_hosted_issue,
    self_hosted_refusal,
)
from orange_core.runtime_api import ApiProtocol, ResolvedProvider
from orange_core.secrets import InvalidKeyRef, SecretStore, SecretsUnavailable, env_var_name

__all__ = [
    "DEFAULT_PROVIDER_MAX_CONCURRENT",
    "KEY_REF_RE",
    "PROVIDER_ID_RE",
    "InvalidBaseUrl",
    "ProviderResolverImpl",
    "ProviderStatus",
    "RegionUnavailable",
    "check_self_hosted",
    "is_local_provider",
    "normalize_base_url",
    "referencing_roles",
    "validate_base_url",
]

log = logging.getLogger(__name__)

#: Orange provider ids: lower-case, no ``:`` (it separates provider and model in a ModelRef).
PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
#: Secret-store key ids (the rule :class:`~orange_core.secrets.SecretStore` enforces).
KEY_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@\-]{0,127}$")
#: Requests in flight per provider when ``[providers.<id>] max_concurrent`` is unset (plan §5.5).
DEFAULT_PROVIDER_MAX_CONCURRENT = 8


class InvalidBaseUrl(ValidationFailed):
    code = "models.invalid_base_url"


class RegionUnavailable(ValidationFailed):
    code = "models.region_unavailable"


def provider_data_policy(preset: ProviderPreset | None, *, local: bool) -> DataPolicy | None:
    """The preset's policy; a ``local_inference`` statement only while the provider is local."""
    if preset is None:
        return None
    if preset.data_policy.basis is DataPolicyBasis.LOCAL_INFERENCE and not local:
        return DataPolicy()
    return preset.data_policy


def provider_hosts(cfg: ProviderConfig, preset: ProviderPreset | None) -> list[str]:
    """Host names a provider's requests go to: its own ``base_url``'s host, else the preset's URL for
    the configured region and wire protocol (data-flow display, egress allow-list, plan §5.18)."""
    if cfg.base_url:
        host = host_of_url(cfg.base_url)
        return [host] if host else []
    if preset is None or not preset.supports_kind(cfg.kind):
        return []
    url = preset.base_url(cfg.region, kind=cfg.kind)
    host = urlparse(url).hostname if url else None
    return [host] if host else preset.all_hosts(cfg.kind)


class ProviderStatus(BaseModel):
    """What the settings page / ``orange provider list`` shows. Never contains a key."""

    model_config = ConfigDict(frozen=True)

    id: str
    label: str
    preset: str | None = None
    kind: str
    protocol: ApiProtocol
    native: str | None = None
    region: str | None = None
    base_url: str | None = None
    hosts: list[str] = Field(default_factory=list)
    enabled: bool = True
    custom: bool = False
    price_multiplier: float | None = None
    model_prices: dict[str, ModelPrice] = Field(default_factory=dict)
    configured: bool
    """True when ``[providers.<id>]`` exists (False for implicit / available presets)."""
    local: bool = False
    """Inference stays on this computer or on the user's own server (``local_models_only`` accepts it)."""
    locality: Locality = "remote"
    """``this_machine`` / ``own_server`` (flagged ``self_hosted``) / ``remote`` (data-flow display)."""
    zero_data_retention: bool = False
    """The user's attestation "I have a zero-data-retention agreement for this provider account"
    (``[providers.<id>] zero_data_retention``); Orange cannot verify it."""
    zdr: bool = False
    """``[privacy] zdr_only`` accepts this provider: it is local (this computer or the user's own
    server) or attested ``zero_data_retention``."""
    self_hosted: bool = False
    """The user's flag: "I run this model server myself"."""
    self_hosted_issue: SelfHostedIssue | None = None
    """Why a flagged provider does not count as the user's own server: ``stale`` (``base_url`` now
    points elsewhere than the host the flag was given for), ``vendor_host``, ``plain_http_public``."""
    can_self_host: bool = False
    """The flag could be set now (configured, own ``base_url``, not this computer, not a vendor host,
    not Gemini, not plain http to a public address): settings pages offer "Mark as my server"."""
    server_host: str | None = None
    """Host of the user's own server (``locality = own_server``), for "your server <host>"."""
    keyless: bool = False
    key_ref: str | None = None
    key_present: bool = False
    key_source: str | None = None
    """``env`` / secret backend name / None — where the key would be read from."""
    ready: bool
    problem: str | None = None
    """Error code when not ready (``models.key_missing`` …)."""
    base_url_verified: bool | None = None
    data_policy: DataPolicy | None = None
    max_concurrent: int | None = None
    """Effective limit of requests in flight (``max_concurrent`` or the default), shared by every
    workspace of the server."""
    requests_per_minute: int | None = None
    """Effective per-minute request limit (``None`` = none)."""


#: The version segment google-genai adds to a Gemini base URL itself.
_GEMINI_VERSION = re.compile(r"/v1(?:beta|alpha)?$")
_ENDPOINT = re.compile(r"/(?:chat/completions|completions|responses|embeddings|messages|models)$")


def normalize_base_url(url: str, kind: str) -> str:
    """Reduce a pasted endpoint to the SDK base. Never reflect URL credentials in an error."""
    base = validate_base_url(url, allow_http=True).rstrip("/")
    path = urlsplit(base).path
    if match := _ENDPOINT.search(path):
        base = base[: -len(match.group())].rstrip("/")
    if kind == "anthropic-compatible" and urlsplit(base).path.endswith("/v1"):
        base = base[:-3].rstrip("/")
    if kind == "gemini" and (match := _GEMINI_VERSION.search(urlsplit(base).path)):
        base = base[: -len(match.group())].rstrip("/")
    return base


def validate_base_url(url: str, *, allow_http: bool) -> str:
    """``url`` if it is an absolute http(s) URL; plain ``http`` only to loopback / private hosts or
    when ``allow_http`` (keyless local runtimes) — API keys never travel unencrypted over the internet."""
    url = url.strip()
    try:
        parsed = urlparse(url)
        _ = parsed.port
        if (
            parsed.scheme not in ("http", "https") or not parsed.hostname or parsed.username is not None
            or "?" in url or "#" in url or "\\" in url or any(ch.isspace() or not ch.isprintable() for ch in url)
        ):
            raise ValueError
    except ValueError:
        raise InvalidBaseUrl(
            "Use an absolute HTTP(S) API URL without credentials, query or fragment.",
            details={"base_url": "…"},
        ) from None
    if parsed.scheme == "http" and not allow_http and not is_private_host(parsed.hostname):
        raise InvalidBaseUrl(
            f"base_url {url!r} uses plain http to a public host; use https",
            details={"base_url": url},
        )
    return url.strip()


def is_local_provider(
    provider_id: str, app: AppConfig, presets: Mapping[str, ProviderPreset] | None = None
) -> bool:
    """True if inference stays on this computer or on the user's own (``self_hosted``) server — the
    same rule as :meth:`ModelCatalog.is_local <orange_core.models.catalog.ModelCatalog.is_local>`
    (:func:`~orange_core.models.presets.provider_is_local`)."""
    table = presets if presets is not None else load_presets()
    return provider_is_local(provider_id, app.providers, table)


def check_self_hosted(
    provider_id: str, kind: str, base_url: str | None, presets: Mapping[str, ProviderPreset]
) -> str:
    """The host to record in ``self_hosted_host``, or :class:`~orange_core.models.errors.SelfHostedInvalid`
    unless ``self_hosted`` makes sense: the provider needs its own ``base_url``, must speak an API a
    self-run server offers (not Gemini), must not point to a cloud vendor's host and must not send
    prompts over plain ``http`` across the internet
    (:func:`~orange_core.models.presets.self_hosted_refusal`)."""
    refusal = self_hosted_refusal(kind, base_url, presets)
    if refusal is not None:
        reason, host = refusal
        details: dict[str, Any] = {"provider": provider_id, "reason": reason}
        if host:
            details["host"] = host
        messages = {
            "no_base_url": "a self-hosted model server needs its base_url",
            "kind": "Gemini cannot be self-hosted",
            "vendor_host": f"{host} is a cloud vendor, not your own server",
            "plain_http_public": f"{host} would be reached over plain http across the internet",
        }
        raise SelfHostedInvalid(messages.get(reason, reason), details=details)
    return host_of_url(base_url) or ""  # never empty here: no host is refused above


def referencing_roles(app: AppConfig | ProjectConfig, provider_id: str) -> list[str]:
    """App or project roles / panels / fallbacks that route to ``provider_id`` (warn before removing it)."""
    prefix = f"{provider_id}:"
    found: list[str] = []
    models = app.models
    for role, ref in models.roles.items():
        if ref.startswith(prefix):
            found.append(role)
    for table in (models.panels, models.fallbacks):
        for role, refs in table.items():
            if any(r.startswith(prefix) for r in refs) and role not in found:
                found.append(role)
    return found


def _check_cache_read(
    provider_id: str, prices: Mapping[str, ModelPrice], stored: Mapping[str, ModelPrice]
) -> None:
    """Refuse a new or changed price whose cached input costs more than its input. Checked where prices
    are entered, not when ``config.toml`` is read: an entry written by hand must not stop Orange."""
    for model, price in prices.items():
        if price != stored.get(model) and price.cache_read is not None and price.cache_read > price.input:
            raise ValidationFailed(
                "the cached input price cannot exceed the input price",
                details={"provider": provider_id, "model": model, "field": "cache_read"},
            )


class ProviderResolverImpl:
    """:class:`~orange_core.runtime_api.ProviderResolver` over the app config, presets and secrets.

    Thread-safe: management calls swap the internal config under a lock; ``resolve`` reads a
    consistent snapshot.
    """

    def __init__(
        self,
        app_config: AppConfig,
        secrets: SecretStore,
        presets: Mapping[str, ProviderPreset] | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._app = app_config
        self._secrets = secrets
        self._presets: Mapping[str, ProviderPreset] = presets if presets is not None else load_presets()

    # --- state -----------------------------------------------------------------------------------
    @property
    def app_config(self) -> AppConfig:
        """The current app configuration (after management calls)."""
        with self._lock:
            return self._app

    @property
    def presets(self) -> Mapping[str, ProviderPreset]:
        return self._presets

    def reload(self, app_config: AppConfig) -> None:
        """Replace the configuration (e.g. after ``config.toml`` was edited)."""
        with self._lock:
            self._app = app_config

    # --- resolution ------------------------------------------------------------------------------
    def _effective(self, provider_id: str) -> tuple[ProviderConfig, ProviderPreset | None, bool]:
        """(config, preset, configured?) — raises ProviderNotConfigured."""
        app = self.app_config
        cfg = app.providers.get(provider_id)
        if cfg is not None:
            return cfg, self._presets.get(cfg.preset or provider_id), True
        preset = self._presets.get(provider_id)
        if preset is not None and (preset.keyless or self._has_key(provider_id)):
            implicit = ProviderConfig(kind=preset.kind, preset=preset.id)
            return implicit, preset, False
        raise ProviderNotConfigured(
            f"provider {provider_id!r} is not configured; add it with: orange provider add {provider_id}",
            details={
                "provider": provider_id,
                "is_preset": preset is not None,
                "command": f"orange provider add {provider_id}",
            },
        )

    def _has_key(self, key_ref: str) -> bool:
        try:
            return self._secrets.has(key_ref)
        except (SecretsUnavailable, OrangeError):
            return False

    @staticmethod
    def _uses_preset_wire(cfg: ProviderConfig, preset: ProviderPreset | None) -> bool:
        return preset is not None and cfg.kind == preset.kind

    def _protocol(self, cfg: ProviderConfig, preset: ProviderPreset | None) -> ApiProtocol:
        extra = (cfg.model_extra or {}).get("protocol")
        if extra:
            try:
                return ApiProtocol(extra)
            except ValueError:
                log.warning("ignoring unknown protocol %r in provider config", extra)
        if preset is not None and self._uses_preset_wire(cfg, preset):
            return preset.protocol
        return protocol_for_kind(cfg.kind)

    def _keyless(self, cfg: ProviderConfig, preset: ProviderPreset | None) -> bool:
        if cfg.kind == "local":
            return True
        return bool(preset is not None and preset.keyless and self._uses_preset_wire(cfg, preset))

    @staticmethod
    def _base_url(cfg: ProviderConfig, preset: ProviderPreset | None) -> str | None:
        """The user's URL, else the preset's URL **for ``cfg.kind``** (alt URLs when the kind differs)."""
        if cfg.base_url:
            return normalize_base_url(cfg.base_url, cfg.kind)
        if preset is not None:
            return preset.base_url(cfg.region, kind=cfg.kind)
        return None

    def _read_key(self, provider_id: str, key_ref: str, *, keyless: bool) -> str | None:
        try:
            return self._secrets.get(key_ref)
        except (SecretsUnavailable, InvalidKeyRef) as exc:
            if keyless:
                return None
            raise ProviderKeyMissing(
                f"cannot read the API key of provider {provider_id!r}: {exc.message}",
                details={
                    "provider": provider_id,
                    "key_ref": key_ref,
                    "env": env_var_name(key_ref),
                    "reason": exc.code,
                },
            ) from exc

    def resolve(self, provider_id: str) -> ResolvedProvider:
        """Everything the runtime needs for ``provider_id``; raises a ``ModelUnavailable`` subclass."""
        cfg, preset, _configured = self._effective(provider_id)
        if not cfg.enabled:
            raise ProviderDisabled(f"provider {provider_id!r} is disabled", details={"provider": provider_id})
        protocol = self._protocol(cfg, preset)
        native = preset.native if preset is not None and self._uses_preset_wire(cfg, preset) else None
        try:
            base_url = self._base_url(cfg, preset)
        except InvalidBaseUrl as exc:
            raise ProviderBaseUrlInvalid(
                exc.message, details={"provider": provider_id, **exc.details}
            ) from exc
        if base_url is None and native is None and protocol is not ApiProtocol.GEMINI:
            raise ProviderBaseUrlMissing(
                f"provider {provider_id!r} has no base_url", details={"provider": provider_id}
            )
        keyless = self._keyless(cfg, preset)
        key_ref = cfg.key_ref or (None if keyless else provider_id)
        api_key = self._read_key(provider_id, key_ref, keyless=keyless) if key_ref is not None else None
        if api_key is None and not keyless:
            raise ProviderKeyMissing(
                f"no API key stored for provider {provider_id!r} (key id {key_ref!r})",
                details={
                    "provider": provider_id,
                    "key_ref": key_ref,
                    "env": env_var_name(key_ref or provider_id),
                    "command": f"orange provider add {provider_id}",
                },
            )
        if base_url is not None:
            try:
                base_url = validate_base_url(base_url, allow_http=api_key is None)
            except InvalidBaseUrl as exc:
                raise ProviderBaseUrlInvalid(
                    f"provider {provider_id!r}: {exc.message}",
                    details={"provider": provider_id, "base_url": base_url, "with_key": api_key is not None},
                ) from exc
        headers_raw: Any = (cfg.model_extra or {}).get("headers") or {}
        headers = {str(k): str(v) for k, v in headers_raw.items()} if isinstance(headers_raw, dict) else {}
        max_concurrent, per_minute = self.limits_of(cfg)
        return ResolvedProvider(
            id=provider_id,
            preset=preset.id if preset is not None else None,
            protocol=protocol,
            base_url=base_url,
            api_key=api_key,
            native=native,
            headers=headers,
            max_concurrent=max_concurrent,
            requests_per_minute=per_minute,
        )

    @staticmethod
    def limits_of(cfg: ProviderConfig) -> tuple[int | None, int | None]:
        """``(max_concurrent, requests_per_minute)`` in effect for ``cfg`` (defaults applied)."""
        return cfg.max_concurrent or DEFAULT_PROVIDER_MAX_CONCURRENT, cfg.requests_per_minute

    def is_local(self, provider_id: str) -> bool:
        return is_local_provider(provider_id, self.app_config, self._presets)

    # --- listing ---------------------------------------------------------------------------------
    def status(self, provider_id: str, *, locale: str | None = None) -> ProviderStatus:
        """Status of one provider (configured, implicit, or merely available as a preset)."""
        app = self.app_config
        cfg = app.providers.get(provider_id)
        configured = cfg is not None
        preset = self._presets.get((cfg.preset if cfg else None) or provider_id)
        if cfg is None:
            if preset is None:
                raise ProviderNotFound(f"unknown provider {provider_id!r}", details={"provider": provider_id})
            cfg = ProviderConfig(kind=preset.kind, preset=preset.id)
        keyless = self._keyless(cfg, preset)
        key_ref = cfg.key_ref or (None if keyless else provider_id)
        key_source: str | None = None
        problem: str | None = None
        if key_ref is not None:
            try:
                key_source = self._secrets.source(key_ref)
            except (SecretsUnavailable, InvalidKeyRef) as exc:
                problem = exc.code
        ready = True
        try:
            self.resolve(provider_id)
        except OrangeError as exc:
            ready = False
            problem = problem or exc.code
        label = cfg.label or (preset.label_for(locale) if preset else provider_id)
        locality = provider_locality(provider_id, app.providers, self._presets)
        local = locality != "remote"
        can_self_host = (
            configured
            and bool(cfg.base_url)
            and locality != "this_machine"
            and self_hosted_refusal(cfg.kind, cfg.base_url, self._presets) is None
        )
        try:
            base_url = self._base_url(cfg, preset)
        except InvalidBaseUrl:
            base_url = None
        return ProviderStatus(
            id=provider_id,
            label=label,
            preset=preset.id if preset else None,
            kind=cfg.kind,
            protocol=self._protocol(cfg, preset),
            native=preset.native if preset is not None and self._uses_preset_wire(cfg, preset) else None,
            region=cfg.region or (preset.default_region if preset else None),
            base_url=base_url,
            custom=configured and preset is None and not local,
            price_multiplier=cfg.price_multiplier,
            model_prices=cfg.model_prices,
            hosts=provider_hosts(cfg, preset),
            enabled=cfg.enabled,
            configured=configured,
            local=local,
            locality=locality,
            zero_data_retention=cfg.zero_data_retention,
            zdr=provider_is_zdr(provider_id, app.providers, self._presets),
            self_hosted=cfg.self_hosted,
            self_hosted_issue=self_hosted_issue(cfg, self._presets) if locality != "this_machine" else None,
            can_self_host=can_self_host,
            server_host=urlparse(cfg.base_url).hostname if locality == "own_server" and cfg.base_url else None,
            keyless=keyless,
            key_ref=key_ref,
            key_present=key_source is not None,
            key_source=key_source,
            ready=ready,
            problem=problem,
            base_url_verified=(preset.base_url_check.status == "verified")
            if preset is not None and not cfg.base_url and preset.supports_kind(cfg.kind)
            else None,
            data_policy=provider_data_policy(preset, local=local),
            max_concurrent=self.limits_of(cfg)[0],
            requests_per_minute=self.limits_of(cfg)[1],
        )

    def list_providers(
        self, *, include_presets: bool = False, locale: str | None = None
    ) -> list[ProviderStatus]:
        """Configured providers (config order), then — with ``include_presets`` — presets that are not
        configured yet (``configured=False``). Keys are never included, only whether one is present."""
        app = self.app_config
        out = [self.status(pid, locale=locale) for pid in app.providers]
        if include_presets:
            used = set(app.providers) | {c.preset for c in app.providers.values() if c.preset}
            out.extend(self.status(pid, locale=locale) for pid in self._presets if pid not in used)
        return out

    # --- management ------------------------------------------------------------------------------
    @staticmethod
    def _endpoint(
        pid: str, preset_obj: ProviderPreset | None, kind: str, region: str | None,
        base_url: str | None, *, has_key: bool,
    ) -> tuple[str | None, bool]:
        if region is not None and region not in ("cn", "intl"):
            raise RegionUnavailable(f"unknown region {region!r}", details={"provider": pid, "region": region})
        if preset_obj is not None and not base_url:
            same_wire = kind == preset_obj.kind
            if not same_wire and not preset_obj.supports_kind(kind):
                # never pair this kind's protocol with the preset's URL for another protocol
                raise ProviderBaseUrlMissing(
                    f"preset {preset_obj.id!r} has no {kind} endpoint; provider {pid!r} needs a base_url",
                    details={"provider": pid, "preset": preset_obj.id, "kind": kind},
                )
            urls = preset_obj.base_urls if same_wire else preset_obj.alt_base_urls.get(kind, {})
            if (
                region is not None
                and not urls.get(region)
                and (not same_wire or preset_obj.native is None or any(urls.values()))
            ):
                raise RegionUnavailable(
                    f"preset {preset_obj.id!r} has no {region} endpoint",
                    details={
                        "provider": pid,
                        "preset": preset_obj.id,
                        "region": region,
                        "available": [r for r, url in urls.items() if url],
                    },
                )
        keyless = kind == "local" or bool(preset_obj and preset_obj.keyless and preset_obj.kind == kind)
        if base_url:
            base_url = validate_base_url(normalize_base_url(base_url, kind), allow_http=keyless and not has_key)
        elif preset_obj is None and kind != "gemini":
            raise ProviderBaseUrlMissing(
                f"provider {pid!r} needs a base_url (no preset)", details={"provider": pid}
            )
        return base_url or None, keyless

    def add_provider(
        self,
        provider_id: str | None = None,
        *,
        preset: str | None = None,
        kind: str | None = None,
        base_url: str | None = None,
        region: str | None = None,
        api_key: str | None = None,
        key_ref: str | None = None,
        label: str | None = None,
        enabled: bool = True,
        headers: Mapping[str, str] | None = None,
        replace: bool = False,
        self_hosted: bool = False,
        price_multiplier: float | None = None,
        model_prices: dict[str, ModelPrice] | None = None,
    ) -> AppConfig:
        """Add (or with ``replace`` overwrite) ``[providers.<id>]``; store ``api_key`` in the secret store.

        ``provider_id`` defaults to the preset id. ``self_hosted`` marks a model server the user runs
        (checked by :func:`check_self_hosted`). Returns the new app config (not saved).
        """
        pid = provider_id or preset
        if not pid or not PROVIDER_ID_RE.match(pid):
            raise InvalidProviderId(
                f"provider id must match {PROVIDER_ID_RE.pattern}, got {pid!r}", details={"provider": pid}
            )
        if pid == LOCAL_PROVIDER_ID:
            raise ReservedProviderId(
                f"provider id {pid!r} is reserved for Orange's own local models (optional components)",
                details={"provider": pid, "reason": "reserved"},
            )
        preset_obj = get_preset(preset, self._presets) if preset else None
        kind = kind or (preset_obj.kind if preset_obj else None)
        if kind is None:
            raise ValidationFailed(
                "either a preset or a kind is required", details={"provider": pid, "field": "kind"}
            )
        base_url, keyless = self._endpoint(pid, preset_obj, kind, region, base_url, has_key=bool(api_key))
        self_hosted_host = check_self_hosted(pid, kind, base_url, self._presets) if self_hosted else None
        if api_key is not None and not api_key.strip():
            raise ValidationFailed("the API key is empty", details={"provider": pid, "field": "api_key"})
        ref = key_ref or (pid if (api_key or not keyless) else None)
        if ref is not None and not KEY_REF_RE.match(ref):
            raise InvalidKeyRef(
                "key ids are 1-128 characters: letters, digits and . _ : @ -",
                details={"provider": pid, "key_ref": ref[:64]},
            )
        extra: dict[str, Any] = {}
        if headers:
            extra["headers"] = {str(k): str(v) for k, v in headers.items()}
        try:
            cfg = ProviderConfig(
                kind=kind,  # type: ignore[arg-type]
                base_url=base_url,
                region=region,  # type: ignore[arg-type]
                key_ref=ref,
                label=label,
                enabled=enabled,
                preset=preset_obj.id if preset_obj else None,
                self_hosted=self_hosted,
                self_hosted_host=self_hosted_host,
                price_multiplier=price_multiplier,
                model_prices=model_prices or {},
                **extra,
            )
        except ValueError as exc:
            raise ValidationFailed(str(exc), details={"provider": pid}) from exc
        _check_cache_read(pid, cfg.model_prices, {})
        with self._lock:
            if pid in self._app.providers and not replace:
                raise ProviderExists(f"provider {pid!r} already exists", details={"provider": pid})
            if api_key:
                assert ref is not None
                self._secrets.set(ref, api_key.strip())
            providers = {**self._app.providers, pid: cfg}
            self._app = self._app.model_copy(update={"providers": providers})
            return self._app

    def edit_provider(self, provider_id: str, **fields: Any) -> AppConfig:
        """Apply only submitted fields. Preserve unrelated settings and the original host attestation."""
        allowed = {"label", "kind", "region", "base_url", "price_multiplier", "model_prices"}
        with self._lock:
            cfg = self._app.providers.get(provider_id)
            if cfg is None:
                raise ProviderNotFound("unknown provider", details={"provider": provider_id})
            if fields.keys() - allowed or ("kind" in fields and fields["kind"] is None):
                raise ValidationFailed("invalid provider edit", details={"provider": provider_id})
            if "model_prices" in fields:
                raw_prices = fields["model_prices"]
                if raw_prices is None:
                    fields["model_prices"] = {}
                elif isinstance(raw_prices, dict):
                    merged_prices: dict[str, Any] = {}
                    for mid, entry in raw_prices.items():
                        prev = cfg.model_prices.get(mid)
                        if prev is not None:
                            patch_entry: dict[str, Any] | None = None
                            if isinstance(entry, ModelPrice):
                                patch_entry = entry.model_dump(exclude_unset=True)
                            elif isinstance(entry, dict):
                                patch_entry = dict(entry)
                            if patch_entry is not None:
                                if "currency" not in patch_entry:
                                    patch_entry["currency"] = prev.currency
                                for rate in ("cache_read", "cache_write"):
                                    if rate in patch_entry or getattr(prev, rate) is None:
                                        continue
                                    if patch_entry["currency"] != prev.currency:
                                        # a kept rate would silently change its currency
                                        raise ValidationFailed(
                                            "the stored cache prices are in another currency: send them "
                                            "in the new one, or null",
                                            details={"provider": provider_id, "model": mid, "field": rate},
                                        )
                                    patch_entry[rate] = getattr(prev, rate)
                                merged_prices[mid] = patch_entry
                                continue
                        merged_prices[mid] = entry
                    fields["model_prices"] = merged_prices
            data = {**cfg.model_dump(), **fields}
            preset = self._presets.get(cfg.preset or provider_id)
            data["base_url"], _ = self._endpoint(
                provider_id, preset, data["kind"], data["region"], data["base_url"],
                has_key=bool(cfg.key_ref and self._has_key(cfg.key_ref)),
            )
            if not data["base_url"] or data["kind"] == "gemini":
                data.update(self_hosted=False, self_hosted_host=None)
            if host_of_url(data["base_url"]) != host_of_url(self._base_url(cfg, preset)):
                data["zero_data_retention"] = False  # the agreement was with the previous service
            try:
                updated = ProviderConfig.model_validate(data)
            except ValueError as exc:
                raise ValidationFailed("invalid provider settings", details={"provider": provider_id}) from exc
            if "model_prices" in fields:
                _check_cache_read(provider_id, updated.model_prices, cfg.model_prices)
            providers = {**self._app.providers, provider_id: updated}
            self._app = self._app.model_copy(update={"providers": providers})
            return self._app

    def remove_provider(self, provider_id: str, *, delete_key: bool = True) -> AppConfig:
        """Remove ``[providers.<id>]`` (and its key unless another provider shares the key id)."""
        with self._lock:
            cfg = self._app.providers.get(provider_id)
            if cfg is None:
                raise ProviderNotFound(f"unknown provider {provider_id!r}", details={"provider": provider_id})
            providers = {k: v for k, v in self._app.providers.items() if k != provider_id}
            keyless = self._keyless(cfg, self._presets.get(cfg.preset or provider_id))
            ref = cfg.key_ref or (None if keyless else provider_id)
            if delete_key and ref and not any((c.key_ref or pid) == ref for pid, c in providers.items()):
                try:
                    self._secrets.delete(ref)
                except (SecretsUnavailable, InvalidKeyRef) as exc:
                    log.warning("could not delete the key of provider %s: %s", provider_id, exc.message)
            self._app = self._app.model_copy(update={"providers": providers})
            return self._app

    def set_enabled(self, provider_id: str, enabled: bool) -> AppConfig:
        with self._lock:
            cfg = self._app.providers.get(provider_id)
            if cfg is None:
                raise ProviderNotFound(f"unknown provider {provider_id!r}", details={"provider": provider_id})
            providers = {**self._app.providers, provider_id: cfg.model_copy(update={"enabled": enabled})}
            self._app = self._app.model_copy(update={"providers": providers})
            return self._app

    def set_zero_data_retention(self, provider_id: str, attested: bool) -> AppConfig:
        """Set or clear the user's attestation "I have a zero-data-retention agreement for this
        provider account" (``[privacy] zdr_only`` then accepts it). Only configured providers."""
        with self._lock:
            cfg = self._app.providers.get(provider_id)
            if cfg is None:
                raise ProviderNotFound(f"unknown provider {provider_id!r}", details={"provider": provider_id})
            updated = cfg.model_copy(update={"zero_data_retention": attested})
            providers = {**self._app.providers, provider_id: updated}
            self._app = self._app.model_copy(update={"providers": providers})
            return self._app

    def set_self_hosted(self, provider_id: str, self_hosted: bool) -> AppConfig:
        """Set or clear the user's "I run this server myself" flag of a configured provider. Setting
        it records the current host (``self_hosted_host``): the flag holds only for that host."""
        with self._lock:
            cfg = self._app.providers.get(provider_id)
            if cfg is None:
                raise ProviderNotFound(f"unknown provider {provider_id!r}", details={"provider": provider_id})
            host = check_self_hosted(provider_id, cfg.kind, cfg.base_url, self._presets) if self_hosted else None
            updated = cfg.model_copy(update={"self_hosted": self_hosted, "self_hosted_host": host})
            providers = {**self._app.providers, provider_id: updated}
            self._app = self._app.model_copy(update={"providers": providers})
            return self._app

    def set_api_key(self, provider_id: str, api_key: str) -> AppConfig:
        """Store a (new) key for a configured provider; sets ``key_ref`` to the provider id if unset.

        Raises :class:`InvalidBaseUrl` (nothing stored) when the provider's ``base_url`` is plain
        ``http`` to a public host, and :class:`~orange_core.secrets.InvalidKeyRef` for a bad key id.
        """
        if not api_key or not api_key.strip():
            raise ValidationFailed(
                "the API key is empty", details={"provider": provider_id, "field": "api_key"}
            )
        with self._lock:
            cfg = self._app.providers.get(provider_id)
            if cfg is None:
                raise ProviderNotFound(f"unknown provider {provider_id!r}", details={"provider": provider_id})
            if cfg.base_url:
                validate_base_url(cfg.base_url, allow_http=False)
            ref = cfg.key_ref or provider_id
            self._secrets.set(ref, api_key.strip())
            if cfg.key_ref != ref:
                providers = {**self._app.providers, provider_id: cfg.model_copy(update={"key_ref": ref})}
                self._app = self._app.model_copy(update={"providers": providers})
            return self._app
