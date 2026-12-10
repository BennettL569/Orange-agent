"""SQLite :class:`pydantic_ai.conversation_store.ConversationStore` for foreground chat sessions.

pydantic-ai-slim ships the ``ConversationStore`` interface but only an in-memory backend, so Orange
implements the five storage primitives (``read_record``, ``read_records``, ``write_record``,
``delete_record``, ``read_entry``) plus ``write_details`` (titles / metadata) and a one-query
``read_history``. The store holds the server-side history of the AG-UI chat (plan §5.1:
``<workspace>/.orange-cache/sessions/``, rebuildable cache, not part of the event log).
pydantic-ai-harness 0.77+ ships its own ``pydantic_ai_harness.conversation_store.SqliteConversationStore``
plus Postgres and MongoDB stores. Orange still uses the store below (see docs/dev/M0-UPGRADE-DRILL.md).

Layout (one SQLite file, WAL mode)::

    records(conversation_id PK, scope, revision, updated_at, title, metadata, derived_title, record)
    entries(id PK, parent_id, kind, message)                                            -- message: JSON

``records.title`` is the user-set title (``write_details``); ``records.derived_title`` caches the
title shown when none is set (:func:`derive_title` of the first user prompt), written by the save
that stores the chain's first messages so a listing never reads the history for it. A save that
rewrites the history (the branches change) drops the cache; the listing derives it once more.
Older databases without the column are migrated on first connect.

``records.updated_at`` is only a sort key: the instant normalized to UTC with microseconds
(:func:`_sort_key`), so ``read_records`` lists newest first by time even for records whose
``updated_at`` carries another UTC offset (the record JSON keeps the original value).

Records and entries are serialized with pydantic ``TypeAdapter``s of pydantic-ai's own dataclasses
(``ConversationRecord`` including usage and pending ``DeferredToolRequests``; ``ConversationEntry``
holding one ``ModelMessage``). Every write runs in one ``BEGIN IMMEDIATE`` transaction, so a
revision conflict leaves neither the record nor its new entries behind; ``delete_record`` also
garbage-collects the entries no remaining record (head or branch) reaches.

All methods are ``async`` and run their SQLite work in a worker thread.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from orange_core.secrets import redact
from pydantic import TypeAdapter
from pydantic_ai.conversation_store import (
    ConversationConflict,
    ConversationDetails,
    ConversationEntry,
    ConversationRecord,
    ConversationStore,
)
from pydantic_ai.messages import ModelMessage, UserPromptPart

__all__ = ["CONVERSATIONS_FILE", "SqliteConversationStore", "derive_title"]

CONVERSATIONS_FILE = "conversations.sqlite"

_RECORD = TypeAdapter(ConversationRecord)
_ENTRY = TypeAdapter(ConversationEntry)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS records (
    conversation_id TEXT PRIMARY KEY,
    scope TEXT,
    revision TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    title TEXT,
    metadata TEXT,
    derived_title TEXT,
    record TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS records_scope_updated ON records(scope, updated_at);
CREATE TABLE IF NOT EXISTS entries (
    id TEXT PRIMARY KEY,
    parent_id TEXT,
    kind TEXT NOT NULL,
    message TEXT NOT NULL
);
"""


def _sort_key(moment: datetime) -> str:
    """``moment`` as a fixed-width UTC ISO string (naive values are taken as UTC), sortable as text."""
    aware = moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment.astimezone(UTC)
    return aware.isoformat(timespec="microseconds")


def _dump_record(record: ConversationRecord) -> str:
    return _RECORD.dump_json(record).decode()


def _load_record(row: sqlite3.Row) -> ConversationRecord:
    record = _RECORD.validate_json(row["record"])
    metadata = json.loads(row["metadata"]) if row["metadata"] is not None else None
    return dataclasses.replace(record, title=row["title"], metadata=metadata)


def _load_entry(row: sqlite3.Row) -> ConversationEntry:
    return _ENTRY.validate_json(row["message"])


_TITLE_CLIP = 80


