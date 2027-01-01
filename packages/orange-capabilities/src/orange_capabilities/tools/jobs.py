"""Direction and job tools: read the research direction, list jobs, start an exploration window.

``start_exploration`` is approval-gated and delegates to the host's ``services.start_job`` (orange-
server creates the job and starts the durable workflow); a second exploration is not started while
one is still active.
"""

from __future__ import annotations

import asyncio
import inspect
from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Decimal
from types import MappingProxyType
from typing import Annotated, Any

from orange_core.explore.judgement import judgement_view
from orange_core.jobs import JobInfo, JobKind, JobState
from orange_core.runtime_api import ToolContext
from orange_core.shared_types import VerifyDepth
from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, TypeAdapter, ValidationError
from pydantic.json_schema import SkipJsonSchema

from orange_capabilities._common import (
    DIRECTION_CHARS,
    PathScrubber,
    clip,
    iso,
    optional,
    prune,
    require,
    services_of,
    to_json,
)
from orange_capabilities.errors import CapabilityUnavailable

__all__ = [
    "ACTIVE_JOB_STATES",
    "EXPLORATION_PARAMS",
    "INVALID",
    "Budget",
    "Hours",
    "Rounds",
    "as_job_info",
    "effective_exploration",
    "exploration_args",
    "get_direction",
    "job_row",
    "list_jobs",
    "start_exploration",
    "to_cents",
]

MAX_LIST = 50
MAX_ROUNDS = 50  # hard cap of the explore pipeline (EXPLORE-PIPELINE.md §2)
MAX_HOURS = 168.0
#: Jobs in these states count as active (a new exploration is refused while one is active).
ACTIVE_JOB_STATES: frozenset[JobState] = frozenset(
    {JobState.PENDING, JobState.RUNNING, JobState.WAITING_INPUT, JobState.PAUSED}
)


def _no_bool(value: Any) -> Any:
    """Lax number fields would turn ``true`` into 1: refuse booleans (the model gets a retry)."""
    if isinstance(value, bool):
        raise ValueError("expected a number, not true / false")
    return value


