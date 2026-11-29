"""orange_core.models.catalog: lookups, overrides, prices, families, snapshot pinning."""

from __future__ import annotations

from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st
from orange_core.config import AppConfig, ProviderConfig
from orange_core.models.catalog import (
    ModelCatalog,
    ModelCost,
    ModelOverride,
    Pinning,
    is_dated_id,
    is_latest_alias,
    load_overrides,
)
from orange_core.models.errors import CatalogInvalid
from orange_core.runtime_api import ApiProtocol, ModelRef, Usage


@pytest.fixture(scope="module")
def catalog() -> ModelCatalog:
    return ModelCatalog.load(overrides=[])


def _write_overrides(home: Path, text: str) -> Path:
    path = home / "models.toml"
    path.write_text(text, encoding="utf-8")
    return path


# --- lookups ------------------------------------------------------------------------------------------


def test_snapshot_metadata(catalog: ModelCatalog) -> None:
    meta = catalog.snapshot
    assert meta.license == "MIT"
    assert meta.model_count > 100
    assert {p.id for p in catalog.providers()} >= {"anthropic", "alibaba-cn", "openrouter"}


def test_get_by_preset_and_models_dev_id(catalog: ModelCatalog) -> None:
    info = catalog.get("deepseek", "deepseek-v4-pro")
    assert info is not None
    assert info.provider == "deepseek"
    assert info.family == "deepseek"
    assert info.catalog_family == "deepseek-pro"
    assert info.protocol is ApiProtocol.OPENAI_CHAT
    assert info.context == 1048576 and info.max_output == 393216
    assert info.capabilities.reasoning and info.capabilities.tool_call
    assert info.cost is not None and info.cost.input == pytest.approx(0.66, rel=0.5)
    assert info.release_date == "2026-08-13"
    claude = catalog.get("anthropic", "claude-opus-5-5")
    assert claude is not None and claude.protocol is ApiProtocol.ANTHROPIC_MESSAGES
    assert claude.capabilities.input_modalities == ("text", "image", "pdf")
    assert catalog.get("openai", "gpt-5.5").protocol is ApiProtocol.OPENAI_RESPONSES  # type: ignore[union-attr]
    # models.dev ids work directly
    assert catalog.get("zhipuai", "glm-5.3").provider == "zhipuai"  # type: ignore[union-attr]
    assert catalog.get("deepseek", "no-such-model") is None
    assert catalog.get("unknown-provider", "x") is None
    assert catalog.lookup("anthropic:claude-opus-5-5") == claude


def test_region_selects_catalog_provider(catalog: ModelCatalog) -> None:
    # dashscope defaults to cn → alibaba-cn first
    cn = catalog.get("dashscope", "qwen4-max")
    assert cn is not None and cn.provider == "alibaba-cn"
    intl_cat = catalog.with_providers(
        {"qwen-intl": ProviderConfig(kind="openai-compatible", preset="dashscope", region="intl")}
    )
    intl = intl_cat.get("qwen-intl", "qwen4-max")
    assert intl is not None and intl.provider == "alibaba"
    # a model only in the cn catalog is still found from intl (fallback to the other region)
    only_cn = next(
        mid
        for mid in catalog._catalog["alibaba-cn"]["models"]
        if mid not in catalog._catalog["alibaba"]["models"]
    )
    assert intl_cat.get("qwen-intl", only_cn).provider == "alibaba-cn"  # type: ignore[union-attr]
    assert intl_cat.catalog_keys("qwen-intl") == ["alibaba", "alibaba-cn"]


def test_custom_provider_ids_resolve_through_their_preset() -> None:
    app = AppConfig(providers={"work-ds": ProviderConfig(kind="openai-compatible", preset="deepseek")})
    cat = ModelCatalog.load(app_config=app, overrides=[])
    assert cat.get("work-ds", "deepseek-v4-pro") is not None
    assert cat.preset_for("work-ds").id == "deepseek"  # type: ignore[union-attr]
    # a configured provider named like a models.dev id but with another preset does not use that id
    app2 = AppConfig(providers={"openai": ProviderConfig(kind="openai-compatible", preset="openrouter")})
    cat2 = ModelCatalog.load(app_config=app2, overrides=[])
    assert cat2.get("openai", "gpt-5.5") is None


