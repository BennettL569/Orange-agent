"""Per-provider request limits shared by the whole process (plan §5.5, ``orange_runtime.limits``)."""

from __future__ import annotations

import asyncio
import threading
import time
from typing import Any

import pytest
from orange_core.runtime_api import AgentCall, ApiProtocol, CallAttribution, ModelRef, ResolvedProvider
from orange_runtime.chat import build_chat_agent
from orange_runtime.embeddings import HashEmbeddingModel, PydanticAIEmbedder
from orange_runtime.limits import (
    ProviderLimiter,
    ProviderLimiterRegistry,
    RateLimitedModel,
    global_provider_limiters,
    rate_limited,
)
from orange_runtime.models import provider_fingerprint
from orange_runtime.runtime import PydanticAIRuntime
from orange_runtime.testing import FakeResolver, Turn, final, function_model, text
from pydantic import BaseModel


class Out(BaseModel):
    value: int


def provider(
    pid: str, *, max_concurrent: int | None = None, per_minute: int | None = None
) -> ResolvedProvider:
    return ResolvedProvider(
        id=pid,
        protocol=ApiProtocol.OPENAI_CHAT,
        base_url="http://127.0.0.1:9/v1",
        max_concurrent=max_concurrent,
        requests_per_minute=per_minute,
    )


def call(model: str) -> AgentCall[Out]:
    return AgentCall[Out](
        role="explorer",
        prompt_ref="test.limits@1#00000000",
        instructions="Return a value.",
        user_prompt="go",
        output_type=Out,
        model=ModelRef.parse(model),
        attribution=CallAttribution(role="explorer"),
    )


class Gauge:
    """Counts requests in flight per provider (the scripted model sleeps while "in flight")."""

    def __init__(self, delay: float = 0.03) -> None:
        self.delay = delay
        self.now: dict[str, int] = {}
        self.peak: dict[str, int] = {}

    def handler(self, pid: str, reply: Any) -> Any:
        async def script(turn: Turn) -> Any:
            self.now[pid] = self.now.get(pid, 0) + 1
            self.peak[pid] = max(self.peak.get(pid, 0), self.now[pid])
            try:
                await asyncio.sleep(self.delay)
            finally:
                self.now[pid] -= 1
            return reply

        return script


async def test_max_concurrent_is_shared_by_every_runtime_and_the_chat_agent() -> None:
    registry = ProviderLimiterRegistry()
    gauge = Gauge()
    resolver = FakeResolver({"p": provider("p", max_concurrent=2), "q": provider("q", max_concurrent=1)})

    def factory(ref: ModelRef, prov: ResolvedProvider) -> Any:
        return function_model(gauge.handler(ref.provider, final({"value": 1})), model_name=ref.model)

    # two workspaces' jobs = two runtimes of one process (the server has one; tests make it harder)
    first = PydanticAIRuntime(resolver, model_factory=factory, limiters=registry)
    second = PydanticAIRuntime(resolver, model_factory=factory, limiters=registry)
    chat = build_chat_agent(
        model_ref=ModelRef.parse("p:chat"),
        resolver=resolver,
        tools=[],
        skill_dirs=[],
        instructions="Chat.",
        model_factory=lambda ref, prov: function_model(gauge.handler("p", text("hi")), model_name=ref.model),
        limiters=registry,
    )
    jobs = [rt.run(call("p:m")) for rt in (first, second) for _ in range(4)]
    others = [first.run(call("q:m")) for _ in range(3)]
    chats = [chat.run("hello") for _ in range(3)]
    results = await asyncio.gather(*jobs, *others, *chats)
    assert len(results) == 14
    assert gauge.peak["p"] == 2  # the limit, reached, never exceeded
    assert gauge.peak["q"] == 1  # another provider has its own limiter
    limiter = registry.get("p")
    assert limiter is not None and limiter.in_flight == 0 and limiter.waiting == 0


async def test_the_default_registry_is_process_wide() -> None:
    resolver = FakeResolver({"proc-wide": provider("proc-wide", max_concurrent=3)})
    runtime = PydanticAIRuntime(
        resolver, model_factory=lambda ref, p: function_model(lambda t: final({"value": 2}))
    )
    result = await runtime.run(call("proc-wide:m"))
    assert result.output == Out(value=2)
    limiter = global_provider_limiters().get("proc-wide")
    assert limiter is not None and limiter.max_concurrent == 3


async def test_changed_limits_apply_on_the_next_call() -> None:
    registry = ProviderLimiterRegistry()
    providers = {"p": provider("p", max_concurrent=1)}
    resolver = FakeResolver(providers)
    runtime = PydanticAIRuntime(
        resolver,
        model_factory=lambda ref, p: function_model(lambda t: final({"value": 1})),
        limiters=registry,
    )
    await runtime.run(call("p:m"))
    assert registry.get("p").max_concurrent == 1  # type: ignore[union-attr]
    resolver.providers["p"] = provider("p", max_concurrent=5, per_minute=100)  # config.toml changed
    await runtime.run(call("p:m"))
    limiter = registry.get("p")
    assert limiter is not None and (limiter.max_concurrent, limiter.requests_per_minute) == (5, 100)


