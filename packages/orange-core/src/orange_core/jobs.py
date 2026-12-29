"""Durable job contract (docs/dev/ARCHITECTURE.md §6).

Domain pipelines are written against :class:`JobContext`. In production orange-server supplies a
DBOS-backed implementation (every ``step`` is a durable checkpoint, ``wait_for_answer`` uses
``DBOS.recv``); tests use :class:`InMemoryJobContext`.

Determinism rules for pipeline code (the body runs again on recovery):
  * no direct I/O, clock reads, randomness or LLM calls outside ``ctx.step``;
  * step results must be JSON-serializable (dump Pydantic models with ``model_dump(mode="json")``);
  * the sequence of ``ctx.step`` calls must be the same on replay for the same recorded results.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Awaitable, Callable
from datetime import datetime
from enum import StrEnum
from typing import Any, Protocol, TypeVar

from pydantic import BaseModel, Field

from orange_core.errors import OrangeError

R = TypeVar("R")


class JobKind(StrEnum):
    EXPLORE = "explore"
    VERIFY = "verify"
    SCAN = "scan"
    ANALYZE = "analyze"  # clarification checklist of the direction (started by PUT /direction)
    WRITE = "write"  # the writing pipeline of one paper (docs/dev/WRITING.md part 2)
    REVIEW = "review"  # review → revise → re-review of one paper (docs/dev/WRITING.md part 3)
    CITE_SUPPORT = "cite_support"  # citation support check of one paper (docs/dev/WRITING.md part 5)
    RESCORE = "rescore"  # re-score points of an older rubric with the current one (plan §5.20)
    DRAFT = "draft"  # card drafts of user points and imports from notes / PDFs (plan §5.2.1)
    ASSESS = "assess"  # venue assessment of points on demand / fine assessment after select (plan D11a)


class JobState(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    WAITING_INPUT = "waiting_input"
    PAUSED = "paused"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    ORPHANED = "orphaned"  # workspace unreachable at recovery time (plan §D5.1)


class Control(StrEnum):
    RUN = "run"
    PAUSE = "pause"
    CANCEL = "cancel"


class JobPaused(OrangeError):
    code = "job.paused"


class JobCancelled(OrangeError):
    code = "job.cancelled"


class Answer(BaseModel):
    question_id: str
    answer: str
    option_index: int | None = None
    answered_by: str = "user"


class JobInfo(BaseModel):
    id: str
    kind: JobKind
    workspace_id: str
    state: JobState = JobState.PENDING
    params: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    progress: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None


class JobContext(Protocol):
    job_id: str
    workspace_id: str

    async def step(self, name: str, fn: Callable[..., Awaitable[R]] | Callable[..., R], *args: Any, **kwargs: Any) -> R:
        """Run a side-effecting / non-deterministic operation once; on recovery return the recorded result."""
        ...

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        """Durably wait until the inbox question is answered (None on timeout)."""
        ...

    async def sleep(self, seconds: float) -> None: ...

    async def now(self) -> datetime:
        """Recorded wall-clock time (deterministic on replay)."""
        ...

    async def checkpoint(self) -> None:
        """Raise JobPaused / JobCancelled if requested; otherwise return."""
        ...


class InMemoryJobContext:
    """Non-durable JobContext for tests and in-process runs.

    ``answers`` may be pre-seeded ({question_id: Answer}); otherwise :meth:`provide_answer` must be
    called (e.g. from another task) before ``wait_for_answer`` returns.
    """

    def __init__(self, job_id: str = "job_test", workspace_id: str = "ws_test", *, clock: Callable[[], datetime] | None = None):
        from orange_core.clock import utcnow

        self.job_id = job_id
        self.workspace_id = workspace_id
        self._clock = clock or utcnow
        self.control: Control = Control.RUN
        self.steps: list[str] = []
        self._answers: dict[str, Answer] = {}
        self._answer_events: dict[str, asyncio.Event] = {}

    async def step(self, name: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        self.steps.append(name)
        result = fn(*args, **kwargs)
        if inspect.isawaitable(result):
            result = await result
        return result

    def provide_answer(self, answer: Answer) -> None:
        self._answers[answer.question_id] = answer
        self._answer_events.setdefault(answer.question_id, asyncio.Event()).set()

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        if question_id in self._answers:
            return self._answers[question_id]
        ev = self._answer_events.setdefault(question_id, asyncio.Event())
        try:
            await asyncio.wait_for(ev.wait(), timeout=timeout_s)
        except TimeoutError:
            return None
        return self._answers.get(question_id)

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(min(seconds, 0.01))

    async def now(self) -> datetime:
        return self._clock()

    async def checkpoint(self) -> None:
        if self.control == Control.PAUSE:
            raise JobPaused("job paused")
        if self.control == Control.CANCEL:
            raise JobCancelled("job cancelled")
