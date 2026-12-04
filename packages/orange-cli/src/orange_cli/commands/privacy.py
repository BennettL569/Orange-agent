"""``orange privacy …`` (plan §5.18): what leaves this computer, and the local crash reports.

* ``orange privacy dataflow`` — the data-flow report of the server (``GET /privacy/dataflow``), for the
  current project when run inside one (``--app``: machine-wide settings only);
* ``orange privacy crash-reports list | show <id> | clear`` — the scrubbed crash reports kept on this
  computer when ``[telemetry] crash_reports`` is on (nothing is ever sent).
"""

from __future__ import annotations

from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.state import AppState, LocalizedCommand, LocalizedGroup, cli_command, get_state, label, msg

__all__ = ["crash_app", "privacy_app"]

privacy_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
crash_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
privacy_app.add_typer(crash_app, name="crash-reports")

_STATUS_STYLE = {"local": "cyan", "active": "yellow", "off": "dim", "refused": "green"}


def _status(entry: dict[str, Any]) -> Text:
    status = str(entry.get("status") or "active")
    text = label(f"privacy.status.{status}", status)
    reason = entry.get("reason")
    if isinstance(reason, str) and reason:
        text = f"{text} ({label(f'privacy.reason.{reason}', reason)})"
    return Text(text, style=_STATUS_STYLE.get(status, ""))


def _feature(entry: dict[str, Any]) -> str:
    feature = str(entry.get("feature") or "")
    role = entry.get("role")
    if isinstance(role, str) and role:
        name = label(f"models.role.{role}.name", role)
        models = [m for m in entry.get("models") or [] if isinstance(m, dict)]
        refs = ", ".join(render.s(m.get("ref")) for m in models)
        return f"{name}: {refs}" if refs else name
    for prefix in ("components.install.", "compute.ssh."):
        if feature.startswith(prefix):
            return msg(f"privacy.feature.{prefix.rstrip('.')}", id=feature.removeprefix(prefix))
    return label(f"privacy.feature.{feature}", feature)


def _render(state: AppState, report: dict[str, Any], show_off: bool) -> None:
    state.text(msg("cli.privacy.telemetry_none"), style="green")
    if report.get("local_models_only"):
        state.text(msg("cli.privacy.mode.local_only"), style="bold")
    if report.get("zdr_only"):
        state.text(msg("cli.privacy.mode.zdr_only"), style="bold")
    state.text(
        msg(
            "cli.privacy.external_search",
            mode=label(
                f"privacy.external_search.{report.get('external_search')}",
                render.s(report.get("external_search")),
            ),
        ),
        style="dim",
    )
    entries = [e for e in report.get("entries") or [] if isinstance(e, dict)]
    hidden = 0
    groups: dict[str, list[dict[str, Any]]] = {}
    for entry in entries:
        if not show_off and entry.get("status") == "off" and entry.get("reason") == "not_routed":
            hidden += 1
            continue
        groups.setdefault(str(entry.get("group")), []).append(entry)
    for group, rows in groups.items():
        table = Table(
            show_header=True,
            header_style="bold",
            box=None,
            pad_edge=False,
            title=label(f"privacy.group.{group}", group),
            title_justify="left",
        )
        table.add_column(msg("cli.privacy.col.feature"))
        table.add_column(msg("cli.privacy.col.endpoints"))
        table.add_column(msg("cli.privacy.col.sends"))
        table.add_column(msg("cli.privacy.col.when"))
        table.add_column(msg("cli.privacy.col.status"))
        for entry in rows:
            sends = "; ".join(label(f"privacy.sends.{s}", s) for s in entry.get("sends") or [])
            if entry.get("contact_email"):
                sends = f"{sends}; {msg('privacy.contact_email')}" if sends else msg("privacy.contact_email")
            table.add_row(
                render.cell(_feature(entry)),
                render.cell(", ".join(entry.get("endpoints") or []) or "—"),
                render.cell(sends),
                render.cell(label(f"privacy.when.{entry.get('when')}", render.s(entry.get("when")))),
                _status(entry),
            )
        state.print(table)
    if hidden:
        state.text(msg("cli.privacy.hidden_unrouted", count=hidden), style="dim")


@privacy_app.command("dataflow", cls=LocalizedCommand)
@cli_command
def privacy_dataflow(
    ctx: typer.Context,
    app_only: Annotated[bool, typer.Option("--app")] = False,
    show_off: Annotated[bool, typer.Option("--all")] = False,
) -> None:
    state = get_state(ctx)
    workspace = None if app_only or state.workspace(required=False) is None else state.open_on_server()
    report = state.client().privacy_dataflow(workspace=workspace)
    state.result(report, lambda: _render(state, report, show_off))


# --- crash reports ---------------------------------------------------------------------------------


@crash_app.command("list", cls=LocalizedCommand)
@cli_command
def crash_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    data = state.client().list_crash_reports()
    reports = [r for r in data.get("items") or [] if isinstance(r, dict)]

    def show() -> None:
        state.text(
            msg("cli.privacy.crash.enabled" if data.get("enabled") else "cli.privacy.crash.disabled"),
            style="dim",
        )
        if not reports:
            state.text(msg("cli.privacy.crash.none"), style="yellow")
            return
        table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        for col in ("id", "when", "error", "where"):
            table.add_column(msg(f"cli.privacy.crash.col.{col}"))
        for r in reports:
            where = r.get("where") or {}
            kind = render.s(where.get("kind"))
            place = " ".join(
                render.s(where.get(k)) for k in ("method", "route", "job_kind", "command") if where.get(k)
            )
            kind_label = label("privacy.crash.kind." + kind, kind)
            table.add_row(
                render.cell(r.get("id")),
                render.cell(render.s(r.get("created_at"))[:19]),
                render.cell(r.get("error_code") or r.get("exception_type")),
                render.cell(f"{kind_label} {place}"),
            )
        state.print(table)

    state.result(data, show)


@crash_app.command("show", cls=LocalizedCommand)
@cli_command
def crash_show(ctx: typer.Context, report_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    report = state.client().get_crash_report(report_id)

    def show() -> None:
        import json

        state.text(msg("cli.privacy.crash.show_hint"), style="dim")
        state.text(json.dumps(report, indent=2, ensure_ascii=False))

    state.result(report, show)


@crash_app.command("clear", cls=LocalizedCommand)
@cli_command
def crash_clear(ctx: typer.Context) -> None:
    state = get_state(ctx)
    data = state.client().clear_crash_reports()
    state.result(
        data,
        lambda: state.text(
            msg("cli.privacy.crash.cleared", count=int(data.get("removed") or 0)), style="green"
        ),
    )
