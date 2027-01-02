"""ResultsService — figures and tables of a workspace (plan §5.10, §5.11; ``docs/dev/WRITING.md`` §7).

::

    svc = ResultsService(ws)
    svc.generate_chart(ChartSpec(name="acc", metrics=["acc"], runs=["R1", "R2"]))   # results/figures/acc.pdf
    svc.redraw_chart("acc.pdf", width_mm=88)                # the same values, another width
    svc.register_figure("loss.png", generator="code", script="analysis/plot.py", runs=["R0003"])
    svc.list_figures()                                     # every image with its provenance status
    svc.generate_table(TableSpec(name="main", metrics=["acc", "f1"], paper="W0001"))

Figures and tables are files (no events), like the files of a paper: ``results/figures/<name>.pdf`` +
``.svg`` + ``.chart.json`` + ``.pdf.provenance.json`` for an Orange chart; ``results/tables/<name>.tex`` +
``.csv`` + ``.tex.provenance.json`` for a table. Orange never writes ``results/ledger.jsonl`` here. A
user's own figure or table is never overwritten; an Orange chart / table only with ``overwrite``.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Collection
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from orange_core import __version__
from orange_core.errors import PermissionDenied, ReadOnlyWorkspace
from orange_core.experiments import ExperimentService, RunNotFound
from orange_core.experiments.model import RunSummary
from orange_core.papers import files as paper_files
from orange_core.papers.figures import (
    FigureInputs,
    check_figure,
    provenance_path,
    script_not_shared,
    write_provenance,
)
from orange_core.papers.values import ledger_keys
from orange_core.results.charts import (
    CHART_SCRIPT,
    CHART_TOOL,
    CHART_TOOL_VERSION,
    MAX_CHART_METRICS,
    MAX_CHART_RUNS,
    ChartSpec,
    draw_chart,
    least_width_mm,
)
from orange_core.results.errors import (
    ChartNotRedrawn,
    FigureExists,
    FigureNotFound,
    NoPreview,
    ResultsInvalid,
    TableExists,
    TableNotFound,
    TableValueNotInPaper,
)
from orange_core.results.files import (
    check_name,
    read_json,
    read_regular,
    results_folder,
    sha256_bytes,
    write_bytes,
)
from orange_core.results.select import select_values
from orange_core.results.tables import (
    MAX_TABLE_METRICS,
    MAX_TABLE_RUNS,
    TABLE_SCRIPT,
    TABLE_TOOL,
    TABLE_TOOL_VERSION,
    TableSpec,
    render_csv,
    render_table,
    table_header,
    table_rows,
)

if TYPE_CHECKING:
    from orange_core.workspace import Workspace

__all__ = ["FIGURE_EXTENSIONS", "MAX_PREVIEW_BYTES", "ResultsService"]

FIGURE_EXTENSIONS = (".pdf", ".png", ".jpg", ".jpeg")
FIGURES_REL = "results/figures"
TABLES_REL = "results/tables"
MAX_PREVIEW_BYTES = 20 * 1024 * 1024
MAX_IMAGE_BYTES = 200 * 1024 * 1024
MAX_SCRIPT_BYTES = 50 * 1024 * 1024
MAX_TABLE_BYTES = 5 * 1024 * 1024
_STATUS = {
    "figure_provenance_missing": "missing",
    "figure_provenance_invalid": "invalid",
    "figure_provenance_mismatch": "mismatch",
    "figure_generated": "generated",
}
_MEDIA = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".pdf": "application/pdf"}

_DRAWING = threading.RLock()
"""Held while a chart is drawn: its four files belong together (two requests could mix theirs)."""


def _json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")


class ResultsService:
    """Figures and tables of one workspace (see the module docstring)."""

    def __init__(self, ws: Workspace) -> None:
        self.ws = ws
        self.experiments = ExperimentService(ws)

    # --- helpers -------------------------------------------------------------------------------
    def _writable(self) -> None:
        if self.ws.read_only:
            raise ReadOnlyWorkspace(
                "this workspace was written by a newer Orange; upgrade Orange to change its results",
                details={"workspace": self.ws.id},
            )

    def figures_dir(self, *, create: bool = False) -> Path:
        return results_folder(self.ws, FIGURES_REL, create=create)

    def tables_dir(self, *, create: bool = False) -> Path:
        return results_folder(self.ws, TABLES_REL, create=create)

    def _inputs(self) -> FigureInputs:
        return FigureInputs.of(self.experiments.list_runs(), self.experiments.ledger())

    def _runs_json(self, ids: list[Any]) -> list[dict[str, Any]]:
        runs = {r.id: r for r in self.experiments.list_runs()}
        out = []
        for rid in ids:
            run = runs.get(str(rid))
            out.append(
                {"id": str(rid), "mark": run.mark.value if run else None, "citable": run.citable if run else False,
                 "exists": run is not None}
            )  # fmt: skip
        return out

    def _normalize_runs(self, runs: list[str]) -> list[str]:
        out = []
        for rid in runs:
            try:
                out.append(self.experiments.get_run(rid).id)
            except RunNotFound:
                out.append(rid)  # FigureInputs reports it as unknown_run
        return list(dict.fromkeys(out))

    # --- figures: listing ------------------------------------------------------------------------
    def _figure_names(self) -> list[str]:
        try:
            folder = self.figures_dir()
        except PermissionDenied:
            return []
        if not folder.is_dir():
            return []
        names = []
        for path in sorted(folder.iterdir(), key=lambda p: p.name):
            if path.name.startswith(".") or not path.name.lower().endswith(FIGURE_EXTENSIONS):
                continue
            if path.is_symlink() or path.is_file():
                names.append(path.name)
        return names

    def list_figures(self) -> list[dict[str, Any]]:
        inputs = self._inputs()
        return [self._figure_info(name, inputs) for name in self._figure_names()]

    def _figure_info(self, name: str, inputs: FigureInputs | None = None) -> dict[str, Any]:
        folder = self.figures_dir()
        path = folder / name
        info: dict[str, Any] = {
            "name": name,
            "path": f"{FIGURES_REL}/{name}",
            "kind": "jpeg" if name.lower().endswith((".jpg", ".jpeg")) else name.rsplit(".", 1)[-1].lower(),
            "bytes": None,
            "sha256": None,
            "status": "ok",
            "problem": None,
            "provenance": None,
            "runs": [],
            "chart": None,
            "preview": False,
            "script_changed": None,
        }
        try:
            data = read_regular(path, max_bytes=MAX_IMAGE_BYTES)
        except FileNotFoundError:
            raise FigureNotFound(f"no figure {name!r}", details={"name": name}) from None
        except ResultsInvalid as exc:
            info["status"] = "invalid"
            info["problem"] = {"code": "figure_unreadable", "detail": exc.details.get("reason")}
            return info
        info["bytes"] = len(data)
        info["sha256"] = sha256_bytes(data)
        finding = check_figure(name, path, inputs=inputs or self._inputs(), image_bytes=data)
        if finding is not None:
            info["status"] = _STATUS.get(finding.code, "invalid")
            info["problem"] = {"code": finding.code, "detail": finding.detail}
        prov_file = provenance_path(path)
        prov = read_json(prov_file) if prov_file is not None and not prov_file.is_symlink() else None
        info["provenance"] = prov
        if prov is not None:
            runs = prov.get("runs") if isinstance(prov.get("runs"), list) else []
            info["runs"] = self._runs_json(runs[:200])
            if prov.get("tool") == CHART_TOOL:
                spec = read_json(folder / f"{Path(name).stem}.chart.json")
                info["chart"] = spec.get("spec") if spec else None
                preview = prov.get("preview")
                info["preview"] = isinstance(preview, str) and (folder / preview).is_file()
            info["script_changed"] = self._script_changed(prov)
        if info["kind"] in ("png", "jpeg"):
            info["preview"] = True
        return info

    def _script_changed(self, prov: dict[str, Any]) -> bool | None:
        script, recorded = prov.get("script"), prov.get("script_sha256")
        if not isinstance(script, str) or not isinstance(recorded, str):
            return None
        try:
            path = self._script_path(script)
            return sha256_bytes(read_regular(path, max_bytes=MAX_SCRIPT_BYTES, field="script")) != recorded
        except (OSError, ResultsInvalid, PermissionDenied):
            return True

    def figure_detail(self, name: str) -> dict[str, Any]:
        check_name(name, extensions=FIGURE_EXTENSIONS)
        info = self._figure_info(name)
        if info["chart"] is not None:
            info["chart_data"] = read_json(self.figures_dir() / f"{Path(name).stem}.chart.json")
        return info

    def figure_preview(self, name: str) -> tuple[bytes, str]:
        """``(bytes, media type)`` the browser may show: an Orange chart's SVG, or a PNG/JPEG figure."""
        check_name(name, extensions=FIGURE_EXTENSIONS)
        folder = self.figures_dir()
        path = folder / name
        if not path.exists() and not path.is_symlink():
            raise FigureNotFound(f"no figure {name!r}", details={"name": name})
        suffix = Path(name).suffix.lower()
        if suffix == ".pdf":
            prov = read_json(path.with_name(name + ".provenance.json"))
            preview = prov.get("preview") if prov and prov.get("tool") == CHART_TOOL else None
            if not isinstance(preview, str):
                raise NoPreview(f"{name} has no preview", details={"name": name})
            check_name(preview, field="preview", extensions=(".svg",))
            try:
                return read_regular(folder / preview, max_bytes=MAX_PREVIEW_BYTES), "image/svg+xml"
            except FileNotFoundError:
                raise NoPreview(f"{name} has no preview", details={"name": name}) from None
        return read_regular(path, max_bytes=MAX_PREVIEW_BYTES), _MEDIA[suffix]

    # --- figures: Orange charts ----------------------------------------------------------------
    def _check_chart_target(self, folder: Path, name: str, *, overwrite: bool) -> None:
        files = [f"{name}.pdf", f"{name}.svg", f"{name}.chart.json", f"{name}.pdf.provenance.json",
                 f"{name}.provenance.json"]  # fmt: skip
        existing = [f for f in files if (folder / f).exists() or (folder / f).is_symlink()]
        if not existing:
            return
        prov = read_json(folder / f"{name}.pdf.provenance.json")
        ours = (
            prov is not None
            and prov.get("tool") == CHART_TOOL
            and not (folder / f"{name}.provenance.json").exists()
        )
        if not ours:
            raise FigureExists(
                f"results/figures/{existing[0]} exists and is not an Orange chart",
                details={"name": existing[0], "reason": "not_orange"},
            )
        if not overwrite:
            raise FigureExists(
                f"the chart {name} exists; pass overwrite to draw it again",
                details={"name": f"{name}.pdf", "reason": "exists"},
            )
        for f in files:
            if (folder / f).is_symlink():
                raise ResultsInvalid(
                    "a file of the chart is a link", details={"field": "name", "reason": "link"}
                )

    def redraw_chart(self, name: str, *, width_mm: int | None = None) -> dict[str, Any]:
        """Draw an Orange chart again, ``width_mm`` wide (``None``: as wide as it is), from the ledger entries it
        shows: runs and values that were added since stay out, so the paper's text about it stays true."""
        self._writable()
        name = check_name(name if "." in name else f"{name}.pdf", extensions=FIGURE_EXTENSIONS)
        with _DRAWING:
            info = self._figure_info(name)
            try:
                if info["status"] != "ok":
                    raise ValueError(info["status"])
                changes = {"name": Path(name).stem} | ({"width_mm": width_mm} if width_mm is not None else {})
                spec = ChartSpec.model_validate((info["chart"] or {}) | changes)
                entries = set(info["provenance"]["ledger_entries"])
            except (ValueError, TypeError) as exc:  # a spec that only a newer Orange can read, too
                raise ChartNotRedrawn(f"{name} cannot be drawn again", details={"name": name}) from exc
            return self.generate_chart(spec, overwrite=True, entries=entries)

    def generate_chart(
        self, spec: ChartSpec, *, overwrite: bool = False, entries: Collection[str] | None = None
    ) -> dict[str, Any]:
        """Draw ``results/figures/<name>.pdf`` (+ SVG preview, chart spec and provenance) from the ledger, or
        only from some ``entries`` of it."""
        self._writable()
        spec.validate_spec()
        selection = select_values(
            self.experiments, spec.metrics, spec.runs, split=spec.split, max_metrics=MAX_CHART_METRICS,
            max_runs=MAX_CHART_RUNS, entries=entries,
        )  # fmt: skip
        canvas, chart_warnings = draw_chart(spec, selection)
        warnings = list(dict.fromkeys([*selection.warnings, *chart_warnings]))
        title = spec.title or spec.name
        pdf, svg = canvas.to_pdf(title=title), canvas.to_svg(title=title)
        spec_json = spec.model_dump(mode="json", exclude_none=True)
        chart = {
            "format": CHART_TOOL,
            "version": CHART_TOOL_VERSION,
            "orange_version": __version__,
            "spec": spec_json,
            "least_width_mm": least_width_mm(spec, selection),
            "data": selection.rows(),
            "warnings": warnings,
        }
        with _DRAWING:
            folder = self.figures_dir(create=True)
            self._check_chart_target(folder, spec.name, overwrite=overwrite)
            image = folder / f"{spec.name}.pdf"
            write_bytes(folder, folder / f"{spec.name}.chart.json", _json_bytes(chart))
            write_bytes(folder, folder / f"{spec.name}.svg", svg)
            write_bytes(folder, image, pdf)
            write_provenance(
                image,
                script=CHART_SCRIPT,
                ledger_entries=selection.entry_ids,
                runs=selection.run_ids,
                inputs=self._inputs(),
                extra={
                    "tool": CHART_TOOL,
                    "tool_version": CHART_TOOL_VERSION,
                    "spec": f"{FIGURES_REL}/{spec.name}.chart.json",
                    "preview": f"{spec.name}.svg",
                },
            )
            info = self._figure_info(image.name)
        info["warnings"] = warnings
        return info

    # --- figures: made elsewhere -----------------------------------------------------------------
    def _script_path(self, script: str) -> Path:
        text = script.strip().replace("\\", "/")
        if not text or text.startswith(("/", "~")) or ".." in text.split("/"):
            raise ResultsInvalid(
                "give the script relative to the workspace", details={"field": "script", "reason": "outside"}
            )
        if script_not_shared(text):
            raise ResultsInvalid(
                "the script is in a folder that is never shared (Orange's own files, fetched or uploaded "
                "papers, datasets, version history)",
                details={"field": "script", "reason": "not_shared"},
            )
        probe = self.ws.paths.root
        for part in text.split("/"):
            probe = probe / part
            if probe.is_symlink():
                raise ResultsInvalid(
                    "the script path is or passes a link", details={"field": "script", "reason": "link"}
                )
        try:
            return self.ws.paths.resolve_inside(text)
        except PermissionDenied:
            raise ResultsInvalid(
                "the script is outside the workspace", details={"field": "script", "reason": "outside"}
            ) from None

    def register_figure(
        self,
        name: str,
        *,
        generator: Literal["code", "author"],
        script: str | None = None,
        runs: list[str] | None = None,
        entries: list[str] | None = None,
        note: str | None = None,
        overwrite: bool = False,
    ) -> dict[str, Any]:
        """Record the provenance of an image the user made (see the module docstring of ``papers.figures``):
        ``code`` — a script of the workspace over the ledger (its SHA-256 is recorded); ``author`` — an
        illustration the human author drew."""
        self._writable()
        check_name(name, extensions=FIGURE_EXTENSIONS)
        folder = self.figures_dir()
        image = folder / name
        try:
            read_regular(image, max_bytes=MAX_IMAGE_BYTES)
        except FileNotFoundError:
            raise FigureNotFound(f"no figure {name!r} in results/figures", details={"name": name}) from None
        existing = provenance_path(image)
        if existing is not None or image.with_name(name + ".provenance.json").is_symlink():
            prov = read_json(existing) if existing is not None else None
            if prov is not None and prov.get("tool") == CHART_TOOL:
                raise FigureExists(
                    f"{name} is an Orange chart; draw it again instead",
                    details={"name": name, "reason": "orange_chart"},
                )
            if not overwrite:
                raise FigureExists(
                    f"{name} already has a provenance", details={"name": name, "reason": "exists"}
                )
        run_ids = self._normalize_runs(list(runs or []))
        entry_ids = list(dict.fromkeys(entries or []))
        clean_note = (note or "").strip()[:2000] or None
        extra: dict[str, Any] = {"registered_by": "user"}
        if generator == "code":
            if not script or not script.strip():
                raise ResultsInvalid(
                    "a code figure needs its script", details={"field": "script", "reason": "not_found"}
                )
            path = self._script_path(script)
            try:
                data = read_regular(path, max_bytes=MAX_SCRIPT_BYTES, field="script")
            except FileNotFoundError:
                raise ResultsInvalid(
                    "the script does not exist", details={"field": "script", "reason": "not_found"}
                ) from None
            extra["script_sha256"] = sha256_bytes(data)
            script_rel = path.relative_to(self.ws.paths.root.resolve()).as_posix()
        elif generator == "author":
            if script:
                raise ResultsInvalid(
                    "an author's figure has no script", details={"field": "script", "reason": "author"}
                )
            script_rel = ""
        else:  # pragma: no cover - typed
            raise ResultsInvalid("unknown generator", details={"field": "generator", "reason": "pattern"})
        stale = image.with_name(Path(name).stem + ".provenance.json")
        write_provenance(
            image, script=script_rel, ledger_entries=entry_ids, runs=run_ids, inputs=self._inputs(), note=clean_note,
            generator=generator, extra=extra,
        )  # fmt: skip
        if existing is not None and existing == stale and overwrite:
            paper_files.remove_file(folder, stale)  # the replaced provenance (stem form) goes away
        return self._figure_info(name)

    # --- tables ----------------------------------------------------------------------------------
    def _table_names(self) -> list[str]:
        try:
            folder = self.tables_dir()
        except PermissionDenied:
            return []
        if not folder.is_dir():
            return []
        return sorted(
            p.name[:-4] for p in folder.iterdir()
            if p.name.endswith(".tex") and not p.name.startswith(".") and (p.is_file() or p.is_symlink())
        )  # fmt: skip

    def list_tables(self) -> list[dict[str, Any]]:
        return [self._table_info(name) for name in self._table_names()]

    def _table_info(self, name: str, *, full: bool = False) -> dict[str, Any]:
        folder = self.tables_dir()
        tex_path = folder / f"{name}.tex"
        info: dict[str, Any] = {"name": name, "path": f"{TABLES_REL}/{name}.tex", "bytes": None, "sha256": None,
                                "status": "ok", "provenance": None, "runs": [], "csv": False}  # fmt: skip
        try:
            tex = read_regular(tex_path, max_bytes=MAX_TABLE_BYTES)
        except FileNotFoundError:
            raise TableNotFound(f"no table {name!r}", details={"name": name}) from None
        except ResultsInvalid:
            info["status"] = "invalid"
            return info
        info["bytes"] = len(tex)
        info["sha256"] = sha256_bytes(tex)
        prov = read_json(folder / f"{name}.tex.provenance.json")
        info["provenance"] = prov
        if prov is None:
            info["status"] = "missing"
        elif prov.get("sha256") != info["sha256"]:
            info["status"] = "mismatch"
        if prov is not None and isinstance(prov.get("runs"), list):
            info["runs"] = self._runs_json(prov["runs"][:200])
        csv_path = folder / f"{name}.csv"
        info["csv"] = csv_path.is_file() and not csv_path.is_symlink()
        if full:
            info["tex"] = tex.decode("utf-8", "replace")
            try:
                info["csv_text"] = read_regular(csv_path, max_bytes=MAX_TABLE_BYTES).decode(
                    "utf-8", "replace"
                )
            except (OSError, ResultsInvalid):
                info["csv_text"] = None
        return info

    def table_detail(self, name: str) -> dict[str, Any]:
        check_name(name)
        return self._table_info(name, full=True)

    def _check_table_target(self, folder: Path, name: str, *, overwrite: bool) -> None:
        files = [f"{name}.tex", f"{name}.csv", f"{name}.tex.provenance.json"]
        existing = [f for f in files if (folder / f).exists() or (folder / f).is_symlink()]
        if not existing:
            return
        prov = read_json(folder / f"{name}.tex.provenance.json")
        if prov is None or prov.get("tool") != TABLE_TOOL:
            raise TableExists(
                f"results/tables/{existing[0]} exists and was not generated by Orange",
                details={"name": existing[0], "reason": "not_orange"},
            )
        if not overwrite:
            raise TableExists(
                f"the table {name} exists; pass overwrite to generate it again",
                details={"name": f"{name}.tex", "reason": "exists"},
            )

    def generate_table(self, spec: TableSpec, *, overwrite: bool = False) -> dict[str, Any]:
        """Write ``results/tables/<name>.tex`` (+ CSV and provenance); with ``paper`` also
        ``papers/<ID>/tables/<name>.tex`` (every value must be one of the paper's)."""
        self._writable()
        spec.validate_spec()
        selection = select_values(
            self.experiments, spec.metrics, spec.runs, split=spec.split, max_metrics=MAX_TABLE_METRICS,
            max_runs=MAX_TABLE_RUNS,
        )  # fmt: skip
        keys = ledger_keys(self.experiments.ledger())
        rows = table_rows(selection, keys)
        tex = render_table(spec.name, selection, rows)
        paper_target: tuple[Path, Path, str] | None = None
        if spec.paper:
            from orange_core.papers import PaperService

            papers = PaperService(self.ws)
            paper = papers.get(spec.paper)
            values = papers.values(paper.id, write=False).by_key()
            used = [c[1] for _, _, cells in rows for c in cells if c is not None]
            missing = sorted({k for k in used if k not in values})
            if missing:
                raise TableValueNotInPaper(
                    f"{len(missing)} values are not values of paper {paper.id}",
                    details={"paper": paper.id, "keys": missing[:50], "count": len(missing)},
                )
            pfolder = papers.paper_dir(paper)
            paper_files.check_folder(pfolder, pfolder / "tables", paper=paper.id)
            ppath = pfolder / "tables" / f"{spec.name}.tex"
            try:
                current = paper_files.read_text(pfolder, ppath, paper=paper.id)
            except FileNotFoundError:
                current = None
            if current is not None and current != tex:
                if not current.startswith(table_header(spec.name)):
                    raise TableExists(
                        f"{paper.dir}/tables/{spec.name}.tex exists and was not generated by Orange",
                        details={"name": f"{spec.name}.tex", "reason": "not_orange", "paper": paper.id},
                    )
                if not overwrite:
                    raise TableExists(
                        f"{paper.dir}/tables/{spec.name}.tex exists; pass overwrite to replace it",
                        details={"name": f"{spec.name}.tex", "reason": "exists", "paper": paper.id},
                    )
            paper_target = (pfolder, ppath, paper.id)
        folder = self.tables_dir(create=True)
        self._check_table_target(folder, spec.name, overwrite=overwrite)
        tex_path = folder / f"{spec.name}.tex"
        write_bytes(folder, folder / f"{spec.name}.csv", render_csv(selection, rows).encode("utf-8"))
        write_bytes(folder, tex_path, tex.encode("utf-8"))
        write_provenance(
            tex_path,
            script=TABLE_SCRIPT,
            ledger_entries=selection.entry_ids,
            runs=selection.run_ids,
            inputs=self._inputs(),
            extra={
                "tool": TABLE_TOOL,
                "tool_version": TABLE_TOOL_VERSION,
                "spec": spec.model_dump(mode="json", exclude_none=True),
                "keys": sorted({c[1] for _, _, cells in rows for c in cells if c is not None}),
            },
        )
        info = self._table_info(spec.name)
        info["warnings"] = selection.warnings
        if paper_target is not None:
            pfolder, ppath, pid = paper_target
            paper_files.write_text(pfolder, ppath, tex, paper=pid)
            info["paper_path"] = ppath.relative_to(self.ws.paths.root.resolve()).as_posix()
            info["input"] = f"\\input{{tables/{spec.name}}}"
        return info

    # --- for other modules -----------------------------------------------------------------------
    def runs_of(self, ids: list[str]) -> list[RunSummary]:
        known = {r.id: r for r in self.experiments.list_runs()}
        return [known[i] for i in ids if i in known]
