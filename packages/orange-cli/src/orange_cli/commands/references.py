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

import base64
import re
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from orange_core.references.import_parse import MAX_IMPORT_BYTES, MAX_IMPORT_ENTRIES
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


# --- import & verify ------------------------------------------------------------------------

PREVIEW_ROW_LIMIT = 50
VERIFY_BATCH = 20
IMPORT_STATUS_STYLE = {"new": "green", "duplicate": "dim", "invalid": "red"}
VERIFY_OUTCOME_STYLE = {
    "verified": "green",
    "already": "dim",
    "not_verified": "yellow",
    "not_checked": "yellow",
    "duplicate": "yellow",
    "missing": "yellow",
    "retracted": "red",
    "error": "red",
}


def _parse_entry_ranges(spec: str) -> list[int]:
    """Parse ``"1-5,8"`` into an ordered, deduplicated list of 1-based entry numbers."""
    raw = spec.strip()
    if not raw:
        raise CliError("cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec})
    # int() refuses a few thousand digits with an unlocalized ValueError; no entry number is that long.
    if re.search(r"\d{10}", raw):
        raise CliError("cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec})
    out: list[int] = []
    seen: set[int] = set()
    for part in raw.replace("，", ",").split(","):
        token = part.strip()
        if not token:
            raise CliError(
                "cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec}
            )
        if "-" in token:
            pieces = token.split("-")
            if len(pieces) != 2 or not pieces[0].strip().isdecimal() or not pieces[1].strip().isdecimal():
                raise CliError(
                    "cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec}
                )
            lo, hi = int(pieces[0].strip()), int(pieces[1].strip())
            if lo < 1 or hi < lo or hi - lo + 1 > MAX_IMPORT_ENTRIES:
                raise CliError(
                    "cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec}
                )
            for num in range(lo, hi + 1):
                if num not in seen:
                    seen.add(num)
                    out.append(num)
        else:
            if not token.isdecimal():
                raise CliError(
                    "cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec}
                )
            num = int(token)
            if num < 1:
                raise CliError(
                    "cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec}
                )
            if num not in seen:
                seen.add(num)
                out.append(num)
        if len(out) > MAX_IMPORT_ENTRIES:
            raise CliError(
                "cli.ref.import.bad_entries", f"invalid entry selection: {spec!r}", details={"value": spec}
            )
    return out


def _format_import_problem(problem: dict[str, Any]) -> str:
    code = render.s(problem.get("code"))
    raw_params = problem.get("params") if isinstance(problem.get("params"), dict) else {}
    args: dict[str, Any] = {
        k: render.s(v) if isinstance(v, str) else v
        for k, v in raw_params.items()
        if isinstance(v, str | int | float)
    }
    if code == "broken_record" and isinstance(args.get("reason"), str):
        args["reason"] = label(f"references.import.reason.{args['reason']}", args["reason"])
    return label(f"references.import.problem.{code}", code, **args)


def _format_import_author(item: dict[str, Any]) -> str:
    authors = [render.s(a) for a in item.get("authors") or [] if a]
    count = int(item.get("author_count") or len(authors))
    incomplete = bool(item.get("authors_incomplete"))
    if not authors:
        return "—"
    first = authors[0]
    if incomplete:  # one marker: "et al." already says that there are more
        return msg("cli.ref_import.author_et_al", author=first)
    if count > 1:
        return msg("cli.ref_import.author_more", first=first, extra=count - 1)
    return first


def _format_import_status(item: dict[str, Any]) -> str:
    status = render.s(item.get("status"))
    base = label(f"references.import.status.{status}", status)
    dup = item.get("duplicate")
    if status == "duplicate" and isinstance(dup, dict):
        by_code = render.s(dup.get("by"))
        by_label = label(f"references.import.duplicate.by.{by_code}", by_code)
        if dup.get("in") == "library" and dup.get("citekey"):
            return msg(
                "references.import.duplicate.library",
                citekey=render.s(dup["citekey"]),
                by=by_label,
            )
        if dup.get("in") == "file" and dup.get("index"):
            return msg(
                "references.import.duplicate.file",
                index=int(dup["index"]),
                by=by_label,
            )
    return base


def _show_import_preview(
    state: CliState,
    preview: dict[str, Any],
    rows: list[dict[str, Any]],
    *,
    filtered: bool,
) -> None:
    fmt = render.s(preview.get("format"))
    fmt_label = label(f"references.import.format.{fmt}", fmt)
    encoding = render.s(preview.get("encoding"))
    counts = preview.get("counts") if isinstance(preview.get("counts"), dict) else {}
    state.text(
        msg(
            "cli.ref_import.header",
            format=fmt_label,
            encoding=encoding,
            total=int(counts.get("total") or 0),
            new=int(counts.get("new") or 0),
            duplicate=int(counts.get("duplicate") or 0),
            invalid=int(counts.get("invalid") or 0),
        )
    )
    if filtered:
        state.text(msg("cli.ref_import.selected_count", count=len(rows)), style="dim")

    ignored = preview.get("ignored") if isinstance(preview.get("ignored"), dict) else {}
    notes = int(ignored.get("notes") or 0)
    attachments = int(ignored.get("attachments") or 0)
    if notes or attachments:
        state.text(msg("cli.ref_import.ignored", notes=notes, attachments=attachments), style="dim")

    for problem in preview.get("problems") or []:
        if isinstance(problem, dict):
            text = _format_import_problem(problem)
            line = problem.get("line")
            if isinstance(line, int):
                state.text(msg("cli.ref_import.file_problem_line", line=line, problem=text), style="yellow")
            else:
                state.text(msg("cli.ref_import.file_problem", problem=text), style="yellow")

    table = _table(
        (msg("cli.ref_import.col.no"), {"justify": "right"}),
        (msg("cli.col.status"), {}),
        (msg("cli.col.year"), {}),
        (msg("cli.ref_import.col.author"), {}),
        (msg("cli.col.title"), {"overflow": "fold"}),
    )
    for row in rows[:PREVIEW_ROW_LIMIT]:
        status = render.s(row.get("status"))
        table.add_row(
            render.cell(row.get("index")),
            render.cell(_format_import_status(row), IMPORT_STATUS_STYLE.get(status, "")),
            render.cell(row.get("year") or "—"),
            render.cell(_format_import_author(row)),
            render.cell(row.get("title") or "—"),
        )
    state.print(table)
    if len(rows) > PREVIEW_ROW_LIMIT:
        state.text(msg("cli.ref_import.more_rows", count=len(rows) - PREVIEW_ROW_LIMIT), style="dim")

    for row in rows:
        idx = row.get("index")
        for problem in row.get("problems") or []:
            if not isinstance(problem, dict):
                continue
            text = _format_import_problem(problem)
            line = problem.get("line")
            style = "red" if row.get("status") == "invalid" else "yellow"
            if isinstance(line, int):
                state.text(
                    msg("cli.ref_import.item_problem_line", index=idx, line=line, problem=text),
                    style=style,
                )
            else:
                state.text(msg("cli.ref_import.item_problem", index=idx, problem=text), style=style)


@ref_app.command("import", cls=LocalizedCommand)
@cli_command
def ref_import(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument()],
    entries: Annotated[str | None, typer.Option("--entries")] = None,
    dry_run: Annotated[bool, typer.Option("--dry-run")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    state = get_state(ctx)
    selected = _parse_entry_ranges(entries) if entries is not None else None

    path = file.expanduser()
    if not path.is_file():
        raise CliError("cli.ref.import.not_a_file", f"{file} is not a file", details={"path": str(file)})
    try:
        size = path.stat().st_size
    except OSError as exc:
        raise CliError("cli.file_unreadable", str(exc), details={"path": str(file)}) from exc
    if size > MAX_IMPORT_BYTES:
        raise CliError(
            "references.import_too_large",
            "import file exceeds size limit",
            details={"limit_mb": MAX_IMPORT_BYTES // (1024 * 1024)},
        )
    if state.json_output and not dry_run and not yes:
        raise CliError("cli.confirmation_required", "pass --yes or --dry-run with --json")
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CliError("cli.file_unreadable", str(exc), details={"path": str(file)}) from exc

    content_base64 = base64.b64encode(raw).decode("ascii")
    preview = state.ws_call(state.client().preview_reference_import, content_base64)
    all_rows = [r for r in preview.get("items") or [] if isinstance(r, dict)]
    total = len(all_rows)
    if selected is not None:
        by_index = {int(r["index"]): r for r in all_rows if isinstance(r.get("index"), int)}
        for num in selected:
            if num not in by_index:
                raise CliError(
                    "cli.ref.import.entries_out_of_range",
                    f"entry {num} is out of range (1..{total})",
                    details={"value": num, "total": total},
                )
        rows = [by_index[num] for num in selected]
    else:
        rows = all_rows

    if dry_run:
        state.result(preview, lambda: _show_import_preview(state, preview, rows, filtered=selected is not None))
        return

    if not state.json_output:
        _show_import_preview(state, preview, rows, filtered=selected is not None)

    new_count = sum(1 for r in rows if r.get("status") == "new")
    dup_count = sum(1 for r in rows if r.get("status") == "duplicate")
    invalid_count = sum(1 for r in rows if r.get("status") == "invalid")

    if new_count == 0 and dup_count == 0 and invalid_count > 0:
        unreadable_result = {
            "format": preview.get("format"),
            "sha256": preview.get("sha256"),
            "added": 0,
            "items": [{"index": r.get("index"), "outcome": "invalid"} for r in rows],
        }

        def show_none() -> None:
            state.text(
                msg("cli.ref_import.done_summary", added=0, already=0, invalid=invalid_count),
                style="red",
            )

        state.result(unreadable_result, show_none)
        raise typer.Exit(1)

    # Works that may be added: the new ones, and each group of repeats within the file (choosing only
    # a later copy of a work still adds it).
    addable = {r.get("index") for r in rows if r.get("status") == "new"}
    addable |= {
        dup.get("index")
        for r in rows
        if r.get("status") == "duplicate"
        and isinstance(dup := r.get("duplicate"), dict)
        and dup.get("in") == "file"
    }
    if addable:
        confirm(
            state,
            msg("cli.ref_import.confirm", count=len(addable)),
            yes=yes,
            aborted_key="cli.ref_import.aborted",
        )

    result = state.ws_call(
        state.client().import_references,
        content_base64,
        sha256=render.s(preview.get("sha256")),
        entries=selected,
    )
    res_items = [i for i in result.get("items") or [] if isinstance(i, dict)]
    added = int(result.get("added") or 0)
    already = sum(1 for i in res_items if i.get("outcome") == "already")
    invalid = sum(1 for i in res_items if i.get("outcome") == "invalid")

    def show_done() -> None:
        state.text(
            msg("cli.ref_import.done_summary", added=added, already=already, invalid=invalid),
            style="green" if added else "dim",
        )
        if added > 0:
            state.text(msg("cli.ref_import.unverified_hint"), style="yellow")

    state.result(result, show_done)
    if added == 0 and already == 0 and invalid > 0:
        raise typer.Exit(1)


def _issue_short(code: str) -> str:
    return label(f"web.references.issue_short.{code}", code)


def _verify_privacy_key(state: CliState, client: Any, listing: dict[str, Any] | None) -> str:
    reason = listing.get("offline_reason") if isinstance(listing, dict) else None
    if reason is None:
        if getattr(getattr(client, "info", None), "runtime_mode", None) == "demo":
            reason = "demo"
        else:
            try:
                handle = state.workspace(required=False)
                if handle is not None:
                    from orange_core.config import load_app_config, load_project_config
                    from orange_core.literature.service import LiteratureSettings

                    proj = load_project_config(handle.root / "orange.toml")
                    if LiteratureSettings.resolve(proj.literature, load_app_config()).external_search == "off":
                        reason = "external_search_off"
            except Exception:
                pass
    if reason == "demo":
        return "cli.ref_import.verify_privacy_demo"
    if reason == "external_search_off":
        return "cli.ref_import.verify_privacy_off"
    return "cli.ref_import.verify_privacy"


@ref_app.command("verify", cls=LocalizedCommand)
@cli_command
def ref_verify(
    ctx: typer.Context,
    citekeys: Annotated[list[str] | None, typer.Argument()] = None,
    unverified: Annotated[bool, typer.Option("--unverified")] = False,
) -> None:
    state = get_state(ctx)
    keys = list(dict.fromkeys(k.strip() for k in citekeys or [] if k.strip()))
    if bool(keys) == unverified:
        raise CliError("cli.ref.verify.selection", "give citekeys or --unverified (not both)")

    client = state.client()
    listing: dict[str, Any] | None = None
    if unverified:
        listing = state.ws_call(client.list_references, status="unverified")
        keys = [
            render.s(r.get("citekey"))
            for r in listing.get("items") or []
            if isinstance(r, dict) and r.get("citekey")
        ]
        if not keys:
            state.result(
                {"items": [], "offline": False},
                lambda: state.text(msg("cli.ref_import.verify_nothing"), style="yellow"),
            )
            return

    if not state.json_output:
        state.note(msg(_verify_privacy_key(state, client, listing)))

    all_items: list[dict[str, Any]] = []
    offline = False
    total = len(keys)
    for start in range(0, total, VERIFY_BATCH):
        batch = keys[start : start + VERIFY_BATCH]
        if not state.json_output:
            state.note(
                msg(
                    "cli.ref_import.verify_progress",
                    start=start + 1,
                    end=min(start + len(batch), total),
                    total=total,
                )
            )
        res = state.ws_call(client.verify_references, batch)
        offline = offline or bool(res.get("offline"))
        for row in res.get("items") or []:
            if isinstance(row, dict):
                all_items.append(row)

    verified = sum(1 for r in all_items if r.get("outcome") == "verified")
    not_verified = sum(1 for r in all_items if r.get("outcome") == "not_verified")
    not_checked = sum(1 for r in all_items if r.get("outcome") == "not_checked")
    failed = any(
        r.get("outcome") in ("not_verified", "not_checked", "retracted", "duplicate", "missing", "error")
        for r in all_items
    )

    def show() -> None:
        if offline:
            state.text(msg("cli.ref_import.verify_offline"), style="yellow")
        for row in all_items:
            ck = render.s(row.get("citekey"))
            outcome = render.s(row.get("outcome"))
            outcome_label = label(f"references.verify.outcome.{outcome}", outcome)
            details: list[str] = []
            if row.get("duplicate_of"):
                details.append(
                    msg("cli.ref_import.verify_duplicate_of", citekey=render.s(row.get("duplicate_of")))
                )
            if row.get("error"):
                details.append(label(f"errors.{row['error']}", render.s(row.get("error"))))
            issues = [render.s(c) for c in row.get("issues") or [] if c]
            if issues:
                details.append(", ".join(_issue_short(c) for c in issues))
            if details:
                line = msg(
                    "cli.ref_import.verify_row_detail",
                    citekey=ck,
                    outcome=outcome_label,
                    detail="; ".join(details),
                )
            else:
                line = msg("cli.ref_import.verify_row", citekey=ck, outcome=outcome_label)
            state.text(line, style=VERIFY_OUTCOME_STYLE.get(outcome))
        state.text(
            msg(
                "cli.ref_import.verify_summary",
                verified=verified,
                not_verified=not_verified,
                not_checked=not_checked,
                total=len(all_items),
            ),
            style="yellow" if failed else "dim",
        )

    state.result({"items": all_items, "offline": offline}, show)
    if failed:
        raise typer.Exit(1)
