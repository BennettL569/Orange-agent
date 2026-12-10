"""DBOS-backed :class:`orange_core.jobs.JobContext` (ARCHITECTURE.md §6, plan D5).

Steps
-----
``await ctx.step(name, fn, *args, **kwargs)`` runs ``fn`` through ``DBOS.run_step_async`` with the
step name ``name``. DBOS checkpoints **only the step's output** (pickled) under ``(workflow id,
function id, name)``; the callable and its arguments are never persisted (verified against
dbos 3.6.0: ``invoke_step`` records ``output``/``error`` only), so closures, services and runtimes
may be passed freely. On replay a recorded step returns its output without running ``fn``; a step
recorded under another name raises ``DBOSUnexpectedStepError`` (non-determinism is detected, not
silently accepted).

* ``fn`` may be sync or async. Sync callables run in a worker thread (domain services take file
  locks and must not block the event loop); a sync callable returning an awaitable is awaited.
* Transient failures (:class:`~orange_core.runtime_api.AgentTimeout`, errors flagged
  ``transient``) are retried inside the step, bounded, keeping the original exception type.
* A step's exception is recorded with pickle too. Exceptions that do not survive a pickle round
  trip (e.g. ``NeedsInputRaised``, whose ``__init__`` takes a model) get a generic reducer
  (:func:`ensure_picklable`); if that still fails they are replaced by
  :class:`~orange_server.jobs.errors.JobStepError` carrying the original code and type.

Waiting for answers
-------------------
``wait_for_answer(qid)`` first checks (in the step ``answer:<qid>:<n>:check:0``) whether the
question is already answered or was cancelled, then loops on
``DBOS.recv_async(topic="answer:<qid>")`` in chunks of :data:`RECV_CHUNK_S`, re-checking the inbox
after every chunk (a fallback for answers whose message was lost). Every recorded ``recv`` and check
is replayed from the database, so the step sequence is deterministic.

``on_waiting`` (job state ``waiting_input``) runs **inside** the first check step, so its decision
is recorded: it returns the control to honour instead of waiting (``"pause"`` / ``"cancel"``, or
raises :class:`~orange_core.jobs.JobPaused` / :class:`~orange_core.jobs.JobCancelled`), the step
records ``{"status": "open", "control": ...}`` and ``wait_for_answer`` raises from the *recorded*
value - a recovered execution takes exactly the same path (a decision made outside the step sequence
would be skipped on replay and the next recorded step would no longer match). ``on_waiting`` must be
idempotent (the step is at-least-once). ``on_resumed`` (back to ``running``) runs outside steps, in a
worker thread, and can never change the step sequence (its exceptions are logged and ignored).
"""

from __future__ import annotations

import asyncio
import copyreg
import inspect
import logging
import pickle
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any

from dbos import DBOS
from orange_core.clock import format_ts, parse_ts, utcnow
from orange_core.errors import OrangeError
from orange_core.jobs import Answer, Control, JobCancelled, JobPaused
from orange_core.runtime_api import AgentTimeout
from orange_core.secrets import redact

from orange_server.jobs.errors import JobStepError

__all__ = [
    "RECV_CHUNK_S",
    "STEP_RETRIES",
    "AnswerStatus",
    "DbosJobContext",
    "answer_message",
    "answer_topic",
    "ensure_picklable",
]

log = logging.getLogger(__name__)

#: Longest single ``recv`` while waiting for an answer; the inbox is re-checked after each chunk.
RECV_CHUNK_S = 900.0
#: Extra attempts for transient step failures (inside one step, so the step id is unchanged).
STEP_RETRIES = 2
_RETRY_DELAY_S = 2.0

#: ``read_answer`` result: ``{"status": "answered", "answer": {...Answer}}`` | ``{"status": "open"}``
#: | ``{"status": "cancelled"}`` | ``{"status": "missing"}``.
AnswerStatus = dict[str, Any]


def answer_topic(question_id: str) -> str:
    """DBOS message topic a waiting workflow listens on for ``question_id``."""
    return f"answer:{question_id}"


def answer_message(answer: Answer) -> dict[str, Any]:
    """The (JSON-safe, picklable) message body sent to a waiting workflow."""
    return answer.model_dump(mode="json")


# --- exceptions that DBOS can store -----------------------------------------------------------------


def _rebuild_exception(
    cls: type[BaseException], args: tuple[Any, ...], state: dict[str, Any]
) -> BaseException:
    obj = cls.__new__(cls, *args)
    obj.args = args
    obj.__dict__.update(state)
    return obj


def _reduce_exception(exc: BaseException) -> tuple[Any, ...]:
    return (_rebuild_exception, (type(exc), exc.args, dict(exc.__dict__)))


