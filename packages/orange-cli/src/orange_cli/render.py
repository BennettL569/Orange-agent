"""Rich renderables for API payloads. Everything user-facing is localized through
:func:`orange_core.i18n.t` (namespace ``cli`` plus the domain namespaces for status, dimension,
verdict and role labels). Renderers are tolerant: missing or unknown fields never crash a command.

Strings from the server, papers or LLM output are never given to Rich as ``str`` (Rich would parse
``[bold]`` / ``[link=…]`` markup in them, crash on ``[/x]`` or forge hyperlinks): table cells and
titles go through :func:`cell` (a plain :class:`~rich.text.Text`)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from orange_core.points.model import REVERIFIABLE, dispute_key, review_note
from orange_core.venues.record_text import own_profile_line
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from orange_cli.state import _escape_controls, label, msg

__all__ = [
    "DIMENSIONS",
    "RIGOR_ITEMS",
    "bar",
    "cell",
    "conclusion_line",
    "evidence_block",
    "evidence_line",
    "money",
    "option_text",
    "point_detail",
    "point_status",
    "point_table",
    "questions_view",
    "role_label",
    "status_label",
]

DIMENSIONS = ("N", "S", "F", "V", "C", "E")
RIGOR_ITEMS = (
    "preregistered_metric",
    "fair_baseline",
    "no_leakage",
    "sealed_evaluator",
    "no_post_hoc_metric_swap",
)

STATUS_STYLE = {
    "draft": "italic",
    "candidate": "dim",
    "unverified": "white",
    "queued": "cyan",
    "verifying": "bold cyan",
    "verified": "bold green",
    "inconclusive": "yellow",
    "below_bar": "yellow",
    "rejected": "red",
    "selected": "bold magenta",
    "in_progress": "magenta",
    "completed": "green",
    "archived": "dim",
}
VERDICT_STYLE = {"meets": "bold green", "borderline": "yellow", "below": "red", "out_of_scope": "dim"}
CONCLUSION_STYLE = {
    "recommend": "bold green",
    "doable_with_gaps": "yellow",
    "not_recommended": "red",
    "not_assessed": "dim",
}
JOB_STATE_STYLE = {
    "pending": "cyan",
    "running": "bold cyan",
    "waiting_input": "bold yellow",
    "paused": "yellow",
    "completed": "bold green",
    "failed": "bold red",
    "cancelled": "dim",
    "orphaned": "red",
}


# ============================================================================================
# small helpers
# ============================================================================================


def s(value: Any) -> str:
    """Display string of a scalar (``—`` for empty)."""
    if value is None or value == "" or value == []:
        return "—"
    return str(value)


def cell(value: Any, style: str = "") -> Text:
    """A table cell / title that is shown verbatim (no Rich markup), ``—`` when empty."""
    if isinstance(value, Text):
        return value
    return Text(s(value), style=style)


def num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def fmt_num(value: Any, digits: int = 1) -> str:
    v = num(value)
    if v is None:
        return "—"
    text = f"{v:.{digits}f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def money(amount: Any, currency: str | None) -> str:
    v = num(amount)
    if v is None:
        return "—"
    cur = (currency or "USD").upper()
    if cur == "CNY":
        return msg("common.money.cny", amount=round(v, 2))
    if cur == "USD":
        return msg("common.money.usd", amount=round(v, 2))
    return f"{round(v, 2)} {cur}"


def usd_in(currency_info: Mapping[str, Any] | None, usd: Any) -> str:
    """Format a USD amount in the project currency (``{currency, usd_to_cny}``)."""
    v = num(usd)
    if v is None:
        return "—"
    info = currency_info or {}
    if str(info.get("currency") or "").upper() == "CNY":
        rate = num(info.get("usd_to_cny")) or 7.2
        return money(v * rate, "CNY")
    return money(v, "USD")


def status_label(status: Any) -> str:
    return label(f"points.status.{status}", s(status))


def point_status(point: Mapping[str, Any], *, short: bool = False) -> str:
    """Status in words; ``short`` is for lists, which show the number of open items as a flag."""
    if point.get("status") == "verified" and point.get("evidence_type") == "reasoning":
        if point.get("check_outdated"):
            return msg("points.status_label.verified_revision_unchecked")
        if isinstance(point.get("reasoning_check"), Mapping) or num(point.get("open_fixes")) is not None:
            if short:
                return msg("cli.point.status_checked")
            return msg("points.status_label.verified_reasoning_checked", n=_open_fixes(point))
    return status_label(point.get("status"))


def _open_fixes(point: Mapping[str, Any]) -> int:
    count = point.get("open_fixes")
    if isinstance(count, int) and not isinstance(count, bool):
        return count
    defects = _items(_dict(point.get("reasoning_check")).get("defects"))
    return sum(1 for d in defects if isinstance(d, Mapping) and d.get("state") == "todo" and not d.get("done"))


def styled_status(status: Any) -> Text:
    return Text(status_label(status), style=STATUS_STYLE.get(str(status), ""))


def origin_label(origin: Any) -> str:
    return label(f"points.origin.{origin}", s(origin))


def conclusion_label(value: Any) -> str:
    return label(f"points.conclusion.{value}", s(value))


def verdict_label(level: Any) -> str:
    return label(f"points.verdict.{level}", s(level))


def confidence_label(value: Any) -> str:
    return label(f"venues.confidence.{value}", s(value))


def dimension_label(dim: str) -> str:
    return label(f"points.dimension.{dim}", dim)


def job_state_label(state: Any) -> str:
    return label(f"cli.job.state.{state}", s(state))


def styled_job_state(state: Any) -> Text:
    return Text(job_state_label(state), style=JOB_STATE_STYLE.get(str(state), ""))


def role_label(role: Any) -> str:
    """``explorer.gap`` → "Explorer (literature gaps)"; unknown roles are shown as given."""
    text = s(role)
    base, _, sub = text.partition(".")
    name = label(f"models.role.{base}.name", label(f"cli.role_name.{base}", base))
    if sub:
        return msg("cli.role.with_perspective", role=name, perspective=label(f"cli.perspective.{sub}", sub))
    return name


def bar(value: Any, maximum: float = 5.0, width: int = 10) -> Text:
    """``███████░░░`` for ``value`` in ``0..maximum`` (empty track when unknown)."""
    v = num(value)
    if v is None:
        return Text("░" * width, style="dim")
    filled = max(0, min(width, round(v / maximum * width))) if maximum else 0
    style = "green" if v >= maximum * 0.6 else ("yellow" if v >= maximum * 0.4 else "red")
    out = Text("█" * filled, style=style)
    out.append("░" * (width - filled), style="dim")
    return out


def check_mark(value: Any) -> Text:
    if value is True:
        return Text("✓", style="green")
    if value is False:
        return Text("✗", style="red")
    return Text("·", style="dim")


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _printable(value: Any) -> Any:
    """``value`` with the terminal control characters of every text in it shown as escapes."""
    if isinstance(value, str):
        return _escape_controls(value)
    if isinstance(value, Mapping):
        return {key: _printable(item) for key, item in value.items()}
    return [_printable(item) for item in value] if isinstance(value, list) else value


def kv_table(rows: Iterable[tuple[str, Any]]) -> Table:
    """Label / value grid. Values fold instead of being cut with "…": Rich's word wrapping of mixed
    CJK / Latin text can leave a word that does not fit, and ellipsis overflow then drops characters."""
    table = Table.grid(padding=(0, 2))
    table.add_column(style="bold", no_wrap=True)
    table.add_column(overflow="fold")
    for key, value in rows:
        table.add_row(cell(key), value if isinstance(value, (Text, Table)) else Text(s(value)))
    return table


# ============================================================================================
# points
# ============================================================================================


def _flags_text(row: Mapping[str, Any]) -> Text:
    flags = _dict(row.get("flags")) or row
    out = Text()
    if row.get("pinned"):
        out.append("★", style="yellow")
    if flags.get("needs_input") or _items(flags.get("open_blocking_questions")):
        out.append("?", style="bold yellow")
    if flags.get("paused"):
        out.append("‖", style="yellow")
    if flags.get("failed"):
        out.append("!", style="red")
    if flags.get("stale"):
        out.append("~", style="cyan")
    if row.get("needs_human_review"):
        out.append("±", style="magenta")
    return out


def _conclusion_value(row: Mapping[str, Any]) -> Any:
    value = row.get("conclusion")
    return value.get("value") if isinstance(value, dict) else value


def point_table(rows: list[dict[str, Any]], currency_info: Mapping[str, Any] | None = None) -> Table:
    """List columns of plan §5.3.1: ID, title, origin, status, conclusion, primary-target score,
    highest target reached, cost — plus flags."""
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.col.id"), no_wrap=True)
    table.add_column(msg("cli.col.title"), overflow="fold", ratio=3)
    table.add_column(msg("cli.col.origin"), no_wrap=True)
    table.add_column(msg("cli.col.status"), no_wrap=True)
    table.add_column(msg("cli.col.conclusion"))
    table.add_column(msg("cli.col.score"), justify="right", no_wrap=True)
    table.add_column(msg("cli.col.best_target"), no_wrap=True)
    table.add_column(msg("cli.col.cost"), justify="right", no_wrap=True)
    table.add_column(msg("cli.col.flags"), no_wrap=True)
    for row in map(_printable, rows):
        conclusion = _conclusion_value(row)
        score = row.get("primary_score", row.get("composite"))
        best_target = row.get("best_target")
        best_level = row.get("best_level")
        best = Text("—", style="dim")
        if best_target:
            best = Text(f"{best_target} ", style="")
            best.append(
                verdict_label(best_level) if best_level else "", style=VERDICT_STYLE.get(str(best_level), "")
            )
        score_text = Text(fmt_num(score, 0))
        if row.get("legacy_scores"):
            score_text.append("*", style="dim")
        flags = _flags_text(row)
        if (count := _open_fixes(row)) > 0:
            if flags.plain:
                flags.append(" ")
            flags.append(msg("cli.point.flag.to_fix", n=count), style="yellow")
        table.add_row(
            Text(s(row.get("id")), style="bold"),
            Text(s(row.get("title"))),
            cell(origin_label(row.get("origin"))),
            Text(point_status(row, short=True), style=STATUS_STYLE.get(str(row.get("status")), "")),
            Text(conclusion_label(conclusion), style=CONCLUSION_STYLE.get(str(conclusion), "dim"))
            if conclusion
            else Text("—", style="dim"),
            score_text,
            best,
            usd_in(currency_info, row.get("cost_usd")),
            flags,
        )
    return table


def conclusion_line(point: Mapping[str, Any]) -> Text | None:
    """ "Recommended — reason. Next: step." (plan §5.3.1)."""
    raw = point.get("conclusion")
    if not isinstance(raw, dict):
        return None
    value = raw.get("value")
    args = {
        k: v for k, v in _dict(raw.get("args")).items() if isinstance(v, (str, int, float)) and k != "locale"
    }
    out = Text(conclusion_label(value), style=CONCLUSION_STYLE.get(str(value), "bold"))
    reason_key = raw.get("reason_key")
    if isinstance(reason_key, str) and reason_key:
        out.append(" — " + label(reason_key, reason_key, **args))
    next_key = raw.get("next_step_key")
    if isinstance(next_key, str) and next_key:
        out.append("  " + msg("cli.point.next_step", step=label(next_key, next_key, **args)), style="cyan")
    note = raw.get("note")
    if isinstance(note, str) and note:
        out.append(f"  ({note})", style="dim")
    return out


def _scores_table(point: Mapping[str, Any]) -> Table:
    scores = _dict(point.get("scores"))
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.col.dimension"))
    table.add_column("0–5", no_wrap=True)
    table.add_column(msg("cli.col.score"), justify="right")
    table.add_column("±", justify="right")
    table.add_column("")
    for dim in DIMENSIONS:
        score = _dict(scores.get(dim))
        value = score.get("value")
        disagreement = num(score.get("disagreement"))
        review = Text("")
        if score.get("needs_human_review"):
            review = Text(msg("cli.point.needs_review"), style="magenta")
        elif _dict(score.get("human_review")):
            review = Text(msg("cli.point.reviewed_by_you"), style="green")
        table.add_row(
            cell(f"{dim} {dimension_label(dim)}"),
            bar(value),
            fmt_num(value),
            f"±{fmt_num(disagreement)}" if disagreement is not None else "—",
            review,
        )
    rigor = _dict(point.get("rigor"))
    passed = sum(1 for item in RIGOR_ITEMS if rigor.get(item) is True)
    assessed = sum(1 for item in RIGOR_ITEMS if isinstance(rigor.get(item), bool))
    marks = Text()
    for item in RIGOR_ITEMS:
        marks.append_text(check_mark(rigor.get(item)))
    table.add_row(
        f"R {msg('cli.point.rigor')}",
        bar(passed, maximum=len(RIGOR_ITEMS)) if assessed else bar(None),
        f"{passed}/{len(RIGOR_ITEMS)}" if assessed else "—",
        "",
        marks,
    )
    return table


def _fit_flags(fit: Mapping[str, Any], targets: Mapping[str, Any] | None) -> tuple[bool, list[str]]:
    """``(low_confidence_only, stale_fields)`` of one verdict. A verdict made before these flags existed
    (no judgment record) takes the low-confidence flag of its target; a verdict without expired fields
    shows the target profile's current ones (as the web does)."""
    target = _dict((targets or {}).get(str(fit.get("target_id"))))
    low = bool(fit.get("low_confidence_only")) or (
        fit.get("record") is None and bool(target.get("low_confidence_only"))
    )
    stale = [str(x) for x in _items(fit.get("stale_fields")) if x] or [
        str(x) for x in _items(target.get("stale_fields")) if x
    ]
    return low, stale


