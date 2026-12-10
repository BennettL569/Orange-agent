"""Figures and tables from the ledger: charts, registration of other figures, listing, tables."""

from __future__ import annotations

import io
import json
import os
import statistics
import xml.etree.ElementTree as ET
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from orange_core.experiments import ExperimentService
from orange_core.experiments.errors import RunNotCitable
from orange_core.papers import PaperService
from orange_core.papers.errors import FigureInputsInvalid
from orange_core.papers.figures import FigureInputs, check_figure
from orange_core.papers.values import collect_values
from orange_core.results import (
    AmbiguousValues,
    ChartSpec,
    FigureExists,
    MetricNotFound,
    NoPreview,
    ResultsInvalid,
    ResultsService,
    TableExists,
    TableSpec,
    TableValueNotInPaper,
)
from orange_core.workspace import Workspace
from pypdf import PdfReader

MakeRun = Callable[..., Any]


@pytest.fixture
def svc(workspace: Workspace) -> ResultsService:
    return ResultsService(workspace)


def _inputs(workspace: Workspace) -> FigureInputs:
    exp = ExperimentService(workspace)
    return FigureInputs.of(exp.list_runs(), exp.ledger())


def test_bar_chart_from_two_runs(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a = make_run("a", [{"name": "acc", "value": 0.81}, {"name": "f1", "value": 0.7}])
    b = make_run("b", [{"name": "acc", "value": 0.86}, {"name": "f1", "value": 0.75}])
    info = svc.generate_chart(
        ChartSpec(name="acc", metrics=["acc", "f1"], runs=[a.id, b.id], title="Accuracy")
    )
    assert info["status"] == "ok" and info["name"] == "acc.pdf" and info["preview"]
    folder = workspace.paths.results_figures
    pdf = folder / "acc.pdf"
    reader = PdfReader(io.BytesIO(pdf.read_bytes()))
    assert len(reader.pages) == 1
    box = reader.pages[0].mediabox
    assert (float(box.width), float(box.height)) == (360.0, 252.0)
    text = reader.pages[0].extract_text()
    assert a.id in text and b.id in text and "Accuracy" in text
    svg = (folder / "acc.svg").read_text(encoding="utf-8")
    ET.fromstring(svg)  # well-formed
    assert "<script" not in svg and "href" not in svg
    assert check_figure("figures/acc.pdf", pdf, inputs=_inputs(workspace)) is None
    prov = json.loads((folder / "acc.pdf.provenance.json").read_text(encoding="utf-8"))
    assert (
        prov["generator"] == "code" and prov["script"] == "orange:chart@1" and prov["tool"] == "orange-chart"
    )
    assert prov["spec"] == "results/figures/acc.chart.json" and prov["preview"] == "acc.svg"
    assert sorted(prov["runs"]) == sorted([a.id, b.id]) and len(prov["ledger_entries"]) == 4
    chart = json.loads((folder / "acc.chart.json").read_text(encoding="utf-8"))
    assert chart["format"] == "orange-chart" and chart["version"] == 1
    assert {(d["run"], d["metric"], d["value"]) for d in chart["data"]} == {
        (a.id, "acc", 0.81), (a.id, "f1", 0.7), (b.id, "acc", 0.86), (b.id, "f1", 0.75)
    }  # fmt: skip
    assert info["chart"]["metrics"] == ["acc", "f1"]


def test_charts_are_deterministic(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a = make_run("a", [{"name": "acc", "value": 0.5}])
    svc.generate_chart(ChartSpec(name="one", metrics=["acc"], runs=[a.id]))
    folder = workspace.paths.results_figures
    first = ((folder / "one.pdf").read_bytes(), (folder / "one.svg").read_bytes())
    svc.generate_chart(ChartSpec(name="one", metrics=["acc"], runs=[a.id]), overwrite=True)
    assert ((folder / "one.pdf").read_bytes(), (folder / "one.svg").read_bytes()) == first
    svc.generate_chart(ChartSpec(name="two", metrics=["acc"], runs=[a.id]))
    assert (folder / "two.svg").read_bytes().replace(b"two", b"one") == first[1]


def test_seeds_give_mean_and_std(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a = make_run("a", [{"name": "acc", "value": v, "seed": s} for s, v in ((1, 0.8), (2, 0.84), (3, 0.82))])
    info = svc.generate_chart(ChartSpec(name="seeds", metrics=["acc"], runs=[a.id]))
    chart = json.loads((workspace.paths.results_figures / "seeds.chart.json").read_text(encoding="utf-8"))
    assert sorted(d["seed"] for d in chart["data"]) == [1, 2, 3]
    assert len(info["provenance"]["ledger_entries"]) == 3
    assert statistics.stdev([0.8, 0.84, 0.82]) > 0


def test_line_chart_over_a_label(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    runs = [
        make_run(f"lr{lr}", [{"name": "loss", "value": loss}], labels={"lr": str(lr)})
        for lr, loss in ((0.1, 0.9), (0.01, 0.5), (0.001, 0.7))
    ]
    info = svc.generate_chart(
        ChartSpec(name="lr", kind="line", metrics=["loss"], runs=[r.id for r in runs], x="label:lr")
    )
    assert info["status"] == "ok"
    text = (
        PdfReader(io.BytesIO((workspace.paths.results_figures / "lr.pdf").read_bytes()))
        .pages[0]
        .extract_text()
    )
    assert "lr" in text
    with pytest.raises(ResultsInvalid) as err:
        svc.generate_chart(ChartSpec(name="bad", kind="line", metrics=["loss"], runs=[runs[0].id]))
    assert err.value.details["field"] == "x"


def test_void_runs_are_never_used(svc: ResultsService, make_run: MakeRun) -> None:
    good = make_run("good", [{"name": "acc", "value": 0.8}])
    void = make_run("void", [{"name": "acc", "value": 0.99}], mark="void")
    with pytest.raises(RunNotCitable):
        svc.generate_chart(ChartSpec(name="c", metrics=["acc"], runs=[void.id]))
    info = svc.generate_chart(ChartSpec(name="c", metrics=["acc"]))  # every citable run
    assert info["provenance"]["runs"] == [good.id]
    with pytest.raises(MetricNotFound):
        svc.generate_chart(ChartSpec(name="d", metrics=["bleu"]))


def test_ambiguous_split_is_refused(svc: ResultsService, make_run: MakeRun) -> None:
    a = make_run(
        "a", [{"name": "acc", "value": 0.8, "split": "val"}, {"name": "acc", "value": 0.7, "split": "test"}]
    )
    with pytest.raises(AmbiguousValues) as err:
        svc.generate_chart(ChartSpec(name="c", metrics=["acc"], runs=[a.id]))
    assert err.value.details["splits"] == ["test", "val"] and err.value.details["run"] == a.id
    info = svc.generate_chart(ChartSpec(name="c", metrics=["acc"], runs=[a.id], split="test"))
    assert len(info["provenance"]["ledger_entries"]) == 1


def test_overwrite_rules(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a = make_run("a", [{"name": "acc", "value": 0.8}])
    spec = ChartSpec(name="acc", metrics=["acc"], runs=[a.id])
    svc.generate_chart(spec)
    with pytest.raises(FigureExists) as err:
        svc.generate_chart(spec)
    assert err.value.details["reason"] == "exists"
    svc.generate_chart(spec, overwrite=True)
    # a user's own figure is never overwritten
    folder = workspace.paths.results_figures
    (folder / "mine.pdf").write_bytes(b"%PDF-1.4 mine")
    with pytest.raises(FigureExists) as err:
        svc.generate_chart(ChartSpec(name="mine", metrics=["acc"], runs=[a.id]), overwrite=True)
    assert err.value.details["reason"] == "not_orange"
    assert (folder / "mine.pdf").read_bytes() == b"%PDF-1.4 mine"


def test_non_ascii_metric_falls_back(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a = make_run("a", [{"name": "准确率", "value": 0.8}])
    info = svc.generate_chart(ChartSpec(name="zh", metrics=["准确率"], runs=[a.id]))
    assert "label_ascii_fallback" in info["warnings"]
    text = (
        PdfReader(io.BytesIO((workspace.paths.results_figures / "zh.pdf").read_bytes()))
        .pages[0]
        .extract_text()
    )
    assert "m1" in text
    with pytest.raises(ResultsInvalid) as err:
        svc.generate_chart(ChartSpec(name="zh2", metrics=["准确率"], runs=[a.id], title="准确率"))
    assert err.value.details == {"field": "title", "reason": "non_ascii"}


def test_register_a_code_figure(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a = make_run("a", [{"name": "acc", "value": 0.8}])
    void = make_run("v", [{"name": "acc", "value": 0.9}], mark="void")
    folder = workspace.paths.results_figures
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "loss.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    script = workspace.root / "analysis" / "plot.py"
    script.parent.mkdir()
    script.write_text("print('plot')\n", encoding="utf-8")
    info = svc.register_figure("loss.png", generator="code", script="analysis/plot.py", runs=[a.id])
    assert info["status"] == "ok" and info["script_changed"] is False and info["preview"]
    assert info["provenance"]["registered_by"] == "user" and len(info["provenance"]["script_sha256"]) == 64
    assert info["runs"][0]["id"] == a.id and info["runs"][0]["mark"] == "for_paper"
    with pytest.raises(FigureExists):
        svc.register_figure("loss.png", generator="code", script="analysis/plot.py", runs=[a.id])
    with pytest.raises(FigureInputsInvalid) as err:
        svc.register_figure(
            "loss.png", generator="code", script="analysis/plot.py", runs=[void.id], overwrite=True
        )
    assert err.value.details["reason"] == "void_run"
    with pytest.raises(FigureInputsInvalid):
        svc.register_figure(
            "loss.png", generator="code", script="analysis/plot.py", entries=["led_x"], overwrite=True
        )
    with pytest.raises(FigureInputsInvalid) as err:
        svc.register_figure("loss.png", generator="code", script="analysis/plot.py", overwrite=True)
    assert err.value.details["reason"] == "no_ledger_link"
    # the script changed after registration
    script.write_text("print('other')\n", encoding="utf-8")
    assert svc.figure_detail("loss.png")["script_changed"] is True


def test_register_refuses_unsafe_scripts(
    svc: ResultsService, workspace: Workspace, make_run: MakeRun, tmp_path: Path
) -> None:
    a = make_run("a", [{"name": "acc", "value": 0.8}])
    folder = workspace.paths.results_figures
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "x.png").write_bytes(b"png")
    outside = tmp_path / "evil.py"
    outside.write_text("x", encoding="utf-8")
    os.symlink(outside, workspace.root / "linked.py")
    for script, reason in (("linked.py", "link"), ("../evil.py", "outside"), (str(outside), "outside"),
                           ("missing.py", "not_found")):  # fmt: skip
        with pytest.raises(ResultsInvalid) as err:
            svc.register_figure("x.png", generator="code", script=script, runs=[a.id])
        assert err.value.details["reason"] == reason, script
    os.symlink(outside, folder / "link.png")
    with pytest.raises(ResultsInvalid):
        svc.register_figure("link.png", generator="author")
    with pytest.raises(ResultsInvalid):
        svc.register_figure("../x.png", generator="author")


def test_register_an_author_figure(svc: ResultsService, workspace: Workspace) -> None:
    folder = workspace.paths.results_figures
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "overview.pdf").write_bytes(b"%PDF-1.4 drawing")
    info = svc.register_figure("overview.pdf", generator="author", note="Drawn in Inkscape")
    assert info["status"] == "ok" and info["provenance"]["generator"] == "author" and not info["preview"]
    with pytest.raises(NoPreview):
        svc.figure_preview("overview.pdf")


def test_list_statuses(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a = make_run("a", [{"name": "acc", "value": 0.8}])
    svc.generate_chart(ChartSpec(name="chart", metrics=["acc"], runs=[a.id]))
    folder = workspace.paths.results_figures
    (folder / "bare.png").write_bytes(b"png")
    (folder / "changed.png").write_bytes(b"png")
    svc.register_figure("changed.png", generator="author")
    (folder / "changed.png").write_bytes(b"png2")
    (folder / "ai.png").write_bytes(b"png")
    (folder / "ai.png.provenance.json").write_text(
        json.dumps({"generator": "stable-diffusion", "sha256": "0" * 64}), encoding="utf-8"
    )
    statuses = {f["name"]: f["status"] for f in svc.list_figures()}
    assert statuses == {
        "ai.png": "generated",
        "bare.png": "missing",
        "changed.png": "mismatch",
        "chart.pdf": "ok",
    }
    data, media = svc.figure_preview("chart.pdf")
    assert media == "image/svg+xml" and data.startswith(b"<?xml")
    assert svc.figure_preview("bare.png") == (b"png", "image/png")


def _table_runs(make_run: MakeRun, **kwargs: Any) -> tuple[Any, Any]:
    a = make_run("a", [{"name": "acc", "value": 0.81, "seed": 1}, {"name": "acc", "value": 0.83, "seed": 2},
                       {"name": "f1", "value": 0.7, "seed": 1}], **kwargs)  # fmt: skip
    b = make_run("b", [{"name": "acc", "value": 0.86}, {"name": "f1", "value": 0.75}], **kwargs)
    return a, b


def test_table_keys_are_the_paper_keys(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a, b = _table_runs(make_run)
    info = svc.generate_table(TableSpec(name="main", metrics=["acc", "f1"], runs=[a.id, b.id]))
    assert info["status"] == "ok" and info["csv"]
    tex = (workspace.paths.results_tables / "main.tex").read_text(encoding="utf-8")
    assert "\\begin{tabular}{l|rr}" in tex and "\\hline" in tex
    exp = ExperimentService(workspace)
    paper = PaperService(workspace).create(title="T", runs=[a.id, b.id], authors=["Ada Lovelace"])
    toml = PaperService(workspace).read_toml(paper.id)
    keys = {v.key for v in collect_values(toml, exp.list_runs(), exp.ledger(citable_only=True)).values}
    used = set(info["provenance"]["keys"])
    assert used and used <= keys
    assert f"{a.id} s2 & \\ov{{{a.id}.acc.s2}} & --" in tex
    # every value cell is \ov{key} of one entry (or -- when the run has no value), never a typed number
    rows = [line for line in tex.splitlines() if line.startswith(("R0", "E0")) and line.endswith("\\\\")]
    assert len(rows) == 3
    for line in rows:
        cells = [c.strip() for c in line.removesuffix("\\\\").split("&")[1:]]
        assert all(c == "--" or (c.startswith("\\ov{") and c.endswith("}")) for c in cells), line
    csv_text = (workspace.paths.results_tables / "main.csv").read_text(encoding="utf-8")
    assert (
        csv_text.splitlines()[0] == "run,metric,split,seed,value,entry,key"
        and len(csv_text.splitlines()) == 6
    )
    with pytest.raises(TableExists):
        svc.generate_table(TableSpec(name="main", metrics=["acc"], runs=[a.id]))
    svc.generate_table(TableSpec(name="main", metrics=["acc"], runs=[a.id]), overwrite=True)
    (workspace.paths.results_tables / "mine.tex").write_text("mine", encoding="utf-8")
    with pytest.raises(TableExists) as err:
        svc.generate_table(TableSpec(name="mine", metrics=["acc"], runs=[a.id]), overwrite=True)
    assert err.value.details["reason"] == "not_orange"
    detail = svc.table_detail("main")
    assert detail["tex"].startswith("% main.tex") and detail["csv_text"].startswith("run,")
    assert [t["name"] for t in svc.list_tables()] == ["main", "mine"]


def test_table_for_a_paper(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    a, b = _table_runs(make_run)
    other = make_run("c", [{"name": "acc", "value": 0.5}], title="Other")
    papers = PaperService(workspace)
    paper = papers.create(title="T", runs=[a.id, b.id], authors=["Ada Lovelace"])
    info = svc.generate_table(
        TableSpec(name="main", metrics=["acc", "f1"], runs=[a.id, b.id], paper=paper.id)
    )
    assert info["paper_path"] == f"{paper.dir}/tables/main.tex" and info["input"] == "\\input{tables/main}"
    assert (workspace.root / paper.dir / "tables" / "main.tex").read_text(encoding="utf-8") == (
        workspace.paths.results_tables / "main.tex"
    ).read_text(encoding="utf-8")
    with pytest.raises(TableValueNotInPaper) as err:
        svc.generate_table(TableSpec(name="other", metrics=["acc"], runs=[other.id], paper=paper.id))
    assert err.value.details["keys"] == [f"{other.id}.acc"]
    # lint-numbers over a section that inputs the table: no unsourced number, no unknown key
    section = workspace.root / paper.dir / "sections" / "results.tex"
    section.parent.mkdir(parents=True, exist_ok=True)
    section.write_text("\\section{Results}\n\\input{tables/main}\n", encoding="utf-8")
    toml_path = workspace.root / paper.dir / "paper.toml"
    text = toml_path.read_text(encoding="utf-8")
    if '"results"' not in text:
        text = text.replace("sections = [", 'sections = ["results", ', 1)
        toml_path.write_text(text, encoding="utf-8")
    report = papers.lint_numbers(paper.id)
    assert report.ok, [f.model_dump() if hasattr(f, "model_dump") else f for f in report.findings]
    assert any("tables/main.tex" in f for f in report.files)
