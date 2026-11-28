"""Helpers for orange-server's durable (DBOS) jobs (ARCHITECTURE.md §6, plan D5).

Chosen granularity
------------------
**One ``AgentCall`` = one durable step.** Background pipelines (explore, verify, scan) are
deterministic orange-core code around *tool-less (or read-only-tool) structured calls*. The server
executes each call as ``await ctx.step(name, run_call_step, runtime, call)``; DBOS checkpoints the
step's JSON result, so on recovery a finished call is not repeated (no double charge) and an
interrupted one is re-run from scratch (steps are at-least-once; the metered runtime charges both
executions, as the provider bills both - ``orange_core.budget.metered``, "Executions").

pydantic-ai's ``DBOSDurability`` capability is deliberately **not** used for background pipelines:

* it would make every model request inside one call a separate step, but our calls are short and
  their intermediate requests have no value on their own (and replays would need the agent - its
  name, tools and model instances - to be registered before ``DBOS.launch()``, which does not fit
  per-call agents built from the model routing table);
* function tools are *not* steps under ``DBOSDurability`` anyway, so side-effecting tools would
  still re-run on recovery;
* blocking questions must not use ``AskUser`` in a workflow (DBOS cannot wait for external events);
  pipelines return ``NeedsInput``, create an inbox question in a step and ``DBOS.recv`` the answer.

The foreground chat is not durable at all: its history lives in the ``ConversationStore``
(:mod:`orange_runtime.conversations`) and a crashed turn is simply re-sent by the client.

Step payloads
-------------
Step results must be JSON-serializable (ARCHITECTURE.md §6) and are re-validated after the step:

* :func:`dump_agent_result` / :func:`load_agent_result` - ``AgentResult`` <-> plain JSON dict. The
  output is dumped **by field name without computed fields** and validated with ``by_name=True``, so
  aliased fields (``from_: str = Field(alias="from")``, distinct validation / serialization aliases)
  and ``@computed_field``s on ``extra="forbid"`` models round-trip;
* :func:`run_call_step` - run a call and return its dumped result (the function to hand to
  ``ctx.step``); :func:`run_call_durably` does both halves for a ``JobContext``;
* :func:`error_payload` - a JSON-safe description of a runtime error (code, message, details) for
  job events and logs. DBOS itself re-raises a failed step's exception with pickle; keep using the
  ``orange_core.runtime_api`` exception types for control flow.

Nothing here imports DBOS: the helpers only depend on the ``JobContext`` protocol.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, TypeVar

from orange_core.errors import OrangeError
from orange_core.jobs import JobContext
from orange_core.runtime_api import AgentCall, AgentResult, AgentRuntime, ModelRef, NeedsInput, Usage
from orange_core.secrets import redact
from pydantic import BaseModel

__all__ = [
    "PAYLOAD_VERSION",
    "dump_agent_result",
    "error_payload",
    "load_agent_result",
    "run_call_durably",
    "run_call_step",
]

T = TypeVar("T", bound=BaseModel)

PAYLOAD_VERSION = 1


def dump_agent_result(result: AgentResult[Any]) -> dict[str, Any]:
    """``AgentResult`` as a JSON-safe dict (``json.dumps``-able, no Python objects)."""
    output = result.output
    return {
        "v": PAYLOAD_VERSION,
        "output": _dump_model(output) if output is not None else None,
        "output_type": f"{type(output).__module__}.{type(output).__qualname__}"
        if output is not None
        else None,
        "needs_input": _dump_model(result.needs_input) if result.needs_input is not None else None,
        "usage": result.usage.model_dump(mode="json"),
        "model": result.model.model_dump(mode="json"),
        "prompt_ref": result.prompt_ref,
        "trace_id": result.trace_id,
        "duration_s": result.duration_s,
    }


def load_agent_result(data: Mapping[str, Any], output_type: type[T]) -> AgentResult[T]:
    """Rebuild (and re-validate) an ``AgentResult[output_type]`` from :func:`dump_agent_result` output."""
    version = data.get("v", PAYLOAD_VERSION)
    if version != PAYLOAD_VERSION:
        raise ValueError(f"unsupported agent result payload version {version!r}")
    raw_output = data.get("output")
    raw_needs = data.get("needs_input")
    return AgentResult[output_type](  # type: ignore[valid-type]
        output=_load_model(output_type, raw_output) if raw_output is not None else None,
        needs_input=_load_model(NeedsInput, raw_needs) if raw_needs is not None else None,
        usage=Usage.model_validate(data.get("usage") or {}),
        model=ModelRef.model_validate(data["model"]),
        prompt_ref=data["prompt_ref"],
        trace_id=data["trace_id"],
        duration_s=float(data.get("duration_s") or 0.0),
    )


def _dump_model(model: BaseModel) -> Any:
    # Field names (not aliases): validation below accepts them whatever aliases the model declares.
    # Computed fields are derived on load and an ``extra="forbid"`` model would reject them.
    return model.model_dump(mode="json", by_alias=False, exclude_computed_fields=True)


def _load_model(model_type: type[T], data: Any) -> T:
    return model_type.model_validate(data, by_alias=True, by_name=True)


async def run_call_step(runtime: AgentRuntime, call: AgentCall[Any]) -> dict[str, Any]:
    """Run ``call`` and return :func:`dump_agent_result` of the result (the body of a durable step)."""
    return dump_agent_result(await runtime.run(call))


async def run_call_durably(
    ctx: JobContext, step_name: str, runtime: AgentRuntime, call: AgentCall[T]
) -> AgentResult[T]:
    """``ctx.step(step_name, run_call_step, runtime, call)`` + re-validation into ``AgentResult[T]``."""
    payload = await ctx.step(step_name, run_call_step, runtime, call)
    return load_agent_result(payload, call.output_type)


def error_payload(error: BaseException) -> dict[str, Any]:
    """JSON-safe ``{"code", "message", "details", "type"}`` for an error (messages redacted)."""
    if isinstance(error, OrangeError):
        return {
            "code": error.code,
            "message": redact(error.message),
            "details": _json_safe(error.details),
            "type": type(error).__name__,
        }
    return {
        "code": "runtime.failure",
        "message": redact(str(error))[:500],
        "details": {},
        "type": type(error).__name__,
    }


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, BaseModel):
        return _json_safe(value.model_dump(mode="json"))
    if isinstance(value, Mapping):
        return {str(k): _json_safe(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set | frozenset):
        return [_json_safe(v) for v in value]
    return redact(repr(value))