def test_models_listing(catalog: ModelCatalog) -> None:
    ds = catalog.models("deepseek")
    assert {m.id for m in ds} >= {"deepseek-v4-pro"}
    assert len(catalog.models()) == catalog.snapshot.model_count
    assert catalog.models("ollama") == []


def test_is_local(catalog: ModelCatalog) -> None:
    assert catalog.is_local("ollama") and catalog.is_local("vllm") and catalog.is_local("lmstudio")
    assert not catalog.is_local("deepseek")
    # a server on the network is the user's own only when they say so (self_hosted)
    cat = catalog.with_providers(
        {"gpu-box": ProviderConfig(kind="local", base_url="http://10.0.0.2:8000/v1")}
    )
    assert not cat.is_local("gpu-box")
    flagged = ProviderConfig(
        kind="local", base_url="http://10.0.0.2:8000/v1", self_hosted=True, self_hosted_host="10.0.0.2"
    )
    cat = catalog.with_providers({"gpu-box": flagged})
    assert cat.is_local("gpu-box") and not cat.could_be_self_hosted("gpu-box")
    # the flag holds for the host it was given for only
    moved = flagged.model_copy(update={"base_url": "http://10.0.0.3:8000/v1"})
    cat = catalog.with_providers({"gpu-box": moved})
    assert not cat.is_local("gpu-box") and cat.could_be_self_hosted("gpu-box")


# --- overrides ----------------------------------------------------------------------------------------


def test_overrides_merge_and_add(orange_home: Path) -> None:
    _write_overrides(
        orange_home,
        """
[[models]]
provider = "deepseek"
id = "deepseek-v4-pro"
context = 2000
cost = { input = 1.0 }

[[models]]
provider = "my-vllm"
id = "Qwen/Qwen3-32B"
protocol = "openai-chat"
max_output = 4096
input_modalities = ["text"]
""",
    )
    app = AppConfig(providers={"my-vllm": ProviderConfig(kind="local", base_url="http://localhost:8000/v1")})
    cat = ModelCatalog.load(app_config=app)
    merged = cat.get("deepseek", "deepseek-v4-pro")
    assert merged is not None
    assert merged.context == 2000
    assert merged.cost.input == 1.0  # type: ignore[union-attr]
    assert merged.cost.output is not None  # untouched catalog value  # type: ignore[union-attr]
    assert merged.source == "models.dev+override"
    added = cat.get("my-vllm", "Qwen/Qwen3-32B")
    assert added is not None and added.source == "override"
    assert added.family == "qwen" and added.max_output == 4096
    assert [m.id for m in cat.models("my-vllm")] == ["Qwen/Qwen3-32B"]


def test_override_family_wins(catalog: ModelCatalog) -> None:
    cat = ModelCatalog(catalog._doc, [ModelOverride(provider="vllm", id="finetune-7b", family="llama")])
    assert cat.family_of("vllm:finetune-7b") == "llama"
    cat2 = ModelCatalog(catalog._doc, [ModelOverride(provider="vllm", id="x", family="house-model")])
    assert cat2.family_of("vllm:x") == "house-model"


def test_invalid_overrides_raise(orange_home: Path) -> None:
    _write_overrides(orange_home, "[[models]]\nprovider = 'a'\nid = 'b'\ncontxt = 5\n")
    with pytest.raises(CatalogInvalid) as exc:
        load_overrides()
    assert exc.value.details["index"] == 0
    _write_overrides(orange_home, "models = 3\n")
    with pytest.raises(CatalogInvalid):
        load_overrides()
    _write_overrides(orange_home, "not toml [")
    with pytest.raises(CatalogInvalid):
        load_overrides()
    assert load_overrides(orange_home / "absent.toml") == []


def test_missing_or_broken_catalog_file(tmp_path: Path) -> None:
    with pytest.raises(CatalogInvalid):
        ModelCatalog.load(path=tmp_path / "nope.json", overrides=[])
    bad = tmp_path / "bad.json"
    bad.write_text("{}", encoding="utf-8")
    with pytest.raises(CatalogInvalid):
        ModelCatalog.load(path=bad, overrides=[])


# --- prices -------------------------------------------------------------------------------------------


