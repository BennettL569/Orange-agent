"""Workspace budgets for remote embedding and reranking requests (offline fake services)."""

from __future__ import annotations

import base64
import json
import struct
import time
from dataclasses import replace
from datetime import date
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from orange_core.budget import RequestMeter, request_metering
from orange_core.config import AppConfig, ModelPrice, ProviderConfig
from orange_core.errors import BudgetExceeded, PriceUnknown
from orange_core.events import Actor
from orange_core.explore.contracts import ExploreParams
from orange_core.explore.pipelines import _round_context_and_knowledge, explore_pipeline
from orange_core.explore.testing import (
    DoubleExecJobContext,
    RecordingJobContext,
    ReplayJobContext,
    make_demo_services,
)
from orange_core.i18n import error_message, t
from orange_core.kb.model import Hit, KbLayer
from orange_core.kb.service import KnowledgeBase
from orange_core.literature.testing import FakeLiteratureService
from orange_core.models.catalog import ModelOverride
from orange_core.runtime_api import (
    ApiProtocol,
    CallAttribution,
    ModelRef,
    ModelUnavailable,
    ResolvedProvider,
    RuntimeFailure,
)
from orange_core.testing import FakeRuntime
from orange_core.venues.loader import VenueRegistry
from orange_core.venues.similarity import venue_scope_similarity
from orange_core.workspace import Workspace
from orange_runtime.embeddings import (
    HashEmbeddingModel,
    PydanticAIEmbedder,
    build_embedding_model,
    probe_dimensions,
)
from orange_runtime.limits import ProviderLimiterRegistry
from orange_runtime.rerankers import HttpReranker
from orange_runtime.testing import FakeResolver
from orange_runtime.usage import estimate_tokens
from pydantic_ai import ModelHTTPError
from pydantic_ai.embeddings import EmbeddingResult
from pydantic_ai.usage import RequestUsage


class FakeEmbeddingModel(HashEmbeddingModel):
    def __init__(
        self,
        *,
        tokens: int = 100,
        no_usage: bool = False,
        wrong_dimensions: bool = False,
        fail: Exception | None = None,
    ) -> None:
        super().__init__(4, name="embed")
        self.tokens = tokens
        self.no_usage = no_usage
        self.wrong_dimensions = wrong_dimensions
        self.fail = fail
        self.batches: list[int] = []

    @property
    def system(self) -> str:
        return "remote"

    async def embed(self, inputs: Any, *, input_type: Any, settings: Any = None) -> EmbeddingResult:
        texts = inputs if isinstance(inputs, list) else [inputs]
        self.batches.append(len(texts))
        if self.fail is not None:
            raise self.fail
        result = await super().embed(inputs, input_type=input_type, settings=settings)
        result.usage = RequestUsage() if self.no_usage else RequestUsage(input_tokens=self.tokens)
        if self.wrong_dimensions:
            result.embeddings = [vector[:-1] for vector in result.embeddings]
        return result


def _meter(
    workspace: Workspace,
    role: str,
    *,
    local: bool = False,
    prices: dict[str, ModelPrice] | None = None,
) -> tuple[RequestMeter, FakeResolver]:
    base_url = "http://127.0.0.1:8000/v1" if local else "https://relay.invalid/v1"
    provider = ProviderConfig(
        kind="openai-compatible",
        base_url=base_url,
        self_hosted=local,
        self_hosted_host="127.0.0.1" if local else None,
        model_prices=(
            prices
            if prices is not None
            else {
                "embed": ModelPrice(input=2, output=0),
                "rank": ModelPrice(input=3, output=0),
            }
        ),
    )
    app = AppConfig(providers={"remote": provider})
    resolver = FakeResolver(
        {
            "remote": ResolvedProvider(
                id="remote", protocol=ApiProtocol.OPENAI_CHAT, base_url=base_url, api_key=None
            )
        },
        allow_any=False,
    )
    meter = RequestMeter(
        workspace,
        attribution=CallAttribution(role=role, workspace_id=workspace.id, stage="kb"),
        prompt_ref=None,
        app_config=app,
    )
    return meter, resolver


def _embedder(
    meter: RequestMeter,
    resolver: FakeResolver,
    model: FakeEmbeddingModel,
    *,
    ref: str = "remote:embed",
    batch_size: int = 2,
    limiters: ProviderLimiterRegistry | None = None,
) -> PydanticAIEmbedder:
    return PydanticAIEmbedder(
        ModelRef.parse(ref),
        resolver,
        dimensions=4,
        batch_size=batch_size,
        model_factory=lambda r, p: model,
        limiters=limiters,
        meter=meter,
    )


