""":class:`MeteredRuntime` — budget enforcement and ledger writes around any AgentRuntime (ARCHITECTURE.md §5).

For every call:

0. refuse to run on a **read-only** workspace (:class:`~orange_core.errors.ReadOnlyWorkspace`): the
   spend could not be recorded, so no money is spent either;
1. **pre-check** the project budget, the job budget (``call.attribution.job_id``) and the point
   budget (``call.attribution.point_id``) — :class:`~orange_core.errors.BudgetExceeded` is raised
   *before* any tokens are spent. ``call.metadata["budget_estimate_usd"]`` (optional, a finite
   number >= 0, else :class:`~orange_core.budget.service.InvalidBudgetAmount`) is checked against
   what remains;
2. run the inner runtime;
3. price the call: ``result.usage.cost_usd`` when the runtime reported it, else the catalog price
   (:meth:`~orange_core.models.catalog.ModelCatalog.price_usd`, ``cost_estimated=True``), else
   ``None`` (unknown price; counted, adds 0, logged as a warning). The catalog is loaded by
   default (bundled snapshot + ``~/.orange/models.toml``, bound to ``~/.orange/config.toml``
   providers), because some runtimes never report prices (genai-prices has no Qwen / DashScope
   prices);
4. pin the served model id (:meth:`~orange_core.models.catalog.ModelCatalog.pin`): the ledger
   records the exact snapshot id plus ``model_pinning`` / ``model_release_date`` (plan §5.9);
5. commit ``budget.charged``.

Idempotency: when ``call.metadata["idem"]`` is set, the ledger event's key is
``"budget.charged:<idem>:<role>:<requested model>"`` — its own namespace, so it never collides with
a domain event the same durable step commits under the step's idem (``EventStore`` keys are global
across event types), and calls of one step with different roles / models (a judge panel) are
charged separately. A replayed step re-runs the call with the same metadata and is not charged
twice. Several calls of one step with the *same* role and model must carry distinct idems (e.g.
``f"{step_idem}#{i}"``).

The result is returned unchanged. A call that pushes a scope over its limit is **not** turned into
an error after the fact (the answer was paid for); the *next* pre-check fails instead.

Calls that raise inside the inner runtime are not charged: the contract gives no usage for them.

Blocking work (file lock, ``fsync``) runs in a worker thread so the event loop stays responsive,
except when the calling thread already holds the workspace transaction (then it runs inline to
avoid self-deadlock). Safe to share between concurrent tasks and threads.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import Callable
from typing import Any, TypeVar

from pydantic import BaseModel

from orange_core.budget.events import ChargeData
from orange_core.budget.service import BudgetService, InvalidBudgetAmount
from orange_core.config import AppConfig, ConfigError, load_app_config
from orange_core.errors import ReadOnlyWorkspace
from orange_core.events import Actor, Event
from orange_core.models.catalog import ModelCatalog, Pinning, PinResult
from orange_core.models.errors import CatalogInvalid
from orange_core.runtime_api import AgentCall, AgentResult, AgentRuntime, ModelRef
from orange_core.workspace import Workspace

__all__ = [
    "ESTIMATE_KEY",
    "IDEM_KEY",
    "IDEM_PREFIX",
    "MeteredRuntime",
    "charge_idem",
    "default_catalog",
    "parse_estimate",
    "price_result",
]

log = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)
R = TypeVar("R")

IDEM_KEY = "idem"
ESTIMATE_KEY = "budget_estimate_usd"
#: Namespace of ``budget.charged`` idempotency keys.
IDEM_PREFIX = "budget.charged:"


def price_result(result: AgentResult[Any], catalog: ModelCatalog | None) -> tuple[float | None, bool]:
    """``(cost_usd, estimated)`` for a finished call: runtime price, else catalog price, else unknown."""
    if result.usage.cost_usd is not None:
        return float(result.usage.cost_usd), False
    if catalog is None:
        return None, False
    price = catalog.price_usd(result.model, result.usage)
    return (price, True) if price is not None else (None, False)


def charge_idem(call: AgentCall[Any]) -> str | None:
    """Idempotency key of the ``budget.charged`` event for ``call`` (module docstring), or ``None``."""
    raw = call.metadata.get(IDEM_KEY)
    if raw is None or raw == "":
        return None
    return f"{IDEM_PREFIX}{raw}:{call.role}:{call.model.ref}"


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
    to unbound provider ids, and a missing / broken snapshot to ``None`` (prices then unknown) —
    each with a warning.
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
        return None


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
        if catalog is None:
            catalog = default_catalog(app_config)
        elif app_config is not None:
            catalog = catalog.with_providers(app_config.providers)
        self.catalog: ModelCatalog | None = catalog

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
        estimate = parse_estimate(call.metadata.get(ESTIMATE_KEY))
        await self._offload(self.budget.check_call, call.attribution, estimate)
        result = await self.inner.run(call)
        await self._offload(self._charge, call, result)
        return result

    def _pin(self, ref: ModelRef) -> PinResult | None:
        if self.catalog is None:
            return None
        try:
            return self.catalog.pin(ref)
        except Exception:  # the call is paid for: never lose its ledger entry over pinning
            log.exception("cannot classify model %s; recording it as served", ref.ref)
            return None

    def charge_data(self, call: AgentCall[Any], result: AgentResult[Any]) -> ChargeData:
        """The ``budget.charged`` payload for a finished call (model pinned to its exact snapshot)."""
        cost, estimated = price_result(result, self.catalog)
        usage = result.usage
        att = call.attribution
        served = result.model
        pin = self._pin(served)
        recorded = pin.ref if pin is not None else served
        if pin is not None and pin.pinning is Pinning.UNPINNED:
            log.warning(
                "model %s is an alias without a known snapshot; the ledger records it as given", served.ref
            )
        return ChargeData(
            cost_usd=cost,
            cost_estimated=estimated,
            role=call.role,
            model=recorded.ref,
            requested_model=call.model.ref if call.model != recorded else None,
            served_model=served.ref if served != recorded else None,
            model_pinning=pin.pinning.value if pin is not None else None,
            model_release_date=pin.release_date if pin is not None else None,
            prompt_ref=result.prompt_ref or call.prompt_ref,
            workspace_id=att.workspace_id,
            point_id=att.point_id,
            job_id=att.job_id,
            stage=att.stage,
            trace_id=result.trace_id,
            requests=usage.requests,
            input_tokens=usage.input_tokens,
            output_tokens=usage.output_tokens,
            cache_read_tokens=usage.cache_read_tokens,
            cache_write_tokens=usage.cache_write_tokens,
            duration_s=result.duration_s,
        )

    def _charge(self, call: AgentCall[Any], result: AgentResult[Any]) -> Event:
        data = self.charge_data(call, result)
        event = self.budget.record_charge(data, actor=Actor.agent(call.role), idem=charge_idem(call))
        if data.cost_usd is None:
            log.warning(
                "no price known for %s (runtime reported none, not in the catalog); "
                "charged with unknown cost, budgets do not see it",
                data.model,
            )
        return event
