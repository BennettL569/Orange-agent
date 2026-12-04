"""Ranks of a venue profile: its own ``systems`` plus the ranks the user imported (plan D9: "每个字段都带
{来源, 版次, 获取日期, 许可}"; §5.4 item 1 "在各评价体系中的等级（每一项都注明来源）").

* :func:`ranks_for_profile` — imported ranks (``~/.orange/venues/imports``) of a **venue** profile, found
  by ISSN / eISSN (journals) or by name / short name (conferences, or lists without ISSNs). Tier-class
  profiles describe a class of venues and have no imported ranks.
* :func:`effective_ranks` — the profile's own ranks and the imported ones as one list, the systems of
  the project's evaluation basis (``[venues] systems``) first, in their configured order.
* :func:`attribution_for` — the attribution a displayed record needs (DOAJ CC BY-SA 4.0, ccf-deadlines
  MIT, OpenAlex CC0), as a key of ``venues.attribution.<key>``; :func:`attributions_for` adds the
  sources an official CCF entry was enriched from.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import date, datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel

from orange_core.venues.errors import InvalidTier
from orange_core.venues.importers import RankRecord, lookup_rank
from orange_core.venues.schema import ProfileKind, VenueProfile, VenueType
from orange_core.venues.systems import SYSTEMS, canonical_system_id, tier_index

__all__ = [
    "ATTRIBUTION_ORDER",
    "EffectiveRank",
    "attribution_for",
    "attributions_for",
    "effective_ranks",
    "order_systems",
    "rank_json",
    "ranks_for_profile",
    "sort_attributions",
]


def attribution_for(record: Any) -> str | None:
    """``doaj`` / ``ccfddl`` / ``openalex`` / ``ccf_official`` for records whose source needs (or
    deserves) attribution where they are shown; ``None`` for the user's own imports."""
    system = str(getattr(record, "system", "") or "")
    source = str(getattr(record, "source", "") or "").casefold()
    extra = getattr(record, "extra", None) or {}
    if system == "doaj" or "doaj.org" in source:
        return "doaj"
    if isinstance(extra, dict) and extra.get("official"):
        return "ccf_official"
    if "ccfddl" in source or "ccf-deadlines" in source:
        return "ccfddl"
    if "openalex.org" in source:
        return "openalex"
    return None


#: display order of attribution lines
ATTRIBUTION_ORDER = ("ccf_official", "openalex", "ccfddl", "doaj")


def attributions_for(record: Any) -> list[str]:
    """Every attribution key ``record`` needs: its own source (:func:`attribution_for`) and the open
    sources an official CCF entry was enriched from (ISSNs from OpenAlex, dblp keys from ccf-deadlines)."""
    keys: set[str] = set()
    own = attribution_for(record)
    if own:
        keys.add(own)
    extra = getattr(record, "extra", None) or {}
    for source in (extra.get("enriched_from") or []) if isinstance(extra, dict) else []:
        text = str(source).casefold()
        if "ccfddl" in text or "ccf-deadlines" in text:
            keys.add("ccfddl")
        elif "openalex.org" in text:
            keys.add("openalex")
    return sort_attributions(keys)


def sort_attributions(keys: Any) -> list[str]:
    """Attribution keys in :data:`ATTRIBUTION_ORDER` (unknown keys last, alphabetically)."""
    order = {k: i for i, k in enumerate(ATTRIBUTION_ORDER)}
    return sorted(set(keys), key=lambda k: (order.get(k, len(order)), k))


def _tier_order(system: str, tier: str) -> int:
    if system not in SYSTEMS:
        return 99
    try:
        return tier_index(system, tier)
    except InvalidTier:
        return 99


def order_systems(systems: Iterable[str], basis: Sequence[str] | None) -> list[str]:
    """``systems`` with the evaluation basis first (in its order), the rest alphabetically."""
    basis_ids = [canonical_system_id(s) for s in basis or ()]
    present = list(dict.fromkeys(systems))
    first = [s for s in basis_ids if s in present]
    return first + sorted(s for s in present if s not in first)


