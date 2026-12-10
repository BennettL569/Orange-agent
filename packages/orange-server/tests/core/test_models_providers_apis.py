"""Model catalog / routing, providers (keys only in the secret store) and non-model APIs."""

from __future__ import annotations

from typing import Any

import httpx
import respx
from orange_core.config import load_app_config

SECRET = "sk-test-0123456789abcdefSECRET"


def test_models_and_routing_app_scope(api: Any, state: Any, err: Any) -> None:
    added = api.post("/api/providers", {"id": "deepseek", "kind": "openai-compatible", "api_key": SECRET})
    assert added.status_code == 201, added.text
    models = api.get("/api/models").json()["items"]
    ids = {m["id"] for m in models}
    assert any(i.startswith("deepseek:") for i in ids)
    sample = next(m for m in models if m["provider"] == "deepseek")
    assert {"id", "provider", "name", "family", "protocol", "context_window"} <= set(sample)
    only = api.get("/api/models", params={"provider": "anthropic"}).json()["items"]
    assert only and all(m["provider"] == "anthropic" for m in only)

    model = sample["id"]
    put = api.put("/api/models/routing", {"scope": "app", "roles": {"explorer": model, "judge": None}})
    assert put.status_code == 200, put.text
    explorer = next(r for r in put.json()["roles"] if r["role"] == "explorer")
    assert explorer["model"] == model and explorer["source"] == "app" and explorer["app"] == model
    assert load_app_config().models.roles["explorer"] == model
    assert state.app_config.models.roles["explorer"] == model
    # clear it again
    cleared = api.put("/api/models/routing", {"scope": "app", "roles": {"explorer": None}}).json()
    assert next(r for r in cleared["roles"] if r["role"] == "explorer")["source"] == "unset"

    err(
        api.put("/api/models/routing", {"scope": "app", "roles": {"explorer": "no-colon"}}),
        422,
        "models.invalid_ref",
    )
    err(
        api.put("/api/models/routing", {"scope": "app", "roles": {"wizard": model}}),
        422,
        "models.role_unknown",
    )
    err(
        api.put("/api/models/routing", {"scope": "project", "roles": {"explorer": model}}),
        422,
        "validation_failed",
    )
    err(api.put("/api/models/routing", {"scope": "galaxy", "roles": {}}), 422, "validation_failed")


def test_routing_project_scope(api: Any, ws_id: str, ow: Any) -> None:
    put = api.put(
        "/api/models/routing",
        {
            "scope": "project",
            "workspace": ws_id,
            "roles": {"explorer": "ollama:qwen3:8b", "explorer.gap": "ollama:qwen3:14b"},
            "fallbacks": {"explorer": ["ollama:llama3:8b"]},
        },
    )
    assert put.status_code == 200, put.text
    assert ow.workspace.config.models.roles == {
        "explorer": "ollama:qwen3:8b",
        "explorer.gap": "ollama:qwen3:14b",
    }
    assert ow.workspace.config.models.fallbacks == {"explorer": ["ollama:llama3:8b"]}
    routing = api.get("/api/models/routing", params={"workspace": ws_id}).json()
    assert routing["workspace"] == ws_id
    explorer = next(r for r in routing["roles"] if r["role"] == "explorer")
    assert explorer["model"] == "ollama:qwen3:8b" and explorer["source"] == "project"
    assert explorer["project"] == "ollama:qwen3:8b" and explorer["app"] is None
    assert explorer["fallbacks"] == ["ollama:llama3:8b"] and explorer["fallback_source"] == "project"
    # without the workspace only the app level is reported
    app_only = api.get("/api/models/routing").json()
    assert next(r for r in app_only["roles"] if r["role"] == "explorer")["source"] == "unset"


