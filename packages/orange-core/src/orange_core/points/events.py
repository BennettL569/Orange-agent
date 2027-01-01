"""Projection slice ``points`` (ARCHITECTURE.md §4): reducers for ``point.*`` and the cross-module
events that touch points.

Event types owned here (``subject`` is always the point id ``P0007``)::

    point.created          {"display_id": "P0007", "point": {<ResearchPoint card fields>}}
    point.updated          {"patch": {field: value, ...}}            (fields in PATCHABLE_FIELDS)
    point.transitioned     {"action", "from", "to", "reason"?, "stage"? (present = set; may be null),
                            "primary_venue"? (select), "evidence_type"? (finish_verify)}
    point.scored           {"scores": {dim: DimensionScore}, "rubric_version", "rigor"?: {item: bool|null}}
                           (another rubric version than the point's replaces all scores, else merge)
    point.venue_assessed   {"verdicts": [VenueVerdict, ...]}         (merged by target_id, latest wins)
    point.flagged          {"flag": "paused"|"failed"|"stale", "value": bool (strict), "reason"?}
    point.pinned / point.unpinned  {}
    point.archived         {"action": "archive"|"age_out", "from", "reason"?, "negative_memory": bool,
                            "rounds_unselected"?}                (from "archived": the user changed the reason
                            or the block of an archived point; "archived_from" stays)
    point.restored         {"from": "archived", "to": <status>, "reason"?}
    point.purged           {}                                       (removes the point)
    point.concluded        {"conclusion": CardConclusion | null}
    point.aged             {"rounds_unselected": int}
    point.fix_marked       {"defect_id", "done"}
    point.score_reviewed   {"dimension", "value", "previous_value", "note"}  (the user's review of a
                           disputed score: sets the value, clears needs_human_review)
    point.evidence_recorded {"evidence": ExperimentEvidence (without recorded_* / void_runs)}
                           (the user records experiment evidence; the reducer derives scores[E],
                           rigor and evidence_type from it)
    point.literature_checked {"new_keys": [work keys], "collided": bool, "work"?: work key}
                           (an exploration looked for new colliding literature; sets
                           literature_checked_at)
    point.note_withheld    {"withheld": bool}                        (the user's sentence about the point is not
                           passed on to the explorers, or passed on again)
    point.rated            {"answer", "reason", "known_work", "not_blind", "idea", "orange"}   (PointRating without
                           actor / ts / seq; only a user's counts; never touches status, scores or conclusion)
    point.rating_skipped   {}                                        (not offered for rating again; no reducer:
                           ``orange_core.explore.judgement`` reads it from the log)

Every ``point.*`` event but the last bumps ``revision`` and ``updated_at``; any of them may also carry
``"conclusion"`` (the card conclusion after the change), which the reducer stores.

Cross-module events consumed (see :mod:`orange_core.shared_types`; they never bump ``revision``):

* ``question.created`` with ``data.blocking`` and ``data.point_id`` adds the question id (the event
  subject) to ``flags.open_blocking_questions`` (→ ``needs_input``); ``question.answered`` /
  ``question.cancelled`` remove it.
* ``budget.charged`` with ``data.point_id`` adds ``data.cost_usd`` to ``point.cost_usd``.
* ``run.marked`` with ``data.mark == "void"`` invalidates the experiment evidence of every point
  whose used runs contain the run (the event subject): E and rigor are removed and the point is
  flagged ``stale`` (reason ``evidence_run_void``) unless it is pre-verification.

Entity rows: kind ``point`` (status, revision and a summary in ``data``).
"""

from __future__ import annotations

import copy
import logging
import math
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from orange_core.events.envelope import Actor, Event, NewEvent
from orange_core.events.slices import EntityRow, register_slice
from orange_core.points.model import (
    EDITED_AFTER_VERIFICATION,
    PATCHABLE_FIELDS,
    SLUG_MAX,
    SLUG_PATTERN,
    CardConclusion,
    DimensionScore,
    ExperimentEvidence,
    PointFlag,
    PointRating,
    ResearchPoint,
    ScoreReview,
    Transition,
    check_outdated,
    edit_undone,
)
from orange_core.points.scoring import reasoning_verified
from orange_core.points.states import PRE_VERIFICATION_STATUSES, PointStatus, Stage
from orange_core.shared_types import Dimension, EvidenceType, RigorItem, VenueVerdict

