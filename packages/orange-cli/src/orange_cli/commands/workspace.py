"""Registered workspaces: ``orange workspace list``, ``remove`` and ``new-id`` (an id of its own for a copy)."""

from __future__ import annotations

import shlex
from pathlib import Path
from typing import Annotated, Any

import typer
from orange_core.new_id import ensure_id_not_listed, give_new_id
from orange_core.paths import CACHE_DIR_NAME
from orange_core.workspace import (
    WorkspaceAmbiguous,
    WorkspaceNotFound,
    list_registered_workspaces,
    match_registered_workspace,
    same_folder,
    still_holds,
    workspace_home_cache,
)
from rich import box
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.commands.common import confirm, format_local_time
from orange_cli.state import (
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    msg,
    read_workspace_handle,
    workspace_around,
)

__all__ = ["workspace_app"]

workspace_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)


def _format_last_opened(value: str | None) -> str:
    return format_local_time(value, empty="—")


@workspace_app.command("list", cls=LocalizedCommand)
@cli_command
def workspace_list(ctx: typer.Context) -> None:
    """List workspaces registered on this computer (read locally; no server)."""
    state = get_state(ctx)
    rows: list[dict[str, Any]] = []
    for entry in list_registered_workspaces():
        cache = workspace_home_cache(entry.id)
        rows.append(
            {
                "id": entry.id,
                "name": entry.name or Path(entry.path).name,
                "path": entry.path,
                "missing": not entry.exists,
                "last_opened": entry.last_opened.isoformat() if entry.last_opened else None,
                "home_cache": str(cache) if cache is not None else None,
            }
        )

    def show() -> None:
        if not rows:
            state.text(msg("workspace.registry.empty"))
            return
        table = Table(box=box.SIMPLE, show_edge=False, pad_edge=False)
        table.add_column(msg("cli.col.name"), overflow="fold")
        table.add_column(msg("cli.workspace.col.path"), overflow="fold")
        table.add_column(msg("cli.col.id"), overflow="fold")
        table.add_column(msg("cli.workspace.col.state"))
        table.add_column(msg("cli.workspace.col.last_opened"))
        for row in rows:
            if row["missing"]:
                status = Text(msg("workspace.registry.missing"), style="yellow")
            else:
                status = Text(msg("cli.workspace.state.ok"), style="green")
            table.add_row(
                render.cell(row["name"]),
                render.cell(row["path"]),
                render.cell(row["id"]),
                status,
                _format_last_opened(row["last_opened"]),
            )
        state.print(table)

    state.result({"items": rows}, show)


@workspace_app.command("remove", cls=LocalizedCommand)
@cli_command
def workspace_remove(
    ctx: typer.Context,
    ref: Annotated[str, typer.Argument(metavar="REF")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Remove a workspace from Orange's list without touching any file in its folder."""
    state = get_state(ctx)
    try:
        entry = match_registered_workspace(ref)
    except WorkspaceNotFound:  # “no workspace there” is about a folder; REF was looked up in the list
        raise CliError("cli.workspace.not_listed", details={"ref": ref}) from None
    except WorkspaceAmbiguous as exc:  # localized text already holds the candidate list
        raise CliError(exc.code, exc.message, details=exc.details) from None
    name = entry.name or Path(entry.path).name
    was_present = entry.exists
    confirm_key = "cli.workspace.remove.confirm" if was_present else "cli.workspace.remove.confirm_missing"
    confirm(
        state,
        msg(confirm_key, name=name, path=entry.path),
        yes=yes,
        aborted_key="cli.workspace.remove.aborted",
    )
    result = state.client().remove_workspace(entry.id, path=entry.path, cancel_jobs=not was_present)

    def show() -> None:
        shown_name = str(result.get("name") or name)
        shown_path = str(result.get("path") or entry.path)
        state.text(msg("cli.workspace.remove.done", name=shown_name, path=shown_path), style="green")
        cancelled = [str(jid) for jid in (result.get("cancelled_jobs") or []) if jid]
        if cancelled:
            state.text(
                msg("cli.workspace.remove.cancelled_jobs", count=len(cancelled), ids=", ".join(cancelled)),
                style="yellow",
            )
        state.text(msg("cli.workspace.remove.files_kept"))
        reopen_key = (
            "cli.workspace.remove.reopen_missing" if result.get("missing") else "cli.workspace.remove.reopen"
        )
        # quoted: the hint holds a command to copy, and a folder name may have spaces
        state.text(msg(reopen_key, path=shlex.quote(shown_path)), style="dim")
        home_cache = result.get("home_cache")
        if home_cache:
            state.text(msg("cli.workspace.remove.home_cache", path=str(home_cache)), style="dim")

    state.result(result, show)


@workspace_app.command("new-id", cls=LocalizedCommand)
@cli_command
def workspace_new_id(
    ctx: typer.Context,
    folder: Annotated[Path | None, typer.Argument(metavar="[FOLDER]")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Give a copied project folder a workspace id of its own (local; the server refuses to open the copy)."""
    state = get_state(ctx)
    if folder is None:
        handle = state.require_workspace()
    else:
        root = workspace_around(folder)
        if root is None:
            raise CliError("cli.no_workspace", f"no workspace at {folder}", details={"path": str(folder)})
        handle = read_workspace_handle(root)
    ensure_id_not_listed(handle.root, handle.id)  # before the question
    original = next((w.path for w in list_registered_workspaces() if w.id == handle.id and w.exists), None)
    question = "cli.workspace.new_id.confirm" if original else "cli.workspace.new_id.confirm_alone"
    confirm(
        state,
        msg(question, name=handle.name, path=str(handle.root), original=original),
        yes=yes,
        aborted_key="cli.workspace.new_id.aborted",
    )
    result = give_new_id(handle.root)

    def show() -> None:
        state.text(
            msg("cli.workspace.new_id.done", name=result.name, path=result.path, id=result.workspace_id),
            style="green",
        )
        if result.jobs_marked:
            ids = ", ".join(result.jobs_marked)
            state.text(
                msg("cli.workspace.new_id.jobs_marked", count=len(result.jobs_marked), ids=ids),
                style="yellow",
            )
        other = result.chats_copied_from or result.chats_left_with
        if other:
            if result.chats_left_with:
                key = "chats_left_own" if Path(result.path, CACHE_DIR_NAME).is_dir() else "chats_left"
            elif same_folder(other, result.path):  # another folder was in this place before
                key = "chats_copied_replaced"
            else:
                there = still_holds(other, result.from_workspace_id)
                key = "chats_copied" if there else "chats_copied_missing"
            cache = workspace_home_cache(result.from_workspace_id)
            names = {"name": result.name, "path": result.path, "other": other, "cache": str(cache)}
            state.text(msg(f"cli.workspace.new_id.{key}", **names), style="dim")
        if any(w.name == result.name and w.id != result.workspace_id for w in list_registered_workspaces()):
            state.text(
                msg("cli.workspace.new_id.same_name", name=result.name, path=result.path), style="dim"
            )

    state.result(result.as_json(), show)
