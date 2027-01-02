"""Figures and tables made from the evidence ledger (plan §5.10 "从账本一键生成图表", §5.11, D11c).

* :mod:`~orange_core.results.select` — choosing ledger values (metrics × runs, one entry per seed);
* :mod:`~orange_core.results.draw` — a minimal vector canvas written as PDF and SVG;
* :mod:`~orange_core.results.charts` — bar and line charts (:class:`ChartSpec`);
* :mod:`~orange_core.results.tables` — ``tabular`` tables whose cells are ``\\ov{key}`` (:class:`TableSpec`);
* :mod:`~orange_core.results.service` — :class:`ResultsService` (generate, register, list).

``orange_core.papers`` never imports this package (it may import papers, experiments and datasets).
"""

from __future__ import annotations

from orange_core.results.charts import ChartSpec
from orange_core.results.errors import (
    AmbiguousValues,
    ChartNotRedrawn,
    ChartTooNarrow,
    FigureExists,
    FigureNotFound,
    MetricNotFound,
    NoPreview,
    NoValues,
    ResultsInvalid,
    TableExists,
    TableNotFound,
    TableValueNotInPaper,
)
from orange_core.results.service import ResultsService
from orange_core.results.tables import TableSpec

__all__ = [
    "AmbiguousValues",
    "ChartNotRedrawn",
    "ChartSpec",
    "ChartTooNarrow",
    "FigureExists",
    "FigureNotFound",
    "MetricNotFound",
    "NoPreview",
    "NoValues",
    "ResultsInvalid",
    "ResultsService",
    "TableExists",
    "TableNotFound",
    "TableSpec",
    "TableValueNotInPaper",
]