__all__ = [
    "AGED",
    "ARCHIVED",
    "CONCLUDED",
    "CREATED",
    "EVENT_TYPES",
    "EVIDENCE_RECORDED",
    "FIX_MARKED",
    "FLAGGED",
    "LITERATURE_CHECKED",
    "NOTE_WITHHELD",
    "PINNED",
    "PURGED",
    "RATED",
    "RATING_SKIPPED",
    "RESTORED",
    "SCORED",
    "SCORE_REVIEWED",
    "SLICE_NAME",
    "TRANSITIONED",
    "UNPINNED",
    "UPDATED",
    "VENUE_ASSESSED",
    "VERDICTS_OUTDATED",
    "PointsState",
    "project_point",
    "simulate",
]

log = logging.getLogger(__name__)

SLICE_NAME = "points"

#: A point id must be a safe path component (it names ``points/<id>-<slug>``).
_SAFE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_SLUG_RE = re.compile(SLUG_PATTERN)

CREATED = "point.created"
UPDATED = "point.updated"
TRANSITIONED = "point.transitioned"
SCORED = "point.scored"
VENUE_ASSESSED = "point.venue_assessed"
FLAGGED = "point.flagged"
PINNED = "point.pinned"
UNPINNED = "point.unpinned"
ARCHIVED = "point.archived"
RESTORED = "point.restored"
PURGED = "point.purged"
CONCLUDED = "point.concluded"
AGED = "point.aged"
FIX_MARKED = "point.fix_marked"
SCORE_REVIEWED = "point.score_reviewed"
EVIDENCE_RECORDED = "point.evidence_recorded"
LITERATURE_CHECKED = "point.literature_checked"
VERDICTS_OUTDATED = "point.verdicts_outdated"
NOTE_WITHHELD = "point.note_withheld"
RATED = "point.rated"
RATING_SKIPPED = "point.rating_skipped"

#: All ``point.*`` event types handled by the slice.
EVENT_TYPES: tuple[str, ...] = (
    CREATED,
    UPDATED,
    TRANSITIONED,
    SCORED,
    VENUE_ASSESSED,
    FLAGGED,
    PINNED,
    UNPINNED,
    ARCHIVED,
    RESTORED,
    PURGED,
    CONCLUDED,
    AGED,
    FIX_MARKED,
    SCORE_REVIEWED,
    EVIDENCE_RECORDED,
    LITERATURE_CHECKED,
    VERDICTS_OUTDATED,
    NOTE_WITHHELD,
    RATED,
)


@dataclass
class PointsState:
    """State of the ``points`` slice (``workspace.state.points``).

    Treat it as read-only outside reducers; use :class:`~orange_core.points.service.PointService`
    to read copies and to write.
    """

    points: dict[str, ResearchPoint] = field(default_factory=dict)
    question_owner: dict[str, str] = field(default_factory=dict)
    """Open blocking question id → point id."""
    purged: set[str] = field(default_factory=set)
    """Ids of purged points (later events about them are ignored)."""
    last_seq: dict[str, int] = field(default_factory=dict)
    """Point id → seq of the last event that changed it."""
    _rows: dict[str, EntityRow] = field(default_factory=dict, repr=False)

    def get(self, pid: str) -> ResearchPoint | None:
        return self.points.get(pid)

    def __contains__(self, pid: object) -> bool:
        return pid in self.points

    def __len__(self) -> int:
        return len(self.points)

    def __iter__(self) -> Iterator[str]:
        return iter(self.points)

    def values(self) -> Iterable[ResearchPoint]:
        return self.points.values()

    def subset(self, pids: Iterable[str]) -> PointsState:
        """Deep copy of the given points (for simulating events without touching this state)."""
        out = PointsState()
        for pid in pids:
            point = self.points.get(pid)
            if point is not None:
                out.points[pid] = point.model_copy(deep=True)
        out.question_owner = {q: p for q, p in self.question_owner.items() if p in out.points}
        out.purged = set(self.purged)
        return out


