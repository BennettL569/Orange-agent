"""Structured outputs of the writing roles and the job contract of the ``write`` job
(``docs/dev/WRITING.md`` part 2).

The models are what a language model returns (``AgentCall.output_type``); nothing they contain
reaches a file before the deterministic checks of :mod:`orange_core.papers.outline` and
:mod:`orange_core.papers.drafting` ran over it. Lengths are bounded so a runaway output fails
validation instead of filling a paper.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from orange_core.models.routing import TASK_MODELS_DESCRIPTION, TaskModelsParam

__all__ = [
    "DraftClaim",
    "DraftSection",
    "DraftSupport",
    "FixedFile",
    "LatexFix",
    "NeededReference",
    "OutlineDraft",
    "SectionDraft",
    "WriteParams",
    "WriteResult",
]


# --- outliner -----------------------------------------------------------------------------------


class DraftSupport(BaseModel):
    kind: Literal["ledger", "citation", "figure", "section"] = Field(
        description="ledger: a value key; citation: a verified citekey; figure: a figure path; "
        "section: the name of a section of this paper that argues or proves the claim"
    )
    ref: str = Field(
        max_length=200, description="The key, citekey, figure path or section name, exactly as listed"
    )


class DraftClaim(BaseModel):
    id: str = Field(max_length=12, description="C1, C2, …")
    text: str = Field(max_length=600, description="The claim in one sentence, without numbers")
    kind: Literal["quantitative", "comparative", "qualitative", "theoretical"]
    support: list[DraftSupport] = Field(default_factory=list, max_length=8)
    section: str | None = Field(default=None, max_length=40, description="Section that makes the claim")
    weaker: str | None = Field(
        default=None,
        max_length=600,
        description="A weaker, qualitative wording to use if the support does not hold (or null)",
    )


class DraftSection(BaseModel):
    name: str = Field(max_length=40, description="Section name exactly as listed")
    goal: str = Field(max_length=600, description="What this section must achieve, one or two sentences")
    points: list[str] = Field(default_factory=list, max_length=8, description="Key points, in order")
    claims: list[str] = Field(default_factory=list, max_length=12, description="Ids of the claims it makes")


class OutlineDraft(BaseModel):
    summary: str = Field(max_length=800, description="The paper's main message in two or three sentences")
    sections: list[DraftSection] = Field(max_length=60)
    claims: list[DraftClaim] = Field(default_factory=list, max_length=30)
    notes: list[str] = Field(
        default_factory=list, max_length=10, description="Open issues the author should know about"
    )


# --- section writer -------------------------------------------------------------------------------


class NeededReference(BaseModel):
    description: str = Field(
        max_length=200,
        description="Keywords describing a work the section needs that is not in the verified list "
        "(topic and method words only; no author names, no personal data)",
    )
    reason: str = Field(default="", max_length=300, description="What the citation would support")


class SectionDraft(BaseModel):
    body: str = Field(
        max_length=60_000, description="The LaTeX body of the section, without its \\section line"
    )
    needed_references: list[NeededReference] = Field(default_factory=list, max_length=5)
    notes: list[str] = Field(default_factory=list, max_length=5)


# --- LaTeX fixer ------------------------------------------------------------------------------------


class FixedFile(BaseModel):
    file: str = Field(max_length=80, description="sections/<name>.tex, one of the files given")
    text: str = Field(max_length=60_000, description="The complete new content of the file")


class LatexFix(BaseModel):
    files: list[FixedFile] = Field(default_factory=list, max_length=4)
    explanation: str = Field(default="", max_length=1000)


# --- job contract -------------------------------------------------------------------------------------


class WriteParams(BaseModel):
    """Parameters of a ``write`` job (``POST …/papers/{pid}/write``)."""

    job_id: str
    paper_id: str
    sections: list[str] | None = Field(
        default=None, description="Sections to (re)write; default every section of paper.toml"
    )
    engine: Literal["auto", "texlive", "docker", "tectonic"] = "auto"
    timeout_s: int = Field(default=180, ge=10, le=1800)
    budget: float | None = Field(default=None, ge=0, description="Job budget in the display currency")
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)


class WriteResult(BaseModel):
    job_id: str
    outcome: str  # done | blocked | paused | cancelled | failed
    reason: str | None = None
    paper_id: str | None = None
    sections_written: list[str] = Field(default_factory=list)
    build_ok: bool | None = None
    pdf: str | None = None
    report_path: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
