"""Research points: list / detail / add / edit / actions / view sync (plan §5.2, §5.3).

* ``GET …/points?status=&origin=&archived=&sort=`` → ``{items: [PointSummary + needs_human_review]}``
* ``GET …/points/{pid}`` → the core ``ResearchPoint`` plus computed ``composite``, ``composites``,
  ``primary_target``, ``legacy_scores``, ``passes_gates``, ``needs_human_review``, ``revision_pending``,
  ``check_outdated`` (the last check judged another text), ``highest_target``, ``can_revise``, ``open_fixes``
  (null without a check), ``earlier_review_rule``, ``ratings`` (only the user's own, oldest first) and
  ``card_digest`` (names the text in ``POST …/points/{pid}/rating``, ``routes/judgement.py``)
* ``POST …/points`` ``{idea, title?, hypothesis?, method?, dataset?, datasets?, papers?, pdfs?, venue?, draft?}``
  → 201 point (+ ``draft_job``). ``papers``: DOIs, arXiv ids, OpenAlex / DBLP keys or titles; ``pdfs``: at most 5,
  each one of ``{name, content_base64}`` (≤ 10 MiB), ``{path}`` (an absolute local path, ≤ 50 MiB) or
  ``{name?, stored: {path, sha256}}`` (a PDF uploaded before with ``POST …/points:pdf``), stored as
  ``references/pdf/<sha256[:12]>-<name>.pdf`` (422 ``points.pdf_rejected``, ``details.reason`` ``not_pdf`` /
  ``too_large`` / ``too_many`` / ``invalid_base64`` / ``not_a_file`` / ``empty``). ``venue``: a venue or tier
  profile id (422 ``venues.not_found``); the canonical id is stored. ``draft: true`` (plan §5.2.1): the point
  starts as a card **draft** and a ``draft`` job completes the card (``draft_job``: its id, ``null`` when no job
  host runs); the user then confirms it. Without it (the default, as before) the point is ``unverified``.
* ``POST …/points:pdf`` ``{name, content_base64}`` → 201 ``{name, path, sha256, size}``: stores one PDF (≤ 10 MiB)
  under ``references/pdf/`` for a point about to be added (``pdfs: [{stored: {path, sha256}}]``). A browser
  uploads each PDF in its own request: every request body stays under the server's 16 MiB cap, so five PDFs
  of 10 MiB each can be given. The same file twice is stored once; a PDF no point uses stays in the
  git-ignored folder. Refusals as for ``pdfs`` above.
* ``POST …/points/{pid}/confirm`` ``{revision?, patch?}`` → 200 point: confirms a card draft (``draft`` →
  ``unverified``, queued at once with ``[points] verify_mode = "auto"``) with the edits of ``patch`` applied
  first; its open questions are withdrawn. Stale ``revision`` → 409 ``conflict``; not a draft → 409
  ``point.invalid_transition``. ``verify`` of a draft is refused (``details.reason = not_confirmed``).
* ``PATCH …/points/{pid}`` ``{revision, patch: {...}}`` (or the fields flat next to ``revision``)
* ``POST …/points/{pid}/{verify|select|archive|restore|pin|unpin|pause|resume}``
  ``{revision?, reason?, direction_confirmed?, primary_venue?, negative_memory?, revise?}``. A stale
  ``revision`` is 409 ``conflict``; refusals are 409 ``point.invalid_transition`` with
  ``details.reason``. ``archive`` with ``negative_memory: true`` keeps explorations from suggesting the
  idea again (always so for a rejected / below_bar point); on an archived point ``reason`` and / or
  ``negative_memory: true`` change its reason and its block without a restore (``reason: ""`` removes a
  typed one; nothing to change → 409 ``already_archived``).
  ``verify`` is ``enqueue`` (candidate) / ``request_verify`` (unverified) /
  ``retry`` (inconclusive) / ``recheck`` (verified, below_bar, rejected - requires ``stale``,
  ``earlier_review_rule``, ``check_outdated``, ``revision_pending`` or an eligible ``revise`` request, else
  ``details.reason = not_stale``); a point already queued or verifying is returned
  unchanged. The action only queues the point: ``POST …/points:verify`` starts a verification job.
  ``select`` also answers ``fine_assessment: {target, planned, reason}`` (plan D11a option C): ``planned``
  → the job host starts an ``assess`` job against the primary venue's profile in the background; else
  ``reason`` = ``disabled`` / ``no_primary_venue`` / ``venue_not_found`` / ``tier_target`` (a tier primary
  target: no automatic fine pass) / ``legacy_scores`` / ``not_scored`` (the job would skip the point) /
  ``up_to_date`` / ``already_running`` / ``unavailable`` (no job host).
* ``POST …/points/{pid}/{start_work|advance_stage|complete}`` — the work stages after ``selected``
  (plan §5.2): ``advance_stage`` takes ``stage`` (``planning … reviewing``); going back to an earlier
  stage needs a ``reason`` (409 ``point.invalid_transition``, ``details.reason =
  stage_backward_needs_reason``).
* ``POST …/points/{pid}/purge`` ``{confirm: true, revision?}`` → 204: deletes an archived point for good
  (its events stay in the log). Without ``confirm`` 422 ``point.purge_not_confirmed``.
* ``POST …/points/{pid}/resume`` of a point paused because its own budget ran out (``flags.paused_reason
  = "budget"``) is refused with 409 ``budget.point_exhausted`` while that budget is still used up:
  raise it first (``POST …/budget/raise {scope: "point"}`` resumes the point).
* ``POST …/points/{pid}/scores/{dimension}/review`` ``{revision?, value?, note}`` — the user's review of
  a score the judges disagreed on (``needs_human_review``): keeps the mean, or sets ``value`` (0–5);
  the note is required. Refusals: 409 ``point.score_review_refused`` (``details.reason`` =
  ``not_scored`` / ``legacy_scores`` / ``not_flagged``).
* ``POST …/points/{pid}/fixes/{defect_id}`` ``{done: bool, revision?}`` → point detail. Tick or reopen a
  to-do item. Stale revision → 409 ``conflict``; refused → 409 ``point.fix_refused`` (``details.reason``
  = ``no_check`` / ``no_such_item`` / ``not_a_fix`` / ``busy``: queued or being verified).
* ``POST …/points/{pid}/evidence`` ``{metric, split?, better, method, baseline, ablation?, rigor?,
  rigor_notes?, revision?, plan_seq?, dry_run?}`` — record experiment evidence from imported runs (design §8.1).
  ``dry_run``: 200 ``{dry_run, revision, plan_seq, evidence, passes, status: {from, to}, conclusion, assessment}``,
  writes nothing (works read-only, ignores ``revision`` and ``plan_seq``); else the point detail plus ``assessment:
  {targets, planned, reason}`` (``unavailable`` without a job host). With a locked experiment plan ``evidence.plan``
  holds what it says about two of the rigor items (``routes/plans.py``). Refusals: 422
  ``point.evidence_runs_refused`` / ``point.evidence_split_ambiguous`` / ``point.evidence_metric_unknown``, 409
  ``point.evidence_refused`` (a status that cannot record), 409 ``conflict`` (stale ``revision`` or ``plan_seq``).
* ``POST …/points/{pid}/sync`` — import hand edits of ``points/<id>-<slug>/point.md``.
"""