def _venue_table(point: Mapping[str, Any], targets: Mapping[str, Any] | None = None) -> Table | None:
    """One row per configured target (``composites``: the 0-100 score under each target's weights)
    and per assessed target; a target not assessed yet shows its score only."""
    fits = {s(f.get("target_id")): f for f in _items(point.get("venue_fit")) if isinstance(f, dict)}
    composites = point.get("composites") if isinstance(point.get("composites"), dict) else {}
    ids = list(dict.fromkeys([*(str(t) for t in composites), *fits]))
    if not fits and all(num(v) is None for v in composites.values()):
        return None  # nothing assessed and nothing scored: no table
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.col.target"))
    table.add_column(msg("cli.col.composite"), justify="right")
    table.add_column(msg("cli.col.verdict"))
    table.add_column(msg("cli.col.gaps"))
    table.add_column(msg("cli.col.confidence"))
    table.add_column("±", justify="right")
    primary = point.get("primary_venue") or point.get("primary_target")
    outdated = {s(t) for t in _items(point.get("outdated_verdicts"))}
    for target in ids:
        score = num(composites.get(target))
        name = Text(target + (" ★" if target == primary else ""), style="bold" if target == primary else "")
        shown = str(round(score)) if score is not None else "—"
        fit = fits.get(target)
        if fit is None:
            table.add_row(name, shown, Text(msg("cli.point.not_assessed"), style="dim"), "—", "—", "—")
            continue
        gaps = _items(fit.get("gaps"))
        level = fit.get("level")
        confidence = Text(confidence_label(fit.get("confidence")))
        low, stale = _fit_flags(fit, targets)
        if low:
            confidence.append(" ≈", style="yellow")
        if stale:
            confidence.append(" ⚠", style="yellow")
        verdict = Text(verdict_label(level), style=VERDICT_STYLE.get(str(level), ""))
        if target in outdated:
            verdict.append(" †", style="yellow")
        if fit.get("unconfirmed_fields"):
            confidence.append(" ?", style="yellow")
        table.add_row(
            name,
            shown,
            verdict,
            msg("venues.matrix.gaps", count=len(gaps)),
            confidence,
            fmt_num(fit.get("disagreement")),
        )
    return table


