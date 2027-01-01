"""Explore report ``direction/reports/<job-id>.md`` (plan §5.5 "探索报告"), localized by ``agent_language``.

Contents: summary of the window, new points ranked by their primary-target composite with the one-line
card conclusion, verification outcomes, dropped points with reasons, cost breakdown by role and stage,
open questions, and the lessons recorded in the findings memory. The report is rendered from the event
log and the projection (points this job created are found by their idempotency-key prefix), so a job
that was paused and resumed gets one report covering all of its attempts.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from orange_core.i18n import t
from orange_core.points import PointStatus, ResearchPoint, archive_reason_entry, done_by_user
from orange_core.points.views import status_text

if TYPE_CHECKING:
    from orange_core.explore.services import ExploreServices
    from orange_core.workspace import Workspace

__all__ = [
    "collect_job_points",
    "conclusion_text",
    "finding_text",
    "job_outcome_counts",
    "render_explore_report",
    "report_relpath",
]


def report_relpath(job_id: str) -> str:
    """Workspace-relative path of a job's report."""
    return f"direction/reports/{job_id}.md"


def conclusion_text(
    point: ResearchPoint, locale: str, venue_name: Callable[[str], str] | None = None
) -> str:
    """The one-line card conclusion (plan §5.3.1) in ``locale``; ``venue_name`` turns the target
    profile id of the conclusion's arguments into the profile's name."""
    c = point.conclusion
    if c is None:
        return t("explore.report.no_conclusion", locale)
    args = dict(c.args)
    if venue_name is not None and isinstance(args.get("target"), str) and args["target"]:
        args["target"] = venue_name(args["target"])
    return t(
        "points.view.conclusion_line",
        locale,
        verdict=t(f"points.conclusion.{c.value.value}", locale),
        reason=t(c.reason_key, locale, **args),
        next_step=t(c.next_step_key, locale, **args),
    )


def _codes_text(codes: str, prefix: str, locale: str) -> str:
    """Comma-separated reason / gate codes, each localized (unknown codes stay as they are)."""
    out = []
    for code in (c.strip() for c in codes.split(",")):
        if not code:
            continue
        key = f"{prefix}.{code}"
        text = t(key, locale)
        out.append(code if text == key else text)
    return ("、" if locale.startswith("zh") else ", ").join(out)


def finding_text(kind: str, data: dict[str, Any], fallback: str, locale: str) -> str:
    """Localized text of a findings-memory entry (``explore.finding.<kind>``); ``reasons`` and
    ``gates`` codes are localized too (``explore.reason.*`` / ``explore.gate.*``)."""
    key = f"explore.finding.{kind}"
    args = {k: v for k, v in data.items() if isinstance(v, str | int | float)}
    if isinstance(args.get("reasons"), str):
        args["reasons"] = _codes_text(args["reasons"], "explore.reason", locale)
    if isinstance(args.get("gates"), str):
        args["gates"] = _codes_text(args["gates"], "explore.gate", locale)
    text = t(key, locale, **args)
    return fallback if text == key else text


def collect_job_points(ws: Workspace, job_id: str) -> list[str]:
    """Ids of the points created by ``job_id`` (their ``point.created`` idempotency key starts with the
    job id), in creation order."""
    record = ws.state.jobs.get(job_id)
    since = max(0, (record.created_seq if record else 1) - 1)
    out: list[str] = []
    for event in ws.events.effective_events(since):
        if event.type == "point.created" and event.subject and (event.idem or "").startswith(f"{job_id}:"):
            out.append(event.subject)
    return list(dict.fromkeys(out))


#: Finding: which points' reasons the explorers were told (always in the report, never in a prompt).
MY_REASONS = "my_reasons"

#: Findings of ideas dropped before they became points (the report lists them by title).
PRE_POINT_DROPS = ("duplicate", "screen_failed", "scoring_failed", "create_failed")


