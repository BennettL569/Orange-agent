"""Research-point card (plan §5.3) and list summary.

:class:`ResearchPoint` is the projected state of one point (built by the reducers in
:mod:`orange_core.points.events` from the event log); it is also what the API returns for the point
detail. :class:`PointSummary` is the compact row used by lists (plan §5.3.1 list columns).

Field groups:

* identity — ``id`` (display id ``P0007``), ``slug`` (ASCII, fixed at creation, :data:`SLUG_PATTERN`),
  ``origin``, ``direction_id``;
* card text (user-editable, :data:`EDITABLE_FIELDS`) — ``title``, ``problem``, ``hypothesis``
  (falsifiable), ``motivation``, ``closest_work``, ``claimed_delta``, ``method``, ``validation``,
  ``resources``, ``risks``;
* assessment — ``scores`` (0–5 per :class:`~orange_core.shared_types.Dimension`, each with evidence
  and judges), ``rigor`` (R checklist), ``rubric_version``, ``venue_fit``, ``evidence_type``,
  ``experiment_evidence``, ``reasoning_reviews``, ``reasoning_check``, ``refuted_by``, ``ethics_block``, ``conclusion``;
* lifecycle — ``status`` (``draft`` until the user confirms the card of a point they added), ``stage``,
  ``flags``, ``history``, archive bookkeeping, ``pinned``, ``ratings`` (the user's answers),
  ``draft`` (the card draft), ``rounds_unselected``, ``revision`` (+1 per ``point.*`` event),
  ``created_at``/``updated_at`` (event timestamps);
* accounting — ``cost_usd`` (sum of ``budget.charged`` events), ``provenance``, ``user_inputs``.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, computed_field, field_serializer

from orange_core.events.envelope import Actor
from orange_core.points.states import PointStatus, Stage
from orange_core.shared_types import (
    Conclusion,
    Dimension,
    EvidenceType,
    Origin,
    RigorItem,
    VenueVerdict,
    VerdictLevel,
    WorkRef,
)

__all__ = [
    "EDITABLE_FIELDS",
    "PATCHABLE_FIELDS",
    "SLUG_MAX",
    "SLUG_PATTERN",
    "SYSTEM_FIELDS",
    "CardConclusion",
    "DefectCheck",
    "DimensionScore",
    "DraftInfo",
    "EvidenceArm",
    "EvidencePlan",
    "EvidenceRun",
    "EvidenceValue",
    "ExperimentEvidence",
    "ExperimentEvidenceData",
    "ImportOrigin",
    "JudgeScore",
    "PlanAnswer",
    "PlanAnswerRun",
    "PlanCompared",
    "PlanLeftOut",
    "PlanOpenItem",
    "PlanOtherMetric",
    "PlanSaid",
    "PointFlag",
    "PointFlags",
    "PointRating",
    "PointRevision",
    "PointSummary",
    "Provenance",
    "RatedIdea",
    "RatedView",
    "RatingAnswer",
    "ReasoningCheck",
    "ReasoningReview",
    "ReferenceKind",
    "ReferencePdf",
    "ReferenceResolution",
    "ReferenceStatus",
    "ResearchPoint",
    "Resources",
    "ReviewCounterexample",
    "ReviewDefect",
    "RevisionChange",
    "ScoreReview",
    "Transition",
    "UserInputs",
    "ValidationKind",
    "ValidationPlan",
    "archive_reason_entry",
    "card_digest",
    "check_outdated",
    "done_by_user",
    "earlier_review_rule",
    "edit_undone",
    "last_archiving",
    "open_fixes",
    "review_note",
    "revision_pending",
    "revision_unchecked",
    "verdict_outdated",
]


#: Longest slug (the ``<id>-<slug>`` directory name stays short).
SLUG_MAX = 40
#: Lower-case ASCII words joined by single dashes, or empty. A slug never contains ``/``, ``.`` or
#: ``..``, so ``points/<id>-<slug>`` always stays inside the workspace.
SLUG_PATTERN = r"^([a-z0-9]+(-[a-z0-9]+)*)?$"


class ValidationKind(StrEnum):
    """How the point is to be verified (suggested by the agent, changeable by the user)."""

    EXPERIMENT = "experiment"
    REASONING = "reasoning"
    UNDECIDED = "undecided"


class ValidationPlan(BaseModel):
    """Verification approach and minimal-verification-experiment (MVE) plan."""

    kind: ValidationKind = ValidationKind.UNDECIDED
    mve_plan: str = ""
    """What the MVE does (data subset, baseline, metric, seeds)."""
    success_threshold: str = ""
    """Pre-registered result that counts as success."""
    kill_criteria: str = ""
    """Result that stops the line of work (stop-loss rule)."""
    upgrade_experiment: str = ""
    """For reasoning verification: the minimal experiment needed to upgrade it to experiment-verified."""


class Resources(BaseModel):
    """Resources the point needs."""

    datasets: list[str] = Field(default_factory=list)
    compute: str = ""
    """Free-text compute estimate, e.g. ``"1 GPU-hour (A100) or 4 CPU-hours"``."""
    est_cost_cny: float | None = Field(default=None, ge=0)
    """Estimated total cost of the verification in CNY."""


class JudgeScore(BaseModel):
    """One judge's score for one dimension."""

    model: str
    """Exact model reference ``provider:model``."""
    family: str
    """Model family (e.g. ``openai``, ``anthropic``, ``deepseek``, ``qwen``); panels need ≥2 families."""
    value: float = Field(ge=0, le=5)
    rationale: str = ""
    prompt_ref: str | None = None
    """``prompt_id@version#hash`` of the (paraphrased) judge prompt."""


