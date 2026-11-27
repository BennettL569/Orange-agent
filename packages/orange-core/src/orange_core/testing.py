"""Test doubles for domain code (ARCHITECTURE.md §2: LLMs are never called in tests).

:class:`FakeRuntime` implements :class:`~orange_core.runtime_api.AgentRuntime`::

    rt = FakeRuntime({
        "explorer": lambda call: Cards(cards=[...]),          # computed from the call
        "novelty_critic": NoveltyVerdict(novel=True, ...),     # constant
        "judge": [Score(value=7), Score(value=8)],             # consumed in order, one per call
        "clarifier": NeedsInput(question="Which dataset?", why="..."),
    })
    result = await rt.run(call)
    assert rt.calls[0].role == "explorer"

Handler results may be: an instance of ``call.output_type``; another Pydantic model or a ``dict``
(validated into ``call.output_type``); :class:`~orange_core.runtime_api.NeedsInput` (only if
``call.allow_needs_input``); an exception instance (raised). Callables may be sync or async. A list
is consumed one element per call; running past its end is an error.

Usage is deterministic: ``input_tokens = len(instructions + user_prompt) // 4``,
``output_tokens = len(output_json) // 4``, ``requests = 1``; ``cost_usd`` is ``None`` unless
``usd_per_1k_tokens`` is given.

Pytest fixtures (``orange_home``, ``workspace``, ``fake_runtime``…) live in
:mod:`orange_core.testing_fixtures`, enabled for the whole repository by the root ``conftest.py``.
"""

from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ValidationError

from orange_core.runtime_api import AgentCall, AgentResult, NeedsInput, OutputValidationFailed, Usage

__all__ = ["FakeRuntime", "FakeRuntimeError", "Handler"]

Handler = Any  # BaseModel | NeedsInput | dict | Exception | Callable[[AgentCall], ...] | list[...]


class FakeRuntimeError(AssertionError):
    """Mis-configured FakeRuntime (no handler for a role, list exhausted). Deliberately *not* an
    ``OrangeError`` so domain code cannot swallow it as a runtime failure."""


class FakeRuntime:
    """Deterministic :class:`AgentRuntime` for tests; records every call in :attr:`calls`."""

    def __init__(
        self,
        handlers: Mapping[str, Handler] | None = None,
        *,
        default: Handler | None = None,
        usd_per_1k_tokens: float | None = None,
    ) -> None:
        self._handlers: dict[str, Handler] = {}
        self._queues: dict[str, list[Any]] = {}
        self._default = default
        self.usd_per_1k_tokens = usd_per_1k_tokens
        self.calls: list[AgentCall[Any]] = []
        for role, handler in (handlers or {}).items():
            self.set_handler(role, handler)

    def set_handler(self, role: str, handler: Handler) -> None:
        """Install / replace the handler of ``role`` (a list resets that role's queue)."""
        if isinstance(handler, list):
            self._queues[role] = list(handler)
            self._handlers.pop(role, None)
        else:
            self._handlers[role] = handler
            self._queues.pop(role, None)

    def calls_for(self, role: str) -> list[AgentCall[Any]]:
        return [c for c in self.calls if c.role == role]

    def describe(self) -> dict[str, Any]:
        return {"runtime": "fake", "version": "0"}

    def _next(self, call: AgentCall[Any]) -> Handler:
        role = call.role
        if role in self._queues:
            queue = self._queues[role]
            if not queue:
                raise FakeRuntimeError(f"FakeRuntime: no more scripted outputs for role {role!r}")
            return queue.pop(0)
        if role in self._handlers:
            return self._handlers[role]
        if self._default is not None:
            return self._default
        known = sorted({*self._handlers, *self._queues})
        raise FakeRuntimeError(f"FakeRuntime: no handler for role {role!r} (configured roles: {known})")

    async def run(self, call: AgentCall[Any]) -> AgentResult[Any]:
        self.calls.append(call)
        produced = self._next(call)
        if callable(produced) and not isinstance(produced, type):
            produced = produced(call)
            if inspect.isawaitable(produced):
                produced = await produced
        if isinstance(produced, BaseException):
            raise produced

        output: BaseModel | None = None
        needs_input: NeedsInput | None = None
        if isinstance(produced, NeedsInput) and call.output_type is not NeedsInput:
            if not call.allow_needs_input:
                raise OutputValidationFailed(
                    f"FakeRuntime: role {call.role!r} returned NeedsInput but the call does not allow it"
                )
            needs_input = produced
        else:
            output = self._coerce(call, produced)

        payload = (output or needs_input).model_dump_json() if (output or needs_input) is not None else ""
        input_tokens = len(call.instructions + call.user_prompt) // 4
        output_tokens = len(payload) // 4
        cost = None
        if self.usd_per_1k_tokens is not None:
            cost = (input_tokens + output_tokens) / 1000 * self.usd_per_1k_tokens
        return AgentResult[call.output_type](  # type: ignore[name-defined]
            output=output,
            needs_input=needs_input,
            usage=Usage(requests=1, input_tokens=input_tokens, output_tokens=output_tokens, cost_usd=cost),
            model=call.model,
            prompt_ref=call.prompt_ref,
            trace_id=f"trace_fake_{len(self.calls):04d}",
            duration_s=0.0,
        )

    @staticmethod
    def _coerce(call: AgentCall[Any], produced: Any) -> BaseModel:
        target = call.output_type
        if isinstance(produced, target):
            return produced
        if isinstance(produced, BaseModel):
            produced = produced.model_dump()
        if isinstance(produced, dict):
            try:
                return target.model_validate(produced)
            except ValidationError as exc:
                raise OutputValidationFailed(
                    f"FakeRuntime: output for role {call.role!r} does not validate as {target.__name__}: {exc}"
                ) from exc
        raise FakeRuntimeError(
            f"FakeRuntime: handler for role {call.role!r} produced {type(produced).__name__}, "
            f"expected {target.__name__}, dict, NeedsInput or an exception"
        )
