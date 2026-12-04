"""Optional components: ``orange component list|status|install|cancel|remove`` (plan §5.16).

Local embedding / reranking models, MinerU, GROBID and the TeX Live image are downloaded only when the
user installs them here; the server does the download in the background and this command follows its
progress (Ctrl-C asks the server to cancel). Everything goes through the HTTP SDK.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime
from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.commands.common import confirm, is_interactive
from orange_cli.sdk import OrangeClient
from orange_cli.state import AppState as CliState
from orange_cli.state import (
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    fail,
    get_state,
    label,
    msg,
)

__all__ = ["component_app"]

component_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

POLL_SECONDS = 1.0
LOG_LINES = 12
_STATE_STYLES = {
    "installed": "green",
    "outdated": "yellow",
    "installing": "cyan",
    "failed": "bold red",
    "unavailable": "dim",
    "not_installed": "",
}


def _table(*columns: tuple[str, dict[str, Any]]) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for title, opts in columns:
        table.add_column(title, **opts)
    return table


def _size_mb(mb: Any) -> str:
    if not isinstance(mb, (int, float)):
        return "—"
    return (
        msg("cli.component.size_gb", gb=f"{mb / 1000:.1f}")
        if mb >= 1000
        else msg("cli.component.size_mb", mb=int(mb))
    )


def _bytes(value: Any) -> str:
    if not isinstance(value, (int, float)):
        return "—"
    return _size_mb(round(value / 1_000_000))


def _title(c: dict[str, Any]) -> str:
    cid = str(c.get("id"))
    return label(f"components.{cid}.title", cid)


def _provides(c: dict[str, Any]) -> str:
    return ", ".join(label(f"components.provides.{p}", str(p)) for p in c.get("provides") or [])


def _state_text(c: dict[str, Any]) -> Text:
    state = str(c.get("state") or "")
    text = label(f"components.state.{state}", state)
    reason = c.get("unavailable_reason")
    if state == "unavailable" and reason:
        text = f"{text} ({label(f'components.unavailable.{reason}', str(reason))})"
    progress = c.get("progress")
    if state == "installing" and isinstance(progress, dict):
        text = f"{text} ({_step_text(progress)})"
    return Text(text, style=_STATE_STYLES.get(state, ""))


def _step_text(progress: dict[str, Any]) -> str:
    step = str(progress.get("step") or "")
    return msg(
        "cli.component.step",
        index=int(progress.get("index") or 0) + 1,
        total=progress.get("total") or "?",
        step=label(f"components.step.{step}", step),
    )


def _license_text(c: dict[str, Any]) -> str:
    text = str(c.get("license") or "—")
    return f"{text} *" if c.get("license_review") else text


def _error_text(error: dict[str, Any]) -> str:
    code = str(error.get("code") or "components.error")
    details = error.get("details") if isinstance(error.get("details"), dict) else {}
    scalars = {k: v for k, v in details.items() if isinstance(v, (str, int, float))}
    if "step" in scalars:
        scalars["step"] = label(f"components.step.{scalars['step']}", str(scalars["step"]))
    return label(f"errors.{code}", str(error.get("message") or code), **scalars)


def _elapsed(started_at: Any) -> str:
    if not isinstance(started_at, str):
        return ""
    try:
        start = datetime.fromisoformat(started_at.replace("Z", "+00:00"))
    except ValueError:
        return ""
    seconds = max(0, int((datetime.now(UTC) - start).total_seconds()))
    return f"{seconds // 60}:{seconds % 60:02d}"


# ============================================================================================
# list / status
# ============================================================================================


def _render_list(state: CliState, rows: list[dict[str, Any]], *, paths: bool = False) -> None:
    columns: list[tuple[str, dict[str, Any]]] = [
        (msg("cli.col.id"), {}),
        (msg("cli.component.col.provides"), {"overflow": "fold"}),
        (msg("cli.component.col.state"), {"overflow": "fold"}),
        (msg("cli.component.col.version"), {}),
        (msg("cli.component.col.size"), {"justify": "right"}),
        (msg("cli.component.col.license"), {"overflow": "fold"}),
    ]
    if paths:
        columns.append((msg("cli.component.col.path"), {"overflow": "fold"}))
    table = _table(*columns)
    for c in rows:
        values: list[Any] = [
            render.cell(c.get("id")),
            render.cell(_provides(c)),
            _state_text(c),
            render.cell(c.get("installed_version") or c.get("version")),
            render.cell(_size_mb(c.get("approx_download_mb"))),
            render.cell(_license_text(c)),
        ]
        if paths:
            values.append(render.cell(c.get("path") if c.get("state") in ("installed", "outdated") else "—"))
        table.add_row(*values)
    state.print(table)
    if any(c.get("license_review") for c in rows):
        state.text(msg("cli.component.license_note"), style="dim")
    if not any(c.get("state") in ("installed", "outdated", "installing") for c in rows):
        state.text(msg("cli.component.install_hint"), style="dim")


@component_app.command("list", cls=LocalizedCommand)
@cli_command
def component_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    rows = [c for c in state.client().list_components() if isinstance(c, dict)]
    state.result({"items": rows}, lambda: _render_list(state, rows))


def _render_detail(state: CliState, c: dict[str, Any]) -> None:
    cid = str(c.get("id"))
    state.text(f"{_title(c)} ({cid})", style="bold")
    description = label(f"components.{cid}.description", "")
    if description:
        state.text(description, style="dim")
    rows: list[tuple[str, Any]] = [
        (msg("cli.component.field.state"), _state_text(c)),
        (msg("cli.component.field.provides"), _provides(c)),
        (msg("cli.component.field.version"), c.get("installed_version") or c.get("version")),
        (msg("cli.component.field.license"), f"{c.get('license')} — {c.get('license_url')}"),
        (msg("cli.component.field.homepage"), c.get("homepage")),
        (msg("cli.component.field.size"), _size_mb(c.get("approx_download_mb"))),
    ]
    if c.get("image"):
        rows.append((msg("cli.component.field.image"), c.get("image")))
    if c.get("requirements"):
        rows.append((msg("cli.component.field.packages"), ", ".join(map(str, c["requirements"]))))
    if c.get("model_ids"):
        rows.append((msg("cli.component.field.models"), ", ".join(map(str, c["model_ids"]))))
    if c.get("isolation"):
        rows.append(
            (
                msg("cli.component.field.isolation"),
                label(f"components.isolation.{c['isolation']}", str(c["isolation"])),
            )
        )
    rows.append((msg("cli.component.field.path"), c.get("path")))
    if c.get("installed_at"):
        rows.append((msg("cli.component.field.installed_at"), c.get("installed_at")))
    if c.get("disk_bytes") is not None:
        rows.append((msg("cli.component.field.disk"), _bytes(c.get("disk_bytes"))))
    record = c.get("record") if isinstance(c.get("record"), dict) else {}
    for model in record.get("models") or []:
        if isinstance(model, dict):
            source = label(f"components.source.{model.get('source')}", str(model.get("source")))
            revision = model.get("revision")
            text = f"{model.get('name')} ({source}{', ' + str(revision)[:12] if revision else ''})"
            rows.append((msg("cli.component.field.model_files"), text))
    if isinstance(record.get("docker"), dict) and record["docker"].get("digest"):
        rows.append((msg("cli.component.field.digest"), record["docker"]["digest"]))
    if isinstance(record.get("license_accepted"), dict):
        rows.append((msg("cli.component.field.license_accepted"), record["license_accepted"].get("at")))
    sources = c.get("download_sources") if isinstance(c.get("download_sources"), dict) else {}
    if c.get("state") not in ("installed",):
        for key, value in sources.items():
            rows.append((label(f"cli.component.source.{key}", str(key)), value))
    state.print(render.kv_table(rows))
    error = c.get("error")
    if isinstance(error, dict):
        state.text(msg("cli.component.last_error", message=_error_text(error)), style="bold red")
    _render_log(state, c)
    if c.get("state") == "outdated":
        state.text(msg("cli.component.outdated_hint", id=cid), style="yellow")


def _render_log(state: CliState, c: dict[str, Any], lines: int = LOG_LINES) -> None:
    tail = [str(x) for x in c.get("log_tail") or []][-lines:]
    if tail and c.get("state") in ("failed", "installing"):
        state.text(msg("cli.component.log_tail"), style="dim")
        for line in tail:
            state.text(f"  {line}", style="dim")
    if c.get("log_path") and c.get("state") == "failed":
        state.text(msg("cli.component.log_path", path=c.get("log_path")), style="dim")


@component_app.command("status", cls=LocalizedCommand)
@cli_command
def component_status(
    ctx: typer.Context,
    component_id: Annotated[str | None, typer.Argument()] = None,
    check: Annotated[bool, typer.Option("--check")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    if component_id is None:
        rows = [c for c in client.list_components() if isinstance(c, dict)]
        state.result({"items": rows}, lambda: _render_list(state, rows, paths=True))
        return
    view = client.get_component(component_id)
    result = client.check_component(component_id) if check else None

    def show() -> None:
        _render_detail(state, view)
        if result is not None:
            if result.get("ok"):
                state.text(msg("cli.component.check_ok", id=component_id), style="green")
            else:
                details = result.get("details") if isinstance(result.get("details"), dict) else {}
                error = details.get("error") if isinstance(details.get("error"), dict) else None
                reason = (
                    _error_text(details)
                    if "code" in details
                    else (str(error.get("message")) if error else str(details.get("reason") or "—"))
                )
                state.text(
                    msg("cli.component.check_failed", id=component_id, reason=reason), style="bold red"
                )

    state.result({**view, "check": result} if result is not None else view, show)
    if result is not None and not result.get("ok"):
        raise typer.Exit(1)


# ============================================================================================
# install / cancel / remove
# ============================================================================================

#: What runs offline differs: uv components (sandboxed workers) vs the Docker images.
_PRIVACY_NOTES = {
    "grobid": "cli.component.privacy_note_grobid",
    "texlive": "cli.component.privacy_note_texlive",
}

_NEXT_HINTS = {
    "qwen3-embedding": "cli.component.next.qwen3_embedding",
    "qwen3-reranker": "cli.component.next.qwen3_reranker",
    "mineru": "cli.component.next.mineru",
    "grobid": "cli.component.next.grobid",
    "texlive": "cli.component.next.texlive",
}


def _show_plan(state: CliState, c: dict[str, Any]) -> None:
    state.text(
        msg(
            "cli.component.plan", title=_title(c), id=c.get("id"), size=_size_mb(c.get("approx_download_mb"))
        ),
        style="bold",
    )
    sources = c.get("download_sources") if isinstance(c.get("download_sources"), dict) else {}
    rows = [(label(f"cli.component.source.{k}", str(k)), v) for k, v in sources.items()]
    rows.append((msg("cli.component.field.license"), f"{c.get('license')} — {c.get('license_url')}"))
    rows.append((msg("cli.component.field.path"), c.get("path")))
    state.print(render.kv_table(rows))
    if c.get("kind") == "docker":
        state.text(msg("cli.component.docker_note"), style="dim")
    state.text(msg(_PRIVACY_NOTES.get(str(c.get("id")), "cli.component.privacy_note")), style="dim")


def _follow(state: CliState, client: OrangeClient, component_id: str) -> dict[str, Any]:
    """Poll until the installation ends; Ctrl-C cancels it on the server."""
    last_step: tuple[Any, Any] | None = None
    try:
        while True:
            view = client.get_component(component_id)
            if view.get("state") != "installing":
                return view
            progress = view.get("progress") if isinstance(view.get("progress"), dict) else {}
            key = (progress.get("step"), progress.get("index"))
            if key != last_step:
                last_step = key
                elapsed = _elapsed(progress.get("started_at"))
                state.note(f"{_step_text(progress)}  {elapsed}".rstrip(), style="cyan")
            time.sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        state.note(msg("cli.component.cancelling"))
        try:
            client.cancel_component_install(component_id)
        finally:
            state.note(msg("cli.component.cancelled", id=component_id))
        raise


@component_app.command("install", cls=LocalizedCommand)
@cli_command
def component_install(
    ctx: typer.Context,
    component_id: Annotated[str, typer.Argument()],
    accept_license: Annotated[bool, typer.Option("--accept-license")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
    reinstall: Annotated[bool, typer.Option("--reinstall")] = False,
    no_follow: Annotated[bool, typer.Option("--no-follow")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    view = client.get_component(component_id)
    current = view.get("state")
    if current == "installing":
        state.note(msg("cli.component.already_installing", id=component_id))
    elif current == "installed" and not reinstall:
        state.result(
            view, lambda: state.text(msg("cli.component.already_installed", id=component_id), style="green")
        )
        return
    else:
        if not state.json_output:
            _show_plan(state, view)
        if view.get("license_review") and not accept_license and not state.json_output and is_interactive():
            question = msg(
                "cli.component.accept_license", license=view.get("license"), url=view.get("license_url")
            )
            if typer.confirm(question, default=False):
                accept_license = True
                yes = True  # the licence question already asked for the download
            else:
                state.note(msg("cli.aborted"))
                raise typer.Exit(1)
        if not (view.get("license_review") and not accept_license):
            # without the licence the server refuses (components.license_not_accepted): no prompt first
            confirm(
                state,
                msg("cli.component.confirm_install", size=_size_mb(view.get("approx_download_mb"))),
                yes=yes,
            )
        view = client.install_component(component_id, accept_license=accept_license)
    if no_follow:
        state.result(view, lambda: state.text(msg("cli.component.started", id=component_id), style="green"))
        return
    final = _follow(state, client, component_id)
    if final.get("state") in ("installed", "outdated"):

        def done() -> None:
            state.text(msg("cli.component.installed", title=_title(final), id=component_id), style="green")
            hint = _NEXT_HINTS.get(component_id)
            if hint:
                state.text(msg(hint), style="dim")

        state.result(final, done)
        return
    error = final.get("error") if isinstance(final.get("error"), dict) else {}
    if not state.json_output:
        _render_log(state, final)
    details = dict(error.get("details") or {}) if isinstance(error.get("details"), dict) else {}
    if "step" in details and not state.json_output:
        details["step"] = label(f"components.step.{details['step']}", str(details["step"]))
    fail(
        state, str(error.get("code") or "components.install_failed"), str(error.get("message") or ""), details
    )


@component_app.command("cancel", cls=LocalizedCommand)
@cli_command
def component_cancel(ctx: typer.Context, component_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    view = state.client().cancel_component_install(component_id)
    state.result(view, lambda: state.text(msg("cli.component.cancelled", id=component_id), style="green"))


@component_app.command("remove", cls=LocalizedCommand)
@cli_command
def component_remove(
    ctx: typer.Context,
    component_id: Annotated[str, typer.Argument()],
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    client = state.client()
    view = client.get_component(component_id)
    if view.get("state") in ("not_installed", "unavailable") and not view.get("log_path"):
        state.result(
            {"removed": component_id, "was_installed": False},
            lambda: state.text(msg("cli.component.not_installed", id=component_id), style="dim"),
        )
        return
    confirm(
        state,
        msg("cli.component.confirm_remove", title=_title(view), id=component_id, path=view.get("path")),
        yes=yes,
    )
    client.remove_component(component_id)
    state.result(
        {"removed": component_id, "was_installed": True},
        lambda: state.text(msg("cli.component.removed", id=component_id), style="green"),
    )