from __future__ import annotations

import base64
import binascii
import logging
import re
from collections.abc import Callable
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query, Response
from fastapi.concurrency import run_in_threadpool
from orange_core.errors import ConflictError, OrangeError, ValidationFailed
from orange_core.explore.references import (
    MAX_PATH_PDF_BYTES,
    MAX_PDFS,
    MAX_UPLOAD_PDF_BYTES,
    REFERENCE_PDF_DIR,
    PdfRejected,
    SourceMissing,
    store_reference_pdf,
    stored_file,
)
from orange_core.points import (
    Action,
    InvalidTransition,
    PointStatus,
    PurgeNotConfirmed,
    ResearchPoint,
    archive_reason_entry,
    card_digest,
    done_by_user,
    revision_pending,
)
from orange_core.points.drafting import confirm_draft
from orange_core.points.experiment_evidence import EvidenceRequest
from orange_core.points.model import ReferencePdf
from orange_core.points.ratings import held_back, my_ratings, note_source, unwanted
from orange_core.points.scoring import is_legacy, passes_ranking_gates
from orange_core.points.service import VERIFY_ACTIONS, revise_refusal_reason
from orange_core.points.states import Stage
from orange_core.venues.errors import VenueNotFound
from pydantic import BaseModel, ConfigDict, Field

from orange_server.routes import ActorDep, LocalPath, StateDep, WorkspaceDep, items
from orange_server.workspaces import OpenWorkspace

router = APIRouter(tags=["points"])
log = logging.getLogger(__name__)

#: base64 of a PDF of :data:`MAX_UPLOAD_PDF_BYTES` (4/3 of it, plus line breaks).
MAX_PDF_BASE64_CHARS = 14 * 1024 * 1024