async def test_embeddings_keep_the_limits_refreshed_by_a_model() -> None:
    registry = ProviderLimiterRegistry()
    embedder = PydanticAIEmbedder(
        ModelRef.parse("p:embed"),
        FakeResolver({"p": provider("p", max_concurrent=1)}),
        dimensions=8,
        model_factory=lambda ref, prov: HashEmbeddingModel(8),
        limiters=registry,
    )
    await embedder.embed(["first"])
    limiter = registry.for_provider(provider("p", max_concurrent=3, per_minute=60))
    await embedder.embed(["second"])
    assert (limiter.max_concurrent, limiter.requests_per_minute) == (3, 60)


async def test_requests_per_window() -> None:
    limiter = ProviderLimiter("p", None, 2, window_s=0.3)
    started = time.monotonic()
    for _ in range(3):
        async with limiter.slot():
            pass
    assert time.monotonic() - started >= 0.25  # the third start waited for the window


async def test_waiters_are_served_in_arrival_order() -> None:
    limiter = ProviderLimiter("p", 1)
    order: list[int] = []
    await limiter.acquire()

    async def waiter(i: int) -> None:
        async with limiter.slot():
            order.append(i)
            await asyncio.sleep(0.005)

    tasks = []
    for i in range(4):
        tasks.append(asyncio.create_task(waiter(i)))
        await asyncio.sleep(0.005)  # queue them in a known order
    assert limiter.waiting == 4
    limiter.release()
    await asyncio.gather(*tasks)
    assert order == [0, 1, 2, 3]
    assert limiter.in_flight == 0


async def test_a_cancelled_waiter_leaves_the_queue_and_a_cancelled_holder_releases() -> None:
    limiter = ProviderLimiter("p", 1)
    await limiter.acquire()
    waiting = asyncio.create_task(limiter.acquire())
    await asyncio.sleep(0.01)
    assert limiter.waiting == 1
    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert limiter.waiting == 0
    limiter.release()
    assert limiter.in_flight == 0

    async def hold() -> None:
        async with limiter.slot():
            await asyncio.sleep(10)

    holder = asyncio.create_task(hold())
    await asyncio.sleep(0.01)
    assert limiter.in_flight == 1
    holder.cancel()
    with pytest.raises(asyncio.CancelledError):
        await holder
    assert limiter.in_flight == 0
    assert await asyncio.wait_for(limiter.acquire(), 1) == 0.0  # free again at once
    limiter.release()


async def test_raising_the_limit_lets_waiters_in() -> None:
    limiter = ProviderLimiter("p", 1)
    await limiter.acquire()
    waiting = asyncio.create_task(limiter.acquire())
    await asyncio.sleep(0.01)
    assert not waiting.done()
    limiter.reconfigure(2, None)
    await asyncio.wait_for(waiting, 1)
    assert limiter.in_flight == 2
    limiter.release()
    limiter.release()


def test_one_limiter_serves_two_event_loops_in_two_threads() -> None:
    limiter = ProviderLimiter("p", 1)
    held = threading.Event()
    go = threading.Event()
    got: list[str] = []

    def first() -> None:
        async def main() -> None:
            await limiter.acquire()
            got.append("first")
            held.set()
            await asyncio.to_thread(go.wait, 5)
            limiter.release()

        asyncio.run(main())

    def second() -> None:
        async def main() -> None:
            held.wait(5)
            await asyncio.wait_for(limiter.acquire(), 5)
            got.append("second")
            limiter.release()

        asyncio.run(main())

    threads = [threading.Thread(target=first), threading.Thread(target=second)]
    for t in threads:
        t.start()
    held.wait(5)
    time.sleep(0.05)
    assert got == ["first"] and limiter.waiting == 1  # the other loop waits for the slot
    go.set()
    for t in threads:
        t.join(10)
    assert got == ["first", "second"]
    assert limiter.in_flight == 0


def test_limits_do_not_change_the_model_fingerprint() -> None:
    assert provider_fingerprint(provider("p")) == provider_fingerprint(
        provider("p", max_concurrent=3, per_minute=9)
    )


def test_rate_limited_wraps_with_the_provider_limiter() -> None:
    registry = ProviderLimiterRegistry()
    wrapped = rate_limited(function_model(lambda t: text("x")), provider("p", max_concurrent=4), registry)
    assert isinstance(wrapped, RateLimitedModel)
    assert wrapped.orange_limiter is registry.get("p")
    assert registry.snapshot()["p"] == {
        "max_concurrent": 4,
        "requests_per_minute": None,
        "in_flight": 0,
        "waiting": 0,
    }
