"""Venue assessment on demand and the fine assessment after selection (plan D11a option C, §5.2, §5.4).

Verification assesses a point against the configured ``[venues] targets`` (D11a: the coarse pass). Two more
ways get verdicts later, both through the ``assess`` job (``assess_pipeline`` in
:mod:`orange_core.explore.pipelines`):

* **On demand** (``orange point assess``, ``POST …/points:assess``, the web's "Assess venues"): any targets,
  for points that are already verified. :func:`assess_plan` says which points qualify,
  :func:`default_targets` which targets are assessed when none are named.
* **Fine assessment after selection** (D11a option C, §5.2 "选择时确认主目标"): selecting a point confirms its
  primary venue; when that venue has a profile of its own (``venue/…``; a tier primary target gets none: tiers
  are the coarse screen), a background ``assess`` job assesses the point against it with the whole judge panel
  (:func:`fine_assessment_plan` decides; the server's ``AutoAssessor`` starts it; ``[venues] assess_on_select``
  turns it off).
* **Re-assessment after recording evidence** (design §7): recording experiment evidence starts an
  ``assess`` job against the point's default targets (:func:`evidence_assessment_plan` decides;
  trigger ``evidence``; the same ``assess_on_select`` switch turns it off).

The job records verdicts only: it never changes a point's status, its save-rule outcome or its ``stale`` flag
(a re-check by verification does that).
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from orange_core.points.model import PointStatus, ResearchPoint
from orange_core.points.scoring import is_legacy
from orange_core.venues.save_rule import same_target

__all__ = [
    "ASSESSABLE_STATUSES",
    "FINE_JUDGES",
    "MAX_TARGETS",
    "AssessPlan",
    "EvidenceAssessment",
    "FineAssessment",
    "active_assess_covers",
    "assess_plan",
    "assess_skip_reason",
    "default_targets",
    "evidence_assessment_plan",
    "fine_assessment_plan",
    "resolve_profile_ref",
    "resolve_targets",
]

#: Statuses whose points can be assessed: verified (or verified and judged below the bar / inconclusive),
#: and the selected / in-progress / completed points that follow.
ASSESSABLE_STATUSES: frozenset[PointStatus] = frozenset(
    {
        PointStatus.VERIFIED,
        PointStatus.BELOW_BAR,
        PointStatus.INCONCLUSIVE,
        PointStatus.SELECTED,
        PointStatus.IN_PROGRESS,
        PointStatus.COMPLETED,
    }
)
#: At most this many explicit targets in one job.
MAX_TARGETS = 20
#: A verdict with at least this many judges counts as a fine (panel) assessment.
FINE_JUDGES = 3

_SKIP_BY_STATUS = {
    PointStatus.ARCHIVED: "archived",
    PointStatus.REJECTED: "rejected",
    PointStatus.QUEUED: "verifying",
    PointStatus.VERIFYING: "verifying",
    PointStatus.CANDIDATE: "not_verified",
    PointStatus.UNVERIFIED: "not_verified",
}


@dataclass(slots=True)
class AssessPlan:
    """Points an assessment covers (in the order given) and those it skips with the reason (``not_found``,
    ``archived``, ``rejected``, ``verifying``, ``not_verified``, ``not_scored``, ``legacy_scores``)."""

    point_ids: list[str] = field(default_factory=list)
    skipped: dict[str, str] = field(default_factory=dict)


def assess_skip_reason(point: ResearchPoint | None) -> str | None:
    """Why ``point`` cannot be assessed now (``None``: it can)."""
    if point is None:
        return "not_found"
    reason = _SKIP_BY_STATUS.get(point.status)
    if reason is not None:
        return reason
    if point.status not in ASSESSABLE_STATUSES:
        return "not_verified"
    if not point.scores:
        return "not_scored"
    if is_legacy(point):
        return "legacy_scores"  # scores of an older rubric: re-score first (plan §5.20)
    return None


def assess_plan(points: Iterable[ResearchPoint], ids: Sequence[str]) -> AssessPlan:
    """Which of ``ids`` an assessment covers (duplicates dropped); the others are in ``skipped``."""
    by_id = {p.id: p for p in points}
    plan = AssessPlan()
    for pid in dict.fromkeys(ids):
        reason = assess_skip_reason(by_id.get(pid))
        if reason is None:
            plan.point_ids.append(pid)
        else:
            plan.skipped[pid] = reason
    return plan


def resolve_profile_ref(registry: Any, text: str | None) -> str | None:
    """The canonical profile id a user-written venue names (``venue/neurips``, ``neurips``,
    ``tier/ccf-a-ai-ml-conf``), or ``None`` when no profile matches or the registry cannot be read. Never
    raises."""
    if not text or not str(text).strip():
        return None
    try:
        return str(registry.resolve_id(str(text).strip()))
    except Exception:  # VenueNotFound, a broken profile folder: no profile
        return None


def _dedupe(ids: Iterable[str | None]) -> list[str]:
    out: list[str] = []
    for tid in ids:
        if tid and not any(same_target(tid, kept) for kept in out):
            out.append(tid)
    return out


_PRIORITY_RANK = {"primary": 0, "secondary": 1, "fallback": 2}


def default_targets(point: ResearchPoint, config: Any, registry: Any) -> list[str]:
    """The targets an assessment uses when none are named: the point's primary venue (confirmed when it
    was selected), the venue the user gave with the point, then the configured ``[venues] targets`` by
    priority (primary, secondary, fallback, none). Each resolved to a profile id; unknown ones dropped."""
    ids: list[str | None] = [
        resolve_profile_ref(registry, point.primary_venue),
        resolve_profile_ref(registry, point.user_inputs.venue if point.user_inputs is not None else None),
    ]
    targets = list(getattr(getattr(config, "venues", None), "targets", []) or [])
    ordered = sorted(range(len(targets)), key=lambda i: (_PRIORITY_RANK.get(targets[i].priority or "", 3), i))
    ids += [resolve_profile_ref(registry, targets[i].id) for i in ordered]
    return _dedupe(ids)


def resolve_targets(registry: Any, targets: Sequence[str]) -> tuple[list[str], list[str]]:
    """``(resolved profile ids, unknown texts)`` for explicitly named targets (duplicates dropped)."""
    resolved: list[str | None] = []
    unknown: list[str] = []
    for text in targets:
        tid = resolve_profile_ref(registry, text)
        if tid is None:
            unknown.append(str(text))
        else:
            resolved.append(tid)
    return _dedupe(resolved), unknown


@dataclass(slots=True)
class FineAssessment:
    """What happens after a point is selected (D11a option C): ``planned`` → an ``assess`` job against
    ``target``; otherwise ``reason``: ``disabled`` (``[venues] assess_on_select = false``),
    ``no_primary_venue``, ``venue_not_found`` (the primary venue has no profile), ``tier_target`` (the primary
    target is a tier profile: tiers are the coarse screen of verification, the fine pass is for a specific
    venue; ``orange point assess`` still assesses a tier on demand), ``legacy_scores`` / ``not_scored`` (the
    point cannot be assessed now, :func:`assess_skip_reason`), ``up_to_date`` (a fine verdict — at least
    :data:`FINE_JUDGES` judges — for it exists with the profile's current version and the point is not
    stale), ``already_running``."""

    target: str | None = None
    planned: bool = False
    reason: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {"target": self.target, "planned": self.planned, "reason": self.reason}


def _job_field(job: Any, name: str) -> Any:
    return job.get(name) if isinstance(job, dict) else getattr(job, name, None)


def active_assess_covers(jobs: Iterable[Any], pid: str, target: str | None) -> str | None:
    """The id of an active ``assess`` job that covers ``pid`` (and ``target``, when given; a job without
    explicit targets covers every default target), else ``None``. ``jobs``: active jobs (views or dicts)."""
    for job in jobs:
        kind = str(getattr(_job_field(job, "kind"), "value", _job_field(job, "kind")) or "")
        if kind != "assess":
            continue
        params = _job_field(job, "params") or {}
        if pid not in (params.get("point_ids") or params.get("ids") or []):
            continue
        targets = params.get("targets")
        if target is None or not targets or any(same_target(target, str(t)) for t in targets):
            return str(_job_field(job, "id") or "")
    return None


def fine_assessment_plan(
    point: ResearchPoint, config: Any, registry: Any, active_jobs: Iterable[Any] = ()
) -> FineAssessment:
    """Whether selecting ``point`` starts a fine assessment, and against which profile (see
    :class:`FineAssessment` for the reasons)."""
    if not point.primary_venue:
        return FineAssessment(reason="no_primary_venue")
    target = resolve_profile_ref(registry, point.primary_venue)
    if not bool(getattr(getattr(config, "venues", None), "assess_on_select", True)):
        return FineAssessment(target=target, reason="disabled")
    if target is None:
        return FineAssessment(reason="venue_not_found")
    try:
        profile = registry.get(target)
    except Exception:
        return FineAssessment(reason="venue_not_found")
    if str(getattr(profile.kind, "value", profile.kind)) != "venue":
        return FineAssessment(target=target, reason="tier_target")
    skip = assess_skip_reason(point)
    if skip is not None:
        return FineAssessment(target=target, reason=skip)  # the job would skip it (e.g. legacy_scores)
    current_version = profile.profile_version
    existing = [v for v in point.venue_fit if same_target(v.target_id, target)]
    if (
        existing
        and existing[-1].profile_version == current_version
        and existing[-1].target_id not in point.outdated_verdicts
        and len(existing[-1].judges) >= FINE_JUDGES
        and not point.flags.stale
    ):
        return FineAssessment(target=target, reason="up_to_date")
    if active_assess_covers(active_jobs, point.id, target):
        return FineAssessment(target=target, reason="already_running")
    return FineAssessment(target=target, planned=True)


@dataclass(slots=True)
class EvidenceAssessment:
    """What happens after experiment evidence is recorded (design §7): ``planned`` → an ``assess``
    job against ``targets`` (the point's default targets); otherwise ``reason``: ``disabled``
    (``[venues] assess_on_select = false``), any :func:`assess_skip_reason` value, or ``no_targets``.
    Running jobs do not block it (they may have loaded the old evidence)."""

    targets: list[str] = field(default_factory=list)
    planned: bool = False
    reason: str | None = None

    def as_json(self) -> dict[str, Any]:
        return {"targets": list(self.targets), "planned": self.planned, "reason": self.reason}


def evidence_assessment_plan(point: ResearchPoint, config: Any, registry: Any) -> EvidenceAssessment:
    """Whether recording evidence for ``point`` starts a re-assessment, and against which targets
    (see :class:`EvidenceAssessment` for the reasons)."""
    targets = default_targets(point, config, registry)
    if not bool(getattr(getattr(config, "venues", None), "assess_on_select", True)):
        return EvidenceAssessment(targets=targets, reason="disabled")
    skip = assess_skip_reason(point)
    if skip is not None:
        return EvidenceAssessment(targets=targets, reason=skip)
    if not targets:
        return EvidenceAssessment(targets=targets, reason="no_targets")
    return EvidenceAssessment(targets=targets, planned=True)
