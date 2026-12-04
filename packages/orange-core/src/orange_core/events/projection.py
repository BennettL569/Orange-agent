"""Projection: fold the event log into a :class:`StateContainer` and mirror entity rows to ``state.db``.

Design choice (correct + simple)
--------------------------------
The in-memory state is **always rebuilt by replaying the whole log** when a workspace is opened;
``.orange-cache/state.db`` is *only a queryable mirror* (SQL over entity rows for the server and
``orange doctor``), never a source of truth that state is loaded from. Consequences:

* no snapshot-format versioning or partial-state bugs: reducers are the single code path;
* ``state.db`` can be deleted at any time (it is in the git-ignored cache) — it is rebuilt;
* on open the mirror is rewritten only when its ``last_seq`` / fingerprint (mirror schema, Orange
  version, slice set) differ from the projection, so repeated opens are cheap;
* after each commit only the slices touched by the new events are re-exported and only changed
  rows are written (one SQLite transaction, WAL mode).

Every mirror write happens while the event-log lock is held (commits and refreshes run inside
``Workspace.transaction``; :meth:`Projector.load` takes the lock for its final catch-up + sync), so
writes from several processes are serialized in ``seq`` order and a slow open can never overwrite
rows committed meanwhile by another process. As a second line of defence an incremental write first
checks (in the same SQLite transaction) that ``meta.last_seq`` has not gone *below* the seq this
projector last wrote; if it has, somebody wrote an older snapshot and the mirror is rewritten in full.

Rollbacks (``workspace.rolled_back``, :mod:`orange_core.events.rollback`) keep the log append-only: a
replay folds the events a rollback voided only into the ``keep_on_rollback`` slices. The last rollback
event is known before the replay starts (:meth:`EventStore.last_rollback`), so one pass suffices; a batch
that contains a rollback makes the projector replay the whole log in place (same container object) and
rewrite the mirror.

Replaying is fast for the expected log sizes (10⁴–10⁵ events). If that stops being true, the
optimisation is to persist pickled slice snapshots next to ``last_seq`` — the API here would not
change.

Mirror failures never break the in-memory projection:

* ``SQLITE_BUSY`` / ``SQLITE_LOCKED`` (another connection holds the database longer than the busy
  timeout) — the write is skipped and the next sync rewrites the mirror in full; the stale
  ``last_seq`` in ``meta`` also makes the next open repair it;
* real corruption (``SQLITE_CORRUPT`` / ``SQLITE_NOTADB``) — the files are renamed aside to
  ``state.db.corrupt-<time>`` (never unlinked under other connections) and a fresh mirror is written;
* anything else (disk full, read-only filesystem …) — logged, and the mirror is disabled for this
  process.

``updated_seq`` of a row: when the slice sets :attr:`EntityRow.updated_seq` it is used as is.
Otherwise incremental syncs stamp the seq of the batch in which the row changed, and a full rewrite
keeps the stamp of every row whose content is unchanged and stamps changed/new rows with the log head.
The stamp is therefore always ``>=`` the seq of the row's last change (exact for incremental
updates), so "rows changed since seq N" queries never miss a row.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from orange_core.clock import utcnow
from orange_core.events.envelope import Event
from orange_core.events.rollback import effective_predicate, is_rollback
from orange_core.events.slices import EntityRow, SliceSpec, StateContainer, registered_slices
from orange_core.events.store import EventStore

__all__ = ["MIRROR_SCHEMA_VERSION", "Projector", "StateMirror"]

log = logging.getLogger(__name__)

MIRROR_SCHEMA_VERSION = 1

_DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS entities (
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    status TEXT,
    revision INTEGER NOT NULL DEFAULT 0,
    data_json TEXT NOT NULL,
    updated_seq INTEGER NOT NULL,
    PRIMARY KEY (kind, id)
);
CREATE INDEX IF NOT EXISTS entities_kind_status ON entities (kind, status);
"""

