"""Research-point commands and queries (plan §5.2, §5.2.1, §5.3).

:class:`PointService` is the only writer of ``point.*`` events. Every command runs inside
``workspace.transaction()`` (display-id allocation, state checks and the append are atomic), checks
the state machine (:mod:`orange_core.points.states`), and commits one batch of events. The card
conclusion (§5.3.1) is recomputed for the state *after* the change and stored with the batch.

Idempotency (durable jobs, ARCHITECTURE.md §6): commands accept ``idem``. The first event of the
batch carries ``idem`` and the others ``<idem>:<n>``; when ``idem`` was already written the command
returns the current point without re-checking or writing anything.

Scheduling priority (§5.2): pinned first, then points the user selected, then user-added points,
then agent-generated ones; within a group points that pass the hard gates first, then by the
primary-target composite score (§5.3.1 "hard gates + weighted score + pinned").

Write-time rules (§5.3): every score cites evidence; pre-verification scores (N, S, F, V, C) come
from a valid judge panel (≥3 judges, ≥2 model families, paraphrased prompts when prompt refs are
recorded) and are re-aggregated here, so mean / disagreement / needs-human-review never come from the
caller; ``closest_work`` and ``refuted_by`` only hold verified DOI / arXiv / OpenAlex / DBLP / PubMed /
OpenReview works; a reasoning-verified point names the minimal experiment that would upgrade it.
"""

from __future__ import annotations

import builtins
import logging
import math
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from orange_core.clock import utcnow
from orange_core.errors import ConflictError, NotFoundError, ValidationFailed
from orange_core.events.envelope import Actor, Event, NewEvent
from orange_core.points import events as ev
from orange_core.points.events import PointsState, simulate
from orange_core.points.evidence import evidence_outcome
from orange_core.points.model import (
    EDITABLE_FIELDS,
    EDITED_AFTER_VERIFICATION,
    PATCHABLE_FIELDS,
    CardConclusion,
    DimensionScore,
    ExperimentEvidence,
    ImportOrigin,
    PointFlag,
    PointSummary,
    Provenance,
    RatingAnswer,
    ReasoningCheck,
    ReasoningReview,
    ReferencePdf,
    ResearchPoint,
    Resources,
    UserInputs,
    ValidationPlan,
    archive_reason_entry,
    card_digest,
    check_outdated,
    done_by_user,
    earlier_review_rule,
    edit_undone,
    last_archiving,
    open_fixes,
    revision_pending,
    revision_unchecked,
    verdict_outdated,
)
from orange_core.points.ratings import (
    MAX_KNOWN_WORK_CHARS,
    MAX_REASON_CHARS,
    blind_ticket,
    held_back,
    my_archive_reason,
    my_rating,
    my_words,
    touched_by_me,
    typed_by_a_user,
    unwanted,
)
from orange_core.points.scoring import (
    RUBRIC_VERSION,
    InvalidPanel,
    aggregate_judges,
    build_conclusion,
    composite,
    is_legacy,
    passes_ranking_gates,
    ranking_scores,
    validate_panel,
    weights_for_profile,
)
from orange_core.points.states import (
    ACTIVE_WORK_STATUSES,
    PRE_VERIFICATION_STATUSES,
    Action,
    InvalidTransition,
    PointStatus,
    Stage,
    plan_transition,
)
from orange_core.points.views import remove_views, slugify
from orange_core.shared_types import (
    VERDICT_ORDER,
    Dimension,
    EvidenceType,
    Origin,
    RigorItem,
    VenueVerdict,
    VerdictLevel,
    WorkRef,
)

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.config import ProjectConfig
    from orange_core.points.experiment_evidence import EvidenceRequest
    from orange_core.points.views import SyncResult
    from orange_core.workspace import Workspace

__all__ = [
    "EvidenceMetricUnknown",
    "EvidencePreview",
    "EvidenceRunsRefused",
    "EvidenceSplitAmbiguous",
    "FieldNotEditable",
    "FixRefused",
    "InvalidFlag",
    "InvalidScore",
    "NegativeMemoryItem",
    "PointDraft",
    "PointNotFound",
    "PointReviseRefused",
    "PointService",
    "ProfileResolver",
    "PurgeNotConfirmed",
    "RatingChanged",
    "RatingRefused",
    "ScoreReviewRefused",
    "UnverifiedReference",
    "UpgradeExperimentMissing",
    "project_target",
    "revise_refusal_reason",
    "single_line",
    "title_from_idea",
]

log = logging.getLogger(__name__)

ProfileResolver = Callable[[str], str]
"""Target (venue / tier profile) id → weight profile name (``top`` / ``standard`` / ``entry``)."""

SortKey = Literal["primary_score", "created", "updated"]

#: Edits of these fields after verification invalidate the verification (flag ``stale``).
_SUBSTANTIVE_FIELDS = frozenset({"problem", "hypothesis", "method", "validation"})
#: Statuses (after resolving ``archived`` to what a restore would give) without a verification at
#: stake: an edit of their text does not make anything stale.
_NO_VERIFICATION_AT_STAKE = frozenset(
    {PointStatus.DRAFT, PointStatus.CANDIDATE, PointStatus.UNVERIFIED, PointStatus.QUEUED, PointStatus.ARCHIVED}
)
_TITLE_MAX = 120
#: Actions that queue a point for a verification (a stale flag is cleared by them).
_REVERIFY_ACTIONS = frozenset({Action.ENQUEUE, Action.REQUEST_VERIFY, Action.RETRY, Action.RECHECK})
#: What the "verify" button does in each status (``request_verification``; the REST ``verify`` action).
#: A draft maps to ``request_verify`` so that it is refused with the reason ``not_confirmed``.
VERIFY_ACTIONS: dict[PointStatus, Action] = {
    PointStatus.DRAFT: Action.REQUEST_VERIFY,
    PointStatus.CANDIDATE: Action.ENQUEUE,
    PointStatus.UNVERIFIED: Action.REQUEST_VERIFY,
    PointStatus.INCONCLUSIVE: Action.RETRY,
    PointStatus.VERIFIED: Action.RECHECK,
    PointStatus.BELOW_BAR: Action.RECHECK,
    PointStatus.REJECTED: Action.RECHECK,
}
#: Canonical work keys from a real literature lookup (shared_types.WorkRef).
_WORK_KEY_RE = re.compile(r"(doi|arxiv|openalex|dblp|pmid|openreview):\S+")


class PointNotFound(NotFoundError):
    code = "point.not_found"


class FieldNotEditable(ValidationFailed):
    """The patch touches fields that cannot be edited this way."""

    code = "point.field_not_editable"


class InvalidFlag(ValidationFailed):
    """Unknown flag, or ``needs_input`` (derived from inbox questions, never set directly)."""

    code = "point.invalid_flag"


class UnverifiedReference(ValidationFailed):
    """``closest_work`` / ``refuted_by`` cites a work that is not verified or whose key is not a
    ``doi:`` / ``arxiv:`` / ``openalex:`` / ``dblp:`` / ``pmid:`` / ``openreview:`` id (plan §5.3, §5.7)."""

    code = "point.unverified_reference"


class InvalidScore(ValidationFailed):
    """A score cites no evidence, or a pre-verification score has no judge panel (plan §5.3).
    ``details["problem"]`` is ``missing_evidence`` or ``missing_panel``."""

    code = "point.invalid_score"


class UpgradeExperimentMissing(ValidationFailed):
    """A reasoning verification is marked verified without the minimal experiment that would upgrade
    it to experiment-verified (plan §1.2, §5.3)."""

    code = "point.upgrade_experiment_missing"


class FixRefused(ConflictError):
    """Only to-do items from the current check can be marked done or reopened."""

    code = "point.fix_refused"


class ScoreReviewRefused(ConflictError):
    """:meth:`PointService.review_score` refused. ``details["reason"]``: ``not_scored`` (the dimension
    has no score), ``legacy_scores`` (scored under an older rubric: re-score first) or ``not_flagged``
    (only a score the judges disagreed on — flagged "needs human review" — is reviewed)."""

    code = "point.score_review_refused"


class PointReviseRefused(ConflictError):
    """On-demand revision (``--revise`` / ``VerifyParams.revise``) refused before any call is paid.

    ``details["reason"]`` is ``user_origin``, ``wrong_status``, ``hard_gate``,
    ``experiment_evidence`` or ``no_failed_review`` (localized as ``points.revise_error.<reason>``).
    """

    code = "point.revise_refused"

    def __init__(self, pid: str, reason: str, message: str | None = None) -> None:
        self.point_id = pid
        self.reason = reason
        super().__init__(
            message or f"research point {pid} cannot be revised ({reason})",
            details={"point_id": pid, "reason": reason},
        )


_REVISABLE_STATUSES = frozenset({PointStatus.REJECTED, PointStatus.INCONCLUSIVE, PointStatus.BELOW_BAR})


def revise_refusal_reason(point: ResearchPoint, *, allow_queued: bool = False) -> str | None:
    """Why ``point`` cannot be revised on demand (``None`` = eligible).

    Eligible: agent-origin point in ``rejected``, ``inconclusive`` or ``below_bar`` with a failed review or
    open fix, or ``verified`` with an open fix (also ``queued`` when ``allow_queued`` is True), no
    failed hard gate (novelty refuted, N < 2, F < 2, ethics block) and no valid recorded experiment
    evidence. A queued point whose revision is already pending verification (e.g. budget pause between
    revision and the second pass) is allowed when ``allow_queued`` is True so the job resumes verifying
    the revised card."""
    if point.origin is not Origin.AGENT:
        return "user_origin"
    if allow_queued and point.status is PointStatus.QUEUED and revision_pending(point):
        return None
    allowed = _REVISABLE_STATUSES | ({PointStatus.QUEUED} if allow_queued else frozenset())
    fixes = open_fixes(point.reasoning_check)
    if point.status not in allowed and not (point.status is PointStatus.VERIFIED and fixes):
        return "wrong_status"
    n = point.score_value(Dimension.N)
    f = point.score_value(Dimension.F)
    e = point.score_value(Dimension.E)
    if (
        point.refuted_by is not None
        or bool(point.ethics_block)
        or (n is not None and n < 2)
        or (f is not None and f < 2)
    ):
        return "hard_gate"
    ev_rec = point.experiment_evidence
    if (ev_rec is not None and ev_rec.valid) or (point.evidence_type is EvidenceType.EXPERIMENT and e == 0):
        return "experiment_evidence"
    if not fixes and not any(not r.passed for r in point.reasoning_reviews):
        return "no_failed_review"
    return None