def test_price_with_cache_tokens(catalog: ModelCatalog) -> None:
    # claude-opus-5-5: input 4, output 20, cache_read 0.2, cache_write 5 USD / 1M
    usage = Usage(
        input_tokens=1_000_000, output_tokens=100_000, cache_read_tokens=500_000, cache_write_tokens=100_000
    )
    expected = (400_000 * 4 + 100_000 * 20 + 500_000 * 0.2 + 100_000 * 5) / 1e6
    assert catalog.price_usd("anthropic:claude-opus-5-5", usage) == pytest.approx(expected)
    assert catalog.price_usd("anthropic:claude-opus-5-5", Usage()) == 0.0


@pytest.mark.parametrize(
    ("cost", "usage", "expected"),
    [
        (ModelCost(input=1, output=2), Usage(input_tokens=10, output_tokens=5), (10 + 10) / 1e6),
        (
            ModelCost(input=1, output=2),
            Usage(input_tokens=10, cache_read_tokens=4),
            10 / 1e6,
        ),  # cache at input price
        (
            ModelCost(input=1, output=2, cache_read=0.5),
            Usage(input_tokens=10, cache_read_tokens=4),
            (6 + 2) / 1e6,
        ),
        (ModelCost(input=1), Usage(input_tokens=10, output_tokens=1), None),  # output price unknown
        (ModelCost(input=1), Usage(input_tokens=10), 10 / 1e6),  # no output tokens: fine
        (ModelCost(output=2), Usage(input_tokens=1), None),
        (ModelCost(input=1, output=1), Usage(input_tokens=3, cache_read_tokens=5), 5 / 1e6),  # never negative
    ],
)
def test_model_cost_price(cost: ModelCost, usage: Usage, expected: float | None) -> None:
    got = cost.price_usd(usage)
    if expected is None:
        assert got is None
    else:
        assert got == pytest.approx(expected)


@given(
    inp=st.integers(0, 10**7),
    out=st.integers(0, 10**6),
    cr=st.integers(0, 10**7),
    cw=st.integers(0, 10**6),
    prices=st.tuples(*(st.floats(0, 100, allow_nan=False) for _ in range(4))),
)
def test_price_is_nonnegative_and_bounded(
    inp: int, out: int, cr: int, cw: int, prices: tuple[float, ...]
) -> None:
    cost = ModelCost(input=prices[0], output=prices[1], cache_read=prices[2], cache_write=prices[3])
    got = cost.price_usd(
        Usage(input_tokens=inp, output_tokens=out, cache_read_tokens=cr, cache_write_tokens=cw)
    )
    assert got is not None and got >= 0
    upper = (max(inp, cr + cw) * max(prices[0], prices[2], prices[3]) + out * prices[1]) / 1e6
    assert got <= upper + 1e-9


def test_price_unknown_and_local(catalog: ModelCatalog) -> None:
    assert catalog.price_usd("openrouter:anthropic/claude-sonnet-4.5", Usage(input_tokens=10)) is None
    assert catalog.price_usd("deepseek:nope", Usage(input_tokens=10)) is None
    assert catalog.price_usd("ollama:qwen3:8b", Usage(input_tokens=10_000, output_tokens=500)) == 0.0
    assert catalog.price_usd("lmstudio:qwen/qwen3-30b-a3b-2507", Usage(input_tokens=10)) == 0.0
    assert catalog.estimate_usd(
        "anthropic:claude-opus-5-5", input_tokens=1_000_000, output_tokens=0
    ) == pytest.approx(4)


