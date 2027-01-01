"""What the explorers are told about the user's opinions (``orange_core.explore.judgement``).

* ``GET …/judgement`` → ``{enabled, passed_on: {lines: [{text, ids}], count, left_out}, withheld: [{text,
  ids}], imported: {reasons, mine: bool | null} | null}``. ``passed_on.lines`` joined with line breaks is,
  character for character, the ``researcher_notes`` block of the explorer prompts an exploration would send
  now. With ``enabled`` false (``[explore] use_my_reasons``) it is what would be sent. A client that showed
  this before it starts an exploration sends ``use_my_reasons: true`` with the job; without it nothing is
  passed on.
* ``POST …/judgement:withhold`` ``{ids, withheld}`` → the same view: do not pass on the sentences about these
  research points, or pass them on again (404 ``point.not_found``). A point without a sentence of the
  user's is left as it is. A new sentence about a point is passed on again.
* ``POST …/judgement:claim`` ``{mine}`` → the same view: whose the opinions from before an import are. The
  answer can be changed; a further import asks again. Without an import nothing is written.
"""

from __future__ import annotations

from fastapi import APIRouter
from orange_core.explore.judgement import JudgementView, claim, judgement_view
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, WorkspaceDep

router = APIRouter(tags=["judgement"])


class WithholdRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500, description="Research points")
    withheld: bool = Field(strict=True, description="true: do not pass on; false: pass on again")


class ClaimRequest(BaseModel):
    mine: bool = Field(strict=True, description="Whether the opinions from before the import are the user's")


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
