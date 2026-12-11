"""Listing, reopening, renaming and deleting the server-held chat conversations (plan §5.1, §6 M1).

The foreground chat keeps its history in a :class:`~orange_runtime.conversations.SqliteConversationStore`
(``<workspace>/.orange-cache/sessions/conversations.sqlite``, scope ``"local"``). These helpers turn
that store into what the web chat and the CLI need to reopen a past conversation:

* :func:`list_conversations` — newest-first summaries (id, title, updated, model requests, whether a
  question or approval is waiting). A title is the stored one, or the first user prompt collapsed to
  one line and clipped, passed through :func:`orange_core.secrets.redact`. The derived title is
  cached on the record's row (:mod:`orange_runtime.conversations`), so a listing reads no histories;
  a record without the cache (written before it existed, or a rewritten history) is derived from the
  full history once and cached.
* :func:`conversation_view` — the conversation as AG-UI message dicts exactly as the web client holds
  them (``AGUIAdapter.dump_messages`` → ``model_dump(by_alias=True, exclude_none=True, mode="json")``),
  so a reload can continue the same thread (api-notes §2.3). ``system`` / ``developer`` messages are
  dropped (instructions and the project briefing never reach the client); tool results and tool-call
  arguments are redacted (:func:`orange_runtime.agui.redact_tool_text`, valid JSON stays valid). The
  pending ``ask_user_question`` ids and the approval interrupts are rebuilt so an open card reappears;
  an interrupt equals the live stream's ``RUN_FINISHED`` one (pydantic-ai's own ``approval_to_interrupt``).
* :func:`rename_conversation` / :func:`delete_conversation` — optimistic-concurrency writes against the
  record's current revision, retried on :class:`~pydantic_ai.conversation_store.ConversationConflict`.

The model always sees the full, unredacted history: the store saves the agent run, never the client's
copy, so masking what a client reads cannot corrupt the conversation.
"""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime
from typing import Any

from orange_core.secrets import redact, redact_json_value
from pydantic import BaseModel, Field
from pydantic_ai.conversation_store import (
    ConversationConflict,
    ConversationDetails,
    ConversationRecord,
    ConversationStore,
)
from pydantic_ai.messages import ModelMessage
from pydantic_ai.ui.ag_ui import AGUIAdapter

from orange_runtime.agui import DEFAULT_SCOPE, redact_tool_text
from orange_runtime.conversations import derive_title
from orange_runtime.errors import (
    ConversationConflictError,
    ConversationNotFound,
    ConversationTitleInvalid,
)

__all__ = [
    "MAX_TITLE_CHARS",
    "ConversationSummary",
    "ConversationView",
    "conversation_view",
    "delete_conversation",
    "list_conversations",
    "rename_conversation",
]

log = logging.getLogger(__name__)

#: A conversation title is 1..200 characters after stripping whitespace.
MAX_TITLE_CHARS = 200
_WRITE_ATTEMPTS = 4  # the first try plus three retries on a revision conflict


class ConversationSummary(BaseModel):
    """One conversation in a list (newest first)."""

    id: str
    title: str | None = None
    updated_at: datetime
    requests: int = 0
    """Model requests accumulated across the conversation (``record.usage.requests``)."""
    pending: bool = False
    """A question or approval is waiting for the user (deferred tool requests)."""


class ConversationView(BaseModel):
    """A conversation ready to reopen in the web chat."""

    id: str
    title: str | None = None
    updated_at: datetime
    messages: list[dict[str, Any]] = Field(default_factory=list)
    """AG-UI message dicts (camelCase, no nulls), as ``@ag-ui/client`` holds them."""
    pending_tool_call_ids: list[str] = Field(default_factory=list)
    """Ids of deferred calls awaiting a client answer (e.g. ``ask_user_question``)."""
    interrupts: list[dict[str, Any]] = Field(default_factory=list)
    """One AG-UI interrupt per pending approval, as the live ``RUN_FINISHED`` would carry it."""