def _venue_notes(point: Mapping[str, Any], targets: Mapping[str, Any] | None = None) -> list[Text]:
    """Footnotes of the venue matrix: ``≈`` low-confidence estimate (no public review data to
    calibrate the target, plan §5.4 item 5), ``†`` verdict made before the current evidence, and ``⚠`` profile data that had expired when the verdict
    was made (§5.21), with the fields."""
    fits = [f for f in _items(point.get("venue_fit")) if isinstance(f, dict)]
    lines: list[Text] = []
    if any(_fit_flags(f, targets)[0] for f in fits):
        lines.append(Text("≈ " + msg("venues.confidence.low_estimate"), style="dim"))
    outdated = {s(t) for t in _items(point.get("outdated_verdicts"))}
    reasons = point.get("outdated_reasons") if isinstance(point.get("outdated_reasons"), dict) else {}
    why = {reasons.get(str(f.get("target_id"))) == "profile_changed" for f in fits if s(f.get("target_id")) in outdated}
    for changed in sorted(why):
        suffix = "_profile" if changed else ""
        lines.append(Text("† " + msg(f"points.view.verdict_outdated{suffix}"), style="yellow"))
    for fit in fits:
        line = own_profile_line(
            None,
            id=s(fit.get("target_id")),
            version=s(fit.get("profile_version")),
            layer=fit.get("profile_layer"),
            name=s(fit.get("profile_name")) if fit.get("profile_name") else None,
        )
        if line:
            lines.append(Text(line, style="dim"))
        fields = [s(f) for f in _items(fit.get("unconfirmed_fields"))]
        if fields:
            text = msg("venues.unconfirmed.fields", fields=", ".join(fields))
            lines.append(Text(f"? {s(fit.get('target_id'))}: {text}", style="yellow"))
    for fit in fits:
        stale = _fit_flags(fit, targets)[1]
        if stale:
            lines.append(
                Text(
                    f"⚠ {s(fit.get('target_id'))}: " + msg("venues.stale.fields", fields=", ".join(stale)),
                    style="yellow",
                )
            )
    return lines


_EXPERIMENT_GAPS = frozenset({"evidence_missing", "experiment_required", "experiment_pending"})


def _stops_without_experiment(fit: Mapping[str, Any]) -> bool:
    """Design §9: the verdict is ``borderline`` for want of experiment evidence."""
    record = _dict(fit.get("record"))
    codes = {_dict(g).get("code") for g in _items(record.get("threshold_gaps"))}
    return fit.get("level") == "borderline" and bool(codes & _EXPERIMENT_GAPS)


