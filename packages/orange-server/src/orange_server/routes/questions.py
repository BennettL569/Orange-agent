"""Inbox: ``GET /workspaces/{ws}/questions`` and ``POST …/questions/{qid}/answer`` (plan §5.6).

After an answer is committed:

* a direction-level answer is applied at once (``DirectionService.apply_answer``): the scope
  question selects the sub-directions it names (or is asked again when it names none), and a
  clarification is written to ``direction/clarifications.md``;
* :attr:`AppState.on_answer` is called with ``(ws_id, question)`` (sync or async); server-jobs uses it
  to wake the durable workflows waiting for the question;
* a research point whose last blocking question was answered after the job that asked it ended
  (a verify job does not wait for point questions) gets a new verify job, unless an exploration
  will verify it;
* a card draft (status ``draft``) whose last blocking question was answered gets a new ``draft`` job,
  unless an active one already holds it: the answer completes the card (plan §5.2.1).

A failing follow-up never undoes the answer (it is logged; jobs re-check open questions when they
resume).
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
    """Answer an open question (409 ``question.not_open`` if it was answered or cancelled). A "confirm"
    of a writing job's outline that cannot be confirmed is refused before it is stored (409
    ``papers.invalid_transition`` ``no_outline``, 422 ``papers.file_link``): the question stays open."""
    question = await run_in_threadpool(
        ow.questions.answer,
        qid,
        body.answer,
        option_index=body.option_index,
        actor=actor,
        expected_revision=body.revision,
        check=_paper_answer_check(ow),
    )
    try:
        await run_in_threadpool(_apply_direction_answer, ow, question)
    except Exception:
        log.exception("applying the answer to %s to the direction failed", question.id)
    try:
        await run_in_threadpool(_apply_paper_answer, ow, question, actor)
    except Exception:
        log.exception("applying the answer to %s to its paper failed", question.id)
    try:
        result = state.on_answer(ow.id, question)
        if inspect.isawaitable(result):
            await result
    except Exception:
        log.exception("delivering the answer to %s to waiting jobs failed", question.id)
    try:
        await _reverify_point(state, ow, question)
    except Exception as exc:
        log.warning("cannot start the verification after answer %s: %s", question.id, str(exc)[:200])
    return question_json(ow.questions.get(question.id))


def _locale(ow: Any) -> str:
    try:
        return str(ow.workspace.config.locale.agent_language or "en")
    except Exception:  # pragma: no cover - config always loads for an open workspace
        return "en"


def _apply_direction_answer(ow: Any, question: Any) -> dict[str, Any]:
    direction = getattr(ow, "direction", None)
    if direction is None or question.point_id:
        return {}
    return direction.apply_answer(question, locale=_locale(ow))


def _paper_answer_check(ow: Any) -> Any:
    """The check of an answer to a writing job's outline question (``check_outline_answer``), or
    ``None`` when the workspace has no paper service."""
    papers = getattr(ow, "papers", None)
    if papers is None:
        return None
    from orange_core.papers.writing import check_outline_answer

    return lambda question, answer, option_index: check_outline_answer(papers, question, answer, option_index)


def _apply_paper_answer(ow: Any, question: Any, actor: Any) -> bool:
    """A "confirm" answer to a writing job's outline question confirms the outline at once (the job
    applies the same answer again, idempotently, when it continues)."""
    from orange_core.papers.service import OUTLINE_STAGE_PREFIX
    from orange_core.papers.writing import outline_answer_action

    stage = question.stage or ""
    papers = getattr(ow, "papers", None)
    if papers is None or not stage.startswith(OUTLINE_STAGE_PREFIX) or question.answer is None:
        return False
    action, _ = outline_answer_action(question.answer, question.option_index)
    if action != "confirm":
        return False
    return bool(papers.confirm_outline_answer(stage.removeprefix(OUTLINE_STAGE_PREFIX), actor=actor))


def _needs_new_verification(ow: Any, question: Any) -> str | None:
    """The point to verify again after ``question`` was answered, or ``None``: the point waits in the
    queue with no open blocking question, and no live job will pick it up (the asking job ended and
    no exploration is active; :func:`~orange_server.jobs.auto_verify.points_needing_verification`)."""
    from orange_server.jobs.auto_verify import points_needing_verification

    pid = question.point_id
    if not pid:
        return None
    waiting = points_needing_verification(ow, [pid])
    return waiting[0] if waiting else None


def _needs_new_draft(ow: Any, question: Any) -> str | None:
    """The card draft to complete again after ``question`` was answered (plan §5.2.1), or ``None``: the
    point is no longer a draft, its draft already completed (an answer to a non-blocking question of a
    filled card — e.g. a refused ``wording`` / ``ordering`` / ``default_param`` assumption — cannot change
    it: a redraft fills only empty fields and would only repeat the paid model call), it still has an
    open blocking question, or another active ``draft`` job will still draft it. The job that asked the
    question is done with the point (a draft job never waits for an answer), so it does not count even
    while it works on its other points."""
    from orange_core.explore.jobs import ACTIVE_STATES
    from orange_core.jobs import JobKind
    from orange_core.points import PointStatus

    pid = question.point_id
    if not pid or not ow.points.exists(pid):
        return None
    point = ow.points.get(pid)
    if point.status is not PointStatus.DRAFT:
        return None
    draft = getattr(point, "draft", None)
    if draft is not None and draft.completed:
        return None
    if ow.questions.open_blocking_for_point(pid) or ow.jobs is None:
        return None
    asked_by = {j for j in (question.job_id, *(getattr(question, "job_ids", None) or [])) if j}
    for job in ow.jobs.list(kind=JobKind.DRAFT):
        if (
            job.state in ACTIVE_STATES
            and job.id not in asked_by
            and pid in (job.params or {}).get("point_ids", [])
        ):
            return None
    return pid


async def _reverify_point(state: Any, ow: Any, question: Any) -> None:
    """After an answer: a card draft is drafted again (a ``draft`` job), a queued point verified again."""
    from orange_server.jobs.host import get_host

    if not question.point_id or get_host() is None:
        return
    from orange_server.jobs.runner import start_job

    draft = await run_in_threadpool(_needs_new_draft, ow, question)
    if draft is not None:
        await start_job(
            state, ow, "draft", {"point_ids": [draft]}, delegation={"via": "answer", "question_id": question.id}
        )
        return
    pid = await run_in_threadpool(_needs_new_verification, ow, question)
    if pid is None:
        return
    await start_job(
        state, ow, "verify", {"point_ids": [pid]}, delegation={"via": "answer", "question_id": question.id}
    )
