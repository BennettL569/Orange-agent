"""``orange exp plan|edit|lock|check|assign|metric|verdict|export``: the experiment plan of a research point, and the
imported results beside it.

Orange runs nothing of it and writes no scripts: the plan is a document that a person carries out. The rules are in
:mod:`orange_core.plans`; every answer of the server is the same view (:class:`~orange_core.plans.PlanView`).
"""

from __future__ import annotations

import math
import shlex
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from datetime import UTC
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

import typer
import yaml
from rich.markdown import Markdown
from rich.table import Table

from orange_cli import render
from orange_cli.commands import common
from orange_cli.sdk import OrangeApiError
from orange_cli.state import (
    AppState,
    CliError,
    LocalizedCommand,
    LocalizedGroup,
    cli_command,
    get_state,
    label,
    msg,
)

if TYPE_CHECKING:
    from orange_core.plans import PlanContent, PlanView
    from orange_core.plans.comparison import Comparison, ComparisonRun, EvidencePair, Question, RunFolder
    from orange_core.plans.model import PlanValue
    from orange_core.points.model import PlanOpenItem

__all__ = ["after_import", "evidence_hints", "exp_app", "run_line"]

exp_app = typer.Typer(no_args_is_help=True, cls=LocalizedGroup)

#: The fields of a plan in the order of ``contract.yaml``.
_ORDER = (
    "hypothesis", "steps", "metrics", "baselines", "datasets", "seeds", "ablations", "success", "stop", "budget",
    "limits",
)  # fmt: skip
_NEEDED = frozenset({"hypothesis", "metrics", "baselines", "datasets", "seeds", "success", "stop"})
_HINTS = frozenset({"metrics", "seeds", "ablations"})
_BLANK = {"metrics": ("name", "better", "note"), "baselines": ("name", "note"), "datasets": ("name", "note")}
_MAX_NAMED = 10


class Verdict(StrEnum):
    reached = "reached"
    not_reached = "not-reached"
    unclear = "unclear"
    reset = "reset"


# ============================================================================================
# the view as text
# ============================================================================================


def _view(raw: Mapping[str, Any]) -> PlanView:
    from orange_core.plans import PlanView

    return PlanView.model_validate(raw)


def _open(state: AppState, pid: str, *, version: int | None = None) -> tuple[dict[str, Any], PlanView]:
    raw = state.ws_call(state.client().get_plan, common.normalize_id(pid, "P"), version=version)
    return raw, _view(raw)


def _list(texts: Iterable[str]) -> str:
    return msg("points.view.list_separator").join(texts)


def _sentences(*texts: str) -> str:
    return ("" if msg("points.view.list_separator") == "、" else " ").join(filter(None, texts))


def _parts(texts: Iterable[str]) -> str:
    """Like :func:`_list`, for texts that hold commas themselves."""
    return msg("plans.answer.runs_separator").join(texts)


def _time(value: Any) -> str:
    return common.format_local_time(value)


def _field(path: str, plan: Mapping[str, Any]) -> str:
    """``metrics.1.better`` → "Metrics, accuracy: Better when higher or lower"."""
    group, *rest = path.split(".")
    if not path:
        return msg("cli.exp.field.whole")
    text = label(f"plans.field.{group}", group)
    if not rest or not rest[0].isdigit():
        return text
    items, index = plan.get(group), int(rest[0])
    entry = items[index] if isinstance(items, list) and index < len(items) else None
    name = entry.get("name") if isinstance(entry, dict) else None
    named = name if isinstance(name, str) and name.strip() else msg("cli.exp.field.number", n=index + 1)
    item = msg("cli.exp.field.item", group=text, name=named)
    return msg("cli.exp.field.part", item=item, part=label(f"plans.field.{rest[1]}", rest[1])) if rest[1:] else item


def _fields(paths: Sequence[str], plan: PlanContent | None) -> str:
    named = [_field(path, plan.model_dump() if plan else {}) for path in paths]
    return (_parts if any("." in path for path in paths) else _list)(named)


def _item_text(kind: str | None, name: str) -> str:
    """What a run or a line of the plan is."""
    if kind in ("method", "ablation"):
        return msg(f"plans.sheet.{'our_method' if kind == 'method' else 'ablation'}", name=name)
    return name


def _open_item(item: PlanOpenItem) -> str:
    key = "plans.evidence.item_on" if item.dataset else "plans.evidence.item"
    name = _item_text(item.kind, item.name)
    open_ = item.wanted - item.got
    return msg(key, name=name, dataset=item.dataset or "", missing=open_, got=item.got, wanted=item.wanted)


def _progress_text(got: int, wanted: int, to_run: Sequence[PlanOpenItem]) -> str:
    """How many planned results are in, and what is still to run."""
    if not to_run:
        return msg("plans.compare.all_in")
    items, more = [_open_item(item) for item in to_run[:_MAX_NAMED]], len(to_run) - _MAX_NAMED
    if more > 0:
        items.append(msg("plans.compare.more", n=more))
    return msg("plans.compare.progress", got=got, wanted=wanted, items=_parts(items))


def _value(name: str, *where: str | None) -> str:
    """``acc (test, CIFAR-100)``."""
    about = _list(filter(None, where))
    return msg("plans.answer.runs", runs=name, why=about) if about else name


def _named_run(source: RunFolder) -> str:
    """The number of a run with what the user knows it by."""
    folder = msg("plans.question.folder", folder=source.folder) if source.folder else None
    return _value(source.run, folder, msg("plans.question.label", label=source.label) if source.label else None)


def _question_text(question: Question) -> str:
    return msg(
        f"plans.question.{question.kind}",
        runs=_list(map(_named_run, question.sources)),
        metric=question.metric or "",
        datasets=_list(question.datasets),
    )


def _not_counted(reason: str) -> str:
    """Why runs are no result of the plan."""
    return msg(f"{'plans.why' if reason in ('other_dataset', 'void') else 'points.evidence.run_reason'}.{reason}")