def _gap_lines(point: Mapping[str, Any]) -> list[Text]:
    """The gaps of each target (already worded by the server), so "3 gaps" can be acted on."""
    fits = [f for f in _items(point.get("venue_fit")) if isinstance(f, dict)]
    lines: list[Text] = []
    for fit in fits:
        gaps = [g for g in _items(fit.get("gaps")) if isinstance(g, (str, int, float)) and str(g).strip()]
        if not gaps:
            continue
        lines.append(Text(msg("cli.point.gaps_for", target=s(fit.get("target_id"))), style="bold"))
        lines.extend(Text(f"  • {gap}") for gap in gaps)
    for fit in fits:
        if _stops_without_experiment(fit):
            lines.append(Text(f"{s(fit.get('target_id'))}: {msg('venues.gap.evidence_hint')}", style="yellow"))
    for fit in fits:
        # stale-data notes are already the ⚠ footnote of the matrix
        shown = {"profile_stale", "ai_policy_stale"} if _items(fit.get("stale_fields")) else set()
        notes = [
            n for n in _items(fit.get("notes")) if isinstance(n, dict) and n.get("code") and n["code"] not in shown
        ]
        if not notes:
            continue
        lines.append(Text(msg("cli.point.notes_for", target=s(fit.get("target_id"))), style="bold"))
        for note in notes:
            params = _dict(note.get("params"))
            text = label(f"venues.feasibility.{note['code']}", s(note.get("message") or note["code"]), **params)
            lines.append(Text(f"  · {text}", style="dim"))
    return lines


def evidence_block(evidence: Mapping[str, Any], since: Sequence[Mapping[str, Any]] = ()) -> RenderableType:
    """The recorded (or previewed) experiment evidence: E with its explanation, runs, the user's R
    statement. ``since``: its runs of which the user has said something else since (``evidence_since`` of the plan)."""
    method, baseline = _dict(evidence.get("method")), _dict(evidence.get("baseline"))
    better = str(evidence.get("better"))
    head = f"{s(evidence.get('metric'))} · " + label(f"points.evidence.better.{better}", better)
    if split := _split_text(evidence):
        head += f" · {split}"
    if evidence.get("unit"):
        head += f" · {evidence['unit']}"
    parts: list[RenderableType] = [Text(msg("points.evidence.title"), style="bold underline"), Text(head)]

    values: dict[str, list[Mapping[str, Any]]] = {}
    for value in _items(evidence.get("values")):
        values.setdefault(str(_dict(value).get("run_id")), []).append(_dict(value))
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for key in ("arm", "run", "seed", "value", "used"):
        table.add_column(msg(f"cli.point.evidence.col.{key}"), overflow="fold")
    for run in (_dict(r) for r in _items(evidence.get("runs"))):
        arm = str(run.get("arm"))
        rows = values.get(str(run.get("run_id"))) or [{}]
        if run.get("used"):
            used = msg("cli.point.evidence.used")
        else:
            reason = str(run.get("reason"))
            used = label(f"points.evidence.run_reason.{reason}", reason)
        if run.get("metric"):
            value, split = s(run["metric"]), run.get("split") or (evidence.get("split") and msg("points.evidence.no_split"))
            used += msg("points.evidence.other_name", value=msg("plans.answer.runs", runs=value, why=split) if split else value)
        for row in rows:
            table.add_row(
                cell(label(f"points.evidence.arm.{arm}", arm)),
                cell(run.get("run_id")),
                cell(row.get("seed")),
                cell(row.get("value")),
                cell(used),
            )
    parts.append(table)

    for arm, stats in (("method", method), ("baseline", baseline)):
        parts.append(
            Text(
                msg(
                    "cli.point.evidence.arm_stats",
                    arm=label(f"points.evidence.arm.{arm}", arm),
                    mean=_stat(stats.get("mean")),
                    std=_stat(stats.get("std")),
                )
            )
        )
    reason = str(evidence.get("reason"))
    explanation = label(
        f"points.evidence.reason.{reason}",
        reason,
        method=len(_items(method.get("seeds"))),
        baseline=len(_items(baseline.get("seeds"))),
    )
    score = s(evidence.get("e_score"))
    parts.append(Text(msg("cli.point.evidence.score_line", score=score, explanation=explanation), style="bold"))
    if evidence.get("p_value") is not None:
        parts.append(Text(msg("cli.point.evidence.p_value", p=_stat(evidence["p_value"]))))
    for note in _items(evidence.get("notes")):
        parts.append(Text("  · " + label(f"points.evidence.note.{note}", str(note)), style="dim"))

    date = _day(evidence["recorded_at"]) if evidence.get("recorded_at") else ""
    if date:
        actor = _dict(evidence.get("recorded_by"))
        parts.append(
            Text(
                msg(
                    "points.evidence.recorded_by",
                    actor=f"{s(actor.get('kind'))}:{s(actor.get('id'))}",
                    date=date,
                    version=s(evidence.get("rule_version")),
                )
            )
        )
        statement = "points.evidence.statement_plan" if evidence.get("plan") else "points.evidence.statement"
        parts.append(Text(msg(statement, date=date), style="italic"))
    said, lines = _plan_of_evidence(evidence)
    rigor = _dict(evidence.get("rigor"))
    notes = _dict(evidence.get("rigor_notes"))
    for item in RIGOR_ITEMS:
        answer = {True: "passed", False: "failed"}.get(rigor.get(item), "unanswered")
        state, (source, text) = msg(f"cli.point.evidence.answer.{answer}"), said.get(item, ("", ""))
        if source and answer != "unanswered":
            state = msg("plans.evidence.state", state=state, source=msg(f"plans.evidence.by_{source}"))
        line = f"  {label(f'points.rigor.{item}', item)}: {state}"
        if notes.get(item):
            line += f" — {notes[item]}"
        parts.append(Text(line))
        if text:
            parts.append(Text(f"    {text}", style="dim"))
    void = _items(evidence.get("void_runs"))
    gaps = (int(evidence.get("e_score") or 0) < 3, any(rigor.get(item) is not True for item in RIGOR_ITEMS))
    if any(gaps):
        gap = "both" if all(gaps) else "score" if gaps[0] else "rigor"
        parts.append(Text(msg(f"points.evidence.{gap}_open"), style="yellow"))
    elif not void and not evidence.get("card_changed") and not since:
        parts.append(Text(msg("points.evidence.enough"), style="green"))
    if void:
        parts.append(Text(msg("points.evidence.void", runs=", ".join(map(str, void))), style="red"))
    if evidence.get("card_changed"):
        parts.append(Text(msg("points.evidence.card_changed"), style="red"))
    if since:
        parts.append(Text(since_line(since), style="yellow"))
    if lines:
        parts.append(Text(msg("plans.evidence.title"), style="bold"))
        parts += [Text(f"  {line}") for line in lines]
    return Group(*parts)