class ScoreReview(BaseModel):
    """The user's review of a dimension the judges disagreed on (plan §5.3 "needs human review").

    Recorded by ``point.score_reviewed``; the dimension's ``value`` becomes ``value`` here (the judges'
    mean when the user confirmed it). A later ``point.scored`` for the dimension replaces the whole
    score, review included: a new panel is a new judgement."""

    value: float = Field(ge=0, le=5)
    previous_value: float = Field(ge=0, le=5)
    """The judges' mean before the review."""
    note: str
    """Why the user decided so (the reviewer's evidence)."""
    actor: Actor
    ts: datetime


class DimensionScore(BaseModel):
    """Aggregated score of one dimension (see :func:`orange_core.points.scoring.aggregate_judges`)."""

    value: float = Field(ge=0, le=5)
    evidence: list[str] = Field(default_factory=list)
    """Evidence cited for the score (WorkRef keys, run ids, quotes)."""
    judges: list[JudgeScore] = Field(default_factory=list)
    disagreement: float = Field(default=0.0, ge=0)
    """max − min of the judges' values."""
    needs_human_review: bool = False
    """Disagreement above 1 point (plan §5.3); cleared once the user reviewed the score."""
    human_review: ScoreReview | None = None
    """The user's review of a disputed score (``None`` = not reviewed)."""


class DefectCheck(BaseModel):
    """The other family's second opinion on one claimed fatal defect."""

    model: str
    family: str
    verdict: Literal["holds", "does_not_hold", "repairable", "cannot_tell", "failed"]
    reasoning: str = ""
    repair: str = ""


class ReviewDefect(BaseModel):
    """A claim and its disposition. Severity is the original claim, even after a downgrade."""

    id: str
    severity: Literal["fatal", "fixable"]
    kind: str
    statement: str
    proof: str = ""
    work_key: str = ""
    quote: str = ""
    repair: str = ""
    raised_by: list[str]
    note: str = ""
    check: DefectCheck | None = None
    state: Literal["fatal", "undecided", "todo"]
    done: bool = False


class ReviewCounterexample(BaseModel):
    """A case considered by one family, including cases it found harmless."""

    family: str
    case: str
    effect: Literal["defeats", "narrows", "harmless"]


class ReasoningCheck(BaseModel):
    """The code's decision for a single pass, with the claims and second opinions behind it."""

    rule: str
    card_digest: str = ""
    """:func:`card_digest` of the text the reviewers were shown (see :func:`check_outdated`)."""
    outcome: Literal["passed", "failed", "undecided"]
    defects: list[ReviewDefect] = Field(default_factory=list)
    counterexamples: list[ReviewCounterexample] = Field(default_factory=list)


def open_fixes(check: ReasoningCheck | None) -> list[ReviewDefect]:
    """To-do items the user has not ticked off."""
    return [d for d in check.defects if d.state == "todo" and not d.done] if check else []


REVERIFIABLE = (PointStatus.VERIFIED, PointStatus.BELOW_BAR, PointStatus.REJECTED, PointStatus.INCONCLUSIVE)
"""Concluded statuses from which a point can be verified again."""


def dispute_key(severity: str, verdict: str) -> str | None:
    """Message key when the second family did not confirm a claim the first one called fatal; every
    surface uses it, so web, CLI and files say the same (the web has a copy in PointReview.tsx)."""
    if severity != "fatal":
        return None
    return {
        "does_not_hold": "points.review.disputed",
        "repairable": "points.review.disputed_repairable",
    }.get(verdict)


class ReasoningReview(BaseModel):
    """One model family's independent review of a reasoning verification (plan §5.3)."""

    model: str
    family: str
    passed: bool
    """With a reasoning_check, no fatal claim of this family stands or is unsettled."""
    rationale: str = ""


class RevisionChange(BaseModel):
    """One reviewer objection and how a revision addressed it (``explorer.revise_card``)."""

    objection: str
    response: str