def _reranker(
    meter: RequestMeter,
    resolver: FakeResolver,
    response: httpx.Response,
    calls: list[httpx.Request],
    *,
    ref: str = "remote:rank",
    limiters: ProviderLimiterRegistry | None = None,
) -> HttpReranker:
    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return response

    return HttpReranker(
        ModelRef.parse(ref),
        resolver,
        transport=httpx.MockTransport(answer),
        limiters=limiters,
        meter=meter,
    )


def _charges(workspace: Workspace) -> list[Any]:
    return [event for event in workspace.events.iter_events(0) if event.type == "budget.charged"]


async def test_embedder_charges_each_batch_with_job_attribution(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=100)
    embedder = _embedder(meter, resolver, model)
    attribution = CallAttribution(
        role="venue_assessor", workspace_id=workspace.id, job_id="J0001", point_id="P0001", stage="venue_assess"
    )
    with request_metering(attribution, idem="J0001:a0:v0:venue:0"):
        vectors = await embedder.embed(["first", "second", "third"])
    assert len(vectors) == 3 and model.batches == [2, 1]
    events = _charges(workspace)
    assert len(events) == 2
    for event in events:
        assert event.data["role"] == "embedder"
        assert event.data["model"] == "remote:embed"
        assert event.data["input_tokens"] == 100
        assert event.data["output_tokens"] == 0
        assert event.data["requests"] == 1
        assert event.data["cost_usd"] == pytest.approx(100 * 2 / 1_000_000)
        assert not event.data.get("usage_estimated", False)
        assert event.data["job_id"] == "J0001"
        assert event.data["point_id"] == "P0001"
        assert event.data["stage"] == "venue_assess"
        assert event.idem.startswith("budget.charged:J0001:a0:v0:venue:0:embedder:remote:embed:")


async def test_explore_context_attributes_its_embedding_to_the_job(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=10)
    embedder = _embedder(meter, resolver, model)

    class SearchingKB:
        def __init__(self, remote: PydanticAIEmbedder) -> None:
            self.embedder = remote

        async def search(self, query: str, k: int = 8, filters: Any = None) -> list[Any]:
            await self.embedder.embed(["passage"])
            return []

    services = make_demo_services(workspace, kb=SearchingKB(embedder))
    context = await _round_context_and_knowledge(
        services,
        {"job_id": "J0001", "stage": "explore", "idem": "J0001:a0:r1:context"},
    )
    assert context["knowledge"] == "none"
    [event] = _charges(workspace)
    assert event.data["role"] == "embedder"
    assert event.data["job_id"] == "J0001" and event.data["stage"] == "explore"
    assert event.idem == "budget.charged:J0001:a0:r1:context:embedder:remote:embed:0"


async def test_embedder_estimates_missing_usage(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(no_usage=True)
    texts = ["hello world", "研究方向"]
    await _embedder(meter, resolver, model).embed(texts)
    [event] = _charges(workspace)
    expected = estimate_tokens(texts)
    assert event.data["input_tokens"] == expected
    assert event.data["usage_estimated"] is True
    assert event.data["cost_usd"] == pytest.approx(expected * 2 / 1_000_000)


async def test_self_hosted_embedding_and_reranking_are_free(workspace: Workspace) -> None:
    workspace.config.budget.project_limit = 0
    meter, resolver = _meter(workspace, "embedder", local=True)
    model = FakeEmbeddingModel()
    vectors = await _embedder(meter, resolver, model, ref="remote:unknown").embed(["local"])
    assert len(vectors) == 1 and model.batches == [1]

    rerank_meter, rerank_resolver = _meter(workspace, "reranker", local=True)
    calls: list[httpx.Request] = []
    response = httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]})
    reranker = _reranker(rerank_meter, rerank_resolver, response, calls, ref="remote:unknown")
    assert await reranker.rerank("q", ["doc"]) == [1.0]
    assert len(calls) == 1 and _charges(workspace) == []


async def test_unknown_price_uses_the_chat_error_before_sending(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel()
    with pytest.raises(PriceUnknown) as info:
        await _embedder(meter, resolver, model, ref="remote:unknown").embed(["text"])
    command = "orange provider price remote unknown --input X --output Y"
    assert info.value.message == error_message(
        PriceUnknown.code, model="remote:unknown", provider="remote", command=command
    )
    assert model.batches == []

    rerank_meter, rerank_resolver = _meter(workspace, "reranker")
    calls: list[httpx.Request] = []
    reranker = _reranker(
        rerank_meter,
        rerank_resolver,
        httpx.Response(200, json={"results": []}),
        calls,
        ref="remote:unknown",
    )
    with pytest.raises(PriceUnknown):
        await reranker.rerank("q", ["doc"])
    assert calls == [] and _charges(workspace) == []


async def test_budget_limit_stops_before_the_next_batch(workspace: Workspace) -> None:
    workspace.config.budget.project_limit = 1
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=1_000_000)
    embedder = _embedder(meter, resolver, model, batch_size=1)
    with pytest.raises(BudgetExceeded) as info:
        await embedder.embed(["first", "second"])
    assert info.value.code == "budget.exceeded"
    assert model.batches == [1]
    assert len(_charges(workspace)) == 1