def job_outcome_counts(services: ExploreServices, job_id: str, locale: str = "en") -> dict[str, Any]:
    """What a job produced, from the event log (so every attempt of a paused / resumed / recovered
    job counts, and the report and the final ``job.progress`` agree):

    * ``live`` / ``archived`` — points the job created, by whether they are archived now (agent
      points archived after a below-the-bar verification count as dropped);
    * ``aged_out`` — older candidates the job retired (not selected for several rounds);
    * ``pre_point`` — ideas dropped before becoming points (duplicates, failed screens …) as
      ``{title, reason, reason_text}``, from the job's findings memory;
    * ``points_added`` / ``points_dropped`` — the two counters."""
    points_svc = services.points
    pids = [pid for pid in collect_job_points(services.workspace, job_id) if points_svc.exists(pid)]
    points = [points_svc.get(pid) for pid in pids]
    live = [p for p in points if p.status is not PointStatus.ARCHIVED]
    archived = [p for p in points if p.status is PointStatus.ARCHIVED]
    findings = [f for f in services.workspace.state.memory.findings if f.job_id == job_id]
    own = set(pids)
    aged: list[ResearchPoint] = []
    pre: list[dict[str, Any]] = []
    for f in findings:
        if f.kind == "aged_out" and f.point_id and f.point_id not in own and points_svc.exists(f.point_id):
            own.add(f.point_id)
            point = points_svc.get(f.point_id)
            if point.status is PointStatus.ARCHIVED:
                aged.append(point)
        elif f.kind in PRE_POINT_DROPS:
            data = dict(f.data or {})
            key = f"explore.drop.{f.kind}"
            args = {k: v for k, v in data.items() if isinstance(v, str | int | float)}
            if f.kind == "duplicate":
                args["of"] = str(data.get("duplicate_of") or "")
            text = t(key, locale, **args)
            pre.append(
                {
                    "title": str(data.get("title") or ""),
                    "reason": f.kind,
                    "reason_text": finding_text(f.kind, data, f.text, locale) if text == key else text,
                }
            )
    return {
        "live": live,
        "archived": archived,
        "aged_out": aged,
        "pre_point": pre,
        "points_added": len(live),
        "points_dropped": len(archived) + len(aged) + len(pre),
    }


def _venue_namer(services: ExploreServices, locale: str) -> Callable[[str], str]:
    """Profile id → localized profile name (the id when unknown)."""
    cache: dict[str, str] = {}

    def name(target: str) -> str:
        if target not in cache:
            try:
                cache[target] = services.venues.get(target).display_name(locale) or target
            except Exception:  # unknown / removed profile
                cache[target] = target
        return cache[target]

    return name


def _cell(text: Any) -> str:
    return " ".join(str(text or "").split()).replace("|", "\\|")


def _money(services: ExploreServices, usd: float) -> str:
    return f"{services.budget.to_currency(usd):.2f} {services.budget.currency}"


