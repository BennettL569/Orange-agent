"""Append-only, crash-tolerant event log (ARCHITECTURE.md §4).

Layout: ``<root>/YYYY-MM.jsonl`` (UTC month of the batch timestamp) plus ``<root>/.lock``.

Guarantees
----------
* **Strictly increasing ``seq``** (1, 2, 3, …) across files. Appends hold an exclusive lock that is
  both process-wide (a shared ``threading.RLock`` per log, so several ``EventStore`` objects on the
  same directory in one process cooperate) and cross-process (``filelock`` on ``.lock``). The lock is
  re-entrant for the owning thread and is re-created in a forked child (``os.fork`` /
  ``multiprocessing`` with the ``fork`` start method).
* **Idempotency**: an event whose ``idem`` key was already written is not written again; the
  previously written :class:`Event` is returned in its place (also within one batch). Rollbacks
  (``workspace.rolled_back``, :mod:`orange_core.events.rollback`): a key that only events voided by the
  last rollback used is free again - repeating an action on something the rollback reopened writes a new
  event -, except for ``budget.*`` ledger events (money spent stays spent, an attempt is never charged
  twice). Lookups return the newest event with the key that is in effect.
* **Atomic batches**: one :meth:`EventStore.append` call is one batch. All its events share one
  timestamp, go into one file with a single ``write`` and are ``fsync``-ed before ``append`` returns
  (new files also fsync the directory). When a batch holds more than one event, every line carries
  the envelope extra ``"bend": <seq of the batch's last event>``; readers only accept a batch once
  its last line has been read, so a torn write (crash / power loss in the middle of a batch) never
  exposes half a batch — even if the tear falls exactly on a line boundary.
* **No uncommitted reads**: readers of a writable store take the same lock as writers, so they never
  see bytes of a write that is still in flight (and that may still be rolled back, e.g. on ENOSPC).
  Read-only stores (workspaces written by a newer Orange) never create or take the lock; they rely
  on batch markers and on re-reading the log if it shrinks.
* **Crash tolerance**: only newline-terminated lines of complete batches count. The next writer
  repairs the tail under the lock before appending: a tail that is a complete, valid continuation of
  the log that merely lacks its final newline (e.g. an editor dropped it) gets the newline; anything
  else (a torn line or an incomplete batch) is copied to ``<file>.discarded-<time>-<rand>`` and then
  cut off — never silently destroyed. A malformed *complete* line, a non-increasing ``seq`` or an
  incomplete batch followed by other events (e.g. a bad git merge) raises
  :class:`EventLogCorrupted` — silently dropping authoritative history would be worse.
* Events never land in a file that sorts before the newest existing file, even if the clock goes
  backwards across a month boundary, so reading files in name order yields ``seq`` order.
* **No shared mutable events**: the store caches raw line bytes, never :class:`Event` objects. Every
  call (``iter_events``, ``append``, ``get_by_idem``) parses fresh objects, so a reducer or caller
  that keeps and later mutates ``event.data`` cannot change what other readers (or a later replay)
  see.

The store keeps a small in-memory index (last seq, idem keys, first seq per file, recent raw lines)
and catches up with lines appended by other processes on every read/append. If a file shrinks
underneath it (external rewrite), or the last line it read is no longer where it was (another copy of the
workspace was put in the place of this one, or an older one restored), the index is rebuilt from scratch and
:attr:`EventStore.generation` is incremented so projections know to replay.
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
import uuid
from collections import deque
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

import filelock
from pydantic import ValidationError

from orange_core.clock import utcnow
from orange_core.errors import OrangeError, ReadOnlyWorkspace
from orange_core.events.envelope import ENVELOPE_VERSION, Event, NewEvent
from orange_core.events.payloads import check_payload, strict_payloads_enabled
from orange_core.events.rollback import ROLLED_BACK, effective_predicate, idem_survives_rollback
from orange_core.ids import new_event_id

__all__ = ["BATCH_END_KEY", "EventLogCorrupted", "EventLogLocked", "EventStore", "probe_event_log_version"]

log = logging.getLogger(__name__)

LOCK_NAME = ".lock"
#: Envelope extra marking multi-event batches: the ``seq`` of the batch's last event.
BATCH_END_KEY = "bend"
_MONTH_FILE_RE = re.compile(r"^\d{4}-\d{2}\.jsonl$")


class EventLogCorrupted(OrangeError):
    """The event log contains a malformed line or out-of-order sequence numbers."""

    code = "events.corrupted"
    http_status = 500


class EventLogLocked(OrangeError):
    """Another process held the event-log lock for longer than the timeout."""

    code = "events.lock_timeout"
    http_status = 503


class _ProcessLock:
    """Re-entrant lock = per-process ``RLock`` + cross-process ``FileLock`` on the same path.

    Fork-safe: a forked child must not use the parent's ``RLock`` (another parent thread may have held
    it at fork time) nor its ``FileLock`` (filelock refuses inherited instances), so both are re-created
    the first time the child uses the lock (and eagerly by an ``os.register_at_fork`` hook).
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._init_for_this_process()

    def _init_for_this_process(self) -> None:
        self._pid = os.getpid()
        self._rlock = threading.RLock()
        self._file = filelock.FileLock(self.path, thread_local=False)

    def acquire(self, timeout: float) -> None:
        if self._pid != os.getpid():  # pragma: no cover - exercised in forked children
            self._init_for_this_process()
        if not self._rlock.acquire(timeout=timeout):
            raise EventLogLocked(f"timed out waiting for {self.path}", details={"timeout_s": timeout})
        try:
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            self._file.acquire(timeout=timeout)
        except filelock.Timeout as exc:
            self._rlock.release()
            raise EventLogLocked(
                f"timed out waiting for {self.path}", details={"timeout_s": timeout}
            ) from exc
        except BaseException:
            self._rlock.release()
            raise

    def release(self) -> None:
        try:
            self._file.release()
        finally:
            self._rlock.release()