# --------------------------------------------------------------------------------------------
# helpers
# --------------------------------------------------------------------------------------------


def _assign(point: ResearchPoint, name: str, value: Any) -> None:
    """Validated assignment of one field (raises pydantic ValidationError on bad data)."""
    point.__pydantic_validator__.validate_assignment(point, name, value)


def _changed(state: PointsState, pid: str, event: Event) -> None:
    state._rows.pop(pid, None)
    state.last_seq[pid] = event.seq


def _target(state: PointsState, event: Event) -> ResearchPoint | None:
    pid = event.subject
    if not pid:
        return None
    return state.points.get(pid)


def _skip(event: Event, why: object) -> None:
    """Reducers tolerate payloads they cannot use (ARCHITECTURE.md §4): log and leave state alone."""
    log.warning("points: ignoring malformed %s event #%d: %s", event.type, event.seq, why)


def _conclusion(event: Event) -> tuple[bool, CardConclusion | None]:
    """(present, value) of the optional ``conclusion`` carried by a ``point.*`` event."""
    if "conclusion" not in event.data:
        return False, None
    raw = event.data["conclusion"]
    if raw is None:
        return True, None
    try:
        return True, CardConclusion.model_validate(raw)
    except ValidationError as exc:
        _skip(event, exc)
        return False, None


def _bump(state: PointsState, point: ResearchPoint, event: Event) -> None:
    """Common tail of every ``point.*`` reducer: revision, updated_at, optional conclusion."""
    point.revision += 1
    point.updated_at = event.ts
    present, conclusion = _conclusion(event)
    if present:
        point.conclusion = conclusion
    _changed(state, point.id, event)


def _history(
    point: ResearchPoint,
    event: Event,
    *,
    from_: PointStatus | None,
    to: PointStatus,
    action: str,
    stage: Stage | None = None,
) -> None:
    reason = event.data.get("reason")
    point.history.append(
        Transition(
            from_=from_,
            to=to,
            action=action,
            actor=event.actor,
            reason=reason if isinstance(reason, str) and reason else None,
            ts=event.ts,
            stage=stage,
            seq=event.seq,
        )
    )


def _status(value: Any, default: PointStatus | None = None) -> PointStatus | None:
    if value is None:
        return default
    try:
        return PointStatus(value)
    except ValueError:
        return default


def _evidence_fallback(point: ResearchPoint) -> None:
    """Only an EXPERIMENT evidence kind falls back: to REASONING when reasoning verification passed, else None."""
    if point.evidence_type is EvidenceType.EXPERIMENT:
        verified = reasoning_verified(point.reasoning_reviews, point.reasoning_check)
        point.evidence_type = EvidenceType.REASONING if verified else None


def _apply_evidence(point: ResearchPoint) -> None:
    """Derive ``scores[E]``, ``rigor`` and ``evidence_type`` from the stored evidence (design §4.3).

    The one place that protects recorded evidence against later verify / rescore jobs; without
    evidence nothing changes. An unscored point must not get a composite from E alone.
    """
    evidence = point.experiment_evidence
    if evidence is None:
        return
    if evidence.valid:
        point.rigor = dict(evidence.rigor)
        if any(dim is not Dimension.E for dim in point.scores):
            point.scores[Dimension.E] = DimensionScore(
                value=float(evidence.e_score),
                # without a usable run the score still cites what was looked at
                evidence=evidence.used_run_ids or [run.run_id for run in evidence.runs],
            )
        else:
            point.scores.pop(Dimension.E, None)
        if evidence.passes:
            point.evidence_type = EvidenceType.EXPERIMENT
        else:
            _evidence_fallback(point)
    else:
        point.scores.pop(Dimension.E, None)
        point.rigor = {}
        _evidence_fallback(point)


