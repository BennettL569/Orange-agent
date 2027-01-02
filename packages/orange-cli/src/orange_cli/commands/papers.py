"""``orange paper …``: writing packages (``pack``, plan M1a node 2) and paper projects (``new``,
``list``, ``show``, ``values``, ``lint-numbers``, ``cite-check``, ``format``, ``build``, ``export-word``, ``mark``;
``docs/dev/WRITING.md``), the writing job (``write``, ``progress``, ``outline``, ``refs`` …), the review
stage (``review``, ``reviews``, ``accept-review``, ``review-external``; part 3) and the citation support
check (``cite-support``; part 5). Everything goes through the HTTP SDK; the server does the work.
``orange lint-numbers <paper>`` is the same as ``orange paper lint-numbers`` (plan §5.10).

Exit codes: ``lint-numbers`` 1 when a number does not come from the ledger, ``cite-check`` 1 when a
citation fails the gate, ``build`` / ``export-word`` 1 when the build or export fails.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.table import Table

from orange_cli import render
from orange_cli.commands.common import normalize_id, parse_model_options
from orange_cli.sdk import OrangeApiError
from orange_cli.state import AppState as CliState
from orange_cli.state import LocalizedCommand, LocalizedGroup, cli_command, get_state, label, msg

__all__ = ["issue_text", "joined", "lint_numbers_cmd", "note_text", "paper_app", "warning_message"]

paper_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

#: Han characters of a title (local on purpose: importing orange_core.papers would slow every command).
_HAN_RE = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
_TEMPLATE_ID_RE = re.compile(r"[a-z0-9][a-z0-9-]*")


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


# ============================================================================================
# paper projects (docs/dev/WRITING.md)
# ============================================================================================

_PAPER_ID_RE = re.compile(r"^([A-Za-z]{1,3})?0*(\d{1,9})$")


class PaperKind(StrEnum):
    empirical = "empirical"
    survey = "survey"
    theory = "theory"
    position = "position"


class Engine(StrEnum):
    auto = "auto"
    texlive = "texlive"
    docker = "docker"
    tectonic = "tectonic"


class PageCounts(StrEnum):
    main_text = "main_text"
    with_references = "with_references"
    all = "all"


class AuthorNames(StrEnum):
    auto = "auto"
    print = "print"
    omit = "omit"


class NamesGate(StrEnum):
    """The gates of "ready to submit" that the user can accept with ``accept-format``."""

    names_printed = "names_printed"
    not_anonymous = "not_anonymous"


class PaperMark(StrEnum):
    confirm_outline = "confirm-outline"
    submittable = "submittable"
    reopen = "reopen"
    cancel = "cancel"
    resume = "resume"
    archive = "archive"
    restore = "restore"


_MARK_ACTIONS = {
    "confirm-outline": "confirm_outline",
    "submittable": "mark_submittable",
    "reopen": "reopen",
    "cancel": "cancel",
    "resume": "resume",
    "archive": "archive",
    "restore": "restore",
}


def paper_id(value: str) -> str:
    """``1`` / ``w1`` / ``W0001`` → ``W0001`` (a bare number uses the default prefix ``W``)."""
    m = _PAPER_ID_RE.match(value.strip())
    if m is None or int(m.group(2)) < 1:
        return value.strip()
    return f"{(m.group(1) or 'W').upper()}{int(m.group(2)):04d}"


def _status(value: Any) -> str:
    return label(f"papers.status.{value}", render.s(value))


def _where(item: dict[str, Any]) -> str:
    file = render.s(item.get("file")) if item.get("file") else ""
    if file and item.get("line"):
        file += f":{item['line']}"
        if item.get("column"):
            file += f":{item['column']}"
    return file


def _table(*columns: tuple[str, dict[str, Any]]) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for title, opts in columns:
        table.add_column(title, **opts)
    return table


def issue_text(item: dict[str, Any]) -> str:
    """Localized text of a build / gate issue (``papers.<group>.<code>``)."""
    code = render.s(item.get("code"))
    args = {
        "token": render.s(item.get("token")) if item.get("token") else "",
        "detail": render.s(item.get("detail")) if item.get("detail") else "",
        "key": render.s(item.get("key")) if item.get("key") else "",
        "message": render.s(item.get("message")) if item.get("message") else "",
        "figure": render.s(item.get("token")) if item.get("token") else "",
    }
    stage = item.get("stage")
    base = code.removeprefix("template_")
    if stage == "sanitize":
        text = label(f"papers.source.{base}", code, **args)
        return msg("cli.paper.template_issue", text=text) if code.startswith("template_") else text
    if stage == "citations":
        return label(f"papers.cite.{code}", code, **args)
    if stage == "figures":
        return label(f"papers.figure.{code}", code, **args)
    if stage == "word":
        return label(f"papers.word.{code}", args["message"] or code, **args)
    return label(f"papers.build.{code}", args["message"] or code, **args)


def joined(items: list[Any], more: int = 0) -> str:
    """Names in a sentence; ``more``: how many are not listed."""
    text = msg("points.view.list_separator").join(render.s(i) for i in items)
    return msg("papers.template.and_more", items=text, count=more) if more > 0 else text


def note_text(note: dict[str, Any]) -> str:
    """One thing to look at in an official template (``papers.template.note.<code>``)."""
    items = [i for i in note.get("items") or [] if i]
    args = {"items": joined(items[:8], len(items) - 8), "main": render.s(note.get("main") or "main.tex")}
    return label(f"papers.template.note.{note.get('code')}", render.s(note.get("code")), **args)


def _gate_detail(gate: dict[str, Any], name: str) -> str:
    """What is wrong with the template of a paper: why no build can use it, or the language it is not for."""
    detail = render.s(gate.get("detail") or "")
    if isinstance(problem := gate.get("problem"), dict):
        reason = render.s(problem.get("reason"))
        return label(f"errors.papers.template_invalid.reason.{reason}", reason, **{k: v for k, v in problem.items() if k != "reason"})
    return label(f"papers.language.{detail}", detail) if name == "template_language" else detail


def _gate_text(gate: dict[str, Any]) -> str:
    name = render.s(gate.get("gate"))
    return label(f"papers.gate.{name}", name, count=int(gate.get("count") or 0),
                 items=", ".join(gate.get("items") or []), detail=_gate_detail(gate, name), limit=int(gate.get("limit") or 0),
                 counts=render.s(gate.get("counts") or "main_text"), own=bool(gate.get("own")))


def _accept_hints(state: CliState, pid: str, failing: list[dict[str, Any]]) -> None:
    """How to accept the failing gates that can be accepted one by one."""
    for gate in failing:
        if gate.get("gate") in set(NamesGate):
            state.text(msg("cli.paper.accept_format.hint", id=pid, gate=gate["gate"]), style="dim")


def template_id(state: CliState, value: str) -> str:
    """The id of a template given by its name, as it was added: the id of one with a Chinese name says nothing."""
    if _TEMPLATE_ID_RE.fullmatch(value):
        return value
    named = [x["id"] for x in state.ws_call(state.client().paper_templates) if x.get("name") == value]
    return named[0] if len(named) == 1 else value


@paper_app.command("new", cls=LocalizedCommand)
@cli_command
def paper_new(
    ctx: typer.Context,
    title: Annotated[str, typer.Argument()],
    kind: Annotated[PaperKind, typer.Option("--type", "-t")] = PaperKind.empirical,
    lang: Annotated[str | None, typer.Option("--paper-lang")] = None,
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    template: Annotated[str | None, typer.Option("--template")] = None,
    point: Annotated[list[str] | None, typer.Option("--point", "-p")] = None,
    experiment: Annotated[list[str] | None, typer.Option("--experiment", "-e")] = None,
    run: Annotated[list[str] | None, typer.Option("--run", "-r")] = None,
    author: Annotated[list[str] | None, typer.Option("--author", "-a")] = None,
    keyword: Annotated[list[str] | None, typer.Option("--keyword", "-k")] = None,
    prefix: Annotated[str, typer.Option("--prefix")] = "W",
) -> None:
    state = get_state(ctx)
    fields = {
        "title": title,
        "type": kind.value,
        "paper_language": lang,
        "venue": venue,
        "template": template_id(state, template) if template else None,
        "points": [normalize_id(p, "P") for p in point or []],
        "experiments": [normalize_id(e, "E") for e in experiment or []],
        "runs": [normalize_id(r, "R") for r in run or []],
        "authors": [{"name": a} for a in author or []],
        "keywords": list(keyword or []),
        "prefix": prefix,
    }
    paper = state.ws_call(state.client().create_paper, fields)

    def show() -> None:
        pid = render.s(paper.get("id"))
        state.text(msg("cli.paper.created", id=pid, path=render.s(paper.get("dir"))), style="green")
        if not paper.get("authors"):
            state.text(msg("cli.paper.no_authors_hint", id=pid), style="yellow")
        if paper.get("paper_language") == "en" and _HAN_RE.search(render.s(paper.get("title"))):
            state.text(msg("cli.paper.title_language_hint", path=render.s(paper.get("dir"))), style="yellow")
        state.text(msg("cli.paper.new_hint", id=pid), style="dim")

    state.result(paper, show)


@paper_app.command("list", cls=LocalizedCommand)
@cli_command
def paper_list(ctx: typer.Context, all_: Annotated[bool, typer.Option("--all")] = False) -> None:
    state = get_state(ctx)
    rows = [
        r for r in state.ws_call(state.client().list_papers, include_archived=all_) if isinstance(r, dict)
    ]

    def show() -> None:
        if not rows:
            state.text(msg("cli.paper.none"), style="yellow")
            return
        table = _table(
            (msg("cli.col.id"), {}),
            (msg("cli.col.title"), {"overflow": "fold"}),
            (msg("cli.paper.col.type"), {}),
            (msg("cli.paper.col.language"), {}),
            (msg("cli.paper.col.venue"), {}),
            (msg("cli.col.status"), {}),
        )
        for r in rows:
            table.add_row(
                render.cell(r.get("id")),
                render.cell(r.get("title")),
                render.cell(label(f"papers.type.{r.get('type')}", render.s(r.get("type")))),
                render.cell(
                    label(f"papers.language.{r.get('paper_language')}", render.s(r.get("paper_language")))
                ),
                render.cell(r.get("venue") or "—"),
                render.cell(_status(r.get("status"))),
            )
        state.print(table)

    state.result({"items": rows}, show)


@paper_app.command("show", cls=LocalizedCommand)
@cli_command
def paper_show(ctx: typer.Context, paper: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    data = state.ws_call(state.client().get_paper, paper_id(paper))

    def show() -> None:
        toml = data.get("toml") if isinstance(data.get("toml"), dict) else {}
        authors = [render.s(a.get("name")) for a in toml.get("authors") or [] if isinstance(a, dict)]
        build = data.get("last_build") if isinstance(data.get("last_build"), dict) else None
        if build is None:
            build_text = msg("cli.paper.show.never_built")
        elif build.get("ok"):
            build_text = msg(
                "cli.paper.show.built_ok", pdf=render.s(build.get("pdf")), pages=int(build.get("pages") or 0)
            )
        else:
            build_text = msg(
                "cli.paper.show.built_failed",
                stage=label(f"cli.paper.stage.{build.get('stage')}", render.s(build.get("stage"))),
            )
        actions = [label(f"papers.action.{a}", render.s(a)) for a in data.get("actions") or []]
        rows: list[tuple[str, Any]] = [
            (msg("cli.col.title"), render.s(data.get("title"))),
            (msg("cli.col.status"), _status(data.get("status"))),
            (msg("cli.paper.col.type"), label(f"papers.type.{data.get('type')}", render.s(data.get("type")))),
            (
                msg("cli.paper.col.language"),
                label(f"papers.language.{data.get('paper_language')}", render.s(data.get("paper_language"))),
            ),
            (msg("cli.paper.col.venue"), render.s(data.get("venue") or "—")),
            (msg("cli.paper.field.template"), render.s(data.get("template") or "—")),
            (msg("cli.paper.field.points"), ", ".join(data.get("points") or []) or "—"),
            (msg("cli.paper.field.experiments"), ", ".join(data.get("experiments") or []) or "—"),
            (msg("cli.paper.field.runs"), ", ".join(data.get("runs") or []) or "—"),
            (msg("cli.paper.field.authors"), ", ".join(authors) or msg("cli.paper.field.no_authors")),
            (msg("cli.paper.field.build"), build_text),
            (msg("cli.paper.field.review"), _review_text(data)),
            (msg("cli.paper.field.ai_use"), str(int(data.get("ai_use_entries") or 0))),
            (msg("cli.paper.field.actions"), ", ".join(actions) or "—"),
            (msg("cli.paper.field.dir"), render.s(data.get("dir"))),
        ]
        state.text(f"{render.s(data.get('id'))} · {render.s(data.get('title'))}", style="bold")
        state.print(render.kv_table(rows))
        if isinstance(data.get("format"), dict):
            state.text(msg("cli.paper.format.title"), style="bold")
            _print_format(state, data["format"])
        failing = [g for g in data.get("failing_gates") or [] if isinstance(g, dict)]
        pending = [
            r
            for r in data.get("reference_proposals") or []
            if isinstance(r, dict) and r.get("status") == "pending"
        ]
        if pending:
            state.text(
                msg("cli.paper.show.proposals", count=len(pending), paper=render.s(data.get("id"))),
                style="cyan",
            )
        if data.get("status") == "outline_pending":
            state.text(msg("cli.paper.outline.confirm_now", paper=render.s(data.get("id"))), style="yellow")
        if failing:
            key = "cli.paper.show.failing_gates" if data.get("status") == "submittable" else "cli.paper.gates.title"
            state.text(msg(key, id=render.s(data.get("id"))), style="yellow")
            for gate in failing:
                state.text("· " + _gate_text(gate), style="yellow")
            _accept_hints(state, render.s(data.get("id")), failing)
        _print_toml_error(state, data)

    state.result(data, show)


def _print_toml_error(state: CliState, data: dict[str, Any]) -> bool:
    """Why the paper.toml of ``data`` cannot be read, if so."""
    error = data.get("toml_error")
    if not isinstance(error, dict):
        return False
    details = error.get("details") or {}
    words = {k: v for k, v in details.items() if isinstance(v, str)}
    state.text("⚠ " + label(f"errors.{error.get('code')}", render.s(error.get("message")), **words), style="yellow")
    for entry in details.get("errors") or []:
        if isinstance(entry, dict):
            state.text(f"  {render.s(entry.get('loc'))}: {render.s(entry.get('msg'))}", style="dim")
    return True


def _review_text(data: dict[str, Any]) -> str:
    last = data.get("last_review") if isinstance(data.get("last_review"), dict) else None
    if last is None:
        return msg("cli.paper.show.review_waived") if data.get("review_waived") else msg("cli.paper.show.no_review")
    accepted = set(last.get("accepted") or [])
    still = [i for i in last.get("open_blockers") or [] if i not in accepted]
    return msg("cli.paper.review.round_value", round=int(last.get("round") or 0), blockers=len(still))


@paper_app.command("values", cls=LocalizedCommand)
@cli_command
def paper_values(ctx: typer.Context, paper: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    data = state.ws_call(state.client().paper_values, paper_id(paper))
    values = [v for v in data.get("values") or [] if isinstance(v, dict)]

    def show() -> None:
        if values:
            table = _table(
                (msg("cli.paper.col.key"), {"overflow": "fold"}),
                (msg("cli.paper.col.value"), {"justify": "right"}),
                (msg("cli.paper.col.run"), {}),
                (msg("cli.paper.col.metric"), {"overflow": "fold"}),
            )
            for v in values:
                metric = render.s(v.get("name"))
                if v.get("split"):
                    metric += f" ({v['split']})"
                table.add_row(
                    render.cell(v.get("key")),
                    render.cell(v.get("text")),
                    render.cell(v.get("run")),
                    render.cell(metric),
                )
            state.print(table)
        state.text(
            msg(
                "cli.paper.values.count",
                count=len(values),
                runs=len(data.get("runs") or []),
                path=render.s(data.get("file")),
            ),
            style="green" if values else "yellow",
        )
        for item in data.get("excluded") or []:
            if isinstance(item, dict):
                state.text(
                    "· "
                    + label(
                        f"papers.values.excluded.{item.get('reason')}",
                        render.s(item.get("reason")),
                        run=render.s(item.get("run")),
                    ),
                    style="dim",
                )
        state.text(msg("cli.paper.values.hint"), style="dim")

    state.result(data, show)


def _lint(ctx: typer.Context, paper: str) -> None:
    state = get_state(ctx)
    report = state.ws_call(state.client().lint_numbers, paper_id(paper))
    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]

    def show() -> None:
        for f in findings:
            code = render.s(f.get("code"))
            if code == "unsourced_number":
                text = msg(
                    "papers.lint.unsourced_number",
                    number=render.s(f.get("number")),
                    context=render.s(f.get("context")),
                )
                if f.get("suggestion"):
                    hint = msg("papers.lint.suggest_key", key=render.s(f.get("suggestion")))
                elif f.get("context") == "math":
                    hint = msg("papers.lint.suggest_math")
                elif f.get("context") == "listing":
                    hint = msg("papers.lint.suggest_listing")
                else:
                    hint = msg("papers.lint.suggest_generic")
                text = f"{text} — {hint}"
            else:
                text = label(f"papers.lint.{code}", code, key=render.s(f.get("key")))
            state.text(f"{_where(f)}: {text}", style="red")
        raw = report.get("raw") or []
        if findings:
            state.text(
                msg("cli.paper.lint.found", count=len(findings), files=len(report.get("files") or [])),
                style="red",
            )
        else:
            state.text(msg("cli.paper.lint.ok", files=len(report.get("files") or [])), style="green")
        if raw:
            state.text(msg("cli.paper.lint.raw", count=len(raw)), style="yellow")

    state.result(report, show)
    if findings:
        raise typer.Exit(1)


@paper_app.command("lint-numbers", cls=LocalizedCommand)
@cli_command
def paper_lint_numbers(ctx: typer.Context, paper: Annotated[str, typer.Argument()]) -> None:
    _lint(ctx, paper)


@cli_command
def lint_numbers_cmd(ctx: typer.Context, paper: Annotated[str, typer.Argument()]) -> None:
    """Top-level ``orange lint-numbers`` (plan §5.10)."""
    _lint(ctx, paper)


@paper_app.command("cite-check", cls=LocalizedCommand)
@cli_command
def paper_cite_check(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    no_retraction_check: Annotated[bool, typer.Option("--no-retraction-check")] = False,
) -> None:
    from orange_cli.commands.references import retraction_summary

    state = get_state(ctx)
    report = state.ws_call(
        state.client().cite_check, paper_id(paper), recheck_retractions=not no_retraction_check
    )
    findings = [f for f in report.get("findings") or [] if isinstance(f, dict)]
    errors = int(report.get("errors") or 0)

    def show() -> None:
        styles = {"error": "red", "warning": "yellow", "todo": "cyan"}
        for f in findings:
            text = label(
                f"papers.cite.{f.get('code')}",
                render.s(f.get("code")),
                key=render.s(f.get("citekey")),
                token=render.s(f.get("token")),
            )
            state.text(f"{_where(f)}: {text}", style=styles.get(render.s(f.get("severity")), None))
        state.text(
            msg(
                "cli.paper.cite.summary",
                cited=len(report.get("cited") or []),
                errors=errors,
                warnings=int(report.get("warnings") or 0),
                todos=int(report.get("todos") or 0),
            ),
            style="red" if errors else "green",
        )
        state.text(
            msg(
                "cli.paper.cite.bib",
                count=len(report.get("bib_keys") or []),
                path=render.s(report.get("bib")),
            ),
            style="dim",
        )
        retractions = report.get("retractions")
        if isinstance(retractions, dict):
            text, style = retraction_summary(retractions)
            state.text(text, style=style)
        failure = report.get("retractions_error")
        if isinstance(failure, dict):
            reason = label(f"errors.{failure.get('code')}", render.s(failure.get("message") or failure.get("code")))
            state.text(msg("cli.paper.cite.retractions_failed", error=reason), style="yellow")

    state.result(report, show)
    if errors:
        raise typer.Exit(1)


def _print_issues(state: CliState, issues: list[dict[str, Any]], style: str, limit: int = 30) -> None:
    for item in issues[:limit]:
        where = _where(item)
        state.text((f"{where}: " if where else "") + issue_text(item), style=style)
    if len(issues) > limit:
        state.text(msg("cli.paper.more", count=len(issues) - limit), style="dim")


def _format_sentence(view: dict[str, Any]) -> str:
    """The pages of the last build and the page limit, in one sentence (``papers.format.<verdict>``)."""
    pages = view.get("pages") if isinstance(view.get("pages"), dict) else {}
    venue = view.get("venue") if isinstance(view.get("venue"), dict) else {}
    return msg(
        f"papers.format.{'over_float' if view.get('text_within') else view.get('verdict')}",
        main=pages.get("main") or 0,
        total=pages.get("total") or 0,
        page=pages.get("text_end") or 0,
        counted=view.get("counted") or 0,
        counts=render.s(view.get("counts") or "main_text"),
        venue=render.s(venue.get("name")),
        limit=view.get("limit") or 0,
        own=bool(view.get("own_limit")),
        template=render.s(view.get("template_name")),
        detail=_gate_detail(view, render.s(view.get("verdict"))),
    )


def _print_names(state: CliState, names: Any) -> None:
    """Whether the PDF prints the authors, and why (``author_names`` of the paper)."""
    if not isinstance(names, dict):  # a server from before the names
        return
    case = render.s(names.get("case"))
    wrong = case == "printed_blind" and not names.get("accepted")
    line = msg(f"papers.names.{case}", venue=render.s(names.get("venue")))
    line = msg("papers.names.accepted", text=line) if names.get("accepted") else line
    state.text(line, style="bold red" if wrong else "yellow" if case in ("hidden", "not_written") else None)
    if names.get("switches"):
        state.text(msg("papers.names.switches", items=joined(names["switches"], 0)), style="yellow")
    if names.get("main"):
        state.text(render.s(names["main"]), style="dim")
    if names.get("outdated"):
        state.text(msg("papers.names.outdated"), style="yellow")
    if names.get("acknowledgements_left_out"):
        state.text(msg("papers.names.acknowledgements"), style="dim")


def _place_text(place: dict[str, Any]) -> str:
    """A place of the last build that shows who the authors are, or may do so, and where it is."""
    args = {"page": render.s(place.get("page") or "none"), "host": render.s(place.get("host") or "none"),
            "name": render.s(place.get("name") or "?"), "figure": "yes" if place.get("file") else "none"}  # fmt: skip
    text = msg(f"papers.names.place.{place.get('code')}", count=int(place.get("count") or 1), **args)
    text = msg("papers.names.accepted", text=text) if place.get("accepted") else text
    words = " " + msg("papers.names.words", words=render.s(place["words"])) if place.get("words") else ""
    return text + words + (f" ({where})" if (where := _where(place)) else "")


def _print_format(state: CliState, view: Any) -> None:
    """What the last build looks like (``format`` of the paper): pages, then what to look at."""
    if not isinstance(view, dict):
        return
    pages = view.get("pages") if isinstance(view.get("pages"), dict) else {}
    venue = view.get("venue") if isinstance(view.get("venue"), dict) else {}
    main, text_end = pages.get("main"), pages.get("text_end")
    state.text(_format_sentence(view), style="bold red" if view.get("state") == "failed" else None)
    if view.get("own_limit"):
        profile = render.s(view.get("profile_limit") or "none")
        state.text(
            msg("papers.format.own_limit", limit=view.get("limit") or 0, venue=render.s(venue.get("name")), profile=profile)
        )
    if view.get("verdict") == "template_not_ready" and view.get("template_layer") == "user":
        state.text(msg("cli.paper.format.try_again", template=render.s(view.get("template"))), style="dim")
    if view.get("verdict") == "template_not_linked" and view.get("template_layer"):  # it is there
        by_hand = "papers.format.link_by_hand" if view["template_layer"] != "user" else "cli.paper.format.link"
        args = {"venue": render.s(venue.get("name")), "id": render.s(venue.get("id")), "template": render.s(view.get("template"))}
        state.text(msg(by_hand, **args), style="dim")
    _print_names(state, view.get("author_names"))
    for note in view.get("open_places") or []:
        state.text("· " + note_text(note), style="yellow")
    if "issues" not in view:
        return
    if main:
        if main > text_end:
            if not view.get("text_within"):  # the sentence above says it
                state.text(msg("papers.format.float_after", page=text_end, main=main))
        elif pages.get("used_percent"):
            state.text(msg("papers.format.page_used", page=text_end, percent=pages["used_percent"]))
        state.text(
            msg(
                "papers.format.counted",
                with_references=pages["with_references"],
                total=pages.get("total") or 0,
                counts=render.s(view.get("counts") or "main_text"),
                uncounted=msg("points.view.list_separator").join(render.s(n) for n in view.get("uncounted") or []) or "none",
            ),
            style="dim",
        )
    for place in view.get("places") or []:
        serious = place.get("blocking") and not place.get("accepted")
        state.text("· " + _place_text(place), style="red" if serious else "yellow")
    if view.get("more_places"):
        state.text(msg("papers.names.more_places", count=view["more_places"]), style="dim")
    for item in view["issues"]:
        where = _where(item)
        state.text("· " + _format_text(item) + (f" ({where})" if where else ""), style="yellow")
        if (chart := item.get("chart") or {}).get("state") == "redraw":
            width = str(chart.get("width_mm") or "none")
            state.text("  " + msg("cli.figure.redraw_hint", name=render.s(chart.get("name")), width=width), style="dim")
            if papers := chart.get("papers"):
                state.text("  " + msg("papers.format.chart_papers", papers=render.s(", ".join(papers))), style="dim")
    if view.get("more"):
        state.text(msg("papers.format.more", count=view["more"]), style="dim")
    unchecked = view.get("unchecked") or []
    for name in unchecked:
        state.text(msg(f"papers.format.unchecked.{name}"), style="yellow")
    if not view["issues"] and not unchecked:
        state.text(msg("papers.format.clean"), style="green")
    searched = str((view.get("author_names") or {}).get("case")).startswith("omitted")
    if searched and not view.get("places") and not {"names", "authors"} & set(unchecked):
        state.text(msg("papers.names.clean"), style="green")
    state.text(msg("papers.format.not_checked"), style="dim")
    if searched:
        state.text(msg("papers.names.not_checked"), style="dim")


def _format_text(item: dict[str, Any]) -> str:
    """One thing the last build is to be looked at for (as the paper page says it)."""
    args = {k: render.s(item[k]) if item.get(k) else "none" for k in ("number", "key", "page")}
    what = msg(f"papers.format.what.{item.get('kind')}", words=render.s(item.get("what") or "none"), **args)
    chart = item.get("chart") or {}
    code = f"{item.get('code')}{'_inside' if item.get('inner') else '_orange' if chart else ''}"
    amounts = {"mm": item.get("mm"), "pt": item.get("pt"), "dpi": item.get("dpi"), "width": item.get("width_mm")}
    drawn = {"chart": render.s(chart.get("state")), "drawn": chart.get("width_mm") or 0, "scaled": bool(item.get("scaled"))}
    return msg(f"papers.format.issue.{code}", what=what, font=render.s(item.get("font") or "?"), **amounts, **drawn)


@paper_app.command("format", cls=LocalizedCommand)
@cli_command
def paper_format(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    template: Annotated[str | None, typer.Option("--template")] = None,
    page_limit: Annotated[str | None, typer.Option("--page-limit")] = None,
    counts: Annotated[PageCounts | None, typer.Option("--counts")] = None,
    short_title: Annotated[str | None, typer.Option("--short-title")] = None,
    names: Annotated[AuthorNames | None, typer.Option("--names")] = None,
) -> None:
    from orange_cli.state import CliError

    def given(value: str) -> str | None:
        return None if value.strip().lower() == "none" else value.strip()

    state = get_state(ctx)
    pid = paper_id(paper)
    client = state.client()
    changes: dict[str, Any] = {}
    if page_limit is not None:
        limit = given(page_limit)
        if limit is not None and not (limit.isascii() and limit.isdigit() and 1 <= int(limit[:5]) <= 1000):
            raise CliError("cli.paper.format.bad_limit", "--page-limit needs 1 to 1000 pages, or none", exit_code=2)
        changes["page_limit"] = int(limit) if limit is not None else None
    if counts is not None:
        changes["page_limit_counts"] = counts.value
    if template is not None:
        changes["template"] = template_id(state, value) if (value := given(template)) else None
    if short_title is not None:
        changes["short_title"] = given(short_title)
    if names is not None:
        changes["names"] = names.value
    data = state.ws_call(client.get_paper, pid)
    own = isinstance(data.get("page_limit"), dict) and data["page_limit"].get("own")
    if counts is not None and not changes.get("page_limit", own) and not data.get("toml_error"):
        raise CliError("cli.paper.format.counts_alone", "--counts needs --page-limit", exit_code=2)
    if venue is not None:
        changes["venue"] = given(venue)
        if template is None and changes["venue"]:
            found = state.ws_call(client.paper_templates, venue=changes["venue"], language=data.get("paper_language"))
            if found and found[0].get("official"):
                changes["template"] = found[0]["id"]
    before = data.get("toml_file_sha256")
    if changes:
        data = state.ws_call(client.set_paper_format, pid, {**changes, "toml_sha256": before})

    def show() -> None:
        view = data.get("format") if isinstance(data.get("format"), dict) else None
        broken = _print_toml_error(state, data)
        state.print(
            render.kv_table(
                [
                    (msg("cli.paper.col.venue"), render.s(data.get("venue") or "—")),
                    (msg("cli.paper.field.template"), render.s(data.get("template") or "—")),
                    *([] if broken else [(msg("cli.paper.format.limit"), _limit_text(data))]),
                    *([(msg("cli.paper.format.short_title"), short)] if (short := _short_title(data)) else []),
                ]
            )
        )
        if changes:
            saved = data.get("toml_file_sha256") != before
            if names is not None or venue is not None:  # a venue that reviews blind leaves the names out
                _print_names(state, data.get("author_names"))
            state.text(msg(f"cli.paper.format.{'saved' if saved else 'unchanged'}", id=pid), style="green" if saved else None)
        elif view is None:
            _print_names(state, data.get("author_names"))
            state.text(msg("cli.paper.format.no_build"), style="dim")
        else:
            _print_format(state, view)

    state.result(data, show)


@paper_app.command("accept-format", cls=LocalizedCommand)
@cli_command
def paper_accept_format(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    gate: Annotated[NamesGate, typer.Option("--gate")],
    reason: Annotated[str, typer.Option("--reason")],
) -> None:
    state = get_state(ctx)
    pid = paper_id(paper)
    client = state.client()
    places: list[dict[str, Any]] = []
    revision, more = None, 0
    if gate is NamesGate.not_anonymous:  # say what is accepted, and accept nothing that came after it
        seen = state.ws_call(client.get_paper, pid)
        view = seen.get("format") if isinstance(seen.get("format"), dict) else {}
        places = [p for p in view.get("places") or [] if p.get("blocking") and not p.get("accepted")]
        revision = seen.get("revision")
        if all(p.get("blocking") for p in view.get("places") or []):  # what blocks comes first: else the rest are hints
            more = view.get("more_places") or 0
    data = state.ws_call(client.accept_format, pid, gate=gate.value, reason=reason, revision=revision)

    def show() -> None:
        for place in places:
            state.text("· " + _place_text(place))
        if more:
            state.text(msg("papers.names.more_places", count=more), style="dim")
        state.text(msg("cli.paper.accept_format.done", id=pid), style="green")

    state.result(data, show)


def _short_title(data: dict[str, Any]) -> str:
    settings = (data.get("toml") or {}).get("format") if isinstance(data.get("toml"), dict) else None
    text = (settings or {}).get("short_title")
    return render.s(text) if text else ""


def _limit_text(data: dict[str, Any]) -> str:
    limit = data.get("page_limit") if isinstance(data.get("page_limit"), dict) else {}
    if not limit.get("pages"):
        return "—"
    counts = msg(f"venues.page_count.{limit.get('counts') or 'none'}")
    return msg(f"cli.paper.format.limit_{'own' if limit.get('own') else 'profile'}", limit=limit["pages"], counts=counts)


@paper_app.command("build", cls=LocalizedCommand)
@cli_command
def paper_build(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    engine: Annotated[Engine, typer.Option("--engine")] = Engine.auto,
    timeout: Annotated[int, typer.Option("--timeout", min=10, max=1800)] = 180,
) -> None:
    state = get_state(ctx)
    pid = paper_id(paper)
    state.note(msg("cli.paper.building", id=pid))
    result = state.ws_call(state.client().build_paper, pid, engine=engine.value, timeout_s=timeout)
    errors = [e for e in result.get("errors") or [] if isinstance(e, dict)]
    warnings = [w for w in result.get("warnings") or [] if isinstance(w, dict)]

    def show() -> None:
        eng = result.get("engine") if isinstance(result.get("engine"), dict) else {}
        if result.get("ok"):
            state.text(
                msg(
                    "cli.paper.build.ok",
                    path=render.s(result.get("pdf")),
                    pages=int(result.get("pages") or 0),
                    seconds=round(int(result.get("duration_ms") or 0) / 1000, 1),
                ),
                style="green",
            )
        else:
            stage = render.s(result.get("stage"))
            state.text(
                msg("cli.paper.build.failed", stage=label(f"cli.paper.stage.{stage}", stage)), style="red"
            )
            _print_issues(state, errors, "red")
        if eng:
            state.text(
                msg(
                    "cli.paper.build.engine",
                    engine=label(f"papers.engine.{eng.get('kind')}", render.s(eng.get("kind"))),
                    version=render.s(eng.get("version") or "—"),
                    bibliography=render.s(result.get("bibliography") or "—"),
                ),
                style="dim",
            )
        _print_issues(state, warnings, "yellow", limit=15)
        if result.get("ok"):
            _print_format(state, result.get("format"))
        if result.get("todos"):
            state.text(msg("cli.paper.build.todos", count=int(result["todos"])), style="cyan")
        if result.get("log") and not result.get("ok"):
            state.text(msg("cli.paper.build.log", path=render.s(result.get("log"))), style="dim")

    state.result(result, show)
    if not result.get("ok"):
        raise typer.Exit(1)


@paper_app.command("export-word", cls=LocalizedCommand)
@cli_command
def paper_export_word(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    csl: Annotated[str | None, typer.Option("--csl")] = None,
    reference_doc: Annotated[Path | None, typer.Option("--reference-doc")] = None,
    timeout: Annotated[int, typer.Option("--timeout", min=10, max=600)] = 120,
) -> None:
    state = get_state(ctx)
    pid = paper_id(paper)
    style = csl
    if style and style not in ("gb7714-2015-numeric", "gb7714-2015-author-date", "chicago-author-date"):
        style = str(Path(style).expanduser().absolute())
    reference = str(reference_doc.expanduser().absolute()) if reference_doc is not None else None
    if not state.json_output:
        state.note(msg("cli.paper.word.exporting", id=pid))
        names = state.ws_call(state.client().get_paper, pid).get("author_names") or {}
    result = state.ws_call(
        state.client().export_paper_word, pid, csl=style, reference_doc=reference, timeout_s=timeout
    )
    errors = [item for item in result.get("errors") or [] if isinstance(item, dict)]
    warnings = [item for item in result.get("warnings") or [] if isinstance(item, dict)]

    def show() -> None:
        if result.get("ok"):
            state.text(
                msg("cli.paper.word.ok", path=render.s(result.get("file")), bytes=int(result.get("bytes") or 0)),
                style="green",
            )
        else:
            stage = render.s(result.get("stage"))
            state.text(msg("cli.paper.word.failed", stage=label(f"cli.paper.stage.{stage}", stage)), style="red")
        state.text(
            msg(
                "cli.paper.word.style",
                csl=render.s(result.get("csl") or "—"),
                figures=int(result.get("figures") or 0),
                tables=int(result.get("tables") or 0),
                equations=int(result.get("equations") or 0),
            ),
            style="dim",
        )
        _print_issues(state, errors, "red")
        _print_issues(state, warnings, "yellow", limit=15)
        if len(warnings) > 15 and result.get("file"):
            report = str(result["file"]).rpartition("/")[0] + "/word-report.json"
            state.text(msg("cli.paper.word.report", path=render.s(report)), style="dim")
        if result.get("ok") and str(names.get("case")).startswith("omitted"):
            state.text(msg("papers.word.names"), style="yellow")
        state.text(msg("cli.paper.word.one_way"), style="dim")

    state.result(result, show)
    if not result.get("ok"):
        raise typer.Exit(1)


@paper_app.command("mark", cls=LocalizedCommand)
@cli_command
def paper_mark(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    action: Annotated[PaperMark, typer.Argument()],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
) -> None:
    state = get_state(ctx)
    pid = paper_id(paper)
    try:
        data = state.ws_call(state.client().mark_paper, pid, _MARK_ACTIONS[action.value], reason=reason)
    except OrangeApiError as exc:
        failing = exc.details.get("failing") if isinstance(exc.details, dict) else None
        if exc.code == "papers.invalid_transition" and isinstance(failing, list) and not state.json_output:
            state.text(msg("cli.paper.gates.title", id=pid), style="red")
            for gate in failing:
                if isinstance(gate, dict):
                    state.text("· " + _gate_text(gate), style="red")
            _accept_hints(state, pid, [g for g in failing if isinstance(g, dict)])
        raise

    def show() -> None:
        state.text(
            msg("cli.paper.marked", id=render.s(data.get("id")), status=_status(data.get("status"))),
            style="green",
        )
        view = data.get("format") if isinstance(data.get("format"), dict) else {}
        if data.get("status") == "submittable" and view.get("state") == "not_compared":
            state.text(_format_sentence(view), style="yellow")  # nobody compared the pages with a limit

    state.result(data, show)


# ============================================================================================
# the writing job (docs/dev/WRITING.md part 2)
# ============================================================================================


_ACTIVE_JOB_STATES = frozenset({"pending", "running", "waiting_input", "paused", "orphaned"})


def _latest_write_job(
    state: CliState,
    pid: str,
    job: str | None,
    kinds: tuple[str, ...] = ("write", "review", "cite_support"),
) -> dict[str, Any]:
    """The job ``job``, else the newest active (or else newest) writing, review or citation-support
    job of the paper."""
    from orange_cli.commands.common import normalize_id
    from orange_cli.state import CliError

    client = state.client()
    if job:
        return state.ws_call(client.get_job, normalize_id(job, "J"))
    jobs = [
        j
        for kind in kinds
        for j in state.ws_call(client.list_jobs, kind)
        if isinstance(j, dict) and (j.get("params") or {}).get("paper_id") == pid
    ]
    if not jobs:
        raise CliError("cli.paper.write.no_job", "no writing job for this paper", details={"id": pid})
    active = [j for j in jobs if j.get("state") in _ACTIVE_JOB_STATES]
    pool = active or jobs
    return max(pool, key=lambda j: (str(j.get("created_at") or ""), str(j.get("id") or "")))


@paper_app.command("write", cls=LocalizedCommand)
@cli_command
def paper_write(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    section: Annotated[list[str] | None, typer.Option("--section", "-s")] = None,
    engine: Annotated[Engine, typer.Option("--engine")] = Engine.auto,
    timeout: Annotated[int, typer.Option("--timeout", min=10, max=1800)] = 180,
    budget: Annotated[float | None, typer.Option("--budget", min=0)] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f")] = False,
    model: Annotated[list[str] | None, typer.Option("--model", "-m")] = None,
) -> None:
    """Start the writing job of a paper: outline (you confirm it) → sections → references → build."""
    from orange_cli.commands.research import _currency, _follow, _resume_point
    from orange_cli.progress import JobView

    state = get_state(ctx)
    client = state.client()
    pid = paper_id(paper)
    since = _resume_point(state, client) if follow else None
    models = parse_model_options(model)
    job = state.ws_call(
        client.start_writing, pid, sections=list(section or []) or None, engine=engine.value, timeout_s=timeout,
        budget=budget, models=models,
    )  # fmt: skip
    if follow:
        if state.json_output:
            state.emit_json_line(job)
        else:
            state.text(msg("cli.paper.write.started", id=render.s(job.get("id")), paper=pid), style="green")
        _follow(state, client, JobView.from_job(job, _currency(state)), since)
        return

    def show() -> None:
        state.text(msg("cli.paper.write.started", id=render.s(job.get("id")), paper=pid), style="green")
        state.text(msg("cli.paper.write.hint", paper=pid), style="dim")

    state.result(job, show)


@paper_app.command("progress", cls=LocalizedCommand)
@cli_command
def paper_progress(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f")] = False,
) -> None:
    """The latest writing job of a paper (``--follow``: live, like ``orange explore status -f``)."""
    from orange_cli.commands.research import _after_hint, _currency, _follow, _resume_point
    from orange_cli.progress import JobView, render_job_panel

    state = get_state(ctx)
    client = state.client()
    pid = paper_id(paper)
    since = _resume_point(state, client) if follow else None
    target = _latest_write_job(state, pid, job)
    view = JobView.from_job(target, _currency(state))
    if follow:
        _follow(state, client, view, since)
        return

    def show() -> None:
        state.print(render_job_panel(view))
        _after_hint(state, view)

    state.result(target, show)


@paper_app.command("outline", cls=LocalizedCommand)
@cli_command
def paper_outline(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    confirm: Annotated[bool, typer.Option("--confirm")] = False,
    revise: Annotated[str | None, typer.Option("--revise")] = None,
) -> None:
    """Show the outline, confirm it (``--confirm``) or ask for changes (``--revise "…"``)."""
    from orange_cli.state import CliError

    state = get_state(ctx)
    client = state.client()
    pid = paper_id(paper)
    if confirm and revise is not None:
        raise CliError("cli.paper.outline.one_action", "give either --confirm or --revise")
    if confirm or revise is not None:
        action = "confirm" if confirm else "revise"
        if action == "revise" and not (revise or "").strip():
            raise CliError("cli.paper.outline.note_required", "--revise needs a note saying what to change")
        data = state.ws_call(client.outline_action, pid, action, note=(revise or "").strip())

        def done() -> None:
            key = "cli.paper.outline.confirmed" if action == "confirm" else "cli.paper.outline.revise_sent"
            state.text(msg(key, paper=pid), style="green")

        state.result(data, done)
        return
    data = state.ws_call(client.get_outline, pid)

    def show() -> None:
        text = render.s(data.get("markdown")).strip()
        if text:
            state.text(text)
        else:
            state.text(msg("cli.paper.outline.empty", paper=pid), style="yellow")
        state.text("")
        state.text(msg("cli.paper.outline.status", status=_status(data.get("status")), file=render.s(data.get("file"))),
                   style="bold")  # fmt: skip
        if data.get("question_id"):
            state.text(msg("cli.paper.outline.waiting", paper=pid, question=render.s(data.get("question_id"))),
                       style="yellow")  # fmt: skip
        elif not data.get("confirmed"):
            state.text(msg("cli.paper.outline.confirm_hint", paper=pid), style="dim")

    state.result(data, show)


@paper_app.command("refs", cls=LocalizedCommand)
@cli_command
def paper_refs(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    all_: Annotated[bool, typer.Option("--all")] = False,
) -> None:
    """References the writing job found and verified for missing citations (proposals)."""
    state = get_state(ctx)
    pid = paper_id(paper)
    rows = [
        r
        for r in state.ws_call(state.client().list_reference_proposals, pid, include_closed=all_)
        if isinstance(r, dict)
    ]

    def show() -> None:
        if not rows:
            state.text(msg("cli.paper.refs.none", paper=pid), style="yellow")
            return
        for r in rows:
            status = label(f"cli.paper.refs.status.{r.get('status')}", render.s(r.get("status")))
            state.text(f"{render.s(r.get('id'))} · {render.s(r.get('description'))} · {status}", style="bold")
            if r.get("section"):
                state.text(
                    "  " + msg("cli.paper.refs.section", section=render.s(r.get("section"))), style="dim"
                )
            for n, c in enumerate(r.get("candidates") or [], start=1):
                if not isinstance(c, dict):
                    continue
                authors = ", ".join(render.s(a) for a in (c.get("authors") or [])[:3])
                meta = "; ".join(
                    x for x in (render.s(c.get("year") or ""), authors, render.s(c.get("venue") or "")) if x
                )
                state.text(
                    f"  {n}. {render.s(c.get('title'))}"
                    + (f" ({meta})" if meta else "")
                    + f" — {render.s(c.get('key'))}"
                )
        state.text(msg("cli.paper.refs.hint", paper=pid), style="dim")

    state.result({"items": rows}, show)


@paper_app.command("accept-ref", cls=LocalizedCommand)
@cli_command
def paper_accept_ref(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    proposal: Annotated[str, typer.Argument()],
    candidate: Annotated[int, typer.Option("--candidate", "-c", min=1, max=10)] = 1,
) -> None:
    """Add a proposed reference to the library (verified already); a later revision may cite it."""
    state = get_state(ctx)
    pid = paper_id(paper)
    data = state.ws_call(state.client().accept_reference, pid, proposal.strip().upper(), candidate=candidate)

    def show() -> None:
        state.text(
            msg("cli.paper.refs.accepted", citekey=render.s(data.get("citekey")), paper=pid), style="green"
        )

    state.result(data, show)


@paper_app.command("dismiss-ref", cls=LocalizedCommand)
@cli_command
def paper_dismiss_ref(
    ctx: typer.Context, paper: Annotated[str, typer.Argument()], proposal: Annotated[str, typer.Argument()]
) -> None:
    state = get_state(ctx)
    pid = paper_id(paper)
    data = state.ws_call(state.client().dismiss_reference, pid, proposal.strip().upper())

    def show() -> None:
        state.text(msg("cli.paper.refs.dismissed", proposal=render.s(data.get("proposal"))), style="green")

    state.result(data, show)


@paper_app.command("report", cls=LocalizedCommand)
@cli_command
def paper_report(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    job: Annotated[str | None, typer.Option("--job", "-j")] = None,
) -> None:
    """The report of the latest writing job of a paper (Markdown)."""
    from rich.markdown import Markdown

    state = get_state(ctx)
    pid = paper_id(paper)
    target = _latest_write_job(state, pid, job)
    jid = str(target.get("id"))
    markdown = state.ws_call(state.client().job_report, jid)
    if state.json_output:
        state.emit_json({"job_id": jid, "paper": pid, "markdown": markdown})
    elif state.console.is_terminal:
        state.print(Markdown(markdown))
    else:
        state.text(markdown)


# ============================================================================================
# the review stage (docs/dev/WRITING.md part 3): a pre-submission self-check
# ============================================================================================


def _severity(value: Any) -> str:
    return label(f"papers.review.md.severity.{value}", render.s(value))


@paper_app.command("review", cls=LocalizedCommand)
@cli_command
def paper_review(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    rounds: Annotated[int | None, typer.Option("--rounds", min=1, max=10)] = None,
    no_revise: Annotated[bool, typer.Option("--no-revise")] = False,
    engine: Annotated[Engine, typer.Option("--engine")] = Engine.auto,
    timeout: Annotated[int, typer.Option("--timeout", min=10, max=1800)] = 180,
    budget: Annotated[float | None, typer.Option("--budget", min=0)] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f")] = False,
    model: Annotated[list[str] | None, typer.Option("--model", "-m")] = None,
    panel: Annotated[bool | None, typer.Option("--panel/--no-panel")] = None,
) -> None:
    """Start the pre-submission self-check of a paper: reviewers → revision → review again."""
    from orange_cli.commands.research import _currency, _follow, _resume_point
    from orange_cli.progress import JobView

    state = get_state(ctx)
    client = state.client()
    pid = paper_id(paper)
    since = _resume_point(state, client) if follow else None
    models = parse_model_options(model)
    job = state.ws_call(
        client.start_review, pid, rounds=rounds, revise=not no_revise, engine=engine.value, timeout_s=timeout,
        budget=budget, models=models, panel=panel,
    )  # fmt: skip
    if follow:
        if state.json_output:
            state.emit_json_line(job)
        else:
            state.text(msg("cli.paper.review.started", id=render.s(job.get("id")), paper=pid), style="green")
        _follow(state, client, JobView.from_job(job, _currency(state)), since)
        return

    def show() -> None:
        state.text(msg("cli.paper.review.started", id=render.s(job.get("id")), paper=pid), style="green")
        state.text(msg("cli.paper.review.self_check_note"), style="dim")
        state.text(msg("cli.paper.review.hint", paper=pid), style="dim")

    state.result(job, show)


def _review_gate_line(state: CliState, data: dict[str, Any], pid: str) -> None:
    last = data.get("last_review") if isinstance(data.get("last_review"), dict) else None
    if last is None:
        if data.get("review_waived"):
            state.text(msg("cli.paper.reviews.waived"), style="dim")
        return
    accepted = set(last.get("accepted") or [])
    still = [i for i in last.get("open_blockers") or [] if i not in accepted]
    if still:
        state.text(msg("cli.paper.reviews.open_blockers", count=len(still), items=", ".join(still), paper=pid),
                   style="yellow")  # fmt: skip
        disputed = [i for i in still if i in (last.get("disputed") or [])]
        if disputed:  # the review panel: the reviewers and the area chair do not agree; the user settles it
            state.text(msg("cli.paper.reviews.disputed", items=", ".join(disputed), paper=pid), style="yellow")
    elif accepted:
        state.text(msg("cli.paper.reviews.accepted", items=", ".join(sorted(accepted))), style="dim")


@paper_app.command("reviews", cls=LocalizedCommand)
@cli_command
def paper_reviews(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    round_: Annotated[str | None, typer.Option("--round", "-r")] = None,
) -> None:
    """List the self-check rounds of a paper, or show one (``--round N`` or ``--round latest``)."""
    from rich.markdown import Markdown

    state = get_state(ctx)
    client = state.client()
    pid = paper_id(paper)
    if round_ is not None:
        data = state.ws_call(client.get_review, pid, round_.strip().lower())
        if state.json_output:
            state.emit_json(data)
            return
        text = render.s(data.get("markdown"))
        if data.get("response_markdown"):
            text += "\n\n" + render.s(data.get("response_markdown"))
        if state.console.is_terminal:
            state.print(Markdown(text))
        else:
            state.text(text)
        state.text(msg("cli.paper.reviews.files", dir=render.s(data.get("dir"))), style="dim")
        return
    data = state.ws_call(client.list_reviews, pid)
    rows = [r for r in data.get("items") or [] if isinstance(r, dict)]

    def show() -> None:
        state.text(msg("cli.paper.reviews.title", paper=pid), style="bold")
        if not rows:
            state.text(msg("cli.paper.reviews.none", paper=pid), style="yellow")
            _review_gate_line(state, data, pid)
            return
        table = _table(
            (msg("cli.paper.reviews.col.round"), {}),
            (_severity("blocker"), {"justify": "right"}),
            (_severity("major"), {"justify": "right"}),
            (_severity("minor"), {"justify": "right"}),
            (msg("cli.paper.reviews.col.dropped"), {"justify": "right"}),
            (msg("cli.paper.reviews.col.hidden"), {"justify": "right"}),
            (msg("cli.paper.reviews.col.revised"), {}),
            (msg("cli.paper.reviews.col.dir"), {"overflow": "fold"}),
        )
        for r in rows:
            table.add_row(
                render.cell(r.get("round")),
                render.cell(r.get("blockers")),
                render.cell(r.get("majors")),
                render.cell(r.get("minors")),
                render.cell(r.get("dropped")),
                render.cell(r.get("hidden_pieces")),
                render.cell(msg("cli.paper.reviews.revised.yes") if r.get("revised") else msg("cli.paper.reviews.revised.no")),
                render.cell(r.get("dir")),
            )
        state.print(table)
        _review_gate_line(state, data, pid)
        state.text(msg("cli.paper.reviews.hint", paper=pid), style="dim")

    state.result(data, show)


@paper_app.command("accept-review", cls=LocalizedCommand)
@cli_command
def paper_accept_review(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    reason: Annotated[str, typer.Option("--reason")],
    item: Annotated[list[str] | None, typer.Option("--item", "-i")] = None,
) -> None:
    """Accept the open blockers of the latest self-check round (recorded, with your reason)."""
    state = get_state(ctx)
    pid = paper_id(paper)
    data = state.ws_call(state.client().accept_review, pid, reason=reason, items=[i.strip().upper() for i in item or []])

    def show() -> None:
        last = data.get("last_review") if isinstance(data.get("last_review"), dict) else None
        if last is None:
            state.text(msg("cli.paper.reviews.waived_now", paper=pid), style="green")
        else:
            if last.get("accepted"):
                state.text(
                    msg("cli.paper.reviews.accepted_now", items=", ".join(last.get("accepted") or []),
                        round=int(last.get("round") or 0)),
                    style="green",
                )  # fmt: skip
            if last.get("accepted_sources_sha256"):
                state.text(msg("cli.paper.reviews.accepted_current_now", round=int(last.get("round") or 0)), style="green")
        gates = [g for g in data.get("gates") or [] if isinstance(g, dict)]
        if gates:
            state.text(msg("cli.paper.gates.title", id=pid), style="yellow")
            for gate in gates:
                state.text("· " + _gate_text(gate), style="yellow")

    state.result(data, show)


@paper_app.command("review-external", cls=LocalizedCommand)
@cli_command
def paper_review_external(
    ctx: typer.Context,
    file: Annotated[Path, typer.Argument()],
    out: Annotated[Path | None, typer.Option("--out", "-o")] = None,
    confirm_remote: Annotated[bool, typer.Option("--confirm-remote")] = False,
) -> None:
    """Review someone else's manuscript on this computer (results in a local folder only)."""
    from orange_cli.commands.common import is_interactive

    state = get_state(ctx)
    client = state.client()
    path = file.expanduser().resolve()
    target = out.expanduser().resolve() if out is not None else None
    if not state.json_output:
        state.text(msg("papers.review.external.warning"), style="yellow")
    try:
        data = state.ws_call(client.review_external, path, out=target, confirm_remote=confirm_remote)
    except OrangeApiError as exc:
        if exc.code != "papers.external_review_remote" or state.json_output:
            raise
        roles = exc.details.get("roles") if isinstance(exc.details, dict) else None
        state.text(msg("cli.paper.review_external.remote"), style="red")
        for r in roles or []:
            if isinstance(r, dict):
                state.text(
                    "· " + msg("cli.paper.review_external.remote_model",
                               role=label(f"models.role.{r.get('role')}.name", render.s(r.get("role"))),
                               model=render.s(r.get("model"))),
                    style="red",
                )  # fmt: skip
        if not is_interactive() or not typer.confirm(msg("cli.paper.review_external.confirm"), default=False):
            state.text(msg("cli.paper.review_external.refused_hint"), style="dim")
            raise typer.Exit(1) from None
        data = state.ws_call(client.review_external, path, out=target, confirm_remote=True)

    def show() -> None:
        state.text(msg("cli.paper.review_external.done", dir=render.s(data.get("dir"))), style="green")
        state.text(
            msg("cli.paper.review_external.counts", blockers=int(data.get("blockers") or 0),
                majors=int(data.get("majors") or 0), minors=int(data.get("minors") or 0)),
        )  # fmt: skip
        hidden = data.get("hidden_text") if isinstance(data.get("hidden_text"), dict) else {}
        pieces = sum(int(v) for v in (hidden.get("pieces") or {}).values())
        chars = sum(int(v) for v in (hidden.get("characters") or {}).values())
        if pieces or chars:
            state.text(msg("cli.paper.review_external.hidden", pieces=pieces, characters=chars), style="yellow")
        undecodable = [f for f in hidden.get("undecodable") or [] if isinstance(f, dict)]
        glyphs = sum(int(f.get("glyphs") or 0) for f in undecodable)
        if glyphs:  # text Orange could not decode: the reviewers saw U+FFFD there
            fonts = ", ".join(sorted({render.s(f.get("font")) for f in undecodable}))
            state.text(msg("cli.paper.review_external.undecodable", count=glyphs, fonts=fonts), style="yellow")
        if data.get("remote_confirmed"):
            state.text(msg("cli.paper.review_external.remote_used"), style="yellow")

    state.result(data, show)


