"""``orange chat``: the shared chat sessions from the terminal (plan §5.1, §6 M1).

The interactive terminal chat is M2; these commands only make the server-held conversations visible:
list them, read a transcript, rename and delete. They talk to the server only over HTTP
(:mod:`orange_cli.sdk`), like every other non-maintenance command. Pending questions and approvals
are answered in the web chat (the terminal transcript says so).
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any

import typer
from rich.table import Table

from orange_cli import render
from orange_cli.commands.common import confirm
from orange_cli.state import (
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    msg,
)

__all__ = ["chat_app"]

chat_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

#: A tool result longer than this is clipped in the transcript (the web chat shows it in full).
_RESULT_CLIP = 500


def _text_of(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(p.get("text", "")) for p in content if isinstance(p, dict) and p.get("text"))
    return ""


def _when(value: Any) -> str:
    """An ISO timestamp (trailing ``Z`` accepted) in local time, ``%Y-%m-%d %H:%M``."""
    text = str(value or "")
    if not text:
        return ""
    try:
        moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return text[:16].replace("T", " ")
    return moment.astimezone().strftime("%Y-%m-%d %H:%M")


@chat_app.command("list", cls=LocalizedCommand)
@cli_command
def chat_list(
    ctx: typer.Context,
    limit: Annotated[int, typer.Option("--limit", min=1, max=200)] = 50,
) -> None:
    state = get_state(ctx)
    items = state.ws_call(lambda ws: state.client().list_conversations(ws, limit=limit))
    items = [i for i in items if isinstance(i, dict)]

    def show() -> None:
        if not items:
            state.text(msg("cli.chat.none"), style="yellow")
            return
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column(msg("cli.col.id"), overflow="fold")
        table.add_column(msg("cli.chat.col.title"), overflow="fold", ratio=3)
        table.add_column(msg("cli.chat.col.updated"))
        table.add_column(msg("cli.chat.col.pending"), justify="center")
        for item in items:
            title = item.get("title") or msg("cli.chat.untitled")
            pending = render.check_mark(bool(item.get("pending"))) if item.get("pending") else render.cell("")
            table.add_row(
                render.cell(item.get("id")),
                render.cell(title),
                render.cell(_when(item.get("updated_at"))),
                pending,
            )
        state.print(table)

    state.result({"items": items}, show)


@chat_app.command("show", cls=LocalizedCommand)
@cli_command
def chat_show(
    ctx: typer.Context,
    conversation_id: Annotated[str, typer.Argument(metavar="ID")],
) -> None:
    state = get_state(ctx)
    view = state.ws_call(lambda ws: state.client().get_conversation(ws, conversation_id))

    def show() -> None:
        title = view.get("title") or msg("cli.chat.untitled")
        state.text(msg("cli.chat.show_title", title=title, id=conversation_id), style="bold")
        for message in view.get("messages") or []:
            if not isinstance(message, dict):
                continue
            role = message.get("role")
            if role == "user":
                state.text(f"{msg('cli.chat.role_user')}: {_text_of(message.get('content'))}")
            elif role == "assistant":
                text = _text_of(message.get("content"))
                if text:
                    state.text(f"{msg('cli.chat.role_assistant')}: {text}")
                for call in message.get("toolCalls") or []:
                    function = call.get("function") or {}
                    state.text(f"  {function.get('name', '')}({function.get('arguments', '')})", style="dim")
            elif role == "tool":
                content = _text_of(message.get("content"))
                clipped = content[:_RESULT_CLIP] + ("…" if len(content) > _RESULT_CLIP else "")
                state.text(f"{msg('cli.chat.role_tool')}: {clipped}", style="dim")
        state.text(msg("cli.chat.pending_note"), style="yellow")

    state.result(view, show)


@chat_app.command("rename", cls=LocalizedCommand)
@cli_command
def chat_rename(
    ctx: typer.Context,
    conversation_id: Annotated[str, typer.Argument(metavar="ID")],
    title: Annotated[str, typer.Argument(metavar="TITLE")],
) -> None:
    state = get_state(ctx)
    summary = state.ws_call(lambda ws: state.client().rename_conversation(ws, conversation_id, title))
    state.result(
        summary,
        lambda: state.text(msg("cli.chat.renamed", title=summary.get("title") or ""), style="green"),
    )


@chat_app.command("delete", cls=LocalizedCommand)
@cli_command
def chat_delete(
    ctx: typer.Context,
    conversation_id: Annotated[str, typer.Argument(metavar="ID")],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    confirm(
        state,
        msg("cli.chat.delete_confirm", id=conversation_id),
        yes=yes,
        aborted_key="cli.chat.delete_aborted",
    )
    state.ws_call(lambda ws: state.client().delete_conversation(ws, conversation_id))
    state.result(
        {"deleted": True, "id": conversation_id},
        lambda: state.text(msg("cli.chat.deleted", id=conversation_id), style="green"),
    )
