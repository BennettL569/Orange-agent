"""ExperimentService — experiments, imported runs, marks and the ledger of one workspace (plan §5.10).

Until Orange can run experiments itself (see ``docs/dev/COMPUTE.md``), results computed elsewhere
— typically on the user's own GPU server — come in through :meth:`ExperimentService.import_run`::

    svc = ExperimentService(ws)
    outcome = svc.import_run(Path("~/Downloads/run-42").expanduser(), title="LoRA rank sweep",
                             point_id="P0007", actor=Actor.user("cli"))
    outcome.run.id            # "R0001"
    outcome.run.provenance    # "partial" when run.json lacks provenance fields

What an import does, in order:

1. validate the folder and list its files (:func:`~orange_core.experiments.importer.scan_source`:
   no links leaving the folder, size limits, destination names) — outside the workspace lock;
2. copy the files into a staging folder in ``.orange-cache/`` (hashing while copying; the source
   ``run.json`` becomes ``run.source.json``) and parse ``run.json`` and the metrics — still outside
   the lock;
3. inside one ``Workspace.transaction``: refuse a duplicate (the same files — same
   :func:`~orange_core.experiments.importer.content_fingerprint` — already imported as a run that is
   not void: :class:`~orange_core.experiments.errors.RunAlreadyImported`, unless ``allow_duplicate``), allocate ``E``/``R`` ids, move
   the staging folder to ``experiments/E<NNNN>-<slug>/runs/R<NNNN>/``, write the authoritative
   ``run.json``, append the metric values to ``results/ledger.jsonl`` and commit
   ``experiment.created`` (new experiment), ``run.imported`` and (``mark``) ``run.marked``.

A failure before the commit removes what was copied; a full disk raises
:class:`~orange_core.experiments.errors.RunImportStorageFailed`. Ledger lines written by an import whose events were never committed
carry an ``import_id`` no run has, and are ignored.

Ledger values take their ``seed`` from the metric line; a value without one gets the run's seed when
``run.json`` names exactly one seed value.

Marks: ``for_paper`` / ``none`` / ``void``. ``void`` is final and a void run can never be cited
(:meth:`assert_citable`); its ledger values are left out of ``ledger(citable_only=True)``.
"""

from __future__ import annotations

import errno
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from orange_core.clock import utcnow
from orange_core.compute.record import BackendRef, RunRecord, current_provenance
from orange_core.datasets.manifest import compare_recorded, manifest_sha256
from orange_core.errors import ConflictError, ReadOnlyWorkspace
from orange_core.events import Actor, NewEvent
from orange_core.experiments import events as xevents
from orange_core.experiments.curves import read_curves
from orange_core.experiments.errors import (
    ExperimentNotFound,
    ExperimentPointMismatch,
    ExperimentPointNotFound,
    InvalidRunMark,
    LedgerUnreadable,
    RunAlreadyImported,
    RunNotCitable,
    RunNotFound,
    RunVoidFinal,
    RunVoidReasonRequired,
)
from orange_core.experiments.importer import (
    SOURCE_RUN_JSON,
    ImportLimits,
    MetricValue,
    build_record,
    content_fingerprint,
    copy_files,
    env_lock_fields,
    file_entries,
    metrics_summary,
    parse_metrics,
    parse_source_record,
    parse_time,
    scan_source,
    single_seed,
    storage_error,
)
from orange_core.experiments.ledger import append_entries, read_ledger
from orange_core.experiments.model import (
    EARLIEST_START,
    EXPERIMENT_PREFIX,
    RUN_PREFIX,
    Experiment,
    LedgerEntry,
    LedgerSource,
    RunMark,
    RunSummary,
    check_start,
)
from orange_core.ids import DISPLAY_ID_RE, format_display_id, new_id, new_ulid
from orange_core.workspace import ARTIFACTS_GITIGNORE_LINE, ensure_gitignore_line

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = ["ExperimentService", "ImportOutcome", "normalize_display_id"]

log = logging.getLogger(__name__)

_CJK_RE = re.compile(r"[　-鿿가-힯豈-﫿]")
_SLUG_MAX = 40
_TITLE_MAX = 300
_REASON_MAX = 2_000