def test_provider_keys_never_leave_the_server(api: Any, state: Any, err: Any) -> None:
    added = api.post(
        "/api/providers",
        {
            "id": "my-llm",
            "kind": "openai-compatible",
            "base_url": "https://llm.example.com/v1",
            "api_key": SECRET,
            "label": "Mine",
        },
    )
    assert added.status_code == 201, added.text
    info = added.json()
    assert info["key_present"] is True and info["configured"] is True and info["label"] == "Mine"
    assert SECRET not in added.text
    assert state.secrets.get("my-llm") == SECRET
    config_text = (state.settings.home / "config.toml").read_text(encoding="utf-8")
    assert SECRET not in config_text and "my-llm" in config_text
    listing = api.get("/api/providers")
    assert SECRET not in listing.text
    ids = [p["id"] for p in listing.json()["items"]]
    assert ids[0] == "my-llm" and "deepseek" in ids  # presets follow the configured providers
    assert [p["id"] for p in api.get("/api/providers", params={"configured": "true"}).json()["items"]] == [
        "my-llm"
    ]
    err(
        api.post(
            "/api/providers", {"id": "my-llm", "kind": "openai-compatible", "base_url": "https://x.example"}
        ),
        409,
        "models.provider_exists",
    )
    err(
        api.post(
            "/api/providers",
            {
                "id": "plain",
                "kind": "openai-compatible",
                "base_url": "http://public.example.com/v1",
                "api_key": SECRET,
            },
        ),
        422,
        "models.invalid_base_url",
    )
    err(
        api.post("/api/providers", {"id": "Bad Id", "kind": "local", "base_url": "http://127.0.0.1:1/v1"}),
        422,
        "models.invalid_provider_id",
    )


def test_set_key_for_preset_and_existing_provider(api: Any, state: Any, err: Any) -> None:
    preset = api.put("/api/providers/deepseek/key", {"api_key": SECRET})
    assert preset.status_code == 200, preset.text
    assert preset.json()["configured"] is True and preset.json()["key_present"] is True
    assert SECRET not in preset.text
    assert state.secrets.get("deepseek") == SECRET
    replaced = api.put("/api/providers/deepseek/key", {"api_key": SECRET + "2"})
    assert replaced.status_code == 200
    assert state.secrets.get("deepseek") == SECRET + "2"
    err(api.put("/api/providers/nonexistent/key", {"api_key": SECRET}), 404, "models.provider_not_found")
    err(api.put("/api/providers/deepseek/key", {"api_key": ""}), 422, "validation_failed")


def test_enable_and_remove_provider(api: Any, state: Any) -> None:
    api.post("/api/providers", {"id": "local1", "kind": "local", "base_url": "http://127.0.0.1:11434/v1"})
    disabled = api.put("/api/providers/local1/enabled", {"enabled": False}).json()
    assert disabled["enabled"] is False
    assert api.delete("/api/providers/local1").status_code == 204
    assert "local1" not in state.app_config.providers


def test_provider_request_limits_are_app_settings(api: Any, state: Any, err: Any) -> None:
    """``orange config set --app providers.<id>.max_concurrent N`` (plan §5.5): PATCH accepts the
    limits, the resolver and ``GET /providers`` report them, invalid values are refused."""
    api.post("/api/providers", {"id": "local1", "kind": "local", "base_url": "http://127.0.0.1:11434/v1"})
    listed = next(p for p in api.get("/api/providers").json()["items"] if p["id"] == "local1")
    assert (listed["max_concurrent"], listed["requests_per_minute"]) == (8, None)  # the default
    patched = api.patch(
        "/api/config", {"providers": {"local1": {"max_concurrent": 2, "requests_per_minute": 30}}}
    )
    assert patched.status_code == 200, patched.text
    assert load_app_config().providers["local1"].max_concurrent == 2
    resolved = state.provider_resolver.resolve("local1")
    assert (resolved.max_concurrent, resolved.requests_per_minute) == (2, 30)
    listed = next(p for p in api.get("/api/providers").json()["items"] if p["id"] == "local1")
    assert (listed["max_concurrent"], listed["requests_per_minute"]) == (2, 30)
    err(api.patch("/api/config", {"providers": {"local1": {"max_concurrent": 0}}}), 422, "config.invalid")


@respx.mock
def test_provider_connection_test(api: Any) -> None:
    api.post(
        "/api/providers",
        {
            "id": "my-llm",
            "kind": "openai-compatible",
            "base_url": "https://llm.example.com/v1",
            "api_key": SECRET,
        },
    )
    route = respx.get("https://llm.example.com/v1/models").mock(
        return_value=httpx.Response(200, json={"data": []})
    )
    ok = api.post("/api/providers/my-llm/test").json()
    assert ok["ok"] is True and isinstance(ok["latency_ms"], int)
    assert route.calls.last.request.headers["authorization"] == f"Bearer {SECRET}"
    route.mock(return_value=httpx.Response(401, json={"error": "bad key"}))
    bad = api.post("/api/providers/my-llm/test")
    assert bad.json() == {**bad.json(), "ok": False, "code": "connection.auth_failed", "status": 401}
    assert SECRET not in bad.text
    route.mock(side_effect=httpx.ConnectTimeout("slow"))
    assert api.post("/api/providers/my-llm/test").json()["code"] == "connection.timeout"
    route.mock(side_effect=httpx.ConnectError("refused"))
    assert api.post("/api/providers/my-llm/test").json()["code"] == "connection.unreachable"


