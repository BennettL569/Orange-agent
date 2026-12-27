"""The ``budget`` projection slice and its event types (ARCHITECTURE.md §4, plan §5.9).

Event types (all owned by this module)
--------------------------------------
``budget.charged``
    One metered LLM call. ``subject`` = job id, else point id, else ``None``. ``data`` =
    :class:`ChargeData` (``model_dump(mode="json")``)::

        {"cost_usd": float | None, "cost_estimated": bool, "role", "model", "requested_model",
         "served_model", "model_pinning", "model_release_date", "prompt_ref", "workspace_id",
         "point_id", "job_id", "stage", "card"?, "trace_id", "requests", "input_tokens",
         "output_tokens", "cache_read_tokens", "cache_write_tokens", "duration_s", "attempt"?,
         "interrupted"?, "context"?, "params"?, "cached"?, "conversation_id"?, "failed"?,
         "usage_estimated"?, "usage_by_model"?}

    ``card`` (only when set) names the card of an exploration round a call works on before the card
    is a point (``r<round>:<index>``: the cheap screen and the judges' pre-scores), so cost reports
    can count that work per card instead of per job.

    ``context`` (only when set) is the prompt provenance of what Orange added to the call's
    instructions (:class:`~orange_core.agent_context.AgentContextRuntime`): ``{"briefing": {"sources":
    ["ORANGE.md", "memory/<name>", ...], "sha256": str}?, "skills": [{"name", "layer",
    "content_sha256", "mode": "inline" | "offered"}, ...]?}`` — which project briefing (by hash) and
    which skill versions shaped the output.

    ``attempt`` / ``interrupted`` appear only on entries for extra provider requests caused by a
    crash (:class:`~orange_core.budget.metered.MeteredRuntime`, "Executions"): ``attempt`` = the
    number of earlier charged executions of the same durable call; ``interrupted`` = the execution never
    returned (the process died during the call), so its cost is estimated from the execution that
    followed (``cost_estimated=true``).

    ``params`` (plan §5.20 "调用参数") are the call parameters: ``temperature``,
    ``max_output_tokens``, ``max_requests``, ``timeout_s``, ``output_language``, ``fallbacks`` (model
    refs), ``allow_needs_input``, ``tools`` (tool names); keys without a value are left out. Entries
    written before this field existed have none.

    ``cached`` (only when true): the answer came from the LLM request cache
    (:mod:`orange_core.llm_cache`); nothing was sent to a provider and the cost is 0.

    ``conversation_id`` (only for chat turns, stage ``chat``): the AG-UI thread id of the foreground
    conversation the model request belongs to.

    ``failed`` (only when true): the call raised an error after it had used tokens; no result came of it.
    ``usage_estimated`` (only when true): the provider left token counts out, Orange counted them from
    the text. ``usage_by_model`` (only when more than one model of the chain answered): the share of each
    model ref, priced separately; ``model`` is the one that answered last.

    ``cost_usd`` is the runtime-reported price, or — with ``cost_estimated=true`` — Orange's
    catalog price; ``None`` when no price is known (counted in ``unknown_cost_calls``, adds 0).
    The points slice adds ``cost_usd`` to ``point.cost_usd`` when ``point_id`` is set
    (``orange_core.shared_types``).

    Model ids (plan §5.9 "only record exact snapshot ids"): ``model`` is the exact snapshot when the
    catalog resolves the served id (``claude-sonnet-4-5`` → ``claude-sonnet-4-5-20250929``);
    ``model_pinning`` is :class:`~orange_core.models.catalog.Pinning` (``exact`` / ``resolved`` /
    ``undated`` / ``unpinned`` / ``unknown``, ``None`` without a catalog) and
    ``model_release_date`` the catalog release date (recorded so undated ids stay interpretable).
    ``requested_model`` = ``AgentCall.model`` and ``served_model`` = ``AgentResult.model``, each only
    when it differs from ``model``.
``budget.limit_set``
    ``data = {"scope": "project" | "job" | "point", "id": str, "amount": float | None,
    "currency": "CNY" | "USD" | None}``. Replaces the limit of the scope (``amount=None`` =
    unlimited) and discards earlier raises. Project-scope ids are ignored (one project per workspace).
``budget.raised``
    ``data = {"scope", "id", "amount": float > 0, "currency"?}``. Adds to the current limit
    ("追加预算").
``budget.literature_used``
    Literature requests of one lookup step of a job (plan P1-4: literature calls per point and job).
    ``subject`` = job id, else point id. ``data`` = :class:`LiteratureUseData`::

        {"job_id", "point_id", "stage", "card"?, "requests": {"openalex": 2, "crossref": 2, ...},
         "cache_hits": {"openalex": 1}}

    ``card`` as in ``budget.charged`` (the literature lookup of a card's cheap screen).

    ``requests`` counts requests sent over the network per service (retries included; an offline
    corpus counts its lookups), ``cache_hits`` answers served from the HTTP cache. One event per
    lookup step (a verification, an explore card, a domain scan), written only when something was
    counted, so the log grows by about one line per verified point.

The slice also remembers which job created each point (``point_jobs``): ``point.created`` events
written by a job carry the job's idempotency key ``<job_id>:a<attempt>:…`` (ARCHITECTURE.md §6). Cost
reports use it to share a job's unattributed spend (idea generation, screening) among its points.

A missing / ``null`` ``currency`` means the workspace's ``[budget] currency`` at query time.

Reducers are tolerant: malformed data is ignored (logged), never raised, so newer logs stay readable.
"""

