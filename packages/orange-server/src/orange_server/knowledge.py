"""The knowledge base of every open workspace, wired to the ``embedder`` and ``reranker`` roles and kept
indexed (plan §5.8, §5.7, §D8, §5.1 "Orange watches knowledge/ and rebuilds the index").

**Embedder** (``embedder`` role, :func:`orange_core.models.routing.resolve_role`, never required):

* ``unset`` — no model routed: the knowledge base is keyword-only (BM25). An index that still has
  vectors from an earlier embedder is rebuilt without them (the user removed it on purpose).
* ``ready`` — the embedder :func:`orange_runtime.embeddings.build_embedder` builds for the routed model:
  for a provider's model a :class:`~orange_runtime.embeddings.PydanticAIEmbedder`, whose vector size comes
  from ``[kb] embedding_dimensions`` (project ``orange.toml`` over ``~/.orange/config.toml``) or from one
  probe request whose answer is remembered in ``~/.orange/cache/index/embedders.json``; for Orange's own
  local model (``local:qwen3-embedding-0.6b``, the optional ``qwen3-embedding`` component,
  ``docs/dev/COMPONENTS.md``) a ``LocalEmbedder`` — its size is known (1024; ``[kb]
  embedding_dimensions`` truncates it, Matryoshka), nothing is probed, nothing leaves the computer.
* ``pending`` — the size is not known yet: keyword-only until :func:`kb_watch_loop` has probed it. A
  ``price_unknown`` or ``budget_exceeded`` reason explains a refused probe without entering the failure
  cooldown; status localizes it and an explicit workspace refresh retries the probe strictly.
* ``unusable`` — routed but not usable now (``reason``: ``local_only`` — the project allows only local
  models; ``provider_unavailable``; ``no_embeddings`` — the provider has no embedding API;
  ``probe_failed``; ``not_installed`` — the component of a ``local:`` model is not installed (nothing is
  ever downloaded here; installing it rebuilds the wiring within one watch round);
  ``invalid_dimensions`` — ``[kb] embedding_dimensions`` is not a size the local model can give (32 to
  its own); ``invalid_route``; ``demo`` — demo mode, ``ORANGE_RUNTIME=demo``, uses no real model, local
  ones included, and sends nothing). The index keeps its vectors (``embedder_missing`` problem) and
  search falls back to keywords until the model is usable again.

A ``ready`` embedder whose API fails (offline, out of credit, rate-limited) does not stop indexing: the
files are indexed without vectors and the vectors are retried with a back-off
(:class:`~orange_core.kb.service.KnowledgeBase`, ``GET /kb/status`` ``retry_at``). A remote request is
budget-checked first. Watcher / auto-refresh indexing treats a used-up budget or unknown price like an
unavailable embedder, with a specific pending-vector problem; an explicit refresh shows its error.
Successful remote batches write ``budget.charged``. Probe refusals do not enter the failure cache.

**Reranker** (``reranker`` role, :func:`orange_runtime.embeddings.build_reranker`): an
:class:`~orange_runtime.rerankers.HttpReranker` when a model is routed to a provider with a ``/rerank``
endpoint, a ``LocalReranker`` for ``local:qwen3-reranker-0.6b`` (the ``qwen3-reranker`` component);
otherwise none (the fused order stands; ``unusable`` with reason ``no_rerank``, ``not_installed``, or
``demo`` in demo mode).

Privacy: a cloud embedder receives the text of every knowledge passage and every query, a cloud
reranker the passages it orders — like any model the user routes; ``[privacy] local_models_only``
refuses both (``local_only``).

:class:`LiveKnowledgeBase` is the stable handle the services capture (``ExploreServices.kb``,
``ToolServices.kb``): every call goes to the workspace's *current* :class:`KnowledgeBase`, rebuilt when
the routing, a probed vector size (any workspace's: :func:`_probe_generation`) or the ``[kb]`` settings
change. :func:`kb_watch_loop` runs in the app
lifespan — not a durable (DBOS) job: indexing is a cache rebuild that is cheap to redo, whose only
side effects are the index and its remote-request ledger entries, and must keep running while no job
does. Every
:data:`WATCH_INTERVAL_S` seconds it probes pending vector sizes, refreshes the changed layers of every
open workspace (``[kb] watch``, single-flight, files still being written wait for the next round) and
drops idle chat-session attachments.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.errors import BudgetExceeded, PriceUnknown
from orange_core.kb.files import atomic_write_text
from orange_core.kb.service import KnowledgeBase
from orange_core.kb.session import sweep_sessions
from orange_core.paths import home_paths
from orange_core.runtime_api import Embedder, ModelRef, Reranker

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

    from orange_server.state import AppState
    from orange_server.workspaces import OpenWorkspace

__all__ = [
    "PROBE_RETRY_S",
    "WATCH_INTERVAL_S",
    "KbWiring",
    "LiveKnowledgeBase",
    "kb_settings",
    "kb_watch_loop",
    "knowledge_base_for",
    "refresh_workspace",
    "stop_indexing",
    "watch_once",
    "wiring_json",
]

log = logging.getLogger(__name__)

#: Seconds between two rounds of :func:`kb_watch_loop`.
WATCH_INTERVAL_S = 10.0
#: The first round starts this long after the server (short-lived test servers never index).
WATCH_FIRST_DELAY_S = 5.0
#: A failed vector-size probe is retried after this long.
PROBE_RETRY_S = 300.0
#: Files modified less than this long ago wait for the next round (a copy may still be running).
SETTLE_S = 2.0
#: Idle chat-session attachments are swept at most this often.
SWEEP_EVERY_S = 3600.0

_PROBE_CACHE = "embedders.json"
_PROBE_GENERATION = "_kb_probe_generation"


@dataclass
class KbWiring:
    """How the knowledge base of one workspace is built (see module docstring)."""

    key: tuple[Any, ...]
    embedder_state: str = "unset"
    embedder_ref: str | None = None
    embedder_reason: str | None = None
    dimensions: int | None = None
    reranker_state: str = "unset"
    reranker_ref: str | None = None
    reranker_reason: str | None = None
    watch: bool = True
    local_installed: tuple[bool, ...] = ()
    """Whether the components of the ``local:…`` models routed are installed (a change rebuilds it)."""
    embedder: Embedder | None = field(default=None, repr=False)
    reranker: Reranker | None = field(default=None, repr=False)


def wiring_json(wiring: KbWiring, locale: str | None = None) -> dict[str, Any]:
    from orange_core.i18n import t

    reason = wiring.embedder_reason
    return {
        "embedder": {
            "state": wiring.embedder_state,
            "model": wiring.embedder_ref,
            "model_id": wiring.embedder.model_id if wiring.embedder is not None else None,
            "dimensions": wiring.dimensions,
            "reason": reason,
            "reason_message": t(f"cli.kb.reason.{reason}", locale) if reason else None,
        },
        "reranker": {
            "state": wiring.reranker_state,
            "model": wiring.reranker_ref,
            "reason": wiring.reranker_reason,
        },
        "watch": wiring.watch,
    }


# --- settings ---------------------------------------------------------------------------------


def kb_settings(state: AppState, project_config: Any | None) -> tuple[int | None, bool, bool]:
    """``(embedding_dimensions, request_dimensions, watch)``: the project's ``[kb]`` keys it sets, else
    the app's (``project_config`` ``None``: the app's)."""
    app_kb = getattr(state.app_config, "kb", None)
    project_kb = getattr(project_config, "kb", None)

    def pick(name: str, default: Any) -> Any:
        if project_kb is not None and name in project_kb.model_fields_set:
            return getattr(project_kb, name)
        return getattr(app_kb, name, default) if app_kb is not None else default

    return (
        pick("embedding_dimensions", None),
        bool(pick("request_dimensions", False)),
        bool(pick("watch", True)),
    )


def _probe_cache_path() -> Path:
    return home_paths().cache / "index" / _PROBE_CACHE


def _read_probe_cache() -> dict[str, int]:
    try:
        data = json.loads(_probe_cache_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): int(v) for k, v in data.items() if isinstance(v, int) and v > 0}


def _write_probe_cache(ref: str, dims: int) -> None:
    data = _read_probe_cache()
    data[ref] = dims
    try:
        path = _probe_cache_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(path, json.dumps(data, indent=2, sort_keys=True) + "\n")
    except OSError as exc:  # the next start probes again
        log.warning("cannot remember the vector size of %s: %s", ref, exc)


def _probe_generation(state: AppState) -> int:
    """Bumped when a probe result changes (remembered, failed or expired): part of every wiring's
    signature, so the home wiring and the other workspaces see a size probed by one workspace."""
    return int(state.extras.get(_PROBE_GENERATION, 0))


def _bump_probe_generation(state: AppState) -> None:
    state.extras[_PROBE_GENERATION] = _probe_generation(state) + 1


def _is_demo(state: AppState) -> bool:
    return getattr(state.settings, "runtime_mode", "real") == "demo"


# --- building ---------------------------------------------------------------------------------


def _plan(role: str, state: AppState, project_config: Any | None) -> tuple[ModelRef | None, str | None]:
    from orange_core.models.errors import PrivacyModeViolation
    from orange_core.models.routing import resolve_role

    try:
        plan = resolve_role(role, app=state.app_config, project=project_config, required=False)
    except PrivacyModeViolation as exc:
        return None, exc.code.split(".")[-1]
    except Exception as exc:  # a malformed routing value: the role is unusable, never the server
        log.warning("cannot resolve the %s role: %s", role, exc)
        return None, "invalid_route"
    return plan.primary, None


def _component_manager(state: AppState) -> Any:
    """The server's component manager (``orange_server.routes.components``), ``None`` when it cannot be
    made (the local models then count as not installed)."""
    try:
        from orange_server.routes.components import component_manager

        return component_manager(state)
    except Exception as exc:  # pragma: no cover - defensive: the knowledge base never depends on it
        log.warning("cannot check the optional components: %s", exc)
        return None


def _local_installed(state: AppState, refs: tuple[str | None, ...]) -> tuple[bool, ...]:
    """Whether the components of the ``local:…`` models in ``refs`` are installed (``()`` without any):
    part of a wiring, so installing or removing one rebuilds it (:func:`watch_once`)."""
    from orange_core.components.local_models import LOCAL_MODELS, is_local_ref

    local = [r for r in refs if r is not None and is_local_ref(r)]
    if not local:
        return ()
    manager = _component_manager(state)
    out: list[bool] = []
    for ref in local:
        model = LOCAL_MODELS.get(ref.partition(":")[2])
        try:
            out.append(bool(manager is not None and model is not None and manager.is_installed(model.component)))
        except Exception:  # an unreadable install record: not usable
            out.append(False)
    return tuple(out)


def _local_problem(exc: Exception) -> str:
    """The wiring reason of a local model that cannot be built (module docstring)."""
    code = str(getattr(exc, "code", ""))
    if code == "components.not_installed":
        return "not_installed"
    if code == "components.unknown_model":
        return "invalid_route"
    if isinstance(exc, ValueError):
        return "invalid_dimensions"
    return "provider_unavailable"


def _request_meter(state: AppState, workspace: Workspace | None, role: str) -> Any:
    if workspace is None:
        return None
    from orange_core.budget import RequestMeter
    from orange_core.runtime_api import CallAttribution

    return RequestMeter(
        workspace,
        attribution=CallAttribution(role=role, workspace_id=workspace.id, stage="kb"),
        prompt_ref=None,
        app_config=state.app_config,
    )


def _build_wiring(
    state: AppState,
    project_config: Any | None,
    probe_failed: dict[str, float],
    workspace: Workspace | None = None,
    probe_refused: dict[str, str] | None = None,
) -> KbWiring:
    """The wiring for a project (``project_config``) or, with ``None``, for the app level alone. Both roles
    are built by :func:`orange_runtime.embeddings.build_embedder` / ``build_reranker``: ``local:…`` refs
    by Orange's optional components, any other by the routed provider."""
    from orange_core.components.local_models import is_local_ref
    from orange_core.runtime_api import ModelUnavailable

    dims_setting, request_dims, watch = kb_settings(state, project_config)
    resolver = state.extras.get("kb_resolver") or state.provider_resolver
    emb_ref, emb_problem = _plan("embedder", state, project_config)
    rr_ref, rr_problem = _plan("reranker", state, project_config)
    if _is_demo(state):
        # demo mode promises no real model and no network: keyword-only, nothing resolved or probed
        # (Orange's own local models included: no worker is started either)
        emb_problem = emb_problem or ("demo" if emb_ref is not None else None)
        rr_problem = rr_problem or ("demo" if rr_ref is not None else None)
    wiring = KbWiring(key=(), watch=watch)
    manager = None
    if (emb_ref is not None and is_local_ref(emb_ref)) or (rr_ref is not None and is_local_ref(rr_ref)):
        manager = _component_manager(state)

    # embedder
    wiring.embedder_ref = emb_ref.ref if emb_ref is not None else None
    if emb_problem is not None:
        wiring.embedder_state, wiring.embedder_reason = "unusable", emb_problem
    elif emb_ref is not None and is_local_ref(emb_ref):
        # Orange's own local model: its size is known (``[kb] embedding_dimensions`` truncates it), no probe
        try:
            from orange_runtime.embeddings import build_embedder

            embedder = build_embedder(emb_ref, resolver, dimensions=dims_setting, manager=manager)
        except Exception as exc:  # not installed, an unknown local model, a size it cannot give
            wiring.embedder_state, wiring.embedder_reason = "unusable", _local_problem(exc)
        else:
            wiring.embedder = embedder
            wiring.dimensions = int(getattr(embedder, "dimensions", 0) or 0) or None
            wiring.embedder_state = "ready"
    elif emb_ref is not None:
        factory = state.extras.get("kb_embedding_model_factory")
        try:
            from orange_runtime.embeddings import build_embedding_model

            provider = resolver.resolve(emb_ref.provider)
            (factory or build_embedding_model)(emb_ref, provider)  # fails early without an embedding API
        except ModelUnavailable as exc:
            reason = str(exc.details.get("reason") or "")
            wiring.embedder_state = "unusable"
            wiring.embedder_reason = "no_embeddings" if reason == "no_embeddings" else "provider_unavailable"
        else:
            dims = dims_setting or _read_probe_cache().get(emb_ref.ref)
            if dims is None:
                failed_at = probe_failed.get(emb_ref.ref)
                if failed_at is not None:
                    wiring.embedder_state, wiring.embedder_reason = "unusable", "probe_failed"
                else:
                    wiring.embedder_state = "pending"
                    wiring.embedder_reason = (probe_refused or {}).get(emb_ref.ref)
            else:
                from orange_runtime.embeddings import build_embedder

                wiring.dimensions = int(dims)
                wiring.embedder = build_embedder(
                    emb_ref,
                    resolver,
                    dimensions=int(dims),
                    request_dimensions=request_dims and dims_setting is not None,
                    model_factory=factory,
                    meter=_request_meter(state, workspace, "embedder"),
                )
                wiring.embedder_state = "ready"

    # reranker
    wiring.reranker_ref = rr_ref.ref if rr_ref is not None else None
    if rr_problem is not None:
        wiring.reranker_state, wiring.reranker_reason = "unusable", rr_problem
    elif rr_ref is not None:
        factory = state.extras.get("kb_reranker_factory")
        try:
            from orange_runtime.embeddings import build_reranker

            if is_local_ref(rr_ref):
                wiring.reranker = build_reranker(rr_ref, resolver, manager=manager)
            else:
                from orange_runtime.rerankers import check_rerank_provider

                check_rerank_provider(rr_ref, resolver.resolve(rr_ref.provider))
                wiring.reranker = (
                    factory(rr_ref)
                    if factory is not None
                    else build_reranker(rr_ref, resolver, meter=_request_meter(state, workspace, "reranker"))
                )
            wiring.reranker_state = "ready"
        except ModelUnavailable as exc:
            reason = str(exc.details.get("reason") or "")
            wiring.reranker_state = "unusable"
            wiring.reranker_reason = "no_rerank" if reason == "no_rerank" else "provider_unavailable"
        except Exception as exc:  # a local model: not installed, unknown
            wiring.reranker_state, wiring.reranker_reason = "unusable", _local_problem(exc)

    wiring.local_installed = _local_installed(state, (wiring.embedder_ref, wiring.reranker_ref))
    wiring.key = (
        wiring.embedder_state,
        wiring.embedder.model_id if wiring.embedder is not None else wiring.embedder_ref,
        wiring.dimensions,
        wiring.reranker_ref if wiring.reranker is not None else None,
    )
    return wiring


