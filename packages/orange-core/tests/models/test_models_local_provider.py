"""The reserved provider ``local``: Orange's own local models (optional components, plan D8)."""

from __future__ import annotations

import pytest
from orange_core.config import AppConfig, ModelsSection, ProjectConfig
from orange_core.models.catalog import ModelCatalog
from orange_core.models.errors import InvalidProviderId, ReservedProviderId
from orange_core.models.presets import provider_locality
from orange_core.models.providers import ProviderResolverImpl
from orange_core.models.routing import resolve_role
from orange_core.secrets import SecretStore

EMBED = "local:qwen3-embedding-0.6b"
RERANK = "local:qwen3-reranker-0.6b"


@pytest.fixture(scope="module")
def catalog() -> ModelCatalog:
    return ModelCatalog.load(overrides=[])


def test_local_is_this_machine(catalog: ModelCatalog) -> None:
    assert provider_locality("local", {}, {}) == "this_machine"
    assert catalog.is_local("local")


def test_roles_accept_local_models_without_warnings(catalog: ModelCatalog) -> None:
    app = AppConfig(models=ModelsSection(roles={"embedder": EMBED, "reranker": RERANK}))
    plan = resolve_role("embedder", app=app, catalog=catalog)
    assert plan.primary is not None and plan.primary.ref == EMBED
    assert plan.warnings == []  # not "unknown model": local models are never in the catalog
    assert resolve_role("reranker", app=app, catalog=catalog).primary.ref == RERANK  # type: ignore[union-attr]


def test_local_models_only_accepts_local_models(catalog: ModelCatalog) -> None:
    project = ProjectConfig(models=ModelsSection(roles={"embedder": EMBED}))
    project.privacy.local_models_only = True
    plan = resolve_role("embedder", app=AppConfig(), project=project, catalog=catalog)
    assert plan.primary is not None and plan.primary.ref == EMBED


def test_the_id_local_is_reserved(secret_store: SecretStore) -> None:
    resolver = ProviderResolverImpl(AppConfig(), secret_store)
    with pytest.raises(ReservedProviderId) as exc:
        resolver.add_provider("local", kind="local", base_url="http://localhost:11434/v1")
    assert isinstance(exc.value, InvalidProviderId)
    assert exc.value.code == "models.reserved_provider_id"
    assert exc.value.details == {"provider": "local", "reason": "reserved"}