# ============================================================================================
# citation support check (docs/dev/WRITING.md part 5)
# ============================================================================================


def _print_cite_support_estimate(state: CliState, pid: str, est: dict[str, Any]) -> None:
    pairs = int(est.get("pairs") or 0)
    calls = int(est.get("calls") or 0)
    cached = int(est.get("cached") or 0)
    skipped = int(est.get("skipped") or 0)
    cannot_map = est.get("cannot_check") if isinstance(est.get("cannot_check"), dict) else {}
    cannot_total = sum(int(v or 0) for v in cannot_map.values())
    by_basis = est.get("by_basis") if isinstance(est.get("by_basis"), dict) else {}
    state.text(
        msg(
            "cli.paper.cite_support.estimate",
            paper=pid,
            pairs=pairs,
            calls=calls,
            cached=cached,
            cannot_check=cannot_total,
            skipped=skipped,
        )
    )
    ft = int(by_basis.get("fulltext") or 0)
    ab = int(by_basis.get("abstract") or 0)
    if ft or ab:
        state.text(msg("cli.paper.cite_support.estimate_basis", fulltext=ft, abstract=ab), style="dim")
    for reason, count in sorted(cannot_map.items()):
        if int(count or 0) > 0:
            state.text(
                "· "
                + msg(
                    "cli.paper.cite_support.estimate_cannot_check",
                    reason=label(f"papers.cite_support.reason.{reason}", render.s(reason)),
                    count=int(count),
                ),
                style="dim",
            )


