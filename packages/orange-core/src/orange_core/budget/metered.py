""":class:`MeteredRuntime` — budget enforcement and ledger writes around any AgentRuntime (ARCHITECTURE.md §5).

For every call:

0. refuse to run on a **read-only** workspace (:class:`~orange_core.errors.ReadOnlyWorkspace`): the
   spend could not be recorded, so no money is spent either;
1. require prices for configured remote models including every fallback, then **pre-check**
   the project budget, the job budget (``call.attribution.job_id``) and the point
   budget (``call.attribution.point_id``) — :class:`~orange_core.errors.BudgetExceeded` is raised
   *before* any tokens are spent. ``call.metadata["budget_estimate_usd"]`` (optional, a finite
   number >= 0, else :class:`~orange_core.budget.service.InvalidBudgetAmount`) is checked against
   what remains;
2. run the inner runtime;
3. price the call: explicit prices first, then the runtime, then the catalog or reference price
   (:meth:`~orange_core.models.catalog.ModelCatalog.price_usd`, ``cost_estimated=True``), else
   ``None`` (unknown price; counted, adds 0, logged as a warning). The catalog is loaded by
   default (bundled snapshot + ``~/.orange/models.toml``, bound to ``~/.orange/config.toml``
   providers), because some runtimes never report prices (genai-prices has no Qwen / DashScope
   prices). When a fallback took over during the call, each model's share has its own price;
4. pin the served model id (:meth:`~orange_core.models.catalog.ModelCatalog.pin`): the ledger
   records the exact snapshot id plus ``model_pinning`` / ``model_release_date`` (plan §5.9);
5. record the call parameters (``params``: temperature, max_output_tokens, max_requests, timeout_s,
   output_language, fallbacks, allow_needs_input, tools — also those a decorator under the meter added,
   ``added_tools`` in the result's metadata; plan §5.20) and whether the answer came from
   the LLM request cache (``cached``, :mod:`orange_core.llm_cache`);
6. commit ``budget.charged``.

The ledger line is built by :func:`build_charge`, which the foreground chat's
:class:`~orange_core.budget.meter.RequestMeter` uses too, so both paths write identical entries.

Idempotency: when ``call.metadata["idem"]`` is set, the ledger event's key is
``"budget.charged:<idem>:<role>:<requested model>"`` — its own namespace, so it never collides with
a domain event the same durable step commits under the step's idem (``EventStore`` keys are global
across event types), and calls of one step with different roles / models (a judge panel) are
charged separately. Several calls of one step with the *same* role and model must carry distinct
idems (e.g. ``f"{step_idem}#{i}"``).

Executions (M0 P0-2, ``docs/dev/M0-CRASH-DRILL.md``): the ledger must match the provider's bill, and
the provider bills every request it receives. A durable step whose result was recorded is never run
again, so its call is charged once. A step that was *not* recorded (the process died during it) runs
again on recovery and sends the request again, so every execution of a call with an idem is
charged:

* before calling the inner runtime, an in-flight marker for the key is written to
  ``.orange-cache/budget-inflight/`` (outside the event log; one small file, removed once the call
  is charged or has failed);
* the first execution is charged under the key above; a later one (the key is already in the log)
  under ``<key>#attempt<n>`` with ``attempt=n``;
* executions that never returned (a marker without a charge: the process died during the call, or
  after it but before the charge was committed) are charged when the next execution of the same
  call returns, atomically with it: ``interrupted=true``, ``cost_estimated=true``, the cost and
  usage of the execution that returned. This assumes the provider billed the interrupted request in
  full; when the process died before the request left, it over-counts by one call (conservative).

A marker left by a call that is never executed again (its job was cancelled) is never charged.

The result is returned unchanged. A call that pushes a scope over its limit is **not** turned into
an error after the fact (the answer was paid for); the *next* pre-check fails instead.

Calls that raise inside the inner runtime are charged when the error says what they used
(``details["usage"]``, ``details["usage_by_model"]``: an answer that never fitted its schema, a timeout
halfway): ``failed=true``, one execution like any other. Without usage nothing was spent: no charge, and
the marker is removed. Cancellation (``asyncio.CancelledError``, e.g. a server shutdown) keeps the
marker: the request may have been sent, and the recovered step charges it as interrupted.

Blocking work (file lock, ``fsync``) runs in a worker thread so the event loop stays responsive,
except when the calling thread already holds the workspace transaction (then it runs inline to
avoid self-deadlock). Safe to share between concurrent tasks and threads.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from orange_core.budget.events import ChargeData
from orange_core.budget.service import BudgetService, InvalidBudgetAmount
from orange_core.config import AppConfig, ConfigError, load_app_config
from orange_core.errors import OrangeError, ReadOnlyWorkspace
from orange_core.events import Actor
from orange_core.models.catalog import ModelCatalog, Pinning, PinResult
from orange_core.models.errors import CatalogInvalid
from orange_core.runtime_api import AgentCall, AgentResult, AgentRuntime, CallAttribution, ModelRef, Usage
from orange_core.workspace import Workspace

__all__ = [
    "ESTIMATE_KEY",
    "IDEM_KEY",
    "IDEM_PREFIX",
    "INFLIGHT_DIR",
    "MeteredRuntime",
    "attempt_idem",
    "build_charge",
    "call_params",
    "charge_idem",
    "clean_params",
    "default_catalog",
    "parse_estimate",
    "pin_model",
    "price_parts",
    "price_result",
    "price_usage",
    "warn_unknown_price",
]

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")

IDEM_KEY = "idem"
ESTIMATE_KEY = "budget_estimate_usd"
#: Namespace of ``budget.charged`` idempotency keys.
IDEM_PREFIX = "budget.charged:"
#: Folder (under the workspace's ``.orange-cache``) of the in-flight markers ("Executions"); the
#: path is ``WorkspacePaths.budget_inflight``.
INFLIGHT_DIR = "budget-inflight"


def price_usage(served: ModelRef, usage: Usage, catalog: ModelCatalog | None) -> tuple[float | None, bool]:
    """``(cost_usd, estimated)`` of ``usage``. The user's own price beats everything. A multiplier applies
    to the list price or to the runtime's price, whichever is higher (the runtime knows the surcharge for
    long contexts). Otherwise the runtime's price wins, unless it says that used tokens were free while
    the list has a price."""
    reported = usage.cost_usd
    if catalog is None:
        return reported, False
    rates, source = catalog.price_info(served)
    listed = rates.price_usd(usage) if rates else None
    if listed is None:
        return reported, False
    if source == "user" or reported is None:
        return listed, True
    if usage.estimated:  # the reported price leaves out the requests without token counts
        return max(listed, reported), True
    factor = catalog.multiplier(served.provider)
    if factor is not None:
        return max(listed, reported * factor), True
    if reported == 0 and listed > 0:
        return listed, True
    return reported, False


def price_parts(
    served: ModelRef, usage: Usage, by_model: Mapping[str, Usage], catalog: ModelCatalog | None
) -> tuple[float | None, bool]:
    """:func:`price_usage` of a call that several models may have answered (``by_model``). A share without a
    known price adds nothing, and the sum counts as estimated."""
    if not by_model:
        return price_usage(served, usage, catalog)
    prices = [price_usage(ModelRef.parse(ref), part, catalog) for ref, part in by_model.items()]
    known = [cost for cost, _ in prices if cost is not None]
    if not known:
        return None, False
    return sum(known), len(known) < len(prices) or any(estimated for _, estimated in prices)


def price_result(result: AgentResult[Any], catalog: ModelCatalog | None) -> tuple[float | None, bool]:
    """``(cost_usd, estimated)`` for a finished call, using the ledger pricing rules."""
    return price_parts(result.model, result.usage, result.usage_by_model, catalog)


def clean_params(params: dict[str, Any]) -> dict[str, Any]:
    """``params`` without keys that carry no value (``None``, empty lists, ``False`` flags)."""
    return {k: v for k, v in params.items() if v is not None and v != [] and v is not False}


def call_params(call: AgentCall[Any]) -> dict[str, Any]:
    """The call parameters recorded in the ledger (``ChargeData.params``, plan §5.20)."""
    return clean_params(
        {
            "temperature": call.temperature,
            "max_output_tokens": call.max_output_tokens,
            "max_requests": call.max_requests,
            "timeout_s": call.timeout_s,
            "output_language": call.output_language,
            "fallbacks": [m.ref for m in call.fallback_models],
            "allow_needs_input": call.allow_needs_input,
            "tools": sorted(spec.name for spec in call.tools),
        }
    )


def pin_model(catalog: ModelCatalog | None, ref: ModelRef) -> PinResult | None:
    """The catalog's pinning of ``ref`` (exact snapshot id); ``None`` without a catalog or when the
    catalog cannot classify it (the call is paid for: never lose its ledger entry over pinning)."""
    if catalog is None:
        return None
    try:
        return catalog.pin(ref)
    except Exception:
        log.exception("cannot classify model %s; recording it as served", ref.ref)
        return None


def build_charge(
    *,
    catalog: ModelCatalog | None,
    role: str,
    attribution: CallAttribution,
    requested: ModelRef,
    served: ModelRef,
    usage: Usage,
    prompt_ref: str | None,
    trace_id: str | None = None,
    duration_s: float | None = None,
    context: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    cached: bool = False,
    conversation_id: str | None = None,
    usage_by_model: Mapping[str, Usage] | None = None,
    failed: bool = False,
) -> ChargeData:
    """The ``budget.charged`` payload of one finished model call: the model pinned to its exact
    snapshot, priced by the runtime or the catalog, with its call parameters and the provenance of the
    briefing and skills added to its instructions (``context``). Shared by
    :class:`MeteredRuntime` and the chat's :class:`~orange_core.budget.meter.RequestMeter`."""
    parts = usage_by_model or {}
    cost, estimated = price_parts(served, usage, parts, catalog)
    served_rates = catalog.price_info(served)[0] if catalog is not None else None
    if served != requested and (served_rates is None or served_rates.price_usd(usage) is None):
        cost, estimated = price_usage(requested, usage, catalog)
    pin = pin_model(catalog, served)
    recorded = pin.ref if pin is not None else served
    if pin is not None and pin.pinning is Pinning.UNPINNED:
        log.warning("model %s is an alias without a known snapshot; the ledger records it as given", served.ref)
    return ChargeData(
        cost_usd=cost,
        cost_estimated=estimated,
        role=role,
        model=recorded.ref,
        requested_model=requested.ref if requested != recorded else None,
        served_model=served.ref if served != recorded else None,
        model_pinning=pin.pinning.value if pin is not None else None,
        model_release_date=pin.release_date if pin is not None else None,
        prompt_ref=prompt_ref,
        workspace_id=attribution.workspace_id,
        point_id=attribution.point_id,
        job_id=attribution.job_id,
        stage=attribution.stage,
        card=attribution.card,
        trace_id=trace_id,
        requests=usage.requests,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        duration_s=duration_s,
        context=context,
        params=params,
        cached=cached,
        conversation_id=conversation_id,
        failed=failed,
        usage_estimated=usage.estimated,
        usage_by_model={
            ref: part.model_dump(exclude_defaults=True) for ref, part in parts.items()
        } if len(parts) > 1 else None,
    )