_process_locks: dict[str, _ProcessLock] = {}
_process_locks_guard = threading.Lock()


def _reinit_locks_after_fork() -> None:  # pragma: no cover - runs in forked children
    global _process_locks_guard
    _process_locks_guard = threading.Lock()
    for lock in list(_process_locks.values()):
        lock._init_for_this_process()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reinit_locks_after_fork)


def _process_lock(path: Path) -> _ProcessLock:
    key = os.path.realpath(path)
    with _process_locks_guard:
        lock = _process_locks.get(key)
        if lock is None:
            lock = _process_locks[key] = _ProcessLock(key)
        return lock


def _complete_lines(chunk: bytes) -> Iterator[tuple[bytes, int]]:
    """Yield ``(line_without_newline, end_offset)`` for every newline-terminated line in ``chunk``."""
    pos = 0
    while True:
        nl = chunk.find(b"\n", pos)
        if nl < 0:
            return
        yield chunk[pos:nl], nl + 1
        pos = nl + 1


def _fsync_dir(path: Path) -> None:
    try:
        fd = os.open(path, os.O_RDONLY)
    except OSError:  # pragma: no cover - platform specific
        return
    try:
        os.fsync(fd)
    except OSError:  # pragma: no cover - some filesystems refuse directory fsync
        pass
    finally:
        os.close(fd)


def _write_all(fd: int, payload: bytes) -> None:
    view = memoryview(payload)
    while view:
        written = os.write(fd, view)
        view = view[written:]


def _newer_event_version(line: bytes) -> int | None:
    """The integer ``v`` of a line that is a JSON object written by a newer Orange, else ``None``."""
    try:
        obj = json.loads(line)
    except (ValueError, UnicodeDecodeError):
        return None
    if isinstance(obj, dict):
        v = obj.get("v")
        if isinstance(v, int) and not isinstance(v, bool) and v > ENVELOPE_VERSION:
            return v
    return None


