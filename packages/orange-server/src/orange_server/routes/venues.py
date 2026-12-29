"""Venue routes (plan §5.4, D9).

* ``GET /workspaces/{ws}/venues`` — available venue / tier profiles (with data-quality flags and the
  ranks the user imported), the configured targets and the evaluation systems.
* ``GET|POST /venues/imports``, ``DELETE /venues/imports/{key}`` — the ranking lists the user holds
  (``~/.orange/venues/imports``): list, import a CSV (a local path or an upload), remove one.
  ``GET`` also names the official page of each list whose site refuses automatic downloads
  (``official_pages``).
* ``POST /venues/imports/ccf`` — import the official CCF list from a PDF the user saved from the CCF
  site (base64 in JSON; no path, no file name). Same parser and stored result as the download;
  www.ccf.org.cn is never contacted. Allowed offline (then without new ISSNs).
* ``GET /venues/ranks?q=`` — imported ranks of a venue by ISSN, name or short name.
* ``POST /venues/downloads/ccf``, ``POST /venues/downloads/doaj`` — explicit downloads (refused with
  409 ``venues.offline`` in demo mode and for a workspace whose literature access is off). Only the
  hosts listed by ``GET /venues/imports`` (``downloads``) are contacted; OpenAlex only when it is
  enabled (app ``[apis]`` and the project's ``literature.sources``); the user's contact e-mail goes
  to OpenAlex only. Parsing and writing run in a worker thread.
* ``GET /venues/facts?q=`` — OpenAlex facts of a venue (only the name / ISSN is sent).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import logging
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import APIRouter, Body, Query
from orange_core.errors import ValidationFailed
from orange_core.i18n import t
from orange_core.venues.errors import (
    CcfSiteRefused,
    VenueDownloadFailed,
    VenueHostRefused,
    VenueImportError,
    VenueNotFound,
    VenuesOffline,
)
from pydantic import BaseModel, Field, model_validator

from orange_server.routes import ActorDep, LocalPath, StateDep, WorkspaceDep, items
from orange_server.routes.points import MAX_PDF_BASE64_CHARS, decode_base64
from orange_server.state import AppState

router = APIRouter(tags=["venues"])
log = logging.getLogger(__name__)

#: a ranking-list file given by path (JCR / CAS exports are a few MB)
MAX_IMPORT_FILE_BYTES = 32 * 1024 * 1024
#: an uploaded list (base64 in JSON; the request body is capped at 16 MiB)
MAX_UPLOAD_BYTES = 11 * 1024 * 1024
#: ``state.extras`` key of an ``httpx`` transport used for the downloads (tests inject a mock)
TRANSPORT_EXTRA = "venues.http_transport"
#: suffixes of a ranking list read by path (a mistyped path must not read some other file)
IMPORT_SUFFIXES = (".csv", ".tsv", ".txt")


def profile_json(
    entry: Any, locale: str, *, systems: list[str] | None = None, with_ranks: bool = True
) -> dict[str, Any]:
    from orange_core.venues.summary import profile_summary

    return profile_summary(entry, locale, systems=systems, with_ranks=with_ranks)


@router.get("/workspaces/{ws}/venues")
def get_venues(
    ow: WorkspaceDep, locale: Annotated[str | None, Query(description="Language of profile names")] = None
) -> dict[str, Any]:
    """``{profiles: [...], targets: [{id, priority, profile_id, weight_profile, stale_fields,
    low_confidence_only}], systems, available_systems, save_threshold, problems}``."""
    from orange_core.venues.summary import available_systems
    from orange_core.venues.systems import canonical_system_id

    loc = locale or ow.workspace.config.locale.ui_locale
    registry = ow.venues
    # canonical ids (``cas`` -> ``cas2025``), so they match ``available_systems``
    basis = list(dict.fromkeys(canonical_system_id(s) for s in ow.workspace.config.venues.systems))
    profiles = [profile_json(e, loc, systems=basis) for e in registry.entries()]
    by_id = {p["id"]: p for p in profiles}
    targets = []
    for target in ow.workspace.config.venues.targets:
        try:
            resolved: str | None = registry.resolve_id(target.id)
        except VenueNotFound:
            resolved = None
        summary = by_id.get(resolved or "", {})
        targets.append(
            {
                "id": target.id,
                "priority": target.priority,
                "profile_id": resolved,
                "weight_profile": ow.profile_for(target.id),
                "stale_fields": summary.get("stale_fields", []),
                "low_confidence_only": summary.get("low_confidence_only", False),
            }
        )
    return {
        "profiles": profiles,
        "targets": targets,
        "systems": basis,
        "available_systems": available_systems(loc, basis=basis),
        "save_threshold": ow.workspace.config.venues.save_threshold,
        "problems": list(registry.problems),
        "broken": broken_json(registry, loc),
    }


def errors_json(errors: Any, locale: str) -> list[dict[str, Any]]:
    """Field errors with their sentence in ``locale``."""
    from orange_core.venues.reader import field_error_text

    return [{**e.model_dump(mode="json"), "message": field_error_text(e, locale)} for e in errors]


def broken_json(registry: Any, locale: str) -> list[dict[str, Any]]:
    """The skipped files of the own layers: ``[{layer, file, errors}]`` (file names only)."""
    return [
        {"layer": b.layer, "file": b.file, "errors": errors_json(b.errors, locale)}
        for b in registry.load().broken
    ]


# ----------------------------------------------------------------------------- ranking lists


def _locale(state: AppState, locale: str | None) -> str:
    return locale or state.app_config.locale.ui_locale


def _attribution(key: str | None, locale: str) -> str | None:
    return t(f"venues.attribution.{key}", locale) if key else None


def _list_json(info: Any, locale: str) -> dict[str, Any]:
    from orange_core.venues.systems import system_label

    data = info.model_dump(mode="json")
    data["label"] = system_label(info.system, locale) if not info.custom else info.system
    data["attribution_texts"] = [_attribution(k, locale) for k in info.attributions]
    return data


def _result_json(result: Any, locale: str) -> dict[str, Any]:
    data = result.model_dump(mode="json", exclude={"warnings"})
    # params alongside code + message: the UI renders venues.import.<code> itself in its own locale
    data["warnings"] = [
        {"code": w.code, "row": w.row, "params": w.params, "message": w.text(locale)} for w in result.warnings
    ]
    return data


def download_hosts() -> dict[str, list[str]]:
    """The hosts each download may contact (shown before a download starts)."""
    from orange_core.venues.ccf import CCF_HOSTS
    from orange_core.venues.doaj import DOAJ_HOSTS

    return {"ccf": list(CCF_HOSTS), "doaj": list(DOAJ_HOSTS)}


@router.get("/venues/imports")
def list_imports(state: StateDep, locale: Annotated[str | None, Query()] = None) -> dict[str, Any]:
    """The imported ranking lists and the hosts each download contacts: ``{items: [{key, system, label,
    edition, count, sources, licenses, retrieved_at, attributions, attribution_texts, unconfirmed,
    custom}], downloads: {ccf: [host…], doaj: [host…]}, official_pages: {ccf: url}}``.
    ``official_pages`` names the page to open in a browser when the site refuses automatic downloads."""
    from orange_core.venues.ccf import CCF_LANDING_URL
    from orange_core.venues.data import list_rank_lists

    loc = _locale(state, locale)
    return items(
        [_list_json(i, loc) for i in list_rank_lists()],
        downloads=download_hosts(),
        official_pages={"ccf": CCF_LANDING_URL},
    )


class ImportListRequest(BaseModel):
    path: LocalPath | None = Field(default=None, description="CSV file on the server's machine")
    content_base64: str | None = Field(
        default=None, max_length=(MAX_UPLOAD_BYTES * 4) // 3 + 8, description="The CSV file, base64"
    )
    filename: str | None = Field(default=None, max_length=255)
    system: str | None = Field(default=None, max_length=64, description="Evaluation system (jcr, cas, …)")
    edition: str | None = Field(default=None, max_length=64, description="Edition, e.g. “JCR 2025”")
    tier: str | None = Field(
        default=None, max_length=40, description="Tier of rows without one (e.g. CSSCI “core” / “extended”)"
    )
    source: str | None = Field(default=None, max_length=500)
    license: str | None = Field(default=None, max_length=300)
    venue_type: Literal["journal", "conference"] | None = None
    workspace: str | None = Field(default=None, description="Record venue.imported in this workspace")

    @model_validator(mode="after")
    def _one_source(self) -> ImportListRequest:
        if (self.path is None) == (self.content_base64 is None):
            raise ValueError("give exactly one of path and content_base64")
        return self


def _read_upload(body: ImportListRequest) -> Path | bytes:
    if body.path is not None:
        path = Path(body.path).expanduser()
        if not path.is_absolute():
            raise ValidationFailed("the path must be absolute", details={"path": body.path})
        if path.suffix.lower() not in IMPORT_SUFFIXES:
            raise VenueImportError(
                "only .csv, .tsv and .txt files can be imported",
                details={"path": str(path), "allowed": list(IMPORT_SUFFIXES), "reason": "suffix"},
            )
        try:
            size = path.stat().st_size
        except OSError as exc:
            raise VenueImportError(f"cannot read {path}: {exc}", details={"path": str(path)}) from exc
        if not path.is_file() or size > MAX_IMPORT_FILE_BYTES:
            raise VenueImportError(
                "not a file, or larger than the import limit",
                details={"path": str(path), "limit": MAX_IMPORT_FILE_BYTES},
            )
        return path
    try:
        data = base64.b64decode(body.content_base64 or "", validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationFailed("content_base64 is not valid base64") from exc
    if len(data) > MAX_UPLOAD_BYTES:
        raise VenueImportError(
            "the file is larger than the upload limit", details={"limit": MAX_UPLOAD_BYTES}
        )
    return data


@router.post("/venues/imports", status_code=201)
def import_list(
    state: StateDep,
    actor: ActorDep,
    body: Annotated[ImportListRequest, Body()],
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Import a ranking-list CSV (JCR / CAS / SJR exports, a university list, …) into
    ``~/.orange/venues/imports``: ``{results: [{system, edition, count, total, replaced, warnings: [{code,
    row, params, message}]}], items: [...lists]}``. A file without an edition column needs ``edition``; a
    CSSCI / CSCD list without a level column needs ``tier``. A path must name a .csv / .tsv / .txt file;
    errors never echo the file's content."""
    from orange_core.venues.data import import_rank_csv, list_rank_lists

    loc = _locale(state, locale)
    source_file = _read_upload(body)
    ws = state.workspaces.get(body.workspace).workspace if body.workspace else None
    source = body.source
    if source is None and isinstance(source_file, bytes) and body.filename:
        source = f"csv:{Path(body.filename).name}"
    results = import_rank_csv(
        source_file,
        system=body.system,
        edition=body.edition,
        source=source,
        license=body.license,
        venue_type=body.venue_type,
        tier=body.tier,
        workspace=ws,
        actor=actor,
    )
    return {
        "results": [_result_json(r, loc) for r in results],
        "items": [_list_json(i, loc) for i in list_rank_lists()],
    }