# --- families -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ref", "family"),
    [
        ("anthropic:claude-opus-5-5", "claude"),
        ("anthropic:claude-haiku-4-5-20251001", "claude"),
        ("openai:gpt-5.5", "gpt"),
        ("openai:o3", "gpt"),
        ("lmstudio:openai/gpt-oss-20b", "gpt"),
        ("google:gemini-3.8-flash", "gemini"),
        ("google:gemma-4-31b-it", "gemini"),
        ("deepseek:deepseek-v4-pro", "deepseek"),
        ("dashscope:qwen4-max", "qwen"),
        ("dashscope:kimi-k3", "kimi"),  # third-party model hosted by DashScope
        ("dashscope:glm-5.2", "glm"),
        ("moonshot:kimi-k3", "kimi"),
        ("zai:glm-5.3", "glm"),
        ("minimax:MiniMax-M3", "minimax"),
        ("volcengine:doubao-seed-2-1-pro-260628", "doubao"),
        ("volcengine:deepseek-v4-pro-ga-260813", "deepseek"),
        ("xai:grok-4", "grok"),
        ("mistral:mistral-large-2411", "mistral"),
        ("openrouter:anthropic/claude-sonnet-4.5", "claude"),
        ("openrouter:z-ai/glm-4.6", "glm"),
        ("openrouter:moonshotai/kimi-k2", "kimi"),
        ("siliconflow:Qwen/Qwen3-32B", "qwen"),
        ("siliconflow:deepseek-ai/DeepSeek-V3", "deepseek"),
        ("ollama:qwen3:8b", "qwen"),
        ("ollama:llama3.3:70b", "llama"),
        ("deepseek:some-future-name", "deepseek"),  # preset default family
        ("dashscope:wan-unknown", "qwen"),
        ("vllm:my-finetune", None),
        ("openrouter:acme/thing", None),
    ],
)
def test_family_of(catalog: ModelCatalog, ref: str, family: str | None) -> None:
    assert catalog.family_of(ref) == family
    assert catalog.family_of(ModelRef.parse(ref)) == family


# --- pinning --------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("claude-sonnet-4-5-20250929", True),
        ("gpt-4o-2024-11-20", True),
        ("mistral-large-2411", True),
        ("doubao-seed-2-0-pro-260215", True),
        ("deep-research-preview-04-2026", True),
        ("kimi-k2-0905", True),
        ("claude-opus-5-5", False),
        ("gpt-5.5", False),
        ("qwen3-coder-480b", False),
        ("glm-4-32b-0414-128k", False),
        ("gemini-2.0-flash-001", False),
    ],
)
def test_is_dated_id(value: str, expected: bool) -> None:
    assert is_dated_id(value) is expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("latest", True),
        ("gemini-flash-latest", True),
        ("qwen3:latest", True),
        ("chatgpt-4o-LATEST", True),
        ("latest-model", False),
        ("gpt-5.5", False),
    ],
)
def test_is_latest_alias(value: str, expected: bool) -> None:
    assert is_latest_alias(value) is expected


@pytest.mark.parametrize(
    ("ref", "pinning", "recorded"),
    [
        # alias with exactly one dated sibling of the same release date → resolved
        ("anthropic:claude-sonnet-4-5", Pinning.RESOLVED, "anthropic:claude-sonnet-4-5-20250929"),
        ("anthropic:claude-haiku-4-5", Pinning.RESOLVED, "anthropic:claude-haiku-4-5-20251001"),
        ("anthropic:claude-opus-4-5", Pinning.RESOLVED, "anthropic:claude-opus-4-5-20251101"),
        # newest Claude models only have undated ids → accepted but flagged
        ("anthropic:claude-opus-5-5", Pinning.UNDATED, "anthropic:claude-opus-5-5"),
        ("anthropic:claude-sonnet-5-5", Pinning.UNDATED, "anthropic:claude-sonnet-5-5"),
        ("openai:gpt-5.5", Pinning.UNDATED, "openai:gpt-5.5"),
        # dated ids are exact
        ("anthropic:claude-sonnet-4-5-20250929", Pinning.EXACT, "anthropic:claude-sonnet-4-5-20250929"),
        ("openai:gpt-4o-2024-11-20", Pinning.EXACT, "openai:gpt-4o-2024-11-20"),
        # ambiguous alias (two dated siblings, neither of the alias's release date) → unpinned
        ("openai:gpt-4o", Pinning.UNPINNED, "openai:gpt-4o"),
        # *-latest resolved through same family + release date
        ("google:gemini-flash-latest", Pinning.RESOLVED, "google:gemini-3.8-flash"),
        ("google:gemini-flash-lite-latest", Pinning.RESOLVED, "google:gemini-3.5-flash-lite"),
        ("google:gemini-pro-latest", Pinning.UNPINNED, "google:gemini-pro-latest"),
        ("openai:gpt-daybreak-red-latest", Pinning.UNPINNED, "openai:gpt-daybreak-red-latest"),
        # documented moving aliases
        ("deepseek:deepseek-chat", Pinning.UNPINNED, "deepseek:deepseek-chat"),
        ("deepseek:deepseek-reasoner", Pinning.UNPINNED, "deepseek:deepseek-reasoner"),
        # Ollama: untagged = :latest
        ("ollama:qwen3", Pinning.UNPINNED, "ollama:qwen3"),
        ("ollama:qwen3:latest", Pinning.UNPINNED, "ollama:qwen3:latest"),
        ("ollama:qwen3:8b", Pinning.UNKNOWN, "ollama:qwen3:8b"),
        # ordinary catalog ids of vendors without dated snapshots
        ("deepseek:deepseek-v4-pro", Pinning.EXACT, "deepseek:deepseek-v4-pro"),
        ("dashscope:qwen4-max", Pinning.EXACT, "dashscope:qwen4-max"),
        ("zai:glm-5.3", Pinning.EXACT, "zai:glm-5.3"),
        ("openai:text-embedding-3-small", Pinning.EXACT, "openai:text-embedding-3-small"),
        ("vllm:my-finetune", Pinning.UNKNOWN, "vllm:my-finetune"),
        # a dated sibling released on another day is a different model, not the snapshot behind the id
        ("dashscope:deepseek-v4-flash", Pinning.UNPINNED, "dashscope:deepseek-v4-flash"),
        ("dashscope:deepseek-r1", Pinning.UNPINNED, "dashscope:deepseek-r1"),
        ("alibaba-cn:deepseek-r1", Pinning.UNPINNED, "alibaba-cn:deepseek-r1"),
        # the catalog's own *-latest entry describes an older release than the only dated child
        ("mistral:codestral-latest", Pinning.UNPINNED, "mistral:codestral-latest"),
        ("mistral:ministral-8b-latest", Pinning.RESOLVED, "mistral:ministral-8b-2512"),
    ],
)
def test_pin(catalog: ModelCatalog, ref: str, pinning: Pinning, recorded: str) -> None:
    result = catalog.pin(ref)
    assert result.pinning is pinning
    assert result.ref.ref == recorded
    assert result.requested.ref == ref
    assert (result.warning is None) == (pinning is Pinning.EXACT)
    if result.warning:
        assert result.warning == f"models.pin.{pinning.value}"


