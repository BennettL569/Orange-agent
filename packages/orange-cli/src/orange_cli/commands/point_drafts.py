"""Card drafts of research points (plan §5.2.1): what ``orange point add`` does after adding a draft
(follow the ``draft`` job, show the card, confirm it), and ``orange point confirm`` / ``edit`` / ``import``.

Registered on ``orange point`` in :mod:`orange_cli.main` (the ``add`` command lives in
:mod:`orange_cli.commands.research` and calls :func:`follow_draft`)."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any

import typer
from rich.text import Text

from orange_cli import render
from orange_cli.commands.common import currency_info, is_interactive, normalize_id, parse_selection
from orange_cli.sdk import OrangeApiError, OrangeClient
from orange_cli.state import AppState, CliError, cli_command, get_state, label, localized_error, msg

__all__ = [
    "POLL_SECONDS",
    "WAIT_LIMIT_S",
    "follow_draft",
    "point_confirm",
    "point_edit",
    "point_import",
    "split_papers",
    "wait_for_job",
]

#: How often a draft / import job is polled, and for how long at most.
POLL_SECONDS = 1.0
WAIT_LIMIT_S = 600.0
_sleep: Callable[[float], None] = time.sleep
_RUNNING = frozenset({"pending", "running"})


def split_papers(values: list[str] | None) -> tuple[list[str], list[dict[str, str]]]:
    """``--paper`` values → ``(papers, pdfs)``: an existing ``.pdf`` file is sent by its absolute path,
    anything else (DOI, arXiv id, title) as text. A ``.pdf`` that does not exist is an error."""
    papers: list[str] = []
    pdfs: list[dict[str, str]] = []
    for raw in values or []:
        value = raw.strip()
        if not value:
            continue
        if value.lower().endswith(".pdf"):
            path = Path(value).expanduser()
            if not path.is_file():
                raise CliError(
                    "cli.point.pdf_not_found", f"no such PDF file: {value}", details={"path": value}
                )
            pdfs.append({"path": str(path.resolve())})
            continue
        papers.append(value)
    return papers, pdfs


def wait_for_job(state: AppState, client: OrangeClient, job_id: str) -> dict[str, Any] | None:
    """Poll ``GET …/jobs/{id}`` until the job is no longer pending / running (at most
    :data:`WAIT_LIMIT_S`). Ctrl-C only stops waiting (the job goes on). ``None``: stopped waiting."""
    state.note(msg("cli.point.draft_waiting", id=job_id))
    deadline = time.monotonic() + WAIT_LIMIT_S
    try:
        while True:
            job = state.ws_call(client.get_job, job_id)
            if str(job.get("state")) not in _RUNNING:
                return job
            if time.monotonic() >= deadline:
                state.note(msg("cli.point.draft_wait_timeout", id=job_id))
                return None
            _sleep(POLL_SECONDS)
    except KeyboardInterrupt:
        state.note(msg("cli.point.draft_wait_stopped", id=job_id))
        return None


def _reference_lines(point: dict[str, Any]) -> list[Text]:
    inputs = point.get("user_inputs") if isinstance(point.get("user_inputs"), dict) else {}
    lines: list[Text] = []
    for ref in inputs.get("references") or []:
        if not isinstance(ref, dict):
            continue
        status = str(ref.get("status") or "")
        line = Text("  • ")
        line.append(render.s(ref.get("input")))
        line.append(" — " + label(f"points.reference.status.{status}", status))
        work = ref.get("work") if isinstance(ref.get("work"), dict) else None
        if work:
            line.append(f": {render.s(work.get('key'))} {render.s(work.get('title'))}", style="cyan")
        if ref.get("hidden_text_removed"):
            line.append(" (" + msg("points.view.reference_hidden_text") + ")", style="yellow")
        lines.append(line)
    return lines


def _open_questions(state: AppState, client: OrangeClient, pid: str) -> list[dict[str, Any]]:
    try:
        rows = state.ws_call(client.list_questions, "open")
    except OrangeApiError:
        return []
    return [q for q in rows if isinstance(q, dict) and q.get("point_id") == pid]


def show_draft(state: AppState, point: dict[str, Any], questions: list[dict[str, Any]]) -> None:
    """The drafted card, the references Orange resolved, its open questions and drafting errors."""
    state.print(render.point_detail(point, currency_info(state)))
    refs = _reference_lines(point)
    if refs:
        state.text(msg("cli.point.draft_references"), style="bold")
        for line in refs:
            state.print(line)
    draft = point.get("draft") if isinstance(point.get("draft"), dict) else {}
    if draft.get("error"):
        state.text(label(f"points.draft.error.{draft['error']}", str(draft["error"])), style="red")
    for q in questions:
        state.text(
            msg("cli.point.draft_question", id=render.s(q.get("id")), text=render.s(q.get("text"))),
            style="yellow",
        )
    if questions:
        state.text(msg("cli.point.draft_answer_hint"), style="dim")


def _confirm(state: AppState, client: OrangeClient, point: dict[str, Any]) -> dict[str, Any]:
    pid = str(point.get("id"))
    after = state.ws_call(client.confirm_point, pid, int(point.get("revision") or 0))
    state.text(
        msg("cli.point.confirmed", id=pid, status=render.status_label(after.get("status"))), style="green"
    )
    return after


def follow_draft(
    state: AppState, client: OrangeClient, point: dict[str, Any], *, yes: bool, wait: bool
) -> None:
    """After ``orange point add`` created a draft: follow its ``draft`` job, show the card and confirm it
    (``--yes``, or a prompt on a terminal); ``--json`` emits the final point."""
    pid = str(point.get("id"))
    job_id = point.get("draft_job")
    state.text(msg("cli.point.added", id=pid, status=render.status_label(point.get("status"))), style="green")
    if not job_id:
        state.text(msg("cli.point.draft_no_job", id=pid), style="yellow")
        state.result(point)
        return
    if not wait:
        state.text(msg("cli.point.draft_started", id=str(job_id), pid=pid), style="dim")
        state.result(point)
        return
    wait_for_job(state, client, str(job_id))
    point = state.ws_call(client.get_point, pid)
    questions = _open_questions(state, client, pid)
    show_draft(state, point, questions)
    draft = point.get("draft") if isinstance(point.get("draft"), dict) else {}
    ready = point.get("status") == "draft" and bool(draft.get("completed")) and not questions
    if ready and (
        yes
        or (
            is_interactive()
            and not state.json_output
            and typer.confirm(msg("cli.point.confirm_prompt", id=pid), default=True)
        )
    ):
        point = _confirm(state, client, point)
    elif point.get("status") == "draft":
        state.text(msg("cli.point.confirm_hint", id=pid), style="dim")
    state.result(point)


def _ids(values: list[str]) -> list[str]:
    return list(dict.fromkeys(normalize_id(p, "P") for value in values for p in parse_selection(value)))


@cli_command
def point_confirm(ctx: typer.Context, pids: Annotated[list[str], typer.Argument()]) -> None:
    """Confirm card drafts (``draft`` → ``unverified``; with ``verify_mode = "auto"`` they are queued)."""
    state = get_state(ctx)
    client = state.client()
    results: list[dict[str, Any]] = []
    for pid in _ids(pids):
        try:
            point = state.ws_call(client.get_point, pid)
            after = state.ws_call(
                client.confirm_point, str(point.get("id") or pid), int(point.get("revision") or 0)
            )
            results.append({"id": after.get("id") or pid, "status": after.get("status"), "ok": True})
        except OrangeApiError as exc:
            results.append({"id": pid, "ok": False, "error": exc.to_dict()})

    def show() -> None:
        for row in results:
            if row["ok"]:
                status = render.status_label(row.get("status"))
                state.text(msg("cli.point.confirmed", id=render.s(row["id"]), status=status), style="green")
            else:
                err = row["error"]
                reason = (err.get("details") or {}).get("reason")
                text = localized_error(err["code"], err["message"], err.get("details") or {})
                if err["code"] == "point.invalid_transition" and reason:
                    text = label(f"points.transition_error.{reason}", text)
                state.text(msg("cli.point.confirm_failed", id=render.s(row["id"]), reason=text), style="red")

    state.result({"items": results}, show)
    if any(not row["ok"] for row in results):
        raise typer.Exit(1)


@cli_command
def point_edit(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    title: Annotated[str | None, typer.Option("--title")] = None,
    problem: Annotated[str | None, typer.Option("--problem")] = None,
    hypothesis: Annotated[str | None, typer.Option("--hypothesis")] = None,
    motivation: Annotated[str | None, typer.Option("--motivation")] = None,
    method: Annotated[str | None, typer.Option("--method")] = None,
    claimed_delta: Annotated[str | None, typer.Option("--claimed-delta")] = None,
    dataset: Annotated[list[str] | None, typer.Option("--dataset")] = None,
    risk: Annotated[list[str] | None, typer.Option("--risk")] = None,
    compute: Annotated[str | None, typer.Option("--compute")] = None,
) -> None:
    """Edit card fields (``PATCH …/points/{id}`` with the current revision). ``--dataset`` / ``--risk``
    replace the lists; a change made meanwhile (409) asks to run the command again."""
    state = get_state(ctx)
    client = state.client()
    point = state.ws_call(client.get_point, normalize_id(pid, "P"))
    real_id = str(point.get("id") or pid)
    fields: dict[str, Any] = {
        name: value
        for name, value in (
            ("title", title),
            ("problem", problem),
            ("hypothesis", hypothesis),
            ("motivation", motivation),
            ("method", method),
            ("claimed_delta", claimed_delta),
        )
        if value is not None
    }
    resources = dict(point.get("resources") or {})
    if dataset is not None:
        resources["datasets"] = [d.strip() for d in dataset if d.strip()]
    if compute is not None:
        resources["compute"] = compute
    if dataset is not None or compute is not None:
        fields["resources"] = resources
    if risk is not None:
        fields["risks"] = [r.strip() for r in risk if r.strip()]
    if not fields:
        raise CliError("cli.point.edit_nothing", "give at least one field to change", exit_code=2)
    try:
        after = state.ws_call(client.edit_point, real_id, int(point.get("revision") or 0), fields)
    except OrangeApiError as exc:
        if exc.is_conflict:
            raise CliError("cli.point.edit_conflict", exc.message, details={"id": real_id}) from exc
        raise

    def show() -> None:
        state.text(msg("cli.point.edited", id=real_id, fields=", ".join(sorted(fields))), style="green")

    state.result(after, show)


@cli_command
def point_import(
    ctx: typer.Context,
    source: Annotated[str, typer.Argument()],
    venue: Annotated[str | None, typer.Option("--venue")] = None,
    max_points: Annotated[int | None, typer.Option("--max", min=1, max=30)] = None,
    no_wait: Annotated[bool, typer.Option("--no-wait")] = False,
) -> None:
    """Import research ideas from notes (``.md`` / ``.txt``, ``-`` = stdin) or a PDF as card drafts."""
    state = get_state(ctx)
    client = state.client()
    if source == "-":
        text = sys.stdin.read()
        if not text.strip():
            raise CliError("cli.point.import_empty", "nothing on stdin", exit_code=2)
        job = state.ws_call(
            client.import_points, text=text, name="stdin.md", venue=venue, max_points=max_points
        )
    else:
        path = Path(source).expanduser()
        if not path.is_file():
            raise CliError("cli.point.import_missing", f"no such file: {source}", details={"path": source})
        job = state.ws_call(
            client.import_points, path=str(path.resolve()), venue=venue, max_points=max_points
        )
    job_id = str(job.get("id"))
    if no_wait:
        state.result(job, lambda: state.text(msg("cli.point.import_started", id=job_id), style="green"))
        return
    done = wait_for_job(state, client, job_id) or job
    progress = done.get("progress") if isinstance(done.get("progress"), dict) else {}
    created = [str(p) for p in progress.get("created") or []]
    duplicates = [d for d in progress.get("duplicates") or [] if isinstance(d, dict)]
    outcomes = progress.get("outcomes") if isinstance(progress.get("outcomes"), dict) else {}
    points = [state.ws_call(client.get_point, pid) for pid in created]

    def show() -> None:
        state_label = label(f"cli.job.state.{done.get('state')}", str(done.get("state")))
        state.text(
            msg("cli.point.import_done", id=job_id, state=state_label, count=len(created)), style="green"
        )
        for p in points:
            line = Text(f"  {render.s(p.get('id'))}  ", style="bold")
            line.append(render.s(p.get("title")))
            if outcomes.get(p.get("id")) == "needs_input":
                line.append("  " + msg("cli.point.import_needs_input"), style="yellow")
            state.print(line)
        for d in duplicates:
            state.text(
                msg(
                    "cli.point.import_duplicate",
                    title=render.s(d.get("title")),
                    of=render.s(d.get("duplicate_of")),
                ),
                style="dim",
            )
        if progress.get("truncated"):
            state.text(msg("cli.point.import_truncated"), style="yellow")
        if done.get("state") == "failed":
            reason = str(done.get("reason") or "")
            state.text(localized_error(reason, str(done.get("error") or reason), {}), style="red")
        if created:
            state.text(msg("cli.point.confirm_hint", id=",".join(created)), style="dim")

    state.result({"job": done, "created": points, "duplicates": duplicates}, show)
