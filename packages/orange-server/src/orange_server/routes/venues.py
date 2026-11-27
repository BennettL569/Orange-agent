"""``GET /workspaces/{ws}/venues``: available venue / tier profiles + the configured targets."""

from __future__ import annotations

import logging
from typing import Annotated, Any

from fastapi import APIRouter, Query
from orange_core.venues.errors import VenueNotFound

from orange_server.routes import WorkspaceDep

router = APIRouter(tags=["venues"])
log = logging.getLogger(__name__)


def profile_json(entry: Any, locale: str) -> dict[str, Any]:
    profile = entry.profile
    system, tier = (None, None)
    if profile.systems:
        system, rank = next(iter(profile.systems.items()))
        tier = rank.tier
    return {
        "id": profile.id,
        "slug": profile.slug,
        "name": profile.name.get(locale),
        "kind": profile.kind.value,
        "system": system,
        "tier": tier,
        "systems": {sid: rank.tier for sid, rank in profile.systems.items()},
        "venue_type": profile.venue_type.value,
        "discipline": profile.discipline.value,
        "profile_version": profile.profile_version,
        "default_confidence": profile.default_confidence.value,
        "layer": entry.layer,
    }


@router.get("/workspaces/{ws}/venues")
def get_venues(
    ow: WorkspaceDep, locale: Annotated[str | None, Query(description="Language of profile names")] = None
) -> dict[str, Any]:
    """``{profiles: [...], targets: [{id, priority, profile_id, weight_profile}], problems: [...]}``."""
    loc = locale or ow.workspace.config.locale.ui_locale
    registry = ow.venues
    profiles = [profile_json(e, loc) for e in registry.entries()]
    targets = []
    for target in ow.workspace.config.venues.targets:
        try:
            resolved: str | None = registry.resolve_id(target.id)
        except VenueNotFound:
            resolved = None
        targets.append(
            {
                "id": target.id,
                "priority": target.priority,
                "profile_id": resolved,
                "weight_profile": ow.profile_for(target.id),
            }
        )
    return {
        "profiles": profiles,
        "targets": targets,
        "systems": list(ow.workspace.config.venues.systems),
        "save_threshold": ow.workspace.config.venues.save_threshold,
        "problems": list(registry.problems),
    }