@dataclass
class _KbEntry:
    signature: tuple[int, int, int, int]
    wiring: KbWiring
    kb: KnowledgeBase


def _signature(state: AppState, ow: OpenWorkspace) -> tuple[int, int, int, int]:
    """Identity of the configuration objects (replaced on every change) and of the probe results (this
    workspace's and everyone's)."""
    return (
        id(state.app_config),
        id(ow.workspace.config),
        int(ow.__dict__.get("_kb_generation", 0)),
        _probe_generation(state),
    )


def _entry(ow: OpenWorkspace, state: AppState) -> _KbEntry:
    signature = _signature(state, ow)
    entry: _KbEntry | None = ow.__dict__.get("_kb_entry")
    if entry is not None and entry.signature == signature:
        return entry
    with ow.lock:
        entry = ow.__dict__.get("_kb_entry")
        if entry is not None and entry.signature == signature:
            return entry
        wiring = _build_wiring(
            state,
            ow.workspace.config,
            ow.__dict__.get("_kb_probe_failed", {}),
            workspace=ow.workspace,
            probe_refused=ow.__dict__.get("_kb_probe_refusal_reasons", {}),
        )
        if entry is not None and entry.wiring.key == wiring.key:
            kb = entry.kb  # same models: keep the instance (its fingerprints, hash cache, sessions)
            kb.update_models(embedder=wiring.embedder, reranker=wiring.reranker)
        else:
            kb = KnowledgeBase(
                ow.workspace,
                embedder=wiring.embedder,
                reranker=wiring.reranker,
                actor=None,
                auto_refresh=True,
                on_embedder_missing="rebuild" if wiring.embedder_state == "unset" else "skip",
            )
            # every instance, also one replaced by a configuration change whose refresh still runs
            ow.__dict__.setdefault("_kb_instances", weakref.WeakSet()).add(kb)
        entry = _KbEntry(signature=signature, wiring=wiring, kb=kb)
        ow.__dict__["_kb_entry"] = entry
        return entry


