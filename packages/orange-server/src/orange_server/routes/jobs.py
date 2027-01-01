"""Durable job endpoints (ARCHITECTURE.md §7, docs/dev/API-WEB-EXPECTATIONS.md), mounted under ``/api``.

| Method & path | Purpose |
|---|---|
| GET ``/workspaces/{ws}/jobs?kind=&state=&via=`` | ``{items: [Job]}`` (newest first; ``via``: who delegated the job) |
| POST ``/workspaces/{ws}/jobs`` | ``{kind: explore|verify|scan|analyze, params}`` -> 202 Job |
| GET ``/workspaces/{ws}/jobs/{jid}`` | Job |
| POST ``/workspaces/{ws}/jobs/{jid}/{pause|resume|cancel}`` | Job |
| GET ``/workspaces/{ws}/jobs/{jid}/report`` | ``text/markdown`` (404 ``report.not_found``) |
| POST ``/workspaces/{ws}/direction/scan`` | ``{models?}`` -> 202 Job (domain-scan job) |
| POST ``/workspaces/{ws}/points:verify`` | ``{ids, depth?, models?}`` -> 202 Job (batch verification) |
| POST ``/workspaces/{ws}/points:rescore`` | ``{ids?, dry_run?, budget?}`` -> 202 Job (re-score with the |
| | current rubric, plan §5.20); ``dry_run``: 200 ``{estimate, point_ids, skipped}`` |
| POST ``/workspaces/{ws}/points:import`` | ``{name, content_base64} | {path} | {text, name?}`` + ``{venue?, max_points?, |
| | models?}`` -> 202 Job (``draft`` job: research ideas of notes / a PDF become card drafts, plan §5.2.1) |
| POST ``/workspaces/{ws}/points:assess`` | ``{ids, targets?, budget?, models?, dry_run?}`` -> 202 Job (venue |
| | assessment on demand, plan D11a; 404 ``venues.not_found`` for an unknown target, 422 |
| | ``points.nothing_to_assess``); ``dry_run``: 200 ``{point_ids, skipped, targets: {pid: [ids]}}`` |
| GET ``/jobs/orphaned`` | ``{items: [orphan]}`` jobs whose workspace was unreachable at recovery |
| POST ``/jobs/orphaned/{ws_id}/{jid}/{resume|abandon}`` | orphan decision (also possible with the |
| | workspace job routes ``resume`` / ``cancel`` once the folder is reachable) |

Explore params: ``{hours, budget, max_rounds (1..50), depth: quick|standard|deep, top_k?,
gpu_hours?, prevent_sleep, use_my_reasons?}``; verify params: ``{ids | point_ids, depth?}``; draft params:
``{point_ids | ids, source?, venue?, max_points?}`` (``source`` is what ``points:import`` stored); scan /
analyze: ``{}``
(``analyze`` - the clarification checklist of the direction - is also started by ``PUT …/direction``).
``use_my_reasons: true`` passes the user's reasons for ratings and archived points on to the explorers (the text of ``GET
…/judgement``); a client sends it only when it showed that text. Without it nothing is passed on.
Every kind also takes ``models``: task-level routing (plan §5.7) ``{role: "provider:model", judge:
[...]}`` for this job only; a malformed entry is ``jobs.invalid_params``, one the routing refuses
(local-only project, judge panel too small / single-family, reviewer of the writer's family) its
routing error (422) - both before a job exists.
Job JSON is ``JobView.api_dict()`` (web ``Job``: ``progress: null`` while empty, ``has_report``;
``progress.phase`` is a stable key - ``explore.phase.<phase>`` - and ``progress.agents[]`` are
``{role, activity, activity_key, args}`` - ``explore.activity.<activity_key>`` rendered with ``args``).
Job contracts (plan D1′, DeerFlow ``batch_task``): ``contract`` (the kind's acceptance criteria,
recorded at creation), ``receipt`` (the criteria checked once the job ended completed / cancelled),
``created_by`` (``{kind, id}`` of the actor) and ``delegation`` (``{via: user|chat|auto_verify|auto_assess|
answer|api, conversation_id?, question_id?, parent_job_id?}``); ``queued`` is true while the job waits for a
free slot of the machine-wide ``[jobs] max_running`` (``orange_server.jobs.capacity``).
A second exploration while one is active - orphaned included - is refused with 409
``job.already_running`` (``details.job_id``). Orphaned jobs are not finished: ``resume`` or ``cancel``
them.

``points:import`` takes Markdown / plain text (``.md``, ``.markdown``, ``.txt``; UTF-8, at most 2 MiB; pasted
``text`` counts as Markdown) or a PDF (at most 10 MiB uploaded, 50 MiB by ``path``). A PDF is stored in
``references/pdf/`` (git-ignored, never exported) and attached to every point it gives; notes go to
``<cache>/imports/``. The job reads the stored copy (its SHA-256 checked; a PDF's visible text only), asks the
explorer for at most ``max_points`` (1..30, default 10) ideas, leaves out near duplicates of existing points
and of each other, and creates the rest as drafts with the ``venue`` (422 ``venues.not_found``). Refusals:
422 ``points.import_rejected`` (``details.reason``: ``no_source``, ``two_sources``, ``unsupported_type``,
``too_large``, ``empty``, ``not_utf8``, ``not_pdf``, ``invalid_base64``, ``not_a_file``). The job's last
``progress`` lists ``created`` point ids, ``duplicates`` (``{title, duplicate_of, similarity}``) and
``outcomes``.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Query
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import PlainTextResponse
from orange_core.errors import ValidationFailed
from orange_core.secrets import redact
from pydantic import BaseModel, Field

from orange_server.jobs.errors import JobsUnavailable
from orange_server.routes import ActorDep, LocalPath, StateDep, WorkspaceDep, items

__all__ = ["job_json", "router"]

router = APIRouter(tags=["jobs"])
log = logging.getLogger(__name__)


class StartJobRequest(BaseModel):
    kind: str = Field(
        description="explore | verify | scan | analyze | write | review | cite_support | rescore | draft | assess"
    )
    params: dict[str, Any] = Field(default_factory=dict)


class BatchVerifyRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500)
    depth: Literal["quick", "standard", "deep"] | None = None
    revise: bool = Field(
        default=False,
        description=(
            "Revise an eligible agent point from stored objections, including a verified point with open "
            "fixes, then verify it again. Ineligible requests are refused before any call is paid."
        ),
    )
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", the judge panel -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )


class ScanRequest(BaseModel):
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", the judge panel -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )


class RescoreRequest(BaseModel):
    ids: list[str] | None = Field(
        default=None, max_length=500, description="Points to re-score; omitted: every point of an older rubric"
    )
    dry_run: bool = Field(default=False, description="Only return the points and the cost estimate")
    budget: float | None = Field(default=None, ge=0, allow_inf_nan=False, description="Job budget (display currency)")


class ImportPointsRequest(BaseModel):
    name: str | None = Field(default=None, max_length=255, description="File name (with content_base64 / text)")
    content_base64: str | None = Field(default=None, max_length=14 * 1024 * 1024)
    path: LocalPath | None = Field(default=None, description="Or a file on this machine")
    text: str | None = Field(default=None, max_length=2 * 1024 * 1024, description="Or pasted notes (Markdown)")
    venue: str | None = Field(default=None, max_length=200, description="Target venue of the imported points")
    max_points: int = Field(default=10, ge=1, le=30, description="At most this many ideas are imported")
    models: dict[str, str | list[str]] | None = Field(
        default=None, max_length=40, description="Task-level model routing (plan §5.7) of this job"
    )


_NOTE_SUFFIXES = (".md", ".markdown", ".txt")


def _import_source(ow: Any, body: ImportPointsRequest) -> dict[str, Any]:
    """Validate and store the file of a ``points:import``; returns the job's ``source`` parameter."""
    from orange_core.explore.references import (
        MAX_NOTES_BYTES,
        MAX_PATH_PDF_BYTES,
        MAX_UPLOAD_PDF_BYTES,
        ImportRejected,
        PdfRejected,
        store_import_source,
        store_reference_pdf,
    )

    from orange_server.routes.points import decode_base64, read_local_file

    given = [x for x in (body.content_base64, body.path, body.text) if x is not None]
    if len(given) != 1:
        reason = "no_source" if not given else "two_sources"
        raise ImportRejected("send exactly one of content_base64, path or text", details={"reason": reason})
    if body.path is not None:
        suffix = Path(body.path).suffix.lower()
        limit = MAX_PATH_PDF_BYTES if suffix == ".pdf" else MAX_NOTES_BYTES
        name, data = read_local_file(body.path, limit, ImportRejected, (*_NOTE_SUFFIXES, ".pdf"))
    elif body.text is not None:
        name, data = body.name or "notes.md", body.text.encode("utf-8")
        if Path(name).suffix.lower() not in _NOTE_SUFFIXES:
            name = f"{name}.md"
    else:
        name = body.name or ""
        data = decode_base64(body.content_base64 or "", ImportRejected, name or "file")
    suffix = Path(name).suffix.lower()
    if suffix not in (*_NOTE_SUFFIXES, ".pdf"):
        raise ImportRejected(f"{name or 'file'}: unsupported file type", details={"reason": "unsupported_type"})
    if not data.strip():
        raise ImportRejected(f"{name}: the file is empty", details={"reason": "empty", "name": name})
    if suffix == ".pdf":
        limit = MAX_PATH_PDF_BYTES if body.path is not None else MAX_UPLOAD_PDF_BYTES
        try:
            pdf = store_reference_pdf(ow.workspace.root, name, data, max_bytes=limit)
        except PdfRejected as exc:
            raise ImportRejected(exc.message, details=exc.details) from exc
        return {
            "name": pdf.name,
            "path": pdf.path,
            "base": "workspace",
            "sha256": pdf.sha256,
            "size": pdf.size,
            "media_type": "pdf",
        }
    if len(data) > MAX_NOTES_BYTES:
        raise ImportRejected(
            f"{name} is larger than {MAX_NOTES_BYTES} bytes",
            details={"reason": "too_large", "name": name, "max": MAX_NOTES_BYTES},
        )
    try:
        data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ImportRejected(f"{name}: not UTF-8 text", details={"reason": "not_utf8", "name": name}) from exc
    rel, digest = store_import_source(ow.workspace.paths.cache_dir, name, data, suffix)
    return {
        "name": Path(name).name,
        "path": rel,
        "base": "cache",
        "sha256": digest,
        "size": len(data),
        "media_type": "text" if suffix == ".txt" else "markdown",
    }