class PointRevision(BaseModel):
    """Audit entry of one card revision made after reasoning reviews."""

    previous: dict[str, Any] = Field(default_factory=dict)
    """Old values of the card fields changed by this revision."""
    reviews: list[ReasoningReview] = Field(default_factory=list)
    """The reasoning reviews that prompted this revision."""
    check: ReasoningCheck | None = None
    """The check that prompted the revision, including completed fixes."""
    changes: list[RevisionChange] = Field(default_factory=list)
    """Objections from the reviews paired with what changed or why the objection does not hold."""
    model: str = ""
    """Exact model reference (``provider:model``) that produced the revision."""
    ts: datetime
    """When the revision was recorded (UTC)."""
    seq: int | None = None
    """Event ``seq`` that recorded the revision (filled by the reducer)."""


class EvidenceValue(BaseModel):
    """One ledger value of a used method / baseline run (``seed`` ``None`` = unknown)."""

    run_id: str
    entry_id: str
    seed: int | None
    value: float


class EvidenceRun(BaseModel):
    """One named run of an evidence recording: its arm, whether it was used, and why not."""

    run_id: str
    experiment_id: str
    arm: Literal["method", "baseline", "ablation"]
    used: bool
    reason: str | None = None
    """Exclusion reason code (``points.evidence.run_reason.<code>``); ``None`` when used."""
    metric: str | None = Field(default=None, exclude_if=lambda value: value is None)
    """Name of the value in this run when it has the metric of the evidence under another name or from another data
    split: both are the same metric of the experiment plan, as the user said."""
    split: str | None = Field(default=None, exclude_if=lambda value: value is None)
    """Data split of that value; ``null`` with a ``metric``: the results name none."""


class EvidenceArm(BaseModel):
    """Display summary of one arm: known seeds, unit count, mean over units, std over seed means."""

    seeds: list[int]
    n: int
    """Units: seed means plus each unknown-seed observation."""
    mean: float | None
    std: float | None
    """Sample std over the seed means; ``None`` for fewer than 2 seeds."""


class PlanAnswerRun(BaseModel):
    """A run an answer is about."""

    run: str
    why: str = ""
    """Reason code (``plans.why.<code>``); empty when the answer says it."""
    said: str = ""
    """``set_aside``: why, in the user's words."""
    at: datetime | None = None
    """``set_aside``, ``before_plan``: when the user said so."""


class PlanAnswer(BaseModel):
    """What the experiment plan says about one rigor item. ``rigor`` of the evidence holds what counts."""

    answer: Literal["yes", "no", "cannot_tell"]
    reason: str
    """Reason code (``plans.answer.<code>``; ``<code>_user`` when the user's answer counts although the plan has
    one of its own)."""
    runs: list[PlanAnswerRun] = Field(default_factory=list)
    version: int | None = None
    """For *yes*: a version that was locked before every run used here."""
    source: Literal["plan", "user"]
    """Whose answer counts for this item."""


class PlanCompared(BaseModel):
    """How much of the plan the evidence covers."""

    baselines: list[str]
    baselines_planned: int
    datasets: list[str]
    """Of which both sides have values here."""
    datasets_planned: int
    one_side: list[str] = Field(default_factory=list)
    """Planned datasets of which only the method or only the baselines have values here: nothing is compared there."""
    dataset_open: list[str] = Field(default_factory=list)
    """Runs of which nobody said from which dataset the value is."""
    added_later: list[str] = Field(default_factory=list)
    """Those of ``baselines`` and ``datasets`` that came into the plan only after runs used here had started."""
    dropped_later: list[str] = Field(default_factory=list)
    """Baselines, datasets and ablations that were in the plan when runs used here started, and no longer are."""


class PlanLeftOut(BaseModel):
    """A usable run of the research point that the evidence does not use."""

    run: str
    reason: Literal["before_lock", "not_selected", "set_aside", "not_said"]
    """``set_aside``: the user left it out of the plan; ``not_said``: nobody said what it is in the plan."""
    why: str = ""
    """The user's words for a run that was set aside."""
    at: datetime | None = None
    """When the user set it aside."""


class PlanSaid(BaseModel):
    """The user's word on which value is a planned metric."""

    metric: str
    name: str | None
    """As in the results; ``null``: the user said that the metric was not measured."""
    split: str | None = None
    dataset: str | None = None
    at: datetime


class PlanOpenItem(BaseModel):
    """Planned results that were not there yet."""

    kind: Literal["method", "baseline", "ablation"]
    name: str
    dataset: str | None
    got: int
    wanted: int


class PlanOtherMetric(BaseModel):
    """Another metric that was planned for these runs, with the means of the same runs (``null``: no value that
    could be compared)."""

    metric: str
    better: Literal["higher", "lower"]
    dataset: str
    method_mean: float | None
    baseline_mean: float | None
    difference: float | None
    """Method minus baseline."""
    looks_percent: bool = False
    """A hint: the two means look like a fraction and a percentage."""


