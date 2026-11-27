"""Event envelope (ARCHITECTURE.md §4).

One JSON object per line in ``.orange/events/YYYY-MM.jsonl``::

    {"v":1,"seq":42,"id":"evt_01J...","ts":"2026-11-27T12:00:00.000Z","type":"point.created",
     "actor":{"kind":"user","id":"cli"},"subject":"P0007","data":{...},"idem":"optional key"}

Callers build :class:`NewEvent` (no ``seq``/``id``/``ts``); :class:`~orange_core.events.store.EventStore`
assigns those when appending and returns :class:`Event`.

Events appended together in one batch of more than one event also carry ``"bend": <seq of the
batch's last event>`` (an envelope extra) so that readers can tell a complete batch from a torn one.
"""

from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from orange_core.clock import format_ts

__all__ = ["ENVELOPE_VERSION", "EVENT_TYPE_RE", "Actor", "Event", "NewEvent"]

ENVELOPE_VERSION = 1

#: ``<aggregate>.<past_tense_verb>`` (more dotted segments allowed, e.g. ``point.score.updated``).
EVENT_TYPE_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")


class Actor(BaseModel):
    """Who caused an event: ``user`` (via ``cli``/``web``), an ``agent`` role, or ``system``."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["user", "agent", "system"]
    id: str = Field(min_length=1)

    @classmethod
    def user(cls, via: str = "cli") -> Actor:
        return cls(kind="user", id=via)

    @classmethod
    def agent(cls, role: str) -> Actor:
        return cls(kind="agent", id=role)

    @classmethod
    def system(cls, component: str = "orange") -> Actor:
        return cls(kind="system", id=component)


def _check_type(value: str) -> str:
    if not EVENT_TYPE_RE.match(value):
        raise ValueError(f"event type must look like '<aggregate>.<past_tense_verb>', got {value!r}")
    return value


class NewEvent(BaseModel):
    """An event to append. ``idem`` makes the append idempotent (durable-job replays)."""

    type: str
    actor: Actor
    subject: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    idem: str | None = None

    @field_validator("type")
    @classmethod
    def _valid_type(cls, v: str) -> str:
        return _check_type(v)


class Event(BaseModel):
    """A persisted event. Unknown envelope fields written by newer versions are kept (``extra="allow"``)."""

    model_config = ConfigDict(frozen=True, extra="allow")

    v: int = ENVELOPE_VERSION
    seq: int = Field(ge=1)
    id: str
    ts: datetime
    type: str
    actor: Actor
    subject: str | None = None
    data: dict[str, Any] = Field(default_factory=dict)
    idem: str | None = None

    @field_serializer("ts")
    def _ser_ts(self, ts: datetime) -> str:
        return format_ts(ts)

    def to_json(self) -> str:
        """Compact single-line JSON (the on-disk form, without trailing newline)."""
        return json.dumps(
            self.model_dump(mode="json", exclude_none=True), ensure_ascii=False, separators=(",", ":")
        )

    @classmethod
    def from_json(cls, line: str | bytes) -> Event:
        return cls.model_validate_json(line)