async def test_failed_embedding_charges_only_reported_usage(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=12, wrong_dimensions=True)
    with pytest.raises(RuntimeFailure):
        await _embedder(meter, resolver, model).embed(["text"])
    [event] = _charges(workspace)
    assert event.data["failed"] is True and event.data["input_tokens"] == 12

    reported_failure = FakeEmbeddingModel(
        fail=ModelHTTPError(
            status_code=503, model_name="embed", body={"usage": {"prompt_tokens": 9}}
        )
    )
    with pytest.raises(ModelUnavailable):
        await _embedder(meter, resolver, reported_failure).embed(["text"])
    assert len(_charges(workspace)) == 2
    assert _charges(workspace)[-1].data["failed"] is True
    assert _charges(workspace)[-1].data["input_tokens"] == 9

    failing = FakeEmbeddingModel(fail=ModelHTTPError(status_code=503, model_name="embed", body="down"))
    with pytest.raises(ModelUnavailable):
        await _embedder(meter, resolver, failing).embed(["text"])
    assert len(_charges(workspace)) == 2


async def test_unknown_price_stops_an_explicit_index_build_with_its_error(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel()
    embedder = _embedder(meter, resolver, model, ref="remote:unknown")
    (workspace.paths.knowledge / "note.md").write_text("# Note\n\nA knowledge passage.\n", encoding="utf-8")
    kb = KnowledgeBase(workspace, embedder=embedder, fts_backend="python")
    with pytest.raises(PriceUnknown):
        await kb.refresh(["project"])
    assert model.batches == [] and _charges(workspace) == []


async def test_exhausted_budget_stops_an_explicit_index_build(workspace: Workspace) -> None:
    workspace.config.budget.project_limit = 0
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel()
    embedder = _embedder(meter, resolver, model)
    (workspace.paths.knowledge / "note.md").write_text("# Note\n\nA knowledge passage.\n", encoding="utf-8")
    kb = KnowledgeBase(workspace, embedder=embedder, fts_backend="python")
    with pytest.raises(BudgetExceeded):
        await kb.refresh(["project"])
    assert model.batches == [] and _charges(workspace) == []


async def test_dimension_probe_is_charged(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=5)
    dimensions = await probe_dimensions(
        ModelRef.parse("remote:embed"), resolver, model_factory=lambda r, p: model, meter=meter
    )
    assert dimensions == 4
    [event] = _charges(workspace)
    assert event.data["role"] == "embedder" and event.data["input_tokens"] == 5


async def test_reranker_charges_reported_and_estimated_usage(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "reranker")
    calls: list[httpx.Request] = []
    response = httpx.Response(
        200,
        json={
            "model": "rank",
            "usage": {"prompt_tokens": 40},
            "results": [{"index": 0, "relevance_score": 1.0}],
        },
    )
    reranker = _reranker(meter, resolver, response, calls)
    assert await reranker.rerank("q", ["doc"]) == [1.0]
    [reported] = _charges(workspace)
    assert reported.data["role"] == "reranker"
    assert reported.data["model"] == "remote:rank"
    assert reported.data["input_tokens"] == 40
    assert reported.data["cost_usd"] == pytest.approx(40 * 3 / 1_000_000)

    estimated_calls: list[httpx.Request] = []
    no_usage = httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]})
    estimated = _reranker(meter, resolver, no_usage, estimated_calls)
    await estimated.rerank("query", ["document"])
    _, estimated_event = _charges(workspace)
    assert estimated_event.data["input_tokens"] == estimate_tokens(["query", "document"])
    assert estimated_event.data["usage_estimated"] is True


