"""``orange template …``: official LaTeX templates of journals and conferences, in the user's own folder
(``docs/dev/WRITING.md`` §5a). Adding needs the files the publisher offers (a .zip or the unpacked folder): Orange
downloads none. ``add`` reads them on this computer and sends them to the local server, which builds a sample paper.

Exit codes: ``add`` and ``update --try`` 1 when the sample does not build (the template is kept, but no paper uses it).
"""

from __future__ import annotations

import base64
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.table import Table

from orange_cli import render
from orange_cli.commands.common import confirm
from orange_cli.commands.papers import issue_text, joined, note_text
from orange_cli.commands.papers import template_id as as_id
from orange_cli.sdk import OrangeApiError
from orange_cli.state import (
    AppState,
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    label,
    msg,
)

__all__ = ["template_app"]

template_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)


def _print_template(state: AppState, template: dict[str, Any], report: dict[str, Any] | None) -> None:
    """Whether the sample builds, what is in its PDF and what to look at."""
    state.text(msg("cli.template.head", name=render.s(template.get("name")), id=render.s(template.get("id"))), style="bold")
    if venues := template.get("venues"):
        state.text(msg("papers.template.venues", venues=", ".join(venues)))
    if report is None:
        state.text(msg("papers.template.by_hand"), style="dim")
        return
    trial = report.get("trial") or {}
    ready = template.get("state") == "ready"
    parts = {key: [msg(f"papers.template.part.{p}") for p in trial.get(key) or []] for key in ("found", "missing")}
    if ready:
        state.text(msg("papers.template.ok", pages=trial.get("pages") or 0, columns=str(trial.get("columns") or 1)), style="green")
        state.text(msg("papers.template.compare"))
    else:
        state.text(msg(f"papers.template.state.{template.get('state')}"), style="bold red")
        for error in trial.get("errors") or []:
            where = ":".join(render.s(error[k]) for k in ("file", "line") if error.get(k))
            state.text(": ".join(x for x in (where, issue_text(error), render.s(error.get("text") or "")) if x), style="red")
        if trial.get("undefined_citations"):
            state.text(msg("papers.template.citations", count=trial["undefined_citations"]), style="red")
        if trial.get("sample_text"):
            state.text(msg("papers.template.sample_text", items=joined(trial["sample_text"])), style="red")
        if trial.get("no_end"):
            state.text(msg("papers.template.no_end"), style="red")
        state.text(msg("papers.template.until"))
        key = "repair" if report.get("supported", True) else "unsupported"
        state.text(msg(f"papers.template.{key}", path=render.s(report.get("main"))))
    for key, names in parts.items():
        if names:
            state.text(msg(f"papers.template.{key}", items=joined(names)))
    if notes := report.get("notes"):
        state.text(msg("papers.template.look_at"), style="bold")
        for note in notes:
            state.text("· " + note_text(note))
    if unused := report.get("unused"):
        state.text(msg("papers.template.not_taken"), style="bold")
        for group in unused:
            files = [f for f in group.get("files") or []][:5]
            state.text("· " + msg(f"papers.template.unused.{group.get('why')}", items=joined(files, int(group.get("count") or 0) - len(files))))
    if report.get("licence"):
        state.text(msg("papers.template.licence", text=render.s(report["licence"])), style="dim")
    state.text(msg("papers.template.owner"), style="dim")


@template_app.command("add", cls=LocalizedCommand)
@cli_command
def template_add(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument()],
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    name: Annotated[str | None, typer.Option("--name")] = None,
    sample: Annotated[str | None, typer.Option("--sample")] = None,
    replace: Annotated[bool, typer.Option("--replace")] = False,
) -> None:
    from orange_core.papers import templatefiles

    state = get_state(ctx)
    path = path.expanduser().absolute()
    source = templatefiles.read_path(path)  # the same refusals as the server's, before anything is sent
    body: dict[str, Any] = {"name": path.name, "venue": venue, "title": name, "sample": sample, "replace": replace}
    if path.is_file() and path.stat().st_size <= templatefiles.MAX_UPLOAD_BYTES:
        body["content_base64"] = base64.b64encode(path.read_bytes()).decode("ascii")
    else:
        body["files"] = [
            {"path": rel, "content_base64": None if data is None else base64.b64encode(data).decode("ascii")}
            for rel, data in templatefiles.for_upload(source)
        ]
    state.note(msg("cli.template.trying"))
    try:
        result = state.ws_call(state.client().add_paper_template, body)
    except OrangeApiError as exc:
        if exc.code != "papers.template_choose_sample" or state.json_output:
            raise
        _print_samples(state, exc.details.get("candidates") or [])
        raise typer.Exit(1) from None
    template, report = result["template"], result.get("report")

    def show() -> None:
        state.text(msg("cli.template.added", id=template["id"]), style="green")
        _print_template(state, template, report)
        if template.get("state") == "ready":
            state.text(msg("cli.template.use_hint", id=template["id"]), style="dim")

    state.result(result, show)
    if template.get("state") != "ready":
        raise typer.Exit(1)