def _utc(moment: datetime) -> datetime:
    """A naive ``updated_at`` is taken as UTC (matching ``conversations.py::_sort_key``)."""
    return moment.replace(tzinfo=UTC) if moment.tzinfo is None else moment


def _has_pending(record: ConversationRecord) -> bool:
    deferred = record.deferred_tool_requests
    return bool(deferred is not None and (deferred.calls or deferred.approvals))


def _derive_title(record: ConversationRecord, history: list[ModelMessage] | None) -> str | None:
    if record.title:
        return redact(record.title)
    if history is None:
        return None
    return derive_title(history)


async def _history(store: ConversationStore, record: ConversationRecord) -> list[ModelMessage]:
    if record.head_id is None:
        return []
    try:
        entries = await store.read_history(record.head_id)
    except KeyError:
        return []  # a broken chain: an empty transcript rather than a failed list
    return [entry.message for entry in entries]


def _summary(record: ConversationRecord, title: str | None) -> ConversationSummary:
    return ConversationSummary(
        id=record.conversation_id,
        title=title,
        updated_at=_utc(record.updated_at),
        requests=record.usage.requests,
        pending=_has_pending(record),
    )


async def _cache_derived_title(
    store: ConversationStore, record: ConversationRecord, title: str | None
) -> None:
    """Store a freshly derived title for the next listing (a store without the cache: skip)."""
    if title is None:
        return
    write_derived = getattr(store, "write_derived_title", None)
    if not callable(write_derived):
        return
    try:
        await write_derived(record.conversation_id, title, expected_revision=record.revision)
    except ConversationConflict:
        pass  # a turn was saved meanwhile: that save derived or invalidated the title itself


async def list_conversations(
    store: ConversationStore, *, scope: str | None = DEFAULT_SCOPE, limit: int = 50
) -> list[ConversationSummary]:
    """The conversations of ``scope``, newest first (at most ``limit``)."""
    records = await store.read_records(scope=scope, limit=limit)
    # SqliteConversationStore caches the derived title on the record's row; another store falls
    # back to deriving from the full history (correct, just slower).
    read_derived = getattr(store, "read_derived_titles", None)
    derived: dict[str, str | None] = (
        await read_derived([r.conversation_id for r in records]) if callable(read_derived) else {}
    )
    out: list[ConversationSummary] = []
    for record in records:
        if record.title:
            title = redact(record.title)
        else:
            title = derived.get(record.conversation_id)
            if title is None:
                title = _derive_title(record, await _history(store, record))
                await _cache_derived_title(store, record, title)
        out.append(_summary(record, title))
    return out


def _interrupt_dict(call: Any, requests: Any) -> dict[str, Any]:
    """One approval interrupt, identical to the live stream's ``RUN_FINISHED`` interrupt.

    Uses pydantic-ai's own ``approval_to_interrupt`` so the id, message and response schema match; the
    private import is guarded and falls back to building the same dict by hand.
    """
    try:
        from pydantic_ai.ui.ag_ui._interrupt import approval_to_interrupt

        interrupt = approval_to_interrupt(call, requests)
        out = interrupt.model_dump(by_alias=True, exclude_none=True, mode="json")
    except ImportError:  # pragma: no cover - older pydantic-ai without the interrupt helper
        args = call.args_as_dict() if hasattr(call, "args_as_dict") else {}
        schema: dict[str, Any] = {
            "type": "object",
            "properties": {
                "approved": {"type": "boolean"},
                "editedArgs": {"type": "object"},
                "reason": {"type": "string"},
            },
            "required": ["approved"],
        }
        out = {
            "id": f"int-{call.tool_call_id}",
            "reason": "tool_call",
            "message": f"Approve {call.tool_name}({json.dumps(args, ensure_ascii=False)})?",
            "toolCallId": call.tool_call_id,
            "responseSchema": schema,
        }
        metadata = (getattr(requests, "metadata", None) or {}).get(call.tool_call_id)
        if metadata is not None:
            out["metadata"] = metadata
    # The message carries the raw args and metadata may hold secrets; id / toolCallId / reason /
    # responseSchema stay untouched (resumption depends on them).
    if isinstance(out.get("message"), str):
        out["message"] = redact(out["message"])
    if out.get("metadata") is not None:
        out["metadata"] = redact_json_value(out["metadata"])
    return out