class EvidencePlan(BaseModel):
    """The experiment plan beside the evidence, as it was at the recording
    (:meth:`orange_core.plans.rules.PlanCheck.evidence`)."""

    version: int
    """The version in force at the recording."""
    sha256: str
    locked_at: datetime
    answers: dict[RigorItem, PlanAnswer]
    compared: PlanCompared
    left_out: list[PlanLeftOut] = Field(default_factory=list)
    said: list[PlanSaid] = Field(default_factory=list)
    still_to_run: list[PlanOpenItem] = Field(default_factory=list)
    other_metrics: list[PlanOtherMetric] = Field(default_factory=list)


class ExperimentEvidenceData(BaseModel):
    """The evidence as carried by ``point.evidence_recorded`` (design §4.2): the computed fields,
    without ``recorded_*`` / ``void_runs``, which the reducer fills from the event."""

    metric: str
    split: str | None = None
    unit: str | None = None
    better: Literal["higher", "lower"]
    runs: list[EvidenceRun]
    values: list[EvidenceValue]
    """Values of the used method / baseline runs."""
    method: EvidenceArm
    baseline: EvidenceArm
    difference: float | None
    """Oriented mean difference over all units (``None`` when an arm has no used run)."""
    paired: bool
    stable: bool
    p_value: float | None
    seeds: int
    """``min`` of the arms' distinct known-seed counts (the number passed to venues)."""
    e_score: int = Field(ge=0, le=5)
    reason: str
    """E reason code (``points.evidence.reason.<code>``)."""
    notes: list[str] = Field(default_factory=list)
    """Note codes (``points.evidence.note.<code>``)."""
    rule_version: str
    rigor: dict[RigorItem, bool | None]
    """Always all five items (``None`` = not answered): the user's statement, except for the items that the
    experiment plan answers (``plan.answers[item].source``)."""
    rigor_notes: dict[RigorItem, str] = Field(default_factory=dict)
    plan: EvidencePlan | None = None
    """What the experiment plan says about this evidence; ``null`` without a locked plan."""

    def answered_by(self, item: RigorItem) -> Literal["plan", "user"]:
        """Whose answer ``rigor[item]`` is."""
        answer = self.plan.answers.get(item) if self.plan is not None else None
        return answer.source if answer is not None else "user"


class ExperimentEvidence(ExperimentEvidenceData):
    """The experiment evidence recorded for a point (``point.evidence_recorded``; design §4).

    Computed by :func:`~orange_core.points.experiment_evidence.collect_evidence` from imported runs
    and the ledger under :data:`~orange_core.points.evidence.EVIDENCE_RULE_VERSION`. ``recorded_*``,
    ``void_runs`` and ``card_changed`` are filled by the reducer, never taken from the event data
    (same idea as :class:`ScoreReview`)."""

    recorded_by: Actor | None = None
    recorded_at: datetime | None = None
    recorded_seq: int = 0
    void_runs: list[str] = Field(default_factory=list)
    """Used runs voided after the recording (``run.marked``); any of them invalidates the evidence."""
    card_changed: bool = False
    """The hypothesis or the method changed after the recording: the runs tested another claim, so the
    evidence is invalid until it is recorded again."""

    @property
    def valid(self) -> bool:
        """False once a used run was voided or the claim (hypothesis, method) changed."""
        return not self.void_runs and not self.card_changed

    @property
    def compared(self) -> bool:
        """At least one used method run and one used baseline run."""
        return {"method", "baseline"} <= {run.arm for run in self.runs if run.used}

    @property
    def passes(self) -> bool:
        """E ≥ 3 and every rigor item is True (the user's statement, or what the experiment plan answers)."""
        return self.e_score >= 3 and all(self.rigor.get(item) is True for item in RigorItem)

    @property
    def used_run_ids(self) -> list[str]:
        return [run.run_id for run in self.runs if run.used]


class PointFlag(StrEnum):
    """Flags settable through ``point.flagged`` (``needs_input`` is derived, never set directly)."""

    PAUSED = "paused"
    FAILED = "failed"
    STALE = "stale"


class PointFlags(BaseModel):
    """Flags of plan §5.2. ``needs_input`` is derived from ``open_blocking_questions``."""

    open_blocking_questions: set[str] = Field(default_factory=set)
    """Ids of open *blocking* inbox questions about this point (maintained from ``question.*`` events)."""
    paused: bool = False
    """Paused by the user or because the budget ran out."""
    paused_reason: str | None = None
    """Why it is paused: ``budget`` (its point budget ran out) or the user's free text; ``None`` when
    not paused or no reason was given."""
    failed: bool = False
    """Failed after repeated retries."""
    stale: bool = False
    """Direction / targets changed, or a colliding new paper appeared."""
    stale_reasons: list[str] = Field(default_factory=list)
    """Reason codes (``points.stale_reason.<code>``) or free text."""

    @computed_field  # type: ignore[prop-decorator]
    @property
    def needs_input(self) -> bool:
        """True while a blocking question about the point is open."""
        return bool(self.open_blocking_questions)

    @field_serializer("open_blocking_questions")
    def _sorted(self, value: set[str]) -> list[str]:
        return sorted(value)


