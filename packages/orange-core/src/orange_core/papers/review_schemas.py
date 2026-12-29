"""Structured outputs of the reviewers and the reviser, the review files and the ``review`` job contract
(plan §5.12, D11b; ``docs/dev/WRITING.md`` part 3).

The reviewers return :class:`MethodsReviewDraft` / :class:`CitationReviewDraft` (strict JSON: an
``AgentCall.output_type``); deterministic code (:mod:`orange_core.papers.review`) checks every item's
evidence and quote before an item counts, and adds the findings of the deterministic checks. Reviewers
never edit the paper: their output is data in ``papers/<ID>/reviews/round-<N>/``. The section writer's
revision (:class:`SectionRevision`) maps every item it was given to its change and passes the same
gates as any written section.

Every review is a **pre-submission self-check** (投稿前自查), never a review by the venue: the files say
so (``kind``), and so does every client.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from orange_core.models.routing import TASK_MODELS_DESCRIPTION, TaskModelsParam

__all__ = [
    "REVIEW_FILE_VERSION",
    "REVIEW_KIND",
    "SEVERITIES",
    "AreaChairDraft",
    "AreaChairGroup",
    "CitationReviewDraft",
    "ItemResponse",
    "MethodsReviewDraft",
    "RaisedItem",
    "ReviewItem",
    "ReviewItemDraft",
    "ReviewParams",
    "ReviewResponse",
    "ReviewResult",
    "ReviewRound",
    "RigorVerdict",
    "RigorVerdictDraft",
    "SectionResponse",
    "SectionRevision",
]

REVIEW_FILE_VERSION = 1
#: ``kind`` of every review file: Orange's reviews are a pre-submission self-check (投稿前自查).
REVIEW_KIND = "pre_submission_self_check"
Severity = Literal["blocker", "major", "minor"]
SEVERITIES: tuple[str, ...] = ("blocker", "major", "minor")


# --- what a reviewer returns ------------------------------------------------------------------------


class ReviewItemDraft(BaseModel):
    id: str = Field(max_length=12, description="Your id of the item: M1, M2 … (methods) or C1, C2 … (citations)")
    severity: Severity = Field(
        description="blocker: the paper must not be submitted like this; major: must be fixed; minor: should be"
    )
    section: str | None = Field(
        default=None, max_length=40, description="Name of the section (as listed under <sections>), or null"
    )
    quote: str = Field(
        default="", max_length=500, description="The exact words of the paper the item is about, copied from <text>"
    )
    issue: str = Field(min_length=1, max_length=1500, description="What is wrong, in one to three sentences")
    evidence: list[str] = Field(
        default_factory=list,
        max_length=12,
        description="References that show it: ledger:<key>, run:<R0003>, cite:<citekey>, claim:<C1>, "
        "rigor:<item>, line:<n> or line:<n>-<m> (lines of <text>)",
    )
    required_change: str = Field(min_length=1, max_length=1500, description="What the author must change")


class RigorVerdictDraft(BaseModel):
    item: str = Field(max_length=40, description="A rigor checklist item as listed under <rigor>")
    verdict: Literal["pass", "fail", "unclear", "not_applicable"]
    evidence: list[str] = Field(default_factory=list, max_length=8)
    note: str = Field(default="", max_length=600)


class MethodsReviewDraft(BaseModel):
    summary: str = Field(default="", max_length=1500, description="Your overall assessment, two to four sentences")
    items: list[ReviewItemDraft] = Field(default_factory=list, max_length=40)
    checklist: list[RigorVerdictDraft] = Field(default_factory=list, max_length=10)


class CitationReviewDraft(BaseModel):
    summary: str = Field(default="", max_length=1500, description="Your overall assessment, two to four sentences")
    items: list[ReviewItemDraft] = Field(default_factory=list, max_length=40)


class AreaChairGroup(BaseModel):
    items: list[str] = Field(min_length=1, description="Ids of the reviewers' items about one problem (R1-1, R2-3 …)")
    decision: Literal["keep", "set_aside"]
    reason: str = Field(default="", max_length=800, description="Why it is set aside (required then)")
    agreement: str = Field(default="", max_length=800, description="Where the reviewers agree or disagree about it")


class AreaChairDraft(BaseModel):
    """What the area chair of the review panel returns: groups of item ids and short texts. It has no
    field for an issue, a quote, evidence or a severity, so it can neither invent nor rewrite an item."""

    assessment: str = Field(max_length=1500, description="Your overall assessment, three to five sentences")
    groups: list[AreaChairGroup] = Field(default_factory=list, max_length=400)


# --- what deterministic code keeps ------------------------------------------------------------------


class RaisedItem(BaseModel):
    """One panel reviewer's own item behind a merged item (after Orange's checks)."""

    reviewer: int
    id: str
    """``R<reviewer>-<k>``."""
    severity: Severity
    proposed_severity: Severity | None = None
    downgraded: str | None = None
    section: str | None = None
    quote: str = ""
    quote_found: bool = False
    issue: str
    evidence: list[str] = Field(default_factory=list)
    required_change: str


class ReviewItem(BaseModel):
    """One item of a review round after the deterministic checks."""

    model_config = ConfigDict(extra="ignore")

    id: str
    """``M1`` … (methods reviewer), ``C1`` … (citation reviewer), ``K1`` … (Orange's own checks)."""
    origin: Literal["methods", "citations", "check"]
    severity: Severity
    proposed_severity: Severity | None = None
    """What the reviewer proposed, when Orange lowered it (``downgraded`` says why)."""
    downgraded: str | None = None
    """``quote_not_found``, ``quote_only`` or ``invalid_evidence`` when the severity was lowered."""
    section: str | None = None
    quote: str = ""
    quote_found: bool = False
    issue: str
    evidence: list[str] = Field(default_factory=list)
    """References that resolved (``line:<n>`` added when the quote was found)."""
    rejected_evidence: list[str] = Field(default_factory=list)
    required_change: str
    reviewer_id: str | None = None
    code: str | None = None
    """Orange's checks: the finding code (``unverified_citekey``, ``hidden_text`` …)."""
    args: dict[str, Any] = Field(default_factory=dict)
    """Orange's checks: the message arguments of ``code`` (``papers.review.check.<code>``)."""
    raised: list[RaisedItem] = Field(default_factory=list)
    """Review panel only: who raised the item, the one whose text it shows first (the lead)."""
    ac: Literal["kept", "set_aside", "disputed", "overruled", "not_covered"] | None = None
    """What became of the area chair's decision: ``disputed`` (a single reviewer's blocker it would set
    aside: it stays open until the user settles it), ``overruled`` (it would set aside what Orange keeps,
    ``ac_rule``: several reviewers raised it, or there is no reason),
    ``not_covered`` (it did not mention the item, which is kept). ``None``: not merged."""
    ac_reason: str = ""
    ac_rule: Literal["no_reason", "raised_by_others", "same_passage"] | None = None
    agreement: str = ""
    carried_from: int | None = None
    """Review panel only: a disputed blocker of an earlier round of the same job that the user has not
    settled and this round did not raise again; the round that first raised it (the ``R…`` ids in
    ``raised`` are that round's)."""


class RigorVerdict(BaseModel):
    item: str
    verdict: Literal["pass", "fail", "unclear", "not_applicable"]
    evidence: list[str] = Field(default_factory=list)
    note: str = ""
    downgraded: bool = False
    """A ``fail`` without resolvable evidence is recorded as ``unclear``."""
    by: dict[str, str] = Field(default_factory=dict)
    """Review panel only: reviewer number to its verdict (``verdict`` is the worst of them)."""


class ReviewRound(BaseModel):
    """``papers/<ID>/reviews/round-<N>/review.json`` (schema ``schemas/papers/review-round.schema.json``)."""

    schema_version: int = REVIEW_FILE_VERSION
    kind: Literal["pre_submission_self_check", "external_review_aid"] = REVIEW_KIND
    """``external_review_aid``: a manuscript of someone else, reviewed on this computer."""
    paper_id: str
    round: int
    job_id: str | None = None
    external: bool = False
    """A manuscript of someone else (``orange paper review-external``)."""
    created_at: str | None = None
    pdf_sha256: str | None = None
    sources_sha256: str | None = None
    reviewers: dict[str, dict[str, Any]] = Field(default_factory=dict)
    """``methods`` / ``citations`` → ``{status: ok|failed, model, prompt_ref, summary, error?}``. With the
    review panel ``methods_1`` … ``methods_N`` (also ``number``) instead of ``methods``, and
    ``area_chair``, whose ``summary`` is the overall assessment and whose ``status`` is ``skipped`` when
    there was nothing to merge."""
    hidden_text: dict[str, Any] = Field(default_factory=dict)
    """What was stripped from the PDF before the reviewers saw it (counts and pages; the samples are
    in ``hidden-text.json``), and ``undecodable``: the fonts whose glyphs Orange could not decode (the
    reviewers saw U+FFFD there)."""
    items: list[ReviewItem] = Field(default_factory=list)
    checklist: list[RigorVerdict] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
    """``proposed``, ``kept``, ``downgraded``, ``dropped``, ``rejected_evidence``, ``by_severity``."""
    dropped: list[dict[str, Any]] = Field(default_factory=list)
    """Reviewer items without any evidence (neither a resolvable reference nor a quote of the text)."""
    panel: int = 0
    """Number of panel reviewers of the round (``0``: no review panel)."""
    set_aside: list[ReviewItem] = Field(default_factory=list)
    """Items the area chair set aside, each with its reason (``ac_reason``); they are not open."""


# --- the reviser ------------------------------------------------------------------------------------


class ItemResponse(BaseModel):
    item_id: str = Field(max_length=12, description="The id of an item listed under <items>")
    action: Literal["changed", "declined"] = Field(
        description="changed: the text was changed for it; declined: the item is not followed (say why)"
    )
    change: str = Field(default="", max_length=800, description="What was changed (changed)")
    reason: str = Field(default="", max_length=800, description="Why not (declined)")


class SectionRevision(BaseModel):
    body: str = Field(max_length=60_000, description="The complete revised LaTeX body of the section")
    responses: list[ItemResponse] = Field(default_factory=list, max_length=40)
    notes: list[str] = Field(
        default_factory=list,
        max_length=5,
        description="What the authors must do themselves (run another seed, check a passage), one sentence each",
    )


class SettledResponse(BaseModel):
    """One item of a revised section, as Orange recorded it (``settle_responses``)."""

    item_id: str
    action: Literal["changed", "declined", "not_addressed"]
    change: str = ""
    reason: str = ""


class SectionResponse(BaseModel):
    """What the revision of one section did (``response.json``)."""

    model_config = ConfigDict(extra="ignore")

    section: str
    heading: str = ""
    status: Literal[
        "revised", "unchanged", "failed", "rejected", "too_long", "personal_data", "edited", "venue_policy"
    ]
    """``rejected``: the revision was unsafe and discarded (the section is unchanged); ``too_long``: the
    section is longer than a revision call is shown, so it was not revised; ``personal_data``: the
    section carries the authors' personal data (a name, e-mail, ORCID or affiliation of paper.toml), which
    never goes to a model, so it was not revised; ``edited``: the authors edited the section while the
    reviser worked on it, so their text was kept; ``venue_policy``: the venue's AI-use policy no longer
    allows Orange to write text (or its profile cannot be read), so the section is unchanged."""
    responses: list[SettledResponse] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    """The reviser's notes for the authors (what they must do themselves)."""
    neutralized: int = 0
    todos: int = 0
    raw_removed: int = 0


class ReviewResponse(BaseModel):
    """``papers/<ID>/reviews/round-<N>/response.json`` (schema ``schemas/papers/review-response.schema.json``):
    every item of the round mapped to the change made for it."""

    schema_version: int = REVIEW_FILE_VERSION
    kind: Literal["pre_submission_self_check"] = REVIEW_KIND
    paper_id: str
    round: int
    job_id: str | None = None
    sections: list[SectionResponse] = Field(default_factory=list)
    unassigned: list[str] = Field(default_factory=list)
    """Items Orange did not revise (its own findings, items without a section): for the authors."""


# --- job contract -------------------------------------------------------------------------------------


class ReviewParams(BaseModel):
    """Parameters of a ``review`` job (``POST …/papers/{pid}/review``)."""

    job_id: str
    paper_id: str
    rounds: int | None = Field(
        default=None, ge=1, le=10, description="Review rounds of this job (default paper.toml [review] max_rounds)"
    )
    revise: bool = Field(default=True, description="Revise the sections between the rounds")
    panel: bool | None = Field(
        default=None, description="Review with the panel and area chair (default paper.toml [review] panel)"
    )
    engine: Literal["auto", "texlive", "docker", "tectonic"] = "auto"
    timeout_s: int = Field(default=180, ge=10, le=1800)
    budget: float | None = Field(default=None, ge=0, description="Job budget in the display currency")
    models: TaskModelsParam = Field(default=None, description=TASK_MODELS_DESCRIPTION)


class ReviewResult(BaseModel):
    job_id: str
    outcome: str  # done | paused | cancelled | failed
    reason: str | None = None
    """``clean`` (no blocker or major item left), ``rounds_exhausted``, ``revise_off``,
    ``build_failed``, ``no_tex`` …"""
    paper_id: str | None = None
    rounds: list[int] = Field(default_factory=list)
    open_blockers: list[str] = Field(default_factory=list)
    report_path: str | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
