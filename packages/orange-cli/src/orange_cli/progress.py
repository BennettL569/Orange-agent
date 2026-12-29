"""Explore progress: the live job panel fed by ``job.progress`` / ``job.*`` SSE events
(EXPLORE-PIPELINE.md §2 item 11: ``{round, max_rounds, phase, agents:[{role, activity,
activity_key, args}], points_added, points_dropped, spent, budget, open_questions}``).

``phase`` is a stable key shown as ``explore.phase.<phase>``. Agent activities are localized in the
interface language from the stable ``activity_key`` (``explore.activity.<key>`` with ``args``); the
free-text ``activity`` (already translated in the agent language) is the fallback, also when the
catalog has no message for the key.

An ``orphaned`` job (its workspace was unreachable when the server recovered it) is not finished: it
waits for ``orange explore resume`` / ``orange explore cancel`` (:attr:`JobView.needs_decision`)."""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from orange_cli.render import bar, cell, fmt_num, job_state_label, money, num, role_label, styled_job_state
from orange_cli.sdk import TERMINAL_JOB_STATES
from orange_cli.state import label, msg

__all__ = [
    "RECEIPT_POLL_S",
    "WAIT_FOR_RECEIPT_S",
    "JobView",
    "activity_label",
    "event_job_id",
    "phase_label",
    "reason_text",
    "render_job_line",
    "render_job_panel",
    "wait_for_receipt",
]

WAIT_FOR_RECEIPT_S = 3.0
RECEIPT_POLL_S = 0.15

#: Job lifecycle events → state (``job.state_changed`` carries ``data.state`` instead).
STATE_BY_EVENT = {
    "job.created": "pending",
    "job.started": "running",
    "job.resumed": "running",
    "job.paused": "paused",
    "job.waiting_input": "waiting_input",
    "job.completed": "completed",
    "job.failed": "failed",
    "job.cancelled": "cancelled",
    "job.orphaned": "orphaned",
}


def event_job_id(event: Mapping[str, Any]) -> str | None:
    data = event.get("data") if isinstance(event.get("data"), dict) else {}
    jid = data.get("job_id") if isinstance(data, dict) else None
    if isinstance(jid, str) and jid:
        return jid
    subject = event.get("subject")
    return subject if isinstance(subject, str) else None


@dataclass
class JobView:
    """Client-side projection of one job for display."""

    id: str
    kind: str = "explore"
    state: str = "pending"
    progress: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    currency: str | None = None
    last_seq: int | None = None
    reason: str | None = None
    """Stable code of a failure / pause (e.g. ``models.role_unset``), localized when known."""
    params: dict[str, Any] = field(default_factory=dict)
    """The job's parameters (``point_ids`` of a verify job)."""
    delegation: dict[str, Any] = field(default_factory=dict)
    """Who delegated the job (``{via, conversation_id?, question_id?, parent_job_id?}``)."""
    receipt: dict[str, Any] | None = None
    """The verification receipt once the job ended (``{criteria, passed, status}``)."""
    queued: bool = False
    """Waiting for a free slot of ``[jobs] max_running``."""

    @classmethod
    def from_job(cls, job: Mapping[str, Any], currency: str | None = None) -> JobView:
        progress = job.get("progress") if isinstance(job.get("progress"), dict) else {}
        return cls(
            id=str(job.get("id") or "?"),
            kind=str(job.get("kind") or "explore"),
            state=str(job.get("state") or "pending"),
            progress=dict(progress),
            error=job.get("error") if isinstance(job.get("error"), str) else None,
            currency=currency
            or (progress.get("currency") if isinstance(progress.get("currency"), str) else None),
            reason=job.get("reason") if isinstance(job.get("reason"), str) else None,
            params=dict(job["params"]) if isinstance(job.get("params"), dict) else {},
            delegation=dict(job["delegation"]) if isinstance(job.get("delegation"), dict) else {},
            receipt=dict(job["receipt"]) if isinstance(job.get("receipt"), dict) else None,
            queued=job.get("queued") is True,
        )

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_JOB_STATES

    @property
    def needs_decision(self) -> bool:
        """Orphaned: nothing happens until the user resumes or cancels the job."""
        return self.state == "orphaned"

    @property
    def paused(self) -> bool:
        """Paused (by the user or because the budget ran out): nothing runs until ``explore resume``."""
        return self.state == "paused"

    @property
    def settled(self) -> bool:
        """Following the job's events makes no sense any more (finished, paused, or waiting for a
        decision)."""
        return self.terminal or self.needs_decision or self.paused

    def apply(self, event: Mapping[str, Any]) -> bool:
        """Fold one domain event; returns True when the view changed."""
        etype = str(event.get("type") or "")
        if not etype.startswith("job.") or event_job_id(event) != self.id:
            return False
        seq = event.get("seq")
        if isinstance(seq, int):
            self.last_seq = seq
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        assert isinstance(data, dict)
        changed = False
        if etype == "job.progress":
            progress = data.get("progress") if isinstance(data.get("progress"), dict) else data
            update = {k: v for k, v in progress.items() if k not in ("state", "job_id")}
            if update:
                self.progress.update(update)
                changed = True
                if not self.currency and isinstance(update.get("currency"), str):
                    self.currency = update["currency"]
            if isinstance(data.get("state"), str) and data["state"] != self.state:
                self.state = data["state"]
                changed = True
        elif etype == "job.state_changed":
            new = data.get("state") or data.get("to")
            if isinstance(new, str) and new != self.state:
                self.state = new
                changed = True
        elif etype in STATE_BY_EVENT:
            new = STATE_BY_EVENT[etype]
            if new != self.state:
                self.state = new
                changed = True
        if etype in ("job.failed", "job.paused", "job.state_changed"):
            if isinstance(data.get("error"), str):
                self.error = data["error"]
                changed = True
            if isinstance(data.get("reason"), str):
                self.reason = data["reason"]
                changed = True
        return changed