def normalize_display_id(value: str | None, prefix: str) -> str | None:
    """``"r3"`` / ``"R3"`` / ``"R0003"`` → ``"R0003"``; ``None`` for anything else."""
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    m = re.match(rf"^{prefix}(\d+)$", text)
    if m is None or int(m.group(1)) < 1:
        return None
    return format_display_id(prefix, int(m.group(1)))


def _filter_id(value: str | None, prefix: str) -> str | None:
    """A filter id normalised like :meth:`ExperimentService.list_runs` refuses it: not an id → the
    matching error (``experiment.not_found`` / ``experiment.point_not_found`` / ``run.not_found``)."""
    if not value:
        return None
    key = normalize_display_id(value, prefix)
    if key is not None:
        return key
    if prefix == EXPERIMENT_PREFIX:
        raise ExperimentNotFound(f"{value!r} is not an experiment id", details={"experiment": value})
    if prefix == "P":
        raise ExperimentPointNotFound(f"{value!r} is not a research point id", details={"point": value})
    raise RunNotFound(f"{value!r} is not a run id", details={"run": value})


def _slug(title: str) -> str:
    if _CJK_RE.search(title):
        return ""
    ascii_text = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode("ascii")
    slug = ""
    for word in re.findall(r"[a-z0-9]+", ascii_text.lower()):
        candidate = f"{slug}-{word}" if slug else word
        if len(candidate) > _SLUG_MAX:
            slug = slug or word[:_SLUG_MAX]
            break
        slug = candidate
    return slug.strip("-")


@dataclass
class ImportOutcome:
    run: RunSummary
    experiment: Experiment
    experiment_created: bool
    ledger_entries: int
    warnings: list[str] = field(default_factory=list)

    def as_json(self) -> dict[str, Any]:
        return {
            "run": self.run.as_json(),
            "experiment": self.experiment.model_dump(mode="json"),
            "experiment_created": self.experiment_created,
            "ledger_entries": self.ledger_entries,
            "warnings": self.warnings,
        }