def render_explore_report(
    services: ExploreServices,
    job_id: str,
    *,
    outcome: str,
    reason: str | None,
    rounds: int,
    dropped: list[dict[str, Any]],
    locale: str,
    started_at: str | None = None,
    finished_at: str | None = None,
) -> str:
    """Markdown report of one exploration (or verification) job. Points and drops come from the
    event log (:func:`job_outcome_counts`), so they cover every attempt of the job; ``dropped``
    (ideas dropped before becoming points in the current attempt, ``{title, reason}``) is only used
    for items the findings memory does not have."""
    ws = services.workspace
    points_svc = services.points
    counts = job_outcome_counts(services, job_id, locale)
    live = counts["live"]
    archived = [*counts["archived"], *counts["aged_out"]]
    known = {(d["title"], d["reason"]) for d in counts["pre_point"]}
    dropped = [*counts["pre_point"], *(d for d in dropped if (d.get("title"), d.get("reason")) not in known)]

    lines: list[str] = [f"# {t('explore.report.title', locale, job=job_id)}", ""]
    # --- summary
    status = services.budget.status("job", job_id)
    lines += [f"## {t('explore.report.summary', locale)}", ""]
    lines.append(f"- {t('explore.report.outcome', locale)}: {t(f'explore.outcome.{outcome}', locale)}")
    if reason:
        lines.append(f"- {t('explore.report.reason', locale)}: {t(f'explore.stop_reason.{reason}', locale)}")
    if started_at:
        lines.append(f"- {t('explore.report.started', locale)}: {started_at}")
    if finished_at:
        lines.append(f"- {t('explore.report.finished', locale)}: {finished_at}")
    lines.append(f"- {t('explore.report.rounds', locale, n=rounds)}")
    lines.append(f"- {t('explore.report.points_new', locale, n=len(live))}")
    lines.append(f"- {t('explore.report.points_dropped', locale, n=len(archived) + len(dropped))}")
    spent = _money(services, status.spent_usd)
    limit = (
        _money(services, status.limit_usd)
        if status.limit_usd is not None
        else t("explore.report.no_limit", locale)
    )
    lines.append(f"- {t('explore.report.spent', locale, spent=spent, limit=limit)}")
    lines.append("")

    # --- new points ranked
    lines += [f"## {t('explore.report.new_points', locale)}", ""]
    if not live:
        lines += [t("explore.report.none", locale), ""]
    else:
        ranked = sorted(live, key=lambda p: (-(points_svc.primary_score(p) or -1.0), p.id))
        lines.append(
            "| "
            + " | ".join(
                t(f"explore.report.col.{c}", locale) for c in ("id", "title", "status", "score", "conclusion")
            )
            + " |"
        )
        lines.append("|---|---|---|---|---|")
        names = _venue_namer(services, locale)
        for p in ranked:
            score = points_svc.primary_score(p)
            lines.append(
                f"| {p.id} | {_cell(p.title)} | {status_text(p, locale)} | "
                f"{'' if score is None else f'{score:.0f}'} | {_cell(conclusion_text(p, locale, names))} |"
            )
        lines.append("")

    # --- dropped
    lines += [f"## {t('explore.report.dropped', locale)}", ""]
    if not archived and not dropped:
        lines += [t("explore.report.none", locale), ""]
    for p in archived:
        why = p.archive_reason or "-"
        if p.refuted_by is not None:
            why = t("explore.report.refuted_by", locale, title=p.refuted_by.title, key=p.refuted_by.key)
        elif p.archive_reason and done_by_user(archive_reason_entry(p)):
            why = _cell(p.archive_reason)  # typed, not a list of codes
        elif p.archive_reason:
            why = _codes_text(p.archive_reason, "explore.gate", locale)
        lines.append(f"- **{p.id}** {_cell(p.title)} — {why}")
    for item in dropped:
        lines.append(f"- {_cell(item.get('title'))} — {_cell(item.get('reason_text') or item.get('reason'))}")
    lines.append("")

    # --- cost
    lines += [f"## {t('explore.report.cost', locale)}", ""]
    for by in ("role", "stage"):
        summary = services.budget.summary(by, job_id=job_id)
        lines.append(f"### {t(f'explore.report.cost_by_{by}', locale)}")
        lines.append("")
        if not summary.rows:
            lines += [t("explore.report.none", locale), ""]
            continue
        lines.append(
            f"| {t('explore.report.col.key', locale)} | {t('explore.report.col.calls', locale)} | "
            f"{t('explore.report.col.cost', locale)} |"
        )
        lines.append("|---|---|---|")
        for row in summary.rows:
            lines.append(f"| {_cell(row.key or '-')} | {row.calls} | {row.cost:.4f} {summary.currency} |")
        lines.append(
            f"| **{t('explore.report.total', locale)}** | {summary.total.calls} | "
            f"{summary.total.cost:.4f} {summary.currency} |"
        )
        lines.append("")

    # --- open questions
    open_qs = services.questions.list()
    lines += [f"## {t('explore.report.open_questions', locale, n=len(open_qs))}", ""]
    if not open_qs:
        lines += [t("explore.report.none", locale), ""]
    for q in open_qs:
        about = f" ({q.point_id})" if q.point_id else ""
        lines.append(f"- **{q.id}**{about} {_cell(q.text)}")
    if open_qs:
        lines.append("")

    # --- findings
    findings = [f for f in ws.state.memory.findings if f.job_id == job_id]
    told = [f for f in findings if f.kind == MY_REASONS]
    findings = [*told, *[f for f in findings if f.kind != MY_REASONS][-30:]]
    lines += [f"## {t('explore.report.findings', locale)}", ""]
    if not findings:
        lines += [t("explore.report.none", locale), ""]
    for f in findings:
        lines.append(f"- {finding_text(f.kind, f.data, f.text, locale)}")
    return "\n".join(lines).rstrip() + "\n"
