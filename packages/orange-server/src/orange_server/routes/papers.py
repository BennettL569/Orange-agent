"""Writing packages (plan M1a node 2: the writing stage first only exports a writing package).

* ``POST …/papers:pack`` ``{points: [P0007, …], venue?, out?, zip?}`` → 201 ``{name, path, zip,
  files, bytes, in_workspace, download?, manifest, warnings}``. Builds the package of the points
  (``orange_core.papers``) and writes it to ``out`` — an absolute path on this machine chosen by the
  (authenticated) user; an existing folder receives the package inside it — or, by default, to
  ``papers/packs/`` in the workspace (git-ignored). Unknown points → 404 ``point.not_found``; points
  that did not pass verification are packed with a ``point_not_verified`` warning. Nothing is ever
  overwritten (409 ``papers.destination_exists``). ``download`` is the API path of a zip in
  ``papers/packs/`` (for the browser). ``relative_path`` is the package's path in the workspace as
  the user sees it (``papers/packs/<name>``), also when ``papers/`` or ``papers/packs/`` is a link to
  a folder elsewhere (another disk): the package is then written through the link, ``in_workspace``
  stays true and the download works, because that folder is the workspace's own packs folder.
* ``GET …/papers/packs/{name}`` → a zip from ``papers/packs/`` as a download (name checked, no links,
  real-path containment).

Warnings are codes (``papers.warning.<code>``); clients localize them.
"""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Body
from fastapi.responses import FileResponse
from orange_core.papers import MAX_POINTS, export_writing_pack, find_pack, packs_dir
from pydantic import BaseModel, Field

from orange_server.routes import LocalPath, WorkspaceDep

router = APIRouter(tags=["papers"])


class PackRequest(BaseModel):
    points: list[Annotated[str, Field(min_length=1, max_length=16)]] = Field(
        min_length=1, max_length=MAX_POINTS, description="Research points (P0007 …)"
    )
    venue: str | None = Field(default=None, max_length=128, description="Venue or tier profile id")
    out: LocalPath | None = Field(
        default=None, description="Absolute destination (folder or file); default papers/packs/"
    )
    zip: bool = Field(default=False, description="Write one .zip file instead of a folder")


@router.post("/workspaces/{ws}/papers:pack", status_code=201)
def create_pack(ow: WorkspaceDep, body: Annotated[PackRequest, Body()]) -> dict[str, Any]:
    """Export a writing package (see the module docstring)."""
    pack, result = export_writing_pack(
        ow.workspace, body.points, venue=body.venue or None, out=body.out, as_zip=body.zip, venues=ow.venues
    )
    packs = packs_dir(ow.workspace)
    in_workspace = result.path.parent == packs.resolve()
    out: dict[str, Any] = {
        "name": result.path.name,
        "path": str(result.path),
        "zip": result.zip,
        "files": result.files,
        "bytes": result.bytes,
        "in_workspace": in_workspace,
        "manifest": pack.manifest.model_dump(mode="json", exclude_none=True),
        "warnings": [w.model_dump(mode="json", exclude_none=True) for w in pack.manifest.warnings],
    }
    if in_workspace:
        # the logical path (``papers/packs/<name>``), not the resolved one: a linked packs folder
        # resolves outside the workspace root
        try:
            out["relative_path"] = (packs.relative_to(ow.workspace.root) / result.path.name).as_posix()
        except ValueError:
            pass
        if result.zip:
            out["download"] = f"/api/workspaces/{ow.id}/papers/packs/{result.path.name}"
    return out


@router.get("/workspaces/{ws}/papers/packs/{name}")
def download_pack(ow: WorkspaceDep, name: str) -> FileResponse:
    """A zip writing package of ``papers/packs/`` (404 ``papers.pack_not_found`` otherwise)."""
    path = find_pack(ow.workspace, name)
    return FileResponse(path, media_type="application/zip", filename=path.name)
