"""Model providers (plan §5.9): list / add / set key / self-hosted flag / test connection.

A model server the user runs (vLLM, Ollama, LM Studio on a lab or cloud machine) is a provider with
its own ``base_url`` and ``self_hosted: true``; only then does ``[privacy] local_models_only`` accept
it when the address is not this computer, and the status says ``locality: own_server`` with the
``server_host`` ("your server <host>"). Servers that are not exposed are best reached through an SSH
tunnel (``ssh -N -L 8000:localhost:8000 user@gpu-box`` → ``http://127.0.0.1:8000/v1``).

API keys are written to the secret store only (OS keyring), never to config files, responses or logs;
responses only say ``key_present``. ``PUT /providers/{id}/key`` also works for built-in presets that
are not configured yet (the preset is added with its defaults first).

Connection tests require a bounded JSON model list, saved for configured providers. A missing
version segment can trigger one more probe within the 10 s deadline. Supplying a model instead
runs one short, potentially billable structured call outside any workspace.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Body, Query, Response
from orange_core.budget import price_result, price_usage
from orange_core.config import AppConfig, ModelPrice
from orange_core.errors import OrangeError
from orange_core.i18n import error_message
from orange_core.models import ModelCatalog, ProviderNotFound, referencing_roles
from orange_core.runtime_api import AgentCall, ApiProtocol, CallAttribution, ModelRef, ResolvedProvider, Usage
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from orange_server.provider_models import MAX_BODY, ModelList, cache_path, model_ids
from orange_server.routes import StateDep, items
from orange_server.settings import is_loopback_host
from orange_server.state import AppState

router = APIRouter(tags=["providers"])
log = logging.getLogger(__name__)

TEST_TIMEOUT_S = 10.0
#: Reasoning models think before they answer; with less room they fail a test they would pass in use.
PROBE_OUTPUT_TOKENS = 2048
USER_AGENT = "orange-server/0.1 (connection test)"

_VERSION = re.compile(r"(?:^|/)v\d+[a-z0-9.-]*(?:/|$)", re.I)

_DEFAULT_BASES = {
    ApiProtocol.OPENAI_CHAT: "https://api.openai.com/v1",
    ApiProtocol.OPENAI_RESPONSES: "https://api.openai.com/v1",
    ApiProtocol.ANTHROPIC_MESSAGES: "https://api.anthropic.com",
    ApiProtocol.GEMINI: "https://generativelanguage.googleapis.com/v1beta",
}


class EditProviderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str | None = Field(default=None, max_length=200)
    kind: Literal["openai-compatible", "anthropic-compatible", "gemini", "local"] | None = None
    base_url: str | None = Field(default=None, max_length=2_000)
    region: Literal["cn", "intl"] | None = None
    price_multiplier: float | None = Field(None, ge=0, le=1000, allow_inf_nan=False)
    model_prices: dict[str, ModelPrice] | None = None


class AddProviderRequest(EditProviderRequest):
    id: str = Field(min_length=1, max_length=64)
    preset: str | None = Field(default=None, max_length=64)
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
            price_multiplier=body.price_multiplier,
            model_prices=body.model_prices,
        )
    )
    return _status(state, body.id)


@router.patch("/providers/{provider_id}")
def edit_provider(state: StateDep, provider_id: str, body: EditProviderRequest) -> dict[str, Any]:
    """Edit configured providers. Null resets optional fields.

    The ``model_prices`` map replaces the set of priced models (``null`` clears all). For a model
    already present in ``model_prices``, omitting ``cache_read``, ``cache_write`` or ``currency``
    keeps the stored value; pass ``null`` for ``cache_read`` / ``cache_write`` to clear it, or omit
    the model id to clear its entire price entry.
    """
    resolver = state.provider_resolver
    patch = body.model_dump(exclude_unset=True)
    state.edit_app_config(lambda _: resolver.edit_provider(provider_id, **patch))
    return _status(state, provider_id)


def _configured(state: AppState, provider_id: str) -> AppConfig:
    app = state.app_config
    if provider_id not in app.providers:
        raise ProviderNotFound("unknown provider", details={"provider": provider_id})
    return app


@router.get("/providers/{provider_id}/usage")
def provider_usage(state: StateDep, provider_id: str, workspace: str | None = None) -> dict[str, list[str]]:
    """Explicit role, panel and fallback references at each scope, before removal."""
    app = _configured(state, provider_id)
    project: list[str] = []
    if workspace:
        ow = state.workspaces.get(workspace)
        ow.check_config_file()
        project = referencing_roles(ow.workspace.config, provider_id)
    return {"app": referencing_roles(app, provider_id), "project": project}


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
    cache_path(state.settings.home, provider_id).unlink(missing_ok=True)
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
            if resolved.preset is None:
                # Relay list endpoints may expect the Bearer header the Anthropic SDK uses.
                headers["Authorization"] = f"Bearer {resolved.api_key}"
    elif resolved.protocol is ApiProtocol.GEMINI:
        url = _join(base, "models") if _VERSION.search(urlsplit(base).path) else _join(base, "v1beta/models")
        if resolved.api_key:
            headers["x-goog-api-key"] = resolved.api_key
    else:
        url = _join(base, "models")
        if resolved.api_key:
            headers["Authorization"] = f"Bearer {resolved.api_key}"
    return url, headers


def _read_ids(response: httpx.Response, deadline: float) -> list[str] | None:
    size = response.headers.get("content-length", "")
    if size.isdecimal() and int(size) > MAX_BODY:
        return None
    body = bytearray()
    for chunk in response.iter_bytes():
        if time.perf_counter() > deadline:
            raise httpx.ReadTimeout("probe deadline")
        if len(body) + len(chunk) > MAX_BODY:
            return None
        body.extend(chunk)
    try:
        return model_ids(json.loads(body))
    except (ValueError, RecursionError):
        return None


def _probe_once(
    url: str, headers: dict[str, str], *, timeout: float, model_list: bool,
) -> tuple[int | None, str | None, list[str] | None]:
    deadline = time.perf_counter() + timeout
    try:
        local = is_loopback_host(httpx.URL(url).host or "")
        with httpx.Client(timeout=timeout, follow_redirects=False, trust_env=not local) as client:
            with client.stream("GET", url, headers={"Accept-Encoding": "identity", **headers}) as response:
                status = response.status_code
                if response.is_success:
                    if not model_list:
                        return status, None, None
                    ids = _read_ids(response, deadline)
                    return status, "connection.not_an_api" if ids is None else None, ids
    except httpx.TimeoutException:
        return None, "connection.timeout", None
    except (httpx.HTTPError, httpx.InvalidURL, ValueError):
        return None, "connection.unreachable", None
    code = {
        401: "connection.auth_failed", 403: "connection.auth_failed",
        429: "connection.rate_limited", 404: "connection.not_found",
    }.get(status, "connection.http_error")
    return status, code, None


def run_probe(
    url: str, headers: dict[str, str], *, timeout: float = TEST_TIMEOUT_S,
    model_list: bool = True, collected: list[str] | None = None,
) -> dict[str, Any]:
    """Validate the endpoint. A working alternate path is a suggestion, never a silent change."""
    started = time.perf_counter()
    status, code, ids = _probe_once(url, headers, timeout=timeout, model_list=model_list)
    result: dict[str, Any] = {}
    if ids is not None:
        result["model_count"] = len(ids)
        if collected is not None:
            collected.extend(ids)
    if model_list and code in ("connection.not_found", "connection.not_an_api"):
        base = url.removesuffix("/models")
        remaining = timeout - (time.perf_counter() - started)
        if remaining > 0 and not _VERSION.search(urlsplit(base).path):
            _, alternate_error, _ = _probe_once(
                base + "/v1/models", headers, timeout=remaining, model_list=True
            )
            if alternate_error is None:
                code = "connection.base_url_needs_version"
                result["suggested_base_url"] = base + "/v1"
    if status is not None:
        result["status"] = status
    return {
        **result, "ok": code is None, "code": code,
        "message": error_message(code, **result) if code else None,
        "latency_ms": round((time.perf_counter() - started) * 1000) if status is not None else None,
    }


def _discover(state: AppState, resolved: ResolvedProvider) -> tuple[dict[str, Any], ModelList | None]:
    ids: list[str] = []
    result = run_probe(*probe_request(resolved), collected=ids)
    result["provider"] = resolved.id
    entry = None
    if result["ok"] and resolved.id in state.app_config.providers:
        if resolved.protocol is ApiProtocol.GEMINI:  # listed as "models/<id>", called and priced as "<id>"
            ids = list(dict.fromkeys(mid.removeprefix("models/") for mid in ids))
        # Treat even the ids as untrusted: do not persist credentials reflected by an endpoint.
        if key := resolved.api_key:
            ids = [mid for mid in ids if mid != key and (len(key) < 8 or key not in mid)]
            result["model_count"] = len(ids)
        entry = ModelList.save(state.settings.home, resolved.id, resolved.base_url, ids)
    return result, entry


@router.get("/providers/{provider_id}/models")
def provider_models(state: StateDep, provider_id: str, refresh: bool = False) -> dict[str, Any]:
    """Read cached ids without network access, or refresh them explicitly using the stored key."""
    app = _configured(state, provider_id)
    resolver = state.provider_resolver
    if refresh:
        result, entry = _discover(state, resolver.resolve(provider_id))
        if not result["ok"]:
            error = OrangeError(result["message"], details=result)
            error.code = result["code"]
            error.http_status = 502
            raise error
    else:
        base = resolver.status(provider_id).base_url
        entry = ModelList.read(state.settings.home, provider_id, base)
    prices = {mid: mp.model_dump(mode="json") for mid, mp in app.providers[provider_id].model_prices.items()}
    if entry is None:
        return {"items": [], "fetched_at": None, "stale": True, "model_prices": prices}
    return entry.render(provider_id, ModelCatalog.load(app_config=app), model_prices=prices)


class TestProviderRequest(BaseModel):
    model: str | None = Field(None, min_length=1, max_length=200)


class _ProbeAnswer(BaseModel):
    ok: Literal[True]


def _probe_failure(exc: OrangeError, params: dict[str, Any]) -> str:
    """Why the service refused the test request, in terms the user can act on (``params`` gets the HTTP
    status). ``runtime.model_unavailable`` alone would say that no model is configured."""
    errors = exc.details.get("errors")
    if not errors:
        return exc.code
    kind, status = errors[0].get("type"), errors[0].get("status_code")
    if kind == "ModelQuotaExceededError" or status == 402:
        return "connection.no_credit"
    if status is None:
        answered = kind in ("ModelInvalidResponseError", "ModelEmptyResponseError")
        return "connection.http_error" if answered else "connection.unreachable"
    params["status"] = status
    known = {401: "connection.auth_failed", 403: "connection.auth_failed", 429: "connection.rate_limited"}
    return known.get(status, "connection.model_refused")


async def _test_model(state: AppState, ref: ModelRef) -> dict[str, Any]:
    """A deliberate paid diagnostic, independent of workspaces, demo runtimes and job tools."""
    from orange_runtime.models import build_probe_model
    from orange_runtime.runtime import PydanticAIRuntime

    catalog = ModelCatalog.load(app_config=state.app_config)
    runtime = PydanticAIRuntime(state.provider_resolver, model_factory=build_probe_model, output_retries=0)
    call = AgentCall(
        role="provider_test", model=ref, attribution=CallAttribution(role="provider_test"),
        prompt_ref="provider_test@1", instructions="Return the structured result.",
        user_prompt="Set ok to true.", output_type=_ProbeAnswer,
        max_requests=1, max_output_tokens=PROBE_OUTPUT_TOKENS, timeout_s=60,
    )
    started = time.perf_counter()
    code = None
    cost = None
    usage_missing = False
    params: dict[str, Any] = {"provider": ref.provider}
    try:
        async with asyncio.timeout(60):
            result = await runtime.run(call)
            cost, _ = price_result(result, catalog)
            usage_missing = result.usage.estimated
            result.require_output()
    except OrangeError as exc:
        code = _probe_failure(exc, params)
        if "usage" in exc.details:
            usage = Usage.model_validate(exc.details["usage"])
            cost, _ = price_usage(ref, usage, catalog)
            usage_missing = usage.estimated
    except TimeoutError:
        code = "connection.timeout"
    except Exception:
        # SDK exceptions and provider response bodies can contain authentication data.
        code = "runtime.failure"
    return {
        "provider": ref.provider, "ok": code is None, "code": code,
        "message": error_message(code, **params) if code else None,
        "latency_ms": round((time.perf_counter() - started) * 1000), "cost_usd": cost,
        "usage_estimated": usage_missing,
        **({"status": params["status"]} if "status" in params else {}),
    }


@router.post("/providers/{provider_id}/test")
async def test_provider(
    state: StateDep, provider_id: str, body: TestProviderRequest | None = None,
) -> dict[str, Any]:
    """Test model discovery, or make one short structured model call when a model id is provided."""
    try:
        resolved = await run_in_threadpool(state.provider_resolver.resolve, provider_id)
    except OrangeError as exc:
        return {
            "provider": provider_id, "ok": False, "code": exc.code,
            "message": error_message(exc.code, **exc.details), "latency_ms": None,
            **({"cost_usd": None} if body and body.model else {}),
        }
    if body and body.model:
        return await _test_model(state, ModelRef(provider=provider_id, model=body.model))
    result, _ = await run_in_threadpool(_discover, state, resolved)
    return result