def run_line(raw: ComparisonRun | Mapping[str, Any]) -> tuple[str, str]:
    """What a run is in the plan, and why it is no result of it; with the style of the line."""
    from orange_core.plans.comparison import ComparisonRun

    row = ComparisonRun.model_validate(raw)
    if row.kind in (None, "none"):
        text = msg(f"cli.exp.run_is_{'nothing' if row.kind is None else 'none'}", run=row.run)
    else:
        key = "cli.exp.run_is_on" if row.datasets else "cli.exp.run_is"
        text = msg(key, run=row.run, item=_item_text(row.kind, row.name), datasets=_list(row.datasets))
    if row.not_counted is None:
        return text, "green"
    return msg("cli.exp.run_not_counted", run=text, why=_not_counted(row.not_counted)), "yellow"


def after_import(pid: str, plan: Mapping[str, Any]) -> list[tuple[str, str]]:
    """``plan`` of an import answer as lines with their style: the progress, and what only the user can say."""
    from orange_core.plans.comparison import ComparisonItem, Question

    to_run = [ComparisonItem.model_validate(item) for item in plan["to_run"]]
    questions = [_question_text(Question.model_validate(question)) for question in plan["questions"]]
    out = [(_progress_text(plan["got"], plan["wanted"], to_run), "bold")]
    out += [(text, "yellow") for text in questions]
    key = "cli.exp.questions" if questions else "cli.exp.compare"
    return [*out, (msg(key, id=pid), "dim")]


def _command(*args: str) -> str:
    return shlex.join(["orange", *args])


def _metric_command(pid: str, metric: str, *options: str) -> str:
    """A name such as ``-ELBO`` would be read as an option, unless it stands behind ``--``."""
    named = [*options, "--", metric] if metric.startswith("-") else [metric, *options]
    return _command("exp", "metric", pid, *named)


def _said(view: PlanView, metric: str | None) -> list[PlanValue]:
    """The values that the user called ``metric``."""
    from orange_core.plans.model import norm

    said = next((v.values for name, v in view.values.items() if norm(name) == norm(metric)), None)
    return said if isinstance(said, list) else []


def _words(values: Iterable[PlanValue]) -> str:
    return _list(_value(v.name, v.split, v.dataset) for v in values)


def _how_to_answer(view: PlanView, question: Question) -> list[str]:
    """What can be said, and the command that says it."""
    from orange_core.plans.model import norm

    assert view.current is not None
    plan, out = view.current.plan, []
    if question.kind in ("run_not_said", "dataset_not_said"):
        what = "items" if question.kind == "run_not_said" else "datasets"
        names = ["method", *(i.name for i in (*plan.baselines, *plan.ablations))]
        option = "--as" if what == "items" else "--data"
        out.append(msg("cli.exp.answer", command=_command("exp", "assign", *question.runs, option, "NAME")))
        shown = names if what == "items" else [d.name for d in plan.datasets]
        return [*out, msg(f"cli.exp.answer.{what}", names=_list(shown))]
    if not question.values:  # nothing to choose from; but it may be known that nobody measured it
        out.append(msg(f"plans.question.{'values_taken' if question.taken else 'no_values'}"))
        if question.metric and question.metric not in view.values:
            out.append(msg("cli.exp.answer.none", command=_metric_command(view.point_id, question.metric, "--none")))
        return out
    out.append(msg("plans.question.values", values=_list(_value(v.name, v.split) for v in question.values)))
    names = list(dict.fromkeys(v.name for v in question.values))
    if question.kind == "split_open":
        args = ["--is", names[0] if len(names) == 1 else "NAME", "--split", "SPLIT"]
    else:
        args = ["--is", "NAME"]
    gone = [w for w in _said(view, question.metric) if w.name not in args or w.split]
    if len(question.datasets) < len(plan.datasets):  # an answer without --data replaces those for other datasets too
        args += [part for name in question.datasets for part in ("--data", name)]
        gone = [w for w in gone if norm(w.dataset) in {norm(name) for name in question.datasets}]
    out.append(msg("cli.exp.answer", command=_metric_command(view.point_id, question.metric or "", *args)))
    out.append(msg(f"cli.exp.answer.{'split' if question.kind == 'split_open' else 'metric'}"))
    if question.kind == "split_open" and not all(v.split for v in question.values):
        out.append(msg("cli.exp.answer.no_split"))
    return [*out, msg("cli.exp.answer.replaces", values=_words(gone))] if gone else out


def _how_to_add(view: PlanView, metric: str, datasets: Sequence[str]) -> list[str]:
    """The command that names a further value of ``metric`` and keeps what was said before."""
    from orange_core.plans.model import norm

    def add(words: Sequence[PlanValue], *options: str) -> str:
        also = [part for name in [*dict.fromkeys(w.name for w in words), "NAME"] for part in ("--is", name)]
        return msg("cli.exp.answer", command=_metric_command(view.point_id, metric, *also, *options))

    words, out = _said(view, metric), []
    if not any(w.split or w.dataset for w in words):
        return [add(words)]
    for dataset in datasets:  # with --data, the words for all datasets and for the other ones stay
        here = [w for w in words if w.dataset and norm(w.dataset) == norm(dataset)]
        splits = {w.split for w in here}
        one = ["--split", next(iter(splits)) or ""] if len(splits) == 1 and None not in splits else []
        out.append(add(here, *one, "--data", dataset))
        if len(splits) > 1:
            out.append(msg("cli.exp.answer.replaces", values=_words(here)))
    return out


def _deviations(view: PlanView, found: Comparison) -> list[str]:
    out = []
    for d in found.deviations:
        text = msg(
            f"plans.deviation.{d.kind}",
            runs=_list(d.runs),
            datasets=_list(d.datasets),
            counted="yes" if d.counted else "no",
            metric=d.metric or "",
            version=d.version or 0,
            fields=_fields(d.changed, None),
            reason=d.reason,
        )
        out.append(text)
        if d.kind == "metric_absent" and d.metric and not view.archived:
            out += ["  " + line for line in _how_to_add(view, d.metric, d.datasets)]
    return out


