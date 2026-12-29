"""Which AgentRuntime / services the durable jobs use: real providers or the offline demo.

``ORANGE_RUNTIME=demo`` (``ServerSettings.runtime_mode == "demo"``) runs every background pipeline
on ``orange_core.explore.demo``: a deterministic scripted runtime plus canned literature, so the
whole flow (scan -> scope question -> explore rounds -> report) works without API keys or network.
It is used by the M0 crash-recovery test, demos and the web UI's development mode.

* :func:`make_runtime_factory` - ``AppState.runtime_factory`` in demo mode (``create_app`` calls it
  when ``ORANGE_RUNTIME=demo`` and no explicit factory is given);
* :func:`runtime_factory_for` - the same choice for an ``AppState`` (real mode: one
  ``PydanticAIRuntime`` over the state's live provider resolver, never a snapshot of the config);
* :func:`job_services` - the ``ExploreServices`` a job workflow runs with: the workspace's own
  ``OpenWorkspace.services`` in real mode, demo services in demo mode. Both are cached on the
  ``OpenWorkspace`` and dropped together by ``WorkspaceManager.invalidate_services`` (every
  app-config change), so a job started after a settings change never runs on an old bundle.

Environment knobs (demo mode only; they simulate the remote side for the M0 crash tests and
``scripts/m0_crash_drill.py``):

* ``ORANGE_DEMO_LATENCY_S`` (default 0) delays every demo model call, so a demo run takes long
  enough to be interrupted - the M0 crash-recovery test kills the server mid-call with it;
* ``ORANGE_DEMO_LITERATURE_LATENCY_S`` (default 0) delays every demo literature search;
* ``ORANGE_DEMO_TRACE`` (a file path, default unset) appends one JSON line per model request /
  response and per literature request / response (``orange_core.explore.demo.DemoTrace``). The
  model request lines carry usage and price: the demo provider's bill, which the crash drill
  reconciles with the budget ledger.
"""

from __future__ import annotations

import asyncio
import importlib
import inspect
import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from orange_core.runtime_api import AgentRuntime

__all__ = [
    "DEMO_MODULE",
    "DEMO_SERVICES_SLOT",
    "ENV_DEMO_LATENCY",
    "ENV_DEMO_LITERATURE_LATENCY",
    "ENV_DEMO_TRACE",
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
ENV_DEMO_LITERATURE_LATENCY = "ORANGE_DEMO_LITERATURE_LATENCY_S"
ENV_DEMO_TRACE = "ORANGE_DEMO_TRACE"
#: ``OpenWorkspace.cached_service`` slot of the demo-mode services.
DEMO_SERVICES_SLOT = "demo_services"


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
    """Demo runtime wrapper that waits ``delay_s`` before each call (simulated model latency); used
    when the demo module has no ``DemoProvider``."""

    def __init__(self, inner: AgentRuntime, delay_s: float) -> None:
        self.inner = inner
        self.delay_s = delay_s

    async def run(self, call: Any) -> Any:
        await asyncio.sleep(self.delay_s)
        return await self.inner.run(call)

    def describe(self) -> dict[str, Any]:
        return {**self.inner.describe(), "demo_latency_s": self.delay_s}


def _env_seconds(name: str) -> float:
    try:
        return max(0.0, float(os.environ.get(name, "0") or 0))
    except ValueError:
        return 0.0


def _demo_latency() -> float:
    return _env_seconds(ENV_DEMO_LATENCY)


def _demo_trace(module: Any) -> Any:
    """The process-wide ``DemoTrace`` of ``ORANGE_DEMO_TRACE`` (``None`` when unset)."""
    raw = (os.environ.get(ENV_DEMO_TRACE) or "").strip()
    trace_cls = getattr(module, "DemoTrace", None)
    if not raw or trace_cls is None:
        return None
    try:
        return trace_cls.shared(Path(raw).expanduser())
    except OSError as exc:
        log.warning("cannot open the demo trace %s: %s", raw, exc)
        return None


def build_demo_services(
    workspace: Any, *, app_config: Any, secrets: Any, kb: Any = None, venues: Any = None
) -> Any:
    """``ExploreServices`` for ``workspace`` in demo mode: the scripted runtime, every role routed to
    the demo models (``demo_app_config``), the offline demo literature and the workspace's knowledge
    base keyword-only (``kb``; default: a :class:`~orange_core.kb.service.KnowledgeBase` without an
    embedder — the demo never calls a real model)."""
    if kb is None:
        from orange_core.kb.service import KnowledgeBase

        kb = KnowledgeBase(workspace, auto_refresh=True)
    module = _demo_module()
    builder = getattr(module, "build_demo_services", None)
    if callable(builder):  # the engine may provide the whole bundle itself
        services = _call_flexible(builder, workspace=workspace, app_config=app_config, secrets=secrets, kb=kb, venues=venues)
        services.demo = True
        return services
    from orange_core.explore.services import build_services

    demo_config = module.demo_app_config(app_config) if hasattr(module, "demo_app_config") else app_config
    runtime: AgentRuntime = module.build_demo_runtime()
    delay = _demo_latency()
    trace = _demo_trace(module)
    provider = getattr(module, "DemoProvider", None)
    if provider is not None and (delay > 0 or trace is not None):
        runtime = provider(runtime, latency_s=delay, trace=trace)
    elif delay > 0:
        runtime = _LatencyRuntime(runtime, delay)
    kwargs: dict[str, Any] = {"runtime": runtime, "app_config": demo_config, "secrets": secrets, "kb": kb}
    if hasattr(module, "demo_literature"):
        kwargs["literature"] = _call_flexible(
            module.demo_literature, latency_s=_env_seconds(ENV_DEMO_LITERATURE_LATENCY), trace=trace
        )
    services = build_services(workspace, venues=venues, **kwargs)
    services.demo = True
    return services


def job_services(state: Any, ows: Any) -> Any:
    """Services a job of ``ows`` (an ``OpenWorkspace``) runs with (see the module docstring)."""
    if not is_demo(state.settings):
        return ows.services
    return ows.cached_service(
        DEMO_SERVICES_SLOT,
        lambda: build_demo_services(ows.workspace, app_config=state.app_config, secrets=state.secrets, venues=ows.venues),
    )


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


def runtime_factory_for(app_state: Any) -> Callable[[], AgentRuntime]:
    """``AppState.runtime_factory`` for ``app_state``: the demo runtime in demo mode, else one shared
    ``PydanticAIRuntime`` over ``app_state.provider_resolver`` (built on first use). The resolver is
    the state's live one - it follows every change of ``config.toml`` - never a snapshot."""
    if is_demo(app_state.settings):
        return make_runtime_factory(app_state)
    from orange_server.state import default_runtime_factory

    return default_runtime_factory(app_state)
