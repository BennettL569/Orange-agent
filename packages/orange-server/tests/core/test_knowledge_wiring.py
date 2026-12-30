"""The knowledge base wired into the server (plan §5.8, §5.7, §D8, §5.1): the embedder / reranker roles,
background indexing, ``/kb/status`` and ``/kb/refresh``, loose files, chat attachments (the session
layer) and the role-kind check of ``PUT /models/routing``.

No network: the embedder is a ``HashEmbeddingModel`` behind a ``FakeResolver``; the reranker a local
fake; Orange's own ``local:`` models run in the optional components' fake backend (nothing installed or
downloaded). The provider id ``local`` is reserved for those, so a user's own model server is ``vllm`` here."""

from __future__ import annotations

import asyncio
import base64
import json
from pathlib import Path
from typing import Any

import pytest
from orange_core.config import ModelPrice, ProviderConfig
from orange_core.errors import PriceUnknown
from orange_core.events import Actor
from orange_core.i18n import error_message, t
from orange_core.kb.session import MAX_SESSION_FILE_BYTES
from orange_runtime.embeddings import HashEmbeddingModel, PydanticAIEmbedder
from orange_runtime.testing import FakeResolver
from orange_server import knowledge
from orange_server.workspaces import ServiceFactories


def _route(api: Any, ws_id: str, **roles: str | None) -> None:
    response = api.put("/api/models/routing", {"scope": "project", "workspace": ws_id, "roles": roles})
    assert response.status_code == 200, response.text


def _offline_models(state: Any, dims: int = 16) -> None:
    state.extras["kb_resolver"] = FakeResolver()
    state.extras["kb_embedding_model_factory"] = lambda ref, provider: HashEmbeddingModel(dims)


