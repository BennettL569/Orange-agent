"""Research commands: ``direction``, ``explore``, ``point``, ``inbox``, ``answer``."""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from orange_core.workspace import WorkspaceNotFound, match_registered_workspace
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
    parse_model_options,
    parse_selection,
)
from orange_cli.commands.exp import evidence_hints
from orange_cli.commands.point_drafts import follow_draft, split_papers
from orange_cli.commands.ratings import show_held_back, target_names
from orange_cli.progress import (
    JobView,
    event_job_id,
    render_job_line,
    render_job_panel,
    wait_for_receipt,
)
from orange_cli.sdk import OrangeApiError, OrangeClient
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

__all__ = ["answer_cmd", "direction_app", "explore_app", "inbox_cmd", "point_app"]

direction_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
explore_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
point_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)


class Depth(StrEnum):
    quick = "quick"
    standard = "standard"
    deep = "deep"


class WorkStage(StrEnum):
    planning = "planning"
    experimenting = "experimenting"
    analyzing = "analyzing"
    writing = "writing"
    reviewing = "reviewing"


class ScoreDimension(StrEnum):
    N = "N"
    S = "S"
    F = "F"
    V = "V"
    C = "C"
    E = "E"


class Better(StrEnum):
    higher = "higher"
    lower = "lower"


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


def _level(value: Any) -> Any:
    """``low | medium | high`` of a sub-direction → localized (other values as given)."""
    if isinstance(value, str) and value:
        return label(f"explore.level.{value}", value)
    return value


def _render_direction(state: AppState, direction: dict[str, Any]) -> None:
    text = str(direction.get("text") or "").strip()
    if not text:
        state.text(msg("cli.direction.empty"), style="yellow")
        return
    title = msg("cli.direction.title", revision=direction.get("revision", 0))
    kind = direction.get("kind")
    if kind:
        title += " · " + label(f"cli.direction.kind.{kind}", str(kind))
    state.print(Panel(Text(text), title=Text(title), title_align="left"))
    checklist = _checklist(direction)
    if not checklist and direction.get("analysis_pending"):
        state.text(msg("cli.direction.analysis_pending"), style="dim")
    if checklist:
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column(msg("cli.direction.col.item"))
        table.add_column("", justify="center")
        table.add_column(msg("cli.direction.col.value"), overflow="fold")
        for entry in checklist:
            item = str(entry.get("item") or "")
            table.add_row(
                render.cell(label(f"cli.direction.item.{item}", item)),
                render.check_mark(bool(entry.get("present"))),
                render.cell(entry.get("value")),
            )
        state.print(Text(msg("cli.direction.checklist"), style="bold underline"))
        state.print(table)
    subs = _subdirections(direction)
    missing = [str(e.get("item")) for e in checklist if not e.get("present")]
    if kind in ("rough", "coarse") and not subs and missing:
        names = "、" if state.locale.startswith("zh") else ", "
        state.text(
            msg(
                "cli.direction.rough_hint",
                missing=names.join(label(f"cli.direction.item.{m}", m) for m in missing),
            ),
            style="dim",
        )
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
                render.cell(sub.get("title")),
                render.cell(_level(sub.get("heat"))),
                render.cell(_level(sub.get("competition"))),
                render.cell(_level(sub.get("compute") or sub.get("compute_need"))),
                render.cell(_level(sub.get("venue_match"))),
            )
        state.print(Text(""))
        state.print(Text(msg("cli.direction.subdirections"), style="bold underline"))
        state.print(table)
        if direction.get("scanned") is False:
            # the sub-directions come from a scan of an earlier text of the direction
            state.text(msg("cli.direction.subdirections_stale"), style="yellow")
        elif not any(sub.get("selected") for sub in subs):
            state.text(msg("cli.direction.select_hint"), style="dim")


@direction_app.command("set", cls=LocalizedCommand)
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

    analyze_job = result.get("analyze_job_id") if isinstance(result, dict) else None

    def show() -> None:
        state.text(msg("cli.direction.saved", revision=result.get("revision", revision + 1)), style="green")
        if isinstance(analyze_job, str) and analyze_job:
            # the server checks the new text right away (an ``analyze`` job)
            state.text(msg("cli.direction.analyzing", id=analyze_job), style="dim")
        else:
            state.text(msg("cli.direction.next_hint"), style="dim")

    state.result(result, show)


@direction_app.command("show", cls=LocalizedCommand)
@cli_command
def direction_show(ctx: typer.Context) -> None:
    state = get_state(ctx)
    direction = state.ws_call(state.client().get_direction)
    state.result(direction, lambda: _render_direction(state, direction))


@direction_app.command("scan", cls=LocalizedCommand)
@cli_command
def direction_scan(
    ctx: typer.Context,
    model: Annotated[list[str] | None, typer.Option("--model", "-m")] = None,
) -> None:
    state = get_state(ctx)
    models = parse_model_options(model)
    job = state.ws_call(state.client().scan_direction, models=models)

    def show() -> None:
        state.text(msg("cli.direction.scan_started", id=job.get("id", "?")), style="green")
        state.text(msg("cli.direction.scan_hint", id=job.get("id", "?")), style="dim")

    state.result(job, show)


@direction_app.command("select", cls=LocalizedCommand)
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


#: A followed job ending in one of these states makes the command exit with status 1 (``orphaned``
#: is not final, but following stops there: the job waits for ``explore resume`` / ``cancel``).
FAILED_JOB_STATES = frozenset({"failed", "cancelled", "orphaned"})


def _resume_point(state: AppState, client: OrangeClient) -> int | None:
    """``last_seq`` of the workspace. Read it *before* taking the job snapshot: the stream replays
    everything after it, so no ``job.*`` event between snapshot and subscription is lost."""
    summary = state.ws_call(client.workspace_summary)
    since = summary.get("last_seq") if isinstance(summary, dict) else None
    return since if isinstance(since, int) and not isinstance(since, bool) else None


def _follow(state: AppState, client: OrangeClient, view: JobView, since: int | None) -> None:
    """Stream ``job.*`` events of ``view.id`` after ``since`` until the job ends (Ctrl-C stops
    following only). Following also stops when the job is paused (by the user, or because its
    budget ran out) or orphaned: it waits for ``orange explore resume`` / ``cancel`` (and a budget
    raise); a hint says what to do. Exits with status 1 when the job ends failed or cancelled, or
    is orphaned.

    Human output: a live panel on a terminal, one line per change otherwise (identical lines are
    not repeated). ``--json``: NDJSON — a ``job.snapshot`` line, then every event concerning the job.
    """
    if view.settled:
        if state.json_output:
            state.emit_json_line(_snapshot(view))
        else:
            state.print(render_job_panel(view))
            _after_hint(state, view)
        _exit_for(view)
        return
    events = client.stream_events(state.ws_id(), since=since)
    live: Live | None = None
    last_line: str | None = None
    try:
        if state.json_output:
            state.emit_json_line(_snapshot(view))
        elif state.console.is_terminal:
            live = Live(render_job_panel(view), console=state.console, auto_refresh=False, transient=False)
            live.start(refresh=True)
        else:
            last_line = render_job_line(view)
            state.text(last_line)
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
                    line = render_job_line(view)
                    if line != last_line:
                        state.text(line)
                        last_line = line
            if view.settled:
                break
        if not state.json_output and view.terminal and view.receipt is None:
            if wait_for_receipt(client, state.ws_id(), view) and live is not None:
                live.update(render_job_panel(view), refresh=True)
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
        _after_hint(state, view)
    _exit_for(view)


