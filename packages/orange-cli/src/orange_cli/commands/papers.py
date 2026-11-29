"""``orange paper pack``: export a writing package (plan M1a node 2). Everything goes through the
HTTP SDK; the server builds the package and writes it to ``--out`` (an absolute path on this
machine) or to the workspace's ``papers/packs/``."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import typer

from orange_cli import render
from orange_cli.commands.common import normalize_id
from orange_cli.state import LocalizedCommand, LocalizedGroup, cli_command, get_state, label, msg

__all__ = ["paper_app", "warning_message"]

paper_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)


def warning_message(warning: dict[str, Any]) -> str:
    """Localized text of a writing-package warning (``papers.warning.<code>``)."""
    code = render.s(warning.get("code"))
    detail = render.s(warning.get("detail")) if warning.get("detail") else ""
    if code == "point_not_verified" and detail:
        detail = label(f"points.status.{detail}", detail)
    return msg(
        f"papers.warning.{code}",
        point_id=render.s(warning.get("point_id")) if warning.get("point_id") else "",
        detail=detail,
    )


@paper_app.command("pack", cls=LocalizedCommand)
@cli_command
def paper_pack(
    ctx: typer.Context,
    points: Annotated[list[str], typer.Argument()],
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    out: Annotated[Path | None, typer.Option("--out", "-o")] = None,
    zip_file: Annotated[bool, typer.Option("--zip")] = False,
) -> None:
    state = get_state(ctx)
    ids = list(dict.fromkeys(normalize_id(p, "P") for p in points))
    dest = out.expanduser().absolute() if out is not None else None
    result = state.ws_call(state.client().export_pack, ids, venue=venue, out=dest, zip_file=zip_file)

    def show() -> None:
        manifest = result.get("manifest") if isinstance(result.get("manifest"), dict) else {}
        shown = result.get("relative_path") or result.get("path")
        key = "cli.paper.packed_zip" if result.get("zip") else "cli.paper.packed"
        state.text(msg(key, path=render.s(shown), count=len(ids)), style="green")
        refs = manifest.get("references") if isinstance(manifest.get("references"), dict) else {}
        runs = manifest.get("runs") if isinstance(manifest.get("runs"), dict) else {}
        venue_info = manifest.get("venue") if isinstance(manifest.get("venue"), dict) else None
        state.text(
            msg(
                "cli.paper.contents",
                files=int(result.get("files") or 0),
                references=len(refs.get("included") or []),
                runs=len(runs.get("included") or []),
                venue=render.s(venue_info.get("id")) if venue_info else msg("papers.readme.no_venue"),
            ),
            style="dim",
        )
        for warning in result.get("warnings") or []:
            if isinstance(warning, dict):
                state.text("⚠ " + warning_message(warning), style="yellow")
        state.text(msg("cli.paper.next_hint"), style="dim")

    state.result(result, show)
