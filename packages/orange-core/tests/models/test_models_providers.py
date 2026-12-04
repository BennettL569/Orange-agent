"""orange_core.models.providers: ProviderResolverImpl (resolution, management, status listing)."""

from __future__ import annotations

from pathlib import Path

import pytest
from orange_core.config import AppConfig, ProviderConfig, load_app_config, save_app_config
from orange_core.errors import ValidationFailed
from orange_core.models.errors import (
    InvalidProviderId,
    PresetUnknown,
    ProviderBaseUrlInvalid,
    ProviderBaseUrlMissing,
    ProviderDisabled,
    ProviderExists,
    ProviderKeyMissing,
    ProviderNotConfigured,
    ProviderNotFound,
)
from orange_core.models.presets import DataPolicyBasis, TrainingUse
from orange_core.models.providers import (
    InvalidBaseUrl,
    ProviderResolverImpl,
    RegionUnavailable,
    is_local_provider,
    referencing_roles,
    validate_base_url,
)
from orange_core.runtime_api import ApiProtocol, ModelUnavailable, ProviderResolver
from orange_core.secrets import InvalidKeyRef, MemoryBackend, SecretStore, SecretsUnavailable

KEY = "sk-test-0123456789abcdef"


def resolver(secret_store: SecretStore, **providers: ProviderConfig) -> ProviderResolverImpl:
    return ProviderResolverImpl(AppConfig(providers=providers), secret_store)


def test_implements_protocol(secret_store: SecretStore) -> None:
    assert isinstance(resolver(secret_store), ProviderResolver)


# --- resolve -------------------------------------------------------------------------------------------


def test_configured_preset_with_key(secret_store: SecretStore) -> None:
    secret_store.set("deepseek", KEY)
    r = resolver(
        secret_store, deepseek=ProviderConfig(kind="openai-compatible", preset="deepseek", key_ref="deepseek")
    )
    rp = r.resolve("deepseek")
    assert rp.id == "deepseek" and rp.preset == "deepseek"
    assert rp.protocol is ApiProtocol.OPENAI_CHAT
    assert rp.native == "deepseek"
    assert rp.base_url == "https://api.deepseek.com"
    assert rp.api_key == KEY
    assert KEY not in repr(rp)