@respx.mock
def test_anthropic_and_missing_key_tests(api: Any) -> None:
    api.put("/api/providers/anthropic/key", {"api_key": SECRET})
    route = respx.get("https://api.anthropic.com/v1/models").mock(
        return_value=httpx.Response(200, json={"data": []})
    )
    assert api.post("/api/providers/anthropic/test").json()["ok"] is True
    assert route.calls.last.request.headers["x-api-key"] == SECRET
    missing = api.post("/api/providers/openai/test").json()
    assert missing["ok"] is False and missing["code"] == "models.provider_not_configured"


def test_apis_list_and_save(api: Any, state: Any, err: Any) -> None:
    listed = {a["id"]: a for a in api.get("/api/apis").json()["items"]}
    assert {
        "openalex",
        "crossref",
        "arxiv",
        "dblp",
        "openreview",
        "europepmc",
        "semantic_scholar",
        "doi",
        "datacite",
        "opencitations",
        "unpaywall",
    } <= set(listed)
    assert listed["openalex"]["configured"] is False and listed["openalex"]["key_optional"] is True
    # every literature service: on (except the opt-in Semantic Scholar), idle, its pacing shown
    assert listed["europepmc"]["role"] == "source" and listed["datacite"]["role"] == "helper"
    assert listed["arxiv"]["enabled"] is True and listed["arxiv"]["ready"] is True
    assert listed["arxiv"]["usage_today"] == 0 and listed["arxiv"]["rate_limit"]["state"] == "idle"
    assert listed["arxiv"]["rate_limit"]["interval_s"] == 3.0
    s2 = listed["semantic_scholar"]
    assert s2["opt_in"] is True and s2["terms"] == "non_commercial"
    assert s2["enabled"] is False and s2["ready"] is False and s2["rate_limit"]["state"] == "off"
    assert listed["unpaywall"]["ready"] is False  # needs a contact e-mail
    assert listed["openalex"]["credits"] is None  # nothing used today
    saved = api.post(
        "/api/apis", {"id": "openalex", "kind": "openalex", "api_key": SECRET, "mailto": "me@uni.edu"}
    )
    assert saved.status_code == 200, saved.text
    body = saved.json()
    assert body["configured"] is True and body["key_present"] is True and body["mailto"] == "me@uni.edu"
    assert SECRET not in saved.text
    assert state.secrets.get(state.app_config.apis["openalex"].key_ref) == SECRET
    assert SECRET not in (state.settings.home / "config.toml").read_text(encoding="utf-8")
    # update without a key keeps the key
    again = api.post("/api/apis", {"id": "openalex", "mailto": "other@uni.edu"}).json()
    assert again["key_present"] is True and again["mailto"] == "other@uni.edu" and again["kind"] == "openalex"
    err(api.post("/api/apis", {"id": "crossref", "mailto": "not-an-email"}), 422, "validation_failed")
    err(api.post("/api/apis", {"id": "Bad Id"}), 422, "validation_failed")


@respx.mock
def test_api_connection_tests(api: Any, err: Any) -> None:
    api.post("/api/apis", {"id": "openalex", "api_key": SECRET, "mailto": "me@uni.edu"})
    route = respx.get(url__startswith="https://api.openalex.org/works").mock(
        return_value=httpx.Response(200, json={"results": []})
    )
    ok = api.post("/api/apis/openalex/test").json()
    assert ok["ok"] is True
    request = route.calls.last.request
    # the key in a header and the e-mail in the user agent: never in the URL (URLs end up in logs)
    assert request.headers["authorization"] == f"Bearer {SECRET}"
    assert request.headers["user-agent"].endswith("; mailto:me@uni.edu)")
    assert "api_key" not in request.url.params and "mailto" not in request.url.params
    assert SECRET not in str(request.url)
    respx.get(url__startswith="https://api.crossref.org/works").mock(return_value=httpx.Response(503))
    crossref = api.post("/api/apis/crossref/test").json()
    assert crossref["ok"] is False and crossref["code"] == "connection.http_error"
    err(api.post("/api/apis/zotero-x/test"), 404, "apis.not_found")
    # a test request counts as today's usage and sets the service's latest outcome
    listed = {a["id"]: a for a in api.get("/api/apis").json()["items"]}
    assert listed["openalex"]["usage_today"] == 1 and listed["openalex"]["rate_limit"]["state"] == "ok"
    assert listed["crossref"]["usage_today"] == 1
    assert listed["crossref"]["rate_limit"]["state"] == "unavailable"
    assert listed["crossref"]["rate_limit"]["last_error"] == "literature.source_unavailable"


