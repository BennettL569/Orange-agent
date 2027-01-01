"""The user's judgement of research points: the blind rating, and what the explorers are told about the user's
opinions (``orange_core.explore.judgement``).

* ``GET …/ratings/next`` → ``{job_id, done, size, pid, digest, ticket, card, score_seen, seen_on}``: the research point
  to rate next, of the latest finished exploration that brought new ones, as a colleague would see it. Nothing in it
  comes from Orange's judgement, and a client must show nothing else before the answer. ``pid`` … ``seen_on`` are null
  when nothing waits. ``score_seen`` (``yes`` | ``no`` | ``unknown``): whether the web interface on this computer has
  shown the point with its score, and ``seen_on`` when first; with ``unknown`` the client has to ask.
* ``POST …/ratings:seen`` ``{ids}`` → 204: the client shows these research points with Orange's score or conclusion.
  Kept in the Orange home, not in the project, also when that is read-only; ids without a point are ignored.
* ``POST …/ratings:skip`` ``{pid}`` (do not offer this point again) or ``{rest: true, job_id?}`` (the rest of
  the set; with ``job_id`` only while it is still the set of that exploration) → as ``GET …/ratings/next``.
* ``POST …/points/{pid}/rating`` ``{answer: worth | not_worth | unsure, reason?, known_work?, digest, ticket?,
  seen_before}`` → ``{rating, orange, point: {id, title, revision, status, note_withheld}}``. ``digest``: of the text the user
  read (from the blind card, or ``card_digest`` of ``GET …/points/{pid}``); another text by now → 409
  ``point.rating_changed`` and nothing is saved. The answer counts as blind (``rating.not_blind`` null) only
  with the ``ticket`` of the blind card, ``seen_before: false`` and nothing done with the point before. The
  same answer again writes nothing and answers the same. ``orange``: Orange's view at that moment, the worst
  finding of its check (``defect``) and, when novelty is the reason, the ``closest_work``. A draft → 409
  ``point.rating_refused``.
* ``GET …/judgement`` → ``{enabled, passed_on: {lines: [{text, ids, source}], count, left_out}, withheld: [{text,
  ids, source}], imported: {ratings, reasons, mine: bool | null} | null, ratings: [{id, title, changed, rating}],
  table: {target, n, rows: [{checked, conclusion, worth, not_worth, unsure}], excluded: {not_blind,
  older_rubric, other_target}}}``. ``source`` (``rating`` | ``archive``): where the sentence was typed, so where a
  correction of it goes. ``passed_on.lines`` joined with line breaks is,
  character for character, the ``researcher_notes`` block of the explorer prompts an exploration would send
  now. With ``enabled`` false (``[explore] use_my_reasons``) it is what would be sent. A client that showed
  this before it starts an exploration sends ``use_my_reasons: true`` with the job; without it nothing is
  passed on. ``ratings``: the user's present answer per point, newest first. ``table``: the first blind answer
  per point next to Orange's conclusion then, for the project's present target and rubric.
* ``POST …/judgement:withhold`` ``{ids, withheld}`` → the same view: do not pass on what the user has written about
  these research points so far, or pass it on again (404 ``point.not_found``). A point without a sentence of the
  user's is left as it is. A new sentence about a point is passed on; one that was held back never is until
  ``withheld: false``, also when it is saved again next to a newly named work.
* ``POST …/judgement:claim`` ``{mine}`` → the same view: whose the opinions from before an import are. The
  answer can be changed; a further import asks again. Without an import nothing is written.
"""

from __future__ import annotations

from typing import Self

from fastapi import APIRouter
from orange_core.explore.judgement import (
    JudgementView,
    NextToRate,
    OrangeView,
    claim,
    judgement_view,
    next_to_rate,
    orange_view,
    skip_rating,
)
from orange_core.explore.scores_seen import mark_scores_seen
from orange_core.points import PointStatus
from orange_core.points.model import PointRating, RatingAnswer
from orange_core.points.ratings import MAX_KNOWN_WORK_CHARS, MAX_REASON_CHARS, held_back, my_rating
from pydantic import BaseModel, Field, model_validator

