"""Injectable wall clock (docs/dev/ARCHITECTURE.md §2: "time comes from orange_core.clock").

All Orange code reads the current time through :func:`utcnow` so tests can freeze or move it:

    with frozen_clock(datetime(2026, 11, 27, 12, tzinfo=UTC)) as clock:
        ...                 # utcnow() returns 2026-11-27T12:00:00Z
        clock.advance(60)   # ... and now 12:01:00Z

The override is process-global (not a context variable) on purpose: worker threads started by the
code under test must see the same frozen time as the test itself.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta

__all__ = [
    "FrozenClock",
    "format_ts",
    "frozen_clock",
    "parse_ts",
    "set_clock",
    "utcnow",
]

_lock = threading.Lock()
_clock: Callable[[], datetime] | None = None


def _as_utc(dt: datetime) -> datetime:
    """Return ``dt`` as an aware UTC datetime (naive values are interpreted as UTC)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def utcnow() -> datetime:
    """Current time as a timezone-aware UTC ``datetime`` (honours :func:`set_clock` overrides)."""
    clock = _clock
    if clock is None:
        return datetime.now(UTC)
    return _as_utc(clock())


def set_clock(clock: Callable[[], datetime] | None) -> None:
    """Install a clock function (returning naive-UTC or aware datetimes); ``None`` restores the system clock."""
    global _clock
    with _lock:
        _clock = clock


class FrozenClock:
    """A manually driven clock returned by :func:`frozen_clock`."""

    def __init__(self, start: datetime) -> None:
        self._now = _as_utc(start)
        self._lock = threading.Lock()

    def __call__(self) -> datetime:
        with self._lock:
            return self._now

    def set(self, dt: datetime) -> None:
        """Jump to ``dt`` (may go backwards; useful for clock-skew tests)."""
        with self._lock:
            self._now = _as_utc(dt)

    def advance(self, delta: float | timedelta) -> datetime:
        """Move forward by ``delta`` (seconds or a timedelta) and return the new time."""
        step = delta if isinstance(delta, timedelta) else timedelta(seconds=delta)
        with self._lock:
            self._now = self._now + step
            return self._now


@contextmanager
def frozen_clock(dt: datetime) -> Iterator[FrozenClock]:
    """Freeze :func:`utcnow` at ``dt`` for the duration of the block; restores the previous clock after."""
    previous = _clock
    clock = FrozenClock(dt)
    set_clock(clock)
    try:
        yield clock
    finally:
        set_clock(previous)


def format_ts(dt: datetime) -> str:
    """Canonical event/log timestamp: UTC, millisecond precision, ``Z`` suffix (``2026-11-27T12:00:00.000Z``)."""
    return _as_utc(dt).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def parse_ts(value: str) -> datetime:
    """Parse an ISO-8601 timestamp (``Z`` or offset suffix; naive means UTC) into an aware UTC datetime."""
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    return _as_utc(datetime.fromisoformat(text))