def test_undated_pin_reports_release_date(catalog: ModelCatalog) -> None:
    result = catalog.pin("anthropic:claude-opus-5-5")
    assert result.release_date == "2026-09-22"
    assert result.last_updated == "2026-09-22"
    assert result.in_catalog
    resolved = catalog.pin("anthropic:claude-sonnet-4-5")
    assert resolved.release_date == "2025-09-29"


def test_pin_overrides(catalog: ModelCatalog) -> None:
    cat = ModelCatalog(
        catalog._doc,
        [
            ModelOverride(provider="deepseek", id="deepseek-chat", alias_of="deepseek-flash"),
            ModelOverride(provider="anthropic", id="claude-opus-5-5", snapshot=True),
        ],
    )
    alias = cat.pin("deepseek:deepseek-chat")
    assert alias.pinning is Pinning.RESOLVED and alias.ref.ref == "deepseek:deepseek-flash"
    assert alias.in_catalog
    assert cat.pin("anthropic:claude-opus-5-5").pinning is Pinning.EXACT
    assert [r.pinning for r in cat.resolve_refs(["deepseek:deepseek-chat", "zai:glm-5.3"])] == [
        Pinning.RESOLVED,
        Pinning.EXACT,
    ]


# --- regressions (review round 2) ---------------------------------------------------------------------


def _doc(models: dict[str, dict[str, object]]) -> dict[str, object]:
    return {"providers": {"acme": {"id": "acme", "protocol": "openai-chat", "models": models}}}


def _entry(date: str | None, inp: float | None = 1.0, ctx: int | None = 1000) -> dict[str, object]:
    raw: dict[str, object] = {"release_date": date}
    if inp is not None:
        raw["cost"] = {"input": inp, "output": inp * 2}
    if ctx is not None:
        raw["limit"] = {"context": ctx, "output": 100}
    return raw


