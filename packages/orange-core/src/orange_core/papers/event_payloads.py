"""Payload models of the ``paper.*`` events (``docs/dev/WRITING.md``).

Registered when :mod:`orange_core.papers.events` is imported. See :mod:`orange_core.events.payloads`.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.events.payloads import register_payload
from orange_core.papers.model import LayoutFacts

__all__ = [
    "BuildIssueData",
    "PaperAiUseRecordedData",
    "PaperBuiltData",
    "PaperCiteCheckedData",
    "PaperCiteSupportCheckedData",
    "PaperCreatedData",
    "PaperDisclosureData",
    "PaperFormatSettingsData",
    "PaperLintedData",
    "PaperOutlineConfirmedData",
    "PaperOutlineProposedData",
    "PaperReferenceAcceptedData",
    "PaperReferenceDismissedData",
    "PaperReferencesProposedData",
    "PaperReviewAcceptedData",
    "PaperReviewSettingsData",
    "PaperReviewStartedData",
    "PaperReviewedData",
    "PaperSectionWrittenData",
    "PaperStatusChangedData",
    "PaperUpdatedData",
    "PaperWordExportedData",
    "ReferenceCandidateData",
    "ReferenceNeedData",
    "ReferenceProposalData",
]

_CONFIG = ConfigDict(extra="allow", use_attribute_docstrings=True)


class PaperReviewSettingsData(BaseModel):
    """``[review]`` settings recorded in ``paper.created`` / ``paper.updated``."""

    model_config = _CONFIG

    max_rounds: int | None = None
    panel: bool | None = None


class PaperDisclosureData(BaseModel):
    """``[disclosure]`` settings recorded in ``paper.created`` / ``paper.updated``."""

    model_config = _CONFIG

    ai_text_rewritten_on: str | None = None
    """ISO date (``YYYY-MM-DD``) on which the authors confirmed they rewrote all model-written text."""
    statement: str | None = None
    """The authors' own AI-use disclosure statement (if any)."""


class PaperFormatSettingsData(BaseModel):
    """The keys of ``[format]`` that are set, recorded in ``paper.created`` / ``paper.updated``."""

    model_config = _CONFIG

    page_limit: int | None = None
    page_limit_counts: str | None = None
    short_title: str | None = None
    names: str | None = None
    """``print`` or ``omit``; not set: as the venue asks."""


class _PaperMetadata(BaseModel):
    """The ``paper.toml`` metadata shared by ``paper.created`` / ``paper.updated``."""

    model_config = _CONFIG

    title: str = ""
    type: str | None = None
    """``empirical`` / ``survey`` / ``theory`` / ``position``."""
    paper_language: str | None = None
    venue: str | None = None
    template: str | None = None
    points: list[str] = Field(default_factory=list)
    experiments: list[str] = Field(default_factory=list)
    runs: list[str] = Field(default_factory=list)
    authors: int | None = None
    """Number of authors (a count)."""
    authors_sha256: str | None = None
    """SHA-256 of the author list (detects edits without storing author names in the event log)."""
    keywords: list[str] | None = None
    sections: list[str] | None = None
    appendix: list[str] | None = None
    values: dict[str, dict[str, Any]] | None = None
    review: PaperReviewSettingsData | None = None
    disclosure: PaperDisclosureData | None = None
    format: PaperFormatSettingsData | None = None
    """Absent: nothing is set."""


class PaperCreatedData(_PaperMetadata):
    """``data`` of ``paper.created``."""

    display_id: str
    """Paper id (``W0001``)."""
    dir: str | None = None
    toml_sha256: str | None = None


class PaperUpdatedData(_PaperMetadata):
    """``data`` of ``paper.updated`` (``paper.toml`` was edited)."""

    changed: list[str] = Field(default_factory=list)
    """Metadata keys whose value changed."""
    toml_sha256: str | None = None


class PaperOutlineProposedData(BaseModel):
    """``data`` of ``paper.outline_proposed``."""

    model_config = _CONFIG

    sha256: str


class PaperOutlineConfirmedData(BaseModel):
    """``data`` of ``paper.outline_confirmed``."""

    model_config = _CONFIG

    sha256: str


class ReferenceNeedData(BaseModel):
    """A work a section asked for (keyword description)."""

    model_config = _CONFIG

    description: str
    reason: str = ""


class PaperSectionWrittenData(BaseModel):
    """``data`` of ``paper.section_written``."""

    model_config = _CONFIG

    section: str
    sha256: str
    job_id: str | None = None
    needed_references: list[ReferenceNeedData] = Field(default_factory=list)