def stop_indexing(ow: OpenWorkspace, timeout: float) -> bool:
    """Once ``ow``'s workspace is closed (``WorkspaceManager.maintenance``): wait until none of its
    knowledge bases refreshes any more, ``False`` when ``timeout`` seconds ran out first. A refresh stops
    at its next step once the workspace is closed (:meth:`~orange_core.kb.service.KnowledgeBase.wait_refreshes`),
    so it never writes into the cache folder being moved or rolled back. Call it from a worker thread."""
    deadline = time.monotonic() + max(0.0, timeout)
    with ow.lock:
        instances = list(ow.__dict__.get("_kb_instances", ()))
    return all(kb.wait_refreshes(deadline - time.monotonic()) for kb in instances)


def knowledge_base_for(ow: OpenWorkspace, state: AppState) -> KnowledgeBase:
    """The current knowledge base of an open workspace (rebuilt when its configuration changed)."""
    return _entry(ow, state).kb


def wiring_for(ow: OpenWorkspace, state: AppState) -> KbWiring:
    return _entry(ow, state).wiring


def home_knowledge_base(state: AppState) -> KnowledgeBase:
    """The user and built-in layers alone (no workspace), with the **app-level** embedder and reranker —
    what ``GET /kb`` / ``/kb/status`` without a workspace and ``orange doctor``'s home check report. A
    vector size that is not known yet is not probed here (keyword-only until a workspace's watcher
    has probed it)."""
    return _home_entry(state).kb