def _outdate_verdicts(point: ResearchPoint) -> None:
    """The evidence changed: every stored verdict was made before it (cleared per target by a new one)."""
    point.outdated_verdicts = [v.target_id for v in point.venue_fit]
    point.outdated_reasons = {}


def _invalidate_evidence(point: ResearchPoint, reason: str) -> None:
    """Common tail after recorded evidence became invalid (``void_runs`` / ``card_changed`` are set)."""
    _apply_evidence(point)
    _outdate_verdicts(point)
    status = point.archived_from if point.status is PointStatus.ARCHIVED else point.status
    if status not in PRE_VERIFICATION_STATUSES:
        point.flags.stale = True
        if reason not in point.flags.stale_reasons:
            point.flags.stale_reasons.append(reason)


def _clear_stale_reasons(point: ResearchPoint, *gone: str) -> None:
    reasons = [r for r in point.flags.stale_reasons if r not in gone]
    if len(reasons) != len(point.flags.stale_reasons):
        point.flags.stale_reasons = reasons
        if not reasons:
            point.flags.stale = False


#: Fields that state the claim the experiment tested: another text means another claim.
_CLAIM_FIELDS = ("hypothesis", "method")


def _claim(point: ResearchPoint) -> tuple[str, ...]:
    return tuple(" ".join(getattr(point, name).split()) for name in _CLAIM_FIELDS)


# --------------------------------------------------------------------------------------------
# point.* reducers
# --------------------------------------------------------------------------------------------


def _on_created(state: PointsState, event: Event) -> None:
    pid = event.subject or event.data.get("display_id")
    if not isinstance(pid, str) or pid in state.points or pid in state.purged:
        return
    card = event.data.get("point")
    if not isinstance(card, dict):
        return  # not a points-module creation event (e.g. an older / foreign payload)
    if not _SAFE_ID_RE.fullmatch(pid):
        _skip(event, f"unsafe point id {pid!r}")
        return
    raw = dict(card)
    slug = raw.get("slug")
    if slug is not None and not (isinstance(slug, str) and len(slug) <= SLUG_MAX and _SLUG_RE.match(slug)):
        # Never trust a slug from the log as a path component: fall back to the id-only directory.
        log.warning("points: %s event #%d has an unsafe slug %r; using none", event.type, event.seq, slug)
        raw["slug"] = ""
    flags = raw.get("flags")
    raw.update(
        id=pid,
        created_at=event.ts,
        updated_at=event.ts,
        revision=1,
        history=[],
        note_withheld=False,
        ratings=[],
        flags={k: v for k, v in flags.items() if k != "needs_input"} if isinstance(flags, dict) else {},
    )
    try:
        point = ResearchPoint.model_validate(raw)
    except ValidationError as exc:
        _skip(event, exc)
        return
    point.history.append(
        Transition(
            from_=None, to=point.status, action="create", actor=event.actor, ts=event.ts, seq=event.seq
        )
    )
    present, conclusion = _conclusion(event)
    if present:
        point.conclusion = conclusion
    # Questions may have been asked about the id before the point existed (never in practice).
    for qid, owner in state.question_owner.items():
        if owner == pid:
            point.flags.open_blocking_questions.add(qid)
    state.points[pid] = point
    _changed(state, pid, event)