class ExperimentService:
    """Experiments and runs of one workspace. Reads take no lock; writes run in a transaction."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws

    # --- reads ---------------------------------------------------------------------------------
    def _state(self) -> xevents.ExperimentsState:
        return self.ws.state.experiments

    @property
    def ledger_path(self) -> Path:
        return self.ws.paths.results / "ledger.jsonl"

    def list_experiments(self) -> list[Experiment]:
        return sorted(tuple(self._state().experiments.values()), key=lambda e: e.id)

    def get_experiment(self, experiment_id: str) -> Experiment:
        key = normalize_display_id(experiment_id, EXPERIMENT_PREFIX)
        exp = self._state().experiments.get(key or "")
        if exp is None:
            raise ExperimentNotFound(
                f"experiment {experiment_id!r} does not exist", details={"experiment": experiment_id}
            )
        return exp

    def list_runs(
        self,
        *,
        experiment_id: str | None = None,
        point_id: str | None = None,
        mark: str | None = None,
    ) -> list[RunSummary]:
        """Runs, newest first, optionally filtered by experiment, research point and mark.

        A filter that is not an id (``"garbage"``) raises :class:`ExperimentNotFound` /
        :class:`ExperimentPointNotFound` / :class:`InvalidRunMark` instead of matching runs that
        have no experiment / point; a well-formed id that names nothing matches no run."""
        runs = list(tuple(self._state().runs.values()))
        if experiment_id:
            key = normalize_display_id(experiment_id, EXPERIMENT_PREFIX)
            if key is None:
                raise ExperimentNotFound(
                    f"{experiment_id!r} is not an experiment id", details={"experiment": experiment_id}
                )
            runs = [r for r in runs if r.experiment_id == key]
        if point_id:
            key = normalize_display_id(point_id, "P")
            if key is None:
                raise ExperimentPointNotFound(
                    f"{point_id!r} is not a research point id", details={"point": point_id}
                )
            runs = [r for r in runs if r.point_id == key]
        if mark:
            try:
                wanted = RunMark(mark)
            except ValueError:
                raise InvalidRunMark(
                    f"unknown mark {mark!r}", details={"mark": str(mark), "allowed": [m.value for m in RunMark]}
                ) from None
            runs = [r for r in runs if r.mark is wanted]
        return sorted(runs, key=lambda r: r.id, reverse=True)

    def get_run(self, run_id: str) -> RunSummary:
        key = normalize_display_id(run_id, RUN_PREFIX)
        run = self._state().runs.get(key or "")
        if run is None:
            raise RunNotFound(f"run {run_id!r} does not exist", details={"run": run_id})
        return run

    def run_dir(self, run_id: str) -> Path:
        return self.ws.paths.resolve_inside(self.get_run(run_id).dir)

    def run_record(self, run_id: str) -> RunRecord | None:
        """``run.json`` of the run (``None`` when the file is missing or unreadable).

        A stored missing list from an older version is corrected on read
        (:func:`~orange_core.compute.record.current_provenance`); the file is not rewritten."""
        path = self.run_dir(run_id) / "run.json"
        try:
            record = RunRecord.model_validate_json(path.read_bytes())
        except (OSError, ValueError) as exc:
            log.warning("run %s: cannot read %s: %s", run_id, path, str(exc)[:200])
            return None
        status, missing = current_provenance(record.provenance_status, record.missing_provenance)
        return record.model_copy(update={"provenance_status": status, "missing_provenance": missing})

    def curves(self, run_id: str, metrics: Sequence[str] | None = None) -> dict[str, Any]:
        """Metric curves of the run's own ``metrics.jsonl`` (read-only; no event, no file written).

        ``metrics`` names the metrics to return (default: all). A void run can be viewed — void only
        forbids citing. See :mod:`orange_core.experiments.curves` for the limits and the safety rules."""
        run = self.get_run(run_id)
        run_dir = self.run_dir(run.id)
        record = self.run_record(run.id)
        default_seed = single_seed({"seeds": record.provenance.seeds}) if record is not None else None
        file_rel = f"{run.dir}/metrics.jsonl"
        sha256 = next(
            (
                e.source.sha256
                for e in self.ledger(run_id=run.id)
                if e.source.file == file_rel and e.source.sha256
            ),
            None,
        )
        data = read_curves(
            run_dir / "metrics.jsonl",
            run_dir=run_dir,
            file_rel=file_rel,
            default_seed=default_seed,
            metrics=metrics,
            sha256=sha256,
        )
        return {"run": run.id, **data}

    def data_manifest(self, run_id: str, record: RunRecord | None = None) -> dict[str, Any]:
        """The run's recorded ``data_manifest_sha256`` against the workspace's ``data/MANIFEST.sha256``:
        ``{recorded, current, status: match | differs | not_recorded | no_manifest}``."""
        record = record if record is not None else self.run_record(run_id)
        recorded = record.provenance.data_manifest_sha256 if record is not None else None
        return compare_recorded(self.ws.paths, recorded)

    def runs_data_differs(self) -> list[str]:
        """Runs whose ``run.json`` records a data-manifest hash that is not the current manifest's."""
        current = manifest_sha256(self.ws.paths)
        if current is None:
            return []
        out = []
        for run in self.list_runs():
            record = self.run_record(run.id)
            recorded = record.provenance.data_manifest_sha256 if record is not None else None
            if recorded and recorded.lower() != current:
                out.append(run.id)
        return sorted(out)

    def ledger(self, *, run_id: str | None = None, citable_only: bool = False) -> list[LedgerEntry]:
        """Ledger entries of committed runs (optionally of one run / only citable runs). Raises
        :class:`LedgerUnreadable`."""
        runs = dict(self._state().runs)
        key = normalize_display_id(run_id, RUN_PREFIX) if run_id else None
        out = []
        try:
            for entry in read_ledger(self.ledger_path, runs=runs):
                if key and entry.run_id != key:
                    continue
                if citable_only and not runs[entry.run_id].citable:
                    continue
                out.append(entry)
        except OSError as exc:
            raise LedgerUnreadable(f"results/ledger.jsonl cannot be read: {exc.strerror or exc}") from exc
        return out

    def ledger_view(
        self,
        *,
        experiment: str | None = None,
        point: str | None = None,
        run: str | None = None,
        metric: str | None = None,
        citable: bool | None = None,
        mark: str | None = None,
        limit: int = 200,
        offset: int = 0,
    ) -> dict[str, Any]:
        """The evidence ledger, oldest first, as the web and CLI show it: ``{items, total}``.

        Each item is a ledger entry plus ``citable``, ``mark``, ``experiment_id`` and ``point_id`` of
        its run. Filters: experiment / point / run (ids normalised and refused like :meth:`list_runs`),
        ``metric`` (exact name), ``citable``, ``mark`` (``for_paper`` / ``none`` / ``void``; an unknown
        mark raises :class:`InvalidRunMark`). ``limit`` (default 200) and ``offset`` page the result;
        ``total`` is the full count. Read-only: no event, no file written."""
        exp_key = _filter_id(experiment, EXPERIMENT_PREFIX)
        point_key = _filter_id(point, "P")
        run_key = _filter_id(run, RUN_PREFIX)
        wanted_mark: RunMark | None = None
        if mark:
            try:
                wanted_mark = RunMark(mark)
            except ValueError:
                raise InvalidRunMark(
                    f"unknown mark {mark!r}", details={"mark": str(mark), "allowed": [m.value for m in RunMark]}
                ) from None
        runs = {r.id: r for r in self.list_runs()}
        out: list[dict[str, Any]] = []
        for entry in self.ledger():
            if exp_key and entry.experiment_id != exp_key:
                continue
            if point_key and entry.point_id != point_key:
                continue
            if run_key and entry.run_id != run_key:
                continue
            if metric and entry.name != metric:
                continue
            run_summary = runs.get(entry.run_id)
            entry_citable = run_summary.citable if run_summary is not None else False
            entry_mark = run_summary.mark if run_summary is not None else None
            if citable is not None and entry_citable != citable:
                continue
            if wanted_mark is not None and entry_mark is not wanted_mark:
                continue
            data = entry.model_dump(mode="json", exclude_none=True)
            data["citable"] = entry_citable
            data["mark"] = entry_mark.value if entry_mark is not None else None
            data["experiment_id"] = entry.experiment_id
            data["point_id"] = entry.point_id
            out.append(data)
        return {"items": out[offset : offset + limit], "total": len(out)}

    def is_citable(self, run_id: str) -> bool:
        return self.get_run(run_id).citable

    def assert_citable(self, run_id: str) -> RunSummary:
        """The run, or :class:`RunNotCitable` when it is void (papers may never cite it)."""
        run = self.get_run(run_id)
        if not run.citable:
            raise RunNotCitable(f"run {run.id} is void and cannot be cited", details={"run": run.id})
        return run

    # --- marks ---------------------------------------------------------------------------------
    def mark_run(
        self,
        run_id: str,
        mark: str | RunMark,
        *,
        reason: str | None = None,
        expected_revision: int | None = None,
        actor: Actor | None = None,
    ) -> RunSummary:
        """Mark a run ``for_paper`` / ``void`` / ``none``. ``void`` is final (:class:`RunVoidFinal`) and
        invalidates the experiment evidence that used the run, so the conclusions of the affected
        research points are updated in the same transaction."""
        try:
            new = RunMark(mark)
        except ValueError:
            raise InvalidRunMark(
                f"unknown mark {mark!r}", details={"mark": str(mark), "allowed": [m.value for m in RunMark]}
            ) from None
        text = (reason or "").strip()[:_REASON_MAX] or None
        with self.ws.transaction():
            run = self.get_run(run_id)
            if expected_revision is not None and expected_revision != run.revision:
                raise ConflictError(
                    "the run changed since it was read",
                    details={"run": run.id, "revision": run.revision, "expected_revision": expected_revision},
                )
            if run.mark is RunMark.VOID and new is not RunMark.VOID:
                raise RunVoidFinal(f"run {run.id} is void; that cannot be undone", details={"run": run.id})
            if run.mark is new and (text is None or text == run.mark_reason):
                return run
            if new is RunMark.VOID and text is None:
                raise RunVoidReasonRequired("say why the run is void", details={"run": run.id})
            self.ws.commit(self._marked_event(run, new, text, actor))
            if new is RunMark.VOID:
                from orange_core.points.service import PointService  # points reads experiments too

                points = self.ws.state.points.points
                used = [
                    pid
                    for pid, p in points.items()
                    if p.experiment_evidence is not None and run.id in p.experiment_evidence.void_runs
                ]
                if used:
                    PointService(self.ws).refresh_conclusions(used)
            return self.get_run(run.id)

    @staticmethod
    def _marked_event(run: RunSummary, mark: RunMark, reason: str | None, actor: Actor | None) -> NewEvent:
        return NewEvent(
            type=xevents.RUN_MARKED,
            actor=actor or Actor.user(),
            subject=run.id,
            data={
                "mark": mark.value,
                "previous": run.mark.value,
                "reason": reason,
                "experiment_id": run.experiment_id,
                "point_id": run.point_id,
            },
        )

    # --- import --------------------------------------------------------------------------------
    def _check_point(self, point_id: str | None) -> str | None:
        if point_id is None or not str(point_id).strip():
            return None
        key = normalize_display_id(point_id, "P")
        points = self.ws.state.get("points") or {}
        if key is None or key not in points:
            raise ExperimentPointNotFound(
                f"research point {point_id!r} does not exist", details={"point": point_id}
            )
        return key

    def new_experiment(self, title: str, point_id: str | None) -> Experiment:
        """An experiment that is not in the log yet: call this inside a transaction and commit its
        :meth:`created_event`."""
        eid = self.ws.allocate_display_id(EXPERIMENT_PREFIX)
        slug = _slug(title)
        return Experiment(
            id=eid,
            slug=slug,
            title=title[:_TITLE_MAX],
            point_id=point_id,
            dir=f"experiments/{eid}-{slug}" if slug else f"experiments/{eid}",
        )

    @staticmethod
    def created_event(exp: Experiment, actor: Actor) -> NewEvent:
        return NewEvent(
            type=xevents.EXPERIMENT_CREATED,
            actor=actor,
            subject=exp.id,
            data={
                "display_id": exp.id,
                "slug": exp.slug,
                "title": exp.title,
                "point_id": exp.point_id,
                "dir": exp.dir,
            },
        )

    def _allocate_run_id(self) -> str:
        candidate = self.ws.allocate_display_id(RUN_PREFIX)
        floor = self._state().max_run_number + 1
        number = int(DISPLAY_ID_RE.match(candidate).group("number"))  # type: ignore[union-attr]
        return candidate if number >= floor else format_display_id(RUN_PREFIX, floor)

    def _staging_dir(self) -> Path:
        base = self.ws.paths.cache_dir / "staging"
        base.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="run-import-", dir=base))

    def _move_aside(self, path: Path) -> None:
        """A leftover directory where the new run must go (an earlier import that never committed)."""
        backups = self.ws.paths.backups / "orphaned-runs"
        backups.mkdir(parents=True, exist_ok=True)
        target = backups / f"{path.name}-{new_ulid()}"
        log.warning("moving leftover run directory %s aside to %s", path, target)
        shutil.move(str(path), str(target))

    @staticmethod
    def _move(src: Path, dest: Path) -> None:
        try:
            os.replace(src, dest)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.move(str(src), str(dest))

    def import_run(
        self,
        source: str | os.PathLike[str],
        *,
        experiment_id: str | None = None,
        title: str | None = None,
        point_id: str | None = None,
        backend: BackendRef | None = None,
        labels: dict[str, str] | None = None,
        mark: str | RunMark | None = None,
        mark_reason: str | None = None,
        actor: Actor | None = None,
        limits: ImportLimits | None = None,
        allow_duplicate: bool = False,
    ) -> ImportOutcome:
        """Import a folder of results computed elsewhere (see the module docstring).

        ``allow_duplicate`` imports files that were already imported (the new run gets the warning
        ``duplicate_of:<run>``)."""
        if self.ws.read_only:
            raise ReadOnlyWorkspace(
                "this workspace was written by a newer Orange; upgrade Orange to import runs",
                details={"workspace": self.ws.id},
            )
        actor = actor or Actor.user()
        limits = limits or ImportLimits()
        new_mark = RunMark(mark) if mark is not None else None
        if new_mark is RunMark.VOID:
            raise InvalidRunMark("a run cannot be imported as void", details={"mark": "void"})
        point = self._check_point(point_id)
        if experiment_id:
            exp_pre = self.get_experiment(experiment_id)
            if point and exp_pre.point_id and exp_pre.point_id != point:
                raise ExperimentPointMismatch(
                    f"experiment {exp_pre.id} belongs to {exp_pre.point_id}, not {point}",
                    details={"experiment": exp_pre.id, "experiment_point": exp_pre.point_id, "point": point},
                )
        clean_title = (title or "").strip()[:_TITLE_MAX]
        clean_labels = {str(k)[:64]: str(v)[:500] for k, v in (labels or {}).items()}

        scan = scan_source(source, limits, workspace_root=self.ws.root)
        warnings = list(scan.warnings)
        try:
            staging = self._staging_dir()
        except OSError as exc:
            raise storage_error(exc) from exc
        moved = False
        try:
            copied = copy_files(scan, staging)
            # parse the copy, not the source: the hashes in run.json describe exactly these bytes
            source_record = staging / SOURCE_RUN_JSON
            raw_record = source_record.read_bytes() if scan.get("run.json") is not None else None
            fields, record_warnings = parse_source_record(raw_record)
            warnings.extend(record_warnings)
            if raw_record is None:
                warnings.append("no_run_json")
            jsonl = staging / "metrics.jsonl" if (staging / "metrics.jsonl").is_file() else None
            final = staging / "metrics.json" if (staging / "metrics.json").is_file() else None
            metrics, metric_warnings = parse_metrics(jsonl, final, limits, default_seed=single_seed(fields))
            warnings.extend(metric_warnings)
            sha_of = {c.rel: c.sha256 for c in copied}
            found, lock_warnings = {}, []
            if not {"run_json_unreadable", "run_json_not_object"} & set(record_warnings):
                # an unreadable run.json may have named another lock: then nothing is detected
                found, lock_warnings = env_lock_fields(fields, scan, staging, sha_of)
            fields.update(found)
            warnings.extend(lock_warnings)
            values = list(metrics.final.values())
            fingerprint = content_fingerprint(copied)

            with self.ws.transaction():
                duplicate = self._duplicate_of(fingerprint)
                if duplicate is not None:
                    if not allow_duplicate:
                        raise RunAlreadyImported(
                            f"these files were already imported as {duplicate.id}",
                            details={"run": duplicate.id, "experiment": duplicate.experiment_id},
                        )
                    warnings.append(f"duplicate_of:{duplicate.id}")
                created = False
                if experiment_id:
                    exp = self.get_experiment(experiment_id)
                else:
                    exp = self.new_experiment(clean_title or scan.root.name, point)
                    created = True
                run_point = point or exp.point_id
                rid = self._allocate_run_id()
                run_rel = f"{exp.dir}/runs/{rid}"
                run_dir = self.ws.paths.resolve_inside(run_rel)
                if run_dir.exists():
                    self._move_aside(run_dir)
                run_dir.parent.mkdir(parents=True, exist_ok=True)
                self._move(staging, run_dir)
                moved = True
                try:
                    outcome = self._finish_import(
                        exp=exp,
                        created=created,
                        rid=rid,
                        run_rel=run_rel,
                        run_dir=run_dir,
                        run_point=run_point,
                        fields=fields,
                        raw_record=raw_record,
                        fingerprint=fingerprint,
                        copied=copied,
                        sha_of=sha_of,
                        values=values,
                        backend=backend,
                        labels=clean_labels,
                        original_name=scan.root.name,
                        warnings=warnings,
                        mark=new_mark,
                        mark_reason=mark_reason,
                        actor=actor,
                    )
                except BaseException:
                    shutil.rmtree(run_dir, ignore_errors=True)
                    raise
            return outcome
        except OSError as exc:  # staging, move, run.json or ledger write (typed errors pass through)
            raise storage_error(exc) from exc
        finally:
            if not moved:
                shutil.rmtree(staging, ignore_errors=True)

    def _duplicate_of(self, fingerprint: str) -> RunSummary | None:
        """The oldest run that is not void with this content fingerprint, if any."""
        matches = [
            r
            for r in tuple(self._state().runs.values())
            if r.content_sha256 == fingerprint and r.mark is not RunMark.VOID
        ]
        return min(matches, key=lambda r: r.id) if matches else None

    def _finish_import(
        self,
        *,
        exp: Experiment,
        created: bool,
        rid: str,
        run_rel: str,
        run_dir: Path,
        run_point: str | None,
        fields: dict[str, Any],
        raw_record: bytes | None,
        fingerprint: str,
        copied: list[Any],
        sha_of: dict[str, str],
        values: list[MetricValue],
        backend: BackendRef | None,
        labels: dict[str, str],
        original_name: str,
        warnings: list[str],
        mark: RunMark | None,
        mark_reason: str | None,
        actor: Actor,
    ) -> ImportOutcome:
        now = utcnow()
        import_id = new_id("imp")
        record = build_record(fields, run_id=rid, experiment_id=exp.id, point_id=run_point, warnings=warnings)
        if backend is not None:
            merged = {**backend.model_dump(exclude_none=True), **record.backend.model_dump(exclude_none=True)}
            if backend.id:
                merged["id"] = backend.id
            record = record.model_copy(update={"backend": BackendRef.model_validate(merged)})
        record = record.model_copy(
            update={
                "labels": {**record.labels, **labels},
                "metrics_summary": metrics_summary(values),
                "files": file_entries(copied),
                "source": record.source.model_copy(
                    update={
                        "imported_at": now,
                        "original_name": original_name[:255],
                        "run_json_sha256": hashlib.sha256(raw_record).hexdigest()
                        if raw_record is not None
                        else None,
                        "content_sha256": fingerprint,
                    }
                ),
            }
        ).with_provenance_status()
        if record.provenance_status == "partial":
            warnings.append("provenance_partial")
        if compare_recorded(self.ws.paths, record.provenance.data_manifest_sha256)["status"] == "differs":
            warnings.append("data_manifest_differs")
        started = record.started_at
        start, end = (parse_time(fields.get(name))[1] for name in ("started_at", "ended_at"))
        start_check = check_start(started, record.ended_at, now, start=start, end=end)
        if started is not None and start != "zoned":
            warnings.append("time_without_zone" if start == "no_zone" else "start_without_time")
        if started is not None and start_check == "impossible":
            warnings.append("start_too_early" if started < EARLIEST_START else "start_after_import")
        _write_json(run_dir / "run.json", record.model_dump(mode="json", exclude_none=True))

        entries = [
            LedgerEntry(
                id=new_id("led"),
                run_id=rid,
                experiment_id=exp.id,
                point_id=run_point,
                import_id=import_id,
                name=v.name,
                value=v.value,
                unit=v.unit,
                split=v.split,
                seed=v.seed,
                step=v.step,
                origin="import",
                source=LedgerSource(
                    file=f"{run_rel}/{v.file}", sha256=sha_of.get(v.file, ""), line=v.line, key=v.key
                ),
                imported_at=now,
            )
            for v in values
            if sha_of.get(v.file)
        ]
        count = append_entries(self.ledger_path, entries)
        try:
            ensure_gitignore_line(self.ws.paths.gitignore, ARTIFACTS_GITIGNORE_LINE)
        except OSError as exc:
            log.warning("could not update .gitignore: %s", exc)

        batch: list[NewEvent] = []
        if created:
            batch.append(self.created_event(exp, actor))
        seeds = record.provenance.seeds or {}
        cost = record.cost.model_dump(exclude_none=True) if record.cost is not None else {}
        batch.append(
            NewEvent(
                type=xevents.RUN_IMPORTED,
                actor=actor,
                subject=rid,
                data={
                    "display_id": rid,
                    "experiment_id": exp.id,
                    "point_id": run_point,
                    "dir": run_rel,
                    "import_id": import_id,
                    "status": record.status,
                    "exit_code": record.exit_code,
                    "started_at": record.started_at.isoformat() if record.started_at else None,
                    "ended_at": record.ended_at.isoformat() if record.ended_at else None,
                    **({"start_check": start_check} if start_check else {}),
                    "backend": record.backend.model_dump(exclude_none=True),
                    "provenance": record.provenance_status,
                    "missing_provenance": record.missing_provenance,
                    "seeds": seeds,
                    "labels": record.labels,
                    "metrics": dict(list(record.metrics_summary.items())[:100]),
                    **({"cost": cost} if cost else {}),
                    "ledger_count": count,
                    "content_sha256": fingerprint,
                    "imported_at": now.isoformat(),
                    "warnings": warnings[:50],
                },
            )
        )
        if mark is not None and mark is not RunMark.NONE:
            batch.append(
                NewEvent(
                    type=xevents.RUN_MARKED,
                    actor=actor,
                    subject=rid,
                    data={
                        "mark": mark.value,
                        "previous": RunMark.NONE.value,
                        "reason": (mark_reason or "").strip()[:_REASON_MAX] or None,
                        "experiment_id": exp.id,
                        "point_id": run_point,
                    },
                )
            )
        self.ws.commit(batch)
        return ImportOutcome(
            run=self.get_run(rid),
            experiment=self.get_experiment(exp.id),
            experiment_created=created,
            ledger_entries=count,
            warnings=warnings,
        )


def _write_json(path: Path, data: Any) -> None:
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=2, sort_keys=False)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