async def test_failed_rerank_charges_usage_and_optional_reranking_continues(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "reranker")
    calls: list[httpx.Request] = []
    response = httpx.Response(
        500,
        json={
            "usage": {"prompt_tokens": 8},
            "results": [],
        },
    )
    reranker = _reranker(meter, resolver, response, calls)
    with pytest.raises(ModelUnavailable):
        await reranker.rerank("q", ["doc"])
    [event] = _charges(workspace)
    assert event.data["failed"] is True and event.data["input_tokens"] == 8

    unknown_meter, unknown_resolver = _meter(workspace, "reranker")
    unknown_calls: list[httpx.Request] = []
    unknown = _reranker(
        unknown_meter,
        unknown_resolver,
        httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]}),
        unknown_calls,
        ref="remote:unknown",
    )
    hits = [
        Hit(
            doc_id="project:note.md",
            chunk_id="c1",
            text="passage",
            score=1.0,
            source_path="/workspace/knowledge/note.md",
            layer=KbLayer.PROJECT,
        )
    ]
    owner = SimpleNamespace(reranker=unknown)
    assert await KnowledgeBase._rerank(owner, "q", hits) is hits  # type: ignore[arg-type]
    assert unknown_calls == []


class _Literature:
    def source(self, name: str) -> object:
        return object()

    async def venue_source(self, query: str) -> tuple[dict[str, Any], None]:
        return {"id": "https://openalex.org/S148709879"}, None

    async def source_works(
        self, source_id: str, *, filters: Any = None, limit: int = 50, sort: Any = None
    ) -> list[dict[str, Any]]:
        rows = []
        for i in range(6):
            text = f"Paper {i} about neural operators for turbulent flow"
            rows.append(
                {
                    "id": f"https://openalex.org/W{i}",
                    "title": text,
                    "abstract_inverted_index": {word: [j] for j, word in enumerate(text.split())},
                    "cited_by_count": 100 - i,
                }
            )
        return rows


async def test_optional_venue_similarity_continues_without_a_priced_embedder(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel()
    embedder = _embedder(meter, resolver, model, ref="remote:unknown")
    profile = VenueRegistry().get("venue/jcp")
    result = await venue_scope_similarity(
        profile,
        {"title": "Neural operator surrogates", "problem": "Turbulent flow prediction."},
        literature=_Literature(),  # type: ignore[arg-type]
        embedder=embedder,
        today=date(2026, 12, 4),
    )
    assert result is None and model.batches == []


async def test_real_pipeline_replays_context_without_repeating_requests_or_charges(
    workspace: Workspace,
) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=10)
    embedder = _embedder(meter, resolver, model)

    class SearchingKB:
        async def search(self, query: str, k: int = 8, filters: Any = None) -> list[Any]:
            await embedder.embed(["passage"])
            return []

    services = make_demo_services(workspace, kb=SearchingKB())
    services.direction.set_text(
        "Problem: improve retrieval robustness; data: NQ; metric: exact match; compute: one GPU.",
        expected_revision=0,
        actor=Actor.user(),
    )
    job = services.jobs.create("explore", {}, actor=Actor.user())
    params = ExploreParams(job_id=job.id, max_rounds=1)
    recording = RecordingJobContext(services, job.id, answer=lambda q: "1")
    first = await explore_pipeline(recording, services, params)
    assert first.outcome == "done"
    charges_before = len(_charges(workspace))
    embedding_charges = [event for event in _charges(workspace) if event.data["role"] == "embedder"]
    assert model.batches == [1] and len(embedding_charges) == 1

    # A pre-embedding recording has no knowledge key in its real r1:context result.
    records = []
    for kind, name, value in recording.records:
        if kind == "step" and name == "r1:context":
            value = {key: item for key, item in value.items() if key != "knowledge"}
        records.append((kind, name, value))

    class ForbiddenKB:
        async def search(self, *args: Any, **kwargs: Any) -> list[Any]:
            raise AssertionError("knowledge search executed during replay")

    dead = make_demo_services(
        workspace,
        runtime=FakeRuntime(),
        literature=FakeLiteratureService([]),
        kb=ForbiddenKB(),
    )
    replay = ReplayJobContext(records, job.id, workspace.id)
    second = await explore_pipeline(replay, dead, params)
    assert second.model_dump() == first.model_dump()
    assert replay.steps == recording.steps and replay.exhausted
    assert model.batches == [1] and len(_charges(workspace)) == charges_before


