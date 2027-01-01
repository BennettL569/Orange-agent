"""The plan as a sheet to read, print or hand to somebody who has no Orange (Markdown)."""

from __future__ import annotations

import json
import re

from orange_core.i18n import t
from orange_core.plans.events import PlanVersion
from orange_core.plans.model import NO_RANDOMNESS, PlanClaim, PlanContent, PlannedItem, card_hypothesis

__all__ = ["render_sheet"]

_MAX_BOXES = 10


def _cell(text: str) -> str:
    return " ".join(re.sub(r"(\\*)\|", r"\1\1\\|", text).split())


def _code(text: str) -> str:
    """``text`` as inline code inside a table, whatever it holds."""
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if fence != "`" else ""
    return f"{fence}{pad}{text}{pad}{fence}".replace("|", "\\|")


def _quoted(text: str) -> str:
    """A string literal that Python and JSON read alike."""
    return json.dumps(text, ensure_ascii=False)


def _call(plan: str, dataset: str = "") -> str:
    data = f", dataset={_quoted(dataset)}" if dataset else ""
    return _code(f"write_run_json(..., plan={_quoted(plan)}{data})")


def render_sheet(
    plan: PlanContent, *, point: str, title: str, claim: PlanClaim, version: PlanVersion | None, locale: str
) -> str:
    """The sheet of ``version``, or of a draft (``version=None``), which says so and shows what is still open."""

    def tr(key: str, **args: object) -> str:
        return t(f"plans.sheet.{key}", locale, **args)

    def section(name: str, text: str, *, needed: bool = False) -> list[str]:
        if not text and not (needed and version is None):
            return []
        return [f"## {t(f'plans.field.{name}', locale)}", "", text or tr("open"), ""]

    def named(item: PlannedItem, seen: set[int]) -> str:
        """The name, with the note the first time."""
        first = id(item) not in seen
        seen.add(id(item))
        return _cell(item.name or tr("open")) + (f" ({_cell(item.note)})" if item.note and first else "")

    lines = [f"# {tr('title', title=' '.join(title.split()))}", ""]
    lines.append(f"- {tr('point', point=point)}")
    if version is None:
        lines.append(f"- **{tr('draft')}**")
    else:
        locked = version.locked_at.astimezone().isoformat(" ", "minutes")
        lines.append(f"- {tr('version', version=version.version)}")
        lines.append(f"- {tr('locked', time=f'{locked[:16]} (UTC{locked[16:]})')}")
        if version.reason:
            lines.append(f"- {tr('reason', reason=' '.join(version.reason.split()))}")
        file = f"contract-v{version.version}.yaml"  # contract.yaml holds the version in force, which may be another
        lines.append(f"- {tr('checksum', file=file, sha256=f'`{version.sha256}`')}")
    lines.append("")
    lines += section("hypothesis", plan.hypothesis, needed=True)
    lines += section("card_hypothesis", card_hypothesis(plan, claim))
    lines += section("method", claim.method)
    lines += section("steps", plan.steps)

    comma = "、" if locale.lower().startswith("zh") else ", "
    fixed = plan.seeds == NO_RANDOMNESS
    seeds = plan.seeds if isinstance(plan.seeds, int) else 1
    boxes = " ".join(["[ ]"] * seeds) if seeds <= _MAX_BOXES else f"{seeds} × [ ]"
    numbers = [*range(1, seeds + 1)] if seeds <= _MAX_BOXES else [1, 2, "...", seeds]
    rule = tr("one_run") if fixed else tr("same_seeds", seeds=comma.join(map(str, numbers))) if plan.seeds else tr("open")
    lines += [f"## {tr('what_to_run')}", "", rule, ""]
    head = ["", t("plans.field.datasets", locale), tr("done" if fixed else "seeds"), tr("in_your_script")]
    lines += [f"| {' | '.join(head)} |", "|---|---|---|---|"]
    seen: set[int] = set()
    for item in (None, *plan.baselines):
        for data in plan.datasets or [PlannedItem()]:
            what = tr("our_method") if item is None else named(item, seen)
            call = _call("method" if item is None else item.name, data.name)
            lines.append(f"| {what} | {named(data, seen)} | {boxes} | {call} |")
    for item in plan.ablations:
        what = tr("ablation", name=named(item, seen))
        lines.append(f"| {what} | {tr('any_dataset')} | [ ] | {_call(item.name)} |")
    lines.append("")

    metrics = [
        "- "
        + tr(
            "metric_note" if m.note else "metric",
            name=m.name or tr("open"),
            better=tr(m.better) if m.better else tr("open"),
            note=" ".join(m.note.split()),
        )
        for m in plan.metrics
    ]
    lines += section("metrics", "\n".join(metrics), needed=True)
    lines += section("success", plan.success, needed=True)
    lines += section("stop", plan.stop, needed=True)
    lines += section("budget", plan.budget)
    lines += section("limits", plan.limits)

    labels = {"plan": "method", **({"dataset": plan.datasets[0].name} if plan.datasets else {})}
    lines += [f"## {tr('hand_in')}", ""]
    lines += [tr("hand_in_text", labels=_code(f'"labels": {json.dumps(labels, ensure_ascii=False)}')), ""]
    lines += [f"## {tr('changes')}", "", f"| {tr('date')} | {tr('what')} | {tr('why')} |", "|---|---|---|"]
    lines += ["| | | |"] * 4 + ["", tr("changes_text"), ""]
    return "\n".join(lines)
