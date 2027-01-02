"""Identifiers.

Two families of ids exist in Orange:

* **Opaque ids** — ``<prefix>_<ULID>`` (e.g. ``evt_01JDQ7Z8K3M4N5P6Q7R8S9T0VW``). A ULID is a 48-bit
  millisecond timestamp followed by 80 random bits, encoded as 26 Crockford base32 characters, so
  ids sort by creation time. Ids generated in the same process within one millisecond are strictly
  increasing (the random part is incremented, as in the ULID monotonic spec); the timestamp comes from
  :func:`orange_core.clock.utcnow`, so frozen clocks give reproducible ordering. Ids are only an
  approximate time order across processes — the event log's ``seq`` is the authoritative order.
* **Display ids** — short, human-facing, per-workspace sequential ids such as ``P0007`` (research
  point), ``Q0001`` (inbox question), ``J0003`` (job), ``X0003`` (MVE), ``E0012`` (experiment).
  They are *allocated* by :meth:`orange_core.workspace.Workspace.allocate_display_id` from the
  projected ``counters`` slice: any ``*.created`` event (and ``run.imported``, ``assumption.recorded``) whose
  ``data.display_id`` is a display id bumps ``counters[prefix]`` to that number. The helpers here are pure.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Mapping
from datetime import UTC, datetime

from orange_core.clock import utcnow

__all__ = [
    "DISPLAY_ID_RE",
    "format_display_id",
    "is_display_id",
    "new_event_id",
    "new_id",
    "new_ulid",
    "next_display_id",
    "parse_display_id",
    "ulid_timestamp",
]

CROCKFORD32 = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_DECODE = {c: i for i, c in enumerate(CROCKFORD32)}
_ULID_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{26}$")
_PREFIX_RE = re.compile(r"^[a-z][a-z0-9]{0,15}$")
_RANDOM_BITS = 80
_RANDOM_MAX = (1 << _RANDOM_BITS) - 1

#: ``P0007`` → prefix ``P``, number 7. At least four digits; widens naturally past 9999.
DISPLAY_ID_RE = re.compile(r"^(?P<prefix>[A-Z]{1,3})(?P<number>\d{4,})$")
_DISPLAY_PREFIX_RE = re.compile(r"^[A-Z]{1,3}$")

_ulid_lock = threading.Lock()
_last_ms = -1
_last_rand = 0


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(CROCKFORD32[value & 31])
        value >>= 5
    return "".join(reversed(chars))


def new_ulid() -> str:
    """A 26-character, time-sortable ULID (Crockford base32, upper case); monotonic within a millisecond."""
    global _last_ms, _last_rand
    ms = int(utcnow().timestamp() * 1000)
    with _ulid_lock:
        if ms == _last_ms:
            # Same millisecond: increment the random part so ids stay strictly increasing.
            rand = _last_rand + 1
            if rand > _RANDOM_MAX:  # astronomically unlikely; borrow the next millisecond
                ms += 1
                rand = int.from_bytes(os.urandom(10), "big") >> 1
        else:
            # New millisecond (or the clock moved backwards, e.g. a test's frozen clock): ordering
            # follows the clock; uniqueness comes from 79 fresh random bits.
            rand = int.from_bytes(os.urandom(10), "big") >> 1  # top bit clear: room to increment
        _last_ms, _last_rand = ms, rand
    return _encode(ms, 10) + _encode(rand, 16)


def ulid_timestamp(value: str) -> datetime:
    """Creation time encoded in a ULID (or in a ``prefix_ULID`` id)."""
    ulid = value.rsplit("_", 1)[-1].upper()
    if not _ULID_RE.match(ulid):
        raise ValueError(f"not a ULID: {value!r}")
    ms = 0
    for ch in ulid[:10]:
        ms = (ms << 5) | _DECODE[ch]
    return datetime.fromtimestamp(ms / 1000, tz=UTC)


def new_id(prefix: str) -> str:
    """Opaque id ``<prefix>_<ULID>``; ``prefix`` is 1–16 lower-case alphanumerics starting with a letter."""
    if not _PREFIX_RE.match(prefix):
        raise ValueError(f"invalid id prefix {prefix!r} (expected lower-case letters/digits, e.g. 'evt')")
    return f"{prefix}_{new_ulid()}"


def new_event_id() -> str:
    """Event id: ``evt_`` + ULID."""
    return new_id("evt")


# --- display ids -------------------------------------------------------------------------------


def format_display_id(prefix: str, number: int) -> str:
    """``format_display_id("P", 7) == "P0007"``."""
    if not _DISPLAY_PREFIX_RE.match(prefix):
        raise ValueError(f"display id prefix must be 1-3 upper-case letters, got {prefix!r}")
    if number < 1:
        raise ValueError(f"display id numbers start at 1, got {number}")
    return f"{prefix}{number:04d}"


def parse_display_id(value: str) -> tuple[str, int]:
    """``"P0007" -> ("P", 7)``; raises ``ValueError`` for anything else."""
    m = DISPLAY_ID_RE.match(value)
    if not m:
        raise ValueError(f"not a display id: {value!r}")
    return m.group("prefix"), int(m.group("number"))


def is_display_id(value: object) -> bool:
    return isinstance(value, str) and DISPLAY_ID_RE.match(value) is not None


def next_display_id(
    counters: Mapping[str, int], prefix: str, reserved: Mapping[str, int] | None = None
) -> str:
    """Next free display id for ``prefix`` given the projected counters and in-flight reservations.

    Pure helper; to allocate safely use ``Workspace.allocate_display_id`` inside a transaction.
    """
    current = max(counters.get(prefix, 0), (reserved or {}).get(prefix, 0))
    return format_display_id(prefix, current + 1)
