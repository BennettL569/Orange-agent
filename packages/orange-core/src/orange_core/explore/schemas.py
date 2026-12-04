"""Structured outputs of every LLM step of the exploration engine (``AgentCall.output_type``).

Limits are tight on purpose: an explorer card stays well under ~2k tokens (plan §5.5), lists are
short, and every enum is closed. Work keys are plain strings here; the pipelines keep only keys that
belong to the works retrieved for that step (anything else is discarded as a possible hallucination).
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from orange_core.runtime_api import SourcedAssumption

__all__ = [
    "MAX_CARDS_PER_EXPLORER",
    "MAX_CARD_ASSUMPTIONS",
    "ChecklistItemOut",
    "ClosestWorkOut",
    "CompletedCard",
    "DimensionJudgement",
    "DirectionAnalysis",
    "ExplorerCard",
    "ExplorerCards",
    "JudgeScores",
    "LiteratureLink",
    "NoveltyScreen",
    "ReasoningVerdict",
    "ScanSynthesis",
    "SearchTerms",
    "SubDirectionOut",
    "WorkDifferences",
]

#: Upper bound of ``ExplorerCards.cards``; ``[explore].cards_per_explorer`` is clamped to it.
MAX_CARDS_PER_EXPLORER = 5

ChecklistItemName = Literal["domain", "problem", "method", "data", "metric", "compute"]
Level = Literal["low", "medium", "high"]


class _Out(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


def _short_list(values: list[str], max_len: int) -> list[str]:
    out = []
    for v in values:
        v = " ".join(str(v).split())
        if v:
            out.append(v[:max_len])
    return out


# --------------------------------------------------------------------------------------------
# direction clarifier
# --------------------------------------------------------------------------------------------


class ChecklistItemOut(_Out):
    item: ChecklistItemName
    present: bool = Field(description="True only if the direction text states this item explicitly.")
    value: str | None = Field(default=None, max_length=300, description="What the text says about the item.")
    evidence: str | None = Field(
        default=None, max_length=300, description="Short quote from the direction text."
    )
    question: str | None = Field(
        default=None, max_length=240, description="For a missing item: one concrete question to the user."
    )
    suggestions: list[str] = Field(
        default_factory=list, max_length=4, description="For a missing item: up to 4 short answer options."
    )

    @field_validator("suggestions")
    @classmethod
    def _sugg(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)


class DirectionAnalysis(_Out):
    """``direction_clarifier.analyze``: the six-item checklist. Whether the direction is coarse is
    decided by code from ``checklist``, never by the model."""

    checklist: list[ChecklistItemOut] = Field(min_length=1, max_length=6)
    summary: str = Field(
        default="", max_length=400, description="One or two sentences restating the direction."
    )


class SubDirectionOut(_Out):
    title: str = Field(min_length=3, max_length=120)
    summary: str = Field(default="", max_length=600)
    heat: Level = "medium"
    competition: Level = "medium"
    compute_need: Level = "medium"
    venue_match: Level = "medium"
    key_works: list[str] = Field(
        default_factory=list, max_length=6, description="Keys of provided works only."
    )
    datasets: list[str] = Field(default_factory=list, max_length=5)
    open_problems: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("datasets")
    @classmethod
    def _ds(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)

    @field_validator("open_problems")
    @classmethod
    def _op(cls, v: list[str]) -> list[str]:
        return _short_list(v, 240)


class ScanSynthesis(_Out):
    """``direction_clarifier.scan_synthesis``: 3–8 candidate sub-directions."""

    overview: str = Field(default="", max_length=1200)
    subdirections: list[SubDirectionOut] = Field(min_length=3, max_length=8)


# --------------------------------------------------------------------------------------------
# explorers
# --------------------------------------------------------------------------------------------


class ExplorerCard(_Out):
    """One idea card (plan §5.5 layer 1)."""

    title: str = Field(min_length=5, max_length=120)
    problem: str = Field(min_length=10, max_length=800)
    hypothesis: str = Field(
        min_length=10, max_length=600, description="Falsifiable: states what result would refute it."
    )
    motivation: str = Field(default="", max_length=800)
    method: str = Field(min_length=10, max_length=1000)
    datasets: list[str] = Field(default_factory=list, max_length=5)
    claimed_delta: str = Field(default="", max_length=500)
    validation_idea: str = Field(default="", max_length=600)
    search_queries: list[str] = Field(min_length=2, max_length=4)
    risks: list[str] = Field(default_factory=list, max_length=5)
    subdirection: str | None = Field(
        default=None, max_length=60, description="Id of the sub-direction addressed."
    )

    @field_validator("datasets")
    @classmethod
    def _ds(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)

    @field_validator("search_queries")
    @classmethod
    def _q(cls, v: list[str]) -> list[str]:
        out = _short_list(v, 120)
        if len(out) < 2:
            raise ValueError("give 2-4 non-empty search queries")
        return out

    @field_validator("risks")
    @classmethod
    def _r(cls, v: list[str]) -> list[str]:
        return _short_list(v, 200)


class ExplorerCards(_Out):
    cards: list[ExplorerCard] = Field(default_factory=list, max_length=MAX_CARDS_PER_EXPLORER)


#: At most this many sourced assumptions travel with one completed card.
MAX_CARD_ASSUMPTIONS = 5


class CompletedCard(_Out):
    """``explorer.complete_card``: drafts the missing parts of a user-added point."""

    hypothesis: str = Field(min_length=10, max_length=600)
    method: str = Field(min_length=10, max_length=1000)
    problem: str = Field(default="", max_length=800)
    datasets: list[str] = Field(default_factory=list, max_length=5)
    validation_idea: str = Field(default="", max_length=600)
    search_queries: list[str] = Field(default_factory=list, max_length=4)
    assumptions: list[SourcedAssumption] = Field(default_factory=list, max_length=MAX_CARD_ASSUMPTIONS)
    """Gaps the explorer filled itself, each with its basis (plan §5.6); checked and recorded by code —
    a refused one becomes a question (``orange_core.explore.pipelines._record_card_assumptions``)."""

    @field_validator("datasets")
    @classmethod
    def _ds(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)

    @field_validator("search_queries")
    @classmethod
    def _q(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)

    @field_validator("assumptions", mode="before")
    @classmethod
    def _a(cls, v: object) -> object:
        return v[:MAX_CARD_ASSUMPTIONS] if isinstance(v, list) else v


# --------------------------------------------------------------------------------------------
# literature scout
# --------------------------------------------------------------------------------------------


class SearchTerms(_Out):
    """``literature_scout.search_terms``: keyword queries in the vocabulary the closest published work
    would use (only these keywords — reduced again by the privacy rules — reach the literature services)."""

    queries: list[str] = Field(default_factory=list, max_length=4)

    @field_validator("queries")
    @classmethod
    def _q(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)


# --------------------------------------------------------------------------------------------
# novelty critic
# --------------------------------------------------------------------------------------------


class WorkDifferences(_Out):
    problem: str = Field(default="", max_length=300)
    method: str = Field(default="", max_length=300)
    data: str = Field(default="", max_length=300)
    finding: str = Field(default="", max_length=300)

    def as_dict(self) -> dict[str, str]:
        return {k: v for k, v in self.model_dump().items() if v}


class ClosestWorkOut(_Out):
    key: str = Field(min_length=3, max_length=200)
    differences: WorkDifferences = Field(default_factory=WorkDifferences)


class NoveltyScreen(_Out):
    """``novelty_critic.screen``."""

    n_score: int = Field(
        ge=0, le=5, description="Novelty 0-5 on the N anchors, judged against the provided works only."
    )
    refuted_by: str | None = Field(
        default=None, max_length=200, description="Key of a provided work that already does this."
    )
    closest: list[ClosestWorkOut] = Field(default_factory=list, max_length=5)
    rationale: str = Field(default="", max_length=1000)


# --------------------------------------------------------------------------------------------
# judges
# --------------------------------------------------------------------------------------------


class DimensionJudgement(_Out):
    value: int = Field(ge=0, le=5)
    evidence: list[str] = Field(min_length=1, max_length=4)

    @field_validator("evidence")
    @classmethod
    def _ev(cls, v: list[str]) -> list[str]:
        out = _short_list(v, 300)
        if not out:
            raise ValueError("cite at least one piece of evidence")
        return out


class JudgeScores(_Out):
    """``judge.score_v1`` / ``v2`` / ``v3`` (paraphrased variants of the same rubric)."""

    N: DimensionJudgement
    S: DimensionJudgement
    F: DimensionJudgement
    V: DimensionJudgement
    C: DimensionJudgement
    rationale: str = Field(default="", max_length=800)


class LiteratureLink(_Out):
    key: str = Field(min_length=3, max_length=200)
    supports: str = Field(
        default="", max_length=300, description="What this provided work establishes for the argument."
    )


class ReasoningVerdict(_Out):
    """``judge.reasoning_verify``: one model family's independent reasoning verification."""

    passes: bool
    literature_chain: list[LiteratureLink] = Field(default_factory=list, max_length=8)
    argument: str = Field(min_length=10, max_length=2000)
    counterexamples_considered: list[str] = Field(default_factory=list, max_length=6)
    failure_modes: list[str] = Field(default_factory=list, max_length=6)
    upgrade_experiment: str = Field(
        default="",
        max_length=600,
        description="The minimal experiment that would upgrade this to experiment-verified.",
    )

    @field_validator("counterexamples_considered", "failure_modes")
    @classmethod
    def _lists(cls, v: list[str]) -> list[str]:
        return _short_list(v, 300)