class AssessRequest(BaseModel):
    ids: list[str] = Field(min_length=1, max_length=500, description="Points to assess")
    targets: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        default=None,
        max_length=20,
        description=(
            "Venue / tier profile ids (short names such as 'neurips' allowed); omitted: each point's primary "
            "venue, its own venue, then the configured targets"
        ),
    )
    budget: float | None = Field(default=None, ge=0, allow_inf_nan=False, description="Job budget (display currency)")
    models: dict[str, str | list[str]] | None = Field(
        default=None,
        max_length=40,
        description=(
            'Task-level model routing (plan §5.7): role -> "provider:model", the judge panel -> a list of '
            "models; this job only, on top of the project / app routing"
        ),
    )
    dry_run: bool = Field(default=False, description="Only return the points, the skipped ones and the targets")


class NothingToAssess(ValidationFailed):
    """No point of the request can be assessed (not verified yet, being verified, archived, rejected, or
    scored under an older rubric); ``details.skipped`` says why for each requested id."""

    code = "points.nothing_to_assess"


class NothingToRescore(ValidationFailed):
    """No point of the request can be re-scored (none uses an older rubric, or all are archived or
    being verified); ``details.skipped`` says why for each requested id."""

    code = "points.nothing_to_rescore"


def job_json(job: Any) -> dict[str, Any]:
    """Web ``Job`` shape of a ``JobView`` (or a plain ``JobInfo``), with ``queued`` from the job host."""
    api_dict = getattr(job, "api_dict", None)
    if callable(api_dict):
        data = api_dict()
    else:
        data = job.model_dump(mode="json")
        data["progress"] = data.get("progress") or None
        data.setdefault("has_report", False)
    data["queued"] = _queued(data.get("workspace_id"), data.get("id"))
    return data


