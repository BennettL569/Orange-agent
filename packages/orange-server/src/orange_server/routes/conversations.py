"""``/api/workspaces/{ws}/conversations``: list, reopen, rename and delete past chat conversations.

The foreground chat (``routes/chat.py``) keeps its history server-held in the workspace cache
(``SqliteConversationStore``, scope ``"local"``). These routes expose it so the web chat can reopen a
conversation after a reload and the CLI can show the shared sessions (plan §6 M1, §5.1):

* ``GET …/conversations?limit=`` - newest-first summaries (``{items: [...]}``, like the other lists);
* ``GET …/conversations/{cid}`` - the conversation as AG-UI messages plus its pending questions and
  approval interrupts, ready to continue (404 ``chat.conversation_not_found``);
* ``PATCH …/conversations/{cid}`` ``{title}`` - rename (404 / 409 ``chat.conversation_conflict`` /
  422 ``chat.title_invalid``);
* ``DELETE …/conversations/{cid}`` - delete (204), also dropping the conversation's attached files
  (``orange_core.kb.session.drop_session``). Refused with 409 ``chat.conversation_active`` while a chat
  run of that conversation is in progress; while the delete runs, a new chat run of the thread is
  refused with 409 ``chat.conversation_deleting``.

The store is the local cache, not project state, so rename and delete are allowed in read-only
workspaces (the attachment routes do the same). ``orange_runtime`` is imported lazily inside the
handlers, like ``routes/chat.py``. In demo mode the scripted stream saves nothing, so the list is
usually empty. A ``cid`` longer than 200 characters is treated as not found.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body, Query
from fastapi.concurrency import run_in_threadpool
from orange_core.kb.session import SESSION_ID_PATTERN, drop_session
from pydantic import BaseModel, Field

from orange_server.errors import ConversationActive
from orange_server.routes import StateDep, WorkspaceDep, items

__all__ = ["ConversationActive", "router"]

router = APIRouter(tags=["chat"])

#: A conversation id longer than this is treated as not found (the store keys are AG-UI thread ids).
_MAX_CID_CHARS = 200


class RenameConversationRequest(BaseModel):
    title: str = Field(description="New title (1..200 characters after stripping whitespace)")


def _store(ow: Any) -> Any:
    from orange_runtime.conversations import SqliteConversationStore

    return SqliteConversationStore.for_workspace(ow.workspace)


def _check_cid(cid: str) -> None:
    if len(cid) > _MAX_CID_CHARS:
        from orange_runtime.errors import ConversationNotFound

        raise ConversationNotFound("no such conversation", details={"conversation_id": cid[:200]})


@router.get("/workspaces/{ws}/conversations")
async def list_conversations(
    ow: WorkspaceDep,
    limit: Annotated[int, Query(ge=1, le=200, description="Most conversations to list")] = 50,
) -> dict[str, Any]:
    """The workspace's conversations, newest first."""
    from orange_runtime.chat_history import list_conversations as _list

    summaries = await _list(_store(ow), limit=limit)
    return items([s.model_dump(mode="json") for s in summaries])


@router.get("/workspaces/{ws}/conversations/{cid}")
async def get_conversation(ow: WorkspaceDep, cid: str) -> dict[str, Any]:
    """One conversation as the web client holds it (messages, pending questions, approvals)."""
    from orange_runtime.chat_history import conversation_view
    from orange_runtime.errors import ConversationNotFound

    _check_cid(cid)
    view = await conversation_view(_store(ow), cid)
    if view is None:
        raise ConversationNotFound("no such conversation", details={"conversation_id": cid})
    return view.model_dump(mode="json")


@router.patch("/workspaces/{ws}/conversations/{cid}")
async def rename_conversation(
    ow: WorkspaceDep, cid: str, body: Annotated[RenameConversationRequest, Body()]
) -> dict[str, Any]:
    """Set the conversation's title."""
    from orange_runtime.chat_history import rename_conversation as _rename

    _check_cid(cid)
    summary = await _rename(_store(ow), cid, body.title)
    return summary.model_dump(mode="json")


@router.delete("/workspaces/{ws}/conversations/{cid}", status_code=204)
async def delete_conversation(ow: WorkspaceDep, state: StateDep, cid: str) -> None:
    """Delete the conversation and its attached files; refused while it is still answering.

    The thread is reserved under the manager lock for the whole delete (so a new run of it is refused
    with ``chat.conversation_deleting`` meanwhile) and released in a ``finally``.
    """
    from orange_runtime.chat_history import delete_conversation as _delete
    from orange_runtime.errors import ConversationNotFound

    _check_cid(cid)
    release = state.workspaces.begin_conversation_delete(ow, cid)
    try:
        deleted = await _delete(_store(ow), cid)
        if not deleted:
            raise ConversationNotFound("no such conversation", details={"conversation_id": cid})
        if SESSION_ID_PATTERN.fullmatch(cid):
            await run_in_threadpool(drop_session, ow.workspace, cid)
    finally:
        release()
