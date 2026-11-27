"""orange_runtime.models: protocol/native -> pydantic-ai model, explicit credentials, fingerprinted cache."""

from __future__ import annotations

import socket
import threading
from typing import Any

import httpx
import httpx2
import pytest
from orange_core.runtime_api import ApiProtocol, ModelRef, ModelUnavailable, ResolvedProvider
from orange_core.secrets import redact
from orange_runtime.models import (
    GEMINI_DEFAULT_URL,
    NATIVE_OPENAI_PROVIDERS,
    NO_KEY_PLACEHOLDER,
    ModelCache,
    build_model,
    provider_fingerprint,
    require_api_key,
)
from pydantic_ai.direct import model_request
from pydantic_ai.messages import ModelRequest
from pydantic_ai.models.anthropic import AnthropicModel
from pydantic_ai.models.google import GoogleModel
from pydantic_ai.models.ollama import OllamaModel
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIResponsesModel
from pydantic_ai.models.openrouter import OpenRouterModel
from pydantic_ai.models.zai import ZaiModel

KEY = "sk-orange-test-key-0123456789"

#: Every variable a provider SDK would fall back to. They are set to sentinels to prove they are ignored.
ENV_SENTINELS = {
    "OPENAI_API_KEY": "sk-env-openai-sentinel",
    "OPENAI_BASE_URL": "http://env-openai.invalid/v1",
    "ANTHROPIC_API_KEY": "sk-ant-env-sentinel",
    "ANTHROPIC_AUTH_TOKEN": "env-auth-token-sentinel",
    "ANTHROPIC_BASE_URL": "http://env-anthropic.invalid",
    "GOOGLE_API_KEY": "AIza-env-sentinel",
    "GEMINI_API_KEY": "AIza-env-sentinel-2",
    "DEEPSEEK_API_KEY": "sk-env-deepseek-sentinel",
    "MOONSHOTAI_API_KEY": "sk-env-moonshot-sentinel",
    "MOONSHOTAI_BASE_URL": "http://env-moonshot.invalid/v1",
    "ALIBABA_API_KEY": "sk-env-alibaba-sentinel",
    "DASHSCOPE_API_KEY": "sk-env-dashscope-sentinel",
    "ZAI_API_KEY": "env-zai-sentinel",
    "OPENROUTER_API_KEY": "sk-or-env-sentinel",
    "OLLAMA_API_KEY": "env-ollama-sentinel",
    "OLLAMA_BASE_URL": "http://env-ollama.invalid/v1",
    # Non-key request data the SDKs copy from the environment (must not reach Orange endpoints either).
    "GOOGLE_GEMINI_BASE_URL": "http://env-gemini.invalid/",
    "OPENAI_ORG_ID": "org-env-sentinel",
    "OPENAI_PROJECT_ID": "proj-env-sentinel",
    "OPENAI_ADMIN_KEY": "sk-admin-env-sentinel",
    "OPENAI_CUSTOM_HEADERS": "X-Env-Openai: openai-env-sentinel",
    "ANTHROPIC_CUSTOM_HEADERS": "X-Env-Gateway: gw-env-sentinel\nAuthorization: Bearer gw-env-sentinel",
}