def _aside(found: Comparison, locale: str) -> list[str]:
    """Runs that do not count, with the reason."""
    from orange_core.points.model import PlanAnswerRun
    from orange_core.points.plan_text import runs_text

    out = []
    if found.set_aside:
        runs = [
            PlanAnswerRun(run=r.run, why=r.why)
            if r.why == "before_plan"
            else PlanAnswerRun(run=r.run, why="set_aside", said=r.why, at=r.at)
            for r in found.set_aside
        ]
        out.append(msg("plans.evidence.set_aside", runs=runs_text(runs, locale)))
    if found.not_counted:
        groups: dict[str, list[str]] = {}
        for r in found.not_counted:
            groups.setdefault(r.reason, []).append(r.run)
        parts = [
            msg("plans.answer.runs", runs=_list(ids), why=_not_counted(reason))
            for reason, ids in groups.items()
        ]
        out.append(msg("plans.compare.not_counted", runs=_parts(parts)))
    return out


def _time_lines(found: Comparison, locale: str) -> list[str]:
    from orange_core.points.plan_text import runs_text

    time = found.time
    if time is None:
        return []
    state = msg(f"plans.time.{time.state}")
    about = {"state": state, "locked": _time(time.locked_at)}
    if time.first_run is None or time.first_started_at is None:
        out = [msg("plans.time.no_start", **about)]
    else:
        zoned, at = time.first_check == "zoned", time.first_started_at
        started = _time(at) if zoned else at.astimezone(UTC).strftime("%Y-%m-%d %H:%M")  # as it stands in run.json
        out = [msg("plans.time.first", **about, run=time.first_run, started=started, check=time.first_check or "not_noted")]
    if time.unknown:
        out.append(msg("plans.time.unknown", runs=runs_text(time.unknown, locale)))
    return [*out, msg("plans.evidence.limit")]


def _table(*columns: str) -> Table:
    table = Table(show_header=True, header_style="bold", box=None, pad_edge=False)
    for name in columns:
        table.add_column(msg(f"cli.exp.col.{name}"), overflow="fold")
    return table


def _items_table(found: Comparison) -> Table:
    table = _table("item", "dataset", "results", "runs")
    for item in found.items:
        table.add_row(
            render.cell(_item_text(item.kind, item.name)),
            render.cell(item.dataset or "—"),
            render.cell(f"{item.got}/{item.wanted}"),
            render.cell(_list(item.runs) or "—"),
        )
    return table


def _spread(mean: float, std: float | None) -> str:
    """``3.97900 ± 0.00071``: the mean with as many digits behind the point as its spread."""
    if not std:
        return f"{mean:.4g}" + ("" if std is None else " ± 0")
    places = 1 - math.floor(math.log10(std))
    if places > 6:
        return f"{mean:.4g} ± {std:.2g}"
    return f"{mean:.{max(places, 0)}f} ± {std:.{max(places, 0)}f}"


def _numbers_table(found: Comparison) -> Table | None:
    table = _table("metric", "dataset", "item", "mean", "difference")
    for block in found.numbers:
        if not block.open and not any(row.n for row in block.rows):
            continue
        for row in block.rows:
            mean = "—" if row.mean is None else f"{_spread(row.mean, row.std)} ({row.n})"
            table.add_row(
                render.cell(msg("plans.answer.runs", runs=block.metric, why=msg(f"plans.sheet.{block.better}"))),
                render.cell(block.dataset),
                render.cell(_item_text(row.kind, row.name)),
                render.cell(mean),
                render.cell("" if row.kind == "method" else "—" if row.difference is None else f"{row.difference:+.3g}"),
            )
    return table if table.rows else None


def _numbers_notes(view: PlanView, found: Comparison) -> list[str]:
    """Why a number is not there, and where two sides look like a fraction and a percentage."""
    out = []
    for block in found.numbers:
        about = {"metric": block.metric, "dataset": block.dataset}
        if block.open:
            out.append(msg(f"plans.numbers.{block.open}", **about, runs=_list(block.open_runs)))
        if block.open == "dataset_open" and not view.archived:
            args = [part for name in dict.fromkeys(v.name for v in block.open_values) for part in ("--is", name)]
            splits = {v.split for v in block.open_values}
            if len(splits) == 1 and (split := splits.pop()):
                args += ["--split", split]
            command = _metric_command(view.point_id, block.metric, *args, "--data", block.dataset)
            out.append("  " + msg("cli.exp.answer.dataset", dataset=block.dataset, command=command))
        if names := [row.name for row in block.rows if row.looks_percent]:
            out.append(msg("plans.numbers.looks_percent", **about, names=_list(names)))
    return out


def _evidence_command(pid: str, pair: EvidencePair) -> str:
    args = ["--metric", pair.metric, "--better", pair.better]
    args += ["--method", ",".join(pair.method), "--baseline", ",".join(pair.baseline)]
    if pair.ablation:
        args += ["--ablation", ",".join(pair.ablation)]
    if pair.split is not None:
        args += ["--split", pair.split]
    return _command("point", "evidence", pid, *args)


def _pairs_text(pairs: Mapping[str, EvidencePair]) -> str:
    """What the commands for ``pairs`` (by metric) compare with; the metrics only where that differs."""
    named = {metric: _value(pair.planned_baseline, pair.dataset) for metric, pair in pairs.items()}
    if len(set(named.values())) == 1:
        return next(iter(named.values()))
    return _parts(msg("cli.exp.field.part", item=metric, part=text) for metric, text in named.items())


