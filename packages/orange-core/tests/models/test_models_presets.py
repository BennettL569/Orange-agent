"""content/catalog/providers.yaml and orange_core.models.presets."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from orange_core import i18n
from orange_core.config import ProviderConfig
from orange_core.models.errors import CatalogInvalid, PresetUnknown
from orange_core.models.presets import (
    DataPolicyBasis,
    ProviderPreset,
    TrainingUse,
    get_preset,
    is_private_host,
    load_presets,
    protocol_for_kind,
    provider_is_local,
)
from orange_core.resources import catalog_root
from orange_core.runtime_api import ApiProtocol

REQUIRED = (
    "openai", "anthropic", "google", "deepseek", "moonshot", "dashscope", "zai", "minimax",
    "volcengine", "siliconflow", "openrouter", "ollama", "vllm", "lmstudio",
)  # fmt: skip
#: pydantic-ai provider modules the runtime may be told to prefer (present in pydantic-ai-slim 2.71 and 2.78).
NATIVE_KEYS = {
    "openai",
    "anthropic",
    "google",
    "deepseek",
    "moonshotai",
    "alibaba",
    "zai",
    "openrouter",
    "ollama",
    "vllm",
}


@pytest.fixture(scope="module")
def presets() -> dict[str, ProviderPreset]:
    return load_presets()


def test_all_required_presets_present(presets: dict[str, ProviderPreset]) -> None:
    for pid in REQUIRED:
        assert pid in presets, pid
        assert presets[pid].id == pid


@pytest.mark.parametrize("pid", REQUIRED)
def test_preset_is_well_formed(presets: dict[str, ProviderPreset], pid: str) -> None:
    p = presets[pid]
    assert p.label.get("en") and p.label.get("zh")
    assert p.native is None or p.native in NATIVE_KEYS
    assert p.docs_url and p.docs_url.startswith("https://")
    if p.local:
        assert p.keyless
        assert p.default_region == "local"
        assert set(p.base_urls) == {"local"}
        assert p.base_url().startswith("http://localhost:")
    else:
        assert not p.keyless
        assert set(p.base_urls) <= {"cn", "intl"}
        assert p.default_region in ("cn", "intl")
        for url in p.base_urls.values():
            assert url is None or url.startswith("https://")
        assert p.base_url() is not None or p.native is not None  # SDK default only for native SDKs
    if p.base_url_check.status == "verified":
        assert p.base_url_check.source_url and p.base_url_check.checked_at
    # policy facts only with a source page and a check date; local runtimes state their basis instead
    if p.data_policy.basis is DataPolicyBasis.LOCAL_INFERENCE:
        assert p.local, "local_inference is only valid for local runtimes"
        assert p.data_policy.source_url is None and p.data_policy.checked_at is None
    elif p.data_policy.training_use is not TrainingUse.UNKNOWN:
        assert p.data_policy.source_url and p.data_policy.checked_at
    if p.local and p.data_policy.training_use is not TrainingUse.UNKNOWN:
        assert p.data_policy.basis is DataPolicyBasis.LOCAL_INFERENCE
    for kind, urls in p.alt_base_urls.items():
        assert kind != p.kind
        assert all(url is None or url.startswith("https://") for url in urls.values())
    assert p.data_policy.source_url is None or p.data_policy.source_url.startswith("https://")


def test_models_dev_providers_exist_in_snapshot(presets: dict[str, ProviderPreset]) -> None:
    catalog = json.loads((catalog_root() / "models.json").read_text(encoding="utf-8"))["providers"]
    for p in presets.values():
        for mdp in p.models_dev_providers():
            assert mdp in catalog, (p.id, mdp)


def test_region_logic(presets: dict[str, ProviderPreset]) -> None:
    dash = presets["dashscope"]
    assert dash.base_url("cn") == "https://dashscope.aliyuncs.com/compatible-mode/v1"
    assert dash.base_url("intl") == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    assert dash.base_url(None) == dash.base_url(dash.default_region)
    assert dash.models_dev_providers("intl") == ["alibaba", "alibaba-cn"]
    assert dash.models_dev_providers("cn") == ["alibaba-cn", "alibaba"]
    assert dash.regions[0] == dash.default_region
    zai = presets["zai"]
    assert zai.base_url("cn") == "https://open.bigmodel.cn/api/paas/v4"
    assert zai.base_url("intl") == "https://api.z.ai/api/paas/v4"
    moon = presets["moonshot"]
    assert moon.base_url("cn") == "https://api.moonshot.cn/v1"
    assert moon.base_url("intl") == "https://api.moonshot.ai/v1"
    # single-endpoint vendor: other region falls back to the only URL
    ds = presets["deepseek"]
    assert ds.base_url("intl") == "https://api.deepseek.com"
    assert presets["google"].base_url() is None
    assert presets["google"].all_hosts() == ["generativelanguage.googleapis.com"]
    assert presets["siliconflow"].all_hosts() == ["api.siliconflow.cn", "api.siliconflow.com"]
    assert presets["minimax"].protocol is ApiProtocol.ANTHROPIC_MESSAGES
    assert presets["openai"].protocol is ApiProtocol.OPENAI_RESPONSES
    assert presets["ollama"].native == "ollama"


def test_label_for_uses_locale_catalog(presets: dict[str, ProviderPreset]) -> None:
    assert presets["moonshot"].label_for("en") == "Moonshot AI (Kimi)"
    assert presets["moonshot"].label_for("zh-CN") == "月之暗面 Kimi"
    with i18n.use_locale("zh-CN"):
        assert presets["dashscope"].label_for() == i18n.t("models.provider.dashscope", "zh-CN")


def test_label_for_falls_back_to_yaml_label() -> None:
    p = ProviderPreset(
        id="custom-x",
        label={"en": "Custom", "zh": "自定义"},
        kind="openai-compatible",
        protocol=ApiProtocol.OPENAI_CHAT,
    )
    assert p.label_for("en") == "Custom"
    assert p.label_for("zh-CN") == "自定义"
    assert ProviderPreset(id="y", kind="local", protocol=ApiProtocol.OPENAI_CHAT).label_for("en") == "y"


def test_get_preset_unknown() -> None:
    with pytest.raises(PresetUnknown) as exc:
        get_preset("nope")
    assert exc.value.code == "models.preset_unknown"
    assert "deepseek" in exc.value.details["known"]


@pytest.mark.parametrize(
    ("kind", "protocol"),
    [
        ("openai-compatible", ApiProtocol.OPENAI_CHAT),
        ("anthropic-compatible", ApiProtocol.ANTHROPIC_MESSAGES),
        ("gemini", ApiProtocol.GEMINI),
        ("local", ApiProtocol.OPENAI_CHAT),
    ],
)
def test_protocol_for_kind(kind: str, protocol: ApiProtocol) -> None:
    assert protocol_for_kind(kind) is protocol


def test_bad_preset_files(tmp_path: Path) -> None:
    bad_yaml = tmp_path / "a.yaml"
    bad_yaml.write_text("presets: [", encoding="utf-8")
    with pytest.raises(CatalogInvalid):
        load_presets(bad_yaml)
    dup = tmp_path / "b.yaml"
    dup.write_text(
        "presets:\n"
        "  - {id: x, kind: local, protocol: openai-chat}\n"
        "  - {id: x, kind: local, protocol: openai-chat}\n",
        encoding="utf-8",
    )
    with pytest.raises(CatalogInvalid):
        load_presets(dup)
    bad_region = tmp_path / "c.yaml"
    bad_region.write_text(
        "presets:\n  - {id: x, kind: local, protocol: openai-chat, base_urls: {mars: 'http://x'}}\n",
        encoding="utf-8",
    )
    with pytest.raises(CatalogInvalid):
        load_presets(bad_region)
    with pytest.raises(CatalogInvalid):
        load_presets(tmp_path / "missing.yaml")


def test_load_presets_reloads_on_change(tmp_path: Path) -> None:
    path = tmp_path / "p.yaml"
    path.write_text("presets:\n  - {id: a, kind: local, protocol: openai-chat}\n", encoding="utf-8")
    assert list(load_presets(path)) == ["a"]
    import os

    path.write_text("presets:\n  - {id: b, kind: local, protocol: openai-chat}\n", encoding="utf-8")
    st = path.stat()
    os.utime(path, (st.st_atime, st.st_mtime + 5))
    assert list(load_presets(path)) == ["b"]


# --- regressions (review round 2) ---------------------------------------------------------------------


def test_alt_base_urls_per_kind(presets: dict[str, ProviderPreset]) -> None:
    mm = presets["minimax"]
    assert mm.base_url("cn") == "https://api.minimax.cn/anthropic"
    assert mm.base_url("cn", kind="anthropic-compatible") == "https://api.minimax.cn/anthropic"
    assert mm.base_url("cn", kind="openai-compatible") == "https://api.minimax.cn/v1"
    assert mm.base_url("intl", kind="openai-compatible") == "https://api.minimax.io/v1"
    assert mm.base_url(None, kind="openai-compatible") == "https://api.minimax.cn/v1"
    assert mm.supports_kind("openai-compatible") and mm.supports_kind("anthropic-compatible")
    assert not mm.supports_kind("gemini")
    assert mm.base_url("cn", kind="gemini") is None
    assert mm.all_hosts("openai-compatible") == ["api.minimax.cn", "api.minimax.io"]
    ds = presets["deepseek"]
    assert ds.base_url(kind="anthropic-compatible") is None and not ds.supports_kind("anthropic-compatible")
    assert ds.all_hosts("anthropic-compatible") == []


def test_alt_base_urls_are_validated(tmp_path: Path) -> None:
    bad_kind = tmp_path / "k.yaml"
    bad_kind.write_text(
        "presets:\n  - {id: x, kind: local, protocol: openai-chat, alt_base_urls: {grpc: {cn: 'https://x'}}}\n",
        encoding="utf-8",
    )
    with pytest.raises(CatalogInvalid):
        load_presets(bad_kind)
    bad_region = tmp_path / "r.yaml"
    bad_region.write_text(
        "presets:\n  - {id: x, kind: local, protocol: openai-chat,"
        " alt_base_urls: {openai-compatible: {mars: 'https://x'}}}\n",
        encoding="utf-8",
    )
    with pytest.raises(CatalogInvalid):
        load_presets(bad_region)


@pytest.mark.parametrize(
    ("host", "private"),
    [
        ("localhost", True),
        ("LOCALHOST.", True),
        ("127.0.0.1", True),
        ("[::1]", True),
        ("10.0.0.5", True),
        ("192.168.1.20", True),
        ("169.254.1.1", True),
        ("gpu.local", True),
        ("box.internal", True),
        ("nas.lan", True),
        ("printer.home.arpa", True),
        ("gpu-box", True),
        ("8.8.8.8", False),
        ("api.example.com", False),
        ("ollama.com", False),
        ("", False),
    ],
)
def test_is_private_host(host: str, private: bool) -> None:
    assert is_private_host(host) is private


def test_provider_is_local_rule(presets: dict[str, ProviderPreset]) -> None:
    def local(pid: str, cfg: ProviderConfig | None) -> bool:
        return provider_is_local(pid, {pid: cfg} if cfg else {}, presets)

    assert local("ollama", None) and local("lmstudio", None) and not local("openai", None)
    assert local("x", ProviderConfig(kind="local"))
    assert not local("ollama", ProviderConfig(kind="openai-compatible", preset="ollama"))
    assert not local("x", ProviderConfig(kind="local", base_url="https://ollama.com/v1"))
    assert local("x", ProviderConfig(kind="local", base_url="http://127.0.0.1:11434/v1"))


def test_all_cloud_presets_have_checked_policies_and_labels(presets: dict[str, ProviderPreset]) -> None:
    assert presets["google"].data_policy.training_use is TrainingUse.UNPAID_ONLY
    assert presets["deepseek"].data_policy.training_use is TrainingUse.UNKNOWN
    assert presets["deepseek"].data_policy.checked_at is not None
    for p in presets.values():
        if p.local:
            continue
        assert p.data_policy.checked_at is not None, p.id
        assert p.data_policy.source_url and p.data_policy.source_url.startswith("https://"), p.id
        assert p.data_policy.note, p.id
    for lang in ("en", "zh-CN"):
        for use in TrainingUse:
            key = f"models.training_use.{use.value}"
            assert i18n.t(key, lang) != key
        assert i18n.t("models.training_use.not_stated", lang) != "models.training_use.not_stated"
