"""Reproduction packages (plan §5.10 "导出复现包"; ``docs/dev/COMPUTE.md`` §12).

* ``POST …/repro`` ``{paper?, runs?, out?, zip?, include_code?, include_plan?}`` → 201 ``{name, path,
  relative_path?, zip, files, bytes, in_workspace, manifest (summary), warnings, download?}``. Default
  destination ``results/repro/`` (git-ignored); ``out`` is an absolute folder or file on this computer. Never
  overwrites (409 ``repro.destination_exists``); nothing to export → 422 ``repro.nothing_to_export``.
* ``GET …/repro/{name}`` → a zip package of ``results/repro/`` (404 ``repro.not_found`` otherwise).
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse
from orange_core.repro import export_repro, find_repro, repro_dir
from pydantic import BaseModel, ConfigDict, Field

from orange_server.routes import LocalPath, WorkspaceDep

router = APIRouter(tags=["repro"])


class ReproRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paper: str | None = Field(default=None, max_length=16, description="Paper id (W0001)")
    runs: list[Annotated[str, Field(min_length=1, max_length=16)]] = Field(
        default_factory=list, max_length=200
    )
    out: LocalPath | None = Field(default=None, description="Absolute destination; default results/repro/")
    zip: bool = Field(default=True, description="One .zip file (default) instead of a folder")
    include_code: bool = Field(default=True, description="Include git snapshots of the experiments' code")
    include_plan: bool = Field(
        default=True, description="Include the experiment plans (contract.yaml: hypothesis, notes, budget)"
    )


@router.post("/workspaces/{ws}/repro", status_code=201)
def create_repro(ow: WorkspaceDep, body: Annotated[ReproRequest, Body()]) -> dict[str, Any]:
    pkg, result = export_repro(
        ow.workspace, paper=body.paper or None, runs=body.runs, out=body.out, as_zip=body.zip,
        include_code=body.include_code, include_plan=body.include_plan,
    )  # fmt: skip
    folder = repro_dir(ow.workspace)
    in_workspace = result.path.parent == folder.resolve()
    manifest = pkg.manifest
    out: dict[str, Any] = {
        "name": result.path.name,
        "path": str(result.path),
        "zip": result.zip,
        "files": result.files,
        "bytes": result.bytes,
        "in_workspace": in_workspace,
        "manifest": {
            "scope": manifest.scope.model_dump(mode="json", exclude_none=True),
            "runs": [r.id for r in manifest.runs],
            "values": len(manifest.values),
            "figures": len(manifest.figures),
            "tables": len(manifest.tables),
            "datasets": manifest.datasets,
            "excluded": [e.model_dump(mode="json") for e in manifest.excluded],
        },
        "warnings": pkg.warnings,
    }
    if in_workspace:
        try:
            out["relative_path"] = (folder.relative_to(ow.workspace.root) / result.path.name).as_posix()
        except ValueError:
            pass
        if result.zip:
            out["download"] = f"/api/workspaces/{ow.id}/repro/{result.path.name}"
    return out


@router.get("/workspaces/{ws}/repro/{name}")
def download_repro(ow: WorkspaceDep, name: str) -> FileResponse:
    path = find_repro(ow.workspace, name)
    return FileResponse(path, media_type="application/zip", filename=path.name)