class BuildIssueData(BaseModel):
    """One error or warning of a paper build (the first of each, with file and line)."""

    model_config = _CONFIG

    code: str
    severity: str | None = None
    """``error`` / ``warning``."""
    stage: str | None = None
    file: str | None = None
    line: int | None = None
    column: int | None = None
    key: str | None = None
    token: str | None = None
    detail: str | None = None
    message: str | None = None


class PaperBuiltData(BaseModel):
    """``data`` of ``paper.built``."""

    model_config = _CONFIG

    ok: bool
    stage: str = "compile"
    engine: str | None = None
    engine_version: str | None = None
    image_digest: str | None = None
    program: str | None = None
    template: str | None = None
    bibliography: str | None = None
    errors: int = 0
    warnings: int = 0
    pages: int | None = None
    pdf: str | None = None
    pdf_sha256: str | None = None
    sources_sha256: str | None = None
    template_sha256: str | None = None
    duration_ms: int | None = None
    undefined_citations: int = 0
    undefined_references: int = 0
    issues: list[BuildIssueData] = Field(default_factory=list)
    format: LayoutFacts | None = None
    """What a successful build looks like (pages, what sticks out, figures, fonts)."""


class PaperWordExportedData(BaseModel):
    """``data`` of ``paper.word_exported`` (issue counts are complete; the list is shortened)."""

    model_config = _CONFIG

    ok: bool
    stage: str = "word"
    file: str | None = None
    sha256: str | None = None
    bytes: int = 0
    pandoc_version: str | None = None
    csl: str | None = None
    reference_doc: str = "default"
    figure_converter: str | None = None
    sources_sha256: str | None = None
    equations: int = 0
    figures: int = 0
    tables: int = 0
    cited: list[str] = Field(default_factory=list)
    layout_ignored: int = 0
    timed_out: bool = False
    duration_ms: int | None = None
    errors: int = 0
    warnings: int = 0
    issues: list[BuildIssueData] = Field(default_factory=list)


class PaperLintedData(BaseModel):
    """``data`` of ``paper.linted``."""

    model_config = _CONFIG

    ok: bool
    findings: int = 0
    raw_numbers: int = 0
    files: int = 0


class PaperCiteCheckedData(BaseModel):
    """``data`` of ``paper.cite_checked``."""

    model_config = _CONFIG

    ok: bool
    errors: int = 0
    warnings: int = 0
    todos: int = 0
    cited: int = 0


class PaperCiteSupportCheckedData(BaseModel):
    """``data`` of ``paper.cite_support_checked``."""

    model_config = _CONFIG

    job_id: str | None = None
    path: str
    sha256: str
    pairs: int = 0
    supported: int = 0
    partly_supported: int = 0
    contradicted: int = 0
    not_found: int = 0
    cannot_check: int = 0
    weak: int = 0
    lowered: int = 0
    calls: int = 0
    cached: int = 0
    skipped: int = 0


class PaperReviewStartedData(BaseModel):
    """``data`` of ``paper.review_started``."""

    model_config = _CONFIG

    round: int
    job_id: str | None = None


class PaperReviewedData(BaseModel):
    """``data`` of ``paper.reviewed`` (an aborted round carries only ``round`` / ``job_id`` / ``aborted``)."""

    model_config = _CONFIG

    round: int
    job_id: str | None = None
    aborted: bool | None = None
    blockers: int | None = None
    majors: int | None = None
    minors: int | None = None
    open_blockers: list[str] = Field(default_factory=list)
    dropped: int | None = None
    downgraded: int | None = None
    hidden_pieces: int | None = None
    failed_reviewers: list[str] = Field(default_factory=list)
    sources_sha256: str | None = None
    pdf_sha256: str | None = None
    path: str | None = None
    panel: int | None = None
    """Number of panel reviewers (written only with the review panel, like ``disputed`` / ``set_aside``)."""
    disputed: list[str] = Field(default_factory=list)
    set_aside: int | None = None


class PaperReviewAcceptedData(BaseModel):
    """``data`` of ``paper.review_accepted`` (``round`` 0 = a waiver with no self-check)."""

    model_config = _CONFIG

    round: int
    items: list[str] = Field(default_factory=list)
    reason: str
    cause: str | None = None
    """``format_changed``: written by Orange with a change of the template or the page limit."""
    sources_sha256: str | None = None