@pytest.mark.parametrize(
    ("preset", "region", "url"),
    [
        ("dashscope", None, "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        ("dashscope", "cn", "https://dashscope.aliyuncs.com/compatible-mode/v1"),
        ("dashscope", "intl", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"),
        ("moonshot", "cn", "https://api.moonshot.cn/v1"),
        ("moonshot", "intl", "https://api.moonshot.ai/v1"),
        ("zai", "cn", "https://open.bigmodel.cn/api/paas/v4"),
        ("zai", "intl", "https://api.z.ai/api/paas/v4"),
        ("minimax", "intl", "https://api.minimax.io/anthropic"),
        ("siliconflow", "intl", "https://api.siliconflow.com/v1"),
        ("volcengine", None, "https://ark.cn-beijing.volces.com/api/v3"),
        ("openrouter", None, "https://openrouter.ai/api/v1"),
        ("google", None, None),
    ],
)
def test_region_aware_base_url(
    secret_store: SecretStore, preset: str, region: str | None, url: str | None
) -> None:
    secret_store.set("p", KEY)
    r = resolver(
        secret_store, p=ProviderConfig(kind="openai-compatible", preset=preset, region=region, key_ref="p")
    )
    # kind must match the preset's for native / protocol to apply: use the preset's kind
    kind = r.presets[preset].kind
    r = resolver(secret_store, p=ProviderConfig(kind=kind, preset=preset, region=region, key_ref="p"))
    rp = r.resolve("p")
    assert rp.base_url == url
    assert rp.protocol is r.presets[preset].protocol
    assert rp.native == r.presets[preset].native


def test_user_base_url_headers_and_protocol_override(secret_store: SecretStore) -> None:
    secret_store.set("gw", KEY)
    cfg = ProviderConfig.model_validate(
        {
            "kind": "openai-compatible",
            "preset": "deepseek",
            "base_url": "https://proxy.example.org/v1",
            "key_ref": "gw",
            "headers": {"X-Team": "lab"},
            "protocol": "openai-responses",
        }
    )
    rp = resolver(secret_store, gw=cfg).resolve("gw")
    assert rp.base_url == "https://proxy.example.org/v1"
    assert rp.headers == {"X-Team": "lab"}
    assert rp.protocol is ApiProtocol.OPENAI_RESPONSES
    assert rp.native == "deepseek"


def test_changed_kind_drops_native_and_follows_kind(secret_store: SecretStore) -> None:
    secret_store.set("mm", KEY)
    cfg = ProviderConfig(
        kind="openai-compatible", preset="minimax", base_url="https://api.minimax.io/v1", key_ref="mm"
    )
    rp = resolver(secret_store, mm=cfg).resolve("mm")
    assert rp.protocol is ApiProtocol.OPENAI_CHAT
    assert rp.native is None
    assert rp.preset == "minimax"


def test_key_ref_defaults_to_provider_id(secret_store: SecretStore) -> None:
    secret_store.set("zai", KEY)
    rp = resolver(secret_store, zai=ProviderConfig(kind="openai-compatible", preset="zai")).resolve("zai")
    assert rp.api_key == KEY


def test_key_missing(secret_store: SecretStore) -> None:
    r = resolver(secret_store, deepseek=ProviderConfig(kind="openai-compatible", preset="deepseek"))
    with pytest.raises(ProviderKeyMissing) as exc:
        r.resolve("deepseek")
    err = exc.value
    assert isinstance(err, ModelUnavailable)
    assert err.code == "models.key_missing"
    assert err.details["env"] == "ORANGE_SECRET_DEEPSEEK"
    assert err.details["provider"] == "deepseek"


def test_secret_store_unavailable_is_key_missing() -> None:
    class Broken(MemoryBackend):
        name = "broken"

        def get(self, key_ref: str) -> str | None:
            raise SecretsUnavailable("no keyring")

    store = SecretStore(Broken(), env_override=False)
    r = ProviderResolverImpl(
        AppConfig(providers={"deepseek": ProviderConfig(kind="openai-compatible", preset="deepseek")}), store
    )
    with pytest.raises(ProviderKeyMissing) as exc:
        r.resolve("deepseek")
    assert exc.value.details["reason"] == "secrets.unavailable"
    status = r.status("deepseek")
    assert not status.ready and status.problem == "secrets.unavailable"


def test_disabled(secret_store: SecretStore) -> None:
    secret_store.set("deepseek", KEY)
    r = resolver(
        secret_store, deepseek=ProviderConfig(kind="openai-compatible", preset="deepseek", enabled=False)
    )
    with pytest.raises(ProviderDisabled) as exc:
        r.resolve("deepseek")
    assert exc.value.code == "models.provider_disabled"


def test_not_configured(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    with pytest.raises(ProviderNotConfigured) as exc:
        r.resolve("deepseek")
    assert exc.value.details["is_preset"] is True
    assert exc.value.details["command"] == "orange provider add deepseek"
    with pytest.raises(ProviderNotConfigured) as exc2:
        r.resolve("whatever")
    assert exc2.value.details["is_preset"] is False


def test_implicit_keyless_local_presets(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    for pid, url in (
        ("ollama", "http://localhost:11434/v1"),
        ("vllm", "http://localhost:8000/v1"),
        ("lmstudio", "http://localhost:1234/v1"),
    ):
        rp = r.resolve(pid)
        assert rp.base_url == url and rp.api_key is None
        assert rp.protocol is ApiProtocol.OPENAI_CHAT
    assert r.resolve("ollama").native == "ollama"
    assert r.resolve("lmstudio").native is None


def test_implicit_preset_with_env_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORANGE_SECRET_DEEPSEEK", KEY)
    store = SecretStore(MemoryBackend())
    rp = ProviderResolverImpl(AppConfig(), store).resolve("deepseek")
    assert rp.api_key == KEY and rp.native == "deepseek"


def test_keyless_local_with_optional_key(secret_store: SecretStore) -> None:
    secret_store.set("vllm-key", KEY)
    r = resolver(secret_store, vllm=ProviderConfig(kind="local", preset="vllm", key_ref="vllm-key"))
    assert r.resolve("vllm").api_key == KEY
    r2 = resolver(secret_store, vllm=ProviderConfig(kind="local", preset="vllm", key_ref="absent"))
    assert r2.resolve("vllm").api_key is None  # keyless: a missing optional key is fine


def test_custom_providers_without_preset(secret_store: SecretStore) -> None:
    r = resolver(secret_store, lab=ProviderConfig(kind="local", base_url="http://10.0.0.5:8000/v1"))
    rp = r.resolve("lab")
    assert rp.preset is None and rp.native is None and rp.api_key is None
    assert rp.protocol is ApiProtocol.OPENAI_CHAT
    r2 = resolver(secret_store, gw=ProviderConfig(kind="openai-compatible"))
    with pytest.raises(ProviderBaseUrlMissing):
        r2.resolve("gw")
    secret_store.set("claude-proxy", KEY)
    r3 = resolver(
        secret_store,
        **{"claude-proxy": ProviderConfig(kind="anthropic-compatible", base_url="https://p.example.com")},
    )
    assert r3.resolve("claude-proxy").protocol is ApiProtocol.ANTHROPIC_MESSAGES


def test_is_local(secret_store: SecretStore) -> None:
    app = AppConfig(
        providers={
            "lab": ProviderConfig(
                kind="local", base_url="http://10.0.0.5:8000/v1", self_hosted=True, self_hosted_host="10.0.0.5"
            ),
            "shared": ProviderConfig(kind="local", base_url="http://10.0.0.6:8000/v1"),
            "ds": ProviderConfig(kind="openai-compatible", preset="deepseek"),
            "my-ollama": ProviderConfig(kind="local", preset="ollama"),
        }
    )
    assert not is_local_provider("shared", app)  # on the network but not flagged as the user's own
    assert (
        is_local_provider("lab", app)
        and is_local_provider("my-ollama", app)
        and is_local_provider("ollama", app)
    )
    assert not is_local_provider("ds", app) and not is_local_provider("deepseek", app)
    assert not is_local_provider("nothing", app)
    assert ProviderResolverImpl(app, secret_store).is_local("lab")


# --- management ----------------------------------------------------------------------------------------


def test_add_provider_stores_key_only_in_secret_store(secret_store: SecretStore, orange_home: Path) -> None:
    r = resolver(secret_store)
    app = r.add_provider(preset="dashscope", region="intl", api_key=f"  {KEY} ")
    cfg = app.providers["dashscope"]
    assert cfg.preset == "dashscope" and cfg.kind == "openai-compatible" and cfg.region == "intl"
    assert cfg.key_ref == "dashscope"
    assert secret_store.get("dashscope") == KEY
    assert r.resolve("dashscope").base_url == "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"
    path = save_app_config(app)
    text = path.read_text(encoding="utf-8")
    assert KEY not in text and "key_ref" in text
    assert load_app_config(path).providers["dashscope"].key_ref == "dashscope"


def test_add_provider_validation(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    for bad in ("Bad", "a:b", "", "-x", "x" * 65):
        with pytest.raises(InvalidProviderId):
            r.add_provider(bad or None, kind="local", base_url="http://localhost:1/v1")
    with pytest.raises(PresetUnknown):
        r.add_provider("x", preset="nope")
    with pytest.raises(ValidationFailed):
        r.add_provider("x")  # neither preset nor kind
    with pytest.raises(ProviderBaseUrlMissing):
        r.add_provider("x", kind="openai-compatible", api_key=KEY)
    with pytest.raises(RegionUnavailable):
        r.add_provider("ds", preset="deepseek", region="intl", api_key=KEY)
    with pytest.raises(RegionUnavailable):
        r.add_provider("ds", preset="deepseek", region="mars", api_key=KEY)
    with pytest.raises(InvalidBaseUrl):
        r.add_provider("gw", kind="openai-compatible", base_url="http://api.example.com/v1", api_key=KEY)
    with pytest.raises(ValidationFailed):
        r.add_provider("ds", preset="deepseek", api_key="   ")
    assert r.app_config.providers == {}
    assert secret_store.get("ds") is None and secret_store.get("gw") is None


def test_add_provider_exists_and_replace(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    r.add_provider(preset="deepseek", api_key=KEY)
    with pytest.raises(ProviderExists):
        r.add_provider(preset="deepseek", api_key=KEY)
    r.add_provider(preset="deepseek", api_key="sk-new-key-123456789", replace=True, label="Work")
    assert r.app_config.providers["deepseek"].label == "Work"
    assert r.resolve("deepseek").api_key == "sk-new-key-123456789"


def test_add_local_and_custom_providers(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    app = r.add_provider(preset="ollama")
    assert app.providers["ollama"].key_ref is None
    app = r.add_provider("gpu", kind="local", base_url="http://192.168.1.20:8000/v1")
    assert app.providers["gpu"].base_url == "http://192.168.1.20:8000/v1"
    app = r.add_provider(
        "gw",
        kind="openai-compatible",
        base_url="https://gw.example.com/v1",
        api_key=KEY,
        headers={"X-A": "1"},
    )
    assert r.resolve("gw").headers == {"X-A": "1"}
    assert r.resolve("gw").api_key == KEY
    app = r.add_provider("gem", kind="gemini", api_key=KEY)
    assert r.resolve("gem").protocol is ApiProtocol.GEMINI


@pytest.mark.parametrize(
    ("url", "allow_http", "ok"),
    [
        ("https://api.example.com/v1", False, True),
        ("http://localhost:8000/v1", False, True),
        ("http://127.0.0.1:1234/v1", False, True),
        ("http://192.168.0.2:8000/v1", False, True),
        ("http://[::1]:8000/v1", False, True),
        ("http://gpu.local:8000/v1", False, True),
        ("http://gpu-box:8000/v1", False, True),  # single-label LAN name
        ("http://host.docker.internal:11434/v1", False, True),
        ("http://api.example.com/v1", False, False),
        ("http://8.8.8.8/v1", False, False),
        ("http://api.example.com/v1", True, True),
        ("ftp://x/v1", True, False),
        ("api.example.com/v1", True, False),
        ("https://", False, False),
    ],
)
def test_validate_base_url(url: str, allow_http: bool, ok: bool) -> None:
    if ok:
        assert validate_base_url(url, allow_http=allow_http) == url
    else:
        with pytest.raises(InvalidBaseUrl):
            validate_base_url(url, allow_http=allow_http)


def test_remove_provider_and_shared_keys(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    r.add_provider("a", preset="deepseek", api_key=KEY, key_ref="shared")
    r.add_provider("b", preset="deepseek", key_ref="shared")
    r.remove_provider("a")
    assert secret_store.get("shared") == KEY  # still used by b
    app = r.remove_provider("b")
    assert secret_store.get("shared") is None
    assert app.providers == {}
    with pytest.raises(ProviderNotFound):
        r.remove_provider("b")
    r.add_provider("c", preset="deepseek", api_key=KEY)
    r.remove_provider("c", delete_key=False)
    assert secret_store.get("c") == KEY


def test_set_enabled_and_set_api_key(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    r.add_provider(preset="zai")
    with pytest.raises(ProviderKeyMissing):
        r.resolve("zai")
    r.set_api_key("zai", KEY)
    assert r.resolve("zai").api_key == KEY
    r.set_enabled("zai", False)
    with pytest.raises(ProviderDisabled):
        r.resolve("zai")
    r.set_enabled("zai", True)
    assert r.resolve("zai").api_key == KEY
    with pytest.raises(ProviderNotFound):
        r.set_enabled("nope", True)
    with pytest.raises(ProviderNotFound):
        r.set_api_key("nope", KEY)
    with pytest.raises(ValidationFailed):
        r.set_api_key("zai", "")
    # a provider without key_ref gets one
    r2 = resolver(secret_store, lab=ProviderConfig(kind="local", base_url="http://localhost:9/v1"))
    app = r2.set_api_key("lab", "local-secret-1234")
    assert app.providers["lab"].key_ref == "lab"


def test_reload(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    r.reload(AppConfig(providers={"lab": ProviderConfig(kind="local", base_url="http://localhost:9/v1")}))
    assert r.resolve("lab").base_url == "http://localhost:9/v1"


# --- listing -------------------------------------------------------------------------------------------


def test_list_providers_never_exposes_keys(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    r.add_provider(preset="deepseek", api_key=KEY)
    r.add_provider(preset="zai", region="intl")
    r.add_provider(preset="moonshot", api_key=KEY, enabled=False)
    statuses = r.list_providers()
    assert [s.id for s in statuses] == ["deepseek", "zai", "moonshot"]
    by = {s.id: s for s in statuses}
    assert by["deepseek"].ready and by["deepseek"].key_present and by["deepseek"].key_source == "memory"
    assert by["deepseek"].configured and by["deepseek"].base_url_verified is True
    assert by["deepseek"].data_policy is not None
    assert not by["zai"].ready and by["zai"].problem == "models.key_missing" and not by["zai"].key_present
    assert by["zai"].region == "intl" and by["zai"].hosts == ["api.z.ai"]
    assert not by["moonshot"].ready and by["moonshot"].problem == "models.provider_disabled"
    for s in statuses:
        assert KEY not in s.model_dump_json()
    with_presets = r.list_providers(include_presets=True)
    extra = {s.id: s for s in with_presets if not s.configured}
    assert "deepseek" not in extra and "ollama" in extra
    assert extra["ollama"].ready and extra["ollama"].keyless and extra["ollama"].local
    assert not extra["openai"].ready and extra["openai"].problem == "models.provider_not_configured"
    assert extra["dashscope"].base_url_verified is False


def test_status_labels_and_unknown(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    assert r.status("moonshot", locale="zh-CN").label == "月之暗面 Kimi"
    assert r.status("moonshot", locale="en").label == "Moonshot AI (Kimi)"
    r.add_provider("lab", kind="local", base_url="http://localhost:9/v1", label="Lab box")
    lab = r.status("lab")
    assert (
        lab.label == "Lab box" and lab.local and lab.keyless and lab.ready and lab.base_url_verified is None
    )
    with pytest.raises(ProviderNotFound):
        r.status("nope")


def test_referencing_roles() -> None:
    app = AppConfig.model_validate(
        {
            "models": {
                "roles": {"writer": "deepseek:deepseek-v4-pro", "reviewer": "zai:glm-5.3"},
                "panels": {"judge": ["zai:glm-5.3", "deepseek:deepseek-flash"]},
                "fallbacks": {"explorer": ["deepseek:deepseek-flash"]},
            }
        }
    )
    assert referencing_roles(app, "deepseek") == ["writer", "judge", "explorer"]
    assert referencing_roles(app, "openai") == []


# --- regressions (review round 2) ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("region", "url"),
    [
        (None, "https://api.minimax.cn/v1"),
        ("cn", "https://api.minimax.cn/v1"),
        ("intl", "https://api.minimax.io/v1"),
    ],
)
def test_changed_kind_uses_the_vendors_endpoint_for_that_kind(
    secret_store: SecretStore, region: str | None, url: str
) -> None:
    r = resolver(secret_store)
    r.add_provider("minimax-oai", preset="minimax", kind="openai-compatible", region=region, api_key=KEY)
    rp = r.resolve("minimax-oai")
    assert rp.protocol is ApiProtocol.OPENAI_CHAT
    assert rp.base_url == url  # never the /anthropic endpoint
    assert "anthropic" not in (rp.base_url or "")
    st = r.status("minimax-oai")
    assert st.base_url == url and st.hosts == [url.split("/")[2]]
    assert st.base_url_verified is True


def test_changed_kind_without_an_endpoint_needs_a_base_url(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    with pytest.raises(ProviderBaseUrlMissing):
        r.add_provider("ds-anth", preset="deepseek", kind="anthropic-compatible", api_key=KEY)
    assert "ds-anth" not in r.app_config.providers
    assert not secret_store.has("ds-anth")
    # with its own base_url it is fine
    r.add_provider(
        "ds-anth",
        preset="deepseek",
        kind="anthropic-compatible",
        base_url="https://api.deepseek.com/anthropic",
        api_key=KEY,
    )
    assert r.resolve("ds-anth").base_url == "https://api.deepseek.com/anthropic"
    # a hand-edited config never pairs the protocol with the preset's URL for the other protocol
    secret_store.set("x", KEY)
    hand = resolver(
        secret_store, x=ProviderConfig(kind="anthropic-compatible", preset="deepseek", key_ref="x")
    )
    with pytest.raises(ProviderBaseUrlMissing):
        hand.resolve("x")
    st = hand.status("x")
    assert st.base_url is None and st.hosts == [] and not st.ready and st.problem == "models.base_url_missing"
    assert st.base_url_verified is None


def test_region_check_reports_available_regions(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    with pytest.raises(RegionUnavailable) as exc:
        r.add_provider("vk", preset="volcengine", kind="openai-compatible", region="intl", api_key=KEY)
    assert exc.value.details["available"] == ["cn"]


def test_invalid_key_ref_is_key_missing_not_a_crash(secret_store: SecretStore) -> None:
    app = AppConfig(
        providers={
            "bad": ProviderConfig(
                kind="openai-compatible", base_url="https://x.example.com/v1", key_ref="my key"
            ),
            "My Provider": ProviderConfig(kind="openai-compatible", base_url="https://y.example.com/v1"),
            "lab": ProviderConfig(kind="local", base_url="http://localhost:9/v1", key_ref="bad ref"),
        }
    )
    r = ProviderResolverImpl(app, secret_store)
    for pid in ("bad", "My Provider"):
        with pytest.raises(ProviderKeyMissing) as exc:
            r.resolve(pid)
        assert isinstance(exc.value, ModelUnavailable)  # runtimes move on to fallbacks
        assert exc.value.details["reason"] == "secrets.invalid_ref"
    assert r.resolve("lab").api_key is None  # keyless: a broken optional key id does not block
    listed = {s.id: s for s in r.list_providers()}  # one bad entry does not break the list
    assert listed["bad"].problem == "secrets.invalid_ref" and not listed["bad"].ready
    assert listed["My Provider"].problem == "secrets.invalid_ref"
    assert listed["lab"].problem == "secrets.invalid_ref"
    r.remove_provider("bad")  # and it can be removed
    assert "bad" not in r.app_config.providers
    with pytest.raises(InvalidKeyRef):
        r.add_provider("ok", kind="openai-compatible", base_url="https://z.example.com/v1", key_ref="my key")
    assert "ok" not in r.app_config.providers


def test_resolve_never_sends_a_key_over_public_http(secret_store: SecretStore) -> None:
    secret_store.set("gw", KEY)
    r = resolver(
        secret_store,
        gw=ProviderConfig(kind="openai-compatible", base_url="http://api.example.com/v1", key_ref="gw"),
    )
    with pytest.raises(ProviderBaseUrlInvalid) as exc:
        r.resolve("gw")
    assert isinstance(exc.value, ModelUnavailable)
    assert exc.value.code == "models.provider_base_url_invalid"
    assert KEY not in str(exc.value.details) and KEY not in exc.value.message
    st = r.status("gw")
    assert not st.ready and st.problem == "models.provider_base_url_invalid"
    # private hosts may use http with a key; keyless servers may use http anywhere
    secret_store.set("lan", KEY)
    lan = resolver(
        secret_store,
        lan=ProviderConfig(kind="openai-compatible", base_url="http://10.1.2.3:4000/v1", key_ref="lan"),
    )
    assert lan.resolve("lan").api_key == KEY
    open_box = resolver(secret_store, box=ProviderConfig(kind="local", base_url="http://gpu.example.com/v1"))
    assert open_box.resolve("box").api_key is None
    # malformed URLs are rejected at call time too
    bad = resolver(secret_store, b=ProviderConfig(kind="local", base_url="ftp://x/v1"))
    with pytest.raises(ProviderBaseUrlInvalid):
        bad.resolve("b")


def test_set_api_key_refuses_public_http(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    r.add_provider("box", kind="local", base_url="http://gpu.example.com/v1")  # keyless: http allowed
    with pytest.raises(InvalidBaseUrl):
        r.set_api_key("box", KEY)
    assert not secret_store.has("box")
    assert r.app_config.providers["box"].key_ref is None


def test_local_data_policy_only_while_local(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    local = r.status("ollama")
    assert local.local and local.data_policy is not None
    assert local.data_policy.basis is DataPolicyBasis.LOCAL_INFERENCE
    assert local.data_policy.training_use is TrainingUse.NO
    secret_store.set("ollama", KEY)
    cloud = resolver(
        secret_store,
        ollama=ProviderConfig(kind="openai-compatible", base_url="https://ollama.com/v1", key_ref="ollama"),
    ).status("ollama")
    assert not cloud.local
    assert cloud.data_policy is not None
    assert cloud.data_policy.training_use is TrainingUse.UNKNOWN
    assert cloud.data_policy.basis is DataPolicyBasis.VENDOR_POLICY
    # vendor policies are passed through unchanged
    assert r.status("openai").data_policy.basis is DataPolicyBasis.VENDOR_POLICY  # type: ignore[union-attr]


def test_key_ref_rule_matches_the_secret_store() -> None:
    from orange_core import secrets
    from orange_core.models.providers import KEY_REF_RE

    assert KEY_REF_RE.pattern == secrets._KEY_REF_RE.pattern  # drift check against the store's rule


# --- self-hosted model servers ----------------------------------------------------------------------------


def test_self_hosted_flag_is_bound_to_its_host(secret_store: SecretStore) -> None:
    from orange_core.models.errors import SelfHostedInvalid

    r = resolver(secret_store)
    app = r.add_provider("lab", kind="local", base_url="http://GPU-box:8000/v1", self_hosted=True)
    assert app.providers["lab"].self_hosted_host == "gpu-box"
    status = r.status("lab")
    assert status.locality == "own_server" and status.server_host == "gpu-box"
    assert status.self_hosted_issue is None and status.can_self_host
    # repointed through PATCH /config or a hand edit: a server on the network again, with the reason
    moved = app.providers["lab"].model_copy(update={"base_url": "https://api.groq.com/openai/v1"})
    r.reload(app.model_copy(update={"providers": {"lab": moved}}))
    status = r.status("lab")
    assert status.locality == "remote" and not status.local and status.self_hosted_issue == "stale"
    assert status.server_host is None and status.can_self_host  # it may be confirmed again
    app = r.set_self_hosted("lab", True)
    assert app.providers["lab"].self_hosted_host == "api.groq.com" and r.status("lab").locality == "own_server"
    app = r.set_self_hosted("lab", False)
    assert app.providers["lab"].self_hosted_host is None and not app.providers["lab"].self_hosted
    # plain http across the internet is refused; https or a private address is fine
    r.add_provider("pub", kind="local", base_url="http://8.8.8.8:8000/v1")
    with pytest.raises(SelfHostedInvalid) as exc:
        r.set_self_hosted("pub", True)
    assert exc.value.details == {"provider": "pub", "reason": "plain_http_public", "host": "8.8.8.8"}
    assert not r.status("pub").can_self_host
    with pytest.raises(SelfHostedInvalid):
        r.add_provider("pub2", kind="local", base_url="http://8.8.4.4:8000/v1", self_hosted=True)
    # a hand-edited flag for a public plain-http URL is reported, never counted
    hand = ProviderConfig(
        kind="local", base_url="http://8.8.8.8:8000/v1", self_hosted=True, self_hosted_host="8.8.8.8"
    )
    r.reload(r.app_config.model_copy(update={"providers": {**r.app_config.providers, "pub": hand}}))
    status = r.status("pub")
    assert status.locality == "remote" and status.self_hosted_issue == "plain_http_public"


def test_preset_based_lab_server_can_be_marked(secret_store: SecretStore) -> None:
    r = resolver(secret_store)
    r.add_provider(preset="vllm", base_url="http://gpu-box:8000/v1")
    status = r.status("vllm")
    assert status.preset == "vllm" and status.locality == "remote" and status.can_self_host
    assert r.status("ollama").can_self_host is False  # this computer: nothing to mark
    r.add_provider(preset="deepseek", api_key=KEY)
    assert r.status("deepseek").can_self_host is False  # the vendor's own URL
    r.set_self_hosted("vllm", True)
    assert r.status("vllm").locality == "own_server"


# --- request limits (plan §5.5) ------------------------------------------------------------------------


def test_request_limits_default_and_follow_the_config(secret_store: SecretStore) -> None:
    from orange_core.models.providers import DEFAULT_PROVIDER_MAX_CONCURRENT

    r = resolver(secret_store)
    r.add_provider("lab", kind="local", base_url="http://localhost:9/v1")
    lab = r.resolve("lab")
    assert (lab.max_concurrent, lab.requests_per_minute) == (DEFAULT_PROVIDER_MAX_CONCURRENT, None)
    assert r.resolve("ollama").max_concurrent == DEFAULT_PROVIDER_MAX_CONCURRENT  # implicit presets too

    r.reload(
        AppConfig(
            providers={
                "lab": ProviderConfig(
                    kind="local", base_url="http://localhost:9/v1", max_concurrent=2, requests_per_minute=30
                )
            }
        )
    )
    lab = r.resolve("lab")
    assert (lab.max_concurrent, lab.requests_per_minute) == (2, 30)
    status = r.status("lab")
    assert (status.max_concurrent, status.requests_per_minute) == (2, 30)


@pytest.mark.parametrize(
    "limits", [{"max_concurrent": 0}, {"max_concurrent": 5000}, {"requests_per_minute": 0}]
)
def test_request_limits_are_validated(limits: dict[str, int]) -> None:
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ProviderConfig(kind="local", base_url="http://localhost:9/v1", **limits)


def test_request_limits_survive_a_config_round_trip(orange_home: Path) -> None:
    cfg = AppConfig(
        providers={"lab": ProviderConfig(kind="local", base_url="http://localhost:9/v1", max_concurrent=3)}
    )
    save_app_config(cfg, orange_home / "config.toml")
    loaded = load_app_config(orange_home / "config.toml")
    assert loaded.providers["lab"].max_concurrent == 3
    assert loaded.providers["lab"].requests_per_minute is None
