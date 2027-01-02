"""Charts at the width they have in the paper: what they look like, their font, drawing one again, and the whole way
from "the text in the figure is too small" to a build without that (docs/dev/WRITING.md §6a, §7)."""

from __future__ import annotations

import io
import json
import re
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.experiments import ExperimentService
from orange_core.papers import PaperService
from orange_core.papers.figures import write_provenance
from orange_core.results import (
    ChartNotRedrawn,
    ChartSpec,
    ChartTooNarrow,
    FigureNotFound,
    ResultsInvalid,
    ResultsService,
)
from orange_core.results.charts import draw_chart
from orange_core.results.draw import _WIDTHS, Canvas, _Text, text_width
from orange_core.results.select import Cell, Selection
from orange_core.workspace import Workspace
from pypdf import PdfReader

MakeRun = Callable[..., Any]
GOLDEN = Path(__file__).parent / "golden"


def _selection(metrics: list[str], labels: list[dict[str, str]]) -> Selection:
    """Made-up means of three seeds: the same for everybody."""
    runs: list[Any] = [SimpleNamespace(id=f"R{i:04d}", labels=label) for i, label in enumerate(labels, start=1)]
    cells = {}
    for i, run in enumerate(runs):
        for j, metric in enumerate(metrics):
            value = 0.52 + 0.041 * i - 0.03 * i * i / max(len(runs), 1) + 0.07 * j
            entries: Any = tuple(SimpleNamespace(value=value + 0.01 * seed) for seed in range(3))
            cells[(run.id, metric)] = Cell(run=run, metric=metric, entries=entries)
    return Selection(runs=runs, metrics=metrics, split="test", cells=cells)


BARS = {"metrics": ["accuracy", "macro_f1", "auroc"], "title": "Accuracy on the test split"}
LINES = {"kind": "line", "x": "label:lr", "metrics": ["train_loss", "val_loss"], "y_label": "loss"}
LONG = {"metrics": ["validation/top5_balanced_accuracy", "nll"], "x": "label:temperature_schedule",
        "title": "Accuracy and calibration of all variants on the held-out test split, mean over three seeds",
        "y_label": "score on the held-out test split (higher is better)"}  # fmt: skip
RATES = [{"lr": rate} for rate in ("0.0001", "0.0005", "0.001", "0.002", "0.003")]
CLOSE = [{"lr": rate} for rate in ("0.0123", "0.0131", "0.0148")]
WARMUPS = [{"temperature_schedule": f"cosine-warmup-{n}"} for n in range(6)]


def _draw(spec: dict[str, Any], labels: list[dict[str, str]], width: int | None = None) -> Canvas:
    canvas, _ = draw_chart(ChartSpec(name="c", width_mm=width, **spec), _selection(spec["metrics"], labels))
    return canvas


@pytest.mark.parametrize("width", [None, 88])
@pytest.mark.parametrize(("name", "spec", "labels"), [("bars", BARS, [{}] * 6), ("lines", LINES, RATES)])
def test_charts_look_as_they_did(name: str, spec: dict[str, Any], labels: list[dict[str, str]], width: int | None) -> None:
    """Without a width: as before there was one. Look at the new picture before you replace a golden file."""
    golden = GOLDEN / (f"{name}-{width}.svg" if width else f"{name}.svg")
    assert _draw(spec, labels, width).to_svg(title="T") == golden.read_bytes()


@pytest.mark.parametrize("width", [60, 88, None, 180, 200])
@pytest.mark.parametrize(("spec", "labels"), [(BARS, [{}] * 6), (LINES, RATES), (LINES, CLOSE), (LONG, WARMUPS)])
def test_every_width_has_the_same_letters_and_nothing_leaves_the_page(
    spec: dict[str, Any], labels: list[dict[str, str]], width: int | None
) -> None:
    canvas = _draw(spec, labels, width)
    assert canvas.width == pytest.approx((width or 127) * 72 / 25.4) and canvas.height <= 260
    texts = [item for item in canvas.items if isinstance(item, _Text)]
    assert {t.size for t in texts} <= {7.0, 7.5, 8.0, 10.0}
    words = " ".join(t.text for t in texts)
    for word in (spec.get("title") or "").split() + spec["metrics"][: len(spec["metrics"]) if len(spec["metrics"]) > 1 else 0]:
        assert word in words
    for t in texts:
        length = text_width(t.text, t.size)
        start = {"start": 0.0, "middle": length / 2, "end": length}[t.anchor]
        low, limit = (t.y - start, canvas.height) if t.rotate else (t.x - start, canvas.width)
        assert low >= 0 and low + length <= limit, t.text
        for other in texts:  # in the same line
            if not t.rotate and not other.rotate and other.y == t.y and other.x > t.x:
                shift = {"start": 0.0, "middle": 0.5, "end": 1.0}[other.anchor] * text_width(other.text, other.size)
                assert low + length < other.x - shift, (t.text, other.text)


