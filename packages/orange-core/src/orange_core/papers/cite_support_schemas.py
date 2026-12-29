"""Structured output, report file and job contract for citation support checks
(``docs/dev/WRITING.md`` part 5).

For every ``(citing sentence, cited key)`` pair in a paper's sections, the citation reviewer model
judges whether retrieved passages of the cited work's own stored text support the sentence
(:class:`SupportDraft`, strict JSON). Deterministic code (:mod:`orange_core.papers.cite_support`)
checks every quote verbatim against the sent passages and the current source text, marks weak
``not_found`` cases and writes ``papers/<ID>/cite-support/report.json`` (:class:`CiteSupportReport`)
and ``report.md``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.models.routing import TASK_MODELS_DESCRIPTION, TaskModelsParam

__all__ = [
    "CITE_SUPPORT_KIND",
    "CITE_SUPPORT_VERSION",
    "QUOTED_VERDICTS",
    "VERDICTS",
    "CiteSupportParams",
    "CiteSupportReport",
    "CiteSupportResult",
    "SupportBasis",
    "SupportDraft",
    "SupportItem",
    "SupportVerdict",
    "WeakReason",
]

CITE_SUPPORT_VERSION = 1
CITE_SUPPORT_KIND = "citation_support_check"

ModelVerdict = Literal["supported", "partly_supported", "contradicted", "not_found"]
SupportVerdict = Literal["supported", "partly_supported", "contradicted", "not_found", "cannot_check"]
SupportBasis = Literal["fulltext", "abstract"]
WeakReason = Literal["abstract_only", "cross_language"]

QUOTED_VERDICTS: tuple[str, ...] = ("supported", "partly_supported", "contradicted")
VERDICTS: tuple[str, ...] = ("supported", "partly_supported", "contradicted", "not_found", "cannot_check")


# --- job parameters --------------------------------------------------------------------------


class CiteSupportParams(BaseModel):
    """Parameters of a ``cite_support`` job (``POST …/papers/{pid}/cite-support``)."""

    job_id: str
    paper_id: str
    budget: float | None = Field(default=None, ge=0, description="Job budget in the display currency")
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)
    refresh: bool = Field(
        default=False, description="Ignore cached verdicts from earlier jobs and re-check open pairs"
    )


# --- what the model returns ------------------------------------------------------------------


class SupportDraft(BaseModel):
    """Structured verdict of ``citation_reviewer.support`` for one ``(sentence, cited work)`` pair."""

    verdict: ModelVerdict = Field(
        description="supported: passages support the claim about this work; partly_supported: weaker, "
        "narrower, hedged, or only part of the claim is supported; contradicted: passages state something "
        "incompatible (never use for silence); not_found: passages do not settle the claim"
    )
    passage: str | None = Field(
        default=None,
        max_length=16,
        description="Id of the passage containing the quote (e.g. P2), or null/empty for not_found",
    )
    quote: str = Field(
        default="",
        max_length=600,
        description="Exact words of one sent passage, character for character in its own language; "
        "empty for not_found",
    )
    explanation: str = Field(
        min_length=1,
        max_length=800,
        description="Brief explanation of why the passages support, partly support, contradict or do not "
        "settle the claim about this work",
    )


# --- what deterministic code writes ----------------------------------------------------------


class SupportItem(BaseModel):
    """One ``(citing sentence, cited key)`` verdict in ``papers/<ID>/cite-support/report.json``."""

    model_config = ConfigDict(extra="ignore")

    id: str
    """Stable item id within the report: ``S1``, ``S2`` …"""
    citekey: str
    title: str | None = None
    file: str
    line: int
    section: str | None = None
    sentence: str
    verdict: SupportVerdict
    basis: SupportBasis | None = None
    quote: str = ""
    explanation: str = ""
    reason: str | None = None
    """Why ``verdict`` is ``cannot_check`` (``unknown_citekey``, ``no_text``, ``personal_data``,
    ``quote_not_found``, ``no_passage``, ``source_changed``, ``model_error``)."""
    weak_reason: WeakReason | None = None
    """When ``not_found`` is weak evidence: ``abstract_only`` or ``cross_language``."""
    proposed_verdict: str | None = None
    """The model's verdict when deterministic quote checking lowered it to ``cannot_check``."""
    model: str | None = None
    cached: bool = False
    key: str | None = None
    """Content key (SHA-256) of this pair, source and prompt; ``None`` for pairs never checked."""


class CiteSupportReport(BaseModel):
    """``papers/<ID>/cite-support/report.json`` (schema ``schemas/papers/cite-support-report.schema.json``)."""

    schema_version: int = CITE_SUPPORT_VERSION
    kind: Literal["citation_support_check"] = CITE_SUPPORT_KIND
    paper_id: str
    job_id: str | None = None
    created_at: str | None = None
    prompt_ref: str | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    """Item count per verdict (``supported``, ``partly_supported``, ``contradicted``, ``not_found``,
    ``cannot_check``)."""
    weak: int = 0
    """Items with a ``weak_reason`` (weak ``not_found`` evidence)."""
    lowered: int = 0
    """Items lowered to ``cannot_check`` because the model's quote was not found verbatim."""
    pairs: int = 0
    """Number of ``(sentence, citekey)`` pairs included in the report."""
    skipped: int = 0
    """Pairs left out because the paper exceeded the per-check pair cap."""
    calls: int = 0
    """Distinct pairs checked by a model call in this job (across all attempts)."""
    cached: int = 0
    """Pairs answered from earlier jobs' entries in the local cite-support cache."""
    items: list[SupportItem] = Field(default_factory=list)


# --- job result ------------------------------------------------------------------------------


class CiteSupportResult(BaseModel):
    job_id: str
    outcome: str  # done | paused | cancelled | failed
    reason: str | None = None
    paper_id: str | None = None
    report_path: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
