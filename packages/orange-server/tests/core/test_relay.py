"""Real Orange structured calls against an offline OpenAI-compatible relay."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import httpx2
import pytest
from orange_core.budget import MeteredRuntime, RequestMeter
from orange_core.errors import BudgetExceeded, PriceUnknown
from orange_core.runtime_api import AgentCall, CallAttribution, ModelRef
from orange_runtime.runtime import PydanticAIRuntime
from orange_server.provider_models import MAX_BODY, cache_path, model_ids
from orange_server.routes.providers import PROBE_OUTPUT_TOKENS, run_probe
from pydantic import BaseModel

ALIAS = "claude-sonnet-4-5"
KEYS = {"alpha": "fake-alpha-only-12345", "bravo": "fake-bravo-only-45678"}


class Relay:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.base = "http://127.0.0.1:18765"

    def answer(self, path: str, auth: str, raw: bytes) -> tuple[int, bytes]:
        body = json.loads(raw) if raw else {}
        self.calls.append((path, auth, body))
        pid = path.split("/")[1]
        if auth != "Bearer " + KEYS[pid]:
            return 401, json.dumps({"error": {"message": auth}}).encode()
        if path == f"/{pid}/v1/models":
            ids = [ALIAS, "foo-1", "gpt-5.5", "bge-m3", "bge-reranker-v2", "embed-large"]
            return 200, json.dumps({"data": [{"id": mid} for mid in ids]}).encode()
        if path != f"/{pid}/v1/chat/completions":
            return 200, b"<html>Relay dashboard</html>"
        model = body["model"]
        args = '{"ok":true}' if model != "bad-output" else '{"answer":42}'
        tool = {"name": "final_result", "arguments": args}
        return 200, json.dumps({
            "id": "chatcmpl-fake", "object": "chat.completion", "created": 123, "model": model,
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {
                "role": "assistant", "content": None,
                "tool_calls": [{"id": "c1", "type": "function", "function": tool}],
            }}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 100, "total_tokens": 1100},
        }).encode()

    def add(self, api: Any, pid: str, *, version: bool = True) -> dict[str, Any]:
        response = api.post("/api/providers", {
            "id": pid, "kind": "openai-compatible", "api_key": KEYS[pid],
            "base_url": f"{self.base}/{pid}" + ("/v1" if version else ""), "price_multiplier": 0.5,
        })
        assert response.status_code == 201, response.text
        return response.json()


@pytest.fixture
def relay(monkeypatch: pytest.MonkeyPatch) -> Iterator[Relay]:
    service = Relay()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            data = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            status, payload = service.answer(self.path, self.headers.get("Authorization", ""), data)
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_POST = do_GET

    try:
        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    except PermissionError:
        # Restricted builders forbid bind(2). Keep the real SDK, validation and wire payloads.
        def respond(request: Any, lib: Any) -> Any:
            assert request.url.host == "127.0.0.1"
            status, payload = service.answer(request.url.path, request.headers["authorization"], request.content)
            return lib.Response(status, content=payload, headers={"Content-Type": "application/json"})

        async def send(self: Any, request: Any) -> Any:
            await request.aread()
            return respond(request, httpx2)

        monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: respond(req, httpx))
        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", send)
        yield service
        return
    service.base = f"http://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield service
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


def test_relay_discovery_edit_usage_and_removal(
    relay: Relay, api: Any, state: Any, orange_home: Path, ws_id: str,
) -> None:
    info = relay.add(api, "alpha", version=False)
    assert info["custom"] and info["locality"] == "remote" and info["price_multiplier"] == 0.5
    path = "/api/providers/alpha"
    file = cache_path(orange_home, "alpha")
    bad = api.post(path + "/test").json()
    assert bad["ok"] is False and bad["code"] == "connection.base_url_needs_version"
    base = bad["suggested_base_url"]
    assert base == relay.base + "/alpha/v1" and not file.exists()
    assert len(relay.calls) == 2
    edited = api.patch(path, {"base_url": base + "/chat/completions/", "label": "A"}).json()
    assert edited["base_url"] == base and edited["price_multiplier"] == 0.5
    good = api.post(path + "/test", {}).json()
    assert good["ok"] and good["model_count"] == 6
    assert set(json.loads(file.read_text())) == {"base_url", "ids", "fetched_at"}
    assert KEYS["alpha"] not in file.read_text()
    cached = api.get(path + "/models").json()
    assert len(relay.calls) == 3 and cached["fetched_at"] and not cached["stale"]
    first, unknown, _, bge, rerank, embed = cached["items"]
    assert first["price"] == {
        "input": 1.5, "output": 7.5, "cache_read": 0.15, "cache_write": 1.875, "source": "reference",
    }
    assert first["id"] == f"alpha:{ALIAS}" and first["family"] == "claude"
    assert unknown["price"]["input"] is None and unknown["price"]["source"] == "unknown"
    assert bge["type"] == embed["type"] == "embedding" and rerank["type"] == "reranking"
    picker = api.get("/api/models?provider=alpha").json()
    assert picker["total"] == 6 and picker["items"][0]["price_source"] == "reference"
    assert picker["items"][0]["cost"]["output"] == 7.5
    assert len(relay.calls) == 3
    assert api.get(path + "/models?refresh=true").json()["items"] == cached["items"]
    assert len(relay.calls) == 4
    api.put("/api/models/routing", {"scope": "app", "roles": {"writer": "alpha:foo-1"}})
    api.put("/api/models/routing", {
        "scope": "project", "workspace": ws_id, "fallbacks": {"explorer": ["alpha:gpt-5.5"]},
    })
    assert api.get(path + "/usage?workspace=" + ws_id).json() == {"app": ["writer"], "project": ["explorer"]}
    api.patch(path, {"base_url": relay.base + "/alpha/v4", "price_multiplier": None})
    assert api.get(path + "/models").json() == {"items": [], "fetched_at": None, "stale": True, "model_prices": {}}
    assert not api.get("/api/models?provider=alpha").json()["items"]
    assert api.post(path + "/test").json()["code"] == "connection.not_an_api"
    assert len(relay.calls) == 5
    api.put(path + "/key", {"api_key": "fake-wrong-key"})
    failure = api.post(path + "/test")
    assert failure.json()["code"] == "connection.auth_failed" and "fake-wrong-key" not in failure.text
    assert api.delete(path).status_code == 204
    assert not file.exists() and not state.secrets.has("alpha")
    assert api.patch(path, {"label": "gone"}).status_code == 404


def test_provider_models_returns_model_prices_with_and_without_cache(relay: Relay, api: Any) -> None:
    """GET /providers/{id}/models carries the provider's model_prices map (matching GET /providers)
    both before and after model discovery, and reflects updates right away."""
    relay.add(api, "alpha")
    path = "/api/providers/alpha"
    api.patch(
        path,
        {
            "model_prices": {
                "foo-1": {"input": 7.2, "output": 14.4, "cache_read": 1.8, "currency": "CNY"},
            }
        },
    )
    listed = {p["id"]: p for p in api.get("/api/providers").json()["items"]}
    expected_prices = listed["alpha"]["model_prices"]
    assert expected_prices["foo-1"]["input"] == 7.2 and expected_prices["foo-1"]["currency"] == "CNY"

    # Without a cached model list
    uncached = api.get(path + "/models").json()
    assert uncached["items"] == [] and uncached["fetched_at"] is None and uncached["stale"] is True
    assert uncached["model_prices"] == expected_prices

    # With a cached model list
    assert api.post(path + "/test", {}).json()["ok"]
    cached = api.get(path + "/models").json()
    assert cached["items"] and cached["model_prices"] == expected_prices

    # After updating a price
    r = api.patch(
        path,
        {"model_prices": {"foo-1": {"input": 9.0, "output": 18.0, "cache_read": None, "currency": "USD"}}},
    )
    assert r.status_code == 200, r.text
    updated = api.get(path + "/models").json()
    assert updated["model_prices"]["foo-1"]["input"] == 9.0
    assert updated["model_prices"]["foo-1"]["currency"] == "USD"


def test_structured_model_probe_without_workspace(relay: Relay, api: Any) -> None:
    relay.add(api, "alpha")
    path = "/api/providers/alpha/test"
    result = api.post(path, {"model": ALIAS}).json()
    assert result["ok"], result
    assert result["cost_usd"] == pytest.approx(0.00225)
    [(url, _, body)] = relay.calls
    assert url == "/alpha/v1/chat/completions" and body["model"] == ALIAS
    assert [item["function"]["name"] for item in body["tools"]] == ["final_result"]
    assert body.get("max_tokens", body.get("max_completion_tokens")) == PROBE_OUTPUT_TOKENS
    assert api.post(path, {"model": "foo-1"}).json()["cost_usd"] is None
    assert api.post(path, {"model": "bad-output"}).json()["ok"] is False
    api.put("/api/providers/alpha/key", {"api_key": "fake-wrong-key"})
    error = api.post(path, {"model": ALIAS})
    assert error.json()["code"] == "connection.auth_failed" and "fake-wrong-key" not in error.text
    assert len(relay.calls) == 4


class Answer(BaseModel):
    ok: bool


def call(pid: str, model: str = ALIAS) -> AgentCall[Answer]:
    return AgentCall(
        role="explorer", attribution=CallAttribution(role="explorer"), instructions="Answer.",
        prompt_ref="test@1", user_prompt="OK?", output_type=Answer, model=ModelRef(provider=pid, model=model),
    )


async def test_two_relays_and_project_limit(relay: Relay, api: Any, state: Any, workspace: Any) -> None:
    for pid in KEYS:
        relay.add(api, pid)
    meter = MeteredRuntime(PydanticAIRuntime(state.provider_resolver), workspace, app_config=state.app_config)
    workspace.config.budget.project_limit = 0.03
    results = await asyncio.gather(*(meter.run(call(pid)) for pid in KEYS))
    assert all(r.require_output().ok for r in results)
    assert len(relay.calls) == 2
    for path, auth, body in relay.calls:
        assert auth == "Bearer " + KEYS[path.split("/")[1]]
        assert body["model"] == ALIAS
    charges = meter.budget.charges()
    assert len(charges) == 2 and all(row.estimated for row in charges)
    assert all(row.cost_usd == pytest.approx(0.00225) for row in charges)
    assert {row.model for row in charges} == {f"{pid}:{ALIAS}" for pid in KEYS}
    with pytest.raises(BudgetExceeded):
        await meter.run(call("alpha"))
    assert len(relay.calls) == 2


async def test_unknown_and_fallback_refused_before_spend(relay: Relay, api: Any, state: Any, workspace: Any) -> None:
    relay.add(api, "alpha")
    runtime = PydanticAIRuntime(state.provider_resolver)
    meter = MeteredRuntime(runtime, workspace, app_config=state.app_config)
    missing = call("alpha", "foo-1")
    fallback = call("alpha")
    fallback.fallback_models = [missing.model]
    for request in [missing, fallback]:
        with pytest.raises(PriceUnknown) as exc:
            await meter.run(request)
        assert exc.value.code == "budget.price_unknown" and exc.value.details["provider"] == "alpha"
        assert "orange provider price alpha foo-1" in exc.value.details["command"]
    chat = RequestMeter(workspace, attribution=CallAttribution(role="orchestrator"), prompt_ref=None,
                        app_config=state.app_config)
    with pytest.raises(PriceUnknown):
        chat.check(fallback.model, missing.model)
    assert not relay.calls and not meter.budget.charges()
    prices = {"foo-1": {"input": 0, "output": 0}}
    path = "/api/providers/alpha"
    assert api.patch(path, {"model_prices": prices}).json()["model_prices"]["foo-1"]["currency"] == "USD"
    meter = MeteredRuntime(runtime, workspace, app_config=state.app_config)
    await meter.run(missing)
    assert len(relay.calls) == 1 and meter.budget.charges()[0].cost_usd == 0
    assert api.patch(path, {"model_prices": None}).json()["model_prices"] == {}


def test_bounded_model_list_and_redirect(monkeypatch: pytest.MonkeyPatch) -> None:
    assert model_ids({"models": ["", " ", 1, "x"*201, "a\nb", {"name": "m"}, "m"]}) == ["m"]
    ids = model_ids({"data": [str(i) for i in range(5100)]})
    assert ids and len(ids) == 5000
    responses = [
        httpx.Response(302, headers={"Location": "https://other.invalid"}),
        httpx.Response(200, content=b'{"data":[]}' + b" " * MAX_BODY),
        httpx.Response(200, json={"error": "bad key"}),
        httpx.Response(200, json={"models": []}),
    ]
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda self, req: responses.pop(0))
    codes = [run_probe("https://relay.invalid/v1beta/models", {})["code"] for _ in range(4)]
    assert codes == ["connection.http_error", "connection.not_an_api", "connection.not_an_api", None]


def test_404_suggests_v1_but_never_retries_versioned_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    paths = []

    def send(self: Any, request: httpx.Request) -> httpx.Response:
        paths.append(request.url.path)
        if request.url.path == "/api/v1/models":
            return httpx.Response(200, json={"models": []})
        return httpx.Response(404)

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    hint = run_probe("https://relay.invalid/api/models", {})
    assert hint["suggested_base_url"] == "https://relay.invalid/api/v1" and not hint["ok"]
    assert run_probe("https://relay.invalid/v4/models", {})["code"] == "connection.not_found"
    assert paths == ["/api/models", "/api/v1/models", "/v4/models"]


def test_refresh_failure_preserves_cached_ids_and_prices_are_live(
    relay: Relay, api: Any, orange_home: Path,
) -> None:
    path = "/api/providers/alpha"
    price = {"input": 7.2, "output": 14.4, "currency": "CNY"}
    response = api.post("/api/providers", {
        "id": "alpha", "base_url": relay.base + "/alpha/v1", "kind": "openai-compatible",
        "model_prices": {"foo-1": price}, "price_multiplier": 0.2, "api_key": KEYS["alpha"],
    })
    assert response.status_code == 201
    data = api.get(path + "/models?refresh=true").json()
    assert data["items"][1]["price"]["input"] == pytest.approx(1)
    assert data["items"][1]["price"]["source"] == "user"
    file = cache_path(orange_home, "alpha")
    file.write_text(json.dumps({**json.loads(file.read_text()), "fetched_at": "2001-01-01T00:00:00Z"}))
    assert api.patch(path, {"model_prices": {}, "price_multiplier": 0}).status_code == 200
    assert api.patch(path, {"price_multiplier": -1}).status_code == 422
    assert api.patch(path, {"model_prices": {"foo-1": {"input": 1}}}).status_code == 422
    assert api.patch(path, {"kind": None}).status_code == 422
    assert api.patch(path, {"base_url": None}).json()["error"]["code"] == "models.base_url_missing"
    api.put(path + "/key", {"api_key": "fake-wrong-key"})
    failed = api.get(path + "/models?refresh=true")
    assert failed.status_code == 502 and failed.json()["error"]["code"] == "connection.auth_failed"
    assert "fake-wrong-key" not in failed.text
    stale = api.get(path + "/models?refresh=false").json()
    assert stale["stale"] and stale["items"][1]["price"]["input"] == 0
    assert len(relay.calls) == 2


def test_anthropic_sdk_appends_version_once_and_never_follows_redirects(
    api: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = "https://relay.invalid/anthropic"
    seen = []

    async def send(self: Any, request: Any) -> Any:
        body = json.loads(await request.aread())
        authenticated = request.headers.get("authorization") == "Bearer " + KEYS["alpha"]
        seen.append((request.url.path, authenticated, body["max_tokens"]))
        if body["model"] == "redirect":
            return httpx2.Response(307, headers={"Location": "https://other.invalid/redirect"})
        return httpx2.Response(200, json={
            "id": "msg_fake", "type": "message", "role": "assistant", "model": body["model"],
            "content": [{"type": "tool_use", "id": "tool_1", "name": "final_result", "input": {"ok": True}}],
            "stop_reason": "tool_use", "usage": {"input_tokens": 1000, "output_tokens": 100},
        })

    def models(self: Any, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == base + "/v1/models"
        assert request.headers["authorization"] == "Bearer " + KEYS["alpha"]
        return httpx.Response(200, json={"data": [{"id": "claude-opus-5-5"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", models)
    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", send)
    added = api.post("/api/providers", {
        "id": "alpha", "kind": "anthropic-compatible", "api_key": KEYS["alpha"],
        "base_url": base + "/v1/messages/", "price_multiplier": 0.5,
    })
    assert added.json()["base_url"] == base
    path = "/api/providers/alpha/test"
    assert api.post(path, {}).json()["model_count"] == 1
    result = api.post(path, {"model": "claude-opus-5-5"}).json()
    assert result["ok"] and result["cost_usd"] == pytest.approx(0.003), (result, seen)
    assert not api.post(path, {"model": "redirect"}).json()["ok"]
    assert seen == [("/anthropic/v1/messages", True, PROBE_OUTPUT_TOKENS)] * 2


def test_model_test_names_the_reason(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    async def send(self: Any, request: Any) -> Any:
        status = json.loads(await request.aread())["model"]
        body = {"error": {"message": f"no channel, key {KEYS['alpha']}", "code": "refused"}}
        return httpx2.Response(int(status), json=body)

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", send)
    api.post("/api/providers", {
        "id": "alpha", "kind": "openai-compatible", "api_key": KEYS["alpha"], "base_url": "https://relay.invalid/v1",
    })
    for status, code in {
        "503": "connection.model_refused", "404": "connection.model_refused", "429": "connection.rate_limited",
        "402": "connection.no_credit", "403": "connection.auth_failed",
    }.items():
        response = api.post("/api/providers/alpha/test", {"model": status})
        result = response.json()
        assert (result["ok"], result["code"]) == (False, code) and result["message"]
        assert KEYS["alpha"] not in response.text
        if code == "connection.model_refused":
            assert result["status"] == int(status) and status in result["message"]

    async def redirect(self: Any, request: Any) -> Any:
        return httpx2.Response(307, headers={"Location": "https://other.invalid"})

    async def broken(self: Any, request: Any) -> Any:
        raise httpx2.ConnectError("refused")

    for handler in (redirect, broken):
        monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", handler)
        result = api.post("/api/providers/alpha/test", {"model": "x"}).json()
        assert not result["ok"] and result["code"] in ("connection.unreachable", "connection.model_refused"), result


@pytest.mark.parametrize("usage", [None, {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}])
def test_model_test_shows_a_cost_without_token_counts(relay: Relay, api: Any, usage: Any) -> None:
    answer = relay.answer

    def without_usage(path: str, auth: str, raw: bytes) -> tuple[int, bytes]:
        status, payload = answer(path, auth, raw)
        body = json.loads(payload)
        body.pop("usage")
        return status, json.dumps({**body, **({"usage": usage} if usage else {})}).encode()

    relay.answer = without_usage  # type: ignore[method-assign]
    relay.add(api, "alpha")
    result = api.post("/api/providers/alpha/test", {"model": ALIAS}).json()
    assert result["ok"] and result["usage_estimated"] and result["cost_usd"] > 0


def test_anthropic_relays_get_the_key_in_both_headers(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    seen = []

    async def send(self: Any, request: Any) -> Any:
        await request.aread()
        seen.append((request.url.host, request.headers.get("authorization"), request.headers.get("x-api-key")))
        return httpx2.Response(401, json={"type": "error", "error": {"type": "x", "message": "x"}})

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", send)
    key = KEYS["alpha"]
    api.post("/api/providers", {
        "id": "alpha", "kind": "anthropic-compatible", "api_key": key, "base_url": "https://relay.invalid",
    })
    api.post("/api/providers", {"id": "anthropic", "api_key": key})
    for pid in ("alpha", "anthropic"):
        api.post(f"/api/providers/{pid}/test", {"model": "claude-opus-5-5"})
    assert seen == [("relay.invalid", "Bearer " + key, key), ("api.anthropic.com", "Bearer " + key, None)]


def test_gemini_relay_lists_callable_ids(api: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    urls = []

    def models(self: Any, request: httpx.Request) -> httpx.Response:
        urls.append(str(request.url))
        return httpx.Response(200, json={"models": [{"name": "models/gemini-2.5-pro"}, {"name": "gemini-2.5-pro"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", models)
    api.post("/api/providers", {
        "id": "alpha", "kind": "gemini", "api_key": KEYS["alpha"], "base_url": "https://relay.invalid/g/v1beta/",
    })
    [item] = api.get("/api/providers/alpha/models?refresh=true").json()["items"]
    assert urls == ["https://relay.invalid/g/v1beta/models"]
    assert item["model"] == "gemini-2.5-pro" and item["price"]["source"] == "reference"


def test_ids_the_forms_refuse_have_a_cache_file_inside_the_cache(orange_home: Path) -> None:
    folder = cache_path(orange_home, "alpha").parent
    for pid in ("MixedCase", "../../config", "a/b"):
        path = cache_path(orange_home, pid)
        assert path.parent == folder and path.name.startswith("sha256-")


def test_models_with_an_entered_price_can_be_picked(api: Any) -> None:
    price = {"input": 1, "output": 2}
    api.post("/api/providers", {
        "id": "alpha", "kind": "openai-compatible", "api_key": KEYS["alpha"], "base_url": "https://relay.invalid/v1",
        "model_prices": {"glm-9-unlisted": price},
    })
    api.post("/api/providers", {"id": "dashscope", "api_key": KEYS["alpha"], "model_prices": {"glm-9-new": price}})
    for ref in ("alpha:glm-9-unlisted", "dashscope:glm-9-new"):
        items = api.get("/api/models?provider=" + ref.split(":")[0]).json()["items"]
        [item] = [m for m in items if m["id"] == ref]
        assert item["price_source"] == "user" and item["cost"]["output"] == 2 and item["family"] == "glm"


def test_routing_omits_unknown_warning_for_cached_relay_and_priced_models(
    api: Any, monkeypatch: pytest.MonkeyPatch,
) -> None:
    def models(self: Any, request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://relay.invalid/v1/models"
        return httpx.Response(200, json={"data": [{"id": "glm-5.4"}]})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", models)
    price = {"input": 1, "output": 2}
    assert (
        api.post(
            "/api/providers",
            {
                "id": "alpha",
                "kind": "openai-compatible",
                "api_key": KEYS["alpha"],
                "base_url": "https://relay.invalid/v1",
                "model_prices": {"priced-only": price},
            },
        ).status_code
        == 201
    )
    assert api.post("/api/providers/alpha/test", {}).json()["ok"]
    assert (
        api.post(
            "/api/providers",
            {"id": "dashscope", "api_key": KEYS["alpha"], "model_prices": {"qwen-brand-new": price}},
        ).status_code
        == 201
    )

    routing = api.put(
        "/api/models/routing",
        {
            "scope": "app",
            "roles": {
                "explorer": "alpha:glm-5.4",
                "writer": "alpha:priced-only",
                "reviewer": "alpha:typo-model",
                "outliner": "dashscope:qwen-brand-new",
                "typesetter": "dashscope:qwen-typo",
            },
        },
    ).json()

    for payload in (routing, api.get("/api/models/routing").json()):
        by_role = {r["role"]: [w["code"] for w in r["warnings"]] for r in payload["roles"]}
        assert "models.pin.unknown" not in by_role["explorer"]
        assert "models.pin.unknown" not in by_role["writer"]
        assert "models.pin.unknown" in by_role["reviewer"]
        assert "models.pin.unknown" not in by_role["outliner"]
        assert "models.pin.unknown" in by_role["typesetter"]


def test_patch_model_prices_cache_read_validation_and_preservation(api: Any) -> None:
    created = api.post(
        "/api/providers",
        {
            "id": "alpha",
            "kind": "openai-compatible",
            "api_key": KEYS["alpha"],
            "base_url": "https://relay.invalid/v1",
            "model_prices": {
                "foo-1": {
                    "input": 10,
                    "output": 20,
                    "cache_read": 2,
                    "cache_write": 12.5,
                    "currency": "CNY",
                },
            },
        },
    )
    assert created.status_code == 201, created.text
    path = "/api/providers/alpha"

    # cache_read above input is rejected.
    bad = api.patch(path, {"model_prices": {"foo-1": {"input": 2, "output": 8, "cache_read": 3}}})
    assert bad.status_code == 422

    # Updating only input/output keeps stored cache_read, cache_write and currency.
    kept = api.patch(path, {"model_prices": {"foo-1": {"input": 8, "output": 16}}})
    assert kept.status_code == 200, kept.text
    assert kept.json()["model_prices"]["foo-1"] == {
        "input": 8.0,
        "output": 16.0,
        "cache_read": 2.0,
        "cache_write": 12.5,
        "currency": "CNY",
    }

    # Lowering input below the stored cache_read without updating cache_read is rejected.
    too_low = api.patch(path, {"model_prices": {"foo-1": {"input": 1, "output": 4}}})
    assert too_low.status_code == 422

    # Explicit null clears cache_read while keeping cache_write.
    cleared_cr = api.patch(path, {"model_prices": {"foo-1": {"input": 8, "output": 16, "cache_read": None}}})
    assert cleared_cr.status_code == 200, cleared_cr.text
    assert cleared_cr.json()["model_prices"]["foo-1"]["cache_read"] is None
    assert cleared_cr.json()["model_prices"]["foo-1"]["cache_write"] == 12.5

    # Clearing removes everything.
    cleared = api.patch(path, {"model_prices": {}})
    assert cleared.status_code == 200 and cleared.json()["model_prices"] == {}