def _print_samples(state: AppState, candidates: list[dict[str, Any]]) -> None:
    state.text(msg("papers.template.samples"), style="bold")
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for key in ("papers.template.file", "papers.template.class", "papers.template.reference_style", "cli.template.col.note"):
        table.add_column(msg(key), overflow="fold")
    for c in candidates:
        options = f"[{c['options']}]" if c.get("options") else ""
        note = msg("papers.template.anonymous") if c.get("anonymous") else ""
        if not c.get("usable"):
            note = msg("papers.template.unusable", reason=render.s(c.get("reason")))
        table.add_row(*(render.cell(x) for x in (c.get("file"), f"{c.get('class')}{options}", c.get("bibliography") or "—", note)))
    state.print(table)
    state.text(msg("cli.template.sample_hint"), style="dim")


@template_app.command("list", cls=LocalizedCommand)
@cli_command
def template_list(ctx: typer.Context, template_id: Annotated[str | None, typer.Argument()] = None) -> None:
    state = get_state(ctx)
    client = state.client()
    if template_id is not None:
        found = state.ws_call(client.paper_template, as_id(state, template_id))
        state.result(found, lambda: _print_template(state, found["template"], found.get("report")))
        return
    rows = state.ws_call(client.paper_templates)

    def show() -> None:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        for key in ("id", "name", "venue", "language", "state", "from"):
            table.add_column(msg(f"cli.template.col.{key}"), overflow="fold")
        for r in rows:
            languages = [label(f"papers.language.{x}", x) for x in r.get("languages") or []]
            where = msg(f"papers.template.layer.{r.get('layer')}") + (msg("papers.template.hides") if r.get("hides_user_template") else "")
            tried = msg(f"papers.template.state.{r.get('state')}") if r.get("imported") else "—"
            cells = (r.get("id"), r.get("name"), ", ".join(r.get("venues") or []) or "—", ", ".join(languages), tried, where)
            table.add_row(*(render.cell(x) for x in cells))
        state.print(table)
        if not any(r.get("imported") for r in rows):
            state.text(msg("cli.template.none_hint"), style="dim")

    state.result({"items": rows}, show)


@template_app.command("update", cls=LocalizedCommand)
@cli_command
def template_update(
    ctx: typer.Context,
    template_id: Annotated[str, typer.Argument()],
    venue: Annotated[list[str] | None, typer.Option("--venue")] = None,
    no_venue: Annotated[bool, typer.Option("--no-venue")] = False,
    try_again: Annotated[bool, typer.Option("--try")] = False,
) -> None:
    if bool(venue) == no_venue and not (try_again and not venue):
        raise CliError("cli.template.nothing_to_update", "give --venue, --no-venue or --try", exit_code=2)
    state = get_state(ctx)
    client = state.client()
    template_id = as_id(state, template_id)
    if venue or no_venue:
        state.ws_call(client.set_paper_template_venues, template_id, venue or [])
    if try_again:
        state.note(msg("cli.template.trying"))
        result = state.ws_call(client.try_paper_template, template_id)
    else:
        result = state.ws_call(client.paper_template, template_id)
    state.result(result, lambda: _print_template(state, result["template"], result.get("report")))
    if try_again and result["template"].get("state") != "ready":
        raise typer.Exit(1)


def _named(template: dict[str, Any], template_id: str) -> str:
    """The id of a template with a Chinese name says nothing to the user."""
    name = render.s(template.get("name") or template_id)
    return name if name == template_id else f"{name} ({template_id})"


@template_app.command("remove", cls=LocalizedCommand)
@cli_command
def template_remove(
    ctx: typer.Context,
    template_id: Annotated[str, typer.Argument()],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    template_id = as_id(state, template_id)
    found = next((r for r in state.ws_call(state.client().paper_templates) if r.get("id") == template_id), {"layer": "user"})
    papers = ", ".join(found.get("papers") or []) if found.get("layer") == "user" else ""
    if found.get("layer") == "user" or found.get("hides_user_template"):  # any other one the server refuses
        confirm(state, msg("papers.template.confirm_remove", id=_named(found, template_id), papers=papers or "none"), yes=yes)
    result = state.ws_call(state.client().remove_paper_template, template_id)

    def show() -> None:
        state.text(msg("cli.template.removed", id=template_id), style="green")
        if papers := result.get("papers"):
            state.text(msg("papers.template.was_used", papers=", ".join(papers)), style="yellow")

    state.result({"id": template_id, **result}, show)
