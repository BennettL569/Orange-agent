"""``orange ref …``: the reference library outside the writing job (``docs/dev/REFERENCES.md``).

``list``, ``show``, ``add`` (a DOI, arXiv id, dblp key or title, verified first), ``from-point`` (the
verified works a research point names), ``confirm`` (verify by hand, with what you checked), ``remove``,
``check-retractions`` (ask Crossref / OpenAlex again; only DOIs are sent), ``fetch`` (download the
open-access full text into ``references/pdf`` / ``references/parsed``) and ``text`` (print it).
Everything goes through the HTTP SDK; the server does the work.

Exit codes: ``add`` 1 when the work cannot be verified (nothing is added), ``from-point`` 1 when a work
could not be verified, ``check-retractions`` 1 when a checked work is retracted.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Any

import typer
from rich.table import Table

from orange_cli import render
from orange_cli.commands.common import confirm, normalize_id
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

__all__ = ["ref_app", "retraction_summary"]

ref_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

STATUS_STYLE = {"verified": "green", "unverified": "yellow", "retracted": "red"}


class StatusFilter(StrEnum):
    all = "all"
    citable = "citable"
    unverified = "unverified"
    retracted = "retracted"


class Prefer(StrEnum):
    auto = "auto"
    source = "source"
    pdf = "pdf"


def _status(value: Any) -> str:
    return label(f"cli.ref.status.{value}", render.s(value))


def _issue(issue: dict[str, Any]) -> str:
    details = issue.get("details") if isinstance(issue.get("details"), dict) else {}
    args = {k: render.s(v) for k, v in details.items() if isinstance(v, str | int | float)}
    return label(f"literature.issue.{issue.get('code')}", render.s(issue.get("code")), **args)


def _error_label(code: Any) -> str:
    """A retraction re-check failure: an error code (``errors.<code>``) or ``no_source`` (Crossref and
    OpenAlex are both disabled for the project)."""
    if code == "no_source":
        return msg("cli.ref.retractions.no_source")
    return label(f"errors.{code}", render.s(code))


def _origin(value: Any) -> str:
    return label(f"cli.ref.origin.{value}", render.s(value))


def retraction_summary(report: dict[str, Any]) -> tuple[str, str | None]:
    """One line about a retraction re-check (``orange paper cite-check``, ``orange ref
    check-retractions``) and its style."""
    newly = [render.s(k) for k in report.get("newly_retracted") or []]
    retracted = [render.s(k) for k in report.get("retracted") or []]
    errors = [e for e in report.get("errors") or [] if isinstance(e, dict)]
    text = msg(
        "cli.ref.retractions.summary",
        checked=len(report.get("checked") or []),
        fresh=len(report.get("skipped_fresh") or []),
        retracted=len(retracted),
        errors=len(errors),
    )
    style: str | None = "dim"
    if errors:
        style = "yellow"
    if retracted:
        style = "red"
    if newly:
        text += " " + msg("cli.ref.retractions.newly", keys=", ".join(newly))
    return text, style


def _table(*columns: tuple[str, dict[str, Any]]) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for title, opts in columns:
        table.add_column(title, **opts)
    return table


def _entry_lines(state: CliState, entry: dict[str, Any]) -> None:
    status = render.s(entry.get("status"))
    state.text(
        f"{render.s(entry.get('citekey'))} · {_status(status)}", style=STATUS_STYLE.get(status, "bold")
    )
    state.text(render.s(entry.get("title")), style="bold")
    authors = [render.s(a) for a in entry.get("authors") or []]
    meta = "; ".join(
        x
        for x in (
            ", ".join(authors[:6]),
            render.s(entry.get("venue") or ""),
            render.s(entry.get("year") or ""),
        )
        if x
    )
    if meta:
        state.text(meta)
    ids = [
        f"{name}: {render.s(entry.get(name))}"
        for name in ("doi", "arxiv", "dblp", "openalex", "pmid", "openreview")
        if entry.get(name)
    ]
    if ids:
        state.text(" · ".join(ids), style="dim")
    method = entry.get("method")
    if method:
        state.text(msg("cli.ref.show.method", method=label(f"cli.ref.method.{method}", render.s(method))))
    if entry.get("note"):
        state.text(msg("cli.ref.show.note", note=render.s(entry.get("note"))))
    for issue in entry.get("issues") or []:
        if isinstance(issue, dict):
            state.text("⚠ " + _issue(issue), style="red" if issue.get("blocking") else "yellow")
    if entry.get("retraction_checkable"):
        checked = entry.get("retraction_checked_at")
        if checked:
            key = (
                "cli.ref.show.retraction_fresh"
                if entry.get("retraction_fresh")
                else "cli.ref.show.retraction_stale"
            )
            state.text(
                msg(key, time=render.s(checked)), style="dim" if entry.get("retraction_fresh") else "yellow"
            )
        else:
            state.text(msg("cli.ref.show.retraction_never"), style="yellow")
        retraction = entry.get("retraction") if isinstance(entry.get("retraction"), dict) else {}
        if retraction.get("error"):
            state.text(
                msg("cli.ref.show.retraction_error", error=_error_label(retraction.get("error"))),
                style="yellow",
            )
    else:
        state.text(msg("cli.ref.show.retraction_no_doi"), style="dim")
    if entry.get("concern"):
        state.text(msg("cli.ref.show.concern"), style="yellow")
    fulltext = entry.get("fulltext") if isinstance(entry.get("fulltext"), dict) else None
    if fulltext and entry.get("fulltext_available"):
        state.text(
            msg(
                "cli.ref.show.fulltext",
                path=render.s(fulltext.get("parsed")),
                origin=_origin(fulltext.get("origin")),
            ),
            style="dim",
        )
    else:
        state.text(msg("cli.ref.show.no_fulltext"), style="dim")


@ref_app.command("list", cls=LocalizedCommand)
@cli_command
def ref_list(
    ctx: typer.Context,
    status: Annotated[StatusFilter, typer.Option("--status")] = StatusFilter.all,
) -> None:
    state = get_state(ctx)
    data = state.ws_call(state.client().list_references, status=status.value)
    rows = [r for r in data.get("items") or [] if isinstance(r, dict)]
    counts = data.get("counts") if isinstance(data.get("counts"), dict) else {}

    def show() -> None:
        if not rows:
            state.text(msg("cli.ref.none"), style="yellow")
        else:
            table = _table(
                (msg("cli.ref.col.citekey"), {}),
                (msg("cli.col.status"), {}),
                (msg("cli.col.year"), {}),
                (msg("cli.col.title"), {"overflow": "fold"}),
                (msg("cli.ref.col.fulltext"), {}),
            )
            for r in rows:
                status_value = render.s(r.get("status"))
                table.add_row(
                    render.cell(r.get("citekey")),
                    render.cell(_status(status_value), STATUS_STYLE.get(status_value, "")),
                    render.cell(r.get("year") or "—"),
                    render.cell(r.get("title")),
                    render.cell("✓" if r.get("fulltext_available") else ""),
                )
            state.print(table)
        state.text(
            msg(
                "cli.ref.counts",
                total=int(counts.get("total") or 0),
                citable=int(counts.get("citable") or 0),
                unverified=int(counts.get("unverified") or 0),
                retracted=int(counts.get("retracted") or 0),
                fulltext=int(counts.get("fulltext") or 0),
            ),
            style="dim",
        )

    state.result(data, show)


@ref_app.command("show", cls=LocalizedCommand)
@cli_command
def ref_show(ctx: typer.Context, citekey: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    entry = state.ws_call(state.client().get_reference, citekey.strip())

    def show() -> None:
        _entry_lines(state, entry)

    state.result(entry, show)


def _print_candidates(state: CliState, details: dict[str, Any]) -> None:
    for issue in details.get("issue_details") or []:
        if isinstance(issue, dict):
            state.note("  ⚠ " + _issue(issue), style="yellow")
    candidates = [c for c in details.get("candidates") or [] if isinstance(c, dict)]
    if candidates:
        state.note(msg("cli.ref.add.candidates"))
        for c in candidates[:5]:
            authors = ", ".join(render.s(a) for a in (c.get("authors") or [])[:3])
            meta = "; ".join(x for x in (render.s(c.get("year") or ""), authors) if x)
            state.note(
                f"  · {render.s(c.get('title'))}"
                + (f" ({meta})" if meta else "")
                + f" — {render.s(c.get('key'))}"
            )


@ref_app.command("add", cls=LocalizedCommand)
@cli_command
def ref_add(
    ctx: typer.Context,
    text: Annotated[str | None, typer.Argument()] = None,
    title: Annotated[str | None, typer.Option("--title")] = None,
    author: Annotated[list[str] | None, typer.Option("--author")] = None,
    year: Annotated[int | None, typer.Option("--year", min=1000, max=2999)] = None,
    citekey: Annotated[str | None, typer.Option("--citekey")] = None,
    allow_unverified: Annotated[bool, typer.Option("--allow-unverified")] = False,
) -> None:
    state = get_state(ctx)
    body: dict[str, Any] = {
        "text": text,
        "title": title,
        "authors": author or None,
        "year": year,
        "citekey": citekey,
    }
    if allow_unverified:
        body["allow_unverified"] = True
    try:
        data = state.ws_call(state.client().add_reference, {k: v for k, v in body.items() if v is not None})
    except OrangeApiError as exc:
        if exc.code == "references.not_verified" and not state.json_output:
            _print_candidates(state, exc.details)
            state.note(msg("cli.ref.add.hint_unverified"), style="dim")
        raise
    entry = data.get("entry") if isinstance(data.get("entry"), dict) else {}

    def show() -> None:
        key = "cli.ref.add.added" if data.get("created") else "cli.ref.add.already"
        state.text(msg(key, citekey=render.s(entry.get("citekey"))), style="green")
        _entry_lines(state, entry)
        if not entry.get("citable"):
            state.text(msg("cli.ref.add.not_citable", citekey=render.s(entry.get("citekey"))), style="yellow")

    state.result(data, show)


@ref_app.command("from-point", cls=LocalizedCommand)
@cli_command
def ref_from_point(
    ctx: typer.Context,
    points: Annotated[list[str], typer.Argument()],
    key: Annotated[list[str] | None, typer.Option("--key")] = None,
) -> None:
    state = get_state(ctx)
    ids = list(dict.fromkeys(normalize_id(p, "P") for p in points))
    rows = [
        r
        for r in state.ws_call(state.client().references_from_points, ids, keys=key or None)
        if isinstance(r, dict)
    ]
    failed = [r for r in rows if r.get("outcome") in ("not_verified", "error")]

    def show() -> None:
        if not rows:
            state.text(msg("cli.ref.from_point.none"), style="yellow")
            return
        styles = {"added": "green", "already": "dim", "not_verified": "yellow", "error": "red"}
        for r in rows:
            outcome = render.s(r.get("outcome"))
            line = label(
                f"cli.ref.from_point.{outcome}",
                outcome,
                key=render.s(r.get("key")),
                citekey=render.s(r.get("citekey") or ""),
                title=render.s(r.get("title") or r.get("key")),
            )
            state.text(line, style=styles.get(outcome))
            if r.get("error"):
                state.text("  " + label(f"errors.{r.get('error')}", render.s(r.get("error"))), style="dim")
        added = sum(1 for r in rows if r.get("outcome") == "added")
        state.text(
            msg("cli.ref.from_point.summary", added=added, failed=len(failed), total=len(rows)), style="dim"
        )

    state.result({"items": rows}, show)
    if failed:
        raise typer.Exit(1)


@ref_app.command("confirm", cls=LocalizedCommand)
@cli_command
def ref_confirm(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument()],
    note: Annotated[str, typer.Option("--note")],
    revision: Annotated[int | None, typer.Option("--revision", min=0)] = None,
) -> None:
    state = get_state(ctx)
    entry = state.ws_call(state.client().confirm_reference, citekey.strip(), note=note, revision=revision)

    def show() -> None:
        state.text(msg("cli.ref.confirmed", citekey=render.s(entry.get("citekey"))), style="green")

    state.result(entry, show)


@ref_app.command("remove", cls=LocalizedCommand)
@cli_command
def ref_remove(
    ctx: typer.Context,
    citekey: Annotated[str, typer.Argument()],
    revision: Annotated[int | None, typer.Option("--revision", min=0)] = None,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    key = citekey.strip()
    confirm(state, msg("cli.ref.remove.confirm", citekey=key), yes=yes, aborted_key="cli.ref.remove.aborted")
    state.ws_call(state.client().remove_reference, key, revision=revision)

    def show() -> None:
        state.text(msg("cli.ref.removed", citekey=key), style="green")

    state.result({"citekey": key, "removed": True}, show)


@ref_app.command("check-retractions", cls=LocalizedCommand)
@cli_command
def ref_check_retractions(
    ctx: typer.Context,
    citekeys: Annotated[list[str] | None, typer.Argument()] = None,
    paper: Annotated[str | None, typer.Option("--paper")] = None,
    force: Annotated[bool, typer.Option("--force")] = False,
) -> None:
    state = get_state(ctx)
    pid = normalize_id(paper, "W") if paper else None
    report = state.ws_call(
        state.client().check_retractions,
        citekeys=[c.strip() for c in citekeys or []] or None,
        paper=pid,
        force=force,
    )
    retracted = [render.s(k) for k in report.get("retracted") or []]

    def show() -> None:
        if report.get("offline"):
            state.text(msg("cli.ref.retractions.offline"), style="yellow")
        for key in retracted:
            state.text(msg("cli.ref.retractions.retracted", citekey=key), style="red")
        for key in report.get("concerns") or []:
            state.text(msg("cli.ref.retractions.concern", citekey=render.s(key)), style="yellow")
        for err in report.get("errors") or []:
            if isinstance(err, dict):
                state.text(
                    msg(
                        "cli.ref.retractions.error",
                        citekey=render.s(err.get("citekey")),
                        error=_error_label(err.get("code")),
                    ),
                    style="yellow",
                )
        for key in report.get("unretracted") or []:
            state.text(msg("cli.ref.retractions.unretracted", citekey=render.s(key)), style="green")
        text, style = retraction_summary(report)
        state.text(text, style=style)

    state.result(report, show)
    if retracted:
        raise typer.Exit(1)


@ref_app.command("fetch", cls=LocalizedCommand)
@cli_command
def ref_fetch(
    ctx: typer.Context,
    citekeys: Annotated[list[str] | None, typer.Argument()] = None,
    all_missing: Annotated[bool, typer.Option("--all")] = False,
    prefer: Annotated[Prefer, typer.Option("--prefer")] = Prefer.auto,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
) -> None:
    """One entry after the other; a failure of one (its localized error is printed) does not stop the
    others. Exit 1 when any failed. ``--all``: the entries without full text, except retracted works
    (Orange does not fetch those). ``--json``: ``{items: [{citekey, ok, fulltext?, error?}]}``."""
    state = get_state(ctx)
    keys = list(dict.fromkeys(k.strip() for k in citekeys or [] if k.strip()))
    if bool(keys) == all_missing:
        raise CliError("cli.ref.fetch_selection", "give citekeys or --all (not both)")
    client = state.client()
    if all_missing:
        listing = state.ws_call(client.list_references)
        keys = [
            render.s(row.get("citekey"))
            for row in listing.get("items") or []
            if isinstance(row, dict)
            and row.get("citekey")
            and not row.get("fulltext_available")
            and row.get("retracted") is not True
        ]
        if not keys and not state.json_output:
            state.text(msg("cli.ref.fetch.nothing"), style="yellow")
    items: list[dict[str, Any]] = []
    for key in keys:
        if not state.json_output:
            state.note(msg("cli.ref.fetching", citekey=key))
        try:
            data = state.ws_call(client.fetch_fulltext, key, prefer=prefer.value, refresh=refresh)
        except OrangeApiError as exc:
            # the server is not reachable, or downloads are off (demo mode, literature access off):
            # the next entries would fail the same way
            if exc.status == 0 or exc.code == "references.offline":
                raise
            items.append({"citekey": key, "ok": False, "error": exc.to_dict()})
            if not state.json_output:
                error = localized_error(exc.code, exc.message, exc.details)
                state.text(msg("cli.ref.fetch.failed", citekey=key, error=error), style="red")
            continue
        fulltext = data.get("fulltext") if isinstance(data.get("fulltext"), dict) else {}
        items.append({"citekey": key, "ok": True, "fulltext": fulltext})
        if not state.json_output:
            _fetched_lines(state, key, fulltext)
    failed = [i for i in items if not i["ok"]]

    def show() -> None:
        if len(items) > 1:
            state.text(
                msg("cli.ref.fetch.summary", fetched=len(items) - len(failed), failed=len(failed)),
                style="yellow" if failed else "dim",
            )
        if len(items) > len(failed):
            state.text(msg("cli.ref.fetched_hint"), style="dim")

    state.result({"items": items}, show)
    if failed:
        raise typer.Exit(1)


def _fetched_lines(state: CliState, key: str, fulltext: dict[str, Any]) -> None:
    state.text(
        msg(
            "cli.ref.fetched",
            citekey=key,
            origin=_origin(fulltext.get("origin")),
            path=render.s(fulltext.get("parsed")),
        ),
        style="green",
    )
    if fulltext.get("pdf"):
        state.text(msg("cli.ref.fetched_pdf", path=render.s(fulltext.get("pdf"))), style="dim")
    if fulltext.get("source_dir"):
        state.text(msg("cli.ref.fetched_source", path=render.s(fulltext.get("source_dir"))), style="dim")
    hidden = fulltext.get("hidden_removed") if isinstance(fulltext.get("hidden_removed"), dict) else {}
    total = sum(int(v) for v in hidden.values() if isinstance(v, int))
    if total:
        state.text(msg("cli.ref.fetched_hidden", count=total), style="yellow")


@ref_app.command("text", cls=LocalizedCommand)
@cli_command
def ref_text(ctx: typer.Context, citekey: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    data = state.ws_call(state.client().read_fulltext, citekey.strip())

    def show() -> None:
        state.text(render.s(data.get("text")))
        if data.get("truncated"):
            state.note(msg("cli.ref.text_truncated", path=render.s(data.get("path"))))

    state.result(data, show)