def evidence_hints(pid: str, evidence: Mapping[str, Any]) -> list[str]:
    """The ways out of an answer of the plan that is open, or that the user knows better, as commands."""
    from orange_core.plans.rules import NOTE_COUNTS
    from orange_core.points.model import ExperimentEvidence

    if not evidence.get("plan"):
        return []
    found = ExperimentEvidence.model_validate(evidence)
    assert found.plan is not None
    answers, out = found.plan.answers, []
    reasons = {answer.reason for answer in answers.values()}
    if reasons & {"name_open", "split_open", "runs_not_in_plan"}:
        out.append(msg("cli.exp.evidence_open", id=pid))
    if "metric_not_in_plan" in reasons:
        names = list(dict.fromkeys(other.metric for other in found.plan.other_metrics))
        said = ["--is", found.metric, *(["--split", found.split] if found.split else [])]
        command = _metric_command(pid, names[0] if len(names) == 1 else "NAME", *said)
        out.append(msg("cli.exp.evidence_metric", metric=found.metric, command=command))
        if len(names) > 1:
            out.append(msg("cli.exp.answer.datasets", names=_list(names)))
    firm = [item.value for item, a in answers.items() if a.source == "plan" and a.answer == "no" and a.reason in NOTE_COUNTS]
    if firm:
        options = [part for item in firm for part in ("--rigor", f"{item}=yes", "--note", f"{item}=TEXT")]
        out.append(msg("cli.exp.evidence_note", options=shlex.join(options)))
    return out


def _target_line(raw: Mapping[str, Any], plan: PlanContent) -> str:
    """What the target venue expects of evidence and the plan does not provide for; empty when it does."""
    target = raw.get("target")
    if not isinstance(target, dict):
        return ""
    seeds = plan.seeds if isinstance(plan.seeds, int) else 1 if plan.seeds else None
    few = seeds is not None and seeds < int(target.get("min_seeds") or 1)
    bare = bool(target.get("ablation")) and not plan.ablations
    if not few and not bare:
        return ""
    expects = msg(
        "plans.target.expects",
        name=target.get("name"),
        e=target.get("E_min"),
        seeds=target.get("min_seeds"),
        ablation="yes" if target.get("ablation") else "no",
    )
    have = msg("plans.target.seeds", seeds=seeds if isinstance(plan.seeds, int) else 0) if few else ""
    return _sentences(expects, have, msg("plans.target.no_ablation") if bare else "")


def _count_line(plan: PlanContent) -> str:
    if not (plan.baselines and plan.datasets and plan.seeds):
        return ""
    methods, datasets, ablations = 1 + len(plan.baselines), len(plan.datasets), len(plan.ablations)
    each = plan.seeds if isinstance(plan.seeds, int) else None
    counts = {"methods": methods, "datasets": datasets, "ablations": ablations}
    total = methods * datasets * (each or 1) + ablations
    return msg("plans.count" if each else "plans.count_fixed", total=total, seeds=each or 1, **counts)


def _show_open(state: AppState, raw: Mapping[str, Any], view: PlanView) -> None:
    """What the draft still needs, and what it will take to carry it out."""
    plan = view.draft or view.prefill
    if plan is None:
        return
    for line in (_target_line(raw, plan), _count_line(plan)):
        if line:
            state.text(line)
    if view.archived:
        return
    if view.missing:
        state.text(msg("cli.exp.needed", fields=_fields(view.missing, plan)), style="yellow")
        state.text(msg("cli.exp.edit_hint", id=view.point_id), style="dim")
    else:
        state.text(msg("cli.exp.ready", id=view.point_id), style="green")


def _show_file(state: AppState, view: PlanView) -> None:
    if view.current is not None and view.current.file != "ok":
        state.text(msg(f"plans.file.{view.current.file}", path=view.current.path), style="yellow")


def _show_archived(state: AppState, view: PlanView) -> None:
    if view.archived:
        state.text(msg("plans.note.archived"), style="yellow")


def _writable(view: PlanView) -> None:
    """Say it before the user writes a text or reads a question."""
    if view.archived:
        raise CliError("plan.point_archived", "the point is archived", details={"point_id": view.point_id})


def _markdown(state: AppState, text: str) -> None:
    if state.console.is_terminal:
        state.print(Markdown(text))
    else:
        state.text(text)


# ============================================================================================
# the draft as YAML
# ============================================================================================


class _Dumper(yaml.SafeDumper):
    """Open fields stay empty, texts of several lines are blocks."""


_Dumper.add_representer(type(None), lambda d, _: d.represent_scalar("tag:yaml.org,2002:null", ""))
_Dumper.add_representer(
    str, lambda d, v: d.represent_scalar("tag:yaml.org,2002:str", v, style="|" if "\n" in v else None)
)


def draft_text(view: PlanView) -> str:
    """The draft (else what the card says, else the version in force) to edit, every field with its name."""
    plan = view.draft or view.prefill or (view.current.plan if view.current else None)
    values = plan.model_dump(mode="json") if plan else {}
    head = [msg("cli.exp.edit.head", id=view.point_id), msg("plans.never_runs")]
    if view.missing:
        head.append(msg("cli.exp.needed", fields=_fields(view.missing, plan)))
    if view.prefill_from:
        head.append(msg("cli.exp.edit.from_card", fields=_fields(view.prefill_from, None)))
    if view.prefill_cut:
        head.append(msg("cli.exp.cut", fields=_fields(view.prefill_cut, None)))
    # A control character pasted into a name would make the whole file unreadable, even in a comment.
    parts = ["".join(f"# {''.join(c if c.isprintable() else ' ' for c in line)}\n" for line in head)]
    for name in _ORDER:
        value = values.get(name)
        if isinstance(value, list):
            value = [{k: v or None for k, v in item.items()} for item in value]
            value = value or ([dict.fromkeys(_BLANK[name])] if name in _BLANK else None)
        need = msg("cli.exp.edit.required" if name in _NEEDED else "cli.exp.edit.optional")
        comment = msg("cli.exp.edit.field", field=msg(f"plans.field.{name}"), need=need)
        if name in _HINTS:
            comment += f" {msg(f'cli.exp.edit.hint.{name}')}"
        body = yaml.dump({name: value or None}, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=120)
        parts.append(f"# {comment}\n{body}")
    return "\n".join(parts)