def _queued(workspace_id: Any, job_id: Any) -> bool:
    from orange_server.jobs.host import get_host

    host = get_host()
    if host is None or not workspace_id or not job_id:
        return False
    return host.capacity.is_queued(str(workspace_id), str(job_id))


def _jobs(ow: Any) -> Any:
    service = ow.jobs
    if service is None:
        raise JobsUnavailable("job tracking is not available in this installation")
    return service


async def _reconcile_once(ow: Any) -> None:
    from orange_server.jobs.host import get_host
    from orange_server.jobs.runner import reconcile_workspace

    host = get_host()
    if host is None or host.shutting_down or ow.id in host.reconciled:
        return
    try:
        await reconcile_workspace(host, ow)
    except Exception as exc:  # reconciliation is best effort; the listing must still work
        log.warning("job reconciliation of %s failed: %s", ow.id, redact(str(exc))[:200])


async def _start(state: Any, ow: Any, kind: str, params: dict[str, Any], actor: Any) -> dict[str, Any]:
    from orange_server.jobs.runner import start_job

    _jobs(ow)
    job = await start_job(state, ow, kind, params, actor=actor)
    return job_json(job)


# --- workspace jobs ---------------------------------------------------------------------------------


@router.get("/workspaces/{ws}/jobs")
async def list_jobs(
    ow: WorkspaceDep,
    kind: Annotated[str | None, Query()] = None,
    state: Annotated[str | None, Query()] = None,
    via: Annotated[
        Literal["user", "chat", "auto_verify", "auto_assess", "answer", "api"] | None,
        Query(description="Who delegated the job (delegation ledger)"),
    ] = None,
) -> dict[str, Any]:
    """Jobs of the workspace, newest first (optional ``kind`` / ``state`` / ``via`` filters)."""
    service = _jobs(ow)
    await _reconcile_once(ow)
    jobs = await run_in_threadpool(lambda: service.list(kind, state, via=via))
    return items([job_json(j) for j in jobs])


