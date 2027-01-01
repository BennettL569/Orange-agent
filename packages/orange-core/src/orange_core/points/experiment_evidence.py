"""Selecting runs and values for a point's experiment evidence (design §2).

:func:`collect_evidence` reads imported runs and ledger entries through
:class:`~orange_core.experiments.ExperimentService` (lazy import: avoids an import cycle), refuses
or excludes runs, and calls the pure rule (:func:`~orange_core.points.evidence.assess_arms`).
Read-only: it writes nothing, so it also works in a read-only workspace.

Refused (nothing is computed, all bad runs reported at once): ``not_found``, ``other_point``,
``no_point``, ``void``, ``two_arms``, ``same_files``, ``unit_mismatch``; an unknown metric or an
ambiguous split raises its own error. Excluded (listed with a reason, the computation goes on):
``not_succeeded``, ``metric_missing``, ``not_finite``, ``duplicate_files``.
"""

from __future__ import annotations

import math
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from orange_core.points.evidence import EVIDENCE_RULE_VERSION, Observation, assess_arms, fraction_and_percent
from orange_core.points.model import EvidenceArm, EvidenceRun, EvidenceValue, ExperimentEvidence
from orange_core.points.service import (
    EvidenceMetricUnknown,
    EvidenceRunsRefused,
    EvidenceSplitAmbiguous,
)
from orange_core.shared_types import RigorItem

if TYPE_CHECKING:  # pragma: no cover
    from orange_core.experiments.model import LedgerEntry, RunSummary
    from orange_core.points.model import ResearchPoint
    from orange_core.workspace import Workspace

__all__ = ["EvidenceRequest", "collect_evidence", "run_observations"]

#: At most this many runs per arm in one request.
MAX_RUNS_PER_ARM = 200
_MAX_NOTE = 500
_MAX_AVAILABLE = 50
_ARMS = ("method", "baseline", "ablation")


class EvidenceRequest(BaseModel):
    """What the user names for one evidence recording (the REST body adds ``revision`` / ``dry_run``).

    ``rigor`` is the user's statement about the experiment (``None`` = not answered); Orange did not
    run the experiment and cannot check it. A locked experiment plan answers two items itself, from dates; the
    statement counts for them where it cannot tell. Unknown rigor items are a validation error.
    """

    model_config = ConfigDict(extra="forbid")

    metric: str
    split: str | None = None
    better: Literal["higher", "lower"]
    method: list[str] = Field(min_length=1, max_length=MAX_RUNS_PER_ARM)
    baseline: list[str] = Field(min_length=1, max_length=MAX_RUNS_PER_ARM)
    ablation: list[str] = Field(default_factory=list, max_length=MAX_RUNS_PER_ARM)
    rigor: dict[RigorItem, bool | None] = Field(default_factory=dict)
    rigor_notes: dict[RigorItem, str] = Field(default_factory=dict)

    @field_validator("rigor_notes")
    @classmethod
    def _note_length(cls, value: dict[RigorItem, str]) -> dict[RigorItem, str]:
        for item, note in value.items():
            if len(note) > _MAX_NOTE:
                raise ValueError(f"the note for {item.value} is longer than {_MAX_NOTE} characters")
        return value


def _split_key(value: str | None) -> str:
    return value or ""


def _renamed(entries: list[LedgerEntry], metric: str, split: str | None) -> dict[str, str | None]:
    """Name and data split of the value in a run that has another one than ``metric`` and ``split``."""
    own = (metric, _split_key(split))
    other = next((entry for entry in entries if (entry.name, _split_key(entry.split)) != own), None)
    return {"metric": other.name, "split": other.split or None} if other is not None else {}


def run_observations(
    run: RunSummary, entries: list[LedgerEntry]
) -> list[tuple[LedgerEntry, int | None]] | None:
    """The values one run contributes for the chosen metric and split, each with its seed; ``None`` when
    nobody can tell which seed the final value stands for (``seeds_ambiguous``).

    The ledger holds one entry per seed (the ``metrics.json`` value, else the last logged one). Values of
    different seeds are all kept, never relabelled. A final value without a seed belongs to the only
    logged seed, or summarizes several (then the logged values count). ``run.json`` naming one seed while
    the log names others is a contradiction. Unknown-seed values count only when no seed is known."""
    seeds = set(run.seeds.values())
    fallback = next(iter(seeds)) if len(seeds) == 1 else None
    final: list[tuple[LedgerEntry, int | None]] = []
    logged: list[tuple[LedgerEntry, int | None]] = []
    for entry in entries:
        group = final if Path(entry.source.file).name == "metrics.json" else logged
        group.append((entry, entry.seed if entry.seed is not None else fallback))

    known_logged = [(e, s) for e, s in logged if s is not None]
    logged_seeds = {s for _, s in known_logged}
    known_final = [(e, s) for e, s in final if s is not None]
    if known_final:
        final_seeds = {s for _, s in known_final}
        if fallback is not None and final_seeds == {fallback} and logged_seeds - final_seeds:
            return None
        return known_final + [(e, s) for e, s in known_logged if s not in final_seeds]
    if final and len(logged_seeds) == 1:
        return [(final[0][0], next(iter(logged_seeds)))]
    return known_logged or final or logged