def home_wiring(state: AppState) -> KbWiring:
    return _home_entry(state).wiring


def _home_entry(state: AppState) -> _KbEntry:
    signature = (id(state.app_config), 0, 0, _probe_generation(state))
    entry: _KbEntry | None = state.extras.get("_kb_home_entry")
    if (
        entry is not None
        and entry.signature == signature
        and (
            not entry.wiring.local_installed
            or _local_installed(state, (entry.wiring.embedder_ref, entry.wiring.reranker_ref))
            == entry.wiring.local_installed
        )
    ):
        return entry
    wiring = _build_wiring(state, None, {})
    if entry is not None and entry.wiring.key == wiring.key:
        kb = entry.kb
        kb.update_models(embedder=wiring.embedder, reranker=wiring.reranker)
    else:
        kb = KnowledgeBase(
            None,
            embedder=wiring.embedder,
            reranker=wiring.reranker,
            actor=None,
            on_embedder_missing="rebuild" if wiring.embedder_state == "unset" else "skip",
        )
    entry = _KbEntry(signature=signature, wiring=wiring, kb=kb)
    state.extras["_kb_home_entry"] = entry
    return entry


def invalidate(ow: OpenWorkspace) -> None:
    """Re-read the configuration on the next use (after a probe)."""
    ow.__dict__["_kb_generation"] = int(ow.__dict__.get("_kb_generation", 0)) + 1