def _redacted_messages(history: list[ModelMessage]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for message in AGUIAdapter.dump_messages(history):
        data = message.model_dump(by_alias=True, exclude_none=True, mode="json")
        role = data.get("role")
        if role in ("system", "developer"):
            continue  # instructions and the project briefing never reach the client
        if role == "tool":
            if isinstance(data.get("content"), str):
                data["content"] = redact_tool_text(data["content"])
            if isinstance(data.get("error"), str):
                data["error"] = redact(data["error"])
        if role == "assistant":
            for call in data.get("toolCalls") or []:
                function = call.get("function")
                if isinstance(function, dict) and isinstance(function.get("arguments"), str):
                    function["arguments"] = redact_tool_text(function["arguments"])
        out.append(data)
    return out


async def conversation_view(
    store: ConversationStore, conversation_id: str, *, scope: str | None = DEFAULT_SCOPE
) -> ConversationView | None:
    """The conversation as the web client holds it, or ``None`` (not found / another scope)."""
    record = await store.read_record(conversation_id)
    if record is None or (scope is not None and record.scope != scope):
        return None
    history = await _history(store, record)
    pending_ids: list[str] = []
    interrupts: list[dict[str, Any]] = []
    deferred = record.deferred_tool_requests
    if deferred is not None:
        pending_ids = [call.tool_call_id for call in deferred.calls]
        interrupts = [_interrupt_dict(call, deferred) for call in deferred.approvals]
    title = _derive_title(record, history)
    if record.title is None:
        await _cache_derived_title(store, record, title)  # the history is read anyway: refresh the cache
    return ConversationView(
        id=record.conversation_id,
        title=title,
        updated_at=_utc(record.updated_at),
        messages=_redacted_messages(history),
        pending_tool_call_ids=pending_ids,
        interrupts=interrupts,
    )


async def _read_for_write(
    store: ConversationStore, conversation_id: str, scope: str | None
) -> ConversationRecord:
    record = await store.read_record(conversation_id)
    if record is None or (scope is not None and record.scope != scope):
        raise ConversationNotFound(
            f"no conversation {conversation_id!r}", details={"conversation_id": conversation_id}
        )
    return record


async def rename_conversation(
    store: ConversationStore, conversation_id: str, title: str, *, scope: str | None = DEFAULT_SCOPE
) -> ConversationSummary:
    """Set the conversation's title (1..200 characters), retrying a revision conflict up to 3 times."""
    text = title.strip()
    if not 1 <= len(text) <= MAX_TITLE_CHARS:
        raise ConversationTitleInvalid(
            "the title must be 1..200 characters", details={"conversation_id": conversation_id}
        )
    masked = redact(text)  # store the masked title, never the raw secret
    for _ in range(_WRITE_ATTEMPTS):
        record = await _read_for_write(store, conversation_id, scope)
        try:
            updated = await store.write_details(
                conversation_id, ConversationDetails(title=masked), expected_revision=record.revision
            )
        except ConversationConflict:
            continue  # a turn was saved meanwhile: re-read and try again
        return _summary(updated, masked)
    raise ConversationConflictError(
        f"conversation {conversation_id!r} changed while renaming",
        details={"conversation_id": conversation_id},
    )


async def delete_conversation(
    store: ConversationStore, conversation_id: str, *, scope: str | None = DEFAULT_SCOPE
) -> bool:
    """Delete the conversation; ``True`` when deleted, ``False`` when not found. Retries a conflict."""
    for _ in range(_WRITE_ATTEMPTS):
        record = await store.read_record(conversation_id)
        if record is None or (scope is not None and record.scope != scope):
            return False
        try:
            await store.delete_record(conversation_id, expected_revision=record.revision)
        except ConversationConflict:
            continue
        return True
    raise ConversationConflictError(
        f"conversation {conversation_id!r} changed while deleting",
        details={"conversation_id": conversation_id},
    )