def _prompt_text(history: list[ModelMessage]) -> str | None:
    """The first user prompt's text (whitespace collapsed), or ``None`` when there is none."""
    for message in history:
        for part in getattr(message, "parts", []):
            if not isinstance(part, UserPromptPart):
                continue
            content = part.content
            if isinstance(content, str):
                text = content
            else:
                text = " ".join(
                    str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("text")
                )
            collapsed = " ".join(text.split())
            if collapsed:
                return collapsed
    return None


def derive_title(history: list[ModelMessage]) -> str | None:
    """The title shown for a conversation without a user-set one: the first user prompt collapsed
    to one line, redacted and clipped (the rule :mod:`orange_runtime.chat_history` lists by)."""
    text = _prompt_text(history)
    if text is None:
        return None
    text = redact(text)  # redact the whole prompt before clipping, so no secret prefix survives the cut
    if len(text) > _TITLE_CLIP:
        text = text[:_TITLE_CLIP] + "…"
    return text


class SqliteConversationStore(ConversationStore):
    """Conversation store in one SQLite file (created on first use)."""

    def __init__(self, path: str | Path, *, timeout_s: float = 30.0) -> None:
        self.path = Path(path)
        self._timeout_s = timeout_s
        self._init_lock = threading.Lock()
        self._initialized = False

    @classmethod
    def for_workspace(cls, workspace: Any) -> SqliteConversationStore:
        """The store of a workspace: ``<cache>/sessions/conversations.sqlite`` (``<cache>`` is
        ``<root>/.orange-cache`` unless the cache was moved, ``orange cache move``).

        ``workspace`` is an ``orange_core.workspace.Workspace``, its ``WorkspacePaths`` or the root path.
        """
        paths = getattr(workspace, "paths", workspace)
        sessions = getattr(paths, "sessions", None)
        if sessions is None:  # a folder: the cache may live in ~/.orange/workspaces/<id>/
            from orange_core.cache_location import workspace_paths_for

            sessions = workspace_paths_for(Path(workspace)).sessions
        return cls(Path(sessions) / CONVERSATIONS_FILE)

    # --- connection plumbing ------------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        if not self._initialized:
            with self._init_lock:
                if not self._initialized:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    conn = sqlite3.connect(self.path, timeout=self._timeout_s, isolation_level=None)
                    try:
                        conn.execute("PRAGMA journal_mode=WAL")
                        conn.executescript(_SCHEMA)
                        columns = {row[1] for row in conn.execute("PRAGMA table_info(records)")}
                        if "derived_title" not in columns:  # a database written before the cache existed
                            conn.execute("ALTER TABLE records ADD COLUMN derived_title TEXT")
                    finally:
                        conn.close()
                    self._initialized = True
        conn = sqlite3.connect(self.path, timeout=self._timeout_s, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    @contextmanager
    def _sql_read(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def _sql_write(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")
        finally:
            conn.close()

    # --- primitives ---------------------------------------------------------------------------------

    async def read_record(self, conversation_id: str) -> ConversationRecord | None:
        def work() -> ConversationRecord | None:
            with self._sql_read() as conn:
                row = conn.execute(
                    "SELECT * FROM records WHERE conversation_id = ?", (conversation_id,)
                ).fetchone()
            return _load_record(row) if row is not None else None

        return await asyncio.to_thread(work)

    async def read_records(
        self, *, scope: str | None = None, limit: int | None = None
    ) -> Sequence[ConversationRecord]:
        def work() -> list[ConversationRecord]:
            sql = "SELECT * FROM records"
            args: list[Any] = []
            if scope is not None:
                sql += " WHERE scope = ?"
                args.append(scope)
            sql += " ORDER BY updated_at DESC"
            if limit is not None:
                sql += " LIMIT ?"
                args.append(limit)
            with self._sql_read() as conn:
                rows = conn.execute(sql, args).fetchall()
            return [_load_record(r) for r in rows]

        return await asyncio.to_thread(work)

    async def write_record(
        self,
        record: ConversationRecord,
        *,
        new_entries: Sequence[ConversationEntry] = (),
        expected_revision: str | None,
    ) -> None:
        entries = list(new_entries)

        def work() -> None:
            with self._sql_write() as conn:
                stored = conn.execute(
                    "SELECT revision, title, metadata, record, derived_title FROM records "
                    "WHERE conversation_id = ?",
                    (record.conversation_id,),
                ).fetchone()
                if (stored["revision"] if stored is not None else None) != expected_revision:
                    raise ConversationConflict(record.conversation_id)
                new_ids = {e.id for e in entries}
                if record.head_id is not None and record.head_id not in new_ids:
                    exists = conn.execute("SELECT 1 FROM entries WHERE id = ?", (record.head_id,)).fetchone()
                    if exists is None:
                        raise ConversationConflict(record.conversation_id)
                conn.executemany(
                    "INSERT OR IGNORE INTO entries(id, parent_id, kind, message) VALUES (?, ?, ?, ?)",
                    [(e.id, e.parent_id, e.kind, _ENTRY.dump_json(e).decode()) for e in entries],
                )
                if stored is not None:  # a save never changes title / metadata (write_details does)
                    title = stored["title"]
                    metadata_json = stored["metadata"]
                    rewritten = (json.loads(stored["record"]).get("branches") or []) != list(record.branches)
                    derived_title = None if rewritten else stored["derived_title"]
                else:
                    title = record.title
                    metadata_json = json.dumps(record.metadata) if record.metadata is not None else None
                    derived_title = None
                if derived_title is None and (stored is None or (entries and entries[0].parent_id is None)):
                    # these entries start the chain, so they hold its first user prompt; a rewritten
                    # or older history is re-derived from the full chain by the listing instead
                    derived_title = derive_title([e.message for e in entries])
                to_store = dataclasses.replace(record, title=None, metadata=None)
                conn.execute(
                    "INSERT INTO records(conversation_id, scope, revision, updated_at, title, metadata, "
                    "derived_title, record) VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
                    "ON CONFLICT(conversation_id) DO UPDATE SET scope = excluded.scope, revision = excluded.revision, "
                    "updated_at = excluded.updated_at, title = excluded.title, metadata = excluded.metadata, "
                    "derived_title = excluded.derived_title, record = excluded.record",
                    (
                        record.conversation_id,
                        record.scope,
                        record.revision,
                        _sort_key(record.updated_at),
                        title,
                        metadata_json,
                        derived_title,
                        _dump_record(to_store),
                    ),
                )

        await asyncio.to_thread(work)

    async def write_details(
        self,
        conversation_id: str,
        details: ConversationDetails,
        *,
        expected_revision: str,
        expected: ConversationDetails | None = None,
    ) -> ConversationRecord:
        unknown = (set(details) | set(expected or {})) - {"title", "metadata"}
        if unknown:
            raise NotImplementedError(f"SqliteConversationStore stores no {sorted(unknown)}")

        def work() -> ConversationRecord:
            with self._sql_write() as conn:
                row = conn.execute(
                    "SELECT * FROM records WHERE conversation_id = ?", (conversation_id,)
                ).fetchone()
                if row is None or row["revision"] != expected_revision:
                    raise ConversationConflict(conversation_id)
                current = _load_record(row)
                for key, value in (expected or {}).items():
                    if getattr(current, key) != value:
                        raise ConversationConflict(conversation_id)
                title = details["title"] if "title" in details else current.title
                metadata = details["metadata"] if "metadata" in details else current.metadata
                conn.execute(
                    "UPDATE records SET title = ?, metadata = ? WHERE conversation_id = ?",
                    (title, json.dumps(metadata) if metadata is not None else None, conversation_id),
                )
                return dataclasses.replace(current, title=title, metadata=metadata)

        return await asyncio.to_thread(work)

    async def read_derived_titles(self, conversation_ids: Sequence[str]) -> dict[str, str | None]:
        """The cached derived titles of these conversations (``None``: none cached), in one query.

        A listing reads them instead of the histories; a missing id is simply absent from the map.
        """
        ids = list(conversation_ids)

        def work() -> dict[str, str | None]:
            if not ids:
                return {}
            marks = ", ".join("?" for _ in ids)
            with self._sql_read() as conn:
                rows = conn.execute(
                    f"SELECT conversation_id, derived_title FROM records WHERE conversation_id IN ({marks})",
                    ids,
                ).fetchall()
            return {row["conversation_id"]: row["derived_title"] for row in rows}

        return await asyncio.to_thread(work)

    async def write_derived_title(
        self, conversation_id: str, title: str | None, *, expected_revision: str
    ) -> None:
        """Cache the derived title of a record written before the cache existed (or after a rewrite).

        A cache write only: it changes neither the revision nor ``updated_at`` (the listing order).
        Raises :class:`ConversationConflict` when a save got there first — that save derived or
        invalidated the title itself, so the caller can skip the write.
        """

        def work() -> None:
            with self._sql_write() as conn:
                row = conn.execute(
                    "SELECT revision FROM records WHERE conversation_id = ?", (conversation_id,)
                ).fetchone()
                if row is None or row["revision"] != expected_revision:
                    raise ConversationConflict(conversation_id)
                conn.execute(
                    "UPDATE records SET derived_title = ? WHERE conversation_id = ?",
                    (title, conversation_id),
                )

        await asyncio.to_thread(work)

    async def delete_record(self, conversation_id: str, *, expected_revision: str) -> None:
        def work() -> None:
            with self._sql_write() as conn:
                row = conn.execute(
                    "SELECT revision FROM records WHERE conversation_id = ?", (conversation_id,)
                ).fetchone()
                if row is None or row["revision"] != expected_revision:
                    raise ConversationConflict(conversation_id)
                conn.execute("DELETE FROM records WHERE conversation_id = ?", (conversation_id,))
                self._collect_garbage(conn)

        await asyncio.to_thread(work)

    @staticmethod
    def _collect_garbage(conn: sqlite3.Connection) -> None:
        parents = dict(conn.execute("SELECT id, parent_id FROM entries").fetchall())
        reachable: set[str] = set()
        for (raw,) in conn.execute("SELECT record FROM records").fetchall():
            record = _RECORD.validate_json(raw)
            for entry_id in [record.head_id, *record.branches]:
                while entry_id is not None and entry_id not in reachable and entry_id in parents:
                    reachable.add(entry_id)
                    entry_id = parents[entry_id]
        doomed = [(entry_id,) for entry_id in parents if entry_id not in reachable]
        conn.executemany("DELETE FROM entries WHERE id = ?", doomed)

    async def read_entry(self, entry_id: str) -> ConversationEntry:
        def work() -> ConversationEntry:
            with self._sql_read() as conn:
                row = conn.execute("SELECT message FROM entries WHERE id = ?", (entry_id,)).fetchone()
            if row is None:
                raise KeyError(entry_id)
            return _load_entry(row)

        return await asyncio.to_thread(work)

    async def read_history(self, head_id: str | None, *, limit: int | None = None) -> list[ConversationEntry]:
        """The chain ending at ``head_id`` in one recursive query (oldest first)."""
        if head_id is None or (limit is not None and limit <= 0):
            return []

        def work() -> list[ConversationEntry]:
            sql = (
                "WITH RECURSIVE chain(id, parent_id, message, depth) AS ("
                " SELECT id, parent_id, message, 0 FROM entries WHERE id = ?"
                " UNION ALL"
                " SELECT e.id, e.parent_id, e.message, chain.depth + 1 FROM entries e JOIN chain ON e.id = chain.parent_id"
                + (" WHERE chain.depth + 1 < ?" if limit is not None else "")
                + ") SELECT message, parent_id FROM chain ORDER BY depth DESC"
            )
            args: list[Any] = [head_id] + ([limit] if limit is not None else [])
            with self._sql_read() as conn:
                rows = conn.execute(sql, args).fetchall()
            if not rows:
                raise KeyError(head_id)
            entries = [_load_entry(r) for r in rows]
            # A broken chain (an entry pointing at a parent that is gone) is a lookup error, like the
            # default implementation's ``read_entry`` would raise.
            if (limit is None or len(entries) < limit) and entries[0].parent_id is not None:
                raise KeyError(entries[0].parent_id)
            return entries

        return await asyncio.to_thread(work)