def ranks_for_profile(
    profile: VenueProfile, *, home: Path | None = None, systems: Sequence[str] | None = None
) -> list[RankRecord]:
    """Imported ranks of ``profile`` (empty for tier profiles), optionally only of ``systems``.

    A journal with an ISSN is matched by its ISSN and eISSN; records found by name are added only when
    they carry no ISSN at all (lists without ISSNs), so a namesake with another ISSN never matches. A
    venue without ISSN (a conference) is matched by its English name and its slug as a short name
    (``neurips`` = ``NeurIPS``), keeping only conference records (or records without a type).
    Duplicates (same system, edition, tier and source) are dropped; the basis systems come first.
    """
    if profile.kind != ProfileKind.VENUE:
        return []
    wanted = [canonical_system_id(s) for s in systems] if systems else None
    issns = [x for x in (profile.issn, profile.eissn) if x]
    hits: list[RankRecord] = []
    if issns:
        for issn in issns:
            hits.extend(lookup_rank(issn, home=home, systems=wanted))
        for name in _names(profile):
            hits.extend(r for r in lookup_rank(name, home=home, systems=wanted) if not (r.issn or r.eissn))
    else:
        for query in (*_names(profile), profile.slug):
            hits.extend(
                r
                for r in lookup_rank(query, home=home, systems=wanted)
                if r.venue_type in (None, VenueType.CONFERENCE) and not (r.issn or r.eissn)
            )
    seen: set[tuple[str, str, str, str]] = set()
    unique: list[RankRecord] = []
    for rec in hits:
        key = (rec.system, rec.edition, rec.tier, rec.source)
        if key not in seen:
            seen.add(key)
            unique.append(rec)
    order = {s: i for i, s in enumerate(order_systems((r.system for r in unique), systems))}
    return sorted(unique, key=lambda r: (order[r.system], r.edition, _tier_order(r.system, r.tier)))


def _names(profile: VenueProfile) -> list[str]:
    names = [profile.name.en]
    if profile.name.zh and profile.name.zh != profile.name.en:
        names.append(profile.name.zh)
    return names


class EffectiveRank(BaseModel):
    """One rank of a venue as displayed and as given to the judges."""

    system: str
    tier: str
    edition: str | None = None
    source: str | None = None
    license: str | None = None
    retrieved_at: str | None = None
    origin: Literal["profile", "import"]
    in_basis: bool = False
    attribution: str | None = None


def _iso(value: date | datetime | None) -> str | None:
    if value is None:
        return None
    return value.date().isoformat() if isinstance(value, datetime) else value.isoformat()


def effective_ranks(
    profile: VenueProfile, imported: Sequence[RankRecord] = (), *, systems: Sequence[str] | None = None
) -> list[EffectiveRank]:
    """The profile's ``systems`` (origin ``profile``) and ``imported`` ranks (origin ``import``), basis
    systems first; within a system the profile's own rank comes before imported ones."""
    basis = {canonical_system_id(s) for s in systems or ()}
    out: list[EffectiveRank] = []
    for system_id, rank in profile.systems.items():
        out.append(
            EffectiveRank(
                system=system_id,
                tier=rank.tier,
                edition=rank.edition,
                source=rank.source,
                retrieved_at=_iso(rank.retrieved_at),
                origin="profile",
                in_basis=system_id in basis,
                attribution=attribution_for(rank) if rank.source else None,
            )
        )
    for rec in imported:
        out.append(
            EffectiveRank(
                system=rec.system,
                tier=rec.tier,
                edition=rec.edition,
                source=rec.source,
                license=rec.license,
                retrieved_at=_iso(rec.retrieved_at),
                origin="import",
                in_basis=rec.system in basis,
                attribution=attribution_for(rec),
            )
        )
    order = {s: i for i, s in enumerate(order_systems((r.system for r in out), systems))}
    return sorted(out, key=lambda r: (order[r.system], r.origin != "profile"))


def rank_json(record: RankRecord, *, basis: Sequence[str] | None = None) -> dict[str, Any]:
    """Wire form of one imported rank (``GET …/venues``, ``GET /venues/ranks``, the agent tool)."""
    basis_ids = {canonical_system_id(s) for s in basis or ()}
    return {
        "name": record.name,
        "issn": record.issn,
        "eissn": record.eissn,
        "abbr": record.abbr,
        "system": record.system,
        "tier": record.tier,
        "edition": record.edition,
        "source": record.source,
        "license": record.license,
        "retrieved_at": _iso(record.retrieved_at),
        "venue_type": record.venue_type.value if record.venue_type else None,
        "in_basis": record.system in basis_ids,
        "attribution": attribution_for(record),
        "unconfirmed": bool((record.extra or {}).get("unconfirmed")),
    }
