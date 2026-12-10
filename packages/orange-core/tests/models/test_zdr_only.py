"""``[privacy] zdr_only`` (plan §5.18 "只用零数据保留的 Provider"): routing accepts only local
providers and providers the user marked ``zero_data_retention``."""

from __future__ import annotations

import pytest
from orange_core.config import AppConfig, ModelsSection, ProjectConfig, ProviderConfig
from orange_core.models.catalog import ModelCatalog
from orange_core.models.errors import LocalOnlyViolation, PrivacyModeViolation, ZdrOnlyViolation
from orange_core.models.presets import load_presets, provider_is_zdr
from orange_core.models.routing import check_task_models, plan_panel, privacy_violation, resolve_role

DS = "deepseek:deepseek-v4-pro"
CLAUDE = "anthropic:claude-opus-4-5-20251101"
GPT = "openai:gpt-5.1"
LOCAL = "ollama:qwen3:8b"


@pytest.fixture(scope="module")
def catalog() -> ModelCatalog:
    return ModelCatalog.load(overrides=[])


def _project(*, zdr: bool = True, local: bool = False, **models: object) -> ProjectConfig:
    cfg = ProjectConfig(models=ModelsSection(**models))  # type: ignore[arg-type]
    cfg.privacy.zdr_only = zdr
    cfg.privacy.local_models_only = local
    return cfg


def _app(**attested: bool) -> AppConfig:
    return AppConfig(
        providers={
            pid: ProviderConfig(kind="openai-compatible", preset=pid, zero_data_retention=flag)
            for pid, flag in attested.items()
        }
    )


def test_provider_is_zdr_rule() -> None:
    presets = load_presets()
    app = _app(deepseek=False, openai=True)
    assert provider_is_zdr("openai", app.providers, presets)  # attested by the user
    assert not provider_is_zdr("deepseek", app.providers, presets)  # configured, not attested
    assert not provider_is_zdr("anthropic", app.providers, presets)  # not configured: never attested
    assert provider_is_zdr("ollama", app.providers, presets)  # a local preset counts as ZDR
    assert provider_is_zdr("local", app.providers, presets)  # Orange's own local models


def test_zdr_only_refuses_unattested_primary(catalog: ModelCatalog) -> None:
    app = _app(deepseek=False)
    with pytest.raises(ZdrOnlyViolation) as exc:
        resolve_role("explorer", app=app, project=_project(roles={"explorer": DS}), catalog=catalog)
    assert isinstance(exc.value, PrivacyModeViolation) and exc.value.code == "models.zdr_only"
    assert exc.value.details == {
        "role": "explorer",
        "model": DS,
        "provider": "deepseek",
        "hint": "zero_data_retention",  # configured: the user can mark it
    }
    with pytest.raises(ZdrOnlyViolation) as exc:
        resolve_role(
            "explorer", app=AppConfig(), project=_project(roles={"explorer": CLAUDE}), catalog=catalog
        )
    assert exc.value.details["hint"] == "none"  # not configured: nothing to mark yet


def test_zdr_only_accepts_attested_and_local(catalog: ModelCatalog) -> None:
    app = _app(openai=True)
    plan = resolve_role("explorer", app=app, project=_project(roles={"explorer": GPT}), catalog=catalog)
    assert plan.primary is not None and plan.primary.ref == GPT
    plan = resolve_role("explorer", app=app, project=_project(roles={"explorer": LOCAL}), catalog=catalog)
    assert plan.primary is not None and plan.primary.ref == LOCAL
    # without the mode the attestation changes nothing
    plan = resolve_role(
        "explorer",
        app=_app(deepseek=False),
        project=_project(zdr=False, roles={"explorer": DS}),
        catalog=catalog,
    )
    assert plan.primary is not None and plan.primary.ref == DS


def test_zdr_only_drops_fallbacks_with_warning(catalog: ModelCatalog) -> None:
    app = _app(openai=True, deepseek=False)
    project = _project(roles={"explorer": GPT}, fallbacks={"explorer": [DS, LOCAL]})
    plan = resolve_role("explorer", app=app, project=project, catalog=catalog)
    assert [m.ref for m in plan.fallbacks] == [LOCAL]
    assert [w.code for w in plan.warnings if w.code.endswith("_dropped")] == [
        "models.warning.zdr_only_dropped"
    ]


def test_local_only_is_checked_first(catalog: ModelCatalog) -> None:
    # both modes on: an attested cloud provider is still refused by local-only
    app = _app(openai=True)
    with pytest.raises(LocalOnlyViolation):
        resolve_role(
            "explorer", app=app, project=_project(local=True, roles={"explorer": GPT}), catalog=catalog
        )
    plan = resolve_role(
        "explorer", app=app, project=_project(local=True, roles={"explorer": LOCAL}), catalog=catalog
    )
    assert plan.primary is not None and plan.primary.ref == LOCAL


def test_zdr_only_panel_and_task_models(catalog: ModelCatalog) -> None:
    app = _app(openai=True, deepseek=False)
    project = _project(panels={"judge": [GPT, DS, CLAUDE]})
    with pytest.raises(ZdrOnlyViolation) as exc:
        plan_panel("judge", app=app, project=project, catalog=catalog)
    assert exc.value.details["models"] == [DS, CLAUDE]
    with pytest.raises(ZdrOnlyViolation):
        check_task_models({"explorer": DS}, app=app, project=_project(), catalog=catalog)
    plans = check_task_models({"explorer": GPT}, app=app, project=_project(), catalog=catalog)
    assert plans["explorer"].primary is not None  # type: ignore[union-attr]


def test_privacy_violation_helper(catalog: ModelCatalog) -> None:
    app = _app(deepseek=False)
    found = privacy_violation("deepseek", role="judge", model="deepseek-v4-pro", app=app, project=_project())
    assert isinstance(found, ZdrOnlyViolation)
    assert privacy_violation("deepseek", role="judge", model="x", app=app, project=None) is None