@router.post("/workspaces/{ws}/jobs", status_code=202)
async def create_job(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[StartJobRequest, Body()]
) -> dict[str, Any]:
    """Create a job and start its durable workflow."""
    return await _start(state, ow, body.kind, body.params, actor)


@router.get("/workspaces/{ws}/jobs/{jid}")
async def get_job(ow: WorkspaceDep, jid: str) -> dict[str, Any]:
    service = _jobs(ow)
    return job_json(await run_in_threadpool(service.get, jid))


@router.post("/workspaces/{ws}/jobs/{jid}/{action}")
async def control(
    state: StateDep,
    ow: WorkspaceDep,
    actor: ActorDep,
    jid: str,
    action: Literal["pause", "resume", "cancel"],
) -> dict[str, Any]:
    """Pause (cooperative; immediate while waiting for an answer), resume (new run from the persisted
    state) or cancel a job. Orphaned jobs (folder unreachable at the last restart, reachable now):
    resume continues the interrupted run, cancel ends it; pause is refused once the job shows
    ``orphaned``."""
    from orange_server.jobs.runner import control_job

    _jobs(ow)
    return job_json(await control_job(state, ow, jid, action, actor=actor))


@router.get("/workspaces/{ws}/jobs/{jid}/report", response_class=PlainTextResponse)
async def job_report(ow: WorkspaceDep, jid: str) -> PlainTextResponse:
    """The job's Markdown report (exploration window report, plan §5.5)."""
    service = _jobs(ow)
    text = await run_in_threadpool(service.report_markdown, jid)
    return PlainTextResponse(text, media_type="text/markdown; charset=utf-8")