class CardConclusion(BaseModel):
    """The one-line card conclusion of plan §5.3.1: verdict + reason + suggested next step.

    ``reason_key`` / ``next_step_key`` are i18n keys (``points.reason.*`` / ``points.next_step.*``)
    formatted with ``args``; ``note`` is optional free text from an agent.
    """

    value: Conclusion
    reason_key: str
    next_step_key: str
    args: dict[str, str | int | float] = Field(default_factory=dict)
    note: str | None = None


class Provenance(BaseModel):
    """Where the card came from (plan §5.3, §5.20)."""

    models: list[str] = Field(default_factory=list)
    """Exact model references used (``provider:model``)."""
    prompts: list[str] = Field(default_factory=list)
    """Prompt references ``prompt_id@version#hash``."""
    search_queries: list[str] = Field(default_factory=list)
    """Literature queries issued while generating / checking the point."""
    traces: list[str] = Field(default_factory=list)
    """Runtime trace ids."""


class ReferencePdf(BaseModel):
    """A PDF the user supplied with a point (plan §5.2.1 "参考论文（DOI、arXiv 或 PDF）"). The file is a copy
    under ``references/pdf/`` (git-ignored, never exported); only its name, path and hash are in the log."""

    name: str
    """The file name the user gave (shown in clients)."""
    path: str
    """Workspace-relative path of the stored copy (``references/pdf/<sha12>-<name>.pdf``)."""
    sha256: str
    size: int = Field(ge=0)


#: What a reference given with a point is: an identifier (the schemes of
#: :class:`~orange_core.literature.identifiers.KeyScheme`), a title, or a supplied PDF.
ReferenceKind = Literal["doi", "arxiv", "openalex", "dblp", "pmid", "openreview", "title", "pdf"]
#: The outcome of resolving it (``resolved``: a verified work; ``retracted``: the work exists but is
#: retracted; ``read``: a PDF read whose work could not be identified; ``unreadable``: the PDF could not
#: be read; the others: the literature services could not confirm it).
ReferenceStatus = Literal[
    "resolved", "retracted", "read", "not_found", "unverifiable", "invalid", "error", "unreadable"
]


class ReferenceResolution(BaseModel):
    """How Orange resolved one reference the user gave with a point (``explore.references``). The text of
    a PDF is never stored here: only its title, page count and whether hidden text was removed."""

    input: str
    """What the user gave: the identifier or title, or the PDF's file name."""
    kind: ReferenceKind
    status: ReferenceStatus
    work: WorkRef | None = None
    """The work found (``verified`` only when ``status`` is ``resolved``)."""
    pdf_path: str | None = None
    """For a PDF: the stored copy (:attr:`ReferencePdf.path`)."""
    pdf_title: str | None = None
    """For a PDF: the visible title found in it."""
    pages: int | None = None
    hidden_text_removed: bool = False
    """For a PDF: text a reader cannot see (white, tiny, off-page …) was found and left out."""
    issues: list[str] = Field(default_factory=list)
    """Stable codes: literature verification issues (``not_found``, ``title_mismatch`` …) or PDF read
    errors (``encrypted``, ``invalid_pdf`` …)."""


class ImportOrigin(BaseModel):
    """Where an imported point came from (``POST …/points:import``)."""

    name: str
    """File name of the notes / PDF the point was extracted from."""
    sha256: str
    job_id: str
    index: int = Field(ge=0)
    """Position of the idea in the extraction."""


class DraftInfo(BaseModel):
    """The card draft of a point the user added (plan §5.2.1: Orange completes the card, the user
    confirms it). Present on points that went through a ``draft`` job."""

    job_id: str | None = None
    """The draft job that last worked on the card."""
    completed: bool = False
    """The card completion ran (the empty fields were drafted)."""
    error: str | None = None
    """Stable code of the last failed attempt (``draft_failed``, ``budget``); ``None`` when it worked."""


class UserInputs(BaseModel):
    """What the user supplied when adding the point (plan §5.2.1)."""

    idea: str = ""
    title: str | None = None
    """The title the user typed (``None``: derived from the idea, a draft may replace it)."""
    hypothesis: str | None = None
    method: str | None = None
    dataset: str | None = None
    datasets: list[str] = Field(default_factory=list)
    """Every dataset given (``dataset`` included)."""
    papers: list[str] = Field(default_factory=list)
    """DOIs, arXiv ids or paper titles given with the point (supplied PDFs are in :attr:`pdfs`)."""
    pdfs: list[ReferencePdf] = Field(default_factory=list)
    references: list[ReferenceResolution] = Field(default_factory=list)
    """Resolution of :attr:`papers` and :attr:`pdfs` (one entry each, once resolved)."""
    venue: str | None = None
    """Target venue / tier id given with the point (validated against the venue registry)."""
    source: ImportOrigin | None = None
    """Set for points imported from notes or a PDF."""