class LiveKnowledgeBase:
    """Stable handle on the current :class:`KnowledgeBase` of a workspace (module docstring): what the
    services and tools capture."""

    def __init__(self, ow: OpenWorkspace, state: AppState) -> None:
        self._ow = ow
        self._state = state

    def current(self) -> KnowledgeBase:
        return knowledge_base_for(self._ow, self._state)

    async def search(self, query: str, k: int = 8, filters: Any = None) -> Any:
        return await self.current().search(query, k, filters)

    async def grep(self, text: str, **kwargs: Any) -> Any:
        return await self.current().grep(text, **kwargs)

    def with_session(self, session_id: str) -> KnowledgeBase:
        return self.current().with_session(session_id)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.current(), name)

    def __repr__(self) -> str:
        return f"<LiveKnowledgeBase {self._ow.id}>"


# --- the watch loop ---------------------------------------------------------------------------


Probe = Callable[[ModelRef], Awaitable[int]]


async def _probe(state: AppState, ref: ModelRef, workspace: Workspace | None = None) -> int:
    custom: Probe | None = state.extras.get("kb_probe")
    if custom is not None:
        return await custom(ref)
    from orange_runtime.embeddings import probe_dimensions

    resolver = state.extras.get("kb_resolver") or state.provider_resolver
    return await probe_dimensions(
        ref,
        resolver,
        model_factory=state.extras.get("kb_embedding_model_factory"),
        meter=_request_meter(state, workspace, "embedder"),
    )


