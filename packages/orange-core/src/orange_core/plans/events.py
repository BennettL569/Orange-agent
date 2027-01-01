"""Projection slice ``plans`` (the experiment plans of the research points), ARCHITECTURE.md §4.

Event types owned here (``subject`` is always the point id ``P0007``)::

    plan.saved    {"plan": {<PlanContent>} | null}       the whole draft; null discards it
    plan.locked   {"version", "title", "claim": {"hypothesis", "method"}, "plan", "contract", "sha256", "locked_at",
                   "reason", "experiment_id", "dir", "draft_seq", "count_earlier_runs"}
                  ("contract": the exact text of contract.yaml; the draft is gone)
    plan.matched  {"runs": {"R0009": {<PlanRunItem>} | null},
                   "values": {"accuracy": [{<PlanValue>}] | "not_measured" | null}}
                  (only the named keys change; null forgets what was said)
    plan.judged   {"version", "verdict": "reached" | "not_reached" | "unclear" | null, "note"}

Consumed: ``point.purged`` removes the plan of the point.

Two counters, both log numbers: ``draft_seq`` (last ``plan.saved`` or ``plan.locked``, which removes the draft) and
``plan_seq`` (last ``plan.locked`` or ``plan.matched``). A plan is never part of the research point, so a saved
draft does not raise its revision. Reducers are pure, skip what they cannot use and replace the published models
instead of changing them.
The comparison with the results is never stored.
"""

from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from orange_core.events import EntityRow, Event, register_slice
from orange_core.plans.model import PlanClaim, PlanContent, PlanRunItem, PlanValue, norm
from orange_core.points.events import PURGED, claim_texts

__all__ = [
    "EVENT_TYPES",
    "PLAN_JUDGED",
    "PLAN_LOCKED",
    "PLAN_MATCHED",
    "PLAN_SAVED",
    "SLICE_NAME",
    "PlanVerdict",
    "PlanVersion",
    "PlansState",
    "PointPlan",
    "SaidItem",
    "SaidValues",
]

log = logging.getLogger(__name__)

SLICE_NAME = "plans"
PLAN_SAVED = "plan.saved"
PLAN_LOCKED = "plan.locked"
PLAN_MATCHED = "plan.matched"
PLAN_JUDGED = "plan.judged"
EVENT_TYPES = (PLAN_SAVED, PLAN_LOCKED, PLAN_MATCHED, PLAN_JUDGED)

#: The folder names files Orange writes: the log of an imported project is not trusted with a path.
_DIR_RE = re.compile(r"experiments/[A-Za-z0-9][A-Za-z0-9_-]*")
_FROZEN = ConfigDict(frozen=True)


class PlanVersion(BaseModel):
    """One locked version of a plan; it never changes."""

    model_config = _FROZEN

    version: int = Field(ge=1)
    title: str = ""
    """The card's title at the lock."""
    claim: PlanClaim = Field(default_factory=PlanClaim)
    plan: PlanContent
    contract: str
    """The exact text of ``contract.yaml``."""
    sha256: str
    locked_at: datetime
    locked_by: str = ""
    reason: str = ""
    experiment_id: str
    dir: str
    seq: int = 0
    """Log number of the lock."""

    def claim_differs(self, card: Any) -> bool:
        """Whether ``card``, as it is now, makes another claim than at this lock. Filling an empty method completes
        the claim, as for recorded evidence; a card that says what the plan says makes no other claim either."""
        (hypothesis, method), (new_hypothesis, new_method) = claim_texts(self.claim), claim_texts(card)
        planned = " ".join(self.plan.hypothesis.split())
        return new_hypothesis not in (planned, hypothesis) or bool(method and method != new_method)


class SaidItem(PlanRunItem):
    """What the user said a run is, and when."""

    at: datetime


class SaidValues(BaseModel):
    """Which values the user said are a planned metric, and when."""

    model_config = _FROZEN

    values: list[PlanValue] | Literal["not_measured"]
    at: datetime


class PlanVerdict(BaseModel):
    """The user's own verdict on what counts as success. Orange never judges that."""

    model_config = _FROZEN

    version: int
    verdict: Literal["reached", "not_reached", "unclear"]
    note: str = ""
    at: datetime


class PointPlan(BaseModel):
    """The experiment plan of one research point."""

    model_config = _FROZEN

    point_id: str
    draft: PlanContent | None = None
    draft_seq: int = 0
    draft_saved_at: datetime | None = None
    versions: tuple[PlanVersion, ...] = ()
    plan_seq: int = 0
    runs: dict[str, SaidItem] = Field(default_factory=dict)
    values: dict[str, SaidValues] = Field(default_factory=dict)
    """By metric name; look a metric up with :meth:`said_values`."""
    verdict: PlanVerdict | None = None
    updated_seq: int = 0

    @property
    def locked(self) -> PlanVersion | None:
        """The version in force."""
        return self.versions[-1] if self.versions else None

    def said_values(self, metric: str) -> SaidValues | None:
        return next((said for name, said in self.values.items() if norm(name) == norm(metric)), None)