class Transition(BaseModel):
    """One history entry: from → to, by which action, who, why, when (plan §5.2)."""

    model_config = ConfigDict(serialize_by_alias=True, validate_by_name=True, validate_by_alias=True)

    from_: PointStatus | None = Field(default=None, alias="from")
    to: PointStatus
    action: str
    """An :class:`~orange_core.points.states.Action` value, or ``create``."""
    actor: Actor
    reason: str | None = None
    ts: datetime
    stage: Stage | None = None
    """Stage after the transition (only for stage changes)."""
    seq: int | None = None
    """Event ``seq`` that recorded the transition."""


class RatingAnswer(StrEnum):
    """The user's answer to "Is this worth a week of your work?"."""

    WORTH = "worth"
    NOT_WORTH = "not_worth"
    UNSURE = "unsure"


class RatedIdea(BaseModel):
    """The text a rating is about, as it was then."""

    digest: str
    """:func:`card_digest` of the card that was rated."""
    title: str
    hypothesis: str = ""


class RatedView(BaseModel):
    """What Orange thought of a research point when the user rated it; a later re-score changes nothing here."""

    status: PointStatus
    checked: bool
    """A verification had a result (of an archived point: before it was archived); else early screening only."""
    conclusion: Conclusion
    reason_key: str
    """i18n key (``points.reason.*``), formatted with ``args``."""
    args: dict[str, str | int | float] = Field(default_factory=dict)
    composite: float | None = None
    """0-100 for ``target`` (standard weights without one); ``None``: not scored under the current rubric."""
    target: str | None = None
    rubric_version: str | None = None


class PointRating(BaseModel):
    """One answer of a user (``point.rated``). A changed answer is a new entry; the older ones stay."""

    answer: RatingAnswer
    reason: str | None = None
    """Why, in the user's words."""
    known_work: str | None = None
    """Work that has done it already, as the user named it. Orange never looks it up."""
    not_blind: Literal["seen", "picked"] | None = None
    """``None``: answered on the blind card. ``seen``: there, but the user knew Orange's view already;
    ``picked``: anywhere else, or after another action of the user on the point."""
    idea: RatedIdea
    orange: RatedView
    actor: Actor
    ts: datetime
    seq: int


class HeldBack(BaseModel):
    """The user said "do not pass on" (``point.note_withheld``), about what was written about the point by ``seq``."""

    actor: Actor
    seq: int


#: Fields the user may edit (``PointService.edit`` / ``orange point sync``).
EDITABLE_FIELDS: frozenset[str] = frozenset(
    {
        "title",
        "problem",
        "hypothesis",
        "motivation",
        "closest_work",
        "claimed_delta",
        "method",
        "validation",
        "resources",
        "risks",
        "direction_id",
    }
)
#: Additional fields agents / the system may patch (``PointService.update_fields``). ``slug`` is not
#: patchable: it names the view directory and is fixed at creation.
SYSTEM_FIELDS: frozenset[str] = frozenset(
    {
        "refuted_by",
        "ethics_block",
        "provenance",
        "evidence_type",
        "reasoning_check",
        "reasoning_reviews",
        "revisions",
        "rigor",
        "draft",
        "user_inputs",
    }
)
#: Everything ``point.updated`` may change.
PATCHABLE_FIELDS: frozenset[str] = EDITABLE_FIELDS | SYSTEM_FIELDS


