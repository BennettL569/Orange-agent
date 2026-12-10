"""Model providers (plan §5.9): list / add / set key / self-hosted flag / test connection.

A model server the user runs (vLLM, Ollama, LM Studio on a lab or cloud machine) is a provider with
its own ``base_url`` and ``self_hosted: true``; only then does ``[privacy] local_models_only`` accept
it when the address is not this computer, and the status says ``locality: own_server`` with the
``server_host`` ("your server <host>"). Servers that are not exposed are best reached through an SSH
tunnel (``ssh -N -L 8000:localhost:8000 user@gpu-box`` → ``http://127.0.0.1:8000/v1``).

API keys are written to the secret store only (OS keyring), never to config files, responses or logs;
responses only say ``key_present``. ``PUT /providers/{id}/key`` also works for built-in presets that
are not configured yet (the preset is added with its defaults first).

Connection test: one lightweight authenticated request with a 10 s timeout — ``GET <base>/models``
(OpenAI-compatible and local), ``GET <base>/v1/models`` (Anthropic) or ``GET <base>/models``
(Gemini). The result is ``{ok, latency_ms, message, code, status}``; ``code`` is a message key suffix
(``errors.<code>``).
"""

from __future__ import annotations

import logging
import time
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Body, Query, Response
from orange_core.config import AppConfig
from orange_core.errors import OrangeError
from orange_core.runtime_api import ApiProtocol, ResolvedProvider
from pydantic import BaseModel, Field

from orange_server.routes import StateDep, items
from orange_server.settings import is_loopback_host
from orange_server.state import AppState

router = APIRouter(tags=["providers"])
log = logging.getLogger(__name__)

TEST_TIMEOUT_S = 10.0
USER_AGENT = "orange-server/0.1 (connection test)"

_DEFAULT_BASES = {
    ApiProtocol.OPENAI_CHAT: "https://api.openai.com/v1",
    ApiProtocol.OPENAI_RESPONSES: "https://api.openai.com/v1",
    ApiProtocol.ANTHROPIC_MESSAGES: "https://api.anthropic.com",
    ApiProtocol.GEMINI: "https://generativelanguage.googleapis.com/v1beta",
}


class AddProviderRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    label: str | None = Field(default=None, max_length=200)
    kind: Literal["openai-compatible", "anthropic-compatible", "gemini", "local"] | None = None
    preset: str | None = Field(default=None, max_length=64)
    base_url: str | None = Field(default=None, max_length=2_000)
    region: Literal["cn", "intl"] | None = None
    api_key: str | None = Field(default=None, max_length=8_192, repr=False)
    enabled: bool = True
    replace: bool = False
    self_hosted: bool = Field(
        default=False,
        description="I run this model server myself (lab or cloud machine): local_models_only accepts it",
    )


class SetKeyRequest(BaseModel):
    api_key: str = Field(min_length=1, max_length=8_192, repr=False)


class EnableRequest(BaseModel):
    enabled: bool


class ZeroRetentionRequest(BaseModel):
    zero_data_retention: bool = Field(
        description="My account with this provider has a zero-data-retention agreement: zdr_only accepts it"
    )


class SelfHostedRequest(BaseModel):
    self_hosted: bool


def provider_json(status: Any) -> dict[str, Any]:
    """Web ``ProviderInfo`` of a :class:`~orange_core.models.ProviderStatus` (never a key)."""
    return status.model_dump(mode="json")  # key_source names the backend ("env", "keyring"), not the key


def _status(state: AppState, provider_id: str) -> dict[str, Any]:
    return provider_json(state.provider_resolver.status(provider_id))


@router.get("/providers")
def list_providers(
    state: StateDep,
    configured: Annotated[bool, Query(description="Only providers configured in config.toml")] = False,
) -> dict[str, Any]:
    """Configured providers first, then (unless ``configured=true``) the built-in presets."""
    statuses = state.provider_resolver.list_providers(include_presets=not configured)
    return items([provider_json(s) for s in statuses])


@router.post("/providers", status_code=201)
def add_provider(state: StateDep, body: Annotated[AddProviderRequest, Body()]) -> dict[str, Any]:
    """Add ``[providers.<id>]`` (409 ``models.provider_exists`` unless ``replace``)."""
    resolver = state.provider_resolver
    preset = body.preset or (body.id if body.id in resolver.presets else None)
    state.edit_app_config(
        lambda _current: resolver.add_provider(
            body.id,
            preset=preset,
            kind=body.kind,
            base_url=body.base_url or None,
            region=body.region,
            api_key=body.api_key or None,
            label=body.label,
            enabled=body.enabled,
            replace=body.replace,
            self_hosted=body.self_hosted,
        )
    )
    return _status(state, body.id)


@router.put("/providers/{provider_id}/key")
def set_provider_key(
    state: StateDep, provider_id: str, body: Annotated[SetKeyRequest, Body()]
) -> dict[str, Any]:
    """Store (or replace) the provider's API key in the keyring; also for unconfigured presets."""
    resolver = state.provider_resolver

    def edit(current: AppConfig) -> AppConfig:
        if provider_id not in current.providers and provider_id in resolver.presets:
            return resolver.add_provider(provider_id, preset=provider_id, api_key=body.api_key)
        return resolver.set_api_key(provider_id, body.api_key)

    state.edit_app_config(edit)
    return _status(state, provider_id)


