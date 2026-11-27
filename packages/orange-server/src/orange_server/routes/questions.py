"""Inbox: ``GET /workspaces/{ws}/questions`` and ``POST …/questions/{qid}/answer`` (plan §5.6).

After an answer is committed, :attr:`AppState.on_answer` is called with ``(ws_id, question)`` (sync
or async); server-jobs uses it to wake the durable workflows waiting for the question. A failing
hook never undoes the answer (it is logged; jobs re-check open questions when they resume).
"""

from __future__ import annotations

import inspect
import logging
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, StateDep, WorkspaceDep, items

router = APIRouter(tags=["questions"])
log = logging.getLogger(__name__)


class AnswerRequest(BaseModel):
    answer: str = Field(default="", max_length=20_000, description="Free text, or the option text (+ a note)")
    option_index: int | None = Field(default=None, ge=0, description="0-based index into `options`")
    revision: int | None = Field(default=None, ge=0)


def question_json(question: Any) -> dict[str, Any]:
    data = question.model_dump(mode="json")
    data["is_open"] = question.is_open
    return data


@router.get("/workspaces/{ws}/questions")
def list_questions(
    ow: WorkspaceDep,
    status: Annotated[Literal["open", "answered", "cancelled", "all"], Query()] = "open",
    point_id: Annotated[str | None, Query()] = None,
    job_id: Annotated[str | None, Query()] = None,
    blocking: Annotated[bool | None, Query()] = None,
) -> dict[str, Any]:
    """Inbox questions in creation order (``status=open`` by default)."""
    questions = ow.questions.list(status, point_id=point_id, job_id=job_id, blocking=blocking)
    summary = ow.questions.summary()
    return items(
        [question_json(q) for q in questions],
        total=len(questions),
        summary={"open": summary.open, "open_blocking": summary.open_blocking, "answered": summary.answered},
    )


@router.get("/workspaces/{ws}/questions/{qid}")
def get_question(ow: WorkspaceDep, qid: str) -> dict[str, Any]:
    return question_json(ow.questions.get(qid))


@router.post("/workspaces/{ws}/questions/{qid}/answer")
async def answer_question(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, qid: str, body: Annotated[AnswerRequest, Body()]
) -> dict[str, Any]:
    """Answer an open question (409 ``question.not_open`` if it was answered or cancelled)."""
    question = await run_in_threadpool(
        ow.questions.answer,
        qid,
        body.answer,
        option_index=body.option_index,
        actor=actor,
        expected_revision=body.revision,
    )
    try:
        result = state.on_answer(ow.id, question)
        if inspect.isawaitable(result):
            await result
    except Exception:
        log.exception("delivering the answer to %s to waiting jobs failed", question.id)
    return question_json(question)