@pytest.mark.parametrize(
    ("alias", "sibling", "pinning"),
    [
        # same model (date, prices, context) → resolved to the dated id
        (_entry("2026-01-01"), _entry("2026-01-01"), Pinning.RESOLVED),
        # another release date → a different model: never swapped in, even as the only candidate
        (_entry("2026-01-01"), _entry("2026-07-31"), Pinning.UNPINNED),
        # same day but other prices / context → different model
        (_entry("2026-01-01"), _entry("2026-01-01", inp=3.0), Pinning.UNPINNED),
        (_entry("2026-01-01"), _entry("2026-01-01", ctx=2000), Pinning.UNPINNED),
        # the alias states a fact the sibling lacks → cannot confirm → unpinned
        (_entry("2026-01-01"), _entry(None), Pinning.UNPINNED),
        (_entry("2026-01-01"), _entry("2026-01-01", inp=None), Pinning.UNPINNED),
        # the alias states nothing to compare → the single dated sibling is accepted
        (_entry(None, inp=None, ctx=None), _entry("2026-07-31"), Pinning.RESOLVED),
    ],
)
def test_alias_resolution_requires_the_same_model(
    alias: dict[str, object], sibling: dict[str, object], pinning: Pinning
) -> None:
    cat = ModelCatalog(_doc({"m-flash": alias, "m-flash-0731": sibling}), [], presets={})
    result = cat.pin("acme:m-flash")
    assert result.pinning is pinning
    expected = "acme:m-flash-0731" if pinning is Pinning.RESOLVED else "acme:m-flash"
    assert result.ref.ref == expected


def test_alias_not_in_catalog_still_resolves_to_its_single_dated_sibling() -> None:
    cat = ModelCatalog(_doc({"m-flash-0731": _entry("2026-07-31")}), [], presets={})
    result = cat.pin("acme:m-flash")
    assert result.pinning is Pinning.RESOLVED and result.ref.ref == "acme:m-flash-0731"


def test_routing_keeps_a_model_whose_dated_sibling_is_another_release(catalog: ModelCatalog) -> None:
    from orange_core.config import ModelsSection
    from orange_core.models.routing import resolve_role

    app = AppConfig(models=ModelsSection(roles={"explorer": "dashscope:deepseek-v4-flash"}))
    plan = resolve_role("explorer", app=app, catalog=catalog)
    assert plan.primary is not None and plan.primary.ref == "dashscope:deepseek-v4-flash"
    assert [w.code for w in plan.warnings] == ["models.pin.unpinned"]
    cheap = catalog.get("dashscope", "deepseek-v4-flash")
    dear = catalog.get("dashscope", "deepseek-v4-flash-0731")
    assert cheap is not None and dear is not None and cheap.cost != dear.cost


_LOCALITY_CASES: list[tuple[str, ProviderConfig | None, bool]] = [
    ("ollama", None, True),  # implicit local preset
    ("vllm", None, True),
    ("deepseek", None, False),
    ("nothing", None, False),
    ("ollama", ProviderConfig(kind="local", preset="ollama"), True),
    ("my-ollama", ProviderConfig(kind="local", preset="ollama"), True),
    # a local preset whose kind was changed to a cloud protocol is not local …
    (
        "ollama",
        ProviderConfig(kind="openai-compatible", base_url="https://ollama.com/v1", key_ref="ollama"),
        False,
    ),
    ("ollama", ProviderConfig(kind="openai-compatible", preset="ollama"), False),
    # … nor is a local runtime pointed at a public host
    ("ollama", ProviderConfig(kind="local", preset="ollama", base_url="https://ollama.com/v1"), False),
    # a private-network address alone is not "local": the server may be somebody else's …
    ("lab", ProviderConfig(kind="local", base_url="http://10.0.0.5:8000/v1"), False),
    ("lab", ProviderConfig(kind="local", base_url="http://gpu-box:8000/v1"), False),
    ("lab", ProviderConfig(kind="local", base_url="http://gpu.local:8000/v1"), False),
    ("lab", ProviderConfig(kind="local", base_url="http://host.docker.internal:11434/v1"), False),
    # … until the user flags it as their own server (for its host; any host that is not a vendor's)
    ("lab", ProviderConfig(kind="local", base_url="http://10.0.0.5:8000/v1", self_hosted=True, self_hosted_host="10.0.0.5"), True),
    ("lab", ProviderConfig(kind="local", base_url="http://gpu-box:8000/v1", self_hosted=True, self_hosted_host="GPU-box"), True),
    ("lab", ProviderConfig(kind="openai-compatible", base_url="https://vm.example.org/v1", self_hosted=True, self_hosted_host="vm.example.org"), True),
    ("ds", ProviderConfig(kind="openai-compatible", base_url="https://api.deepseek.com", self_hosted=True, self_hosted_host="api.deepseek.com"), False),
    # a flag without its host (hand-written) or given for another host does not count
    ("lab", ProviderConfig(kind="local", base_url="http://gpu-box:8000/v1", self_hosted=True), False),
    ("lab", ProviderConfig(kind="openai-compatible", base_url="https://api.groq.com/openai/v1", self_hosted=True, self_hosted_host="gpu-box"), False),
    # plain http across the internet is never "your server": prompts would travel unencrypted
    ("lab", ProviderConfig(kind="local", base_url="http://8.8.8.8:8000/v1", self_hosted=True, self_hosted_host="8.8.8.8"), False),
    ("lab", ProviderConfig(kind="local", base_url="https://8.8.8.8:8000/v1", self_hosted=True, self_hosted_host="8.8.8.8"), True),
    ("lab", ProviderConfig(kind="local", base_url="http://[::1]:8000/v1"), True),
    ("lab", ProviderConfig(kind="local", base_url="http://127.0.0.1:8000/v1"), True),
    ("lab", ProviderConfig(kind="local", base_url="http://localhost:8000/v1"), True),
    ("lab", ProviderConfig(kind="local", base_url="https://gpu.example.com/v1"), False),
    ("lab", ProviderConfig(kind="local", base_url="http://8.8.8.8/v1"), False),
    ("ds", ProviderConfig(kind="openai-compatible", preset="deepseek"), False),
    ("proxy", ProviderConfig(kind="openai-compatible", base_url="http://localhost:4000/v1"), False),
]