def _after_hint(state: AppState, view: JobView) -> None:
    """What to do next with a job that is finished, paused or waits for a decision (after its panel)."""
    if view.needs_decision:
        state.text(msg("cli.explore.orphaned_hint", id=view.id), style="yellow")
        return
    if view.paused:
        if view.kind == "write" and (view.reason or "").startswith("blocked:outline"):
            paper = str(view.params.get("paper_id") or "")
            state.text(msg("cli.paper.write.outline_blocked_hint", id=view.id, paper=paper), style="yellow")
            return
        key = "cli.explore.budget_paused_hint" if view.reason == "budget" else "cli.explore.paused_hint"
        state.text(msg(key, id=view.id), style="yellow")
        return
    if view.state != "completed":
        return
    if view.kind == "explore":
        _rate_hint(state, view.id)
        state.text(msg("cli.explore.report_hint", id=view.id), style="dim")
    elif view.kind == "scan":
        state.text(msg("cli.explore.scan_done_hint"), style="dim")
    elif view.kind == "verify":
        _verify_outcomes(state, view)
        state.text(msg("cli.explore.verify_done_hint"), style="dim")
    elif view.kind == "write":
        paper = str(view.params.get("paper_id") or view.progress.get("paper_id") or "")
        state.text(msg("cli.paper.write.done_hint", id=view.id, paper=paper), style="dim")
    elif view.kind == "review":
        paper = str(view.params.get("paper_id") or view.progress.get("paper_id") or "")
        state.text(msg("cli.paper.review.done_hint", id=view.id, paper=paper), style="dim")


def _rate_hint(state: AppState, job_id: str) -> None:
    """New research points of this exploration wait for the blind rating: best before its report is read."""
    try:
        waiting = state.ws_call(state.client().next_rating)
    except OrangeApiError:
        return  # a hint only
    if waiting["pid"] is not None and waiting["job_id"] == job_id:
        state.text(msg("cli.explore.rate_hint", count=waiting["size"] - waiting["done"]))


def _verify_outcomes(state: AppState, view: JobView) -> None:
    """One line per point of a finished verify job: its status now - an agent point that ended below
    the bar is archived at once and no longer shows in ``point list``, so say so."""
    pids = [str(p) for p in view.params.get("point_ids") or [] if isinstance(p, str)]
    if not pids:
        return
    client = state.client()
    for pid in pids[:20]:
        try:
            point = state.ws_call(client.get_point, pid)
        except Exception:  # removed meanwhile; the list hint still applies
            continue
        title = render.s(point.get("title"))
        status = str(point.get("status") or "")
        if status == "archived":
            reason = str(point.get("archive_reason") or "")
            text = msg(
                "cli.explore.verify_outcome_archived",
                id=pid,
                title=title,
                reason=label(f"points.archive_reason.{reason}", reason or "-"),
            )
        else:
            text = msg("cli.explore.verify_outcome", id=pid, title=title, status=render.point_status(point))
        state.text(text)


def _exit_for(view: JobView) -> None:
    if view.state in FAILED_JOB_STATES:
        raise typer.Exit(1)