from __future__ import annotations

import logging
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events import EntityRow, Event, register_slice

__all__ = [
    "EVENT_CHARGED",
    "EVENT_LIMIT_SET",
    "EVENT_LITERATURE_USED",
    "EVENT_RAISED",
    "PROJECT_KEY",
    "BudgetScope",
    "BudgetState",
    "Charge",
    "ChargeData",
    "LimitSetData",
    "LimitState",
    "LiteratureUse",
    "LiteratureUseData",
    "RaisedData",
    "Totals",
]

log = logging.getLogger(__name__)

EVENT_CHARGED = "budget.charged"
EVENT_LIMIT_SET = "budget.limit_set"
EVENT_RAISED = "budget.raised"
EVENT_LITERATURE_USED = "budget.literature_used"

#: Internal id of the (single) project scope.
PROJECT_KEY = ""

Currency = Literal["CNY", "USD"]


class BudgetScope(StrEnum):
    PROJECT = "project"
    JOB = "job"
    POINT = "point"


class ChargeData(BaseModel):
    """``data`` of ``budget.charged``."""

    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)

    cost_usd: float | None = None
    cost_estimated: bool = False
    role: str
    model: str
    requested_model: str | None = None
    served_model: str | None = None
    model_pinning: str | None = None
    model_release_date: str | None = None
    prompt_ref: str | None = None
    workspace_id: str | None = None
    point_id: str | None = None
    job_id: str | None = None
    stage: str | None = None
    card: str | None = None
    """Card of an exploration round the call works on before it is a point (``r1:3``); see the
    module docstring."""
    trace_id: str | None = None
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    duration_s: float | None = None
    attempt: int = 0
    """Earlier charged (or interrupted) executions of the same durable call (0 = the first; see the
    module docstring). Executions that failed before they used anything are not charged or counted."""
    interrupted: bool = False
    """The execution never returned; its cost is an estimate (see the module docstring)."""
    context: dict[str, Any] | None = None
    """Prompt provenance of the briefing and skills added to the call (see the module docstring)."""
    params: dict[str, Any] | None = None
    """Call parameters (temperature, max_output_tokens, max_requests, timeout_s, output_language,
    fallbacks, allow_needs_input, tools); see the module docstring."""
    cached: bool = False
    """Served from the LLM request cache: nothing was sent, cost 0."""
    conversation_id: str | None = None
    """AG-UI thread id of a chat turn (stage ``chat``)."""
    failed: bool = False
    """The call raised an error after it had used tokens."""
    usage_estimated: bool = False
    """The provider left token counts out; they were counted from the text."""
    usage_by_model: dict[str, dict[str, Any]] | None = None
    """Share of each model when more than one answered (see the module docstring)."""

    def event_data(self) -> dict[str, Any]:
        """``data`` of the ``budget.charged`` event: ``card`` / ``attempt`` / ``interrupted`` /
        ``context`` / ``params`` / ``cached`` / ``conversation_id`` / ``failed`` / ``usage_estimated`` /
        ``usage_by_model`` only when set, so ordinary ledger lines keep their shape."""
        data = self.model_dump(mode="json")
        if self.context is None:
            data.pop("context", None)
        if self.card is None:
            data.pop("card", None)
        if not self.attempt:
            data.pop("attempt", None)
        if not self.interrupted:
            data.pop("interrupted", None)
        if self.params is None:
            data.pop("params", None)
        if not self.cached:
            data.pop("cached", None)
        if self.conversation_id is None:
            data.pop("conversation_id", None)
        for name in ("failed", "usage_estimated", "usage_by_model"):
            if not data[name]:
                del data[name]
        return data