def _on_updated(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    patch = event.data.get("patch")
    if not isinstance(patch, dict):
        _skip(event, "patch is not an object")
        return
    claim, was_outdated = _claim(point), check_outdated(point)
    prev_rev_seqs = [rev.seq for rev in point.revisions]
    for name, value in patch.items():
        if name not in PATCHABLE_FIELDS:
            continue
        try:
            _assign(point, name, copy.deepcopy(value))  # validated: an invalid value is not applied
        except ValidationError as exc:
            _skip(event, exc)
    if "revisions" in patch:
        for idx, rev in enumerate(point.revisions):
            if rev.seq is None:
                rev.seq = prev_rev_seqs[idx] if idx < len(prev_rev_seqs) else event.seq
    evidence = point.experiment_evidence
    # filling an empty field completes the claim; any other new text replaces it
    if evidence is not None and any(old and old != new for old, new in zip(claim, _claim(point), strict=True)):
        evidence.card_changed = True
        _invalidate_evidence(point, "evidence_card_changed")
    else:
        _apply_evidence(point)
    # While the point is verified, the stored check is not the one an edit has to be compared with.
    if was_outdated and point.status is not PointStatus.VERIFYING and edit_undone(point):
        _clear_stale_reasons(point, EDITED_AFTER_VERIFICATION)
    _bump(state, point, event)


def _on_transitioned(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    data = event.data
    to = _status(data.get("to"))
    if to is None:
        _skip(event, f"unknown target status {data.get('to')!r}")
        return
    try:
        new_stage = None if data.get("stage") is None else Stage(data["stage"])
        evidence = None if not data.get("evidence_type") else EvidenceType(data["evidence_type"])
    except ValueError as exc:
        _skip(event, exc)
        return
    from_ = _status(data.get("from"), point.status)
    point.status = to
    if "stage" in data:
        point.stage = new_stage
    if data.get("primary_venue"):
        point.primary_venue = str(data["primary_venue"])
    if evidence is not None:
        point.evidence_type = evidence
    if to is PointStatus.QUEUED:
        point.rounds_unselected = 0
    if (
        str(data.get("action")) == "finish_verify"
        and point.experiment_evidence is not None
        and not point.experiment_evidence.valid
    ):
        point.experiment_evidence = None  # the new verification replaces it; the log keeps it
    _apply_evidence(point)
    _history(point, event, from_=from_, to=to, action=str(data.get("action", "")), stage=new_stage)
    _bump(state, point, event)


def _on_scored(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    data = event.data
    version = data.get("rubric_version")
    try:
        scores = {
            Dimension(k): DimensionScore.model_validate(v) for k, v in dict(data.get("scores") or {}).items()
        }
        rigor: dict[RigorItem, bool | None] = {}
        for k, v in dict(data.get("rigor") or {}).items():
            item = RigorItem(k)
            if v is None or isinstance(v, bool):
                rigor[item] = v
            else:
                _skip(event, f"rigor item {item.value} is not a boolean: {v!r}")
    except (ValidationError, ValueError, TypeError) as exc:
        _skip(event, exc)
        return
    if version is not None and point.rubric_version is not None and version != point.rubric_version:
        point.scores = scores  # a new rubric: older scores are not mixed in
    else:
        point.scores.update(scores)
    if version is not None:
        point.rubric_version = str(version)
    point.rigor.update(rigor)
    _apply_evidence(point)
    _bump(state, point, event)


def _on_venue_assessed(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    try:
        new = [VenueVerdict.model_validate(v) for v in list(event.data.get("verdicts") or [])]
    except (ValidationError, TypeError) as exc:
        _skip(event, exc)
        return
    # One verdict per target: the latest wins (also within one batch, and duplicates already in the
    # state collapse); a target keeps the position where it first appeared.
    current: dict[str, VenueVerdict] = {}
    for verdict in [*point.venue_fit, *new]:
        current[verdict.target_id] = verdict
    point.venue_fit = list(current.values())
    fresh = {verdict.target_id for verdict in new}
    point.outdated_verdicts = [target for target in point.outdated_verdicts if target not in fresh]
    point.outdated_reasons = {k: v for k, v in point.outdated_reasons.items() if k not in fresh}
    _bump(state, point, event)


def _on_verdicts_outdated(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    reason = str(event.data.get("reason") or "evidence")
    known = {v.target_id for v in point.venue_fit}
    added = [
        t
        for t in dict.fromkeys(str(x) for x in event.data.get("targets") or [])
        if t in known and t not in point.outdated_verdicts
    ]
    point.outdated_verdicts = [*point.outdated_verdicts, *added]
    point.outdated_reasons = {**point.outdated_reasons, **dict.fromkeys(added, reason)}
    _bump(state, point, event)


def _on_flagged(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    data = event.data
    try:
        flag = PointFlag(data.get("flag"))
    except ValueError:
        return
    value = data.get("value", True)
    if not isinstance(value, bool):
        _skip(event, f"flag value is not a boolean: {value!r}")
        return
    reason = data.get("reason")
    flags = point.flags
    if flag is PointFlag.PAUSED:
        flags.paused = value
        flags.paused_reason = reason if value and isinstance(reason, str) and reason else None
    elif flag is PointFlag.FAILED:
        flags.failed = value
    else:
        flags.stale = value
        if not value:
            flags.stale_reasons = []
        elif isinstance(reason, str) and reason and reason not in flags.stale_reasons:
            flags.stale_reasons.append(reason)
    _bump(state, point, event)


def _on_pinned(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    point.pinned = event.type == PINNED
    _bump(state, point, event)


def _new_sentence(point: ResearchPoint, *texts: str | None) -> bool:
    """One of ``texts`` is not what the user said about the point already: an earlier "do not pass on" was
    about the old sentence."""
    last = point.ratings[-1] if point.ratings else None
    said = {point.archive_reason, *((last.reason, last.known_work) if last else ())}
    return any(text and text not in said for text in texts)


def _on_archived(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    data = event.data
    from_ = _status(data.get("from"), point.status)
    if point.status is not PointStatus.ARCHIVED:
        point.archived_from = from_
    point.status = PointStatus.ARCHIVED
    reason = data.get("reason")
    reason = reason if isinstance(reason, str) and reason else None
    if event.actor.kind == "user" and _new_sentence(point, reason):
        point.note_withheld = False
    point.archive_reason = reason
    point.negative_memory = bool(data.get("negative_memory", False))
    if isinstance(data.get("rounds_unselected"), int):
        point.rounds_unselected = data["rounds_unselected"]
    _history(point, event, from_=from_, to=PointStatus.ARCHIVED, action=str(data.get("action", "archive")))
    _bump(state, point, event)


def _on_restored(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    to = _status(event.data.get("to"))
    if to is None:
        return
    point.status = to
    point.archived_from = None
    point.archive_reason = None
    point.negative_memory = False
    point.rounds_unselected = 0
    _history(point, event, from_=PointStatus.ARCHIVED, to=to, action="restore")
    _bump(state, point, event)


def _on_purged(state: PointsState, event: Event) -> None:
    pid = event.subject
    if not pid or pid not in state.points:
        return
    del state.points[pid]
    state.purged.add(pid)
    state.question_owner = {q: p for q, p in state.question_owner.items() if p != pid}
    state._rows.pop(pid, None)
    state.last_seq.pop(pid, None)


def _on_concluded(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    if "conclusion" not in event.data:
        return
    _bump(state, point, event)


def _on_aged(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    rounds = event.data.get("rounds_unselected")
    if isinstance(rounds, int) and rounds >= 0:
        point.rounds_unselected = rounds
    _bump(state, point, event)


def _on_fix_marked(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    check = point.reasoning_check
    done = event.data.get("done")
    if check is None or not isinstance(done, bool):
        _skip(event, "missing reasoning check or invalid done value")
        return
    for defect in check.defects:
        if defect.id == event.data.get("defect_id") and defect.state == "todo":
            defect.done = done
            _bump(state, point, event)
            return
    _skip(event, "unknown defect or not a to-do item")


def _on_score_reviewed(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    data = event.data
    try:
        dim = Dimension(data.get("dimension"))
    except ValueError:
        _skip(event, f"unknown dimension {data.get('dimension')!r}")
        return
    score = point.scores.get(dim)
    if score is None:
        _skip(event, f"dimension {dim.value} is not scored")
        return
    note = data.get("note")
    try:
        review = ScoreReview(
            value=data.get("value"),
            previous_value=data.get("previous_value", score.value),
            note=note if isinstance(note, str) else "",
            actor=event.actor,
            ts=event.ts,
        )
    except ValidationError as exc:
        _skip(event, exc)
        return
    point.scores[dim] = score.model_copy(
        update={"value": review.value, "needs_human_review": False, "human_review": review}
    )
    _bump(state, point, event)


def _on_evidence_recorded(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    raw = event.data.get("evidence")
    if not isinstance(raw, dict):
        _skip(event, "evidence is not an object")
        return
    data = {
        k: v
        for k, v in raw.items()
        if k not in ("recorded_by", "recorded_at", "recorded_seq", "void_runs", "card_changed")
    }
    try:
        evidence = ExperimentEvidence.model_validate(data)
    except ValidationError as exc:
        _skip(event, exc)
        return
    point.experiment_evidence = evidence.model_copy(
        update={"recorded_by": event.actor, "recorded_at": event.ts, "recorded_seq": event.seq}
    )
    _clear_stale_reasons(point, "evidence_run_void", "evidence_card_changed")
    _apply_evidence(point)
    _outdate_verdicts(point)
    _bump(state, point, event)


def _on_literature_checked(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    point.literature_checked_at = event.ts
    _bump(state, point, event)


def _on_note_withheld(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None:
        return
    withheld = event.data.get("withheld")
    if not isinstance(withheld, bool):
        _skip(event, f"withheld is not a boolean: {withheld!r}")
        return
    point.note_withheld = withheld
    _bump(state, point, event)


def _on_rated(state: PointsState, event: Event) -> None:
    point = _target(state, event)
    if point is None or event.actor.kind != "user":
        return
    try:
        rating = PointRating.model_validate(
            {**event.data, "actor": event.actor, "ts": event.ts, "seq": event.seq}
        )
    except ValidationError as exc:
        _skip(event, exc)
        return
    if _new_sentence(point, rating.reason, rating.known_work):
        point.note_withheld = False
    point.ratings.append(rating)
    _bump(state, point, event)


# --------------------------------------------------------------------------------------------
# cross-module reducers
# --------------------------------------------------------------------------------------------


def _on_question_created(state: PointsState, event: Event) -> None:
    data = event.data
    qid = event.subject or data.get("display_id")
    pid = data.get("point_id")
    if not qid or not isinstance(pid, str) or not data.get("blocking"):
        return
    point = state.points.get(pid)
    if point is None:
        return
    state.question_owner[qid] = pid
    point.flags.open_blocking_questions.add(qid)
    _changed(state, pid, event)


def _on_question_closed(state: PointsState, event: Event) -> None:
    qid = event.subject or event.data.get("display_id")
    if not qid:
        return
    pid = state.question_owner.pop(qid, None)
    if pid is None:
        return
    point = state.points.get(pid)
    if point is None:
        return
    point.flags.open_blocking_questions.discard(qid)
    _changed(state, pid, event)


def _on_budget_charged(state: PointsState, event: Event) -> None:
    data = event.data
    pid = data.get("point_id")
    cost = data.get("cost_usd")
    if not isinstance(pid, str) or isinstance(cost, bool) or not isinstance(cost, int | float):
        return
    if not math.isfinite(cost):
        _skip(event, f"cost_usd is not finite: {cost!r}")
        return
    point = state.points.get(pid)
    if point is None:
        return
    point.cost_usd = round(point.cost_usd + float(cost), 10)
    _changed(state, pid, event)


def _on_run_voided(state: PointsState, event: Event) -> None:
    """``run.marked`` with ``mark == "void"``: void is final, so there is no reverse case."""
    if event.data.get("mark") != "void":
        return
    rid = event.subject
    if not rid:
        return
    for point in state.points.values():
        evidence = point.experiment_evidence
        if evidence is None or rid not in evidence.used_run_ids or rid in evidence.void_runs:
            continue
        evidence.void_runs.append(rid)
        _invalidate_evidence(point, "evidence_run_void")
        _changed(state, point.id, event)


# --------------------------------------------------------------------------------------------
# entity rows + registration
# --------------------------------------------------------------------------------------------


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _row(state: PointsState, point: ResearchPoint) -> EntityRow:
    return EntityRow(
        kind="point",
        id=point.id,
        status=point.status.value,
        revision=point.revision,
        data={
            "title": point.title,
            "slug": point.slug,
            "origin": point.origin.value,
            "stage": point.stage.value if point.stage else None,
            "direction_id": point.direction_id,
            "pinned": point.pinned,
            "needs_input": point.flags.needs_input,
            "paused": point.flags.paused,
            "failed": point.flags.failed,
            "stale": point.flags.stale,
            "negative_memory": point.negative_memory,
            "cost_usd": point.cost_usd,
            "rubric_version": point.rubric_version,
            "scores": {d.value: s.value for d, s in point.scores.items()},
            "evidence_type": point.evidence_type.value if point.evidence_type else None,
            "conclusion": point.conclusion.value.value if point.conclusion else None,
            "primary_venue": point.primary_venue,
            "venue_fit": {v.target_id: v.level.value for v in point.venue_fit},
            "created_at": _iso(point.created_at),
            "updated_at": _iso(point.updated_at),
        },
        updated_seq=state.last_seq.get(point.id),
    )


def _entity_rows(state: PointsState) -> Iterator[EntityRow]:
    for pid, point in state.points.items():
        row = state._rows.get(pid)
        if row is None:
            row = state._rows[pid] = _row(state, point)
        yield row


_REDUCERS = {
    CREATED: _on_created,
    UPDATED: _on_updated,
    TRANSITIONED: _on_transitioned,
    SCORED: _on_scored,
    VENUE_ASSESSED: _on_venue_assessed,
    VERDICTS_OUTDATED: _on_verdicts_outdated,
    FLAGGED: _on_flagged,
    PINNED: _on_pinned,
    UNPINNED: _on_pinned,
    ARCHIVED: _on_archived,
    RESTORED: _on_restored,
    PURGED: _on_purged,
    CONCLUDED: _on_concluded,
    AGED: _on_aged,
    FIX_MARKED: _on_fix_marked,
    SCORE_REVIEWED: _on_score_reviewed,
    EVIDENCE_RECORDED: _on_evidence_recorded,
    LITERATURE_CHECKED: _on_literature_checked,
    NOTE_WITHHELD: _on_note_withheld,
    RATED: _on_rated,
    "question.created": _on_question_created,
    "question.answered": _on_question_closed,
    "question.cancelled": _on_question_closed,
    "budget.charged": _on_budget_charged,
    "run.marked": _on_run_voided,
}

register_slice(SLICE_NAME, initial=PointsState, reducers=_REDUCERS, entity_rows=_entity_rows)

from orange_core.points.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()


def project_point(
    events: Iterable[Event], pid: str, *, before_seq: int | None = None
) -> ResearchPoint | None:
    """Replay ``events`` (up to ``before_seq`` exclusive) for one point ``pid``.

    Includes ``run.marked`` events so experiment-evidence invalidation and its stale reasons match
    the live projection at ``before_seq`` — including on event logs written by older versions.
    """
    state = PointsState()
    for event in events:
        if before_seq is not None and event.seq >= before_seq:
            break
        if event.subject == pid or event.type == "run.marked":
            reducer = _REDUCERS.get(event.type)
            if reducer is not None:
                reducer(state, event)
    return state.get(pid)


def simulate(
    state: PointsState, new_events: Iterable[NewEvent], *, ts: datetime, first_seq: int = 1
) -> PointsState:
    """Apply ``new_events`` to a deep copy of the points they concern and return that copy.

    Used by the service to compute derived data (the card conclusion) of the state *after* a change
    before committing it. ``state`` is not modified.
    """
    batch = list(new_events)
    out = state.subset({e.subject for e in batch if e.subject})
    for offset, new in enumerate(batch):
        event = Event(
            seq=first_seq + offset,
            id="evt_simulated",
            ts=ts,
            type=new.type,
            actor=new.actor if isinstance(new.actor, Actor) else Actor.model_validate(new.actor),
            subject=new.subject,
            data=copy.deepcopy(new.data),
            idem=new.idem,
        )
        reducer = _REDUCERS.get(event.type)
        if reducer is not None:
            reducer(out, event)
    return out