_BUSY_CODES = frozenset({sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
_CORRUPT_CODES = frozenset({sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_NOTADB})


def _primary_code(exc: sqlite3.Error) -> int | None:
    code = getattr(exc, "sqlite_errorcode", None)
    return code & 0xFF if isinstance(code, int) else None


def is_busy_error(exc: sqlite3.Error) -> bool:
    """``SQLITE_BUSY`` / ``SQLITE_LOCKED``: ordinary contention, never a reason to recreate the file."""
    return _primary_code(exc) in _BUSY_CODES


def is_corruption_error(exc: sqlite3.Error) -> bool:
    """``SQLITE_CORRUPT`` / ``SQLITE_NOTADB``: the database file itself is unusable."""
    return _primary_code(exc) in _CORRUPT_CODES


def _row_digest(row: EntityRow) -> str:
    payload = json.dumps(
        [row.kind, row.id, row.status, row.revision, row.data],
        sort_keys=True,
        default=str,
        ensure_ascii=False,
    )
    return hashlib.sha1(payload.encode("utf-8")).hexdigest()


def _data_json(row: EntityRow) -> str:
    return json.dumps(row.data, ensure_ascii=False, default=str, sort_keys=True)


class MirrorRegressed(Exception):
    """``meta.last_seq`` is older than what this projector last wrote (an older snapshot was written)."""


class StateMirror:
    """SQLite mirror of entity rows (``state.db``). Thread-safe; WAL journal."""

    def __init__(self, path: Path, *, timeout: float = 10.0) -> None:
        self.path = Path(path)
        self.timeout = timeout
        self._lock = threading.Lock()
        self._conn: sqlite3.Connection | None = None
        self._ident: tuple[int, int] | None = None  # (st_dev, st_ino) of the file last connected to
        self.generation = 0
        """Bumped whenever a connection is opened to a different file than before (first use, the file
        was deleted / replaced underneath us, or quarantined)."""

    def _current_ident(self) -> tuple[int, int] | None:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return None
        return (st.st_dev, st.st_ino)

    def changed_since(self, generation: int) -> bool:
        """True if the database file is not the one this mirror had at ``generation`` (deleted,
        replaced or recreated since) — the caller must then rewrite the mirror in full."""
        with self._lock:
            return generation != self.generation or self._current_ident() != self._ident

    def _connect(self) -> sqlite3.Connection:
        if self._conn is not None:
            if self._current_ident() == self._ident:
                return self._conn
            self._close_locked()  # state.db was deleted or replaced underneath us: reconnect
        self.path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=self.timeout, check_same_thread=False, isolation_level=None)
        try:
            ident = self._current_ident()
            if ident is None or ident != self._ident:
                self.generation += 1
            self._ident = ident
            # Switching to WAL needs an exclusive lock and SQLite reports SQLITE_BUSY at once (without
            # the busy handler) when another connection is creating / opening the database right now.
            deadline = time.monotonic() + self.timeout
            while True:
                try:
                    conn.execute("PRAGMA journal_mode=WAL")
                    break
                except sqlite3.OperationalError as exc:
                    if not is_busy_error(exc) or time.monotonic() >= deadline:
                        raise
                    time.sleep(0.02)
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.executescript(_DDL)
        except BaseException:
            conn.close()
            raise
        self._conn = conn
        return conn

    def _close_locked(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def quarantine(self) -> Path | None:
        """Move a corrupt ``state.db`` (and its ``-wal`` / ``-shm``) aside to ``state.db.corrupt-<time>``.

        Files are renamed, never unlinked, so other connections keep a consistent (if useless) view.
        If the file at ``path`` is no longer the one this mirror was connected to (another process
        already replaced it), nothing is moved. Returns the new path of the database, or ``None``.
        """
        with self._lock:
            ident = self._ident
            self._close_locked()
            self._ident = None
            try:
                st = os.stat(self.path)
            except FileNotFoundError:
                return None
            if ident is not None and (st.st_dev, st.st_ino) != ident:
                return None
            stamp = f"{utcnow():%Y%m%dT%H%M%S}-{os.getpid()}"
            backup = self.path.with_name(f"{self.path.name}.corrupt-{stamp}")
            for suffix in ("", "-wal", "-shm"):
                try:
                    os.replace(f"{self.path}{suffix}", f"{backup}{suffix}")
                except FileNotFoundError:
                    pass
            return backup

    def meta(self) -> dict[str, str]:
        with self._lock:
            rows = self._connect().execute("SELECT key, value FROM meta").fetchall()
        return dict(rows)

    def write(
        self,
        *,
        upserts: Iterable[tuple[EntityRow, int]],
        deletes: Iterable[tuple[str, str]],
        meta: Mapping[str, str],
        replace_all: bool = False,
        expect_min_seq: int | None = None,
    ) -> None:
        """One transaction: delete, upsert, update ``meta``.

        ``replace_all`` makes the table hold exactly ``upserts``; rows whose content is unchanged keep
        their stored ``updated_seq`` (unless the row sets one explicitly). With ``expect_min_seq`` the
        write is refused (:class:`MirrorRegressed`, nothing written) if ``meta.last_seq`` is lower.
        """
        with self._lock:
            conn = self._connect()
            conn.execute("BEGIN IMMEDIATE")
            try:
                if expect_min_seq is not None:
                    found = conn.execute("SELECT value FROM meta WHERE key = 'last_seq'").fetchone()
                    if found is None or int(found[0]) < expect_min_seq:
                        raise MirrorRegressed(
                            f"meta.last_seq={found[0] if found else None} < {expect_min_seq}"
                        )
                previous: dict[tuple[str, str], tuple[Any, ...]] = {}
                if replace_all:
                    for kind, id_, status, revision, data_json, updated_seq in conn.execute(
                        "SELECT kind, id, status, revision, data_json, updated_seq FROM entities"
                    ):
                        previous[(kind, id_)] = (status, revision, data_json, updated_seq)
                    conn.execute("DELETE FROM entities")
                conn.executemany("DELETE FROM entities WHERE kind = ? AND id = ?", list(deletes))
                values = []
                for row, seq in upserts:
                    data_json = _data_json(row)
                    stamp = row.updated_seq
                    if stamp is None:
                        old = previous.get((row.kind, row.id))
                        same = old is not None and old[:3] == (row.status, row.revision, data_json)
                        stamp = old[3] if same and old is not None else seq
                    values.append((row.kind, row.id, row.status, row.revision, data_json, stamp))
                conn.executemany(
                    "INSERT OR REPLACE INTO entities (kind, id, status, revision, data_json, updated_seq) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    values,
                )
                conn.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", list(meta.items()))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise

    def query(self, kind: str, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT kind, id, status, revision, data_json, updated_seq FROM entities WHERE kind = ?"
        args: list[Any] = [kind]
        if status is not None:
            sql += " AND status = ?"
            args.append(status)
        sql += " ORDER BY id"
        with self._lock:
            rows = self._connect().execute(sql, args).fetchall()
        return [
            {"kind": k, "id": i, "status": s, "revision": r, "data": json.loads(d), "updated_seq": u}
            for k, i, s, r, d, u in rows
        ]


class Projector:
    """Folds a store's events into a :class:`StateContainer` and keeps the ``state.db`` mirror in sync.

    ``db_path=None`` disables the mirror (read-only workspaces, pure in-memory use).
    """

    def __init__(
        self,
        store: EventStore,
        db_path: Path | None,
        *,
        strict: bool = False,
        slices: Mapping[str, SliceSpec] | None = None,
    ) -> None:
        self.store = store
        self.strict = strict
        self._slices = dict(slices) if slices is not None else None
        self.mirror: StateMirror | None = StateMirror(db_path) if db_path is not None else None
        # (slice name) -> {(kind, id): digest} of rows as last written to the mirror
        self._digests: dict[str, dict[tuple[str, str], str]] = {}
        # True when a mirror write was skipped (busy database): the next sync must rewrite everything
        self._needs_full = False
        # StateMirror.generation at the last full sync; a different file means a full rewrite
        self._mirror_generation = -1
        # meta.last_seq this projector last wrote / verified (see MirrorRegressed)
        self._mirror_seq = 0

    # --- folding ------------------------------------------------------------------------------
    def new_state(self) -> StateContainer:
        slices = self._slices if self._slices is not None else registered_slices()
        return StateContainer(slices=slices, strict=self.strict)

    def _replay(self, state: StateContainer, *, collect: bool = False) -> list[Event]:
        """Fold the whole log into ``state`` (reset first, same object), honouring the last rollback.

        The rule of the last rollback must be known before folding. It is read first; should the fold meet
        a newer rollback (committed by another process meanwhile), the fold starts over with that one.
        With ``collect``, returns the events newer than ``state.last_seq`` had been before the replay."""
        before = state.last_seq
        while True:
            state.reset()
            rollback = self.store.last_rollback()
            known = rollback.seq if rollback is not None else 0
            in_effect = effective_predicate(rollback)
            newer: list[Event] = []
            restart = False
            for event in self.store.iter_events(0):
                if is_rollback(event) and event.seq > known:
                    restart = True
                    break
                if state.apply(event, in_effect=in_effect(event.seq)) and collect and event.seq > before:
                    newer.append(event)
            if not restart:
                return newer

    def _fold_new(self, state: StateContainer) -> None:
        """Apply the events appended since ``state.last_seq`` (no mirror sync); a rollback among them
        changes the whole projection, so the log is then replayed."""
        caught = state.apply_all(self.store.iter_events(state.last_seq))
        if any(is_rollback(e) for e in caught):
            self._replay(state)

    def load(self) -> StateContainer:
        """Replay the whole log into a fresh container and bring the mirror up to date.

        The (possibly long) replay runs without the event-log lock; the final catch-up and the mirror
        sync run under it, so no commit by another process can slip in between and be overwritten.
        """
        state = self.new_state()
        self._replay(state)
        if self.mirror is None:
            self._fold_new(state)
            return state
        with self.store.locked():
            self._fold_new(state)
            self._sync_mirror_full(state, force=False)
        return state

    def catch_up(self, state: StateContainer) -> list[Event]:
        """Apply every event in the store newer than ``state.last_seq``; returns the applied events."""
        if self.store.last_seq <= state.last_seq:
            return []
        return self.apply(state, self.store.iter_events(state.last_seq))

    def apply(self, state: StateContainer, events: Iterable[Event]) -> list[Event]:
        """Apply events (already in the log, ascending seq) and mirror the touched slices.

        A batch with a ``workspace.rolled_back`` event changes the whole projection: the log is replayed
        in place into ``state`` and the mirror rewritten in full."""
        batch = [e for e in events if e.seq > state.last_seq]
        if any(is_rollback(e) for e in batch):
            newer = self._replay(state, collect=True)
            self._digests.clear()
            self._sync_mirror_full(state, force=True)
            return newer
        applied = state.apply_all(batch)
        if applied:
            touched: set[str] = set()
            for e in applied:
                touched |= state.slices_for(e.type)
            self._sync_mirror_incremental(state, touched, applied[-1].seq)
        return applied

    def rebuild(self) -> StateContainer:
        """Replay the log into fresh state and rewrite the whole mirror in one transaction
        (``orange doctor --rebuild``). Call it while holding the event-log lock."""
        self._digests.clear()
        state = self.new_state()
        self._replay(state)
        self._sync_mirror_full(state, force=True)
        return state

    def detach_mirror(self) -> None:
        """Stop mirroring (the workspace became read-only); the file is left as it is."""
        if self.mirror is not None:
            self.mirror.close()
        self.mirror = None
        self._digests.clear()

    def close(self) -> None:
        if self.mirror is not None:
            self.mirror.close()

    # --- mirror -------------------------------------------------------------------------------
    def _fingerprint(self, state: StateContainer) -> str:
        from orange_core import __version__

        return f"{MIRROR_SCHEMA_VERSION}|{__version__}|{','.join(sorted(state.names()))}"

    def _rows(self, state: StateContainer, name: str) -> dict[tuple[str, str], EntityRow]:
        spec = state.slices[name]
        if spec.entity_rows is None:
            return {}
        rows: dict[tuple[str, str], EntityRow] = {}
        for row in spec.entity_rows(state[name]):
            rows[(row.kind, row.id)] = row
        return rows

    def _disable_mirror(self, exc: BaseException) -> None:
        log.warning("state.db mirror disabled after error: %s", exc)
        if self.mirror is not None:
            try:
                self.mirror.close()
            except Exception:  # pragma: no cover - best effort
                pass
        self.mirror = None

    def _skip_busy(self, exc: sqlite3.Error) -> None:
        log.warning(
            "state.db is busy (%s); mirror update skipped, it will be rewritten on the next sync", exc
        )
        self._needs_full = True
        self._digests.clear()

    def _sync_mirror_full(self, state: StateContainer, *, force: bool) -> None:
        if self.mirror is None:
            return
        all_rows: dict[str, dict[tuple[str, str], EntityRow]] = {
            n: self._rows(state, n) for n in state.names()
        }
        meta = {
            "last_seq": str(state.last_seq),
            "schema_version": str(MIRROR_SCHEMA_VERSION),
            "fingerprint": self._fingerprint(state),
        }
        for attempt in (1, 2):
            mirror = self.mirror
            if mirror is None:  # pragma: no cover - disabled by a concurrent failure
                return
            try:
                if not force and not self._needs_full:
                    current = mirror.meta()
                    if all(current.get(k) == v for k, v in meta.items()):
                        self._set_digests(all_rows)
                        self._mirror_generation = mirror.generation
                        self._mirror_seq = state.last_seq
                        return
                upserts = [(row, state.last_seq) for rows in all_rows.values() for row in rows.values()]
                mirror.write(upserts=upserts, deletes=(), meta=meta, replace_all=True)
            except sqlite3.Error as exc:
                if is_busy_error(exc):
                    self._skip_busy(exc)
                    return
                if is_corruption_error(exc) and attempt == 1:
                    backup = mirror.quarantine()
                    log.warning(
                        "state.db is corrupt (%s); %s and writing a fresh mirror",
                        exc,
                        f"moved it to {backup.name}" if backup else "it was already replaced",
                    )
                    force = True
                    continue
                self._disable_mirror(exc)
                return
            self._set_digests(all_rows)
            self._needs_full = False
            self._mirror_generation = mirror.generation
            self._mirror_seq = state.last_seq
            return

    def _set_digests(self, all_rows: dict[str, dict[tuple[str, str], EntityRow]]) -> None:
        self._digests = {n: {k: _row_digest(r) for k, r in rows.items()} for n, rows in all_rows.items()}

    def _sync_mirror_incremental(self, state: StateContainer, touched: set[str], seq: int) -> None:
        if self.mirror is None:
            return
        if self._needs_full or self.mirror.changed_since(self._mirror_generation):
            self._sync_mirror_full(state, force=True)
            return
        upserts: list[tuple[EntityRow, int]] = []
        deletes: list[tuple[str, str]] = []
        new_digests: dict[str, dict[tuple[str, str], str]] = {}
        for name in touched:
            if state.slices[name].entity_rows is None:
                continue
            rows = self._rows(state, name)
            old = self._digests.get(name, {})
            current = {k: _row_digest(r) for k, r in rows.items()}
            for key, digest in current.items():
                if old.get(key) != digest:
                    upserts.append((rows[key], seq))
            deletes.extend(k for k in old if k not in current)
            new_digests[name] = current
        meta = {"last_seq": str(seq), "fingerprint": self._fingerprint(state)}
        try:
            self.mirror.write(upserts=upserts, deletes=deletes, meta=meta, expect_min_seq=self._mirror_seq)
        except MirrorRegressed as exc:
            log.warning("state.db was overwritten with an older snapshot (%s); rewriting the mirror", exc)
            self._sync_mirror_full(state, force=True)
            return
        except sqlite3.Error as exc:
            if is_busy_error(exc):
                self._skip_busy(exc)
                return
            log.warning("state.db incremental update failed (%s); rewriting the mirror", exc)
            self._sync_mirror_full(state, force=True)
            return
        self._digests.update(new_digests)
        self._mirror_seq = seq

    def query(self, kind: str, status: str | None = None) -> list[dict[str, Any]]:
        """Rows of ``kind`` from the mirror (empty if the mirror is disabled)."""
        if self.mirror is None:
            return []
        return self.mirror.query(kind, status)
