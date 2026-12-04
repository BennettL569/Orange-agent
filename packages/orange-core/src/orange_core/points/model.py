"""Research-point card (plan §5.3) and list summary.

:class:`ResearchPoint` is the projected state of one point (built by the reducers in
:mod:`orange_core.points.events` from the event log); it is also what the API returns for the point
detail. :class:`PointSummary` is the compact row used by lists (plan §5.3.1 list columns).

Field groups:

* identity — ``id`` (display id ``P0007``), ``slug`` (ASCII, fixed at creation, :data:`SLUG_PATTERN`),
  ``origin``, ``direction_id``;
* card text (user-editable, :data:`EDITABLE_FIELDS`) — ``title``, ``problem``, ``hypothesis``
  (falsifiable), ``motivation``, ``closest_work``, ``claimed_delta``, ``method``, ``validation``,
  ``resources``, ``risks``;
* assessment — ``scores`` (0–5 per :class:`~orange_core.shared_types.Dimension`, each with evidence
  and judges), ``rigor`` (R checklist), ``rubric_version``, ``venue_fit``, ``evidence_type``,
  ``reasoning_reviews``, ``refuted_by``, ``ethics_block``, ``conclusion``;
* lifecycle — ``status``, ``stage``, ``flags``, ``history``, archive bookkeeping, ``pinned``,
  ``rounds_unselected``, ``revision`` (+1 per ``point.*`` event), ``created_at``/``updated_at``
  (event timestamps);
* accounting — ``cost_usd`` (sum of ``budget.charged`` events), ``provenance``, ``user_inputs``.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from orange_core.events.envelope import Actor
from orange_core.points.states import PointStatus, Stage
from orange_core.shared_types import (
    Conclusion,
    Dimension,
    EvidenceType,
    Origin,
    RigorItem,
    VenueVerdict,
    VerdictLevel,
    WorkRef,
)

__all__ = [
    "EDITABLE_FIELDS",
    "PATCHABLE_FIELDS",
    "SLUG_MAX",
    "SLUG_PATTERN",
    "SYSTEM_FIELDS",
    "CardConclusion",
    "DimensionScore",
    "JudgeScore",
    "PointFlag",
    "PointFlags",
    "PointSummary",
    "Provenance",
    "ReasoningReview",
    "ResearchPoint",
    "Resources",
    "ScoreReview",
    "Transition",
    "UserInputs",
    "ValidationKind",
    "ValidationPlan",
]


#: Longest slug (the ``<id>-<slug>`` directory name stays short).
SLUG_MAX = 40
#: Lower-case ASCII words joined by single dashes, or empty. A slug never contains ``/``, ``.`` or
#: ``..``, so ``points/<id>-<slug>`` always stays inside the workspace.
SLUG_PATTERN = r"^([a-z0-9]+(-[a-z0-9]+)*)?$"


class ValidationKind(StrEnum):
    """How the point is to be verified (suggested by the agent, changeable by the user)."""

    EXPERIMENT = "experiment"
    REASONING = "reasoning"
    UNDECIDED = "undecided"


class ValidationPlan(BaseModel):
    """Verification approach and minimal-verification-experiment (MVE) plan."""

    kind: ValidationKind = ValidationKind.UNDECIDED
    mve_plan: str = ""
    """What the MVE does (data subset, baseline, metric, seeds)."""
    success_threshold: str = ""
    """Pre-registered result that counts as success."""
    kill_criteria: str = ""
    """Result that stops the line of work (stop-loss rule)."""
    upgrade_experiment: str = ""
    """For reasoning verification: the minimal experiment needed to upgrade it to experiment-verified."""


class Resources(BaseModel):
    """Resources the point needs."""

    datasets: list[str] = Field(default_factory=list)
    compute: str = ""
    """Free-text compute estimate, e.g. ``"1 GPU-hour (A100) or 4 CPU-hours"``."""
    est_cost_cny: float | None = Field(default=None, ge=0)
    """Estimated total cost of the verification in CNY."""


class JudgeScore(BaseModel):
    """One judge's score for one dimension."""

    model: str
    """Exact model reference ``provider:model``."""
    family: str
    """Model family (e.g. ``openai``, ``anthropic``, ``deepseek``, ``qwen``); panels need ≥2 families."""
    value: float = Field(ge=0, le=5)
    rationale: str = ""
    prompt_ref: str | None = None
    """``prompt_id@version#hash`` of the (paraphrased) judge prompt."""


class ScoreReview(BaseModel):
    """The user's review of a dimension the judges disagreed on (plan §5.3 "needs human review").

    Recorded by ``point.score_reviewed``; the dimension's ``value`` becomes ``value`` here (the judges'
    mean when the user confirmed it). A later ``point.scored`` for the dimension replaces the whole
    score, review included: a new panel is a new judgement."""

    value: float = Field(ge=0, le=5)
    previous_value: float = Field(ge=0, le=5)
    """The judges' mean before the review."""
    note: str
    """Why the user decided so (the reviewer's evidence)."""
    actor: Actor
    ts: datetime


