"""Wire summaries of venue profiles and evaluation systems, shared by the server (``GET
…/venues``) and the CLI's local reading outside a workspace, so both show the same thing.

A profile summary carries, besides its identity and ranks, what the interface must tell the user:
``stale_fields`` (data past its expiry date, §5.21 "数据可能已过时"), ``low_confidence_only`` (no
public review data to calibrate against, §5.4 item 5 "低置信度估计"), ``verified`` (the built-in file
matched its SHA-256, §5.8) and ``imported_ranks`` (ranks from the lists the user imported, D9).
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from orange_core.venues.importers import list_imports
from orange_core.venues.own import unconfirmed_fields
from orange_core.venues.ranks import rank_json, ranks_for_profile
from orange_core.venues.schema import expired_fields
from orange_core.venues.systems import SYSTEMS, canonical_system_id, list_systems, system_label

__all__ = ["available_systems", "profile_summary"]


def profile_summary(
    entry: Any,
    locale: str,
    *,
    now: datetime | None = None,
    systems: Sequence[str] | None = None,
    home: Path | None = None,
    with_ranks: bool = True,
) -> dict[str, Any]:
    """JSON summary of one :class:`~orange_core.venues.loader.ProfileEntry` (names in ``locale``).

    ``systems`` is the project's evaluation basis: its systems come first in ``systems`` / the
    imported ranks and are flagged ``in_basis``. ``with_ranks=False`` skips the imports lookup."""
    from orange_core.clock import utcnow
    from orange_core.venues.ranks import order_systems

    profile = entry.profile
    ordered = order_systems(profile.systems, systems) if systems else list(profile.systems)
    system, tier = (None, None)
    if profile.systems:
        system, rank = next(iter(profile.systems.items()))
        tier = rank.tier
    imported = ranks_for_profile(profile, home=home, systems=None) if with_ranks else []
    basis = list(systems or [])
    imported_ranks = [rank_json(r, basis=basis) for r in imported]
    if basis:
        order = {s: i for i, s in enumerate(order_systems((r["system"] for r in imported_ranks), basis))}
        imported_ranks.sort(key=lambda r: order[r["system"]])
    return {
        "id": profile.id,
        "slug": profile.slug,
        "name": profile.name.get(locale),
        "kind": profile.kind.value,
        "system": system,
        "tier": tier,
        "systems": {sid: profile.systems[sid].tier for sid in ordered},
        "venue_type": profile.venue_type.value,
        "discipline": profile.discipline.value,
        "profile_version": profile.profile_version,
        "schema_version": profile.schema_version,
        "default_confidence": profile.default_confidence.value,
        "low_confidence_only": profile.low_confidence_only,
        "stale_fields": expired_fields(profile, now or utcnow()),
        "layer": entry.layer,
        "editable": entry.layer != "builtin",
        "replaces": list(entry.shadowed),
        "unconfirmed_fields": unconfirmed_fields(profile) if entry.layer != "builtin" else [],
        "verified": getattr(entry, "verified", None),
        "imported_ranks": imported_ranks,
    }


def available_systems(
    locale: str, *, home: Path | None = None, basis: Sequence[str] | None = None
) -> list[dict[str, Any]]:
    """Every registered evaluation system plus the custom systems found in imported lists (their tiers
    cannot be ordered): ``[{id, label, kind, tiers, data, license, cs_only, imported, custom, missing}]``.

    ``basis`` is the project's evaluation basis: a custom system in it whose last list was removed is
    still listed, with ``missing: true``, so a client can show it and let the user take it out of the
    basis (it can no longer be added)."""
    imported: dict[str, int] = {}
    for summary in list_imports(home):
        imported[summary.system] = imported.get(summary.system, 0) + summary.count
    out = [
        {
            "id": s.id,
            "label": system_label(s.id, locale),
            "kind": s.kind.value,
            "tiers": list(s.tiers),
            "data": s.data.value,
            "license": s.license,
            "cs_only": s.cs_only,
            "imported": imported.get(s.id, 0),
            "custom": False,
            "missing": False,
        }
        for s in list_systems()
    ]
    for system_id in sorted(imported):
        if canonical_system_id(system_id) in SYSTEMS:
            continue
        out.append(_custom(system_id, imported[system_id], missing=False))
    listed = {entry["id"] for entry in out}
    for system_id in dict.fromkeys(canonical_system_id(s) for s in basis or ()):
        if system_id and system_id not in listed:
            out.append(_custom(system_id, 0, missing=True))
            listed.add(system_id)
    return out


def _custom(system_id: str, count: int, *, missing: bool) -> dict[str, Any]:
    return {
        "id": system_id,
        "label": system_id,
        "kind": None,
        "tiers": [],
        "data": "user_import",
        "license": None,
        "cs_only": False,
        "imported": count,
        "custom": True,
        "missing": missing,
    }