from orange_server.routes import ActorDep, WorkspaceDep

router = APIRouter(tags=["judgement"])


class WithholdRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500, description="Research points")
    withheld: bool = Field(strict=True, description="true: do not pass on; false: pass on again")


class ClaimRequest(BaseModel):
    mine: bool = Field(strict=True, description="Whether the opinions from before the import are the user's")


class RateRequest(BaseModel):
    answer: RatingAnswer = Field(description="Is this worth a week of your work?")
    reason: str | None = Field(default=None, max_length=MAX_REASON_CHARS, description="Why (one sentence)")
    known_work: str | None = Field(
        default=None, max_length=MAX_KNOWN_WORK_CHARS, description="Work that has done it already (never looked up)"
    )
    digest: str = Field(max_length=200, description="Digest of the text that was read")
    ticket: str | None = Field(default=None, max_length=200, description="Of the blind card; without it: not blind")
    seen_before: bool = Field(strict=True, description="The user had seen Orange's view of the point before")


class ScoresSeenRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=5000, description="Research points shown with Orange's view")


class SkipRatingRequest(BaseModel):
    """Either ``pid`` or ``rest: true``."""

    pid: str | None = None
    rest: bool = False
    job_id: str | None = Field(default=None, description="With rest: the exploration whose set the user was shown")

    @model_validator(mode="after")
    def _one_of(self) -> Self:
        if (self.pid is None) is not self.rest:
            raise ValueError("send either pid or rest: true")
        return self


class RatedPoint(BaseModel):
    id: str
    title: str
    revision: int
    status: PointStatus
    note_withheld: bool
    """The user's words about the point are not passed on to the explorers."""


class RatingResult(BaseModel):
    rating: PointRating
    orange: OrangeView
    point: RatedPoint


@router.get("/workspaces/{ws}/ratings/next")
def get_next_rating(ow: WorkspaceDep) -> NextToRate:
    return next_to_rate(ow.workspace)


@router.post("/workspaces/{ws}/ratings:seen", status_code=204)
def scores_seen(ow: WorkspaceDep, body: ScoresSeenRequest) -> None:
    mark_scores_seen(ow.id, [pid for pid in body.ids if ow.points.exists(pid)])


@router.post("/workspaces/{ws}/ratings:skip")
def skip_ratings(ow: WorkspaceDep, body: SkipRatingRequest, actor: ActorDep) -> NextToRate:
    skip_rating(ow.points, body.pid, job_id=body.job_id, actor=actor)
    return next_to_rate(ow.workspace)


@router.post("/workspaces/{ws}/points/{pid}/rating")
def rate_point(ow: WorkspaceDep, pid: str, body: RateRequest, actor: ActorDep) -> RatingResult:
    point = ow.points.rate(pid, **body.model_dump(), actor=actor)
    state = ow.workspace.state
    rating = my_rating(state, point)
    assert rating is not None
    return RatingResult(
        rating=rating,
        orange=orange_view(point, rating),
        point=RatedPoint(
            id=point.id, title=point.title, revision=point.revision, status=point.status,
            note_withheld=held_back(state, point),
        ),
    )


@router.get("/workspaces/{ws}/judgement")
def get_judgement(ow: WorkspaceDep) -> JudgementView:
    return judgement_view(ow.workspace)


@router.post("/workspaces/{ws}/judgement:withhold")
def withhold_notes(ow: WorkspaceDep, body: WithholdRequest, actor: ActorDep) -> JudgementView:
    ow.points.withhold_notes(body.ids, body.withheld, actor=actor)
    return judgement_view(ow.workspace)


@router.post("/workspaces/{ws}/judgement:claim")
def claim_opinions(ow: WorkspaceDep, body: ClaimRequest, actor: ActorDep) -> JudgementView:
    claim(ow.workspace, body.mine, actor=actor)
    return judgement_view(ow.workspace)