async def test_crash_reexecution_with_a_fresh_embedder_records_the_resent_paid_request(
    workspace: Workspace,
) -> None:
    class RestartingKB:
        def __init__(self) -> None:
            self.models: list[FakeEmbeddingModel] = []

        async def search(self, query: str, k: int = 8, filters: Any = None) -> list[Any]:
            meter, resolver = _meter(workspace, "embedder")
            model = FakeEmbeddingModel(tokens=10)
            self.models.append(model)
            await _embedder(meter, resolver, model).embed(["passage"])
            return []

    kb = RestartingKB()
    services = make_demo_services(workspace, kb=kb)
    context = DoubleExecJobContext(services, "J0001")
    await context.step(
        "r1:context",
        _round_context_and_knowledge,
        services,
        {"job_id": "J0001", "stage": "explore", "idem": "J0001:a0:r1:context"},
    )
    assert [model.batches for model in kb.models] == [[1], [1]]
    events = _charges(workspace)
    base = "budget.charged:J0001:a0:r1:context:embedder:remote:embed:0"
    assert [event.idem for event in events] == [base, f"{base}#attempt1"]
    assert "attempt" not in events[0].data and events[1].data["attempt"] == 1


async def test_auto_refresh_does_not_inherit_the_callers_job_or_step(workspace: Workspace) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=10)
    kb = KnowledgeBase(
        workspace,
        embedder=_embedder(meter, resolver, model),
        fts_backend="python",
        auto_refresh=True,
    )
    (workspace.paths.knowledge / "note.md").write_text("A background indexing passage.\n", encoding="utf-8")
    attribution = CallAttribution(
        role="explorer", workspace_id=workspace.id, job_id="J0001", point_id="P0001", stage="explore"
    )
    with request_metering(attribution, idem="J0001:a0:r1:context"):
        assert await kb.search("background indexing", k=1)
    events = _charges(workspace)
    assert len(events) == 2
    refresh, query = events
    assert refresh.data["stage"] == "kb" and refresh.data["job_id"] is None
    assert refresh.data["point_id"] is None and refresh.idem is None
    assert query.data["stage"] == "explore" and query.data["job_id"] == "J0001"
    assert query.data["point_id"] == "P0001"
    assert query.idem == "budget.charged:J0001:a0:r1:context:embedder:remote:embed:0"


@pytest.mark.parametrize("refusal", ["price", "budget"])
async def test_background_indexing_keeps_keywords_and_catches_up_without_reingesting(
    workspace: Workspace, refusal: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    if refusal == "budget":
        workspace.config.budget.project_limit = 0
    meter, resolver = _meter(workspace, "embedder", prices={} if refusal == "price" else None)
    model = FakeEmbeddingModel(tokens=10)
    kb = KnowledgeBase(
        workspace,
        embedder=_embedder(meter, resolver, model),
        fts_backend="python",
        auto_refresh=True,
    )
    (workspace.paths.knowledge / "note.md").write_text("# Note\n\nA knowledge passage.\n", encoding="utf-8")

    report = await kb.refresh_if_needed(wait_s=None)
    assert report is not None and model.batches == []
    project = next(layer for layer in report.layers if layer.layer is KbLayer.PROJECT)
    assert project.added == ["note.md"] and project.vectors_pending == ["note.md"]
    assert project.embed_failed is not None
    reason = "price_unknown" if refusal == "price" else "budget_exceeded"
    assert project.embed_failed.args["reason"] == reason
    localized = project.embed_failed.localized("en").lower()
    assert ("price" if refusal == "price" else "budget") in localized
    assert kb.last_error is None
    assert await kb.grep("knowledge passage")
    # Refused for hours: still tried again within minutes, so a fixed price or budget is noticed soon.
    kb._retries[KbLayer.PROJECT] = replace(kb._retries[KbLayer.PROJECT], attempts=20, at=0.0)
    await kb.refresh_if_needed(wait_s=None)
    assert model.batches == []
    assert kb.next_retry_at is not None and kb.next_retry_at - time.time() <= 300

    if refusal == "budget":
        workspace.config.budget.project_limit = 1
    fixed_meter, fixed_resolver = _meter(workspace, "embedder")
    fixed_model = FakeEmbeddingModel(tokens=10)
    kb.update_models(embedder=_embedder(fixed_meter, fixed_resolver, fixed_model), reranker=None)

    def no_ingest(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("vector catch-up read the source file again")

    monkeypatch.setattr("orange_core.kb.retriever.ingest_file", no_ingest)
    fixed = await kb.refresh(["project"])
    project = next(layer for layer in fixed.layers if layer.layer is KbLayer.PROJECT)
    assert project.vectors_added == ["note.md"] and project.vectors_pending == []
    assert project.updated == [] and fixed_model.batches == [1]


async def test_budget_exhaustion_degrades_outside_jobs_and_pauses_a_real_job_step(
    workspace: Workspace,
) -> None:
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel(tokens=10)
    kb = KnowledgeBase(
        workspace,
        embedder=_embedder(meter, resolver, model),
        fts_backend="python",
    )
    (workspace.paths.knowledge / "note.md").write_text("A keyword passage.\n", encoding="utf-8")
    await kb.refresh(["project"])
    workspace.config.budget.project_limit = 0

    hits = await kb.search("keyword", k=1)
    assert hits and hits[0].matched_by == ["bm25"]
    assert model.batches == [1]

    attribution = CallAttribution(
        role="explorer", workspace_id=workspace.id, job_id="J0001", stage="explore"
    )
    services = make_demo_services(workspace, kb=kb)
    services.direction.set_text("Retrieval robustness", expected_revision=0, actor=Actor.user())
    recording = RecordingJobContext(services, "J0001")
    with pytest.raises(BudgetExceeded):
        await recording.step(
            "r1:context",
            _round_context_and_knowledge,
            services,
            {"job_id": "J0001", "stage": "explore", "idem": "J0001:a0:r1:context"},
        )
    assert recording.records[0][0] == "error"

    rerank_meter, rerank_resolver = _meter(workspace, "reranker")
    calls: list[httpx.Request] = []
    reranker = _reranker(
        rerank_meter,
        rerank_resolver,
        httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]}),
        calls,
    )
    owner = SimpleNamespace(reranker=reranker)
    assert await KnowledgeBase._rerank(owner, "q", hits) is hits  # type: ignore[arg-type]
    assert calls == []
    with request_metering(attribution, idem="J0001:a0:r1:context"):
        with pytest.raises(BudgetExceeded):
            await KnowledgeBase._rerank(owner, "q", hits)  # type: ignore[arg-type]