def collect_evidence(ws: Workspace, point: ResearchPoint, request: EvidenceRequest) -> ExperimentEvidence:
    """The evidence of ``point`` from the named runs (design §2); raises before computing anything
    when a run must be refused. Writes nothing. With a locked experiment plan, it answers two of the rigor items
    (:meth:`orange_core.plans.rules.PlanCheck.evidence`)."""
    from orange_core.experiments.errors import RunNotFound
    from orange_core.experiments.service import ExperimentService, normalize_display_id
    from orange_core.plans.service import PlanService

    svc = ExperimentService(ws)
    ledger = svc.ledger()
    check = PlanService(ws).check(point, ledger)
    arms: dict[str, list[str]] = {}
    membership: dict[str, set[str]] = {}
    for arm in _ARMS:
        ids: list[str] = []
        for raw in getattr(request, arm):
            key = normalize_display_id(raw, "R") or raw
            if key not in ids:
                ids.append(key)
            membership.setdefault(key, set()).add(arm)
        arms[arm] = ids
    unique = list(dict.fromkeys(key for ids in arms.values() for key in ids))

    experiments = {e.id: e for e in svc.list_experiments()}
    resolved: dict[str, RunSummary | None] = {}
    for key in unique:
        run = None
        rid = normalize_display_id(key, "R")
        if rid is not None:
            try:
                run = svc.get_run(rid)
            except RunNotFound:
                run = None
        resolved[key] = run

    refused: dict[str, str] = {}
    for key in unique:
        run = resolved[key]
        if run is None:
            refused[key] = "not_found"
            continue
        experiment = experiments.get(run.experiment_id)
        owner = run.point_id or (experiment.point_id if experiment is not None else None)
        if owner is not None and owner != point.id:
            refused[key] = "other_point"
        elif owner is None:
            refused[key] = "no_point"
        elif not run.citable:
            refused[key] = "void"
        elif len(membership[key]) > 1:
            refused[key] = "two_arms"

    by_sha: dict[str, list[str]] = {}
    for key in unique:
        run = resolved[key]
        if run is not None and run.content_sha256:
            by_sha.setdefault(run.content_sha256, []).append(key)
    for keys in by_sha.values():
        if len({arm for key in keys for arm in membership[key]}) > 1:
            for key in keys:
                refused.setdefault(key, "same_files")

    # Refused runs take precedence over the metric / split errors, and the metric / split are
    # resolved over the non-refused runs only (design §2: report all refused runs, compute nothing).
    ok_keys = [key for key in unique if key not in refused]
    entries_by_run: dict[str, list[LedgerEntry]] = {key: [] for key in ok_keys}
    for entry in ledger:
        if entry.run_id in entries_by_run:
            entries_by_run[entry.run_id].append(entry)
    metric_entries = {
        key: [e for e in entries if e.name == request.metric] for key, entries in entries_by_run.items()
    }
    all_metric = [e for entries in metric_entries.values() for e in entries]
    available = sorted({e.name for entries in entries_by_run.values() for e in entries})[:_MAX_AVAILABLE]
    split: str | None = None
    selected: dict[str, list[LedgerEntry]] = {}
    metric_error: EvidenceMetricUnknown | EvidenceSplitAmbiguous | None = None
    if not all_metric:
        metric_error = EvidenceMetricUnknown(
            f"none of the named runs has the metric {request.metric!r}",
            details={"metric": request.metric, "available": available},
        )
    else:
        if request.split is None:
            splits = sorted({_split_key(e.split) for e in all_metric})
            if len(splits) > 1:
                metric_error = EvidenceSplitAmbiguous(
                    f"the metric {request.metric!r} has values for several splits; choose one",
                    details={"metric": request.metric, "splits": splits},
                )
            else:
                split = splits[0] or None
        else:
            split = request.split or None
        if metric_error is None:
            selected = {
                key: [e for e in entries if _split_key(e.split) == _split_key(split)]
                for key, entries in metric_entries.items()
            }
            if not any(selected.values()):
                metric_error = EvidenceMetricUnknown(
                    f"none of the named runs has the metric {request.metric!r} for this split",
                    details={"metric": request.metric, "available": available},
                )
            elif check is not None:  # a run may have the same planned metric under another name or split
                selected = {k: v or check.reading(k, request.metric, split) for k, v in selected.items()}
    if metric_error is not None and not refused:
        raise metric_error
    if metric_error is None:
        # The split is resolved: unit_mismatch is reported together with the other refusals.
        run_units: dict[str, set[str]] = {}
        unit_counts: dict[str, int] = {}
        for arm in ("method", "baseline"):
            for key in arms[arm]:
                if key in refused or resolved[key] is None:
                    continue
                units = {e.unit for e in selected[key] if e.unit is not None}
                run_units[key] = units
                for unit in units:
                    unit_counts[unit] = unit_counts.get(unit, 0) + 1
        if len(unit_counts) > 1:
            top = max(unit_counts.values())
            minority = {unit for unit, count in unit_counts.items() if count < top} or set(unit_counts)
            for key, units in run_units.items():
                if units & minority:
                    refused.setdefault(key, "unit_mismatch")

    if refused:
        raise EvidenceRunsRefused(
            f"some runs cannot be used as evidence for research point {point.id}",
            details={
                "point_id": point.id,
                "runs": [{"run": key, "reason": reason} for key, reason in refused.items()],
            },
        )
    named_runs: dict[str, RunSummary] = {key: run for key, run in resolved.items() if run is not None}

    used: dict[str, bool] = {}
    reasons: dict[str, str | None] = {}
    resolved_values: dict[str, list[tuple[LedgerEntry, int | None]]] = {}
    for arm in _ARMS:
        seen_sha: dict[str, str] = {}
        for key in sorted(arms[arm]):
            run = named_runs[key]
            entries = selected[key]
            reason: str | None = None
            if run.status != "succeeded":
                reason = "not_succeeded"
            elif not entries:
                reason = "metric_missing"
            elif any(not math.isfinite(e.value) for e in entries):
                reason = "not_finite"
            elif run.content_sha256 and run.content_sha256 in seen_sha:
                reason = "duplicate_files"
            elif (found := run_observations(run, entries)) is None:
                reason = "seeds_ambiguous"
            else:
                resolved_values[key] = found
            if run.content_sha256:
                seen_sha.setdefault(run.content_sha256, key)
            used[key] = reason is None
            reasons[key] = reason

    observations: dict[str, list[Observation]] = {"method": [], "baseline": []}
    values: list[EvidenceValue] = []
    compared_units: set[str] = set()
    missing_unit = False
    for arm in ("method", "baseline"):
        for key in sorted(arms[arm]):
            if not used[key]:
                continue
            for entry, seed in resolved_values[key]:
                if entry.unit is None:
                    missing_unit = True
                else:
                    compared_units.add(entry.unit)
                observations[arm].append(Observation(run_id=key, entry_id=entry.id, seed=seed, value=entry.value))
                values.append(EvidenceValue(run_id=key, entry_id=entry.id, seed=seed, value=entry.value))
    ablation_used = sum(1 for key in arms["ablation"] if used[key])
    result = assess_arms(
        observations["method"], observations["baseline"], better=request.better, ablation_runs=ablation_used
    )

    notes = list(result.notes)
    if len({named_runs[key].experiment_id for key in unique if used[key]}) > 1:
        notes.append("mixed_experiments")
    if missing_unit and compared_units:
        notes.append("unit_missing")
    if missing_unit and fraction_and_percent(result.method.mean, result.baseline.mean):
        notes.append("fraction_and_percent")
    runs = [
        EvidenceRun(
            run_id=key,
            experiment_id=named_runs[key].experiment_id,
            arm=arm,
            used=used[key],
            reason=reasons[key],
            **_renamed(selected[key], request.metric, split),
        )
        for arm in _ARMS
        for key in sorted(arms[arm])
    ]
    if any(run.used and run.metric and run.split != split for run in runs):
        notes.append("other_split")
    evidence = ExperimentEvidence(
        metric=request.metric,
        split=split,
        unit=next(iter(compared_units), None),
        better=request.better,
        runs=runs,
        values=values,
        method=EvidenceArm(
            seeds=result.method.seeds, n=result.method.n, mean=result.method.mean, std=result.method.std
        ),
        baseline=EvidenceArm(
            seeds=result.baseline.seeds, n=result.baseline.n, mean=result.baseline.mean, std=result.baseline.std
        ),
        difference=result.difference,
        paired=result.paired,
        stable=result.stable,
        p_value=result.p_value,
        seeds=result.seeds,
        e_score=result.e_score,
        reason=result.reason,
        notes=notes,
        rule_version=EVIDENCE_RULE_VERSION,
        rigor={item: request.rigor.get(item) for item in RigorItem},
        rigor_notes=dict(request.rigor_notes),
    )
    return evidence if check is None else check.evidence(evidence)
