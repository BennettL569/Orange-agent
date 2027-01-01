"""Small value types shared by several domain modules (points, venues, questions, explore).

Keeping them here lets those modules be developed independently without importing each other.
Cross-module *event* contracts are documented at the bottom of this module.
"""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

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


PageCount = Literal["main_text", "with_references", "all"]
"""What a page limit counts: the main text, the main text with its references, or every page."""


class WorkRef(BaseModel):
    """Reference to an existing published work. ``key`` is canonical and must come from a real
    literature lookup (never from model memory): ``doi:<doi>``, ``arxiv:<id>``, ``openalex:<W-id>``,
    ``dblp:<key>``, ``pmid:<PubMed id>`` or ``openreview:<forum id>``."""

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


class VerdictNote(BaseModel):
    """A non-blocking finding of the format / policy check kept with a verdict (plan §5.4 item 2.4),
    e.g. ``ai_policy_stale``, ``profile_stale``, ``ai_disclosure_required``, ``venue_warning``.
    ``message`` is in the assessment's language; ``params`` let a client word it in another one
    (``venues.feasibility.<code>``)."""

    code: str
    severity: Literal["blocking", "warning", "info"] = "info"
    message: str = ""
    params: dict[str, Any] = Field(default_factory=dict)


class VerdictCriterion(BaseModel):
    """One judge's 0–5 rating against one review criterion of the target."""

    criterion_id: str
    score: int
    comment: str = ""


class VerdictJudge(BaseModel):
    """One simulated reviewer of a venue assessment: model, reworded stance, prompt version, its level
    and reasons (or the error that made it drop out)."""

    model: str
    stance: int = 0
    prompt_ref: str | None = None
    level: VerdictLevel | None = None
    rationale: str = ""
    strengths: list[str] = Field(default_factory=list)
    weaknesses: list[str] = Field(default_factory=list)
    missing: list[str] = Field(default_factory=list)
    criteria: list[VerdictCriterion] = Field(default_factory=list)
    error: str | None = None
    trace_id: str | None = None


class VerdictScope(BaseModel):
    """The scope check of a venue assessment (``fit`` is an ordinal 0–5 rating, not a probability)."""

    fit: int
    verdict: str
    matched_topics: list[str] = Field(default_factory=list)
    concerns: list[str] = Field(default_factory=list)
    rationale: str = ""
    similarity: float | None = None  # embedding similarity given to the judge, if any
    similarity_works: int | None = None
    """How many of the venue's papers the similarity was computed against (plan §5.4 item 2.1)."""
    similarity_model: str | None = None
    """The embedding model's id."""
    similarity_window: str | None = None
    """``2023-12-04..2026-12-04`` (recent works published in that window) or ``exemplars``."""


class VerdictGap(BaseModel):
    """A deterministic threshold gap (``major`` caps the level at below, ``minor`` at borderline)."""

    code: str
    dimension: str | None = None
    required: float | None = None
    actual: float | None = None
    severity: Literal["minor", "major"] = "minor"


class VerdictRank(BaseModel):
    """A rank of the target shown to the judges: from the profile or from a list the user imported."""

    system: str
    tier: str
    edition: str | None = None
    source: str | None = None
    origin: Literal["profile", "import"] = "profile"


class JudgmentRecord(BaseModel):
    """How a verdict was reached (plan §5.4 item 3 "判断记录", §5.3 provenance): the scope check, every
    judge, the deterministic caps and threshold gaps, the prompt versions, and the ranks and evaluation
    basis the judges saw. Texts are clipped so events stay small; nothing here is a probability."""

    scope: VerdictScope | None = None
    judges: list[VerdictJudge] = Field(default_factory=list)
    caps: list[str] = Field(default_factory=list)  # threshold_major | threshold_minor | feasibility_blocking | partial_scope
    threshold_gaps: list[VerdictGap] = Field(default_factory=list)
    composite: float | None = None  # 0–100 weighted composite of the point's scores for this target
    prompt_refs: list[str] = Field(default_factory=list)
    review_skipped: bool = False  # out of scope: no simulated review
    ranks: list[VerdictRank] = Field(default_factory=list)
    systems: list[str] = Field(default_factory=list)  # the project's evaluation basis ([venues] systems)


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
    stale_fields: list[str] = Field(default_factory=list)
    """Profile fields whose data had expired when the verdict was made (§5.21: "data may be outdated")."""
    low_confidence_only: bool = False
    """The target can never be calibrated (non-CS or Chinese-language venue, §5.4 item 5): show the
    verdict as a low-confidence estimate."""
    notes: list[VerdictNote] = Field(default_factory=list)
    """Non-blocking format / policy findings (blocking ones are already in ``gaps``)."""
    record: JudgmentRecord | None = None
    """The judgment record (None for verdicts made before it was kept)."""
    profile_layer: Literal["builtin", "user", "workspace"] | None = None
    """Which layer the profile came from (None: verdict made before it was kept)."""
    profile_digest: str | None = None
    """Content digest of an own profile (None for built-in ones)."""
    profile_name: str | None = None
    """The profile's name, so the verdict stays readable when the profile is deleted."""
    unconfirmed_fields: list[str] = Field(default_factory=list)
    """Fields of an own profile that no source confirmed when the verdict was made."""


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