@respx.mock
def test_api_tests_of_the_new_literature_services(api: Any) -> None:
    """Every literature service has a test request; none of them gets the contact e-mail."""
    api.post("/api/apis", {"id": "crossref", "mailto": "me@uni.edu"})
    routes = {
        "openreview": respx.get(url__startswith="https://api2.openreview.net/notes/search").mock(
            return_value=httpx.Response(200, json={"notes": [], "count": 0})
        ),
        "europepmc": respx.get(url__startswith="https://www.ebi.ac.uk/europepmc/webservices/rest/search").mock(
            return_value=httpx.Response(200, json={"hitCount": 0})
        ),
        "doi": respx.get(url__startswith="https://doi.org/ra/").mock(
            return_value=httpx.Response(200, json=[{"DOI": "10.1038/nature12373", "RA": "Crossref"}])
        ),
        "datacite": respx.get("https://api.datacite.org/heartbeat").mock(return_value=httpx.Response(200, text="OK")),
        "opencitations": respx.get(url__startswith="https://api.opencitations.net/meta/v1/metadata/").mock(
            return_value=httpx.Response(200, json=[])
        ),
        "arxiv": respx.get(url__startswith="https://export.arxiv.org/api/query").mock(
            return_value=httpx.Response(200, text="<feed/>")
        ),
        "dblp": respx.get(url__startswith="https://sparql.dblp.org/sparql").mock(
            return_value=httpx.Response(200, json={"boolean": True})
        ),
    }
    for kind, route in routes.items():
        result = api.post(f"/api/apis/{kind}/test").json()
        assert result["ok"] is True, (kind, result)
        assert "mailto" not in route.calls.last.request.headers["user-agent"], kind
    # Semantic Scholar can be tested before it is turned on (the user asks for the request)
    s2 = respx.get(url__startswith="https://api.semanticscholar.org/graph/v1/paper/search").mock(
        return_value=httpx.Response(429, json={"message": "Too Many Requests.", "code": "429"})
    )
    limited = api.post("/api/apis/semantic_scholar/test").json()
    assert limited["ok"] is False and limited["code"] == "connection.rate_limited" and s2.called
    listed = {a["id"]: a for a in api.get("/api/apis").json()["items"]}
    assert listed["semantic_scholar"]["rate_limit"]["state"] == "off"  # still off: not turned on
    assert listed["semantic_scholar"]["rate_limit"]["rate_limited_today"] == 1
    # turning it on (the switch on the settings page) creates an entry
    on = api.post("/api/apis", {"id": "semantic_scholar", "kind": "semantic_scholar", "enabled": True}).json()
    assert on["enabled"] is True and on["configured"] is True
    assert on["rate_limit"]["state"] == "rate_limited"
    off = api.post("/api/apis", {"id": "datacite", "kind": "datacite", "enabled": False}).json()
    assert off["enabled"] is False and off["rate_limit"]["state"] == "off"


def test_api_rows_show_backoff_and_openalex_credits(api: Any) -> None:

    from orange_core.literature.http import OpenAlexUsageStore
    from orange_core.literature.usage import LiteratureUsageStore

    usage = LiteratureUsageStore()
    usage.record("openreview", status=429, error="literature.rate_limited", retry_after=45)
    usage.record(
        "europepmc", status=200, headers={"ratelimit-policy": "20;w=60", "ratelimit-remaining": "7"}
    )
    OpenAlexUsageStore().record(
        {
            "x-ratelimit-limit": "100000",
            "x-ratelimit-remaining": "99960",
            "x-ratelimit-credits-used": "10",
        },
        account="anonymous",
    )
    usage.record("openalex", status=200)
    listed = {a["id"]: a for a in api.get("/api/apis").json()["items"]}
    openreview = listed["openreview"]["rate_limit"]
    assert openreview["state"] == "backing_off" and 0 < openreview["retry_after_s"] <= 45
    assert openreview["until"] is not None and openreview["rate_limited_today"] == 1
    europepmc = listed["europepmc"]["rate_limit"]
    assert (europepmc["remaining"], europepmc["limit"], europepmc["window_s"]) == (7, 20, 60.0)
    openalex = listed["openalex"]
    # requests and credits are different units: one keyword search is 1 request and 10 credits
    assert openalex["usage_today"] == 1 and openalex["daily_limit"] is None
    assert openalex["credits"] == {"used": 10, "remaining": 99960, "limit": 100000}