@pytest.mark.parametrize(("pid", "cfg", "local"), _LOCALITY_CASES)
def test_one_locality_rule_for_catalog_and_resolver(
    catalog: ModelCatalog, pid: str, cfg: ProviderConfig | None, local: bool
) -> None:
    from orange_core.models.providers import is_local_provider

    providers = {pid: cfg} if cfg is not None else {}
    assert catalog.with_providers(providers).is_local(pid) is local
    assert is_local_provider(pid, AppConfig(providers=providers)) is local


def test_cloud_pointed_local_preset_is_priced_unknown_and_blocked_by_local_only(
    catalog: ModelCatalog,
) -> None:
    from orange_core.config import ModelsSection, ProjectConfig
    from orange_core.models.errors import LocalOnlyViolation
    from orange_core.models.routing import resolve_role

    cloud = {
        "ollama": ProviderConfig(kind="openai-compatible", base_url="https://ollama.com/v1", key_ref="ollama")
    }
    cat = catalog.with_providers(cloud)
    assert cat.price_usd("ollama:gpt-oss:120b", Usage(input_tokens=1000, output_tokens=10)) is None
    project = ProjectConfig()
    project.privacy.local_models_only = True
    app = AppConfig(providers=cloud, models=ModelsSection(roles={"writer": "ollama:gpt-oss:120b"}))
    with pytest.raises(LocalOnlyViolation):
        resolve_role("writer", app=app, project=project, catalog=catalog)
    # the genuine local runtime is still allowed and free
    assert catalog.price_usd("ollama:gpt-oss:120b", Usage(input_tokens=1000)) == 0.0
    plan = resolve_role("writer", app=AppConfig(models=app.models), project=project, catalog=catalog)
    assert plan.primary is not None and plan.primary.ref == "ollama:gpt-oss:120b"


def test_whole_catalog_listing_keeps_models_dev_keys(catalog: ModelCatalog) -> None:
    import json

    from orange_core.resources import catalog_root

    raw = json.loads((catalog_root() / "models.json").read_text(encoding="utf-8"))["providers"]
    listed = catalog.models()
    for key, entry in raw.items():
        mine = [m for m in listed if m.provider == key]
        assert {m.id for m in mine} == set(entry.get("models") or {}), key
        for m in mine:
            raw_cost = entry["models"][m.id].get("cost")
            assert (m.cost.model_dump(exclude_none=True) if m.cost else None) == (raw_cost or None), (
                key,
                m.id,
            )
    m2 = next(m for m in listed if m.provider == "minimax" and m.id == "MiniMax-M2")
    assert m2.cost is not None and m2.cost.input == pytest.approx(0.30)
    cn = next(m for m in listed if m.provider == "alibaba-cn" and m.id == "deepseek-r1")
    assert cn.family == "deepseek"