@router.post("/workspaces/{ws}/direction/scan", status_code=202)
async def scan_direction(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[ScanRequest | None, Body()] = None
) -> dict[str, Any]:
    """Start a domain-scan job for a coarse direction (plan §5.5)."""
    params: dict[str, Any] = {}
    if body is not None and body.models:
        params["models"] = body.models
    return await _start(state, ow, "scan", params, actor)


@router.post("/workspaces/{ws}/points:verify", status_code=202)
async def batch_verify(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[BatchVerifyRequest, Body()]
) -> dict[str, Any]:
    """Verify several points in one background job."""
    params: dict[str, Any] = {"point_ids": body.ids}
    if body.depth is not None:
        params["depth"] = body.depth
    if body.revise:
        params["revise"] = True
    if body.models:
        params["models"] = body.models
    return await _start(state, ow, "verify", params, actor)


def _rescore_estimate(state: Any, ow: Any, n_points: int) -> dict[str, Any]:
    """Cost estimate of re-scoring ``n_points`` points (:func:`orange_core.explore.rescore.estimate_rescore`):
    the panel size and catalog prices come from the routing (a routing problem only makes the estimate
    unknown; the job itself reports it)."""
    from orange_core.explore.rescore import estimate_rescore

    judges = 3
    catalog_price = None
    try:
        services = ow.services
        judges = len(services.judge_panel()) or 3
        catalog = services.catalog

        def catalog_price(role: str, tokens_in: int, tokens_out: int) -> float | None:
            if catalog is None:
                return None
            try:  # runs later, inside estimate_rescore: an unrouted role leaves only that price unknown
                refs = services.judge_panel() if role == "judge" else [services.route(role).require_primary()]
                prices = [catalog.estimate_usd(ref, input_tokens=tokens_in, output_tokens=tokens_out) for ref in refs]
            except Exception as exc:
                log.info("rescore estimate: no catalog price for %s: %s", role, redact(str(exc))[:200])
                return None
            known = [p for p in prices if p is not None]
            return sum(known) / len(known) if known and len(known) == len(prices) else None
    except Exception as exc:  # no engine / no routing: the ledger alone, or unknown
        log.info("rescore estimate without routing: %s", redact(str(exc))[:200])
    estimate = estimate_rescore(ow.budget.charges(), n_points, judges=judges, catalog_price=catalog_price)
    return estimate.as_json(to_currency=ow.budget.to_currency, currency=ow.budget.currency)


@router.post("/workspaces/{ws}/points:rescore", status_code=202, response_model=None)
async def rescore_points(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[RescoreRequest | None, Body()] = None
) -> Any:
    """Re-score points whose scores use an older rubric (plan §5.20) in one background job. With
    ``dry_run`` nothing starts: 200 with the points, those skipped (and why) and the cost estimate."""
    from fastapi.responses import JSONResponse
    from orange_core.explore.rescore import rescore_plan

    body = body or RescoreRequest()
    plan = await run_in_threadpool(lambda: rescore_plan(ow.points.all(), body.ids))
    if body.dry_run:
        estimate = await run_in_threadpool(_rescore_estimate, state, ow, len(plan.point_ids))
        return JSONResponse(
            {"estimate": estimate, "point_ids": plan.point_ids, "skipped": plan.skipped}, status_code=200
        )
    if not plan.point_ids:
        raise NothingToRescore("there is no research point to re-score", details={"skipped": plan.skipped})
    params: dict[str, Any] = {"point_ids": plan.point_ids}
    if body.budget is not None:
        params["budget"] = body.budget
    return await _start(state, ow, "rescore", params, actor)