class LimitSetData(BaseModel):
    """``data`` of ``budget.limit_set``."""

    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)

    scope: BudgetScope
    id: str = ""
    amount: float | None = Field(default=None, ge=0)
    currency: Currency | None = None
    """``None`` = the configured ``[budget] currency``."""


class RaisedData(BaseModel):
    """``data`` of ``budget.raised``."""

    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)

    scope: BudgetScope
    id: str = ""
    amount: float = Field(gt=0)
    currency: Currency | None = None
    """``None`` = the configured ``[budget] currency`` (the brief's ``{scope, id, amount}`` shape)."""


class LiteratureUseData(BaseModel):
    """``data`` of ``budget.literature_used``."""

    model_config = ConfigDict(extra="allow", use_attribute_docstrings=True)

    job_id: str | None = None
    point_id: str | None = None
    stage: str | None = None
    card: str | None = None
    """Card of an exploration round (``r1:3``) for the lookup of a card's cheap screen."""
    requests: dict[str, int] = Field(default_factory=dict)
    """Requests sent over the network per service (retries included)."""
    cache_hits: dict[str, int] = Field(default_factory=dict)
    """Answers served from the HTTP cache per service."""


# ============================================================================================
# state
# ============================================================================================


@dataclass(slots=True)
class Charge:
    """Compact ledger entry kept in memory for summaries."""

    seq: int
    day: str
    role: str
    stage: str | None
    point_id: str | None
    job_id: str | None
    model: str
    cost_usd: float | None
    estimated: bool
    requests: int
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int
    cache_write_tokens: int
    card: str | None = None
    """Card of an exploration round (``r1:3``) for work done before the card is a point."""


@dataclass(slots=True)
class LiteratureUse:
    """Compact ``budget.literature_used`` entry kept in memory for reports."""

    seq: int
    day: str
    job_id: str | None
    point_id: str | None
    stage: str | None
    requests: dict[str, int]
    cache_hits: dict[str, int]
    card: str | None = None


@dataclass(slots=True)
class Totals:
    calls: int = 0
    requests: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    estimated_usd: float = 0.0
    """Part of ``cost_usd`` computed from catalog prices (runtime reported none)."""
    unknown_cost_calls: int = 0
    last_seq: int = 0

    def add(self, c: Charge) -> None:
        self.calls += 1
        self.requests += c.requests
        self.input_tokens += c.input_tokens
        self.output_tokens += c.output_tokens
        self.cache_read_tokens += c.cache_read_tokens
        self.cache_write_tokens += c.cache_write_tokens
        if c.cost_usd is None:
            self.unknown_cost_calls += 1
        else:
            self.cost_usd += c.cost_usd
            if c.estimated:
                self.estimated_usd += c.cost_usd
        self.last_seq = max(self.last_seq, c.seq)


