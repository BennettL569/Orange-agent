"""Small value types shared by several domain modules (points, venues, questions, explore).

Keeping them here lets those modules be developed independently without importing each other.
Cross-module *event* contracts are documented at the bottom of this module.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel, Field


class Origin(StrEnum):
    AGENT = "agent"
    USER = "user"


class Dimension(StrEnum):
    """Scoring dimensions (plan §5.3). N,S,F,V,C are scored before verification, E after."""

    N = "N"  # novelty
    S = "S"  # significance
    F = "F"  # feasibility
    V = "V"  # verifiability
    C = "C"  # clarity
    E = "E"  # evidence strength (post-verification)


PRE_DIMENSIONS: tuple[Dimension, ...] = (Dimension.N, Dimension.S, Dimension.F, Dimension.V, Dimension.C)


class RigorItem(StrEnum):
    """R checklist (post-verification, pass/fail per item)."""

    PREREGISTERED_METRIC = "preregistered_metric"
    FAIR_BASELINE = "fair_baseline"
    NO_LEAKAGE = "no_leakage"
    SEALED_EVALUATOR = "sealed_evaluator"
    NO_POST_HOC_METRIC_SWAP = "no_post_hoc_metric_swap"


class EvidenceType(StrEnum):
    EXPERIMENT = "experiment"
    REASONING = "reasoning"


class VerifyDepth(StrEnum):
    QUICK = "quick"
    STANDARD = "standard"
    DEEP = "deep"


class WorkRef(BaseModel):
    """Reference to an existing published work. ``key`` is canonical and must come from a real
    literature lookup (never from model memory): ``doi:<doi>``, ``arxiv:<id>``, ``openalex:<W-id>`` or
    ``dblp:<key>``."""

    key: str
    title: str
    year: int | None = None
    venue: str | None = None
    url: str | None = None
    verified: bool = False
    # dimension-wise difference table: keys among problem / method / data / finding
    differences: dict[str, str] = Field(default_factory=dict)


class VerdictLevel(StrEnum):
    MEETS = "meets"  # 达标
    BORDERLINE = "borderline"  # 边缘
    BELOW = "below"  # 未达标
    OUT_OF_SCOPE = "out_of_scope"  # 不在范围


VERDICT_ORDER: dict[VerdictLevel, int] = {
    VerdictLevel.OUT_OF_SCOPE: 0,
    VerdictLevel.BELOW: 1,
    VerdictLevel.BORDERLINE: 2,
    VerdictLevel.MEETS: 3,
}


class Confidence(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class Priority(StrEnum):
    PRIMARY = "primary"
    SECONDARY = "secondary"
    FALLBACK = "fallback"


class VenueVerdict(BaseModel):
    """Result of assessing one research point against one target (plan §5.4). Never a probability."""

    target_id: str
    profile_version: str | None = None
    level: VerdictLevel
    gaps: list[str] = Field(default_factory=list)  # "what is still missing to reach this target"
    confidence: Confidence = Confidence.LOW
    disagreement: float = 0.0  # spread between judges (0 = unanimous)
    rationale: str = ""
    scope_match: float | None = None  # 0..1
    judges: list[str] = Field(default_factory=list)  # model refs used
    assessed_at: datetime | None = None
    rubric_version: str | None = None


class Conclusion(StrEnum):
    """One-line card conclusion (plan §5.3.1)."""

    RECOMMEND = "recommend"  # 推荐做
    DOABLE_WITH_GAPS = "doable_with_gaps"  # 可做但有明显短板
    NOT_RECOMMENDED = "not_recommended"  # 不建议做
    NOT_ASSESSED = "not_assessed"  # 尚未评估: no scores yet (a new user point)


# --------------------------------------------------------------------------------------------
# Cross-module event contracts
#
# question.created   subject=<Q-id>  data={"display_id": "Q0003", "blocking": bool,
#                    "point_id": "P0007" | None, "job_id": "J0001" | None, "category": str, ...}
# question.answered  subject=<Q-id>  data={"answer": str, "option_index": int | None, ...}
# question.cancelled subject=<Q-id>
#   -> the points slice keeps, per point, the set of open *blocking* question ids and derives the
#      ``needs_input`` flag from it (set on created, removed on answered/cancelled).
#
# budget.charged     subject=<job or point id or None>  data={"cost_usd": float | None, "point_id",
#                    "job_id", "stage", "role", "model", "prompt_ref", tokens...}
#   -> the points slice adds cost_usd to ``point.cost_usd`` when data.point_id is set.
#
# point.venue_assessed subject=<P-id> data={"verdicts": [VenueVerdict...]}
# --------------------------------------------------------------------------------------------