def since_line(runs: Sequence[Mapping[str, Any]]) -> str:
    """That the user has said something else about runs of the recorded evidence since."""
    from orange_core.i18n import get_locale
    from orange_core.points.model import PlanAnswerRun
    from orange_core.points.plan_text import runs_text

    named = runs_text([PlanAnswerRun.model_validate(run) for run in runs], get_locale())
    return msg("plans.evidence.since", runs=named)


def _split_text(evidence: Mapping[str, Any]) -> str:
    """The data split of ``evidence``; some of its runs may have their value from another one."""
    split = str(evidence.get("split") or "")
    some = split and "other_split" in _items(evidence.get("notes"))
    return msg("points.evidence.split_some", split=split) if some else split


def evidence_line(evidence: Mapping[str, Any]) -> str:
    """Which evidence this is: the metric, what it was compared with, and its strength."""
    comma, metric = msg("points.view.list_separator"), s(evidence.get("metric"))
    if split := _split_text(evidence):
        metric = msg("plans.answer.runs", runs=metric, why=split)
    did = _dict(_dict(evidence.get("plan")).get("compared"))
    against, where = comma.join(_items(did.get("baselines"))), comma.join(_items(did.get("datasets")))
    if against and where:
        against = msg("plans.answer.runs", runs=against, why=where)
    runs = [str(r.get("run_id")) for r in map(_dict, _items(evidence.get("runs"))) if r.get("arm") == "baseline"]
    return msg("points.evidence.line", metric=metric, baseline=against or comma.join(runs), score=s(evidence.get("e_score")))


def _plan_of_evidence(evidence: Mapping[str, Any]) -> tuple[dict[str, tuple[str, str]], list[str]]:
    """What the experiment plan says about recorded evidence: for every rigor item whose answer counts (``plan`` or
    ``user``) and the sentence of the plan, then what a reader has to know besides. Empty without a plan."""
    from orange_core.i18n import get_locale
    from orange_core.points.model import ExperimentEvidence
    from orange_core.points.plan_text import answer_text, plan_lines
    from orange_core.shared_types import RigorItem

    if not evidence.get("plan"):
        return {}, []
    found, locale = ExperimentEvidence.model_validate(evidence), get_locale()
    assert found.plan is not None
    said = {i.value: (found.answered_by(i), answer_text(found, i, locale)) for i in RigorItem}
    return said, plan_lines(found.plan, locale)


def _stat(value: Any) -> str:
    number = num(value)
    return "—" if number is None else f"{number:.4g}"


def _closest_table(point: Mapping[str, Any]) -> Table | None:
    works = [w for w in _items(point.get("closest_work")) if isinstance(w, dict)]
    if not works:
        return None
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    table.add_column(msg("cli.col.work"), overflow="fold", ratio=3)
    table.add_column(msg("cli.col.year"), no_wrap=True)
    table.add_column(msg("cli.col.key"), overflow="fold")
    table.add_column(msg("cli.col.verified"), justify="center")
    for work in works:
        table.add_row(
            cell(work.get("title")),
            cell(work.get("year")),
            cell(work.get("key")),
            check_mark(work.get("verified")),
        )
    return table


def _defect_text(defect: Mapping[str, Any]) -> Text:
    todo = defect.get("state") == "todo"
    box = ("[x] " if defect.get("done") else "[ ] ") if todo else ""
    kind = s(defect.get("kind"))
    text = Text(f"  {box}{s(defect.get('id'))} ({label(f'points.review.kind.{kind}', kind)}) ", style="bold")
    text.append(s(defect.get("statement")), style="normal")

    def detail(value: str) -> None:
        text.append(f"\n    {value}", style="normal")

    families = msg("points.view.list_separator").join(map(str, _items(defect.get("raised_by"))))
    if families:
        detail(msg("points.review.raised_by", families=families))
    if defect.get("proof"):
        detail(f"{msg('points.review.proof')} — {defect['proof']}")
    source = " — ".join(str(defect[k]) for k in ("work_key", "quote") if defect.get(k))
    if source:
        detail(f"{msg('points.review.source')} — {source}")
    if defect.get("repair"):
        detail(f"{msg('points.review.repair')} — {defect['repair']}")
    note = defect.get("note")
    if note and note != "no_repair":
        detail(label(f"points.review.note.{note}", str(note)))
    opinion = _dict(defect.get("check"))
    if opinion:
        verdict = s(opinion.get("verdict"))
        if dispute := dispute_key(s(defect.get("severity")), verdict):
            detail(msg(dispute))
        by = msg("points.review.second_opinion", family=s(opinion.get("family")))
        detail(f"{by} — {label(f'points.review.verdict.{verdict}', verdict)}")
        if opinion.get("reasoning"):
            detail(str(opinion["reasoning"]))
        if opinion.get("repair"):
            detail(f"{msg('points.review.repair')} — {opinion['repair']}")
    if todo and not defect.get("repair") and not opinion.get("repair"):
        detail(msg("points.review.no_repair"))
    return text


def fix_statement(point: Mapping[str, Any], item: str) -> str:
    """What an item of the reasoning check says, cut to one short line."""
    defects = _items(_dict(point.get("reasoning_check")).get("defects"))
    text = next((s(d.get("statement")) for d in defects if isinstance(d, Mapping) and d.get("id") == item), "—")
    text = " ".join(text.split())
    return text if len(text) <= 120 else text[:119] + "…"


