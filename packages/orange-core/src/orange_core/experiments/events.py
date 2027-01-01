"""Projection slice ``experiments`` (experiments + runs), ARCHITECTURE.md §4.

Event types owned here (``subject`` is the display id)::

    experiment.created  subject=E0001  data={display_id, slug, title, point_id, dir}
    run.imported        subject=R0003  data={display_id, experiment_id, point_id, dir, import_id,
                                             status, exit_code, started_at, ended_at, start_check?,
                                             backend: {id, kind, host}, provenance, missing_provenance,
                                             seeds, labels, metrics, cost?: {amount?, currency?, gpu_hours?},
                                             ledger_count, content_sha256, imported_at}
    run.marked          subject=R0003  data={mark: none|for_paper|void, previous, reason,
                                             experiment_id, point_id}

``experiment.created`` is a ``*.created`` event, so the foundation ``counters`` slice allocates
``E`` ids. ``run.imported`` is not; the slice tracks ``max_run_number`` and the service allocates
``R`` ids from it (like assumptions). A run that executes inside Orange will later get its own
``run.*`` events; imported runs never change except for their mark.

Reducers are tolerant (unknown runs, a second ``imported`` for the same id, unknown marks are
ignored) and replace published models instead of mutating them, so readers outside the lock always
see whole objects. ``void`` is final: a ``run.marked`` that would leave ``void`` is ignored (the
service refuses it before it is written).
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, get_args

from orange_core.clock import parse_ts
from orange_core.compute.record import RunCost, current_provenance
from orange_core.events import EntityRow, Event, register_slice
from orange_core.experiments.model import RUN_PREFIX, Experiment, RunMark, RunSummary, StartCheck
from orange_core.ids import DISPLAY_ID_RE

__all__ = [
    "EVENT_TYPES",
    "EXPERIMENT_CREATED",
    "RUN_IMPORTED",
    "RUN_MARKED",
    "SLICE_NAME",
    "ExperimentsState",
]

SLICE_NAME = "experiments"
EXPERIMENT_CREATED = "experiment.created"
RUN_IMPORTED = "run.imported"
RUN_MARKED = "run.marked"
EVENT_TYPES = (EXPERIMENT_CREATED, RUN_IMPORTED, RUN_MARKED)

_MAX_METRICS = 100


@dataclass
class ExperimentsState:
    """State of the ``experiments`` slice (read it through :class:`~orange_core.experiments.ExperimentService`)."""

    experiments: dict[str, Experiment] = field(default_factory=dict)
    runs: dict[str, RunSummary] = field(default_factory=dict)
    max_run_number: int = 0
    """Highest ``R`` number seen (``run.imported`` does not bump the foundation counters)."""


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _ts(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return parse_ts(value)
    except (ValueError, TypeError):
        return None


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _cost(value: Any) -> RunCost | None:
    """The run's cost, or ``None``: a missing key, a non-dict or invalid values never drop the run."""
    if not isinstance(value, dict) or not value:
        return None
    try:
        return RunCost.model_validate(value)
    except ValueError:
        return None


def _metrics(value: Any) -> dict[str, float]:
    out: dict[str, float] = {}
    if isinstance(value, dict):
        for k, v in list(value.items())[:_MAX_METRICS]:
            if isinstance(k, str) and isinstance(v, (int, float)) and not isinstance(v, bool):
                out[k] = float(v)
    return out


def _on_experiment_created(state: ExperimentsState, event: Event) -> None:
    data = event.data
    eid = _str(data.get("display_id")) or _str(event.subject)
    if not eid or eid in state.experiments:
        return
    state.experiments[eid] = Experiment(
        id=eid,
        slug=_str(data.get("slug")) or "",
        title=_str(data.get("title")) or "",
        point_id=_str(data.get("point_id")),
        dir=_str(data.get("dir")) or f"experiments/{eid}",
        created_at=event.ts,
        updated_seq=event.seq,
    )


