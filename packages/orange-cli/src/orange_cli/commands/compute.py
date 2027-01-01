"""Compute servers and runs: ``orange compute list|add|remove|test|default`` and
``orange run import|list|show|mark`` (plan §5.10). Everything goes through the HTTP SDK.

Orange does not run experiments itself: ``compute`` registers the servers you run computations
on (and checks that Orange can reach them over SSH), and ``run import`` brings in results computed
there — ``run.json``, ``metrics.jsonl``, ``stdout.log`` and artifacts — into the evidence ledger.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.commands import exp
from orange_cli.sdk import OrangeApiError
from orange_cli.state import AppState as CliState
from orange_cli.state import (
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    label,
    localized_error,
    msg,
)

__all__ = ["compute_app", "run_app"]

#: Warnings of an import that need no more than their own sentence.
_PLAIN_WARNINGS = (
    "data_manifest_differs",
    "time_without_zone",
    "start_without_time",
    "start_after_import",
    "start_too_early",
    "run_json_unreadable",
    "run_json_not_object",
)

compute_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
run_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)


class Mark(StrEnum):
    for_paper = "for_paper"
    void = "void"
    none = "none"


def _table(*columns: tuple[str, dict[str, Any]]) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for title, opts in columns:
        table.add_column(title, **opts)
    return table


def _target(b: dict[str, Any]) -> str:
    if b.get("builtin"):
        return msg("cli.compute.this_computer")
    host = render.s(b.get("host"))
    user = b.get("user")
    port = b.get("port")
    target = f"{user}@{host}" if user else host
    return f"{target}:{port}" if port else target


# ============================================================================================
# compute
# ============================================================================================


@compute_app.command("list", cls=LocalizedCommand)
@cli_command
def compute_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    client = state.client()
    workspace = state.ws_id() if state.workspace(required=False) is not None else None
    body = client.list_compute_backends(workspace)
    rows = [b for b in body.get("items", []) if isinstance(b, dict)]

    def show() -> None:
        table = _table(
            (msg("cli.col.id"), {}),
            (msg("cli.col.name"), {}),
            (msg("cli.compute.col.kind"), {}),
            (msg("cli.compute.col.target"), {"overflow": "fold"}),
            (msg("cli.compute.col.default"), {"justify": "center"}),
        )
        for b in rows:
            table.add_row(
                render.cell(b.get("id")),
                render.cell(b.get("label") or "—"),
                render.cell(label(f"compute.kind.{b.get('kind')}", render.s(b.get("kind")))),
                render.cell(_target(b)),
                render.check_mark(True) if b.get("is_default") else Text(""),
            )
        state.print(table)
        state.text(msg("cli.compute.execution_planned"), style="dim")
        if len(rows) <= 1:
            state.text(msg("cli.compute.add_hint"), style="dim")

    state.result(body, show)


@compute_app.command("add", cls=LocalizedCommand)
@cli_command
def compute_add(
    ctx: typer.Context,
    backend_id: Annotated[str, typer.Argument()],
    host: Annotated[str, typer.Option("--host")],
    user: Annotated[str | None, typer.Option("--user")] = None,
    port: Annotated[int | None, typer.Option("--port", min=1, max=65535)] = None,
    identity_file: Annotated[str | None, typer.Option("--identity-file")] = None,
    jump_host: Annotated[str | None, typer.Option("--jump")] = None,
    remote_workdir: Annotated[str | None, typer.Option("--workdir")] = None,
    name: Annotated[str | None, typer.Option("--label")] = None,
    notes: Annotated[str | None, typer.Option("--notes")] = None,
    replace: Annotated[bool, typer.Option("--replace")] = False,
) -> None:
    state = get_state(ctx)
    fields = {
        "kind": "ssh",
        "host": host,
        "user": user,
        "port": port,
        "identity_file": identity_file,
        "jump_host": jump_host,
        "remote_workdir": remote_workdir,
        "label": name,
        "notes": notes,
    }
    info = state.client().save_compute_backend(backend_id, fields, replace=replace)

    def show() -> None:
        state.text(msg("cli.compute.added", id=backend_id, target=_target(info)), style="green")
        state.text(msg("cli.compute.test_hint", id=backend_id), style="dim")

    state.result(info, show)


@compute_app.command("remove", cls=LocalizedCommand)
@cli_command
def compute_remove(ctx: typer.Context, backend_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    state.client().remove_compute_backend(backend_id)
    state.result(
        {"removed": backend_id}, lambda: state.text(msg("cli.compute.removed", id=backend_id), style="green")
    )


def _render_check(state: CliState, backend_id: str, report: dict[str, Any]) -> None:
    if report.get("ok"):
        latency = report.get("latency_ms")
        state.text(
            msg(
                "cli.compute.test_ok",
                id=backend_id,
                latency=int(latency) if isinstance(latency, (int, float)) else "—",
            ),
            style="green",
        )
        gpus = [g for g in report.get("gpus") or [] if isinstance(g, dict)]
        memory = report.get("memory_gb")
        rows = [
            (
                msg("cli.compute.field.os"),
                " ".join(
                    x for x in (render.s(report.get("os")), render.s(report.get("arch"))) if x and x != "—"
                )
                or "—",
            ),
            (
                msg("cli.compute.field.python"),
                render.s(report.get("python")) if report.get("python") else msg("cli.compute.python_missing"),
            ),
            (msg("cli.compute.field.cpus"), render.s(report.get("cpus"))),
            (
                msg("cli.compute.field.memory"),
                msg("cli.compute.memory_gb", gb=memory) if isinstance(memory, (int, float)) else "—",
            ),
            (msg("cli.compute.field.gpus"), _gpu_text(gpus)),
        ]
        state.print(render.kv_table(rows))
        for warning in report.get("warnings") or []:
            state.text("  " + label(f"compute.warning.{warning}", str(warning)), style="yellow")
        return
    code = report.get("code")
    details = report.get("details") if isinstance(report.get("details"), dict) else {}
    text = str(report.get("message") or "")
    if isinstance(code, str) and code:
        scalars = {k: v for k, v in details.items() if isinstance(v, (str, int, float))}
        text = label(f"errors.{code}", text or code, **scalars)
    state.text(msg("cli.compute.test_failed", id=backend_id, message=text or "—"), style="bold red")
    stderr = details.get("stderr")
    if isinstance(stderr, str) and stderr.strip():
        state.text(msg("cli.compute.ssh_said"), style="dim")
        for line in stderr.splitlines()[-4:]:
            state.text(f"  {line}", style="dim")


def _gpu_text(gpus: list[dict[str, Any]]) -> str:
    if not gpus:
        return msg("cli.compute.no_gpu")
    counts: dict[str, int] = {}
    for g in gpus:
        name = str(g.get("name") or "?")
        mem = g.get("memory_mb")
        key = f"{name} ({round(mem / 1024)} GB)" if isinstance(mem, (int, float)) and mem else name
        counts[key] = counts.get(key, 0) + 1
    return ", ".join(f"{n} × {k}" if n > 1 else k for k, n in counts.items())


@compute_app.command("test", cls=LocalizedCommand)
@cli_command
def compute_test(ctx: typer.Context, backend_id: Annotated[str, typer.Argument()] = "local") -> None:
    state = get_state(ctx)
    if not state.json_output:
        state.note(msg("cli.compute.testing", id=backend_id))
    report = state.client().test_compute_backend(backend_id)
    state.result(report, lambda: _render_check(state, backend_id, report))
    if not report.get("ok"):
        raise typer.Exit(1)


@compute_app.command("default", cls=LocalizedCommand)
@cli_command
def compute_default(ctx: typer.Context, backend_id: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    state.require_workspace()
    result = state.client().set_default_compute_backend(state.ws_id(), backend_id)
    state.result(result, lambda: state.text(msg("cli.compute.default_set", id=backend_id), style="green"))


# ============================================================================================
# runs
# ============================================================================================


def _parse_labels(values: list[str] | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for raw in values or []:
        key, sep, value = raw.partition("=")
        if not sep or not key.strip():
            raise CliError("cli.run.bad_label", f"labels are KEY=VALUE, got {raw!r}", details={"label": raw})
        out[key.strip()] = value.strip()
    return out


def _provenance_text(run: dict[str, Any]) -> Text:
    if run.get("provenance") == "complete":
        return Text(msg("compute.provenance.complete"), style="green")
    return Text(msg("compute.provenance.partial"), style="yellow")


def _mark_text(run: dict[str, Any]) -> Text:
    mark = str(run.get("mark") or "none")
    style = {"for_paper": "green", "void": "red"}.get(mark, "dim")
    return Text(label(f"compute.mark.{mark}", mark), style=style)


def _metrics_text(metrics: Any, limit: int = 3) -> str:
    if not isinstance(metrics, dict) or not metrics:
        return "—"
    parts = [f"{k}={render.fmt_num(v, 4)}" for k, v in list(metrics.items())[:limit]]
    more = len(metrics) - limit
    return ", ".join(parts) + (f" (+{more})" if more > 0 else "")


def _missing_text(run: dict[str, Any]) -> str:
    missing = run.get("missing_provenance") or []
    return ", ".join(label(f"compute.provenance.field.{m}", str(m)) for m in missing)


@run_app.command("import", cls=LocalizedCommand)
@cli_command
def run_import(
    ctx: typer.Context,
    paths: Annotated[list[Path], typer.Argument()],
    experiment: Annotated[str | None, typer.Option("--experiment", "-e")] = None,
    title: Annotated[str | None, typer.Option("--title")] = None,
    point: Annotated[str | None, typer.Option("--point", "-p")] = None,
    backend: Annotated[str | None, typer.Option("--backend")] = None,
    labels: Annotated[list[str] | None, typer.Option("--label")] = None,
    for_paper: Annotated[bool, typer.Option("--for-paper")] = False,
    allow_duplicate: Annotated[bool, typer.Option("--allow-duplicate")] = False,
) -> None:
    """One folder after the other. With ``--title`` the first one that is imported creates the experiment and the
    others join it. Folders that cannot be imported are listed at the end (exit code 1)."""
    state = get_state(ctx)
    client = state.client()
    about = {
        "point": point,
        "backend": backend,
        "labels": _parse_labels(labels),
        "mark": "for_paper" if for_paper else None,
        "allow_duplicate": allow_duplicate,
    }
    where = {"experiment": experiment, "title": title}

    def one(path: Path) -> dict[str, Any]:
        source = path.expanduser().resolve()
        if not source.exists():
            raise CliError("cli.path_missing", f"{source} does not exist", details={"path": str(source)})
        return state.ws_call(client.import_run, source, **where, **about)

    if len(paths) == 1:
        out = one(paths[0])
        state.result(out, lambda: (_show_import(state, out), _show_plan(state, out)))
        return
    done: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for path in paths:
        try:
            out = one(path)
        except (OrangeApiError, CliError) as exc:
            failed.append({"path": str(path), "code": exc.code, "message": exc.message, "details": exc.details})
            continue
        done.append(out)
        if title:
            where = {"experiment": (out.get("experiment") or {}).get("id"), "title": None}
        if not state.json_output:
            _show_import(state, out)

    def show() -> None:
        state.text(msg("cli.run.folders_done", done=len(done), total=len(paths)), style="bold")
        if done:
            _show_plan(state, done[-1])
        if failed:
            state.text(msg("cli.run.folders_failed"), style="red")
            for f in failed:
                text = localized_error(f["code"], f["message"], f["details"])
                state.text("  " + msg("cli.run.folder_failed", path=f["path"], message=text), style="red")

    state.result({"items": done, "errors": failed}, show)
    if failed:
        raise typer.Exit(1)


def _show_import(state: CliState, out: dict[str, Any]) -> None:
    run = out.get("run") if isinstance(out.get("run"), dict) else {}
    warnings = [w for w in out.get("warnings") or [] if isinstance(w, str)]
    experiment = out.get("experiment") if isinstance(out.get("experiment"), dict) else {}
    key = "cli.run.imported_new" if out.get("experiment_created") else "cli.run.imported"
    state.text(
        msg(
            key,
            run=render.s(run.get("id")),
            folder=render.s(run.get("folder")),
            experiment=render.s(experiment.get("id")),
            title=render.s(experiment.get("title")),
        ),
        style="green",
    )
    state.text(msg("cli.run.ledger_count", count=int(out.get("ledger_entries") or 0)), style="dim")
    for warning in warnings:
        if warning.startswith("duplicate_of:"):
            state.text(msg("cli.run.duplicate_of", run=warning.partition(":")[2]), style="yellow")
        elif warning.startswith("renamed:"):
            state.text(msg("cli.run.renamed", path=warning.partition(":")[2]), style="yellow")
        elif warning.startswith("env_lock_detected:"):
            state.text(msg("cli.run.env_lock_detected", path=warning.partition(":")[2]), style="dim")
        elif warning in _PLAIN_WARNINGS:
            state.text(msg(f"cli.run.{warning}"), style="yellow")
    if run.get("provenance") != "complete":
        state.text(msg("cli.run.partial", fields=_missing_text(run)), style="yellow")
    state.text(msg("cli.run.stored_at", dir=render.s(run.get("dir"))), style="dim")
    plan = out.get("plan") if isinstance(out.get("plan"), dict) else None
    if plan is not None:
        fields = {key: plan[key] for key in ("datasets", "not_counted")}
        text, style = exp.run_line({**plan["item"], "run": run.get("id"), **fields})
        state.text(text, style=style)


def _show_plan(state: CliState, out: dict[str, Any]) -> None:
    """How far the experiment plan is after the import, and what only the user can say."""
    plan = out.get("plan") if isinstance(out.get("plan"), dict) else None
    if plan is not None:
        pid = str((out.get("run") or {}).get("point_id") or (out.get("experiment") or {}).get("point_id") or "")
        for line, style in exp.after_import(pid, plan):
            state.text(line, style=style)


@run_app.command("list", cls=LocalizedCommand)
@cli_command
def run_list(
    ctx: typer.Context,
    experiment: Annotated[str | None, typer.Option("--experiment", "-e")] = None,
    point: Annotated[str | None, typer.Option("--point", "-p")] = None,
    mark: Annotated[Mark | None, typer.Option("--mark")] = None,
) -> None:
    state = get_state(ctx)
    rows = state.ws_call(
        state.client().list_runs, experiment=experiment, point=point, mark=mark.value if mark else None
    )
    rows = [r for r in rows if isinstance(r, dict)]

    def show() -> None:
        if not rows:
            state.text(msg("cli.run.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.id"), {}),
            (msg("cli.run.col.folder"), {"overflow": "fold"}),
            (msg("cli.run.col.experiment"), {}),
            (msg("cli.run.col.point"), {}),
            (msg("cli.run.col.status"), {}),
            (msg("cli.run.col.provenance"), {}),
            (msg("cli.run.col.mark"), {}),
            (msg("cli.run.col.metrics"), {"overflow": "fold"}),
        )
        for r in rows:
            table.add_row(
                render.cell(r.get("id")),
                render.cell(r.get("folder") or "—"),
                render.cell(r.get("experiment_id")),
                render.cell(r.get("point_id") or "—"),
                render.cell(label(f"compute.run_status.{r.get('status')}", render.s(r.get("status")))),
                _provenance_text(r),
                _mark_text(r),
                render.cell(_metrics_text(r.get("metrics"))),
            )
        state.print(table)
        state.text(msg("cli.run.count", count=len(rows)), style="dim")

    state.result({"items": rows}, show)


@run_app.command("show", cls=LocalizedCommand)
@cli_command
def run_show(ctx: typer.Context, rid: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    run = state.ws_call(state.client().get_run, rid)

    def show() -> None:
        record = run.get("record") if isinstance(run.get("record"), dict) else {}
        backend = run.get("backend_id") or "—"
        if run.get("backend_host"):
            backend = f"{backend} ({run['backend_host']})"
        seeds = run.get("seeds") if isinstance(run.get("seeds"), dict) else {}
        ledger = run.get("ledger") if isinstance(run.get("ledger"), list) else []
        files = record.get("files") if isinstance(record.get("files"), list) else []
        source = record.get("source") if isinstance(record.get("source"), dict) else {}
        rows: list[tuple[str, Any]] = [
            (msg("cli.run.col.folder"), render.s(source.get("original_name") or run.get("folder") or "—")),
            (msg("cli.run.col.experiment"), render.s(run.get("experiment_id"))),
            (msg("cli.run.col.point"), render.s(run.get("point_id") or "—")),
            (
                msg("cli.run.col.status"),
                label(f"compute.run_status.{run.get('status')}", render.s(run.get("status"))),
            ),
            (
                msg("cli.run.field.exit_code"),
                render.s(run.get("exit_code")) if run.get("exit_code") is not None else "—",
            ),
            (
                msg("cli.run.field.time"),
                f"{render.s(run.get('started_at'))} → {render.s(run.get('ended_at'))}",
            ),
            (msg("cli.run.field.backend"), render.s(backend)),
            (msg("cli.run.col.provenance"), _provenance_text(run)),
            (msg("cli.run.field.seeds"), ", ".join(f"{k}={v}" for k, v in seeds.items()) or "—"),
            (msg("cli.run.col.mark"), _mark_text(run)),
            (msg("cli.run.col.metrics"), _metrics_text(run.get("metrics"), limit=20)),
            (msg("cli.run.field.ledger"), str(len(ledger))),
            (msg("cli.run.field.files"), str(len(files))),
            (msg("cli.run.field.dir"), render.s(run.get("dir"))),
        ]
        data_manifest = run.get("data_manifest") if isinstance(run.get("data_manifest"), dict) else None
        if data_manifest is not None:
            status = str(data_manifest.get("status") or "not_recorded")
            rows.append(
                (msg("cli.run.field.data"), Text(label(f"data.manifest_status.{status}", status),
                                                 style="yellow" if status == "differs" else ""))
            )  # fmt: skip
        if run.get("mark_reason"):
            rows.insert(10, (msg("cli.run.field.reason"), render.s(run.get("mark_reason"))))
        state.print(render.titled(msg("cli.run.title", id=render.s(run.get("id"))), render.kv_table(rows)))
        if run.get("provenance") != "complete":
            state.text(msg("cli.run.partial", fields=_missing_text(run)), style="yellow")

    state.result(run, show)


@run_app.command("mark", cls=LocalizedCommand)
@cli_command
def run_mark(
    ctx: typer.Context,
    rid: Annotated[str, typer.Argument()],
    mark: Annotated[Mark, typer.Argument()],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    state = get_state(ctx)
    run = state.ws_call(state.client().mark_run, rid, mark.value, reason=reason)
    state.result(
        run,
        lambda: state.text(
            msg(
                "cli.run.marked",
                id=render.s(run.get("id")),
                mark=label(f"compute.mark.{mark.value}", mark.value),
            ),
            style="green",
        ),
    )
