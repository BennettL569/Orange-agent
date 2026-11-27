"""Non-model API credentials (plan §5.9): OpenAlex key, Crossref / Unpaywall mailto, Semantic Scholar …

``[apis.<id>]`` lives in ``~/.orange/config.toml``; keys go to the secret store under ``key_ref``
(default ``api.<id>``) and are never echoed. ``GET /apis`` lists configured entries plus the known
APIs that are not configured yet (``configured: false``).
"""

from __future__ import annotations

import re
from typing import Annotated, Any

from fastapi import APIRouter, Body
from orange_core.config import ApiConfig, AppConfig
from orange_core.errors import NotFoundError, ValidationFailed
from orange_core.models.providers import validate_base_url
from pydantic import BaseModel, Field

from orange_server.routes import StateDep, items
from orange_server.routes.providers import USER_AGENT, run_probe
from orange_server.state import AppState

router = APIRouter(tags=["apis"])

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_MAILTO_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

#: Built-in knowledge about the APIs Orange talks to (labels, endpoints, what they need).
KNOWN_APIS: dict[str, dict[str, Any]] = {
    "openalex": {
        "label": "OpenAlex",
        "base_url": "https://api.openalex.org",
        "key": "optional",
        "mailto": "recommended",
    },
    "crossref": {
        "label": "Crossref",
        "base_url": "https://api.crossref.org",
        "key": None,
        "mailto": "recommended",
    },
    "unpaywall": {
        "label": "Unpaywall",
        "base_url": "https://api.unpaywall.org/v2",
        "key": None,
        "mailto": "required",
    },
    "semantic_scholar": {
        "label": "Semantic Scholar",
        "base_url": "https://api.semanticscholar.org/graph/v1",
        "key": "optional",
        "mailto": None,
    },
}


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


def _usage(kind: str, keyed: bool) -> tuple[int | None, int | None]:
    if kind != "openalex":
        return None, None
    try:
        from orange_core.literature.http import OpenAlexUsageStore

        usage = OpenAlexUsageStore().today(account="key" if keyed else "anonymous")
    except Exception:
        return None, None
    if usage is None:
        return 0, None
    return usage.requests, usage.limit


def api_json(state: AppState, api_id: str, cfg: ApiConfig | None) -> dict[str, Any]:
    kind = cfg.kind if cfg is not None else api_id
    known = KNOWN_APIS.get(kind, {})
    key_present = False
    if cfg is not None and cfg.key_ref:
        try:
            key_present = state.secrets.has(cfg.key_ref)
        except Exception:
            key_present = False
    usage_today, daily_limit = _usage(kind, key_present)
    extra = cfg.model_extra or {} if cfg is not None else {}
    return {
        "id": api_id,
        "kind": kind,
        "label": extra.get("label") or known.get("label") or api_id,
        "configured": cfg is not None,
        "key_present": key_present,
        "key_ref": cfg.key_ref if cfg is not None else None,
        "mailto": cfg.mailto if cfg is not None else None,
        "base_url": (cfg.base_url if cfg is not None else None) or known.get("base_url"),
        "enabled": cfg.enabled if cfg is not None else True,
        "needs_key": known.get("key") == "required",
        "key_optional": known.get("key") == "optional",
        "mailto_required": known.get("mailto") == "required",
        "usage_today": usage_today,
        "daily_limit": daily_limit,
    }


@router.get("/apis")
def list_apis(state: StateDep) -> dict[str, Any]:
    apis = state.app_config.apis
    out = [api_json(state, aid, cfg) for aid, cfg in apis.items()]
    configured_kinds = {cfg.kind for cfg in apis.values()} | set(apis)
    out.extend(api_json(state, kind, None) for kind in KNOWN_APIS if kind not in configured_kinds)
    return items(out)


@router.post("/apis")
def save_api(state: StateDep, body: Annotated[SaveApiRequest, Body()]) -> dict[str, Any]:
    """Create or update ``[apis.<id>]``; ``api_key`` goes to the keyring (never echoed)."""
    if not _ID_RE.match(body.id):
        raise ValidationFailed("API ids are lower-case letters, digits, '-' and '_'", details={"field": "id"})
    saved: dict[str, ApiConfig] = {}

    def edit(current: AppConfig) -> AppConfig:  # read-modify-write of config.toml as it is on disk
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
                enabled=body.enabled
                if body.enabled is not None
                else (existing.enabled if existing else True),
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
    return api_json(state, body.id, cfg)


def _probe(state: AppState, api_id: str, cfg: ApiConfig | None) -> tuple[str, dict[str, str]] | None:
    kind = cfg.kind if cfg is not None else api_id
    known = KNOWN_APIS.get(kind)
    if known is None:
        return None
    base = ((cfg.base_url if cfg else None) or known["base_url"]).rstrip("/")
    key = state.secrets.get(cfg.key_ref) if cfg is not None and cfg.key_ref else None
    mailto = cfg.mailto if cfg is not None else None
    headers = {
        "User-Agent": f"{USER_AGENT}{f' mailto:{mailto}' if mailto else ''}",
        "Accept": "application/json",
    }
    params: dict[str, str] = {}
    if kind == "openalex":
        path = "/works"
        params["per-page"] = "1"
        if mailto:
            params["mailto"] = mailto
        if key:
            params["api_key"] = key
    elif kind == "crossref":
        path = "/works"
        params["rows"] = "0"
        if mailto:
            params["mailto"] = mailto
    elif kind == "unpaywall":
        path = "/10.1038/nature12373"
        params["email"] = mailto or ""
    else:  # semantic_scholar
        path = "/paper/search"
        params.update({"query": "transformer", "limit": "1", "fields": "title"})
        if key:
            headers["x-api-key"] = key
    import httpx

    url = str(httpx.URL(base + path, params=params))
    return url, headers


@router.post("/apis/{api_id}/test")
def test_api(state: StateDep, api_id: str) -> dict[str, Any]:
    """One lightweight request to the API with the stored settings (10 s timeout)."""
    cfg = state.app_config.apis.get(api_id)
    if cfg is None and api_id not in KNOWN_APIS:
        raise NotConfigured(f"no API {api_id!r} is configured", details={"api": api_id})
    kind = cfg.kind if cfg is not None else api_id
    if kind == "unpaywall" and not (cfg and cfg.mailto):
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
    result["api"] = api_id
    return result
