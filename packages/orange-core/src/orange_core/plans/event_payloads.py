"""Payload models of the ``plan.*`` events.

Registered when :mod:`orange_core.plans.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload
from orange_core.plans.model import PlanClaim, PlanContent, PlanRunItem, PlanValue

__all__ = ["PlanJudgedData", "PlanLockedData", "PlanMatchedData", "PlanSavedData"]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class PlanSavedData(BaseModel):
    """``data`` of ``plan.saved``."""

    model_config = _CONFIG

    plan: PlanContent | None
    """The whole draft; ``null`` discards it."""


class PlanLockedData(BaseModel):
    """``data`` of ``plan.locked``."""

    model_config = _CONFIG

    version: int
    title: str = ""
    """The card's title at the lock."""
    claim: PlanClaim
    plan: PlanContent
    contract: str
    """The exact text of ``contract.yaml``."""
    sha256: str
    """Of the bytes of ``contract``."""
    locked_at: str
    reason: str = ""
    """Why the plan changes (from version 2)."""
    experiment_id: str
    dir: str
    """``experiments/E0003-<slug>``: where the files are written."""
    draft_seq: int = 0
    """The draft that was locked: with ``count_earlier_runs`` it tells a repeated request from another one."""
    count_earlier_runs: bool = False
    """As requested at the first lock: runs imported before count for the plan."""


class PlanMatchedData(BaseModel):
    """``data`` of ``plan.matched``: only the named runs and metrics change, ``null`` forgets what was said."""

    model_config = _CONFIG

    runs: dict[str, PlanRunItem | None] = Field(default_factory=dict)
    values: dict[str, list[PlanValue] | Literal["not_measured"] | None] = Field(default_factory=dict)


class PlanJudgedData(BaseModel):
    """``data`` of ``plan.judged``."""

    model_config = _CONFIG

    version: int
    verdict: Literal["reached", "not_reached", "unclear"] | None
    """The user's own verdict; ``null`` takes it back."""
    note: str = ""


def register_payloads() -> None:
    from orange_core.plans import events as ev

    register_payload(ev.PLAN_SAVED, PlanSavedData)
    register_payload(ev.PLAN_LOCKED, PlanLockedData)
    register_payload(ev.PLAN_MATCHED, PlanMatchedData)
    register_payload(ev.PLAN_JUDGED, PlanJudgedData)
