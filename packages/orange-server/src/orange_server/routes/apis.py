"""Non-model APIs (plan §5.9): OpenAlex key, Crossref / Unpaywall mailto, Semantic Scholar opt-in …,
with today's usage and the rate-limit state of every literature service.

``[apis.<id>]`` lives in ``~/.orange/config.toml``; keys go to the secret store under ``key_ref``
(default ``api.<id>``) and are never echoed. ``GET /apis`` lists configured entries plus the known
APIs that are not configured yet (``configured: false``). Every literature service row carries
``usage_today`` (requests sent today, UTC), ``credits`` (OpenAlex: today's credits — a search costs 10,
not 1) and ``rate_limit`` (:class:`orange_core.literature.status.ApiRateStatus`: ``ok`` / ``idle`` /
``backing_off`` / ``rate_limited`` / ``exhausted`` / ``auth_failed`` / ``blocked`` / ``unavailable`` /
``off``, Orange's pacing, the window the service reported). ``enabled = false`` on an entry switches a
service off app-wide; Semantic Scholar (non-commercial terms) is off until an entry enables it.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Annotated, Any

from fastapi import APIRouter, Body
from orange_core.config import ApiConfig, AppConfig
from orange_core.errors import NotFoundError, ValidationFailed
from orange_core.literature.errors import (
    SourceAuthFailed,
    SourceBlocked,
    SourceRateLimited,
    SourceUnavailable,
)
from orange_core.literature.http import ALL_SERVICES, MAILTO_SERVICES, user_agent
from orange_core.models.providers import validate_base_url
from pydantic import BaseModel, Field

from orange_server.routes import StateDep, items
from orange_server.routes.providers import run_probe
from orange_server.state import AppState

router = APIRouter(tags=["apis"])

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAILTO_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

#: Built-in knowledge about the APIs Orange talks to (labels, endpoints, what they need). ``role``:
#: ``source`` — a literature search source (``[literature] sources``); ``helper`` — answers questions
#: about identifiers only. ``opt_in``: off until an ``[apis.<id>]`` entry enables it. ``terms``: a
#: licence note the settings page shows (``literature.api_status.<kind>_terms``).
KNOWN_APIS: dict[str, dict[str, Any]] = {
    "openalex": {
        "label": "OpenAlex",
        "base_url": "https://api.openalex.org",
        "key": "optional",
        "mailto": "recommended",
        "role": "source",
    },
    "crossref": {
        "label": "Crossref",
        "base_url": "https://api.crossref.org",
        "key": None,
        "mailto": "recommended",
        "role": "source",
    },
    "arxiv": {
        "label": "arXiv",
        "base_url": "https://export.arxiv.org/api",
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "dblp": {
        "label": "dblp",
        "base_url": "https://sparql.dblp.org",
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "openreview": {
        "label": "OpenReview",
        "base_url": "https://api2.openreview.net",
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "europepmc": {
        "label": "Europe PMC (PubMed)",
        "base_url": "https://www.ebi.ac.uk/europepmc/webservices/rest",
        "key": None,
        "mailto": None,
        "role": "source",
    },
    "semantic_scholar": {
        "label": "Semantic Scholar",
        "base_url": "https://api.semanticscholar.org/graph/v1",
        "key": "optional",
        "mailto": None,
        "role": "source",
        "opt_in": True,
        "terms": "non_commercial",
    },
    "doi": {
        "label": "doi.org (DOI registration agencies)",
        "base_url": "https://doi.org",
        "key": None,
        "mailto": None,
        "role": "helper",
    },
    "datacite": {
        "label": "DataCite",
        "base_url": "https://api.datacite.org",
        "key": None,
        "mailto": None,
        "role": "helper",
    },
    "opencitations": {
        "label": "OpenCitations",
        "base_url": "https://api.opencitations.net",
        "key": "optional",
        "mailto": None,
        "role": "helper",
    },
    "unpaywall": {
        "label": "Unpaywall",
        "base_url": "https://api.unpaywall.org/v2",
        "key": None,
        "mailto": "required",
        "role": "helper",
    },
}
#: Documented daily request limits (``None``: none published, or not counted in requests).
DAILY_LIMITS: dict[str, int] = {"unpaywall": 100_000}
#: The identifier each test request looks up (public, well known).
_TEST_DOI = "10.1038/nature12373"


class SaveApiRequest(BaseModel):
    id: str = Field(min_length=1, max_length=64)
    kind: str | None = Field(default=None, max_length=64, description="Defaults to the id for known APIs")
    label: str | None = Field(default=None, max_length=200)
    api_key: str | None = Field(default=None, max_length=8_192, repr=False)
    mailto: str | None = Field(default=None, max_length=320)
    base_url: str | None = Field(default=None, max_length=2_000)
    enabled: bool | None = None


class NotConfigured(NotFoundError):
    code = "apis.not_found"


def _enabled(kind: str, cfg: ApiConfig | None) -> bool:
    if cfg is not None:
        return cfg.enabled
    return not KNOWN_APIS.get(kind, {}).get("opt_in", False)


def _status(kind: str, *, enabled: bool, keyed: bool, mailto: bool) -> dict[str, Any] | None:
    """Today's usage and rate-limit state of a literature service (``None`` for other APIs, or when the
    usage files cannot be read)."""
    if kind not in ALL_SERVICES:
        return None
    try:
        from orange_core.literature.status import api_status, service_bucket

        status = api_status(
            kind,
            enabled=enabled,
            bucket=service_bucket(kind, mailto=mailto, keyed=keyed),
            openalex_keyed=keyed,
        )
    except Exception:  # informational only: never fail the listing
        return None
    return status.model_dump(mode="json")


def effective_mailto(apis: Mapping[str, ApiConfig], kind: str, cfg: ApiConfig | None) -> str | None:
    """The contact e-mail ``kind`` is sent with, as far as the app config decides it: the entry's own,
    else — for the services that take one (``MAILTO_SERVICES``: Crossref, OpenAlex, Unpaywall) — that
    of an enabled entry of such a service (the app-level part of
    :meth:`orange_core.literature.service.LiteratureSettings.resolve`; a project's ``[literature]
    mailto`` comes first when a project runs)."""
    if cfg is not None and cfg.mailto:
        return cfg.mailto
    if kind not in MAILTO_SERVICES:
        return None
    return next(
        (a.mailto for a in apis.values() if a.enabled and a.mailto and a.kind.lower() in MAILTO_SERVICES),
        None,
    )


def api_json(state: AppState, api_id: str, cfg: ApiConfig | None) -> dict[str, Any]:
    kind = cfg.kind if cfg is not None else api_id
    known = KNOWN_APIS.get(kind, {})
    key_present = False
    if cfg is not None and cfg.key_ref:
        try:
            key_present = state.secrets.has(cfg.key_ref)
        except Exception:
            key_present = False
    extra = cfg.model_extra or {} if cfg is not None else {}
    mailto = cfg.mailto if cfg is not None else None
    used_mailto = effective_mailto(state.app_config.apis, kind, cfg)
    enabled = _enabled(kind, cfg)
    status = _status(kind, enabled=enabled, keyed=key_present, mailto=bool(used_mailto))
    credits = None
    if status is not None and status.get("credits_limit") is not None:
        credits = {
            "used": status.get("credits_used"),
            "remaining": status.get("credits_remaining"),
            "limit": status.get("credits_limit"),
        }
    ready = (
        enabled
        and (known.get("key") != "required" or key_present)
        and (known.get("mailto") != "required" or bool(used_mailto))
    )
    return {
        "id": api_id,
        "kind": kind,
        "label": extra.get("label") or known.get("label") or api_id,
        "role": known.get("role"),
        "opt_in": bool(known.get("opt_in", False)),
        "terms": known.get("terms"),
        "configured": cfg is not None,
        "key_present": key_present,
        "key_ref": cfg.key_ref if cfg is not None else None,
        "mailto": mailto,
        # the address actually sent (this entry's, else another polite-pool entry's); null: none
        "mailto_effective": used_mailto,
        "base_url": (cfg.base_url if cfg is not None else None) or known.get("base_url"),
        "enabled": enabled,
        "ready": ready,
        "needs_key": known.get("key") == "required",
        "key_optional": known.get("key") == "optional",
        "mailto_required": known.get("mailto") == "required",
        # what the settings form offers: a key field / a contact e-mail field (unknown APIs: a key)
        "accepts_key": known.get("key") is not None if known else True,
        "accepts_mailto": known.get("mailto") is not None,
        "usage_today": status.get("requests_today") if status is not None else None,
        "daily_limit": DAILY_LIMITS.get(kind),
        "credits": credits,
        "rate_limit": status,
    }


@router.get("/apis")
def list_apis(state: StateDep) -> dict[str, Any]:
    apis = state.app_config.apis
    out = [api_json(state, aid, cfg) for aid, cfg in apis.items()]
    configured_kinds = {cfg.kind for cfg in apis.values()} | set(apis)
    out.extend(api_json(state, kind, None) for kind in KNOWN_APIS if kind not in configured_kinds)
    return items(out)


def _switch_targets(current: AppConfig, body: SaveApiRequest) -> list[str]:
    """The existing entries a request that only switches a known API on or off by its kind applies to
    (``{"id": "semantic_scholar", "enabled": true}`` while ``[apis.s2]`` has ``kind =
    "semantic_scholar"``): every entry of that kind, when no entry has the requested id. Empty for any
    other request (it creates or updates ``[apis.<id>]`` as usual)."""
    if body.enabled is None or body.id in current.apis or body.id not in KNOWN_APIS:
        return []
    if any(v is not None for v in (body.api_key, body.mailto, body.base_url, body.label)):
        return []
    if body.kind is not None and body.kind.strip().lower() != body.id:
        return []
    return [aid for aid, cfg in current.apis.items() if cfg.kind.strip().lower() == body.id]


@router.post("/apis")
def save_api(state: StateDep, body: Annotated[SaveApiRequest, Body()]) -> dict[str, Any]:
    """Create or update ``[apis.<id>]``; ``api_key`` goes to the keyring (never echoed).

    A request that only switches a known API on or off (``id`` = its kind, ``enabled``, nothing else)
    while no entry has that id but entries of that kind exist switches those entries instead of creating
    a second one (``orange api enable semantic_scholar`` after ``orange api add s2 --kind
    semantic_scholar``); the answer is the first switched entry (its own ``id``)."""
    if not _ID_RE.match(body.id):
        raise ValidationFailed("API ids are lower-case letters, digits, '-' and '_'", details={"field": "id"})
    saved: dict[str, ApiConfig] = {}
    saved_id: dict[str, str] = {}

    def edit(current: AppConfig) -> AppConfig:  # read-modify-write of config.toml as it is on disk
        targets = _switch_targets(current, body)
        if targets:
            apis = dict(current.apis)
            for aid in targets:
                apis[aid] = apis[aid].model_copy(update={"enabled": body.enabled})
            saved["cfg"], saved_id["id"] = apis[targets[0]], targets[0]
            return current.model_copy(update={"apis": apis})
        existing = current.apis.get(body.id)
        kind = (body.kind or (existing.kind if existing else None) or body.id).strip().lower()
        mailto = body.mailto.strip() if body.mailto is not None else (existing.mailto if existing else None)
        mailto = mailto or None
        if mailto is not None and not _MAILTO_RE.match(mailto):
            raise ValidationFailed("mailto must be an e-mail address", details={"field": "mailto"})
        base_url = (
            body.base_url.strip() if body.base_url is not None else (existing.base_url if existing else None)
        )
        base_url = validate_base_url(base_url, allow_http=False) if base_url else None
        new_key = body.api_key.strip() if body.api_key is not None else ""
        key_ref = (existing.key_ref if existing else None) or (f"api.{body.id}" if new_key else None)
        extra = dict(existing.model_extra or {}) if existing else {}
        if body.label is not None:
            extra["label"] = body.label
        try:
            cfg = ApiConfig(
                kind=kind,
                key_ref=key_ref,
                mailto=mailto,
                base_url=base_url,
                # a new entry of an opt-in API (Semantic Scholar) stays off until it is turned on
                enabled=body.enabled
                if body.enabled is not None
                else (existing.enabled if existing else not KNOWN_APIS.get(kind, {}).get("opt_in", False)),
                **extra,
            )
        except ValueError as exc:
            raise ValidationFailed(str(exc), details={"api": body.id}) from None
        if new_key and key_ref is not None:
            state.secrets.set(key_ref, new_key)
        saved["cfg"] = cfg
        return current.model_copy(update={"apis": {**current.apis, body.id: cfg}})

    state.edit_app_config(edit)
    cfg = saved["cfg"]
    return api_json(state, saved_id.get("id", body.id), cfg)


def _probe(state: AppState, api_id: str, cfg: ApiConfig | None) -> tuple[str, dict[str, str]] | None:
    """URL and headers of one cheap request with the stored settings. Keys go into headers (never into
    the URL, which ends up in logs); the contact e-mail only to the services that use it."""
    kind = cfg.kind if cfg is not None else api_id
    known = KNOWN_APIS.get(kind)
    if known is None:
        return None
    base = ((cfg.base_url if cfg is not None else None) or known["base_url"]).rstrip("/")
    key = state.secrets.get(cfg.key_ref) if cfg is not None and cfg.key_ref else None
    mailto = effective_mailto(state.app_config.apis, kind, cfg)
    headers = {
        "User-Agent": user_agent(mailto if kind in MAILTO_SERVICES else None),
        "Accept": "application/json",
    }
    params: dict[str, str] = {}
    if kind == "openalex":
        path = "/works"
        params["per-page"] = "1"
        if key:
            headers["Authorization"] = f"Bearer {key}"
    elif kind == "crossref":
        path = "/works"
        params["rows"] = "0"
    elif kind == "unpaywall":
        path = f"/{_TEST_DOI}"
        params["email"] = mailto or ""
    elif kind == "semantic_scholar":
        path = "/paper/search"
        params.update({"query": "transformer", "limit": "1", "fields": "title"})
        if key:
            headers["x-api-key"] = key
    elif kind == "arxiv":
        path = "/query"
        params.update({"id_list": "1706.03762", "max_results": "1"})
        headers["Accept"] = "application/atom+xml"
    elif kind == "dblp":
        path = "/sparql"
        params.update({"query": "ASK {}", "format": "json"})
        headers["Accept"] = "application/sparql-results+json"
    elif kind == "openreview":
        path = "/notes/search"
        params.update({"term": "transformer", "source": "forum", "limit": "1"})
    elif kind == "europepmc":
        path = "/search"
        params.update({"query": "transformer", "format": "json", "pageSize": "1"})
    elif kind == "doi":
        path = f"/ra/{_TEST_DOI}"
    elif kind == "datacite":
        path = "/heartbeat"
        headers["Accept"] = "text/plain"
    else:  # opencitations
        path = f"/meta/v1/metadata/doi:{_TEST_DOI}"
        if key:
            headers["authorization"] = key
    import httpx

    url = str(httpx.URL(base + path, params=params))
    return url, headers


def _record_probe(kind: str, result: dict[str, Any]) -> None:
    """A test request counts like any other request of the service (today's usage, latest outcome)."""
    if kind not in ALL_SERVICES:
        return
    status = result.get("status") if isinstance(result.get("status"), int) else None
    if result.get("ok"):
        error = None
    elif status == 401:
        error = SourceAuthFailed.code
    elif status == 403:
        error = SourceBlocked.code
    elif status == 429:
        error = SourceRateLimited.code
    else:
        error = SourceUnavailable.code
    try:
        from orange_core.literature.usage import LiteratureUsageStore

        LiteratureUsageStore().record(kind, status=status, error=error)
    except Exception:  # informational only
        return


@router.post("/apis/{api_id}/test")
def test_api(state: StateDep, api_id: str) -> dict[str, Any]:
    """One lightweight request to the API with the stored settings (10 s timeout)."""
    cfg = state.app_config.apis.get(api_id)
    if cfg is None and api_id not in KNOWN_APIS:
        raise NotConfigured(f"no API {api_id!r} is configured", details={"api": api_id})
    kind = cfg.kind if cfg is not None else api_id
    if kind == "unpaywall" and not effective_mailto(state.app_config.apis, kind, cfg):
        return {
            "ok": False,
            "code": "apis.mailto_required",
            "message": "Unpaywall needs a contact e-mail.",
            "latency_ms": None,
        }
    probe = _probe(state, api_id, cfg)
    if probe is None:
        return {
            "ok": False,
            "code": "apis.test_unsupported",
            "message": "This API cannot be tested.",
            "latency_ms": None,
        }
    result = run_probe(*probe)
    _record_probe(kind, result)
    result["api"] = api_id
    return result
