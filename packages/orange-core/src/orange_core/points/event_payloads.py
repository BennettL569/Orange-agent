"""Payload models of the ``point.*`` events (ARCHITECTURE.md §4).

Registered when :mod:`orange_core.points.events` is imported. Every ``point.*`` event except
``point.purged`` and ``point.rating_skipped`` may carry the card ``conclusion`` after the change
(``PointService._commit``); the reducers also accept ``null``. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload
from orange_core.points.model import (
    CardConclusion,
    DimensionScore,
    DraftInfo,
    ExperimentEvidenceData,
    PointRevision,
    Provenance,
    RatedIdea,
    RatedView,
    RatingAnswer,
    ReasoningCheck,
    ReasoningReview,
    Resources,
    UserInputs,
    ValidationPlan,
)
from orange_core.points.states import PointStatus, Stage
from orange_core.shared_types import Dimension, EvidenceType, Origin, RigorItem, VenueVerdict, WorkRef

__all__ = [
    "PointAgedData",
    "PointArchivedData",
    "PointCardData",
    "PointConcludedData",
    "PointCreatedData",
    "PointEvidenceRecordedData",
    "PointFixMarkedData",
    "PointFlaggedData",
    "PointLiteratureCheckedData",
    "PointNoteWithheldData",
    "PointPinnedData",
    "PointPurgedData",
    "PointRatedData",
    "PointRatingSkippedData",
    "PointRestoredData",
    "PointScoreReviewedData",
    "PointScoredData",
    "PointTransitionedData",
    "PointUnpinnedData",
    "PointUpdatedData",
    "PointVenueAssessedData",
]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class PointCardData(BaseModel):
    """The research-point card of ``point.created`` (``ResearchPoint`` minus id / history / timestamps /
    revision / conclusion / flags / cost_usd, which the reducer assigns)."""

    model_config = _CONFIG

    slug: str = ""
    origin: Origin
    direction_id: str | None = None
    title: str
    problem: str = ""
    hypothesis: str = ""
    motivation: str = ""
    closest_work: list[WorkRef] = Field(default_factory=list)
    claimed_delta: str = ""
    method: str = ""
    validation: ValidationPlan = Field(default_factory=ValidationPlan)
    resources: Resources = Field(default_factory=Resources)
    risks: list[str] = Field(default_factory=list)
    scores: dict[Dimension, DimensionScore] = Field(default_factory=dict)
    rigor: dict[RigorItem, bool | None] = Field(default_factory=dict)
    rubric_version: str | None = None
    venue_fit: list[VenueVerdict] = Field(default_factory=list)
    primary_venue: str | None = None
    evidence_type: EvidenceType | None = None
    reasoning_check: ReasoningCheck | None = None
    reasoning_reviews: list[ReasoningReview] = Field(default_factory=list)
    revisions: list[PointRevision] = Field(default_factory=list)
    refuted_by: WorkRef | None = None
    ethics_block: str | None = None
    status: PointStatus
    stage: Stage | None = None
    provenance: Provenance = Field(default_factory=Provenance)
    pinned: bool = False
    draft: DraftInfo | None = None
    user_inputs: UserInputs | None = None
    negative_memory: bool = False
    archive_reason: str | None = None
    archived_from: PointStatus | None = None
    rounds_unselected: int = 0
    literature_checked_at: datetime | None = None


class _PointEventData(BaseModel):
    """Base of the ``point.*`` payloads: any of them may carry the conclusion after the change."""

    model_config = _CONFIG

    conclusion: CardConclusion | None = None
    """Card conclusion after the change (``null`` clears it); attached by ``PointService._commit``."""


class PointCreatedData(_PointEventData):
    """``data`` of ``point.created``."""

    display_id: str
    """Point id (``P0007``)."""
    point: PointCardData
    """The card fields."""


class PointUpdatedData(_PointEventData):
    """``data`` of ``point.updated``."""

    patch: dict[str, object]
    """Changed fields (keys in ``PATCHABLE_FIELDS``), JSON values."""


class PointTransitionedData(_PointEventData):
    """``data`` of ``point.transitioned``."""

    action: str
    """The transition action (``confirm``, ``select``, ``finish_verify``, …)."""
    from_: PointStatus = Field(alias="from")
    """Status before the transition."""
    to: PointStatus
    """Status after the transition."""
    reason: str | None = None
    stage: Stage | None = None
    """Present = set the work stage (``null`` clears it)."""
    primary_venue: str | None = None
    """Chosen primary venue (``select``)."""
    evidence_type: EvidenceType | None = None
    """Evidence kind settled by ``finish_verify``."""


class PointScoredData(_PointEventData):
    """``data`` of ``point.scored``."""

    scores: dict[Dimension, DimensionScore]
    """Aggregated judge scores per dimension."""
    rubric_version: str
    """Rubric the scores were produced under."""
    rigor: dict[RigorItem, bool | None] = Field(default_factory=dict)
    """Rigor checklist results."""


class PointVenueAssessedData(_PointEventData):
    """``data`` of ``point.venue_assessed``."""

    verdicts: list[VenueVerdict]
    """Venue verdicts, merged by target (latest wins)."""


class PointVerdictsOutdatedData(_PointEventData):
    """``data`` of ``point.verdicts_outdated``."""

    targets: list[str]
    """Targets whose stored verdict no longer matches its target."""
    reason: str = "profile_changed"


class PointFlaggedData(_PointEventData):
    """``data`` of ``point.flagged``."""

    flag: str
    """``paused`` / ``failed`` / ``stale``."""
    value: bool
    """Set or clear the flag."""
    reason: str | None = None


class PointPinnedData(_PointEventData):
    """``data`` of ``point.pinned`` (empty apart from an optional conclusion)."""


class PointUnpinnedData(_PointEventData):
    """``data`` of ``point.unpinned`` (empty apart from an optional conclusion)."""


class PointArchivedData(_PointEventData):
    """``data`` of ``point.archived``."""

    action: str
    """``archive`` or ``age_out``."""
    from_: PointStatus = Field(alias="from")
    """Status before archiving; ``archived``: the user changed the reason or the block of an archived point."""
    negative_memory: bool = False
    """Record the point as a negative lesson (older logs omitted it; the reducer defaults to False)."""
    reason: str | None = None
    rounds_unselected: int | None = None
    """Rounds unselected when aged out."""


class PointRestoredData(_PointEventData):
    """``data`` of ``point.restored``."""

    from_: PointStatus = Field(alias="from")
    to: PointStatus
    reason: str | None = None


class PointPurgedData(BaseModel):
    """``data`` of ``point.purged`` (removes the point; older logs wrote ``{}``)."""

    model_config = _CONFIG

    from_: PointStatus | None = Field(default=None, alias="from")
    """Status before purging (always ``archived``)."""


class PointConcludedData(BaseModel):
    """``data`` of ``point.concluded``."""

    model_config = _CONFIG

    conclusion: CardConclusion | None
    """The card conclusion (``null`` clears it)."""


class PointAgedData(_PointEventData):
    """``data`` of ``point.aged``."""

    rounds_unselected: int
    """Rounds the candidate went unselected."""


class PointFixMarkedData(_PointEventData):
    """Action on one to-do item (point.fix_marked)."""

    defect_id: str
    done: bool


class PointScoreReviewedData(_PointEventData):
    """``data`` of ``point.score_reviewed``."""

    dimension: Dimension
    value: float
    """The settled value (the judges' mean when the user confirmed it)."""
    previous_value: float
    """The judges' mean before the review."""
    note: str
    """Why the user decided so."""


class PointEvidenceRecordedData(_PointEventData):
    """``data`` of ``point.evidence_recorded``."""

    evidence: ExperimentEvidenceData
    """The recorded evidence; ``recorded_*`` and ``void_runs`` are filled by the reducer from the
    event, never taken from the data."""


class PointLiteratureCheckedData(_PointEventData):
    """``data`` of ``point.literature_checked``."""

    new_keys: list[str]
    """Work keys newly found."""
    collided: bool
    """Whether new colliding literature was found."""
    work: str | None = None
    """A colliding work key."""


class PointNoteWithheldData(_PointEventData):
    """``data`` of ``point.note_withheld``."""

    withheld: bool
    """``true``: what was written about the point until now is not passed on to the explorers."""


class PointRatedData(_PointEventData):
    """``data`` of ``point.rated`` (the user's answer to "Is this worth a week of your work?")."""

    answer: RatingAnswer
    reason: str | None = None
    """Why (one sentence, at most 300 characters)."""
    known_work: str | None = None
    """Work that has done it already, as the user named it (at most 200 characters; never looked up)."""
    not_blind: Literal["seen", "picked"] | None = None
    """``null``: answered on the blind card; ``seen``: there, but the user had seen Orange's view before;
    ``picked``: anywhere else."""
    idea: RatedIdea
    """The text that was rated."""
    orange: RatedView
    """Orange's view at that moment."""


class PointRatingSkippedData(BaseModel):
    """``data`` of ``point.rating_skipped`` (empty: the point is not offered for blind rating again)."""

    model_config = _CONFIG


def register_payloads() -> None:
    from orange_core.points import events as ev

    register_payload(ev.CREATED, PointCreatedData)
    register_payload(ev.UPDATED, PointUpdatedData)
    register_payload(ev.TRANSITIONED, PointTransitionedData)
    register_payload(ev.SCORED, PointScoredData)
    register_payload(ev.VENUE_ASSESSED, PointVenueAssessedData)
    register_payload(ev.VERDICTS_OUTDATED, PointVerdictsOutdatedData)
    register_payload(ev.FLAGGED, PointFlaggedData)
    register_payload(ev.PINNED, PointPinnedData)
    register_payload(ev.UNPINNED, PointUnpinnedData)
    register_payload(ev.ARCHIVED, PointArchivedData)
    register_payload(ev.RESTORED, PointRestoredData)
    register_payload(ev.PURGED, PointPurgedData)
    register_payload(ev.CONCLUDED, PointConcludedData)
    register_payload(ev.AGED, PointAgedData)
    register_payload(ev.FIX_MARKED, PointFixMarkedData)
    register_payload(ev.SCORE_REVIEWED, PointScoreReviewedData)
    register_payload(ev.EVIDENCE_RECORDED, PointEvidenceRecordedData)
    register_payload(ev.LITERATURE_CHECKED, PointLiteratureCheckedData)
    register_payload(ev.NOTE_WITHHELD, PointNoteWithheldData)
    register_payload(ev.RATED, PointRatedData)
    register_payload(ev.RATING_SKIPPED, PointRatingSkippedData)
