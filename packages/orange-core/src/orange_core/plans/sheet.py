"""The plan as a sheet to read, print or hand to somebody who has no Orange (Markdown).

What the user wrote is plain text: it is escaped so that every Markdown reader, the terminal included, shows it as it
was written, ``latency<baseline and accuracy>0.9`` and ``a*b*c`` as well, and line by line.
"""

from __future__ import annotations

import json
import re

from orange_core.i18n import t
from orange_core.plans.events import PlanVersion
from orange_core.plans.model import NO_RANDOMNESS, PlanClaim, PlanContent, PlannedItem, card_hypothesis

__all__ = ["render_sheet"]

_MAX_BOXES = 10

#: What a Markdown reader would take for more than text. ``_`` inside a word, ``5 < 6``, ``R&D`` and ``[DEMO]`` are just
#: text; a link needs the ``]`` directly before what it links to.
_INLINE = re.compile(
    r"""\\(?=[!-/:-@\[-`{-~]|$)  # a backslash that escapes something, or breaks the line
    | [*`|]
    | \](?=[(\[:])
    | (?<![^\W_])_ | _(?![^\W_])
    | <(?=[A-Za-z/!?])
    | &(?=\#?\w+;)
    | (?<=\S)~
    | (?<=\s)\#(?=\#*$)
    """,
    re.VERBOSE,
)
#: What would make a line a heading, a quote, a list, a check box, a rule or a table.
_BLOCK = re.compile(r"^(?:(?=\#{1,6}(?:\s|$)|>|[-+](?:\s|$)|\[[ xX]\](?:\s|$)|[-=:| ]+$)|\d{1,9}(?=[.)](?:\s|$)))")
#: Characters that move the cursor of a terminal or change the order of the text on the screen.
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069]")


def _plain(line: str) -> str:
    return _BLOCK.sub(r"\g<0>\\", _INLINE.sub(r"\\\g<0>", line))


def _line(text: str) -> str:
    """``text`` as plain text in one line."""
    return _plain(" ".join(text.split()))


def _lines(text: str) -> str:
    """``text`` as plain text that keeps its lines and their indentation."""
    out = []
    for line in text.split("\n"):
        words = line.strip()
        out.append("\u00a0" * (len(line) - len(line.lstrip())) + _plain(words) if words else "")
    return re.sub(r"(?<=[^\n])\n(?=[^\n])", "  \n", "\n".join(out))


def _code(text: str) -> str:
    """``text`` as inline code, whatever it holds."""
    fence = "`" * (max((len(run) for run in re.findall(r"`+", text)), default=0) + 1)
    pad = " " if fence != "`" else ""
    return f"{fence}{pad}{text}{pad}{fence}"


def _quoted(text: str) -> str:
    """A string literal that Python and JSON read alike."""
    return json.dumps(text, ensure_ascii=False)


def _call(plan: str, dataset: str = "") -> str:
    """The call that hands in a run, for a cell of a table."""
    data = f", dataset={_quoted(dataset)}" if dataset else ""
    return _code(f"write_run_json(..., plan={_quoted(plan)}{data})").replace("|", "\\|")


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
        return (_line(item.name) or tr("open")) + (f" ({_line(item.note)})" if item.note and first else "")

    lines = [f"# {tr('title', title=_line(title))}", ""]
    lines.append(f"- {tr('point', point=point)}")
    if version is None:
        lines.append(f"- **{tr('draft')}**")
    else:
        locked = version.locked_at.astimezone().isoformat(" ", "minutes")
        lines.append(f"- {tr('version', version=version.version)}")
        lines.append(f"- {tr('locked', time=f'{locked[:16]} (UTC{locked[16:]})')}")
        if version.reason:
            lines.append(f"- {tr('reason', reason=_line(version.reason))}")
        file = f"contract-v{version.version}.yaml"  # contract.yaml holds the version in force, which may be another
        lines.append(f"- {tr('checksum', file=file, sha256=f'`{version.sha256}`')}")
    lines.append("")
    lines += section("hypothesis", _lines(plan.hypothesis), needed=True)
    lines += section("card_hypothesis", _lines(card_hypothesis(plan, claim)))
    lines += section("method", _lines(claim.method))
    lines += section("steps", _lines(plan.steps))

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
    only = plan.datasets[0] if len(plan.datasets) == 1 else None
    for item in plan.ablations:
        what, data = tr("ablation", name=named(item, seen)), named(only, seen) if only else tr("any_dataset")
        lines.append(f"| {what} | {data} | [ ] | {_call(item.name, only.name if only else '')} |")
    lines.append("")

    metrics = [
        "- "
        + tr(
            "metric_note" if m.note else "metric",
            name=_line(m.name) or tr("open"),
            better=tr(m.better) if m.better else tr("open"),
            note=_line(m.note),
        )
        for m in plan.metrics
    ]
    lines += section("metrics", "\n".join(metrics), needed=True)
    lines += section("success", _lines(plan.success), needed=True)
    lines += section("stop", _lines(plan.stop), needed=True)
    lines += section("budget", _lines(plan.budget))
    lines += section("limits", _lines(plan.limits))

    labels = {"plan": "method", **({"dataset": plan.datasets[0].name} if plan.datasets else {})}
    run = {} if fixed else {"seed": 1}
    run |= {"started_at": "2027-01-02T09:00:00+08:00", "exit_code": 0, "labels": labels}
    values = {m.name or "...": n + 0.5 for n, m in enumerate(plan.metrics, start=1)} or {"...": 1.5}
    lines += [f"## {tr('hand_in')}", "", tr("hand_in_text"), ""]
    lines += [f"- `{file}`: {_code(json.dumps(data, ensure_ascii=False))}" for file, data in (("run.json", run), ("metrics.json", values))]
    lines += ["", tr("hand_in_plan"), ""]
    joined = [d.name for d in plan.datasets if not re.search("[,;，；、]", d.name)][:2]
    if len(joined) == 2:  # a name that holds a separator is not found in a list
        label = json.dumps({"dataset": "; ".join(joined)}, ensure_ascii=False)[1:-1]
        lines += [tr("hand_in_several", label=_code(label)), ""]
    lines += [tr("hand_in_function"), ""]
    lines += [f"## {tr('changes')}", "", f"| {tr('date')} | {tr('what')} | {tr('why')} |", "|---|---|---|"]
    lines += ["| | | |"] * 4 + ["", tr("changes_text"), ""]
    return _CONTROL.sub("\ufffd", "\n".join(lines))
