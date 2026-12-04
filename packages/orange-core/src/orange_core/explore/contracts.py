"""Public contract of the exploration engine (consumed by orange-server's durable jobs).

orange-server wraps each pipeline in a DBOS workflow and passes a DBOS-backed JobContext; tests and
in-process runs pass orange_core.jobs.InMemoryJobContext. Pipelines are deterministic around
``ctx.step`` (docs/dev/ARCHITECTURE.md §6, docs/dev/EXPLORE-PIPELINE.md §6).

Implementations live in sibling modules; this file only fixes names and shapes:

    from orange_core.explore.services import ExploreServices, build_services
    from orange_core.explore.pipelines import explore_pipeline, verify_pipeline, scan_pipeline, analyze_direction_pipeline
    from orange_core.explore.jobs import JobService          # job.* slice: create / state / progress / control
    from orange_core.explore.direction import DirectionService  # direction.* slice + direction/ files

Signatures (all pipelines are ``async`` and return a JSON-safe result model):

    build_services(workspace, *, runtime: AgentRuntime, app_config: AppConfig,
                   secrets: SecretStore, http: LiteratureHttp | None = None,
                   kb: KnowledgeBase | None = None) -> ExploreServices
    explore_pipeline(ctx: JobContext, services: ExploreServices, params: ExploreParams) -> ExploreResult
    verify_pipeline(ctx: JobContext, services: ExploreServices, params: VerifyParams) -> VerifyResult
    rescore_pipeline(ctx: JobContext, services: ExploreServices, params: RescoreParams) -> RescoreResult
    assess_pipeline(ctx: JobContext, services: ExploreServices, params: AssessParams) -> AssessResult
    scan_pipeline(ctx: JobContext, services: ExploreServices, params: ScanParams) -> ScanResult
    analyze_direction_pipeline(ctx: JobContext, services: ExploreServices, params: AnalyzeParams) -> AnalyzeResult

    JobService(workspace):
        create(kind: JobKind, params: dict, *, actor, idem=None) -> JobInfo        # display id 'J0001'
        get(job_id) -> JobInfo ; list(kind=None, state=None) -> list[JobInfo]
        set_state(job_id, state: JobState, *, reason=None, error=None, actor, idem=None) -> JobInfo
        progress(job_id, progress: dict, *, idem=None) -> None                      # job.progress event
        request_control(job_id, control: Control, *, actor) -> JobInfo             # job.control_requested
        control_of(job_id) -> Control
        running(kind=None) -> list[JobInfo]
        attach_workflow(job_id, workflow_id) -> None                                # DBOS workflow id

    DirectionService(workspace):
        get() -> DirectionView        # text, revision, checklist, kind coarse|detailed|None, subdirections
        set_text(text, *, expected_revision, actor) -> DirectionView
        select_subdirections(ids: list[str], *, expected_revision, actor) -> DirectionView
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from orange_core.models.routing import TASK_MODELS_DESCRIPTION, TaskModelsParam
from orange_core.shared_types import VerifyDepth


class ExploreParams(BaseModel):
    job_id: str
    hours: float | None = None  # None -> [explore].max_hours
    budget: float | None = None  # display currency; None -> [budget].explore_window
    max_rounds: int | None = None  # None -> [explore].max_rounds (hard cap 50)
    depth: VerifyDepth | None = None  # None -> [points].verify_depth
    top_k: int | None = None
    gpu_hours: float | None = None
    prevent_sleep: bool = False
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)


class VerifyParams(BaseModel):
    job_id: str
    point_ids: list[str]
    depth: VerifyDepth | None = None
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)


class RescoreParams(BaseModel):
    """Re-score points whose scores use an older rubric (plan §5.20): literature lookup, novelty
    screen and judge panel again, nothing else (no reasoning verification, no venue assessment, no
    status change). ``budget`` (display currency) caps the job; ``None`` → no job cap."""

    job_id: str
    point_ids: list[str]
    budget: float | None = None


class AssessParams(BaseModel):
    """Venue assessment of points (plan D11a option C, §5.4 items 2–3): every judge of the panel plus the
    ``venue_assessor`` models assess each point against ``targets`` (``None`` → the point's primary venue,
    its own venue, then the configured targets). Records verdicts only: no status, save-rule or ``stale``
    change. ``trigger`` ``selected``: the fine assessment started after the point was selected.
    ``budget`` (display currency) caps the job; ``None`` → no job cap."""

    job_id: str
    point_ids: list[str]
    targets: list[str] | None = None
    budget: float | None = None
    trigger: Literal["user", "selected"] = "user"
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)


class ScanParams(BaseModel):
    job_id: str
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)


class AnalyzeParams(BaseModel):
    job_id: str
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)


class PipelineResult(BaseModel):
    job_id: str
    outcome: str  # done | blocked | paused | cancelled | failed
    reason: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)


class ExploreResult(PipelineResult):
    rounds: int = 0
    points_added: list[str] = Field(default_factory=list)
    points_verified: list[str] = Field(default_factory=list)
    report_path: str | None = None


class VerifyResult(PipelineResult):
    outcomes: dict[str, str] = Field(default_factory=dict)  # point id -> outcome


class RescoreResult(PipelineResult):
    outcomes: dict[str, str] = Field(default_factory=dict)  # point id -> rescored | skipped | error | ...


class AssessResult(PipelineResult):
    outcomes: dict[str, dict[str, str]] = Field(default_factory=dict)
    """Point id → target id → verdict level, ``failed:<code>``, ``skipped:<reason>`` or ``budget``."""


class ScanResult(PipelineResult):
    subdirections: list[dict[str, Any]] = Field(default_factory=list)
    question_id: str | None = None


class AnalyzeResult(PipelineResult):
    kind: str | None = None  # coarse | detailed
    missing: list[str] = Field(default_factory=list)
    question_ids: list[str] = Field(default_factory=list)