async def test_venue_budget_exhaustion_skips_outside_a_job_and_propagates_inside(
    workspace: Workspace,
) -> None:
    workspace.config.budget.project_limit = 0
    meter, resolver = _meter(workspace, "embedder")
    model = FakeEmbeddingModel()
    embedder = _embedder(meter, resolver, model)
    profile = VenueRegistry().get("venue/jcp")
    point = {"title": "Neural operator surrogates", "problem": "Turbulent flow prediction."}
    assert await venue_scope_similarity(
        profile,
        point,
        literature=_Literature(),  # type: ignore[arg-type]
        embedder=embedder,
        today=date(2026, 12, 4),
    ) is None
    attribution = CallAttribution(
        role="venue_assessor", workspace_id=workspace.id, job_id="J0001", stage="venue_assess"
    )
    with request_metering(attribution, idem="J0001:a0:v0:venue:0"):
        with pytest.raises(BudgetExceeded):
            await venue_scope_similarity(
                profile,
                point,
                literature=_Literature(),  # type: ignore[arg-type]
                embedder=embedder,
                today=date(2026, 12, 4),
            )
    assert model.batches == []


async def test_request_numbers_are_shared_by_model_instances_in_one_metering_context(
    workspace: Workspace,
) -> None:
    embed_meter, embed_resolver = _meter(workspace, "embedder")
    embedders = [
        _embedder(embed_meter, embed_resolver, FakeEmbeddingModel(tokens=10)),
        _embedder(embed_meter, embed_resolver, FakeEmbeddingModel(tokens=10)),
    ]
    rank_meter, rank_resolver = _meter(workspace, "reranker")
    calls: list[httpx.Request] = []
    rerankers = [
        _reranker(
            rank_meter,
            rank_resolver,
            httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]}),
            calls,
        )
        for _ in range(2)
    ]
    attribution = CallAttribution(
        role="explorer", workspace_id=workspace.id, job_id="J0001", stage="explore"
    )
    with request_metering(attribution, idem="J0001:a0:r1:context"):
        await embedders[0].embed(["first"])
        await rerankers[0].rerank("q", ["first"])
        await embedders[1].embed(["second"])
        await rerankers[1].rerank("q", ["second"])
    base = "budget.charged:J0001:a0:r1:context"
    assert [event.idem for event in _charges(workspace)] == [
        f"{base}:embedder:remote:embed:0",
        f"{base}:reranker:remote:rank:1",
        f"{base}:embedder:remote:embed:2",
        f"{base}:reranker:remote:rank:3",
    ]


async def test_embedding_ignores_an_empty_served_name_and_prices_an_unknown_alias_as_requested(
    workspace: Workspace,
) -> None:
    meter, resolver = _meter(workspace, "embedder")
    empty = FakeEmbeddingModel(tokens=10)
    empty._name = "   "
    await _embedder(meter, resolver, empty).embed(["text"])
    alias = FakeEmbeddingModel(tokens=10)
    alias._name = "served-alias"
    await _embedder(meter, resolver, alias).embed(["text"])
    empty_event, alias_event = _charges(workspace)
    assert empty_event.data["model"] == "remote:embed"
    assert empty_event.data["cost_usd"] == pytest.approx(20 / 1_000_000)
    assert alias_event.data["model"] == "remote:served-alias"
    assert alias_event.data["requested_model"] == "remote:embed"
    assert alias_event.data["cost_usd"] == pytest.approx(20 / 1_000_000)