def _cite_support_verdict_style(verdict: str, weak_reason: str | None) -> str | None:
    if verdict == "contradicted":
        return "red"
    if verdict == "not_found":
        return "dim" if weak_reason else "yellow"
    if verdict == "partly_supported":
        return "yellow"
    if verdict == "supported":
        return "green"
    return "dim"


def _print_cite_support_report(
    state: CliState,
    pid: str,
    report: dict[str, Any] | None,
    fresh: set[str] | None,
    source_error: dict[str, Any] | None = None,
) -> None:
    if source_error is not None:
        state.text(msg("cli.paper.cite_support.source_unreadable_note"), style="yellow")
        code = str(source_error.get("code") or "")
        details = source_error.get("details") if isinstance(source_error.get("details"), dict) else {}
        err_text = label(f"errors.{code}", str(source_error.get("message") or code), **details) if code else ""
        if err_text:
            state.text(err_text, style="dim")
    if report is None:
        state.text(msg("cli.paper.cite_support.none", paper=pid), style="yellow")
        state.text(msg("cli.paper.cite_support.none_hint", paper=pid), style="dim")
        return
    state.text(msg("cli.paper.cite_support.show.title", paper=pid), style="bold")
    state.text(msg("papers.cite_support.md.notice"), style="dim")
    counts = report.get("counts") if isinstance(report.get("counts"), dict) else {}
    state.text(
        msg(
            "papers.cite_support.md.summary",
            pairs=int(report.get("pairs") or 0),
            contradicted=int(counts.get("contradicted") or 0),
            not_found=int(counts.get("not_found") or 0),
            partly_supported=int(counts.get("partly_supported") or 0),
            cannot_check=int(counts.get("cannot_check") or 0),
            supported=int(counts.get("supported") or 0),
        )
    )
    weak = int(report.get("weak") or 0)
    lowered = int(report.get("lowered") or 0)
    skipped = int(report.get("skipped") or 0)
    if weak or lowered or skipped:
        state.text(msg("papers.cite_support.md.details", weak=weak, lowered=lowered, skipped=skipped), style="dim")
    rows = [i for i in report.get("items") or [] if isinstance(i, dict)]
    if not rows:
        state.text(msg("papers.cite_support.md.empty"), style="dim")
        return
    for item in rows:
        iid = render.s(item.get("id"))
        verdict = render.s(item.get("verdict"))
        weak_reason = item.get("weak_reason") if isinstance(item.get("weak_reason"), str) else None
        basis = item.get("basis") if isinstance(item.get("basis"), str) else None
        where = _where(item)
        basis_text = (
            label(f"papers.cite_support.basis.{basis}", basis) if basis else msg("papers.cite_support.basis.none")
        )
        verdict_text = label(f"papers.cite_support.verdict.{verdict}", verdict)
        stale = bool(item.get("key")) and fresh is not None and iid not in fresh  # no key or unreadable source: cannot compare
        head_key = "cli.paper.cite_support.item_head_stale" if stale else "cli.paper.cite_support.item_head"
        state.text(
            msg(
                head_key,
                id=iid,
                citekey=render.s(item.get("citekey")),
                verdict=verdict_text,
                where=where,
                basis=basis_text,
            ),
            style=_cite_support_verdict_style(verdict, weak_reason),
        )
        state.text(f"  {msg('papers.cite_support.md.sentence')}: {render.s(item.get('sentence'))}")
        raw_quote = item.get("quote")
        quote = raw_quote.strip() if isinstance(raw_quote, str) else ""
        if quote:
            state.text(f"  > {quote}", style="dim")
        raw_explanation = item.get("explanation")
        explanation = raw_explanation.strip() if isinstance(raw_explanation, str) else ""
        if explanation:
            state.text(f"  {msg('papers.cite_support.md.explanation')}: {explanation}")
        if weak_reason:
            state.text(
                f"  {msg('papers.cite_support.md.weak_note')}: "
                f"{label(f'papers.cite_support.weak.{weak_reason}', weak_reason)}",
                style="dim",
            )
        reason = item.get("reason") if isinstance(item.get("reason"), str) else None
        if reason:
            reason_text = label(f"papers.cite_support.reason.{reason}", reason)
            proposed = item.get("proposed_verdict") if isinstance(item.get("proposed_verdict"), str) else None
            if proposed:
                proposed_text = label(f"papers.cite_support.verdict.{proposed}", proposed)
                state.text(
                    f"  {msg('papers.cite_support.md.lowered', reason=reason_text, proposed=proposed_text)}",
                    style="dim",
                )
            else:
                state.text(f"  {msg('papers.cite_support.md.reason')}: {reason_text}", style="dim")


