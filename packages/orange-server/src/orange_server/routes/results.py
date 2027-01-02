"""Figures and tables made from the evidence ledger (plan §5.10, §5.11; ``docs/dev/WRITING.md`` §7).

* ``GET …/figures`` → ``{items: [figure]}`` — every image at the top of ``results/figures/`` with
  ``status`` (``ok`` | ``missing`` | ``invalid`` | ``mismatch`` | ``generated``), ``problem``, the parsed
  provenance, its runs with their marks, the chart spec of an Orange chart, ``preview``, ``script_changed``
* ``GET …/figures/{name}`` → the figure plus ``chart_data`` (Orange charts)
* ``GET …/figures/{name}/preview`` → an Orange chart's SVG or a PNG / JPEG figure (404
  ``results.no_preview`` for other PDFs); read once without following links, at most 20 MiB, served with
  ``nosniff``, a ``sandbox`` CSP and ``no-store``
* ``POST …/figures/{name}/provenance`` ``{generator: code|author, script?, runs?, entries?, note?,
  overwrite?}`` → the figure (registers an image made elsewhere)
* ``POST …/charts`` ``{name, kind?, metrics, runs?, split?, x?, title?, y_label?, width_mm?, overwrite?}`` →
  201 the figure (+ ``warnings``)
* ``POST …/figures/{name}/redraw`` ``{width_mm?}`` → the figure (+ ``warnings``): an Orange chart drawn again
  from the ledger entries it shows, at another width
* ``GET …/tables`` → ``{items}``; ``GET …/tables/{name}`` → the table with ``tex``, ``csv_text``, provenance
* ``POST …/tables`` ``{name, metrics, runs?, split?, paper?, overwrite?}`` → 201 the table (+ ``warnings``,
  ``paper_path`` and ``input`` with ``paper``)

``{name}`` is one plain file name (``[A-Za-z0-9._-]``, not hidden). Bodies forbid unknown fields.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Response
from orange_core.results import ChartSpec, ResultsService, TableSpec
from orange_core.results.charts import MAX_CHART_METRICS, MAX_CHART_RUNS
from orange_core.results.tables import MAX_TABLE_METRICS, MAX_TABLE_RUNS
from pydantic import BaseModel, ConfigDict, Field

from orange_server.routes import WorkspaceDep, items

router = APIRouter(tags=["results"])

_Metric = Annotated[str, Field(min_length=1, max_length=200)]
_Run = Annotated[str, Field(min_length=1, max_length=16)]


class ChartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64, description="File name without extension")
    kind: Literal["bar", "line"] = "bar"
    metrics: list[_Metric] = Field(min_length=1, max_length=MAX_CHART_METRICS)
    runs: list[_Run] = Field(
        default_factory=list, max_length=MAX_CHART_RUNS, description="Empty: every citable run"
    )
    split: str | None = Field(default=None, max_length=64)
    x: str = Field(default="run", max_length=80, description='"run" or "label:<key>"')
    title: str | None = Field(default=None, max_length=120)
    y_label: str | None = Field(default=None, max_length=120)
    width_mm: int | None = Field(default=None, description="Width in the paper: 60 to 200 mm; absent: 127")
    overwrite: bool = False


class RedrawRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width_mm: int | None = Field(default=None, description="60 to 200 mm; absent: as wide as it is")


class TableRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=64, description="File name without extension")
    metrics: list[_Metric] = Field(min_length=1, max_length=MAX_TABLE_METRICS)
    runs: list[_Run] = Field(default_factory=list, max_length=MAX_TABLE_RUNS)
    split: str | None = Field(default=None, max_length=64)
    paper: str | None = Field(
        default=None, max_length=16, description="Also write papers/<ID>/tables/<name>.tex"
    )
    overwrite: bool = False


class RegisterFigureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    generator: Literal["code", "author"]
    script: str | None = Field(default=None, max_length=500, description="Workspace-relative plotting script")
    runs: list[_Run] = Field(default_factory=list, max_length=200)
    entries: list[Annotated[str, Field(min_length=1, max_length=64)]] = Field(
        default_factory=list, max_length=2000
    )
    note: str | None = Field(default=None, max_length=2000)
    overwrite: bool = False


def _svc(ow: Any) -> ResultsService:
    return ResultsService(ow.workspace)


@router.get("/workspaces/{ws}/figures")
def list_figures(ow: WorkspaceDep) -> dict[str, Any]:
    return items(_svc(ow).list_figures())


@router.get("/workspaces/{ws}/figures/{name}")
def get_figure(ow: WorkspaceDep, name: str) -> dict[str, Any]:
    return _svc(ow).figure_detail(name)


@router.get("/workspaces/{ws}/figures/{name}/preview")
def figure_preview(ow: WorkspaceDep, name: str) -> Response:
    data, media = _svc(ow).figure_preview(name)
    return Response(
        content=data,
        media_type=media,
        headers={
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; sandbox",
            "Content-Disposition": "inline",
            "Cache-Control": "no-store",
        },
    )


@router.post("/workspaces/{ws}/figures/{name}/provenance")
def register_figure(
    ow: WorkspaceDep, name: str, body: Annotated[RegisterFigureRequest, Body()]
) -> dict[str, Any]:
    return _svc(ow).register_figure(
        name,
        generator=body.generator,
        script=body.script,
        runs=body.runs,
        entries=body.entries,
        note=body.note,
        overwrite=body.overwrite,
    )


@router.post("/workspaces/{ws}/charts", status_code=201)
def create_chart(ow: WorkspaceDep, body: Annotated[ChartRequest, Body()]) -> dict[str, Any]:
    spec = ChartSpec.model_validate(body.model_dump(exclude={"overwrite"}))
    return _svc(ow).generate_chart(spec, overwrite=body.overwrite)


@router.post("/workspaces/{ws}/figures/{name}/redraw")
def redraw_chart(ow: WorkspaceDep, name: str, body: Annotated[RedrawRequest, Body()]) -> dict[str, Any]:
    return _svc(ow).redraw_chart(name, width_mm=body.width_mm)


@router.get("/workspaces/{ws}/tables")
def list_tables(ow: WorkspaceDep) -> dict[str, Any]:
    return items(_svc(ow).list_tables())


@router.get("/workspaces/{ws}/tables/{name}")
def get_table(ow: WorkspaceDep, name: str) -> dict[str, Any]:
    return _svc(ow).table_detail(name)


@router.post("/workspaces/{ws}/tables", status_code=201)
def create_table(ow: WorkspaceDep, body: Annotated[TableRequest, Body()]) -> dict[str, Any]:
    spec = TableSpec.model_validate(body.model_dump(exclude={"overwrite"}))
    return _svc(ow).generate_table(spec, overwrite=body.overwrite)