def _read_draft(text: str, locale: str) -> dict[str, Any]:
    """The plan that ``text`` says. Entries left blank are not there, and the lines that Orange writes into
    ``contract.yaml`` may stay. Raises :class:`CliError` with ``details.errors``, each with its ``where`` and
    ``message``."""
    from orange_core.plans import PlanContent
    from orange_core.plans.errors import PlanInvalid
    from orange_core.plans.files import Contract
    from orange_core.plans.model import parse_plan
    from orange_core.venues.reader import ProfileReadError, field_error_text, strict_load

    def refuse(errors: Iterable[dict[str, Any]], doc: Mapping[str, Any]) -> CliError:
        worded = [{"where": _field(e["field"], doc), "message": _problem(e), **e} for e in errors]
        return CliError("plan.invalid", "the draft needs a correction", details={"errors": worded})

    try:
        doc = strict_load(text)
    except ProfileReadError as exc:
        unread = ({"field": "", "code": e.code, "message": field_error_text(e, locale)} for e in exc.errors)
        raise refuse(unread, {}) from None
    if not isinstance(doc, dict):
        raise refuse([{"field": "", "code": "not_mapping"}], {})
    if "schema_version" in doc:
        doc = {k: v for k, v in doc.items() if k in PlanContent.model_fields or k not in Contract.model_fields}

    def blank(item: Any) -> bool:
        return item is None or (isinstance(item, dict) and all(v in (None, "") for v in item.values()))

    doc = {
        str(key): [item for item in value if not blank(item)] if isinstance(value, list) else value
        for key, value in doc.items()
        if value is not None
    }
    try:
        return parse_plan(doc).model_dump(mode="json")
    except PlanInvalid as exc:
        raise refuse(exc.details["errors"], doc) from None


def _problem(error: Mapping[str, Any]) -> str:
    return label(f"plans.problem.{error.get('code')}", str(error.get("code")), limit=error.get("limit") or 0)


@contextmanager
def _worded(
    state: AppState, said: Mapping[str, Any] | Sequence[Mapping[str, Any]] | str | None = None
) -> Iterator[None]:
    """Say what the server refuses; an entry of ``said`` (by run, or the values of one metric) as the user wrote it."""
    try:
        yield
    except OrangeApiError as exc:
        errors = [dict(error) for error in exc.details.get("errors") or []]
        for error in errors:  # reason, runs.R0004.datasets, values.<metric>.1.name
            entry, field = ["", *str(error.get("field")).split(".")][-2:]
            sent = said.get(entry) if isinstance(said, Mapping) else said[int(entry)] if entry.isdigit() and said else {}
            value = (sent or {}).get(field) if error.get("code") != "too_long" else None
            error["where"] = _list(value) if isinstance(value, list) else value or _field(field, {})
        if not errors:
            raise
        refused = CliError(exc.code, exc.message, details={**exc.details, "errors": errors})
        _show_errors(state, refused)
        raise refused from None


def _show_errors(state: AppState, exc: Exception) -> bool:
    """The entries that need a correction; whether there are any."""
    errors = (getattr(exc, "details", None) or {}).get("errors") or []
    for error in errors:
        where = error.get("where") or _field(str(error.get("field") or ""), {})
        state.note(f"  {where}: {error.get('message') or _problem(error)}", style="red")
    return bool(errors)


# ============================================================================================
# commands
# ============================================================================================

VersionOption = Annotated[int | None, typer.Option("--version", min=1)]


@exp_app.command("plan", cls=LocalizedCommand)
@cli_command
def exp_plan(ctx: typer.Context, pid: Annotated[str, typer.Argument()], version: VersionOption = None) -> None:
    state = get_state(ctx)
    raw, view = _open(state, pid, version=version)

    def show() -> None:
        if view.current is None and view.draft is None:
            state.text(msg("cli.exp.no_plan"), style="yellow")
        sheet = state.ws_call(state.client().export_plan, view.point_id, version=version, locale=state.locale)
        _markdown(state, sheet)
        if view.prefill_cut:
            state.text(msg("cli.exp.cut", fields=_fields(view.prefill_cut, None)), style="yellow")
        _show_file(state, view)
        _show_archived(state, view)
        if view.current is None:
            _show_open(state, raw, view)
            return
        state.text(msg("cli.exp.versions"), style="bold")
        for v in view.versions:
            parts = [msg("cli.exp.version_line", version=v.version, time=_time(v.locked_at))]
            if v.changed:
                parts.append(msg("cli.exp.version_changed", fields=_fields(v.changed, None)))
            if v.reason:
                parts.append(msg("cli.exp.version_reason", reason=" ".join(v.reason.split())))
            state.text("  " + _parts(parts))
        if any(v.clock_back for v in view.versions):
            state.text(msg("plans.note.clock_back"), style="yellow")
        if view.claim_differs:
            state.text(msg("plans.note.claim_differs"), style="yellow")
        if view.draft is not None and not view.archived:
            state.text(msg("cli.exp.has_draft", time=_time(view.draft_saved_at), id=view.point_id))

    state.result(raw, show)


