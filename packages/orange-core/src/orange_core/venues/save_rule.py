"""The "keep this research point?" rule (plan §1.2 R3, §5.4 item 4).

* The user selects targets (``[[venues.targets]]`` in ``orange.toml``), each with a priority
  ``primary`` / ``secondary`` / ``fallback``.
* A point is **saved** if it reaches the threshold (``borderline`` by default, or ``meets``) on **any**
  selected target. There is no global minimum tier: evaluation systems are independent.
* The card lists which targets were met and which were not.
* Without priorities all targets are equal and the **first** selected target is the primary one (it
  drives list sorting). With priorities, the first ``primary`` target wins, then ``secondary``, then
  ``fallback``.
* Only tiers of the same evaluation system are compared (:func:`highest_met_tiers`).

Target ids are matched leniently: ``neurips`` matches a verdict for ``venue/neurips`` (``orange.toml``
targets are often written without the ``venue/`` / ``tier/`` prefix).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, Literal

from pydantic import BaseModel, Field

from orange_core.shared_types import VERDICT_ORDER, Priority, VenueVerdict, VerdictLevel
from orange_core.venues.systems import best_tier, is_known_system

__all__ = [
    "SaveDecision",
    "SaveThreshold",
    "TargetSpec",
    "highest_met_tiers",
    "normalize_targets",
    "same_target",
    "save_decision",
]

SaveThreshold = Literal["borderline", "meets"]

_PRIORITY_ORDER = {Priority.PRIMARY: 0, Priority.SECONDARY: 1, Priority.FALLBACK: 2}


class TargetSpec(BaseModel):
    """A selected target. ``priority`` ``None`` means "not set"."""

    id: str
    priority: Priority | None = None


class SaveDecision(BaseModel):
    """Outcome of :func:`save_decision`."""

    saved: bool
    threshold: SaveThreshold = "borderline"
    met_targets: list[str] = Field(default_factory=list)
    unmet_targets: list[str] = Field(default_factory=list)  # assessed but below the threshold
    unassessed_targets: list[str] = Field(default_factory=list)  # selected, no verdict yet
    primary_target: str | None = None
    levels: dict[str, VerdictLevel] = Field(default_factory=dict)  # target id → level used


def _strip(target_id: str) -> str:
    head, sep, tail = target_id.partition("/")
    return tail if sep and head in ("venue", "tier") else target_id


def same_target(a: str, b: str) -> bool:
    """True when two target ids refer to the same profile (``neurips`` ≡ ``venue/neurips``;
    case-insensitive, since profile ids are lower-case)."""
    a, b = a.strip().casefold(), b.strip().casefold()
    if a == b:
        return True
    if "/" in a and "/" in b:
        return False
    return _strip(a) == _strip(b)


def normalize_targets(targets: Iterable[Any]) -> list[TargetSpec]:
    """Accept ``TargetSpec`` / ``VenueTarget`` / dicts ``{id, priority}`` / bare id strings."""
    out: list[TargetSpec] = []
    for item in targets:
        if isinstance(item, TargetSpec):
            out.append(item)
        elif isinstance(item, str):
            out.append(TargetSpec(id=item))
        elif isinstance(item, Mapping):
            out.append(TargetSpec(id=str(item["id"]), priority=item.get("priority")))
        else:
            out.append(TargetSpec(id=str(item.id), priority=getattr(item, "priority", None)))
    return out


def _primary(targets: Sequence[TargetSpec]) -> str | None:
    if not targets:
        return None
    ranked = [t for t in targets if t.priority is not None]
    if not ranked:
        return targets[0].id
    return min(enumerate(ranked), key=lambda it: (_PRIORITY_ORDER[it[1].priority], it[0]))[1].id  # type: ignore[index]


def save_decision(
    verdicts: Iterable[VenueVerdict],
    targets: Iterable[Any],
    threshold: SaveThreshold = "borderline",
) -> SaveDecision:
    """Apply the save rule to a point's verdicts over the selected ``targets``.

    Verdicts for targets that are not selected are ignored. When several verdicts exist for one
    target the last one wins. Targets that name the same profile (``neurips`` and ``venue/neurips``)
    count once: the first one and its priority are kept. With no targets selected at all, the targets
    of the given verdicts are used (in order) so an unconfigured project still keeps good points.
    """
    if threshold not in ("borderline", "meets"):
        raise ValueError(f"threshold must be 'borderline' or 'meets', got {threshold!r}")
    minimum = VERDICT_ORDER[VerdictLevel(threshold)]
    verdict_list = list(verdicts)
    specs: list[TargetSpec] = []
    for spec in normalize_targets(targets):
        if not any(same_target(spec.id, kept.id) for kept in specs):
            specs.append(spec)
    if not specs:
        seen: list[str] = []
        for v in verdict_list:
            if not any(same_target(v.target_id, s) for s in seen):
                seen.append(v.target_id)
        specs = [TargetSpec(id=s) for s in seen]

    met: list[str] = []
    unmet: list[str] = []
    unassessed: list[str] = []
    levels: dict[str, VerdictLevel] = {}
    for spec in specs:
        matching = [v for v in verdict_list if same_target(v.target_id, spec.id)]
        if not matching:
            unassessed.append(spec.id)
            continue
        level = matching[-1].level
        levels[spec.id] = level
        (met if VERDICT_ORDER[level] >= minimum else unmet).append(spec.id)
    return SaveDecision(
        saved=bool(met),
        threshold=threshold,
        met_targets=met,
        unmet_targets=unmet,
        unassessed_targets=unassessed,
        primary_target=_primary(specs),
        levels=levels,
    )


def highest_met_tiers(met_profiles: Iterable[Any]) -> dict[str, str]:
    """Highest tier reached **per evaluation system** (e.g. ``{"ccf": "A", "jcr": "Q2"}``) from the
    profiles of the met targets. Tiers are never compared across systems; unknown systems are skipped."""
    by_system: dict[str, list[str]] = {}
    for profile in met_profiles:
        for system_id, rank in getattr(profile, "systems", {}).items():
            if is_known_system(system_id):
                by_system.setdefault(system_id, []).append(rank.tier)
    out: dict[str, str] = {}
    for system_id, tiers in by_system.items():
        best = best_tier(system_id, tiers)
        if best is not None:
            out[system_id] = best
    return out