def _review_block(point: Mapping[str, Any]) -> list[Text]:
    check = _dict(point.get("reasoning_check"))
    status = point.get("status")
    if not check:
        if not point.get("earlier_review_rule"):
            return []
        again = "_verify" if status in REVERIFIABLE else ""
        return [Text(""), Text(msg(f"points.review.earlier_rule{again}"))]
    outcome = s(check.get("outcome"))
    parts = [Text(""), Text(msg("points.review.heading"), style="bold underline")]
    outdated = bool(point.get("check_outdated"))
    if note := review_note(outdated, s(status), point.get("evidence_type")):
        parts.append(Text(msg(note), style="yellow"))
    if not (outdated and outcome == "passed"):  # "no fatal flaw" was said of the earlier text
        parts.append(Text(label(f"points.review.outcome.{outcome}", outcome, n=_open_fixes(point))))
    parts.append(Text(msg("points.review.limit"), style="dim"))
    defects = [d for d in _items(check.get("defects")) if isinstance(d, Mapping)]
    for state in ("fatal", "undecided", "todo"):
        group = [d for d in defects if d.get("state") == state]
        if group or state == "todo":
            parts.append(Text(msg(f"points.review.group.{state}"), style="bold"))
            parts.extend(_defect_text(d) for d in group)
            if not group:
                parts.append(Text(msg("points.review.none_to_fix"), style="dim"))
    reviews = [rv for rv in _items(point.get("reasoning_reviews")) if isinstance(rv, Mapping)]
    if reviews:
        parts.append(Text(msg("points.review.arguments"), style="bold"))
        for rv in reviews:
            parts.append(Text(f"  {s(rv.get('model'))} ({s(rv.get('family'))}) — {s(rv.get('rationale'))}"))
    examples = [e for e in _items(check.get("counterexamples")) if isinstance(e, Mapping)]
    if examples:
        parts.append(Text(msg("points.review.counterexamples"), style="bold"))
        for example in examples:
            effect = s(example.get("effect"))
            meaning = label(f"points.review.effect.{effect}", effect)
            parts.append(Text(f"  {s(example.get('family'))} ({meaning}) — {s(example.get('case'))}"))
    return parts


def _archive_lines(point: Mapping[str, Any]) -> list[Text]:
    """Why a point is archived and whether the idea may come back, as on its web page."""
    if point.get("status") != "archived":
        return []
    lines = []
    if reason := str(point.get("archive_reason") or ""):
        if not point.get("archive_reason_typed"):
            codes = [c.strip() for c in reason.split(",")]
            reason = msg("points.view.list_separator").join(label(f"explore.gate.{c}", c) for c in codes)
        lines.append(Text(msg("points.view.archive_reason", reason=reason)))
    if point.get("negative_memory"):
        kept = "kept_away" if point.get("archived_by_user") else "kept_away_same_words"
        lines.append(Text(msg(f"cli.point.{kept}", id=s(point.get("id"))), style="dim"))
    return lines


# --- the user's ratings --------------------------------------------------------------------------


def answer_label(answer: Any) -> str:
    return label(f"points.rating.answer.{answer}", s(answer))


def blind_card(card: Mapping[str, Any]) -> RenderableType:
    """A research point as a colleague would see it (``GET …/ratings/next``): neither its id nor anything
    Orange thinks of it."""
    card = _printable(card)
    separator = msg("points.view.list_separator")
    resources = [separator.join(map(str, _items(card.get("datasets")))), str(card.get("compute") or "")]
    rows = [
        ("points.view.heading.problem", card.get("problem")),
        ("points.view.heading.hypothesis", card.get("hypothesis")),
        ("points.view.heading.motivation", card.get("motivation")),
        ("points.view.heading.claimed_delta", card.get("claimed_delta")),
        ("points.view.heading.method", card.get("method")),
        ("points.rating.heading.mve_plan", card.get("mve_plan")),
        ("points.rating.heading.resources", "\n".join(filter(None, resources))),
        ("points.view.heading.closest_work", "\n".join(map(_work_line, _items(card.get("closest_work"))))),
    ]
    shown = [(msg(key), Text(str(text))) for key, text in rows if text]
    parts: list[RenderableType] = [Text(s(card.get("title")), style="bold"), Text(""), kv_table(shown)]
    if not card.get("closest_work"):
        parts.append(Text(msg("points.rating.no_works"), style="dim"))
    return Group(*parts)


def _work_line(work: Mapping[str, Any]) -> str:
    source = ", ".join(s(work[key]) for key in ("venue", "year") if work.get(key))
    return s(work.get("title")) + (f" ({source})" if source else "") + f" · {s(work.get('url') or work.get('key'))}"


def rating_result(result: Mapping[str, Any], names: Mapping[str, str]) -> RenderableType:
    """The user's answer next to Orange's view (``POST …/points/{pid}/rating``); ``names``: of the venues by id."""
    result, names = _printable(result), _printable(names)
    orange, point = _dict(result.get("orange")), _dict(result.get("point"))
    target = names.get(str(orange.get("target")), orange.get("target"))
    view = [conclusion_label(orange.get("conclusion"))]
    if (score := num(orange.get("composite"))) is not None:
        key = "points.rating.score" if target else "points.rating.score_no_target"
        view.append(msg(key, score=round(score), target=target or ""))
    view.append(msg("points.rating.checked" if orange.get("checked") else "points.rating.early"))
    lines = [" · ".join([*view, s(point.get("id"))])]
    args = {k: v for k, v in _dict(orange.get("args")).items() if isinstance(v, (str, int, float)) and k != "locale"}
    if "target" in args:  # the reason may be about another target than the score
        args["target"] = names.get(str(args["target"]), args["target"])
    lines.append(label(str(orange.get("reason_key")), "", **args))
    if defect := _dict(orange.get("defect")):
        lines.append(label(f"points.rating.defect.{defect.get('state')}", s(defect.get("statement")), text=s(defect.get("statement"))))
    if work := orange.get("closest_work"):
        lines.append(f"{msg('points.rating.closest_work')} {_work_line(work)}")
    return kv_table(
        [
            (msg("points.rating.your_answer"), answer_label(_dict(result.get("rating")).get("answer"))),
            (msg("points.rating.orange_view"), "\n".join(filter(None, lines))),
        ]
    )


def _day(ts: Any) -> str:
    """The user's own day of a time in UTC."""
    try:
        return datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone().date().isoformat()
    except ValueError:
        return s(ts)[:10]