@dataclass
class PlansState:
    """State of the ``plans`` slice (read it through :class:`~orange_core.plans.service.PlanService`)."""

    plans: dict[str, PointPlan] = field(default_factory=dict)

    def of(self, pid: str) -> PointPlan:
        return self.plans.get(pid) or PointPlan(point_id=pid)


def _skip(event: Event, why: object) -> None:
    log.warning("plans: ignoring malformed %s event #%d: %s", event.type, event.seq, why)


def _update(state: PlansState, event: Event, **changes: Any) -> None:
    pid = event.subject or ""
    state.plans[pid] = state.of(pid).model_copy(update={**changes, "updated_seq": event.seq})


def _on_saved(state: PlansState, event: Event) -> None:
    raw = event.data.get("plan")
    try:
        draft = None if raw is None else PlanContent.model_validate(raw)
    except ValidationError as exc:
        return _skip(event, exc)
    if event.subject:
        _update(state, event, draft=draft, draft_seq=event.seq, draft_saved_at=event.ts)


def _on_locked(state: PlansState, event: Event) -> None:
    pid = event.subject or ""
    try:
        version = PlanVersion.model_validate({**event.data, "locked_by": event.actor.id, "seq": event.seq})
    except ValidationError as exc:
        return _skip(event, exc)
    versions = state.of(pid).versions
    if not pid or version.version != len(versions) + 1 or not _DIR_RE.fullmatch(version.dir):
        return _skip(event, "unusable version number or folder")
    if hashlib.sha256(version.contract.encode("utf-8")).hexdigest() != version.sha256:
        return _skip(event, "the checksum is not that of the text")
    no_draft = {"draft": None, "draft_saved_at": None, "draft_seq": event.seq}
    _update(state, event, versions=(*versions, version), plan_seq=event.seq, **no_draft)


def _on_matched(state: PlansState, event: Event) -> None:
    pid = event.subject or ""
    plan = state.of(pid)
    if not plan.versions:
        return
    runs, values = dict(plan.runs), dict(plan.values)
    raw_runs, raw_values = event.data.get("runs"), event.data.get("values")
    for rid, raw in raw_runs.items() if isinstance(raw_runs, dict) else ():
        try:
            item = None if raw is None else SaidItem.model_validate({**raw, "at": event.ts})
        except (ValidationError, TypeError) as exc:
            _skip(event, exc)
            continue
        runs.pop(rid, None)
        if item is not None:
            runs[rid] = item
    for metric, raw in raw_values.items() if isinstance(raw_values, dict) else ():
        try:
            said = None if raw is None else SaidValues.model_validate({"values": raw, "at": event.ts})
        except ValidationError as exc:
            _skip(event, exc)
            continue
        values = {name: old for name, old in values.items() if norm(name) != norm(metric)}
        if said is not None:
            values[metric] = said
    _update(state, event, runs=runs, values=values, plan_seq=event.seq)


def _on_judged(state: PlansState, event: Event) -> None:
    pid = event.subject or ""
    if not state.of(pid).versions:
        return
    verdict = None
    if event.data.get("verdict") is not None:
        try:
            verdict = PlanVerdict.model_validate({**event.data, "at": event.ts})
        except ValidationError as exc:
            return _skip(event, exc)
    _update(state, event, verdict=verdict)


def _on_purged(state: PlansState, event: Event) -> None:
    state.plans.pop(event.subject or "", None)


def _rows(state: PlansState) -> Iterator[EntityRow]:
    for plan in tuple(state.plans.values()):
        last = plan.locked
        if last is None and plan.draft is None:
            continue
        yield EntityRow(
            kind="plan",
            id=plan.point_id,
            status="draft" if last is None else "locked",
            revision=len(plan.versions),
            data={
                "draft": plan.draft is not None,
                "experiment_id": last.experiment_id if last else None,
                "sha256": last.sha256 if last else None,
            },
            updated_seq=plan.updated_seq,
        )


register_slice(
    SLICE_NAME,
    initial=PlansState,
    reducers={
        PLAN_SAVED: _on_saved,
        PLAN_LOCKED: _on_locked,
        PLAN_MATCHED: _on_matched,
        PLAN_JUDGED: _on_judged,
        PURGED: _on_purged,
    },
    entity_rows=_rows,
)

from orange_core.plans.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
