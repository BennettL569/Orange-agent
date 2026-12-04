"""Rollbacks in an append-only log (plan §5.19 automatic snapshots, §8 Q17 "version history and rollback").

A rollback never removes events. It appends ``workspace.rolled_back``::

    {"to_commit": "<git commit>", "to_seq": N, "before_commit": "<snapshot taken before>",
     "effective": [[1, 40], [52, N]]}

``effective`` lists the inclusive ``seq`` ranges that were *in effect* right after event ``N`` - the state
the workspace returns to. The projection then follows one rule:

    Let R be the **last** ``workspace.rolled_back`` event of the log. An event e is in effect iff there is no
    R, or ``e.seq >= R.seq``, or ``e.seq`` lies in one of ``R.data.effective``'s ranges.

Events that are not in effect are folded only into slices registered with ``keep_on_rollback=True``
(display-id counters, so no id is ever handed out twice - job ids name DBOS workflows, paper and point ids
name folders; the budget, because money spent stays spent).

When a rollback to seq N is written, ``effective`` is computed from the log as it was at N
(:func:`effective_ranges_at`): ``[[1, N]]`` without an earlier rollback, else the ranges of the last
rollback R' with ``R'.seq <= N`` plus ``[R'.seq, N]``. Nested rollbacks and rolling back a rollback are
therefore exact, and only the last rollback event is needed to replay the log.

Idempotency keys follow the same rule (:class:`~orange_core.events.store.EventStore`): a key that only
voided events used is free again, so repeating an action on something the rollback reopened (answering a
reopened question again, saving a paper revision again …) writes a new event instead of returning the voided
one. Lookups by key return the newest event with that key that is in effect. The exception are the events of
:data:`IDEM_SURVIVES_ROLLBACK_PREFIXES` (:func:`idem_survives_rollback`): the budget ledger, whose slice
keeps folding voided events - money spent stays spent, and an execution attempt of an LLM call is never
charged twice.
"""

from __future__ import annotations

import bisect
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from orange_core.events.envelope import Event

__all__ = [
    "IDEM_SURVIVES_ROLLBACK_PREFIXES",
    "ROLLED_BACK",
    "effective_predicate",
    "effective_ranges_at",
    "idem_survives_rollback",
    "is_rollback",
    "merge_ranges",
    "parse_ranges",
]

ROLLED_BACK = "workspace.rolled_back"
#: Event types (prefixes) whose idempotency keys stay used when a rollback voids the event (module
#: docstring): the budget ledger.
IDEM_SURVIVES_ROLLBACK_PREFIXES: tuple[str, ...] = ("budget.",)


def idem_survives_rollback(event_type: str) -> bool:
    """Whether an event of this type keeps its idempotency key even when a rollback voided it."""
    return event_type.startswith(IDEM_SURVIVES_ROLLBACK_PREFIXES)


def is_rollback(event: Event) -> bool:
    return event.type == ROLLED_BACK


def merge_ranges(ranges: Iterable[Sequence[int]]) -> list[list[int]]:
    """Sorted, merged inclusive ranges (adjacent ranges are joined)."""
    items = sorted((int(a), int(b)) for a, b in ranges if int(a) <= int(b))
    out: list[list[int]] = []
    for a, b in items:
        if out and a <= out[-1][1] + 1:
            out[-1][1] = max(out[-1][1], b)
        else:
            out.append([a, b])
    return out


def parse_ranges(value: Any) -> list[list[int]]:
    """``effective`` of a rollback event as merged ranges (malformed entries are ignored)."""
    ranges: list[tuple[int, int]] = []
    if isinstance(value, list):
        for item in value:
            if (
                isinstance(item, (list, tuple))
                and len(item) == 2
                and all(isinstance(x, int) and not isinstance(x, bool) for x in item)
            ):
                ranges.append((item[0], item[1]))
    return merge_ranges(ranges)


def effective_predicate(rollback: Event | None) -> Callable[[int], bool]:
    """``seq -> in effect?`` for a log whose last rollback event is ``rollback`` (``None``: all)."""
    if rollback is None:
        return lambda seq: True
    ranges = parse_ranges(rollback.data.get("effective"))
    starts = [a for a, _ in ranges]
    since = rollback.seq

    def in_effect(seq: int) -> bool:
        if seq >= since:
            return True
        i = bisect.bisect_right(starts, seq) - 1
        return i >= 0 and ranges[i][0] <= seq <= ranges[i][1]

    return in_effect


def effective_ranges_at(rollbacks: Iterable[Event], seq: int) -> list[list[int]]:
    """The ranges in effect right after event ``seq`` (``rollbacks``: every rollback event of the log)."""
    earlier = [r for r in rollbacks if r.seq <= seq]
    if not earlier:
        return [[1, seq]] if seq >= 1 else []
    last = max(earlier, key=lambda r: r.seq)
    return merge_ranges([*parse_ranges(last.data.get("effective")), [last.seq, seq]])