class RatingRefused(ConflictError):
    """A draft has no card to rate yet."""

    code = "point.rating_refused"


class RatingChanged(ConflictError):
    """The research point is not the text that was rated any more; nothing was saved."""

    code = "point.rating_changed"


class PurgeNotConfirmed(ValidationFailed):
    """Deleting a point for good needs an explicit confirmation (``confirm: true``)."""

    code = "point.purge_not_confirmed"


class EvidenceRunsRefused(ValidationFailed):
    """Some named runs cannot be used as evidence for this point (design §2); nothing is computed.
    ``details``: ``point_id``, ``runs`` — ``[{"run", "reason"}]`` for every bad run, reason codes
    ``not_found``, ``other_point``, ``no_point``, ``void``, ``two_arms``, ``same_files``,
    ``unit_mismatch`` (``points.evidence.run_reason.<code>``)."""

    code = "point.evidence_runs_refused"


class EvidenceSplitAmbiguous(ValidationFailed):
    """The metric has values for several data splits and no split was chosen (``details.metric``,
    ``details.splits`` — ``""`` stands for no split). Modelled on
    :class:`~orange_core.results.errors.AmbiguousValues`."""

    code = "point.evidence_split_ambiguous"


class EvidenceMetricUnknown(ValidationFailed):
    """No named run has an entry of the metric and split (``details.metric``, ``details.available``
    — the sorted metric names of the named runs, at most 50). Catches typing errors."""

    code = "point.evidence_metric_unknown"


def single_line(text: str) -> str:
    """``text`` with all whitespace runs (newlines included) collapsed to one space, stripped. Titles
    are always stored in this form (they are rendered as a single Markdown heading line)."""
    return " ".join(text.split())


def project_target(config: ProjectConfig) -> str | None:
    """The target of the project: the first ``primary`` one of ``orange.toml`` (the first without priorities)."""
    targets = config.venues.targets
    chosen = [t for t in targets if t.priority == "primary"] or targets
    return chosen[0].id if chosen else None


def _check_work_refs(field: str, refs: Iterable[WorkRef | None]) -> None:
    """Raise :class:`UnverifiedReference` unless every ref is verified and has a canonical key."""
    bad = [
        ref.key for ref in refs if ref is not None and not (ref.verified and _WORK_KEY_RE.fullmatch(ref.key))
    ]
    if bad:
        raise UnverifiedReference(
            f"{field} may only cite verified DOI / arXiv / OpenAlex / DBLP / PubMed / OpenReview works; "
            "rejected: " + ", ".join(repr(k) for k in bad),
            details={"field": field, "keys": bad},
        )


class PointDraft(BaseModel):
    """Card fields of a new agent-generated point (``create_candidate``)."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1)
    problem: str = ""
    hypothesis: str = ""
    motivation: str = ""
    closest_work: list[WorkRef] = Field(default_factory=list)
    claimed_delta: str = ""
    method: str = ""
    validation: ValidationPlan = Field(default_factory=ValidationPlan)
    resources: Resources = Field(default_factory=Resources)
    risks: list[str] = Field(default_factory=list)
    direction_id: str | None = None
    refuted_by: WorkRef | None = None
    ethics_block: str | None = None

    @field_validator("title")
    @classmethod
    def _one_line_title(cls, value: str) -> str:
        value = single_line(value)
        if not value:
            raise ValueError("the title cannot be empty")
        return value


class NegativeMemoryItem(BaseModel):
    """An archived negative point, for de-duplicating new ideas (plan §5.5)."""

    id: str
    title: str
    hypothesis: str
    reason: str | None = None
    origin: Origin
    status: PointStatus
    """``archived`` (negative memory) or ``rejected`` (``include_rejected=True``)."""
    by_user: bool = False
    """The user does not want it: the last archive action was the user's ("never suggest again"), or the user
    rated it "not worth it" (:func:`orange_core.points.ratings.unwanted`)."""
    at_seq: int = 0
    """``seq`` of the event that archived it (0: not archived)."""


class EvidencePreview(BaseModel):
    """What recording experiment evidence would do (:meth:`PointService.preview_evidence`); writes
    nothing (design §5). ``status_to`` equals ``status_from`` when the status does not change."""

    evidence: ExperimentEvidence
    status_from: PointStatus
    status_to: PointStatus
    conclusion: CardConclusion
    """The card conclusion after the recording."""
    revision: int
    """The point's revision the preview was computed from (``expected_revision`` of the recording)."""
    plan_seq: int
    """The same for what the experiment plan says (``plan_seq`` of the recording)."""
    point: ResearchPoint
    """The simulated point after the recording."""


def title_from_idea(idea: str) -> str:
    """The title a user's point gets when the user typed none: the idea's first line, shortened."""
    first = next((line.strip() for line in idea.splitlines() if line.strip()), "")
    first = single_line(first)
    return first if len(first) <= _TITLE_MAX else first[: _TITLE_MAX - 1].rstrip() + "…"


_title_from = title_from_idea


def _validation_failed(exc: ValidationError, what: str) -> ValidationFailed:
    errors = [
        {"loc": ".".join(str(p) for p in err["loc"]), "msg": err["msg"]}
        for err in exc.errors(include_url=False)
    ]
    return ValidationFailed(
        f"invalid {what}: " + "; ".join(f"{e['loc']}: {e['msg']}" for e in errors), details={"errors": errors}
    )


def _checked_score(dim: Dimension, value: DimensionScore | Mapping[str, Any]) -> DimensionScore:
    """Apply the §5.3 score rules to one score (see the module docstring)."""
    try:
        score = DimensionScore.model_validate(value)
    except ValidationError as exc:
        raise _validation_failed(exc, f"score {dim.value}") from exc
    evidence = [item.strip() for item in score.evidence if item.strip()]
    if not evidence:
        raise InvalidScore(
            f"score {dim.value} cites no evidence",
            details={"dimension": dim.value, "problem": "missing_evidence"},
        )
    if score.judges:
        variants = 2 if any(j.prompt_ref for j in score.judges) else 1
        try:
            validate_panel(score.judges, min_prompt_variants=variants)
        except InvalidPanel as exc:
            exc.details["dimension"] = dim.value
            raise
        # Mean, disagreement and the human-review flag are always recomputed from the panel.
        return aggregate_judges(score.judges, evidence)
    if dim is not Dimension.E:
        # E may be measured directly from the MVE runs (its evidence names them); every
        # pre-verification dimension is judged by a panel.
        raise InvalidScore(
            f"score {dim.value} has no judge panel",
            details={"dimension": dim.value, "problem": "missing_panel"},
        )
    return score.model_copy(update={"evidence": evidence})


def _scores_json(scores: Mapping[Dimension | str, DimensionScore | Mapping[str, Any]]) -> dict[str, Any]:
    """Validated JSON form of a ``{dimension: score}`` mapping; raises ValidationFailed
    (:class:`InvalidScore` / :class:`~orange_core.points.scoring.InvalidPanel` for rule violations)."""
    out: dict[str, Any] = {}
    for key, value in scores.items():
        try:
            dim = Dimension(key)
        except ValueError:
            raise ValidationFailed(
                f"unknown score dimension {key!r}", details={"dimension": str(key)}
            ) from None
        out[dim.value] = _checked_score(dim, value).model_dump(mode="json")
    return out