class PaperFormatAcceptedData(BaseModel):
    """``data`` of ``paper.format_accepted``: the user accepts a gate about the author names."""

    model_config = _CONFIG

    gate: Literal["names_printed", "not_anonymous"]
    reason: str
    venue: str | None = None
    names: str | None = None
    """``names_printed``: for this venue and this setting."""
    places: list[str] | None = None
    """``not_anonymous``: hashes of the places (``format.places`` of ``paper.built``); a new one asks again."""
    more: int | None = None
    """``not_anonymous``: how many places that build only counted (``more_places``); one more asks again."""


class PaperAiUseRecordedData(BaseModel):
    """``data`` of ``paper.ai_use_recorded``."""

    model_config = _CONFIG

    entry_id: str
    target: Literal["section", "outline", "code", "figure", "review"]
    ref: str
    action: Literal["generated", "revised", "reviewed"]
    model: str


class PaperStatusChangedData(BaseModel):
    """``data`` of ``paper.status_changed``."""

    model_config = _CONFIG

    from_: str = Field(alias="from")
    to: str
    action: str
    status_before: str | None = None
    status_before_cancel: str | None = None
    sources_sha256: str | None = None
    reason: str | None = None


class ReferenceCandidateData(BaseModel):
    """One verified candidate work of a reference proposal."""

    model_config = _CONFIG

    key: str | None = None
    title: str = ""
    year: int | None = None
    venue: str | None = None
    authors: list[str] = Field(default_factory=list)
    doi: str | None = None
    arxiv: str | None = None
    work: dict[str, Any] = Field(default_factory=dict)
    """The work record (JSON form, without the abstract)."""
    verification: dict[str, Any] = Field(default_factory=dict)
    """The verification record."""


class ReferenceProposalData(BaseModel):
    """One proposed reference of ``paper.references_proposed``."""

    model_config = _CONFIG

    id: str
    description: str = ""
    reason: str = ""
    section: str | None = None
    candidates: list[ReferenceCandidateData] = Field(default_factory=list)


class PaperReferencesProposedData(BaseModel):
    """``data`` of ``paper.references_proposed``."""

    model_config = _CONFIG

    job_id: str | None = None
    proposals: list[ReferenceProposalData] = Field(default_factory=list)


class PaperReferenceAcceptedData(BaseModel):
    """``data`` of ``paper.reference_accepted``."""

    model_config = _CONFIG

    proposal_id: str
    candidate: int | None = None
    """1-based index into the proposal's candidates."""
    key: str | None = None
    citekey: str | None = None


class PaperReferenceDismissedData(BaseModel):
    """``data`` of ``paper.reference_dismissed``."""

    model_config = _CONFIG

    proposal_id: str


def register_payloads() -> None:
    from orange_core.papers import events as ev

    register_payload(ev.PAPER_CREATED, PaperCreatedData)
    register_payload(ev.PAPER_UPDATED, PaperUpdatedData)
    register_payload(ev.PAPER_OUTLINE_PROPOSED, PaperOutlineProposedData)
    register_payload(ev.PAPER_OUTLINE_CONFIRMED, PaperOutlineConfirmedData)
    register_payload(ev.PAPER_SECTION_WRITTEN, PaperSectionWrittenData)
    register_payload(ev.PAPER_BUILT, PaperBuiltData)
    register_payload(ev.PAPER_WORD_EXPORTED, PaperWordExportedData)
    register_payload(ev.PAPER_LINTED, PaperLintedData)
    register_payload(ev.PAPER_CITE_CHECKED, PaperCiteCheckedData)
    register_payload(ev.PAPER_CITE_SUPPORT_CHECKED, PaperCiteSupportCheckedData)
    register_payload(ev.PAPER_REVIEW_STARTED, PaperReviewStartedData)
    register_payload(ev.PAPER_REVIEWED, PaperReviewedData)
    register_payload(ev.PAPER_REVIEW_ACCEPTED, PaperReviewAcceptedData)
    register_payload(ev.PAPER_FORMAT_ACCEPTED, PaperFormatAcceptedData)
    register_payload(ev.PAPER_AI_USE_RECORDED, PaperAiUseRecordedData)
    register_payload(ev.PAPER_STATUS_CHANGED, PaperStatusChangedData)
    register_payload(ev.PAPER_REFERENCES_PROPOSED, PaperReferencesProposedData)
    register_payload(ev.PAPER_REFERENCE_ACCEPTED, PaperReferenceAcceptedData)
    register_payload(ev.PAPER_REFERENCE_DISMISSED, PaperReferenceDismissedData)
