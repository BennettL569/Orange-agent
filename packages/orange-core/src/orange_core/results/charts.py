"""Charts drawn by Orange from the ledger (plan §5.10 "从账本一键生成图表", §5.11, D11c).

A :class:`ChartSpec` names metrics and runs; :func:`draw_chart` turns the selected ledger values
(:mod:`orange_core.results.select`) into a :class:`~orange_core.results.draw.Canvas`:

* ``bar`` — one group per run (labelled by the run id, or by a run label with ``x = "label:<key>"``), one
  bar per metric; several seeds → the mean with a ±1 sample-standard-deviation error bar;
* ``line`` — x is a numeric run label (``x = "label:lr"``), one line per metric, points sorted by x, the
  mean over seeds with error bars.

Labels are printable ASCII: a metric name or a label value that is not becomes ``m1``, ``m2`` … / ``v1``,
``v2`` … with the warning ``label_ascii_fallback``; a title or axis label that is not is refused (write the
caption in the paper). The same spec and ledger entries give byte-identical PDF and SVG files.

``width_mm`` is the width the chart is to have in the paper. Letters and lines have the same size at every
width, so a chart drawn at the width of a column is as readable there as a wide one on a full page.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from orange_core.papers.figures import CHART_WIDTHS_MM
from orange_core.results.draw import BLACK, GREY, OKABE_ITO, Canvas, is_printable_ascii, text_width
from orange_core.results.errors import ChartTooNarrow, ResultsInvalid
from orange_core.results.select import Cell, Selection

__all__ = ["CHART_NAME_RE", "CHART_SCRIPT", "CHART_TOOL", "ChartSpec", "draw_chart", "least_width_mm"]

CHART_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
CHART_TOOL = "orange-chart"
CHART_TOOL_VERSION = 2
"""1: in Helvetica, not embedded, always 127 mm wide."""
CHART_SCRIPT = f"orange:chart@{CHART_TOOL_VERSION}"
MAX_CHART_METRICS = 6
MAX_CHART_RUNS = 40
WIDTH_MM = 127
"""Of a chart that names no width; it is wider when its runs and names need it."""
MAX_HEIGHT = 252.0
_MIN_PLOT = (40.0, 80.0)
"""Width and height left for the bars and lines, whatever stands around them."""
_RUN = 7.0
"""Width of a run in a bar chart: its name can stand upright there."""
_TEXT_MAX = 120


class ChartSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(description="File name without extension: [a-z0-9][a-z0-9_-]{0,63}")
    kind: Literal["bar", "line"] = "bar"
    metrics: list[str] = Field(min_length=1, max_length=MAX_CHART_METRICS)
    runs: list[str] = Field(default_factory=list, max_length=MAX_CHART_RUNS)
    split: str | None = Field(default=None, max_length=64)
    x: str = Field(
        default="run", max_length=80, description='"run" or "label:<key>" (line charts: a numeric label)'
    )
    title: str | None = Field(default=None, max_length=_TEXT_MAX)
    y_label: str | None = Field(default=None, max_length=_TEXT_MAX)
    width_mm: int | None = Field(default=None, description="Width in the paper: 60 to 200 mm; absent: 127")

    @field_validator("title", "y_label", "split", mode="before")
    @classmethod
    def _blank(cls, value: Any) -> Any:
        if isinstance(value, str):
            value = " ".join(value.split())
            return value or None
        return value

    def label_key(self) -> str | None:
        return self.x.removeprefix("label:").strip() if self.x.startswith("label:") else None

    def validate_spec(self) -> ChartSpec:
        if not CHART_NAME_RE.match(self.name):
            raise ResultsInvalid("invalid chart name", details={"field": "name", "reason": "pattern"})
        if self.x != "run" and not (self.label_key() or ""):
            raise ResultsInvalid('x is "run" or "label:<key>"', details={"field": "x", "reason": "x"})
        if self.kind == "line" and self.label_key() is None:
            raise ResultsInvalid(
                'a line chart needs x = "label:<key>"', details={"field": "x", "reason": "x"}
            )
        for name in ("title", "y_label"):
            value = getattr(self, name)
            if value is not None and not is_printable_ascii(value):
                raise ResultsInvalid(f"{name} must be ASCII", details={"field": name, "reason": "non_ascii"})
        if self.width_mm is not None and not CHART_WIDTHS_MM[0] <= self.width_mm <= CHART_WIDTHS_MM[1]:
            raise ResultsInvalid("a chart is 60 to 200 mm wide", details={"field": "width_mm", "reason": "width"})
        if self.label_key() is not None and not is_printable_ascii(self.label_key() or ""):
            raise ResultsInvalid("the label key must be ASCII", details={"field": "x", "reason": "non_ascii"})
        return self


# ============================================================================================
# axes
# ============================================================================================


def _nice_step(span: float, target: int = 5) -> float:
    raw = span / max(target, 1)
    exponent = math.floor(math.log10(raw))
    base = raw / 10**exponent
    for nice in (1.0, 2.0, 2.5, 5.0, 10.0):
        if base <= nice + 1e-9:
            return nice * 10**exponent
    return 10.0 ** (exponent + 1)  # pragma: no cover


def _ticks(lo: float, hi: float, *, include_zero: bool, target: int = 5) -> tuple[float, float, list[float], float]:
    if include_zero:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if hi - lo <= 0:
        pad = abs(hi) * 0.1 or 1.0
        lo, hi = lo - pad, hi + pad
    step = _nice_step(hi - lo, target)
    start = math.floor(lo / step + 1e-9)
    end = math.ceil(hi / step - 1e-9)
    ticks = [k * step for k in range(start, end + 1)]
    return ticks[0], ticks[-1], ticks, step


def _tick_label(value: float, step: float) -> str:
    if value == 0:
        return "0"
    if abs(value) >= 1e6 or abs(value) < 1e-4:
        text = f"{value:.2e}"
        mant, _, exp = text.partition("e")
        mant = mant.rstrip("0").rstrip(".")
        return f"{mant}e{int(exp)}"
    decimals = max(0, -math.floor(math.log10(step) + 1e-9))
    if abs(Decimal(repr(step)).as_tuple().exponent) > decimals:  # 2.5, 0.25 …
        decimals += 1
    text = f"{value:.{decimals}f}"
    return "0" if text.strip("-0.") == "" else text


# ============================================================================================
# labels
# ============================================================================================


@dataclass
class _Labels:
    metrics: dict[str, str]
    categories: dict[str, str]
    """Run id → x label (bar charts)."""
    x_values: dict[str, float]
    """Run id → x (line charts)."""
    warnings: list[str]


def _labels(spec: ChartSpec, selection: Selection) -> _Labels:
    warnings: list[str] = []
    metrics: dict[str, str] = {}
    fallback = False
    for i, m in enumerate(selection.metrics, start=1):
        if is_printable_ascii(m) and len(m) <= 40:
            metrics[m] = m
        else:
            metrics[m] = f"m{i}"
            fallback = True
    key = spec.label_key()
    categories: dict[str, str] = {}
    x_values: dict[str, float] = {}
    for i, run in enumerate(selection.runs, start=1):
        if key is None:
            categories[run.id] = run.id
            continue
        raw = run.labels.get(key)
        if spec.kind == "line":
            try:
                value = float(raw) if raw is not None else math.nan
            except ValueError:
                value = math.nan
            if not math.isfinite(value):
                warnings.append(f"no_numeric_label:{run.id}")
                continue
            x_values[run.id] = value
        else:
            text = raw if raw is not None else "?"
            if not is_printable_ascii(text) or len(text) > 24:
                text = f"v{i}"
                fallback = True
            categories[run.id] = text
    if spec.kind == "line" and not x_values:
        raise ResultsInvalid(
            f"no selected run has a numeric label {key!r}",
            details={"field": "x", "reason": "no_numeric_label"},
        )
    if fallback:
        warnings.append("label_ascii_fallback")
    return _Labels(metrics, categories, x_values, warnings)


# ============================================================================================
# drawing
# ============================================================================================


def _legend_rows(names: list[str], width: float) -> list[list[str]]:
    rows: list[list[str]] = [[]]
    used = 0.0
    for name in names:
        item = 14 + text_width(name, 7.5) + 10
        if rows[-1] and used + item > width:
            rows.append([])
            used = 0.0
        rows[-1].append(name)
        used += item
    return rows


def _wrap(text: str, size: float, width: float) -> list[str]:
    """Lines no wider than ``width``; a word that is wider is broken."""
    lines: list[str] = []
    while text:
        end = len(text)
        while end > 1 and text_width(text[:end], size) > width:
            end = space if (space := text.rfind(" ", 0, end)) > 0 else end - 1
        lines.append(text[:end].rstrip())
        text = text[end:].lstrip()
    return lines


@dataclass
class _Frame:
    """Where the parts of a chart stand at one width. Each name has the room that the others leave it."""

    width: float
    height: float
    left: float
    right: float
    bottom: float
    top: float
    title: list[str]
    legend: list[list[str]]
    legend_x: float
    legend_top: float
    x_label: list[str]
    y_label: list[str]
    upright: bool
    """The names of the runs do not fit side by side."""
    needed: float
    """The chart fits when this is not more than ``width``."""


def _frame(spec: ChartSpec, labels: _Labels, width_mm: int) -> _Frame:
    series = list(labels.metrics.values())
    width = width_mm * 72 / 25.4
    height = min(MAX_HEIGHT, 0.7 * width)
    left, right, top = 58.0, 14.0, 12.0
    longest = max(14 + text_width(name, 7.5) + 10 for name in series) if len(series) > 1 else 0.0
    title = _wrap(spec.title or "", 10.0, width - 16)
    top += 16 + 12 * (len(title) - 1) if title else 0
    legend_x = left if longest <= width - left - right else 8.0
    legend = _legend_rows(series, width - legend_x - min(legend_x, right)) if longest else []
    legend_top = top
    top += 11 * len(legend) + 4 if legend else 0
    names = [text_width(name, 7.0) for name in labels.categories.values()]
    y_text = spec.y_label or (series[0] if len(series) == 1 else "")
    y_label: list[str] = []
    while True:  # more lines of the y name leave the runs less width, and names that stand upright the y name less height
        plot = width - left - right
        upright = any(name > plot / len(names) - 2 for name in names)
        x_label = _wrap(spec.label_key() or "", 8.0, plot)
        bottom = max(44.0, max(names) + 8 + (16 if x_label else 0) if upright else 0) + 9 * max(0, len(x_label) - 1)
        before, y_label = len(y_label), _wrap(y_text, 8.0, max(_MIN_PLOT[1], height - top - bottom))
        if len(y_label) <= max(before, 1):
            break
        left = 58.0 + 9 * (len(y_label) - 1)
    needed = max(longest + 16, left + right + max(_MIN_PLOT[0], _RUN * len(names)))
    return _Frame(
        width=width, height=max(height, top + bottom + _MIN_PLOT[1]), left=left, right=right, bottom=bottom, top=top, title=title,
        legend=legend, legend_x=legend_x, legend_top=legend_top, x_label=x_label, y_label=y_label, upright=upright, needed=needed,
    )  # fmt: skip


def least_width_mm(spec: ChartSpec, selection: Selection) -> int:
    """The chart has room for its runs and names at this width and at every larger one."""
    labels, width = _labels(spec, selection), CHART_WIDTHS_MM[1]
    while width > CHART_WIDTHS_MM[0] and (frame := _frame(spec, labels, width - 1)).needed <= frame.width:
        width -= 1
    return width


def draw_chart(spec: ChartSpec, selection: Selection) -> tuple[Canvas, list[str]]:
    """The chart as a canvas, plus warnings (``label_ascii_fallback``, ``no_numeric_label:<run>`` …)."""
    labels = _labels(spec, selection)
    series = [labels.metrics[m] for m in selection.metrics]
    width_mm = spec.width_mm or max(WIDTH_MM, least_width_mm(spec, selection))
    frame = _frame(spec, labels, width_mm)
    width, height = frame.width, frame.height
    if frame.needed > width:
        raise ChartTooNarrow(
            "the chart needs more width", details={"width": width_mm, "min": least_width_mm(spec, selection)}
        )
    plot_x0, plot_x1 = frame.left, width - frame.right
    plot_y0, plot_y1 = frame.bottom, height - frame.top
    slot = (plot_x1 - plot_x0) / max(len(selection.runs), 1)

    canvas = Canvas(width, height)
    for n, line in enumerate(frame.title):
        canvas.text(width / 2, height - 16 - 12 * n, line, 10.0, anchor="middle")
    y = height - frame.legend_top - 8
    for row in frame.legend:
        x = frame.legend_x
        for name in row:
            color = OKABE_ITO[series.index(name) % len(OKABE_ITO)]
            canvas.rect(x, y - 1, 8, 8, color, BLACK)
            canvas.text(x + 12, y, name, 7.5)
            x += 14 + text_width(name, 7.5) + 10
        y -= 11

    # y range over means ± std
    lows: list[float] = []
    highs: list[float] = []
    for cell in selection.cells.values():
        std = cell.std or 0.0
        lows.append(cell.mean - std)
        highs.append(cell.mean + std)
    y_lo, y_hi, y_ticks, y_step = _ticks(min(lows), max(highs), include_zero=spec.kind == "bar")

    def sy(v: float) -> float:
        return plot_y0 + (v - y_lo) / (y_hi - y_lo) * (plot_y1 - plot_y0)

    # grid and y axis
    for t in y_ticks:
        y = sy(t)
        canvas.line([(plot_x0, y), (plot_x1, y)], GREY, 0.3, dash=True)
        canvas.line([(plot_x0 - 3, y), (plot_x0, y)], BLACK, 0.6)
        canvas.text(plot_x0 - 5, y - 2.5, _tick_label(t, y_step), 7.0, anchor="end")
    canvas.line([(plot_x0, plot_y0), (plot_x0, plot_y1)], BLACK, 0.8)
    canvas.line([(plot_x0, plot_y0), (plot_x1, plot_y0)], BLACK, 0.8)
    for n, line in enumerate(frame.y_label):
        canvas.text(14 + 9 * n, (plot_y0 + plot_y1) / 2, line, 8.0, anchor="middle", rotate=True)
    for n, line in enumerate(frame.x_label):
        y = (10 if spec.kind == "bar" else 14) + 9 * (len(frame.x_label) - 1 - n)
        canvas.text((plot_x0 + plot_x1) / 2, y, line, 8.0, anchor="middle")

    def error_bar(x: float, cell: Cell, half: float) -> None:
        if cell.std is None or cell.std == 0:
            return
        lo, hi = sy(cell.mean - cell.std), sy(cell.mean + cell.std)
        canvas.line([(x, lo), (x, hi)], BLACK, 0.6)
        canvas.line([(x - half, lo), (x + half, lo)], BLACK, 0.6)
        canvas.line([(x - half, hi), (x + half, hi)], BLACK, 0.6)

    if spec.kind == "bar":
        runs = selection.runs
        bar_w = min(28.0, slot * 0.8 / max(len(series), 1))
        base = sy(max(y_lo, min(0.0, y_hi)))
        for i, run in enumerate(runs):
            center = plot_x0 + slot * (i + 0.5)
            group_w = bar_w * len(series)
            for j, metric in enumerate(selection.metrics):
                cell = selection.cell(run.id, metric)
                if cell is None:
                    continue
                x = center - group_w / 2 + j * bar_w
                canvas.rect(x, base, bar_w, sy(cell.mean) - base, OKABE_ITO[j % len(OKABE_ITO)], BLACK)
                error_bar(x + bar_w / 2, cell, min(2.5, 0.4 * bar_w))
            label = labels.categories[run.id]
            if frame.upright:
                canvas.text(center + 2.5, plot_y0 - 4, label, 7.0, anchor="end", rotate=True)
            else:
                canvas.text(center, plot_y0 - 11, label, 7.0, anchor="middle")
    else:
        xs = sorted(set(labels.x_values.values()))
        for target in (5, 4, 3, 2, 1):  # fewer numbers when they would touch each other
            x_lo, x_hi, x_ticks, x_step = _ticks(xs[0], xs[-1], include_zero=False, target=target)
            widest = max(text_width(_tick_label(t, x_step), 7.0) for t in x_ticks)
            if (widest + 4) * (len(x_ticks) - 1) <= plot_x1 - plot_x0 - 12:
                break

        def sx(v: float) -> float:
            return plot_x0 + 6 + (v - x_lo) / (x_hi - x_lo) * (plot_x1 - plot_x0 - 12)

        for t in x_ticks:
            x = sx(t)
            canvas.line([(x, plot_y0 - 3), (x, plot_y0)], BLACK, 0.6)
            canvas.text(x, plot_y0 - 11, _tick_label(t, x_step), 7.0, anchor="middle")
        for j, metric in enumerate(selection.metrics):
            color = OKABE_ITO[j % len(OKABE_ITO)]
            points: list[tuple[float, str, Cell]] = []
            for run in selection.runs:
                cell = selection.cell(run.id, metric)
                if run.id in labels.x_values and cell is not None:
                    points.append((labels.x_values[run.id], run.id, cell))
            points.sort(key=lambda p: (p[0], p[1]))
            canvas.line([(sx(x), sy(cell.mean)) for x, _, cell in points], color, 1.2)
            for x, _, cell in points:
                error_bar(sx(x), cell, 2.5)
                canvas.circle(sx(x), sy(cell.mean), 2.2, color, BLACK)
    return canvas, labels.warnings
