"""Which AgentRuntime / services the durable jobs use: real providers or the offline demo.

``ORANGE_RUNTIME=demo`` (``ServerSettings.runtime_mode == "demo"``) runs every background pipeline
on ``orange_core.explore.demo``: a deterministic scripted runtime plus canned literature, so the
whole flow (scan -> scope question -> explore rounds -> report) works without API keys or network.
It is used by the M0 crash-recovery test, demos and the web UI's development mode.

* :func:`make_runtime_factory` - ``AppState.runtime_factory`` in demo mode (``create_app`` calls it
  when ``ORANGE_RUNTIME=demo`` and no explicit factory is given);
* :func:`runtime_factory_for` - the same choice for a bare settings / config pair;
* :func:`job_services` - the ``ExploreServices`` a job workflow runs with: the workspace's own
  ``OpenWorkspace.services`` in real mode, demo services (cached per workspace) in demo mode.

``ORANGE_DEMO_LATENCY_S`` (demo mode only, default 0) delays every demo model call, so a demo run
takes long enough to be interrupted - the M0 crash-recovery test kills the server mid-call with it.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import os
import threading
import weakref
from collections.abc import Callable
from typing import Any

from orange_core.runtime_api import AgentRuntime

__all__ = [
    "DEMO_MODULE",
    "ENV_DEMO_LATENCY",
    "build_demo_services",
    "demo_runtime",
    "is_demo",
    "job_services",
    "make_runtime_factory",
    "runtime_factory_for",
]

log = logging.getLogger(__name__)

DEMO_MODULE = "orange_core.explore.demo"
ENV_DEMO_LATENCY = "ORANGE_DEMO_LATENCY_S"

_cache_lock = threading.Lock()
_demo_cache: weakref.WeakKeyDictionary[Any, Any] = weakref.WeakKeyDictionary()


def is_demo(settings: Any) -> bool:
    return getattr(settings, "runtime_mode", "real") == "demo"


def _demo_module() -> Any:
    return importlib.import_module(DEMO_MODULE)


def _call_flexible(fn: Callable[..., Any], **available: Any) -> Any:
    """Call ``fn`` with the subset of ``available`` keyword arguments it accepts."""
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):  # pragma: no cover - builtins
        return fn()
    if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
        return fn(**available)
    return fn(**{k: v for k, v in available.items() if k in params})


def demo_runtime(**context: Any) -> AgentRuntime:
    """``orange_core.explore.demo.build_demo_runtime`` (scripted, offline)."""
    return _call_flexible(_demo_module().build_demo_runtime, **context)


class _LatencyRuntime:
    """Demo runtime wrapper that waits ``delay_s`` before each call (simulated model latency)."""

    def __init__(self, inner: AgentRuntime, delay_s: float) -> None:
        self.inner = inner
        self.delay_s = delay_s

    async def run(self, call: Any) -> Any:
        await asyncio.sleep(self.delay_s)
        return await self.inner.run(call)

    def describe(self) -> dict[str, Any]:
        return {**self.inner.describe(), "demo_latency_s": self.delay_s}


def _demo_latency() -> float:
    try:
        return max(0.0, float(os.environ.get(ENV_DEMO_LATENCY, "0") or 0))
    except ValueError:
        return 0.0


def build_demo_services(workspace: Any, *, app_config: Any, secrets: Any) -> Any:
    """``ExploreServices`` for ``workspace`` in demo mode: the scripted runtime, every role routed to
    the demo models (``demo_app_config``) and the offline demo literature."""
    module = _demo_module()
    builder = getattr(module, "build_demo_services", None)
    if callable(builder):  # the engine may provide the whole bundle itself
        return _call_flexible(builder, workspace=workspace, app_config=app_config, secrets=secrets)
    from orange_core.explore.services import build_services

    demo_config = module.demo_app_config(app_config) if hasattr(module, "demo_app_config") else app_config
    runtime: AgentRuntime = module.build_demo_runtime()
    delay = _demo_latency()
    if delay > 0:
        runtime = _LatencyRuntime(runtime, delay)
    kwargs: dict[str, Any] = {"runtime": runtime, "app_config": demo_config, "secrets": secrets}
    if hasattr(module, "demo_literature"):
        kwargs["literature"] = module.demo_literature()
    return build_services(workspace, **kwargs)


def job_services(state: Any, ows: Any) -> Any:
    """Services a job of ``ows`` (an ``OpenWorkspace``) runs with (see the module docstring)."""
    if not is_demo(state.settings):
        return ows.services
    key = ows.workspace
    with _cache_lock:
        services = _demo_cache.get(key)
        if services is None:
            services = build_demo_services(ows.workspace, app_config=state.app_config, secrets=state.secrets)
            _demo_cache[key] = services
        return services


def make_runtime_factory(app_state: Any) -> Callable[[], AgentRuntime]:
    """``AppState.runtime_factory`` for demo mode: one shared scripted runtime (built on first use)."""
    lock = threading.Lock()
    holder: list[AgentRuntime] = []

    def factory() -> AgentRuntime:
        with lock:
            if not holder:
                holder.append(demo_runtime(app_config=app_state.app_config, secrets=app_state.secrets))
            return holder[0]

    return factory


def runtime_factory_for(settings: Any, app_config: Any, secrets: Any) -> Callable[[], AgentRuntime]:
    """``AppState.runtime_factory``: the demo runtime in demo mode, else one shared
    ``PydanticAIRuntime`` over the configured providers (built on first use)."""
    if is_demo(settings):
        return lambda: demo_runtime(app_config=app_config, secrets=secrets)
    lock = threading.Lock()
    holder: list[AgentRuntime] = []

    def factory() -> AgentRuntime:
        with lock:
            if not holder:
                from orange_core.models import ProviderResolverImpl
                from orange_runtime.runtime import PydanticAIRuntime

                holder.append(PydanticAIRuntime(ProviderResolverImpl(app_config, secrets)))
            return holder[0]

    return factory