@router.put("/providers/{provider_id}/enabled")
def set_provider_enabled(
    state: StateDep, provider_id: str, body: Annotated[EnableRequest, Body()]
) -> dict[str, Any]:
    resolver = state.provider_resolver
    state.edit_app_config(lambda _current: resolver.set_enabled(provider_id, body.enabled))
    return _status(state, provider_id)


@router.put("/providers/{provider_id}/zero_data_retention")
def set_provider_zero_data_retention(
    state: StateDep, provider_id: str, body: Annotated[ZeroRetentionRequest, Body()]
) -> dict[str, Any]:
    """Set or clear "my account with this provider has a zero-data-retention agreement" (404 for a
    provider that is not configured). ``[privacy] zdr_only`` then accepts it (plan §5.18)."""
    resolver = state.provider_resolver
    state.edit_app_config(lambda _current: resolver.set_zero_data_retention(provider_id, body.zero_data_retention))
    return _status(state, provider_id)


@router.put("/providers/{provider_id}/self_hosted")
def set_provider_self_hosted(
    state: StateDep, provider_id: str, body: Annotated[SelfHostedRequest, Body()]
) -> dict[str, Any]:
    """Set or clear "I run this model server myself" (422 ``models.self_hosted_invalid`` when the
    provider has no own ``base_url``, is Gemini or points to a cloud vendor)."""
    resolver = state.provider_resolver
    state.edit_app_config(lambda _current: resolver.set_self_hosted(provider_id, body.self_hosted))
    return _status(state, provider_id)


@router.delete("/providers/{provider_id}", status_code=204, response_class=Response)
def remove_provider(state: StateDep, provider_id: str) -> Response:
    """Remove ``[providers.<id>]`` and its key (unless another provider shares the key id)."""
    resolver = state.provider_resolver
    state.edit_app_config(lambda _current: resolver.remove_provider(provider_id))
    return Response(status_code=204)


# --- connection test --------------------------------------------------------------------------
def _join(base: str, path: str) -> str:
    return base.rstrip("/") + "/" + path.lstrip("/")


def probe_request(resolved: ResolvedProvider) -> tuple[str, dict[str, str]]:
    """``(url, headers)`` of the lightweight request that checks a provider's endpoint and key."""
    base = resolved.base_url or _DEFAULT_BASES.get(resolved.protocol, "")
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **resolved.headers}
    if resolved.protocol is ApiProtocol.ANTHROPIC_MESSAGES:
        url = _join(base, "models") if base.rstrip("/").endswith("/v1") else _join(base, "v1/models")
        headers["anthropic-version"] = "2023-06-01"
        if resolved.api_key:
            headers["x-api-key"] = resolved.api_key
    elif resolved.protocol is ApiProtocol.GEMINI:
        url = _join(base, "models")
        if resolved.api_key:
            headers["x-goog-api-key"] = resolved.api_key
    else:
        url = _join(base, "models")
        if resolved.api_key:
            headers["Authorization"] = f"Bearer {resolved.api_key}"
    return url, headers


def run_probe(url: str, headers: dict[str, str], *, timeout: float = TEST_TIMEOUT_S) -> dict[str, Any]:
    """Perform one GET and classify the outcome (no secrets in the result)."""
    started = time.perf_counter()
    # environment proxies are for remote endpoints; a local one (Ollama, LM Studio …) is never proxied
    local = is_loopback_host(httpx.URL(url).host or "")
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=not local) as client:
            response = client.get(url, headers=headers)
    except httpx.TimeoutException:
        return {
            "ok": False,
            "code": "connection.timeout",
            "message": "The endpoint did not answer in time.",
            "latency_ms": None,
        }
    except httpx.HTTPError as exc:
        log.info("connection test to %s failed: %s", httpx.URL(url).host, type(exc).__name__)
        return {
            "ok": False,
            "code": "connection.unreachable",
            "message": "The endpoint could not be reached.",
            "latency_ms": None,
        }
    latency = round((time.perf_counter() - started) * 1000)
    status = response.status_code
    if 200 <= status < 300:
        return {"ok": True, "code": None, "message": None, "latency_ms": latency, "status": status}
    if status in (401, 403):
        code, message = "connection.auth_failed", "The endpoint rejected the API key."
    elif status == 429:
        code, message = (
            "connection.rate_limited",
            "The endpoint is rate limiting requests; the key may still be valid.",
        )
    elif status == 404:
        code, message = (
            "connection.not_found",
            "The endpoint was reached but the test URL does not exist; check the base URL.",
        )
    else:
        code, message = "connection.http_error", f"The endpoint answered with HTTP {status}."
    return {"ok": False, "code": code, "message": message, "latency_ms": latency, "status": status}


@router.post("/providers/{provider_id}/test")
def test_provider(state: StateDep, provider_id: str) -> dict[str, Any]:
    """Check that the provider is reachable with the stored key (10 s timeout)."""
    try:
        resolved = state.provider_resolver.resolve(provider_id)
    except OrangeError as exc:
        return {"ok": False, "code": exc.code, "message": exc.message, "latency_ms": None}
    url, headers = probe_request(resolved)
    if not url:
        return {
            "ok": False,
            "code": "models.base_url_missing",
            "message": "No base URL is configured.",
            "latency_ms": None,
        }
    result = run_probe(url, headers)
    result["provider"] = provider_id
    return result
