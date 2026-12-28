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

Foreground charges have no idempotency key. A durable step can supply one with
:func:`request_metering`; its step idem plus the meter's role, model and request number keys the charge.
Attempt selection and the charge append share one workspace transaction, so concurrent executions of one
step cannot lose charges. Requests that raised are charged only when they returned usage, as in
:class:`MeteredRuntime`.

The ``a``-prefixed methods run the blocking work (workspace transaction, file lock, ``fsync``) in a
worker thread so the event loop stays responsive. This module is framework-free (no pydantic-ai).
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

from orange_core.budget.metered import (
    IDEM_PREFIX,
    attempt_idem,
    build_charge,
    metering_catalog,
    warn_unknown_price,
)
from orange_core.budget.service import BudgetService
from orange_core.config import AppConfig
from orange_core.errors import ReadOnlyWorkspace
from orange_core.events import Actor, Event
from orange_core.models.catalog import ModelCatalog
from orange_core.runtime_api import CallAttribution, ModelRef, Usage
from orange_core.workspace import Workspace

__all__ = ["RequestMeter", "in_durable_job", "request_metering"]

log = logging.getLogger(__name__)

@dataclass
class _RequestContext:
    attribution: CallAttribution
    idem: str | None
    request_ids: Iterator[int] = field(default_factory=itertools.count)


_REQUEST_CONTEXT: ContextVar[_RequestContext | None] = ContextVar("orange_request_metering", default=None)


def in_durable_job() -> bool:
    """Whether the current request metering belongs to a durable job."""
    current = _REQUEST_CONTEXT.get()
    return current is not None and current.attribution.job_id is not None


@contextmanager
def request_metering(attribution: CallAttribution, *, idem: str | None = None) -> Iterator[None]:
    """Attribute embedding / reranking requests made in this context to a job, point or chat.

    The meter keeps its own role (``embedder`` / ``reranker``); the context supplies the other ledger
    fields. A durable step's ``idem`` namespaces its charge keys, without changing its step sequence.
    """
    token = _REQUEST_CONTEXT.set(_RequestContext(attribution, idem))
    try:
        yield
    finally:
        _REQUEST_CONTEXT.reset(token)


class RequestMeter:
    """Budget check + ledger entry per model request for one default attribution (module docstring).

    :func:`request_metering` can override the job / point / stage of embedding and reranking calls made
    in its scope; the role stays the meter's. ``params`` are the call parameters recorded with every
    charge (``ChargeData.params``); ``context`` the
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

    def _current(self) -> tuple[CallAttribution, str | None]:
        current = _REQUEST_CONTEXT.get()
        if current is None:
            return self.attribution, None
        return (
            current.attribution.model_copy(
                update={
                    "role": self.attribution.role,
                    "workspace_id": current.attribution.workspace_id or self.attribution.workspace_id,
                }
            ),
            current.idem,
        )

    def next_request_id(self) -> int | None:
        """Next request number of the current metering scope (shared by all model instances)."""
        current = _REQUEST_CONTEXT.get()
        return next(current.request_ids) if current is not None else None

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
        attribution, _ = self._current()
        self.budget.check_call(attribution)

    def charge(
        self,
        *,
        requested: ModelRef,
        served: ModelRef,
        usage: Usage,
        duration_s: float | None = None,
        trace_id: str | None = None,
        request_id: str | int | None = None,
        failed: bool = False,
    ) -> Event:
        """Commit the ``budget.charged`` of one finished model request."""
        attribution, step_idem = self._current()
        key = (
            f"{IDEM_PREFIX}{step_idem}:{attribution.role}:{requested.ref}:{request_id}"
            if step_idem and request_id is not None
            else None
        )
        data = build_charge(
            catalog=self.catalog,
            role=self.attribution.role,
            attribution=attribution,
            requested=requested,
            served=served,
            usage=usage,
            prompt_ref=self.prompt_ref,
            trace_id=trace_id,
            duration_s=duration_s,
            context=self.context,
            params=self.params,
            conversation_id=self.conversation_id,
            failed=failed,
        )
        if key is None:
            event = self.budget.record_charge(data, actor=Actor.agent(self.attribution.role), idem=None)
        else:
            with self.workspace.transaction():
                attempt = 0
                while self.workspace.events.get_by_idem(attempt_idem(key, attempt)) is not None:
                    attempt += 1
                if attempt:
                    data = data.model_copy(update={"attempt": attempt})
                event = self.budget.record_charge(
                    data,
                    actor=Actor.agent(self.attribution.role),
                    idem=attempt_idem(key, attempt),
                )
        warn_unknown_price(data)
        return event

    # --- async (blocking work in a worker thread) --------------------------------------------------
    async def _offload(self, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
        if self.workspace.in_transaction:
            return fn(*args, **kwargs)
        return await asyncio.to_thread(lambda: fn(*args, **kwargs))

    async def acheck(self, *models: ModelRef) -> None:
        await self._offload(self.check, *models)

    async def acharge(
        self,
        *,
        requested: ModelRef,
        served: ModelRef,
        usage: Usage,
        duration_s: float | None = None,
        trace_id: str | None = None,
        request_id: str | int | None = None,
        failed: bool = False,
    ) -> Event:
        result: Event = await self._offload(
            self.charge,
            requested=requested,
            served=served,
            usage=usage,
            duration_s=duration_s,
            trace_id=trace_id,
            request_id=request_id,
            failed=failed,
        )
        return result