def rating_lines(row: Mapping[str, Any]) -> list[Text]:
    """One of the user's ratings (an item of ``ratings`` in ``GET …/judgement``)."""
    row = _printable(row)
    rating = _dict(row.get("rating"))
    how = rating.get("not_blind")
    facts = [_day(rating.get("ts")), answer_label(rating.get("answer"))]
    facts.append(msg(f"points.rating.not_blind.{how}") if how in ("seen", "picked") else msg("points.rating.blind"))
    if row.get("changed"):
        facts.append(msg("points.rating.changed"))
    head = Text(f"{s(row.get('id'))}  ", style="bold").append(s(row.get("title")), style="bold")
    lines = [head, Text("  " + " · ".join(facts))]
    conclusion = conclusion_label(_dict(rating.get("orange")).get("conclusion"))
    lines.append(Text("  " + msg("cli.point.judgement.rating_orange", conclusion=conclusion)))
    for key, text in (("rating_why", rating.get("reason")), ("rating_work", rating.get("known_work"))):
        if text:
            lines.append(Text("  " + msg(f"cli.point.judgement.{key}", text=str(text))))
    return lines


#: With fewer blind ratings the table says so.
ENOUGH_RATINGS = 30


def judgement_table(table: Mapping[str, Any], names: Mapping[str, str]) -> RenderableType:
    """The user's blind answers next to Orange's conclusions (``table`` of ``GET …/judgement``), as counts."""
    target = table.get("target")
    suffix = "" if target else "_no_target"
    name = {"target": s(_printable(names.get(str(target), target)))} if target else {}
    parts: list[RenderableType] = [
        Text(msg(f"points.rating.table.heading{suffix}", **name), style="bold underline"),
        Text(msg(f"points.rating.table.compared{suffix}", **name), style="dim"),
    ]
    rows = [row for row in _items(table.get("rows")) if isinstance(row, dict)]
    answers = ("worth", "not_worth", "unsure")
    if rows:
        grid = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
        grid.add_column("", overflow="fold")
        for answer in answers:
            grid.add_column(answer_label(answer), justify="right", overflow="fold")
        group = None
        for row in rows:
            if row.get("checked") is not group:
                group = row.get("checked")
                grid.add_row(Text(msg("points.rating.table.checked" if group else "points.rating.table.early"), "bold"))
            grid.add_row("  " + conclusion_label(row.get("conclusion")), *(str(row.get(a) or 0) for a in answers))
        parts.append(grid)
    n = int(table.get("n") or 0)
    parts.append(Text(msg("points.rating.table.count", count=n)))
    if n < ENOUGH_RATINGS:
        parts.append(Text(msg("points.rating.table.few"), style="dim"))
    if n:
        parts.append(Text(msg("points.rating.table.first_answer"), style="dim"))
    excluded = _dict(table.get("excluded"))
    if any(excluded.values()):
        parts.append(Text(msg("points.rating.table.not_counted", **excluded), style="dim"))
    return Group(*parts)


