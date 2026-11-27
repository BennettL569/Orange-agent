"""Explore progress: the live job panel fed by ``job.progress`` / ``job.*`` SSE events
(EXPLORE-PIPELINE.md §2 item 11: ``{round, max_rounds, phase, agents:[{role, activity}],
points_added, points_dropped, spent, budget, open_questions}``).

Agent activities are localized in the interface language from the stable key
(``explore.activity.<key>``): ``activity_key`` when the event carries one, else ``activity`` when it
is a known key. Text that is not a key (older engines put the sentence, already translated in the
agent language, into ``activity``) is shown as given."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from orange_cli.render import bar, cell, fmt_num, job_state_label, money, num, role_label, styled_job_state
from orange_cli.sdk import TERMINAL_JOB_STATES
from orange_cli.state import label, msg

__all__ = ["JobView", "activity_label", "event_job_id", "render_job_line", "render_job_panel"]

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
        )

    @property
    def terminal(self) -> bool:
        return self.state in TERMINAL_JOB_STATES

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


def _phase_label(phase: Any) -> str:
    return label(f"cli.phase.{phase}", str(phase)) if phase else "—"


def activity_label(agent: Mapping[str, Any]) -> str:
    """Localized activity of one ``progress.agents`` entry (see the module docstring)."""
    key = agent.get("activity_key")
    if isinstance(key, str) and key:
        return label(f"explore.activity.{key}", key)
    activity = agent.get("activity")
    if not activity:
        return ""
    text = str(activity)
    return label(f"explore.activity.{text}", text)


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


def render_job_panel(view: JobView) -> RenderableType:
    p = view.progress
    grid = Table.grid(padding=(0, 2))
    grid.add_column(style="bold", no_wrap=True)
    grid.add_column()
    grid.add_row(msg("cli.explore.state"), styled_job_state(view.state))
    rnd = p.get("round")
    if rnd is not None:
        grid.add_row(msg("cli.explore.round"), f"{s_int(rnd)}/{s_int(p.get('max_rounds'))}")
    grid.add_row(msg("cli.explore.phase"), cell(_phase_label(p.get("phase"))))
    agents = [a for a in p.get("agents") or [] if isinstance(a, dict)]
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
    added = p.get("points_added")
    dropped = p.get("points_dropped")
    if added is not None or dropped is not None:
        grid.add_row(
            msg("cli.explore.points"),
            msg("cli.explore.points_value", added=int(num(added) or 0), dropped=int(num(dropped) or 0)),
        )
    grid.add_row(msg("cli.explore.spent"), _spent_text(p, view.currency))
    questions = int(num(p.get("open_questions")) or 0)
    q_text = Text(str(questions), style="bold yellow" if questions else "")
    if questions:
        q_text.append("  " + msg("cli.explore.answer_hint"), style="dim")
    grid.add_row(msg("cli.explore.open_questions"), q_text)
    parts: list[RenderableType] = [grid]
    problem = label(f"errors.{view.reason}", "") if view.reason else ""
    if "{" in problem:  # the message needs details the job record does not carry
        problem = ""
    style = "red" if view.state == "failed" else "yellow"
    if problem:
        parts.append(Text(problem, style=style))
    if view.error and view.error != problem:
        parts.append(Text(view.error, style="dim" if problem else style))
    title = msg("cli.explore.panel_title", kind=label(f"cli.job.kind.{view.kind}", view.kind), id=view.id)
    return Panel(Group(*parts), title=cell(title), title_align="left", expand=False)


def render_job_line(view: JobView) -> str:
    """One-line progress for non-terminal output (logs, pipes)."""
    p = view.progress
    pieces = [view.id, job_state_label(view.state)]
    if p.get("round") is not None:
        pieces.append(
            msg("cli.explore.round_short", round=s_int(p.get("round")), max=s_int(p.get("max_rounds")))
        )
    if p.get("phase"):
        pieces.append(_phase_label(p.get("phase")))
    if p.get("points_added") is not None or p.get("points_dropped") is not None:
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
    if p.get("open_questions"):
        pieces.append(msg("cli.explore.questions_short", count=int(num(p.get("open_questions")) or 0)))
    return " · ".join(pieces)


def s_int(value: Any) -> str:
    v = num(value)
    return fmt_num(v, 0) if v is not None else "?"
