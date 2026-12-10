"""The dataset registry of a workspace (plan §5.10 "数据集登记", ``docs/dev/COMPUTE.md`` §11).

* ``GET …/datasets`` → ``{items: [Dataset + status (ok | changed | unchecked | missing)], manifest: <manifest status>,
  runs_data_differs: [run ids whose recorded data manifest is not the current one]}``
* ``GET …/datasets/{did}`` → the dataset plus its status
* ``POST …/datasets:import`` ``{path, name, kind?, source?, license?, version?, description?, citation?}`` →
  201 ``{dataset, warnings}``. ``path`` is a file or folder on this machine chosen by the (authenticated)
  user, absolute or starting with ``~``; it is copied into ``data/<kind>/<slug>/`` (links that leave it
  refused, at most 100 000 files / 64 GiB, free space checked first). Clients use no read timeout.
* ``POST …/datasets`` ``{path, name, …}`` → 201 ``{dataset, warnings}``: registers a file or folder already
  under ``data/raw/`` or ``data/processed/`` (workspace-relative; links refused).
* ``PATCH …/datasets/{did}`` ``{revision?, name?, source?, license?, version?, description?, citation?}`` →
  the dataset (a stale ``revision`` → 409 ``conflict``)
* ``POST …/datasets/{did}/rehash`` → ``{dataset, changed}``
* ``DELETE …/datasets/{did}`` → 204 (unregistered; the files stay)
* ``GET …/data/manifest`` → the manifest status; ``POST …/data/manifest`` → regenerates
  ``data/MANIFEST.sha256`` and ``data/DATASHEET.md``, then the status.
* ``POST …/data/manifest:check`` → hashes every file below ``data/`` the hash cache cannot vouch for
  (``unchecked`` after copying the workspace to another computer), then the manifest status; writes no
  workspace state. Clients use no read timeout (it reads the files).

The reads (``GET``) never read a data file: a file never hashed on this computer is ``unchecked`` (a dataset's
``status`` too), so a read cannot turn into hashing tens of GB.

Bodies forbid unknown fields. Errors name paths, never file contents.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Body, Response
from orange_core.datasets.model import (
    CITATION_MAX,
    DESCRIPTION_MAX,
    LICENSE_MAX,
    NAME_MAX,
    SOURCE_MAX,
    VERSION_MAX,
)
from pydantic import BaseModel, ConfigDict, Field

from orange_server.routes import ActorDep, LocalPath, WorkspaceDep, items

router = APIRouter(tags=["datasets"])


class _Meta(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=NAME_MAX, description="Name of the dataset")
    source: str = Field(
        default="", max_length=SOURCE_MAX, description="Where the data come from (URL, DOI, text)"
    )
    license: str = Field(
        default="", max_length=LICENSE_MAX, description="SPDX id or free text; empty = unknown"
    )
    version: str = Field(default="", max_length=VERSION_MAX)
    description: str = Field(default="", max_length=DESCRIPTION_MAX)
    citation: str = Field(default="", max_length=CITATION_MAX, description="DOI or citekey")

    def meta(self) -> dict[str, str]:
        return self.model_dump(include={"name", "source", "license", "version", "description", "citation"})


class ImportDatasetRequest(_Meta):
    path: LocalPath = Field(description="Absolute path (or ~) of a file or folder on this computer")
    kind: Literal["raw", "processed"] = "raw"


class RegisterDatasetRequest(_Meta):
    path: str = Field(
        min_length=1,
        max_length=4096,
        description="Workspace-relative path under data/raw/ or data/processed/",
    )


class UpdateDatasetRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    revision: int | None = Field(default=None, ge=0, description="Revision the client last saw (stale → 409)")
    name: str | None = Field(default=None, min_length=1, max_length=NAME_MAX)
    source: str | None = Field(default=None, max_length=SOURCE_MAX)
    license: str | None = Field(default=None, max_length=LICENSE_MAX)
    version: str | None = Field(default=None, max_length=VERSION_MAX)
    description: str | None = Field(default=None, max_length=DESCRIPTION_MAX)
    citation: str | None = Field(default=None, max_length=CITATION_MAX)


@router.get("/workspaces/{ws}/datasets")
def list_datasets(ow: WorkspaceDep) -> dict[str, Any]:
    svc = ow.datasets
    return items(
        svc.list_with_status(),
        manifest=svc.manifest_status(),
        runs_data_differs=ow.experiments.runs_data_differs(),
    )


@router.get("/workspaces/{ws}/datasets/{did}")
def get_dataset(ow: WorkspaceDep, did: str) -> dict[str, Any]:
    ds = ow.datasets.get(did)
    return {**ds.as_json(), **ow.datasets.status(ds)}


@router.post("/workspaces/{ws}/datasets:import", status_code=201)
def import_dataset(
    ow: WorkspaceDep, actor: ActorDep, body: Annotated[ImportDatasetRequest, Body()]
) -> dict[str, Any]:
    """Copy a file or folder of this computer into ``data/`` (see the module docstring)."""
    outcome = ow.datasets.import_dataset(body.path, body.meta(), kind=body.kind, actor=actor)
    return outcome.as_json(ow.datasets.status(outcome.dataset))


@router.post("/workspaces/{ws}/datasets", status_code=201)
def register_dataset(
    ow: WorkspaceDep, actor: ActorDep, body: Annotated[RegisterDatasetRequest, Body()]
) -> dict[str, Any]:
    """Register files already under ``data/raw/`` or ``data/processed/``."""
    outcome = ow.datasets.register(body.path, body.meta(), actor=actor)
    return outcome.as_json(ow.datasets.status(outcome.dataset))


@router.patch("/workspaces/{ws}/datasets/{did}")
def update_dataset(
    ow: WorkspaceDep, actor: ActorDep, did: str, body: Annotated[UpdateDatasetRequest, Body()]
) -> dict[str, Any]:
    changes = body.model_dump(exclude={"revision"}, exclude_none=True)
    ds = ow.datasets.update(did, changes, expected_revision=body.revision, actor=actor)
    return {**ds.as_json(), **ow.datasets.status(ds)}


@router.post("/workspaces/{ws}/datasets/{did}/rehash")
def rehash_dataset(ow: WorkspaceDep, actor: ActorDep, did: str) -> dict[str, Any]:
    ds, changed = ow.datasets.rehash(did, actor=actor)
    return {"dataset": {**ds.as_json(), **ow.datasets.status(ds)}, "changed": changed}


@router.delete("/workspaces/{ws}/datasets/{did}", status_code=204)
def remove_dataset(ow: WorkspaceDep, actor: ActorDep, did: str) -> Response:
    ow.datasets.remove(did, actor=actor)
    return Response(status_code=204)


@router.get("/workspaces/{ws}/data/manifest")
def get_manifest(ow: WorkspaceDep) -> dict[str, Any]:
    return ow.datasets.manifest_status()


@router.post("/workspaces/{ws}/data/manifest")
def refresh_manifest(ow: WorkspaceDep) -> dict[str, Any]:
    return ow.datasets.refresh_manifest()


@router.post("/workspaces/{ws}/data/manifest:check")
def check_data_files(ow: WorkspaceDep) -> dict[str, Any]:
    """Hash the files the hash cache cannot vouch for (see the module docstring)."""
    return ow.datasets.check_files()