def test_what_does_not_fit_is_refused_with_the_width_it_needs() -> None:
    for width in (59, 201):
        with pytest.raises(ResultsInvalid) as err:
            ChartSpec(name="c", metrics=["m"], width_mm=width).validate_spec()
        assert err.value.details == {"field": "width_mm", "reason": "width"}
    many = {"metrics": ["accuracy"]}
    with pytest.raises(ChartTooNarrow) as narrow:
        _draw(many, [{}] * 20, 60)
    assert narrow.value.details == {"width": 60, "min": 75}
    _draw(many, [{}] * 20, 75)
    with pytest.raises(ChartTooNarrow):
        _draw({"metrics": ["a_metric_with_a_name_of_forty_characters", "b"]}, [{}], 60)


def test_the_font_is_in_the_pdf() -> None:
    canvas = Canvas(300, 100)
    canvas.text(10, 50, "".join(map(chr, range(32, 127))), 5)
    data = canvas.to_pdf(title="T")
    page = PdfReader(io.BytesIO(data)).pages[0]
    font: Any = page["/Resources"]["/Font"]["/F1"]  # type: ignore[index]
    program = font["/FontDescriptor"]["/FontFile"]
    clear = program.get_data()[: program["/Length1"]].decode("ascii")
    assert font["/BaseFont"] == font["/FontDescriptor"]["/FontName"] == "/OrangeChartSans"
    assert "/FontName /OrangeChartSans def" in clear and "GUST Font License" in clear
    names = dict(re.findall(r"dup (\d+) ?/(\w+) put", clear))
    assert len(font["/Widths"]) == len(_WIDTHS) == 95 and font["/FirstChar"] == 32
    assert {"R", "zero", "percent", "underscore"} <= set(names.values()) and len(names) == 95
    assert b"Helvetica" not in data and 25_000 < len(data) < 35_000
    assert page.extract_text().strip() == "".join(map(chr, range(32, 127))).strip()


# ============================================================================================
# drawing a chart again
# ============================================================================================


