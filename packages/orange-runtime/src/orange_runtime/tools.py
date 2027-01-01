"""``ToolSpec`` (framework-agnostic, ``orange_core.runtime_api``) -> pydantic-ai ``Tool``.

Rules (ARCHITECTURE.md §5):

* ``ToolSpec.func`` may be sync or async. Sync functions run in a worker thread so they never block
  the event loop.
* ``ToolSpec.func`` may be a function, a bound method, a ``functools.partial`` (e.g. binding services)
  or an instance with ``__call__``. The JSON schema is derived from the parameter annotations of
  ``inspect.signature(func, eval_str=True)`` (partially applied parameters are gone; ``Annotated``
  metadata is kept) and the ``Args:`` section of the underlying function's docstring, if any;
  annotations must be resolvable from the function's module (string annotations under
  ``from __future__ import annotations`` are fine). ``ToolSpec.description`` is the tool
  description the model sees.
* If the first parameter is annotated :class:`~orange_core.runtime_api.ToolContext`, it receives
  ``ToolContext(attribution=..., services=spec.services)`` and is hidden from the model. Its
  ``approved_by_user`` is true only when the user answered the approval request of this call.
* Exceptions raised by the tool become a ``ModelRetry`` carrying a **redacted, length-bounded**
  message (the model may correct its arguments); a tool that keeps failing exhausts its retry budget
  (``max_retries``) and the call fails. Control-flow errors in :data:`PASSTHROUGH_ERRORS` (budget
  exhausted, job paused / cancelled, agent cancelled) are never shown to the model: they abort the
  run unchanged.
* ``ToolSpec.requires_approval``: in the foreground chat (``honor_approval=True``) the call is deferred
  to the user through pydantic-ai's approval flow. Everywhere else (headless / background calls, where
  nobody can approve) the function is **never called**: the model gets a ``ToolFailed`` result saying
  the tool needs approval (:data:`APPROVAL_UNAVAILABLE`) and the description tells it so up front.
* ``ToolSpec.approval`` (per-call predicate from the permission policy): decided per call with the
  model's arguments. In the foreground chat a call that needs approval raises pydantic-ai's
  ``ApprovalRequired`` unless it was approved already (``RunContext.tool_call_approved``); in
  unattended runs it is refused with :data:`APPROVAL_UNAVAILABLE`. A predicate that raises counts as
  "needs approval" (fail closed).
* ``reviewer`` (``approvals_reviewer = "auto_review"``): in the foreground chat a call that needs
  approval goes to the reviewer first. Approve → the call runs; deny → the model gets a ``ToolFailed``
  with the reason (:data:`APPROVAL_DENIED`); no verdict (``None``) or an error → the call is deferred
  to the user as usual. It never runs without an approval.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import logging
from collections.abc import Callable
from typing import Any

from orange_core.errors import BudgetExceeded, OrangeError
from orange_core.jobs import JobCancelled, JobPaused
from orange_core.runtime_api import (
    AgentCancelled,
    ApprovalRequest,
    ApprovalReviewer,
    ApprovalVerdict,
    CallAttribution,
    NeedsInputRaised,
    RuntimeFailure,
    ToolContext,
    ToolSpec,
)
from orange_core.secrets import redact
from pydantic_ai import ApprovalRequired, CallDeferred, ModelRetry, RunContext, Tool, ToolFailed

__all__ = [
    "APPROVAL_DENIED",
    "APPROVAL_UNAVAILABLE",
    "DEFAULT_TOOL_RETRIES",
    "MAX_TOOL_ERROR_CHARS",
    "PASSTHROUGH_ERRORS",
    "tool_error_message",
    "tool_from_spec",
]

log = logging.getLogger(__name__)

DEFAULT_TOOL_RETRIES = 2
MAX_TOOL_ERROR_CHARS = 400

#: Raised inside a tool, these abort the whole call instead of being reported to the model.
PASSTHROUGH_ERRORS: tuple[type[BaseException], ...] = (
    BudgetExceeded,
    JobPaused,
    JobCancelled,
    AgentCancelled,
    NeedsInputRaised,
)

#: Told to the model when it calls an approval-gated tool in a run nobody can approve (``{name}``).
APPROVAL_UNAVAILABLE = (
    "Tool '{name}' requires the user's approval, which is not available in this unattended run. "
    "It was not executed; do not call it again and continue without it."
)
_APPROVAL_NOTE = " (Requires the user's approval: not available in this run.)"
#: Told to the model when the approval reviewer refused a call (``{name}``, ``{reason}``).
APPROVAL_DENIED = (
    "Tool '{name}' was not approved by the approval reviewer: {reason} "
    "It was not executed; ask the user if the action is really wanted."
)

#: pydantic-ai control flow raised by (runtime-aware) tools: never rewrapped.
_CONTROL_FLOW: tuple[type[BaseException], ...] = (ModelRetry, ToolFailed, CallDeferred, ApprovalRequired)


def _is_tool_context(annotation: Any) -> bool:
    if annotation is ToolContext:
        return True
    return isinstance(annotation, type) and issubclass(annotation, ToolContext)


def _target(func: Callable[..., Any]) -> Any:
    """The routine behind ``func``: partials unwrapped, a callable instance -> its bound ``__call__``."""
    while isinstance(func, functools.partial):
        func = func.func
    if inspect.isroutine(func) or inspect.isclass(func):
        return func
    return getattr(func, "__call__", func)  # noqa: B004 - the bound method itself is wanted


def tool_error_message(tool_name: str, exc: BaseException, *, limit: int = MAX_TOOL_ERROR_CHARS) -> str:
    """What the model is told when ``tool_name`` raised ``exc`` (redacted, at most ``limit`` chars)."""
    if isinstance(exc, OrangeError):
        detail = f"{exc.code}: {exc.message}"
    else:
        text = str(exc).strip()
        detail = f"{type(exc).__name__}: {text}" if text else type(exc).__name__
    message = f"Tool '{tool_name}' failed ({redact(detail)}). Check the arguments and try again, or proceed without it."
    if len(message) > limit:
        message = message[: max(limit - 1, 0)] + "…"
    return message


def tool_from_spec(
    spec: ToolSpec,
    attribution: CallAttribution,
    *,
    max_retries: int = DEFAULT_TOOL_RETRIES,
    honor_approval: bool = False,
    error_chars: int = MAX_TOOL_ERROR_CHARS,
    reviewer: ApprovalReviewer | None = None,
) -> Tool[Any]:
    """Wrap ``spec`` as a pydantic-ai :class:`~pydantic_ai.Tool`.

    ``honor_approval=True`` (foreground chat only) maps ``spec.requires_approval`` onto pydantic-ai's
    deferred approval flow. Otherwise (headless / background calls never wait for a human) an
    approval-gated tool is offered but never executed: calling it yields a ``ToolFailed`` result
    (:data:`APPROVAL_UNAVAILABLE`). ``spec.approval`` decides per call; ``reviewer`` (chat only) answers
    approval requests before the user is asked (see the module docstring).
    Raises :class:`RuntimeFailure` when the function's signature cannot be turned into a schema.
    """
    func = spec.func
    target = _target(func)
    try:
        # eval_str resolves string annotations against the function's globals; unlike
        # typing.get_type_hints it also accepts partials and callable instances.
        signature = inspect.signature(func, eval_str=True)
    except Exception as exc:  # unresolvable forward reference, builtin without signature...
        raise RuntimeFailure(
            f"tool {spec.name!r}: cannot read its signature ({type(exc).__name__}: {redact(str(exc))[:300]})",
            details={"tool": spec.name},
        ) from exc

    params = list(signature.parameters.values())
    inject_context = bool(params) and _is_tool_context(params[0].annotation)
    if inject_context:
        params = params[1:]
    visible: list[inspect.Parameter] = []
    for param in params:
        if param.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.VAR_POSITIONAL):
            raise RuntimeFailure(
                f"tool {spec.name!r}: positional-only and *args parameters are not supported",
                details={"tool": spec.name, "parameter": param.name},
            )
        annotation = Any if param.annotation is inspect.Parameter.empty else param.annotation
        visible.append(param.replace(annotation=annotation))
    return_annotation = signature.return_annotation

    is_async = inspect.iscoroutinefunction(func) or inspect.iscoroutinefunction(target)
    services = spec.services
    name = spec.name
    blocked = spec.requires_approval and not honor_approval
    predicate = spec.approval
    # decided inside the call (needs pydantic-ai's RunContext): a per-call predicate, or a static flag
    # whose approval a reviewer may answer
    dynamic = honor_approval and (predicate is not None or (spec.requires_approval and reviewer is not None))

    def needs_approval(kwargs: dict[str, Any]) -> bool:
        if spec.requires_approval:
            return True
        if predicate is None:
            return False
        try:
            return bool(predicate(kwargs))
        except Exception:  # fail closed
            log.warning("tool %s: the approval check failed; the call needs approval", name, exc_info=True)
            return True

    async def approve(run_ctx: RunContext[Any] | None, kwargs: dict[str, Any]) -> None:
        """Return when the call may run; raise when it may not (yet)."""
        if not honor_approval:
            if blocked or (predicate is not None and needs_approval(kwargs)):
                log.warning("tool %s requires approval; refused in an unattended run", name)
                raise ToolFailed(APPROVAL_UNAVAILABLE.format(name=name))
            return
        if run_ctx is None or not needs_approval(kwargs) or run_ctx.tool_call_approved:
            return
        verdict = await _review(reviewer, name, kwargs, run_ctx.tool_call_id, attribution)
        if verdict is None:
            raise ApprovalRequired()  # the user decides
        if not verdict.approve:
            raise ToolFailed(APPROVAL_DENIED.format(name=name, reason=verdict.reason))

    async def invoke(*ctx_arg: Any, **kwargs: Any) -> Any:
        run_ctx = ctx_arg[0] if ctx_arg else None
        await approve(run_ctx, kwargs)
        if inject_context:
            # without a RunContext a static flag was deferred by pydantic-ai itself: it runs once approved
            approved = spec.requires_approval if run_ctx is None else run_ctx.tool_call_approved
            ctx = ToolContext(
                attribution=attribution, services=services, approved_by_user=honor_approval and approved
            )
            call: Callable[[], Any] = functools.partial(func, ctx, **kwargs)
        else:
            call = functools.partial(func, **kwargs)
        try:
            if is_async:
                return await call()
            result = await asyncio.to_thread(call)
            if inspect.isawaitable(result):  # a sync function returning an awaitable
                result = await result
            return result
        except PASSTHROUGH_ERRORS:
            raise
        except _CONTROL_FLOW:
            raise
        except Exception as exc:
            message = tool_error_message(name, exc, limit=error_chars)
            log.warning("tool %s raised %s; asking the model to retry", name, type(exc).__name__)
            raise ModelRetry(message) from exc

    invoke.__name__ = name
    invoke.__qualname__ = name
    invoke.__module__ = getattr(target, "__module__", None) or __name__
    invoke.__doc__ = inspect.getdoc(target) or spec.description
    annotations = {p.name: p.annotation for p in visible}
    if return_annotation is not inspect.Signature.empty:
        annotations["return"] = return_annotation
    leading: list[inspect.Parameter] = []
    if dynamic:  # pydantic-ai passes its RunContext first (hidden from the model)
        leading = [inspect.Parameter("_run_ctx", inspect.Parameter.POSITIONAL_ONLY, annotation=RunContext[Any])]
        annotations = {"_run_ctx": RunContext[Any], **annotations}
    invoke.__annotations__ = annotations
    invoke.__signature__ = signature.replace(  # type: ignore[attr-defined]
        parameters=[*leading, *visible], return_annotation=return_annotation
    )

    try:
        return Tool(
            invoke,
            takes_ctx=dynamic,
            name=name,
            description=spec.description + _APPROVAL_NOTE if blocked else spec.description,
            max_retries=max_retries,
            requires_approval=bool(honor_approval and spec.requires_approval and not dynamic),
            metadata={"orange_side_effects": spec.side_effects},
        )
    except Exception as exc:
        raise RuntimeFailure(
            f"tool {spec.name!r}: cannot build a JSON schema ({type(exc).__name__}: {redact(str(exc))[:300]})",
            details={"tool": spec.name},
        ) from exc


async def _review(
    reviewer: ApprovalReviewer | None,
    name: str,
    arguments: dict[str, Any],
    tool_call_id: str | None,
    attribution: CallAttribution,
) -> ApprovalVerdict | None:
    """The reviewer's verdict, or ``None`` (no reviewer, it could not decide, or it failed)."""
    if reviewer is None:
        return None
    request = ApprovalRequest(
        tool=name, arguments=dict(arguments), tool_call_id=tool_call_id, attribution=attribution
    )
    try:
        verdict = await reviewer(request)
    except (AgentCancelled, JobCancelled, JobPaused):
        raise
    except Exception:  # budget exhausted, routing refused, timeout... fail closed: the user decides
        log.warning("the approval reviewer failed on tool %s; asking the user", name, exc_info=True)
        return None
    return verdict if isinstance(verdict, ApprovalVerdict) else None