@router.post("/workspaces/{ws}/points:import", status_code=202)
async def import_points(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[ImportPointsRequest, Body()]
) -> dict[str, Any]:
    """Import research ideas from notes or a PDF as card drafts (plan §5.2.1) in one ``draft`` job."""
    from orange_server.routes.points import validate_venue

    _jobs(ow)
    venue = await run_in_threadpool(validate_venue, ow, body.venue)
    source = await run_in_threadpool(_import_source, ow, body)
    params: dict[str, Any] = {"source": source, "max_points": body.max_points}
    if venue:
        params["venue"] = venue
    if body.models:
        params["models"] = body.models
    return await _start(state, ow, "draft", params, actor)


def _assess_check(
    ow: Any, body: AssessRequest
) -> tuple[list[str], dict[str, str], list[str] | None, dict[str, list[str]]]:
    """``(point ids, skipped, resolved targets, targets per point)``; raises ``venues.not_found`` for an
    unknown target."""
    from orange_core.explore.assess_job import assess_plan, default_targets, resolve_targets
    from orange_core.venues.errors import VenueNotFound

    resolved: list[str] | None = None
    if body.targets:
        resolved, unknown = resolve_targets(ow.venues, body.targets)
        if unknown:
            raise VenueNotFound(
                f"no venue profile matches {unknown[0]!r}", details={"target": unknown[0], "unknown": unknown}
            )
    points = ow.points.all()
    plan = assess_plan(points, body.ids)
    by_id = {p.id: p for p in points}
    per_point = {
        pid: list(resolved) if resolved else default_targets(by_id[pid], ow.workspace.config, ow.venues)
        for pid in plan.point_ids
    }
    return plan.point_ids, plan.skipped, resolved, per_point


@router.post("/workspaces/{ws}/points:assess", status_code=202, response_model=None)
async def assess_points(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[AssessRequest, Body()]
) -> Any:
    """Assess points against venues in one background job (plan D11a option C, §5.4): the judge panel plus
    the ``venue_assessor`` models, one verdict per point and target (verdicts only: no status change). With
    ``dry_run`` nothing starts: 200 with the points, those skipped (and why) and each point's targets."""
    from fastapi.responses import JSONResponse

    point_ids, skipped, targets, per_point = await run_in_threadpool(_assess_check, ow, body)
    if body.dry_run:
        return JSONResponse({"point_ids": point_ids, "skipped": skipped, "targets": per_point}, status_code=200)
    if not point_ids:
        raise NothingToAssess("there is no research point to assess", details={"skipped": skipped})
    params: dict[str, Any] = {"point_ids": point_ids}
    if targets:
        params["targets"] = targets
    if body.budget is not None:
        params["budget"] = body.budget
    if body.models:
        params["models"] = body.models
    return await _start(state, ow, "assess", params, actor)


# --- orphaned jobs (workspace may be unreachable, so these are not workspace-scoped) ----------------


@router.get("/jobs/orphaned")
async def list_orphaned(state: StateDep) -> dict[str, Any]:
    from orange_server.jobs.runner import list_orphans

    entries = await run_in_threadpool(list_orphans, state)
    return items([e.model_dump(mode="json") for e in entries])


@router.post("/jobs/orphaned/{ws_id}/{jid}/{decision}")
async def decide_orphaned(
    state: StateDep, ws_id: str, jid: str, decision: Literal["resume", "abandon"]
) -> dict[str, Any]:
    """``resume`` (the workspace folder must be reachable again) or ``abandon`` an orphaned job."""
    from orange_server.jobs.runner import decide_orphan

    entry = await decide_orphan(state, ws_id, jid, decision)
    return entry.model_dump(mode="json")