@respx.mock
def test_unpaywall_uses_the_contact_email_of_another_literature_api(api: Any, state: Any) -> None:
    """At run time Unpaywall gets the contact e-mail of a Crossref / OpenAlex entry when it has none of
    its own: the row, its readiness and its test request say the same."""
    listed = {a["id"]: a for a in api.get("/api/apis").json()["items"]}
    assert listed["unpaywall"]["ready"] is False and listed["unpaywall"]["mailto_effective"] is None
    assert api.post("/api/apis/unpaywall/test").json()["code"] == "apis.mailto_required"
    api.post("/api/apis", {"id": "crossref", "mailto": "me@uni.edu"})
    listed = {a["id"]: a for a in api.get("/api/apis").json()["items"]}
    unpaywall = listed["unpaywall"]
    assert unpaywall["ready"] is True and unpaywall["configured"] is False
    assert unpaywall["mailto"] is None and unpaywall["mailto_effective"] == "me@uni.edu"
    assert listed["crossref"]["mailto_effective"] == "me@uni.edu"
    assert listed["arxiv"]["mailto_effective"] is None  # the e-mail goes only to the services that use it
    route = respx.get(url__startswith="https://api.unpaywall.org/v2/").mock(
        return_value=httpx.Response(200, json={"doi": "10.1038/nature12373", "is_oa": True})
    )
    result = api.post("/api/apis/unpaywall/test").json()
    assert result["ok"] is True, result
    assert route.calls.last.request.url.params["email"] == "me@uni.edu"
    # Unpaywall's own e-mail comes first; a switched-off entry's e-mail is not used
    own = api.post("/api/apis", {"id": "unpaywall", "mailto": "own@uni.edu"}).json()
    assert own["mailto_effective"] == "own@uni.edu"
    api.post("/api/apis", {"id": "unpaywall", "mailto": ""})
    api.post("/api/apis", {"id": "crossref", "enabled": False})
    listed = {a["id"]: a for a in api.get("/api/apis").json()["items"]}
    assert listed["unpaywall"]["mailto_effective"] is None and listed["unpaywall"]["ready"] is False


def test_switching_a_known_api_on_by_its_kind_switches_the_existing_entry(api: Any, state: Any) -> None:
    """``orange api add s2 --kind semantic_scholar --key-stdin`` then ``orange api enable
    semantic_scholar`` (what the terms note says): the ``s2`` entry is turned on, no keyless second entry
    is created."""
    saved = api.post("/api/apis", {"id": "s2", "kind": "semantic_scholar", "api_key": SECRET}).json()
    assert saved["enabled"] is False and saved["key_present"] is True
    on = api.post("/api/apis", {"id": "semantic_scholar", "enabled": True}).json()
    assert on["id"] == "s2" and on["enabled"] is True and on["key_present"] is True
    assert on["terms"] == "non_commercial" and on["ready"] is True
    assert set(state.app_config.apis) == {"s2"} and state.app_config.apis["s2"].enabled is True
    off = api.post("/api/apis", {"id": "semantic_scholar", "enabled": False}).json()
    assert off["id"] == "s2" and off["enabled"] is False
    assert set(load_app_config(state.settings.home / "config.toml").apis) == {"s2"}
    # more than the switch, or no entry of that kind: [apis.<id>] is created as before
    labelled = api.post("/api/apis", {"id": "semantic_scholar", "enabled": True, "label": "S2"}).json()
    assert labelled["id"] == "semantic_scholar" and set(state.app_config.apis) == {"s2", "semantic_scholar"}
    fresh = api.post("/api/apis", {"id": "datacite", "enabled": False}).json()
    assert fresh["id"] == "datacite" and fresh["enabled"] is False and "datacite" in state.app_config.apis


def test_semantic_scholar_key_alone_does_not_turn_it_on(api: Any, state: Any) -> None:
    """Semantic Scholar's terms are non-commercial: saving a key keeps it off until it is turned on."""
    saved = api.post("/api/apis", {"id": "semantic_scholar", "api_key": SECRET}).json()
    assert saved["configured"] is True and saved["key_present"] is True and saved["enabled"] is False
    assert saved["accepts_key"] is True and saved["accepts_mailto"] is False
    on = api.post("/api/apis", {"id": "semantic_scholar", "enabled": True}).json()
    assert on["enabled"] is True and on["key_present"] is True and on["ready"] is True
    # other APIs: a new entry is on
    assert api.post("/api/apis", {"id": "crossref", "mailto": "me@uni.edu"}).json()["enabled"] is True
