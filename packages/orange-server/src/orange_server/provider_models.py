"""Bounded, endpoint-specific model discovery. Only ids and the configured base are persisted."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path
from typing import Any

from orange_core.clock import format_ts, parse_ts, utcnow
from orange_core.kb.files import atomic_write_text
from orange_core.models import ModelCatalog, ModelCost
from orange_core.models.errors import InvalidProviderId
from orange_core.models.providers import PROVIDER_ID_RE
from orange_core.paths import HomePaths
from orange_core.runtime_api import ModelRef
from pydantic import BaseModel, Field

MAX_IDS = 5000
MAX_BODY = 5 * 1024 * 1024
CACHE_TTL = timedelta(days=1)


def model_ids(data: Any) -> list[str] | None:
    """None means a shape error. An empty model list is a valid response."""
    if not isinstance(data, dict):
        return None
    rows = data.get("data")
    if not isinstance(rows, list):
        rows = data.get("models")
    if not isinstance(rows, list):
        return None
    found: dict[str, None] = {}
    for row in rows:
        mid = row.get("id", row.get("name")) if isinstance(row, dict) else row
        if isinstance(mid, str) and 0 < len(mid) <= 200 and mid.strip() and mid.isprintable():
            found[mid] = None
            if len(found) == MAX_IDS:
                break
    return list(found)


def cache_path(home: Path, provider: str) -> Path:
    if not PROVIDER_ID_RE.fullmatch(provider):
        raise InvalidProviderId("invalid provider id", details={"provider": provider})
    return HomePaths(home).cache / "provider-models" / f"{provider}.json"


class ModelList(BaseModel):
    base_url: str | None
    fetched_at: str
    ids: list[str] = Field(max_length=MAX_IDS)

    @classmethod
    def read(cls, home: Path, provider: str, base_url: str | None) -> ModelList | None:
        try:
            path = cache_path(home, provider)
            entry = cls.model_validate_json(path.read_bytes())
            parse_ts(entry.fetched_at)
            if entry.base_url == base_url and model_ids({"data": entry.ids}) == entry.ids:
                return entry
        except (OSError, ValueError, InvalidProviderId):
            pass
        return None

    @classmethod
    def save(cls, home: Path, provider: str, base_url: str | None, ids: list[str]) -> ModelList:
        entry = cls(base_url=base_url, fetched_at=format_ts(utcnow()), ids=ids)
        atomic_write_text(cache_path(home, provider), entry.model_dump_json())
        return entry

    def render(self, provider: str, catalog: ModelCatalog) -> dict[str, Any]:
        items = []
        for model in self.ids:
            ref = ModelRef(provider=provider, model=model)
            cost, source = catalog.price_info(ref)
            items.append({
                "id": ref.ref,
                "model": model,
                "family": catalog.family_of(ref),
                "type": catalog.model_type(ref),
                "price": {**(cost or ModelCost()).model_dump(), "source": source},
            })
        return {
            "items": items,
            "fetched_at": self.fetched_at,
            "stale": utcnow() - parse_ts(self.fetched_at) >= CACHE_TTL,
        }
