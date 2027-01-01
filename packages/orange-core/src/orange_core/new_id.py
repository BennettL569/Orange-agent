"""Give a copied project folder a workspace id of its own (``orange workspace new-id``).

The id in ``orange.toml`` is copied with the folder. Orange keeps it with the folder on its list and refuses
the copy (:func:`orange_core.workspace.ensure_not_a_copy`), because jobs, the relocated cache, open web pages
and the CLI all find a project by its id. :func:`give_new_id` makes the copy a project of its own:

* the folder on the list keeps its id: it is refused here (:class:`WorkspaceIdListed`), as everything that
  is keyed by the id would lose its project;
* jobs that were active when the folder was copied become ``failed`` (``jobs.needs_restart``, as after an
  import), and their open questions are withdrawn: their runs belong to the original;
* the log gets ``workspace.id_changed``;
* a cache in Orange home goes along, or its chats are copied when another folder used it too
  (:func:`orange_core.cache_location.cache_under_new_id`). The result names the chats that stay elsewhere;
* ``orange.toml`` gets the new id last. When a step before that fails, the cache is put back and the folder
  keeps its id (:class:`WorkspaceNewIdFailed`). Repeating the command, also after the process was killed,
  finishes the change that the log already has;
* the new project is put on the list, which stays locked from the check to this entry.

Versions saved before the change carry the old id, so they cannot be rolled back to
(``snapshots.other_workspace``), as after an import with a new id.
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import filelock

from orange_core import __version__
from orange_core.archive import mark_active_jobs
from orange_core.cache_location import (
    cache_location,
    cache_under_new_id,
    has_chats,
    other_chats,
    relocated_to,
)
from orange_core.config import set_project_workspace_id
from orange_core.errors import ConflictError, OrangeError
from orange_core.events import Actor, EventLogLocked, NewEvent
from orange_core.workspace import (
    DuplicateWorkspaceId,
    Workspace,
    ensure_not_a_copy,
    folder_workspace_id,
    is_listed_at,
    open_workspace,
    relisting,
    same_folder,
)

__all__ = [
    "NewIdResult",
    "WorkspaceIdListed",
    "WorkspaceNewIdFailed",
    "ensure_id_not_listed",
    "give_new_id",
]


class WorkspaceIdListed(ConflictError):
    """The folder is the one on the list: its id stays (``details``: ``workspace_id``, ``path``)."""

    code = "workspace.id_listed"


class WorkspaceNewIdFailed(OrangeError):
    """The id could not be changed, and the folder keeps the one it has (``details``: ``path``, ``error``)."""

    code = "workspace.new_id_failed"
    http_status = 500


@dataclass
class NewIdResult:
    path: str
    name: str
    workspace_id: str
    from_workspace_id: str
    jobs_marked: list[str] = field(default_factory=list)
    """Jobs that were active in the copy and are now ``failed`` (``jobs.needs_restart``)."""
    chats_copied_from: str | None = None
    """The other folder that used the same cache in Orange home and keeps it; this one got a copy of the chats."""
    cache: str = ""
    """The cache folder that the project uses now."""
    has_chats: bool = True
    other_chats: list[dict[str, Any]] = field(default_factory=list)
    """Where chats from before are that did not come along (:class:`~orange_core.cache_location.OtherChats`)."""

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
    try:
        # state.db only mirrors the log. It is kept out of the way here: which cache the folder uses is
        # decided under the locks in _change_id, and opening it must not create or take over one before
        with tempfile.TemporaryDirectory(prefix="orange-new-id-", ignore_cleanup_errors=True) as scratch:
            ws = open_workspace(root, register=False, cache_root=Path(scratch))
            try:
                return _change_id(ws, actor or Actor.user("cli"))
            finally:
                ws.close()
    except (OSError, sqlite3.Error, filelock.Timeout, EventLogLocked) as exc:
        reason = (exc.strerror if isinstance(exc, OSError) else None) or str(exc)
        raise WorkspaceNewIdFailed(
            f"cannot give {root} a new workspace id: {reason}", details={"path": str(root), "error": reason}
        ) from exc


def _change_id(ws: Workspace, actor: Actor) -> NewIdResult:
    root, old = ws.root, ws.id
    with ws.transaction(), relisting() as enlist:
        ensure_id_not_listed(root, old)
        new, marked = _interrupted_change(ws) or (None, [])
        marked += mark_active_jobs(ws, actor=Actor.system("new_id"))
        if new is None:
            new = str(uuid.uuid4())
            ws.commit(
                NewEvent(
                    type="workspace.id_changed",
                    actor=actor,
                    subject=new,
                    data={
                        "workspace_id": new,
                        "from_workspace_id": old,
                        "jobs_marked": marked,
                        "orange_version": __version__,
                    },
                )
            )
        with cache_under_new_id(root, old, new) as copied_from:
            set_project_workspace_id(ws.paths.orange_toml, new)
        enlist(new, root, ws.name)
    cache = cache_location(root, new).path
    others = [chats.as_json() for chats in other_chats(root, old, cache)]
    return NewIdResult(
        str(root), ws.name, new, old, marked, copied_from, str(cache), has_chats(cache), others
    )


def _interrupted_change(ws: Workspace) -> tuple[str, list[str]] | None:
    """The new id and the jobs marked by an earlier try that logged the change but did not reach
    ``orange.toml``. ``None`` also when a copy made after that try has the id by now."""
    last = None
    for event in ws.events.effective_events():
        if event.type in ("workspace.initialized", "workspace.imported", "workspace.id_changed"):
            last = event
    if last is None or last.type != "workspace.id_changed" or last.data.get("from_workspace_id") != ws.id:
        return None
    new = str(last.data["workspace_id"])
    try:
        ensure_not_a_copy(new, ws.root)
    except DuplicateWorkspaceId:
        return None
    cache_of = relocated_to(new)
    if cache_of is not None and not same_folder(cache_of, ws.root):
        return None
    return new, list(last.data.get("jobs_marked") or [])