def probe_event_log_version(events_dir: Path) -> int:
    """Cheap probe of the event log's format version: the integer ``v`` of the last complete non-empty
    line of the newest month file (reads only the last ~64 KiB, never the whole log). Returns
    :data:`ENVELOPE_VERSION` on any problem (missing dir / file, unreadable or torn tail)."""
    try:
        names = sorted(n for n in os.listdir(events_dir) if _MONTH_FILE_RE.match(n))
        if not names:
            return ENVELOPE_VERSION
        with open(events_dir / names[-1], "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            start = max(0, size - 65536)
            fh.seek(start)
            chunk = fh.read()
    except OSError:
        return ENVELOPE_VERSION
    if start > 0:  # the first segment may be a partial line: drop it
        nl = chunk.find(b"\n")
        chunk = chunk[nl + 1 :] if nl >= 0 else b""
    if not chunk.endswith(b"\n"):  # a torn final line is not complete: drop it
        nl = chunk.rfind(b"\n")
        chunk = chunk[: nl + 1] if nl >= 0 else b""
    for line in reversed(chunk.split(b"\n")):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except (ValueError, UnicodeDecodeError):
            return ENVELOPE_VERSION
        if isinstance(obj, dict):
            v = obj.get("v")
            if isinstance(v, int) and not isinstance(v, bool):
                return v
        return ENVELOPE_VERSION
    return ENVELOPE_VERSION


class EventStore:
    """The authoritative event log of one workspace (``.orange/events``).

    ``read_only=True`` (workspaces written by a newer Orange): :meth:`append` and :meth:`locked`
    raise :class:`~orange_core.errors.ReadOnlyWorkspace`, and reads never create or take the lock.
    """

    def __init__(
        self,
        root: Path,
        *,
        lock_timeout: float = 30.0,
        recent_size: int = 4096,
        read_only: bool = False,
    ) -> None:
        self.root = Path(root)
        self.lock_timeout = lock_timeout
        self.read_only = read_only
        self._lock = _process_lock(self.root / LOCK_NAME)
        self._mutex = threading.RLock()  # guards the in-memory index; never held while waiting for _lock
        self._recent: deque[tuple[int, bytes]] = deque(maxlen=max(recent_size, 1))
        self.generation = 0
        """Incremented whenever the in-memory index had to be rebuilt because the log shrank or was replaced."""
        self._reset_index()

    def _reset_index(self) -> None:
        self._tail_name: str | None = None
        self._tail_offset = 0
        # the last event line that was read: (file name, offset, line). Event ids are unique, so the same
        # line at the same place means the same history
        self._last_line: tuple[str, int, bytes] | None = None
        self._last_seq = 0
        self._max_event_version = ENVELOPE_VERSION
        # every event written with an idem key, per key in seq order: (seq, type, line)
        self._idem: dict[str, list[tuple[int, str, bytes]]] = {}
        self._file_first_seq: dict[str, int] = {}
        self._rollbacks: list[tuple[int, bytes]] = []
        self._in_effect: tuple[int, Callable[[int], bool]] = (0, effective_predicate(None))
        self._recent.clear()

    # --- locking ------------------------------------------------------------------------------
    def _check_writable(self) -> None:
        if self.read_only:
            details: dict[str, object] = {"path": str(self.root)}
            if self._max_event_version > ENVELOPE_VERSION:
                details["event_version"] = self._max_event_version
                details["supported_event_version"] = ENVELOPE_VERSION
            raise ReadOnlyWorkspace(
                "this event log belongs to a workspace written by a newer Orange; it is read-only",
                details=details,
            )

    @contextmanager
    def _held(self) -> Iterator[None]:
        self._lock.acquire(self.lock_timeout)
        try:
            yield
        finally:
            self._lock.release()

    @contextmanager
    def locked(self) -> Iterator[EventStore]:
        """Hold the exclusive append lock (re-entrant for the current thread)."""
        self._check_writable()
        with self._held():
            yield self

    # --- reading ------------------------------------------------------------------------------
    def _month_names(self) -> list[str]:
        try:
            names = [n for n in os.listdir(self.root) if _MONTH_FILE_RE.match(n)]
        except FileNotFoundError:
            return []
        return sorted(names)

    def _parse(self, line: bytes, name: str, offset: int) -> Event:
        try:
            return Event.from_json(line)
        except (ValidationError, ValueError) as exc:
            newer = _newer_event_version(line)
            if newer is not None:
                raise ReadOnlyWorkspace(
                    "this workspace needs a newer Orange (its event log cannot be read by this version)",
                    details={
                        "event_version": newer,
                        "supported_event_version": ENVELOPE_VERSION,
                        "path": str(self.root / name),
                    },
                ) from exc
            raise EventLogCorrupted(
                f"malformed event in {name} at byte {offset}",
                details={"file": str(self.root / name), "offset": offset, "error": str(exc)[:500]},
            ) from exc

    def _corrupted(self, message: str, name: str, offset: int, **details: object) -> EventLogCorrupted:
        return EventLogCorrupted(
            message, details={"file": str(self.root / name), "offset": offset, **details}
        )

    def _scan(
        self, chunk: bytes, name: str, base: int, prev_seq: int
    ) -> tuple[list[tuple[Event, bytes]], int, bool]:
        """Parse the complete batches at the start of ``chunk`` (file ``name`` from byte ``base``).

        Returns ``(events_with_lines, consumed_bytes, has_pending)``: ``consumed_bytes`` ends after the
        last complete batch; ``has_pending`` tells whether complete lines of an unfinished batch follow.
        Raises :class:`EventLogCorrupted` for malformed lines, non-increasing seqs and broken batches.
        """
        out: list[tuple[Event, bytes]] = []
        pending: list[tuple[Event, bytes]] = []
        pending_end: int | None = None
        consumed = 0
        seq = prev_seq
        start = 0
        for line, end in _complete_lines(chunk):
            offset = base + start
            start = end
            if not line.strip():
                if not pending:
                    consumed = end
                continue
            event = self._parse(line, name, offset)
            if event.seq <= seq:
                raise self._corrupted(
                    f"non-increasing seq {event.seq} after {seq} in {name}", name, offset, seq=event.seq
                )
            seq = event.seq
            extra = event.model_extra or {}
            batch_end = extra.get(BATCH_END_KEY)
            if batch_end is not None and (
                isinstance(batch_end, bool) or not isinstance(batch_end, int) or batch_end < event.seq
            ):
                raise self._corrupted(
                    f"invalid batch marker {batch_end!r} on seq {event.seq} in {name}", name, offset
                )
            if pending and batch_end != pending_end:
                raise self._corrupted(
                    f"incomplete batch (ending at seq {pending_end}) followed by seq {event.seq} in {name}",
                    name,
                    offset,
                    seq=event.seq,
                )
            if batch_end is None or batch_end == event.seq:
                out.extend(pending)
                pending.clear()
                pending_end = None
                out.append((event, line))
                consumed = end
            else:
                pending.append((event, line))
                pending_end = batch_end
        return out, consumed, bool(pending)

    def _index(self, seq: int, event_type: str, idem: str | None, line: bytes, name: str, v: int) -> None:
        self._last_seq = seq
        if v > self._max_event_version:
            self._max_event_version = v
        if idem is not None:
            self._idem.setdefault(idem, []).append((seq, event_type, line))
        if event_type == ROLLED_BACK:
            self._rollbacks.append((seq, line))
        self._file_first_seq.setdefault(name, seq)
        self._recent.append((seq, line))

    def _idem_hit(self, idem: str) -> bytes | None:
        """Under ``_mutex``: the line of the newest event written with ``idem`` that still counts (module
        docstring: in effect under the last rollback, or a ``budget.*`` ledger event), else ``None``."""
        hits = self._idem.get(idem)
        if not hits:
            return None
        if self._rollbacks:
            last_seq, last_line = self._rollbacks[-1]
            if self._in_effect[0] != last_seq:
                self._in_effect = (last_seq, effective_predicate(Event.from_json(last_line)))
            in_effect = self._in_effect[1]
        else:
            in_effect = None
        for seq, event_type, line in reversed(hits):
            if in_effect is None or in_effect(seq) or idem_survives_rollback(event_type):
                return line
        return None

    def replaced(self) -> bool:
        """Whether the log no longer holds what was read from it: another copy of the workspace (or an older
        one) is in its place, or its last file is gone. Never raises; ``False`` when nobody can tell."""
        with self._mutex:
            if self._last_line is None:
                return False
            name, offset, line = self._last_line
            try:
                with open(self.root / name, "rb") as fh:
                    fh.seek(offset)
                    return fh.read(len(line)) != line
            except FileNotFoundError:
                return True
            except OSError:
                return False

    def refresh(self) -> list[Event]:
        """Read lines appended since the last call (by any process); returns the newly seen events."""
        if self.read_only:
            return self._refresh_index()
        with self._held():
            return self._refresh_index()

    def _refresh_index(self) -> list[Event]:
        with self._mutex:
            new: list[Event] = []
            if self.replaced():
                log.warning("event log %s was replaced by another one; re-reading the log", self.root)
                self._reset_index()
                self.generation += 1
            names = self._month_names()
            if self._tail_name is not None and self._tail_name not in names:
                log.warning("event log %s disappeared; re-reading the log", self.root / self._tail_name)
                self._reset_index()
                self.generation += 1
                names = self._month_names()
            for i, name in enumerate(names):
                if self._tail_name is not None and name < self._tail_name:
                    continue
                start = self._tail_offset if name == self._tail_name else 0
                path = self.root / name
                try:
                    with open(path, "rb") as fh:
                        size = os.fstat(fh.fileno()).st_size
                        if size < start:
                            log.warning(
                                "event log %s shrank from %d to %d bytes (rewritten externally or a "
                                "rolled-back write); re-reading the log",
                                path,
                                start,
                                size,
                            )
                            self._reset_index()
                            self.generation += 1
                            return self._refresh_index()
                        fh.seek(start)
                        chunk = fh.read()
                except FileNotFoundError:
                    continue
                items, consumed, pending = self._scan(chunk, name, start, self._last_seq)
                if pending and i < len(names) - 1:
                    raise self._corrupted(
                        f"incomplete batch at the end of {name} although newer files exist",
                        name,
                        start + consumed,
                    )
                for event, line in items:
                    self._index(event.seq, event.type, event.idem, line, name, event.v)
                    new.append(event)
                if items:
                    last = items[-1][1]
                    self._last_line = (name, start + chunk.rfind(last, 0, consumed), last)
                self._tail_name = name
                self._tail_offset = start + consumed
            return new

    @property
    def last_seq(self) -> int:
        """Highest committed ``seq`` on disk (0 for an empty log)."""
        self.refresh()
        with self._mutex:
            return self._last_seq

    @property
    def max_event_version(self) -> int:
        """Highest envelope ``v`` indexed (``ENVELOPE_VERSION`` for an empty or current log). A value
        greater than :data:`ENVELOPE_VERSION` means a newer Orange wrote this log: it is read-only.
        Refreshes first; callers that have just refreshed use :attr:`indexed_event_version` instead."""
        self.refresh()
        with self._mutex:
            return self._max_event_version

    @property
    def indexed_event_version(self) -> int:
        """Highest envelope ``v`` indexed so far, as of the last refresh (no scan, no lock)."""
        with self._mutex:
            return self._max_event_version

    def note_newer_version(self, version: int) -> None:
        """Record that a newer envelope ``v`` was seen (e.g. an unparseable newer line that was never
        indexed), so the store's own read-only refusals carry the version."""
        with self._mutex:
            if version > self._max_event_version:
                self._max_event_version = version

    def get_by_idem(self, idem: str) -> Event | None:
        """The event written with ``idem`` that counts (newest in effect, module docstring), or ``None``."""
        self.refresh()
        with self._mutex:
            hit = self._idem_hit(idem)
        return Event.from_json(hit) if hit is not None else None

    def rollbacks(self) -> list[Event]:
        """Every ``workspace.rolled_back`` event of the log, in ``seq`` order (fresh objects)."""
        self.refresh()
        with self._mutex:
            lines = [line for _, line in self._rollbacks]
        return [Event.from_json(line) for line in lines]

    def last_rollback(self) -> Event | None:
        """The last ``workspace.rolled_back`` event (``None`` if the workspace was never rolled back)."""
        self.refresh()
        with self._mutex:
            hit = self._rollbacks[-1] if self._rollbacks else None
        return Event.from_json(hit[1]) if hit is not None else None

    def effective_events(self, since_seq: int = 0) -> Iterator[Event]:
        """Like :meth:`iter_events`, but without the events a rollback voided (``workspace.rolled_back``,
        :mod:`orange_core.events.rollback`): for code that scans the log itself instead of reading the
        projection (explore reports, the writing / reviewing workflows).

        The rollback rule is taken *after* the snapshot of events, so a rollback committed meanwhile is
        honoured for the events yielded (they are judged by the rule in force now)."""
        events = self.iter_events(since_seq)
        in_effect = effective_predicate(self.last_rollback())
        return (event for event in events if in_effect(event.seq))

    def files(self) -> list[Path]:
        return [self.root / n for n in self._month_names()]

    def iter_events(self, since_seq: int = 0) -> Iterator[Event]:
        """Events with ``seq > since_seq`` in order (a snapshot up to the current last seq).

        Every call yields freshly parsed :class:`Event` objects; mutating them affects nobody else.
        """
        self.refresh()
        with self._mutex:
            last = self._last_seq
            if since_seq >= last:
                return iter(())
            if self._recent and self._recent[0][0] <= since_seq + 1:
                lines = [line for seq, line in self._recent if seq > since_seq]
                return (Event.from_json(line) for line in lines)
            firsts = sorted(self._file_first_seq.items())
        return self._iter_disk(since_seq, last, firsts)

    def read_all(self) -> list[Event]:
        return list(self.iter_events(0))

    def _iter_disk(self, since_seq: int, last: int, firsts: list[tuple[str, int]]) -> Iterator[Event]:
        # Only events up to ``last`` (complete batches already validated by refresh) are yielded, so
        # bytes of an unfinished batch or a torn line after them are never looked at.
        start_idx = 0
        for i, (_, first) in enumerate(firsts):
            if first <= since_seq + 1:
                start_idx = i
        for name, _first in firsts[start_idx:]:
            try:
                chunk = (self.root / name).read_bytes()
            except FileNotFoundError:  # pragma: no cover - deleted underneath us
                continue
            offset = 0
            for line, end in _complete_lines(chunk):
                if line.strip():
                    event = self._parse(line, name, offset)
                    if event.seq > last:
                        return
                    if event.seq > since_seq:
                        yield event
                offset = end

    # --- writing ------------------------------------------------------------------------------
    def append(self, events: Iterable[NewEvent]) -> list[Event]:
        """Append events as one atomic batch; returns one :class:`Event` per input.

        Inputs whose ``idem`` was already written (earlier, or earlier in this batch) are skipped and
        the previously written event is returned at their position - unless the last rollback voided every
        earlier event with that key (module docstring). The returned objects are fresh copies
        (JSON-normalized, not shared with the store or the caller's input).
        """
        self._check_writable()
        batch: Sequence[NewEvent] = list(events)
        if not batch:
            return []
        if strict_payloads_enabled():
            for new in batch:
                check_payload(new.type, new.data)
        with self._held():
            self._refresh_index()
            if self._max_event_version > ENVELOPE_VERSION:
                raise ReadOnlyWorkspace(
                    "this event log was written by a newer Orange; upgrade Orange to modify it",
                    details={
                        "event_version": self._max_event_version,
                        "supported_event_version": ENVELOPE_VERSION,
                        "path": str(self.root),
                    },
                )
            with self._mutex:
                self._repair_tail()
                plan: list[int | bytes] = []  # per input: index into ``fresh`` or a previously written line
                fresh: list[NewEvent] = []
                in_batch: dict[str, int] = {}
                for new in batch:
                    if new.idem is not None:
                        previous = self._idem_hit(new.idem)
                        if previous is not None:
                            plan.append(previous)
                            continue
                        if new.idem in in_batch:
                            plan.append(in_batch[new.idem])
                            continue
                        in_batch[new.idem] = len(fresh)
                    plan.append(len(fresh))
                    fresh.append(new)
                lines: list[bytes] = []
                if fresh:
                    first = self._last_seq + 1
                    extra = {BATCH_END_KEY: first + len(fresh) - 1} if len(fresh) > 1 else {}
                    ts = utcnow()
                    for i, new in enumerate(fresh):
                        draft = Event(
                            v=ENVELOPE_VERSION,
                            seq=first + i,
                            id=new_event_id(),
                            ts=ts,
                            type=new.type,
                            actor=new.actor,
                            subject=new.subject,
                            data=new.data,
                            idem=new.idem,
                            **extra,
                        )
                        lines.append(draft.to_json().encode("utf-8"))
                    name = f"{ts:%Y-%m}.jsonl"  # ts is aware UTC
                    if self._tail_name is not None and name < self._tail_name:
                        name = self._tail_name  # never write into a file older than the newest one
                    items = [
                        (first + i, new.type, new.idem, line)
                        for i, (new, line) in enumerate(zip(fresh, lines, strict=True))
                    ]
                    self._write_batch(name, items)
                return [Event.from_json(lines[p] if isinstance(p, int) else p) for p in plan]

    def _repair_tail(self) -> None:
        """Under the lock: deal with bytes after the last complete batch of the tail file."""
        name = self._tail_name
        if name is None:
            return
        path = self.root / name
        try:
            size = path.stat().st_size
        except FileNotFoundError:  # pragma: no cover - deleted underneath us
            return
        if size <= self._tail_offset:
            return
        with open(path, "rb") as fh:
            fh.seek(self._tail_offset)
            fragment = fh.read(size - self._tail_offset)
        if fragment.strip() and not fragment.endswith(b"\n"):
            # A complete, valid continuation of the log that only lacks the final newline (an editor
            # or merge tool dropped it, or a crash hit exactly before it): keep it.
            try:
                items, consumed, pending = self._scan(
                    fragment + b"\n", name, self._tail_offset, self._last_seq
                )
            except EventLogCorrupted:
                items, consumed, pending = [], 0, True
            if items and not pending and consumed == len(fragment) + 1:
                fd = os.open(path, os.O_WRONLY | os.O_APPEND)
                try:
                    _write_all(fd, b"\n")
                    os.fsync(fd)
                finally:
                    os.close(fd)
                log.warning(
                    "event log %s: completed %d event(s) whose final newline was missing", path, len(items)
                )
                for event, line in items:
                    self._index(event.seq, event.type, event.idem, line, name, event.v)
                last = items[-1][1]
                self._last_line = (name, self._tail_offset + fragment.rfind(last), last)
                self._tail_offset = size + 1
                return
        if fragment.strip():
            backup = self.root / f"{name}.discarded-{utcnow():%Y%m%dT%H%M%SZ}-{uuid.uuid4().hex[:6]}"
            fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
            try:
                _write_all(fd, fragment)
                os.fsync(fd)
            finally:
                os.close(fd)
            log.warning(
                "event log %s: moved %d bytes of an incomplete write (crash during a previous append) to %s",
                path,
                len(fragment),
                backup.name,
            )
        os.truncate(path, self._tail_offset)

    def _write_batch(self, name: str, items: list[tuple[int, str, str | None, bytes]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / name
        is_new = not path.exists()
        payload = b"".join(line + b"\n" for _, _, _, line in items)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
        try:
            start = os.fstat(fd).st_size
            try:
                _write_all(fd, payload)
                os.fsync(fd)
            except BaseException:
                try:
                    os.ftruncate(fd, start)
                except OSError:  # pragma: no cover - best effort rollback
                    log.exception("event log %s: could not roll back a failed write", path)
                raise
        finally:
            os.close(fd)
        if is_new:
            _fsync_dir(self.root)
        self._tail_name = name
        self._tail_offset = start + len(payload)
        last = items[-1][3]
        self._last_line = (name, self._tail_offset - len(last) - 1, last)
        for seq, event_type, idem, line in items:
            # lines written by this process are always at the current envelope version
            self._index(seq, event_type, idem, line, name, ENVELOPE_VERSION)
