"""User-facing text about tools (catalog namespace ``capabilities``): tool labels for the chat UI
and one-line summaries of a pending call for approval dialogs (AG-UI interrupts)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from orange_core.config import ProjectConfig
from orange_core.i18n import t
from pydantic import BaseModel

from orange_capabilities.tools.jobs import INVALID, effective_exploration, exploration_args, to_cents

__all__ = ["PATCH_FIELDS", "approval_summary", "tool_label"]

#: Card fields ``update_point`` may change, in display order (labels ``capabilities.field.<name>``).
PATCH_FIELDS: tuple[str, ...] = (
    "title",
    "problem",
    "hypothesis",
    "motivation",
    "claimed_delta",
    "method",
    "validation",
    "resources",
    "risks",
    "closest_work",
)
_DEPTHS = ("quick", "standard", "deep")


def tool_label(name: str, locale: str | None = None) -> str:
    """Short localized label of tool ``name`` (the name itself for unknown tools)."""
    key = f"capabilities.tool.{name}"
    label = t(key, locale)
    return name if label == key else label


def _join(items: list[str], locale: str | None) -> str:
    return t("capabilities.list_separator", locale).join(items)


def _fields(patch: Any, locale: str | None) -> str:
    if isinstance(patch, BaseModel):
        patch = patch.model_dump(exclude_unset=True, exclude_none=True)
    keys = [k for k, v in patch.items() if v is not None] if isinstance(patch, Mapping) else []
    ordered = [k for k in PATCH_FIELDS if k in keys] + sorted(k for k in keys if k not in PATCH_FIELDS)
    labels = [t(f"capabilities.field.{k}", locale) if k in PATCH_FIELDS else k for k in ordered]
    return _join(labels, locale) if labels else t("capabilities.value.nothing", locale)


def _exploration_summary(args: Mapping[str, Any], locale: str | None, config: ProjectConfig | None) -> str:
    """Approval text of ``start_exploration``. The arguments go through the tool's own validators
    (:func:`~orange_capabilities.tools.jobs.exploration_args`), so the text shows the values the tool
    will run with; omitted values come from ``config`` (or read "default")."""
    values = exploration_args(args)
    if config is not None:  # the defaults the tool itself fills in
        values = effective_exploration(values, config)
    hours, budget, rounds, depth = (values[k] for k in ("hours", "budget", "max_rounds", "depth"))
    if hours is INVALID:
        hours_text = t("capabilities.value.invalid_hours", locale)
    elif hours is None:
        hours_text = t("capabilities.value.default_hours", locale)
    else:
        hours_text = t("capabilities.value.hours", locale, n=hours)
    currency = config.budget.currency if config is not None else None
    if budget is INVALID:
        budget_text = t("capabilities.value.invalid_budget", locale)
    elif budget is None:
        budget_text = t("capabilities.value.default_budget", locale)
    elif currency:  # validated budgets are whole cents already; a config default is shown the same way
        budget_text = t("capabilities.value.budget_money", locale, amount=to_cents(budget), currency=currency)
    else:
        budget_text = t("capabilities.value.budget_amount", locale, amount=to_cents(budget))
    if rounds is INVALID:
        rounds_text = t("capabilities.value.invalid_rounds", locale)
    elif rounds is None:
        rounds_text = t("capabilities.value.default_rounds", locale)
    else:
        rounds_text = t("capabilities.value.rounds", locale, n=int(rounds))
    depth_value = getattr(depth, "value", depth)
    if depth is INVALID:
        depth_text = t("capabilities.value.invalid", locale)
    elif depth_value in _DEPTHS:
        depth_text = t(f"capabilities.depth.{depth_value}", locale)
    else:
        depth_text = t("capabilities.value.default", locale)
    return t(
        "capabilities.approval.start_exploration",
        locale,
        hours=hours_text,
        budget=budget_text,
        rounds=rounds_text,
        depth=depth_text,
    )


def approval_summary(
    name: str, args: Mapping[str, Any], locale: str | None = None, *, config: ProjectConfig | None = None
) -> str:
    """One-line localized description of a pending call of tool ``name`` with ``args``, for the
    approval prompt. ``args`` may be the model's raw arguments or the validated ones (pydantic-ai's
    ``DeferredToolRequests.validated_args``); ``start_exploration``'s are validated here with the
    tool's own validators either way. ``config`` (the workspace's ``orange.toml``) fills in defaults
    of omitted exploration parameters; without it they read "default"."""
    if name == "update_point":
        return t(
            "capabilities.approval.update_point",
            locale,
            point_id=str(args.get("point_id") or "?"),
            fields=_fields(args.get("patch"), locale),
        )
    if name == "start_exploration":
        return _exploration_summary(args, locale, config)
    return t("capabilities.approval.generic", locale, tool=tool_label(name, locale))
