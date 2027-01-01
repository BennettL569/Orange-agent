"""What the experiment plan says about recorded evidence, as sentences (``evidence.md``, command line).

Plain text: the caller escapes it. Dates are local ones with their zone, as on the sheet of the plan.
"""

from __future__ import annotations

from datetime import datetime

from orange_core.i18n import t
from orange_core.points.model import EvidencePlan, ExperimentEvidenceData, PlanAnswer, PlanLeftOut
from orange_core.shared_types import RigorItem

__all__ = ["answer_text", "plan_lines"]


def _num(value: float | None) -> str:
    return "—" if value is None else f"{value:.4g}"


def _time(at: datetime) -> str:
    text = at.astimezone().isoformat(" ", "minutes")
    return f"{text[:16]} (UTC{text[16:]})"


def _date(at: datetime) -> str:
    return at.astimezone().strftime("%Y-%m-%d")


def _comma(locale: str) -> str:
    return t("points.view.list_separator", locale)


def _runs(answer: PlanAnswer, locale: str) -> str:
    """``R0001, R0002 (no start time); R0003 (...)``: runs with the same reason together."""
    groups: dict[str, list[str]] = {}
    for run in answer.runs:
        groups.setdefault(run.why, []).append(run.run)
    parts = []
    for why, ids in groups.items():
        runs = _comma(locale).join(ids)
        parts.append(t("plans.answer.runs", locale, runs=runs, why=t(f"plans.why.{why}", locale)) if why else runs)
    return t("plans.answer.runs_separator", locale).join(parts)


def answer_text(evidence: ExperimentEvidenceData, item: RigorItem, locale: str) -> str:
    """What the plan says about ``item``; empty for an item it does not speak about."""
    answer = evidence.plan.answers.get(item) if evidence.plan is not None else None
    if answer is None:
        return ""
    # the plan alone says no, but a note on where the metric was fixed before makes it the user's answer
    user = "_user" if answer.reason == "locked_after_runs" and answer.source == "user" else ""
    other = "lower" if evidence.better == "higher" else "higher"
    return t(
        f"plans.answer.{answer.reason}{user}",
        locale,
        runs=_runs(answer, locale),
        metric=evidence.metric,
        version=answer.version or 0,
        planned=other if answer.reason == "direction_differs" else evidence.better,
    )


def _left_out(runs: list[PlanLeftOut], locale: str) -> list[str]:
    def named(run: PlanLeftOut) -> str:
        why = t("plans.why.started_before", locale) if run.reason == "before_lock" else " ".join(run.why.split())
        return t("plans.answer.runs", locale, runs=run.run, why=why) if why else run.run

    out = []
    for key, reasons in (
        ("left_out", ("before_lock", "not_selected")),
        ("set_aside", ("set_aside",)),
        ("not_said", ("not_said",)),
    ):
        if names := [named(run) for run in runs if run.reason in reasons]:
            out.append(t(f"plans.evidence.{key}", locale, runs=_comma(locale).join(names)))
    return out


def plan_lines(plan: EvidencePlan, locale: str) -> list[str]:
    """What a reader has to know besides the two answers, one sentence each."""

    def tr(key: str, **args: object) -> str:
        return t(f"plans.evidence.{key}", locale, **args)

    out = [tr("version", version=plan.version, time=_time(plan.locked_at))]
    for said in plan.said:
        if said.name is None:
            out.append(tr("said_not_measured", metric=said.metric, date=_date(said.at)))
            continue
        where = _comma(locale).join(filter(None, (said.split, said.dataset)))
        value = t("plans.answer.runs", locale, runs=said.name, why=where) if where else said.name
        out.append(tr("said", metric=said.metric, value=value, date=_date(said.at)))
    did = plan.compared
    out.append(
        tr(
            "compared",
            baselines=len(did.baselines),
            baselines_planned=did.baselines_planned,
            datasets=len(did.datasets),
            datasets_planned=did.datasets_planned,
        )
    )
    out += _left_out(plan.left_out, locale)
    if plan.still_to_run:
        items = [
            tr(
                "item_on" if item.dataset else "item",
                name=item.name or t("plans.sheet.our_method", locale),
                dataset=item.dataset or "",
                got=item.got,
                wanted=item.wanted,
            )
            for item in plan.still_to_run
        ]
        out.append(tr("still_to_run", items=t("plans.answer.runs_separator", locale).join(items)))
    for other in plan.other_metrics:
        out.append(
            tr(
                "other_metric" if other.difference is not None else "other_metric_open",
                metric=other.metric,
                dataset=other.dataset,
                better=t(f"points.evidence.better.{other.better}", locale),
                method=_num(other.method_mean),
                baseline=_num(other.baseline_mean),
                difference=_num(other.difference),
            )
        )
    return [*out, tr("limit")]
