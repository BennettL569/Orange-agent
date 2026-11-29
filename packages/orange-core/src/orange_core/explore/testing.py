"""Test doubles for the exploration engine (no network, no LLM, no DBOS).

* :class:`AutoAnswerJobContext` — an :class:`~orange_core.jobs.InMemoryJobContext` whose
  ``wait_for_answer`` answers the inbox question through :class:`~orange_core.questions.QuestionService`
  (as the user) with a callback, like a user replying in the web inbox.
* :class:`RecordingJobContext` — executes every step and records ``(kind, name, json)`` for steps,
  ``now()`` and answers; step results are returned as their JSON round-trip (as a durable runtime
  would after recovery), so code that depends on Python object identity or non-JSON types fails.
* :class:`ReplayJobContext` — replays such a recording *without* executing anything: each
  ``ctx.step`` must have the recorded name (else :class:`ReplayDivergence`) and gets the recorded result
  (or exception). This is how DBOS re-runs a workflow body on recovery.
* :class:`DoubleExecJobContext` — executes every step twice in a row (a crash after the side effect
  but before the checkpoint); with correct idempotency keys nothing is written twice.
* :func:`make_demo_services` — :func:`~orange_core.explore.services.build_services` over the DEMO
  runtime, routing and offline literature.
"""

from __future__ import annotations

import copy
import inspect
import json
from collections.abc import Callable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from orange_core.clock import parse_ts
from orange_core.events import Actor
from orange_core.jobs import Answer, Control, InMemoryJobContext, JobCancelled, JobPaused

if TYPE_CHECKING:
    from orange_core.explore.services import ExploreServices
    from orange_core.runtime_api import AgentRuntime
    from orange_core.workspace import Workspace

__all__ = [
    "AutoAnswerJobContext",
    "DoubleExecJobContext",
    "RecordingJobContext",
    "ReplayDivergence",
    "ReplayJobContext",
    "make_demo_services",
]

AnswerFn = Callable[[Any], str | tuple[str, int | None] | None]
"""Receives the open :class:`~orange_core.questions.Question`; returns the answer text (or
``(text, option_index)``), or ``None`` to leave it unanswered (``wait_for_answer`` then returns None)."""


def _answer_question(services: ExploreServices, qid: str, answer_fn: AnswerFn | None) -> Answer | None:
    q = services.questions.get(qid)
    if q.is_open:
        produced = answer_fn(q) if answer_fn is not None else (q.options[0] if q.options else "yes")
        if produced is None:
            return None
        text, index = produced if isinstance(produced, tuple) else (produced, None)
        services.questions.answer(qid, text, option_index=index, actor=Actor.user("web"))
        q = services.questions.get(qid)
    return q.to_job_answer()


class AutoAnswerJobContext(InMemoryJobContext):
    """In-memory context that answers inbox questions itself (through the real QuestionService)."""

    def __init__(
        self,
        services: ExploreServices,
        job_id: str,
        *,
        answer: AnswerFn | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        super().__init__(job_id, services.workspace.id, clock=clock)
        self.services = services
        self.answer_fn = answer
        self.waited: list[str] = []

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        self.waited.append(question_id)
        return _answer_question(self.services, question_id, self.answer_fn)


class RecordingJobContext(AutoAnswerJobContext):
    """Executes and records every step / ``now()`` / answer / checkpoint (see module docstring)."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.records: list[tuple[str, str, Any]] = []

    async def step(self, name: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        self.steps.append(name)
        # the slot is taken when the step *starts* (like a durable step id), so steps started together
        # by asyncio.gather are recorded in start order whatever order they finish in
        slot = len(self.records)
        self.records.append(("step", name, None))
        try:
            result = fn(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            self.records[slot] = ("error", name, exc)
            raise
        encoded = json.loads(json.dumps(result))  # raises TypeError for non-JSON step results
        self.records[slot] = ("step", name, copy.deepcopy(encoded))
        return encoded

    async def now(self) -> datetime:
        value = await super().now()
        self.records.append(("now", "", value.isoformat()))
        return value

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        answer = await super().wait_for_answer(question_id, timeout_s)
        self.records.append(("answer", question_id, answer.model_dump(mode="json") if answer else None))
        return answer

    async def checkpoint(self) -> None:
        self.records.append(("checkpoint", "", self.control.value))
        await super().checkpoint()


class ReplayDivergence(AssertionError):
    """The replayed pipeline did something else than the recorded one."""


class ReplayJobContext:
    """Replays a :class:`RecordingJobContext` recording without executing any step."""

    def __init__(self, records: list[tuple[str, str, Any]], job_id: str, workspace_id: str) -> None:
        self.job_id = job_id
        self.workspace_id = workspace_id
        self._records = list(records)
        self._pos = 0
        self.steps: list[str] = []

    def _next(self, kind: str, name: str = "") -> tuple[str, str, Any]:
        if self._pos >= len(self._records):
            raise ReplayDivergence(f"replay asked for {kind} {name!r} after the recording ended")
        record = self._records[self._pos]
        self._pos += 1
        expected_kind = "step" if record[0] == "error" else record[0]
        if expected_kind != kind or (kind in ("step", "answer") and record[1] != name):
            raise ReplayDivergence(
                f"replay diverged at #{self._pos}: recorded {record[0]} {record[1]!r}, replayed {kind} {name!r}"
            )
        return record

    async def step(self, name: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        self.steps.append(name)
        kind, _, value = self._next("step", name)
        if kind == "error":
            raise value
        return copy.deepcopy(value)

    async def now(self) -> datetime:
        return parse_ts(self._next("now")[2])

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        value = self._next("answer", question_id)[2]
        return Answer.model_validate(value) if value is not None else None

    async def checkpoint(self) -> None:
        control = self._next("checkpoint")[2]
        if control == Control.PAUSE.value:
            raise JobPaused("job paused")
        if control == Control.CANCEL.value:
            raise JobCancelled("job cancelled")

    async def sleep(self, seconds: float) -> None:  # pragma: no cover - not used by the pipelines
        return None

    @property
    def exhausted(self) -> bool:
        return self._pos == len(self._records)


class DoubleExecJobContext(AutoAnswerJobContext):
    """Runs every step function twice (the first result is discarded), like an at-least-once step
    that crashed after its side effects."""

    async def step(self, name: str, fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        self.steps.append(name)
        for _ in range(2):
            result = fn(*args, **kwargs)
            if inspect.isawaitable(result):
                result = await result
        return json.loads(json.dumps(result))


def make_demo_services(
    workspace: Workspace,
    *,
    runtime: AgentRuntime | None = None,
    literature: Any = None,
    kb: Any = None,
) -> ExploreServices:
    """Services over the DEMO runtime (or ``runtime``), DEMO routing and offline literature."""
    from orange_core.explore.demo import build_demo_runtime, demo_app_config, demo_literature
    from orange_core.explore.services import build_services

    services = build_services(
        workspace,
        runtime=runtime if runtime is not None else build_demo_runtime(),
        app_config=demo_app_config(),
        literature=literature if literature is not None else demo_literature(),
        kb=kb,
    )
    services.demo = True
    return services
