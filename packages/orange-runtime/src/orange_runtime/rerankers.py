"""Rerankers implementing :class:`orange_core.runtime_api.Reranker` (plan §D8: BM25 + vectors + RRF, then a
reranker; §5.7 ``reranker`` role).

:class:`HttpReranker` calls the de-facto standard rerank endpoint served by vLLM (``--task score``),
Jina, Xinference and LocalAI (Orange's own local Qwen3-Reranker, ``local:qwen3-reranker-0.6b``, runs in
its optional component instead: ``orange_core.components.local_models.LocalReranker``; both are built by
:func:`orange_runtime.embeddings.build_reranker`)::

    POST {base_url}/rerank
    {"model": "<model>", "query": "...", "documents": ["...", ...], "top_n": <n>}
    → {"results": [{"index": 0, "relevance_score": 0.93}, ...]}

(``score`` is accepted for ``relevance_score``.) The provider is resolved with the same
:class:`~orange_core.runtime_api.ProviderResolver` and credential rules as every other model: its
``base_url`` (an OpenAI-protocol server, e.g. ``http://127.0.0.1:8000/v1``) and API key — never the
environment. Anthropic and Gemini have no rerank API (``ModelUnavailable``, reason ``no_rerank``).
Every request holds a slot of the provider's process-wide request limiter (:mod:`orange_runtime.limits`:
``[providers.<id>] max_concurrent`` / ``requests_per_minute``), shared with the chat and embedding models
of the same provider.

Provider failures raise :class:`~orange_core.runtime_api.ModelUnavailable`; the knowledge base then keeps
its fused order (:meth:`orange_core.kb.service.KnowledgeBase.search`). With a workspace
:class:`~orange_core.budget.RequestMeter`, every remote request is checked before entering the limiter and
charged. Optional callers continue without reranking on unknown prices everywhere and on budget exhaustion
outside durable jobs; a durable job receives ``BudgetExceeded``. Local and self-hosted models are free.
"""

from __future__ import annotations

import math
from typing import Any

import httpx
from orange_core.budget import RequestMeter
from orange_core.runtime_api import (
    ApiProtocol,
    ModelRef,
    ModelUnavailable,
    ProviderResolver,
    ResolvedProvider,
)
from orange_core.secrets import redact
from pydantic_ai.usage import RequestUsage

from orange_runtime.limits import ProviderLimiterRegistry, global_provider_limiters
from orange_runtime.usage import request_usage_from_json, text_usage

__all__ = ["HttpReranker", "check_rerank_provider"]

_TIMEOUT_S = 30.0


def check_rerank_provider(ref: ModelRef, provider: ResolvedProvider) -> None:
    """Raise :class:`ModelUnavailable` (``no_rerank``) when ``provider`` cannot serve a rerank API."""
    protocol = ApiProtocol(provider.protocol)
    if protocol not in (ApiProtocol.OPENAI_CHAT, ApiProtocol.OPENAI_RESPONSES) or not provider.base_url:
        raise ModelUnavailable(
            f"provider {provider.id!r} offers no rerank API Orange can use",
            details={"model": ref.ref, "provider": provider.id, "reason": "no_rerank"},
        )