async def test_reranker_ignores_an_empty_served_name_and_prices_an_unknown_alias_as_requested(
    workspace: Workspace,
) -> None:
    meter, resolver = _meter(workspace, "reranker")
    calls: list[httpx.Request] = []
    for served_name in ("", "served-alias"):
        response = httpx.Response(
            200,
            json={
                "model": served_name,
                "usage": {"prompt_tokens": 10},
                "results": [{"index": 0, "relevance_score": 1.0}],
            },
        )
        reranker = _reranker(meter, resolver, response, calls)
        assert await reranker.rerank("q", ["doc"]) == [1.0]
    empty_event, alias_event = _charges(workspace)
    assert empty_event.data["model"] == "remote:rank"
    assert empty_event.data["cost_usd"] == pytest.approx(30 / 1_000_000)
    assert alias_event.data["model"] == "remote:served-alias"
    assert alias_event.data["requested_model"] == "remote:rank"
    assert alias_event.data["cost_usd"] == pytest.approx(30 / 1_000_000)


@pytest.mark.parametrize(
    ("extra", "tokens", "estimated"),
    [
        ({"usage": {"total_tokens": 13}}, 13, False),
        ({"meta": {"tokens": {"input_tokens": 17}}}, 17, False),
        ({"usage": {"input_tokens": None, "prompt_tokens": 40}}, 40, False),
        ({"usage": {"prompt_tokens": "bad"}}, None, True),
        ({"usage": {"prompt_tokens": 5, "cost": True}}, 5, False),
    ],
)
async def test_reranker_usage_variants_never_lose_a_paid_result(
    workspace: Workspace, extra: dict[str, Any], tokens: int | None, estimated: bool
) -> None:
    meter, resolver = _meter(workspace, "reranker")
    calls: list[httpx.Request] = []
    payload = {"results": [{"index": 0, "relevance_score": 1.0}], **extra}
    reranker = _reranker(meter, resolver, httpx.Response(200, json=payload), calls)
    assert await reranker.rerank("q", ["doc"]) == [1.0]
    [event] = _charges(workspace)
    assert event.data.get("usage_estimated", False) is estimated
    assert event.data["input_tokens"] == (estimate_tokens(["q", "doc"]) if tokens is None else tokens)
    assert event.data["cost_usd"] == pytest.approx(event.data["input_tokens"] * 3 / 1_000_000)


async def test_malformed_embedding_usage_is_estimated_after_the_paid_answer(
    workspace: Workspace,
) -> None:
    class MalformedUsage(FakeEmbeddingModel):
        async def embed(self, inputs: Any, *, input_type: Any, settings: Any = None) -> EmbeddingResult:
            result = await super().embed(inputs, input_type=input_type, settings=settings)
            result.usage = RequestUsage(input_tokens="bad")  # type: ignore[arg-type]
            return result

    meter, resolver = _meter(workspace, "embedder")
    model = MalformedUsage()
    vectors = await _embedder(meter, resolver, model).embed(["paid text"])
    assert len(vectors) == 1
    [event] = _charges(workspace)
    assert event.data["usage_estimated"] is True
    assert event.data["input_tokens"] == estimate_tokens(["paid text"])


@pytest.mark.parametrize(
    "usage",
    [
        {},
        {"usage": None},
        {"usage": {"total_tokens": 100}},
        {"usage": {"prompt_tokens": "malformed", "total_tokens": "malformed"}},
        {"usage": {"prompt_tokens": 100, "total_tokens": 100}},
    ],
)
async def test_real_openai_embedding_success_usage_is_never_lost(
    workspace: Workspace, usage: dict[str, Any]
) -> None:
    import httpx2

    calls: list[httpx2.Request] = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        calls.append(request)
        vector: Any = [0.25, 0.75]
        if json.loads(request.content).get("encoding_format") == "base64":  # what the SDK asks OpenAI for
            vector = base64.b64encode(struct.pack("<2f", *vector)).decode()
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "data": [{"object": "embedding", "index": 0, "embedding": vector}],
                "model": "embed",
                **usage,
            },
        )

    def factory(ref: ModelRef, provider: ResolvedProvider) -> Any:
        model = build_embedding_model(ref, provider)
        model._provider.client._client._transport = httpx2.MockTransport(answer)  # type: ignore[attr-defined]
        return model

    meter, resolver = _meter(workspace, "embedder")
    embedder = PydanticAIEmbedder(
        ModelRef.parse("remote:embed"),
        resolver,
        dimensions=2,
        model_factory=factory,
        meter=meter,
    )
    vectors = await embedder.embed(["paid text"])
    assert vectors == [[0.25, 0.75]] and len(calls) == 1
    [event] = _charges(workspace)
    reported = usage.get("usage")
    counted = isinstance(reported, dict) and reported.get("prompt_tokens") == 100
    expected = 100 if counted else estimate_tokens(["paid text"])
    assert event.data["input_tokens"] == expected
    assert event.data["cost_usd"] == pytest.approx(expected * 2 / 1_000_000)
    assert event.data.get("usage_estimated", False) is not counted


