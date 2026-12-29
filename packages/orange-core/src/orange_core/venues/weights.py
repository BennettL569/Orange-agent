"""Which score weights a target venue uses: ``top``, ``standard`` or ``entry`` (plan §5.3)."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Any

from orange_core.venues.errors import VenueNotFound

if TYPE_CHECKING:
    from orange_core.venues.loader import VenueRegistry
    from orange_core.workspace import Workspace

__all__ = ["WEIGHT_PROFILE_ORDER", "registry_weight_profiles", "tier_weight_profile", "workspace_weight_profiles"]

log = logging.getLogger(__name__)

#: Weight profiles of :data:`orange_core.points.scoring.WEIGHT_PROFILES`, lowest bar first.
WEIGHT_PROFILE_ORDER: tuple[str, ...] = ("entry", "standard", "top")

#: (evaluation system, tier) → weight profile. Plan §5.3: top venues weigh N and E, lower tiers F and V.
_TIER_PROFILES: dict[str, dict[str, str]] = {
    "ccf": {"A": "top", "B": "standard", "C": "entry"},
    "core": {"A*": "top", "A": "top", "B": "standard", "C": "entry"},
    "jcr": {"Q1": "top", "Q2": "standard", "Q3": "entry", "Q4": "entry"},
    "cas2025": {"1": "top", "2": "standard", "3": "entry", "4": "entry"},
    "xinrui2026": {"1": "top", "2": "standard", "3": "entry", "4": "entry"},
    "sjr": {"Q1": "top", "Q2": "standard", "Q3": "entry", "Q4": "entry"},
    "sci": {"indexed": "standard"},
    "scopus": {"indexed": "entry"},
    "ei": {"indexed": "entry"},
    "pku_core": {"core": "entry"},
    "cssci": {"core": "entry", "extended": "entry"},
    "cscd": {"core": "entry", "extended": "entry"},
    "doaj": {"listed": "entry"},
    "openalex": {"listed": "entry"},
}


def tier_weight_profile(systems: Mapping[str, Any], profile_id: str = "") -> str:
    """Weight profile (``top`` / ``standard`` / ``entry``) of a venue or tier profile from its ranks
    (the highest bar any of its systems implies); ``standard`` when nothing is known. Workshop /
    preprint profiles are ``entry``."""
    best: str | None = None
    for system_id, rank in systems.items():
        tier = getattr(rank, "tier", rank)
        profile = _TIER_PROFILES.get(str(system_id), {}).get(str(tier))
        if profile is None:
            continue
        if best is None or WEIGHT_PROFILE_ORDER.index(profile) > WEIGHT_PROFILE_ORDER.index(best):
            best = profile
    if best is None and ("workshop" in profile_id or "preprint" in profile_id):
        return "entry"
    return best or "standard"


def registry_weight_profiles(registry: VenueRegistry) -> Callable[[str], str]:
    """Target id → weight profile, from the profiles of ``registry`` (``standard`` for an unknown target
    or an unreadable profile: a broken file must not break scoring)."""
    known: dict[str, str] = {}
    generation = [registry.generation]

    def profile_for(target_id: str) -> str:
        if generation[0] != registry.generation:  # the profiles were re-read
            known.clear()
            generation[0] = registry.generation
        if target_id not in known:
            try:
                profile = registry.get(target_id)
            except VenueNotFound:
                known[target_id] = "standard"
            except Exception:
                log.exception("cannot load venue profile %r; using the standard weights", target_id)
                known[target_id] = "standard"
            else:
                known[target_id] = tier_weight_profile(profile.systems, profile.id)
        return known[target_id]

    return profile_for


def workspace_weight_profiles(workspace: Workspace) -> Callable[[str], str]:
    """:func:`registry_weight_profiles` of the workspace's venues, read on first use."""
    resolver: Callable[[str], str] | None = None

    def profile_for(target_id: str) -> str:
        nonlocal resolver
        if resolver is None:
            from orange_core.venues.loader import VenueRegistry

            resolver = registry_weight_profiles(VenueRegistry.for_workspace(workspace))
        return resolver(target_id)

    return profile_for