@explore_app.command("start", cls=LocalizedCommand)
@cli_command
def explore_start(
    ctx: typer.Context,
    hours: Annotated[float | None, typer.Option("--hours", min=0.05)] = None,
    budget: Annotated[float | None, typer.Option("--budget", min=0)] = None,
    max_rounds: Annotated[int | None, typer.Option("--max-rounds", min=1, max=50)] = None,
    depth: Annotated[Depth | None, typer.Option("--depth")] = None,
    gpu_hours: Annotated[float | None, typer.Option("--gpu-hours", min=0, hidden=True)] = None,
    prevent_sleep: Annotated[bool, typer.Option("--prevent-sleep")] = False,
    follow: Annotated[bool, typer.Option("--follow")] = False,
    model: Annotated[list[str] | None, typer.Option("--model", "-m")] = None,
    no_my_reasons: Annotated[bool, typer.Option("--no-my-reasons")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    params: dict[str, Any] = {"prevent_sleep": prevent_sleep}
    models = parse_model_options(model)
    if models:
        params["models"] = models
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
    my_reasons = 0 if no_my_reasons else _tell_my_reasons(state, client)
    if my_reasons:
        params["use_my_reasons"] = True
    since = _resume_point(state, client) if follow else None
    job = {**state.ws_call(client.start_job, "explore", params), "my_reasons": my_reasons}
    if follow:
        if state.json_output:
            state.emit_json_line(job)
        else:
            state.text(msg("cli.explore.started", id=job.get("id", "?")), style="green")
        _follow(state, client, JobView.from_job(job, _currency(state)), since)
        return

    def show() -> None:
        state.text(msg("cli.explore.started", id=job.get("id", "?")), style="green")
        if prevent_sleep:
            state.text(msg("cli.explore.prevent_sleep_note"), style="dim")
        state.text(msg("cli.explore.follow_hint"), style="dim")

    state.result(job, show)


def _tell_my_reasons(state: AppState, client: OrangeClient) -> int:
    """Say what an exploration about to start tells the explorers; about how many points (0: nothing)."""
    view = state.ws_call(client.judgement)
    if not view.get("enabled"):
        return 0
    imported = view.get("imported")
    if imported and imported.get("mine") is None:
        counts = {kind: imported.get(kind) or 0 for kind in ("ratings", "reasons")}
        state.text(msg("cli.explore.imported_reasons", **counts), style="yellow")
    count = int(view["passed_on"]["count"])
    if count:
        state.text(msg("cli.explore.my_reasons", count=count))
    return count


def _control(ctx: typer.Context, control: str, job: str | None, *, yes: bool = True) -> None:
    state = get_state(ctx)
    client = state.client()
    target = _pick_job(state, client, job, active_only=job is None)
    jid = str(target.get("id"))
    if control == "cancel":
        confirm(state, msg("cli.explore.cancel_confirm", id=jid), yes=yes, aborted_key="cli.explore.cancel_aborted")
    result = state.ws_call(client.control_job, jid, control)
    new_state = result.get("state") if isinstance(result, dict) else None
    # pause / cancel are requests: a running job stops at its next checkpoint (``control`` tells)
    pending = control in _CONTROL_TARGET and new_state not in (_CONTROL_TARGET[control], None)
    pending = pending and isinstance(result, dict) and result.get("control") in (control, None)

    def show() -> None:
        if pending:
            state.text(msg(f"cli.explore.{control}_requested", id=jid), style="green")
            return
        state.text(
            msg(f"cli.explore.{control}_done", id=jid, state=render.job_state_label(new_state)), style="green"
        )

    state.result(result, show)


#: The state a control request leads to once the job reaches a checkpoint.
_CONTROL_TARGET = {"pause": "paused", "cancel": "cancelled"}


@explore_app.command("pause", cls=LocalizedCommand)
@cli_command
def explore_pause(ctx: typer.Context, job: Annotated[str | None, typer.Option("--job", "-j")] = None) -> None:
    _control(ctx, "pause", job)


@explore_app.command("resume", cls=LocalizedCommand)
@cli_command
def explore_resume(
    ctx: typer.Context, job: Annotated[str | None, typer.Option("--job", "-j")] = None
) -> None:
    _control(ctx, "resume", job)


@explore_app.command("cancel", cls=LocalizedCommand)
@cli_command
def explore_cancel(
    ctx: typer.Context,
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    _control(ctx, "cancel", job, yes=yes)


@explore_app.command("status", cls=LocalizedCommand)
@cli_command
def explore_status(
    ctx: typer.Context,
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    since = _resume_point(state, client) if follow else None
    target = _pick_job(state, client, job, active_only=False)
    view = JobView.from_job(target, _currency(state))
    if follow:
        _follow(state, client, view, since)
        return

    def show() -> None:
        state.print(render_job_panel(view))
        _after_hint(state, view)

    state.result(target, show)


def _named_workspace_id(state: AppState) -> str | None:
    """Id of the project the command runs in or was given with ``--workspace``; ``None`` outside a project.

    A folder with a project counts once the server took it for that project (a copy is refused). An id, a
    name or a folder that is gone means the entry of the list, whose folder need not be there or open: for an
    orphaned job it often cannot."""
    option = state.workspace_option
    if option and not os.path.exists(Path(option).expanduser() / "orange.toml"):
        try:
            return match_registered_workspace(option).id
        except WorkspaceNotFound:  # a folder inside a project
            pass
    return state.ws_id() if state.workspace(required=False) is not None else None


@explore_app.command("orphaned", cls=LocalizedCommand)
@cli_command
def explore_orphaned(
    ctx: typer.Context,
    resume: Annotated[str | None, typer.Option("--resume")] = None,
    abandon: Annotated[str | None, typer.Option("--abandon")] = None,
) -> None:
    """Jobs whose workspace folder could not be reached when the server restarted
    (``GET /jobs/orphaned``; works while the folder is missing, so no workspace is needed):
    list them, ``--resume ID`` once the folder is back, or ``--abandon ID``."""
    state = get_state(ctx)
    client = state.client()
    if resume and abandon:
        raise CliError("cli.explore.orphan_one_decision", "give either --resume or --abandon")
    entries = [e for e in client.list_orphaned_jobs() if isinstance(e, dict)]
    chosen = resume or abandon
    if chosen:
        decision = "resume" if resume else "abandon"
        jid = normalize_id(chosen, "J")
        matches = [e for e in entries if e.get("job_id") == jid and not e.get("decision")]
        current = _named_workspace_id(state)
        own = [e for e in matches if e.get("workspace_id") == current]
        if own or state.workspace_option:
            matches = own
        if not matches:
            raise CliError("cli.explore.no_orphan", f"no interrupted job {jid}", details={"id": jid})
        # job ids are per project: never guess whose job is meant
        if len(matches) > 1 or (current is not None and not own):
            projects = "; ".join(str(e.get("workspace_path")) for e in matches)
            raise CliError(
                "cli.explore.orphan_ambiguous",
                f"it is not clear whose interrupted job {jid} is meant: {projects}",
                details={"id": jid, "projects": projects},
            )
        entry = matches[0]
        result = client.decide_orphaned_job(str(entry.get("workspace_id")), jid, decision)
        state.result(
            result, lambda: state.text(msg(f"cli.explore.orphan_{decision}_done", id=jid), style="green")
        )
        return
    pending = [e for e in entries if not e.get("decision")]

    def show() -> None:
        if not pending:
            state.text(msg("cli.explore.orphaned_none"), style="green")
            return
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        table.add_column(msg("cli.col.id"))
        table.add_column(msg("cli.col.kind"))
        table.add_column(msg("cli.col.workspace"), overflow="fold")
        table.add_column(msg("cli.col.since"))
        for e in pending:
            kind = str(e.get("kind") or "")
            table.add_row(
                render.cell(e.get("job_id")),
                render.cell(label(f"cli.job.kind.{kind}", kind)),
                render.cell(e.get("workspace_path")),
                render.cell(e.get("since")),
            )
        state.print(table)
        state.text(msg("cli.explore.orphaned_list_hint"), style="dim")

    state.result({"items": entries}, show)


@explore_app.command("report", cls=LocalizedCommand)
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
    # what the server did, not what was asked: a rejected point is always kept from coming back
    done = "archive_blocked" if action == "archive" and after.get("negative_memory") else action

    def show() -> None:
        state.print(
            Text(
                msg(f"cli.point.{done}_done", id=real_id, status=render.status_label(after.get("status"))),
                style="green",
            )
        )

    state.result(result if result is not None else {"id": real_id, "action": action}, show)
    return result


@point_app.command("add", cls=LocalizedCommand)
@cli_command
def point_add(
    ctx: typer.Context,
    idea: Annotated[str, typer.Argument()],
    title: Annotated[str | None, typer.Option("--title")] = None,
    hypothesis: Annotated[str | None, typer.Option("--hypothesis")] = None,
    method: Annotated[str | None, typer.Option("--method")] = None,
    dataset: Annotated[list[str] | None, typer.Option("--dataset")] = None,
    paper: Annotated[list[str] | None, typer.Option("--paper")] = None,
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    no_draft: Annotated[bool, typer.Option("--no-draft")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    no_wait: Annotated[bool, typer.Option("--no-wait")] = False,
) -> None:
    """Add a research point (plan §5.2.1). By default it starts as a card **draft**: Orange resolves the
    papers (``--paper``: DOI, arXiv id, title or a local PDF), drafts the card, and the command shows it
    and confirms it (``--yes``, or a prompt). ``--no-draft``: added as ``unverified`` right away."""
    state = get_state(ctx)
    if not idea.strip():
        raise CliError("cli.point.empty_idea", "the idea is empty")
    papers, pdfs = split_papers(paper)
    client = state.client()
    point = state.ws_call(
        client.add_point,
        idea.strip(),
        title=title,
        hypothesis=hypothesis,
        method=method,
        datasets=[d for d in dataset or [] if d.strip()] or None,
        papers=papers or None,
        pdfs=pdfs or None,
        venue=venue,
        draft=None if no_draft else True,
    )
    if not no_draft and point.get("status") == "draft":
        follow_draft(state, client, point, yes=yes, wait=not no_wait)
        return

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
        if point.get("status") == "queued":  # [points] verify_mode = "auto": a job verifies it now
            state.text(msg("cli.point.added_auto_hint"), style="dim")
        else:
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


@point_app.command("list", cls=LocalizedCommand)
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


@point_app.command("show", cls=LocalizedCommand)
@cli_command
def point_show(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    # a verdict stored without a judgment record predates the per-verdict flags: take its target's
    old_verdicts = any(isinstance(f, dict) and not f.get("record") for f in point.get("venue_fit") or [])
    targets = _target_info(state, client) if old_verdicts and not state.json_output else {}
    since = [] if state.json_output else _evidence_since(state, client, point)
    state.result(point, lambda: state.print(render.point_detail(point, currency_info(state), targets=targets, since=since)))


def _evidence_since(state: AppState, client: OrangeClient, point: dict[str, Any]) -> list[dict[str, Any]]:
    """The runs of the recorded evidence of which the user has said something else since. Best effort."""
    if not (point.get("experiment_evidence") or {}).get("plan"):
        return []
    try:
        return state.ws_call(client.get_plan, str(point.get("id"))).get("evidence_since") or []
    except OrangeApiError:
        return []


def _target_info(state: AppState, client: OrangeClient) -> dict[str, dict[str, Any]]:
    """The project's targets with their current data-quality flags (``GET …/venues``), keyed by id: a
    verdict stored before the flags existed is shown with its target's flags. Best effort."""
    try:
        catalog = state.ws_call(client.venues, locale=state.locale)
    except OrangeApiError:
        return {}
    raw = catalog.get("targets") if isinstance(catalog, dict) else None
    return {str(t.get("id")): t for t in raw or [] if isinstance(t, dict) and t.get("id")}


#: An exploration in one of these states verifies queued points by itself.
_VERIFYING_JOB_STATES = frozenset({"pending", "running", "waiting_input"})


@point_app.command("verify", cls=LocalizedCommand)
@cli_command
def point_verify(
    ctx: typer.Context,
    pids: Annotated[list[str], typer.Argument()],
    depth: Annotated[Depth | None, typer.Option("--depth")] = None,
    revise: Annotated[bool, typer.Option("--revise")] = False,
    model: Annotated[list[str] | None, typer.Option("--model", "-m")] = None,
) -> None:
    """Queue the points (``POST …/points/{pid}/verify``: the server refuses a point that cannot be
    verified, with its reason). A running exploration verifies queued points itself (at its own
    depth); otherwise a verification job is started for them (``POST …/points:verify``, ``--depth``
    quick | standard | deep), so one point is verified too. With ``--revise``, eligible agent points
    (including verified points with open fixes) start a verification job directly with a revision from
    their stored objections (no first pass is paid again; refused before any call is paid if
    ineligible). Points another job is verifying already are left alone. ``--model ROLE=PROVIDER:MODEL``
    routes roles of that verification job (a running exploration keeps its own models)."""
    state = get_state(ctx)
    client = state.client()
    models = parse_model_options(model)
    ids = list(dict.fromkeys(normalize_id(p, "P") for value in pids for p in parse_selection(value)))
    if revise:
        started = state.ws_call(
            client.batch_verify, ids, depth.value if depth else None, models=models, revise=True
        )
        job = started if isinstance(started, dict) else None
        job_id = (job or {}).get("id")

        def show_revise() -> None:
            jid = render.s(job_id)
            state.text(msg("cli.point.verify_revise_batch", count=len(ids), id=jid), style="green")
            state.text(msg("cli.point.verify_follow_hint", id=jid), style="dim")

        state.result({"ids": ids, "job_id": job_id, "job": job}, show_revise)
        return
    points: list[dict[str, Any]] = []
    for pid in ids:
        point = _get_point(state, client, pid)
        real_id = str(point.get("id") or pid)
        after = state.ws_call(client.point_action, real_id, "verify", int(point.get("revision") or 0))
        points.append(after if isinstance(after, dict) else {**point, "id": real_id})
    jobs = state.ws_call(client.list_jobs, "explore")
    exploring = [j for j in jobs if isinstance(j, dict) and j.get("state") in _VERIFYING_JOB_STATES]
    explore_job = latest_job(exploring)
    job: dict[str, Any] | None = None
    if explore_job is None:
        waiting = [str(p.get("id")) for p in points if p.get("status") != "verifying"]
        if waiting:
            started = state.ws_call(
                client.batch_verify, waiting, depth.value if depth else None, models=models
            )
            job = started if isinstance(started, dict) else None
    else:
        waiting = []
    job_id = (job or explore_job or {}).get("id")

    def show() -> None:
        jid = render.s(job_id)
        if job is not None:
            state.text(msg("cli.point.verify_batch", count=len(waiting), id=jid), style="green")
        for point in points:
            if job is None or str(point.get("id")) not in waiting:
                state.text(
                    msg(
                        "cli.point.verify_done",
                        id=render.s(point.get("id")),
                        status=render.status_label(point.get("status")),
                    ),
                    style="green",
                )
        if explore_job is not None:
            state.text(msg("cli.point.verify_by_exploration", id=jid), style="dim")
            if models:
                state.text(msg("cli.point.verify_models_unused", id=jid), style="dim")
        elif job is not None:
            state.text(msg("cli.point.verify_follow_hint", id=jid), style="dim")

    result = {"items": points, "job_id": job_id, "job": job}
    if models and explore_job is not None:
        result["models_used"] = False
    state.result(result, show)


@point_app.command("select", cls=LocalizedCommand)
@cli_command
def point_select(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Select a verified point with its primary target (``--venue``: a profile id or short name such as
    ``neurips``; a venue without a profile is kept as written). Afterwards the server starts the fine
    assessment against the venue's profile (plan D11a, ``[venues] assess_on_select``)."""
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    target = venue or point.get("primary_target") or point.get("primary_venue")
    if not target:
        raise CliError("cli.point.venue_required", "choose the primary target with --venue")
    if venue:
        target = _profile_id_or_text(state, venue)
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
        fine = after.get("fine_assessment") if isinstance(after, dict) else None
        if isinstance(fine, dict):
            _show_fine_assessment(state, real_id, str(target), fine)

    state.result(result, show)


def _profile_id_or_text(state: AppState, text: str) -> str:
    """The profile id ``text`` names (``neurips`` → ``venue/neurips``), else ``text`` unchanged: a venue
    without a profile may still be the primary target (it gets no fine assessment)."""
    from orange_cli.commands.venues import _catalog, _profiles, find_profile

    try:
        return str(find_profile(_profiles(_catalog(state)), text)["id"])
    except (CliError, OrangeApiError):
        return text


def _show_fine_assessment(state: AppState, pid: str, venue: str, fine: dict[str, Any]) -> None:
    """One line about the fine assessment the select started (or why none)."""
    target = str(fine.get("target") or venue)
    if fine.get("planned"):
        state.text(msg("cli.point.fine_assessment.planned", id=pid, venue=target), style="cyan")
        return
    reason = str(fine.get("reason") or "")
    if reason == "venue_not_found":
        state.text(msg("cli.point.fine_assessment.venue_not_found", venue=venue), style="yellow")
    elif reason:
        state.text(
            msg(
                "cli.point.fine_assessment.skipped",
                reason=label(f"cli.point.fine_assessment.reason.{reason}", reason),
            ),
            style="dim",
        )


@point_app.command("archive", cls=LocalizedCommand)
@cli_command
def point_archive(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
    never_again: Annotated[bool, typer.Option("--never-again")] = False,
) -> None:
    """Archive a point. On an archived point ``--reason`` / ``--never-again`` change its reason and its
    block; no restore is needed."""
    state = get_state(ctx)
    hints = not state.json_output and state.console.is_terminal
    held = bool(reason and hints and _get_point(state, state.client(), pid).get("note_withheld"))
    point = _action(ctx, pid, "archive", reason=reason, negative_memory=never_again or None)
    if hints and isinstance(point, dict):
        _show_what_is_passed_on(state, point, reason, held=held)


def _show_what_is_passed_on(state: AppState, point: dict[str, Any], reason: str | None, *, held: bool) -> None:
    """What the explorers learn about a point that was just archived, or given another ``reason``. ``held``: the
    user's words about it were held back before."""
    from orange_core.points.ratings import MAX_REASON_CHARS  # slow to import

    client, pid = state.client(), str(point.get("id"))
    typed, now = bool(point.get("archive_reason_typed")), bool(point.get("note_withheld"))
    show_held_back(state, client, pid, before=held, now=now)
    if now or (typed and len(" ".join((reason or "").split())) <= MAX_REASON_CHARS):
        return
    view = state.ws_call(client.judgement)
    if not view.get("enabled"):
        return
    if typed:
        hint = msg("cli.point.archive_long_reason", count=MAX_REASON_CHARS)
    elif any(pid in line["ids"] for line in view["passed_on"]["lines"]):  # the words of the rating are
        rating = point["ratings"][-1]
        words = " — ".join(filter(None, (rating["reason"], rating["known_work"])))
        hint = msg("cli.point.archive_rating_passed_on", id=pid, text=render._printable(words))
    else:
        hint = msg("cli.point.archive_no_reason", id=pid)
    state.text(hint, style="dim")


@point_app.command("judgement", cls=LocalizedCommand)
@cli_command
def point_judgement(
    ctx: typer.Context,
    withhold: Annotated[list[str] | None, typer.Option("--withhold")] = None,
    pass_on: Annotated[list[str] | None, typer.Option("--pass-on")] = None,
    mine: Annotated[bool | None, typer.Option("--mine/--not-mine")] = None,
) -> None:
    """What the next exploration tells the explorers about the user's opinions, word for word; the user's
    ratings, and the blind ones next to Orange's conclusions.
    ``--withhold`` / ``--pass-on`` decide per research point, ``--mine`` / ``--not-mine`` whose the reasons in
    an imported project are. All ids are checked first, so an error means that nothing was changed."""
    state = get_state(ctx)
    client = state.client()
    view = None
    changes = [([normalize_id(p, "P") for p in pids or []], away) for pids, away in ((withhold, True), (pass_on, False))]
    (held_back, passed_on) = (pids for pids, _ in changes)
    if twice := [pid for pid in held_back if pid in passed_on]:
        raise CliError("cli.point.judgement_twice", "named in both options", details={"ids": ", ".join(twice)})
    if named := [*held_back, *passed_on]:
        known = {p.get("id") for p in state.ws_call(client.list_points, archived=True)}
        if unknown := [pid for pid in named if pid not in known]:
            raise CliError("cli.point.judgement_unknown", "no such point", details={"ids": ", ".join(unknown)})
    if mine is not None:
        view = state.ws_call(client.claim_judgement, mine)
    for pids, away in changes:
        if pids:
            view = state.ws_call(client.withhold_note, pids, away)
    view = view or state.ws_call(client.judgement)

    def show() -> None:
        if mine is not None and not view.get("imported"):
            state.text(msg("cli.point.judgement.imported.none"), style="yellow")
        for pids, away in changes:
            lines = view["withheld"] if away else view["passed_on"]["lines"]
            found = {pid for line in lines for pid in line["ids"]}
            if missing := [pid for pid in pids if pid not in found]:
                state.text(msg("cli.point.judgement.no_sentence", ids=", ".join(missing)), style="yellow")
        _show_judgement(state, view)

    state.result(view, show)


def _show_judgement(state: AppState, view: dict[str, Any]) -> None:
    passed_on = view["passed_on"]
    if imported := view.get("imported"):
        answer = {True: "mine", False: "not_mine"}.get(imported.get("mine"), "unanswered")
        style = "yellow" if answer == "unanswered" else "dim"
        counts = {kind: imported.get(kind) or 0 for kind in ("ratings", "reasons")}
        state.text(msg(f"cli.point.judgement.imported.{answer}", **counts), style=style)
    if not view.get("enabled"):
        state.text(msg("cli.point.judgement.off"), style="yellow")
    if passed_on["lines"]:
        intro = "explore.judgement.intro" if view.get("enabled") else "explore.judgement.would_be"
        state.text(msg(intro), style="dim")
        for line in passed_on["lines"]:
            state.text(line["text"])
    else:
        state.text(msg("explore.judgement.nothing"))
    if passed_on["left_out"]:
        state.text(msg("explore.judgement.left_out", count=passed_on["left_out"]), style="dim")
    if view["withheld"]:
        state.text(msg("cli.point.judgement.withheld"))
        for line in view["withheld"]:
            state.text(line["text"], style="dim")
    state.text(msg("explore.judgement.scope"), style="dim")
    if view["ratings"]:
        state.text("\n" + msg("cli.point.judgement.ratings"), style="bold underline")
        for row in view["ratings"]:
            for line in render.rating_lines(row):
                state.print(line)
        state.text(msg("points.rating.in_project"), style="dim")
        state.text("")
        state.print(render.judgement_table(view["table"], target_names(state)))


@point_app.command("restore", cls=LocalizedCommand)
@cli_command
def point_restore(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    _action(ctx, pid, "restore")


@point_app.command("pin", cls=LocalizedCommand)
@cli_command
def point_pin(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    _action(ctx, pid, "pin")


@point_app.command("unpin", cls=LocalizedCommand)
@cli_command
def point_unpin(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    _action(ctx, pid, "unpin")


@point_app.command("start", cls=LocalizedCommand)
@cli_command
def point_start(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    stage: Annotated[WorkStage | None, typer.Option("--stage")] = None,
) -> None:
    """Start working on a selected point (``in_progress``, stage ``planning`` unless ``--stage``)."""
    _action(ctx, pid, "start_work", stage=stage.value if stage else None)


@point_app.command("stage", cls=LocalizedCommand)
@cli_command
def point_stage(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    stage: Annotated[WorkStage, typer.Argument()],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    """Move a point in progress to another work stage; going back needs ``--reason``."""
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    result = state.ws_call(
        client.point_action, real_id, "advance_stage", int(point.get("revision") or 0), reason=reason, stage=stage.value
    )

    def show() -> None:
        state.text(
            msg("cli.point.advance_stage_done", id=real_id, stage=label(f"points.stage.{stage.value}", stage.value)),
            style="green",
        )

    state.result(result, show)


@point_app.command("complete", cls=LocalizedCommand)
@cli_command
def point_complete(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Mark a point in progress as completed (asks first unless ``--yes``)."""
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    confirm(state, msg("cli.point.complete_confirm", id=real_id, title=render.s(point.get("title"))), yes=yes)
    result = state.ws_call(client.point_action, real_id, "complete", int(point.get("revision") or 0))
    after = result if isinstance(result, dict) else point
    state.result(
        after,
        lambda: state.text(
            msg("cli.point.complete_done", id=real_id, status=render.status_label(after.get("status"))), style="green"
        ),
    )


@point_app.command("pause", cls=LocalizedCommand)
@cli_command
def point_pause(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    """Pause a point: no job verifies it until it is resumed."""
    _action(ctx, pid, "pause", reason=reason)


@point_app.command("resume", cls=LocalizedCommand)
@cli_command
def point_resume(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    """Resume a paused point (one paused by its budget needs ``orange budget raise --point`` first)."""
    _action(ctx, pid, "resume")


@point_app.command("purge", cls=LocalizedCommand)
@cli_command
def point_purge(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Delete an archived point for good (cannot be undone; the event log keeps its history)."""
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    confirm(state, msg("cli.point.purge_confirm", id=real_id, title=render.s(point.get("title"))), yes=yes)
    state.ws_call(client.point_action, real_id, "purge", int(point.get("revision") or 0), confirm=True)
    state.result(
        {"id": real_id, "purged": True},
        lambda: state.text(msg("cli.point.purge_done", id=real_id), style="green"),
    )


@point_app.command("fix", cls=LocalizedCommand)
@cli_command
def point_fix(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    item: Annotated[str, typer.Argument()],
    undo: Annotated[bool, typer.Option("--undo")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    item = item.strip().upper()
    result = state.ws_call(
        client.mark_fix, real_id, item, done=not undo, revision=int(point.get("revision") or 0)
    )

    def show() -> None:
        key = "cli.point.fix_undone" if undo else "cli.point.fix_done"
        # ids are given anew by each verification, so say which item this was
        text = render.fix_statement(result, item)
        state.text(msg(key, id=real_id, item=item, text=text, n=result["open_fixes"]), style="green")

    state.result(result, show)


@point_app.command("review-score", cls=LocalizedCommand)
@cli_command
def point_review_score(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    dimension: Annotated[ScoreDimension, typer.Argument()],
    note: Annotated[str, typer.Option("--note")],
    value: Annotated[float | None, typer.Option("--value", min=0, max=5)] = None,
) -> None:
    """Settle a score the judges disagreed on: keep the mean, or give ``--value`` (0-5); the note says
    why and is shown with the score."""
    state = get_state(ctx)
    if not note.strip():
        raise CliError("cli.point.review_note_required", "the note is empty")
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    result = state.ws_call(
        client.review_score,
        real_id,
        dimension.value,
        note=note.strip(),
        value=value,
        revision=int(point.get("revision") or 0),
    )
    score = ((result or {}).get("scores") or {}).get(dimension.value) or {}

    def show() -> None:
        state.text(
            msg(
                "cli.point.review_score_done",
                id=real_id,
                dimension=dimension.value,
                value=render.s(round(float(score.get("value", 0.0)), 2)),
            ),
            style="green",
        )

    state.result(result, show)


@point_app.command("rescore", cls=LocalizedCommand)
@cli_command
def point_rescore(
    ctx: typer.Context,
    pids: Annotated[list[str] | None, typer.Argument()] = None,
    budget: Annotated[float | None, typer.Option("--budget", min=0)] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Re-score points whose scores use an older rubric (all of them without ids): literature, novelty
    screen and judge panel again, nothing else. Shows the estimate and asks first."""
    state = get_state(ctx)
    client = state.client()
    ids = [normalize_id(p, "P") for value in pids or [] for p in parse_selection(value)] or None
    plan = state.ws_call(client.rescore_points, ids, dry_run=True)
    point_ids = [str(p) for p in plan.get("point_ids") or []]
    skipped = {str(k): str(v) for k, v in (plan.get("skipped") or {}).items()}
    estimate = plan.get("estimate") or {}

    def show_skipped() -> None:
        for pid, reason in skipped.items():
            state.text(
                msg("cli.point.rescore_skipped", id=pid, reason=label(f"cli.point.rescore_skip.{reason}", reason)),
                style="dim",
            )

    if not point_ids:  # nothing to do is not an error (a fresh project has no old-rubric scores)
        def show_nothing() -> None:
            state.text(msg("cli.point.nothing_to_rescore"), style="green")
            show_skipped()

        state.result({"job": None, "point_ids": [], "skipped": skipped, "estimate": estimate}, show_nothing)
        return
    currency = estimate.get("currency")
    amount = estimate.get("amount")
    cost = render.money(amount, currency) if amount is not None else msg("cli.point.rescore_unknown_cost")
    if not state.json_output:
        state.text(msg("cli.point.rescore_points", count=len(point_ids), ids=", ".join(point_ids)))
        if amount is None:
            state.text(msg("cli.point.rescore_estimate_unknown"), style="yellow")
        else:
            state.text(
                msg(
                    "cli.point.rescore_estimate",
                    per_point=render.money(estimate.get("per_point"), currency),
                    total=cost,
                    basis=msg(f"cli.point.rescore_basis.{_rescore_basis(estimate.get('basis'))}"),
                )
            )
        show_skipped()
    confirm(state, msg("cli.point.rescore_confirm", count=len(point_ids), cost=cost), yes=yes)
    job = state.ws_call(client.rescore_points, point_ids, budget=budget)

    def show() -> None:
        jid = render.s(job.get("id"))
        state.text(msg("cli.point.rescore_started", count=len(point_ids), id=jid), style="green")
        state.text(msg("cli.point.verify_follow_hint", id=jid), style="dim")

    state.result({"job": job, "point_ids": point_ids, "skipped": skipped, "estimate": estimate}, show)


@point_app.command("assess", cls=LocalizedCommand)
@cli_command
def point_assess(
    ctx: typer.Context,
    pids: Annotated[list[str], typer.Argument()],
    venue: Annotated[list[str] | None, typer.Option("--venue")] = None,
    budget: Annotated[float | None, typer.Option("--budget", min=0)] = None,
    model: Annotated[list[str] | None, typer.Option("--model", "-m")] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Assess verified points against venues in a background job (``POST …/points:assess``, plan D11a):
    the judge panel plus the ``venue_assessor`` models, one verdict per point and venue. ``--venue`` (several
    times; profile ids or short names) names the venues; without it each point's primary venue, its own venue
    and the configured targets. Shows the plan and asks first; records verdicts only (no status change)."""
    state = get_state(ctx)
    client = state.client()
    models = parse_model_options(model)
    ids = list(dict.fromkeys(normalize_id(p, "P") for value in pids for p in parse_selection(value)))
    targets: list[str] | None = None
    if venue:
        from orange_cli.commands.venues import _catalog, _profiles, find_profile

        profiles = _profiles(_catalog(state))
        targets = list(dict.fromkeys(str(find_profile(profiles, v)["id"]) for v in venue))
    plan = state.ws_call(client.assess_points, ids, targets=targets, dry_run=True)
    point_ids = [str(p) for p in plan.get("point_ids") or []]
    skipped = {str(k): str(v) for k, v in (plan.get("skipped") or {}).items()}
    per_point = {str(k): [str(t) for t in v or []] for k, v in (plan.get("targets") or {}).items()}

    def show_skipped() -> None:
        for pid, reason in skipped.items():
            state.text(
                msg("cli.point.assess_skipped", id=pid, reason=label(f"cli.point.assess_skip.{reason}", reason)),
                style="dim",
            )

    todo = [pid for pid in point_ids if per_point.get(pid)]
    if not todo:  # nothing assessable is not an error: say why
        def show_nothing() -> None:
            state.text(msg("cli.point.nothing_to_assess"), style="yellow")
            for pid in point_ids:
                state.text(msg("cli.point.assess_no_targets", id=pid), style="dim")
            show_skipped()

        state.result({"job": None, "point_ids": [], "skipped": skipped, "targets": per_point}, show_nothing)
        return
    if not state.json_output:
        for pid in todo:
            state.text(msg("cli.point.assess_targets", id=pid, targets=", ".join(per_point[pid])))
        for pid in point_ids:
            if pid not in todo:
                state.text(msg("cli.point.assess_no_targets", id=pid), style="dim")
        if not venue:
            state.text(msg("cli.point.assess_default_targets"), style="dim")
        state.text(msg("cli.point.assess_cost_note"), style="dim")
        show_skipped()
    total = sum(len(per_point[pid]) for pid in todo)
    confirm(state, msg("cli.point.assess_confirm", count=len(todo), targets=total), yes=yes)
    job = state.ws_call(client.assess_points, todo, targets=targets, budget=budget, models=models)

    def show() -> None:
        jid = render.s(job.get("id"))
        state.text(msg("cli.point.assess_started", count=len(todo), id=jid), style="green")
        state.text(msg("cli.point.verify_follow_hint", id=jid), style="dim")

    state.result({"job": job, "point_ids": todo, "skipped": skipped, "targets": per_point}, show)


@point_app.command("evidence", cls=LocalizedCommand)
@cli_command
def point_evidence(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    metric: Annotated[str | None, typer.Option("--metric")] = None,
    better: Annotated[Better | None, typer.Option("--better")] = None,
    method: Annotated[list[str] | None, typer.Option("--method")] = None,
    baseline: Annotated[list[str] | None, typer.Option("--baseline")] = None,
    ablation: Annotated[list[str] | None, typer.Option("--ablation")] = None,
    split: Annotated[str | None, typer.Option("--split")] = None,
    rigor: Annotated[list[str] | None, typer.Option("--rigor")] = None,
    note: Annotated[list[str] | None, typer.Option("--note")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Record experiment evidence for a point from imported runs (``POST …/points/{pid}/evidence``).
    Always previews first; asks before recording. Without options: show what is recorded and the
    point's runs."""
    state = get_state(ctx)
    client = state.client()
    point = _get_point(state, client, pid)
    real_id = str(point.get("id") or normalize_id(pid, "P"))
    required = {"--metric": metric, "--better": better, "--method": method, "--baseline": baseline}
    extra = [split, ablation, rigor, note]
    if not any(required.values()) and not any(extra) and not dry_run:
        _show_evidence(state, client, point, real_id)
        return
    missing = [name for name, value in required.items() if not value]
    if missing:
        raise typer.BadParameter(msg("cli.point.evidence.missing_options", options=", ".join(missing)))
    body: dict[str, Any] = {
        "metric": metric,
        "better": better.value if better else None,
        "method": _run_ids(method),
        "baseline": _run_ids(baseline),
        "ablation": _run_ids(ablation),
        "rigor": _rigor_answers(rigor),
        "rigor_notes": _rigor_notes(note),
    }
    if split is not None:
        body["split"] = split
    try:
        preview = state.ws_call(client.record_evidence, real_id, {**body, "dry_run": True})
    except OrangeApiError as exc:
        _show_evidence_error_details(state, exc)
        raise
    assessment = preview.get("assessment") or {}
    if not state.json_output:
        state.print(render.evidence_block(preview.get("evidence") or {}))
        for hint in evidence_hints(real_id, preview.get("evidence") or {}):
            state.text(hint, style="yellow")
        status = preview.get("status") or {}
        state.text(_status_line(status.get("from"), status.get("to")))
        line = render.conclusion_line(preview)
        if line is not None:
            state.print(line)
        if int((preview.get("evidence") or {}).get("e_score") or 0) < 3:
            state.text(msg("points.evidence.lowers_verdict"), style="yellow")
        if assessment.get("planned"):
            state.text(msg("cli.point.evidence.targets", targets=", ".join(assessment["targets"])))
        else:
            state.text(
                msg("cli.point.evidence.wont_assess", reason=_not_assessed_reason(assessment.get("reason"))),
                style="yellow",
            )
        if before := point.get("experiment_evidence"):
            state.text(msg("points.evidence.replaces", evidence=render.evidence_line(before)), style="yellow")
    if dry_run:
        state.result(preview, lambda: state.text(msg("cli.point.evidence.dry_run"), style="dim"))
        return
    confirm(state, msg("cli.point.evidence.confirm", id=real_id), yes=yes)
    # what was previewed: another revision, or another plan by now, is a conflict
    seen = {"revision": preview.get("revision"), "plan_seq": preview.get("plan_seq")}
    result = state.ws_call(client.record_evidence, real_id, {**body, **seen})

    def show() -> None:
        state.text(msg("cli.point.evidence.done", id=real_id), style="green")
        outcome = result.get("assessment") or {}
        targets = outcome.get("targets") or []
        if outcome.get("planned"):
            state.text(msg("cli.point.evidence.assessing", id=real_id, count=len(targets)))
        else:
            state.text(
                msg("cli.point.evidence.not_assessed", reason=_not_assessed_reason(outcome.get("reason"))),
                style="yellow",
            )

    state.result(result, show)


def _run_ids(values: list[str] | None) -> list[str]:
    """``--method R0001,R0002`` (repeatable) → ids without duplicates."""
    out = [normalize_id(part.strip(), "R") for value in values or [] for part in value.split(",") if part.strip()]
    return list(dict.fromkeys(out))


def _rigor_answers(values: list[str] | None) -> dict[str, bool]:
    """``ITEM=yes|no`` (repeatable); ``all=yes`` first, a named item overrides it."""
    everything: dict[str, bool] = {}
    named: dict[str, bool] = {}
    for value in values or []:
        item, _, answer = value.partition("=")
        item, answer = item.strip(), answer.strip().lower()
        if answer not in ("yes", "no") or (item != "all" and item not in render.RIGOR_ITEMS):
            raise typer.BadParameter(
                msg("cli.point.evidence.bad_rigor", value=value, items=", ".join(render.RIGOR_ITEMS))
            )
        if item == "all":
            everything = dict.fromkeys(render.RIGOR_ITEMS, answer == "yes")
        else:
            named[item] = answer == "yes"
    return {**everything, **named}


def _rigor_notes(values: list[str] | None) -> dict[str, str]:
    notes: dict[str, str] = {}
    for value in values or []:
        item, sep, text = value.partition("=")
        item, text = item.strip(), text.strip()
        if not sep or not text or item not in render.RIGOR_ITEMS:
            raise typer.BadParameter(
                msg("cli.point.evidence.bad_note", value=value, items=", ".join(render.RIGOR_ITEMS))
            )
        notes[item] = text
    return notes


def _status_line(before: Any, after: Any) -> str:
    first = label(f"points.status.{before}", str(before))
    if before == after:
        return msg("cli.point.evidence.status_same", status=first)
    return msg("cli.point.evidence.status_change", **{"from": first, "to": label(f"points.status.{after}", str(after))})


def _not_assessed_reason(reason: Any) -> str:
    """The wording of the fine-assessment / assess-skip reasons, plus ``no_targets``."""
    if reason == "no_targets":
        return msg("cli.point.evidence.no_targets")
    for prefix in ("cli.point.fine_assessment.reason.", "cli.point.assess_skip."):
        text = label(prefix + str(reason), "")
        if text:
            return text
    return str(reason)


def _show_evidence_error_details(state: AppState, exc: OrangeApiError) -> None:
    details = exc.details or {}
    if exc.code == "point.evidence_runs_refused":
        for item in details.get("runs") or []:
            reason = str(item.get("reason"))
            state.note(f"{item.get('run')}: {label(f'points.evidence.run_reason.{reason}', reason)}")
    elif exc.code == "point.evidence_split_ambiguous" and details.get("splits"):
        splits = [split or msg("cli.point.evidence.no_split") for split in details["splits"]]
        state.note(msg("cli.point.evidence.splits", splits=", ".join(splits)))
    elif exc.code == "point.evidence_metric_unknown" and details.get("available"):
        state.note(msg("cli.point.evidence.available", metrics=", ".join(details["available"])))


def _show_evidence(state: AppState, client: OrangeClient, point: dict[str, Any], pid: str) -> None:
    runs = state.ws_call(client.list_runs, point=pid)
    metrics: dict[str, set[str]] = {}
    for entry in state.ws_call(client.list_ledger, point=pid):
        metrics.setdefault(str(entry.get("run_id")), set()).add(str(entry.get("name")))
    listed = [{**run, "metric_names": sorted(metrics.get(str(run.get("id")), set()))} for run in runs]
    evidence = point.get("experiment_evidence")
    since = [] if state.json_output else _evidence_since(state, client, point)

    def show() -> None:
        if evidence:
            state.print(render.evidence_block(evidence, since))
        else:
            state.text(msg("points.evidence.none"), style="dim")
        if not listed:
            state.text(msg("cli.point.evidence.no_runs", id=pid), style="yellow")
        for run in listed:
            state.text(
                msg(
                    "cli.point.evidence.run_line",
                    run=str(run.get("id")),
                    status=label(f"compute.run_status.{run.get('status')}", str(run.get("status"))),
                    metrics=", ".join(run["metric_names"]) or "—",
                )
            )

    state.result({"point_id": pid, "experiment_evidence": evidence, "runs": listed}, show)


def _rescore_basis(basis: Any) -> str:
    """``ledger`` (every part from this project's earlier calls), ``catalog`` (none) or ``mixed``."""
    kinds = set(basis.values()) if isinstance(basis, dict) else set()
    if kinds == {"ledger"}:
        return "ledger"
    if "ledger" in kinds:
        return "mixed"
    return "catalog"


def _field_label(name: str) -> str:
    """Localized name of a point field (the headings of the generated point.md)."""
    if name == "title":
        return msg("cli.col.title")
    return label(f"points.view.heading.{name}", name)


@point_app.command("sync", cls=LocalizedCommand)
@cli_command
def point_sync(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    """Import edits of ``points/<id>-<slug>/point.md``: the server compares the file with the point
    (three-way check), applies the edited sections and rewrites the view; nothing is written on
    conflicts (exit status 1)."""
    state = get_state(ctx)
    client = state.client()
    response = state.ws_call(client.sync_point, normalize_id(pid, "P"))
    sync = response.get("result") if isinstance(response, dict) else None
    sync = sync if isinstance(sync, dict) else {}
    point = response.get("point") if isinstance(response, dict) else None
    real_id = str(sync.get("point_id") or normalize_id(pid, "P"))
    patch = sync.get("patch") if isinstance(sync.get("patch"), dict) else {}
    conflicts = [c for c in sync.get("conflicts") or [] if isinstance(c, dict)]
    missing = [str(f) for f in sync.get("missing_fields") or []]
    payload: dict[str, Any] = {
        "point_id": real_id,
        "patch": patch,
        "conflicts": conflicts,
        "missing_fields": missing,
        "applied": bool(patch) and not conflicts,
        "point": point,
    }

    def show_missing() -> None:
        if missing:
            state.text(msg("cli.point.sync_missing", id=real_id, fields=", ".join(missing)), style="yellow")

    if conflicts:
        if state.json_output:
            state.emit_json(payload)
        else:
            state.text(msg("cli.point.sync_conflicts", id=real_id, count=len(conflicts)), style="bold red")
            table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
            table.add_column(msg("cli.col.field"))
            table.add_column(msg("cli.point.sync_file_value"), overflow="fold")
            table.add_column(msg("cli.point.sync_current_value"), overflow="fold")
            for c in conflicts:
                table.add_row(
                    render.cell(c.get("field")),
                    render.cell(c.get("file_value")),
                    render.cell(c.get("current_value")),
                )
            state.print(table)
            show_missing()
            state.text(msg("cli.point.sync_conflict_hint"), style="dim")
        raise typer.Exit(1)

    def show() -> None:
        if patch:
            names = ("、" if state.locale.startswith("zh") else ", ").join(_field_label(f) for f in patch)
            state.text(msg("cli.point.sync_done", id=real_id, fields=names), style="green")
        else:
            state.text(msg("cli.point.sync_nothing", id=real_id))
        show_missing()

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
