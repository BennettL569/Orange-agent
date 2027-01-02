"""Datasets, figures, tables and reproduction packages (plan §5.10, §5.11):
``orange data list|show|import|register|edit|rehash|remove|manifest``,
``orange figure list|show|register|chart|redraw``, ``orange table list|show|generate`` and
``orange repro export``. Everything goes through the HTTP SDK.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.table import Table
from rich.text import Text

from orange_cli import render
from orange_cli.state import AppState as CliState
from orange_cli.state import CliError, LocalizedCommand, LocalizedGroup, cli_command, get_state, label, msg

__all__ = ["data_app", "figure_app", "repro_app", "table_app"]

data_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
figure_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
table_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)
repro_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)


class ChartKind(StrEnum):
    bar = "bar"
    line = "line"


def _table(*columns: tuple[str, dict[str, Any]]) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for title, opts in columns:
        table.add_column(title, **opts)
    return table


def _size(n: Any) -> str:
    if not isinstance(n, int):
        return "—"
    value = float(n)
    for unit in ("B", "KiB", "MiB", "GiB", "TiB"):
        if value < 1024 or unit == "TiB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{n} B"  # pragma: no cover


def _warning_line(state: CliState, warning: str) -> None:
    code, _, rest = warning.partition(":")
    key = f"data.warning.{code}"
    text = label(key, "", path=rest)
    state.text(text or msg("cli.results.warning", code=warning), style="yellow")


# ============================================================================================
# data
# ============================================================================================


def _status_text(status: Any) -> Text:
    value = str(status or "ok")
    style = {"ok": "green", "changed": "yellow", "unchecked": "cyan", "missing": "red"}.get(value, "dim")
    return Text(label(f"data.status.{value}", value), style=style)


def _license_text(ds: dict[str, Any]) -> Text:
    if ds.get("license_known"):
        return Text(render.s(ds.get("license")))
    return Text(msg("cli.data.license_unknown"), style="yellow")


def _manifest_lines(state: CliState, manifest: dict[str, Any]) -> None:
    if not manifest.get("exists"):
        state.text(msg("cli.data.manifest_missing"), style="yellow")
    else:
        state.text(
            msg(
                "cli.data.manifest",
                sha=render.s(manifest.get("sha256"))[:16],
                files=int(manifest.get("files") or 0),
            ),
            style="dim",
        )
    if manifest.get("stale"):
        counts = manifest.get("counts") if isinstance(manifest.get("counts"), dict) else {}
        state.text(
            msg(
                "cli.data.manifest_stale",
                added=int(counts.get("added") or 0),
                changed=int(counts.get("changed") or 0),
                removed=int(counts.get("removed") or 0),
            ),
            style="yellow",
        )
    links = manifest.get("links") or []
    if links:
        state.text(msg("cli.data.manifest_links", paths=", ".join(str(x) for x in links[:5])), style="yellow")
    counts = manifest.get("counts") if isinstance(manifest.get("counts"), dict) else {}
    unchecked = int(counts.get("unchecked") or 0)
    if unchecked:
        state.text(msg("cli.data.manifest_unchecked", count=unchecked), style="cyan")


@data_app.command("list", cls=LocalizedCommand)
@cli_command
def data_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    body = state.ws_call(state.client().list_datasets)
    rows = [d for d in body.get("items") or [] if isinstance(d, dict)]

    def show() -> None:
        if not rows:
            state.text(msg("cli.data.none"), style="yellow")
        else:
            table = _table(
                (msg("cli.col.id"), {}),
                (msg("cli.col.name"), {"overflow": "fold"}),
                (msg("cli.data.col.kind"), {}),
                (msg("cli.data.col.version"), {}),
                (msg("cli.data.col.license"), {}),
                (msg("cli.data.col.files"), {"justify": "right"}),
                (msg("cli.data.col.size"), {"justify": "right"}),
                (msg("cli.data.col.status"), {}),
            )
            for d in rows:
                table.add_row(
                    render.cell(d.get("id")),
                    render.cell(d.get("name")),
                    render.cell(label(f"data.kind.{d.get('kind')}", render.s(d.get("kind")))),
                    render.cell(d.get("version") or "—"),
                    _license_text(d),
                    render.cell(d.get("files")),
                    render.cell(_size(d.get("bytes"))),
                    _status_text(d.get("status")),
                )
            state.print(table)
        manifest = body.get("manifest") if isinstance(body.get("manifest"), dict) else {}
        _manifest_lines(state, manifest)
        differs = body.get("runs_data_differs") or []
        if differs:
            state.text(msg("cli.data.runs_differ", runs=", ".join(str(r) for r in differs)), style="yellow")

    state.result(body, show)


def _show_dataset(state: CliState, ds: dict[str, Any]) -> None:
    rows: list[tuple[str, Any]] = [
        (msg("cli.col.name"), render.s(ds.get("name"))),
        (msg("cli.data.col.kind"), label(f"data.kind.{ds.get('kind')}", render.s(ds.get("kind")))),
        (msg("cli.data.field.path"), render.s(ds.get("path"))),
        (msg("cli.data.field.source"), render.s(ds.get("source") or "—")),
        (msg("cli.data.col.license"), _license_text(ds)),
        (msg("cli.data.col.version"), render.s(ds.get("version") or "—")),
        (msg("cli.data.field.citation"), render.s(ds.get("citation") or "—")),
        (msg("cli.data.col.files"), f"{render.s(ds.get('files'))} ({_size(ds.get('bytes'))})"),
        ("SHA-256", render.s(ds.get("sha256"))),
        (msg("cli.data.col.status"), _status_text(ds.get("status"))),
    ]
    if ds.get("description"):
        rows.append((msg("cli.data.field.description"), render.s(ds.get("description"))))
    state.print(render.titled(msg("cli.data.title", id=render.s(ds.get("id"))), render.kv_table(rows)))


@data_app.command("show", cls=LocalizedCommand)
@cli_command
def data_show(ctx: typer.Context, dataset: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    ds = state.ws_call(state.client().get_dataset, dataset)
    state.result(ds, lambda: _show_dataset(state, ds))


def _meta(
    name: str | None, source: str | None, license_: str | None, version: str | None, description: str | None,
    citation: str | None,
) -> dict[str, Any]:  # fmt: skip
    return {"name": name, "source": source, "license": license_, "version": version, "description": description,
            "citation": citation}  # fmt: skip


def _created(state: CliState, out: dict[str, Any], key: str) -> None:
    ds = out.get("dataset") if isinstance(out.get("dataset"), dict) else {}
    state.text(msg(key, id=render.s(ds.get("id")), path=render.s(ds.get("path"))), style="green")
    state.text(msg("cli.data.fingerprint", files=int(ds.get("files") or 0), size=_size(ds.get("bytes")),
                   sha=render.s(ds.get("sha256"))[:16]), style="dim")  # fmt: skip
    if not ds.get("license_known"):
        state.text(msg("cli.data.license_hint", id=render.s(ds.get("id"))), style="yellow")
    for warning in out.get("warnings") or []:
        if isinstance(warning, str):
            _warning_line(state, warning)


@data_app.command("import", cls=LocalizedCommand)
@cli_command
def data_import(
    ctx: typer.Context,
    path: Annotated[Path, typer.Argument()],
    name: Annotated[str, typer.Option("--name")],
    processed: Annotated[bool, typer.Option("--processed")] = False,
    source: Annotated[str | None, typer.Option("--source")] = None,
    license_: Annotated[str | None, typer.Option("--license")] = None,
    version: Annotated[str | None, typer.Option("--version")] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    citation: Annotated[str | None, typer.Option("--citation")] = None,
) -> None:
    state = get_state(ctx)
    src = path.expanduser().resolve()
    if not src.exists():
        raise CliError("cli.path_missing", f"{src} does not exist", details={"path": str(src)})
    fields = _meta(name, source, license_, version, description, citation)
    fields["kind"] = "processed" if processed else "raw"
    out = state.ws_call(state.client().import_dataset, src, fields)
    state.result(out, lambda: _created(state, out, "cli.data.imported"))


@data_app.command("register", cls=LocalizedCommand)
@cli_command
def data_register(
    ctx: typer.Context,
    path: Annotated[str, typer.Argument()],
    name: Annotated[str, typer.Option("--name")],
    source: Annotated[str | None, typer.Option("--source")] = None,
    license_: Annotated[str | None, typer.Option("--license")] = None,
    version: Annotated[str | None, typer.Option("--version")] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    citation: Annotated[str | None, typer.Option("--citation")] = None,
) -> None:
    state = get_state(ctx)
    out = state.ws_call(
        state.client().register_dataset, path, _meta(name, source, license_, version, description, citation)
    )
    state.result(out, lambda: _created(state, out, "cli.data.registered"))


@data_app.command("edit", cls=LocalizedCommand)
@cli_command
def data_edit(
    ctx: typer.Context,
    dataset: Annotated[str, typer.Argument()],
    name: Annotated[str | None, typer.Option("--name")] = None,
    source: Annotated[str | None, typer.Option("--source")] = None,
    license_: Annotated[str | None, typer.Option("--license")] = None,
    version: Annotated[str | None, typer.Option("--version")] = None,
    description: Annotated[str | None, typer.Option("--description")] = None,
    citation: Annotated[str | None, typer.Option("--citation")] = None,
) -> None:
    state = get_state(ctx)
    changes = {
        k: v
        for k, v in _meta(name, source, license_, version, description, citation).items()
        if v is not None
    }
    if not changes:
        raise CliError("cli.data.nothing_to_change", "give at least one field to change", details={})
    ds = state.ws_call(state.client().update_dataset, dataset, changes)
    state.result(ds, lambda: state.text(msg("cli.data.updated", id=render.s(ds.get("id"))), style="green"))


@data_app.command("rehash", cls=LocalizedCommand)
@cli_command
def data_rehash(ctx: typer.Context, dataset: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    out = state.ws_call(state.client().rehash_dataset, dataset)
    ds = out.get("dataset") if isinstance(out.get("dataset"), dict) else {}
    key = "cli.data.rehashed_changed" if out.get("changed") else "cli.data.rehashed_same"
    state.result(out, lambda: state.text(msg(key, id=render.s(ds.get("id"))), style="green"))


@data_app.command("remove", cls=LocalizedCommand)
@cli_command
def data_remove(ctx: typer.Context, dataset: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    state.ws_call(state.client().remove_dataset, dataset)
    state.result({"removed": dataset}, lambda: state.text(msg("cli.data.removed", id=dataset), style="green"))


@data_app.command("manifest", cls=LocalizedCommand)
@cli_command
def data_manifest(
    ctx: typer.Context,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    check: Annotated[bool, typer.Option("--check")] = False,
) -> None:
    state = get_state(ctx)
    if refresh and check:
        raise CliError("cli.data.refresh_or_check", "give --refresh or --check, not both", details={})
    if check:
        out = state.ws_call(state.client().check_data_files)
    else:
        out = state.ws_call(state.client().data_manifest, refresh=refresh)

    def show() -> None:
        if refresh:
            state.text(msg("cli.data.manifest_written"), style="green")
        elif check:
            state.text(msg("cli.data.files_checked"), style="green")
        _manifest_lines(state, out)

    state.result(out, show)


# ============================================================================================
# figures
# ============================================================================================


def _figure_status(status: Any) -> Text:
    value = str(status or "ok")
    style = {"ok": "green", "mismatch": "yellow", "missing": "yellow"}.get(value, "red")
    return Text(label(f"cli.figure.status.{value}", value), style=style)


@figure_app.command("list", cls=LocalizedCommand)
@cli_command
def figure_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    rows = [f for f in state.ws_call(state.client().list_figures) if isinstance(f, dict)]

    def show() -> None:
        if not rows:
            state.text(msg("cli.figure.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.name"), {}),
            (msg("cli.figure.col.status"), {}),
            (msg("cli.figure.col.generator"), {}),
            (msg("cli.figure.col.runs"), {"overflow": "fold"}),
        )
        for f in rows:
            prov = f.get("provenance") if isinstance(f.get("provenance"), dict) else {}
            gen = prov.get("tool") or prov.get("generator") or "—"
            runs = ", ".join(str(r.get("id")) for r in f.get("runs") or [] if isinstance(r, dict)) or "—"
            table.add_row(
                render.cell(f.get("name")),
                _figure_status(f.get("status")),
                render.cell(gen),
                render.cell(runs),
            )
        state.print(table)

    state.result({"items": rows}, show)


@figure_app.command("show", cls=LocalizedCommand)
@cli_command
def figure_show(ctx: typer.Context, name: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    fig = state.ws_call(state.client().get_figure, name)

    def show() -> None:
        prov = fig.get("provenance") if isinstance(fig.get("provenance"), dict) else {}
        problem = fig.get("problem") if isinstance(fig.get("problem"), dict) else None
        rows: list[tuple[str, Any]] = [
            (msg("cli.figure.col.status"), _figure_status(fig.get("status"))),
            (msg("cli.data.field.path"), render.s(fig.get("path"))),
            ("SHA-256", render.s(fig.get("sha256"))),
            (msg("cli.figure.col.generator"), render.s(prov.get("generator") or "—")),
            (msg("cli.figure.field.script"), render.s(prov.get("script") or "—")),
            (msg("cli.figure.col.runs"), ", ".join(
                f"{r.get('id')} ({r.get('mark')})" for r in fig.get("runs") or [] if isinstance(r, dict)) or "—"),
            (msg("cli.figure.field.entries"), str(len(prov.get("ledger_entries") or []))),
        ]  # fmt: skip
        if problem:
            rows.append((msg("cli.figure.field.problem"), render.s(problem.get("code"))))
        if fig.get("script_changed"):
            rows.append(
                (msg("cli.figure.field.script"), Text(msg("cli.figure.script_changed"), style="yellow"))
            )
        state.print(render.titled(render.s(fig.get("name")), render.kv_table(rows)))

    state.result(fig, show)


@figure_app.command("register", cls=LocalizedCommand)
@cli_command
def figure_register(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    script: Annotated[str | None, typer.Option("--script")] = None,
    runs: Annotated[list[str] | None, typer.Option("--run")] = None,
    entries: Annotated[list[str] | None, typer.Option("--entry")] = None,
    author: Annotated[bool, typer.Option("--author")] = False,
    note: Annotated[str | None, typer.Option("--note")] = None,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
) -> None:
    state = get_state(ctx)
    if author == bool(script):
        raise CliError("cli.figure.script_or_author", "give --script or --author", details={})
    body = {"generator": "author" if author else "code", "script": script, "runs": list(runs or []),
            "entries": list(entries or []), "note": note, "overwrite": overwrite or None}  # fmt: skip
    fig = state.ws_call(state.client().register_figure, name, body)
    state.result(
        fig, lambda: state.text(msg("cli.figure.registered", name=render.s(fig.get("name"))), style="green")
    )


@figure_app.command("chart", cls=LocalizedCommand)
@cli_command
def figure_chart(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name")],
    metrics: Annotated[list[str], typer.Option("--metric")],
    runs: Annotated[list[str] | None, typer.Option("--run")] = None,
    kind: Annotated[ChartKind, typer.Option("--kind")] = ChartKind.bar,
    x: Annotated[str | None, typer.Option("--x")] = None,
    split: Annotated[str | None, typer.Option("--split")] = None,
    title: Annotated[str | None, typer.Option("--title")] = None,
    y_label: Annotated[str | None, typer.Option("--y-label")] = None,
    width: Annotated[int | None, typer.Option("--width")] = None,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
) -> None:
    state = get_state(ctx)
    body = {"name": name, "kind": kind.value, "metrics": list(metrics), "runs": list(runs or []), "x": x,
            "split": split, "title": title, "y_label": y_label, "width_mm": width, "overwrite": overwrite or None}  # fmt: skip
    _show_chart(state, state.ws_call(state.client().create_chart, body))


@figure_app.command("redraw", cls=LocalizedCommand)
@cli_command
def figure_redraw(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument()],
    width: Annotated[int | None, typer.Option("--width")] = None,
) -> None:
    state = get_state(ctx)
    _show_chart(state, state.ws_call(state.client().redraw_chart, name, width_mm=width))


def _show_chart(state: CliState, fig: dict[str, Any]) -> None:
    def show() -> None:
        state.text(msg("cli.figure.charted", path=render.s(fig.get("path"))), style="green")
        state.text(msg("cli.figure.include", name=render.s(fig.get("name"))), style="dim")
        for warning in fig.get("warnings") or []:
            state.text(label(f"cli.figure.warning.{str(warning).partition(':')[0]}", "", detail=str(warning).partition(":")[2])
                       or msg("cli.results.warning", code=str(warning)), style="yellow")  # fmt: skip

    state.result(fig, show)


# ============================================================================================
# tables
# ============================================================================================


@table_app.command("list", cls=LocalizedCommand)
@cli_command
def table_list(ctx: typer.Context) -> None:
    state = get_state(ctx)
    rows = [t for t in state.ws_call(state.client().list_tables) if isinstance(t, dict)]

    def show() -> None:
        if not rows:
            state.text(msg("cli.table.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.name"), {}), (msg("cli.figure.col.status"), {}), (msg("cli.figure.col.runs"), {})
        )
        for t in rows:
            runs = ", ".join(str(r.get("id")) for r in t.get("runs") or [] if isinstance(r, dict)) or "—"
            table.add_row(render.cell(t.get("name")), _figure_status(t.get("status")), render.cell(runs))
        state.print(table)

    state.result({"items": rows}, show)


@table_app.command("show", cls=LocalizedCommand)
@cli_command
def table_show(ctx: typer.Context, name: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    tab = state.ws_call(state.client().get_table, name)
    state.result(tab, lambda: state.text(render.s(tab.get("tex"))))


@table_app.command("generate", cls=LocalizedCommand)
@cli_command
def table_generate(
    ctx: typer.Context,
    name: Annotated[str, typer.Option("--name")],
    metrics: Annotated[list[str], typer.Option("--metric")],
    runs: Annotated[list[str] | None, typer.Option("--run")] = None,
    split: Annotated[str | None, typer.Option("--split")] = None,
    paper: Annotated[str | None, typer.Option("--paper")] = None,
    overwrite: Annotated[bool, typer.Option("--overwrite")] = False,
) -> None:
    state = get_state(ctx)
    body = {"name": name, "metrics": list(metrics), "runs": list(runs or []), "split": split, "paper": paper,
            "overwrite": overwrite or None}  # fmt: skip
    tab = state.ws_call(state.client().create_table, body)

    def show() -> None:
        state.text(msg("cli.table.generated", path=render.s(tab.get("path"))), style="green")
        if tab.get("paper_path"):
            state.text(msg("cli.table.paper_copy", path=render.s(tab.get("paper_path")),
                           input=render.s(tab.get("input"))), style="dim")  # fmt: skip

    state.result(tab, show)


# ============================================================================================
# reproduction packages
# ============================================================================================


@repro_app.command("export", cls=LocalizedCommand)
@cli_command
def repro_export(
    ctx: typer.Context,
    paper: Annotated[str | None, typer.Option("--paper")] = None,
    runs: Annotated[list[str] | None, typer.Option("--run")] = None,
    out: Annotated[Path | None, typer.Option("--out")] = None,
    zip_file: Annotated[bool, typer.Option("--zip")] = False,
    no_code: Annotated[bool, typer.Option("--no-code")] = False,
    no_plan: Annotated[bool, typer.Option("--no-plan")] = False,
) -> None:
    state = get_state(ctx)
    if not paper and not runs:
        raise CliError("cli.repro.paper_or_runs", "give --paper or --run", details={})
    dest = out.expanduser().resolve() if out is not None else None
    res = state.ws_call(
        state.client().export_repro, paper=paper, runs=list(runs or []), out=dest, zip_file=zip_file,
        include_code=not no_code, include_plan=not no_plan,
    )  # fmt: skip

    def show() -> None:
        state.text(msg("cli.repro.written", path=render.s(res.get("path"))), style="green")
        manifest = res.get("manifest") if isinstance(res.get("manifest"), dict) else {}
        state.text(
            msg("cli.repro.summary", runs=", ".join(str(r) for r in manifest.get("runs") or []),
                files=int(res.get("files") or 0), size=_size(res.get("bytes"))),
            style="dim",
        )  # fmt: skip
        for warning in res.get("warnings") or []:
            if isinstance(warning, dict):
                code = str(warning.get("code"))
                text = label(f"cli.repro.warning.{code}", "", run=render.s(warning.get("run")),
                             detail=render.s(warning.get("detail")))  # fmt: skip
                state.text(text or msg("cli.results.warning", code=code), style="yellow")

    state.result(res, show)