class ResearchPoint(BaseModel):
    """A research point card (plan §5.3). See the module docstring for the field groups."""

    id: str
    """Display id, e.g. ``P0007``."""
    slug: str = Field(default="", max_length=SLUG_MAX, pattern=SLUG_PATTERN)
    """ASCII slug of the title at creation (directory name ``points/<id>-<slug>``); may be empty."""
    origin: Origin
    direction_id: str | None = None
    title: str
    problem: str = ""
    hypothesis: str = ""
    """Falsifiable hypothesis."""
    motivation: str = ""
    closest_work: list[WorkRef] = Field(default_factory=list)
    """Closest existing work: verified identifiers only, with a per-dimension difference table."""
    claimed_delta: str = ""
    method: str = ""
    validation: ValidationPlan = Field(default_factory=ValidationPlan)
    resources: Resources = Field(default_factory=Resources)
    risks: list[str] = Field(default_factory=list)

    scores: dict[Dimension, DimensionScore] = Field(default_factory=dict)
    rigor: dict[RigorItem, bool | None] = Field(default_factory=dict)
    """R checklist: True = pass, False = fail, None = not assessed."""
    rubric_version: str | None = None
    """Rubric the scores were given under; scores of another version are *legacy* (not ranked)."""
    venue_fit: list[VenueVerdict] = Field(default_factory=list)
    outdated_verdicts: list[str] = Field(default_factory=list)
    """Targets whose verdict was made before the current evidence (recorded or invalidated since). Such
    a verdict is still shown, but supports no recommendation until the target is assessed again."""
    outdated_reasons: dict[str, str] = Field(default_factory=dict)
    """Target → why its verdict is outdated (``evidence`` | ``profile_changed``; missing: ``evidence``)."""
    primary_venue: str | None = None
    """Primary target confirmed when the point was selected."""
    evidence_type: EvidenceType | None = None
    experiment_evidence: ExperimentEvidence | None = None
    """The recorded experiment evidence (``point.evidence_recorded``); the reducer derives E, rigor
    and ``evidence_type`` from it after every event that could overwrite them."""
    reasoning_check: ReasoningCheck | None = None
    reasoning_reviews: list[ReasoningReview] = Field(default_factory=list)
    revisions: list[PointRevision] = Field(default_factory=list)
    """Audit trail of card revisions made after reasoning reviews."""
    refuted_by: WorkRef | None = None
    """A specific paper that refutes the novelty claim (N = 0)."""
    ethics_block: str | None = None
    """Reason of an ethics block; ``None`` = no block."""
    conclusion: CardConclusion | None = None

    status: PointStatus
    stage: Stage | None = None
    flags: PointFlags = Field(default_factory=PointFlags)
    provenance: Provenance = Field(default_factory=Provenance)
    cost_usd: float = 0.0
    pinned: bool = False
    draft: DraftInfo | None = None
    """The card draft (``draft`` status, plan §5.2.1); kept after the confirmation."""
    user_inputs: UserInputs | None = None
    negative_memory: bool = False
    """Archived as negative memory (used for de-duplication by the explorer, hidden from lists)."""
    archive_reason: str | None = None
    archived_from: PointStatus | None = None
    held_back: HeldBack | None = None
    """The user does not want passed on to the explorers what they had written about this point by then; whether
    that applies to their present words: :func:`orange_core.points.ratings.held_back`."""
    ratings: list[PointRating] = Field(default_factory=list)
    """Every answer a user gave, oldest first; which of them count: :func:`orange_core.points.ratings.my_ratings`."""
    rounds_unselected: int = Field(default=0, ge=0)
    literature_checked_at: datetime | None = None
    """When an exploration last looked for new colliding literature (``point.literature_checked``)."""
    history: list[Transition] = Field(default_factory=list)
    created_at: datetime | None = None
    updated_at: datetime | None = None
    revision: int = 0

    # --- convenience ----------------------------------------------------------------------------
    @property
    def needs_input(self) -> bool:
        return self.flags.needs_input

    @property
    def is_archived(self) -> bool:
        return self.status is PointStatus.ARCHIVED

    def score_value(self, dimension: Dimension | str) -> float | None:
        """The aggregated value of ``dimension`` or ``None`` if not scored."""
        score = self.scores.get(Dimension(dimension))
        return None if score is None else score.value

    def verdict_for(self, target_id: str) -> VenueVerdict | None:
        for verdict in self.venue_fit:
            if verdict.target_id == target_id:
                return verdict
        return None

    def views_dirname(self) -> str:
        """``<id>-<slug>`` (or just the id when the slug is empty)."""
        return f"{self.id}-{self.slug}" if self.slug else self.id

    def as_json(self) -> dict[str, Any]:
        """JSON-compatible dump (aliases, sorted sets)."""
        return self.model_dump(mode="json")


def earlier_review_rule(point: ResearchPoint) -> bool:
    """An earlier reasoning verdict the user can revisit, without marking the point stale."""
    return (
        bool(point.reasoning_reviews)
        and point.reasoning_check is None
        and point.evidence_type is not EvidenceType.EXPERIMENT
        and point.status in (
            PointStatus.VERIFIED, PointStatus.BELOW_BAR, PointStatus.REJECTED, PointStatus.INCONCLUSIVE,
            PointStatus.SELECTED, PointStatus.IN_PROGRESS, PointStatus.COMPLETED,
        )
    )


def last_archiving(point: ResearchPoint) -> Transition | None:
    """The last archive action of an archived point: who and when (``None``: not archived). Somebody else may
    have written the reason: :func:`archive_reason_entry`."""
    if not point.is_archived:
        return None
    return next((h for h in reversed(point.history) if h.to is PointStatus.ARCHIVED), None)


def archive_reason_entry(point: ResearchPoint) -> Transition | None:
    """The archive action that gave an archived point its present reason (``None``: it has none). The user's
    holds what the user typed, every other one a code. "Never suggest again" keeps the reason, so a code
    of Orange's stays a code although the last archive action is the user's."""
    entry = None
    if point.is_archived and point.archive_reason:
        for h in reversed(point.history):
            if h.to is not PointStatus.ARCHIVED or h.reason != point.archive_reason:
                break
            entry = h
    return entry