POINT_ACTIONS = (
    "verify",
    "select",
    "start_work",
    "advance_stage",
    "complete",
    "archive",
    "restore",
    "purge",
    "pin",
    "unpin",
    "pause",
    "resume",
)


class PointBudgetExhausted(ConflictError):
    """``resume`` of a point paused because its own budget ran out, while that budget is still used up."""

    code = "budget.point_exhausted"


class StoredPdf(BaseModel):
    """A PDF stored before with ``POST …/points:pdf`` (its answer's ``path`` and ``sha256``)."""

    path: str = Field(max_length=400, description="references/pdf/<sha256[:12]>-<name>.pdf")
    sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class PdfUpload(BaseModel):
    """A PDF given with a point: its content (``name`` + ``content_base64``), a file on this machine, or a
    PDF uploaded before (``stored``). Exactly one of the three."""

    name: str | None = Field(default=None, max_length=255, description="File name (with content_base64)")
    content_base64: str | None = Field(default=None, max_length=MAX_PDF_BASE64_CHARS)
    path: LocalPath | None = Field(default=None, description="Or an absolute path of a PDF on this machine")
    stored: StoredPdf | None = Field(default=None, description="Or a PDF uploaded with POST …/points:pdf")


class UploadPdfRequest(BaseModel):
    """One PDF for a point about to be added (``POST …/points:pdf``)."""

    name: str = Field(min_length=1, max_length=255, description="File name")
    content_base64: str = Field(max_length=MAX_PDF_BASE64_CHARS, description="At most 10 MiB of PDF")


class AddPointRequest(BaseModel):
    idea: str = Field(min_length=1, max_length=20_000, description="A single sentence is enough")
    title: str | None = Field(default=None, max_length=500)
    hypothesis: str | None = Field(default=None, max_length=20_000)
    method: str | None = Field(default=None, max_length=20_000)
    dataset: str | None = Field(default=None, max_length=2_000)
    datasets: list[Annotated[str, Field(max_length=2_000)]] = Field(default_factory=list, max_length=20)
    papers: list[Annotated[str, Field(max_length=2_000)]] = Field(
        default_factory=list, max_length=100, description="DOIs, arXiv ids, OpenAlex / DBLP keys or paper titles"
    )
    pdfs: list[PdfUpload] = Field(default_factory=list, max_length=50, description=f"At most {MAX_PDFS} PDFs")
    venue: str | None = Field(default=None, max_length=200, description="A venue or tier profile id")
    draft: bool = Field(default=False, description="Start as a card draft that Orange completes (plan §5.2.1)")


class ConfirmPointRequest(BaseModel):
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")
    patch: dict[str, Any] | None = Field(default=None, description="Card edits applied before the confirmation")


class PointActionRequest(BaseModel):
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")
    reason: str | None = Field(default=None, max_length=2_000)
    direction_confirmed: bool = False
    primary_venue: str | None = Field(default=None, max_length=200)
    negative_memory: bool = Field(default=False, description="archive: never suggest this research point again")
    stage: Stage | None = Field(default=None, description="advance_stage: the stage to move to")
    confirm: bool = Field(default=False, description="purge: must be true (deleting cannot be undone)")
    revise: bool = Field(
        default=False,
        description="verify: re-queue an eligible point for revision, including verified points with open fixes",
    )


class MarkFixRequest(BaseModel):
    done: bool = Field(strict=True)
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")


class ScoreReviewRequest(BaseModel):
    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")
    value: float | None = Field(
        default=None, ge=0, le=5, allow_inf_nan=False, description="The score you settle on; omitted: keep the mean"
    )
    note: str = Field(min_length=1, max_length=2_000, description="Why (shown with the score)")


class PointEvidenceRequest(EvidenceRequest):
    """Body of ``POST …/points/{pid}/evidence``: the evidence request (design §2) plus ``revision``,
    ``plan_seq`` and ``dry_run``. Unknown rigor items are a validation error (422)."""

    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")
    plan_seq: int | None = Field(default=None, ge=0, description="plan_seq of the preview (stale → 409)")
    dry_run: bool = Field(default=False, description="Preview only: writes nothing, ignores revision and plan_seq")


class PatchPointRequest(BaseModel):
    model_config = ConfigDict(extra="allow")

    revision: int = Field(ge=0)
    patch: dict[str, Any] | None = None


# --- serialisation ----------------------------------------------------------------------------
def _needs_review(point: ResearchPoint) -> bool:
    return any(score.needs_human_review for score in point.scores.values())