@pytest.fixture(autouse=True)
def _env_sentinels(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in ENV_SENTINELS.items():
        monkeypatch.setenv(name, value)


class _NoNetwork(AssertionError):
    pass


@pytest.fixture(autouse=True)
def _no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Building models is offline; the wire tests below answer requests in-process."""

    def refuse(*args: Any, **kwargs: Any) -> Any:
        raise _NoNetwork(f"network access attempted: {args!r}")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)
    monkeypatch.setattr(socket, "create_connection", refuse)


def provider(**kwargs: Any) -> ResolvedProvider:
    data: dict[str, Any] = {
        "id": kwargs.get("native") or "custom",
        "protocol": ApiProtocol.OPENAI_CHAT,
        "api_key": KEY,
    }
    data.update(kwargs)
    return ResolvedProvider(**data)


def _no_env_value(*values: Any) -> None:
    for value in values:
        text = str(value)
        assert "sentinel" not in text and ".invalid" not in text, text


def _sent_headers(client: Any) -> dict[str, str]:
    """The client-level headers an SDK would send (``Omit`` markers dropped)."""
    return {k: v for k, v in client.default_headers.items() if isinstance(v, str)}


def _no_env_headers(client: Any) -> None:
    headers = _sent_headers(client)
    assert not [k for k in headers if k.lower().startswith("x-env-")], headers
    assert not {"openai-organization", "openai-project"} & {k.lower() for k in headers}, headers
    _no_env_value(*headers.values())


OPENAI_CHAT_CASES = [
    ("openai", None, OpenAIChatModel, "https://api.openai.com/v1/", "openai"),
    ("deepseek", None, OpenAIChatModel, "https://api.deepseek.com", "deepseek"),
    ("moonshotai", None, OpenAIChatModel, "https://api.moonshot.ai/v1/", "moonshotai"),
    (
        "moonshotai",
        "https://api.moonshot.cn/v1",
        OpenAIChatModel,
        "https://api.moonshot.cn/v1/",
        "moonshotai",
    ),
    ("alibaba", None, OpenAIChatModel, "https://dashscope-intl.aliyuncs.com/compatible-mode/v1/", "alibaba"),
    (
        "alibaba",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        OpenAIChatModel,
        "https://dashscope.aliyuncs.com/compatible-mode/v1/",
        "alibaba",
    ),
    ("zai", None, ZaiModel, "https://api.z.ai/api/paas/v4/", "zai"),
    ("openrouter", None, OpenRouterModel, "https://openrouter.ai/api/v1/", "openrouter"),
    ("ollama", None, OllamaModel, "http://127.0.0.1:11434/v1/", "ollama"),
    (None, "http://127.0.0.1:8000/v1", OpenAIChatModel, "http://127.0.0.1:8000/v1/", "custom"),
]


@pytest.mark.parametrize(("native", "base_url", "model_cls", "expected_url", "system"), OPENAI_CHAT_CASES)
def test_openai_chat_models(
    native: str | None, base_url: str | None, model_cls: type, expected_url: str, system: str
) -> None:
    name = "openai/gpt-4o" if native == "openrouter" else "some-model"
    p = provider(native=native, base_url=base_url)
    model = build_model(ModelRef(provider=p.id, model=name), p)
    assert type(model) is model_cls
    assert model.model_name == name
    assert model.system == system
    assert model.client.api_key == KEY  # type: ignore[attr-defined]
    assert str(model.client.base_url) == expected_url  # type: ignore[attr-defined]
    _no_env_value(model.client.api_key, model.client.base_url)  # type: ignore[attr-defined]
    client = model.client  # type: ignore[attr-defined]
    assert (client.organization, client.project, client.admin_api_key) == (None, None, None)
    _no_env_headers(client)


def test_every_native_openai_provider_is_covered() -> None:
    assert {c[0] for c in OPENAI_CHAT_CASES if c[0]} == set(NATIVE_OPENAI_PROVIDERS)


def test_openai_responses_model() -> None:
    p = provider(native="openai", protocol=ApiProtocol.OPENAI_RESPONSES)
    model = build_model(ModelRef(provider="openai", model="gpt-5.2"), p)
    assert type(model) is OpenAIResponsesModel
    assert model.client.api_key == KEY  # type: ignore[attr-defined]
    assert str(model.client.base_url) == "https://api.openai.com/v1/"  # type: ignore[attr-defined]
    _no_env_headers(model.client)  # type: ignore[attr-defined]


def test_openai_responses_on_a_compatible_gateway() -> None:
    p = provider(protocol=ApiProtocol.OPENAI_RESPONSES, base_url="https://gw.example/v1", preset="gateway")
    model = build_model(ModelRef(provider="custom", model="m"), p)
    assert type(model) is OpenAIResponsesModel
    assert model.system == "gateway"
    assert str(model.client.base_url) == "https://gw.example/v1/"  # type: ignore[attr-defined]
    _no_env_headers(model.client)  # type: ignore[attr-defined]


@pytest.mark.parametrize("base_url", [None, "https://proxy.example"])
def test_anthropic_model(base_url: str | None) -> None:
    p = provider(native="anthropic", protocol=ApiProtocol.ANTHROPIC_MESSAGES, base_url=base_url)
    model = build_model(ModelRef(provider="anthropic", model="claude-sonnet-4-5"), p)
    assert type(model) is AnthropicModel
    client = model.client  # type: ignore[attr-defined]
    assert client.api_key == KEY
    assert client.auth_token is None  # ANTHROPIC_AUTH_TOKEN ignored
    assert str(client.base_url).rstrip("/") == (base_url or "https://api.anthropic.com")
    _no_env_headers(client)  # ANTHROPIC_CUSTOM_HEADERS dropped
    assert _sent_headers(client)["Authorization"] == f"Bearer {KEY}"  # not the env gateway token


@pytest.mark.parametrize(
    ("base_url", "expected"), [(None, GEMINI_DEFAULT_URL), ("https://gemini-proxy.example/", None)]
)
def test_gemini_model(base_url: str | None, expected: str | None) -> None:
    p = provider(native="google", protocol=ApiProtocol.GEMINI, base_url=base_url)
    model = build_model(ModelRef(provider="google", model="gemini-2.5-pro"), p)
    assert type(model) is GoogleModel
    api_client = model.client._api_client  # type: ignore[attr-defined]
    assert api_client.api_key == KEY
    used = api_client._http_options.base_url
    _no_env_value(used)  # never GOOGLE_GEMINI_BASE_URL
    assert used == (expected or base_url)


# --- what actually goes over the wire (respx; the environment is full of sentinels) ---------------------

OPENAI_REPLY = {
    "id": "c1",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "ok"}, "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
}
ANTHROPIC_REPLY = {
    "id": "msg_1",
    "type": "message",
    "role": "assistant",
    "model": "m",
    "content": [{"type": "text", "text": "ok"}],
    "stop_reason": "end_turn",
    "stop_sequence": None,
    "usage": {"input_tokens": 1, "output_tokens": 1},
}
GEMINI_REPLY = {
    "candidates": [
        {"content": {"role": "model", "parts": [{"text": "ok"}]}, "finishReason": "STOP", "index": 0}
    ],
    "usageMetadata": {"promptTokenCount": 1, "candidatesTokenCount": 1, "totalTokenCount": 2},
}

WIRE_CASES = [
    (provider(native="deepseek"), OPENAI_REPLY, "api.deepseek.com", {"authorization": f"Bearer {KEY}"}),
    (
        provider(native=None, base_url="https://vllm.lab.example/v1"),
        OPENAI_REPLY,
        "vllm.lab.example",
        {"authorization": f"Bearer {KEY}"},
    ),
    (
        provider(protocol=ApiProtocol.ANTHROPIC_MESSAGES, base_url="https://api.minimax.example/anthropic"),
        ANTHROPIC_REPLY,
        "api.minimax.example",
        {"authorization": f"Bearer {KEY}"},
    ),
    (
        provider(native="google", protocol=ApiProtocol.GEMINI),
        GEMINI_REPLY,
        "generativelanguage.googleapis.com",
        {"x-goog-api-key": KEY},
    ),
]


@pytest.mark.parametrize(
    ("p", "reply", "host", "auth"), WIRE_CASES, ids=["deepseek", "compatible", "anthropic", "gemini"]
)
async def test_requests_carry_only_orange_credentials(
    monkeypatch: pytest.MonkeyPatch,
    p: ResolvedProvider,
    reply: dict[str, Any],
    host: str,
    auth: dict[str, str],
) -> None:
    # The SDKs send through httpx2 (google-genai may use httpx): answer in-process at the client level.
    seen: list[Any] = []

    async def send_httpx2(self: Any, request: httpx2.Request, **kwargs: Any) -> httpx2.Response:
        seen.append(request)
        return httpx2.Response(200, json=reply, request=request)

    async def send_httpx(self: Any, request: httpx.Request, **kwargs: Any) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=reply, request=request)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send_httpx2)
    monkeypatch.setattr(httpx.AsyncClient, "send", send_httpx)
    model = build_model(ModelRef(provider=p.id, model="m"), p)
    await model_request(model, [ModelRequest.user_text_prompt("hi")])
    assert len(seen) == 1
    request = seen[0]
    assert request.url.host == host
    for name, value in auth.items():
        assert request.headers[name] == value
    lowered = {k.lower() for k in request.headers}
    assert not {"openai-organization", "openai-project", "x-env-openai", "x-env-gateway"} & lowered
    _no_env_value(str(request.url), *request.headers.values())


def test_headers_travel_in_model_settings() -> None:
    p = provider(native="deepseek", headers={"X-Org": "lab"})
    model = build_model(ModelRef(provider="deepseek", model="deepseek-chat"), p)
    assert model.settings == {"extra_headers": {"X-Org": "lab"}}
    assert build_model(ModelRef(provider="deepseek", model="x"), provider(native="deepseek")).settings is None


# --- keys ---------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("kwargs", "keyless_ok"),
    [
        ({"native": "ollama"}, True),
        ({"native": None, "base_url": "http://127.0.0.1:8000/v1"}, True),
        ({"native": "openai", "base_url": "http://127.0.0.1:8000/v1"}, True),
        ({"native": "openai"}, False),
        ({"native": "deepseek"}, False),
        ({"native": "anthropic", "protocol": ApiProtocol.ANTHROPIC_MESSAGES}, False),
        ({"native": "google", "protocol": ApiProtocol.GEMINI}, False),
    ],
)
def test_missing_keys(kwargs: dict[str, Any], keyless_ok: bool) -> None:
    p = provider(api_key=None, **kwargs)
    ref = ModelRef(provider=p.id, model="m")
    if keyless_ok:
        assert require_api_key(p) == NO_KEY_PLACEHOLDER
        model = build_model(ref, p)
        assert model.client.api_key == NO_KEY_PLACEHOLDER  # type: ignore[attr-defined]
    else:
        with pytest.raises(ModelUnavailable) as info:
            build_model(ref, p)
        assert info.value.details["reason"] == "missing_key"


def test_compatible_endpoint_needs_a_base_url() -> None:
    with pytest.raises(ModelUnavailable) as info:
        build_model(ModelRef(provider="custom", model="m"), provider(native=None))
    assert info.value.details["reason"] == "missing_base_url"


def test_unknown_native_falls_back_to_compatible(caplog: pytest.LogCaptureFixture) -> None:
    p = provider(native="somecloud", base_url="https://somecloud.example/v1")
    model = build_model(ModelRef(provider="somecloud", model="m"), p)
    assert type(model) is OpenAIChatModel
    assert str(model.client.base_url) == "https://somecloud.example/v1/"  # type: ignore[attr-defined]
    assert "somecloud" in caplog.text


def test_framework_configuration_errors_become_model_unavailable() -> None:
    with pytest.raises(ModelUnavailable) as info:
        build_model(ModelRef(provider="openrouter", model="no-vendor-prefix"), provider(native="openrouter"))
    assert "openrouter:no-vendor-prefix" in info.value.message


def test_used_keys_are_registered_for_redaction() -> None:
    p = provider(native="deepseek", api_key="plainkey-without-pattern-777")
    build_model(ModelRef(provider="deepseek", model="deepseek-chat"), p)
    assert "plainkey-without-pattern-777" not in redact("sent plainkey-without-pattern-777 upstream")


# --- fingerprint and cache --------------------------------------------------------------------------


def test_fingerprint_is_stable_and_sensitive() -> None:
    base = provider(native="deepseek")
    assert provider_fingerprint(base) == provider_fingerprint(base.model_copy())
    variants = [
        base.model_copy(update={"api_key": "other-key-123456"}),
        base.model_copy(update={"base_url": "https://x.example"}),
        base.model_copy(update={"headers": {"a": "b"}}),
        base.model_copy(update={"native": "openai"}),
        base.model_copy(update={"protocol": ApiProtocol.OPENAI_RESPONSES}),
        base.model_copy(update={"preset": "p"}),
    ]
    prints = {provider_fingerprint(v) for v in variants}
    assert len(prints) == len(variants) and provider_fingerprint(base) not in prints
    assert KEY not in provider_fingerprint(base)


def test_cache_reuses_and_evicts() -> None:
    built: list[str] = []

    def factory(ref: ModelRef, p: ResolvedProvider) -> Any:
        built.append(ref.ref)
        return object()

    cache = ModelCache(factory, max_size=2)  # type: ignore[arg-type]
    p = provider(native="deepseek")
    a, b, c = (ModelRef(provider="deepseek", model=m) for m in "abc")
    first = cache.get(a, p)
    assert cache.get(a, p) is first
    cache.get(b, p)
    cache.get(a, p)  # a is now most recent
    cache.get(c, p)  # evicts b
    assert len(cache) == 2
    cache.get(b, p)
    assert built == ["deepseek:a", "deepseek:b", "deepseek:c", "deepseek:b"]
    cache.clear()
    assert len(cache) == 0


def test_cache_is_thread_safe() -> None:
    cache = ModelCache(lambda ref, p: object(), max_size=8)  # type: ignore[arg-type,return-value]
    p = provider(native="deepseek")
    ref = ModelRef(provider="deepseek", model="m")
    results: list[Any] = []

    def worker() -> None:
        for _ in range(50):
            results.append(cache.get(ref, p))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len({id(r) for r in results}) == 1
