"""Structured outputs of every LLM step of the exploration engine (``AgentCall.output_type``).

Limits are tight on purpose: an explorer card stays well under ~2k tokens (plan §5.5), lists are
short, and every enum is closed. Work keys are plain strings here; the pipelines keep only keys that
belong to the works retrieved for that step (anything else is discarded as a possible hallucination).
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from orange_core.points.review_rule import defect_kind
from orange_core.runtime_api import SourcedAssumption

__all__ = [
    "MAX_CARDS_PER_EXPLORER",
    "MAX_CARD_ASSUMPTIONS",
    "MAX_EXTRACTED_POINTS",
    "ChecklistItemOut",
    "ClosestWorkOut",
    "CompletedCard",
    "CounterexampleOut",
    "DefectAnswer",
    "DefectChecks",
    "DefectOut",
    "DimensionJudgement",
    "DirectionAnalysis",
    "ExplorerCard",
    "ExplorerCards",
    "ExtractedPoint",
    "ExtractedPoints",
    "JudgeScores",
    "LiteratureLink",
    "NoveltyScreen",
    "ReasoningDefects",
    "ReasoningVerdict",
    "RevisedCard",
    "RevisionChangeOut",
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


#: Upper bound of the ideas one import extracts (``POST …/points:import`` ``max_points`` is at most this).
MAX_EXTRACTED_POINTS = 30

#: At most this many sourced assumptions travel with one completed card.
MAX_CARD_ASSUMPTIONS = 5


class ExtractedPoint(_Out):
    """One research idea found in notes or a PDF (``explorer.extract_points``)."""

    title: str = Field(min_length=1, max_length=200)
    idea: str = Field(min_length=1, max_length=1200, description="The idea in the source's own words.")
    hypothesis: str = Field(default="", max_length=600)
    method: str = Field(default="", max_length=1000)
    datasets: list[str] = Field(default_factory=list)
    papers: list[str] = Field(
        default_factory=list, description="DOIs / arXiv ids written in the source next to the idea."
    )

    @field_validator("title", "idea", "hypothesis", "method", mode="before")
    @classmethod
    def _clip(cls, v: object, info: Any) -> object:
        limits = {"title": 200, "idea": 1200, "hypothesis": 600, "method": 1000}
        return v[: limits[info.field_name]] if isinstance(v, str) else v

    @field_validator("datasets", "papers", mode="before")
    @classmethod
    def _five(cls, v: object) -> object:
        return _short_list(list(v)[:5], 200) if isinstance(v, list) else v


class ExtractedPoints(_Out):
    """``explorer.extract_points``: the ideas a notes file or a PDF proposes (none is a valid answer)."""

    points: list[ExtractedPoint] = Field(default_factory=list)

    @field_validator("points", mode="before")
    @classmethod
    def _cap(cls, v: object) -> object:
        return list(v)[:MAX_EXTRACTED_POINTS] if isinstance(v, list) else v


class CompletedCard(_Out):
    """``explorer.complete_card``: the card draft of a point the user added (plan §5.2.1): the empty
    fields drafted for the user to confirm (``title`` is used only when the user gave none)."""

    title: str = Field(default="", max_length=200)
    hypothesis: str = Field(min_length=10, max_length=600)
    method: str = Field(min_length=10, max_length=1000)
    problem: str = Field(default="", max_length=800)
    motivation: str = Field(default="", max_length=1000)
    claimed_delta: str = Field(default="", max_length=1000)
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


#: Longest objection / response text kept of a revision, and how many pairs.
MAX_REVISION_CHANGE_CHARS = 1000
MAX_REVISION_CHANGES = 12


class RevisionChangeOut(_Out):
    """One reviewer objection and how the revision addressed it (``explorer.revise_card``)."""

    objection: str = Field(description="The objection in one or two sentences.")
    response: str = Field(description="What was changed on the card, or why the objection does not hold.")

    @field_validator("objection", "response")
    @classmethod
    def _cut(cls, v: str) -> str:
        return v[:MAX_REVISION_CHANGE_CHARS]  # an over-long note must not cost a second call


class RevisedCard(_Out):
    """``explorer.revise_card``: one revision of an agent-proposed point after reasoning review."""

    title: str = Field(default="", max_length=200)
    # longer than ``ExplorerCard`` allows: answering the objections takes scope conditions and controls
    problem: str = Field(default="", max_length=1600)
    hypothesis: str = Field(default="", max_length=1200)
    method: str = Field(default="", max_length=2000)
    claimed_delta: str = Field(default="", max_length=1000)
    datasets: list[str] = Field(default_factory=list)
    validation_idea: str = Field(default="", max_length=1600)
    search_queries: list[str] = Field(default_factory=list)
    changes: list[RevisionChangeOut] = Field(default_factory=list)
    give_up: bool = False
    give_up_reason: str = ""

    @model_validator(mode="after")
    def _complete(self) -> RevisedCard:
        """A card with holes is asked for again. An unescaped quotation mark can end a text early, and the
        fields after it are lost; half a revision would be paid for and then thrown away."""
        needed = ("problem", "hypothesis", "method", "claimed_delta", "validation_idea")
        if not self.give_up and (missing := [name for name in needed if not getattr(self, name)]):
            raise ValueError(
                f"empty: {', '.join(missing)}. Return the whole card again with every field filled in (or set give_up). "
                'Inside a text write quotation marks as “ ” or 「 」, never as a plain ", which ends the text early.'
            )
        return self

    @field_validator("give_up_reason")
    @classmethod
    def _reason(cls, v: str) -> str:
        return v[:MAX_REVISION_CHANGE_CHARS]

    @field_validator("changes")
    @classmethod
    def _changes(cls, v: list[RevisionChangeOut]) -> list[RevisionChangeOut]:
        return v[:MAX_REVISION_CHANGES]

    @field_validator("datasets")
    @classmethod
    def _ds(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)[:5]

    @field_validator("search_queries")
    @classmethod
    def _q(cls, v: list[str]) -> list[str]:
        return _short_list(v, 120)[:4]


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


_REVIEW_LIMITS = {
    "statement": 400, "proof": 1200, "quote": 400, "repair": 300, "case": 600,
    "reasoning": 1200, "argument": 2000, "upgrade_experiment": 600,
}


class _ReviewOut(_Out):
    @field_validator("*", mode="before")
    @classmethod
    def _cut(cls, value: Any, info: Any) -> Any:
        limit = _REVIEW_LIMITS.get(info.field_name)
        if limit and isinstance(value, str) and len(value.strip()) > limit:
            return value.strip()[: limit - 2].rstrip() + " …"
        return value


class CounterexampleOut(_ReviewOut):
    case: str
    effect: Literal["defeats", "narrows", "harmless"]


class DefectOut(_ReviewOut):
    """``severity`` has no default: an answer without it is asked for again, never read as harmless."""

    severity: Literal["fatal", "fixable"]
    kind: str = "other"
    statement: str
    proof: str = ""
    work_key: str = ""
    quote: str = ""
    repair: str = ""

    @field_validator("kind")
    @classmethod
    def _kind(cls, value: str, info: Any) -> str:
        return defect_kind(info.data.get("severity", "fixable"), value)


class ReasoningDefects(_ReviewOut):
    """Independent review. The reviewer supplies no verdict."""

    literature_chain: list[LiteratureLink]
    argument: str = Field(min_length=10)
    counterexamples: list[CounterexampleOut]
    defects: list[DefectOut]
    upgrade_experiment: str = ""

    @field_validator("counterexamples", "defects", mode="before")
    @classmethod
    def _nonempty(cls, rows: Any, info: Any) -> Any:
        """Drop rows that say nothing. A defect without a statement is named by the text it does have."""
        if not isinstance(rows, list):
            return rows
        field, *others = ("case",) if info.field_name == "counterexamples" else (
            "statement", "proof", "repair", "quote"
        )
        kept = []
        for row in rows:
            if isinstance(row, dict) and not str(row.get(field) or "").strip():
                text = next((s for f in others if (s := " ".join(str(row.get(f) or "").split()))), "")
                if not text:
                    continue
                row = {**row, field: text if len(text) <= 200 else text[:198].rstrip() + " …"}
            kept.append(row)
        return kept


class DefectAnswer(_ReviewOut):
    n: int
    verdict: Literal["holds", "does_not_hold", "repairable", "cannot_tell"]
    reasoning: str = ""
    repair: str = ""


class DefectChecks(_Out):
    answers: list[DefectAnswer]
