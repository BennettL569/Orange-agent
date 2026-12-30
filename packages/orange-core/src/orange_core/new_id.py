"""Give a copied project folder a workspace id of its own (``orange workspace new-id``).

The id in ``orange.toml`` is copied with the folder. Orange keeps it with the folder on its list and refuses
the copy (:func:`orange_core.workspace.ensure_not_a_copy`), because jobs, the relocated cache, open web pages
and the CLI all find a project by its id. :func:`give_new_id` makes the copy a project of its own:

* the folder on the list keeps its id: it is refused here (:class:`WorkspaceIdListed`), as everything that
  is keyed by the id would lose its project;
* jobs that were active when the folder was copied become ``failed`` (``jobs.needs_restart``, as after an
  import): their runs belong to the original;
* the log gets ``workspace.id_changed``, and ``orange.toml`` the new id, in this order: when Orange is
  interrupted in between, the folder still has the old id, is still refused, and the command can be repeated;
* the new project is put on the list, which stays locked from the check to this entry: a server that opens the
  copy at the same moment either lists it first (and the new id is refused) or finds the new id. The original is not opened, read or changed, and a cache it keeps
  under ``~/.orange/workspaces/<id>/`` stays with it, also while its folder is not there.

Versions saved before the change carry the old id, so they cannot be rolled back to
(``snapshots.other_workspace``), as after an import with a new id.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from orange_core import __version__
from orange_core.archive import mark_active_jobs
from orange_core.config import set_project_workspace_id
from orange_core.errors import ConflictError
from orange_core.events import Actor, NewEvent
from orange_core.workspace import folder_workspace_id, is_listed_at, open_workspace, relisting

__all__ = ["NewIdResult", "WorkspaceIdListed", "ensure_id_not_listed", "give_new_id"]


class WorkspaceIdListed(ConflictError):
    """The folder is the one on the list: its id stays (``details``: ``workspace_id``, ``path``)."""

    code = "workspace.id_listed"


@dataclass
class NewIdResult:
    path: str
    name: str
    workspace_id: str
    from_workspace_id: str
    jobs_marked: list[str] = field(default_factory=list)
    """Jobs that were active in the copy and are now ``failed`` (``jobs.needs_restart``)."""

    def as_json(self) -> dict[str, Any]:
        return asdict(self)


def ensure_id_not_listed(root: Path, workspace_id: str) -> None:
    """Raise :class:`WorkspaceIdListed` when the list has ``workspace_id`` at this very folder."""
    if is_listed_at(workspace_id, root):
        raise WorkspaceIdListed(
            f"{root} is the folder on Orange's list for this workspace id",
            details={"workspace_id": workspace_id, "path": str(root)},
        )


def give_new_id(folder: str | os.PathLike[str], *, actor: Actor | None = None) -> NewIdResult:
    """Give the workspace in ``folder`` a new id and register it (see the module docstring)."""
    root = Path(folder).expanduser().resolve()
    listed = folder_workspace_id(root)
    if listed is not None:  # before anything is created in the folder
        ensure_id_not_listed(root, listed)
    ws = open_workspace(root, register=False, home_cache=False)
    try:
        old, name, new = ws.id, ws.name, str(uuid.uuid4())
        with ws.transaction(), relisting(new, root, name):
            ensure_id_not_listed(root, old)
            marked = mark_active_jobs(ws, actor=Actor.system("new_id"))
            ws.commit(
                NewEvent(
                    type="workspace.id_changed",
                    actor=actor or Actor.user("cli"),
                    subject=new,
                    data={
                        "workspace_id": new,
                        "from_workspace_id": old,
                        "jobs_marked": marked,
                        "orange_version": __version__,
                    },
                )
            )
            set_project_workspace_id(ws.paths.orange_toml, new)
    finally:
        ws.close()
    return NewIdResult(str(root), name, new, old, marked)