def warn_unknown_price(data: ChargeData) -> None:
    """Log that a charged call has no known price (it is counted, but budgets do not see it)."""
    if data.cost_usd is None:
        log.warning(
            "no price known for %s (runtime reported none, not in the catalog); "
            "charged with unknown cost, budgets do not see it",
            data.model,
        )


def charge_idem(call: AgentCall[Any]) -> str | None:
    """Idempotency key of the ``budget.charged`` event for ``call`` (module docstring), or ``None``."""
    raw = call.metadata.get(IDEM_KEY)
    if raw is None or raw == "":
        return None
    return f"{IDEM_PREFIX}{raw}:{call.role}:{call.model.ref}"


def attempt_idem(key: str, attempt: int) -> str:
    """Ledger key of execution ``attempt`` (0-based) of the call charged under ``key``."""
    return key if attempt == 0 else f"{key}#attempt{attempt}"


@dataclass
class _Execution:
    """Ledger bookkeeping of one execution of a call with an idem (module docstring)."""

    key: str
    attempt: int
    interrupted: list[int] = field(default_factory=list)


class _InFlight:
    """In-flight markers: ``<cache>/budget-inflight/<sha256(key)[:40]>.json`` = ``{"key", "started"}``,
    where ``started`` is the highest execution index that was started and not yet charged."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def _path(self, key: str) -> Path:
        return self.root / f"{hashlib.sha256(key.encode('utf-8')).hexdigest()[:40]}.json"

    def started(self, key: str) -> int | None:
        try:
            data = json.loads(self._path(key).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError) as exc:
            log.warning("ignoring an unreadable in-flight marker for %s: %s", key, exc)
            return None
        if not isinstance(data, dict) or data.get("key") != key or not isinstance(data.get("started"), int):
            return None
        return int(data["started"])

    def mark(self, key: str, started: int) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(key)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps({"key": key, "started": started}), encoding="utf-8")
        os.replace(tmp, path)  # a kill leaves the old or the new marker, never half of one

    def clear(self, key: str) -> None:
        try:
            self._path(key).unlink()
        except FileNotFoundError:
            pass


def parse_estimate(value: Any) -> float:
    """``call.metadata["budget_estimate_usd"]`` as USD (missing → 0); raises
    :class:`~orange_core.budget.service.InvalidBudgetAmount` for non-numeric, NaN, infinite or
    negative values."""
    if value is None:
        return 0.0
    if isinstance(value, bool):
        raise InvalidBudgetAmount("the cost estimate must be a number", details={"amount": repr(value)})
    try:
        estimate = float(value)
    except (TypeError, ValueError):
        raise InvalidBudgetAmount(
            f"the cost estimate {value!r} is not a number", details={"amount": repr(value)}
        ) from None
    if not math.isfinite(estimate) or estimate < 0:
        raise InvalidBudgetAmount(
            f"the cost estimate {value!r} must be a finite number >= 0", details={"amount": repr(value)}
        )
    return estimate


def default_catalog(app_config: AppConfig | None = None) -> ModelCatalog | None:
    """The bundled catalog + user overrides, bound to ``app_config`` (default: ``~/.orange/config.toml``).

    Never raises: a broken ``models.toml`` falls back to the snapshot alone, a broken ``config.toml``
    to unbound provider ids, and a missing snapshot to provider-only pricing (or ``None`` without
    configured providers). Each fallback logs a warning.
    """
    if app_config is None:
        try:
            app_config = load_app_config()
        except ConfigError as exc:
            log.warning("cannot read the app config for catalog prices: %s", exc.message)
    try:
        return ModelCatalog.load(app_config=app_config)
    except CatalogInvalid as exc:
        log.warning("model overrides ignored for budget pricing: %s", exc.message)
    try:
        return ModelCatalog.load(app_config=app_config, overrides=[])
    except CatalogInvalid as exc:
        log.warning(
            "no model catalog for budget pricing; prices the runtime does not report stay unknown: %s",
            exc.message,
        )
        if app_config is not None and app_config.providers:
            # Keep the guard and explicit provider prices even without the bundled catalog.
            return ModelCatalog({}, providers=app_config.providers)
        return None


def metering_catalog(
    workspace: Workspace, catalog: ModelCatalog | None, app_config: AppConfig | None
) -> ModelCatalog | None:
    if catalog is None:
        catalog = default_catalog(app_config)
    elif app_config is not None:
        catalog = catalog.with_providers(app_config.providers)
    return catalog.with_budget(workspace.config.budget) if catalog is not None else None


def _context(result: AgentResult[Any]) -> dict[str, Any] | None:
    """The prompt provenance a decorator under the meter put on the result (``briefing``, ``skills``)."""
    metadata = getattr(result, "metadata", None) or {}
    context = {key: metadata[key] for key in ("briefing", "skills") if metadata.get(key)}
    return context or None


def _params(call: AgentCall[Any], result: AgentResult[Any]) -> dict[str, Any]:
    """:func:`call_params` plus the tools a decorator under the meter added to the call (``added_tools``
    in the result's metadata: ``load_skill``, :class:`~orange_core.agent_context.AgentContextRuntime`), so
    ``params.tools`` lists every tool the model was offered."""
    params = call_params(call)
    added = (getattr(result, "metadata", None) or {}).get("added_tools")
    if isinstance(added, list) and added:
        params["tools"] = sorted({*params.get("tools", ()), *(str(name) for name in added)})
    return params


class MeteredRuntime:
    """:class:`~orange_core.runtime_api.AgentRuntime` decorator that enforces budgets and writes the ledger.

    ``catalog`` defaults to :func:`default_catalog` (bound to ``app_config`` when given); pass a
    catalog explicitly to share one, or ``app_config`` so custom provider ids price correctly.
    """

    def __init__(
        self,
        inner: AgentRuntime,
        workspace: Workspace,
        budget: BudgetService | None = None,
        catalog: ModelCatalog | None = None,
        *,
        app_config: AppConfig | None = None,
    ) -> None:
        self.inner = inner
        self.workspace = workspace
        self.budget = budget if budget is not None else BudgetService(workspace)
        self.catalog = metering_catalog(workspace, catalog, app_config)
        self._inflight = _InFlight(workspace.paths.budget_inflight)

    def describe(self) -> dict[str, Any]:
        return {**self.inner.describe(), "metered": True}

    async def _offload(self, fn: Callable[..., R], *args: Any) -> R:
        if self.workspace.in_transaction:
            return fn(*args)
        return await asyncio.to_thread(fn, *args)

    async def run(self, call: AgentCall[T]) -> AgentResult[T]:
        if self.workspace.read_only:
            raise ReadOnlyWorkspace(
                "this workspace is read-only (written by a newer Orange); LLM calls cannot be charged to it",
                details={"workspace": str(self.workspace.root)},
            )
        if self.catalog is not None:
            self.catalog.require_prices([call.model, *call.fallback_models])
        estimate = parse_estimate(call.metadata.get(ESTIMATE_KEY))
        await self._offload(self.budget.check_call, call.attribution, estimate)
        key = charge_idem(call)
        execution = await self._offload(self._begin, key) if key is not None else None
        try:
            result = await self.inner.run(call)
        except Exception as exc:
            try:
                await self._offload(self._settle_failure, call, exc, execution)
            except Exception:  # the caller needs the reason the call failed, not this one
                log.exception("cannot charge the failed call of role %s", call.role)
            raise
        await self._offload(self._settle, call, self.charge_data(call, result), execution)
        return result

    # --- executions (module docstring) -----------------------------------------------------------
    def _begin(self, key: str) -> _Execution:
        events = self.workspace.events
        charged = 0
        while events.get_by_idem(attempt_idem(key, charged)) is not None:
            charged += 1
        started = self._inflight.started(key)
        execution = _Execution(key=key, attempt=charged)
        if started is not None and started >= charged:
            execution.interrupted = list(range(charged, started + 1))
            execution.attempt = started + 1
            log.warning(
                "%d earlier execution(s) of %s never returned; they are charged as interrupted",
                len(execution.interrupted),
                key,
            )
        self._inflight.mark(key, execution.attempt)
        return execution

    def _abandon(self, execution: _Execution) -> None:
        if execution.interrupted:
            self._inflight.mark(execution.key, execution.interrupted[-1])
        else:
            self._inflight.clear(execution.key)

    def _settle_failure(self, call: AgentCall[Any], exc: Exception, execution: _Execution | None) -> None:
        data = self.failure_data(call, exc)
        if data is not None:
            self._settle(call, data, execution)
        elif execution is not None:  # nothing spent; executions interrupted earlier stay pending
            self._abandon(execution)

    def _settle(self, call: AgentCall[Any], data: ChargeData, execution: _Execution | None) -> None:
        if execution is None:
            self.budget.record_charge(data, actor=Actor.agent(call.role), idem=None)
            warn_unknown_price(data)
            return
        entries: list[tuple[ChargeData, str | None]] = [
            (
                data.model_copy(
                    update={
                        "attempt": n,
                        "interrupted": True,
                        "failed": False,
                        "cost_estimated": True,
                        "trace_id": None,
                        "duration_s": None,
                    }
                ),
                attempt_idem(execution.key, n),
            )
            for n in execution.interrupted
        ]
        entries.append(
            (
                data.model_copy(update={"attempt": execution.attempt}),
                attempt_idem(execution.key, execution.attempt),
            )
        )
        self.budget.record_charges(entries, actor=Actor.agent(call.role))
        self._inflight.clear(execution.key)
        warn_unknown_price(data)

    def _pin(self, ref: ModelRef) -> PinResult | None:
        return pin_model(self.catalog, ref)

    def charge_data(self, call: AgentCall[Any], result: AgentResult[Any]) -> ChargeData:
        """The ``budget.charged`` payload for a finished call (model pinned to its exact snapshot,
        call parameters, cache flag)."""
        return build_charge(
            catalog=self.catalog,
            role=call.role,
            attribution=call.attribution,
            requested=call.model,
            served=result.model,
            usage=result.usage,
            prompt_ref=result.prompt_ref or call.prompt_ref,
            trace_id=result.trace_id,
            duration_s=result.duration_s,
            context=_context(result),
            params=_params(call, result),
            cached=result.cached,
            usage_by_model=result.usage_by_model,
        )

    def failure_data(self, call: AgentCall[Any], exc: Exception) -> ChargeData | None:
        """The ``budget.charged`` payload of a call that raised ``exc``, ``None`` when it used nothing."""
        details = exc.details if isinstance(exc, OrangeError) else {}
        try:
            parts = {
                str(ref): Usage.model_validate(part)
                for ref, part in (details.get("usage_by_model") or {}).items()
            }
            usage = Usage.model_validate(details.get("usage") or {})
            served = ModelRef.parse(list(parts)[-1]) if parts else call.model
        except (AttributeError, TypeError, ValueError):
            log.warning("ignoring malformed usage of a failed call of role %s", call.role)
            return None
        if not (usage.input_tokens or usage.output_tokens or usage.cost_usd):
            return None
        trace_id = details.get("trace_id")
        return build_charge(
            catalog=self.catalog,
            role=call.role,
            attribution=call.attribution,
            requested=call.model,
            served=served,
            usage=usage,
            prompt_ref=call.prompt_ref,
            trace_id=trace_id if isinstance(trace_id, str) else None,
            params=call_params(call),
            usage_by_model=parts,
            failed=True,
        )