async def test_real_openai_embedding_error_accounting_and_retries_are_unchanged(
    workspace: Workspace,
) -> None:
    import httpx2

    def answer(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(400, json={"error": {"message": "bad request"}, "usage": {"total_tokens": 45}})

    def factory(ref: ModelRef, provider: ResolvedProvider) -> Any:
        model = build_embedding_model(ref, provider)
        assert model._provider.client.max_retries == 2  # type: ignore[attr-defined]
        model._provider.client._client._transport = httpx2.MockTransport(answer)  # type: ignore[attr-defined]
        return model

    meter, resolver = _meter(workspace, "embedder")
    embedder = PydanticAIEmbedder(
        ModelRef.parse("remote:embed"),
        resolver,
        dimensions=2,
        model_factory=factory,
        meter=meter,
    )
    with pytest.raises(ModelUnavailable):
        await embedder.embed(["text"])
    assert _charges(workspace) == []


@pytest.mark.parametrize("incomplete_alias", [False, True])
async def test_unpriced_served_alias_with_a_reported_zero_cost_uses_the_requested_price(
    workspace: Workspace, incomplete_alias: bool
) -> None:
    meter, resolver = _meter(workspace, "reranker")
    if incomplete_alias:  # ~/.orange/models.toml has only an output price for it
        override = ModelOverride.model_validate(
            {"provider": "remote", "id": "served-alias", "cost": {"output": 5}}
        )
        meter.catalog._overrides[("remote", "served-alias")] = override
    calls: list[httpx.Request] = []
    response = httpx.Response(
        200,
        json={
            "model": "served-alias",
            "usage": {"prompt_tokens": 100, "cost": 0},
            "results": [{"index": 0, "relevance_score": 1.0}],
        },
    )
    reranker = _reranker(meter, resolver, response, calls)
    assert await reranker.rerank("q", ["doc"]) == [1.0]
    [event] = _charges(workspace)
    assert event.data["model"] == "remote:served-alias"
    assert event.data["requested_model"] == "remote:rank"
    assert event.data["cost_usd"] == pytest.approx(100 * 3 / 1_000_000)


@pytest.mark.parametrize("refusal", ["price", "budget"])
async def test_price_and_budget_refusals_take_no_request_limiter_slot(
    workspace: Workspace, refusal: str
) -> None:
    if refusal == "budget":
        workspace.config.budget.project_limit = 0
    meter, resolver = _meter(workspace, "embedder", prices={} if refusal == "price" else None)
    rank_meter, _ = _meter(workspace, "reranker", prices={} if refusal == "price" else None)
    resolver.providers["remote"] = resolver.providers["remote"].model_copy(
        update={"requests_per_minute": 1}
    )
    registry = ProviderLimiterRegistry()
    model = FakeEmbeddingModel()
    embedder = _embedder(meter, resolver, model, limiters=registry)
    calls: list[httpx.Request] = []
    reranker = _reranker(
        rank_meter,
        resolver,
        httpx.Response(200, json={"results": [{"index": 0, "relevance_score": 1.0}]}),
        calls,
        limiters=registry,
    )
    error = PriceUnknown if refusal == "price" else BudgetExceeded
    with pytest.raises(error):
        await embedder.embed(["text"])
    with pytest.raises(error):
        await reranker.rerank("q", ["doc"])
    with pytest.raises(error):
        await probe_dimensions(
            ModelRef.parse("remote:embed"),
            resolver,
            model_factory=lambda r, p: model,
            limiters=registry,
            meter=meter,
        )
    limiter = registry.get("remote")
    assert limiter is not None and not limiter._starts
    assert model.batches == [] and calls == []


def test_kb_budget_stage_has_localized_names() -> None:
    assert t("cli.budget.stage.kb", "en") == "Knowledge base"
    assert t("cli.budget.stage.kb", "zh-CN") == "知识库"