def _remember_probe_refusal(ow: OpenWorkspace, ref: ModelRef, exc: BudgetExceeded | PriceUnknown) -> None:
    reason = "price_unknown" if isinstance(exc, PriceUnknown) else "budget_exceeded"
    ow.__dict__.setdefault("_kb_probe_refusal_reasons", {})[ref.ref] = reason
    ow.__dict__.setdefault("_kb_probe_failed", {}).pop(ref.ref, None)


def _clear_probe_refusal(ow: OpenWorkspace, ref: ModelRef) -> None:
    ow.__dict__.pop("_kb_probe_refused", None)
    ow.__dict__.setdefault("_kb_probe_refusal_reasons", {}).pop(ref.ref, None)


async def refresh_workspace(
    ow: OpenWorkspace,
    state: AppState,
    *,
    rebuild: bool = False,
    wait_s: float | None = None,
    actor: Any = None,
) -> Any:
    """Explicitly probe a pending vector size, then refresh the workspace's indexes. A refused price or
    budget is raised; a service that does not answer leaves the refresh keyword-only, as in a watch round.
    With ``wait_s=0`` only price and budget are checked here: the next watch round sends the probe."""
    entry = await asyncio.to_thread(_entry, ow, state)
    if entry.wiring.embedder_state == "pending" and entry.wiring.embedder_ref is not None:
        ref = ModelRef.parse(entry.wiring.embedder_ref)
        dims: int | None = None
        try:
            if wait_s == 0:
                meter = _request_meter(state, ow.workspace, "embedder")
                if not meter.catalog.is_local(ref.provider):
                    await meter.acheck(ref)
            else:
                dims = await asyncio.wait_for(_probe(state, ref, ow.workspace), timeout=60)
        except (BudgetExceeded, PriceUnknown) as exc:
            _remember_probe_refusal(ow, ref, exc)
            invalidate(ow)
            raise
        except Exception as exc:
            log.warning("cannot find the vector size of %s: %s", ref.ref, exc)
            _clear_probe_refusal(ow, ref)
            ow.__dict__.setdefault("_kb_probe_failed", {})[ref.ref] = time.time()
        else:
            _clear_probe_refusal(ow, ref)
            if dims is not None:
                await asyncio.to_thread(_write_probe_cache, ref.ref, int(dims))
                _bump_probe_generation(state)
        invalidate(ow)
        entry = await asyncio.to_thread(_entry, ow, state)
    return await entry.kb.refresh_now(rebuild=rebuild, wait_s=wait_s, actor=actor)