@exp_app.command("edit", cls=LocalizedCommand)
@cli_command
def exp_edit(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    file: Annotated[Path | None, typer.Option("--file", "-f")] = None,
    discard: Annotated[bool, typer.Option("--discard")] = False,
) -> None:
    state = get_state(ctx)
    if file is not None and discard:
        raise typer.BadParameter(msg("cli.exp.edit.one_way"))
    raw, view = _open(state, pid)
    _writable(view)

    def put(plan: dict[str, Any] | None) -> dict[str, Any]:
        return state.ws_call(state.client().save_plan, view.point_id, plan, draft_seq=view.draft_seq)

    def save(text: str) -> dict[str, Any]:
        return put(_read_draft(text, state.locale))

    if discard:
        if view.draft is None:
            state.result(raw, lambda: state.text(msg("cli.exp.edit.no_draft")))
            return
        common.keep_text(state, draft_text(view), prefix="orange-plan-")
        after = put(None)
        state.result(after, lambda: state.text(msg("cli.exp.edit.discarded"), style="green"))
        return
    if file is None:
        after = common.edit_until_saved(
            state, draft_text(view), save, prefix="orange-plan-", show_errors=lambda exc: _show_errors(state, exc)
        )
        if after is None:
            return
    else:
        try:
            text = file.expanduser().read_text(encoding="utf-8")
        except (OSError, UnicodeError) as exc:
            raise CliError("cli.file_unreadable", str(exc), details={"path": str(file)}) from None
        try:
            after = save(text)
        except CliError as exc:
            _show_errors(state, exc)
            raise
    now = _view(after)

    def show() -> None:
        if now.draft is None and now.current is not None:
            state.text(msg("cli.exp.edit.same", version=now.current.version), style="yellow")
            return
        state.text(msg("cli.exp.edit.saved"), style="green")
        _show_open(state, after, now)

    state.result(after, show)


@exp_app.command("lock", cls=LocalizedCommand)
@cli_command
def exp_lock(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    reason: Annotated[str | None, typer.Option("--reason")] = None,
    count_earlier_runs: Annotated[bool, typer.Option("--count-earlier-runs")] = False,
    yes: Annotated[bool, typer.Option("--yes", "-y")] = False,
) -> None:
    from orange_core.plans.model import PlanClaim, changed_fields

    state = get_state(ctx)
    client = state.client()
    _, view = _open(state, pid)
    _writable(view)
    pid, last = view.point_id, view.current
    plan = view.draft or (last.plan if last else view.prefill)
    assert plan is not None
    if view.missing:
        state.note(msg("cli.exp.needed", fields=_fields(view.missing, plan)), style="yellow")
        state.note(msg("cli.exp.edit_hint", id=pid))
        raise CliError("plan.incomplete", "fields are missing", details={"missing": view.missing})
    number, ask = (last.version if last else 0) + 1, not yes and not state.json_output
    changed = []
    if last is not None:
        claim = PlanClaim(hypothesis=view.card.hypothesis, method=view.card.method)
        changed = changed_fields((last.plan, last.claim), (plan, claim))
        if not changed:
            raise CliError("plan.unchanged", "nothing to lock", details={"version": last.version})
        reason = (reason or "").strip()
        if not reason and not ask:
            raise CliError("plan.reason_required", "give --reason")
    if not state.json_output:
        _markdown(state, state.ws_call(client.export_plan, pid, draft=True, locale=state.locale))
        if last is not None:
            fields = _fields(changed, None)
            state.text(msg("cli.exp.lock.changes", version=last.version, fields=fields))
            if started := view.comparison.started if view.comparison else []:
                state.text(msg("plans.lock.runs_before", n=len(started), runs=_list(started)))
    if last is not None and not reason:
        reason = typer.prompt(msg("plans.lock.why")).strip()
    if last is None and view.earlier_runs:
        n = len(view.earlier_runs)
        choices = {"1": msg("plans.lock.leave_out", n=n), "2": msg("plans.lock.count")}
        state.text(msg("cli.exp.lock.earlier", id=pid, n=n, runs=_list(view.earlier_runs)))
        if ask and not count_earlier_runs:
            for key, text in choices.items():
                state.text(f"  {key}  {text}")
            while (chosen := typer.prompt(msg("cli.exp.lock.choose"), default="1").strip()) not in choices:
                pass
            count_earlier_runs = chosen == "2"
        else:
            state.text(choices["2" if count_earlier_runs else "1"])
    question = msg("plans.lock.question", version=number, next=number + 1)
    common.confirm(state, question, yes=yes, aborted_key="cli.exp.lock.aborted")
    with _worded(state):
        after = state.ws_call(
            client.lock_plan,
            pid,
            draft_seq=view.draft_seq,
            plan_seq=view.plan_seq,
            reason=reason or "",
            count_earlier_runs=count_earlier_runs,
        )
    now = _view(after)

    def show() -> None:
        assert now.current is not None
        done = {"id": pid, "version": now.current.version, "time": _time(now.current.locked_at)}
        state.text(msg("cli.exp.lock.done", **done), style="green")
        if now.current.file == "ok":
            state.text(msg("cli.exp.lock.file", path=now.current.path), style="dim")
        _show_file(state, now)
        state.text(msg("cli.exp.lock.next", id=pid), style="dim")

    state.result(after, show)