def _on_run_imported(state: ExperimentsState, event: Event) -> None:
    data = event.data
    rid = _str(data.get("display_id")) or _str(event.subject)
    if not rid or rid in state.runs:
        return
    m = DISPLAY_ID_RE.match(rid)
    if m is not None and m.group("prefix") == RUN_PREFIX:
        state.max_run_number = max(state.max_run_number, int(m.group("number")))
    eid = _str(data.get("experiment_id")) or ""
    backend = data.get("backend") if isinstance(data.get("backend"), dict) else {}
    missing = data.get("missing_provenance")
    seeds = data.get("seeds") if isinstance(data.get("seeds"), dict) else {}
    labels = data.get("labels") if isinstance(data.get("labels"), dict) else {}
    status, kept = current_provenance(
        "complete" if data.get("provenance") == "complete" else "partial",
        tuple(x for x in missing if isinstance(x, str)) if isinstance(missing, list) else (),
    )
    try:
        run = RunSummary(
            id=rid,
            experiment_id=eid,
            point_id=_str(data.get("point_id")),
            dir=_str(data.get("dir")) or "",
            origin="import",
            import_id=_str(data.get("import_id")),
            status=_str(data.get("status")) or "unknown",
            exit_code=_int(data.get("exit_code")),
            started_at=_ts(data.get("started_at")),
            ended_at=_ts(data.get("ended_at")),
            start_check=check if (check := data.get("start_check")) in get_args(StartCheck) else None,
            backend_id=_str(backend.get("id")),
            backend_host=_str(backend.get("host")),
            provenance=status,
            missing_provenance=tuple(kept),
            seeds={k: v for k, v in seeds.items() if isinstance(k, str) and _int(v) is not None},
            labels={k: v for k, v in labels.items() if isinstance(k, str) and isinstance(v, str)},
            metrics=_metrics(data.get("metrics")),
            cost=_cost(data.get("cost")),
            ledger_count=_int(data.get("ledger_count")) or 0,
            content_sha256=_str(data.get("content_sha256")),
            imported_at=_ts(data.get("imported_at")) or event.ts,
            imported_seq=event.seq,
            updated_seq=event.seq,
        )
    except ValueError:
        return
    state.runs[rid] = run
    exp = state.experiments.get(eid)
    if exp is not None and rid not in exp.run_ids:
        state.experiments[eid] = exp.model_copy(
            update={"run_ids": (*exp.run_ids, rid), "revision": exp.revision + 1, "updated_seq": event.seq}
        )


def _on_run_marked(state: ExperimentsState, event: Event) -> None:
    rid = _str(event.subject)
    run = state.runs.get(rid or "")
    if run is None:
        return
    try:
        mark = RunMark(event.data.get("mark"))
    except ValueError:
        return
    if run.mark is RunMark.VOID and mark is not RunMark.VOID:
        return  # void is final
    reason = event.data.get("reason")
    state.runs[run.id] = run.model_copy(
        update={
            "mark": mark,
            "mark_reason": reason if isinstance(reason, str) and reason else None,
            "marked_at": event.ts,
            "revision": run.revision + 1,
            "updated_seq": event.seq,
        }
    )


def _rows(state: ExperimentsState) -> Iterator[EntityRow]:
    for exp in tuple(state.experiments.values()):
        yield EntityRow(
            kind="experiment",
            id=exp.id,
            status="active",
            revision=exp.revision,
            data={"title": exp.title, "slug": exp.slug, "point_id": exp.point_id, "runs": len(exp.run_ids)},
            updated_seq=exp.updated_seq,
        )
    for run in tuple(state.runs.values()):
        yield EntityRow(
            kind="run",
            id=run.id,
            status=run.status,
            revision=run.revision,
            data={
                "experiment_id": run.experiment_id,
                "point_id": run.point_id,
                "mark": run.mark.value,
                "provenance": run.provenance,
                "origin": run.origin,
            },
            updated_seq=run.updated_seq,
        )


register_slice(
    SLICE_NAME,
    initial=ExperimentsState,
    reducers={
        EXPERIMENT_CREATED: _on_experiment_created,
        RUN_IMPORTED: _on_run_imported,
        RUN_MARKED: _on_run_marked,
    },
    entity_rows=_rows,
)

from orange_core.experiments.event_payloads import register_payloads as _register_payloads  # noqa: E402

_register_payloads()