def _has_active_verify_job(ow: OpenWorkspace, pid: str) -> bool:
    jobs = getattr(ow, "jobs", None)
    if jobs is None:
        return False
    from orange_core.jobs import JobKind

    return any(
        job.kind == JobKind.VERIFY and pid in (job.params or {}).get("point_ids", [])
        for job in jobs.running(JobKind.VERIFY)
    )


def _can_revise(ow: OpenWorkspace, point: ResearchPoint) -> bool:
    """Whether the point may be revised from its stored objections right now.

    Not while its latest revision still waits for a verification: a job would score that card without
    revising it again, which is what Verify offers."""
    if revise_refusal_reason(point) is not None or revision_pending(point):
        return False
    if point.flags.needs_input or point.flags.paused:
        return False
    return not _has_active_verify_job(ow, point.id)


def point_detail(ow: OpenWorkspace, point: ResearchPoint) -> dict[str, Any]:
    svc = ow.points
    data = point.as_json()
    target = svc.primary_target(point)
    summary = svc.summary(point)
    data["primary_target"] = target
    data["composite"] = svc.composite_for(point, target)
    data["composites"] = svc.composites(point)
    data["legacy_scores"] = is_legacy(point)
    data["passes_gates"] = passes_ranking_gates(point)
    data["needs_human_review"] = _needs_review(point)
    data["can_revise"] = _can_revise(ow, point)
    data["open_fixes"] = summary.open_fixes
    data["earlier_review_rule"] = summary.earlier_review_rule
    data["revision_pending"] = revision_pending(point)
    data["check_outdated"] = summary.check_outdated
    # with ``negative_memory``, only the user's "no" (archived, or "not worth it") also keeps reworded versions away
    data["archived_by_user"] = unwanted(ow.workspace.state, point)
    data["archive_reason_typed"] = done_by_user(archive_reason_entry(point))
    data["ratings"] = [r.model_dump(mode="json") for r in my_ratings(ow.workspace.state, point)]
    data["note_withheld"] = held_back(ow.workspace.state, point)
    data["note_source"] = note_source(ow.workspace.state, point)
    del data["held_back"]
    data["card_digest"] = card_digest(point)
    data["highest_target"] = (
        {"target_id": summary.best_target, "level": summary.best_level.value if summary.best_level else None}
        if summary.best_target
        else None
    )
    # non-blocking assumptions Orange recorded for this point, each with its basis (plan §5.6)
    data["assumptions"] = [
        a.model_dump(mode="json") for a in ow.questions.list_assumptions(point_id=point.id)
    ]
    evidence = point.experiment_evidence
    if evidence is not None:
        data["experiment_evidence"] = {
            **data["experiment_evidence"],
            "valid": evidence.valid,
            "passes": evidence.passes,
        }
    return data


def _statuses(values: list[str] | None) -> list[str] | None:
    if not values:
        return None
    out = [s.strip() for v in values for s in v.split(",") if s.strip()]
    return out or None


# --- routes -----------------------------------------------------------------------------------
@router.get("/workspaces/{ws}/points")
def list_points(
    ow: WorkspaceDep,
    status: Annotated[list[str] | None, Query(description="Status filter (repeat or comma-separate)")] = None,
    origin: Annotated[Literal["agent", "user"] | None, Query()] = None,
    archived: Annotated[bool, Query(description="Include archived points")] = False,
    sort: Annotated[Literal["primary_score", "created", "updated"], Query()] = "primary_score",
) -> dict[str, Any]:
    svc = ow.points
    rows = svc.list(status=_statuses(status), origin=origin, include_archived=archived, sort=sort)
    state = ow.workspace.state.points
    out = []
    for row in rows:
        data = row.model_dump(mode="json")
        point = state.get(row.id)
        data["needs_human_review"] = _needs_review(point) if point is not None else False
        out.append(data)
    return items(out, total=len(out))


class UnknownVenue(ValidationFailed):
    """The venue of a point / an import names no venue or tier profile (422, as for project targets)."""

    code = VenueNotFound.code


def validate_venue(ow: OpenWorkspace, venue: str | None) -> str | None:
    """The canonical profile id of a venue a user names, ``None`` for none; 422 ``venues.not_found`` when
    no venue / tier profile has this id."""
    venue = (venue or "").strip()
    if not venue:
        return None
    if not ow.venues.has(venue):
        raise UnknownVenue(f"no venue or tier profile {venue!r}", details={"venue": venue})
    return ow.venues.resolve_id(venue)