def _round_trips(exc: BaseException) -> bool:
    try:
        pickle.loads(pickle.dumps(exc))
    except Exception:
        return False
    return True


def ensure_picklable(exc: BaseException) -> BaseException:
    """``exc`` itself if it survives pickle (possibly after registering a generic reducer for its
    class), else a :class:`JobStepError` describing it."""
    if _round_trips(exc):
        return exc
    if isinstance(exc, Exception):
        copyreg.pickle(type(exc), _reduce_exception)
        if _round_trips(exc):
            return exc
    code = exc.code if isinstance(exc, OrangeError) else "jobs.step_failed"
    message = exc.message if isinstance(exc, OrangeError) else str(exc)
    return JobStepError(
        redact(message)[:500],
        details={"code": code, "type": f"{type(exc).__module__}.{type(exc).__qualname__}"},
    )


def _is_transient(exc: BaseException) -> bool:
    """Retry timeouts and errors the runtime flagged as transient (429/503, connection resets).

    orange_runtime puts the flag in ``OrangeError.details["transient"]``; a plain ``transient``
    attribute is honoured too for other callers."""
    if isinstance(exc, AgentTimeout) or getattr(exc, "transient", False) is True:
        return True
    details = getattr(exc, "details", None)
    return isinstance(details, dict) and details.get("transient") is True


async def _invoke(fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]) -> Any:
    if inspect.iscoroutinefunction(fn):
        return await fn(*args, **kwargs)
    result = await asyncio.to_thread(fn, *args, **kwargs)
    if inspect.isawaitable(result):
        result = await result
    return result


def _in_workflow() -> bool:
    try:
        return DBOS.workflow_id is not None
    except Exception:  # DBOS not initialised
        return False


