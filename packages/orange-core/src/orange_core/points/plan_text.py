"""What the experiment plan says about recorded evidence, as sentences (``evidence.md``, command line).

Plain text: the caller escapes it. Dates are local ones with their zone, as on the sheet of the plan.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime

from orange_core.i18n import t
from orange_core.points.model import (
    EvidencePlan,
    EvidenceRun,
    ExperimentEvidenceData,
    PlanAnswerRun,
    PlanLeftOut,
)
from orange_core.shared_types import RigorItem

__all__ = ["answer_text", "plan_lines", "runs_text", "split_text", "value_text"]

#: Reasons with an answer of their own that the user's may replace; then the sentence is ``<reason>_user``.
_OVERRULED = ("planned_before_runs", "locked_after_runs", "other_version")


def _num(value: float | None) -> str:
    return "—" if value is None else f"{value:.4g}"


def _time(at: datetime) -> str:
    text = at.astimezone().isoformat(" ", "minutes")
    return f"{text[:16]} (UTC{text[16:]})"


def _date(at: datetime) -> str:
    return at.astimezone().strftime("%Y-%m-%d")


def _comma(locale: str) -> str:
    return t("points.view.list_separator", locale)


def _aside(words: str, at: datetime | None, locale: str) -> str:
    """That the user set a run aside: when, and why in the user's words."""
    if at is None:
        return t("plans.why.set_aside", locale)
    words = " ".join(words.split())
    return t(f"plans.why.set_aside_{'because' if words else 'on'}", locale, date=_date(at), words=words)


def _grouped(runs: Iterable[tuple[str, str]], locale: str) -> str:
    """``R0001, R0002 (no start time); R0003 (...)``: runs with the same reason together."""
    groups: dict[str, list[str]] = {}
    for run, why in runs:
        groups.setdefault(why, []).append(run)
    parts = []
    for why, ids in groups.items():
        named = _comma(locale).join(ids)
        parts.append(t("plans.answer.runs", locale, runs=named, why=why) if why else named)
    return t("plans.answer.runs_separator", locale).join(parts)


def _why(run: PlanAnswerRun, locale: str) -> str:
    if run.why == "set_aside":
        return _aside(run.said, run.at, locale)
    return t(f"plans.why.{run.why}", locale) if run.why else ""


def runs_text(runs: Iterable[PlanAnswerRun], locale: str) -> str:
    """The runs, those with the same reason together and the reason once."""
    return _grouped(((run.run, _why(run, locale)) for run in runs), locale)


def split_text(evidence: ExperimentEvidenceData, locale: str) -> str:
    """The data split of ``evidence``; some of its runs may have their value from another one."""
    some = evidence.split and "other_split" in evidence.notes
    return t("points.evidence.split_some", locale, split=evidence.split) if some else evidence.split or ""


def value_text(evidence: ExperimentEvidenceData, run: EvidenceRun, locale: str) -> str:
    """Which value ``run`` has where it is another one than that of ``evidence``: ``accuracy (val)``."""
    if not run.metric:
        return ""
    split = run.split or (t("points.evidence.no_split", locale) if evidence.split else "")
    return t("plans.answer.runs", locale, runs=run.metric, why=split) if split else run.metric


def answer_text(evidence: ExperimentEvidenceData, item: RigorItem, locale: str) -> str:
    """What the plan says about ``item``; empty for an item it does not speak about."""
    answer = evidence.plan.answers.get(item) if evidence.plan is not None else None
    if answer is None:
        return ""
    user = "_user" if answer.reason in _OVERRULED and answer.source == "user" else ""
    other = "lower" if evidence.better == "higher" else "higher"
    return t(
        f"plans.answer.{answer.reason}{user}",
        locale,
        runs=runs_text(answer.runs, locale),
        metric=evidence.metric,
        version=answer.version or 0,
        planned=other if answer.reason == "direction_differs" else evidence.better,
    )


def _left_out(runs: list[PlanLeftOut], locale: str) -> list[str]:
    def why(run: PlanLeftOut) -> str:
        if run.reason == "set_aside":
            return _aside(run.why, run.at, locale)
        return t("plans.why.before_lock", locale) if run.reason == "before_lock" else ""

    out = []
    for key, reasons in (
        ("left_out", ("before_lock", "not_selected")),
        ("set_aside", ("set_aside",)),
        ("not_said", ("not_said",)),
    ):
        if here := [(run.run, why(run)) for run in runs if run.reason in reasons]:
            out.append(t(f"plans.evidence.{key}", locale, runs=_grouped(here, locale)))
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
            "compared_open" if did.dataset_open else "compared",
            runs=_comma(locale).join(did.dataset_open),
            baselines=len(did.baselines),
            baselines_planned=did.baselines_planned,
            datasets=len(did.datasets),
            datasets_planned=did.datasets_planned,
        )
    )
    if did.one_side:
        out.append(tr("one_side", datasets=_comma(locale).join(did.one_side)))
    if did.added_later:
        out.append(tr("added_later", names=_comma(locale).join(did.added_later)))
    if did.dropped_later:
        out.append(tr("dropped_later", names=_comma(locale).join(did.dropped_later)))
    out += _left_out(plan.left_out, locale)
    if plan.still_to_run:
        items = [
            tr(
                "item_on" if item.dataset else "item",
                name=item.name or t("plans.sheet.our_method", locale),
                dataset=item.dataset or "",
                missing=item.wanted - item.got,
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
        if other.looks_percent:
            names = _comma(locale).join(did.baselines) or t("points.evidence.arm.baseline", locale)
            out.append(t("plans.numbers.looks_percent", locale, metric=other.metric, dataset=other.dataset, names=names))
    return [*out, tr("limit")]