def _status(api: Any, ws_id: str | None = None) -> dict[str, Any]:
    params = {"workspace": ws_id} if ws_id else {}
    response = api.get("/api/kb/status", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def _layer(status: dict[str, Any], layer: str) -> dict[str, Any]:
    return next(item for item in status["layers"] if item["layer"] == layer)


def _save(ow: Any, **sections: dict[str, Any]) -> None:
    ws = ow.workspace
    update = {name: getattr(ws.config, name).model_copy(update=values) for name, values in sections.items()}
    ws.save_config(ws.config.model_copy(update=update), actor=Actor.user())


def _provider(
    state: Any,
    *,
    prices: dict[str, ModelPrice] | None = None,
    multiplier: float | None = None,
    self_hosted: bool = False,
) -> None:
    config = state.app_config.model_copy(deep=True)
    config.providers["vllm"] = ProviderConfig(
        kind="openai-compatible",
        base_url="https://vllm.invalid/v1",
        model_prices=prices or {},
        price_multiplier=multiplier,
        self_hosted=self_hosted,
        self_hosted_host="vllm.invalid" if self_hosted else None,
    )
    state.set_app_config(config)


class LengthReranker:
    """Offline reranker: shorter passages first."""

    model_id = "test:length"

    def __init__(self) -> None:
        self.calls = 0

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        self.calls += 1
        return [-float(len(d)) for d in documents]


# --- embedder / reranker roles ----------------------------------------------------------------


def test_without_an_embedder_the_knowledge_base_is_keyword_only(api: Any, ws_id: str, ow: Any) -> None:
    status = _status(api, ws_id)
    assert status["embedder"]["state"] == "unset" and status["reranker"]["state"] == "unset"
    assert {"project", "user"} <= {item["layer"] for item in status["layers"]}
    assert status["retry_at"] is None and all(item["vectors_pending"] == 0 for item in status["layers"])
    kb = ow.kb.current()
    assert kb.embedder is None and kb.reranker is None
    assert kb.index_dir("user").name == "keyword"


def test_a_routed_embedder_is_probed_once_then_used(
    api: Any, ws_id: str, ow: Any, state: Any, orange_home: Path
) -> None:
    _offline_models(state, dims=24)
    _route(api, ws_id, embedder="vllm:qwen3-embedding")
    assert _status(api, ws_id)["embedder"]["state"] == "pending"
    assert ow.kb.current().embedder is None  # keyword-only until the vector size is known

    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    kb = ow.kb.current()
    assert isinstance(kb.embedder, PydanticAIEmbedder) and kb.embedder.dimensions == 24
    cache = json.loads((orange_home / "cache" / "index" / "embedders.json").read_text(encoding="utf-8"))
    assert cache == {"vllm:qwen3-embedding": 24}
    embedder = _status(api, ws_id)["embedder"]
    assert embedder["state"] == "ready" and embedder["dimensions"] == 24
    assert kb.index_dir("user").name != "keyword"  # the shared layers: one index per embedder

    # vectors are written and used: a hybrid search finds the note
    (ow.workspace.paths.knowledge / "plates.md").write_text("# Plates\n\nKirchhoff plate theory.\n", encoding="utf-8")
    hits = asyncio.run(kb.search("Kirchhoff plate", k=3))
    assert hits and "vector" in hits[0].matched_by


def test_a_probed_vector_size_reaches_the_home_wiring(api: Any, ws_id: str, ow: Any, state: Any) -> None:
    """Review finding: the home (no-workspace) wiring kept saying 'pending' after a workspace probed."""
    _offline_models(state, dims=20)
    response = api.put("/api/models/routing", {"scope": "app", "roles": {"embedder": "vllm:qwen3-embedding"}})
    assert response.status_code == 200, response.text
    assert _status(api)["embedder"]["state"] == "pending"
    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    assert _status(api, ws_id)["embedder"]["state"] == "ready"
    home = _status(api)["embedder"]
    assert home["state"] == "ready" and home["dimensions"] == 20
    assert knowledge.home_knowledge_base(state).index_dir("user").name != "keyword"


def test_demo_mode_never_uses_a_real_embedder_or_reranker(api: Any, ws_id: str, ow: Any, state: Any) -> None:
    """Review finding: in demo mode (no network, no real model) the watcher probed and embedded with
    the user's routed cloud embedder."""
    used: list[Any] = []

    async def probe(ref: Any) -> int:
        used.append(ref)
        return 16

    state.extras["kb_resolver"] = FakeResolver()
    state.extras["kb_embedding_model_factory"] = lambda ref, provider: used.append(ref) or HashEmbeddingModel(16)
    state.extras["kb_reranker_factory"] = lambda ref: used.append(ref) or LengthReranker()
    state.extras["kb_probe"] = probe
    _save(ow, kb={"embedding_dimensions": 16})
    _route(api, ws_id, embedder="openai:text-embedding-3-small", reranker="vllm:qwen3-reranker")
    state.settings.runtime_mode = "demo"
    knowledge.invalidate(ow)
    (ow.workspace.paths.knowledge / "n.md").write_text("Shell elements.\n", encoding="utf-8")
    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    status = _status(api, ws_id)
    assert status["embedder"]["state"] == "unusable" and status["embedder"]["reason"] == "demo"
    assert status["reranker"] == {"state": "unusable", "model": "vllm:qwen3-reranker", "reason": "demo"}
    kb = ow.kb.current()
    assert kb.embedder is None and kb.reranker is None and used == []
    assert asyncio.run(ow.kb.search("shell", k=1))  # keyword search, nothing sent anywhere
    assert used == []


def test_a_configured_vector_size_needs_no_probe(api: Any, ws_id: str, ow: Any, state: Any) -> None:
    _offline_models(state, dims=32)
    _save(ow, kb={"embedding_dimensions": 32})
    _route(api, ws_id, embedder="vllm:qwen3-embedding")
    embedder = _status(api, ws_id)["embedder"]
    assert embedder["state"] == "ready" and embedder["dimensions"] == 32


def test_local_models_only_makes_a_cloud_embedder_unusable(api: Any, ws_id: str, ow: Any, state: Any) -> None:
    _offline_models(state)
    _route(api, ws_id, embedder="openai:text-embedding-3-small")
    _save(ow, privacy={"local_models_only": True})
    embedder = _status(api, ws_id)["embedder"]
    assert embedder["state"] == "unusable" and embedder["reason"] == "local_only"
    assert ow.kb.current().embedder is None
    (ow.workspace.paths.knowledge / "n.md").write_text("Shell elements.\n", encoding="utf-8")
    assert asyncio.run(ow.kb.search("shell", k=1))  # keyword search still works


def test_a_routed_reranker_reorders_the_hits(api: Any, ws_id: str, ow: Any, state: Any) -> None:
    reranker = LengthReranker()
    state.extras["kb_resolver"] = FakeResolver()
    state.extras["kb_reranker_factory"] = lambda ref: reranker
    _route(api, ws_id, reranker="vllm:qwen3-reranker")
    assert _status(api, ws_id)["reranker"] == {"state": "ready", "model": "vllm:qwen3-reranker", "reason": None}
    folder = ow.workspace.paths.knowledge
    (folder / "long.md").write_text("Meshing meshing meshing: " + "a long passage. " * 20 + "\n", encoding="utf-8")
    (folder / "short.md").write_text("Meshing basics.\n", encoding="utf-8")
    hits = asyncio.run(ow.kb.search("meshing", k=2))
    assert reranker.calls == 1 and "rerank" in hits[0].matched_by
    assert hits[0].source_path.endswith("short.md")


def test_live_models_and_session_views_follow_price_multiplier_fx_and_self_hosted_changes(
    api: Any, ws_id: str, ow: Any, state: Any
) -> None:
    _provider(state)
    _offline_models(state, dims=16)
    _save(ow, kb={"embedding_dimensions": 16})
    _route(api, ws_id, embedder="vllm:qwen3-embedding", reranker="vllm:bge-reranker-v2-m3")
    kb = ow.kb.current()
    view = kb.with_session("live-models")
    project = kb.retriever("project")
    session = view.retriever("session")
    old_embedder, old_reranker = kb.embedder, kb.reranker
    with pytest.raises(PriceUnknown):
        asyncio.run(kb.embedder.embed(["refused"]))

    prices = {
        "qwen3-embedding": ModelPrice(input=2, output=0),
        "bge-reranker-v2-m3": ModelPrice(input=3, output=0),
    }
    _provider(state, prices=prices)

    def assert_updated() -> None:
        assert ow.kb.current() is kb and kb.with_session("live-models") is view
        assert view.embedder is kb.embedder and view.reranker is kb.reranker
        assert project.embedder is kb.embedder and session.embedder is kb.embedder

    assert_updated()
    assert kb.embedder is not old_embedder and kb.reranker is not old_reranker
    asyncio.run(kb.embedder.embed(["priced"]))
    charges = [event for event in ow.workspace.events.read_all() if event.type == "budget.charged"]
    assert len(charges) == 1 and charges[0].data["cost_usd"] > 0

    _provider(state, prices=prices, multiplier=4)
    assert_updated()
    assert kb.embedder._meter.catalog.multiplier("vllm") == 4
    assert kb.reranker._meter.catalog.multiplier("vllm") == 4

    _save(ow, budget={"usd_to_cny": 9.0})
    assert_updated()
    assert kb.embedder._meter.catalog._budget.usd_to_cny == 9
    assert view.reranker._meter.catalog._budget.usd_to_cny == 9

    _provider(state, prices=prices, multiplier=4, self_hosted=True)
    _save(ow, budget={"project_limit": 0})
    assert_updated()
    assert kb.embedder._meter.catalog.is_local("vllm")
    assert not kb.reranker._remote()
    asyncio.run(kb.embedder.embed(["own server"]))
    assert len([event for event in ow.workspace.events.read_all() if event.type == "budget.charged"]) == 1


@pytest.mark.parametrize("refusal", ["price", "budget"])
def test_a_price_or_budget_refused_probe_is_not_cached_for_five_minutes(
    api: Any, ws_id: str, ow: Any, state: Any, refusal: str, caplog: pytest.LogCaptureFixture
) -> None:
    prices = {"qwen3-embedding": ModelPrice(input=2, output=0)}
    _provider(state, prices={} if refusal == "price" else prices)
    _offline_models(state, dims=16)
    if refusal == "budget":
        _save(ow, budget={"project_limit": 0})
    _route(api, ws_id, embedder="vllm:qwen3-embedding")
    for _ in range(3):
        asyncio.run(knowledge.watch_once(ow, state))
    assert _status(api, ws_id)["embedder"]["state"] == "pending"
    assert not ow.__dict__.get("_kb_probe_failed")
    assert caplog.text.count("cannot find the vector size of") == 1  # said once, not every ten seconds

    if refusal == "price":
        _provider(state, prices=prices)
    else:
        _save(ow, budget={"project_limit": 1})
    asyncio.run(knowledge.watch_once(ow, state))
    embedder = _status(api, ws_id)["embedder"]
    assert embedder["state"] == "ready" and embedder["dimensions"] == 16


@pytest.mark.parametrize("refusal", ["price", "budget"])
def test_refused_probe_status_and_explicit_refresh_explain_the_reason(
    api: Any, ws_id: str, ow: Any, state: Any, refusal: str
) -> None:
    prices = {"qwen3-embedding": ModelPrice(input=2, output=0)}
    _provider(state, prices={} if refusal == "price" else prices)
    _offline_models(state, dims=16)
    if refusal == "budget":
        _save(ow, budget={"project_limit": 0})
    _route(api, ws_id, embedder="vllm:qwen3-embedding")
    asyncio.run(knowledge.watch_once(ow, state))
    reason = "price_unknown" if refusal == "price" else "budget_exceeded"

    for locale in ("en", "zh-CN"):
        status = api.get("/api/kb/status", params={"workspace": ws_id, "locale": locale}).json()
        embedder = status["embedder"]
        assert embedder["state"] == "pending" and embedder["reason"] == reason
        assert embedder["reason_message"] == t(f"cli.kb.reason.{reason}", locale)
        refreshed = api.post(
            "/api/kb/refresh",
            {"workspace": ws_id, "wait": True, "locale": locale},
        )
        assert refreshed.status_code == (422 if refusal == "price" else 402), refreshed.text
        error = refreshed.json()["error"]
        assert error["message"] == error_message(error["code"], locale, **error["details"])
    assert not ow.__dict__.get("_kb_probe_failed")

    if refusal == "price":
        _provider(state, prices=prices)
    else:
        _save(ow, budget={"project_limit": 1})
    refreshed = api.post("/api/kb/refresh", {"workspace": ws_id, "wait": True})
    assert refreshed.status_code == 200, refreshed.text
    assert _status(api, ws_id)["embedder"]["state"] == "ready"


def test_an_explicit_refresh_indexes_by_keywords_when_the_embedding_service_is_unreachable(
    api: Any, ws_id: str, ow: Any, state: Any
) -> None:
    async def probe(ref: Any) -> int:
        raise ConnectionError("offline")

    state.extras["kb_probe"] = probe
    _route(api, ws_id, embedder="vllm:qwen3-embedding")
    (ow.workspace.paths.knowledge / "shell.md").write_text("Shell elements for thin plates.\n", encoding="utf-8")
    refreshed = api.post("/api/kb/refresh", {"workspace": ws_id, "wait": True})
    assert refreshed.status_code == 200, refreshed.text
    embedder = _status(api, ws_id)["embedder"]
    assert (embedder["state"], embedder["reason"]) == ("unusable", "probe_failed")
    assert asyncio.run(ow.kb.current().search("thin plates"))


def test_a_refresh_that_does_not_wait_leaves_the_probe_to_the_next_watch_round(
    api: Any, ws_id: str, ow: Any, state: Any
) -> None:
    probed: list[str] = []

    async def probe(ref: Any) -> int:
        probed.append(ref.ref)
        return 16

    _provider(state)
    _offline_models(state)
    state.extras["kb_probe"] = probe
    _route(api, ws_id, embedder="vllm:qwen3-embedding")
    refused = api.post("/api/kb/refresh", {"workspace": ws_id})  # the price is checked at once
    assert refused.status_code == 422 and probed == []
    _provider(state, prices={"qwen3-embedding": ModelPrice(input=2, output=0)})
    assert api.post("/api/kb/refresh", {"workspace": ws_id}).status_code == 202
    assert probed == [] and _status(api, ws_id)["embedder"]["state"] == "pending"


# --- Orange's own local models (optional components) -----------------------------------------------


def _components(state: Any) -> Any:
    from orange_core.components.testing import fake_manager
    from orange_server.routes.components import attach

    return attach(state, fake_manager(state.settings.home, app_config=lambda: state.app_config))


def test_a_local_embedder_waits_for_its_component_then_is_used_without_a_probe(
    api: Any, ws_id: str, ow: Any, state: Any
) -> None:
    from orange_core.components.testing import write_install_record

    manager = _components(state)
    probed: list[str] = []

    async def probe(ref: Any) -> int:
        probed.append(ref.ref)
        return 8

    state.extras["kb_probe"] = probe
    _route(api, ws_id, embedder="local:qwen3-embedding-0.6b")
    embedder = _status(api, ws_id)["embedder"]
    assert (embedder["state"], embedder["reason"]) == ("unusable", "not_installed")
    folder = ow.workspace.paths.knowledge
    (folder / "shell.md").write_text("Shell elements for thin plates.\n", encoding="utf-8")
    asyncio.run(knowledge.watch_once(ow, state, wait=True))  # keyword-only meanwhile, nothing downloaded
    assert ow.kb.current().embedder is None
    try:
        write_install_record(manager, "qwen3-embedding")  # installed while the server runs
        asyncio.run(knowledge.watch_once(ow, state, wait=True))  # the next round picks it up
        embedder = _status(api, ws_id)["embedder"]
        assert embedder["state"] == "ready" and embedder["dimensions"] == 1024
        assert embedder["model_id"] == "local:qwen3-embedding-0.6b"
        assert probed == []  # a local model knows its size
        kb = ow.kb.current()
        assert kb.embedder is not None and kb.embedder.model_id == "local:qwen3-embedding-0.6b"
        hits = asyncio.run(ow.kb.search("thin plates", k=1))
        assert hits and "vector" in hits[0].matched_by
        # removed again: unusable, keyword search
        manager.remove("qwen3-embedding")
        asyncio.run(knowledge.watch_once(ow, state))
        assert _status(api, ws_id)["embedder"]["reason"] == "not_installed"
    finally:
        manager.shutdown()


def test_a_local_embedder_takes_a_shorter_vector_size_or_reports_a_bad_one(
    api: Any, ws_id: str, ow: Any, state: Any
) -> None:
    from orange_core.components.testing import write_install_record

    manager = _components(state)
    write_install_record(manager, "qwen3-embedding")
    _route(api, ws_id, embedder="local:qwen3-embedding-0.6b")
    _save(ow, kb={"embedding_dimensions": 256})
    embedder = _status(api, ws_id)["embedder"]
    assert embedder["state"] == "ready" and embedder["dimensions"] == 256
    assert embedder["model_id"] == "local:qwen3-embedding-0.6b@256"
    _save(ow, kb={"embedding_dimensions": 4096})
    embedder = _status(api, ws_id)["embedder"]
    assert (embedder["state"], embedder["reason"]) == ("unusable", "invalid_dimensions")


def test_a_local_reranker_is_built_from_its_component(api: Any, ws_id: str, ow: Any, state: Any) -> None:
    from orange_core.components import LocalReranker
    from orange_core.components.testing import write_install_record

    manager = _components(state)
    _route(api, ws_id, reranker="local:qwen3-reranker-0.6b")
    assert _status(api, ws_id)["reranker"] == {
        "state": "unusable",
        "model": "local:qwen3-reranker-0.6b",
        "reason": "not_installed",
    }
    write_install_record(manager, "qwen3-reranker")
    asyncio.run(knowledge.watch_once(ow, state))
    assert _status(api, ws_id)["reranker"]["state"] == "ready"
    assert isinstance(ow.kb.current().reranker, LocalReranker)
    # demo mode: not even Orange's own models are started
    state.settings.runtime_mode = "demo"
    knowledge.invalidate(ow)
    assert _status(api, ws_id)["reranker"]["reason"] == "demo" and ow.kb.current().reranker is None


def test_the_agents_services_hold_the_workspace_knowledge_base(ow: Any, state: Any) -> None:
    from orange_server.jobs.runtime_select import build_demo_services

    services = ServiceFactories.default().services(ow, state)
    assert services.kb is not None and services.kb.current() is ow.kb.current()
    demo = build_demo_services(ow.workspace, app_config=state.app_config, secrets=state.secrets)
    assert demo.kb is not None and demo.kb.embedder is None  # the demo never calls a real model


# --- routing kinds ------------------------------------------------------------------------------


def test_routing_refuses_a_model_of_the_wrong_kind(api: Any, ws_id: str, err: Any) -> None:
    def put(role: str, ref: str) -> Any:
        return api.put("/api/models/routing", {"scope": "project", "workspace": ws_id, "roles": {role: ref}})

    error = err(put("embedder", "openai:gpt-4o"), 422, "models.kind_mismatch")
    assert error["details"]["expected"] == "embedding" and error["details"]["model_type"] == "chat"
    err(put("orchestrator", "openai:text-embedding-3-small"), 422, "models.kind_mismatch")
    err(put("reranker", "openai:text-embedding-3-small"), 422, "models.kind_mismatch")
    assert put("embedder", "openai:text-embedding-3-small").status_code == 200
    assert put("reranker", "vllm:bge-reranker-v2-m3").status_code == 200  # unknown to the catalog
    # Orange's own local models are checked by their kind too; an unknown local name is refused
    assert put("reranker", "local:qwen3-reranker-0.6b").status_code == 200
    assert put("embedder", "local:qwen3-embedding-0.6b").status_code == 200
    error = err(put("embedder", "local:qwen3-reranker-0.6b"), 422, "models.kind_mismatch")
    assert error["details"]["model_type"] == "reranking"
    err(put("orchestrator", "local:qwen3-embedding-0.6b"), 422, "models.kind_mismatch")
    err(put("embedder", "local:nomic-embed"), 404, "components.unknown_model")
    error = err(
        api.put(
            "/api/models/routing",
            {"scope": "project", "workspace": ws_id, "fallbacks": {"embedder": ["openai:gpt-4o"]}},
        ),
        422,
        "models.kind_mismatch",
    )
    assert error["details"]["role"] == "embedder"


# --- indexing -----------------------------------------------------------------------------------


def test_one_watch_round_indexes_new_files_and_records_it(ow: Any, state: Any, api: Any, ws_id: str) -> None:
    (ow.workspace.paths.knowledge / "notes.md").write_text("# Plates\n\nKirchhoff plate theory.\n", encoding="utf-8")
    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    assert _layer(_status(api, ws_id), "project")["docs"] == 1
    indexed = [e for e in ow.workspace.events.read_all() if e.type == "kb.indexed"]
    assert indexed and indexed[-1].data["layer"] == "project"
    assert ow.workspace.paths.kb_lock.is_file()
    status = _status(api, ws_id)
    assert status["last_report"]["totals"] and status["stale"] == []

    # nothing changed: the next round does not index again
    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    assert len([e for e in ow.workspace.events.read_all() if e.type == "kb.indexed"]) == len(indexed)


def test_a_skill_edited_by_hand_rewrites_the_lock(ow: Any, state: Any) -> None:
    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    lock = ow.workspace.paths.kb_lock
    before = lock.read_text(encoding="utf-8")
    skill = ow.workspace.root / ".orange" / "skills" / "lab-style"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_text(
        "---\nname: lab-style\ndescription: Our notation.\n---\n\nUse bold vectors.\n", encoding="utf-8"
    )
    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    after = lock.read_text(encoding="utf-8")
    assert after != before and "lab-style" in after


def test_watching_can_be_turned_off(ow: Any, state: Any, api: Any, ws_id: str) -> None:
    _save(ow, kb={"watch": False})
    (ow.workspace.paths.knowledge / "notes.md").write_text("Shells.\n", encoding="utf-8")
    asyncio.run(knowledge.watch_once(ow, state, wait=True))
    assert _layer(_status(api, ws_id), "project")["docs"] == 0
    assert _status(api, ws_id)["watch"] is False
    refreshed = api.post("/api/kb/refresh", {"workspace": ws_id, "wait": True})
    assert refreshed.status_code == 200, refreshed.text
    assert _layer(_status(api, ws_id), "project")["docs"] == 1


def test_loose_files_are_added_and_indexed(api: Any, ws_id: str, ow: Any, tmp_path: Path) -> None:
    source = tmp_path / "notes"
    source.mkdir()
    (source / "a.md").write_text("# A\n\nTimoshenko beams.\n", encoding="utf-8")
    (source / "b.txt").write_text("Euler-Bernoulli beams.\n", encoding="utf-8")
    added = api.post("/api/kb", {"path": str(source), "scope": "project", "workspace": ws_id, "subdir": "beams"})
    assert added.status_code == 201, added.text
    body = added.json()
    assert body["kind"] == "files" and body["indexing"] is True
    assert sorted(body["files"]) == ["beams/notes/a.md", "beams/notes/b.txt"]  # the folder is kept
    report = api.post("/api/kb/refresh", {"workspace": ws_id, "wait": True})
    assert report.status_code == 200, report.text
    assert _layer(_status(api, ws_id), "project")["docs"] == 2
    single = tmp_path / "c.md"
    single.write_text("Mindlin plates.\n", encoding="utf-8")
    assert api.post("/api/kb", {"path": str(single), "scope": "project", "workspace": ws_id}).json()["files"] == [
        "c.md"
    ]


def test_refresh_in_the_background_and_rebuild(api: Any, ws_id: str, ow: Any) -> None:
    (ow.workspace.paths.knowledge / "n.md").write_text("Shells.\n", encoding="utf-8")
    started = api.post("/api/kb/refresh", {"workspace": ws_id})
    assert started.status_code == 202 and started.json() == {"started": True}
    rebuilt = api.post("/api/kb/refresh", {"workspace": ws_id, "rebuild": True, "wait": True})
    assert rebuilt.status_code == 200, rebuilt.text
    assert set(rebuilt.json()) >= {"changed", "totals", "summary", "problems"}
    assert _layer(_status(api, ws_id), "project")["docs"] == 1
    home = _status(api)
    assert home["workspace"] is None and home["embedder"]["state"] == "unset"
    assert [item["layer"] for item in home["layers"]] == ["user", "builtin"]


def test_doctor_reports_the_wired_index(api: Any, ws_id: str) -> None:
    response = api.get("/api/doctor", params={"workspace": ws_id})
    assert response.status_code == 200, response.text
    checks = [c for c in response.json()["checks"] if c["id"] == "index"]
    assert checks and all(c["status"] in ("ok", "warn") for c in checks)


# --- chat attachments (session layer) ---------------------------------------------------------


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def test_chat_attachments(api: Any, ws_id: str, ow: Any, tmp_path: Path, err: Any) -> None:
    base = f"/api/workspaces/{ws_id}/chat/thread-1/attachments"
    assert api.get(base).json()["items"] == []
    added = api.post(base, {"name": "draft.md", "content_base64": _b64(b"# Draft\n\nMITC4 shells.\n")})
    assert added.status_code == 201, added.text
    assert added.json()["name"] == "draft.md" and added.json()["indexing"] is True
    listed = api.get(base).json()
    assert [a["name"] for a in listed["items"]] == ["draft.md"]
    assert listed["limits"]["file_bytes"] == MAX_SESSION_FILE_BYTES

    error = err(api.post(base, {"name": "draft.md", "content_base64": _b64(b"other")}), 422, "kb.session_attachment_rejected")
    assert error["details"]["reason"] == "exists"
    assert api.post(base, {"name": "draft.md", "content_base64": _b64(b"other"), "overwrite": True}).status_code == 201

    local = tmp_path / "paper.txt"
    local.write_text("A local paper.\n", encoding="utf-8")
    assert api.post(base, {"path": str(local)}).json()["name"] == "paper.txt"

    err(api.post(base, {"name": "tool.exe", "content_base64": _b64(b"x")}), 422, "kb.session_attachment_rejected")
    err(api.post(base, {"name": "a.md", "content_base64": "not base64!"}), 422, "validation_failed")
    err(api.post(base, {"content_base64": _b64(b"x")}), 422, "validation_failed")
    err(api.post(base, {}), 422, "validation_failed")
    big = tmp_path / "big.md"
    big.write_bytes(b"x" * (MAX_SESSION_FILE_BYTES + 1))
    err(api.post(base, {"path": str(big)}), 422, "kb.session_attachment_rejected")
    err(api.post(base, {"path": str(tmp_path / "missing.md")}), 422, "validation_failed")
    err(api.get(f"/api/workspaces/{ws_id}/chat/bad%20id/attachments"), 422, "validation_failed")

    # the session view of the workspace knowledge base finds the attachment; the plain one does not
    view = ow.kb.with_session("thread-1")
    assert asyncio.run(view.search("local paper", k=3))[0].layer.value == "session"
    assert not [h for h in asyncio.run(ow.kb.search("local paper", k=3)) if h.layer.value == "session"]

    # mutations need the client header like every other route
    refused = api.client.delete(f"{base}/paper.txt", headers=api.headers)
    err(refused, 403, "security.client_header_missing")
    assert api.delete(f"{base}/paper.txt").status_code == 204
    err(api.delete(f"{base}/paper.txt"), 404, "not_found")
    assert api.delete(base).status_code == 204
    assert api.get(base).json()["items"] == []
    assert not (ow.workspace.paths.sessions / "kb" / "thread-1").exists()


def test_watch_once_skips_replaced_workspace_folder(ow: Any, state: Any, tmp_path: Path) -> None:
    """Finding B: watch_once must skip an open workspace whose folder now holds another project."""
    import shutil

    from orange_core.workspace import init_workspace

    other = init_workspace(tmp_path / "kb-replacement", name="Other", git=False, register=False)
    other_root = other.root
    other.close()
    (other_root / "knowledge" / "beta.md").write_text("# Beta\n\nFinite volumes.\n", encoding="utf-8")

    root = ow.workspace.root
    shutil.move(root, tmp_path / "kb-alpha-old")
    shutil.move(other_root, root)
    before = {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }

    asyncio.run(knowledge.watch_once(ow, state, wait=True))

    after = {
        str(p.relative_to(root)): p.read_bytes()
        for p in root.rglob("*")
        if p.is_file()
    }
    assert after == before
