"""Research points (plan §5.2, §5.2.1, §5.3, §5.3.1).

* :mod:`~orange_core.points.states` — status / stage / action enums and the pure transition function
* :mod:`~orange_core.points.model` — the card (:class:`ResearchPoint`) and list rows (:class:`PointSummary`)
* :mod:`~orange_core.points.scoring` — rubric anchors, judge aggregation, composite, gates, conclusions
* :mod:`~orange_core.points.events` — the ``points`` projection slice (reducers, entity rows)
* :mod:`~orange_core.points.service` — :class:`PointService`, the only writer of ``point.*`` events
* :mod:`~orange_core.points.views` — generated Markdown views and ``orange point sync``
* :mod:`~orange_core.points.drafting` — confirming a card draft (:func:`confirm_draft`)
"""

from __future__ import annotations

from orange_core.points import events as _events  # noqa: F401  (registers the "points" slice)
from orange_core.points.events import PointsState
from orange_core.points.model import (
    EDITABLE_FIELDS,
    CardConclusion,
    DefectCheck,
    DimensionScore,
    DraftInfo,
    ImportOrigin,
    JudgeScore,
    PointFlag,
    PointFlags,
    PointRevision,
    PointSummary,
    Provenance,
    ReasoningCheck,
    ReasoningReview,
    ReferencePdf,
    ReferenceResolution,
    ResearchPoint,
    Resources,
    ReviewCounterexample,
    ReviewDefect,
    RevisionChange,
    ScoreReview,
    Transition,
    UserInputs,
    ValidationKind,
    ValidationPlan,
    earlier_review_rule,
    open_fixes,
    revision_pending,
    revision_unchecked,
)
from orange_core.points.scoring import RUBRIC_VERSION
from orange_core.points.service import (
    FieldNotEditable,
    FixRefused,
    InvalidFlag,
    InvalidScore,
    NegativeMemoryItem,
    PointDraft,
    PointNotFound,
    PointReviseRefused,
    PointService,
    PurgeNotConfirmed,
    ScoreReviewRefused,
    UnverifiedReference,
    UpgradeExperimentMissing,
    revise_refusal_reason,
)
from orange_core.points.states import (
    Action,
    InvalidTransition,
    PointStatus,
    Stage,
    allowed_actions,
    next_status,
    plan_transition,
)

__all__ = [
    "EDITABLE_FIELDS",
    "RUBRIC_VERSION",
    "Action",
    "CardConclusion",
    "DefectCheck",
    "DimensionScore",
    "DraftInfo",
    "FieldNotEditable",
    "FixRefused",
    "ImportOrigin",
    "InvalidFlag",
    "InvalidScore",
    "InvalidTransition",
    "JudgeScore",
    "NegativeMemoryItem",
    "PointDraft",
    "PointFlag",
    "PointFlags",
    "PointNotFound",
    "PointReviseRefused",
    "PointRevision",
    "PointService",
    "PointStatus",
    "PointSummary",
    "PointsState",
    "Provenance",
    "PurgeNotConfirmed",
    "ReasoningCheck",
    "ReasoningReview",
    "ReferencePdf",
    "ReferenceResolution",
    "ResearchPoint",
    "Resources",
    "ReviewCounterexample",
    "ReviewDefect",
    "RevisionChange",
    "ScoreReview",
    "ScoreReviewRefused",
    "Stage",
    "Transition",
    "UnverifiedReference",
    "UpgradeExperimentMissing",
    "UserInputs",
    "ValidationKind",
    "ValidationPlan",
    "allowed_actions",
    "earlier_review_rule",
    "next_status",
    "open_fixes",
    "plan_transition",
    "revise_refusal_reason",
    "revision_pending",
    "revision_unchecked",
]
