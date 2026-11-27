"""Budget ledger and enforcement (plan §5.9, §5.5; ARCHITECTURE.md §4 slice ``budget``, §5).

* :mod:`~orange_core.budget.events` — the ``budget`` slice: ``budget.charged``,
  ``budget.limit_set``, ``budget.raised``.
* :mod:`~orange_core.budget.service` — :class:`BudgetService`: limits, spend, checks, summaries.
* :mod:`~orange_core.budget.metered` — :class:`MeteredRuntime`: AgentRuntime decorator that checks
  budgets before each call and writes ``budget.charged`` after it.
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
from orange_core.budget.metered import (
    ESTIMATE_KEY,
    IDEM_KEY,
    IDEM_PREFIX,
    MeteredRuntime,
    charge_idem,
    default_catalog,
    parse_estimate,
    price_result,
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
    "ScopeStatus",
    "SummaryRow",
    "charge_idem",
    "default_catalog",
    "parse_estimate",
    "price_result",
]
