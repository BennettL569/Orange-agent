"""Venue / tier profile tools (plan §5.4). Read-only; profile file paths are never returned."""

from __future__ import annotations

from typing import Annotated, Any, Literal

from orange_core.runtime_api import ToolContext
from pydantic import Field

from orange_capabilities._common import (
    SHORT_CHARS,
    TEXT_CHARS,
    clip,
    enum_value,
    iso,
    optional,
    prune,
    require,
    rnd,
    services_of,
)

__all__ = ["get_targets", "get_venue_profile", "list_venue_profiles", "profile_row"]

MAX_LIST = 100


def profile_row(profile: Any) -> dict[str, Any]:
    """Compact list row of a :class:`~orange_core.venues.schema.VenueProfile`."""
    return prune(
        {
            "id": profile.id,
            "kind": enum_value(profile.kind),
            "name": clip(profile.name.en, 160),
            "name_zh": clip(profile.name.zh, 80),
            "venue_type": enum_value(profile.venue_type),
            "discipline": enum_value(profile.discipline),
            "systems": {s: r.tier for s, r in profile.systems.items()},
        }
    )


def list_venue_profiles(
    ctx: ToolContext,
    kind: Literal["tier", "venue"] | None = None,
    query: Annotated[str, Field(max_length=200)] | None = None,
    limit: Annotated[int, Field(ge=1, le=MAX_LIST)] = 50,
) -> dict[str, Any]:
    """List the venue and tier profiles Orange can assess points against (built-in, user and
    project profiles).

    Args:
        kind: "tier" for tier classes (e.g. CCF-A AI conferences), "venue" for single venues.
        query: Only profiles matching this text (name, id, rank such as "ccf-a", topic).
        limit: Maximum number of profiles to return.
    """
    registry = require(services_of(ctx), "venues")
    limit = max(1, min(limit, MAX_LIST))
    if query and query.strip():
        profiles = registry.search(query, kind=kind, limit=MAX_LIST)
    else:
        profiles = registry.list(kind)
    return {
        "items": [profile_row(p) for p in profiles[:limit]],
        "total": len(profiles),
        "truncated": len(profiles) > limit,
    }


def get_venue_profile(
    ctx: ToolContext, profile_id: Annotated[str, Field(min_length=1, max_length=200)]
) -> dict[str, Any]:
    """One venue / tier profile: scope, review criteria, evidence bar, score weights, length,
    acceptance rate and AI-use policy.

    Args:
        profile_id: Profile id such as "venue/iclr" or "tier/ccf-a-ai-ml-conf" (a bare slug works too).
    """
    registry = require(services_of(ctx), "venues")
    entry = registry.entry(profile_id)
    p = entry.profile
    bar = p.evidence_bar
    out = profile_row(p) | {
        "profile_version": p.profile_version,
        "layer": entry.layer,
        "issn": p.issn,
        "eissn": p.eissn,
        "publisher": clip(p.publisher, 160),
        "systems": {s: prune({"tier": r.tier, "edition": clip(r.edition, 80)}) for s, r in p.systems.items()},
        "scope": prune(
            {
                "summary": clip(p.scope.summary.en, TEXT_CHARS),
                "summary_zh": clip(p.scope.summary.zh, TEXT_CHARS),
                "url": p.scope.url,
                "topics": [clip(x, 80) for x in p.scope.topics[:30]],
            }
        ),
        "article_types": [enum_value(a) for a in p.article_types],
        "contribution_types": [clip(c, 80) for c in p.contribution_types[:20]],
        "length": prune(
            {
                "pages": p.length.pages,
                "words": p.length.words,
                "notes": clip(p.length.notes, SHORT_CHARS),
            }
        )
        if p.length is not None
        else None,
        "languages": list(p.languages),
        "review_criteria": [
            prune(
                {
                    "id": c.id,
                    "name": clip(c.name.en, 120),
                    "weight": rnd(c.weight, 3),
                    "description": clip(c.description, SHORT_CHARS),
                }
            )
            for c in p.review_criteria[:20]
        ],
        "evidence_bar": prune(
            {
                "N_min": bar.N_min,
                "S_min": bar.S_min,
                "E_min": bar.E_min,
                "requires_experiment": bar.requires_experiment,
                "min_seeds": bar.min_seeds,
                "notes": clip(bar.notes, SHORT_CHARS),
            }
        ),
        "weights": {enum_value(d): rnd(w, 3) for d, w in p.weights.items()},
        "acceptance_rate": prune(
            {
                "value": rnd(p.acceptance_rate.value, 3),
                "year": p.acceptance_rate.year,
                "source": clip(p.acceptance_rate.source, 200),
            }
        )
        if p.acceptance_rate is not None
        else None,
        "review_cycle": clip(p.review_cycle, 160),
        "ai_policy": prune(
            {
                "summary": clip(p.ai_policy.summary, SHORT_CHARS),
                "disclosure_required": p.ai_policy.disclosure_required,
                "ai_text_allowed": p.ai_policy.ai_text_allowed,
                "url": p.ai_policy.url,
                "expires_at": iso(p.ai_policy.expires_at),
            }
        )
        if p.ai_policy is not None
        else None,
        "warnings": [prune({"code": w.code, "note": clip(w.note, 200)}) for w in p.warnings[:10]],
        "default_confidence": enum_value(p.default_confidence),
        "disclaimer": clip(p.disclaimer.en, SHORT_CHARS) if p.disclaimer is not None else None,
    }
    return prune(out)


def get_targets(ctx: ToolContext) -> dict[str, Any]:
    """The project's target venues / tiers (orange.toml [venues]) with their priority, the rating
    systems in use and the save threshold."""
    services = services_of(ctx)
    workspace = require(services, "workspace")
    section = workspace.config.venues
    registry = optional(services, "venues")
    targets: list[dict[str, Any]] = []
    for target in section.targets:
        row: dict[str, Any] = {"id": target.id, "priority": target.priority, "known": False}
        if registry is not None and registry.has(target.id):
            profile = registry.get(target.id)
            row.update(known=True, profile_id=profile.id, name=clip(profile.name.en, 160))
        targets.append(row)
    return {
        "targets": targets,
        "systems": list(section.systems),
        "save_threshold": section.save_threshold,
    }