class DimensionScore(BaseModel):
    """Aggregated score of one dimension (see :func:`orange_core.points.scoring.aggregate_judges`)."""

    value: float = Field(ge=0, le=5)
    evidence: list[str] = Field(default_factory=list)
    """Evidence cited for the score (WorkRef keys, run ids, quotes)."""
    judges: list[JudgeScore] = Field(default_factory=list)
    disagreement: float = Field(default=0.0, ge=0)
    """max − min of the judges' values."""
    needs_human_review: bool = False
    """Disagreement above 1 point (plan §5.3); cleared once the user reviewed the score."""
    human_review: ScoreReview | None = None
    """The user's review of a disputed score (``None`` = not reviewed)."""


class ReasoningReview(BaseModel):
    """One model family's independent review of a reasoning verification (plan §5.3)."""

    model: str
    family: str
    passed: bool
    rationale: str = ""


class PointFlag(StrEnum):
    """Flags settable through ``point.flagged`` (``needs_input`` is derived, never set directly)."""

    PAUSED = "paused"
    FAILED = "failed"
    STALE = "stale"


class PointFlags(BaseModel):
    """Flags of plan §5.2. ``needs_input`` is derived from ``open_blocking_questions``."""

    open_blocking_questions: set[str] = Field(default_factory=set)
    """Ids of open *blocking* inbox questions about this point (maintained from ``question.*`` events)."""
    paused: bool = False
    """Paused by the user or because the budget ran out."""
    paused_reason: str | None = None
    """Why it is paused: ``budget`` (its point budget ran out) or the user's free text; ``None`` when
    not paused or no reason was given."""
    failed: bool = False
    """Failed after repeated retries."""
    stale: bool = False
    """Direction / targets changed, or a colliding new paper appeared."""
    stale_reasons: list[str] = Field(default_factory=list)
    """Reason codes (``points.stale_reason.<code>``) or free text."""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_input(self) -> bool:
        """True while a blocking question about the point is open."""
        return bool(self.open_blocking_questions)

    @field_serializer("open_blocking_questions")
    def _sorted(self, value: set[str]) -> list[str]:
        return sorted(value)


class CardConclusion(BaseModel):
    """The one-line card conclusion of plan §5.3.1: verdict + reason + suggested next step.

    ``reason_key`` / ``next_step_key`` are i18n keys (``points.reason.*`` / ``points.next_step.*``)
    formatted with ``args``; ``note`` is optional free text from an agent.
    """

    value: Conclusion
    reason_key: str
    next_step_key: str
    args: dict[str, str | int | float] = Field(default_factory=dict)
    note: str | None = None


class Provenance(BaseModel):
    """Where the card came from (plan §5.3, §5.20)."""

    models: list[str] = Field(default_factory=list)
    """Exact model references used (``provider:model``)."""
    prompts: list[str] = Field(default_factory=list)
    """Prompt references ``prompt_id@version#hash``."""
    search_queries: list[str] = Field(default_factory=list)
    """Literature queries issued while generating / checking the point."""
    traces: list[str] = Field(default_factory=list)
    """Runtime trace ids."""


class UserInputs(BaseModel):
    """What the user supplied when adding the point (plan §5.2.1)."""

    idea: str = ""
    hypothesis: str | None = None
    method: str | None = None
    dataset: str | None = None
    papers: list[str] = Field(default_factory=list)
    """DOIs / arXiv ids / PDF paths given with the point."""
    venue: str | None = None
    """Target venue / tier id given with the point."""


class Transition(BaseModel):
    """One history entry: from → to, by which action, who, why, when (plan §5.2)."""

    model_config = ConfigDict(serialize_by_alias=True, validate_by_name=True, validate_by_alias=True)

    from_: PointStatus | None = Field(default=None, alias="from")
    to: PointStatus
    action: str
    """An :class:`~orange_core.points.states.Action` value, or ``create``."""
    actor: Actor
    reason: str | None = None
    ts: datetime
    stage: Stage | None = None
    """Stage after the transition (only for stage changes)."""
    seq: int | None = None
    """Event ``seq`` that recorded the transition."""


#: Fields the user may edit (``PointService.edit`` / ``orange point sync``).
EDITABLE_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "problem",
        "hypothesis",
        "motivation",
        "closest_work",
        "claimed_delta",
        "method",
        "validation",
        "resources",
        "risks",
        "direction_id",
    }
)
#: Additional fields agents / the system may patch (``PointService.update_fields``). ``slug`` is not
#: patchable: it names the view directory and is fixed at creation.
SYSTEM_FIELDS: frozenset[str] = frozenset(
    {
        "refuted_by",
        "ethics_block",
        "provenance",
        "evidence_type",
        "reasoning_reviews",
        "rigor",
        "user_inputs",
    }
)
#: Everything ``point.updated`` may change.
PATCHABLE_FIELDS: frozenset[str] = EDITABLE_FIELDS | SYSTEM_FIELDS