def _scalar_args(value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {}
    return {
        str(k): v
        for k, v in value.items()
        if isinstance(v, (str, int, float)) and not isinstance(v, bool) and k != "locale"
    }


def _message(key: str, args: Mapping[str, Any]) -> str | None:
    """``key`` translated with ``args``; ``None`` when the catalog has no such message or the
    message needs an argument that was not sent."""
    try:
        text = label(key, "", **args)
    except Exception:  # malformed args for the message (e.g. a plural with a text value)
        return None
    if not text or "{" in text:
        return None
    return text


def phase_label(phase: Any) -> str:
    """``progress.phase`` (stable key) → ``explore.phase.<phase>`` (older catalogs: ``cli.phase.*``)."""
    if not phase:
        return "—"
    text = str(phase)
    return label(f"explore.phase.{text}", label(f"cli.phase.{text}", text))


def activity_label(agent: Mapping[str, Any]) -> str:
    """Localized activity of one ``progress.agents`` entry (see the module docstring)."""
    args = _scalar_args(agent.get("args"))
    key = agent.get("activity_key")
    activity = agent.get("activity")
    fallback = str(activity) if isinstance(activity, (str, int, float)) and str(activity) else ""
    if isinstance(key, str) and key:
        return _message(f"explore.activity.{key}", args) or fallback or key
    if not fallback:
        return ""
    # older engines: ``activity`` may itself be a stable key
    return _message(f"explore.activity.{fallback}", args) or fallback


def _spent_text(progress: Mapping[str, Any], currency: str | None) -> Text:
    spent = num(progress.get("spent"))
    budget = num(progress.get("budget"))
    if spent is None:
        return Text("—", style="dim")
    if budget:
        out = Text(
            msg("cli.explore.spent_of", spent=money(spent, currency), budget=money(budget, currency)) + "  "
        )
        out.append_text(bar(spent, maximum=budget, width=20))
        out.append(f" {msg('common.percent', value=min(spent / budget, 9.99))}")
        return out
    return Text(money(spent, currency))


def _rounds_shown(view: JobView) -> bool:
    """Rounds and point counts only mean something for explorations (scan / verify jobs report
    ``round 0/1``)."""
    return view.kind == "explore"


def render_job_panel(view: JobView) -> RenderableType:
    p = view.progress
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold", no_wrap=True)
    grid.add_column()
    state_cell = styled_job_state(view.state)
    if view.queued and not view.terminal:
        state_cell = Text.assemble(state_cell, ("  " + msg("jobs.queued_short"), "yellow"))
    grid.add_row(msg("cli.explore.state"), state_cell)
    started = started_by_text(view.delegation)
    if started:
        grid.add_row(msg("cli.explore.started_by"), cell(started))
    rnd = p.get("round")
    if rnd is not None and _rounds_shown(view):
        grid.add_row(msg("cli.explore.round"), f"{s_int(rnd)}/{s_int(p.get('max_rounds'))}")
    # a finished job has no current phase, a stopped one no busy agents (the last progress event
    # may be older); the phase a job failed in is worth showing
    if not view.terminal or view.state == "failed":
        grid.add_row(msg("cli.explore.phase"), cell(phase_label(p.get("phase"))))
    agents = [a for a in p.get("agents") or [] if isinstance(a, dict)] if not view.settled else []
    if agents:
        lines = Text()
        for i, agent in enumerate(agents):
            if i:
                lines.append("\n")
            lines.append(role_label(agent.get("role")), style="cyan")
            activity = activity_label(agent)
            if activity:
                lines.append(" — " + activity)
        grid.add_row(msg("cli.explore.agents"), lines)
    if view.kind == "write":
        paper = p.get("paper_id") or view.params.get("paper_id")
        if paper:
            grid.add_row(msg("cli.paper.write.paper"), cell(str(paper)))
        if p.get("sections_total") is not None:
            grid.add_row(
                msg("cli.paper.write.sections"),
                msg("cli.paper.write.sections_value", done=int(num(p.get("sections_done")) or 0),
                    total=int(num(p.get("sections_total")) or 0)),
            )  # fmt: skip
    if view.kind == "review":
        paper = p.get("paper_id") or view.params.get("paper_id")
        if paper:
            grid.add_row(msg("cli.paper.write.paper"), cell(str(paper)))
        if p.get("review_round") is not None:
            grid.add_row(
                msg("cli.paper.review.last_round"),
                msg("cli.paper.review.round_value", round=int(num(p.get("review_round")) or 0),
                    blockers=int(num(p.get("open_blockers")) or 0)),
            )  # fmt: skip
    if view.kind == "cite_support":
        paper = p.get("paper_id") or view.params.get("paper_id")
        if paper:
            grid.add_row(msg("cli.paper.write.paper"), cell(str(paper)))
        if p.get("pairs_total") is not None:
            grid.add_row(
                msg("cli.paper.cite_support.pairs"),
                msg(
                    "cli.paper.cite_support.pairs_value",
                    done=int(num(p.get("pairs_done")) or 0),
                    total=int(num(p.get("pairs_total")) or 0),
                ),
            )
    added = p.get("points_added")
    dropped = p.get("points_dropped")
    if (added is not None or dropped is not None) and _rounds_shown(view):
        grid.add_row(
            msg("cli.explore.points"),
            msg("cli.explore.points_value", added=int(num(added) or 0), dropped=int(num(dropped) or 0)),
        )
    grid.add_row(msg("cli.explore.spent"), _spent_text(p, view.currency))
    if not view.terminal:
        # a finished job's count is the one it ended with (answered since, maybe): "orange inbox"
        # is the live view
        questions = int(num(p.get("open_questions")) or 0)
        q_text = Text(str(questions), style="bold yellow" if questions else "")
        if questions:
            q_text.append("  " + msg("cli.explore.answer_hint"), style="dim")
        grid.add_row(msg("cli.explore.open_questions"), q_text)
    if view.receipt is not None:
        grid.add_row(msg("jobs.receipt.title"), receipt_text(view.receipt))
    elif view.terminal:
        grid.add_row(msg("jobs.receipt.title"), Text(msg("jobs.receipt.missing"), style="dim"))
    parts: list[RenderableType] = [grid]
    problem = reason_text(view)
    style = "red" if view.state == "failed" else "yellow"
    if problem:
        parts.append(Text(problem, style=style))
    if view.error and view.error != problem:
        parts.append(Text(view.error, style="dim" if problem else style))
    title = msg("cli.explore.panel_title", kind=label(f"cli.job.kind.{view.kind}", view.kind), id=view.id)
    return Panel(Group(*parts), title=cell(title), title_align="left", expand=False)


def started_by_text(delegation: Mapping[str, Any]) -> str:
    """``started by you`` / ``by the chat agent`` / … (delegation ledger); empty for older jobs."""
    via = delegation.get("via")
    if not isinstance(via, str) or not via:
        return ""
    return label(f"jobs.via.{via}", via, question=str(delegation.get("question_id") or "?"))


def receipt_text(receipt: Mapping[str, Any]) -> Text:
    """The receipt's verdict, with one line per unmet criterion (``jobs.criterion.<id>``)
    and, for a passed receipt, one dim line per not_applicable criterion that has a reason."""
    if receipt.get("status") == "error":
        return Text(msg("jobs.receipt.error"), style="yellow")
    if receipt.get("passed"):
        out = Text(msg("jobs.receipt.passed"), style="green")
        for c in receipt.get("criteria") or []:
            if not isinstance(c, Mapping):
                continue
            status = str(c.get("status") or "")
            evidence = c.get("evidence") if isinstance(c.get("evidence"), Mapping) else {}
            reason = str(evidence.get("reason") or "")
            if status == "not_applicable" and reason:
                reason_label = label(f"jobs.receipt.reason.{reason}", reason)
                criterion_label = label(f"jobs.criterion.{c.get('id')}", str(c.get("id")))
                out.append("\n• " + criterion_label + " — " + reason_label, style="dim")
        return out
    out = Text(msg("jobs.receipt.failed"), style="red")
    for c in receipt.get("criteria") or []:
        if not isinstance(c, Mapping):
            continue
        status = str(c.get("status") or "")
        if status in ("failed", "error"):
            out.append("\n• " + label(f"jobs.criterion.{c.get('id')}", str(c.get("id"))))
            out.append(" — " + label(f"jobs.receipt.status.{status}", status), style="dim")
    return out


def reason_text(view: JobView) -> str:
    """Localized reason of a failure / pause: ``errors.<reason>`` (codes such as
    ``models.role_unset``), else ``jobs.reason.<reason>`` (when the error message needs details the
    job record does not carry), else a stop reason (``explore.stop_reason.<reason>``: ``budget``,
    ``user`` …) for a paused job; ``""`` when unknown."""
    if not view.reason:
        return ""
    problem = label(f"errors.{view.reason}", "")
    if "{" in problem:  # the message needs details the job record does not carry
        problem = ""
    if not problem:
        fallback = label(f"jobs.reason.{view.reason}", "")
        if fallback and "{" not in fallback:
            problem = fallback
    if not problem and view.state in ("paused", "completed", "cancelled"):
        stop = label(f"explore.stop_reason.{view.reason}", "")
        if stop and "{" not in stop:
            problem = msg("cli.explore.paused_because", reason=stop) if view.state == "paused" else ""
    return problem


def render_job_line(view: JobView) -> str:
    """One-line progress for non-terminal output (logs, pipes)."""
    p = view.progress
    pieces = [view.id, job_state_label(view.state)]
    if view.queued and not view.terminal:
        pieces.append(msg("jobs.queued_short"))
    if p.get("round") is not None and _rounds_shown(view):
        pieces.append(
            msg("cli.explore.round_short", round=s_int(p.get("round")), max=s_int(p.get("max_rounds")))
        )
    if p.get("phase") and (not view.terminal or view.state == "failed"):
        pieces.append(phase_label(p.get("phase")))
    if view.kind == "write" and p.get("sections_total") is not None:
        pieces.append(
            msg("cli.paper.write.sections_value", done=int(num(p.get("sections_done")) or 0),
                total=int(num(p.get("sections_total")) or 0))
        )  # fmt: skip
    if view.kind == "cite_support" and p.get("pairs_total") is not None:
        pieces.append(
            msg(
                "cli.paper.cite_support.pairs_value",
                done=int(num(p.get("pairs_done")) or 0),
                total=int(num(p.get("pairs_total")) or 0),
            )
        )
    if (p.get("points_added") is not None or p.get("points_dropped") is not None) and _rounds_shown(view):
        pieces.append(
            msg(
                "cli.explore.points_value",
                added=int(num(p.get("points_added")) or 0),
                dropped=int(num(p.get("points_dropped")) or 0),
            )
        )
    if p.get("spent") is not None:
        spent = money(p.get("spent"), view.currency)
        budget = p.get("budget")
        pieces.append(
            msg("cli.explore.spent_of", spent=spent, budget=money(budget, view.currency)) if budget else spent
        )
    if p.get("open_questions") and not view.terminal:
        pieces.append(msg("cli.explore.questions_short", count=int(num(p.get("open_questions")) or 0)))
    return " · ".join(pieces)


def wait_for_receipt(
    client: Any,
    ws_id: str,
    view: JobView,
    *,
    timeout_s: float = WAIT_FOR_RECEIPT_S,
    interval_s: float = RECEIPT_POLL_S,
    sleep: Callable[[float], None] = time.sleep,
    monotonic: Callable[[], float] = time.monotonic,
) -> bool:
    """After following a job to a terminal state, wait briefly for the server to finish writing its
    receipt before rendering the final panel. Returns True if a receipt was loaded onto ``view``."""
    if not view.terminal or view.receipt is not None:
        return view.receipt is not None
    get_job = getattr(client, "get_job", None)
    if not callable(get_job):
        return False
    deadline = monotonic() + max(0.0, timeout_s)
    while True:
        try:
            job = get_job(ws_id, view.id)
        except Exception:
            return False
        if isinstance(job, Mapping) and isinstance(job.get("receipt"), Mapping):
            view.receipt = dict(job["receipt"])
            return True
        remaining = deadline - monotonic()
        if remaining <= 0:
            return False
        sleep(min(interval_s, remaining))


def s_int(value: Any) -> str:
    v = num(value)
    return fmt_num(v, 0) if v is not None else "?"
