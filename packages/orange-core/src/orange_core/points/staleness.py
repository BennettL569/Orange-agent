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

__all__ = ["STALE_CONFIG_KEYS", "STALE_CONFIG_PREFIXES", "stale_reasons_for_config"]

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
