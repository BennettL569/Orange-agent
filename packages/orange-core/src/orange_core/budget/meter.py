""":class:`RequestMeter` — budget checks and ledger writes for model requests made outside an
:class:`~orange_core.runtime_api.AgentCall` (plan §5.9 "每次调用都记入预算账本").

The foreground chat (``POST …/chat``, ``orange_runtime.chat``) runs a pydantic-ai agent directly:
one turn may send several model requests (tool calls in between), streamed to the client. The
runtime wraps every model of the chat chain so that

* **before every model request** :meth:`RequestMeter.check` runs: a read-only workspace raises
  :class:`~orange_core.errors.ReadOnlyWorkspace`, a used-up project budget (or job / point budget,
  when the attribution names one) raises :class:`~orange_core.errors.BudgetExceeded` — before any
  token is spent;
* **after every model request** :meth:`RequestMeter.charge` commits one ``budget.charged`` with that
  request's usage and the model that answered, built by
  :func:`~orange_core.budget.metered.build_charge` exactly like :class:`MeteredRuntime` builds it
  (pinned snapshot, runtime or catalog price, prompt reference, call parameters, the provenance of
  what was added to the prompt — ``context``, e.g. the project briefing's sources and hash), plus the
  chat's ``conversation_id``.

Charges have no idempotency key: foreground requests are never replayed. Requests that raised are not
charged (the contract gives no usage for them, as in :class:`MeteredRuntime`).

The ``a``-prefixed methods run the blocking work (workspace transaction, file lock, ``fsync``) in a
worker thread so the event loop stays responsive. This module is framework-free (no pydantic-ai).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from orange_core.budget.metered import build_charge, metering_catalog, warn_unknown_price
from orange_core.budget.service import BudgetService
from orange_core.config import AppConfig
from orange_core.errors import ReadOnlyWorkspace
from orange_core.events import Actor, Event
from orange_core.models.catalog import ModelCatalog
from orange_core.runtime_api import CallAttribution, ModelRef, Usage
from orange_core.workspace import Workspace

__all__ = ["RequestMeter"]

log = logging.getLogger(__name__)


class RequestMeter:
    """Budget check + ledger entry per model request for one attribution (see the module docstring).

    ``params`` are the call parameters recorded with every charge (``ChargeData.params``); ``context`` the
    provenance of what was added to the instructions (``ChargeData.context``: ``briefing`` — sources and
    hash — like :class:`~orange_core.agent_context.AgentContextRuntime` records for background calls);
    ``catalog`` defaults to :func:`~orange_core.budget.metered.default_catalog` (bound to
    ``app_config`` when given). Safe to share between concurrent tasks and threads.
    """

    def __init__(
        self,
        workspace: Workspace,
        *,
        attribution: CallAttribution,
        prompt_ref: str | None,
        params: dict[str, Any] | None = None,
        context: dict[str, Any] | None = None,
        conversation_id: str | None = None,
        budget: BudgetService | None = None,
        catalog: ModelCatalog | None = None,
        app_config: AppConfig | None = None,
    ) -> None:
        self.workspace = workspace
        self.attribution = attribution
        self.prompt_ref = prompt_ref
        self.params = dict(params) if params else None
        self.context = dict(context) if context else None
        self.conversation_id = conversation_id
        self.budget = budget if budget is not None else BudgetService(workspace)
        self.catalog = metering_catalog(workspace, catalog, app_config)

    # --- synchronous -------------------------------------------------------------------------------
    def check_prices(self, *models: ModelRef) -> None:
        if self.catalog is not None:
            self.catalog.require_prices(models)

    def check(self, *models: ModelRef) -> None:
        """Check write access, prices of the supplied chain and remaining budget before sending."""
        if self.workspace.read_only:
            raise ReadOnlyWorkspace(
                "this workspace is read-only (written by a newer Orange); model requests cannot be charged to it",
                details={"workspace": str(self.workspace.root)},
            )
        self.check_prices(*models)
        self.budget.check_call(self.attribution)

    def charge(
        self,
        *,
        requested: ModelRef,
        served: ModelRef,
        usage: Usage,
        duration_s: float | None = None,
        trace_id: str | None = None,
    ) -> Event:
        """Commit the ``budget.charged`` of one finished model request."""
        data = build_charge(
            catalog=self.catalog,
            role=self.attribution.role,
            attribution=self.attribution,
            requested=requested,
            served=served,
            usage=usage,
            prompt_ref=self.prompt_ref,
            trace_id=trace_id,
            duration_s=duration_s,
            context=self.context,
            params=self.params,
            conversation_id=self.conversation_id,
        )
        event = self.budget.record_charge(data, actor=Actor.agent(self.attribution.role))
        warn_unknown_price(data)
        return event

    # --- async (blocking work in a worker thread) --------------------------------------------------
    async def _offload(self, fn: Any, /, **kwargs: Any) -> Any:
        if self.workspace.in_transaction:
            return fn(**kwargs)
        return await asyncio.to_thread(lambda: fn(**kwargs))

    async def acheck(self) -> None:
        await self._offload(self.check)

    async def acharge(
        self,
        *,
        requested: ModelRef,
        served: ModelRef,
        usage: Usage,
        duration_s: float | None = None,
        trace_id: str | None = None,
    ) -> Event:
        result: Event = await self._offload(
            self.charge,
            requested=requested,
            served=served,
            usage=usage,
            duration_s=duration_s,
            trace_id=trace_id,
        )
        return result