class PointService:
    """Commands and queries over the research points of one workspace.

    ``profile_for`` maps a target id to its weight profile; by default the workspace's venue profiles
    decide (:func:`orange_core.venues.weights.workspace_weight_profiles`), so every caller concludes alike.
    """

    def __init__(self, workspace: Workspace, *, profile_for: ProfileResolver | None = None) -> None:
        self.ws = workspace
        if profile_for is None:
            from orange_core.venues.weights import workspace_weight_profiles  # venues reads points too

            profile_for = workspace_weight_profiles(workspace)
        self._profile_for = profile_for

    # ========================================================================================
    # reading
    # ========================================================================================
    @property
    def _state(self) -> PointsState:
        return self.ws.state.points

    def _require(self, pid: str) -> ResearchPoint:
        point = self._state.get(pid)
        if point is None:
            raise PointNotFound(f"research point {pid} does not exist", details={"point_id": pid})
        return point

    def get(self, pid: str) -> ResearchPoint:
        """A copy of the point; raises :class:`PointNotFound`."""
        return self._require(pid).model_copy(deep=True)

    def exists(self, pid: str) -> bool:
        return pid in self._state

    def all(self) -> builtins.list[ResearchPoint]:
        """Copies of every point (archived included), in id order."""
        return [p.model_copy(deep=True) for _, p in sorted(builtins.list(self._state.points.items()))]

    # --- scores -------------------------------------------------------------------------------
    def primary_target(self, point: ResearchPoint) -> str | None:
        """The target the list is sorted by: the point's confirmed primary venue, else the venue the
        user gave when adding it, else the first ``primary`` target of ``orange.toml`` (or the first
        target when no priorities are set)."""
        if point.primary_venue:
            return point.primary_venue
        if point.user_inputs is not None and point.user_inputs.venue:
            return point.user_inputs.venue
        return project_target(self.ws.config)

    def composite_for(self, point: ResearchPoint, target_id: str | None) -> float | None:
        """Composite 0–100 under the weights of ``target_id``'s profile (``standard`` without a
        target); ``None`` when unscored or the scores are legacy."""
        scores = ranking_scores(point)
        if not scores:
            return None
        profile = self._profile_for(target_id) if target_id else "standard"
        try:
            weights = weights_for_profile(profile, post_verification=Dimension.E in scores)
        except KeyError:
            log.warning("unknown weight profile %r for target %r; using 'standard'", profile, target_id)
            weights = weights_for_profile("standard", post_verification=Dimension.E in scores)
        return composite(scores, weights)

    def primary_score(self, point: ResearchPoint) -> float | None:
        return self.composite_for(point, self.primary_target(point))

    def composites(self, point: ResearchPoint) -> dict[str, float | None]:
        """Composite per configured target (plan §5.3.1: every target with its own weights)."""
        ids = [t.id for t in self.ws.config.venues.targets]
        primary = self.primary_target(point)
        if primary and primary not in ids:
            ids.insert(0, primary)
        return {tid: self.composite_for(point, tid) for tid in ids}

    def conclusion_for(self, point: ResearchPoint) -> CardConclusion:
        """The card conclusion of ``point`` under the current configuration."""
        target = self.primary_target(point)
        return build_conclusion(point, self.composite_for(point, target), primary_target=target)

    # --- lists --------------------------------------------------------------------------------
    def _target_rank(self) -> dict[str, int]:
        order = {"primary": 0, "secondary": 1, "fallback": 2}
        targets = self.ws.config.venues.targets
        ranked = sorted(range(len(targets)), key=lambda i: (order.get(targets[i].priority, 3), i))
        return {targets[i].id: n for n, i in enumerate(ranked)}

    def summary(self, point: ResearchPoint) -> PointSummary:
        """List row of ``point``."""
        threshold = VERDICT_ORDER[VerdictLevel(self.ws.config.venues.save_threshold)]
        rank = self._target_rank()
        reached = [
            v
            for v in point.venue_fit
            if VERDICT_ORDER[v.level] >= threshold and v.target_id not in point.outdated_verdicts
        ]
        best: VenueVerdict | None = None
        if reached:
            best = max(reached, key=lambda v: (VERDICT_ORDER[v.level], -rank.get(v.target_id, len(rank))))
        target = self.primary_target(point)
        return PointSummary(
            id=point.id,
            slug=point.slug,
            title=point.title,
            origin=point.origin,
            status=point.status,
            stage=point.stage,
            evidence_type=point.evidence_type,
            conclusion=point.conclusion.value if point.conclusion else None,
            primary_target=target,
            primary_score=self.composite_for(point, target),
            passes_gates=passes_ranking_gates(point),
            legacy_scores=is_legacy(point),
            best_target=best.target_id if best else None,
            best_level=best.level if best else None,
            cost_usd=point.cost_usd,
            pinned=point.pinned,
            needs_input=point.flags.needs_input,
            paused=point.flags.paused,
            failed=point.flags.failed,
            open_fixes=len(open_fixes(point.reasoning_check)) if point.reasoning_check else None,
            earlier_review_rule=earlier_review_rule(point),
            stale=point.flags.stale,
            revision_pending=revision_pending(point),
            check_outdated=check_outdated(point),
            negative_memory=point.negative_memory,
            revision=point.revision,
            created_at=point.created_at,
            updated_at=point.updated_at,
        )

    def list(
        self,
        status: PointStatus | str | Iterable[PointStatus | str] | None = None,
        origin: Origin | str | None = None,
        include_archived: bool = False,
        sort: SortKey = "primary_score",
    ) -> builtins.list[PointSummary]:
        """Point summaries. Archived points are left out unless ``include_archived`` or ``status``
        asks for them. Pinned points come first; then ``sort``: ``primary_score`` (hard gates
        first, then the composite descending; unscored / legacy last), ``created`` (oldest first)
        or ``updated`` (newest first). Raises ValidationFailed for an unknown status / origin."""
        statuses: set[PointStatus] | None = None
        if status is not None:
            raw = [status] if isinstance(status, str) else builtins.list(status)
            try:
                statuses = {PointStatus(s) for s in raw}
            except ValueError:
                raise ValidationFailed(
                    f"unknown point status in {raw!r}", details={"status": [str(s) for s in raw]}
                ) from None
        try:
            wanted_origin = Origin(origin) if origin is not None else None
        except ValueError:
            raise ValidationFailed(f"unknown origin {origin!r}", details={"origin": str(origin)}) from None
        rows: builtins.list[PointSummary] = []
        for point in builtins.list(self._state.points.values()):
            if statuses is not None and point.status not in statuses:
                continue
            if statuses is None and point.is_archived and not include_archived:
                continue
            if wanted_origin is not None and point.origin is not wanted_origin:
                continue
            rows.append(self.summary(point))
        if sort == "primary_score":
            rows.sort(
                key=lambda r: (r.primary_score is None, not r.passes_gates, -(r.primary_score or 0.0), r.id)
            )
        elif sort == "created":
            rows.sort(key=lambda r: r.id)
        elif sort == "updated":
            rows.sort(key=lambda r: r.id, reverse=True)
            rows.sort(key=lambda r: r.updated_at.timestamp() if r.updated_at else 0.0, reverse=True)
        else:
            raise ValidationFailed(f"unknown sort {sort!r}", details={"sort": sort})
        rows.sort(key=lambda r: not r.pinned)  # stable: pinned first, order kept within groups
        return rows

    def negative_memory(self, *, include_rejected: bool = False) -> builtins.list[NegativeMemoryItem]:
        """Archived negative-memory points (title, hypothesis, reason) for de-duplication — every
        archived point flagged as negative memory or archived from ``rejected`` / ``below_bar``
        (plan §5.5: every failed attempt is remembered); with ``include_rejected`` also points
        currently ``rejected``. ``reason`` is always a code, never what the user typed: the reason a
        point was rejected for, else the one Orange archived it for (``None`` with ``by_user``)."""
        items: builtins.list[NegativeMemoryItem] = []
        failed = (PointStatus.REJECTED, PointStatus.BELOW_BAR)
        for pid in sorted(self._state.points):
            point = self._state.points[pid]
            archived_failure = point.is_archived and point.archived_from in failed
            negative = point.is_archived and (point.negative_memory or archived_failure)
            rejected = include_rejected and point.status is PointStatus.REJECTED
            if not (negative or rejected):
                continue
            archiving = last_archiving(point)
            by_user = unwanted(self.ws.state, point)
            reason = None if by_user else point.archive_reason
            if (rejected or point.archived_from is PointStatus.REJECTED) and point.conclusion is not None:
                reason = point.conclusion.reason_key.rsplit(".", 1)[-1]
            items.append(
                NegativeMemoryItem(
                    id=point.id,
                    title=point.title,
                    hypothesis=point.hypothesis,
                    reason=reason,
                    origin=point.origin,
                    status=point.status,
                    by_user=by_user,
                    at_seq=(archiving.seq or 0) if archiving is not None else 0,
                )
            )
        return items

    def priority_key(self, point: ResearchPoint) -> tuple[int, int, int, float, str]:
        """Sort key (ascending) for scheduling: pinned first; selected > user-added > agent; then
        points passing the hard gates; then primary score (higher first); then id."""
        if point.status in ACTIVE_WORK_STATUSES:
            group = 0
        elif point.origin is Origin.USER:
            group = 1
        else:
            group = 2
        gates = 0 if passes_ranking_gates(point) else 1
        score = self.primary_score(point)
        return (0 if point.pinned else 1, group, gates, -(score if score is not None else -1.0), point.id)

    def verification_queue(self) -> builtins.list[ResearchPoint]:
        """Queued points that may start verifying now (no open blocking question, not paused), in
        scheduling order."""
        ready = [
            p
            for p in builtins.list(self._state.points.values())
            if p.status is PointStatus.QUEUED and not p.flags.needs_input and not p.flags.paused
        ]
        ready.sort(key=self.priority_key)
        return [p.model_copy(deep=True) for p in ready]

    # ========================================================================================
    # writing — helpers
    # ========================================================================================
    def _replayed(self, idem: str | None) -> Event | None:
        return self.ws.events.get_by_idem(idem) if idem else None

    @staticmethod
    def _check_revision(point: ResearchPoint, expected: int | None) -> None:
        if expected is not None and expected != point.revision:
            raise ConflictError(
                f"research point {point.id} changed (revision {point.revision}, expected {expected})",
                details={"point_id": point.id, "revision": point.revision, "expected_revision": expected},
            )

    @staticmethod
    def _idems(events: Sequence[NewEvent], idem: str | None) -> None:
        if not idem:
            return
        for n, event in enumerate(events):
            event.idem = idem if n == 0 else f"{idem}:{n}"

    def _after(self, events: Iterable[NewEvent]) -> PointsState:
        """The state after ``events``, numbered as the log will number them: whether a revision was
        checked is told from the order of the numbers."""
        return simulate(self._state, events, ts=utcnow(), first_seq=self.ws.events.last_seq + 1)

    def _commit(self, events: builtins.list[NewEvent], idem: str | None = None) -> builtins.list[Event]:
        """Attach idempotency keys and the post-change card conclusions, then commit (one batch)."""
        if not events:
            return []
        self._idems(events, idem)
        purged = {e.subject for e in events if e.type == ev.PURGED}
        last: dict[str, NewEvent] = {}
        for event in events:
            if event.type.startswith("point.") and event.subject and event.subject not in purged:
                last[event.subject] = event
        after = self._after(events)
        for pid, event in last.items():
            point = after.get(pid)
            if point is None:
                continue
            conclusion = self.conclusion_for(point)
            if point.conclusion != conclusion:
                event.data["conclusion"] = conclusion.model_dump(mode="json")
        return self.ws.commit(events)

    @staticmethod
    def _event(type_: str, pid: str, actor: Actor, data: dict[str, Any] | None = None) -> NewEvent:
        return NewEvent(type=type_, actor=actor, subject=pid, data=data or {})

    @staticmethod
    def _transition_data(
        point: ResearchPoint, action: Action, to: PointStatus, reason: str | None, **extra: Any
    ) -> dict[str, Any]:
        data: dict[str, Any] = {"action": action.value, "from": point.status.value, "to": to.value}
        if reason:
            data["reason"] = reason
        data.update({k: v for k, v in extra.items() if v is not None})
        return data

    def _validated_patch(
        self, point: ResearchPoint, patch: Mapping[str, Any], allowed: frozenset[str]
    ) -> dict[str, Any]:
        """JSON-ready patch of the fields that actually change; raises on unknown / invalid fields."""
        bad = sorted(set(patch) - allowed)
        if bad:
            raise FieldNotEditable(
                f"fields cannot be edited: {', '.join(bad)}",
                details={"fields": bad, "editable": sorted(allowed)},
            )
        if isinstance(patch.get("title"), str):
            patch = {**patch, "title": single_line(patch["title"])}
        trial = point.model_copy(deep=True)
        try:
            for name, value in patch.items():
                trial.__pydantic_validator__.validate_assignment(trial, name, value)
        except ValidationError as exc:
            raise _validation_failed(exc, "point patch") from exc
        if "title" in patch and not trial.title.strip():
            raise ValidationFailed("the title cannot be empty", details={"fields": ["title"]})
        if "closest_work" in patch:
            _check_work_refs("closest_work", trial.closest_work)
        if "refuted_by" in patch:
            _check_work_refs("refuted_by", [trial.refuted_by])
        before = point.model_dump(mode="json", include=set(patch))
        after = trial.model_dump(mode="json", include=set(patch))
        return {name: after[name] for name in patch if after[name] != before[name]}

    # ========================================================================================
    # creating
    # ========================================================================================
    def add_user_point(
        self,
        idea: str,
        *,
        title: str | None = None,
        hypothesis: str | None = None,
        method: str | None = None,
        dataset: str | None = None,
        datasets: Iterable[str] = (),
        papers: Iterable[str] = (),
        pdfs: Iterable[ReferencePdf] = (),
        venue: str | None = None,
        direction_id: str | None = None,
        draft: bool = False,
        source: ImportOrigin | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Add a point the user typed (plan §5.2.1): origin ``user``, status ``unverified``; with
        ``[points] verify_mode = "auto"`` it is queued for verification right away.

        ``draft=True``: the point starts as a card **draft** (status ``draft``, never queued): Orange
        completes the card (the ``draft`` job) and the user confirms it (:meth:`confirm`), which makes it
        ``unverified``. ``dataset`` and ``datasets`` both end up in ``resources.datasets``; ``pdfs`` are
        stored copies of supplied PDFs; ``source`` marks a point imported from notes or a PDF."""
        idea = idea.strip()
        if not idea:
            raise ValidationFailed("the idea must not be empty", details={"fields": ["idea"]})
        actor = actor or Actor.user()
        given_title = single_line(title or "") or None
        title = given_title or _title_from(idea)
        dataset_names = list(dict.fromkeys(d.strip() for d in (dataset, *datasets) if d and d.strip()))
        papers = list(dict.fromkeys(p.strip() for p in papers if p and p.strip()))
        pdf_list = list({pdf.path: pdf for pdf in pdfs}.values())
        card: dict[str, Any] = {
            "origin": Origin.USER.value,
            "status": (PointStatus.DRAFT if draft else PointStatus.UNVERIFIED).value,
            "title": title,
            "slug": slugify(title),
            "problem": idea,
            "hypothesis": (hypothesis or "").strip(),
            "method": (method or "").strip(),
            "direction_id": direction_id,
            "resources": {"datasets": dataset_names},
            "draft": {} if draft else None,
            "user_inputs": UserInputs(
                idea=idea,
                title=given_title,
                hypothesis=hypothesis,
                method=method,
                dataset=dataset,
                datasets=dataset_names,
                papers=papers,
                pdfs=pdf_list,
                venue=venue,
                source=source,
            ).model_dump(mode="json"),
        }
        with self.ws.transaction():
            prior = self._replayed(idem)
            if prior is not None and prior.subject:
                return self.get(prior.subject)
            pid = self.ws.allocate_display_id("P")
            point = self._new_point(pid, card)
            events = [
                self._event(ev.CREATED, pid, actor, {"display_id": pid, "point": self._card_json(point)})
            ]
            if not draft:
                events += self._auto_queue(point)
            self._commit(events, idem)
        return self.get(pid)

    def _auto_queue(self, point: ResearchPoint) -> builtins.list[NewEvent]:
        """With ``[points] verify_mode = "auto"``: the transition that queues a user point right away
        (reason ``verify_mode_auto``: the server's AutoVerifier starts a verify job for it)."""
        if self.ws.config.points.verify_mode != "auto":
            return []
        to = plan_transition(point.status, Action.REQUEST_VERIFY).status
        return [
            self._event(
                ev.TRANSITIONED,
                point.id,
                Actor.system("points"),
                self._transition_data(point, Action.REQUEST_VERIFY, to, "verify_mode_auto"),
            )
        ]

    def confirm(
        self,
        pid: str,
        *,
        patch: Mapping[str, Any] | None = None,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """The user confirms the card draft of a point (plan §5.2.1): ``draft`` → ``unverified``, with
        the edits of ``patch`` (:data:`~orange_core.points.model.EDITABLE_FIELDS`) applied first; with
        ``[points] verify_mode = "auto"`` the point is queued right away (reason ``verify_mode_auto``,
        as when a point is added). One batch of events. Raises
        :class:`~orange_core.errors.ConflictError` for a stale ``expected_revision`` and
        :class:`~orange_core.points.states.InvalidTransition` when the point is not a draft."""
        actor = actor or Actor.user()
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            to = plan_transition(point.status, Action.CONFIRM, origin=point.origin).status
            clean = self._validated_patch(point, patch or {}, EDITABLE_FIELDS)
            events: builtins.list[NewEvent] = []
            if clean:
                events.append(self._event(ev.UPDATED, pid, actor, {"patch": clean}))
            events.append(
                self._event(ev.TRANSITIONED, pid, actor, self._transition_data(point, Action.CONFIRM, to, None))
            )
            events += self._auto_queue(point.model_copy(update={"status": to}))
            self._commit(events, idem)
        return self.get(pid)

    def create_candidate(
        self,
        draft: PointDraft | Mapping[str, Any] | None = None,
        *,
        scores: Mapping[Dimension | str, DimensionScore | Mapping[str, Any]] | None = None,
        rubric_version: str = RUBRIC_VERSION,
        provenance: Provenance | Mapping[str, Any] | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
        **fields: Any,
    ) -> ResearchPoint:
        """Create an agent-generated point (origin ``agent``, status ``candidate``) with its
        pre-verification scores. Card fields come from ``draft`` and/or keyword arguments."""
        raw = draft.model_dump() if isinstance(draft, PointDraft) else dict(draft or {})
        raw.update(fields)
        try:
            card = PointDraft.model_validate(raw)
        except ValidationError as exc:
            raise _validation_failed(exc, "research point") from exc
        _check_work_refs("closest_work", card.closest_work)
        _check_work_refs("refuted_by", [card.refuted_by])
        data: dict[str, Any] = card.model_dump(mode="json")
        try:
            prov = Provenance.model_validate(provenance or {}).model_dump(mode="json")
        except ValidationError as exc:
            raise _validation_failed(exc, "provenance") from exc
        data.update(
            origin=Origin.AGENT.value,
            status=PointStatus.CANDIDATE.value,
            slug=slugify(card.title),
            scores=_scores_json(scores or {}),
            rubric_version=rubric_version if scores else None,
            provenance=prov,
        )
        actor = actor or Actor.agent("explorer")
        with self.ws.transaction():
            prior = self._replayed(idem)
            if prior is not None and prior.subject:
                return self.get(prior.subject)
            pid = self.ws.allocate_display_id("P")
            point = self._new_point(pid, data)
            self._commit(
                [self._event(ev.CREATED, pid, actor, {"display_id": pid, "point": self._card_json(point)})],
                idem,
            )
        return self.get(pid)

    @staticmethod
    def _new_point(pid: str, card: Mapping[str, Any]) -> ResearchPoint:
        try:
            return ResearchPoint.model_validate({**card, "id": pid})
        except ValidationError as exc:
            raise _validation_failed(exc, "research point") from exc

    @staticmethod
    def _card_json(point: ResearchPoint) -> dict[str, Any]:
        return point.model_dump(
            mode="json",
            exclude={
                "id",
                "history",
                "created_at",
                "updated_at",
                "revision",
                "conclusion",
                "flags",
                "cost_usd",
                "experiment_evidence",
                "outdated_verdicts",
                "outdated_reasons",
                "held_back",
                "ratings",
            },
        )

    # ========================================================================================
    # state machine
    # ========================================================================================
    def transition(
        self,
        pid: str,
        action: Action | str,
        *,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        reason: str | None = None,
        idem: str | None = None,
        outcome: PointStatus | str | None = None,
        direction_confirmed: bool = False,
        primary_venue: str | None = None,
        stage: Stage | str | None = None,
        negative_memory: bool = False,
        evidence_type: EvidenceType | str | None = None,
        revise: bool = False,
        queued_from: PointStatus | str | None = None,
        restore_stale: bool = False,
        stale_reasons: Sequence[str] = (),
    ) -> ResearchPoint | None:
        """Apply a state-machine action (plan §5.2); raises :class:`InvalidTransition`.

        ``archive`` / ``age_out`` / ``restore`` / ``purge`` / ``finish_verify`` are delegated to
        :meth:`archive` / :meth:`restore` / :meth:`purge` / :meth:`finish_verification`. Guards
        (flags, origin, stage, archived_from) always come from the point itself.
        """
        actor = actor or Actor.system("points")
        try:
            action = Action(action)
        except ValueError:
            point = self._require(pid)
            raise InvalidTransition(point.status, str(action)) from None
        if action is Action.ARCHIVE:
            return self.archive(
                pid,
                reason,
                negative_memory=negative_memory,
                expected_revision=expected_revision,
                actor=actor,
                idem=idem,
            )
        if action is Action.AGE_OUT:
            return self._archive(
                pid, reason or "aged_out", True, expected_revision, actor, idem, Action.AGE_OUT
            )
        if action is Action.RESTORE:
            return self.restore(
                pid, reason=reason, expected_revision=expected_revision, actor=actor, idem=idem
            )
        if action is Action.PURGE:
            return self.purge(pid, expected_revision=expected_revision, actor=actor, idem=idem)
        if action is Action.FINISH_VERIFY:
            if outcome is None:
                point = self._require(pid)
                raise InvalidTransition(point.status, action, "missing_outcome")
            return self.finish_verification(
                pid,
                outcome,
                evidence_type=evidence_type,
                reason=reason,
                expected_revision=expected_revision,
                actor=actor,
                idem=idem,
            )
        if action is Action.APPLY_EVIDENCE:
            # internal: only record_evidence applies it, never the generic action route
            point = self._require(pid)
            raise InvalidTransition(point.status, action, "not_allowed")
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            result = plan_transition(
                point.status,
                action,
                origin=point.origin,
                current_stage=point.stage,
                archived_from=point.archived_from,
                needs_input=point.flags.needs_input,
                paused=point.flags.paused,
                stale=verdict_outdated(point),
                revise=revise,
                revision_pending=revision_pending(point),
                revision_unchecked=revision_unchecked(point),
                queued_from=queued_from,
                direction_confirmed=direction_confirmed,
                primary_venue=primary_venue,
                stage=stage,
                reason=reason,
            )
            data = self._transition_data(
                point,
                action,
                result.status,
                reason,
                primary_venue=primary_venue if action is Action.SELECT else None,
            )
            if result.stage_changed:
                data["stage"] = result.stage.value if result.stage else None
            events = [self._event(ev.TRANSITIONED, pid, actor, data)]
            if point.flags.stale and action in _REVERIFY_ACTIONS:
                # queued for a (new) verification of the current text: nothing is left to re-check;
                # an edit while it is verified flags it again
                events.append(
                    self._event(ev.FLAGGED, pid, actor, {"flag": PointFlag.STALE.value, "value": False})
                )
            if action is Action.DEQUEUE and (restore_stale or stale_reasons):
                # undo the stale clearing that accompanied queuing (e.g. a cancelled verify job)
                reasons = [r for r in dict.fromkeys(stale_reasons) if isinstance(r, str) and r]
                if reasons:
                    for stale_reason in reasons:
                        if not (point.flags.stale and stale_reason in point.flags.stale_reasons):
                            events.append(
                                self._event(
                                    ev.FLAGGED,
                                    pid,
                                    actor,
                                    {"flag": PointFlag.STALE.value, "value": True, "reason": stale_reason},
                                )
                            )
                elif restore_stale and not point.flags.stale:
                    events.append(
                        self._event(ev.FLAGGED, pid, actor, {"flag": PointFlag.STALE.value, "value": True})
                    )
            self._commit(events, idem)
        return self.get(pid)

    def check_revisable(self, pid: str, *, allow_queued: bool = False) -> ResearchPoint:
        """Return ``pid`` if it may be revised on demand; else raise :class:`PointReviseRefused`."""
        point = self._require(pid)
        reason = revise_refusal_reason(point, allow_queued=allow_queued)
        if reason is not None:
            raise PointReviseRefused(pid, reason)
        return point

    def request_verification(
        self,
        pid: str,
        *,
        actor: Actor | None = None,
        reason: str | None = None,
        idem: str | None = None,
        revise: bool = False,
    ) -> ResearchPoint:
        """The "verify" button: ``enqueue`` (candidate), ``request_verify`` (unverified), ``retry``
        (inconclusive) or ``recheck`` (verified / below_bar / rejected, when stale or under the earlier rule,
        or with ``revise=True`` for an eligible concluded point). A point already queued /
        verifying is returned unchanged."""
        point = self._require(pid)
        if revise:
            self.check_revisable(pid, allow_queued=True)
        action = VERIFY_ACTIONS.get(point.status)
        if action is None:
            if point.status in (PointStatus.QUEUED, PointStatus.VERIFYING):
                return self.get(pid)
            raise InvalidTransition(point.status, Action.REQUEST_VERIFY)
        return self.transition(
            pid, action, actor=actor or Actor.user(), reason=reason, idem=idem, revise=revise
        )

    def finish_verification(
        self,
        pid: str,
        outcome: PointStatus | str,
        *,
        evidence_type: EvidenceType | str | None = None,
        scores: Mapping[Dimension | str, DimensionScore | Mapping[str, Any]] | None = None,
        rubric_version: str = RUBRIC_VERSION,
        rigor: Mapping[RigorItem | str, bool | None] | None = None,
        verdicts: Sequence[VenueVerdict | Mapping[str, Any]] | None = None,
        reasoning_reviews: Sequence[ReasoningReview | Mapping[str, Any]] | None = None,
        reasoning_check: ReasoningCheck | Mapping[str, Any] | None = None,
        refuted_by: WorkRef | Mapping[str, Any] | None = None,
        ethics_block: str | None = None,
        upgrade_experiment: str | None = None,
        reason: str | None = None,
        archive_below_bar: bool = True,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Record the verification results and move ``verifying`` → ``outcome`` in one batch.

        Optional results recorded first: ``scores`` (typically E) + ``rigor``, ``verdicts``,
        ``reasoning_reviews`` with their ``reasoning_check``, ``refuted_by``, ``ethics_block``, ``upgrade_experiment`` (stored in
        ``validation.upgrade_experiment``). ``verified`` with evidence type ``reasoning`` (given here or
        already on the point) requires an upgrade experiment, given here or already in the plan
        (:class:`UpgradeExperimentMissing`). An agent-generated point that ends ``below_bar`` is
        archived as negative memory right away (plan §5.2), except when restoring a verdict after
        an unsuccessful revision (``archive_below_bar=False``). User points stay visible.
        """
        actor = actor or Actor.agent("verifier")
        try:
            kind = EvidenceType(evidence_type) if evidence_type else None
        except ValueError:
            raise ValidationFailed(
                f"unknown evidence type {evidence_type!r}", details={"evidence_type": str(evidence_type)}
            ) from None
        upgrade = (upgrade_experiment or "").strip()
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            to = plan_transition(point.status, Action.FINISH_VERIFY, outcome=outcome).status
            if (
                to is PointStatus.VERIFIED
                and (kind or point.evidence_type) is EvidenceType.REASONING
                and not (upgrade or point.validation.upgrade_experiment.strip())
            ):
                raise UpgradeExperimentMissing(
                    f"research point {pid}: a reasoning verification needs the minimal experiment that "
                    "would upgrade it to experiment-verified",
                    details={"point_id": pid, "fields": ["upgrade_experiment"]},
                )
            events: builtins.list[NewEvent] = []
            patch: dict[str, Any] = {}
            if reasoning_reviews is not None:
                patch["reasoning_reviews"] = reasoning_reviews
                if reasoning_check is not None or point.reasoning_check is not None:
                    patch["reasoning_check"] = reasoning_check
            if refuted_by is not None:
                patch["refuted_by"] = refuted_by
            if ethics_block is not None:
                patch["ethics_block"] = ethics_block
            if upgrade:
                patch["validation"] = {
                    **point.validation.model_dump(mode="json"),
                    "upgrade_experiment": upgrade,
                }
            if patch:
                clean = self._validated_patch(point, patch, PATCHABLE_FIELDS)
                if clean:
                    events.append(self._event(ev.UPDATED, pid, actor, {"patch": clean}))
            if scores or rigor:
                events.append(self._scored_event(pid, scores or {}, rubric_version, rigor, actor))
            if verdicts:
                events.append(self._verdicts_event(pid, verdicts, actor))
            events.append(
                self._event(
                    ev.TRANSITIONED,
                    pid,
                    actor,
                    self._transition_data(
                        point, Action.FINISH_VERIFY, to, reason, evidence_type=kind.value if kind else None
                    ),
                )
            )
            if archive_below_bar and to is PointStatus.BELOW_BAR and point.origin is Origin.AGENT:
                plan_transition(to, Action.ARCHIVE)
                events.append(
                    self._event(
                        ev.ARCHIVED,
                        pid,
                        Actor.system("points"),
                        {
                            "action": Action.ARCHIVE.value,
                            "from": to.value,
                            "reason": "below_bar",
                            "negative_memory": True,
                        },
                    )
                )
            self._commit(events, idem)
        return self.get(pid)

    def archive(
        self,
        pid: str,
        reason: str | None = None,
        *,
        negative_memory: bool = False,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Soft-delete (any status except archived). ``negative_memory`` keeps it for de-duplication;
        a ``rejected`` / ``below_bar`` point always becomes negative memory (plan §5.5).

        Called by the user on an **archived** point with a ``reason`` or ``negative_memory=True`` it
        changes these two: a second ``point.archived`` (``from`` = ``archived``) with the new reason, else
        the old one; an empty ``reason`` removes what the user typed; a block is only ever added (a restore
        lifts it). Same values: no event, unless Orange had archived the point: then the event records that
        the user does not want it either (``NegativeMemoryItem.by_user``), or the user typed the sentence
        of somebody else again (an imported project, the chat): then it is the user's own from now on. With
        nothing to change, the point is already archived (:class:`InvalidTransition`)."""
        return self._archive(
            pid, reason, negative_memory, expected_revision, actor or Actor.user(), idem, Action.ARCHIVE
        )

    def _archive(
        self,
        pid: str,
        reason: str | None,
        negative_memory: bool,
        expected_revision: int | None,
        actor: Actor,
        idem: str | None,
        action: Action,
    ) -> ResearchPoint:
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            remove = reason is not None and not reason.strip() and done_by_user(archive_reason_entry(point))
            reason = (reason or "").strip() or None
            amend = (
                action is Action.ARCHIVE
                and point.is_archived
                and actor.kind == "user"
                and (reason is not None or remove or negative_memory)
            )
            if not amend:
                plan_transition(point.status, action, origin=point.origin)
            tried = point.archived_from if amend else point.status
            negative = bool(negative_memory) or tried in (PointStatus.REJECTED, PointStatus.BELOW_BAR)
            retyped = False
            if amend:
                retyped = (
                    reason is not None
                    and reason == point.archive_reason
                    and typed_by_a_user(actor)
                    and my_archive_reason(self.ws.state, point) is None
                )
                reason = None if remove else reason or point.archive_reason
                negative = negative or point.negative_memory
                same = (reason, negative) == (point.archive_reason, point.negative_memory)
                if same and not retyped and done_by_user(last_archiving(point)):
                    return self.get(pid)
            data: dict[str, Any] = {
                "action": action.value,
                "from": point.status.value,
                "negative_memory": negative,
            }
            if reason:
                data["reason"] = reason
            if action is Action.AGE_OUT:
                data["rounds_unselected"] = point.rounds_unselected
            events = [self._event(ev.ARCHIVED, pid, actor, data)]
            if retyped:  # the other's sentence goes first: a kept reason stays whose it was (archive_reason_entry)
                gone = {k: v for k, v in data.items() if k != "reason"}
                events.insert(0, self._event(ev.ARCHIVED, pid, actor, gone))
            self._commit(events, idem)
        return self.get(pid)

    def restore(
        self,
        pid: str,
        *,
        reason: str | None = None,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Restore an archived point to the status it was archived from (``verifying`` → ``queued``)."""
        actor = actor or Actor.user()
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            to = plan_transition(
                point.status, Action.RESTORE, archived_from=point.archived_from, origin=point.origin
            ).status
            data: dict[str, Any] = {"from": point.status.value, "to": to.value}
            if reason:
                data["reason"] = reason
            self._commit([self._event(ev.RESTORED, pid, actor, data)], idem)
        return self.get(pid)

    def purge(
        self,
        pid: str,
        *,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
        remove_files: bool = True,
    ) -> ResearchPoint | None:
        """Delete an archived point for good (its events stay in the log; the projection drops it).
        Returns the point as it was (``None`` when ``idem`` shows it was already purged by this
        command). Generated view files and the files of its experiment plan are removed unless
        ``remove_files=False``; its experiment and the imported runs stay."""
        actor = actor or Actor.user()
        with self.ws.transaction():
            if self._replayed(idem) is not None and pid not in self._state:
                return None
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            plan_transition(point.status, Action.PURGE)
            snapshot = point.model_copy(deep=True)
            experiment_plan = self.ws.state.plans.of(pid)
            self._commit([self._event(ev.PURGED, pid, actor, {"from": point.status.value})], idem)
            if remove_files:  # before the subscribers hear of it: the git version is without the files
                from orange_core.plans.files import remove_plan_files  # plans reads points too

                remove_plan_files(self.ws, experiment_plan)
        if remove_files:
            try:
                remove_views(self.ws, snapshot)
            except OSError as exc:  # pragma: no cover - best effort
                log.warning("could not remove the views of %s: %s", pid, exc)
        return snapshot

    def age_candidates(
        self, selected_ids: Iterable[str], *, actor: Actor | None = None, idem: str | None = None
    ) -> builtins.list[str]:
        """Close one exploration round: every ``candidate`` not in ``selected_ids`` (and not pinned, nor
        rated "worth a week" by the user) counts one more unselected round; at ``[explore]
        candidate_max_unselected_rounds`` rounds *in a row* it is archived as negative memory
        (``age_out``). A selected candidate's count restarts at 0. Returns the ids archived by this call.

        With ``idem`` every per-point event gets ``<idem>:<pid>``, so a replayed round changes nothing.
        """
        actor = actor or Actor.system("explore")
        selected = set(selected_ids)
        limit = self.ws.config.explore.candidate_max_unselected_rounds
        with self.ws.transaction():
            events: builtins.list[NewEvent] = []
            for pid in sorted(self._state.points):
                point = self._state.points[pid]
                if point.status is not PointStatus.CANDIDATE or point.pinned:
                    continue
                rating = my_rating(self.ws.state, point)
                if rating is not None and rating.answer is RatingAnswer.WORTH:
                    continue
                rounds = point.rounds_unselected + 1
                if pid in selected:
                    if point.rounds_unselected == 0:
                        continue
                    event = self._event(ev.AGED, pid, actor, {"rounds_unselected": 0})
                elif rounds >= limit:
                    event = self._event(
                        ev.ARCHIVED,
                        pid,
                        actor,
                        {
                            "action": Action.AGE_OUT.value,
                            "from": point.status.value,
                            "reason": "aged_out",
                            "negative_memory": True,
                            "rounds_unselected": rounds,
                        },
                    )
                else:
                    event = self._event(ev.AGED, pid, actor, {"rounds_unselected": rounds})
                if idem:
                    event.idem = f"{idem}:{pid}"
                events.append(event)
            if idem:
                fresh = [e for e in events if e.idem and self.ws.events.get_by_idem(e.idem) is None]
            else:
                fresh = events
            written = self._commit(fresh) if fresh else []
        return [e.subject for e in written if e.type == ev.ARCHIVED and e.subject]

    # ========================================================================================
    # editing and assessments
    # ========================================================================================
    def edit(
        self, pid: str, patch: Mapping[str, Any], *, expected_revision: int, actor: Actor | None = None
    ) -> ResearchPoint:
        """User edit of card fields (:data:`~orange_core.points.model.EDITABLE_FIELDS`).

        Raises :class:`~orange_core.errors.ConflictError` when ``expected_revision`` is not the
        current revision and :class:`FieldNotEditable` for other fields. Editing the problem,
        hypothesis, method or validation plan of a point that is being verified or already has a
        verification result — also while it is archived — flags it ``stale`` (reason
        ``edited_after_verification``), unless the card still has the text its reasoning check judged.
        Going back to that text takes the reason away again.
        """
        actor = actor or Actor.user()
        with self.ws.transaction():
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            clean = self._validated_patch(point, patch, EDITABLE_FIELDS)
            if not clean:
                return self.get(pid)
            events = [self._event(ev.UPDATED, pid, actor, {"patch": clean})]
            effective = point.status
            if point.is_archived and point.archived_from is not None:
                # what a restore would give back (an interrupted verification is restored as queued)
                effective = plan_transition(
                    point.status, Action.RESTORE, archived_from=point.archived_from, origin=point.origin
                ).status
            at_stake = effective not in _NO_VERIFICATION_AT_STAKE
            # still, or again, the text that was judged; a running verification judges another one
            as_judged = effective is not PointStatus.VERIFYING and edit_undone(self._after(events).points[pid])
            if at_stake and set(clean) & _SUBSTANTIVE_FIELDS and not as_judged:
                if EDITED_AFTER_VERIFICATION not in point.flags.stale_reasons:
                    events.append(
                        self._event(
                            ev.FLAGGED,
                            pid,
                            Actor.system("points"),
                            {
                                "flag": PointFlag.STALE.value,
                                "value": True,
                                "reason": EDITED_AFTER_VERIFICATION,
                            },
                        )
                    )
            self._commit(events)
        return self.get(pid)

    def update_fields(
        self,
        pid: str,
        patch: Mapping[str, Any],
        *,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Agent / system patch: editable fields plus ``refuted_by``, ``ethics_block``, ``provenance``,
        ``evidence_type``, ``reasoning_reviews``, ``rigor``, ``user_inputs`` (the slug is fixed)."""
        actor = actor or Actor.system("points")
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            clean = self._validated_patch(point, patch, PATCHABLE_FIELDS)
            if clean:
                self._commit([self._event(ev.UPDATED, pid, actor, {"patch": clean})], idem)
        return self.get(pid)

    @staticmethod
    def _scored_event(
        pid: str,
        scores: Mapping[Dimension | str, DimensionScore | Mapping[str, Any]],
        rubric_version: str,
        rigor: Mapping[RigorItem | str, bool | None] | None,
        actor: Actor,
    ) -> NewEvent:
        data: dict[str, Any] = {"scores": _scores_json(scores), "rubric_version": rubric_version}
        if rigor:
            checked: dict[str, bool | None] = {}
            for key, value in rigor.items():
                try:
                    item = RigorItem(key)
                except ValueError:
                    raise ValidationFailed(
                        f"unknown rigor item {key!r}", details={"rigor_item": str(key)}
                    ) from None
                if value is not None and not isinstance(value, bool):
                    raise ValidationFailed(
                        f"rigor item {item.value} must be true, false or null, not {value!r}",
                        details={"rigor_item": item.value, "value": repr(value)},
                    )
                checked[item.value] = value
            data["rigor"] = checked
        return NewEvent(type=ev.SCORED, actor=actor, subject=pid, data=data)

    @staticmethod
    def _verdicts_event(
        pid: str, verdicts: Sequence[VenueVerdict | Mapping[str, Any]], actor: Actor
    ) -> NewEvent:
        try:
            items = [VenueVerdict.model_validate(v) for v in verdicts]
        except ValidationError as exc:
            raise _validation_failed(exc, "venue verdicts") from exc
        targets = [v.target_id for v in items]
        duplicates = sorted({t for t in targets if targets.count(t) > 1})
        if duplicates:
            raise ValidationFailed(
                f"more than one verdict for target(s) {', '.join(duplicates)}",
                details={"duplicate_targets": duplicates},
            )
        data = {"verdicts": [v.model_dump(mode="json") for v in items]}
        return NewEvent(type=ev.VENUE_ASSESSED, actor=actor, subject=pid, data=data)

    def record_scores(
        self,
        pid: str,
        scores: Mapping[Dimension | str, DimensionScore | Mapping[str, Any]],
        rubric_version: str = RUBRIC_VERSION,
        *,
        rigor: Mapping[RigorItem | str, bool | None] | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Record dimension scores (merged with existing ones of the same rubric version; a new
        rubric version replaces them) and optionally R-checklist results."""
        actor = actor or Actor.agent("judge")
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            self._require(pid)
            self._commit([self._scored_event(pid, scores, rubric_version, rigor, actor)], idem)
        return self.get(pid)

    def record_venue_verdicts(
        self,
        pid: str,
        verdicts: Sequence[VenueVerdict | Mapping[str, Any]],
        *,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Record venue-fit verdicts (``point.venue_assessed``; replaces earlier verdicts per target)."""
        actor = actor or Actor.agent("venue_assessor")
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            self._require(pid)
            if verdicts:
                self._commit([self._verdicts_event(pid, verdicts, actor)], idem)
        return self.get(pid)

    def set_flag(
        self,
        pid: str,
        flag: PointFlag | str,
        value: bool,
        reason: str | None = None,
        *,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Set / clear ``paused``, ``failed`` or ``stale`` (clearing ``stale`` drops its reasons).
        ``needs_input`` is derived from blocking questions and cannot be set."""
        try:
            flag = PointFlag(flag)
        except ValueError:
            raise InvalidFlag(f"unknown or derived flag {flag!r}", details={"flag": str(flag)}) from None
        if not isinstance(value, bool):
            raise ValidationFailed(
                f"the value of flag {flag.value} must be true or false, not {value!r}",
                details={"flag": flag.value, "value": repr(value)},
            )
        actor = actor or Actor.user()
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            current = bool(getattr(point.flags, flag.value))
            new_reason = bool(reason) and flag is PointFlag.STALE and reason not in point.flags.stale_reasons
            if current == value and not (value and new_reason):
                return self.get(pid)
            data: dict[str, Any] = {"flag": flag.value, "value": value}
            if reason:
                data["reason"] = reason
            self._commit([self._event(ev.FLAGGED, pid, actor, data)], idem)
        return self.get(pid)

    def pause(self, pid: str, reason: str | None = None, *, actor: Actor | None = None) -> ResearchPoint:
        return self.set_flag(pid, PointFlag.PAUSED, True, reason, actor=actor)

    def resume(self, pid: str, *, actor: Actor | None = None) -> ResearchPoint:
        return self.set_flag(pid, PointFlag.PAUSED, False, actor=actor)

    def mark_stale(
        self, reason: str, pids: Iterable[str] | None = None, *, actor: Actor | None = None
    ) -> builtins.list[str]:
        """Flag points ``stale`` (default: every non-archived point), e.g. after the direction or the
        targets changed. Returns the ids flagged by this call."""
        actor = actor or Actor.system("points")
        with self.ws.transaction():
            ids = sorted(self._state.points) if pids is None else builtins.list(dict.fromkeys(pids))
            events = []
            for pid in ids:
                point = self._require(pid)
                if pids is None and point.is_archived:
                    continue
                if point.flags.stale and reason in point.flags.stale_reasons:
                    continue
                events.append(
                    self._event(
                        ev.FLAGGED,
                        pid,
                        actor,
                        {"flag": PointFlag.STALE.value, "value": True, "reason": reason},
                    )
                )
            self._commit(events)
        return [e.subject for e in events if e.subject]

    def mark_stale_for_config(
        self, old: ProjectConfig, new: ProjectConfig, *, actor: Actor | None = None
    ) -> builtins.list[str]:
        """Flag the points a change of ``orange.toml`` from ``old`` to ``new`` invalidates (plan §5.1):
        for every reason of :func:`~orange_core.points.staleness.stale_reasons_for_config`, each
        non-archived point with a verification at stake (status other than candidate / unverified /
        queued) that does not carry the reason yet. One commit; returns the ids flagged (sorted)."""
        from orange_core.points.staleness import stale_reasons_for_config

        reasons = stale_reasons_for_config(old, new)
        if not reasons:
            return []
        actor = actor or Actor.system("config")
        with self.ws.transaction():
            events: builtins.list[NewEvent] = []
            for pid in sorted(self._state.points):
                point = self._state.points[pid]
                if point.status in _NO_VERIFICATION_AT_STAKE:
                    continue
                for reason in reasons:
                    if point.flags.stale and reason in point.flags.stale_reasons:
                        continue
                    events.append(
                        self._event(
                            ev.FLAGGED,
                            pid,
                            actor,
                            {"flag": PointFlag.STALE.value, "value": True, "reason": reason},
                        )
                    )
            self._commit(events)
        return sorted({e.subject for e in events if e.subject})

    def outdate_profile_verdicts(
        self, registry: Any, pids: Iterable[str] | None = None, *, actor: Actor | None = None
    ) -> builtins.list[str]:
        """Mark the verdicts that no longer match the profile their target resolves to in ``registry``
        (:func:`~orange_core.points.staleness.profile_outdated`): ``point.verdicts_outdated`` with the
        reason ``profile_changed``, one event per point. The point is not flagged ``stale`` (its
        literature and scores did not change). Returns the ids of the points marked."""
        from orange_core.points.staleness import profile_outdated

        actor = actor or Actor.system("venues")
        with self.ws.transaction():
            events: builtins.list[NewEvent] = []
            for pid in sorted(self._state.points if pids is None else pids):
                point = self._state.points.get(pid)
                if point is None:
                    continue
                targets = [
                    v.target_id
                    for v in point.venue_fit
                    if v.target_id not in point.outdated_verdicts and profile_outdated(v, registry)
                ]
                if targets:
                    data = {"targets": targets, "reason": "profile_changed"}
                    events.append(self._event(ev.VERDICTS_OUTDATED, pid, actor, data))
            self._commit(events)
        return [str(e.subject) for e in events]

    def mark_fix(
        self,
        pid: str,
        defect_id: str,
        done: bool,
        *,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Tick or reopen one fix without changing the verification outcome. Refused while a
        verification is waiting or running: it was started from the present list and replaces it."""
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            check = point.reasoning_check
            item = next((d for d in check.defects if d.id == defect_id), None) if check else None
            busy = check is not None and point.status in (PointStatus.QUEUED, PointStatus.VERIFYING)
            if busy or item is None or item.state != "todo":
                reason = (
                    "busy" if busy
                    else "no_check" if check is None
                    else "no_such_item" if item is None
                    else "not_a_fix"
                )
                raise FixRefused(
                    f"cannot mark {defect_id} on {pid} ({reason})",
                    details={"point_id": pid, "defect_id": defect_id, "reason": reason},
                )
            if item.done == done:
                return point
            data = {"defect_id": defect_id, "done": done}
            self._commit([self._event(ev.FIX_MARKED, pid, actor or Actor.user(), data)], idem)
        return self.get(pid)

    def review_score(
        self,
        pid: str,
        dimension: Dimension | str,
        *,
        note: str,
        value: float | None = None,
        expected_revision: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """The user's review of a score the judges disagreed on (plan §5.3: disagreement above 1 →
        "needs human review"). ``value`` (0–5) overrides the judges' mean; ``None`` confirms it. The
        note is required. Records ``point.score_reviewed`` (the reviewer is the event actor), which
        clears ``needs_human_review`` of the dimension; the card conclusion is recomputed.

        Raises :class:`ScoreReviewRefused` (``not_scored`` / ``legacy_scores`` / ``not_flagged``),
        :class:`~orange_core.errors.ConflictError` for a stale ``expected_revision`` and
        ValidationFailed for an unknown dimension, an empty note or a value outside 0–5."""
        try:
            dim = Dimension(dimension)
        except ValueError:
            raise ValidationFailed(
                f"unknown score dimension {dimension!r}", details={"dimension": str(dimension)}
            ) from None
        text = (note or "").strip()
        if not text:
            raise ValidationFailed("a score review needs a note", details={"fields": ["note"]})
        if value is not None and (
            isinstance(value, bool)
            or not isinstance(value, int | float)
            or not math.isfinite(value)
            or not 0 <= value <= 5
        ):
            raise ValidationFailed(
                f"the reviewed score must be a number from 0 to 5, not {value!r}",
                details={"fields": ["value"], "value": repr(value)},
            )
        actor = actor or Actor.user()
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            score = point.scores.get(dim)
            refusal: str | None = None
            if score is None:
                refusal = "not_scored"
            elif is_legacy(point):
                refusal = "legacy_scores"
            elif not score.needs_human_review:
                refusal = "not_flagged"
            if refusal is not None or score is None:
                raise ScoreReviewRefused(
                    f"the {dim.value} score of {pid} cannot be reviewed ({refusal})",
                    details={"point_id": pid, "dimension": dim.value, "reason": refusal},
                )
            data = {
                "dimension": dim.value,
                "value": round(score.value if value is None else float(value), 6),
                "previous_value": score.value,
                "note": text,
            }
            self._commit([self._event(ev.SCORE_REVIEWED, pid, actor, data)], idem)
        return self.get(pid)

    def record_literature_check(
        self,
        pid: str,
        *,
        new_keys: Iterable[str] = (),
        collided: bool = False,
        work: str | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Record that an exploration looked for new literature colliding with ``pid``
        (``point.literature_checked``; sets ``literature_checked_at``). With ``collided`` the point is
        also flagged ``stale`` (reason ``new_literature``) in the same commit, unless it already is."""
        actor = actor or Actor.agent("novelty_critic")
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            data: dict[str, Any] = {"new_keys": sorted(dict.fromkeys(new_keys)), "collided": bool(collided)}
            if work:
                data["work"] = work
            events = [self._event(ev.LITERATURE_CHECKED, pid, actor, data)]
            if collided and not (point.flags.stale and "new_literature" in point.flags.stale_reasons):
                events.append(
                    self._event(
                        ev.FLAGGED,
                        pid,
                        actor,
                        {"flag": PointFlag.STALE.value, "value": True, "reason": "new_literature"},
                    )
                )
            self._commit(events, idem)
        return self.get(pid)

    # --- experiment evidence (design §5) ---------------------------------------------------------
    def _evidence_events(
        self, pid: str, request: EvidenceRequest, actor: Actor
    ) -> tuple[builtins.list[NewEvent], ExperimentEvidence, PointStatus, PointStatus, ResearchPoint]:
        """Build the evidence event (and the transition when the status changes) and simulate them.

        Reads only: no transaction, no write. Raises the selection errors and
        :class:`~orange_core.points.evidence.EvidenceRefused`.
        """
        from orange_core.points.experiment_evidence import collect_evidence

        point = self._require(pid)
        evidence = collect_evidence(self.ws, point, request)
        exclude = {"recorded_by", "recorded_at", "recorded_seq", "void_runs", "card_changed"}
        if evidence.plan is None:
            exclude.add("plan")  # without a plan the log holds what it always held
        data = evidence.model_dump(mode="json", exclude=exclude)
        events = [self._event(ev.EVIDENCE_RECORDED, pid, actor, {"evidence": data})]
        point_after = self._after(events).get(pid)
        new_status = evidence_outcome(point_after, point.experiment_evidence)
        if new_status != point.status:
            events.append(
                self._event(
                    ev.TRANSITIONED,
                    pid,
                    actor,
                    self._transition_data(point, Action.APPLY_EVIDENCE, new_status, "experiment_evidence"),
                )
            )
        final_point = self._after(events).get(pid)
        return events, evidence, point.status, new_status, final_point

    def preview_evidence(self, pid: str, request: EvidenceRequest) -> EvidencePreview:
        """What recording ``request`` would do; writes nothing and works in a read-only workspace.

        Raises the selection errors (:class:`EvidenceRunsRefused` / :class:`EvidenceSplitAmbiguous` /
        :class:`EvidenceMetricUnknown`) and :class:`~orange_core.points.evidence.EvidenceRefused`.
        """
        # read first: an edit during the computation then makes recording this preview a conflict
        revision, plan_seq = self._require(pid).revision, self.ws.state.plans.of(pid).plan_seq
        _events, evidence, status_from, status_to, final_point = self._evidence_events(
            pid, request, Actor.user()
        )
        return EvidencePreview(
            evidence=evidence,
            status_from=status_from,
            status_to=status_to,
            conclusion=self.conclusion_for(final_point),
            revision=revision,
            plan_seq=plan_seq,
            point=final_point,
        )

    def record_evidence(
        self,
        pid: str,
        request: EvidenceRequest,
        *,
        expected_revision: int | None = None,
        plan_seq: int | None = None,
        actor: Actor | None = None,
        idem: str | None = None,
    ) -> ResearchPoint:
        """Record experiment evidence (``point.evidence_recorded`` plus, when the status changes,
        ``point.transitioned`` with reason ``experiment_evidence``), in one batch. Recording again
        simply replaces the evidence. Raises :class:`~orange_core.errors.ConflictError` for a stale
        ``expected_revision`` or ``plan_seq`` (the experiment plan, or what was said about its runs, changed since
        the preview) and :class:`~orange_core.points.evidence.EvidenceRefused` in a status
        that cannot record."""
        actor = actor or Actor.user()
        with self.ws.transaction():
            if self._replayed(idem) is not None:
                return self.get(pid)
            point = self._require(pid)
            self._check_revision(point, expected_revision)
            now = self.ws.state.plans.of(pid).plan_seq
            if plan_seq is not None and plan_seq != now:
                raise ConflictError(
                    f"the experiment plan of {pid} changed since it was read",
                    details={"point_id": pid, "expected_plan_seq": plan_seq, "plan_seq": now},
                )
            events, *_ = self._evidence_events(pid, request, actor)
            self._commit(events, idem)
        return self.get(pid)

    def pin(self, pid: str, *, actor: Actor | None = None) -> ResearchPoint:
        return self._set_pin(pid, True, actor or Actor.user())

    def unpin(self, pid: str, *, actor: Actor | None = None) -> ResearchPoint:
        return self._set_pin(pid, False, actor or Actor.user())

    def _set_pin(self, pid: str, pinned: bool, actor: Actor) -> ResearchPoint:
        with self.ws.transaction():
            point = self._require(pid)
            if point.pinned != pinned:
                self._commit([self._event(ev.PINNED if pinned else ev.UNPINNED, pid, actor)])
        return self.get(pid)

    def withhold_notes(
        self, pids: Iterable[str], withheld: bool, *, actor: Actor | None = None
    ) -> builtins.list[str]:
        """Do not pass on to the explorers what the user has written about these points so far, or
        (``withheld=False``) pass it on again; the sentences stay. Returns the ids this changed: a point without
        a sentence of the user's has nothing to withhold and is left alone."""
        actor = actor or Actor.user()
        with self.ws.transaction():
            points = [self._require(pid) for pid in dict.fromkeys(pids)]
            events = [
                self._event(ev.NOTE_WITHHELD, p.id, actor, {"withheld": withheld})
                for p in points
                if held_back(self.ws.state, p) != withheld and my_words(self.ws.state, p)
            ]
            self._commit(events)
        return [e.subject for e in events if e.subject]

    # --- the user's rating -----------------------------------------------------------------------
    def rate(
        self,
        pid: str,
        answer: RatingAnswer | str,
        *,
        digest: str,
        seen_before: bool,
        reason: str | None = None,
        known_work: str | None = None,
        ticket: str | None = None,
        actor: Actor | None = None,
    ) -> ResearchPoint:
        """Record the user's answer to "Is this worth a week of your work?" (``point.rated``) with a snapshot
        of the text and of Orange's view. ``digest`` names the text that was read (:func:`card_digest`); when
        the card has another one now, nothing is saved (:class:`RatingChanged`). The answer counts as blind with
        the ``ticket`` of the blind card, ``seen_before`` false and nothing done with the point before. The
        answer that is the user's present one already is not written again. It changes neither status nor
        scores; what follows from it are the two rules in :meth:`age_candidates` and the exploration's choice."""
        try:
            answer = RatingAnswer(answer)
        except ValueError:
            raise ValidationFailed(f"unknown answer {answer!r}", details={"fields": ["answer"]}) from None
        reason, known_work = (single_line(text or "") or None for text in (reason, known_work))
        for name, text, limit in (
            ("reason", reason, MAX_REASON_CHARS), ("known_work", known_work, MAX_KNOWN_WORK_CHARS)
        ):
            if text and len(text) > limit:
                raise ValidationFailed(f"{name} is longer than {limit} characters", details={"fields": [name]})
        actor = actor or Actor.user()
        with self.ws.transaction():
            point = self._require(pid)
            if point.status is PointStatus.DRAFT:
                raise RatingRefused(f"research point {pid} is a draft", details={"point_id": pid})
            last = my_rating(self.ws.state, point)
            if last is not None and (last.answer, last.reason, last.known_work, last.idea.digest) == (
                answer, reason, known_work, digest,
            ):
                return self.get(pid)
            if digest != card_digest(point):
                raise RatingChanged(f"research point {pid} was changed", details={"point_id": pid})
            not_blind = "seen" if seen_before else None
            if ticket != blind_ticket(self.ws.id, pid, digest) or pid in touched_by_me(self.ws):
                not_blind = "picked"
            data = {
                "answer": answer.value,
                "reason": reason,
                "known_work": known_work,
                "not_blind": not_blind,
                "idea": {"digest": digest, "title": point.title, "hypothesis": point.hypothesis},
                "orange": self._view(point),
            }
            self._commit([self._event(ev.RATED, pid, actor, data)])
        return self.get(pid)

    def _view(self, point: ResearchPoint) -> dict[str, Any]:
        """Orange's present view of ``point`` (:class:`~orange_core.points.model.RatedView`)."""
        conclusion, target = self.conclusion_for(point), self.primary_target(point)
        status = (point.archived_from or point.status) if point.is_archived else point.status
        return {
            "status": point.status.value,
            "checked": status not in (*PRE_VERIFICATION_STATUSES, PointStatus.ARCHIVED),
            "conclusion": conclusion.value.value,
            "reason_key": conclusion.reason_key,
            "args": conclusion.args,
            "composite": self.composite_for(point, target),
            "target": target,
            "rubric_version": point.rubric_version,
        }

    def skip_ratings(self, pids: Iterable[str], *, actor: Actor | None = None) -> None:
        """Do not offer these points for blind rating again (``point.rating_skipped``)."""
        actor = actor or Actor.user()
        # nothing about the point changes, so no conclusion goes with it (:meth:`_commit`)
        self.ws.commit([self._event(ev.RATING_SKIPPED, pid, actor) for pid in pids])

    def refresh_conclusions(
        self, pids: Iterable[str] | None = None, *, actor: Actor | None = None
    ) -> builtins.list[str]:
        """Recompute the card conclusions of ``pids`` (default: every point) under the current
        configuration (e.g. after the targets changed) and record the ones that changed
        (``point.concluded``). Returns their ids."""
        actor = actor or Actor.system("points")
        with self.ws.transaction():
            events = []
            for pid in sorted(self._state.points if pids is None else set(pids)):
                point = self._require(pid)
                conclusion = self.conclusion_for(point)
                if point.conclusion != conclusion:
                    events.append(
                        self._event(
                            ev.CONCLUDED, pid, actor, {"conclusion": conclusion.model_dump(mode="json")}
                        )
                    )
            if events:
                self.ws.commit(events)
        return [e.subject for e in events if e.subject]

    def sync_view(self, pid: str, *, actor: Actor | None = None) -> SyncResult:
        """``orange point sync``: import the edited sections of ``point.md``; returns the
        :class:`~orange_core.points.views.SyncResult`. Nothing is written when there are conflicts."""
        from orange_core.points.views import sync_from_markdown, write_views

        with self.ws.transaction():
            result = sync_from_markdown(self.ws, pid)
            if result.patch and not result.conflicts:
                self.edit(
                    pid, result.patch, expected_revision=result.current_revision, actor=actor or Actor.user()
                )
        if result.patch and not result.conflicts:
            write_views(self.ws, pid, force=True)
        return result
