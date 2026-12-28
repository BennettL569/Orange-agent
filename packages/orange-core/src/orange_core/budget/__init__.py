"""Budget ledger and enforcement (plan §5.9, §5.5; ARCHITECTURE.md §4 slice ``budget``, §5).

* :mod:`~orange_core.budget.events` — the ``budget`` slice: ``budget.charged``,
  ``budget.limit_set``, ``budget.raised``.
* :mod:`~orange_core.budget.service` — :class:`BudgetService`: limits, spend, checks, summaries.
* :mod:`~orange_core.budget.metered` — :class:`MeteredRuntime`: AgentRuntime decorator that checks
  budgets before each call and writes ``budget.charged`` after it.
* :mod:`~orange_core.budget.meter` — :class:`RequestMeter`: the same check and ledger line per model
  request for the foreground chat (requests made outside an ``AgentCall``).
"""

from __future__ import annotations

from orange_core.budget.events import (
    EVENT_CHARGED,
    EVENT_LIMIT_SET,
    EVENT_RAISED,
    BudgetScope,
    BudgetState,
    Charge,
    ChargeData,
    LimitSetData,
    RaisedData,
)
from orange_core.budget.meter import RequestMeter, in_durable_job, request_metering
from orange_core.budget.metered import (
    ESTIMATE_KEY,
    IDEM_KEY,
    IDEM_PREFIX,
    MeteredRuntime,
    build_charge,
    call_params,
    charge_idem,
    clean_params,
    default_catalog,
    parse_estimate,
    price_result,
    price_usage,
)
from orange_core.budget.service import (
    SUMMARY_DIMENSIONS,
    BudgetService,
    BudgetSummary,
    InvalidBudgetAmount,
    InvalidBudgetScope,
    Money,
    ScopeStatus,
    SummaryRow,
)

__all__ = [
    "ESTIMATE_KEY",
    "EVENT_CHARGED",
    "EVENT_LIMIT_SET",
    "EVENT_RAISED",
    "IDEM_KEY",
    "IDEM_PREFIX",
    "SUMMARY_DIMENSIONS",
    "BudgetScope",
    "BudgetService",
    "BudgetState",
    "BudgetSummary",
    "Charge",
    "ChargeData",
    "InvalidBudgetAmount",
    "InvalidBudgetScope",
    "LimitSetData",
    "MeteredRuntime",
    "Money",
    "RaisedData",
    "RequestMeter",
    "ScopeStatus",
    "SummaryRow",
    "build_charge",
    "call_params",
    "charge_idem",
    "clean_params",
    "default_catalog",
    "in_durable_job",
    "parse_estimate",
    "price_result",
    "price_usage",
    "request_metering",
]