def test_drawn_again_it_shows_the_same_values(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    values = [{"name": "acc", "value": 0.8, "split": "val"}, {"name": "acc", "value": 0.7, "split": "test"}]
    first = make_run("a", values)
    old = svc.generate_chart(ChartSpec(name="acc", metrics=["acc"], split="test", title="Accuracy"))
    make_run("later", [{"name": "acc", "value": 0.99, "split": "test"}])
    new = svc.redraw_chart("acc.pdf", width_mm=88)
    assert new["status"] == "ok" and new["chart"] == old["chart"] | {"width_mm": 88}
    assert new["provenance"]["runs"] == [first.id]
    assert new["provenance"]["ledger_entries"] == old["provenance"]["ledger_entries"]
    data = (workspace.paths.results_figures / "acc.pdf").read_bytes()
    assert float(PdfReader(io.BytesIO(data)).pages[0].mediabox.width) == pytest.approx(249.45)
    assert svc.redraw_chart("acc")["chart"]["width_mm"] == 88  # as wide as it is
    assert (workspace.paths.results_figures / "acc.pdf").read_bytes() == data
    # a new chart of the same runs takes the new run, too
    assert len(svc.generate_chart(ChartSpec(name="acc2", metrics=["acc"], split="test"))["provenance"]["runs"]) == 2


def test_only_an_unchanged_chart_of_orange_is_drawn_again(
    svc: ResultsService, workspace: Workspace, make_run: MakeRun
) -> None:
    run = make_run("a", [{"name": "acc", "value": 0.8}])
    svc.generate_chart(ChartSpec(name="acc", metrics=["acc"]))
    chart = workspace.paths.results_figures / "acc.pdf"
    good = chart.read_bytes()

    def refused(name: str) -> None:
        before = chart.read_bytes()
        with pytest.raises(ChartNotRedrawn) as err:
            svc.redraw_chart(name, width_mm=88)
        assert err.value.details == {"name": name} and chart.read_bytes() == before

    chart.write_bytes(good + b"% touched up by hand\n")
    refused("acc.pdf")
    chart.write_bytes(good)
    mine = chart.with_name("mine.pdf")
    mine.write_bytes(good)
    write_provenance(mine, script="", ledger_entries=[], runs=[], generator="author", inputs=PaperService(workspace).figure_inputs())
    refused("mine.pdf")
    spec = chart.with_name("acc.chart.json")
    known = json.loads(spec.read_text("utf-8"))
    spec.write_text(json.dumps(known | {"spec": known["spec"] | {"palette": "of a newer Orange"}}), encoding="utf-8")
    refused("acc.pdf")
    spec.write_text(json.dumps(known), encoding="utf-8")
    with pytest.raises(FigureNotFound):
        svc.redraw_chart("nothing.pdf")
    with pytest.raises(ResultsInvalid):
        svc.redraw_chart("acc.pdf", width_mm=20)
    ExperimentService(workspace).mark_run(run.id, "void", reason="a leak")
    refused("acc.pdf")


@pytest.fixture
def svc(workspace: Workspace) -> ResultsService:
    return ResultsService(workspace)


@pytest.mark.parametrize("language", [pytest.param("en", marks=pytest.mark.needs_tex),
                                      pytest.param("zh-CN", marks=pytest.mark.needs_tex("xelatex"))])  # fmt: skip
def test_from_small_text_to_a_build_without_it(svc: ResultsService, workspace: Workspace, make_run: MakeRun, language: str) -> None:
    for name in ("a", "b"):
        make_run(name, [{"name": "acc", "value": 0.8}])
    svc.generate_chart(ChartSpec(name="acc", metrics=["acc"], title="Accuracy on the test split"))
    papers = PaperService(workspace)
    paper = papers.create(title="On widths", authors=["Ada Lovelace"], paper_language=language)
    folder = workspace.root / paper.dir
    toml = folder / "paper.toml"
    toml.write_text(re.sub(r"(?ms)^sections = \[.*?\]", 'sections = ["introduction"]', toml.read_text("utf-8")), "utf-8")
    section = folder / "sections" / "introduction.tex"

    def found(width: int) -> tuple[list[str], Any]:
        """What the build finds in the chart, in a column of this width, and what the paper page says of it."""
        section.write_text(
            f"\\section{{One}}\nText.\n\n\\begin{{figure}}[h]\n\\begin{{minipage}}{{{width}mm}}\n"
            "\\includegraphics[width=\\linewidth]{figures/acc.pdf}\n\\end{minipage}\n\\caption{F}\n\\end{figure}\n",
            encoding="utf-8",
        )
        result = papers.build(paper.id)
        assert result.ok and result.format is not None and result.format.unchecked == (), result.errors
        issues = papers.detail(paper.id)["format"]["issues"]
        assert [(i.code, i.chart) for i in result.format.issues] == [(i["code"], "figures/acc.pdf") for i in issues]
        return [i["code"] for i in issues], issues[0].get("chart") if issues else None

    def said() -> Any:
        return papers.detail(paper.id)["format"]["issues"][0].get("chart")

    assert found(127) == ([], None)  # its own width
    assert found(88) == (["small_text"], {"name": "acc.pdf", "state": "redraw", "width_mm": 88})
    svc.redraw_chart("acc.pdf", width_mm=88)
    assert said() == {"name": "acc.pdf", "state": "changed", "width_mm": 88}
    assert found(88) == ([], None)
    assert found(54) == (["small_text"], {"name": "acc.pdf", "state": "redraw", "width_mm": 60})
    svc.redraw_chart("acc.pdf", width_mm=60)
    assert found(54) == ([], None)
    assert found(40) == (["small_text"], {"name": "acc.pdf", "state": "narrow"})
    # a copy in the folder of the paper is the user's: no button, which would change another file
    (folder / "figures").mkdir(exist_ok=True)
    for file in workspace.paths.results_figures.glob("acc.*"):
        (folder / "figures" / file.name).write_bytes(file.read_bytes())
    assert said() is None and found(40) == (["small_text"], None)
