"""Per-provider request limits shared by the whole process (plan §5.5 "机器级资源调度": LLM 请求按
Provider 分别限流。多个工作空间共用这些配额).

Every model request Orange sends — background jobs of every open workspace (one
:class:`~orange_runtime.runtime.PydanticAIRuntime` per server) and foreground chat turns
(:mod:`orange_runtime.chat`) — goes through :class:`RateLimitedModel`, which holds a slot of the
provider's :class:`ProviderLimiter` for the duration of the request. The knowledge base's requests hold
a slot of the same limiter themselves: embedding batches
(:class:`~orange_runtime.embeddings.PydanticAIEmbedder`), the vector-size probe
(:func:`~orange_runtime.embeddings.probe_dimensions`) and rerank requests
(:class:`~orange_runtime.rerankers.HttpReranker`). The limits:

* ``max_concurrent`` — at most this many requests to the provider in flight at once;
* ``requests_per_minute`` — at most this many request *starts* in any rolling window of
  ``window_s`` seconds (60).

Limiters are keyed by the Orange provider id and live in a :class:`ProviderLimiterRegistry`; the
process-wide one is :func:`global_provider_limiters`. The limits come from the resolved provider
(``ResolvedProvider.max_concurrent`` / ``requests_per_minute``, i.e. ``[providers.<id>]`` in
``config.toml`` with ``DEFAULT_PROVIDER_MAX_CONCURRENT`` when unset) and are re-applied every time a
model is obtained, so a changed ``config.toml`` takes effect with the next call, without a restart.

Properties:

* **thread-safe and event-loop agnostic**: the state is guarded by a ``threading.Lock``; a waiter
  parks on a future of its *own* loop and is woken with ``loop.call_soon_threadsafe``, so one limiter
  serves DBOS workflows and the web server's loop alike;
* **FIFO**: waiters are served in arrival order (a new request never overtakes a waiting one);
* **cancellation-safe**: a waiter that is cancelled leaves the queue (and wakes the next one); a
  holder releases its slot on any exit, cancellation included;
* **live reconfiguration**: :meth:`ProviderLimiter.reconfigure` applies new limits at once; with a
  lower ``max_concurrent`` the requests already running finish, new ones wait.

The wait happens before the request is sent and counts toward the calling run's time limit
(``AgentCall.timeout_s``); SDK retries happen inside the acquired slot. A wait longer than
:data:`SLOW_WAIT_S` is logged at INFO (provider id and limits, never a key).
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

from orange_core.runtime_api import ResolvedProvider
from pydantic_ai.models import Model
from pydantic_ai.models.wrapper import WrapperModel

__all__ = [
    "SLOW_WAIT_S",
    "WINDOW_S",
    "ProviderLimiter",
    "ProviderLimiterRegistry",
    "RateLimitedModel",
    "global_provider_limiters",
    "rate_limited",
]

log = logging.getLogger(__name__)

#: Length of the rolling window of ``requests_per_minute`` (seconds).
WINDOW_S = 60.0
#: Waits longer than this are logged at INFO.
SLOW_WAIT_S = 2.0


@dataclass(eq=False)
class _Waiter:
    loop: asyncio.AbstractEventLoop
    future: asyncio.Future[None]


def _wake(future: asyncio.Future[None]) -> None:
    if not future.done():
        future.set_result(None)


class ProviderLimiter:
    """Concurrency slots + rolling-window request starts for one provider (module docstring).

    ``None`` for a limit means "no limit of that kind". ``clock`` and ``window_s`` are injectable for
    tests.
    """

    def __init__(
        self,
        provider_id: str,
        max_concurrent: int | None = None,
        requests_per_minute: int | None = None,
        *,
        window_s: float = WINDOW_S,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.provider_id = provider_id
        self._lock = threading.Lock()
        self._clock = clock
        self._window_s = float(window_s)
        self._max_concurrent = _positive(max_concurrent)
        self._per_window = _positive(requests_per_minute)
        self._active = 0
        self._starts: deque[float] = deque()
        self._waiters: deque[_Waiter] = deque()

    # --- introspection ----------------------------------------------------------------------------
    @property
    def max_concurrent(self) -> int | None:
        return self._max_concurrent

    @property
    def requests_per_minute(self) -> int | None:
        return self._per_window

    @property
    def in_flight(self) -> int:
        with self._lock:
            return self._active

    @property
    def waiting(self) -> int:
        with self._lock:
            return len(self._waiters)

    # --- configuration ----------------------------------------------------------------------------
    def reconfigure(self, max_concurrent: int | None, requests_per_minute: int | None) -> None:
        """Apply new limits now (waiters are re-checked)."""
        with self._lock:
            new = (_positive(max_concurrent), _positive(requests_per_minute))
            if new == (self._max_concurrent, self._per_window):
                return
            self._max_concurrent, self._per_window = new
            self._wake_head_locked()

    # --- core (call with the lock held) ----------------------------------------------------------
    def _prune_locked(self, now: float) -> None:
        horizon = now - self._window_s
        while self._starts and self._starts[0] <= horizon:
            self._starts.popleft()

    def _slot_free_locked(self) -> bool:
        return self._max_concurrent is None or self._active < self._max_concurrent

    def _window_wait_locked(self, now: float) -> float:
        """Seconds until the window allows another start (0 = now)."""
        if self._per_window is None:
            return 0.0
        self._prune_locked(now)
        if len(self._starts) < self._per_window:
            return 0.0
        return max(0.0, self._starts[0] + self._window_s - now)

    def _take_locked(self, now: float) -> None:
        self._active += 1
        if self._per_window is not None:
            self._starts.append(now)

    def _wake_head_locked(self) -> None:
        if self._waiters and self._slot_free_locked():
            head = self._waiters[0]
            try:
                head.loop.call_soon_threadsafe(_wake, head.future)
            except RuntimeError:  # the waiter's loop is closed; it is gone
                self._waiters.popleft()
                self._wake_head_locked()

    # --- public API -------------------------------------------------------------------------------
    async def acquire(self) -> float:
        """Wait for a slot (FIFO); returns the seconds waited. Pair with :meth:`release`."""
        loop = asyncio.get_running_loop()
        started = time.monotonic()
        with self._lock:
            now = self._clock()
            if not self._waiters and self._slot_free_locked() and self._window_wait_locked(now) == 0.0:
                self._take_locked(now)
                return 0.0
            waiter = _Waiter(loop, loop.create_future())
            self._waiters.append(waiter)
        try:
            while True:
                with self._lock:
                    now = self._clock()
                    timeout: float | None = None
                    if self._waiters and self._waiters[0] is waiter and self._slot_free_locked():
                        delay = self._window_wait_locked(now)
                        if delay == 0.0:
                            self._waiters.popleft()
                            self._take_locked(now)
                            self._wake_head_locked()  # the next one may fit too
                            break
                        timeout = delay
                    if waiter.future.done():
                        waiter.future = loop.create_future()
                    future = waiter.future
                try:
                    await asyncio.wait_for(asyncio.shield(future), timeout)
                except TimeoutError:
                    pass
        except BaseException:
            with self._lock:
                try:
                    self._waiters.remove(waiter)
                except ValueError:  # pragma: no cover - already served (cannot happen before break)
                    pass
                self._wake_head_locked()
            raise
        waited = time.monotonic() - started
        if waited >= SLOW_WAIT_S:
            log.info(
                "requests to provider %s waited %.1fs for a free slot (max_concurrent=%s, requests_per_minute=%s)",
                self.provider_id,
                waited,
                self._max_concurrent,
                self._per_window,
            )
        return waited

    def release(self) -> None:
        with self._lock:
            if self._active > 0:
                self._active -= 1
            self._wake_head_locked()

    @asynccontextmanager
    async def slot(self) -> AsyncIterator[None]:
        """``async with limiter.slot():`` — hold one slot for the body."""
        await self.acquire()
        try:
            yield
        finally:
            self.release()


def _positive(value: int | None) -> int | None:
    if value is None:
        return None
    value = int(value)
    return value if value > 0 else None


class ProviderLimiterRegistry:
    """Limiters by Orange provider id. The process-wide registry is :func:`global_provider_limiters`."""

    def __init__(self, *, window_s: float = WINDOW_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._window_s = window_s
        self._clock = clock
        self._limiters: dict[str, ProviderLimiter] = {}
        self._lock = threading.Lock()

    def limiter(
        self, provider_id: str, max_concurrent: int | None, requests_per_minute: int | None
    ) -> ProviderLimiter:
        """The limiter of ``provider_id`` with these limits (created, or reconfigured when they changed)."""
        with self._lock:
            current = self._limiters.get(provider_id)
            if current is None:
                current = self._limiters[provider_id] = ProviderLimiter(
                    provider_id,
                    max_concurrent,
                    requests_per_minute,
                    window_s=self._window_s,
                    clock=self._clock,
                )
                return current
        current.reconfigure(max_concurrent, requests_per_minute)
        return current

    def for_provider(self, provider: ResolvedProvider) -> ProviderLimiter:
        return self.limiter(provider.id, provider.max_concurrent, provider.requests_per_minute)

    def get(self, provider_id: str) -> ProviderLimiter | None:
        with self._lock:
            return self._limiters.get(provider_id)

    def snapshot(self) -> dict[str, dict[str, Any]]:
        """``{provider: {max_concurrent, requests_per_minute, in_flight, waiting}}`` (diagnostics)."""
        with self._lock:
            limiters = dict(self._limiters)
        return {
            pid: {
                "max_concurrent": lim.max_concurrent,
                "requests_per_minute": lim.requests_per_minute,
                "in_flight": lim.in_flight,
                "waiting": lim.waiting,
            }
            for pid, lim in sorted(limiters.items())
        }


_GLOBAL = ProviderLimiterRegistry()


def global_provider_limiters() -> ProviderLimiterRegistry:
    """The registry shared by every runtime and chat agent of this process."""
    return _GLOBAL


class RateLimitedModel(WrapperModel):
    """Holds a slot of ``limiter`` around every request of the wrapped model (plain: for the request;
    streamed: until the stream closes). Errors pass through unchanged."""

    def __init__(self, wrapped: Model, limiter: ProviderLimiter) -> None:
        super().__init__(wrapped)
        self.orange_limiter = limiter

    async def request(self, *args: Any, **kwargs: Any) -> Any:
        async with self.orange_limiter.slot():
            return await self.wrapped.request(*args, **kwargs)

    @asynccontextmanager
    async def request_stream(self, *args: Any, **kwargs: Any):  # type: ignore[override]
        async with self.orange_limiter.slot():
            async with self.wrapped.request_stream(*args, **kwargs) as stream:
                yield stream


def rate_limited(
    model: Model, provider: ResolvedProvider, registry: ProviderLimiterRegistry | None = None
) -> Model:
    """``model`` behind the limiter of ``provider`` (limits refreshed from ``provider``)."""
    limiter = (registry or _GLOBAL).for_provider(provider)
    return RateLimitedModel(model, limiter)
