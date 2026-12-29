"""Prices of a relay are independent of route resolution, alias pinning and provider credentials."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from orange_core.budget import RequestMeter, price_usage
from orange_core.config import AppConfig, ModelPrice, ProviderConfig, load_app_config, save_app_config
from orange_core.errors import PriceUnknown, ValidationFailed
from orange_core.models import (
    InvalidBaseUrl,
    ModelCatalog,
    ModelCost,
    ModelOverride,
    ProviderBaseUrlInvalid,
    ProviderBaseUrlMissing,
    ProviderResolverImpl,
    check_task_models,
    normalize_base_url,
    resolve_all,
)
from orange_core.runtime_api import CallAttribution, ModelRef, Usage
from pydantic import ValidationError


def app(**settings: Any) -> AppConfig:
    return AppConfig(providers={"relay": ProviderConfig(
        kind="openai-compatible", base_url="https://relay.invalid/v1", **settings,
    )})


@pytest.mark.parametrize(("model", "prices"), [
    ("anthropic/claude-opus-5-5", (4, 20)),
    ("claude-opus-5.5", (4, 20)),
    ("path/CLAUDE-OPUS-5.5", (4, 20)),
    ("kimi-k3", (3, 15)),
    ("foo-1", None),
    ("gpt-5.5-high", None),
    ("gpt-5.5:free", None),
    ("claude-opus-5-5-thinking", None),
])
def test_reference_prices_never_rewrite_ids(model: str, prices: tuple[int, int] | None) -> None:
    catalog = ModelCatalog.load(app_config=app())
    ref = ModelRef(provider="relay", model=model)
    cost = catalog.reference_price(model)
    assert ((cost.input, cost.output) if cost else None) == prices
    assert catalog.price_info(ref) == (cost, "reference" if cost else "unknown")
    assert catalog.lookup(ref) is None and catalog.pin(ref).ref == ref


def test_exact_before_tail_vendor_before_reseller_then_highest() -> None:
    def offer(rate: float) -> dict[str, Any]:
        return {"cost": {"input": rate, "output": 1 if rate else 0}}

    cat = ModelCatalog({"providers": {
        "reseller": {"models": {"kimi-k3": offer(99), "path/kimi-k3": offer(1), "x": offer(0)}},
        "moonshotai": {"models": {"kimi-k3": offer(2), "x": offer(0)}},
        "moonshotai-cn": {"models": {"kimi-k3": offer(3), "vendor/only": offer(10)}},
    }})
    assert cat.reference_price("kimi-k3") == ModelCost(input=3, output=1)
    assert cat.reference_price("path/kimi-k3") == ModelCost(input=1, output=1)
    assert cat.reference_price("only") is None and cat.reference_price("x") is None


def test_preset_override_and_runtime_priority() -> None:
    a = app()
    a.providers["official"] = ProviderConfig(kind="openai-compatible", preset="openai", price_multiplier=0.25)
    ref = ModelRef.parse("relay:gpt-5.5")
    usage = Usage(input_tokens=1_000_000, output_tokens=1_000_000, cost_usd=100)
    cat = ModelCatalog.load(app_config=a)
    assert price_usage(ref, usage, cat) == (100, False)
    native = ModelRef.parse("official:gpt-5.5")
    assert cat.price_info(native)[1] == "catalog"
    # The multiplier applies to the higher of both prices (long contexts cost more than the list says).
    assert price_usage(native, usage, cat) == (25, True)
    assert price_usage(native, usage.model_copy(update={"cost_usd": 1}), cat) == (8.75, True)
    a.providers["relay"].price_multiplier = 0.5
    assert price_usage(ref, usage, cat) == (50, True)
    a.providers["relay"].model_prices[ref.model] = ModelPrice(input=1, output=3)
    assert price_usage(ref, usage, cat) == (4, True)
    override = ModelOverride.model_validate({
        "provider": "relay", "id": ref.model, "cost": {"input": 3, "output": 4},
    })
    cat = ModelCatalog.load(app_config=a, overrides=[override])
    assert price_usage(ref, usage, cat) == (7, True)
    assert cat.price_info(ref)[1] == "user"
    assert cat.price_info("ollama:foo-1")[1] == "local"


def test_project_fx_rate_and_cache_prices(workspace: Any) -> None:
    ref = ModelRef.parse("relay:custom")
    workspace.config.budget.usd_to_cny = 8
    a = app(model_prices={"custom": ModelPrice(input=8, output=16, cache_read=4, cache_write=12, currency="CNY")})
    meter = RequestMeter(workspace, app_config=a, attribution=CallAttribution(role="orchestrator"), prompt_ref=None)
    usage = Usage(input_tokens=1_000_000, cache_read_tokens=500_000, cache_write_tokens=100_000,
                  output_tokens=100_000, cost_usd=123)
    meter.check(ref)
    data = meter.charge(requested=ref, served=ref, usage=usage).data
    assert data["cost_usd"] == pytest.approx(1) and data["cost_estimated"]
    assert meter.budget.summary().total.cost == pytest.approx(8)


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1])
def test_finite_nonnegative_only(bad: float) -> None:
    for key in ("input", "output", "cache_read", "cache_write"):
        with pytest.raises(ValidationError):
            ModelPrice.model_validate({"input": 1, "output": 1, key: bad})
    for value in (bad, 1001):
        with pytest.raises(ValidationError):
            app(price_multiplier=value)


def test_old_config_stays_unpriced_until_edit(orange_home: Path, secret_store: Any) -> None:
    path = orange_home / "config.toml"
    path.write_text('[providers.relay]\nkind="openai-compatible"\nbase_url=" https://host/v1/responses/ "\nextra=5\n')
    old = load_app_config()
    save_app_config(old)
    assert "price" not in path.read_text() and load_app_config() == old
    secret_store.set("relay", "fake-relay-only")
    resolver = ProviderResolverImpl(old, secret_store)
    assert resolver.resolve("relay").base_url == "https://host/v1"
    resolver.set_self_hosted("relay", True)
    resolver.edit_provider("relay", price_multiplier=0.14, base_url="https://other/v1/models")
    status = resolver.status("relay")
    assert status.custom and status.self_hosted_issue == "stale" and not status.local
    assert status.base_url == "https://other/v1"
    save_app_config(resolver.app_config)
    edited = load_app_config()
    assert edited.providers["relay"].price_multiplier == 0.14 and edited.providers["relay"].extra == 5
    assert "fake-relay-only" not in path.read_text()


@pytest.mark.parametrize(("suffix", "expected"), [
    ("/v1/chat/completions/", "/v1"), ("/v1/completions", "/v1"), ("/v4/responses", "/v4"),
    ("/proxy/v1/embeddings", "/proxy/v1"), ("/api/v1/messages", "/api/v1"),
    ("/v1beta/models", "/v1beta"), ("/v1///", "/v1"), ("/other", "/other"), ("", ""),
])
def test_normalization(suffix: str, expected: str) -> None:
    url = f" https://models{suffix}  "
    assert normalize_base_url(url, "openai-compatible") == "https://models" + expected
    assert normalize_base_url(url, "anthropic-compatible") == "https://models" + expected.removesuffix("/v1")


@pytest.mark.parametrize("url", ["https://x:pw@host", "https://host?key=pw", "https://host/v1#pw"])
def test_invalid_urls_do_not_echo_secrets(url: str, secret_store: Any) -> None:
    resolver = ProviderResolverImpl(app(), secret_store)
    with pytest.raises(InvalidBaseUrl) as exc:
        resolver.edit_provider("relay", base_url=url)
    assert "pw" not in str(exc.value.to_dict())
    resolver.app_config.providers["relay"].base_url = url
    with pytest.raises(ProviderBaseUrlInvalid):
        resolver.resolve("relay")
    assert "pw" not in resolver.status("relay").model_dump_json()


def test_warnings_apply_only_to_metered_routes() -> None:
    config = app()
    config.models.roles.update(writer="relay:foo", embedder="relay:embed-test", reranker="relay:rerank")
    config.models.fallbacks["writer"] = ["relay:bar"]
    config.models.panels["judge"] = ["relay:gpt-5.5", "relay:kimi-k3", "relay:claude-unknown"]
    plans = resolve_all(app=config)

    def warnings(role: str) -> list[str | None]:
        return [w.ref for w in plans[role].warnings if w.code == "models.warning.price_unknown"]

    assert warnings("writer") == ["relay:foo", "relay:bar"]
    assert warnings("judge") == ["relay:claude-unknown"]
    assert not warnings("embedder") and not warnings("reranker")
    with pytest.raises(PriceUnknown):
        check_task_models({"judge": config.models.panels["judge"]}, app=config)


def test_runtime_prices_never_hide_a_cost() -> None:
    cat = ModelCatalog.load(app_config=app())
    ref = ModelRef.parse("relay:gpt-5.5")
    used = Usage(input_tokens=1_000_000, output_tokens=1_000_000, cost_usd=0)
    assert price_usage(ref, used, cat) == (35, True)
    assert price_usage(ref, Usage(cost_usd=0), cat) == (0, False)
    partly = used.model_copy(update={"cost_usd": 1, "estimated": True})
    assert price_usage(ref, partly, cat) == (35, True)


def test_an_entered_price_follows_the_pinned_snapshot() -> None:
    price = ModelPrice(input=90, output=100)
    a = AppConfig(providers={"vendor": ProviderConfig(
        kind="anthropic-compatible", preset="anthropic", base_url="https://relay.invalid",
        model_prices={"claude-sonnet-4-5": price},
    )})
    cat = ModelCatalog.load(app_config=a)
    pinned = cat.pin("vendor:claude-sonnet-4-5").ref
    assert pinned.model != "claude-sonnet-4-5"
    assert cat.price_info(pinned) == (ModelCost(input=90, output=100), "user")
    assert cat.price_info("vendor:claude-opus-5-5")[1] == "catalog"


@pytest.mark.parametrize("suffix", ["", "/", "/v1", "/v1beta/", "/v1beta/models"])
def test_gemini_adds_its_own_version(suffix: str) -> None:
    assert normalize_base_url("https://relay.invalid/g" + suffix, "gemini") == "https://relay.invalid/g"


def test_a_new_host_needs_a_new_retention_agreement(secret_store: Any) -> None:
    resolver = ProviderResolverImpl(app(), secret_store)
    resolver.set_zero_data_retention("relay", True)
    resolver.edit_provider("relay", base_url="https://relay.invalid/v2", label="Same host")
    assert resolver.app_config.providers["relay"].zero_data_retention
    resolver.edit_provider("relay", base_url="https://other.invalid/v1")
    assert not resolver.app_config.providers["relay"].zero_data_retention


def test_a_key_never_moves_to_google_by_changing_the_api_kind(secret_store: Any) -> None:
    resolver = ProviderResolverImpl(AppConfig(), secret_store)
    resolver.add_provider("openai", preset="openai", api_key="fake-openai-only")
    with pytest.raises(ProviderBaseUrlMissing):
        resolver.edit_provider("openai", kind="gemini")
    assert resolver.resolve("openai").base_url == "https://api.openai.com/v1"


@pytest.mark.parametrize("rate", ["inf", "nan"])
def test_override_prices_are_finite(rate: str) -> None:
    with pytest.raises(ValidationError):
        ModelOverride.model_validate({"provider": "relay", "id": "x", "cost": {"input": float(rate)}})


def test_cache_read_not_above_input_and_edit_preserves_cache_prices(secret_store: Any) -> None:
    assert ModelPrice(input=2, output=4, cache_read=2).cache_read == 2
    assert ModelPrice(input=2, output=4, cache_read=0).cache_read == 0
    # An entry written by hand must not stop config.toml from loading; it is refused when entered.
    odd = ModelPrice(input=2, output=4, cache_read=3)
    handmade = ProviderResolverImpl(app(model_prices={"odd": odd}), secret_store)
    handmade.edit_provider("relay", model_prices={"odd": odd, "new": {"input": 1, "output": 1}})
    with pytest.raises(ValidationFailed):
        handmade.edit_provider("relay", model_prices={"odd": {"input": 2, "output": 5, "cache_read": 3}})
    with pytest.raises(ValidationFailed):
        handmade.add_provider(
            "other", kind="openai-compatible", base_url="https://relay.invalid/v1", api_key="k", model_prices={"m": odd}
        )

    initial = ModelPrice(input=10, output=20, cache_read=2, cache_write=12.5, currency="CNY")
    resolver = ProviderResolverImpl(app(model_prices={"m": initial}), secret_store)

    # Updating only input/output keeps stored cache_read, cache_write and currency.
    resolver.edit_provider("relay", model_prices={"m": {"input": 8, "output": 16}})
    kept = resolver.app_config.providers["relay"].model_prices["m"]
    assert (kept.input, kept.output, kept.cache_read, kept.cache_write, kept.currency) == (8, 16, 2, 12.5, "CNY")

    # Lowering input below the kept cache_read is refused.
    with pytest.raises(ValidationFailed):
        resolver.edit_provider("relay", model_prices={"m": {"input": 1, "output": 4}})

    # Explicit null clears cache_read while keeping cache_write.
    resolver.edit_provider("relay", model_prices={"m": {"input": 8, "output": 16, "cache_read": None}})
    cleared_cr = resolver.app_config.providers["relay"].model_prices["m"]
    assert cleared_cr.cache_read is None and cleared_cr.cache_write == 12.5

    # A new currency does not carry the old numbers over.
    with pytest.raises(ValidationFailed):
        resolver.edit_provider("relay", model_prices={"m": {"input": 1, "output": 2, "currency": "USD"}})

    # Removing the model entry or setting model_prices=None clears everything.
    resolver.edit_provider("relay", model_prices={})
    assert resolver.app_config.providers["relay"].model_prices == {}
