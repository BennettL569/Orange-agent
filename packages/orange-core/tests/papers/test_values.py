"""orange-values.tex: which runs, stable keys, formatting stored with the key, determinism."""

from __future__ import annotations

import json
from typing import Any

import pytest
from orange_core.errors import ReadOnlyWorkspace
from orange_core.experiments import ExperimentService
from orange_core.papers import PaperService
from orange_core.papers.model import PaperToml, ValueFormat
from orange_core.papers.values import collect_values, format_number, render_values_tex, select_runs, slug_part
from orange_core.workspace import Workspace


def _toml(**kwargs: Any) -> PaperToml:
    return PaperToml(id="W0001", title="T", **kwargs)


def test_run_selection_rule(workspace: Workspace, paper_ws: dict[str, Any]) -> None:
    runs = ExperimentService(workspace).list_runs()
    chosen, excluded = select_runs(_toml(points=[paper_ws["point"]]), runs)
    assert [r.id for r in chosen] == [paper_ws["for_paper"]]
    assert {(e["run"], e["reason"]) for e in excluded} == {
        (paper_ws["unmarked"], "not_marked"),
        (paper_ws["void"], "void"),
    }
    # listing an unmarked run includes it; a void run stays out even when listed; unknown ids are reported
    toml = _toml(points=[paper_ws["point"]], runs=[paper_ws["unmarked"], paper_ws["void"], "R0099"])
    chosen, excluded = select_runs(toml, runs)
    assert [r.id for r in chosen] == sorted([paper_ws["for_paper"], paper_ws["unmarked"]])
    assert {(e["run"], e["reason"]) for e in excluded} == {(paper_ws["void"], "void"), ("R0099", "not_found")}
    # an experiment links its runs; runs of unrelated experiments are not linked at all
    chosen, excluded = select_runs(_toml(experiments=[paper_ws["other_experiment"]]), runs)
    assert chosen == [] and excluded == [{"run": paper_ws["other"], "reason": "not_marked"}]
    chosen, _ = select_runs(_toml(runs=[paper_ws["other"]]), runs)
    assert [r.id for r in chosen] == [paper_ws["other"]]


def test_keys_and_text(workspace: Workspace, paper_ws: dict[str, Any]) -> None:
    exp = ExperimentService(workspace)
    toml = _toml(
        points=[paper_ws["point"]],
        values={f"{paper_ws['for_paper']}.acc.s3": ValueFormat(scale=100, unit="%", precision=1)},
    )
    result = collect_values(toml, exp.list_runs(), exp.ledger(citable_only=True))
    by_key = result.by_key()
    rid = paper_ws["for_paper"]
    assert set(by_key) == {f"{rid}.acc.s3", f"{rid}.bleu.s3"}
    acc = by_key[f"{rid}.acc.s3"]
    assert (acc.number, acc.unit, acc.text, acc.value) == ("81.3", "\\%", "81.3%", 0.8134)
    bleu = by_key[f"{rid}.bleu.s3"]
    assert bleu.number == "31.5" and bleu.unit == "" and bleu.run_id == rid
    tex = render_values_tex("W0001", result)
    assert f"\\orange@defvalue{{{rid}.acc.s3}}{{81.3}}{{\\%}}" in tex
    assert "\\newcommand*\\ov{}" in tex and "\\PackageError{orange-values}{Unknown value key" in tex
    assert tex == render_values_tex(
        "W0001", collect_values(toml, exp.list_runs(), exp.ledger(citable_only=True))
    )
    assert result.unused_formats == []
    assert collect_values(_toml(values={"R9.x": ValueFormat()}), [], []).unused_formats == ["R9.x"]


def test_keys_stay_stable_when_the_ledger_grows(
    workspace: Workspace, paper_ws: dict[str, Any], make_run: Any
) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="T", points=[paper_ws["point"]])
    first = {v.key: v.entry_id for v in svc.values(paper.id).values}
    make_run("later", {"acc": 0.5, "f1": 0.4}, point_id=paper_ws["point"], mark="for_paper")
    second = {v.key: v.entry_id for v in svc.values(paper.id).values}
    assert all(second[k] == v for k, v in first.items()) and len(second) == len(first) + 2
    folder = workspace.root / paper.dir
    data = json.loads((folder / "values.json").read_text(encoding="utf-8"))
    assert {v["key"] for v in data["values"]} == set(second)
    stamp = (folder / "orange-values.tex").stat().st_mtime_ns
    svc.values(paper.id)  # nothing changed: nothing written
    assert (folder / "orange-values.tex").stat().st_mtime_ns == stamp


@pytest.mark.parametrize(
    ("value", "precision", "tex", "plain"),
    [
        (3.0, None, "3", "3"),
        (0.81345, None, "0.8134", "0.8134"),  # half-even at 4 decimals
        (0.1 + 0.2, None, "0.3", "0.3"),
        (31.5, 2, "31.50", "31.50"),
        (-0.25, None, "\\ensuremath{-}0.25", "-0.25"),
        (0.0000123, None, "\\ensuremath{1.23\\times 10^{-5}}", "1.23e-5"),
        (1234567.0, None, "1234567", "1234567"),
    ],
)
def test_number_formatting(value: float, precision: int | None, tex: str, plain: str) -> None:
    assert format_number(value, precision) == (tex, plain)


def test_slugs() -> None:
    assert slug_part("val/acc@1") == "val-acc-1"
    assert slug_part("BLEU") == "bleu"
    zh = slug_part("准确率")
    assert zh.startswith("m") and len(zh) == 9 and zh == slug_part("准确率")


def test_read_only_values_write_refused(workspace: Workspace) -> None:
    svc = PaperService(workspace)
    paper = svc.create(title="T")
    folder = workspace.root / paper.dir
    workspace.read_only = True
    workspace.events.read_only = True
    stamp = (folder / "orange-values.tex").stat().st_mtime_ns
    with pytest.raises(ReadOnlyWorkspace):
        svc.values(paper.id)
    assert (folder / "orange-values.tex").stat().st_mtime_ns == stamp
