"""Charts at the width they have in the paper: what they look like, their font, drawing one again, and the whole way
from "the text in the figure is too small" to a build without that (docs/dev/WRITING.md §6a, §7)."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shutil
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from orange_core.experiments import ExperimentService
from orange_core.papers import PaperService
from orange_core.papers.figures import write_provenance
from orange_core.papers.model import LayoutIssue
from orange_core.results import (
    ChartNotRedrawn,
    ChartSpec,
    ChartTooNarrow,
    FigureNotFound,
    ResultsInvalid,
    ResultsService,
)
from orange_core.results import service as results_service
from orange_core.results.charts import draw_chart, least_width_mm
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
ONE = {"metrics": ["accuracy"], "x": "label:temperature_schedule", "y_label": LONG["y_label"]}
WORDY = ONE | {"y_label": "top-5 accuracy on the held-out test split, mean over three seeds and all classes of the data (higher is better)"}
RATES = [{"lr": rate} for rate in ("0.0001", "0.0005", "0.001", "0.002", "0.003")]
CLOSE = [{"lr": rate} for rate in ("0.0123", "0.0131", "0.0148")]
WARMUPS = [{"temperature_schedule": f"cosine-warmup-{n}"} for n in range(6)]


def old_chart(data: bytes) -> bytes:
    """A chart as Orange drew it before version 2: in Helvetica, which is not in the file."""
    for new, old in ((b"(Orange chart 2)", b"(Orange chart 1)"), (b"/BaseFont /OrangeChartSans", b"/BaseFont /Helvetica"), (b"/FontDescriptor 7 0 R", b"")):
        assert data.count(new) == 1
        data = data.replace(new, old.ljust(len(new)))
    return data


def _draw(spec: dict[str, Any], labels: list[dict[str, str]], width: int | None = None) -> Canvas:
    canvas, _ = draw_chart(ChartSpec(name="c", width_mm=width, **spec), _selection(spec["metrics"], labels))
    return canvas


@pytest.mark.parametrize("width", [None, 88])
@pytest.mark.parametrize(("name", "spec", "labels"), [("bars", BARS, [{}] * 6), ("lines", LINES, RATES)])
def test_charts_look_as_they_did(name: str, spec: dict[str, Any], labels: list[dict[str, str]], width: int | None) -> None:
    """Without a width: as before there was one. Look at the new picture before you replace a golden file."""
    golden = GOLDEN / (f"{name}-{width}.svg" if width else f"{name}.svg")
    assert _draw(spec, labels, width).to_svg(title="T") == golden.read_bytes()


def _box(t: _Text) -> tuple[float, float, float, float]:
    length, above, below = text_width(t.text, t.size), 0.72 * t.size, 0.21 * t.size
    start = {"start": 0.0, "middle": length / 2, "end": length}[t.anchor]
    if t.rotate:
        return t.x - above, t.y - start, t.x + below, t.y - start + length
    return t.x - start, t.y - below, t.x - start + length, t.y + above


@pytest.mark.parametrize("width", [60, 88, None, 180, 200])
@pytest.mark.parametrize(
    ("spec", "labels"),
    [(BARS, [{}] * 6), (LINES, RATES), (LINES, CLOSE), (LONG, WARMUPS), (ONE, WARMUPS), (WORDY, WARMUPS)],
)
def test_every_width_has_the_same_letters_and_each_has_its_room(
    spec: dict[str, Any], labels: list[dict[str, str]], width: int | None
) -> None:
    canvas = _draw(spec, labels, width)
    assert canvas.width == pytest.approx((width or 127) * 72 / 25.4) and canvas.height <= 260
    texts = [item for item in canvas.items if isinstance(item, _Text)]
    assert {t.size for t in texts} <= {7.0, 7.5, 8.0, 10.0}
    titles, names = (" ".join(t.text for t in texts if t.size == size) for size in (10.0, 7.5))
    assert titles == (spec.get("title") or "") and names == (" ".join(spec["metrics"]) if len(spec["metrics"]) > 1 else "")
    assert " ".join(t.text for t in texts if t.size == 8.0 and t.rotate) == (spec.get("y_label") or "")
    for n, t in enumerate(texts):
        left, low, right, high = _box(t)
        assert left >= 0 and low >= 0 and right <= canvas.width and high <= canvas.height, t.text
        for other in texts[:n]:
            x0, y0, x1, y1 = _box(other)
            assert min(right, x1) - max(left, x0) < 0.5 or min(high, y1) - max(low, y0) < 0.5, (t.text, other.text)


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
    for spec, labels, least in ((WORDY, WARMUPS * 2, 71), (LINES | {"y_label": "W" * 120}, RATES, 75)):  # a y name of many lines
        assert least_width_mm(ChartSpec(name="c", **spec), _selection(spec["metrics"], labels)) == least
        with pytest.raises(ChartTooNarrow) as narrow:
            _draw(spec, labels, least - 1)
        assert narrow.value.details == {"width": least - 1, "min": least}
        _draw(spec, labels, least)
    # without a width a chart is never refused: the largest one is a little wider than the others
    assert 127 * 72 / 25.4 < _draw(WORDY, [{"temperature_schedule": f"cosine-warmup-restart-{n}"} for n in range(40)]).width < 400


def test_the_font_is_in_the_pdf() -> None:
    canvas = Canvas(300, 100)
    canvas.text(10, 50, "".join(map(chr, range(32, 127))), 5)
    data = canvas.to_pdf(title="T")
    page = PdfReader(io.BytesIO(data)).pages[0]
    font: Any = page["/Resources"]["/Font"]["/F1"]  # type: ignore[index]
    program = font["/FontDescriptor"]["/FontFile"]
    clear = program.get_data()[: program["/Length1"]].decode("ascii")
    assert font["/BaseFont"] == font["/FontDescriptor"]["/FontName"] == "/OrangeChartSans"
    assert "/FontName /OrangeChartSans def" in clear and "GUST Font License" in clear and clear.endswith("currentfile eexec\n")
    names = dict(re.findall(r"dup (\d+) ?/(\w+) put", clear))
    assert list(font["/Widths"]) == list(_WIDTHS) and len(_WIDTHS) == 95 and font["/FirstChar"] == 32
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
    for name in ("nothing.pdf", "acc.png"):
        with pytest.raises(FigureNotFound) as missing:
            svc.redraw_chart(name)
        assert missing.value.details == {"name": name}  # as it was typed
    chart.with_name("acc.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    refused("acc.png")
    with pytest.raises(ResultsInvalid):
        svc.redraw_chart("acc.pdf", width_mm=20)
    ExperimentService(workspace).mark_run(run.id, "void", reason="a leak")
    refused("acc.pdf")


def test_two_requests_at_once_leave_one_whole_chart(
    svc: ResultsService, workspace: Workspace, make_run: MakeRun, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_run("a", [{"name": "acc", "value": 0.8}])
    svc.generate_chart(ChartSpec(name="acc", metrics=["acc"]))
    write, begun = results_service.write_bytes, threading.Event()

    def pausing(*args: Any) -> None:
        write(*args)
        if not begun.is_set():
            begun.set()
            time.sleep(0.2)  # the other request has the time to draw the whole chart

    monkeypatch.setattr(results_service, "write_bytes", pausing)
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(ResultsService(workspace).redraw_chart, "acc.pdf", width_mm=88)
        assert begun.wait(30)
        second = svc.redraw_chart("acc.pdf", width_mm=70)
        assert first.result(30)["status"] == second["status"] == "ok"
    info = svc.figure_detail("acc.pdf")
    page = PdfReader(io.BytesIO((workspace.paths.results_figures / "acc.pdf").read_bytes())).pages[0]
    assert info["status"] == "ok" and round(float(page.mediabox.width) * 25.4 / 72) == info["chart"]["width_mm"]


def test_what_the_paper_page_offers_for_a_chart(svc: ResultsService, workspace: Workspace, make_run: MakeRun) -> None:
    for n in range(28):
        make_run(f"r{n}", [{"name": "many", "value": n / 30}] + [{"name": "acc", "value": 0.8}] * (n < 2))
    svc.generate_chart(ChartSpec(name="acc", metrics=["acc"]))
    svc.generate_chart(ChartSpec(name="many", metrics=["many"]))
    papers, folder = PaperService(workspace), workspace.paths.results_figures
    paper, other, third = (papers.create(title=f"Paper {n}", authors=["Ada Lovelace"]) for n in range(3))

    def offer(width: int | None, *, name: str = "acc.pdf", code: str = "small_text", scaled: bool | None = None) -> Any:
        digest = hashlib.sha256((folder / name).read_bytes()).hexdigest() if (folder / name).exists() else None
        issue = LayoutIssue(code=code, kind="figure", width_mm=width, scaled=scaled, chart=f"figures/{name}", chart_sha256=digest)
        view = papers._chart_view(paper, issue)
        return {k: v for k, v in view.items() if k != "name"} if view.get("name") == name else view

    assert offer(88) == {"state": "redraw", "width_mm": 88} and offer(150) == {"state": "redraw", "width_mm": 150}
    assert offer(52) == {"state": "redraw", "width_mm": 60} and offer(51) == {"state": "narrow", "width_mm": 52}
    # 28 runs and their names need 95 mm, and 82 mm for a text of 6 pt
    assert offer(89, name="many.pdf") == {"state": "redraw", "width_mm": 95}
    assert svc.redraw_chart("many.pdf", width_mm=95)["status"] == "ok"
    assert offer(81, name="many.pdf") == {"state": "narrow", "width_mm": 82}
    # drawn narrower it would be printed narrower, too
    assert offer(76, scaled=True) == {"state": "scaled", "width_mm": 76} and offer(38, scaled=True) == {"state": "scaled", "width_mm": 52}
    # its font is in it whatever the width
    for width, scaled in ((None, None), (40, None), (76, True)):
        assert offer(width, code="font_not_embedded", scaled=scaled) == {"state": "redraw"}
    assert offer(88, code="font_not_embedded") == {"state": "redraw", "width_mm": 88}
    # a chart.json of an older Orange does not say how much room the chart needs
    spec = folder / "many.chart.json"
    spec.write_text(json.dumps({k: v for k, v in json.loads(spec.read_text("utf-8")).items() if k != "least_width_mm"}), "utf-8")
    assert offer(62, name="many.pdf") == {"state": "redraw", "width_mm": 62}

    # the other papers that show it
    section = workspace.root / other.dir / "sections" / "method.tex"
    section.write_text("\\includegraphics[width=5cm]{figures/acc.pdf}\n", "utf-8")
    hidden = workspace.root / third.dir / "sections" / "method.tex"
    hidden.write_text("% \\includegraphics{figures/acc.pdf}\n\\includegraphics{figures/acc2.pdf}\n", "utf-8")
    assert offer(88) == {"state": "redraw", "width_mm": 88, "papers": [other.id]}
    assert "papers" not in offer(40)  # nothing to press
    mine = workspace.root / other.dir / "figures" / "acc.pdf"
    mine.parent.mkdir(exist_ok=True)
    mine.write_bytes(b"%PDF a copy of its own")
    assert offer(88) == {"state": "redraw", "width_mm": 88}
    mine.unlink()
    papers.mark(other.id, "cancel", reason="not needed")
    assert offer(88) == {"state": "redraw", "width_mm": 88}
    hidden.unlink()
    hidden.symlink_to(workspace.root / "orange.toml")  # the folder of another paper that cannot be read
    assert offer(88) == {"state": "redraw", "width_mm": 88}

    # not a chart of results/figures/
    (folder / "old").mkdir()
    for file in folder.glob("acc.*"):
        (folder / "old" / file.name).write_bytes(file.read_bytes())
    assert offer(88, name="old/acc.pdf") == {}
    (folder / "acc.chart.json").unlink()
    assert offer(88) == {}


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

    def found(width: int, options: str = "width=\\linewidth") -> tuple[list[str], Any]:
        """What the build finds in the chart, in a column of this width, and what the paper page says of it."""
        section.write_text(
            f"\\section{{One}}\nText.\n\n\\begin{{figure}}[h]\n\\begin{{minipage}}{{{width}mm}}\n"
            f"\\includegraphics[{options}]{{figures/acc.pdf}}\n\\end{{minipage}}\n\\caption{{F}}\n\\end{{figure}}\n",
            encoding="utf-8",
        )
        result = papers.build(paper.id)
        assert result.ok and result.format is not None and result.format.unchecked == (), result.errors
        issues = papers.detail(paper.id)["format"]["issues"]
        assert [(i.code, i.chart) for i in result.format.issues] == [(i["code"], "figures/acc.pdf") for i in issues]
        assert all("chart_sha256" not in i for i in issues)
        return [i["code"] for i in issues], issues[0].get("chart") if issues else None

    def said() -> Any:
        return papers.detail(paper.id)["format"]["issues"][0].get("chart")

    assert found(127) == ([], None)  # its own width
    redraw = {"name": "acc.pdf", "state": "redraw", "width_mm": 88}
    assert found(88) == (["small_text"], redraw)
    before = {file: file.read_bytes() for file in workspace.paths.results_figures.iterdir()}
    svc.redraw_chart("acc.pdf", width_mm=88)
    assert said() == {"name": "acc.pdf", "state": "changed"}
    shutil.rmtree(folder / "build")  # exports leave it out
    assert said() == {"name": "acc.pdf", "state": "changed"}
    for file, data in before.items():  # rolled back
        file.write_bytes(data)
    assert said() == redraw
    svc.redraw_chart("acc.pdf", width_mm=88)
    assert found(88) == ([], None)

    # 88 mm x 0.7: drawn narrower it would be printed narrower, so the paper first gets the width that is asked for
    for options in ("scale=.7", "height=43.4mm"):
        assert found(120, options) == (["small_text"], {"name": "acc.pdf", "state": "scaled", "width_mm": 62})
    assert found(120, "keepaspectratio, width=62mm") == (["small_text"], redraw | {"width_mm": 62})
    svc.redraw_chart("acc.pdf", width_mm=62)
    assert found(120, "width=62mm") == ([], None)

    # one of the released Orange, whose font is not in it, in a place that is too narrow for every chart
    for file, data in before.items():
        file.write_bytes(data)
    chart, record = (workspace.paths.results_figures / name for name in ("acc.pdf", "acc.pdf.provenance.json"))
    chart.write_bytes(old_chart(chart.read_bytes()))
    digest = hashlib.sha256(chart.read_bytes()).hexdigest()
    record.write_text(json.dumps(json.loads(record.read_text("utf-8")) | {"sha256": digest}), "utf-8")
    assert found(40) == (["font_not_embedded", "small_text"], {"name": "acc.pdf", "state": "redraw"})
    assert papers.detail(paper.id)["format"]["issues"][1]["chart"] == {"name": "acc.pdf", "state": "narrow", "width_mm": 52}
    svc.redraw_chart("acc.pdf", width_mm=60)
    assert found(54) == ([], None)
    assert found(40) == (["small_text"], {"name": "acc.pdf", "state": "narrow", "width_mm": 52})
    # a copy in the folder of the paper is the user's: no button, which would change another file
    (folder / "figures").mkdir(exist_ok=True)
    for file in workspace.paths.results_figures.glob("acc.*"):
        (folder / "figures" / file.name).write_bytes(file.read_bytes())
    assert said() is None and found(40) == (["small_text"], None)
