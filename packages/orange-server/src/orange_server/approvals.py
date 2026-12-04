"""Permission policy of a workspace and the approval auto-reviewer of the chat (plan D1′;
``docs/dev/PRIVACY.md`` "Permissions").

* :func:`workspace_policy` — the effective :class:`~orange_capabilities.permissions.PermissionPolicy`
  of a workspace (app settings + project overrides). Without the capabilities package there are no
  tools, so there is nothing to decide.
* :func:`build_approval_reviewer` — with ``approvals_reviewer = "auto_review"``, an async callable the
  chat agent hands each approval request to before the user is asked (``orange_runtime.tools``). It
  asks the ``approval_reviewer`` role (prompt ``approval_reviewer.review``) through the workspace's
  metered runtime (``budget.charged`` with role ``approval_reviewer``, stage ``chat``) and appends every
  verdict to the event log as ``approval.reviewed`` (idempotency key per tool call id). **Fail closed**:
  role not routed, routing refused (privacy modes), budget exhausted, timeout, invalid output → it
  returns ``None`` and the request goes to the user; a call never runs without an approval.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from fastapi.concurrency import run_in_threadpool
from orange_core.events import Actor, NewEvent
from orange_core.prompts import fence
from orange_core.questions.events import APPROVAL_REVIEWED
from orange_core.runtime_api import ApprovalRequest, ApprovalReviewer, ApprovalVerdict, CallAttribution
from orange_core.secrets import redact

__all__ = [
    "APPROVAL_REVIEWED",
    "REVIEWER_ROLE",
    "REVIEW_PROMPT_ID",
    "build_approval_reviewer",
    "check_permission_patch",
    "workspace_policy",
]

log = logging.getLogger(__name__)

REVIEWER_ROLE = "approval_reviewer"
REVIEW_PROMPT_ID = "approval_reviewer.review"
REVIEW_TIMEOUT_S = 60.0
MAX_ARGUMENT_CHARS = 2000
MAX_REQUEST_CHARS = 2000
CHAT_STAGE = "chat"


def workspace_policy(app_config: Any, project_config: Any = None) -> Any:
    """The effective permission policy (``None`` without the capabilities package)."""
    try:
        from orange_capabilities.permissions import PermissionPolicy
    except ModuleNotFoundError as exc:  # pragma: no cover - the package ships with the server
        if exc.name and exc.name.startswith("orange_capabilities"):
            return None
        raise
    return PermissionPolicy.from_config(app_config, project_config)


def _bounded(text: str, limit: int, *, attribute: bool = False) -> str:
    text = fence(redact(text), empty="").replace("<", "‹").replace(">", "›")
    if attribute:
        text = text.replace('"', "”")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _rules_text(policy: Any) -> str:
    rules = [f"- {r.action} {r.tool} on {r.resource} ({r.level})" for r in policy.rules]
    return "\n".join(rules) if rules else "(no rules)"


def _budget_text(services: Any) -> str:
    try:
        status = services.budget.status("project")
    except Exception:
        return "unknown"
    limit = "none" if status.limit is None else f"{status.limit:.2f}"
    remaining = "n/a" if status.remaining is None else f"{status.remaining:.2f}"
    return f"spent {status.spent:.2f} {status.currency}, limit {limit}, remaining {remaining}"


def build_approval_reviewer(
    ow: Any, policy: Any, *, conversation_id: str | None, user_request: str
) -> ApprovalReviewer | None:
    """The reviewer callable for one chat turn, or ``None`` when the user answers approvals."""
    if policy is None or getattr(policy, "approvals_reviewer", "user") != "auto_review":
        return None

    async def review(request: ApprovalRequest) -> ApprovalVerdict | None:
        try:
            verdict, model = await asyncio.wait_for(_ask(request), REVIEW_TIMEOUT_S)
        except Exception as exc:  # fail closed: the user decides
            log.warning(
                "approval reviewer unavailable for %s (%s); asking the user", request.tool, type(exc).__name__
            )
            return None
        if verdict is None:
            return None
        try:
            await run_in_threadpool(_record, request, verdict, model)
        except Exception:  # an unrecorded verdict is not acted on
            log.warning(
                "could not record the approval verdict for %s; asking the user", request.tool, exc_info=True
            )
            return None
        return verdict

    async def _ask(request: ApprovalRequest) -> tuple[ApprovalVerdict | None, str | None]:
        from orange_capabilities.registry import TOOLS_BY_NAME

        services = ow.services
        info = TOOLS_BY_NAME.get(request.tool)
        resource = info.resource_of(request.arguments) if info is not None else "*"
        arguments = json.dumps(request.arguments, ensure_ascii=False, sort_keys=True, default=str)
        attribution = CallAttribution(role=REVIEWER_ROLE, workspace_id=ow.id, stage=CHAT_STAGE)
        call = services.make_call(
            REVIEWER_ROLE,
            REVIEW_PROMPT_ID,
            {
                "tool": _bounded(request.tool, 200, attribute=True),
                "description": _bounded(info.description if info is not None else "", MAX_ARGUMENT_CHARS),
                "resource": _bounded(resource, MAX_ARGUMENT_CHARS, attribute=True),
                "arguments": _bounded(arguments, MAX_ARGUMENT_CHARS),
                "request": _bounded(user_request.strip() or "(no message)", MAX_REQUEST_CHARS),
                "mode": policy.mode,
                "rules": _bounded(_rules_text(policy), MAX_ARGUMENT_CHARS),
                "budget": _budget_text(services),
            },
            ApprovalVerdict,
            attribution=attribution,
            metadata={"conversation_id": conversation_id, "tool_call_id": request.tool_call_id},
        )
        result = await services.runtime.run(call)
        output = result.output
        if not isinstance(output, ApprovalVerdict):
            return None, None
        return output, result.model.ref

    def _record(request: ApprovalRequest, verdict: ApprovalVerdict, model: str | None) -> None:
        from orange_capabilities.registry import TOOLS_BY_NAME

        info = TOOLS_BY_NAME.get(request.tool)
        call_id = request.tool_call_id or "unknown"
        ow.workspace.commit(
            NewEvent(
                type=APPROVAL_REVIEWED,
                actor=Actor.agent(REVIEWER_ROLE),
                subject=request.tool,
                data={
                    "tool": request.tool,
                    "resource": info.resource_of(request.arguments) if info is not None else "*",
                    "approve": verdict.approve,
                    "reason": verdict.reason,
                    "model": model,
                    "conversation_id": conversation_id,
                    "tool_call_id": request.tool_call_id,
                },
                idem=f"approval:{conversation_id or '-'}:{call_id}",
            )
        )

    return review


def check_permission_patch(patch: Any, config: Any) -> None:
    """Reject a config patch that writes permission rules naming an unknown tool or group (422
    ``permissions.unknown_tool``). ``config`` is the patched config; only patches touching
    ``permissions.rules`` are checked, so an unrelated edit never fails on an older file."""
    section = patch.get("permissions") if isinstance(patch, dict) else None
    if not isinstance(section, dict) or "rules" not in section:
        return
    from orange_capabilities.errors import UnknownPermissionTarget
    from orange_capabilities.permissions import unknown_rule_targets

    bad = unknown_rule_targets(rule.tool for rule in config.permissions.rules)
    if bad:
        raise UnknownPermissionTarget(
            f"permission rules name unknown tools or groups: {', '.join(bad)}", details={"tools": bad}
        )