def to_cents(value: float) -> float:
    """Money is shown and spent in whole cents (half up, like the approval text's number format)."""
    return float(Decimal(str(value)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


#: Parameter types of :func:`start_exploration`. The approval prompt validates the pending call's
#: arguments with the same types (:func:`exploration_args`), so it describes exactly what will run.
#: (``Field`` first: constraints placed after a validator would leave the JSON schema as ``gt``/``le``.)
Hours = Annotated[float, Field(gt=0, le=MAX_HOURS, allow_inf_nan=False), BeforeValidator(_no_bool)]
Budget = Annotated[
    float, Field(ge=0, allow_inf_nan=False), BeforeValidator(_no_bool), AfterValidator(to_cents)
]
Rounds = Annotated[int, Field(ge=1, le=MAX_ROUNDS), BeforeValidator(_no_bool)]

#: Validators of the parameters of :func:`start_exploration` (``None`` = omitted = project default).
EXPLORATION_PARAMS: Mapping[str, TypeAdapter[Any]] = MappingProxyType(
    {
        "hours": TypeAdapter(Hours | None),
        "budget": TypeAdapter(Budget | None),
        "max_rounds": TypeAdapter(Rounds | None),
        "depth": TypeAdapter(VerifyDepth | None),
    }
)


class _Invalid:
    def __repr__(self) -> str:
        return "INVALID"


#: Marks an argument :func:`start_exploration` would reject.
INVALID: Any = _Invalid()


def exploration_args(args: Mapping[str, Any]) -> dict[str, Any]:
    """The arguments :func:`start_exploration` receives for raw call arguments ``args`` (same
    coercion as the tool): ``None`` for omitted ones, :data:`INVALID` for values it would reject."""
    out: dict[str, Any] = {}
    for name, adapter in EXPLORATION_PARAMS.items():
        try:
            out[name] = adapter.validate_python(args.get(name))
        except ValidationError:
            out[name] = INVALID
    return out


def effective_exploration(values: Mapping[str, Any], config: Any) -> dict[str, Any]:
    """``values`` (validated ``start_exploration`` arguments) with omitted ones replaced by the
    project defaults of ``config`` (``orange.toml`` [explore], [budget], [points])."""
    hours, budget, rounds, depth = (values.get(k) for k in ("hours", "budget", "max_rounds", "depth"))
    return {
        "hours": config.explore.max_hours if hours is None else hours,
        "budget": config.budget.explore_window if budget is None else budget,
        "currency": config.budget.currency,
        "max_rounds": min(config.explore.max_rounds, MAX_ROUNDS) if rounds is None else rounds,
        "depth": config.points.verify_depth if depth is None else getattr(depth, "value", depth),
    }


#: Direction-view fields not passed to the model (the text is handled separately; hashes are noise).
_DIRECTION_HIDDEN = frozenset({"text", "text_sha256"})


def as_job_info(value: Any) -> JobInfo:
    if isinstance(value, JobInfo):
        return value
    if isinstance(value, BaseModel):
        return JobInfo.model_validate(value.model_dump())
    return JobInfo.model_validate(value)


def job_row(info: JobInfo, scrub: PathScrubber) -> dict[str, Any]:
    """Compact job record (params and progress bounded, error / reason text redacted). Extra fields
    of the explore engine's ``JobView`` (``reason``, ``rounds_completed``, a report) are included
    when present; the report's file path is not."""
    rounds = getattr(info, "rounds_completed", None)
    return prune(
        {
            "id": info.id,
            "kind": info.kind.value,
            "state": info.state.value,
            "reason": scrub.safe_text(getattr(info, "reason", None), 200),
            "created_at": iso(info.created_at),
            "updated_at": iso(info.updated_at),
            "params": to_json(info.params, scrub, max_str=200, max_items=20, depth=2, redact_strings=True),
            "progress": to_json(
                info.progress, scrub, max_str=300, max_items=20, depth=3, redact_strings=True
            ),
            "rounds_completed": rounds if isinstance(rounds, int) and rounds else None,
            "has_report": True if getattr(info, "report_path", None) else None,
            "error": scrub.safe_text(info.error, 400),
        }
    )


# --- direction -------------------------------------------------------------------------------------


def get_direction(ctx: ToolContext) -> dict[str, Any]:
    """The research direction (direction/direction.md, authored by the user) with its revision,
    clarification checklist, kind (coarse / detailed) and sub-directions when available."""
    services = services_of(ctx)
    scrub = PathScrubber.for_services(services)
    direction = optional(services, "direction")
    if direction is not None:
        view = direction.get()
        raw_text = view.get("text") if isinstance(view, Mapping) else getattr(view, "text", None)
        text = str(raw_text or "")
        data = to_json(view, scrub, max_str=600, max_items=20, depth=4)
        extra = (
            prune({k: v for k, v in data.items() if k not in _DIRECTION_HIDDEN})
            if isinstance(data, dict)
            else {}
        )
        out: dict[str, Any] = {"text": clip(scrub.text(text), DIRECTION_CHARS), **extra, "source": "service"}
    else:
        workspace = require(services, "workspace")
        path = workspace.paths.direction_md
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        out = {"text": clip(scrub.text(text), DIRECTION_CHARS), "source": "file"}
    out["empty"] = not text.strip()
    out["truncated"] = len(text) > DIRECTION_CHARS
    return out


# --- jobs --------------------------------------------------------------------------------------------


def _created(info: JobInfo) -> float:
    return info.created_at.timestamp() if info.created_at is not None else 0.0


def list_jobs(
    ctx: ToolContext,
    state: JobState | None = None,
    limit: Annotated[int, Field(ge=1, le=MAX_LIST)] = 10,
) -> dict[str, Any]:
    """Exploration, verification and scan jobs, newest first, with their state and progress.

    Args:
        state: Only jobs in this state.
        limit: Maximum number of jobs to return.
    """
    services = services_of(ctx)
    jobs = require(services, "jobs")
    scrub = PathScrubber.for_services(services)
    infos = [as_job_info(j) for j in (jobs.list(state=state) if state is not None else jobs.list())]
    infos.sort(key=lambda j: (_created(j), j.id), reverse=True)
    limit = max(1, min(limit, MAX_LIST))
    return {
        "items": [job_row(j, scrub) for j in infos[:limit]],
        "total": len(infos),
        "active": [j.id for j in infos if j.state in ACTIVE_JOB_STATES],
    }


def _active(jobs: Any, kind: JobKind) -> list[JobInfo]:
    running = getattr(jobs, "running", None)
    found = running(kind=kind) if callable(running) else jobs.list(kind=kind)
    infos = [as_job_info(j) for j in found]
    return [j for j in infos if j.kind is kind and j.state in ACTIVE_JOB_STATES]


def _job_id(started: Any) -> str:
    if isinstance(started, str):
        return started
    if isinstance(started, Mapping):
        return str(started["id"])
    return str(started.id)


async def start_exploration(
    ctx: ToolContext,
    hours: Hours | None = None,
    budget: Budget | None = None,
    max_rounds: Rounds | None = None,
    depth: VerifyDepth | None = None,
    use_my_reasons: SkipJsonSchema[bool] = False,
) -> dict[str, Any]:
    """Start an autonomous exploration window that proposes, screens and verifies research points
    in rounds. Costs money and requires the user's approval. Omitted parameters use the project
    defaults (orange.toml [explore], [budget], [points]).

    Args:
        hours: Wall-clock length of the window in hours.
        budget: Spending limit of the window, in the project's display currency.
        max_rounds: Maximum number of exploration rounds (at most 50).
        depth: Verification depth: "quick", "standard" or "deep".
    """
    services = services_of(ctx)
    start = optional(services, "start_job")
    if start is None:
        raise CapabilityUnavailable(
            "starting jobs is not available in this session", details={"service": "start_job"}
        )
    workspace = require(services, "workspace")
    jobs = optional(services, "jobs")
    if jobs is not None:
        active = await asyncio.to_thread(_active, jobs, JobKind.EXPLORE)
        if active:
            return {
                "started": False,
                "reason": "already_running",
                "job_id": active[0].id,
                "state": active[0].state.value,
            }
    params: dict[str, Any] = prune(
        {
            "hours": hours,
            "budget": budget,
            "max_rounds": max_rounds,
            "depth": depth.value if depth is not None else None,
        }
    )
    # not in the schema the model sees: the approval card shows the user what the explorers would be told and
    # sends the answer with the approval. A call nobody approved passes nothing on.
    told = judgement_view(workspace) if use_my_reasons and ctx.approved_by_user else None
    my_reasons = told.passed_on.count if told is not None and told.enabled else 0
    if my_reasons:
        params["use_my_reasons"] = True
    if inspect.iscoroutinefunction(start) or inspect.iscoroutinefunction(getattr(start, "__call__", None)):  # noqa: B004
        started = await start(JobKind.EXPLORE.value, dict(params))
    else:
        started = await asyncio.to_thread(start, JobKind.EXPLORE.value, dict(params))
        if inspect.isawaitable(started):
            started = await started
    return {
        "started": True,
        "job_id": _job_id(started),
        "params": params,
        # my_reasons: about how many research points the explorers are told the user's opinion
        "effective": {**effective_exploration(params, workspace.config), "my_reasons": my_reasons},
    }
