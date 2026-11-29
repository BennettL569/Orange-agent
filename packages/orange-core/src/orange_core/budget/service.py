"""Budget limits, spend and reports for one workspace (plan §5.9, §5.5).

Scopes: ``project`` (the whole workspace), ``job`` (one explore / verify / scan job) and ``point``
(one research point). Money is stored in USD (provider prices are USD) and shown in
``[budget] currency`` using ``[budget] usd_to_cny`` — both read from ``orange.toml`` at query time,
so changing the FX rate re-prices limits and reports consistently.

Limit of a scope = base + raises, where

* base = the latest ``budget.limit_set`` for the scope, else the config default:
  project → ``[budget] project_limit`` (unset = no limit), job → ``[budget] explore_window``,
  point → ``[budget] per_point_verify``. Job pipelines whose budget differs from the default (a
  verify job, a user-chosen window) call :meth:`BudgetService.set_limit` when they start;
* raises = every ``budget.raised`` since that base ("add budget and continue").

Enforcement happens **before** each call (:meth:`BudgetService.check` / :meth:`check_call`): a scope
is exhausted once ``spent >= limit``. A call that starts under the limit is always charged in full,
even if it pushes the scope over: the overrun is not raised as an error after the fact; instead the
*next* check fails. (Re-raising after charging would throw away a result that was already paid for.)

Thread-safety: reads run inside ``Workspace.transaction()`` (or after ``refresh()`` on read-only
workspaces), so they see a consistent, up-to-date projection; writes go through ``Workspace.commit``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from orange_core.budget.events import (
    EVENT_CHARGED,
    EVENT_LIMIT_SET,
    EVENT_LITERATURE_USED,
    EVENT_RAISED,
    PROJECT_KEY,
    BudgetScope,
    BudgetState,
    Charge,
    ChargeData,
    LimitState,
    LiteratureUse,
    LiteratureUseData,
)
from orange_core.errors import BudgetExceeded, ValidationFailed
from orange_core.events import Actor, Event, NewEvent
from orange_core.runtime_api import CallAttribution
from orange_core.workspace import Workspace

__all__ = [
    "SUMMARY_DIMENSIONS",
    "BudgetService",
    "BudgetSummary",
    "InvalidBudgetAmount",
    "InvalidBudgetScope",
    "Money",
    "ScopeStatus",
    "SummaryRow",
]

SummaryBy = Literal["role", "stage", "point", "model", "day", "job"]
SUMMARY_DIMENSIONS: tuple[str, ...] = ("role", "stage", "point", "model", "day", "job")

_EPS = 1e-12


class InvalidBudgetScope(ValidationFailed):
    code = "budget.invalid_scope"


class InvalidBudgetAmount(ValidationFailed):
    code = "budget.invalid_amount"


class Money(BaseModel):
    model_config = ConfigDict(frozen=True)

    usd: float
    amount: float
    """``usd`` in ``currency``."""
    currency: str


class ScopeStatus(BaseModel):
    """Spend and limit of one scope. Amounts without ``_usd`` are in ``currency``."""

    model_config = ConfigDict(frozen=True)

    scope: BudgetScope
    id: str | None
    currency: str
    spent: float
    spent_usd: float
    limit: float | None
    limit_usd: float | None
    remaining: float | None
    remaining_usd: float | None
    exhausted: bool
    limit_source: Literal["set", "config", "none"]
    raised: float = 0.0
    calls: int = 0
    estimated_usd: float = 0.0
    unknown_cost_calls: int = 0


class SummaryRow(BaseModel):
    key: str | None
    calls: int = 0
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    cost: float = 0.0
    estimated_cost_usd: float = 0.0
    unknown_cost_calls: int = 0


class BudgetSummary(BaseModel):
    by: str
    currency: str
    rows: list[SummaryRow]
    total: SummaryRow


def _scope(scope: str | BudgetScope) -> BudgetScope:
    try:
        return BudgetScope(scope)
    except ValueError:
        raise InvalidBudgetScope(
            f"unknown budget scope {scope!r}",
            details={"scope": str(scope), "allowed": [s.value for s in BudgetScope]},
        ) from None


def _check_estimate(estimate_usd: float) -> None:
    """Reject NaN / infinite / negative estimates (NaN would pass every comparison)."""
    if (
        isinstance(estimate_usd, bool)
        or not isinstance(estimate_usd, (int, float))
        or not math.isfinite(estimate_usd)
        or estimate_usd < 0
    ):
        raise InvalidBudgetAmount(
            f"invalid cost estimate {estimate_usd!r}: must be a finite number >= 0",
            details={"amount": repr(estimate_usd)},
        )


def _key_fn(by: str) -> Callable[[Charge], str | None]:
    table: dict[str, Callable[[Charge], str | None]] = {
        "role": lambda c: c.role,
        "stage": lambda c: c.stage,
        "point": lambda c: c.point_id,
        "model": lambda c: c.model,
        "day": lambda c: c.day,
        "job": lambda c: c.job_id,
    }
    try:
        return table[by]
    except KeyError:
        raise ValidationFailed(
            f"cannot summarize by {by!r}", details={"by": by, "allowed": list(SUMMARY_DIMENSIONS)}
        ) from None


class BudgetService:
    """Budget queries and commands for one workspace."""

    def __init__(self, workspace: Workspace) -> None:
        self.workspace = workspace

    # --- currency ----------------------------------------------------------------------------------
    @property
    def currency(self) -> str:
        return self.workspace.config.budget.currency

    @property
    def usd_to_cny(self) -> float:
        return self.workspace.config.budget.usd_to_cny

    def to_currency(self, usd: float, currency: str | None = None) -> float:
        """Convert USD to ``currency`` (default: the configured display currency)."""
        return usd * self.usd_to_cny if (currency or self.currency) == "CNY" else usd

    def to_usd(self, amount: float, currency: str | None = None) -> float:
        return amount / self.usd_to_cny if (currency or self.currency) == "CNY" else amount

    def money(self, usd: float) -> Money:
        return Money(usd=usd, amount=self.to_currency(usd), currency=self.currency)

    # --- reading -------------------------------------------------------------------------------------
    @contextmanager
    def _state(self) -> Iterator[BudgetState]:
        ws = self.workspace
        if ws.read_only:
            ws.refresh()
            yield ws.state.budget
            return
        with ws.transaction():
            yield ws.state.budget

    def _norm(self, scope: str | BudgetScope, scope_id: str | None) -> tuple[BudgetScope, str]:
        sc = _scope(scope)
        if sc is BudgetScope.PROJECT:
            return sc, PROJECT_KEY
        if not scope_id:
            raise InvalidBudgetScope(
                f"a {sc.value} budget needs an id",
                details={"scope": sc.value, "allowed": [s.value for s in BudgetScope]},
            )
        return sc, scope_id

    def _default_limit(self, scope: BudgetScope) -> float | None:
        b = self.workspace.config.budget
        if scope is BudgetScope.PROJECT:
            return b.project_limit
        if scope is BudgetScope.JOB:
            return b.explore_window
        return b.per_point_verify

    def _limit_usd(self, scope: BudgetScope, entry: LimitState | None) -> tuple[float | None, str, float]:
        raised_usd = sum(self.to_usd(a, c) for a, c in entry.raises) if entry is not None else 0.0
        if entry is not None and entry.has_base:
            if entry.base_amount is None:
                return None, "set", raised_usd
            return self.to_usd(entry.base_amount, entry.base_currency) + raised_usd, "set", raised_usd
        default = self._default_limit(scope)
        if default is None:
            return None, "none", raised_usd
        return self.to_usd(default) + raised_usd, "config", raised_usd

    def _status_locked(self, state: BudgetState, scope: BudgetScope, key: str) -> ScopeStatus:
        totals = state.totals(scope, key)
        limit_usd, source, raised_usd = self._limit_usd(scope, state.limits.get((scope.value, key)))
        spent_usd = totals.cost_usd
        remaining_usd = None if limit_usd is None else limit_usd - spent_usd
        return ScopeStatus(
            scope=scope,
            id=key or None,
            currency=self.currency,
            spent=self.to_currency(spent_usd),
            spent_usd=spent_usd,
            limit=None if limit_usd is None else self.to_currency(limit_usd),
            limit_usd=limit_usd,
            remaining=None if remaining_usd is None else self.to_currency(remaining_usd),
            remaining_usd=remaining_usd,
            exhausted=limit_usd is not None and spent_usd >= limit_usd - _EPS,
            limit_source=source,  # type: ignore[arg-type]
            raised=self.to_currency(raised_usd),
            calls=totals.calls,
            estimated_usd=totals.estimated_usd,
            unknown_cost_calls=totals.unknown_cost_calls,
        )

    def status(self, scope: str | BudgetScope, scope_id: str | None = None) -> ScopeStatus:
        """Spend, limit and remaining budget of one scope (project ids are ignored)."""
        sc, key = self._norm(scope, scope_id)
        with self._state() as state:
            return self._status_locked(state, sc, key)

    def spent(self, scope: str | BudgetScope, scope_id: str | None = None) -> Money:
        """Money spent in a scope, in USD and in the display currency."""
        return self.money(self.status(scope, scope_id).spent_usd)

    def check(
        self, scope: str | BudgetScope, scope_id: str | None = None, estimate_usd: float = 0.0
    ) -> ScopeStatus:
        """Raise :class:`~orange_core.errors.BudgetExceeded` if the scope is exhausted, or if
        ``estimate_usd`` would exceed what remains; otherwise return the status."""
        _check_estimate(estimate_usd)
        st = self.status(scope, scope_id)
        self._enforce(st, estimate_usd)
        return st

    def _enforce(self, st: ScopeStatus, estimate_usd: float) -> None:
        if st.limit_usd is None or st.remaining_usd is None:
            return
        if st.exhausted or (estimate_usd > 0 and estimate_usd > st.remaining_usd + _EPS):
            raise BudgetExceeded(
                f"{st.scope.value} budget{f' {st.id}' if st.id else ''} exhausted: spent "
                f"{st.spent:.4f} of {st.limit:.4f} {st.currency}"
                + (f" (next call estimated at {self.to_currency(estimate_usd):.4f})" if estimate_usd else ""),
                details={
                    "scope": st.scope.value,
                    "id": st.id,
                    "currency": st.currency,
                    "limit": round(st.limit or 0.0, 6),
                    "spent": round(st.spent, 6),
                    "remaining": round(st.remaining or 0.0, 6),
                    "estimate": round(self.to_currency(estimate_usd), 6),
                    "limit_usd": round(st.limit_usd, 8),
                    "spent_usd": round(st.spent_usd, 8),
                    "estimate_usd": round(estimate_usd, 8),
                },
            )

    def check_call(self, attribution: CallAttribution, estimate_usd: float = 0.0) -> list[ScopeStatus]:
        """Check every scope a call is attributed to: project, then job, then point (one consistent read)."""
        _check_estimate(estimate_usd)
        scopes: list[tuple[BudgetScope, str]] = [(BudgetScope.PROJECT, PROJECT_KEY)]
        if attribution.job_id:
            scopes.append((BudgetScope.JOB, attribution.job_id))
        if attribution.point_id:
            scopes.append((BudgetScope.POINT, attribution.point_id))
        with self._state() as state:
            statuses = [self._status_locked(state, sc, key) for sc, key in scopes]
        for st in statuses:
            self._enforce(st, estimate_usd)
        return statuses

    # --- commands ----------------------------------------------------------------------------------
    def _amount_event(
        self,
        event_type: str,
        scope: str | BudgetScope,
        scope_id: str | None,
        amount: float | None,
        currency: str | None,
        actor: Actor | None,
        idem: str | None,
    ) -> Event:
        sc, key = self._norm(scope, scope_id)
        cur = currency or self.currency
        if cur not in ("CNY", "USD"):
            raise InvalidBudgetAmount(f"unsupported currency {cur!r}", details={"currency": cur})
        if amount is not None and (not math.isfinite(amount) or amount < 0):
            raise InvalidBudgetAmount(f"invalid amount {amount!r}", details={"amount": amount})
        if event_type == EVENT_RAISED and (amount is None or amount <= 0):
            raise InvalidBudgetAmount("a budget raise must be > 0", details={"amount": amount})
        data: dict[str, Any] = {
            "scope": sc.value,
            "id": key if sc is not BudgetScope.PROJECT else self.workspace.id,
            "amount": amount,
            "currency": cur,
        }
        subject = key if sc is not BudgetScope.PROJECT else self.workspace.id
        written = self.workspace.commit(
            NewEvent(type=event_type, actor=actor or Actor.user(), subject=subject, data=data, idem=idem)
        )
        return written[0]

    def set_limit(
        self,
        scope: str | BudgetScope,
        scope_id: str | None,
        amount: float | None,
        currency: str | None = None,
        *,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> Event:
        """Commit ``budget.limit_set`` (``amount=None`` = unlimited; replaces earlier raises)."""
        return self._amount_event(EVENT_LIMIT_SET, scope, scope_id, amount, currency, actor, idem)

    def raise_limit(
        self,
        scope: str | BudgetScope,
        scope_id: str | None,
        amount: float,
        currency: str | None = None,
        *,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> Event:
        """Commit ``budget.raised`` ("add budget and continue")."""
        return self._amount_event(EVENT_RAISED, scope, scope_id, amount, currency, actor, idem)

    def record_charge(
        self, data: ChargeData, *, actor: Actor | None = None, idem: str | None = None
    ) -> Event:
        """Commit one ``budget.charged`` event (normally done by :class:`MeteredRuntime`)."""
        return self.record_charges([(data, idem)], actor=actor)[0]

    def record_charges(
        self, entries: Iterable[tuple[ChargeData, str | None]], *, actor: Actor | None = None
    ) -> list[Event]:
        """Commit several ``budget.charged`` events ``(data, idem)`` atomically (one transaction)."""
        batch = [
            NewEvent(
                type=EVENT_CHARGED,
                actor=actor or Actor.agent(data.role),
                subject=data.job_id or data.point_id,
                data=data.event_data(),
                idem=idem,
            )
            for data, idem in entries
        ]
        return self.workspace.commit(batch)

    def record_literature_use(
        self, data: LiteratureUseData, *, actor: Actor | None = None, idem: str | None = None
    ) -> Event | None:
        """Commit one ``budget.literature_used`` event; nothing is written when nothing was counted."""
        if not any(v > 0 for v in data.requests.values()) and not any(v > 0 for v in data.cache_hits.values()):
            return None
        event = NewEvent(
            type=EVENT_LITERATURE_USED,
            actor=actor or Actor.system("literature"),
            subject=data.job_id or data.point_id,
            data=data.model_dump(mode="json", exclude_none=True),
            idem=idem,
        )
        written = self.workspace.commit(event)
        return written[0] if written else None

    # --- reports -----------------------------------------------------------------------------------
    def literature_uses(
        self, *, job_id: str | None = None, point_id: str | None = None
    ) -> list[LiteratureUse]:
        """``budget.literature_used`` entries (oldest first), optionally filtered."""
        with self._state() as state:
            return [
                u
                for u in state.literature
                if (job_id is None or u.job_id == job_id) and (point_id is None or u.point_id == point_id)
            ]

    def point_jobs(self) -> dict[str, str]:
        """Point id → the job that created it (points created outside a job are absent)."""
        with self._state() as state:
            return dict(state.point_jobs)

    def charges(self, *, job_id: str | None = None, point_id: str | None = None) -> list[Charge]:
        """Ledger entries (oldest first), optionally filtered."""
        with self._state() as state:
            return [
                c
                for c in state.charges
                if (job_id is None or c.job_id == job_id) and (point_id is None or c.point_id == point_id)
            ]

    def summary(
        self,
        by: SummaryBy | str = "role",
        *,
        job_id: str | None = None,
        point_id: str | None = None,
    ) -> BudgetSummary:
        """Spend grouped by ``role`` / ``stage`` / ``point`` / ``model`` / ``day`` (UTC) / ``job``.

        Rows are sorted by cost (descending) except ``day``, which is chronological. Calls without a
        value for the dimension are grouped under ``key=None``.
        """
        key_of = _key_fn(by)
        groups: dict[str | None, SummaryRow] = {}
        total = SummaryRow(key=None)
        for c in self.charges(job_id=job_id, point_id=point_id):
            for row in (groups.setdefault(key_of(c), SummaryRow(key=key_of(c))), total):
                row.calls += 1
                row.requests += c.requests
                row.input_tokens += c.input_tokens
                row.output_tokens += c.output_tokens
                row.cache_read_tokens += c.cache_read_tokens
                row.cache_write_tokens += c.cache_write_tokens
                if c.cost_usd is None:
                    row.unknown_cost_calls += 1
                else:
                    row.cost_usd += c.cost_usd
                    if c.estimated:
                        row.estimated_cost_usd += c.cost_usd
        rows = list(groups.values())
        for row in [*rows, total]:
            row.cost = self.to_currency(row.cost_usd)
        if by == "day":
            rows.sort(key=lambda r: r.key or "")
        else:
            rows.sort(key=lambda r: (-r.cost_usd, r.key is None, r.key or ""))
        return BudgetSummary(by=by, currency=self.currency, rows=rows, total=total)