def point_detail(
    point: Mapping[str, Any],
    currency_info: Mapping[str, Any] | None = None,
    *,
    targets: Mapping[str, Any] | None = None,
    since: Sequence[Mapping[str, Any]] = (),
) -> RenderableType:
    """Card view: header, conclusion line, 7 dimension bars with ±, venue matrix, closest work. ``since``: as in
    :func:`evidence_block`.
    Models and the web wrote most of it, so no text may steer the terminal."""
    point, targets = _printable(point), _printable(targets)
    parts: list[RenderableType] = []
    head = Text(f"{s(point.get('id'))}  ", style="bold")
    head.append(s(point.get("title")), style="bold")
    parts.append(head)

    meta = Text()
    meta.append(point_status(point), style=STATUS_STYLE.get(str(point.get("status")), ""))
    meta.append(" · " + origin_label(point.get("origin")))
    if point.get("stage"):
        meta.append(" · " + label(f"points.stage.{point['stage']}", str(point["stage"])))
    if point.get("evidence_type"):
        meta.append(
            " · " + label(f"points.evidence_type.{point['evidence_type']}", str(point["evidence_type"]))
        )
    composite = num(point.get("composite"))
    if composite is not None:
        target = point.get("primary_target")
        meta.append(
            " · "
            + (
                msg("cli.point.composite", score=round(composite), target=str(target))
                if target
                else msg("cli.point.composite_no_target", score=round(composite))
            )
        )
    if point.get("legacy_scores"):
        meta.append(" · " + msg("points.reason.legacy_scores"), style="dim")
    meta.append(" · " + msg("cli.point.cost", cost=usd_in(currency_info, point.get("cost_usd"))))
    flags = _flags_text(point)
    if flags.plain:
        meta.append("  ")
        meta.append_text(flags)
    parts.append(meta)
    parts.extend(_archive_lines(point))
    ratings = _items(point.get("ratings"))
    if ratings:
        rating = ratings[-1]
        answer = " — ".join(filter(None, (answer_label(rating.get("answer")), rating.get("reason"), rating.get("known_work"))))
        parts.append(Text(msg("cli.point.rated", date=_day(rating.get("ts")), answer=answer)))
    if point.get("note_withheld"):
        parts.append(Text(msg("cli.point.not_passed_on", id=s(point.get("id"))), style="dim"))
    point_flags = _dict(point.get("flags"))
    if point_flags.get("paused") and point_flags.get("paused_reason") == "budget":
        parts.append(Text(msg("cli.point.paused_budget", id=s(point.get("id"))), style="yellow"))
    if point_flags.get("stale"):
        codes = [str(code) for code in _items(point_flags.get("stale_reasons"))]
        reasons = msg("points.view.list_separator").join(label(f"points.stale_reason.{c}", c) for c in codes)
        parts.append(Text(msg("points.view.stale", reasons=reasons or "—"), style="cyan"))
    if point.get("legacy_scores"):
        parts.append(Text(msg("cli.point.rescore_hint", id=s(point.get("id"))), style="dim"))

    line = conclusion_line(point)
    if line is not None:
        parts.append(Text(""))
        parts.append(line)

    fields = [
        ("problem", "cli.point.field.problem"),
        ("hypothesis", "cli.point.field.hypothesis"),
        ("method", "cli.point.field.method"),
        ("claimed_delta", "cli.point.field.claimed_delta"),
    ]
    rows = [(msg(key), Text(str(point[name]))) for name, key in fields if point.get(name)]
    if rows:
        parts.append(Text(""))
        parts.append(kv_table(rows))

    parts.append(Text(""))
    parts.append(Text(msg("cli.point.scores"), style="bold underline"))
    parts.append(_scores_table(point))

    venue = _venue_table(point, targets)
    parts.append(Text(""))
    parts.append(Text(msg("cli.point.venues"), style="bold underline"))
    parts.append(venue if venue is not None else Text(msg("points.view.no_verdicts"), style="dim"))
    parts.extend(_venue_notes(point, targets))
    parts.extend(_gap_lines(point))

    evidence = point.get("experiment_evidence")
    if isinstance(evidence, Mapping):
        parts.append(Text(""))
        parts.append(evidence_block(evidence, [_printable(run) for run in since]))

    closest = _closest_table(point)
    if closest is not None:
        parts.append(Text(""))
        parts.append(Text(msg("cli.point.closest"), style="bold underline"))
        parts.append(closest)

    parts.extend(_review_block(point))

    assumptions = [a for a in _items(point.get("assumptions")) if isinstance(a, Mapping)]
    if assumptions:  # non-blocking assumptions Orange made, each with its basis (plan §5.6)
        parts.append(Text(""))
        parts.append(Text(msg("cli.point.assumptions"), style="bold underline"))
        for a in assumptions:
            basis = _dict(a.get("basis"))
            kind = s(basis.get("kind"))
            line = Text(f"{s(a.get('id'))}  ", style="bold")
            line.append(s(a.get("text")))
            parts.append(line)
            parts.append(
                Text(
                    "    "
                    + msg(
                        "cli.point.assumption_basis",
                        kind=label(f"questions.basis.{kind}", kind),
                        ref=s(basis.get("ref")),
                        by=s(a.get("recorded_by")),
                    ),
                    style="dim",
                )
            )

    revisions = [rv for rv in _items(point.get("revisions")) if isinstance(rv, Mapping)]
    if revisions:
        parts.append(Text(""))
        parts.append(Text(msg("cli.point.revisions"), style="bold underline"))
        parts.append(Text(msg("points.view.revised_summary", count=len(revisions))))
        for rv in revisions:
            when = str(rv.get("ts") or "")[:16].replace("T", " ") or "—"
            parts.append(
                Text(
                    msg("cli.point.revision_meta", model=s(rv.get("model") or "—"), date=when),
                    style="dim",
                )
            )
            for ch in _items(rv.get("changes")):
                if isinstance(ch, Mapping):
                    parts.append(
                        Text(
                            "  • "
                            + msg(
                                "cli.point.revision_change",
                                objection=s(ch.get("objection")),
                                response=s(ch.get("response")),
                            )
                        )
                    )
            prev = _dict(rv.get("previous"))
            if prev.get("hypothesis"):
                parts.append(
                    Text(
                        "  " + msg("cli.point.revision_earlier_hypothesis", hypothesis=s(prev["hypothesis"])),
                        style="dim",
                    )
                )

    flags_obj = _dict(point.get("flags"))
    blocking = _items(flags_obj.get("open_blocking_questions"))
    if blocking:
        parts.append(Text(""))
        parts.append(Text(msg("cli.point.waiting_for", ids=", ".join(map(str, blocking))), style="yellow"))
    return Group(*parts)


# ============================================================================================
# questions
# ============================================================================================


def option_text(option: Any, number: int) -> str:
    """An option without a numbering prefix of its own (``"2. Synthetic data"`` as option 2 →
    ``"Synthetic data"``): options carry no numbers (clients number them), older servers sent them
    numbered. Only the option's own number is removed, so text such as ``"1.5x faster"`` stays."""
    text = s(option)
    m = re.match(rf"\s*\(?{number}\s*(?:[.):：](?=\s)|[、．）])\s*", text)
    if m and m.end() < len(text):
        return text[m.end() :]
    return text


def question_block(q: Mapping[str, Any]) -> RenderableType:
    head = Text(s(q.get("id")), style="bold")
    category = q.get("category")
    head.append("  " + label(f"questions.category.{category}", s(category)), style="cyan")
    head.append(
        "  " + msg("questions.blocking.yes" if q.get("blocking") else "questions.blocking.no"),
        style="bold yellow" if q.get("blocking") else "dim",
    )
    status = q.get("status")
    if status and status != "open":
        head.append("  " + label(f"questions.status.{status}", str(status)), style="dim")
    refs = [str(q[k]) for k in ("point_id", "job_id") if q.get(k)]
    if refs:
        head.append("  · " + ", ".join(refs), style="dim")
    lines: list[RenderableType] = [head, Text("  " + s(q.get("text")))]
    if q.get("why"):
        lines.append(Text("  " + str(q["why"]), style="dim"))
    for i, option in enumerate(_items(q.get("options")), start=1):
        lines.append(Text(f"    {i}. {option_text(option, i)}"))
    if q.get("answer"):
        lines.append(Text("  " + msg("cli.inbox.answered_with", answer=str(q["answer"])), style="green"))
    return Group(*lines)


def questions_view(items: list[dict[str, Any]]) -> RenderableType:
    open_items = [q for q in items if q.get("status", "open") == "open"]
    blocking = sum(1 for q in open_items if q.get("blocking"))
    parts: list[RenderableType] = [
        Text(msg("questions.inbox.summary", open=len(open_items), blocking=blocking), style="bold")
    ]
    for q in items:
        parts.append(Text(""))
        parts.append(question_block(q))
    if open_items:
        first = open_items[0]
        options = _items(first.get("options"))
        if first.get("category") == "scope" and len(options) > 1:
            choice = "1,2"  # sub-directions: several may be chosen
        elif options:
            choice = "--option 1"
        else:
            choice = '"…"'
        command = f"orange answer {s(first.get('id'))} {choice}"
        parts.append(Text(""))
        parts.append(Text(msg("questions.hint.answer", command=command), style="dim"))
    return Group(*parts)


def titled(title: str, body: RenderableType) -> Panel:
    return Panel(body, title=cell(title), title_align="left", expand=False)