@paper_app.command("cite-support", cls=LocalizedCommand)
@cli_command
def paper_cite_support(
    ctx: typer.Context,
    paper: Annotated[str, typer.Argument()],
    estimate: Annotated[bool, typer.Option("--estimate")] = False,
    show: Annotated[bool, typer.Option("--show")] = False,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    budget: Annotated[float | None, typer.Option("--budget", min=0)] = None,
    model: Annotated[list[str] | None, typer.Option("--model", "-m")] = None,
    follow: Annotated[bool, typer.Option("--follow", "-f")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    """Check whether cited works' stored local texts support the sentences that cite them."""
    from orange_cli.commands.common import is_interactive
    from orange_cli.commands.research import _currency, _follow, _resume_point
    from orange_cli.progress import JobView
    from orange_cli.sdk import OrangeApiError
    from orange_cli.state import CliError

    state = get_state(ctx)
    client = state.client()
    pid = paper_id(paper)
    if estimate and show:
        raise CliError("cli.paper.cite_support.one_mode", "give either --estimate or --show")
    if show:
        data = state.ws_call(client.get_cite_support, pid)
        report = data.get("report") if isinstance(data.get("report"), dict) else None
        raw_fresh = data.get("fresh")
        fresh = {str(i) for i in raw_fresh} if isinstance(raw_fresh, list) else None
        source_error = data.get("source_error") if isinstance(data.get("source_error"), dict) else None
        state.result(data, lambda: _print_cite_support_report(state, pid, report, fresh, source_error))
        return
    data = state.ws_call(client.get_cite_support, pid, refresh=refresh)
    source_error = data.get("source_error") if isinstance(data.get("source_error"), dict) else None
    if source_error is not None:
        raise OrangeApiError(
            str(source_error.get("code") or "papers.source_unreadable"),
            str(source_error.get("message") or ""),
            details=source_error.get("details") if isinstance(source_error.get("details"), dict) else {},
            status=422,
        )
    est = data.get("estimate") if isinstance(data.get("estimate"), dict) else {}
    if estimate:
        state.result(est, lambda: _print_cite_support_estimate(state, pid, est))
        return
    calls = int(est.get("calls") or 0)
    if not state.json_output:
        _print_cite_support_estimate(state, pid, est)
    if calls > 0 and not yes:
        if state.json_output or not is_interactive():
            raise CliError(
                "cli.paper.cite_support.confirm_required",
                "pass --yes to start without prompting",
                details={"calls": calls},
            )
        if not typer.confirm(msg("cli.paper.cite_support.confirm", calls=calls), default=False):
            state.note(msg("cli.paper.cite_support.aborted"))
            raise typer.Exit(1)
    since = _resume_point(state, client) if follow else None
    models = parse_model_options(model)
    job = state.ws_call(
        client.start_cite_support, pid, budget=budget, models=models, refresh=refresh
    )
    if follow:
        if state.json_output:
            state.emit_json_line(job)
        else:
            state.text(
                msg("cli.paper.cite_support.started", id=render.s(job.get("id")), paper=pid), style="green"
            )
        _follow(state, client, JobView.from_job(job, _currency(state)), since)
        return

    def show_started() -> None:
        state.text(
            msg("cli.paper.cite_support.started", id=render.s(job.get("id")), paper=pid), style="green"
        )
        state.text(msg("cli.paper.cite_support.hint", paper=pid), style="dim")

    state.result(job, show_started)