class ResearchPoint(BaseModel):
    """A research point card (plan §5.3). See the module docstring for the field groups."""

    id: str
    """Display id, e.g. ``P0007``."""
    slug: str = Field(default="", max_length=SLUG_MAX, pattern=SLUG_PATTERN)
    """ASCII slug of the title at creation (directory name ``points/<id>-<slug>``); may be empty."""
    origin: Origin
    direction_id: str | None = None
    title: str
    problem: str = ""
    hypothesis: str = ""
    """Falsifiable hypothesis."""
    motivation: str = ""
    closest_work: list[WorkRef] = Field(default_factory=list)
    """Closest existing work: verified identifiers only, with a per-dimension difference table."""
    claimed_delta: str = ""
    method: str = ""
    validation: ValidationPlan = Field(default_factory=ValidationPlan)
    resources: Resources = Field(default_factory=Resources)
    risks: list[str] = Field(default_factory=list)

    scores: dict[Dimension, DimensionScore] = Field(default_factory=dict)
    rigor: dict[RigorItem, bool | None] = Field(default_factory=dict)
    """R checklist: True = pass, False = fail, None = not assessed."""
    rubric_version: str | None = None
    """Rubric the scores were given under; scores of another version are *legacy* (not ranked)."""
    venue_fit: list[VenueVerdict] = Field(default_factory=list)
    primary_venue: str | None = None
    """Primary target confirmed when the point was selected."""
    evidence_type: EvidenceType | None = None
    reasoning_reviews: list[ReasoningReview] = Field(default_factory=list)
    refuted_by: WorkRef | None = None
    """A specific paper that refutes the novelty claim (N = 0)."""
    ethics_block: str | None = None
    """Reason of an ethics block; ``None`` = no block."""
    conclusion: CardConclusion | None = None

    status: PointStatus
    stage: Stage | None = None
    flags: PointFlags = Field(default_factory=PointFlags)
    provenance: Provenance = Field(default_factory=Provenance)
    cost_usd: float = 0.0
    pinned: bool = False
    user_inputs: UserInputs | None = None
    negative_memory: bool = False
    """Archived as negative memory (used for de-duplication by the explorer, hidden from lists)."""
    archive_reason: str | None = None
    archived_from: PointStatus | None = None
    rounds_unselected: int = Field(default=0, ge=0)
    literature_checked_at: datetime | None = None
    """When an exploration last looked for new colliding literature (``point.literature_checked``)."""
    history: list[Transition] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    revision: int = 0

    # --- convenience ----------------------------------------------------------------------------
    @property
    def needs_input(self) -> bool:
        return self.flags.needs_input

    @property
    def is_archived(self) -> bool:
        return self.status is PointStatus.ARCHIVED

    def score_value(self, dimension: Dimension | str) -> float | None:
        """The aggregated value of ``dimension`` or ``None`` if not scored."""
        score = self.scores.get(Dimension(dimension))
        return None if score is None else score.value

    def verdict_for(self, target_id: str) -> VenueVerdict | None:
        for verdict in self.venue_fit:
            if verdict.target_id == target_id:
                return verdict
        return None

    def views_dirname(self) -> str:
        """``<id>-<slug>`` (or just the id when the slug is empty)."""
        return f"{self.id}-{self.slug}" if self.slug else self.id

    def as_json(self) -> dict[str, Any]:
        """JSON-compatible dump (aliases, sorted sets)."""
        return self.model_dump(mode="json")


class PointSummary(BaseModel):
    """List row (plan §5.3.1: ID, title, origin, status, conclusion, primary-target score, highest
    target reached, cost) plus the flags the board needs."""

    id: str
    slug: str
    title: str
    origin: Origin
    status: PointStatus
    stage: Stage | None = None
    evidence_type: EvidenceType | None = None
    conclusion: Conclusion | None = None
    primary_target: str | None = None
    primary_score: float | None = None
    """Composite 0–100 for the primary target (``None`` when unscored or legacy)."""
    passes_gates: bool = False
    """The hard gates of plan §5.3 pass on the current scores (N ≥ 2 and F ≥ 2 scored, novelty not
    refuted, no ethics block) and the point was not rejected / below the bar. Lists rank points
    that pass above points that do not (§5.3.1 "hard gates + weighted score + pinned")."""
    legacy_scores: bool = False
    best_target: str | None = None
    """Highest target reached (best verdict level, then target priority order)."""
    best_level: VerdictLevel | None = None
    cost_usd: float = 0.0
    pinned: bool = False
    needs_input: bool = False
    paused: bool = False
    failed: bool = False
    stale: bool = False
    negative_memory: bool = False
    revision: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