@dataclass(slots=True)
class LimitState:
    has_base: bool = False
    base_amount: float | None = None
    base_currency: str | None = None
    """``None`` = the configured display currency."""
    raises: list[tuple[float, str | None]] = field(default_factory=list)
    revision: int = 0
    last_seq: int = 0


@dataclass
class BudgetState:
    """State of the ``budget`` slice (``workspace.state.budget``)."""

    charges: list[Charge] = field(default_factory=list)
    literature: list[LiteratureUse] = field(default_factory=list)
    """``budget.literature_used`` entries, oldest first."""
    point_jobs: dict[str, str] = field(default_factory=dict)
    """Point id → id of the job that created it (points created outside a job are absent)."""
    project: Totals = field(default_factory=Totals)
    jobs: dict[str, Totals] = field(default_factory=dict)
    points: dict[str, Totals] = field(default_factory=dict)
    limits: dict[tuple[str, str], LimitState] = field(default_factory=dict)

    def totals(self, scope: str, scope_id: str | None) -> Totals:
        if scope == BudgetScope.PROJECT:
            return self.project
        table = self.jobs if scope == BudgetScope.JOB else self.points
        return table.get(scope_id or "", Totals())


# ============================================================================================
# reducers
# ============================================================================================


def _int(value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return 0
    return max(int(value), 0)


def _cost(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    if math.isnan(value) or math.isinf(value) or value < 0:
        return None
    return value


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _card(value: Any) -> str | None:
    """A card label (``r1:3``), at most 64 characters (others dropped)."""
    text = _str(value)
    return text if text is not None and len(text) <= 64 else None


def _on_charged(state: BudgetState, event: Event) -> None:
    data = event.data
    charge = Charge(
        seq=event.seq,
        day=event.ts.date().isoformat(),
        role=_str(data.get("role")) or "unknown",
        stage=_str(data.get("stage")),
        point_id=_str(data.get("point_id")),
        job_id=_str(data.get("job_id")),
        model=_str(data.get("model")) or "unknown",
        cost_usd=_cost(data.get("cost_usd")),
        estimated=bool(data.get("cost_estimated", False)),
        requests=_int(data.get("requests")),
        input_tokens=_int(data.get("input_tokens")),
        output_tokens=_int(data.get("output_tokens")),
        cache_read_tokens=_int(data.get("cache_read_tokens")),
        cache_write_tokens=_int(data.get("cache_write_tokens")),
        card=_card(data.get("card")),
    )
    state.charges.append(charge)
    state.project.add(charge)
    if charge.job_id:
        state.jobs.setdefault(charge.job_id, Totals()).add(charge)
    if charge.point_id:
        state.points.setdefault(charge.point_id, Totals()).add(charge)


_SERVICE_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
#: ``<job_id>:a<attempt>:`` at the start of an idempotency key written by a job (ARCHITECTURE.md §6).
_JOB_IDEM_RE = re.compile(r"^(J\d+):a\d+:")


def _counts(value: Any) -> dict[str, int]:
    """``{service: count}`` with sane service names and positive integer counts (others dropped)."""
    if not isinstance(value, dict):
        return {}
    out: dict[str, int] = {}
    for key, count in value.items():
        n = _int(count)
        if isinstance(key, str) and _SERVICE_RE.match(key) and n > 0:
            out[key] = n
    return dict(sorted(out.items()))


def _on_literature_used(state: BudgetState, event: Event) -> None:
    data = event.data
    use = LiteratureUse(
        seq=event.seq,
        day=event.ts.date().isoformat(),
        job_id=_str(data.get("job_id")),
        point_id=_str(data.get("point_id")),
        stage=_str(data.get("stage")),
        requests=_counts(data.get("requests")),
        cache_hits=_counts(data.get("cache_hits")),
        card=_card(data.get("card")),
    )
    if use.requests or use.cache_hits:
        state.literature.append(use)


def _on_point_created(state: BudgetState, event: Event) -> None:
    match = _JOB_IDEM_RE.match(event.idem or "")
    if match and event.subject:
        state.point_jobs[event.subject] = match.group(1)


def _limit_key(scope: str, scope_id: str) -> tuple[str, str]:
    return (scope, PROJECT_KEY if scope == BudgetScope.PROJECT else scope_id)


def _parse(model: type[BaseModel], event: Event) -> Any:
    try:
        return model.model_validate(event.data)
    except ValueError as exc:
        log.warning("ignoring malformed %s event #%d: %s", event.type, event.seq, exc)
        return None


def _on_limit_set(state: BudgetState, event: Event) -> None:
    data = _parse(LimitSetData, event)
    if data is None or (data.scope != BudgetScope.PROJECT and not data.id):
        return
    entry = state.limits.setdefault(_limit_key(data.scope, data.id), LimitState())
    entry.has_base = True
    entry.base_amount = data.amount
    entry.base_currency = data.currency
    entry.raises = []
    entry.revision += 1
    entry.last_seq = event.seq


def _on_raised(state: BudgetState, event: Event) -> None:
    data = _parse(RaisedData, event)
    if data is None or (data.scope != BudgetScope.PROJECT and not data.id):
        return
    entry = state.limits.setdefault(_limit_key(data.scope, data.id), LimitState())
    entry.raises.append((data.amount, data.currency))
    entry.revision += 1
    entry.last_seq = event.seq


def _rows(state: BudgetState) -> Iterator[EntityRow]:
    """``state.db`` rows: one per scope that has spend or a limit (kind ``budget``, id ``scope:id``)."""
    keys: set[tuple[str, str]] = set(state.limits)
    if state.project.calls:
        keys.add((BudgetScope.PROJECT.value, PROJECT_KEY))
    keys.update((BudgetScope.JOB.value, j) for j in state.jobs)
    keys.update((BudgetScope.POINT.value, p) for p in state.points)
    for scope, scope_id in sorted(keys):
        totals = state.totals(scope, scope_id)
        limit = state.limits.get((scope, scope_id))
        data: dict[str, Any] = {
            "scope": scope,
            "id": scope_id or None,
            "calls": totals.calls,
            "spent_usd": round(totals.cost_usd, 8),
            "estimated_usd": round(totals.estimated_usd, 8),
            "unknown_cost_calls": totals.unknown_cost_calls,
            "input_tokens": totals.input_tokens,
            "output_tokens": totals.output_tokens,
        }
        if limit is not None:
            data["limit"] = (
                {"amount": limit.base_amount, "currency": limit.base_currency} if limit.has_base else None
            )
            data["raised"] = [{"amount": a, "currency": c} for a, c in limit.raises]
        yield EntityRow(
            kind="budget",
            id=f"{scope}:{scope_id}" if scope_id else scope,
            revision=limit.revision if limit is not None else 0,
            data=data,
            updated_seq=max(totals.last_seq, limit.last_seq if limit is not None else 0) or None,
        )


register_slice(
    "budget",
    initial=BudgetState,
    reducers={
        EVENT_CHARGED: _on_charged,
        EVENT_LIMIT_SET: _on_limit_set,
        EVENT_RAISED: _on_raised,
        EVENT_LITERATURE_USED: _on_literature_used,
        "point.created": _on_point_created,
    },
    entity_rows=_rows,
    # money spent stays spent: a rollback to an earlier snapshot never gives budget back
    keep_on_rollback=True,
)

from orange_core.events.payloads import register_payload as _register_payload  # noqa: E402

_register_payload(EVENT_CHARGED, ChargeData)
_register_payload(EVENT_LIMIT_SET, LimitSetData)
_register_payload(EVENT_RAISED, RaisedData)
_register_payload(EVENT_LITERATURE_USED, LiteratureUseData)