@exp_app.command("check", cls=LocalizedCommand)
@cli_command
def exp_check(ctx: typer.Context, pid: Annotated[str, typer.Argument()]) -> None:
    state = get_state(ctx)
    raw, view = _open(state, pid)
    pid, plan, found = view.point_id, view.current, view.comparison
    if plan is None:
        raise CliError("plan.not_locked", "nothing is locked", details={"point_id": pid})
    if found is None:
        raise CliError("cli.exp.unreadable", "results/ledger.jsonl cannot be read")

    def show() -> None:
        def block(title: str, lines: Sequence[str]) -> None:
            if lines:
                state.text("\n" + msg(title), style="bold")
                for line in lines:
                    state.text("  " + line)

        state.text(_progress_text(found.got, found.wanted, found.to_run), style="bold")
        state.print(_items_table(found))
        for item in found.items:
            if item.without_seed:
                where = _value(_item_text(item.kind, item.name), item.dataset)
                state.text(msg("plans.compare.no_seed", item=where, n=item.without_seed))
        for line in (*_time_lines(found, state.locale), *_aside(found, state.locale)):
            state.text(line)
        _show_file(state, view)
        _show_archived(state, view)
        if view.claim_differs:
            state.text(msg("plans.note.claim_differs"), style="yellow")
        if view.evidence_since:
            state.text(render.since_line(raw["evidence_since"]), style="yellow")
        block("plans.deviation.title", _deviations(view, found))
        asked = []
        for question in found.questions:
            answers = [] if view.archived else _how_to_answer(view, question)
            asked += [_question_text(question), *("  " + line for line in answers)]
        block("plans.question.title", asked)
        if (numbers := _numbers_table(found)) is not None:
            state.text("\n" + msg("plans.compare.numbers"), style="bold")
            state.print(numbers)
            for line in _numbers_notes(view, found):
                state.text(line)
        if found.got:
            state.text("\n" + msg("cli.exp.success", text=" ".join(plan.plan.success.split())))
            _show_verdict(state, view)
        if view.archived:
            return
        if found.pairs:
            state.text("\n" + msg("cli.exp.evidence"))
            first: dict[str, EvidencePair] = {}
            for pair in found.pairs:
                first.setdefault(pair.planned_metric, pair)
            for pair in first.values():
                state.text("  " + _evidence_command(pid, pair))
            if len(plan.plan.baselines) * len(plan.plan.datasets) > 1:
                state.text(msg("cli.exp.evidence_pair", n=len(first), pairs=_pairs_text(first)), style="dim")
            if len(plan.plan.metrics) > 1:
                state.text(msg("cli.exp.evidence_which"), style="dim")
            state.text(msg("cli.exp.evidence_rest"), style="dim")
            state.text(msg("cli.exp.evidence_one"), style="dim")
        elif not found.runs:
            state.text(msg("cli.exp.lock.next", id=pid), style="dim")

    state.result(raw, show)


def _show_verdict(state: AppState, view: PlanView) -> None:
    said = view.verdict
    if said is None:
        state.text(msg("cli.exp.verdict_line", verdict=msg("plans.verdict.open")))
        if not view.archived:
            state.text(msg("cli.exp.verdict_hint", id=view.point_id), style="dim")
        return
    verdict = msg("plans.verdict.version", verdict=msg(f"plans.verdict.{said.verdict}"), version=said.version)
    state.text(msg("cli.exp.verdict_line", verdict=verdict))
    if said.note:
        state.text("  " + said.note)


def _point_of(state: AppState, runs: Sequence[str]) -> str:
    """The research point that all of ``runs`` belong to."""
    client = state.client()
    owner = {str(e.get("id")): e.get("point_id") for e in state.ws_call(client.list_experiments)}
    points: dict[str, list[str]] = {}
    for rid in runs:
        run = state.ws_call(client.get_run, rid)
        point = run.get("point_id") or owner.get(str(run.get("experiment_id"))) or ""
        points.setdefault(point, []).append(rid)
    if "" in points:
        raise CliError("cli.exp.no_point", "no research point", details={"runs": _list(points[""])})
    if len(points) > 1:
        named = [_value(_list(ids), point) for point, ids in points.items()]
        raise CliError("cli.exp.one_point", "several research points", details={"runs": _list(named)})
    return next(iter(points))


def _as_planned(plan: PlanContent, name: str) -> tuple[str, str]:
    """``(kind, name)`` of what the plan calls ``name``."""
    from orange_core.plans.model import METHOD_KEYS, norm

    if norm(name) in METHOD_KEYS:
        return "method", ""
    for kind, items in (("baseline", plan.baselines), ("ablation", plan.ablations)):
        if found := next((i.name for i in items if norm(i.name) == norm(name)), None):
            return kind, found
    names = _list(["method", *(i.name for i in (*plan.baselines, *plan.ablations))])
    raise CliError("cli.exp.no_item", "not in the plan", details={"name": name, "names": names})


@exp_app.command("assign", cls=LocalizedCommand)
@cli_command
def exp_assign(
    ctx: typer.Context,
    runs: Annotated[list[str], typer.Argument()],
    item: Annotated[str | None, typer.Option("--as")] = None,
    data: Annotated[list[str] | None, typer.Option("--data")] = None,
    not_in_plan: Annotated[bool, typer.Option("--not-in-plan")] = False,
    why: Annotated[str | None, typer.Option("--why")] = None,
    reset: Annotated[bool, typer.Option("--reset")] = False,
) -> None:
    """Without ``--data`` the datasets that the user named before stay while the plan has them; ``--data`` alone keeps
    the item."""
    from orange_core.plans.model import norm

    state = get_state(ctx)
    client = state.client()
    if sum((item is not None or bool(data), not_in_plan, reset)) != 1:
        raise typer.BadParameter(msg("cli.exp.assign.one_way"))
    if why is not None and not not_in_plan:
        raise typer.BadParameter(msg("cli.exp.assign.why_alone"))
    ids = list(dict.fromkeys(common.normalize_id(rid, "R") for rid in runs))
    pid = _point_of(state, ids)
    _, view = _open(state, pid)
    if view.current is None:
        raise CliError("plan.not_locked", "nothing is locked", details={"point_id": pid})
    planned = {norm(d.name) for d in view.current.plan.datasets}
    now = {row.run: row for row in view.comparison.runs} if view.comparison else {}
    said: dict[str, Any] = {}
    if reset:
        said = dict.fromkeys(ids)
    elif not_in_plan:
        said = {rid: {"kind": "none", "why": why or ""} for rid in ids}
    else:
        if item is None:
            unsaid = [rid for rid in ids if rid not in now or now[rid].kind in (None, "none")]
            if unsaid:
                raise CliError("cli.exp.item_first", "say what the runs are", details={"runs": _list(unsaid)})
        for rid in ids:
            kind, name = _as_planned(view.current.plan, item) if item is not None else (now[rid].kind, now[rid].name)
            before = [d for d in (view.runs[rid].datasets if rid in view.runs else None) or [] if norm(d) in planned]
            said[rid] = {"kind": kind, "name": name, "datasets": data or before or None}
    with _worded(state, said):
        after = state.ws_call(client.match_plan, pid, plan_seq=view.plan_seq, runs=said)
    found = _view(after).comparison

    def show() -> None:
        if found is None:
            return
        for row in found.runs:
            if row.run in said:
                text, style = run_line(row)
                state.text(text, style=style)
        state.text(_progress_text(found.got, found.wanted, found.to_run))
        for question in found.questions:
            state.text(_question_text(question), style="yellow")
        if found.questions:
            state.text(msg("cli.exp.questions", id=pid), style="dim")
        if after.get("evidence_since"):
            state.text(render.since_line(after["evidence_since"]), style="yellow")

    state.result(after, show)