class DbosJobContext:
    """:class:`orange_core.jobs.JobContext` running inside a ``@DBOS.workflow``.

    Args:
        job_id / workspace_id: identity (``J0001`` / workspace UUID).
        read_control: sync callable returning the requested control (``JobService.control_of``).
        read_answer: sync callable ``qid -> AnswerStatus`` (inbox lookup).
        on_waiting: sync, idempotent ``(question_id, n) -> control | None`` run inside the first
            check step of a new wait; returning ``"pause"`` / ``"cancel"`` (or raising ``JobPaused`` /
            ``JobCancelled``) ends the wait with that exception, recorded for replays.
        on_resumed: sync, idempotent bookkeeping ``(question_id, n)`` after a wait (outside steps).
        release_slot / acquire_slot: the machine-wide capacity controller
            (:mod:`orange_server.jobs.capacity`): the slot is given back once a wait really starts and
            taken again after the answer arrived, before the pipeline continues. Plain calls outside
            the step sequence (replays are unaffected).
        step_retries: extra attempts for transient step failures.
    """

    def __init__(
        self,
        job_id: str,
        workspace_id: str,
        *,
        read_control: Callable[[], Control | str] | None = None,
        read_answer: Callable[[str], AnswerStatus] | None = None,
        on_waiting: Callable[[str, int], Control | str | None] | None = None,
        on_resumed: Callable[[str, int], None] | None = None,
        release_slot: Callable[[], None] | None = None,
        acquire_slot: Callable[[], Awaitable[None]] | None = None,
        step_retries: int = STEP_RETRIES,
        recv_chunk_s: float = RECV_CHUNK_S,
    ) -> None:
        self.job_id = job_id
        self.workspace_id = workspace_id
        self._read_control = read_control
        self._read_answer = read_answer
        self._on_waiting = on_waiting
        self._on_resumed = on_resumed
        self._release_slot = release_slot
        self._acquire_slot = acquire_slot
        self._step_retries = max(0, step_retries)
        self._recv_chunk_s = recv_chunk_s
        self._waits: dict[str, int] = {}
        self.steps: list[str] = []  # names of the steps called in this execution (diagnostics)

    @property
    def workflow_id(self) -> str | None:
        return DBOS.workflow_id if _in_workflow() else None

    # --- JobContext -----------------------------------------------------------------------------
    async def step(
        self, name: str, fn: Callable[..., Any] | Callable[..., Awaitable[Any]], *args: Any, **kwargs: Any
    ) -> Any:
        self.steps.append(name)
        retries = self._step_retries

        async def body() -> Any:
            attempt = 0
            while True:
                try:
                    return await _invoke(fn, args, kwargs)
                except Exception as exc:
                    if attempt < retries and _is_transient(exc):
                        attempt += 1
                        log.info(
                            "step %s: transient failure (%s), retry %d", name, type(exc).__name__, attempt
                        )
                        await asyncio.sleep(_RETRY_DELAY_S * attempt)
                        continue
                    safe = ensure_picklable(exc)
                    if safe is exc:
                        raise
                    raise safe from exc

        if not _in_workflow():  # e.g. unit tests outside a workflow: behave like a plain call
            return await body()
        return await DBOS.run_step_async({"name": name}, body)

    async def wait_for_answer(self, question_id: str, timeout_s: float | None = None) -> Answer | None:
        n = self._waits[question_id] = self._waits.get(question_id, 0) + 1
        tag = f"{question_id}:{n}"
        # The control decision is part of the recorded step output: a replay raises (or waits)
        # exactly like the original execution, whatever the job's control is now.
        status = await self.step(f"answer:{tag}:check:0", self._first_check, question_id, n)
        done, answer = _settled(status)
        if done:
            return answer
        control = (status or {}).get("control")
        if control == Control.PAUSE.value:
            raise JobPaused("job paused", details={"job_id": self.job_id})
        if control == Control.CANCEL.value:
            raise JobCancelled("job cancelled", details={"job_id": self.job_id})
        if self._release_slot is not None:  # waiting for the user does not count against [jobs] max_running
            self._release_slot()
        remaining = timeout_s
        i = 0
        while True:
            chunk = self._recv_chunk_s if remaining is None else min(self._recv_chunk_s, remaining)
            if chunk <= 0:
                answer = None
                break
            message = await DBOS.recv_async(answer_topic(question_id), timeout_seconds=chunk)
            answer = _parse_message(message, question_id)
            if answer is not None:
                break
            i += 1
            status = await self.step(f"answer:{tag}:check:{i}", self._answer_status, question_id)
            done, answer = _settled(status)
            if done:
                break
            if remaining is not None:
                remaining -= chunk
        if self._acquire_slot is not None:  # continue only with a free slot (the job shows queued)
            await self._acquire_slot()
        await self._bookkeep(self._on_resumed, question_id, n)
        return answer

    async def sleep(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if _in_workflow():
            await DBOS.sleep_async(seconds)
        else:
            await asyncio.sleep(seconds)

    async def now(self) -> datetime:
        return parse_ts(await self.step("clock:now", _now_iso))

    async def checkpoint(self) -> None:
        value = await self.step("control:check", self._control)
        if value == Control.PAUSE.value:
            raise JobPaused("job paused", details={"job_id": self.job_id})
        if value == Control.CANCEL.value:
            raise JobCancelled("job cancelled", details={"job_id": self.job_id})

    # --- helpers ----------------------------------------------------------------------------------
    def _control(self) -> str:
        if self._read_control is None:
            return Control.RUN.value
        value = self._read_control()
        return value.value if isinstance(value, Control) else str(value)

    def _answer_status(self, question_id: str) -> AnswerStatus:
        if self._read_answer is None:
            return {"status": "open"}
        return self._read_answer(question_id)

    def _first_check(self, question_id: str, n: int) -> AnswerStatus:
        """Body of the ``check:0`` step: the inbox status plus, for a wait that really starts, the
        control ``on_waiting`` asks to honour (``pause`` / ``cancel``) - recorded with the status."""
        status = dict(self._answer_status(question_id) or {"status": "open"})
        if _settled(status)[0] or self._on_waiting is None:
            return status
        try:
            control = self._on_waiting(question_id, n)
        except JobPaused:
            control = Control.PAUSE
        except JobCancelled:
            control = Control.CANCEL
        except Exception as exc:  # bookkeeping must never break the workflow
            log.warning("job bookkeeping for %s failed: %s", question_id, redact(str(exc))[:300])
            control = None
        value = control.value if isinstance(control, Control) else control
        if value in (Control.PAUSE.value, Control.CANCEL.value):
            status["control"] = value
        return status

    @staticmethod
    async def _bookkeep(callback: Callable[[str, int], None] | None, question_id: str, n: int) -> None:
        if callback is None:
            return
        try:
            await asyncio.to_thread(callback, question_id, n)
        except Exception as exc:  # outside the step sequence: must never change the workflow's path
            log.warning("job bookkeeping for %s failed: %s", question_id, redact(str(exc))[:300])


def _now_iso() -> str:
    return format_ts(utcnow())


def _settled(status: AnswerStatus | None) -> tuple[bool, Answer | None]:
    """``(stop waiting?, answer)`` for a recorded inbox status."""
    kind = (status or {}).get("status")
    if kind == "answered":
        return True, Answer.model_validate(status["answer"])  # type: ignore[index]
    if kind in ("cancelled", "missing"):
        return True, None
    return False, None


def _parse_message(message: Any, question_id: str) -> Answer | None:
    if message is None:
        return None
    try:
        answer = Answer.model_validate(message)
    except Exception:
        log.warning("ignoring malformed answer message for %s", question_id)
        return None
    if answer.question_id != question_id:
        log.warning("ignoring answer for %s delivered on the topic of %s", answer.question_id, question_id)
        return None
    return answer