class HttpReranker:
    """:class:`~orange_core.runtime_api.Reranker` over ``POST {base_url}/rerank`` (module docstring).

    ``transport``: an ``httpx`` transport (tests pass ``httpx.MockTransport``); ``limiters``: per-provider
    request limiters (default: the process-wide registry); ``meter``: optional workspace request meter."""

    def __init__(
        self,
        model: ModelRef,
        resolver: ProviderResolver,
        *,
        timeout_s: float = _TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
        limiters: ProviderLimiterRegistry | None = None,
        meter: RequestMeter | None = None,
    ) -> None:
        self.model_ref = model
        self.model_id = model.ref
        self._resolver = resolver
        self._timeout_s = timeout_s
        self._transport = transport
        self._limiters = limiters or global_provider_limiters()
        self._meter = meter

    def _endpoint(self) -> tuple[str, dict[str, str], ResolvedProvider]:
        provider = self._resolver.resolve(self.model_ref.provider)
        check_rerank_provider(self.model_ref, provider)
        assert provider.base_url is not None
        headers = {"Content-Type": "application/json", **dict(provider.headers)}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        return provider.base_url.rstrip("/") + "/rerank", headers, provider

    def _remote(self) -> bool:
        meter = self._meter
        return meter is not None and (meter.catalog is None or not meter.catalog.is_local(self.model_ref.provider))

    async def _check(self) -> None:
        if self._remote():
            await self._meter.acheck(self.model_ref)

    async def _charge(
        self,
        texts: list[str],
        reported: RequestUsage | None,
        served: ModelRef,
        *,
        request_id: int | None,
        failed: bool,
    ) -> None:
        if not self._remote():
            return
        usage = text_usage(reported, texts, estimate_missing=not failed)
        if failed and not (usage.input_tokens or usage.output_tokens or usage.cost_usd):
            return
        await self._meter.acharge(
            requested=self.model_ref,
            served=served,
            usage=usage,
            request_id=request_id,
            failed=failed,
        )

    async def rerank(self, query: str, documents: list[str]) -> list[float]:
        """One relevance score per document (in the order given)."""
        if not documents:
            return []
        url, headers, provider = self._endpoint()
        limiter = self._limiters.for_provider(provider)  # the provider's current limits (config.toml)
        body = {
            "model": self.model_ref.model,
            "query": query,
            "documents": documents,
            "top_n": len(documents),
        }
        texts = [query, *documents]
        request_id = self._meter.next_request_id() if self._remote() else None
        await self._check()
        try:
            async with (
                limiter.slot(),
                httpx.AsyncClient(
                    timeout=self._timeout_s, transport=self._transport, trust_env=False, follow_redirects=False
                ) as client,
            ):
                response = await client.post(url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise ModelUnavailable(
                f"rerank request to {self.model_ref.ref} failed ({type(exc).__name__})",
                details={"model": self.model_ref.ref, "transient": True},
            ) from exc
        payload = _payload(response)
        served_name = (
            payload.get("model").strip()
            if isinstance(payload, dict) and isinstance(payload.get("model"), str)
            else ""
        )
        served = ModelRef(provider=self.model_ref.provider, model=served_name or self.model_ref.model)
        reported = _usage(payload)
        if response.status_code >= 400:
            await self._charge(texts, reported, served, request_id=request_id, failed=True)
            raise ModelUnavailable(
                f"rerank request to {self.model_ref.ref} failed (HTTP {response.status_code})",
                details={
                    "model": self.model_ref.ref,
                    "status": response.status_code,
                    "transient": response.status_code in (408, 429) or response.status_code >= 500,
                    "body": redact(response.text)[:300],
                },
            )
        try:
            scores = _scores(self.model_ref, payload, len(documents))
        except ModelUnavailable:
            await self._charge(texts, reported, served, request_id=request_id, failed=True)
            raise
        await self._charge(texts, reported, served, request_id=request_id, failed=False)
        return scores


def _payload(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return None


def _usage(payload: Any) -> RequestUsage | None:
    if not isinstance(payload, dict):
        return None
    usage = request_usage_from_json(payload.get("usage"))
    meta = payload.get("meta")
    meta_usage = request_usage_from_json(meta.get("tokens")) if isinstance(meta, dict) else None
    if usage is not None and (usage.input_tokens or usage.output_tokens or usage.cost is not None):
        return usage
    return meta_usage or usage


def _scores(ref: ModelRef, payload: Any, n: int) -> list[float]:
    try:
        results = payload["results"] if isinstance(payload, dict) else payload
        scores = [-math.inf] * n
        seen = 0
        for item in results:
            index = int(item["index"])
            value = item.get("relevance_score", item.get("score"))
            if 0 <= index < n and value is not None:
                scores[index] = float(value)
                seen += 1
    except (ValueError, KeyError, TypeError) as exc:
        raise ModelUnavailable(
            f"the rerank response of {ref.ref} is not understood", details={"model": ref.ref}
        ) from exc
    if seen == 0:
        raise ModelUnavailable(f"the rerank response of {ref.ref} has no scores", details={"model": ref.ref})
    return scores