async def _sync_skills_lock(ow: OpenWorkspace, kb: KnowledgeBase, *, locked: bool) -> None:
    """Rewrite ``kb.lock.json`` when a skill folder changed (the lock pins the effective skills; ``orange
    skill add`` writes it itself, a skill edited by hand is noticed here). ``locked``: a refresh just
    wrote it."""
    from orange_core.skills.stages import skills_fingerprint

    fingerprint = await asyncio.to_thread(skills_fingerprint, ow.workspace)
    previous = ow.__dict__.get("_kb_skills_fingerprint")
    ow.__dict__["_kb_skills_fingerprint"] = fingerprint
    if previous is None or previous == fingerprint or locked:
        return  # first look (the lock is written by the first refresh), unchanged, or just written
    await asyncio.to_thread(kb.write_lock)


async def watch_once(ow: OpenWorkspace, state: AppState, *, wait: bool = False) -> None:
    """One round for one workspace: probe a pending vector size, refresh changed layers, sweep idle
    session attachments. Never raises (logged)."""
    if not ow.workspace.paths.orange_toml.is_file():
        return
    try:
        entry = await asyncio.to_thread(_entry, ow, state)
        wiring = entry.wiring
        if wiring.embedder_state == "pending" and wiring.embedder_ref is not None:
            ref = ModelRef.parse(wiring.embedder_ref)
            try:
                dims = await asyncio.wait_for(_probe(state, ref, ow.workspace), timeout=60)
            except asyncio.CancelledError:
                raise
            except (BudgetExceeded, PriceUnknown) as exc:
                # Asked again every round (nothing was sent), so the reason is logged once, not every round.
                refused = (ref.ref, type(exc).__name__)
                if ow.__dict__.get("_kb_probe_refused") != refused:
                    log.warning("cannot find the vector size of %s: %s", ref.ref, exc)
                    ow.__dict__["_kb_probe_refused"] = refused
                _remember_probe_refusal(ow, ref, exc)
            except Exception as exc:
                log.warning("cannot find the vector size of %s: %s", ref.ref, exc)
                ow.__dict__.setdefault("_kb_probe_refusal_reasons", {}).pop(ref.ref, None)
                ow.__dict__.setdefault("_kb_probe_failed", {})[ref.ref] = time.time()
            else:
                _clear_probe_refusal(ow, ref)
                await asyncio.to_thread(_write_probe_cache, ref.ref, int(dims))
                _bump_probe_generation(state)  # the home wiring and other workspaces use it too
            invalidate(ow)
            entry = await asyncio.to_thread(_entry, ow, state)
        if entry.wiring.local_installed and await asyncio.to_thread(
            _local_installed, state, (entry.wiring.embedder_ref, entry.wiring.reranker_ref)
        ) != entry.wiring.local_installed:
            invalidate(ow)  # a local model's component was installed or removed
            entry = await asyncio.to_thread(_entry, ow, state)
        failed: dict[str, float] = ow.__dict__.get("_kb_probe_failed", {})
        for ref_str, at in list(failed.items()):
            if time.time() - at > PROBE_RETRY_S:
                failed.pop(ref_str, None)
                invalidate(ow)
        if entry.wiring.watch and not ow.workspace.read_only:
            report = await entry.kb.refresh_if_needed(wait_s=None if wait else 0, settle_s=0 if wait else SETTLE_S)
            await _sync_skills_lock(ow, entry.kb, locked=report is not None)
        last_sweep = float(ow.__dict__.get("_kb_last_sweep", 0.0))
        if time.time() - last_sweep > SWEEP_EVERY_S:
            ow.__dict__["_kb_last_sweep"] = time.time()
            for session_id in await asyncio.to_thread(sweep_sessions, ow.workspace):
                entry.kb.forget_session(session_id)
    except asyncio.CancelledError:
        raise
    except Exception:
        log.exception("knowledge-base upkeep failed for %s", ow.id)


async def kb_watch_loop(state: AppState) -> None:
    """Keep every open workspace's knowledge base current until the server shuts down (see module
    docstring). Disabled with ``state.extras["kb_watch"] = False``."""
    interval = float(state.extras.get("kb_watch_interval_s", WATCH_INTERVAL_S))
    await asyncio.sleep(float(state.extras.get("kb_watch_first_delay_s", WATCH_FIRST_DELAY_S)))
    while not state.shutting_down.is_set():
        for ow in state.workspaces.opened():
            if state.shutting_down.is_set():
                break
            await watch_once(ow, state)
        await asyncio.sleep(interval)