@router.delete("/venues/imports/{key}")
def remove_list(state: StateDep, key: str, locale: Annotated[str | None, Query()] = None) -> dict[str, Any]:
    """Delete one imported list (``key`` from ``GET /venues/imports``)."""
    from orange_core.venues.data import remove_rank_list

    return {"removed": _list_json(remove_rank_list(key), _locale(state, locale))}


class CcfFileRequest(BaseModel):
    content_base64: str = Field(
        max_length=MAX_PDF_BASE64_CHARS, description="The PDF, base64; at most 10 MiB of PDF"
    )
    workspace: str | None = Field(
        default=None,
        description=(
            "Record venue.imported in this workspace; its literature setting decides whether open data "
            "is fetched"
        ),
    )


@router.post("/venues/imports/ccf", status_code=201)
async def import_ccf_file(
    state: StateDep,
    actor: ActorDep,
    body: Annotated[CcfFileRequest, Body()],
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Import the official CCF list from a PDF the user saved from the CCF site: the same parser,
    reconciliation and stored result as ``POST /venues/downloads/ccf``, with the note that the file
    came from the user (its SHA-256 and the edition). No path and no file name are accepted;
    www.ccf.org.cn is never contacted. Allowed in demo mode and when literature access is off (then
    without new ISSNs). ``{results, report, items}``; a file that is not the list is 422
    ``venues.ccf_file_rejected``."""
    from orange_core.venues.ccf import import_ccf_file as run

    loc = _locale(state, locale)
    ws = state.workspaces.get(body.workspace).workspace if body.workspace else None
    data = decode_base64(body.content_base64, ValidationFailed, "file")
    offline = state.settings.runtime_mode == "demo" or _external_search(state, ws) == "off"
    use_openalex, key, mailto = _openalex_settings(state, ws)
    client = None if offline else _client(state)
    try:
        outcome = await run(
            data,
            client=client,
            openalex=use_openalex,
            api_key=key,
            mailto=mailto,
            delay_s=state.extras.get("venues.delay_s", 1.0),
        )
    finally:
        if client is not None:
            await client.aclose()
    return await _ccf_response(state, ws, actor, outcome, loc)


@router.get("/venues/ranks")
def find_ranks(
    state: StateDep,
    q: Annotated[str, Query(min_length=1, max_length=300, description="ISSN, name or short name")],
    systems: Annotated[str | None, Query(description="Comma-separated system ids")] = None,
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Imported ranks of a venue: ``{items: [{name, issn, eissn, abbr, system, tier, edition, source,
    license, retrieved_at, attribution, unconfirmed}], attributions: [text]}``."""
    from orange_core.venues.data import search_ranks
    from orange_core.venues.ranks import rank_json
    from orange_core.venues.systems import canonical_system_id

    loc = _locale(state, locale)
    wanted = [canonical_system_id(s) for s in (systems or "").split(",") if s.strip()] or None
    found = [rank_json(r) for r in search_ranks(q, systems=wanted)]
    keys = sorted({r["attribution"] for r in found if r["attribution"]})
    return items(found, attributions=[_attribution(k, loc) for k in keys])


# ----------------------------------------------------------------------------- downloads / facts


class DownloadRequest(BaseModel):
    workspace: str | None = Field(
        default=None, description="Workspace whose literature privacy setting applies; records venue.imported"
    )


def _external_search(state: AppState, ws: Any) -> str:
    from orange_core.literature.service import LiteratureSettings

    section = ws.config.literature if ws is not None else None
    return LiteratureSettings.resolve(section, state.app_config).external_search


def _require_network(state: AppState, ws: Any) -> None:
    if state.settings.runtime_mode == "demo":
        raise VenuesOffline("demo mode: nothing is downloaded", details={"reason": "demo"})
    if _external_search(state, ws) == "off":
        raise VenuesOffline(
            "literature network access is off for this project", details={"reason": "external_search_off"}
        )


def _client(state: AppState, *, follow_redirects: bool = False) -> httpx.AsyncClient:
    """The downloads' HTTP client: the plain User-Agent (no contact e-mail; :mod:`orange_core.venues.fetch`
    adds it for OpenAlex only), redirects followed by the downloaders themselves (host-checked)."""
    from orange_core.literature.http import user_agent

    return httpx.AsyncClient(
        follow_redirects=follow_redirects,
        timeout=httpx.Timeout(60.0, connect=15.0),
        headers={"User-Agent": user_agent()},
        transport=state.extras.get(TRANSPORT_EXTRA),
    )


def _openalex_settings(state: AppState, ws: Any) -> tuple[bool, str | None, str | None]:
    """``(enabled, api_key, mailto)``: OpenAlex is used only when the app config does not disable it
    (``[apis.<id>] kind = "openalex", enabled = false``) and the project's ``literature.sources`` lists
    it."""
    from orange_core.literature.service import LiteratureSettings

    section = ws.config.literature if ws is not None else None
    settings = LiteratureSettings.resolve(section, state.app_config)
    key = None
    if settings.openalex_key_ref:
        try:
            key = state.secrets.get(settings.openalex_key_ref)
        except Exception:
            key = None
    return "openalex" in settings.sources, key, settings.mailto


async def _ccf_response(state: AppState, ws: Any, actor: Any, outcome: Any, loc: str) -> dict[str, Any]:
    """Record the import and answer ``{results, report, items}`` (the CCF download and file import)."""
    from orange_core.venues.data import list_rank_lists, record_results

    await asyncio.to_thread(record_results, ws, outcome.results, actor)
    lists = await asyncio.to_thread(list_rank_lists)
    return {
        "results": [_result_json(r, loc) for r in outcome.results],
        "report": outcome.report.model_dump(mode="json"),
        "items": [_list_json(i, loc) for i in lists],
    }


@router.post("/venues/downloads/ccf", status_code=201)
async def download_ccf(
    state: StateDep,
    actor: ActorDep,
    body: Annotated[DownloadRequest, Body()],
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Download the CCF list: the official PDF from www.ccf.org.cn (parsed, never redistributed), with
    ISSNs from OpenAlex (when enabled) and dblp keys / CORE ranks from ccf-deadlines. A site that
    refuses automatic downloads with nothing else available is 502 ``venues.ccf_site_refused``.
    ``{results, report, items}``."""
    from orange_core.venues.ccf import download_ccf as run

    loc = _locale(state, locale)
    ws = state.workspaces.get(body.workspace).workspace if body.workspace else None
    _require_network(state, ws)
    use_openalex, key, mailto = _openalex_settings(state, ws)
    try:
        async with _client(state) as client:
            outcome = await run(
                client,
                openalex=use_openalex,
                api_key=key,
                mailto=mailto,
                delay_s=state.extras.get("venues.delay_s", 1.0),
            )
    except (VenueHostRefused, CcfSiteRefused):
        raise
    except VenueImportError as exc:
        raise VenueDownloadFailed(exc.message, details=exc.details) from exc
    return await _ccf_response(state, ws, actor, outcome, loc)


@router.post("/venues/downloads/doaj", status_code=201)
async def download_doaj(
    state: StateDep,
    actor: ActorDep,
    body: Annotated[DownloadRequest, Body()],
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """Download the DOAJ journal list (CC BY-SA 4.0; about 25 MB). ``{results, items, attribution_text}``."""
    from orange_core.venues.data import list_rank_lists, record_results
    from orange_core.venues.doaj import download_doaj as run

    loc = _locale(state, locale)
    ws = state.workspaces.get(body.workspace).workspace if body.workspace else None
    _require_network(state, ws)
    try:
        async with _client(state) as client:
            results = await run(client)
    except VenueHostRefused:
        raise
    except VenueImportError as exc:
        raise VenueDownloadFailed(exc.message, details=exc.details) from exc
    await asyncio.to_thread(record_results, ws, results, actor)
    lists = await asyncio.to_thread(list_rank_lists)
    return {
        "results": [_result_json(r, loc) for r in results],
        "items": [_list_json(i, loc) for i in lists],
        "attribution_text": _attribution("doaj", loc),
    }


@router.get("/venues/facts")
async def venue_facts(
    state: StateDep,
    q: Annotated[str, Query(min_length=1, max_length=300, description="ISSN or venue name")],
    workspace: Annotated[str | None, Query(description="Apply this workspace's literature settings")] = None,
    locale: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    """OpenAlex facts of a venue plus its imported ranks and DOAJ entry: ``{facts, imported_ranks, doaj,
    attributions}``. Only the name / ISSN is sent; a project with literature access off reads the
    cache only (``literature.offline_cache_miss`` when not cached); demo mode never connects."""
    from orange_core.literature.service import LiteratureService
    from orange_core.venues.data import search_ranks
    from orange_core.venues.doaj import doaj_facts
    from orange_core.venues.facts import lookup_venue_facts
    from orange_core.venues.ranks import rank_json

    loc = _locale(state, locale)
    ws = state.workspaces.get(workspace).workspace if workspace else None
    service = LiteratureService.create(
        workspace=ws,
        app_config=state.app_config,
        secrets=state.secrets,
        offline=state.settings.runtime_mode == "demo",
        client=_client(state, follow_redirects=True)
        if state.extras.get(TRANSPORT_EXTRA) is not None
        else None,
    )
    async with service:
        facts = await lookup_venue_facts(service, q)
    queries = [q, *(facts.issns if facts else []), *([facts.display_name] if facts else [])]
    seen: set[tuple[str, str, str]] = set()
    ranks = []
    for query in queries:
        for rec in search_ranks(query):
            key = (rec.system, rec.edition, rec.name)
            if key not in seen:
                seen.add(key)
                ranks.append(rec)
    doaj = next((doaj_facts(r) for r in ranks if r.system == "doaj"), None)
    imported = [rank_json(r) for r in ranks]
    keys = {r["attribution"] for r in imported if r["attribution"]} | ({"openalex"} if facts else set())
    return {
        "facts": facts.model_dump(mode="json") if facts else None,
        "imported_ranks": imported,
        "doaj": doaj,
        "attributions": [_attribution(k, loc) for k in sorted(keys)],
    }
