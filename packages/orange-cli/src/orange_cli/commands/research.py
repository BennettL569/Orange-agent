"""Research commands: ``direction``, ``explore``, ``point``, ``inbox``, ``answer``."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from types import SimpleNamespace
from typing import Annotated, Any

import typer
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.commands.common import (
    confirm,
    currency_info,
    edit_text,
    latest_job,
    normalize_id,
    parse_selection,
)
from orange_cli.progress import JobView, event_job_id, render_job_line, render_job_panel
from orange_cli.sdk import OrangeClient
from orange_cli.state import AppState, CliError, cli_command, get_state, label, msg

__all__ = ["answer_cmd", "direction_app", "explore_app", "inbox_cmd", "point_app"]

direction_app = typer.Typer(no_args_is_help=True)
explore_app = typer.Typer(no_args_is_help=True)
point_app = typer.Typer(no_args_is_help=True)


class Depth(StrEnum):
    quick = "quick"
    standard = "standard"
    deep = "deep"


class Origin(StrEnum):
    agent = "agent"
    user = "user"


class SortKey(StrEnum):
    default = "default"
    id = "id"
    score = "score"
    status = "status"
    cost = "cost"
    updated = "updated"


# ============================================================================================
# direction
# ============================================================================================

CHECKLIST_ITEMS = ("domain", "problem", "method", "data", "metric", "compute")


def _checklist(direction: dict[str, Any]) -> list[dict[str, Any]]:
    raw = direction.get("checklist")
    if isinstance(raw, dict):  # {"domain": {"present": .., "value": ..}, ...}
        return [{"item": k, **(v if isinstance(v, dict) else {"present": bool(v)})} for k, v in raw.items()]
    return [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []


def _subdirections(direction: dict[str, Any]) -> list[dict[str, Any]]:
    raw = direction.get("subdirections")
    return [d for d in raw if isinstance(d, dict)] if isinstance(raw, list) else []


def _render_direction(state: AppState, direction: dict[str, Any]) -> None:
    text = str(direction.get("text") or "").strip()
    if not text:
        state.text(msg("cli.direction.empty"), style="yellow")
        return
    title = msg("cli.direction.title", revision=direction.get("revision", 0))
    kind = direction.get("kind")
    if kind:
        title += " · " + label(f"cli.direction.kind.{kind}", str(kind))
    state.print(Panel(Text(text), title=title, title_align="left"))
    checklist = _checklist(direction)
    if checklist:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column(msg("cli.direction.col.item"))
        table.add_column("", justify="center")
        table.add_column(msg("cli.direction.col.value"), overflow="fold")
        for entry in checklist:
            item = str(entry.get("item") or "")
            table.add_row(
                label(f"cli.direction.item.{item}", item),
                render.check_mark(bool(entry.get("present"))),
                render.s(entry.get("value")),
            )
        state.print(Text(msg("cli.direction.checklist"), style="bold underline"))
        state.print(table)
    subs = _subdirections(direction)
    if subs:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column("#", justify="right")
        table.add_column("", justify="center")
        table.add_column(msg("cli.col.title"), overflow="fold", ratio=3)
        table.add_column(msg("cli.direction.col.heat"))
        table.add_column(msg("cli.direction.col.competition"))
        table.add_column(msg("cli.direction.col.compute"))
        table.add_column(msg("cli.direction.col.venue_match"))
        for i, sub in enumerate(subs, start=1):
            table.add_row(
                str(i),
                Text("■", style="green") if sub.get("selected") else Text("□", style="dim"),
                render.s(sub.get("title")),
                render.s(sub.get("heat")),
                render.s(sub.get("competition")),
                render.s(sub.get("compute") or sub.get("compute_need")),
                render.s(sub.get("venue_match")),
            )
        state.print(Text(""))
        state.print(Text(msg("cli.direction.subdirections"), style="bold underline"))
        state.print(table)
        if not any(sub.get("selected") for sub in subs):
            state.text(msg("cli.direction.select_hint"), style="dim")


@direction_app.command("set")
@cli_command
def direction_set(
    ctx: typer.Context,
    text: Annotated[str | None, typer.Argument()] = None,
    file: Annotated[Path | None, typer.Option("--file", "-f")] = None,
    edit: Annotated[bool, typer.Option("--edit", "-e")] = False,
) -> None:
    state = get_state(ctx)
    sources = sum(x for x in (text is not None, file is not None, edit))
    if sources != 1:
        raise CliError("cli.direction.one_source", "give the text, --file or --edit (exactly one)")
    client = state.client()
    current = state.ws_call(client.get_direction)
    revision = int(current.get("revision") or 0) if isinstance(current, dict) else 0
    if file is not None:
        if str(file) == "-":
            new_text = typer.get_text_stream("stdin").read()
        else:
            try:
                new_text = file.expanduser().read_text(encoding="utf-8")
            except OSError as exc:
                raise CliError("cli.file_unreadable", str(exc), details={"path": str(file)}) from exc
    elif edit:
        edited = edit_text(str(current.get("text") or "") if isinstance(current, dict) else "")
        if edited is None:
            state.text(msg("cli.direction.unchanged"))
            state.result({"changed": False, "direction": current})
            return
        new_text = edited
    else:
        new_text = text or ""
    if not new_text.strip():
        raise CliError("cli.direction.empty_text", "the research direction is empty")
    result = state.ws_call(client.put_direction, new_text, revision)

    def show() -> None:
        state.text(msg("cli.direction.saved", revision=result.get("revision", revision + 1)), style="green")
        state.text(msg("cli.direction.next_hint"), style="dim")

    state.result(result, show)


@direction_app.command("show")
@cli_command
def direction_show(ctx: typer.Context) -> None:
    state = get_state(ctx)
    direction = state.ws_call(state.client().get_direction)
    state.result(direction, lambda: _render_direction(state, direction))


@direction_app.command("scan")
@cli_command
def direction_scan(ctx: typer.Context) -> None:
    state = get_state(ctx)
    job = state.ws_call(state.client().scan_direction)

    def show() -> None:
        state.text(msg("cli.direction.scan_started", id=job.get("id", "?")), style="green")
        state.text(msg("cli.direction.scan_hint", id=job.get("id", "?")), style="dim")

    state.result(job, show)


@direction_app.command("select")
@cli_command
def direction_select(ctx: typer.Context, selection: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    client = state.client()
    direction = state.ws_call(client.get_direction)
    subs = _subdirections(direction)
    if not subs:
        raise CliError("cli.direction.no_subdirections", "no sub-directions yet; run `orange direction scan`")
    chosen: list[dict[str, Any]] = []
    for token in parse_selection(selection):
        if token.isdigit():
            index = int(token)
            if not 1 <= index <= len(subs):
                raise CliError(
                    "cli.direction.bad_index",
                    f"no sub-direction {index}",
                    details={"index": index, "count": len(subs)},
                )
            sub = subs[index - 1]
        else:
            match = [d for d in subs if d.get("id") == token]
            if not match:
                raise CliError("cli.direction.bad_id", f"no sub-direction {token}", details={"id": token})
            sub = match[0]
        if sub not in chosen:
            chosen.append(sub)
    if not chosen:
        raise CliError(
            "cli.direction.bad_index", "nothing selected", details={"index": selection, "count": len(subs)}
        )
    ids = [str(sub.get("id")) for sub in chosen]
    result = state.ws_call(client.select_subdirections, ids, int(direction.get("revision") or 0))

    def show() -> None:
        state.text(msg("cli.direction.selected", count=len(chosen)), style="green")
        for sub in chosen:
            state.text(f"  • {render.s(sub.get('title'))}")

    state.result(result, show)


# ============================================================================================
# explore
# ============================================================================================


def _pick_job(state: AppState, client: OrangeClient, job: str | None, *, active_only: bool) -> dict[str, Any]:
    if job:
        return state.ws_call(client.get_job, normalize_id(job, "J"))
    found = latest_job(state.ws_call(client.list_jobs, "explore"), active_only=active_only)
    if found is None:
        raise CliError(
            "cli.explore.no_active_job" if active_only else "cli.explore.no_job", "no exploration job"
        )
    return found


def _currency(state: AppState) -> str | None:
    cur = currency_info(state).get("currency")
    return str(cur) if cur else None


def _snapshot(view: JobView) -> dict[str, Any]:
    return {
        "type": "job.snapshot",
        "subject": view.id,
        "data": {"state": view.state, "progress": view.progress},
    }


def _follow(state: AppState, client: OrangeClient, view: JobView) -> None:
    """Stream ``job.*`` events of ``view.id`` until the job ends (Ctrl-C stops following only).

    Human output: a live panel on a terminal, one line per change otherwise. ``--json``: NDJSON —
    a ``job.snapshot`` line, then every event concerning the job.
    """
    if view.terminal:
        if state.json_output:
            state.emit_json_line(_snapshot(view))
        else:
            state.print(render_job_panel(view))
        return
    summary = state.ws_call(client.workspace_summary)
    since = summary.get("last_seq") if isinstance(summary, dict) else None
    events = client.stream_events(state.ws_id(), since=since if isinstance(since, int) else None)
    live: Live | None = None
    try:
        if state.json_output:
            state.emit_json_line(_snapshot(view))
        elif state.console.is_terminal:
            live = Live(render_job_panel(view), console=state.console, auto_refresh=False, transient=False)
            live.start(refresh=True)
        else:
            state.text(render_job_line(view))
        for event in events:
            if event_job_id(event) != view.id:
                continue
            changed = view.apply(event)
            if state.json_output:
                state.emit_json_line(event)
            elif changed:
                if live is not None:
                    live.update(render_job_panel(view), refresh=True)
                else:
                    state.text(render_job_line(view))
            if view.terminal:
                break
    except KeyboardInterrupt:
        state.note(msg("cli.explore.follow_stopped", id=view.id))
        return
    finally:
        events.close()
        if live is not None:
            live.stop()
    if not state.json_output:
        if live is None:
            state.print(render_job_panel(view))
        if view.state == "completed":
            state.text(msg("cli.explore.report_hint", id=view.id), style="dim")


@explore_app.command("start")
@cli_command
def explore_start(
    ctx: typer.Context,
    hours: Annotated[float | None, typer.Option("--hours", min=0.05)] = None,
    budget: Annotated[float | None, typer.Option("--budget", min=0)] = None,
    max_rounds: Annotated[int | None, typer.Option("--max-rounds", min=1, max=50)] = None,
    depth: Annotated[Depth | None, typer.Option("--depth")] = None,
    gpu_hours: Annotated[float | None, typer.Option("--gpu-hours", min=0)] = None,
    prevent_sleep: Annotated[bool, typer.Option("--prevent-sleep")] = False,
    follow: Annotated[bool, typer.Option("--follow")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    params: dict[str, Any] = {"prevent_sleep": prevent_sleep}
    for key, value in (
        ("hours", hours),
        ("budget", budget),
        ("max_rounds", max_rounds),
        ("gpu_hours", gpu_hours),
    ):
        if value is not None:
            params[key] = value
    if depth is not None:
        params["depth"] = depth.value
    job = state.ws_call(client.start_job, "explore", params)
    if follow:
        if state.json_output:
            state.emit_json_line(job)
        else:
            state.text(msg("cli.explore.started", id=job.get("id", "?")), style="green")
        _follow(state, client, JobView.from_job(job, _currency(state)))
        return

    def show() -> None:
        state.text(msg("cli.explore.started", id=job.get("id", "?")), style="green")
        if prevent_sleep:
            state.text(msg("cli.explore.prevent_sleep_note"), style="dim")
        state.text(msg("cli.explore.follow_hint"), style="dim")

    state.result(job, show)


def _control(ctx: typer.Context, control: str, job: str | None, *, yes: bool = True) -> None:
    state = get_state(ctx)
    client = state.client()
    target = _pick_job(state, client, job, active_only=job is None)
    jid = str(target.get("id"))
    if control == "cancel":
        confirm(state, msg("cli.explore.cancel_confirm", id=jid), yes=yes)
    result = state.ws_call(client.control_job, jid, control)
    new_state = result.get("state") if isinstance(result, dict) else None

    def show() -> None:
        state.text(
            msg(f"cli.explore.{control}_done", id=jid, state=render.job_state_label(new_state)), style="green"
        )

    state.result(result, show)


@explore_app.command("pause")
@cli_command
def explore_pause(ctx: typer.Context, job: Annotated[str | None, typer.Option("--job", "-j")] = None) -> None:
    _control(ctx, "pause", job)


@explore_app.command("resume")
@cli_command
def explore_resume(
    ctx: typer.Context, job: Annotated[str | None, typer.Option("--job", "-j")] = None
) -> None:
    _control(ctx, "resume", job)


@explore_app.command("cancel")
@cli_command
def explore_cancel(
    ctx: typer.Context,
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    _control(ctx, "cancel", job, yes=yes)


@explore_app.command("status")
@cli_command
def explore_status(
    ctx: typer.Context,
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    target = _pick_job(state, client, job, active_only=False)
    view = JobView.from_job(target, _currency(state))
    if follow:
        _follow(state, client, view)
        return
    state.result(target, lambda: state.print(render_job_panel(view)))


@explore_app.command("report")
@cli_command
def explore_report(ctx: typer.Context, job: Annotated[str | None, typer.Argument()] = None) -> None:
    state = get_state(ctx)
    client = state.client()
    if job:
        jid = normalize_id(job, "J")
    else:
        jobs = state.ws_call(client.list_jobs, "explore")
        with_report = [j for j in jobs if isinstance(j, dict) and j.get("has_report")]
        found = latest_job(with_report) or latest_job(jobs)
        if found is None:
            raise CliError("cli.explore.no_job", "no exploration job")
        jid = str(found.get("id"))
    markdown = state.ws_call(client.job_report, jid)
    if state.json_output:
        state.emit_json({"job_id": jid, "markdown": markdown})
    elif state.console.is_terminal:
        state.print(Markdown(markdown))
    else:
        state.text(markdown)


# ============================================================================================
# points
# ============================================================================================


def _get_point(state: AppState, client: OrangeClient, pid: str) -> dict[str, Any]:
    return state.ws_call(client.get_point, normalize_id(pid, "P"))


def _action(
    ctx: typer.Context, pid: str, action: str, *, reason: str | None = None, **extra: Any
) -> dict[str, Any] | None:
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    result = state.ws_call(
        client.point_action, real_id, action, int(point.get("revision") or 0), reason=reason, **extra
    )
    after = result if isinstance(result, dict) else point

    def show() -> None:
        state.print(
            Text(
                msg(f"cli.point.{action}_done", id=real_id, status=render.status_label(after.get("status"))),
                style="green",
            )
        )

    state.result(result if result is not None else {"id": real_id, "action": action}, show)
    return result


@point_app.command("add")
@cli_command
def point_add(
    ctx: typer.Context,
    idea: Annotated[str, typer.Argument()],
    title: Annotated[str | None, typer.Option("--title")] = None,
    hypothesis: Annotated[str | None, typer.Option("--hypothesis")] = None,
    method: Annotated[str | None, typer.Option("--method")] = None,
    dataset: Annotated[str | None, typer.Option("--dataset")] = None,
    paper: Annotated[list[str] | None, typer.Option("--paper")] = None,
    venue: Annotated[str | None, typer.Option("--venue")] = None,
) -> None:
    state = get_state(ctx)
    if not idea.strip():
        raise CliError("cli.point.empty_idea", "the idea is empty")
    client = state.client()
    point = state.ws_call(
        client.add_point,
        idea.strip(),
        title=title,
        hypothesis=hypothesis,
        method=method,
        dataset=dataset,
        papers=paper or None,
        venue=venue,
    )

    def show() -> None:
        state.print(
            Text(
                msg(
                    "cli.point.added",
                    id=render.s(point.get("id")),
                    status=render.status_label(point.get("status")),
                ),
                style="green",
            )
        )
        state.text(msg("cli.point.added_hint"), style="dim")

    state.result(point, show)


def _sort_points(rows: list[dict[str, Any]], key: SortKey) -> list[dict[str, Any]]:
    if key is SortKey.default:
        return rows
    if key is SortKey.id:
        return sorted(rows, key=lambda r: str(r.get("id") or ""))
    if key is SortKey.score:
        return sorted(rows, key=lambda r: -(render.num(r.get("primary_score", r.get("composite"))) or -1.0))
    if key is SortKey.status:
        order = list(render.STATUS_STYLE)
        return sorted(
            rows, key=lambda r: order.index(r["status"]) if r.get("status") in order else len(order)
        )
    if key is SortKey.cost:
        return sorted(rows, key=lambda r: -(render.num(r.get("cost_usd")) or 0.0))
    return sorted(rows, key=lambda r: str(r.get("updated_at") or ""), reverse=True)


@point_app.command("list")
@cli_command
def point_list(
    ctx: typer.Context,
    status: Annotated[list[str] | None, typer.Option("--status")] = None,
    origin: Annotated[Origin | None, typer.Option("--origin")] = None,
    all_: Annotated[bool, typer.Option("--all")] = False,
    sort: Annotated[SortKey, typer.Option("--sort")] = SortKey.default,
) -> None:
    state = get_state(ctx)
    client = state.client()
    statuses = [s for value in status or [] for s in parse_selection(value)]
    rows = state.ws_call(
        client.list_points,
        status=statuses or None,
        origin=origin.value if origin else None,
        archived=True if all_ else None,
    )
    rows = _sort_points([r for r in rows if isinstance(r, dict)], sort)

    def show() -> None:
        if not rows:
            state.text(msg("cli.point.none"), style="yellow")
            return
        state.print(render.point_table(rows, currency_info(state)))
        state.text(msg("cli.point.count", count=len(rows)), style="dim")

    state.result({"items": rows}, show)


@point_app.command("show")
@cli_command
def point_show(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    point = _get_point(state, state.client(), pid)
    state.result(point, lambda: state.print(render.point_detail(point, currency_info(state))))


@point_app.command("verify")
@cli_command
def point_verify(ctx: typer.Context, pids: Annotated[list[str], typer.Argument()]) -> None:
    state = get_state(ctx)
    ids = [normalize_id(p, "P") for value in pids for p in parse_selection(value)]
    if len(ids) == 1:
        _action(ctx, ids[0], "verify")
        return
    job = state.ws_call(state.client().batch_verify, ids)

    def show() -> None:
        state.text(msg("cli.point.verify_batch", count=len(ids), id=render.s(job.get("id"))), style="green")

    state.result(job, show)


@point_app.command("select")
@cli_command
def point_select(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    target = venue or point.get("primary_target") or point.get("primary_venue")
    if not target:
        raise CliError("cli.point.venue_required", "choose the primary target with --venue")
    confirm(state, msg("cli.point.select_confirm", id=real_id, venue=str(target)), yes=yes)
    result = state.ws_call(
        client.point_action,
        real_id,
        "select",
        int(point.get("revision") or 0),
        direction_confirmed=True,
        primary_venue=str(target),
    )
    after = result if isinstance(result, dict) else point

    def show() -> None:
        state.text(
            msg(
                "cli.point.select_done",
                id=real_id,
                venue=str(target),
                status=render.status_label(after.get("status")),
            ),
            style="green",
        )

    state.result(result, show)


@point_app.command("archive")
@cli_command
def point_archive(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    _action(ctx, pid, "archive", reason=reason)


@point_app.command("restore")
@cli_command
def point_restore(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    _action(ctx, pid, "restore")


@point_app.command("pin")
@cli_command
def point_pin(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    _action(ctx, pid, "pin")


@point_app.command("unpin")
@cli_command
def point_unpin(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    _action(ctx, pid, "unpin")


@point_app.command("sync")
@cli_command
def point_sync(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    """Import edits of ``points/<id>-<slug>/point.md`` (three-way check in orange_core) via PATCH."""
    from orange_core.paths import WorkspacePaths
    from orange_core.points.model import ResearchPoint
    from orange_core.points.views import sync_from_markdown
    from pydantic import ValidationError

    state = get_state(ctx)
    handle = state.require_workspace()
    client = state.client()
    raw = _get_point(state, client, pid)
    try:
        point = ResearchPoint.model_validate(raw)
    except ValidationError as exc:
        raise CliError("cli.point.unreadable", str(exc), details={"point_id": str(raw.get("id"))}) from exc
    # sync_from_markdown only needs ``state.points.get`` and ``paths.points``.
    view = SimpleNamespace(state=SimpleNamespace(points={point.id: point}), paths=WorkspacePaths(handle.root))
    sync = sync_from_markdown(view, point.id)  # type: ignore[arg-type]
    payload: dict[str, Any] = {
        "point_id": point.id,
        "patch": sync.patch,
        "conflicts": [c.model_dump() for c in sync.conflicts],
        "applied": False,
    }
    if sync.conflicts:
        if state.json_output:
            state.emit_json(payload)
        else:
            state.text(
                msg("cli.point.sync_conflicts", id=point.id, count=len(sync.conflicts)), style="bold red"
            )
            table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
            table.add_column(msg("cli.col.field"))
            table.add_column(msg("cli.point.sync_file_value"), overflow="fold")
            table.add_column(msg("cli.point.sync_current_value"), overflow="fold")
            for c in sync.conflicts:
                table.add_row(c.field, c.file_value, c.current_value)
            state.print(table)
            state.text(msg("cli.point.sync_conflict_hint"), style="dim")
        raise typer.Exit(1)
    if not sync.patch:
        state.result(payload, lambda: state.text(msg("cli.point.sync_nothing", id=point.id)))
        return
    updated = state.ws_call(client.edit_point, point.id, sync.current_revision, sync.patch)
    payload.update(applied=True, point=updated)

    def show() -> None:
        fields = ", ".join(sync.patch)
        state.text(msg("cli.point.sync_done", id=point.id, fields=fields), style="green")

    state.result(payload, show)


# ============================================================================================
# inbox / answer
# ============================================================================================


@cli_command
def inbox_cmd(ctx: typer.Context, all_: Annotated[bool, typer.Option("--all")] = False) -> None:
    state = get_state(ctx)
    items = state.ws_call(state.client().list_questions, "all" if all_ else "open")
    items = [q for q in items if isinstance(q, dict)]

    def show() -> None:
        if not items:
            state.text(msg("questions.inbox.empty"), style="green")
            return
        state.print(render.questions_view(items))

    state.result({"items": items}, show)


@cli_command
def answer_cmd(
    ctx: typer.Context,
    qid: Annotated[str, typer.Argument()],
    text: Annotated[str | None, typer.Argument()] = None,
    option: Annotated[int | None, typer.Option("--option", "-o", min=1)] = None,
) -> None:
    state = get_state(ctx)
    answer = (text or "").strip()
    if not answer and option is None:
        raise CliError("cli.answer.missing", "give an answer text or --option N")
    real_id = normalize_id(qid, "Q")
    result = state.ws_call(
        state.client().answer_question, real_id, answer, option - 1 if option is not None else None
    )

    def show() -> None:
        state.text(msg("questions.notice.answered", id=real_id), style="green")

    state.result(result, show)
