"""The reference library outside the writing job (``orange_core.references``; ``docs/dev/REFERENCES.md``).

* ``GET …/references?status=all|citable|unverified|retracted`` → ``{items: [entry], counts: {total,
  citable, unverified, retracted, fulltext}}``;
* ``POST …/references`` ``{text?, identifier?, title?, authors?, year?, citekey?, allow_unverified?}`` →
  201 ``{entry, created: true, verification}`` (200 with ``created: false`` when the work is in the
  library already). ``text`` is an identifier (DOI, arXiv, dblp, OpenAlex) or a title. A work that
  cannot be verified → 422 ``references.not_verified`` (``details``: ``issues``, ``issue_details``,
  ``candidates``; nothing written) unless ``allow_unverified`` (then kept, not citable until confirmed);
  no identifier and no title → 422 ``references.invalid_input``; an identifier no service knows kept
  unverified without a title → 422 ``references.title_required``;
* ``POST …/references:from-points`` ``{points: [P…], keys?: [key]}`` → ``{items: [{key, title, points,
  outcome: added|already|not_verified|error, citekey?, issues?, error?}]}`` — verified works only;
* ``POST …/references:import-preview`` ``{content_base64}`` → preview of an exported reference list
  (RIS, EndNote tagged / XML, NoteExpress, RefWorks, BibTeX); no write, no network, works read-only and
  in demo mode. Malformed base64 → 422 ``references.import_unreadable`` (``reason = invalid_base64``);
* ``POST …/references:import`` ``{content_base64, sha256, entries?: [int] (≤ 2000)}`` → imports the
  chosen entries as unverified (no network, allowed in demo mode); changed file → 409
  ``references.import_changed``; unknown entry index → 422 ``references.invalid_input``;
* ``POST …/references:verify`` ``{citekeys: [str] (1..100)}`` → verifies existing unverified entries
  against the literature services in order (``{items, offline}``);
* ``POST …/references:check-retractions`` ``{citekeys?, paper?, force?}`` → the re-check report
  (``checked``, ``skipped_fresh``, ``newly_retracted``, ``errors`` …; ``paper``: its cited entries);
* ``GET …/references/{citekey}`` → the entry with its ``csl``; unknown → 404 ``literature.entry_not_found``;
* ``DELETE …/references/{citekey}?revision=`` → 204 (its full-text files are deleted too);
* ``POST …/references/{citekey}/confirm`` ``{note, revision?}`` → the entry, verified by hand (method
  ``manual``); retracted → 409 ``references.retracted``; verified already → 409
  ``references.already_verified``;
* ``POST …/references/{citekey}/fulltext`` ``{prefer?: auto|source|pdf, refresh?}`` → ``{entry,
  fulltext}``: downloads the open-access full text (arXiv LaTeX source, else a PDF) into
  ``references/pdf`` / ``references/parsed``. Refused in demo mode and with literature access off (409
  ``references.offline``, ``details.reason`` ``demo`` / ``external_search_off``); a retracted work → 409
  ``references.fulltext_retracted``; full text there already → 409 ``references.fulltext_exists``;
  nothing open-access → 404 ``references.no_open_access``;
* ``GET …/references/{citekey}/fulltext`` → ``{citekey, path, text, truncated, origin}`` (≤ 512 KiB).

The paper routes use :func:`reference_service` too: ``cite-check`` and ``mark`` (``mark_submittable``)
re-check the retraction status of the cited entries first (``routes/papers.py``).

Test hooks in ``AppState.extras``: :data:`LITERATURE_EXTRA` (``(state, ow) -> LiteratureService``, used
instead of a real one), :data:`TRANSPORT_EXTRA` (httpx transport of the full-text downloads),
:data:`RESOLVER_EXTRA` (DNS resolver of the download host check) and :data:`LIMITERS_EXTRA` (rate
limiters).
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Body, Path, Query, Response
from fastapi.concurrency import run_in_threadpool
from orange_core.errors import OrangeError
from orange_core.events import Actor
from orange_core.literature.library import CITEKEY_RE
from orange_core.references.errors import ImportUnreadable
from orange_core.references.import_parse import MAX_IMPORT_ENTRIES
from orange_core.references.retractions import RECHECK_AFTER
from orange_core.references.service import MAX_POINT_KEYS, MAX_POINTS, MAX_VERIFY, ReferenceService
from pydantic import BaseModel, Field

from orange_server.routes import ActorDep, StateDep, WorkspaceDep, items
from orange_server.routes.points import decode_base64
from orange_server.state import AppState

router = APIRouter(tags=["references"])

MAX_IMPORT_BASE64_CHARS = 16 * 1024 * 1024

LITERATURE_EXTRA = "references.literature"
TRANSPORT_EXTRA = "references.http_transport"
RESOLVER_EXTRA = "references.resolver"
LIMITERS_EXTRA = "references.limiters"

Citekey = Annotated[str, Path(min_length=1, max_length=200, pattern=CITEKEY_RE.pattern)]


@asynccontextmanager
async def reference_service(state: AppState, ow: Any) -> AsyncIterator[ReferenceService]:
    """A :class:`ReferenceService` of the workspace with the literature service this server uses: the
    test hook, the demo literature in demo mode (offline; downloads refused), else a real one for this
    request (closed afterwards)."""
    from orange_server.jobs.runtime_select import is_demo, job_services

    demo = is_demo(state.settings)
    factory = state.extras.get(LITERATURE_EXTRA)
    owned = None
    if factory is not None:
        literature = factory(state, ow)
    elif demo:
        literature = job_services(state, ow).literature
    else:
        from orange_core.literature.service import LiteratureService

        literature = owned = LiteratureService.create(
            workspace=ow.workspace, app_config=state.app_config, secrets=state.secrets
        )
    transport = state.extras.get(TRANSPORT_EXTRA)
    client = (
        httpx.AsyncClient(transport=transport, timeout=httpx.Timeout(60.0, connect=15.0), trust_env=False)
        if transport is not None
        else None
    )
    try:
        yield ReferenceService(
            ow.workspace,
            literature,
            http_client=client,
            resolver=state.extras.get(RESOLVER_EXTRA),
            limiters=state.extras.get(LIMITERS_EXTRA),
            app_config=state.app_config,
            offline_reason="demo" if demo else None,
        )
    finally:
        if client is not None:
            await client.aclose()
        if owned is not None:
            await owned.aclose()


async def recheck_cited(
    state: AppState, ow: Any, citekeys: Sequence[str], actor: Actor
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """Re-check the retraction status of ``citekeys`` not checked within a day (before ``cite-check``
    and ``mark_submittable``). ``(report, None)``, or ``(None, error)`` when the re-check could not run —
    it never fails the caller: the submittable gate decides."""
    if not citekeys:
        return None, None
    try:
        async with reference_service(state, ow) as refs:
            report = await refs.recheck_retractions(list(citekeys), older_than=RECHECK_AFTER, actor=actor)
    except OrangeError as exc:
        return None, {"code": exc.code, "message": exc.message}
    return report.model_dump(), None


# --- request bodies ------------------------------------------------------------------------------


class AddReferenceRequest(BaseModel):
    text: str | None = Field(default=None, max_length=1000, description="An identifier or a title")
    identifier: str | None = Field(default=None, max_length=500)
    title: str | None = Field(default=None, max_length=1000)
    authors: list[Annotated[str, Field(max_length=300)]] | None = Field(default=None, max_length=100)
    year: int | None = Field(default=None, ge=1000, le=2999)
    citekey: str | None = Field(default=None, max_length=200)
    allow_unverified: bool = False


class ReferencesFromPointsRequest(BaseModel):
    points: list[Annotated[str, Field(min_length=1, max_length=16)]] = Field(
        min_length=1, max_length=MAX_POINTS
    )
    keys: list[Annotated[str, Field(min_length=1, max_length=500)]] | None = Field(
        default=None, max_length=MAX_POINT_KEYS
    )


class CheckRetractionsRequest(BaseModel):
    citekeys: list[Annotated[str, Field(min_length=1, max_length=200)]] | None = Field(
        default=None, max_length=5000
    )
    paper: str | None = Field(
        default=None, max_length=16, description="Re-check the entries this paper cites"
    )
    force: bool = Field(default=False, description="Also entries checked within the last day")


class ConfirmReferenceRequest(BaseModel):
    note: str = Field(min_length=1, max_length=500, description="What you checked")
    revision: int | None = Field(default=None, ge=0)


class FetchFulltextRequest(BaseModel):
    prefer: Literal["auto", "source", "pdf"] = "auto"
    refresh: bool = False


class ImportPreviewRequest(BaseModel):
    content_base64: str = Field(max_length=MAX_IMPORT_BASE64_CHARS)


class ImportReferencesRequest(BaseModel):
    content_base64: str = Field(max_length=MAX_IMPORT_BASE64_CHARS)
    sha256: str = Field(min_length=1, max_length=128)
    entries: list[int] | None = Field(default=None, max_length=MAX_IMPORT_ENTRIES)


class VerifyReferencesRequest(BaseModel):
    citekeys: list[Annotated[str, Field(min_length=1, max_length=200)]] = Field(
        min_length=1, max_length=MAX_VERIFY
    )


# --- routes ----------------------------------------------------------------------------------


def _offline_reason(state: AppState, ow: Any) -> Literal["demo", "external_search_off"] | None:
    """Why reference verification will not contact external services (``None``: external lookup on)."""
    from orange_core.literature.service import LiteratureSettings

    from orange_server.jobs.runtime_select import is_demo

    if is_demo(state.settings):
        return "demo"
    if LiteratureSettings.resolve(ow.workspace.config.literature, state.app_config).external_search == "off":
        return "external_search_off"
    return None


@router.get("/workspaces/{ws}/references")
async def list_references(
    state: StateDep,
    ow: WorkspaceDep,
    status: Annotated[Literal["all", "citable", "unverified", "retracted"], Query()] = "all",
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        refs = ReferenceService(ow.workspace)
        return items(
            [refs.json(e) for e in refs.list(status)],
            counts=refs.counts(),
            offline_reason=_offline_reason(state, ow),
        )

    return await run_in_threadpool(run)


@router.post("/workspaces/{ws}/references")
async def add_reference(
    state: StateDep,
    ow: WorkspaceDep,
    actor: ActorDep,
    response: Response,
    body: Annotated[AddReferenceRequest, Body()],
) -> dict[str, Any]:
    async with reference_service(state, ow) as refs:
        result = await refs.add(
            text=body.text,
            identifier=body.identifier,
            title=body.title,
            authors=body.authors,
            year=body.year,
            citekey=body.citekey,
            allow_unverified=body.allow_unverified,
            actor=actor,
        )
        response.status_code = 201 if result["created"] else 200
        return {**result, "entry": refs.json(result["entry"])}


@router.post("/workspaces/{ws}/references:from-points")
async def references_from_points(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[ReferencesFromPointsRequest, Body()]
) -> dict[str, Any]:
    async with reference_service(state, ow) as refs:
        return await refs.add_from_points(body.points, keys=body.keys, actor=actor)


@router.post("/workspaces/{ws}/references:import-preview")
async def preview_reference_import(
    ow: WorkspaceDep, body: Annotated[ImportPreviewRequest, Body()]
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        raw = decode_base64(body.content_base64, ImportUnreadable, "content_base64")
        return ReferenceService(ow.workspace).import_preview(raw)

    return await run_in_threadpool(run)


@router.post("/workspaces/{ws}/references:import")
async def import_references(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[ImportReferencesRequest, Body()]
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        raw = decode_base64(body.content_base64, ImportUnreadable, "content_base64")
        result = ReferenceService(ow.workspace).import_entries(
            raw, sha256=body.sha256, entries=body.entries, actor=actor
        )
        return {**result, "offline_reason": _offline_reason(state, ow)}

    return await run_in_threadpool(run)


@router.post("/workspaces/{ws}/references:verify")
async def verify_references(
    state: StateDep, ow: WorkspaceDep, actor: ActorDep, body: Annotated[VerifyReferencesRequest, Body()]
) -> dict[str, Any]:
    async with reference_service(state, ow) as refs:
        return await refs.verify_entries(body.citekeys, actor=actor)


@router.post("/workspaces/{ws}/references:check-retractions")
async def check_retractions(
    state: StateDep,
    ow: WorkspaceDep,
    actor: ActorDep,
    body: Annotated[CheckRetractionsRequest | None, Body()] = None,
) -> dict[str, Any]:
    req = body or CheckRetractionsRequest()
    citekeys: list[str] | None = list(req.citekeys) if req.citekeys is not None else None
    if req.paper:
        cited = await run_in_threadpool(ow.papers.cited_keys, req.paper)
        citekeys = [*(citekeys or []), *cited]
    async with reference_service(state, ow) as refs:
        report = await refs.recheck_retractions(
            citekeys, older_than=None if req.force else RECHECK_AFTER, actor=actor
        )
    return report.model_dump()


@router.get("/workspaces/{ws}/references/{citekey}")
async def get_reference(ow: WorkspaceDep, citekey: Citekey) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        refs = ReferenceService(ow.workspace)
        return refs.json(refs.get(citekey), csl=True)

    return await run_in_threadpool(run)


@router.delete("/workspaces/{ws}/references/{citekey}", status_code=204)
async def remove_reference(
    ow: WorkspaceDep,
    actor: ActorDep,
    citekey: Citekey,
    revision: Annotated[int | None, Query(ge=0)] = None,
) -> Response:
    def run() -> None:
        refs = ReferenceService(ow.workspace)
        refs.remove(citekey, expected_revision=revision, actor=actor)

    await run_in_threadpool(run)
    return Response(status_code=204)


@router.post("/workspaces/{ws}/references/{citekey}/confirm")
async def confirm_reference(
    ow: WorkspaceDep, actor: ActorDep, citekey: Citekey, body: Annotated[ConfirmReferenceRequest, Body()]
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        refs = ReferenceService(ow.workspace)
        entry = refs.confirm(citekey, note=body.note, expected_revision=body.revision, actor=actor)
        return refs.json(entry)

    return await run_in_threadpool(run)


@router.post("/workspaces/{ws}/references/{citekey}/fulltext")
async def fetch_fulltext(
    state: StateDep,
    ow: WorkspaceDep,
    actor: ActorDep,
    citekey: Citekey,
    body: Annotated[FetchFulltextRequest | None, Body()] = None,
) -> dict[str, Any]:
    req = body or FetchFulltextRequest()
    async with reference_service(state, ow) as refs:
        result = await refs.fetch_fulltext(citekey, prefer=req.prefer, refresh=req.refresh, actor=actor)
        return {"entry": refs.json(result["entry"]), "fulltext": result["fulltext"]}


@router.get("/workspaces/{ws}/references/{citekey}/fulltext")
async def read_fulltext(ow: WorkspaceDep, citekey: Citekey) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        refs = ReferenceService(ow.workspace)
        return refs.read_fulltext(citekey)

    return await run_in_threadpool(run)
