"""Build pydantic-ai models from Orange provider settings (plan §5.9, D1 reuse table).

``build_model(ref, provider)`` turns a concrete :class:`~orange_core.runtime_api.ModelRef` and the
:class:`~orange_core.runtime_api.ResolvedProvider` produced by the provider resolver into a
``pydantic_ai`` model:

============================  ==============================================================
protocol                      model / provider
============================  ==============================================================
``openai-chat``               ``OpenAIChatModel`` (``ZaiModel`` / ``OllamaModel`` /
                              ``OpenRouterModel`` for those natives) with the native provider
                              named by ``provider.native`` (deepseek, moonshotai, alibaba, zai,
                              openrouter, ollama, openai), else ``OpenAICompatibleProvider``
``openai-responses``          ``OpenAIResponsesModel`` with the same provider choice
``anthropic-messages``        ``AnthropicModel`` + ``AnthropicProvider``
``gemini``                    ``GoogleModel`` + ``GoogleProvider`` (Gemini API, not Vertex)
============================  ==============================================================

Credential rule (plan §5.17): the API key and the base URL are **always passed explicitly**, so no
SDK falls back to ``OPENAI_API_KEY``, ``ANTHROPIC_API_KEY``, ``OPENAI_BASE_URL``,
``MOONSHOTAI_BASE_URL``, ``GOOGLE_GEMINI_BASE_URL``... (Gemini included: without a configured
``base_url`` the SDK default :data:`GEMINI_DEFAULT_URL` is passed). A provider without a key is only
accepted when it is keyless by nature (``native="ollama"``) or points at an explicit ``base_url`` (a
local vLLM / LM Studio server); then the placeholder :data:`NO_KEY_PLACEHOLDER` is sent. Otherwise
:class:`ModelUnavailable` is raised. Extra HTTP headers (``provider.headers``) travel through the
model settings (``extra_headers``).

The SDKs also copy *non-key* request data from the environment into every client they build; the
builders scrub it right after construction so nothing configured for another tool reaches an Orange
endpoint (:func:`scrub_sdk_client`): ``OPENAI_ORG_ID`` / ``OPENAI_PROJECT_ID`` (``OpenAI-Organization``
/ ``OpenAI-Project`` headers), ``OPENAI_ADMIN_KEY``, ``OPENAI_CUSTOM_HEADERS`` and
``ANTHROPIC_CUSTOM_HEADERS`` (arbitrary headers, often gateway credentials, that would even override
the ``Authorization`` / ``x-api-key`` header).

Building a model creates SDK clients, so :class:`ModelCache` keeps built models per
``(model ref, provider fingerprint)``; the fingerprint covers every field of the resolved provider
that reaches the SDK (the key only as a hash), so a changed key or base URL yields a fresh model. The
request limits (``max_concurrent`` / ``requests_per_minute``) are not part of it: they are enforced
around the built model (:mod:`orange_runtime.limits`), and changing them never rebuilds a client.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

from orange_core.runtime_api import ApiProtocol, ModelRef, ModelUnavailable, ResolvedProvider
from orange_core.secrets import redact, register_secret_value
from pydantic_ai.exceptions import UserError
from pydantic_ai.models import Model
from pydantic_ai.settings import ModelSettings

__all__ = [
    "GEMINI_DEFAULT_URL",
    "NATIVE_OPENAI_PROVIDERS",
    "NO_KEY_PLACEHOLDER",
    "ModelCache",
    "ModelFactory",
    "anthropic_sdk_provider",
    "build_model",
    "build_probe_model",
    "gemini_provider",
    "openai_sdk_provider",
    "provider_fingerprint",
    "require_api_key",
    "scrub_sdk_client",
]

log = logging.getLogger(__name__)

#: Sent as the API key to keyless local servers (the OpenAI SDK refuses an empty key).
NO_KEY_PLACEHOLDER = "orange-no-key"

ModelFactory = Callable[[ModelRef, ResolvedProvider], Model]
"""``(ref, provider) -> pydantic_ai Model``; :func:`build_model` is the production factory."""

#: native id -> (provider module, provider class, default base URL). The default base URL is passed
#: explicitly so that no provider reads a ``*_BASE_URL`` environment variable.
NATIVE_OPENAI_PROVIDERS: dict[str, tuple[str, str, str]] = {
    "openai": ("pydantic_ai.providers.openai", "OpenAIProvider", "https://api.openai.com/v1"),
    "deepseek": ("pydantic_ai.providers.deepseek", "DeepSeekProvider", "https://api.deepseek.com"),
    "moonshotai": ("pydantic_ai.providers.moonshotai", "MoonshotAIProvider", "https://api.moonshot.ai/v1"),
    "alibaba": (
        "pydantic_ai.providers.alibaba",
        "AlibabaProvider",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    ),
    "zai": ("pydantic_ai.providers.zai", "ZaiProvider", "https://api.z.ai/api/paas/v4"),
    "openrouter": ("pydantic_ai.providers.openrouter", "OpenRouterProvider", "https://openrouter.ai/api/v1"),
    "ollama": ("pydantic_ai.providers.ollama", "OllamaProvider", "http://127.0.0.1:11434/v1"),
}

#: Chat-completions model class per native provider (all subclasses of ``OpenAIChatModel``).
_CHAT_MODEL_CLASSES: dict[str, tuple[str, str]] = {
    "zai": ("pydantic_ai.models.zai", "ZaiModel"),
    "ollama": ("pydantic_ai.models.ollama", "OllamaModel"),
    "openrouter": ("pydantic_ai.models.openrouter", "OpenRouterModel"),
}

_ANTHROPIC_DEFAULT_URL = "https://api.anthropic.com"

#: The Gemini API host (google-genai's own default). Passed explicitly: with ``base_url=None`` the SDK
#: would take the host from ``GOOGLE_GEMINI_BASE_URL`` and send the key there.
GEMINI_DEFAULT_URL = "https://generativelanguage.googleapis.com/"

_KEYLESS_NATIVES = frozenset({"ollama"})

#: SDK environment variables holding extra request headers (``Name: value`` lines).
_OPENAI_HEADERS_ENV = "OPENAI_CUSTOM_HEADERS"
_ANTHROPIC_HEADERS_ENV = "ANTHROPIC_CUSTOM_HEADERS"


def _load(module: str, name: str) -> Any:
    import importlib

    return getattr(importlib.import_module(module), name)


def _native(provider: ResolvedProvider) -> str | None:
    return provider.native.strip().lower() if provider.native and provider.native.strip() else None


def require_api_key(provider: ResolvedProvider) -> str:
    """The key to send to ``provider``: its own key, or :data:`NO_KEY_PLACEHOLDER` for keyless servers.

    Raises :class:`ModelUnavailable` when a key is needed but missing - never falls back to the
    environment.
    """
    if provider.api_key:
        register_secret_value(provider.api_key)  # mask it in every later redact()/log line
        return provider.api_key
    if _native(provider) in _KEYLESS_NATIVES or provider.base_url:
        return NO_KEY_PLACEHOLDER
    raise ModelUnavailable(
        f"provider {provider.id!r} has no API key configured",
        details={"provider": provider.id, "reason": "missing_key"},
    )


def provider_fingerprint(provider: ResolvedProvider) -> str:
    """Stable hash of the fields of ``provider`` that shape the SDK client (the key only as its
    SHA-256; the request limits are left out)."""
    payload = {
        "id": provider.id,
        "preset": provider.preset,
        "protocol": str(provider.protocol),
        "base_url": provider.base_url,
        "native": provider.native,
        "headers": sorted(provider.headers.items()),
        "key": hashlib.sha256(provider.api_key.encode()).hexdigest() if provider.api_key else None,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:32]


def _settings(provider: ResolvedProvider) -> ModelSettings | None:
    if not provider.headers:
        return None
    return ModelSettings(extra_headers=dict(provider.headers))


def openai_sdk_provider(provider: ResolvedProvider) -> Any:
    """A pydantic-ai provider speaking the OpenAI SDK (chat, responses, embeddings) for ``provider``.

    A known ``native`` picks its dedicated provider class; anything else uses
    ``OpenAICompatibleProvider`` (which requires ``base_url`` and never reads ``OPENAI_API_KEY``).
    """
    key = require_api_key(provider)
    native = _native(provider)
    if native in NATIVE_OPENAI_PROVIDERS:
        module, cls_name, default_url = NATIVE_OPENAI_PROVIDERS[native]
        cls = _load(module, cls_name)
        sdk = cls(api_key=key, base_url=provider.base_url or default_url)
    else:
        if native is not None:
            log.warning(
                "provider %s: native %r has no dedicated pydantic-ai provider here; using OpenAI-compatible",
                provider.id,
                native,
            )
        if not provider.base_url:
            raise ModelUnavailable(
                f"provider {provider.id!r} needs a base_url (OpenAI-compatible endpoint)",
                details={"provider": provider.id, "reason": "missing_base_url"},
            )
        from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

        sdk = OpenAICompatibleProvider(
            provider.preset or provider.id, base_url=provider.base_url, api_key=key
        )
    scrub_sdk_client(sdk.client)
    return sdk


def anthropic_sdk_provider(provider: ResolvedProvider) -> Any:
    """``AnthropicProvider`` for ``provider`` (explicit key and base URL, environment headers scrubbed)."""
    from pydantic_ai.providers.anthropic import AnthropicProvider

    sdk = AnthropicProvider(
        api_key=require_api_key(provider), base_url=provider.base_url or _ANTHROPIC_DEFAULT_URL
    )
    scrub_sdk_client(sdk.client)
    if provider.preset is None and provider.api_key:
        # The SDK sends the key as ``Authorization: Bearer``; some relays only read ``x-api-key``.
        client: Any = sdk.client
        client._custom_headers = {**client._custom_headers, "x-api-key": provider.api_key}
    return sdk


def gemini_provider(provider: ResolvedProvider) -> Any:
    """``GoogleProvider`` (Gemini API) for ``provider``; the base URL is never left to the environment."""
    from pydantic_ai.providers.google import GoogleProvider

    return GoogleProvider(api_key=require_api_key(provider), base_url=provider.base_url or GEMINI_DEFAULT_URL)


def _env_headers(variable: str) -> dict[str, str]:
    """The headers an SDK parsed from ``variable`` (same rules as the SDKs: ``Name: value`` per line)."""
    raw = os.environ.get(variable)
    parsed: dict[str, str] = {}
    if raw is None:
        return parsed
    for line in raw.split("\n"):
        colon = line.find(":")
        if colon >= 0:
            parsed[line[:colon].strip()] = line[colon + 1 :].strip()
    return parsed


def _drop_env_headers(client: Any, variable: str) -> None:
    env = _env_headers(variable)
    if not env:
        return
    current = getattr(client, "_custom_headers", None)
    if not isinstance(current, dict):  # pragma: no cover - SDK internals changed
        log.warning("cannot scrub %s from %s", variable, type(client).__name__)
        return
    # The SDK merged ``{**env, **explicit}``: drop exactly the pairs that came from the environment.
    client._custom_headers = {k: v for k, v in current.items() if env.get(k) != v}


def scrub_sdk_client(client: Any) -> Any:
    """Remove request data an OpenAI / Anthropic SDK client copied from the environment (in place).

    OpenAI SDK: ``organization`` / ``project`` (``OPENAI_ORG_ID`` / ``OPENAI_PROJECT_ID``),
    ``admin_api_key`` (``OPENAI_ADMIN_KEY``) and the headers of ``OPENAI_CUSTOM_HEADERS``. Anthropic
    SDK: the headers of ``ANTHROPIC_CUSTOM_HEADERS``. Explicitly configured headers are kept (Orange's
    own ``provider.headers`` travel in the model settings anyway). Returns ``client``.
    """
    if _is_instance(client, "openai", "AsyncOpenAI"):
        client.organization = None
        client.project = None
        client.admin_api_key = None
        _drop_env_headers(client, _OPENAI_HEADERS_ENV)
        if hasattr(client, "_ambient_authorizations"):
            client._ambient_authorizations = frozenset()
    elif _is_instance(client, "anthropic", "AsyncAnthropic"):
        _drop_env_headers(client, _ANTHROPIC_HEADERS_ENV)
    return client


def _is_instance(obj: Any, module: str, name: str) -> bool:
    try:
        cls = _load(module, name)
    except (ImportError, AttributeError):  # pragma: no cover - SDK extra not installed
        return False
    return isinstance(obj, cls)


def _build(ref: ModelRef, provider: ResolvedProvider) -> Model:
    protocol = ApiProtocol(provider.protocol)
    settings = _settings(provider)
    if protocol is ApiProtocol.OPENAI_CHAT:
        sdk_provider = openai_sdk_provider(provider)
        native = _native(provider)
        if native in _CHAT_MODEL_CLASSES:
            model_cls = _load(*_CHAT_MODEL_CLASSES[native])
        else:
            from pydantic_ai.models.openai import OpenAIChatModel as model_cls
        return model_cls(ref.model, provider=sdk_provider, settings=settings)
    if protocol is ApiProtocol.OPENAI_RESPONSES:
        from pydantic_ai.models.openai import OpenAIResponsesModel

        return OpenAIResponsesModel(ref.model, provider=openai_sdk_provider(provider), settings=settings)
    if protocol is ApiProtocol.ANTHROPIC_MESSAGES:
        from pydantic_ai.models.anthropic import AnthropicModel

        return AnthropicModel(ref.model, provider=anthropic_sdk_provider(provider), settings=settings)
    if protocol is ApiProtocol.GEMINI:
        from pydantic_ai.models.google import GoogleModel

        return GoogleModel(ref.model, provider=gemini_provider(provider), settings=settings)
    raise ModelUnavailable(f"unsupported protocol {provider.protocol!r}")  # pragma: no cover - enum is closed


def build_model(ref: ModelRef, provider: ResolvedProvider) -> Model:
    """Build an (uncached) pydantic-ai model; configuration problems raise :class:`ModelUnavailable`."""
    if ref.provider != provider.id:
        log.debug("model %s resolved through provider %s", ref.ref, provider.id)
    try:
        return _build(ref, provider)
    except ModelUnavailable:
        raise
    except (UserError, ImportError, ValueError, TypeError) as exc:
        raise ModelUnavailable(
            f"cannot set up model {ref.ref}: {redact(str(exc))[:300]}",
            details={"model": ref.ref, "provider": provider.id, "reason": type(exc).__name__},
        ) from exc


def build_probe_model(ref: ModelRef, provider: ResolvedProvider) -> Model:
    """Same structured path as a role, with no implicit SDK HTTP retries for the diagnostic."""
    model = build_model(ref, provider)
    client = getattr(model, "client", None)
    if client is not None and hasattr(client, "max_retries"):
        client.max_retries = 0
    return model


class ModelCache:
    """Thread-safe LRU of built models keyed by ``(ref, provider fingerprint)``."""

    def __init__(self, factory: ModelFactory = build_model, *, max_size: int = 64) -> None:
        self._factory = factory
        self._max_size = max_size
        self._items: OrderedDict[tuple[str, str], Model] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, ref: ModelRef, provider: ResolvedProvider) -> Model:
        key = (ref.ref, provider_fingerprint(provider))
        with self._lock:
            model = self._items.get(key)
            if model is not None:
                self._items.move_to_end(key)
                return model
        model = self._factory(ref, provider)  # outside the lock: building may be slow
        with self._lock:
            existing = self._items.get(key)
            if existing is not None:
                return existing
            self._items[key] = model
            while len(self._items) > self._max_size:
                self._items.popitem(last=False)
        return model

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)
