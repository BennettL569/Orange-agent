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

Every failure raises :class:`~orange_core.runtime_api.ModelUnavailable`; the knowledge base then keeps
its fused order (:meth:`orange_core.kb.service.KnowledgeBase.search`).
"""

from __future__ import annotations

import math
from typing import Any

import httpx
from orange_core.runtime_api import (
    ApiProtocol,
    ModelRef,
    ModelUnavailable,
    ProviderResolver,
    ResolvedProvider,
)
from orange_core.secrets import redact

from orange_runtime.limits import ProviderLimiterRegistry, global_provider_limiters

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
    request limiters (default: the process-wide registry)."""

    def __init__(
        self,
        model: ModelRef,
        resolver: ProviderResolver,
        *,
        timeout_s: float = _TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
        limiters: ProviderLimiterRegistry | None = None,
    ) -> None:
        self.model_ref = model
        self.model_id = model.ref
        self._resolver = resolver
        self._timeout_s = timeout_s
        self._transport = transport
        self._limiters = limiters or global_provider_limiters()

    def _endpoint(self) -> tuple[str, dict[str, str], ResolvedProvider]:
        provider = self._resolver.resolve(self.model_ref.provider)
        check_rerank_provider(self.model_ref, provider)
        assert provider.base_url is not None
        headers = {"Content-Type": "application/json", **dict(provider.headers)}
        if provider.api_key:
            headers["Authorization"] = f"Bearer {provider.api_key}"
        return provider.base_url.rstrip("/") + "/rerank", headers, provider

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
        if response.status_code >= 400:
            raise ModelUnavailable(
                f"rerank request to {self.model_ref.ref} failed (HTTP {response.status_code})",
                details={
                    "model": self.model_ref.ref,
                    "status": response.status_code,
                    "transient": response.status_code in (408, 429) or response.status_code >= 500,
                    "body": redact(response.text)[:300],
                },
            )
        return _scores(self.model_ref, response, len(documents))


def _scores(ref: ModelRef, response: httpx.Response, n: int) -> list[float]:
    try:
        payload: Any = response.json()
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