@exp_app.command("metric", cls=LocalizedCommand)
@cli_command
def exp_metric(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    metric: Annotated[str, typer.Argument()],
    values: Annotated[list[str] | None, typer.Option("--is")] = None,
    split: Annotated[str | None, typer.Option("--split")] = None,
    data: Annotated[list[str] | None, typer.Option("--data")] = None,
    not_measured: Annotated[bool, typer.Option("--none")] = False,
    reset: Annotated[bool, typer.Option("--reset")] = False,
) -> None:
    """An answer replaces the one before; with ``--data`` only for these datasets."""
    from orange_core.plans.model import norm

    state = get_state(ctx)
    client = state.client()
    if sum((bool(values), not_measured, reset)) != 1 or ((split is not None or data) and not values):
        raise typer.BadParameter(msg("cli.exp.metric.one_way"))
    _, view = _open(state, pid)
    pid, said, kept, before = view.point_id, None, [], _said(view, metric)
    if not_measured:
        said = "not_measured"
    elif values:
        if data:
            here = set(map(norm, data))
            kept = [v.model_dump(mode="json") for v in before if v.dataset is None or norm(v.dataset) not in here]
        new = [{"name": name, "split": split, "dataset": where} for where in data or [None] for name in values]
        said = [*kept, *(v for v in new if v not in kept)]
    try:
        with _worded(state, said):
            after = state.ws_call(client.match_plan, pid, plan_seq=view.plan_seq, values={metric: said})
    except OrangeApiError as exc:
        if exc.code != "plan.metric_unknown" or view.current is None:
            raise
        names = _list(m.name for m in view.current.plan.metrics)
        raise CliError("cli.exp.no_metric", "not in the plan", details={"name": metric, "names": names}) from None
    except CliError as exc:
        if any(str(e.get("code")).endswith("not_in_results") for e in exc.details.get("errors") or []):
            there = {(str(e.get("name")), e.get("split") or "") for e in state.ws_call(client.list_ledger, point=pid)}
            names = _list(_value(name, where) for name, where in sorted(there))
            state.note("  " + msg("cli.exp.metric.in_results", id=pid, names=names))
        raise
    now = _view(after)

    def show() -> None:
        found = next(((name, v.values) for name, v in now.values.items() if norm(name) == norm(metric)), None)
        if found is None:
            state.text(msg("cli.exp.metric.forgotten", metric=metric), style="green")
        elif isinstance(found[1], list):
            words, tables = _words(found[1]), now.comparison.numbers if now.comparison else []
            if any(table.by_name for table in tables if norm(table.metric) == norm(metric)):
                words = msg("plans.values.also_by_name", values=words)
            state.text(msg("cli.exp.metric.said", metric=found[0], values=words), style="green")
        else:
            state.text(msg("cli.exp.metric.said_none", metric=found[0]), style="green")
        now_said = said if isinstance(said, list) else []
        if said is not None and (gone := [v for v in before if v.model_dump(mode="json") not in now_said]):
            state.text(msg("cli.exp.metric.replaced", values=_words(gone)), style="yellow")
        if any(v["dataset"] is None for v in kept):
            state.text(msg("cli.exp.metric.both"), style="yellow")
        if now.comparison is None:
            state.text(msg("plans.compare.unreadable"), style="yellow")
        for question in now.comparison.questions if now.comparison else ():
            if question.metric and norm(question.metric) == norm(metric):
                state.text(_question_text(question), style="yellow")
                for line in _how_to_answer(now, question):
                    state.text("  " + line)
        if after.get("evidence_since"):
            state.text(render.since_line(after["evidence_since"]), style="yellow")

    state.result(after, show)


@exp_app.command("verdict", cls=LocalizedCommand)
@cli_command
def exp_verdict(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    verdict: Annotated[Verdict, typer.Argument()],
    note: Annotated[str | None, typer.Option("--note")] = None,
) -> None:
    state = get_state(ctx)
    said = None if verdict is Verdict.reset else verdict.value.replace("-", "_")
    with _worded(state):
        after = state.ws_call(state.client().judge_plan, common.normalize_id(pid, "P"), said, note=note or "")
    now = _view(after)

    def show() -> None:
        if now.verdict is None:
            state.text(msg("cli.exp.verdict.reset"), style="green")
            return
        word = msg(f"plans.verdict.{now.verdict.verdict}")
        state.text(msg("cli.exp.verdict.saved", version=now.verdict.version, verdict=word), style="green")

    state.result(after, show)


@exp_app.command("export", cls=LocalizedCommand)
@cli_command
def exp_export(
    ctx: typer.Context,
    pid: Annotated[str, typer.Argument()],
    output: Annotated[str | None, typer.Option("--output", "-o")] = None,
    version: VersionOption = None,
) -> None:
    state = get_state(ctx)
    _, view = _open(state, pid, version=version)
    text = state.ws_call(state.client().export_plan, view.point_id, version=version, locale=state.locale)
    if output == "-":
        typer.echo(text, nl=False)
        return
    which = f"v{view.current.version}" if view.current else "draft"
    path = Path(output).expanduser() if output else Path(f"{view.point_id}-plan-{which}.md")
    try:
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(text)
    except FileExistsError:
        raise CliError("cli.exp.exists", "the file exists", details={"path": str(path)}) from None
    except OSError as exc:
        raise CliError("cli.exp.cannot_write", str(exc), details={"path": str(path)}) from None
    state.result({"path": str(path)}, lambda: state.text(msg("cli.exp.exported", path=str(path)), style="green"))