def decode_base64(content: str, error: type[ValidationFailed], name: str) -> bytes:
    """Strict base64 (line breaks allowed); ``error`` with ``details.reason = invalid_base64``."""
    try:
        return base64.b64decode("".join(content.split()), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise error(f"{name}: invalid base64 content", details={"reason": "invalid_base64", "name": name}) from exc


def read_local_file(
    path: str, max_bytes: int, error: type[ValidationFailed], suffixes: tuple[str, ...]
) -> tuple[str, bytes]:
    """``(name, content)`` of an existing regular file on this machine (absolute path, one of
    ``suffixes``, at most ``max_bytes``); ``error`` with ``details.reason`` ``not_a_file`` /
    ``unsupported_type`` / ``too_large`` otherwise. The content is never echoed."""
    file = Path(path).expanduser()
    if not file.is_absolute() or not file.is_file():
        raise error("path must be an existing file", details={"reason": "not_a_file", "name": file.name})
    if file.suffix.lower() not in suffixes:
        reason = "not_pdf" if suffixes == (".pdf",) else "unsupported_type"
        raise error(f"{file.name}: unsupported file type", details={"reason": reason, "name": file.name})
    if file.stat().st_size > max_bytes:
        raise error(
            f"{file.name} is larger than {max_bytes} bytes",
            details={"reason": "too_large", "name": file.name, "max": max_bytes},
        )
    return file.name, file.read_bytes()


def store_point_pdfs(ow: OpenWorkspace, uploads: list[PdfUpload]) -> list[ReferencePdf]:
    """Validate and store the PDFs of a new point under ``references/pdf/`` (422 ``points.pdf_rejected``)."""
    if len(uploads) > MAX_PDFS:
        raise PdfRejected(
            f"at most {MAX_PDFS} PDFs per research point", details={"reason": "too_many", "max": MAX_PDFS}
        )
    files: list[tuple[str, bytes, int] | ReferencePdf] = []
    for upload in uploads:
        given = [upload.content_base64, upload.path, upload.stored]
        if sum(value is not None for value in given) != 1:
            raise PdfRejected(
                "send one of content_base64 (with name), path or stored for each PDF", details={"reason": "empty"}
            )
        if upload.stored is not None:
            files.append(stored_point_pdf(ow, upload.stored, upload.name))
        elif upload.path is not None:
            name, data = read_local_file(upload.path, MAX_PATH_PDF_BYTES, PdfRejected, (".pdf",))
            files.append((name, data, MAX_PATH_PDF_BYTES))
        else:
            name = upload.name or "paper.pdf"
            data = decode_base64(upload.content_base64 or "", PdfRejected, name)
            files.append((name, data, MAX_UPLOAD_PDF_BYTES))
    # every file is checked before any is stored
    for entry in files:
        if not isinstance(entry, ReferencePdf):
            _check_pdf(*entry)
    return [
        entry
        if isinstance(entry, ReferencePdf)
        else store_reference_pdf(ow.workspace.root, entry[0], entry[1], max_bytes=entry[2])
        for entry in files
    ]


def _check_pdf(name: str, data: bytes, limit: int) -> None:
    if not data:
        raise PdfRejected(f"{name}: the file is empty", details={"reason": "empty", "name": name})
    if len(data) > limit:
        raise PdfRejected(
            f"{name} is larger than {limit} bytes", details={"reason": "too_large", "name": name, "max": limit}
        )
    if not data.lstrip()[:5] == b"%PDF-":
        raise PdfRejected(f"{name}: not a PDF file", details={"reason": "not_pdf", "name": name})


_STORED_PREFIX = re.compile(r"^[0-9a-f]{12}-")


def stored_point_pdf(ow: OpenWorkspace, stored: StoredPdf, name: str | None = None) -> ReferencePdf:
    """The :class:`ReferencePdf` of a PDF uploaded before (``POST …/points:pdf``): a file directly in
    ``references/pdf/`` of this workspace that still has ``stored.sha256``; 422 ``points.pdf_rejected``
    (``not_a_file``) otherwise. ``name``: the name to show (default: the stored file's, without its hash)."""
    rel = PurePosixPath(stored.path)
    shown = Path((name or "").replace("\\", "/")).name[:255] or _STORED_PREFIX.sub("", rel.name) or rel.name
    if rel.parent != PurePosixPath(REFERENCE_PDF_DIR) or rel.suffix.lower() != ".pdf":
        raise PdfRejected(
            f"{shown}: not a PDF stored for a research point", details={"reason": "not_a_file", "name": shown}
        )
    try:
        path = stored_file(ow.workspace.root, str(rel), stored.sha256)
    except SourceMissing as exc:
        raise PdfRejected(
            f"{shown}: the stored PDF is missing or was changed", details={"reason": "not_a_file", "name": shown}
        ) from exc
    with path.open("rb") as fh:
        head = fh.read(1024)
    _check_pdf(shown, head, MAX_PATH_PDF_BYTES)
    size = path.stat().st_size
    if size > MAX_PATH_PDF_BYTES:
        raise PdfRejected(
            f"{shown} is larger than {MAX_PATH_PDF_BYTES} bytes",
            details={"reason": "too_large", "name": shown, "max": MAX_PATH_PDF_BYTES},
        )
    return ReferencePdf(name=shown, path=str(rel), sha256=stored.sha256, size=size)


def _add_point(ow: OpenWorkspace, body: AddPointRequest, actor: Any) -> ResearchPoint:
    venue = validate_venue(ow, body.venue)
    pdfs = store_point_pdfs(ow, body.pdfs)
    return ow.points.add_user_point(
        body.idea,
        title=body.title,
        hypothesis=body.hypothesis,
        method=body.method,
        dataset=body.dataset,
        datasets=body.datasets,
        papers=body.papers,
        pdfs=pdfs,
        venue=venue,
        draft=body.draft,
        actor=actor,
    )


async def start_draft_job(state: Any, ow: OpenWorkspace, point_ids: list[str], actor: Any) -> str | None:
    """Start a ``draft`` job for ``point_ids``; ``None`` when no job host runs or the start failed (the
    points stay drafts: the user can draft them again, or confirm and complete them by hand)."""
    from orange_server.jobs.host import get_host
    from orange_server.jobs.runner import start_job

    if get_host() is None or ow.jobs is None:
        return None
    try:
        job = await start_job(state, ow, "draft", {"point_ids": point_ids}, actor=actor)
    except OrangeError as exc:
        log.warning("cannot start the draft job of %s: %s", ", ".join(point_ids), exc.code)
        return None
    return str(job.id)


@router.post("/workspaces/{ws}/points", status_code=201)
async def add_point(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[AddPointRequest, Body()]
) -> dict[str, Any]:
    """Add a user point: ``unverified`` (queued right away with ``[points] verify_mode = "auto"``) or, with
    ``draft``, a card draft completed by a ``draft`` job (``draft_job``)."""
    point = await run_in_threadpool(_add_point, ow, body, actor)
    draft_job = await start_draft_job(state, ow, [point.id], actor) if body.draft else None
    data = await run_in_threadpool(lambda: point_detail(ow, ow.points.get(point.id)))
    data["draft_job"] = draft_job
    return data


@router.post("/workspaces/{ws}/points:pdf", status_code=201)
def upload_point_pdf(ow: WorkspaceDep, body: Annotated[UploadPdfRequest, Body()]) -> dict[str, Any]:
    """Store one PDF for a point about to be added; the answer goes into ``pdfs: [{stored: …}]`` of
    ``POST …/points`` (one PDF per request keeps every body under the server's size cap)."""
    data = decode_base64(body.content_base64, PdfRejected, body.name)
    _check_pdf(body.name, data, MAX_UPLOAD_PDF_BYTES)
    return store_reference_pdf(ow.workspace.root, body.name, data).model_dump(mode="json")


@router.get("/workspaces/{ws}/points/{pid}")
def get_point(ow: WorkspaceDep, pid: str) -> dict[str, Any]:
    return point_detail(ow, ow.points.get(pid))


@router.patch("/workspaces/{ws}/points/{pid}")
def edit_point(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[PatchPointRequest, Body()]
) -> dict[str, Any]:
    """Edit card fields (``revision`` required; stale → 409 ``conflict``)."""
    patch = dict(body.patch) if body.patch is not None else dict(body.model_extra or {})
    if not patch:
        raise ValidationFailed("nothing to change: send the fields to edit", details={"fields": []})
    point = ow.points.edit(pid, patch, expected_revision=body.revision, actor=actor)
    return point_detail(ow, point)


@router.post("/workspaces/{ws}/points/{pid}/sync")
def sync_point_view(ow: WorkspaceDep, actor: ActorDep, pid: str) -> dict[str, Any]:
    """Import edited sections of the point's Markdown view (nothing is written on conflicts)."""
    result = ow.points.sync_view(pid, actor=actor)
    return {"result": result.model_dump(mode="json"), "point": point_detail(ow, ow.points.get(pid))}


@router.post("/workspaces/{ws}/points/{pid}/confirm")
def confirm_point(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[ConfirmPointRequest | None, Body()] = None
) -> dict[str, Any]:
    """Confirm a card draft (``draft`` → ``unverified``; queued with ``verify_mode = "auto"``), with the
    edits of ``patch`` applied first; the draft's open questions are withdrawn."""
    body = body or ConfirmPointRequest()
    point = confirm_draft(
        ow.points, ow.questions, pid, patch=body.patch, expected_revision=body.revision, actor=actor
    )
    return point_detail(ow, point)


def _guarded(
    ow: OpenWorkspace, pid: str, revision: int | None, fn: Callable[[], ResearchPoint]
) -> ResearchPoint:
    """Run ``fn`` under the workspace lock after checking ``revision`` (for commands without one)."""
    with ow.workspace.transaction():
        point = ow.points.get(pid)
        if revision is not None and revision != point.revision:
            raise ConflictError(
                f"research point {pid} changed (revision {point.revision}, expected {revision})",
                details={"point_id": pid, "revision": point.revision, "expected_revision": revision},
            )
        return fn()


def _verify(ow: OpenWorkspace, pid: str, body: PointActionRequest, actor: Any) -> ResearchPoint:
    with ow.workspace.transaction():
        point = ow.points.get(pid)
        if body.revision is not None and body.revision != point.revision:
            raise ConflictError(
                f"research point {pid} changed (revision {point.revision}, expected {body.revision})",
                details={"point_id": pid, "revision": point.revision, "expected_revision": body.revision},
            )
        if body.revise:
            ow.points.check_revisable(pid, allow_queued=False)
        action = VERIFY_ACTIONS.get(point.status)
        if action is None:
            if point.status in (PointStatus.QUEUED, PointStatus.VERIFYING):
                return point
            raise InvalidTransition(point.status, Action.REQUEST_VERIFY)
        result = ow.points.transition(
            pid,
            action,
            expected_revision=body.revision,
            actor=actor,
            reason=body.reason or ("revise_requested" if body.revise else None),
            revise=body.revise,
        )
        assert result is not None
        return result


@router.post("/workspaces/{ws}/points/{pid}/fixes/{defect_id}")
def mark_fix(
    ow: WorkspaceDep, actor: ActorDep, pid: str, defect_id: str, body: Annotated[MarkFixRequest, Body()]
) -> dict[str, Any]:
    """Tick or reopen a reasoning check item without changing the verdict."""
    point = ow.points.mark_fix(pid, defect_id, body.done, expected_revision=body.revision, actor=actor)
    return point_detail(ow, point)


@router.post("/workspaces/{ws}/points/{pid}/scores/{dimension}/review")
def review_score(
    ow: WorkspaceDep,
    actor: ActorDep,
    pid: str,
    dimension: str,
    body: Annotated[ScoreReviewRequest, Body()],
) -> dict[str, Any]:
    """Settle a score the judges disagreed on (see module docstring)."""
    point = ow.points.review_score(
        pid, dimension, note=body.note, value=body.value, expected_revision=body.revision, actor=actor
    )
    return point_detail(ow, point)


def _evidence_assessment(ow: Any, point: ResearchPoint) -> dict[str, Any]:
    """What happens after the recording (the ``AutoAssessor`` decides the same way when the event
    arrives); ``point`` is the point after it (simulated for a preview). ``unavailable`` without a job
    host, handled like :func:`_fine_assessment`."""
    from orange_core.explore.assess_job import evidence_assessment_plan

    from orange_server.jobs.host import get_host

    try:
        plan = evidence_assessment_plan(point, ow.workspace.config, ow.venues)
    except Exception as exc:  # the recording happened; the answer must not fail because of this
        log.warning("cannot plan the evidence assessment of %s: %s", point.id, exc)
        return {"targets": [], "planned": False, "reason": "unavailable"}
    if plan.planned and (get_host() is None or getattr(ow, "jobs", None) is None):
        return {"targets": plan.targets, "planned": False, "reason": "unavailable"}
    return plan.as_json()


# registered before ``/{action}`` so "evidence" is not swallowed by the generic action route
@router.post("/workspaces/{ws}/points/{pid}/evidence")
async def record_evidence(
    ow: WorkspaceDep, actor: ActorDep, pid: str, body: Annotated[PointEvidenceRequest, Body()]
) -> dict[str, Any]:
    """Record experiment evidence from imported runs (design §8.1); ``dry_run`` previews without
    writing (works in a read-only workspace, ignores ``revision`` and ``plan_seq``) and answers with the two
    it was computed from: send those, and nothing is recorded when the point or its plan has changed since. A run
    imported since is no conflict: the evidence then names it as not used."""
    if body.dry_run:
        preview = await run_in_threadpool(ow.points.preview_evidence, pid, body)
        return {
            "dry_run": True,
            "revision": preview.revision,
            "plan_seq": preview.plan_seq,
            "evidence": preview.evidence.model_dump(mode="json"),
            "passes": preview.evidence.passes,
            "status": {"from": preview.status_from.value, "to": preview.status_to.value},
            "conclusion": preview.conclusion.model_dump(mode="json"),
            "assessment": await run_in_threadpool(_evidence_assessment, ow, preview.point),
        }
    point = await run_in_threadpool(
        ow.points.record_evidence,
        pid,
        body,
        expected_revision=body.revision,
        plan_seq=body.plan_seq,
        actor=actor,
    )
    data = await run_in_threadpool(lambda: point_detail(ow, point))
    data["assessment"] = await run_in_threadpool(_evidence_assessment, ow, point)
    return data


def _resume(ow: OpenWorkspace, pid: str, rev: int | None, actor: Any) -> ResearchPoint:
    def run() -> ResearchPoint:
        point = ow.points.get(pid)
        if point.flags.paused and point.flags.paused_reason == "budget":
            status = ow.budget.status("point", pid)
            if status.exhausted:
                raise PointBudgetExhausted(
                    f"the budget of research point {pid} is used up: raise it to continue",
                    details={
                        "point_id": pid,
                        "spent": round(status.spent, 6),
                        "limit": status.limit,
                        "currency": status.currency,
                    },
                )
        return ow.points.resume(pid, actor=actor)

    return _guarded(ow, pid, rev, run)


def _fine_assessment(ow: Any, pid: str) -> dict[str, Any]:
    """What happens after the select (the ``AutoAssessor`` decides the same way when the event arrives)."""
    from orange_server.jobs.auto_assess import fine_assessment_for
    from orange_server.jobs.host import get_host

    try:
        plan = fine_assessment_for(ow, pid)
    except Exception as exc:  # the select happened; the answer must not fail because of this
        log.warning("cannot plan the fine assessment of %s: %s", pid, exc)
        return {"target": None, "planned": False, "reason": "unavailable"}
    if plan.planned and (get_host() is None or getattr(ow, "jobs", None) is None):
        return {"target": plan.target, "planned": False, "reason": "unavailable"}
    return plan.as_json()


@router.post("/workspaces/{ws}/points/{pid}/{action}", response_model=None)
def point_action(
    ow: WorkspaceDep,
    actor: ActorDep,
    pid: str,
    action: str,
    body: Annotated[PointActionRequest | None, Body()] = None,
) -> dict[str, Any] | Response:
    """``verify, select, start_work, advance_stage, complete, archive, restore, purge, pin, unpin,
    pause, resume`` (see module docstring)."""
    body = body or PointActionRequest()
    svc = ow.points
    rev = body.revision
    if action == "verify":
        point = _verify(ow, pid, body, actor)
    elif action == "select":
        selected = svc.transition(
            pid,
            Action.SELECT,
            expected_revision=rev,
            actor=actor,
            reason=body.reason,
            direction_confirmed=body.direction_confirmed,
            primary_venue=body.primary_venue,
        )
        assert selected is not None
        return {**point_detail(ow, selected), "fine_assessment": _fine_assessment(ow, pid)}
    elif action in ("start_work", "advance_stage", "complete"):
        moved = svc.transition(
            pid, Action(action), expected_revision=rev, actor=actor, reason=body.reason, stage=body.stage
        )
        assert moved is not None
        point = moved
    elif action == "purge":
        if not body.confirm:
            raise PurgeNotConfirmed(
                "deleting a research point cannot be undone: send confirm = true", details={"point_id": pid}
            )
        svc.purge(pid, expected_revision=rev, actor=actor)
        return Response(status_code=204)
    elif action == "archive":
        point = svc.archive(
            pid, body.reason, negative_memory=body.negative_memory, expected_revision=rev, actor=actor
        )
    elif action == "restore":
        point = svc.restore(pid, reason=body.reason, expected_revision=rev, actor=actor)
    elif action == "pin":
        point = _guarded(ow, pid, rev, lambda: svc.pin(pid, actor=actor))
    elif action == "unpin":
        point = _guarded(ow, pid, rev, lambda: svc.unpin(pid, actor=actor))
    elif action == "pause":
        point = _guarded(ow, pid, rev, lambda: svc.pause(pid, body.reason, actor=actor))
    elif action == "resume":
        point = _resume(ow, pid, rev, actor)
    else:
        raise ValidationFailed(
            f"unknown point action {action!r}", details={"action": action, "allowed": list(POINT_ACTIONS)}
        )
    return point_detail(ow, point)
