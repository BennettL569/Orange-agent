"""Which project-setting changes invalidate verification results (plan §5.1 file-authority table:
"orange.toml — after a change the affected research points are marked stale"; §5.2 flag ``stale``).

Pure functions over two :class:`~orange_core.config.ProjectConfig` objects; the service
(:meth:`~orange_core.points.service.PointService.mark_stale_for_config`) turns the reasons into
``point.flagged`` events. The reasons are stable codes rendered as ``points.stale_reason.<code>``:

* ``targets_changed`` — the *set* of target ids in ``[venues] targets`` changed (a target was added or
  removed): verdicts and the save rule were judged against other targets. A priority-only change
  keeps every verdict valid; it only changes which target the list is sorted by, and the card
  conclusions are refreshed for that.
* ``config_changed`` — a setting that feeds the verification itself changed: ``venues.save_threshold``
  (the save rule), ``venues.systems`` (the evaluation systems behind tier profiles), ``mve.*`` and
  ``budget.per_point_verify`` (the minimal-experiment limits and the per-point budget the judges score
  feasibility and verifiability against).

Every other key (models and routing, exploration, locale, literature, privacy, git, budget limits of
the project or of a window, …) does not invalidate a verification that was made: it only changes how
the *next* work is done.

Only points with a verification at stake are flagged (status other than ``candidate``,
``unverified``, ``queued``; archived points are left alone, as for a direction change).
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from orange_core.config import changed_keys

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.config import ProjectConfig
    from orange_core.shared_types import VenueVerdict
    from orange_core.venues.loader import VenueRegistry

__all__ = ["STALE_CONFIG_KEYS", "STALE_CONFIG_PREFIXES", "profile_outdated", "stale_reasons_for_config"]

#: Exact dotted keys of ``orange.toml`` whose change flags points ``config_changed``.
STALE_CONFIG_KEYS: frozenset[str] = frozenset(
    {"venues.save_threshold", "venues.systems", "budget.per_point_verify"}
)
#: Sections (dotted prefixes) whose change flags points ``config_changed``.
STALE_CONFIG_PREFIXES: tuple[str, ...] = ("mve.",)


def _target_ids(config: ProjectConfig) -> set[str]:
    return {str(t.id) for t in config.venues.targets}


def stale_reasons_for_config(old: ProjectConfig, new: ProjectConfig) -> list[str]:
    """Stale reasons (``targets_changed``, ``config_changed``, in that order) of the change from
    ``old`` to ``new``; empty when nothing that a verification depends on changed."""
    reasons: list[str] = []
    if _target_ids(old) != _target_ids(new):
        reasons.append("targets_changed")
    keys = changed_keys(old, new)
    if any(k in STALE_CONFIG_KEYS or k.startswith(STALE_CONFIG_PREFIXES) for k in keys):
        reasons.append("config_changed")
    return reasons


def profile_outdated(verdict: VenueVerdict, registry: VenueRegistry) -> bool:
    """Whether ``verdict`` was made against something else than the profile its target resolves to now.
    Only own profiles count: a new Orange release does not outdate the verdicts of built-in ones.

    * no profile any more: ``False`` (the verdict stays readable);
    * a lower layer applies than the verdict's and a file of the verdict's layer is unreadable: ``False``
      (the broken file may be the one; judged again when it is readable or gone);
    * an own profile gone (built-in applies) or a built-in one replaced: ``True``;
    * both own: the content differs, wherever the file is (verdicts without a layer, made before this
      was kept, compare by version)."""
    from orange_core.venues.errors import VenueNotFound
    from orange_core.venues.loader import LAYERS, OWN_LAYERS
    from orange_core.venues.own import profile_digest

    registry.load()
    try:
        entry = registry.entry(verdict.target_id)
    except VenueNotFound:
        return False
    made, now = verdict.profile_layer, entry.layer
    if made not in OWN_LAYERS and now not in OWN_LAYERS:
        return False
    if (
        made is not None
        and LAYERS.index(now) < LAYERS.index(made)
        and any(b.layer == made for b in registry.broken)
    ):
        return False
    if now == "builtin":
        return made in OWN_LAYERS
    if made == "builtin":
        return True
    if made is None:
        return verdict.profile_version != entry.profile.profile_version
    return verdict.profile_digest != profile_digest(entry.profile)