def done_by_user(entry: Transition | None) -> bool:
    """Whether a history entry (if there is one) is an action of the user."""
    return entry is not None and entry.actor.kind == "user"


def revision_pending(point: ResearchPoint) -> bool:
    """True when the point's latest revision was recorded after its last finished verification
    (e.g. budget ran out between the revision and the second pass)."""
    if not point.revisions:
        return False
    latest = point.revisions[-1].seq
    if latest is None:
        return False
    last_finish = max((h.seq or 0 for h in point.history if h.action == "finish_verify"), default=0)
    return latest > last_finish


EDITED_AFTER_VERIFICATION = "edited_after_verification"
"""Stale reason of a point whose problem, hypothesis, method or validation plan the user changed."""


def card_digest(point: ResearchPoint) -> str:
    """Digest of the card text a reasoning check judges: the claim and the plan to test it. The title,
    the motivation and the risks do not change what is claimed. ``validation.kind`` and
    ``upgrade_experiment`` are written by the verification itself. Spaces do not count."""
    plan = point.validation
    texts = [
        point.problem, point.hypothesis, point.method, point.claimed_delta,
        plan.mve_plan, plan.success_threshold, plan.kill_criteria, *point.resources.datasets,
    ]
    return hashlib.sha256(json.dumps([" ".join(t.split()) for t in texts]).encode()).hexdigest()


def check_outdated(point: ResearchPoint) -> bool:
    """The last check judged another text than the card has now, so its result says nothing about the
    present one. A check under the earlier rule did not record its text: there the flags tell."""
    if point.reasoning_check is not None:
        return point.reasoning_check.card_digest != card_digest(point)
    return revision_pending(point) or EDITED_AFTER_VERIFICATION in point.flags.stale_reasons


def edit_undone(point: ResearchPoint) -> bool:
    """The card has the text its deciding check judged, so an edit in between leaves nothing to re-check.
    The digest leaves out how the point is to be verified; a choice made since then still counts."""
    return (
        point.reasoning_check is not None
        and not check_outdated(point)
        and _check_decides(point)
        and point.validation.kind is ValidationKind.REASONING
    )


def _check_decides(point: ResearchPoint) -> bool:
    """A verdict from recorded experiments does not come from the reasoning check."""
    return point.evidence_type is not EvidenceType.EXPERIMENT


def revision_unchecked(point: ResearchPoint) -> bool:
    """A pending revision that the present verdict does not cover, e.g. after a cancelled second pass."""
    return revision_pending(point) and check_outdated(point) and _check_decides(point)


def verdict_outdated(point: ResearchPoint) -> bool:
    """Something has changed since the verdict, so a concluded point may be verified again."""
    return point.flags.stale or earlier_review_rule(point) or (check_outdated(point) and _check_decides(point))


def review_note(outdated: bool, status: str, evidence_type: str | None) -> str | None:
    """Message key saying which text a stored check belongs to; web, CLI and files use the same one
    (the web has a copy in lib/points.ts)."""
    if outdated:
        again = status in REVERIFIABLE and evidence_type != EvidenceType.EXPERIMENT
        return "points.review.outdated_verify" if again else "points.review.outdated"
    return "points.review.waiting" if status in (PointStatus.QUEUED, PointStatus.VERIFYING) else None


class PointSummary(BaseModel):
    """List row (plan §5.3.1: ID, title, origin, status, conclusion, primary-target score, highest
    target reached, cost) plus the flags the board needs."""

    id: str
    slug: str
    title: str
    origin: Origin
    status: PointStatus
    stage: Stage | None = None
    evidence_type: EvidenceType | None = None
    conclusion: Conclusion | None = None
    primary_target: str | None = None
    primary_score: float | None = None
    """Composite 0–100 for the primary target (``None`` when unscored or legacy)."""
    passes_gates: bool = False
    """The hard gates of plan §5.3 pass on the current scores (N ≥ 2 and F ≥ 2 scored, novelty not
    refuted, no ethics block) and the point was not rejected / below the bar. Lists rank points
    that pass above points that do not (§5.3.1 "hard gates + weighted score + pinned")."""
    legacy_scores: bool = False
    best_target: str | None = None
    """Highest target reached (best verdict level, then target priority order)."""
    best_level: VerdictLevel | None = None
    cost_usd: float = 0.0
    pinned: bool = False
    needs_input: bool = False
    paused: bool = False
    failed: bool = False
    stale: bool = False
    open_fixes: int | None = None
    earlier_review_rule: bool = False
    revision_pending: bool = False
    """Latest card revision waits for its verification."""
    check_outdated: bool = False
    """The card's text was changed after its last check, by a revision or by the user."""
    negative_memory: bool = False
    revision: int = 0
    created_at: datetime | None = None
    updated_at: datetime | None = None
